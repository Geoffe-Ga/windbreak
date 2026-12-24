"""The messages that fall due by the calendar (issues #690 and #693).

A payday reminder on each payday, the statement once a month has ended, and a
reminder two weeks before a key stops working. The ledger records each one that was
sent, so a restart repeats nothing. One that reached nobody is tried again later.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Final, Protocol

from windbreak.alerts import AlertType
from windbreak.ledger.events import Event
from windbreak.numeric import format_micros
from windbreak.reports.monthly import render_monthly_statement
from windbreak.scheduler.monthly_data import build_monthly_statement, last_full_month

if TYPE_CHECKING:
    from windbreak.alerts import AlertEmitted
    from windbreak.config import WindbreakConfig
    from windbreak.ledger.store import SqliteLedgerStore

_LOGGER = logging.getLogger(__name__)

#: The payload version stamped on this module's event.
_SCHEMA_VERSION: Final = 1

#: How long to wait before trying a message that didn't get through again.
_RETRY_AFTER_S: Final = 3_600

#: How long before a key's last day the owner is reminded to make a new one.
_KEY_REMINDER: Final = timedelta(days=14)

#: The ledger ``event_type`` of a payday's entry.
_WAR_CHEST_EVENT_TYPE: Final = "WarChestAccounted"


@dataclass(frozen=True)
class OwnerMessageSent(Event):
    """Records that the owner was sent one message, so it's sent once.

    Attributes:
        kind: ``payday``, ``statement``, ``key`` or ``model``.
        about: The payday's date, the first day of the statement's month, or the
            key's or AI model's name and last day.
    """

    kind: str
    about: str
    event_type: str = field(init=False)
    payload_schema_version: int = field(init=False)
    payload: dict[str, object] = field(init=False)

    def __post_init__(self) -> None:
        """Assemble the payload and base fields."""
        object.__setattr__(self, "event_type", type(self).__name__)
        object.__setattr__(self, "payload_schema_version", _SCHEMA_VERSION)
        object.__setattr__(self, "payload", {"kind": self.kind, "about": self.about})


class Dispatcher(Protocol):
    """Sends one message to the owner."""

    def dispatch(self, alert_type: AlertType, message: str) -> AlertEmitted:
        """Send a message, and return what became of it."""
        ...


def _payday_words(payday: date, micros: int) -> str:
    """Word a payday reminder, for a plan that still runs on pretend money."""
    amount = format_micros(micros)
    return (
        f"Payday, {payday:%B} {payday.day}. {amount} of pretend money is in the war "
        "chest. When this runs on real money, this is your reminder to put "
        f"{amount} in."
    )


class OwnerMessages:
    """Sends each payday reminder, monthly statement and key reminder once."""

    def __init__(
        self,
        ledger: SqliteLedgerStore,
        dispatcher: Dispatcher,
        config: WindbreakConfig,
        *,
        component: str,
    ) -> None:
        """Pick up where the ledger left off.

        Args:
            ledger: Where paydays are read from and sent messages are recorded.
            dispatcher: Sends a message to the owner.
            config: The loaded settings, which the statement needs.
            component: The label on this account's rows.
        """
        self._ledger = ledger
        self._dispatcher = dispatcher
        self._config = config
        self._component = component
        self._sent = {
            (row["kind"], row["about"]) for row in self._rows(OwnerMessageSent.__name__)
        }
        self._try_again_at: dict[str, int] = {}

    def run(self, now_epoch_s: int) -> None:
        """Send whatever has come due.

        Args:
            now_epoch_s: The current time.
        """
        today = datetime.fromtimestamp(now_epoch_s, UTC).date()
        self._remind_of_payday(now_epoch_s)
        self._send_statement(today, now_epoch_s)
        self._remind_of_keys(today, now_epoch_s)

    def _rows(self, event_type: str) -> list[dict[str, str]]:
        """Return this account's rows of one kind, newest first."""
        return [
            json.loads(record.payload_json)["data"]
            for record in self._ledger.iter_records_of_type_reversed(event_type)
            if record.component == self._component
        ]

    def _remind_of_payday(self, now_epoch_s: int) -> None:
        """Remind the owner of the newest payday, if that hasn't been done.

        Paydays that went by while the program was off arrive together, and only
        the newest of them is still worth a message.
        """
        for row in self._rows(_WAR_CHEST_EVENT_TYPE):
            if row["kind"] == "payday":
                words = _payday_words(
                    date.fromisoformat(row["on"]), int(row["amount_delta_micros"])
                )
                self.send_once(
                    "payday", row["on"], AlertType.PAYDAY_REMINDER, words, now_epoch_s
                )
                return

    def _send_statement(self, today: date, now_epoch_s: int) -> None:
        """Send the last full month's statement, if that hasn't been done."""
        month = last_full_month(today)
        about = month.isoformat()
        if ("statement", about) in self._sent or self._is_waiting(
            "statement", now_epoch_s
        ):
            return
        try:
            statement = build_monthly_statement(
                self._ledger.read_all(), month, today=today, config=self._config
            )
        except ValueError:
            # A statement that can't be made mustn't stop the bot from running.
            _LOGGER.exception("the statement for %s can't be added up", about)
            self._try_again_at["statement"] = now_epoch_s + _RETRY_AFTER_S
            return
        if statement is None:
            # Nothing had been paid in by then, and nothing will change that.
            self._sent.add(("statement", about))
            return
        words = render_monthly_statement(statement)
        self.send_once(
            "statement", about, AlertType.MONTHLY_STATEMENT, words, now_epoch_s
        )

    def _remind_of_keys(self, today: date, now_epoch_s: int) -> None:
        """Remind the owner of each key that is about to stop working."""
        for entry in self._config.ops.key_last_days:
            last_day = date.fromisoformat(entry.last_day)
            if today < last_day - _KEY_REMINDER:
                continue
            verb = "stops" if today <= last_day else "stopped"
            self.send_once(
                "key",
                f"{entry.key} {entry.last_day}",
                AlertType.KEY_ENDING,
                f"The key {entry.key} {verb} working after {last_day:%B} "
                f"{last_day.day}, {last_day.year}.",
                now_epoch_s,
            )

    def _is_waiting(self, kind: str, now_epoch_s: int) -> bool:
        """Say whether the last try failed too recently for another."""
        return now_epoch_s < self._try_again_at.get(kind, now_epoch_s)

    def send_once(
        self,
        kind: str,
        about: str,
        alert_type: AlertType,
        words: str,
        now_epoch_s: int,
    ) -> None:
        """Send one message and record it, unless it has been sent already.

        Args:
            kind: What sort of message it is, as :class:`OwnerMessageSent` has it.
            about: What tells it apart from others of its sort.
            alert_type: The alert to send it as.
            words: The message.
            now_epoch_s: The current time.
        """
        if (kind, about) in self._sent or self._is_waiting(kind, now_epoch_s):
            return
        # With no channel set up, the log is where the owner has asked for messages, so
        # one that went there counts as sent.
        event = self._dispatcher.dispatch(alert_type, words)
        if event.was_dropped:
            self._try_again_at[kind] = now_epoch_s + _RETRY_AFTER_S
            return
        self._ledger.append(
            OwnerMessageSent(component=self._component, kind=kind, about=about)
        )
        self._sent.add((kind, about))

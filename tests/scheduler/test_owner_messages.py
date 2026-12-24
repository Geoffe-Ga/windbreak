"""Each message that falls due by the calendar is sent once (issues #690, #693)."""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

import pytest

from windbreak.alerts import (
    AlertDispatcher,
    AlertType,
    LoggingLedgerWriter,
    SinkSendError,
)
from windbreak.alerts.delivery import DeliveryOutcome
from windbreak.config import KeyLastDay, OpsConfig, WindbreakConfig
from windbreak.ledger.events import ForecastCreated, WarChestAccounted
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.scheduler.owner_messages import OwnerMessages

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from windbreak.alerts import AlertSeverity

_HOUR_S = 3_600


class _Phone:
    """A channel that keeps what it was sent, and can be out of reach."""

    name = "phone"

    def __init__(self) -> None:
        """Start in reach, with nothing received."""
        self.out_of_reach = False
        self.tries = 0
        self.received: list[tuple[AlertType, str]] = []

    def send(
        self, alert_type: AlertType, severity: AlertSeverity, message: str
    ) -> None:
        """Keep one message, or refuse it."""
        del severity
        self.tries += 1
        if self.out_of_reach:
            raise SinkSendError(DeliveryOutcome.REFUSED, "no signal")
        self.received.append((alert_type, message))

    def kinds(self) -> list[AlertType]:
        """Return the kinds of message received, in order."""
        return [kind for kind, _ in self.received]


@pytest.fixture(name="store")
def _store(tmp_path: Path) -> Iterator[SqliteLedgerStore]:
    """Provide an empty ledger."""
    opened = SqliteLedgerStore(tmp_path / "ledger.db")
    yield opened
    opened.close()


@pytest.fixture(name="phone")
def _phone() -> _Phone:
    """The owner's phone."""
    return _Phone()


def _messages(
    store: SqliteLedgerStore, phone: _Phone, *keys: KeyLastDay
) -> OwnerMessages:
    """Build the sender, as a start of the program does."""
    return OwnerMessages(
        store,
        AlertDispatcher([phone], ledger_writer=LoggingLedgerWriter()),
        dataclasses.replace(WindbreakConfig(), ops=OpsConfig(key_last_days=keys)),
        component="scheduler",
    )


def _payday(store: SqliteLedgerStore, on: str, component: str = "scheduler") -> None:
    """Book one $100 payday."""
    store.append(
        WarChestAccounted(
            component=component,
            entry_id=f"payday-{on}",
            kind="payday",
            amount_delta_micros=100_000_000,
            on=on,
        )
    )


def _noon(month: int, day: int) -> int:
    """Return noon UTC on one day of 2027, in epoch seconds."""
    return int(datetime(2027, month, day, 12, tzinfo=UTC).timestamp())


def test_a_restart_repeats_nothing(store: SqliteLedgerStore, phone: _Phone) -> None:
    """The ledger remembers what was sent."""
    _payday(store, "2027-01-08")
    for _ in range(3):
        _messages(store, phone).run(_noon(2, 1))

    assert phone.kinds() == [AlertType.PAYDAY_REMINDER, AlertType.MONTHLY_STATEMENT]


def test_paydays_missed_while_off_are_one_reminder(
    store: SqliteLedgerStore, phone: _Phone
) -> None:
    """The newest is the only one still worth a message."""
    for on in ("2027-01-08", "2027-01-22", "2027-02-05"):
        _payday(store, on)

    _messages(store, phone).run(_noon(2, 6))

    reminders = [w for kind, w in phone.received if kind is AlertType.PAYDAY_REMINDER]
    assert len(reminders) == 1
    assert reminders[0].startswith("Payday, February 5.")


def test_a_message_that_didn_t_get_through_is_tried_an_hour_later(
    store: SqliteLedgerStore, phone: _Phone
) -> None:
    """Not on every beat, and not never."""
    _payday(store, "2027-01-08")
    messages = _messages(store, phone)
    phone.out_of_reach = True
    start = _noon(1, 8)
    messages.run(start)
    messages.run(start + 60)
    assert phone.tries == 1

    phone.out_of_reach = False
    messages.run(start + _HOUR_S)

    assert phone.kinds() == [AlertType.PAYDAY_REMINDER]


def test_no_statement_for_a_month_before_any_money(
    store: SqliteLedgerStore, phone: _Phone
) -> None:
    """There is nothing to say about it."""
    messages = _messages(store, phone)
    messages.run(_noon(1, 1))
    _payday(store, "2027-01-08")
    messages.run(_noon(1, 9))

    assert phone.kinds() == [AlertType.PAYDAY_REMINDER]


def test_another_program_s_payday_is_not_ours(
    store: SqliteLedgerStore, phone: _Phone
) -> None:
    """One ledger file can carry other accounts' rows."""
    _payday(store, "2027-01-08", component="somebody")

    _messages(store, phone).run(_noon(1, 9))

    assert phone.received == []


def test_a_statement_that_can_t_be_added_up_stops_nothing(
    store: SqliteLedgerStore, phone: _Phone, caplog: pytest.LogCaptureFixture
) -> None:
    """It's logged, and tried again an hour later."""
    _payday(store, "2027-01-08")
    bad = ForecastCreated(
        component="scheduler",
        forecast_id="f",
        market_ticker="A",
        probability_ppm=500_000,
        eligible_for_live=True,
        abstention_reason=None,
        research_cost_micros=0,
        market_price_baseline_pips=5_000,
    )
    del bad.payload["market_price_baseline_pips"]
    store.append(bad)
    messages = _messages(store, phone)

    messages.run(_noon(2, 1))
    messages.run(_noon(2, 1) + 60)

    assert phone.kinds() == [AlertType.PAYDAY_REMINDER]
    assert caplog.text.count("can't be added up") == 1
    assert date(2027, 1, 1).isoformat() in caplog.text


def test_a_key_is_said_to_be_ending_two_weeks_ahead(
    store: SqliteLedgerStore, phone: _Phone
) -> None:
    """Once, however often the program starts in those two weeks."""
    key = KeyLastDay("OPENAI_API_KEY", "2027-03-15")
    _messages(store, phone, key).run(_noon(2, 28))
    assert phone.received == []

    for day in (1, 2, 14):
        _messages(store, phone, key).run(_noon(3, day))

    assert phone.received == [
        (
            AlertType.KEY_ENDING,
            "The key OPENAI_API_KEY stops working after March 15, 2027.",
        )
    ]


def test_a_new_key_gets_a_reminder_of_its_own(
    store: SqliteLedgerStore, phone: _Phone
) -> None:
    """The old one's reminder doesn't count for it, and neither does another key's."""
    _messages(store, phone, KeyLastDay("A", "2027-03-15")).run(_noon(3, 5))
    _messages(
        store, phone, KeyLastDay("A", "2027-06-15"), KeyLastDay("B", "2027-06-15")
    ).run(_noon(6, 16))

    assert [words for _, words in phone.received] == [
        "The key A stops working after March 15, 2027.",
        "The key A stopped working after June 15, 2027.",
        "The key B stopped working after June 15, 2027.",
    ]

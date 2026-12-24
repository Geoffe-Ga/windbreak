"""Pretend paydays: the war chest, and the pocket the bot bets from (issue #665).

SPEC §1.3 keeps the money in two places. Each paycheck lands in the war chest,
which the bot can't reach. The pocket is the account the bot bets with, and only
so much is ever moved into it. This plays both parts in pretend money: it adds a
paycheck to the war chest on each payday, and moves what the limit allows into
the paper account.

The war chest exists only as entries on the ledger, so a restart picks it up
where it was. The pocket's side of a move is an ordinary cash movement, booked
and checked like any other (issue #663).

The limit counts money moved in and nothing else. Winnings stay in the pocket
without using it up, and a loss doesn't make room for more.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Final, Protocol

from windbreak.connector.models import CashMovement
from windbreak.ledger.events import WarChestAccounted
from windbreak.numeric import MoneyMicros

if TYPE_CHECKING:
    from collections.abc import Iterable

    from windbreak.config import SavingsConfig
    from windbreak.connector.models import BalanceSnapshot
    from windbreak.ledger.events import Event
    from windbreak.ledger.store import LedgerRecord

#: The two kinds of entry: a paycheck arriving, and money leaving for the pocket.
#: The second is public, because a restart looks for moves the pocket never got.
_PAYDAY: Final = "payday"
TO_POCKET: Final = "to_pocket"

#: The ledger ``event_type`` the war chest's entries carry.
_WAR_CHEST_EVENT_TYPE: Final = "WarChestAccounted"


class _Ledger(Protocol):
    """The ledger the war chest is kept on."""

    def append(self, event: Event) -> int:
        """Append ``event`` and return its sequence number."""
        ...

    def read_all(self) -> Iterable[LedgerRecord]:
        """Return every record, oldest first."""
        ...


class _Pocket(Protocol):
    """The paper account money is moved into."""

    @property
    def balances(self) -> BalanceSnapshot:
        """The account's opening balances."""
        ...

    def receive(self, movement: CashMovement) -> None:
        """Add one movement to the account."""
        ...


class SavingsPlan:
    """The pretend war chest and its paydays."""

    def __init__(
        self,
        settings: SavingsConfig,
        ledger: _Ledger,
        pocket: _Pocket,
        *,
        component: str,
    ) -> None:
        """Pick the plan up where the ledger left it.

        Args:
            settings: The paydays and the pocket's limit.
            ledger: Where the war chest's entries are kept.
            pocket: The paper account money is moved into.
            component: The label on this plan's entries. Rows with any other
                belong to another program sharing the ledger.

        Raises:
            ValueError: If a setting makes no sense.
        """
        self._first_payday = _checked(settings)
        self._settings = settings
        self._ledger = ledger
        self._pocket = pocket
        self._component = component
        self._paydays = 0
        self._moves = 0
        self._waiting = 0
        self._moved_in = pocket.balances.total.value
        for record in ledger.read_all():
            if (record.event_type, record.component) == (
                _WAR_CHEST_EVENT_TYPE,
                component,
            ):
                entry = json.loads(record.payload_json)["data"]
                self._count(entry["kind"], entry["amount_delta_micros"])

    @property
    def waiting_micros(self) -> int:
        """Return the money in the war chest, in micros."""
        return self._waiting

    def run(self, now_epoch_s: int) -> None:
        """Add every payday that has come, then fill the pocket to its limit.

        Args:
            now_epoch_s: The current time. A payday comes at the start of its
                day, in UTC, and one missed while the program was off arrives
                on the next call.
        """
        if self._first_payday is None:
            return
        now = datetime.fromtimestamp(now_epoch_s, UTC)
        while (due := self._next_payday(self._first_payday)) <= now.date():
            self._book(_PAYDAY, self._settings.payday_micros, due)
        room = self._settings.pretend_pocket_micros - self._moved_in
        amount = min(room, self._waiting)
        if amount > 0:
            entry_id = self._book(TO_POCKET, -amount, now.date())
            self._pocket.receive(
                CashMovement(
                    id=entry_id, kind="transfer", amount=MoneyMicros(amount), ts=now
                )
            )

    def _next_payday(self, first: date) -> date:
        """Return the date of the first payday that hasn't been added."""
        return first + timedelta(days=self._paydays * self._settings.payday_every_days)

    def _book(self, kind: str, delta: int, on: date) -> str:
        """Put one entry on the ledger, count it, and return its id.

        Args:
            kind: What the entry is.
            delta: The change in the war chest, in micros.
            on: The day it belongs to.

        Returns:
            The entry's id.
        """
        number = (self._paydays if kind == _PAYDAY else self._moves) + 1
        entry_id = f"{kind.replace('_', '-')}-{number}"
        self._ledger.append(
            WarChestAccounted(
                component=self._component,
                entry_id=entry_id,
                kind=kind,
                amount_delta_micros=delta,
                on=on.isoformat(),
            )
        )
        self._count(kind, delta)
        return entry_id

    def _count(self, kind: str, delta: int) -> None:
        """Bring the running figures up to date with one entry."""
        self._waiting += delta
        if kind == _PAYDAY:
            self._paydays += 1
        else:
            self._moves += 1
            self._moved_in -= delta


def money_outside_the_pocket(moved_in_micros: int, settings: SavingsConfig) -> int:
    """Return the part of the account's money the bot may not bet.

    The pocket is what was moved in, up to its limit, and whatever betting made
    of it since. Anything moved in past the limit is outside, so holding this
    much back is what enforces the limit. It doesn't change with a win or a loss.

    Args:
        moved_in_micros: The money the account opened with and has been paid
            since, less what was moved out. Interest and winnings don't count.
        settings: The pocket's limit.

    Returns:
        The amount to hold back, in micros.
    """
    return max(0, moved_in_micros - settings.pretend_pocket_micros)


def _checked(settings: SavingsConfig) -> date | None:
    """Return the first payday, refusing settings that make no sense.

    Args:
        settings: The savings settings.

    Returns:
        The first payday, or ``None`` when the plan is off.

    Raises:
        ValueError: Naming the setting that is wrong.
    """
    if settings.payday_micros <= 0:
        raise ValueError("savings.payday_micros must be more than 0")
    if settings.payday_every_days <= 0:
        raise ValueError("savings.payday_every_days must be more than 0")
    if settings.pretend_pocket_micros < 0:
        raise ValueError("savings.pretend_pocket_micros can't be less than 0")
    if settings.first_payday is None:
        return None
    try:
        return date.fromisoformat(settings.first_payday)
    except ValueError as error:
        raise ValueError(
            "savings.first_payday must be a date like 2027-01-08, "
            f"not {settings.first_payday!r}"
        ) from error

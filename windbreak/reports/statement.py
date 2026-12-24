"""The savings plan's statement: what was paid in, and where it is now (#662).

This is the plainest version of it: one page of sums over the whole ledger. The
monthly statement comes later, and replaces the wording here.

It reads only what the loop booked, so it says what the books say. Each amount
is rounded to the cent against the owner (money out up, money in down), and the
lines below are worked out from the rounded ones, so the page always adds up.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from windbreak.numeric import RoundingDirection, divide

if TYPE_CHECKING:
    from collections.abc import Iterable

    from windbreak.ledger.store import LedgerRecord

#: The component whose entries describe this account. One ledger file can carry
#: other processes' rows.
_BOOKKEEPER: Final = "scheduler"

#: Micros in one cent.
_MICROS_PER_CENT: Final = 10_000

#: What the owner is told on every statement (SPEC S1.3).
WARNING: Final = (
    "You can lose all of this money. This is not savings. "
    "Most AI traders tested in public have lost money."
)

#: What is said when there's nothing to make a statement of.
NOTHING_PAID_IN: Final = "Nothing has been paid in yet, so there's no statement."


@dataclass(frozen=True, slots=True)
class Statement:
    """Where the money that was paid in is now.

    Attributes:
        paid_in_micros: Everything paid in.
        spent_micros: What every bet so far cost, fees included.
        paid_out_micros: What settled bets paid.
        open_cost_micros: What the bets still open cost, fees included.
        bets_settled: How many markets with a bet on them have settled.
        bets_open: How many markets have a bet still open.
    """

    paid_in_micros: int
    spent_micros: int
    paid_out_micros: int
    open_cost_micros: int
    bets_settled: int
    bets_open: int

    @property
    def cash_micros(self) -> int:
        """Return the cash left, in micros."""
        return self.paid_in_micros - self.spent_micros + self.paid_out_micros

    @property
    def total_micros(self) -> int:
        """Return the cash plus the open bets at cost, in micros."""
        return self.cash_micros + self.open_cost_micros


def _booked(
    records: Iterable[LedgerRecord], event_type: str
) -> list[dict[str, object]]:
    """Return this account's booked entries of one kind, oldest first.

    Args:
        records: The ledger's records.
        event_type: The kind of entry wanted.

    Returns:
        Each entry's payload.
    """
    return [
        json.loads(record.payload_json)["data"]
        for record in records
        if record.event_type == event_type and record.component == _BOOKKEEPER
    ]


def _total(entries: Iterable[dict[str, object]]) -> int:
    """Return the entries' summed change in cash, in micros."""
    return sum(int(str(entry["cash_delta_micros"])) for entry in entries)


def build_statement(records: Iterable[LedgerRecord]) -> Statement | None:
    """Add up the ledger's booked entries.

    Args:
        records: The ledger's records, oldest first.

    Returns:
        The statement, or ``None`` when nothing has been paid in.
    """
    rows = tuple(records)
    paid_in = _booked(rows, "CashMovementAccounted")
    if not paid_in:
        return None
    fills = _booked(rows, "FillAccounted")
    settlements = _booked(rows, "SettlementAccounted")
    settled = {entry["ticker"] for entry in settlements}
    open_fills = [fill for fill in fills if fill["ticker"] not in settled]
    return Statement(
        paid_in_micros=_total(paid_in),
        spent_micros=-_total(fills),
        paid_out_micros=_total(settlements),
        open_cost_micros=-_total(open_fills),
        bets_settled=len(settled),
        bets_open=len({fill["ticker"] for fill in open_fills}),
    )


def _cents_out(micros: int) -> int:
    """Return money that left, in whole cents, rounded up."""
    return divide(micros, _MICROS_PER_CENT, rounding=RoundingDirection.OVERSTATE_COST)


def _cents_in(micros: int) -> int:
    """Return money that arrived, in whole cents, rounded down."""
    return divide(
        micros, _MICROS_PER_CENT, rounding=RoundingDirection.UNDERSTATE_EQUITY
    )


def _dollars(cents: int) -> str:
    """Word an amount of cents as dollars.

    Args:
        cents: The amount.

    Returns:
        The amount with a dollar sign, thousands separators and two decimals.
    """
    whole, part = divmod(abs(cents), 100)
    sign = "-" if cents < 0 else ""
    return f"{sign}${whole:,}.{part:02d}"


def _bets(count: int) -> str:
    """Word a number of bets."""
    return "1 bet" if count == 1 else f"{count} bets"


def render_statement(statement: Statement | None) -> str:
    """Word a statement as a short page.

    Args:
        statement: The sums, or ``None`` when nothing has been paid in.

    Returns:
        The page, without a trailing newline.
    """
    if statement is None:
        return NOTHING_PAID_IN
    paid_in = _cents_in(statement.paid_in_micros)
    spent = _cents_out(statement.spent_micros)
    paid_out = _cents_in(statement.paid_out_micros)
    open_cost = _cents_out(statement.open_cost_micros)
    cash = paid_in - spent + paid_out
    return "\n".join(
        (
            "Savings plan statement (pretend money)",
            f"Paid in: {_dollars(paid_in)}",
            f"Spent on bets, fees included: {_dollars(spent)}",
            f"Paid out by {_bets(statement.bets_settled)} that settled: "
            f"{_dollars(paid_out)}",
            f"Cash now: {_dollars(cash)}",
            f"In {_bets(statement.bets_open)} still open, at cost: "
            f"{_dollars(open_cost)}",
            f"Total: {_dollars(cash + open_cost)}",
            WARNING,
        )
    )

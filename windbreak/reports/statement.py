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

from windbreak.numeric import (
    MICROS_PER_CENT,
    RoundingDirection,
    divide,
    format_cents,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from windbreak.ledger.store import LedgerRecord

#: The component whose entries describe this account. One ledger file can carry
#: other processes' rows.
_BOOKKEEPER: Final = "scheduler"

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
        paid_in_micros: Everything paid in, less what was moved out.
        waiting_micros: The part of it still in the war chest, which the bot
            can't bet with.
        interest_micros: Interest on the cash.
        spent_micros: What every bet so far cost, fees included.
        paid_out_micros: What settled bets paid.
        open_cost_micros: What the bets still open cost, fees included.
        bets_settled: How many markets with a bet on them have settled.
        bets_open: How many markets have a bet still open.
    """

    paid_in_micros: int
    waiting_micros: int
    interest_micros: int
    spent_micros: int
    paid_out_micros: int
    open_cost_micros: int
    bets_settled: int
    bets_open: int

    @property
    def cash_micros(self) -> int:
        """Return the cash the bot can bet with, in micros."""
        return (
            self.paid_in_micros
            - self.waiting_micros
            + self.interest_micros
            - self.spent_micros
            + self.paid_out_micros
        )

    @property
    def total_micros(self) -> int:
        """Return the cash, the open bets at cost and what waits, in micros."""
        return self.cash_micros + self.open_cost_micros + self.waiting_micros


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


def _total(entries: Iterable[dict[str, object]], key: str = "cash_delta_micros") -> int:
    """Return the entries' summed change in money, in micros."""
    return sum(int(str(entry[key])) for entry in entries)


def _tickers(entries: Iterable[dict[str, object]]) -> set[object]:
    """Return the markets the entries are about."""
    return {entry["ticker"] for entry in entries}


def build_statement(records: Iterable[LedgerRecord]) -> Statement | None:
    """Add up the ledger's booked entries.

    Args:
        records: The ledger's records, oldest first.

    Returns:
        The statement, or ``None`` when no money has come in.
    """
    rows = tuple(records)
    movements = _booked(rows, "CashMovementAccounted")
    war_chest = _booked(rows, "WarChestAccounted")
    if not movements and not war_chest:
        return None
    waiting = _total(war_chest, "amount_delta_micros")
    interest = [entry for entry in movements if entry["kind"] == "interest"]
    paid_in = [entry for entry in movements if entry["kind"] != "interest"]
    fills = _booked(rows, "FillAccounted")
    settlements = _booked(rows, "SettlementAccounted")
    settled = _tickers(settlements) & _tickers(fills)
    open_fills = [fill for fill in fills if fill["ticker"] not in settled]
    return Statement(
        paid_in_micros=_total(paid_in) + waiting,
        waiting_micros=waiting,
        interest_micros=_total(interest),
        spent_micros=-_total(fills),
        paid_out_micros=_total(settlements),
        open_cost_micros=-_total(open_fills),
        bets_settled=len(settled),
        bets_open=len(_tickers(open_fills)),
    )


def _cents_out(micros: int) -> int:
    """Return money that left, in whole cents, rounded up."""
    return divide(micros, MICROS_PER_CENT, rounding=RoundingDirection.OVERSTATE_COST)


def _cents_in(micros: int) -> int:
    """Return money that arrived, in whole cents, rounded down."""
    return divide(micros, MICROS_PER_CENT, rounding=RoundingDirection.UNDERSTATE_EQUITY)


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
    waiting = _cents_in(statement.waiting_micros)
    interest = _cents_in(statement.interest_micros)
    spent = _cents_out(statement.spent_micros)
    paid_out = _cents_in(statement.paid_out_micros)
    open_cost = _cents_out(statement.open_cost_micros)
    cash = paid_in - waiting + interest - spent + paid_out
    return "\n".join(
        (
            "Savings plan statement (pretend money)",
            f"Paid in: {format_cents(paid_in)}",
            f"Waiting in the war chest: {format_cents(waiting)}",
            f"Interest: {format_cents(interest)}",
            f"Spent on bets, fees included: {format_cents(spent)}",
            f"Paid out by {_bets(statement.bets_settled)} that settled: "
            f"{format_cents(paid_out)}",
            f"Cash now: {format_cents(cash)}",
            f"In {_bets(statement.bets_open)} still open, at cost: "
            f"{format_cents(open_cost)}",
            f"Total: {format_cents(cash + open_cost + waiting)}",
            WARNING,
        )
    )

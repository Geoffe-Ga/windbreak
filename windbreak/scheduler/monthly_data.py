"""Work out the monthly statement's figures from the ledger (issue #674)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import TYPE_CHECKING, Final

from windbreak.reports.books import read_books
from windbreak.reports.monthly import (
    MonthlyStatement,
    work_out_results,
    worth_in_savings,
)
from windbreak.scheduler.weekly_data import bill_between, score_so_far

if TYPE_CHECKING:
    from windbreak.config import WindbreakConfig
    from windbreak.ledger.store import LedgerRecord
    from windbreak.reports.books import Entry

#: Before any entry a ledger can hold.
_THE_START: Final = date.min

#: A stretch of days that always reaches the next month from the first of one.
_PAST_THE_MONTH: Final = timedelta(days=31)


def month_after(month: date) -> date:
    """Return the first day of the month after the one a day is in."""
    return (month.replace(day=1) + _PAST_THE_MONTH).replace(day=1)


def last_full_month(today: date) -> date:
    """Return the first day of the last month that has ended."""
    return (today.replace(day=1) - timedelta(days=1)).replace(day=1)


def _still_needed(
    records: list[LedgerRecord], config: WindbreakConfig
) -> tuple[str, ...]:
    """Say what the bot waits for before real money (SPEC S1.3).

    Args:
        records: The full ledger read.
        config: The loaded settings.

    Returns:
        One phrase for each condition that isn't met, as far as the program knows.
    """
    needed = []
    score, enough = score_so_far(records)
    scored = 0 if score is None else score.markets
    if scored < enough:
        needed.append(f"{enough} forecasts scored: {scored} so far")
    if score is None or score.blend_brier_ppm > score.price_brier_ppm:
        needed.append(
            "The AI blended with the price scoring at least as well as the price alone"
        )
    needed.append(
        "30 days in a row with no help, with a payday and a payout in them: "
        "nothing counts these yet"
    )
    if not config.exchange.trading_permission.categories:
        needed.append("You saying which markets you're allowed to trade")
    needed.append("You turning it on")
    return tuple(needed)


def _paid_in(entries: list[Entry], since: date) -> int:
    """Add up the money paid in from one day on, wherever it went."""
    return sum(
        entry.amount_micros
        for entry in entries
        if entry.kind in ("moved", "war_chest") and entry.at.date() >= since
    )


def _open_bets(entries: list[Entry]) -> list[Entry]:
    """Return the bets on markets that haven't paid out."""
    settled = {entry.market for entry in entries if entry.kind == "payout"}
    return [
        entry
        for entry in entries
        if entry.kind == "bet" and entry.market not in settled
    ]


def build_monthly_statement(
    records: list[LedgerRecord],
    month: date,
    *,
    today: date,
    config: WindbreakConfig,
) -> MonthlyStatement | None:
    """Work out one month's statement from the ledger.

    Each entry belongs to the UTC day it happened on. What is still needed is as
    things stand now, whatever the month.

    Args:
        records: The full ledger read, in append order.
        month: Any day of the month wanted.
        today: The day the statement is written.
        config: The loaded settings, for the savings rate and the owner's word on
            what they may trade.

    Returns:
        The statement, or ``None`` when no money had come in by the end of it.

    Raises:
        ValueError: If the ledger holds a row the scores can't be made from; see
            :func:`~windbreak.scheduler.weekly_data.weekly_report_body`.
    """
    first, next_month = month.replace(day=1), month_after(month)
    end = min(next_month, today + timedelta(days=1))
    entries = [entry for entry in read_books(records) if entry.at.date() < end]
    if not any(entry.kind in ("moved", "war_chest") for entry in entries):
        return None
    open_bets = _open_bets(entries)
    last = end - timedelta(days=1)
    return MonthlyStatement(
        month=first,
        over=end == next_month,
        paid_in_micros=_paid_in(entries, _THE_START),
        paid_in_this_month_micros=_paid_in(entries, first),
        waiting_micros=sum(
            entry.amount_micros for entry in entries if entry.kind == "war_chest"
        ),
        open_bets=len({entry.market for entry in open_bets}),
        open_cost_micros=-sum(entry.amount_micros for entry in open_bets),
        this_month=work_out_results(
            entries, first, end, bill_micros=bill_between(records, first, last)
        ),
        since_start=work_out_results(
            entries,
            _THE_START,
            end,
            bill_micros=bill_between(records, _THE_START, last),
        ),
        savings_micros=worth_in_savings(
            entries, end, rate_ppm=config.risk.idle_cash_apr_ppm
        ),
        savings_rate_ppm=config.risk.idle_cash_apr_ppm,
        still_needed=_still_needed(records, config),
    )

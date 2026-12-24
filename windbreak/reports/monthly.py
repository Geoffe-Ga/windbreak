"""The monthly statement: one page a tired person can read on a phone (issue #674).

It opens with the warning from SPEC S1.3 and the month's result, in the same words
whether the month went well or badly. The figures come from
:mod:`windbreak.reports.books`, so each one is the ledger's.

Every amount is worked out exactly and rounded once, to the cent and against the
owner: gains down, losses and costs up. So each one matches the ledger to the cent,
and adding up the rounded ones by hand can come out a cent apart.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Final

from windbreak.numeric import (
    MICROS_PER_CENT,
    RoundingDirection,
    divide,
    exact_text,
    format_cents,
)
from windbreak.reports.statement import WARNING

if TYPE_CHECKING:
    from collections.abc import Iterable

    from windbreak.reports.books import Entry

#: Millionths in a whole.
_PPM: Final = 1_000_000

#: Micros in one dollar.
_MICROS_PER_DOLLAR: Final = 1_000_000

#: What a year of a rate given in millionths comes to in days.
_PPM_DAYS_PER_YEAR: Final = 365 * _PPM

#: How many decimals turn millionths into percent.
_PERCENT_PLACES: Final = 4


@dataclass(frozen=True, slots=True)
class Results:
    """What betting came to over some stretch of time.

    Attributes:
        won_bets: Markets that paid more than the bets on them cost.
        won_micros: How much more, in all.
        lost_bets: Markets that paid less than the bets on them cost.
        lost_micros: How much less, in all.
        interest_micros: Interest on the cash.
        bill_micros: What the AI and its research cost.
    """

    won_bets: int
    won_micros: int
    lost_bets: int
    lost_micros: int
    interest_micros: int
    bill_micros: int

    @property
    def before_bill_micros(self) -> int:
        """Return the result before the AI bill."""
        return self.won_micros - self.lost_micros + self.interest_micros

    @property
    def after_bill_micros(self) -> int:
        """Return the result after the AI bill."""
        return self.before_bill_micros - self.bill_micros


@dataclass(frozen=True, slots=True)
class MonthlyStatement:
    """One month's figures, and how things stood when it ended.

    Attributes:
        month: The first day of the month.
        over: Whether the month has ended.
        paid_in_micros: Everything paid in by then.
        paid_in_this_month_micros: The part of it that came this month.
        taken_out_micros: What the owner has moved out of the pocket by then.
        waiting_micros: The part of it in the war chest, which the bot can't use.
        open_bets: Markets with a bet that hadn't finished.
        open_cost_micros: What those bets cost, fees included.
        this_month: What the month's betting came to.
        since_start: What all of it came to.
        savings_micros: What the money paid in would be worth in a savings account.
        savings_rate_ppm: The yearly rate that account pays.
        still_needed: What the bot waits for before the next step, in words.
        take_out_micros: How much of the gain to suggest moving to real savings;
            zero when the account isn't far enough ahead.
    """

    month: date
    over: bool
    paid_in_micros: int
    paid_in_this_month_micros: int
    taken_out_micros: int
    waiting_micros: int
    open_bets: int
    open_cost_micros: int
    this_month: Results
    since_start: Results
    savings_micros: int
    savings_rate_ppm: int
    still_needed: tuple[str, ...]
    take_out_micros: int = 0

    @property
    def held_micros(self) -> int:
        """Return what the pocket and the war chest hold, open bets at cost."""
        return (
            self.paid_in_micros
            - self.taken_out_micros
            + self.since_start.before_bill_micros
        )


def _cents_up(micros: int) -> int:
    """Return money that left, in whole cents, rounded up."""
    return divide(micros, MICROS_PER_CENT, rounding=RoundingDirection.OVERSTATE_COST)


def _cents_down(micros: int) -> int:
    """Return money that is there, in whole cents, rounded down."""
    return divide(micros, MICROS_PER_CENT, rounding=RoundingDirection.UNDERSTATE_EQUITY)


def _market_results(
    entries: Iterable[Entry], first: date, end: date
) -> tuple[int, ...]:
    """Return what each market that paid out in a stretch of time came to.

    The first payout settles a market, and brings in everything its bets cost. A
    later one corrects it, and counts by itself in the month it came.

    Args:
        entries: Everything booked, oldest first.
        first: The first day.
        end: The day after the last.

    Returns:
        One result for each such market, in micros.
    """
    unsettled: dict[str, int] = {}
    results: dict[str, int] = {}
    for entry in entries:
        if entry.kind == "bet":
            unsettled[entry.market] = (
                unsettled.get(entry.market, 0) + entry.amount_micros
            )
        elif entry.kind == "payout":
            net = entry.amount_micros + unsettled.pop(entry.market, 0)
            if first <= entry.at.date() < end:
                results[entry.market] = results.get(entry.market, 0) + net
    return tuple(results.values())


def work_out_results(
    entries: Iterable[Entry], first: date, end: date, *, bill_micros: int
) -> Results:
    """Add up what betting came to over some stretch of time.

    Args:
        entries: Everything booked, oldest first.
        first: The first day.
        end: The day after the last.
        bill_micros: What the AI cost over the same days.

    Returns:
        The results.
    """
    rows = tuple(entries)
    markets = _market_results(rows, first, end)
    won = [net for net in markets if net > 0]
    lost = [-net for net in markets if net < 0]
    interest = sum(
        entry.amount_micros
        for entry in rows
        if entry.kind == "interest" and first <= entry.at.date() < end
    )
    return Results(
        won_bets=len(won),
        won_micros=sum(won),
        lost_bets=len(lost),
        lost_micros=sum(lost),
        interest_micros=interest,
        bill_micros=bill_micros,
    )


def worth_in_savings(entries: Iterable[Entry], end: date, *, rate_ppm: int) -> int:
    """Return what the money paid in would be worth in a savings account.

    Each payment earns from the day it came, and interest is added every day.

    Args:
        entries: Everything booked, oldest first.
        end: The day to work it out for.
        rate_ppm: The account's yearly rate, in millionths.

    Returns:
        The amount, in micros, each day's interest rounded down.
    """
    paid_in: dict[date, int] = {}
    for entry in entries:
        if entry.kind in ("moved", "war_chest") and entry.at.date() < end:
            day = entry.at.date()
            paid_in[day] = paid_in.get(day, 0) + entry.amount_micros
    worth = 0
    day = min(paid_in, default=end)
    while day < end:
        worth += paid_in.get(day, 0)
        worth += divide(
            worth * rate_ppm,
            _PPM_DAYS_PER_YEAR,
            rounding=RoundingDirection.UNDERSTATE_EQUITY,
        )
        day += timedelta(days=1)
    return worth


def _down(micros: int) -> str:
    """Word money that is there, rounded down to the cent."""
    return format_cents(_cents_down(micros))


def gain_to_take_out(
    gain_micros: int, cash_micros: int, *, enough_micros: int, share_ppm: int
) -> int:
    """Work out how much of a gain to suggest taking out (issue #691).

    Args:
        gain_micros: The gain still in the account.
        cash_micros: The cash that isn't in a bet.
        enough_micros: How big the gain has to be before anything is suggested.
        share_ppm: The share of it to suggest, in millionths.

    Returns:
        Whole dollars, in micros, and never more than the cash; zero when the gain
        isn't big enough.
    """
    if gain_micros < enough_micros:
        return 0
    share = min(gain_micros * share_ppm // _PPM, cash_micros)
    return max(share, 0) // _MICROS_PER_DOLLAR * _MICROS_PER_DOLLAR


def _bets(count: int) -> str:
    """Word a number of bets."""
    return "1 bet" if count == 1 else f"{count} bets"


def _up_or_down(micros: int) -> str:
    """Word a result, the same way whichever side of zero it is on."""
    cents = _cents_down(micros)
    if cents == 0:
        return "even"
    return f"{'up' if cents > 0 else 'down'} {format_cents(abs(cents))}"


def _bill_lines(results: Results) -> tuple[str, ...]:
    """Word a result before and after the AI bill."""
    return (
        f"- Before the AI bill: {_up_or_down(results.before_bill_micros)}",
        f"- AI bill: {format_cents(_cents_up(results.bill_micros))}",
        f"- After the AI bill: {_up_or_down(results.after_bill_micros)}",
    )


def _money_lines(statement: MonthlyStatement) -> tuple[str, ...]:
    """Word where the money is."""
    pocket = _down(statement.held_micros - statement.waiting_micros)
    if statement.open_bets:
        cost = format_cents(_cents_up(statement.open_cost_micros))
        pocket += f", {cost} of it in {_bets(statement.open_bets)} not finished"
    taken_out = statement.taken_out_micros
    return (
        f"- Paid in: {_down(statement.paid_in_micros)}, "
        f"{_down(statement.paid_in_this_month_micros)} of it this month",
        *((f"- Taken out: {_down(taken_out)}",) if taken_out else ()),
        f"- In the pocket: {pocket}",
        f"- Waiting in the war chest: {_down(statement.waiting_micros)}",
        f"- Pocket and war chest together: {_down(statement.held_micros)}",
    )


def _nudge_lines(statement: MonthlyStatement) -> tuple[str, ...]:
    """Suggest taking some of the gain out, when there is enough of it."""
    if not statement.take_out_micros:
        return ()
    return (
        "",
        f"You're well ahead. Think about moving {_down(statement.take_out_micros)} "
        "of the gain to a real savings account. Only you can move it.",
    )


def render_monthly_statement(statement: MonthlyStatement) -> str:
    """Word a month's statement, short enough for a phone.

    Args:
        statement: The figures.

    Returns:
        The page, without a trailing newline.
    """
    month = statement.this_month
    percent = exact_text(statement.savings_rate_ppm, _PERCENT_PLACES)
    rate = percent.rstrip("0").rstrip(".")
    so_far = "" if statement.over else ", so far"
    lines = [
        WARNING,
        "",
        f"# {statement.month:%B %Y}{so_far} (pretend money)",
        "",
        f"The month: {_up_or_down(month.after_bill_micros)} after the AI bill.",
        "",
        "Where the money is:",
        "",
        *_money_lines(statement),
        "",
        "This month:",
        "",
        f"- Won: {_down(month.won_micros)} on {_bets(month.won_bets)}",
        f"- Lost: {format_cents(_cents_up(month.lost_micros))} on "
        f"{_bets(month.lost_bets)}",
        f"- Interest: {_down(month.interest_micros)}",
        *_bill_lines(month),
        "",
        "Since the start:",
        "",
        *_bill_lines(statement.since_start),
        f"- What you paid in, in a savings account at {rate}%: "
        f"{_down(statement.savings_micros)}",
        *_nudge_lines(statement),
    ]
    if statement.still_needed:
        lines += ["", "Still needed before the next step:", ""]
        lines += [f"- {item}" for item in statement.still_needed]
    return "\n".join(lines)

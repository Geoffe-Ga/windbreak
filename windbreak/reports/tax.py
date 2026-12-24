"""One year of bets, fees, payouts and interest, for tax time (issue #694).

The file is a plain table a spreadsheet can open, with what it is and its totals at
the top. Every amount is exact: nothing is rounded, so the rows add up to the books.

It lists what the ledger booked. When the exchange's own records are given too, the
file says market by market where the two differ, or that they agree. It never
corrects one from the other.
"""

from __future__ import annotations

import csv
import io
from typing import TYPE_CHECKING, Final

from windbreak.numeric import exact_text
from windbreak.reports.books import RESULT_KINDS

if TYPE_CHECKING:
    from collections.abc import Iterable

    from windbreak.connector.models import SettledMarket
    from windbreak.reports.books import Entry, Kind

#: What the file is not, said at the top of every one.
NOT_TAX_ADVICE: Final = (
    "This is not tax advice. It lists what the bot's own books say happened. "
    "Ask a tax professional what to report."
)

#: The money every account runs on so far.
PRETEND: Final = "This is pretend money. None of it was won, lost or earned."

#: Which day a row falls on.
_DATES: Final = (
    "Dates are in UTC, so something late on December 31 can fall in the next year."
)

#: What is said when nobody asked the exchange.
_NOT_COMPARED: Final = "These figures weren't compared with the exchange's records."

#: The table's columns.
COLUMNS: Final = (
    "Date",
    "What",
    "Market",
    "Side",
    "Contracts",
    "Price each",
    "Cost",
    "Fee",
    "Money in or out",
)

#: How many decimals each unit is worth.
_MICROS: Final = 6
_PIPS: Final = 4
_CENTIS: Final = 2


def _sum(amounts: Iterable[int | None]) -> int:
    """Add up the amounts that are known."""
    return sum(amount for amount in amounts if amount is not None)


def _booked_market(entries: tuple[Entry, ...], ticker: str) -> tuple[int, int, int]:
    """Return one market's cost, fees and payout by the books, in micros."""
    mine = [entry for entry in entries if entry.market == ticker]
    bets = [entry for entry in mine if entry.kind == "bet"]
    fees = _sum(entry.fee_micros for entry in bets)
    spent = -sum(entry.amount_micros for entry in bets)
    paid = sum(entry.amount_micros for entry in mine if entry.kind == "payout")
    return spent - fees, fees, paid


def compare_with_exchange(
    entries: tuple[Entry, ...], year: int, settled: Iterable[SettledMarket]
) -> tuple[str, ...]:
    """Hold the books against the exchange's own records of one year.

    Only markets that settled that year are compared, each over its whole life,
    since that is how the exchange records them.

    Args:
        entries: Every entry on the ledger, of any year.
        year: The year the markets settled in.
        settled: What the exchange says each one came to.

    Returns:
        One sentence for each difference; empty when the two agree.
    """
    booked = {
        entry.market
        for entry in entries
        if entry.kind == "payout" and entry.at.year == year
    }
    theirs = {market.ticker: market for market in settled}
    found = [
        f"{ticker} is only in the bot's books, not in the exchange's records."
        for ticker in sorted(booked - theirs.keys())
    ]
    found += [
        f"{ticker} is only in the exchange's records, not in the bot's books."
        for ticker in sorted(theirs.keys() - booked)
    ]
    for ticker in sorted(booked & theirs.keys()):
        market = theirs[ticker]
        exchange = (market.cost.value, market.fees.value, market.payout.value)
        books = _booked_market(entries, ticker)
        found += [
            f"{ticker}: the {name} is {exact_text(ours, _MICROS)} dollars in the "
            f"bot's books and {exact_text(other, _MICROS)} in the exchange's records."
            for name, ours, other in zip(
                ("cost", "fee", "payout"), books, exchange, strict=True
            )
            if ours != other
        ]
    return tuple(found)


def _comparison(differences: tuple[str, ...] | None) -> tuple[str, ...]:
    """Word what the comparison came to.

    Args:
        differences: What was found, or ``None`` when nothing was compared.

    Returns:
        The sentences.
    """
    if differences is None:
        return (_NOT_COMPARED,)
    verdict = (
        "The exchange's records differ here:"
        if differences
        else "The bets, fees and payouts match the exchange's records."
    )
    return (verdict, *differences, "The exchange doesn't list interest to compare.")


def _money(micros: int | None) -> str:
    """Write an amount, or nothing when it isn't known."""
    return "" if micros is None else exact_text(micros, _MICROS)


def _row(entry: Entry) -> tuple[str, ...]:
    """Write one entry as the table's columns."""
    bet = entry.kind == "bet"
    return (
        entry.at.date().isoformat(),
        entry.kind,
        entry.market,
        ("yes" if entry.contracts_centis > 0 else "no") if bet else "",
        exact_text(abs(entry.contracts_centis), _CENTIS) if bet else "",
        exact_text(entry.price_pips, _PIPS) if entry.price_pips else "",
        _money(entry.cost_micros),
        _money(entry.fee_micros),
        _money(entry.amount_micros),
    )


def _amount(entries: tuple[Entry, ...], kind: Kind) -> int:
    """Add up one kind of money, in micros."""
    return sum(entry.amount_micros for entry in entries if entry.kind == kind)


def _totals(entries: tuple[Entry, ...]) -> list[tuple[str, ...]]:
    """Add up the year, one row for each kind of money."""
    fees = [entry.fee_micros for entry in entries if entry.kind == "bet"]
    rows: list[tuple[str, ...]] = [
        ("Spent on bets, fees included", _money(-_amount(entries, "bet"))),
        ("Fees", _money(_sum(fees))),
        ("Payouts", _money(_amount(entries, "payout"))),
        ("Interest", _money(_amount(entries, "interest"))),
    ]
    if None in fees:
        rows.append((f"Bets booked without their fee shown apart: {fees.count(None)}",))
    return rows


def render_tax_records(
    entries: tuple[Entry, ...], year: int, differences: tuple[str, ...] | None = None
) -> str | None:
    """Write one year as a table.

    Args:
        entries: Every entry on the ledger, of any year.
        year: The year wanted.
        differences: What :func:`compare_with_exchange` found, or ``None`` when the
            exchange wasn't asked.

    Returns:
        The file's text, or ``None`` when nothing happened that year. Money paid
        in or taken out isn't a gain or a loss, so it isn't in the file.
    """
    mine = tuple(
        entry
        for entry in entries
        if entry.at.year == year and entry.kind in RESULT_KINDS
    )
    if not mine:
        return None
    text = io.StringIO()
    table = csv.writer(text, lineterminator="\n")
    notes = (NOT_TAX_ADVICE, PRETEND, _DATES, *_comparison(differences))
    table.writerow((f"Betting records for {year}, in dollars",))
    table.writerows((note,) for note in notes)
    table.writerow(())
    table.writerows(_totals(mine))
    table.writerow(())
    table.writerow(COLUMNS)
    table.writerows(_row(entry) for entry in mine)
    return text.getvalue()

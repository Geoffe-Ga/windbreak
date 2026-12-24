"""The monthly statement's figures and words (issue #674)."""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from windbreak.config.schema import (
    ExchangeConfig,
    TradingPermission,
    WindbreakConfig,
)
from windbreak.evaluation.ingest import MarketResolved
from windbreak.evaluation.resolution import ResolutionOutcome
from windbreak.ledger.events import (
    CashMovementAccounted,
    ConfigLoaded,
    FillAccounted,
    ForecastCreated,
    SettlementAccounted,
    WarChestAccounted,
)
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.main import main
from windbreak.reports.books import read_books
from windbreak.reports.monthly import render_monthly_statement, worth_in_savings
from windbreak.reports.statement import NOTHING_PAID_IN, WARNING, build_statement
from windbreak.scheduler.monthly_data import build_monthly_statement, last_full_month
from windbreak.scheduler.research_spend import ResearchSpendRecorded

if TYPE_CHECKING:
    from pathlib import Path

    from windbreak.ledger.events import Event
    from windbreak.reports.monthly import MonthlyStatement

_JULY = date(2027, 7, 1)
_TODAY = date(2027, 8, 3)


def _at(day: int, month: int = 7) -> str:
    """Return noon UTC on one day of 2027."""
    return datetime(2027, month, day, 12, tzinfo=UTC).isoformat()


def _payday(day: int, month: int = 7, *, to_pocket: int = 100) -> tuple[Event, ...]:
    """Build a $100 payday, and the move of some of it to the pocket."""
    on = date(2027, month, day).isoformat()
    moved = to_pocket * 1_000_000
    return (
        WarChestAccounted(
            component="scheduler",
            entry_id=f"payday-{on}",
            kind="payday",
            amount_delta_micros=100_000_000,
            on=on,
        ),
        WarChestAccounted(
            component="scheduler",
            entry_id=f"to-pocket-{on}",
            kind="to_pocket",
            amount_delta_micros=-moved,
            on=on,
        ),
        CashMovementAccounted(
            component="scheduler",
            movement_id=f"to-pocket-{on}",
            kind="transfer",
            cash_delta_micros=moved,
            happened_at=_at(day, month),
        ),
    )


def _bet(ticker: str, cost: int, day: int, month: int = 7) -> FillAccounted:
    """Build one bet."""
    return FillAccounted(
        component="scheduler",
        fill_id=f"{ticker}-{month}-{day}",
        ticker=ticker,
        cash_delta_micros=-cost,
        position_delta_centis=100,
        happened_at=_at(day, month),
    )


def _paid(ticker: str, amount: int, day: int, month: int = 7) -> SettlementAccounted:
    """Build one payout."""
    return SettlementAccounted(
        component="scheduler",
        settlement_id=f"{ticker}-{month}-{day}",
        ticker=ticker,
        result="yes",
        cash_delta_micros=amount,
        position_delta_centis=0,
        happened_at=_at(day, month),
    )


def _interest(amount: int, day: int) -> CashMovementAccounted:
    """Build an interest payment in July."""
    return CashMovementAccounted(
        component="scheduler",
        movement_id=f"interest-{day}",
        kind="interest",
        cash_delta_micros=amount,
        happened_at=_at(day),
    )


def _bill(amount: int, day: int, month: int = 7) -> ResearchSpendRecorded:
    """Build one charge for the AI."""
    return ResearchSpendRecorded(
        component="scheduler",
        market_ticker="ANY",
        utc_day=date(2027, month, day).isoformat(),
        cost_micros=amount,
    )


@pytest.fixture(name="ledger")
def _ledger(tmp_path: Path) -> Path:
    """Name a ledger file nothing has written yet."""
    return tmp_path / "ledger.db"


def _write(path: Path, *events: Event) -> None:
    """Append events to a ledger, starting it as a run does."""
    store = SqliteLedgerStore(path)
    if not store.read_all():
        store.append(ConfigLoaded(component="c", config_hash="h", diff={}))
    for event in events:
        store.append(event)
    store.close()


def _statement(
    path: Path,
    month: date = _JULY,
    *,
    today: date = _TODAY,
    config: WindbreakConfig | None = None,
) -> MonthlyStatement | None:
    """Work out one month's statement."""
    store = SqliteLedgerStore(path)
    try:
        return build_monthly_statement(
            store.read_all(), month, today=today, config=config or WindbreakConfig()
        )
    finally:
        store.close()


def _page(path: Path, month: date = _JULY, *, today: date = _TODAY) -> str:
    """Word one month's statement."""
    statement = _statement(path, month, today=today)
    assert statement is not None
    return render_monthly_statement(statement)


def test_a_month_on_one_page(ledger: Path) -> None:
    """Every figure the issue asks for, in the order a person needs them."""
    _write(
        ledger,
        *_payday(20, 6),
        _bet("JUNE", 5_000_000, 21, 6),
        _bill(2_000_000, 21, 6),
        *_payday(4),
        _paid("JUNE", 9_000_000, 5),
        _bet("LOST", 3_000_000, 6),
        _paid("LOST", 0, 8),
        _bet("OPEN", 4_000_000, 9),
        *_payday(18, to_pocket=0),
        _interest(250_000, 31),
        _bill(1_500_000, 6),
        # Next month's news isn't in this month's statement.
        _paid("OPEN", 10_000_000, 1, 8),
        _bill(9_000_000, 1, 8),
    )

    page = _page(ledger)

    assert page.splitlines() == [
        WARNING,
        "",
        "# July 2027 (pretend money)",
        "",
        "The month: down $0.25 after the AI bill.",
        "",
        "Where the money is:",
        "",
        "- Paid in: $300.00, $200.00 of it this month",
        "- In the pocket: $201.25, $4.00 of it in 1 bet not finished",
        "- Waiting in the war chest: $100.00",
        "- Pocket and war chest together: $301.25",
        "",
        "This month:",
        "",
        "- Won: $4.00 on 1 bet",
        "- Lost: $3.00 on 1 bet",
        "- Interest: $0.25",
        "- Before the AI bill: up $1.25",
        "- AI bill: $1.50",
        "- After the AI bill: down $0.25",
        "",
        "Since the start:",
        "",
        "- Before the AI bill: up $1.25",
        "- AI bill: $3.50",
        "- After the AI bill: down $2.25",
        "- What you paid in, in a savings account at 4%: $300.92",
        "",
        "Still needed before the next step:",
        "",
        "- 100 forecasts scored: 0 so far",
        "- The AI blended with the price scoring at least as well as the price alone",
        "- 30 days in a row with no help, with a payday and a payout in them: "
        "nothing counts these yet",
        "- You saying which markets you're allowed to trade",
        "- You turning it on",
    ]


def test_a_losing_month_is_said_as_plainly_as_a_winning_one(tmp_path: Path) -> None:
    """The two pages differ only in the word and the figures."""
    pages = {}
    for name, payout in (("won", 6_000_000), ("lost", 0)):
        path = tmp_path / f"{name}.db"
        _write(path, *_payday(1), _bet("A", 3_000_000, 2), _paid("A", payout, 3))
        pages[name] = _page(path).splitlines()

    assert "The month: up $3.00 after the AI bill." in pages["won"]
    assert "The month: down $3.00 after the AI bill." in pages["lost"]
    assert len(pages["won"]) == len(pages["lost"])
    assert pages["won"][0] == pages["lost"][0] == WARNING


def test_the_figures_match_the_books(ledger: Path) -> None:
    """The running statement adds the same ledger up another way."""
    _write(
        ledger,
        *_payday(1),
        *_payday(15, to_pocket=40),
        _bet("A", 3_333_333, 2),
        _bet("A", 1_111_111, 3),
        _paid("A", 6_000_001, 4),
        _bet("B", 2_222_222, 5),
        _interest(77_777, 6),
    )
    store = SqliteLedgerStore(ledger)
    books = build_statement(store.read_all())
    store.close()

    statement = _statement(ledger)

    assert statement is not None
    assert books is not None
    assert statement.paid_in_micros == books.paid_in_micros
    assert statement.waiting_micros == books.waiting_micros
    assert statement.open_cost_micros == books.open_cost_micros
    assert statement.open_bets == books.bets_open
    result = statement.since_start.before_bill_micros
    assert statement.paid_in_micros + result == books.total_micros


def test_the_months_add_up_to_the_whole(ledger: Path) -> None:
    """A bet counts in the month it finished, and a correction when it came."""
    _write(
        ledger,
        *_payday(1, 6),
        _bet("A", 3_000_000, 30, 6),
        _paid("A", 5_000_000, 1),
        _paid("A", -5_000_000, 2, 8),
    )

    june, july, august = (
        _statement(ledger, date(2027, month, 1), today=date(2027, 9, 1))
        for month in (6, 7, 8)
    )

    assert june is not None
    assert july is not None
    assert august is not None
    results = [page.this_month.before_bill_micros for page in (june, july, august)]
    assert results == [0, 2_000_000, -5_000_000]
    assert august.since_start.before_bill_micros == sum(results)
    assert june.open_bets == 1
    assert (july.this_month.won_bets, august.this_month.lost_bets) == (1, 1)


def test_an_amount_is_rounded_against_the_owner(ledger: Path) -> None:
    """Half a cent won is nothing, and half a cent lost is a cent."""
    _write(
        ledger,
        *_payday(1),
        _bet("UP", 1_000_000, 2),
        _paid("UP", 1_005_000, 3),
        _bet("DOWN", 1_000_000, 2),
        _paid("DOWN", 995_000, 3),
        _bill(1, 3),
    )

    page = _page(ledger)

    assert "- Won: $0.00 on 1 bet" in page
    assert "- Lost: $0.01 on 1 bet" in page
    assert "- Before the AI bill: even" in page
    assert "- AI bill: $0.01" in page
    assert "- After the AI bill: down $0.01" in page


def test_a_month_that_isn_t_over_says_so(ledger: Path) -> None:
    """And holds what has happened up to today."""
    _write(ledger, *_payday(1), *_payday(20))

    page = _page(ledger, today=date(2027, 7, 10))

    assert "# July 2027, so far (pretend money)" in page
    assert "- Paid in: $100.00, $100.00 of it this month" in page


def test_nothing_to_state_before_the_first_payday(ledger: Path) -> None:
    """A month before any money came in has no statement."""
    _write(ledger, *_payday(1))

    assert _statement(ledger, date(2027, 6, 1)) is None


def test_only_what_is_missing_is_listed(ledger: Path) -> None:
    """A condition that's met drops off the list."""
    events: list[Event] = []
    for number in range(100):
        ticker = f"M{number}"
        events.append(
            ForecastCreated(
                component="scheduler",
                forecast_id=ticker,
                market_ticker=ticker,
                probability_ppm=800_000,
                eligible_for_live=True,
                abstention_reason=None,
                research_cost_micros=0,
                market_price_baseline_pips=5_000,
                ai_probability_ppm=900_000,
            )
        )
    _write(ledger, *_payday(1), *events)
    later = datetime.now(UTC) + timedelta(seconds=1)
    resolved = [
        MarketResolved(
            component="scheduler",
            market_ticker=f"M{number}",
            outcome=ResolutionOutcome.YES,
            resolved_at=later,
            source="test",
        )
        for number in range(100)
    ]
    store = SqliteLedgerStore(ledger, now=lambda: later)
    for event in resolved:
        store.append(event)
    store.close()
    stated = TradingPermission(
        categories=("Economics",), stated_by="owner", stated_at=_at(1)
    )
    config = dataclasses.replace(
        WindbreakConfig(), exchange=ExchangeConfig(trading_permission=stated)
    )

    statement = _statement(ledger, config=config)

    assert statement is not None
    assert [item.split(",")[0] for item in statement.still_needed] == [
        "30 days in a row with no help",
        "You turning it on",
    ]


def _taken_out(amount: int, day: int) -> CashMovementAccounted:
    """Build the owner moving money out of the pocket in July."""
    return CashMovementAccounted(
        component="scheduler",
        movement_id=f"out-{day}",
        kind="transfer",
        cash_delta_micros=-amount,
        happened_at=_at(day),
    )


def test_a_big_gain_brings_a_suggestion_with_an_amount(ledger: Path) -> None:
    """Half of it by the settings, in whole dollars, and it's the owner's to do."""
    _write(ledger, *_payday(1), _bet("A", 10_000_000, 2), _paid("A", 311_500_000, 3))

    page = _page(ledger)

    assert (
        "You're well ahead. Think about moving $150.00 of the gain to a real "
        "savings account. Only you can move it."
    ) in page


@pytest.mark.parametrize(
    ("payout", "suggested"), [(259_999_999, 0), (260_000_000, 125)]
)
def test_the_suggestion_starts_at_the_setting(
    ledger: Path, payout: int, suggested: int
) -> None:
    """A smaller gain is left alone."""
    _write(ledger, *_payday(1), _bet("A", 10_000_000, 2), _paid("A", payout, 3))

    statement = _statement(ledger)

    assert statement is not None
    assert statement.take_out_micros == suggested * 1_000_000


def test_money_in_open_bets_is_not_suggested(ledger: Path) -> None:
    """Only cash can be moved."""
    _write(
        ledger,
        *_payday(1),
        _bet("A", 10_000_000, 2),
        _paid("A", 310_000_000, 3),
        _bet("B", 379_500_000, 4),
    )

    statement = _statement(ledger)

    assert statement is not None
    assert statement.take_out_micros == 20_000_000


def test_taking_the_gain_out_is_recognised(ledger: Path) -> None:
    """It isn't a loss, the page shows it, and the suggestion goes away."""
    _write(
        ledger,
        *_payday(1),
        _bet("A", 10_000_000, 2),
        _paid("A", 310_000_000, 3),
        _taken_out(150_000_000, 5),
    )

    page = _page(ledger)

    assert "The month: up $300.00 after the AI bill." in page
    assert "- Paid in: $100.00, $100.00 of it this month" in page
    assert "- Taken out: $150.00" in page
    assert "- Pocket and war chest together: $250.00" in page
    assert "well ahead" not in page


def test_a_savings_account_earns_from_the_day_money_came(ledger: Path) -> None:
    """A payday late in the month earns for its own days only."""
    _write(ledger, *_payday(1), *_payday(31))
    store = SqliteLedgerStore(ledger)
    entries = read_books(store.read_all())
    store.close()

    def worth(end: date) -> int:
        return worth_in_savings(entries, end, rate_ppm=36_500)

    # 3.65% a year is a hundredth of a percent a day.
    assert worth(date(2027, 7, 1)) == 0
    assert worth(date(2027, 7, 2)) == 100_010_000
    assert worth(date(2027, 7, 3)) == 100_020_001
    assert worth(date(2027, 8, 1)) - worth(date(2027, 7, 31)) == 100_020_030


@pytest.mark.parametrize(
    ("today", "month"),
    [
        (date(2027, 1, 1), date(2026, 12, 1)),
        (date(2027, 3, 31), date(2027, 2, 1)),
    ],
)
def test_the_last_full_month(today: date, month: date) -> None:
    """Across a new year, and from the last day of a long month."""
    assert last_full_month(today) == month


def test_the_command_prints_a_month(
    ledger: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The one named, or the last that has ended."""
    start = last_full_month(datetime.now(UTC).date())
    payday = WarChestAccounted(
        component="scheduler",
        entry_id="payday-1",
        kind="payday",
        amount_delta_micros=100_000_000,
        on=start.isoformat(),
    )
    _write(ledger, payday)
    command = ["monthly-statement", "--ledger-path", str(ledger)]

    assert main(command) == 0
    assert f"# {start:%B %Y} (pretend money)" in capsys.readouterr().out

    assert main([*command, "--month", "2020-01"]) == 0
    assert capsys.readouterr().out.strip() == NOTHING_PAID_IN


def test_the_command_says_what_is_wrong(tmp_path: Path, ledger: Path) -> None:
    """A missing ledger, unreadable settings, and a month that isn't one."""
    command = ["monthly-statement", "--ledger-path", str(ledger)]
    assert main(command) == 1
    assert not ledger.exists()

    _write(ledger, *_payday(1))
    assert main([*command, "--config", str(tmp_path / "nowhere.yaml")]) == 1
    with pytest.raises(SystemExit):
        main([*command, "--month", "July"])

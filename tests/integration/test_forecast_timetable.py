"""What the loop buys, over days and weeks (issue #658).

The first two tests ask the loop's own "is it due?" step at every beat of a
simulated week or month, with the AI's work replaced by its bill. The rest run
whole beats.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from tests.forecast.test_records import _record
from tests.integration.conftest import FIXED_NOW_EPOCH_S, ledger_path_for
from tests.integration.test_paper_budget import (
    _budgeted_config,
    _build_deps,
    _payloads_of,
)
from tests.scheduler.test_screening import _book, _market
from windbreak.forecast.budget import MonthlyBudgetExhaustedError
from windbreak.scheduler import loop
from windbreak.scheduler.loop import run_single_tick
from windbreak.scheduler.screening import MarketCandidate

if TYPE_CHECKING:
    from pathlib import Path

    from windbreak.forecast.records import ForecastRecord

_MONTH_START = datetime(2027, 1, 1, tzinfo=UTC)
_DOLLAR = 1_000_000


class _Clock:
    """A clock the test sets, in epoch seconds."""

    def __init__(self) -> None:
        """Start at the suite's fixed instant."""
        self.now: float = FIXED_NOW_EPOCH_S

    def __call__(self) -> float:
        """Return the set instant."""
        return self.now


@pytest.fixture
def clock() -> _Clock:
    """Provide the loop's clock."""
    return _Clock()


@pytest.fixture
def build(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    research_tools_factory: Any,
    tmp_path: Path,
    clock: _Clock,
) -> Any:
    """Provide a way to start the loop on one ledger, as often as asked."""

    def start() -> Any:
        """Start it."""
        return _build_deps(
            books_dir=books_dir,
            cassette_path=cassette_path,
            ledger_path=ledger_path_for(tmp_path),
            report_dir=report_dir,
            config=_budgeted_config(),
            research_tools=research_tools_factory(),
            clock=clock,
        )

    return start


class _Bills:
    """What stands in for the AI's work: its bill, and a list of what was bought."""

    def __init__(self) -> None:
        """Charge ten cents until told otherwise."""
        self.cost_micros = _DOLLAR // 10
        #: When, which market, and whether a price move asked for it.
        self.bought: list[tuple[datetime, str, bool]] = []

    def by_day(self) -> Counter[int]:
        """Count what was bought on each day of the month."""
        return Counter(at.day for at, _, _ in self.bought)


@pytest.fixture
def bills(monkeypatch: pytest.MonkeyPatch) -> _Bills:
    """Bill each forecast in place of making it."""
    bills = _Bills()

    def forecast_stage(
        deps: Any,
        candidate: MarketCandidate,
        created_at: datetime,
        *,
        price_moved: bool = False,
    ) -> ForecastRecord:
        """Bill a forecast."""
        deps.budget.ensure_day_open(at=created_at)
        deps.budget.charge_forecast(
            bills.cost_micros, market_ticker=candidate.ticker, at=created_at
        )
        bills.bought.append((created_at, candidate.ticker, price_moved))
        return _record(market_ticker=candidate.ticker, created_at=created_at)

    monkeypatch.setattr(loop, "_forecast_stage", forecast_stage)
    monkeypatch.setattr(loop, "_label_stage", lambda *_: None)
    return bills


def _candidate(ticker: str) -> MarketCandidate:
    """Return a screened market whose best ask is 60 cents."""
    return MarketCandidate(
        market=_market(ticker), order_book=_book(ticker, depth_centis=100)
    )


def _beat_through(
    deps: Any, candidates: list[MarketCandidate], *, days: int, every: timedelta
) -> None:
    """Ask at every beat, from the start of the month."""
    for beat in range(timedelta(days=days) // every):
        for candidate in candidates:
            loop._forecast_due(deps, candidate, _MONTH_START + beat * every)


def _beat_until_shut(deps: Any, *, from_day: int) -> datetime:
    """Ask for ten markets every hour until the month's limit says no more.

    Returns:
        When it did.
    """
    markets = [_candidate(f"M{number}") for number in range(10)]
    at = _MONTH_START + timedelta(days=from_day - 1)
    while True:
        for market in markets:
            try:
                loop._forecast_due(deps, market, at)
            except MonthlyBudgetExhaustedError:
                return at
        at += timedelta(hours=1)


def test_a_week_of_five_second_beats_buys_only_the_scheduled_forecasts(
    build: Any, bills: _Bills
) -> None:
    """The issue's first criterion: 120,960 beats, seven forecasts."""
    _beat_through(build(), [_candidate("A")], days=7, every=timedelta(seconds=5))

    assert bills.bought == [
        (_MONTH_START + timedelta(days=day), "A", False) for day in range(7)
    ]


@pytest.mark.parametrize("cost_micros", [_DOLLAR // 3, _DOLLAR, 3 * _DOLLAR])
def test_the_months_budget_is_spread_across_the_month(
    build: Any, bills: _Bills, cost_micros: int
) -> None:
    """The issue's second criterion: ten markets want far more than $30 buys."""
    bills.cost_micros = cost_micros

    shut = _beat_until_shut(build(), from_day=1)

    halfway = sum(count for day, count in bills.by_day().items() if day <= 15)
    assert shut.day >= 28
    assert abs(halfway - len(bills.bought) * 15 // 31) <= 1


def test_a_quiet_start_is_not_spent_in_one_go(build: Any, bills: _Bills) -> None:
    """A loop first started on the 21st has eleven days to spread the month over."""
    bills.cost_micros = _DOLLAR

    shut = _beat_until_shut(build(), from_day=21)

    assert bills.by_day()[21] == 3
    assert max(bills.by_day().values()) == 3
    assert shut.day >= 30


def test_a_market_that_waits_says_so_once_a_day(build: Any, bills: _Bills) -> None:
    """With what it was waiting for."""
    bills.cost_micros = _DOLLAR
    deps = build()

    _beat_through(
        deps, [_candidate("A"), _candidate("B")], days=1, every=timedelta(hours=1)
    )

    assert [ticker for _, ticker, _ in bills.bought] == ["A"]
    [row] = _payloads_of(deps, "ForecastPutOff")
    assert row == {
        "market_ticker": "B",
        "due_because": "first",
        "spent_today_micros": _DOLLAR,
        "share_micros": deps.budget.share_of_today_micros(at=_MONTH_START),
    }


def test_a_large_move_asks_for_full_research(build: Any, bills: _Bills) -> None:
    """Whatever the first look then says (SPEC S8.4)."""
    deps = build()
    before = _candidate("A")
    ask = before.order_book.yes_asks[0]
    moved = replace(ask, price=type(ask.price)(6_500))
    after = replace(before, order_book=replace(before.order_book, yes_asks=(moved,)))
    later = _MONTH_START + timedelta(days=5)

    loop._forecast_due(deps, before, later)
    loop._forecast_due(deps, before, later + timedelta(minutes=1))
    loop._forecast_due(deps, after, later + timedelta(minutes=2))

    assert [(at, moved) for at, _, moved in bills.bought] == [
        (later, False),
        (later + timedelta(minutes=2), True),
    ]


def test_the_beats_in_between_decide_again_without_asking(
    build: Any, clock: _Clock
) -> None:
    """Every beat decides on the price it sees, from the forecast that stands."""
    deps = build()
    made = run_single_tick(deps, beat=1)
    clock.now += 5
    reused = run_single_tick(deps, beat=2)

    assert (len(made.forecast_ids), reused.forecast_ids) == (1, ())
    assert len(_payloads_of(deps, "ForecastCreated")) == 1
    assert len(_payloads_of(deps, "ForecastRecorded")) == 1
    decisions = _payloads_of(deps, "SelectorDecisionRecorded")
    assert [row["forecast_id"] for row in decisions] == list(made.forecast_ids) * 2


def test_a_forecast_past_its_hour_backs_nothing(build: Any, clock: _Clock) -> None:
    """The loop beats on, and decides nothing, until the next one is due."""
    deps = build()
    run_single_tick(deps, beat=1)
    clock.now += 3_601
    old = run_single_tick(deps, beat=2)

    assert (old.forecast_ids, old.intent_count) == ((), 0)
    assert len(_payloads_of(deps, "SelectorDecisionRecorded")) == 1
    assert len(_payloads_of(deps, "ModeHeartbeat")) == 2


def test_a_restarted_loop_carries_on_from_the_same_forecast(
    build: Any, clock: _Clock
) -> None:
    """It buys nothing, and still decides."""
    made = run_single_tick(build(), beat=1)
    clock.now += 60
    deps = build()
    resumed = run_single_tick(deps, beat=1)

    assert resumed.forecast_ids == ()
    assert len(_payloads_of(deps, "ForecastCreated")) == 1
    decisions = _payloads_of(deps, "SelectorDecisionRecorded")
    assert [row["forecast_id"] for row in decisions] == list(made.forecast_ids) * 2

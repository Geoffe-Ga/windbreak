"""When a market is forecast again, and what a restart remembers (issue #658)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from tests.forecast.test_records import _record
from windbreak.config.schema import RefreshConfig
from windbreak.forecast.records import (
    Citation,
    forecast_record_from_payload,
    forecast_record_to_payload,
)
from windbreak.ledger.events import FirstLookRecorded, ForecastCreated
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.scheduler.timetable import (
    DUE_FIRST,
    DUE_PRICE_MOVE,
    DUE_SCHEDULE,
    ForecastRecorded,
    Timetable,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from windbreak.forecast.records import ForecastRecord

_NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
_HOUR = timedelta(hours=1)


@pytest.fixture
def looked_at() -> list[datetime]:
    """Hold the instant the ledger stamps its rows with."""
    return [_NOW]


@pytest.fixture
def store(tmp_path: Path, looked_at: list[datetime]) -> Iterator[SqliteLedgerStore]:
    """Provide an empty ledger."""
    opened = SqliteLedgerStore(tmp_path / "ledger.db", now=lambda: looked_at[0])
    yield opened
    opened.close()


def _forecast(ticker: str = "A", *, at: datetime = _NOW) -> ForecastRecord:
    """Return a forecast made at an instant."""
    return _record(market_ticker=ticker, created_at=at)


def _timetable() -> Timetable:
    """Return a timetable that has seen nothing."""
    return Timetable(RefreshConfig(), stands_for=_HOUR)


def _restarted(store: SqliteLedgerStore, at: datetime) -> Timetable:
    """Return the timetable a loop starting at ``at`` reads back."""
    return Timetable.from_ledger(RefreshConfig(), store, stands_for=_HOUR, at=at)


def _created(price_pips: int) -> ForecastCreated:
    """Return the headline row of a forecast for market A."""
    return ForecastCreated(
        component="scheduler",
        forecast_id="fc-A",
        market_ticker="A",
        probability_ppm=500_000,
        eligible_for_live=True,
        abstention_reason=None,
        research_cost_micros=0,
        market_price_baseline_pips=price_pips,
        ai_probability_ppm=500_000,
    )


def test_a_market_never_looked_at_is_due() -> None:
    """The first time it is picked."""
    assert _timetable().due("A", 5_000, at=_NOW) == DUE_FIRST


@pytest.mark.parametrize(
    ("later", "price_pips", "due"),
    [
        (timedelta(hours=24) - timedelta(seconds=1), 5_000, None),
        (timedelta(hours=24), 5_000, DUE_SCHEDULE),
        (timedelta(seconds=5), 5_499, None),
        (timedelta(seconds=5), 5_500, DUE_PRICE_MOVE),
        (timedelta(seconds=5), 4_501, None),
        (timedelta(seconds=5), 4_500, DUE_PRICE_MOVE),
    ],
)
@pytest.mark.parametrize("answered", [True, False])
def test_a_market_is_due_again_after_a_day_or_a_large_move(
    later: timedelta, price_pips: int, due: str | None, answered: bool
) -> None:
    """Whether or not the AI gave a forecast the last time."""
    timetable = _timetable()
    timetable.looked("A", 5_000, _forecast() if answered else None, at=_NOW)

    assert timetable.due("A", price_pips, at=_NOW + later) == due


def test_small_moves_are_measured_from_the_last_forecast() -> None:
    """So a price that creeps is caught once it has gone far enough."""
    timetable = _timetable()
    timetable.looked("A", 5_000, _forecast(), at=_NOW)

    assert timetable.due("A", 5_300, at=_NOW + _HOUR) is None
    assert timetable.due("A", 5_600, at=_NOW + _HOUR) == DUE_PRICE_MOVE


def test_a_forecast_stands_until_it_is_too_old_to_bet_on() -> None:
    """The Risk Kernel would refuse it after that."""
    timetable = _timetable()
    forecast = _forecast()
    timetable.looked("A", 5_000, forecast, at=_NOW)

    assert timetable.standing("A", 5_000, at=_NOW + _HOUR) is forecast
    assert (
        timetable.standing("A", 5_000, at=_NOW + _HOUR + timedelta(seconds=1)) is None
    )
    assert timetable.standing("B", 5_000, at=_NOW) is None


@pytest.mark.parametrize("price_pips", [4_500, 5_500])
def test_a_forecast_from_before_a_large_move_backs_no_bet(price_pips: int) -> None:
    """The AI hasn't seen whatever moved the price."""
    timetable = _timetable()
    timetable.looked("A", 5_000, _forecast(), at=_NOW)

    assert timetable.standing("A", price_pips, at=_NOW) is None


def test_a_look_that_came_to_nothing_ends_the_forecast_before_it() -> None:
    """The world moved, and the AI no longer has a number."""
    timetable = _timetable()
    timetable.looked("A", 5_000, _forecast(), at=_NOW)
    timetable.looked("A", 6_000, None, at=_NOW + timedelta(minutes=1))

    assert timetable.standing("A", 6_000, at=_NOW + timedelta(minutes=1)) is None


def test_a_wait_is_noted_once_a_day_for_each_market() -> None:
    """A row every five seconds would bury everything else."""
    timetable = _timetable()

    assert timetable.first_put_off_today("A", at=_NOW)
    assert not timetable.first_put_off_today("A", at=_NOW + _HOUR)
    assert timetable.first_put_off_today("B", at=_NOW)
    assert timetable.first_put_off_today("A", at=_NOW + timedelta(days=1))


def test_a_restart_remembers_the_last_forecast(store: SqliteLedgerStore) -> None:
    """When it was made, what the price was, and the whole of it."""
    forecast = _forecast()
    store.append(_created(5_000))
    store.append(ForecastRecorded(component="scheduler", record=forecast))

    timetable = _restarted(store, _NOW + timedelta(minutes=30))

    soon = _NOW + timedelta(minutes=30)
    assert timetable.due("A", 5_000, at=soon) is None
    assert timetable.due("A", 5_500, at=soon) == DUE_PRICE_MOVE
    assert timetable.due("A", 5_000, at=_NOW + timedelta(days=1)) == DUE_SCHEDULE
    assert timetable.standing("A", 5_000, at=soon) == forecast


def test_a_restart_a_day_later_remembers_nothing_that_matters(
    store: SqliteLedgerStore,
) -> None:
    """The market is due, and the old forecast backs no bet."""
    store.append(_created(5_000))
    store.append(ForecastRecorded(component="scheduler", record=_forecast()))

    timetable = _restarted(store, _NOW + timedelta(days=1))

    assert timetable.due("A", 5_000, at=_NOW + timedelta(days=1)) == DUE_FIRST
    assert timetable.standing("A", 5_000, at=_NOW + timedelta(days=1)) is None


def test_a_restart_keeps_the_newest_forecast(
    store: SqliteLedgerStore, looked_at: list[datetime]
) -> None:
    """Not the one it replaced."""
    later = _NOW + timedelta(minutes=10)
    store.append(_created(5_000))
    store.append(ForecastRecorded(component="scheduler", record=_forecast()))
    looked_at[0] = later
    store.append(_created(6_000))
    store.append(ForecastRecorded(component="scheduler", record=_forecast(at=later)))

    timetable = _restarted(store, later)

    assert timetable.due("A", 6_000, at=later) is None
    assert timetable.standing("A", 6_000, at=later) == _forecast(at=later)


@pytest.mark.parametrize("forecast_first", [True, False])
def test_a_restart_goes_by_the_newest_look_of_either_kind(
    store: SqliteLedgerStore, looked_at: list[datetime], forecast_first: bool
) -> None:
    """A first look that ruled the research out was a look too (SPEC S8.4)."""
    first_look = FirstLookRecorded(
        component="scheduler",
        market_ticker="A",
        outcome="skipped",
        first_look_ppm=600_000,
        price_ppm=600_000,
        threshold_ppm=50_000,
        forced=False,
        provider="anthropic",
        model_version="cheap",
        cost_micros=0,
        failure_code="",
    )
    rows = [_created(5_000), first_look]
    for minute, row in enumerate(rows if forecast_first else reversed(rows)):
        looked_at[0] = _NOW + timedelta(minutes=minute)
        store.append(row)

    timetable = _restarted(store, _NOW + _HOUR)

    newest = 6_000 if forecast_first else 5_000
    assert timetable.due("A", newest, at=_NOW + _HOUR) is None
    assert timetable.due("A", 11_000 - newest, at=_NOW + _HOUR) == DUE_PRICE_MOVE


@pytest.mark.parametrize("published", [_NOW, None])
def test_a_whole_forecast_reads_back_as_it_was_written(
    published: datetime | None,
) -> None:
    """Votes, sources and notes included."""
    source = Citation(
        url="https://example.gov/a",
        content_hash="sha256:a",
        quoted_text="a quote",
        publication_date=published,
        source_type="official",
    )
    written = replace(
        _forecast(), citations=(source,), source_quality_notes=("one", "two")
    )

    assert forecast_record_from_payload(forecast_record_to_payload(written)) == written

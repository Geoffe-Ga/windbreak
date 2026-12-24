"""The weekly note's figures come off the ledger (issue #660)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

import pytest

from windbreak.evaluation.ingest import MarketResolved
from windbreak.evaluation.resolution import ResolutionOutcome
from windbreak.ledger.events import ConfigLoaded, ForecastCreated
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.main import main
from windbreak.scheduler.notebook import ForecastNotMade
from windbreak.scheduler.research_spend import ResearchSpendRecorded
from windbreak.scheduler.weekly_data import build_weekly_note, weekly_report_body

if TYPE_CHECKING:
    from pathlib import Path

    from windbreak.ledger.events import Event
    from windbreak.reports.weekly import WeeklyNote

_TODAY = date(2026, 12, 9)


class _Ledger:
    """A ledger whose rows are written on chosen days."""

    def __init__(self, path: Path) -> None:
        """Open it, with the first run's settings on it.

        Args:
            path: The database file.
        """
        self._now = datetime(2026, 11, 1, tzinfo=UTC)
        self.store = SqliteLedgerStore(path, now=lambda: self._now)
        self.store.append(ConfigLoaded(component="c", config_hash="h", diff={}))

    def write(self, day: datetime, event: Event) -> None:
        """Append one row on one day."""
        self._now = day
        self.store.append(event)

    def note(self) -> WeeklyNote:
        """Return the note as of :data:`_TODAY`."""
        return build_weekly_note(self.store.read_all(), today=_TODAY)


@pytest.fixture
def ledger(tmp_path: Path) -> _Ledger:
    """An empty ledger."""
    return _Ledger(tmp_path / "ledger.db")


def _day(day: int, month: int = 12) -> datetime:
    """Return midnight UTC on one day of 2026."""
    return datetime(2026, month, day, tzinfo=UTC)


def _forecast(ticker: str, *, ai_ppm: int | None = 700_000) -> ForecastCreated:
    """Build a forecast whose blend is 60% and whose price is 40%."""
    return ForecastCreated(
        component="scheduler",
        forecast_id=f"f-{ticker}",
        market_ticker=ticker,
        probability_ppm=600_000,
        eligible_for_live=False,
        abstention_reason=None if ai_ppm else "no_verified_citations",
        research_cost_micros=0,
        market_price_baseline_pips=4_000,
        ai_probability_ppm=ai_ppm,
    )


def _spend(day: str, micros: int) -> ResearchSpendRecorded:
    """Build one AI charge."""
    return ResearchSpendRecorded(
        component="scheduler", utc_day=day, market_ticker="A", cost_micros=micros
    )


def test_an_empty_ledger(ledger: _Ledger) -> None:
    """All zeros, and no errors."""
    note = ledger.note()

    assert (note.forecasts, note.not_made, note.scored) == (0, 0, 0)
    assert (note.week_bill_micros, note.month_bill_micros) == (0, 0)
    assert note.errors_ppm == ()


def test_only_the_last_seven_days_are_this_week(ledger: _Ledger) -> None:
    """The third is in, the second isn't."""
    ledger.write(_day(2), _forecast("OLD"))
    ledger.write(_day(3), _forecast("NEW"))
    ledger.write(_day(9), _forecast("TODAY"))

    assert ledger.note().forecasts == 2


def test_tries_without_an_answer_are_counted_apart(ledger: _Ledger) -> None:
    """Both kinds: a row that says so, and a forecast no AI had a part in."""
    missed = ForecastNotMade(
        component="scheduler", market_ticker="A", reason="no_key", failure_code=""
    )
    ledger.write(_day(8), missed)
    ledger.write(_day(8), _forecast("B", ai_ppm=None))
    ledger.write(_day(8), _forecast("C"))

    note = ledger.note()

    assert (note.forecasts, note.not_made) == (1, 2)


def test_the_errors_are_worked_out_from_the_result(ledger: _Ledger) -> None:
    """Said 70%, priced 40%, blended 60%, and it happened: 9, 36 and 16."""
    ledger.write(_day(1, month=11), _forecast("A"))
    settled = MarketResolved(
        component="scheduler",
        market_ticker="A",
        outcome=ResolutionOutcome.YES,
        resolved_at=_day(5),
        source="test",
    )
    ledger.write(_day(6), settled)

    note = ledger.note()

    assert note.scored == 1
    assert [error for _, error in note.errors_ppm] == [90_000, 360_000, 160_000]


def test_the_bill_covers_the_week_and_the_month(ledger: _Ledger) -> None:
    """By the day each charge was made, not the day it was written down."""
    for day, micros in (
        ("2026-11-30", 1),
        ("2026-12-02", 10),
        ("2026-12-03", 100),
        ("2026-12-09", 1_000),
        ("2026-12-10", 10_000),
    ):
        ledger.write(_day(9), _spend(day, micros))

    note = ledger.note()

    assert note.week_bill_micros == 1_100
    assert note.month_bill_micros == 1_110


def test_the_weekly_report_opens_with_the_note(ledger: _Ledger) -> None:
    """The short page first, and the detail after it."""
    body = weekly_report_body(ledger.store.read_all(), today=_TODAY)

    assert body.startswith("# Weekly note, December 9\n")
    assert body.index("AI bill:") < body.index("# Weekly report 2026-12-09")


def test_the_command_prints_the_note(
    ledger: _Ledger, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nothing but the note, so it can be sent on as it is."""
    ledger.store.close()

    code = main(["weekly-note", "--ledger-path", str(tmp_path / "ledger.db")])

    printed = capsys.readouterr().out
    assert code == 0
    assert printed.startswith("# Weekly note, ")
    assert printed.endswith("AI bill: $0.00 this week, $0.00 this month.\n")


def test_the_command_wants_a_ledger(tmp_path: Path) -> None:
    """A wrong path is a mistake to fix, not an empty week."""
    missing = tmp_path / "none.db"

    assert main(["weekly-note", "--ledger-path", str(missing)]) == 1
    assert not missing.exists()

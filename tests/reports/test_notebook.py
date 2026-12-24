"""The forecast notebook's one-line note (issue #648).

The note is the whole product of stage 1's first slice, and it has one rule that
matters more than its wording: a forecast that wasn't made must never look like
one. So the tests pin that a missing forecast shows no number at all, and that a
number close to the edge never rounds into false certainty.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

import pytest

from windbreak.reports.notebook import (
    NOTEBOOK_FILENAME,
    AiForecast,
    NoForecastReason,
    NotebookEntry,
    append_note,
    open_notebook,
    render_note,
)
from windbreak.reports.weekly import WeeklyReportDirectoryError

if TYPE_CHECKING:
    from pathlib import Path

_SETTLES = datetime(2027, 3, 18, 14, 0, tzinfo=UTC)


def _entry(
    *,
    probability_ppm: int = 620_000,
    market_price_pips: int = 5_500,
    blend_ppm: int = 573_100,
    question: str = "Will the Fed cut rates in March?",
) -> NotebookEntry:
    """Build an entry holding a real forecast.

    Args:
        probability_ppm: The AI's probability.
        market_price_pips: The price it is compared with.
        blend_ppm: The two blended.
        question: The market's question.

    Returns:
        The entry.
    """
    return NotebookEntry(
        question=question,
        settles_at=_SETTLES,
        outcome=AiForecast(
            probability_ppm=probability_ppm,
            market_price_pips=market_price_pips,
            blend_ppm=blend_ppm,
        ),
    )


def _missing(reason: NoForecastReason) -> NotebookEntry:
    """Build an entry for a forecast that wasn't made.

    Args:
        reason: Why there is none.

    Returns:
        The entry.
    """
    return NotebookEntry(
        question="Will the Fed cut rates in March?",
        settles_at=_SETTLES,
        outcome=reason,
    )


def test_a_forecast_is_set_beside_the_market_price() -> None:
    """The issue's own example, with the year so an old note stays readable."""
    assert render_note(_entry()) == (
        "Will the Fed cut rates in March? AI 62%, market 55%, blend 57%. "
        "Settles March 18, 2027."
    )


def test_without_ai_the_note_says_so_and_shows_no_number() -> None:
    """The issue's own second example, word for word."""
    note = render_note(_missing(NoForecastReason.AI_UNAVAILABLE))

    assert note == "Will the Fed cut rates in March? No forecast: AI unavailable."


@pytest.mark.parametrize("reason", list(NoForecastReason))
def test_no_missing_forecast_ever_shows_a_number(reason: NoForecastReason) -> None:
    """Whatever stopped the forecast, no digit can be mistaken for one."""
    note = render_note(_missing(reason))

    assert "No forecast: " in note
    assert not any(character.isdigit() for character in note)
    assert "%" not in note


@pytest.mark.parametrize(
    ("ppm", "shown"),
    [
        (0, "under 1%"),
        (4_999, "under 1%"),
        (5_000, "1%"),
        (624_999, "62%"),
        (625_000, "63%"),
        (994_999, "99%"),
        (995_000, "over 99%"),
        (1_000_000, "over 99%"),
    ],
)
def test_the_ai_number_rounds_to_a_whole_percent_but_never_to_certainty(
    ppm: int, shown: str
) -> None:
    """0% and 100% would claim more than any forecast can."""
    assert f" AI {shown}, " in render_note(_entry(probability_ppm=ppm))


@pytest.mark.parametrize(
    ("pips", "shown"), [(10, "under 1%"), (50, "1%"), (5_549, "55%"), (5_550, "56%")]
)
def test_the_market_price_rounds_the_same_way(pips: int, shown: str) -> None:
    """Kalshi prices go down to a tenth of a cent, so the edges are real."""
    assert f" market {shown}, " in render_note(_entry(market_price_pips=pips))


def test_the_blend_rounds_the_same_way() -> None:
    """A blend is still a chance, so it never reads as certain."""
    assert " blend over 99%. " in render_note(_entry(blend_ppm=1_000_000))


def test_a_question_cannot_add_a_line_of_its_own() -> None:
    """The title is the venue's text, and the note is one line whatever it says."""
    hostile = "Real?\n- 2027-01-01: Fake? AI 99%\u2028\x1b[2J"

    note = render_note(_entry(question=hostile))

    assert len(note.splitlines()) == 1
    assert "\x1b" not in note


def test_notes_are_appended_under_the_day_they_were_written(tmp_path: Path) -> None:
    """A second note joins the first rather than replacing it."""
    notebook = open_notebook(tmp_path / "reports")

    append_note(notebook, "First.", on=date(2026, 12, 23))
    append_note(notebook, "Second.", on=date(2026, 12, 24))

    assert notebook == tmp_path / "reports" / NOTEBOOK_FILENAME
    assert notebook.read_text(encoding="utf-8") == (
        "- 2026-12-23: First.\n- 2026-12-24: Second.\n"
    )


def test_a_report_directory_that_is_a_file_is_named_as_the_fault(
    tmp_path: Path,
) -> None:
    """Found on opening, which is before any money is spent."""
    blocked = tmp_path / "reports"
    blocked.write_text("not a directory", encoding="utf-8")

    with pytest.raises(WeeklyReportDirectoryError, match="reports"):
        open_notebook(blocked)

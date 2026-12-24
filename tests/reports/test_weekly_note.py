"""The weekly note's wording: one phone screen, in plain words (issue #660)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from windbreak.reports.weekly import WeeklyNote, render_weekly_note

#: Rows of about 45 characters that fit on a phone without scrolling.
_SCREEN_ROWS = 25
_ROW_CHARS = 45

_NOTE = WeeklyNote(
    today=date(2026, 12, 4),
    forecasts=14,
    not_made=0,
    scored=42,
    scored_needed=100,
    errors_ppm=(
        ("AI", 184_449),
        ("Market price", 171_000),
        ("The two blended", 168_950),
    ),
    week_bill_micros=1_230_000,
    month_bill_micros=4_550_001,
)


def test_an_ordinary_week() -> None:
    """The whole note, word for word."""
    assert render_weekly_note(_NOTE) == (
        "# Weekly note, December 4\n\n"
        "- Forecasts this week: 14\n"
        "- Markets scored so far: 42\n\n"
        "Average error (0 is perfect, 25 is a coin flip):\n\n"
        "- AI: 18.4\n"
        "- Market price: 17.1\n"
        "- The two blended: 16.9\n\n"
        "Too early to tell which is best: that takes 100 scored markets.\n\n"
        "AI bill: $1.23 this week, $4.56 this month."
    )


def test_nothing_scored_yet() -> None:
    """No errors are made up, and it's too early to tell."""
    note = render_weekly_note(replace(_NOTE, scored=0, errors_ppm=()))

    assert "Average error" not in note
    assert "Too early to tell" in note


def test_tries_with_no_answer_are_owned_up_to() -> None:
    """A week the AI was down doesn't read like a quiet one."""
    note = render_weekly_note(replace(_NOTE, forecasts=0, not_made=9))

    assert "- Forecasts this week: 0\n- Tries with no AI answer: 9\n" in note


def test_the_closest_is_named_once_there_is_enough() -> None:
    """At exactly the number needed, and with a reminder that luck counts."""
    note = render_weekly_note(replace(_NOTE, scored=100))

    assert "Closest so far: The two blended. It could still be luck." in note
    assert "Too early" not in note


def test_a_tie_names_both() -> None:
    """Neither is picked over the other."""
    level = (("AI", 150_000), ("Market price", 150_000), ("The two blended", 160_000))

    note = render_weekly_note(replace(_NOTE, scored=100, errors_ppm=level))

    assert "Closest so far: AI and Market price." in note


@pytest.mark.parametrize("scored", [42, 1_000])
def test_it_fits_on_a_phone_screen(scored: int) -> None:
    """Counted the way a phone would wrap it, at its longest."""
    note = render_weekly_note(replace(_NOTE, scored=scored, not_made=3))

    rows = sum(max(1, -(-len(line) // _ROW_CHARS)) for line in note.splitlines())
    assert rows <= _SCREEN_ROWS

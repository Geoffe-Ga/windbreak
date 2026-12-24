"""The forecast notebook: one plain line per market looked at (issue #648).

Each line sets what an AI model said beside what the market charges, so the two
can be compared once the market settles::

    Will the Fed cut rates in March? AI 62%, market 55%. Settles March 18, 2027.

When no AI answered, the line says so and stops there::

    Will the Fed cut rates in March? No forecast: AI unavailable.

That second shape carries no price, no percentage and no date on purpose. The
market's price standing where a forecast should be is the failure this notebook
exists to rule out, and a line with no number in it can't be misread as one.

This module only words and files the note. What went into it is decided by
:mod:`windbreak.scheduler.notebook`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Final

from windbreak.reports.weekly import report_directory_guard

if TYPE_CHECKING:
    from datetime import date, datetime
    from pathlib import Path

#: The file every note is appended to, inside the report directory.
NOTEBOOK_FILENAME: Final = "notebook.md"

#: Parts-per-million in one percent.
_PPM_PER_PERCENT: Final = 10_000

#: Pips in one percent of a contract's one-dollar payout.
_PIPS_PER_PERCENT: Final = 100


class NoForecastReason(Enum):
    """Why a market was looked at and got no forecast.

    Each value is the token ledgered for that reason.
    """

    #: No AI model could be asked, because no key for one is set.
    AI_UNAVAILABLE = "ai_unavailable"
    #: A model was asked and failed, or its reply couldn't be read.
    AI_NO_ANSWER = "ai_no_answer"
    #: A model answered that it couldn't give a usable estimate.
    AI_DECLINED = "ai_declined"
    #: No source was found that could be checked, so the AI wasn't asked.
    NO_EVIDENCE = "no_evidence"
    #: The research alone cost more than one forecast may, so no answer was bought.
    RESEARCH_TOO_COSTLY = "research_too_costly"
    #: The day's AI spending ceiling was already reached.
    SPENDING_LIMIT = "spending_limit"
    #: The month's AI spending limit has no room left for another answer.
    MONTHLY_SPENDING_LIMIT = "monthly_spending_limit"
    #: Nobody was offering the market, so there was no price to compare with.
    NO_MARKET_PRICE = "no_market_price"


#: How each reason reads after "No forecast: ".
_REASON_WORDS: Final[dict[NoForecastReason, str]] = {
    NoForecastReason.AI_UNAVAILABLE: "AI unavailable",
    NoForecastReason.AI_NO_ANSWER: "the AI gave no usable answer",
    NoForecastReason.AI_DECLINED: "the AI declined to answer",
    NoForecastReason.NO_EVIDENCE: "no source could be found and checked",
    NoForecastReason.RESEARCH_TOO_COSTLY: (
        "its research cost more than one forecast may"
    ),
    NoForecastReason.SPENDING_LIMIT: "today's AI spending limit is reached",
    NoForecastReason.MONTHLY_SPENDING_LIMIT: (
        "this month's AI spending limit is reached"
    ),
    NoForecastReason.NO_MARKET_PRICE: "the market has no price right now",
}


@dataclass(frozen=True, slots=True)
class AiForecast:
    """What an AI model said, and the price it is compared with.

    The two travel together, so a price with no forecast beside it has nowhere
    to be carried into a note.

    Attributes:
        probability_ppm: The model's own chance of "yes", in ppm.
        market_price_pips: What a "yes" cost at that moment, in pips.
        blend_ppm: The two blended, in ppm.
    """

    probability_ppm: int
    market_price_pips: int
    blend_ppm: int


@dataclass(frozen=True, slots=True)
class NotebookEntry:
    """What one look at one market came to.

    Attributes:
        question: The market's question, in the venue's words.
        settles_at: When the market is expected to settle.
        outcome: The forecast, or why there isn't one.
    """

    question: str
    settles_at: datetime
    outcome: AiForecast | NoForecastReason


def _percent(value: int, units_per_percent: int) -> str:
    """Word a chance as a whole percent, never as a certainty.

    Args:
        value: The chance, in small units.
        units_per_percent: How many of those units make one percent.

    Returns:
        The nearest whole percent, or "under 1%" / "over 99%" where rounding
        would have claimed 0% or 100%.
    """
    percent = (value + units_per_percent // 2) // units_per_percent
    if percent <= 0:
        return "under 1%"
    if percent >= 100:
        return "over 99%"
    return f"{percent}%"


def _one_line(text: str) -> str:
    """Reduce venue text to printable characters on a single line.

    Args:
        text: The raw text.

    Returns:
        The text with every line break and control character turned into a
        space, and runs of spaces collapsed.
    """
    printable = "".join(char if char.isprintable() else " " for char in text)
    return " ".join(printable.split())


def render_note(entry: NotebookEntry) -> str:
    """Word one entry as a single plain line.

    Args:
        entry: What the look at the market came to.

    Returns:
        The note, without a trailing newline.
    """
    question = _one_line(entry.question)
    outcome = entry.outcome
    if isinstance(outcome, NoForecastReason):
        return f"{question} No forecast: {_REASON_WORDS[outcome]}."
    settles = entry.settles_at
    return (
        f"{question} AI {_percent(outcome.probability_ppm, _PPM_PER_PERCENT)}, "
        f"market {_percent(outcome.market_price_pips, _PIPS_PER_PERCENT)}, "
        f"blend {_percent(outcome.blend_ppm, _PPM_PER_PERCENT)}. "
        f"Settles {settles:%B} {settles.day}, {settles.year}."
    )


def render_nothing_to_forecast(listed: int) -> str:
    """Word a run whose market list came out empty.

    Args:
        listed: How many open markets were looked through.

    Returns:
        The note, without a trailing newline.
    """
    return (
        f"No market to forecast: none of the {listed:,} open markets passed the "
        f"filters."
    )


def open_notebook(report_dir: Path) -> Path:
    """Make sure the notebook can be written, before anything is spent on it.

    Args:
        report_dir: The report directory, created if missing.

    Returns:
        The notebook file's path, which now exists.

    Raises:
        WeeklyReportDirectoryError: If ``report_dir`` is not a usable directory.
        OSError: If the file can't be written for any other reason.
    """
    notebook = report_dir / NOTEBOOK_FILENAME
    with report_directory_guard(report_dir):
        report_dir.mkdir(parents=True, exist_ok=True)
        notebook.touch()
    return notebook


def append_note(notebook: Path, note: str, *, on: date) -> None:
    """Add one note to the end of the notebook, under the day it was written.

    Args:
        notebook: The notebook file.
        note: The rendered note.
        on: The day the market was looked at (keyword-only).
    """
    with notebook.open("a", encoding="utf-8") as handle:
        handle.write(f"- {on.isoformat()}: {note}\n")

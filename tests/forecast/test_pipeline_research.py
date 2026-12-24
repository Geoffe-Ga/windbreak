"""The pipeline over an AI model's research (issue #651).

The researcher is doubled here, so each test chooses what it came back with.
What it takes to come back with something is ``test_research.py``'s subject.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from windbreak.forecast import InMemoryForecastLedger
from windbreak.forecast.pipeline import RESEARCH_DONE_EVENT, run_pipeline
from windbreak.forecast.records import Citation
from windbreak.forecast.research import (
    ABSTENTION_NO_SOURCES_FOUND,
    CheckedFinding,
    ResearchResult,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from windbreak.connector.models import NormalizedMarket
    from windbreak.forecast.records import BaselineQuoteSnapshot, ForecastRecord
    from windbreak.forecast.sandbox import ResearchTools

_COST_MICROS = 70_000


class _Researcher:
    """A `Researcher` that found one quote on each of the given pages."""

    def __init__(self, *urls: str) -> None:
        """Store the pages.

        Args:
            *urls: The page of each finding.
        """
        self._urls = urls
        self.max_pages: list[int | None] = []

    def research(
        self,
        market: NormalizedMarket,
        *,
        tools: ResearchTools,
        created_at: datetime,
        max_pages: int | None = None,
    ) -> ResearchResult:
        """Return the scripted findings.

        Args:
            market: The (unused) market.
            tools: The (unused) tools.
            created_at: The (unused) instant.
            max_pages: The page limit, remembered.

        Returns:
            The result.
        """
        del market, tools, created_at
        self.max_pages.append(max_pages)
        findings = []
        for number, url in enumerate(self._urls):
            quote = f"finding number {number} says something useful"
            citation = Citation(url, "a" * 64, quote, None, "research_note")
            findings.append(CheckedFinding("checked", url, quote, "It.", citation))
        return ResearchResult(tuple(findings), 2, _COST_MICROS, "", "model-x")


@pytest.fixture
def forecast(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    created_at: datetime,
    research_tools: ResearchTools,
    make_fake_vote_transport: Callable[[], object],
) -> Callable[..., ForecastRecord]:
    """Return a function that forecasts the market over a researcher."""

    def _forecast(researcher: _Researcher, **overrides: object) -> ForecastRecord:
        return run_pipeline(
            market,
            baseline,
            transport=make_fake_vote_transport(),
            created_at=created_at,
            research_tools=research_tools,
            researcher=researcher,
            **overrides,
        )

    return _forecast


def test_the_record_carries_the_researchs_sources_notes_and_cost(forecast) -> None:
    """Everything on it came from the model's run, none from the fixed questions."""
    record = forecast(_Researcher("https://a.example/1"))

    assert [citation.url for citation in record.citations] == ["https://a.example/1"]
    assert record.source_quality_notes == ("checked quote at https://a.example/1: It.",)
    assert record.research_cost_micros == _COST_MICROS
    assert record.abstention_reason is None


@pytest.mark.parametrize(
    ("paths", "eligible"), [(("1", "2", "3"), True), (("1", "1", "1"), False)]
)
def test_three_quotes_from_one_page_are_not_three_sources(
    forecast, paths: tuple[str, ...], eligible: bool
) -> None:
    """The bar for real money counts pages, or one article could clear it alone."""
    record = forecast(_Researcher(*(f"https://a.example/{path}" for path in paths)))

    assert len(record.citations) == 3
    assert record.eligible_for_live is eligible


def test_finding_nothing_abstains_at_the_researchs_cost(forecast) -> None:
    """No vote is bought, the reason is named, and the search is still paid for."""
    ledger = InMemoryForecastLedger()

    record = forecast(_Researcher(), ledger=ledger)

    assert record.abstention_reason == ABSTENTION_NO_SOURCES_FOUND
    assert record.model_votes == ()
    assert record.research_cost_micros == _COST_MICROS
    [done] = ledger.events_by_type(RESEARCH_DONE_EVENT)
    assert done.payload["cost_micros"] == _COST_MICROS


def test_the_page_limit_reaches_the_research(forecast, research_budget) -> None:
    """The configured limit isn't lost between the budget and the reader."""
    researcher = _Researcher("https://a.example/1")

    forecast(researcher, budget=research_budget)

    assert researcher.max_pages == [research_budget.max_pages]

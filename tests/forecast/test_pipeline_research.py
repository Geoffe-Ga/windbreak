"""The pipeline over an AI model's research (issue #651).

The researcher is doubled here, so each test chooses what it came back with.
What it takes to come back with something is ``test_research.py``'s subject.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from tests.forecast.injection.conftest import PromptRecordingTransport
from windbreak.forecast import InMemoryForecastLedger
from windbreak.forecast.challenge import Counterargument
from windbreak.forecast.pipeline import (
    CHALLENGE_DONE_EVENT,
    RESEARCH_DONE_EVENT,
    run_pipeline,
)
from windbreak.forecast.records import Citation
from windbreak.forecast.research import (
    ABSTENTION_NO_SOURCES_FOUND,
    BASE_RATE_NOT_FOUND,
    CheckedBaseRate,
    CheckedFinding,
    ResearchResult,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from windbreak.connector.models import NormalizedMarket
    from windbreak.forecast.records import BaselineQuoteSnapshot, ForecastRecord
    from windbreak.forecast.sandbox import ResearchTools
    from windbreak.forecast.sanitize import ResearchQuote

_COST_MICROS = 70_000
_COUNT_URL = "https://a.example/count"
_PARTS = ("Is inflation falling?", "Do officials want to wait?")


class _Researcher:
    """A `Researcher` that found one quote on each of the given pages."""

    def __init__(self, *urls: str, base_rate_ppm: int | None = None) -> None:
        """Store the pages.

        Args:
            *urls: The page of each finding.
            base_rate_ppm: The base rate it found, or ``None`` when it found no
                source for one (keyword-only).
        """
        self._urls = urls
        self._base_rate = CheckedBaseRate(BASE_RATE_NOT_FOUND)
        if base_rate_ppm is not None:
            quote = "it has cut at nine of its last 36 meetings"
            self._base_rate = CheckedBaseRate(
                "checked",
                base_rate_ppm,
                "The bank cut at a meeting",
                _COUNT_URL,
                quote,
                Citation(_COUNT_URL, "b" * 64, quote, None, "research_note"),
            )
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
        return ResearchResult(
            parts=_PARTS,
            base_rate=self._base_rate,
            findings=tuple(findings),
            searches=2,
            cost_micros=_COST_MICROS,
            failure_code="",
            model_version="model-x",
        )


class _Challenger:
    """A `Challenger` with a scripted result that remembers what it was shown."""

    def __init__(self, result: Counterargument) -> None:
        """Store the result.

        Args:
            result: What it comes back with.
        """
        self._result = result
        self.shown: list[tuple[ResearchQuote, ...]] = []

    def challenge(
        self,
        market: NormalizedMarket,
        *,
        quotes: tuple[ResearchQuote, ...],
        asked_at: datetime,
    ) -> Counterargument:
        """Return the scripted result.

        Args:
            market: The (unused) market.
            quotes: The evidence, remembered.
            asked_at: The (unused) instant.

        Returns:
            The result.
        """
        del market, asked_at
        self.shown.append(quotes)
        return self._result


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
            overrides.pop("baseline", baseline),
            transport=overrides.pop("transport", None) or make_fake_vote_transport(),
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


def test_every_vote_sees_the_case_against_the_first_answer(
    forecast, make_fake_vote_transport
) -> None:
    """It is made from the checked quotes, paid for, and kept on the record."""
    case = "The last two times this was expected, it was put off."
    challenger = _Challenger(Counterargument(800_000, case, 9_000, "", "model-x"))
    votes = PromptRecordingTransport(make_fake_vote_transport())
    ledger = InMemoryForecastLedger()

    record = forecast(
        _Researcher("https://a.example/1"),
        challenger=challenger,
        transport=votes,
        ledger=ledger,
    )

    [shown] = challenger.shown
    assert [quote.url for quote in shown] == ["https://a.example/1"]
    assert len(votes.prompts) == 3
    assert all(case in prompt for prompt in votes.prompts)
    argued = f"the best case for NO, one-sided on purpose: {case}"
    assert f"Case against the first answer: {argued}" in record.rationale_markdown
    assert record.research_cost_micros == _COST_MICROS + 9_000
    [done] = ledger.events_by_type(CHALLENGE_DONE_EVENT)
    assert done.payload["case"] == case


def test_when_the_case_could_not_be_made_the_record_says_so(
    forecast, make_fake_vote_transport
) -> None:
    """The issue's last criterion. The votes go ahead on the evidence, shown
    nothing in its place, and the failed try is still paid for.
    """
    failed = Counterargument(None, "", 400_000, "provider_timeout", "model-x")
    votes = PromptRecordingTransport(make_fake_vote_transport())

    record = forecast(
        _Researcher("https://a.example/1"),
        challenger=_Challenger(failed),
        transport=votes,
    )

    assert "Case against the first answer: not done (provider_timeout)" in (
        record.rationale_markdown
    )
    assert record.abstention_reason is None
    assert record.research_cost_micros == _COST_MICROS + 400_000
    assert len(votes.prompts) == 3
    assert not any("the best case for" in prompt for prompt in votes.prompts)


def test_the_record_shows_the_base_rate_its_source_and_the_parts(
    forecast, make_fake_vote_transport
) -> None:
    """The first of issue #652's criteria. The votes are shown the rate too."""
    votes = PromptRecordingTransport(make_fake_vote_transport())

    record = forecast(_Researcher(base_rate_ppm=250_000), transport=votes)

    text = record.rationale_markdown
    assert f"Base rate: 25%: The bank cut at a meeting ({_COUNT_URL})" in text
    assert "Parts: Is inflation falling?; Do officials want to wait?" in text
    assert [citation.url for citation in record.citations] == [_COUNT_URL]
    shown = f"25%, going by the quote from {_COUNT_URL}"
    assert len(votes.prompts) == 3
    assert all(shown in prompt for prompt in votes.prompts)


@pytest.mark.parametrize("price_pips", [1_300, 8_700])
def test_the_base_rate_is_never_the_price(
    forecast, baseline: BaselineQuoteSnapshot, price_pips: int
) -> None:
    """The second. It is what the source said at any price, and when there is no
    source the price doesn't fill in for one.
    """
    priced = replace(baseline, price_pips=price_pips)

    counted = forecast(_Researcher(base_rate_ppm=250_000), baseline=priced)
    uncounted = forecast(_Researcher("https://a.example/1"), baseline=priced)

    assert "Base rate: 25%: " in counted.rationale_markdown
    assert "Base rate: not found (no_source)" in uncounted.rationale_markdown
    percent = f"{price_pips // 100}%"
    for record in (counted, uncounted):
        assert percent not in record.rationale_markdown


def test_a_run_over_recorded_evidence_claims_no_base_rate(
    market, baseline, created_at, research_tools, make_fake_vote_transport
) -> None:
    """No model split the question or looked for a rate there, and it says so."""
    record = run_pipeline(
        market,
        baseline,
        transport=make_fake_vote_transport(),
        created_at=created_at,
        research_tools=research_tools,
    )

    assert "Base rate: not done" in record.rationale_markdown
    assert "Parts: not done" in record.rationale_markdown


def test_a_run_with_nobody_to_argue_claims_no_counterargument(forecast) -> None:
    """Fixed text used to be recorded here as counterarguments considered."""
    record = forecast(_Researcher("https://a.example/1"))

    assert "Case against the first answer: not done" in record.rationale_markdown
    assert "counterpoint" not in record.rationale_markdown


def test_with_no_evidence_nobody_is_asked_to_argue(forecast) -> None:
    """The run has already ended, so nothing more is bought."""
    challenger = _Challenger(Counterargument(1, "A case.", 1, "", "model-x"))

    forecast(_Researcher(), challenger=challenger)

    assert challenger.shown == []

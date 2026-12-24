"""The cheap first look that decides which markets deserve research (issue #655).

A low-cost model reads the same question and rules the full forecast will read
and gives its own number. Full research is bought only when that number is far
enough from the price. These tests pin what the model is shown, how the decision
is made at its exact boundary, what is recorded about a skipped market, and that
the money is counted whichever way it goes.

Every reply here is recorded or made up; nothing reaches a network.
"""

from __future__ import annotations

import inspect
import json
from functools import partial
from typing import TYPE_CHECKING

import pytest

from windbreak.config.schema import ForecastConfig
from windbreak.forecast.budget import (
    BUDGET_DAY_EXHAUSTED_EVENT,
    BUDGET_FORECAST_EXCEEDED_EVENT,
    BUDGET_SPEND_RECORDED_EVENT,
    DEFAULT_MODEL_RATE_TABLE,
    DEFAULT_PER_FORECAST_BUDGET_MICROS,
    FIRST_LOOK_ATTEMPT_COST_MICROS,
    DailyBudgetExhaustedError,
    InMemoryBudgetLedger,
    PerForecastBudgetExceededError,
    ResearchBudget,
    TokenUsage,
)
from windbreak.forecast.cassettes import (
    CassetteMissError,
    Completion,
    RecordingCassette,
    ReplayCassette,
)
from windbreak.forecast.pipeline import run_pipeline
from windbreak.forecast.providers import (
    FixtureVoteProvider,
    ProviderForecast,
    ProviderResponseRejectedError,
    ProviderTimeoutError,
    build_vote_prompt,
)
from windbreak.forecast.providers._llm_http import DEFAULT_MAX_TOKENS
from windbreak.forecast.triage import (
    TRIAGE_FAILED_EVENT,
    TRIAGE_PROCEED_EVENT,
    TRIAGE_STOP_EVENT,
    TRIAGE_THRESHOLD_PPM,
    FirstLook,
    InMemoryTriageLedger,
    TriageModel,
    TriagePrior,
    run_stage0_prior,
    run_triaged_pipeline,
    should_run_full_pipeline,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime
    from pathlib import Path

    from windbreak.connector.models import NormalizedMarket
    from windbreak.forecast.cassettes import LlmRequest, LlmTransport
    from windbreak.forecast.providers import ForecastProvider
    from windbreak.forecast.records import BaselineQuoteSnapshot, ForecastRecord
    from windbreak.forecast.sandbox import ResearchTools
    from windbreak.forecast.sanitize import ResearchQuote

#: The `baseline` fixture's price (4500 pips) as a probability, in ppm.
_BASELINE_PPM = 450_000

#: A first look inside the band around the price, and one outside it.
_NEAR_PPM = 460_000
_FAR_PPM = 600_000

#: The model every test here says took the first look.
_MODEL = TriageModel("openai", "small-and-cheap")

#: What a made-up first look costs.
_LOOK_COST_MICROS = 700


def _reply(probability_ppm: int, *, abstain: bool = False) -> str:
    """Word a model's reply in the vote schema.

    Args:
        probability_ppm: The probability it gives.
        abstain: Whether it declines to answer (keyword-only).

    Returns:
        The JSON reply text.
    """
    return json.dumps(
        {
            "probability_ppm": probability_ppm,
            "rationale_summary": "a quick read of the rules",
            "abstain": abstain,
        }
    )


class _RecordingTransport:
    """An `LlmTransport` that keeps every request and gives one fixed reply."""

    def __init__(self, reply: str) -> None:
        """Store the reply.

        Args:
            reply: The text every call returns.
        """
        self._reply = reply
        self.requests: list[LlmRequest] = []

    def complete(self, request: LlmRequest) -> Completion:
        """Keep the request and reply.

        Args:
            request: The request to keep.

        Returns:
            The fixed reply.
        """
        self.requests.append(request)
        return Completion(text=self._reply)


class _PricedProvider:
    """A first-look provider that answers at a known cost, or fails at one."""

    def __init__(
        self,
        probability_ppm: int = _FAR_PPM,
        *,
        abstain: bool = False,
        fails: bool = False,
    ) -> None:
        """Say how this provider answers.

        Args:
            probability_ppm: The probability it gives.
            abstain: Whether it declines (keyword-only).
            fails: Whether it times out instead (keyword-only).
        """
        self._probability_ppm = probability_ppm
        self._abstain = abstain
        self._fails = fails
        self.calls = 0

    def forecast(
        self,
        market: NormalizedMarket,
        baseline: BaselineQuoteSnapshot,
        vote_index: int,
        quotes: tuple[ResearchQuote, ...],
    ) -> ProviderForecast:
        """Answer, or time out, at `_LOOK_COST_MICROS`.

        Args:
            market: The (unused) market.
            baseline: The (unused) baseline.
            vote_index: Which vote this is.
            quotes: The web quotes it was given.

        Returns:
            The answer.

        Raises:
            ProviderTimeoutError: When this provider was told to fail.
        """
        del market, baseline
        assert (vote_index, quotes) == (0, ())
        self.calls += 1
        if self._fails:
            timeout = ProviderTimeoutError()
            timeout.cost_micros = _LOOK_COST_MICROS
            raise timeout
        return ProviderForecast(
            probability_ppm=self._probability_ppm,
            rationale_summary="a quick read of the rules",
            citations=(),
            cost_micros=_LOOK_COST_MICROS,
            provider=_MODEL.provider,
            model_version=_MODEL.model_version,
            training_cutoff=_MODEL.training_cutoff,
            response_fingerprint="0" * 64,
            abstain=self._abstain,
        )


class _Full:
    """Real full research over recorded votes, counting how often it runs."""

    def __init__(
        self,
        market: NormalizedMarket,
        baseline: BaselineQuoteSnapshot,
        *,
        created_at: datetime,
        research_tools: ResearchTools,
        transport: LlmTransport,
    ) -> None:
        """Store what full research needs.

        Args:
            market: The market under forecast.
            baseline: The price it is struck against.
            created_at: The creation instant (keyword-only).
            research_tools: The offline research tools (keyword-only).
            transport: What the votes answer through (keyword-only).
        """
        self._run = partial(
            run_pipeline,
            market,
            baseline,
            transport=transport,
            created_at=created_at,
            research_tools=research_tools,
        )
        self.runs = 0

    def __call__(self, budget: ResearchBudget) -> ForecastRecord:
        """Run full research on the budget it is handed.

        Args:
            budget: What the forecast has left to spend.

        Returns:
            The full forecast record.
        """
        self.runs += 1
        return self._run(budget=budget)


@pytest.fixture
def full(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    created_at: datetime,
    research_tools: ResearchTools,
    make_fake_vote_transport: Callable[[], LlmTransport],
) -> _Full:
    """Provide full research over the package's market and recorded votes.

    Args:
        market: The market fixture.
        baseline: The price fixture.
        created_at: The creation-instant fixture.
        research_tools: The offline research tools fixture.
        make_fake_vote_transport: The recorded-vote transport factory.

    Returns:
        The callable.
    """
    return _Full(
        market,
        baseline,
        created_at=created_at,
        research_tools=research_tools,
        transport=make_fake_vote_transport(),
    )


def _look(provider: ForecastProvider) -> FirstLook:
    """Wrap a provider as a first look by the made-up model.

    Args:
        provider: What answers.

    Returns:
        The first look.
    """
    return FirstLook(_MODEL, provider)


# --- What the model is asked -----------------------------------------------------


def test_the_first_look_reads_the_question_and_the_rules(
    market: NormalizedMarket, baseline: BaselineQuoteSnapshot
) -> None:
    """It used to read a scrambled ID, which says nothing about the market."""
    transport = _RecordingTransport(_reply(_NEAR_PPM))

    run_stage0_prior(market, baseline, transport=transport, model=_MODEL)

    [request] = transport.requests
    assert market.title in request.prompt
    assert market.resolution_criteria in request.prompt
    assert (request.provider, request.model_version) == _MODEL


def test_the_first_look_is_asked_exactly_what_a_vote_is_asked(
    market: NormalizedMarket, baseline: BaselineQuoteSnapshot
) -> None:
    """One prompt means one screen for hostile text, and never the price."""
    transport = _RecordingTransport(_reply(_NEAR_PPM))

    run_stage0_prior(market, baseline, transport=transport)

    assert transport.requests[0].prompt == build_vote_prompt(market, baseline, 0)


def test_the_default_model_is_real_priced_and_the_configured_default(
    market: NormalizedMarket, baseline: BaselineQuoteSnapshot
) -> None:
    """An operator who names no model still gets a first look at a known price."""
    transport = _RecordingTransport(_reply(_NEAR_PPM))

    run_stage0_prior(market, baseline, transport=transport)

    [request] = transport.requests
    configured = ForecastConfig().triage_model
    assert (request.provider, request.model_version) == ("openai", "gpt-6-luna")
    assert (configured.provider, configured.model) == ("openai", "gpt-6-luna")
    assert request.model_version in DEFAULT_MODEL_RATE_TABLE.rates


def test_the_longest_default_reply_fits_in_one_try() -> None:
    """The per-try limit can't refuse a healthy look by the default model."""
    longest = TokenUsage(input_tokens=20_000, output_tokens=DEFAULT_MAX_TOKENS)

    cost = DEFAULT_MODEL_RATE_TABLE.micros_for(
        model_version="gpt-6-luna", usage=longest
    )

    assert cost == 10_000
    assert cost < FIRST_LOOK_ATTEMPT_COST_MICROS


# --- What its answer means -------------------------------------------------------


@pytest.mark.parametrize("ppm", [0, 520_000, 1_000_000])
def test_a_number_is_read_off_the_reply(
    market: NormalizedMarket, baseline: BaselineQuoteSnapshot, ppm: int
) -> None:
    """The probability is the model's own, both ends of the range included."""
    prior = run_stage0_prior(
        market, baseline, transport=_RecordingTransport(_reply(ppm))
    )

    assert prior == TriagePrior(prior_ppm=ppm, cost_micros=0, failure_code="")


def test_declining_is_an_answer_with_no_number(
    market: NormalizedMarket, baseline: BaselineQuoteSnapshot
) -> None:
    """A model that can't tell must not have its placeholder number used."""
    reply = _reply(_NEAR_PPM, abstain=True)

    prior = run_stage0_prior(market, baseline, transport=_RecordingTransport(reply))

    assert prior == TriagePrior(prior_ppm=None, cost_micros=0, failure_code="")


@pytest.mark.parametrize("reply", ["520000", "maybe", _reply(1_000_001), _reply(-1)])
def test_a_reply_outside_the_schema_is_refused(
    market: NormalizedMarket, baseline: BaselineQuoteSnapshot, reply: str
) -> None:
    """A bad reply is refused, never read as some default number."""
    with pytest.raises(ProviderResponseRejectedError):
        run_stage0_prior(market, baseline, transport=_RecordingTransport(reply))


@pytest.mark.parametrize(
    ("prior_ppm", "operator_flagged", "refresh_triggered", "expected"),
    [
        (499_999, False, False, False),
        (500_000, False, False, True),
        (400_001, False, False, False),
        (400_000, False, False, True),
        (_NEAR_PPM, True, False, True),
        (_NEAR_PPM, False, True, True),
        (None, False, False, True),
    ],
    ids=[
        "one-below",
        "exactly-at",
        "one-below-the-other-side",
        "exactly-at-the-other-side",
        "operator",
        "refresh",
        "declined",
    ],
)
def test_what_deserves_full_research(
    prior_ppm: int | None,
    operator_flagged: bool,
    refresh_triggered: bool,
    expected: bool,
) -> None:
    """Five points or more from the price, a flag, or a model that can't tell."""
    assert TRIAGE_THRESHOLD_PPM == ForecastConfig().triage_threshold_ppm == 50_000
    assert (
        should_run_full_pipeline(
            prior_ppm,
            _BASELINE_PPM,
            triage_threshold_ppm=TRIAGE_THRESHOLD_PPM,
            operator_flagged=operator_flagged,
            refresh_triggered=refresh_triggered,
        )
        is expected
    )


# --- The run: skipped, researched, failed ----------------------------------------


def test_a_skipped_market_is_recorded_with_the_number_and_buys_nothing(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    created_at: datetime,
    research_budget: ResearchBudget,
    full: _Full,
) -> None:
    """What was skipped, and on what number, can be checked once it settles."""
    ledger = InMemoryTriageLedger()

    record = run_triaged_pipeline(
        market,
        baseline,
        first_look=_look(_PricedProvider(_NEAR_PPM)),
        run_full=full,
        ledger=ledger,
        created_at=created_at,
        budget=research_budget,
    )

    assert record is None
    assert full.runs == 0
    [stop] = ledger.events_by_type(TRIAGE_STOP_EVENT)
    assert ledger.events_by_type(TRIAGE_PROCEED_EVENT) == ()
    assert stop.ts == "2024-12-10T12:00:00.000000Z"
    assert stop.payload == {
        "market_ticker": market.ticker,
        "prior_ppm": _NEAR_PPM,
        "baseline_ppm": _BASELINE_PPM,
        "triage_threshold_ppm": 50_000,
        "operator_flagged": False,
        "refresh_triggered": False,
        "triage_cost_micros": _LOOK_COST_MICROS,
        "triage_provider": "openai",
        "triage_model_version": "small-and-cheap",
        "failure_code": "",
    }


def test_a_market_the_look_disagrees_with_gets_full_research(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    created_at: datetime,
    research_budget: ResearchBudget,
    full: _Full,
) -> None:
    """The forecast is the full one, untouched by the first look's number."""
    ledger = InMemoryTriageLedger()

    record = run_triaged_pipeline(
        market,
        baseline,
        first_look=_look(_PricedProvider(_FAR_PPM)),
        run_full=full,
        ledger=ledger,
        created_at=created_at,
        budget=research_budget,
    )

    assert full.runs == 1
    assert record is not None
    assert record.triage_stage == "full"
    assert record.ai_probability_ppm == _BASELINE_PPM
    [proceed] = ledger.events_by_type(TRIAGE_PROCEED_EVENT)
    assert proceed.payload["prior_ppm"] == _FAR_PPM
    assert ledger.events_by_type(TRIAGE_STOP_EVENT) == ()


def test_a_look_that_cant_tell_leaves_it_to_full_research(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    created_at: datetime,
    research_budget: ResearchBudget,
    full: _Full,
) -> None:
    """Declining rules nothing out, and is recorded as no number."""
    ledger = InMemoryTriageLedger()

    run_triaged_pipeline(
        market,
        baseline,
        first_look=_look(_PricedProvider(_NEAR_PPM, abstain=True)),
        run_full=full,
        ledger=ledger,
        created_at=created_at,
        budget=research_budget,
    )

    assert full.runs == 1
    [proceed] = ledger.events_by_type(TRIAGE_PROCEED_EVENT)
    assert proceed.payload["prior_ppm"] is None
    assert proceed.payload["failure_code"] == ""


def test_a_failed_look_is_recorded_as_not_done_and_still_paid_for(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    created_at: datetime,
    full: _Full,
) -> None:
    """No answer is not an answer: nothing stands in for it, no research follows."""
    ledger = InMemoryTriageLedger()
    spend = InMemoryBudgetLedger()

    record = run_triaged_pipeline(
        market,
        baseline,
        first_look=_look(_PricedProvider(fails=True)),
        run_full=full,
        ledger=ledger,
        created_at=created_at,
        budget=ResearchBudget(ledger=spend),
    )

    assert record is None
    assert full.runs == 0
    [failed] = ledger.events_by_type(TRIAGE_FAILED_EVENT)
    assert failed.payload["prior_ppm"] is None
    assert failed.payload["failure_code"] == "provider_timeout"
    assert failed.payload["triage_cost_micros"] == _LOOK_COST_MICROS
    [charge] = spend.events_by_type(BUDGET_SPEND_RECORDED_EVENT)
    assert charge.payload["cost_micros"] == _LOOK_COST_MICROS


@pytest.mark.parametrize("flag", ["operator_flagged", "refresh_triggered"])
@pytest.mark.parametrize("fails", [False, True])
def test_a_flag_gets_full_research_whatever_the_look_says(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    created_at: datetime,
    research_budget: ResearchBudget,
    full: _Full,
    flag: str,
    fails: bool,
) -> None:
    """Neither a near number nor a failed call overrules a request for research."""
    ledger = InMemoryTriageLedger()

    record = run_triaged_pipeline(
        market,
        baseline,
        first_look=_look(_PricedProvider(_NEAR_PPM, fails=fails)),
        run_full=full,
        ledger=ledger,
        created_at=created_at,
        budget=research_budget,
        operator_flagged=flag == "operator_flagged",
        refresh_triggered=flag == "refresh_triggered",
    )

    assert record is not None
    [proceed] = ledger.events_by_type(TRIAGE_PROCEED_EVENT)
    assert proceed.payload[flag] is True


def test_the_configured_threshold_decides(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    created_at: datetime,
    research_budget: ResearchBudget,
    full: _Full,
) -> None:
    """A tighter threshold researches what the default would skip."""
    ledger = InMemoryTriageLedger()

    run_triaged_pipeline(
        market,
        baseline,
        first_look=_look(_PricedProvider(_NEAR_PPM)),
        run_full=full,
        ledger=ledger,
        created_at=created_at,
        budget=research_budget,
        triage_threshold_ppm=10_000,
    )

    [proceed] = ledger.events_by_type(TRIAGE_PROCEED_EVENT)
    assert proceed.payload["triage_threshold_ppm"] == 10_000


# --- The money -------------------------------------------------------------------


def test_there_is_no_run_without_a_budget() -> None:
    """An omitted limit would look just like a deliberate "no limit"."""
    parameter = inspect.signature(run_triaged_pipeline).parameters["budget"]

    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is inspect.Parameter.empty
    assert parameter.annotation == "ResearchBudget"


def test_an_exhausted_day_stops_before_the_first_look_is_bought(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    created_at: datetime,
    full: _Full,
) -> None:
    """The first look is itself a paid call, so the check comes before it."""
    spend = InMemoryBudgetLedger()
    budget = ResearchBudget(per_day_micros=1, ledger=spend)
    budget.charge_forecast(1, market_ticker=market.ticker, at=created_at)
    provider = _PricedProvider()
    ledger = InMemoryTriageLedger()

    with pytest.raises(DailyBudgetExhaustedError):
        run_triaged_pipeline(
            market,
            baseline,
            first_look=_look(provider),
            run_full=full,
            ledger=ledger,
            created_at=created_at,
            budget=budget,
        )

    assert (provider.calls, full.runs) == (0, 0)
    assert ledger.events_by_type(TRIAGE_PROCEED_EVENT) == ()
    assert len(spend.events_by_type(BUDGET_DAY_EXHAUSTED_EVENT)) == 1


def test_both_stages_are_charged_once_each(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    created_at: datetime,
    full: _Full,
) -> None:
    """The day pays for the look and the research; the record holds only its own."""
    spend = InMemoryBudgetLedger()
    budget = ResearchBudget(ledger=spend)

    record = run_triaged_pipeline(
        market,
        baseline,
        first_look=_look(_PricedProvider()),
        run_full=full,
        ledger=InMemoryTriageLedger(),
        created_at=created_at,
        budget=budget,
    )

    assert record is not None
    charges = [
        event.payload["cost_micros"]
        for event in spend.events_by_type(BUDGET_SPEND_RECORDED_EVENT)
    ]
    assert charges == [_LOOK_COST_MICROS, 30_000]
    assert record.research_cost_micros == 30_000
    assert budget.month_spent_micros(at=created_at) == _LOOK_COST_MICROS + 30_000


def test_one_forecasts_limit_covers_both_stages(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    created_at: datetime,
    full: _Full,
) -> None:
    """Neither stage alone breaks the limit; together they do, and it is seen."""
    total = _LOOK_COST_MICROS + 30_000
    spend = InMemoryBudgetLedger()
    ledger = InMemoryTriageLedger()

    with pytest.raises(PerForecastBudgetExceededError) as breach:
        run_triaged_pipeline(
            market,
            baseline,
            first_look=_look(_PricedProvider()),
            run_full=full,
            ledger=ledger,
            created_at=created_at,
            budget=ResearchBudget(per_forecast_micros=total - 1, ledger=spend),
        )

    assert breach.value.cost_micros == total
    [exceeded] = spend.events_by_type(BUDGET_FORECAST_EXCEEDED_EVENT)
    assert exceeded.payload["cost_micros"] == total
    # Recorded before the research began, so the look isn't lost with the run.
    assert len(ledger.events_by_type(TRIAGE_PROCEED_EVENT)) == 1


def test_the_research_after_a_look_needs_only_what_is_left_of_its_limit(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    created_at: datetime,
    full: _Full,
) -> None:
    """A month with room for exactly one forecast must finish the one it starts.

    The look is paid out of the forecast's own limit. Asking for the whole limit
    again afterwards would buy the look and then refuse the research.
    """
    budget = ResearchBudget(
        per_month_micros=DEFAULT_PER_FORECAST_BUDGET_MICROS,
        ledger=InMemoryBudgetLedger(),
    )

    record = run_triaged_pipeline(
        market,
        baseline,
        first_look=_look(_PricedProvider()),
        run_full=full,
        ledger=InMemoryTriageLedger(),
        created_at=created_at,
        budget=budget,
    )

    assert record is not None


# --- Recording and replay --------------------------------------------------------


def test_a_recorded_first_look_replays_the_same(
    market: NormalizedMarket, baseline: BaselineQuoteSnapshot, tmp_path: Path
) -> None:
    """The recording script's path: record once, then replay with no network."""
    path = tmp_path / "first_look.json"
    recorder = RecordingCassette(
        transport=_RecordingTransport(_reply(510_000)), path=path
    )

    recorded = run_stage0_prior(market, baseline, transport=recorder)
    replayed = run_stage0_prior(
        market, baseline, transport=ReplayCassette.from_path(path)
    )

    assert replayed == recorded
    assert replayed.prior_ppm == 510_000


def test_the_committed_example_answers_no_real_question(
    fixture_dir: Path, market: NormalizedMarket, baseline: BaselineQuoteSnapshot
) -> None:
    """The example file is a placeholder, so it can't pass for a recording."""
    replay = ReplayCassette.from_path(fixture_dir / "triage_stage0_cassette.json")
    provider = FixtureVoteProvider(replay, _MODEL)

    with pytest.raises(CassetteMissError):
        provider.forecast(market, baseline, 0, ())

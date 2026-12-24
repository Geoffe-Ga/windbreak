"""Config-to-engine provider wiring (issues #344, #269).

:mod:`windbreak.scheduler.provider_wiring` sits on the SPEC S8.3 boundary: the
forecast engine may not import ``windbreak.config``, so every translation from
an operator's configuration into an engine object happens here. These tests
drive that translation directly, where
``tests/integration/test_paper_live_providers.py`` drives it through the whole
composition root.

Nothing here reaches a network.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from tests import research_replies
from windbreak.config.schema import (
    PROVIDER_TRANSPORT_CASSETTE,
    PROVIDER_TRANSPORT_LIVE,
    EnsembleMemberConfig,
    ModelRef,
    ModelTokenPrice,
    ProviderPrice,
    ProviderRetryConfig,
    ProviderTransportConfig,
    ResearchSettings,
    WindbreakConfig,
)
from windbreak.connector.models import NormalizedMarket
from windbreak.forecast.budget import STAGE0_PRIOR_COST_MICROS, TokenUsage
from windbreak.forecast.cassettes import Completion
from windbreak.forecast.providers import (
    FixtureVoteProvider,
    HttpRequest,
    HttpResponse,
    ProviderCostOverrunError,
    ProviderTimeoutError,
    RetryingProvider,
)
from windbreak.forecast.providers.time_limit import time_left_ms
from windbreak.forecast.records import BaselineQuoteSnapshot
from windbreak.forecast.sandbox import EgressDeniedError
from windbreak.scheduler.provider_wiring import (
    LiveProviderHttp,
    OfflineResearchTransport,
    build_challenger,
    build_first_look,
    build_live_llm_transport,
    build_live_research_tools,
    build_provider_factory,
    build_researcher,
    forecasters_do_research,
    is_live_mode,
    live_model_providers,
    models_in_use,
    offline_research_tools,
    price_table_from_config,
    rate_table_from_config,
    readable_sites,
    retry_policy_from_config,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


class _StubHttpTransport:
    """An `HttpTransport` double that is never expected to be dialed."""

    def send(self, request: object) -> object:
        """Fail loudly if dialed.

        Args:
            request: The (rejected) request.

        Raises:
            AssertionError: Always.
        """
        msg = f"unexpected dial: {request!r}"
        raise AssertionError(msg)


class _StubMember:
    """A structural `EnsembleMemberLike` naming one provider.

    Attributes:
        provider: The provider identifier.
        model_version: The pinned model version.
        training_cutoff: The declared training cutoff.
    """

    def __init__(self, provider: str) -> None:
        """Store the provider and fixed provenance.

        Args:
            provider: The provider identifier.
        """
        self.provider = provider
        self.model_version = "pinned-for-test"
        self.training_cutoff = "2025-01-01"


#: A schema-valid vote body the metered wiring tests drive a real vote through.
_VOTE_JSON = (
    '{"probability_ppm": 500000, "rationale_summary": "steady", "abstain": false}'
)


class _StubLlmTransport:
    """An `LlmTransport` double returning a fixed completion."""

    def __init__(
        self, *, response: str = "{}", usage: TokenUsage | None = None
    ) -> None:
        """Store the canned completion text and its reported token usage.

        Args:
            response: The completion text every call returns (keyword-only).
            usage: The token accounting every completion reports, or `None` for
                a response that reported none (keyword-only).
        """
        self._response = response
        self._usage = usage

    def complete(self, request: object) -> Completion:
        """Return a fixed completion.

        Args:
            request: The (unused) completion request.

        Returns:
            The stored `Completion`.
        """
        del request
        return Completion(text=self._response, usage=self._usage)


class _TimingOutTransport:
    """An `LlmTransport` double whose every call times out."""

    def __init__(self) -> None:
        """Start with no calls made."""
        self.calls = 0

    def complete(self, request: object) -> Completion:
        """Count the call and time out.

        Args:
            request: The (unused) completion request.

        Raises:
            ProviderTimeoutError: Always.
        """
        del request
        self.calls += 1
        raise ProviderTimeoutError


def _market() -> NormalizedMarket:
    """Build a minimal, valid market for a wiring-level vote.

    Returns:
        A `NormalizedMarket` the vote prompt builder accepts.
    """
    return NormalizedMarket(
        exchange="fake-exchange",
        ticker="KXWIRE-01",
        event_ticker="KXWIRE",
        title="Does the configured rate reach the meter?",
        resolution_criteria="Resolves YES if it does.",
        category="economics",
        close_time=datetime(2024, 12, 18, 19, tzinfo=UTC),
        expected_resolution_time=None,
        market_type="fully_collateralized_binary",
        price_tick_pips=100,
        min_order_contract_centis=100,
        fractional_trading_enabled=False,
        mutually_exclusive_group_id=None,
        jurisdiction_status="eligible",
        raw_exchange_payload_hash="sha256:abc123",
        volume_24h_micros=0,
    )


def _baseline() -> BaselineQuoteSnapshot:
    """Build the baseline quote snapshot the vote prompt renders.

    Returns:
        A `BaselineQuoteSnapshot` for `_market`.
    """
    return BaselineQuoteSnapshot(
        snapshot_id="snap-wiring-0001",
        price_pips=4500,
        fetched_at=datetime(2024, 12, 10, 12, tzinfo=UTC),
    )


def _config(**transport: object) -> WindbreakConfig:
    """Build a configuration whose provider transport section is overridden.

    Args:
        **transport: `ProviderTransportConfig` field overrides.

    Returns:
        The configuration under test.
    """
    base = WindbreakConfig()
    forecast = dataclasses.replace(
        base.forecast, provider_transport=ProviderTransportConfig(**transport)
    )
    return dataclasses.replace(base, forecast=forecast)


def _live_http(
    llm: dict[str, object] | None = None, *, research: bool = False
) -> LiveProviderHttp:
    """Build a live seam bundle over stub transports.

    Args:
        llm: The per-provider transports, or `None` for both known providers.
        research: Whether to supply live research transports.

    Returns:
        The bundle under test.
    """
    stub = _StubHttpTransport()
    return LiveProviderHttp(
        llm=llm if llm is not None else {"anthropic": stub, "openai": stub},
        research=stub if research else None,
        fetch=stub if research else None,
    )


# --- Mode selection ---------------------------------------------------------------


def test_cassette_mode_reads_as_not_live() -> None:
    """The default mode is the offline one."""
    assert is_live_mode(_config(mode=PROVIDER_TRANSPORT_CASSETTE)) is False


def test_live_mode_reads_as_live() -> None:
    """The explicit live token selects live."""
    assert is_live_mode(_config(mode=PROVIDER_TRANSPORT_LIVE)) is True


def test_an_unknown_mode_refuses_rather_than_defaulting() -> None:
    """Silently choosing a default would discard a stated operator intent."""
    with pytest.raises(ValueError, match="unknown"):
        is_live_mode(_config(mode="almost-live"))


def test_the_unknown_mode_message_names_both_valid_modes() -> None:
    """An operator who mistyped needs to be told what was expected."""
    with pytest.raises(ValueError) as excinfo:
        is_live_mode(_config(mode="almost-live"))

    assert PROVIDER_TRANSPORT_CASSETTE in str(excinfo.value)
    assert PROVIDER_TRANSPORT_LIVE in str(excinfo.value)


# --- Retry policy and price table translation -------------------------------------


def test_the_retry_policy_carries_every_configured_bound() -> None:
    """All four bounds reach the engine's policy, none defaulted away."""
    policy = retry_policy_from_config(
        _config(
            retry=ProviderRetryConfig(
                max_attempts=7,
                total_deadline_ms=12_345,
                backoff_base_ms=13,
                max_cost_micros=4_242_424,
            )
        )
    )

    assert policy.max_attempts == 7
    assert policy.total_deadline_ms == 12_345
    assert policy.backoff_base_ms == 13
    assert policy.max_cost_micros == 4_242_424


def test_a_non_positive_retry_bound_refuses_to_start() -> None:
    """An unbounded retry loop against a paid provider must not be buildable."""
    with pytest.raises(ValueError, match="max_attempts"):
        retry_policy_from_config(_config(retry=ProviderRetryConfig(max_attempts=0)))


def test_the_price_table_carries_every_configured_price() -> None:
    """Operator prices reach the table verbatim."""
    table = price_table_from_config(
        _config(
            prices=(ProviderPrice("anthropic", 111), ProviderPrice("openai", 222)),
            unknown_provider_price_micros=999,
        )
    )

    assert table.price_micros("anthropic") == 111
    assert table.price_micros("openai") == 222


def test_an_unpriced_provider_falls_back_to_the_configured_ceiling() -> None:
    """An unknown provider is priced high, never free."""
    table = price_table_from_config(
        _config(
            prices=(ProviderPrice("anthropic", 111),),
            unknown_provider_price_micros=999,
        )
    )

    assert table.price_micros("a-provider-nobody-priced") == 999


def test_a_zero_price_refuses_to_start() -> None:
    """A zero list price would let a provider evade its budget entirely."""
    with pytest.raises(ValueError):
        price_table_from_config(_config(prices=(ProviderPrice("anthropic", 0),)))


# --- Metered rate table (issue #451) ------------------------------------------------


def test_the_rate_table_carries_every_configured_token_rate() -> None:
    """Operator token rates reach the metered table verbatim."""
    table = rate_table_from_config(
        _config(
            token_prices=(
                ModelTokenPrice("model-a", 3_000_000, 15_000_000),
                ModelTokenPrice("model-b", 1_000_000, 4_000_000),
            ),
            unmetered_response_micros=888,
        )
    )

    assert (
        table.micros_for(
            model_version="model-a",
            usage=TokenUsage(input_tokens=1_000, output_tokens=100),
        )
        == 4_500
    )
    assert (
        table.micros_for(
            model_version="model-b",
            usage=TokenUsage(input_tokens=1_000, output_tokens=100),
        )
        == 1_400
    )


def test_an_unrated_model_falls_back_to_the_configured_unmetered_charge() -> None:
    """A model the operator never rated is charged high, never free."""
    table = rate_table_from_config(
        _config(
            token_prices=(ModelTokenPrice("model-a", 3_000_000, 15_000_000),),
            unmetered_response_micros=888,
        )
    )

    assert (
        table.micros_for(
            model_version="a-model-nobody-rated",
            usage=TokenUsage(input_tokens=1_000, output_tokens=100),
        )
        == 888
    )


def test_a_zero_token_rate_refuses_to_start() -> None:
    """A zero-rated model would bill nothing however many tokens it burned."""
    with pytest.raises(ValueError):
        rate_table_from_config(
            _config(token_prices=(ModelTokenPrice("model-a", 0, 15_000_000),))
        )


def test_a_zero_unmetered_charge_refuses_to_start() -> None:
    """A zero fail-closed charge would make every unmeasurable vote free."""
    with pytest.raises(ValueError):
        rate_table_from_config(_config(unmetered_response_micros=0))


# --- Provider factory ---------------------------------------------------------------


def test_the_offline_factory_builds_a_bare_fixture_provider() -> None:
    """Replaying a recording is neither priced nor retried."""
    factory = build_provider_factory(_config(), live=False)

    provider = factory(_StubLlmTransport(), _StubMember("openai"))

    assert isinstance(provider, FixtureVoteProvider)


def test_the_live_factory_wraps_in_a_retrying_provider() -> None:
    """Every live vote runs under the configured bounded-retry policy."""
    factory = build_provider_factory(_config(mode=PROVIDER_TRANSPORT_LIVE), live=True)

    provider = factory(_StubLlmTransport(), _StubMember("openai"))

    assert isinstance(provider, RetryingProvider)


def test_the_live_factory_meters_a_vote_at_the_configured_token_rates() -> None:
    """The configured rate table actually reaches the vote that is charged.

    The wiring test, not a table test: it drives a real vote through the
    factory the composition root returns and asserts the *charge*, so deleting
    the ``rate_table=`` argument in ``build_provider_factory`` fails here even
    though every table-level test above still passes. The configured rate is
    deliberately unlike the configured list price, so the assertion cannot be
    satisfied by the pre-gate estimate.
    """
    factory = build_provider_factory(
        _config(
            mode=PROVIDER_TRANSPORT_LIVE,
            prices=(ProviderPrice("openai", 200_000),),
            token_prices=(ModelTokenPrice("pinned-for-test", 3_000_000, 15_000_000),),
            unmetered_response_micros=888_000,
        ),
        live=True,
    )
    transport = _StubLlmTransport(
        response=_VOTE_JSON, usage=TokenUsage(input_tokens=1_000, output_tokens=100)
    )

    provider = factory(transport, _StubMember("openai"))
    result = provider.forecast(_market(), _baseline(), 0, ())

    assert result.cost_micros == 4_500


def test_the_live_factory_fails_closed_on_a_vote_reporting_no_usage() -> None:
    """A live vote whose response reported no usage books the configured bound.

    Proves the fail-closed figure is wired too, not merely the rates: without
    it a response with no token accounting would be charged nothing.
    """
    factory = build_provider_factory(
        _config(
            mode=PROVIDER_TRANSPORT_LIVE,
            prices=(ProviderPrice("openai", 200_000),),
            token_prices=(ModelTokenPrice("pinned-for-test", 3_000_000, 15_000_000),),
            unmetered_response_micros=888_000,
        ),
        live=True,
    )
    transport = _StubLlmTransport(response=_VOTE_JSON)

    provider = factory(transport, _StubMember("openai"))
    result = provider.forecast(_market(), _baseline(), 0, ())

    assert result.cost_micros == 888_000


def test_the_factory_takes_the_transport_per_call() -> None:
    """The factory is a policy, not a closure over one transport.

    This is what keeps ``dataclasses.replace(deps, transport=...)`` reaching the
    vote stage instead of voting against whatever was wired at composition time.
    """
    factory = build_provider_factory(_config(), live=False)
    first, second = _StubLlmTransport(), _StubLlmTransport()

    assert factory(first, _StubMember("openai")) is not factory(
        second, _StubMember("openai")
    )


# --- The cheap first look -----------------------------------------------------------


def _first_look_config(**transport: object) -> WindbreakConfig:
    """Build a live config whose first look is taken by a small Anthropic model.

    Args:
        **transport: `ProviderTransportConfig` field overrides.

    Returns:
        The configuration under test.
    """
    config = _config(mode=PROVIDER_TRANSPORT_LIVE, **transport)
    return dataclasses.replace(
        config,
        forecast=dataclasses.replace(
            config.forecast, triage_model=ModelRef("anthropic", "small-and-cheap")
        ),
    )


def test_the_first_look_asks_the_configured_model_at_its_own_rates() -> None:
    """The operator's choice of model reaches the call and the bill."""
    config = _first_look_config(
        token_prices=(ModelTokenPrice("small-and-cheap", 100_000, 500_000),)
    )
    transport = _StubLlmTransport(
        response=_VOTE_JSON, usage=TokenUsage(input_tokens=3_000, output_tokens=1_000)
    )

    look = build_first_look(config)(transport)
    answer = look.provider.forecast(_market(), _baseline(), 0, ())

    assert look.model == ("anthropic", "small-and-cheap")
    assert (answer.provider, answer.model_version) == look.model
    assert answer.cost_micros == 800


def test_a_first_look_of_unknown_cost_is_booked_small() -> None:
    """Not at a vote's fail-closed dollar, which would buy a thousand looks."""
    look = build_first_look(_first_look_config())(
        _StubLlmTransport(response=_VOTE_JSON)
    )

    answer = look.provider.forecast(_market(), _baseline(), 0, ())

    assert answer.cost_micros == 20_000


def test_a_first_look_that_keeps_failing_stays_inside_its_limit() -> None:
    """Three tries at most, all together no more than one look may cost."""
    transport = _TimingOutTransport()
    config = _first_look_config(
        retry=ProviderRetryConfig(max_attempts=9, backoff_base_ms=1)
    )

    look = build_first_look(config)(transport)
    with pytest.raises(ProviderCostOverrunError) as stopped:
        look.provider.forecast(_market(), _baseline(), 0, ())

    assert transport.calls == 3
    assert stopped.value.cost_micros == STAGE0_PRIOR_COST_MICROS == 60_000


def test_the_first_looks_provider_is_one_a_live_run_must_reach() -> None:
    """Named last, once, and only added when no vote already names it."""
    assert live_model_providers(_ensemble_config("openai")) == ("openai", "anthropic")
    assert live_model_providers(_ensemble_config("anthropic")) == ("anthropic",)


# --- Live LLM routing ---------------------------------------------------------------


def _ensemble_config(*providers: str) -> WindbreakConfig:
    """Build a live-mode config whose vote ensemble names ``providers``.

    Args:
        *providers: The provider identifiers the ensemble draws on.

    Returns:
        The configuration under test.
    """
    base = WindbreakConfig()
    forecast = dataclasses.replace(
        base.forecast,
        provider_transport=ProviderTransportConfig(mode=PROVIDER_TRANSPORT_LIVE),
        vote_ensemble=tuple(
            EnsembleMemberConfig(provider, f"{provider}-pinned", "2025-01-01")
            for provider in providers
        ),
        triage_model=ModelRef("anthropic", "small-and-cheap"),
    )
    return dataclasses.replace(base, forecast=forecast)


def test_every_known_provider_gets_an_adapter() -> None:
    """Both providers with a live adapter are routable."""
    transport = build_live_llm_transport(
        _ensemble_config("anthropic", "openai"), _live_http()
    )

    assert transport.complete is not None


def test_a_provider_with_no_adapter_is_discarded_as_a_vote_failure() -> None:
    """An unroutable provider fails as a *vote*, never as a bare `KeyError`.

    A `KeyError` is caught by neither `RetryingProvider.forecast` nor
    `pipeline._collect_provider_forecasts` (both catch `ProviderVoteError`
    only), so it would escape `run_pipeline` and crash the whole tick. Raising a
    taxonomy leaf instead means the vote is discarded like any other failure and
    the run degrades to quorum abstention.
    """
    from windbreak.forecast.cassettes import LlmRequest
    from windbreak.forecast.providers import ProviderNotRoutableError

    transport = build_live_llm_transport(
        _ensemble_config("a-provider-with-no-adapter"),
        _live_http({"a-provider-with-no-adapter": _StubHttpTransport()}),
        validate=False,
    )

    with pytest.raises(ProviderNotRoutableError) as excinfo:
        transport.complete(
            LlmRequest(
                provider="a-provider-with-no-adapter",
                model_version="v",
                prompt="p",
            )
        )

    assert "a-provider-with-no-adapter" in str(excinfo.value)


def test_an_unroutable_provider_failure_is_a_vote_error() -> None:
    """It must sit under the type both discard paths actually catch."""
    from windbreak.forecast.cassettes import LlmRequest
    from windbreak.forecast.providers import ProviderVoteError

    transport = build_live_llm_transport(
        _ensemble_config("nope"),
        _live_http({"nope": _StubHttpTransport()}),
        validate=False,
    )

    with pytest.raises(ProviderVoteError):
        transport.complete(LlmRequest(provider="nope", model_version="v", prompt="p"))


def test_an_unroutable_provider_failure_is_not_retried() -> None:
    """A missing route will not appear on a second attempt."""
    from windbreak.forecast.providers import ProviderNotRoutableError
    from windbreak.forecast.providers.retry import _is_retryable

    assert not _is_retryable(ProviderNotRoutableError("nope"))


# --- Startup validation: an unroutable ensemble refuses to start ------------------


def test_a_live_ensemble_naming_an_unroutable_provider_refuses_to_start() -> None:
    """The misconfiguration is refused cleanly, before any tick runs."""
    with pytest.raises(ValueError, match="mistral"):
        build_live_llm_transport(
            _ensemble_config("mistral"),
            _live_http({"mistral": _StubHttpTransport()}),
        )


# --- FutureSearch, a forecaster that does its own research (issue #555) -----------


def _futuresearch_config(
    *efforts: str, votes: tuple[str, ...] = (), per_forecast_micros: int = 4_660_000
) -> WindbreakConfig:
    """Build a live config whose ensemble buys FutureSearch at ``efforts``.

    Args:
        *efforts: The effort level of each FutureSearch member.
        votes: The AI vendors that vote beside it (keyword-only).
        per_forecast_micros: The most one forecast may cost (keyword-only).

    Returns:
        The configuration under test.
    """
    base = _ensemble_config(*votes)
    members = tuple(
        EnsembleMemberConfig("futuresearch", effort, "server-managed")
        for effort in efforts
    )
    return dataclasses.replace(
        base,
        forecast=dataclasses.replace(
            base.forecast,
            vote_ensemble=base.forecast.vote_ensemble + members,
            budget=dataclasses.replace(
                base.forecast.budget, per_forecast_micros=per_forecast_micros
            ),
        ),
    )


def _with_futuresearch() -> LiveProviderHttp:
    """Build the live seams with FutureSearch's among them."""
    return dataclasses.replace(_live_http(), futuresearch=_StubHttpTransport())


def test_a_futuresearch_member_starts_beside_the_first_looks_vendor() -> None:
    """Its transport is its own, so it is never sent another vendor's prompt."""
    config = _futuresearch_config("low")

    build_live_llm_transport(config, _with_futuresearch())

    assert live_model_providers(config) == ("anthropic",)
    assert models_in_use(config) == (ModelRef("anthropic", "small-and-cheap"),)


@pytest.mark.parametrize(
    ("config", "http", "said"),
    [
        pytest.param(
            _futuresearch_config("fs-pinned"),
            _with_futuresearch(),
            r"\['fs-pinned'\].*\['high', 'low'\]",
            id="an effort it does not sell",
        ),
        pytest.param(
            _futuresearch_config("low"),
            _live_http(),
            "no live HTTP seam",
            id="no transport",
        ),
        pytest.param(
            _futuresearch_config("high"),
            _with_futuresearch(),
            "5060000 micros.*per_forecast_micros",
            id="dearer than a forecast may be",
        ),
        pytest.param(
            _futuresearch_config("low", "low"),
            _with_futuresearch(),
            "6060000 micros",
            id="two of them together",
        ),
    ],
)
def test_a_futuresearch_forecast_that_could_only_fail_is_never_started(
    config: WindbreakConfig, http: LiveProviderHttp, said: str
) -> None:
    """The refusal comes at startup, before one is bought (issue #558)."""
    with pytest.raises(ValueError, match=said):
        build_live_llm_transport(config, http)


def test_the_dearer_effort_starts_once_the_limit_is_raised_for_it() -> None:
    """Exactly what a first look and one forecast may cost is enough."""
    config = _futuresearch_config("high", per_forecast_micros=5_060_000)

    assert build_live_llm_transport(config, _with_futuresearch()) is not None


@pytest.mark.parametrize(
    ("efforts", "votes", "expected"),
    [
        (("low",), (), True),
        (("low", "high"), (), True),
        (("low",), ("openai",), False),
        ((), ("openai",), False),
    ],
)
def test_research_is_left_to_the_forecasters_only_when_all_of_them_do_it(
    efforts: tuple[str, ...], votes: tuple[str, ...], expected: bool
) -> None:
    """One AI vote among them still needs evidence to go on (issue #556)."""
    config = _futuresearch_config(*efforts, votes=votes)

    assert forecasters_do_research(config) is expected


def test_the_refusal_names_the_routable_providers() -> None:
    """An operator who typo'd a provider needs to be told what is routable."""
    with pytest.raises(ValueError) as excinfo:
        build_live_llm_transport(
            _ensemble_config("anthropi"), _live_http({"anthropi": _StubHttpTransport()})
        )

    assert "anthropic" in str(excinfo.value)


def test_an_ensemble_provider_absent_from_the_supplied_seams_refuses() -> None:
    """A routable provider still needs a transport actually built for it."""
    with pytest.raises(ValueError, match="openai"):
        build_live_llm_transport(
            _ensemble_config("openai"), _live_http({"anthropic": _StubHttpTransport()})
        )


def test_a_fully_routable_live_ensemble_builds() -> None:
    """The supported configuration is unaffected by the new guard."""
    transport = build_live_llm_transport(
        _ensemble_config("anthropic", "openai"), _live_http()
    )

    assert transport is not None


def test_a_provider_with_no_adapter_is_dropped_rather_than_guessed_at() -> None:
    """An unknown provider has no live route, so it fails closed at vote time."""
    from windbreak.forecast.cassettes import LlmRequest
    from windbreak.forecast.providers import ProviderNotRoutableError

    transport = build_live_llm_transport(
        _ensemble_config("anthropic"), _live_http(), validate=False
    )

    with pytest.raises(ProviderNotRoutableError):
        transport.complete(
            LlmRequest(provider="mistral", model_version="v", prompt="p")
        )


# --- Offline research fallback ------------------------------------------------------


def test_the_offline_research_transport_finds_nothing() -> None:
    """Finding nothing is what makes the pipeline abstain before any vote."""
    assert OfflineResearchTransport().search("any subquestion") == ()


def test_the_offline_research_transport_refuses_a_fetch() -> None:
    """Search finds nothing, so reaching fetch at all is a wiring bug."""
    with pytest.raises(RuntimeError, match="unexpectedly called"):
        OfflineResearchTransport().fetch("https://research.local/anything")


def test_offline_research_tools_are_capability_closed(tmp_path: Path) -> None:
    """The offline bundle builds without a network and searches to empty."""
    tools = offline_research_tools(tmp_path / "cache")

    assert tools.search("a subquestion") == ()


def test_live_research_tools_read_pages_and_never_search(tmp_path: Path) -> None:
    """The AI vendor does the searching, so the tools hold nothing to search with."""
    tools = build_live_research_tools(
        _config(mode=PROVIDER_TRANSPORT_LIVE), _StubHttpTransport(), tmp_path / "cache"
    )

    assert tools.search("a subquestion") == ()


class _AnsweringHttp:
    """An `HttpTransport` giving one answer and remembering what it was asked."""

    def __init__(self, reply: dict[str, object]) -> None:
        """Store the answer.

        Args:
            reply: The response body.
        """
        self._reply = json.dumps(reply)
        self.requests: list[HttpRequest] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        """Remember the request and answer it.

        Args:
            request: The request.

        Returns:
            The stored answer.
        """
        self.requests.append(request)
        return HttpResponse(200, self._reply)


def _config_researching_with(provider: str) -> WindbreakConfig:
    """Return a configuration whose research model is ``provider``'s model-x."""
    base = WindbreakConfig()
    research = ResearchSettings(
        model=ModelRef(provider, "model-x"), search_price_micros=7_000
    )
    transport = ProviderTransportConfig(
        token_prices=(ModelTokenPrice("model-x", 1_000_000, 5_000_000),)
    )
    return dataclasses.replace(
        base,
        forecast=dataclasses.replace(
            base.forecast, research=research, provider_transport=transport
        ),
    )


@pytest.mark.parametrize(
    ("provider", "url", "reply"),
    [
        ("anthropic", research_replies.ANTHROPIC_URL, research_replies.anthropic_reply),
        ("openai", research_replies.OPENAI_URL, research_replies.openai_reply),
    ],
)
def test_either_vendors_model_can_do_the_research(
    provider: str,
    url: str,
    reply: Callable[..., dict[str, object]],
    tmp_path: Path,
) -> None:
    """The configured model is asked at its own vendor, its search leaves the
    exchange out, and its bill is its tokens plus its searches.
    """
    http = _AnsweringHttp(reply([], searches=2))

    result = build_researcher(_config_researching_with(provider), http).research(
        _market(),
        tools=offline_research_tools(tmp_path),
        created_at=datetime(2024, 12, 10, 12, tzinfo=UTC),
    )

    [request] = http.requests
    assert request.url == url
    assert json.loads(request.body)["model"] == "model-x"
    assert '"blocked_domains":["kalshi.co","kalshi.com"]' in request.body
    assert (result.model_version, result.searches) == ("model-x", 2)
    # 20,000 tokens in at $1 a million, 1,000 out at $5, two searches.
    assert result.cost_micros == 20_000 + 5_000 + 2 * 7_000


class _SilentVendor:
    """A vendor that says nothing, and keeps how long each request had left."""

    def __init__(self) -> None:
        """Start with no request."""
        self.left_ms: list[int | None] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        """Note the time left and fail in a way that isn't tried again."""
        del request
        self.left_ms.append(time_left_ms())
        return HttpResponse(401, "")


def test_research_gets_its_own_longer_time_and_the_argument_a_votes(
    tmp_path: Path,
) -> None:
    """Five minutes against two, by default (issue #700)."""
    http = _SilentVendor()
    config = _config_researching_with("anthropic")
    asked_at = datetime(2024, 12, 10, 12, tzinfo=UTC)

    build_researcher(config, http).research(
        _market(), tools=offline_research_tools(tmp_path), created_at=asked_at
    )
    build_challenger(config, http).challenge(_market(), quotes=(), asked_at=asked_at)

    research, argument = http.left_ms
    assert research is not None
    assert argument is not None
    assert 290_000 < research <= 300_000
    assert 110_000 < argument <= 120_000


def test_the_research_model_also_argues_the_other_side() -> None:
    """One more request to the same model, with no key or setting of its own."""
    http = _AnsweringHttp(research_replies.anthropic_text(research_replies.CASE_REPLY))

    result = build_challenger(_config_researching_with("anthropic"), http).challenge(
        _market(), quotes=(), asked_at=datetime(2024, 12, 10, 12, tzinfo=UTC)
    )

    [request] = http.requests
    assert json.loads(request.body)["model"] == "model-x"
    assert result.case == research_replies.CASE
    # 500 tokens in at $1 a million and 200 out at $5.
    assert result.cost_micros == 500 + 1_000


@pytest.mark.parametrize("build", [build_researcher, build_challenger])
def test_a_research_model_nobody_can_reach_is_refused_by_name(
    build: Callable[..., object],
) -> None:
    """A typo stops the run at startup instead of leaving it without evidence."""

    with pytest.raises(ValueError, match=r"forecast\.research\.model.*'nobody'"):
        build(_config_researching_with("nobody"), _StubHttpTransport())


def _config_reading(*hosts: str) -> WindbreakConfig:
    """Return a configuration listing ``hosts`` as the only readable ones."""
    base = WindbreakConfig()
    research = ResearchSettings(allowed_research_hosts=hosts)
    return dataclasses.replace(
        base, forecast=dataclasses.replace(base.forecast, research=research)
    )


def test_live_research_reads_any_public_site_by_default() -> None:
    """Nobody has to list the web's sites in advance (issue #651)."""
    sites = readable_sites(_config_reading())

    assert sites.listed is None
    sites.require("https://a-site-nobody-listed.example/story")


def test_an_operator_can_still_name_the_only_sites_research_reads() -> None:
    """A non-empty list is a limit, matched without regard to case."""
    sites = readable_sites(_config_reading("News.example"))

    sites.require("https://news.example/story")
    with pytest.raises(EgressDeniedError):
        sites.require("https://a-site-nobody-listed.example/story")


@pytest.mark.parametrize("hosts", [(), ("kalshi.com", "news.example")])
def test_live_research_never_reads_the_exchange(
    hosts: tuple[str, ...], tmp_path: Path
) -> None:
    """The exchange's pages show the price the votes aren't told, so the rule
    and the tools built on it both refuse them.
    """
    config = _config_reading(*hosts)
    tools = build_live_research_tools(config, _StubHttpTransport(), tmp_path)

    with pytest.raises(EgressDeniedError):
        readable_sites(config).require("https://kalshi.com/markets/x")
    with pytest.raises(EgressDeniedError):
        tools.fetch("https://kalshi.com/markets/x")

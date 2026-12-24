"""Live provider transport selection at the PAPER composition root (#344, #269).

Before this, ``build_paper_deps`` hardwired ``transport=ReplayCassette
.from_path(cassette_path)``: epic #183 shipped real providers -- the
research-forecaster adapter, the live pinned-LLM transports, live search/fetch
-- and *none* of them was reachable from ``windbreak run``, because the
composition root had no seam to choose one. The running product replayed
recorded LLM responses forever, so it could not produce a novel forecast, so it
could not disagree with the market.

These tests pin the seam and the two guarantees that make it safe to add:

**The cassette stays the CI default.** ``WindbreakConfig()`` selects the
recorded replay transport and the offline no-network research tools. CI builds
exactly that config, so the default path acquires no network dependency by
omission. Going live is an explicit written act in configuration *and* an
explicitly supplied live HTTP seam -- and a half-configuration of either kind
refuses to start rather than degrading, exactly as the ``market_data`` /
``live_ticker`` pair already does for live books (issue #343).

**The retry/pricing hardening is active wherever it can matter.** Issue #269's
``RetryingProvider``, its config-sourced ``RetryPolicy``, and its fail-closed
``ProviderPriceTable`` wrap every live vote. The cassette path is deliberately
*not* wrapped: no money is spent replaying a recording, and charging a list
price for a replayed call would corrupt the very cost accounting the price
table exists to keep honest.

Everything here runs offline against stub HTTP transports; no test reaches a
network. (Byte-level cassette replay itself is covered by
``tests/forecast/providers/test_http_cassettes.py``.)
"""

from __future__ import annotations

import dataclasses
import hashlib
import inspect
import json
from typing import TYPE_CHECKING

import pytest

from tests import research_replies
from tests.integration.conftest import (
    FIXED_NOW_EPOCH_S,
    FIXTURE_SCREENER_CONFIG,
    ledger_path_for,
    read_event_type_payload_pairs,
)
from windbreak.config.schema import (
    DEFAULT_RESEARCH_CACHE_MAX_BYTES,
    PROVIDER_TRANSPORT_CASSETTE,
    PROVIDER_TRANSPORT_LIVE,
    CapitalConfig,
    ForecastConfig,
    ProviderRetryConfig,
    ProviderTransportConfig,
    RiskConfig,
    WindbreakConfig,
)
from windbreak.forecast.providers import (
    FixtureVoteProvider,
    HttpResponse,
    ProviderHTTPError,
    RetryingProvider,
)
from windbreak.forecast.sanitize import RESPONSE_FAILURE_HTTP_STATUS

if TYPE_CHECKING:
    from pathlib import Path

    from windbreak.forecast.providers import HttpRequest

#: The probability the canned live provider responses vote, in ppm. Chosen to
#: be nothing the offline path could produce by accident, so seeing it in the
#: record proves the probability came from a *provider response*.
_LIVE_VOTE_PPM = 723_456

#: The two providers the default vote ensemble draws from.
_ANTHROPIC = "anthropic"
_OPENAI = "openai"

#: The ledger event a recorded per-provider vote appends.
_VOTE_EVENT = "ProviderVoteRecorded"

#: The ledger event a cheap first look appends, and the model that takes it.
_FIRST_LOOK_EVENT = "FirstLookRecorded"
_FIRST_LOOK_MODEL = "gpt-6-luna"

#: The ledger event a produced forecast appends.
_FORECAST_EVENT = "ForecastCreated"

#: The sole market the shared `deep_walk` books fixture offers, and so the one
#: market a tick here screens in. Named locally because since issue #345 the
#: deps bundle screens a universe instead of carrying a ticker of its own.
_TICKER = "MKT-DEEP"


def _fixed_clock() -> int:
    """Return the suite's fixed epoch second, for determinism.

    Returns:
        `FIXED_NOW_EPOCH_S`.
    """
    return FIXED_NOW_EPOCH_S


def _vote_json(probability_ppm: int = _LIVE_VOTE_PPM) -> str:
    """Build a schema-valid #184 vote response body.

    Args:
        probability_ppm: The probability it votes.

    Returns:
        The vote JSON a provider would return.
    """
    return json.dumps(
        {
            "probability_ppm": probability_ppm,
            "rationale_summary": "canned live-path response for wiring proof",
            "abstain": False,
        }
    )


def _anthropic_envelope() -> str:
    """Wrap the vote JSON in an Anthropic Messages envelope.

    Returns:
        The raw response body text.
    """
    return json.dumps({"content": [{"type": "text", "text": _vote_json()}]})


def _openai_envelope() -> str:
    """Wrap the vote JSON in an OpenAI chat-completion envelope.

    Returns:
        The raw response body text.
    """
    return json.dumps({"choices": [{"message": {"content": _vote_json()}}]})


class _CannedHttpTransport:
    """An `HttpTransport` returning one fixed response to every request."""

    def __init__(
        self, body: str, *, status_code: int = 200, content_type: str = ""
    ) -> None:
        """Store the fixed response.

        Args:
            body: The raw response body text.
            status_code: The HTTP status code to report.
            content_type: The content type to report.
        """
        self._body = body
        self._status_code = status_code
        self._content_type = content_type
        self.calls = 0

    def send(self, request: HttpRequest) -> HttpResponse:
        """Count the call and return the fixed response.

        Args:
            request: The (unused) HTTP request.

        Returns:
            The fixed `HttpResponse`.
        """
        del request
        self.calls += 1
        return HttpResponse(self._status_code, self._body, self._content_type)


class _ResearchModelTransport:
    """The research model's `HttpTransport`: it searches, then argues."""

    def __init__(self, finding: dict[str, str]) -> None:
        """Store what the search finds.

        Args:
            finding: The one finding it reports.
        """
        self._finding = finding
        self.calls = 0

    def send(self, request: HttpRequest) -> HttpResponse:
        """Answer whichever of its two jobs was asked for.

        Args:
            request: The request.

        Returns:
            Its findings, or its case against the first answer.
        """
        self.calls += 1
        reply = (
            research_replies.anthropic_reply([self._finding])
            if "tools" in json.loads(request.body)
            else research_replies.anthropic_text(research_replies.CASE_REPLY)
        )
        return HttpResponse(200, json.dumps(reply))


class _FixtureSearchTransport:
    """Deterministic, network-free `SearchTransport` yielding one candidate URL.

    Mirrors `tests/integration/test_provider_vote_costing.py`'s local double:
    the shared `research_tools_factory` finds nothing, so a pipeline driven by
    it abstains on zero verified citations *before* the vote stage and never
    touches the transport at all (SPEC S8.8). Reaching the live vote stage
    therefore requires research that genuinely gathers and verifies.
    """

    def search(self, query: str) -> tuple[str, ...]:
        """Return one deterministic candidate URL derived from `query`.

        Args:
            query: The subquestion text being searched for.

        Returns:
            A one-element tuple holding a URL on `research.local`.
        """
        digest = hashlib.sha256(query.encode("utf-8")).hexdigest()[:12]
        return (f"https://research.local/{digest}",)


class _FixtureFetchTransport:
    """Deterministic `FetchTransport` whose content depends only on the URL.

    Byte-identical across the citation-building fetch and the verification
    refetch, so every gathered citation verifies cleanly.
    """

    def fetch(self, url: str) -> str:
        """Return deterministic canned content for `url`.

        Args:
            url: The URL being fetched.

        Returns:
            A deterministic content string derived from `url`.
        """
        return f"fixture content for {url}"


def _citation_producing_research_tools(tmp_path: Path) -> object:
    """Build research tools that gather and verify real citations.

    Args:
        tmp_path: The pytest scratch directory the research cache lives under.

    Returns:
        A `ResearchTools` bundle that never touches the network.
    """
    from windbreak.forecast.sandbox import build_research_tools

    return build_research_tools(
        allowed_hosts=frozenset({"research.local"}),
        cache_dir=tmp_path / "research-cache",
        search_transport=_FixtureSearchTransport(),
        fetch_transport=_FixtureFetchTransport(),
        max_bytes=DEFAULT_RESEARCH_CACHE_MAX_BYTES,
    )


class _NeverCalledHttpTransport:
    """An `HttpTransport` proving the offline path never dials it."""

    def send(self, request: HttpRequest) -> HttpResponse:
        """Fail loudly: reaching this is itself the bug under test.

        Args:
            request: The (rejected) HTTP request.

        Raises:
            AssertionError: Always.
        """
        msg = f"offline path unexpectedly dialed {request.url!r}"
        raise AssertionError(msg)


def _live_http(
    *,
    anthropic: object | None = None,
    openai: object | None = None,
    research: object | None = None,
    fetch: object | None = None,
) -> object:
    """Build the live HTTP seam bundle the composition root wires from.

    Args:
        anthropic: The Anthropic HTTP transport, or `None` for a canned one.
        openai: The OpenAI HTTP transport, or `None` for a canned one.
        research: The transport the research model is asked over, or `None` for
            one that must not be dialed.
        fetch: The transport pages are read over, or `None` likewise.

    Returns:
        A `LiveProviderHttp` bundle.
    """
    from windbreak.scheduler.provider_wiring import LiveProviderHttp

    return LiveProviderHttp(
        llm={
            _ANTHROPIC: anthropic or _CannedHttpTransport(_anthropic_envelope()),
            _OPENAI: openai or _CannedHttpTransport(_openai_envelope()),
        },
        research=research or _NeverCalledHttpTransport(),
        fetch=fetch or _NeverCalledHttpTransport(),
    )


def _config(
    *, mode: str = PROVIDER_TRANSPORT_CASSETTE, **retry: int
) -> WindbreakConfig:
    """Build a PAPER-ceilinged config selecting a provider transport mode.

    Carries `FIXTURE_SCREENER_CONFIG` for the reason set out in
    `tests/integration/conftest.py`: since issue #345 a tick forecasts only
    markets that pass the screen, and `deep_walk` fails the production depth and
    horizon defaults -- so without it the end-to-end scenarios below would
    forecast nothing and prove nothing about the provider transport.

    Args:
        mode: The provider transport mode to select.
        **retry: `ProviderRetryConfig` field overrides.

    Returns:
        The configuration under test.
    """
    return WindbreakConfig(
        mode_ceiling="paper",
        capital=CapitalConfig(floor_micros=0),
        risk=RiskConfig(),
        screener=FIXTURE_SCREENER_CONFIG,
        forecast=ForecastConfig(
            # No shrink-to-market, so an aggregated probability that equals the
            # canned vote proves it came off the provider response rather than
            # being pulled back toward the book.
            shrink_to_market_lambda_ppm=0,
            provider_transport=ProviderTransportConfig(
                mode=mode, retry=ProviderRetryConfig(**retry)
            ),
        ),
    )


def _build_deps(
    *,
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    config: WindbreakConfig,
    research_tools: object = None,
    provider_http: object = None,
) -> object:
    """Build one `PaperTickDeps` over the shared offline fixtures.

    Args:
        books_dir: The books-fixture directory.
        cassette_path: The recorded-cassette path.
        report_dir: Where weekly-report stubs would be written.
        tmp_path: The pytest scratch directory.
        config: The configuration under test.
        research_tools: Explicit research tools, or `None` for the resolved
            default.
        provider_http: The live HTTP seam bundle, or `None`.

    Returns:
        A fully wired `PaperTickDeps`.
    """
    from windbreak.scheduler.loop import build_paper_deps

    return build_paper_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        ledger_path=ledger_path_for(tmp_path),
        report_dir=report_dir,
        config=config,
        research_tools=research_tools,
        clock=_fixed_clock,
        provider_http=provider_http,
    )


# --- The cassette is the CI default ----------------------------------------------


def test_the_default_config_wires_the_replay_cassette(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """An omitted transport section leaves the offline replay path in place."""
    from windbreak.forecast.cassettes import ReplayCassette

    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=_config(),
        research_tools=research_tools_factory(),
    )

    assert isinstance(deps.transport, ReplayCassette)


def test_the_default_config_needs_no_live_http_seam(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """CI builds the default config and supplies nothing; that must just work."""
    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=_config(),
        research_tools=research_tools_factory(),
    )

    assert deps.config.forecast.provider_transport.mode == PROVIDER_TRANSPORT_CASSETTE


def test_the_cassette_path_builds_an_unwrapped_fixture_provider(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """Replaying a recording spends no money, so it is not priced or retried.

    Wrapping it would charge a list price for a call that never happened,
    corrupting the very cost accounting the price table exists to keep honest.
    """
    from windbreak.forecast.providers import DEFAULT_VOTE_ENSEMBLE

    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=_config(),
        research_tools=research_tools_factory(),
    )

    provider = deps.provider_factory(deps.transport, DEFAULT_VOTE_ENSEMBLE[0])

    assert isinstance(provider, FixtureVoteProvider)
    assert not isinstance(provider, RetryingProvider)


# --- Fail closed on a half-configuration -----------------------------------------


def test_live_mode_without_a_live_http_seam_refuses_to_start(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """Configured live but wired offline must refuse, never quietly replay.

    An operator who configured live providers and silently got a recording
    would be reading a paper tape while believing it was a novel forecast.
    """
    with pytest.raises(ValueError, match="provider_http"):
        _build_deps(
            books_dir=books_dir,
            cassette_path=cassette_path,
            report_dir=report_dir,
            tmp_path=tmp_path,
            config=_config(mode=PROVIDER_TRANSPORT_LIVE),
            research_tools=research_tools_factory(),
        )


def test_a_live_http_seam_without_live_mode_refuses_to_start(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """The other half-configuration refuses too: supplied but unselected."""
    with pytest.raises(ValueError, match="cassette"):
        _build_deps(
            books_dir=books_dir,
            cassette_path=cassette_path,
            report_dir=report_dir,
            tmp_path=tmp_path,
            config=_config(),
            research_tools=research_tools_factory(),
            provider_http=_live_http(),
        )


def test_an_unrecognized_transport_mode_refuses_to_start(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """An unknown mode is an operator error, not a reason to pick a default."""
    with pytest.raises(ValueError, match="unknown"):
        _build_deps(
            books_dir=books_dir,
            cassette_path=cassette_path,
            report_dir=report_dir,
            tmp_path=tmp_path,
            config=_config(mode="semi-live"),
            research_tools=research_tools_factory(),
        )


# --- The live path ----------------------------------------------------------------


def test_live_mode_wires_a_transport_that_reaches_the_live_adapters(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """The bundle's transport routes a completion to the live provider adapter."""
    from windbreak.forecast.cassettes import LlmRequest

    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=_config(mode=PROVIDER_TRANSPORT_LIVE),
        research_tools=research_tools_factory(),
        provider_http=_live_http(),
    )

    completion = deps.transport.complete(
        LlmRequest(provider=_ANTHROPIC, model_version="pinned", prompt="p")
    )

    assert json.loads(completion.text)["probability_ppm"] == _LIVE_VOTE_PPM


def test_each_provider_routes_to_its_own_live_transport(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """One vendor's prompt -- and key -- must never reach another's endpoint."""
    from windbreak.forecast.cassettes import LlmRequest

    anthropic = _CannedHttpTransport(_anthropic_envelope())
    openai = _CannedHttpTransport(_openai_envelope())
    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=_config(mode=PROVIDER_TRANSPORT_LIVE),
        research_tools=research_tools_factory(),
        provider_http=_live_http(anthropic=anthropic, openai=openai),
    )

    deps.transport.complete(
        LlmRequest(provider=_OPENAI, model_version="pinned", prompt="p")
    )

    assert openai.calls == 1
    assert anthropic.calls == 0


def test_live_mode_wraps_every_vote_in_the_retrying_provider(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """Issue #269's hardening is active on the path where money is actually spent."""
    from windbreak.forecast.providers import DEFAULT_VOTE_ENSEMBLE

    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=_config(mode=PROVIDER_TRANSPORT_LIVE),
        research_tools=research_tools_factory(),
        provider_http=_live_http(),
    )

    provider = deps.provider_factory(deps.transport, DEFAULT_VOTE_ENSEMBLE[0])

    assert isinstance(provider, RetryingProvider)


def test_the_configured_retry_policy_reaches_the_wrapped_provider(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """An operator-raised attempt count is the count that is actually attempted.

    `max_attempts=1` means no retry at all, so a canned 503 is dialed exactly
    once -- proving the *config* value drove the policy rather than the
    engine's own default of three.
    """
    from windbreak.forecast.providers import DEFAULT_VOTE_ENSEMBLE

    failing = _CannedHttpTransport("upstream unavailable", status_code=503)
    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=_config(mode=PROVIDER_TRANSPORT_LIVE, max_attempts=1),
        research_tools=research_tools_factory(),
        provider_http=_live_http(anthropic=failing),
    )
    member = next(m for m in DEFAULT_VOTE_ENSEMBLE if m.provider == _ANTHROPIC)

    with pytest.raises(ProviderHTTPError):
        deps.provider_factory(deps.transport, member).forecast(
            deps.exchange.get_market(_TICKER),
            _baseline(deps),
            0,
            (),
        )

    assert failing.calls == 1


def _baseline(deps: object) -> object:
    """Build a baseline quote snapshot for a direct provider call.

    Args:
        deps: The dependency bundle whose exchange the `_TICKER` book is read
            from.

    Returns:
        A `BaselineQuoteSnapshot`.
    """
    from windbreak.forecast.records import BaselineQuoteSnapshot

    book = deps.exchange.get_order_book(_TICKER)
    return BaselineQuoteSnapshot(
        snapshot_id=f"{_TICKER}-baseline",
        price_pips=50_000,
        fetched_at=book.fetched_at,
    )


def test_a_retryable_fault_is_retried_up_to_the_configured_attempts(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """A transient 503 really is retried -- the #269 hardening is not inert."""
    from windbreak.forecast.providers import DEFAULT_VOTE_ENSEMBLE

    failing = _CannedHttpTransport("upstream unavailable", status_code=503)
    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=_config(
            mode=PROVIDER_TRANSPORT_LIVE,
            max_attempts=3,
            backoff_base_ms=1,
            total_deadline_ms=60_000,
            max_cost_micros=10_000_000,
        ),
        research_tools=research_tools_factory(),
        provider_http=_live_http(anthropic=failing),
    )
    member = next(m for m in DEFAULT_VOTE_ENSEMBLE if m.provider == _ANTHROPIC)

    with pytest.raises(ProviderHTTPError):
        deps.provider_factory(deps.transport, member).forecast(
            deps.exchange.get_market(_TICKER), _baseline(deps), 0, ()
        )

    assert failing.calls == 3


# --- Structural guarantees --------------------------------------------------------


def test_there_is_no_provider_factory_injection_door() -> None:
    """Config plus the live seam are the only sources, as with budget/gate.

    With no `provider_factory` parameter there is no door through which an
    unpriced, unretried live provider could arrive.
    """
    from windbreak.scheduler.loop import build_paper_deps

    assert "provider_factory" not in inspect.signature(build_paper_deps).parameters


def test_the_bundle_always_carries_a_provider_factory(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """The field is non-optional, so an unwired vote stage is unrepresentable."""
    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=_config(),
        research_tools=research_tools_factory(),
    )

    assert deps.provider_factory is not None


# --- End to end: a live tick's probability comes from provider responses ----------


def test_a_live_tick_ledgers_a_forecast_built_from_provider_responses(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """The whole point of #344: a tick whose probability came off the wire."""
    from windbreak.scheduler.loop import run_single_tick

    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=_config(mode=PROVIDER_TRANSPORT_LIVE),
        research_tools=_citation_producing_research_tools(tmp_path),
        provider_http=_live_http(),
    )

    run_single_tick(deps, beat=1)

    pairs = read_event_type_payload_pairs(deps.store.read_all())
    votes = [payload for event_type, payload in pairs if event_type == _VOTE_EVENT]
    forecasts = [
        payload for event_type, payload in pairs if event_type == _FORECAST_EVENT
    ]

    assert votes != []
    assert all(vote["outcome"] == "voted" for vote in votes)
    assert [f["probability_ppm"] for f in forecasts] == [_LIVE_VOTE_PPM]


# --- The cheap first look (issue #655) -------------------------------------------


class _FirstLookHttpTransport:
    """An OpenAI endpoint whose small model answers unlike its large ones."""

    def __init__(self, first_look: HttpResponse) -> None:
        """Store what the small model answers.

        Args:
            first_look: The small model's response.
        """
        self._first_look = first_look
        self.models: list[str] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        """Answer by the model the request names.

        Args:
            request: The HTTP request.

        Returns:
            The small model's response, or a full vote for any other model.
        """
        model = json.loads(request.body)["model"]
        self.models.append(model)
        if model == _FIRST_LOOK_MODEL:
            return self._first_look
        return HttpResponse(200, _openai_envelope())


def _tick_with_first_look(
    first_look: HttpResponse,
    *,
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
) -> tuple[_FirstLookHttpTransport, list[tuple[str, dict[str, object]]]]:
    """Run one live tick whose first look answers ``first_look``.

    Args:
        first_look: The small model's response.
        books_dir: The books-fixture directory (keyword-only).
        cassette_path: The recorded-cassette path (keyword-only).
        report_dir: Where weekly reports are written (keyword-only).
        tmp_path: The pytest scratch directory (keyword-only).

    Returns:
        The OpenAI endpoint, and every ledgered (event type, payload) pair.
    """
    from windbreak.scheduler.loop import run_single_tick

    openai = _FirstLookHttpTransport(first_look)
    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=_config(mode=PROVIDER_TRANSPORT_LIVE, backoff_base_ms=1),
        research_tools=_citation_producing_research_tools(tmp_path),
        provider_http=_live_http(openai=openai),
    )
    outcome = run_single_tick(deps, beat=1)
    assert outcome.research_halted is False
    return openai, read_event_type_payload_pairs(deps.store.read_all())


def _payloads(
    pairs: list[tuple[str, dict[str, object]]], event_type: str
) -> list[dict[str, object]]:
    """Return one event type's payloads, in ledger order.

    Args:
        pairs: Every ledgered (event type, payload) pair.
        event_type: The type to keep.

    Returns:
        The matching payloads.
    """
    return [payload for kind, payload in pairs if kind == event_type]


def test_a_market_the_first_look_agrees_with_is_skipped_on_the_record(
    books_dir: Path, cassette_path: Path, report_dir: Path, tmp_path: Path
) -> None:
    """One cheap call, no votes, no forecast, and the number kept for later."""
    (tmp_path / "probe").mkdir()
    probe = _tick_with_first_look(
        HttpResponse(200, _openai_envelope()),
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path / "probe",
    )
    [seen] = _payloads(probe[1], _FIRST_LOOK_EVENT)
    price_ppm = seen["price_ppm"]
    assert isinstance(price_ppm, int)
    near = json.dumps(
        {
            "choices": [{"message": {"content": _vote_json(price_ppm + 49_999)}}],
            "usage": {"prompt_tokens": 3_000, "completion_tokens": 1_000},
        }
    )

    openai, pairs = _tick_with_first_look(
        HttpResponse(200, near),
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
    )

    assert openai.models == [_FIRST_LOOK_MODEL]
    assert _payloads(pairs, _FIRST_LOOK_EVENT) == [
        {
            "market_ticker": _TICKER,
            "outcome": "skipped",
            "first_look_ppm": price_ppm + 49_999,
            "price_ppm": price_ppm,
            "threshold_ppm": 50_000,
            "forced": False,
            "provider": _OPENAI,
            "model_version": _FIRST_LOOK_MODEL,
            "cost_micros": 800,
            "failure_code": "",
        }
    ]
    assert _payloads(pairs, _FORECAST_EVENT) == []
    assert _payloads(pairs, _VOTE_EVENT) == []
    assert _payloads(pairs, "SelectorDecisionRecorded") == []


def test_a_market_the_first_look_disputes_gets_the_full_forecast(
    books_dir: Path, cassette_path: Path, report_dir: Path, tmp_path: Path
) -> None:
    """The first look comes first, and the votes that follow make the forecast."""
    openai, pairs = _tick_with_first_look(
        HttpResponse(200, _openai_envelope()),
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
    )

    votes = ["gpt-6.2-sol", "gpt-6.1-terra"]
    label_question = "gpt-6.2-sol"  # What the market depends on (issue #669).
    assert openai.models == [_FIRST_LOOK_MODEL, *votes, label_question]
    [look] = _payloads(pairs, _FIRST_LOOK_EVENT)
    assert (look["outcome"], look["first_look_ppm"]) == ("researched", _LIVE_VOTE_PPM)
    assert len(_payloads(pairs, _VOTE_EVENT)) == 3
    [forecast] = _payloads(pairs, _FORECAST_EVENT)
    assert forecast["probability_ppm"] == _LIVE_VOTE_PPM


@pytest.mark.parametrize(
    ("quote", "outcome", "abstained", "votes"),
    [
        (research_replies.NEWS_QUOTE, "checked", None, 3),
        ("nobody on this page said that", "quote_not_found", "no_quote_checked", 0),
    ],
)
def test_a_live_forecast_rests_on_what_the_research_model_can_show(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    quote: str,
    outcome: str,
    abstained: str | None,
    votes: int,
) -> None:
    """The issue's criteria through a whole tick: a checked quote with its link
    feeds the votes, and without one the forecast abstains, says why, and buys
    no vote. Either way the research is on the ledger at its real cost.
    """
    from windbreak.scheduler.loop import run_single_tick

    research = _ResearchModelTransport(research_replies.finding(quote=quote))
    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=_config(mode=PROVIDER_TRANSPORT_LIVE),
        provider_http=_live_http(
            research=research,
            fetch=_CannedHttpTransport(
                research_replies.NEWS_PAGE, content_type="text/html"
            ),
        ),
    )

    run_single_tick(deps, beat=1)

    pairs = read_event_type_payload_pairs(deps.store.read_all())
    # The case against the first answer is asked for only when there is evidence.
    assert research.calls == (1 if abstained else 2)
    argued = [row["case"] for row in _payloads(pairs, "CounterargumentRecorded")]
    assert argued == ([] if abstained else [research_replies.CASE])
    [forecast] = _payloads(pairs, _FORECAST_EVENT)
    assert forecast["abstention_reason"] == abstained
    assert len(_payloads(pairs, _VOTE_EVENT)) == votes
    [found] = _payloads(pairs, "ResearchRecorded")
    assert found["forecast_id"] == forecast["forecast_id"]
    # 20,000 tokens in at $2 a million, 1,000 out at $10, two searches.
    assert (found["searches"], found["cost_micros"]) == (2, 70_000)
    assert outcome in str(found["findings"])
    assert research_replies.NEWS_URL in str(found["findings"])


def test_a_first_look_that_fails_makes_no_forecast_and_says_so(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Nothing stands in for the missing answer, and the operator can see it."""
    openai, pairs = _tick_with_first_look(
        HttpResponse(401, "bad key"),
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
    )

    assert openai.models == [_FIRST_LOOK_MODEL]
    [look] = _payloads(pairs, _FIRST_LOOK_EVENT)
    assert (look["outcome"], look["first_look_ppm"]) == ("failed", None)
    assert look["failure_code"] == RESPONSE_FAILURE_HTTP_STATUS
    assert look["cost_micros"] == 0, "the key was refused"
    assert _payloads(pairs, _FORECAST_EVENT) == []
    assert f"no first look at {_TICKER}, so no forecast" in caplog.text


def test_a_replayed_run_takes_no_first_look(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """A replay costs nothing, so there is nothing for a first look to save."""
    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=_config(),
        research_tools=research_tools_factory(),
    )

    assert deps.first_look is None


@pytest.mark.parametrize(
    ("mode", "live_http", "booked"),
    [(PROVIDER_TRANSPORT_LIVE, True, 7_000), (PROVIDER_TRANSPORT_CASSETTE, False, 0)],
)
def test_only_a_search_that_reaches_a_paid_service_is_booked(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    mode: str,
    live_http: bool,
    booked: int,
) -> None:
    """The operator's own search price is booked live, and nothing offline."""
    config = _config(mode=mode)
    research = dataclasses.replace(config.forecast.research, search_price_micros=7_000)
    config = dataclasses.replace(
        config, forecast=dataclasses.replace(config.forecast, research=research)
    )

    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=config,
        research_tools=None,
        provider_http=_live_http() if live_http else None,
    )

    assert deps.search_price_micros == booked


def test_an_unroutable_provider_abstains_rather_than_crashing_the_tick(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
) -> None:
    """A vote with no live route must not take the whole tick down.

    The regression this exists for: ``RoutingLlmTransport.complete`` raised a
    bare ``KeyError``, which neither ``RetryingProvider.forecast`` nor
    ``pipeline._collect_provider_forecasts`` catches -- both catch
    ``ProviderVoteError`` -- so it escaped ``run_pipeline`` and crashed the
    tick. Transport-level tests pinned that the ``KeyError`` was *raised*; only
    driving a whole tick shows that nothing *handles* it.

    Startup validation now refuses this configuration outright, so the bundle is
    built routable and its transport swapped for an empty router afterwards --
    exercising the defence-in-depth layer on a path that should be unreachable.
    """
    from windbreak.net.live_http import RoutingLlmTransport
    from windbreak.scheduler.loop import run_single_tick

    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=_config(mode=PROVIDER_TRANSPORT_LIVE),
        research_tools=_citation_producing_research_tools(tmp_path),
        provider_http=_live_http(),
    )
    # No first look, or it would fail first and the votes would never be tried.
    unrouted = dataclasses.replace(
        deps, transport=RoutingLlmTransport({}), first_look=None
    )

    run_single_tick(unrouted, beat=1)

    forecasts = [
        payload
        for event_type, payload in read_event_type_payload_pairs(
            unrouted.store.read_all()
        )
        if event_type == _FORECAST_EVENT
    ]
    assert forecasts != []
    assert all(not forecast["eligible_for_live"] for forecast in forecasts)
    assert all(forecast["abstention_reason"] for forecast in forecasts)


def test_a_live_ensemble_naming_an_unroutable_provider_refuses_to_start(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """The misconfiguration is refused at composition, not discovered mid-tick.

    Reachable by an operator adding a vendor windbreak has no adapter for, or
    simply typo'ing a provider name.
    """
    from windbreak.config.schema import EnsembleMemberConfig

    base = _config(mode=PROVIDER_TRANSPORT_LIVE)
    forecast = dataclasses.replace(
        base.forecast,
        vote_ensemble=(
            EnsembleMemberConfig("anthropic", "claude-pinned", "2025-07-31"),
            EnsembleMemberConfig("mistral", "m-pinned", "2025-07-31"),
        ),
    )

    with pytest.raises(ValueError, match="mistral"):
        _build_deps(
            books_dir=books_dir,
            cassette_path=cassette_path,
            report_dir=report_dir,
            tmp_path=tmp_path,
            config=dataclasses.replace(base, forecast=forecast),
            research_tools=research_tools_factory(),
            provider_http=_live_http(),
        )


def test_a_total_provider_outage_abstains_rather_than_inventing_a_value(
    books_dir: Path,
    cassette_path: Path,
    report_dir: Path,
    tmp_path: Path,
    research_tools_factory,
) -> None:
    """A transport fault degrades to quorum abstention, never a silent number."""
    from windbreak.scheduler.loop import run_single_tick

    down = _CannedHttpTransport("upstream unavailable", status_code=503)
    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=_config(mode=PROVIDER_TRANSPORT_LIVE, backoff_base_ms=1),
        research_tools=_citation_producing_research_tools(tmp_path),
        provider_http=_live_http(anthropic=down, openai=down),
    )
    # No first look, or it would fail first and the votes would never be tried.
    deps = dataclasses.replace(deps, first_look=None)

    run_single_tick(deps, beat=1)

    forecasts = [
        payload
        for event_type, payload in read_event_type_payload_pairs(deps.store.read_all())
        if event_type == _FORECAST_EVENT
    ]
    assert forecasts != []
    assert all(not forecast["eligible_for_live"] for forecast in forecasts)
    assert all(forecast["abstention_reason"] for forecast in forecasts)


class _FutureSearchHttp:
    """A made-up FutureSearch whose forecast is ready at once."""

    def __init__(self) -> None:
        """Start with nothing asked."""
        self.started = 0

    def send(self, request: HttpRequest) -> HttpResponse:
        """Answer a start, a look, or a question about the bill.

        Args:
            request: The request.

        Returns:
            The service's reply.
        """
        self.started += request.method == "POST"
        if request.url.endswith("/cost"):
            return HttpResponse(200, '{"status": "settled", "cost_dollars": 0.42}')
        reply = {
            "task_id": "0b7f6a34-6a0e-4c0e-9a55-0f6b8a4f2f11",
            "status": "completed",
            "data": [{"probability": 71, "rationale": "Two sources agree."}],
        }
        return HttpResponse(200, json.dumps(reply))


def test_a_tick_can_rest_on_a_forecaster_that_does_its_own_research(
    books_dir: Path, cassette_path: Path, report_dir: Path, tmp_path: Path
) -> None:
    """Issues #555 and #556, through the shipped wiring.

    The first look disputes the price, FutureSearch is asked, and its answer is
    the forecast at the price it billed. No vote is asked of another vendor, and
    nothing is searched or read here.
    """
    from windbreak.config.schema import EnsembleMemberConfig
    from windbreak.scheduler.loop import run_single_tick

    futuresearch = _FutureSearchHttp()
    openai = _FirstLookHttpTransport(HttpResponse(200, _openai_envelope()))
    config = _config(mode=PROVIDER_TRANSPORT_LIVE)
    member = EnsembleMemberConfig("futuresearch", "low", "server-managed")
    deps = _build_deps(
        books_dir=books_dir,
        cassette_path=cassette_path,
        report_dir=report_dir,
        tmp_path=tmp_path,
        config=dataclasses.replace(
            config,
            forecast=dataclasses.replace(config.forecast, vote_ensemble=(member,)),
        ),
        provider_http=dataclasses.replace(
            _live_http(anthropic=_NeverCalledHttpTransport(), openai=openai),
            research=None,
            fetch=None,
            futuresearch=futuresearch,
        ),
    )

    run_single_tick(deps, beat=1)

    pairs = read_event_type_payload_pairs(deps.store.read_all())
    [forecast] = _payloads(pairs, _FORECAST_EVENT)
    assert forecast["ai_probability_ppm"] == 710_000
    assert forecast["abstention_reason"] is None
    assert forecast["eligible_for_live"] is False
    [vote] = _payloads(pairs, _VOTE_EVENT)
    assert (vote["provider"], vote["model_version"]) == ("futuresearch", "low")
    assert vote["cost_micros"] == 420_000
    assert futuresearch.started == 1
    assert _payloads(pairs, "ResearchRecorded") == []

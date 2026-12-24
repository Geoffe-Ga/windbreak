"""Live-vs-cassette forecast provider composition (issues #344, #269).

:func:`windbreak.scheduler.loop.build_paper_deps` chooses, once per process,
between the recorded offline replay cassette and the live pinned-LLM / research
transports epic #183 shipped. This module holds that choice's *construction*
so the composition root keeps stating policy rather than plumbing.

Three things live here:

* :class:`LiveProviderHttp` -- the per-seam bundle of live HTTP transports. It
  is a bundle rather than a single transport on purpose: each provider's
  credential is held inside its *own*
  :class:`~windbreak.net.live_http.LiveHttpTransport`, alongside its own
  single-host allowlist, so one vendor's key structurally cannot travel to
  another vendor's endpoint. Sharing one transport across providers would send
  the Anthropic key to OpenAI on the very first vote.
* :func:`retry_policy_from_config` / :func:`price_table_from_config` -- the
  config-to-engine adapters issue #269 needs. The forecast engine may not
  import ``windbreak.config`` (SPEC S8.3), so the translation happens out here,
  on the scheduler side of that boundary.
* :func:`build_provider_factory` -- the per-ensemble-member provider builder
  the pipeline drives votes through.
* :func:`build_first_look` -- the cheap model asked before any full forecast.

**Why only the live path is wrapped in a retrying, priced provider.** Replaying
a recorded cassette spends no money and suffers no transient transport faults.
Wrapping it would charge each vote a *list price* for a call that never
happened -- and since issue #399
:class:`~windbreak.forecast.providers.retry.RetryingProvider` prices *every*
attempt it makes, the successful one included -- so an offline tick would bill
a full ensemble's worth of fabricated spend into the research budget and the
cost ledger on every replayed run. The price table exists to keep cost
accounting honest; billing a replay would be the first thing to make it
dishonest.

The invariant that matters is the other direction, and it holds structurally:
the live branch is the only place a live transport is ever constructed, and it
always wraps. That is load-bearing for cost correctness, not just for retries.
The wrapped :class:`~windbreak.forecast.providers.fixture.FixtureVoteProvider`
reports ``cost_micros == 0`` -- truthfully for a replay, which spends nothing,
and by design for a live call, since that provider *measures* (it threads the
transport's reported token usage onto the forecast) but never prices. The retry
wrapper is therefore the only layer that turns a live vote into money, and a
live provider built without it would book every successful vote at zero.

Since issue #451 that wrapper needs two tables, not one, and
:func:`build_provider_factory` supplies both:
:func:`price_table_from_config` for the per-attempt affordability estimate the
pre-gate runs on, and :func:`rate_table_from_config` for the per-model token
rates a completed vote's reported usage is actually charged at. Wiring only the
first would restore the flat per-attempt charge issue #451 removed.

This module is on the money path (``scripts/lint_no_floats.py`` guards
``windbreak/scheduler``), so it is float-free: the retry schedule is whole
milliseconds and prices are whole micros throughout. The real wall-clock seam
it hands to the retry layer lives in :mod:`windbreak.net.live_http`, outside
the ban, because the final hop into ``time.sleep`` is necessarily fractional.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Final

from windbreak.config.schema import (
    DEFAULT_RESEARCH_CACHE_MAX_BYTES,
    PROVIDER_TRANSPORT_CASSETTE,
    PROVIDER_TRANSPORT_LIVE,
    REPLAY_CORPUS_DISABLED,
    REPLAY_CORPUS_REPLAY,
    UNCONFIGURED_PLACEHOLDER,
    ModelRef,
    ReplayCorpusConfig,
)
from windbreak.forecast.budget import (
    CHALLENGE_ATTEMPT_COST_MICROS,
    CHALLENGE_COST_MICROS,
    FIRST_LOOK_ATTEMPT_COST_MICROS,
    FULL_PIPELINE_RESEARCH_COST_MICROS,
    RESEARCH_ATTEMPT_COST_MICROS,
    STAGE0_PRIOR_COST_MICROS,
    ModelRateTable,
    ModelTokenRate,
    ProviderPriceTable,
)
from windbreak.forecast.challenge import AiChallenger
from windbreak.forecast.corpus import (
    CorpusResearchTransport,
    CorpusVoteTransport,
    ReplayCorpus,
    load_replay_corpus,
)
from windbreak.forecast.providers import (
    ANTHROPIC_MESSAGES_ENDPOINT,
    FUTURESEARCH_PROVIDER,
    MOST_ONE_FORECAST_COSTS_MICROS,
    OPENAI_CHAT_ENDPOINT,
    AnthropicMessagesTransport,
    FixtureVoteProvider,
    FutureSearchProvider,
    LiveFetchConfig,
    LiveFetchTransport,
    OpenAiChatTransport,
    RetryingProvider,
    RetryPolicy,
)
from windbreak.forecast.providers.research import (
    AnthropicResearchModel,
    OpenAiResearchModel,
)
from windbreak.forecast.providers.retry import RetrySchedule
from windbreak.forecast.research import AiResearcher
from windbreak.forecast.sandbox import ReadableSites, build_research_tools
from windbreak.forecast.triage import FirstLook, TriageModel
from windbreak.net.live_http import RoutingLlmTransport, monotonic_ms, sleep_ms

if TYPE_CHECKING:
    from collections.abc import Mapping

    from windbreak.config.schema import WindbreakConfig
    from windbreak.forecast.cassettes import LlmTransport
    from windbreak.forecast.providers import (
        EnsembleMemberLike,
        ForecastProvider,
        HttpTransport,
    )
    from windbreak.forecast.sandbox import ResearchTools

#: Builds one vote provider for a (completion transport, ensemble member) pair.
#: The transport is a parameter rather than a captured value so the bundle's
#: swap seam keeps working; see :func:`build_provider_factory`.
ProviderFactory = Callable[["LlmTransport", "EnsembleMemberLike"], "ForecastProvider"]

#: Builds the cheap first look over a completion transport, which is a parameter
#: for the same reason as :data:`ProviderFactory`'s.
FirstLookFactory = Callable[["LlmTransport"], FirstLook]

#: The provider identifier each live LLM adapter is registered under. These
#: match the ``provider`` field of a configured vote-ensemble member and the
#: keys of ``windbreak.net.allowlist._FORECAST_PROVIDER_HOSTS``.
ANTHROPIC_PROVIDER = "anthropic"
OPENAI_PROVIDER = "openai"

#: Sites research never reads: the exchange itself, whose pages show the price.
#: The votes aren't told the price (SPEC S8.2), so research mustn't find it out.
_REFUSED_RESEARCH_DOMAINS: Final = frozenset({"kalshi.com", "kalshi.co"})

#: Milliseconds per second.
_MS_PER_SECOND: Final = 1_000

#: ``source=`` token logged when a configuration file selected this run's
#: replay-corpus section.
REPLAY_CORPUS_SOURCE_CONFIGURED = "configuration"

#: ``source=`` token logged when nothing selected it and the shipped default --
#: no corpus, an offline loop that cannot trade -- stands.
REPLAY_CORPUS_SOURCE_DEFAULT = "default"

#: The research egress host allowlisted for the offline default research tools.
#: The offline default never actually searches, so nothing is ever fetched
#: against it.
_DEFAULT_RESEARCH_HOST = "research.local"

#: Builds the live LLM adapter for each supported provider over its own HTTP
#: transport. A provider absent from this table has no live adapter and is
#: therefore unroutable, which fails closed at
#: :meth:`~windbreak.net.live_http.RoutingLlmTransport.complete`.
_LLM_ADAPTER_BUILDERS: Mapping[str, Callable[[HttpTransport], LlmTransport]] = {
    ANTHROPIC_PROVIDER: lambda http: AnthropicMessagesTransport(
        http, endpoint_url=ANTHROPIC_MESSAGES_ENDPOINT
    ),
    OPENAI_PROVIDER: lambda http: OpenAiChatTransport(
        http, endpoint_url=OPENAI_CHAT_ENDPOINT
    ),
}


#: Builds the web-searching model for each supported provider.
_RESEARCH_MODEL_BUILDERS: Mapping[
    str, type[AnthropicResearchModel | OpenAiResearchModel]
] = {
    ANTHROPIC_PROVIDER: AnthropicResearchModel,
    OPENAI_PROVIDER: OpenAiResearchModel,
}


@dataclass(frozen=True, slots=True)
class LiveProviderHttp:
    """The live HTTP seams a live forecast stage dials through.

    Each entry is a fully-formed transport carrying its own credential headers
    and its own single-host egress allowlist, built by the CLI composition root
    (which owns the process environment). Nothing here reads a secret: this
    module receives transports, never keys.

    Attributes:
        llm: The per-provider HTTP transport each pinned-LLM adapter dials
            through, keyed by provider identifier. A provider missing from this
            mapping has no live route and fails closed at vote time rather than
            borrowing another provider's transport -- and therefore another
            provider's credential.
        research: The HTTP transport the research model is asked over (issue
            #651), holding its provider's key like the ones in ``llm`` but
            waiting longer for an answer. ``None`` for a bundle that does no
            research, whose forecasts then abstain before any vote (SPEC S8.8).
        fetch: The HTTP transport pages are read over, holding no key, or
            ``None`` alongside ``research``.
        futuresearch: The HTTP transport the hosted forecaster is asked over,
            holding its key, or ``None`` when no ensemble member is it (issue
            #555). Kept out of ``llm``, whose transports take a prompt and send
            back text.
    """

    llm: Mapping[str, HttpTransport]
    research: HttpTransport | None
    fetch: HttpTransport | None
    futuresearch: HttpTransport | None = None


class OfflineResearchTransport:
    """A search/fetch transport that finds nothing (the offline default)."""

    def search(self, query: str) -> tuple[str, ...]:
        """Return no candidate URLs, unconditionally.

        Args:
            query: The (unused) subquestion text.

        Returns:
            An empty tuple, always.
        """
        del query
        return ()

    def fetch(self, url: str) -> str:
        """Never reached (search finds nothing); raises defensively.

        Args:
            url: The (unused) URL that would have been fetched.

        Raises:
            RuntimeError: Always -- reaching this is itself a wiring bug.
        """
        raise RuntimeError(
            f"offline research transport fetch unexpectedly called: {url!r}"
        )


def offline_research_tools(cache_dir: Path) -> ResearchTools:
    """Build the offline, no-network research bundle.

    Its transports find nothing, so the pipeline abstains on zero verified
    citations before any fetch or vote (SPEC S8.8) -- the offline PAPER
    contract, without a live network.

    The cache bound is the shipped default rather than the operator's
    ``forecast.research.cache_max_bytes``, and that is inert by construction:
    these transports find nothing, so no fetch ever runs and no cache entry is
    ever written. Taking the configured value here would imply this path can
    grow the cache, which it cannot.

    Args:
        cache_dir: The root the (never-written) fetch cache is jailed to.

    Returns:
        A capability-closed :class:`~windbreak.forecast.sandbox.ResearchTools`.
    """
    transport = OfflineResearchTransport()
    return build_research_tools(
        allowed_hosts=frozenset({_DEFAULT_RESEARCH_HOST}),
        cache_dir=cache_dir,
        search_transport=transport,
        fetch_transport=transport,
        max_bytes=DEFAULT_RESEARCH_CACHE_MAX_BYTES,
    )


def replay_corpus_directory(config: WindbreakConfig) -> Path | None:
    """Return the committed corpus directory this deployment replays, or none.

    The one place ``forecast.replay_corpus`` is read into a decision, so the
    research half and the vote half of a corpus run can never disagree about
    whether one is selected -- which is the whole reason the two are a single
    token (issue #510). Closing research alone converts a graceful
    ``no_verified_citations`` abstention into a
    :class:`~windbreak.forecast.cassettes.CassetteMissError` out of the tick.

    Args:
        config: The active configuration.

    Returns:
        The corpus directory when :data:`REPLAY_CORPUS_REPLAY` is selected, else
        ``None``.

    Raises:
        ValueError: If the mode is unrecognized, or the replay mode is selected
            without naming a directory. Both refuse to start rather than
            silently degrading to the offline default, which would leave an
            operator who asked for a demonstrable run watching a loop that
            abstains forever and says nothing about why.
    """
    settings = config.forecast.replay_corpus
    if settings.mode == REPLAY_CORPUS_DISABLED:
        return None
    if settings.mode != REPLAY_CORPUS_REPLAY:
        msg = (
            f"unknown forecast.replay_corpus.mode {settings.mode!r}; expected "
            f"{REPLAY_CORPUS_DISABLED!r} or {REPLAY_CORPUS_REPLAY!r}"
        )
        raise ValueError(msg)
    if settings.corpus_dir == UNCONFIGURED_PLACEHOLDER:
        msg = (
            f"forecast.replay_corpus.mode is {REPLAY_CORPUS_REPLAY!r} but "
            f"forecast.replay_corpus.corpus_dir is still "
            f"{UNCONFIGURED_PLACEHOLDER!r}; name the committed corpus directory "
            f"or select {REPLAY_CORPUS_DISABLED!r}"
        )
        raise ValueError(msg)
    return Path(settings.corpus_dir)


def replay_corpus_source(config: WindbreakConfig) -> str:
    """Return which source decided this run's replay-corpus section.

    A configuration-only leaf has exactly two sources, and an operator reading
    the startup line needs to know which one they got: a section that differs
    from the shipped default was written down somewhere, and one that matches it
    was not written down at all. Derived by comparison against
    :class:`~windbreak.config.schema.ReplayCorpusConfig`'s own defaults rather
    than by a flag the loader would have to remember to set.

    Args:
        config: The active configuration.

    Returns:
        :data:`REPLAY_CORPUS_SOURCE_CONFIGURED` or
        :data:`REPLAY_CORPUS_SOURCE_DEFAULT`.
    """
    if config.forecast.replay_corpus == ReplayCorpusConfig():
        return REPLAY_CORPUS_SOURCE_DEFAULT
    return REPLAY_CORPUS_SOURCE_CONFIGURED


def load_corpus(directory: Path) -> ReplayCorpus:
    """Load the committed corpus at ``directory``.

    A thin re-export so the composition root reaches the loader through this
    module, beside the other two transport choices, rather than importing the
    forecast engine's file layout directly.

    Args:
        directory: The corpus directory.

    Returns:
        The loaded corpus.

    Raises:
        CorpusFormatError: If the directory is not a well-formed corpus; see
            :func:`~windbreak.forecast.corpus.load_replay_corpus`.
    """
    return load_replay_corpus(directory)


def build_corpus_research_tools(corpus: ReplayCorpus, cache_dir: Path) -> ResearchTools:
    """Build the sandboxed research bundle over a committed corpus.

    The sandbox's egress allowlist is **derived from the corpus itself** --
    exactly the hosts it holds recorded documents for -- rather than configured
    beside it. A second, transcribed host list could grant a host the corpus
    cannot serve, and there is nothing for it to grant: these transports read
    committed files and never open a socket.

    The cache bound is the shipped default rather than the operator's
    ``forecast.research.cache_max_bytes``, for the same reason
    :func:`offline_research_tools` takes it: a replayed fetch writes a bounded,
    committed body, so this path cannot grow the cache the way a live one can,
    and taking the live ceiling here would imply otherwise.

    Args:
        corpus: The loaded corpus to serve.
        cache_dir: The root the fetch cache is jailed to.

    Returns:
        A capability-closed :class:`~windbreak.forecast.sandbox.ResearchTools`.
    """
    transport = CorpusResearchTransport(corpus)
    return build_research_tools(
        allowed_hosts=corpus.hosts(),
        cache_dir=cache_dir,
        search_transport=transport,
        fetch_transport=transport,
        max_bytes=DEFAULT_RESEARCH_CACHE_MAX_BYTES,
    )


def build_corpus_vote_transport(corpus: ReplayCorpus) -> LlmTransport:
    """Build the vote transport serving a committed corpus's recorded votes.

    Args:
        corpus: The loaded corpus to serve.

    Returns:
        A :class:`~windbreak.forecast.corpus.CorpusVoteTransport`.
    """
    return CorpusVoteTransport(corpus)


def is_live_mode(config: WindbreakConfig) -> bool:
    """Return whether configuration selects the live provider transport.

    Args:
        config: The active configuration.

    Returns:
        ``True`` for :data:`PROVIDER_TRANSPORT_LIVE`, ``False`` for
        :data:`PROVIDER_TRANSPORT_CASSETTE`.

    Raises:
        ValueError: If the configured mode is neither. An unrecognized mode is
            an operator error, and silently choosing a default would discard a
            stated intent -- the same fail-closed reading the config loader
            already gives an unknown YAML key.
    """
    mode = config.forecast.provider_transport.mode
    if mode == PROVIDER_TRANSPORT_LIVE:
        return True
    if mode == PROVIDER_TRANSPORT_CASSETTE:
        return False
    msg = (
        f"unknown forecast.provider_transport.mode {mode!r}; expected "
        f"{PROVIDER_TRANSPORT_CASSETTE!r} or {PROVIDER_TRANSPORT_LIVE!r}"
    )
    raise ValueError(msg)


def routable_live_providers() -> frozenset[str]:
    """Return every provider this composition root can route a live vote to.

    The authoritative answer to "what does ``mode: live`` actually support",
    shared by the startup guard, its error message, and the configuration
    defaults, so those three can never drift into advertising a provider the
    root would refuse.

    Returns:
        The live-routable provider identifiers.
    """
    return frozenset(_LLM_ADAPTER_BUILDERS)


def futuresearch_efforts(config: WindbreakConfig) -> tuple[str, ...]:
    """Return the effort level of each ensemble member that asks FutureSearch.

    Args:
        config: The active configuration.
    """
    return tuple(
        member.model_version
        for member in config.forecast.vote_ensemble
        if member.provider == FUTURESEARCH_PROVIDER
    )


def forecasters_do_research(config: WindbreakConfig) -> bool:
    """Return whether every vote comes from a forecaster that researches for itself.

    One AI vote among them still needs evidence to go on, so then the run
    researches as usual (issue #556).

    Args:
        config: The active configuration.
    """
    return len(futuresearch_efforts(config)) == len(config.forecast.vote_ensemble)


def live_model_providers(config: WindbreakConfig) -> tuple[str, ...]:
    """Return the distinct AI vendors the votes and the first look draw on.

    Order-preserving and de-duplicated, because the default ensemble names one
    provider twice (two OpenAI models) and only one transport per provider is
    ever built.

    Args:
        config: The active configuration.

    Returns:
        Each distinct provider identifier, in first-appearance order.
    """
    forecast = config.forecast
    votes = (
        member.provider
        for member in forecast.vote_ensemble
        if member.provider != FUTURESEARCH_PROVIDER
    )
    return tuple(dict.fromkeys((*votes, forecast.triage_model.provider)))


def models_in_use(config: WindbreakConfig) -> tuple[ModelRef, ...]:
    """Return every distinct AI model a live run asks (issue #693).

    FutureSearch picks its own models, so there is none of its to name.

    Args:
        config: The active configuration.
    """
    forecast = config.forecast
    votes = (
        ModelRef(member.provider, member.model_version)
        for member in forecast.vote_ensemble
        if member.provider != FUTURESEARCH_PROVIDER
    )
    research = () if forecasters_do_research(config) else (forecast.research.model,)
    return tuple(dict.fromkeys((*votes, forecast.triage_model, *research)))


def _require_routable(config: WindbreakConfig, provider_http: LiveProviderHttp) -> None:
    """Refuse a live ensemble naming a provider this deployment cannot route.

    ``EnsembleMemberConfig.provider`` is a free string, so nothing else stops an
    operator adding a provider with no live adapter, or simply a typo. Left
    unchecked that
    surfaces as a per-vote
    :class:`~windbreak.forecast.providers.base.ProviderNotRoutableError`
    mid-tick; refusing here turns it into a clean startup failure naming the
    provider, which is what an operator can actually act on.

    Args:
        config: The active configuration supplying the vote ensemble.
        provider_http: The live HTTP seams supplied for it.

    Raises:
        ValueError: If any ensemble provider has no live adapter, or has one but
            no HTTP seam was built for it, or FutureSearch is asked for something
            it doesn't sell or this budget can't pay for.
    """
    _require_futuresearch_usable(config, provider_http)
    routable = sorted(routable_live_providers())
    for provider in live_model_providers(config):
        if provider not in _LLM_ADAPTER_BUILDERS:
            msg = (
                f"forecast.vote_ensemble or forecast.triage_model names provider "
                f"{provider!r}, which has no live transport; live-routable "
                f"providers are {routable}. Name another model or select the "
                f"'cassette' transport"
            )
            raise ValueError(msg)
        if provider not in provider_http.llm:
            msg = (
                f"forecast.vote_ensemble or forecast.triage_model names provider "
                f"{provider!r} but no live HTTP seam was built for it; supply one "
                f"or name another model"
            )
            raise ValueError(msg)


def _require_futuresearch_usable(
    config: WindbreakConfig, provider_http: LiveProviderHttp
) -> None:
    """Refuse to start when a FutureSearch forecast could only fail or overrun.

    Checked before the first one is bought: one that costs more than a forecast
    may is paid for all the same.

    Args:
        config: The active configuration.
        provider_http: The live HTTP seams supplied for it.

    Raises:
        ValueError: If a member names no effort level it sells, no transport was
            built for it, or its forecasts could cost more than
            ``forecast.budget.per_forecast_micros``.
    """
    efforts = futuresearch_efforts(config)
    if not efforts:
        return
    unknown = sorted(set(efforts) - set(MOST_ONE_FORECAST_COSTS_MICROS))
    if unknown:
        msg = (
            f"forecast.vote_ensemble asks futuresearch for {unknown}; its "
            f"model_version is the effort to buy, one of "
            f"{sorted(MOST_ONE_FORECAST_COSTS_MICROS)}"
        )
        raise ValueError(msg)
    if provider_http.futuresearch is None:
        msg = "forecast.vote_ensemble names futuresearch, but it has no live HTTP seam"
        raise ValueError(msg)
    most = STAGE0_PRIOR_COST_MICROS + sum(
        MOST_ONE_FORECAST_COSTS_MICROS[effort] for effort in efforts
    )
    allowed = config.forecast.budget.per_forecast_micros
    if most > allowed:
        msg = (
            f"one forecast with futuresearch at effort {list(efforts)} may cost "
            f"{most} micros, more than forecast.budget.per_forecast_micros "
            f"({allowed}); raise that limit or buy a lower effort"
        )
        raise ValueError(msg)


def build_live_llm_transport(
    config: WindbreakConfig,
    provider_http: LiveProviderHttp,
    *,
    validate: bool = True,
) -> LlmTransport:
    """Build the provider-routing live completion transport.

    Args:
        config: The active configuration supplying the vote ensemble.
        provider_http: The live HTTP seams, one per provider.
        validate: Whether to refuse an ensemble naming an unroutable provider
            (keyword-only, default ``True``). Only a test proving the
            defence-in-depth layer behind that refusal passes ``False``.

    Returns:
        A :class:`~windbreak.net.live_http.RoutingLlmTransport` dispatching each
        vote to the adapter for its own provider.

    Raises:
        ValueError: If ``validate`` and the ensemble names a provider with no
            live route; see :func:`_require_routable`.
    """
    if validate:
        _require_routable(config, provider_http)
    adapters = {
        provider: _LLM_ADAPTER_BUILDERS[provider](http)
        for provider, http in provider_http.llm.items()
        if provider in _LLM_ADAPTER_BUILDERS
    }
    return RoutingLlmTransport(adapters)


def readable_sites(config: WindbreakConfig) -> ReadableSites:
    """Return which sites live research may read (issue #651).

    One rule for both places that ask: the sandbox before it calls its
    transport, and the transport again at every redirect.

    Args:
        config: The active configuration.

    Returns:
        Any public site when ``forecast.research.allowed_research_hosts`` is
        empty, else only the hosts it lists. Never the exchange's own site.
    """
    hosts = config.forecast.research.allowed_research_hosts
    return ReadableSites(
        listed=frozenset(host.lower() for host in hosts) if hosts else None,
        refused_domains=_REFUSED_RESEARCH_DOMAINS,
    )


def build_live_research_tools(
    config: WindbreakConfig, fetch: HttpTransport, cache_dir: Path
) -> ResearchTools:
    """Build the sandboxed tools a live run reads pages through.

    What may be read is :func:`readable_sites`: any public site, unless the
    operator listed the only ones. Searching isn't one of these tools' jobs: the
    research model does it at its vendor (issue #651), so their search finds
    nothing.

    This is the *only* path that can grow the fetch cache, so it is the path
    that carries the operator's ``forecast.research.cache_max_bytes`` into it
    (issue #453). Removing that one keyword is what
    ``test_the_configured_cap_reaches_the_live_cache`` exists to catch.

    Args:
        config: The active configuration supplying the hosts and budgets.
        fetch: The transport pages are read over.
        cache_dir: The root the fetch cache is jailed to.

    Returns:
        A capability-closed :class:`~windbreak.forecast.sandbox.ResearchTools`.

    Raises:
        ValueError: If ``forecast.research.cache_max_bytes`` is not a positive
            byte count; see
            :class:`~windbreak.forecast.sandbox.ResearchCache`.
    """
    research = config.forecast.research
    sites = readable_sites(config)
    return build_research_tools(
        allowed_hosts=sites.listed,
        refused_domains=sites.refused_domains,
        cache_dir=cache_dir,
        search_transport=OfflineResearchTransport(),
        fetch_transport=LiveFetchTransport(
            fetch,
            LiveFetchConfig(
                max_body_bytes=research.fetch_max_bytes,
                allowed_content_types=research.allowed_content_types,
            ),
        ),
        max_bytes=research.cache_max_bytes,
    )


def build_researcher(config: WindbreakConfig, http: HttpTransport) -> AiResearcher:
    """Build the AI model that does a live run's web research (issue #651).

    Retried as the votes are, within its own limit rather than theirs.

    Args:
        config: The active configuration naming the model, what it costs, and
            the retry policy.
        http: The transport holding that model's provider key.

    Returns:
        The researcher.

    Raises:
        ValueError: If ``forecast.research.model`` names a provider whose models
            can't search the web here.
    """
    named = config.forecast.research.model
    build_model = _RESEARCH_MODEL_BUILDERS.get(named.provider)
    if build_model is None:
        msg = (
            f"forecast.research.model names provider {named.provider!r}, which has "
            f"no web search here; use one of {sorted(_RESEARCH_MODEL_BUILDERS)}"
        )
        raise ValueError(msg)
    return AiResearcher(
        build_model(
            http,
            model_version=named.model,
            refused_domains=_REFUSED_RESEARCH_DOMAINS,
        ),
        schedule=_step_schedule(
            config,
            attempt_micros=RESEARCH_ATTEMPT_COST_MICROS,
            max_micros=FULL_PIPELINE_RESEARCH_COST_MICROS,
            least_deadline_ms=config.forecast.research.model_timeout_seconds
            * _MS_PER_SECOND,
        ),
        rate_table=rate_table_from_config(config),
        search_price_micros=config.forecast.research.search_price_micros,
    )


def build_challenger(config: WindbreakConfig, http: HttpTransport) -> AiChallenger:
    """Build the AI model that argues against the first answer (issue #653).

    It is the research model, asked over the same transport, so it needs no key
    or setting of its own.

    Args:
        config: The active configuration naming the model, what it costs, and
            the retry policy.
        http: The transport holding that model's provider key.

    Returns:
        The challenger.

    Raises:
        ValueError: If ``forecast.research.model`` names a provider that can't be
            asked live.
    """
    named = config.forecast.research.model
    build_transport = _LLM_ADAPTER_BUILDERS.get(named.provider)
    if build_transport is None:
        msg = (
            f"forecast.research.model names provider {named.provider!r}, which has "
            f"no live transport; use one of {sorted(_LLM_ADAPTER_BUILDERS)}"
        )
        raise ValueError(msg)
    return AiChallenger(
        build_transport(http),
        provider=named.provider,
        model_version=named.model,
        schedule=_step_schedule(
            config,
            attempt_micros=CHALLENGE_ATTEMPT_COST_MICROS,
            max_micros=CHALLENGE_COST_MICROS,
        ),
        rate_table=rate_table_from_config(config),
    )


def _step_schedule(
    config: WindbreakConfig,
    *,
    attempt_micros: int,
    max_micros: int,
    least_deadline_ms: int = 0,
) -> RetrySchedule:
    """Build the retry schedule of one step before the votes.

    Args:
        config: The active configuration, whose retry policy it follows.
        attempt_micros: What a failed try is booked at (keyword-only).
        max_micros: The step's own spending limit (keyword-only).
        least_deadline_ms: The least time the step may take, its retries included,
            for one whose requests are longer than a vote's (keyword-only).

    Returns:
        The schedule.
    """
    policy = retry_policy_from_config(config)
    return RetrySchedule(
        policy=replace(
            policy,
            max_cost_micros=max_micros,
            total_deadline_ms=max(policy.total_deadline_ms, least_deadline_ms),
        ),
        price_micros=attempt_micros,
        monotonic_ms=monotonic_ms,
        sleep_ms=sleep_ms,
    )


def retry_policy_from_config(config: WindbreakConfig) -> RetryPolicy:
    """Build the bounded-retry policy from configuration (issue #269).

    Args:
        config: The active configuration supplying the four bounds.

    Returns:
        The configured :class:`~windbreak.forecast.providers.retry.RetryPolicy`.

    Raises:
        ValueError: If any configured bound is not strictly positive --
            aborting startup rather than running an unbounded retry loop
            against a paid provider.
    """
    retry = config.forecast.provider_transport.retry
    return RetryPolicy(
        max_attempts=retry.max_attempts,
        total_deadline_ms=retry.total_deadline_ms,
        backoff_base_ms=retry.backoff_base_ms,
        max_cost_micros=retry.max_cost_micros,
    )


def price_table_from_config(config: WindbreakConfig) -> ProviderPriceTable:
    """Build the fail-closed per-provider price table from configuration (#269).

    Args:
        config: The active configuration supplying the prices.

    Returns:
        The configured
        :class:`~windbreak.forecast.budget.ProviderPriceTable`.

    Raises:
        ValueError: If any configured price is below one micro -- a zero-priced
            provider would evade its budget entirely.
    """
    transport = config.forecast.provider_transport
    return ProviderPriceTable(
        prices_micros={
            price.provider: price.price_micros for price in transport.prices
        },
        unknown_provider_price_micros=transport.unknown_provider_price_micros,
    )


def rate_table_from_config(config: WindbreakConfig) -> ModelRateTable:
    """Build the fail-closed per-model metered-cost table from config (#451).

    Args:
        config: The active configuration supplying the token rates.

    Returns:
        The configured :class:`~windbreak.forecast.budget.ModelRateTable`.

    Raises:
        ValueError: If any configured token rate, or the unmetered fallback, is
            below one micro -- a zero-rated model would bill nothing however
            many tokens it consumed, which is the unbounded-spend hole metering
            exists to close.
    """
    transport = config.forecast.provider_transport
    return ModelRateTable(
        rates={
            price.model_version: ModelTokenRate(
                model_version=price.model_version,
                input_micros_per_million_tokens=price.input_micros_per_million_tokens,
                output_micros_per_million_tokens=price.output_micros_per_million_tokens,
            )
            for price in transport.token_prices
        },
        unmetered_micros=transport.unmetered_response_micros,
    )


def build_provider_factory(
    config: WindbreakConfig, *, live: bool, futuresearch: HttpTransport | None = None
) -> ProviderFactory:
    """Build the per-member vote-provider factory the pipeline drives.

    In cassette mode this returns the bare
    :class:`~windbreak.forecast.providers.fixture.FixtureVoteProvider` the
    pipeline would have built for itself, so the offline path stays
    byte-identical. In live mode every member is additionally wrapped in a
    :class:`~windbreak.forecast.providers.retry.RetryingProvider` carrying the
    configured policy, the configured price table, the configured per-model
    token rate table (issue #451), and the real integer-millisecond clock/sleep
    pair -- see this module's docstring for why the wrap is deliberately
    live-only.

    FutureSearch is not wrapped (issue #568). It says what it billed, so there is
    nothing to price, and trying a forecast again would buy it twice, so it keeps
    its own rules on what may be tried again.

    The completion transport is taken *per call* rather than captured here, so
    the factory stays a policy ("how a vote is wrapped") rather than a closure
    over one specific transport. That is what keeps
    ``dataclasses.replace(deps, transport=...)`` -- the swap seam the loop's
    tests drive a doubled vote transport through -- actually reaching the vote
    stage instead of silently voting against the transport that happened to be
    wired at composition time.

    Args:
        config: The active configuration supplying policy and prices.
        live: Whether the live provider transport is selected (keyword-only).
        futuresearch: The transport FutureSearch is asked over, or ``None`` when
            no member is it (keyword-only).

    Returns:
        A factory building one provider per (transport, ensemble member) pair.
    """
    if not live:
        return lambda transport, member: FixtureVoteProvider(transport, member)
    policy = retry_policy_from_config(config)
    price_table = price_table_from_config(config)
    rate_table = rate_table_from_config(config)

    def _live_provider(
        transport: LlmTransport, member: EnsembleMemberLike
    ) -> ForecastProvider:
        """Build one retried, priced live provider for ``member``.

        Args:
            transport: The completion transport the vote is obtained through.
            member: The vote-ensemble member to build a provider for.

        Returns:
            The wrapped provider, or FutureSearch's own.
        """
        if member.provider == FUTURESEARCH_PROVIDER and futuresearch is not None:
            return FutureSearchProvider(
                futuresearch,
                effort=member.model_version,
                monotonic_ms=monotonic_ms,
                sleep_ms=sleep_ms,
            )
        return RetryingProvider(
            FixtureVoteProvider(transport, member),
            provider_name=member.provider,
            policy=policy,
            price_table=price_table,
            rate_table=rate_table,
            monotonic_ms=monotonic_ms,
            sleep_ms=sleep_ms,
        )

    return _live_provider


def build_first_look(config: WindbreakConfig) -> FirstLookFactory:
    """Build the cheap first look a live run takes at each market (SPEC S8.4).

    It is an ordinary vote by ``forecast.triage_model``, retried as the full
    votes are but held to its own small limit: no try is booked above
    :data:`~windbreak.forecast.budget.FIRST_LOOK_ATTEMPT_COST_MICROS` unless its
    own token count says so, and all of them together stay within
    :data:`~windbreak.forecast.budget.STAGE0_PRIOR_COST_MICROS`. The votes' list
    prices don't apply, because one failed cheap call would then cost more than
    a hundred good ones.

    Args:
        config: The active configuration naming the model, its token rates and
            the retry policy.

    Returns:
        A factory building the first look over a completion transport.
    """
    named = config.forecast.triage_model
    model = TriageModel(named.provider, named.model)
    policy = replace(
        retry_policy_from_config(config), max_cost_micros=STAGE0_PRIOR_COST_MICROS
    )
    price_table = ProviderPriceTable(
        prices_micros={model.provider: FIRST_LOOK_ATTEMPT_COST_MICROS},
        unknown_provider_price_micros=FIRST_LOOK_ATTEMPT_COST_MICROS,
    )
    rate_table = replace(
        rate_table_from_config(config), unmetered_micros=FIRST_LOOK_ATTEMPT_COST_MICROS
    )

    def _first_look(transport: LlmTransport) -> FirstLook:
        """Build the first look over ``transport``.

        Args:
            transport: The completion transport the question is asked through.

        Returns:
            The model and the retried, metered provider that asks it.
        """
        provider = RetryingProvider(
            FixtureVoteProvider(transport, model),
            provider_name=model.provider,
            policy=policy,
            price_table=price_table,
            rate_table=rate_table,
            monotonic_ms=monotonic_ms,
            sleep_ms=sleep_ms,
        )
        return FirstLook(model=model, provider=provider)

    return _first_look

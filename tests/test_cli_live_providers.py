"""Resolving the live provider HTTP seams at the CLI composition root (#344).

``windbreak.scheduler.loop.build_paper_deps`` *selects* the live transport, but
something has to *build* it -- and building it is the one step that touches the
process environment, because configuration may only ever name the environment
variable a key is read from, never the key. That step belongs here, at the CLI
edge, exactly where ``_resolve_paper_market_data`` already resolves the live
venue surface.

These tests pin the properties that keep going live safe:

* **Nothing is built, and no environment variable is read, in cassette mode.**
  The default deployment resolves ``None`` and never looks for a key.
* **Every provider host is screened against the deployment's own allowlist
  before a session exists** (SPEC S15), mirroring ``_resolve_paper_market_data``
  -- a host nobody declared refuses to start rather than being dialed.
* **Each provider gets a single-host allowlist of its own.** Defence in depth:
  even holding the Anthropic transport, an attacker-supplied endpoint cannot
  make it dial OpenAI's host and hand over the wrong key.
* **A missing key fails closed, naming the variable and never the value.**
"""

from __future__ import annotations

import argparse
import dataclasses
from typing import TYPE_CHECKING, Any

import pytest
import requests

from tests.hermetic_demo import DEMO_BOOKS, SHIPPED_CASSETTE
from windbreak.alerts import AlertDispatcher, LoggingLedgerWriter
from windbreak.config.schema import (
    PROVIDER_TRANSPORT_CASSETTE,
    PROVIDER_TRANSPORT_LIVE,
    ModelRef,
    ProviderTransportConfig,
    WindbreakConfig,
)
from windbreak.main import _build_paper_on_beat, _resolve_provider_http
from windbreak.net.allowlist import EgressDeniedError
from windbreak.scheduler import loop
from windbreak.scheduler.forecast_desk import BackgroundDesk

if TYPE_CHECKING:
    from pathlib import Path

    from windbreak.scheduler.loop import PaperTickDeps

#: The environment variables the default configuration names.
_ANTHROPIC_ENV = "ANTHROPIC_API_KEY"
_OPENAI_ENV = "OPENAI_API_KEY"

#: Distinctive markers exported in place of live credentials. Named as canaries
#: rather than as keys so the repo's secret scanner is never asked to tell a
#: fixture apart from the real thing; the assertions check they never surface.
_ANTHROPIC_CANARY = "anthropic-env-canary-0001"
_OPENAI_CANARY = "openai-env-canary-0001"


def _config(mode: str = PROVIDER_TRANSPORT_LIVE) -> WindbreakConfig:
    """Build a configuration selecting ``mode``.

    Args:
        mode: The provider transport mode.

    Returns:
        The configuration under test.
    """
    base = WindbreakConfig()
    forecast = dataclasses.replace(
        base.forecast, provider_transport=ProviderTransportConfig(mode=mode)
    )
    return dataclasses.replace(base, forecast=forecast)


@pytest.fixture
def _keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Export both provider keys for the duration of one test.

    Args:
        monkeypatch: The pytest environment patcher.
    """
    monkeypatch.setenv(_ANTHROPIC_ENV, _ANTHROPIC_CANARY)
    monkeypatch.setenv(_OPENAI_ENV, _OPENAI_CANARY)


def test_cassette_mode_resolves_no_live_seam(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default deployment builds nothing at all."""
    monkeypatch.delenv(_ANTHROPIC_ENV, raising=False)
    monkeypatch.delenv(_OPENAI_ENV, raising=False)

    assert _resolve_provider_http(_config(PROVIDER_TRANSPORT_CASSETTE)) is None


def test_cassette_mode_reads_no_environment_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An offline deployment need not have any provider key exported at all."""
    monkeypatch.delenv(_ANTHROPIC_ENV, raising=False)
    monkeypatch.delenv(_OPENAI_ENV, raising=False)

    _resolve_provider_http(_config(PROVIDER_TRANSPORT_CASSETTE))


@pytest.mark.usefixtures("_keys")
def test_live_mode_builds_a_transport_for_each_ensemble_provider() -> None:
    """Both providers the default vote ensemble draws on are routable."""
    resolved = _resolve_provider_http(_config())

    assert resolved is not None
    assert set(resolved.llm) == {"anthropic", "openai"}


@pytest.mark.usefixtures("_keys")
def test_each_provider_transport_refuses_another_providers_host() -> None:
    """A single-host allowlist each: the Anthropic key cannot reach OpenAI."""
    from windbreak.forecast.providers import HttpRequest

    resolved = _resolve_provider_http(_config())
    assert resolved is not None

    with pytest.raises(EgressDeniedError):
        resolved.llm["anthropic"].send(
            HttpRequest(
                method="POST",
                url="https://api.openai.com/v1/chat/completions",
                body="{}",
            )
        )


def test_a_missing_key_refuses_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unexported key aborts startup rather than dialing unauthenticated."""
    monkeypatch.setenv(_OPENAI_ENV, _OPENAI_CANARY)
    monkeypatch.delenv(_ANTHROPIC_ENV, raising=False)

    with pytest.raises(ValueError, match=_ANTHROPIC_ENV):
        _resolve_provider_http(_config())


def test_a_missing_key_error_names_the_variable_not_any_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refusal must not leak a neighbouring provider's exported secret."""
    monkeypatch.setenv(_OPENAI_ENV, _OPENAI_CANARY)
    monkeypatch.delenv(_ANTHROPIC_ENV, raising=False)

    with pytest.raises(ValueError) as excinfo:
        _resolve_provider_http(_config())

    assert _OPENAI_CANARY not in str(excinfo.value)


def _ensemble_config(*providers: str) -> WindbreakConfig:
    """Build a live config whose models come from exactly ``providers``.

    The first provider also takes the first look.

    Args:
        *providers: The provider identifiers the ensemble draws on.

    Returns:
        The configuration under test.
    """
    from windbreak.config.schema import EnsembleMemberConfig

    base = _config()
    forecast = dataclasses.replace(
        base.forecast,
        vote_ensemble=tuple(
            EnsembleMemberConfig(provider, f"{provider}-pinned", "2025-01-01")
            for provider in providers
        ),
        triage_model=ModelRef(providers[0], f"{providers[0]}-small"),
    )
    return dataclasses.replace(base, forecast=forecast)


def test_the_first_looks_provider_needs_its_key_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first look is a paid live call, so a run can't start without its key."""
    monkeypatch.setenv(_ANTHROPIC_ENV, _ANTHROPIC_CANARY)
    monkeypatch.delenv(_OPENAI_ENV, raising=False)
    config = _ensemble_config("anthropic")
    config = dataclasses.replace(
        config,
        forecast=dataclasses.replace(
            config.forecast, triage_model=ModelRef("openai", "small-and-cheap")
        ),
    )

    with pytest.raises(ValueError, match=_OPENAI_ENV):
        _resolve_provider_http(config)


def test_only_the_configured_ensembles_providers_need_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An Anthropic-only ensemble must not demand an OpenAI key.

    Building a transport for a provider nobody configured is what made an
    unroutable ensemble member possible in the first place.
    """
    monkeypatch.setenv(_ANTHROPIC_ENV, _ANTHROPIC_CANARY)
    monkeypatch.delenv(_OPENAI_ENV, raising=False)

    resolved = _resolve_provider_http(_ensemble_config("anthropic"))

    assert resolved is not None
    assert set(resolved.llm) == {"anthropic"}


@pytest.mark.usefixtures("_keys")
def test_an_ensemble_naming_an_unroutable_provider_refuses_to_start() -> None:
    """A vendor windbreak can't reach is refused by name."""
    with pytest.raises(ValueError, match="mistral"):
        _resolve_provider_http(_ensemble_config("anthropic", "mistral"))


def _with_futuresearch(*votes: str) -> WindbreakConfig:
    """Build a live config that asks FutureSearch, beside ``votes``."""
    from windbreak.config.schema import EnsembleMemberConfig

    base = _ensemble_config("anthropic")
    member = EnsembleMemberConfig("futuresearch", "low", "server-managed")
    others = _ensemble_config(*votes).forecast.vote_ensemble if votes else ()
    forecast = dataclasses.replace(base.forecast, vote_ensemble=(*others, member))
    return dataclasses.replace(base, forecast=forecast)


@pytest.mark.usefixtures("_keys")
def test_futuresearch_gets_a_transport_holding_only_its_own_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It reaches its own host and no other, and nothing is searched here."""
    from windbreak.forecast.providers import FUTURESEARCH_ENDPOINT, HttpRequest

    sent: list[tuple[str, dict[str, str]]] = []

    def answer(_session: object, _method: str, url: str, **sending: object) -> object:
        """Note one request, and answer it with nothing."""
        sent.append((url, sending["headers"]))
        reply = requests.Response()
        reply.status_code = 200
        return reply

    monkeypatch.setattr(requests.Session, "request", answer)
    monkeypatch.setenv("FUTURESEARCH_API_KEY", "fs-canary")

    resolved = _resolve_provider_http(_with_futuresearch())

    assert resolved is not None
    assert set(resolved.llm) == {"anthropic"}
    assert (resolved.research, resolved.fetch) == (None, None)
    asked = f"{FUTURESEARCH_ENDPOINT}/operations/forecast"
    resolved.futuresearch.send(HttpRequest("POST", asked, "{}"))
    assert [(url, headers["authorization"]) for url, headers in sent] == [
        (asked, "Bearer fs-canary")
    ]
    with pytest.raises(EgressDeniedError):
        resolved.futuresearch.send(
            HttpRequest("GET", "https://api.openai.com/v1/models", "")
        )


@pytest.mark.usefixtures("_keys")
def test_an_ai_vote_beside_futuresearch_still_gets_research(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It has nothing to go on otherwise."""
    monkeypatch.setenv("FUTURESEARCH_API_KEY", "fs-canary")

    resolved = _resolve_provider_http(_with_futuresearch("openai"))

    assert resolved is not None
    assert None not in (resolved.research, resolved.fetch, resolved.futuresearch)


@pytest.mark.usefixtures("_keys")
def test_futuresearch_needs_its_key_only_when_it_is_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refusal names the variable, and nobody else needs it set."""
    monkeypatch.delenv("FUTURESEARCH_API_KEY", raising=False)

    assert _resolve_provider_http(_ensemble_config("anthropic")).futuresearch is None
    with pytest.raises(ValueError, match="FUTURESEARCH_API_KEY"):
        _resolve_provider_http(_with_futuresearch())


@pytest.mark.usefixtures("_keys")
def test_the_notebook_passes_futuresearch_over() -> None:
    """It can't do the notebook's other two jobs, so the next member does all three."""
    from windbreak.main import _notebook_ai

    assert _notebook_ai(_with_futuresearch()) is None
    assert _notebook_ai(_with_futuresearch("openai")) is not None


@pytest.mark.usefixtures("_keys")
def test_the_unroutable_refusal_names_what_is_routable() -> None:
    """An operator who typo'd needs to be told the routable set."""
    with pytest.raises(ValueError) as excinfo:
        _resolve_provider_http(_ensemble_config("anthropi"))

    assert "anthropic" in str(excinfo.value)


@pytest.mark.usefixtures("_keys")
def test_a_repeated_provider_builds_one_transport() -> None:
    """The default ensemble names OpenAI twice; one transport is enough."""
    resolved = _resolve_provider_http(_ensemble_config("openai", "openai"))

    assert resolved is not None
    assert set(resolved.llm) == {"openai"}


@pytest.mark.usefixtures("_keys")
def test_live_page_reads_carry_no_key_and_keep_to_the_public_web() -> None:
    """The shipped page reader is the public-web one (issue #651): it holds no
    credential, and it won't dial this machine whatever a name leads to.
    """
    from windbreak.forecast.providers.http_cassettes import HttpRequest
    from windbreak.net.public_web import NonPublicAddressError, PublicWebTransport

    resolved = _resolve_provider_http(_ensemble_config("anthropic"))

    assert resolved is not None
    assert isinstance(resolved.fetch, PublicWebTransport)
    session = vars(resolved.fetch)["_session"]
    assert _ANTHROPIC_CANARY not in str(session.headers)
    with pytest.raises(NonPublicAddressError):
        resolved.fetch.send(HttpRequest(method="GET", url="http://127.0.0.1/", body=""))


def _config_naming_no_anthropic_model() -> WindbreakConfig:
    """Return a configuration whose allowlist leaves Anthropic's host out."""
    base = _config()
    research = dataclasses.replace(
        base.forecast.research, model=ModelRef("openai", "model-x")
    )
    forecast = dataclasses.replace(
        base.forecast, vote_ensemble=(), ensemble=(), research=research
    )
    return dataclasses.replace(base, forecast=forecast)


def test_an_undeclared_provider_host_refuses_to_start() -> None:
    """A host this deployment's allowlist omits must not be dialed.

    Asserted against ``_live_http_for`` directly rather than through
    ``_resolve_provider_http``. Since transports are now built only for
    ``vote_ensemble`` providers, and ``allowlist_from_config`` derives its
    provider hosts from that very field, the two can no longer disagree by
    configuration -- this screen is defence in depth behind that agreement, and
    the honest way to exercise defence in depth is to aim at it directly.
    """
    from windbreak.main import _live_http_for

    config = _config_naming_no_anthropic_model()

    with pytest.raises(ValueError, match="allowlist"):
        _live_http_for(
            "https://api.anthropic.com/v1/messages", {}, config, timeout_seconds=30
        )


def test_the_undeclared_host_refusal_names_the_host() -> None:
    """An operator needs to know which host was not declared."""
    from windbreak.main import _live_http_for

    config = _config_naming_no_anthropic_model()

    with pytest.raises(ValueError) as excinfo:
        _live_http_for(
            "https://api.anthropic.com/v1/messages", {}, config, timeout_seconds=30
        )

    assert "api.anthropic.com" in str(excinfo.value)


def test_the_research_models_provider_needs_its_key_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Research is a paid live call, so a run can't start without its key."""
    monkeypatch.setenv(_ANTHROPIC_ENV, _ANTHROPIC_CANARY)
    monkeypatch.delenv(_OPENAI_ENV, raising=False)
    base = _ensemble_config("anthropic")
    research = dataclasses.replace(
        base.forecast.research, model=ModelRef("openai", "model-x")
    )
    config = dataclasses.replace(
        base, forecast=dataclasses.replace(base.forecast, research=research)
    )

    with pytest.raises(ValueError, match=_OPENAI_ENV):
        _resolve_provider_http(config)


@pytest.mark.usefixtures("_keys")
def test_research_gets_longer_to_answer_than_a_vote() -> None:
    """The model reads several pages first, so a vote's time limit would cut it
    off after the money was spent.
    """
    resolved = _resolve_provider_http(_config())

    assert resolved is not None
    waits = [
        vars(transport)["_timeout_seconds"]
        for transport in (resolved.llm["anthropic"], resolved.research)
    ]
    assert waits == [120, 300]


@pytest.mark.parametrize(
    ("mode", "beside"),
    [(PROVIDER_TRANSPORT_LIVE, True), (PROVIDER_TRANSPORT_CASSETTE, False)],
)
@pytest.mark.usefixtures("_keys")
def test_only_a_run_that_asks_a_real_ai_thinks_beside_the_loop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str, beside: bool
) -> None:
    """A real answer takes minutes, and a recorded one takes none (issue #670)."""
    built: list[PaperTickDeps] = []
    real = loop.build_paper_deps

    def keep(**wiring: Any) -> PaperTickDeps:
        """Build the loop for real, and keep it."""
        built.append(real(**wiring))
        return built[-1]

    monkeypatch.setattr(loop, "build_paper_deps", keep)
    args = argparse.Namespace(
        process="pipeline",
        paper_books_dir=DEMO_BOOKS,
        cassette_path=SHIPPED_CASSETTE,
        ledger_path=tmp_path / "ledger.db",
        report_dir=tmp_path / "report",
        paper_live_ticker=None,
        paper_live=False,
    )

    _build_paper_on_beat(
        args,
        _config(mode),
        dispatcher=AlertDispatcher(sinks=[], ledger_writer=LoggingLedgerWriter()),
    )

    [deps] = built
    assert isinstance(deps.desk, BackgroundDesk) is beside

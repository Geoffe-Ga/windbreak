"""Offline tests for the research and first-look cassette recorders (issue #267).

Both scripts live outside the ``windbreak`` package and dial a live network when
an operator runs them, so each is loaded by file path and given a fake session
or adapter here.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest
import requests

from windbreak.config.schema import ResearchSettings
from windbreak.forecast.cassettes import Completion
from windbreak.forecast.providers import ReplayHttpCassette
from windbreak.forecast.providers.fetch_live import LiveFetchConfig, LiveFetchTransport
from windbreak.forecast.providers.search_live import (
    LiveSearchConfig,
    LiveSearchTransport,
)
from windbreak.forecast.triage import _DEFAULT_TRIAGE_MODEL

if TYPE_CHECKING:
    import types
    from collections.abc import Iterator

    from windbreak.forecast.cassettes import LlmRequest

_REPO_ROOT: Final = Path(__file__).resolve().parents[2]

#: The search the fake session answers, and the page it leads to.
_ENDPOINT: Final = "https://search.example/v1/search"
_QUERY: Final = "example subquestion text"
_ARTICLE_URL: Final = "https://research.local/example-article"
_ARTICLE_PAGE: Final = "<html><body><p>Example article prose.</p></body></html>"


def _load_script(name: str) -> types.ModuleType:
    """Load one recorder script as a module by file path.

    Args:
        name: The script's file name without its suffix.

    Returns:
        The loaded module.
    """
    spec = importlib.util.spec_from_file_location(
        name, _REPO_ROOT / "scripts" / f"{name}.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_RESEARCH: Final = _load_script("record_research_cassettes")
_FIRST_LOOK: Final = _load_script("record_triage_stage0_cassette")
_FUTURESEARCH: Final = _load_script("record_futuresearch_cassette")


class _FakeResponse:
    """The parts of a streamed ``requests`` response the recorder reads."""

    def __init__(self, body: bytes, content_type: str = "text/html") -> None:
        """Hold the body and media type to serve.

        Args:
            body: The raw response bytes.
            content_type: The response's ``Content-Type`` header.
        """
        self._body = body
        self.status_code = 200
        self.headers = {"Content-Type": content_type}

    def iter_content(self, chunk_size: int) -> Iterator[bytes]:
        """Yield the body in chunks.

        Args:
            chunk_size: The most bytes to yield at once.

        Yields:
            The next chunk.
        """
        for start in range(0, len(self._body), chunk_size):
            yield self._body[start : start + chunk_size]


class _FakeSession:
    """A ``requests`` session answering the one search and its one page."""

    def request(self, method: str, url: str, **_options: object) -> _FakeResponse:
        """Answer a search with the article's address, and a fetch with its page.

        Args:
            method: The HTTP method; a ``POST`` is the search.
            url: The address asked for.
            **_options: The body, headers and limits, unused.

        Returns:
            The canned response.
        """
        if method == "POST":
            results = json.dumps({"results": [_ARTICLE_URL]}).encode()
            return _FakeResponse(results, "application/json")
        assert url == _ARTICLE_URL
        return _FakeResponse(_ARTICLE_PAGE.encode(), "text/html; charset=utf-8")


# --- The byte limit on a recorded page -----------------------------------------------


@pytest.mark.parametrize(
    ("raw", "max_bytes", "expected"),
    [
        pytest.param(b"abcdef", 4, "abcd", id="ascii_is_cut_at_the_limit"),
        pytest.param(b"abcd", 4, "abcd", id="exactly_the_limit_is_kept_whole"),
        pytest.param("abc\u00e9".encode(), 4, "abc", id="two_byte_character_cut"),
        pytest.param("a\u20ac".encode(), 3, "a", id="three_byte_character_cut"),
        pytest.param("a\U0001f600".encode(), 4, "a", id="four_byte_character_cut"),
        pytest.param("a\u20ac".encode(), 4, "a\u20ac", id="whole_character_fits"),
        pytest.param(b"a\xffbcdef", 6, "a\ufffdbc", id="a_bad_byte_grows_to_three"),
        pytest.param(b"\xff\xff\xff", 4, "\ufffd", id="only_bad_bytes"),
    ],
)
def test_a_recorded_page_never_encodes_over_the_limit(
    raw: bytes, max_bytes: int, expected: str
) -> None:
    """The replay measures the encoded text, so that is what has to fit.

    Args:
        raw: The bytes the page served.
        max_bytes: The limit.
        expected: The text to record.
    """
    body = _RESEARCH._read_capped_body(_FakeResponse(raw), max_bytes)

    assert body == expected
    assert len(body.encode()) <= max_bytes


# --- Recording a search and its page ---------------------------------------------


def test_what_the_research_recorder_writes_replays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The live transports find both recorded requests in the recorder's file.

    Args:
        tmp_path: pytest's per-test temporary directory.
        monkeypatch: Sets a stand-in for the search key.
    """
    config = ResearchSettings(
        search_endpoint_url=_ENDPOINT, allowed_research_hosts=("research.local",)
    )
    monkeypatch.setenv(config.search_api_key_env, "stand-in")
    recorded = tmp_path / "research_cassette.json"

    urls = _RESEARCH.record_research_cassettes(
        config,
        query=_QUERY,
        max_results=5,
        cassette_path=recorded,
        session=_FakeSession(),
    )

    replay = ReplayHttpCassette.from_path(recorded)
    search = LiveSearchTransport(
        replay, LiveSearchConfig(endpoint_url=_ENDPOINT, max_results=5)
    )
    fetch = LiveFetchTransport(
        replay,
        LiveFetchConfig(max_body_bytes=1_000, allowed_content_types=("text/html",)),
    )
    assert urls == search.search(_QUERY) == (_ARTICLE_URL,)
    assert fetch.fetch(_ARTICLE_URL) == _ARTICLE_PAGE


# --- The first-look recorder's model ------------------------------------------------


class _FakeAdapter:
    """An LLM transport that keeps each request and answers with one vote."""

    def __init__(self) -> None:
        """Start with no request seen."""
        self.requests: list[LlmRequest] = []

    def complete(self, request: LlmRequest) -> Completion:
        """Keep the request and answer it.

        Args:
            request: The request to answer.

        Returns:
            A well-formed vote.
        """
        self.requests.append(request)
        vote = {
            "probability_ppm": 400_000,
            "rationale_summary": "steady",
            "abstain": False,
        }
        return Completion(text=json.dumps(vote))


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ([], _DEFAULT_TRIAGE_MODEL.model_version),
        (["--model", "gpt-candidate"], "gpt-candidate"),
    ],
)
def test_the_first_look_recorder_asks_the_model_it_is_told_to(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flags: list[str],
    expected: str,
) -> None:
    """``--model`` picks the model; without it the pinned one is asked.

    Args:
        tmp_path: pytest's per-test temporary directory.
        monkeypatch: Swaps the live adapter for the fake one.
        flags: The extra command-line arguments.
        expected: The model version the request must name.
    """
    adapter = _FakeAdapter()
    monkeypatch.setattr(_FIRST_LOOK, "_build_openai_adapter", lambda: adapter)
    argv = ["--ticker", "KXTEST", "--title", "Will it rain?"]
    argv += ["--resolution-criteria", "Yes if it rains."]
    argv += ["--close-time", "2026-12-31T00:00:00+00:00"]
    argv += ["--baseline-price-pips", "5000", "--out", str(tmp_path / "out.json")]

    assert _FIRST_LOOK.main([*argv, *flags]) == 0

    asked = [(request.provider, request.model_version) for request in adapter.requests]
    assert asked == [("openai", expected)]


# --- FutureSearch --------------------------------------------------------------------


class _FutureSearchSession:
    """A ``requests`` session answering as FutureSearch does once it is done."""

    def __init__(self) -> None:
        """Start with no key seen."""
        self.keys: set[str] = set()

    def request(self, _method: str, url: str, **sending: object) -> requests.Response:
        """Answer one request.

        Args:
            _method: The HTTP method, unused.
            url: The address asked for.
            **sending: The body, headers and limits.

        Returns:
            The canned reply.
        """
        self.keys.add(sending["headers"]["authorization"])
        reply = {
            "task_id": "0b7f6a34-6a0e-4c0e-9a55-0f6b8a4f2f11",
            "status": "settled" if url.endswith("/cost") else "completed",
            "data": [{"probability": 40, "rationale": "Why."}],
            "cost_dollars": 1.5,
        }
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(reply).encode()
        return response


def _futuresearch_arguments(out: Path) -> list[str]:
    """Return the recorder's command line for one low-effort question."""
    asked = "--question Will-it? --rules Yes-if-it-does. --closes 2027-01-31"
    return [*asked.split(), "--effort", "low", "--out", str(out)]


def test_a_recorded_futuresearch_forecast_never_holds_the_key(tmp_path: Path) -> None:
    """The key goes out with every request and into no file."""
    out = tmp_path / "forecast.json"
    args = _FUTURESEARCH._parse_args(_futuresearch_arguments(out))
    session = _FutureSearchSession()

    forecast = _FUTURESEARCH.record(args, key="fs-canary", session=session)

    assert (forecast.probability_ppm, forecast.cost_micros) == (400_000, 1_500_000)
    assert session.keys == {"Bearer fs-canary"}
    recorded = out.read_text(encoding="utf-8")
    assert "fs-canary" not in recorded
    assert len(json.loads(recorded)) == 4


def test_the_futuresearch_recorder_buys_nothing_without_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It stops at once, and names the variable."""
    monkeypatch.delenv("FUTURESEARCH_API_KEY", raising=False)

    with pytest.raises(SystemExit, match="FUTURESEARCH_API_KEY"):
        _FUTURESEARCH.main(_futuresearch_arguments(tmp_path / "forecast.json"))

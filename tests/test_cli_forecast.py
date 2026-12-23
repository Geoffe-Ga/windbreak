"""``windbreak forecast``: a live market in, one honest line out (issue #648).

These run the real command from its argument list to its printed note and its
ledger, with one thing replaced: ``requests.Session``. Kalshi's side answers from
the current-shape fixtures and the AI's side answers from a recorded reply, so
the connector, the provider adapters, the retry and pricing layers and the
spending guard are all the real ones, and nothing touches the network.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from windbreak.main import main

if TYPE_CHECKING:
    from collections.abc import Mapping

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "exchange" / "kalshi"
_TICKER = "KXFEDCUT-27MAR"
_ANTHROPIC_CANARY = "anthropic-env-canary-0002"
_OPENAI_CANARY = "openai-env-canary-0002"

#: The vote both recorded replies carry.
_VOTE = json.dumps(
    {
        "probability_ppm": 620_000,
        "rationale_summary": "Recent inflation prints support a cut.",
        "abstain": False,
    }
)

#: What each vendor's API answers with. The Claude reply leads with a thinking
#: block, as current models' replies do.
_AI_REPLIES: dict[str, dict[str, Any]] = {
    "https://api.anthropic.com/v1/messages": {
        "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": _VOTE},
        ],
        "usage": {"input_tokens": 500, "output_tokens": 2_000},
    },
    "https://api.openai.com/v1/chat/completions": {
        "choices": [{"message": {"content": _VOTE}}],
        "usage": {"prompt_tokens": 500, "completion_tokens": 2_000},
    },
}


class _Reply:
    """A minimal ``requests``-shaped response."""

    def __init__(self, status_code: int, payload: Any) -> None:
        """Store the status and body.

        Args:
            status_code: The HTTP status.
            payload: The JSON body.
        """
        self.status_code = status_code
        self.headers = {"content-type": "application/json"}
        self.text = json.dumps(payload)

    def json(self) -> Any:
        """Return the parsed body."""
        return json.loads(self.text)


class _Wire:
    """Stands in for ``requests.Session`` and remembers every AI request."""

    def __init__(self) -> None:
        """Start with a healthy venue and healthy AI vendors."""
        self.ai_requests: list[dict[str, Any]] = []
        self.venue_hosts: set[str] = set()
        self.ai_status = 200

    def get(self, url: str, **_kwargs: object) -> _Reply:
        """Answer a Kalshi read from the current-shape fixtures.

        Args:
            url: The request URL.
            **_kwargs: Ignored.

        Returns:
            The recorded reply.
        """
        self.venue_hosts.add(url.split("/")[2])
        name = url.rsplit("/", 1)[-1].replace("status", "exchange_status")
        body = (_FIXTURES / "current" / f"{name}.json").read_text(encoding="utf-8")
        return _Reply(200, json.loads(body))

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        data: bytes,
        **_: Any,
    ) -> _Reply:
        """Answer an AI request with that vendor's recorded reply.

        Args:
            method: The HTTP method.
            url: The endpoint.
            headers: The request headers, credential included.
            data: The request body.
            **_: Ignored.

        Returns:
            The recorded reply, or an error with the scripted status.
        """
        self.ai_requests.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": json.loads(data),
            }
        )
        if self.ai_status != 200:
            return _Reply(self.ai_status, {"error": "no"})
        return _Reply(200, _AI_REPLIES[url])


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> _Wire:
    """Replace the network, and start with no AI key set.

    Args:
        monkeypatch: The environment patcher.

    Returns:
        The stand-in session.
    """
    session = _Wire()
    monkeypatch.setattr("requests.Session", lambda: session)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    return session


def _run(tmp_path: Path, *extra: str, ticker: str = _TICKER) -> int:
    """Run the command into ``tmp_path``.

    Args:
        tmp_path: Where the ledger and the notebook go.
        *extra: Further arguments.
        ticker: The market to look at.

    Returns:
        The exit code.
    """
    return main(
        [
            "forecast",
            "--ticker",
            ticker,
            "--ledger-path",
            str(tmp_path / "ledger.db"),
            "--report-dir",
            str(tmp_path / "reports"),
            *extra,
        ]
    )


def _rows(tmp_path: Path, event_type: str) -> list[dict[str, Any]]:
    """Read one type of row out of the ledger the command wrote.

    Args:
        tmp_path: Where the ledger is.
        event_type: The rows to keep.

    Returns:
        Their payloads, in order.
    """
    connection = sqlite3.connect(tmp_path / "ledger.db")
    try:
        found = connection.execute(
            "SELECT payload_json FROM ledger WHERE event_type = ? "
            "ORDER BY sequence_number",
            (event_type,),
        ).fetchall()
    finally:
        connection.close()
    return [json.loads(row[0])["data"] for row in found]


def _notebook(tmp_path: Path) -> str:
    """Return the notebook's text."""
    return (tmp_path / "reports" / "notebook.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("env_var", "key", "url", "model"),
    [
        (
            "ANTHROPIC_API_KEY",
            _ANTHROPIC_CANARY,
            "https://api.anthropic.com/v1/messages",
            "claude-sonnet-5-6",
        ),
        (
            "OPENAI_API_KEY",
            _OPENAI_CANARY,
            "https://api.openai.com/v1/chat/completions",
            "gpt-6.2-sol",
        ),
    ],
)
def test_the_whole_path_ends_in_a_note(
    wire: _Wire,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    env_var: str,
    key: str,
    url: str,
    model: str,
) -> None:
    """Live market, real adapter, stored forecast, printed note, with either key."""
    monkeypatch.setenv(env_var, key)

    assert _run(tmp_path) == 0

    note = (
        "Will the Fed cut rates in March? AI 62%, market 55%. Settles March 18, 2027."
    )
    assert capsys.readouterr().out == f"{note}\n"
    assert _notebook(tmp_path).endswith(f": {note}\n")
    [request] = wire.ai_requests
    assert (request["url"], request["body"]["model"]) == (url, model)
    assert key in json.dumps(request["headers"])
    [created] = _rows(tmp_path, "ForecastCreated")
    assert created["probability_ppm"] == 620_000
    assert created["market_price_baseline_pips"] == 5_500
    # 500 tokens in at $2 a million and 2,000 out at $10 a million.
    assert created["research_cost_micros"] == 21_000


def test_with_no_key_the_note_says_ai_unavailable_and_shows_no_number(
    wire: _Wire, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The issue's second acceptance criterion, from the command line."""
    assert _run(tmp_path) == 0

    note = capsys.readouterr().out
    assert note == "Will the Fed cut rates in March? No forecast: AI unavailable.\n"
    assert not any(character.isdigit() for character in note)
    assert wire.ai_requests == []
    assert _rows(tmp_path, "ForecastCreated") == []
    assert _rows(tmp_path, "ForecastNotMade")[0]["reason"] == "ai_unavailable"


def test_with_both_keys_only_one_model_is_paid(
    wire: _Wire, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One market, one model, one charge."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", _ANTHROPIC_CANARY)
    monkeypatch.setenv("OPENAI_API_KEY", _OPENAI_CANARY)

    assert _run(tmp_path) == 0

    assert len(wire.ai_requests) == 1


def test_a_refused_ai_call_is_not_a_forecast(
    wire: _Wire,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A wrong key reads as no answer, never as the market's price."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", _ANTHROPIC_CANARY)
    wire.ai_status = 401

    assert _run(tmp_path) == 0

    assert capsys.readouterr().out == (
        "Will the Fed cut rates in March? No forecast: the AI gave no usable answer.\n"
    )
    assert _rows(tmp_path, "ForecastCreated") == []


def test_a_second_run_adds_a_second_line(wire: _Wire, tmp_path: Path) -> None:
    """The notebook is a record, so an earlier line is never overwritten."""
    assert wire.ai_requests == []

    assert _run(tmp_path) == 0
    assert _run(tmp_path) == 0

    assert len(_notebook(tmp_path).splitlines()) == 2


def test_prices_come_from_the_real_exchange(wire: _Wire, tmp_path: Path) -> None:
    """The default configuration names Kalshi's test site, whose prices are pretend."""
    assert _run(tmp_path) == 0

    assert wire.venue_hosts == {"api.elections.kalshi.com"}


def test_an_unknown_market_fails_and_writes_no_note(
    wire: _Wire,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A mistyped ticker is the operator's to fix, and costs nothing."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", _ANTHROPIC_CANARY)

    assert _run(tmp_path, ticker="NOPE") == 1

    assert capsys.readouterr().out == ""
    assert _notebook(tmp_path) == ""
    assert wire.ai_requests == []


def test_an_unusable_report_directory_fails_before_any_money_is_spent(
    wire: _Wire, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A forecast nobody can file isn't worth buying."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", _ANTHROPIC_CANARY)
    (tmp_path / "reports").write_text("in the way", encoding="utf-8")

    assert _run(tmp_path) == 1

    assert wire.ai_requests == []


def test_a_model_with_no_live_route_is_a_configuration_error(
    wire: _Wire, tmp_path: Path
) -> None:
    """A typo in the config must not pass for "AI unavailable"."""
    config = tmp_path / "config.yaml"
    config.write_text(
        "forecast:\n  vote_ensemble:\n"
        "    - {provider: nobody, model_version: m, training_cutoff: '2026-01-01'}\n",
        encoding="utf-8",
    )

    assert _run(tmp_path, "--config", str(config)) == 1

    assert wire.ai_requests == []


def test_a_bad_configuration_file_fails(wire: _Wire, tmp_path: Path) -> None:
    """The same refusal every other command gives, before any ledger exists."""
    assert wire.ai_requests == []

    assert _run(tmp_path, "--config", str(tmp_path / "missing.yaml")) == 1

    assert not (tmp_path / "ledger.db").exists()


def test_the_key_never_reaches_the_ledger_or_the_note(
    wire: _Wire, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ledger can't be edited afterwards, so a key in it would be permanent."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", _ANTHROPIC_CANARY)

    assert _run(tmp_path) == 0

    assert len(wire.ai_requests) == 1
    assert _ANTHROPIC_CANARY.encode() not in (tmp_path / "ledger.db").read_bytes()
    assert _ANTHROPIC_CANARY not in _notebook(tmp_path)

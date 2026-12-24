"""The loop has an AI label a market, keeps the answer and bets on it (issue #669).

These run the shipped command on the committed demonstration, with its settings'
hand-written label taken out. The votes and research are the committed recordings,
and the label's reply is recorded here.
"""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, Any

import pytest

from tests.hermetic_demo import DEMO_BOOKS, DEMO_CORPUS, SHIPPED_CASSETTE, TICKER
from windbreak.forecast.cassettes import Completion
from windbreak.forecast.corpus import CorpusVoteTransport
from windbreak.main import main

if TYPE_CHECKING:
    from pathlib import Path

    from windbreak.forecast.cassettes import LlmRequest

#: The words only the label question holds.
_QUESTION = "You sort prediction markets by what drives them"

#: The owner's own label, as it is written in the settings.
_OWNERS = (
    "correlation:\n"
    "  tags:\n"
    f"    - ticker: {TICKER}\n"
    "      bucket_ids: [inflation]\n"
    '      tagged_at: "2026-12-01T00:00:00+00:00"\n'
)


class _Labelled:
    """The AI's recorded side of the label question."""

    def __init__(self) -> None:
        """Start with an answer that names the Fed, and nothing asked."""
        self.reply = '{"drivers": ["fed-policy"]}'
        self.asked: list[LlmRequest] = []


@pytest.fixture
def ai(monkeypatch: pytest.MonkeyPatch) -> _Labelled:
    """Answer label questions from the recording, and votes from the corpus."""
    recorded = _Labelled()
    votes = CorpusVoteTransport.complete

    def complete(self: CorpusVoteTransport, request: LlmRequest) -> Completion:
        """Answer one request."""
        if _QUESTION not in request.prompt:
            return votes(self, request)
        recorded.asked.append(request)
        return Completion(recorded.reply)

    monkeypatch.setattr(CorpusVoteTransport, "complete", complete)
    return recorded


def _run(tmp_path: Path, *, beats: int = 2, correlation: str = "") -> None:
    """Run the paper loop.

    Args:
        tmp_path: Where the run keeps its files.
        beats: How many beats to run.
        correlation: The ``correlation`` section of the settings, or nothing.
    """
    config = tmp_path / "config.yaml"
    config.write_text(
        "forecast:\n"
        f'  replay_corpus: {{mode: replay, corpus_dir: "{DEMO_CORPUS}"}}\n'
        f"{correlation}"
        f"ops: {{state_dir: {tmp_path / 'state'}}}\n",
        encoding="utf-8",
    )
    argv = ["run", "--process", "pipeline", "--max-beats", str(beats)]
    argv += ["--heartbeat-interval", "0", "--config", str(config)]
    argv += ["--paper-books-dir", str(DEMO_BOOKS)]
    argv += ["--cassette-path", str(SHIPPED_CASSETTE)]
    argv += ["--ledger-path", str(tmp_path / "ledger.db")]
    argv += ["--report-dir", str(tmp_path / "report")]
    assert main(argv) == 0


def _rows(tmp_path: Path, event_type: str) -> list[dict[str, Any]]:
    """Return one type of row off the run's ledger, in order."""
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


def test_a_market_the_ai_labelled_is_bet_on(tmp_path: Path, ai: _Labelled) -> None:
    """No hand-written label anywhere, and the paper bet is still placed."""
    _run(tmp_path)

    (label,) = _rows(tmp_path, "MarketLabelled")
    assert label["market_ticker"] == TICKER
    assert label["bucket_ids"] == ["fed-policy"]
    assert label["source"] == "llm"
    assert label["model_version"] == ai.asked[0].model_version
    assert _rows(tmp_path, "OrderTransitionLedgered") != []


def test_the_question_is_asked_once(tmp_path: Path, ai: _Labelled) -> None:
    """Not again on the next beat, and not after a restart."""
    _run(tmp_path)
    _run(tmp_path, beats=1)

    assert len(ai.asked) == 1
    assert len(_rows(tmp_path, "MarketLabelled")) == 1


def test_a_market_nothing_fits_is_not_bet_on(tmp_path: Path, ai: _Labelled) -> None:
    """The answer is kept, so it isn't paid for again, and no bet follows."""
    ai.reply = '{"drivers": []}'

    _run(tmp_path)

    assert len(ai.asked) == 1
    assert _rows(tmp_path, "OrderTransitionLedgered") == []
    reasons = _rows(tmp_path, "SelectorDecisionRecorded")[0]["reasons"]
    assert "unprovable_exposure" in reasons[0]


@pytest.mark.parametrize(
    "reply", ["weather", '{"drivers": ["crypto"]}', '{"drivers": ["geopolitics-"]}']
)
@pytest.mark.usefixtures("forecast_every_beat")
def test_an_unusable_answer_is_not_kept(
    tmp_path: Path, ai: _Labelled, reply: str
) -> None:
    """No bet now, and the market is asked about again next time."""
    ai.reply = reply

    _run(tmp_path)

    assert len(ai.asked) == 2
    assert _rows(tmp_path, "MarketLabelled") == []
    assert _rows(tmp_path, "OrderTransitionLedgered") == []


def test_the_owner_overrides_the_ai(tmp_path: Path, ai: _Labelled) -> None:
    """A market nothing fitted is bet on once the owner labels it by hand."""
    ai.reply = '{"drivers": []}'
    _run(tmp_path)

    _run(tmp_path, correlation=_OWNERS)

    assert len(ai.asked) == 1
    assert _rows(tmp_path, "OrderTransitionLedgered") != []


def test_a_market_the_owner_labelled_is_never_asked_about(
    tmp_path: Path, ai: _Labelled
) -> None:
    """The owner's word needs no second opinion."""
    _run(tmp_path, correlation=_OWNERS)

    assert ai.asked == []
    assert _rows(tmp_path, "OrderTransitionLedgered") != []

"""The loop checks a set of outcomes before it bets on one (issue #654).

These run the shipped command on the committed demonstration, whose AI says 99%,
with a second outcome listed beside it.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from typing import TYPE_CHECKING, Any

import pytest

from tests.hermetic_demo import DEMO_BOOKS, DEMO_CORPUS, SHIPPED_CASSETTE, TICKER
from windbreak.ledger.events import ForecastCreated
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.main import main

if TYPE_CHECKING:
    from pathlib import Path

_RIVAL = "MKT-RIVAL"

_SETTINGS = (
    "forecast:\n"
    f'  replay_corpus: {{mode: replay, corpus_dir: "{DEMO_CORPUS}"}}\n'
    "correlation:\n"
    "  tags:\n"
    f"    - ticker: {TICKER}\n"
    "      bucket_ids: [inflation]\n"
    '      tagged_at: "2026-12-01T00:00:00+00:00"\n'
)


def _books(tmp_path: Path, *, group_id: str | None, pickable: bool) -> Path:
    """Copy the demonstration's books, with the second outcome added.

    Args:
        tmp_path: Where to put them.
        group_id: The set both outcomes are in, or ``None`` for no set.
        pickable: Whether the second outcome passes the screen. If not, it closes
            too far off.

    Returns:
        The books directory.
    """
    books = tmp_path / "books"
    shutil.copytree(DEMO_BOOKS, books)
    [market] = json.loads((books / "markets.json").read_text(encoding="utf-8"))
    market["mutually_exclusive_group_id"] = group_id
    rival = {**market, "ticker": _RIVAL, "title": "The other outcome"}
    if not pickable:
        rival["close_time"] = "2035-01-31T00:00:00.000000Z"
    (books / "markets.json").write_text(json.dumps([market, rival]), encoding="utf-8")
    sessions = json.loads((books / "sessions.json").read_text(encoding="utf-8"))
    sessions[_RIVAL] = sessions[TICKER]
    (books / "sessions.json").write_text(json.dumps(sessions), encoding="utf-8")
    return books


def _run(tmp_path: Path, books: Path) -> None:
    """Run two beats of the paper loop on ``books``."""
    config = tmp_path / "config.yaml"
    config.write_text(
        f"{_SETTINGS}ops: {{state_dir: {tmp_path / 'state'}}}\n", encoding="utf-8"
    )
    argv = ["run", "--process", "pipeline", "--max-beats", "2"]
    argv += ["--heartbeat-interval", "0", "--config", str(config)]
    argv += ["--paper-books-dir", str(books)]
    argv += ["--cassette-path", str(SHIPPED_CASSETTE)]
    argv += ["--ledger-path", str(tmp_path / "ledger.db")]
    argv += ["--report-dir", str(tmp_path / "report")]
    assert main(argv) == 0


def _rows(tmp_path: Path) -> list[tuple[str, dict[str, Any]]]:
    """Return every row of the run's ledger, in order."""
    connection = sqlite3.connect(tmp_path / "ledger.db")
    try:
        found = connection.execute(
            "SELECT event_type, payload_json FROM ledger ORDER BY sequence_number"
        ).fetchall()
    finally:
        connection.close()
    return [(kind, json.loads(payload)["data"]) for kind, payload in found]


def _of(tmp_path: Path, event_type: str) -> list[dict[str, Any]]:
    """Return the rows of one type."""
    return [row for kind, row in _rows(tmp_path) if kind == event_type]


def _seed_rival(tmp_path: Path, ai_ppm: int) -> None:
    """Put an earlier forecast for the other outcome on the ledger."""
    store = SqliteLedgerStore(tmp_path / "ledger.db")
    store.append(
        ForecastCreated(
            component="scheduler",
            forecast_id="fc-earlier",
            market_ticker=_RIVAL,
            probability_ppm=ai_ppm,
            eligible_for_live=True,
            abstention_reason=None,
            research_cost_micros=0,
            market_price_baseline_pips=5_000,
            ai_probability_ppm=ai_ppm,
        )
    )
    store.close()


def test_a_set_adding_up_to_a_hundred_and_forty_percent_is_not_bet_on(
    tmp_path: Path,
) -> None:
    """The issue's first criterion: flagged, and no order."""
    _seed_rival(tmp_path, 410_000)

    _run(tmp_path, _books(tmp_path, group_id="SET", pickable=False))

    compared = _of(tmp_path, "OutcomesCompared")[0]
    assert (compared["check"], compared["sum_ppm"]) == ("does_not_add_up", 1_400_000)
    reasons = _of(tmp_path, "SelectorDecisionRecorded")[0]["reasons"]
    assert "fail:market_coherent: group_sum_ppm=1400000" in reasons
    assert _of(tmp_path, "OrderTransitionLedgered") == []


@pytest.mark.parametrize(
    ("rival_ppm", "said"),
    [(20_000, "pass"), (None, "not_compared")],
    ids=["adds up", "no forecast for the other"],
)
def test_a_set_with_nothing_wrong_is_still_bet_on(
    tmp_path: Path, rival_ppm: int | None, said: str
) -> None:
    """And the record says "pass" only when the set was added up."""
    if rival_ppm is not None:
        _seed_rival(tmp_path, rival_ppm)

    _run(tmp_path, _books(tmp_path, group_id="SET", pickable=False))

    reasons = _of(tmp_path, "SelectorDecisionRecorded")[0]["reasons"]
    assert f"{said}:market_coherent" in reasons
    assert _of(tmp_path, "OrderTransitionLedgered") != []


def test_a_market_with_no_related_outcomes_says_not_applicable(
    tmp_path: Path,
) -> None:
    """The second criterion. Nothing was compared, so nothing passed."""
    _run(tmp_path, _books(tmp_path, group_id=None, pickable=False))

    reasons = _of(tmp_path, "SelectorDecisionRecorded")[0]["reasons"]
    assert "not_applicable:market_coherent" in reasons
    assert _of(tmp_path, "OutcomesCompared") == []
    assert _of(tmp_path, "OrderTransitionLedgered") != []


def test_every_outcome_in_a_set_is_forecast_before_any_is_bet_on(
    tmp_path: Path,
) -> None:
    """Otherwise the first bet would be placed before the set could be checked."""
    _run(tmp_path, _books(tmp_path, group_id="SET", pickable=True))

    steps = [
        (kind, row.get("market_ticker"))
        for kind, row in _rows(tmp_path)
        if kind in {"ForecastCreated", "OutcomesCompared", "SelectorDecisionRecorded"}
    ]
    assert steps[:5] == [
        ("ForecastCreated", TICKER),
        ("ForecastCreated", _RIVAL),
        ("OutcomesCompared", None),
        ("SelectorDecisionRecorded", TICKER),
        ("SelectorDecisionRecorded", _RIVAL),
    ]

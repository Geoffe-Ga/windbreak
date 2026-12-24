"""The loop beats on while the AI thinks (issue #670).

Each test holds the AI's answer back with an event, so "minutes" is however many
beats the test runs before letting go.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
import threading
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Any

import pytest

from tests.savings_story import FIRST_MARKET, STORY_BOOKS, StoryClock, build_story
from windbreak.forecast.cassettes import Completion
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.main import main
from windbreak.riskkernel.modes import Mode
from windbreak.scheduler import loop
from windbreak.scheduler.forecast_desk import BackgroundDesk, Question
from windbreak.scheduler.loop import run_single_tick

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from windbreak.forecast.cassettes import LlmRequest
    from windbreak.scheduler.loop import PaperTickDeps

_ASKED_AT_PIPS = 5_000


class _SlowAi:
    """An AI that says 80% once it is allowed to answer."""

    def __init__(self) -> None:
        """Start out thinking."""
        self.may_answer = threading.Event()
        self.asked = threading.Event()

    def complete(self, request: LlmRequest) -> Completion:
        """Wait, then answer."""
        del request
        self.asked.set()
        assert self.may_answer.wait(timeout=30)
        vote = {
            "probability_ppm": 800_000,
            "rationale_summary": "The evidence points one way.",
            "abstain": False,
        }
        return Completion(text=json.dumps(vote))


@pytest.fixture
def ai() -> Iterator[_SlowAi]:
    """Provide the AI, and never leave it hanging."""
    slow = _SlowAi()
    yield slow
    slow.may_answer.set()


def _wire(
    tmp_path: Path,
    ai: _SlowAi,
    *,
    price_afterwards: int = _ASKED_AT_PIPS,
    group_id: str | None = None,
) -> PaperTickDeps:
    """Wire the story with a desk beside it, and one market or a set of two.

    Args:
        tmp_path: The test's own folder.
        ai: The AI.
        price_afterwards: What the market costs from the second recorded step.
        group_id: The set both markets are in, or ``None`` to list only the first.

    Returns:
        The wired loop.
    """
    books = tmp_path / "books"
    shutil.copytree(STORY_BOOKS, books)
    prices = books / "sessions.json"
    sessions = json.loads(prices.read_text(encoding="utf-8"))
    for steps in sessions.values():
        for step, ask in zip(steps, (_ASKED_AT_PIPS, price_afterwards), strict=True):
            step["book"]["yes_bids"][0]["price"] = ask - 100
            step["book"]["yes_asks"][0]["price"] = ask
    prices.write_text(json.dumps(sessions), encoding="utf-8")
    listed = books / "markets.json"
    markets = json.loads(listed.read_text(encoding="utf-8"))
    if group_id is None:
        markets = [row for row in markets if row["ticker"] == FIRST_MARKET]
    for row in markets:
        row["mutually_exclusive_group_id"] = group_id
    listed.write_text(json.dumps(markets), encoding="utf-8")
    deps = build_story(tmp_path, StoryClock(), books=books)
    desk = BackgroundDesk(lambda: SqliteLedgerStore(tmp_path / "ledger.db"))
    return dataclasses.replace(deps, transport=ai, desk=desk)


def _rows(deps: PaperTickDeps, event_type: str) -> list[dict[str, Any]]:
    """Return the rows of one type."""
    return [
        json.loads(record.payload_json)["data"]
        for record in deps.store.read_all()
        if record.event_type == event_type
    ]


def _let_it_answer(ai: _SlowAi) -> None:
    """Let the AI finish, and wait until its thread has."""
    ai.may_answer.set()
    for thread in threading.enumerate():
        if thread.name == "forecast":
            thread.join(timeout=30)


def _think_for_two_beats(deps: PaperTickDeps, ai: _SlowAi) -> None:
    """Run two beats while the AI is still thinking."""
    for beat in (1, 2):
        outcome = run_single_tick(deps, beat=beat)
        assert (outcome.forecast_ids, outcome.intent_count) == ((), 0)
    assert ai.asked.wait(timeout=30)


def test_the_loop_beats_on_while_the_ai_thinks(tmp_path: Path, ai: _SlowAi) -> None:
    """Every stage but the bet still runs, and the market is asked about once."""
    deps = _wire(tmp_path, ai)

    _think_for_two_beats(deps, ai)

    for stage in ("ModeHeartbeat", "VerificationPassed", "EquitySampled"):
        assert len(_rows(deps, stage)) == 2, stage
    assert _rows(deps, "ForecastCreated") == []

    _let_it_answer(ai)
    outcome = run_single_tick(deps, beat=3)

    [forecast] = _rows(deps, "ForecastCreated")
    assert outcome.forecast_ids == (forecast["forecast_id"],)
    assert outcome.intent_count == 1
    assert outcome.filled_centis > 0
    deps.store.verify_chain()


@pytest.mark.parametrize("price_afterwards", [5_499, 7_900])
def test_a_price_that_moved_while_the_ai_was_thinking_is_the_one_decided_on(
    tmp_path: Path, ai: _SlowAi, price_afterwards: int
) -> None:
    """The issue's first criterion: a small move or a large one, and no bet."""
    deps = _wire(tmp_path, ai, price_afterwards=price_afterwards)
    _think_for_two_beats(deps, ai)
    deps.exchange.advance()

    _let_it_answer(ai)
    outcome = run_single_tick(deps, beat=3)

    assert len(outcome.forecast_ids) == 1
    assert (outcome.intent_count, outcome.filled_centis) == (0, 0)
    assert deps.exchange.get_positions() == ()


def test_the_off_switch_works_while_the_ai_thinks(tmp_path: Path, ai: _SlowAi) -> None:
    """The issue's second criterion. The answer is kept, and nothing is bet on it."""
    deps = _wire(tmp_path, ai)
    _think_for_two_beats(deps, ai)

    assert main(["kill", "--state-dir", str(tmp_path / "state")]) == 0
    run_single_tick(deps, beat=3)
    assert deps.kernel.mode is Mode.KILLED

    _let_it_answer(ai)
    outcome = run_single_tick(deps, beat=4)

    assert len(_rows(deps, "ForecastCreated")) == 1
    assert len(_rows(deps, "ResearchSpendRecorded")) == 1
    assert outcome.intent_count == 0
    assert deps.exchange.get_positions() == ()


def test_a_set_waits_until_every_outcome_has_its_forecast(
    tmp_path: Path, ai: _SlowAi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two outcomes at 80% each are caught before either is bet on (SPEC S8.7)."""
    on_story_time = partial(
        SqliteLedgerStore, now=lambda: datetime.fromtimestamp(StoryClock.now, UTC)
    )
    monkeypatch.setattr(loop, "SqliteLedgerStore", on_story_time)
    deps = _wire(tmp_path, ai, group_id="SET")
    screener = dataclasses.replace(deps.config.screener, max_candidates_per_tick=2)
    deps = dataclasses.replace(
        deps,
        config=dataclasses.replace(deps.config, screener=screener),
        desk=BackgroundDesk(lambda: on_story_time(tmp_path / "ledger.db")),
    )
    run_single_tick(deps, beat=1)
    _let_it_answer(ai)

    ai.may_answer.clear()
    first_in = run_single_tick(deps, beat=2)
    _let_it_answer(ai)
    both_in = run_single_tick(deps, beat=3)

    assert (len(first_in.forecast_ids), first_in.intent_count) == (1, 0)
    assert (len(both_in.forecast_ids), both_in.intent_count) == (1, 0)
    [compared] = _rows(deps, "OutcomesCompared")
    assert compared["check"] == "does_not_add_up"
    assert len(_rows(deps, "SelectorDecisionRecorded")) == 2


def test_a_spent_day_is_reported_by_the_beat_that_hears_of_it(
    tmp_path: Path, ai: _SlowAi
) -> None:
    """The budget is checked beside the loop too, and stops the forecast there."""
    deps = _wire(tmp_path, ai)
    forecast = deps.config.forecast
    broke = dataclasses.replace(forecast.budget, per_day_micros=0)
    config = dataclasses.replace(
        deps.config, forecast=dataclasses.replace(forecast, budget=broke)
    )
    deps = dataclasses.replace(deps, config=config)

    asked = run_single_tick(deps, beat=1)
    _let_it_answer(ai)
    told = run_single_tick(deps, beat=2)

    assert (asked.research_halted, told.research_halted) == (False, True)
    assert not ai.asked.is_set()
    assert _rows(deps, "ForecastCreated") == []


def test_a_failure_beside_the_loop_reaches_the_loop(
    tmp_path: Path, ai: _SlowAi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """So the same alerts and back-off follow as for one inside it."""
    deps = _wire(tmp_path, ai)

    def broken(*_args: object, **_kwargs: object) -> None:
        """Fail in a way nobody planned for."""
        raise RuntimeError("the disk is full")

    monkeypatch.setattr(loop, "_forecast_stage", broken)
    run_single_tick(deps, beat=1)
    _let_it_answer(ai)

    with pytest.raises(RuntimeError, match="the disk is full"):
        run_single_tick(deps, beat=2)
    assert not deps.desk.busy


def test_a_quick_answer_still_waits_for_the_next_beat(
    tmp_path: Path, ai: _SlowAi
) -> None:
    """Because this beat has already read its prices."""
    ai.may_answer.set()
    deps = _wire(tmp_path, ai)

    asked = run_single_tick(deps, beat=1)
    _let_it_answer(ai)

    assert asked.forecast_ids == ()
    assert deps.desk.busy
    assert len(run_single_tick(deps, beat=2).forecast_ids) == 1


def test_a_desk_whose_thread_was_told_to_exit_is_free_again(tmp_path: Path) -> None:
    """Without an answer it would stay busy, and nothing would be asked again."""
    desk = BackgroundDesk(lambda: SqliteLedgerStore(tmp_path / "ledger.db"))
    question = Question("KXFED-27MAR", 5_000, datetime(2024, 12, 10, tzinfo=UTC))

    def leave(_store: SqliteLedgerStore | None) -> None:
        raise SystemExit

    desk.ask(question, leave)
    for thread in threading.enumerate():
        if thread.name == "forecast":
            thread.join(timeout=30)
    answer = desk.collect()

    assert answer is not None
    assert isinstance(answer.error, SystemExit)
    assert not desk.busy

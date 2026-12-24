"""A NO bet runs from the AI's answer to the payout just as a YES bet does (#668).

Driven through the real paper tick on the savings story's recordings, with the
prices and the AI's answer changed to suit each case.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
from typing import TYPE_CHECKING

import pytest

from tests.savings_story import FIRST_MARKET, STORY_BOOKS, StoryClock, build_story
from windbreak.connector.account_history import ACCOUNT_HISTORY_FILENAME
from windbreak.forecast.cassettes import Completion
from windbreak.riskkernel.modes import Mode
from windbreak.scheduler.loop import run_single_tick

if TYPE_CHECKING:
    from pathlib import Path

    from windbreak.forecast.cassettes import LlmRequest
    from windbreak.scheduler.loop import PaperTickDeps


class _Opinion:
    """An AI that answers every question with the chance it was last given.

    Attributes:
        ppm: The chance of YES, in ppm.
    """

    def __init__(self, ppm: int) -> None:
        """Start with one opinion."""
        self.ppm = ppm

    def complete(self, request: LlmRequest) -> Completion:
        """Answer with that chance, whatever was asked."""
        del request
        vote = {
            "probability_ppm": self.ppm,
            "rationale_summary": "The evidence points one way.",
            "abstain": False,
        }
        return Completion(text=json.dumps(vote))


def _story(
    tmp_path: Path,
    clock: StoryClock,
    opinion: _Opinion,
    *,
    bid: int,
    ask: int,
    result: str | None,
) -> PaperTickDeps:
    """Wire the story with one price in every market and one ending."""
    books = tmp_path / "books"
    shutil.copytree(STORY_BOOKS, books)
    prices = books / "sessions.json"
    sessions = json.loads(prices.read_text(encoding="utf-8"))
    for step in (step for steps in sessions.values() for step in steps):
        step["book"]["yes_bids"][0]["price"] = bid
        step["book"]["yes_asks"][0]["price"] = ask
    prices.write_text(json.dumps(sessions), encoding="utf-8")
    path = books / ACCOUNT_HISTORY_FILENAME
    history = json.loads(path.read_text(encoding="utf-8"))
    if result is None:
        history["results"] = []
    else:
        history["results"][0]["result"] = result
    path.write_text(json.dumps(history), encoding="utf-8")
    deps = build_story(tmp_path, clock, books=books)
    return dataclasses.replace(deps, transport=opinion)


def _reasons(deps: PaperTickDeps) -> list[list[str]]:
    """Return why each decision went the way it did, oldest first."""
    return [
        json.loads(record.payload_json)["data"]["reasons"]
        for record in deps.store.read_all()
        if record.event_type == "SelectorDecisionRecorded"
    ]


@pytest.mark.parametrize("wins", [True, False])
def test_a_no_bet_is_the_mirror_image_of_a_yes_bet(
    tmp_path: Path, *, wins: bool
) -> None:
    """The same money is spent and paid at every beat, win or lose."""
    runs = []
    for side, chance, bid, ask in (
        ("yes", 990_000, 990, 1_000),
        ("no", 10_000, 9_000, 9_010),
    ):
        folder = tmp_path / side
        folder.mkdir()
        clock = StoryClock()
        result = side if wins else {"yes": "no", "no": "yes"}[side]
        deps = _story(folder, clock, _Opinion(chance), bid=bid, ask=ask, result=result)
        beats = [run_single_tick(deps, beat=1), run_single_tick(deps, beat=2)]
        [bet] = deps.exchange.get_positions()
        clock.now += 1
        beats.append(run_single_tick(deps, beat=3))

        assert (bet.ticker, bet.quantity.value > 0) == (FIRST_MARKET, side == "yes")
        assert deps.kernel.mode is Mode.PAPER
        runs.append([(beat.filled_centis, beat.equity_micros) for beat in beats])

    assert runs[0] == runs[1]
    assert runs[0][1][0] > 0


@pytest.mark.usefixtures("forecast_every_beat")
def test_a_change_of_mind_does_not_buy_the_other_side(tmp_path: Path) -> None:
    """The bet stands, the reason is on record, and the run goes on.

    The size limits are raised so that they aren't what refuses the second bet.
    """
    opinion = _Opinion(990_000)
    deps = _story(tmp_path, StoryClock(), opinion, bid=4_900, ask=5_000, result=None)
    roomy = dataclasses.replace(
        deps.config.risk, max_pos_market_pct_ppm=500_000, max_pos_event_pct_ppm=500_000
    )
    deps = dataclasses.replace(
        deps, config=dataclasses.replace(deps.config, risk=roomy)
    )
    run_single_tick(deps, beat=1)
    assert run_single_tick(deps, beat=2).filled_centis > 0
    held = deps.exchange.get_positions()

    opinion.ppm = 10_000
    changed = run_single_tick(deps, beat=3)

    assert changed.intent_count == 0
    assert _reasons(deps)[-1][-1] == "fail:one_side_only: holding=yes wanted=no"
    assert deps.exchange.get_positions() == held
    assert deps.kernel.mode is Mode.PAPER

"""What clears by itself, and what waits for the owner (issue #673).

Each outage is put in front of the real paper loop for a beat or more, and then
taken away. Nobody helps, and the bot has to bet again. The three stops that are
the owner's have to stay, whatever else happens.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

import pytest

from tests.savings_story import (
    PAYDAY_MICROS,
    STORY_BOOKS,
    StoryClock,
    build_story,
)
from windbreak.alerts.dispatch import AlertDispatcher, LoggingLedgerWriter
from windbreak.config import SavingsConfig
from windbreak.connector.paper import PaperExchange
from windbreak.connector.resilience import ConnectorHaltError
from windbreak.forecast.providers.base import ProviderTimeoutError
from windbreak.main import MODE_TICK_FAILED, BeatReport, BeatSupervisor
from windbreak.numeric import MoneyMicros
from windbreak.riskkernel.kill import KILL_FILENAME, REARM_FILENAME, KillTrigger
from windbreak.riskkernel.modes import Mode
from windbreak.scheduler.loop import _stop_if_halted, run_single_tick

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from windbreak.forecast.cassettes import Completion, LlmRequest
    from windbreak.scheduler.loop import PaperTickDeps, TickOutcome

#: Every read the loop makes of a live venue.
LIVE_READS: Final = (
    "get_market",
    "get_order_book",
    "get_exchange_status",
    "get_exchange_time",
    "get_fee_model",
    "get_market_results",
)

#: The savings plan that gives the account its first $100.
PLAN: Final = SavingsConfig(
    first_payday="2027-01-08", pretend_pocket_micros=PAYDAY_MICROS
)


class _Venue:
    """A live venue on the story's prices, whose reads can be cut off."""

    def __init__(self, clock: StoryClock) -> None:
        """Offer the recorded market with everything readable."""
        self._clock = clock
        self.down: set[str] = set()
        self.status = "open"

    def _as_of_now(self) -> PaperExchange:
        """Return the recording as if it were made this second."""
        now = datetime.fromtimestamp(self._clock.now, UTC)
        return PaperExchange.from_fixture_dir(
            STORY_BOOKS, clock=lambda: now, replay_anchor=now
        )

    def __getattr__(self, name: str) -> Any:
        """Return the recorded venue's own read, or one that fails."""
        if name in self.down:
            return self._refuse
        if name == "get_market_results":
            return lambda tickers: ()
        return getattr(self._as_of_now(), name)

    def _refuse(self, *_: object) -> None:
        """Fail the way a dropped connection does."""
        raise ConnectorHaltError("the connection was reset")

    def get_exchange_status(self) -> Any:
        """Return the recorded status, or the one set by the test."""
        if "get_exchange_status" in self.down:
            self._refuse()
        status = self._as_of_now().get_exchange_status()
        return dataclasses.replace(status, status=self.status)


def _rows(deps: PaperTickDeps, event_type: str) -> list[dict[str, Any]]:
    """Return every row of one type, oldest first."""
    return [
        json.loads(record.payload_json)["data"]
        for record in deps.store.read_all()
        if record.event_type == event_type
    ]


def _beat(deps: PaperTickDeps, seq: int) -> TickOutcome | None:
    """Run one beat under the supervisor the real program uses.

    Returns:
        What the beat did, or ``None`` if it failed and was survived.
    """
    outcomes: list[TickOutcome] = []

    def on_beat(beat: int) -> BeatReport:
        """Run the tick and report it."""
        outcomes.append(run_single_tick(deps, beat=beat))
        return BeatReport(mode=deps.kernel.mode.name)

    supervisor = BeatSupervisor(
        component="scheduler",
        dispatcher=AlertDispatcher(sinks=[], ledger_writer=LoggingLedgerWriter()),
    )
    mode = supervisor.observe(seq, on_beat)
    assert (mode == MODE_TICK_FAILED) == (not outcomes)
    return outcomes[0] if outcomes else None


@pytest.mark.parametrize("read", LIVE_READS)
def test_a_dropped_connection_costs_only_the_beats_it_lasts(
    tmp_path: Path, read: str
) -> None:
    """Whatever read fails, no bet is placed, and the next good beat places one."""
    clock = StoryClock()
    venue = _Venue(clock)
    deps = build_story(tmp_path, clock, market_data=venue, savings=PLAN)
    venue.down = {read}
    for beat in (1, 2):
        during = _beat(deps, beat)
        assert during is None or during.filled_centis == 0
        clock.now += 1

    venue.down = set()
    after = _beat(deps, 3)

    assert after is not None
    assert after.filled_centis > 0
    assert deps.kernel.mode is Mode.PAPER


def test_an_account_that_can_t_be_read_refuses_every_bet_until_it_can(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It used to stop the program for good. Now it's recorded, told once, and over."""
    clock = StoryClock()
    deps = build_story(tmp_path, clock)

    def refuse() -> None:
        """Fail the way a dropped connection does."""
        raise ConnectorHaltError("the connection was reset")

    said: list[str] = []
    dispatcher = deps.kernel._verifier._dispatcher
    monkeypatch.setattr(dispatcher, "dispatch", lambda kind, text: said.append(text))
    with monkeypatch.context() as cut:
        cut.setattr(deps.exchange, "get_balance_semantics", refuse)
        for beat in (1, 2):
            outcome = run_single_tick(deps, beat=beat)
            assert outcome.filled_centis == 0
            assert not outcome.kernel_halted
            clock.now += 1
    after = run_single_tick(deps, beat=3)

    assert after.filled_centis > 0
    assert deps.kernel.mode is Mode.PAPER
    assert len(_rows(deps, "VerificationUnreadable")) == 2
    assert _rows(deps, "VerificationMismatch") == []
    assert len(said) == 1
    assert "The account can't be read" in said[0]
    assert "the connection was reset" in said[0]


@pytest.mark.parametrize("status", ["paused", "closed"])
def test_a_pause_at_the_exchange_ends_when_the_exchange_says_so(
    tmp_path: Path, status: str
) -> None:
    """The bets it refused are placed on the first beat after it."""
    clock = StoryClock()
    venue = _Venue(clock)
    deps = build_story(tmp_path, clock, market_data=venue, savings=PLAN)
    venue.status = status
    for beat in (1, 2):
        during = run_single_tick(deps, beat=beat)
        assert during.filled_centis == 0
        clock.now += 1

    venue.status = "open"
    after = run_single_tick(deps, beat=3)

    assert after.filled_centis > 0
    assert deps.kernel.mode is Mode.PAPER


class _AiDown:
    """An AI provider that never answers."""

    def complete(self, request: LlmRequest) -> Completion:
        """Time out."""
        del request
        raise ProviderTimeoutError


def test_an_ai_outage_ends_when_the_ai_answers_again(tmp_path: Path) -> None:
    """No forecast and no bet while it lasts. An hour later it asks again."""
    clock = StoryClock()
    deps = build_story(tmp_path, clock, market_data=_Venue(clock), savings=PLAN)
    down = dataclasses.replace(deps, transport=_AiDown())

    during = run_single_tick(down, beat=1)
    clock.now += 60
    waiting = run_single_tick(deps, beat=2)
    clock.now += 3_600
    after = run_single_tick(deps, beat=3)

    assert _rows(deps, "ForecastCreated")[0]["abstention_reason"] == (
        "provider_unavailable"
    )
    assert (during.filled_centis, waiting.filled_centis) == (0, 0)
    assert waiting.forecast_ids == ()
    assert len(after.forecast_ids) == 1
    assert after.filled_centis > 0
    assert deps.kernel.mode is Mode.PAPER


def _press_the_off_switch(deps: PaperTickDeps, state_dir: Path) -> None:
    """Leave the file ``windbreak kill`` leaves."""
    del deps
    state_dir.mkdir(exist_ok=True)
    (state_dir / KILL_FILENAME).write_text("", encoding="utf-8")


def _lose_half_the_pocket(deps: PaperTickDeps, state_dir: Path) -> None:
    """Engage the pocket's stop. test_the_pocket.py loses the money for real."""
    del state_dir
    deps.kernel.engage_kill(KillTrigger.POCKET_STOP)


def _move_money(deps: PaperTickDeps, state_dir: Path) -> None:
    """Take a dollar out of the account with nothing to show for it."""
    del state_dir
    opening = deps.exchange.balances
    deps.exchange.balances = dataclasses.replace(
        opening, available=MoneyMicros(opening.available.value - 1_000_000)
    )


@pytest.mark.parametrize(
    ("stop", "trigger"),
    [
        (_press_the_off_switch, "KILL_FILE"),
        (_lose_half_the_pocket, "POCKET_STOP"),
        (_move_money, "AUTO_RECONCILIATION"),
    ],
)
def test_the_owner_s_stops_wait_for_the_owner(
    tmp_path: Path, stop: Callable[[PaperTickDeps, Path], None], trigger: str
) -> None:
    """Not a beat, a good reading, an outage or a restart lifts one."""
    clock = StoryClock()
    state_dir = tmp_path / "state"
    deps = build_story(tmp_path, clock)
    run_single_tick(deps, beat=1)
    stop(deps, state_dir)

    for beat in range(2, 5):
        clock.now += 1
        assert run_single_tick(deps, beat=beat).filled_centis == 0
        assert deps.kernel.mode is Mode.KILLED
    (state_dir / KILL_FILENAME).unlink(missing_ok=True)
    for beat in range(5, 8):
        clock.now += 1
        deps = build_story(tmp_path, clock)
        assert run_single_tick(deps, beat=beat).filled_centis == 0
        assert deps.kernel.mode is Mode.KILLED

    assert [row["trigger"] for row in _rows(deps, "KillEngaged")] == [trigger]


@pytest.mark.parametrize("halted", [True, False])
def test_a_halted_gateway_stops_the_bot_for_the_owner(
    tmp_path: Path, halted: bool
) -> None:
    """An order nobody can explain is the owner's, like money nobody can explain."""
    deps = build_story(tmp_path, StoryClock())
    if halted:
        deps.gateway.mark_halted()

    _stop_if_halted(deps.kernel, deps.gateway)
    _stop_if_halted(deps.kernel, deps.gateway)

    triggers = [row["trigger"] for row in _rows(deps, "KillEngaged")]
    assert triggers == (["AUTO_RECONCILIATION"] if halted else [])
    assert deps.kernel.mode is (Mode.KILLED if halted else Mode.PAPER)


def test_the_owner_can_lift_a_stop_for_unexplained_money(tmp_path: Path) -> None:
    """The mismatch is still there until the restart, and doesn't stop it again."""
    clock = StoryClock()
    deps = build_story(tmp_path, clock)
    run_single_tick(deps, beat=1)
    _move_money(deps, tmp_path)
    run_single_tick(deps, beat=2)
    assert deps.kernel.mode is Mode.KILLED

    (tmp_path / "state" / KILL_FILENAME).unlink(missing_ok=True)
    phrase = "RE-ARM KILL 1: I ACCEPT FULL RESPONSIBILITY"
    (tmp_path / "state" / REARM_FILENAME).write_text(phrase, encoding="utf-8")
    run_single_tick(deps, beat=3)
    run_single_tick(deps, beat=4)
    restarted = build_story(tmp_path, clock)
    run_single_tick(restarted, beat=5)

    assert len(_rows(restarted, "KillEngaged")) == 1
    assert restarted.kernel.mode is Mode.PAPER

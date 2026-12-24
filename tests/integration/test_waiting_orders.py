"""An order that doesn't fill is cancelled at its limits (issue #741)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.kalshi_catalog import Listing
from tests.live_story import LiveVenue, build_live, rows
from tests.savings_story import StoryClock
from windbreak.config.schema import RiskConfig
from windbreak.riskkernel.kill import KillTrigger
from windbreak.riskkernel.modes import Mode
from windbreak.scheduler.loop import run_single_tick

if TYPE_CHECKING:
    from pathlib import Path

    from windbreak.connector.models import OpenOrder
    from windbreak.scheduler.loop import PaperTickDeps

#: The longest an order may wait, by the shipped settings.
_LIMIT_SECONDS = RiskConfig().resting_order_ttl_seconds


def _book(bid: int, ask: int) -> dict[str, Any]:
    """Return a book with plenty at one YES bid and one YES ask, in cents."""
    return {
        "orderbook_fp": {
            "yes_dollars": [[f"0.{bid:02d}00", "100000.00"]],
            "no_dollars": [[f"0.{100 - ask:02d}00", "100000.00"]],
        }
    }


class _Waiting:
    """A live paper run with part of its first bet still waiting to fill."""

    def __init__(self, tmp_path: Path, *, bid: int, ask: int) -> None:
        """Place the first bet, with only a little of it filled.

        Args:
            tmp_path: The test's own folder.
            bid: The best YES bid, in cents.
            ask: The best YES ask, in cents.
        """
        self.clock = StoryClock()
        self.venue = LiveVenue(Listing("A", contracts=30_000, book=_book(bid, ask)))
        self.deps: PaperTickDeps = build_live(tmp_path, self.clock, self.venue)
        self._beat = 0
        as_shown = self.deps.exchange.max_participation_ppm
        self.deps.exchange.max_participation_ppm = as_shown // 1_000
        while not self.deps.exchange.get_open_orders():
            self.beat(after=5)
        self.deps.exchange.max_participation_ppm = as_shown
        [self.order] = self.deps.exchange.get_open_orders()

    def beat(self, *, after: int) -> tuple[OpenOrder, ...]:
        """Run a beat some seconds on, and return what is still waiting."""
        self.clock.now += after
        self._beat += 1
        assert self._beat < 10
        run_single_tick(self.deps, beat=self._beat)
        return self.deps.exchange.get_open_orders()

    def cancelled(self) -> list[str]:
        """Return every order the books say was cancelled."""
        found = rows(self.deps, "RestingOrderCancelled")
        return [row["venue_order_id"] for row in found]

    def assert_nothing_stopped(self) -> None:
        """Every check of the books passed, and betting is still allowed."""
        assert rows(self.deps, "VerificationMismatch") == []
        assert rows(self.deps, "ReconciliationHalted") == []
        assert self.deps.kernel.mode is Mode.PAPER
        assert self.deps.gateway.accepting_approvals


def test_an_order_that_has_waited_its_time_is_cancelled(tmp_path: Path) -> None:
    """Not a second early, and the money it held back is free again."""
    run = _Waiting(tmp_path, bid=8, ask=10)

    exchange = run.deps.exchange
    held_back = exchange.resting_collateral_micros(run.order)

    assert run.order in run.beat(after=_LIMIT_SECONDS - 1)
    before = exchange.get_balances().available
    assert run.order not in run.beat(after=1)

    assert exchange.get_balances().available == before + held_back
    assert run.cancelled() == [run.order.id]
    run.assert_nothing_stopped()


def test_a_wide_market_that_has_not_moved_leaves_the_order_waiting(
    tmp_path: Path,
) -> None:
    """Waiting far above the best bid isn't a move. The bid moving is."""
    run = _Waiting(tmp_path, bid=2, ask=10)

    assert run.order in run.beat(after=5)

    assert rows(run.deps, "MarketFreeze") == []


@pytest.mark.parametrize(("bid", "still_waiting"), [(6, True), (5, False), (11, False)])
def test_an_order_goes_when_its_market_moves_past_the_limit(
    tmp_path: Path, bid: int, still_waiting: bool
) -> None:
    """Two ticks either way is allowed, and three is not."""
    run = _Waiting(tmp_path, bid=8, ask=10)

    run.venue.replace("A", book=_book(bid, bid + 2))

    assert (run.order in run.beat(after=5)) is still_waiting
    assert run.cancelled() == ([] if still_waiting else [run.order.id])
    run.assert_nothing_stopped()


def test_after_the_off_switch_there_is_nothing_to_look_for(tmp_path: Path) -> None:
    """The switch cancelled the order. Later beats don't read that as a fault."""
    run = _Waiting(tmp_path, bid=8, ask=10)
    run.deps.kernel.engage_kill(KillTrigger.CLI)

    run.beat(after=_LIMIT_SECONDS)
    run.beat(after=5)

    assert run.cancelled() == [run.order.id]
    assert rows(run.deps, "ReconciliationHalted") == []
    assert len(rows(run.deps, "KillEngaged")) == 1


def test_a_restart_remembers_that_it_was_cancelled(tmp_path: Path) -> None:
    """It isn't cancelled a second time, and the books still match."""
    run = _Waiting(tmp_path, bid=8, ask=10)
    run.beat(after=_LIMIT_SECONDS)
    waiting = {order.id for order in run.deps.exchange.get_open_orders()}

    run.deps = build_live(tmp_path, run.clock, run.venue)
    run.beat(after=5)

    assert run.cancelled().count(run.order.id) == 1
    assert run.order.id not in waiting
    run.assert_nothing_stopped()

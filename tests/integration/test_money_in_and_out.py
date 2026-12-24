"""Money coming and going is normal; money nothing explains isn't (issue #663).

Driven through the real paper tick on the savings story's recordings, with the
account's own history changed to suit each case.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
from typing import TYPE_CHECKING

import pytest

from tests.savings_story import PAYDAY_MICROS, STORY_BOOKS, StoryClock, build_story
from windbreak.connector.account_history import ACCOUNT_HISTORY_FILENAME
from windbreak.numeric import MoneyMicros
from windbreak.riskkernel.modes import Mode
from windbreak.scheduler.loop import (
    _read_pocket,
    net_paid_in_micros,
    read_realized_loss_today_micros,
    run_single_tick,
)

if TYPE_CHECKING:
    from pathlib import Path

    from windbreak.scheduler.loop import PaperTickDeps

#: The recording's first instant, and the two seconds after it.
START = "2025-01-01T00:00:00.000000Z"
ONE_SECOND_IN = "2025-01-01T00:00:01.000000Z"
TWO_SECONDS_IN = "2025-01-01T00:00:02.000000Z"


def _movement(name: str, kind: str, amount: int, at: str) -> dict[str, object]:
    """Build one recorded movement."""
    return {"id": name, "kind": kind, "amount": amount, "at": at}


def _story_with(
    tmp_path: Path, clock: StoryClock, *movements: dict[str, object]
) -> PaperTickDeps:
    """Wire the story with only these movements, and nothing settling."""
    books = tmp_path / "books"
    shutil.copytree(STORY_BOOKS, books)
    (books / ACCOUNT_HISTORY_FILENAME).write_text(
        json.dumps({"cash": list(movements), "results": []}), encoding="utf-8"
    )
    return build_story(tmp_path, clock, books=books)


def _payloads(deps: PaperTickDeps, event_type: str) -> list[dict[str, object]]:
    """Return every ledgered payload of one kind, oldest first."""
    return [
        json.loads(record.payload_json)["data"]
        for record in deps.store.read_all()
        if record.event_type == event_type
    ]


def test_a_payday_later_in_the_day_can_be_bet_on_the_next_tick(tmp_path: Path) -> None:
    """A day that started at $0 doesn't keep a payday waiting until tomorrow."""
    clock = StoryClock()
    payday = _movement("payday-1", "deposit", PAYDAY_MICROS, ONE_SECOND_IN)
    deps = _story_with(tmp_path, clock, payday)

    empty = run_single_tick(deps, beat=1)
    assert (empty.equity_micros, empty.filled_centis) == (0, 0)

    clock.now += 1
    paid = run_single_tick(deps, beat=2)

    assert paid.filled_centis > 0
    assert deps.kernel.mode is Mode.PAPER


@pytest.mark.parametrize(
    ("kind", "amount"),
    [("deposit", PAYDAY_MICROS), ("transfer", -60_000_000), ("interest", 300_000)],
)
def test_every_kind_of_movement_is_booked_and_the_run_goes_on(
    tmp_path: Path, kind: str, amount: int
) -> None:
    """The books follow the money, in or out, and nothing stops."""
    clock = StoryClock()
    deps = _story_with(
        tmp_path,
        clock,
        _movement("payday-1", "deposit", PAYDAY_MICROS, START),
        _movement("second", kind, amount, ONE_SECOND_IN),
    )
    run_single_tick(deps, beat=1)
    clock.now += 1

    outcome = run_single_tick(deps, beat=2)

    assert not outcome.kernel_halted
    assert _payloads(deps, "VerificationMismatch") == []
    booked = _payloads(deps, "CashMovementAccounted")[-1]
    assert booked.pop("happened_at")
    assert booked == {
        "movement_id": "second",
        "kind": kind,
        "cash_delta_micros": amount,
    }


def test_moving_money_out_is_not_a_loss(tmp_path: Path) -> None:
    """Taking out more than half the account doesn't stop the bot."""
    clock = StoryClock()
    deps = _story_with(
        tmp_path,
        clock,
        _movement("payday-1", "deposit", PAYDAY_MICROS, START),
        _movement("out", "transfer", -60_000_000, ONE_SECOND_IN),
    )
    run_single_tick(deps, beat=1)
    clock.now += 1

    moved = run_single_tick(deps, beat=2)
    decided = len(_payloads(deps, "SelectorDecisionRecorded"))
    run_single_tick(deps, beat=3)

    assert len(_payloads(deps, "SelectorDecisionRecorded")) == decided + 1
    assert deps.kernel.mode is Mode.PAPER
    assert moved.equity_micros < PAYDAY_MICROS // 2


def test_a_payday_doesn_t_hide_a_loss(tmp_path: Path) -> None:
    """Money lost before a payday still counts as lost after it."""
    clock = StoryClock()
    deps = _story_with(
        tmp_path,
        clock,
        _movement("payday-1", "deposit", PAYDAY_MICROS, START),
        _movement("payday-2", "deposit", PAYDAY_MICROS, TWO_SECONDS_IN),
    )
    opened = run_single_tick(deps, beat=1)
    clock.now += 1
    run_single_tick(deps, beat=2)
    clock.now += 1
    after_payday = run_single_tick(deps, beat=3)
    lost = 2 * PAYDAY_MICROS - after_payday.equity_micros
    assert lost > 0

    pocket = _read_pocket(deps)
    loss = read_realized_loss_today_micros(deps.store, now_epoch_s=clock.now)

    assert pocket is not None
    assert loss is not None
    assert pocket.base.value - pocket.value.value == lost
    assert loss.value == opened.equity_micros + PAYDAY_MICROS - (
        after_payday.equity_micros
    )


def test_interest_is_a_gain_and_not_money_paid_in(tmp_path: Path) -> None:
    """Only what the owner moved counts as paid in."""
    clock = StoryClock()
    deps = _story_with(
        tmp_path,
        clock,
        _movement("payday-1", "deposit", PAYDAY_MICROS, START),
        _movement("out", "transfer", -10_000_000, START),
        _movement("interest", "interest", 300_000, START),
    )
    deps.exchange.catch_up()

    paid_in = net_paid_in_micros(deps.exchange.get_cash_movements())

    assert paid_in == PAYDAY_MICROS - 10_000_000


def test_money_nothing_explains_stops_new_bets_and_says_so(tmp_path: Path) -> None:
    """$100 that turns up with no entry is a problem, not a payday."""
    clock = StoryClock()
    payday = _movement("payday-1", "deposit", PAYDAY_MICROS, START)
    deps = _story_with(tmp_path, clock, payday)
    run_single_tick(deps, beat=1)
    opening = deps.exchange.balances
    deps.exchange.balances = dataclasses.replace(
        opening, available=MoneyMicros(opening.available.value + PAYDAY_MICROS)
    )

    halted = run_single_tick(deps, beat=2)
    assert deps.kernel.mode is Mode.KILLED
    after = run_single_tick(deps, beat=3)

    assert deps.kernel.mode is Mode.KILLED
    assert (halted.filled_centis, after.filled_centis) == (0, 0)
    assert len(_payloads(deps, "FillAccounted")) == 1

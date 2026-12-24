"""A restart changes nothing about the paper account (issue #673)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Final

import pytest

from tests.savings_story import (
    FIRST_MARKET,
    PAYDAY_MICROS,
    StoryClock,
    build_story,
)
from windbreak.config import SavingsConfig
from windbreak.connector.paper import PaperOrderIntent
from windbreak.ledger.events import FillAccounted, WarChestAccounted
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.numeric import ContractCentis, PricePips
from windbreak.riskkernel.modes import Mode
from windbreak.scheduler.loop import run_single_tick

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from windbreak.ledger.events import Event
    from windbreak.scheduler.loop import PaperTickDeps

#: The label the paper loop puts on its own rows.
OWN: Final = "scheduler"


def _rows(deps: PaperTickDeps, event_type: str) -> list[dict[str, Any]]:
    """Return every row of one type, oldest first."""
    return [
        json.loads(record.payload_json)["data"]
        for record in deps.store.read_all()
        if record.event_type == event_type
    ]


def _account(deps: PaperTickDeps) -> dict[str, object]:
    """Return everything the account says about itself."""
    balances = deps.exchange.get_balances()
    return {
        "total": balances.total.value,
        "available": balances.available.value,
        "positions": deps.exchange.get_positions(),
        "waiting": deps.exchange.get_open_orders(),
        "bets": tuple(deps.exchange._fills),
        "paydays": tuple(deps.exchange.get_cash_movements()),
        "payouts": tuple(deps.exchange.get_settlements()),
    }


def _tell(tmp_path: Path, restart_before: frozenset[int]) -> PaperTickDeps:
    """Run the story's three beats, restarting the program before some of them."""
    clock = StoryClock()
    deps = build_story(tmp_path, clock)
    for beat in (1, 2, 3):
        if beat in restart_before:
            deps = build_story(tmp_path, clock)
        if beat > 1:
            clock.now += 1
        run_single_tick(deps, beat=beat)
    return deps


@pytest.mark.parametrize("restart_before", [{2}, {3}, {2, 3}])
def test_the_story_comes_out_the_same_with_a_restart_in_it(
    tmp_path: Path, restart_before: set[int]
) -> None:
    """The bets, the payday and the payout are all still there afterwards."""
    for name in ("straight", "restarted"):
        (tmp_path / name).mkdir()
    straight = _tell(tmp_path / "straight", frozenset())

    restarted = _tell(tmp_path / "restarted", frozenset(restart_before))

    assert _account(restarted) == _account(straight)
    assert _rows(restarted, "EquitySampled") == _rows(straight, "EquitySampled")
    for event_type in (
        "FillAccounted",
        "CashMovementAccounted",
        "SettlementAccounted",
    ):
        assert _rows(restarted, event_type) == _rows(straight, event_type)
    assert _rows(restarted, "VerificationMismatch") == []
    assert restarted.kernel.mode is Mode.PAPER


def test_a_bet_made_just_before_the_program_stopped_is_kept(tmp_path: Path) -> None:
    """It's on the books before the beat is over."""
    clock = StoryClock()
    before = build_story(tmp_path, clock)
    placed = run_single_tick(before, beat=1)

    after = build_story(tmp_path, clock)

    assert placed.filled_centis > 0
    [position] = after.exchange.get_positions()
    assert (position.ticker, position.quantity.value) == (
        FIRST_MARKET,
        placed.filled_centis,
    )


class _CutOffError(BaseException):
    """The program died here. Not an ``Exception``, so nothing recovers from it."""


@pytest.mark.parametrize("beats_before", [0, 1])
def test_a_program_cut_off_anywhere_in_a_beat_carries_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, beats_before: int
) -> None:
    """Stopped after any row, it restarts with no false stop and no repeated order."""
    append = SqliteLedgerStore.append
    rows_in_the_beat = 0
    finished = False
    while not finished:
        run = tmp_path / str(rows_in_the_beat)
        run.mkdir()
        clock = StoryClock()
        deps = build_story(run, clock)
        for beat in range(1, beats_before + 1):
            run_single_tick(deps, beat=beat)
            clock.now += 1
        left = iter(range(rows_in_the_beat))

        def append_until_cut_off(
            store: SqliteLedgerStore, event: Event, left: Iterator[int] = left
        ) -> int:
            """Write a row, or die when the last one allowed has been written."""
            if next(left, None) is None:
                raise _CutOffError
            return append(store, event)

        with monkeypatch.context() as cut:
            cut.setattr(SqliteLedgerStore, "append", append_until_cut_off)
            try:
                run_single_tick(deps, beat=beats_before + 1)
                finished = True
            except _CutOffError:
                rows_in_the_beat += 1

        deps = build_story(run, clock)
        for beat in (1, 2, 3):
            clock.now += 1
            run_single_tick(deps, beat=beat)
        assert deps.kernel.mode is Mode.PAPER
        assert _rows(deps, "VerificationMismatch") == []
        placed = [row["intent_id"] for row in _rows(deps, "ReservationCreated")]
        assert len(placed) == len(set(placed))
    assert rows_in_the_beat > 20


def test_an_order_still_waiting_is_cancelled_and_its_money_is_free(
    tmp_path: Path,
) -> None:
    """The money it held back is explained, so nothing stops."""
    clock = StoryClock()
    deps = build_story(tmp_path, clock)
    run_single_tick(deps, beat=1)
    free = deps.exchange.get_balances().available
    deps.exchange.place_order(
        PaperOrderIntent(
            ticker=FIRST_MARKET,
            side="yes",
            price=PricePips(100),
            quantity=ContractCentis(500),
        ),
        None,
    )
    deps.fill_bookkeeper.book_new()
    assert deps.exchange.get_balances().available != free

    restarted = build_story(tmp_path, clock)
    restarted.fill_bookkeeper.book_new()
    restarted.kernel.run_verification_cycle()

    assert restarted.exchange.get_open_orders() == ()
    assert restarted.exchange.get_balances().available == free
    assert len(_rows(restarted, "RestingOrderCancelled")) == 1
    assert restarted.kernel.mode is Mode.PAPER

    again = build_story(tmp_path, clock)
    again.fill_bookkeeper.book_new()
    again.kernel.run_verification_cycle()

    assert len(_rows(again, "RestingOrderCancelled")) == 1
    assert again.kernel.mode is Mode.PAPER


def test_a_move_to_the_pocket_that_never_arrived_is_delivered_once(
    tmp_path: Path,
) -> None:
    """The program can stop after the war chest paid and before the pocket got it."""
    clock = StoryClock()
    build_story(tmp_path, clock).store.close()
    store = SqliteLedgerStore(tmp_path / "ledger.db")
    for entry_id, kind, delta in (
        ("payday-1", "payday", PAYDAY_MICROS),
        ("to-pocket-1", "to_pocket", -PAYDAY_MICROS),
    ):
        store.append(
            WarChestAccounted(
                component=OWN,
                entry_id=entry_id,
                kind=kind,
                amount_delta_micros=delta,
                on="2027-01-08",
            )
        )
    store.close()

    for beat in (1, 2):
        deps = build_story(tmp_path, clock, savings=SavingsConfig())
        run_single_tick(deps, beat=beat)
        moved = [
            row
            for row in _rows(deps, "CashMovementAccounted")
            if row["movement_id"] == "to-pocket-1"
        ]
        assert [row["cash_delta_micros"] for row in moved] == [PAYDAY_MICROS]
        assert deps.kernel.mode is Mode.PAPER


def _booked_bet(component: str, **changes: object) -> FillAccounted:
    """Return a booked bet of 10 YES contracts at 40 cents."""
    fields: dict[str, Any] = {
        "fill_id": "paper-fill-1",
        "ticker": FIRST_MARKET,
        "cash_delta_micros": -4_200_000,
        "position_delta_centis": 1_000,
        "price_pips": 4_000,
        **changes,
    }
    return FillAccounted(component=component, **fields)


def test_another_program_s_rows_are_left_alone(tmp_path: Path) -> None:
    """A ledger can be shared, and its bets aren't this account's."""
    clock = StoryClock()
    build_story(tmp_path, clock).store.append(_booked_bet("someone-else"))

    deps = build_story(tmp_path, clock)

    assert deps.exchange.get_positions() == ()


def test_a_ledger_without_prices_is_refused(tmp_path: Path) -> None:
    """Guessing what a bet cost would put the account wrong for good."""
    clock = StoryClock()
    build_story(tmp_path, clock).store.append(_booked_bet(OWN, price_pips=0))

    with pytest.raises(ValueError, match="start again with a new ledger file"):
        build_story(tmp_path, clock)


def test_a_no_bet_comes_back_as_a_no_bet(tmp_path: Path) -> None:
    """The books keep one signed number, and its sign is the side."""
    clock = StoryClock()
    build_story(tmp_path, clock).store.append(
        _booked_bet(OWN, position_delta_centis=-1_000)
    )

    deps = build_story(tmp_path, clock)

    [position] = deps.exchange.get_positions()
    assert position.quantity.value == -1_000
    assert position.average_price.value == 6_000
    assert deps.exchange.get_balances().total.value == -4_200_000

"""The paper account carries on after a restart (issue #673)."""

from __future__ import annotations

import dataclasses
import json
import shutil
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, Literal

import pytest

from tests.savings_story import FIRST_MARKET, STORY_BOOKS
from windbreak.connector.account_history import (
    ACCOUNT_HISTORY_FILENAME,
    RecordedResult,
    settled_as,
)
from windbreak.connector.models import Fill, Settlement
from windbreak.connector.paper import PaperExchange, PaperOrderIntent
from windbreak.connector.past_account import PastAccount
from windbreak.numeric import ContractCentis, MoneyMicros, PricePips

if TYPE_CHECKING:
    from pathlib import Path

#: When the replay starts.
ANCHOR: Final = datetime(2027, 1, 8, tzinfo=UTC)

#: Ten YES contracts bought at 40 cents, and what they cost with the fee.
BET: Final = Fill(
    id="paper-fill-1",
    ticker=FIRST_MARKET,
    side="yes",
    price=PricePips(4_000),
    quantity=ContractCentis(1_000),
    ts=ANCHOR,
)
COST: Final = 4_200_000


def _payout(result: Literal["yes", "no", "void"], micros: int) -> Settlement:
    """Return the bet's first payout, as the books hold it."""
    return Settlement(
        id=f"paper-settlement-{FIRST_MARKET}-1",
        ticker=FIRST_MARKET,
        result=result,
        payout=MoneyMicros(micros),
        closed=ContractCentis(1_000),
        ts=ANCHOR,
    )


def _restored(
    tmp_path: Path,
    *settlements: Settlement,
    results: tuple[dict[str, object], ...] = (),
) -> PaperExchange:
    """Return a restarted account that had made the bet.

    Args:
        tmp_path: The test's own folder.
        *settlements: What the bet was paid before the restart.
        results: The answers the recording gives for the market, in order.

    Returns:
        The account, with every recorded answer already due.
    """
    books = tmp_path / "books"
    shutil.copytree(STORY_BOOKS, books)
    history = {
        "cash": [],
        "results": [
            {"ticker": FIRST_MARKET, "at": f"2025-01-01T00:00:0{n}Z", **result}
            for n, result in enumerate(results)
        ],
    }
    (books / ACCOUNT_HISTORY_FILENAME).write_text(json.dumps(history), encoding="utf-8")
    exchange = PaperExchange.from_fixture_dir(
        books, clock=lambda: ANCHOR + timedelta(minutes=1), replay_anchor=ANCHOR
    )
    exchange.restore(
        PastAccount(
            fills=(BET,),
            fill_cash_micros={BET.id: COST},
            settlements=settlements,
            last_fill_number=1,
        )
    )
    return exchange


def _cash(exchange: PaperExchange) -> int:
    """Return the account's cash, in micros."""
    return exchange.get_balances().total.value


def test_a_past_bet_keeps_the_fee_it_was_placed_at(tmp_path: Path) -> None:
    """A venue that changes its fees doesn't change what was already paid."""
    exchange = _restored(tmp_path)

    assert _cash(exchange) == -COST
    assert exchange.fill_cash_micros(BET) == MoneyMicros(COST)


def test_a_fee_change_leaves_every_open_bet_and_order_alone(tmp_path: Path) -> None:
    """The balance used to be worked out again with each new fee."""
    exchange = _restored(tmp_path)
    exchange.place_order(
        PaperOrderIntent(
            ticker=FIRST_MARKET,
            side="yes",
            price=PricePips(5_000),
            quantity=ContractCentis(1_000_000),
        ),
        None,
    )
    before = exchange.get_balances()
    assert len(exchange.get_fills(ANCHOR - timedelta(days=1))) > 1
    assert exchange.get_open_orders() != ()

    exchange.fee_models = {
        name: dataclasses.replace(fees, taker_fee_ppm=fees.taker_fee_ppm * 3)
        for name, fees in exchange.fee_models.items()
    }

    assert exchange.get_balances() == before


def test_the_next_bet_gets_the_next_number(tmp_path: Path) -> None:
    """Two bets with one id would be booked as one."""
    exchange = _restored(tmp_path)

    placed = exchange.place_order(
        PaperOrderIntent(
            ticker=FIRST_MARKET,
            side="yes",
            price=PricePips(9_900),
            quantity=ContractCentis(100),
        ),
        None,
    )

    assert placed.fills[0].id == "paper-fill-2"


def test_a_payout_already_booked_isn_t_paid_again(tmp_path: Path) -> None:
    """The recording says it again, and nothing moves."""
    exchange = _restored(
        tmp_path, _payout("yes", 10_000_000), results=({"result": "yes"},)
    )

    exchange.catch_up()

    assert _cash(exchange) == 10_000_000 - COST
    assert exchange.get_positions() == ()
    assert len(exchange.get_settlements()) == 1
    assert FIRST_MARKET not in {m.ticker for m in exchange.list_markets()}


@pytest.mark.parametrize(
    ("before", "results", "change"),
    [
        (("yes", 10_000_000), ({"result": "yes"}, {"result": "no"}), -10_000_000),
        (("no", 0), ({"result": "no"}, {"result": "yes"}), 10_000_000),
        (
            ("void", 4_700_000),
            ({"result": "void", "yes_pays": 4_700}, {"result": "no"}),
            -4_700_000,
        ),
        (
            ("yes", 10_000_000),
            ({"result": "yes"}, {"result": "void", "yes_pays": 4_700}),
            -5_300_000,
        ),
    ],
)
def test_a_correction_after_the_restart_moves_only_the_difference(
    tmp_path: Path,
    before: tuple[Literal["yes", "no", "void"], int],
    results: tuple[dict[str, object], ...],
    change: int,
) -> None:
    """The account still knows what was held and what it paid."""
    exchange = _restored(tmp_path, _payout(*before), results=results)

    exchange.catch_up()

    _, correction = exchange.get_settlements()
    assert correction.payout.value == change
    assert correction.closed == ContractCentis(0)
    assert correction.id == f"paper-settlement-{FIRST_MARKET}-2"


def test_a_correction_booked_before_the_restart_is_the_answer_that_stands(
    tmp_path: Path,
) -> None:
    """The recording's first answer isn't mistaken for news."""
    first = _payout("yes", 10_000_000)
    corrected = dataclasses.replace(
        first,
        id=f"paper-settlement-{FIRST_MARKET}-2",
        result="no",
        payout=MoneyMicros(-10_000_000),
        closed=ContractCentis(0),
    )
    exchange = _restored(
        tmp_path, first, corrected, results=({"result": "yes"}, {"result": "no"})
    )

    exchange.catch_up()

    assert _cash(exchange) == -COST
    assert len(exchange.get_settlements()) == 2


@pytest.mark.parametrize("paid", [4_700_000, 4_600_000])
def test_hearing_a_void_market_s_split_again(tmp_path: Path, paid: int) -> None:
    """The same split says nothing new. A different one is a correction."""
    exchange = _restored(tmp_path, _payout("void", paid))
    split: RecordedResult = settled_as(FIRST_MARKET, "void", ANCHOR, 4_700)

    exchange._apply(split)
    exchange._apply(split)

    changes = [s.payout.value for s in exchange.get_settlements()[1:]]
    assert changes == ([] if paid == 4_700_000 else [100_000])


def test_a_cancelled_order_is_reported_once(tmp_path: Path) -> None:
    """Cancelling an order that isn't there says nothing."""
    exchange = _restored(tmp_path)
    placed = exchange.place_order(
        PaperOrderIntent(
            ticker=FIRST_MARKET,
            side="yes",
            price=PricePips(100),
            quantity=ContractCentis(100),
        ),
        None,
    )
    assert placed.resting_order is not None

    for _ in range(2):
        exchange.cancel_order(placed.resting_order.id)

    assert exchange.get_cancelled_order_ids() == (placed.resting_order.id,)

"""The bot can bet either way on a market, and never both ways (issue #668)."""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.selector.entry_baseline import (
    baseline_forecast,
    baseline_inputs,
    baseline_order_book,
    baseline_positions,
)
from windbreak.connector.models import OrderBookLevel
from windbreak.numeric import ContractCentis, PricePips
from windbreak.selector import select

if TYPE_CHECKING:
    from windbreak.connector.models import OrderBookSnapshot
    from windbreak.forecast.records import ForecastRecord
    from windbreak.selector import SelectorInputs

PPM = 1_000_000
DOLLAR_PIPS = 10_000


def _levels(*levels: tuple[int, int]) -> tuple[OrderBookLevel, ...]:
    """Build one side of a book from ``(price, quantity)`` pairs."""
    return tuple(
        OrderBookLevel(price=PricePips(price), quantity=ContractCentis(quantity))
        for price, quantity in levels
    )


def _what_is_left(levels: tuple[OrderBookLevel, ...]) -> tuple[OrderBookLevel, ...]:
    """Price the same quantities at what each price leaves of the dollar."""
    return _levels(*((DOLLAR_PIPS - x.price.value, x.quantity.value) for x in levels))


def _sure_of(probability_ppm: int) -> ForecastRecord:
    """Build a forecast with a narrow range around one probability."""
    return baseline_forecast(
        probability_ppm=probability_ppm,
        ci_low_ppm=max(0, probability_ppm - 10_000),
        ci_high_ppm=min(PPM, probability_ppm + 10_000),
    )


def _priced(
    forecast: ForecastRecord, book: OrderBookSnapshot, **positions: object
) -> SelectorInputs:
    """Build the inputs for one forecast against one book."""
    return baseline_inputs(
        forecast=forecast,
        order_book=book,
        positions=baseline_positions(**positions),
    )


def _mirrored(inputs: SelectorInputs) -> SelectorInputs:
    """Ask the opposite question about the same market.

    "Will it rain?" at 30 cents is "will it stay dry?" at 70, and whoever would
    buy one at a price is offering the other at what's left of the dollar.
    """
    forecast, book = inputs.forecast, inputs.order_book
    return dataclasses.replace(
        inputs,
        forecast=dataclasses.replace(
            forecast,
            probability_ppm=PPM - forecast.probability_ppm,
            ci_low_ppm=PPM - forecast.ci_high_ppm,
            ci_high_ppm=PPM - forecast.ci_low_ppm,
        ),
        order_book=dataclasses.replace(
            book,
            yes_bids=_what_is_left(book.yes_asks),
            yes_asks=_what_is_left(book.yes_bids),
        ),
    )


@given(
    probability=st.integers(0, PPM),
    best_bid=st.integers(100, 9_700),
    spread=st.integers(1, 200),
    steps=st.lists(
        st.tuples(st.integers(1, 90), st.integers(1, 50_000)), min_size=1, max_size=4
    ),
)
def test_the_opposite_question_gets_the_opposite_bet(
    probability: int, best_bid: int, spread: int, steps: list[tuple[int, int]]
) -> None:
    """Same price, same size, same most it can cost, on the other side."""
    bids, asks, bid, ask = [], [], best_bid, best_bid + spread
    for step, quantity in steps:
        bids.append((max(1, bid), quantity))
        asks.append((min(9_999, ask), quantity + step))
        bid, ask = bid - step, ask + step
    book = baseline_order_book(yes_bids=_levels(*bids), yes_asks=_levels(*asks))
    inputs = _priced(_sure_of(probability), book)

    bet = select(inputs).intents
    opposite = select(_mirrored(inputs)).intents

    assert len(bet) == len(opposite)
    for one, other in zip(bet, opposite, strict=True):
        assert {one.outcome, other.outcome} == {"yes", "no"}
        for same in (
            "price",
            "size",
            "max_notional",
            "implied_probability",
            "action",
            "execution_style",
        ):
            assert getattr(one, same) == getattr(other, same)


def test_an_overpriced_market_is_bet_against() -> None:
    """At 80 cents with a 60% chance, NO costs 20 cents and should cost 40.

    The fee is worked out on the 20 cents NO costs, not on the 80 for YES.
    """
    book = baseline_order_book(
        yes_bids=_levels((8_000, 1_000_000)), yes_asks=_levels((8_100, 1_000_000))
    )

    decision = select(_priced(_sure_of(600_000), book))

    [bet] = decision.intents
    assert (bet.outcome, bet.action, bet.price) == ("no", "buy", PricePips(2_000))
    assert bet.implied_probability.value == 400_000
    contracts = bet.size.value // 100
    fee = bet.max_notional.value - 200_000 * contracts
    cents, left_over = divmod(fee, 10_000)
    assert left_over == 0
    assert (cents - 1) * 10_000 < 1_600 * contracts <= fee
    assert decision.reasons[0] == "side:no"


def test_a_fair_price_is_bet_on_neither_way() -> None:
    """Between what buyers offer and what sellers ask there's nothing to win."""
    book = baseline_order_book(
        yes_bids=_levels((4_900, 1_000_000)), yes_asks=_levels((5_100, 1_000_000))
    )

    assert select(_priced(_sure_of(500_000), book)).intents == ()


@pytest.mark.parametrize(
    ("probability", "wants", "holds"),
    [(900_000, "yes", "no"), (100_000, "no", "yes")],
)
def test_a_market_held_one_way_is_not_bet_the_other(
    probability: int, wants: str, holds: str
) -> None:
    """Holding both sides locks in a loss of the fees, so it says no and why."""
    book = baseline_order_book(
        yes_bids=_levels((4_900, 1_000_000)), yes_asks=_levels((5_100, 1_000_000))
    )
    forecast = _sure_of(probability)

    flat = select(_priced(forecast, book))
    more = select(_priced(forecast, book, held_side=wants))
    against = select(_priced(forecast, book, held_side=holds))

    assert [bet.outcome for bet in flat.intents] == [wants]
    assert more == flat
    assert against.intents == ()
    assert against.reasons[-1] == f"fail:one_side_only: holding={holds} wanted={wants}"

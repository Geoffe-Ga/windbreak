"""What the bot bets on a small pocket, as printed in docs/BET_SIZES.md (#671).

The tables in that page are worked out here and compared with it, so it can't
drift from what the bot does. To change them, run this file and paste what it
prints.
"""

from __future__ import annotations

import json
import re
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.selector.entry_baseline import (
    baseline_fee_model,
    baseline_forecast,
    baseline_inputs,
    baseline_order_book,
    baseline_positions,
    baseline_slippage_model,
)
from windbreak.config import RiskConfig
from windbreak.connector.fees import FeeModel
from windbreak.connector.models import OrderBookLevel
from windbreak.numeric import ContractCentis, MoneyMicros, PricePips
from windbreak.selector import select

if TYPE_CHECKING:
    from collections.abc import Callable

    from windbreak.selector import SelectorOrderIntent

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
PAGE: Final = REPO_ROOT / "docs" / "BET_SIZES.md"
SCORED: Final = (
    REPO_ROOT / "tests" / "evaluation" / "fixtures" / "synthetic_known_answer.json"
)

DOLLAR: Final = 1_000_000
CENT: Final = 10_000

#: Kalshi's usual fee: 7% of price times what's left of the dollar.
FEES: Final = FeeModel(
    schedule_id="kalshi-usual",
    maker_fee_ppm=0,
    taker_fee_ppm=70_000,
    settlement_fee_ppm=0,
)

POCKETS: Final = (100, 200, 600, 1_300)
PRICES: Final = (10, 25, 50, 75, 90)
EDGES: Final = (5, 10, 20)


def _levels(offers: list[tuple[int, int]]) -> tuple[OrderBookLevel, ...]:
    """Build one side of a book from ``(price, size)`` pairs."""
    return tuple(
        OrderBookLevel(PricePips(price), ContractCentis(size)) for price, size in offers
    )


def _bet(
    pocket: int,
    chance_ppm: int,
    asks: list[tuple[int, int]],
    bids: list[tuple[int, int]] | None = None,
) -> SelectorOrderIntent | None:
    """Return the bet on one market, if there is one.

    Args:
        pocket: The money in the pocket, in micros, with no bets open.
        chance_ppm: The chance of YES after blending with the price.
        asks: The ``(price in pips, contract-centis)`` on offer, cheapest first.
        bids: The same for what buyers are offering, dearest first.
    """
    money = MoneyMicros(pocket)
    decision = select(
        baseline_inputs(
            forecast=baseline_forecast(
                probability_ppm=chance_ppm,
                ci_low_ppm=chance_ppm,
                ci_high_ppm=chance_ppm,
            ),
            order_book=baseline_order_book(
                yes_asks=_levels(asks), yes_bids=_levels(bids or [])
            ),
            fee_model=baseline_fee_model(model=FEES),
            slippage_model=baseline_slippage_model(per_contract_buffer_ppm=0),
            positions=baseline_positions(
                equity_micros=money,
                above_floor_capital_micros=money,
                total_deploy_cap_micros=money,
            ),
        )
    )
    return decision.intents[0] if decision.intents else None


def _money(micros: int) -> str:
    """Write micros as dollars and cents."""
    cents, rest = divmod(abs(micros), CENT)
    assert rest == 0
    return f"{'-' if micros < 0 else ''}${cents // 100:,}.{cents % 100:02d}"


def _offer(price_cents: int) -> list[tuple[int, int]]:
    """Offer more than anyone here could buy, at one price."""
    return [(price_cents * 100, 100_000_000)]


def _table(cell: Callable[[int, int], str]) -> str:
    """Build a table with a row for each price and a column for each edge."""
    lines = [
        ["Price", *(f"{edge} points better" for edge in EDGES)],
        ["---"] * (len(EDGES) + 1),
    ]
    for price in PRICES:
        cells = (
            cell(price, edge) if price + edge < 100 else "can't happen"
            for edge in EDGES
        )
        lines.append([f"{price}¢", *cells])
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)


def _size_table(pocket: int) -> str:
    """Build the table of bets for one pocket."""

    def cell(price: int, edge: int) -> str:
        bet = _bet(pocket * DOLLAR, (price + edge) * CENT, _offer(price))
        if bet is None:
            return "no bet"
        return f"{bet.size.value // 100} for {_money(bet.max_notional.value)}"

    return _table(cell)


def _rules_table() -> str:
    """Build the table of contracts under each sizing rule.

    The other rule buys contracts in proportion to the edge and says nothing
    about how much to spend, so it's given what today's rule spends in all.
    """
    today = {
        (price, edge): bet.size.value // 100
        for price in PRICES
        for edge in EDGES
        if price + edge < 100
        and (bet := _bet(200 * DOLLAR, (price + edge) * CENT, _offer(price)))
    }
    spent = sum(price * count for (price, _), count in today.items())
    weight = sum(price * edge for price, edge in today)
    return _table(
        lambda price, edge: (
            f"{today[price, edge]} or {round(Fraction(spent * edge, weight))}"
        )
    )


def _block(name: str) -> str:
    """Return the part of the page between one pair of markers."""
    page = PAGE.read_text(encoding="utf-8")
    found = re.search(
        rf"<!-- {re.escape(name)} -->\n\n(.*?)\n\n<!-- end -->", page, re.DOTALL
    )
    assert found is not None, name
    return found.group(1)


@pytest.mark.parametrize("pocket", POCKETS)
def test_the_page_shows_what_the_bot_would_bet(pocket: int) -> None:
    """Every size in the page is the one the bot would place."""
    table = _size_table(pocket)
    print(table)

    assert _block(f"sizes at ${pocket:,}") == table


def test_the_page_compares_the_two_rules() -> None:
    """The same money spread over the same bets by each rule."""
    table = _rules_table()
    print(table)

    assert _block("the two rules at $200") == table


def test_no_recorded_forecast_can_settle_it_yet() -> None:
    """The page says so: the ten we have are made up, and none is worth a bet."""
    data = json.loads(SCORED.read_text(encoding="utf-8"))
    prices = {quote["snapshot_id"]: quote for quote in data["quote_snapshots"]}

    bets = [
        _bet(
            200 * DOLLAR,
            row["probability_ppm"],
            [(quote["yes_ask_pips"], 1_000_000)],
            [(quote["yes_bid_pips"], 1_000_000)],
        )
        for row in data["forecasts"]
        for quote in [prices[row["baseline_quote_snapshot_id"]]]
    ]

    assert bets == [None] * 10
    assert "synthetic" in data["description"]


@given(
    pocket=st.integers(1 * DOLLAR, 2_000 * DOLLAR),
    chance=st.integers(0, DOLLAR),
    cheapest=st.integers(1, 9_999),
    more=st.lists(
        st.tuples(st.integers(1, 500), st.integers(1, 100_000)), min_size=1, max_size=4
    ),
)
def test_every_bet_is_small_and_worth_its_fee(
    pocket: int, chance: int, cheapest: int, more: list[tuple[int, int]]
) -> None:
    """Whatever the market, the limits hold with the fee counted in.

    Expected gain is what the contracts should pay less what they cost, before
    the fee. A bet that gains less than its fee loses money on average.
    """
    asks, price = [], cheapest
    for step, size in more:
        asks.append((min(9_999, price), size))
        price += step

    bet = _bet(pocket, chance, asks)

    if bet is None:
        return
    share = RiskConfig().max_pos_market_pct_ppm
    assert bet.max_notional.value * DOLLAR <= pocket * share
    assert bet.size.value % 100 == 0
    assert bet.price.value >= 1_000
    size, cost = bet.size.value, 0
    for price, offered in asks:
        taken = min(size, offered)
        cost, size = cost + price * taken, size - taken
    fee = bet.max_notional.value - cost
    gain = chance * bet.size.value // 100 - cost
    assert gain >= fee > 0


def test_a_bet_at_the_limit_leaves_room_for_its_fee() -> None:
    """Five percent of $200 is $10 with the fee in it, not $10 and then a fee."""
    bet = _bet(200 * DOLLAR, 800_000, [(5_000, 100_000_000)])

    assert bet is not None
    assert (bet.size.value, bet.max_notional.value) == (1_900, 9_840_000)

"""Recorded paydays and market results reach the paper account.

Issue #662 brought the first payday and the first win; issue #664 every other
way a bet can end.
"""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from tests.savings_story import FIRST_MARKET, NEXT_MARKET, PAYDAY_MICROS, STORY_BOOKS
from windbreak.connector.account_history import (
    ACCOUNT_HISTORY_FILENAME,
    AccountHistory,
    load_account_history,
)
from windbreak.connector.interface import UnknownMarketError
from windbreak.connector.paper import PaperExchange, PaperOrderIntent
from windbreak.numeric import ContractCentis, MoneyMicros, PricePips

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Literal

#: The instant the recording is replayed from.
ANCHOR = datetime(2027, 1, 15, tzinfo=UTC)


class _Clock:
    """A clock moved by hand, starting before the payday."""

    def __init__(self) -> None:
        """Start one second before the recording does."""
        self.now = ANCHOR - timedelta(seconds=1)

    def __call__(self) -> datetime:
        """Return the current reading."""
        return self.now


def _bet(
    exchange: PaperExchange,
    side: Literal["yes", "no"],
    *,
    ticker: str = FIRST_MARKET,
    centis: int = 1_000,
) -> None:
    """Buy ``centis`` of one side at whatever the recorded book asks."""
    exchange.place_order(
        PaperOrderIntent(
            ticker=ticker,
            side=side,
            price=PricePips(9_900),
            quantity=ContractCentis(centis),
        ),
        approval_token=None,
    )


@pytest.fixture(name="clock")
def _clock() -> _Clock:
    """Provide the hand-moved clock."""
    return _Clock()


@pytest.fixture(name="exchange")
def _exchange(clock: _Clock) -> PaperExchange:
    """Provide the story's account, replayed from the anchor."""
    return PaperExchange.from_fixture_dir(
        STORY_BOOKS, clock=clock, replay_anchor=ANCHOR
    )


def _available(exchange: PaperExchange) -> int:
    """Return the account's available cash, in micros."""
    return exchange.get_balances().available.value


def test_a_payday_arrives_once_when_its_time_comes(
    exchange: PaperExchange, clock: _Clock
) -> None:
    """Nothing arrives early, and asking twice doesn't pay twice."""
    exchange.catch_up()
    assert _available(exchange) == 0
    assert exchange.get_cash_movements() == ()

    clock.now = ANCHOR
    exchange.catch_up()
    exchange.catch_up()

    assert _available(exchange) == PAYDAY_MICROS
    assert exchange.get_balances().total.value == PAYDAY_MICROS
    [movement] = exchange.get_cash_movements()
    assert (movement.id, movement.kind, movement.ts) == ("payday-1", "deposit", ANCHOR)


def test_a_win_pays_a_dollar_a_contract_and_closes_the_bet(
    exchange: PaperExchange, clock: _Clock
) -> None:
    """Ten winning contracts bring in ten dollars, once."""
    clock.now = ANCHOR
    exchange.catch_up()
    _bet(exchange, "yes")
    before = _available(exchange)

    clock.now += timedelta(seconds=1)
    exchange.catch_up()
    exchange.catch_up()

    assert _available(exchange) == before + 10_000_000
    assert exchange.get_positions() == ()
    [settlement] = exchange.get_settlements()
    assert settlement.closed == ContractCentis(1_000)
    assert settlement.payout == MoneyMicros(10_000_000)


def test_a_loss_pays_nothing_and_closes_the_bet(
    exchange: PaperExchange, clock: _Clock
) -> None:
    """A losing bet's cost is already gone, so the balance doesn't move."""
    _bet(exchange, "no")
    before = _available(exchange)

    clock.now = ANCHOR + timedelta(seconds=1)
    exchange.catch_up()

    assert _available(exchange) == before + PAYDAY_MICROS
    assert exchange.get_positions() == ()
    [settlement] = exchange.get_settlements()
    assert settlement.payout == MoneyMicros(0)
    assert settlement.closed == ContractCentis(-1_000)


def test_a_settled_market_leaves_the_list_and_other_bets_stay_open(
    exchange: PaperExchange, clock: _Clock
) -> None:
    """Only the market that settled is closed and taken off the list."""
    _bet(exchange, "yes")
    _bet(exchange, "yes", ticker=NEXT_MARKET)
    assert [m.ticker for m in exchange.list_markets()] == [FIRST_MARKET, NEXT_MARKET]

    clock.now = ANCHOR + timedelta(seconds=1)
    exchange.catch_up()

    assert [m.ticker for m in exchange.list_markets()] == [NEXT_MARKET]
    assert [p.ticker for p in exchange.get_positions()] == [NEXT_MARKET]


def test_a_market_nobody_bet_on_settles_without_a_report(
    exchange: PaperExchange, clock: _Clock
) -> None:
    """There's nothing to book when nothing was held."""
    clock.now = ANCHOR + timedelta(seconds=1)
    exchange.catch_up()

    assert exchange.get_settlements() == ()
    assert [m.ticker for m in exchange.list_markets()] == [NEXT_MARKET]


def test_the_settlement_fee_comes_out_of_the_payout(
    tmp_path: Path, clock: _Clock
) -> None:
    """A venue that charges for settling pays out that much less."""
    books = tmp_path / "books"
    shutil.copytree(STORY_BOOKS, books)
    fees = json.loads((books / "fee_models.json").read_text(encoding="utf-8"))
    fees["default"]["settlement_fee_ppm"] = 10_000
    (books / "fee_models.json").write_text(json.dumps(fees), encoding="utf-8")
    exchange = PaperExchange.from_fixture_dir(books, clock=clock, replay_anchor=ANCHOR)
    _bet(exchange, "yes")

    clock.now = ANCHOR + timedelta(seconds=1)
    exchange.catch_up()

    [settlement] = exchange.get_settlements()
    assert settlement.payout == MoneyMicros(9_900_000)


def test_a_recording_without_a_history_has_none(tmp_path: Path) -> None:
    """Older recordings carry on exactly as before."""
    assert load_account_history(tmp_path) == AccountHistory()


def test_an_unanchored_replay_keeps_the_recorded_dates() -> None:
    """With no shift to apply, the history is returned as it is."""
    history = load_account_history(STORY_BOOKS)
    assert (STORY_BOOKS / ACCOUNT_HISTORY_FILENAME).is_file()
    assert history.shifted(None) is history
    assert history.cash[0].ts == datetime(2025, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("section", "key", "value", "complaint"),
    [
        ("cash", "amount", 0, "a deposit of 0"),
        ("cash", "amount", -1, "a deposit of -1"),
        ("cash", "kind", "gift", "unknown kind of movement"),
        ("results", "result", "maybe", "can't settle as 'maybe'"),
    ],
)
def test_a_history_that_makes_no_sense_is_refused(
    tmp_path: Path, section: str, key: str, value: object, complaint: str
) -> None:
    """A payday of nothing, or a result no market can have, stops the load."""
    history = json.loads(
        (STORY_BOOKS / ACCOUNT_HISTORY_FILENAME).read_text(encoding="utf-8")
    )
    history[section][0][key] = value
    (tmp_path / ACCOUNT_HISTORY_FILENAME).write_text(
        json.dumps(history), encoding="utf-8"
    )

    with pytest.raises(ValueError, match=complaint):
        load_account_history(tmp_path)


def test_a_transfer_out_and_interest_reach_the_balance(
    tmp_path: Path, clock: _Clock
) -> None:
    """Money can leave by a transfer, and interest adds to what's there."""
    books = tmp_path / "books"
    shutil.copytree(STORY_BOOKS, books)
    path = books / ACCOUNT_HISTORY_FILENAME
    history = json.loads(path.read_text(encoding="utf-8"))
    at = history["cash"][0]["at"]
    history["cash"] += [
        {"id": "out", "kind": "transfer", "amount": -30_000_000, "at": at},
        {"id": "interest", "kind": "interest", "amount": 20_000, "at": at},
    ]
    path.write_text(json.dumps(history), encoding="utf-8")
    exchange = PaperExchange.from_fixture_dir(books, clock=clock, replay_anchor=ANCHOR)

    clock.now = ANCHOR
    exchange.catch_up()

    assert _available(exchange) == PAYDAY_MICROS - 30_000_000 + 20_000
    kinds = [movement.kind for movement in exchange.get_cash_movements()]
    assert kinds == ["deposit", "transfer", "interest"]


def _exchange_with_results(
    tmp_path: Path, clock: _Clock, *results: dict[str, object]
) -> PaperExchange:
    """Replay the story's books with these results in place of the recorded one."""
    books = tmp_path / "books"
    shutil.copytree(STORY_BOOKS, books)
    path = books / ACCOUNT_HISTORY_FILENAME
    history = json.loads(path.read_text(encoding="utf-8"))
    history["results"] = [{"ticker": FIRST_MARKET, **result} for result in results]
    path.write_text(json.dumps(history), encoding="utf-8")
    return PaperExchange.from_fixture_dir(books, clock=clock, replay_anchor=ANCHOR)


def _second(offset: int) -> str:
    """Return the recorded instant ``offset`` seconds in."""
    return f"2025-01-01T00:00:0{offset}.000000Z"


@pytest.mark.parametrize(("side", "paid"), [("yes", 4_700_000), ("no", 5_300_000)])
def test_a_voided_market_pays_each_side_its_part_of_the_dollar(
    tmp_path: Path, clock: _Clock, side: Literal["yes", "no"], paid: int
) -> None:
    """A market with no answer splits the dollar the way the venue says."""
    exchange = _exchange_with_results(
        tmp_path, clock, {"result": "void", "yes_pays": 4_700, "at": _second(1)}
    )
    _bet(exchange, side)

    clock.now = ANCHOR + timedelta(seconds=1)
    exchange.catch_up()

    [settlement] = exchange.get_settlements()
    assert settlement.result == "void"
    assert settlement.payout == MoneyMicros(paid)
    assert exchange.get_positions() == ()


@pytest.mark.parametrize(
    ("first", "then", "payouts"),
    [("yes", "no", [10_000_000, -10_000_000]), ("no", "yes", [0, 10_000_000])],
)
def test_a_corrected_result_moves_only_the_difference(
    tmp_path: Path, clock: _Clock, first: str, then: str, payouts: list[int]
) -> None:
    """The first payout is taken back or topped up, and the bet stays closed."""
    exchange = _exchange_with_results(
        tmp_path,
        clock,
        {"result": first, "at": _second(1)},
        {"result": then, "at": _second(2)},
    )
    _bet(exchange, "yes")
    clock.now = ANCHOR + timedelta(seconds=1)
    exchange.catch_up()
    clock.now += timedelta(seconds=1)
    exchange.catch_up()
    exchange.catch_up()

    settled, corrected = exchange.get_settlements()
    assert [settled.payout.value, corrected.payout.value] == payouts
    assert corrected.result == then
    assert corrected.closed == ContractCentis(0)
    assert settled.id != corrected.id


def test_results_are_applied_in_the_order_they_happened(
    tmp_path: Path, clock: _Clock
) -> None:
    """A loop that slept through both ends on the later one."""
    exchange = _exchange_with_results(
        tmp_path,
        clock,
        {"result": "no", "at": _second(2)},
        {"result": "yes", "at": _second(1)},
    )
    _bet(exchange, "yes")

    clock.now = ANCHOR + timedelta(seconds=2)
    exchange.catch_up()

    assert [s.result for s in exchange.get_settlements()] == ["yes", "no"]


def test_a_correction_nobody_had_a_bet_on_isn_t_reported(
    tmp_path: Path, clock: _Clock
) -> None:
    """There's nothing to take back when nothing was held."""
    exchange = _exchange_with_results(
        tmp_path,
        clock,
        {"result": "yes", "at": _second(1)},
        {"result": "no", "at": _second(2)},
    )
    clock.now = ANCHOR + timedelta(seconds=2)
    exchange.catch_up()

    assert exchange.get_settlements() == ()


def test_an_order_still_waiting_goes_when_its_market_settles(
    exchange: PaperExchange, clock: _Clock
) -> None:
    """The money it held back is free again, and the settlement names it."""
    clock.now = ANCHOR
    exchange.catch_up()
    for ticker in (FIRST_MARKET, NEXT_MARKET):
        exchange.place_order(
            PaperOrderIntent(
                ticker=ticker,
                side="yes",
                price=PricePips(100),
                quantity=ContractCentis(1_000),
            ),
            approval_token=None,
        )
    settling, staying = exchange.get_open_orders()

    clock.now += timedelta(seconds=1)
    exchange.catch_up()

    assert exchange.get_open_orders() == (staying,)
    [settlement] = exchange.get_settlements()
    assert settlement.released_order_ids == (settling.id,)
    assert (settlement.payout, settlement.closed) == (
        MoneyMicros(0),
        ContractCentis(0),
    )
    held_back = exchange.resting_collateral_micros(staying).value
    assert _available(exchange) == PAYDAY_MICROS - held_back


def test_a_settled_market_takes_no_more_orders(
    exchange: PaperExchange, clock: _Clock
) -> None:
    """The answer is out, so a bet on it would be free money."""
    clock.now = ANCHOR + timedelta(seconds=1)
    exchange.catch_up()

    with pytest.raises(UnknownMarketError):
        _bet(exchange, "yes")


@pytest.mark.parametrize(
    ("entry", "complaint"),
    [
        ({"result": "void"}, "doesn't say what a YES contract pays"),
        ({"result": "void", "yes_pays": 10_001}, "can't pay 10001"),
        ({"result": "void", "yes_pays": -1}, "can't pay -1"),
        ({"result": "yes", "yes_pays": 4_700}, "only a voided market"),
    ],
)
def test_a_payout_that_makes_no_sense_is_refused(
    tmp_path: Path, clock: _Clock, entry: dict[str, object], complaint: str
) -> None:
    """A void has to say how it pays, and nothing else may."""
    with pytest.raises(ValueError, match=complaint):
        _exchange_with_results(tmp_path, clock, {**entry, "at": _second(1)})

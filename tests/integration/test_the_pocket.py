"""The bot bets with the pocket and no more, and stops at its limit (issue #666)."""

from __future__ import annotations

import dataclasses
import json
import shutil
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.riskkernel.conftest import make_context, make_intent
from tests.savings_story import (
    FIRST_MARKET,
    PAYDAY_MICROS,
    STORY_BOOKS,
    StoryClock,
    build_story,
)
from windbreak.config import CapitalConfig, SavingsConfig
from windbreak.connector.account_history import ACCOUNT_HISTORY_FILENAME
from windbreak.connector.kalshi.results import MarketEnding, MarketResult
from windbreak.connector.models import BalanceSnapshot
from windbreak.connector.paper import (
    LiveBookPaperExchange,
    PaperExchange,
    PaperOrderIntent,
)
from windbreak.numeric import ContractCentis, MoneyMicros, PricePips
from windbreak.riskkernel.checks import DEFAULT_CHECKS, evaluate_intent
from windbreak.riskkernel.kill import REARM_FILENAME
from windbreak.riskkernel.modes import Mode
from windbreak.scheduler.loop import net_paid_in_micros, run_single_tick
from windbreak.scheduler.savings_plan import SavingsPlan, money_outside_the_pocket

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from windbreak.connector.fees import FeeModel
    from windbreak.connector.models import NormalizedMarket, OrderBookSnapshot
    from windbreak.ledger.events import Event
    from windbreak.ledger.store import LedgerRecord
    from windbreak.scheduler.loop import PaperTickDeps

#: The limit these tests hold the pocket to, in micros.
POCKET: Final = 200_000_000

#: The one pre-trade check that knows about the pocket.
_FLOOR_CHECK: Final = tuple(c for c in DEFAULT_CHECKS if c.name == "floor_invariant")

PLAN = SavingsConfig(first_payday="2027-01-08", pretend_pocket_micros=POCKET)


def _account_opening_with(tmp_path: Path, micros: int) -> Path:
    """Copy the story's books with this opening balance and no history."""
    books = tmp_path / "books"
    shutil.copytree(STORY_BOOKS, books)
    (books / ACCOUNT_HISTORY_FILENAME).unlink()
    path = books / "balances.json"
    balances = json.loads(path.read_text(encoding="utf-8"))
    balances.update(total=micros, available=micros)
    path.write_text(json.dumps(balances), encoding="utf-8")
    return books


def _floors(deps: PaperTickDeps) -> list[int]:
    """Return the floor each beat was held to."""
    return [
        json.loads(record.payload_json)["data"]["floor_micros"]
        for record in deps.store.read_all()
        if record.event_type == "EquitySampled"
    ]


def test_a_100_dollar_pocket_can_bet_with_the_shipped_floor(tmp_path: Path) -> None:
    """The settings as shipped used to keep back more than the account held."""
    books = _account_opening_with(tmp_path, PAYDAY_MICROS)
    deps = build_story(tmp_path, StoryClock(), books=books)
    config = dataclasses.replace(deps.config, capital=CapitalConfig())
    shipped = dataclasses.replace(deps, config=config)

    run_single_tick(shipped, beat=1)
    second = run_single_tick(shipped, beat=2)

    assert second.filled_centis > 0
    assert _floors(shipped) == [0, 0]


def test_money_past_the_limit_is_kept_back(tmp_path: Path) -> None:
    """An account opened with $1,000 bets as if it held $200."""
    sizes = []
    for name, opening in (("small", POCKET), ("large", 1_000_000_000)):
        folder = tmp_path / name
        folder.mkdir()
        deps = build_story(
            folder, StoryClock(), books=_account_opening_with(folder, opening)
        )
        run_single_tick(deps, beat=1)
        run_single_tick(deps, beat=2)
        assert _floors(deps) == [opening - POCKET] * 2
        [sizing] = [
            reason.split()[1]
            for record in deps.store.read_all()
            if record.event_type == "SelectorDecisionRecorded"
            for reason in json.loads(record.payload_json)["data"]["reasons"]
            if reason.startswith("sizing:")
        ][:1]
        sizes.append(sizing)

    assert sizes[0] == sizes[1]


def test_a_larger_floor_set_by_the_owner_still_holds(tmp_path: Path) -> None:
    """Asking for more to be kept back is always allowed."""
    books = _account_opening_with(tmp_path, POCKET)
    deps = build_story(tmp_path, StoryClock(), books=books)
    capital = dataclasses.replace(deps.config.capital, floor_micros=POCKET)
    held = dataclasses.replace(
        deps, config=dataclasses.replace(deps.config, capital=capital)
    )

    run_single_tick(held, beat=1)
    second = run_single_tick(held, beat=2)

    assert second.filled_centis == 0
    assert _floors(held) == [POCKET, POCKET]


@pytest.mark.parametrize(
    ("moved_in", "outside"),
    [(0, 0), (POCKET, 0), (POCKET + 1, 1), (1_000_000_000, 800_000_000)],
)
def test_only_money_past_the_limit_is_outside(moved_in: int, outside: int) -> None:
    """The limit itself is all inside."""
    assert money_outside_the_pocket(moved_in, PLAN) == outside


class _Venue:
    """A live venue with one recorded book, offered under any ticker."""

    def __init__(self) -> None:
        """Offer every market at the recorded price, none of them settled."""
        recorded = PaperExchange.from_fixture_dir(STORY_BOOKS)
        self.semantics = recorded.balance_semantics
        self.fees = recorded.get_fee_model(FIRST_MARKET)
        self.results: dict[str, MarketEnding] = {}
        self._market = recorded.get_market(FIRST_MARKET)
        self._book = recorded.get_order_book(FIRST_MARKET)
        self.get_exchange_status = recorded.get_exchange_status
        self.get_exchange_time = recorded.get_exchange_time
        self.list_markets = recorded.list_markets

    def get_market(self, ticker: str) -> NormalizedMarket:
        """Return the recorded market under ``ticker``."""
        return dataclasses.replace(self._market, ticker=ticker)

    def get_order_book(self, ticker: str) -> OrderBookSnapshot:
        """Return the recorded book, whatever the ticker."""
        del ticker
        return self._book

    def get_fee_model(self, market_or_series: str) -> FeeModel:
        """Return the recorded fees, whatever the ticker."""
        del market_or_series
        return self.fees

    def get_market_results(self, tickers: Sequence[str]) -> tuple[MarketResult, ...]:
        """Say how each market that has ended did."""
        return tuple(
            MarketResult(ticker, self.results[ticker], self.get_exchange_time())
            for ticker in tickers
            if ticker in self.results
        )


class _Rows:
    """A ledger that only the plan's own process will ever read."""

    def __init__(self) -> None:
        """Start empty."""
        self.events: list[Event] = []

    def append(self, event: Event) -> int:
        """Keep ``event`` and return its place."""
        self.events.append(event)
        return len(self.events)

    def read_all(self) -> tuple[LedgerRecord, ...]:
        """Return nothing: the plan starts fresh."""
        return ()


#: One step of the account's life: a bet of so many contract-centis, every open
#: bet ending one way, or some days going by.
_STEPS = st.one_of(
    st.tuples(st.just("bet"), st.integers(1, 5_000_000)),
    st.tuples(st.sampled_from(["win", "lose"]), st.just(0)),
    st.tuples(st.just("wait"), st.integers(1, 30)),
)


@given(
    opening=st.sampled_from([0, 50_000_000, POCKET, 1_000_000_000]),
    steps=st.lists(_STEPS, max_size=40),
)
def test_no_order_of_events_lets_a_bet_use_more_than_the_pocket(
    opening: int, steps: list[tuple[str, int]]
) -> None:
    """Any mix of bets, wins, losses and paydays stays inside.

    Each bet faces the real floor check alone, so nothing else can be what
    stopped it.
    """
    venue = _Venue()
    account = _pocket_account(venue, opening)
    plan = SavingsPlan(PLAN, _Rows(), account, component="scheduler")
    today = date(2027, 1, 1)
    outside = max(0, opening - POCKET)
    for number, (action, value) in enumerate(steps):
        if action == "wait":
            today += timedelta(days=value)
            midnight = datetime(today.year, today.month, today.day, tzinfo=UTC)
            plan.run(int(midnight.timestamp()))
        elif action == "bet":
            _bet_if_allowed(account, f"MKT-{number}", value)
        else:
            ending = MarketEnding.YES if action == "win" else MarketEnding.NO
            for earlier in range(number):
                venue.results.setdefault(f"MKT-{earlier}", ending)
            account.catch_up()

        assert _moved_in(account) <= max(POCKET, opening)
        assert account.get_balances().available.value >= outside


def _pocket_account(venue: _Venue, opening: int) -> LiveBookPaperExchange:
    """Open an account with ``opening`` micros in it."""
    return LiveBookPaperExchange(
        market_data=venue,
        ticker="MKT-NEVER-BET-ON",
        balances=BalanceSnapshot(
            total=MoneyMicros(opening),
            available=MoneyMicros(opening),
            fetched_at=venue.get_exchange_time(),
        ),
        balance_semantics=venue.semantics,
    )


def _moved_in(account: PaperExchange) -> int:
    """Return what the account opened with and was paid since."""
    return account.balances.total.value + net_paid_in_micros(
        account.get_cash_movements()
    )


def _bet_if_allowed(account: PaperExchange, ticker: str, centis: int) -> None:
    """Buy YES at the recorded ask if the floor check lets it through."""
    price, size = PricePips(1000), ContractCentis(centis)
    fee = account.get_fee_model(ticker).max_trading_fee_micros(price.value, centis)
    context = make_context(
        exchange_verified_available_cash=account.get_balances().available,
        guaranteed_terminal_value_of_positions=MoneyMicros(0),
        floor=MoneyMicros(money_outside_the_pocket(_moved_in(account), PLAN)),
        max_trading_fee=MoneyMicros(fee),
    )
    intent = make_intent(market_ticker=ticker, price=price, size=size)
    if evaluate_intent(intent, context, _FLOOR_CHECK).vetoed:
        return
    account.place_order(
        PaperOrderIntent(ticker=ticker, side="yes", price=price, quantity=size),
        approval_token=None,
    )


def test_the_floor_check_is_what_refuses_the_dollar_too_many() -> None:
    """A bet that fits is allowed, and one bigger than what is left isn't."""
    account = _pocket_account(_Venue(), POCKET)
    _bet_if_allowed(account, "MKT-FITS", 150_000)
    left = account.get_balances().available.value
    assert 0 <= left < POCKET // 2

    _bet_if_allowed(account, "MKT-TOO-MUCH", 50_000)

    assert account.get_balances().available.value == left


def _losing_story(tmp_path: Path, clock: StoryClock) -> PaperTickDeps:
    """Wire the story so its first bet loses, and any loss reaches the limit."""
    books = tmp_path / "books"
    if not books.exists():
        shutil.copytree(STORY_BOOKS, books)
        path = books / ACCOUNT_HISTORY_FILENAME
        history = json.loads(path.read_text(encoding="utf-8"))
        history["results"][0]["result"] = "no"
        path.write_text(json.dumps(history), encoding="utf-8")
    deps = build_story(tmp_path, clock, books=books)
    risk = dataclasses.replace(deps.config.risk, max_drawdown_pct_ppm=10_000)
    return dataclasses.replace(deps, config=dataclasses.replace(deps.config, risk=risk))


def _rows(deps: PaperTickDeps, event_type: str) -> list[dict[str, Any]]:
    """Return what each row of one kind says, oldest first."""
    return [
        json.loads(record.payload_json)["data"]
        for record in deps.store.read_all()
        if record.event_type == event_type
    ]


def _lose_the_first_bet(deps: PaperTickDeps, clock: StoryClock) -> int:
    """Place the first bet, let it lose, and return what is left."""
    run_single_tick(deps, beat=1)
    assert run_single_tick(deps, beat=2).filled_centis > 0
    assert deps.kernel.mode is Mode.PAPER
    clock.now += 1
    after = run_single_tick(deps, beat=3)
    assert after.filled_centis == 0
    assert after.forecast_ids == ()
    return after.equity_micros


def test_the_bot_stops_when_the_pocket_has_lost_too_much(tmp_path: Path) -> None:
    """One stop, one alert that says why, and no forecast bought after it."""
    clock = StoryClock()
    deps = _losing_story(tmp_path, clock)
    left = _lose_the_first_bet(deps, clock)

    run_single_tick(deps, beat=4)

    assert left < PAYDAY_MICROS
    assert deps.kernel.mode is Mode.KILLED
    [stop] = _rows(deps, "KillEngaged")
    assert (stop["trigger"], stop["kill_sequence"]) == ("POCKET_STOP", 1)
    messages = {row["message"] for row in _rows(deps, "AlertEmitted")}
    assert len(messages) == 1
    assert "the pocket has lost as much" in messages.pop()


def test_a_restart_alone_does_not_lift_the_stop(tmp_path: Path) -> None:
    """Only the owner's typed phrase does."""
    clock = StoryClock()
    deps = _losing_story(tmp_path, clock)
    _lose_the_first_bet(deps, clock)
    deps.store.close()

    restarted = _losing_story(tmp_path, clock)

    assert restarted.kernel.mode is Mode.KILLED
    assert run_single_tick(restarted, beat=1).forecast_ids == ()


def test_after_the_owner_lifts_the_stop_losses_count_from_what_is_left(
    tmp_path: Path,
) -> None:
    """Without that, the same loss would stop the bot again on its next beat."""
    clock = StoryClock()
    deps = _losing_story(tmp_path, clock)
    left = _lose_the_first_bet(deps, clock)
    phrase = "RE-ARM KILL 1: I ACCEPT FULL RESPONSIBILITY"
    (tmp_path / "state" / REARM_FILENAME).write_text(phrase, encoding="utf-8")

    run_single_tick(deps, beat=4)
    run_single_tick(deps, beat=5)

    assert deps.kernel.mode is Mode.PAUSED
    assert _rows(deps, "PocketRestarted") == [
        {"kill_sequence": 1, "value_micros": left, "moved_in_micros": PAYDAY_MICROS}
    ]
    assert len(_rows(deps, "KillEngaged")) == 1

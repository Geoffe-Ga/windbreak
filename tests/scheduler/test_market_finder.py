"""When the list of live markets is read again, and what stays on it (issue #738)."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from tests.scheduler.test_screening import _NOW, _book, _market
from windbreak.config.schema import ScreenerConfig
from windbreak.connector.interface import UnknownMarketError
from windbreak.connector.snapshot import InMemoryEventLedgerWriter
from windbreak.scheduler.market_finder import MarketFinder, NoMarketsListedError
from windbreak.screener import Screener

if TYPE_CHECKING:
    from datetime import datetime

    from windbreak.connector.models import NormalizedMarket, OrderBookSnapshot
    from windbreak.ledger.events import Event

_MINUTE = timedelta(minutes=1)
_HOUR = timedelta(hours=1)
_DAY = timedelta(days=1)


class _Exchange:
    """An exchange whose open markets the test sets, busiest first."""

    def __init__(self, *tickers: str) -> None:
        """Open these markets."""
        self.open = list(tickers)
        self.sets: dict[str, str] = {}
        self.gone: set[str] = set()
        self.lists_read = 0

    def list_markets(self) -> tuple[NormalizedMarket, ...]:
        """Return the open markets."""
        self.lists_read += 1
        return tuple(
            replace(
                _market(ticker),
                volume_24h_micros=10**12 - place,
                mutually_exclusive_group_id=self.sets.get(ticker),
            )
            for place, ticker in enumerate(self.open)
        )

    def get_order_book(self, ticker: str) -> OrderBookSnapshot:
        """Return a deep book, unless the market has gone."""
        if ticker in self.gone:
            raise UnknownMarketError(ticker)
        return _book(ticker, depth_centis=1_000_000)


class _Run:
    """Beats of a run that finds its own markets."""

    def __init__(self, exchange: _Exchange, *, most: int = 2) -> None:
        """Start at the suite's fixed instant."""
        config = ScreenerConfig(max_candidates_per_tick=most)
        self.exchange = exchange
        self.at: datetime = _NOW
        self.rows: list[Event] = []
        self.kept: set[str] = set()
        self.finder = MarketFinder(
            exchange, config, clock=lambda: self.at, beside_the_loop=False
        )
        self._screener = Screener(
            config, InMemoryEventLedgerWriter(), clock=lambda: self.at
        )

    def append(self, event: Event) -> None:
        """Take a ledger row."""
        self.rows.append(event)

    def beat(self, *, after: timedelta = _MINUTE) -> tuple[str, ...]:
        """Wait, run one beat, and return the markets it looked at."""
        self.at += after
        self.finder.refresh(self, at=self.at, keep=self.kept.__contains__)
        passing = self.finder.next_candidates(self.exchange, self._screener)
        return tuple(candidate.ticker for candidate in passing)


def test_markets_take_turns() -> None:
    """One a beat, in the order they were picked, over and over."""
    run = _Run(_Exchange("B", "A", "C"))

    assert [run.beat() for _ in range(5)] == [("B",), ("A",), ("B",), ("A",), ("B",)]


def test_rivals_take_their_turn_together() -> None:
    """The whole set is named too, also the outcomes that weren't picked."""
    exchange = _Exchange("A", "X", "B", "C")
    exchange.sets = {"A": "ONE", "B": "ONE", "C": "ONE"}
    run = _Run(exchange, most=3)

    assert [run.beat(), run.beat()] == [("A", "B"), ("X",)]
    assert [market.ticker for market in run.finder.list_markets()] == ["A", "B", "C"]


def test_a_full_list_lasts_a_day() -> None:
    """The exchange isn't asked for thousands of markets every hour."""
    run = _Run(_Exchange("A", "B", "C"))
    for _ in range(24):
        run.beat(after=_HOUR - _MINUTE)
    assert run.exchange.lists_read == 1
    run.exchange.open = ["C", "B", "A"]

    looked_at = {run.beat(after=_DAY), run.beat()}

    assert run.exchange.lists_read == 2
    assert looked_at == {("C",), ("B",)}


def test_a_market_that_goes_is_replaced_within_the_hour() -> None:
    """And no sooner, so a quiet exchange isn't asked again every beat."""
    run = _Run(_Exchange("A", "B", "C"))
    run.beat()
    run.exchange.open.remove("A")
    run.exchange.gone.add("A")

    soon = [run.beat() for _ in range(4)]
    assert run.exchange.lists_read == 1
    assert soon == [("B",), (), ("B",), ()]
    later = {run.beat(after=_HOUR), run.beat()}

    assert later == {("B",), ("C",)}


def test_a_short_list_is_filled_as_soon_as_there_is_more() -> None:
    """Looking again an hour later is enough."""
    run = _Run(_Exchange("A"))
    run.beat()
    run.exchange.open.append("B")

    assert {run.beat(after=_HOUR), run.beat()} == {("A",), ("B",)}


def test_a_market_whose_forecast_was_paid_for_stays_until_it_is_used() -> None:
    """A new list never throws away an answer nobody has acted on."""
    exchange = _Exchange("A", "R", "B")
    exchange.sets = {"A": "ONE", "R": "ONE"}
    run = _Run(exchange, most=1)
    run.beat()
    run.exchange.open = ["B"]
    run.kept = {"A"}

    kept = {run.beat(after=_DAY), run.beat()}
    rivals = {market.ticker for market in run.finder.list_markets()}
    run.kept = set()
    dropped = {run.beat(after=_DAY), run.beat()}

    assert kept == {("A",), ("B",)}
    assert rivals == {"A", "R"}
    assert dropped == {("B",)}


def test_an_exchange_with_nothing_to_read_is_a_fault() -> None:
    """There are always markets, so an empty list means its format changed."""
    with pytest.raises(NoMarketsListedError):
        _Run(_Exchange()).beat()


def test_nothing_passing_is_not_a_fault() -> None:
    """The bot waits. No filter is loosened to give it something to do."""
    exchange = _Exchange("A")
    exchange.gone = {"A"}
    run = _Run(exchange)

    assert run.beat() == ()
    assert run.beat() == ()
    assert exchange.lists_read == 1
    assert [row.event_type for row in run.rows] == ["MarketListBuilt"]

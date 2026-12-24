"""Find the live markets a paper run bets on, and keep the list fresh (issue #738).

``windbreak forecast`` picks the busiest markets that pass the filters. A live paper
run with no market named uses the same pick, and makes it again

* every day, so a month isn't spent on the first few markets it met, and
* every hour while one of its markets has closed or stopped passing, so another
  takes its place.

Each beat then looks at one market from the list, taking turns. The exchange is
asked about once a second at most, and a price is too old to bet on after a few
seconds, so a beat that read every market first would never bet on any. Markets of
which only one can happen take their turn together, because their forecasts are added
up before any of them is bet on (issue #654).

Reading the whole list takes many requests, which can be minutes. A real run
does it beside the loop, in a thread of its own, so the beats go on. The
thread only reads. What it found goes on the ledger when the loop collects it.

A bet doesn't need its market to stay on this list. The paper account asks how
every market it ever bet on ended, whatever is being forecast.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Final

from windbreak.scheduler.screening import (
    MarketCandidate,
    ScreenLedgerWriter,
    build_market_list,
    screen_books,
)
from windbreak.screener import Screener

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from windbreak.config.schema import ScreenerConfig
    from windbreak.connector.models import NormalizedMarket
    from windbreak.connector.snapshot import MarketScreener
    from windbreak.ledger.events import Event
    from windbreak.scheduler.screening import BookSource, MarketUniverse, RowSink

_LOGGER = logging.getLogger("windbreak.scheduler.market_finder")

#: The component label stamped on every row this module appends.
_COMPONENT: Final = "scheduler"

#: How long a full list of markets is used.
LIST_LASTS: Final = timedelta(days=1)

#: How long to wait before reading the list again when a market is missing from it,
#: or when it couldn't be read.
LOOK_AGAIN_AFTER: Final = timedelta(hours=1)


class NoMarketsListedError(RuntimeError):
    """Raised when the exchange lists no market that can be read.

    An exchange always has open markets, so this means its format changed.
    """


class _Rows:
    """Keeps ledger rows until the loop, which owns the ledger, writes them."""

    def __init__(self) -> None:
        """Start with none."""
        self.kept: list[Event] = []

    def append(self, event: Event) -> None:
        """Keep one row.

        Args:
            event: The row.
        """
        self.kept.append(event)


@dataclass(frozen=True, slots=True)
class _Found:
    """What one reading of the whole list came to.

    Attributes:
        picked: The markets picked, busiest first.
        rivals: Every listed market in a set with a picked one, itself included.
        rows: The ledger rows that say what was looked at and why.
    """

    picked: tuple[NormalizedMarket, ...]
    rivals: tuple[NormalizedMarket, ...]
    rows: tuple[Event, ...]


def _turn_key(market: NormalizedMarket) -> str:
    """Name the turn a market takes: its set's, or its own.

    Args:
        market: The market.

    Returns:
        A key shared only by markets of which one can happen.
    """
    group_id = market.mutually_exclusive_group_id
    return f"market:{market.ticker}" if group_id is None else f"set:{group_id}"


class MarketFinder:
    """The list of markets a run is forecasting, and whose turn it is."""

    def __init__(
        self,
        catalog: MarketUniverse,
        config: ScreenerConfig,
        *,
        clock: Callable[[], datetime],
        beside_the_loop: bool,
    ) -> None:
        """Start with no list. The first beat has it read.

        Args:
            catalog: What the exchange's whole list is read through. Beside the
                loop it must be a connection of its own.
            config: The filters, and how many markets to pick.
            clock: The current instant, for the filters.
            beside_the_loop: Whether to read the list in a thread, or inside the
                beat that asks for it.
        """
        self._catalog = catalog
        self._config = config
        self._clock = clock
        self._beside_the_loop = beside_the_loop
        self._thread: threading.Thread | None = None
        self._done: list[_Found | Exception] = []
        self._read_at: datetime | None = None
        self._failed_at: datetime | None = None
        self._picked: tuple[NormalizedMarket, ...] = ()
        self._rivals: tuple[NormalizedMarket, ...] = ()
        self._turns: deque[str] = deque()
        self._not_passing: set[str] = set()

    def refresh(
        self, store: RowSink, *, at: datetime, keep: Callable[[str], bool]
    ) -> None:
        """Take in a list that has been read, and have the next one read if it's due.

        Args:
            store: The ledger.
            at: The current instant.
            keep: Whether a market must stay on the list, because a forecast of it
                has been asked for and not been acted on.

        Raises:
            Exception: Whatever went wrong with reading the list, when there is no
                earlier one to go on with.
        """
        if self._thread is None and self._is_due(at):
            self._start()
        if self._thread is not None:
            if self._thread.is_alive():
                return
            self._thread = None
        if self._done:
            self._take(self._done.pop(), store, at=at, keep=keep)

    def _is_due(self, at: datetime) -> bool:
        """Say whether the whole list should be read now.

        Args:
            at: The current instant.

        Returns:
            Whether it should.
        """
        if self._read_at is None:
            return True
        if self._failed_at is not None:
            return at - self._failed_at >= LOOK_AGAIN_AFTER
        age = at - self._read_at
        has_room = (
            len(self._picked) - len(self._not_passing)
            < self._config.max_candidates_per_tick
        )
        return age >= LIST_LASTS or (has_room and age >= LOOK_AGAIN_AFTER)

    def _start(self) -> None:
        """Read the list, beside the loop or right here."""
        if not self._beside_the_loop:
            self._read()
            return
        # Nothing is lost if the program ends first, so it doesn't wait for this.
        self._thread = threading.Thread(
            target=self._read, name="market-list", daemon=True
        )
        self._thread.start()

    def _read(self) -> None:
        """Read the whole list, keeping what went wrong for the loop to deal with."""
        try:
            self._done.append(self._look_through())
        except Exception as error:
            self._done.append(error)

    def _look_through(self) -> _Found:
        """Read the whole list and pick from it.

        Returns:
            The markets picked, and what to write down about it.

        Raises:
            NoMarketsListedError: If no market could be read.
        """
        rows = _Rows()
        screener = Screener(
            self._config,
            ScreenLedgerWriter(rows, component=_COMPONENT),
            clock=self._clock,
        )
        found = build_market_list(
            self._catalog,
            screener,
            rows,
            max_candidates=self._config.max_candidates_per_tick,
        )
        if not found.listed:
            raise NoMarketsListedError("the exchange listed no market that can be read")
        picked = tuple(candidate.market for candidate in found.candidates)
        return _Found(picked, found.rivals, tuple(rows.kept))

    def _take(
        self,
        found: _Found | Exception,
        store: RowSink,
        *,
        at: datetime,
        keep: Callable[[str], bool],
    ) -> None:
        """Start using a list that has been read.

        Args:
            found: The list, or what went wrong.
            store: The ledger.
            at: The current instant.
            keep: Whether a market on the old list must stay.

        Raises:
            Exception: What went wrong, when there is no earlier list.
        """
        if isinstance(found, Exception):
            if self._read_at is None:
                raise found
            self._failed_at = at
            _LOGGER.warning(
                "couldn't read the exchange's list of markets, so the earlier list "
                "stays in use and it's tried again in an hour: %s: %s",
                type(found).__name__,
                found,
            )
            return
        for row in found.rows:
            store.append(row)
        self._use(found, keep)
        self._read_at, self._failed_at = at, None

    def _use(self, found: _Found, keep: Callable[[str], bool]) -> None:
        """Replace the list, holding on to the markets that must stay.

        Args:
            found: The new list.
            keep: Whether a market on the old list must stay.
        """
        new = {market.ticker for market in found.picked}
        kept = tuple(
            market
            for market in self._picked
            if market.ticker not in new and keep(market.ticker)
        )
        sets = {_turn_key(market) for market in kept}
        rivals = {m.ticker: m for m in self._rivals if _turn_key(m) in sets}
        rivals.update((market.ticker, market) for market in found.rivals)
        self._picked = (*found.picked, *kept)
        self._rivals = tuple(rivals.values())
        self._turns = deque(dict.fromkeys(map(_turn_key, self._picked)))
        self._not_passing = set()

    def next_candidates(
        self, books: BookSource, screener: MarketScreener
    ) -> tuple[MarketCandidate, ...]:
        """Read the prices of whatever is next in turn, and put it through the filters.

        Args:
            books: The exchange, for the current order books.
            screener: The filters, which write each decision down.

        Returns:
            The markets that pass: one, or several of which only one can happen.
        """
        if not self._turns:
            return ()
        turn = self._turns[0]
        self._turns.rotate(-1)
        markets = [market for market in self._picked if _turn_key(market) == turn]
        passing = screen_books(books, screener, markets, max_candidates=len(markets))
        self._not_passing.update(market.ticker for market in markets)
        self._not_passing.difference_update(entry.ticker for entry in passing)
        return passing

    def list_markets(self) -> tuple[NormalizedMarket, ...]:
        """Return every listed market in a set with one of this run's markets."""
        return self._rivals

    def wait(self) -> None:
        """Wait until the list being read beside the loop is in."""
        if self._thread is not None:
            self._thread.join()

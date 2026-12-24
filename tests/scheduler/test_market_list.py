"""Kalshi's catalog in, a short and stable list of markets out (issue #649).

These run the real connector, normalizer, screener and ledger over a made-up
catalog, so what they pin is what a live run does: which markets are picked, in
what order, what is written down about the rest, and how many requests it took.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from tests.kalshi_catalog import THIN_BOOK, Listing, answer
from windbreak.config.schema import ScreenerConfig
from windbreak.connector.kalshi.adapter import KalshiConnector
from windbreak.connector.kalshi.client import KalshiClient
from windbreak.connector.snapshot import InMemoryEventLedgerWriter
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.net.allowlist import OutboundAllowlist
from windbreak.scheduler.screening import (
    MarketList,
    ScreenLedgerWriter,
    build_market_list,
)
from windbreak.screener import Screener

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

_NOW = datetime(2026, 12, 24, 15, 0, tzinfo=UTC)


class _Reply:
    """A minimal ``requests``-shaped response."""

    def __init__(self, payload: Any, status_code: int = 200) -> None:
        """Store the body and status.

        Args:
            payload: The parsed body.
            status_code: The HTTP status.
        """
        self.status_code = status_code
        self.headers: dict[str, str] = {}
        self._payload = payload

    def json(self) -> Any:
        """Return the parsed body."""
        return self._payload


class _Venue:
    """Serves a made-up catalog and remembers every request."""

    def __init__(self, *listings: Listing) -> None:
        """Store the catalog.

        Args:
            *listings: The markets offered.
        """
        self.listings = listings
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.gone: set[str] = set()

    def get(
        self, url: str, *, params: Mapping[str, str] | None, timeout: int
    ) -> _Reply:
        """Answer one read.

        Args:
            url: The request URL.
            params: The query parameters.
            timeout: Ignored.

        Returns:
            The reply, or a 404 for the book of a market that has gone.
        """
        del timeout
        query = dict(params or {})
        self.calls.append((url.rsplit("/v2/", 1)[-1], query))
        if url.endswith("/orderbook") and url.split("/")[-2] in self.gone:
            return _Reply({"error": "not found"}, 404)
        return _Reply(answer(self.listings, url, query, _NOW))

    def books_read(self) -> list[str]:
        """Return the tickers whose books were read, in order."""
        return [
            path.split("/")[1] for path, _ in self.calls if path.endswith("/orderbook")
        ]


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteLedgerStore]:
    """Open a ledger for one test.

    Args:
        tmp_path: Where it goes.

    Yields:
        The open ledger.
    """
    opened = SqliteLedgerStore(tmp_path / "ledger.db")
    yield opened
    opened.close()


def _connector(venue: _Venue) -> KalshiConnector:
    """Build the real connector over a doubled venue.

    Args:
        venue: The venue.

    Returns:
        The connector.
    """
    client = KalshiClient(
        "https://api.elections.kalshi.com/trade-api/v2",
        session=venue,
        allowlist=OutboundAllowlist(frozenset({"api.elections.kalshi.com"})),
    )
    return KalshiConnector(client, InMemoryEventLedgerWriter(), clock=lambda: _NOW)


def _list(venue: _Venue, store: SqliteLedgerStore, *, limit: int = 3) -> MarketList:
    """Build the market list the way the notebook does.

    Args:
        venue: The venue.
        store: The ledger.
        limit: The most markets to pick.

    Returns:
        The list.
    """
    screener = Screener(
        ScreenerConfig(),
        ScreenLedgerWriter(store, component="scheduler"),
        clock=lambda: _NOW,
    )
    return build_market_list(_connector(venue), screener, store, max_candidates=limit)


def _tickers(found: MarketList) -> list[str]:
    """Return the picked tickers in order."""
    return [candidate.ticker for candidate in found.candidates]


def _rows(store: SqliteLedgerStore, event_type: str) -> list[dict[str, Any]]:
    """Return one type of ledger row's payloads, in order.

    Args:
        store: The ledger.
        event_type: The type to keep.

    Returns:
        The payloads.
    """
    return [
        json.loads(row.payload_json)["data"]
        for row in store.read_all()
        if row.event_type == event_type
    ]


def test_the_busiest_markets_that_pass_come_first(store: SqliteLedgerStore) -> None:
    """Every filter turns its own market away, and volume orders the rest."""
    venue = _Venue(
        Listing("A-QUIET", contracts=10),
        Listing("B-STEADY", contracts=20_000),
        Listing("C-SPORTS", category="Sports", contracts=900_000),
        Listing("D-TOMORROW", settles_in_days=1, contracts=800_000),
        Listing("E-FAR", settles_in_days=61, contracts=700_000),
        Listing("F-THIN", contracts=600_000, book=THIN_BOOK),
        Listing("G-BUSY", contracts=50_000),
    )

    found = _list(venue, store)

    assert _tickers(found) == ["G-BUSY", "B-STEADY"]
    assert found.listed == 7


def test_the_order_does_not_depend_on_how_kalshi_lists_them(
    store: SqliteLedgerStore,
) -> None:
    """Equal volumes fall back to the ticker, so the list is the same every time."""
    listings = (Listing("M-TWO"), Listing("M-ONE"), Listing("M-TOP", contracts=11_000))

    forwards = _list(_Venue(*listings), store)
    backwards = _list(_Venue(*reversed(listings)), store)

    assert _tickers(forwards) == _tickers(backwards) == ["M-TOP", "M-ONE", "M-TWO"]


@pytest.mark.parametrize("days", [2, 60])
def test_both_ends_of_the_settling_window_are_in(
    store: SqliteLedgerStore, days: int
) -> None:
    """A market settling in 2 days or in 60 is one the notebook can learn from."""
    assert _tickers(_list(_Venue(Listing("EDGE", settles_in_days=days)), store)) == [
        "EDGE"
    ]


def test_the_window_is_about_settling_not_about_when_trading_stops(
    store: SqliteLedgerStore,
) -> None:
    """Many Kalshi markets stay open for a year in case the answer comes late."""
    venue = _Venue(
        Listing("SOON", settles_in_days=10, closes_in_days=365),
        Listing("LATE", settles_in_days=365, closes_in_days=10),
    )

    assert _tickers(_list(venue, store)) == ["SOON"]


def test_books_are_read_only_for_markets_worth_reading(
    store: SqliteLedgerStore,
) -> None:
    """A big catalog must not mean a big number of requests."""
    quiet = tuple(Listing(f"QUIET-{index}", contracts=1) for index in range(50))
    venue = _Venue(*quiet, *(Listing(f"OK-{index}") for index in range(5)))

    found = _list(venue, store, limit=2)

    assert _tickers(found) == ["OK-0", "OK-1"]
    assert venue.books_read() == ["OK-0", "OK-1"]
    paths = [path for path, _ in venue.calls]
    assert paths.count("exchange/status") == 1
    assert len(venue.calls) == 5


def test_kalshi_is_asked_only_for_open_single_markets(
    store: SqliteLedgerStore,
) -> None:
    """The whole catalog holds years of settled markets and endless combinations."""
    venue = _Venue(Listing("ONE"))

    _list(venue, store)

    asked = dict(venue.calls)
    assert asked["markets"] == {
        "status": "open",
        "mve_filter": "exclude",
        "limit": "1000",
    }
    assert asked["events"] == {"status": "open", "limit": "200"}


def test_a_market_that_goes_away_mid_list_is_skipped(
    store: SqliteLedgerStore,
) -> None:
    """One market delisted between two requests doesn't cost the others."""
    venue = _Venue(Listing("GOING", contracts=90_000), Listing("STAYING"))
    venue.gone.add("GOING")

    assert _tickers(_list(venue, store)) == ["STAYING"]


def test_the_ledger_says_what_was_picked_and_why_the_rest_were_not(
    store: SqliteLedgerStore,
) -> None:
    """One summary row covers the catalog, and one row covers each book read."""
    venue = _Venue(
        Listing("GOOD", contracts=20_000),
        Listing("THIN", contracts=30_000, book=THIN_BOOK),
        Listing("QUIET-SPORTS", category="Sports", contracts=1),
        Listing("FAR", settles_in_days=200),
    )

    _list(venue, store)

    [summary] = _rows(store, "MarketListBuilt")
    assert summary == {
        "listed": 4,
        "turned_away": {
            "category_blocklist": 1,
            "min_volume_24h_micros": 1,
            "horizon_days": 1,
        },
        "picked": ["GOOD"],
    }
    assert _rows(store, "ScreenDecisionRecorded") == [
        {
            "ticker": "THIN",
            "eligible": False,
            "blocked_by": ["min_depth_contract_centis"],
        },
        {"ticker": "GOOD", "eligible": True, "blocked_by": []},
    ]


@pytest.mark.parametrize("category", [None, "", "  "])
def test_a_market_with_no_category_is_never_picked(
    store: SqliteLedgerStore, category: str | None
) -> None:
    """It could be sports. Nothing can say it isn't."""
    venue = _Venue(Listing("MYSTERY", category=category), Listing("KNOWN"))

    found = _list(venue, store)

    assert _tickers(found) == ["KNOWN"]
    assert found.listed == 1


@pytest.mark.parametrize("size", [1, 40])
def test_reading_one_market_takes_the_same_requests_in_any_catalog(size: int) -> None:
    """The issue's second acceptance criterion, stated as a number."""
    venue = _Venue(*(Listing(f"M-{index}") for index in range(size)))
    connector = _connector(venue)

    connector.get_market("M-0")
    connector.get_order_book("M-0")

    assert [path for path, _ in venue.calls] == [
        "exchange/status",
        "markets",
        "events",
        "markets/M-0/orderbook",
    ]
    assert venue.calls[1][1] == {"tickers": "M-0"}
    assert venue.calls[2][1] == {"tickers": "M-0-E"}


def test_reading_a_book_first_asks_about_that_market_only() -> None:
    """The product check used to walk the whole catalog when it had no answer yet."""
    venue = _Venue(Listing("M-0"), Listing("M-1"))
    connector = _connector(venue)

    connector.get_order_book("M-1")
    connector.get_order_book("M-1")

    assert [query for path, query in venue.calls if path == "markets"] == [
        {"tickers": "M-1"}
    ]

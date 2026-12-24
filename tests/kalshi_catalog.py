"""A made-up Kalshi catalog in today's wire shape, for the market-list tests.

Each market is the ``current/markets.json`` fixture with a few fields changed, so
the shape stays the one written from Kalshi's published API reference and only
the facts under test vary. Dates are set from a caller's "now", because the
market list is about how soon a market settles and a fixed date would go stale.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

if TYPE_CHECKING:
    from datetime import datetime

_CURRENT_DIR = (
    Path(__file__).resolve().parent / "fixtures" / "exchange" / "kalshi" / "current"
)

#: A book deep enough on both sides to clear the default depth filter.
DEEP_BOOK: dict[str, Any] = {
    "orderbook_fp": {
        "yes_dollars": [["0.5400", "500.00"]],
        "no_dollars": [["0.4500", "500.00"]],
    }
}

#: A book with next to nothing on one side.
THIN_BOOK: dict[str, Any] = {
    "orderbook_fp": {
        "yes_dollars": [["0.5400", "500.00"]],
        "no_dollars": [["0.4500", "1.00"]],
    }
}


def current_payload(name: str) -> Any:
    """Parse one current-shape fixture.

    Args:
        name: The fixture's file name without its extension.

    Returns:
        The parsed JSON.
    """
    return json.loads((_CURRENT_DIR / f"{name}.json").read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Listing:
    """One made-up market and the facts the filters judge.

    Attributes:
        ticker: The market's ticker. Its event is the same with ``-E`` added.
        category: The category Kalshi puts on the event.
        contracts: Contracts traded in the last day.
        settles_in_days: Days until it is expected to settle.
        closes_in_days: Days until trading stops, or None for the same day.
        book: The order book served for it.
    """

    ticker: str
    category: str | None = "Economics"
    contracts: int = 10_000
    settles_in_days: int = 30
    closes_in_days: int | None = None
    book: dict[str, Any] = field(default_factory=lambda: DEEP_BOOK)

    def raw_market(self, now: datetime) -> dict[str, Any]:
        """Return the market as ``/markets`` would list it.

        Args:
            now: The instant the dates are measured from.

        Returns:
            The raw market.
        """
        closes = self.closes_in_days
        raw = copy.deepcopy(current_payload("markets")["markets"][0])
        raw.update(
            ticker=self.ticker,
            event_ticker=f"{self.ticker}-E",
            title=f"Will {self.ticker} happen?",
            volume_24h_fp=f"{self.contracts}.00",
            close_time=_stamp(now, self.settles_in_days if closes is None else closes),
            expected_expiration_time=_stamp(now, self.settles_in_days),
        )
        return dict(raw)

    def raw_event(self) -> dict[str, Any]:
        """Return the market's event as ``/events`` would list it."""
        raw = copy.deepcopy(current_payload("events")["events"][0])
        raw.update(event_ticker=f"{self.ticker}-E", category=self.category)
        return dict(raw)


def _stamp(now: datetime, days: int) -> str:
    """Return the instant ``days`` whole days and one hour after ``now``."""
    return (now + timedelta(days=days, hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


def answer(
    listings: tuple[Listing, ...], url: str, query: dict[str, str], now: datetime
) -> Any:
    """Answer one public Kalshi read from ``listings``.

    Args:
        listings: The whole catalog.
        url: The request URL.
        query: The request's query parameters. ``tickers`` is honoured.
        now: The instant dates are measured from.

    Returns:
        The reply body.
    """
    if url.endswith("/exchange/status"):
        return current_payload("exchange_status")
    if url.endswith("/orderbook"):
        ticker = unquote(url.split("/")[-2])
        return next(entry.book for entry in listings if entry.ticker == ticker)
    named = set(filter(None, query.get("tickers", "").split(",")))
    if url.endswith("/events"):
        events = [entry.raw_event() for entry in listings]
        kept = [e for e in events if not named or e["event_ticker"] in named]
        return {"events": kept, "milestones": [], "cursor": ""}
    markets = [entry.raw_market(now) for entry in listings]
    kept = [m for m in markets if not named or m["ticker"] in named]
    return {"markets": kept, "cursor": ""}

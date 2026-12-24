"""A made-up exchange with many markets, for the runs that find their own (#738).

The real connector, screener, kernel, ledger and paper account over recorded wire
shapes. Only the network, the web and the AI's votes are stood in for.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from tests.kalshi_catalog import Listing, answer
from tests.savings_story import PAYDAY_MICROS, STORY_BOOKS, StoryClock
from tests.scheduler.test_paper_intent_barriers import (
    FIXED_NOW_EPOCH_S,
    SHIPPED_CASSETTE,
    _finding_research_tools,
    _NearCertainVoteTransport,
    _write_track_records,
)
from windbreak.config.schema import (
    CapitalConfig,
    CorrelationConfig,
    CorrelationTagConfig,
    OpsConfig,
    SavingsConfig,
    ScreenerConfig,
    WindbreakConfig,
)
from windbreak.connector.kalshi.adapter import KalshiConnector
from windbreak.connector.kalshi.client import KalshiClient
from windbreak.connector.live import MarketDataOnlyView
from windbreak.connector.snapshot import InMemoryEventLedgerWriter
from windbreak.net.allowlist import OutboundAllowlist
from windbreak.scheduler.loop import build_paper_deps

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from windbreak.connector.live import MarketDataSource
    from windbreak.connector.resilience import ResilientCaller
    from windbreak.scheduler.loop import PaperTickDeps

#: When every made-up market's dates are counted from.
START: Final = datetime.fromtimestamp(FIXED_NOW_EPOCH_S, UTC)

HOUR: Final = 3_600
DAY: Final = 24 * HOUR

#: A book with nobody on it, as a closed market's is.
EMPTY_BOOK: Final[dict[str, Any]] = {
    "orderbook_fp": {"yes_dollars": [], "no_dollars": []}
}


class Reply:
    """A minimal ``requests``-shaped response."""

    def __init__(self, payload: Any, status_code: int = 200) -> None:
        """Store the body and status."""
        self.status_code = status_code
        self.headers: dict[str, str] = {}
        self._payload = payload

    def json(self) -> Any:
        """Return the parsed body."""
        return self._payload


class LiveVenue:
    """Serves a made-up exchange and remembers every request.

    Attributes:
        listings: Every market it knows of, open or not.
        results: How each closed market ended: ``""`` until that is known.
        calls: The path and query of every request.
        list_is_down: Whether reading the whole list fails.
    """

    def __init__(self, *listings: Listing) -> None:
        """Open every market given."""
        self.listings = list(listings)
        self.results: dict[str, str] = {}
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.list_is_down = False

    def replace(self, ticker: str, **changes: Any) -> None:
        """Change some facts about one market."""
        self.listings = [
            dataclasses.replace(entry, **changes) if entry.ticker == ticker else entry
            for entry in self.listings
        ]

    def close(self, ticker: str, result: str = "") -> None:
        """Stop trading one market, and say how it ended once that is known."""
        self.results[ticker] = result
        self.replace(ticker, book=EMPTY_BOOK)

    def get(
        self, url: str, *, params: Mapping[str, str] | None = None, **_: object
    ) -> Reply:
        """Answer one read."""
        query = dict(params or {})
        self.calls.append((url.rsplit("/v2/", 1)[-1], query))
        if "/series/" in url:
            fees = {"maker_fee_bps": 0, "taker_fee_bps": 700, "settlement_fee_bps": 0}
            series = {"ticker": "S", "fee_schedule_id": "s", "fee_type": "quadratic"}
            return Reply({"series": {**series, **fees}})
        whole_list = url.endswith("/markets") and "tickers" not in query
        if whole_list and self.list_is_down:
            return Reply({"error": "bad request"}, 400)
        listed = tuple(
            entry
            for entry in self.listings
            if not (whole_list and entry.ticker in self.results)
        )
        body = answer(listed, url, query, START)
        for raw in body.get("markets", ()):
            result = self.results.get(raw["ticker"])
            if result is not None:
                raw["status"] = "finalized" if result else "closed"
                raw["result"] = result
        return Reply(body)

    def whole_lists_read(self) -> int:
        """Return how often the whole list of markets was asked for."""
        return sum(
            path == "markets" and "tickers" not in query for path, query in self.calls
        )


def connect(
    venue: LiveVenue, clock: StoryClock, resilience: ResilientCaller | None = None
) -> MarketDataOnlyView:
    """Build the real read-only connector over the made-up exchange."""
    client = KalshiClient(
        session=venue,
        resilience=resilience,
        allowlist=OutboundAllowlist(frozenset({"api.elections.kalshi.com"})),
    )
    return MarketDataOnlyView(
        KalshiConnector(
            client,
            InMemoryEventLedgerWriter(),
            clock=lambda: datetime.fromtimestamp(clock.now, UTC),
            may_trade=lambda _: True,
        )
    )


def live_config(state_dir: Path, tickers: list[str], *, most: int) -> WindbreakConfig:
    """Return the shipped settings with a $100 payday and a bucket per market."""
    return WindbreakConfig(
        capital=CapitalConfig(floor_micros=0),
        screener=ScreenerConfig(max_candidates_per_tick=most),
        ops=OpsConfig(state_dir=str(state_dir)),
        savings=SavingsConfig(
            first_payday="2027-01-08", pretend_pocket_micros=PAYDAY_MICROS
        ),
        correlation=CorrelationConfig(
            tags=tuple(
                CorrelationTagConfig(
                    ticker=ticker,
                    bucket_ids=(f"geopolitics-{ticker.lower()}",),
                    tagged_at="2025-01-01T00:00:00+00:00",
                )
                for ticker in tickers
            )
        ),
    )


def build_live(
    tmp_path: Path,
    clock: StoryClock,
    venue: LiveVenue,
    *,
    most: int = 2,
    ticker: str | None = None,
    market_data: MarketDataSource | None = None,
    catalog: MarketDataSource | None = None,
) -> PaperTickDeps:
    """Wire the real paper loop onto the made-up exchange.

    Args:
        tmp_path: The test's own folder. The same one again is a restart.
        clock: The clock every stage reads.
        venue: The exchange.
        most: The most markets to forecast at a time.
        ticker: The one market to trade, or ``None`` to find some.
        market_data: Another way to read the exchange than :func:`connect`.
        catalog: What the whole list is read through, beside the loop.

    Returns:
        The wired tick dependencies.
    """
    reports = tmp_path / "reports"
    reports.mkdir(exist_ok=True)
    _write_track_records(reports)
    deps = build_paper_deps(
        books_dir=STORY_BOOKS,
        cassette_path=SHIPPED_CASSETTE,
        ledger_path=tmp_path / "ledger.db",
        report_dir=reports,
        config=live_config(
            tmp_path / "state", [entry.ticker for entry in venue.listings], most=most
        ),
        research_tools=_finding_research_tools(tmp_path / "cache"),
        clock=clock,
        market_data=market_data or connect(venue, clock),
        live_ticker=ticker,
        catalog=catalog,
    )
    # The ledger dates its rows by the story's clock too, or a restarted run would
    # find rows from another day.
    deps.store._now = lambda: datetime.fromtimestamp(clock.now, UTC)
    return dataclasses.replace(deps, transport=_NearCertainVoteTransport())


def rows(deps: PaperTickDeps, event_type: str) -> list[dict[str, Any]]:
    """Return every ledgered row of one type, oldest first."""
    return [
        json.loads(record.payload_json)["data"]
        for record in deps.store.read_all()
        if record.event_type == event_type
    ]

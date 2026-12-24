"""A made-up Kalshi account, answered in the shape Kalshi publishes (issue #676).

One dollar-and-a-half of everything: some cash, a "yes" holding, a "no" holding, a
market traded and now flat, a resting order, and a fill of each kind. Nothing here
came from a real account.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any

from windbreak.connector.kalshi.adapter import KalshiConnector
from windbreak.connector.kalshi.client import KalshiClient
from windbreak.connector.snapshot import InMemoryEventLedgerWriter
from windbreak.net.allowlist import OutboundAllowlist

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime

    from windbreak.connector.resilience import ResilientCaller

_HOST = "fake-kalshi.test"

BALANCE: dict[str, Any] = {
    "balance": 12_345,
    "balance_dollars": "123.4567",
    "portfolio_value": 1_000,
    "updated_ts": 1_798_000_000,
    "balance_breakdown": [{"exchange_index": 0, "balance": "123.4567"}],
}


def position(ticker: str, held: str, cost: str) -> dict[str, Any]:
    """Build one raw holding.

    Args:
        ticker: The market.
        held: Contracts held; negative for "no".
        cost: What they cost, in dollars.

    Returns:
        The raw row.
    """
    return {
        "ticker": ticker,
        "exchange_index": 0,
        "total_traded_dollars": cost,
        "position_fp": held,
        "market_exposure_dollars": cost,
        "realized_pnl_dollars": "0.0000",
        "fees_paid_dollars": "0.0200",
        "last_updated_ts": "2026-12-20T10:00:00Z",
    }


ORDER: dict[str, Any] = {
    "order_id": "order-1",
    "user_id": "user-1",
    "client_order_id": "ours-1",
    "ticker": "RAIN",
    "outcome_side": "no",
    "book_side": "ask",
    "type": "limit",
    "status": "resting",
    "yes_price_dollars": "0.6000",
    "no_price_dollars": "0.4000",
    "fill_count_fp": "2.50",
    "remaining_count_fp": "7.50",
    "initial_count_fp": "10.00",
    "taker_fill_cost_dollars": "0.0000",
    "maker_fill_cost_dollars": "1.0000",
    "taker_fees_dollars": "0.0000",
    "maker_fees_dollars": "0.0000",
    "created_time": "2026-12-20T09:00:00Z",
    "expiration_time": None,
    "subaccount_number": 0,
}


def fill(fill_id: str, created: str | None, **changes: Any) -> dict[str, Any]:
    """Build one raw fill.

    Args:
        fill_id: Its identifier.
        created: When it happened, or ``None`` to leave that out.
        **changes: Fields to change.

    Returns:
        The raw row.
    """
    row = {
        "fill_id": fill_id,
        "trade_id": fill_id,
        "exchange_index": 0,
        "order_id": "order-1",
        "ticker": "RAIN",
        "market_ticker": "RAIN",
        "outcome_side": "yes",
        "book_side": "bid",
        "count_fp": "2.50",
        "yes_price_dollars": "0.5550",
        "no_price_dollars": "0.4450",
        "is_taker": False,
        "fee_cost": "0.0100",
        **changes,
    }
    if created is not None:
        row["created_time"] = created
    return row


def settlement(ticker: str, settled: str, **changes: Any) -> dict[str, Any]:
    """Build one raw settled market: three "yes" contracts that won.

    Args:
        ticker: The market.
        settled: When it settled.
        **changes: Fields to change.

    Returns:
        The raw row.
    """
    return {
        "ticker": ticker,
        "exchange_index": 0,
        "event_ticker": "EVENT",
        "market_result": "yes",
        "yes_count_fp": "3.00",
        "yes_total_cost_dollars": "1.2000",
        "no_count_fp": "0.00",
        "no_total_cost_dollars": "0.0000",
        "revenue": 300,
        "settled_time": settled,
        "fee_cost": "0.0512",
        "value": 100,
        **changes,
    }


def replies() -> dict[str, list[dict[str, Any]]]:
    """Return a fresh copy of the account: each listing, page by page."""
    return copy.deepcopy(
        {
            "/portfolio/balance": [BALANCE],
            "/portfolio/positions": [
                {
                    "market_positions": [
                        position("SNOW", "-4.00", "1.0000"),
                        position("FLAT", "0.00", "0.0000"),
                    ],
                    "event_positions": [],
                    "cursor": "2",
                },
                {
                    "market_positions": [position("RAIN", "3.00", "1.0000")],
                    "event_positions": [],
                    "cursor": "",
                },
            ],
            "/portfolio/orders": [{"orders": [ORDER], "cursor": ""}],
            "/portfolio/fills": [
                {"fills": [fill("b", "2026-12-20T10:00:00Z")], "cursor": "2"},
                {"fills": [fill("a", "2026-12-20T09:30:00Z")], "cursor": ""},
            ],
            "/portfolio/settlements": [
                {
                    "settlements": [settlement("SUN", "2026-06-02T00:00:00Z")],
                    "cursor": "2",
                },
                {
                    "settlements": [settlement("FOG", "2026-06-01T00:00:00Z")],
                    "cursor": "",
                },
            ],
            "/historical/cutoff": [
                {
                    "market_settled_ts": "2026-10-01T00:00:00Z",
                    "trades_created_ts": "2026-10-01T00:00:00Z",
                    "orders_updated_ts": "2026-10-01T00:00:00Z",
                }
            ],
            "/historical/fills": [
                {"fills": [fill("old", "2026-09-01T00:00:00Z")], "cursor": ""}
            ],
        }
    )


class Reply:
    """A minimal ``requests``-shaped answer."""

    def __init__(self, status_code: int, payload: Any) -> None:
        """Store the answer.

        Args:
            status_code: The HTTP status.
            payload: The JSON body.
        """
        self.status_code = status_code
        self.headers: dict[str, str] = {}
        self._payload = payload

    def json(self) -> Any:
        """Return the body."""
        return self._payload


class AccountSession:
    """Answers each path from its own pages, and keeps what it was asked."""

    def __init__(self, pages: dict[str, list[dict[str, Any]]]) -> None:
        """Start with the account to answer for.

        Args:
            pages: Each listing's pages, by the end of its path.
        """
        self._pages = pages
        self.calls: list[tuple[str, dict[str, str], dict[str, str] | None]] = []
        self.refusals = 0

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None,
        timeout: int,
        headers: Mapping[str, str] | None = None,
    ) -> Reply:
        """Answer one read.

        Args:
            url: The request URL.
            params: The query parameters; ``cursor`` picks the page.
            timeout: Ignored.
            headers: The headers sent, or ``None``.

        Returns:
            The reply: "slow down" for as long as ``refusals`` is above zero.
        """
        del timeout
        query = dict(params or {})
        path = url.split("trade-api/v2")[-1]
        self.calls.append((path, query, None if headers is None else dict(headers)))
        if self.refusals:
            self.refusals -= 1
            return Reply(429, {"code": "too_many_requests"})
        return Reply(200, self._pages[path][int(query.get("cursor", "1")) - 1])


def sign(method: str, path: str) -> dict[str, str]:
    """Stand in for a key: a "signature" that shows what was signed."""
    return {"KALSHI-ACCESS-SIGNATURE": f"signed {method} {path}"}


def connector(
    session: AccountSession,
    *,
    clock: Callable[[], datetime],
    signer: Callable[[str, str], Mapping[str, str]] | None = sign,
    resilience: ResilientCaller | None = None,
    subaccount: int = 0,
) -> KalshiConnector:
    """Build a connector over the made-up account.

    Args:
        session: The account.
        clock: The connector's clock.
        signer: The key, or ``None`` for a client without one.
        resilience: Retries, or ``None`` for a single attempt.
        subaccount: Which part of the account to read.

    Returns:
        The connector.
    """
    client = KalshiClient(
        f"https://{_HOST}/trade-api/v2",
        allowlist=OutboundAllowlist(frozenset({_HOST})),
        session=session,
        resilience=resilience,
        signer=signer,
    )
    return KalshiConnector(
        client, InMemoryEventLedgerWriter(), clock=clock, subaccount=subaccount
    )

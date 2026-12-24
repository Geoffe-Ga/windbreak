#!/usr/bin/env python3
"""Record one real FutureSearch forecast, for the tests to replay.

**Running this buys a forecast**: $0.25 to $3 at low effort, $2 to $5 at high. CI
never runs it. It is the only way to check windbreak's reading of the service
against the service itself, so its first recording belongs in ``tests/fixtures``.

It asks through :class:`~windbreak.forecast.providers.FutureSearchProvider`, the
code a live run uses, so what is recorded is what a live run sends. The key is read
from the environment and added as each request leaves. A recorded request has no
place for a header, so the key can't end up in the file.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import requests

from windbreak.connector.models import NormalizedMarket
from windbreak.forecast.providers import (
    FUTURESEARCH_ENDPOINT,
    MOST_ONE_FORECAST_COSTS_MICROS,
    FutureSearchProvider,
    ProviderForecast,
    RecordingHttpCassette,
)
from windbreak.forecast.records import BaselineQuoteSnapshot
from windbreak.net.allowlist import OutboundAllowlist
from windbreak.net.live_http import LiveHttpTransport, monotonic_ms, sleep_ms

#: Per-request timeout, in whole seconds.
_TIMEOUT_SECONDS = 120

#: The environment variable the key is read from (a name, never the key).
_KEY_VARIABLE = "FUTURESEARCH_API_KEY"


def _market(args: argparse.Namespace) -> NormalizedMarket:
    """Build the market to ask about.

    Args:
        args: The parsed arguments.

    Returns:
        A market holding the question, and placeholders where only a real exchange
        would have an answer.
    """
    return NormalizedMarket(
        exchange="recording",
        ticker="RECORDING",
        event_ticker="RECORDING",
        title=args.question,
        resolution_criteria=args.rules,
        category="recording",
        close_time=datetime.fromisoformat(args.closes).replace(tzinfo=UTC),
        expected_resolution_time=None,
        market_type="fully_collateralized_binary",
        price_tick_pips=100,
        min_order_contract_centis=100,
        fractional_trading_enabled=False,
        mutually_exclusive_group_id=None,
        jurisdiction_status="unknown",
        raw_exchange_payload_hash="recording",
        volume_24h_micros=0,
    )


def record(
    args: argparse.Namespace, *, key: str, session: requests.Session
) -> ProviderForecast:
    """Buy one forecast, and write every request and reply to a file.

    Args:
        args: The parsed arguments.
        key: The API key (keyword-only).
        session: The session to dial through (keyword-only).

    Returns:
        The forecast.
    """
    host = urlsplit(FUTURESEARCH_ENDPOINT).hostname or ""
    live = LiveHttpTransport(
        session=session,
        allowlist=OutboundAllowlist(frozenset({host})),
        headers={"authorization": f"Bearer {key}", "content-type": "application/json"},
        timeout_seconds=_TIMEOUT_SECONDS,
    )
    provider = FutureSearchProvider(
        RecordingHttpCassette(transport=live, path=args.out),
        effort=args.effort,
        monotonic_ms=monotonic_ms,
        sleep_ms=sleep_ms,
    )
    baseline = BaselineQuoteSnapshot(
        snapshot_id="recording", price_pips=5000, fetched_at=datetime.now(tz=UTC)
    )
    return provider.forecast(_market(args), baseline, 0, ())


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Parse the command line.

    Args:
        argv: The arguments, or ``None`` for ``sys.argv[1:]``.

    Returns:
        The parsed arguments.
    """
    parser = argparse.ArgumentParser(
        description="Buy one real FutureSearch forecast and record it. Costs money."
    )
    parser.add_argument("--question", required=True, help="The yes/no question.")
    parser.add_argument("--rules", required=True, help="How it resolves.")
    parser.add_argument("--closes", required=True, help="The day it closes, in UTC.")
    parser.add_argument(
        "--effort",
        required=True,
        choices=sorted(MOST_ONE_FORECAST_COSTS_MICROS),
        help="Which effort level to buy.",
    )
    parser.add_argument("--out", required=True, type=Path, help="The file to write.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the recorder.

    Args:
        argv: The arguments, or ``None`` for ``sys.argv[1:]``.

    Returns:
        ``0`` once a forecast is recorded.
    """
    args = _parse_args(argv)
    key = os.environ.get(_KEY_VARIABLE)
    if not key:
        sys.exit(f"error: environment variable {_KEY_VARIABLE} is not set")
    forecast = record(args, key=key, session=requests.Session())
    print(
        f"recorded {forecast.probability_ppm} ppm, billed "
        f"{forecast.cost_micros} micros, to {args.out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

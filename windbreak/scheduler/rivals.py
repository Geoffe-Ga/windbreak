"""Compare the forecasts for outcomes of which only one can happen (issue #654).

Kalshi lists "a cut of 25", "a cut of 50" and "no change" as three markets, and
says only one of them can happen. Each gets its own forecast, so nothing makes
them agree. If they add up to 140%, at least one is wrong, and betting on any of
them is betting on a number that can't be right (SPEC S8.7).

The loop forecasts every picked market in such a set before it bets on one, then
adds up the newest number for every outcome the exchange lists. A forecast from an
earlier beat counts while it is recent. The result goes on the ledger as an
``OutcomesCompared`` row, and a set that doesn't add up isn't bet on.

An outcome nobody forecast leaves the set uncompared, and the row says so. It
doesn't stop a bet: the forecast stands on its own evidence, as one for a market
with no rivals does. A set that is over 100% without it is off all the same.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final

from windbreak.forecast.coherence import compare_outcomes
from windbreak.forecast.pipeline import ledger_safe_ticker
from windbreak.ledger.events import Event
from windbreak.timekeeping import iso_z, require_aware

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from windbreak.connector.models import NormalizedMarket
    from windbreak.forecast.coherence import SetComparison
    from windbreak.forecast.records import ForecastRecord
    from windbreak.ledger.store import ReverseTypeScan, SqliteLedgerStore

#: The payload version stamped on this module's event.
_SCHEMA_VERSION: Final = 1

#: The component label stamped on every row this module appends.
_COMPONENT: Final = "scheduler"

_FORECAST_CREATED_EVENT_TYPE: Final = "ForecastCreated"

#: How long an earlier forecast still speaks for its outcome.
MAX_RIVAL_AGE: Final = timedelta(days=7)


@dataclass(frozen=True)
class OutcomesCompared(Event):
    """Records what one set of outcomes adds up to (SPEC S8.7).

    Attributes:
        group_id: The exchange's name for the set.
        forecasts_ppm: The AI's newest number for each outcome the exchange
            lists, in ppm, or ``None`` where there is none.
        comparison: What they add up to, and whether that is about 100%.
        compared_at: When.
    """

    group_id: str
    forecasts_ppm: Mapping[str, int | None]
    comparison: SetComparison
    compared_at: datetime
    event_type: str = field(init=False)
    payload_schema_version: int = field(init=False)
    payload: dict[str, object] = field(init=False)

    def __post_init__(self) -> None:
        """Assemble the payload and base fields.

        Raises:
            ValueError: If ``compared_at`` carries no UTC offset.
        """
        require_aware(self.compared_at, "compared_at")
        payload: dict[str, object] = {
            "group_id": ledger_safe_ticker(self.group_id),
            "forecasts_ppm": {
                ledger_safe_ticker(ticker): ppm
                for ticker, ppm in self.forecasts_ppm.items()
            },
            "check": self.comparison.check,
            "sum_ppm": self.comparison.sum_ppm,
            "compared_at": iso_z(self.compared_at),
        }
        object.__setattr__(self, "event_type", type(self).__name__)
        object.__setattr__(self, "payload_schema_version", _SCHEMA_VERSION)
        object.__setattr__(self, "payload", payload)


def _newest_numbers(
    store: ReverseTypeScan, tickers: Iterable[str], *, at: datetime
) -> dict[str, int | None]:
    """Read the AI's newest number for each market off the ledger.

    Args:
        store: The ledger.
        tickers: The markets.
        at: The current instant.

    Returns:
        Each market's number in ppm, or ``None`` when it has no recent forecast or
        its newest one gave none.
    """
    numbers: dict[str, int | None] = dict.fromkeys(tickers)
    missing = set(numbers)
    for record in store.iter_records_of_type_reversed(_FORECAST_CREATED_EVENT_TYPE):
        if not missing or datetime.fromisoformat(record.created_at) < (
            at - MAX_RIVAL_AGE
        ):
            break
        row = json.loads(record.payload_json)["data"]
        ticker = row["market_ticker"]
        if ticker in missing:
            missing.remove(ticker)
            numbers[ticker] = row.get("ai_probability_ppm")
    return numbers


def compare_rivals(
    store: SqliteLedgerStore,
    forecasts: Sequence[ForecastRecord],
    *,
    group_id: str,
    listed: Iterable[NormalizedMarket],
    at: datetime,
) -> list[ForecastRecord]:
    """Compare a set's forecasts, and keep one that doesn't add up out of betting.

    Args:
        store: The ledger, which already holds ``forecasts``.
        forecasts: This beat's forecasts for markets in the set.
        group_id: The set.
        listed: Every market the exchange lists.
        at: The current instant.

    Returns:
        ``forecasts``, in order, each saying what the comparison found.
    """
    numbers = _newest_numbers(
        store,
        [m.ticker for m in listed if m.mutually_exclusive_group_id == group_id],
        at=at,
    )
    comparison = compare_outcomes(numbers)
    store.append(
        OutcomesCompared(
            component=_COMPONENT,
            group_id=group_id,
            forecasts_ppm=numbers,
            comparison=comparison,
            compared_at=at,
        )
    )
    return [comparison.stamp(forecast) for forecast in forecasts]

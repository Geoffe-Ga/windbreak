"""Read how forecast markets ended, and put it on the ledger (issue #659).

Until this, a person had to type each result in. Now one read of the exchange
covers every market a forecast was made on:

* a market that settled gets a ``MarketResolved`` row, once;
* one that ended with no answer gets a ``MarketVoided`` row, and is never scored;
* one whose result the exchange has since changed gets a row that replaces the
  old one, so every score worked out from the ledger changes with it;
* one that hasn't finished is left for the next read.

Markets that already have a result are asked about again on every read, because
that is the only way to hear about a change. The reads are public and free. The
exchange's word also replaces a result somebody typed in, since the exchange is
who pays out.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import requests

from windbreak.connector.kalshi.adapter import KalshiPaginationError
from windbreak.connector.kalshi.client import KalshiApiError
from windbreak.connector.kalshi.results import MarketEnding
from windbreak.connector.resilience import ConnectorHaltError, MaintenanceHaltError
from windbreak.connector.validation import SchemaAnomalyHaltError
from windbreak.evaluation.ingest import (
    MARKET_RESOLVED_EVENT_TYPE,
    MARKET_VOIDED_EVENT_TYPE,
    SETTLEMENT_REVERSED_EVENT_TYPE,
    MarketResolved,
    MarketVoided,
    SettlementReversed,
    claim_outcome,
    fold_resolutions,
)
from windbreak.evaluation.resolution import ResolutionOutcome

if TYPE_CHECKING:
    from collections.abc import Iterable

    from windbreak.connector.kalshi.results import MarketResult
    from windbreak.connector.live import ResultReader
    from windbreak.evaluation.ingest import ResolutionFold
    from windbreak.ledger.store import LedgerRecord, SqliteLedgerStore

#: The component label stamped on every row this module appends.
_COMPONENT: Final = "scheduler"

#: The provenance label on every row this module appends.
_SOURCE: Final = "kalshi market listing"

#: Every way the exchange can fail to answer.
_UNREADABLE_ERRORS: Final = (
    ConnectorHaltError,
    KalshiApiError,
    KalshiPaginationError,
    MaintenanceHaltError,
    SchemaAnomalyHaltError,
    requests.RequestException,
)


class ResultsUnreadableError(RuntimeError):
    """Raised when the exchange can't say how the markets ended."""


@dataclass(frozen=True, slots=True)
class ResultsRead:
    """What one read of the results came to.

    Attributes:
        settled: Markets newly recorded as settled.
        voided: Markets newly recorded as ended with no answer, whether or not
            they had one before.
        corrected: Markets whose recorded answer was replaced by another.
        waiting: Markets with no result yet, or that the exchange didn't list.
    """

    settled: int
    voided: int
    corrected: int
    waiting: int

    def summary(self) -> str:
        """Say what happened in one plain line."""
        return (
            f"Results read: {self.settled} newly settled, {self.corrected} "
            f"corrected, {self.voided} ended with no answer, {self.waiting} "
            "still waiting."
        )


def record_results(store: SqliteLedgerStore, read: ResultReader) -> ResultsRead:
    """Ask how every forecast market ended, and ledger what is new.

    Args:
        store: The ledger holding the forecasts, which the results are added to.
        read: Asks the exchange how named markets ended.

    Returns:
        What was new.

    Raises:
        ResultsUnreadableError: If the exchange can't be read. Nothing is
            ledgered, so the next read starts from the same place.
        ValueError: If the results already on the ledger contradict each other.
    """
    records = store.read_all()
    fold = fold_resolutions(records)
    tickers = _forecast_tickers(records)
    try:
        results = read(tickers)
    except _UNREADABLE_ERRORS as error:
        raise ResultsUnreadableError(
            f"couldn't read results from the exchange: {type(error).__name__}: {error}"
        ) from error
    events = [event for result in results if (event := _news(result, fold)) is not None]
    for event in events:
        store.append(event)
    appended = Counter(event.event_type for event in events)
    finished = {event.market_ticker for event in events} | {
        ticker for ticker in tickers if ticker in fold.claim_sequence_numbers
    }
    return ResultsRead(
        settled=appended[MARKET_RESOLVED_EVENT_TYPE],
        voided=appended[MARKET_VOIDED_EVENT_TYPE],
        corrected=appended[SETTLEMENT_REVERSED_EVENT_TYPE],
        waiting=len(tickers) - len(finished),
    )


def _forecast_tickers(records: Iterable[LedgerRecord]) -> tuple[str, ...]:
    """Return every market a forecast was made on, in the order first seen.

    Args:
        records: The whole ledger.

    Returns:
        The tickers, each once.
    """
    return tuple(
        dict.fromkeys(
            str(json.loads(record.payload_json)["data"]["market_ticker"])
            for record in records
            if record.event_type == "ForecastCreated"
        )
    )


def _news(
    result: MarketResult, fold: ResolutionFold
) -> MarketResolved | MarketVoided | SettlementReversed | None:
    """Turn one result into the row that records it, if it says anything new.

    Only the answer is compared. The exchange can fill in or adjust a time after
    a market settles, and that alone isn't a different result.

    Args:
        result: How the market ended.
        fold: What the ledger already says.

    Returns:
        The row to append, or None when there is nothing to add.
    """
    ticker = result.ticker
    claim = fold.claim_of(ticker)
    if result.known_by is None:
        return None
    if claim is not None and claim_outcome(claim) == result.ending.value:
        return None
    superseded = fold.claim_sequence_numbers.get(ticker)
    if result.ending is MarketEnding.VOIDED:
        return MarketVoided(
            component=_COMPONENT,
            market_ticker=ticker,
            superseded_sequence_number=superseded,
            resolved_at=result.known_by,
            source=_SOURCE,
        )
    outcome = ResolutionOutcome(result.ending.value)
    if superseded is None:
        return MarketResolved(
            component=_COMPONENT,
            market_ticker=ticker,
            outcome=outcome,
            resolved_at=result.known_by,
            source=_SOURCE,
        )
    return SettlementReversed(
        component=_COMPONENT,
        market_ticker=ticker,
        superseded_sequence_number=superseded,
        outcome=outcome,
        resolved_at=result.known_by,
        source=_SOURCE,
    )

"""Results read from the exchange land on the ledger and move the score (#659)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from windbreak.connector.kalshi.client import KalshiApiError
from windbreak.connector.kalshi.results import MarketEnding, MarketResult
from windbreak.evaluation.ingest import (
    MarketResolved,
    MarketVoided,
    VoidedMarket,
    describe_resolution_claim,
    fold_resolutions,
    render_correction_lines,
)
from windbreak.evaluation.resolution import ResolutionOutcome
from windbreak.ledger.events import ConfigLoaded, ForecastCreated
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.scheduler.results import (
    ResultsRead,
    ResultsUnreadableError,
    record_results,
)
from windbreak.scheduler.weekly_data import weekly_report_body

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

    from windbreak.connector.live import ResultReader

#: When the ledger's rows are written, and when every market was settled after.
_NOW = datetime(2027, 1, 4, 12, tzinfo=UTC)
_KNOWN_BY = _NOW + timedelta(days=1)

#: One forecast at 25% on a market that settled no, then yes, as a mean Brier.
_BRIER_IF_NO = "62500"
_BRIER_IF_YES = "562500"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteLedgerStore]:
    """Open a ledger holding one forecast at 25% on each of two markets."""
    opened = SqliteLedgerStore(tmp_path / "ledger.db", now=lambda: _NOW)
    opened.append(ConfigLoaded(component="pipeline", config_hash="h", diff=()))
    for ticker in ("A", "B", "A"):
        opened.append(_forecast(ticker, len(opened.read_all())))
    yield opened
    opened.close()


def _forecast(ticker: str, number: int) -> ForecastCreated:
    """Build one 25% forecast."""
    return ForecastCreated(
        component="scheduler",
        forecast_id=f"f{number}",
        market_ticker=ticker,
        probability_ppm=250_000,
        eligible_for_live=False,
        abstention_reason=None,
        research_cost_micros=0,
        market_price_baseline_pips=5_000,
    )


def _reads(**endings: MarketEnding) -> ResultReader:
    """Return a reader answering with ``endings`` for the markets it names."""

    def read(tickers: Sequence[str]) -> tuple[MarketResult, ...]:
        """Answer about each named market that has an ending."""
        return tuple(
            MarketResult(
                ticker,
                endings[ticker],
                None if endings[ticker] is MarketEnding.STILL_OPEN else _KNOWN_BY,
            )
            for ticker in tickers
            if ticker in endings
        )

    return read


def _types(store: SqliteLedgerStore) -> list[str]:
    """Return the type of every row after the forecasts."""
    return [record.event_type for record in store.read_all()][4:]


def _report(store: SqliteLedgerStore) -> str:
    """Render the weekly report off the ledger."""
    return weekly_report_body(store.read_all(), today=date(2027, 1, 11))


def _brier(store: SqliteLedgerStore) -> str:
    """Return the Brier figure the weekly report prints."""
    line = next(ln for ln in _report(store).splitlines() if ln.startswith("brier"))
    return line


def test_every_forecast_market_is_asked_about_once(store: SqliteLedgerStore) -> None:
    """Two forecasts on one market are one question."""
    asked: list[Sequence[str]] = []

    def read(tickers: Sequence[str]) -> tuple[MarketResult, ...]:
        """Remember what was asked, and know nothing."""
        asked.append(tickers)
        return ()

    assert record_results(store, read) == ResultsRead(0, 0, 0, waiting=2)

    assert asked == [("A", "B")]
    assert _types(store) == []


def test_a_settled_market_is_recorded_once(store: SqliteLedgerStore) -> None:
    """A second read of the same result adds nothing."""
    read = _reads(A=MarketEnding.NO, B=MarketEnding.STILL_OPEN)

    assert record_results(store, read) == ResultsRead(1, 0, 0, waiting=1)
    assert record_results(store, read) == ResultsRead(0, 0, 0, waiting=1)

    assert _types(store) == ["MarketResolved"]
    (resolution,) = fold_resolutions(store.read_all()).resolutions
    assert (resolution.market_ticker, resolution.outcome, resolution.resolved_at) == (
        "A",
        ResolutionOutcome.NO,
        _KNOWN_BY,
    )


def test_a_settled_market_scores_its_forecasts(store: SqliteLedgerStore) -> None:
    """Nobody typed the result in, and the score is there."""
    assert "UNDEFINED" in _brier(store)

    record_results(store, _reads(A=MarketEnding.NO))

    assert _BRIER_IF_NO in _brier(store)


def test_a_corrected_result_updates_the_score(store: SqliteLedgerStore) -> None:
    """The exchange changed its answer, so the old one stops counting."""
    record_results(store, _reads(A=MarketEnding.NO))

    read = record_results(store, _reads(A=MarketEnding.YES))

    assert read == ResultsRead(0, 0, 1, waiting=1)
    assert _types(store) == ["MarketResolved", "SettlementReversed"]
    assert _BRIER_IF_YES in _brier(store)
    assert "RESOLUTION_CORRECTED A" in _report(store)


def test_a_result_someone_typed_in_gives_way_to_the_exchange(
    store: SqliteLedgerStore,
) -> None:
    """The exchange pays out, so its answer is the one scored."""
    store.append(
        MarketResolved(
            component="operator",
            market_ticker="A",
            outcome=ResolutionOutcome.NO,
            resolved_at=_KNOWN_BY,
            source="typed",
        )
    )

    assert record_results(store, _reads(A=MarketEnding.YES)).corrected == 1

    assert _BRIER_IF_YES in _brier(store)


def test_a_different_settling_time_alone_is_not_a_correction(
    store: SqliteLedgerStore,
) -> None:
    """The exchange may fill in times later, and the answer hasn't changed."""
    record_results(store, _reads(A=MarketEnding.NO))
    earlier = MarketResult("A", MarketEnding.NO, _KNOWN_BY - timedelta(hours=1))

    record_results(store, lambda _tickers: (earlier,))

    assert _types(store) == ["MarketResolved"]


def test_a_voided_market_is_never_scored(store: SqliteLedgerStore) -> None:
    """It is over, there was no right answer, and it is recorded once."""
    read = _reads(A=MarketEnding.VOIDED)

    assert record_results(store, read) == ResultsRead(0, 1, 0, waiting=1)
    assert record_results(store, read) == ResultsRead(0, 0, 0, waiting=1)

    fold = fold_resolutions(store.read_all())
    assert fold.resolutions == ()
    assert fold.voided == (VoidedMarket("A", _KNOWN_BY, "kalshi market listing"),)
    assert "UNDEFINED" in _brier(store)


def test_voiding_a_settled_market_takes_its_score_away(
    store: SqliteLedgerStore,
) -> None:
    """And settling it after all brings it back."""
    record_results(store, _reads(A=MarketEnding.NO))

    assert record_results(store, _reads(A=MarketEnding.VOIDED)).voided == 1
    assert "UNDEFINED" in _brier(store)
    lines = render_correction_lines(fold_resolutions(store.read_all()).corrections)
    assert lines is not None
    assert "outcome='no'" in lines
    assert "outcome='voided'" in lines

    assert record_results(store, _reads(A=MarketEnding.YES)).corrected == 1
    assert _BRIER_IF_YES in _brier(store)


def test_a_failed_read_records_nothing(store: SqliteLedgerStore) -> None:
    """The next read starts from the same place."""

    def read(_tickers: Sequence[str]) -> tuple[MarketResult, ...]:
        """Fail as the exchange does when it is down."""
        raise KalshiApiError(503)

    with pytest.raises(ResultsUnreadableError, match="503"):
        record_results(store, read)

    assert _types(store) == []


def test_the_summary_is_one_plain_line() -> None:
    """Each kind of news is counted by name."""
    assert ResultsRead(settled=2, voided=1, corrected=0, waiting=5).summary() == (
        "Results read: 2 newly settled, 0 corrected, 1 ended with no answer, "
        "5 still waiting."
    )


def _void(superseded: int | None = None, **changes: str) -> MarketVoided:
    """Build one voided-market event."""
    texts = {"market_ticker": "A", "source": "test", **changes}
    return MarketVoided(
        component="scheduler",
        superseded_sequence_number=superseded,
        resolved_at=_KNOWN_BY,
        **texts,
    )


@pytest.mark.parametrize("blank", ["market_ticker", "source"])
def test_a_voided_market_must_be_named_and_sourced(blank: str) -> None:
    """A row nobody can trace isn't evidence."""
    with pytest.raises(ValueError, match=blank):
        _void(**{blank: " "})


def test_a_second_void_that_replaces_nothing_changes_nothing(
    store: SqliteLedgerStore,
) -> None:
    """Saying the same thing twice is harmless."""
    first = store.append(_void())
    store.append(_void())

    assert fold_resolutions(store.read_all()).claim_sequence_numbers == {"A": first}


def test_a_void_that_contradicts_a_result_must_name_it(
    store: SqliteLedgerStore,
) -> None:
    """The latest row never wins just by being last."""
    record_results(store, _reads(A=MarketEnding.NO))
    store.append(_void())

    with pytest.raises(ValueError, match="MarketVoided at sequence_number=6"):
        fold_resolutions(store.read_all())


def test_a_void_that_names_the_wrong_row_is_refused(store: SqliteLedgerStore) -> None:
    """It replaces exactly the row it names, or nothing."""
    record_results(store, _reads(A=MarketEnding.NO))
    store.append(_void(superseded=2))

    with pytest.raises(ValueError, match="does not carry the current resolution"):
        fold_resolutions(store.read_all())


def test_a_voided_claim_reads_as_voided() -> None:
    """The operator commands print this when they refuse a change."""
    claim = VoidedMarket("A", _KNOWN_BY, "test")

    assert describe_resolution_claim(claim).startswith("outcome='voided' ")

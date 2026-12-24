"""``windbreak read-results``: how forecast markets ended, on the ledger (#659).

These run the real commands with one thing replaced, ``requests.Session``, which
answers from a made-up catalog in Kalshi's published shape.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from tests.kalshi_catalog import Listing, answer
from windbreak.evaluation.ingest import MarketVoided, fold_resolutions
from windbreak.ledger.events import ForecastCreated
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.main import main

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

#: What a market that settled yes shows beside its usual fields.
_SETTLED_YES = {
    "status": "finalized",
    "result": "yes",
    "close_time": "2026-12-20T12:00:00Z",
    "settlement_ts": "2026-12-21T12:00:00Z",
}


class _Reply:
    """A minimal ``requests``-shaped response."""

    def __init__(self, status_code: int, payload: Any) -> None:
        """Store the status and body.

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


class _Venue:
    """Stands in for ``requests.Session``. ``OLD`` was forecast, ``NEW`` wasn't."""

    def __init__(self) -> None:
        """Start with two open markets."""
        self.ended: dict[str, dict[str, str]] = {}
        self.refuses: set[str] = set()
        self.hosts: set[str] = set()

    def get(
        self, url: str, *, params: Mapping[str, str] | None = None, **_: object
    ) -> _Reply:
        """Answer one read.

        Args:
            url: The request URL.
            params: The query parameters.
            **_: Ignored.

        Returns:
            The reply, or a 404 for a market it refuses to talk about.
        """
        self.hosts.add(url.split("/")[2])
        query = dict(params or {})
        if self.refuses & set(query.get("tickers", "").split(",")):
            return _Reply(404, {})
        body = answer((Listing("OLD"), Listing("NEW")), url, query, datetime.now(UTC))
        for raw in body.get("markets", ()):
            raw.update(self.ended.get(raw["ticker"], {}))
        return _Reply(200, body)


@pytest.fixture
def venue(monkeypatch: pytest.MonkeyPatch) -> _Venue:
    """Replace the network, with no AI key set."""
    session = _Venue()
    monkeypatch.setattr("requests.Session", lambda: session)
    monkeypatch.setattr("windbreak.net.public_web.public_web_session", lambda: session)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    return session


@pytest.fixture
def ledger(tmp_path: Path) -> Path:
    """Write a ledger holding one forecast, on ``OLD``."""
    path = tmp_path / "ledger.db"
    store = SqliteLedgerStore(path)
    store.append(
        ForecastCreated(
            component="scheduler",
            forecast_id="f1",
            market_ticker="OLD",
            probability_ppm=250_000,
            eligible_for_live=False,
            abstention_reason=None,
            research_cost_micros=0,
            market_price_baseline_pips=5_000,
        )
    )
    store.close()
    return path


def _claims(path: Path) -> dict[str, str]:
    """Return each settled market's outcome, as the ledger has it."""
    store = SqliteLedgerStore(path)
    try:
        fold = fold_resolutions(store.read_all())
    finally:
        store.close()
    return {found.market_ticker: found.outcome.value for found in fold.resolutions}


def _forecast(path: Path) -> int:
    """Run ``windbreak forecast`` on the market that has no forecast yet."""
    reports = str(path.parent / "reports")
    return main(
        [
            "forecast",
            "--ticker",
            "NEW",
            "--ledger-path",
            str(path),
            "--report-dir",
            reports,
        ]
    )


def test_a_settled_market_is_recorded_from_the_real_exchange(
    venue: _Venue, ledger: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nobody types the result in, and pretend prices are never consulted."""
    venue.ended["OLD"] = _SETTLED_YES

    assert main(["read-results", "--ledger-path", str(ledger)]) == 0

    assert _claims(ledger) == {"OLD": "yes"}
    assert venue.hosts == {"api.elections.kalshi.com"}
    assert capsys.readouterr().out == (
        "Results read: 1 newly settled, 0 corrected, 0 ended with no answer, "
        "0 still waiting.\n"
    )


def test_forecasting_reads_results_too(
    venue: _Venue, ledger: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One command on a timer is enough, and its note is unchanged."""
    venue.ended["OLD"] = _SETTLED_YES

    assert _forecast(ledger) == 0

    assert _claims(ledger) == {"OLD": "yes"}
    assert capsys.readouterr().out == "Will NEW happen? No forecast: AI unavailable.\n"


def test_unreadable_results_do_not_stop_a_forecast(
    venue: _Venue, ledger: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The next run picks them up."""
    venue.refuses.add("OLD")

    assert _forecast(ledger) == 0

    assert _claims(ledger) == {}
    assert "No forecast: AI unavailable." in capsys.readouterr().out


def test_unreadable_results_fail_the_command_that_reads_them(
    venue: _Venue, ledger: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """It has nothing else to do, so it says it didn't."""
    venue.refuses.add("OLD")

    assert main(["read-results", "--ledger-path", str(ledger)]) == 1

    assert capsys.readouterr().out == ""


def test_a_mistyped_ledger_is_not_created(venue: _Venue, tmp_path: Path) -> None:
    """An empty new ledger would report that nothing is waiting."""
    missing = tmp_path / "typo.db"

    assert main(["read-results", "--ledger-path", str(missing)]) == 1

    assert not missing.exists()
    assert venue.hosts == set()


def test_a_bad_configuration_file_fails(venue: _Venue, ledger: Path) -> None:
    """The same refusal every other command gives."""
    config = str(ledger.parent / "missing.yaml")

    assert main(["read-results", "--ledger-path", str(ledger), "--config", config]) == 1

    assert venue.hosts == set()


def test_typing_in_a_result_over_a_voided_market_is_refused(ledger: Path) -> None:
    """It would leave a ledger the weekly report can't read. Correcting it works."""
    store = SqliteLedgerStore(ledger)
    row = store.append(
        MarketVoided(
            component="scheduler",
            market_ticker="OLD",
            superseded_sequence_number=None,
            resolved_at=datetime(2026, 12, 20, tzinfo=UTC),
            source="test",
        )
    )
    store.close()
    claim = ["--ledger-path", str(ledger), "--market-ticker", "OLD"]
    claim += ["--outcome", "no", "--source", "notice"]
    claim += ["--resolved-at", "2026-12-20T12:00:00+00:00"]

    assert main(["ingest-resolution", *claim]) == 1
    assert _claims(ledger) == {}

    named = ["--superseded-sequence-number", str(row)]
    assert main(["correct-resolution", *claim, *named]) == 0
    assert _claims(ledger) == {"OLD": "no"}


def test_the_row_says_where_the_result_came_from(venue: _Venue, ledger: Path) -> None:
    """An outcome on a permanent record has to be traceable."""
    venue.ended["OLD"] = _SETTLED_YES
    main(["read-results", "--ledger-path", str(ledger)])
    store = SqliteLedgerStore(ledger)
    try:
        last = store.read_all()[-1]
    finally:
        store.close()

    assert last.component == "scheduler"
    assert json.loads(last.payload_json)["data"] == {
        "market_ticker": "OLD",
        "outcome": "yes",
        "resolved_at": "2026-12-20T12:00:00.000000Z",
        "source": "kalshi market listing",
    }

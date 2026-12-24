"""A live market is bet on only in a category the owner has stated (issue #667).

These run the shipped command with ``--paper-live-ticker`` against a made-up
Kalshi, in its published shape, with the committed research and vote recordings.
Real prices would go in and paper money comes out, so this is the whole path a
first live-price paper bet takes.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Any

import pytest

from tests.hermetic_demo import DEMO_BOOKS, DEMO_CORPUS, SHIPPED_CASSETTE, TICKER
from tests.kalshi_catalog import Listing, answer
from windbreak.connector.resilience import build_default_resilient_caller
from windbreak.main import main

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

#: The market the recordings answer, at the price the recorded one had.
_LISTING = Listing(
    TICKER,
    category="Economics",
    book={
        "orderbook_fp": {
            "yes_dollars": [["0.0900", "1000.00"]],
            "no_dollars": [["0.9000", "1000.00"]],
        }
    },
)

#: The owner's statement, as it is written in the settings file.
_STATED = """\
exchange:
  trading_permission:
    categories: [{category}]
    stated_by: owner
    stated_at: "2026-12-01T09:00:00-08:00"
"""

_REFUSAL = "the owner hasn't stated they may trade this market's category"


class _Reply:
    """A minimal ``requests``-shaped success."""

    status_code = 200

    def __init__(self, payload: Any) -> None:
        """Store the body.

        Args:
            payload: The JSON body.
        """
        self.headers: dict[str, str] = {}
        self._payload = payload

    def json(self) -> Any:
        """Return the body."""
        return self._payload


class _Venue:
    """Stands in for ``requests.Session``, serving the one market."""

    def get(
        self, url: str, *, params: Mapping[str, str] | None = None, **_: object
    ) -> _Reply:
        """Answer one read.

        Args:
            url: The request URL.
            params: The query parameters.
            **_: Ignored.

        Returns:
            The reply.
        """
        if "/series/" in url:
            fees = {"maker_fee_bps": 0, "taker_fee_bps": 700, "settlement_fee_bps": 0}
            series = {"ticker": "MKT", "fee_schedule_id": "s", "fee_type": "quadratic"}
            return _Reply({"series": {**series, **fees}})
        body = answer((_LISTING,), url, dict(params or {}), datetime.now(UTC))
        for raw in body.get("markets", ()):
            raw["title"] = "Hermetic demonstration market"
        return _Reply(body)


@pytest.fixture(autouse=True)
def _venue(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the network, and the wait between questions that spares it."""
    monkeypatch.setattr("requests.Session", _Venue)
    monkeypatch.setattr(
        "windbreak.connector.kalshi.client.build_default_resilient_caller",
        partial(build_default_resilient_caller, sleeper=lambda _: None),
    )


def _run(
    tmp_path: Path,
    permission: str,
    *,
    which: tuple[str, ...] = ("--paper-live-ticker", TICKER),
) -> int:
    """Run two beats of the paper loop on the live market.

    Args:
        tmp_path: Where the run keeps its files.
        permission: The ``exchange`` section of the settings, or nothing.
        which: The flag that says which markets to trade.

    Returns:
        The exit code.
    """
    config = tmp_path / "config.yaml"
    config.write_text(
        f"{permission}"
        "forecast:\n"
        f'  replay_corpus: {{mode: replay, corpus_dir: "{DEMO_CORPUS}"}}\n'
        "correlation:\n"
        "  tags:\n"
        f"    - ticker: {TICKER}\n"
        "      bucket_ids: [fed-policy]\n"
        '      tagged_at: "2026-12-01T00:00:00+00:00"\n'
        f"ops: {{state_dir: {tmp_path / 'state'}}}\n",
        encoding="utf-8",
    )
    argv = ["run", "--process", "pipeline", "--max-beats", "2"]
    argv += ["--heartbeat-interval", "0", "--config", str(config)]
    argv += ["--paper-books-dir", str(DEMO_BOOKS), *which]
    argv += ["--cassette-path", str(SHIPPED_CASSETTE)]
    argv += ["--ledger-path", str(tmp_path / "ledger.db")]
    argv += ["--report-dir", str(tmp_path / "report")]
    return main(argv)


def _rows(tmp_path: Path, event_type: str) -> list[dict[str, Any]]:
    """Return one type of row off the run's ledger, in order."""
    connection = sqlite3.connect(tmp_path / "ledger.db")
    try:
        found = connection.execute(
            "SELECT payload_json FROM ledger WHERE event_type = ? "
            "ORDER BY sequence_number",
            (event_type,),
        ).fetchall()
    finally:
        connection.close()
    return [json.loads(row[0])["data"] for row in found]


def test_a_stated_category_is_bet_on(tmp_path: Path) -> None:
    """A real price in, a paper fill out, with no provider track record needed."""
    assert _run(tmp_path, _STATED.format(category="economics")) == 0

    approved = _rows(tmp_path, "IntentApproved")
    assert approved
    assert all(row["reasons"] == [] for row in approved)
    assert _rows(tmp_path, "OrderTransitionLedgered") != []
    assert _rows(tmp_path, "ProviderGateHeld") == []


class _AtOnce:
    """A thread that has done its work by the time it has started."""

    def __init__(self, target: Callable[[], None], **_: object) -> None:
        """Store the work."""
        self._target = target

    def start(self) -> None:
        """Do it."""
        self._target()

    def is_alive(self) -> bool:
        """Return that it's over."""
        return False


def test_a_run_with_no_market_named_finds_it_and_bets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shipped command, given only ``--paper-live`` (issue #738)."""
    monkeypatch.setattr("windbreak.scheduler.market_finder.threading.Thread", _AtOnce)
    stated = _STATED.format(category="economics")

    assert _run(tmp_path, stated, which=("--paper-live",)) == 0

    [found] = _rows(tmp_path, "MarketListBuilt")
    assert found["picked"] == [TICKER]
    assert _rows(tmp_path, "FillAccounted") != []


@pytest.mark.parametrize("permission", ["", _STATED.format(category="Politics")])
def test_an_unstated_category_is_refused_with_the_reason(
    tmp_path: Path, permission: str
) -> None:
    """The forecast still happens. The bet doesn't, and the ledger says why."""
    assert _run(tmp_path, permission) == 0

    assert _rows(tmp_path, "ForecastCreated") != []
    assert _rows(tmp_path, "IntentApproved") == []
    vetoes = [row["reasons"] for row in _rows(tmp_path, "IntentVetoed")]
    assert vetoes
    assert all(any(_REFUSAL in reason for reason in reasons) for reasons in vetoes)


def test_the_ledger_records_who_stated_it_and_when(tmp_path: Path) -> None:
    """The statement is part of the permanent record, exactly as written."""
    _run(tmp_path, _STATED.format(category="Economics"))

    recorded = json.dumps(_rows(tmp_path, "ConfigLoaded"))

    assert "exchange.trading_permission.stated_by" in recorded
    assert "2026-12-01T09:00:00-08:00" in recorded
    assert "Economics" in recorded


def test_startup_says_when_nothing_is_stated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The owner hears it now, not after a week of refused bets."""
    _run(tmp_path, "")

    logged = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    (line,) = [entry for entry in logged if "trading permission" in entry["msg"]]
    assert line["level"] == "WARNING"
    assert "every bet on a live market will be refused" in line["msg"]


def test_an_incomplete_statement_stops_the_run(tmp_path: Path) -> None:
    """A permission nobody signed for is a mistake to fix, not one to guess at."""
    unsigned = "exchange:\n  trading_permission: {categories: [Economics]}\n"

    with pytest.raises(ValueError, match=r"trading_permission\.stated_by"):
        _run(tmp_path, unsigned)

    assert _rows(tmp_path, "ForecastCreated") == []

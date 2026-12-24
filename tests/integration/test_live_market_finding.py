"""A live paper run with no market named finds its own (issue #738)."""

from __future__ import annotations

import threading
from random import Random
from typing import TYPE_CHECKING, Any, Final

import pytest

from tests.forecast.test_records import _record
from tests.kalshi_catalog import THIN_BOOK, Listing
from tests.live_story import DAY, HOUR, LiveVenue, build_live, connect, rows
from tests.savings_story import StoryClock
from windbreak.connector.kalshi.client import KalshiApiError
from windbreak.connector.resilience import build_default_resilient_caller
from windbreak.riskkernel.modes import Mode
from windbreak.scheduler import loop
from windbreak.scheduler.loop import run_single_tick

if TYPE_CHECKING:
    from pathlib import Path

    from windbreak.scheduler.loop import PaperTickDeps

_DOLLAR: Final = 1_000_000


def _busy(ticker: str, contracts: int, **facts: Any) -> Listing:
    """Return a market with this much trading."""
    return Listing(ticker, contracts=contracts, **facts)


@pytest.fixture
def clock() -> StoryClock:
    """Provide the clock every stage reads."""
    return StoryClock()


def _beats(
    deps: PaperTickDeps, clock: StoryClock, count: int, *, every: int = 5
) -> None:
    """Run some beats, waiting between them."""
    for beat in range(1, count + 1):
        run_single_tick(deps, beat=beat)
        clock.now += every


def _held(deps: PaperTickDeps) -> set[str]:
    """Return the markets with an open bet."""
    return {position.ticker for position in deps.exchange.get_positions()}


def test_it_bets_on_the_busiest_markets_that_pass_the_filters(
    tmp_path: Path, clock: StoryClock
) -> None:
    """The same filters, and the same order, as ``windbreak forecast``."""
    venue = LiveVenue(
        _busy("GAME", 90_000, category="Sports"),
        _busy("FAR", 80_000, settles_in_days=90),
        _busy("THIN", 70_000, book=THIN_BOOK),
        _busy("QUIET", 1),
        _busy("A", 20_000),
        _busy("B", 30_000),
        _busy("C", 10_000),
    )
    deps = build_live(tmp_path, clock, venue)

    _beats(deps, clock, 4)

    assert _held(deps) == {"A", "B"}
    [row] = rows(deps, "MarketListBuilt")
    assert (row["listed"], row["picked"]) == (7, ["B", "A"])
    assert venue.whole_lists_read() == 1
    assert deps.kernel.mode is Mode.PAPER


def test_it_moves_on_when_a_market_closes(tmp_path: Path, clock: StoryClock) -> None:
    """Within the hour, with nobody naming the next one."""
    venue = LiveVenue(_busy("A", 30_000), _busy("B", 20_000), _busy("C", 10_000))
    deps = build_live(tmp_path, clock, venue)
    _beats(deps, clock, 4)

    venue.close("A")
    _beats(deps, clock, 4)
    assert _held(deps) == {"A", "B"}
    clock.now += HOUR
    _beats(deps, clock, 4)

    assert _held(deps) == {"A", "B", "C"}


def test_each_day_brings_that_day_s_busiest(tmp_path: Path, clock: StoryClock) -> None:
    """It doesn't spend the month on the first markets it met."""
    venue = LiveVenue(_busy("A", 30_000), _busy("B", 20_000))
    deps = build_live(tmp_path, clock, venue, most=1)
    _beats(deps, clock, 2)

    venue.replace("B", contracts=40_000)
    clock.now += DAY
    _beats(deps, clock, 2)

    assert [row["picked"] for row in rows(deps, "MarketListBuilt")] == [["A"], ["B"]]
    assert _held(deps) == {"A", "B"}


def test_a_bet_is_followed_to_its_payout_after_its_market_is_dropped(
    tmp_path: Path, clock: StoryClock
) -> None:
    """It still counts as held, and it pays when the exchange says it won."""
    venue = LiveVenue(_busy("A", 30_000), _busy("B", 20_000))
    deps = build_live(tmp_path, clock, venue, most=1)
    _beats(deps, clock, 2)
    venue.replace("A", contracts=1)
    clock.now += DAY
    _beats(deps, clock, 2)
    [at_the_end] = rows(deps, "PositionsSnapshotRecorded")[-1:]
    assert {row["ticker"] for row in at_the_end["positions"]} == {"A", "B"}

    venue.close("A", "yes")
    _beats(deps, clock, 1)

    [paid] = rows(deps, "SettlementAccounted")
    assert (paid["ticker"], paid["result"]) == ("A", "yes")
    assert paid["cash_delta_micros"] > 0
    assert _held(deps) == {"B"}
    assert rows(deps, "VerificationMismatch") == []


def test_a_restart_picks_up_every_open_bet(tmp_path: Path, clock: StoryClock) -> None:
    """Wherever each market is by then."""
    venue = LiveVenue(_busy("A", 30_000), _busy("B", 20_000), _busy("C", 10_000))
    before = build_live(tmp_path, clock, venue)
    _beats(before, clock, 4)
    venue.close("A")
    venue.replace("B", contracts=1)

    after = build_live(tmp_path, clock, venue)
    assert after.exchange.get_positions() == before.exchange.get_positions()
    _beats(after, clock, 2)
    assert _held(after) == {"A", "B", "C"}
    venue.close("A", "no")
    venue.close("B", "yes")
    _beats(after, clock, 1)

    paid = {row["ticker"]: row["result"] for row in rows(after, "SettlementAccounted")}
    assert paid == {"A": "no", "B": "yes"}
    assert _held(after) == {"C"}
    assert after.kernel.mode is Mode.PAPER


def test_naming_one_market_still_trades_only_that_one(
    tmp_path: Path, clock: StoryClock
) -> None:
    """The whole list is never read."""
    venue = LiveVenue(_busy("A", 30_000), _busy("B", 20_000))
    deps = build_live(tmp_path, clock, venue, ticker="B")

    _beats(deps, clock, 3)

    assert _held(deps) == {"B"}
    assert venue.whole_lists_read() == 0
    assert rows(deps, "MarketListBuilt") == []


def test_rival_outcomes_are_looked_at_together(
    tmp_path: Path, clock: StoryClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of three, only one can happen, so all are added up before a bet (#654)."""
    venue = LiveVenue(_busy("A", 30_000), _busy("B", 20_000), _busy("X", 25_000))
    served = venue.get

    def one_event(url: str, **kwargs: Any) -> Any:
        """Put A and B under the one event of which only one can happen."""
        params = dict(kwargs.get("params") or {})
        if params.get("tickers") == "ONE":
            kwargs["params"] = {**params, "tickers": "A-E"}
        reply = served(url, **kwargs)
        body = reply.json()
        for raw in (*body.get("markets", ()), *body.get("events", ())):
            if raw["event_ticker"] in {"A-E", "B-E"}:
                raw["event_ticker"] = "ONE"
        for raw in body.get("events", ()):
            raw["mutually_exclusive"] = raw["event_ticker"] == "ONE"
        return reply

    monkeypatch.setattr(venue, "get", one_event)
    deps = build_live(tmp_path, clock, venue, most=3)

    first = run_single_tick(deps, beat=1)

    assert set(first.candidate_tickers) == {"A", "B"}
    [compared] = rows(deps, "OutcomesCompared")
    assert set(compared["forecasts_ppm"]) == {"A", "B"}
    assert None not in compared["forecasts_ppm"].values()
    # Two near-certain rivals can't both be right.
    assert _held(deps) == set()


def test_a_beat_asks_the_exchange_no_more_when_more_bets_are_open(
    tmp_path: Path, clock: StoryClock
) -> None:
    """Kalshi is asked once a second, so a beat's questions can't grow with them."""

    def asked_in_three_beats(markets: int) -> int:
        """Return what three beats ask once this many bets are open."""
        venue = LiveVenue(
            *(_busy(f"M{number}", 10_000 + number) for number in range(markets))
        )
        folder = tmp_path / str(markets)
        folder.mkdir()
        now = StoryClock()
        deps = build_live(folder, now, venue, most=markets)
        _beats(deps, now, markets * 2)
        assert len(_held(deps)) == markets
        # Past the hour a forecast stands for, so what is left is looking after them.
        now.now += 2 * HOUR
        _beats(deps, now, 1)
        venue.calls.clear()
        _beats(deps, now, 3)
        return len(venue.calls)

    assert asked_in_three_beats(8) == asked_in_three_beats(4)


def test_the_price_is_still_fresh_when_the_bet_is_decided(
    tmp_path: Path, clock: StoryClock
) -> None:
    """At the real pace of one question a second, with bets already open."""

    def wait(seconds: int) -> None:
        """Let the time a question waits for its turn pass."""
        clock.now += seconds

    venue = LiveVenue(*(_busy(f"M{number}", 10_000 + number) for number in range(6)))
    paced = build_default_resilient_caller(clock=clock, sleeper=wait, rng=Random(1))
    deps = build_live(
        tmp_path, clock, venue, most=6, market_data=connect(venue, clock, paced)
    )

    _beats(deps, clock, 12)

    assert len(_held(deps)) == 6


def test_the_list_is_read_beside_the_loop(tmp_path: Path, clock: StoryClock) -> None:
    """Beats go on while it is read, so the off switch is still looked for."""
    venue = LiveVenue(_busy("A", 30_000))
    may_answer = threading.Event()
    view = connect(venue, clock)

    class Slow:
        """A list that takes as long as the test likes."""

        get_order_book = view.get_order_book

        def list_markets(self) -> Any:
            """Wait to be let go, then list."""
            assert may_answer.wait(timeout=30)
            return view.list_markets()

    deps = build_live(tmp_path, clock, venue, catalog=Slow())
    waiting = [run_single_tick(deps, beat=beat) for beat in (1, 2)]
    assert [outcome.candidate_tickers for outcome in waiting] == [(), ()]
    assert len(rows(deps, "ModeHeartbeat")) == 2

    may_answer.set()
    assert deps.finder is not None
    deps.finder.wait()
    after = run_single_tick(deps, beat=3)

    assert after.candidate_tickers == ("A",)
    assert after.filled_centis > 0


def test_a_list_that_can_t_be_read_leaves_the_markets_it_has(
    tmp_path: Path, clock: StoryClock, caplog: pytest.LogCaptureFixture
) -> None:
    """It says so, goes on with them, and tries again an hour later."""
    venue = LiveVenue(_busy("A", 30_000), _busy("B", 20_000))
    deps = build_live(tmp_path, clock, venue, most=1)
    _beats(deps, clock, 1)
    venue.list_is_down = True
    clock.now += DAY

    during = run_single_tick(deps, beat=2)
    run_single_tick(deps, beat=3)

    assert during.candidate_tickers == ("A",)
    assert venue.whole_lists_read() == 2
    assert "couldn't read the exchange's list of markets" in caplog.text
    venue.list_is_down = False
    venue.replace("B", contracts=40_000)
    clock.now += HOUR
    assert run_single_tick(deps, beat=4).candidate_tickers == ("B",)


def test_with_no_markets_yet_an_unreadable_list_fails_the_beat(
    tmp_path: Path, clock: StoryClock
) -> None:
    """There is nothing to go on with, so the owner hears of it, and it retries."""
    venue = LiveVenue(_busy("A", 30_000))
    venue.list_is_down = True
    deps = build_live(tmp_path, clock, venue)

    for beat in (1, 2):
        with pytest.raises(KalshiApiError):
            run_single_tick(deps, beat=beat)
    venue.list_is_down = False

    assert run_single_tick(deps, beat=3).filled_centis > 0


def test_a_month_of_ever_new_markets_stays_inside_the_ai_budget(
    tmp_path: Path, clock: StoryClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ten new markets a day want more than $30 buys. It spreads the $30 out."""
    clock.now += 17 * DAY  # February 1st, 08:00 UTC.
    venue = LiveVenue(
        *(
            _busy(f"D{day}N{number}", 10_000 + 100 * day, settles_in_days=70)
            for day in range(28)
            for number in range(10)
        )
    )
    bought: list[int] = []

    def bill(deps: Any, candidate: Any, created_at: Any, **_: object) -> Any:
        """Charge a dollar in place of asking the AI."""
        deps.budget.ensure_day_open(at=created_at)
        deps.budget.charge_forecast(
            _DOLLAR, market_ticker=candidate.ticker, at=created_at
        )
        bought.append(created_at.day)
        return _record(market_ticker=candidate.ticker, created_at=created_at)

    monkeypatch.setattr(loop, "_forecast_stage", bill)
    monkeypatch.setattr(loop, "_label_stage", lambda *_: None)
    deps = build_live(tmp_path, clock, venue, most=10)

    for day in range(28):
        for number in range(10):
            venue.replace(f"D{day}N{number}", contracts=90_000 + day)
        _beats(deps, clock, 12, every=5)
        clock.now += DAY - 60

    assert 25 <= len(bought) <= 30
    assert max(bought.count(day) for day in range(1, 29)) <= 2
    assert max(bought) >= 27

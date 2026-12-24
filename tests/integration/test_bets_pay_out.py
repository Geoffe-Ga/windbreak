"""However a bet ends, the books match and the run goes on (issue #664).

Driven through the real paper tick on the savings story's recordings, with the
first market's result changed to suit each case.
"""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from tests.savings_story import (
    FIRST_MARKET,
    NEXT_MARKET,
    PAYDAY_MICROS,
    STORY_BOOKS,
    StoryClock,
    build_story,
)
from windbreak.connector.account_history import ACCOUNT_HISTORY_FILENAME
from windbreak.connector.kalshi.results import MarketEnding, MarketResult
from windbreak.connector.paper import PaperExchange
from windbreak.reports.statement import build_statement
from windbreak.riskkernel.modes import Mode
from windbreak.scheduler.loop import run_single_tick

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from windbreak.scheduler.loop import PaperTickDeps

#: Two instants of the recording, one and two seconds in.
ONE_SECOND_IN = "2025-01-01T00:00:01.000000Z"
TWO_SECONDS_IN = "2025-01-01T00:00:02.000000Z"

#: The ways the first market can end, and be corrected.
YES_WON = {"result": "yes", "at": ONE_SECOND_IN}
NO_WON = {"result": "no", "at": ONE_SECOND_IN}
VOIDED = {"result": "void", "yes_pays": 4_700, "at": ONE_SECOND_IN}
CORRECTED_TO_NO = {"result": "no", "at": TWO_SECONDS_IN}
CORRECTED_TO_YES = {"result": "yes", "at": TWO_SECONDS_IN}


def _story_ending(
    tmp_path: Path,
    clock: StoryClock,
    *results: dict[str, object],
    leaving: int = 0,
) -> PaperTickDeps:
    """Wire the story with these results for the first market.

    Args:
        tmp_path: The test's own folder.
        clock: The clock every stage reads.
        results: The first market's results, in order.
        leaving: Money moved out one second in, in micros.
    """
    books = tmp_path / "books"
    shutil.copytree(STORY_BOOKS, books)
    path = books / ACCOUNT_HISTORY_FILENAME
    history = json.loads(path.read_text(encoding="utf-8"))
    history["results"] = [{"ticker": FIRST_MARKET, **result} for result in results]
    if leaving:
        history["cash"].append(
            {"id": "out", "kind": "transfer", "amount": -leaving, "at": ONE_SECOND_IN}
        )
    path.write_text(json.dumps(history), encoding="utf-8")
    return build_story(tmp_path, clock, books=books)


def _payloads(deps: PaperTickDeps, event_type: str) -> list[dict[str, object]]:
    """Return every ledgered payload of one kind, oldest first."""
    return [
        json.loads(record.payload_json)["data"]
        for record in deps.store.read_all()
        if record.event_type == event_type
    ]


@pytest.mark.parametrize(
    ("results", "paid_per_centi"),
    [
        ([YES_WON], 10_000),
        ([NO_WON], 0),
        ([VOIDED], 4_700),
        ([YES_WON, CORRECTED_TO_NO], 0),
        ([NO_WON, CORRECTED_TO_YES], 10_000),
        ([VOIDED, CORRECTED_TO_YES], 10_000),
    ],
)
def test_every_ending_leaves_the_books_matching(
    tmp_path: Path, results: list[dict[str, object]], paid_per_centi: int
) -> None:
    """Won, lost, voided or corrected: every check of the books passes."""
    clock = StoryClock()
    deps = _story_ending(tmp_path, clock, *results)
    run_single_tick(deps, beat=1)
    bought = run_single_tick(deps, beat=2).filled_centis
    assert bought > 0
    clock.now += 1
    run_single_tick(deps, beat=3)
    clock.now += 1
    run_single_tick(deps, beat=4)
    run_single_tick(deps, beat=5)

    assert _payloads(deps, "VerificationMismatch") == []
    assert deps.kernel.mode is Mode.PAPER
    assert FIRST_MARKET not in [p.ticker for p in deps.exchange.get_positions()]
    statement = build_statement(deps.store.read_all())
    assert statement is not None
    assert statement.paid_out_micros == bought * paid_per_centi
    assert statement.bets_settled == 1
    assert statement.cash_micros == deps.exchange.get_balances().available.value


def test_winnings_can_be_bet_on_the_tick_that_sees_them(tmp_path: Path) -> None:
    """With everything else moved out, only the winnings can pay for a bet."""
    clock = StoryClock()
    deps = _story_ending(tmp_path, clock, YES_WON, leaving=PAYDAY_MICROS - 5_000_000)
    run_single_tick(deps, beat=1)
    run_single_tick(deps, beat=2)
    clock.now += 1

    paid = run_single_tick(deps, beat=3)

    assert paid.filled_centis > 0
    assert [p.ticker for p in deps.exchange.get_positions()] == [NEXT_MARKET]


def test_a_payout_taken_back_after_the_money_left_stops_bets_not_the_run(
    tmp_path: Path,
) -> None:
    """An account below zero makes no bets, and nothing falls over."""
    clock = StoryClock()
    deps = _story_ending(
        tmp_path, clock, YES_WON, CORRECTED_TO_NO, leaving=PAYDAY_MICROS + 10_000_000
    )
    run_single_tick(deps, beat=1)
    run_single_tick(deps, beat=2)
    clock.now += 1
    run_single_tick(deps, beat=3)
    clock.now += 1

    short = run_single_tick(deps, beat=4)

    assert deps.exchange.get_balances().available.value < 0
    assert short.filled_centis == 0
    assert not short.kernel_halted


def test_an_order_left_waiting_goes_with_its_market_and_betting_goes_on(
    tmp_path: Path,
) -> None:
    """The part of a bet nobody would sell is dropped when the market settles."""
    clock = StoryClock()
    deps = _story_ending(tmp_path, clock, YES_WON)
    run_single_tick(deps, beat=1)
    as_shown = deps.exchange.max_participation_ppm
    deps.exchange.max_participation_ppm = as_shown // 100
    run_single_tick(deps, beat=2)
    deps.exchange.max_participation_ppm = as_shown
    [waiting] = deps.exchange.get_open_orders()
    clock.now += 1

    settled = run_single_tick(deps, beat=3)

    assert settled.filled_centis > 0
    assert [p.ticker for p in deps.exchange.get_positions()] == [NEXT_MARKET]
    assert waiting not in deps.exchange.get_open_orders()
    [entry] = _payloads(deps, "SettlementAccounted")
    assert entry["released_order_ids"] == [waiting.id]
    assert _payloads(deps, "VerificationMismatch") == []
    assert _payloads(deps, "ReconciliationHalted") == []
    assert deps.gateway.accepting_approvals


class _LiveStory:
    """The story's first market, read as a live venue that names its result."""

    def __init__(self, clock: StoryClock) -> None:
        """Serve the recorded market, which hasn't ended yet."""
        self._clock = clock
        self._recorded = PaperExchange.from_fixture_dir(
            STORY_BOOKS, clock=self._now, replay_anchor=self._now()
        )
        self.ending = MarketEnding.STILL_OPEN
        self.list_markets = self._recorded.list_markets
        self.get_market = self._recorded.get_market
        self.get_order_book = self._recorded.get_order_book
        self.get_exchange_status = self._recorded.get_exchange_status
        self.get_fee_model = self._recorded.get_fee_model

    def _now(self) -> datetime:
        """Return the story's clock as an instant."""
        return datetime.fromtimestamp(self._clock(), UTC)

    def get_exchange_time(self) -> datetime:
        """Return a venue clock that agrees with the story's."""
        return self._now()

    def get_market_results(self, tickers: Sequence[str]) -> tuple[MarketResult, ...]:
        """Say how each market asked about ended."""
        return tuple(MarketResult(t, self.ending, self._now()) for t in tickers)


def test_a_bet_on_live_prices_is_paid_when_the_venue_says_so(tmp_path: Path) -> None:
    """A real result reaches the pretend account, and the books still match."""
    clock = StoryClock()
    books = tmp_path / "books"
    shutil.copytree(STORY_BOOKS, books)
    balances = json.loads((books / "balances.json").read_text(encoding="utf-8"))
    balances.update(total=PAYDAY_MICROS, available=PAYDAY_MICROS)
    (books / "balances.json").write_text(json.dumps(balances), encoding="utf-8")
    venue = _LiveStory(clock)
    deps = build_story(tmp_path, clock, books=books, market_data=venue)
    run_single_tick(deps, beat=1)
    bought = run_single_tick(deps, beat=2)
    assert bought.filled_centis > 0

    venue.ending = MarketEnding.YES
    paid = run_single_tick(deps, beat=3)

    assert paid.candidate_tickers == ()
    [entry] = _payloads(deps, "SettlementAccounted")
    assert entry["cash_delta_micros"] == bought.filled_centis * 10_000
    assert paid.equity_micros == deps.exchange.get_balances().available.value
    assert _payloads(deps, "VerificationMismatch") == []
    assert deps.kernel.mode is Mode.PAPER

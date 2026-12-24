"""One payday, one bet, one payout, one statement (issue #662).

The savings plan's whole story in pretend money, driven through the real paper
tick on recorded prices: the account opens with nothing, a payday arrives, the
loop bets, the bet wins and pays, and the next bet is bigger because of it.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from tests.savings_story import (
    FIRST_MARKET,
    NEXT_MARKET,
    PAYDAY_MICROS,
    StoryClock,
    build_story,
)
from windbreak.main import main
from windbreak.reports.statement import build_statement, render_statement
from windbreak.riskkernel.modes import Mode
from windbreak.scheduler.loop import run_single_tick

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from windbreak.scheduler.loop import PaperTickDeps

#: One whole contract, in contract-centis, and what it pays when it wins.
CENTIS_PER_CONTRACT = 100
WIN_MICROS_PER_CENTI = 10_000

#: The share of the account one bet may use, as the settings ship it.
ONE_BET_SHARE_PPM = 20_000


def _payloads(deps: PaperTickDeps, event_type: str) -> list[dict[str, object]]:
    """Return every ledgered payload of one kind, oldest first."""
    return [
        json.loads(record.payload_json)["data"]
        for record in deps.store.read_all()
        if record.event_type == event_type
    ]


def _tell_the_story(tmp_path: Path) -> PaperTickDeps:
    """Run the story's three ticks and return the wired loop afterwards."""
    clock = StoryClock()
    deps = build_story(tmp_path, clock)
    run_single_tick(deps, beat=1)
    clock.now += 1
    run_single_tick(deps, beat=2)
    run_single_tick(deps, beat=3)
    return deps


def test_a_payday_a_bet_a_win_and_a_second_bet_from_the_winnings(
    tmp_path: Path,
) -> None:
    """The story runs from $0 and never halts."""
    clock = StoryClock()
    deps = build_story(tmp_path, clock)
    assert deps.exchange.get_balances().available.value == 0

    first = run_single_tick(deps, beat=1)
    assert first.filled_centis > 0
    assert [p.ticker for p in deps.exchange.get_positions()] == [FIRST_MARKET]

    clock.now += 1
    second = run_single_tick(deps, beat=2)
    winnings = first.filled_centis * WIN_MICROS_PER_CENTI
    assert second.candidate_tickers == (NEXT_MARKET,)
    assert second.filled_centis > first.filled_centis
    assert [p.ticker for p in deps.exchange.get_positions()] == [NEXT_MARKET]

    third = run_single_tick(deps, beat=3)
    assert third.equity_micros > PAYDAY_MICROS + winnings - winnings // 4
    ticks = (first, second, third)
    assert not any(tick.kernel_halted for tick in ticks)
    assert deps.kernel.mode is Mode.PAPER
    deps.store.verify_chain()


def test_the_second_bet_is_more_than_the_payday_alone_allows(tmp_path: Path) -> None:
    """Without the winnings the second bet would break the one-bet limit."""
    deps = _tell_the_story(tmp_path)

    first, *_, last = _payloads(deps, "FillAccounted")
    limit_on_the_payday = PAYDAY_MICROS * ONE_BET_SHARE_PPM // 1_000_000

    assert first["ticker"] == FIRST_MARKET
    assert last["ticker"] == NEXT_MARKET
    spent_on_next = -sum(
        int(str(fill["cash_delta_micros"]))
        for fill in _payloads(deps, "FillAccounted")
        if fill["ticker"] == NEXT_MARKET
    )
    assert spent_on_next > limit_on_the_payday


def test_money_set_aside_for_a_bet_is_let_go_once_the_account_shows_it(
    tmp_path: Path,
) -> None:
    """A bet is counted against the account once, not twice (issue #662)."""
    clock = StoryClock()
    deps = build_story(tmp_path, clock)
    run_single_tick(deps, beat=1)
    assert deps.reservations.total_reserved().value > 0

    run_single_tick(deps, beat=2)

    [released] = _payloads(deps, "ReservationReleased")
    assert released["reason"] == "the verified balance shows it"


def test_money_stays_set_aside_while_the_account_can_t_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is let go until a reading shows where it went."""
    clock = StoryClock()
    deps = build_story(tmp_path, clock)
    run_single_tick(deps, beat=1)
    held = deps.reservations.total_reserved()

    def refuse() -> None:
        """Fail the way a dropped connection does."""
        raise OSError("the connection was reset")

    monkeypatch.setattr(deps.exchange, "get_balance_semantics", refuse)

    run_single_tick(deps, beat=2)

    assert deps.kernel.mode is Mode.PAPER
    assert held.value > 0
    assert deps.reservations.total_reserved() == held


def test_the_books_match_the_account_on_every_tick(tmp_path: Path) -> None:
    """The payday and the payout are booked, so every check of the books passes."""
    deps = _tell_the_story(tmp_path)

    assert len(_payloads(deps, "VerificationPassed")) == 3
    assert _payloads(deps, "VerificationMismatch") == []
    assert _payloads(deps, "CashMovementAccounted") == [
        {
            "movement_id": "payday-1",
            "kind": "deposit",
            "cash_delta_micros": PAYDAY_MICROS,
            "happened_at": datetime.fromtimestamp(StoryClock().now, UTC).isoformat(),
        }
    ]
    [settled] = _payloads(deps, "SettlementAccounted")
    assert settled["ticker"] == FIRST_MARKET
    assert settled["result"] == "yes"


def test_the_statement_adds_up_and_matches_the_account(tmp_path: Path) -> None:
    """Every line of the statement follows from the ones above it."""
    deps = _tell_the_story(tmp_path)

    statement = build_statement(deps.store.read_all())

    assert statement is not None
    assert statement.paid_in_micros == PAYDAY_MICROS
    assert statement.bets_settled == 1
    assert statement.bets_open == 1
    assert statement.cash_micros == deps.exchange.get_balances().available.value
    assert statement.cash_micros + statement.open_cost_micros == statement.total_micros


def test_the_statement_command_prints_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The command prints what the ledger says, warning included."""
    deps = _tell_the_story(tmp_path)
    expected = build_statement(deps.store.read_all())
    assert expected is not None

    code = main(["statement", "--ledger-path", str(tmp_path / "ledger.db")])

    out = capsys.readouterr().out
    assert code == 0
    assert out == render_statement(expected) + "\n"
    assert "You can lose all of this money. This is not savings." in out
    assert "Paid in: $100.00" in out

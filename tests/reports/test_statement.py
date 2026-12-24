"""The savings plan's statement adds up and says what it must (issue #662)."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from hypothesis import given
from hypothesis import strategies as st

from windbreak.ledger.events import (
    CashMovementAccounted,
    FillAccounted,
    SettlementAccounted,
    WarChestAccounted,
)
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.main import main
from windbreak.reports.statement import (
    NOTHING_PAID_IN,
    WARNING,
    Statement,
    build_statement,
    render_statement,
)

if TYPE_CHECKING:
    from pathlib import Path


def _statement(**changes: int) -> Statement:
    """Build a statement of one $100 payday, changed as a test asks."""
    amounts = {
        "paid_in_micros": 100_000_000,
        "waiting_micros": 0,
        "interest_micros": 0,
        "spent_micros": 0,
        "paid_out_micros": 0,
        "open_cost_micros": 0,
        "bets_settled": 0,
        "bets_open": 0,
    }
    return Statement(**(amounts | changes))


def _fill(ticker: str, cost: int, *, component: str = "scheduler") -> FillAccounted:
    """Build one booked bet."""
    return FillAccounted(
        component=component,
        fill_id=f"{ticker}-{cost}",
        ticker=ticker,
        cash_delta_micros=-cost,
        position_delta_centis=100,
    )


@pytest.fixture(name="store")
def _store(tmp_path: Path) -> SqliteLedgerStore:
    """Provide a ledger with one payday on it."""
    opened = SqliteLedgerStore(tmp_path / "ledger.db")
    opened.append(
        CashMovementAccounted(
            component="scheduler",
            movement_id="payday-1",
            kind="deposit",
            cash_delta_micros=100_000_000,
        )
    )
    yield opened
    opened.close()


def test_open_and_settled_bets_are_told_apart(store: SqliteLedgerStore) -> None:
    """Several fills on one market are one bet, and a settled one isn't open."""
    for event in (
        _fill("A", 1_000_000),
        _fill("A", 2_000_000),
        _fill("B", 4_000_000),
        SettlementAccounted(
            component="scheduler",
            settlement_id="only-a-waiting-order",
            ticker="C",
            result="yes",
            cash_delta_micros=0,
            position_delta_centis=0,
            released_order_ids=("rest-1",),
        ),
        SettlementAccounted(
            component="scheduler",
            settlement_id="s",
            ticker="A",
            result="yes",
            cash_delta_micros=9_000_000,
            position_delta_centis=-200,
        ),
    ):
        store.append(event)

    assert build_statement(store.read_all()) == _statement(
        spent_micros=7_000_000,
        paid_out_micros=9_000_000,
        open_cost_micros=4_000_000,
        bets_settled=1,
        bets_open=1,
    )


@pytest.mark.parametrize(
    ("kind", "amount", "change"),
    [
        ("deposit", 100_000_000, {"paid_in_micros": 200_000_000}),
        ("transfer", -40_000_000, {"paid_in_micros": 60_000_000}),
        ("interest", 250_000, {"interest_micros": 250_000}),
    ],
)
def test_each_kind_of_movement_lands_on_its_own_line(
    store: SqliteLedgerStore, kind: str, amount: int, change: dict[str, int]
) -> None:
    """Money moved out comes off what was paid in, and interest is a gain."""
    store.append(
        CashMovementAccounted(
            component="scheduler",
            movement_id="second",
            kind=kind,
            cash_delta_micros=amount,
        )
    )

    statement = build_statement(store.read_all())

    assert statement == _statement(**change)
    assert statement is not None
    assert statement.cash_micros == 100_000_000 + amount


def test_money_in_the_war_chest_is_paid_in_and_can_t_be_bet(
    tmp_path: Path,
) -> None:
    """Three paydays, two of them moved to the pocket (issue #665)."""
    store = SqliteLedgerStore(tmp_path / "war-chest.db")
    for number, (kind, delta) in enumerate(
        [("payday", 300_000_000), ("to_pocket", -200_000_000)]
    ):
        store.append(
            WarChestAccounted(
                component="scheduler",
                entry_id=f"entry-{number}",
                kind=kind,
                amount_delta_micros=delta,
                on="2027-01-08",
            )
        )
    only_waiting = build_statement(store.read_all()[:1])
    store.append(
        CashMovementAccounted(
            component="scheduler",
            movement_id="entry-1",
            kind="transfer",
            cash_delta_micros=200_000_000,
        )
    )

    statement = build_statement(store.read_all())
    store.close()

    assert only_waiting == _statement(
        paid_in_micros=300_000_000, waiting_micros=300_000_000
    )
    assert statement == _statement(
        paid_in_micros=300_000_000, waiting_micros=100_000_000
    )
    assert statement is not None
    assert (statement.cash_micros, statement.total_micros) == (200_000_000, 300_000_000)


def test_another_process_s_rows_are_left_out(store: SqliteLedgerStore) -> None:
    """Only the account's own bookkeeper is believed."""
    store.append(_fill("A", 1_000_000, component="somebody-else"))

    assert build_statement(store.read_all()) == _statement()


def test_an_account_nothing_was_paid_into_gets_no_statement() -> None:
    """There's no page of zeros, or of losses against nothing."""
    assert build_statement(()) is None
    assert render_statement(None) == NOTHING_PAID_IN


def test_the_page_reads_plainly_and_carries_the_warning() -> None:
    """The whole page, as the owner sees it."""
    page = render_statement(
        _statement(
            paid_in_micros=1_200_000_000,
            waiting_micros=100_000_000,
            interest_micros=1_230_000,
            spent_micros=5_080_000,
            paid_out_micros=40_000_000,
            open_cost_micros=2_940_000,
            bets_settled=2,
            bets_open=1,
        )
    )

    assert page.splitlines() == [
        "Savings plan statement (pretend money)",
        "Paid in: $1,200.00",
        "Waiting in the war chest: $100.00",
        "Interest: $1.23",
        "Spent on bets, fees included: $5.08",
        "Paid out by 2 bets that settled: $40.00",
        "Cash now: $1,136.15",
        "In 1 bet still open, at cost: $2.94",
        "Total: $1,239.09",
        WARNING,
    ]


@given(
    paid_in=st.integers(1, 10**10),
    waiting=st.integers(0, 10**10),
    interest=st.integers(0, 10**8),
    spent=st.integers(0, 10**10),
    paid_out=st.integers(0, 10**10),
    open_cost=st.integers(0, 10**10),
)
def test_the_printed_amounts_always_add_up(
    paid_in: int,
    waiting: int,
    interest: int,
    spent: int,
    paid_out: int,
    open_cost: int,
) -> None:
    """Whatever the fractions of a cent, a reader's own sum agrees."""
    page = render_statement(
        _statement(
            paid_in_micros=paid_in,
            waiting_micros=waiting,
            interest_micros=interest,
            spent_micros=spent,
            paid_out_micros=paid_out,
            open_cost_micros=open_cost,
        )
    )
    cents = [
        int(re.sub(r"[$,.]", "", line.rsplit(": ", 1)[1]))
        for line in page.splitlines()[1:-1]
    ]
    shown_in, shown_waiting, *shown_moves, _, _, _ = cents
    shown_interest, shown_spent, shown_out = shown_moves
    shown_now = cents[-3:]
    shown_cash, shown_open, shown_total = shown_now

    in_the_pocket = shown_in - shown_waiting
    assert shown_cash == in_the_pocket + shown_interest - shown_spent + shown_out
    assert shown_total == shown_cash + shown_open + shown_waiting


def test_the_command_refuses_a_ledger_that_isn_t_there(tmp_path: Path) -> None:
    """A mistyped path fails, and doesn't make an empty ledger."""
    missing = tmp_path / "nope.db"

    assert main(["statement", "--ledger-path", str(missing)]) == 1
    assert not missing.exists()

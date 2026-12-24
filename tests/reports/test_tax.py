"""One year of records for tax time (issue #694)."""

from __future__ import annotations

import csv
import dataclasses
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from tests.savings_story import StoryClock, build_story
from windbreak.connector.models import SettledMarket
from windbreak.ledger.events import (
    CashMovementAccounted,
    FillAccounted,
    SettlementAccounted,
)
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.main import main
from windbreak.numeric import MoneyMicros, exact_text
from windbreak.reports.books import Entry, read_books
from windbreak.reports.statement import build_statement
from windbreak.reports.tax import (
    COLUMNS,
    NOT_TAX_ADVICE,
    compare_with_exchange,
    render_tax_records,
)
from windbreak.scheduler.loop import run_single_tick

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from windbreak.ledger.events import Event

_JUNE = "2026-06-01T12:00:00+00:00"


def _bet(ticker: str, at: str = _JUNE, *, contracts: int = 300) -> FillAccounted:
    """Build a bet at 40 cents a contract, with a fee of just over 5 cents."""
    return FillAccounted(
        component="scheduler",
        fill_id=f"{ticker}-{at}",
        ticker=ticker,
        cash_delta_micros=-(abs(contracts) * 4_000) - 51_200,
        position_delta_centis=contracts,
        price_pips=4_000,
        happened_at=at,
    )


def _paid(ticker: str, micros: int, at: str = _JUNE) -> SettlementAccounted:
    """Build one market's payout."""
    return SettlementAccounted(
        component="scheduler",
        settlement_id=f"{ticker}-{at}",
        ticker=ticker,
        result="yes",
        cash_delta_micros=micros,
        position_delta_centis=-300,
        happened_at=at,
    )


def _cash(kind: str, micros: int, at: str = _JUNE) -> CashMovementAccounted:
    """Build money that came without a bet."""
    return CashMovementAccounted(
        component="scheduler",
        movement_id=f"{kind}-{at}",
        kind=kind,
        cash_delta_micros=micros,
        happened_at=at,
    )


def _theirs(ticker: str = "SUN", **changes: int) -> SettledMarket:
    """Build the exchange's record of a three-contract bet that won."""
    amounts = {"cost": 1_200_000, "fees": 51_200, "payout": 3_000_000} | changes
    return SettledMarket(
        ticker=ticker,
        settled_at=datetime(2026, 6, 1, tzinfo=UTC),
        **{name: MoneyMicros(value) for name, value in amounts.items()},
    )


@pytest.fixture(name="store")
def _store(tmp_path: Path) -> Iterator[SqliteLedgerStore]:
    """Provide an empty ledger."""
    opened = SqliteLedgerStore(tmp_path / "ledger.db")
    yield opened
    opened.close()


def _lines(store: SqliteLedgerStore, *events: Event) -> tuple[Entry, ...]:
    """Ledger some events and read them back as lines."""
    for event in events:
        store.append(event)
    return read_books(store.read_all())


def _table(text: str | None) -> list[list[str]]:
    """Read a file back, as a spreadsheet would."""
    assert text is not None
    return list(csv.reader(text.splitlines()))


def test_every_kind_of_money_gets_its_row(store: SqliteLedgerStore) -> None:
    """A bet shows its fee apart, and money paid in isn't a gain."""
    lines = _lines(
        store,
        _cash("deposit", 100_000_000, "2026-01-01T00:00:00+00:00"),
        _bet("SUN", "2026-06-01T00:00:00+00:00"),
        _bet("SNOW", "2026-06-02T00:00:00+00:00", contracts=-150),
        _paid("SUN", 3_000_000, "2026-06-03T00:00:00+00:00"),
        _paid("SNOW", 0, "2026-06-04T00:00:00+00:00"),
        _cash("interest", 300_001, "2026-06-05T00:00:00+00:00"),
    )

    rows = _table(render_tax_records(lines, 2026))

    top = rows.index(list(COLUMNS))
    assert rows[top + 1 :] == [
        [
            "2026-06-01",
            "bet",
            "SUN",
            "yes",
            "3.00",
            "0.40",
            "1.20",
            "0.0512",
            "-1.2512",
        ],
        [
            "2026-06-02",
            "bet",
            "SNOW",
            "no",
            "1.50",
            "0.40",
            "0.60",
            "0.0512",
            "-0.6512",
        ],
        ["2026-06-03", "payout", "SUN", "", "", "", "", "", "3.00"],
        ["2026-06-04", "payout", "SNOW", "", "", "", "", "", "0.00"],
        ["2026-06-05", "interest", "", "", "", "", "", "", "0.300001"],
    ]
    for total in (
        ["Spent on bets, fees included", "1.9024"],
        ["Fees", "0.1024"],
        ["Payouts", "3.00"],
        ["Interest", "0.300001"],
    ):
        assert total in rows[:top]


def test_it_says_what_it_is_not(store: SqliteLedgerStore) -> None:
    """Before any figure."""
    rows = _table(render_tax_records(_lines(store, _bet("SUN")), 2026))

    assert rows[1] == [NOT_TAX_ADVICE]
    assert "not tax advice" in NOT_TAX_ADVICE
    assert any("pretend money" in cell for row in rows for cell in row)


def test_a_year_holds_what_happened_in_it(store: SqliteLedgerStore) -> None:
    """By the exchange's clock, in UTC, not by when it was written down."""
    lines = _lines(
        store,
        _bet("SUN", "2025-12-31T23:59:59+00:00"),
        _paid("SUN", 3_000_000, "2025-12-31T23:00:00-05:00"),
    )

    last, this = (_table(render_tax_records(lines, year)) for year in (2025, 2026))

    assert last[-1][:2] == ["2025-12-31", "bet"]
    assert this[-1][:2] == ["2026-01-01", "payout"]
    assert render_tax_records(lines, 2024) is None


def test_an_older_row_says_what_it_knows(store: SqliteLedgerStore) -> None:
    """With no price recorded the fee can't be told apart, and the file says so."""
    old = dataclasses.replace(_bet("SUN"), price_pips=0, happened_at="")
    lines = _lines(store, old)
    booked = store.read_all()[0].created_at

    rows = _table(render_tax_records(lines, int(booked[:4])))

    assert rows[-1] == [booked[:10], "bet", "SUN", "yes", "3.00", "", "", "", "-1.2512"]
    assert ["Bets booked without their fee shown apart: 1"] in rows


def test_only_this_account_and_only_bets_that_were_made(
    store: SqliteLedgerStore,
) -> None:
    """Another process's rows, and a market with just a waiting order, stay out."""
    other = dataclasses.replace(_bet("ELSE"), component="somebody")

    assert _lines(store, other, _paid("WAITED", 0)) == ()


def test_the_books_and_the_exchange_agree(store: SqliteLedgerStore) -> None:
    """Over a market's whole life, even when the bet was the year before."""
    lines = _lines(
        store,
        _bet("SUN", "2025-12-30T00:00:00+00:00", contracts=100),
        _bet("SUN", contracts=200),
        _paid("SUN", 3_000_000),
        _paid("OLD", 3_000_000, "2025-06-01T00:00:00+00:00"),
    )

    found = compare_with_exchange(lines, 2026, [_theirs(fees=102_400)])

    assert found == ()
    text = render_tax_records(lines, 2026, found)
    assert text is not None
    assert "match the exchange's records" in text
    assert "doesn't list interest" in text


def test_each_difference_is_named(store: SqliteLedgerStore) -> None:
    """With both figures, and nothing is changed to fit."""
    lines = _lines(
        store, _bet("SUN"), _paid("SUN", 3_000_000), _bet("A"), _paid("A", 0)
    )

    found = compare_with_exchange(
        lines, 2026, [_theirs(payout=2_990_000), _theirs("B")]
    )

    assert found == (
        "A is only in the bot's books, not in the exchange's records.",
        "B is only in the exchange's records, not in the bot's books.",
        "SUN: the payout is 3.00 dollars in the bot's books and 2.99 in the "
        "exchange's records.",
    )
    text = render_tax_records(lines, 2026, found)
    assert text is not None
    assert "differ here" in text
    assert found[2] in text


def test_not_asking_the_exchange_is_said_too(store: SqliteLedgerStore) -> None:
    """Silence would read as agreement."""
    text = render_tax_records(_lines(store, _bet("SUN")), 2026)

    assert text is not None
    assert "weren't compared" in text


def test_the_rows_add_up_to_the_books(tmp_path: Path) -> None:
    """From the real loop: a payday, a bet, its payout and the next bet."""
    clock = StoryClock()
    deps = build_story(tmp_path, clock)
    for beat in (1, 2):
        run_single_tick(deps, beat=beat)
    clock.now += 1
    for beat in (3, 4):
        run_single_tick(deps, beat=beat)
    records = deps.store.read_all()
    statement = build_statement(records)
    lines = read_books(records)

    assert statement is not None
    assert sum(line.amount_micros for line in lines) == statement.cash_micros
    bets = [line for line in lines if line.kind == "bet"]
    assert statement.bets_settled
    assert all(line.fee_micros is not None and line.fee_micros > 0 for line in bets)


def test_the_command_writes_a_new_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Once: a file that's already there is never written over."""
    ledger = tmp_path / "ledger.db"
    store = SqliteLedgerStore(ledger)
    store.append(_bet("SUN"))
    store.close()
    output = tmp_path / "2026.csv"
    command = ["tax-records", "--ledger-path", str(ledger), "--output", str(output)]

    assert main([*command, "--year", "2025"]) == 0
    assert "Nothing was bet" in capsys.readouterr().out
    assert not output.exists()

    assert main([*command, "--year", "2026"]) == 0
    assert "not tax advice" in capsys.readouterr().out
    written = output.read_text(encoding="utf-8")
    assert _table(written)[-1][2] == "SUN"

    assert main([*command, "--year", "2026"]) == 1
    assert output.read_text(encoding="utf-8") == written


def test_the_command_needs_a_ledger(tmp_path: Path) -> None:
    """A wrong path doesn't make an empty ledger, or an empty file."""
    output = tmp_path / "2026.csv"
    missing = tmp_path / "nowhere.db"

    command = ["tax-records", "--ledger-path", str(missing), "--year", "2026"]
    code = main([*command, "--output", str(output)])

    assert code == 1
    assert not missing.exists()
    assert not output.exists()


@pytest.mark.parametrize(
    ("units", "places", "text"),
    [
        (0, 6, "0.00"),
        (1, 6, "0.000001"),
        (-1_250_000, 6, "-1.25"),
        (1_200_000, 6, "1.20"),
        (5_555, 4, "0.5555"),
        (300, 2, "3.00"),
    ],
)
def test_an_amount_is_written_whole(units: int, places: int, text: str) -> None:
    """No digit is lost, and none is added past the cent."""
    assert exact_text(units, places) == text

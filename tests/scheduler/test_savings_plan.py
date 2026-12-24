"""Pretend money arrives every payday, and the pocket fills to its limit (#665)."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from tests.savings_story import STORY_BOOKS, StoryClock, build_story
from windbreak.config import SavingsConfig
from windbreak.connector.account_history import ACCOUNT_HISTORY_FILENAME
from windbreak.connector.paper import PaperExchange
from windbreak.ledger.events import WarChestAccounted
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.reports.statement import build_statement, render_statement
from windbreak.riskkernel.modes import Mode
from windbreak.scheduler.loop import run_single_tick
from windbreak.scheduler.savings_plan import SavingsPlan

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

#: The first day of the simulated year.
NEW_YEAR = date(2027, 1, 1)

#: A payday, in micros, and the limit the settings ship for the pretend pocket.
PAYDAY = 100_000_000
POCKET = 200_000_000


def _epoch(day: date) -> int:
    """Return noon on ``day``, in epoch seconds."""
    return int(datetime(day.year, day.month, day.day, 12, tzinfo=UTC).timestamp())


@pytest.fixture(name="store")
def _store(tmp_path: Path) -> Iterator[SqliteLedgerStore]:
    """Provide an empty ledger."""
    opened = SqliteLedgerStore(tmp_path / "ledger.db")
    yield opened
    opened.close()


@pytest.fixture(name="pocket")
def _pocket() -> PaperExchange:
    """Provide the pretend account, opening with nothing."""
    return PaperExchange.from_fixture_dir(STORY_BOOKS)


def _plan(
    store: SqliteLedgerStore, pocket: PaperExchange, **settings: object
) -> SavingsPlan:
    """Build a plan whose first payday is a week into the year."""
    chosen = {"first_payday": "2027-01-08", **settings}
    return SavingsPlan(SavingsConfig(**chosen), store, pocket, component="scheduler")


def _entries(store: SqliteLedgerStore, kind: str) -> list[dict[str, object]]:
    """Return the war chest's entries of one kind, oldest first."""
    return [
        data
        for record in store.read_all()
        if record.event_type == "WarChestAccounted"
        and (data := json.loads(record.payload_json)["data"])["kind"] == kind
    ]


def test_a_year_has_26_paydays_and_2600_dollars(
    store: SqliteLedgerStore, pocket: PaperExchange
) -> None:
    """Every second week for a year, each payday once."""
    plan = _plan(store, pocket)
    for day in range(365):
        now = _epoch(NEW_YEAR + timedelta(days=day))
        plan.run(now)
        plan.run(now)

    paydays = _entries(store, "payday")
    assert len(paydays) == 26
    assert sum(int(str(p["amount_delta_micros"])) for p in paydays) == 2_600_000_000
    assert [paydays[0]["on"], paydays[-1]["on"]] == ["2027-01-08", "2027-12-24"]


def test_the_pocket_fills_to_its_limit_and_the_rest_waits(
    store: SqliteLedgerStore, pocket: PaperExchange
) -> None:
    """Two paydays fill the pocket, and the third stays in the war chest."""
    plan = _plan(store, pocket)
    held = []
    for payday in range(3):
        plan.run(_epoch(date(2027, 1, 8) + timedelta(days=14 * payday)))
        held.append((pocket.get_balances().available.value, plan.waiting_micros))

    assert held == [(PAYDAY, 0), (POCKET, 0), (POCKET, PAYDAY)]
    assert [m.kind for m in pocket.get_cash_movements()] == ["transfer", "transfer"]


def test_only_what_fits_moves(store: SqliteLedgerStore, pocket: PaperExchange) -> None:
    """A payday bigger than the room left is split."""
    plan = _plan(store, pocket, pretend_pocket_micros=150_000_000)
    plan.run(_epoch(date(2027, 1, 22)))

    assert pocket.get_balances().available.value == 150_000_000
    assert plan.waiting_micros == 50_000_000


def test_money_the_account_opened_with_counts_as_moved_in(
    store: SqliteLedgerStore, tmp_path: Path
) -> None:
    """An account that starts full gets nothing more."""
    books = _books(tmp_path, opening=POCKET)
    plan = _plan(store, PaperExchange.from_fixture_dir(books))

    plan.run(_epoch(date(2027, 1, 8)))

    assert plan.waiting_micros == PAYDAY


def test_a_restart_repeats_no_payday_and_moves_nothing_twice(
    store: SqliteLedgerStore, pocket: PaperExchange
) -> None:
    """The ledger remembers what arrived and what moved."""
    now = _epoch(date(2027, 2, 5))
    _plan(store, pocket).run(now)
    before = len(store.read_all())

    restarted = _plan(store, PaperExchange.from_fixture_dir(STORY_BOOKS))
    restarted.run(now)

    assert restarted.waiting_micros == PAYDAY
    assert len(store.read_all()) == before


def test_another_programs_entries_are_not_this_plans_money(
    store: SqliteLedgerStore, pocket: PaperExchange
) -> None:
    """Several programs share a ledger, and each plan reads its own rows."""
    store.append(
        WarChestAccounted(
            component="someone-else",
            entry_id="payday-1",
            kind="payday",
            amount_delta_micros=PAYDAY,
            on="2027-01-08",
        )
    )

    assert _plan(store, pocket).waiting_micros == 0


def test_no_date_means_no_paydays(
    store: SqliteLedgerStore, pocket: PaperExchange
) -> None:
    """The settings ship with the plan off."""
    plan = SavingsPlan(SavingsConfig(), store, pocket, component="scheduler")

    plan.run(_epoch(NEW_YEAR))

    assert list(store.read_all()) == []


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("payday_micros", 0),
        ("payday_every_days", 0),
        ("pretend_pocket_micros", -1),
        ("first_payday", "soon"),
    ],
)
def test_a_plan_that_makes_no_sense_is_refused(
    store: SqliteLedgerStore, pocket: PaperExchange, setting: str, value: object
) -> None:
    """The run stops at startup and names the setting."""
    with pytest.raises(ValueError, match=f"savings.{setting}"):
        _plan(store, pocket, **{setting: value})


def _books(tmp_path: Path, *, opening: int) -> Path:
    """Copy the story's books with another opening balance and no history."""
    books = tmp_path / "books"
    shutil.copytree(STORY_BOOKS, books)
    (books / ACCOUNT_HISTORY_FILENAME).unlink()
    path = books / "balances.json"
    balances = json.loads(path.read_text(encoding="utf-8"))
    balances.update(total=opening, available=opening)
    path.write_text(json.dumps(balances), encoding="utf-8")
    return books


def test_the_real_loop_is_paid_bets_and_shows_what_waits(tmp_path: Path) -> None:
    """Three paydays arrive, the books match, and the statement says it all."""
    clock = StoryClock()
    today = datetime.fromtimestamp(clock.now, UTC).date()
    plan = SavingsConfig(first_payday=(today - timedelta(days=28)).isoformat())
    deps = build_story(tmp_path, clock, books=_books(tmp_path, opening=0), savings=plan)

    first = run_single_tick(deps, beat=1)
    second = run_single_tick(deps, beat=2)
    third = run_single_tick(deps, beat=3)

    assert first.equity_micros == POCKET
    assert second.filled_centis > 0
    assert not third.kernel_halted
    assert deps.kernel.mode is Mode.PAPER
    statement = build_statement(deps.store.read_all())
    assert statement is not None
    assert statement.paid_in_micros == 3 * PAYDAY
    assert statement.waiting_micros == PAYDAY
    assert statement.cash_micros == deps.exchange.get_balances().available.value
    page = render_statement(statement)
    assert "Paid in: $300.00" in page
    assert "Waiting in the war chest: $100.00" in page

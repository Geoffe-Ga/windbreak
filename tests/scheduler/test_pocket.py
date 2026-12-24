"""When the pocket's losses stop the bot, and what they're counted from (#666)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.scheduler.conftest import ScanCountingStore
from windbreak.config import RiskConfig, SavingsConfig
from windbreak.ledger.events import KillEngaged, KillReArmed, PocketRestarted
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.scheduler.pocket import Pocket, read_pocket, restart_to_record

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from windbreak.ledger.store import LedgerStore

DOLLAR = 1_000_000

#: The limit these tests hold the pocket to.
LIMIT = SavingsConfig(pretend_pocket_micros=200 * DOLLAR)

#: The share the settings ship.
SHIPPED = RiskConfig().max_drawdown_pct_ppm


@pytest.fixture(name="store")
def _store(tmp_path: Path) -> Iterator[SqliteLedgerStore]:
    """Provide an empty ledger."""
    opened = SqliteLedgerStore(tmp_path / "ledger.db")
    yield opened
    opened.close()


def _pocket(store: LedgerStore, *, equity: int, moved_in: int) -> Pocket:
    """Read the pocket of an account with these figures, in dollars."""
    return read_pocket(
        store,
        equity_micros=equity * DOLLAR,
        moved_in_micros=moved_in * DOLLAR,
        settings=LIMIT,
    )


def _figures(pocket: Pocket) -> tuple[int, int, int]:
    """Return the pocket's three figures, in whole dollars."""
    return (
        pocket.moved_in.value // DOLLAR,
        pocket.base.value // DOLLAR,
        pocket.value.value // DOLLAR,
    )


def _stop(store: SqliteLedgerStore, number: int, trigger: str = "POCKET_STOP") -> None:
    """Record one stop."""
    store.append(
        KillEngaged(
            component="riskkernel", trigger=trigger, kill_sequence=number, epoch=0
        )
    )


def _lift(store: SqliteLedgerStore, number: int) -> None:
    """Record the owner lifting one stop."""
    store.append(KillReArmed(component="riskkernel", kill_sequence=number))


def _restart(
    store: SqliteLedgerStore, number: int, *, value: int, moved_in: int
) -> None:
    """Record what was left when a stop was lifted, in dollars."""
    store.append(
        PocketRestarted(
            component="scheduler",
            kill_sequence=number,
            value_micros=value * DOLLAR,
            moved_in_micros=moved_in * DOLLAR,
        )
    )


@pytest.mark.parametrize(
    ("equity", "stops"), [(200, False), (101, False), (100, True), (0, True)]
)
def test_the_shipped_settings_stop_at_half_of_what_was_moved_in(
    store: SqliteLedgerStore, equity: int, *, stops: bool
) -> None:
    """At half exactly, it stops."""
    assert _pocket(store, equity=equity, moved_in=200).must_stop(SHIPPED) is stops


def test_the_stop_is_one_micro_wide(store: SqliteLedgerStore) -> None:
    """One micro above half carries on."""
    just_above = read_pocket(
        store,
        equity_micros=100 * DOLLAR + 1,
        moved_in_micros=200 * DOLLAR,
        settings=LIMIT,
    )

    assert not just_above.must_stop(SHIPPED)


def test_winnings_can_be_lost_again_without_stopping(store: SqliteLedgerStore) -> None:
    """Falling from $600 to $150 loses winnings, not half of what was moved in."""
    assert not _pocket(store, equity=600, moved_in=200).must_stop(SHIPPED)
    assert not _pocket(store, equity=150, moved_in=200).must_stop(SHIPPED)


def test_money_outside_the_pocket_does_not_hide_its_losses(
    store: SqliteLedgerStore,
) -> None:
    """An account holding $1,000 is still judged on its $200 pocket."""
    pocket = _pocket(store, equity=900, moved_in=1_000)

    assert _figures(pocket) == (200, 200, 100)
    assert pocket.must_stop(SHIPPED)


def test_an_empty_pocket_has_lost_nothing(store: SqliteLedgerStore) -> None:
    """Before the first payday there's nothing to stop."""
    assert not _pocket(store, equity=0, moved_in=0).must_stop(SHIPPED)


def test_losses_count_from_what_was_left_at_the_restart(
    store: SqliteLedgerStore,
) -> None:
    """Restarted with $90, the next stop is at $45, and new money raises it."""
    _restart(store, 1, value=90, moved_in=100)

    assert _figures(_pocket(store, equity=90, moved_in=100)) == (100, 90, 90)
    assert not _pocket(store, equity=46, moved_in=100).must_stop(SHIPPED)
    assert _pocket(store, equity=45, moved_in=100).must_stop(SHIPPED)
    assert _figures(_pocket(store, equity=190, moved_in=200)) == (200, 190, 190)


def test_the_newest_restart_is_the_one_that_counts(store: SqliteLedgerStore) -> None:
    """A second stop and restart counts from lower still."""
    _restart(store, 1, value=90, moved_in=200)
    _restart(store, 2, value=40, moved_in=200)

    assert _pocket(store, equity=40, moved_in=200).base.value == 40 * DOLLAR


def test_moving_out_more_than_was_left_leaves_only_winnings(
    store: SqliteLedgerStore,
) -> None:
    """With nothing of the owner's left in it, there's nothing left to lose."""
    _restart(store, 1, value=50, moved_in=200)
    pocket = _pocket(store, equity=30, moved_in=100)

    assert pocket.base.value == 0
    assert not pocket.must_stop(SHIPPED)


def test_a_stop_is_recorded_once_and_only_after_it_is_lifted(
    store: SqliteLedgerStore,
) -> None:
    """Not while it stands, then once, and again only for the next stop."""
    assert restart_to_record(store) is None
    _stop(store, 1)
    assert restart_to_record(store) is None
    _lift(store, 1)
    assert restart_to_record(store) == 1
    _restart(store, 1, value=90, moved_in=200)
    assert restart_to_record(store) is None
    _stop(store, 2)
    assert restart_to_record(store) is None
    _lift(store, 2)
    assert restart_to_record(store) == 2


def test_lifting_another_kind_of_stop_changes_nothing(
    store: SqliteLedgerStore,
) -> None:
    """Pressing the off switch and lifting it doesn't forgive the losses."""
    _stop(store, 1, trigger="KILL_FILE")
    _lift(store, 1)

    assert restart_to_record(store) is None


def test_a_ledger_that_can_only_be_read_whole_gives_the_same_answer(
    store: SqliteLedgerStore,
) -> None:
    """Walking backwards is only the quick way."""
    _stop(store, 1)
    _lift(store, 1)
    _restart(store, 1, value=90, moved_in=100)
    _stop(store, 2)
    _lift(store, 2)
    whole = ScanCountingStore(store)

    assert restart_to_record(whole) == restart_to_record(store) == 2
    assert _pocket(whole, equity=90, moved_in=100).base.value == 90 * DOLLAR

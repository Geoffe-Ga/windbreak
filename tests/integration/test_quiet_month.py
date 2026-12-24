"""An ordinary month is quiet, and a stop is one clear message (issue #690).

Driven through the real beat hook and supervisor, a beat a day, with a phone that
keeps what it was sent.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
from datetime import date
from typing import TYPE_CHECKING

import pytest
import requests

from tests.savings_story import (
    PAYDAY_MICROS,
    STORY_BOOKS,
    StoryClock,
    build_story,
)
from windbreak.alerts import AlertType, LoggingLedgerWriter, QuietDispatcher
from windbreak.config import SavingsConfig
from windbreak.connector.account_history import ACCOUNT_HISTORY_FILENAME
from windbreak.main import BeatReport, BeatSupervisor
from windbreak.numeric import MoneyMicros
from windbreak.reports.statement import WARNING
from windbreak.riskkernel.kill import KILL_FILENAME
from windbreak.scheduler.loop import run_single_tick

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from windbreak.alerts import AlertSeverity
    from windbreak.scheduler.loop import PaperTickDeps

_DAY_S = 86_400

#: Two paydays in February, and none before it.
_PLAN = SavingsConfig(first_payday="2027-02-05")


class _Phone:
    """A channel that keeps what it was sent."""

    name = "phone"

    def __init__(self) -> None:
        """Start with nothing received."""
        self.received: list[tuple[AlertType, str]] = []

    def send(
        self, alert_type: AlertType, severity: AlertSeverity, message: str
    ) -> None:
        """Keep one message."""
        del severity
        self.received.append((alert_type, message))


class _Run:
    """The paper loop and its supervisor, sharing one alert root as they really do."""

    def __init__(self, folder: Path, clock: StoryClock, phone: _Phone) -> None:
        """Start the program.

        Args:
            folder: Where the ledger goes.
            clock: The clock every stage reads.
            phone: The owner's phone.
        """
        alerts = QuietDispatcher(
            [phone], ledger_writer=LoggingLedgerWriter(), clock=clock
        )
        books = folder / "books"
        _empty_account(books)
        self.deps: PaperTickDeps = build_story(
            folder, clock, books=books, savings=_PLAN, dispatcher=alerts
        )
        self._clock = clock
        self._supervisor = BeatSupervisor(component="pipeline", dispatcher=alerts)
        self._beats = 0

    def days(self, until: date) -> None:
        """Run one beat a day up to and including a day."""
        end = date.toordinal(until)
        while date.fromtimestamp(self._clock.now).toordinal() <= end:
            self.beat()

    def beat(self) -> None:
        """Run one beat, and let a day pass."""
        self._beats += 1

        def _hook(seq: int) -> BeatReport:
            """Run the tick and report on it, as the shipped hook does."""
            outcome = run_single_tick(self.deps, beat=seq)
            mode = self.deps.kernel.mode
            return BeatReport(
                mode=mode.name,
                halted=outcome.kernel_halted,
                stopped=not mode.may_research(),
            )

        self._supervisor.observe(self._beats, _hook)
        self._clock.now += _DAY_S


def _empty_account(books: Path) -> None:
    """Copy the story's prices, for an account that opens with nothing."""
    shutil.copytree(STORY_BOOKS, books)
    (books / ACCOUNT_HISTORY_FILENAME).unlink()
    path = books / "balances.json"
    balances = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**balances, "total": 0, "available": 0}), "utf-8")


@pytest.fixture(name="phone")
def _phone() -> _Phone:
    """The owner's phone."""
    return _Phone()


def test_an_ordinary_month_is_two_reminders_and_a_statement(
    tmp_path: Path, phone: _Phone
) -> None:
    """Each once, on its day, however many beats come after."""
    run = _Run(tmp_path, StoryClock(), phone)
    run.days(date(2027, 2, 28))
    assert len(phone.received) == 2
    run.days(date(2027, 3, 4))

    assert [kind for kind, _ in phone.received] == [
        AlertType.PAYDAY_REMINDER,
        AlertType.PAYDAY_REMINDER,
        AlertType.MONTHLY_STATEMENT,
    ]
    first, second, statement = (words for _, words in phone.received)
    assert first.startswith("Payday, February 5. $100.00 of pretend money")
    assert second.startswith("Payday, February 19.")
    assert statement.startswith(WARNING)
    assert "# February 2027 (pretend money)" in statement
    assert "- Paid in: $200.00, $200.00 of it this month" in statement


def _put_money_nobody_explains(run: _Run, folder: Path) -> None:
    """Make the account hold more than the books say."""
    del folder
    opening = run.deps.exchange.balances
    run.deps.exchange.balances = dataclasses.replace(
        opening, available=MoneyMicros(opening.available.value + PAYDAY_MICROS)
    )


def _drop_a_kill_file(run: _Run, folder: Path) -> None:
    """Do what ``windbreak kill`` does."""
    del run
    state = folder / "state"
    state.mkdir(exist_ok=True)
    (state / KILL_FILENAME).write_text("", encoding="utf-8")


def _lose_the_connection(run: _Run) -> None:
    """Fail the read that every beat starts its prices with."""

    def _refuse(ticker: str) -> None:
        """Fail the way a dropped connection does."""
        raise requests.ConnectionError(f"no answer about {ticker}")

    run.deps.exchange.__dict__["get_order_book"] = _refuse


def _lose_the_account(run: _Run) -> None:
    """Fail the read that every beat checks the books against."""

    def _refuse() -> None:
        """Fail the way a dropped connection does."""
        raise requests.ConnectionError("no answer about the account")

    run.deps.exchange.__dict__["get_balance_semantics"] = _refuse


@pytest.mark.parametrize("outage", [_lose_the_connection, _lose_the_account])
def test_an_outage_that_lasts_is_one_message(
    tmp_path: Path, phone: _Phone, outage: Callable[[_Run], None]
) -> None:
    """Nobody is told of a short one, and a real stop right after is still sent."""
    clock = StoryClock()
    run = _Run(tmp_path, clock, phone)
    run.beat()

    outage(run)
    run.beat()
    assert phone.received == []
    for _ in range(3):
        run.beat()
    [(kind, words)] = phone.received
    assert kind is AlertType.OUTAGE
    assert "carries on by itself when it's over" in words
    assert "start the bot again" not in words

    _break_the_ledger(run, tmp_path)
    run.beat()
    assert [kind for kind, _ in phone.received] == [
        AlertType.OUTAGE,
        AlertType.HALT_KILL,
    ]


def _break_the_ledger(run: _Run, folder: Path) -> None:
    """Make every beat from here on fail."""
    del folder
    run.deps.store.close()


@pytest.mark.parametrize(
    ("trouble", "says"),
    [
        (_put_money_nobody_explains, "$100.00 more than the books explain"),
        (_drop_a_kill_file, "kill switch engaged"),
        (_break_the_ledger, "failed"),
    ],
)
def test_each_stop_is_one_message_with_what_to_do(
    tmp_path: Path,
    phone: _Phone,
    trouble: Callable[[_Run, Path], None],
    says: str,
) -> None:
    """However many beats it lasts and however many alarms it sets off."""
    run = _Run(tmp_path, StoryClock(), phone)
    run.beat()

    trouble(run, tmp_path)
    for _ in range(6):
        run.beat()

    [(_, words)] = phone.received
    assert says in words
    assert "What to do: " in words
    assert "start the bot again" in words


def test_paused_forecasts_cost_nothing_and_the_books_go_on(
    tmp_path: Path, phone: _Phone
) -> None:
    """What a missing AI model does to a beat (issue #693)."""
    run = _Run(tmp_path, StoryClock(), phone)

    outcome = run_single_tick(run.deps, beat=1, forecasts_paused=True)

    kinds = {record.event_type for record in run.deps.store.read_all()}
    assert outcome.candidate_tickers != ()
    assert outcome.forecast_ids == ()
    assert "EquitySampled" in kinds
    assert "ResearchSpendRecorded" not in kinds

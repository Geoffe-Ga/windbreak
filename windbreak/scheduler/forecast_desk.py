"""Where a forecast is made while the loop goes on beating (issue #670).

A live forecast takes minutes: the AI searches, reads and argues with itself. The
loop has to beat every few seconds all the same, because each beat looks for the
owner's off switch, checks the books against the exchange and says the bot is alive.

So a live run makes its forecasts on a :class:`BackgroundDesk`, one at a time, in a
thread of their own. The loop hands over a question and carries on. The first beat
after the answer is in picks it up, *before* that beat reads any price, so the bet is
decided on a price fetched after the AI had finished thinking.

A replayed run answers at once and uses the :class:`InlineDesk`, in which nothing
waits and the same inputs leave the same rows in the same order.

The off switch does not interrupt a question that has been asked. The AI company
charges for it either way, so the answer and its cost still go on the ledger, and a
stopped bot bets on nothing. The same goes for a normal shutdown: the process waits
for the answer before it ends.
"""

from __future__ import annotations

import threading
from contextlib import closing
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from windbreak.forecast.records import ForecastRecord
    from windbreak.ledger.store import SqliteLedgerStore


@dataclass(frozen=True, slots=True)
class Question:
    """One market put to the AI.

    Attributes:
        ticker: The market.
        price_pips: What it cost when it was asked about, in pips.
        asked_at: When that was.
    """

    ticker: str
    price_pips: int
    asked_at: datetime


@dataclass(frozen=True, slots=True)
class Answer:
    """What came of a question.

    Attributes:
        question: The question.
        forecast: The forecast, or ``None`` when there is none.
        error: What went wrong, or ``None``. Asked for in another thread, it can be
            anything, since nothing else would ever see it.
    """

    question: Question
    forecast: ForecastRecord | None
    error: BaseException | None


class Work(Protocol):
    """Makes one forecast and puts it on the ledger."""

    def __call__(self, store: SqliteLedgerStore | None) -> ForecastRecord | None:
        """Do the work.

        Args:
            store: The ledger to write to, or ``None`` for the loop's own.

        Returns:
            The forecast, or ``None`` when there is none.
        """


class ForecastDesk(Protocol):
    """Where forecasts are made."""

    @property
    def busy(self) -> bool:
        """Whether a question is still waiting for its answer to be collected."""

    def ask(self, question: Question, work: Work) -> Answer | None:
        """Start on a question. The desk must not be busy.

        Returns:
            The answer, or ``None`` when a later beat has to collect it.
        """

    def collect(self) -> Answer | None:
        """Hand over the answer once, or ``None`` when there isn't one yet."""


def _answer(question: Question, work: Callable[[], ForecastRecord | None]) -> Answer:
    """Do the work, and keep whatever it raises for the loop to deal with."""
    try:
        return Answer(question, work(), None)
    except Exception as error:
        return Answer(question, None, error)


class InlineDesk:
    """Answers before :meth:`ask` returns, so it is never busy."""

    busy = False

    def ask(self, question: Question, work: Work) -> Answer:
        """Answer the question."""
        return _answer(question, lambda: work(None))

    def collect(self) -> None:
        """Hand over nothing: :meth:`ask` already did."""


class BackgroundDesk:
    """Answers one question at a time, in a thread of its own.

    The thread is not a daemon: a process that is ending waits for the answer it has
    already paid for, so its cost is on the ledger.
    """

    def __init__(self, open_store: Callable[[], SqliteLedgerStore]) -> None:
        """Start with nothing asked.

        Args:
            open_store: Opens another connection to the loop's ledger. A SQLite
                connection belongs to the thread that opened it, and the ledger is
                built to have several writers.
        """
        self._open_store = open_store
        self._thread: threading.Thread | None = None
        self._done: list[Answer] = []

    @property
    def busy(self) -> bool:
        """Whether a question is being answered, or its answer waits."""
        return self._thread is not None

    def ask(self, question: Question, work: Work) -> None:
        """Start on the question and return at once.

        However quick the answer is, a later beat collects it, because this one has
        already read its prices.
        """

        def on_its_own_ledger() -> ForecastRecord | None:
            """Do the work on a connection this thread owns."""
            with closing(self._open_store()) as store:
                return work(store)

        def answer() -> None:
            """Always leave an answer, or the desk would stay busy for good."""
            try:
                self._done.append(_answer(question, on_its_own_ledger))
            except BaseException as error:
                self._done.append(Answer(question, None, error))

        self._thread = threading.Thread(
            target=answer,
            name="forecast",
        )
        self._thread.start()

    def collect(self) -> Answer | None:
        """Hand over the answer once the thread has ended."""
        if self._thread is None or self._thread.is_alive():
            return None
        self._thread.join()
        self._thread = None
        return self._done.pop()

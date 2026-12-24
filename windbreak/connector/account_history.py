"""What a recording says happened to the paper account besides trading.

A recorded session replays the market. This replays the account beside it: the
paydays that arrived and how each market settled, from one optional file in the
same folder, ``account_history.json``::

    {
      "deposits": [{"id": "payday-1", "amount": 100000000, "at": "..."}],
      "results": [{"ticker": "MKT-FIRST", "result": "yes", "at": "..."}]
    }

Amounts are micros. Every instant belongs to the recording, so it moves with the
books when the replay is anchored to a run's clock. A folder without the file
has no history, and its account changes only by trading.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final, Literal, cast

from windbreak.connector.fake import _parse_dt, _read_json
from windbreak.numeric import MoneyMicros

if TYPE_CHECKING:
    from datetime import datetime, timedelta
    from pathlib import Path

#: The file a recording keeps its account history in.
ACCOUNT_HISTORY_FILENAME: Final = "account_history.json"

#: The answers a recorded market can settle on.
_RESULTS: Final = ("yes", "no")


@dataclass(frozen=True, slots=True)
class RecordedDeposit:
    """Money paid into the account.

    Attributes:
        id: The deposit's own identifier.
        amount: How much was paid in, in micros.
        at: When it arrived.
    """

    id: str
    amount: MoneyMicros
    at: datetime

    def __post_init__(self) -> None:
        """Refuse a deposit that adds nothing.

        Raises:
            ValueError: If ``amount`` is not positive.
        """
        if self.amount.value <= 0:
            raise ValueError(f"deposit {self.id!r} must be more than zero")


@dataclass(frozen=True, slots=True)
class RecordedResult:
    """How one market settled.

    Attributes:
        ticker: The market.
        result: The side that won.
        at: When it settled.
    """

    ticker: str
    result: Literal["yes", "no"]
    at: datetime

    def __post_init__(self) -> None:
        """Refuse a result no market can have.

        Raises:
            ValueError: If ``result`` is neither ``yes`` nor ``no``.
        """
        if self.result not in _RESULTS:
            raise ValueError(f"{self.ticker} can't settle as {self.result!r}")


@dataclass(frozen=True, slots=True)
class AccountHistory:
    """Everything a recording says happened to the account.

    Attributes:
        deposits: The deposits, in the order they were recorded.
        results: The market results, in the order they were recorded.
    """

    deposits: tuple[RecordedDeposit, ...] = ()
    results: tuple[RecordedResult, ...] = ()

    def shifted(self, offset: timedelta | None) -> AccountHistory:
        """Return the history moved by the recording's own offset.

        Args:
            offset: The shift the books were given, or ``None`` for none.

        Returns:
            The moved history, so a payday stays as far from the first book as
            it was recorded.
        """
        if offset is None:
            return self
        return AccountHistory(
            deposits=tuple(replace(d, at=d.at + offset) for d in self.deposits),
            results=tuple(replace(r, at=r.at + offset) for r in self.results),
        )


def load_account_history(directory: Path) -> AccountHistory:
    """Read a recording's account history, if it has one.

    Args:
        directory: The recording's folder.

    Returns:
        The history, empty when the folder carries none.
    """
    path = directory.joinpath(ACCOUNT_HISTORY_FILENAME)
    if not path.exists():
        return AccountHistory()
    data = _read_json(path)
    return AccountHistory(
        deposits=tuple(
            RecordedDeposit(
                id=entry["id"],
                amount=MoneyMicros(entry["amount"]),
                at=_parse_dt(entry["at"], field="at"),
            )
            for entry in data["deposits"]
        ),
        results=tuple(
            RecordedResult(
                ticker=entry["ticker"],
                result=cast('Literal["yes", "no"]', entry["result"]),
                at=_parse_dt(entry["at"], field="at"),
            )
            for entry in data["results"]
        ),
    )

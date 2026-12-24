"""What a recording says happened to the paper account besides trading.

A recorded session replays the market. This replays the account beside it: the
money that came and went, and how each market settled, from one optional file in
the same folder, ``account_history.json``::

    {
      "cash": [{"id": "payday-1", "kind": "deposit", "amount": 100000000, "at": "..."}],
      "results": [{"ticker": "MKT-FIRST", "result": "yes", "at": "..."}]
    }

Amounts are micros, and a transfer out is negative. Every instant belongs to
the recording, so it moves with the books when the replay is anchored to a
run's clock. A folder without the file has no history, and its account changes
only by trading.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final, Literal, cast

from windbreak.connector.fake import _parse_dt, _read_json
from windbreak.connector.models import CASH_MOVEMENT_KINDS, CashMovement
from windbreak.numeric import MoneyMicros

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime, timedelta
    from pathlib import Path
    from typing import Any

#: The file a recording keeps its account history in.
ACCOUNT_HISTORY_FILENAME: Final = "account_history.json"

#: The kinds of movement that can only add money. A transfer can go either way.
_ONLY_IN: Final = ("deposit", "interest")

#: The answers a recorded market can settle on.
_RESULTS: Final = ("yes", "no")


def _cash_movement(entry: Mapping[str, Any]) -> CashMovement:
    """Read one recorded movement, refusing one that makes no sense.

    Args:
        entry: The raw ``cash`` entry.

    Returns:
        The movement.

    Raises:
        ValueError: If the kind is unknown, the amount is zero, or a deposit or
            interest takes money out.
    """
    kind = entry["kind"]
    amount = MoneyMicros(entry["amount"])
    if kind not in CASH_MOVEMENT_KINDS:
        raise ValueError(f"{entry['id']!r} is an unknown kind of movement: {kind!r}")
    if amount.value == 0 or (kind in _ONLY_IN and amount.value < 0):
        raise ValueError(f"{entry['id']!r} is a {kind} of {amount.value}")
    return CashMovement(
        id=entry["id"], kind=kind, amount=amount, ts=_parse_dt(entry["at"], field="at")
    )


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
        cash: The money that came and went, in the order it was recorded.
        results: The market results, in the order they were recorded.
    """

    cash: tuple[CashMovement, ...] = ()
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
            cash=tuple(replace(c, ts=c.ts + offset) for c in self.cash),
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
        cash=tuple(_cash_movement(entry) for entry in data["cash"]),
        results=tuple(
            RecordedResult(
                ticker=entry["ticker"],
                result=cast('Literal["yes", "no"]', entry["result"]),
                at=_parse_dt(entry["at"], field="at"),
            )
            for entry in data["results"]
        ),
    )

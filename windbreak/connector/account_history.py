"""What a recording says happened to the paper account besides trading.

A recorded session replays the market. This replays the account beside it: the
money that came and went, and how each market settled, from one optional file in
the same folder, ``account_history.json``::

    {
      "cash": [{"id": "payday-1", "kind": "deposit", "amount": 100000000, "at": "..."}],
      "results": [{"ticker": "MKT-FIRST", "result": "yes", "at": "..."}]
    }

Amounts are micros, and a transfer out is negative. A result can also be
``void``, and then ``yes_pays`` says how many pips of the dollar each YES
contract gets, with the rest going to NO. A second result for the same market
corrects the first. Every instant belongs to
the recording, so it moves with the books when the replay is anchored to a
run's clock. A folder without the file has no history, and its account changes
only by trading.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final, Literal, cast

from windbreak.connector.fake import _read_json
from windbreak.connector.models import CASH_MOVEMENT_KINDS, CashMovement
from windbreak.numeric import PIPS_PER_DOLLAR, MoneyMicros, PricePips
from windbreak.timekeeping import parse_instant

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime, timedelta
    from pathlib import Path
    from typing import Any

#: The file a recording keeps its account history in.
ACCOUNT_HISTORY_FILENAME: Final = "account_history.json"

#: The kinds of movement that can only add money. A transfer can go either way.
_ONLY_IN: Final = ("deposit", "interest")

#: What a YES contract pays, in pips, when the market has an answer.
_YES_PAYS: Final = {"yes": PIPS_PER_DOLLAR, "no": 0}

#: The result of a market that ended with no answer.
_VOID: Final = "void"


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
        id=entry["id"], kind=kind, amount=amount, ts=parse_instant(entry["at"], "at")
    )


@dataclass(frozen=True, slots=True)
class RecordedResult:
    """How one market settled.

    Attributes:
        ticker: The market.
        result: The side that won, or ``void`` when neither did.
        at: When it settled.
        yes_pays: What each YES contract pays, in pips of the dollar. NO gets
            the rest.
    """

    ticker: str
    result: Literal["yes", "no", "void"]
    at: datetime
    yes_pays: PricePips

    def __post_init__(self) -> None:
        """Refuse a payout outside the dollar.

        Raises:
            ValueError: If a YES contract would pay less than nothing or more
                than the dollar.
        """
        if not 0 <= self.yes_pays.value <= PIPS_PER_DOLLAR:
            raise ValueError(f"{self.ticker} can't pay {self.yes_pays.value} pips")

    def pays(self, side: Literal["yes", "no"]) -> PricePips:
        """Return what one contract on ``side`` pays, in pips of the dollar."""
        if side == "yes":
            return self.yes_pays
        return PricePips(PIPS_PER_DOLLAR - self.yes_pays.value)


def settled_as(
    ticker: str, result: str, at: datetime, stated: int | None = None
) -> RecordedResult:
    """Build one market's result, refusing one no market can have.

    Args:
        ticker: The market.
        result: ``yes``, ``no`` or ``void``.
        at: When it settled.
        stated: What each YES contract pays, in pips; only for a void.

    Returns:
        The result.

    Raises:
        ValueError: If the result isn't one a market can have, a void doesn't
            say how it pays, or a market with an answer says it anyway.
    """
    if result == _VOID and stated is None:
        raise ValueError(f"{ticker} is void but doesn't say what a YES contract pays")
    if result != _VOID and stated is not None:
        raise ValueError(f"{ticker}: only a voided market says what YES pays")
    pays = stated if result == _VOID else _YES_PAYS.get(result)
    if pays is None:
        raise ValueError(f"{ticker} can't settle as {result!r}")
    return RecordedResult(
        ticker=ticker,
        result=cast('Literal["yes", "no", "void"]', result),
        at=at,
        yes_pays=PricePips(pays),
    )


@dataclass(frozen=True, slots=True)
class AccountHistory:
    """Everything a recording says happened to the account.

    Attributes:
        cash: The money that came and went, in the order it was recorded.
        results: The market results, in the order they were recorded. A later
            one for the same market corrects the one before.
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
            settled_as(
                entry["ticker"],
                entry["result"],
                parse_instant(entry["at"], "at"),
                entry.get("yes_pays"),
            )
            for entry in data["results"]
        ),
    )

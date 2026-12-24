"""Read what the ledger booked, as dated entries a report can add up (issue #694).

The statement for tax time and the ones that come after it all start from the same
few kinds of entry. This is the one place that knows how each is written down.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import TYPE_CHECKING, Final, Literal

from windbreak.numeric import (
    ContractCentis,
    PricePips,
    RoundingDirection,
    money_from_price_and_count,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from windbreak.ledger.store import LedgerRecord

#: The component whose entries describe this account. One ledger file can carry
#: other processes' rows.
_BOOKKEEPER: Final = "scheduler"

#: What an entry can be. ``moved`` is money that reached or left the pocket by
#: itself, and ``war_chest`` is money that reached or left the war chest.
Kind = Literal["bet", "payout", "interest", "moved", "war_chest"]

#: The kinds that are gains, losses or stakes, and not just money changing places.
RESULT_KINDS: Final[frozenset[Kind]] = frozenset({"bet", "payout", "interest"})

#: What each of the ledger's booked rows is.
_KINDS: Final[Mapping[str, Kind]] = {
    "FillAccounted": "bet",
    "SettlementAccounted": "payout",
    "CashMovementAccounted": "moved",
    "WarChestAccounted": "war_chest",
}


@dataclass(frozen=True, slots=True)
class Entry:
    """One thing that happened to the money.

    Attributes:
        at: When, in UTC. An older row that didn't record it has the time it was
            booked.
        kind: What it was.
        amount_micros: The change in cash: negative for a bet, with its fee. For
            the war chest it is the change in what waits there.
        market: The market, or empty when it wasn't about one.
        contracts_centis: How many contracts were bought, positive for "yes" and
            negative for "no"; zero for anything but a bet.
        price_pips: What each one cost; zero when the ledger didn't record it.
    """

    at: datetime
    kind: Kind
    amount_micros: int
    market: str = ""
    contracts_centis: int = 0
    price_pips: int = 0

    @property
    def cost_micros(self) -> int | None:
        """Return the bet's cost without its fee, or ``None`` if nobody can say."""
        if not self.price_pips:
            return None
        return money_from_price_and_count(
            PricePips(self.price_pips),
            ContractCentis(abs(self.contracts_centis)),
            rounding=RoundingDirection.OVERSTATE_COST,
        ).value

    @property
    def fee_micros(self) -> int | None:
        """Return the bet's fee, or ``None`` if nobody can say."""
        cost = self.cost_micros
        return None if cost is None else -self.amount_micros - cost


def _entry(record: LedgerRecord) -> Entry | None:
    """Read one ledger record, if it is one of this account's booked rows."""
    kind = _KINDS.get(record.event_type)
    if kind is None or record.component != _BOOKKEEPER:
        return None
    row = json.loads(record.payload_json)["data"]
    if kind == "war_chest":
        day = datetime.combine(date.fromisoformat(row["on"]), time(), UTC)
        return Entry(at=day, kind=kind, amount_micros=row["amount_delta_micros"])
    return Entry(
        at=datetime.fromisoformat(
            row.get("happened_at") or record.created_at
        ).astimezone(UTC),
        kind="interest" if row.get("kind") == "interest" else kind,
        amount_micros=row["cash_delta_micros"],
        market=row.get("ticker", ""),
        contracts_centis=row["position_delta_centis"] if kind == "bet" else 0,
        price_pips=row.get("price_pips", 0),
    )


def read_books(records: Iterable[LedgerRecord]) -> tuple[Entry, ...]:
    """Return everything booked for this account.

    Args:
        records: The ledger's records.

    Returns:
        The entries, oldest first. A market that settled with only a waiting order
        in it paid nothing on no bet, so it has none.
    """
    entries = [entry for record in records if (entry := _entry(record)) is not None]
    bet_on = {entry.market for entry in entries if entry.kind == "bet"}
    kept = [
        entry
        for entry in entries
        if entry.kind != "payout" or entry.amount_micros or entry.market in bet_on
    ]
    return tuple(sorted(kept, key=lambda entry: entry.at))

"""Rebuild the paper account from the books after a restart (issue #673).

The paper account is only in memory. The ledger holds every bet, payday, payout
and cancelled order it ever had, so this reads them back and the account carries
on. The kernel works out what to expect from the same rows with its own sums, so
a mistake here shows up as a mismatch on the first beat.

A bet reaches the books as soon as it's placed. If the program dies in between,
that pretend bet never happened: neither the books nor the account has it.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from windbreak.connector.models import CashMovement, Fill, Settlement
from windbreak.connector.past_account import PastAccount
from windbreak.numeric import ContractCentis, MoneyMicros, PricePips
from windbreak.scheduler.savings_plan import TO_POCKET

if TYPE_CHECKING:
    from collections.abc import Iterable

    from windbreak.ledger.store import LedgerRecord

#: The ledger rows this reads.
_FILL: Final = "FillAccounted"
_ORDER: Final = "RestingOrderAccounted"
_CANCELLED: Final = "RestingOrderCancelled"
_CASH: Final = "CashMovementAccounted"
_SETTLED: Final = "SettlementAccounted"
_WAR_CHEST: Final = "WarChestAccounted"


def read_past_account(
    records: Iterable[LedgerRecord], *, component: str
) -> PastAccount:
    """Read back everything an earlier run did to the paper account.

    Args:
        records: The whole ledger, oldest first.
        component: The label on this account's entries. Rows with any other
            belong to another program sharing the ledger.

    Returns:
        What happened, ready to hand to the account.

    Raises:
        ValueError: If a bet was booked before its price was kept, so what the
            account holds can't be worked out.
    """
    rows: dict[str, list[tuple[datetime, dict[str, Any]]]] = {}
    for record in records:
        if record.component == component:
            entry = json.loads(record.payload_json)["data"]
            # When it happened, or when it was booked if the row doesn't say.
            at = datetime.fromisoformat(entry.get("happened_at") or record.created_at)
            rows.setdefault(record.event_type, []).append((at, entry))
    fills = tuple(_fill(at, entry) for at, entry in rows.get(_FILL, ()))
    return PastAccount(
        fills=fills,
        fill_cash_micros={
            entry["fill_id"]: -entry["cash_delta_micros"]
            for _, entry in rows.get(_FILL, ())
        },
        cash_movements=_cash_movements(rows),
        settlements=tuple(
            _settlement(at, entry) for at, entry in rows.get(_SETTLED, ())
        ),
        waiting_order_ids=_still_waiting(rows),
        last_fill_number=max((_number(fill.id) for fill in fills), default=0),
        last_order_number=max(
            (_number(entry["venue_order_id"]) for _, entry in rows.get(_ORDER, ())),
            default=0,
        ),
    )


def _fill(at: datetime, entry: dict[str, Any]) -> Fill:
    """Read one booked bet.

    Args:
        at: When it happened.
        entry: The row's own fields.

    Returns:
        The bet, in the price of the side that was bought.

    Raises:
        ValueError: If the row is from before prices were kept.
    """
    price = entry.get("price_pips", 0)
    if price <= 0:
        raise ValueError(
            "this ledger was written by an older version that didn't keep the "
            "price of each bet, so the paper account can't be rebuilt from it; "
            "start again with a new ledger file"
        )
    delta = entry["position_delta_centis"]
    return Fill(
        id=entry["fill_id"],
        ticker=entry["ticker"],
        side="yes" if delta > 0 else "no",
        price=PricePips(price),
        quantity=ContractCentis(abs(delta)),
        ts=at,
        order_id=entry["venue_order_id"] or None,
    )


def _settlement(at: datetime, entry: dict[str, Any]) -> Settlement:
    """Read one booked payout.

    Args:
        at: When it happened.
        entry: The row's own fields.

    Returns:
        The settlement.
    """
    return Settlement(
        id=entry["settlement_id"],
        ticker=entry["ticker"],
        result=entry["result"],
        payout=MoneyMicros(entry["cash_delta_micros"]),
        closed=ContractCentis(-entry["position_delta_centis"]),
        ts=at,
        released_order_ids=tuple(entry["released_order_ids"]),
    )


def _cash_movements(
    rows: dict[str, list[tuple[datetime, dict[str, Any]]]],
) -> tuple[CashMovement, ...]:
    """Read every payday, and any move the pocket never got.

    The war chest books a move before the pocket receives it. If the program
    stopped in between, the money left one and never reached the other, so it's
    delivered now.

    Args:
        rows: This account's rows, by type.

    Returns:
        The movements. One that isn't booked yet is booked on the next beat.
    """
    booked = [
        CashMovement(
            id=entry["movement_id"],
            kind=entry["kind"],
            amount=MoneyMicros(entry["cash_delta_micros"]),
            ts=at,
        )
        for at, entry in rows.get(_CASH, ())
    ]
    arrived = {movement.id for movement in booked}
    undelivered = [
        CashMovement(
            id=entry["entry_id"],
            kind="transfer",
            amount=MoneyMicros(-entry["amount_delta_micros"]),
            ts=at,
        )
        for at, entry in rows.get(_WAR_CHEST, ())
        if entry["kind"] == TO_POCKET and entry["entry_id"] not in arrived
    ]
    return (*booked, *undelivered)


def _still_waiting(
    rows: dict[str, list[tuple[datetime, dict[str, Any]]]],
) -> tuple[str, ...]:
    """Return the orders nothing in the books has finished, oldest first.

    Args:
        rows: This account's rows, by type.

    Returns:
        The orders' ids.
    """
    left = {
        entry["venue_order_id"]: entry["resting_quantity_centis"]
        for _, entry in rows.get(_ORDER, ())
    }
    for _, entry in rows.get(_FILL, ()):
        if entry["venue_order_id"] in left:
            left[entry["venue_order_id"]] -= abs(entry["position_delta_centis"])
    gone = {entry["venue_order_id"] for _, entry in rows.get(_CANCELLED, ())}
    for _, entry in rows.get(_SETTLED, ()):
        gone.update(entry["released_order_ids"])
    return tuple(
        order_id
        for order_id, centis in left.items()
        if centis > 0 and order_id not in gone
    )


def _number(paper_id: str) -> int:
    """Return the number at the end of one of the paper account's ids."""
    return int(paper_id.rpartition("-")[2])

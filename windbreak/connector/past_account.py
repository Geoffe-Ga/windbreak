"""What the books say already happened to the paper account (issue #673).

The paper account lives only in the program. When the program restarts, this is
what it's handed so it can carry on: the bets it placed, the money it received
and the markets that paid it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from windbreak.connector.models import CashMovement, Fill, Settlement


@dataclass(frozen=True, slots=True)
class PastAccount:
    """Everything an earlier run did to the account, oldest first.

    Attributes:
        fills: Every bet placed.
        fill_cash_micros: What each fill cost with its fee, by fill id.
        cash_movements: Every payday and transfer.
        settlements: Every payout, and every correction to one.
        waiting_order_ids: The orders that were still waiting when it stopped.
        last_fill_number: The number in the last fill's id.
        last_order_number: The number in the last waiting order's id.
    """

    fills: tuple[Fill, ...] = ()
    fill_cash_micros: Mapping[str, int] = field(default_factory=dict)
    cash_movements: tuple[CashMovement, ...] = ()
    settlements: tuple[Settlement, ...] = ()
    waiting_order_ids: tuple[str, ...] = ()
    last_fill_number: int = 0
    last_order_number: int = 0

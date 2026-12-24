"""The stop at half the pocket (issue #666).

SPEC §1.3 has the rule: when the pocket falls far enough below the money moved
into it, the bot places no new bets until the owner restarts it.

A restart counts from what was left. Counting from the first dollar again would
stop the bot the moment it started, because the lost money isn't put back. What
was left, and what had been moved in by then, go on the ledger as a
``PocketRestarted`` row, so every later run counts from the same place.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from windbreak.ledger.store import ReverseTypeScan
from windbreak.numeric import MoneyMicros
from windbreak.riskkernel.checks import has_lost_share
from windbreak.riskkernel.kill import KillTrigger
from windbreak.scheduler.savings_plan import money_outside_the_pocket

if TYPE_CHECKING:
    from collections.abc import Iterator

    from windbreak.config import SavingsConfig
    from windbreak.ledger.store import LedgerStore

#: The ledger rows this reads.
_KILL_ENGAGED: Final = "KillEngaged"
_KILL_REARMED: Final = "KillReArmed"
_POCKET_RESTARTED: Final = "PocketRestarted"


@dataclass(frozen=True, slots=True)
class Pocket:
    """The pocket as it stands, and what its losses are counted from.

    Attributes:
        moved_in: The money moved into it, up to its limit.
        base: What losses are counted from: ``moved_in``, or after a restart
            what was left then plus anything moved in since.
        value: What it's worth now, with each open bet at what it cost.
    """

    moved_in: MoneyMicros
    base: MoneyMicros
    value: MoneyMicros

    def must_stop(self, share_ppm: int) -> bool:
        """Return whether losses have reached the share that stops the bot.

        An empty pocket that never held anything hasn't lost anything.

        Args:
            share_ppm: The share of ``base`` that may be lost, in ppm.

        Returns:
            ``True`` when the bot must stop until the owner restarts it.
        """
        return self.base.value > 0 and has_lost_share(self.base, self.value, share_ppm)


def read_pocket(
    store: LedgerStore,
    *,
    equity_micros: int,
    moved_in_micros: int,
    settings: SavingsConfig,
) -> Pocket:
    """Work out where the pocket stands.

    Args:
        store: The ledger, for the last restart.
        equity_micros: What the whole account is worth, in micros.
        moved_in_micros: What the account opened with and has been paid since,
            less what was moved out, in micros.
        settings: The pocket's limit.

    Returns:
        The pocket.
    """
    outside = money_outside_the_pocket(moved_in_micros, settings)
    moved_in = moved_in_micros - outside
    base = moved_in
    restart = next(_newest_first(store, _POCKET_RESTARTED), None)
    if restart is not None:
        since = moved_in - restart["moved_in_micros"]
        base = max(0, restart["value_micros"] + since)
    return Pocket(
        moved_in=MoneyMicros(moved_in),
        base=MoneyMicros(base),
        value=MoneyMicros(equity_micros - outside),
    )


def restart_to_record(store: LedgerStore) -> int | None:
    """Return the stop the owner has lifted that isn't on the ledger as a restart.

    Only a stop at the pocket's limit counts. Lifting any other stop leaves the
    losses counted from where they were.

    Args:
        store: The ledger.

    Returns:
        The stop's kill sequence, or ``None`` when there's nothing to record.
    """
    stops = (
        row["kill_sequence"]
        for row in _newest_first(store, _KILL_ENGAGED)
        if row["trigger"] == KillTrigger.POCKET_STOP.name
    )
    stop = next(stops, None)
    if stop is None or _has(store, _POCKET_RESTARTED, stop):
        return None
    return stop if _has(store, _KILL_REARMED, stop) else None


def _has(store: LedgerStore, event_type: str, kill_sequence: int) -> bool:
    """Return whether a row of this type names this kill."""
    rows = _newest_first(store, event_type)
    return any(row["kill_sequence"] == kill_sequence for row in rows)


def _newest_first(store: LedgerStore, event_type: str) -> Iterator[dict[str, Any]]:
    """Yield the contents of each row of one type, newest first.

    Args:
        store: The ledger. One that can walk backwards is asked for this type
            alone; any other is read whole.
        event_type: The type wanted.

    Yields:
        Each row's own fields.
    """
    records = (
        store.iter_records_of_type_reversed(event_type)
        if isinstance(store, ReverseTypeScan)
        else (
            record
            for record in reversed(tuple(store.read_all()))
            if record.event_type == event_type
        )
    )
    for record in records:
        yield json.loads(record.payload_json)["data"]

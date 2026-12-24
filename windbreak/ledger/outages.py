"""Remember each outage on the ledger, so a restart doesn't start it over (issue #734).

The owner is told about an outage only once it has lasted a while, and only once. A
program that restarts in the middle has to know when it began and whether they were
told, so both are written down.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from windbreak.ledger.events import Event

if TYPE_CHECKING:
    from windbreak.ledger.store import ReverseTypeScan

#: The payload version stamped on this module's event.
_SCHEMA_VERSION: Final = 1

#: An outage has begun, the owner was told about it, or it's over.
STARTED: Final = "started"
TOLD: Final = "told"
OVER: Final = "over"

_STAGES: Final = frozenset({STARTED, TOLD, OVER})


@dataclass(frozen=True)
class OutageNoted(Event):
    """Records one step of an outage.

    Attributes:
        source: What can't be reached.
        stage: :data:`STARTED`, :data:`TOLD` or :data:`OVER`.
        since_epoch_s: When the outage began, in whole epoch seconds.
    """

    source: str
    stage: str
    since_epoch_s: int
    event_type: str = field(init=False)
    payload_schema_version: int = field(init=False)
    payload: dict[str, object] = field(init=False)

    def __post_init__(self) -> None:
        """Assemble the payload and base fields.

        Raises:
            ValueError: If ``stage`` isn't one of the three.
        """
        if self.stage not in _STAGES:
            raise ValueError(f"unknown outage stage: {self.stage!r}")
        payload: dict[str, object] = {
            "source": self.source,
            "stage": self.stage,
            "since_epoch_s": self.since_epoch_s,
        }
        object.__setattr__(self, "event_type", type(self).__name__)
        object.__setattr__(self, "payload_schema_version", _SCHEMA_VERSION)
        object.__setattr__(self, "payload", payload)


def read_open_outages(
    store: ReverseTypeScan, *, component: str
) -> dict[str, tuple[int, bool]]:
    """Read back the outages one program was in when it stopped.

    Args:
        store: The ledger.
        component: The program. Another one on the same ledger has its own.

    Returns:
        For each outage that isn't over, when it began and whether the owner was
        told.
    """
    newest: dict[str, tuple[int, str]] = {}
    for record in store.iter_records_of_type_reversed(OutageNoted.__name__):
        if record.component == component:
            row = json.loads(record.payload_json)["data"]
            newest.setdefault(row["source"], (row["since_epoch_s"], row["stage"]))
    return {
        source: (since, stage == TOLD)
        for source, (since, stage) in newest.items()
        if stage != OVER
    }

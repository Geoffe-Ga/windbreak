"""What the ledger says about outages, for a restarted program (issue #734)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from windbreak.ledger.outages import OutageNoted, read_open_outages
from windbreak.ledger.store import SqliteLedgerStore

if TYPE_CHECKING:
    from pathlib import Path


def _note(
    store: SqliteLedgerStore, source: str, stage: str, *, component: str = "pipeline"
) -> None:
    """Write one row about an outage that began at second 100."""
    store.append(
        OutageNoted(component=component, source=source, stage=stage, since_epoch_s=100)
    )


def test_only_outages_that_aren_t_over_are_open(tmp_path: Path) -> None:
    """The newest row about each one says how it stands."""
    store = SqliteLedgerStore(tmp_path / "ledger.db")
    _note(store, "exchange", "started")
    _note(store, "exchange", "told")
    _note(store, "account", "started")
    _note(store, "over-now", "started")
    _note(store, "over-now", "over")
    _note(store, "another-program", "started", component="riskkernel")

    found = read_open_outages(store, component="pipeline")

    assert found == {"exchange": (100, True), "account": (100, False)}


def test_an_unknown_stage_is_refused() -> None:
    """A row that can't be read back is never written."""
    with pytest.raises(ValueError, match="stage"):
        OutageNoted(component="x", source="exchange", stage="ended", since_epoch_s=1)

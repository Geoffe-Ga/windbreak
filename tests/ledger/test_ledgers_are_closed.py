"""The suite closes the ledgers its tests open (see ``closed_ledgers``)."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

import pytest

from tests.conftest import closed_ledgers
from windbreak.ledger.store import SqliteLedgerStore

if TYPE_CHECKING:
    from pathlib import Path


def test_a_ledger_a_test_leaves_open_is_closed_after_it(tmp_path: Path) -> None:
    """Not whenever the garbage collector gets to it."""
    before = SqliteLedgerStore(tmp_path / "before.db")
    with pytest.raises(RuntimeError, match="the test failed"), closed_ledgers():
        left = SqliteLedgerStore(tmp_path / "left.db")
        assert left.read_all() == []
        raise RuntimeError("the test failed")

    assert before.read_all() == []
    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        left.read_all()

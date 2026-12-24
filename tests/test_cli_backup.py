"""``windbreak backup-key``, ``backup`` and ``restore-backup`` (issue #201)."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

from windbreak.ledger.events import ModeHeartbeat
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.main import main

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(name="ledger")
def _ledger(tmp_path: Path) -> Path:
    """A ledger with one row."""
    path = tmp_path / "ledger.db"
    store = SqliteLedgerStore(path)
    store.append(ModeHeartbeat(component="pipeline", mode="PAPER", beat=1))
    store.close()
    return path


def _types(ledger: Path) -> list[str]:
    """Which rows a ledger holds."""
    store = SqliteLedgerStore(ledger)
    try:
        return [record.event_type for record in store.read_all()]
    finally:
        store.close()


def _settings(tmp_path: Path, public_key: str) -> Path:
    """Write settings that back up into a new folder."""
    path = tmp_path / "config.yaml"
    path.write_text(
        f"ops:\n  backup_dir: {tmp_path / 'backups'}\n"
        f"  backup_public_key: {public_key}\n",
        encoding="utf-8",
    )
    return path


def test_an_owner_can_make_a_key_back_up_and_restore(
    ledger: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The whole way round, with what each step prints."""
    key = tmp_path / "owner.key"
    assert main(["backup-key", "--output", str(key)]) == 0
    said = capsys.readouterr().out
    assert "SECRET" not in said
    match = re.search(r"backup_public_key: (age1\w+)", said)
    assert match is not None
    config = _settings(tmp_path, match[1])

    args = ["backup", "--ledger-path", str(ledger), "--config", str(config)]
    assert main(args) == 0
    [backup] = (tmp_path / "backups").iterdir()
    assert f"first 1 rows to {backup}" in capsys.readouterr().out
    assert _types(ledger) == ["ModeHeartbeat", "BackupMade"]

    back = tmp_path / "back.db"
    args = ["--backup", str(backup), "--key-file", str(key), "--output", str(back)]
    assert main(["restore-backup", *args]) == 0
    assert "Restored 1 rows" in capsys.readouterr().out
    assert _types(back) == ["ModeHeartbeat"]


def test_a_backup_needs_a_public_key_in_the_settings(
    ledger: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without one there's nothing to lock it with."""
    config = _settings(tmp_path, "null")

    args = ["backup", "--ledger-path", str(ledger), "--config", str(config)]
    assert main(args) == 1

    assert "set ops.backup_public_key first" in capsys.readouterr().err
    assert _types(ledger) == ["ModeHeartbeat"]


def test_each_command_says_what_went_wrong(
    ledger: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """On one line, with a failing exit code."""
    config = _settings(tmp_path, "age1mistyped")
    here = str(ledger)

    assert main(["backup", "--ledger-path", here, "--config", str(config)]) == 1
    assert main(["backup-key", "--output", here]) == 1
    args = ["--backup", here, "--key-file", here, "--output", str(tmp_path / "x.db")]
    assert main(["restore-backup", *args]) == 1

    errors = capsys.readouterr().err
    assert "isn't a public key" in errors
    assert "is there already" in errors
    assert "can't read" in errors
    assert _types(ledger) == ["ModeHeartbeat"]

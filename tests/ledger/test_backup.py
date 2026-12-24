"""The ledger's encrypted backups (issue #201)."""

from __future__ import annotations

import sqlite3
import stat
from typing import TYPE_CHECKING

import pytest

from windbreak.ledger.backup import (
    BACKUPS_KEPT,
    BackupError,
    drop_old_backups,
    make_key,
    restore_backup,
    write_backup,
)
from windbreak.ledger.events import ModeHeartbeat
from windbreak.ledger.store import SqliteLedgerStore

if TYPE_CHECKING:
    from pathlib import Path

#: 2026-12-24T18:30:00Z.
_NOW = 1_798_137_000


@pytest.fixture(name="ledger")
def _ledger(tmp_path: Path) -> Path:
    """A ledger with three rows."""
    path = tmp_path / "bot" / "ledger.db"
    path.parent.mkdir()
    store = SqliteLedgerStore(path)
    for beat in range(1, 4):
        store.append(ModeHeartbeat(component="pipeline", mode="PAPER", beat=beat))
    store.close()
    return path


@pytest.fixture(name="key_file")
def _key_file(tmp_path: Path) -> Path:
    """Where the owner's key is kept."""
    return tmp_path / "owner.key"


@pytest.fixture(name="public_key")
def _public_key(key_file: Path) -> str:
    """The half of the owner's key that only locks."""
    return make_key(key_file)


@pytest.fixture(name="folder")
def _folder(tmp_path: Path) -> Path:
    """Where backups go."""
    path = tmp_path / "backups"
    path.mkdir()
    return path


def _rows(path: Path) -> list[object]:
    """Read every row of a ledger, checking its chain."""
    store = SqliteLedgerStore(path)
    try:
        store.verify_chain()
        return list(store.read_all())
    finally:
        store.close()


def test_a_backup_opens_with_the_owner_s_key_and_holds_every_row(
    ledger: Path, folder: Path, public_key: str, key_file: Path, tmp_path: Path
) -> None:
    """What comes back is the ledger, row for row."""
    backup = write_backup(ledger, folder, public_key, now_epoch_s=_NOW)
    restored = tmp_path / "restored.db"

    head = restore_backup(backup.path, key_file, restored)

    assert backup.path == folder / "windbreak-20261224T183000Z.db.age"
    assert backup.sequence_number == head == 3
    assert _rows(restored) == _rows(ledger)
    assert stat.S_IMODE(restored.stat().st_mode) == 0o600


def test_a_backup_can_be_made_while_the_bot_is_writing(
    ledger: Path, folder: Path, public_key: str, key_file: Path, tmp_path: Path
) -> None:
    """Rows still in SQLite's side file are in the backup too."""
    store = SqliteLedgerStore(ledger)
    try:
        store.append(ModeHeartbeat(component="pipeline", mode="PAPER", beat=4))
        backup = write_backup(ledger, folder, public_key, now_epoch_s=_NOW)
        store.append(ModeHeartbeat(component="pipeline", mode="PAPER", beat=5))
    finally:
        store.close()

    assert restore_backup(backup.path, key_file, tmp_path / "restored.db") == 4


def test_a_backup_shows_nothing_without_the_key(
    ledger: Path, folder: Path, public_key: str
) -> None:
    """Whoever finds the file learns nothing, and no open copy is left behind."""
    backup = write_backup(ledger, folder, public_key, now_epoch_s=_NOW)

    locked = backup.path.read_bytes()
    assert locked.startswith(b"age-encryption.org/v1")
    assert b"ModeHeartbeat" not in locked
    assert b"SQLite" not in locked
    assert [path.name for path in folder.iterdir()] == [backup.path.name]
    assert list(ledger.parent.glob("backup-*")) == []


def test_an_empty_ledger_can_be_backed_up(
    tmp_path: Path, folder: Path, public_key: str, key_file: Path
) -> None:
    """A bot's first backup may come before its first row."""
    ledger = tmp_path / "new.db"
    SqliteLedgerStore(ledger).close()

    backup = write_backup(ledger, folder, public_key, now_epoch_s=_NOW)

    assert backup.sequence_number == 0
    assert restore_backup(backup.path, key_file, tmp_path / "restored.db") == 0


def test_a_ledger_whose_rows_do_not_add_up_is_not_backed_up(
    ledger: Path, folder: Path, public_key: str
) -> None:
    """A good backup is never followed by one of a damaged ledger."""
    conn = sqlite3.connect(ledger)
    conn.execute("UPDATE ledger SET payload_json = '{}' WHERE sequence_number = 2")
    conn.commit()
    conn.close()

    with pytest.raises(BackupError, match="damaged at row 2"):
        write_backup(ledger, folder, public_key, now_epoch_s=_NOW)

    assert list(folder.iterdir()) == []
    assert list(ledger.parent.glob("backup-*")) == []


def test_a_missing_ledger_is_not_made_by_backing_it_up(
    tmp_path: Path, folder: Path, public_key: str
) -> None:
    """A mistyped path is an error, not an empty backup."""
    with pytest.raises(BackupError, match="can't read the ledger"):
        write_backup(tmp_path / "typo.db", folder, public_key, now_epoch_s=_NOW)

    assert not (tmp_path / "typo.db").exists()


def test_a_missing_folder_is_not_made(
    ledger: Path, tmp_path: Path, public_key: str
) -> None:
    """The disk that isn't plugged in must not turn into a folder on this one."""
    with pytest.raises(BackupError, match="can't write to"):
        write_backup(ledger, tmp_path / "usb", public_key, now_epoch_s=_NOW)

    assert not (tmp_path / "usb").exists()


@pytest.mark.parametrize("key", ["age1notakey", "", "AGE-SECRET-KEY-1ABC"])
def test_a_mistyped_public_key_is_refused(ledger: Path, folder: Path, key: str) -> None:
    """Nothing is written that nobody could open, and a secret isn't repeated."""
    with pytest.raises(BackupError, match="isn't a public key") as refusal:
        write_backup(ledger, folder, key, now_epoch_s=_NOW)

    assert "SECRET" not in str(refusal.value)

    assert list(folder.iterdir()) == []


def test_a_new_key_is_readable_only_by_its_owner(key_file: Path) -> None:
    """The file says what it is, and nobody else on the machine can read it."""
    public = make_key(key_file)

    text = key_file.read_text(encoding="utf-8")
    assert public.startswith("age1")
    assert f"# public key: {public}\n" in text
    assert text.count("AGE-SECRET-KEY-1") == 1
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600


def test_a_key_is_never_written_over_another_file(key_file: Path) -> None:
    """The old key may be the only one that opens the old backups."""
    make_key(key_file)
    before = key_file.read_bytes()

    with pytest.raises(BackupError, match="already"):
        make_key(key_file)

    assert key_file.read_bytes() == before


def test_a_key_that_can_t_be_written_is_an_error(tmp_path: Path) -> None:
    """The owner never sees a public key whose other half was lost."""
    with pytest.raises(BackupError, match="can't write"):
        make_key(tmp_path / "nowhere" / "owner.key")


def test_the_wrong_key_restores_nothing(
    ledger: Path, folder: Path, public_key: str, tmp_path: Path
) -> None:
    """And leaves nothing behind that looks like a ledger."""
    backup = write_backup(ledger, folder, public_key, now_epoch_s=_NOW)
    other = tmp_path / "other.key"
    make_key(other)
    target = tmp_path / "out" / "restored.db"
    target.parent.mkdir()

    with pytest.raises(BackupError, match="can't open"):
        restore_backup(backup.path, other, target)

    assert list(target.parent.iterdir()) == []


def test_a_damaged_backup_restores_nothing(
    ledger: Path, folder: Path, public_key: str, key_file: Path, tmp_path: Path
) -> None:
    """One changed byte is enough to refuse it."""
    backup = write_backup(ledger, folder, public_key, now_epoch_s=_NOW)
    locked = bytearray(backup.path.read_bytes())
    locked[-1] ^= 1
    backup.path.write_bytes(locked)
    target = tmp_path / "out" / "restored.db"
    target.parent.mkdir()

    with pytest.raises(BackupError, match="can't open"):
        restore_backup(backup.path, key_file, target)

    assert list(target.parent.iterdir()) == []


def test_restoring_never_writes_over_a_file(
    ledger: Path, folder: Path, public_key: str, key_file: Path
) -> None:
    """Above all not over the ledger that's in use."""
    backup = write_backup(ledger, folder, public_key, now_epoch_s=_NOW)
    before = ledger.read_bytes()

    with pytest.raises(BackupError, match="already"):
        restore_backup(backup.path, key_file, ledger)

    assert ledger.read_bytes() == before


@pytest.mark.parametrize("contents", ["", "# nothing here\n", "AGE-SECRET-KEY-1X\n"])
def test_a_key_file_without_a_key_is_refused_and_never_repeated(
    ledger: Path, folder: Path, public_key: str, tmp_path: Path, contents: str
) -> None:
    """The message names the file, not what's in it."""
    backup = write_backup(ledger, folder, public_key, now_epoch_s=_NOW)
    bad = tmp_path / "bad.key"
    bad.write_text(contents, encoding="utf-8")

    with pytest.raises(BackupError, match=r"no key in .*bad\.key") as refusal:
        restore_backup(backup.path, bad, tmp_path / "restored.db")

    assert "AGE-SECRET-KEY" not in str(refusal.value)


def test_a_missing_backup_is_an_error(key_file: Path, tmp_path: Path) -> None:
    """A mistyped name is said back."""
    make_key(key_file)

    with pytest.raises(BackupError, match=r"can't open .*gone\.age"):
        restore_backup(tmp_path / "gone.age", key_file, tmp_path / "restored.db")


def test_a_missing_key_file_is_an_error(
    ledger: Path, folder: Path, public_key: str, tmp_path: Path
) -> None:
    """Said plainly, not as a traceback."""
    backup = write_backup(ledger, folder, public_key, now_epoch_s=_NOW)

    with pytest.raises(BackupError, match="can't read"):
        restore_backup(backup.path, tmp_path / "gone.key", tmp_path / "restored.db")


def test_only_the_newest_backups_are_kept(folder: Path) -> None:
    """And nothing else in the folder is touched."""
    (folder / "photo.age").touch()
    names = [f"windbreak-202612{n:02d}T000000Z.db.age" for n in range(1, 32)]
    names += [f"windbreak-202701{n:02d}T000000Z.db.age" for n in range(1, 4)]
    for name in names:
        (folder / name).touch()

    drop_old_backups(folder)

    kept = sorted(path.name for path in folder.glob("windbreak-*"))
    assert kept == names[-BACKUPS_KEPT:]
    assert (folder / "photo.age").exists()

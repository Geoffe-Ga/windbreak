"""Encrypted copies of the ledger, for the day its disk is lost (issue #201).

A backup is locked with the public half of the owner's key, in the ``age`` format.
The bot holds only that half, so it can make backups and can't read them. The other
half stays with the owner, away from the bot's machine.

The ledger is copied with SQLite's own backup call, which takes one consistent
moment of it while the bot goes on writing. The copy's hash chain is checked before
it's locked and again when it's restored.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import pyrage

from windbreak.ledger.events import Event
from windbreak.ledger.store import (
    ChainIntegrityError,
    LedgerLockedError,
    SqliteLedgerStore,
)

_LOGGER = logging.getLogger(__name__)

#: How many backups are kept. Each holds the whole ledger, so an older one matters
#: only when something went wrong and nobody noticed.
BACKUPS_KEPT: Final = 30

#: What every backup's name looks like. They sort by age.
_NAMES: Final = "windbreak-*.db.age"
_NAME: Final = "windbreak-{at:%Y%m%dT%H%M%SZ}.db.age"

#: How the line that holds the secret half of a key begins.
_SECRET_PREFIX: Final = "AGE-SECRET-KEY-"

#: Only the owner of a file may read or write it.
_PRIVATE: Final = 0o600


class BackupError(Exception):
    """A backup, a key or a restored ledger couldn't be made."""


@dataclass(frozen=True)
class Backup:
    """One backup that was made.

    Attributes:
        path: The encrypted file.
        sequence_number: The newest ledger row in it, or 0 for an empty ledger.
    """

    path: Path
    sequence_number: int


@dataclass(frozen=True)
class BackupMade(Event):
    """Records that a backup was made, so a restart knows when the last one was.

    Attributes:
        file: The backup's file name.
        up_to: The newest ledger row in it.
        at_epoch_s: When it was made.
    """

    file: str
    up_to: int
    at_epoch_s: int
    event_type: str = field(init=False)
    payload_schema_version: int = field(init=False)
    payload: dict[str, object] = field(init=False)

    def __post_init__(self) -> None:
        """Assemble the payload and base fields."""
        object.__setattr__(self, "event_type", type(self).__name__)
        object.__setattr__(self, "payload_schema_version", 1)
        object.__setattr__(
            self,
            "payload",
            {"file": self.file, "up_to": self.up_to, "at_epoch_s": self.at_epoch_s},
        )


def write_backup(
    ledger_path: Path, folder: Path, public_key: str, *, now_epoch_s: int
) -> Backup:
    """Write one encrypted backup of a ledger.

    Args:
        ledger_path: The ledger. It may be in use.
        folder: Where the backup goes. It has to exist: a disk that isn't plugged in
            is an error, not a reason to make a folder on this one.
        public_key: The public half of the owner's key.
        now_epoch_s: The current time, which names the file.

    Returns:
        The backup.

    Raises:
        BackupError: If the backup couldn't be made. Nothing is left behind.
    """
    try:
        recipient = pyrage.x25519.Recipient.from_str(public_key)
    except pyrage.RecipientError as error:
        # What was given isn't repeated: it may be the secret half, by mistake.
        raise BackupError(
            "what was given isn't a public key. One starts with age1"
        ) from error
    path = folder / _NAME.format(at=datetime.fromtimestamp(now_epoch_s, UTC))
    try:
        with tempfile.TemporaryDirectory(
            prefix="backup-", dir=ledger_path.parent
        ) as work:
            copy = Path(work) / "ledger.db"
            _copy_ledger(ledger_path, copy)
            newest = _check_chain(copy)
            _lock(copy, path, recipient)
    except OSError as error:
        raise BackupError(f"can't write to {folder}: {error}") from error
    return Backup(path, newest)


def restore_backup(backup: Path, key_file: Path, target: Path) -> int:
    """Turn a backup into a ledger again.

    Args:
        backup: The encrypted file.
        key_file: The file that holds the owner's secret key.
        target: The ledger to write. It must not exist yet.

    Returns:
        The newest row in the restored ledger, or 0 for an empty one.

    Raises:
        BackupError: If the ledger couldn't be restored. Nothing is left behind.
    """
    identity = _read_key(key_file)
    if target.exists():
        raise BackupError(f"{target} is there already, and isn't written over")
    try:
        with tempfile.TemporaryDirectory(prefix="restore-", dir=target.parent) as work:
            copy = Path(work) / "ledger.db"
            _unlock(backup, copy, key_file, identity)
            newest = _check_chain(copy)
            copy.chmod(_PRIVATE)
            copy.rename(target)
    except OSError as error:
        raise BackupError(f"can't restore {backup} to {target}: {error}") from error
    return newest


def make_key(path: Path) -> str:
    """Make a new key and write it to a file only this user can read.

    Args:
        path: The file to write. It must not exist yet.

    Returns:
        The public half, which locks backups and can't open them.

    Raises:
        BackupError: If the file is there already or can't be written.
    """
    identity = pyrage.x25519.Identity.generate()
    public_key = str(identity.to_public())
    try:
        with open(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _PRIVATE),
            "w",
            encoding="utf-8",
        ) as file:
            file.write(f"# public key: {public_key}\n{identity}\n")
    except FileExistsError as error:
        raise BackupError(f"{path} is there already, and isn't written over") from error
    except OSError as error:
        raise BackupError(f"can't write {path}: {error}") from error
    return public_key


def drop_old_backups(folder: Path) -> None:
    """Delete all but the newest backups in a folder.

    Args:
        folder: Where the backups are. Files with other names are left alone.
    """
    for old in sorted(folder.glob(_NAMES))[:-BACKUPS_KEPT]:
        old.unlink()


def _copy_ledger(ledger_path: Path, copy: Path) -> None:
    """Copy a ledger as it is at one moment, while others may be writing to it."""
    try:
        with (
            closing(
                sqlite3.connect(f"{ledger_path.resolve().as_uri()}?mode=ro", uri=True)
            ) as source,
            closing(sqlite3.connect(copy)) as target,
        ):
            source.backup(target)
    except sqlite3.Error as error:
        raise BackupError(f"can't read the ledger at {ledger_path}: {error}") from error


def _check_chain(copy: Path) -> int:
    """Check that a copied ledger's rows add up, and return its newest one."""
    try:
        with closing(SqliteLedgerStore(copy)) as store:
            store.verify_chain()
            head = store.head()
    except ChainIntegrityError as error:
        raise BackupError(
            f"the ledger is damaged at row {error.sequence_number}"
        ) from error
    except (sqlite3.Error, LedgerLockedError) as error:
        raise BackupError(f"the copy can't be read back: {error}") from error
    return 0 if head is None else head.sequence_number


def _lock(copy: Path, path: Path, recipient: object) -> None:
    """Encrypt a copy, so that the backup is either whole or not there."""
    partial = path.with_suffix(".part")
    try:
        pyrage.encrypt_file(str(copy), str(partial), [recipient])
        with partial.open("rb") as file:
            os.fsync(file.fileno())
        partial.replace(path)
    except pyrage.EncryptError as error:
        raise BackupError(f"can't encrypt the copy: {error}") from error
    finally:
        partial.unlink(missing_ok=True)


def _unlock(backup: Path, copy: Path, key_file: Path, identity: object) -> None:
    """Decrypt a backup. A damaged one is refused as firmly as the wrong key."""
    try:
        pyrage.decrypt_file(str(backup), str(copy), [identity])
    except (pyrage.DecryptError, OSError) as error:
        raise BackupError(
            f"can't open {backup} with the key in {key_file}: {error}"
        ) from error


def _read_key(key_file: Path) -> object:
    """Read the owner's secret key, without ever repeating what's in the file."""
    try:
        lines = key_file.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise BackupError(f"can't read {key_file}") from error
    for line in lines:
        if line.startswith(_SECRET_PREFIX):
            try:
                return pyrage.x25519.Identity.from_str(line.strip())
            except pyrage.IdentityError:
                break
    raise BackupError(f"there is no key in {key_file}")

"""Back the ledger up once a day, and stop betting when that keeps failing (#201)."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Final

from windbreak.alerts import AlertType
from windbreak.ledger.backup import (
    BackupError,
    BackupMade,
    drop_old_backups,
    write_backup,
)

if TYPE_CHECKING:
    from pathlib import Path

    from windbreak.alerts import AlertDispatcher
    from windbreak.ledger.store import SqliteLedgerStore

_LOGGER = logging.getLogger(__name__)

_HOUR_S: Final = 3_600
_DAY_S: Final = 24 * _HOUR_S

#: No new bets are made once the newest backup is this old.
_TOO_OLD_S: Final = 3 * _DAY_S


class BackupWatch:
    """Makes the daily backup, and says when there hasn't been one for too long."""

    def __init__(
        self,
        ledger: SqliteLedgerStore,
        dispatcher: AlertDispatcher,
        *,
        ledger_path: Path,
        folder: Path,
        public_key: str,
        component: str,
    ) -> None:
        """Pick up where the ledger left off.

        Args:
            ledger: Where each backup is recorded.
            dispatcher: Sends a message to the owner.
            ledger_path: The ledger's file.
            folder: Where backups go. It's made for the first backup and has to be
                there from then on, so a disk that was unplugged is noticed.
            public_key: The public half of the owner's key.
            component: The process saying so.
        """
        self._ledger = ledger
        self._dispatcher = dispatcher
        self._ledger_path = ledger_path
        self._folder = folder
        self._public_key = public_key
        self._component = component
        newest = ledger.latest_record_of_types([BackupMade.__name__])
        self._last: int | None = (
            json.loads(newest.payload_json)["data"]["at_epoch_s"] if newest else None
        )
        self._next_try = 0 if self._last is None else self._last + _DAY_S
        self._told: AlertType | None = None

    def is_overdue(self, now_epoch_s: int) -> bool:
        """Make a backup if one is due, and say whether to make no new bets.

        Until the first backup has worked there is nothing to go back to, so that
        one has to work before the first bet.

        Args:
            now_epoch_s: The current time.
        """
        if now_epoch_s >= self._next_try:
            try:
                self._make_one(now_epoch_s)
            except (BackupError, OSError) as error:
                self._next_try = now_epoch_s + _HOUR_S
                _LOGGER.warning(
                    "backup failed: %s", error, extra={"component": self._component}
                )
                self._tell(str(error), overdue=self._is_too_old(now_epoch_s))
        return self._is_too_old(now_epoch_s)

    def _is_too_old(self, now_epoch_s: int) -> bool:
        """Say whether the newest backup is missing or too old to bet on."""
        return self._last is None or now_epoch_s - self._last >= _TOO_OLD_S

    def _make_one(self, now_epoch_s: int) -> None:
        """Make a backup, record it and drop the oldest."""
        if self._last is None:
            self._folder.mkdir(parents=True, exist_ok=True)
        backup = write_backup(
            self._ledger_path, self._folder, self._public_key, now_epoch_s=now_epoch_s
        )
        self._ledger.append(
            BackupMade(
                component=self._component,
                file=backup.path.name,
                up_to=backup.sequence_number,
                at_epoch_s=now_epoch_s,
            )
        )
        self._last = now_epoch_s
        self._next_try = now_epoch_s + _DAY_S
        if self._told is not None:
            self._told = None
            for kind in (AlertType.BACKUP_FAILURE, AlertType.BACKUP_HALT):
                self._dispatcher.put_right(kind)
        try:
            drop_old_backups(self._folder)
        except OSError:
            # The new backup is safe, so this is no reason to alarm anyone.
            _LOGGER.exception("couldn't delete the oldest backups")

    def _tell(self, why: str, *, overdue: bool) -> None:
        """Tell the owner once that backups fail, and once that betting stopped."""
        kind = AlertType.BACKUP_HALT if overdue else AlertType.BACKUP_FAILURE
        if kind is self._told:
            return
        event = self._dispatcher.dispatch(
            kind,
            f"New bets are paused until a backup works: {why}."
            if overdue
            else f"The daily backup failed: {why}. New bets stop once three days have "
            "gone by without one.",
        )
        if not event.was_dropped:
            self._told = kind

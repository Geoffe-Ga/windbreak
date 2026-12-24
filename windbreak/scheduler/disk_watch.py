"""Stop betting before the disk is full, and warn the owner first (issue #693).

A bet that can't be written to the ledger is a bet nobody can account for, so
betting stops while there is still room to record why.
"""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING, Final

from windbreak.alerts import AlertType

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from windbreak.alerts import AlertDispatcher

_BYTES_PER_MB: Final = 1024 * 1024

#: The owner is warned below this many times the least room the bot needs. A bot
#: that stopped goes on again from the same level.
_WARN_AT_TIMES: Final = 2


def free_mb(path: Path) -> int:
    """Return the free room on the disk that holds a path, in whole megabytes.

    Args:
        path: A file or folder on the disk.
    """
    return shutil.disk_usage(path).free // _BYTES_PER_MB


class DiskWatch:
    """Watches the disk the ledger is on."""

    def __init__(
        self,
        path: Path,
        dispatcher: AlertDispatcher,
        *,
        least_mb: int,
        free: Callable[[Path], int] = free_mb,
    ) -> None:
        """Start with nothing said.

        Args:
            path: A folder on the disk to watch.
            dispatcher: Sends a message to the owner.
            least_mb: The least free room the bot will bet with.
            free: Reads the free room, in megabytes.
        """
        self._path = path
        self._dispatcher = dispatcher
        self._least_mb = least_mb
        self._enough_mb = least_mb * _WARN_AT_TIMES
        self._free = free
        self._warned = False
        self._full = False

    def is_full(self) -> bool:
        """Look at the disk, tell the owner if it got worse, and say if it's full.

        Returns:
            Whether to place no bets for now.
        """
        room = self._free(self._path)
        if room >= self._enough_mb:
            self._has_room()
        elif room < self._least_mb and not self._full:
            self._full = True
            self._dispatcher.dispatch(
                AlertType.DISK_HALT,
                f"Betting has stopped: the disk has only {room:,} MB free. It starts "
                f"again by itself once {self._enough_mb:,} MB is free.",
            )
        elif not self._full and not self._warned:
            self._warned = True
            self._dispatcher.dispatch(
                AlertType.DISK_LOW,
                f"The disk is filling up: {room:,} MB free. The bot stops betting "
                f"below {self._least_mb:,} MB.",
            )
        return self._full

    def _has_room(self) -> None:
        """Note that there is room, so the next time there isn't is news."""
        if self._warned or self._full:
            self._warned = self._full = False
            for kind in (AlertType.DISK_LOW, AlertType.DISK_HALT):
                self._dispatcher.put_right(kind)

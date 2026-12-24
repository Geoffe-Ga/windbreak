"""The daily backup, and what happens when it keeps failing (issue #201)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from windbreak.alerts import AlertType, LoggingLedgerWriter, QuietDispatcher
from windbreak.ledger.backup import make_key, restore_backup
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.scheduler.backup_watch import BackupWatch

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from windbreak.alerts import AlertSeverity

_HOUR = 3_600
_DAY = 24 * _HOUR
_START = 1_798_137_000


class _Phone:
    """A channel that keeps what it was sent, while it works."""

    name = "phone"

    def __init__(self) -> None:
        """Start with nothing received."""
        self.received: list[tuple[AlertType, str]] = []
        self.works = True

    def send(
        self, alert_type: AlertType, severity: AlertSeverity, message: str
    ) -> None:
        """Keep one message."""
        del severity
        if not self.works:
            raise ConnectionError("no signal")
        self.received.append((alert_type, message))

    @property
    def kinds(self) -> list[AlertType]:
        """What sorts of message came."""
        return [kind for kind, _ in self.received]


class _Setup:
    """A bot's ledger, its backup folder and its owner's phone."""

    def __init__(self, root: Path) -> None:
        """Start with an empty ledger and no backup."""
        self.root = root
        self.key_file = root / "owner.key"
        self.public_key = make_key(self.key_file)
        self.folder = root / "usb" / "backups"
        self.phone = _Phone()
        self.store = SqliteLedgerStore(root / "ledger.db")

    def watch(self) -> BackupWatch:
        """Start the watch, as a program that was just started does."""
        return BackupWatch(
            self.store,
            QuietDispatcher([self.phone], ledger_writer=LoggingLedgerWriter()),
            ledger_path=self.root / "ledger.db",
            folder=self.folder,
            public_key=self.public_key,
            component="pipeline",
        )

    def backups(self) -> list[Path]:
        """Every backup there is, oldest first."""
        return sorted(self.folder.glob("*.age"))

    def unplug(self) -> None:
        """Take the backup disk away."""
        self.folder.rename(self.root / "unplugged")

    def plug_in(self) -> None:
        """Put the backup disk back."""
        (self.root / "unplugged").rename(self.folder)


@pytest.fixture(name="bot")
def _bot(tmp_path: Path) -> Iterator[_Setup]:
    """A bot that has never been backed up."""
    setup = _Setup(tmp_path)
    yield setup
    setup.store.close()


def test_the_ledger_is_backed_up_once_a_day(bot: _Setup) -> None:
    """The first at once, each next one a day later, and nobody is bothered."""
    watch = bot.watch()

    counts = []
    for now in (0, _HOUR, _DAY - 1, _DAY, _DAY + 1, 2 * _DAY):
        assert not watch.is_overdue(_START + now)
        counts.append(len(bot.backups()))

    assert counts == [1, 1, 1, 2, 2, 3]
    assert bot.phone.received == []
    # The second backup holds the first one's own row.
    assert restore_backup(bot.backups()[1], bot.key_file, bot.root / "back.db") == 1


def test_a_restart_makes_no_extra_backup(bot: _Setup) -> None:
    """The ledger remembers when the last one was."""
    bot.watch().is_overdue(_START)

    bot.watch().is_overdue(_START + _HOUR)
    assert len(bot.backups()) == 1

    bot.watch().is_overdue(_START + _DAY)
    assert len(bot.backups()) == 2


def test_a_failed_backup_is_tried_again_each_hour_and_told_once(bot: _Setup) -> None:
    """A disk that was unplugged isn't replaced by a folder on this one."""
    watch = bot.watch()
    watch.is_overdue(_START)
    bot.unplug()

    for hour in range(5):
        assert not watch.is_overdue(_START + _DAY + hour * _HOUR)

    assert not bot.folder.exists()
    [(kind, words)] = bot.phone.received
    assert kind is AlertType.BACKUP_FAILURE
    assert "The daily backup failed: can't write to" in words
    assert "three days" in words

    bot.plug_in()
    watch.is_overdue(_START + _DAY + 5 * _HOUR - 1)
    assert len(bot.backups()) == 1
    watch.is_overdue(_START + _DAY + 5 * _HOUR)
    assert len(bot.backups()) == 2


def test_new_bets_stop_after_three_days_and_start_again_by_themselves(
    bot: _Setup,
) -> None:
    """The owner hears of the failure, then of the stop, and each only once."""
    watch = bot.watch()
    watch.is_overdue(_START)
    bot.unplug()

    assert not watch.is_overdue(_START + _DAY)
    assert not watch.is_overdue(_START + 3 * _DAY - 1)
    for hour in range(4):
        assert watch.is_overdue(_START + 3 * _DAY + hour * _HOUR)

    assert bot.phone.kinds == [AlertType.BACKUP_FAILURE, AlertType.BACKUP_HALT]
    assert "New bets are paused until a backup works" in bot.phone.received[1][1]

    bot.plug_in()
    assert not watch.is_overdue(_START + 4 * _DAY)

    bot.unplug()
    assert not watch.is_overdue(_START + 5 * _DAY)
    assert bot.phone.kinds[2:] == [AlertType.BACKUP_FAILURE]


def test_the_first_backup_has_to_work_before_the_first_bet(bot: _Setup) -> None:
    """A mistyped key or folder shows at once, not on the day it's needed."""
    bot.public_key = "age1mistyped"
    watch = bot.watch()

    assert watch.is_overdue(_START)
    assert watch.is_overdue(_START + _HOUR)

    [(kind, words)] = bot.phone.received
    assert kind is AlertType.BACKUP_HALT
    assert "isn't a public key" in words


def test_a_folder_that_can_t_be_made_is_a_failed_backup(bot: _Setup) -> None:
    """Not a crash."""
    bot.folder.parent.touch()

    assert bot.watch().is_overdue(_START)
    assert bot.phone.kinds == [AlertType.BACKUP_HALT]


def test_a_message_that_reached_nobody_is_sent_again(bot: _Setup) -> None:
    """The next failure an hour later tells the owner after all."""
    bot.public_key = "age1mistyped"
    bot.phone.works = False
    watch = bot.watch()
    watch.is_overdue(_START)

    bot.phone.works = True
    watch.is_overdue(_START + _HOUR)

    assert bot.phone.kinds == [AlertType.BACKUP_HALT]


def test_old_backups_that_can_t_be_deleted_alarm_nobody(
    bot: _Setup, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The new backup is there, which is what counts."""

    def _refuse(_folder: Path) -> None:
        """Fail as a read-only file does."""
        raise PermissionError("not yours")

    monkeypatch.setattr("windbreak.scheduler.backup_watch.drop_old_backups", _refuse)

    assert not bot.watch().is_overdue(_START)

    assert len(bot.backups()) == 1
    assert bot.phone.received == []
    assert "couldn't delete the oldest backups" in caplog.text


def test_only_thirty_backups_pile_up(bot: _Setup) -> None:
    """The oldest go as new ones come."""
    watch = bot.watch()

    for day in range(32):
        watch.is_overdue(_START + day * _DAY)

    names = [path.name for path in bot.backups()]
    assert len(names) == 30
    assert names[0].startswith("windbreak-20261226T")

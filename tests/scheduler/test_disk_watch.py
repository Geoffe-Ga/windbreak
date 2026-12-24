"""The owner hears that the disk is filling up before betting stops (issue #693)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from windbreak.alerts import AlertType, LoggingLedgerWriter, QuietDispatcher
from windbreak.scheduler.disk_watch import DiskWatch, free_mb

if TYPE_CHECKING:
    from pathlib import Path

    from windbreak.alerts import AlertSeverity


class _Phone:
    """A channel that keeps what it was sent."""

    name = "phone"

    def __init__(self) -> None:
        """Start with nothing received."""
        self.received: list[tuple[AlertType, str]] = []

    def send(
        self, alert_type: AlertType, severity: AlertSeverity, message: str
    ) -> None:
        """Keep one message."""
        del severity
        self.received.append((alert_type, message))


class _Disk:
    """A disk whose free room a test sets."""

    def __init__(self) -> None:
        """Start with plenty."""
        self.free = 50_000

    def __call__(self, path: Path) -> int:
        """Report the free room."""
        del path
        return self.free


@pytest.fixture(name="phone")
def _phone() -> _Phone:
    """The owner's phone."""
    return _Phone()


@pytest.fixture(name="disk")
def _disk() -> _Disk:
    """The disk the ledger is on."""
    return _Disk()


@pytest.fixture(name="watch")
def _watch(tmp_path: Path, phone: _Phone, disk: _Disk) -> DiskWatch:
    """A watch that stops betting under 1,000 MB."""
    alerts = QuietDispatcher([phone], ledger_writer=LoggingLedgerWriter())
    return DiskWatch(tmp_path, alerts, least_mb=1_000, free=disk)


def test_a_disk_with_room_says_nothing(watch: DiskWatch, phone: _Phone) -> None:
    """Twice the least is enough."""
    assert not watch.is_full()
    assert phone.received == []


def test_the_owner_hears_once_before_betting_stops(
    watch: DiskWatch, phone: _Phone, disk: _Disk
) -> None:
    """Under twice the least is a warning, and bets go on."""
    disk.free = 2_000
    assert not watch.is_full()
    assert phone.received == []

    for disk.free in (1_999, 1_500, 1_000):
        assert not watch.is_full()

    [(kind, words)] = phone.received
    assert kind is AlertType.DISK_LOW
    assert "1,999 MB free" in words
    assert "stops betting below 1,000 MB" in words
    assert "What to do: Make room on the disk" in words


def test_a_full_disk_stops_betting_until_there_is_room_again(
    watch: DiskWatch, phone: _Phone, disk: _Disk
) -> None:
    """Room comes back at the level the warning starts at, so it can't flicker."""
    disk.free = 999
    assert watch.is_full()
    assert watch.is_full()
    disk.free = 1_999
    assert watch.is_full()
    [(kind, words)] = phone.received
    assert kind is AlertType.DISK_HALT
    assert "999 MB free" in words
    assert "by itself once 2,000 MB is free" in words

    disk.free = 2_000
    assert not watch.is_full()


def test_each_time_the_disk_fills_is_said(
    watch: DiskWatch, phone: _Phone, disk: _Disk
) -> None:
    """A second time is news, once there has been room in between."""
    for disk.free in (1_500, 900, 5_000, 1_500):
        watch.is_full()

    assert [kind for kind, _ in phone.received] == [
        AlertType.DISK_LOW,
        AlertType.DISK_HALT,
        AlertType.DISK_LOW,
    ]


def test_free_room_is_read_from_the_real_disk(tmp_path: Path) -> None:
    """In whole megabytes."""
    assert free_mb(tmp_path) > 0

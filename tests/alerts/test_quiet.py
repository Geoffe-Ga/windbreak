"""The owner hears only what they can act on, and each stop once (issue #690)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest

from tests.alert_words import as_sent
from windbreak.alerts import (
    ALERT_REGISTRY,
    AlertType,
    QuietDispatcher,
    SinkSendError,
)
from windbreak.alerts.delivery import DeliveryOutcome

if TYPE_CHECKING:
    from windbreak.alerts import AlertEmitted, AlertSeverity


@dataclass
class _Phone:
    """A channel that keeps what it was sent, and can be out of reach."""

    name: str = "phone"
    out_of_reach: bool = False
    received: list[str] = field(default_factory=list)

    def send(
        self, alert_type: AlertType, severity: AlertSeverity, message: str
    ) -> None:
        """Keep one message, or refuse it."""
        del alert_type, severity
        if self.out_of_reach:
            raise SinkSendError(DeliveryOutcome.REFUSED, "no signal")
        self.received.append(message)


@dataclass
class _Records:
    """Keeps every alert, sent or not."""

    events: list[AlertEmitted] = field(default_factory=list)

    def record(self, event: AlertEmitted) -> None:
        """Keep one."""
        self.events.append(event)


@pytest.fixture(name="phone")
def _phone() -> _Phone:
    """The owner's phone."""
    return _Phone()


@pytest.fixture(name="records")
def _records() -> _Records:
    """The record of every alert."""
    return _Records()


@pytest.fixture(name="alerts")
def _alerts(phone: _Phone, records: _Records) -> QuietDispatcher:
    """The dispatcher under test, with a phone and a record."""
    return QuietDispatcher([phone], ledger_writer=records)


def test_nothing_to_do_means_nothing_sent(
    alerts: QuietDispatcher, phone: _Phone, records: _Records
) -> None:
    """It's still on record, and not as a failed delivery."""
    event = alerts.dispatch(AlertType.VETO, "one bet was refused")

    assert phone.received == []
    assert records.events == [event]
    assert [(o.sink, o.fallback) for o in event.outcomes] == [("log-only", False)]
    assert not event.was_dropped


def test_one_stop_is_one_message(
    alerts: QuietDispatcher, phone: _Phone, records: _Records
) -> None:
    """What follows from the first alert is recorded and not sent."""
    alerts.dispatch(AlertType.RECONCILIATION_MISMATCH, "$7.00 is missing")
    alerts.dispatch(AlertType.HALT_KILL, "kill switch engaged")
    alerts.dispatch(AlertType.RECONCILIATION_MISMATCH, "$7.01 is missing")

    assert phone.received == [
        as_sent(AlertType.RECONCILIATION_MISMATCH, "$7.00 is missing")
    ]
    assert len(records.events) == 3


def test_the_next_stop_is_news_once_the_bot_has_run_again(
    alerts: QuietDispatcher, phone: _Phone
) -> None:
    """Even when it is the same trouble in the same words."""
    for _ in range(2):
        alerts.dispatch(AlertType.HALT_KILL, "the disk is full")
        alerts.running_again()

    assert phone.received == [as_sent(AlertType.HALT_KILL, "the disk is full")] * 2


def test_a_stop_nobody_heard_about_is_tried_again(
    alerts: QuietDispatcher, phone: _Phone
) -> None:
    """The next alert from the same stop goes out instead."""
    phone.out_of_reach = True
    lost = alerts.dispatch(AlertType.RECONCILIATION_MISMATCH, "$7.00 is missing")
    phone.out_of_reach = False
    alerts.dispatch(AlertType.RECONCILIATION_MISMATCH, "$7.00 is missing")

    assert lost.was_dropped
    assert len(phone.received) == 1


def test_a_stop_doesn_t_hide_other_things_to_do(
    alerts: QuietDispatcher, phone: _Phone
) -> None:
    """A failing backup is a different job from a stopped bot."""
    alerts.dispatch(AlertType.HALT_KILL, "stopped")
    alerts.dispatch(AlertType.BACKUP_FAILURE, "no backup last night")

    assert len(phone.received) == 2


def test_the_same_words_are_sent_once(alerts: QuietDispatcher, phone: _Phone) -> None:
    """A check that runs every beat says it once for each market."""
    for ticker in ("A", "A", "B", "A"):
        alerts.dispatch(AlertType.JURISDICTION_UNKNOWN, f"may you trade {ticker}?")

    assert phone.received == [
        as_sent(AlertType.JURISDICTION_UNKNOWN, f"may you trade {ticker}?")
        for ticker in ("A", "B")
    ]


def test_every_stop_says_what_to_do() -> None:
    """The owner never has to work out the next step from an alert's name."""
    stops = {kind for kind, entry in ALERT_REGISTRY.items() if entry.stops_the_bot}

    assert stops == {
        AlertType.HALT_KILL,
        AlertType.RECONCILIATION_MISMATCH,
        AlertType.DRAWDOWN_DEMOTION,
        AlertType.DISK_HALT,
    }
    assert all(ALERT_REGISTRY[kind].what_to_do for kind in stops)

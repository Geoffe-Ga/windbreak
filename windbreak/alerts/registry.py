"""SPEC Section 14 alert catalog: types, severities, and CLI tokens.

Defines :class:`AlertType` (the 14 verbatim SPEC S14 alert strings, one internal
SPEC T12 crosscheck addition, ``GATE_COMPUTATION_MISMATCH``, the two messages an
ordinary month brings the owner, an outage, and what the bot watches for itself),
:class:`AlertSeverity`, the
:data:`ALERT_REGISTRY` mapping each type to a severity, a human-readable
description and what the owner should do, and :func:`cli_token`, which derives a
shell-safe identifier used by the hidden ``alert-test`` CLI subcommand.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping


class AlertSeverity(enum.Enum):
    """Operator-facing urgency of an alert."""

    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"

    def to_log_level(self) -> int:
        """Map this severity to its stdlib :mod:`logging` level.

        Returns:
            ``logging.INFO``, ``logging.WARNING``, or ``logging.CRITICAL``.
        """
        return _SEVERITY_LOG_LEVELS[self]


#: Maps each severity to the stdlib logging level a sink should emit it at.
_SEVERITY_LOG_LEVELS: Final[Mapping[AlertSeverity, int]] = MappingProxyType(
    {
        AlertSeverity.INFO: logging.INFO,
        AlertSeverity.WARNING: logging.WARNING,
        AlertSeverity.CRITICAL: logging.CRITICAL,
    }
)


class AlertType(enum.Enum):
    """Operator alert types: the 14 verbatim SPEC S14 members plus ten more.

    The first 14 members are the alert strings defined verbatim in SPEC
    Section 14. ``GATE_COMPUTATION_MISMATCH`` is an internal SPEC T12 crosscheck
    addition (issue #186), not part of the closed S14 set. ``PAYDAY_REMINDER``
    and ``MONTHLY_STATEMENT`` aren't about anything wrong (issue #690).
    ``OUTAGE`` is something wrong that clears by itself (issue #673), and
    ``DISK_LOW``, ``KEY_ENDING`` and ``AI_MODEL_ENDING`` something that is about to
    be (issue #693). ``KEY_REFUSED`` and ``AI_MODEL_RETIRED`` pause the forecasts,
    and so does ``BACKUP_HALT`` (issue #201).
    """

    MODE_CHANGE = "mode change"
    HALT_KILL = "halt/kill"
    VETO = "veto"
    RECONCILIATION_MISMATCH = "reconciliation mismatch"
    SCHEMA_ANOMALY = "schema anomaly"
    FLOOR_CHANGE_REQUEST = "floor-change request"
    DAILY_LOSS_PAUSE = "daily-loss pause"
    DRAWDOWN_DEMOTION = "drawdown demotion"
    FEE_MODEL_UNAVAILABLE = "fee model unavailable"
    JURISDICTION_UNKNOWN = "jurisdiction unknown"
    CANARY_DRIFT = "canary drift"
    PROFIT_SWEEP_ADVISORY = "profit-sweep advisory"
    BACKUP_FAILURE = "backup failure"
    DISK_HALT = "disk halt"
    # Internal SPEC T12 crosscheck addition (issue #186), NOT one of the 14
    # verbatim SPEC S14 members.
    GATE_COMPUTATION_MISMATCH = "gate computation mismatch"
    DISK_LOW = "disk nearly full"
    KEY_ENDING = "key about to stop working"
    KEY_REFUSED = "key refused"
    AI_MODEL_ENDING = "ai model being retired"
    AI_MODEL_RETIRED = "ai model retired"
    PAYDAY_REMINDER = "payday reminder"
    MONTHLY_STATEMENT = "monthly statement"
    OUTAGE = "outage"
    BACKUP_HALT = "backup halt"


@dataclass(frozen=True)
class AlertRegistration:
    """A registered alert's severity and human-readable description.

    Attributes:
        severity: How urgently an operator should respond.
        description: One-line prose describing when this alert fires.
        what_to_do: What the owner should do about it, in plain words. Empty when
            the message says so itself, and ``None`` when there is nothing to do,
            which keeps it off the owner's phone (issue #690).
        stops_the_bot: Whether the bot places no more bets until the owner acts.
            Only the first such alert of one stop is sent.
    """

    severity: AlertSeverity
    description: str
    what_to_do: str | None = None
    stops_the_bot: bool = False


#: How the owner gets a stopped bot going again.
_START_AGAIN: Final = (
    "If the kill switch is on, lift it with `windbreak rearm`. Then start the bot again"
)

#: How the owner moves the bot to another AI model. It never does so by itself.
_CHANGE_MODEL: Final = (
    "Pick another model, write its name and prices in the settings and start the bot "
    "again. The runbook's section on changing an AI model says where."
)

#: What to do about a backup that failed. The bot tries again by itself.
_CHECK_BACKUP_DISK: Final = (
    "Check that the backup disk is there and has room. The bot tries again every hour."
)

#: The catalog of every alert type, how urgent it is and what to do about it.
ALERT_REGISTRY: Final[Mapping[AlertType, AlertRegistration]] = MappingProxyType(
    {
        AlertType.MODE_CHANGE: AlertRegistration(
            AlertSeverity.WARNING,
            "The operating mode transitioned between RESEARCH, PAPER, or LIVE.",
        ),
        AlertType.HALT_KILL: AlertRegistration(
            AlertSeverity.CRITICAL,
            "Trading was halted or the kill switch was engaged.",
            f"Look in the log for the reason and fix it. {_START_AGAIN}.",
            stops_the_bot=True,
        ),
        AlertType.VETO: AlertRegistration(
            AlertSeverity.WARNING,
            "A proposed order was vetoed by the risk kernel.",
        ),
        AlertType.RECONCILIATION_MISMATCH: AlertRegistration(
            AlertSeverity.CRITICAL,
            "Ledger and venue positions disagreed during reconciliation.",
            "Compare `windbreak statement` with the account and find the difference. "
            f"{_START_AGAIN}.",
            stops_the_bot=True,
        ),
        AlertType.SCHEMA_ANOMALY: AlertRegistration(
            AlertSeverity.WARNING,
            "An incoming payload failed schema validation.",
            "The exchange has changed how it answers. Look for a newer version of "
            "this program.",
        ),
        AlertType.FLOOR_CHANGE_REQUEST: AlertRegistration(
            AlertSeverity.INFO,
            "An operator requested a change to a configured risk floor.",
            "If you didn't ask for this, stop the bot with `windbreak kill`.",
        ),
        AlertType.DAILY_LOSS_PAUSE: AlertRegistration(
            AlertSeverity.CRITICAL,
            "The daily loss limit was reached and trading paused for the day.",
        ),
        AlertType.DRAWDOWN_DEMOTION: AlertRegistration(
            AlertSeverity.CRITICAL,
            "Sustained drawdown demoted the strategy to a lower risk tier.",
            f"Decide whether to go on. {_START_AGAIN}.",
            stops_the_bot=True,
        ),
        AlertType.FEE_MODEL_UNAVAILABLE: AlertRegistration(
            AlertSeverity.WARNING,
            "The fee model could not be loaded, blocking fee-aware sizing.",
            "Look for a newer version of this program: no bet can be sized without "
            "the exchange's fees.",
        ),
        AlertType.JURISDICTION_UNKNOWN: AlertRegistration(
            AlertSeverity.WARNING,
            "A market's jurisdiction could not be determined.",
            "Say in the setting exchange.trading_permission whether you may trade it.",
        ),
        AlertType.CANARY_DRIFT: AlertRegistration(
            AlertSeverity.WARNING,
            "A canary check drifted beyond its configured tolerance.",
            "The AI model behaves differently from before. The runbook's section on "
            "canary drift says how to check it.",
        ),
        AlertType.PROFIT_SWEEP_ADVISORY: AlertRegistration(
            AlertSeverity.INFO,
            "Accumulated profit is eligible for an advisory sweep.",
        ),
        AlertType.BACKUP_FAILURE: AlertRegistration(
            AlertSeverity.WARNING,
            "A scheduled state backup failed to complete.",
            _CHECK_BACKUP_DISK,
        ),
        AlertType.BACKUP_HALT: AlertRegistration(
            AlertSeverity.CRITICAL,
            "There is no recent backup, and new bets are paused.",
            _CHECK_BACKUP_DISK,
        ),
        AlertType.DISK_HALT: AlertRegistration(
            AlertSeverity.CRITICAL,
            "Free disk space fell below the safe threshold; trading halted.",
            "Make room on the disk.",
            stops_the_bot=True,
        ),
        AlertType.DISK_LOW: AlertRegistration(
            AlertSeverity.WARNING,
            "Free disk space is close to the level where trading halts.",
            "Make room on the disk.",
        ),
        AlertType.KEY_ENDING: AlertRegistration(
            AlertSeverity.WARNING,
            "A key the bot uses is about to stop working.",
            "Make a new key on that company's site and put it where the old one was. "
            "Then write its last day in the setting ops.key_last_days.",
        ),
        AlertType.GATE_COMPUTATION_MISMATCH: AlertRegistration(
            AlertSeverity.CRITICAL,
            "The SQL and Python dual-path gate computations disagreed on at "
            "least one metric (SPEC T12).",
            "Report this as a bug, and don't raise any limit until it's fixed.",
        ),
        AlertType.KEY_REFUSED: AlertRegistration(
            AlertSeverity.CRITICAL,
            "An AI company refused the bot's key, and forecasts are paused.",
            "Make a new key on that company's site, put it where the old one was and "
            "start the bot again.",
        ),
        AlertType.AI_MODEL_ENDING: AlertRegistration(
            AlertSeverity.WARNING,
            "An AI model the forecasts use has a retirement date.",
            _CHANGE_MODEL,
        ),
        AlertType.AI_MODEL_RETIRED: AlertRegistration(
            AlertSeverity.CRITICAL,
            "An AI model the forecasts use is gone, and forecasts are paused.",
            _CHANGE_MODEL,
        ),
        AlertType.PAYDAY_REMINDER: AlertRegistration(
            AlertSeverity.INFO, "A payday has come.", ""
        ),
        AlertType.MONTHLY_STATEMENT: AlertRegistration(
            AlertSeverity.INFO, "A month has ended, and this is its statement.", ""
        ),
        AlertType.OUTAGE: AlertRegistration(
            AlertSeverity.WARNING,
            "The exchange or the account couldn't be reached for an hour.",
            "Check your internet connection and the exchange's status page. The bot "
            "carries on by itself when it's over.",
        ),
    }
)


def get_registration(alert_type: AlertType) -> AlertRegistration:
    """Return the registration for an alert type.

    Args:
        alert_type: The alert type to look up.

    Returns:
        The :class:`AlertRegistration` stored in :data:`ALERT_REGISTRY`.
    """
    return ALERT_REGISTRY[alert_type]


def cli_token(alert_type: AlertType) -> str:
    """Derive a shell-safe CLI token from an alert type's member name.

    Args:
        alert_type: The alert type to tokenize.

    Returns:
        The member name lowercased with underscores replaced by hyphens (for
        example ``HALT_KILL`` becomes ``halt-kill``).
    """
    return alert_type.name.lower().replace("_", "-")

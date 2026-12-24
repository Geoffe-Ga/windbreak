"""What the owner reads when an alert is sent (issue #690)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from windbreak.alerts import get_registration

if TYPE_CHECKING:
    from windbreak.alerts import AlertType


def as_sent(alert_type: AlertType, message: str) -> str:
    """Return an alert as it's sent: what happened, then what to do about it.

    Args:
        alert_type: The kind of alert.
        message: What happened, as the ledger records it.

    Returns:
        The words that are sent.
    """
    return f"{message}\n\nWhat to do: {get_registration(alert_type).what_to_do}"

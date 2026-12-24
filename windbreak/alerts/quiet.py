"""Send the owner only what they need, and each stop once (issue #690).

Every alert is still logged and recorded. What this decides is which ones reach the
owner's phone:

* one with nothing for the owner to do is only logged;
* once the bot has stopped and the owner has been told, the alerts that follow from
  the same stop are only logged, until the bot is running again;
* the same words aren't sent again within a week, unless what they were about was put
  right in between.

A message that says something is wrong always ends with what to do about it.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Final

from windbreak.alerts.dispatch import AlertDispatcher
from windbreak.alerts.registry import get_registration

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from windbreak.alerts.dispatch import AlertEmitted, LedgerWriter
    from windbreak.alerts.registry import AlertRegistration, AlertType
    from windbreak.alerts.sinks import AlertSink


#: How long the same words stay old news. Trouble that lasts is worth a reminder.
_SAY_AGAIN_AFTER_S: Final = 7 * 86_400


def _now() -> int:
    """Return the current time, in whole epoch seconds."""
    return int(time.time())


class QuietDispatcher(AlertDispatcher):
    """An alert dispatcher that speaks up only when the owner has something to do."""

    def __init__(
        self,
        sinks: Sequence[AlertSink],
        *,
        ledger_writer: LedgerWriter,
        fallback: AlertSink | None = None,
        clock: Callable[[], int] = _now,
    ) -> None:
        """Start with nothing said.

        Args:
            sinks: Where a message for the owner is sent, in order.
            ledger_writer: Where every alert is recorded, sent or not.
            fallback: Where an alert goes when it isn't sent, or can't be. The log
                by default.
            clock: Tells the time, in whole epoch seconds.
        """
        super().__init__(sinks, ledger_writer=ledger_writer, fallback=fallback)
        self._told_of_stop = False
        self._clock = clock
        self._said: dict[tuple[AlertType, str], int] = {}

    def dispatch(self, alert_type: AlertType, message: str) -> AlertEmitted:
        """Send an alert to the owner if it's news they can act on, else log it.

        Args:
            alert_type: The kind of alert.
            message: What happened.

        Returns:
            The recorded event. One that nobody received isn't counted as said, so
            the next one like it is sent.
        """
        registration = get_registration(alert_type)
        if not self._is_news(registration, alert_type, message):
            return self.log_only(alert_type, message)
        advice = registration.what_to_do
        event = self._deliver(
            alert_type,
            message,
            self._sinks,
            advice=f"\n\nWhat to do: {advice}" if advice else "",
        )
        if not event.was_dropped:
            self._said[alert_type, message] = self._clock()
            self._told_of_stop = self._told_of_stop or registration.stops_the_bot
        return event

    def running_again(self) -> None:
        """Note that the bot is running, so the next stop is news."""
        if self._told_of_stop:
            self._told_of_stop = False
            self._said.clear()

    def put_right(self, alert_type: AlertType) -> None:
        """Note that what a kind of alert was about is over, so the next is news.

        Args:
            alert_type: The kind of alert.
        """
        self._said = {
            said: at for said, at in self._said.items() if said[0] != alert_type
        }

    def _is_news(
        self, registration: AlertRegistration, alert_type: AlertType, message: str
    ) -> bool:
        """Say whether the owner should be told."""
        old = self._clock() - _SAY_AGAIN_AFTER_S
        self._said = {said: at for said, at in self._said.items() if at > old}
        if registration.what_to_do is None or (alert_type, message) in self._said:
            return False
        return not (registration.stops_the_bot and self._told_of_stop)

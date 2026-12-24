"""Send the owner only what they need, and each stop once (issue #690).

Every alert is still logged and recorded. What this decides is which ones reach the
owner's phone:

* one with nothing for the owner to do is only logged;
* once the bot has stopped and the owner has been told, the alerts that follow from
  the same stop are only logged, until the bot is running again;
* the same words aren't sent again within a week, unless what they were about was put
  right in between;
* an outage is only logged until it has lasted an hour, because most end by
  themselves (issue #734).

A message that says something is wrong always ends with what to do about it.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Protocol

from windbreak.alerts.dispatch import AlertDispatcher
from windbreak.alerts.registry import AlertType, get_registration

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from windbreak.alerts.dispatch import AlertEmitted, LedgerWriter
    from windbreak.alerts.registry import AlertRegistration
    from windbreak.alerts.sinks import AlertSink


#: How long the same words stay old news. Trouble that lasts is worth a reminder.
_SAY_AGAIN_AFTER_S: Final = 7 * 86_400

#: How long an outage lasts before the owner hears of it, and how long after a
#: message that nobody received before it's tried again.
_OUTAGE_IS_NEWS_AFTER_S: Final = 3_600


class OutageBook(Protocol):
    """Where outages are written down, so a restart knows of them."""

    def read(self) -> Mapping[str, tuple[int, bool]]:
        """Return when each open outage began, and whether the owner was told."""

    def note(self, source: str, stage: str, since: int) -> None:
        """Write down that an outage ``started``, was ``told``, or is ``over``.

        Args:
            source: What couldn't be reached.
            stage: Which of the three.
            since: When it began, in whole epoch seconds.
        """


@dataclass(slots=True)
class _Outage:
    """One thing that can't be reached.

    Attributes:
        since: When that began, in whole epoch seconds.
        told: Whether the owner knows.
        next_try: When to tell them.
    """

    since: int
    told: bool
    next_try: int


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
        outages: OutageBook | None = None,
    ) -> None:
        """Start with nothing said.

        Args:
            sinks: Where a message for the owner is sent, in order.
            ledger_writer: Where every alert is recorded, sent or not.
            fallback: Where an alert goes when it isn't sent, or can't be. The log
                by default.
            clock: Tells the time, in whole epoch seconds.
            outages: Where outages are written down, or ``None`` to forget them
                when the program ends.
        """
        super().__init__(sinks, ledger_writer=ledger_writer, fallback=fallback)
        self._told_of_stop = False
        self._clock = clock
        self._said: dict[tuple[AlertType, str], int] = {}
        self._book = outages
        self._outages = {
            source: _Outage(since, told, since + _OUTAGE_IS_NEWS_AFTER_S)
            for source, (since, told) in (outages.read() if outages else {}).items()
        }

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

    def trouble(self, source: str, message: str) -> None:
        """Take word that something can't be reached, and tell the owner if it lasts.

        Args:
            source: What can't be reached.
            message: What went wrong.
        """
        now = self._clock()
        outage = self._outages.get(source)
        if outage is None:
            outage = _Outage(now, told=False, next_try=now + _OUTAGE_IS_NEWS_AFTER_S)
            self._outages[source] = outage
            self._note(source, "started", now)
            self.log_only(AlertType.OUTAGE, message)
        elif not outage.told and now >= outage.next_try:
            event = self.dispatch(AlertType.OUTAGE, f"For over an hour: {message}")
            outage.next_try = now + _OUTAGE_IS_NEWS_AFTER_S
            if not event.was_dropped:
                outage.told = True
                self._note(source, "told", outage.since)

    def over(self, source: str) -> None:
        """Take word that something can be reached, so its next outage is a new one.

        Args:
            source: What can be reached.
        """
        outage = self._outages.pop(source, None)
        if outage is not None:
            self._note(source, "over", outage.since)
            self.put_right(AlertType.OUTAGE)

    def _note(self, source: str, stage: str, since: int) -> None:
        """Write one step of an outage down, if there is anywhere to."""
        if self._book is not None:
            self._book.note(source, stage, since)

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

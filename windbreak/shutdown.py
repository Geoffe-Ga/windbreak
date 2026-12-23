"""A stop event that a signal handler can set without hanging the process.

Python runs a signal handler on the main thread, between two bytecodes of
whatever the main thread was doing. That gives a main thread parked in
``threading.Event().wait()`` two ways to ignore the signal for good:

1. ``wait()`` holds the event's non-reentrant lock for a moment before it
   blocks. A handler that calls ``set()`` in that moment waits for a lock its
   own thread holds.
2. A signal that lands after the last bytecode but before the blocking system
   call is only marked as pending. The call then blocks without a limit, so the
   handler never runs.

A process signalled just as it starts to wait can hit either one, as the
dashboard's SIGTERM test does. :class:`StopEvent` closes both. It shares no lock
between ``set()`` and ``wait()``: the wakeup goes through a
:class:`queue.SimpleQueue`, whose ``put`` is documented as reentrant. And it
never blocks for longer than :data:`_POLL_SECONDS` at a time, so a pending
handler always gets to run.

This module deliberately imports nothing from ``windbreak``: the CLI, the Risk
Kernel, and the Order Gateway each install their own signal handlers and all
depend on it, so it must stay a leaf.
"""

from __future__ import annotations

import queue
import threading
import time

__all__ = ["StopEvent"]

#: The longest single block inside :meth:`StopEvent.wait`, and so the longest a
#: signal that lands in window 2 above can be delayed.
_POLL_SECONDS = 0.5


class StopEvent(threading.Event):
    """A :class:`threading.Event` whose :meth:`set` is safe in a signal handler."""

    def __init__(self) -> None:
        """Create the event unset."""
        super().__init__()
        self._stopped = False
        self._wakeups: queue.SimpleQueue[None] = queue.SimpleQueue()

    def is_set(self) -> bool:
        """Return whether a stop has been requested."""
        return self._stopped

    def set(self) -> None:
        """Request a stop and wake a waiter, without taking a shared lock.

        The flag is written before the wakeup is queued, so a waiter that
        receives the wakeup always sees the flag. Any further waiter sees it
        within :data:`_POLL_SECONDS`.
        """
        self._stopped = True
        self._wakeups.put(None)

    def clear(self) -> None:
        """Withdraw the stop request and discard its queued wakeups."""
        self._stopped = False
        while not self._wakeups.empty():
            self._wakeups.get_nowait()

    def wait(self, timeout: float | None = None) -> bool:
        """Block until a stop is requested or ``timeout`` elapses.

        Args:
            timeout: Seconds to wait, or ``None`` to wait without a limit. Zero
                or less returns at once.

        Returns:
            Whether a stop has been requested.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self._stopped:
            block_for = _POLL_SECONDS
            if deadline is not None:
                block_for = min(block_for, deadline - time.monotonic())
                if block_for <= 0:
                    break
            try:
                self._wakeups.get(timeout=block_for)
            except queue.Empty:
                continue
        return self._stopped

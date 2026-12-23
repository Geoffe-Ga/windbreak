"""Tests for the signal-safe stop event (`windbreak.shutdown.StopEvent`).

A main thread parked in `threading.Event().wait()` can ignore a signal for good
in two ways, both described in `windbreak/shutdown.py`: the handler's `set()`
deadlocks on the lock `wait()` holds, or the signal lands just before an
unlimited block and its handler never runs. The installed dashboard ignored a
SIGTERM like that in CI. The first two tests below hit each window on purpose
rather than by luck.
"""

from __future__ import annotations

import os
import queue
import signal
import sys
import threading
from typing import TYPE_CHECKING

import pytest

from windbreak.main import ShutdownState, _install_signal_handlers
from windbreak.order_gateway import gateway
from windbreak.riskkernel import process
from windbreak.shutdown import _POLL_SECONDS, StopEvent

if TYPE_CHECKING:
    from types import FrameType, ModuleType
    from typing import Any

#: Bounds a wait that nothing should ever let run out: a wait that returns
#: False after this long lost its wakeup.
_WAIT_SECONDS = 5.0


def _wait_interrupted_before_line(event: StopEvent, index: int) -> tuple[bool, bool]:
    """Run `event.wait()` and call `event.set()` just before its nth line.

    The trace function runs on the waiting thread between two lines, which is
    where Python would run a signal handler.

    Args:
        event: The event to wait on.
        index: The zero-based line of `wait()` to interrupt.

    Returns:
        Whether that line was reached, and what `wait()` returned.
    """
    lines_seen = 0
    interrupted = False

    def _trace(frame: FrameType, kind: str, _arg: object) -> Any:
        """Set the event once, before the chosen line of `StopEvent.wait`."""
        nonlocal lines_seen, interrupted
        if frame.f_code is not StopEvent.wait.__code__:
            return None
        if kind == "line":
            if lines_seen == index:
                interrupted = True
                event.set()
            lines_seen += 1
        return _trace

    previous = sys.gettrace()
    sys.settrace(_trace)
    try:
        result = event.wait(0.2)
    finally:
        sys.settrace(previous)
    return interrupted, result


@pytest.mark.timeout(30)
def test_a_set_before_any_line_of_wait_ends_the_wait() -> None:
    """No point inside `wait()` deadlocks on `set()` or loses its wakeup."""
    index = 0
    while True:
        interrupted, result = _wait_interrupted_before_line(StopEvent(), index)
        if not interrupted:
            break
        # The lines after a timed-out block read the flag too, so every
        # interruption, early or late, must be seen by this same wait.
        assert result is True, f"wait() missed a set() before its line {index}"
        index += 1

    assert index >= 3, "the trace never reached the blocking line of wait()"


def test_an_unlimited_wait_only_ever_blocks_for_a_bounded_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`wait()` returns to Python often enough for a pending handler to run.

    The fake queue never delivers a wakeup. It sets the flag alone on the third
    block, as a handler that had been pending until then would, so only a wait
    that keeps re-checking the flag can end.
    """
    event = StopEvent()
    blocks: list[float | None] = []

    class _SilentQueue:
        """A queue whose `get` always times out."""

        def get(self, timeout: float | None = None) -> None:
            """Record the block, then report that nothing arrived."""
            blocks.append(timeout)
            if len(blocks) == 3:
                monkeypatch.setattr(event, "_stopped", True)
            raise queue.Empty

    monkeypatch.setattr(event, "_wakeups", _SilentQueue())

    assert event.wait() is True
    assert blocks == [_POLL_SECONDS] * 3


@pytest.mark.timeout(30)
def test_a_real_signal_wakes_a_blocked_wait() -> None:
    """A SIGTERM delivered while the main thread blocks ends the wait."""
    state = ShutdownState()
    _install_signal_handlers(state)
    timer = threading.Timer(0.2, os.kill, args=(os.getpid(), signal.SIGTERM))
    timer.daemon = True
    timer.start()
    try:
        assert state.stop_event.wait(_WAIT_SECONDS) is True
    finally:
        timer.cancel()

    assert state.reason == "SIGTERM"


def test_wait_returns_false_when_nothing_sets_the_event() -> None:
    """An expired timeout reports no stop, for zero and negative values too."""
    event = StopEvent()

    assert event.wait(0.01) is False
    assert event.wait(0) is False
    assert event.wait(-1) is False
    assert event.is_set() is False


def test_wait_returns_at_once_when_already_set() -> None:
    """Every wait after a `set()` returns True, however often it is called."""
    event = StopEvent()
    event.set()

    assert event.is_set() is True
    assert event.wait() is True
    assert event.wait() is True


@pytest.mark.timeout(30)
def test_one_set_wakes_every_waiter() -> None:
    """Two threads blocked on the same event both return."""
    event = StopEvent()
    results: list[bool] = []
    waiters = [
        threading.Thread(
            target=lambda: results.append(event.wait(_WAIT_SECONDS)), daemon=True
        )
        for _ in range(2)
    ]
    for waiter in waiters:
        waiter.start()

    event.set()
    for waiter in waiters:
        waiter.join(timeout=_WAIT_SECONDS)

    assert results == [True, True]


def test_clear_withdraws_the_stop_and_its_wakeups() -> None:
    """After `clear()` a wait blocks again instead of reading a stale wakeup."""
    event = StopEvent()
    event.set()
    event.set()

    event.clear()

    assert event.is_set() is False
    assert event.wait(0.01) is False


def test_shutdown_state_defaults_to_a_stop_event() -> None:
    """The CLI's shared shutdown state carries the signal-safe event."""
    assert isinstance(ShutdownState().stop_event, StopEvent)


@pytest.mark.parametrize("module", [gateway, process], ids=["gateway", "riskkernel"])
def test_process_entry_points_install_a_stop_event(
    module: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Order Gateway and Risk Kernel give their handlers the safe event."""
    installed: list[threading.Event] = []
    monkeypatch.setattr(module, "_install_signal_handlers", installed.append)
    monkeypatch.setenv(gateway._KEY_ENV_VAR, "00" * 32)

    assert module.main(["--max-beats", "0"]) == 0

    assert [type(event) for event in installed] == [StopEvent]

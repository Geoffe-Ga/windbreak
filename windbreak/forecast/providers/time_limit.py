"""How long the paid call being made may still take (issue #700).

The retry schedule sets the limit and the live transport reads it, several layers
below. Between them sit adapters that have no use for it, so it travels in a context
variable instead of through each of their signatures. Each thread has its own.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_time_left: ContextVar[Callable[[], int] | None] = ContextVar(
    "windbreak_time_left", default=None
)


@contextmanager
def finish_by(deadline_ms: int, monotonic_ms: Callable[[], int]) -> Iterator[None]:
    """Hold every request made inside to one deadline.

    Args:
        deadline_ms: The deadline, on ``monotonic_ms``'s clock.
        monotonic_ms: The clock.

    Yields:
        Nothing.
    """
    token = _time_left.set(lambda: deadline_ms - monotonic_ms())
    try:
        yield
    finally:
        _time_left.reset(token)


def time_left_ms() -> int | None:
    """Return the milliseconds left, or ``None`` when nothing set a deadline."""
    left = _time_left.get()
    return None if left is None else left()

"""Checks shared by everything in this package that reads an HTTP response.

It imports nothing from ``windbreak``, so any module here can use it.
"""

from __future__ import annotations

from typing import Final, NoReturn

#: The first successful HTTP status, and the first one past them. A redirect
#: (300 and up) counts as a failure, because no transport follows one.
_HTTP_SUCCESS_MIN: Final = 200
_HTTP_SUCCESS_MAX_EXCLUSIVE: Final = 300


def is_http_success(status_code: int) -> bool:
    """Return whether a response status is 2xx.

    Args:
        status_code: The response's HTTP status.

    Returns:
        ``True`` from 200 up to, but not including, 300.
    """
    return _HTTP_SUCCESS_MIN <= status_code < _HTTP_SUCCESS_MAX_EXCLUSIVE


def reject_constant(token: str) -> NoReturn:
    """Reject ``Infinity``, ``-Infinity`` or ``NaN`` in a JSON document.

    Passed to ``json.loads`` as ``parse_constant``, which would otherwise turn
    each into a Python ``float``.

    Args:
        token: The constant the parser found.

    Raises:
        ValueError: Always.
    """
    raise ValueError(f"non-finite JSON constant is banned, got {token!r}")

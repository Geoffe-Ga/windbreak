"""An amount of money reads the way a person would write it (issue #663)."""

from __future__ import annotations

import pytest

from windbreak.numeric import format_cents, format_micros


@pytest.mark.parametrize(
    ("cents", "words"),
    [(0, "$0.00"), (5, "$0.05"), (123_456, "$1,234.56"), (-250, "-$2.50")],
)
def test_cents_read_as_dollars(cents: int, words: str) -> None:
    """Two decimals, thousands separators, and the sign in front."""
    assert format_cents(cents) == words


@pytest.mark.parametrize(
    ("micros", "words"),
    [
        (0, "$0.00"),
        (1, "less than a cent"),
        (9_999, "less than a cent"),
        (10_000, "$0.01"),
        (10_001, "$0.02"),
        (100_000_000, "$100.00"),
    ],
)
def test_a_real_amount_is_never_shown_as_nothing(micros: int, words: str) -> None:
    """Fractions of a cent round up, and the smallest ones are said in words."""
    assert format_micros(micros) == words

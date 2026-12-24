"""Wording an amount of money for a person to read."""

from __future__ import annotations

from typing import Final

from windbreak.numeric.rounding import RoundingDirection, divide

#: Micros in one cent.
MICROS_PER_CENT: Final = 10_000

#: How many pips make a dollar, which is what a winning contract pays.
PIPS_PER_DOLLAR: Final = 10_000


def format_cents(cents: int) -> str:
    """Word whole cents as dollars.

    Args:
        cents: The amount, in cents.

    Returns:
        The amount with a dollar sign, thousands separators and two decimals.
    """
    whole, part = divmod(abs(cents), 100)
    sign = "-" if cents < 0 else ""
    return f"{sign}${whole:,}.{part:02d}"


def format_micros(micros: int) -> str:
    """Word an amount of micros as dollars, never rounding it to nothing.

    Args:
        micros: The amount, in micros; not negative.

    Returns:
        The amount rounded up to the cent, or "less than a cent".
    """
    if 0 < micros < MICROS_PER_CENT:
        return "less than a cent"
    return format_cents(
        divide(micros, MICROS_PER_CENT, rounding=RoundingDirection.OVERSTATE_COST)
    )

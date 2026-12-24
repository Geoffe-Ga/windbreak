"""Shared component: numeric primitives for probabilities and prices.

Houses the deterministic fixed-point numeric helpers shared across the pipeline
and risk components: the four scaled-integer unit value types (:class:`PricePips`,
:class:`ContractCentis`, :class:`MoneyMicros`, :class:`ProbabilityPpm`), the
canonical :func:`money_from_price_and_count` conversion, the sanctioned
:func:`divide` integer division with its :class:`RoundingDirection`, and the
wording of an amount for a person (:func:`format_micros`). No float is
ever used on these money/price/probability paths (enforced by
``scripts/lint_no_floats.py``).
"""

from __future__ import annotations

from windbreak.numeric.dollars import (
    MICROS_PER_CENT,
    PIPS_PER_DOLLAR,
    exact_text,
    format_cents,
    format_micros,
)
from windbreak.numeric.rounding import RoundingDirection, divide
from windbreak.numeric.types import (
    ContractCentis,
    MoneyMicros,
    PricePips,
    ProbabilityPpm,
    money_from_price_and_count,
)

__all__ = [
    "MICROS_PER_CENT",
    "PIPS_PER_DOLLAR",
    "ContractCentis",
    "MoneyMicros",
    "PricePips",
    "ProbabilityPpm",
    "RoundingDirection",
    "divide",
    "exact_text",
    "format_cents",
    "format_micros",
    "money_from_price_and_count",
]

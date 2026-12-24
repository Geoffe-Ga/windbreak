"""Asking the opposite question about a market (issue #668).

The rest of the selector is written for one side: what does it cost to buy, how
likely is it to pay, is that worth it? Betting NO asks the same of the opposite
question. "Will it rain?" at 30 cents is "will it stay dry?" at 70, and whoever
would buy one at a price is offering the other at what's left of the dollar.

So nothing downstream has a NO case to get wrong. The fee in particular is
charged on the price actually paid.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Literal, TypeAlias

from windbreak.connector.models import OrderBookLevel
from windbreak.numeric import PIPS_PER_DOLLAR, PricePips

if TYPE_CHECKING:
    from windbreak.selector.types import SelectorInputs

#: The side of a market a bet is on.
Side: TypeAlias = Literal["yes", "no"]

#: Certainty, in ppm.
_CERTAIN_PPM = 1_000_000

#: Ppm of a dollar in one pip.
_PPM_PER_PIP = 100


def is_overpriced(inputs: SelectorInputs) -> bool:
    """Return whether YES is worth less than the best buyer is offering for it.

    Args:
        inputs: The inputs, written for YES.

    Returns:
        ``True`` when NO is the side to look at. A book with no buyers has
        nobody to sell to, so it's ``False``.
    """
    bids = inputs.order_book.yes_bids
    return bool(bids) and (
        inputs.forecast.probability_ppm < bids[0].price.value * _PPM_PER_PIP
    )


def as_no(inputs: SelectorInputs) -> SelectorInputs:
    """Rewrite inputs about YES as inputs about NO.

    Args:
        inputs: The inputs, written for YES.

    Returns:
        The same market seen from the other side: every price is what's left of
        the dollar, every chance is the chance it doesn't happen, and the bids
        and asks change places.
    """
    forecast, book = inputs.forecast, inputs.order_book
    return dataclasses.replace(
        inputs,
        forecast=dataclasses.replace(
            forecast,
            probability_ppm=_CERTAIN_PPM - forecast.probability_ppm,
            ci_low_ppm=_CERTAIN_PPM - forecast.ci_high_ppm,
            ci_high_ppm=_CERTAIN_PPM - forecast.ci_low_ppm,
        ),
        order_book=dataclasses.replace(
            book,
            yes_bids=_opposite(book.yes_asks),
            yes_asks=_opposite(book.yes_bids),
        ),
    )


def _opposite(levels: tuple[OrderBookLevel, ...]) -> tuple[OrderBookLevel, ...]:
    """Return the other side's levels, still best price first."""
    return tuple(
        OrderBookLevel(PricePips(PIPS_PER_DOLLAR - level.price.value), level.quantity)
        for level in levels
    )

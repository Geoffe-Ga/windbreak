"""What research costs in a run that reads recorded or handed-in evidence.

Such a run makes three searches, one per fixed subquestion, each booked at the
default price. A live run asks an AI model instead and books what that cost, so
nothing here describes one.
"""

from __future__ import annotations

from typing import Final

from windbreak.forecast.budget import DEFAULT_SEARCH_PRICE_MICROS

#: Three searches at the default price, in micros.
RECORDED_RESEARCH_COST_MICROS: Final = 3 * DEFAULT_SEARCH_PRICE_MICROS

"""Adding up the forecasts for outcomes of which only one can happen (issue #654)."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from tests.forecast.test_records import _record
from windbreak.forecast.coherence import (
    SET_TOLERANCE_PPM,
    SetComparison,
    compare_outcomes,
)
from windbreak.forecast.pipeline import coherence_before_comparing
from windbreak.forecast.records import (
    COHERENCE_ADDS_UP,
    COHERENCE_NOT_APPLICABLE,
    COHERENCE_NOT_COMPARED,
    COHERENCE_OFF,
)

if TYPE_CHECKING:
    from windbreak.connector.models import NormalizedMarket


@pytest.mark.parametrize(
    ("numbers", "check"),
    [
        ((800_000, 600_000), COHERENCE_OFF),
        ((700_000, 300_000 + SET_TOLERANCE_PPM), COHERENCE_ADDS_UP),
        ((700_000, 300_001 + SET_TOLERANCE_PPM), COHERENCE_OFF),
        ((700_000, 300_000 - SET_TOLERANCE_PPM), COHERENCE_ADDS_UP),
        ((700_000, 299_999 - SET_TOLERANCE_PPM), COHERENCE_OFF),
        ((0, 0), COHERENCE_OFF),
    ],
)
def test_a_whole_set_should_add_up_to_about_a_hundred_percent(
    numbers: tuple[int, ...], check: str
) -> None:
    """The first case is the issue's own: 140% can't be right."""
    result = compare_outcomes({f"M{n}": ppm for n, ppm in enumerate(numbers)})

    assert result == SetComparison(check, sum(numbers))


def test_a_set_with_a_number_missing_is_not_called_too_low() -> None:
    """What's missing may be the rest of it."""
    result = compare_outcomes({"A": 300_000, "B": None, "C": 0})

    assert result == SetComparison(COHERENCE_NOT_COMPARED, 300_000)


def test_a_set_already_past_a_hundred_percent_is_off_whatever_is_missing() -> None:
    """Another outcome could only add to it."""
    result = compare_outcomes({"A": 800_000, "B": 600_000, "C": None})

    assert result == SetComparison(COHERENCE_OFF, 1_400_000)


def test_one_outcome_has_nothing_to_be_compared_with() -> None:
    """Even if the exchange calls it a set."""
    assert compare_outcomes({"A": 400_000}) == SetComparison(
        COHERENCE_NOT_APPLICABLE, None
    )


@pytest.mark.parametrize(
    ("check", "off"), [(COHERENCE_OFF, True), (COHERENCE_ADDS_UP, False)]
)
def test_only_a_set_that_is_off_keeps_its_forecasts_from_betting(
    check: str, off: bool
) -> None:
    """The sum goes on the record either way, and the number isn't touched."""
    forecast = _record(eligible_for_live=True)

    stamped = SetComparison(check, 1_400_000).stamp(forecast)

    assert (stamped.coherence_check, stamped.coherence_flag) == (check, off)
    assert stamped.coherence_group_sum_ppm == 1_400_000
    assert stamped.eligible_for_live is not off
    assert stamped.probability_ppm == forecast.probability_ppm


def test_adding_up_does_not_make_a_forecast_fit_to_bet_on() -> None:
    """It only takes that away."""
    forecast = _record(eligible_for_live=False)

    assert not SetComparison(COHERENCE_ADDS_UP, 1).stamp(forecast).eligible_for_live


@pytest.mark.parametrize(
    ("group_id", "check"),
    [(None, COHERENCE_NOT_APPLICABLE), ("FED-DEC", COHERENCE_NOT_COMPARED)],
)
def test_a_lone_forecast_never_claims_to_have_been_compared(
    market: NormalizedMarket, group_id: str | None, check: str
) -> None:
    """One market's pipeline can't see the others."""
    grouped = replace(market, mutually_exclusive_group_id=group_id)

    assert coherence_before_comparing(grouped) == check

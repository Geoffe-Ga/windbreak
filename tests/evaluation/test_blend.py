"""The AI, the price and the blend are each scored, and a refit is only proposed.

Issue #656: the three numbers are scored on the same settled markets, and once
100 have settled the report says which weight on the price would have done best.
Nothing here changes a setting.
"""

from __future__ import annotations

import pytest

from windbreak.evaluation.blend import (
    MIN_SCORED_FOR_REFIT,
    ThreeWayScore,
    propose_price_weight,
    render_blend_lines,
    score_three_ways,
)
from windbreak.evaluation.registry import EvaluationInputs, FixtureForecast
from windbreak.evaluation.resolution import ResolutionOutcome
from windbreak.numeric.types import ProbabilityPpm

_YES = ResolutionOutcome.YES
_NO = ResolutionOutcome.NO


def _forecast(
    number: int,
    *,
    ai_ppm: int | None,
    price_pips: int,
    blend_ppm: int = 500_000,
    ticker: str | None = None,
) -> FixtureForecast:
    """Build one forecast.

    Args:
        number: Its place in the ledger, which also names its market.
        ai_ppm: What the AI said, or None when no AI answered.
        price_pips: The price beside it.
        blend_ppm: The blend that was stored.
        ticker: Its market, when it shares one.

    Returns:
        The forecast.
    """
    return FixtureForecast(
        forecast_id=f"fc-{number}",
        market_ticker=ticker or f"MKT-{number}",
        probability_ppm=ProbabilityPpm(blend_ppm),
        eligible_for_live=False,
        abstention_reason=None if ai_ppm is not None else "no_verified_citations",
        traded=False,
        baseline_executable_price_pips=price_pips,
        created_sequence=number,
        ai_probability_ppm=None if ai_ppm is None else ProbabilityPpm(ai_ppm),
    )


def _settled(
    *rows: tuple[FixtureForecast, ResolutionOutcome | None],
) -> EvaluationInputs:
    """Pair forecasts with how their markets settled.

    Args:
        rows: Each forecast and its result, or None while it is still open.

    Returns:
        The inputs.
    """
    return EvaluationInputs(
        forecasts=tuple(forecast for forecast, _ in rows),
        resolutions={
            forecast.market_ticker: outcome
            for forecast, outcome in rows
            if outcome is not None
        },
    )


def _many(
    count: int, *, ai_ppm: int, price_pips: int, yes_in_ten: int
) -> EvaluationInputs:
    """Build alike forecasts of which a steady share settles "yes".

    Args:
        count: How many markets.
        ai_ppm: What the AI said on each.
        price_pips: The price on each.
        yes_in_ten: How many in every ten settle "yes".

    Returns:
        The inputs.
    """
    return _settled(
        *(
            (
                _forecast(number, ai_ppm=ai_ppm, price_pips=price_pips),
                _YES if number % 10 < yes_in_ten else _NO,
            )
            for number in range(count)
        )
    )


def test_the_three_numbers_are_scored_separately() -> None:
    """Worked by hand: errors of 0.2/0.4/0.3 on a yes and 0.1/0.3/0.2 on a no."""
    inputs = _settled(
        (_forecast(1, ai_ppm=800_000, price_pips=6_000, blend_ppm=700_000), _YES),
        (_forecast(2, ai_ppm=100_000, price_pips=3_000, blend_ppm=200_000), _NO),
    )

    assert score_three_ways(inputs) == ThreeWayScore(
        markets=2,
        ai_brier_ppm=25_000,
        price_brier_ppm=125_000,
        blend_brier_ppm=65_000,
    )


def test_a_market_counts_once_by_its_last_answer() -> None:
    """Later looks replace earlier ones, and an abstention doesn't."""
    inputs = _settled(
        (_forecast(1, ai_ppm=100_000, price_pips=5_000, ticker="ONE"), _YES),
        (_forecast(2, ai_ppm=900_000, price_pips=5_000, ticker="ONE"), _YES),
        (_forecast(3, ai_ppm=None, price_pips=5_000, ticker="ONE"), _YES),
    )

    score = score_three_ways(inputs)

    assert score is not None
    assert score.markets == 1
    assert score.ai_brier_ppm == 10_000


def test_nothing_settled_or_nothing_answered_has_no_score() -> None:
    """No score is made up from an open market or from the price alone."""
    still_open = _settled((_forecast(1, ai_ppm=600_000, price_pips=5_000), None))
    no_ai = _settled((_forecast(1, ai_ppm=None, price_pips=5_000), _YES))

    for inputs in (still_open, no_ai):
        assert score_three_ways(inputs) is None
        assert render_blend_lines(inputs) is None


def test_no_weight_is_proposed_before_100_results() -> None:
    """99 isn't enough and 100 is."""
    common = {"ai_ppm": 800_000, "price_pips": 5_000, "yes_in_ten": 6}

    assert MIN_SCORED_FOR_REFIT == 100
    assert propose_price_weight(_many(99, **common)) is None
    assert propose_price_weight(_many(100, **common)) is not None


@pytest.mark.parametrize(
    ("yes_in_ten", "weight_ppm"),
    [
        (6, 666_666),  # Six in ten is a third of the way from the price to the AI.
        (8, 0),  # The AI was right by itself.
        (5, 1_000_000),  # The price was.
        (9, 0),  # Never below nothing, which would bet against the price.
        (3, 1_000_000),  # Never above all, which would bet against the AI.
    ],
)
def test_the_proposed_weight_is_the_one_that_fits_the_results(
    yes_in_ten: int, weight_ppm: int
) -> None:
    """The AI says 80% and the price 50%, so the truth between them sets it."""
    inputs = _many(100, ai_ppm=800_000, price_pips=5_000, yes_in_ten=yes_in_ten)

    assert propose_price_weight(inputs) == weight_ppm


def test_the_report_says_who_decides() -> None:
    """A proposal names the setting, and that nothing changes by itself."""
    text = render_blend_lines(
        _many(100, ai_ppm=800_000, price_pips=5_000, yes_in_ten=6)
    )

    assert text is not None
    assert "over 100 settled markets" in text
    assert text.endswith(
        "Proposed weight on the price: 67%, the best fit to these 100 results, so "
        "it looks a little better here than it will on new ones. Nothing changes "
        "until the owner sets forecast.shrink_to_market_lambda_ppm to 670000."
    )


def test_the_report_says_when_it_is_too_early() -> None:
    """Fewer than 100 results show the scores and how far there is to go."""
    text = render_blend_lines(_many(7, ai_ppm=800_000, price_pips=5_000, yes_in_ten=6))

    assert text is not None
    assert "- Price alone: 250000" in text
    assert text.endswith(
        "Too early to refit the weight on the price: 7 of 100 markets have settled."
    )


def test_an_ai_that_only_echoes_the_price_proposes_nothing() -> None:
    """With no difference between them, every weight fits equally well."""
    text = render_blend_lines(
        _many(100, ai_ppm=500_000, price_pips=5_000, yes_in_ten=6)
    )

    assert text is not None
    assert text.endswith("No weight to propose: the AI and the price never differed.")

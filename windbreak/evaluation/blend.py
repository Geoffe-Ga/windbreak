"""Score the AI, the market price and their blend, side by side (issue #656).

Every forecast carries three numbers: what the AI said by itself, what a "yes"
cost at that moment, and the blend of the two that a bet is judged on. Scoring
them on the same settled markets says which one to trust, and how much weight
the price deserves.

The weight is never changed from here. Once enough markets have settled,
:func:`propose_price_weight` works out the weight that would have scored best
and the weekly report prints it. The owner accepts it by editing one setting.

Everything is whole numbers: chances in parts-per-million, squared errors in
parts-per-million squared.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from windbreak.evaluation.metrics import BASELINE_PPM_PER_PIP, OUTCOME_YES_PPM
from windbreak.evaluation.resolution import ResolutionOutcome
from windbreak.evaluation.windows import HEADLINE_OBSERVATION_WINDOW, resolve_window

if TYPE_CHECKING:
    from windbreak.evaluation.registry import EvaluationInputs, FixtureForecast

#: How many settled markets a refit needs before it says anything.
MIN_SCORED_FOR_REFIT: Final = 100

#: One whole (certainty, or a weight of 100%), in ppm.
_PPM_SCALE: Final = 1_000_000

#: Ppm in one percent, the step a proposed weight is rounded to.
_PPM_PER_PERCENT: Final = 10_000


@dataclass(frozen=True, slots=True)
class ThreeWayScore:
    """How the three numbers did on the same settled markets.

    Attributes:
        markets: How many settled markets were scored, one forecast from each.
        ai_brier_ppm: The AI's mean squared error, in ppm. Lower is better.
        price_brier_ppm: The market price's.
        blend_brier_ppm: The blend's.
    """

    markets: int
    ai_brier_ppm: int
    price_brier_ppm: int
    blend_brier_ppm: int


@dataclass(frozen=True, slots=True)
class _ScoredTriple:
    """One settled market's three numbers and how it came out, in ppm.

    Attributes:
        ai_ppm: What the AI said by itself.
        price_ppm: The price, as a chance.
        blend_ppm: The number a bet was judged on.
        outcome_ppm: 1,000,000 for "yes" and 0 for "no".
    """

    ai_ppm: int
    price_ppm: int
    blend_ppm: int
    outcome_ppm: int


def _triple(
    forecast: FixtureForecast, outcome: ResolutionOutcome
) -> _ScoredTriple | None:
    """Join a forecast to its result.

    Args:
        forecast: The forecast.
        outcome: How its market settled.

    Returns:
        The joined numbers, or None when no AI answered.
    """
    if forecast.ai_probability_ppm is None:
        return None
    return _ScoredTriple(
        ai_ppm=forecast.ai_probability_ppm.value,
        price_ppm=forecast.baseline_executable_price_pips * BASELINE_PPM_PER_PIP,
        blend_ppm=forecast.probability_ppm.value,
        outcome_ppm=OUTCOME_YES_PPM if outcome is ResolutionOutcome.YES else 0,
    )


def _settled_triples(inputs: EvaluationInputs) -> tuple[_ScoredTriple, ...]:
    """Take one forecast per settled market, in the headline window.

    Forecasts the AI had no part in are dropped before the window picks, so an
    abstention can't stand in for the answer a market did get.

    Args:
        inputs: Forecasts that already passed the temporal gate.

    Returns:
        One entry per settled market the AI answered on.
    """
    answered = tuple(
        forecast
        for forecast in inputs.forecasts
        if forecast.ai_probability_ppm is not None
        and forecast.market_ticker in inputs.resolutions
    )
    chosen = resolve_window(answered, window=HEADLINE_OBSERVATION_WINDOW).forecasts
    joined = (_triple(row, inputs.resolutions[row.market_ticker]) for row in chosen)
    return tuple(row for row in joined if row is not None)


def _mean_brier_ppm(errors: list[int]) -> int:
    """Average squared errors and bring them back to ppm, rounding up.

    Args:
        errors: The differences between a chance and the outcome, in ppm.

    Returns:
        The mean squared error in ppm, rounded against the forecaster.
    """
    return -(-sum(error * error for error in errors) // (len(errors) * _PPM_SCALE))


def score_three_ways(inputs: EvaluationInputs) -> ThreeWayScore | None:
    """Score the AI, the price and the blend on the same settled markets.

    Args:
        inputs: Forecasts that already passed the temporal gate.

    Returns:
        The three scores, or None when no answered market has settled.
    """
    rows = _settled_triples(inputs)
    if not rows:
        return None
    return ThreeWayScore(
        markets=len(rows),
        ai_brier_ppm=_mean_brier_ppm([row.ai_ppm - row.outcome_ppm for row in rows]),
        price_brier_ppm=_mean_brier_ppm(
            [row.price_ppm - row.outcome_ppm for row in rows]
        ),
        blend_brier_ppm=_mean_brier_ppm(
            [row.blend_ppm - row.outcome_ppm for row in rows]
        ),
    )


def propose_price_weight(inputs: EvaluationInputs) -> int | None:
    """Work out the weight on the price that would have scored best.

    The blend is ``ai + w * (price - ai)``, so the weight with the smallest
    total squared error is
    ``sum((ai - price) * (ai - outcome)) / sum((ai - price) ** 2)``. It is held
    between nothing and all, since a weight outside that would bet against one
    of the two.

    Args:
        inputs: Forecasts that already passed the temporal gate.

    Returns:
        The best weight on the price, in ppm. None with fewer than
        :data:`MIN_SCORED_FOR_REFIT` settled markets, or when the AI and the
        price never differed and so no weight is better than another.
    """
    rows = _settled_triples(inputs)
    if len(rows) < MIN_SCORED_FOR_REFIT:
        return None
    spread = sum((row.ai_ppm - row.price_ppm) ** 2 for row in rows)
    if spread == 0:
        return None
    pull = sum(
        (row.ai_ppm - row.price_ppm) * (row.ai_ppm - row.outcome_ppm) for row in rows
    )
    return max(0, min(pull * _PPM_SCALE // spread, _PPM_SCALE))


def render_blend_lines(inputs: EvaluationInputs) -> str | None:
    """Word the three scores, and any proposed weight, for the weekly report.

    Args:
        inputs: Forecasts that already passed the temporal gate.

    Returns:
        The section's body, or None when there is nothing to score yet.
    """
    score = score_three_ways(inputs)
    if score is None:
        return None
    lines = [
        f"Average squared error over {score.markets} settled markets, "
        "in ppm (lower is better):",
        f"- AI alone: {score.ai_brier_ppm}",
        f"- Price alone: {score.price_brier_ppm}",
        f"- Blend: {score.blend_brier_ppm}",
        "",
        _refit_line(score.markets, propose_price_weight(inputs)),
    ]
    return "\n".join(lines)


def _refit_line(markets: int, proposed_ppm: int | None) -> str:
    """Word where the refit stands.

    Args:
        markets: How many settled markets were scored.
        proposed_ppm: The proposed weight on the price, or None.

    Returns:
        One sentence or two. A proposal always says who decides.
    """
    if markets < MIN_SCORED_FOR_REFIT:
        return (
            f"Too early to refit the weight on the price: {markets} of "
            f"{MIN_SCORED_FOR_REFIT} markets have settled."
        )
    if proposed_ppm is None:
        return "No weight to propose: the AI and the price never differed."
    percent = (proposed_ppm + _PPM_PER_PERCENT // 2) // _PPM_PER_PERCENT
    return (
        f"Proposed weight on the price: {percent}%, the best fit to these "
        f"{markets} results, so it looks a little better here than it will on new "
        f"ones. Nothing changes until the owner sets "
        f"forecast.shrink_to_market_lambda_ppm to {percent * _PPM_PER_PERCENT}."
    )

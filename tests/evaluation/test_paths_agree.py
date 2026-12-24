"""Both ways of working out the gates agree on histories that aren't tidy (#200).

The bot forecasts a market again when it has reason to, so one market can have
several forecasts. The Python path scores one per market, the latest, and the SQL
path has to score that same one. Otherwise the cross-check reports a disagreement
that is only its own.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from windbreak.config.schema import EvaluationConfig
from windbreak.evaluation import cohorts
from windbreak.evaluation.execution_quality import ExecutionQualityRecord
from windbreak.evaluation.preregistration import build_gate_plan
from windbreak.evaluation.registry import (
    LIVE_ROLLING_WINDOW_SIZE,
    EvaluationInputs,
    FixtureForecast,
    registered_metrics,
)
from windbreak.evaluation.resolution import ResolutionOutcome
from windbreak.evaluation.sql_gates import SQL_QUERY_FAILED, SqlGateComputer
from windbreak.evaluation.temporal import TemporalContext
from windbreak.numeric.types import ProbabilityPpm

#: The paper fill model every plan and record here is about.
_MODEL = "paths-agree"
_PLAN = build_gate_plan(EvaluationConfig(), paper_fill_model_version=_MODEL)


def _forecast(
    market: str,
    probability_ppm: int,
    sequence: int,
    *,
    traded: bool = True,
    live: bool = False,
) -> FixtureForecast:
    """Return one forecast of ``market``, created at ``sequence``."""
    return FixtureForecast(
        forecast_id=f"{market}-{sequence}-{probability_ppm}",
        market_ticker=market,
        probability_ppm=ProbabilityPpm(probability_ppm),
        eligible_for_live=True,
        abstention_reason=None,
        traded=traded,
        baseline_executable_price_pips=4_000,
        created_sequence=sequence,
        live=live,
    )


def _fill(actual: int, modeled: int, sequence: int) -> ExecutionQualityRecord:
    """Return one live fill's cost beside what the paper model says it costs."""
    return ExecutionQualityRecord(
        fill_id=f"fill-{sequence}-{actual}",
        market_ticker="MKT",
        side="YES",
        filled_centis=100,
        actual_cost_micros=actual,
        modeled_cost_micros=modeled,
        model_version=_MODEL,
        created_sequence=sequence,
    )


def _inputs(
    forecasts: tuple[FixtureForecast, ...],
    *,
    said_yes: frozenset[str] = frozenset(),
    fills: tuple[ExecutionQualityRecord, ...] = (),
) -> EvaluationInputs:
    """Return inputs whose every market has settled, ``said_yes`` naming the YESes."""
    markets = {forecast.market_ticker for forecast in forecasts}
    return EvaluationInputs(
        forecasts=forecasts,
        resolutions={
            market: ResolutionOutcome.YES
            if market in said_yes
            else ResolutionOutcome.NO
            for market in sorted(markets)
        },
        temporal=TemporalContext(
            deployment_sequence=0,
            resolution_sequences=dict.fromkeys(markets, 1_000_000),
        ),
        execution_records=fills,
    )


def _both(name: str, inputs: EvaluationInputs) -> tuple[object, object]:
    """Return metric ``name`` as the Python path and the SQL path work it out."""
    return (
        registered_metrics()[name].compute(inputs),
        SqlGateComputer().compute(inputs, _PLAN)[name],
    )


def test_only_a_market_s_latest_forecast_is_scored() -> None:
    """The first forecast was badly wrong and was replaced, so it doesn't count."""
    inputs = _inputs(
        (_forecast("MKT", 100_000, 1), _forecast("MKT", 900_000, 2)),
        said_yes=frozenset({"MKT"}),
    )

    assert _both("brier", inputs) == (10_000, 10_000)


def test_traded_and_skipped_each_keep_their_own_latest_forecast() -> None:
    """Skipped at first, then traded: the market counts once on each side."""
    inputs = _inputs(
        (
            _forecast("MKT", 200_000, 1, traded=False),
            _forecast("MKT", 300_000, 2, traded=False),
            _forecast("MKT", 400_000, 3),
            _forecast("MKT", 500_000, 4),
        )
    )

    assert _both("traded_vs_skipped_brier_delta", inputs) == (-160_000, -160_000)


_HISTORIES = st.lists(
    st.tuples(
        st.sampled_from(["MKT-A", "MKT-B", "MKT-C"]),
        st.integers(min_value=0, max_value=1_000_000),
        st.booleans(),
        st.booleans(),
    ),
    min_size=1,
    max_size=12,
)


@settings(max_examples=60, deadline=None)
@given(history=_HISTORIES, said_yes=st.frozensets(st.sampled_from(["MKT-A", "MKT-B"])))
def test_both_paths_give_the_same_figures(
    history: list[tuple[str, int, bool, bool]], said_yes: frozenset[str]
) -> None:
    """Whatever was forecast, traded, skipped or forecast again, both paths match.

    A calibration line can't be fitted to forecasts that are all the same. Neither
    path has a figure then, and the cross-check says so on purpose.
    """
    forecasts = tuple(
        _forecast(market, probability, sequence, traded=traded, live=live)
        for sequence, (market, probability, traded, live) in enumerate(history, start=1)
    )

    inputs = _inputs(forecasts, said_yes=said_yes)
    in_sql = SqlGateComputer().compute(inputs, _PLAN)

    for name, _window in _PLAN.metric_windows:
        try:
            expected: object = registered_metrics()[name].compute(inputs)
        except ValueError:
            expected = SQL_QUERY_FAILED
        assert in_sql[name] == expected, name


# --- The edge of the rolling window -----------------------------------------------


def test_fills_tied_at_the_window_s_edge_are_picked_the_same_way() -> None:
    """Two fills share the last place. The ledger can't do that, and if it ever
    did, the first one recorded is kept on both paths.
    """
    newest = tuple(
        _fill(1_000, 1_000, sequence)
        for sequence in range(3, LIVE_ROLLING_WINDOW_SIZE + 2)
    )
    tied = (_fill(5_000, 1_000, 2), _fill(9_000, 1_000, 2))
    inputs = _inputs((_forecast("MKT", 1, 1),), fills=(*tied, *newest))

    expected = 1_000_000 + 4_000_000 // LIVE_ROLLING_WINDOW_SIZE
    assert _both("live_slippage_ratio", inputs) == (expected, expected)


def test_markets_tied_at_the_window_s_edge_are_picked_the_same_way() -> None:
    """The market that comes first by name keeps the last place on both paths."""
    newest = tuple(
        _forecast(f"NEW-{n:03}", 0, 10 + n, live=True)
        for n in range(LIVE_ROLLING_WINDOW_SIZE - 1)
    )
    tied = (
        _forecast("TIED-B", 1_000_000, 5, live=True),
        _forecast("TIED-A", 500_000, 5, live=True),
    )
    inputs = _inputs((*tied, *newest, _forecast("PAPER", 0, 1)))

    expected = 250_000 // LIVE_ROLLING_WINDOW_SIZE
    assert _both("live_brier_degradation", inputs) == (expected, expected)


# --- Divisions that don't come out even -------------------------------------------


def test_a_slippage_ratio_that_doesn_t_divide_evenly_rounds_up() -> None:
    """2/3 is rounded up on both paths, so slippage is never understated."""
    inputs = _inputs((_forecast("MKT", 1, 1),), fills=(_fill(2, 3, 1),))

    assert _both("live_slippage_ratio", inputs) == (666_667, 666_667)


def test_a_live_score_that_doesn_t_divide_evenly_rounds_up_each_side() -> None:
    """Each side's average is rounded up before they are compared."""
    inputs = _inputs(
        (
            _forecast("LIVE-A", 1_001, 1, live=True),
            _forecast("PAPER-A", 1, 2),
        )
    )

    # Live: 1001 squared over a million is 1.002001, so 2. Paper: 0.000001, so 1.
    assert _both("live_brier_degradation", inputs) == (1, 1)


def test_python_scores_the_two_sides_as_the_docs_say() -> None:
    """The figure the parity tests rest on, worked out directly."""
    inputs = _inputs((_forecast("A", 1_000_000, 1, traded=False), _forecast("B", 0, 2)))

    delta = cohorts.traded_vs_skipped_brier_delta(
        inputs, window=registered_metrics()["brier"].window
    )

    assert delta == 1_000_000


@pytest.mark.parametrize("name", [name for name, _ in _PLAN.metric_windows])
def test_every_metric_agrees_when_a_market_is_forecast_again(name: str) -> None:
    """The latest forecasts alone give the same figures as the whole history."""
    first_tries = tuple(
        _forecast(f"MKT-{n}", 50_000 * n, n, traded=n % 2 == 0, live=n > 4)
        for n in range(1, 9)
    )
    second_tries = tuple(
        _forecast(
            f"MKT-{n}", 900_000 - 90_000 * n, 10 + n, traded=n % 2 == 0, live=n > 4
        )
        for n in range(1, 9)
    )
    said_yes = frozenset({"MKT-1", "MKT-4", "MKT-6"})
    fills = (_fill(7, 3, 1),)
    whole = _inputs((*first_tries, *second_tries), said_yes=said_yes, fills=fills)
    latest = _inputs(second_tries, said_yes=said_yes, fills=fills)

    python_path, sql_path = _both(name, whole)

    assert python_path == sql_path
    assert (python_path, sql_path) == _both(name, latest)

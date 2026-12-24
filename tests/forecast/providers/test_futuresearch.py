"""Tests for the hosted forecaster FutureSearch.

It is driven against a small made-up service that speaks the interface its own
Python package does: start a forecast, look until it's done, read the answer,
read the bill. Its clock is the test's, so nothing waits.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import TYPE_CHECKING

import pytest

from windbreak.forecast.cassettes import ForbiddenLiveTransport
from windbreak.forecast.pipeline import (
    FORECAST_OUTPUT_DISCARDED_EVENT,
    PROVIDER_VOTE_COSTED_EVENT,
    InMemoryForecastLedger,
    run_pipeline,
)
from windbreak.forecast.providers import (
    FUTURESEARCH_ENDPOINT,
    MOST_ONE_FORECAST_COSTS_MICROS,
    EnsembleMember,
    FutureSearchProvider,
    HttpResponse,
    ProviderForecast,
    ProviderHTTPError,
    ProviderMalformedResponseError,
    ProviderResponseRejectedError,
    ProviderTimeoutError,
    ProviderVoteError,
    RecordingHttpCassette,
    ReplayHttpCassette,
)
from windbreak.forecast.sanitize import (
    DATA_BLOCK_BEGIN,
    MAX_RATIONALE_CHARS,
    RESPONSE_FAILURE_DELIMITER_FORGERY,
    RESPONSE_FAILURE_INVALID_RATIONALE,
    RESPONSE_FAILURE_NOT_INDEPENDENT,
    RESPONSE_FAILURE_PROBABILITY_OUT_OF_RANGE,
    RESPONSE_FAILURE_TASK_FAILED,
)

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from windbreak.connector.models import NormalizedMarket
    from windbreak.forecast.providers import HttpRequest
    from windbreak.forecast.records import BaselineQuoteSnapshot, ForecastRecord

_TASK = "0b7f6a34-6a0e-4c0e-9a55-0f6b8a4f2f11"
_START = "POST /operations/forecast"
_STATUS = f"GET /tasks/{_TASK}/status"
_RESULT = f"GET /tasks/{_TASK}/result"
_COST = f"GET /tasks/{_TASK}/cost"
_CANCEL = f"POST /tasks/{_TASK}/cancel"

#: The most a low-effort forecast may cost, which is what one whose bill can't be
#: read is booked at.
_MOST = MOST_ONE_FORECAST_COSTS_MICROS["low"]


class _Service:
    """A made-up FutureSearch, and the clock it runs on.

    Each request is answered with the next reply queued for it, and the last one
    again after that. A queued exception is raised instead.
    """

    def __init__(self, **changed: object) -> None:
        """Queue the replies of a forecast that goes well.

        Args:
            **changed: Fields to change in the answer's one row.
        """
        row = {"probability": 62, "rationale": "Two sources agree.", **changed}
        self.replies: dict[str, list[object]] = {
            _START: [{"task_id": _TASK, "session_id": _TASK, "status": "pending"}],
            _STATUS: [{"status": "completed"}],
            _RESULT: [{"task_id": _TASK, "status": "completed", "data": [row]}],
            _COST: [{"task_id": _TASK, "status": "settled", "cost_dollars": 0.31}],
            _CANCEL: [{}],
        }
        self.asked: Counter[str] = Counter()
        self.bodies: list[str] = []
        self.now_ms = 0

    def send(self, request: HttpRequest) -> HttpResponse:
        """Answer one request.

        Args:
            request: The request.

        Returns:
            The next reply queued for it.
        """
        asked = f"{request.method} {request.url.removeprefix(FUTURESEARCH_ENDPOINT)}"
        self.asked[asked] += 1
        if request.body:
            self.bodies.append(request.body)
        queue = self.replies[asked]
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, HttpResponse):
            return reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return HttpResponse(200, text)

    def sleep(self, milliseconds: int) -> None:
        """Move the clock on instead of waiting."""
        self.now_ms += milliseconds


def _provider(service: _Service, effort: str = "low") -> FutureSearchProvider:
    """Build the provider over a made-up service."""
    return FutureSearchProvider(
        service,
        effort=effort,
        monotonic_ms=lambda: service.now_ms,
        sleep_ms=service.sleep,
    )


class _Asking:
    """Asks a made-up service about the shared test market."""

    def __init__(
        self, market: NormalizedMarket, baseline: BaselineQuoteSnapshot
    ) -> None:
        """Store what to ask about."""
        self.market = market
        self.baseline = baseline

    def __call__(self, service: _Service, effort: str = "low") -> ProviderForecast:
        """Buy one forecast."""
        return _provider(service, effort).forecast(self.market, self.baseline, 0, ())


@pytest.fixture
def ask(market: NormalizedMarket, baseline: BaselineQuoteSnapshot) -> _Asking:
    """Provide a way to buy one forecast."""
    return _Asking(market, baseline)


# --- What it asks, and what it makes of the answer --------------------------------


def test_a_forecast_carries_its_answer_its_bill_and_its_effort(ask: _Asking) -> None:
    """The bill is what the service says it charged, to the micro."""
    service = _Service()

    forecast = ask(service)

    assert (forecast.probability_ppm, forecast.cost_micros) == (620_000, 310_000)
    assert forecast.rationale_summary == "Two sources agree."
    assert (forecast.provider, forecast.model_version) == ("futuresearch", "low")
    assert forecast.citations == ()
    assert service.asked == {_START: 1, _STATUS: 1, _RESULT: 1, _COST: 1}


def test_the_request_says_what_it_wants_and_leaves_the_price_out(ask: _Asking) -> None:
    """Effort and independence are always said, never left to an account's default."""
    service = _Service()

    ask(service, "high")

    assert json.loads(service.bodies[0]) == {
        "input": [
            {
                "question": "Fed raises rates in December 2024?",
                "resolution_criteria": "Resolves YES if the FOMC raises rates.",
                "resolution_date": "2024-12-18",
            }
        ],
        "task": "Forecast the probability that this market resolves YES.",
        "forecast_type": "binary",
        "effort_level": "high",
        "world_model": "off",
    }


def test_an_effort_it_does_not_sell_is_refused_before_anything_is_bought() -> None:
    """The refusal names what it does sell."""
    with pytest.raises(ValueError, match=r"'medium'.*\['high', 'low'\]"):
        _provider(_Service(), "medium")


@pytest.mark.parametrize(
    ("percent", "ppm"),
    [(0, 0), (100, 1_000_000), (3, 30_000), (61.5, 615_000), (12.34565, 123_456)],
)
def test_a_percentage_becomes_ppm(ask: _Asking, percent: object, ppm: int) -> None:
    """Exactly, and half a ppm goes to the even one."""
    assert ask(_Service(probability=percent)).probability_ppm == ppm


@pytest.mark.parametrize("percent", [-1, 101, 100.5])
def test_a_probability_outside_0_to_100_is_refused(
    ask: _Asking, percent: object
) -> None:
    """It is thrown away, not clamped, and what it cost still counts."""
    with pytest.raises(ProviderResponseRejectedError) as refused:
        ask(_Service(probability=percent))

    assert refused.value.failure_code == RESPONSE_FAILURE_PROBABILITY_OUT_OF_RANGE
    assert refused.value.cost_micros == 310_000


@pytest.mark.parametrize("percent", ["62", True, None])
def test_a_probability_that_is_no_number_is_refused(
    ask: _Asking, percent: object
) -> None:
    """A ``true`` must not pass as 1%."""
    with pytest.raises(ProviderMalformedResponseError):
        ask(_Service(probability=percent))


def test_a_long_rationale_is_cut_rather_than_losing_a_paid_answer(
    ask: _Asking,
) -> None:
    """A record holds a short one, and this service writes at length."""
    forecast = ask(_Service(rationale="x" * (MAX_RATIONALE_CHARS + 1)))

    assert forecast.rationale_summary == "x" * MAX_RATIONALE_CHARS


def test_a_lure_past_the_cut_still_refuses_the_answer(ask: _Asking) -> None:
    """The whole text is screened, not only what is kept (SPEC S8.5)."""
    text = "x" * MAX_RATIONALE_CHARS + DATA_BLOCK_BEGIN

    with pytest.raises(ProviderResponseRejectedError) as refused:
        ask(_Service(rationale=text))

    assert refused.value.failure_code == RESPONSE_FAILURE_DELIMITER_FORGERY
    assert "xxx" not in str(refused.value)


@pytest.mark.parametrize("text", ["", "  ", None, 7])
def test_an_answer_with_no_reasoning_is_refused(ask: _Asking, text: object) -> None:
    """A record can't stand behind a bare number."""
    with pytest.raises(ProviderResponseRejectedError) as refused:
        ask(_Service(rationale=text))

    assert refused.value.failure_code == RESPONSE_FAILURE_INVALID_RATIONALE


@pytest.mark.parametrize("data", [None, [], [{}, {}], ["62"]])
def test_a_result_without_exactly_one_row_is_refused(
    ask: _Asking, data: object
) -> None:
    """One question has one answer."""
    service = _Service()
    service.replies[_RESULT] = [{"data": data}]

    with pytest.raises(ProviderMalformedResponseError):
        ask(service)


def test_a_result_given_as_one_record_is_read(ask: _Asking) -> None:
    """The interface may answer a single question without the list."""
    service = _Service()
    service.replies[_RESULT] = [{"data": {"probability": 40, "rationale": "Why."}}]

    assert ask(service).probability_ppm == 400_000


# --- Independence (issue #563) ------------------------------------------------------


@pytest.mark.parametrize("notes", [None, {}, {"0": {"own_past": 0, "public_past": 0}}])
def test_a_forecast_nothing_else_was_weighed_into_is_kept(
    ask: _Asking, notes: object
) -> None:
    """That is what every request asks for."""
    service = _Service()
    service.replies[_STATUS] = [{"status": "completed", "forecast_consistency": notes}]

    assert ask(service).probability_ppm == 620_000


def test_a_forecast_pulled_toward_other_forecasts_is_thrown_away(ask: _Asking) -> None:
    """A drifting model could hide behind its own old answers otherwise."""
    service = _Service()
    service.replies[_STATUS] = [
        {"status": "completed", "forecast_consistency": {"0": {"own_past": 2}}}
    ]

    with pytest.raises(ProviderResponseRejectedError) as refused:
        ask(service)

    assert refused.value.failure_code == RESPONSE_FAILURE_NOT_INDEPENDENT
    assert refused.value.cost_micros == 310_000


# --- It is bought once (issue #568) ---------------------------------------------------


@pytest.mark.parametrize("status", [429, 503])
def test_a_start_refused_for_now_is_tried_again(ask: _Asking, status: int) -> None:
    """Nothing was started, so nothing is bought twice."""
    service = _Service()
    service.replies[_START].insert(0, HttpResponse(status, "busy"))

    forecast = ask(service)

    assert service.asked[_START] == 2
    assert forecast.cost_micros == 310_000


def test_a_service_that_stays_busy_costs_nothing(ask: _Asking) -> None:
    """Three tries, and no bill to look for."""
    service = _Service()
    service.replies[_START] = [HttpResponse(503, "busy")]

    with pytest.raises(ProviderHTTPError) as failed:
        ask(service)

    assert (service.asked, failed.value.cost_micros) == ({_START: 3}, 0)


@pytest.mark.parametrize("status", [401, 402, 422])
def test_a_refused_start_costs_nothing_and_is_not_tried_again(
    ask: _Asking, status: int
) -> None:
    """A bad key or an empty balance won't mend itself in ten seconds."""
    service = _Service()
    service.replies[_START] = [HttpResponse(status, "no")]

    with pytest.raises(ProviderHTTPError) as failed:
        ask(service)

    assert (service.asked, failed.value.cost_micros) == ({_START: 1}, 0)


@pytest.mark.parametrize(
    "reply",
    [
        ProviderTimeoutError(),
        HttpResponse(500, "oops"),
        HttpResponse(502, "oops"),
        "not JSON",
        [],
        {"status": "pending"},
        {"task_id": "../../elsewhere"},
    ],
)
def test_a_start_that_may_have_worked_is_never_repeated(
    ask: _Asking, reply: object
) -> None:
    """It may be running and billed, so it counts as the most it could cost."""
    service = _Service()
    service.replies[_START] = [reply]

    with pytest.raises(ProviderVoteError) as failed:
        ask(service)

    assert (service.asked, failed.value.cost_micros) == ({_START: 1}, _MOST)


def test_a_failed_look_is_looked_at_again(ask: _Asking) -> None:
    """The forecast is running all the same."""
    service = _Service()
    service.replies[_STATUS][:0] = [
        {"status": "pending"},
        ProviderTimeoutError(),
        {"status": "running"},
        HttpResponse(502, "oops"),
    ]
    service.replies[_RESULT].insert(0, HttpResponse(500, "oops"))

    assert ask(service).probability_ppm == 620_000
    assert service.asked[_START] == 1
    assert service.asked[_STATUS] == 5


def test_a_look_that_is_refused_ends_it_at_its_cost(ask: _Asking) -> None:
    """A 404 won't turn into an answer."""
    service = _Service()
    service.replies[_STATUS] = [HttpResponse(404, "gone")]

    with pytest.raises(ProviderHTTPError) as failed:
        ask(service)

    assert service.asked[_STATUS] == 1
    assert failed.value.cost_micros == 310_000


@pytest.mark.parametrize("state", ["failed", "revoked"])
def test_a_forecast_that_ends_without_an_answer_is_a_lost_vote(
    ask: _Asking, state: str
) -> None:
    """Whatever it was billed at counts."""
    service = _Service()
    service.replies[_STATUS] = [{"status": state}]

    with pytest.raises(ProviderResponseRejectedError) as failed:
        ask(service)

    assert failed.value.failure_code == RESPONSE_FAILURE_TASK_FAILED
    assert failed.value.cost_micros == 310_000


@pytest.mark.parametrize("cancel", [{}, HttpResponse(409, "too late")])
def test_a_forecast_that_takes_too_long_is_cancelled(
    ask: _Asking, cancel: object
) -> None:
    """After twenty minutes, and it is asked to stop so it stops costing."""
    service = _Service()
    service.replies[_STATUS] = [{"status": "running"}]
    service.replies[_CANCEL] = [cancel]

    with pytest.raises(ProviderTimeoutError) as failed:
        ask(service)

    assert service.now_ms == 1_200_000
    assert service.asked[_CANCEL] == 1
    assert failed.value.cost_micros == 310_000


def test_a_service_that_goes_away_is_given_up_on_at_the_same_time(
    ask: _Asking,
) -> None:
    """Failed looks don't stretch the wait."""
    service = _Service()
    service.replies[_STATUS] = [ProviderTimeoutError()]
    service.replies[_COST] = [ProviderTimeoutError()]

    with pytest.raises(ProviderTimeoutError) as failed:
        ask(service)

    assert service.asked[_STATUS] == 121
    assert failed.value.cost_micros == _MOST


# --- The bill ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("dollars", "micros"), [(0, 0), (2, 2_000_000), ("0.0000001", 1)]
)
def test_a_bill_is_rounded_up_to_a_micro(
    ask: _Asking, dollars: object, micros: int
) -> None:
    """So the budget never believes it was cheaper than it was."""
    service = _Service()
    service.replies[_COST] = [f'{{"status": "settled", "cost_dollars": {dollars}}}']

    assert ask(service).cost_micros == micros


def test_a_bill_that_is_still_being_worked_out_is_waited_for(ask: _Asking) -> None:
    """It settles a moment after the answer."""
    service = _Service()
    service.replies[_COST][:0] = [
        {"status": "pending", "cost_dollars": None},
        HttpResponse(500, "oops"),
    ]

    assert ask(service).cost_micros == 310_000


@pytest.mark.parametrize(
    "bill",
    [
        {"status": "pending", "cost_dollars": None},
        {"status": "settled", "cost_dollars": None},
        {"status": "settled", "cost_dollars": "0.31"},
        {"status": "settled", "cost_dollars": True},
        {"status": "settled", "cost_dollars": -1},
        {},
        HttpResponse(500, "oops"),
    ],
)
@pytest.mark.parametrize("effort", ["low", "high"])
def test_a_bill_that_cannot_be_read_counts_as_the_most_it_could_be(
    ask: _Asking, bill: object, effort: str
) -> None:
    """Never as nothing. The limit follows the effort that was bought."""
    service = _Service()
    service.replies[_COST] = [bill]

    forecast = ask(service, effort)

    assert forecast.cost_micros == MOST_ONE_FORECAST_COSTS_MICROS[effort]
    assert service.asked[_COST] == 6


# --- Recording ----------------------------------------------------------------------


def test_a_recorded_forecast_replays(ask: _Asking, tmp_path: Path) -> None:
    """One real run is enough to test against from then on."""
    service = _Service()
    path = tmp_path / "futuresearch.json"
    recorded = FutureSearchProvider(
        RecordingHttpCassette(transport=service, path=path),
        effort="low",
        monotonic_ms=lambda: 0,
        sleep_ms=service.sleep,
    ).forecast(ask.market, ask.baseline, 0, ())

    replayed = FutureSearchProvider(
        ReplayHttpCassette.from_path(path),
        effort="low",
        monotonic_ms=lambda: 0,
        sleep_ms=service.sleep,
    ).forecast(ask.market, ask.baseline, 0, ())

    assert replayed == recorded


# --- Through the pipeline (issues #556 and #565) -----------------------------------


class _NoResearch:
    """Research tools that must not be touched."""

    def __getattr__(self, name: str) -> object:
        """Fail on any use."""
        raise AssertionError(name)


def _run(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    created_at: datetime,
    service: _Service,
    ledger: InMemoryForecastLedger,
    *,
    min_verified_citations: int = 3,
) -> ForecastRecord:
    """Forecast with FutureSearch as the only vote."""
    return run_pipeline(
        market,
        baseline,
        transport=ForbiddenLiveTransport(),
        created_at=created_at,
        research_tools=_NoResearch(),
        min_verified_citations=min_verified_citations,
        min_ensemble_votes=1,
        ledger=ledger,
        ensemble=(EnsembleMember("futuresearch", "low", "server-managed"),),
        provider_factory=lambda _member: _provider(service),
        forecasters_do_research=True,
    )


@pytest.mark.parametrize("bar", [0, 3])
def test_a_forecast_it_researched_is_kept_but_never_backs_a_live_order(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    created_at: datetime,
    bar: int,
) -> None:
    """Nothing is searched or booked here, and no source was checked here."""
    ledger = InMemoryForecastLedger()

    record = _run(
        market,
        baseline,
        created_at,
        _Service(),
        ledger,
        min_verified_citations=bar,
    )

    assert record.abstention_reason is None
    assert record.ai_probability_ppm == 620_000
    assert record.research_cost_micros == 310_000
    assert record.citations == ()
    assert not record.eligible_for_live
    assert "done by the forecaster itself" in record.rationale_markdown
    costed = ledger.events_by_type(PROVIDER_VOTE_COSTED_EVENT)
    assert [row.payload["model_version"] for row in costed] == ["low"]


def test_a_forecast_it_could_not_make_is_an_abstention_at_its_cost(
    market: NormalizedMarket, baseline: BaselineQuoteSnapshot, created_at: datetime
) -> None:
    """The lost vote is recorded, and the money isn't forgotten."""
    ledger = InMemoryForecastLedger()
    service = _Service()
    service.replies[_STATUS] = [{"status": "failed"}]

    record = _run(market, baseline, created_at, service, ledger)

    assert record.abstention_reason is not None
    assert record.research_cost_micros == 310_000
    (discarded,) = ledger.events_by_type(FORECAST_OUTPUT_DISCARDED_EVENT)
    assert discarded.payload["failure"] == RESPONSE_FAILURE_TASK_FAILED

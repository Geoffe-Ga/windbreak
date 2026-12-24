"""FutureSearch, a hosted forecaster that does its own web research (ADR-0005).

It is a :class:`~windbreak.forecast.providers.base.ForecastProvider` like the
AI votes, but it is asked a question rather than shown evidence, and it takes
minutes. One forecast is four kinds of request to its published interface
(the one its own ``futuresearch`` Python package speaks):

1. ``POST /operations/forecast`` starts the forecast, and starts the bill.
2. ``GET /tasks/{id}/status`` says when it is done.
3. ``GET /tasks/{id}/result`` holds the probability and the reasoning.
4. ``GET /tasks/{id}/cost`` says what it was billed at.

Three rules follow from that.

**It is never bought twice.** Only a start the service certainly refused is
tried again (:func:`_may_have_started`). When it can't be known whether one
started, the vote is lost and booked at the most it could have cost. Once it has
started, a failed look is just looked at again.

**Forecasts stay independent.** The service can adjust a forecast to agree with
earlier ones, its own and other customers'. That would hide a drifting model
from the canary questions, whose old answers it would be pulled toward, and make
a track record of answers that lean on each other (issue #563). So every request
turns it off, and a forecast that says it was adjusted anyway is thrown away.

**The market price isn't sent.** The price is blended in later, at a known
weight (SPEC S8.6), so a forecaster that had already seen it would count it
twice.

Nothing here publishes a forecast. The service offers that; windbreak doesn't
call it.

The numbers are parsed as :class:`decimal.Decimal`, never as floats, and the
reasoning is screened like any other untrusted text (SPEC S8.5). It is the only
text kept from a reply. A failure carries a fingerprint, never the reply.
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass
from datetime import UTC
from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal
from typing import TYPE_CHECKING, Final
from uuid import UUID

from windbreak.forecast._http_screen import is_http_success, reject_constant
from windbreak.forecast.providers.base import (
    ProviderForecast,
    ProviderHTTPError,
    ProviderMalformedResponseError,
    ProviderResponseRejectedError,
    ProviderTimeoutError,
    ProviderVoteError,
    fingerprint_response,
)
from windbreak.forecast.providers.http_cassettes import HttpRequest
from windbreak.forecast.providers.retry import is_retryable_status
from windbreak.forecast.sanitize import (
    MAX_RATIONALE_CHARS,
    RESPONSE_FAILURE_INVALID_RATIONALE,
    RESPONSE_FAILURE_NOT_INDEPENDENT,
    RESPONSE_FAILURE_PROBABILITY_OUT_OF_RANGE,
    RESPONSE_FAILURE_TASK_FAILED,
    screen_untrusted_text,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime

    from windbreak.connector.models import NormalizedMarket
    from windbreak.forecast.providers.http_cassettes import HttpTransport
    from windbreak.forecast.records import BaselineQuoteSnapshot
    from windbreak.forecast.sanitize import Exhibit

#: The provider name a vote-ensemble member asks for it by.
FUTURESEARCH_PROVIDER: Final = "futuresearch"

#: Where its interface lives.
FUTURESEARCH_ENDPOINT: Final = "https://futuresearch.ai/api/v0"

#: What one forecast may cost at each effort level, in micros: the top of the
#: price range it lists ($0.25 to $3 for low, $2 to $5 for high). An effort level
#: is the ``model_version`` of an ensemble member, so there is no default to buy
#: by accident, and every vote's ledger row says which one it was (issue #558).
MOST_ONE_FORECAST_COSTS_MICROS: Final[Mapping[str, int]] = {
    "low": 3_000_000,
    "high": 5_000_000,
}

#: It picks its own models and names no training cutoff.
_TRAINING_CUTOFF: Final = "server-managed"

#: How long to wait for one forecast, in milliseconds. It lists 5 to 10 minutes
#: for the slower level.
_LONGEST_WAIT_MS: Final = 1_200_000

#: How long to wait between looks, in milliseconds.
_BETWEEN_LOOKS_MS: Final = 10_000

#: How many times to try to start a forecast that was refused for now.
_START_ATTEMPTS: Final = 3

#: How many times to look for a bill that isn't settled yet.
_BILL_ATTEMPTS: Final = 6

#: The first status that is the server's fault rather than the request's.
_SERVER_ERROR_FLOOR: Final = 500

#: The one of them that says the request was never taken on. After any other, the
#: forecast may be running.
_TOO_BUSY_STATUS: Final = 503

#: The states a started forecast can end in.
_DONE: Final = "completed"
_ENDED_WITHOUT_ANSWER: Final = frozenset({"failed", "revoked"})

#: A probability comes as a percentage.
_PPM_PER_PERCENT: Final = Decimal(10_000)
_MOST_PERCENT: Final = Decimal(100)

#: Micro-dollars per dollar.
_MICROS_PER_DOLLAR: Final = Decimal(1_000_000)


@dataclass(frozen=True, slots=True)
class _Reply:
    """One parsed reply.

    Attributes:
        fields: The JSON object it held.
        fingerprint: The reply's fingerprint, for any failure to carry.
    """

    fields: Mapping[str, object]
    fingerprint: str


def _day(moment: datetime) -> str:
    """Return a moment's UTC date in ISO form.

    Args:
        moment: The moment.
    """
    return moment.astimezone(UTC).date().isoformat()


def _start_body(market: NormalizedMarket, effort: str) -> str:
    """Write the request that starts one forecast.

    Args:
        market: The market to ask about.
        effort: The effort level to buy.

    Returns:
        The body. The rules go word for word, as the service asks.
    """
    question = {
        "question": market.title,
        "event": market.event_title,
        "yes_means": market.yes_outcome,
        "resolution_criteria": market.resolution_criteria,
        "resolution_date": _day(market.close_time),
    }
    return json.dumps(
        {
            "input": [{key: text for key, text in question.items() if text}],
            "task": "Forecast the probability that this market resolves YES.",
            "forecast_type": "binary",
            "effort_level": effort,
            "world_model": "off",
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _parse(body: str) -> _Reply:
    """Read a reply's JSON object.

    Args:
        body: The reply's text.

    Returns:
        The parsed reply.

    Raises:
        ProviderMalformedResponseError: If it isn't a JSON object.
    """
    fingerprint = fingerprint_response(body)
    try:
        fields = json.loads(body, parse_float=Decimal, parse_constant=reject_constant)
    except ValueError as error:
        raise ProviderMalformedResponseError(fingerprint) from error
    if not isinstance(fields, dict):
        raise ProviderMalformedResponseError(fingerprint)
    return _Reply(fields=fields, fingerprint=fingerprint)


def _task_id(reply: _Reply) -> str:
    """Return the started forecast's id, safe to put in an address.

    Args:
        reply: The reply to the start.

    Raises:
        ProviderMalformedResponseError: If there is no id, or it isn't a UUID.
    """
    try:
        return str(UUID(str(reply.fields.get("task_id"))))
    except ValueError as error:
        raise ProviderMalformedResponseError(reply.fingerprint) from error


def _was_adjusted(status: _Reply) -> bool:
    """Return whether the service says it weighed other forecasts in.

    Args:
        status: The finished forecast's status.

    Returns:
        ``True`` when any count of other forecasts is there and isn't zero.
    """
    notes = status.fields.get("forecast_consistency")
    if not isinstance(notes, dict):
        return False
    return any(
        isinstance(note, dict) and any(count != 0 for count in note.values())
        for note in notes.values()
    )


def _answer_row(result: _Reply) -> Mapping[str, object]:
    """Return the one row a forecast of one question answers with.

    Args:
        result: The parsed result.

    Raises:
        ProviderMalformedResponseError: If it doesn't hold exactly one row.
    """
    rows = result.fields.get("data")
    if isinstance(rows, dict):
        return rows
    if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict):
        return rows[0]
    raise ProviderMalformedResponseError(result.fingerprint)


def _probability_ppm(row: Mapping[str, object], fingerprint: str) -> int:
    """Turn the percentage it answered with into ppm.

    Args:
        row: The answer.
        fingerprint: The reply's fingerprint.

    Returns:
        The probability, in ppm.

    Raises:
        ProviderMalformedResponseError: If there is no number.
        ProviderResponseRejectedError: If it isn't from 0 to 100.
    """
    percent = row.get("probability")
    if isinstance(percent, bool) or not isinstance(percent, int | Decimal):
        raise ProviderMalformedResponseError(fingerprint)
    if not 0 <= percent <= _MOST_PERCENT:
        raise ProviderResponseRejectedError(
            RESPONSE_FAILURE_PROBABILITY_OUT_OF_RANGE, fingerprint
        )
    ppm = Decimal(percent) * _PPM_PER_PERCENT
    return int(ppm.to_integral_value(rounding=ROUND_HALF_EVEN))


def _rationale(row: Mapping[str, object], fingerprint: str) -> str:
    """Return its reasoning, screened, and cut to what a record holds.

    It writes at length, and a paid answer isn't worth losing over that.

    Args:
        row: The answer.
        fingerprint: The reply's fingerprint.

    Returns:
        The reasoning.

    Raises:
        ProviderResponseRejectedError: If there is none, or any of it fails the
            untrusted-text screen.
    """
    text = row.get("rationale")
    if not isinstance(text, str) or not text.strip():
        raise ProviderResponseRejectedError(
            RESPONSE_FAILURE_INVALID_RATIONALE, fingerprint
        )
    lure = screen_untrusted_text(text)
    if lure is not None:
        raise ProviderResponseRejectedError(lure, fingerprint)
    return text[:MAX_RATIONALE_CHARS]


def _settled_micros(bill: _Reply) -> int | None:
    """Return what a forecast was billed at, in micros, or ``None`` if not yet.

    Args:
        bill: The parsed bill.
    """
    dollars = bill.fields.get("cost_dollars")
    if bill.fields.get("status") != "settled":
        return None
    if isinstance(dollars, bool) or not isinstance(dollars, int | Decimal):
        return None
    if dollars < 0:
        return None
    micros = Decimal(dollars) * _MICROS_PER_DOLLAR
    return int(micros.to_integral_value(rounding=ROUND_CEILING))


def _worth_another_try(error: ProviderVoteError) -> bool:
    """Return whether the same request may go through a moment later.

    Args:
        error: How it failed.
    """
    return isinstance(error, ProviderTimeoutError) or (
        isinstance(error, ProviderHTTPError) and is_retryable_status(error.status_code)
    )


def _may_have_started(error: ProviderVoteError) -> bool:
    """Return whether a forecast may be running after a start that failed.

    Args:
        error: How the start failed.

    Returns:
        ``False`` only when the service said no: a refusal of the request, or too
        busy to take it.
    """
    if not isinstance(error, ProviderHTTPError):
        return True
    return (
        error.status_code >= _SERVER_ERROR_FLOOR
        and error.status_code != _TOO_BUSY_STATUS
    )


class FutureSearchProvider:
    """One ensemble member that asks FutureSearch."""

    def __init__(
        self,
        transport: HttpTransport,
        *,
        effort: str,
        monotonic_ms: Callable[[], int],
        sleep_ms: Callable[[int], None],
    ) -> None:
        """Store who to ask, how hard it should think, and the clock.

        Args:
            transport: The HTTP transport holding its key.
            effort: The effort level to buy (keyword-only).
            monotonic_ms: A monotonic clock in milliseconds (keyword-only).
            sleep_ms: Waits a number of milliseconds (keyword-only).

        Raises:
            ValueError: If there is no such effort level.
        """
        if effort not in MOST_ONE_FORECAST_COSTS_MICROS:
            msg = (
                f"futuresearch has no effort level {effort!r}; set model_version to "
                f"one of {sorted(MOST_ONE_FORECAST_COSTS_MICROS)}"
            )
            raise ValueError(msg)
        self._transport = transport
        self._effort = effort
        self._most_it_costs = MOST_ONE_FORECAST_COSTS_MICROS[effort]
        self._monotonic_ms = monotonic_ms
        self._sleep_ms = sleep_ms

    def forecast(
        self,
        market: NormalizedMarket,
        baseline: BaselineQuoteSnapshot,
        vote_index: int,
        quotes: tuple[Exhibit, ...],
    ) -> ProviderForecast:
        """Buy one forecast and wait for it.

        Args:
            market: The market under forecast.
            baseline: The price it was picked at. Not sent: see the module's
                note on why.
            vote_index: Which vote this is. Not sent: it would change nothing.
            quotes: The run's own evidence. Not sent: it does its own research.

        Returns:
            The forecast, at what it was billed.

        Raises:
            ProviderVoteError: If it couldn't be had. Its ``cost_micros`` says
                what that still cost.
        """
        del baseline, vote_index, quotes
        task = self._start(_start_body(market, self._effort))
        try:
            result = self._wait_for(task)
            row = _answer_row(result)
            probability_ppm = _probability_ppm(row, result.fingerprint)
            rationale = _rationale(row, result.fingerprint)
        except ProviderVoteError as error:
            error.cost_micros = self._billed(task)
            raise
        return ProviderForecast(
            probability_ppm=probability_ppm,
            rationale_summary=rationale,
            citations=(),
            cost_micros=self._billed(task),
            provider=FUTURESEARCH_PROVIDER,
            model_version=self._effort,
            training_cutoff=_TRAINING_CUTOFF,
            response_fingerprint=result.fingerprint,
        )

    def _start(self, body: str) -> str:
        """Start one forecast, exactly once.

        Args:
            body: The request.

        Returns:
            The started forecast's id.

        Raises:
            ProviderVoteError: If it was refused, at no cost, or if it can't be
                known whether it started, at the most it could cost.
        """
        attempt = 1
        while True:
            try:
                return _task_id(self._ask("POST", "/operations/forecast", body))
            except ProviderVoteError as error:
                if _may_have_started(error):
                    error.cost_micros = self._most_it_costs
                    raise
                if attempt == _START_ATTEMPTS or not _worth_another_try(error):
                    raise
            attempt += 1
            self._sleep_ms(_BETWEEN_LOOKS_MS)

    def _wait_for(self, task: str) -> _Reply:
        """Wait for a started forecast, and return its result.

        Args:
            task: The forecast's id.

        Raises:
            ProviderTimeoutError: If it took too long. It is then cancelled.
            ProviderResponseRejectedError: If it ended with no answer, or was
                adjusted to agree with other forecasts.
            ProviderVoteError: If the service refused to say.
        """
        deadline = self._monotonic_ms() + _LONGEST_WAIT_MS
        while True:
            status = self._look(f"/tasks/{task}/status", deadline)
            state = status.fields.get("status")
            if state == _DONE:
                break
            if state in _ENDED_WITHOUT_ANSWER:
                raise ProviderResponseRejectedError(
                    RESPONSE_FAILURE_TASK_FAILED, status.fingerprint
                )
            if self._monotonic_ms() + _BETWEEN_LOOKS_MS > deadline:
                self._cancel(task)
                raise ProviderTimeoutError
            self._sleep_ms(_BETWEEN_LOOKS_MS)
        if _was_adjusted(status):
            raise ProviderResponseRejectedError(
                RESPONSE_FAILURE_NOT_INDEPENDENT, status.fingerprint
            )
        return self._look(f"/tasks/{task}/result", deadline)

    def _cancel(self, task: str) -> None:
        """Ask for a forecast nobody is waiting for any more to be stopped.

        Args:
            task: The forecast's id.
        """
        with contextlib.suppress(ProviderVoteError):
            self._ask("POST", f"/tasks/{task}/cancel", "")

    def _billed(self, task: str) -> int:
        """Return what a started forecast cost, in micros.

        Args:
            task: The forecast's id.

        Returns:
            What it was billed at, or the most it could have cost when the bill
            can't be read or isn't settled in time.
        """
        for attempt in range(_BILL_ATTEMPTS):
            if attempt:
                self._sleep_ms(_BETWEEN_LOOKS_MS)
            with contextlib.suppress(ProviderVoteError):
                billed = _settled_micros(self._ask("GET", f"/tasks/{task}/cost", ""))
                if billed is not None:
                    return billed
        return self._most_it_costs

    def _look(self, path: str, deadline: int) -> _Reply:
        """Read something about a started forecast, again if the read fails.

        Args:
            path: What to read.
            deadline: When to give up, on the monotonic clock.

        Raises:
            ProviderVoteError: If it was refused, or still fails at the deadline.
        """
        while True:
            try:
                return self._ask("GET", path, "")
            except ProviderVoteError as error:
                late = self._monotonic_ms() + _BETWEEN_LOOKS_MS > deadline
                if late or not _worth_another_try(error):
                    raise
            self._sleep_ms(_BETWEEN_LOOKS_MS)

    def _ask(self, method: str, path: str, body: str) -> _Reply:
        """Make one request.

        Args:
            method: The HTTP method.
            path: Where, under the interface's address.
            body: What to send, or ``""``.

        Raises:
            ProviderVoteError: If there was no answer, or it was an error, or it
                wasn't a JSON object.
        """
        response = self._transport.send(
            HttpRequest(method=method, url=f"{FUTURESEARCH_ENDPOINT}{path}", body=body)
        )
        if not is_http_success(response.status_code):
            raise ProviderHTTPError(
                response.status_code, fingerprint_response(response.body)
            )
        return _parse(response.body)

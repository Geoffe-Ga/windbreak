"""How long a vote may take, and what a failed try is booked at (#700, #704).

Each vote goes through everything a live one does except the network: the retry
layer, the vendor's adapter and the live transport, over a session that answers from
a script on a clock that only the test moves.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
import requests

from windbreak.forecast.budget import (
    ModelRateTable,
    ModelTokenRate,
    ProviderPriceTable,
    TokenUsage,
)
from windbreak.forecast.providers import FixtureVoteProvider, RetryPolicy
from windbreak.forecast.providers.anthropic import (
    ANTHROPIC_MESSAGES_ENDPOINT,
    AnthropicMessagesTransport,
)
from windbreak.forecast.providers.base import (
    Bill,
    EnsembleMember,
    ProviderMalformedResponseError,
    ProviderNotRoutableError,
    ProviderRateLimitedError,
    ProviderTimeoutError,
    ProviderVoteError,
)
from windbreak.forecast.providers.openai import (
    OPENAI_CHAT_ENDPOINT,
    OpenAiChatTransport,
)
from windbreak.forecast.providers.retry import RetryingProvider, RetrySchedule
from windbreak.net.allowlist import OutboundAllowlist
from windbreak.net.live_http import LiveHttpTransport

if TYPE_CHECKING:
    from collections.abc import Callable

    from windbreak.connector.models import NormalizedMarket
    from windbreak.forecast.records import BaselineQuoteSnapshot

_LIST_PRICE = 300_000
_DEADLINE_MS = 120_000

#: 3,000 tokens in at $1 a million and 500 out at $10.
_TOKENS = {"input_tokens": 3_000, "output_tokens": 500}
_TOKENS_COST = 3_000 + 5_000

_VOTE = json.dumps(
    {"abstain": False, "probability_ppm": 600_000, "rationale_summary": "steady"}
)


class _Clock:
    """A clock in whole milliseconds that moves only when told to."""

    def __init__(self) -> None:
        """Start at an instant that isn't zero."""
        self.now = 5_000

    def read(self) -> int:
        """Return the time."""
        return self.now

    def wait(self, milliseconds: int) -> None:
        """Move on by ``milliseconds``."""
        self.now += milliseconds


class _Session:
    """A `requests.Session` answering from a script.

    An ``int`` step is an HTTP status, a string is a 200 with that body, and ``None``
    says nothing until the request gives up waiting.
    """

    def __init__(self, clock: _Clock, *script: int | str | None, takes: int = 0):
        """Script the vendor.

        Args:
            clock: The clock each request moves.
            *script: What each request gets.
            takes: How long an answer takes, in milliseconds (keyword-only).
        """
        self._clock = clock
        self._script = list(script)
        self._takes = takes
        self.timeouts: list[int] = []

    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        """Answer, or run out of time."""
        del method, url
        self.timeouts.append(kwargs["timeout"])
        step = self._script.pop(0)
        if step is None:
            self._clock.wait(kwargs["timeout"] * 1_000)
            raise requests.Timeout
        self._clock.wait(self._takes)
        response = requests.Response()
        response.status_code = step if isinstance(step, int) else 200
        response._content = b"{}" if isinstance(step, int) else step.encode()
        response.encoding = "utf-8"
        return response


def _reply(text: str, **usage: int) -> str:
    """Return an Anthropic reply saying ``text`` and billing ``usage``."""
    return json.dumps({"content": [{"type": "text", "text": text}], "usage": usage})


def _openai_reply(message: object) -> str:
    """Return an OpenAI reply holding ``message``, billed as :data:`_TOKENS`."""
    usage = {"prompt_tokens": 3_000, "completion_tokens": 500}
    return json.dumps({"choices": [{"message": message}], "usage": usage})


@pytest.fixture
def clock() -> _Clock:
    """Return the test's clock."""
    return _Clock()


@pytest.fixture
def vote(
    market: NormalizedMarket, baseline: BaselineQuoteSnapshot, clock: _Clock
) -> Callable[..., Any]:
    """Return a function that casts one vote over a scripted session."""

    def _vote(session: _Session, *, vendor: str = "anthropic") -> Any:
        adapter, endpoint = {
            "anthropic": (AnthropicMessagesTransport, ANTHROPIC_MESSAGES_ENDPOINT),
            "openai": (OpenAiChatTransport, OPENAI_CHAT_ENDPOINT),
        }[vendor]
        http = LiveHttpTransport(
            session=session,
            allowlist=OutboundAllowlist(frozenset({endpoint.split("/")[2]})),
            headers={},
            timeout_seconds=120,
        )
        member = EnsembleMember(vendor, "model-x", "2026-01-01")
        return RetryingProvider(
            FixtureVoteProvider(adapter(http), member),
            provider_name=vendor,
            policy=RetryPolicy(
                max_attempts=3,
                total_deadline_ms=_DEADLINE_MS,
                backoff_base_ms=1_000,
                max_cost_micros=1_000_000,
            ),
            price_table=ProviderPriceTable({vendor: _LIST_PRICE}, 900_000),
            rate_table=ModelRateTable(
                rates={"model-x": ModelTokenRate("model-x", 1_000_000, 10_000_000)},
                unmetered_micros=900_000,
            ),
            monotonic_ms=clock.read,
            sleep_ms=clock.wait,
        ).forecast(market, baseline, 0, ())

    return _vote


# --- How long it may take (#700) ----------------------------------------------------


def test_a_retry_gets_only_the_time_that_is_left(vote, clock: _Clock) -> None:
    """The issue's case: an error at 100 seconds used to buy 120 more."""
    session = _Session(clock, 503, None, takes=100_000)
    started = clock.now

    with pytest.raises(ProviderTimeoutError):
        vote(session)

    assert session.timeouts == [120, 19]
    assert clock.now - started <= _DEADLINE_MS


def test_no_retry_starts_with_less_than_a_second_left(vote, clock: _Clock) -> None:
    """The wait before it would use up what is left."""
    session = _Session(clock, 503, takes=118_001)

    with pytest.raises(ProviderVoteError):
        vote(session)

    assert session.timeouts == [120]


def test_a_vote_that_is_never_answered_stops_at_the_deadline(
    vote, clock: _Clock
) -> None:
    """One silent request uses all of the time, and nothing follows it."""
    session = _Session(clock, None)
    started = clock.now

    with pytest.raises(ProviderTimeoutError):
        vote(session)

    assert clock.now - started == _DEADLINE_MS


# --- What a failed try is booked at (#704) ------------------------------------------


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_a_refused_request_costs_nothing(vote, clock: _Clock, status: int) -> None:
    """A wrong key must not use up the month."""
    with pytest.raises(ProviderVoteError) as failed:
        vote(_Session(clock, status))

    assert failed.value.cost_micros == 0


@pytest.mark.parametrize("status", [408, 500, 503, 529])
def test_a_request_that_may_have_been_worked_on_is_booked_at_list_price(
    vote, clock: _Clock, status: int
) -> None:
    """Nobody can say what it cost, so it is counted high."""
    with pytest.raises(ProviderVoteError) as failed:
        vote(_Session(clock, status, 400))

    assert failed.value.cost_micros == _LIST_PRICE


def test_being_told_to_slow_down_costs_nothing(vote, clock: _Clock) -> None:
    """Only the answer that followed is paid for."""
    forecast = vote(_Session(clock, 429, _reply(_VOTE, **_TOKENS)))

    assert forecast.cost_micros == _TOKENS_COST


@pytest.mark.parametrize(
    ("vendor", "reply"),
    [
        pytest.param("anthropic", _reply("not a vote", **_TOKENS), id="not-a-vote"),
        pytest.param(
            "anthropic",
            json.dumps({"content": [], "usage": _TOKENS}),
            id="anthropic-said-nothing",
        ),
        pytest.param("openai", _openai_reply({}), id="openai-said-nothing"),
    ],
)
def test_an_unusable_reply_costs_the_tokens_it_reports(
    vote, clock: _Clock, vendor: str, reply: str
) -> None:
    """Whether the vendor's envelope or the vote inside it couldn't be read."""
    with pytest.raises(ProviderVoteError) as failed:
        vote(_Session(clock, reply), vendor=vendor)

    assert failed.value.cost_micros == _TOKENS_COST


@pytest.mark.parametrize("reply", ["not json", _reply("not a vote")])
def test_an_unusable_reply_without_tokens_is_booked_at_list_price(
    vote, clock: _Clock, reply: str
) -> None:
    """It was answered, so it was billed, and nothing says how much."""
    with pytest.raises(ProviderVoteError) as failed:
        vote(_Session(clock, reply))

    assert failed.value.cost_micros == _LIST_PRICE


@pytest.mark.parametrize(
    ("error", "booked"),
    [
        pytest.param(ProviderMalformedResponseError("f" * 64), 7, id="unusable"),
        pytest.param(ProviderRateLimitedError(), 7, id="refused-part-way"),
        pytest.param(ProviderNotRoutableError("nobody"), 7, id="never-sent"),
        pytest.param(ProviderTimeoutError(), 7 + 100, id="silent-part-way"),
    ],
)
def test_an_earlier_part_that_was_billed_always_counts(
    error: ProviderVoteError, booked: int
) -> None:
    """One try can be several requests, as when a research model pauses."""
    error.bill = Bill("model-x", TokenUsage(1, 1))

    def call() -> None:
        raise error

    schedule = RetrySchedule(
        policy=RetryPolicy(1, 60_000, 1, 1_000),
        price_micros=100,
        monotonic_ms=lambda: 0,
        sleep_ms=lambda _wait: None,
    )

    with pytest.raises(type(error)):
        schedule.run(call, price=lambda _bill: 7)

    assert error.cost_micros == booked

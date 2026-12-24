"""Asking each vendor's model to search the web (issue #651).

The replies are hand-built in each vendor's published shape
(:mod:`tests.research_replies`). Nothing here reaches a network.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from tests.research_replies import (
    ANTHROPIC_URL,
    BASE_RATE,
    COUNT_QUOTE,
    NEWS_URL,
    OPENAI_URL,
    PARTS,
    anthropic_reply,
    finding,
    openai_reply,
)
from windbreak.forecast.budget import TokenUsage
from windbreak.forecast.providers import (
    HttpResponse,
    ProviderHTTPError,
    ProviderMalformedResponseError,
)
from windbreak.forecast.providers.base import Bill
from windbreak.forecast.providers.research import (
    MAX_FINDINGS,
    MAX_SEARCHES,
    AnthropicResearchModel,
    BaseRate,
    Finding,
    OpenAiResearchModel,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from windbreak.forecast.providers import HttpRequest

_REFUSED = frozenset({"b.example", "a.example"})

_VENDORS = [
    pytest.param(AnthropicResearchModel, anthropic_reply, id="anthropic"),
    pytest.param(OpenAiResearchModel, openai_reply, id="openai"),
]


class _Vendor:
    """An `HttpTransport` giving scripted replies in order."""

    def __init__(self, *replies: object, status_code: int = 200) -> None:
        """Script the replies.

        Args:
            *replies: The response bodies, one per request.
            status_code: The status every reply has (keyword-only).
        """
        self._replies = list(replies)
        self._status_code = status_code
        self.requests: list[HttpRequest] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        """Record the request and give the next reply.

        Args:
            request: The request.

        Returns:
            The next scripted reply.
        """
        self.requests.append(request)
        return HttpResponse(self._status_code, json.dumps(self._replies.pop(0)))

    @property
    def bodies(self) -> list[dict[str, Any]]:
        """Return every request's parsed body."""
        return [json.loads(request.body) for request in self.requests]


def _model(build: Callable[..., Any], http: _Vendor) -> Any:
    """Build a vendor's model over ``http``.

    Args:
        build: The vendor's class.
        http: The scripted vendor.

    Returns:
        The model.
    """
    return build(http, model_version="model-x", refused_domains=_REFUSED)


@pytest.mark.parametrize(("build", "reply"), _VENDORS)
def test_findings_searches_and_tokens_are_read(
    build: Callable[..., Any], reply: Callable[..., dict[str, Any]]
) -> None:
    """What the model handed over, and everything it is billed for."""
    answer = _model(build, _Vendor(reply([finding()], searches=3))).ask("a question")

    sent = finding()
    assert answer.found.findings == (
        Finding(url=sent["url"], quote=sent["quote"], statement=sent["finding"]),
    )
    assert answer.searches == 3
    assert answer.usage == TokenUsage(20_000, 1_000)


@pytest.mark.parametrize(("build", "reply"), _VENDORS)
def test_finding_nothing_is_an_answer(
    build: Callable[..., Any], reply: Callable[..., dict[str, Any]]
) -> None:
    """An empty list isn't a broken reply, and its searches still count."""
    answer = _model(build, _Vendor(reply([], searches=1))).ask("a question")

    assert (answer.found.findings, answer.searches) == ((), 1)


@pytest.mark.parametrize(("build", "reply"), _VENDORS)
def test_the_parts_and_the_base_rate_are_read(
    build: Callable[..., Any], reply: Callable[..., dict[str, Any]]
) -> None:
    """Issue #652: the model splits the question and says how often it happens."""
    found = _model(build, _Vendor(reply([], base_rate=BASE_RATE))).ask("q").found

    assert found.parts == PARTS
    assert found.base_rate == BaseRate(
        reference="The bank cut at a meeting",
        rate_ppm=250_000,
        url=NEWS_URL,
        quote=COUNT_QUOTE,
    )


@pytest.mark.parametrize(("build", "reply"), _VENDORS)
@pytest.mark.parametrize(
    "broken",
    [
        {"rate_ppm": 1_000_001},
        {"rate_ppm": -1},
        {"rate_ppm": 0.25},
        {"rate_ppm": True},
        {"rate_ppm": "one in four"},
        {"quote": None},
    ],
    ids=["over", "under", "fraction", "bool", "words", "no-quote"],
)
def test_a_base_rate_that_is_not_one_refuses_the_reply(
    build: Callable[..., Any], reply: Callable[..., dict[str, Any]], broken: Any
) -> None:
    """It is never rounded, scaled or dropped without saying so."""
    http = _Vendor(reply([finding()], base_rate={**BASE_RATE, **broken}))

    with pytest.raises(ProviderMalformedResponseError):
        _model(build, http).ask("a question")


def test_an_anthropic_request_searches_and_records_and_nothing_else() -> None:
    """The model gets the vendor's search and one way to answer. It is given no
    other tool, so there is nothing a poisoned page could have it use.
    """
    http = _Vendor(anthropic_reply([]))

    _model(AnthropicResearchModel, http).ask("a question")

    [request], [body] = http.requests, http.bodies
    assert (request.method, request.url) == ("POST", ANTHROPIC_URL)
    assert body["model"] == "model-x"
    assert body["messages"] == [{"role": "user", "content": "a question"}]
    search, record = body["tools"]
    assert search == {
        "type": "web_search_20260318",
        "name": "web_search",
        "allowed_callers": ["direct"],
        "blocked_domains": ["a.example", "b.example"],
        "max_uses": MAX_SEARCHES,
    }
    assert (record["name"], record["strict"]) == ("record_findings", True)
    assert record["input_schema"]["required"] == ["parts", "base_rate", "findings"]


def test_an_openai_request_searches_and_records_and_nothing_else() -> None:
    """The same two tools, in the other vendor's words, and nothing stored there."""
    http = _Vendor(openai_reply([]))

    _model(OpenAiResearchModel, http).ask("a question")

    [request], [body] = http.requests, http.bodies
    assert (request.method, request.url) == ("POST", OPENAI_URL)
    assert (body["model"], body["input"]) == ("model-x", "a question")
    assert (body["max_tool_calls"], body["store"]) == (MAX_SEARCHES, False)
    search, record = body["tools"]
    assert search == {
        "type": "web_search",
        "filters": {"blocked_domains": ["a.example", "b.example"]},
    }
    assert (record["type"], record["name"]) == ("function", "record_findings")
    assert record["strict"] is True
    assert record["parameters"]["required"] == ["parts", "base_rate", "findings"]


def test_a_paused_anthropic_turn_is_carried_on_and_billed_as_a_whole() -> None:
    """The vendor stops long turns part way. Its words go back unchanged, and
    both halves are paid for.
    """
    half = anthropic_reply([], searches=2)
    half["stop_reason"] = "pause_turn"
    half["content"] = half["content"][:3]
    http = _Vendor(half, anthropic_reply([finding()], searches=1))

    answer = _model(AnthropicResearchModel, http).ask("a question")

    assert len(answer.found.findings) == 1
    assert answer.searches == 3
    assert answer.usage == TokenUsage(40_000, 2_000)
    assert http.bodies[1]["messages"] == [
        {"role": "user", "content": "a question"},
        {"role": "assistant", "content": half["content"]},
    ]


def test_a_turn_that_never_ends_is_given_up_on() -> None:
    """Resuming costs money every time, so it stops after three."""
    paused = anthropic_reply([])
    paused["stop_reason"] = "pause_turn"
    paused["content"] = paused["content"][:3]
    http = _Vendor(*[paused] * 4)

    with pytest.raises(ProviderMalformedResponseError):
        _model(AnthropicResearchModel, http).ask("a question")

    assert len(http.requests) == 4


def test_cached_tokens_are_counted_at_the_full_rate() -> None:
    """The vendor reports them apart, and leaving them out would hide spending."""
    reply = anthropic_reply([])
    reply["usage"] |= {
        "cache_creation_input_tokens": 300,
        "cache_read_input_tokens": 50,
    }

    answer = _model(AnthropicResearchModel, _Vendor(reply)).ask("a question")

    assert answer.usage == TokenUsage(20_350, 1_000)


def test_one_uncounted_half_makes_the_whole_turns_tokens_unknown() -> None:
    """Counting only the half that said would understate the bill."""
    half = anthropic_reply([])
    half["stop_reason"] = "pause_turn"
    del half["usage"]["input_tokens"]

    answer = _model(AnthropicResearchModel, _Vendor(half, anthropic_reply([]))).ask("q")

    assert answer.usage is None


@pytest.mark.parametrize("count", [None, "2", -1, True])
def test_a_search_count_nobody_can_read_is_taken_as_the_most_allowed(
    count: object,
) -> None:
    """An unknown number of paid searches is never booked as none."""
    reply = anthropic_reply([])
    reply["usage"]["server_tool_use"] = {"web_search_requests": count}

    answer = _model(AnthropicResearchModel, _Vendor(reply)).ask("a question")

    assert answer.searches == MAX_SEARCHES


def test_a_reply_that_mentions_no_search_made_none() -> None:
    """The vendor leaves the count out when its search was never used."""
    reply = anthropic_reply([])
    del reply["usage"]["server_tool_use"]

    assert _model(AnthropicResearchModel, _Vendor(reply)).ask("q").searches == 0


@pytest.mark.parametrize(("build", "reply"), _VENDORS)
def test_only_the_first_findings_are_kept(
    build: Callable[..., Any], reply: Callable[..., dict[str, Any]]
) -> None:
    """Each one is a page to read, so a flood of them is cut off."""
    many = [finding(url=f"https://news.example/{n}") for n in range(MAX_FINDINGS + 5)]

    answer = _model(build, _Vendor(reply(many))).ask("a question")

    assert [found.url for found in answer.found.findings] == [
        entry["url"] for entry in many[:MAX_FINDINGS]
    ]


@pytest.mark.parametrize(("build", "reply"), _VENDORS)
@pytest.mark.parametrize(
    "broken",
    [
        {"url": "https://news.example/", "quote": "no statement given"},
        {"url": 5, "quote": "a", "finding": "b"},
        "https://news.example/",
    ],
    ids=["missing", "wrong-type", "not-an-object"],
)
def test_one_broken_finding_refuses_the_whole_list(
    build: Callable[..., Any], reply: Callable[..., dict[str, Any]], broken: Any
) -> None:
    """A reply that isn't what was asked for is never patched up."""
    http = _Vendor(reply([finding(), broken]))

    with pytest.raises(ProviderMalformedResponseError):
        _model(build, http).ask("a question")


def _without_the_call(reply: dict[str, Any]) -> dict[str, Any]:
    """Return ``reply`` with the model's findings never handed over."""
    return {
        key: [
            block
            for block in value
            if block["type"] not in {"tool_use", "function_call"}
        ]
        if key in {"content", "output"}
        else value
        for key, value in reply.items()
    }


@pytest.mark.parametrize(("build", "reply"), _VENDORS)
def test_prose_is_not_searched_for_findings(
    build: Callable[..., Any], reply: Callable[..., dict[str, Any]]
) -> None:
    """A model that only wrote about what it found has handed nothing over."""
    http = _Vendor(_without_the_call(reply([finding()])))

    with pytest.raises(ProviderMalformedResponseError):
        _model(build, http).ask("a question")


@pytest.mark.parametrize(
    ("build", "body"),
    [
        (AnthropicResearchModel, {}),
        (AnthropicResearchModel, {"content": "text"}),
        (AnthropicResearchModel, {"content": ["text"]}),
        (OpenAiResearchModel, {}),
        (OpenAiResearchModel, {"output": {"type": "function_call"}}),
        (
            OpenAiResearchModel,
            {
                "output": [
                    {
                        "type": "function_call",
                        "name": "record_findings",
                        "arguments": "{not json",
                    }
                ]
            },
        ),
        (
            OpenAiResearchModel,
            {
                "output": [
                    {
                        "type": "function_call",
                        "name": "record_findings",
                        "arguments": '{"findings": null}',
                    }
                ]
            },
        ),
    ],
)
def test_a_reply_in_another_shape_is_refused(
    build: Callable[..., Any], body: dict[str, Any]
) -> None:
    """A changed format is a failure with a name, never an empty result."""
    with pytest.raises(ProviderMalformedResponseError):
        _model(build, _Vendor(body)).ask("a question")


@pytest.mark.parametrize(("build", "reply"), _VENDORS)
def test_a_refused_request_is_an_error(
    build: Callable[..., Any], reply: Callable[..., dict[str, Any]]
) -> None:
    """A bad key or a full quota never reads as "nothing found"."""
    http = _Vendor(reply([]), status_code=401)

    with pytest.raises(ProviderHTTPError):
        _model(build, http).ask("a question")


@pytest.mark.parametrize(("build", "reply"), _VENDORS)
def test_a_reply_that_hands_nothing_over_says_what_it_was_billed(
    build: Callable[..., Any], reply: Callable[..., dict[str, Any]]
) -> None:
    """The searches and tokens were still paid for (issue #704)."""
    http = _Vendor(_without_the_call(reply([finding()], searches=2)))

    with pytest.raises(ProviderMalformedResponseError) as failed:
        _model(build, http).ask("a question")

    assert failed.value.bill == Bill("model-x", TokenUsage(20_000, 1_000), 2)


def test_searches_that_cannot_be_counted_are_billed_as_the_most_allowed() -> None:
    """The list of what was done is where they would have been counted."""
    broken = openai_reply([]) | {"output": "text"}

    with pytest.raises(ProviderMalformedResponseError) as failed:
        _model(OpenAiResearchModel, _Vendor(broken)).ask("a question")

    assert failed.value.bill == Bill("model-x", TokenUsage(20_000, 1_000), MAX_SEARCHES)


def test_a_turn_that_fails_after_a_pause_keeps_the_bill_so_far() -> None:
    """The first half was billed even though the second never came."""
    half = anthropic_reply([], searches=2)
    half["stop_reason"] = "pause_turn"

    with pytest.raises(ProviderMalformedResponseError) as failed:
        _model(AnthropicResearchModel, _Vendor(half, "not a reply")).ask("a question")

    assert failed.value.bill == Bill("model-x", TokenUsage(20_000, 1_000), 2)

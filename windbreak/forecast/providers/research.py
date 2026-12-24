"""Asking an AI model to search the web and hand back what it found (issue #651).

Each vendor runs the searching itself: the model is given the question and a
web-search tool, reads what comes back, and searches again when it needs to. It
hands its findings over by calling one more tool, ``record_findings``, whose
arguments the vendor holds to a schema, so the findings arrive as data and never
have to be picked out of prose.

What comes back is a claim, not evidence. Nothing here opens a page or checks a
quote: :mod:`windbreak.forecast.research` reads each page for itself first.

The model holds no other tool. A poisoned page it reads can change which
findings it reports, and nothing else: there is no key, balance or order within
its reach.

The module is stdlib-only and float-free, and never imports
``windbreak.config`` (SPEC S8.3).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Protocol

from windbreak.forecast.budget import TokenUsage
from windbreak.forecast.providers._llm_http import (
    DEFAULT_MAX_TOKENS,
    extract_usage,
    fetch_envelope,
    reject_malformed,
    require_object,
    require_text,
)
from windbreak.forecast.providers.anthropic import ANTHROPIC_MESSAGES_ENDPOINT
from windbreak.forecast.providers.base import billed_as

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from windbreak.forecast.providers._llm_http import ChatEnvelope
    from windbreak.forecast.providers.http_cassettes import HttpTransport

#: The OpenAI endpoint that runs web searches. Its chat endpoint, which the
#: votes use, doesn't.
OPENAI_RESPONSES_ENDPOINT: Final = "https://api.openai.com/v1/responses"

#: The most searches one question gets.
MAX_SEARCHES: Final = 5

#: The most findings read from one reply. Anything past it is ignored.
MAX_FINDINGS: Final = 12

#: How many times a paused Anthropic turn is resumed before giving up on it.
_MAX_RESUMES: Final = 3

#: The most parts of a question read from one reply.
MAX_PARTS: Final = 8

#: The one tool, beside searching, the model is given.
_RECORD_TOOL: Final = "record_findings"
_RECORD_TOOL_DESCRIPTION: Final = (
    "Hand over what you found, once, when you have finished searching. Give an "
    "empty list of findings if no source bears on the question, and null for the "
    "base rate if no source gives one."
)

#: The keys of one finding.
_URL_KEY: Final = "url"
_QUOTE_KEY: Final = "quote"
_STATEMENT_KEY: Final = "finding"
_FINDINGS_KEY: Final = "findings"

#: The keys of the question's parts and its base rate.
_PARTS_KEY: Final = "parts"
_BASE_RATE_KEY: Final = "base_rate"
_RATE_KEY: Final = "rate_ppm"
_REFERENCE_KEY: Final = "how_often_what_happens"

_URL_SCHEMA: Final[Mapping[str, object]] = {
    "type": "string",
    "description": "The page's full address.",
}
_QUOTE_SCHEMA: Final[Mapping[str, object]] = {
    "type": "string",
    "description": "5 to 25 consecutive words copied exactly from the page.",
}

#: What the vendors hold the model's findings to.
_FINDINGS_SCHEMA: Final[Mapping[str, object]] = {
    "type": "object",
    "additionalProperties": False,
    "required": [_PARTS_KEY, _BASE_RATE_KEY, _FINDINGS_KEY],
    "properties": {
        _PARTS_KEY: {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "The two to six smaller questions whose answers would settle this "
                "one, each in one plain sentence. Write them before searching."
            ),
        },
        _BASE_RATE_KEY: {
            "description": (
                "How often things like this have happened before, from a source "
                "that counted them. null if you found no such source."
            ),
            "anyOf": [
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [_REFERENCE_KEY, _RATE_KEY, _URL_KEY, _QUOTE_KEY],
                    "properties": {
                        _REFERENCE_KEY: {
                            "type": "string",
                            "description": (
                                "What was counted, in one plain sentence, such as "
                                "'Fed meetings since 1994 that ended in a cut'."
                            ),
                        },
                        _RATE_KEY: {
                            "type": "integer",
                            "description": (
                                "How often it happened, in parts per million: "
                                "250000 for one time in four."
                            ),
                        },
                        _URL_KEY: _URL_SCHEMA,
                        _QUOTE_KEY: _QUOTE_SCHEMA,
                    },
                },
                {"type": "null"},
            ],
        },
        _FINDINGS_KEY: {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [_URL_KEY, _QUOTE_KEY, _STATEMENT_KEY],
                "properties": {
                    _URL_KEY: _URL_SCHEMA,
                    _QUOTE_KEY: _QUOTE_SCHEMA,
                    _STATEMENT_KEY: {
                        "type": "string",
                        "description": (
                            "One plain sentence saying what this shows about the "
                            "question."
                        ),
                    },
                },
            },
        },
    },
}

#: Every time, in ppm.
_FULL_PPM: Final = 1_000_000

_TYPE_KEY: Final = "type"
_NAME_KEY: Final = "name"


@dataclass(frozen=True, slots=True)
class Finding:
    """One thing the model says it found, not yet checked by anyone.

    Attributes:
        url: The page it says it read.
        quote: The words it says are on that page.
        statement: What it says they show.
    """

    url: str
    quote: str
    statement: str


@dataclass(frozen=True, slots=True)
class BaseRate:
    """How often things like this happen, as the model says a source counted it.

    Like a finding, a claim until its quote is found on its page.

    Attributes:
        reference: What was counted.
        rate_ppm: How often it happened, in parts per million.
        url: The page it says it read.
        quote: The words it says are on that page.
    """

    reference: str
    rate_ppm: int
    url: str
    quote: str


@dataclass(frozen=True, slots=True)
class Findings:
    """What a model hands over when it has finished searching.

    Attributes:
        parts: The smaller questions it split this one into.
        base_rate: How often things like this happen, or ``None`` when it found no
            source that counted them.
        findings: What it says it found, possibly nothing.
    """

    parts: tuple[str, ...]
    base_rate: BaseRate | None
    findings: tuple[Finding, ...]


@dataclass(frozen=True, slots=True)
class ResearchReply:
    """One model's answer to a research request, and what it used.

    Attributes:
        found: What it handed over.
        searches: How many paid searches it made.
        usage: The tokens billed, or ``None`` when the vendor didn't say.
    """

    found: Findings
    searches: int
    usage: TokenUsage | None


class ResearchModel(Protocol):
    """An AI model that can search the web."""

    @property
    def model_version(self) -> str:
        """Return the pinned model that is asked."""
        ...

    def ask(self, prompt: str) -> ResearchReply:
        """Have the model research ``prompt``.

        Args:
            prompt: What to find out.

        Returns:
            Its findings and what they used.

        Raises:
            ProviderVoteError: If the call failed or the reply can't be read.
        """
        ...


def _canonical(body: Mapping[str, object]) -> str:
    """Serialize a request body so equal requests are equal bytes.

    Args:
        body: The request body.

    Returns:
        The JSON text.
    """
    return json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)


def _read_findings(value: object, fingerprint: str) -> Findings:
    """Read the arguments the model called ``record_findings`` with.

    Args:
        value: The parsed arguments.
        fingerprint: The response fingerprint, for any rejection.

    Returns:
        What was handed over: at most :data:`MAX_PARTS` parts and
        :data:`MAX_FINDINGS` findings.

    Raises:
        ProviderMalformedResponseError: If the arguments aren't the shape asked
            for. A half-readable list is refused whole, never patched up.
    """
    handed_over = require_object(value, fingerprint)
    parts = handed_over.get(_PARTS_KEY)
    if not isinstance(parts, list):
        reject_malformed(fingerprint)
    entries = _objects(handed_over.get(_FINDINGS_KEY), fingerprint)
    return Findings(
        parts=tuple(require_text(part, fingerprint) for part in parts[:MAX_PARTS]),
        base_rate=_read_base_rate(handed_over.get(_BASE_RATE_KEY), fingerprint),
        findings=tuple(
            Finding(
                url=require_text(entry.get(_URL_KEY), fingerprint),
                quote=require_text(entry.get(_QUOTE_KEY), fingerprint),
                statement=require_text(entry.get(_STATEMENT_KEY), fingerprint),
            )
            for entry in entries[:MAX_FINDINGS]
        ),
    )


def _read_base_rate(value: object, fingerprint: str) -> BaseRate | None:
    """Read the base rate the model handed over.

    Args:
        value: The parsed value.
        fingerprint: The response fingerprint, for any rejection.

    Returns:
        The base rate, or ``None`` when the model says it found none.

    Raises:
        ProviderMalformedResponseError: If it isn't the shape asked for, or its
            rate isn't between never and always.
    """
    if value is None:
        return None
    entry = require_object(value, fingerprint)
    rate = entry.get(_RATE_KEY)
    if type(rate) is not int or not 0 <= rate <= _FULL_PPM:
        reject_malformed(fingerprint)
    return BaseRate(
        reference=require_text(entry.get(_REFERENCE_KEY), fingerprint),
        rate_ppm=rate,
        url=require_text(entry.get(_URL_KEY), fingerprint),
        quote=require_text(entry.get(_QUOTE_KEY), fingerprint),
    )


def _objects(value: object, fingerprint: str) -> list[dict[str, object]]:
    """Return a JSON array of objects, or refuse it.

    Args:
        value: The candidate array.
        fingerprint: The response fingerprint, for any rejection.

    Returns:
        The array's objects.

    Raises:
        ProviderMalformedResponseError: If it isn't an array of objects.
    """
    if not isinstance(value, list):
        reject_malformed(fingerprint)
    return [require_object(entry, fingerprint) for entry in value]


def _the_record_call(
    blocks: Iterable[dict[str, object]], call_type: str, fingerprint: str
) -> dict[str, object]:
    """Find the model's one call to ``record_findings``.

    Args:
        blocks: The reply's content blocks.
        call_type: What this vendor calls a tool call.
        fingerprint: The response fingerprint, for any rejection.

    Returns:
        The call.

    Raises:
        ProviderMalformedResponseError: If the model never handed its findings
            over. Prose is not searched for them.
    """
    for block in blocks:
        if (block.get(_TYPE_KEY), block.get(_NAME_KEY)) == (call_type, _RECORD_TOOL):
            return block
    reject_malformed(fingerprint)


class AnthropicResearchModel:
    """An Anthropic model with the vendor's web search."""

    def __init__(
        self,
        http_transport: HttpTransport,
        *,
        model_version: str,
        refused_domains: frozenset[str],
    ) -> None:
        """Store the transport and what the search may not return.

        Args:
            http_transport: The transport each request is sent through.
            model_version: The pinned model to ask (keyword-only).
            refused_domains: Domains the search leaves out (keyword-only).
        """
        self._http = http_transport
        self._model_version = model_version
        self._refused_domains = sorted(refused_domains)

    @property
    def model_version(self) -> str:
        """Return the pinned model that is asked."""
        return self._model_version

    def ask(self, prompt: str) -> ResearchReply:
        """Have the model research ``prompt``, resuming it if it pauses.

        Args:
            prompt: What to find out.

        Returns:
            Its findings and what they used.

        Raises:
            ProviderHTTPError: On a non-2xx status.
            ProviderMalformedResponseError: If the reply can't be read, or the
                model never handed its findings over.
        """
        messages: list[object] = [{"role": "user", "content": prompt}]
        spent: list[TokenUsage | None] = []
        searches = 0
        for _ in range(_MAX_RESUMES + 1):
            with billed_as(self._model_version, _total(spent), searches=searches):
                envelope = self._send(messages)
            spent.append(self._usage(envelope))
            searches += self._searches(envelope)
            if envelope.payload.get("stop_reason") != "pause_turn":
                break
            messages.append(
                {"role": "assistant", "content": envelope.payload.get("content")}
            )
        usage = _total(spent)
        with billed_as(self._model_version, usage, searches=searches):
            blocks = _objects(envelope.payload.get("content"), envelope.fingerprint)
            call = _the_record_call(blocks, "tool_use", envelope.fingerprint)
            found = _read_findings(call.get("input"), envelope.fingerprint)
        return ResearchReply(found=found, searches=searches, usage=usage)

    def _send(self, messages: list[object]) -> ChatEnvelope:
        """Send the conversation so far.

        Args:
            messages: The conversation.

        Returns:
            The vendor's reply.
        """
        body = _canonical(
            {
                "max_tokens": DEFAULT_MAX_TOKENS,
                "messages": messages,
                "model": self._model_version,
                "tools": [
                    {
                        _TYPE_KEY: "web_search_20260318",
                        _NAME_KEY: "web_search",
                        "allowed_callers": ["direct"],
                        "blocked_domains": self._refused_domains,
                        "max_uses": MAX_SEARCHES,
                    },
                    {
                        _NAME_KEY: _RECORD_TOOL,
                        "description": _RECORD_TOOL_DESCRIPTION,
                        "input_schema": _FINDINGS_SCHEMA,
                        "strict": True,
                    },
                ],
            }
        )
        return fetch_envelope(
            self._http, endpoint_url=ANTHROPIC_MESSAGES_ENDPOINT, body=body
        )

    @staticmethod
    def _usage(envelope: ChatEnvelope) -> TokenUsage | None:
        """Read what one reply was billed for.

        Tokens served from or written to the vendor's cache are reported apart
        from the others. They are added at the full rate, which overstates them.

        Args:
            envelope: The vendor's reply.

        Returns:
            The tokens, or ``None`` when they can't be read.
        """
        usage = extract_usage(
            envelope.payload, input_key="input_tokens", output_key="output_tokens"
        )
        block = envelope.payload.get("usage")
        if usage is None or not isinstance(block, dict):
            return None
        cached = (
            block.get("cache_creation_input_tokens"),
            block.get("cache_read_input_tokens"),
        )
        extra = sum(count for count in cached if isinstance(count, int) and count > 0)
        return TokenUsage(usage.input_tokens + extra, usage.output_tokens)

    @staticmethod
    def _searches(envelope: ChatEnvelope) -> int:
        """Read how many searches one reply was billed for.

        Args:
            envelope: The vendor's reply.

        Returns:
            The vendor's count, or the most allowed when it can't be read.
        """
        usage = envelope.payload.get("usage")
        tools = usage.get("server_tool_use") if isinstance(usage, dict) else None
        count = tools.get("web_search_requests") if isinstance(tools, dict) else 0
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            return MAX_SEARCHES
        return count


def _total(spent: list[TokenUsage | None]) -> TokenUsage | None:
    """Add up the replies of one turn.

    Args:
        spent: What each reply used.

    Returns:
        The total, or ``None`` if there was no reply or any reply's use is unknown.
    """
    known = [usage for usage in spent if usage is not None]
    if not known or len(known) != len(spent):
        return None
    return TokenUsage(
        sum(usage.input_tokens for usage in known),
        sum(usage.output_tokens for usage in known),
    )


class OpenAiResearchModel:
    """An OpenAI model with the vendor's web search."""

    def __init__(
        self,
        http_transport: HttpTransport,
        *,
        model_version: str,
        refused_domains: frozenset[str],
    ) -> None:
        """Store the transport and what the search may not return.

        Args:
            http_transport: The transport each request is sent through.
            model_version: The pinned model to ask (keyword-only).
            refused_domains: Domains the search leaves out (keyword-only).
        """
        self._http = http_transport
        self._model_version = model_version
        self._refused_domains = sorted(refused_domains)

    @property
    def model_version(self) -> str:
        """Return the pinned model that is asked."""
        return self._model_version

    def ask(self, prompt: str) -> ResearchReply:
        """Have the model research ``prompt``.

        Args:
            prompt: What to find out.

        Returns:
            Its findings and what they used. Opening a page counts as a search,
            because the vendor lists both as the same paid tool call.

        Raises:
            ProviderHTTPError: On a non-2xx status.
            ProviderMalformedResponseError: If the reply can't be read, or the
                model never handed its findings over.
        """
        body = _canonical(
            {
                "input": prompt,
                "max_output_tokens": DEFAULT_MAX_TOKENS,
                "max_tool_calls": MAX_SEARCHES,
                "model": self._model_version,
                "store": False,
                "tools": [
                    {
                        _TYPE_KEY: "web_search",
                        "filters": {"blocked_domains": self._refused_domains},
                    },
                    {
                        _TYPE_KEY: "function",
                        _NAME_KEY: _RECORD_TOOL,
                        "description": _RECORD_TOOL_DESCRIPTION,
                        "parameters": _FINDINGS_SCHEMA,
                        "strict": True,
                    },
                ],
            }
        )
        envelope = fetch_envelope(
            self._http, endpoint_url=OPENAI_RESPONSES_ENDPOINT, body=body
        )
        usage = extract_usage(
            envelope.payload, input_key="input_tokens", output_key="output_tokens"
        )
        # Its searches can't be counted until the list of what it did is read, so an
        # unreadable list is billed for the most it could have made.
        with billed_as(self._model_version, usage, searches=MAX_SEARCHES):
            items = _objects(envelope.payload.get("output"), envelope.fingerprint)
        searches = sum(item.get(_TYPE_KEY) == "web_search_call" for item in items)
        with billed_as(self._model_version, usage, searches=searches):
            call = _the_record_call(items, "function_call", envelope.fingerprint)
            arguments = require_text(call.get("arguments"), envelope.fingerprint)
            try:
                parsed = json.loads(arguments)
            except json.JSONDecodeError:
                reject_malformed(envelope.fingerprint)
            found = _read_findings(parsed, envelope.fingerprint)
        return ResearchReply(found=found, searches=searches, usage=usage)

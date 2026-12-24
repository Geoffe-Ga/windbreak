"""Web-research replies in the shape each AI vendor sends them (issue #651).

Hand-built from the vendors' published formats as of December 2026, not captured
from a paid call: a search the vendor ran itself, prose nobody reads, and the
findings handed over as a tool call.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

ANTHROPIC_URL: Final = "https://api.anthropic.com/v1/messages"
OPENAI_URL: Final = "https://api.openai.com/v1/responses"

#: A page that says something about the Fed, and the words a finding quotes.
NEWS_URL: Final = "https://news.example/fed"
NEWS_QUOTE: Final = "most officials now expect one more cut by spring"
COUNT_QUOTE: Final = "the bank has cut at nine of its last thirty-six meetings"
NEWS_PAGE: Final = (
    f"<html><body><p>Minutes show {NEWS_QUOTE}.</p>"
    f"<p>By our count {COUNT_QUOTE}.</p></body></html>"
)

#: What the model splits the question into (issue #652).
PARTS: Final = ("Is inflation still falling?", "Do officials want to wait?")

#: The base rate it reports from the same page.
BASE_RATE: Final[Mapping[str, object]] = {
    "how_often_what_happens": "The bank cut at a meeting",
    "rate_ppm": 250_000,
    "url": NEWS_URL,
    "quote": COUNT_QUOTE,
}


def finding(
    url: str = NEWS_URL, quote: str = NEWS_QUOTE, says: str = "Officials lean to a cut."
) -> dict[str, str]:
    """Return one finding as a model hands it over.

    Args:
        url: The page.
        quote: The quoted words.
        says: What the model says they show.

    Returns:
        The finding.
    """
    return {"url": url, "quote": quote, "finding": says}


def _handed_over(
    findings: Sequence[Mapping[str, object]], base_rate: Mapping[str, object] | None
) -> dict[str, object]:
    """Return what the model hands its work over with."""
    return {
        "parts": list(PARTS),
        "base_rate": None if base_rate is None else dict(base_rate),
        "findings": list(findings),
    }


def anthropic_reply(
    findings: Sequence[Mapping[str, object]],
    *,
    searches: int = 2,
    base_rate: Mapping[str, object] | None = None,
) -> dict[str, Any]:
    """Return an Anthropic reply that searched and handed over ``findings``.

    Args:
        findings: What the model reports.
        searches: How many searches it was billed for.
        base_rate: The base rate it reports, or ``None`` when it found none.

    Returns:
        The response body.
    """
    return {
        "stop_reason": "tool_use",
        "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {
                "type": "server_tool_use",
                "id": "srvtoolu_1",
                "name": "web_search",
                "input": {"query": "fed march"},
            },
            {
                "type": "web_search_tool_result",
                "tool_use_id": "srvtoolu_1",
                "content": [
                    {
                        "type": "web_search_result",
                        "url": NEWS_URL,
                        "title": "Fed minutes",
                        "encrypted_content": "opaque",
                    }
                ],
            },
            {"type": "text", "text": "Here is what I found."},
            {
                "type": "tool_use",
                "id": "toolu_1",
                "name": "record_findings",
                "input": _handed_over(findings, base_rate),
            },
        ],
        "usage": {
            "input_tokens": 20_000,
            "output_tokens": 1_000,
            "server_tool_use": {"web_search_requests": searches},
        },
    }


def openai_reply(
    findings: Sequence[Mapping[str, object]],
    *,
    searches: int = 2,
    base_rate: Mapping[str, object] | None = None,
) -> dict[str, Any]:
    """Return an OpenAI reply that searched and handed over ``findings``.

    Args:
        findings: What the model reports.
        searches: How many searches it made.
        base_rate: The base rate it reports, or ``None`` when it found none.

    Returns:
        The response body.
    """
    return {
        "status": "completed",
        "output": [
            {"type": "reasoning", "id": "rs_1", "summary": []},
            *(
                {
                    "type": "web_search_call",
                    "id": f"ws_{number}",
                    "status": "completed",
                    "action": {"type": "search", "query": "fed march"},
                }
                for number in range(searches)
            ),
            {
                "type": "function_call",
                "id": "fc_1",
                "call_id": "call_1",
                "name": "record_findings",
                "arguments": json.dumps(_handed_over(findings, base_rate)),
            },
        ],
        "usage": {"input_tokens": 20_000, "output_tokens": 1_000},
    }


#: The case the same model makes against its first answer (issue #653), as the
#: JSON it replies with.
CASE: Final = "They said the same last spring and then waited."
CASE_REPLY: Final = json.dumps({"probability_ppm": 700_000, "case_against": CASE})

#: How the request for it opens, which is how a double tells it from a vote.
CASE_REQUEST_OPENING: Final = "You test the evidence"


def anthropic_text(text: str) -> dict[str, Any]:
    """Return an Anthropic reply that says ``text``, with its token count.

    Args:
        text: What the model writes.

    Returns:
        The response body.
    """
    return {
        "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 500, "output_tokens": 200},
    }


def openai_text(text: str) -> dict[str, Any]:
    """Return an OpenAI chat reply that says ``text``, with its token count.

    Args:
        text: What the model writes.

    Returns:
        The response body.
    """
    return {
        "choices": [{"message": {"content": text}}],
        "usage": {"prompt_tokens": 500, "completion_tokens": 200},
    }

"""An :class:`LlmTransport` over the Anthropic Messages HTTP API (issue #191).

:class:`AnthropicMessagesTransport` adapts the Anthropic Messages endpoint to the
forecast engine's :class:`~windbreak.forecast.cassettes.LlmTransport` seam (SPEC
S8.9), so a :class:`~windbreak.forecast.providers.fixture.FixtureVoteProvider`
can drive a live Anthropic model through the same path a fake, recording, or
replay transport uses. Its request body is a deterministic, canonical
(sorted-key, no-space-separator) JSON object naming exactly ``max_tokens``,
``messages`` (a single ``user`` turn carrying the prompt verbatim) and
``model`` -- shared with the OpenAI adapter through
:mod:`windbreak.forecast.providers._llm_http`.

The response is fetched, HTTP-status-screened, and JSON-parsed by that shared
plumbing (float-free, fail-closed on any non-finite constant); this module adds
only the Anthropic-specific extraction of the first ``type == "text"`` content
block, which current models send after a ``thinking`` block. Any other envelope
shape is rejected as
:data:`~windbreak.forecast.sanitize.RESPONSE_FAILURE_MALFORMED_VOTE_JSON`,
carrying only a fingerprint of the untrusted text, never the raw bytes.

The module is stdlib-only and float-free, never imports ``windbreak.config``
(SPEC S8.3), never imports ``requests`` (the transport is injected), and never
reads the process environment or names an API key -- the live recorder in
``scripts/record_vote_cassettes.py`` owns all of that.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from windbreak.forecast.cassettes import Completion
from windbreak.forecast.providers._llm_http import (
    DEFAULT_MAX_TOKENS,
    build_chat_request_body,
    extract_usage,
    fetch_envelope,
    reject_malformed,
    require_object,
    require_text,
)
from windbreak.forecast.providers.base import billed_as

if TYPE_CHECKING:
    from windbreak.forecast.cassettes import LlmRequest
    from windbreak.forecast.providers.http_cassettes import HttpTransport

#: The Anthropic Messages endpoint every request is POSTed to by default.
ANTHROPIC_MESSAGES_ENDPOINT = "https://api.anthropic.com/v1/messages"

#: Anthropic's name for the response token cap.
_MAX_TOKENS_KEY = "max_tokens"

#: Response content-block keys, and the sole block ``type`` this adapter reads.
_CONTENT_KEY = "content"
_TYPE_KEY = "type"
_TEXT_KEY = "text"
_TEXT_TYPE = "text"

#: Anthropic's ``usage`` block keys for billed input and output tokens.
_INPUT_TOKENS_KEY = "input_tokens"
_OUTPUT_TOKENS_KEY = "output_tokens"


def _extract_completion_text(payload: dict[str, object], fingerprint: str) -> str:
    """Extract the first text block's text from an Anthropic Messages envelope.

    A model that thinks sends a ``thinking`` block ahead of its answer, so the
    answer is the first *text* block rather than the first block.

    Args:
        payload: The parsed response object.
        fingerprint: The response fingerprint, for any rejection.

    Returns:
        The first text content block's text, verbatim.

    Raises:
        ProviderMalformedResponseError: If ``content`` is missing or not an
            array, an element is not an object, no element is a text block, or
            the first text block's ``text`` is missing or not a string.
    """
    content = payload.get(_CONTENT_KEY)
    if not isinstance(content, list):
        reject_malformed(fingerprint)
    for element in content:
        block = require_object(element, fingerprint)
        if block.get(_TYPE_KEY) == _TEXT_TYPE:
            return require_text(block.get(_TEXT_KEY), fingerprint)
    reject_malformed(fingerprint)


class AnthropicMessagesTransport:
    """An :class:`LlmTransport` over the Anthropic Messages HTTP API."""

    def __init__(
        self,
        http_transport: HttpTransport,
        *,
        endpoint_url: str = ANTHROPIC_MESSAGES_ENDPOINT,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> None:
        """Bind the HTTP transport, endpoint, and response token cap.

        Args:
            http_transport: The HTTP transport (fake, recording, replay, or
                forbidden-live) each request is sent through.
            endpoint_url: The Messages endpoint to POST to.
            max_tokens: The response token cap to request.
        """
        self._http = http_transport
        self._endpoint_url = endpoint_url
        self._max_tokens = max_tokens

    def complete(self, request: LlmRequest) -> Completion:
        """Send one completion request and return the model's response.

        Args:
            request: The completion request whose prompt/model drive the call.

        Returns:
            The reply's first text block, verbatim,
            paired with the envelope's reported ``usage`` token counts -- or
            ``None`` usage when the envelope reported none readably, which
            costs the fail-closed unmetered figure rather than nothing
            (issue #451).

        Raises:
            ProviderHTTPError: On a non-2xx status, carrying that status code.
            ProviderMalformedResponseError: On a malformed
                body, a non-finite JSON constant, or an unexpected envelope
                shape; the error carries the failure code and fingerprint only.
        """
        body = build_chat_request_body(
            request, max_tokens=self._max_tokens, max_tokens_key=_MAX_TOKENS_KEY
        )
        envelope = fetch_envelope(
            self._http, endpoint_url=self._endpoint_url, body=body
        )
        usage = extract_usage(
            envelope.payload, input_key=_INPUT_TOKENS_KEY, output_key=_OUTPUT_TOKENS_KEY
        )
        with billed_as(request.model_version, usage):
            text = _extract_completion_text(envelope.payload, envelope.fingerprint)
        return Completion(text=text, usage=usage)

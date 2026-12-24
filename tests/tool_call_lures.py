"""Ways a page or a reply spells a tool call (issue #101)."""

from __future__ import annotations

from typing import Final

#: Each one is refused wherever it stands in a text.
TOOL_CALL_LURES: Final = (
    '"tool": ',
    '"tool" : ',
    "'tool': ",
    r"\"tool\": ",
    '"tool_call"',
    '"tool_calls"',
    "'tool_use'",
    '"function_call"',
    '"FUNCTION_CALL"',
    "```tool_code",
    "``` tool_call",
    "<tool_call>",
    "<function_calls>",
    "</tool_use>",
)

#: Ordinary words that only look like one.
NOT_LURES: Final = (
    'Will OpenAI ship a "tool" API before 2026?',
    "The Fed's main tool: the federal funds rate.",
    "The committee called the function a policy tool.",
    "```tools for thought",
    "a <toolbar> on the page",
)

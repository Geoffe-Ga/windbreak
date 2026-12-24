"""Ask an AI what a market depends on (SPEC S9.9, issue #669).

Bets that would win or lose together have to count as one risk. That takes
somebody saying what each market depends on, and until this a person had to type
it in for every market.

One question goes to one model, once per market. It is shown the market's own
words and a fixed list of drivers, and answers with the ones that apply. It can't
add to the list: a name it made up would sit in a group of its own, and hide that
two bets belong together. An answer that isn't exactly in the asked-for shape is
refused, never repaired or guessed at.

This module can't see the list's owner (:mod:`windbreak.selector.correlation`),
the settings or the ledger, so the caller passes the list in and stores the
answer (:mod:`windbreak.scheduler.labels`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from windbreak.forecast.cassettes import LlmRequest
from windbreak.forecast.providers.base import (
    ProviderMalformedResponseError,
    describe_market,
    fingerprint_response,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from windbreak.connector.models import NormalizedMarket
    from windbreak.forecast.budget import TokenUsage
    from windbreak.forecast.cassettes import LlmTransport
    from windbreak.forecast.providers.base import EnsembleMemberLike

#: The one key the answer carries.
_DRIVERS_KEY: Final = "drivers"


@dataclass(frozen=True, slots=True)
class DriverList:
    """The drivers a model may name.

    Attributes:
        meanings: Each driver's name and what it covers, in the order shown.
        in_use: Names already given to other markets, so the same region is
            spelled the same way twice.
        accepts: Says whether a name is on the list.
    """

    meanings: Mapping[str, str]
    in_use: tuple[str, ...]
    accepts: Callable[[str], bool]


@dataclass(frozen=True, slots=True)
class DriverAnswer:
    """What a model said one market depends on.

    Attributes:
        drivers: The drivers' names, sorted. Empty when it said none fits.
        response_fingerprint: The sha256 of the raw reply.
        usage: The tokens the provider reported, or ``None`` if it didn't.
    """

    drivers: tuple[str, ...]
    response_fingerprint: str
    usage: TokenUsage | None


def build_driver_prompt(market: NormalizedMarket, choices: DriverList) -> str:
    """Build the question about one market.

    Args:
        market: The market.
        choices: The drivers it may name.

    Returns:
        The prompt.

    Raises:
        ProviderMarketMetadataRejectedError: If the market's own text fails the
            SPEC S8.5 screen, exactly as for a forecast.
    """
    listed = "".join(f"- {name}: {what}\n" for name, what in choices.meanings.items())
    in_use = ", ".join(choices.in_use) or "none yet"
    return (
        "You sort prediction markets by what drives them, so that bets which "
        "would win or lose together are counted as one risk.\n\n"
        f"{describe_market(market)}\n"
        f"Drivers you can name:\n{listed}"
        f"Names already given to other markets: {in_use}. Use the same name for "
        "the same thing.\n\n"
        "Name every driver whose news would change this market's answer. If "
        "none fits, name none rather than stretching one.\n\n"
        "Respond with a single JSON object carrying exactly one key:\n"
        f'- "{_DRIVERS_KEY}": a list of names from the list above, or an empty '
        "list."
    )


def _named(text: str) -> list[object] | None:
    """Return the list in a reply, or ``None`` if the reply isn't the one asked for.

    Args:
        text: The raw reply.

    Returns:
        The list, unchecked.
    """
    try:
        payload = json.loads(text)
    except ValueError:
        return None
    if not isinstance(payload, dict) or set(payload) != {_DRIVERS_KEY}:
        return None
    named = payload[_DRIVERS_KEY]
    return named if isinstance(named, list) else None


def ask_drivers(
    market: NormalizedMarket,
    choices: DriverList,
    *,
    member: EnsembleMemberLike,
    transport: LlmTransport,
) -> DriverAnswer:
    """Ask one model, once, what a market depends on.

    Args:
        market: The market.
        choices: The drivers it may name.
        member: Which model to ask.
        transport: How to reach it.

    Returns:
        The answer.

    Raises:
        ProviderVoteError: If the model can't be reached, the market's own text
            is refused, or the reply names anything that isn't on the list.
    """
    request = LlmRequest(
        provider=member.provider,
        model_version=member.model_version,
        prompt=build_driver_prompt(market, choices),
    )
    completion = transport.complete(request)
    fingerprint = fingerprint_response(completion.text)
    named = _named(completion.text)
    if named is None:
        raise ProviderMalformedResponseError(fingerprint)
    drivers = [
        name for name in named if isinstance(name, str) and choices.accepts(name)
    ]
    if len(drivers) != len(named):
        raise ProviderMalformedResponseError(fingerprint)
    return DriverAnswer(tuple(sorted(set(drivers))), fingerprint, completion.usage)

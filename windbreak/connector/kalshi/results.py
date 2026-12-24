"""How a Kalshi market ended, read from its own listing (issue #659).

Kalshi keeps a market's result on the market itself, so this turns one raw
listing into one of three answers: it hasn't finished, it settled yes or no, or
it ended with neither. Only ``finalized`` counts as finished. A ``determined``
result can still be challenged and changed, and scoring one early would mean
taking it back later.

The third answer is Kalshi's ``scalar`` result on a yes/no market, which is what
a cancelled or undecidable question comes to: each side is paid part of the
dollar. There is no right answer in it, so nothing can be scored against it, but
a bet on it still pays out, so the split is read too (issue #664).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import TYPE_CHECKING, Any, Final

from windbreak.connector.kalshi.normalize import dollars_to_pips
from windbreak.numeric import PricePips
from windbreak.timekeeping import require_aware

if TYPE_CHECKING:
    from collections.abc import Mapping

#: Every status Kalshi documents for a market that isn't finished.
_UNFINISHED_STATUSES: Final = frozenset(
    {
        "initialized",
        "inactive",
        "active",
        "closed",
        "determined",
        "disputed",
        "amended",
    }
)

#: The one status in which the result is final and paid out.
_FINISHED_STATUS: Final = "finalized"

#: The fields that can bound when the answer could first have been known, beside
#: the closing time. Kalshi leaves either one out when it has nothing to say.
_OPTIONAL_KNOWN_BY_FIELDS: Final = ("occurrence_datetime", "settlement_ts")


#: What one YES contract paid, in dollars.
_SPLIT_FIELD: Final = "settlement_value_dollars"


class MarketEnding(Enum):
    """What a market has come to so far."""

    #: It hasn't finished, or its result can still change.
    STILL_OPEN = "still_open"
    #: It settled yes.
    YES = "yes"
    #: It settled no.
    NO = "no"
    #: It finished with neither a yes nor a no.
    VOIDED = "voided"


#: What each of Kalshi's result tokens means once a market is finished. An empty
#: one means Kalshi hasn't said yet, so the market is asked about again later.
_ENDING_BY_RESULT: Final[Mapping[str, MarketEnding]] = {
    "yes": MarketEnding.YES,
    "no": MarketEnding.NO,
    "scalar": MarketEnding.VOIDED,
    "": MarketEnding.STILL_OPEN,
}


@dataclass(frozen=True, slots=True)
class MarketResult:
    """How one market ended, or that it hasn't.

    Attributes:
        ticker: The market.
        ending: What it has come to.
        known_by: The earliest instant its answer could have been known, or None
            while it is still open. A forecast made at or after it isn't one.
        void_yes_pays: What each YES contract of a voided market pays, in pips
            of the dollar, with the rest going to NO. None for any other ending,
            and while Kalshi hasn't said.
    """

    ticker: str
    ending: MarketEnding
    known_by: datetime | None
    void_yes_pays: PricePips | None = None


def normalize_result(raw: Mapping[str, Any]) -> MarketResult:
    """Read one raw market's result.

    ``known_by`` is the earliest of when the event happened, when trading closed
    and when the market settled. Settling comes last, sometimes by days, and
    using it alone would score forecasts made after the news was out.

    Args:
        raw: The raw market, as ``/markets`` or ``/historical/markets`` lists it.

    Returns:
        The market's result.

    Raises:
        KeyError: If the market names no ticker, status, result or closing time.
        TypeError: If a void's split isn't a string.
        ValueError: If its status or result isn't one Kalshi documents, or a
            time or a void's split can't be read. An unknown word is never taken
            for an answer.
    """
    ticker, status = raw["ticker"], raw["status"]
    if status in _UNFINISHED_STATUSES:
        return MarketResult(ticker, MarketEnding.STILL_OPEN, None)
    if status != _FINISHED_STATUS:
        raise ValueError(f"unknown Kalshi market status: {status!r}")
    ending = _ENDING_BY_RESULT.get(raw["result"])
    if ending is None:
        raise ValueError(f"unknown Kalshi market result: {raw['result']!r}")
    if ending is MarketEnding.STILL_OPEN:
        return MarketResult(ticker, ending, None)
    split = raw.get(_SPLIT_FIELD) if ending is MarketEnding.VOIDED else None
    pays = None if split is None else PricePips(dollars_to_pips(split, _SPLIT_FIELD))
    return MarketResult(ticker, ending, _known_by(raw), pays)


def _known_by(raw: Mapping[str, Any]) -> datetime:
    """Return the earliest instant a finished market's answer could be known.

    Args:
        raw: The raw market.

    Returns:
        The earliest of the instants it states.

    Raises:
        KeyError: If it states no closing time, which every market has.
        ValueError: If a stated time can't be read.
    """
    fields = ["close_time", *filter(raw.get, _OPTIONAL_KNOWN_BY_FIELDS)]
    return min(_instant(raw[field], field) for field in fields)


def _instant(value: str, field: str) -> datetime:
    """Parse one stated time.

    Args:
        value: An ISO-8601 instant with a UTC offset.
        field: The field it came from, named in the error.

    Returns:
        The instant, in UTC.

    Raises:
        ValueError: If it isn't ISO-8601, or states no offset.
    """
    moment = datetime.fromisoformat(value)
    require_aware(moment, field)
    return moment.astimezone(UTC)

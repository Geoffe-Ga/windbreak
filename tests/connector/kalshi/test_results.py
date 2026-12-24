"""How a Kalshi market ended, read from its listing (issue #659)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from tests.kalshi_catalog import current_payload
from windbreak.connector.kalshi.results import (
    MarketEnding,
    MarketResult,
    normalize_result,
)
from windbreak.connector.live import build_kalshi_result_reader
from windbreak.connector.resilience import MaintenanceHaltError
from windbreak.net.allowlist import OutboundAllowlist
from windbreak.numeric import PricePips

if TYPE_CHECKING:
    from collections.abc import Mapping

    from windbreak.connector.live import ResultReader
    from windbreak.connector.snapshot import InMemoryEventLedgerWriter

_RECORDED: dict[str, dict[str, Any]] = {
    raw["ticker"]: raw for raw in current_payload("results")["markets"]
}


class _Reply:
    """A minimal ``requests``-shaped success."""

    status_code = 200

    def __init__(self, payload: Any) -> None:
        """Store the body.

        Args:
            payload: The JSON body.
        """
        self.headers: dict[str, str] = {}
        self._payload = payload

    def json(self) -> Any:
        """Return the body."""
        return self._payload


class _Venue:
    """Answers by name from a current listing and an archive, a page at a time."""

    def __init__(
        self,
        current: list[dict[str, Any]],
        archived: list[dict[str, Any]] | None = None,
    ) -> None:
        """Set what each listing holds.

        Args:
            current: The raw markets ``/markets`` lists.
            archived: The raw markets ``/historical/markets`` lists.
        """
        self.listings = {"markets": current, "historical/markets": archived or []}
        self.trading = True
        self.per_page = 2
        self.asked: list[tuple[str, tuple[str, ...]]] = []

    def get(
        self, url: str, *, params: Mapping[str, str] | None, timeout: int
    ) -> _Reply:
        """Answer one read.

        Args:
            url: The request URL.
            params: The query parameters.
            timeout: Ignored.

        Returns:
            The reply.
        """
        path = url.split("/trade-api/v2/")[1]
        if path == "exchange/status":
            return _Reply({"exchange_active": True, "trading_active": self.trading})
        query = dict(params or {})
        named = tuple(query["tickers"].split(","))
        assert set(query) <= {"tickers", "cursor"}
        start = int(query.get("cursor", "0"))
        if start == 0:
            self.asked.append((path, named))
        found = [raw for raw in self.listings[path] if raw["ticker"] in named]
        end = start + self.per_page
        cursor = str(end) if end < len(found) else ""
        return _Reply({"markets": found[start:end], "cursor": cursor})


def _reader(venue: _Venue, ledger: InMemoryEventLedgerWriter) -> ResultReader:
    """Build the real reader over a fake venue."""
    return build_kalshi_result_reader(
        environment="production",
        allowlist=OutboundAllowlist(frozenset({"api.elections.kalshi.com"})),
        ledger_writer=ledger,
        session=venue,
    )


def _raw(ticker: str, **changes: Any) -> dict[str, Any]:
    """Return the recorded settled market with a few fields changed."""
    return {**_RECORDED["KXRAIN-27JAN04"], "ticker": ticker, **changes}


@pytest.mark.parametrize(
    ("ticker", "ending", "known_by", "split"),
    [
        # Trading closed before Kalshi paid out.
        (
            "KXRAIN-27JAN04",
            MarketEnding.YES,
            datetime(2027, 1, 5, 4, 59, tzinfo=UTC),
            None,
        ),
        # The event happened before trading closed.
        ("KXSNOW-27JAN04", MarketEnding.NO, datetime(2027, 1, 4, 18, tzinfo=UTC), None),
        # Neither side won, so the dollar is split.
        (
            "KXDEBATE-27JAN04",
            MarketEnding.VOIDED,
            datetime(2027, 1, 5, 2, tzinfo=UTC),
            PricePips(4_700),
        ),
        # A result is showing, and it can still be challenged.
        ("KXCPI-27JAN", MarketEnding.STILL_OPEN, None, None),
    ],
)
def test_each_recorded_ending_is_read(
    ticker: str,
    ending: MarketEnding,
    known_by: datetime | None,
    split: PricePips | None,
) -> None:
    """Yes, no, neither and not yet, with the earliest the answer was knowable."""
    expected = MarketResult(ticker, ending, known_by, split)

    assert normalize_result(_RECORDED[ticker]) == expected


def test_a_void_with_no_stated_split_still_counts_as_one() -> None:
    """The market has ended either way; only the payout has to wait."""
    raw = {**_RECORDED["KXDEBATE-27JAN04"], "settlement_value_dollars": None}

    result = normalize_result(raw)

    assert (result.ending, result.void_yes_pays) == (MarketEnding.VOIDED, None)


@pytest.mark.parametrize(
    "status",
    [
        "initialized",
        "inactive",
        "active",
        "closed",
        "determined",
        "disputed",
        "amended",
    ],
)
def test_a_result_that_can_still_change_is_not_a_result(status: str) -> None:
    """Only a finalized market has ended, whatever its result field shows."""
    result = normalize_result(_raw("A", status=status))

    assert result.ending is MarketEnding.STILL_OPEN


def test_a_finished_market_with_no_stated_result_is_asked_about_again() -> None:
    """An empty result says nothing yet, so it isn't taken for "no answer"."""
    result = normalize_result(_raw("A", result=""))

    assert result == MarketResult("A", MarketEnding.STILL_OPEN, None)


def test_settling_first_bounds_when_the_answer_was_known() -> None:
    """A market can settle before the closing time it still lists."""
    result = normalize_result(_raw("A", settlement_ts="2027-01-03T12:00:00-05:00"))

    assert result.known_by == datetime(2027, 1, 3, 17, tzinfo=UTC)


@pytest.mark.parametrize(
    ("changes", "named"),
    [
        ({"status": "settled-ish"}, "settled-ish"),
        ({"result": "maybe"}, "maybe"),
        ({"result": "scalar", "settlement_value_dollars": "half"}, "half"),
        ({"close_time": "2027-01-05T04:59:00"}, "close_time"),
        ({"settlement_ts": "yesterday"}, "yesterday"),
    ],
)
def test_a_word_or_time_kalshi_does_not_document_is_refused(
    changes: dict[str, Any], named: str
) -> None:
    """An unknown word is never taken for an answer."""
    with pytest.raises(ValueError, match=named):
        normalize_result(_raw("A", **changes))


def test_named_markets_are_read_across_pages(
    ledger: InMemoryEventLedgerWriter,
) -> None:
    """Every page of a reply counts."""
    venue = _Venue(list(_RECORDED.values()))

    results = _reader(venue, ledger)(tuple(_RECORDED))

    assert {result.ticker: result.ending for result in results} == {
        "KXRAIN-27JAN04": MarketEnding.YES,
        "KXSNOW-27JAN04": MarketEnding.NO,
        "KXDEBATE-27JAN04": MarketEnding.VOIDED,
        "KXCPI-27JAN": MarketEnding.STILL_OPEN,
    }
    assert venue.asked == [("markets", tuple(sorted(_RECORDED)))]


def test_a_market_that_left_the_listing_is_found_in_the_archive(
    ledger: InMemoryEventLedgerWriter,
) -> None:
    """Kalshi moves old settled markets, and only the missing are asked for there."""
    venue = _Venue([_raw("NEW")], [_raw("OLD", result="no"), _raw("NEW", result="no")])

    results = _reader(venue, ledger)(("NEW", "OLD", "GONE"))

    assert [(result.ticker, result.ending) for result in results] == [
        ("NEW", MarketEnding.YES),
        ("OLD", MarketEnding.NO),
    ]
    assert venue.asked[1] == ("historical/markets", ("GONE", "OLD"))


def test_a_long_list_is_asked_about_in_parts(
    ledger: InMemoryEventLedgerWriter,
) -> None:
    """The names travel in the address, so no request carries too many."""
    tickers = tuple(f"M{number:03}" for number in range(51))
    venue = _Venue([_raw(ticker) for ticker in tickers])
    venue.per_page = 100

    results = _reader(venue, ledger)(tickers)

    assert [result.ticker for result in results] == list(tickers)
    assert [len(named) for _, named in venue.asked] == [50, 1]


def test_one_unreadable_market_does_not_hide_the_rest(
    ledger: InMemoryEventLedgerWriter,
) -> None:
    """It is left out and recorded, never guessed at."""
    venue = _Venue([_raw("BAD", result="maybe"), _raw("GOOD")])

    results = _reader(venue, ledger)(("BAD", "GOOD"))

    assert [result.ticker for result in results] == ["GOOD"]
    (event,) = ledger.events_by_type("MARKET_MALFORMED")
    assert event.payload["ticker"] == "BAD"


def test_nothing_is_asked_when_there_is_nothing_to_ask(
    ledger: InMemoryEventLedgerWriter,
) -> None:
    """With no tickers, Kalshi would answer with its whole catalog."""
    venue = _Venue([_raw("A")])

    assert _reader(venue, ledger)(()) == ()
    assert venue.asked == []


def test_a_closed_exchange_is_not_read(ledger: InMemoryEventLedgerWriter) -> None:
    """The same halt every other read makes."""
    venue = _Venue([_raw("A")])
    venue.trading = False

    with pytest.raises(MaintenanceHaltError):
        _reader(venue, ledger)(("A",))
    assert venue.asked == []

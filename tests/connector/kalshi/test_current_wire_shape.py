"""The connector reads the payloads Kalshi serves today (issue #648).

Kalshi stopped sending whole-cent prices and whole-contract counts in March
2026. A market now carries ``volume_24h_fp`` and ``price_ranges`` in place of
``volume_24h`` and ``tick_size``, its category lives on the event, and the book
arrives as ``orderbook_fp`` holding decimal strings. The older fixtures beside
these predate that, so a connector that only read them would halt on the first
real market it met.

The fixtures under ``current/`` are written from Kalshi's published API
reference, field for field, not captured from the live API: CI is offline and no
session here can reach the venue. The numbers in them are made up.
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from windbreak.connector.interface import UnknownMarketError
from windbreak.connector.kalshi.adapter import DEFAULT_STATUS_TTL, KalshiConnector
from windbreak.connector.kalshi.client import KalshiClient
from windbreak.connector.kalshi.normalize import (
    MARKET_MALFORMED_EVENT,
    normalize_market,
    normalize_order_book,
)
from windbreak.connector.snapshot import InMemoryEventLedgerWriter
from windbreak.connector.validation import SchemaAnomalyHaltError
from windbreak.forecast.providers.base import build_vote_prompt
from windbreak.forecast.records import BaselineQuoteSnapshot
from windbreak.net.allowlist import OutboundAllowlist

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

_CURRENT_DIR = (
    Path(__file__).resolve().parents[2] / "fixtures" / "exchange" / "kalshi" / "current"
)
_TICKER = "KXFEDCUT-27MAR"
_EVENT_TICKER = "KXFEDCUT-27"
_NOW = datetime(2026, 12, 23, 15, 0, tzinfo=UTC)


def _read(name: str) -> Any:
    """Parse one current-shape fixture.

    Args:
        name: The fixture's file name.

    Returns:
        The parsed JSON.
    """
    return json.loads((_CURRENT_DIR / name).read_text(encoding="utf-8"))


class _Response:
    """A minimal 200 response over one payload."""

    def __init__(self, payload: Any) -> None:
        """Store the payload to serve.

        Args:
            payload: The parsed body.
        """
        self.status_code = 200
        self.headers: dict[str, str] = {}
        self._payload = payload

    def json(self) -> Any:
        """Return the payload."""
        return self._payload


class _CurrentSession:
    """Serves the current-shape fixtures and honours the ``tickers`` filter."""

    def __init__(self) -> None:
        """Load every fixture so a test may edit its own copy."""
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.markets = _read("markets.json")
        self.events = _read("events.json")
        self.book = _read("orderbook.json")
        self.status = _read("exchange_status.json")

    def get(
        self, url: str, *, params: Mapping[str, str] | None, timeout: int
    ) -> _Response:
        """Serve the route ``url`` names.

        Args:
            url: The request URL.
            params: The query parameters.
            timeout: Ignored.

        Returns:
            The scripted response.
        """
        del timeout
        query = dict(params or {})
        self.calls.append((url.rsplit("/v2/", 1)[-1], query))
        if url.endswith("/exchange/status"):
            return _Response(self.status)
        if url.endswith("/orderbook"):
            return _Response(self.book)
        if url.endswith("/events"):
            events = self._filtered(self.events, "events", "event_ticker", query)
            return _Response(events)
        return _Response(self._filtered(self.markets, "markets", "ticker", query))

    @staticmethod
    def _filtered(page: Any, key: str, id_field: str, query: dict[str, str]) -> Any:
        """Apply the venue's comma-separated ``tickers`` filter to one page.

        Args:
            page: The unfiltered page.
            key: The page's list key.
            id_field: The field the filter compares.
            query: The request's query parameters.

        Returns:
            The filtered page.
        """
        if "tickers" not in query:
            return page
        wanted = query["tickers"].split(",")
        return {**page, key: [item for item in page[key] if item[id_field] in wanted]}


@pytest.fixture
def session() -> _CurrentSession:
    """Provide a fresh current-shape session."""
    return _CurrentSession()


@pytest.fixture
def connector(session: _CurrentSession) -> KalshiConnector:
    """Provide a connector over the current-shape session."""
    return _connector(session, InMemoryEventLedgerWriter())


def _connector(
    session: _CurrentSession,
    writer: InMemoryEventLedgerWriter,
    *,
    clock: Callable[[], datetime] = lambda: _NOW,
) -> KalshiConnector:
    """Return a connector over one session.

    Args:
        session: The replies to serve.
        writer: Where its events go.
        clock: What it takes for now.

    Returns:
        The connector.
    """
    client = KalshiClient(
        "https://kalshi.test/v2",
        session=session,
        allowlist=OutboundAllowlist(frozenset({"kalshi.test"})),
    )
    return KalshiConnector(client, writer, clock=clock)


def _raw_market(**overrides: object) -> dict[str, Any]:
    """Return the fixture market with some fields replaced.

    Args:
        **overrides: The fields to replace.

    Returns:
        The raw market.
    """
    market: dict[str, Any] = copy.deepcopy(_read("markets.json")["markets"][0])
    market.update(overrides)
    return market


def _raw_event() -> dict[str, Any]:
    """Return the fixture market's parent event."""
    event: dict[str, Any] = _read("events.json")["events"][0]
    return event


def test_a_market_in_todays_shape_reads_end_to_end(connector: KalshiConnector) -> None:
    """Every field the bot uses survives, with money exact to the micro."""
    market = connector.get_market(_TICKER)

    assert market.ticker == _TICKER
    assert market.title == "Will the Fed cut rates in March?"
    assert market.category == "Economics"
    assert market.volume_24h_micros == 1_234_500_000
    assert market.close_time == datetime(2027, 3, 17, 18, 0, tzinfo=UTC)
    assert market.expected_resolution_time == datetime(2027, 3, 18, 14, 0, tzinfo=UTC)
    assert market.mutually_exclusive_group_id == _EVENT_TICKER


def test_a_book_in_todays_shape_reads_best_first_in_exact_units(
    connector: KalshiConnector,
) -> None:
    """A 45c bid on "no" is a 55c offer on "yes", and half contracts survive."""
    book = connector.get_order_book(_TICKER)

    assert [level.price.value for level in book.yes_bids] == [5_400, 5_300, 500]
    assert [level.price.value for level in book.yes_asks] == [5_500, 5_600, 9_900]
    assert book.yes_asks[0].quantity.value == 4_050


def test_a_tenth_of_a_cent_price_is_exact() -> None:
    """Prices below a whole cent are real on Kalshi and must not round."""
    raw = {"orderbook_fp": {"yes_dollars": [["0.0125", "1.00"]], "no_dollars": []}}

    book = normalize_order_book(_TICKER, raw, _NOW)

    assert book.yes_bids[0].price.value == 125


@pytest.mark.parametrize("price", ["0.00005", "abc", "NaN", 0.45, True, None])
def test_a_price_that_is_not_exact_is_refused_not_rounded(price: object) -> None:
    """A price finer than the unit, or no number at all, fails loudly."""
    raw = {"orderbook_fp": {"yes_dollars": [[price, "1.00"]], "no_dollars": []}}

    with pytest.raises((TypeError, ValueError)):
        normalize_order_book(_TICKER, raw, _NOW)


def test_the_price_step_is_the_coarsest_the_market_uses() -> None:
    """A step that is valid everywhere on the grid is the only safe single step."""
    market = normalize_market(_raw_market(), _raw_event())

    assert market.price_tick_pips == 100


def test_a_market_without_a_title_uses_its_events_wording() -> None:
    """Kalshi marks the market title deprecated, so its absence is not fatal."""
    raw = _raw_market()
    del raw["title"]

    market = normalize_market(raw, _raw_event())

    assert market.title == "Fed rate cuts: Cut in March"


def test_a_market_with_no_category_anywhere_is_refused() -> None:
    """An unknown category can't be checked against the blocklist."""
    event = _raw_event()
    del event["category"]

    with pytest.raises(KeyError):
        normalize_market(_raw_market(), event)


def test_an_unknown_new_field_still_halts(
    connector: KalshiConnector, session: _CurrentSession
) -> None:
    """Accepting today's fields doesn't mean accepting any field."""
    session.markets["markets"][0]["surprise_fee_dollars"] = "0.0100"

    with pytest.raises(SchemaAnomalyHaltError):
        connector.get_market(_TICKER)


def test_reading_one_market_asks_for_one_market(
    connector: KalshiConnector, session: _CurrentSession
) -> None:
    """The catalog holds more markets than a page walk may follow, so ask by name.

    Reading the book right after must not walk the catalog either: the product
    type was just read.
    """
    connector.get_market(_TICKER)
    connector.get_order_book(_TICKER)

    catalog = [call for call in session.calls if call[0] in {"markets", "events"}]
    assert catalog == [
        ("markets", {"tickers": _TICKER}),
        ("events", {"tickers": _EVENT_TICKER}),
    ]


def test_a_market_read_by_name_does_not_hide_the_others(
    connector: KalshiConnector, session: _CurrentSession
) -> None:
    """One market's verdict must never read as "every other market is absent"."""
    other = _raw_market(ticker="KXFEDCUT-27JUN")
    session.markets["markets"].append(other)

    connector.get_market(_TICKER)

    assert connector.get_order_book("KXFEDCUT-27JUN").ticker == "KXFEDCUT-27JUN"


def test_an_unknown_ticker_is_refused_by_name(connector: KalshiConnector) -> None:
    """An empty filtered page means the venue doesn't offer the market."""
    with pytest.raises(UnknownMarketError):
        connector.get_market("NOPE")


def test_a_non_binary_market_read_by_name_never_reaches_its_book(
    connector: KalshiConnector, session: _CurrentSession
) -> None:
    """The product gate holds on the by-name path too."""
    session.markets["markets"][0]["market_type"] = "scalar"

    with pytest.raises(UnknownMarketError):
        connector.get_market(_TICKER)
    with pytest.raises(UnknownMarketError):
        connector.get_order_book(_TICKER)

    assert not any(path.endswith("/orderbook") for path, _ in session.calls)


@pytest.mark.parametrize("blank", ["", "  ", None])
def test_a_blank_category_on_the_market_yields_to_the_events(blank: str | None) -> None:
    """A blank must not hide what the event says (issue #698)."""
    market = {**_read("markets.json")["markets"][0], "category": blank}
    event = {**_read("events.json")["events"][0], "category": "Sports"}

    assert normalize_market(market, event).category == "Sports"


@pytest.mark.parametrize("blank", ["", "  ", None])
def test_a_blank_category_everywhere_is_refused(blank: str | None) -> None:
    """An unknown category can't be checked against the blocklist."""
    market = _read("markets.json")["markets"][0]
    event = {**_read("events.json")["events"][0], "category": blank}

    with pytest.raises(KeyError, match="category"):
        normalize_market(market, event)


def test_the_whole_question_reaches_the_prompt_word_for_word() -> None:
    """Issue #650: both sets of rules, the event, the "yes" wording and the dates."""
    raw = _read("markets.json")["markets"][0]
    event = _read("events.json")["events"][0]
    market = normalize_market(raw, event)
    asked = BaselineQuoteSnapshot(snapshot_id="s", price_pips=5_500, fetched_at=_NOW)

    lines = build_vote_prompt(market, asked, 0)

    assert raw["rules_secondary"].count("\n\n") == 1
    assert f"{raw['rules_primary']}\n\n{raw['rules_secondary']}\n" in lines
    assert "\nQuestion: Will the Fed cut rates in March?\n" in lines
    assert "\nEvent: Fed rate cuts\n" in lines
    assert "\nYES means: Cut in March\n" in lines
    assert "\nToday's date: 2026-12-23\n" in lines
    assert "\nMarket closes at: 2027-03-17T18:00:00+00:00\n" in lines


@pytest.mark.parametrize("blank", ["", "  \n", None])
def test_without_secondary_rules_the_criteria_are_the_primary_ones(
    blank: str | None,
) -> None:
    """No separator is left dangling, whichever way Kalshi says there are none."""
    raw = _read("markets.json")["markets"][0]
    raw["rules_secondary"] = blank

    market = normalize_market(raw, _read("events.json")["events"][0])

    assert market.resolution_criteria == raw["rules_primary"]


def test_secondary_rules_that_are_not_text_refuse_the_market() -> None:
    """Dropping them would ask the AI half the question without saying so."""
    raw = _read("markets.json")["markets"][0]
    raw["rules_secondary"] = {"text": "The fine print."}

    with pytest.raises(TypeError, match="rules_secondary"):
        normalize_market(raw, _read("events.json")["events"][0])


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"orderbook_fp": None},
        {"orderbook": None},
        {"orderbook_fp": []},
        {"orderbook": "empty"},
        {"orderbook_fp": {"yes_dollars": "0.4500", "no_dollars": []}},
        {"orderbook_fp": {"yes_dollars": {}, "no_dollars": []}},
        {"orderbook_fp": {"yes_dollars": ["0.4500"], "no_dollars": []}},
        {"orderbook_fp": {"yes_dollars": [["0.4500"]], "no_dollars": []}},
        {"orderbook": {"yes": [[45, 100, 7]], "no": []}},
    ],
)
def test_a_book_that_is_missing_or_misshapen_is_not_an_empty_one(raw: Any) -> None:
    """Read as empty, it would say the market has no price (issue #699)."""
    with pytest.raises((TypeError, ValueError), match="book"):
        normalize_order_book(_TICKER, raw, _NOW)


@pytest.mark.parametrize(
    "raw",
    [
        {"orderbook_fp": {"yes_dollars": [], "no_dollars": []}},
        {"orderbook_fp": {"yes_dollars": None, "no_dollars": None}},
        {"orderbook": {}},
    ],
)
def test_a_truly_empty_book_still_reads_as_empty(raw: Any) -> None:
    """Nobody waiting on either side is a real answer."""
    book = normalize_order_book(_TICKER, raw, _NOW)

    assert (book.yes_bids, book.yes_asks) == ((), ())


@pytest.mark.parametrize("side", ["yes", "no"])
@pytest.mark.parametrize(
    ("dollars", "contracts"),
    [
        ("1.2500", "5.00"),
        ("1.0100", "5.00"),
        ("-0.0100", "5.00"),
        ("0.4500", "-5.00"),
        ("0.4500", "0.00"),
    ],
)
def test_a_price_or_count_that_cannot_be_is_refused(
    side: str, dollars: str, contracts: str
) -> None:
    """In both shapes, on both sides (issue #699)."""
    current = {"yes_dollars": [], "no_dollars": []}
    older: dict[str, Any] = {"yes": [], "no": []}
    cents = int(dollars.replace(".", "")) // 100
    raw_books: tuple[dict[str, Any], ...] = (
        {"orderbook_fp": {**current, f"{side}_dollars": [[dollars, contracts]]}},
        {
            "orderbook": {
                **older,
                side: [[cents, int(contracts.partition(".")[0])]],
            }
        },
    )
    for raw in raw_books:
        with pytest.raises(ValueError, match="book"):
            normalize_order_book(_TICKER, raw, _NOW)


@pytest.mark.parametrize("dollars", ["0.0000", "1.0000"])
def test_the_ends_of_the_price_range_are_still_prices(dollars: str) -> None:
    """Zero and one dollar are inside the range."""
    raw = {"orderbook_fp": {"yes_dollars": [[dollars, "1.00"]], "no_dollars": []}}

    assert len(normalize_order_book(_TICKER, raw, _NOW).yes_bids) == 1


def test_a_book_that_cannot_be_right_stops_the_read_and_is_recorded(
    session: _CurrentSession,
) -> None:
    """The caller hears "no such market", as for a malformed listing."""
    writer = InMemoryEventLedgerWriter()
    connector = _connector(session, writer)
    session.book = {"orderbook_fp": None}

    with pytest.raises(UnknownMarketError):
        connector.get_order_book(_TICKER)

    [event] = writer.events_by_type(MARKET_MALFORMED_EVENT)
    assert event.payload["ticker"] == _TICKER
    assert "book" in str(event.payload["reason"])


@pytest.mark.parametrize("override", ["fee_type_override", "fee_multiplier_override"])
def test_an_event_with_its_own_fees_refuses_its_markets(override: str) -> None:
    """The fee sums use the series' schedule, so they'd be wrong (issue #699)."""
    event = {**_raw_event(), override: "2.0"}

    with pytest.raises(ValueError, match=override):
        normalize_market(_raw_market(), event)


@pytest.mark.parametrize("notional", ["0.0100", "10.0000", 1])
def test_a_contract_that_is_not_worth_a_dollar_is_refused(notional: object) -> None:
    """Every sum in the program says a contract pays a dollar (issue #699)."""
    raw = _raw_market(notional_value_dollars=notional)

    with pytest.raises((TypeError, ValueError), match="notional_value_dollars"):
        normalize_market(raw, _raw_event())


def _shard(
    index: int, *, exchange: bool = True, trading: bool = True
) -> dict[str, Any]:
    """Return the status of one of Kalshi's exchanges."""
    return {
        "exchange_index": index,
        "exchange_active": exchange,
        "trading_active": trading,
    }


@pytest.mark.parametrize(
    "stopped", [_shard(0, exchange=False), _shard(0, trading=False)]
)
def test_a_market_on_a_stopped_exchange_is_not_offered(
    connector: KalshiConnector, session: _CurrentSession, stopped: dict[str, Any]
) -> None:
    """Kalshi can stop one of its exchanges while the rest go on (issue #699)."""
    session.status["exchange_index_statuses"] = [stopped, _shard(1)]
    running = _raw_market(ticker="KXFEDCUT-27JUN", exchange_index=1)
    session.markets["markets"].append(running)

    assert [market.ticker for market in connector.list_markets()] == ["KXFEDCUT-27JUN"]
    for read in (connector.get_market, connector.get_order_book):
        with pytest.raises(UnknownMarketError):
            read(_TICKER)
        assert read("KXFEDCUT-27JUN").ticker == "KXFEDCUT-27JUN"


def test_a_market_that_names_no_exchange_is_not_offered_while_one_is_stopped(
    connector: KalshiConnector, session: _CurrentSession
) -> None:
    """It might be on the stopped one."""
    session.status["exchange_index_statuses"] = [_shard(0), _shard(1, trading=False)]
    connector.get_market(_TICKER)
    del session.markets["markets"][0]["exchange_index"]

    with pytest.raises(UnknownMarketError):
        connector.get_market(_TICKER)


def test_an_exchange_that_stops_between_reads_closes_its_books(
    session: _CurrentSession,
) -> None:
    """The remembered market type must not outlive the exchange being open."""
    now = [_NOW]
    connector = _connector(session, InMemoryEventLedgerWriter(), clock=lambda: now[0])
    connector.get_order_book(_TICKER)
    session.status["exchange_index_statuses"] = [_shard(0, trading=False)]
    now[0] += DEFAULT_STATUS_TTL

    with pytest.raises(UnknownMarketError):
        connector.get_order_book(_TICKER)

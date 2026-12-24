"""The :class:`KalshiConnector` adapter over Kalshi's public read-only surface.

:class:`KalshiConnector` implements the SPEC S7.2
:class:`~windbreak.connector.interface.MarketConnector` protocol against a
:class:`~windbreak.connector.kalshi.client.KalshiClient`. It exposes only the
public, read-only market-data methods this issue delivers -- ``list_markets``,
``get_market``, ``get_order_book``, ``get_exchange_status``, and
``get_exchange_time`` -- normalizing each raw payload through
:mod:`windbreak.connector.kalshi.normalize`. ``list_markets`` applies the binary
allowlist and ledgers one ``PRODUCT_REFUSED`` event per refused product through
an injected :class:`~windbreak.connector.snapshot.EventLedgerWriter`, isolating a
broken writer so one bad record never aborts a run.

``get_order_book`` gates on the market's product type before it will contact
``/orderbook``, but the ``/orderbook`` payload carries no ``market_type``, so the
verdict has to come from the ``/markets`` catalog. Issue #302: taking that
literally meant one fully paginated catalog walk *per book read*, which the
universe screen of PR #408 put on the hot path -- a tick costs
``(1 + universe) x pages``. The catalog's *derived allowlist verdicts* are
therefore retained in a :class:`_GateIndex` for :data:`DEFAULT_GATE_TTL`, and
every full catalog walk (``list_markets`` included) refreshes it for free, so a
tick pays for one walk. Only the verdicts are retained -- never a book, never a
quote, never a price. That boundary is deliberate and load-bearing: a cached
quote would be compared against "now" by ``quote_freshness`` and
``clock_skew_limit`` and would rob them of their veto, whereas a product type is
compared against nothing but an allowlist and is fixed for a market's life.

The fee-model and balance-semantics methods are implemented here (issue #18):
:meth:`KalshiConnector.get_fee_model` resolves a series' fee schedule and
:meth:`KalshiConnector.get_balance_semantics` returns the recorded
:data:`KALSHI_BALANCE_SEMANTICS` record. The account's balances, positions, open
orders and fills are read through
:class:`~windbreak.connector.kalshi.account.KalshiAccount` (issue #676). The order
path (milestone M4) still raises :class:`NotImplementedError`. This module sits on
the money path guarded by ``scripts/lint_no_floats.py``: no ``/`` or ``float``
appears anywhere.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, cast

from windbreak.connector.fees import FeeModel, UnknownFeeModelError
from windbreak.connector.interface import UnknownMarketError
from windbreak.connector.kalshi.account import KalshiAccount
from windbreak.connector.kalshi.client import KalshiApiError
from windbreak.connector.kalshi.normalize import (
    MARKET_MALFORMED_EVENT,
    PRODUCT_REFUSED_EVENT,
    gate_product,
    normalize_exchange_status,
    normalize_market,
    normalize_order_book,
    nothing_stated,
    payload_hash,
    stopped_exchanges,
)
from windbreak.connector.kalshi.results import normalize_result
from windbreak.connector.resilience import CONNECTOR_HALT_EVENT, MaintenanceHaltError
from windbreak.connector.semantics import (
    BalanceSemantics,
    CancelCollateralRelease,
    FeeDebitTiming,
    FeeRounding,
    HaltedMarketBehavior,
    OrderCollateralInAvailable,
    OrderCollateralInTotal,
    PartialFillRepresentation,
    UnsettledProceeds,
)
from windbreak.connector.snapshot import ConnectorEvent

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
    from typing import Any

    from windbreak.connector.kalshi.client import KalshiClient
    from windbreak.connector.kalshi.results import MarketResult
    from windbreak.connector.models import (
        BalanceSnapshot,
        ExchangeStatus,
        Fill,
        NormalizedMarket,
        OpenOrder,
        OrderBookSnapshot,
        Position,
        SettledMarket,
    )
    from windbreak.connector.snapshot import EventLedgerWriter

_LOGGER = logging.getLogger("windbreak.connector.kalshi")

#: Hard upper bound on pages a single cursor-paginated fetch will follow. A
#: healthy Kalshi catalog is far below this; the cap exists solely so a venue
#: that returns a never-emptying cursor (a bug or a runaway loop) fails loudly
#: via :class:`KalshiPaginationError` instead of spinning forever.
_MAX_PAGES: Final = 1000

#: Malformed-market normalization failures are total functions of the payload,
#: so these are the only exception types :meth:`KalshiConnector.list_markets`
#: degrades to a ledgered ``MARKET_MALFORMED`` event: a missing required field
#: (``KeyError``), an unparseable value (``ValueError``, e.g. a bad timestamp),
#: or a wrong-typed money leaf (``TypeError`` from a scaled-integer unit).
_MALFORMED_MARKET_ERRORS: Final = (KeyError, ValueError, TypeError)

#: The market field that says which of Kalshi's exchanges it trades on.
_EXCHANGE_FIELD: Final = "exchange_index"

#: Message naming the milestone that wires the order path (place/cancel).
_ORDER_PATH_DEFERRAL: Final = "the order path is deferred to milestone M4"

#: One basis point is 100 ppm (1e-4 vs 1e-6), so a bps rate scales to ppm by
#: multiplying by 100 (e.g. 700 bps -> 70_000 ppm) -- integer math only.
_BPS_TO_PPM: Final = 100

#: The only fee-formula family whose schedule the SPEC fee-bound math models; a
#: series advertising any other ``fee_type`` fails closed as unknown.
_QUADRATIC_FEE_TYPE: Final = "quadratic"

#: Default lifetime of a cached product-type verdict (issue #302). A market's
#: ``market_type`` is fixed for its life, so a verdict only goes stale when the
#: market itself goes away. A minute collapses a whole tick's book reads onto
#: the verdicts already read. Every decay path fails closed -- see
#: :meth:`KalshiConnector._require_allowed_binary`.
DEFAULT_GATE_TTL: Final = timedelta(seconds=60)

#: How long an "open" exchange status is trusted before it is read again. Long
#: enough that one pass over many books asks once (issue #620), short enough
#: that a maintenance window is noticed within seconds. Only "open" is kept: a
#: halt is re-read on every call, so nothing delays the return to service.
DEFAULT_STATUS_TTL: Final = timedelta(seconds=5)

#: The query parameter that narrows ``/markets`` and ``/events`` to named rows.
_NAMED_FILTER: Final = "tickers"

#: How many markets one request for results names. The names travel in the
#: address, and Kalshi doesn't say how many it takes.
_RESULTS_PER_REQUEST: Final = 50

#: Where Kalshi lists a market: the current listing, then the archive that
#: settled markets move to after a while.
_RESULT_ENDPOINTS: Final = ("markets", "historical/markets")

#: What :meth:`KalshiConnector.list_markets` asks ``/markets`` for: single
#: markets open now, in the largest pages Kalshi serves. Unfiltered, the listing
#: also holds every settled market and every generated combination, which is more
#: than :data:`_MAX_PAGES` pages (issue #649).
_OPEN_MARKETS_QUERY: Final = MappingProxyType(
    {"status": "open", "mve_filter": "exclude", "limit": "1000"}
)

#: The same for ``/events``, whose pages are smaller and never hold combinations.
_OPEN_EVENTS_QUERY: Final = MappingProxyType({"status": "open", "limit": "200"})

#: A market ticker's series ticker is the segment before the first ``-`` (e.g.
#: ``"KXFED-24DEC"`` -> ``"KXFED"``); a bare series ticker has no separator.
_SERIES_TICKER_SEPARATOR: Final = "-"

#: The exchange status that permits market-data fetches to proceed; any other
#: status (paused/closed) suspends fetches via :class:`MaintenanceHaltError`.
_OPEN_STATUS: Final = "open"

#: The ``reason`` stamped on the ``CONNECTOR_HALT`` event when the exchange is
#: not open, distinguishing a maintenance suspension from a breaker trip.
_MAINTENANCE_REASON: Final = "maintenance"

#: Kalshi's recorded balance-interpretation semantics: five fields pinned to
#: documented behavior, three left ``UNKNOWN`` for lack of public evidence. See
#: ``tests/fixtures/exchange/kalshi/README.md`` for the field-by-field evidence.
KALSHI_BALANCE_SEMANTICS: Final[BalanceSemantics] = BalanceSemantics(
    open_order_collateral_in_total=OrderCollateralInTotal.UNKNOWN,
    open_order_collateral_in_available=(
        OrderCollateralInAvailable.DEDUCTED_FROM_AVAILABLE
    ),
    fee_debit_timing=FeeDebitTiming.AT_EXECUTION,
    fee_rounding=FeeRounding.UP_TO_NEXT_CENT,
    partial_fill_representation=PartialFillRepresentation.PER_FILL_RECORDS,
    cancel_collateral_release=CancelCollateralRelease.UNKNOWN,
    unsettled_proceeds=UnsettledProceeds.EXCLUDED_UNTIL_CREDITED,
    halted_market_behavior=HaltedMarketBehavior.UNKNOWN,
)


def _bps_to_ppm(value: object, field_name: str) -> int:
    """Convert a basis-point leaf to ppm, failing closed on a non-int leaf.

    A JSON fee leaf must be a true integer count of basis points; a ``bool``,
    a ``float``, or any other type means the schedule is not the shape this
    adapter understands, so it is refused rather than misread.

    Args:
        value: The raw ``*_fee_bps`` leaf from the series document.
        field_name: The leaf's key, surfaced in the failure message.

    Returns:
        The rate in ppm (``value * 100``).

    Raises:
        UnknownFeeModelError: If ``value`` is a ``bool`` or not an ``int``.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise UnknownFeeModelError(
            f"series fee leaf {field_name!r} must be an int, got {type(value).__name__}"
        )
    return value * _BPS_TO_PPM


def _fee_model_from_series(payload: Mapping[str, Any]) -> FeeModel:
    """Parse a Kalshi ``/series/{ticker}`` document into a :class:`FeeModel`.

    Args:
        payload: The parsed series-document JSON body.

    Returns:
        The normalized fee model.

    Raises:
        UnknownFeeModelError: If the document is missing the ``series`` block or
            a fee field, advertises a non-quadratic ``fee_type``, or carries a
            non-integer or negative fee leaf.
    """
    try:
        series = payload["series"]
        fee_type = series["fee_type"]
        schedule_id = series["fee_schedule_id"]
        maker_bps = series["maker_fee_bps"]
        taker_bps = series["taker_fee_bps"]
        settlement_bps = series["settlement_fee_bps"]
    except (KeyError, TypeError) as exc:
        raise UnknownFeeModelError(
            f"series document is missing a required fee field: {exc}"
        ) from exc
    if fee_type != _QUADRATIC_FEE_TYPE:
        raise UnknownFeeModelError(
            f"unsupported fee_type {fee_type!r}; only {_QUADRATIC_FEE_TYPE!r} "
            "is modeled"
        )
    if not isinstance(schedule_id, str) or not schedule_id:
        raise UnknownFeeModelError(
            f"series fee_schedule_id must be a non-empty str, got {schedule_id!r}"
        )
    try:
        return FeeModel(
            schedule_id=schedule_id,
            maker_fee_ppm=_bps_to_ppm(maker_bps, "maker_fee_bps"),
            taker_fee_ppm=_bps_to_ppm(taker_bps, "taker_fee_bps"),
            settlement_fee_ppm=_bps_to_ppm(settlement_bps, "settlement_fee_bps"),
        )
    except (TypeError, ValueError) as exc:
        raise UnknownFeeModelError(
            f"series fee schedule is not a shape this adapter models: {exc}"
        ) from exc


def _utc_now() -> datetime:
    """Return the current time as a UTC datetime (the default connector clock)."""
    return datetime.now(UTC)


def _iso_timestamp(moment: datetime) -> str:
    """Render a datetime as ISO-8601 UTC with a trailing ``Z``.

    Args:
        moment: The (timezone-aware) datetime to render; normalized to UTC.

    Returns:
        A string like ``2025-06-01T12:00:00.000000Z``.
    """
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


class KalshiPaginationError(RuntimeError):
    """Raised when a cursor-paginated fetch exceeds :data:`_MAX_PAGES`.

    Kalshi's ``/markets`` and ``/events`` endpoints paginate with an opaque
    ``cursor``; the connector follows it page by page until the cursor empties.
    If it never empties within the safety cap -- a venue bug or a cursor that
    loops on itself -- the connector refuses to spin forever and raises this,
    surfacing the runaway loudly rather than hanging a caller.
    """

    def __init__(self, endpoint: str, max_pages: int) -> None:
        """Initialize with the endpoint and the cap that was exceeded.

        Args:
            endpoint: The path segment that would not stop paginating.
            max_pages: The page cap that was hit.
        """
        self.endpoint = endpoint
        self.max_pages = max_pages
        super().__init__(
            f"{endpoint!r} pagination exceeded the {max_pages}-page safety cap; "
            "refusing to follow an unbounded cursor"
        )


@dataclass(frozen=True, slots=True)
class _GateIndex:
    """Every catalogued ticker's product-allowlist verdict, and when it was read.

    This is the *derived verdict* of :func:`gate_product` over one observed
    catalog -- deliberately not the catalog itself. Nothing here is market data:
    no price, no size, no quote instant. That distinction is the whole safety
    argument for retaining it (issue #302). A cached quote would be compared
    against "now" by ``quote_freshness`` / ``clock_skew_limit`` and would make
    those checks unable to veto; a cached *product type* is compared against
    nothing but an allowlist, and a market's ``market_type`` is fixed for its
    life. ``observed_at`` is stamped once, when the catalog was genuinely read,
    and is never refreshed on a hit -- it exists to expire the index, never to
    re-date an observation.

    Attributes:
        verdicts: Ticker to its refusal reason, or None when it is an allowed
            binary. First occurrence wins, matching the catalog scan this
            replaces.
        exchanges: Ticker to the number of the exchange it trades on, or None when
            the venue didn't say. Fixed for a market's life, like its type.
        observed_at: The instant the catalog behind these verdicts was read.
    """

    verdicts: Mapping[str, str | None]
    exchanges: Mapping[str, int | None]
    observed_at: datetime


class KalshiConnector:
    """A read-only :class:`MarketConnector` backed by :class:`KalshiClient`."""

    def __init__(
        self,
        client: KalshiClient,
        ledger_writer: EventLedgerWriter,
        *,
        clock: Callable[[], datetime] = _utc_now,
        gate_ttl: timedelta = DEFAULT_GATE_TTL,
        status_ttl: timedelta = DEFAULT_STATUS_TTL,
        may_trade: Callable[[str], bool] = nothing_stated,
        subaccount: int = 0,
    ) -> None:
        """Initialize the connector.

        Args:
            client: The HTTPS JSON client the connector fetches through.
            ledger_writer: The seam that records ``PRODUCT_REFUSED`` events.
            clock: Returns "now"; injected so snapshots are deterministic in
                tests. Defaults to wall-clock UTC.
            gate_ttl: How long a product-type gate index stays usable before the
                catalog behind it is re-read. Defaults to
                :data:`DEFAULT_GATE_TTL`.
            status_ttl: How long an "open" exchange status is trusted before it
                is read again. Defaults to :data:`DEFAULT_STATUS_TTL`.
            may_trade: Says whether the owner has stated they may trade a
                category. By default none is.
            subaccount: Which numbered part of the account to read. ``0`` is the
                main one.
        """
        self._client = client
        self._ledger_writer = ledger_writer
        self._clock = clock
        self._gate_ttl = gate_ttl
        self._status_ttl = status_ttl
        self._may_trade = may_trade
        self._account = KalshiAccount(
            client, self._paginate, clock=clock, subaccount=subaccount
        )
        self._open_as_of: datetime | None = None
        self._stopped: frozenset[int] = frozenset()
        self._gate_index: _GateIndex | None = None
        self._named_gates: dict[str, _GateIndex] = {}

    def _ensure_operational(self) -> None:
        """Fail closed while the exchange is not open for trading.

        Fetches the current exchange status, unless it was seen open within
        ``status_ttl``; when it is anything other than open, ledgers one
        ``CONNECTOR_HALT`` event (reason maintenance) and refuses to proceed, so
        no market-data transport runs against a paused or closed venue.

        Raises:
            MaintenanceHaltError: If the exchange status is not open.
        """
        now = self._clock()
        if self._open_as_of is not None and now - self._open_as_of < self._status_ttl:
            return
        self._open_as_of = None
        status = self.get_exchange_status()
        if status.status == _OPEN_STATUS:
            self._open_as_of = now
            return
        event = ConnectorEvent(
            event_type=CONNECTOR_HALT_EVENT,
            payload={"reason": _MAINTENANCE_REASON, "status": status.status},
            ts=_iso_timestamp(self._clock()),
        )
        self._record(event)
        raise MaintenanceHaltError(
            f"exchange is not open for trading (status={status.status!r})"
        )

    def _paginate(
        self,
        endpoint: str,
        item_key: str,
        *,
        filters: Mapping[str, str] | None = None,
        required: bool = False,
    ) -> list[Mapping[str, Any]]:
        """Follow a Kalshi ``cursor`` across every page of one list endpoint.

        Fetches ``endpoint`` repeatedly, passing each response's non-empty
        ``cursor`` as the ``cursor`` query parameter of the next request, and
        concatenates the ``item_key`` list from every page. The walk is bounded
        by :data:`_MAX_PAGES`: a cursor that never empties raises
        :class:`KalshiPaginationError` rather than looping forever.

        Args:
            endpoint: The path to fetch, such as ``"markets"`` or
                ``"historical/markets"``.
            item_key: The response key whose list is aggregated across pages.
            filters: Query parameters sent with every page, or None for the
                whole listing.
            required: Whether a page without ``item_key`` is an error rather than
                a page of nothing.

        Returns:
            Every item from every page, in page-then-position order.

        Raises:
            KeyError: If ``required`` and a page has no ``item_key``.
            KalshiPaginationError: If the cursor is still non-empty after
                :data:`_MAX_PAGES` pages.
        """
        items: list[Mapping[str, Any]] = []
        cursor = ""
        for _ in range(_MAX_PAGES):
            query = {**(filters or {}), **({"cursor": cursor} if cursor else {})}
            params = query or None
            payload = cast(
                "Mapping[str, Any]",
                self._client.get(*endpoint.split("/"), params=params).payload,
            )
            items.extend(payload[item_key] if required else payload.get(item_key, []))
            cursor = payload.get("cursor") or ""
            if not cursor:
                return items
        raise KalshiPaginationError(endpoint, _MAX_PAGES)

    def _raw_markets(self) -> list[Mapping[str, Any]]:
        """Fetch every open market, recording the gate index the pages imply.

        Every catalog walk refreshes the product-type gate index for free,
        which is what lets a tick that already called :meth:`list_markets` gate
        each of its book reads without walking the catalog again (issue #302).

        Returns:
            The raw market payloads from every page.
        """
        raw = self._paginate("markets", "markets", filters=_OPEN_MARKETS_QUERY)
        self._record_gate_index(raw)
        return raw

    def _record_gate_index(self, raw_markets: list[Mapping[str, Any]]) -> None:
        """Derive and store the gate index of a just-observed catalog.

        Args:
            raw_markets: The raw market payloads, observed now.
        """
        self._gate_index = self._index_of(raw_markets)

    def _index_of(self, raw_markets: Iterable[Mapping[str, Any]]) -> _GateIndex:
        """Work out what to remember about some just-observed markets.

        Args:
            raw_markets: The raw market payloads, observed now.

        Returns:
            Their verdicts and exchanges, stamped with this instant.
        """
        verdicts: dict[str, str | None] = {}
        exchanges: dict[str, int | None] = {}
        for raw in raw_markets:
            ticker = raw.get("ticker")
            if isinstance(ticker, str) and ticker not in verdicts:
                verdicts[ticker] = gate_product(raw)
                exchanges[ticker] = raw.get(_EXCHANGE_FIELD)
        return _GateIndex(
            verdicts=MappingProxyType(verdicts),
            exchanges=MappingProxyType(exchanges),
            observed_at=self._clock(),
        )

    def _is_stopped(self, exchange: int | None) -> bool:
        """Say whether a market's own exchange isn't trading (issue #699).

        Args:
            exchange: The number the market gave, or None when it gave none.

        Returns:
            Whether it is stopped. A market that doesn't say might be on a
            stopped one, so it counts as stopped while any is.
        """
        return bool(self._stopped) and (exchange is None or exchange in self._stopped)

    def _require_allowed_binary(self, ticker: str) -> None:
        """Refuse ``ticker`` unless a fresh verdict calls it an offered binary.

        The same allowlist verdict :meth:`_gated_raw_market` computes, reused
        while it is fresh. When none is, the venue is asked about this one
        market: walking the catalog to learn one market's type would cost more
        requests the more markets Kalshi lists (issue #649). A market the venue
        doesn't offer and one whose payload carried no ``market_type`` are both
        refused, so the gate is fail-closed warm exactly as it is cold.

        Args:
            ticker: The market ticker to gate.

        Raises:
            UnknownMarketError: If the ticker is refused or not offered, or its
                own exchange is stopped. Deliberately does not ledger a
                ``PRODUCT_REFUSED`` event, for the reason given on
                :meth:`_gated_raw_market`.
        """
        index = self._fresh_gate(ticker)
        if index is None:
            self._gated_raw_market(ticker)
        elif index.verdicts[ticker] is not None or self._is_stopped(
            index.exchanges[ticker]
        ):
            raise UnknownMarketError(ticker)

    def _fresh_gate(self, ticker: str) -> _GateIndex | None:
        """Return a verdict on ``ticker`` that is still within its TTL.

        A lookup by name is held apart from the catalog's index because it says
        nothing about any other market. A ticker the catalog's index doesn't
        hold has no verdict rather than a refusal, because that walk covers
        open markets only and a held market may be paused.

        Args:
            ticker: The market ticker being gated.

        Returns:
            An index holding ``ticker`` and no older than ``gate_ttl``, or None.
        """
        now = self._clock()
        for index in (self._named_gates.get(ticker), self._gate_index):
            if (
                index is not None
                and ticker in index.verdicts
                and now - index.observed_at < self._gate_ttl
            ):
                return index
        return None

    def _event_index(self) -> dict[str, Mapping[str, Any]]:
        """Fetch every open event, indexing raw events by event ticker."""
        events = self._paginate("events", "events", filters=_OPEN_EVENTS_QUERY)
        return {event["event_ticker"]: event for event in events}

    def list_markets(self) -> tuple[NormalizedMarket, ...]:
        """Return every open, allowed binary market, ledgering each refusal.

        Non-binary products are excluded and recorded as a single
        ``PRODUCT_REFUSED`` event each. An allowed binary that fails to
        normalize (a missing field or wrong-typed leaf) is likewise excluded
        and recorded as a ``MARKET_MALFORMED`` event, so one bad payload never
        aborts the scan yet is never silently dropped. Every page of both
        ``/markets`` and ``/events`` is followed via their ``cursor``. Settled
        markets and generated combinations are never asked for. Only the
        normalized binaries are returned. A market whose own exchange is stopped
        is recorded like a refused product.

        Returns:
            The normalized binary markets the venue currently offers.

        Raises:
            MaintenanceHaltError: If the exchange is not open for trading.
        """
        self._ensure_operational()
        events = self._event_index()
        normalized: list[NormalizedMarket] = []
        for raw in self._raw_markets():
            reason = gate_product(raw)
            if reason is None and self._is_stopped(raw.get(_EXCHANGE_FIELD)):
                reason = "its exchange is not trading"
            if reason is not None:
                self._record_refusal(raw, reason)
                continue
            try:
                market = self._normalize(raw, events.get(raw["event_ticker"]))
            except _MALFORMED_MARKET_ERRORS as exc:
                self._record_malformed(raw, exc)
                continue
            normalized.append(market)
        return tuple(normalized)

    def _normalize(
        self, raw: Mapping[str, Any], event: Mapping[str, Any] | None
    ) -> NormalizedMarket:
        """Normalize one market, applying the owner's statement.

        Args:
            raw: The raw market payload.
            event: Its raw parent event, or None.

        Returns:
            The normalized market.
        """
        return normalize_market(raw, event, may_trade=self._may_trade)

    def _record_refusal(self, raw: Mapping[str, Any], reason: str) -> None:
        """Ledger one ``PRODUCT_REFUSED`` event for a refused market.

        Args:
            raw: The refused raw market payload.
            reason: Why the product was refused.
        """
        self._record_market(PRODUCT_REFUSED_EVENT, raw, reason)

    def _record_malformed(self, raw: Mapping[str, Any], exc: Exception) -> None:
        """Ledger one ``MARKET_MALFORMED`` event for an unnormalizable binary.

        Args:
            raw: The binary market payload that failed to normalize.
            exc: The normalization failure, named in the ledgered reason.
        """
        reason = f"{type(exc).__name__}: {exc}"
        self._record_market(MARKET_MALFORMED_EVENT, raw, reason)

    def _record_market(
        self, event_type: str, raw: Mapping[str, Any], reason: str
    ) -> None:
        """Ledger one event about one raw market.

        Args:
            event_type: What happened to it.
            raw: The raw market payload.
            reason: Why.
        """
        event = ConnectorEvent(
            event_type=event_type,
            payload={
                "ticker": raw.get("ticker"),
                "event_ticker": raw.get("event_ticker"),
                "reason": reason,
                "raw_exchange_payload_hash": payload_hash(raw),
            },
            ts=_iso_timestamp(self._clock()),
        )
        self._record(event)

    def _record(self, event: ConnectorEvent) -> None:
        """Record an event via the writer, isolating any failure.

        Args:
            event: The event to record. A raising writer is logged and
                swallowed so one bad record never aborts a run.
        """
        try:
            self._ledger_writer.record(event)
        except Exception as exc:
            _LOGGER.warning(
                "event ledger writer failed to record %s event: %s",
                event.event_type,
                exc,
                extra={"component": "connector.kalshi"},
            )

    def _gated_raw_market(self, ticker: str) -> Mapping[str, Any]:
        """Return the raw market payload for ``ticker`` iff it is an allowed binary.

        Asks the venue for this one market by name. The listing holds more
        markets than :data:`_MAX_PAGES` pages reach, so walking it to find one
        would fail before it finished (issue #648). The product allowlist is
        applied exactly as :meth:`list_markets` applies it, so every
        single-ticker read path refuses a non-binary (margin/perp/derivative)
        surface identically (SPEC §7.1), and the verdict is kept so a book read
        straight after needs no catalog either. A market that is gone loses the
        verdict it had (issue #701).

        Args:
            ticker: The market ticker to locate and gate.

        Returns:
            The raw market payload when ``ticker`` is an offered, allowed binary.

        Raises:
            UnknownMarketError: If the ticker is absent from the catalog, its
                product type is refused by the allowlist, or its own exchange is
                stopped. Deliberately does not
                ledger a ``PRODUCT_REFUSED`` event: a targeted lookup must not
                flood the ledger (contrast :meth:`list_markets`), matching
                :meth:`get_market`.
        """
        for raw in self._paginate(
            "markets", "markets", filters={_NAMED_FILTER: ticker}
        ):
            if raw.get("ticker") != ticker:
                continue
            index = self._index_of((raw,))
            self._named_gates[ticker] = index
            if index.verdicts[ticker] is not None or self._is_stopped(
                index.exchanges[ticker]
            ):
                raise UnknownMarketError(ticker)
            return raw
        self._forget(ticker)
        raise UnknownMarketError(ticker)

    def _forget(self, ticker: str) -> None:
        """Drop what is remembered about a market the venue no longer lists.

        Its book would otherwise be read for up to ``gate_ttl`` more (issue #701).

        Args:
            ticker: The market that is gone.
        """
        self._named_gates.pop(ticker, None)
        if self._gate_index is not None and ticker in self._gate_index.verdicts:
            verdicts = dict(self._gate_index.verdicts)
            del verdicts[ticker]
            self._gate_index = replace(
                self._gate_index, verdicts=MappingProxyType(verdicts)
            )

    def _raw_event(self, event_ticker: str) -> Mapping[str, Any] | None:
        """Return one parent event, asked for by name.

        Args:
            event_ticker: The event to look up.

        Returns:
            The raw event, or None when the venue lists none by that name.
        """
        events = self._paginate(
            "events", "events", filters={_NAMED_FILTER: event_ticker}
        )
        return next(
            (event for event in events if event.get("event_ticker") == event_ticker),
            None,
        )

    def get_market(self, ticker: str) -> NormalizedMarket:
        """Return the normalized binary market for ``ticker``.

        A single-ticker snapshot fetch, so it suspends on a maintenance window
        exactly like :meth:`list_markets` / :meth:`get_order_book`: it consults
        exchange status first and fails closed if the venue is not open, rather
        than returning live market data from a paused/closed exchange (SPEC §3
        principle 3). The product allowlist is applied by
        :meth:`_gated_raw_market` before any normalization.

        Args:
            ticker: The market ticker to look up.

        Returns:
            The normalized market.

        Raises:
            MaintenanceHaltError: If the exchange is not open for trading.
            UnknownMarketError: If the ticker is refused, not offered, or its
                payload is malformed (fail closed: the malformed binary is
                ledgered as a ``MARKET_MALFORMED`` event before raising).
        """
        self._ensure_operational()
        raw = self._gated_raw_market(ticker)
        try:
            return self._normalize(raw, self._raw_event(raw["event_ticker"]))
        except _MALFORMED_MARKET_ERRORS as exc:
            self._record_malformed(raw, exc)
            raise UnknownMarketError(ticker) from exc

    def get_market_results(self, tickers: Sequence[str]) -> tuple[MarketResult, ...]:
        """Return how each named market ended, or that it hasn't (issue #659).

        A market whose result can't be read is ledgered as ``MARKET_MALFORMED``
        and left out, so one bad listing never hides the rest.

        Args:
            tickers: The markets to ask about.

        Returns:
            One result for each market that Kalshi still lists or has archived.

        Raises:
            MaintenanceHaltError: If the exchange is not open for trading.
        """
        if not tickers:
            return ()
        self._ensure_operational()
        results: list[MarketResult] = []
        for start in range(0, len(tickers), _RESULTS_PER_REQUEST):
            for raw in self._named_markets(
                tickers[start : start + _RESULTS_PER_REQUEST]
            ):
                try:
                    results.append(normalize_result(raw))
                except _MALFORMED_MARKET_ERRORS as exc:
                    self._record_malformed(raw, exc)
        return tuple(results)

    def _named_markets(self, tickers: Sequence[str]) -> Iterator[Mapping[str, Any]]:
        """Yield each named raw market once, from the first listing that has it.

        Args:
            tickers: The markets to find.

        Yields:
            The raw markets found, whatever state they are in.
        """
        missing = set(tickers)
        for endpoint in _RESULT_ENDPOINTS:
            if not missing:
                return
            named = {_NAMED_FILTER: ",".join(sorted(missing))}
            for raw in self._paginate(endpoint, "markets", filters=named):
                if raw.get("ticker") in missing:
                    missing.remove(raw["ticker"])
                    yield raw

    def get_order_book(self, ticker: str) -> OrderBookSnapshot:
        """Return the current YES order book for ``ticker``.

        Applies the product allowlist via :meth:`_require_allowed_binary` before
        contacting the venue, so a non-binary product's book is never fetched
        (fail closed, SPEC §7.1). The gate needs a product type and the
        ``/orderbook`` route carries no ``market_type`` of its own, so it is
        resolved from a retained :class:`_GateIndex` -- at most one lookup of
        this market per ``gate_ttl`` (issues #302, #649). The book
        itself is never cached: each call contacts ``/orderbook`` and is stamped
        with the clock at that moment, so ``quote_freshness`` and
        ``clock_skew_limit`` still judge a genuine observation instant.

        Args:
            ticker: The market ticker to look up.

        Returns:
            The order-book snapshot, stamped with the injected clock.

        Raises:
            MaintenanceHaltError: If the exchange is not open for trading.
            UnknownMarketError: If the ticker is refused (a non-binary product),
                not offered, or the venue has no book for it or one that can't be
                right, which is ledgered as a ``MARKET_MALFORMED`` event.
        """
        self._ensure_operational()
        self._require_allowed_binary(ticker)  # refuse before fetching a book
        try:
            response = self._client.get("markets", ticker, "orderbook")
        except KalshiApiError as exc:
            raise UnknownMarketError(ticker) from exc
        raw = cast("Mapping[str, object]", response.payload)
        try:
            return normalize_order_book(ticker, raw, self._clock())
        except _MALFORMED_MARKET_ERRORS as exc:
            self._record_malformed({"ticker": ticker, **raw}, exc)
            raise UnknownMarketError(ticker) from exc

    def get_exchange_status(self) -> ExchangeStatus:
        """Return the exchange's current trading status."""
        response = self._client.get("exchange", "status")
        raw = cast("Mapping[str, object]", response.payload)
        self._stopped = stopped_exchanges(raw)
        return normalize_exchange_status(raw, self._clock())

    def get_exchange_time(self) -> datetime:
        """Return the exchange server time, falling back to the clock.

        Returns:
            The response ``Date`` header when present; otherwise the injected
            clock's current time.
        """
        response = self._client.get("exchange", "status")
        if response.server_date is not None:
            return response.server_date
        return self._clock()

    def get_balance_semantics(self) -> BalanceSemantics:
        """Return Kalshi's recorded balance-interpretation semantics.

        Returns:
            The shared :data:`KALSHI_BALANCE_SEMANTICS` record (five documented
            fields, three ``UNKNOWN``).
        """
        return KALSHI_BALANCE_SEMANTICS

    def get_balances(self) -> BalanceSnapshot:
        """Return the account's cash (issue #676).

        Answered even while the exchange is closed: what the account holds doesn't
        depend on trading being open.

        Returns:
            The cash; see
            :meth:`~windbreak.connector.kalshi.account.KalshiAccount.balances`.

        Raises:
            AccountUnreadableError: If Kalshi's answer can't be trusted.
            KalshiKeyMissingError: If the client has no key.
        """
        return self._account.balances()

    def get_positions(self) -> tuple[Position, ...]:
        """Return everything the account holds that hasn't settled.

        Returns:
            The holdings, by ticker, in terms of "yes" contracts.

        Raises:
            AccountUnreadableError: If Kalshi's answer can't be trusted.
            KalshiKeyMissingError: If the client has no key.
        """
        return self._account.positions()

    def get_open_orders(self) -> tuple[OpenOrder, ...]:
        """Return every order still waiting to be filled.

        Returns:
            The orders.

        Raises:
            AccountUnreadableError: If Kalshi's answer can't be trusted.
            KalshiKeyMissingError: If the client has no key.
        """
        return self._account.open_orders()

    def get_fills(self, since: datetime) -> tuple[Fill, ...]:
        """Return every fill after an instant, oldest first.

        Args:
            since: The instant, not included.

        Returns:
            The fills.

        Raises:
            AccountUnreadableError: If Kalshi's answer can't be trusted.
            KalshiKeyMissingError: If the client has no key.
        """
        return self._account.fills(since)

    def get_settled_markets(self, year: int) -> tuple[SettledMarket, ...]:
        """Return Kalshi's own record of what each market came to in one year.

        Args:
            year: The UTC year the markets settled in.

        Returns:
            The result of
            :meth:`~windbreak.connector.kalshi.account.KalshiAccount.settled`.

        Raises:
            KalshiKeyMissingError: If the client has no key.
            AccountUnreadableError: If any row can't be read.
        """
        return self._account.settled(year)

    def get_fee_model(self, market_or_series: str) -> FeeModel:
        """Return the fee schedule for a market or its series, failing closed.

        Resolves the series ticker (the segment before the first ``-``), fetches
        its ``/series/{ticker}`` document, and normalizes the schedule. Both a
        market ticker (``"KXFED-24DEC"``) and its bare series (``"KXFED"``)
        resolve to the same fee model.

        Deliberately *not* gated by the maintenance-window check: a fee schedule
        is static reference data, not a live market-data snapshot, so it stays
        readable while the exchange is paused/closed (it never returns tradeable
        prices). Only the snapshot-fetching methods (``list_markets`` /
        ``get_market`` / ``get_order_book``) suspend during maintenance.

        Args:
            market_or_series: A market ticker or a bare series ticker.

        Returns:
            The normalized fee model for the resolved series.

        Raises:
            UnknownFeeModelError: If the series is unrecognized (a 404) or its
                document is malformed / advertises an unsupported ``fee_type``.
        """
        series_ticker = market_or_series.split(_SERIES_TICKER_SEPARATOR, 1)[0]
        try:
            response = self._client.get("series", series_ticker)
        except KalshiApiError as exc:
            raise UnknownFeeModelError(
                f"no fee schedule for series {series_ticker!r}"
            ) from exc
        raw = cast("Mapping[str, Any]", response.payload)
        return _fee_model_from_series(raw)

    def place_order(self, normalized_intent: object, approval_token: object) -> object:
        """Raise; the order path is deferred (milestone M4).

        Args:
            normalized_intent: Unused normalized order intent.
            approval_token: Unused risk-kernel approval token.

        Raises:
            NotImplementedError: Always; see :data:`_ORDER_PATH_DEFERRAL`.
        """
        raise NotImplementedError(_ORDER_PATH_DEFERRAL)

    def cancel_order(self, order_id: str) -> None:
        """Raise; the order path is deferred (milestone M4).

        Args:
            order_id: Unused venue order identifier.

        Raises:
            NotImplementedError: Always; see :data:`_ORDER_PATH_DEFERRAL`.
        """
        raise NotImplementedError(_ORDER_PATH_DEFERRAL)

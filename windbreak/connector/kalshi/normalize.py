"""Pure normalization of raw Kalshi payloads into windbreak's SPEC S6.2 models.

Every function here is a total, side-effect-free transform from a raw Kalshi
JSON mapping into a normalized model from :mod:`windbreak.connector.models`. All
prices and sizes convert to windbreak's scaled-integer unit types
(:class:`~windbreak.numeric.PricePips`, :class:`~windbreak.numeric.ContractCentis`)
with zero float intermediaries: this module sits on the money path guarded by
``scripts/lint_no_floats.py`` (SPEC S6.1), so only ``*``, ``+``, ``-`` and
``//`` integer arithmetic appears -- never ``/`` or ``float(...)``. Every
cents-to-pips and contract-to-centis conversion here is an exact multiplication
by :data:`PRICE_PIPS_PER_CENT` / :data:`CENTIS_PER_CONTRACT` (1 cent = 100
pips, 1 contract = 100 centis): none loses precision, so SPEC S6.1's
conservative-rounding direction never has to be chosen in this module. The 24h
volume likewise converts by exact multiplication -- traded contract count times
:data:`MICROS_PER_CONTRACT_NOTIONAL` -- into settlement-notional micro-dollars,
a windbreak extension to the literal SPEC S6.2 market schema.

Kalshi replaced its whole-cent and whole-contract fields with decimal strings
(``*_dollars`` / ``*_fp``) in March 2026, and both generations are read here
(issue #648): the new ones are what the venue sends, the old ones are what the
earlier recorded fixtures hold. A decimal string is parsed with
:class:`~decimal.Decimal` and must land on a whole pip, centi-contract or micro
exactly. One that doesn't is refused, so there is still nothing to round.

The product gate is an *allowlist*: :func:`gate_product` normalizes only
``"binary"`` markets, refusing every other (or absent) ``market_type`` so a
newly-invented Kalshi product -- including any margin, perp, or other
derivative surface Kalshi might expose -- is refused by default rather than
silently mis-normalized (SPEC S1.1 invariant 2; SPEC S7.1).
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Final, cast

from windbreak.connector.models import (
    ExchangeStatus,
    NormalizedMarket,
    OrderBookLevel,
    OrderBookSnapshot,
)
from windbreak.ledger import canonical_json
from windbreak.numeric import ContractCentis, PricePips
from windbreak.timekeeping import parse_instant, parse_optional_instant

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime
    from typing import Any, Literal

#: Pips per US cent: a one-cent price increment is exactly 100 pips.
PRICE_PIPS_PER_CENT: Final = 100

#: Contract-centis per whole contract: one contract is exactly 100 centis.
CENTIS_PER_CONTRACT: Final = 100

#: Default price tick, in pips, when a market omits ``tick_size`` (a 1c tick).
DEFAULT_PRICE_TICK_PIPS: Final = 100

#: Minimum order size, in contract-centis, applied to every Kalshi market.
MIN_ORDER_CONTRACT_CENTIS: Final = 100

#: Micro-dollars of settlement notional per traded contract. A fully
#: collateralized binary settles at exactly $1 = 1,000,000 micros, so a traded
#: contract count times this notional is an exact, price-independent 24h volume
#: in micro-dollars -- no float and no price ever enters the conversion.
MICROS_PER_CONTRACT_NOTIONAL: Final = 1_000_000

#: Pips per dollar: also the full YES+NO price of a contract, in pips.
PIPS_PER_DOLLAR: Final = 10_000

#: The event fields that replace the series' own fees when they are set.
_FEE_OVERRIDE_FIELDS: Final = ("fee_type_override", "fee_multiplier_override")

#: How many values one price level holds: its price and its size.
_LEVEL_LENGTH: Final = 2

#: The exchange identifier stamped on every market this connector normalizes.
KALSHI_EXCHANGE: Final = "kalshi"

#: The only raw Kalshi ``market_type`` the allowlist admits.
_BINARY: Final = "binary"

#: The normalized market-type Kalshi binaries map to (SPEC S6.2).
_NORMALIZED_MARKET_TYPE: Final = "fully_collateralized_binary"

#: What a market is stamped when the owner has said they may trade its category.
_JURISDICTION_ELIGIBLE: Final = "eligible"

#: Kalshi exposes no eligibility signal, so jurisdiction is otherwise unknown
#: (SPEC S20 Q3) -- never inferred as ``"eligible"``.
_JURISDICTION_UNKNOWN: Final = "unknown"

#: Ledger event type recorded when a non-binary product is refused.
PRODUCT_REFUSED_EVENT: Final = "PRODUCT_REFUSED"

#: Ledger event type recorded when an allowed binary market fails to normalize
#: (a required field is missing or a leaf has the wrong type). Emitting this and
#: skipping the market keeps one malformed payload from aborting a whole scan,
#: while still never silently dropping it (SPEC S1.1 invariant 2).
MARKET_MALFORMED_EVENT: Final = "MARKET_MALFORMED"

#: The three narrowed exchange-status literals (fake.py ``_STATUS_BY_NAME`` idiom).
_STATUS_OPEN: Final = "open"
_STATUS_PAUSED: Final = "paused"
_STATUS_CLOSED: Final = "closed"


def payload_hash(raw: Mapping[str, object]) -> str:
    """Return a stable SHA-256 hex digest of a raw exchange payload.

    The digest is taken over the canonical (key-sorted, whitespace-free) JSON
    encoding, so it depends only on the payload's contents -- never on dict
    insertion order -- giving a reproducible provenance fingerprint.

    Args:
        raw: The raw exchange payload to fingerprint.

    Returns:
        The 64-character lowercase-hex SHA-256 digest.
    """
    return hashlib.sha256(canonical_json(dict(raw)).encode("utf-8")).hexdigest()


def gate_product(raw_market: Mapping[str, object]) -> str | None:
    """Return why a market is refused, or None when it is an allowed binary.

    This is an allowlist, not a denylist: only ``market_type == "binary"``
    passes. Any other type -- or a payload missing ``market_type`` entirely --
    is refused so a newly-invented product is never silently normalized.

    Args:
        raw_market: The raw Kalshi market payload to gate.

    Returns:
        None when the market is an allowed binary; otherwise a non-empty reason
        string naming the offending type (containing ``"missing"`` when the
        ``market_type`` key is absent).
    """
    if "market_type" not in raw_market:
        return "market_type is missing"
    market_type = raw_market["market_type"]
    if market_type == _BINARY:
        return None
    return f"refused non-binary market_type: {market_type!r}"


def _as_mapping(raw: Mapping[str, object]) -> Mapping[str, Any]:
    """Re-view a raw payload as a ``str``-keyed ``Any`` mapping.

    JSON payloads are dynamically typed, so this narrows a raw ``object``-valued
    mapping to one whose values read as ``Any`` -- letting field access stay
    ergonomic while a bad leaf still fails loudly at unit-wrapping time.

    Args:
        raw: The raw payload to re-view.

    Returns:
        The same mapping, typed for ergonomic field access.
    """
    return cast("Mapping[str, Any]", raw)


def _is_grouped(raw_event: Mapping[str, object] | None) -> bool:
    """Return whether a market's event marks it mutually exclusive.

    Feeds :attr:`NormalizedMarket.mutually_exclusive_group_id`, which downstream
    coherence checks use to sum probabilities across an event's outcomes
    (SPEC S8.7).

    Args:
        raw_event: The market's parent event payload, or None when standalone.

    Returns:
        True only when an event is supplied and its ``mutually_exclusive`` flag
        is truthy.
    """
    return raw_event is not None and bool(raw_event.get("mutually_exclusive"))


def scaled_units(value: object, units_per_one: int, *, field: str) -> int:
    """Convert one fixed-point decimal string to a whole number of small units.

    Args:
        value: The raw string, e.g. ``"0.5500"`` dollars or ``"40.50"``
            contracts.
        units_per_one: How many small units make one dollar or one contract.
        field: The raw Kalshi field ``value`` came from, named in the error.

    Returns:
        The exact unit count.

    Raises:
        TypeError: If ``value`` is not a string. A JSON number could already
            have been through a float, so it is refused rather than trusted.
        ValueError: If ``value`` is not a finite decimal, or does not land on a
            whole unit.
    """
    if not isinstance(value, str):
        raise TypeError(
            f"Kalshi field {field!r} must be a decimal string, "
            f"got {type(value).__name__}"
        )
    try:
        scaled = Decimal(value) * units_per_one
    except InvalidOperation as exc:
        raise ValueError(f"Kalshi field {field!r} is not a decimal: {value!r}") from exc
    if not scaled.is_finite() or scaled != scaled.to_integral_value():
        raise ValueError(
            f"Kalshi field {field!r} is not a whole number of units: {value!r}"
        )
    return int(scaled)


def dollars_to_pips(value: object, field: str) -> int:
    """Convert a dollar string such as ``"0.4700"`` to pips.

    Args:
        value: The raw string.
        field: The raw Kalshi field it came from, named in the error.

    Returns:
        The exact number of pips.

    Raises:
        TypeError: If ``value`` is not a string.
        ValueError: If it isn't a decimal, or not a whole number of pips.
    """
    return scaled_units(value, PIPS_PER_DOLLAR, field=field)


def _tick_pips(market: Mapping[str, Any]) -> int:
    """Return a market's price tick in pips, defaulting a missing tick to 1c.

    A market may use finer steps near 0 and 1 than in the middle. The model
    holds one tick, so this takes the coarsest: Kalshi's steps divide each
    other, which makes a price on the coarsest grid valid everywhere.

    Args:
        market: The raw market payload.

    Returns:
        The price tick in pips: the coarsest ``price_ranges`` step, else the
        older ``tick_size`` in cents, else :data:`DEFAULT_PRICE_TICK_PIPS`.
    """
    ranges = market.get("price_ranges")
    if ranges:
        return max(
            scaled_units(entry["step"], PIPS_PER_DOLLAR, field="price_ranges.step")
            for entry in ranges
        )
    raw_tick = market.get("tick_size")
    if raw_tick is None:
        return DEFAULT_PRICE_TICK_PIPS
    return int(raw_tick) * PRICE_PIPS_PER_CENT


def _volume_24h_micros(market: Mapping[str, Any]) -> int:
    """Return the 24-hour volume as settlement-notional micro-dollars.

    Args:
        market: The raw market payload.

    Returns:
        The traded contract count times one dollar of notional.

    Raises:
        KeyError: If the payload carries neither generation's volume field, so
            a missing volume is never read as no volume.
    """
    if "volume_24h_fp" in market:
        return scaled_units(
            market["volume_24h_fp"], MICROS_PER_CONTRACT_NOTIONAL, field="volume_24h_fp"
        )
    return int(market["volume_24h"]) * MICROS_PER_CONTRACT_NOTIONAL


def _title(market: Mapping[str, Any], event: Mapping[str, Any]) -> str:
    """Return the market's question in words.

    Args:
        market: The raw market payload.
        event: The raw parent event, or an empty mapping when standalone.

    Returns:
        The market's own title. Kalshi marks that field deprecated, so when it
        is missing this is the event's title and the market's "yes" wording.

    Raises:
        KeyError: If neither wording is present.
    """
    title = market.get("title")
    if title:
        return cast("str", title)
    return f"{event['title']}: {market['yes_sub_title']}"


def _resolution_criteria(market: Mapping[str, Any]) -> str:
    """Return the market's complete rules, word for word.

    Kalshi splits them in two, and the second part often decides a close call:
    the official source, what a delay does, what doesn't count.

    Args:
        market: The raw market payload.

    Returns:
        The primary rules, then a blank line and the secondary ones when there
        are any.

    Raises:
        KeyError: If the primary rules are missing.
        TypeError: If the secondary rules are neither text nor absent, because
            leaving them out would ask a different question without saying so.
    """
    primary = cast("str", market["rules_primary"])
    secondary = market.get("rules_secondary")
    if secondary is None:
        return primary
    if not isinstance(secondary, str):
        raise TypeError(
            f"Kalshi field 'rules_secondary' must be text, "
            f"got {type(secondary).__name__}"
        )
    return f"{primary}\n\n{secondary}" if secondary.strip() else primary


def _category(market: Mapping[str, Any], event: Mapping[str, Any]) -> str:
    """Return the market's topical category.

    Args:
        market: The raw market payload.
        event: The raw parent event, or an empty mapping when standalone.

    Returns:
        The first category stated, the market's own before its event's.

    Raises:
        KeyError: If neither states one. A blank counts as unstated: a market
            that might be sports must not pass for one that isn't.
    """
    for source in (market, event):
        category = source.get("category")
        if isinstance(category, str) and category.strip():
            return category
    raise KeyError("category")


def _require_usual_terms(market: Mapping[str, Any], event: Mapping[str, Any]) -> None:
    """Refuse a market that charges or pays differently from the rest.

    Every sum in the program takes the series' own fees and a contract that pays
    one dollar. A market that says otherwise would be sized and priced wrongly.

    Args:
        market: The raw market payload.
        event: The raw parent event, or an empty mapping when standalone.

    Raises:
        TypeError: If the contract's value isn't a decimal string.
        ValueError: If the event has fees of its own, or the contract's value
            isn't one dollar.
    """
    for field in _FEE_OVERRIDE_FIELDS:
        if event.get(field) is not None:
            raise ValueError(f"Kalshi field {field!r} is set: {event[field]!r}")
    notional = market.get("notional_value_dollars")
    if notional is None:
        return
    if dollars_to_pips(notional, "notional_value_dollars") != PIPS_PER_DOLLAR:
        raise ValueError(
            f"Kalshi field 'notional_value_dollars' is not one dollar: {notional!r}"
        )


def nothing_stated(_category: str) -> bool:
    """Accept no category: what holds until the owner states otherwise."""
    return False


def normalize_market(
    raw_market: Mapping[str, object],
    raw_event: Mapping[str, object] | None,
    *,
    may_trade: Callable[[str], bool] = nothing_stated,
) -> NormalizedMarket:
    """Normalize one raw Kalshi binary market into a :class:`NormalizedMarket`.

    Cents-denominated fields convert to pips by exact multiplication; the
    jurisdiction status is ``"unknown"`` unless ``may_trade`` accepts the market's
    category, since Kalshi exposes no per-market eligibility signal (SPEC S20 Q3,
    issue #667); and the group id is the event
    ticker exactly when the parent event is mutually exclusive, feeding
    downstream coherence checks across the event's outcomes (SPEC S8.7).
    :meth:`NormalizedMarket.__post_init__` remains the loud backstop for any
    invariant this function does not pre-check.

    The 24-hour traded contract count becomes ``volume_24h_micros`` --
    settlement-notional micro-dollars -- by exact multiplication by
    :data:`MICROS_PER_CONTRACT_NOTIONAL`; this is a windbreak extension beyond
    the literal SPEC S6.2 schema. A payload carrying no volume at all raises and
    degrades via the adapter's ``MARKET_MALFORMED`` path rather than silently
    reading as zero volume. The category is held to the same rule: the venue
    states it on the event now, and a market with none anywhere is refused,
    because an unknown category can't be checked against the blocklist.

    ``close_time`` and ``expected_expiration_time`` must carry a UTC offset; an
    offsetless timestamp is refused by :func:`_parse_dt` and degrades via that
    same ``MARKET_MALFORMED`` path, rather than being read against whatever
    timezone the host happens to run in (issue #392).

    Args:
        raw_market: The raw Kalshi market payload (a ``/markets`` list entry).
        raw_event: The market's parent event payload, or None when standalone.
        may_trade: Says whether the owner has stated they may trade a category.
            Without one, no market is eligible.

    Returns:
        The normalized market.

    Raises:
        KeyError: If a required field, the volume or the category included, is
            missing.
        TypeError: If the secondary rules are present and not text.
        ValueError: If a timestamp field carries no UTC offset, an amount
            isn't exact in this module's units, or the contract costs or pays
            something this program doesn't work out (issue #699).
    """
    market = _as_mapping(raw_market)
    event = _as_mapping(raw_event) if raw_event is not None else {}
    _require_usual_terms(market, event)
    group_id = market["event_ticker"] if _is_grouped(raw_event) else None
    category = _category(market, event)
    return NormalizedMarket(
        exchange=KALSHI_EXCHANGE,
        ticker=market["ticker"],
        event_ticker=market["event_ticker"],
        title=_title(market, event),
        resolution_criteria=_resolution_criteria(market),
        category=category,
        close_time=parse_instant(market["close_time"], "close_time"),
        expected_resolution_time=parse_optional_instant(
            market.get("expected_expiration_time"), "expected_expiration_time"
        ),
        market_type=_NORMALIZED_MARKET_TYPE,
        price_tick_pips=_tick_pips(market),
        min_order_contract_centis=MIN_ORDER_CONTRACT_CENTIS,
        fractional_trading_enabled=False,
        mutually_exclusive_group_id=group_id,
        jurisdiction_status=(
            _JURISDICTION_ELIGIBLE if may_trade(category) else _JURISDICTION_UNKNOWN
        ),
        raw_exchange_payload_hash=payload_hash(raw_market),
        volume_24h_micros=_volume_24h_micros(market),
        event_title=event.get("title") or None,
        yes_outcome=market.get("yes_sub_title") or None,
    )


def _price_value(level: OrderBookLevel) -> int:
    """Return a level's price in pips, the key both book sides sort on."""
    return level.price.value


def _level(price_pips: int, centis: int) -> OrderBookLevel:
    """Build one level, refusing a price or a size that can't be.

    Args:
        price_pips: The price as Kalshi sent it, in pips.
        centis: The size, in contract-centis.

    Returns:
        The level.

    Raises:
        TypeError: If either isn't a whole number.
        ValueError: If the price is outside zero to one dollar, or the size
            isn't more than nothing (issue #699).
    """
    level = OrderBookLevel(price=PricePips(price_pips), quantity=ContractCentis(centis))
    if not 0 <= price_pips <= PIPS_PER_DOLLAR:
        raise ValueError(f"order book price is outside $0 to $1: {price_pips} pips")
    if centis <= 0:
        raise ValueError(f"order book size is not above zero: {centis} centis")
    return level


def _as_yes_ask(no_bid: OrderBookLevel) -> OrderBookLevel:
    """Turn a NO bid into the YES ask it is.

    A bid of ``p`` for NO is an offer to sell YES at one dollar less ``p``.

    Args:
        no_bid: The bid, at its NO price.

    Returns:
        The equivalent YES ask.
    """
    return OrderBookLevel(
        price=PricePips(PIPS_PER_DOLLAR - no_bid.price.value),
        quantity=no_bid.quantity,
    )


def _level_from_cents(pair: Sequence[int]) -> OrderBookLevel:
    """Read an older ``[cents, contracts]`` pair of whole numbers.

    Args:
        pair: The raw pair. A non-int leaf (e.g. a float) fails loudly when
            wrapped in a unit type.

    Returns:
        The level, at the price of the side it was listed on.
    """
    cents, count = pair
    return _level(cents * PRICE_PIPS_PER_CENT, count * CENTIS_PER_CONTRACT)


def _level_from_dollars(pair: Sequence[object]) -> OrderBookLevel:
    """Read a current ``[dollars, contracts]`` pair of decimal strings.

    Args:
        pair: The raw pair, e.g. ``["0.5400", "120.00"]``.

    Returns:
        The level, at the price of the side it was listed on.
    """
    dollars, count = pair
    return _level(
        scaled_units(dollars, PIPS_PER_DOLLAR, field="orderbook_fp price"),
        scaled_units(count, CENTIS_PER_CONTRACT, field="orderbook_fp count"),
    )


def _raw_levels(
    raw: Mapping[str, object],
) -> tuple[list[OrderBookLevel], list[OrderBookLevel]]:
    """Return a payload's YES bids and YES asks, in whichever shape it uses.

    Args:
        raw: The raw ``/orderbook`` payload.

    Returns:
        The unsorted ``(yes_bids, yes_asks)`` levels.

    Raises:
        TypeError: If the payload holds no book, or one of the wrong shape. Read
            as empty, it would say that nobody is offering anything.
    """
    current = raw.get("orderbook_fp")
    book = raw.get("orderbook") if current is None else current
    if not isinstance(book, Mapping):
        raise TypeError(f"order book is missing or misshapen: {type(book).__name__}")
    if current is None:
        read, yes, no = _level_from_cents, "yes", "no"
    else:
        read, yes, no = _level_from_dollars, "yes_dollars", "no_dollars"
    return (
        [read(pair) for pair in _raw_side(book, yes)],
        [_as_yes_ask(read(pair)) for pair in _raw_side(book, no)],
    )


def _raw_side(book: Mapping[str, object], key: str) -> list[Sequence[Any]]:
    """Return one raw book side as a list of ``[price, count]`` pairs.

    Args:
        book: The raw ``orderbook`` or ``orderbook_fp`` sub-mapping.
        key: The side to extract, e.g. ``"yes"`` or ``"no_dollars"``.

    Returns:
        The raw price/count pairs for that side; an empty list when the side is
        absent or None, which is how Kalshi says that nobody is waiting there.

    Raises:
        TypeError: If the side isn't a list of pairs.
    """
    side = book.get(key)
    if side is None:
        return []
    if not isinstance(side, list) or not all(
        isinstance(pair, list) and len(pair) == _LEVEL_LENGTH for pair in side
    ):
        raise TypeError(f"order book side {key!r} is not a list of pairs")
    return cast("list[Sequence[Any]]", side)


def normalize_order_book(
    ticker: str, raw: Mapping[str, object], fetched_at: datetime
) -> OrderBookSnapshot:
    """Normalize a raw Kalshi order book into an :class:`OrderBookSnapshot`.

    YES levels become YES bids (best-first: descending price); NO levels invert
    into YES asks (best-first: ascending price). Absent, None, or empty sides
    yield empty tuples rather than missing fields. A missing book is refused.

    Args:
        ticker: The market the book belongs to.
        raw: The raw payload, shaped ``{"orderbook_fp": {"yes_dollars": ...,
            "no_dollars": ...}}`` or, in older recordings, ``{"orderbook":
            {"yes": ..., "no": ...}}``.
        fetched_at: When the snapshot was taken.

    Returns:
        The normalized order-book snapshot.

    Raises:
        TypeError: If the book is missing or misshapen, or a leaf has the wrong type.
        ValueError: If a price or a size can't be right (issue #699).
    """
    bids, asks = _raw_levels(raw)
    yes_bids = tuple(sorted(bids, key=_price_value, reverse=True))
    yes_asks = tuple(sorted(asks, key=_price_value))
    return OrderBookSnapshot(
        ticker=ticker, yes_bids=yes_bids, yes_asks=yes_asks, fetched_at=fetched_at
    )


def _resolve_status(raw: Mapping[str, object]) -> Literal["open", "paused", "closed"]:
    """Map raw active flags to the exchange-status literal domain.

    Args:
        raw: The raw payload with ``exchange_active`` / ``trading_active`` flags.

    Returns:
        ``"open"`` when both flags are set, ``"paused"`` when the exchange is up
        but trading is halted, and ``"closed"`` when the exchange is down.
    """
    if not bool(raw.get("exchange_active")):
        return _STATUS_CLOSED
    if bool(raw.get("trading_active")):
        return _STATUS_OPEN
    return _STATUS_PAUSED


def normalize_exchange_status(
    raw: Mapping[str, object], fetched_at: datetime
) -> ExchangeStatus:
    """Normalize raw exchange active-flags into an :class:`ExchangeStatus`.

    Args:
        raw: The raw ``{"exchange_active": ..., "trading_active": ...}`` payload.
        fetched_at: When the status was observed.

    Returns:
        The normalized exchange status.
    """
    return ExchangeStatus(status=_resolve_status(raw), fetched_at=fetched_at)


def stopped_exchanges(raw: Mapping[str, object]) -> frozenset[int]:
    """Return which of Kalshi's exchanges aren't trading (issue #699).

    Kalshi runs several, and can stop one while its overall status stays open.

    Args:
        raw: The raw exchange-status payload.

    Returns:
        The numbers of the stopped ones. Empty when the payload lists none.

    Raises:
        KeyError: If one that isn't trading has no number.
    """
    shards = cast("Sequence[Mapping[str, Any]]", raw.get("exchange_index_statuses"))
    return frozenset(
        shard["exchange_index"]
        for shard in shards or ()
        if _resolve_status(shard) != _STATUS_OPEN
    )

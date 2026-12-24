"""Read one Kalshi account: its cash, holdings, orders and history (issues #676, #694).

Kalshi sends every amount as decimal text, such as ``"0.5600"`` dollars or
``"10.00"`` contracts. Each is turned into whole numbers of small units on the way
in and stays whole from there on. An amount that isn't exact text is refused.

One bad row spoils the whole read. A market listing can drop a bad entry and carry
on, but a holding or an order left out would make the account look safer than it
is, so the caller hears that the account couldn't be read instead.

An account can be split into numbered parts, and Kalshi's listings disagree
about which part they mean when none is named. So one is always named.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, TypeVar, cast

from windbreak.connector.kalshi.normalize import (
    CENTIS_PER_CONTRACT,
    PIPS_PER_DOLLAR,
    scaled_units,
)
from windbreak.connector.models import (
    BalanceSnapshot,
    Fill,
    OpenOrder,
    Position,
    SettledMarket,
)
from windbreak.numeric import (
    MICROS_PER_CENT,
    ContractCentis,
    MoneyMicros,
    PricePips,
    RoundingDirection,
    divide,
)
from windbreak.timekeeping import require_aware

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from windbreak.connector.kalshi.client import KalshiClient

#: What one raw row is turned into.
Row = TypeVar("Row")

#: Micros in one dollar.
_MICROS_PER_DOLLAR: Final = 1_000_000

#: The most rows Kalshi puts on one page.
_ROWS_PER_PAGE: Final = "1000"

#: Every way a row can fail to be the shape Kalshi documents.
_MALFORMED_ROW_ERRORS: Final = (KeyError, TypeError, ValueError, AttributeError)


class AccountUnreadableError(RuntimeError):
    """Raised when Kalshi's answer about the account can't be trusted."""


class Paginate(Protocol):
    """Follows a listing to its last page."""

    def __call__(
        self,
        endpoint: str,
        item_key: str,
        *,
        filters: Mapping[str, str] | None = None,
        required: bool = False,
    ) -> list[Mapping[str, Any]]:
        """Return every row of one listing."""
        ...


def _micros(raw: Mapping[str, Any], field: str) -> int:
    """Return one dollar amount in micros."""
    return scaled_units(raw[field], _MICROS_PER_DOLLAR, field=field)


def _side(raw: Mapping[str, Any]) -> Literal["yes", "no"]:
    """Return which answer an order or a fill is for.

    Kalshi gives a sale the opposite side: selling a "yes" is the same bet as
    buying a "no", at one dollar minus the price.

    Args:
        raw: The raw order or fill.

    Returns:
        The side.

    Raises:
        ValueError: If it is neither.
    """
    side = raw["outcome_side"]
    if side not in ("yes", "no"):
        raise ValueError(f"unknown Kalshi side: {side!r}")
    return cast('Literal["yes", "no"]', side)


def _price_of(pips: int) -> PricePips:
    """Return a price, which on a yes/no market is between nothing and a dollar."""
    if not 0 <= pips <= PIPS_PER_DOLLAR:
        raise ValueError(f"a contract can't cost {pips} pips")
    return PricePips(pips)


def _price(raw: Mapping[str, Any], side: str) -> PricePips:
    """Return the price of an order or a fill, on its own side."""
    field = f"{side}_price_dollars"
    return _price_of(scaled_units(raw[field], PIPS_PER_DOLLAR, field=field))


def _quantity(raw: Mapping[str, Any], field: str) -> ContractCentis:
    """Return a number of contracts that has to be above zero."""
    centis = scaled_units(raw[field], CENTIS_PER_CONTRACT, field=field)
    if centis <= 0:
        raise ValueError(f"Kalshi field {field!r} must be positive: {raw[field]!r}")
    return ContractCentis(centis)


def normalize_position(raw: Mapping[str, Any]) -> Position | None:
    """Turn one raw holding into a position, in terms of "yes" contracts.

    A "no" holding is a negative number of "yes" contracts at one dollar minus the
    price, as :meth:`~windbreak.connector.paper.PaperExchange.get_positions` has
    it. The average price is rounded so that a holding never looks worth more than
    it cost.

    Args:
        raw: One ``market_positions`` row.

    Returns:
        The position, or ``None`` for a market that was traded and is now flat.
    """
    held = scaled_units(raw["position_fp"], CENTIS_PER_CONTRACT, field="position_fp")
    if held == 0:
        return None
    # A pip on a hundredth of a contract is exactly one micro.
    average = divide(
        _micros(raw, "market_exposure_dollars"),
        abs(held),
        rounding=RoundingDirection.UNDERSTATE_EQUITY,
    )
    return Position(
        ticker=raw["ticker"],
        quantity=ContractCentis(held),
        average_price=_price_of(average if held > 0 else PIPS_PER_DOLLAR - average),
    )


def normalize_open_order(raw: Mapping[str, Any]) -> OpenOrder:
    """Turn one raw resting order into an open order.

    Args:
        raw: One ``orders`` row.

    Returns:
        The order, for the contracts still waiting to be filled.

    Raises:
        ValueError: If it isn't resting, which is all that was asked for.
    """
    if raw["status"] != "resting":
        raise ValueError(f"asked for resting orders, got {raw['status']!r}")
    side = _side(raw)
    return OpenOrder(
        id=raw["order_id"],
        ticker=raw["ticker"],
        side=side,
        price=_price(raw, side),
        quantity=_quantity(raw, "remaining_count_fp"),
    )


def _instant(raw: Mapping[str, Any], field: str) -> datetime:
    """Return a stated time in UTC, refusing one with no offset."""
    moment = datetime.fromisoformat(raw[field])
    require_aware(moment, field)
    return moment.astimezone(UTC)


def _filled_at(raw: Mapping[str, Any]) -> datetime:
    """Return when a fill happened, from whichever time Kalshi gave.

    Args:
        raw: The raw fill.

    Returns:
        The instant, in UTC.

    Raises:
        KeyError: If it states no time at all.
        ValueError: If the time has no offset.
    """
    if raw.get("created_time") is None:
        return datetime.fromtimestamp(raw["ts"], UTC)
    return _instant(raw, "created_time")


def normalize_fill(raw: Mapping[str, Any]) -> Fill:
    """Turn one raw fill into ours.

    Args:
        raw: One ``fills`` row.

    Returns:
        The fill. It names its order only if that order was resting, which is what
        :attr:`~windbreak.connector.models.Fill.order_id` is for.
    """
    side = _side(raw)
    taker = raw["is_taker"]
    if not isinstance(taker, bool):
        raise TypeError("Kalshi field 'is_taker' must be true or false")
    return Fill(
        id=raw["fill_id"],
        ticker=raw["ticker"],
        side=side,
        price=_price(raw, side),
        quantity=_quantity(raw, "count_fp"),
        ts=_filled_at(raw),
        order_id=None if taker else raw["order_id"],
    )


def normalize_settled(raw: Mapping[str, Any]) -> SettledMarket:
    """Turn one raw settlement into what the market came to.

    Args:
        raw: One ``settlements`` row. Its payout is in whole cents, unlike every
            other amount.

    Returns:
        The market's cost, fees and payout.

    Raises:
        TypeError: If the payout isn't a whole number.
    """
    revenue = raw["revenue"]
    if type(revenue) is not int:
        raise TypeError("Kalshi field 'revenue' must be a whole number of cents")
    cost = _micros(raw, "yes_total_cost_dollars") + _micros(
        raw, "no_total_cost_dollars"
    )
    return SettledMarket(
        ticker=raw["ticker"],
        settled_at=_instant(raw, "settled_time"),
        cost=MoneyMicros(cost),
        fees=MoneyMicros(_micros(raw, "fee_cost")),
        payout=MoneyMicros(revenue * MICROS_PER_CENT),
    )


class KalshiAccount:
    """The reads of one account, or of one numbered part of it."""

    def __init__(
        self,
        client: KalshiClient,
        paginate: Paginate,
        *,
        clock: Callable[[], datetime],
        subaccount: int = 0,
    ) -> None:
        """Bind the reads to a client.

        Args:
            client: The client, which has to hold a key to be answered.
            paginate: Follows a listing to its last page.
            clock: Stamps when the balance was seen.
            subaccount: Which part of the account to read. ``0`` is the main one.
        """
        self._client = client
        self._paginate = paginate
        self._clock = clock
        self._part = {"subaccount": str(subaccount)}

    def balances(self) -> BalanceSnapshot:
        """Return the cash.

        Kalshi states only what can be spent, with what resting orders hold
        already taken off. It doesn't say how much that is, so the total is the
        same figure: never more than is known to be there.

        Returns:
            The cash, stamped with when it was asked for.

        Raises:
            AccountUnreadableError: If the answer isn't an exact amount.
        """
        seen_at = self._clock()
        response = self._client.get("portfolio", "balance", params=self._part)
        raw = cast("Mapping[str, Any]", response.payload)
        try:
            cash = MoneyMicros(_micros(raw, "balance_dollars"))
        except _MALFORMED_ROW_ERRORS as error:
            raise AccountUnreadableError(
                f"unreadable Kalshi balance: {error}"
            ) from error
        return BalanceSnapshot(total=cash, available=cash, fetched_at=seen_at)

    def positions(self) -> tuple[Position, ...]:
        """Return every holding that hasn't settled, by ticker.

        Returns:
            The holdings.

        Raises:
            AccountUnreadableError: If any row is malformed, or a market is listed
                twice.
        """
        held = [
            position
            for position in self._rows(
                "portfolio/positions", "market_positions", normalize_position
            )
            if position is not None
        ]
        if len({position.ticker for position in held}) != len(held):
            raise AccountUnreadableError("Kalshi listed one market's position twice")
        return tuple(sorted(held, key=lambda position: position.ticker))

    def open_orders(self) -> tuple[OpenOrder, ...]:
        """Return every order still waiting to be filled.

        Returns:
            The orders.

        Raises:
            AccountUnreadableError: If any row is malformed.
        """
        rows = self._rows(
            "portfolio/orders", "orders", normalize_open_order, {"status": "resting"}
        )
        return tuple(rows)

    def fills(self, since: datetime) -> tuple[Fill, ...]:
        """Return every fill after an instant, oldest first.

        Kalshi moves old fills to an archive, and its current listing leaves them
        out without a word. So the archive is read too when it could hold any.

        Args:
            since: The instant, not included.

        Returns:
            The fills, each once.

        Raises:
            AccountUnreadableError: If any row is malformed, or Kalshi doesn't say
                where its archive begins.
            ValueError: If ``since`` has no UTC offset.
        """
        require_aware(since, "since")
        listings = ["portfolio/fills"]
        if since < self._archived_before():
            listings.append("historical/fills")
        # Kalshi's bound is in whole seconds, so ask for one more and trim here.
        after = {"min_ts": str(int(since.timestamp()) - 1)}
        found = {
            fill.id: fill
            for listing in listings
            for fill in self._rows(listing, "fills", normalize_fill, after)
            if fill.ts > since
        }
        return tuple(sorted(found.values(), key=lambda fill: (fill.ts, fill.id)))

    def settled(self, year: int) -> tuple[SettledMarket, ...]:
        """Return what each market that settled in one UTC year came to.

        Kalshi's listing only goes back so far, and says nothing about what it
        leaves out.

        Args:
            year: The year.

        Returns:
            The markets, oldest first.

        Raises:
            AccountUnreadableError: If any row is malformed.
        """
        start, end = (
            int(datetime(y, 1, 1, tzinfo=UTC).timestamp()) for y in (year, year + 1)
        )
        rows = self._rows(
            "portfolio/settlements",
            "settlements",
            normalize_settled,
            {"min_ts": str(start - 1), "max_ts": str(end)},
        )
        return tuple(
            sorted(
                (row for row in rows if row.settled_at.year == year),
                key=lambda row: (row.settled_at, row.ticker),
            )
        )

    def _archived_before(self) -> datetime:
        """Return the instant before which fills are only in the archive."""
        payload = self._client.get("historical", "cutoff").payload
        raw = cast("Mapping[str, Any]", payload)
        try:
            cutoff = datetime.fromisoformat(raw["trades_created_ts"])
            require_aware(cutoff, "trades_created_ts")
        except _MALFORMED_ROW_ERRORS as error:
            raise AccountUnreadableError(
                f"unreadable Kalshi archive date: {error}"
            ) from error
        return cutoff

    def _rows(
        self,
        listing: str,
        key: str,
        normalize: Callable[[Mapping[str, Any]], Row],
        filters: Mapping[str, str] | None = None,
    ) -> list[Row]:
        """Return every row of one listing, all of them readable or none.

        Args:
            listing: The path, such as ``portfolio/orders``.
            key: The key the rows are under.
            normalize: Turns one raw row into ours.
            filters: What to ask for besides the part of the account.

        Returns:
            The rows, in Kalshi's order.

        Raises:
            AccountUnreadableError: If any row is malformed.
        """
        query = {**self._part, "limit": _ROWS_PER_PAGE, **(filters or {})}
        try:
            raws = self._paginate(listing, key, filters=query, required=True)
            return [normalize(raw) for raw in raws]
        except _MALFORMED_ROW_ERRORS as error:
            raise AccountUnreadableError(
                f"unreadable row in Kalshi's {listing}: {error!r}"
            ) from error

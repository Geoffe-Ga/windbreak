"""Reading one Kalshi account from recorded answers (issue #676)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from tests.kalshi_account import (
    ORDER,
    AccountSession,
    connector,
    fill,
    position,
    replies,
    settlement,
)
from windbreak.connector.kalshi.account import AccountUnreadableError
from windbreak.connector.kalshi.client import KalshiApiError, KalshiKeyMissingError
from windbreak.connector.models import Fill, OpenOrder, Position, SettledMarket
from windbreak.connector.validation import SchemaAnomalyHaltError
from windbreak.numeric import ContractCentis, MoneyMicros, PricePips

if TYPE_CHECKING:
    from windbreak.connector.kalshi.adapter import KalshiConnector

_NOW = datetime(2026, 12, 24, tzinfo=UTC)

#: After the archive begins, so only the current listing is read.
_LATELY = datetime(2026, 12, 1, tzinfo=UTC)

#: Every read of the account, by name.
_READS: dict[str, tuple[object, ...]] = {
    "get_balances": (),
    "get_positions": (),
    "get_open_orders": (),
    "get_fills": (_LATELY,),
    "get_settled_markets": (2026,),
}


def _account(
    pages: dict[str, list[dict[str, Any]]] | None = None, **options: Any
) -> tuple[KalshiConnector, AccountSession]:
    """Build a connector over some pages, or over the whole made-up account."""
    session = AccountSession(replies() if pages is None else pages)
    return connector(session, clock=lambda: _NOW, **options), session


def _with(path: str, key: str, *rows: dict[str, Any]) -> KalshiConnector:
    """Build a connector whose one listing has just these rows."""
    pages = replies()
    pages[path] = [{key: list(rows), "cursor": ""}]
    return _account(pages)[0]


def test_the_cash_is_what_can_be_spent() -> None:
    """To the last hundredth of a cent, and no more than Kalshi vouches for."""
    account, _ = _account()

    cash = account.get_balances()

    assert cash.available == cash.total == MoneyMicros(123_456_700)
    assert cash.fetched_at == _NOW


def test_holdings_from_every_page() -> None:
    """In "yes" terms, by ticker, without the market that is flat."""
    account, _ = _account()

    assert account.get_positions() == (
        # $1.00 over 3 contracts is 33.33 cents, rounded down.
        Position("RAIN", ContractCentis(300), PricePips(3_333)),
        # 4 "no" contracts at 25 cents each.
        Position("SNOW", ContractCentis(-400), PricePips(7_500)),
    )


def test_a_no_holding_never_looks_worth_more_than_it_cost() -> None:
    """The "no" average rounds down, so the "yes" price it stands at rounds up."""
    account = _with(
        "/portfolio/positions", "market_positions", position("A", "-3.00", "1.0000")
    )

    (held,) = account.get_positions()

    assert held.average_price == PricePips(10_000 - 3_333)


def test_a_resting_order_is_what_is_left_of_it() -> None:
    """On its own side, at its own side's price."""
    account, session = _account()

    assert account.get_open_orders() == (
        OpenOrder("order-1", "RAIN", "no", PricePips(4_000), ContractCentis(750)),
    )
    assert session.calls[0][1]["status"] == "resting"


def test_fills_come_oldest_first() -> None:
    """From every page, and only the current listing when that is enough."""
    account, session = _account()

    fills = account.get_fills(_LATELY)

    assert [row.id for row in fills] == ["a", "b"]
    assert fills[0] == Fill(
        id="a",
        ticker="RAIN",
        side="yes",
        price=PricePips(5_550),
        quantity=ContractCentis(250),
        ts=datetime(2026, 12, 20, 9, 30, tzinfo=UTC),
        order_id="order-1",
    )
    assert "/historical/fills" not in [path for path, _, _ in session.calls]


def test_old_fills_come_from_the_archive_too() -> None:
    """Kalshi leaves them out of the current listing without saying so."""
    account, _ = _account()

    fills = account.get_fills(datetime(2026, 8, 1, tzinfo=UTC))

    assert [row.id for row in fills] == ["old", "a", "b"]


def test_a_fill_in_both_listings_counts_once() -> None:
    """One can be moved to the archive between the two reads."""
    pages = replies()
    pages["/historical/fills"] = pages["/portfolio/fills"]
    account, _ = _account(pages)

    fills = account.get_fills(datetime(2026, 8, 1, tzinfo=UTC))

    assert [row.id for row in fills] == ["a", "b"]


def test_the_instant_itself_is_left_out() -> None:
    """Asking again from the last fill seen returns only newer ones."""
    account, _ = _account()

    fills = account.get_fills(datetime(2026, 12, 20, 9, 30, tzinfo=UTC))

    assert [row.id for row in fills] == ["b"]


def test_a_fill_that_never_rested_names_no_order() -> None:
    """It can't have retired a resting one."""
    taken = fill("t", "2026-12-20T10:00:00Z", is_taker=True)
    account = _with("/portfolio/fills", "fills", taken)

    assert account.get_fills(_LATELY)[0].order_id is None


def test_a_fill_with_only_the_older_time_field() -> None:
    """Kalshi may state either one."""
    account = _with("/portfolio/fills", "fills", fill("t", None, ts=1_797_000_000))

    assert account.get_fills(_LATELY)[0].ts == datetime.fromtimestamp(
        1_797_000_000, UTC
    )


def test_what_each_market_came_to_in_a_year() -> None:
    """Costs of both sides together, and the payout from whole cents (issue #694)."""
    both = settlement(
        "SUN", "2026-12-31T23:59:59Z", no_total_cost_dollars="0.5000", revenue=125
    )
    before = settlement("OLD", "2025-12-31T23:59:59Z")
    after = settlement("NEW", "2027-01-01T00:00:00Z")
    account = _with("/portfolio/settlements", "settlements", after, both, before)

    assert account.get_settled_markets(2026) == (
        SettledMarket(
            ticker="SUN",
            settled_at=datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC),
            cost=MoneyMicros(1_700_000),
            fees=MoneyMicros(51_200),
            payout=MoneyMicros(1_250_000),
        ),
    )


def test_settled_markets_from_every_page() -> None:
    """Oldest first, whatever order Kalshi lists them in."""
    account, _ = _account()

    markets = account.get_settled_markets(2026)

    assert [market.ticker for market in markets] == ["FOG", "SUN"]


@pytest.mark.parametrize(
    "changes",
    [{"revenue": "300"}, {"revenue": True}, {"fee_cost": 1}, {"settled_time": None}],
)
def test_one_bad_settlement_spoils_the_read(changes: dict[str, Any]) -> None:
    """A payout nobody can read isn't zero."""
    bad = settlement("BAD", "2026-06-01T00:00:00Z", **changes)
    account = _with("/portfolio/settlements", "settlements", bad)

    with pytest.raises(AccountUnreadableError, match="portfolio/settlements"):
        account.get_settled_markets(2026)


def test_an_empty_account() -> None:
    """Nothing held, nothing waiting, nothing traded, and no error."""
    pages = replies()
    pages["/portfolio/positions"] = [{"market_positions": [], "event_positions": []}]
    pages["/portfolio/orders"] = [{"orders": [], "cursor": ""}]
    pages["/portfolio/fills"] = [{"fills": [], "cursor": ""}]
    pages["/portfolio/balance"][0]["balance_dollars"] = "0.0000"
    account, _ = _account(pages)

    assert account.get_balances().available == MoneyMicros(0)
    assert account.get_positions() == ()
    assert account.get_open_orders() == ()
    assert account.get_fills(_LATELY) == ()


@pytest.mark.parametrize(
    "changes",
    [
        {"position_fp": 3},
        {"position_fp": "3.001"},
        {"market_exposure_dollars": 1.5},
        {"market_exposure_dollars": "lots"},
        {"market_exposure_dollars": "-1.0000"},
        {"market_exposure_dollars": "99.0000"},
    ],
)
def test_one_bad_holding_spoils_the_read(changes: dict[str, Any]) -> None:
    """Leaving it out would make the account look safer than it is."""
    bad = {**position("BAD", "3.00", "1.0000"), **changes}
    good = position("GOOD", "3.00", "1.0000")
    account = _with("/portfolio/positions", "market_positions", good, bad)

    with pytest.raises(AccountUnreadableError, match="portfolio/positions"):
        account.get_positions()


def test_a_market_listed_twice_is_refused() -> None:
    """Which one is right can't be known."""
    row = position("A", "3.00", "1.0000")
    account = _with("/portfolio/positions", "market_positions", row, row)

    with pytest.raises(AccountUnreadableError, match="twice"):
        account.get_positions()


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "executed"},
        {"outcome_side": "maybe"},
        {"remaining_count_fp": "0.00"},
        {"no_price_dollars": "1.0100"},
        {"no_price_dollars": None},
    ],
)
def test_one_bad_order_spoils_the_read(changes: dict[str, Any]) -> None:
    """An order that is missed is money nobody knows is promised."""
    account = _with("/portfolio/orders", "orders", ORDER, {**ORDER, **changes})

    with pytest.raises(AccountUnreadableError, match="portfolio/orders"):
        account.get_open_orders()


@pytest.mark.parametrize(
    "changes",
    [{"is_taker": "no"}, {"count_fp": "-1.00"}, {"created_time": "2026-12-20T10:00"}],
)
def test_one_bad_fill_spoils_the_read(changes: dict[str, Any]) -> None:
    """A time with no offset is as bad as no time."""
    bad = fill("x", "2026-12-20T10:00:00Z", **changes)
    bad.update(changes)
    account = _with("/portfolio/fills", "fills", bad)

    with pytest.raises(AccountUnreadableError, match="portfolio/fills"):
        account.get_fills(_LATELY)


def test_a_fill_with_no_time_is_refused() -> None:
    """It can't be put before or after anything."""
    account = _with("/portfolio/fills", "fills", fill("x", None))

    with pytest.raises(AccountUnreadableError):
        account.get_fills(_LATELY)


@pytest.mark.parametrize(
    ("path", "key", "method"),
    [
        ("/portfolio/positions", "market_positions", "get_positions"),
        ("/portfolio/orders", "orders", "get_open_orders"),
        ("/portfolio/fills", "fills", "get_fills"),
        ("/portfolio/settlements", "settlements", "get_settled_markets"),
        ("/portfolio/balance", "balance_dollars", "get_balances"),
        ("/historical/cutoff", "trades_created_ts", "get_fills"),
    ],
)
def test_an_answer_with_its_main_part_missing(path: str, key: str, method: str) -> None:
    """No list at all isn't an empty list."""
    pages = replies()
    del pages[path][0][key]
    account, _ = _account(pages)

    with pytest.raises(AccountUnreadableError):
        getattr(account, method)(*_READS[method])


@pytest.mark.parametrize("method", _READS)
def test_a_field_nobody_knows_stops_the_read(method: str) -> None:
    """Kalshi changed something, and it could be about money."""
    pages = replies()
    for listing in pages.values():
        listing[0]["surprise"] = "1.0000"
    account, _ = _account(pages)

    with pytest.raises(SchemaAnomalyHaltError):
        getattr(account, method)(*_READS[method])


@pytest.mark.parametrize("method", _READS)
def test_without_a_key_nothing_is_sent(method: str) -> None:
    """Not even to find out what Kalshi would say."""
    account, session = _account(signer=None)

    with pytest.raises(KalshiKeyMissingError):
        getattr(account, method)(*_READS[method])

    assert not any(path.startswith("/portfolio") for path, _, _ in session.calls)


@pytest.mark.parametrize("method", _READS)
def test_each_account_read_is_signed_for_its_own_path(method: str) -> None:
    """Without the query, as Kalshi asks. Public reads carry no signature."""
    account, session = _account()

    getattr(account, method)(*_READS[method])

    for path, _, headers in session.calls:
        signed = {"KALSHI-ACCESS-SIGNATURE": f"signed GET /trade-api/v2{path}"}
        assert headers == (signed if path.startswith("/portfolio") else None)


@pytest.mark.parametrize("method", _READS)
def test_the_part_of_the_account_is_always_named(method: str) -> None:
    """Left out, each listing would pick a different one."""
    account, session = _account(subaccount=7)

    getattr(account, method)(*_READS[method])

    asked = [query for path, query, _ in session.calls if "/portfolio" in path]
    assert {query["subaccount"] for query in asked} == {"7"}


def test_a_refused_key_is_reported() -> None:
    """Kalshi's own "no" isn't dressed up as an empty account."""
    account, session = _account()
    session.refusals = 1

    with pytest.raises(KalshiApiError):
        account.get_balances()


def test_the_starting_instant_needs_an_offset() -> None:
    """A time with none means a different moment on every machine."""
    account, _ = _account()

    with pytest.raises(ValueError, match="since"):
        account.get_fills(_LATELY.replace(tzinfo=None))

"""Decide when each market is forecast again (issue #658).

The loop beats every few seconds and a forecast costs real money, so a market is
forecast when it is first picked, and then again only when

* a day has passed (``forecast.refresh.every_hours``), or
* its price has moved a lot since (``forecast.refresh.price_move_pips``): the
  world, or the market's idea of it, has changed.

In between, the last forecast stands. The loop keeps deciding against it at each
beat's price until the Risk Kernel would call it too old to bet on, or the price has
moved a lot. A forecast made before a large move backs no bet, even while there is no
money for a new one: whatever moved the price, the AI hasn't seen it.

A look that came to nothing counts too: the first look may have ruled the research
out. Asking again every beat would pay for the same "no" all day. When the AI didn't
answer at all there is no "no" to go by, so that market is tried again after
:data:`RETRY_AFTER`, and an outage ends by itself (issue #673).

A forecast that is due can still be put off, because today's share of the month's
AI money is spent (:meth:`~windbreak.forecast.budget.ResearchBudget.share_of_today`).
Then a ``ForecastPutOff`` row says so, once a day for each market.

All of it survives a restart. When each market was last looked at is read back off
the ledger, so a restart buys nothing, and so is a forecast that still stands (its
``ForecastRecorded`` row holds the whole of it), so a restart misses no bet either.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Final

from windbreak.forecast.pipeline import ABSTENTION_PROVIDER_UNAVAILABLE
from windbreak.forecast.records import (
    forecast_record_from_payload,
    forecast_record_to_payload,
)
from windbreak.ledger.events import Event

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from windbreak.config.schema import RefreshConfig
    from windbreak.forecast.records import ForecastRecord
    from windbreak.ledger.store import ReverseTypeScan

#: Why a forecast is due.
DUE_FIRST: Final = "first"
DUE_SCHEDULE: Final = "schedule"
DUE_PRICE_MOVE: Final = "price_move"
DUE_RETRY: Final = "retry"

#: How long to wait before asking an AI that didn't answer again. A failed call can
#: still be billed, so this isn't every beat.
RETRY_AFTER: Final = timedelta(hours=1)

#: What a ledgered first look says when the AI gave no usable answer.
_FIRST_LOOK_FAILED: Final = "failed"

#: The payload version stamped on this module's event.
_SCHEMA_VERSION: Final = 1

#: Parts per million in one pip of a dollar.
_PPM_PER_PIP: Final = 100


@dataclass(frozen=True)
class ForecastRecorded(Event):
    """Keeps one whole forecast: its reasons, sources and votes with its number.

    ``ForecastCreated`` holds the headline figures the reports add up. This holds
    the rest, for a restarted loop and for a person asking why.

    Attributes:
        record: The forecast, after it was compared with its rivals.
    """

    record: ForecastRecord
    event_type: str = field(init=False)
    payload_schema_version: int = field(init=False)
    payload: dict[str, object] = field(init=False)

    def __post_init__(self) -> None:
        """Assemble the payload and base fields."""
        payload = forecast_record_to_payload(self.record)
        object.__setattr__(self, "event_type", type(self).__name__)
        object.__setattr__(self, "payload_schema_version", _SCHEMA_VERSION)
        object.__setattr__(self, "payload", payload)


@dataclass(frozen=True)
class ForecastPutOff(Event):
    """Records that a due forecast waits for tomorrow's share of the AI money.

    Attributes:
        market_ticker: The market.
        due_because: Why it was due: one of the ``DUE_*`` codes.
        spent_today_micros: What the AI has cost today, in micros.
        share_micros: Today's share of the month, in micros.
    """

    market_ticker: str
    due_because: str
    spent_today_micros: int
    share_micros: int
    event_type: str = field(init=False)
    payload_schema_version: int = field(init=False)
    payload: dict[str, object] = field(init=False)

    def __post_init__(self) -> None:
        """Assemble the payload and base fields."""
        payload: dict[str, object] = {
            "market_ticker": self.market_ticker,
            "due_because": self.due_because,
            "spent_today_micros": self.spent_today_micros,
            "share_micros": self.share_micros,
        }
        object.__setattr__(self, "event_type", type(self).__name__)
        object.__setattr__(self, "payload_schema_version", _SCHEMA_VERSION)
        object.__setattr__(self, "payload", payload)


@dataclass(frozen=True, slots=True)
class _Look:
    """One time a market was put to the AI.

    Attributes:
        at: When.
        price_pips: What the market cost then, in pips.
        answered: Whether the AI answered.
    """

    at: datetime
    price_pips: int
    answered: bool = True


def _was_answered(row: Mapping[str, object]) -> bool:
    """Say whether the AI answered, going by a ledgered look.

    Args:
        row: A ``ForecastCreated`` or ``FirstLookRecorded`` row's own fields.

    Returns:
        ``False`` when no provider could be reached or the first look failed.
    """
    return (
        row.get("abstention_reason") != ABSTENTION_PROVIDER_UNAVAILABLE
        and row.get("outcome") != _FIRST_LOOK_FAILED
    )


class Timetable:
    """When each market was last forecast, and what came of it."""

    def __init__(self, refresh: RefreshConfig, *, stands_for: timedelta) -> None:
        """Start with no market ever looked at.

        Args:
            refresh: How often to forecast again.
            stands_for: How old a forecast may be and still back a bet
                (keyword-only).
        """
        self._stands_for = stands_for
        self._every = timedelta(hours=refresh.every_hours)
        self._move_pips = refresh.price_move_pips
        self._looks: dict[str, _Look] = {}
        self._forecasts: dict[str, ForecastRecord] = {}
        self._put_off: dict[str, date] = {}
        self._unanswered: set[str] = set()
        self._new: set[str] = set()

    @classmethod
    def from_ledger(
        cls,
        refresh: RefreshConfig,
        store: ReverseTypeScan,
        *,
        stands_for: timedelta,
        at: datetime,
    ) -> Timetable:
        """Read back when each market was last looked at, and what still stands.

        Args:
            refresh: How often to forecast again.
            store: The ledger.
            stands_for: How old a forecast may be and still back a bet.
            at: The current instant.

        Returns:
            The timetable a restarted loop carries on from.
        """
        timetable = cls(refresh, stands_for=stands_for)
        for event_type, price_key, per_pip in (
            ("ForecastCreated", "market_price_baseline_pips", 1),
            ("FirstLookRecorded", "price_ppm", _PPM_PER_PIP),
        ):
            for record in store.iter_records_of_type_reversed(event_type):
                looked_at = datetime.fromisoformat(record.created_at)
                if looked_at <= at - timetable._every:
                    break
                row = json.loads(record.payload_json)["data"]
                look = _Look(looked_at, row[price_key] // per_pip, _was_answered(row))
                newest = timetable._looks.get(row["market_ticker"])
                if newest is None or newest.at < looked_at:
                    timetable._looks[row["market_ticker"]] = look
        for record in store.iter_records_of_type_reversed("ForecastRecorded"):
            forecast = forecast_record_from_payload(
                json.loads(record.payload_json)["data"]
            )
            if at - forecast.created_at > stands_for:
                break
            timetable._forecasts.setdefault(forecast.market_ticker, forecast)
        return timetable

    def due(self, ticker: str, price_pips: int, *, at: datetime) -> str | None:
        """Say why a market is due a forecast, or that it isn't.

        Args:
            ticker: The market.
            price_pips: What it costs now, in pips.
            at: The current instant.

        Returns:
            One of the ``DUE_*`` codes, or ``None``.
        """
        look = self._looks.get(ticker)
        if look is None:
            return DUE_FIRST
        if at - look.at >= self._every:
            return DUE_SCHEDULE
        if not look.answered and at - look.at >= RETRY_AFTER:
            return DUE_RETRY
        return DUE_PRICE_MOVE if self._moved(look, price_pips) else None

    def _moved(self, look: _Look, price_pips: int) -> bool:
        """Say whether the price is far from what it was at a look."""
        return abs(price_pips - look.price_pips) >= self._move_pips

    def looked(
        self,
        ticker: str,
        price_pips: int,
        forecast: ForecastRecord | None,
        *,
        at: datetime,
    ) -> None:
        """Note that a market was put to the AI.

        Args:
            ticker: The market.
            price_pips: What it cost, in pips.
            forecast: What came of it, or ``None`` if there is no forecast.
            at: The current instant.
        """
        reached = forecast is None or (
            forecast.abstention_reason != ABSTENTION_PROVIDER_UNAVAILABLE
        )
        answered = reached and ticker not in self._unanswered
        self._unanswered.discard(ticker)
        self._looks[ticker] = _Look(at, price_pips, answered)
        self._forecasts.pop(ticker, None)
        if forecast is not None:
            self._forecasts[ticker] = forecast
            self._new.add(ticker)

    def has_new(self, tickers: Iterable[str]) -> bool:
        """Say whether any of these markets has a forecast not yet settled."""
        return not self._new.isdisjoint(tickers)

    def settle(self, tickers: Iterable[str]) -> None:
        """Note that these markets' forecasts were compared and kept on the ledger.

        Args:
            tickers: The markets.
        """
        self._new.difference_update(tickers)

    def no_answer(self, ticker: str) -> None:
        """Note that the first look at a market failed.

        It's told before :meth:`looked`, which can't tell a first look that said
        no from one that never answered.

        Args:
            ticker: The market.
        """
        self._unanswered.add(ticker)

    def keep(self, forecast: ForecastRecord) -> None:
        """Replace a market's forecast with the same one, marked by a later check.

        Args:
            forecast: The marked forecast.
        """
        self._forecasts[forecast.market_ticker] = forecast

    def standing(
        self, ticker: str, price_pips: int, *, at: datetime
    ) -> ForecastRecord | None:
        """Return the forecast that still stands for a market.

        Args:
            ticker: The market.
            price_pips: What it costs now, in pips.
            at: The current instant.

        Returns:
            The forecast, or ``None`` when there is none, it is too old, or the price
            has moved a lot since.
        """
        forecast, look = self._forecasts.get(ticker), self._looks.get(ticker)
        if forecast is None or look is None or self._moved(look, price_pips):
            return None
        return None if at - forecast.created_at > self._stands_for else forecast

    def first_put_off_today(self, ticker: str, *, at: datetime) -> bool:
        """Note that a due forecast was put off.

        Args:
            ticker: The market.
            at: The current instant.

        Returns:
            Whether this is the first time this UTC day.
        """
        today = at.astimezone(UTC).date()
        if self._put_off.get(ticker) == today:
            return False
        self._put_off[ticker] = today
        return True

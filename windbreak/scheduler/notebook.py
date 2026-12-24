"""Look at one live market, ask one AI model, and record what came of it.

This is stage 1's first slice (issue #648): the thinnest path from a real market
to a stored forecast. It places no order, builds no order surface, and stores
every forecast as ineligible for live trading.

It is a single pass, run once per command, rather than a hook on the PAPER loop.
The loop beats every few seconds and nothing yet spaces paid forecasts out, so a
hook there would buy one on every beat.

The rule it keeps is that a ``ForecastCreated`` row means an AI model answered.
Every other ending is a :class:`ForecastNotMade` row naming the reason. The
market's price is never written down where a forecast belongs, which is also why
this doesn't run :func:`windbreak.forecast.pipeline.run_pipeline`: that pipeline
stores the price as the probability when it abstains.

The web is searched before the model is asked for its number (issue #651). When
nothing found can be checked, it isn't asked.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Final, Protocol

import requests

from windbreak.connector.interface import UnknownMarketError
from windbreak.connector.kalshi.adapter import KalshiPaginationError
from windbreak.connector.kalshi.client import KalshiApiError
from windbreak.connector.resilience import ConnectorHaltError, MaintenanceHaltError
from windbreak.connector.validation import SchemaAnomalyHaltError
from windbreak.forecast.budget import (
    DailyBudgetExhaustedError,
    MonthlyBudgetExhaustedError,
    PerForecastBudgetExceededError,
)
from windbreak.forecast.pipeline import (
    baseline_probability_ppm,
    normalize_question,
    shrink_toward_baseline,
)
from windbreak.forecast.providers.base import (
    ProviderMarketMetadataRejectedError,
    ProviderVoteError,
    screen_market_metadata,
)
from windbreak.forecast.records import BaselineQuoteSnapshot
from windbreak.ledger import canonical_json
from windbreak.ledger.events import (
    Event,
    ForecastCreated,
    ProviderVoteRecorded,
    counterargument_recorded,
    research_recorded,
)
from windbreak.reports.notebook import AiForecast, NoForecastReason, NotebookEntry
from windbreak.scheduler.screening import (
    ScreenLedgerWriter,
    build_market_list,
    require_candidate_bound,
)
from windbreak.screener import Screener
from windbreak.timekeeping import iso_z

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from windbreak.config.schema import ScreenerConfig
    from windbreak.connector.models import NormalizedMarket, OrderBookSnapshot
    from windbreak.forecast.budget import ResearchBudget
    from windbreak.forecast.challenge import Challenger, Counterargument
    from windbreak.forecast.providers.base import ForecastProvider, ProviderForecast
    from windbreak.forecast.research import Researcher, ResearchResult
    from windbreak.forecast.sandbox import ResearchTools
    from windbreak.forecast.sanitize import Exhibit
    from windbreak.ledger.store import SqliteLedgerStore
    from windbreak.scheduler.screening import MarketList

_LOGGER = logging.getLogger(__name__)

#: The component label stamped on every row this module appends.
_COMPONENT: Final = "scheduler"

#: Payload schema version of :class:`ForecastNotMade`.
_SCHEMA_VERSION: Final = 1

#: The one model asked is the first and only voter.
_VOTE_INDEX: Final = 0

#: Every way the venue can fail to describe a market, none of which leaves a
#: question to write a note about. A book entry that isn't an exact price or size is
#: an ``UnknownMarketError`` (issue #701).
_UNREADABLE_MARKET_ERRORS: Final = (
    UnknownMarketError,
    KalshiApiError,
    KalshiPaginationError,
    MaintenanceHaltError,
    ConnectorHaltError,
    SchemaAnomalyHaltError,
    requests.RequestException,
)


class MarketUnreadableError(RuntimeError):
    """Raised when the market can't be read, or its text isn't safe to use."""


class MarketReader(Protocol):
    """The venue reads this needs. No order and no account method exists."""

    def list_markets(self) -> tuple[NormalizedMarket, ...]:
        """Return every open market."""
        ...

    def get_market(self, ticker: str) -> NormalizedMarket:
        """Return the market named ``ticker``."""
        ...

    def get_order_book(self, ticker: str) -> OrderBookSnapshot:
        """Return the current book for ``ticker``."""
        ...


@dataclass(frozen=True)
class ForecastNotMade(Event):
    """Records that a market was looked at and got no forecast.

    Carries no probability and no price, so no reader can mistake the row for a
    forecast or score it as one.

    Attributes:
        market_ticker: The market looked at.
        reason: The :class:`~windbreak.reports.notebook.NoForecastReason` token.
        failure_code: The AI provider's failure code, or ``""`` when no call
            failed.
    """

    market_ticker: str
    reason: str
    failure_code: str
    event_type: str = field(init=False)
    payload_schema_version: int = field(init=False)
    payload: dict[str, object] = field(init=False)

    def __post_init__(self) -> None:
        """Assemble the payload and derive the base ``Event`` fields."""
        object.__setattr__(self, "event_type", type(self).__name__)
        object.__setattr__(self, "payload_schema_version", _SCHEMA_VERSION)
        object.__setattr__(
            self,
            "payload",
            {
                "market_ticker": self.market_ticker,
                "reason": self.reason,
                "failure_code": self.failure_code,
            },
        )


@dataclass(frozen=True, slots=True)
class NotebookAi:
    """The one AI model a run uses, in each of its three jobs.

    Attributes:
        researcher: It searches the web for the question.
        challenger: It argues against its first answer.
        provider: It gives the answer that is kept. Priced and retried, like the
            other two.
    """

    researcher: Researcher
    challenger: Challenger
    provider: ForecastProvider


@dataclass(frozen=True, slots=True)
class NotebookDeps:
    """Everything one look at a market needs.

    Attributes:
        market_data: The venue, narrowed to its public reads.
        store: The ledger every row is appended to.
        budget: The AI spending guard, opened on the ledger's own day so far.
        ai: The one AI model to use, or None when no key for one is set.
        clock: Returns the current time, with a UTC offset.
        research_tools: The sandboxed tools the pages it names are read through.
        answer_may_cost_micros: The most one answer may cost, its research
            included, in micros. The month's limit is kept by not asking once
            less than this is left.
        price_weight_ppm: How much of the blend is the market price, in ppm.
    """

    market_data: MarketReader
    store: SqliteLedgerStore
    budget: ResearchBudget
    ai: NotebookAi | None
    research_tools: ResearchTools
    clock: Callable[[], datetime]
    answer_may_cost_micros: int
    price_weight_ppm: int


@dataclass(frozen=True, slots=True)
class _Groundwork:
    """What is done on a question before the model gives its answer.

    Attributes:
        research: What was found on the web.
        counterargument: What came of arguing the other side, or ``None`` before
            that is tried.
        budget: What is left for this forecast, its own limit included.
    """

    research: ResearchResult
    counterargument: Counterargument | None
    budget: ResearchBudget

    @property
    def exhibits(self) -> tuple[Exhibit, ...]:
        """Return what the model is shown beside the question."""
        note = None if self.counterargument is None else self.counterargument.note()
        shown = self.research.exhibits
        return shown if note is None else (*shown, note)

    @property
    def cost_micros(self) -> int:
        """Return what the work cost, in micros."""
        argued = self.counterargument
        return self.research.cost_micros + (0 if argued is None else argued.cost_micros)


class _NoForecastError(Exception):
    """Carries the reason a look at a market ended without a forecast.

    Attributes:
        reason: Why there is no forecast.
        failure_code: The provider's failure code, or ``""``.
    """

    def __init__(self, reason: NoForecastReason, failure_code: str = "") -> None:
        """Store the reason and any provider failure code.

        Args:
            reason: Why there is no forecast.
            failure_code: The provider's failure code, or ``""``.
        """
        self.reason = reason
        self.failure_code = failure_code
        super().__init__(reason.value)


def pick_markets(deps: NotebookDeps, config: ScreenerConfig) -> MarketList:
    """Choose which live markets to ask the AI about (issue #649).

    Costs nothing: the filters read public prices and volumes, and no AI model
    has a say.

    Args:
        deps: The run's dependencies.
        config: The filters' settings, and how many markets to pick.

    Returns:
        The markets picked, busiest first, and how many were looked through.

    Raises:
        MarketUnreadableError: If the list can't be read, or holds no market
            that can. An exchange always has open markets, so an empty list
            means its format changed and not that there is nothing to forecast.
        ValueError: If the configured number of markets is below one.
    """
    screener = Screener(
        config,
        ScreenLedgerWriter(deps.store, component=_COMPONENT),
        clock=deps.clock,
    )
    limit = require_candidate_bound(config.max_candidates_per_tick)
    try:
        found = build_market_list(
            deps.market_data, screener, deps.store, max_candidates=limit
        )
    except _UNREADABLE_MARKET_ERRORS as error:
        raise MarketUnreadableError(
            f"couldn't read the exchange's market list: {type(error).__name__}: {error}"
        ) from error
    if not found.listed:
        raise MarketUnreadableError("the exchange listed no market that can be read")
    return found


def forecast_market(deps: NotebookDeps, ticker: str) -> NotebookEntry:
    """Look at one market and record a forecast, or record why there is none.

    Args:
        deps: The venue, ledger, spending guard, AI model and clock.
        ticker: The market to look at.

    Returns:
        The entry to write in the notebook.

    Raises:
        MarketUnreadableError: If the market can't be read, or its text fails
            the screen every question passes before an AI sees it. Nothing is
            ledgered and nothing is spent.
    """
    market = _readable_market(deps, ticker)
    try:
        outcome: AiForecast | NoForecastReason = _forecast(deps, market)
    except _NoForecastError as gap:
        outcome = gap.reason
        deps.store.append(
            ForecastNotMade(
                component=_COMPONENT,
                market_ticker=market.ticker,
                reason=gap.reason.value,
                failure_code=gap.failure_code,
            )
        )
    return NotebookEntry(
        question=market.title,
        settles_at=market.expected_resolution_time or market.close_time,
        outcome=outcome,
    )


def _readable_market(deps: NotebookDeps, ticker: str) -> NormalizedMarket:
    """Read one market and screen its text.

    Args:
        deps: The run's dependencies.
        ticker: The market to read.

    Returns:
        The market.

    Raises:
        MarketUnreadableError: If the venue won't describe it, or its text fails
            the screen.
    """
    try:
        market = deps.market_data.get_market(ticker)
        screen_market_metadata(market)
    except _UNREADABLE_MARKET_ERRORS as error:
        raise _unreadable(ticker, error) from error
    except ProviderMarketMetadataRejectedError as error:
        raise MarketUnreadableError(f"market {ticker!r}: {error}") from error
    return market


def _unreadable(ticker: str, error: Exception) -> MarketUnreadableError:
    """Word a venue failure for the operator.

    Args:
        ticker: The market being read.
        error: What went wrong.

    Returns:
        The error to raise.
    """
    return MarketUnreadableError(
        f"couldn't read market {ticker!r} from the exchange: "
        f"{type(error).__name__}: {error}"
    )


def _forecast(deps: NotebookDeps, market: NormalizedMarket) -> AiForecast:
    """Ask the AI about a readable market, and ledger its answer.

    The checks run cheapest first, so nothing is spent on a market that has no
    price to compare with or on a day whose ceiling is already reached.

    Args:
        deps: The run's dependencies.
        market: The market to ask about.

    Returns:
        The answer and the price beside it.

    Raises:
        _NoForecastError: If any step means no AI model answered.
        MarketUnreadableError: If the market's book can't be read.
    """
    if deps.ai is None:
        raise _NoForecastError(NoForecastReason.AI_UNAVAILABLE)
    baseline = _price_now(deps, market)
    asked_at = deps.clock()
    try:
        deps.budget.ensure_day_open(
            at=asked_at, may_cost_micros=deps.answer_may_cost_micros
        )
    except MonthlyBudgetExhaustedError as error:
        raise _NoForecastError(NoForecastReason.MONTHLY_SPENDING_LIMIT) from error
    except DailyBudgetExhaustedError as error:
        raise _NoForecastError(NoForecastReason.SPENDING_LIMIT) from error
    work = _prepare(deps, deps.ai, market, asked_at)
    answer = _ask(deps, deps.ai.provider, market, baseline, asked_at, work)
    blend_ppm = shrink_toward_baseline(
        answer.probability_ppm,
        baseline_probability_ppm(baseline),
        deps.price_weight_ppm,
    )
    _ledger_forecast(deps, market, baseline, answer, blend_ppm, asked_at, work)
    return AiForecast(
        probability_ppm=answer.probability_ppm,
        market_price_pips=baseline.price_pips,
        blend_ppm=blend_ppm,
    )


def _price_now(deps: NotebookDeps, market: NormalizedMarket) -> BaselineQuoteSnapshot:
    """Read what a "yes" costs right now.

    Args:
        deps: The run's dependencies.
        market: The market to price.

    Returns:
        The best offer, stamped with when it was read.

    Raises:
        _NoForecastError: If nobody is offering. A bid alone is not a price anyone
            could buy at, and none is made up.
        MarketUnreadableError: If the venue won't return a readable book.
    """
    try:
        book = deps.market_data.get_order_book(market.ticker)
    except _UNREADABLE_MARKET_ERRORS as error:
        raise _unreadable(market.ticker, error) from error
    if not book.yes_asks:
        raise _NoForecastError(NoForecastReason.NO_MARKET_PRICE)
    return BaselineQuoteSnapshot(
        snapshot_id=f"{market.ticker}-{int(book.fetched_at.timestamp())}",
        price_pips=book.yes_asks[0].price.value,
        fetched_at=book.fetched_at,
    )


def _prepare(
    deps: NotebookDeps, ai: NotebookAi, market: NormalizedMarket, asked_at: datetime
) -> _Groundwork:
    """Research the question and argue the other side, charging what each costs.

    Args:
        deps: The run's dependencies.
        ai: The model doing the work.
        market: The market to work on.
        asked_at: When it was asked, which picks the day it is charged to.

    Returns:
        The evidence, with at least one checked quote, and the case against the
        first answer, or that it wasn't made.

    Raises:
        _NoForecastError: If the model gave no answer, nothing it found could be
            checked, or the work went over what one forecast may cost.
    """
    research = ai.researcher.research(
        market,
        tools=deps.research_tools,
        created_at=asked_at,
        max_pages=deps.budget.max_pages,
    )
    work = _Groundwork(research, None, deps.budget)
    work = _charge_step(deps, market, work, research.cost_micros, asked_at)
    if research.abstention_reason is not None:
        _ledger_groundwork(deps, market, work, forecast_id="")
        if research.failure_code:
            raise _NoForecastError(NoForecastReason.AI_NO_ANSWER, research.failure_code)
        raise _NoForecastError(NoForecastReason.NO_EVIDENCE, research.abstention_reason)
    argued = ai.challenger.challenge(
        market, quotes=research.exhibits, asked_at=asked_at
    )
    work = replace(work, counterargument=argued)
    return _charge_step(deps, market, work, argued.cost_micros, asked_at)


def _charge_step(
    deps: NotebookDeps,
    market: NormalizedMarket,
    work: _Groundwork,
    cost_micros: int,
    asked_at: datetime,
) -> _Groundwork:
    """Charge one step before the answer, against this forecast's own limit.

    Args:
        deps: The run's dependencies.
        market: The market the money was spent on.
        work: What has been done, the step included.
        cost_micros: What the step cost, in micros.
        asked_at: When it was asked, which picks the day it is charged to.

    Returns:
        ``work`` with the budget left for the rest of the forecast.

    Raises:
        _NoForecastError: If the forecast is now over what it may cost, so no
            answer is bought.
    """
    try:
        budget = work.budget.charge_stage(
            cost_micros, market_ticker=market.ticker, at=asked_at
        )
    except PerForecastBudgetExceededError as error:
        _ledger_groundwork(deps, market, work, forecast_id="")
        raise _NoForecastError(NoForecastReason.RESEARCH_TOO_COSTLY) from error
    return replace(work, budget=budget)


def _ledger_groundwork(
    deps: NotebookDeps,
    market: NormalizedMarket,
    work: _Groundwork,
    *,
    forecast_id: str,
) -> None:
    """Append what was done on the question before the answer.

    Args:
        deps: The run's dependencies.
        market: The market worked on.
        work: What was found, what was thrown out, and what was argued.
        forecast_id: The forecast it fed, or ``""`` for none (keyword-only).
    """
    deps.store.append(
        research_recorded(
            work.research.to_payload(),
            component=_COMPONENT,
            forecast_id=forecast_id,
            market_ticker=market.ticker,
        )
    )
    if work.counterargument is None:
        return
    deps.store.append(
        counterargument_recorded(
            work.counterargument.to_payload(),
            component=_COMPONENT,
            forecast_id=forecast_id,
            market_ticker=market.ticker,
        )
    )


def _ask(
    deps: NotebookDeps,
    provider: ForecastProvider,
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    asked_at: datetime,
    work: _Groundwork,
) -> ProviderForecast:
    """Ask the AI model once, and charge whatever that cost.

    Args:
        deps: The run's dependencies.
        provider: The model to ask.
        market: The market to ask about.
        baseline: The price the question is asked against.
        asked_at: When it was asked, which picks the day it is charged to.
        work: What it is shown: the checked quotes and the case against the
            first answer.

    Returns:
        The model's usable answer.

    Raises:
        _NoForecastError: If the call failed or the model declined.
    """
    try:
        answer = provider.forecast(market, baseline, _VOTE_INDEX, work.exhibits)
    except ProviderVoteError as error:
        _charge(work.budget, market, error.cost_micros, asked_at)
        _ledger_groundwork(deps, market, work, forecast_id="")
        raise _NoForecastError(
            NoForecastReason.AI_NO_ANSWER, error.failure_code
        ) from error
    _charge(work.budget, market, answer.cost_micros, asked_at)
    if answer.abstain:
        _ledger_groundwork(deps, market, work, forecast_id="")
        raise _NoForecastError(NoForecastReason.AI_DECLINED)
    return answer


def _charge(
    budget: ResearchBudget,
    market: NormalizedMarket,
    cost_micros: int,
    asked_at: datetime,
) -> None:
    """Count one call's cost against the day.

    A cost above the per-forecast ceiling is ledgered as a breach by the budget
    itself, and logged here. It doesn't undo the answer: the money is spent, and
    hiding a real forecast wouldn't bring it back.

    Args:
        budget: What is left for this forecast.
        market: The market the money was spent on.
        cost_micros: What the call cost, in micros.
        asked_at: When it was asked.
    """
    try:
        budget.charge_forecast(cost_micros, market_ticker=market.ticker, at=asked_at)
    except PerForecastBudgetExceededError as error:
        _LOGGER.warning(
            "forecast of %s cost more than one may: %s",
            market.ticker,
            error,
            extra={"component": _COMPONENT},
        )


def _ledger_forecast(
    deps: NotebookDeps,
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    answer: ProviderForecast,
    blend_ppm: int,
    asked_at: datetime,
    work: _Groundwork,
) -> None:
    """Append the forecast and the model that made it.

    Args:
        deps: The run's dependencies.
        market: The market forecast.
        baseline: The price it is compared with.
        answer: The model's answer.
        blend_ppm: That answer blended with the price, in ppm.
        asked_at: When it was asked.
        work: What it was based on.
    """
    identity = [normalize_question(market), baseline.snapshot_id, iso_z(asked_at)]
    forecast_id = hashlib.sha256(
        canonical_json({"identity": identity}).encode("utf-8")
    ).hexdigest()
    deps.store.append(
        ForecastCreated(
            component=_COMPONENT,
            forecast_id=forecast_id,
            market_ticker=market.ticker,
            probability_ppm=blend_ppm,
            ai_probability_ppm=answer.probability_ppm,
            eligible_for_live=False,
            abstention_reason=None,
            research_cost_micros=work.cost_micros + answer.cost_micros,
            market_price_baseline_pips=baseline.price_pips,
        )
    )
    _ledger_groundwork(deps, market, work, forecast_id=forecast_id)
    deps.store.append(
        ProviderVoteRecorded(
            component=_COMPONENT,
            forecast_id=forecast_id,
            market_ticker=market.ticker,
            provider=answer.provider,
            model_version=answer.model_version,
            vote_index=_VOTE_INDEX,
            cost_micros=answer.cost_micros,
            outcome="voted",
            failure_code="",
        )
    )

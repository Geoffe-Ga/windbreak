"""The cheap first look that decides which markets deserve full research (SPEC S8.4).

Full research (:func:`windbreak.forecast.pipeline.run_pipeline`) is where the AI
bill goes. In front of it stands one call to a low-cost model, which reads the
same question and rules the full forecast will read and gives its own number. If
that number is close to the price there is nothing to bet on, so the research is
not bought. Full research runs when the two differ by at least the threshold,
when an operator or a refresh asks for it, or when the cheap model says it can't
tell.

The first look is an ordinary vote, asked through the same
:class:`~windbreak.forecast.providers.base.ForecastProvider` seam as the votes of
a full forecast. It therefore gets the same prompt, screening, strict parsing,
retries and metered cost, and like them it is never shown the price: a model
shown the price repeats it, and a first look that repeats the price would skip
everything.

A first look that fails is not an answer. No research follows, no number stands
in for it, and what the attempt cost is still charged.

Every decision is recorded through :class:`TriageLedgerWriter` *before* any full
research starts, with the model's number beside the price, so skipped markets
can be checked later against how they turned out. All arithmetic is integer-only
(SPEC S6.1).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, NamedTuple, Protocol

from windbreak.forecast.pipeline import baseline_probability_ppm
from windbreak.forecast.providers.base import ProviderVoteError, screen_market_metadata
from windbreak.forecast.providers.fixture import FixtureVoteProvider
from windbreak.timekeeping import iso_z

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime

    from windbreak.connector.models import NormalizedMarket
    from windbreak.forecast.budget import ResearchBudget
    from windbreak.forecast.cassettes import LlmTransport
    from windbreak.forecast.providers.base import ForecastProvider
    from windbreak.forecast.records import BaselineQuoteSnapshot, ForecastRecord

#: How far the first look must be from the price before full research runs, in
#: ppm (SPEC S16 default: 5 points).
TRIAGE_THRESHOLD_PPM = 50_000

#: Event type recorded when the first look rules out full research.
TRIAGE_STOP_EVENT = "TRIAGE_STOP"

#: Event type recorded when full research follows the first look.
TRIAGE_PROCEED_EVENT = "TRIAGE_PROCEED"

#: Event type recorded when the first look got no usable answer.
TRIAGE_FAILED_EVENT = "TRIAGE_FAILED"

#: The first look is one vote, so it is always vote zero.
_ONLY_VOTE_INDEX: Final = 0

#: What a first-look model declares as its training cutoff. Config names the
#: model alone, and nothing reads a first look's cutoff.
_CUTOFF_NOT_RECORDED: Final = "not-recorded"


class TriageModel(NamedTuple):
    """The model that takes the first look.

    A plain structural pair, so a config->forecast wiring layer can build one
    from a :class:`windbreak.config.schema.ModelRef` without this package ever
    importing ``windbreak.config`` (the SPEC S8.3 sandbox boundary).

    Attributes:
        provider: The LLM provider identifier.
        model_version: The pinned model version string.
    """

    provider: str
    model_version: str

    @property
    def training_cutoff(self) -> str:
        """Say that no cutoff is recorded, so this can stand as a vote member."""
        return _CUTOFF_NOT_RECORDED


#: The model that takes the first look unless the operator names another:
#: OpenAI's smallest current model. Mirror-equal to the config default, pinned
#: by test.
_DEFAULT_TRIAGE_MODEL: Final = TriageModel("openai", "gpt-6-luna")


class FirstLook(NamedTuple):
    """The first-look model and the provider that asks it.

    Attributes:
        model: The model, for the record.
        provider: What puts the question to it.
    """

    model: TriageModel
    provider: ForecastProvider


@dataclass(frozen=True, slots=True)
class TriagePrior:
    """What the first look said, and what it cost.

    Attributes:
        prior_ppm: The model's probability, in ppm, or ``None`` when it declined
            to give one or never answered.
        cost_micros: What asking cost, in micros.
        failure_code: Why there is no answer, or ``""`` when the model answered
            (declining is an answer).
    """

    prior_ppm: int | None
    cost_micros: int
    failure_code: str = ""


@dataclass(frozen=True, slots=True)
class TriageEvent:
    """One recorded first-look decision (mirrors ``ConnectorEvent``).

    Attributes:
        event_type: ``TRIAGE_STOP``, ``TRIAGE_PROCEED`` or ``TRIAGE_FAILED``.
        payload: The JSON-safe event body (int/str/bool leaves, and ``None``
            only for a first look with no number).
        ts: ISO-8601 UTC timestamp of when the event was created.
    """

    event_type: str
    payload: Mapping[str, object]
    ts: str


class TriageLedgerWriter(Protocol):
    """The seam through which a first-look decision is persisted."""

    def record(self, event: TriageEvent) -> None:
        """Persist a triage event.

        Args:
            event: The event to persist.
        """
        ...


class InMemoryTriageLedger:
    """A :class:`TriageLedgerWriter` that retains events in memory for tests."""

    def __init__(self) -> None:
        """Initialize with an empty event log."""
        self._events: list[TriageEvent] = []

    def record(self, event: TriageEvent) -> None:
        """Append a triage event to the in-memory log.

        Args:
            event: The event to retain.
        """
        self._events.append(event)

    def events_by_type(self, event_type: str) -> tuple[TriageEvent, ...]:
        """Return every retained event of a given type, in record order.

        Args:
            event_type: The event kind to filter by.

        Returns:
            The matching events.
        """
        return tuple(event for event in self._events if event.event_type == event_type)


def _ask(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    provider: ForecastProvider,
) -> TriagePrior:
    """Put the market's question to the first-look model.

    Args:
        market: The market to look at.
        baseline: The baseline quote snapshot.
        provider: What puts the question to the model.

    Returns:
        The model's answer and what it cost.

    Raises:
        ProviderVoteError: If no usable answer came back.
    """
    answer = provider.forecast(market, baseline, _ONLY_VOTE_INDEX, ())
    return TriagePrior(
        prior_ppm=None if answer.abstain else answer.probability_ppm,
        cost_micros=answer.cost_micros,
    )


def run_stage0_prior(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    *,
    transport: LlmTransport,
    model: TriageModel = _DEFAULT_TRIAGE_MODEL,
) -> TriagePrior:
    """Take one first look over a bare transport, unretried and unpriced.

    This is what the recording script drives. The loop asks through a
    :class:`FirstLook`, whose provider adds retries and a metered cost.

    Args:
        market: The market to look at.
        baseline: The baseline quote snapshot.
        transport: The LLM transport for the single call (keyword-only).
        model: The model to ask (keyword-only).

    Returns:
        The model's answer.

    Raises:
        ProviderVoteError: If no usable answer came back.
    """
    return _ask(market, baseline, FixtureVoteProvider(transport, model))


def should_run_full_pipeline(
    prior_ppm: int | None,
    baseline_ppm: int,
    *,
    triage_threshold_ppm: int,
    operator_flagged: bool,
    refresh_triggered: bool,
) -> bool:
    """Decide whether the market deserves full research (SPEC S8.4).

    Args:
        prior_ppm: The first look's probability, in ppm, or ``None`` when the
            cheap model declined. "I can't tell" is no reason to skip a market.
        baseline_ppm: The executable price as a probability, in ppm.
        triage_threshold_ppm: The smallest difference that is worth research
            (inclusive, per SPEC).
        operator_flagged: Whether an operator asked for full research.
        refresh_triggered: Whether a refresh asked for full research.

    Returns:
        ``True`` if full research should run, else ``False``.
    """
    return (
        operator_flagged
        or refresh_triggered
        or prior_ppm is None
        or abs(prior_ppm - baseline_ppm) >= triage_threshold_ppm
    )


def _decision(prior: TriagePrior, *, worth_research: bool, forced: bool) -> str:
    """Name the event a first look is recorded as.

    Args:
        prior: What the first look said.
        worth_research: Whether its number, or a flag, calls for full research.
        forced: Whether an operator or a refresh asked for full research, which
            no first look can overrule.

    Returns:
        The event type.
    """
    if prior.failure_code and not forced:
        return TRIAGE_FAILED_EVENT
    return TRIAGE_PROCEED_EVENT if worth_research else TRIAGE_STOP_EVENT


def run_triaged_pipeline(
    market: NormalizedMarket,
    baseline: BaselineQuoteSnapshot,
    *,
    first_look: FirstLook,
    run_full: Callable[[ResearchBudget], ForecastRecord],
    ledger: TriageLedgerWriter,
    created_at: datetime,
    budget: ResearchBudget,
    triage_threshold_ppm: int = TRIAGE_THRESHOLD_PPM,
    operator_flagged: bool = False,
    refresh_triggered: bool = False,
) -> ForecastRecord | None:
    """Take a first look, then run full research only if it is worth it.

    ``budget`` has no default, so an unbudgeted run can't be expressed. The day
    and month are checked before the first look, which is itself a paid call.
    Its cost is charged as soon as it is known, and full research then runs on
    what is left of the same forecast's ceiling.

    Args:
        market: The market under forecast.
        baseline: The baseline quote snapshot the forecast is struck against.
        first_look: The cheap model and what asks it (keyword-only).
        run_full: Runs full research on the budget it is handed (keyword-only).
            Called at most once, and only when research is worth buying. A
            callable, so this module needs none of the settings that shape a
            full forecast and can't quietly run one without them.
        ledger: Where the decision is recorded (keyword-only).
        created_at: The injected creation instant, for determinism
            (keyword-only).
        budget: The research budget guarding this run (keyword-only).
        triage_threshold_ppm: The smallest difference from the price that is
            worth research (keyword-only).
        operator_flagged: Whether an operator asked for full research
            (keyword-only).
        refresh_triggered: Whether a refresh asked for full research
            (keyword-only).

    Returns:
        The full forecast, or ``None`` when full research did not run because
        the first look ruled it out or failed. The recorded event says which.

    Raises:
        ProviderMarketMetadataRejectedError: If the market's own text fails the
            S8.5 screen. Raised first, before anything is paid for or recorded.
        MonthlyBudgetExhaustedError: If the month has no room for this forecast.
        DailyBudgetExhaustedError: If the UTC day is already exhausted.
        PerForecastBudgetExceededError: If the run costs more than one forecast
            may.
    """
    screen_market_metadata(market)
    budget.ensure_day_open(at=created_at)
    try:
        prior = _ask(market, baseline, first_look.provider)
    except ProviderVoteError as failed:
        prior = TriagePrior(None, failed.cost_micros, failed.failure_code)
    baseline_ppm = baseline_probability_ppm(baseline)
    decision = _decision(
        prior,
        worth_research=should_run_full_pipeline(
            prior.prior_ppm,
            baseline_ppm,
            triage_threshold_ppm=triage_threshold_ppm,
            operator_flagged=operator_flagged,
            refresh_triggered=refresh_triggered,
        ),
        forced=operator_flagged or refresh_triggered,
    )
    payload: dict[str, object] = {
        "market_ticker": market.ticker,
        "prior_ppm": prior.prior_ppm,
        "baseline_ppm": baseline_ppm,
        "triage_threshold_ppm": triage_threshold_ppm,
        "operator_flagged": operator_flagged,
        "refresh_triggered": refresh_triggered,
        "triage_cost_micros": prior.cost_micros,
        "triage_provider": first_look.model.provider,
        "triage_model_version": first_look.model.model_version,
        "failure_code": prior.failure_code,
    }
    ledger.record(TriageEvent(decision, payload, iso_z(created_at)))
    remaining = budget.charge_stage(
        prior.cost_micros, market_ticker=market.ticker, at=created_at
    )
    if decision != TRIAGE_PROCEED_EVENT:
        return None
    return run_full(remaining)

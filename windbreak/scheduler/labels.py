"""Have an AI label what each market depends on, and keep the answer (issue #669).

SPEC S9.9 caps how much money can sit on markets that move together. That needs a
label on every market, and a market with none isn't bet on. This gets the label:

* a market the loop is ready to bet on, with no label yet, is put to the first
  model of the vote ensemble, once (:mod:`windbreak.forecast.drivers`);
* the answer goes on the ledger as a ``MarketLabelled`` row, with which model
  gave it and when, and is used from then on;
* "none of these fits" is an answer too. It is kept, so the question isn't paid
  for again, and the market isn't bet on;
* an answer that can't be read isn't kept. The market isn't bet on this time, and
  is asked about again next time.

The owner overrides a label by naming the market under ``correlation.tags``. Such
a market is never put to the AI, and what the AI said about it earlier is ignored
(:func:`windbreak.selector.correlation.effective_buckets`).

The question costs money when the model is live, so it runs inside the research
budget and its cost is recorded with the rest.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Final

from windbreak.forecast.budget import (
    DailyBudgetExhaustedError,
    MonthlyBudgetExhaustedError,
    PerForecastBudgetExceededError,
)
from windbreak.forecast.drivers import DriverList, ask_drivers
from windbreak.forecast.providers.base import ProviderVoteError
from windbreak.ledger.events import Event
from windbreak.scheduler.exposure import declared_correlation_tags
from windbreak.scheduler.provider_wiring import (
    is_live_mode,
    price_table_from_config,
    rate_table_from_config,
)
from windbreak.selector.correlation import (
    GEOPOLITICS_MEANING,
    GEOPOLITICS_PREFIX,
    SEED_BUCKET_MEANINGS,
    CorrelationTag,
)
from windbreak.timekeeping import iso_z, require_aware

if TYPE_CHECKING:
    from collections.abc import Mapping

    from windbreak.config.schema import WindbreakConfig
    from windbreak.connector.models import NormalizedMarket
    from windbreak.forecast.budget import ResearchBudget, TokenUsage
    from windbreak.forecast.cassettes import LlmTransport
    from windbreak.forecast.providers import EnsembleMemberLike
    from windbreak.ledger.store import LedgerStore, ReverseTypeScan

_LOGGER = logging.getLogger(__name__)

#: The event type every stored label is ledgered under.
MARKET_LABELLED_EVENT_TYPE: Final = "MarketLabelled"

#: The payload version stamped on this module's event.
_SCHEMA_VERSION: Final = 1

#: The component label stamped on every row this module appends.
_COMPONENT: Final = "scheduler"

#: Who gave a stored label: always the AI. The owner's are in the settings.
_SOURCE: Final = "llm"

#: A region as the AI has to write one, so that one place has one spelling.
_REGION: Final = re.compile(r"[a-z]+(-[a-z]+)*")

#: The names the AI is offered, and what each covers.
_MEANINGS: Final = {
    **SEED_BUCKET_MEANINGS,
    f"{GEOPOLITICS_PREFIX}<region>": f"{GEOPOLITICS_MEANING}. Write the region in "
    f"lower case with hyphens, such as {GEOPOLITICS_PREFIX}middle-east",
}


@dataclass(frozen=True)
class MarketLabelled(Event):
    """Records what the AI said one market depends on (SPEC S9.9, issue #669).

    Attributes:
        market_ticker: The market.
        bucket_ids: The drivers it named. Empty when it said none fits.
        provider: Whose model answered.
        model_version: Which model.
        response_fingerprint: The sha256 of the raw reply.
        labelled_at: When it was asked.
    """

    market_ticker: str
    bucket_ids: tuple[str, ...]
    provider: str
    model_version: str
    response_fingerprint: str
    labelled_at: datetime
    event_type: str = field(init=False)
    payload_schema_version: int = field(init=False)
    payload: dict[str, object] = field(init=False)

    def __post_init__(self) -> None:
        """Assemble the payload and base fields.

        Raises:
            ValueError: If ``labelled_at`` carries no UTC offset.
        """
        require_aware(self.labelled_at, "labelled_at")
        payload: dict[str, object] = {
            "market_ticker": self.market_ticker,
            "bucket_ids": list(self.bucket_ids),
            "source": _SOURCE,
            "provider": self.provider,
            "model_version": self.model_version,
            "response_fingerprint": self.response_fingerprint,
            "labelled_at": iso_z(self.labelled_at),
        }
        object.__setattr__(self, "event_type", type(self).__name__)
        object.__setattr__(self, "payload_schema_version", _SCHEMA_VERSION)
        object.__setattr__(self, "payload", payload)


def read_labels(store: ReverseTypeScan) -> Mapping[str, tuple[CorrelationTag, ...]]:
    """Return every label the AI has given, by market.

    Args:
        store: The ledger.

    Returns:
        Each market's tags. A market the AI said nothing fits is there with none,
        and one it was never asked about is absent.
    """
    labels: dict[str, tuple[CorrelationTag, ...]] = {}
    for record in store.iter_records_of_type_reversed(MARKET_LABELLED_EVENT_TYPE):
        row = json.loads(record.payload_json)["data"]
        at = datetime.fromisoformat(row["labelled_at"])
        labels.setdefault(
            row["market_ticker"],
            tuple(CorrelationTag(name, _SOURCE, at) for name in row["bucket_ids"]),
        )
    return labels


def _offered(name: str) -> bool:
    """Say whether the AI was offered this name."""
    if name.startswith(GEOPOLITICS_PREFIX):
        return _REGION.fullmatch(name.removeprefix(GEOPOLITICS_PREFIX)) is not None
    return name in SEED_BUCKET_MEANINGS


def _answer_cost_micros(
    config: WindbreakConfig, member: EnsembleMemberLike, usage: TokenUsage | None
) -> int:
    """Return what one answer cost. A replayed one cost nothing."""
    if not is_live_mode(config):
        return 0
    rates = rate_table_from_config(config)
    return rates.micros_for(model_version=member.model_version, usage=usage)


def _question_price_micros(config: WindbreakConfig, member: EnsembleMemberLike) -> int:
    """Return what one question may cost, and what a failed one is charged at."""
    if not is_live_mode(config):
        return 0
    return price_table_from_config(config).price_micros(member.provider)


@dataclass(frozen=True, slots=True)
class Labeller:
    """Everything one tick needs to put a market to the AI.

    Attributes:
        config: The settings.
        store: The ledger.
        budget: The research budget the question is paid from.
        transport: How the models are reached.
    """

    config: WindbreakConfig
    store: LedgerStore
    budget: ResearchBudget
    transport: LlmTransport

    def label(
        self,
        market: NormalizedMarket,
        known: Mapping[str, tuple[CorrelationTag, ...]],
        *,
        at: datetime,
    ) -> None:
        """Get a label for one market, unless it has one or was asked about.

        Args:
            market: The market.
            known: Every label the AI has given, from :func:`read_labels`.
            at: The current instant.
        """
        ensemble = self.config.forecast.vote_ensemble
        if market.ticker in known or not ensemble:
            return
        if declared_correlation_tags(self.config.correlation, market.ticker):
            return
        in_use = {tag.bucket_id for tags in known.values() for tag in tags}
        choices = DriverList(_MEANINGS, tuple(sorted(in_use)), _offered)
        try:
            self._ask(market, choices, ensemble[0], at)
        except (
            ProviderVoteError,
            MonthlyBudgetExhaustedError,
            DailyBudgetExhaustedError,
            PerForecastBudgetExceededError,
        ) as error:
            _LOGGER.warning(
                "no label for %s, so it isn't bet on this time: %s",
                market.ticker,
                error,
            )

    def _ask(
        self,
        market: NormalizedMarket,
        choices: DriverList,
        member: EnsembleMemberLike,
        at: datetime,
    ) -> None:
        """Ask, pay and store the answer.

        Args:
            market: The market.
            choices: The names the AI may use.
            member: Which model to ask.
            at: The current instant.
        """
        price = _question_price_micros(self.config, member)
        self.budget.ensure_day_open(at=at, may_cost_micros=price)
        try:
            answer = ask_drivers(
                market, choices, member=member, transport=self.transport
            )
        except ProviderVoteError:
            self.budget.charge_forecast(price, market_ticker=market.ticker, at=at)
            raise
        self.store.append(
            MarketLabelled(
                component=_COMPONENT,
                market_ticker=market.ticker,
                bucket_ids=answer.drivers,
                provider=member.provider,
                model_version=member.model_version,
                response_fingerprint=answer.response_fingerprint,
                labelled_at=at,
            )
        )
        cost = _answer_cost_micros(self.config, member, answer.usage)
        self.budget.charge_forecast(cost, market_ticker=market.ticker, at=at)

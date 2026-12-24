"""What a label question costs, and what the ledger keeps (issue #669)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from tests.scheduler.test_screening import _market
from windbreak.config.schema import (
    ForecastBudget,
    ForecastConfig,
    ProviderTransportConfig,
    WindbreakConfig,
)
from windbreak.forecast.budget import TokenUsage
from windbreak.forecast.cassettes import Completion
from windbreak.forecast.providers.base import ProviderTimeoutError
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.scheduler.labels import Labeller, MarketLabelled, read_labels
from windbreak.scheduler.provider_wiring import (
    price_table_from_config,
    rate_table_from_config,
)
from windbreak.scheduler.research_budget import build_research_budget
from windbreak.scheduler.research_spend import spend_by_day_from_records

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from windbreak.forecast.cassettes import LlmRequest

_NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)

_LIVE = WindbreakConfig(
    forecast=ForecastConfig(provider_transport=ProviderTransportConfig(mode="live"))
)

_MEMBER = _LIVE.forecast.vote_ensemble[0]

_USAGE = TokenUsage(input_tokens=1_000_000, output_tokens=0)


class _Recorded:
    """Answers every question the same way, or fails to."""

    def __init__(self, reply: Completion | Exception) -> None:
        """Store the reply.

        Args:
            reply: What to return, or raise.
        """
        self._reply = reply
        self.asked: list[LlmRequest] = []

    def complete(self, request: LlmRequest) -> Completion:
        """Answer one question.

        Args:
            request: The question.

        Returns:
            The recorded completion.
        """
        self.asked.append(request)
        if isinstance(self._reply, Exception):
            raise self._reply
        return self._reply


_WEATHER = Completion('{"drivers": ["weather"]}', _USAGE)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteLedgerStore]:
    """An empty ledger."""
    opened = SqliteLedgerStore(tmp_path / "ledger.db")
    yield opened
    opened.close()


def _label(
    store: SqliteLedgerStore, config: WindbreakConfig, ai: _Recorded, ticker: str = "A"
) -> None:
    """Put one market to the AI."""
    budget = build_research_budget(store, config)
    labeller = Labeller(config, store, budget, ai)
    labeller.label(_market(ticker), read_labels(store), at=_NOW)


def _spent(store: SqliteLedgerStore) -> int:
    """Return the research spend on the ledger."""
    return sum(spend_by_day_from_records(store.read_all()).values())


def test_a_live_answer_is_paid_for_by_its_tokens(store: SqliteLedgerStore) -> None:
    """The cost lands with the month's other AI spending."""
    _label(store, _LIVE, _Recorded(_WEATHER))

    expected = rate_table_from_config(_LIVE).micros_for(
        model_version=_MEMBER.model_version, usage=_USAGE
    )
    assert _spent(store) == expected > 0


def test_a_live_failure_is_charged_and_not_kept(store: SqliteLedgerStore) -> None:
    """Whether the provider billed it is unknown, so it counts as if it had."""
    _label(store, _LIVE, _Recorded(ProviderTimeoutError()))

    price = price_table_from_config(_LIVE).price_micros(_MEMBER.provider)
    assert _spent(store) == price > 0
    assert read_labels(store) == {}


def test_a_replayed_answer_costs_nothing(store: SqliteLedgerStore) -> None:
    """No call was made, so none is billed."""
    _label(store, WindbreakConfig(), _Recorded(_WEATHER))

    assert _spent(store) == 0
    assert set(read_labels(store)) == {"A"}


def test_nothing_is_asked_once_the_money_is_gone(store: SqliteLedgerStore) -> None:
    """The label question is under the same ceilings as the forecasts."""
    broke = WindbreakConfig(
        forecast=ForecastConfig(
            provider_transport=_LIVE.forecast.provider_transport,
            budget=ForecastBudget(per_day_micros=0),
        )
    )
    ai = _Recorded(_WEATHER)

    _label(store, broke, ai)

    assert ai.asked == []
    assert read_labels(store) == {}


def test_no_model_means_no_label(store: SqliteLedgerStore) -> None:
    """With an empty ensemble there is nobody to ask."""
    ai = _Recorded(_WEATHER)

    _label(store, WindbreakConfig(forecast=ForecastConfig(vote_ensemble=())), ai)

    assert ai.asked == []


def test_later_markets_see_the_names_already_given(store: SqliteLedgerStore) -> None:
    """So the same region is called the same thing twice."""
    region = '{"drivers": ["geopolitics-middle-east"]}'
    _label(store, _LIVE, _Recorded(Completion(region)))
    ai = _Recorded(_WEATHER)

    _label(store, _LIVE, ai, ticker="B")

    given = "Names already given to other markets: geopolitics-middle-east."
    assert given in ai.asked[0].prompt
    (tag,) = read_labels(store)["A"]
    assert (tag.bucket_id, tag.source) == ("geopolitics-middle-east", "llm")
    assert tag.tagged_at == _NOW


@pytest.mark.parametrize("region", ["", "Taiwan", "south china sea", "taiwan-", "a1"])
def test_a_region_has_one_spelling(store: SqliteLedgerStore, region: str) -> None:
    """Two spellings would be two groups, and hide that the bets move together."""
    reply = f'{{"drivers": ["geopolitics-{region}"]}}'

    _label(store, _LIVE, _Recorded(Completion(reply)))

    assert read_labels(store) == {}


def test_a_label_needs_a_real_instant() -> None:
    """A time with no offset means a different moment on every machine."""
    with pytest.raises(ValueError, match="labelled_at"):
        MarketLabelled(
            component="scheduler",
            market_ticker="A",
            bucket_ids=("weather",),
            provider="openai",
            model_version="m",
            response_fingerprint="f",
            labelled_at=_NOW.replace(tzinfo=None),
        )

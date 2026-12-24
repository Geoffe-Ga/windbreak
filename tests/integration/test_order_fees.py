"""The kernel charges each order the venue's own fees (issue #672)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from tests.savings_story import StoryClock, build_story
from windbreak.connector.fees import FeeModel, UnknownFeeModelError
from windbreak.scheduler.loop import run_single_tick

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from windbreak.scheduler.loop import PaperTickDeps


def _payloads(deps: PaperTickDeps, event_type: str) -> list[dict[str, object]]:
    """Return every ledgered payload of one kind, oldest first."""
    return [
        json.loads(record.payload_json)["data"]
        for record in deps.store.read_all()
        if record.event_type == event_type
    ]


def test_the_money_set_aside_for_a_bet_covers_its_fee(tmp_path: Path) -> None:
    """What is set aside is what the account then pays."""
    deps = build_story(tmp_path, StoryClock())

    run_single_tick(deps, beat=1)
    run_single_tick(deps, beat=2)

    set_aside = _payloads(deps, "ReservationCreated")[0]
    paid = _payloads(deps, "FillAccounted")[0]
    size = paid["position_delta_centis"]
    assert isinstance(size, int)
    price_alone = size * 1_000
    assert set_aside["amount"] == -int(str(paid["cash_delta_micros"]))
    assert set_aside["amount"] == price_alone + deps.exchange.get_fee_model(
        str(paid["ticker"])
    ).max_trading_fee_micros(1_000, size)


def test_a_bet_whose_fees_nobody_knows_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The selector was told the fees, and the kernel still asks for itself."""
    deps = build_story(tmp_path, StoryClock())
    known = deps.exchange.get_fee_model
    asked: list[str] = []

    def only_once(ticker: str) -> FeeModel:
        asked.append(ticker)
        if len(asked) > 1:
            raise UnknownFeeModelError(ticker)
        return known(ticker)

    monkeypatch.setattr(deps.exchange, "get_fee_model", only_once)

    outcome = run_single_tick(deps, beat=1)

    assert (outcome.intent_count, outcome.filled_centis) == (1, 0)
    [refused] = _payloads(deps, "IntentVetoed")
    assert "no trading-fee upper bound" in str(refused["reasons"])

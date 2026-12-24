"""The money rules, each broken one way at a time (SPEC S10.3, issue #672)."""

from __future__ import annotations

from typing import Any, Final

import pytest

from tests.riskkernel.conftest import (
    DEFAULT_NOW_EPOCH_S,
    make_context,
    make_intent,
    make_verification_snapshot,
)
from windbreak.config.schema import PARKED_CHECKS
from windbreak.numeric import ContractCentis, MoneyMicros, PricePips
from windbreak.riskkernel.checks import (
    ALL_CHECKS,
    checks_to_run,
    describe_checks,
    evaluate_intent,
)
from windbreak.riskkernel.context import ExchangeTradingStatus, JurisdictionStatus
from windbreak.riskkernel.modes import Mode

LONG_AGO: Final = DEFAULT_NOW_EPOCH_S - 1_000_000
ORDER: Final = make_intent()

#: Each money rule, and for each check behind it a way to break the rule.
MONEY_RULES: Final[dict[str, dict[str, dict[str, Any]]]] = {
    "fully paid contracts only, nothing borrowed": {
        "instrument_whitelist": {"context": {"instrument_whitelist": frozenset()}},
        "reduce_only_provable": {"intent": {"action": "sell_to_close"}},
    },
    "only markets the owner has said they may trade": {
        "jurisdiction_product_eligibility": {
            "context": {"jurisdiction_status": JurisdictionStatus.INELIGIBLE}
        },
    },
    "never more than the pocket, and stop at half": {
        "floor_invariant": {"context": {"floor": MoneyMicros(1_000_000_000)}},
        "trailing_drawdown_limit": {
            "context": {
                "max_drawdown_pct_ppm": 500_000,
                "pocket_value": MoneyMicros(500_000_000),
            }
        },
    },
    "small bets": {
        "concentration_limits": {"context": {"max_pos_market_pct_ppm": 1}},
    },
    "known fees and a fresh price, on an open exchange": {
        "fee_upper_bound_present": {"context": {"max_trading_fee": None}},
        "quote_freshness": {"context": {"quote_snapshot_epoch_s": LONG_AGO}},
        "exchange_status_ok": {
            "context": {"exchange_status": ExchangeTradingStatus.PAUSED}
        },
    },
    "our books match Kalshi's": {
        f"{books}_reconciliation": {
            "context": {
                "verification": make_verification_snapshot(**{f"{books}_ok": False})
            }
        }
        for books in ("balance", "position", "open_order")
    },
    "never the same order twice": {
        "approval_token_uniqueness": {
            "context": {"used_intent_ids": frozenset({ORDER.intent_id})}
        },
        "idempotency_key_uniqueness": {
            "context": {"used_idempotency_keys": frozenset({ORDER.idempotency_key})}
        },
    },
    "the off switch and the owner's ceiling win": {
        "mode_permission_ceiling": {"context": {"mode": Mode.KILLED}},
    },
}

#: What else refuses an order when either of its fees is unknown, since neither
#: can say what it could cost.
UNKNOWN_COST: Final[dict[str, set[str]]] = {
    check: {"floor_invariant", "concentration_limits"}
    for check in ("fee_upper_bound_present", "settlement_fee_upper_bound")
}

#: A way to fail each parked check.
PARKED: Final[dict[str, dict[str, Any]]] = {
    "settlement_fee_upper_bound": {"context": {"max_settlement_fee": None}},
    "daily_loss_limit": {
        "context": {
            "daily_loss_limit_pct_ppm": 1,
            "realized_loss_today": MoneyMicros(1_000_000),
        }
    },
    "velocity_limits": {"context": {"max_orders_per_hour": 0}},
    "forecast_freshness": {"context": {"forecast_epoch_s": LONG_AGO}},
    "price_band_compliance": {"context": {"max_open_price": PricePips(1)}},
    "participation_cap_compliance": {"context": {"visible_depth": ContractCentis(1)}},
    "human_ack_satisfied": {
        "context": {"require_human_ack_above_micros": MoneyMicros(1)}
    },
    "clock_skew_limit": {"context": {"exchange_clock_epoch_s": LONG_AGO}},
    "pipeline_heartbeat_ok": {"context": {"pipeline_heartbeat_epoch_s": LONG_AGO}},
}


def _refused_by(broken: dict[str, Any], *extra: str) -> set[str]:
    """Return the checks that refuse an order, after proving the verdict agrees.

    Args:
        broken: What to change about the order and its context.
        extra: The parked checks to switch on.
    """
    intent = make_intent(**broken.get("intent", {}))
    context = make_context(
        **{"extra_checks": frozenset(extra), **broken.get("context", {})}
    )
    refusing = {
        check.name for check in checks_to_run(extra) if check(intent, context).vetoed
    }
    decision = evaluate_intent(intent, context)
    assert decision.vetoed is bool(refusing)
    assert len(decision.reasons) == len(refusing)
    return refusing


def test_an_order_that_breaks_nothing_is_allowed() -> None:
    """Every refusal below is down to what it changes."""
    assert _refused_by({}) == set()
    assert _refused_by({}, *PARKED_CHECKS) == set()


@pytest.mark.parametrize(
    ("rule", "check"),
    [(rule, check) for rule, checks in MONEY_RULES.items() for check in checks],
)
def test_breaking_a_money_rule_refuses_the_bet(rule: str, check: str) -> None:
    """Each check behind each rule refuses on its own, as the settings ship."""
    also = UNKNOWN_COST.get(check, set())
    assert _refused_by(MONEY_RULES[rule][check]) == {check, *also}


def test_the_rules_and_the_parked_checks_are_all_there_is() -> None:
    """Fifteen checks behind eight rules, nine parked, and no overlap."""
    behind_a_rule = [check for checks in MONEY_RULES.values() for check in checks]

    assert (len(MONEY_RULES), len(behind_a_rule), len(PARKED_CHECKS)) == (8, 15, 9)
    assert {*behind_a_rule, *PARKED_CHECKS} == {check.name for check in ALL_CHECKS}
    assert {check.name for check in checks_to_run(())} == set(behind_a_rule)


@pytest.mark.parametrize("check", PARKED_CHECKS)
def test_a_parked_check_refuses_only_once_it_is_switched_on(check: str) -> None:
    """Naming it is all it takes."""
    also = UNKNOWN_COST.get(check, set())
    assert _refused_by(PARKED[check]) == also
    assert _refused_by(PARKED[check], check) == {check, *also}


def test_a_name_that_is_not_a_parked_check_is_refused() -> None:
    """A typo can't pass for a check that is on."""
    with pytest.raises(ValueError, match="daily_los_limit"):
        checks_to_run(("daily_los_limit",))


def test_startup_says_which_checks_are_on_and_which_are_parked() -> None:
    """One line each, with every name on exactly one of them."""
    on, parked = describe_checks(("daily_loss_limit",))

    assert on.startswith("order checks on (16): instrument_whitelist, ")
    assert "daily_loss_limit" in on
    assert parked.startswith("order checks parked (8): settlement_fee_upper_bound, ")
    assert "daily_loss_limit" not in parked
    assert describe_checks(PARKED_CHECKS)[1] == "order checks parked (0): none"

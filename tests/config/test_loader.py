"""Tests for the `windbreak.config` loader (issue #11, SPEC S16).

Covers the full example loading correctly, partial configs falling
back to defaults, unknown keys being fatal at every nesting depth,
type/bool rejection, the one nullable field, the `bootstrap_confidence`
range check, and the three ways a config file itself can be invalid
(missing, malformed YAML, non-mapping root).
"""

from __future__ import annotations

import copy
import re
from typing import TYPE_CHECKING

import pytest

from windbreak.config import ConfigError, WindbreakConfig, load_config

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from typing import Any

#: The eight mapping-valued top-level sections (`mode_ceiling` is a
#: bare string scalar and has no nested keys to inject an unknown key
#: into, so it is exercised only via the top-level (`None`) case).
SECTION_NAMES = [
    "exchange",
    "capital",
    "risk",
    "screener",
    "forecast",
    "evaluation",
    "ops",
    "alerts",
]


def test_full_spec16_example_loads(spec16_path: Path) -> None:
    """Loading the full SPEC S16 example populates every section."""
    cfg = load_config(spec16_path)

    assert cfg.risk.require_human_ack_above_micros is None
    assert cfg.forecast.ensemble[1].provider == "openai"
    assert cfg.screener.horizon_days.max == 60
    assert cfg.alerts.sinks[0].type == "ntfy"
    assert cfg.capital.floor_micros == 0
    assert cfg.exchange.provider == "kalshi"


def test_partial_config_fills_defaults(
    tmp_path: Path, write_config: Callable[[Path, dict[str, Any]], Path]
) -> None:
    """A config specifying only mode_ceiling still fills every other default."""
    defaults = WindbreakConfig()
    config_path = write_config(tmp_path, {"mode_ceiling": "paper"})

    cfg = load_config(config_path)

    assert cfg.mode_ceiling == "paper"
    assert cfg.exchange == defaults.exchange
    assert cfg.capital == defaults.capital
    assert cfg.risk == defaults.risk
    assert cfg.screener == defaults.screener
    assert cfg.forecast == defaults.forecast
    assert cfg.evaluation == defaults.evaluation
    assert cfg.ops == defaults.ops
    assert cfg.alerts == defaults.alerts


@pytest.mark.parametrize("section", [*SECTION_NAMES, None])
def test_unknown_key_fatal_per_section(
    section: str | None,
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
) -> None:
    """An unknown key anywhere in the schema is fatal, naming its full path."""
    mapping = copy.deepcopy(spec16_dict)
    if section is None:
        mapping["bogus_key"] = 1
        expected_path = "bogus_key"
    else:
        mapping[section]["bogus_key"] = 1
        expected_path = f"{section}.bogus_key"
    config_path = write_config(tmp_path, mapping)

    with pytest.raises(ConfigError) as excinfo:
        load_config(config_path)

    message = str(excinfo.value)
    assert expected_path in message
    assert "unknown keys are fatal per SPEC §16" in message


def test_unknown_key_in_nested_mapping(
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
) -> None:
    """Unknown-key detection recurses into nested inline mappings."""
    horizon_mapping = copy.deepcopy(spec16_dict)
    horizon_mapping["screener"]["horizon_days"]["bogus_key"] = 1
    horizon_path = write_config(tmp_path, horizon_mapping)

    with pytest.raises(ConfigError) as horizon_excinfo:
        load_config(horizon_path)

    assert "screener.horizon_days.bogus_key" in str(horizon_excinfo.value)

    budget_mapping = copy.deepcopy(spec16_dict)
    budget_mapping["forecast"]["budget"]["bogus_key"] = 1
    budget_path = write_config(tmp_path, budget_mapping)

    with pytest.raises(ConfigError) as budget_excinfo:
        load_config(budget_path)

    assert "forecast.budget.bogus_key" in str(budget_excinfo.value)


def test_scalar_where_tuple_expected_rejected(
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
) -> None:
    """A scalar where a list/tuple field is expected is rejected, not iterated."""
    mapping = copy.deepcopy(spec16_dict)
    mapping["exchange"]["product_allowlist"] = "predictions"
    config_path = write_config(tmp_path, mapping)

    with pytest.raises(ConfigError, match=r"exchange\.product_allowlist"):
        load_config(config_path)


@pytest.mark.parametrize(
    ("section", "key", "bad_value", "expected_match"),
    [
        ("screener", "horizon_days", 5, r"screener\.horizon_days"),
        (None, "exchange", "kalshi", r"^exchange:"),
    ],
    ids=["nested-section", "top-level-section"],
)
def test_non_mapping_where_section_expected_rejected(
    section: str | None,
    key: str,
    bad_value: object,
    expected_match: str,
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
) -> None:
    """A scalar where a nested-dataclass section is expected is rejected."""
    mapping = copy.deepcopy(spec16_dict)
    if section is None:
        mapping[key] = bad_value
    else:
        mapping[section][key] = bad_value
    config_path = write_config(tmp_path, mapping)

    with pytest.raises(ConfigError, match=expected_match):
        load_config(config_path)


def test_unknown_key_inside_list_item_dataclass_rejected(
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
) -> None:
    """An unknown key inside a list-of-dataclass element is fatal by index."""
    mapping = copy.deepcopy(spec16_dict)
    mapping["forecast"]["ensemble"][0]["bogus_key"] = 1
    config_path = write_config(tmp_path, mapping)

    with pytest.raises(ConfigError) as excinfo:
        load_config(config_path)

    message = str(excinfo.value)
    assert "forecast.ensemble.0.bogus_key" in message
    assert "unknown keys are fatal per SPEC §16" in message


def test_wrong_type_int_field_rejected(
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
) -> None:
    """A string where an int is expected is rejected, naming the field."""
    mapping = copy.deepcopy(spec16_dict)
    mapping["risk"]["max_orders_per_hour"] = "twenty"
    config_path = write_config(tmp_path, mapping)

    with pytest.raises(ConfigError, match=r"risk\.max_orders_per_hour"):
        load_config(config_path)


def test_bool_rejected_where_int_expected(
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
) -> None:
    """A bool is rejected where an int is expected, despite subclassing int."""
    mapping = copy.deepcopy(spec16_dict)
    mapping["risk"]["max_orders_per_hour"] = True
    config_path = write_config(tmp_path, mapping)

    with pytest.raises(ConfigError, match=r"risk\.max_orders_per_hour"):
        load_config(config_path)


def test_nullable_field_accepts_null_and_int(
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
) -> None:
    """require_human_ack_above_micros accepts null or an int, not other types."""
    null_mapping = copy.deepcopy(spec16_dict)
    null_mapping["risk"]["require_human_ack_above_micros"] = None
    null_path = write_config(tmp_path, null_mapping)
    assert load_config(null_path).risk.require_human_ack_above_micros is None

    int_mapping = copy.deepcopy(spec16_dict)
    int_mapping["risk"]["require_human_ack_above_micros"] = 123
    int_path = write_config(tmp_path, int_mapping)
    assert load_config(int_path).risk.require_human_ack_above_micros == 123

    bad_mapping = copy.deepcopy(spec16_dict)
    bad_mapping["risk"]["require_human_ack_above_micros"] = "soon"
    bad_path = write_config(tmp_path, bad_mapping)
    with pytest.raises(ConfigError, match=r"risk\.require_human_ack_above_micros"):
        load_config(bad_path)


@pytest.mark.parametrize("bad_value", [0.9555555, "high", 1.5])
def test_bootstrap_confidence_rejects_unrepresentable(
    bad_value: object,
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
) -> None:
    """Values that cannot map cleanly to a ppm int are rejected."""
    mapping = copy.deepcopy(spec16_dict)
    mapping["evaluation"]["bootstrap_confidence"] = bad_value
    config_path = write_config(tmp_path, mapping)

    with pytest.raises(ConfigError, match=r"evaluation\.bootstrap_confidence"):
        load_config(config_path)


@pytest.mark.parametrize("bad_value", [float("inf"), float("-inf"), float("nan")])
def test_bootstrap_confidence_rejects_non_finite(
    bad_value: float,
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
) -> None:
    """A non-finite bootstrap_confidence raises ConfigError, not OverflowError.

    YAML's safe loader accepts ``.inf``/``-.inf``/``.nan`` as float literals;
    without a finiteness guard, ``.inf`` slips past the exact-ppm check and
    crashes ``int(Decimal("Infinity"))`` with an uncaught ``OverflowError``.
    """
    mapping = copy.deepcopy(spec16_dict)
    mapping["evaluation"]["bootstrap_confidence"] = bad_value
    config_path = write_config(tmp_path, mapping)

    with pytest.raises(ConfigError, match=r"evaluation\.bootstrap_confidence"):
        load_config(config_path)


@pytest.mark.parametrize("key", ["shrink_to_market_lambda_ppm", "triage_threshold_ppm"])
@pytest.mark.parametrize("bad_value", [-1, 1_000_001, True, 0.5])
def test_a_forecast_share_outside_the_range_is_refused_at_load(
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
    key: str,
    bad_value: object,
) -> None:
    """A bad weight or threshold stops the start, not the first forecast."""
    mapping = copy.deepcopy(spec16_dict)
    mapping["forecast"][key] = bad_value

    with pytest.raises(ConfigError, match=rf"forecast\.{key}"):
        load_config(write_config(tmp_path, mapping))


@pytest.mark.parametrize("edge", [0, 1_000_000])
def test_a_forecast_share_may_be_nothing_or_all(
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
    edge: int,
) -> None:
    """Trusting only the AI, or only the price, is the owner's choice to make."""
    mapping = copy.deepcopy(spec16_dict)
    mapping["forecast"]["shrink_to_market_lambda_ppm"] = edge

    loaded = load_config(write_config(tmp_path, mapping))

    assert loaded.forecast.shrink_to_market_lambda_ppm == edge


def test_a_fill_can_never_be_allowed_more_than_the_whole_book(
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
) -> None:
    """An extra nought in the share is refused, not read as ten times over."""
    mapping = copy.deepcopy(spec16_dict)
    mapping["risk"]["max_participation_ppm"] = 2_500_000

    with pytest.raises(ConfigError, match=r"risk\.max_participation_ppm"):
        load_config(write_config(tmp_path, mapping))


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("live_slippage_ratio_limit_ppm", 0),
        ("live_slippage_ratio_limit_ppm", -1),
        ("live_brier_degradation_band_ppm", -1),
        ("live_brier_degradation_band_ppm", 1_000_001),
    ],
)
def test_a_live_limit_that_can_t_be_meant_is_refused(
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
    setting: str,
    value: int,
) -> None:
    """A slip here would demote the bot on every sample, or never (issue #200)."""
    mapping = copy.deepcopy(spec16_dict)
    mapping["evaluation"][setting] = value

    with pytest.raises(ConfigError, match=rf"evaluation\.{setting}"):
        load_config(write_config(tmp_path, mapping))


def test_no_live_degradation_at_all_can_be_asked_for(
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
) -> None:
    """Zero is strict, not a mistake."""
    mapping = copy.deepcopy(spec16_dict)
    mapping["evaluation"]["live_brier_degradation_band_ppm"] = 0

    config = load_config(write_config(tmp_path, mapping))

    assert config.evaluation.live_brier_degradation_band_ppm == 0


def test_bootstrap_confidence_rejects_negative(
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
) -> None:
    """A negative bootstrap_confidence is rejected by the lower-bound check."""
    mapping = copy.deepcopy(spec16_dict)
    mapping["evaluation"]["bootstrap_confidence"] = -0.1
    config_path = write_config(tmp_path, mapping)

    with pytest.raises(ConfigError) as excinfo:
        load_config(config_path)

    message = str(excinfo.value)
    assert "evaluation.bootstrap_confidence" in message
    assert "must be between 0 and 1" in message


def test_missing_file_raises_config_error(tmp_path: Path) -> None:
    """Loading a nonexistent path raises ConfigError, not a bare OSError."""
    missing_path = tmp_path / "does-not-exist.yaml"

    with pytest.raises(ConfigError):
        load_config(missing_path)


def test_malformed_yaml_raises_config_error(tmp_path: Path) -> None:
    """Invalid YAML syntax raises ConfigError, not a bare yaml.YAMLError."""
    bad_path = tmp_path / "malformed.yaml"
    bad_path.write_text(":\n  - unbalanced", encoding="utf-8")

    with pytest.raises(ConfigError):
        load_config(bad_path)


def test_non_mapping_root_raises_config_error(tmp_path: Path) -> None:
    """A YAML document whose root is a list, not a mapping, is rejected."""
    list_root_path = tmp_path / "list_root.yaml"
    list_root_path.write_text("- a\n- b\n", encoding="utf-8")

    with pytest.raises(ConfigError):
        load_config(list_root_path)


def test_invalid_utf8_file_raises_config_error(tmp_path: Path) -> None:
    """A file with invalid UTF-8 bytes raises ConfigError, not UnicodeDecodeError.

    ``UnicodeDecodeError`` is a ``ValueError`` subclass, not an ``OSError``, so
    decoding failures must be caught explicitly to honour the module invariant
    that no raw traceback escapes to the operator.
    """
    bad_path = tmp_path / "invalid_utf8.yaml"
    bad_path.write_bytes(b"\xff\xfe invalid utf-8 bytes")

    with pytest.raises(ConfigError):
        load_config(bad_path)


def test_dashboard_port_loads_from_yaml(
    tmp_path: Path, write_config: Callable[[Path, dict[str, Any]], Path]
) -> None:
    """YAML `dashboard: {port: 9090}` loads to `config.dashboard.port == 9090`."""
    config_path = write_config(tmp_path, {"dashboard": {"port": 9090}})

    cfg = load_config(config_path)

    assert cfg.dashboard.port == 9090


def test_dashboard_host_key_is_unknown_and_fatal(
    tmp_path: Path, write_config: Callable[[Path, dict[str, Any]], Path]
) -> None:
    """`dashboard: {host: ...}` is an unknown key, naming `dashboard.host`.

    The dashboard's bind host is never configurable (SPEC §14: loopback-only);
    this unknown-key rejection is the structural guarantee that pins it. Today
    the loader doesn't even recognize `dashboard` as a valid top-level section,
    so the raised `ConfigError` names the bare `dashboard` key (not the nested
    `dashboard.host` path this test expects) -- a legitimate RED mismatch, not
    a typo (issue #79).
    """
    config_path = write_config(tmp_path, {"dashboard": {"host": "0.0.0.0"}})

    with pytest.raises(ConfigError, match=r"dashboard\.host"):
        load_config(config_path)


def test_dashboard_non_int_port_is_a_config_error(
    tmp_path: Path, write_config: Callable[[Path, dict[str, Any]], Path]
) -> None:
    """A non-int `dashboard.port` value is rejected, naming `dashboard.port`."""
    config_path = write_config(tmp_path, {"dashboard": {"port": "not-an-int"}})

    with pytest.raises(ConfigError, match=r"dashboard\.port"):
        load_config(config_path)


def test_unknown_key_in_forecast_provider_gate_is_fatal(
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
) -> None:
    """An unknown key under `forecast.provider_gate` is fatal (issue #194)."""
    mapping = copy.deepcopy(spec16_dict)
    mapping["forecast"]["provider_gate"] = {
        "min_resolved": 150,
        "min_brier_skill_ppm": 10000,
        "bogus_key": 1,
    }
    config_path = write_config(tmp_path, mapping)

    with pytest.raises(ConfigError) as excinfo:
        load_config(config_path)

    message = str(excinfo.value)
    assert "forecast.provider_gate.bogus_key" in message
    assert "unknown keys are fatal per SPEC §16" in message


def test_verification_tolerance_fields_load_from_yaml(
    tmp_path: Path, write_config: Callable[[Path, dict[str, Any]], Path]
) -> None:
    """YAML `risk.verification_balance_tolerance_micros` /
    `.verification_position_tolerance_centis` load onto `RiskConfig` (issue
    #236): `_build_risk_kernel` reads these two fields to compose the live
    verifier's `VerificationTolerances`.
    """
    config_path = write_config(
        tmp_path,
        {
            "risk": {
                "verification_balance_tolerance_micros": 500,
                "verification_position_tolerance_centis": 3,
            }
        },
    )

    cfg = load_config(config_path)

    assert cfg.risk.verification_balance_tolerance_micros == 500
    assert cfg.risk.verification_position_tolerance_centis == 3


def test_forecast_provider_gate_override_round_trips(
    spec16_dict: dict[str, Any],
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
) -> None:
    """An explicit `forecast.provider_gate` override loads and round-trips."""
    mapping = copy.deepcopy(spec16_dict)
    mapping["forecast"]["provider_gate"] = {
        "min_resolved": 200,
        "min_brier_skill_ppm": 15000,
    }
    config_path = write_config(tmp_path, mapping)

    cfg = load_config(config_path)

    assert cfg.forecast.provider_gate.min_resolved == 200
    assert cfg.forecast.provider_gate.min_brier_skill_ppm == 15000


@pytest.mark.parametrize(
    ("written", "read"),
    [("2027-01-08", "2027-01-08"), ("'2027-01-08'", "2027-01-08"), ("null", None)],
)
def test_the_first_payday_reads_with_or_without_quotes(
    tmp_path: Path, written: str, read: str | None
) -> None:
    """YAML turns a bare date into a date object, which is just as clear."""
    path = tmp_path / "config.yaml"
    path.write_text(f"savings:\n  first_payday: {written}\n", encoding="utf-8")

    assert load_config(path).savings.first_payday == read


@pytest.mark.parametrize("written", ["soon", "14", "2027-01-08T09:00:00"])
def test_a_first_payday_that_is_no_date_is_refused(
    tmp_path: Path, written: str
) -> None:
    """The message names the setting and shows what a date looks like."""
    path = tmp_path / "config.yaml"
    path.write_text(f"savings:\n  first_payday: {written}\n", encoding="utf-8")

    with pytest.raises(ConfigError, match=r"savings\.first_payday: .*2027-01-08"):
        load_config(path)


def test_parked_checks_are_turned_back_on_by_name(
    tmp_path: Path, write_config: Callable[[Path, dict[str, Any]], Path]
) -> None:
    """One setting, holding the names."""
    path = write_config(tmp_path, {"risk": {"extra_checks": ["daily_loss_limit"]}})

    assert load_config(path).risk.extra_checks == ("daily_loss_limit",)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("daily_loss_limit", "risk.extra_checks: expected a list"),
        (["daily_los_limit"], "'daily_los_limit' isn't a parked check"),
        (["floor_invariant"], "'floor_invariant' isn't a parked check"),
        ([7], "7 isn't a parked check"),
    ],
)
def test_a_parked_check_that_does_not_exist_is_refused(
    tmp_path: Path,
    write_config: Callable[[Path, dict[str, Any]], Path],
    value: object,
    message: str,
) -> None:
    """The run stops at startup rather than trusting a check that isn't on."""
    path = write_config(tmp_path, {"risk": {"extra_checks": value}})

    with pytest.raises(ConfigError, match=re.escape(message)):
        load_config(path)


def test_a_key_s_last_day_is_read(tmp_path: Path) -> None:
    """With or without quotes, as the first payday is."""
    path = tmp_path / "config.yaml"
    path.write_text(
        "ops:\n  key_last_days: [{key: OPENAI_API_KEY, last_day: 2027-03-15}]\n",
        encoding="utf-8",
    )

    [entry] = load_config(path).ops.key_last_days

    assert (entry.key, entry.last_day) == ("OPENAI_API_KEY", "2027-03-15")


@pytest.mark.parametrize("written", ["null", "soon"])
def test_a_key_s_last_day_has_to_be_a_date(tmp_path: Path, written: str) -> None:
    """A reminder that could never come is refused at the start."""
    path = tmp_path / "config.yaml"
    path.write_text(
        f"ops:\n  key_last_days: [{{key: A, last_day: {written}}}]\n",
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match=r"last_day: .*2027-01-08"):
        load_config(path)


def test_the_backup_key_is_read(tmp_path: Path) -> None:
    """Without one, no backups are made."""
    path = tmp_path / "config.yaml"
    path.write_text("ops: {backup_public_key: age1abc}\n", encoding="utf-8")

    assert load_config(path).ops.backup_public_key == "age1abc"
    path.write_text("ops: {backup_public_key: null}\n", encoding="utf-8")
    assert load_config(path).ops.backup_public_key is None


@pytest.mark.parametrize("written", ["AGE-SECRET-KEY-1ABC", "77"])
def test_the_secret_half_of_the_backup_key_is_refused(
    tmp_path: Path, written: str
) -> None:
    """The settings are kept on the ledger for good, so it's never repeated either."""
    path = tmp_path / "config.yaml"
    path.write_text(f"ops: {{backup_public_key: {written}}}\n", encoding="utf-8")

    with pytest.raises(ConfigError, match=r"backup_public_key: .*age1") as refusal:
        load_config(path)

    assert written not in str(refusal.value)

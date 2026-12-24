"""What the kernel writes down, and what it tells the owner, word for word (#36).

The ledger's rows are how anyone finds out afterwards why the floor moved or an
order was refused, and a refusal's text is what the owner reads when the bot says
no. Changing the code on purpose, thousands of small ways, showed that the suite
checked what the kernel did but often not what it said it did.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest

from tests.riskkernel.conftest import DEFAULT_NOW_EPOCH_S, make_context, make_intent
from tests.riskkernel.test_ack_flow import _build_coordinator, _isolate_checks
from tests.riskkernel.test_governance import _build, _Harness
from tests.riskkernel.test_human_ack import _SpyReleaser
from tests.riskkernel.test_kill import _build_switch, _FakeDirectiveSink
from tests.riskkernel.test_promotion import _ALL_PASSING_EVIDENCE, _kernel_at
from tests.riskkernel.test_verification import (
    _BASELINE_EXPECTED_POSITIONS,
    _kernel_with_verifier,
    _make_verifier,
)
from windbreak.alerts.dispatch import AlertDispatcher, LoggingLedgerWriter
from windbreak.ledger.store import SqliteLedgerStore
from windbreak.numeric.types import ContractCentis, MoneyMicros
from windbreak.riskkernel import checks
from windbreak.riskkernel.evidence import anchored_paper_window_days
from windbreak.riskkernel.governance import (
    ChangeOrigin,
    CoolOffActiveError,
    FloorGovernance,
    ForbiddenOriginError,
    LoweringAlreadyPendingError,
    NonceMismatchError,
    NoPendingLowerError,
)
from windbreak.riskkernel.human_ack import (
    AckLapsedError,
    DuplicateAckRequestError,
    HumanAckQueue,
    UnknownApprovalError,
)
from windbreak.riskkernel.kill import (
    DashboardChallengeError,
    DashboardKillStub,
    KillIntegration,
    KillTrigger,
)
from windbreak.riskkernel.modes import (
    IllegalModeTransitionError,
    KillReArmError,
    Mode,
    ModeCeilingExceededError,
    ModeStateMachine,
)
from windbreak.riskkernel.process import (
    InMemoryKernelLedgerWriter,
    LoggingKernelLedgerWriter,
    RiskKernel,
)
from windbreak.riskkernel.process import main as riskkernel_main
from windbreak.riskkernel.promotion import (
    GatePlanUnavailableError,
    OverrideAcknowledgementError,
)
from windbreak.riskkernel.reservations import ApprovalPipeline, ReservationLedger
from windbreak.riskkernel.tokens import TokenIssuer
from windbreak.riskkernel.verification import VerificationOutcome

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from windbreak.ledger.events import Event

#: How long a lowering waits in these tests, and the floor it starts from.
_COOL_OFF = 100
_FLOOR = MoneyMicros(500)


def _rows(events: list[Event]) -> list[tuple[str, object]]:
    """Return each event's type and payload, checking who wrote it.

    Args:
        events: The recorded events.
    """
    assert {(e.component, e.payload_schema_version) for e in events} <= {
        ("riskkernel", 1)
    }
    return [(event.event_type, dict(event.payload)) for event in events]


# --- The floor --------------------------------------------------------------------


def _governed(now: int = 1_000) -> _Harness:
    """Return floor governance with a short cool-off and a floor already set."""
    return _build(initial_floor=_FLOOR, cool_off_seconds=_COOL_OFF, now=now)


def test_raising_the_floor_says_who_did_it() -> None:
    """A raise can come from the dashboard, so the row has to say so."""
    harness = _governed()

    harness.governance.raise_floor(MoneyMicros(700), origin=ChangeOrigin.DASHBOARD)

    assert _rows(harness.writer.events) == [
        (
            "FloorRaised",
            {
                "previous_floor_micros": 500,
                "new_floor_micros": 700,
                "origin": "DASHBOARD",
            },
        )
    ]


def test_a_lowering_is_written_down_at_every_step() -> None:
    """Refused from the dashboard, asked for, too early, wrong code, confirmed."""
    harness = _governed(now=1_000)
    governance = harness.governance

    with pytest.raises(ForbiddenOriginError):
        governance.request_lower(MoneyMicros(300), origin=ChangeOrigin.DASHBOARD)
    nonce = governance.request_lower(MoneyMicros(300)).nonce
    with pytest.raises(CoolOffActiveError):
        governance.confirm_lower(nonce=nonce)
    harness.clock.now = 1_100
    with pytest.raises(NonceMismatchError):
        governance.confirm_lower(nonce="wrong")
    governance.confirm_lower(nonce=nonce)

    assert len(nonce) == 32
    assert _rows(harness.writer.events) == [
        (
            "FloorLowerRefused",
            {
                "reason": "forbidden_origin",
                "target_floor_micros": 300,
                "origin": "DASHBOARD",
            },
        ),
        (
            "FloorLowerRequested",
            {
                "nonce": nonce,
                "target_floor_micros": 300,
                "requested_at": 1_000,
                "ready_at": 1_100,
                "origin": "CLI",
            },
        ),
        (
            "FloorLowerRefused",
            {"reason": "cool_off_active", "nonce": nonce, "ready_at": 1_100},
        ),
        (
            "FloorLowerRefused",
            {"reason": "nonce_mismatch", "reason_detail": "nonce"},
        ),
        (
            "FloorLowerConfirmed",
            {
                "previous_floor_micros": 500,
                "new_floor_micros": 300,
                "demoted_to": "PAPER",
            },
        ),
    ]


def test_a_ratchet_measures_from_the_last_peak() -> None:
    """The second peak's gain is what it added, not the whole account."""
    harness = _build(initial_floor=_FLOOR, ratchet_ppm=500_000)
    harness.governance.observe_equity(MoneyMicros(1_000))
    harness.writer.events.clear()

    harness.governance.observe_equity(MoneyMicros(1_600))

    assert _rows(harness.writer.events) == [
        (
            "FloorRatchetApplied",
            {
                "previous_floor_micros": 1_000,
                "new_floor_micros": 1_300,
                "gain_micros": 600,
                "increment_micros": 300,
            },
        ),
        (
            "EquityHighWaterMarkAdvanced",
            {"previous_mark_micros": 1_000, "new_mark_micros": 1_600},
        ),
    ]


def test_after_a_restart_lowering_the_floor_still_waits_and_still_leaves_live() -> None:
    """The rebuilt rules keep their cool-off and the machine they demote."""
    machine = ModeStateMachine(mode_ceiling=Mode.LIVE, mode=Mode.LIVE)
    now = [1_000]
    governance = FloorGovernance.from_events(
        [],
        ratchet_ppm=0,
        profit_sweep_threshold=MoneyMicros(1),
        mode_machine=machine,
        dispatcher=AlertDispatcher([], ledger_writer=LoggingLedgerWriter()),
        writer=InMemoryKernelLedgerWriter(),
        clock=lambda: now[0],
        cool_off_seconds=_COOL_OFF,
    )

    pending = governance.request_lower(MoneyMicros(0))
    now[0] = pending.ready_at
    governance.confirm_lower(nonce=pending.nonce)

    assert pending.ready_at == 1_000 + _COOL_OFF
    assert machine.mode is Mode.PAPER


# --- Approvals by hand ------------------------------------------------------------


def test_an_approval_is_written_down_from_asking_to_lapsing() -> None:
    """Asked twice, granted once, lapsed once."""
    writer = InMemoryKernelLedgerWriter()
    queue = HumanAckQueue(writer=writer, releaser=_SpyReleaser(), ttl_seconds=60)

    granted = queue.request_ack("bet-1", MoneyMicros(5), now=100).approval_id
    lapsed = queue.request_ack("bet-2", MoneyMicros(6), now=101).approval_id
    queue.grant(approval_id=granted, now=110)
    queue.expire_due(200)

    assert len(granted) == 32
    assert _rows(writer.events) == [
        (
            "HumanAckRequested",
            {
                "approval_id": granted,
                "intent_id": "bet-1",
                "worst_case_cost_micros": 5,
                "requested_at": 100,
                "expires_at": 160,
            },
        ),
        (
            "HumanAckRequested",
            {
                "approval_id": lapsed,
                "intent_id": "bet-2",
                "worst_case_cost_micros": 6,
                "requested_at": 101,
                "expires_at": 161,
            },
        ),
        (
            "HumanAckGranted",
            {"approval_id": granted, "intent_id": "bet-1", "granted_at": 110},
        ),
        (
            "HumanAckLapsed",
            {"approval_id": lapsed, "intent_id": "bet-2", "expired_at": 200},
        ),
    ]


def test_a_bet_held_for_approval_carries_the_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whoever asked can see that the missing approval is the only thing wrong."""
    _isolate_checks(monkeypatch, "human_ack_satisfied")
    _, _, _, coordinator = _build_coordinator()

    outcome = coordinator.submit(
        make_intent(),
        make_context(require_human_ack_above_micros=MoneyMicros(0)),
    )

    assert outcome.held
    assert outcome.decision.vetoed
    assert outcome.decision.reasons == (checks.HUMAN_ACK_REQUIRED_REASON,)


# --- Money set aside --------------------------------------------------------------


def test_money_set_aside_can_shrink_to_one_micro_and_then_expire() -> None:
    """The smallest amount left is still an amount, and running out says so."""
    writer = InMemoryKernelLedgerWriter()
    ledger = ReservationLedger(writer)
    ledger.reserve("bet-1", MoneyMicros(5), "key-1", expires_at=60)

    ledger.adjust("bet-1", MoneyMicros(1))
    assert ledger.total_reserved() == MoneyMicros(1)
    ledger.expire_due(60)

    assert _rows(writer.events)[1:] == [
        ("ReservationAdjusted", {"intent_id": "bet-1", "remaining_amount": 1}),
        ("ReservationReleased", {"intent_id": "bet-1", "reason": "expired"}),
    ]


# --- The kill switch --------------------------------------------------------------


def test_a_stop_the_bot_makes_itself_is_recorded_and_sent_on() -> None:
    """The row names what stopped it, and the order sender hears from the kernel."""
    sink = _FakeDirectiveSink()
    switch, writer, machine, _ = _build_switch(directive_sink=sink)
    kernel = RiskKernel(
        writer, mode_machine=machine, kill_integration=KillIntegration(switch)
    )

    kernel.engage_kill(KillTrigger.POCKET_STOP)
    kernel.evaluate_intent(make_intent(intent_id="bet-1"), make_context())

    assert writer.events[0].payload["trigger"] == "POCKET_STOP"
    assert [(d.component, d.scope) for d in sink.received] == [
        ("riskkernel", "all_open_orders")
    ]
    assert _rows(writer.events[-1:]) == [
        ("IntentVetoed", {"intent_id": "bet-1", "reasons": ["KILLED"]})
    ]


def test_an_empty_code_never_confirms_a_dashboard_kill() -> None:
    """Before a code is asked for, and after it is used, nothing matches."""
    switch, _, machine, _ = _build_switch()
    dashboard = DashboardKillStub(switch)

    with pytest.raises(DashboardChallengeError):
        dashboard.confirm("")
    assert machine.mode is Mode.LIVE

    dashboard.confirm(dashboard.request_challenge())
    with pytest.raises(DashboardChallengeError):
        dashboard.confirm("")


# --- The kernel's own process -----------------------------------------------------


def test_a_mismatch_halt_records_how_far_out_the_books_were() -> None:
    """The row carries the gap and when it was seen, and what is off is a gap too."""
    kernel, writer, _ = _kernel_with_verifier("balance_breach")

    kernel.run_verification_cycle()

    snapshot = kernel.latest_verification
    assert snapshot is not None
    assert snapshot.cash_drift.value > 0
    assert _rows(writer.events[-1:]) == [
        (
            "VerificationMismatchHalt",
            {
                "cash_drift": snapshot.cash_drift.value,
                "verified_at_epoch_s": DEFAULT_NOW_EPOCH_S,
            },
        )
    ]


def test_the_checks_see_the_gap_and_the_kernel_s_own_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gap comes off the money, whatever the caller said about either."""
    kernel, _, _ = _kernel_with_verifier(
        "drift_within_tolerance", balance_tolerance=MoneyMicros(1_000)
    )
    kernel.run_verification_cycle()
    seen: list[object] = []
    evaluate = checks.evaluate_intent

    def _watch(intent: object, context: object) -> checks.Decision:
        seen.append(context)
        return evaluate(intent, context)

    monkeypatch.setattr(checks, "evaluate_intent", _watch)
    kernel.evaluate_intent(make_intent(), make_context())

    snapshot = kernel.latest_verification
    assert snapshot is not None
    assert snapshot.cash_drift.value > 0
    assert seen[0].verification is snapshot
    assert seen[0].account.reconciliation_uncertainty_buffer == snapshot.cash_drift


def test_a_promotion_row_shows_every_criterion() -> None:
    """Each line says what was needed, what was seen and whether it passed."""
    kernel = _kernel_at(Mode.RESEARCH)

    decision = kernel.request_promotion(_ALL_PASSING_EVIDENCE)

    row = kernel.ledger_writer.events[-1]
    assert row.payload["results"] == [
        {
            "criterion_id": result.criterion_id,
            "observed": result.observed,
            "threshold": result.threshold,
            "comparison": result.comparison.name,
            "passed": result.passed,
        }
        for result in decision.results
    ]
    assert row.payload["results"]


def test_the_process_logs_each_beat_and_each_row(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Until rows are kept, the log is the only place they show."""
    with caplog.at_level(logging.INFO, logger="windbreak.riskkernel"):
        RiskKernel(LoggingKernelLedgerWriter()).run(max_beats=2, heartbeat_interval=0)

    assert [(r.getMessage(), r.component) for r in caplog.records] == [
        ("mode=RESEARCH heartbeat beat=1", "riskkernel"),
        ("kernel event recorded event_type=ModeHeartbeat", "riskkernel"),
        ("mode=RESEARCH heartbeat beat=2", "riskkernel"),
        ("kernel event recorded event_type=ModeHeartbeat", "riskkernel"),
    ]
    assert caplog.records[1].event_type == "ModeHeartbeat"


def test_the_command_line_hands_its_options_to_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stop signal the loop waits on is the one the signals set."""
    handed_over: dict[str, object] = {}
    installed: list[object] = []
    monkeypatch.setattr(
        RiskKernel, "run", lambda _self, **options: handed_over.update(options)
    )
    monkeypatch.setattr(
        "windbreak.riskkernel.process._install_signal_handlers", installed.append
    )

    assert riskkernel_main(["--max-beats", "3", "--heartbeat-interval", "7"]) == 0

    assert handed_over["max_beats"] == 3
    assert handed_over["heartbeat_interval"] == 7
    assert handed_over["stop_event"] is not None
    assert installed == [handed_over["stop_event"]]


# --- What a refusal says ----------------------------------------------------------


def _ask_twice() -> None:
    """Ask for two lowerings at once."""
    governance = _governed().governance
    governance.request_lower(MoneyMicros(1))
    governance.request_lower(MoneyMicros(1))


def _confirm(nonce: str | None, *, waited: bool) -> None:
    """Confirm a lowering with ``nonce``, after its cool-off if ``waited``."""
    harness = _governed()
    harness.governance.request_lower(MoneyMicros(1))
    if waited:
        harness.clock.now += _COOL_OFF
    harness.governance.confirm_lower(nonce=nonce or "")


def _ack_queue() -> HumanAckQueue:
    """Return an empty approval queue that waits one minute."""
    return HumanAckQueue(
        writer=InMemoryKernelLedgerWriter(), releaser=_SpyReleaser(), ttl_seconds=60
    )


def _ask_twice_for_one_bet() -> None:
    """Ask for the same bet's approval twice."""
    queue = _ack_queue()
    queue.request_ack("bet-1", MoneyMicros(1), now=0)
    queue.request_ack("bet-1", MoneyMicros(1), now=0)


def _machine(mode: Mode) -> ModeStateMachine:
    """Return a mode machine in ``mode`` that may go no higher than PAPER."""
    return ModeStateMachine(mode_ceiling=Mode.PAPER, mode=mode)


@pytest.mark.parametrize(
    ("refused", "error", "message"),
    [
        (
            lambda: _governed().governance.request_lower(
                MoneyMicros(1), origin=ChangeOrigin.DASHBOARD
            ),
            ForbiddenOriginError,
            "floor lowering may only be requested from the CLI, not DASHBOARD",
        ),
        (
            _ask_twice,
            LoweringAlreadyPendingError,
            "a floor lowering is already pending confirmation",
        ),
        (
            lambda: _governed().governance.confirm_lower(nonce="any"),
            NoPendingLowerError,
            "no floor lowering is pending confirmation",
        ),
        (
            lambda: _confirm(None, waited=False),
            CoolOffActiveError,
            "floor lowering is not confirmable until 1100",
        ),
        (
            lambda: _confirm("wrong", waited=True),
            NonceMismatchError,
            "floor-lowering nonce does not match",
        ),
        (
            lambda: _build_switch()[0].rearm("any"),
            KillReArmError,
            "rearm is only valid from KILLED",
        ),
        (
            lambda: _build_switch(mode=Mode.KILLED)[0].rearm("any"),
            KillReArmError,
            "rearm confirmation phrase does not match",
        ),
        (
            lambda: DashboardKillStub(_build_switch()[0]).confirm("any"),
            DashboardChallengeError,
            "dashboard kill confirmation token is invalid",
        ),
        (
            lambda: _ack_queue().grant(approval_id="nobody", now=0),
            UnknownApprovalError,
            "unknown approval id: nobody",
        ),
        (
            _ask_twice_for_one_bet,
            DuplicateAckRequestError,
            "intent already has a pending acknowledgement: bet-1",
        ),
        (
            lambda: _machine(Mode.PAPER).rearm("any"),
            KillReArmError,
            "rearm is only valid from KILLED",
        ),
        (
            lambda: _machine(Mode.KILLED).rearm("any"),
            KillReArmError,
            "rearm confirmation phrase does not match",
        ),
        (
            lambda: _machine(Mode.PAPER).transition(Mode.LIVE),
            IllegalModeTransitionError,
            "illegal transition PAPER -> LIVE",
        ),
        (
            lambda: _machine(Mode.PAPER).transition(Mode.LIVE_MICRO),
            ModeCeilingExceededError,
            "promotion to LIVE_MICRO exceeds ceiling PAPER",
        ),
        (
            lambda: _machine(Mode.HALT).promote_one_rung(effective_ceiling=Mode.LIVE),
            IllegalModeTransitionError,
            "no ladder rung above HALT to promote to",
        ),
        (
            lambda: _machine(Mode.PAPER).promote_one_rung(effective_ceiling=Mode.LIVE),
            ModeCeilingExceededError,
            "promotion to LIVE_MICRO exceeds an active ceiling",
        ),
        (
            lambda: _machine(Mode.RESEARCH).demote_one_rung(),
            IllegalModeTransitionError,
            "no ladder rung below RESEARCH to demote to",
        ),
        (
            lambda: _kernel_at(Mode.HALT).request_promotion(_ALL_PASSING_EVIDENCE),
            IllegalModeTransitionError,
            "no promotion gate from HALT",
        ),
        (
            lambda: _kernel_at(Mode.PAPER).request_promotion(_ALL_PASSING_EVIDENCE),
            GatePlanUnavailableError,
            "no gate plan store wired; promotion blocked (fail-closed)",
        ),
        (
            lambda: _kernel_at(Mode.PAPER).apply_ledgered_override("any"),
            OverrideAcknowledgementError,
            "significance-override acknowledgement phrase does not match",
        ),
        (
            lambda: anchored_paper_window_days(None, now=lambda: 0),
            GatePlanUnavailableError,
            "no gate plan store wired; promotion evidence cannot be anchored "
            "(fail-closed)",
        ),
    ],
)
def test_a_refusal_says_what_is_wrong(
    refused: Callable[[], object], error: type[Exception], message: str
) -> None:
    """The owner acts on this text, so it has to name the real problem."""
    with pytest.raises(error) as caught:
        refused()

    assert str(caught.value) == message


def test_a_late_approval_is_told_it_lapsed() -> None:
    """The text names the approval that ran out."""
    queue = _ack_queue()
    approval_id = queue.request_ack("bet-1", MoneyMicros(1), now=0).approval_id

    with pytest.raises(AckLapsedError) as caught:
        queue.grant(approval_id=approval_id, now=60)

    assert str(caught.value) == f"acknowledgement has lapsed: {approval_id}"


def test_a_ledger_with_no_plan_says_so(tmp_path: Path) -> None:
    """Both places that need the plan name what is missing."""
    store = SqliteLedgerStore(tmp_path / "ledger.db")

    with pytest.raises(GatePlanUnavailableError) as promoting:
        _kernel_at(Mode.PAPER, gate_plan_store=store).request_promotion(
            _ALL_PASSING_EVIDENCE
        )
    with pytest.raises(GatePlanUnavailableError) as anchoring:
        anchored_paper_window_days(store, now=lambda: 0)

    assert str(promoting.value) == (
        "no registered gate plan; promotion blocked (fail-closed)"
    )
    assert str(anchoring.value) == (
        "no registered gate plan; promotion evidence cannot be anchored (fail-closed)"
    )


@pytest.mark.parametrize(
    ("check", "broken", "reason"),
    [
        (
            "fee_upper_bound_present",
            {"max_trading_fee": None},
            "no trading-fee upper bound",
        ),
        (
            "settlement_fee_upper_bound",
            {"max_settlement_fee": None},
            "no settlement-fee upper bound",
        ),
        (
            "daily_loss_limit",
            {"realized_loss_today": MoneyMicros(1_000_000_000)},
            "daily loss limit reached",
        ),
        (
            "trailing_drawdown_limit",
            {"pocket_value": MoneyMicros(0)},
            "trailing drawdown limit reached",
        ),
        (
            "forecast_freshness",
            {"forecast_epoch_s": None},
            "forecast is stale or missing",
        ),
        (
            "price_band_compliance",
            {"max_open_price": make_intent().price - make_intent().price},
            "price outside open band",
        ),
        (
            "participation_cap_compliance",
            {"visible_depth": None},
            "visible depth unknown",
        ),
        (
            "clock_skew_limit",
            {"exchange_clock_epoch_s": None},
            "exchange clock unknown",
        ),
        (
            "approval_token_uniqueness",
            {"used_intent_ids": frozenset({make_intent().intent_id})},
            "approval token already issued for intent id",
        ),
        (
            "idempotency_key_uniqueness",
            {"used_idempotency_keys": frozenset({make_intent().idempotency_key})},
            "idempotency key already used",
        ),
    ],
)
def test_a_veto_says_which_limit_stopped_the_bet(
    check: str, broken: dict[str, object], reason: str
) -> None:
    """These words go into the ledger and onto the dashboard."""
    only = tuple(c for c in checks.ALL_CHECKS if c.name == check)
    assert len(only) == 1, f"no check is called {check}"

    decision = checks.evaluate_intent(
        make_intent(), make_context(**broken), checks=only
    )

    assert decision.reasons == (reason,)


# --- Checking the books -----------------------------------------------------------


@pytest.mark.parametrize(
    ("expected", "said"),
    [
        (
            {"expected_available_cash": MoneyMicros(0)},
            "The account has $95.00 more than the books explain. "
            "No new bets until it's sorted out.",
        ),
        (
            {
                "expected_positions": {"NOT-HELD": ContractCentis(1)},
                "expected_open_order_ids": frozenset({"order-1"}),
            },
            "The bets it holds aren't the ones in the books. "
            "Its open orders aren't the ones in the books. "
            "No new bets until it's sorted out.",
        ),
    ],
)
def test_the_owner_is_told_exactly_what_doesn_t_match(
    expected: dict[str, object], said: str
) -> None:
    """Each part that is off is named, and nothing that matches is."""
    verifier, _, phone = _make_verifier("clean", **expected)

    verifier.run_cycle(DEFAULT_NOW_EPOCH_S)

    assert [message for _, _, message in phone.calls] == [said]


def test_each_check_of_the_books_is_written_down_whole() -> None:
    """The row carries every part of the verdict, not only the outcome."""
    verifier, writer, _ = _make_verifier("clean")

    snapshot = verifier.run_cycle(DEFAULT_NOW_EPOCH_S)

    assert _rows(writer.events) == [
        (
            "VerificationPassed",
            {
                "outcome": "CLEAN",
                "balance_ok": True,
                "position_ok": True,
                "open_order_ok": True,
                "verified_at_epoch_s": DEFAULT_NOW_EPOCH_S,
                "exchange_verified_available_cash": (
                    snapshot.exchange_verified_available_cash.value
                ),
                "cash_drift": 0,
                "semantics_fully_known": True,
            },
        )
    ]


def test_the_smallest_gap_is_still_a_gap() -> None:
    """One micro, or one contract-centi, inside the tolerance is drift, not clean."""
    clean, _, _ = _make_verifier("clean")
    cash = clean.run_cycle(DEFAULT_NOW_EPOCH_S).exchange_verified_available_cash
    one_micro_out, _, _ = _make_verifier(
        "clean",
        expected_available_cash=cash - MoneyMicros(1),
        balance_tolerance=MoneyMicros(1),
    )
    one_centi_out, _, _ = _make_verifier(
        "clean",
        expected_positions={
            **_BASELINE_EXPECTED_POSITIONS,
            "NOT-HELD": ContractCentis(1),
        },
        position_tolerance=ContractCentis(1),
    )

    for verifier in (one_micro_out, one_centi_out):
        outcome = verifier.run_cycle(DEFAULT_NOW_EPOCH_S).outcome
        assert outcome is VerificationOutcome.DRIFT_WITHIN_TOLERANCE


# --- What an approval allows ------------------------------------------------------


def test_an_approval_s_fee_cap_leaves_out_the_rounding_buffer() -> None:
    """The buffer is set aside but isn't a fee the order may be charged."""
    writer = InMemoryKernelLedgerWriter()
    ledger = ReservationLedger(writer)
    pipeline = ApprovalPipeline(
        ledger, TokenIssuer.from_key_material(b"k" * 32), config_hash="config"
    )

    token = pipeline.approve(
        make_intent(intent_id="bet-1"),
        make_context(
            max_trading_fee=MoneyMicros(30),
            max_settlement_fee=MoneyMicros(4),
            rounding_buffer=MoneyMicros(1_000),
        ),
    ).token

    assert token is not None
    assert token.claims.max_fee_micros == MoneyMicros(34)
    assert ledger.total_reserved() == MoneyMicros(5_001_034)
    assert _rows(writer.events[-1:]) == [
        (
            "ApprovalTokenIssued",
            {
                "intent_id": "bet-1",
                "sequence_number": 1,
                "expires_at": DEFAULT_NOW_EPOCH_S + 60,
            },
        )
    ]


def test_a_rebuilt_kernel_still_reads_the_plan_it_was_given(tmp_path: Path) -> None:
    """After a restart the plan is looked for in the ledger, not called missing."""
    kernel = RiskKernel.from_events(
        [],
        InMemoryKernelLedgerWriter(),
        mode_machine=ModeStateMachine(mode_ceiling=Mode.LIVE, mode=Mode.PAPER),
        gate_plan_store=SqliteLedgerStore(tmp_path / "ledger.db"),
    )

    with pytest.raises(GatePlanUnavailableError, match=r"^no registered gate plan;"):
        kernel.request_promotion(_ALL_PASSING_EVIDENCE)

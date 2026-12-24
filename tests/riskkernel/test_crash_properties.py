"""The floor holds whatever order things happen in, and wherever it crashes (#36).

:class:`FloorMachine` lets Hypothesis drive the approval pipeline through any mix
of bets, orders, part fills, cancels, checks of the balance and crashes. The
kernel's process can die around every ledger write. What is durable survives: the
ledger's rows and the venue. What isn't is lost: the money set aside, the signing
key, and any approval that nobody used.

After every step two things must hold. The account can always pay for every
approval that could still be used without going under the floor, and no order is
ever approved twice. When Hypothesis finds a failure it prints the steps and the
seed; ``--hypothesis-seed`` runs it again.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from tests.riskkernel.conftest import DEFAULT_NOW_EPOCH_S, make_context, make_intent
from windbreak.numeric.types import ContractCentis, MoneyMicros, PricePips
from windbreak.riskkernel.process import InMemoryKernelLedgerWriter
from windbreak.riskkernel.reservations import ApprovalPipeline, ReservationLedger
from windbreak.riskkernel.tokens import DEFAULT_TOKEN_TTL_SECONDS, TokenIssuer
from windbreak.tokens.verify import InMemorySingleUseRegistry, verify_token

if TYPE_CHECKING:
    from windbreak.ledger.events import Event
    from windbreak.riskkernel.reservations import ApprovalOutcome, Reservation
    from windbreak.tokens.verify import SignedApprovalToken

#: The floor, and what the account starts with above it: a few bets' worth, so
#: that bets run out of room quickly.
_FLOOR = 100_000_000
_ROOM = 12_000_000

#: The ledger writes an approval makes, in order: the money set aside, then the
#: token issued.
_WRITES_PER_APPROVAL = 2

#: Where the process dies: before or after the Nth ledger write of an approval,
#: or nowhere.
_CRASHES = st.none() | st.tuples(
    st.integers(min_value=1, max_value=_WRITES_PER_APPROVAL), st.booleans()
)


class ProcessDiedError(Exception):
    """The kernel's process stopped here."""


@dataclass
class DyingWriter:
    """A ledger writer whose rows outlive the process, and which can kill it.

    Attributes:
        rows: The rows that reached the disk, shared by every process in turn.
        crash: How many writes from now the process dies and whether the last
            one is kept, or ``None`` to carry on.
    """

    rows: list[Event]
    crash: tuple[int, bool] | None = None

    def record(self, event: Event) -> None:
        """Keep ``event``, unless the process dies before it is written.

        Args:
            event: The event to record.

        Raises:
            ProcessDiedError: If this is the write the process dies at.
        """
        if self.crash is None:
            self.rows.append(event)
            return
        writes_left, written = self.crash
        self.crash = (writes_left - 1, written)
        if writes_left > 1 or written:
            self.rows.append(event)
        if writes_left == 1:
            raise ProcessDiedError


@dataclass
class Venue:
    """The exchange: what it really holds, whatever the kernel believes.

    Attributes:
        cash: The balance left once every order's full cost is taken out.
        resting: What each order that is still waiting would give back.
    """

    cash: int
    resting: list[int] = field(default_factory=list)


class FloorMachine(RuleBasedStateMachine):
    """Bets, orders, cancels, balance checks and crashes, in any order."""

    def __init__(self) -> None:
        """Open an account and start the kernel's first process."""
        super().__init__()
        self.rows: list[Event] = []
        self.venue = Venue(cash=_FLOOR + _ROOM)
        self.now = DEFAULT_NOW_EPOCH_S
        self.processes = 0
        self.bets = 0
        self.costs: dict[str, int] = {}
        self.used: list[SignedApprovalToken] = []
        self.start_process()

    def start_process(self) -> None:
        """Start a process that knows only the ledger's rows and the balance."""
        self.processes += 1
        self.key = self.processes.to_bytes(32, "big")
        self.writer = DyingWriter(self.rows)
        self.ledger = ReservationLedger(self.writer, history=tuple(self.rows))
        self.pipeline = ApprovalPipeline(
            self.ledger, TokenIssuer.from_key_material(self.key), config_hash="config"
        )
        self.registry = InMemorySingleUseRegistry()
        self.tokens: list[SignedApprovalToken] = []
        self.seen_cash = self.venue.cash

    def ask(
        self, name: str, price: int, size: int, fee: int, crash: tuple[int, bool] | None
    ) -> SignedApprovalToken | None:
        """Ask for a bet to be approved, starting again if the process dies.

        Args:
            name: The bet's id, also used as its idempotency key.
            price: The limit price, in pips.
            size: The size, in contract-centis.
            fee: The most the trading fee can be, in micros.
            crash: Where the process dies, or ``None``.

        Returns:
            The approval, or ``None`` when refused or lost in a crash.
        """
        self.writer.crash = crash
        try:
            outcome = self.pipeline.approve(
                make_intent(
                    intent_id=name,
                    idempotency_key=name,
                    price=PricePips(price),
                    size=ContractCentis(size),
                ),
                make_context(
                    now_epoch_s=self.now,
                    floor=MoneyMicros(_FLOOR),
                    exchange_verified_available_cash=MoneyMicros(self.seen_cash),
                    max_trading_fee=MoneyMicros(fee),
                ),
            )
        except ProcessDiedError:
            self.start_process()
            return None
        self.writer.crash = None
        return outcome.token

    def still_owed(self) -> int:
        """Return the most the approvals still in hand could cost, in micros."""
        return sum(self.costs[token.claims.intent_id] for token in self.tokens)

    @rule(
        price=st.integers(min_value=1, max_value=9_999),
        size=st.integers(min_value=1, max_value=1_500),
        fee=st.integers(min_value=0, max_value=50_000),
        crash=_CRASHES,
    )
    def bet(self, price: int, size: int, fee: int, crash: tuple[int, bool]) -> None:
        """Ask for a new bet."""
        self.bets += 1
        token = self.ask(f"bet-{self.bets}", price, size, fee, crash)
        if token is not None:
            self.costs[token.claims.intent_id] = price * size + fee
            self.tokens.append(token)

    @precondition(lambda self: self.costs)
    @rule(data=st.data())
    def ask_again(self, data: st.DataObject) -> None:
        """Ask for a bet that was already approved, perhaps before a crash."""
        name = data.draw(st.sampled_from(sorted(self.costs)))
        assert self.ask(name, 1, 1, 0, None) is None

    def is_accepted(self, token: SignedApprovalToken) -> bool:
        """Return whether the order sender would use ``token`` now, using it up.

        Args:
            token: The approval to try.
        """
        return verify_token(
            token, key=self.key, now_epoch_s=self.now, registry=self.registry
        ).valid

    @precondition(lambda self: self.tokens)
    @rule(filled_ppm=st.integers(min_value=0, max_value=1_000_000))
    def place(self, filled_ppm: int) -> None:
        """Send the oldest approved order; the venue fills all, some or none."""
        token = self.tokens.pop(0)
        if not self.is_accepted(token):
            return
        self.used.append(token)
        cost = self.costs[token.claims.intent_id]
        self.venue.cash -= cost
        self.venue.resting.append(cost - cost * filled_ppm // 1_000_000)

    @precondition(lambda self: self.used)
    @rule(data=st.data())
    def replay(self, data: st.DataObject) -> None:
        """Try an approval that was already used, perhaps before a crash."""
        assert not self.is_accepted(data.draw(st.sampled_from(self.used)))

    @precondition(lambda self: self.venue.resting)
    @rule()
    def cancel(self) -> None:
        """Cancel the oldest order: the venue gives back what didn't fill."""
        self.venue.cash += self.venue.resting.pop(0)

    @precondition(lambda self: not self.tokens)
    @rule()
    def check_the_balance(self) -> None:
        """Read the venue's balance, which every order sent has come out of."""
        self.seen_cash = self.venue.cash
        self.ledger.release_all_active(reason="the verified balance shows it")

    @rule(seconds=st.integers(min_value=1, max_value=DEFAULT_TOKEN_TTL_SECONDS))
    def wait(self, seconds: int) -> None:
        """Let time pass, so that approvals can run out."""
        self.now += seconds

    @rule()
    def crash(self) -> None:
        """Stop between steps and start again."""
        self.start_process()

    @invariant()
    def the_floor_holds(self) -> None:
        """Every approval still in hand could be used and leave the floor whole."""
        assert self.venue.cash - self.still_owed() >= _FLOOR

    @invariant()
    def the_kernel_never_overstates_the_money(self) -> None:
        """What the kernel counts as free is never more than there is."""
        believed = self.seen_cash - self.ledger.total_reserved().value
        assert believed <= self.venue.cash - self.still_owed()


FloorMachine.TestCase.settings = settings(
    max_examples=100, stateful_step_count=30, deadline=None
)
TestTheFloorHoldsThroughAnything = FloorMachine.TestCase


@pytest.mark.parametrize("write", range(1, _WRITES_PER_APPROVAL + 1))
@pytest.mark.parametrize("written", [False, True])
def test_a_crash_inside_an_approval_never_leaves_it_usable(
    write: int, written: bool
) -> None:
    """Die at each edge of an approval: nobody holds a token afterwards, and the
    bet can be asked for again only if the first row never reached the disk.
    """
    machine = FloorMachine()
    machine.bet(5_000, 1_000, 0, (write, written))

    assert machine.processes == 2
    assert machine.tokens == []
    assert machine.ledger.total_reserved() == MoneyMicros(0)
    never_recorded = (write, written) == (1, False)
    assert (machine.ask("bet-1", 5_000, 1_000, 0, None) is not None) is never_recorded


class _InterruptedLedger(ReservationLedger):
    """A ledger where a second bet arrives just before the first is reserved."""

    def arrange(self, second_bet: threading.Thread) -> None:
        """Have ``second_bet`` start inside the next reservation.

        Args:
            second_bet: The thread asking for the second bet.
        """
        self._second_bet: threading.Thread | None = second_bet

    def reserve(
        self,
        intent_id: str,
        amount: MoneyMicros,
        idempotency_key: str,
        *,
        expires_at: int,
    ) -> Reservation:
        """Start the second bet, give it time to run, then reserve the first."""
        second_bet, self._second_bet = self._second_bet, None
        if second_bet is not None:
            second_bet.start()
            second_bet.join(timeout=0.2)
        return super().reserve(
            intent_id, amount, idempotency_key, expires_at=expires_at
        )


def test_a_second_bet_waits_until_the_first_is_reserved() -> None:
    """Room for one bet. The second arrives after the first passed its checks but
    before its money was set aside, and must not see that money as free.
    """
    ledger = _InterruptedLedger(InMemoryKernelLedgerWriter())
    pipeline = ApprovalPipeline(
        ledger, TokenIssuer.from_key_material(b"k" * 32), config_hash="config"
    )
    context = make_context(
        floor=MoneyMicros(_FLOOR),
        exchange_verified_available_cash=MoneyMicros(_FLOOR + 5_000_000),
    )
    outcomes: list[ApprovalOutcome] = []

    def ask(name: str) -> None:
        intent = make_intent(intent_id=name, idempotency_key=name)
        outcomes.append(pipeline.approve(intent, context))

    second_bet = threading.Thread(target=ask, args=("second",))
    ledger.arrange(second_bet)
    ask("first")
    second_bet.join(timeout=10)

    assert len(outcomes) == 2
    assert sum(outcome.token is not None for outcome in outcomes) == 1
    assert ledger.total_reserved() == MoneyMicros(5_000_000)

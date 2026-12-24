"""The AI spending guard, built from configuration and the ledger.

Every process that asks an AI model for a forecast shares one bill, so
they share this one way of building it: the PAPER loop
(:mod:`windbreak.scheduler.loop`), which rebuilds it at the head of every tick,
and the forecast notebook (:mod:`windbreak.scheduler.notebook`), which builds it
once per run. What has been spent and an operator's changed ceiling both come
off the ledger, which is what lets separate processes add up to one day and one
month, and what carries both across a restart.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final, cast

from windbreak.forecast.budget import (
    BUDGET_DAY_EXHAUSTED_EVENT,
    BUDGET_FORECAST_EXCEEDED_EVENT,
    BUDGET_MONTH_EXHAUSTED_EVENT,
    BUDGET_SPEND_RECORDED_EVENT,
    ResearchBudget,
)
from windbreak.ledger.events import ResearchBudgetHalted
from windbreak.scheduler.research_spend import (
    ResearchSpendRecorded,
    effective_per_day_micros,
    spend_by_day_from_records,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from windbreak.config.schema import WindbreakConfig
    from windbreak.forecast.budget import BudgetEvent
    from windbreak.ledger.store import LedgerRecord, SqliteLedgerStore

_LOGGER = logging.getLogger("windbreak.scheduler")

#: The component label stamped on every scheduler-authored ledger event.
_COMPONENT = "scheduler"

#: The per-UTC-day research ceiling a budget opens with when this ledger's
#: research rows cannot be folded. Zero, so every market halts on the budget
#: and no research money is spent, while the loop itself keeps beating. See
#: :func:`_research_ledger_state`.
_UNREADABLE_LEDGER_CEILING_MICROS: Final = 0

#: ``halt_kind`` stamped on a halt caused by the UTC day's budget running out.
_HALT_KIND_PER_DAY = "per_day"

#: ``halt_kind`` stamped on a halt caused by the UTC month having no room left.
_HALT_KIND_PER_MONTH = "per_month"

#: ``halt_kind`` stamped on a halt caused by one forecast breaching its ceiling.
_HALT_KIND_PER_FORECAST = "per_forecast"

#: The halts that belong to a stretch of time rather than to one market.
_CALENDAR_HALT_KINDS: Final = {
    BUDGET_DAY_EXHAUSTED_EVENT: _HALT_KIND_PER_DAY,
    BUDGET_MONTH_EXHAUSTED_EVENT: _HALT_KIND_PER_MONTH,
}


class SqliteBudgetLedgerWriter:
    """A research-budget ledger writer that appends to a `SqliteLedgerStore`.

    The persisting counterpart of
    :class:`~windbreak.forecast.budget.InMemoryBudgetLedger` (which that module
    documents as test-only), so a fail-closed research halt joins the same
    hash-chained ledger as every other stage of the tick.

    The budget engine's own :class:`~windbreak.forecast.budget.BudgetEvent` is a
    different shape from a ledger :class:`~windbreak.ledger.events.Event`, so
    this writer is the translation seam between them. Translation is *total*:
    each of the three breach kinds maps onto a typed ``ResearchBudgetHalted`` row,
    every successful charge maps onto a typed ``ResearchSpendRecorded`` row, and
    any other kind raises rather than silently dropping an audit row.

    Those ``ResearchSpendRecorded`` rows are what makes the daily ceiling
    survive a restart (issue #442): :func:`build_research_budget` folds them
    back into the day counter the next process opens with. Before them the
    ledger recorded only breaches, so a restarted loop had nothing to read and
    began every day at zero however much the day had already cost.
    """

    def __init__(self, store: SqliteLedgerStore) -> None:
        """Bind the writer to a ledger store.

        Args:
            store: The append-only store every halt event is persisted to.
        """
        self._store = store

    def record(self, event: BudgetEvent) -> None:
        """Append a budget event to the ledger as a typed row.

        Payload keys are read by subscript, never ``.get`` with a default, so a
        payload-shape drift surfaces as a loud ``KeyError`` rather than a
        silently zeroed audit row. Note the kinds name the spent amount
        differently: the per-day and per-month breach payloads carry
        ``spent_micros`` (that stretch's cumulative spend) while the
        per-forecast breach and the successful
        charge both carry ``cost_micros`` (that forecast's, or that charge's,
        own cost).

        Args:
            event: The budget event to persist.

        Raises:
            ValueError: If ``event`` is none of the four known kinds.
        """
        payload = event.payload
        if event.event_type == BUDGET_SPEND_RECORDED_EVENT:
            self._store.append(
                ResearchSpendRecorded(
                    component=_COMPONENT,
                    utc_day=cast("str", payload["utc_day"]),
                    market_ticker=cast("str", payload["market_ticker"]),
                    cost_micros=cast("int", payload["cost_micros"]),
                )
            )
            return
        if event.event_type in _CALENDAR_HALT_KINDS:
            self._store.append(
                ResearchBudgetHalted(
                    component=_COMPONENT,
                    market_ticker="",
                    halt_kind=_CALENDAR_HALT_KINDS[event.event_type],
                    utc_day=cast("str", payload["utc_day"]),
                    spent_micros=cast("int", payload["spent_micros"]),
                    budget_micros=cast("int", payload["budget_micros"]),
                )
            )
            return
        if event.event_type == BUDGET_FORECAST_EXCEEDED_EVENT:
            self._store.append(
                ResearchBudgetHalted(
                    component=_COMPONENT,
                    market_ticker=cast("str", payload["market_ticker"]),
                    halt_kind=_HALT_KIND_PER_FORECAST,
                    utc_day=cast("str", payload["utc_day"]),
                    spent_micros=cast("int", payload["cost_micros"]),
                    budget_micros=cast("int", payload["budget_micros"]),
                )
            )
            return
        raise ValueError(f"unhandled budget event type {event.event_type!r}")


def _research_ledger_state(
    records: tuple[LedgerRecord, ...], *, configured_micros: int
) -> tuple[int, Mapping[str, int]]:
    """Fold this ledger's research rows, failing closed *on the spend* (#442).

    Both folds refuse a row they cannot read rather than skipping it, because a
    skipped charge would undercount the day and re-open a ceiling that should be
    shut. What that refusal must not do is take the process with it. A malformed
    row can arrive from a schema migration or an external tool, it cannot be
    removed from an append-only hash-chained ledger, and
    :func:`build_research_budget` is called from the loop's ``build_paper_deps`` -- so
    letting the ``ValueError`` escape would stop the loop from *composing*: no
    heartbeat, no equity sample, no reconciliation, and no kill handling, under
    a ``restart: on-failure`` supervisor that would retry it forever. A loop
    that cannot start cannot honour a kill file; a loop that runs with research
    disabled can.

    So the refusal is caught here and turned into the strictest budget there is:
    a :data:`_UNREADABLE_LEDGER_CEILING_MICROS` (zero) ceiling opening on an
    empty day counter. Every market then halts on the budget and ledgers a
    ``ResearchBudgetHalted`` row saying so, no research money is spent, and the
    rest of the tick keeps running. The cause is logged as a ``CRITICAL`` on
    every rebuild -- at startup and at the head of every tick -- because a loop
    that cannot read its own spend history is an incident, not a mode.

    Args:
        records: This ledger's rows, in append order.
        configured_micros: The ceiling from configuration, used when the ledger
            carries no cap row (keyword-only).

    Returns:
        The ``(per_day_micros, spend_by_day)`` pair a budget opens with.
    """
    try:
        return (
            effective_per_day_micros(records, configured_micros=configured_micros),
            spend_by_day_from_records(records),
        )
    except ValueError as exc:
        _LOGGER.critical(
            "research spend history unreadable, opening a zero ceiling: %s",
            exc,
            extra={"component": _COMPONENT},
        )
        return (_UNREADABLE_LEDGER_CEILING_MICROS, {})


def build_research_budget(
    store: SqliteLedgerStore, config: WindbreakConfig
) -> ResearchBudget:
    """Build the loop's research spend guard from configuration *and the ledger*.

    Config supplies the per-forecast, per-month and page ceilings, and there is
    deliberately no way to inject a budget from outside: that is what makes an unlimited
    or absent budget unrepresentable rather than merely discouraged. All ceilings are
    already scaled integers, so they pass through untouched -- no arithmetic, and
    therefore no float, enters this path.

    Two things come off the **ledger** rather than the config, and both are
    issue #442 (see :mod:`windbreak.scheduler.research_spend`):

    * **What has been spent, day by day.** Folded from this ledger's
      ``ResearchSpendRecorded`` rows, so a process that restarts mid-day resumes
      on the day's and the month's real totals. Without it the per-UTC-day ceiling was a
      per-process ceiling, and ``restart: on-failure`` makes the process count
      per day unbounded.
    * **The per-UTC-day ceiling itself**, when an operator has changed it at
      runtime with ``windbreak set-research-budget``. The configured value --
      itself overridable at startup by ``windbreak run
      --research-per-day-micros`` -- is the fallback, so a deployment that never
      runs the verb is unaffected.

    Called by the PAPER loop's ``build_paper_deps`` at startup *and* by
    its ``_refreshed_budget`` at the head of every tick, so both facts are
    re-read while the loop runs rather than frozen at process start.

    An unreadable ``ResearchSpendRecorded`` / ``ResearchBudgetCapSet`` row does
    **not** propagate: :func:`_research_ledger_state` turns it into a zero
    ceiling on an empty counter, so the loop composes, beats, and refuses to
    spend rather than failing to start. A negative *configured* ceiling still
    aborts, below -- that is an operator's own YAML, correctable without
    touching an append-only ledger, and a loop that cannot determine its ceiling
    at all must not run.

    Args:
        store: The ledger store a charge or a fail-closed halt is recorded to,
            and the durable state both are folded back out of.
        config: The active configuration supplying the ceilings.

    Returns:
        A research budget opened on the ledger's own day counter and ceiling.

    Raises:
        ValueError: If any configured ceiling is negative -- aborting rather
            than degrading to an unenforceable budget.
    """
    caps = config.forecast.budget
    per_day_micros, opening_spend_by_day = _research_ledger_state(
        tuple(store.read_all()), configured_micros=caps.per_day_micros
    )
    return ResearchBudget(
        per_forecast_micros=caps.per_forecast_micros,
        per_day_micros=per_day_micros,
        per_month_micros=caps.per_month_micros,
        max_pages=caps.max_pages,
        ledger=SqliteBudgetLedgerWriter(store),
        opening_spend_by_day=opening_spend_by_day,
    )

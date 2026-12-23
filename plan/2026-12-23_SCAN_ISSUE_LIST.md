# The 90 scan issues: what to close, and why

**Date:** 2026-12-23 · **Status:** a list for the owner's yes. Nothing on it has been closed, labelled or changed.
**Companion:** [build plan](2026-12-23_BUILD_PLAN.md)

## The short version

| Proposal | Issues | Open afterwards |
|---|---|---|
| **1. Close as "not now".** The code is parked or replaced | 29 | 0 |
| **2. Fold into six batch issues, then close the originals.** The code stays | 58 | 6 |
| **3. Keep open.** They waste Kalshi requests, which can run into its limits | 3 | 3 |

That takes the open count from 155 to 74, before the plan's own issues are filed.

- **Closing loses nothing.** Each issue keeps its text and can be reopened, and the scans can find it again.
- **None of the 29 reports wrong behaviour in the product.** They ask for tests, speed, simpler code or a missing runbook entry. I read the stated goal of each one, and the titles and named files of the rest.
- **The scans are already off.** GitHub disabled all the scheduled scan workflows for inactivity, and the last one ran on November 3. "Pause new scans" now means not turning them back on until the MVP is done. That includes the hourly "hopper", which starts scans when the queue runs low. The bug and security scans are the two worth turning back on first.

## 1. Close as "not now" (29)

### The second SQL computation (3)

**Why:** SPEC §13.6 parks it. The plain Python scoring stays.

- [#250](https://github.com/Geoffe-Ga/windbreak/issues/250) (coverage) evaluation/sql_gates.py: scoring-primitive guard branches untested
- [#621](https://github.com/Geoffe-Ga/windbreak/issues/621) (perf) live_brier_degradation uses a correlated MAX(created_sequence) subquery (O(F^2) per gate eval)
- [#622](https://github.com/Geoffe-Ga/windbreak/issues/622) (perf) create_gate_database has no index on market_ticker; every metric JOIN is a nested-loop scan (O(F*R))

### Pre-registration and the metric registry (2)

**Why:** Parked with the promotion ladder.

- [#251](https://github.com/Geoffe-Ga/windbreak/issues/251) (coverage) evaluation/preregistration.py: GatePlan payload validation error paths untested
- [#253](https://github.com/Geoffe-Ga/windbreak/issues/253) (coverage) evaluation/registry.py: metric-registry validation guards untested

### Per-provider track records and cohort tables (7)

**Why:** Paper bets no longer wait for a provider to be proven on 150 results (S2-06).

- [#315](https://github.com/Geoffe-Ga/windbreak/issues/315) (coverage) evaluation/cohorts.py: empty-PAPER-cohort EmptyCohortError branch untested
- [#571](https://github.com/Geoffe-Ga/windbreak/issues/571) (perf) cohort_brier_table recomputes assign_cohorts for every forecast 7x (once per cohort)
- [#572](https://github.com/Geoffe-Ga/windbreak/issues/572) (perf) provider_track_records rescans all admitted forecasts once per provider (O(P*F))
- [#579](https://github.com/Geoffe-Ga/windbreak/issues/579) (coverage) dashboard/views/providers.py: _format_signed int and fallback branches untested
- [#610](https://github.com/Geoffe-Ga/windbreak/issues/610) (coverage) main.py: _run_evaluate_providers FATAL fold-error exit branch untested
- [#611](https://github.com/Geoffe-Ga/windbreak/issues/611) (coverage) forecast/providers/track_record.py: _require_int non-bool-int guard untested
- [#613](https://github.com/Geoffe-Ga/windbreak/issues/613) (coverage) main.py: _evaluate_providers_refusal ledger-path-is-directory branch untested

### The old weekly report and the dashboard (5)

**Why:** Replaced by the weekly note and monthly statement (S1-13, S2-13). The dashboard becomes optional.

- [#332](https://github.com/Geoffe-Ga/windbreak/issues/332) (perf) Dashboard _source() rebuilds the full read-model bundle (8 ledger scans + track-record file read) on every HTTP request
- [#570](https://github.com/Geoffe-Ga/windbreak/issues/570) (coverage) dashboard/views/models.py: fleet cost-row aggregation untested
- [#584](https://github.com/Geoffe-Ga/windbreak/issues/584) (complexity) decompose render_weekly_report (radon B, CC 8)
- [#608](https://github.com/Geoffe-Ga/windbreak/issues/608) (coverage) dashboard/app.py: _read_ack_approval_id fail-closed body-validation branches untested
- [#617](https://github.com/Geoffe-Ga/windbreak/issues/617) (coverage) evaluation/report.py: _selection_window_value no-cohorts default branch untested

### Tamper-evident ledger anchors (3)

**Why:** Parked until other people rely on the records.

- [#312](https://github.com/Geoffe-Ga/windbreak/issues/312) (mutation) harden ledger.read_anchors blank-line skip control-flow
- [#576](https://github.com/Geoffe-Ga/windbreak/issues/576) (coverage) ledger/anchor.py: non-object line and blank-line fail-closed paths untested
- [#585](https://github.com/Geoffe-Ga/windbreak/issues/585) (complexity) decompose _parse_anchor_line (radon B, CC 8)

### Operator drills and preflight (5)

**Why:** Parked until Stop 5.

- [#496](https://github.com/Geoffe-Ga/windbreak/issues/496) (complexity) decompose check_jurisdiction_markets_eligible (radon B, CC 9)
- [#580](https://github.com/Geoffe-Ga/windbreak/issues/580) (coverage) drills/key_rotation.py: absent-named-key skip branch untested
- [#583](https://github.com/Geoffe-Ga/windbreak/issues/583) (complexity) decompose _render_summary (radon B, CC 9)
- [#604](https://github.com/Geoffe-Ga/windbreak/issues/604) (docs) RUNBOOK omits the kill-rearm drill it claims to document (one of five shipped)
- [#609](https://github.com/Geoffe-Ga/windbreak/issues/609) (coverage) main.py: _run_preflight FATAL config-error exit branches untested

### The promotion ladder (1)

**Why:** Replaced by the owner's switch (S3-07).

- [#582](https://github.com/Geoffe-Ga/windbreak/issues/582) (complexity) decompose _override_promotes (radon B, CC 9)

### The weekly model-drift battery (1)

**Why:** Parked until Stop 5.

- [#597](https://github.com/Geoffe-Ga/windbreak/issues/597) (coverage) forecast/canary_providers.py: returned-observation VERSION_DRIFT verdict branch untested

### Separate risk and dashboard processes (1)

**Why:** Four processes become two (S3-05).

- [#624](https://github.com/Geoffe-Ga/windbreak/issues/624) (coverage) main.py: _run_riskkernel/_run_dashboard config-load-None FATAL exit branches untested

### Mutation-score testing (1)

**Why:** The mutation floor is parked (SPEC §17.6), and this issue is about its gate.

- [#599](https://github.com/Geoffe-Ga/windbreak/issues/599) (mutation) mutation gate cannot baseline: connector float-lint test not deselected in [tool.mutmut]

## 2. Fold into six batch issues (58)

Each batch becomes one issue listing the originals. The six small boundary tests for sizing and rounding are here because that code will handle real money. An agent does it while working on that stage, and drops any item whose code has since been replaced.

### Forecasting (8), with Stage 1

- [#494](https://github.com/Geoffe-Ga/windbreak/issues/494) (complexity) decompose ForecastRecord.__post_init__ (radon B, CC 9)
- [#497](https://github.com/Geoffe-Ga/windbreak/issues/497) (complexity) decompose _extract_results (radon B, CC 9)
- [#538](https://github.com/Geoffe-Ga/windbreak/issues/538) (coverage) forecast/cassettes.py: three corrupt-cassette ValueError guards untested
- [#577](https://github.com/Geoffe-Ga/windbreak/issues/577) (coverage) forecast/corpus.py: unreadable-JSON and non-object corpus error paths untested
- [#578](https://github.com/Geoffe-Ga/windbreak/issues/578) (coverage) forecast/providers/retry.py: cost-overrun ProviderCostOverrunError guard untested
- [#581](https://github.com/Geoffe-Ga/windbreak/issues/581) (complexity) decompose _load_results (radon B, CC 10)
- [#602](https://github.com/Geoffe-Ga/windbreak/issues/602) (complexity) decompose _attrs_hidden (radon B, CC 8)
- [#614](https://github.com/Geoffe-Ga/windbreak/issues/614) (coverage) main.py: _live_research_http configured-endpoint wiring untested

### Kalshi connection and paper exchange (9), with Stages 1 and 2

- [#320](https://github.com/Geoffe-Ga/windbreak/issues/320) (perf) _consume_through_prints re-sorts the print pool per resting request in allocate_resting_fills
- [#495](https://github.com/Geoffe-Ga/windbreak/issues/495) (complexity) decompose PaperExchange._allocate_resting_fills (radon B, CC 9)
- [#539](https://github.com/Geoffe-Ga/windbreak/issues/539) (coverage) net/live_http.py: _content_type_of header-skip branch untested
- [#586](https://github.com/Geoffe-Ga/windbreak/issues/586) (types) Any leaks in the live Kalshi REST connector (adapter + normalize)
- [#589](https://github.com/Geoffe-Ga/windbreak/issues/589) (types) Any leaks in connector.paper session-fixture parsing
- [#591](https://github.com/Geoffe-Ga/windbreak/issues/591) (types) Any leaks in connector.fake fixture readers
- [#601](https://github.com/Geoffe-Ga/windbreak/issues/601) (perf) _allocate_resting_fills scans self._resting twice per step (once per side)
- [#607](https://github.com/Geoffe-Ga/windbreak/issues/607) (coverage) connector/resilience.py: broken-ledger-writer isolation in _ledger_halt untested
- [#615](https://github.com/Geoffe-Ga/windbreak/issues/615) (coverage) connector/validation.py: _recurse_into_value non-mapping list-item branch untested

### Bet selection and scheduling (16), with Stage 2

- [#168](https://github.com/Geoffe-Ga/windbreak/issues/168) (mutation) harden _IntUnit comparison operators (__le__/__gt__/__ge__) at equality
- [#169](https://github.com/Geoffe-Ga/windbreak/issues/169) (mutation) harden edge._is_annualizable strict-positive boundaries
- [#170](https://github.com/Geoffe-Ga/windbreak/issues/170) (mutation) harden edge._walk_book_cost fill boundary and break control-flow
- [#171](https://github.com/Geoffe-Ga/windbreak/issues/171) (mutation) harden selector.kelly_size entry-guard boundaries
- [#173](https://github.com/Geoffe-Ga/windbreak/issues/173) (mutation) harden sizing._headroom_cap_centis zero-headroom clamp
- [#333](https://github.com/Geoffe-Ga/windbreak/issues/333) (mutation) harden numeric.divide zero-denominator guard boundary
- [#291](https://github.com/Geoffe-Ga/windbreak/issues/291) (perf) aggregate_bucket_exposure recomputes effective_buckets(peer.tags) per target bucket (redundant sorts)
- [#493](https://github.com/Geoffe-Ga/windbreak/issues/493) (complexity) decompose project_exposure (radon B, CC 9)
- [#574](https://github.com/Geoffe-Ga/windbreak/issues/574) (perf) _participation_fixed_point re-walks the full ask book each pass (O(n^2) over ask levels)
- [#588](https://github.com/Geoffe-Ga/windbreak/issues/588) (types) Any leaks in scheduler.research_spend ForecastCreated ledger payload
- [#600](https://github.com/Geoffe-Ga/windbreak/issues/600) (coverage) scheduler/loop.py: UnknownMarketError veto fallback in _approve_stage untested
- [#606](https://github.com/Geoffe-Ga/windbreak/issues/606) (coverage) selector/__init__.py: final-size edge-rejection branch in _size_and_emit untested
- [#619](https://github.com/Geoffe-Ga/windbreak/issues/619) (perf) resolution_sequences_from_instants rescans every ledger position per resolved market (O(R*L))
- [#625](https://github.com/Geoffe-Ga/windbreak/issues/625) (types) Any leaks in scheduler.weekly_data ForecastCreated ledger payload
- [#628](https://github.com/Geoffe-Ga/windbreak/issues/628) (perf) project_exposure re-derives each holding's correlation tags per candidate (O(candidates×holdings×tags) per tick)
- [#630](https://github.com/Geoffe-Ga/windbreak/issues/630) (perf) project_exposure iterates the held tuple three times for market/event/total exposure sums

### Scoring, records, settings and alerts (9), with Stage 2

- [#316](https://github.com/Geoffe-Ga/windbreak/issues/316) (coverage) evaluation/bootstrap.py: zero-baseline-sum ValueError + rejection-sampling arm untested
- [#319](https://github.com/Geoffe-Ga/windbreak/issues/319) (perf) rebuild() re-scans the full ledger record list 11 times, once per read-model projection
- [#569](https://github.com/Geoffe-Ga/windbreak/issues/569) (coverage) alerts/factory.py: five unconfigured-skip branches untested
- [#587](https://github.com/Geoffe-Ga/windbreak/issues/587) (types) Any leaks in config.loader generic dataclass builder (type[Any] / -> Any)
- [#590](https://github.com/Geoffe-Ga/windbreak/issues/590) (types) Any leaks across evaluation ledger/fixture payload readers
- [#612](https://github.com/Geoffe-Ga/windbreak/issues/612) (coverage) evaluation/metrics.py: _edge_bucket_index maximal-edge final-bucket fallthrough untested
- [#616](https://github.com/Geoffe-Ga/windbreak/issues/616) (coverage) main.py: _shutdown_reason recorded-signal-reason branch untested
- [#626](https://github.com/Geoffe-Ga/windbreak/issues/626) (types) Any leaks in alerts.sinks EmailMessage[Any, Any] stdlib-generic boundary
- [#629](https://github.com/Geoffe-Ga/windbreak/issues/629) (perf) SinkDelivery.__post_init__ re-introspects alerts.sinks module globals via registered_sink_names() on every delivery

### Orders and money rules (8), with Stage 3

- [#165](https://github.com/Geoffe-Ga/windbreak/issues/165) (coverage) order_gateway/sweeper.py: move-breach and empty-book guard branches untested
- [#289](https://github.com/Geoffe-Ga/windbreak/issues/289) (perf) Reconciler.run_once re-scans the full fill history once per vanished order (O(orders × fills))
- [#290](https://github.com/Geoffe-Ga/windbreak/issues/290) (perf) StaleOrderSweeper._resolve_stale re-scans the full fill snapshot once per stale order (O(orders × fills))
- [#573](https://github.com/Geoffe-Ga/windbreak/issues/573) (perf) Sweeper._freeze_ticker re-scans the full tracked-order tuple per frozen ticker (O(K*N))
- [#595](https://github.com/Geoffe-Ga/windbreak/issues/595) (coverage) riskkernel/verification.py: malformed-payload fail-closed guards in _resting_entry/_fill_entry untested
- [#596](https://github.com/Geoffe-Ga/windbreak/issues/596) (coverage) order_gateway/gateway.py: partial-retire branch of in-flight closing tally untested
- [#603](https://github.com/Geoffe-Ga/windbreak/issues/603) (complexity) decompose OrderGateway._rehydrate_from_wal (radon B, CC 8)
- [#623](https://github.com/Geoffe-Ga/windbreak/issues/623) (coverage) order_gateway/gateway.py: _UnwiredSubmitter.submit fail-closed NotImplementedError untested

### Documents and dependencies (8), any time

- [#257](https://github.com/Geoffe-Ga/windbreak/issues/257) (docs) README format.sh comment names removed black+isort instead of ruff format
- [#258](https://github.com/Geoffe-Ga/windbreak/issues/258) (docs) README claims 32 pre-commit hooks but .pre-commit-config.yaml defines 26
- [#325](https://github.com/Geoffe-Ga/windbreak/issues/325) (deps) bump ruff 0.15.1 → 0.16.0 (lint/format-behavior; separate from passive batch)
- [#326](https://github.com/Geoffe-Ga/windbreak/issues/326) (deps) batch 12 compatible minor/patch bumps (mypy, pytest, coverage, import-linter, …)
- [#592](https://github.com/Geoffe-Ga/windbreak/issues/592) (docs) LEGAL_AND_COMPLIANCE says rebuild writes six read-model files; code writes eleven
- [#594](https://github.com/Geoffe-Ga/windbreak/issues/594) (docs) docs/RUNBOOK cites loop.py:1687 for research-cache derivation; actual line is 2698
- [#605](https://github.com/Geoffe-Ga/windbreak/issues/605) (docs) RUNBOOK says rebuild writes ten read-model files; code writes eleven
- [#627](https://github.com/Geoffe-Ga/windbreak/issues/627) (deps) batch 2 newly-behind test-tooling minor bumps (mutmut 3.7.0→3.8.0, pytest-mock 3.15.1→3.16.0)

The dependency items (#325, #326, #627) overlap with the open Dependabot pull request #633. Check them against it first.

## 3. Keep open (3)

These cost real requests on every run. S1-02 needs the last two.

- [#575](https://github.com/Geoffe-Ga/windbreak/issues/575) (perf) Sweeper._move_breach re-fetches the same order book and market per order on an unfrozen ticker. Asks Kalshi for the same price once per order
- [#618](https://github.com/Geoffe-Ga/windbreak/issues/618) (perf) KalshiConnector.get_market walks the entire /markets and /events catalogs for a single-ticker lookup. Reads the whole Kalshi catalog to look up one market
- [#620](https://github.com/Geoffe-Ga/windbreak/issues/620) (perf) MarketSnapshotTask.run_once issues a fresh /exchange/status GET per market (N+1). Asks for the exchange's status once per market

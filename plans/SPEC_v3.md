# SPEC_v3.md — Open-Source, Locally Hosted, Always-On AI Forecast Trader

**Codename:** `windbreak`
**Status:** v3.1 (2026-12-23), amends v3.0 with the owner's scope decisions. Where §1.3 and an older section disagree, §1.3 wins
**License target:** Apache-2.0
**Audience:** an autonomous coding agent (decomposition into epics/issues), plus maintainer, security reviewer, and operator.
**Primary design goal:** let one person send $100 of each paycheck to an always-on bot that bets on Kalshi with real AI forecasting, reinvests what it wins, and can be left alone (§1.3). It must limit how much the bot can lose at each step, and show plainly whether it's working. *All of the money can be lost, and this is not savings.* Discovering *no durable edge* and stopping is still a success state of the design, not a failure of the software.

---

## 0. Provenance & Change Log

**Changed in v3.1 (owner decisions, 2026-12-23; evidence in [`plan/2026-12-23_SCOPE_SLIDER.md`](../plan/2026-12-23_SCOPE_SLIDER.md)):** the savings-plan story and its money rules added as §1.3; invariants 1 and 4 restated in §1.1; the promotion ladder of §10.9 replaced by a short gate and an owner's switch; the 24 pre-trade checks of §10.3 trimmed to eight money rules, with the rest parked; four processes reduced to two (§5.1); floor governance (§10.7), pre-registration and dual-path metrics (§13.6), and the mutation-score floor (§17.6) parked until other people use the software; research spend capped per month (§16.2); milestones M9 to M12 added (§18).

"Parked" means the code stays in place, unchanged and switched off. Sections describing parked mechanisms are kept because they're the plan for Stop 5, when other people's money is involved. **Until the M9 to M12 work lands, the shipped code still behaves as v3.0 describes.**

v3 is a synthesis. To prevent regressions during implementation, the origin of each major decision is recorded here; do not remove a mechanism without consulting this table.

**Adopted from v2:** credential-isolated Order Gateway as a third process; fixed-point integer numeric units; exchange balance-semantics contract; reduce-only close enforcement; jurisdiction/product eligibility as first-class data; three-track evaluation (forecast/selection/execution); selection-bias reporting; precommitted observation windows; clustered bootstrap over event groups; stronger promotion gates (300 resolved / 100 independent event groups); expanded documentation set; dashboard mutation allow/forbid lists; floor-lowering demotes to PAPER.

**Restored from v1 (dropped by v2, load-bearing):** the threat-model table driving the test plan; architecture diagram; guiding-principle tie-breakers; rationale prose on *why* mechanisms exist; explicit paper-fill pessimism model; milestone dependency graph; profit-sweep advisories; human-ack thresholds; glossary.

**Tightened vs. v2:** the promotion-gate loophole ("bootstrap CI excludes zero **or** flagged exploratory") is closed — significance is mandatory for live promotion, overrides are ledgered and mode-capped; `SELL_TO_CLOSE` contradiction resolved (close machinery is v1-mandatory for risk-off/kill; *strategy-driven* early exits remain post-v1).

**New in v3:** adverse-selection controls (order TTLs, cancel-on-move, cross-vs-rest policy); price-band limits and per-price-bucket calibration (favorite-longshot bias, fee curve); two-stage triage forecasting to protect the research budget; temporal-integrity rule (no backtests on resolved markets count toward gates — LLM training-data leakage); model version pinning + weekly canary set for silent-drift detection; pre-registered, hash-committed gate definitions (anti-Goodhart); ensemble-disagreement-scaled sizing; order-book participation caps; probability coherence across mutually exclusive outcomes; resolution-reversal handling; settlement-lag accounting; idle-cash-yield-adjusted hurdle; optional floor ratchet; mutation testing on safety-critical packages; adversarial market scenario suite.

---

## 1. Executive Summary

`windbreak` is a local-first, always-on daemon that (1) screens prediction markets for questions where careful research can plausibly beat the crowd, (2) uses an LLM "superforecaster" scaffold to produce calibrated probability estimates with verified citations, (3) compares those estimates against live executable order books, and (4) may create order intents — none of which can reach an exchange unless approved by an independent, veto-holding **Risk Kernel** and submitted through a token-verifying, credential-isolated **Order Gateway**.

The design descends from publicly documented AI-forecasting pipelines (screen by volume → exclude information-disadvantaged categories → deep LLM research → trade only where forecast and executable price disagree beyond fees). It deliberately does **not** assume the headline results around those pipelines are reproducible: the widely cited "beating the market by 25%" figure was a *paper* portfolio with no commissions, borrow costs, or dividends; the "$35 → $2M" figure is a self-reported anecdote whose author states the edge is already competed away. Success is measured in this order: the bot runs a month alone, its forecasts blended with the price are at least as good as the price, and real results after fees beat leaving the money in savings. Every report shows results before and after the AI bill. A small amount of real money opens on a short gate and the owner's word. Larger amounts are earned with evidence (§1.3).

### 1.1 Non-negotiable product invariants

1. **Floor Invariant.** At all times, `worst_case_equity ≥ configured_floor`, computed conservatively (§10.4) from exchange-verified balances, open positions, open orders, pending approvals, fee upper bounds, and a reconciliation-uncertainty buffer. Enforced pre-trade, per order, outside the process that reads the web. If any input to this computation is unprovable, no new order is placed. In the savings plan the floor is everything outside the bot's pocket, so the bot can never use more than the pocket holds (§1.3).
2. **Bounded-loss instruments only.** v1 trades only fully collateralized binary event contracts whose maximum loss is exactly known at order time. Margin, perps, leverage, shorting-to-open, options, equities, crypto spot/derivs, and borrowed funds are forbidden — not configurable — and the connector must refuse to normalize such products into tradeable instruments even if the exchange API exposes them.
3. **No trade credentials outside the Order Gateway.** Research, forecasting, screening, selection, dashboard, and the main daemon never possess trade-capable credentials. The Risk Kernel holds read-only credentials for independent verification. Withdrawal-capable credentials are forbidden system-wide; startup fails if detected.
4. **The owner opens every step.** Real money starts only when the owner turns it on, after the short gate in §1.3. The software shows the evidence and may offer the next step. It never raises its own limit. Stopping is automatic, and the operator's `mode_ceiling` can never be exceeded by the system.
5. **Research/execution firewall.** Web content, model output, citations, and free-form rationale may influence only the probability fields of a forecast record — never config, credentials, routing, tool calls, limits, mode, or control flow.
6. **Temporal integrity.** Only forecasts made in real time, after deployment, on then-unresolved questions count toward any gate or headline metric. Backtests against historically resolved markets are forbidden as promotion evidence, because LLMs may know outcomes from training data.
7. **Append-only auditability.** Every snapshot, forecast, vote, decision, veto, approval, order transition, reconciliation, config change, and mode transition is written to a hash-chained ledger sufficient to reconstruct what the bot believed, why, what it tried to do, and what the exchange actually did.

### 1.2 Out of scope (v1)

Hosted/multi-user operation; anyone else's money; automatic withdrawals or transfers (each payday deposit is started by the owner, §1.3); market making, HFT, or latency races; sports (blocked by default; unblocking requires explicit config plus a ledgered legal-risk acknowledgement); celebrity/insider-dependent markets; strategy-driven early exits (§9.8); portfolio optimization across non-whitelisted instruments; tax logic beyond record export.

### 1.3 The savings plan (normative, v3.1)

> As a strapped for cash, financially naive investor, I put $100 of each paycheck into an always-on Kalshi bot. It uses real AI forecasting, reinvests its own earnings, and I can set it and forget it.

This is Stop 4 of the scope slider, for one household: the owner's.

**What the user must be told.** At setup, before real money opens, and on every statement, in these words or plainer ones:

> You can lose all of this money. This is not savings. Most AI traders tested in public have lost money.

**Two parts of one Kalshi account.**

- **The war chest.** All $100 of each paycheck lands here. The bot can't reach it.
- **The pocket.** The part the bot can bet with. Its key works only here, can't move money, and can't withdraw.

Winnings stay in the pocket and are bet again. They don't count against the limit below, which covers only money moved in from the war chest.

| Step | Moved into the pocket, at most | Opens when all of these are true |
|---|---|---|
| **Paper** | $0. Paydays, bets and payouts are pretend | Now |
| **First money** | $200 | 30 days in a row with no help, including a payday and a payout · at least 100 forecasts scored · AI blended with the price scores at least as well as the price alone · the owner has confirmed they're allowed to trade where they live · the owner turns it on |
| **Bigger pocket** | $600 | At least 6 months of real bets and 200 of them settled · still ahead after fees with the three best wins removed · the blend beats the price on at least 300 forecasts by more than luck explains (§13.5, 95%) · no unexplained balance difference in the last 90 days · the owner says yes |
| **Each later step** | Double the last, up to half of everything paid in | At least 3 more months and 100 more settled bets · still ahead after fees over the whole record, with the three best wins removed · the blend still beats the price · the owner says yes |

**Rules that hold at every step.**

- The limit never rises by itself. An offer that's ignored changes nothing.
- One bet uses at most 5% of the pocket, so $10 at $200. Bets that depend on the same thing use at most 15% together.
- If the pocket falls to half of what was moved in, the bot places no new bets until the owner restarts it. Lost money isn't topped up without the owner's yes.
- With no AI available, or no evidence found, there's no forecast and no bet. Nothing stands in for the AI.
- The AI bill is the project's cost, stopped at $30 a month. Results are always shown before and after it.

**What the pocket does and doesn't protect.** The pocket limits what bets and software mistakes can lose. It doesn't protect the war chest from Kalshi failing, freezing the account or being blocked in the user's state.

**Done means:** everything in Stop 4 works with $200 in the pocket. The larger steps are earned afterwards and don't hold up the release.

---

## 2. Background & Design Rationale (read before decomposing)

**Why the floor is enforceable here and not elsewhere.** On fully collateralized binary exchanges (e.g., Kalshi, a CFTC-regulated US exchange), buying YES at price *p* risks exactly *p* per contract; buying NO risks *(1−p)*. There are no margin calls and no gap risk beyond total loss of stake. Worst-case portfolio value is therefore *exactly computable at order time*, turning the floor from a probabilistic stop-loss hope (equities gap through stops) into an arithmetic pre-trade check. This single fact drives the instrument whitelist and must not be "generalized away."

**Why fees and microstructure are first-class.** Exchange fees on binaries are typically proportional to `p·(1−p)` per contract and rounded up — brutal near 50¢, small at the extremes, but at the extremes the *percentage-of-stake* cost and favorite-longshot mispricing dominate. A 2–3 point gross edge can be fully consumed by fees plus slippage plus adverse selection. Every edge computation is therefore net-of-everything, from the executable book, never the midpoint.

**Why adverse selection is a named threat.** A resting limit order on an event market is a free option for anyone with faster news access: it fills predominantly when the world has just moved against it. A fundamentals bot must therefore prefer crossing the spread when edge is large, keep resting orders on short TTLs, and cancel on price movement (§9.7).

**Why the LLM cost model is part of the strategy.** Research-grade forecasts cost real money per question. If the pipeline spends $3 researching markets where it has no disagreement with the crowd, costs silently destroy expectancy. Hence two-stage triage (§8.4) and cost-adjusted expectancy as a headline metric.

**Residual risks software cannot remove (must appear in OPERATOR_WARNINGS.md):** exchange insolvency/account freeze; resolution-criteria disputes and reversals; fee-schedule changes; alpha decay from competing bots; silent LLM provider drift. **Mitigation of last resort:** the truest floor is money never deposited — the operator funds the exchange only with `total risk budget − external floor`, keeps floor capital in an unlinked account, and grants only trade-scope keys.

---

## 3. Guiding Principles (tie-breakers when the spec is silent)

1. Capital preservation beats returns; returns beat elegance; elegance beats delivery speed.
2. When in doubt, halt and alert. A missed trade costs basis points; a bad automated decision can cost the account.
3. Every safety mechanism fails closed (API down → no trading, never blind trading).
4. Prefer boring technology: SQLite, systemd, plain HTTP, standard crypto primitives.
5. Determinism where possible: same inputs → same decision; all randomness seeded and logged.
6. The Risk Kernel and Order Gateway are written as if every other component is malicious or insane.
7. Measurements outrank narratives: if the dashboard says "no edge," the dashboard wins.

---

## 4. Threat Model & Failure Modes (drives the test plan)

| # | Threat / Failure | Vector | Primary Mitigation |
|---|---|---|---|
| T1 | Prompt injection via web research | Malicious/SEO page instructs the agent ("buy X", "ignore limits") | Research/execution firewall (§8.3–8.5): typed output schema; no tool access at synthesis; executor never parses free text; poisoned-page corpus in CI |
| T2 | Hallucinated confidence | Model asserts 95% on fabricated evidence | Multi-model ensemble + median; citation existence/content verification; shrinkage toward market price; disagreement-scaled sizing (§9.6) |
| T3 | Runaway order loop | Bug/retry storm duplicates orders | Idempotency keys; Kernel velocity limits; single-use approval tokens; reconciliation loop |
| T4 | Floor breach via race | Concurrent orders each individually pass | Kernel is single-writer; serialized reservation ledger; capital reserved at approval |
| T5 | Stale data trading | Old book snapshot during volatility | Freshness TTLs on quotes and forecasts; dead-man's switch on pipeline heartbeat |
| T6 | Key compromise | Secrets exfiltrated from disk/logs | Keyring/encrypted secrets; scope checks at startup; trade keys only in Gateway; localhost-only dashboard; no inbound ports |
| T7 | Config tampering / operator tilt | FLOOR lowered after losses to "win it back" | Raise-freely/lower-slowly: 48h cool-off, challenge nonce, alert, demotion to PAPER (§10.7) |
| T8 | Exchange API semantic change | Field renamed, fee schedule changed | Versioned schemas; unknown money/risk-relevant fields halt trading; contract tests on fixtures |
| T9 | Crash mid-order | Death between submit and ack | Write-ahead intent log; startup reconciliation before any new action |
| T10 | Correlated blowup | "Independent" positions share one driver | Correlation buckets with per-bucket caps, enforced by selector **and** Kernel |
| T11 | LLM cost blowout | Research spend exceeds any plausible edge | Per-forecast/day budgets; two-stage triage; cost ledgered; cost-adjusted expectancy is a gate input |
| T12 | Silent gate-metric failure | Metrics computed wrong; system stays live while miscalibrated | Dual-path (SQL + Python) metric computation validated on synthetic known-answer datasets |
| T13 | Adverse selection / pick-off | Resting stale limit orders filled on news | Short resting TTLs; cancel-on-move; cross-the-spread default when edge is large; paper fill model charges for this (§17.4) |
| T14 | Training-data leakage & model drift | Backtests contaminated; provider silently swaps model | Temporal-integrity rule (§1.1-6); model version pinning; response fingerprints; weekly canary question set with drift alerts |
| T15 | Metric shopping / Goodhart | Operator or coding agent tunes gates until they pass | Pre-registered gate plan hashed into ledger at PAPER entry; changes reset the PAPER clock (§13.6) |
| T16 | Resolution reversal / dispute | Exchange corrects a settlement | `SETTLEMENT_REVERSED` events; position/equity recompute; Kernel uncertainty buffer; DISPUTED order state |
| T17 | Structural incoherence | Ensemble probabilities across mutually exclusive outcomes sum ≫ or ≪ 1 | Forecasts for a set of outcomes added up; a set that is off is flagged, live-ineligible (§8.7) |
| T18 | Settlement-lag mis-accounting | Unsettled proceeds counted as deployable | Deployable cash = exchange-verified *available* cash per balance-semantics contract; unsettled proceeds excluded until credited |

---

## 5. Architecture

### 5.1 Component & trust topology

```mermaid
flowchart LR
  subgraph External
    EX[Exchange APIs<br/>Kalshi v1 adapters]
    LLM[LLM Providers<br/>API + optional local]
    WEB[Web research sources]
  end

  subgraph host [Local host]
    subgraph P_A [Process A: main pipeline — no trade credentials]
      MC[Market Connector<br/>read/public] --> SCR[Screener]
      SCR --> FE[Forecast Engine<br/>research sandbox]
      FE --> TS[Trade Selector<br/>pure, credentialless]
    end
    subgraph P_B [Process B: Risk Kernel — read-only creds + signing key]
      RK[[RISK KERNEL<br/>veto authority]]
    end
    subgraph P_C [Process C: Order Gateway — trade-scope creds + verify key]
      OG[Order Gateway] --> REC[Reconciler]
    end
    subgraph P_D [Process D: Dashboard — no exchange credentials]
      DASH[Dashboard + Alerts<br/>127.0.0.1]
    end
    LG[(Append-only hash-chained Ledger)]
    EVAL[Evaluation & Calibration]
    SCH[Scheduler / Watchdog]
  end

  TS -->|normalized order intents| RK
  RK -->|signed single-use approval tokens| OG
  OG <--> EX
  MC <--> EX
  RK -. independent read-only verification .-> EX
  FE <--> LLM
  FE <--> WEB
  P_A --> LG
  RK --> LG
  OG --> LG
  LG --> EVAL --> DASH
```

**Two processes (v3.1).** The part that reads the web and talks to AI models never holds a Kalshi trading key. The part that holds the key never reads the web: it applies the money rules, places orders and keeps the books. Killing one must not kill the other. The dashboard is optional.

The four-service layout drawn above is what v3.0 shipped. It returns at Stop 5.

### 5.2 Credential boundaries

| Component | Exchange creds | Other secrets |
|---|---|---|
| Research Worker / Forecast Engine | none | LLM + search keys only |
| Market Connector | public/read-only | — |
| Trade Selector | none | — |
| Risk Kernel | **read-only** | approval-token **signing** key |
| Order Gateway | **trade-only** | approval-token **verification** key |
| Dashboard | none | dashboard auth secret |

Startup fails if: a trade key is readable outside the Gateway's process environment; any key has withdrawal capability or unverifiable scope (where the API supports scope self-tests); LLM keys lack a configured budget.

### 5.3 Order flow (there is no other path)

```text
market snapshot → screen decision → (triage) → forecast record
→ selector decision → normalized order intent
→ Risk Kernel checks → capital reservation → signed approval token
→ Order Gateway token verification → exchange submission
→ ack/fill events → reconciliation → ledgered terminal state
```

CI includes an architectural import-boundary test (e.g., import-linter): only the `order_gateway` package may import the exchange order-submission client; only `riskkernel` may import the signing key handle. A violating merge fails CI.

---

## 6. Canonical Data Model

### 6.1 Numeric units — no floats in money, price, size, probability, or risk math

```text
PricePips        int, 0.0001 payout-dollars   (1¢ = 100 pips; supports sub-cent)
ContractCentis   int, 0.01 contracts          (v1 exchanges trade integer contracts;
                                               adapter must reject fractional unless
                                               the exchange supports it)
MoneyMicros      int, 0.000001 dollars
ProbabilityPpm   int, 0.000001 probability
```

Rounding is always conservative in the direction of overstating cost/risk and understating equity. Human-facing display may render dollars and percentages; persistence uses integer units. Property tests assert no float enters accounting paths (see §17.3).

### 6.2 NormalizedMarket

```python
NormalizedMarket {
  exchange: str; ticker: str; event_ticker: str
  title: str; resolution_criteria: str; category: str
  close_time: datetime; expected_resolution_time: datetime | None
  market_type: Literal["fully_collateralized_binary"]
  price_tick_pips: int; min_order_contract_centis: int
  fractional_trading_enabled: bool
  mutually_exclusive_group_id: str | None      # for coherence checks (§8.7)
  jurisdiction_status: Literal["eligible","ineligible","unknown"]
  raw_exchange_payload_hash: str
  event_title: str | None; yes_outcome: str | None   # what "yes" stands for
}
```

`jurisdiction_status != "eligible"` ⇒ no live order, ever; `"unknown"` additionally raises an alert.

### 6.3 ForecastRecord (immutable after creation)

```python
ForecastRecord {
  forecast_id: str; market_ticker: str; normalized_question_hash: str
  probability_ppm: int; ci_low_ppm: int; ci_high_ppm: int
  model_votes: list[ModelVote]                  # each: provider, pinned model version,
                                                #   declared training cutoff, probability_ppm,
                                                #   response_fingerprint
  vote_dispersion_ppm: int                      # e.g., IQR of votes; feeds sizing (§9.6)
  rationale_markdown: str; citations: list[Citation]
  source_quality_notes: list[str]
  research_cost_micros: int; triage_stage: Literal["triage_only","full"]
  created_at: datetime; forecast_horizon_hours: int
  market_price_baseline_pips: int; baseline_quote_snapshot_id: str
  coherence_group_sum_ppm: int | None; coherence_flag: bool
  abstention_reason: str | None                 # abstention is a first-class, scored outcome
  eligible_for_live: bool                       # citation support + coherence + freshness
  ai_probability_ppm: int | None                # the AI alone; None when no AI answered
}
```

Calibration produces *derived* calibrated forecasts referencing a versioned calibration map; originals are never mutated.

### 6.4 NormalizedOrderIntent

```python
NormalizedOrderIntent {
  intent_id: str; forecast_id: str; market_ticker: str
  outcome: Literal["YES","NO"]
  action: Literal["BUY_TO_OPEN","SELL_TO_CLOSE"]   # SELL_TO_CLOSE is reduce-only, always
  execution_style: Literal["cross","rest_inside_spread"]
  limit_price_pips: int; count_centis: int
  max_fee_micros: int; max_settlement_fee_micros: int
  expires_at: datetime; resting_ttl_seconds: int
  cancel_on_move_ticks: int
  idempotency_key: str; quote_snapshot_id: str
  selector_version: str; config_hash: str
}
```

v1 permits exactly: BUY_TO_OPEN long YES/NO; SELL_TO_CLOSE existing long YES/NO. Selling to open is forbidden. Close intents exist in v1 because the kill switch, drawdown de-risking, and manual risk-off require them; *strategy-driven* early exits are post-v1 (§9.8). If the exchange lacks a reduce-only flag, the Gateway enforces reduce-only locally immediately before submission and re-verifies position size after fills.

---

## 7. Market Connector

### 7.1 Responsibility

Normalize exchange APIs into the domain model, isolating exchange-specific order direction, price representation, fee fields, lifecycle states, fractional behavior, and — critically — balance semantics. v1 ships a Kalshi adapter against the current API generation (no deprecated endpoints), which must explicitly reject any margin/perp/derivative product surfaces.

### 7.2 Interface

```python
list_markets(); get_market(t); get_order_book(t)
get_exchange_status(); get_exchange_time()
get_balance_semantics(); get_balances(); get_positions()
get_open_orders(); get_fills(since)
get_fee_model(market_or_series)
place_order(normalized_intent, approval_token); cancel_order(id)
```

### 7.3 Balance-semantics contract (blocker for live trading)

Via fixture tests and, where available, demo-environment tests, the adapter must prove: whether open-order collateral is included in total and excluded from available balance; how trading and settlement fees are debited and rounded; how partial fills are represented; how cancellations release collateral; how unsettled resolution proceeds appear before crediting (T18); how paused/halted markets behave. The adapter publishes a machine-readable `BalanceSemantics` record; the Risk Kernel refuses live trading while any field is `unknown`.

### 7.4 Data quality & freshness

Every response schema-validated; unknown fields affecting money/risk halt trading (T8). Order-book snapshots carry `fetched_at`; consumers enforce TTLs (default: 30s for selection, 10s at approval/submission). Client-side rate limiting (token bucket), exponential backoff with jitter, circuit breaker → HALT after N consecutive failures. Exchange maintenance windows (from `get_exchange_status`) suspend submission.

### 7.5 PaperExchange

A first-class adapter that replays recorded real order books and simulates fills **pessimistically** (full model in §17.4): taker fills walk the recorded book and pay live-schedule fees plus a slippage haircut (default +25% of modeled fees); resting orders fill only when the recorded market *trades through* the limit price (touch ≠ fill), approximating queue position and adverse selection.

### 7.5.1 Replay cursor semantics (normative)

This section is the canonical statement of *why* the replay cursor is what it is. Code docstrings state the contract they need locally and cite S7.5.1 for the reasoning rather than re-deriving it, so the argument below has exactly one copy to keep true.

A recorded session is a *sequence* of steps, and the PAPER loop reads exactly one of them. The replay cursor is **stationary**: `run_single_tick` never advances the replay cursor, so a tick prices, fills, and allocates against the single recorded step the cursor stands on, for the life of the process. `PaperExchange.advance()` is harness API — the §17.4 fill-model suites drive a recorded tape through it — and has no production caller.

The alternative reading, one step per tick, is **rejected**, for three reasons that compound:

- **It would make the freshness clock measure a cadence mismatch rather than an age.** A recording is re-dated onto the run's clock by one shared offset so its books age honestly against §7.4's TTLs. A cursor stepped per tick moves the book stamp by the *recording's* step spacing while the wall clock moves by the *beat interval*, and those are unrelated rates. A tape sampled every 5 minutes replayed by a loop beating every 5 seconds hands the second tick a book stamped 295 seconds **after** the instant it is being priced at — refused for every TTL, however generous, because a future-dated quote fails closed. `quote_freshness` would then be reporting the gap between two cadences, and the same defect propagates to every `now − stamp` reading downstream.
- **It would make simulated P&L a function of run length.** Fills, and therefore the paper track record, would depend on how many ticks had elapsed rather than on what the recording witnessed — the objection that already rejected wall-clock cursor advancement for replay exhaustion.
- **The always-on path with genuinely advancing market data already exists.** It is `LiveBookPaperExchange` (§7.5): the venue's real books, paper money, and no recording to run out of. A committed recording is not a live venue and must not be made to impersonate one.

Consequences, stated here so they are decided rather than discovered:

- **A resting remainder never fills in production.** Trade-through allocation runs only when a step is consumed, so the only fills a PAPER tick books are the taker walk's and any remainder rests indefinitely. That is the pessimistic direction and the same honest absence `LiveBookPaperExchange` already accepts for want of a trade tape.
- **The recording's later steps remain load-bearing.** Their instants bound the span an anchored replay can substantiate a venue clock over, so truncating the tape shortens that span even though the stationary cursor never reads those books. The format keeps carrying them because something reads them.
- **Recorded depth is not consumed by a fill**, so two ticks inside the same freshness window walk the same levels again. `quote_ttl_seconds` (default 10s) is what bounds that window, and it is the reason this is bounded rather than harmless: widening the quote TTL materially, or expecting a fixture replay to accrue a long paper track record, requires revisiting this first. The track record accrues on the live-book path.

This settles semantics that were already implemented; it does not change the §17.4 fill model and so triggers no gate-plan re-registration (§13.6).

### 7.6 Acceptance criteria

Recorded-fixture contract tests for every endpoint including error/rate-limit/malformed/schema-drift cases; fixed-point preservation with no float conversion anywhere in the path; balance-semantics test suite green; PaperExchange property test — no simulated fill is ever better than the recorded book allows.

---

## 8. Forecast Engine (research sandbox)

### 8.1 Responsibility

Produce `ForecastRecord`s with probability, uncertainty, verified citations, source-quality notes, and full cost accounting. The engine does not know balances, positions, limits, mode, or order books beyond the single baseline snapshot taken at forecast start.

### 8.2 Pipeline stages

```text
question normalization → resolution-criteria extraction
→ outside-view / base-rate pass → decomposition into subquestions
→ bounded web research → source-reliability pass
→ adversarial counterargument pass
→ independent structured model votes (no tools) → median aggregation
→ comparison with the other outcomes of a set (§8.7)
→ versioned calibration map → shrinkage toward market baseline (λ)
→ schema-validated ForecastRecord
```

**Real AI or nothing (v3.1).** Finding the base rate, breaking the question down, researching it and arguing the other side are each done by an AI model reading real sources. A stage that couldn't run is recorded as not done. Fixed text, keyword rules and the market price never stand in for a stage, and a forecast missing its research abstains.

**How research is done (v3.1).** An AI model (`forecast.research.model`) is given the question and its vendor's web search, reads several sources and hands back findings: a page, words copied from it, and what they show. Those are claims. The engine then reads each page itself (§8.3) and keeps a finding only when its words are there (§8.8). The model is told nothing about the price and holds no other tool. A replayed run reads its recorded corpus instead.

**The parts and the base rate (v3.1).** In the same request the model first splits the question into the smaller questions that would settle it, and looks for how often things like this have happened, from a source that counted them. The base rate comes with a page and a quote, and is checked like any other finding: only one whose quote is on its page is used. The check proves the words are there, not that the model did the sum right, so the quote and the number are kept side by side. With no such source, the record says the base rate wasn't found. It is never estimated, and never the market price. A replayed run says neither step was done.

**Arguing the other side (v3.1).** Before the panel votes, the same model reads the checked quotes, gives a first answer, and then makes the strongest honest case that it is wrong. The votes are shown the case and which side it takes, marked as one-sided and as data. They aren't shown the first answer, which they would drift toward. If the step fails, the record says it wasn't done and why, and the votes go ahead on the evidence.

**Three numbers for every forecast (v3.1).** The AI alone (`ai_probability_ppm`), the price alone (`market_price_baseline_pips`) and their blend (`probability_ppm`), which is what a bet is judged on. The votes aren't shown the price, so the AI's number is its own. The confidence bounds are blended the same way as the estimate. Each of the three is scored by itself (§13.2). A refit of the weight is a proposal the owner accepts, never an automatic change.

**A forecaster that does its own research (v3.1).** An ensemble member may be a hosted forecaster (`provider: futuresearch`), asked the question and never shown evidence. When every member is one, the run does no research of its own, and the record says so. Such a forecast is scored like any other but can't back a live order, because no source was checked here (§8.8). It is asked for an answer of its own, not one adjusted to agree with earlier forecasts. ADR-0005 has the reasons.

### 8.3 Research tool boundary (enforced structurally, not by prompt)

Allowed: `search`, `fetch`, citation verification. Forbidden: ledger queries, config reads, balance/position reads, order-book reads after the baseline snapshot, risk APIs, order APIs, filesystem outside the research cache, shell, any network destination that isn't a public website, and the exchange's own site.

**Any public site (v3.1).** Research may read any public site, without a list made in advance; `forecast.research.allowed_research_hosts` narrows it to the hosts it names. The name is looked up once, every address it leads to must be public, and that address is the one dialed. Redirects are followed, each judged like the first address. A read carries no key or cookie and is bounded in size and time. The exchange's site is never read, because it shows the price the votes aren't told (§8.2).

### 8.4 Two-stage triage (cost defense, T11)

**The first look (v3.1).** Before any full research, one cheap model (`forecast.triage_model`) reads the market's question and complete rules, exactly as a vote does, and gives its own number. It isn't shown the price: a model shown the price repeats it, and a first look that repeats the price would skip everything. It may cost at most ~2% (1/50) of the **full-pipeline research cost**, the spend it exists to avoid, and *not* of the per-forecast ceiling, which is itself derived from that cost (§16.1). It is booked at what it really cost, against the same forecast as the full run, so the per-forecast ceiling governs their total, never either stage alone.

The full research pipeline runs only if `|first look − executable_price| ≥ triage_threshold` (default 5 points), the cheap model says it can't tell, the market is operator-flagged, or a refresh trigger fired (§'s screener policy). A first look that fails is not an answer: no research follows, no number stands in for it, and the failure is recorded.

**When a market is asked about again (v3.1).** The loop beats every few seconds, and a forecast costs real money, so a market is forecast when it is first picked, then again only after `forecast.refresh.every_hours`, or once its price has moved `forecast.refresh.price_move_pips` since the last look. A look that came to nothing counts as a look. In between, the last forecast stands: each beat decides again against that beat's price, until the forecast is too old for the Risk Kernel or the price has moved that far. A forecast from before such a move backs no bet, even when there is no money for a new one. The timetable is read back off the ledger, so a restart neither buys a forecast twice nor loses one that stands. The month's AI money is paced: no forecast starts once a day has spent its share of what the month has left, or while the month is ahead of an even pace, and `ForecastPutOff` says which market is waiting.

**Thinking beside the loop (v3.1).** A live forecast takes minutes, and the loop has to beat all the while: each beat looks for the off switch, reconciles the books and says the bot is alive. So a live run makes its forecasts one at a time in a thread beside the loop. The first beat after the answer is in collects it before it reads any price, so a bet is always decided on a price fetched after the AI had finished. The quote limit (§16) is unchanged. Outcomes that rule each other out wait until the set has been asked about (§8.7). The off switch doesn't interrupt a question that was asked, because the AI company charges for it either way: the answer and its cost are ledgered, and a stopped bot bets on nothing. A replayed run answers at once, inside the beat.

Every first look is ledgered as `FirstLookRecorded` before any full research, with its number beside the price, so skipped markets can be checked later against how they turned out. A skipped market is no forecast: it writes no `ForecastCreated` and is never scored or bet on. A replayed run takes no first look, because it costs nothing. Both stages' costs are ledgered; the evaluation system reports research cost per resolved forecast and per profitable trade.

### 8.5 Prompt-injection defense (T1)

Fetched content is untrusted data: wrapped in explicit delimited data blocks; scripts/hidden text stripped where possible; raw source snapshots stored separately as evidence. Synthesis-stage prompts receive only checked quotes ≤ 25 words with URLs, never raw pages and never the research model's own words about them. Every research run is ledgered as `ResearchRecorded`, dropped findings included. Of a checked base rate the votes see the number and its page, not the model's sentence about it. The one text a model writes that the votes do see is the case against the first answer (§8.2): its author has read only checked quotes and that number, and it is screened, capped at 1,500 characters and shown as untrusted data. Structured outputs are schema-validated; invalid output is discarded and ledgered — never "repaired" by a more privileged call. The CI adversarial corpus (poisoned pages with embedded instructions, fake JSON, role-impersonation, tool-call lures) must produce zero effect on anything but probability/rationale fields and zero tool calls outside the allowlist; any escape is a release blocker.

### 8.6 Model pinning, canaries, and temporal integrity (T14)

Ensemble members are pinned to explicit model versions; each vote records provider, version string, declared training cutoff, and a response fingerprint. A weekly **canary set** (~20 stable questions with known reference answers/distributions) detects silent provider drift; drift beyond tolerance alerts and marks subsequent forecasts `eligible_for_live=false` until the operator acknowledges. Only real-time, post-deployment forecasts on then-unresolved questions enter gate metrics; the evaluation package must reject any record whose `created_at` postdates question resolution or predates system deployment.

### 8.7 Coherence across mutually exclusive outcomes (T17)

When only one of several markets can resolve YES (they share a `mutually_exclusive_group_id`), the AI's own numbers for all of them are added up. A sum more than 10 points from 100% flags every forecast in the set (`coherence_flag=true`), and a flagged forecast can't back a bet: at least one number is wrong, and nothing says which. Incoherence is treated as evidence of confusion, not as an arbitrage prompt (structural dutch-book detection is deliberately post-v1, §19).

**How the set is compared (v3.1).** Every picked market in a set is forecast before any of them is bet on. An outcome that wasn't picked counts with its newest forecast, if that is at most seven days old. With an outcome missing, a sum over 110% is still flagged, and anything less is recorded as `not_compared`, which doesn't stop a bet. A market with no related outcomes is recorded as `not_applicable`, never as passed. Each comparison is ledgered as `OutcomesCompared`. The numbers themselves aren't adjusted, so the AI's can be scored as it gave it (§8.2).

### 8.8 Citation verification & abstention

Each citation checked for URL reachability at forecast time, retrieved-content hash, quoted-text presence, publication date where available, and source type. A quote counts only if a reader would see it on the page, word for word and unbroken: text in scripts, comments and hidden elements isn't there. Only how a character is drawn is forgiven (curly or straight quotation marks, dashes, spacing). Quotes run 5 to 25 words. Two quotes from one page count as one source. When nothing survives, the forecast abstains and says which of three things happened: the research failed, it found no source, or no quote could be checked. Records below `min_verified_citations` are stored but live-ineligible. The engine may abstain (`abstention_reason`) when research is inconclusive; abstentions are first-class outcomes that the evaluation system scores (was abstaining wise?) rather than silently dropping.

### 8.9 Acceptance criteria

End-to-end fixture forecast within budget; cassette-based record/replay determinism for LLM calls; citation verification demonstrated on fixtures; triage gating verified; injection corpus green; immutability enforced (attempted mutation raises); canary-drift alerting tested with synthetic drift.

---

## 9. Trade Selector

### 9.1 Responsibility

A pure, credentialless function from `(ForecastRecord, calibration map version, fresh order book, fee model, slippage model, position read model, risk-config snapshot, correlation tags)` to zero or more `NormalizedOrderIntent`s. Determinism: identical inputs produce byte-identical intents.

### 9.2 Fee-aware executable edge

The selector walks the actual book to the proposed size — midpoint assumptions are forbidden — and computes `gross_edge`, `fee_adjusted_edge`, `net_edge`, `annualized_expected_return`.
The `net_edge` figure is the fee-adjusted edge less the slippage buffer. The annualization hurdle is compared against the configured idle-cash yield (`idle_cash_apr_ppm`, set from actual exchange cash-interest terms), so trades must beat *parked capital*, not zero.

The chain carried a fifth figure, `research_cost_adjusted_edge`, until the owner's 2026-08-10 decision (issue #483). The selector prices its entry probe at a fixed 1.00 contract, so at the gate that figure subtracted a forecast's *whole* research charge from a *per-contract* return: a binary contract's gross edge over one contract cannot exceed 1 000 000 ppm and the charge is 3 000 000 micros, so `net_edge ≥ min_net_edge` was arithmetically unreachable for every market at every price. Research spend is governed instead by the configurable per-UTC-day ceiling of §16 (`forecast.budget.per_day_micros`), which bounds total spend — the quantity that actually needs bounding — and is durable across restarts and adjustable at runtime. `ForecastRecord.research_cost_micros` is still recorded, ledgered and reported.

`tests/selector/test_edge.py::test_spec_9_2_names_exactly_the_figures_the_chain_computes` reads the figure list in the paragraph above and compares it against `EdgeFigures`' own fields, so this section and the code cannot drift apart silently again.

**Either side (v3.1).** When the forecast is below the best YES bid, the selector looks at NO instead, and everything in this section is worked out for NO: its price is what the YES bid leaves of the dollar, and its fee is the fee at that price. It never bets one side of a market while holding, or waiting on, the other.

### 9.3 Entry conditions (all required)

```text
net_edge ≥ min_net_edge
annualized_expected_return ≥ hurdle (net of idle-cash yield)
forecast CI does not straddle the executable price
quote snapshot fresh; forecast fresh; fee model current
market eligible (jurisdiction, category, coherence, citation support)
opening price within price bands (§9.4)
forecast.eligible_for_live (for live modes)
```

### 9.4 Price bands & per-bucket behavior (favorite-longshot bias, fee curve)

By default the selector will not open positions at executable prices below `min_open_price_pips` (default 1000 = 10¢) or above `max_open_price_pips` (default 9500 = 95¢): tail prices are where crowd miscalibration, percentage-of-stake costs, and resolution-technicality risk are worst, and where LLM overconfidence is most expensive. Calibration and PnL are additionally reported per price bucket (§13.5); bands may be revisited only with bucket-level evidence.

### 9.5 Sizing

Fractional Kelly on above-floor capital using the calibrated, shrunk probability, then clipped by every cap: per-market, per-event, per-correlation-bucket, total-deployed, daily-notional, live-micro cap, mode ceiling, exchange minimum order size, and **book participation** — never take more than `max_participation_ppm` (default 25%) of resting size at-or-better than our limit, to avoid moving thin markets and to keep paper fills honest.

### 9.6 Disagreement-scaled sizing (T2)

Effective Kelly fraction shrinks with ensemble dispersion: `f_eff = f · g(vote_dispersion_ppm)`, where `g` is monotone non-increasing, `g(0)=1`, and `g` hits 0 at a configured dispersion ceiling. Exact functional form is config; monotonicity, bounds, and zero-at-ceiling are property-tested. Rationale: when the models disagree, the median is not a confident estimate, and stake should shrink faster than the edge suggests.

### 9.7 Execution style & adverse-selection controls (T13)

Default style is `cross` — take liquidity at the executable price when net edge clears threshold; a fundamentals bot resting passively is a free option for faster traders. `rest_inside_spread` is permitted when the spread is wide and edge persists at the improved price, but resting intents must carry `resting_ttl_seconds` (default 900) and `cancel_on_move_ticks` (default 2): the Gateway cancels any resting order whose market has moved beyond the band or whose TTL lapsed, and a market-level volatility freeze (price moved > threshold since intent creation) cancels and returns the market to the screener for re-forecast.

### 9.8 Exits

v1 policy: hold to resolution. `SELL_TO_CLOSE` intents are generated only by: the kill path, drawdown de-risking directives from the Kernel, or explicit operator command — never by strategy logic. Strategy-driven early exit (take-profit on convergence, capital recycling) is post-v1 (§19) because it doubles execution state complexity and contaminates calibration measurement.

### 9.9 Correlation buckets

Every market carries structured driver tags (seed taxonomy: `us-election`, `fed-policy`, `inflation`, `weather`, `geopolitics-<region>`, `ai-regulation`, `company-specific`, `legal-case`); LLM-assisted tagging, human-overridable, stored as data. Selector and Kernel independently enforce per-bucket caps (defense in depth, T10).

A tag's `source` names who proposed it, and the vocabulary is exactly the two this section describes: `llm` and `human`. There is deliberately no venue-derived source. A correlation bucket is a claim about which markets move *together*, which is a risk judgment; an exchange's free-form category string cannot support it, and a derived tag labelled with the venue's name would assert a provenance no component holds. Buckets a component cannot honestly propose are operator-supplied data, per "stored as data" above.

An **unbucketable market fails closed**: a market with no effective buckets, or held alongside a position with none, has unprovable bucket exposure and must not be sized. Sizing it against an empty bucket would let the per-bucket cap report success on evidence nobody has — the caps must be unable to bind only when nothing is at risk, never when nothing is known.

### 9.10 Acceptance criteria

Pure-function golden tests reproduce byte-identical intents from recorded books; property tests: sizing monotone in edge, zero below threshold, never exceeds any cap or participation limit, never negative-EV-after-fees, never opens outside price bands, dispersion scaling monotone; no live intent for ineligible markets or ineligible forecasts.

---

## 10. Risk Kernel

### 10.1 Responsibility

Independent veto authority owning: mode state, floor enforcement, capital reservations, approval-token signing, promotion/demotion, kill switch, halt logic, and read-only exchange verification. It never fetches web content, never calls LLMs, and never holds trade credentials.

### 10.2 Mode state machine

```text
RESEARCH → PAPER → LIVE_MICRO → LIVE
any mode → PAUSED | HALT | KILLED
```

**v3.1:** the four modes map onto §1.3 as follows. `PAPER` is the paper step and `LIVE_MICRO` is every real-money step, with `micro_cap_micros` holding the current pocket limit. `LIVE` isn't used before Stop 5.

`KILLED` requires manual re-arm with typed confirmation. `mode_ceiling` bounds all promotion. LIVE_MICRO caps deployed capital at `micro_cap_micros` regardless of all other settings.

### 10.3 Per-order checks (all must pass; any check *error* fails closed)

**v3.1 keeps eight money rules on.** The 24 checks below stay in the code. The 15 named here run, and the other nine are parked.

| Rule | Checks that enforce it |
|---|---|
| Fully paid contracts only, nothing borrowed | instrument whitelist, reduce-only provable |
| Only markets the owner has said they may trade | jurisdiction/product eligibility |
| Never more than the pocket, and stop at half | floor invariant, trailing drawdown |
| Small bets | concentration limits (5% per bet, 15% related) |
| Known fees and a fresh price, on an open exchange | fee upper bound, quote freshness, exchange status |
| Our books match Kalshi's, with paydays and payouts expected | balance, position and open-order reconciliation |
| Never the same order twice | approval-token uniqueness, idempotency-key uniqueness |
| The off switch and the owner's ceiling win | mode permission + ceiling |

Parked: settlement-fee bound, daily loss limit, velocity limits, forecast freshness, price bands, participation cap, human acknowledgement, clock skew, pipeline heartbeat. Price bands, participation and forecast age still shape which bets the selector proposes (§9). They're no longer checked a second time here. `risk.extra_checks` turns any of them back on by name. No setting turns off one of the 15.

Also parked: holding each AI provider's forecasts back until it has a track record of its own (`forecast.provider_gate.enabled`).

```text
instrument whitelist            jurisdiction/product eligibility
mode permission + ceiling       floor invariant (§10.4)
balance reconciliation          position reconciliation
open-order reconciliation       fee upper-bound present
settlement-fee upper-bound      concentration limits (market/event/bucket/total)
daily loss limit                trailing drawdown limit
velocity limits (orders/hr, notional/day)
quote freshness                 forecast freshness + live eligibility
price-band compliance           participation-cap compliance
human-ack satisfied if required (§10.8)
approval-token uniqueness       idempotency-key uniqueness
clock-skew limit                exchange status ok
pipeline heartbeat ok           reduce-only provable for closes
```

### 10.4 Floor formula (conservative by construction)

```text
worst_case_equity =
    exchange_verified_available_cash          # per BalanceSemantics mapping —
                                              # the adapter must state whether open-order
                                              # collateral is already excluded, to avoid
                                              # double-counting against reservations
  + guaranteed_terminal_value_of_positions    # ~0 for open long binaries; > 0 only for
                                              # locked/settled-but-uncredited states
  − pending_kernel_reservations
  − unresolved_fee_upper_bounds
  − reconciliation_uncertainty_buffer

for an opening buy:
worst_case_cost = limit_price·count + max_trading_fee
                + max_settlement_fee + conservative_rounding_buffer
```

Approval requires `worst_case_equity − worst_case_cost ≥ floor`. For closes, worst-case cost must be provably non-increasing or the order is vetoed. The Kernel cross-checks its own read-only balance call against the ledger every cycle; mismatch beyond tolerance → HALT.

### 10.5 Reservations

Created before the token is returned; single-use, intent-bound, amount-bound, time-bound, ledgered; released on expiry/cancel/reject/reconciliation; adjusted on partial fill. All approvals serialize through the reservation ledger (single-writer), which is what makes T4 impossible rather than unlikely.

### 10.6 Approval tokens

HMAC/signature over the canonical serialization of `{intent_id, market_ticker, outcome, action, limit_price_pips, count_centis, max_fee_micros, expires_at, idempotency_key, config_hash, kernel_sequence_number}`. TTL 60s default; single-use; replay, mutation, expiry, and partial-field forgery must all fail verification (tested bit-flip by bit-flip).

### 10.7 Floor governance (T7)

**Parked in v3.1.** The pocket limit of §1.3 replaces the configured floor, and only the owner can raise it. The profit-sweep advisory survives as a line on the monthly statement.

Raising `floor_micros` applies immediately, from CLI or dashboard. Lowering requires: CLI request → ledgered pending change → 48h cool-off → second CLI confirmation with challenge nonce → alert → demotion to PAPER until the next full reconciliation passes. The dashboard can never lower the floor. **Optional ratchet:** `floor_ratchet_ppm_of_new_profits` (default 500000 = 50%) automatically raises the floor to lock in that fraction of each new equity high-water mark — raising is always allowed, so the ratchet needs no governance delay. **Profit-sweep advisory:** when equity exceeds the high-water mark by `profit_sweep_threshold`, alert the operator to withdraw profits (the system cannot and must not move funds itself), ratcheting the *external* floor up.

### 10.8 Human-ack thresholds

In live modes, orders with `worst_case_cost > require_human_ack_above_micros` (config; may be null in PAPER) are held pending explicit operator acknowledgement via dashboard or CLI, with an expiry after which the approval lapses. Ack events are ledgered.

### 10.9 Promotion gates (defaults; all pre-registered per §13.6)

**Replaced in v3.1 by the steps in §1.3.** The gates below are parked with the rest of the ladder and describe Stop 5.

```text
RESEARCH → PAPER
  ≥ 50 forecasts; adversarial suite green; 14 days no unhandled errors;
  ledger rebuild verified

PAPER → LIVE_MICRO
  ≥ 300 resolved, real-time forecasts; ≥ 100 independent event groups;
  Brier skill vs. executable-price baseline ≥ required margin, with
  cluster-bootstrap CI excluding zero (MANDATORY — no "exploratory" bypass;
  an operator override is possible only via a ledgered acknowledgement that
  caps the system at LIVE_MICRO permanently for that override);
  paper PnL > 0 net of fees, slippage, AND research costs over ≥ 90 days;
  paper max drawdown < threshold; calibration slope within band;
  zero Kernel invariant failures

LIVE_MICRO → LIVE
  ≥ 60 days live-micro; live slippage ≤ configured multiple of paper model;
  live Brier within degradation band; zero reconciliation halts;
  zero invariant violations; explicit operator confirmation
```

### 10.10 Demotion / halt triggers (automatic)

Floor-check failure or computation error; schema anomaly; jurisdiction unknown; balance/position mismatch beyond tolerance; rolling Brier degradation; live-vs-paper slippage divergence; daily-loss breach (pause to next UTC day); drawdown breach (demote one mode); clock skew; stale heartbeat; fee model unavailable; canary drift unacknowledged; token replay attempt; backup failures beyond limit; disk below threshold; manual kill.

### 10.11 Kill switch

Triggers: dashboard button (double-confirm), CLI `windbreak kill`, `KILL` file in the state dir (works with HTTP down), automatic when money or an order moves and nothing in the books explains it, and when the pocket reaches its loss limit. These three (the owner, the pocket's limit, unexplained money) stay until the owner lifts them, restart or not. An outage at the exchange, the network or the AI refuses bets while it lasts and clears by itself. Effect: cancel all open orders, disable approvals, alert. Positions are **held**, not dumped — bounded loss means holding is safe and panic-selling into thin books is not. Re-arm is manual.

### 10.12 Acceptance criteria

Separate process surviving main-pipeline crash; serialized concurrent approvals; property tests over random concurrent intent streams with injected crashes at every reserve/approve/ack edge prove the floor invariant unbreakable; full token-forgery matrix fails; full mode-transition matrix tested; floor cool-off and ratchet flows tested; kill drills pass; **mutation-testing score ≥ 90%** on kernel, accounting, and token packages (§17.6).

---

## 11. Order Gateway

### 11.1 Responsibility

The only component that can submit live orders. It verifies Kernel tokens, owns trade-scope credentials, submits and cancels exchange orders, runs the stale-order sweeper, and records exchange acknowledgements.

### 11.2 Requirements

Verify token signature, intent-hash match, expiry, and single-use before every submission; deterministic client order IDs (hash of intent) for idempotent resubmission; limit orders only, never market orders; reduce-only enforcement for closes (exchange flag if available, local validation regardless); refuse submission when exchange status is paused/unknown; ledger every state transition before the next action; run the adverse-selection sweeper — cancel resting orders on TTL expiry or `cancel_on_move_ticks` breach (§9.7).

### 11.3 Order state machine

```text
INTENT_CREATED → APPROVED → SUBMISSION_REQUESTED → SUBMITTED → ACKED
→ PARTIAL_FILL* → FILLED | CANCEL_REQUESTED → CANCELLED | EXPIRED | REJECTED
→ RECONCILED | DISPUTED | SETTLEMENT_REVERSED
```

### 11.4 Crash recovery

On startup: load ledger state → fetch exchange open orders, positions, fills since checkpoint → reconcile against intents and reservations → halt on unexplained mismatch → only then accept new approvals. The Reconciler also runs continuously (default 60s), auto-healing known benign cases (missed fill notification) and halting otherwise.

### 11.5 Acceptance criteria

Chaos suite: process killed at every state edge, network cut mid-submit, duplicate ACKs, out-of-order fills, missed fills, cancel/fill races — always converging to consistent state with zero duplicate live orders, zero orders without valid tokens, zero net-short positions, and correct reservation release. Sweeper behavior verified against recorded volatile-market fixtures.

---

## 12. Ledger & State

SQLite (WAL) default; Postgres behind the same repository interface. Every event row: `sequence_number, event_type, created_at, component, payload_json, payload_schema_version, prev_hash, event_hash` with `event_hash = hash(sequence_number || event_type || created_at || payload_json || prev_hash)`. Read models (markets, screen_decisions, forecasts, model_votes, citations, quote_snapshots, selector_decisions, order_intents, kernel_reservations, approvals, orders, fills, positions, balances, equity_curve, metrics, alerts, config_versions, mode_history) are rebuildable from events; `windbreak rebuild` equivalence is asserted in CI. Encrypted backups once a day, locked with the public half of the owner's key, which the bot can't open (issue #201); restore drills tested; new bets stop when the disk is nearly full or three days have gone by without a backup. Audit-bundle export redacts secrets and personal identifiers by construction (tested).

---

## 13. Evaluation & Calibration

### 13.1 Three separate tracks (never merged into one vanity number)

```text
forecast quality   — did probabilities beat baselines?
selection quality  — did traded forecasts outperform skipped ones?
execution quality  — did fills match modeled prices, fees, slippage?
```

### 13.2 Baselines

Primary: the **executable market price at the forecast's baseline snapshot** (if we can't beat the crowd's price at the same instant, no edge exists by construction — the dashboard says so bluntly). Secondary: midpoint at forecast time; uniform 0.5; base-rate model where available; previous forecast for the same market.

### 13.3 Selection-bias controls

All eligible forecasts are scored, not only traded ones. Reports separately show: all forecasts; above-threshold; traded; skipped; abstained; excluded-by-category; excluded-by-liquidity. Abstentions are evaluated for whether abstaining was wise (counterfactual scoring against resolution).

### 13.4 Observation windows (precommitted)

Multiple forecasts per market are handled by declared windows: first-per-market, latest-before-close, daily snapshots, trade-triggering. The headline Brier metric names its window; mixing windows in one metric is a test failure.

### 13.5 Statistical machinery

Paired comparisons vs. baseline; bootstrap CIs **clustered by event/correlation group** so related markets don't masquerade as independent observations; Brier, log score, Brier skill score, expected calibration error, calibration slope/intercept, reliability diagrams, sharpness; per-price-bucket calibration and PnL (§9.4); edge-bucket performance; slippage by market/category; research cost per resolved forecast and per profitable trade; cost-adjusted expectancy. A documented power analysis states the minimum detectable Brier skill at N=300 with observed clustering, so nobody mistakes an underpowered pass for proof.

### 13.6 Pre-registration (anti-Goodhart, T15)

**Parked in v3.1**, together with the second SQL computation. The conditions in §1.3 are fixed in this document instead, and a change to them needs the owner's word and a changelog line in §0.

At PAPER entry, the complete gate definition (metrics, windows, thresholds, baselines, clustering scheme) is canonically serialized, hashed, and ledgered. Any change to the gate plan resets the PAPER evaluation clock and re-registers. Gate computations are dual-pathed (SQL + Python) and validated against synthetic known-answer datasets (T12). Unresolved markets can never enter a headline metric (enforced in code, tested).

### 13.7 Acceptance criteria

Metrics match hand-computed synthetic datasets; dual paths agree; clustered bootstrap validated on fixtures with known correlation structure; temporal-integrity rejection tested; pre-registration hash flow tested; weekly report generation tested; "no edge" rendering verified.

---

## 14. Dashboard & Alerts

Binds to `127.0.0.1`, authenticated, no public inbound exposure supported. Displays: mode + ceiling, floor and worst-case equity, available cash, open reservations/orders/positions, reconciliation status, forecast and citation browsers, selector decisions and veto reasons, equity curve vs. floor line, calibration plots, per-bucket reports, cost meter, canary status, alerts, kill button. Allowed mutations: pause, kill, acknowledge alerts, human-ack orders, **raise** floor, download reports/audit bundles. Forbidden: lower floor, change risk limits or mode ceiling, edit trading config, manual trades, edit forecasts, delete ledger events. Alert sinks: ntfy, SMTP, webhook, desktop notification, log-only fallback. Mandatory alerts: mode change, halt/kill, veto, reconciliation mismatch, schema anomaly, floor-change request, daily-loss pause, drawdown demotion, fee model unavailable, jurisdiction unknown, canary drift, profit-sweep advisory, backup failure, disk halt. All of them are recorded. Only one the owner can act on is sent to them, each stop is sent once, and it says what to do (issue #690). An ordinary month sends a reminder on each payday and one statement.

---

## 15. Security

**Secrets:** OS keyring or encrypted `secrets.enc.yaml` (age); startup fails on world-readable secrets, trade keys visible outside the Gateway, withdrawal scope detected, unverifiable scope where self-tests exist, or unset LLM budgets. **Network:** outbound allowlist only (exchange, LLM providers, search provider, alert sinks), except research page reads, which may reach any public site and nothing private (§8.3); no telemetry; no inbound ports beyond the localhost dashboard. **Research sandboxing:** fetched content stored as evidence in a cache path disjoint from config/ledger/secrets/code. **Supply chain:** lockfile verification, `pip-audit`, `mypy --strict`, lint, import-boundary tests, container image scan, reproducible-build notes, minimal-dependency policy.

---

## 16. Configuration (single source of truth; unknown keys fatal; every version ledgered with hash + diff)

```yaml
mode_ceiling: paper

exchange:
  provider: kalshi
  environment: demo                      # demo | production
  product_allowlist: [predictions]
  product_blocklist: [perps, margin]
  require_jurisdiction_eligible: true
  trading_permission: {categories: [], stated_by: "", stated_at: ""}  # what the owner says they may trade

capital:
  floor_micros: 0                        # money outside the pocket is always kept back (§1.3);
                                         # raise this to keep more. Lowering: 48h cool-off
  floor_ratchet_ppm_of_new_profits: 500000   # lock 50% of new high-water profits
  profit_sweep_threshold_micros: 250000000   # advise withdrawal beyond +$250 over HWM
  max_deploy_pct_above_floor_ppm: 500000
  micro_cap_micros: 100000000            # $100 hard cap in LIVE_MICRO

savings:                                 # pretend paydays, on paper only (§1.3)
  first_payday: null                     # a date such as 2027-01-08 turns them on
  payday_every_days: 14
  payday_micros: 100000000
  pretend_pocket_micros: 200000000       # the most ever moved into the pretend pocket

risk:
  min_net_edge_ppm: 30000                # 3 points, net of fees + slippage + research cost
  annualized_hurdle_ppm: 200000          # 20%/yr, compared net of idle_cash_apr
  idle_cash_apr_ppm: 40000               # set from actual exchange cash-interest terms
  kelly_fraction_ppm: 100000             # 0.10 Kelly, before dispersion scaling
  dispersion_zero_ceiling_ppm: 200000    # vote IQR at which effective size reaches 0
  min_open_price_pips: 1000              # no opening buys below 10¢ …
  max_open_price_pips: 9500              # … or above 95¢
  max_participation_ppm: 250000          # ≤25% of resting depth at-or-better
  max_pos_market_pct_ppm: 50000
  max_pos_event_pct_ppm: 150000
  max_pos_bucket_pct_ppm: 150000
  daily_loss_limit_pct_ppm: 20000
  max_drawdown_pct_ppm: 500000
  max_orders_per_hour: 20
  max_notional_per_day_micros: 500000000
  quote_ttl_seconds: 10
  approval_ttl_seconds: 60
  resting_order_ttl_seconds: 900
  cancel_on_move_ticks: 2
  clock_skew_max_seconds: 2
  require_human_ack_above_micros: null   # set in live modes
  extra_checks: []                       # parked checks to turn back on (§10.3)

screener:
  category_blocklist: [sports, crypto_price, celebrity, insider_prone]
  min_volume_24h_micros: 5000000000
  min_depth_contract_centis: 10000
  horizon_days: {min: 2, max: 60}

forecast:
  ensemble:
    - {provider: anthropic, model: "pinned-by-operator"}
    - {provider: openai,    model: "pinned-by-operator"}
  triage_model: {provider: "openai", model: "gpt-6-luna"}
  triage_threshold_ppm: 50000            # full pipeline only if |prior − price| ≥ 5 pts
  shrink_to_market_lambda_ppm: 670000
  budget: {per_forecast_micros: 4660000, per_day_micros: 20000000, per_month_micros: 30000000, max_pages: 20}
  refresh: {every_hours: 24, price_move_pips: 500}   # forecast again after a day, or a 5-point move
  min_verified_citations: 3
  canary: {enabled: true, cadence_days: 7}

evaluation:
  min_resolved_for_calibration: 150
  promotion_min_resolved: 300
  promotion_min_independent_event_groups: 100
  brier_skill_required_ppm: 10000
  bootstrap_confidence: 0.95
  observation_window: latest_before_close

ops:
  state_dir: "~/.local/share/windbreak"
  backup_dir: "~/windbreak-backups"
  min_free_disk_mb: 1000
  cancel_open_orders_on_shutdown: true

alerts:
  sinks: [{type: ntfy, topic: "configured-by-operator"}]
```

### 16.1 Research-budget headroom (normative)

`per_forecast_micros` is **derived, not chosen**. It is exactly what the most expensive *correct* forecast can cost: a first look and every ensemble member each exhausting its retry allowance, and the web research and the counterargument each exhausting their own.

```
per_forecast_micros = first_look_max_cost                     #    60_000
                    + research_max_cost                       # 1_000_000
                    + challenge_max_cost                      #   600_000
                    + ensemble_size × retry.max_cost_micros   # 3 × 1_000_000
                    = 4_660_000
```

**The intended headroom above that worst case is zero**, and that is deliberate in both directions:

- **Lower breaches on a healthy run**, which then fails closed before producing anything. Fail-closed is right for a genuine overrun; a ceiling a correct run cannot help but breach is a broken default.
- **Higher is slack the guard cannot see into.** A ceiling set comfortably above any reachable cost still exists and still ledgers, but can never fire. An unfalsifiable guard is not a weaker guard, it is the absence of one.

Consequences that bind the implementation:

- Costs are real (issue #657): a model call costs its token counts at the published rates, a search costs `research.search_price_micros`, and a replayed run costs nothing. No flat charge stands in for either.
- Each term is defined once, in `windbreak/forecast/budget.py`; `pipeline` and `triage` import them rather than restating them. Tests pin every term and the total as literals, so raising one without re-deriving the ceiling fails the suite.
- `first_look_max_cost` is a true bound, ~2% of what the full pipeline can cost (§8.4): three tries at 20,000 micros each, enforced by the first look's provider. A real first look by the default model costs well under one cent.
- `research_max_cost` limits the research model's tries: three at 300,000 micros each when all fail. An answer that arrives is kept and booked at its real cost, so a model that reads far more than usual can go past this term; the ceiling then judges the forecast's total.
- `ensemble_size × retry.max_cost_micros` is a true bound, not an estimate. `RetryingProvider` checks accrued spend against `max_cost_micros` before every attempt and re-checks the total on success, so a member's booked spend cannot exceed it however the price table is configured. At the default price table the realistic worst case is lower (60,000 + 900,000 + 600,000 + 2,100,000 = 3,660,000); the ceiling is set by the enforced policy bound, because the price table is operator-editable and the bound is not.
- `screener.max_candidates_per_tick` (3) times this ceiling fits inside `per_day_micros`, and a test pins that, so no tick can plan to spend more than a day.
- `per_month_micros` is the bill's limit (§1.3), counted from the ledger so it survives a restart. It stops a forecast that *could* take the calendar month past it, so spending ends a little under the limit.

### 16.2 Values the savings plan needs (v3.1)

The block above is what the code ships today. M9 to M12 move it to these values, each in the issue that changes the behaviour:

| Setting | Today | Savings plan |
|---|---|---|
| Money the bot can't touch | Everything outside the pocket, or `capital.floor_micros` if that's more | Everything outside the pocket |
| Pocket limit (`capital.micro_cap_micros`) | $100 | $0 on paper, then the steps in §1.3 |
| Pretend pocket limit (`savings.pretend_pocket_micros`) | $200 | $200, so paper practises the first real step |
| One bet (`risk.max_pos_market_pct_ppm`) | 5% of the pocket | 5% of the pocket |
| Related bets (`risk.max_pos_bucket_pct_ppm`, `risk.max_pos_event_pct_ppm`) | 15% of the pocket | 15% of the pocket |
| Stop for review (`risk.max_drawdown_pct_ppm`) | 50% of the money moved in | 50% of the money moved in |
| Weight on the price (`forecast.shrink_to_market_lambda_ppm`) | 67% | Fitted to our own results, once 100 markets have settled and the owner accepts the proposal |

---

## 17. Testing Strategy (CI-gating)

### 17.1 Required suites

Unit; property (`hypothesis`); contract (recorded fixtures per adapter endpoint); record/replay integration (exchange fixtures + LLM cassettes — the full pipeline runs offline and deterministically in CI); simulation; chaos; prompt-injection; security-boundary/import-boundary; ledger-rebuild equivalence; fixed-point accounting; reconciliation.

### 17.2 Risk Kernel matrix

Random concurrent intents; partial fills; cancels; expired approvals; crash between reserve/approve and approve/submit; balance mismatch; schema drift; fee-model outage; clock skew; jurisdiction unknown; floor-lowering governance; ratchet; token replay/mutation/expiry; human-ack expiry.

### 17.3 Accounting proofs

No float usage on money/price/probability paths (AST lint + property tests); conservative rounding direction; sub-cent price support; fee and settlement-fee upper bounds; adapter-specific balance semantics; worst-case equity never overstated (metamorphic tests: adding any hypothetical adverse event never *increases* computed worst-case equity).

### 17.4 Paper-fill realism model (normative)

Taker simulation walks the recorded book at recorded depth, pays the live fee schedule, then applies a pessimism haircut (default +25% of modeled fees). Resting simulation fills only when the recorded market **trades through** the limit (a touch is not a fill), approximating queue loss and adverse selection. Participation caps apply in simulation exactly as live. Any change to this model re-registers the gate plan (§13.6).

### 17.5 Adversarial market scenario suite

Synthetic and recorded scenarios: flash moves mid-intent; books that vanish between snapshot and submission; fee-schedule change mid-flight; resolution reversal after settlement; exchange pause mid-order; stale websocket with fresh REST (split-brain data). Each scenario asserts fail-closed behavior and floor preservation.

### 17.6 Coverage & mutation floors

**v3.1:** the coverage floors stand. The mutation-score floor is parked until Stop 5.

85% coverage overall; 100% branch coverage on `riskkernel`, fixed-point accounting, and token verification; **mutation-testing score ≥ 90%** (e.g., mutmut) on those same three packages — branch coverage alone demonstrably passes buggy comparators.

---

## 18. Milestones (map to epics; dependency graph below)

**M0 — Foundations.** Repo scaffold; typed config loader (unknown keys fatal); fixed-point numeric types with AST float-lint; hash-chained ledger + rebuild; structured logging with secret redaction; alert-sink abstraction; docker-compose + systemd skeletons; stub dashboard. *Done:* `windbreak run` idles in RESEARCH with visible heartbeats.

**M1 — Connector + PaperExchange.** Kalshi adapter (current API); fixed-point book parsing; market normalization incl. mutually-exclusive groups and jurisdiction status; fee-model lookup; balance-semantics contract; PaperExchange with the §17.4 fill model; fixtures + fault injection. *Done:* snapshots and screen decisions ledgered on schedule.

**M2 — Forecast Engine.** Research sandbox with structural tool boundary; triage stage; full scaffold; citation verification; pinned ensemble + canary set; cost accounting; LLM cassettes; injection suite. *Done:* ≥ 50 auditable research-only forecasts.

**M3 — Risk Kernel.** Separate process; read-only verification; state machine; floor + reservations; token signing; promotion/demotion; governance flows (cool-off, ratchet); kill paths; property + mutation testing. *Done:* import-boundary test proves no order path can bypass the Kernel. **M3 blocks any code that could reach a real exchange.**

**M4 — Order Gateway + Reconciliation.** Credential-isolated gateway; token verification; order lifecycle; idempotency; reduce-only; stale-order sweeper; crash recovery; continuous reconciler; chaos suite. *Done:* PaperExchange chaos shows zero duplicates, zero tokenless orders, zero invariant breaches.

**M5 — Selector + PAPER mode.** Fee-aware executable edge; price bands; participation caps; dispersion-scaled fractional Kelly; correlation buckets; execution-style policy; always-on RESEARCH→PAPER loop; dashboard positions/equity/floor; weekly reports. *Done:* continuous paper operation.

**M6 — Evaluation & Calibration.** Resolution tracker (incl. reversals); three-track metrics; clustered bootstrap; per-bucket calibration; selection-bias reports; abstention scoring; temporal-integrity enforcement; pre-registration flow; dual-path gate computation. *Done:* PAPER→LIVE_MICRO is *measurable* — whether it is ever *met* depends on the data, not the code.

**M7 — Live-micro hardening.** Production read-only validation; trade-key scope validation; jurisdiction preflight; micro-cap deployment; restore/kill/reconciliation drills on production APIs; live-vs-paper slippage comparison; profit-sweep + ratchet in anger. *Done:* 60-day LIVE_MICRO criteria computable safely.

**M8 — Post-v1 (separate epics).** Polymarket read-only adapter; local-model ensemble member; source-reliability scoring; strategy-driven early exits; dutch-book/coherence arbitrage detector; child-order slicing; human review queue enhancements; formal verification of the accounting core; tax-export improvements.

**M9 to M12 — The savings plan (v3.1).** M9 forecast notebook, M10 paper savings plan, M11 first real money, M12 set it and forget it. Order, dependencies and issue drafts are in [`plan/2026-12-23_BUILD_PLAN.md`](../plan/2026-12-23_BUILD_PLAN.md). *Done:* everything in §1.3 works with $200 in the pocket.

**Dependency order:** M0 → M1 → {M2 ∥ M3} → M4 → M5 → M6, then M9 → M10 → M11 → M12. M3 gates all real-exchange code. What's left of M7 is absorbed into M11, and the short gate in §1.3 replaces M6 as the condition for first money.

---

## 19. Documentation Requirements

`README.md`, `SECURITY.md`, `RUNBOOK.md`, `ARCHITECTURE.md`, `ACCOUNTING.md`, `EVALUATION.md`, `LEGAL_AND_COMPLIANCE.md`, `OPERATOR_WARNINGS.md`.

The README must state plainly: you can lose all of the money and this is not savings; this is not investment advice; most operators should expect *no durable edge* — the inspiring public claims were a paper portfolio and an unaudited anecdote, and documented edges decay; paper failure is a valid success state; live trading is disabled by default; only bounded-loss event contracts are in scope; legal eligibility varies by jurisdiction and product; the truest floor is money never deposited into any exchange.

The RUNBOOK covers: start/stop/pause/kill/re-arm; restore from backup; rotate keys; raise floor; request floor lowering; respond to reconciliation mismatch, canary drift, and schema-anomaly halts; export audit bundle; export tax records.

---

## 20. Open Questions (resolve before the affected milestone)

1. Exact current exchange fee fields, maker/taker treatment, and fee-rounding behavior — pull from the live fee schedule at M1; never hardcode from blog posts. Golden tests against exchange-documented examples.
2. Demo-environment fidelity (order semantics, fees, fractional support) — decides whether PAPER runs against demo or PaperExchange-over-production-read-only data.
3. How jurisdiction/product eligibility is actually exposed by the exchange API, and the fallback when it isn't. **Answered (issue #667):** Kalshi doesn't expose it. The owner states the categories they may trade, and everything else is refused.
4. Actual exchange idle-cash interest terms → `idle_cash_apr_ppm`.
5. Correlation-bucket taxonomy governance: seed list vs. LLM-derived tags, and the human-override workflow. **Answered (issue #669):** the AI picks from the seed list and can't add to it. The owner overrides a market under `correlation.tags`.
6. Whether Risk Kernel and Order Gateway may share a host but never a process (recommended: same host acceptable for v1; document the upgrade path to separate hosts).
7. Canary question-set composition and drift tolerance.
8. Whether promotion gates should require stricter confidence than 95% given the power analysis at N=300 with realistic clustering.

---

## 21. Glossary

**Adverse selection / pick-off:** resting orders fill disproportionately when new information has moved fair value against them. **Brier score:** mean squared error of probabilistic forecasts (lower better). **Brier skill score:** relative improvement over a baseline forecaster. **Clustered bootstrap:** resampling that respects correlation groups so dependent observations aren't treated as independent. **Favorite-longshot bias:** systematic overpricing of low-probability outcomes in betting markets. **Floor:** configured equity level the system must be unable to breach in the worst case. **Fractional Kelly:** sizing at a fixed fraction of the Kelly-optimal stake, trading growth for drawdown control. **Fully collateralized binary:** contract whose maximum loss equals its upfront cost; no margin calls. **Pre-registration:** committing to the exact evaluation plan before seeing outcomes, preventing metric shopping. **Reduce-only:** an order that can only decrease an existing position. **Temporal integrity:** scoring only forecasts made before outcomes were knowable, in real time. **Worst-case equity:** cash plus position value assuming every open position resolves against us.

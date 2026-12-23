# EPIC 11: First real money (Stop 3, milestone M11)

**Status:** draft, not filed. Part of the [build plan](../plan/2026-12-23_BUILD_PLAN.md).

**The user gets:** the same plan, with up to $200 of real money the bot can use. For now the only user is the owner.

**Done when:** real orders work against Kalshi's test environment, every condition for first money is shown as met or not, and the owner has the switch. Turning it on is the owner's act and isn't part of the build.

**Rules for every issue here**

- Test first, then code. `./scripts/check-all.sh` passes and the review says LGTM.
- **No agent turns on real money, opens an account, creates a key or accepts terms.** Those are the owner's.
- Everything is built and tested against Kalshi's test environment and recorded replies.
- Real money stays off by default, and no setting an agent can edit turns it on.

---

### S3-01. Read a Kalshi account

**After:** S2-03 · **Size:** 1 to 2 PRs

**Goal.** Read balances, positions, open orders and fills.

**Why.** All four raise "not implemented" today.

**Where.** `windbreak/connector/kalshi/adapter.py`, `windbreak/connector/kalshi/client.py`

**Done when**
- Recorded replies cover empty, normal, multi-page and malformed answers.
- Amounts stay whole numbers from the reply to the ledger.

### S3-02. Place and cancel one limit order in the test environment

**After:** S3-01 · **Size:** 2 PRs

**Goal.** The order gateway sends a real limit order to Kalshi's test environment and cancels it.

**Where.** `windbreak/connector/kalshi/adapter.py` (`place_order`), `windbreak/order_gateway/gateway.py`

**Done when**
- Market orders can't be expressed.
- Filled, partly filled, refused and timed-out orders each end in a known state.

### S3-03. Learn how Kalshi moves money

**After:** S3-01, S3-02 · **Size:** 1 PR

**Goal.** Prove, in the test environment, how open orders, fees, partial fills, cancels and payouts change the balance.

**Where.** `windbreak/connector/semantics.py`, `windbreak/order_gateway/reconciler.py`

**Done when**
- Every field of the balance contract in SPEC §7.3 has recorded proof.
- Real orders are refused while any field is unknown.

### S3-04. A key that only works in the pocket

**After:** S3-01 · **Size:** 1 to 2 PRs

**Goal.** Use Kalshi's own locks, so the limit holds even if our code is wrong.

**Do**
- Keep the war chest in the main account and the pocket in a numbered subaccount.
- At startup, prove the bot's key is locked to the pocket. Refuse to start with a key that can reach the war chest, move money or withdraw.
- Give the owner a short checklist for creating the key.

**Check first.** Kalshi's [subaccount guide](https://docs.kalshi.com/getting_started/subaccounts) says a key can be restricted to one subaccount, and that such a key can't transfer funds. Subaccounts need the "Advanced" API level, which is [granted on request](https://docs.kalshi.com/api-reference/account/upgrade-account-api-usage-level) after one order placed through the API.

**If that turns out not to work:** only the pocket's money goes to Kalshi, and the rest waits in the owner's bank. The limit is then the deposit itself. Tell the owner before choosing it.

**Done when**
- Tests with an unlocked key, a transfer-capable key and the wrong subaccount all refuse to start.

### S3-05. Two processes, one with the key

**After:** S3-02 · **Size:** 1 to 2 PRs

**Goal.** The part that reads the web can't read the trading key, and the part with the key never reads the web.

**Where.** `windbreak/main.py`, `deploy/`, `windbreak/net/allowlist.py`

**Done when**
- The import rules and a startup check both enforce it.
- Killing either part leaves the other safe, and restarting picks up where it stopped.

### S3-06. Never place the same order twice

**After:** S3-02 · **Size:** 1 to 2 PRs

**Goal.** Stop the program at every point of an order's life, restart it, and end with exactly one order.

**Where.** `windbreak/order_gateway/recovery.py`, `windbreak/order_gateway/wal.py`, `windbreak/order_gateway/client_order_id.py`

**Done when**
- The existing crash tests pass against replies recorded from Kalshi's test environment.

### S3-07. The owner's switch

**After:** S2-14, S3-04 · **Size:** 1 to 2 PRs · **Replaces:** #542

**Goal.** One screen shows each condition for first money with its figure. One typed confirmation opens $200.

**Where.** `windbreak/riskkernel/promotion.py`, `windbreak/riskkernel/evidence.py`, `windbreak/main.py`

**Do**
- Show the warning from SPEC §1.3 above the confirmation.
- Refuse while any condition is unmet, and name it.
- Record what was shown and what was typed.
- Say where money above the pocket limit will wait, and let the owner change it.

**Done when**
- Nothing except the typed confirmation can open real money, and a test tries each other route.
- The switch can be turned off again in one step.

### S3-08. Stops that work on real orders

**After:** S3-02, S2-12 · **Size:** 1 PR

**Goal.** The off switch and the half-pocket stop cancel open orders on Kalshi and place no more.

**Where.** `windbreak/riskkernel/kill.py`, `windbreak/order_gateway/cancel_all.py`

**Done when**
- Both are shown working in the test environment, including while Kalshi is slow.
- Bets already placed are kept until they settle.

### S3-09. Keep paper running beside real

**After:** S3-07 · **Size:** 1 PR

**Goal.** The same decisions run on paper, so real fills can be compared with what paper promised.

**Where.** `windbreak/evaluation/execution_quality.py`, `windbreak/evaluation/live_divergence.py`

**Done when**
- The statement shows both, and the difference in cents per contract.

### S3-10. Before the first dollar: the owner's list

**After:** S3-07 · **Size:** documentation, 1 PR

**Goal.** One page with what only the owner can do.

**Do**
- Confirm it's legal to trade these markets where they live.
- Ask how winnings are taxed.
- Ask Kalshi whether market data may be sent to an AI provider under its Developer Agreement.
- Open the account, create the locked key, and set spending limits with each AI provider.
- Keep an emergency fund somewhere else.

**Done when**
- The switch in S3-07 links to it and asks for each answer.

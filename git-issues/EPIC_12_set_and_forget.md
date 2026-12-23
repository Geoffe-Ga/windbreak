# EPIC 12: Set it and forget it (Stop 4, milestone M12)

**Status:** draft, not filed. Part of the [build plan](../plan/2026-12-23_BUILD_PLAN.md).

**The user gets:** the full story for one household. Send $100 each payday, read a statement once a month, leave it alone.

**Done when:** everything here works with $200 in the pocket and the owner has left it alone for 90 days. Larger pockets are earned afterwards and don't hold up the release.

**Rules for every issue here**

- Test first, then code. `./scripts/check-all.sh` passes and the review says LGTM.
- No agent moves real money, raises a limit or creates a key.
- If something needs a person, the program asks once, in plain words, with one thing to do.

---

### S4-01. Set up in one sitting

**After:** S2-14 · **Size:** 2 PRs

**Goal.** One guided setup that ends with a paper plan running.

**Done when**
- Someone who hasn't seen the code can finish it from the README alone.
- It shows the warning from SPEC §1.3 and asks for a yes before going on.
- Each missing piece is named, with how to get it.

### S4-02. The payday tap

**After:** S3-04 · **Size:** 1 to 2 PRs

**Goal.** A payday reminder that opens Kalshi's deposit page, and automatic recognition once the money arrives.

**Why.** Kalshi's [deposit page](https://help.kalshi.com/en/articles/13823798-bank-deposits) describes only deposits started by hand, so one tap a payday is the least we can promise. A bank deposit can take about five business days.

**Done when**
- A missed payday is noted and nothing else happens.
- A late, larger or smaller deposit is recorded correctly.

### S4-03. Work out whether the next step is earned

**After:** S3-09 · **Size:** 1 to 2 PRs

**Goal.** Compute every condition in the SPEC §1.3 table, each month.

**Where.** `windbreak/evaluation/bootstrap.py`, `windbreak/evaluation/metrics.py`

**Done when**
- Made-up histories with known answers pass and fail where they should, including a lucky streak that must fail.
- The statement shows each condition as met or not, with its figure.

### S4-04. Raise the limit, by the owner's hand

**After:** S4-02, S4-03 · **Size:** 1 to 2 PRs

**Goal.** The owner approves a step on their own device, with their own key, and the money moves from the war chest to the pocket.

**Do**
- Keep this command and its key off the machine the bot runs on.
- Offer the move at the next payday tap, so there's one habit to keep.

**Done when**
- The bot has no code path that can start a transfer.
- An offer that's ignored changes nothing.

### S4-05. Quiet unless it matters

**After:** S2-13 · **Size:** 1 PR

**Goal.** The monthly statement arrives on the phone. Any other message means the owner has something to do.

**Where.** `windbreak/alerts/`

**Done when**
- A simulated ordinary month sends one payday reminder per payday and one statement.
- Each owner stop sends one message that says what happened and what to do.

### S4-06. A nudge to take gains out

**After:** S2-13 · **Size:** 1 PR

**Goal.** When the account is well ahead, the statement suggests moving some of the gain to real savings.

**Where.** `windbreak/riskkernel/governance.py` (profit-sweep advice), `windbreak/reports/`

**Done when**
- It's a suggestion with an amount. The program never moves the money.
- A withdrawal is recognised and the bot carries on.

### S4-07. Survive a broken computer

**After:** S3-06 · **Size:** 1 PR · **Uses:** #201

**Goal.** An encrypted daily backup, and a restore that works on a new machine.

**Done when**
- A restore during open bets ends with books that match Kalshi's.
- The trading key isn't in the backup.

### S4-08. Look after itself

**After:** S2-12 · **Size:** 1 to 2 PRs

**Goal.** Restart after a power cut, and notice early when a key, a disk or an AI model is about to stop working.

**Done when**
- Each case is simulated, and the owner hears before trading stops where that's possible.
- When an AI model is retired, the bot pauses forecasts and proposes a replacement. It doesn't switch by itself.

### S4-09. Records for tax time

**After:** S3-01 · **Size:** 1 PR

**Goal.** A yearly file of every bet, fee, payout and interest payment.

**Done when**
- Totals match the ledger and Kalshi's own records.
- It says it isn't tax advice.

### S4-10. Make the documents match the product

**After:** the behaviour each one describes · **Size:** 2 PRs

**Goal.** `RUNBOOK.md`, `ARCHITECTURE.md`, `ACCOUNTING.md`, `EVALUATION.md`, `SECURITY.md` and `LEGAL_AND_COMPLIANCE.md` describe what now runs, and mark what's parked.

**Done when**
- The documentation tests pass, and no page describes a parked mechanism as active.

### S4-11. Ninety days alone

**After:** everything above · **Size:** 1 PR for the report

**Goal.** The owner sends a deposit each payday, reads the statements and does nothing else.

**Done when**
- 90 days pass with no help beyond payday taps.
- The report covers results before and after the AI bill, every message sent, and what the owner would still change.

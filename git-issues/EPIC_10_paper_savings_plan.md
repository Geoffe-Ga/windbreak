# EPIC 10: Paper savings plan (Stop 2, milestone M10)

**Status:** draft, not filed. Part of the [build plan](../plan/2026-12-23_BUILD_PLAN.md).

**The user gets:** the whole story in pretend money. $100 arrives each payday, the bot bets at real prices, bets pay out and winnings are bet again. One statement a month.

**Done when:** it has run 30 days in a row with no help, including a payday and a payout, with at least 100 forecasts scored.

**Rules for every issue here**

- Test first, then code. `./scripts/check-all.sh` passes and the review says LGTM.
- Pretend money only. Nothing in this epic can reach an exchange with a trading key.
- The money rules in SPEC §1.3 are the source. Don't restate their numbers in code comments or docs: link to them.
- Checks are parked by switching them off, not by deleting them.

---

### S2-01. One payday, one bet, one payout, one statement

**After:** S1-01 · **Size:** 1 to 2 PRs

**Goal.** The thinnest version of the whole story in pretend money, end to end, on recorded prices.

**Where.** `windbreak/scheduler/loop.py`, `windbreak/connector/paper.py`, `windbreak/reports/`

**Done when**
- A test starts with $0, adds $100, places a bet, settles it as a win, bets part of the winnings, and prints a statement whose numbers add up.
- The run never halts.

**Not here.** Real schedules, sizing or wording. Later issues replace each simple piece.

### S2-02. Expect money coming in

**After:** S2-01 · **Size:** 1 PR

**Goal.** Deposits, transfers and interest are normal events in the books.

**Why.** Adding $100 today halts the bot on the next beat, and two beats later the kill switch engages.

**Where.** `windbreak/ledger/events.py`, `windbreak/riskkernel/verification.py` (`LedgerExpectationSource`), `windbreak/scheduler/fill_accounting.py`

**Done when**
- A $100 deposit is recorded and the run continues.
- $100 that nothing explains still stops new bets and says so.

### S2-03. Expect bets to pay out

**After:** S2-02 · **Size:** 1 to 2 PRs

**Goal.** A settled bet closes, pays or doesn't, and frees its money.

**Why.** Paper bets never pay out today, and by the same rule as deposits a payout would halt the bot.

**Where.** `windbreak/connector/paper.py`, `windbreak/riskkernel/verification.py`, `windbreak/evaluation/resolution.py`

**Done when**
- Wins, losses, voided markets and corrected results all leave the books matching.
- Winnings can be bet on the next beat.

### S2-04. Payday every two weeks

**After:** S2-02 · **Size:** 1 PR

**Goal.** A schedule adds $100 to the pretend war chest, and moves money into the pocket up to the current limit.

**Where.** `windbreak/config/schema.py`, `windbreak/scheduler/loop.py`

**Done when**
- A simulated year has 26 paydays and $2,600 paid in.
- Money above the pocket limit stays in the war chest and is shown as waiting.

### S2-05. The pocket replaces the $1,000 floor

**After:** S2-04 · **Size:** 1 to 2 PRs

**Goal.** The bot can use exactly what's in the pocket.

**Why.** The default floor is $1,000 and only money above it can be used, so a $100 account can never bet.

**Where.** `windbreak/riskkernel/floor.py`, `windbreak/riskkernel/checks.py`, `windbreak/selector/sizing.py`, `windbreak/config/schema.py`

**Do**
- Set the floor to everything outside the pocket, so the existing worst-case check enforces the limit.
- Stop new bets when the pocket falls to half of what was moved in.
- Count only money moved in against the limit. Winnings stay in play.

**Done when**
- Property tests show no sequence of bets, wins, losses and paydays uses more than the pocket.
- A $100 pocket can place a bet.

### S2-06. Let the owner say which markets are allowed

**After:** S1-02 · **Size:** 1 PR · **Replaces:** #559

**Goal.** The owner states once, in settings, that they may trade a category where they live. Without that statement nothing is traded.

**Why.** Kalshi publishes no eligibility flag, so every live market is refused today.

**Where.** `windbreak/connector/kalshi/normalize.py`, `windbreak/riskkernel/checks.py`, `windbreak/scheduler/eligibility.py`

**Do**
- Record who stated it and when.
- Also drop the rule that an AI provider needs 150 settled forecasts before a paper bet.

**Done when**
- A stated category can be traded on paper. An unstated one is refused with a clear reason.

**Not here.** Deciding what's legal. That's the owner's question for a professional.

### S2-07. Bet on "no" as well as "yes"

**After:** S2-01 · **Size:** 1 PR

**Goal.** Act when the AI thinks a market is overpriced.

**Where.** `windbreak/selector/__init__.py`, `windbreak/selector/edge.py`, `windbreak/connector/paper.py`

**Done when**
- Mirror-image tests give mirror-image bets, with fees worked out on the right side.
- The bot never holds both sides of one market.

### S2-08. AI labels for related markets

**After:** S2-06 · **Size:** 1 PR

**Goal.** An AI model names what each market depends on, so ten bets on one event count as one risk.

**Why.** Today every market needs a label typed in by hand before it can be bet on.

**Where.** `windbreak/selector/correlation.py`, `windbreak/scheduler/exposure.py`

**Done when**
- Labels are stored with their source, and the owner can override one.
- A market with no label isn't bet on.

### S2-09. Check the price again after thinking

**After:** S1-04 · **Size:** 1 PR · **Replaces:** #560

**Goal.** Fetch a fresh price after the forecast returns, and decide against that.

**Why.** Research takes minutes, and the price limit is ten seconds.

**Where.** `windbreak/scheduler/loop.py`, `windbreak/forecast/records.py`

**Done when**
- A price that moved past the edge while the AI was thinking leads to no bet.
- Forecasting never blocks the heartbeat or the off switch.

### S2-10. Sizes that work at $100

**After:** S2-05, S2-07 · **Size:** 1 to 2 PRs

**Goal.** Sensible whole-contract bets for a small pocket.

**Where.** `windbreak/selector/sizing.py`, `windbreak/config/schema.py`

**Do**
- Apply the 5% and 15% limits from SPEC §1.3.
- Avoid contracts under 10 cents, where buyers have done worst.
- Compare today's sizing rule with the one in [Gu et al., 2026](https://arxiv.org/pdf/2607.06166) on our own recorded forecasts, and report the result.

**Done when**
- Tables at $100, $200, $600 and $1,300 show bet sizes a person would call reasonable.
- No bet is placed whose expected gain is less than its fee.

### S2-11. Trim the checks

**After:** S2-05 · **Size:** 2 PRs

**Goal.** Run the 15 checks behind the eight money rules in SPEC §10.3, and switch the other nine off.

**Where.** `windbreak/riskkernel/checks.py`, `windbreak/riskkernel/process.py`, `windbreak/config/schema.py`

**Done when**
- Startup prints which checks are on and which are parked.
- Each of the eight rules has a test that breaks it and sees the bet refused.
- Turning a parked check back on takes one setting.

### S2-12. Recover without a person

**After:** S2-02, S2-03 · **Size:** 1 to 2 PRs

**Goal.** A dropped connection, a Kalshi pause or an AI outage clears by itself.

**Why.** Today the owner has to restart the program after any halt.

**Where.** `windbreak/riskkernel/modes.py`, `windbreak/riskkernel/kill.py`, `windbreak/connector/resilience.py`

**Do**
- Only three things wait for the owner: the pocket fell to half, the off switch was pressed, or money moved that nothing explains.

**Done when**
- Each kind of outage is simulated, and trading resumes without help once it ends.
- The three owner stops never clear by themselves.

### S2-13. The monthly statement

**After:** S2-04, S1-10 · **Size:** 1 to 2 PRs

**Goal.** One page in plain words that a tired person can read on a phone.

**Where.** `windbreak/reports/` (new `monthly.py`)

**Do**
- Show paid in, in the pocket, waiting, won and lost, and what it would be worth in a savings account.
- Show the result before and after the AI bill.
- Print the warning from SPEC §1.3 at the top, every month, good or bad.
- Say what the bot is waiting for before the next step.

**Done when**
- Its figures match the ledger to the cent.
- A losing month is described as plainly as a winning one.

### S2-14. The 30-day paper run

**After:** everything above, and S1-13 · **Size:** 1 PR for the checklist and report

**Goal.** Run it for real, on live prices with pretend money.

**Needs the owner:** AI keys and a yes to the month's AI bill of up to $30.

**Done when**
- 30 days pass in a row with no help, including a payday and a payout.
- The report answers each condition for first money in SPEC §1.3 with yes or no and the figure behind it.
- Any help restarts the count.

# Build plan: from a forecast notebook to "set it and forget it"

**Date:** 2026-12-23 · **Status:** draft for the owner. No issue has been filed, closed or changed.
**Companions:** [scope document](2026-12-23_SCOPE_SLIDER.md) · [scan-issue list](2026-12-23_SCAN_ISSUE_LIST.md) · [the money rules, SPEC §1.3](../plans/SPEC_v3.md)

## The short version

- **Four stages, 49 issue drafts, about 54 to 72 pull requests.** That's more than the sheet's estimate of 41 to 63, because writing the issues out turned up more work.
- **Real money can open at the end of Stage 3,** with $200 and the owner's own switch. Nothing before that needs an exchange account.
- **You can lose all of it, and it isn't savings.** That warning is part of setup, the switch and every monthly statement.

## The order

| Stage | The user gets | Drafts | Finished when |
|---|---|---|---|
| **1. Forecast notebook** | A weekly note: AI against the market | [14 issues](../git-issues/EPIC_09_forecast_notebook.md) | 30 days alone, 50 forecasts scored |
| **2. Paper savings plan** | Paydays, bets and payouts in pretend money | [14 issues](../git-issues/EPIC_10_paper_savings_plan.md) | 30 days alone, 100 forecasts scored |
| **3. First real money** | The same with $200 the bot can use | [10 issues](../git-issues/EPIC_11_first_real_money.md) | Works in Kalshi's test environment, and the owner has the switch |
| **4. Set it and forget it** | Setup, a payday tap, a monthly statement | [11 issues](../git-issues/EPIC_12_set_and_forget.md) | 90 days alone with $200 in the pocket |

**What can overlap.** Stage 2 can start once S1-01 lands. Stage 3 can be built while the 30-day paper run is going. Stage 4 can be built while the first real bets settle.

**What can't be hurried.** The 30-day paper run, the 90-day hands-off run, and at least six months of real bets before the pocket grows past $200.

**Start here:** S1-01, then S2-01. Each is a thin path that works end to end, and every later issue replaces one simple piece of it.

## How the decisions fit together

**All $100 goes to the bot, and the bot starts with $200 it can use.** At $100 a paycheck, the second payday already reaches $200. So the money needs two places:

- **The war chest** is the main Kalshi account. Every $100 lands here.
- **The pocket** is a numbered subaccount. The bot's key works only there, and can't move money or withdraw.

Winnings stay in the pocket and are bet again.

**Where paycheck money above the limit waits.** In the war chest, in cash, until a later step lets more of it in. Kalshi pays interest on it, listed at [3.65% and variable](https://help.kalshi.com/en/articles/13823847-apy-on-kalshi), a little under the best savings accounts. The cost of this choice is that Kalshi holds all of it. If Kalshi failed or froze the account, the waiting money would be stuck or lost too. The other option is to leave that money in the owner's bank until it's needed. The owner can choose that at the switch (S3-07), and nothing before then depends on it.

**Why trimming the safety code is still safe enough.** The trim relied on a hard limit. Kalshi's [subaccount keys](https://docs.kalshi.com/getting_started/subaccounts) provide one that our own bugs can't cross. S3-04 proves it before any real money, and has a fallback if it doesn't work.

**How the short gate and the later steps divide the work.** The short gate asks whether the bot can run alone for a month without breaking. It can't prove an edge, because 100 forecasts are too few. So it opens only $200. Every raise after that asks for evidence of an edge, and the bar is in [SPEC §1.3](../plans/SPEC_v3.md).

| Step | In the pocket, at most | What it mainly proves |
|---|---|---|
| Paper | $0 real | It runs |
| First money | $200 | It runs with real orders |
| Bigger pocket | $600 | There may be an edge after fees |
| Later steps | Double each time, up to half of everything paid in | The edge is lasting |

**"Set and forget" against "the owner says yes".** Doing nothing is always safe. A step that's ignored stays where it is, and the bot keeps running. Only three things stop it until the owner acts: the pocket falls to half, the off switch, or money that moved with no explanation.

**The $30 AI limit against the pocket.** At the full $30 a month, the bill is $360 a year. A pocket would need about $1,800 earning 20% a year just to cover that. The project carries the bill for now, and every statement shows results before and after it. If the after-bill line never turns positive, that's the answer.

**The $30 limit against the FutureSearch test.** Fifty low-effort forecasts cost about $13 to $150 at [listed prices](https://futuresearch.ai/pricing). That's a separate purchase with its own yes (S1-14).

**What stays on after the trim.** Eight rules, enforced by 15 of the 24 existing checks. The list is in SPEC §10.3.

## What needs the owner's yes, and when

| When | What |
|---|---|
| Now | Merging this plan. Filing the four stages as issues. The [scan-issue list](2026-12-23_SCAN_ISSUE_LIST.md) |
| Stage 1 | AI keys, and spending up to $30 a month |
| End of Stage 1 | Buying the FutureSearch test |
| Stage 3 | Opening the Kalshi account, creating the locked key, and the legal and tax questions |
| End of Stage 3 | Turning on the first $200 |
| After that | Each larger step |

## The other 65 open issues

Proposals only.

| Proposal | Issues |
|---|---|
| **Close when its replacement is filed** | #559 → S2-06, #560 → S2-09, #561 → S1-03, #542 → S3-07 |
| **Replace with the four stage epics** | #455, #562, #183, and the older epics #4, #5, #7, #8, #9 |
| **Keep for the FutureSearch test (S1-14)** | #555, #556, #558, #563, #565, #568, and PRs #566 and #567. The prices in #558 and #562 are out of date |
| **Do with the stage that touches the code** | Stage 1: #101, #136, #205, #207, #261, #267, #272, #273, #304. Stage 2: #137, #206, #208, #238, #277, #280, #327, #457, #518, #598. Stage 3: #150, #276, #279, #433, #541. Stage 4: #201 |
| **Park until Stop 5** | #36, #114, #124, #197, #200, #209, #271, #283, #306, #338 |
| **Tooling, for the environment work** | #109, #121, #142, #210, #219, #295, #337, #410, #478, #532, #549, #554 |

**Before any drain starts,** agents should be limited to the four stages. Otherwise they'll pick up older issues that still carry the "agent-ready" label.

# Scope slider: from a forecast notebook to "set it and forget it"

**Date:** 2026-12-23 · **Code read:** `main` at `3a48bc7` · **Status:** decided by the owner on 2026-12-23
**Companions:** [the decision sheet](2026-12-23_SCOPE_CALLS.html) · [the build plan](2026-12-23_BUILD_PLAN.md) · [the scan-issue list](2026-12-23_SCAN_ISSUE_LIST.md)

## The short version

- **The MVP is Stop 4: set it and forget it, for one household.** It's built through Stops 1 to 3, in order.
- **All $100 of each paycheck goes to the bot.** It can bet with $200 of real money at first, and with more as results earn it. The rest waits in the same Kalshi account, out of its reach.
- **You can lose all of it, and it isn't savings.** Every version of the product has to say so where the user will see it.
- **Today the project is below Stop 1.** It can't place a real order, and with its default settings a $100 account can never place a paper one.
- **The story's promise isn't supported yet.** In the best public trials most AI traders lost real or simulated money. "Nearly bullet proof" is not a claim we can make.

Nothing in this document turns on live trading, spends money, or closes an issue.

## What was decided

| Question | Decision |
|---|---|
| Where the MVP stops | **Stop 4**, set it and forget it |
| How each $100 is split | **All $100 to the bot** |
| What unlocks real money | **A short gate**, then the owner's own switch |
| How much safety machinery | **Trim to the rules that protect money**, park the rest |
| Who does the forecasting | **Our own AI first**, then a comparison with FutureSearch |
| Who carries the AI bill | **The project**, up to $30 a month, shown beside results |
| The open issues | **Close scan findings on parked code**, batch the others |

How these fit together, including what happens to paycheck money the bot can't use yet, is in the [build plan](2026-12-23_BUILD_PLAN.md#how-the-decisions-fit-together). The rules themselves are in [SPEC §1.3](../plans/SPEC_v3.md).

The rest of this document is the evidence the decisions were made on.

## The story we're measuring against

The owner's story, lightly shortened:

> As a strapped for cash, financially naive investor who wants to put away $100 a paycheck into savings that will grow quickly, I want an always-on trading bot on Kalshi that uses AI super forecasting to make informed bets that reasonably consistently beat the market and reinvests its own earnings, so that I can "set it and forget it."

| The story asks for | On `main` today |
|---|---|
| $100 goes in every paycheck | Nothing knows about deposits. A deposit shuts the bot down (see below). |
| Always-on bot on Kalshi | A loop runs, on recorded prices by default. It can watch one live market, typed in by hand. Real orders aren't built. |
| AI super forecasting | One question to each of three models. The research steps around it are templates. |
| Beats the market | Not measured. I found no scored forecast from a live run. |
| Reinvests its earnings | Not possible: paper positions never pay out. |
| Set it and forget it | The owner must label every market, type in every result, and restart the program after any halt. |

## Testing the three worries

### 1. "The plan drifted from the story": right, and it started on day one

The spec never held the story. Its stated goal is to prove "whether an AI-assisted forecasting pipeline has measurable edge", and its success metric is calibration and capital safety, "not profit" (`plans/SPEC_v3.md`, header and §1.1). Neither the code nor the spec has a payday, a paycheck or a savings plan. The spec's only advice on deposits is that "the truest floor is money never deposited".

Four results from running the code on simulated money:

- **A payday kills it.** I added $100 to the balance partway through a run. The next beat halted with "exchange verification mismatch". On the third beat after the deposit, the kill switch engaged by itself. By the same rule, a winning bet's payout would do it too (`riskkernel/verification.py`, `LedgerExpectationSource`).
- **$100 can't bet.** The default floor is $1,000, and only money above it can be used. At $100 and at $1,000 the bet size is zero, forever, however good the forecast.
- **It would still pay for research.** That same $100 account booked $3.00 per forecast, on every beat, for bets it could never place.
- **The research allowance dwarfs the savings.** The default ceiling is $20 a day, about $7,300 a year. The user saves $2,600.

Where the worry goes too far: the README's "Why windbreak" section does carry the story's purpose, and some of the gap is the spec being honest about evidence the story skips over.

### 2. "Too heavy an anti-risk mentality": half right

The caution is misplaced more than it is excessive. Lots of it guards against rare software faults. Some of what would protect this user's money is missing.

| Protects this user's money: keep | Mostly adds machinery at this size: park |
|---|---|
| Fully paid contracts only, no borrowing | Four separate processes passing signed tokens |
| A hard cap on total money and on each bet | 48-hour wait to lower the floor, floor ratchet, profit-sweep advice |
| Limit orders only, stale prices refused | Tamper-evident ledger anchors, five operator drills |
| A key that can't withdraw | Every metric computed twice, once in SQL and once in Python |
| One kill switch that works | Mutation-score gates and weekly drift batteries |
| A ceiling on AI spending | A promotion ladder that nothing in the program calls ([#542](https://github.com/Geoffe-Ga/windbreak/issues/542)) |

**Caution that blocks the product outright.** Even a *paper* bet needs all of these: a market labelled by hand, a venue eligibility flag Kalshi doesn't publish ([#559](https://github.com/Geoffe-Ga/windbreak/issues/559)), and an AI provider already proven on 150 settled forecasts, each settled result typed in by hand.

**Caution that's missing.** The AI bill is allowed to outgrow the savings. And the code trusts the AI over the price three to one (`shrink_to_market_lambda_ppm` is 25%). In the best published test on busy markets, the weights that worked were about one third AI, two thirds price ([AIA Forecaster](https://arxiv.org/html/2511.07678v1)).

Size check: excluding comments and docstrings, about 26,600 lines of code. Forecasting is 4,450 of them. The risk kernel, order gateway, ledger, preflight and drills are about 7,500, and none of it can reach an exchange yet: `KalshiConnector.place_order` and its account reads raise `NotImplementedError`.

### 3. "Features were half built without AI": right about research, wrong about the votes

| Step in the "superforecaster" | What the code does |
|---|---|
| Find the base rate | Returns the market price |
| Break the question down | Puts three fixed phrases in front of the title |
| Research the web | Opens the first result for each phrase, keeps 25 words, and only from sites listed in advance |
| Argue the other side | Writes "counterpoint on …" and records it as "Counterarguments considered" |
| Check related outcomes add up | Always answers "nothing to check" |
| Cheap first look | Sends the model a scrambled ID instead of the question. Nothing calls it yet, so it does no harm today |
| Models vote | **Real AI** when switched on. Recorded replies by default |

Sources: `windbreak/forecast/pipeline.py`, `triage.py`, `providers/base.py`.

The difference from adepthood matters. There, word-matching stood in for AI judgment. Here nothing fakes a probability: with no evidence or no model, the forecast abstains. What's wrong is that five template steps are described as a superforecaster in the README, and one of them writes a claim into the record that isn't true.

One more limit: the bot can only bet **yes**. It has no way to act on "this is overpriced", even though overpriced longshots are the best-documented bias in these markets.

## Can AI beat these markets?

**Sometimes, by some systems, over short periods. Not reliably, and not yet shown at this user's size.**

Evidence against:

- Six leading models each traded **$10,000 of real money** on Kalshi for 57 days in early 2026. All six lost, between **16% and 31%** ([Prediction Arena](https://arxiv.org/abs/2604.07355)). Much of that was weather betting.
- Eight models forecasting without seeing prices were **less accurate than the market, every one**. In simulation, betting against the crowd lost 12 to 17 cents per dollar after fees in two of three test windows; the third was inconclusive ([Krishnan et al., 2026](https://arxiv.org/pdf/2612.19068)). Mostly sports questions.
- On Kalshi through April 2025, the average contract bought at the listed price lost about **31%** of what it cost after fees, and one bought by posting a price lost about 10%. Contracts under 10¢ did worst ([Bürgi, Deng and Whelan](https://www2.gwu.edu/~forcpgm/2026-001.pdf)).

Evidence for:

- AI plus price can beat price alone on busy markets: error 0.106 against 0.111, lower is better ([AIA Forecaster](https://arxiv.org/html/2511.07678v1)).
- A **$200 live account** on Kalshi grew to **$361 in 45 days** ([Gu et al., 2026](https://arxiv.org/pdf/2607.06166), co-written by Kalshi's research arm). The authors warn against reading it as proof: about 65% of the profit was still on paper, three markets made the difference between gain and loss, and the AI was slightly *less* accurate than the market.
- FutureSearch, a forecasting vendor, [publishes its own accounts](https://markets.futuresearch.ai/). As of Aug 11, 2026: Kalshi paper up 49.8% since February, a real Kalshi account up 5.9% since June with no bets settled, Polymarket paper **down 19.6%**. Self-reported, on $100,000.
- Several AI systems now match top human forecasters on public benchmarks ([Forecasting Research Institute, July 2026](https://forecastingresearch.substack.com/p/ai-models-have-likely-reached-parity)). Matching people is a different test from beating a price.

What that suggests building: blend with the price, bet both sides, avoid longshots, prefer markets days or weeks from closing, and test the bet-sizing rule from Gu et al., which did better than the Kelly family windbreak uses. These are ideas to test, not known winners.

### Why "nearly bullet proof" can't be said

Suppose the AI really does have an edge of 5 cents on a 45-cent contract, after fees. That would be excellent. It still loses the whole stake on half its bets.

A simple simulation of 104 independent bets at 5% of a $200 pocket each, AI bill excluded:

| True edge after fees | Chance of ending below $200 | Middle outcome |
|---|---|---|
| None | 63% | $175 |
| 3 cents | 39% | $243 |
| 5 cents | 25% | $304 |
| 3 cents *against* us | 83% | $125 |

It also takes about 400 such bets before a 5-cent edge stands out from luck. These are illustrations of the maths, not predictions.

## The arithmetic for $100 a paycheck

Assumes 26 paychecks, $2,600 a year. All figures are estimates.

**Fees.** Kalshi's taker fee is 7% × price × (1 − price) per contract, up to 1.75¢ ([range](https://kalshi.com/fee-schedule), [formula](https://predictdesks.com/blog/guides/kalshi-fees)). That's 3.5% of a 50¢ stake and 6.3% of a 10¢ stake, before the gap between buying and selling prices.

**Bet against research.** With the floor set to zero, a $100 account, a 5-cent edge and three models that mostly agree, today's rules buy **one contract**: 45¢ staked to earn about 5¢ on average. The research is booked at $3.00 and may cost up to $6.06.

**The hosted forecaster got dearer.** FutureSearch now lists **$0.25 to $3** for a low-effort forecast and $2 to $5 for high ([pricing](https://futuresearch.ai/pricing), Dec 23). Issues #558 and #562 were planned around $0.09 to $0.20 and a target under $0.25.

**What the bot must earn to pay a $10-a-month AI bill:**

| Bot returns, before the AI bill | Pocket needed to break even |
|---|---|
| 10% a year | $1,200 |
| 20% a year | $600 |
| 40% a year | $300 |

**One year of $100 paychecks, by how it's split** (savings at 4.2%, in line with [rates listed Dec 22](https://www.nerdwallet.com/banking/best/high-yield-online-savings-accounts); a $120 AI bill where there's a bot):

| Split | Bot pocket loses it all | Down 30% | Flat | Up 30% |
|---|---|---|---|---|
| $100 saved, no bot | $2,656 | $2,656 | $2,656 | $2,656 |
| $90 saved, $10 bot | $2,271 | $2,453 | $2,531 | $2,609 |
| All $100 to the bot | −$120 | $1,700 | $2,480 | $3,260 |

**At $10 a paycheck, even a great year loses to plain savings, because of the AI bill.** That's the central design problem. It has three possible answers: a bigger pocket (more risk), a shared forecast bill (Stop 5), or treating the AI bill as the project's cost while we find out whether there's an edge. The decision takes the first and the third: all $100 goes to the bot, and the project carries the bill.

## The slider

Build sizes are rough counts of pull requests. The repo merged 223 between July 4 and August 12, so waiting for markets to settle will take longer than building.

### Stop 1. Forecast notebook

- **The user gets:** a weekly note: what the AI thought, what the market thought, who was right. No money, real or pretend.
- **In:** real AI research on live Kalshi markets, automatic results, a score against the price, a hard AI budget.
- **Out:** betting of any kind.
- **Existing code:** *keep* market reading, budgets, injection screening, alerts. *Replace* the template research steps. *Simplify* evaluation to three numbers. *Park* the risk kernel, gateway and drills.
- **Cost:** 8 to 12 PRs. $10 to $30 a month for AI, a few dollars for hosting.
- **What could go wrong with money:** only the AI bill.
- **To move on:** 30 days without help, at least 50 forecasts scored, and a cost per forecast that matches the actual bill.

### Stop 2. Paper savings plan

- **The user gets:** the story, in pretend money. $100 arrives each payday and all of it goes to the bot. Bets are placed at real prices, pay out, and get reinvested. A monthly statement in plain words.
- **In:** paydays, payouts, reinvestment, yes *and* no bets, bets blended with the price, a comparison line for "just saved it".
- **Out:** real orders.
- **Existing code:** *keep* the paper exchange on live prices, fee maths and order sizing structure. *Simplify* 24 pre-trade checks to about eight. *Change* the books so deposits and payouts are expected events. *Remove* the hand-labelling and typed-in results.
- **Cost:** 10 to 14 more PRs. Same running cost.
- **What could go wrong with money:** believing the paper result. Paper fills flatter a bot.
- **To move on:** 30 days including a payday and a payout with no restart. At least 100 forecasts scored. The AI-plus-price blend scores at least as well as the price alone. Then the owner decides.

### Stop 3. Small real pocket

- **The user gets:** the same plan with a little real money. For now "the user" is the owner alone.
- **In:** real Kalshi orders and balances. The bot can use **$200**, with **$10** at most per bet, and trading stops for review if the pocket falls to $100. Paycheck money above that waits in the Kalshi account, where the bot's key can't reach it. One off switch. Paper runs alongside.
- **Out:** anyone else's money, sports, borrowing, raising the cap automatically.
- **Existing code:** *keep* and finish the order gateway (it already avoids duplicate orders after a crash). *Build* the missing Kalshi order and account calls. *Replace* the promotion ladder with an owner's switch. *Park* the four-process split.
- **Cost:** 8 to 12 more PRs. $10 to $30 a month for AI, plus up to $200 that may be lost.
- **What could go wrong with money:** bets can lose the whole $200. A frozen account or a failed exchange could reach the money that's waiting too.
- **To raise the $200:** at least six months and 200 settled bets. Still positive after fees **with the three best wins removed**. The blend beats the price on 300 or more forecasts by more than luck explains.

### Stop 4. Set it and forget it, for one household ← the MVP

- **The user gets:** the full story for one person. Send $100 each payday, get a phone-friendly monthly statement, leave it alone.
- **In:** a limit on the bot's pocket that rises slowly with results, automatic reinvestment, a prompt to move gains into savings, simple setup.
- **Out:** moving money between accounts for the user. Kalshi's [bank-deposit help page](https://help.kalshi.com/en/articles/13823798-bank-deposits) describes only deposits started by hand, so "forget it" may need a payday tap.
- **Existing code:** *keep* everything from Stop 3. *Bring back* the profit-sweep advice and backups.
- **Cost:** 15 to 25 more PRs. Similar running cost.
- **What could go wrong with money:** a good first year followed by a bad one, with a bigger pocket.
- **To move on:** 12 months of results that beat a savings account after every cost, and legal answers in writing.

### Stop 5. Other people can use it

- **The user gets:** the product in the story, for someone who isn't the author.
- **In:** one shared forecast feed, so 100 users might split a $100 monthly bill. Easy install, clear warnings, support.
- **Out:** holding other people's money or trading for them.
- **Existing code:** *bring back* the stronger safety machinery. Other people's money is what justifies it.
- **Cost:** 30 to 50 more PRs, legal advice, ongoing support.
- **What could go wrong with money:** someone short of cash loses savings on our word.
- **Main obstacle:** Kalshi's [Developer Agreement](https://kalshi.com/developer-agreement) limits its API to a member's own trading and bars helping others trade.
- **To move on:** two years of public results, including the losing months.

### Stop 6. The full aspiration

- **The user gets:** a bot that has earned a real share of each paycheck and pays its own way.
- **In:** several exchanges, posting prices as well as taking them, its own calibrated models.
- **Existing code:** most of the original spec comes back, for a reason this time.
- **Cost:** open-ended.
- **What could go wrong with money:** the edge fades as others copy it.
- **Evidence needed:** an edge that has lasted. Nobody has shown one publicly for this kind of user.

## Why build Stops 1 to 3 on the way

- **Each one tests something the next depends on.** Stop 1 shows whether the AI out-forecasts the price. Stop 2 shows whether the bot can run a month alone. Stop 3 shows what real fees, spreads and missed orders do.
- **The limit on the pocket does the protecting.** Kalshi enforces it, so it holds even if our code is wrong.
- **The features don't wait for the money.** Stop 4 is finished when everything in it works with $200. Larger amounts are earned afterwards.

A clear "no edge" at any stop is a cheap answer, and stopping there is a good outcome.

## What happens to the code

| Part | Lines | Proposal |
|---|---|---|
| `forecast` | 4,450 | Rebuild the research steps with real AI. Keep budgets, injection screening, provider seam |
| `evaluation` | 4,044 | Keep scoring. Park the second SQL path, pre-registration and power tooling |
| `riskkernel` | 3,232 | Keep the caps, price freshness and kill switch. Park the rest |
| `connector` | 2,747 | Keep. Add orders, balances and automatic results |
| `scheduler` | 2,401 | Simplify. Add a forecast timetable, since today every beat buys new forecasts |
| `order_gateway` | 1,635 | Keep. Run it beside the money rules, apart from anything that reads the web |
| `ledger` | 1,548 | Keep as is, stop extending |
| `selector` | 944 | Add no-side bets. Test a new sizing rule |
| `alerts`, `dashboard`, `reports` | 1,516 | Keep alerts. Replace the reports with the monthly statement |
| `drills`, `preflight` | 1,053 | Park until Stop 5 |

"Park" means leave in place, unchanged and off the path. Deleting can wait.

## What should happen to the 155 open issues

Proposals only. No issue was changed. The 90 scan findings are listed one by one in the [scan-issue list](2026-12-23_SCAN_ISSUE_LIST.md), and the other 65 are covered in the [build plan](2026-12-23_BUILD_PLAN.md#the-other-65-open-issues).

## Questions for a professional, not answered here

- **Legal where the user lives?** Several states have full or partial blocks, and more are in court ([tracker, Dec 16](https://settlementinsight.com/is-kalshi-legal)). It changes monthly.
- **How are winnings taxed?** The IRS has given no specific guidance. If they count as gambling, only 90% of losses are deductible from 2026 ([summary](https://realize.tax/kalshi/taxes)).
- **May market data go to an AI provider?** The Developer Agreement restricts sharing collected data and using the API for benchmarking. Ask Kalshi.
- **Would offering this to others need registration** as an adviser or similar? Ask before Stop 5.

## How this was checked

- Code claims come from reading and running `main` at `3a48bc7` on simulated money. No exchange account, key or paid service was used.
- Web sources were read on Dec 22 and 23, 2026, through a page-reading tool. Check a figure at its source before quoting it elsewhere.
- Simulations assume independent bets, which flatters the result, since real markets move together.

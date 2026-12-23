# EPIC 09: Forecast notebook (Stop 1, milestone M9)

**Status:** draft, not filed. Part of the [build plan](../plan/2026-12-23_BUILD_PLAN.md).

**The user gets:** a weekly note saying what the AI thought, what the market thought, and who was right. No betting.

**Done when:** it has run 30 days with no help, at least 50 forecasts are scored, and the cost per forecast matches the AI providers' bills.

**Rules for every issue here**

- Test first, then code. `./scripts/check-all.sh` passes and the review says LGTM.
- Real AI or nothing. A step that couldn't run is recorded as not done. Fixed text, keyword rules and the market price never stand in for it (SPEC §8.2).
- Tests use recorded replies. Only the owner supplies keys, and only a run the owner approved spends money.
- The system still runs end to end after every merge.

---

### S1-01. One live market, one real forecast, one line in the notebook

**After:** nothing · **Size:** 1 PR

**Goal.** The thinnest working path: read one live Kalshi market, ask one real AI model, store the forecast, and print a one-line note comparing it with the price.

**Where.** `windbreak/scheduler/loop.py`, `windbreak/scheduler/provider_wiring.py`, `windbreak/reports/`

**Done when**
- A test drives the whole path on recorded replies and finds the note.
- With no AI key, the note says "no forecast: AI unavailable" and shows no number.

**Not here.** Research, several markets, scoring.

### S1-02. Watch many live markets without typing them in

**After:** S1-01 · **Size:** 1 to 2 PRs

**Goal.** Replace the single market named by hand on the command line with an automatic list from Kalshi.

**Where.** `windbreak/connector/kalshi/adapter.py`, `windbreak/screener/`, `windbreak/scheduler/screening.py`

**Do**
- Use the existing filters for volume, depth and category, and keep sports out.
- Prefer markets that settle within 2 to 60 days, so results arrive.
- Look up one market with one request. Issues #618 and #620 describe today's waste.

**Done when**
- Recorded catalog in, stable ordered list out.
- The number of Kalshi requests doesn't grow with the size of the catalog when reading one market.

### S1-03. Send the AI the full question

**After:** S1-01 · **Size:** 1 PR · **Replaces:** #561

**Goal.** Pass Kalshi's complete rules to the model, word for word, including the secondary rules that are dropped today.

**Where.** `windbreak/connector/kalshi/normalize.py`, `windbreak/connector/models.py`, `windbreak/forecast/providers/base.py`

**Done when**
- A fixture with secondary rules shows both texts in the prompt, unedited.
- The event title, the "yes" wording and the closing date are in the prompt too.

### S1-04. Real web research

**After:** S1-03 · **Size:** 2 PRs

**Goal.** An AI model searches the web for the question, reads several sources and returns findings with quotes and links.

**Why.** Today the code opens the first result for three fixed phrases, keeps 25 words, and only from sites listed in advance.

**Where.** `windbreak/forecast/pipeline.py` (`bounded_web_research`), `windbreak/forecast/providers/search_live.py`, `windbreak/forecast/sandbox.py`, `windbreak/forecast/citations.py`

**Do**
- Keep the injection screening and the rule that web text can only affect the probability.
- Check that each quote really appears on its page.
- Allow any public site to be read. Research still has no access to keys, balances or orders.

**Done when**
- Every finding has a checked quote and a link.
- The poisoned-page tests still pass.
- With no usable source, the forecast abstains and says why.

### S1-05. Real base rate and real breakdown

**After:** S1-04 · **Size:** 1 PR

**Goal.** The AI finds how often things like this happen, and splits the question into parts worth researching.

**Why.** Today the base rate is the market price, and the breakdown is three fixed phrases.

**Where.** `windbreak/forecast/pipeline.py` (`decompose_subquestions` and the base-rate stage)

**Done when**
- The stored record shows the base rate, its source and the parts.
- A test fails if the base rate is copied from the price.

### S1-06. Really argue the other side

**After:** S1-04 · **Size:** 1 PR

**Goal.** A model is asked to make the best case against the first answer, and the final votes see it.

**Why.** Today the code writes "counterpoint on …" and records it as counterarguments considered. That record isn't true.

**Where.** `windbreak/forecast/pipeline.py` (`adversarial_counterargument`)

**Done when**
- The fixed text is gone.
- If the step fails, the record says it wasn't done.

### S1-07. Check that related outcomes add up

**After:** S1-02 · **Size:** 1 PR

**Goal.** When only one of several outcomes can happen, forecasts for all of them are compared, and a set that doesn't add up to about 100% is flagged.

**Where.** `windbreak/forecast/coherence.py`, `windbreak/forecast/pipeline.py`

**Done when**
- A set adding up to 140% is flagged and kept out of betting.
- A market with no related outcomes says "not applicable", not "passed".

### S1-08. A cheap first look that can read the question

**After:** S1-03 · **Size:** 1 PR

**Goal.** A low-cost model decides which markets deserve full research.

**Why.** The prompt today holds a scrambled ID instead of the question, and nothing calls it.

**Where.** `windbreak/forecast/triage.py` (`_stage0_prompt`), `windbreak/scheduler/loop.py`

**Done when**
- The prompt holds the question and rules.
- Markets that are skipped are recorded with the first-look number, so we can check later whether skipping was right.

### S1-09. Blend the AI with the price

**After:** S1-01 · **Size:** 1 PR

**Goal.** Record three numbers for every forecast: the AI alone, the price alone, and a blend that starts at one third AI and two thirds price.

**Why.** Today the AI gets three quarters of the weight. In the best published test on busy markets, about one third worked best.

**Where.** `windbreak/forecast/pipeline.py`, `windbreak/forecast/calibration.py`, `windbreak/config/schema.py`

**Done when**
- All three numbers are stored and scored separately.
- The weight can be refitted from our own results once 100 are scored. A refit is a proposal the owner accepts.

### S1-10. Count the real AI bill and stop at $30 a month

**After:** S1-01 · **Size:** 1 to 2 PRs · **Replaces:** #556 for our own engine

**Goal.** Record what each call actually cost, and make no more calls once the month's limit is reached.

**Why.** Today every forecast books a flat $3.00, and the limit is $20 a day.

**Where.** `windbreak/forecast/budget.py`, `windbreak/scheduler/research_spend.py`, `windbreak/config/schema.py`

**Done when**
- Costs come from token counts and published prices.
- The limit survives a restart.
- At the limit, forecasts stop, the note says so, and nothing else breaks.

### S1-11. Forecast on a timetable

**After:** S1-02, S1-10 · **Size:** 1 PR

**Goal.** Forecast each market when it's first picked, then again only on a schedule or a large price move.

**Why.** Nothing spaces forecasts out today, so every beat can buy new ones.

**Where.** `windbreak/scheduler/loop.py`

**Done when**
- A simulated week at five-second beats buys only the scheduled forecasts.
- The month's budget is spread across the month.

### S1-12. Read results from Kalshi

**After:** S1-02 · **Size:** 1 PR

**Goal.** Fetch how each market settled, so nobody types results in.

**Where.** `windbreak/evaluation/ingest.py`, `windbreak/evaluation/resolution.py`, `windbreak/connector/kalshi/adapter.py`

**Done when**
- Settled, still open, voided and corrected markets are each handled from recorded replies.
- A corrected result updates the score.

### S1-13. The weekly note

**After:** S1-09, S1-12 · **Size:** 1 PR

**Goal.** One short page: forecasts scored, the error of the AI, the price and the blend, and the AI bill.

**Where.** `windbreak/reports/weekly.py`, `windbreak/evaluation/metrics.py`

**Done when**
- It fits on a phone screen and uses plain words.
- With too few results it says "too early to tell".

### S1-14. Our AI against FutureSearch

**After:** S1-13, and 100 scored forecasts · **Size:** 1 to 2 PRs · **Uses:** PRs #566 and #567, issues #555, #558, #563, #565, #568

**Goal.** Forecast about 50 of the same questions with both, score them the same way, and recommend one.

**Needs the owner's yes before any purchase.** At listed prices, 50 low-effort forecasts cost about $13 to $150. That may not fit inside the $30 monthly limit, so it's asked for separately with the exact figure.

**Done when**
- Both are scored on the same questions, at the same moment, against the same price.
- The result shows accuracy, cost per forecast, and how sure we can be with 50 questions.

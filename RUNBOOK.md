# windbreak Runbook

Operational instructions for running and observing windbreak. This runbook
grows with the project; today it covers the always-on PAPER loop shipped in
issue #48.

## Writing forecasts in the notebook (issues #648, #649)

`windbreak forecast` picks a few live Kalshi markets, asks one AI model for the
chance each settles "yes", and writes a one-line note on each comparing the
answer with the price. It places no bets and can't: it holds no Kalshi key and
builds no way to send an order.

**It costs money when an AI key is set.** Each market is one web-research
request and two short ones, all to the same model. Expect tens of cents a market
with the default models, up to three markets a run. That is an estimate: nothing
has been bought yet. It counts against the same daily ceiling as the PAPER loop when
both use the same ledger. Nothing stops a second run from asking about the same
markets again, so don't put it on a timer yet (that is issue #658).

```bash
export ANTHROPIC_API_KEY=replace-with-a-real-key
windbreak forecast \
  --ledger-path /path/to/state/ledger.db \
  --report-dir /path/to/state/reports
```

Each note is printed and added to `notebook.md` in the report directory:

```text
Will the Fed cut rates in March? AI 62%, market 55%, blend 57%. Settles March 18, 2027.
```

- **How it picks.** It reads every open market, drops the ones the `screener`
  settings turn away, and takes the busiest of the rest, up to
  `screener.max_candidates_per_tick` (three by default). The filters are the
  category (sports is always blocked), at least $5,000 traded in the last day,
  at least 100 contracts on offer on both sides, and an expected settling date 2
  to 60 days away. A market that states no category is left out.
- **To see the picks for free,** run it with no AI key. Each pick gets a note
  that says `AI unavailable`.
- **To look at one market instead,** add `--ticker KXFED-27MAR`. The filters
  don't apply to a market you name.
- **When nothing passes,** the note says so and no filter is loosened. The
  ledger's `MarketListBuilt` row says how many markets each filter turned away.
- **Either key is enough.** It asks the first model in
  `forecast.vote_ensemble` whose key is exported, and only that one.
- **With no key it says so.** The note reads `No forecast: AI unavailable.` and
  shows no number. The other reasons a note can give are that the AI gave no
  usable answer, that it declined, that no source could be found and checked,
  that its research cost more than one forecast may,
  that today's or this month's AI spending limit is reached, and that the market
  has no price right now.
- **It researches first.** The model searches the web, and each quote it reports
  is looked up on its page. Only the ones that are really there reach the model
  when it's asked for its number. The ledger's `ResearchRecorded` row lists every
  finding with its link and quote, and why any was thrown out.
- **It looks for a base rate while it does.** That is how often things like this
  have happened, from a page that counted them. The same row holds it with its
  link and quote, and the smaller questions the model split this one into. When
  no page counts it, the row says `no_source` and no number takes its place.
- **Then it argues against itself.** The model gives a first answer and makes the
  best case that it is wrong, and it sees that case before it gives the answer
  that counts. The ledger's `CounterargumentRecorded` row holds the first answer
  and the case, or a `failure_code` when the step wasn't done.
- **It reads old results first,** for free. See "Reading results from Kalshi".
- **Only a real answer is stored as a forecast.** A `ForecastCreated` row means
  an AI model answered. Every other run leaves a `ForecastNotMade` row with the
  reason, and no price in it.
- **It always reads the real exchange**, whatever `exchange.environment` says,
  because Kalshi's test site trades at pretend prices. Those reads are public.
- **It always asks a live model**, whatever `forecast.provider_transport.mode`
  says, because a replayed recording isn't a forecast.
- **The market's number is what a "yes" costs to buy** at that moment.
- **The AI never sees the price,** so its number is its own.
- **The blend is what a bet would be judged on.** It starts at about one third AI
  and two thirds price (`forecast.shrink_to_market_lambda_ppm`). The weekly
  report scores the AI, the price and the blend separately. Once 100 markets have
  settled it also proposes the weight that would have done best. Nothing changes
  until you edit that setting.
- **No research is done yet.** The model sees the question and the rules, and
  nothing else. It answers from what it learned in training.
- It exits 1, and writes no note, when the market or the list can't be read or
  the configuration is wrong. The log says why.

To stop all AI spending, including this command's, set the ceiling to zero:

```bash
windbreak set-research-budget --ledger-path <path> --per-day-micros 0 \
  --note "stop AI spending"
```

## Running the PAPER loop

### Prerequisites / config

The PAPER loop is one per-beat hook inside `windbreak run`'s existing RESEARCH
heartbeat loop (`windbreak/main.py`). It activates only when **both** of these
hold, checked by `_paper_activated`:

1. The active configuration's `mode_ceiling` (SPEC S16) permits `PAPER` --
   i.e. `Mode.from_config(config.mode_ceiling) is not Mode.RESEARCH`. The
   built-in default configuration (`windbreak.config.load_default_config`,
   used whenever `--config` is omitted) already ships `mode_ceiling: "paper"`,
   so no custom config is required to satisfy this condition.
2. **All four** of the following `run` flags are supplied together:

   | Flag | Meaning |
   |------|---------|
   | `--paper-books-dir` | Paper-exchange fixture directory (books/markets/fees) loaded via `PaperExchange.from_fixture_dir`. |
   | `--cassette-path` | Recorded LLM cassette file for the offline forecast-replay transport (`ReplayCassette.from_path`). |
   | `--ledger-path` | Path to the PAPER loop's hash-chained SQLite ledger database (a sibling `<name>.wal` file backs its write-ahead log). |
   | `--report-dir` | Directory the weekly report stub is written into. |

   Two more flags, `--paper-live` and `--paper-live-ticker`, are optional and do
   *not* gate activation. Either swaps the fixture books for the venue's live
   ones. See
   [Running against live venue books](#running-against-live-venue-books-issue-343).

If the ceiling forbids PAPER, or even one of the four flags is missing, none
of this is wired: `windbreak run` falls back to its plain RESEARCH heartbeat
(optionally with `--snapshot-fixture-dir` snapshotting, if given) -- **byte
identical to today's behavior**. This "all four flags or nothing" gate is the
tracer invariant: partially-flagged or ceiling-mismatched invocations can
never half-activate PAPER.

**RESEARCH is the safe default.** Omitting the four PAPER flags (or setting
`mode_ceiling: research`) is always a safe, side-effect-free way to run
`windbreak run` -- no ledger is created, no paper exchange is touched.

### Starting the loop

```bash
windbreak run \
  --paper-books-dir tests/fixtures/books/deep_walk \
  --cassette-path /path/to/cassette.json \
  --ledger-path /path/to/state/ledger.db \
  --report-dir /path/to/state/reports \
  --heartbeat-interval 5
```

- `--cassette-path` must point at an existing recorded-cassette JSON file. An
  empty cassette (`{}`) is a valid, offline-safe placeholder as long as the
  forecast pipeline's research stage never actually reaches the LLM transport
  (it abstains first on zero verified citations when no research tools are
  wired) -- see `tests/integration/conftest.py` for the pattern this mirrors.
- `--ledger-path`'s parent directory must exist; the ledger file and its
  `.wal` sibling are created on first use.
- Stop the loop with `Ctrl-C` (SIGINT) or SIGTERM; it shuts down cleanly and
  logs the shutdown reason. `--max-beats N` stops it automatically after `N`
  heartbeats (useful for a bounded smoke run).

### The evidence-starvation warning (issue #485)

Every start folds the **effective** research evidence source into the log, so
you never have to infer it from a configuration file you may not have written:

```
INFO    research evidence source=replay-corpus
INFO    research evidence source=live-search
```

If this deployment composed **no** evidence source at all — no replay corpus and
no live research — there is no fold line. Instead the loop logs, once, at
`WARNING`:

```
DEGRADED: this PAPER loop composed no research evidence source, so every
forecast it makes must abstain on no_verified_citations before a single vote
and it can never emit an order intent -- it will keep beating, and keep
reporting healthy, for as long as it runs. REMEDY: either replay a committed
corpus (set forecast.replay_corpus.mode to 'replay' and
forecast.replay_corpus.corpus_dir to that directory), or configure live research
(set forecast.provider_transport.mode to 'live' and export the AI keys it names).
WHAT THIS DOES NOT CLAIM: it reads the research wiring this process actually composed and
nothing else. Its implication runs one way -- no evidence source means no
intent, ever -- and it proves nothing about a deployment that has one, because
the depth floor, the resolution horizon, the correlation declaration and the
provider track record are judged per tick against the books and this guard reads
none of them.
```

**The shipped default is that configuration**, deliberately, so a bare
`docker compose up` warns on every start until you select an evidence source.
That is the honest reading of the shipped default: it is the offline loop that
cannot trade.

**It warns; it does not refuse.** Three reasons, and they are load-bearing
rather than stylistic:

- Fail closed on the **capability**, never on the process. A starved loop is
  already failing closed on the capability — it emits no intent. Refusing to
  start would additionally cost you the kill file, the ledger, and the
  verification cycle. A deployment that cannot produce evidence is not the same
  as one that cannot be stopped.
- The default composition must keep starting. Turning `docker compose up` into
  a hard failure would be a regression, not a fix.
- Configuration **contradictions** do still refuse — an unknown
  `forecast.replay_corpus.mode`, a `replay` mode naming no directory, a corpus
  selected alongside the live transport, a live mode with no live seam. An
  evidence-starved deployment has contradicted nothing; it has configured less
  than it needed, and the two must not read alike.

**What it cannot detect.** It is a deliberately partial guard. It proves the
implication in one direction only. A deployment that *has* an evidence source
can still abstain or screen out on every tick forever, and this check will say
nothing, because the depth floor, the resolution horizon, the correlation
label (see "Labelling what each market depends on") and the provider track record
are judged per tick against the books rather than at startup. An **injected**
research bundle (a test seam; not reachable from `windbreak run`) folds as
`source=injected` and is never warned about — the guard does not know what a
caller's own tools find.

### Running against live venue books (issue #343)

Adding one optional flag points the loop at the exchange's **real,
current order books** while every fill, position, and balance stays simulated
-- real prices in, paper money out:

```bash
windbreak run \
  --paper-books-dir tests/fixtures/books/deep_walk \
  --paper-live \
  --cassette-path /path/to/cassette.json \
  --ledger-path /path/to/state/ledger.db \
  --report-dir /path/to/state/reports
```

- **It finds its own markets.** `--paper-live` picks the busiest markets that pass
  the filters, the same ones `windbreak forecast` would pick, up to
  `screener.max_candidates_per_tick` (three). It picks again every day, and within
  the hour when one of them closes or stops passing. The ledger's
  `MarketListBuilt` row says how many markets were looked through, how many each
  filter turned away, and which were picked.
- **Or name one.** `--paper-live-ticker KXFED-27MAR` trades that market and no
  other. The filters still apply. Give one flag or the other, not both. With
  neither, the loop replays `--paper-books-dir`'s recorded books.
- **An open bet is followed until it pays out,** whether or not its market is
  still on the list, and a restart picks up every one. Bets are never sold early.
- **More markets don't cost more.** The AI's daily and monthly limits cover all of
  them together. A forecast the day has no money left for waits, and a
  `ForecastPutOff` row says so.
- **Each beat looks at one market,** and they take turns. Kalshi is asked about
  once a second, and a price older than `risk.quote_ttl_seconds` isn't bet on.
  Markets of which only one can happen take their turn together.
- **The list is read beside the loop.** The first one can take a few minutes, and
  the beats before it's in look at no market. If a later one can't be read, the
  log says so, the bot goes on with the list it has, and it tries again in an hour.
- **`--paper-books-dir` is still required**, but in live mode only its
  *account* fixtures (`balances.json`, `balance_semantics.json`) are read.
  Paper money has to start somewhere; the market data comes from the venue.
- **No credentials, and no order can leave.** The venue is reached through a
  read-only market-data view built by
  `windbreak.connector.live.build_kalshi_market_data`: Kalshi's market-data
  routes are public, so no API key is configured or held, and the object the
  loop holds has no `place_order` method at all (SPEC S1.1 invariant 3).
- **Egress is still gated.** The venue base URL is resolved from
  `exchange.environment` (`demo` | `production`) and screened against the
  deployment's own outbound allowlist before any session is created (SPEC
  S15). An unrecognized environment, or a Kalshi host the config's allowlist
  does not admit, refuses at startup rather than dialing.
- **Stale data still vetoes.** A live book carries the venue's own
  observation instant, passed through untouched -- unlike the fixture path,
  which re-dates a recording to the run's clock (issue #369). That is
  deliberate: it is what leaves `quote_freshness` and the clock-skew check
  able to actually veto.
- **Every consumer shares one exchange.** The gateway (submitter, status
  source, reconciliation source), the `Reconciler`, and the read-only
  verification view all hold the *same* live-book session object, so the loop
  can never reason about one venue and fill against another.

### Saying which markets you may trade (issue #667)

Kalshi doesn't say who may trade a market, so you do, once. Until then the loop
still forecasts on live markets and refuses every bet:

```yaml
exchange:
  trading_permission:
    categories: [Economics, Climate and Weather]
    stated_by: owner
    stated_at: "2027-01-01T09:00:00-08:00"
```

- **It is your statement, not legal advice.** The program can't tell whether you
  may trade where you live. Ask a professional if you aren't sure.
- **Use Kalshi's own category names.** Capitals and outer spaces don't matter.
  A category you leave out is refused, and the ledger's `IntentVetoed` row says
  `the owner hasn't stated they may trade this market's category`.
- **Who and when are required.** With either missing, the loop won't start.
  Both go on the ledger with the rest of the settings and can't be removed, so a
  label like `owner` is enough.
- **At startup** the log says what you've stated, or warns that nothing is.
- **Sports stay blocked** by the `screener` settings either way.

### Running against live forecast providers (issue #344)

By default the loop's forecast vote stage replays a **recorded LLM cassette**:
`forecast.provider_transport.mode` is `cassette`, so a deployment that says
nothing about providers -- and CI, which builds the default configuration --
never acquires a network dependency. Going live is an explicit written act:

```yaml
forecast:
  provider_transport:
    mode: live                    # default: cassette
    request_timeout_seconds: 120
    anthropic_api_key_env: ANTHROPIC_API_KEY
    openai_api_key_env: OPENAI_API_KEY
    futuresearch_api_key_env: FUTURESEARCH_API_KEY   # read only if a vote uses it
    retry:
      max_attempts: 3
      total_deadline_ms: 120000
      backoff_base_ms: 1000
      max_cost_micros: 1000000
    prices:
      - {provider: openai, price_micros: 200000}
      - {provider: anthropic, price_micros: 300000}
    unknown_provider_price_micros: 1000000
```

Live, every market gets a **first look** before any full forecast is bought
(SPEC S8.4). One cheap model reads the question and the rules and gives its own
number, without seeing the price. If that number is within five points of the
price, the market is skipped:

```yaml
forecast:
  triage_model: {provider: openai, model: gpt-6-luna}   # the default
  triage_threshold_ppm: 50000                           # five points
```

- Every first look is a `FirstLookRecorded` row in the ledger: the number, the
  price, the cost, and whether the market was `researched`, `skipped` or
  `failed`. Skipped markets keep their number, so you can check later whether
  skipping was right.
- A first look that **fails** makes no forecast. The log says `no first look at
  <ticker>, so no forecast`. If you see it on every market, check the key and the
  model name.
- The model's provider needs its key exported too, even if no vote uses that
  provider. To run on one vendor's key, name that vendor's model here as well.
- If you list your own `token_prices`, include this model. A model with no price
  is booked at two cents a look.

#### Asking FutureSearch instead (issue #555)

FutureSearch is a paid service that researches a question itself and answers with a
probability. It can take the votes' place, so you can compare the two:

```yaml
forecast:
  vote_ensemble:
    - {provider: futuresearch, model_version: low, training_cutoff: server-managed}
```

- **`model_version` is the effort to buy**, `low` or `high`. It lists $0.25 to $3
  for a low-effort forecast and $2 to $5 for a high one. Anything else refuses to
  start.
- **`high` needs a higher limit.** One could cost more than
  `budget.per_forecast_micros` allows, so the bot refuses to start until you raise
  it to at least `5060000`.
- **It says what it charged**, and that is what counts against your limits. If its
  bill can't be read, the top of that range counts instead.
- **A forecast takes 3 to 10 minutes.** The bot carries on meanwhile, and gives up
  after 20.
- **Its forecasts can't back a real-money bet.** windbreak hasn't checked its
  sources. They are scored like any other.
- The first look still comes first, so the `triage_model`'s key is needed too.
- Named beside AI votes, it is one vote among them, and the run researches as usual.

#### Changing an AI model (issue #693)

A model's name can stand in four places under `forecast`. Change it in each one that
has the old name, then start the bot again:

- `vote_ensemble`, as `model_version`.
- `triage_model` and `research.model`, as `model`.
- `provider_transport.token_prices`, with the new model's own prices. A model with
  no price is booked at a high one, which uses up the month's budget early.

Forecasts made with the old model stay in the record under its name.

#### Starting

Export the keys the config *names* and start the loop as usual:

```bash
export ANTHROPIC_API_KEY=replace-with-a-real-key
export OPENAI_API_KEY=replace-with-a-real-key
windbreak run --paper-books-dir ... --cassette-path ... --ledger-path ... \
  --report-dir ...
```

- **Configuration names variables; it never holds keys.** Every config leaf is
  flattened verbatim into the hash-chained `ConfigLoaded` ledger event and into
  `config_versions.json`, neither of which can be redacted afterwards. So
  `*_api_key_env` carries the *name* of an environment variable, and only
  `windbreak.main` ever reads its value -- the same rule the alert sinks already
  follow.
- **A missing key refuses to start**, naming the variable and never any value.
- **Each provider gets its own transport, credential, and single-host
  allowlist.** One shared transport would send the first provider's key to the
  second provider's endpoint on the very first vote.
- **Egress is still gated twice.** Each provider endpoint is screened against
  the deployment's own outbound allowlist *before any session exists* (SPEC
  S15); a provider host only reaches that allowlist by being named in
  `forecast.vote_ensemble`, `forecast.triage_model` or `forecast.research.model`.
  The transport is then additionally pinned to that one host. Redirects are refused, so an on-path responder cannot steer a dial
  elsewhere.
- **A half-configuration refuses to start**, in either direction -- live mode
  with no live seam, or a live seam without live mode. Silently replaying a
  recording for an operator who asked for novel forecasts would hand them a
  paper tape they believed was the market. An unrecognized `mode` refuses too.
- **An AI model does the web research (issue #651).** It is given the question
  and its vendor's own web search, and hands back quotes with their links. Each
  page is then read and each quote looked up on it, and only the quotes that are
  there reach the votes:

  ```yaml
  forecast:
    research:
      model: {provider: anthropic, model: claude-sonnet-5-6}   # the default
      model_timeout_seconds: 300
      search_price_micros: 10000
  ```

  - No search account is needed, only that model's own AI key. To run on one
    vendor's key, name that vendor's model here as well.
  - A `ResearchRecorded` row in the ledger lists every finding, its link and
    quote, and what became of it: `checked`, or why not (`quote_not_found`,
    `unreachable`, `repeated`, `quote_length`, `site_not_allowed`, `page_limit`,
    `publication_date_invalid`, `rejected`). It also holds the question's `parts`
    and the `base_rate`, marked the same way, or `no_source` when no page counts
    how often this happens. Read the base rate against its quote now and then:
    the quote is known to be on the page, but nothing checks the model's sum.
  - When no quote survives, the forecast abstains before any vote is bought.
    `research_failed` means the model gave no readable answer, so check the key
    and the model name. `no_sources_found` and `no_quote_checked` are about the
    question.
  - `research.search_endpoint_url` and `research.search_api_key_env` are no
    longer read by a run. Only the recorder in
    `scripts/record_research_cassettes.py` uses them.
  - The same model then argues against its own first answer, and the votes see
    the case. A `CounterargumentRecorded` row holds it, or says why it wasn't
    made. The votes go ahead either way.
  - **Not tried live yet.** It was built from both vendors' published API
    references and made-up replies in that shape.

  Working research clears **one** of the six barriers issue #481 mapped between
  an activated PAPER loop and a single order intent, so don't read it as a
  working deployment. The end-to-end
  composition that does reach an intent is the offline one in "Demonstrating
  the whole stack offline (the replay corpus)" (issue #510); it clears the
  remaining barriers with committed books, a declared correlation bucket and a
  committed track-record artifact, and the flat-charge barrier was closed by
  issue #483. A loop that clears *none* of them says so at startup — see "The
  evidence-starvation warning" — but only for this one barrier, and it makes no
  claim about the other five. `tests/scheduler/test_paper_intent_barriers.py`
  drives the real tick over the real shipped composition and pins each barrier
  with the exact values it records.
- **Research reads any public site, and only public ones.** Leave
  `research.allowed_research_hosts` empty for that, or name hosts to read only
  those. (Empty used to mean no site at all.) Every page read, and every
  redirect it follows, must lead to a public address on a
  standard port; it carries no key or cookie, never goes through a proxy, and is
  held to `research.fetch_max_bytes` and `research.fetch_timeout_seconds`.
  Kalshi's own site is never read, because its pages show the price.
- **Every live vote is retried and priced.** `RetryingProvider` bounds attempts,
  the total deadline, backoff, and spend from the `retry` block above. No
  request waits past `retry.total_deadline_ms`, retries included; web research
  gets `research.model_timeout_seconds` when that is longer. A failed attempt
  whose cost can't be known is charged against the `prices` table. The cassette path is
  deliberately *not* wrapped: billing a list price for a replayed call would
  corrupt the cost accounting the table exists to keep honest.
- **Budget headroom.** `forecast.budget.per_forecast_micros` defaults to
  `4660000` -- the Stage-0 triage prior (`60000`) plus the web research's limit
  (`1000000`) plus the counterargument's (`600000`) plus the default three-member ensemble's worst case, which
  `retry.max_cost_micros` bounds at `1000000` per member. That is the exact cost
  of the most expensive *correct* run, with zero headroom above it by design
  (SPEC §16.1). Raising `max_cost_micros` or the ensemble size without raising
  this ceiling will make ticks halt fail-closed on budget and produce no
  forecast at all.

### Sizing the research fetch cache (issue #453)

Every live fetch writes its payload to an on-disk archive under
`<ledger directory>/research-cache`, one `<sha256-of-url>.txt` file per URL.
Before this bound existed the archive had no size cap, no age bound, no entry
limit and no sweep: it grew for the life of the run.

**That matters because of where it lives.** In the shipped
`deploy/docker-compose.yml`, `--ledger-path
/var/lib/windbreak/ledger/windbreak.db` puts the cache on the **same named
`ledger` volume** as the hash-chained ledger, which `riskkernel` and
`order-gateway` also mount. When that volume fills, the next ledger append
raises and takes the daemon down (issue #443) -- so an unbounded cache was a
slow path to losing the loop, with the audit trail as collateral damage.

**The bound.** `forecast.research.cache_max_bytes` is a ceiling on the
**total bytes** the cache's own entries may hold, defaulting to `268435456`
(256 MiB). After each write the cache deletes its **oldest entries first**
until the total is at or below the ceiling.

```yaml
forecast:
  research:
    # Total bytes the on-disk research archive may hold. Oldest entries are
    # evicted first once the total would exceed it.
    cache_max_bytes: 67108864   # 64 MiB
```

- **What to set it to.** Budget the `ledger` volume first -- the ledger is
  append-only and never evicts, so it must be able to grow for the whole
  retention window -- then give the cache a slice of what is left. A useful
  rule: no more than a quarter of the volume, and never less than
  `forecast.research.fetch_max_bytes` (2 MB by default), since a single
  payload larger than the whole cap can never be held.
- **It must be positive.** `0` or a negative value is refused at composition
  with `forecast.research.cache_max_bytes must be a positive byte count, got
  <N>`, the same way an unrecognized `provider_transport.mode` is refused: an
  operator error in configuration is reported, never reinterpreted.
- **Eviction cannot change a forecast.** Nothing reads the cache back. A fetch
  calls its transport on every call and archives the result *afterwards*, so
  the cache is an archive of what was fetched, not a hit/miss cache in front
  of the network. An evicted entry therefore costs **no re-fetch, no charge
  against the daily research ceiling, and no abstention** -- only the archived
  copy of a page. It is still announced rather than silent:

  ```
  research cache evicted 12 entries (4291719 bytes) to hold its 67108864-byte cap
  ```

  Two warnings are worth alerting on. The first means a single payload is
  bigger than the whole cap, so the cap cannot be honoured -- raise
  `cache_max_bytes` or lower `fetch_max_bytes`:

  ```
  research cache holds <N> bytes against its <M>-byte cap after evicting every
  removable entry; raise forecast.research.cache_max_bytes or shrink
  forecast.research.fetch_max_bytes
  ```

  The second means the cache directory has become unreadable or unwritable, so
  the archive is unbounded again until you fix the volume. **The loop keeps
  beating** -- a loop that cannot start cannot honour a kill file -- and the
  fetch itself is unaffected:

  ```
  research cache eviction failed (PermissionError); the cache stays unbounded
  until its directory is readable and writable
  ```

  A `research cache write failed (...)` warning is the same story one step
  earlier: the fetch succeeded and its payload was simply not archived. Before
  issue #453, that write failure propagated into `verify_citation` and
  `bounded_web_research`, both of which catch `OSError` and treat it as an
  unreachable source -- so a **full volume silently turned every forecast into
  an abstention**, indistinguishable from every source being dead. It no
  longer does, and it now says so.
- **Deleting the cache by hand is safe** while the loop is stopped: nothing
  reads it. The sweep itself will only ever delete a file directly under the
  cache root whose name is exactly a sha256 hex digest plus `.txt` and which
  still resolves inside that root, so foreign files, subdirectories and
  symlinks pointing outside the root are left untouched even if the cache is
  pointed at the wrong directory.
- **Why the cache still shares the ledger volume.** Moving it to a separate,
  disposable volume would decouple research growth from audit-trail durability
  outright, and that is the better end state. It is not done here because the
  cache root is derived from the ledger path in
  `windbreak/scheduler/loop.py` (`ledger_path.parent.joinpath(
  "research-cache")`), which is outside this change's scope, and moving it also
  requires a new compose volume and a matching mount in every systemd unit.
  With the byte cap in place the co-location is bounded and safe to reason
  about: the cache's worst-case footprint on the shared volume is exactly
  `cache_max_bytes`.

### Reading the savings plan's statement (issue #662)

`windbreak statement` adds up the ledger and prints where the money that was
paid in is now. It only reads.

```bash
windbreak statement --ledger-path /path/to/state/ledger.db
```

```text
Savings plan statement (pretend money)
Paid in: $100.00
Waiting in the war chest: $0.00
Interest: $0.00
Spent on bets, fees included: $5.08
Paid out by 1 bet that settled: $40.00
Cash now: $134.92
In 1 bet still open, at cost: $2.94
Total: $137.86
You can lose all of this money. This is not savings. Most AI traders tested in public have lost money.
```

- **Paydays come from `savings.first_payday`** (see below), and payouts on live
  prices follow the exchange's own results. A recording can bring its own: a
  books folder may carry an `account_history.json` naming the money that moved
  and how each market settled. `tests/fixtures/books/savings_story` is a
  complete example.
- **"Paid in" is deposits less transfers out.** Interest is on its own line,
  because it's a gain.
- **With no money moved on the ledger** it says that nothing has been paid in.
- It exits 1 when there's no ledger at that path.

#### Pretend paydays (issue #665)

Set one date and the paper run is paid every two weeks from then on:

```yaml
savings:
  first_payday: 2027-01-08
```

Each paycheck lands in the pretend war chest. What the limit allows moves into
the pocket, which is the paper account the bot bets from, and the rest shows on
the statement as waiting. Only money moved in counts against the limit, so
winnings can be bet again and a loss isn't topped up. An account that opens with
money has that much less room.

- A payday comes at the start of its day in UTC. One missed while the program
  was off arrives on the next beat, and so does any since `first_payday`, so
  give the next payday and not an old one.
- `payday_micros`, `payday_every_days` and `pretend_pocket_micros` change the
  amount, the spacing and the limit. SPEC §1.3 has the rules behind them.
- The war chest is kept on the ledger as `WarChestAccounted` rows, so a restart
  repeats nothing.

#### What the bot may bet with (issue #666)

The bot can use what's in the pocket: the money moved in, up to
`savings.pretend_pocket_micros`, and whatever betting made of it. Money past the
limit, such as an account opened with more, is kept back on every beat, and
`floor_micros` on each `EquitySampled` row says how much.

`capital.floor_micros` ships at `0`. Raise it to keep back more than that. It
can't be used to keep back less.

#### When the pocket has lost too much (issue #666)

Once the pocket has lost `risk.max_drawdown_pct_ppm` of the money moved into it,
the bot stops. SPEC §1.3 has the rule. Winnings don't move the line, so losing
those again doesn't stop it. Each open bet counts at what it cost until it ends.

The stop is the off switch, engaged with trigger `POCKET_STOP`. You get one
alert, open bets are kept, no forecasts are bought, and restarting the program
doesn't lift it.

To carry on, type the phrase and restart, as in "Re-arming, and why it needs a
restart" below. From then on losses are counted from what was left, plus
anything moved in since, and a `PocketRestarted` row records both. So a pocket
restarted at $90 stops again at $45. The lost money isn't put back.

#### How big the bets are (issue #671)

[BET_SIZES.md](BET_SIZES.md) has tables at $100, $200, $600 and $1,300. The
limits are shares of the pocket, counting each open bet at what it cost, and the
fee has to fit inside them.

#### Betting against a market (issue #668)

When the AI thinks a market is overpriced, the bot buys NO. In
`selector_decisions.json` those decisions start with `side:no`, and every figure
after it is for NO: at a YES bid of 80 cents, NO costs 20.

It never holds both sides of one market. If the AI changes its mind, the bet
stands until the market settles and the decision ends with
`fail:one_side_only: holding=yes wanted=no`.

#### Restarting the program (issue #673)

The paper account is only in memory, so a restart rebuilds it from the ledger:
every bet, payday and payout, at the price and fee each one had. Give it the same
`--ledger-path` and the run carries on where it stopped.

- An order that was still waiting is cancelled, and a `RestingOrderCancelled` row
  frees the money it held.
- The first beat checks the rebuilt account against the books like any other.
- A ledger from before bets kept their price is refused at startup. Start again
  with a new ledger file.

#### Money coming and going (issue #663)

Deposits, transfers out and interest are booked as `CashMovementAccounted`, and
the run carries on. They are never a gain or a loss: the daily loss limit compares
equity less the money paid in, which each `EquitySampled` row now carries as
`paid_in_micros`. A row from before this change has no such field and reads as
nothing paid in.

Money that no entry explains still stops new bets. The alert says how much, in
dollars, such as "The account has $7.00 less than the books explain. No new
bets until it's sorted out."

#### How a bet can end (issue #664)

Each ending is booked as a `SettlementAccounted`, and the next beat can bet the
money.

| Ending | What it pays |
|---|---|
| Won | A dollar a contract, less any settlement fee |
| Lost | Nothing |
| Voided | The part of the dollar the exchange gives each side |
| Corrected | The difference from what was paid before, which can be negative |

An order still waiting when its market settles is cancelled. The entry names it
in `released_order_ids`, the money it held back is free again, and the order
gateway records it as expired. An order that vanishes with no fill and no
settlement naming it still stops the run.

On live prices, every beat asks the exchange how the run's markets ended. The
read is public and free. Markets that have already settled are asked about
again, because that is the only way to hear about a correction. A voided market
is paid once the exchange says how it splits the dollar.

In a recording, a voided market is
`{"ticker": "...", "result": "void", "yes_pays": 4700, "at": "..."}`, where
`yes_pays` is in pips of the dollar. A second result for the same market is a
correction.

### The monthly statement (issue #674)

One page for a phone, for the last month that has ended:

```bash
windbreak monthly-statement --ledger-path /path/to/state/ledger.db
```

`--month 2027-01` prints another month, and `--config` names the settings file the
run uses. It opens with the warning from SPEC §1.3, then says how the month went
after the AI bill, where the money is, and what was won and lost.

- **A bet counts in the month it finished.** One that is still open is shown at
  what it cost. A corrected result counts in the month the correction came.
- **The savings account** is a comparison: the same money, paid in on the same
  days, at the rate in `risk.idle_cash_apr_ppm`.
- **What is still needed** lists the conditions in SPEC §1.3 that aren't met, as
  things stand today. The 30 days with no help are always on it until the program
  can count them (issue #675).
- **When the account is well ahead** it suggests an amount to move to real savings:
  `capital.floor_ratchet_ppm_of_new_profits` of the gain, once the gain reaches
  `capital.profit_sweep_threshold_micros`. Only you can move it. Once you have, the
  books see the transfer, the run carries on, and the suggestion goes away.
- Each amount is rounded once, to the cent and against you, so adding up the
  rounded ones by hand can come out a cent apart.

`windbreak statement` still prints the sums for this moment, without a month.

### Records for tax time (issue #694)

`windbreak tax-records` writes one year of bets, fees, payouts and interest to a
`.csv` file that any spreadsheet opens:

```bash
windbreak tax-records --ledger-path /path/to/state/ledger.db \
    --year 2026 --output 2026.csv
```

The totals are at the top and one row for each thing that happened is below.
Amounts are exact, so the rows add up to the ledger. Money you paid in or took out
isn't a gain or a loss, so it isn't in the file. Dates are in UTC. A file that is
already there is never written over.

**It is not tax advice**, and the file says so. It also says when its figures
weren't compared with the exchange's own records. Today that is always: the money is
pretend, and reading Kalshi's records takes a key, which the program doesn't have
yet. The comparison itself is built (`compare_with_exchange`), and it names each
market where the two differ instead of picking one.

### What one PAPER tick actually does

Each beat runs one `windbreak.scheduler.loop.run_single_tick` pass over the
*real* (unmodified) components, per SPEC S5.3's SINGLE order path:

```
snapshot -> forecast -> select -> approve (seam) -> [only if a token mints]
route -> PaperExchange fill -> reconcile
```

Every stage appends an audit event to the shared hash-chained ledger, plus a
per-tick `ModeHeartbeat`, `EquitySampled`, and `PositionsSnapshotRecorded`.
Since issue #353 each tick also runs one **read-only verification cycle**
before it decides anything, which records exactly one `VerificationPassed`,
`VerificationDrift`, or `VerificationMismatch` row. The weekly report stub
(below) is also (re-)written each tick.

##### What an order has to pass (issue #672)

Fifteen checks stand behind the eight money rules of SPEC §10.3, and every order
passes all of them. No setting turns one off. Nine more are parked.

Startup logs one line for each group:

```
order checks on (15): instrument_whitelist, jurisdiction_product_eligibility, …
order checks parked (9): settlement_fee_upper_bound, daily_loss_limit, …
```

To turn a parked check back on, name it:

```yaml
risk:
  extra_checks: [daily_loss_limit, velocity_limits]
```

A name that isn't a parked check stops the run at startup and lists the ones that
are. The limits that parked checks read, such as `risk.daily_loss_limit_pct_ppm`,
do nothing until the check is on.

A refused order leaves an `IntentVetoed` row with every reason. The exchange's
status is read on every beat and never assumed, so "exchange not open for
trading" means the venue is shut and "stale or missing" means there's no reading.

**Money the books can't explain stops the bot until you lift it (issue #673).**
Every beat compares the account with the ledger. The ledger's side starts from the
opening balance and moves only with what was booked: bets, waiting orders, money
paid in or moved, and settled bets. It is never read back from the exchange, or the
two could never disagree. If they do, the beat records `VerificationMismatch` with
the amount, turns on the kill switch (trigger `AUTO_RECONCILIATION`) and buys no
more forecasts. See "What clears by itself and what waits for you" below.

The verification path holds a `ReadOnlyConnectorView`
(`windbreak/connector/readonly.py`), not the `PaperExchange` itself, so it has
no `place_order`/`cancel_order` attribute at all (SPEC S1.1 invariant 3).

#### What clears by itself and what waits for you (issue #673)

Three things stop the bot until you say otherwise, and a restart doesn't lift them:

| What stopped it | What it looks like |
| --- | --- |
| You did | `KillEngaged` with the trigger you used, such as `KILL_FILE` |
| The pocket lost its limit | `KillEngaged` with trigger `POCKET_STOP` |
| Money or an order moved and nothing in the books explains it | `VerificationMismatch` or `ReconciliationHalted`, then `KillEngaged` with trigger `AUTO_RECONCILIATION` |

To lift one, find out what happened, then re-arm and restart as described below.
Look first: the restart takes its books from the ledger, so if the account is still
wrong the bot stops again.

Everything else clears by itself. No bet is made while it lasts, and betting
resumes on the first beat after it ends:

| What went wrong | What happens meanwhile |
| --- | --- |
| The internet or the exchange can't be reached | The beat fails (`mode=TICK_FAILED`), an `outage` alert if it lasts an hour, and the next beat tries again |
| The account can't be read | `VerificationUnreadable`, an `outage` alert if it lasts an hour, and every bet is refused |
| The exchange has paused or closed | Every bet is refused as "exchange not open for trading" |
| The AI doesn't answer | The market is asked about again an hour later |
| The disk is nearly full | The beat does nothing (`mode=DISK_FULL`), and one `disk halt` alert says how much room it needs |

One thing pauses forecasts and new bets until you act, without stopping the bot: an
AI model that was retired, or an AI key that is refused. The message says which. See
"Changing an AI model".

**Stopping the PAPER loop with the kill switch (issue #441).**
`windbreak kill --state-dir <dir>` writes a `KILL` file, and the PAPER loop
polls for it once per beat -- first thing, before it screens, researches, or
trades anything -- against the directory `config.ops.state_dir` names. Pass the
*same* directory the running loop is configured with, or the file lands where
nothing reads it.

On the next beat the loop:

- transitions its kernel to `KILLED` and stamps `KILLED` on the `ModeHeartbeat`
  row and the heartbeat log line, so a killed loop is never reported healthy;
- walks no markets at all -- no forecast is run and no research money is spent,
  which is stronger than vetoing the intents afterwards. Since issue #526 that
  is not special to `KILLED`: the tick asks whether the current mode *may spend
  research money*, so the three safety modes -- `KILLED`, `PAUSED` and `HALT`
  -- all buy nothing. It is deliberately **not** the same question the approval
  check asks: `RESEARCH` may not trade and *must* research, since producing
  forecasts without routing them is what that rung is for;
- **holds every position**, cancelling only resting orders (ledgered as one
  `CancelAllDirective`; see the caveat below) and releasing its capital
  reservations;
- pages `HALT_KILL` through the sinks `config.alerts` declares, and ledgers one
  `AlertEmitted` audit row for that page.

It stays killed until an operator re-arms. The loop keeps beating, keeps
reconciling the venue, and keeps sampling equity while killed -- observably
alive and flat, which is what an unattended deployment needs. The kill is
recorded on the hash chain, so a restart comes back `KILLED` even if the `KILL`
file has been deleted; the file is belt-and-suspenders, the ledger is
authoritative.

`config.risk.kill_after_consecutive_mismatches` (default 1) is the same switch's
automatic trigger: that many *consecutive* reconciliation `BREACH` outcomes
engage it with trigger `AUTO_RECONCILIATION`. A beat that read the account and
found it right starts the count again; one that couldn't read it leaves the count
alone. Raise the setting and the first breach drives the kernel to `HALT`
instead, which a restart clears.

To re-arm, type the phrase for the engaged kill's sequence number verbatim (see
"Re-arming, and why it needs a restart" below). Stopping the process with a
signal remains available, but it is not equivalent: a signal provides none of
hold-positions, durable state, or manual re-arm.

### Re-arming, and why it needs a restart (issue #526)

```bash
windbreak rearm --state-dir <dir>
```

then type, on stdin, the phrase for the **engaged kill's sequence number**,
verbatim and un-case-folded:

```
RE-ARM KILL <n>: I ACCEPT FULL RESPONSIBILITY
```

Read `<n>` off the ledger's own `KillEngaged` row, not off a note: the sequence
is monotonic and replayed from the chain, so a phrase typed for an earlier kill
cannot re-arm a later one.

**A re-arm does not resume trading.** It exits `KILLED` into `PAUSED`, and that
is deliberate -- the kill switch's confirmation step would be worth nothing if
typing one phrase put a loop straight back on the venue. `PAUSED` is not a
trading mode, so on the next beat the loop reports `mode=PAUSED`, reconciles,
heartbeats, samples equity, and **researches and trades nothing**. Since issue
#526 it also spends nothing: a paused beat buys no forecasts, so the day's
research ceiling is still there when you come back.

**To return the loop to `PAPER`, restart the process.** There is no verb that
does it, and this is not an oversight in the CLI: the mode machine has no
transition from `PAPER`'s side of `PAUSED` at all. `mode=PAUSED` on the
heartbeat line is the signal to look for -- a re-armed loop that nobody
restarted looks healthy in every other respect.

Which modes a *running* process can still reach, one transition at a time. Every
row is replayed against `ModeStateMachine` itself by
`tests/docs/test_mode_recovery_claims.py`, so this table cannot drift away from
the code:

<!-- BEGIN in-process mode successors -->

| Mode | Modes it can still reach, same process |
| --- | --- |
| `RESEARCH` | `PAPER`, `PAUSED`, `HALT`, `KILLED` |
| `PAPER` | `LIVE_MICRO`, `PAUSED`, `HALT`, `KILLED` |
| `LIVE_MICRO` | `LIVE`, `PAUSED`, `HALT`, `KILLED` |
| `LIVE` | `PAUSED`, `HALT`, `KILLED` |
| `PAUSED` | `HALT`, `KILLED` |
| `HALT` | `PAUSED`, `KILLED` |
| `KILLED` | `PAUSED` (by `windbreak rearm` only) |

<!-- END in-process mode successors -->

Read the bottom three rows together: `PAUSED`, `HALT` and `KILLED` reach only
each other. Once a running loop is in any of them, no sequence of transitions
returns it to a trading mode, so a restart is the only way back. A restart lifts
`HALT` and a re-armed `PAUSED`, but never `KILLED`.

**Resting orders are cancelled, and the row says whether they were.** The
`CancelAllDirective` a kill emits is delivered to the venue, not merely
ledgered (issue #480): both compositions — the always-on PAPER loop and
`--process riskkernel` — wire a `directive_sink` over their venue surface, and
the kill cancels every resting order before it appends the audit row.

Read that row's `delivery` field, not just its presence:

| `delivery.outcome` | What it means |
| --- | --- |
| `delivered` | Every resting order was cancelled (`cancelled: 0` here means there were none). |
| `partial` | Some were cancelled, some the venue refused. Orders are still live. |
| `refused` | The venue refused every one. Orders are still live. |
| `errored` | The sink failed before it could count anything. Assume orders are still live. |

Anything but `delivered` also appends a clause to the `HALT_KILL` page naming
the outcome and the counts, so an operator who reads only the page still learns
that live instructions may be resting at the venue. A `delivery_reported:
false` row means no sink was wired at all — on `--process riskkernel` that is
what running without `--snapshot-fixture-dir` produces, since that process
holds no order gateway and has no venue to cancel at. It is an *unknown*, never
a successful cancellation. The counts never name which orders: a venue order id
is venue-supplied text and the chain is unredactable (issue #274).

### Acknowledging a held order (LIVE_MICRO / LIVE)

In the live modes, an order whose worst-case cost exceeds
`risk.require_human_ack_above_micros` is **held** — not routed — until an
operator explicitly acknowledges it (SPEC S10.8). That check is parked, so it also
needs `human_ack_satisfied` in `risk.extra_checks`. Each held order opens a
pending acknowledgement with a single-use, unguessable 32-hex `approval_id` and
a ttl; if nobody acknowledges it before the ttl, the approval lapses and its
capital reservation is released. Every request, grant, and lapse is ledgered.

Two operator paths grant an acknowledgement, both drop-box based (they work with
the dashboard HTTP surface down, mirroring `kill`/`rearm`):

```bash
windbreak ack --approval-id <32-hex-approval-id> --state-dir <dir>
```

writes `<dir>/acks/<approval_id>`, which the kernel's ack-file watcher grants on
its next beat and then removes. The `--approval-id` must be exactly 32 lowercase
hex characters (the shape the kernel mints); any other token is rejected as a
usage error before a file is written. This CLI verb is the **only** way to
grant an acknowledgement today: the dashboard's ack route is an unwired seam
under `windbreak run --process dashboard`, as the route table
[below](#observing-via-the-dashboard) records row by row. As with the kill
switch, the live loop that polls the ack drop-box is not wired yet — this verb
writes the durable grant signal a future live loop consumes.

### Observing via the dashboard

`windbreak.dashboard.app` serves a read-only, loopback-only HTTP surface:

- Binds `127.0.0.1` only (never a public interface -- not configurable, per
  SPEC S14).
- Every route requires `Authorization: Bearer <token>` (timing-safe compared
  against the token `create_server(token=...)` was built with); a
  missing/wrong token gets a `401` with a `WWW-Authenticate: Bearer`
  challenge.

Routes. The **Status** column is what `windbreak run --process dashboard`
actually answers for that method and path with a valid bearer token — not what
a future build might. Every row is replayed against the running CLI-built
server by `tests/docs/test_operator_control_claims.py`, which also fails if the
server grows a route this table omits, so a row here can never quietly become
a claim about a control that is not wired (issue #449).

The table below is also the **only** place in this repository's documentation
that may name a route path in a code span. The same suite scans every root and
`docs/` markdown file — this runbook's own prose included, since that is where
issue #449's defect actually lived — and fails on a route name found anywhere
outside these markers. So prose names the view ("the decisions view", "the
provider panel") and the replayed table names the route; a second, unverified
sentence about what a route answers cannot exist.

<!-- dashboard-routes:begin -->

| Method | Path | Status | Renders |
|---|---|---|---|
| `GET` | `/` | `200` | Current mode and last-heartbeat status. |
| `GET` | `/positions` | `200` | The latest open-positions snapshot. |
| `GET` | `/equity` | `200` | The equity curve vs. the configured capital floor. |
| `GET` | `/decisions` | `200` | The interleaved selector decisions, including skip/veto reasons. |
| `GET` | `/execution` | `200` | Execution quality: each fill's slippage against its decision reference (issue #58). |
| `GET` | `/divergence` | `200` | Live-vs-paper divergence: each sampled or breached row's two series against their thresholds, plus the firing trigger (issue #58). |
| `GET` | `/providers` | `200` | The fleet-observability provider panel: one summary per provider (id, canary status; resolved count and Brier skill from the #194 track-record fold; abstention rate and per-provider `cost_per_forecast` from the #281 per-provider vote-cost fold) plus a fleet-wide cost-per-forecast line. Any figure falls back to `n/a` only for a provider its respective fold does not (yet) cover. See [Provider operations](#provider-operations) below. |
| `GET` | `/acks` | `200` | The pending human acknowledgements awaiting an operator (SPEC S10.8) — always the empty placeholder under the CLI-built server, which wires no `pending_acks_source`. |
| `POST` | `/ack` | `404` | Nothing. The route exists in the handler but the CLI wires no `ack_granter`, so **the shipped dashboard has no working mutation surface**; use `windbreak ack` instead. |

<!-- dashboard-routes:end -->

**The dashboard is read-only as shipped.** The handler's only write route is
the ack route in the table above, and it is an unwired seam:
`windbreak run --process dashboard` builds the server with no `ack_granter`,
so no acknowledgement can be granted over HTTP. The pending-acknowledgements
view does answer, but with no `pending_acks_source` wired it renders its empty
placeholder rather than real pending acknowledgements — an empty page there
means "nothing is wired", never "nothing is pending".

A library caller that passes both seams to `create_server` gets the full
behaviour the handler already implements: the ack route shares the same bearer
gate as every read route (an unauthenticated post gets a `401` and never
reaches the granter) and rejects a malformed, oversized, or non-32-hex body
with a `400` before invoking the granter. Wiring those seams changes the table
above, and the suite will say so.

`windbreak run --process dashboard` is the primary operator path (issue #79).
The bearer token is read only from the `WINDBREAK_DASHBOARD_TOKEN` environment
variable -- never from config, since config is ledgered and a secret would
leak into the hash chain -- and a missing or blank value fails closed with a
`FATAL` log and exit code 1. The listen port comes from `config.dashboard.port`
(default `8080`); the host is always the loopback `127.0.0.1` and is not
configurable. Passing `--ledger-path` wires the status line and every
read-model view to that ledger (the same one `windbreak rebuild` projects);
omit it and `/` reports `RESEARCH` / `never` with every view rendering its "no
data yet" placeholder:

```bash
export WINDBREAK_DASHBOARD_TOKEN=replace-with-a-real-secret
windbreak run --process dashboard --ledger-path /path/to/state/ledger.db
```

Embedding the server directly in a library caller -- bypassing the CLI
entirely -- is also supported via `create_server`:

```python
from pathlib import Path

from windbreak.dashboard.app import create_server
from windbreak.dashboard.views import build_ledger_read_models_source

server = create_server(
    token="replace-with-a-real-secret",
    status_source=lambda: ...,  # wire to a real status source
    read_models_source=build_ledger_read_models_source(Path("/path/to/state/ledger.db")),
    port=8765,
)
server.serve_forever()
```

Until the loop has ledgered data, the positions, equity, and decisions views
each render a plain "No data yet." placeholder rather than an empty table or
an error -- this is the documented behavior, not a bug. Passing no
`read_models_source` at all (the default) renders that same placeholder on
every view unconditionally.

### Observing via ledger read models

`windbreak rebuild` folds a verified ledger into a set of byte-stable JSON
read-model files -- the same projection functions the dashboard reads live:

```bash
windbreak rebuild --ledger-path /path/to/state/ledger.db --output-dir /path/to/state/read-models
```

This writes (or overwrites) eleven files into `--output-dir`:

- `config_versions.json` -- every `ConfigLoaded` event.
- `mode_history.json` -- every `ModeHeartbeat` event.
- `gateway_events.json` -- the chronological Order Gateway / crash-recovery
  event trail.
- `positions.json` -- the latest `PositionsSnapshotRecorded` snapshot (at
  most one entry).
- `equity_curve.json` -- every `EquitySampled` sample, in ledger order.
- `selector_decisions.json` -- the interleaved `SelectorDecisionRecorded` /
  `IntentApproved` / `IntentVetoed` trail, in ledger order.
- `execution_quality.json` -- every `ExecutionQualityRecorded` row, in ledger
  order (issue #58).
- `live_divergence.json` -- the interleaved `LiveDivergenceSampled` /
  `LiveDivergenceBreached` trail, in ledger order (issue #58).
- `canary_status.json` -- the LATEST `CanaryVerdictRecorded` per provider,
  keyed at that provider's first-seen list position (issue #195; see
  [Provider operations](#provider-operations) below).
- `forecasts.json` -- every `ForecastCreated` row, in ledger order (issue
  #195), feeding the fleet cost-per-forecast/abstention fold.
- `provider_vote_costs.json` -- the per-provider vote-cost aggregate folded
  from `ProviderVoteRecorded` events (issue #281), feeding the provider
  panel's real per-provider `cost_per_forecast` and `abstain_rate`.

`rebuild` verifies the ledger's hash chain before projecting; a corrupted
chain fails closed with a nonzero exit code and the offending sequence number
on stderr, rather than silently emitting a plausible-but-wrong projection.

### Anchoring and verifying against tail-rewrite tampering (issue #75)

`verify_chain`/`rebuild` prove the ledger is *internally* consistent, but
cannot distinguish a legitimately short chain from one whose tail a writer
with raw database access truncated and re-chained -- both verify cleanly.
Head-hash anchoring closes that gap: `windbreak anchor` appends the chain's
current head `(sequence_number, event_hash)` to an append-only, JSON-lines
anchor file, and `windbreak verify` independently checks the live chain
against every anchor recorded so far.

```bash
windbreak anchor --ledger-path /path/to/state/ledger.db --anchor-path /path/to/anchors/ledger.anchors.jsonl
windbreak verify --ledger-path /path/to/state/ledger.db --anchor-path /path/to/anchors/ledger.anchors.jsonl
```

Both verify the hash chain first (a corrupted chain fails closed with the
offending sequence number, exactly like `rebuild`), and `windbreak anchor`
never anchors a broken chain.
`windbreak verify` additionally fails closed if the anchor file is missing,
empty, or holds a malformed line, and reports the first anchored position
whose live hash no longer matches -- or has vanished entirely -- as a
tail-rewrite mismatch on stderr.

**When `anchor` writes nothing (issue #217).** Anchoring is usually scheduled,
so the two ways it can end up writing no anchor are reported differently and
neither is silent -- a cron whose anchor never advances would otherwise only be
discovered at the next `verify`, when the window it should have covered is
already unrecoverable.

| `--ledger-path` names | exit | stderr |
| --- | --- | --- |
| no existing file | 1 | `ledger not found at <path>: anchor reads an existing ledger and will not create one. …` |
| a ledger with no records | 0 | `nothing anchored: the ledger at <path> holds no records, …` |
| a ledger with a head | 0 | *(silent; one anchor line appended)* |

A missing path is a refusal because `anchor` reads an existing ledger and will
not create one -- the same contract, and the same wording, as `rebuild`. Treat
it as a misconfiguration: check `--ledger-path` before assuming the ledger was
lost. An existing-but-empty ledger is *not* an error (a pipeline that has not
yet appended its first event has no head to pin), but it is announced, so an
operator reading cron mail can tell "nothing to do yet" from "anchored". Alert
on the exit code for the first case and on the absence of new anchor lines over
time for the second.

**Trust boundary.** The anchor file only relocates the trust root; it does
not eliminate it. The guarantee holds only while the anchor file is
protected from whoever can write to the ledger database -- a writer with
access to *both* can truncate the chain, re-chain a forged tail, and append a
fresh anchor pinning the forged head, and both commands would pass. Put the
anchor file on a separately-permissioned volume, an append-only/write-once
medium, or a remote/off-host sink the ledger writer cannot reach; anchoring
next to the ledger under the same principal only catches accidental
corruption, not a determined local attacker.

### Weekly reports

Read the note, which is one phone screen (issue #660):

```bash
windbreak weekly-note --ledger-path /path/to/state/ledger.db
```

```text
# Weekly note, December 24

- Forecasts this week: 14
- Markets scored so far: 42

Average error (0 is perfect, 25 is a coin flip):

- AI: 18.4
- Market price: 17.1
- The two blended: 16.9

Too early to tell which is best: that takes 100 scored markets.

AI bill: $1.23 this week, $4.56 this month.
```

- **Average error** is the squared distance between the chance given and what
  happened, averaged over one forecast from each settled market. Always saying 50%
  scores 25.
- **Tries with no AI answer** shows up as its own line when there were any.
- **AI bill** is every research charge on the ledger, failed calls included.
- It only reads the ledger. Run `windbreak read-results` first to score markets
  that have settled since.

The paper loop also writes it. Each tick calls
`windbreak.reports.weekly.maybe_write_weekly`, which writes at most one
`weekly-YYYY-MM-DD.md` file per ISO calendar week into `--report-dir`. The file
opens with the note, and the detail behind it follows.

If `--report-dir` is not a directory -- a volume that came back as a regular
file, which is what a bad bind mount looks like -- the tick fails with a single
`WeeklyReportDirectoryError` naming **that directory**, whichever of the write's
two syscalls notices the fault (issue #551). One physical fault therefore files
under one heading in alert history rather than two, and the message never names
the dated report file, which is merely downstream of the directory that is
wrong. The failure is escalated and survivable, not fatal: the beat is ledgered
`TICK_FAILED` and alerted, and the loop keeps beating (issues #443/#444/#447).

### Reading results from Kalshi (issue #659)

You don't need to type results in. `windbreak forecast` asks Kalshi how every
market it has a forecast on ended, each time it runs, before it forecasts
anything new. To do only that:

```bash
windbreak read-results --ledger-path /path/to/state/ledger.db
```

```text
Results read: 2 newly settled, 0 corrected, 1 ended with no answer, 5 still waiting.
```

It uses public pages, asks no AI model and costs nothing. Run it as often as you
like: a result already on the ledger isn't added twice.

| How the market stands | What happens |
|------|---------|
| Settled yes or no | A `MarketResolved` row. Its forecasts are scored. |
| Still open, or its result can still be challenged | Nothing yet. Kalshi must list it as `finalized`. |
| Ended with no yes or no, such as a cancelled event | A `MarketVoided` row. Its forecasts are never scored, and the weekly report lists them as `unresolved`. |
| Kalshi changed a result it had already given | A row that replaces the old one. The score changes, and the weekly report's `## Resolution corrections` section names both. |

- **When the answer counts as known.** The earliest of when the event happened,
  when trading closed and when the market settled. A forecast made after that is
  refused `backdated`.
- **Kalshi's answer beats a typed one,** because Kalshi is who pays out.
- **If Kalshi can't be reached,** `read-results` exits `1` and records nothing.
  `windbreak forecast` logs a warning and carries on.
- **The PAPER loop doesn't read results by itself.** Run one of the two commands
  against its ledger.
- **Not tried live yet.** It was built from Kalshi's published API reference and
  made-up replies in that shape.

### Ingesting a resolved outcome by hand (issue #439)

For a market Kalshi doesn't list, or one to record before
[Kalshi can be read](#reading-results-from-kalshi-issue-659). A market with no
result leaves its forecasts unscored, and with none at all every metric in the
weekly report reads `UNDEFINED`.

```bash
windbreak ingest-resolution \
  --ledger-path /path/to/state/ledger.db \
  --market-ticker KXPRES-26-DJT \
  --outcome no \
  --resolved-at 2026-03-01T12:00:00+00:00 \
  --source "kalshi settlement notice, retrieved 2026-03-01"
```

Every flag is required; nothing defaults. A defaulted market, outcome, instant
or provenance would be a fabricated fact in a hash-chained audit trail.

| Flag | Meaning |
|------|---------|
| `--ledger-path` | The same ledger the loop runs against. The row is appended to it; the next weekly fold picks it up with no restart and no scheduler change. |
| `--market-ticker` | The settled market. Must match the ticker on the `ForecastCreated` rows exactly, or the forecasts stay `UNRESOLVED`. |
| `--outcome` | `yes` or `no`. Nothing else parses. |
| `--resolved-at` | The instant the market **actually settled**, ISO-8601 **with a UTC offset**. Not the time you are typing this. |
| `--source` | Free text recording where you read the settlement. Never blank. |

`--resolved-at` is the load-bearing field. It is projected onto the ledger's
sequence axis to decide which forecasts could already have known the answer, so
a forecast created after that instant is refused `backdated` and never scored.
That is what makes ingesting a week late safe. It also means **the instant is
taken on your word** — nothing cross-checks it against the venue — so an instant
typed later than the true settlement silently admits forecasts that could have
peeked. Read it off the settlement notice; do not estimate it.

The verb exits `0` and logs `resolution ingested … sequence=N` on success. It
exits `1` and writes **nothing** if the instant carries no UTC offset or is not
ISO-8601, if `--source` or `--market-ticker` is blank, or if this market already
resolved on this ledger with a different outcome or a different instant.

#### If you mistype a flag

- **You notice before the market has resolved on the ledger**: there is nothing
  to undo. Nothing was written unless the verb printed `sequence=N`.
- **You re-run the verb with the same outcome and instant** (e.g. to correct the
  `--source` wording, or having forgotten you already ran it): this is
  accepted and harmless. Provenance is an audit label, not a claim about what
  the market did, so two spellings of it are one resolution. A second row is
  appended and the fold reads one resolution back, keeping the first row's
  label.
- **You re-run with a different `--outcome` or `--resolved-at`**: the verb
  **refuses** — exit `1`, nothing written — and names both the value the ledger
  already carries and the one you just typed. Re-run with the values on the
  ledger. This refusal is deliberate and load-bearing: the ledger is
  append-only, so a contradicting row could never be un-written, and the weekly
  fold runs on *every* tick, which would leave the loop reporting
  `mode=TICK_FAILED` forever with no recovery.
- **You ingested a wrong outcome and it is the only row for that market**:
  nothing refuses this, because nothing contradicts it. Correct it with
  `windbreak correct-resolution` — see the next section. Do **not** try to
  correct it by ingesting again: that is refused, and it is the right refusal,
  because a second contradicting row could never be un-written.

To see what a ledger currently believes resolved, read the report the next tick
writes into `--report-dir`: the `## Cost meter` section's `resolved forecasts`
count and the `== rejections ==` ledger under `## Evaluation` are both derived
from these rows.

### Correcting a wrong resolution (issue #484)

A wrong `--outcome` or `--resolved-at` on the **first** ingest is not caught by
anything, because nothing contradicts it — and from that moment every weekly
report scores every forecast on that market against a false outcome. This verb
is how you take it back.

**Nothing is deleted.** The ledger is hash-chained and append-only, so the wrong
row stays exactly where it is, forever. What this verb appends is a *later row
that supersedes it*, naming the superseded row's `sequence_number` explicitly:

```bash
windbreak correct-resolution \
  --ledger-path /path/to/state/ledger.db \
  --market-ticker KXPRES-26-DJT \
  --superseded-sequence-number 41 \
  --outcome yes \
  --resolved-at 2026-03-01T12:00:00+00:00 \
  --source "kalshi settlement correction notice, retrieved 2026-03-05"
```

| Flag | Meaning |
|------|---------|
| `--superseded-sequence-number` | The ledger row carrying this market's **current** claim: its first ingest, or its most recent correction. Get it from the `sequence=N` the verb logged, or from the refusal below, which names it for you. |
| `--outcome` | The **corrected** outcome. |
| `--resolved-at` | The **corrected** settlement instant. A correction may move the instant as well as the answer, and the temporal gate re-adjudicates against the corrected one — so a forecast that was scored can become `backdated`, and one that was `backdated` can become scored. |
| `--source` | Where you read the *correction* — its own provenance, not the original row's. Overturning a settled outcome is the one act on this ledger that most needs attribution. |

The other flags mean exactly what they mean for `ingest-resolution`.

The verb exits `0` and logs `resolution corrected … sequence=N`. It exits `1`
and writes **nothing** when:

- `--superseded-sequence-number` does not name the row carrying that market's
  current claim — including a row you have **already** corrected. The refusal
  names the sequence number you should have typed, so re-running is one edit.
- the market has no resolution on this ledger at all (use `ingest-resolution`).
- the corrected `--outcome` **and** `--resolved-at` are exactly what the
  superseded row already carries. A correction that changes nothing would put
  an unexplained reversal in the audit trail without moving a metric.
- `--resolved-at` carries no UTC offset or is not ISO-8601, or `--source` /
  `--market-ticker` is blank.

**You can correct a correction.** Name the correction's own row the second time.
A path that could be walked exactly once would be the same permanent trap this
verb removes, reached one command later.

#### How a reader tells a correction from a first ingest

- **On the chain**: the rows carry different `event_type` values —
  `MarketResolved` for an ingest, `SettlementReversed` for a correction — and a
  correction additionally carries `superseded_sequence_number`. A corrected
  outcome can never be mistaken for one that was right all along.
- **In the weekly report**: a `## Resolution corrections` section appears at the
  top, above the metrics, with one `RESOLUTION_CORRECTED` line per correction
  naming both ledger rows, both outcomes and both instants. That section is
  **absent** from a report with no corrections — its presence is the signal, so
  it is never a heading you learn to skip.

### Known limitations (summary)

- Money that nothing in the books explains turns on the kill switch, and a
  restart doesn't clear it (see "What clears by itself and what waits for you").
- On a **live Kalshi** path the jurisdiction check vetoes every market whose
  category you haven't stated you may trade -- see "Saying which markets you may
  trade".
- `windbreak kill` stops the PAPER loop and `windbreak rearm` releases the kill
  (issue #441), provided `--state-dir` is the directory `config.ops.state_dir`
  names. **A re-arm does not resume trading**: it exits `KILLED` into `PAUSED`,
  and only a **process restart** returns a running loop to `PAPER`. No shipped
  verb does it. Watch for `mode=PAUSED` on the heartbeat line -- see "Re-arming,
  and why it needs a restart" (issue #526).
  The cancel-all a kill emits is delivered to the venue, so resting orders are
  actually cancelled (issue #480); check the `CancelAllDirective` row's
  `delivery.outcome` — anything but `delivered` means orders may still be live,
  and the `HALT_KILL` page says so too.
- `windbreak run --process dashboard` boots the HTTP dashboard server directly
  (issue #79); its bearer token comes only from `WINDBREAK_DASHBOARD_TOKEN`
  and its port only from `config.dashboard.port` -- there is no `--port` or
  `--token` CLI flag.
- Evaluation metrics only move once results are on the ledger. `windbreak
  forecast` and `windbreak read-results` fetch them (see "Reading results from
  Kalshi"), and the PAPER loop doesn't yet.

### Labelling what each market depends on (issues #407, #669)

Bets that would win or lose together count as one risk, so every market needs a
label saying what drives it. **A market with no label isn't bet on.**

**The AI does this for you.** When a forecast is good enough to bet on and its
market has no label, the loop asks the first model in `forecast.vote_ensemble`
which drivers apply. It asks once per market and keeps the answer on the ledger:

| Row | What it says |
| --- | --- |
| `MarketLabelled` with `bucket_ids` | What the AI said the market depends on, `source: llm`, which model, and when |
| `MarketLabelled` with an empty list | The AI said none of the drivers fits. It isn't asked again, and the market isn't bet on until you label it |
| No row, and a `no label for ...` warning in the log | The model couldn't be reached, its answer couldn't be read, or the research budget was used up. It is asked again next time |

The question is paid from the research budget, like a forecast.

**You can override it.** Name the market yourself, and your label is the one used:

```yaml
correlation:
  tags:
    - ticker: KXRAINNYC-26MAR01
      bucket_ids: [weather]
      tagged_at: "2026-03-01T00:00:00+00:00"
    - ticker: KXSNOWCHI-26MAR01
      bucket_ids: [weather]
      tagged_at: "2026-03-01T00:00:00+00:00"
```

- `bucket_ids` must name the SPEC S9.9 seed taxonomy -- `us-election`,
  `fed-policy`, `inflation`, `weather`, `ai-regulation`, `company-specific`,
  `legal-case` -- or `geopolitics-<region>` with a non-empty region. A typo is
  refused at load rather than silently creating a bucket of one.
- `tagged_at` must carry a UTC offset. An offsetless value is refused rather
  than read as host-local, so a tag's provenance cannot depend on which machine
  loaded the config.
- These tags are recorded with `source: human`, because you wrote them. There
  is deliberately no venue-derived source: a correlation bucket is a claim
  about which markets move *together*, and the exchange's free-form `category`
  string ("Politics" spanning US elections, foreign elections and legislation
  alike) cannot support it. Deriving one and labelling it with the venue's name
  would put a provenance in the audit trail that nothing actually holds.
- **Every market you hold needs a label too, not just the one being bet on.**
  An unlabelled holding could share a driver with the new bet, so while it is
  held the loop declines. If bets stop after a fill, look for a held market with
  neither a `MarketLabelled` row nor a line here.

`risk.max_pos_total_pct_ppm` is also declarable now (it was a hardcoded 100%).
It defaults to `1000000` -- 100% of worst-case equity -- which preserves the
previous ceiling rather than choosing a tighter appetite on your behalf. It is a
live cap either way now that total exposure is fed real figures.

## Outcomes that rule each other out

Kalshi often lists one question as several markets, such as "a cut of 25", "a cut
of 50" and "no change", and says only one can happen. Their forecasts should add
up to about 100%. The loop checks that before it bets on any of them
([SPEC §8.7](../plans/SPEC_v3.md)), and says what it found twice: in an
`OutcomesCompared` row, and in front of `market_coherent` in the reasons of the
`SelectorDecisionRecorded` row.

| `check` | Reason | What it means | Bet? |
| --- | --- | --- | --- |
| `adds_up` | `pass:` | Every outcome has a forecast, and they add up to between 90% and 110% | Yes, if everything else passes |
| `does_not_add_up` | `fail:` | They're outside that, so at least one is wrong | No, on none of them |
| `not_compared` | `not_compared:` | An outcome has no forecast from the last seven days. The row lists it with `null` | Yes, if everything else passes |
| no row | `not_applicable:` | The exchange lists nothing that this market rules out | Yes, if everything else passes |

## Demonstrating the whole stack offline (the replay corpus)

**What this is for.** Bringing up the shipped stack produces heartbeats and
screen decisions and never a trade, because two seams are closed by
construction: the offline research bundle finds nothing (so every forecast
abstains on `no_verified_citations` before a single vote is cast), and the
committed vote cassette holds placeholders. That is the correct default — an
offline loop must not invent evidence — but it means an operator has no way to
see an intent, an approval or a fill cross the stack before trusting it with a
live key. `forecast.replay_corpus` is that way (issue #510).

**What it is not.** A replayed forecast is recorded material, not a
measurement. A run in this mode demonstrates that the pipeline composes end to
end and tells you **nothing whatever about edge**. Never point a production
deployment at a corpus, and never read a replayed `ForecastCreated` as a
forecast.

### Turning it on

The committed example is `tests/fixtures/config/hermetic-demo.yaml`, and it is
this, in full:

```yaml
forecast:
  replay_corpus:
    mode: "replay"                                    # default: "disabled"
    corpus_dir: tests/fixtures/forecast/hermetic_corpus

correlation:
  tags:
    - ticker: MKT-DEMO
      bucket_ids: [fed-policy]
      tagged_at: "2025-01-01T00:00:00+00:00"
```

```bash
# From the repository root: `corpus_dir` is resolved against the working
# directory.
mkdir -p /tmp/wb-demo/report

python -m windbreak run --process pipeline --max-beats 2 \
  --heartbeat-interval 0 \
  --ledger-path /tmp/wb-demo/ledger.db \
  --paper-books-dir tests/fixtures/books/hermetic_demo \
  --cassette-path tests/fixtures/forecast/cassettes.json \
  --report-dir /tmp/wb-demo/report \
  --config tests/fixtures/config/hermetic-demo.yaml
```

The ledger then carries `ScreenDecisionRecorded` (eligible), a
`ForecastCreated` with **no** `abstention_reason`, three `ProviderVoteRecorded`
rows, a `SelectorDecisionRecorded` with `intent_count: 1`, and — on the second
beat — `IntentApproved`, `ApprovalTokenIssued` and the four
`OrderTransitionLedgered` edges `APPROVE → REQUEST_SUBMISSION → SUBMIT → ACK`.
Two beats, not one: on the first beat of a fresh ledger the risk kernel vetoes,
because `equity_start_of_day` is 0 until that beat's own `EquitySampled` row
exists.

### Reading the startup line

Every start logs the mode in force and the source that chose it:

```
WARNING forecast replay corpus mode=replay dir=... source=configuration
        documents=3 votes=3; forecasts on this run replay recorded material and
        measure nothing
INFO    forecast replay corpus mode=disabled source=default
```

`source=configuration` means a file selected it; `source=default` means nothing
did and you are on the shipped, offline, cannot-trade path. The corpus line is
a **WARNING** on purpose: a replaying run must not be discoverable only by
reading configuration.

Beside it, `research evidence source=replay-corpus` folds the *effective*
research wiring the corpus selected. On the `disabled` path that line is
replaced by the degraded-mode warning — see "The evidence-starvation warning".

### What a corpus is, and why it is not a cassette

A corpus directory holds two files:

- `research.json` — `documents` (a `url`/`body` pair per recorded page) and
  `results` (recorded candidate URLs per recorded subquestion).
- `votes.json` — one recorded completion per ensemble member, keyed
  `provider:model_version`, in the same entry shape as a cassette.

It is not keyed by prompt hash, and could not be. A cassette key digests the
vote prompt, which interpolates the market's close time; the screen measures
that same close against the run's clock. A market that keeps clearing the screen
must carry a close that moves, and a key that moves cannot be committed. A
corpus keys on what does not move: the subquestion text (built from the market
title alone) and the ensemble member's own identity.

### Failure modes

- **Both halves come from one token.** There is no way to replay research
  without replaying votes. Doing only the first turns a graceful abstention into
  a `CassetteMissError` raised out of the tick.
- **A malformed or missing corpus refuses to start**, naming the file and the
  problem — including a `results` entry pointing at a URL the corpus holds no
  document for, which would otherwise surface much later as an unexplained
  abstention.
- **Misses degrade, they do not crash.** A subquestion the corpus never recorded
  finds nothing (the forecast abstains); a URL it lacks reads as an unreachable
  page (that citation is lost); an ensemble member it lacks discards that one
  vote (the others still form the two-of-three quorum).
- **`mode: replay` alongside `forecast.provider_transport.mode: live` is
  refused.** A run reads recorded material or the world, never both.
- **Write `disabled`, not `off`.** YAML reads a bare `off` as the boolean
  `false`, and the loader will reject it as a non-string.
- **Nothing here dials out.** Both transports read committed files; they hold no
  endpoint, no credential and no session, so no key is required and none is
  read.

## Operator alerts

Alerts reach you only through the sinks `config.alerts` declares. Until you
declare one, every alert falls back to the log-only sink: it appears on stderr
as a JSON `AlertEmitted` line and **nowhere else** you can be paged from. (The
one exception is the kill switch's `HALT_KILL` alert, which since issue #287
*also* appends an `AlertEmitted` row to the hash-chained ledger. That row is
still an audit record and not a delivery channel — it cannot page you — but
since issue #413 it records *delivery*, not merely emission: it carries one
closed `{sink, outcome, fallback}` entry per attempted sink, so after the fact
you can tell a page every sink accepted from one every sink dropped. See
"Read a kill page off the ledger" below.) The log-only fallback is the shipped
default
(`alerts.sinks` holds one ntfy entry whose `topic_env` is still the
`configured-by-operator` placeholder), so treat configuring a real sink as a
prerequisite for any unattended run.

### What reaches you, and what doesn't (issue #690)

An ordinary month sends one reminder on each payday and one statement, on the
first beat after the month ends (UTC). Any other message ends with what to do about
it.

- **One stop is one message.** The alarms that follow from it are logged and
  recorded, not sent. Once the bot has run again, the next stop is sent.
- **What it warns you of ahead of time** is in "Disk, keys and power cuts" below.
- **Alerts with nothing for you to do** (a mode change, a refused bet, a pause for
  the day, the profit advisory the statement already carries) are only logged and
  recorded. Their ledger row names the `log-only` sink with `fallback: false`:
  nothing failed, it was never meant for you.
- **A message that no sink took** isn't counted as sent. A stop goes out with its
  next alarm, and a reminder or a statement is tried again an hour later.
- **An outage is sent once it has lasted an hour,** as one `outage` message, and the
  bot carries on when it's over. A shorter one is only logged and recorded. The
  ledger's `OutageNoted` rows say when each began, when you were told and when it
  ended, so a restart in the middle neither starts the hour again nor sends a
  second message. If the internet itself is down, the message is tried every hour.
- `OwnerMessageSent` rows on the ledger are why a restart repeats nothing.
  Without a sink the log counts as sent, so set one up before the first payday: what
  was already logged isn't sent again.
- **The same words** come again after a week if nothing was put right.
- `windbreak alert-test` sends any type, held back or not.

### Disk, keys and power cuts (issue #693)

- **Disk.** Betting stops when the ledger's disk has less free room than
  `ops.min_free_disk_mb`. You are told at twice that, before anything stops. Once
  that much is free again the bot goes on by itself. Meanwhile its heartbeat line
  says `mode=DISK_FULL`.
- **Keys.** Only you know when a key runs out, so write it down and you are told two
  weeks ahead, once. Name the environment variable, never the key itself:

  ```yaml
  ops:
    key_last_days:
      - {key: OPENAI_API_KEY, last_day: 2027-03-15}
  ```

- **AI models.** Once an hour the bot asks each AI company about the models it uses,
  which is free. You are told as soon as the company sets a date for retiring one,
  with its newest model of the same kind as a proposal. Once a model is gone, or a
  key is refused, no forecasts are made; open bets are still looked after. The bot
  never changes models by itself: see "Changing an AI model".
- **What it can't see coming:** a key that is cancelled early, and an AI account
  that runs out of money.
- **Power cuts.** Both shipped setups start again with the machine: the systemd
  units once enabled, and the containers as long as Docker itself starts at boot.
  Containers you stopped yourself stay stopped.

### Daily backups (issue #201)

The bot makes none until you give it a key. On **your own computer**, not the bot's:

```bash
windbreak backup-key --output <path>
```

That writes a file with your key and prints the public half. The public half goes in
the bot's settings, with the folder the backups should go to:

```yaml
ops:
  backup_dir: /media/usb/windbreak-backups
  backup_public_key: age1...
```

- **Keep the key file safe, in two places, and off the bot's machine.** Without it
  nobody can open the backups, you included. The bot has only the public half, so
  whoever breaks into it can't read old backups either.
- **Use another disk.** The default, `~/windbreak-backups`, is lost with the machine.
  In the containers, mount a folder of the host there. Give each bot its own folder.
- **Once a day** the bot copies its ledger, checks every row, locks the copy and keeps
  the newest 30. Each holds the whole history. The settings file and your keys aren't
  in it.
- **When a backup fails** you are told once, and it is tried again every hour. After
  three days without one, no new bets are made; open bets are still looked after. It
  all goes on by itself after the next backup that works. The very first backup has
  to work before the first bet, so a mistyped key or folder shows at once.
- **To check it now:** `windbreak backup --ledger-path <path> --config <path>`, then
  open the file on your own computer with `windbreak restore-backup`. The files are in
  the standard `age` format, so `age --decrypt` opens them too.

### Configure a sink

Each entry needs `type` plus the fields that type uses, and every destination
host must **also** be declared in `alerts.allowed_hosts` — the outbound egress
allowlist is deliberately separate from the destination, so a mistyped URL
cannot open egress by itself.

**An ntfy topic and a webhook URL never go in the config file.** They are bearer
capabilities, and every config value is written verbatim into the append-only
ledger and into `config_versions.json`. Instead the config names the environment
variable each one is read from — `topic_env`, `base_url_env`, `url_env` — the
same indirection `research.search_api_key_env` already uses:

```yaml
alerts:
  allowed_hosts: [ntfy.sh, hooks.example.com, smtp.example.com]
  sinks:
    - type: ntfy
      base_url_env: WINDBREAK_NTFY_BASE_URL
      topic_env: WINDBREAK_NTFY_TOPIC
    - type: webhook
      url_env: WINDBREAK_WEBHOOK_URL
    - type: smtp
      smtp:
        host: smtp.example.com
        port: 587
        sender: windbreak@example.com
        recipients: [ops@example.com]
```

```bash
export WINDBREAK_NTFY_BASE_URL=https://ntfy.sh
export WINDBREAK_NTFY_TOPIC=your-private-topic     # a bearer capability
export WINDBREAK_WEBHOOK_URL=https://hooks.example.com/services/TOKEN
```

Naming a variable you never export is **fatal**, not a skip: startup exits 1
with a `FATAL:` line naming the variable (never a value). A sink you have not
wired at all — the field left at `configured-by-operator` — is the skip case.

The `smtp` block stays in the config file on purpose: `host` has to be repeated
in `allowed_hosts` anyway, and `sender`/`recipients` are mailbox addresses, not
credentials. See SECURITY.md, "Alert destinations never live in configuration".

`desktop` is also a valid type, but only for a process that supplies a desktop
notifier; the CLI does not, so a `desktop` entry makes it exit 1 rather than
pretend it can notify you.

### Verify delivery

```bash
windbreak alert-test mode-change --config /path/to/windbreak.yaml
```

Read the `AlertEmitted` line's per-sink outcomes on stderr. `"ntfy=ok:True"`
means it was delivered; a `log-only` outcome means no sink was built or every
sink failed. Startup **fails closed** (exit 1, `FATAL:` on stderr) when a sink
names an unknown type, names a destination environment variable that is unset or
empty, targets a host missing from `allowed_hosts`, or cannot deliver as
configured — a half-wired alerting path is never silently downgraded.
A sink you have not finished filling in is skipped with a WARNING naming its
type only; no topic or webhook URL is ever logged.

### Read a kill page off the ledger

After a kill, the `AlertEmitted` row for `HALT_KILL` answers *was anyone told?*
— not just *did we try?* (issue #413). Its payload carries `deliveries`, one
entry per attempted sink in attempt order:

```json
{"deliveries": [{"sink": "webhook", "outcome": "refused", "fallback": false},
                {"sink": "log-only", "outcome": "delivered", "fallback": true}],
 "delivery_reported": true}
```

- `outcome` is one of exactly four values. `delivered` — the sink accepted it.
  `refused` — the destination answered and declined: a non-2xx HTTPS response,
  or a refused connection. It is up and saying no, so check its quota, auth and
  status page. `timed_out` — no answer inside the transport timeout.
  `errored` — anything else, the fail-closed default for a failure the code
  could not classify.
- `fallback: true` marks the log-only fallback, which fires only when no
  configured sink accepted. **A row whose only `delivered` entry has
  `fallback: true` means nobody was paged** — the alert reached a log file and
  stopped there. That is the case this row exists to make visible; before #413
  it was byte-identical to a fully delivered page.
- `delivery_reported: false` with an empty `deliveries` means the dispatcher on
  that path records no delivery evidence at all — *unknown*, never *delivered*.
  Read it as no evidence, not as good news.

There is deliberately no free-form field here: no exception text, no URL, no
sink-supplied string. A sink name the codebase does not define is recorded as
`unregistered`. The chain is append-only, so nothing written into it could ever
be redacted, and a bearer-token-bearing webhook URL in a failure message is
exactly the disclosure issue #274 found (see SECURITY.md). The unredacted detail
stays on the log line only.

## Provider operations

Fleet-observability provider canaries (issue #195, SPEC S8.4/S16 extended
per-provider) run one small reference battery per forecast provider and
ledger every verdict, so silent per-provider answer drift or forecaster
version drift is caught before it poisons a live forecast. The battery is
driven entirely by the operator-run `scripts/run-canaries.sh` (a thin wrapper
over `scripts/run_canaries.py`, which owns every `requests`/environment
access on this path -- CI never dials a live forecaster) -- never by CI, and
never by the PAPER/live heartbeat loop itself (see the known limitation at
the end of this section).

A battery is described by a `--spec-file` JSON document: a `"providers"` list,
each entry carrying `provider`, `questions` (a list of
`{"question_id", "prompt", "reference_ppm"}` objects), `pinned_versions` (the
operator-accepted forecaster version strings for that provider), and either an
`"observation"` object (`{"observed_ppm": {...}, "reported_version": "..."}`,
replay mode) or an `"endpoint"`/`"host"` pair (record mode; the outbound URL
must resolve to `host` exactly, or the run fails closed with
`EgressDeniedError`).

### Rotate provider keys

In `--record` mode, each provider's live API key is read from its
`<PROVIDER>_API_KEY` environment variable (the provider identifier
upper-cased plus the `_API_KEY` suffix, e.g. `FUTURESEARCH_API_KEY` --
`scripts/run_canaries.py`'s `_API_KEY_ENV_SUFFIX` constant), injected as an
`x-api-key` send-time HTTP header, and never printed, logged, or written to
any cassette or ledger row.

1. Export the new key under that exact variable name -- never a literal in
   any command, script, or commit:

   ```bash
   export FUTURESEARCH_API_KEY=replace-with-a-real-key
   ```

2. Validate the rotation by re-running that provider's battery in record
   mode, which dials the live endpoint once with the new key:

   ```bash
   scripts/run-canaries.sh --record \
       --spec-file provider_canaries.record.json \
       --ledger-path var/ledger.db
   ```

3. Confirm the process exits `0` and prints `provider=<name> canary=OK
   drift_score_ppm=<n>` for the rotated provider (the exact
   `provider=<p> canary=<STATUS> drift_score_ppm=<n>` line every verdict
   prints). A wrong or expired key surfaces as a live HTTP failure from the
   provider's endpoint, not a silent pass; a genuine drift line (`ANSWER_DRIFT`
   / `VERSION_DRIFT`) means the key worked but the provider itself drifted --
   treat that as [drift](#respond-to-canary-drift--provider-version-drift), not
   a rotation failure.
4. Revoke the old key at the provider's own dashboard once the new key is
   confirmed working; this script cannot do that for you.

Never echo the key value in any of the above -- the script deliberately never
prints it either (`scripts/run-canaries.sh`'s own `--record` banner names the
required variable, not its value).

### Respond to canary drift / provider version drift

A drift breach dispatches one `AlertType.CANARY_DRIFT` alert and ledgers one
`CanaryVerdictRecorded` event (`status` one of `OK` / `ANSWER_DRIFT` /
`VERSION_DRIFT`). Running via `scripts/run-canaries.sh`, the alert prints to
stderr as `ALERT AlertType.CANARY_DRIFT: <message>` and the process exits `1`
the moment any provider drifts:

- An answer-drift message reads `Provider <p> answer-drift: Canary drift <n>
  ppm exceeded tolerance <t> ppm; worst question <id>`.
- A version-drift message reads `Provider <p> version-drift: reported
  forecaster version '<v>' is off the pinned set [...]`.

1. **Read the alert** to identify the provider and the drift kind
   (`answer` vs. `version`).
2. **Inspect durable state** -- either the ledger read models:

   ```bash
   windbreak rebuild --ledger-path var/ledger.db --output-dir var/read-models
   cat var/read-models/canary_status.json    # latest verdict per provider
   ```

   or the live dashboard's provider panel, started with
   `windbreak run --process dashboard --ledger-path var/ledger.db` and
   bearer-gated via `WINDBREAK_DASHBOARD_TOKEN` (see
   [Observing via the dashboard](#observing-via-the-dashboard) above), which
   folds the same `canary_status.json` / `forecasts.json` projections through
   `render_provider_panel`.
3. **For VERSION drift**, decide: accept the new version by adding it to that
   provider's `pinned_versions` list in the canary `--spec-file`, or treat it
   as a vendor regression and investigate upstream before accepting anything.
4. **For ANSWER drift**, investigate the underlying prompt/response
   regression (a silent vendor model swap not reflected in the reported
   version, a prompt-template change, etc.).
5. **Re-run the battery until it exits `0`**:

   ```bash
   scripts/run-canaries.sh --spec-file provider_canaries.json --ledger-path var/ledger.db
   ```

   every printed line should read `canary=OK`.

Per SPEC S8.6, `CanaryGate.is_live_blocked` is fail-closed and never
auto-adapts: a drifting provider is blocked from live eligibility until an
operator acknowledges it (`CanaryGate.acknowledge`), and a breach on the
*global* (pinned-canary-model) dimension blocks every provider closed, not
just the one that drifted -- a provider query ORs its own window with the
global one.

**Known limitation -- no persistent, wired gate to acknowledge against yet.**
`scripts/run_canaries.py`'s CLI never passes a `gate=` argument to
`windbreak.scheduler.canaries.run_canaries`, so each invocation of
`scripts/run-canaries.sh` scores against a brand-new, in-memory `CanaryGate()`
-- there is no cross-run block state, and therefore nothing to acknowledge via
this script. `CanaryGate.acknowledge()` is a real, tested primitive (used
directly by the test suite) that a future, persistent composition root will
drive, but no `windbreak` CLI verb or dashboard route calls it today. The
practical operator loop today is exactly steps 3-5 above: fix the root cause
(or accept the version), then re-run the battery until every provider reads
`canary=OK`. Separately, `windbreak.forecast.pipeline.run_pipeline`'s own
`canary_gate` seam is real and unit-tested, but `windbreak/scheduler/loop.py`'s
PAPER-tick `_forecast_stage` calls `run_pipeline(...)` without a `canary_gate`
argument -- so canary drift does not yet block a live PAPER-loop tick
end-to-end; today the battery is a standalone, operator-run detector, not (yet)
an in-loop gate.

### Prove a provider before it can back a live order (issue #305)

**This gate is parked (issue #667).** It kept the paper loop from ever placing a
bet until each AI provider had 150 settled forecasts of its own. To switch it back
on, set `forecast.provider_gate.enabled: true`. The rest of this section describes
it switched on.

Unlike the canary gate above, the *per-provider track-record* gate **is** wired
into the PAPER tick: `build_paper_deps` builds one `ProviderTrackRecordGate`
per process and `_forecast_stage` passes it into every `run_pipeline` call, so
a provider that has not earned live eligibility cannot produce a live-eligible
forecast in the loop. Its votes still run and still cost -- that is the only
way a paper track record ever accrues -- but the record's `eligible_for_live`
is forced `False`.

The gate reads one strict-JSON artifact, `provider-track-records.json`, from
the same `--report-dir` the loop writes its weekly reports to, and compares
each provider against `config.forecast.provider_gate.min_resolved` (default
150) and `config.forecast.provider_gate.min_brier_skill_ppm` (default 10000):

```json
{
  "anthropic": {"resolved_count": 210, "brier_skill_ppm": 14000},
  "openai":    {"resolved_count": 180, "brier_skill_ppm": 11500}
}
```

Both boundary cases fail closed. **No artifact yet** is the bootstrap case:
every provider is unproven and every full forecast is held, which is the
correct reading of "no measured edge yet". **A malformed artifact** aborts
startup with a `ValueError` naming the offending leaf -- a broken evaluation
pass must not be indistinguishable from a genuinely empty one. Values are
integers throughout: a fractional `brier_skill_ppm` is rejected, not truncated.

#### Writing the artifact (issue #440)

**Until issue #440, nothing wrote that file**, so the bootstrap above was
terminal rather than transient: every provider stayed unproven whatever the
loop did, and `min_resolved` could never be approached. `windbreak
evaluate-providers` is the evaluation pass this section always described:

```bash
windbreak evaluate-providers \
  --ledger-path /path/to/state/ledger.db \
  --report-dir /path/to/state/reports
```

Both flags are required and neither path is created. `--ledger-path` must be
the ledger the loop runs against and `--report-dir` the directory it was
started with; a mistyped path is refused with exit `1` and nothing written,
because scoring the wrong ledger, or publishing into a directory the gate never
reads, both look exactly like success.

It folds three row types off that one ledger: `ForecastCreated` (the
probability and the executable-price baseline), `ProviderVoteRecorded` (which
providers' votes actually backed each forecast -- an `abstained` or `discarded`
vote backs nothing), and the `MarketResolved` rows you ingested with
`windbreak ingest-resolution`. **So run `ingest-resolution` first**: with no
settled market, no provider has a resolved forecast and the artifact is written
as `{}`.

Two properties are worth knowing before you read the numbers:

- **`brier_skill_ppm` is the skill of the forecasts a provider backed**, scored
  on the aggregate probability those forecasts were published with. The ledger
  does not record each ensemble member's own probability, so this is not the
  provider's isolated calibration. Providers that vote on identical market sets
  earn identical skill; they diverge where their abstentions and discards do.
- **Nothing optimistic is ever written.** A provider with no resolved forecast
  the temporal gate admits -- or one whose skill has no defined denominator --
  is omitted from the document entirely, and omitted reads as unproven. A
  provider with real but insufficient evidence *is* written, with its exact
  values, so the bars themselves are what hold it.

The verb exits `0` and logs
`provider track records published path=... providers=N summary=...` (the
summary reads `none` when nothing qualified). It exits `1`, writing nothing, on
a refused path or a ledger whose `MarketResolved` rows cannot be folded.

**The loop reads the artifact once, at startup.** The gate is a process-lived
read model built in `build_paper_deps`, so unlike `windbreak
set-research-budget` this change does **not** take effect on the next tick:
restart the loop after publishing, then confirm with the `ProviderGateHeld`
query below that the provider is no longer named.

Each hold appends exactly one `ProviderGateHeld` row (component `scheduler`)
after that tick's `ProviderVoteRecorded` rows, carrying `forecast_id`,
`market_ticker`, the comma-joined `unproven_providers`, their `unproven_count`,
and the `min_resolved` / `min_brier_skill_ppm` bars actually in force. To see
why a healthy-looking forecast was not live-eligible:

```bash
python -c "
from pathlib import Path
from windbreak.ledger.store import SqliteLedgerStore
for r in SqliteLedgerStore(Path('var/ledger.db')).read_all():
    if r.event_type == 'ProviderGateHeld':
        print(r.sequence_number, r.payload_json)
"
```

If a provider you expect to be proven is named there, the artifact is stale (or
missing) rather than the provider being bad -- re-run `windbreak
evaluate-providers` and restart the loop. Raising or lowering the bars is a
config edit to
`config.forecast.provider_gate`; there is no runtime lever, and the bars in
force at the time of each decision are on the row itself.

### Respond to budget exhaustion

`windbreak.forecast.budget.ResearchBudget` enforces four limits, set in config
under `config.forecast.budget`:

| Setting | Default | What it limits |
| --- | --- | --- |
| `per_forecast_micros` | 4,660,000 ($4.66) | one forecast |
| `per_day_micros` | 20,000,000 ($20) | one UTC day |
| `per_month_micros` | 30,000,000 ($30) | one UTC calendar month: the AI bill |
| `max_pages` | 20 | web pages one forecast may fetch |

**What is counted (issue #657).** A model call costs the tokens its reply says it
used, at the published rates in `provider_transport.token_prices`. A web search
the research model makes costs `forecast.research.search_price_micros` ($0.01,
what both AI vendors publish) on top of its tokens. A replayed run costs nothing,
and neither does a call the provider refused, such as one with a wrong key. A reply
that couldn't be used costs the tokens it reports. Two cases are counted high on
purpose, because the real cost can't be known: a call that never got an answer is
counted at that provider's list price ($0.30 for research, $0.20 for the
counterargument), and a reply with no token counts at $1.
Rows written before this change booked a flat $3.00 per loop forecast, and count
against the month they were written in.

**The month stops early, not late.** A forecast is refused once what is left of
the month is less than that forecast could cost: $2.60 for `windbreak forecast`,
`per_forecast_micros` for the loop. So spending ends a little under the limit.
The note then says "this month's AI spending limit is reached", everything else
keeps running, and forecasts start again on the first of the next month (UTC).
To change the limit, edit `per_month_micros` in your configuration. Set a limit
with each AI provider as well: this one only knows what windbreak spent.
`windbreak forecast` logs `AI spending this month: X of Y micros` after each run.

**When a market is forecast again (issue #658).** The loop beats every few
seconds, but it asks the AI about a market only when it first picks it, then after
a day, or sooner if the price moves five points. Every other beat decides again
from the forecast it has, for up to an hour ([SPEC §8.4](../plans/SPEC_v3.md)).
Change either under `forecast.refresh`:

| Setting | Default | What it means |
| --- | --- | --- |
| `every_hours` | 24 | how long until a market is due again |
| `price_move_pips` | 500 (five points) | how far its price must move to be due sooner |

The month's money is spread too. Once a day has spent its share, or the month is
ahead of an even pace, a market that is due waits, and a `ForecastPutOff` row says
so once a day: `due_because` is `first`, `schedule` or `price_move`, and
`share_micros` is what today could spend. If markets wait most days, the monthly
limit buys fewer forecasts than the screen finds markets for: lower
`screener.max_candidates_per_tick`, raise `every_hours`, or raise the limit.

If the AI doesn't answer, the market is asked about again an hour later, with
`due_because` set to `retry` (issue #673).

A live forecast takes minutes, so it is made beside the loop, one at a time (issue
#670). The beats go on, and so does the off switch. The first beat after the answer
is in fetches a fresh price and decides on that. `windbreak kill` doesn't interrupt
a question that was asked, because it is charged for either way: its answer and its
cost still go on the ledger, and nothing is bet on it. A normal stop (`Ctrl-C`,
SIGTERM, `--max-beats`) ends the loop at once, but the process waits for that answer
before it exits. If something kills the process sooner, what that one forecast cost
is missing from the ledger, though not from the AI company's bill.

A restart buys nothing twice. The loop reads back when it last asked about each
market, and the whole of any forecast that still stands from its
`ForecastRecorded` row.

Three events name the three ways a run can be halted:

- `BUDGET_MONTH_EXHAUSTED` -- `ResearchBudget.ensure_day_open` halts a run
  **before any research is attempted** when the UTC month has no room for it;
  raises `MonthlyBudgetExhaustedError`.
- `BUDGET_DAY_EXHAUSTED` -- `ResearchBudget.ensure_day_open` halts a run
  **before any research is attempted** once the current UTC day's cumulative
  spend is at or above the per-day ceiling; raises `DailyBudgetExhaustedError`.
- `BUDGET_FORECAST_EXCEEDED` -- `ResearchBudget.charge_forecast` charges a
  single forecast's cost into the day bucket **first** (so a breaching
  forecast still counts against the day), then raises
  `PerForecastBudgetExceededError` only if that forecast's own cost *strictly
  exceeds* the per-forecast ceiling (an exactly-equal cost passes).

Since issue #442 a further row is written on the *successful* path too:

- `ResearchSpendRecorded` -- one ledger row per charge, carrying `utc_day`,
  `market_ticker` and `cost_micros`. Nothing halts on it; it exists so the
  day's spend is durable (see "Changing the daily research ceiling" below).

The day bucket is keyed by the run's UTC calendar date
(`datetime.astimezone(UTC).date().isoformat()`) -- it resets, not decays, at
each UTC midnight; there is no manual reset lever and no partial-day rollover.

When a day or forecast error is raised: check which UTC day is exhausted (the error's
`utc_day` field) and how much was spent (`spent_micros`/`cost_micros` vs.
`budget_micros`); a day-exhaustion halt clears itself automatically at the
next UTC midnight, while a per-forecast breach is a signal to look at that
one forecast's research cost (an unusually expensive research stage, a
runaway page-fetch loop bounded by `max_pages`, etc.) rather than the whole
day's spend.

**How the loop enforces this (issue #339).** `build_paper_deps` constructs
**one** `ResearchBudget` per process from `config.forecast.budget` and carries
it on `PaperTickDeps`, so its per-UTC-day spend bucket accumulates across every
tick that bundle runs. There is deliberately no `budget` parameter on
`build_paper_deps`: config is the single source, so there is no injection door
through which an unlimited or absent budget could arrive.

A halted market appends exactly one `ResearchBudgetHalted` ledger row (component
`scheduler`) carrying `halt_kind` (`per_day`, `per_month` or `per_forecast`), `utc_day`,
`spent_micros`, and `budget_micros`. The tick then **skips that market's
forecast, select, and approve stages and stops walking its remaining
candidates**, but still emits its heartbeat, equity sample, positions snapshot,
and weekly report -- so a budget-halted loop stays observably alive and flat
rather than dying. No `ForecastCreated` row is fabricated for a market where the
forecast engine never ran; in a hash-chained audit ledger an honest gap beats an
invented record.

**What a halt actually leaves on the ledger.** The halting market and the
markets behind it leave *different* shapes, so read them separately:

| Market | Rows present | Rows absent |
| --- | --- | --- |
| Forecast before the halt | `ScreenDecisionRecorded`, `MarketSnapshotRecorded`, `ForecastCreated`, `SelectorDecisionRecorded`, `ExchangeStatusObserved` | — |
| **The halting market** | `ScreenDecisionRecorded`, `MarketSnapshotRecorded`, then the tick's `ResearchBudgetHalted` | `ForecastCreated`, `SelectorDecisionRecorded`, `ExchangeStatusObserved` |
| **Every candidate after it** | `ScreenDecisionRecorded` only | `MarketSnapshotRecorded`, `ForecastCreated`, `SelectorDecisionRecorded`, `ExchangeStatusObserved` |

The halting market keeps its snapshot because the tick ledgers the book before
the forecast stage can halt. The markets behind it are never run at all, so
they lose their snapshot too -- do **not** expect a `MarketSnapshotRecorded` for
them. What they keep is their screen verdict, because the screen covers the
whole candidate set before the walk begins: the ledger says such a market was
examined and found eligible, and says nothing further about it.

Both shapes are pinned as exact golden row sequences in
`tests/integration/test_paper_universe.py`, so this table is checkable rather
than prose that can drift.

**How many forecasts one tick can buy (issue #345).** A tick no longer forecasts
one hardcoded ticker: it screens the venue's market universe and forecasts up to
`config.screener.max_candidates_per_tick` of the markets that pass (default
`3`). The screen itself is free -- the four §16 filters are integer comparisons
over market metadata and a book, with no model calls -- so it is the *candidate
bound*, not the screen, that caps a tick's research bill at
`max_candidates_per_tick x per_forecast_micros`. At the defaults that is $13.98,
so a single tick cannot plan to spend more than a day. Raising
`max_candidates_per_tick` without raising `per_day_micros` simply moves the
day's halt earlier in the day; a value below `1` is refused at startup by
`build_paper_deps`.

Markets the walk did not reach get **no** `ScreenDecisionRecorded` row. That is
deliberate: the ledger states which markets were examined and does not claim a
verdict on markets the tick never looked at.

**The daily and monthly limits are the only governors of research spend (issue #483).**
The entry gate used to subtract a forecast's whole research cost from the net
edge of a fixed 1.00-contract probe. A binary contract's gross edge over one
contract cannot exceed 1,000,000 ppm and the charge then was 3,000,000 micros, so
`net_edge_min` was arithmetically unreachable for every market at every price
-- spend was held near zero by an accident, not by a policy. The owner's
2026-08-10 decision removed that subtraction and moved governance here. Read
that as an operational fact: these two numbers are what stand between an
unattended loop and its LLM bill.

**Caveat -- a negative ceiling now aborts startup.** The YAML loader applies no
range checks, so a negative value for any of the four
reaches the composition root intact and `ResearchBudget` rejects it with a
`ValueError` while `--paper` is starting. That is the intended fail-closed
outcome: a loop that cannot determine its ceiling must not run. A **zero**
ceiling is legal and means "immediately exhausted" -- it silently halts all
research, which is fail-closed but easy to mistake for a hung loop.

### Changing the daily research ceiling (issues #442, #483)

There are three levers, in increasing order of immediacy. **The ledgered one
wins**, and it is the only one that works without a restart.

**1. Configuration (persistent default).** Edit
`config.forecast.budget.per_day_micros` in the YAML you pass to `--config`.
Takes effect on the next process start.

**2. Invocation argument (per-run default, no file edit).**

```bash
windbreak run --process pipeline \
  --research-per-day-micros 40000000 \
  --config /path/to/windbreak.yaml \
  ...
```

Overrides the configured value for that run and nothing else -- the
per-forecast ceiling and the page cap are untouched. A negative value is
refused by the argument parser before anything is composed.

**What startup logs, exactly.** With `--ledger-path` supplied, `windbreak run`
*folds the ledger* and reports the ceiling genuinely in force, together with the
source that won:

```text
research per-day ceiling <N> micros source=<source>
```

| `source=` | Means |
|---|---|
| `set-research-budget` | A ledgered `ResearchBudgetCapSet` row is present, and by the precedence rule below it wins. `<N>` is that row's ceiling. |
| `--research-per-day-micros` | No cap row on the ledger; the invocation argument is in force. |
| `configuration` | Neither; the YAML value (or its default) is in force. |
| `unreadable-ledger` | This ledger's research rows cannot be folded. `<N>` is `0` and the loop will halt every market on the budget -- see [the malformed-row section](#a-malformed-research-row-is-not-terminal) below. |

Do not infer the ceiling from the flag you typed. Before this was fixed the log
printed the flag's own value and named the flag even when a `set-research-budget
--per-day-micros 0` row was in force, which is wrong in the permissive
direction on a spend brake. Without `--ledger-path` there is no ledger to fold
and no loop that could read one, so the flag or the configuration is reported.

**3. The ledgered verb (runtime, no restart).**

```bash
windbreak set-research-budget \
  --ledger-path /var/lib/windbreak/ledger.db \
  --per-day-micros 40000000 \
  --note "Fed week: raising the ceiling through Friday"
```

Appends one `ResearchBudgetCapSet` row to the hash-chained ledger. The running
loop re-reads the ledger at the head of **every tick**, so the new ceiling is in
force on the next beat -- no restart, no source change, and the change is
recorded tamper-evidently rather than living in a shell history.

- **The latest row wins**, in both directions. Lowering after raising works, and
  vice versa. Two rows can never "conflict": a ceiling is an instruction, not
  evidence, so a later instruction simply supersedes an earlier one and nothing
  this verb writes can ever stop a tick. (Contrast `ingest-resolution`, which
  *does* refuse a contradicting append -- a settled outcome is evidence.)
- **A ledgered row beats `--research-per-day-micros`, which beats the config
  file.** The invocation argument is a startup default; the verb is a runtime
  instruction. To go back to the configured value, run the verb again with it.
- `--per-day-micros 0` is legal and means **stop all research spend**. Use it
  when a cost anomaly is under investigation: it halts spending on the next
  tick while the loop stays observably alive, screening, reconciling, and
  reporting. Undo it by running the verb again with a positive ceiling.
- `--note` is required, recorded verbatim, and **never compared against
  anything**. Rewording it can never make two changes disagree.
- A refused call (blank note, negative ceiling) writes nothing at all: exit 1
  for the former, argparse's exit 2 for the latter, and the ledger is left
  byte-for-byte unchanged.
- **`--ledger-path` must name an existing ledger.** The verb refuses to create
  one, with exit 1 and no file written. A typo'd path used to *succeed*: a fresh
  database was created, the row landed at sequence 1, the log read `research
  per-day ceiling set to 0 micros sequence=1`, the exit code was 0 -- and the
  running loop, reading the ledger it was started with, never saw the cap. On
  the verb whose purpose is to stop money that is a fail-open, so it is now an
  error. Retype the path and re-run; nothing needs undoing. A path naming a
  *directory* is refused the same way, with exit 1 and a message, rather than an
  `sqlite3.OperationalError` traceback.

**The day's spend now survives a restart (issue #442).** `build_research_budget`
folds this ledger's `ResearchSpendRecorded` rows into the day counter the
process opens with, at startup *and* at the head of every tick. Before that, day
spend lived only in process memory: with `restart: unless-stopped` in
`deploy/docker-compose.yml` and `Restart=on-failure` in every
`deploy/systemd/*.service`, the per-day ceiling was really a **per-process**
ceiling and the process count per day is unbounded. It is now genuinely per-day,
across crashes, deploys and manual bounces, and across two processes sharing one
`--ledger-path`.

Two consequences worth knowing before an incident:

- **A malformed research row halts research, not the loop.** See the next
  section -- it is the one shape of ledger damage this machinery can meet, and
  what it does is worth reading before you meet it.
- **The boundary is UTC, not local.** A day rolls over at 00:00 UTC. A local
  midnight does not reset anything, and a UTC midnight does even when the local
  date has not changed. `tests/scheduler/test_research_spend_durability.py`
  pins both directions under a fixed UTC-05:00 process timezone, because CI runs
  UTC and would not see the difference.

### A malformed research row is not terminal

Both folds fail **closed**: a `ResearchSpendRecorded` or `ResearchBudgetCapSet`
row they cannot read is refused, never skipped, because a skipped charge would
undercount the day and re-open a ceiling that should be shut. Neither the budget
writer nor `set-research-budget` can produce such a row -- both validate before
appending -- so it can only arrive from a schema migration or a tool windbreak
did not write. A row also counts as unreadable if its `payload_schema_version`
is not one this build knows how to read.

**What that refusal does, and deliberately does not do.** It fails closed on the
*spend*, not on the process:

- The loop **composes and beats normally**. Heartbeats, equity samples,
  positions snapshots, the verification cycle, reconciliation, reporting and --
  the one that matters -- **kill-file handling all keep working**.
- The research budget opens with a **ceiling of `0`**, so every market halts on
  the budget and ledgers a `ResearchBudgetHalted` row (`halt_kind: per_day`,
  `spent_micros: 0`, `budget_micros: 0`). No research money is spent.
- The cause is logged as a `CRITICAL` on **every tick**, naming the offending
  key and the row's `sequence_number`: `research spend history unreadable,
  opening a zero ceiling: ...`.
- `windbreak run` reports `source=unreadable-ledger` at startup, so the ceiling
  the log states is the ceiling the loop will actually enforce.

This is a deliberate reversal. Letting the refusal escape stopped
`build_paper_deps` from composing at all, which under the `restart: unless-stopped`
of `deploy/docker-compose.yml` and the `Restart=on-failure` of every
`deploy/systemd/*.service` is an unbounded crash loop -- over a row that cannot
be removed from an append-only hash-chained ledger. **A loop that cannot start
cannot honour a kill file.** A loop that runs with research disabled can, and
can be watched, reconciled and killed while you fix the ledger. Disabling
research is the strictest possible answer to "I cannot tell what this day has
spent"; refusing to run is a strictly worse one.

**Recovery.** The row cannot be deleted: the chain is append-only and
hash-linked, and there is deliberately no verb that edits it. The recovery is to
start the loop against a **fresh `--ledger-path`**, accepting that the new
ledger's day counter starts at zero (so set the day's ceiling accordingly with
`set-research-budget` before resuming, if the old day had already spent). Retain
the damaged ledger for the audit trail. Until you do any of that, the loop is
safe, loud, killable, and spending nothing on research -- which is why this is a
decision you make on your own schedule rather than an outage.

### Add / remove a provider

**Adding** a provider to the canary battery:

1. Add its entry to the canary `--spec-file` JSON's `"providers"` list:
   `provider`, `questions` (one `{"question_id", "prompt", "reference_ppm"}`
   object per reference question), and `pinned_versions`.
2. Record and validate its first live observation once, in record mode (see
   [Rotate provider keys](#rotate-provider-keys) above for the key-export
   step) -- this is the only "recording" step provider canaries have; it is
   distinct from, and does not use, the LLM vote-ensemble cassette recorders
   (`scripts/record-cassettes.sh`, `scripts/record-research-cassettes.sh`,
   issues #191/#192), which record a different surface (ensemble-member vote
   completions, not provider canary endpoints):

   ```bash
   scripts/run-canaries.sh --record \
       --spec-file provider_canaries.record.json \
       --ledger-path var/ledger.db
   ```

3. Run the full battery in (the default, offline) replay mode and confirm the
   new provider's line reads `canary=OK`:

   ```bash
   scripts/run-canaries.sh --spec-file provider_canaries.json --ledger-path var/ledger.db
   ```

4. Confirm it appears:

   ```bash
   windbreak rebuild --ledger-path var/ledger.db --output-dir var/read-models
   ```

   then check `var/read-models/canary_status.json` for the new `"provider"`
   entry, or hit the dashboard's provider panel, or check the weekly
   report's `## Providers` section (`windbreak.reports.providers`'s
   `provider=<p> resolved=<n> ...` line) once that section is wired to real
   data (see the known limitation below).

**Retiring** a provider:

1. Remove its entry from the `--spec-file` so future battery runs stop
   appending fresh verdicts for it.

**Known limitation -- retirement leaves a stale, not an absent, entry.** The
`canary_status.json` fold (`canary_status_read_model`) is append-only and
keeps the LATEST verdict per provider ever ledgered; there is no tombstone or
removal event. A retired provider's last verdict therefore stays visible in
`canary_status.json` and on the dashboard's provider panel indefinitely --
"confirm it is gone" is not literally achievable with today's tooling.
Instead, treat a `canary_status.json` or provider-panel entry whose
`created_at` predates the retirement date as the retirement signal, until a
future retirement/tombstone mechanism ships. Similarly, the weekly report's
`## Providers` section (`windbreak.reports.providers.render_provider_lines`)
is a real, unit-tested renderer, but no production composition root supplies
its `provider_lines` argument yet (`windbreak/scheduler/loop.py` writes the
PAPER-loop's weekly report via the plain `maybe_write_weekly` stub path, not
`windbreak.evaluation.report.generate_weekly_report`) -- so today the weekly
report's `## Providers` section always renders its `No data yet.` fallback,
regardless of what the ledger holds.

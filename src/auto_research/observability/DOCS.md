# `auto_research.observability` — tracing & cost

## Purpose
Wires every LLM call through LangSmith for tracing and records per-call token
counts and dollar cost. Cost-tiering is a design pillar
([CLAUDE.md §6](../../../CLAUDE.md#6-config-driven-model-registry)), so visibility
into per-role spend must exist from day one. Also houses `plot_run.py` (per-run Gantt + cost pie)
and `usage.py` (cumulative spend rollup CLI).

## Architecture
- `tracing.py` — wraps provider calls from `ModelHandle.call()`. If `LANGCHAIN_TRACING_V2=true`, it
  uses LangSmith `traceable()` with role/member/provider/model + `ls_provider`/`ls_model_name`
  metadata, and after the call attaches `usage_metadata` (LangSmith-standard token shape, incl.
  cache/reasoning) plus our computed `cost_usd`/breakdown to the run — so the LangSmith dashboard
  shows spend even for models its own price map doesn't know ([I5]). Attachment is best-effort and
  never fatal. When tracing is off, it runs the provider call directly. Either way it records the
  call's cost on the run's cost meter.
- `costs.py` — prices normalized provider `ModelUsage` into a `CallCost` and accumulates it on a
  run-scoped `CostMeter`, which records **one `cost.call` monitor event per call** and stamps its
  running total on every monitor event (`cost_usd_total`). **The monitor JSONL is the only cost
  record** ([J1]): recording and replay read the same file, so per-run attribution is intrinsic and
  two logs cannot drift. The pre-2026-07-29 `<runtime_dir>/cost_ledger.jsonl` — a single run-blind
  cumulative file — is gone.
  The meter is found through a `ContextVar` (`install_cost_meter` / `current_cost_meter`) because
  the cost chokepoint sits far below any run object; tasks spawned after installation share the
  same meter. A call with **no** meter installed (a probe script, an isolated live test) runs
  unchanged and is simply not accumulated.
- **The coder's Agent-SDK spend is included.** The tool-authoring coder is a separate process making
  its own API calls, so it never passes through `ModelHandle.call`; its `ResultMessage` reports a
  *session-cumulative* dollar figure, which `CostMeter.record_session_total` folds in as a per-turn
  delta (`price_source="claude_sdk"`, no token attribution of ours). Before this it was invisible to
  every total — historically the largest unaccounted line (~$9 in one observed session).
- `prices.py` — **prices come from aggregated online sources** (user ruling 2026-11-30), resolved
  once per run by the launch item `model_prices` (`check_model_prices`, a no-LLM check before
  `member_media`, the one paid check):
  1. **models.dev** (`https://models.dev/api.json`, provider-keyed, USD per MTok) first;
  2. **litellm's live map** (the GitHub `model_prices_and_context_window.json` litellm itself
     fetches, per-token rates; the native key without a provider prefix, so no regional or reseller
     row) second;
  3. the member's **`priceMTk`** in `config/models.yaml` last, warned.
  Each source is fetched once at launch (both at once, in a thread, so the run's event loop is never
  held) and kept in `<runtime_dir>/prices/<source>.json` with `<source>.meta.json` (URL, UTC fetch
  time); a failed fetch, or a body not shaped as that source's price list, uses that copy, warned
  with its age; with no copy the source is skipped, warned. A source entry without both an input and
  an output rate above zero is absent (a known id with no rates would book at zero and shadow the
  next source; `qwen3.7-plus`, 2026-08-19); a cache rate a source omits is derived from input, 0.1x read and 1.25x write, and
  one it states as 0 is kept (not charged). Rates both sources state that differ by more than 5% of the booked one are a launch
  warning naming both values; the booked source does not change.
  **A provider priced by time of day** (`PEAK_PRICED`: DeepSeek, its pricing page cited in code)
  books the highest rate its sources give, per rate (models.dev lists DeepSeek's off-peak rates,
  litellm its peak ones; main's ruling: never undercount), source `models.dev+litellm`, and is not
  cross-checked (its sources list different hours; the launch line says so, a note). When only one
  source prices such a model the launch warns that its rate may be below the peak.
  Long-context tiers (models.dev `tiers`, litellm `*_above_272k_tokens` keys for GPT-5.6) are not
  applied: a call is booked at the base rate.
- **The run's prices are recorded and booked:** the launch item binds the `PriceBook` to the run's
  meter (`CostMeter.bind_prices`), which records it once as `cost.prices` (every model's four rates
  per MTok, the members naming it, its source and the copy's fetch time, the sources' URLs and
  times, notes, warnings). `token_rates_for(config)` returns the bound book's rates for the
  member's (provider, model): every call of the run is booked at them (`price_source` names the
  source). A resume binds the last `cost.prices` line of a started run's ledger
  (`CostMeter.seed_from_ledger`, holding a `run.start`) and the launch item then fetches nothing; a
  run launched before this record resolves afresh at its resume. Outside a run (a probe, a test, a
  replay script) and for a model the book does not hold, `token_rates_for` reads the cached copies
  (never fetching), then `priceMTk`. Missing rates → 0, warned (tokens still recorded).
- litellm is still imported, lazily, for `context_window_for` (its `max_input_tokens`), with
  `LITELLM_MODE=PRODUCTION` set first, so its import loads no `.env` (it does in its default
  `DEV` mode, `litellm._process_defaults`); our keys come from `env.py` alone (user ruling
  2026-12-02).
- `usage.py` — rolls up `cost.call` events across monitor ledgers (`<runtime_dir>/runs/*/monitor.jsonl`
  plus `<runtime_dir>/monitors/*.jsonl` by default) and reports total + by provider/model/role/day,
  optionally by run, with an optional `--since` cutoff. Rows are de-duplicated on
  `(run_id, sequence)` so a ledger copied to `logs/dev` is never counted twice. Answers "how much
  have I burnt" without a provider admin panel; it is an **estimate vs. list prices** (cannot
  reconcile to a negotiated bill, which needs an admin key).
- `plot_run.py` — the cost pie reads the run's recorded `cost.call` events when present (true
  member/model/cost, coder sessions included) and falls back to its pair-matched token estimate for
  logs written before cost events existed.

## Interfaces / Contracts
- Every `ModelHandle.call()` records its cost on the current run's meter after the provider returns
  (no meter installed → no cost record, the call is unaffected).
- LangSmith tracing is opt-in via environment (`LANGCHAIN_TRACING_V2=true`) so
  offline tests and local calls do not block on tracing network behavior.
- `cost.call` event payloads contain no prompt or response text. They include role, member,
  provider, model, the five token classes, per-class + total dollar cost, and `price_source`.
- Spend rollup: `python -m auto_research.observability.usage [--since YYYY-MM-DD] [--jsonl PATH]
  [--ledger-dir DIR] [--runs] [--top N]` — total, by provider/model/role/day (+ by run with
  `--runs`); sums each event's stored `total_cost_usd` (so it is correct whatever the prices are at
  rollup time).
- A run's ledger holds one `cost.prices` line (level 3) before the paid launch check: the rates every
  call of the run is booked at (a run launched before 2026-11-30 gets its line at its resume).
- Residuals: a model the run's book does not hold (only one outside `models.yaml`) is booked from the
  cached copies, at rates no ledger line records; members sharing a (provider, model) share the first
  member's `priceMTk` fallback; no test drives the price item through `run_research` (the resume
  harness skips it: it fetches over the network).
- Live LangSmith verification is opt-in:
  `pytest tests/test_live_langsmith.py --live -s`.
  It sends a short poem prompt to each unique configured model call, creates
  LangSmith traces, installs a meter over a throwaway monitor, prints the `cost.call` rows it
  produced, and writes timestamped response/cost logs under `logs/dev/step-3/`.
- Runtime LLM agents must not read this `DOCS.md`; this module only records
  runtime metadata emitted by provider calls.

## Dependencies
- External: `langsmith`, `pydantic`, `litellm` (lazy-imported, context windows only); the network
  at launch (models.dev, raw.githubusercontent.com), through the standard library, `matplotlib`/`pyyaml`
  (`plot_run.py` only).
- Internal: hooks into `auto_research.models` via `ModelHandle.call()`.

## Dictionary-level reference
- `TokenRates(input, output, cache_read, cache_write: float, source: str)` — resolved per-token USD
  rates for one model; `source` is `models.dev`, `litellm`, `config` or `models.dev+litellm`.
- `token_rates_for(config: RoleModelConfig) -> TokenRates` — the rates a call of `config` is booked
  at: the run's bound book, else the cached source copies, then `priceMTk`.
- `prices.SOURCES` — `(name, URL)` in priority order; `prices.PRICES_EVENT` (`"cost.prices"`);
  `prices.DISAGREEMENT` (0.05); `prices.PEAK_PRICED` (`{provider: pricing page}`);
  `prices.MODELS_DEV_PROVIDER` (`dashscope` → `alibaba`).
- `prices.SourceCopy(url, fetched_at, fresh)`, `prices.ModelPrice(provider, model, members, input,
  output, cache_read, cache_write, source, fetched_at)` (USD per MTok), `prices.PriceBook(prices,
  sources, notes, warnings)` with `.lookup(provider, model)` and `.summary()`.
- `prices.check_model_prices()` — the launch item (async; raises `PreflightWarning` with the warnings).
- `prices.resolve_prices(members, fetch=)` / `prices.price_book(members, loaded, warnings)` /
  `prices.load_sources(fetch=)` / `prices.source_rates(name, data, provider, model)` /
  `prices.config_rates(priceMTk)` / `prices.configured_members()` / `prices.cache_dir()` /
  `prices.litellm_candidates(provider, model)` / `prices.unbound_price(member)` — the resolution steps.
- `CallCost(role, member, provider, model, input_tokens=0, output_tokens=0, cache_read_tokens=0,
  cache_write_tokens=0, reasoning_tokens=0, input_cost_usd=0, output_cost_usd=0,
  cache_read_cost_usd=0, cache_write_cost_usd=0, total_cost_usd=0, failed_attempt=False,
  price_source="config", billed="api")` — one priced call; the payload of a `cost.call` monitor event;
  `failed_attempt` marks a call that raised after the vendor billed tokens (booked from its
  `billed_usage`); `billed` who pays (row AUTH): `api`, or `subscription` for an official agent
  harness on its vendor's login (`models.logins`), its figure still the runtime's own report. Every field defaults, so a payload from
  another build still validates. `price_source` is a `TokenRates.source` or `claude_sdk`.
- `runtime_data_dir() -> Path` — re-exported from `auto_research.env`.
- `cost_for_call(role, config, usage) -> CallCost` — prices each non-overlapping token class via
  `token_rates_for`; `reasoning_tokens` carries no separate charge.
- `CostMeter(run_id="", monitor=None)` — run-scoped accumulator. `.total_usd` / `.calls` /
  `.snapshot()` read the running state; `await .record_call(role, config, usage, *,
  failed_attempt=False, billed="api") -> CallCost` prices and records one provider call; `await .record_session_total(role, member, provider, model,
  session_id, cumulative_usd, billed="api") -> float` folds an externally-priced session's cumulative figure in as
  a delta (the coder's Agent SDK) and returns it. Recording is best-effort — a monitor fault never
  breaks a model call ([J2]). `.prices` (the bound `PriceBook` or `None`); `await
  .bind_prices(book)` binds and records `cost.prices`.
- `install_cost_meter(run_id="", monitor=None) -> CostMeter` / `current_cost_meter() -> CostMeter |
  None` — install the meter for this run / read the installed one. Install seeds the meter from the
  monitor's existing ledger (`CostMeter.seed_from_ledger`), so a **resumed** run keeps counting from
  what it had already spent instead of restarting at $0.00 mid-ledger, and binds the prices a started
  run's launch recorded.
- `traced_model_call(role, config, provider_call) -> ModelResponse` — optional LangSmith tracing
  (with usage/cost annotation) + cost recording on the run's meter; a call that raises carrying
  `billed_usage` (an answer our extraction refused, a stream that failed after it started) is
  booked as a failed attempt, then re-raised.
- `usage.default_sources(data_dir=None)` / `usage.load_cost_records(paths, since=None)` /
  `usage.render_report(rows, since, top, by_run=False)` — rollup helpers behind the
  `python -m auto_research.observability.usage` CLI.

## Changelog
Compacted 2026-08-05, again 2026-09-24 and 2026-10-19 (every entry); detail in git history.

- 2026-05-26 -> 2026-06-12 — LangSmith tracing, cost ledger, config pricing, runtime data dir, `plot_run.py`.
- 2026-07-22 — [I5] litellm-first pricing (`token_rates_for`/`TokenRates`, `price_source`), `usage.py`.
- 2026-07-29 -> 2026-08-19 — [J1] `CallCost`/`cost_for_call`/`CostMeter` (`cost.call`) replace
  `CostLedgerEntry`/`cost_entry_for`/`append_cost_entry`/`cost_ledger_path`; `record_session_total`,
  `load_cost_records`, `CostMeter.seed_from_ledger`; `_rates_from_litellm` ignores zero rates.
- 2026-09-09 -> 2026-10-06 — N6 `traced_model_call` keeps `billed_usage`; F22 `usage.default_sources`.
- 2026-10-18 — [B5] `costs.context_window_for(config)`.
- 2026-11-05 — Live tests are opt-in by the `live` marker and `--live` (`tests/conftest.py`, user ruling); the per-file `AUTO_RESEARCH_LIVE_*` switches retire.
- 2026-11-30 — `CostMeter._add` stamps `cost.call`'s data with `instance`, the unit instance whose turn made
  the call (`monitor.events.CURRENT_INSTANCE`; a coder's or co-lead's call: its holder's), absent outside
  every turn (main's ruling; `monitor.metrics` sums spend per instance and subtree).
- 2026-11-30 — Row 6a M (main's ruling D2): `plot_run.py`'s lanes and pie group by the billed model role, labelled so (a unit may run another role's member, row 6a M); per-unit spend is `monitor.metrics`' by instance.
- 2026-11-30 — Prices from aggregated online sources (user ruling): `prices.py` (models.dev, then litellm's live
  map, then `priceMTk`; fetched once at launch by preflight `model_prices`, cached under `<runtime_dir>/prices/`,
  recorded as `cost.prices`, a resume binding the record); `CostMeter.prices`/`bind_prices`; `token_rates_for`
  reads the bound book; DeepSeek booked at its sources' highest (peak) rate, not cross-checked (main's ruling);
  `_rates_from_litellm` and `_rates_from_config` deleted.
- 2026-11-30 — Review fixes: the two fetches run at once in a thread; a body not shaped as the source's price list
  is a failed fetch; an entry needs both input and output; a peak-priced model one source prices is warned.
- 2026-12-02 — Row M1 round 2: `CallCost.failed_attempt` (`record_call(..., failed_attempt=)`, set by `traced_model_call` for a call booked from `billed_usage`); `LITELLM_MODE=PRODUCTION` before litellm's first import.
- 2026-12-05 — Row AUTH: `CallCost.billed` (`api` | `subscription`), passed by `record_call` and
  `record_session_total` from the credential a harness process runs on.

# `auto_research.observability` — tracing & cost

## Purpose
Wires every LLM call through LangSmith for tracing and records per-call token
counts and dollar cost. Cost-tiering is a design pillar
([CLAUDE.md §6](../../../.claude/rules/models.md#6-config-driven-model-registry)), so visibility
into per-role spend must exist from day one. **Billing belongs to an external service** (user rulings
2026-12-02): dollars are litellm's cost functions over the vendor's own usage object, or Claude Code's
own figure for its processes; no price arithmetic is ours. Also houses `plot_run.py` (per-run Gantt +
cost pie) and `usage.py` (cumulative spend rollup CLI).

## Architecture
- `tracing.py` — wraps provider calls from `ModelHandle.call()`: the call is priced once
  (`cost_for_call`) and, when `LANGCHAIN_TRACING_V2=true`, run under LangSmith's `traceable()` with
  role/member/provider/model + `ls_provider`/`ls_model_name` metadata, the same dollars set on the
  run through LangSmith's documented path, `run.set(usage_metadata=…)`: `input_tokens` (the whole
  prompt), `output_tokens`, `total_tokens`, `input_token_details` (`cache_read`, `cache_creation`),
  `output_token_details` (`reasoning`), `input_cost`, `output_cost`, `total_cost`
  (docs.langchain.com/langsmith/log-llm-trace). Best-effort, never fatal. Either way the cost is
  recorded on the run's meter; a call that raises after billing is booked from its `billed_usage`.
- `costs.py` — `cost_for_call` prices a call: the vendor's usage object (`ModelUsage.vendor`, kept by
  each adapter and runtime) through litellm's usage transformer for its dialect (Anthropic's
  `usage`; an OpenAI-dialect Responses `usage` for OpenAI, DeepSeek, Z.AI, DashScope, Codex units and
  the Codex coder; Gemini's `usageMetadata`), then litellm's `cost_per_token`, at the map litellm
  holds (the run's, bound at launch). litellm applies what the vendor object says: OpenAI's 30-minute
  and 12-hour cache writes, GPT-5.6's long-context tier above 272k input tokens, Anthropic's 5-minute
  and 1-hour writes, DeepSeek's off-peak hours (by litellm's clock at pricing, which is the call's
  end). A usage known only by its counts (a test double) is reshaped into the vendor's object
  (`vendor_usage`) and marked `litellm_counts`; a model litellm refuses is booked `unpriced` at $0
  with its reason (`price_error`), never raised into the call (the launch refuses an unpriceable
  member, so only a model outside the configuration meets this). The result lands in a run-scoped
  `CostMeter`, which records **one `cost.call` monitor event per call** (the vendor's usage object
  included, `usage`) and stamps its running total on every monitor event (`cost_usd_total`). **The
  monitor JSONL is the only cost record** ([J1]). The meter is found through a `ContextVar`
  (`install_cost_meter` / `current_cost_meter`); a call with **no** meter installed (a probe script, an
  isolated live test) runs unchanged and is not accumulated.
- **A Claude Code process prices itself.** A claude-agent-sdk unit and the Claude coder are processes
  making their own API calls; their `ResultMessage` reports a *session-cumulative* dollar figure
  (Claude Code prices every request, its side requests and cache lifetimes included), which
  `CostMeter.record_session_total` folds in as a per-turn delta (`price_source="claude_sdk"`). A
  process that dies before its result has its streamed requests priced by litellm, one row each
  (`units.runtimes.claude_agent_sdk`).
- `prices.py` — which litellm map prices the run. litellm loads its own map at its import (its live
  GitHub map, or the map bundled with the pinned version when the fetch fails or
  `LITELLM_LOCAL_MODEL_COST_MAP` is set; the test suite sets it). The launch item `model_prices`
  (`check_model_prices`, a no-LLM check before `member_media`, the one paid check) takes that map as
  a `PriceMap` (litellm's version, the map's source, URL, revision, ETag, load time and fallback
  reason, from litellm's `get_model_cost_map_source_info`, plus every configured model's entries
  inline), refuses a configured member litellm cannot price (a failure naming it and litellm's
  version) and binds the map to the run's meter; `graph.runtime` records it on `run.start`
  (`prices`). A resume reads it back (`CostMeter.seed_from_ledger`). Every call of the run is priced
  at its model's recorded entry (`PriceMap.entry_for`), handed to litellm's `cost_per_token` as the
  model's information (`requested_model_info_override`), so nothing is written into litellm's map:
  a resume prices exactly as its launch did, and litellm's own reload of its map mid-run (it retries
  a failed fetch on a thread of its own) changes no price of the run. A resume of a run whose
  `run.start` holds no map (launched before 2026-12-02) prices at the map loaded now, warned once. A
  map litellm fell back to is warned.
- litellm is imported lazily through `prices.litellm()`, with `LITELLM_MODE=PRODUCTION` set first, so
  its import loads no `.env` (it does in its default `DEV` mode, `litellm._process_defaults`); our keys
  come from `env.py` alone (user ruling 2026-12-02). `context_window_for` reads its map's
  `max_input_tokens`.
- `usage.py` — rolls up `cost.call` events across monitor ledgers (`<runtime_dir>/runs/*/monitor.jsonl`
  plus `<runtime_dir>/monitors/*.jsonl` by default) and reports total + by provider/model/role/day,
  optionally by run, with an optional `--since` cutoff. Rows are de-duplicated on
  `(run_id, sequence)` so a ledger copied to `logs/dev` is never counted twice. It is an **estimate vs.
  list prices** (cannot reconcile to a negotiated bill, which needs an admin key).
- `plot_run.py` — the lanes and the cost pie read the run's recorded `cost.call` events (true
  member/model/cost, Claude Code sessions included); a log written before `cost.call` (2026-07-29)
  has nothing to chart.

## Interfaces / Contracts
- Every `ModelHandle.call()` records its cost on the current run's meter after the provider returns
  (no meter installed → no cost record, the call is unaffected).
- LangSmith tracing is opt-in via environment (`LANGCHAIN_TRACING_V2=true`) so
  offline tests and local calls do not block on tracing network behavior.
- `cost.call` event payloads contain no prompt or response text. They include role, member,
  provider, model, the five token classes, litellm's prompt-side and completion-side dollars and
  their total, `price_source`, `price_error` and the vendor's usage object (`usage`).
- Spend rollup: `python -m auto_research.observability.usage [--since YYYY-MM-DD] [--jsonl PATH]
  [--ledger-dir DIR] [--runs] [--top N]` — total, by provider/model/role/day (+ by run with
  `--runs`); sums each event's stored `total_cost_usd`.
- `run.start` records `prices` (a `PriceMap` dump) when the launch bound one.
- litellm relied on, documented: `cost_per_token`, `model_cost`; undocumented, held by the version
  pin (`environment.yml`: `litellm=1.110.2`) and `tests/test_litellm_pricing.py` (recorded vendor
  usages against hand totals from the vendors' price pages): `cost_per_token`'s
  `requested_model_info_override`, `get_model_cost_map_source_info`,
  `responses.utils.ResponseAPILoggingUtils.transform_response_api_usage_to_chat_usage`,
  `llms.anthropic.chat.transformation.AnthropicConfig.calculate_usage`,
  `VertexGeminiConfig._calculate_usage`, and (tests only) `_internal_context._billing_time`.
- Residuals: the map is community-maintained (BerriAI), so a wrong entry is caught by no second
  source; a new model can lag the map by days (the launch then refuses its member); Chinese public
  holidays are not in DeepSeek's off-peak windows (booked at peak); per-request server-tool fees
  (Anthropic's web search on our harness) are whatever litellm reads from the usage object; a model
  the run's map does not record (only one outside the configuration) is priced at litellm's map as
  loaded now.
- Live checks: `pytest tests/test_live_prices.py --live -s` (litellm's live map loads and prices every
  configured member; free) and `pytest tests/test_live_langsmith.py --live -s` (traces).
- Runtime LLM agents must not read this `DOCS.md`; this module only records
  runtime metadata emitted by provider calls.

## Dependencies
- External: `langsmith`, `pydantic`, `litellm` (pinned, lazy-imported: pricing and context windows;
  its import fetches its live map from raw.githubusercontent.com), `matplotlib` (`plot_run.py` only).
- Internal: hooks into `auto_research.models` via `ModelHandle.call()`; `models.types.ModelUsage.vendor`.

## Dictionary-level reference
- `prices.PriceMap(litellm_version, source, url, source_revision, etag, loaded_at, fallback_reason,
  entries)` with `.summary()` — the map a run is priced at.
- `prices.litellm()` — the module, imported once with `LITELLM_MODE=PRODUCTION`.
- `prices.LITELLM_PROVIDER` (`google` → `gemini`) / `prices.provider_of(provider)` — litellm's
  `custom_llm_provider` for ours.
- `prices.map_keys(provider, model)` — the keys of litellm's map read for the model.
- `prices.per_million(provider, model) -> (input, output)` — litellm's price per million tokens at a
  small prompt (the spawn tool's model list); raises when litellm cannot price it.
- `prices.price_problem(member) -> str | None` — why litellm cannot price a member.
- `PriceMap.entry_for(provider, model) -> (key, entry) | None` — the recorded entry litellm would read.
- `prices.loaded_map(members) -> PriceMap` /
  `prices.configured_members()` / `prices.check_model_prices()` (the launch item; raises
  `PreflightWarning` with its warnings, `RuntimeError` naming the members it refuses).
- `CallCost(role, member, provider, model, input_tokens=0, output_tokens=0, cache_read_tokens=0,
  cache_write_tokens=0, reasoning_tokens=0, input_cost_usd=0, output_cost_usd=0, total_cost_usd=0,
  failed_attempt=False, price_source="litellm", price_error=None, usage=None, billed="api")` — one priced
  call; the payload of a `cost.call` monitor event. `price_source`: `litellm`, `litellm_counts`, `claude_sdk`,
  `unpriced` (`costs.LITELLM`, `LITELLM_COUNTS`, `CLAUDE_SDK`, `UNPRICED`). `billed` who pays (row AUTH):
  `api`, or `subscription` for an official agent harness on its vendor's login (`models.logins`), its
  figure priced as any call's (Claude Code's own report, or litellm's for a Codex response): the list
  price a subscription covers. A row recorded before 2026-12-02 is read as JSON by the
  ledger's readers, never validated.
- `runtime_data_dir() -> Path` — re-exported from `auto_research.env`.
- `cost_for_call(role, config, usage, prices_map=None) -> CallCost` (at the model's entry in
  `prices_map`, else litellm's map) / `vendor_usage(provider, usage) -> dict` /
  `context_window_for(config) -> int | None`.
- `CostMeter(run_id="", monitor=None)` — run-scoped accumulator. `.total_usd` / `.calls` /
  `.snapshot()` read the running state; `await .record_call(role, config, usage, *,
  failed_attempt=False, billed="api", link=None) -> CallCost` prices one call at `.prices` and records it, marked
  `billed`; `await .record(cost, *, link=None)` records a priced one; `link` (`{group, link}`) joins the `cost.call` data when the coder's harness names the coding link it served; `await .record_session_total(role, member, provider,
  model, session_id, cumulative_usd, billed="api", link=None) -> float` folds a Claude Code session's cumulative figure
  in as a delta. Recording is best-effort ([J2]). `.prices` (the bound `PriceMap` or `None`);
  `.unrecorded_prices` (a resumed run whose `run.start` recorded none).
- `install_cost_meter(run_id="", monitor=None) -> CostMeter` / `current_cost_meter() -> CostMeter |
  None` — install the meter for this run / read the installed one. Install seeds the meter from the
  monitor's existing ledger (`CostMeter.seed_from_ledger`): the spend so far and the recorded map.
- `traced_model_call(role, config, provider_call) -> ModelResponse` — prices the call once at the
  run's map, sets it on LangSmith (when tracing) and records it on the run's meter; a call that raises
  carrying `billed_usage` is priced, set on LangSmith and booked the same way as a failed attempt,
  then re-raised. `tracing.usage_metadata(cost) -> dict` — what LangSmith
  is sent.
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
- 2026-12-02 — Row U1 (user rulings: billing belongs to an external service, litellm alone; the two-source
  and DeepSeek-at-peak rulings retired): `cost_for_call` prices the vendor's usage object (`ModelUsage.vendor`)
  through litellm's transformers and `cost_per_token`; `CallCost` loses `cache_read_cost_usd` and
  `cache_write_cost_usd`, gains `price_error` and `usage`; `price_source` is `litellm`, `litellm_counts`,
  `claude_sdk` or `unpriced`; `CostMeter.record` (was `_add`), `.prices` a `PriceMap`, `.unrecorded_prices`;
  `prices.py` keeps only the map litellm loaded (`PriceMap`, `loaded_map`, `price_problem`,
  `per_million`, `map_keys`, `provider_of`, `litellm`), recorded on `run.start`; `tracing` sends LangSmith
  `run.set(usage_metadata=…)` with the dollars and prices each call once. Deleted: `TokenRates`,
  `token_rates_for`, `_token_rates`, `_litellm_model_cost`, `_litellm_candidates`, `CostMeter.bind_prices`, the
  `cost.prices` line, `prices.SOURCES`/`PRICES_EVENT`/`DISAGREEMENT`/`PEAK_PRICED`/`MODELS_DEV_PROVIDER`/
  `RATES`/`SourceCopy`/`ModelPrice`/`PriceBook`/`cache_dir`/`load_sources`/`resolve_prices`/`price_book`/
  `source_rates`/`config_rates`/`litellm_candidates`/`unbound_price` and the fetch/cache helpers,
  `plot_run`'s pair-matched estimate (`_load_models_yaml`, `_build_rates`, `_calls_from_pairs`).
- 2026-12-02 — Row U1 review fixes: a run's calls are priced at their model's recorded entry handed to litellm as
  its model information (`PriceMap.entry_for`, `cost_for_call(prices_map=)`), nothing written into litellm's map
  (`prices.bind` deleted); a failed attempt reaches LangSmith as the ledger books it (main's ruling B5).
- 2026-12-05 — Row AUTH: `CallCost.billed` (`api` | `subscription`), passed by `record_call` and
  `record_session_total` from the credential a harness process runs on.
- 2026-12-05 — Row AUTH review (#19): `CallCost.billed`'s figure is priced as any call's (Claude Code or litellm), the list price a subscription covers.
- 2026-12-16 — Row R2 (module ui_launch_nav): `CostMeter.record_call`/`record_session_total`/`record` take `link`, whose `group` and `link` join the `cost.call` data (a coder's calls name their coding link); additive, no format bump.

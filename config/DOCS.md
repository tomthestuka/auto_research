# `config/` — runtime configuration

## Purpose
Centralizes all configuration that the running system reads at startup: model
selection (which provider/model members are bound to each agent role group),
default parameters per call tier, runtime data-dir path, and any other knob that
should change without a code edit.

Per [§3](../CLAUDE.md#3-coding-agent-contract-read-this-every-session) and
[§6](../.claude/rules/models.md#6-config-driven-model-registry) of the project `CLAUDE.md`, **no
model identifier appears in source code**. Role-to-provider bindings, model
identifiers, role-group memberships, and per-call parameters live here.

## Architecture
Each concern is a single YAML file in this directory. Code in
`auto_research.models` and downstream modules loads the YAML, validates it against
a Pydantic schema, and hands the resolved object to whoever needs it. Adding a new
role or swapping a provider is a YAML edit; no Python change.

**Machine-local config vs. tracked templates.** `models.yaml` and `code_gate.yaml` are
machine-independent and tracked. The machine-specific file — `orchestration.yaml` — is **gitignored**; the repo tracks a `*.example`
template for it. A fresh clone runs
`bash install.sh` (writes the live copies) or copies each `*.example` by hand. The launch
config loader (`config_paths.load_orchestration_config`, step 5 W1) raises a "copy the `.example` / run install.sh" message when a live file is absent.

**This directory is the default, not the only one.** Every reader resolves the files (and `units/`) through
`auto_research.config_paths`, which answers with this directory unless `AUTO_RESEARCH_CONFIG_DIR`
names another. That exists so a process can be run against a whole different configuration — a
different set of model seats, a different toolkit checkout, a different runtime and data
root — without editing anything here, which is what a repeated-trial experiment over the seats
needs. It is an environment variable rather than a parameter because the readers include
subprocesses (the sandbox REPL, the author harness, the gate's test runner) that inherit the
environment and are not all Python.

Two things stay pinned to the repository whatever a run is configured with: the `*.example`
templates, since the installer writes a live configuration *from* them, and `.env`, since an API
key is a property of the machine rather than of the experiment. When overriding, supply every
file and `units/`: a directory missing one is read as that file being absent, which the loaders report as an
uninstalled configuration rather than silently falling back here.

## Interfaces / Contracts
- `models.yaml` — role → non-empty `members` list. Each member has `name`,
  `provider`, `model` and `parameters`; no price (litellm prices every member, below). What a member may be sent (images,
  documents) is its model's entry in `model_capabilities.yaml` (`models.providers.media_capability`,
  Z1d), never a key here; a retired `vision`/`documents` key is refused at load. No member's
  `parameters` names `stream`, `max_tokens` or `max_output_tokens`, refused at load (row M1,
  2026-12-01): every call streams, Anthropic's required output cap is the adapter's constant
  (`models.providers.anthropic.MAX_TOKENS`, 128000, the documented maximum, row CAP; the claude-agent-sdk runtime and compaction's
  output reserve read it too), and no member carries an optional output cap (ruling 2026-09-02:
  a vendor bills what it generated, and a cap only destroys the call that reaches it).
  Loaded and validated by `auto_research.models.registry`. Required roles:
  `reviewer`, `analyst`, `librarian_io`, `coder`, `analyst_colead`, `status_monitor` and
  `overseer` — the full `REQUIRED_ROLES` set, validated at launch. The `analyst` role's members are
  `claude_sonnet_5`, `gpt_5_6` (terra) and `claude_opus_5`; a working analyst runs the first unless
  its seat or spawn names one; the configured topology's coordinating seat names `analyst/claude_opus_5`. Reviewer and
  analyst-tier members **must** be models whose capability entry takes images so figure references
  can be passed at the multimodal boundary (see
  [§7](../.claude/rules/provenance.md#7-schemas--protocols)). The tool-authoring roles: `coder` — the tool author, which names **both a model and the harness
  that drives it** (`harness: claude-agent-sdk | openai-codex`, runtimes by package name; a chat member names none = `auto_research`, plus `base_url`/`key_env` when the vendor is
  not that harness's native one; legal pairings and their documented endpoints are in
  `sandbox/coder/harness.py`, checked at launch by `coder_harness_supported` /
  `coder_harness_available`). Exactly one member: one harness drives one model.
  `analyst_colead` — the tool reviewer, which **must stay decorrelated from the author's
  provider** (the §6/§9.3 invariant, non-Anthropic while the author is Claude), backed by
  GPT-5.5 reasoning xhigh.
- `topology.yaml` (and its tracked `topology.yaml.example`) — the run's default team
  (`schemas.topology.Topology`'s serialized form; step 6a row S, main's ruling S2-8): a run launched with
  no topology runs it (`graph.runtime.configured_topology`). The default topology's three seats
  (`reviewer` the root with the human edge, `librarian_io`, the coordinating `analyst_lead`) with each
  seat's model member named in its edits (`reviewer/claude_fable_5`, `librarian_io/claude_sonnet_5`,
  `analyst/claude_opus_5`), so no member is named in code. Preflight `topology` checks it as the launch
  checks a topology (`graph.runtime.check_topology_file`); a configuration without the file runs the
  config-free `schemas.topology.default_topology` (each seat on its definition's role's first member).
- `orchestration.yaml` — runtime data dir, the run's caps (`max_agents`, `max_depth`, `max_briefs`),
  ReAct/structured retry caps, the toolkit contract (`toolkits:`), `human_envs`, `env_externals`,
  the stores (`stores:`), report settings, authoring caps, compaction keys, the
  raise-to-human channel default + ping timeout. Machine-local (gitignored; tracked as
  `orchestration.yaml.example`).
- `units/<name>.yaml` — one unit definition per file (CLAUDE.md §9.11 q1, ruled 2026-11-18; Phase 3
  step 1; one analyst since step 6a row S): `reviewer`, `librarian_io`, `analyst`, and the opt-in
  `overseer`. Each names its model role,
  prompt file, report type, tool sets, execution, toolkits, coding pipeline and the
  `orchestration.yaml` key of its cap, and its `reach` (step 3: the places it reads and writes, by name,
  and its store role; step 5: `network`, true for every one, and `environments`: every team template
  `all`, the overseer `[]`), and its `grant` (the definitions it may spawn; every shipped team template names all
  three); the unit runs on its `model`, `prompt` and `report` (C3).
  Loaded and validated by `auto_research.units.definitions` (fields, loader and refusals in
  `src/auto_research/units/DOCS.md`); the launch preflight `unit_definitions` and each seat's wiring
  refuse a definition that does not load. An `AUTO_RESEARCH_CONFIG_DIR` override needs its own
  `units/`. These are templates, frozen at runtime (ruling 2026-11-22): each seat of a run runs from
  its own file, `<DATA_DIR>/runs/<run_id>/seats/<instance>.yaml`, seeded at launch from its template and
  the launch's topology (`run_research(topology=)`: each seat its definition and edits). `grant` is the
  unit's allow-list (CLAUDE.md §9.7 Grants): `spawn` the definitions it may spawn (every template: all
  three), `author_tools` the toolkits its coding pipeline may author into (every template `[]`; the
  default topology's coordinating seat `[research_toolkit]` by its edits; at most one, on a report that
  files briefs), optional lower `max_agents`, `max_depth`; a spawned unit's is the one its parent sets
  at the spawn.
- `model_capabilities.yaml` — `provider → model → {images, documents}`, the one source of what a
  model takes (CLAUDE.md §6, Z1d); citations in this file's changelog and the YAML's comments.
- `code_gate.yaml` — the no-fabrication scan lists for the Phase-2 deterministic gate
  (`sandbox/gate.py`, §9.4/§9.5): `hard_fail_vocabulary`, `hard_fail_code_patterns` (RNG),
  `finding_vocabulary` + `finding_code_patterns` (soft flags → co-lead review, not fail).
  The single place a human tunes what the gate rejects vs. flags — no scan constant lives
  in source. Loaded by `gate._code_gate_config()`.

## Dependencies
- Read by: `auto_research.models`, plus any downstream module that needs to
  resolve a role to a provider/model.
- Read at: process start. Hot-reload is **not** a Phase 1 feature.

## Dictionary-level reference
- `models.yaml.roles.<role>.members` — non-empty model group.
- `models.yaml.roles.<role>.members[].name` — stable member name, unique within the
  group, with no `/` or space: a seat's `model` or a spawn's names one member as `<role>/<name>` (row 6a M).
- `models.yaml.roles.<role>.members[].provider` — provider adapter label: `anthropic`,
  `google`, `openai`, `deepseek`, `zai`, or `dashscope`. The last three are served over the
  OpenAI Responses dialect and are refused any role that emits a structured schema, because
  two of them accept the parameter and ignore it (see `models/DOCS.md`).
- `models.yaml.roles.<role>.members[].base_url` — optional endpoint override, for a member on
  a plan-specific host. Defaults to the vendor's documented endpoint.
- `models.yaml.roles.<role>.members[].key_env` — optional API-key variable, when the member
  does not authenticate from that provider's standard `<PROVIDER>_API_KEY`.
- `models.yaml.roles.<role>.members[].model` — provider model identifier.
- `models.yaml.roles.<role>.members[].parameters` — provider-specific keyword
  arguments. OpenAI reasoning uses `reasoning.effort`; Gemini 3 thinking uses
  `thinking_config.thinking_level`.
- `models.yaml.roles.<role>.members[].context_tokens` — optional override of the member's input
  limit in tokens. Unset, the limit is litellm's `max_input_tokens` for the model
  (`observability.costs.context_window_for`; 2026-10-18 it matches the
  provider pages: Claude Fable/Opus/Sonnet 5 1,000,000, GPT-5.6 Sol/Terra/Luna 922,000, GPT-5.5
  1,050,000, Gemini 3.5 Flash 1,048,576). Set it where the usable limit is lower (a vendor that
  truncates silently). The limit sets the window-dependent media ceilings and the compaction
  trigger.
- Compaction has no model role: the fork runs on each seat's own model, with
  `prompts/session_compactor.md` as its instruction (`harness/DOCS.md`).
- `orchestration.yaml.compaction_enabled` (a boolean, code default false, configured true) — the
  runtime's class-based compaction on every vendor (`harness/DOCS.md`; provider server compaction
  is off); `compaction_cache_ttl_s` (seconds by provider plus `default`; configured 300 for
  `anthropic`, `openai` and the default: Anthropic's ephemeral cache lasts 5 minutes, OpenAI's
  in-memory prompt cache 5 to 10 minutes of inactivity) — idle past it, a provider's cache counts
  as cold; `compaction_cold_min_tokens` (default 20,000, Claude Code's microcompact floor; the user
  has not ruled the value) — a cold cache compacts only a prompt at least this large, and a
  turn-boundary compaction calls the fork only for an earlier turn at least this large;
  `compaction_record_cap_tokens` (40,000), `compaction_index_entries` (200),
  `compaction_recent_team_messages` (20) (user rulings 2026-12-01) — the compaction record's bounds:
  the last 200 calls listed one line each (older ones fold into one count line, but those the fork
  needs or cites), the last 20 texts with the team word for word (older ones one line each; the
  human's always whole), and the record at most 40,000 tokens measured at the unit's own characters
  per token. 40,000 fits a long-lived production unit's record with 20 team texts and the human's
  words written twice (measured 2026-12-01: 4 production runs, 41 real records); over it the fork
  is asked for shorter sections, then index lines fold, then the unit fails (`ContextTooLarge`).
  `compaction_texts_lines` (50) and `view_receipt_provenance_lines` (30) and `view_receipt_provenance_origins` (30) (user rulings 2026-12-02;
  small tuning numbers are global settings): the record lists the newest 50 texts shown (reports,
  briefs, answers) and the newest 50 closed coding links one line each, older ones folded into a count
  line (their words stay in the unit's `reports/shown/` files), so a coordinator with many children
  stays under the cap; `view_receipt` lists the newest 30 calls of a result's provenance, then the
  receipt whose own view continues the chain and the origins, so one view stays a few thousand
  tokens. A value that does not read as a whole number takes its default.
- `orchestration.yaml.env_externals` — software outside conda the analysis environment uses,
  `{name: {root, stamps, private}}`: `stamps` are files under `root` hashed into every receipt's
  environment fingerprint; `private: {VARIABLE: separator}` (optional, D19) names a variable whose
  value is `<folders><separator><kept>` and whose first part every process and every call gets as a
  fresh folder of its own (`sandbox.runner.private_folders`), the rest kept. Configured:
  `heasoft: {..., private: {PFILES: ";"}}` — HEASoft tools write learned parameters into the user half
  of `PFILES`, so a shared folder let one call's values reach the next (F23, G4). **An undeclared
  variable gets no isolation**: every process and call then shares the folder the activation names.
  Preflight (`private_variables`) refuses a malformed entry, a reserved name (`AR_PRIVATE_FOLDERS`,
  `PWD`, `MARK`, `HOME`, `PATH`, `TMPDIR`), a variable declared twice (also up to case), and a
  declared variable the toolkit's default environment's activation leaves unset or sets without the
  separator. The
  `.example` ships the `heasoft` line commented.
- `orchestration.yaml.runtime_context_usage_timeout_s` (10) — how long the driver waits for an SDK
  runtime's own context figure (Claude Code's `get_context_usage`, asked as each request is read) before
  the request's own size stands (`env.runtime_context_usage_timeout_s`; row U1, main's ruling B6).
- **Runtime waits** (`orchestration.yaml`, seconds; `env.runtime_timeouts`, read at each wait, a missing,
  malformed or non-positive value taking its default; row S, user ruling 2026-12-01 "small tuning numbers are
  settings"). Each bounds a wait on something that may hang, so a hang becomes a recorded fault, never a hung
  turn; none is a vendor limit:
  - `runtime_interrupt_timeout_s` (30) — a driven turn's wait for its runtime to stop after our interrupt
    (`harness.driven`: an ending turn's settle, the compaction stop, the interrupt's acknowledgement; and
    `units.runtime`'s hold of an accepted `turn_end`'s result on Codex until the interrupt is out). Past it the
    compaction record is written by code alone and the session restarts. The Claude runtime interrupts its CLI
    itself at half of it (a door call still running is then recorded rejected), so the CLI is interrupted
    before the driver gives up (both counted from our interrupt).
  - `runtime_fork_timeout_s` (600) — a compaction fork's answer on an SDK runtime (`Runtime.fork`); past it the
    fork raises and the record is written by code alone (row CX).
  - `claude_hook_timeout_s` (600) — the Claude Code CLI's wait for one of our hooks (`HookMatcher.timeout`): a
    PreToolUse hook waits for the driver to read its request, the Stop hook for the stop policy.
  - `codex_start_timeout_s` (120) — the Codex app-server's start, sign-in and thread open (start, resume,
    seed); a hung start is the unit's recorded fault.
  - `codex_clean_timeout_s` (10) — a Codex session's close waits this for Codex to end its background
    commands, then closes the process (its jail's pid 1 ends them with it).
  - `codex_response_grace_s` (5) — a door call's item waits this for its response's end before its request
    is framed at the call (a provider stream that dropped after the call sends no `rawResponse/completed`);
    recorded `request_framed_at_call`.
  - `codex_settle_timeout_s` (30) — before a compaction interrupts a Codex turn, the wait for Codex to
    record each held call's output (an interrupt first would record it aborted); a give-up is recorded.
  - `door_media_margin_s` (600) — added to Codex's MCP tool timeout (`tool_timeout_sec`) above the longest
    door call, for the door's result step (a paper's first parse, about 40 s, and the wait behind the
    process-wide parse lock).
  - `door_call_id_wait_s` (10) — the door's wait for a runtime's own call id (an awaitable `call_ids`
    answer) before it mints one, marked on the line.
  - `store_confirm_timeout_s` (60) — the store's time to name a record's current version (pinning) or
    confirm a named one before a toolkit call is refused, the model told to state the store fault.
  - `child_close_timeout_s` (30) — the spawn registry's teardown wait for each open job and each child to
    close (its REPL, shell and session); a timeout is recorded `spawn.close_timeout`.
  - `ui_socket_close_timeout_s` (5) — the run's UI socket's close (`hitl.ui.RunSocket.aclose`): its wait for
    the server to finish the calls in flight, then the calls still running are cut and the socket file removed.
  - `shell_start_timeout_s` (120) — a unit's shell server start and tool listing (the launch probe and each
    unit's lazy start); past it the start fails, as the unit's recorded failure.
  - `store_ready_timeout_s` (30) — a local store's servers' time to serve when a launch finds a set running
    (a server still not serving then refuses the launch, naming it) and to answer after a start
    (`pg_ctl start -t` too) (store-liveness plan, D4; was `launch.READY_TIMEOUT_S`).
  - `store_stop_timeout_s` (60) — a local store's servers' time to exit on a stop: `pg_ctl stop -t`, the
    SIGTERM wait, and the wait on what a failed start had spawned. Apart from `store_ready_timeout_s`
    (main's ruling 2026-12-03, row L1): waiting for a busy set and waiting out Postgres's shutdown
    checkpoint are different quantities; a fast stop measured 1.3 to 10.7 s on this machine, so a short
    readiness wait must not shorten the stop.
  - `store_connect_timeout_s` (5) — the connect timeout of every liveness probe, every S3 client and every
    catalog connection (libpq otherwise waits for ever; `PGCONNECT_TIMEOUT` for a tool process).
  - `store_catalog_retry_s` (30) — how long a catalog connection is retried while Postgres does not answer
    or rejects connections (startup, shutdown, crash recovery: seconds); past it the store is unreachable,
    a run incident (ruling Q2).
  - `store_statement_timeout_s` (10) — what bounds one catalog statement (libpq `statement_timeout`, read at
    each use): a record check, a call's opening reads of the catalog and the report's retirements read. A
    statement the server cancels (`QueryCanceled`, a row-lock wait included) is its answer, the call's
    refusal, not a run incident.
  - `store_s3_attempts` (3) — every S3 request's attempts in all, botocore's standard mode default (the
    ingest keeps 1: a retried completion is answered without its version id). Once they are spent,
    botocore's transport errors read as the store not answering and a 5xx as the store failing (both an
    outage, a run incident); a 4xx is its answer.
  - `store_min_free_gib` (10) — the free space (GiB) of the disk holding a local store's `root` under which a
    unit's toolkit call that writes that store is refused, naming the units that may retire products, or the
    human's `retire` command when none may (main's ruling Q7, module retire; a remote store's space is not
    known, so never refused). Read at each check by `store.retire.retire_settings`.
  - `store_space_lines` (50) — the products the reviewer's `store_space` lists, largest first, before the
    rest fold into one count line (keeps the answer within a turn's context). Read at each call.
  - `ui_check_timeout_s` (60) — the UI's launch check (`run_access.check`: `python -m auto_research --check`,
    no model call) answers within this, or the check raises "did not answer" (a hung check never hangs a UI
    request; main's approval, step 6b row B2).
  - `run_launch_wait_s` (120) — a detached launch (`graph.detached._default_launcher`, `run_access.launch`)
    returns once its backend holds the run's lock (`run_lock`); a backend that exits first ends the wait at
    once (`RunDied` naming its log), one holding no lock within this raises `RunDied` too (row L).
- `orchestration.yaml.model_silence_timeout_s` (120) and `model_attempt_timeout_s` (3600) — the
  two limits on one streamed model call attempt (`env.model_call_timeouts`, read per call; row M1,
  2026-12-01). Silence is the SDK client's timeout on every phase: a stream that sends no byte for
  that long is a dead connection (a thinking model streams events, Anthropic adds `ping`s, so a
  live answer never goes quiet that long; measured gaps: OpenAI 5 s, Anthropic 30 s). The attempt
  limit is a backstop on the whole attempt (60 min since row CAP, main 2026-12-05: a 128000-token Anthropic answer at 40 tokens/s is ~53 min; 15 min before, user ruling 2026-12-02). Both end the attempt
  with a transient error; `provider_retry_*` decides what follows, except that an attempt cut by the
  backstop is retried at most once (a call that ran its whole backstop is unlikely to finish next time, and
  eight retries would hold it for hours) and read as its limit, likely to recur. A vendor's
  `retry-after` is honoured as the cooldown, capped at `provider_retry_max_cooldown_s`. They replace the Responses client's 300 s per-read
  timeout.
- `orchestration.yaml.runtime_dir` — writable runtime data directory outside both repos.
  Holds SQLite, run workspaces, figures/artifacts, report outputs, logs, and cost ledgers.
- `orchestration.yaml.tool_retry_cap` — legacy accepted cap for old tool-execution
  call sites (read into the run's settings, `graph.runtime`); an executing analyst's ReAct loop
  self-corrects inside `react_loop_cap`.
- `orchestration.yaml.react_loop_cap` — general inner ReAct cap; bounds the
  budget-*consuming* iterations (those calling a non-free tool).
- `orchestration.yaml.react_loop_absolute_cap` — hard ceiling on *total* ReAct iterations
  incl. budget-free ones (report authoring, `turn_end`, `wait_for_reply`, `list_peers`, a holder's
  drive tools: none count toward `react_loop_cap`, only toward this runaway backstop). Defaults to 60.
- `orchestration.yaml.librarian_react_loop_cap` — tool budget (model turns) for the librarian's
  research loop; config 40. Reading is paged (24k characters per page), so a paper read in full
  costs several turns; report authoring and `turn_end` are budget-free.
- `orchestration.yaml.max_briefs` — the briefs a parent hands one child, its spawn's brief and each
  `rebrief` (row 6a N, user ruling 3; default 3, at least 1; `units.run.Run.max_briefs`); since step 6a
  row S it replaces `max_iterations` and `debate_max_rounds`; a topology's `caps` may lower it.
- `orchestration.yaml.restart_intensity` — `{failures, window}`: a parent at least `failures` of whose last
  `window` child turns ended without a filed report is refused its next `spawn` or `rebrief`, and its own
  parent (the human for a starting unit) is told (row 6a A, user ruling 4; default `{failures: 3, window: 5}`,
  whole numbers, `1 <= failures <= window`; `units.run.restart_intensity`, preflight `restart_intensity`).
- `orchestration.yaml.max_agents` / `max_depth` — the run-wide spawn caps (CLAUDE.md §9.7, ruling
  2026-11-18; step 5): unit instances one run creates, starting units included (20), and generations
  below the starting units, which are depth 0 (5). A unit's `grant` may lower either for the spawns it
  and its descendants make, never raise it. Read by `units.run.Run.from_config` (defaults 20 and 5
  when absent).
- `orchestration.yaml.report_jobs` — each report class's validation jobs, in pipeline order
  (`parse`, `resolve`, `evidence`, `route`, `render`; row RC0, user ruling 3, 2026-11-23): the result
  report kinds (`analyst_report`, `reviewer_report`, `literature_report`), the briefs
  (`tool_request`, `tool_brief` for a chain link, `brief` for a task brief: a spawn's or a rebrief's), the co-lead's
  `verdict`, the overseer's `overseer_verdict` (`overseer_written`, `overseer_rules`), a job one unit asks another (`job`) and its answer (`answer`, row RC2), each a list of job names (`agents.report_jobs`). Required; bound to the run at its launch
  and recorded on `run.start` (a resume binds the recorded lists), so a mid-run edit changes no job; a
  unit definition names no job. Launch preflight `unit_definitions` refuses a class missing, an unknown
  class or job, a job written for another kind of class, a class without its required jobs (a result
  report: `report_written`, `citations_resolve`, `citations_evidence`, `citations_lineage` (value boxes
  row 6) and its role's rules, an answer's `answer_rules`; a brief and a job: `brief_handles`; the verdict: `verdict_written`, `verdict_rules`), and a list out of pipeline order. A refusal lists its
  problems under `<report> · <job>:`.
- `orchestration.yaml.status_react_loop_cap` — cap for the `/status` reporter's ledger
  investigation. Defaults to 6, deliberately tight: a human is waiting on a phone, and the
  ledger it reads runs to thousands of events.
- `orchestration.yaml.coder_wait_floor_s` / `coder_wait_default_s` / `coder_wait_max_s` — the
  holder's blocking `wait_for_reply` on its coder (`wait_coder` before E12; defaults 60 / 300 / 1800 s, read per call via

  `env.coder_wait_limits_s`, kept ordered floor ≤ default ≤ max). A requested timeout below the
  floor is raised to it and one above the max lowered to it, never refused; the max also bounds how
  long `submit_for_review` waits for a working coder before the gate.
- `orchestration.yaml.tool_search_enabled` — provider-native **tool search / lazy tool loading**
  (shipped **true** since 2026-07-28; the *code* default stays **false**, so a config lacking the
  key keeps every tool resident, byte-identical to before; read via `env.tool_search_config`).
  When true, every `research_toolkit` tool is sent
  with `defer_loading: true` and its schema stays out of the model's context until the model
  discovers it through the provider's server-side search tool; harness tools stay resident.
  Two protocol strings — `tool_search_anthropic_tool` (default
  `tool_search_tool_bm25_20251119`) and `tool_search_openai_tool` (default `tool_search`) —
  carry dated provider identifiers and are overridable without a code change; they default in
  code and stay out of the sample config to keep it clean. The Anthropic entry is the **dated
  type** only — the adapter derives the undated `name` the API requires beside it. **Live-verified
  2026-07-28 on both providers** (`tests/test_live_tool_search.py`).
- `orchestration.yaml.context_mgmt_*` — Anthropic provider-native **context editing**, shipped
  **off** since ruling B12 (2026-10-18: the B5 probe measured every clear rewriting the whole prompt
  cache; the runtime's own compaction is the in-turn bound instead); the settings stay for re-enabling (the
  context-window pressure valve for long ReAct loops; read via `env.context_editing_config`).
  `context_mgmt_enabled` (shipped true 2026-07-28 → 2026-10-18, **false** since; the *code*
  default is **false**, so a config lacking the key keeps the non-beta path)
  routes the Anthropic adapter's `cache_prefix` calls through `client.beta.messages` with a
  `clear_tool_uses_20250919` `context_management` edit; `context_mgmt_trigger_tokens` (default
  120000) is the input-token watermark at which the oldest tool results are cleared server-side;
  `context_mgmt_clear_at_least_tokens` (code default 20000, configured 60000 since B5) the minimum
  reclaimed per pass (amortizes the cache-prefix invalidation); `context_mgmt_keep_tool_uses`
  (default 3) how many most-recent tool results stay verbatim; `context_mgmt_clear_tool_inputs`
  (a boolean, code default false, configured true) clears the calls' arguments with their results
  — the agent then finds a cleared call's output again only through its receipts
  (`view_receipt`); `context_mgmt_exclude_tools` (a list of names, default
  `[message, wait_for_reply]`, `env.CONTEXT_EDITING_EXCLUDED_TOOLS`, ruling B11: channel texts
  mint no receipt and cannot be read again; report tools, `view_receipt` and every receipt-backed
  result may be cleared) are never cleared, and the adapter adds the tool-search tool whenever a
  request defers tools. Two protocol strings — `context_mgmt_beta_header`
  (`context-management-2025-06-27`) and `context_mgmt_strategy` (`clear_tool_uses_20250919`) —
  default in code and are overridable here when Anthropic bumps the dated beta identifiers (kept
  out of the sample config to stay clean). **Live-verified 2026-07-28**
  (`tests/test_live_context_editing.py`). Anthropic-only.
- `orchestration.yaml.sandbox_call_timeout_s` — global default sandbox per-tool-call timeout
  (seconds, default 300): a tool call is SIGTERM-killed (exit 124) at this many seconds unless its
  package `<domain>_utils/tool_config.yaml` raises it per tool (`call_timeout_s`), which takes
  precedence. No upper clamp on the per-tool override (trusted infra). Read by
  `ToolkitRegistry.call_timeout_ceiling` via `env.sandbox_call_timeout_default`.
- `orchestration.yaml.tool_author_max_turns` — Phase-2 cap on the Sonnet author's own
  self-correction loop (L0, Claude-SDK turns). Consumed by `merge_flow.propose_and_pr`.
- `orchestration.yaml.tool_author_gate_rework_cap` — how many times the author is
  re-driven after a deterministic-gate rejection (L2) before honest termination.
- `orchestration.yaml.tool_author_review_rework_cap` — how many times the author is
  re-driven after a co-lead review rejection (L3). All three are *pathology backstops*,
  not workflow budgets (like the ReAct caps).
- `orchestration.yaml.tool_author_cap` — author credits per toolkit per run (default 3): one pool per
  toolkit (`units.pipeline.ToolkitQueue` on the run's table, step 6 row K5), drawn by every holder, one
  credit per link opened (a link whose coding program never started gives it back), never refilled.
- `orchestration.yaml.tool_author_stage_retries` (`{retries: 2, wait_s: 10}`, module stage_retry, user ruling
  2026-12-17: "each stage's failure should retry within the stage") — how many times a coding link's submission
  runs its gate stage or review stage again on a passing infrastructure failure, keeping everything upstream: the CI
  pipeline on the same tree when it could not judge the change for a passing cause (`AuthoringSession.gate_stage`),
  a fresh co-lead review turn over the same tree and CI report when the co-lead failed for a passing cause
  (`AuthoringSession.review_stage`, `sandbox.review.review_failure`); `wait_s` before the first retry, doubling for
  each further one, ended at once by the run's stop. Why: a co-lead's shell that did not start four times had each
  time sent the holder back to `submit_for_review`, re-running a ~5 min CI pipeline on a tree that had passed. The
  holder's call counts once; with the retries spent it reads one failure naming the stage, its cause and its
  attempts. Read at the call (`merge_flow.stage_retries`).
- `orchestration.yaml.human_channel` — default raise-to-human connector for an unattended
  (library/non-TTY) run with no explicit channel: a name of the one channel table, `hitl.resolve.CHANNELS`
  (`ui`, `none`, `cli`, `telegram`, `slack`, `whatsapp`). Default `none`
  (headless) so unattended runs and tests never block; an interactive CLI auto-detects the
  terminal regardless. Consumed by `hitl.resolve_handler` (§9.8).
- `orchestration.yaml.telegram_rich_messages` (default `true`) — send Telegram questions as Bot API
  rich messages (native tables/math); `false` keeps the HTML-subset rendering.
- `orchestration.yaml.human_channel_ping_timeout_s` — how long the launch-time preflight
  channel ping waits for a reply before failing the run (green only when a reply arrives; a channel error fails
  it at once, the channel pinged itself, never the UI in its stead, row T4).
- `orchestration.yaml.human_response_timeout_s` — the mid-run window a human question waits (every channel, and
  the UI beside it on the run's human edge, `hitl.edge.HumanEdge`) before it fails.
- `code_gate.yaml.hard_fail_vocabulary` — explicit fabrication phrases that, in a
  comment/docstring/string literal of an added line, fail the gate (`example data`,
  `fake data`, `in operational mode this would`, `placeholder`, `TODO`, …). Whole-word/phrase
  matched, case-insensitive.
- `code_gate.yaml.hard_fail_code_patterns` — dotted call/name prefixes that fail the gate:
  any RNG, seeded or not (`np.random`, `default_rng`, `.rvs`, …). §9.5 made absolute.
- `code_gate.yaml.finding_vocabulary` — **non-failing** soft flags for the co-lead to judge:
  incompleteness markers (`stub`, `not implemented`) + bare ambiguous descriptors that recur
  in honest §9.5 disclosures (`synthetic`, `synthesized`, `illustrative`) (C1).
- `code_gate.yaml.finding_code_patterns` — AST shapes recorded as **non-failing** findings
  for the co-lead to judge (`literal_array_return`/`_plot`/`_dataframe`).
- `orchestration.yaml.toolkits` — the toolkit contract (`auto_research.toolkit_contract`), a list
  of exactly one toolkit until Phase 3 step 2 gives units their own (§9.5). It replaces
  `toolkit_root` and `tool_author_branch` (Phase 3 step 0a; no alias, ruling D16). Every fact the
  orchestration relies on about a toolkit is a field here, so pairing with another toolkit is a
  configuration change, never a code change:
  - `name` — the toolkit's declared name (`research_toolkit`, D12): the first segment of every
    manifest key (`<name>.<package>.<tool>`, refused at launch otherwise) and of every producer its
    tools mint. It decides evidence (`provenance.store.is_evidence`), so a name that is no Python
    identifier, or equals or prefixes a producer the harness mints (`mcp`, `read_file`, `input`, …:
    `provenance.store.HARNESS_PRODUCERS`), is refused when the contract loads: a misconfigured name
    can never make what a role only read count as evidence (CLAUDE.md §2b).
  - `root` — the toolkit checkout (the coder's worktree), used by `ToolkitRegistry`,
    `PersistentSandbox`, the gate and the run.
  - `package_glob` — the top-level folders that are tool packages (default `*_utils`).
  - `template_package` — the package the coder is shown as the layout to mirror; it must match
    `package_glob`, and the launch refuses a root that lacks it (`toolkit_contract`).
  - `authoring_branch` — the branch the runtime commits authored tools onto directly; it never
    merges to master (§9.9). Required, no default. The launch preflight
    (`check_toolkit_branch_clean`) asserts the checkout is on it with a clean tree. Consumed by
    `graph.runtime` → `units.pipeline` (a holder's chain) → the link's authoring session.
  - `default_env` — the environment (a folder under the toolkit's `envs/`) a unit's own REPL and
    shell run in, and where a package naming no environment runs and is tested. Required; the launch
    refuses the config when `<root>/envs/<default_env>/env.yaml` is missing. Live: `analysis`.
  - `test_classes.fast` — the pytest `-m` expression of the toolkit's fast tests, which the gate
    reruns on every change for regression (default `not slow and not live`, the markers the
    toolkit's root `conftest.py` declares). `test_classes.live` (default `live`): the expression the
    gate deselects from a change's own tests (no network there). `test_classes.data` (default
    `data`): the marker of a test reading a named data set, `data("<name>")`.
- `orchestration.yaml.stores` — the data stores (`auto_research.store.config`, Phase 3 step 0b): a
  list of at least one, names unique, no two sharing a folder or a port; `db` is the default store
  (ruling 2026-11-10). Each entry:
  - `name` (identifier), `kind` (`local` | `remote`), `buckets` (3–63 of `[a-z0-9-]`; each must exist
    with versioning Enabled, preflight `store_buckets`), `admin_env` (`s3_access_key`, `s3_secret_key`,
    `catalog_password`: the NAMES of the `.env` variables holding the admin secrets, never a secret).
  - `local`: `root` (the objects folder served as S3, each top folder a bucket), `state_dir`
    (`postgres/`, `versions/`, `iam/`, `logs/`; made when absent, its parent must exist), `socket_dir`
    (a short absolute folder on local disk outside the temp root, mode 0700, for the IAM and Postgres
    Unix sockets; their paths ≤ 107 bytes), `ports` (`s3`, `iam`, `catalog` on 127.0.0.1, distinct, ≥ 1024), `catalog` (`database` default
    `db`, `admin_user` default `ar_admin`). `root` and `state_dir` must take `user.` xattrs; none of
    the three may meet a folder a jail may bind (every folder a unit's reach may name: the runs
    folder, the papers, `agent_fs_readonly`; toolkit roots, `human_envs`, `env_externals` roots, the runtime dir; preflight `store_config`). A run's launch step starts the servers before its preflight (`graph.runtime.start_run_stores`; `store_servers` only checks) and leaves them running; `python -m auto_research.store status|stop` shows and stops them.
  - `remote`: `endpoint` (http(s) URL), `region` (default `us-east-1`), `catalog_dsn` (libpq conninfo
    naming host, dbname and user, no password).
  Live: `db`, local, root `/xray02/fzhou_db`, state `/xray02/fzhou_db.d` (both made at migration, S11,
  2026-11-11), sockets `/scratch/fzhou_db.run`,
  ports 18070/18076/18432, buckets `ixpe`, `nicer`, `nustar` (default D-names, to confirm).
- `orchestration.yaml.test_data` — retired (module data_sets, user ruling 2026-12-08: "we completely rely
  on our formal db"), refused at launch (`preflight.RETIRED_KEYS`): a toolkit declares each data set its
  `data("<name>")` tests read in its own `ci.yaml` `data_sets` by catalog entry (bucket, kind, subject),
  pinned at the launch to the current product of the run's store (`toolkit_contract`, `src/auto_research/DOCS.md`).
- `orchestration.yaml.human_envs` — `{name: conda prefix}`: the human's own conda environments a
  toolkit environment definition may name as its `base` (a derived environment layers its activation
  on that prefix, read-only). The toolkit names its base by name and this host supplies the prefix,
  the rule `env_externals` follows for externals (CI convention, A4). Live: `astropy:
  /grad/fzhou/.conda/envs/astropy`, the base of `research_toolkit/envs/analysis/`. Preflight
  (`human_envs`, `env.check_human_envs`) refuses a name that is not an environment name, a prefix
  inside the runtime's conda folder, a declared prefix without `bin/python`, and a
  toolkit definition whose `base` is not declared. Nothing here names the analysis environment
  itself: the toolkit's default environment (`toolkits[].default_env`, `envs/<id>/`) is what a
  unit's REPL and shell run in, its activation, boot file and launch `probe` in its definition
  (W4, 2026-11-09; the keys `analyze_env`, `analyze_ini_sh`, `repl_init_py` and `analyze_probe`
  retired with the files `sandbox/analyst_env.sh` and `sandbox/repl_init.py`). A human prefix a
  derived environment uses must be in `agent_fs_readonly` for the jailed processes to reach it.

## The OS jail and `agent_fs_readonly`

What a process may reach is a **mount plan**, unconditionally (ruling D25, 2026-11-09): every runtime
process that can touch a disk (both author harnesses, each unit's opener, REPL and shell, the gate's
Layer-B pytest, environment builds) runs under `bwrap`, and anything outside its roots is not in its
filesystem at all rather than being refused by a rule. A unit's roots are its reach
(`units/<name>.yaml` `reach`, place names resolved per instance); a process outside any unit
(the coder, the gate, launch probes) binds the places that resolve without one
(`jail.configured_roots`). `agent_fs_readonly` is the `software` place, mounted read-only — the
analysis conda environment, HEASoft and CALDB, which every run reads and nothing writes.
`agent_fs_allow` retired at step 3 (L1d): nothing reads it (the frozen installer still writes it;
an extra root a machine needs goes in `agent_fs_readonly`), and the in-process reads it once fenced
(`PathGuard`) go through each unit's opener.

Two things to know, both learned when the jail was first turned on:

- **A root list may be incomplete as a mount plan.** Software
  reached through one allowed path can live behind another: every file in PyXspec's package
  directory is a symlink four levels up into a sibling of `$HEADAS`, so the HEASoft **release root**
  has to be listed too, not just `$HEADAS`. `runner.check_analysis_probe` runs the default
  environment's `env.yaml` `probe` inside the jail at launch and fails with the missing-root hint, rather than
  letting every tool call fail separately.
- **The gate's tests lose the network.** That is deliberate (§9.4: a mergeability verdict must
  depend on the data on disk), and it was verified against all 30 existing Layer-B suites before
  being wired. Author harnesses and the REPL keep the network, since one talks to a model API and
  the other downloads observations.

A host without `bwrap`, or one where user namespaces are administratively denied, is refused at
launch (`jail.check_os_jail_available`, with the reason).

## Model prices (litellm's, never this configuration's)

Billing belongs to an external service (user rulings 2026-12-02; `observability/DOCS.md` holds the
mechanism): every call is priced by litellm's cost functions over the vendor's own usage object, at
the price map litellm loaded at the launch (its live map, else the one bundled with the pinned
version), recorded on `run.start`, each call priced at its model's recorded entry (a resume too; nothing is registered into
litellm's map); a Claude Code process reports its own cost. No member carries a price: a member litellm cannot price is refused at launch (preflight
`model_prices`, naming it and litellm's version). litellm applies the rate structures the vendor
objects carry: cache-write lifetimes (OpenAI 30-minute and 12-hour, Anthropic 5-minute and 1-hour),
GPT-5.6's long-context tier above 272k input tokens, DeepSeek's off-peak hours (by the clock at the
call's end; Chinese public holidays are not in its windows, booked at peak). Model Studio's batch
and context-caching discounts are not applied (we use neither).

## Model capabilities (`model_capabilities.yaml`)

The one source of what a model takes (user ruling 2026-11-04, Z1d): `provider -> model ->
{images, documents}`, written by the builders from each vendor's own model page; the adapters trust
it and keep only vendor-wide wire behaviour and limits. Every model a member names needs an entry,
or the launch preflight (`member_capabilities`) refuses the member. `documents` is the model's
native PDF input; a Responses vendor whose dialect takes no inline document (`accepts_inline_documents
= False`: Alibaba, DeepSeek, Z.AI) is sent the local parse whatever the entry says. Read 2026-11-04:

| provider / model | images | documents | source (quoted) |
|---|---|---|---|
| anthropic / claude-opus-5, claude-sonnet-5, claude-fable-5, claude-opus-5-5 | yes | yes | platform.claude.com/docs/en/models/{opus-5,sonnet-5,fable-5,opus-5-5}/overview: "Input → output \| Text and images → text"; build-with-claude/pdf-support lists all four; PDF "As a base64-encoded PDF in `document` content blocks" |
| openai / gpt-5.5, gpt-5.6-sol, gpt-5.6-terra, gpt-5.6-luna | yes | yes | developers.openai.com/api/docs/models/<id>: "Image \| Input only"; guides/file-inputs: "The Responses API accepts the file types listed below as `input_file` items", "PDF files: On models with vision capabilities, such as `gpt-4o` and later models, the API extracts both text and page images" |
| google / gemini-3.5-flash | yes | yes | ai.google.dev/gemini-api/docs/models/gemini-3.5-flash: "Inputs Text, Image, Video, Audio, and PDF" (deprecated, "automatically routed to `gemini-3.6-flash`", same inputs) |
| deepseek / deepseek-flash | yes | no | api-docs.deepseek.com/quick_start/pricing: model `deepseek-flash`, version "DeepSeek-V4.1-Flash-1017", Vision "✓"; guides/vision: "The `deepseek-flash` model accepts images alongside text"; guides/responses_api: "`deepseek-flash` processes `input_image` parts as real images", and on `message` `input_file` with a `file_id` only, "`file_url` is not supported"; guides/document_parsing: a document "can be referenced only by `file_id`. Passing the file content or a file URL in the request is not supported" (uploaded to `POST /files` with `purpose` `text_recognition` or `rich_layout_recognition`, parsed server side). Read 2026-12-02: the 2026-11-13 "File Input" release is that Files API path, which this adapter does not use; a live inline `input_file` answered 400 "file_data only accepts images; upload documents … through the Files API", so a document stays the local parse (`tests/test_live_deepseek_media.py`; the 2026-08-25 text-only policy is retired, user ruling 2026-11-04) |
| deepseek / deepseek-v4-flash | yes | no | quick_start/pricing, footnote (1): "The legacy names `deepseek-v4-flash` and `deepseek-v4-flash-vision-exp` are still accepted, but the corresponding models have been retired, their requests are served by the DeepSeek-V4.1-Flash-1017 model and billed at the Flash price" — the same model as `deepseek-flash` |
| zai / glm-5.3 | no | no | docs.z.ai/guides/llm/glm-5.3: "GLM-5.3 currently supports text-only inputs" |
| zai / glm-5.3-flash | yes | yes | docs.z.ai/guides/vlm/glm-5.3-flash: "Input Modality: Video / Image / Text / File"; api-reference/llm/chat-completion: `file_url` "Only GLM-5.3-Flash series. Supports formats such as pdf …". Both documented on Chat Completions only; this adapter's Responses dialect is not documented by Z.AI and not yet live-probed for media |
| zai / glm-5.2 | no | no | docs.z.ai/guides/llm/glm-5.2: "Input Modalities: Text" |
| dashscope / qwen3.8-max | yes | yes | alibabacloud.com/help/en/model-studio/qwen3-8-max: "Input Modality: Image, Text, Video"; qwen-api-via-openai-responses: "input_file { type, file_url } File input. … Currently supported by qwen3.8-flash, qwen3.8-max, and qwen3.5-ocr" (by public URL only, so this adapter sends the parse) |
| dashscope / qwen3.7-plus | yes | no | alibabacloud.com/help/en/model-studio/qwen3-7-plus: "Input Modality: Image, Text, Video"; not in the `input_file` list above |
| dashscope / qwen4-max | yes | no | help.aliyun.com/en/model-studio/qwen4-max (read 2026-12-01): input modalities "Text, image, video", output "Text"; the Responses API "Supported"; no file input listed. Reached on the configured `dashscope-intl` host and key (live probe 2026-12-01, row M1) |

## Changelog
Compacted 2026-11-21 (D1), 2026-11-30 and 2026-12-02 (by period); detail in git history.
- 2026-05-26 -> 2026-09-25 — the configuration surface: model groups and prices, `runtime_dir`,
  caps, report formats, the `coder` and co-lead members, adaptive thinking on Anthropic members,
  `*.example` templates, `context_mgmt_*`, `tool_search_enabled`, the coder wait limits.
- 2026-10-06 -> 2026-10-18 — `env_externals` (env plan B1); `context_tokens` per member (B4; ruling B5:
  an override only); context-editing settings (ruling B11: clearing excludes only `message` and
  `wait_for_reply`; ruling B12: `context_mgmt_enabled: false`).
- 2026-11-04 -> 2026-11-05 — media capability moved to `model_capabilities.yaml` (A1, Z1d; citations in
  its section above); the librarian on one member; the coder on `deepseek-flash` with
  `model_reasoning_effort: high` (Z1h, user ruling); price notes from vendor pages (Z1b). The
  obs-db keys of that week (`obs_db_root`, `gate_readonly_roots`, `allowlist_obsid_tokens`; user ruling
  S1) retired with steps 0a/0b.
- 2026-11-09 -> 2026-11-11 — Phase 3 steps 0a/0b: `toolkits:` (the toolkit contract, `default_env`);
  `human_envs`; `test_data`; private folders declared on externals (D19); the `analyze_*` keys,
  `agent_os_jail` and `mcp_servers` retired and refused at launch (D16, ruling D25); `stores:` and
  its `roles` (the lead a reader, main ruling 5); `observations.yaml` deleted; the store `db` admin
  secret names.
- 2026-11-19 -> 2026-11-21 — Phase 3 step 1: compaction keys (B5b: `compaction_cache_ttl_s`,
  `compaction_cold_min_tokens`; `compaction_trigger_fraction` and `compaction_server_providers`
  removed; the `compactor` / `session_compactor` roles unused); `units/` with one definition per file
  (C1; identity ruling, option A: `librarian_io.yaml`, optional `source`); the `compactor` and
  `session_compactor` roles removed from `models.yaml` (user ruling 2026-11-21): compaction is a fork on
  each seat's own model.
- 2026-11-21 — `orchestration.yaml` repointed to this PC (user's machine): `human_envs.astropy` and HEADAS are the conda
  prefix `~/astro-software/heasoft` (HEASoft 6.37.1 from the HEASARC conda channel, XSPEC 13.0.1, python 3.14; the
  heasoft stamp is `BUILD_DIR/config.status`, the conda build ships no `build.txt`/`config.txt`); CALDB
  `~/astro-software/CALDB`; the allow-lists follow; `stores[0]` is local under `ar_runtime/store{,.d,.run}`. relxill
  and `test_data` still name the old host's `/data/fzhou` (absent here).
- 2026-11-22 — Phase 3 step 3 (rows CF, L1a, L1d, L1g-a, L1g-b): `coder.harness` values renamed
  `claude-agent-sdk` / `openai-codex` (a unit role naming one is refused at launch); `stores[].roles`
  removed (a unit's store role is its definition's `reach.stores`) and every `units/<name>.yaml` gains
  `reach` (`read`, `write`, `stores`; field meanings in `src/auto_research/units/DOCS.md`);
  `agent_fs_allow` retired (read by nothing; the frozen installer still writes it), `agent_fs_readonly`
  is the `software` place and the store's placement check reads the places (runs folder, papers,
  software); the `orchestration.yaml{,.example}` `toolkits:` comment says one or more toolkits, each unit
  running the ones its definition names; `units/*.yaml` `coding_pipeline` is a `toolkits:` name or null (the
  lead's `research_toolkit`: the toolkit its coding pipeline authors into); a run's live per-seat
  files are written under `<DATA_DIR>/runs/<run_id>/seats/` from these templates (`units/seats.py`).
- 2026-11-22 → 11-28 — Step 5 row G1 and rows RC0, RC2, VB 6: `max_agents: 20`, `max_depth: 5`; every `units/*.yaml`
  gains `grant`, `reach.network` (true) and `reach.environments` (the worker `all`, the others `[]`); `report_jobs`
  (each report class's jobs, bound at launch and recorded on `run.start`, a resume binding the recorded lists; launch
  refuses a class without its required jobs or with a job written for another kind); `units/*.yaml` drop `validators`
  (ruling 3: a definition names no validation job); `report_jobs` gains `job` and `answer` (RC2); `citations_lineage`
  after `citations_evidence` for every result class and `answer`, required, so a run launched before it is refused at
  resume (VB 6).
- 2026-11-29 → 11-30 — Phase 3 step 6 and the overseer: `tool_author_cap` per toolkit per run, one pool (K5);
  `coding_pipeline` folded into `grant.author_tools`, `grant.children` renamed `grant.spawn` (K6); `structured_retry_cap`
  retired (preflight `config_keys` says "delete the key"); `units/overseer.yaml` (model `overseer`, prompt
  `overseer.md`, report `overseer_verdict`, no tool sets, no grant, an empty reach), the required role `overseer`
  (`claude-opus-5`), `report_jobs.overseer_verdict` (a run launched before it refused at resume, main's D2), its
  comments saying it reviews `spawn` only (user ruling); every `units/*.yaml` holds `summary:` (user ruling).
- 2026-11-30 → 12-01 — **Step 6a** rows N, M, A, S, D and prices: `max_briefs: 3`, `report_jobs.brief`; a member's
  `name` unique in its role (`<role>/<name>`); prices from aggregated online sources (user ruling: `priceMTk` the last
  fallback after models.dev and litellm's live map; `gpt-5.6-terra` 2/12 and `gpt-5.6-luna` 0.2/1.2; DeepSeek at its
  peak rate, main's ruling; "Model prices" section); `restart_intensity: {failures: 3, window: 5}`; `units/analyst.yaml`
  replaces the worker and lead templates, one `analyst` model role, `max_briefs` replaces `max_iterations` and
  `debate_max_rounds`, `report_jobs.analyst_report` and `brief` replace the old classes, the pipeline grant the
  coordinating seat's edit (S); `topology.yaml` and `.example`, the default team with each seat's member named, none in
  code (main's ruling S2-8); docs wording (D).
- 2026-12-01 → 12-02 — Rows M1 and C1: `model_silence_timeout_s` and `model_attempt_timeout_s` (900, retried at most
  once) in "Internet stability"; `models.yaml` drops the `max_tokens` and `max_output_tokens` lines, a member naming
  `stream`, `max_tokens` or `max_output_tokens` refused at load; `model_capabilities.yaml` gains `dashscope /
  qwen4-max` (images, no documents, probed live); `orchestration.yaml` `compaction_record_cap_tokens`,
  `compaction_index_entries`, `compaction_recent_team_messages` (user rulings 2026-12-01), `compaction_texts_lines`
  (50) and `view_receipt_provenance_lines` (30), `view_receipt_provenance_origins` (30) (user rulings 2026-12-02), read by `env.compaction_config`.
- 2026-12-02 — P1: `view_receipt_provenance_origins: 30` added to `orchestration.yaml` (and `.example`), read by `env.compaction_config` (`provenance_origins`).
- 2026-12-02 — Row U1 (user rulings: pricing relies on litellm alone): `priceMTk` retired from `models.yaml` and
  `RoleModelConfig`; "Model prices" rewritten (litellm's map, recorded on `run.start`; an unpriceable member refused
  at launch; the two-source and DeepSeek-at-peak rulings retired).
- 2026-12-02 — Row U1 (main's ruling B6): `runtime_context_usage_timeout_s: 10` added to `orchestration.yaml` (and `.example`).
- 2026-12-02 — Row DS (user: "use DeepSeek V4.1-Flash for all"): `deepseek-v4-pro` removed from `model_capabilities.yaml` (launch refuses a member naming it). `deepseek-flash` stays `documents: false`: DeepSeek's 2026-11-13 "File Input" is the Files API (`file_id` only, never inline; docs and a live inline `input_file` agree), which the adapter does not use.
- 2026-12-03 — Row D (docs pass): "Model prices" says a resume prices at the recorded entries (no re-registration since U1's review fixes).
- 2026-12-03 — Row S (user ruling 2026-12-01, small tuning numbers are settings): the runtime's own waits
  (`runtime_interrupt_timeout_s`, `runtime_fork_timeout_s`, `claude_hook_timeout_s`, `codex_*`, `door_media_margin_s`,
  `door_call_id_wait_s`, `store_confirm_timeout_s`, `child_close_timeout_s`, `shell_start_timeout_s`) moved from
  code constants into `orchestration.yaml` (and `.example`), read by `env.runtime_timeouts`; defaults unchanged.
- 2026-12-03 — Row S (main): `orchestration.yaml.example` carries every key of `orchestration.yaml` (guard `tests/test_preflight.py`): `compaction_trigger_fraction` and `compaction_server_providers` removed (read by nothing; the second contradicted provider compaction off), `compaction_cache_ttl_s`, `compaction_cold_min_tokens`, `react_grace_rounds` and `gate_layer_b_output_cap` added; `compaction_enabled`'s comment as the real file's. The template keeps its smaller ReAct caps (100/200) and `telegram_rich_messages`.
- 2026-12-03 — Store liveness (plan `tmp_plan_store_health.md`, D4): `store_ready_timeout_s`, `store_connect_timeout_s`, `store_catalog_retry_s`, `store_s3_attempts` in `orchestration.yaml` (and `.example`), read by `env.runtime_timeouts`.
- 2026-12-03 — Store liveness row L1 (main's ruling): `store_stop_timeout_s` (60) bounds a local store's stop (`pg_ctl stop -t`, the SIGTERM wait, a failed start's cleanup), apart from `store_ready_timeout_s`, which now bounds only waits to serve.
- 2026-12-03 — Store liveness, the lean cut (user ruling): the four store settings and `store_stop_timeout_s` kept;
  no setting of row G2 (`ci_store_record_wait_s`, never merged); `store_s3_attempts` states the wheel rule.
- 2026-12-03 — Store liveness, two signals (main's size ruling): `store_ready_timeout_s` ends in a refusal naming
  the servers not serving; a set no longer restarts at its deadline.
- 2026-12-03 — Store liveness review F1 (main's ruling): `store_s3_attempts` states HTTP's line, a 5xx after the
  attempts is the store failing, a 4xx its answer.
- 2026-12-04 — Row D1 (module unit_repl, user ruling 2026-12-04 3): `topology.yaml` (and `.example`) coordinating seat tool sets `[read_file, web]`; `units/reviewer.yaml` tool sets `[read_file, web, papers]`.
- 2026-12-04 — Row E1 (module unit_repl, user rulings 2026-12-04 1, 4, Q5, Q6): every team template executes on `research_toolkit` (`execution: true`, `environments: all`, `write: [own]`): `reviewer.yaml` stores `{db: reader}`, reads `[run, papers, toolkits, software]` (`software`: the analysis software its REPL's tools read, such as CALDB); `librarian_io.yaml` stores `{db: reader}`, reads `[software]`; `analyst.yaml` stores `{db: producer}`, reads `[runs, software, papers, toolkits]` (every analyst reads papers and every toolkit's source, navigation). `topology.yaml` (and `.example`) coordinating seat edits only `summary`, `model` and `grant` (a plain analyst otherwise, producer keys included); the overseer alone keeps `execution: false`.
- 2026-12-04 — Row C1 (module unit_repl): `units/colead.yaml`, the run-only co-lead template (one instance per
  coding link, `units.colead`): model role `analyst_colead` (each link's seat names its member), report
  `verdict`, tool sets `[read_file]`, `execution: true`, `toolkits: []`, reach read `[submission, software]`,
  write `[own]`, no store, `network: false`, `environments: all`, no grant.
- 2026-12-05 — Row AUTH: `orchestration.yaml` `codex_login_refresh_days` (default 4): a Codex ChatGPT
  login (`<runtime_dir>/logins/openai-codex/auth.json`) whose `last_refresh` is older is refreshed once
  at launch (preflight `harness_logins`, `models/DOCS.md`), so no session starts on a token near its end
  and no two sessions refresh one file at once.
- 2026-12-05 — Row CAP: `anthropic.MAX_TOKENS` 21000 → 128000 (the documented maximum) and `model_attempt_timeout_s` 900 → 3600 (main's ruling R2: a whole 128000-token answer at 40 tokens/s is ~53 min; the 120 s silence limit still catches a stall).
- 2026-12-07 — Row B2 (module ui_runtime): `ui_check_timeout_s` (60) in `orchestration.yaml.example`, read by
  `env.runtime_timeouts` (`ui_check_s`).
- 2026-12-07 — Row U (module ui_runtime): `ui_socket_close_timeout_s` (5), the run's UI socket's close wait (`env.RuntimeTimeouts.ui_socket_close_s`).
- 2026-12-07 — Row L (module ui_runtime): `run_launch_wait_s` (120), a detached launch's wait for its backend to hold
  the run's lock (`env.RuntimeTimeouts.run_launch_wait_s`; a backend that exits first ends the wait at once).
- 2026-12-07 — Row T4 (module ui_runtime): docs: `human_channel` names the channel table's names (`ui`, `telegram` were missing); `human_response_timeout_s` described; the ping tests the channel itself.
- 2026-12-08 — Module retire (row RT2): `store_min_free_gib` (10) and `store_space_lines` (50), read at each use by `store.retire.retire_settings` (a missing, malformed or non-positive value takes its default).
- 2026-12-09 — Module data_sets (rows DS1, DS3): `test_data` retired and refused at launch (`RETIRED_KEYS`, as
  `gate_readonly_roots` now points); a toolkit's data sets are declared in its `ci.yaml` `data_sets` and pinned in
  the run's store; the store's placement check no longer reads `test_data` folders.
- 2026-12-16 — Module colead_shell, row CS3: `tool_author_colead_refunds` and `tool_author_infra_refunds` (3 each) replace the constants `COLEAD_REFUNDS`, `INFRA_REFUNDS` in `agents/react.py`.
- 2026-12-17 — Module stage_retry, row SR1: `tool_author_stage_retries` (`{retries: 2, wait_s: 10}`) replaces `tool_author_colead_refunds` and `tool_author_infra_refunds`; a passing failure is retried within its stage, never refunded.
- 2026-12-17 — Module small_defects, row 3: `store_statement_timeout_s` (10) in `orchestration.yaml` (and `.example`), read by `env.runtime_timeouts` (`store_statement_s`), replaces the `statement_timeout=10000` written four times in `store/`.

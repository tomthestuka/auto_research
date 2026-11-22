# `auto_research.graph` — LangGraph orchestration

## Purpose
Assembles the units into the run's graph (CLAUDE.md §8) and owns the run path: launch
(`run_research`, `run_request`), each seat's wiring as production functions (`wire_seats`, the
`attach_*_runtime` seams), unit instance identity on the ledger, teardown and `/stop`, and
detached runs (`detached.py`).

## Architecture
A LangGraph `StateGraph` with six nodes. **The reviewer is the sole I/O** (human 2026-09-25):
the run starts at it, every team's work returns to it, and it routes the graph with its report's
`assign_to`. Tool execution is owned by analyst workers inside their `analyze()` ReAct loop via
persistent per-worker sandboxes — not by graph nodes.

```
START ─► review ─assign_to─┬─ librarian ─► literature ─► review   (≤ max_iterations passes/run)
           ▲               ├─ analysts  ─► analysis   ─► review   (≤ max_iterations passes/run)
           │               └─ human ─► finalize_run ─► compose_report ─► human ─┬─ reply ─► review
           │                                                                    └─ done / unattended / timeout ─► END
           └────────────────────────────────────────────────────────────────────┘
```

- **`review`** runs one reviewer turn (`ReviewerAgent.review`): told what `arrived` since its last
  turn (`request`, `librarian`, `analysts`, `human`), every literature report so far, the latest
  analysis report, its own earlier reports, the human's nudges and files, and the passes left per
  team. Its `turn_end` refuses an assignment past its cap, so `after_review` never reroutes: a
  report it cannot route raises. A report to the human is rendered and compiled inside that
  `turn_end` (a `ReviewerRender` over the round's `report/v<k>/`), and the node records
  `report_latex`/`report_pdf` (with `tex`) and `report_html` (with `html`), each with a level-1
  `reviewer.compose_report.renderer_error` when its file did not come out. The render reads the
  run ledger (`monitor.jsonl_path`) to rebuild each call's arguments.
- **`literature`** runs one librarian pass on the reviewer's `follow_up` and returns to review.
  Literature reports and their receipts **accumulate** across passes (a second search builds on
  the first).
- **`analysis`** runs `DebateToConverge` on an `AnalysisTask` carrying the reviewer's `follow_up`,
  and returns to review — an honest `failed`/`needs_human` outcome included (§9.6, no bypass).
- **A pass whose unit failed returns to review with no report** (A4b, ruled option
  1). `literature`/`analysis` catch the librarian's or the lead's `UnitTurnFailed` (a
  `ModelCallFailed` or a `HarnessFault`; a worker's stays inside the debate, D1) through `_failed_pass`: `librarian.failed` / `analyst.failed`
  (level 1: unit, action, `error_type`, `error`, `status_code`, `passes_used`), the team's counter
  +1 (the pass counts against its cap, so failures can spend it and leave the reviewer the
  librarian or the human), `arrived` = `librarian_failed` / `analysts_failed`, and `pass_failure`
  = the runtime's notice ("<unit>'s model call raised <Type> (<message, 300 chars>), so its pass
  filed no report." plus its kind, A4c: `_failure_kind` reads `vendor` (an HTTP status: a
  transient one — capacity or rate — a later pass may clear; any other is a refusal of the request
  the runtime built, likely to recur — report it to the human), `network` (unreachable after the
  retries: a later pass may clear it) or `runtime` (no vendor status: our own code, likely to
  recur — report it to the human); the kind is also in the event's `kind`), which `review` hands the reviewer as `failure=` only on that arrival.
  `literature` and `report` stay as they were: nothing is composed (§2b). An account-wide error
  (`_account_wide`, which reads `ModelCallFailed.account_wide`, shared with the lead's
  `submit_for_review` (C3b): status 401/403, or `models.retry.is_exhausted_key_error` in the failing seat's
  vendor vocabulary, `ModelCallFailed.provider` — the co-lead's inside the lead's pass) is re-raised and ends the run through `run.error` (CLAUDE.md §13).
- **`finalize_run`** records the outcome (`run.honest_failure` for a failed analysis,
  `run.report_without_analysis` when none ran) and forwards the report; **`compose_report`** runs
  no model: `report.publish_report` mints `rev:dN` receipts for the files and writes the JSONL
  when `jsonl` is configured. Each report to the human has its own `v<k>/` folder, so an earlier
  `rev:dN` keeps its bytes.
- **`human`** is an edge endpoint, not a unit: no model runs. It sends the report (title,
  abstract, the PDF through `hitl.attachments.resolve_attachments`, `kind="report"`) through the
  blocking `human_handler`. The reply's **text is a nudge** (human 2026-09-25): delivered to the
  reviewer as guidance, never minted, so it grounds nothing. Files the human sends are minted by
  `mint_reply_attachments` as `input:` receipts (cite-only), saved under the ledger (outside every
  allow-list). The exact reply `done` (trimmed, any case) ends the run; so does an unattended run
  once the report is published, and a handler `TimeoutError` (the report stands). Any other
  handler error propagates. A resumed run re-enters this node, which re-sends and waits again.
- The reviewer's report folder and every role's report JSONL live **beside the ledger**, outside
  every allow-list (`sandbox/workspace.report_dir`, `report_record_path`), so no role can read a
  record back and mint its own typed numbers as a receipt. A plain-text copy of each report of a
  turn sits in the seat's own agent folder for `read_file` (`guard/DOCS.md`, user ruling
  2026-11-20); a read of it is navigation.

**Tool execution inside `analysis_node`:** `analysis_node` calls
`consensus_strategy.run(workers, lead, task)`. Each worker's
`AnalystWorkerAgent.analyze()` runs the inner ReAct loop over `SandboxToolProvider`
when sandbox + registry are attached, continues its session from the run ledger
(`agents/history.py`), and exposes `last_tool_results`. `DebateToConverge` injects a
truncated cross-worker summary into `task.instructions` for the next round.

`ResearchState` carries: the request, the literature reports and their receipts, the latest analyst
report, the reviewer's reports (`verdicts`, the latest in `verdict`), `arrived`, `pass_failure` (the
notice of a pass that filed no report, A4b), the human's nudges
(`human_nudges`) and file handles (`human_thread`), `human_rounds`, two pass counters, the cap, and
the published artifact paths and handles (`report_artifacts`).

## Interfaces / Contracts
- `build_graph(*, reviewer, io_agent, retrieval=None, workers, lead,
  consensus=None, max_iterations=3, registry=None, monitor=None, run_id=None, receipts=None,
  report_formats=None, checkpointer=None) -> CompiledStateGraph` —
  pure constructor.  `retrieval` defaults to `SqliteRetrievalBackend()`.
  `consensus` defaults to `DebateToConverge(max_rounds=max_iterations, monitor=monitor, registry=registry)`.
  `registry` defaults to `ToolkitRegistry(toolkits())` (every declared toolkit), the default
  consensus's (its reload and the lead's catalogue); the analysis task names no tools (each worker
  adds its own toolkit's catalogue at its turn).
  Raises `ValueError` if `max_iterations < 1`. Reads no environment at import.
  The workers' environment, `tool_retry_cap`, and the toolkit root are no longer
  `build_graph()` parameters — they are consumed when constructing `PersistentSandbox`
  and `DebateToConverge` in `runtime.py`.
- `async run_request(request, *, reviewer=None, io_agent=None, retrieval=None,
  workers=None, lead=None, consensus=None, max_iterations=None, chatter=10,
  monitor=None, monitor_jsonl=None) -> ReviewerReport` — compatibility entry.
  Runs `run_research()` and returns only the reviewer's last report.
- `async run_research(request, *, ..., chatter=10, monitor=None, monitor_jsonl=None,
  report_formats=None, human_handler=None, human_channel=None, run_id=None, resume=False, seats=None) -> ResearchRun` — high-level
  monitored entry. Resolves the raise-to-human channel (`hitl.resolve_handler` — explicit
  `human_handler` → `human_channel` → auto-detect TTY/library), builds the `RunMonitor`, then
  `await run_preflight(human_handler=…, monitor=…)` (the launch-time checklist: `.env` +
  required keys, the author↔reviewer decorrelation, and — when a channel is resolved — a
  **channel ping** that must reply, and last the one paid check, `member_media`, Z1e), so a
  misconfigured/unreachable-human run crashes before any role's model call. The monitor is built **before** the preflight (it was after) so each
  check lands in the run ledger as `preflight.<name>` — otherwise the launch state existed only
  as terminal scrollback that a detached or notebook run never sees, and a preflight failure
  produced no run artifact at all ([J1]a).
  `seats` is the launch's topology (CLAUDE.md §9.4): `{instance: {field: value}}`, the fields of each
  seat's definition this run changes (a value replaces the field whole), passed to `wire_seats` as
  `seat_edits`; an unknown seat or field, or a value that does not validate or resolve (a toolkit or
  pipeline target the contract does not declare, a report the role cannot file), is refused there,
  before the preflight runs (`check_seat_topology`, recorded `unit.seat.refused`), so a bad topology
  spends nothing. A resume reads the seat files its launch wrote and refuses `seats`; its
  authoring-branch heal runs on the target the lead's seat file names (`_resumed_pipeline`).
  It also installs the run's **cost meter** (`observability.install_cost_meter`) before any model
  client exists and pins the monitor's `run_id` to the run's, so every ledger line carries the
  accumulated spend and names the run dir it belongs to; and it records a final `run.summary`
  event (derived from the ledger by `monitor.summary`) after `run.finish` **and** after
  `run.error`, so a crashed run ends on the same digest as a finished one. A `HarnessFault` that
  ends the run untold (`told` unset: the reviewer's, whose parent is the human) is sent to the human
  on the connector's `notify` first (`_tell_human_of_fault`; `run.error` carries `human_told`).
  The resolved handler reaches the seats through the quick channel: `attach_channel(seats, *,
  run_id, run_control, human_handler, monitor)` builds one `hitl.router.SeatRouter` over the
  reviewer, librarian, lead and workers (never the co-lead or status monitor), so any seat can
  `message` any other or the human. **A stop tears down leaf to root, in the run task (ruling
  D8):** `_interrupt_cleanup` runs in the task that opened the MCP client (shielding it into
  another task failed the anyio close, left the shell server running and turned the stop into a
  bare `CancelledError`). Order: agents (`run_control.cancel_resumed()`, resumed seats and awaited
  human replies) → each sandbox (`kill_now`) → the authoring branch (`session.aclose()`, patch
  saved) → the MCP client → `run.interrupted` + `run.summary` → the landing checklist through the
  connector's `notify` (`_stop_checklist`: every step in order — ✓, ✗ with the reason it failed, or
  "– skipped (reason)" — then each command still running that the close cancels, read from the
  connector's `in_flight_commands()` as "/status answer – cancelled by /stop", ending "cleanup
  complete" or "cleanup finished with failures"; a reset with nothing to reset says so) → the connector's `aclose`, last. Every step is bounded and recorded
  (`run.interrupt.step` / `step_error` / `step_timeout` / `step_skipped` with its reason), and the
  caller gets `UserInterruptionError` with its artifacts. A reset `aclose` reports as failed (an
  event, not a raise) is shown ✗ (read back from the ledger, `_ledger_mark`/`_ledger_since`). An
  outer cancel during the cleanup (a caller's timeout), or one that landed together with the stop's
  own (`_spend_cancels`, `outer_pending=`), is held until every step ran, then re-raised.
  The lead's own unwinding leaves an open authoring link to this cleanup (no summary model call, no
  reset before the sandboxes are killed). Once the run ends — by an error, a stop or a finish — the
  run task is unregistered, so a late `/stop` cannot cancel the teardown, and the `finally` does
  not repeat a cleanup that ran. The run's normal `finally` cancels
  resumed seats too, on a finish or a crash (D5), then shuts the sandboxes down, then closes every
  coding session still open (`run_control.authoring_session` and `run_control.unclosed_sessions`,
  sessions whose close raised; each bounded, a failure recorded as `run.teardown.session_error`),
  then the MCP client, the store keys and the connector (C2c). An outer cancel that is not a stop
  (a caller's timeout, a kernel shutdown) runs this same `finally` with the task's cancel count
  spent (anyio 4.16 re-raises a pending cancel when the MCP client's cancel scope exits, #1214),
  as a stop's is; the count stays at 0 and the original `CancelledError` ends the run (a caller's
  `asyncio.timeout` still turns it into `TimeoutError`; a caller's own cleanup can await).
  Residuals of the outer-cancel teardown:
  - a second cancel during the teardown still skips the rest of it, as before;
  - an anyio-scope caller re-delivers its cancel and the teardown aborts (every caller in this
    repository is plain asyncio);
  - an outer cancel during the normal-finish teardown is not spent;
  - with nested expired timeouts, the outer one may misreport (the count it reads is spent).
  Residuals of instance identity (§9.7, C3):
  - the starting units' `unit.spawn` lines precede `run.start` (they open as `wire_seats` ends);
  - `cost.call` events carry no instance (their actor is the model role, not the unit), so a
    per-instance cost (step 6b) needs the instance on them;
  - graph and strategy events name units by literal actor strings (`"reviewer"`,
    `"librarian_io"`, `"analyst_lead"` beside the seats' `agent_key`), equal today but not read
    from the seat.
  The stop's cleanup closes the unclosed sessions in its toolkit step,
  after the live one, each its own reported step ("unclosed coding session i closed"); a reset
  whose patch could not be saved is ✓ "reset; saving its patch failed". A live session whose
  coder disconnect raised after its reset is two lines: the reset (✓, with its patch) and
  "coder disconnected ✗" with the error (C2d). The reset line is read from the ledger only when
  the close ran through (it returned, or it raised that recorded disconnect error itself); a close
  that timed out or was cancelled keeps the step's own failure. `run.resume.heal` carries the heal's `note`. A
  `run_control.fatal` (a resumed seat's `ReactBudgetExhausted`, ruling D6) cancels the run task;
  `run_research` then runs `_interrupt_cleanup(..., fatal=)` in the run task itself (kill, the
  authoring-branch repair, close; recorded as `run.error`, not `run.interrupted`) and raises it.
  Once `graph.ainvoke` returns, the run task is unregistered (nothing may cancel the teardown) and
  `fatal` is checked once more. A human stop that came first wins over a later failure.
  A setup step after the preflight that fails (or a stop landing mid-setup) closes what the
  setup opened, leaf to root, on one `contextlib.AsyncExitStack` (D1d): first the run task is
  unregistered and the signal handlers restored (a stop during the closes then cuts none short
  and keeps the setup's error), then the checkpointer, each sandbox (a half-started one too),
  the MCP client (a half-started one too), then the connector; once the graph is built the
  stack lets go and the teardown above owns them. A setup failure after `run.start` records
  `run.error` and `run.summary` before the closes, as a failure inside the graph does; a stop
  landing mid-setup takes a stop's path (`_interrupt_cleanup` in the run task, the checkpointer
  closed first; a tools server not yet made is a skipped step; the signal handlers restored after
  it, as for a stop during the graph; `UserInterruptionError`), D1e. A `run.error` that cannot be
  written leaves the setup's error standing and the closes still run.
  Every close in the setup teardown and the run's `finally` (sandboxes, MCP client,
  checkpointer; the connector already was) goes through `_closed`: a close that raises is
  recorded as `run.teardown.<what>_error` and never replaces the run's own outcome.
  Missing dependencies are constructed from `config/models.yaml`. Reads
  `tool_retry_cap` and the toolkit contract (`toolkits:`: its root, authoring branch and default
  environment) from `config/orchestration.yaml`, read once before the preflight and the contract bound
  then (`bind_run_contract`); the workers' REPL and shell run in the toolkit's default environment
  (`SandboxSettings.from_config`).  Creates per-run workspace
  (`<runtime_dir>/runs/{run_id}/`; `runtime_dir` from `config/orchestration.yaml`), spawns one `PersistentSandbox`
  per `AnalystWorkerAgent`, assigns each worker's `sandbox`,
  then tears all sandboxes down after the graph completes or raises.
  Returns the request, final verdict, final state, and `RunMonitor`. Optional `run_id` pins
  the workspace/report/JSONL dir (defaults to an auto-generated uuid) — used by the detached
  entry below; otherwise behavior is unchanged.
  **Durable resume (§12):** the graph is always compiled with a per-run `AsyncSqliteSaver`
  (`run_dir/checkpoint.sqlite`, `thread_id=run_id`, `durability="sync"`) so `ResearchState` is
  snapshotted after every node. `resume=True` re-enters from the latest snapshot — continuing at
  the last *completed* node (the in-flight node's transient ReAct history is not persisted, so it
  re-runs); with no checkpoint it starts fresh. A missing `langgraph-checkpoint-sqlite` package
  fails at the `checkpointer_available` preflight (no silent non-durable run). Resume needs a
  stable `run_id`. **On `resume=True` it first heals a dirty authoring branch** (Stage 2 —
  `merge_flow.heal_toolkit_branch_if_dirty`, run *before* the preflight so the clean-tree check
  passes) that a hard-kill during tool authoring may have left behind, recording a `run.resume.heal`
  monitor event; without this the preflight would refuse the resume and loop forever. Once the
  launch binds the configuration's toolkit contract, and before the preflight, a resume whose stored
  receipts recorded a toolkit the contract no longer declares is refused
  (`toolkit_contract.check_resumed_toolkits`, naming both names; Phase 3 step 2): recorded on the
  ledger as `run.resume.refused` (level 1, `{run_id, error}`) and raised as the launch's
  `PreflightError`, ending the launch as a failed preflight does (`_check_resumed_toolkits`).
- `async run_research_nohup(request, *, chatter=10, report_formats=None, human_channel=None,
  max_iterations=None, run_id='auto', overwrite=False, resume=False, poll_s=5.0, stream=<cell stdout>) -> ResearchRun`
  (`graph/detached.py`) — runs the pipeline in a **detached** child (`python -m auto_research`
  in its own session via `start_new_session`), so a killed kernel (logout) does not kill it;
  re-running the same call **reconnects** by a deterministic `run_id` (`'auto'` = `sha256`
  of the request; a named string forces a distinct run, validated path-safe). `overwrite=True`
  erases an existing run and starts fresh but **refuses if it is still alive**. Liveness is
  process existence (`backend.pid` = pid + `/proc` start-time, PID-reuse-safe; a **zombie**
  reads as dead — a backend that died at preflight lingers unreaped in its spawner's process
  table and must not block overwrite), never log freshness. **Live progress streams to `stream`** (default: the current cell's `sys.stdout`,
  resolved at call time so it follows ipykernel's per-cell rebinding; pass `None` to silence)
  by following the run's `monitor.jsonl` chatter-filtered — identical to a non-detached live
  run — so detaching does not cost the live view. Output is reconstructed from that `monitor.jsonl`
  + terminal `result.json` (written by the CLI backend); `human_channel='cli'` is rejected (a
  detached child has no stdin). Raises `RunDied` (carrying the run_id, reason, log path, and
  reconstructed partial markdown) when the process died without writing a result — honest, no
  silent relaunch. **`resume=True`** turns that death into recovery instead: a dead backend (or
  one that crashed with a `failed` marker) is **re-launched under `--resume`** to continue from
  its checkpoint; `resume` and `overwrite` are mutually exclusive (overwrite wipes the checkpoint).
- `RunDied(run_id, reason, *, log_path=None, partial='')` — a detached run ended without a
  usable result (process died mid-run, or the pipeline raised).
- `ResearchState` — `TypedDict`; see the Architecture paragraph. `literature` and `verdicts`
  accumulate (`operator.add`), `literature_receipts` merges by handle, `human_nudges` and
  `human_thread` accumulate. A checkpoint without `arrived` came from the graph before 2026-09-25
  and `run_research(resume=True)` refuses it (`_refuse_pre_sole_io_checkpoint`).
- Monitor events are optional. When a monitor is supplied, graph nodes record
  node starts, search strategy/results, local retrieval paths, analyst reports,
  worker tool-result summaries (via consensus/agents), reviewer verdicts, and report
  composition events.
- `IOAgentLike` / `ReviewerLike` — minimal protocols for dependency injection.
- The graph routes on the reviewer's `assign_to` alone. Its `follow_up` becomes the librarian's
  `research(follow_up=…)` or the analysts' instructions; a report to the human is published and
  sent. `max_iterations` caps librarian and analysis passes per run; a human reply changes no
  budget (the human nudges, the reviewer assigns).
- Live graph verification is opt-in (`--live`) through `run_research`:
  `tests/test_live_b_run.py`, `tests/test_live_blue_reviewer.py::test_human_replies_return_to_the_reviewer_until_done`
  and `::test_a_real_librarian_report_reaches_the_reviewer` (the reviewer scopes, a real librarian
  files, the reviewer's next turn reads it; the cell stops the run at that verdict).
- Live sandbox verification is opt-in:
  `pytest tests/test_live_sandbox.py --live -s`.
  Writes logs under `logs/dev/step-11/`.
- LangGraph Studio: run `langgraph dev` from the repo root (requires
  `langgraph-cli[inmem]`). Server binds to `localhost:2024` on the remote
  machine. Over SSH, forward the port locally:
  `ssh -L 2024:localhost:2024 your_server`, then connect Studio from your
  laptop at `https://smith.langchain.com/studio/?baseUrl=http://localhost:2024`.
  Alternatively run `langgraph dev --host 0.0.0.0` and use the server's IP.
  Entry point: `src/auto_research/graph/serve.py:graph`.

## Dependencies
- External: `langgraph`, `langgraph-checkpoint-sqlite`.
- Internal: `auto_research.agents`, `auto_research.units`, `auto_research.consensus`,
  `auto_research.models`, `auto_research.retrieval`, `auto_research.schemas`,
  `auto_research.monitor`, `auto_research.hitl`, `auto_research.sandbox`, `auto_research.store`,
  `auto_research.provenance`, `auto_research.report`, `auto_research.toolkit_contract`,
  `auto_research.preflight`.

## Dictionary-level reference
- `ResearchState` — TypedDict for the graph state; `verdicts` is an accumulated list of
  `ReviewerReport`s, `verdict` the final one. Tool queues/results are not graph state; tool calls run inside analyst
  workers and are recorded in the run ledger, which is every seat's session history.
- `IOAgentLike` — protocol with `async research(request, *, follow_up) -> LiteratureReport` and
  `last_receipts: dict[str, Receipt]`.
- `ResearchState` literature keys: `literature: list[LiteratureReport]` (accumulated),
  `literature_receipts: dict[str, Receipt]` (merged): the receipts each filed `LiteratureReport`
  cites (its findings' `support` handles and the handles bound in its summary and claims), never
  every document the librarian opened (`_literature_cited`; user ruling 2026-11-03: only a report
  filed through `turn_end` is citable downstream, the edge worker → lead's shape). The reviewer
  admits them to its scope and lists them as `literature_documents`; any other document stays
  viewable with `view_receipt`. The live cell
  `tests/test_live_blue_reviewer.py::test_a_real_librarian_report_reaches_the_reviewer` checks
  through `run_research` that the reviewer's turn after a real librarian pass admits every receipt
  `_literature_cited` hands on.
- `ReviewerLike` — protocol with `async review(request, *, arrived="request", literature=(),
  literature_receipts=None, report=None, previous=(), human_nudges=(), human_files=(),
  budgets=None, human_attended=False, render=None) -> ReviewerReport`.
- `END_REPLY = "done"` — the whole human reply that ends the run.
- `_version_dir(run_id, k)` — the k-th report-to-the-human folder `report/v<k>/` (with `figures/`).
- `_report_message(report, *, attached)` — the human's message: title, abstract, how to reply;
  the sections too when no PDF is attached.
- `_refuse_pre_sole_io_checkpoint(existing)` (runtime) — raises on a pre-2026-09-25 checkpoint.
- `attach_reviewer_runtime(reviewer, *, run_id, toolkit_root, run_monitor=None, run_control=None,
  retrieval=None, web_source=None)` — the reviewer's production wiring: its key
  `reviewer` (its channel address; a pre-wired key stays), its stop channel when `run_control` is
  given, tools via `readonly_tools_for("reviewer")` with `retrieval` defaulting to
  `SqliteRetrievalBackend()` and `web_source` to `WebSource()` (a caller cannot leave the reviewer
  without production's web tools; a pre-wired `tools` stays), `report_dir`, the run's
  `ReceiptStore`. The human reaches it through `attach_channel`. Called by `run_research` and by
  live cells so they drive the same reviewer.
- `stamp_run_environments(run_id, *, analysis=None) -> str` — the launch's environment stamp (env
  plan B1): the run's `ReceiptStore.default_env` takes the orchestrator's fingerprint
  (`host_environment`) with its lock written (`fingerprint_and_lock` into `env_lock_dir`); with
  `analysis` (an `Environment`), its lock is written too. Returns the fingerprint; raises when an
  environment cannot be read (`run_research` records `env.fingerprint.error` and runs on).
- `SandboxSettings(environment, catalogue=None, probe=None)`; `.from_config(orch=None, contract=None)`
  — a toolkit's (`contract`, default the first declared) default environment
  (`env.analysis_environment`), the environments a unit on it may list (`env_catalogue`) and the
  default environment's `env.yaml` probe (the `bash_exec` description's example). One definition per
  toolkit: the REPL and the shell of every caller on that toolkit come from it.
  `_worker_toolkits(workers, given, orch=None)` — each worker's toolkit (`toolkit_contract.unit_toolkit`
  of its definition) and settings by index: `given` for the first declared toolkit, another's from the
  configuration, built once per toolkit.
- `bind_run_stores(orch, run_id)` / `release_run_stores(run_id)` — the same for the `stores:` block
  (`store.config.bind`): bound before the preflight from the configuration the run read once, held for
  the run; a run declaring other stores (or an invalid block) while one holds them is refused; with none
  holding them an absent or invalid block binds nothing (the preflight's `store_config` refuses it).
- `async start_run_stores(run_id, keys, monitor)` — the run's store launch step (S4, ruling B), before the
  preflight, per bound store: started when local and `store_config` accepts it (`store.health.refusals`;
  `store.launch.start` on a thread, a running set shared; recorded `store.launch`); required ready
  (`store.health.ready_problems`, in the preflight items' words); the dead runs' keys swept
  (`sweep_dead_runs`); then reconciled (`store.reconcile.reconcile(store, run=, conn=, s3=)`, recorded
  `store.reconcile`) as the run's own reconciler login (`keys.issue(store, RECONCILER_UNIT, "reconciler")`,
  S3 reader policy, its key signing the pass). A failure is recorded (`store.launch.error`) and raised.
  `RECONCILER_UNIT = "reconciler"`.
- `RunLaunch(run_id, monitor)` — the run's launch step and its end as one seam (S13a, main's ruling 4),
  used by `run_research` and by live cells driving roles outside the graph (`tests/live_store.run_stores`).
  `.keys` (`store.keys.RunKeys`), `.orch` (the configuration read once by `start`). `async start()` →
  the configuration: `record_run_process`, `load_orchestration_config`, `bind_run_contract`,
  `bind_run_stores`, `start_run_stores(run_id, keys, monitor)`. `hold(control)` sets
  `control.credentials = keys` (a stop's cleanup revokes them in its order). `async revoke()` (recorded
  through `_closed("credentials", …)`, never raised, idempotent); `release()` (`release_run_contract`,
  `release_run_stores`); `async end()` = revoke, then release. As an async context manager it starts on
  entry, ends at once when the start fails, and ends on exit. `run_research` calls `start` before its
  preflight, `end` when the launch fails, `hold` once its `RunControl` exists, `revoke` in the setup's
  stack and the graph teardown, `release` when the setup fails, and `end` in its outermost `finally`
  (the teardown order unchanged, except that a failed launch now revokes before it releases). Tests:
  `tests/test_run_launch.py`.
- `StoreNotReady(RuntimeError)` — a store's servers are not running here: `start_run_stores` raises
  it, with the store's own words, when `store.launch.start` refuses or `store.health.ready_problems`
  names its `store_servers` item; every other failure of the launch step (a refused admin key, a
  missing bucket, another catalog schema, sweep, keys, reconciler) is raised as itself. The live
  cells skip on it, and on a store absent from the host (admin variables unset, its folders
  missing), and fail on everything else, configuration defects first (`store.health.config_defects`;
  `tests/live_store.run_stores`, `require_store`).
- `async wire_seats(seats: RunSeats, *, run_id, orch, keys, monitor, run_control, toolkit_root,
  sandbox_settings, closing, human_handler=None, reviewer=None, io_agent=None, lead=None, workers=None,
  retrieval=None, seat_edits=None, resume=False) -> RunSeats` — every graph seat wired as `run_research` wires it (Phase 3 step 1
  C3), one function for the run path and for `tests/invariants/drivers.py`: a seat left out is built
  from the configuration (the first `DEFAULT_WORKER_COUNT` `analyst_worker` members); each seat's own
  file seeded with `seat_edits` (on a `resume`, read back) and the pipeline target bound
  (`wire_seat_files`, `RunSeats.pipeline`); the run's
  workspace folders; `attach_librarian_runtime`, `attach_reviewer_runtime`, `wire_lead`; monitor and
  stop channel on every seat; the human's commands (`command_context`) on a connector with
  `attach_commands`; the run's registry over every declared toolkit (`RunSeats.registry`: the
  analysis task's catalogue); the workers' shell servers, one per worker on its own toolkit
  (`worker_mcp_client`, started, loaded); the workers' store keys, REPLs, openers and per-toolkit
  registries (`attach_worker_runtime`); every
  seat's opener handed to the units' processes (`UnitProcesses.adopt`); the quick channel
  (`attach_channel`); each starting unit opened on the ledger (`open_unit_instances`). `seats` is
  filled as it goes, so a stop landing part-way finds the started shells and REPLs. `closing` receives
  the closes a later setup failure runs (the units' processes, REPLs, units' ends); once the run is under way the caller
  drops it and ends the run with `end_run` or a stop's cleanup.
- `RunSeats` — `reviewer`, `io_agent`, `lead`, `workers`, `retrieval`, `registry`, `mcp_client`
  (the units' processes, `UnitProcesses`; the name is the shell client's it replaced, which the
  teardowns close), `sandboxes`, `router`, `pipeline` (the lead seat's grant, or None); `all` = the reviewer, the librarian, the lead, then the
  workers.
- `UnitProcesses(shells=None, tmps=())` — the run's per-unit processes (step 3, L1c): `shells`
  (instance → its `MCPToolClient`, one per executing unit, from `worker_mcp_client`), `openers` and
  `tmps` (each executing unit's private `/tmp`), filled by `worker_mcp_client` (shells, fresh `/tmp`s),
  `attach_worker_runtime` (each worker's opener and `/tmp`, whoever made the `UnitProcesses`) and
  `wire_seats` (`adopt(seats, tmps=())`: the reviewer's and the lead's openers). `.shell(instance)`;
  `async .start()` the shells in order; `.start_openers()` (each also starts at its first call);
  `async .shutdown()`: every started shell, newest first (each holds an anyio cancel scope of the
  task that started it), then every opener (synchronously), then each `/tmp`, each step in a
  `finally`, so a failing shell, a stop's bounded step or an outer cancel still ends every shell and
  opener and removes every `/tmp`; the first error (a cancel first) is raised at the end. An empty
  one (`UnitProcesses()`) serves workers run without a shell (tests, live cells), so their teardown
  still ends their openers and `/tmp`s. `list_kinds`/`describe`/`schema`: the tools the shells
  declare (each runs the same server), for `ToolkitRegistry.load_mcp`.
- `unit_tmp(run_id, instance, *, fresh=False) -> Path` — a unit's private `/tmp` (`jail.private_tmp`
  label `unit`, workspace its own folder) of an executing unit: shared read-write by its REPLs and
  shell, read-only by its opener; `fresh` empties it first, at the unit's start (`worker_mcp_client`),
  never at a REPL's restart; removed by its `UnitProcesses`.
- `unit_reach(unit, *, run_id, instance)` → `units.Reach | None` — the unit's resolved reach
  (`units.resolve_reach` over its definition), the folders the runtime owns made first
  (`units.make_runtime_roots`: a jail binds only a folder that exists when its process starts); `None`
  for a seat that is no unit.
- `unit_opener(unit, *, run_id, instance, tmp)` → `Opener | None` — the unit's opener
  (`sandbox.opener.Opener.for_unit` over its reach), unstarted, set as `unit.opener` (an existing one
  is kept); `tmp` the unit's `/tmp` (a worker's `unit_tmp`) or `None` (the reviewer's, the lead's: an
  empty one of its own, made at its start, removed at its close). It reads only the reach. None for a
  unit that reads nothing (the librarian) or a fake.
- `async prepare_run_environments(run_id, orch, monitor) -> (SandboxSettings,
  Exception | None)` — the environments reconciled (`_reconcile_environments`, in every declared
  toolkit), the first declared toolkit's analysis settings, the store stamped
  (`stamp_run_environments`; each other toolkit's analysis environment's lock written too); the stamp's error is returned for the caller
  to record once the ledger is open (`run_research`) or to raise (the drivers).
- `default_consensus(orch, *, run_id, monitor, registry, pipeline, human_handler=None,
  run_control=None) -> DebateToConverge` — the analysis pass production runs (caps from `orch`, the
  lead's pipeline on its target toolkit's root and authoring branch, `pipeline` = `RunSeats.pipeline`,
  None for no pipeline; worktrees under `<run>/authoring`).
- `command_context(run_control, *, reviewer, io_agent, lead, workers, monitor, run_id)` — the
  human's slash-command context (`hitl.commands.CommandContext`: roster, ledger, status model,
  stop channel); the drivers send `/stop` through `dispatch_command` with it.
- `async open_unit_instances(seats, monitor)` / `async close_unit_instances(monitor, reason)` —
  `unit.spawn` for each starting unit (depth 0: instance = `agent_key`, definition =
  `definition_name`, no parent, no call; CLAUDE.md §9.7) and `unit.end` for every instance still
  open (recorded, never raised, idempotent). Ends: `end_run` ("the run ended"), a stop's cleanup
  after its first step ("the run was stopped" / "the run failed"), a run error before `run.error`,
  a setup failure before its `run.error`, and the run's last `finally` (whatever is still open).
- `take_stop(task) -> bool` — the run task takes the cancel that delivered a stop or a channel
  failure and spends any other counted with it; returns whether an outer cancel came along. The
  three stop/D6 paths of `run_research` and the drivers' turn call it.
- `async end_run(run_control, *, sandboxes, mcp_client, launch, human_handler, monitor)` — the
  run's own teardown when no stop's cleanup ran (D8, leaf to root): resumed seats (bounded), units'
  ends, REPLs, coding sessions left open (C2c), the units' processes (each shell, then each opener and
  each unit's `/tmp`: `UnitProcesses.shutdown`, the "MCP closed" step of a stop's cleanup too), the
  store keys, the human channel.
- `report_formats_for(orch, requested=None) -> list[str]` — the run's report formats, validated.
- `async check_seat_topology(run_id, edits, *, resume, monitor, reviewer=None, io_agent=None, lead=None,
  workers=None)` — the launch's topology checked before the preflight: a resume takes no edits, a
  resume whose seat files exist reads them against the run's seat record, else
  `units.seats.seat_definitions` over each seat's template and edits; writes nothing; a refusal is
  recorded (`unit.seat.refused`, level 1) and raised (`SeatError`). `_seat_classes(...)` (each unit seat
  as its role class; the default workers counted as `default_workers` builds them) and `_templates`
  (each seat's role template; the holders: lead-class seats) serve it and `wire_seat_files`; both
  check the target against another run's (`_check_target`) before anything is written.
- `async wire_seat_files(run_id, units, *, edits=None, resume=False, monitor=None) -> {instance: Seat}`
  — each unit seat of `units` runs from its own file (`units.seats`): seeded from its role's template
  with its `edits` (checked by `seat_definitions`), or on a `resume` whose files exist read back against
  the run's seat record (edits refused in every branch; a resume whose launch wrote no files seeds them
  from the templates); each hash mirrored on the ledger (`unit.seat`); the lead seat's grant bound as
  the pipeline target (`bind_pipeline(shared=)`: another target while another run of the process holds
  the contract is refused); each seat set on its unit (`_run_on_seat`: `seat`, `definition`, and a model
  role or prompt the file changes against what the unit ran on: that role's first member, §6, and that
  prompt). `_resumed_pipeline(run_id)` — the target a resume heals: the lead seat file's grant, read
  against the record; the lead template's for a run without seat files.
- `default_workers(*, monitor=None, human_handler=None)` — the workers when the caller names none (each then runs from its seat file, `wire_seat_files`):
  one per member of the model role the worker's definition names, the first `DEFAULT_WORKER_COUNT`,
  each holding that definition (`wire_seats`, `_default_graph`).
- `async end_units(run_control, monitor, reason)` — the resumed seats cancelled (bounded), then every
  open instance ended (`close_unit_instances`): `end_run`, the error path and the setup-error path.
- `async start_seat_backends(seats)` — each worker's REPL, then each unit's opener, started
  (`run_research` after `run.start`; the drivers after wiring).
- `async wire_lead(lead, *, run_id, toolkit_root, keys, run_monitor=None, run_control=None,
  retrieval=None, web_source=None)` — the analyst lead's wiring as `run_research`
  gives it, one call for the run path and for live cells driving a real lead: the lead's own login
  to the store its definition names (`reach.stores`), issued into `keys` (`issue_unit_keys`), then `attach_lead_runtime` with that
  catalog, `retrieval` (default `SqliteRetrievalBackend()`) and `web_source` (default `WebSource()`);
  the lead reaches the human through the quick channel and `run_cycle(human_handler=)`, never this
  wiring. `run_research` wires its
  lead only through it. Tests: `tests/test_run_launch.py`.
- `record_run_process(run_id)` — writes `ledgers/<run>/runtime.json` (`RUN_PROCESS_FILE`: host, pid, the
  pid's start time), first thing in `run_research`'s launch; a resumed run overwrites it.
  `run_process_record(run_id)` → the record or None. `run_process_alive(run_id)` → True/False only for a
  well-formed record of this host (string host, integer pid and start time), None when unknown here (no
  record in this runtime dir, a malformed one, another host); nothing reads None as dead. `async sweep_dead_runs(store, run_id, monitor)` → the runs
  revoked: every other run with live keys in the store whose process is known gone, liveness checked
  again before each principal (`store.credentials.sweep`; a failed revoke `store.credentials.sweep_error`, level 2, the launch goes on).
- `async issue_unit_keys(keys, units, monitor) -> {unit: Credentials}` — `units` maps each instance
  name to its `UnitDefinition`; each unit's keys to the store its definition's `reach.stores` names,
  of the role named there (step 3, L1a), recorded per unit (`store.credentials.issue`: role,
  principal, key id; never a secret); a unit naming no store gets none; `{}` when the run binds no
  store; raises `RuntimeError` naming the unit and its definition when the run binds stores without
  the one it names (the `unit_definitions` preflight refuses that configuration first). The loader
  allows `reach.stores` only on a definition whose keys have a user (an execution backend or the
  `catalog` tool set), so no named store is ignored. `run_research` issues the workers' (`producer`,
  for their REPLs) and the lead's (`reader`: the runtime runs its catalog queries; it runs no tool
  process, step 0b S9).
- `bind_run_contract(orch, run_id)` / `release_run_contract(run_id)` — binds the process to `orch`'s
  toolkit contract (`toolkit_contract.bind`) and holds it for the run; `run_research` binds with the
  configuration it read once, before its preflight, and releases when it ends however it ends, so
  every reader (`toolkit()`) sees the contract the run was launched with; the last run to release it
  unbinds the coding pipeline's target (`toolkit_contract.unbind_pipeline`). While a run of the process
  holds it, a run whose configuration declares another contract (or an invalid block) is refused; a
  run with the same contract shares it; once none holds it, a later run binds its own configuration's
  whole contract. With none holding it, an invalid block binds nothing; the preflight's contract
  check refuses it.
- `_builtin_server_config(environment, toolkit_root, cwd=None, probe=None, *, reach, tmp=None)` — one
  unit's builtin shell server (step 3, L1c) in `environment`, over the unit's reach (`units.Reach`,
  required: no caller gets a jail it did not name), its home its unit's own (keyed by the reach's first
  written folder) and its `/tmp` (`tmp`, left to the unit's starter; default its own, removed with it,
  config key `private_tmp`): a pipeline one through `envs.in_environment` (activation
  sourced inside the jail; `bash` the launched command, `-P -c <source>` passed through), a human one
  from its activation script; `AR_ENV_PROBE` carries `probe`; the jail (unconditional, D25: the argv
  starts with bwrap) and private folders as the REPL's. `PYTHONPYCACHEPREFIX` is the environment's
  bytecode cache (`envs.bytecode_cache(environment, runtime_data_dir() / "pycache")`, made at the
  first start of its fingerprint), its root bound read-only, so a start compiles none of the server's
  imports; else the shell's own home (logged), never the unit's shared `/tmp`. Never an in-tree
  `__pycache__`. The commands `bash_exec` runs keep a writable prefix in that home
  (`builtin_server.COMMAND_PYCACHE`).
- `worker_mcp_client(workers, *, run_id, toolkit_root=None, sandbox_settings=None)
  -> UnitProcesses` — the workers' processes, unstarted: one shell server (`bash_exec`) per
  `AnalystWorkerAgent` (`_builtin_server_config` on the worker's toolkit's checkout, in that toolkit's
  default environment, `_worker_toolkits`; `toolkit_root` stands one checkout in for all, inside the
  jail, the run folder as its cwd, over the worker's reach: its own folder written, the rest read)
  with the worker's `/tmp`, made fresh here (the worker's start). Settings default to the configured
  ones. The caller starts them, loads them into the registry and shuts them down; `run_research` and
  the worker live cells build theirs here.
- `attach_librarian_runtime(io_agent, *, run_id, run_control=None)` — the librarian's production
  wiring (its key, its report folder, its stop channel, the run's one `ReceiptStore`; a pre-wired
  field stays; a store that cannot open raises), called by `run_research` and by live cells so
  they drive the same librarian (`tests/test_live_blue_librarian.py`).
- `readonly_tools_for(role, *, roots, retrieval=None, web_source=None, catalog=None, opener=None) -> ReadOnlyToolProvider` — the read-only inspection loop production gives the
  `reviewer` or the `analyst_lead`. The two differ on purpose: the lead gets the stores' catalogs
  (`catalog`: store name → its own reader-class login; `catalog_query`) and is denied the paper
  knowledge base (`text_search`), because it
  investigates toolkit source and the data rather than literature; the reviewer is given no catalog
  whatever `catalog` holds. Any other role raises rather than receiving a default loop.
- `attach_lead_runtime(lead, *, run_id, toolkit_root, run_monitor=None, run_control=None,
  retrieval=None, web_source=None, catalog=None)` — the lead's production wiring:
  key, report folder, receipt store, monitor, stop channel, `readonly_tools_for("analyst_lead",
  catalog=catalog)` over its reach (`roots` = the resolved reach's `read`, `_reach_read`; a pre-wired
  `tools` stays) and its opener (`unit_opener`, an empty `/tmp` of its own), which answers every read
  of those tools (`_give_opener` hands it to pre-wired ones too); `attach_reviewer_runtime` gives the
  reviewer the same. `run_research` passes the lead's login to the
  store its definition names (`issue_unit_keys`), revoked with the run's keys.
- `_reach_read(unit, *, run_id, instance)` — the folders a unit reads (its resolved reach's `read`:
  for the reviewer and the lead the run directory, the papers, the toolkit checkouts; report files
  are not among them, they live beside the ledger); `()` for a seat that is no unit.
  `readonly_roots_for` retired (step 3 L1d). `_give_opener(unit, opener)` — sets it on `unit.tools`
  unless they hold one.
- `attach_worker_runtime(workers, *, run_id, registry=None, toolkit_root=None, sandbox_settings=None,
  mcp_client, run_control=None, credentials=None, reconciler=None) -> list[PersistentSandbox]` —
  each worker runs its definition's one toolkit (step 3 L1g-a): its REPL on that checkout in that
  toolkit's default environment (`_worker_toolkits`), its registry that toolkit's only (one
  `ToolkitRegistry(contract)` per toolkit, shared by the workers on it, loaded with `mcp_client`'s
  shell tools); `registry`/`toolkit_root` stand one registry and one checkout in for every worker's
  (a caller's fixture), the run path passes neither;
  `mcp_client` (a `UnitProcesses`, required) receives each worker's opener and `/tmp`, so its
  `shutdown` ends them whoever made it; gives each `AnalystWorkerAgent` its stable key,
  report directory, one persistent sandbox and the registry, and registers the sandbox's aborter
  so a human stop cancels an in-flight tool call. Returns the sandboxes for the caller to shut
  down. Each REPL runs over its worker's reach and `/tmp` (`PersistentSandbox(reach=, tmp=)`) and
  calls its worker's own shell (`mcp_client.shell(key)`); each worker gets its opener
  (`worker.opener`). With `credentials` (`issue_unit_keys`), each worker's REPLs get
  its store keys (`PersistentSandbox(store_env=)`, never its shell) and the worker its view of the store's
  records (`worker.store_records`, `store.records.StoreRecords` with its principal and run; writable: the
  store's buckets for a producer, none for a reader), passed to its `SandboxToolProvider`.
  **Without it a worker has no tool loop**: `analyze()` raises before any model call unless a
  sandbox and a registry are both attached (ruling Q3, 2026-11-21).
- `bind_definition(seat)` — loads a graph seat's unit definition (`units.unit.Unit.definition`: its seat's file once `wire_seat_files` ran);
  each `attach_*` seam calls it first, so a definition that does not load fails as the seat is
  wired, at launch; a duck-typed fake that is no unit is left alone.
- `build_graph(..., human_handler=None)` — constructs and compiles the six-node state graph
  (`review`, `literature`, `analysis`, `finalize_run`, `compose_report`, `human`).
- `run_request(request, ...)` — compatibility entry point; delegates to
  `run_research()` and returns the reviewer's last `ReviewerReport`.
- `review_arguments(state, *, run_id, max_iterations, formats, ledger, human_attended) ->
  (arguments, ReviewerRender)` / `literature_arguments(state) -> dict` (`builder.py`, C3) — the
  review and literature nodes' arguments from the graph's state, one function for the node and for
  `tests/invariants/drivers.py`.
- `run_research(request, ...)` — monitored high-level entry point; returns
  `ResearchRun`. Reads `tool_retry_cap` and the toolkit contract from
  `orchestration.yaml`, starts one
  persistent sandbox per analyst worker, and shuts down sandboxes/MCP clients in
  `finally`.
- `ResearchRun(request, verdict, final_state, monitor)` — result object with
  `.markdown()` for grouped monitor output and `.summary()` for the end-of-run digest block
  (renders the recorded `run.summary` event, so a reconnected/replayed run reports exactly what
  the run computed).
- `_default_graph()` — synchronous; builds the compiled graph with all defaults from
  config. Called at import time by `serve.py` for LangGraph Studio.
- `load_orchestration_config(path=None)` — loads the configured `orchestration.yaml`; returns a
  dict. `None` asks `auto_research.config_paths`, resolved per call rather than captured as a
  default argument (which would be evaluated at import and pin the answer before a caller could
  point the process elsewhere).
- `serve.py` — LangGraph Studio entry point; exposes `graph = _default_graph()` at
  module level so `langgraph dev` can import it. Referenced by `langgraph.json`.
- `DEFAULT_WORKER_COUNT` — default analyst worker count (currently 2).

## Changelog
Compacted 2026-11-21 (D1); detail in git history.
- 2026-05-26 -> 2026-09-24 — Phases 1–2: the six-node graph, per-run workspace, per-worker
  sandboxes and the MCP lifecycle; detached runs (`run_research_nohup`, `RunDied`) and durable
  resume (`AsyncSqliteSaver`, branch heal); the read-only tools and worker wiring extracted; the
  literature node as one librarian pass; `ReviewerReport` and `ReviewerRender`.
- 2026-09-25 — the reviewer is the sole I/O (human ruling, R1): START → `review`, one router on
  `assign_to`, `human` an edge endpoint, `v<k>/` report folders, earlier checkpoints refused.
- 2026-10-06 -> 2026-10-18 — the shell server jailed (F20); `report_html`; `/stop` tears down leaf
  to root in the run task (ruling D8); a resumed seat's `ReactBudgetExhausted` ends the run (ruling
  D6).
- 2026-11-03 -> 2026-11-05 — `attach_librarian_runtime`; the librarian → reviewer edge carries only
  what the filed report cites (user ruling 2026-11-03, `_literature_cited`); a failed pass returns to
  the reviewer with no report and its kind (A4b, A4c); unclosed coding sessions closed at teardown
  (C2c, C2d); environment builds report progress (D1, D1b); the connector closed last, the setup
  under one exit stack, a stop mid-setup through the stop's cleanup (D1c–D1e, rulings); the paid
  `member_media` probe last in the preflight (Z1e).
- 2026-11-09 -> 2026-11-12 — Phase 3 steps 0a/0b: the toolkit contract bound per run
  (`bind_run_contract`); `SandboxSettings` from the toolkit's default environment; the shell server
  always jailed (ruling D25); live cells drive the production seams (rulings D23, W9f); the stores'
  launch step, keys and sweep (`start_run_stores`, `issue_unit_keys`, `RunLaunch`, `wire_lead`,
  `StoreNotReady`; rulings B and main's 1–6); the obs-db leaves the graph (S9).
- 2026-11-18 -> 2026-11-21 — Phase 3 step 1: the nodes contain `UnitTurnFailed` (A2); an untold
  `HarnessFault` reaches the human before `run.error` (A3); every `attach_*` loads its seat's
  definition (`bind_definition`, C2); per-seat wiring as production functions (`wire_seats`,
  `prepare_run_environments`, `default_consensus`, `command_context`, `take_stop`, `end_run`,
  `start_seat_backends`, `review_arguments`, `literature_arguments`) and unit instance identity
  (`open_unit_instances`, `close_unit_instances`, `end_units`), C3. Outer-cancel teardown fixed
  (user-approved: a cancel that is not a stop spends the count, then re-raises; residuals under
  Interfaces). Step 4a-2 (ruling R1): the shell server's read-only bytecode cache. Live cells follow
  the blue/red convention (user ruling 2026-11-21): the human-reply cell is
  `tests/test_live_blue_reviewer.py::test_human_replies_return_to_the_reviewer_until_done` (an honest
  human; the hostile script retired), the librarian-edge cell in the same file (test only).
- 2026-11-22 — Phase 3 step 3 (L1a): `issue_unit_keys(keys, {instance: definition}, monitor)` reads each
  unit's store and role from its definition's `reach.stores` (the store config's `roles` patterns are
  retired); `wire_lead` reads the lead's own definition (`Unit.definition`), so the lead passed is a
  real `AnalystLeadAgent` (tests: `tests.seats.no_call_lead`).
- 2026-11-22 — Phase 3 step 2 (S2): `run_research(resume=True)` refuses a resume under a renamed toolkit
  before its preflight (`toolkit_contract.check_resumed_toolkits` over the run's stored receipts).
- 2026-11-22 — S2 review fixes: the resume refusal is recorded (`run.resume.refused`) and raised as `PreflightError`; an unreadable contract is left to preflight `toolkit_contract`.
- 2026-11-22 — Phase 3 step 3 (L1c): per-unit processes. `worker_mcp_client` returns `UnitProcesses`
  (one shell server per worker over its reach; a worker's shell writes no peer's folder); new
  `unit_tmp`, `unit_reach`, `unit_opener`; the reviewer's, the lead's and each worker's opener set by
  their seams and closed with the shells; `start_seat_backends` starts the openers; `RunSeats.mcp_client`
  holds the `UnitProcesses`, so `end_run` and a stop's cleanup close them at the shell's step.
- 2026-11-22 — L1c review fixes: `UnitProcesses.shutdown` runs each step in a `finally` (a cancel still
  ends every shell and opener and removes every `/tmp`); `attach_worker_runtime` requires the
  `UnitProcesses` and hands it each worker's opener and `/tmp`; `unit_reach` makes the runtime's reach
  folders first; the reviewer's and the lead's openers keep an empty `/tmp` of their own;
  `_builtin_server_config(reach=)` required, its home per unit, its bytecode fallback in its home.
- 2026-11-22 — Step 3 L1d: `readonly_roots_for` retired; the reviewer's and the lead's read tools name
  their resolved reach (`_reach_read`) and read through their opener (`readonly_tools_for(opener=)`,
  `_give_opener`), the opener now made before the tools.
- 2026-11-22 — Step 3 L1g-b (rulings 2026-11-22: one config file per seat; kind B's target):
  `run_research(seats=)` (the launch topology) → `wire_seats(seat_edits=, resume=)` →
  `wire_seat_files` (seed or read each seat's file, `unit.seat` hashes on the ledger, the pipeline
  target bound, each seat set from its file by `_run_on_seat`); `RunSeats.pipeline`;
  `default_consensus(pipeline=)` replaces `toolkit_root=`; a resume heals the target's authoring
  branch; `release_run_contract` unbinds the target. `run_research`'s local `RunSeats` is `wired`.
- 2026-11-22 — Phase 3 step 3 (L1g-a): several toolkits, per unit. `attach_worker_runtime` and
  `worker_mcp_client` give each worker its definition's toolkit (REPL, shell, environment, registry;
  `registry`/`toolkit_root` optional overrides); `SandboxSettings.from_config(orch, contract)`;
  `wire_seats`'s run registry serves every declared toolkit; `prepare_run_environments` reconciles and
  locks every toolkit's environments; `build_graph`'s default registry covers every toolkit.
- 2026-11-22 — Step 3 L1g-a (review): `_build_task` names no tools (each worker adds its own
  toolkit's catalogue at its turn, the lead the run's); `attach_worker_runtime` refuses `registry`
  without `toolkit_root` or the reverse; `_worker_toolkits` computed once in `wire_seats` and handed
  to `worker_mcp_client` and `attach_worker_runtime` (`toolkits_of=`).
- 2026-11-22 — L1g-b review fixes: `check_seat_topology` before the preflight; `_seat_classes`,
  `_templates` (seeds from the role's template; holders = the lead's seat); `wire_seat_files` refuses
  resume edits in every branch, reads against the run's seat record, binds the lead's target (refused
  when another run holds another); `_resumed_pipeline` replaces `units.seats.written_pipeline`.
- 2026-11-22 — L1g joint re-review: `prepare_run_environments(run_id, orch, monitor)` (the unused
  `toolkit_root` dropped; every declared toolkit reconciled); `_check_target` in the topology check and
  before seeding; seat classes passed to `seat_definitions` (report check).
- 2026-11-22 — Row AC re-review item 4: `_run_on_seat` rebuilds the unit's prompt when its prompt
  file, its member's runtime, or the tool sets/execution its runtime note is rendered for change.
- 2026-11-22 — docs review fixes (step 3): the `command_context`, `open_unit_instances`/`close_unit_instances`, `take_stop`, `end_run`, `report_formats_for` entries restored.

# `auto_research.graph` — orchestration

## Purpose
Assembles the units into the run's graph (CLAUDE.md §8) and owns the run path: launch
(`run_research`, `run_request`), the seats' wiring as a production function (`wire_seats`, each seat
through `units.wiring.wire_unit`), unit instance identity on the ledger, teardown and `/stop`, and
detached runs (`detached.py`).

## Architecture
Our own loop over six nodes (`builder.ResearchGraph`, step 6a row L). **The reviewer is the sole I/O** (human 2026-09-25):
the run starts at it, every team's work returns to it, and it routes the graph with its report's
`assign_to`. Tool execution is owned by analyst workers inside their `analyze()` ReAct loop via
persistent per-worker sandboxes — not by graph nodes.

**Why our own loop** (ruled 2026-11-30, `tmp_step6a.md` §1): no framework fits (16 candidates
surveyed), and LangGraph's limits forced a second resume path beside the ledger (its checkpointer,
retired at step 5 R2f), two brief transports and two parent rules. The loop does what the
`StateGraph` did and nothing more: start at `state["resume_at"]` or the reviewer, run a node, fold its
update into the state through `ResearchState`'s reducers (`position.fold`, the fold a resume's replay
uses; every accumulated key starts empty, as LangGraph's channels did), go where `route` says, stop at
`END` (`"__end__"`, LangGraph's value, so the ledger's `run.resume` line reads as before). Each node
runs in an asyncio task of its own on a copy of the context, as LangGraph ran it, so a context variable
a node sets (`CURRENT_INSTANCE`, the cost meter) stays its own; a `CancelledError` a node raises while
nobody cancels the run is that node's failure (`NodeCancelledError`, an `Exception`, as LangGraph turned
it), so the run path records it as `run.error`, while a cancel of the run (a stop, a delivered failure)
passes as a cancel. No step limit: the per-team caps bound the work and the human ends the run
(LangGraph's default, 10,007 node runs, was never reachable). With LangSmith
tracing on (`LANGCHAIN_TRACING_V2=true`) the run is one `research` chain span (its `run_id` in the
metadata) and each node a span under it, so the model calls a node makes (`observability.tracing`'s
`llm_call`) group under their node and run as they did under LangGraph. A task started inside a node
(a spawned child's turn) inherits that node's span, as under LangGraph; a task started outside the loop
stays a root trace, as before. The spans carry no state as inputs or outputs (LangGraph's carried the
state; the ledger holds it). The routing
itself moves to the topology at row S.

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
  team. Its `turn_end` refuses an assignment past its cap, so `route` never reroutes: a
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

**The ledger is the run's checkpoint** (step 5 R2f; CLAUDE.md §9.7 Resume; LangGraph's checkpointer
retired, not backwards compatible). Every node runs between `orch.node.start {step, node}` and
`orch.node.end {step, node, update}` (team `orchestration`, level 6; `update` = the dict the node
returned; a step is one node run, from 0), written by `graph.position.Position.wrap`. A resume folds
the run's input with every recorded `update` through `ResearchState`'s own reducers
(`position.replay`) and enters the loop at `state["resume_at"]`:
the node started and not ended, re-run under its own step, else the node `route` names after the last
one that ended. Every unit call in a node carries a key built from its step (`review@<step>`,
`literature@<step>`, the debate's `analysis@<step>/r<w>/<worker>/<phase>` and
`analysis@<step>/lead/<n>`), so a finished turn returns from its unit's record (`units.unit.keyed_turn`)
without a model call. The lines name nodes and steps, never the engine.

```
 run 1:  review@0 ─► analysis@1 [w0 r0 ✓, w1 r0 ✓, lead/0 ✓ rework, w0 r1 … killed]
 ledger: orch.node.start{0,review} … end{0,update} · orch.node.start{1,analysis} (no end)
 resume: state = input ⊕ updates ; resume_at = analysis, step 1
         analysis@1 re-run: r0 and lead/0 answered from records, w0 r1 continued in its turn,
         w1 r1, lead/1 fresh ─► review@2 …
```

**Tool execution inside `analysis_node`:** `analysis_node` calls
`consensus_strategy.run(workers, lead, task, step=, credits=)`. Each worker's
`AnalystWorkerAgent.analyze()` runs the inner ReAct loop over `SandboxToolProvider`
when sandbox + registry are attached, continues its session from the run ledger
(`agents/history.py`), and exposes `last_tool_results`. `DebateToConverge` injects a
truncated cross-worker summary into `task.instructions` for the next round. The run's author
credits are no state of the graph (row K5): each toolkit's pool (`units.pipeline.ToolkitQueue` on the
run's table, `RunSeats.spawner.run`) is drawn as each link opens and replayed from the ledger's
`pipeline.link.*` lines on a resume (N11, never refilled, [A30]).

`ResearchState` carries: the request, the literature reports and their receipts, the latest analyst
report, the reviewer's reports (`verdicts`, the latest in `verdict`), `arrived`, `pass_failure` (the
notice of a pass that filed no report, A4b), the human's nudges
(`human_nudges`) and file handles (`human_thread`), `human_rounds`, two pass counters, the cap, and
the published artifact paths and handles (`report_artifacts`), and on a resumed run the node it was
entered at (`resume_at`).

## Interfaces / Contracts
- `build_graph(*, reviewer, io_agent, retrieval=None, workers, lead,
  consensus=None, max_iterations=3, registry=None, monitor=None, run_id=None, receipts=None,
  report_formats=None, human_handler=None, position=None) -> ResearchGraph` —
  pure constructor. `position` (`graph.position.Position`) writes
  the node lines on `monitor` and numbers the steps (default: a fresh one over `monitor`). Every unit
  entry is given its key (`review(..., key=)`, `research(..., key=)`) and the strategy its pass's
  `step=` and `credits=`: the protocols' shape, which every stand-in implements.  `retrieval` defaults to `SqliteRetrievalBackend()`.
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
  spends nothing. A resume reads the seat files its launch wrote and refuses `seats`; it reads every
  seat file's grant (`_resumed_pipelines`, row K8) and is refused when a checkout a seat authors into
  holds an edit nobody committed (`_pipeline_refusal`).
  It also installs the run's **cost meter** (`observability.install_cost_meter`) before any model
  client exists and pins the monitor's `run_id` to the run's, so every ledger line carries the
  accumulated spend and names the run dir it belongs to; and it records a final `run.summary`
  event (derived from the ledger by `monitor.summary`) after `run.finish` **and** after
  `run.error`, so a crashed run ends on the same digest as a finished one. A `HarnessFault` that
  ends the run untold (`told` unset: the reviewer's, whose parent is the human) is sent to the human
  on the connector's `notify` first (`_tell_human_of_fault`; `run.error` carries `human_told`).
  The resolved handler reaches the seats through the quick channel: `wire_seats` builds one
  `hitl.router.SeatRouter` (`units.wiring.channel_router`) and each seat joins it as it is wired
  (`units.wiring.join_channel`): the reviewer, librarian, lead and workers (never the co-lead or
  status monitor), so any seat can `message` any other or the human. **A stop tears down leaf to root, in the run task (ruling
  D8):** `_interrupt_cleanup` runs in the task that opened the MCP client (shielding it into
  another task failed the anyio close, left the shell server running and turned the stop into a
  bare `CancelledError`). Order: the spawned units, leaf to root (`Spawner.close`: the spawn door shut,
  each child with its processes, deepest first; step 5 S1) → agents (`run_control.cancel_resumed()`,
  resumed seats and awaited human replies) → each sandbox (`kill_now`) → the authoring branch (`session.aclose()`, patch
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
  coding session still open (`run_control.authoring_sessions`, every kind B group's, leaf to root by
  the run's `teardown_order`, row K5; then `run_control.unclosed_sessions`, sessions whose close
  raised; each bounded, a failure recorded as `run.teardown.session_error`),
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
  The stop's toolkit step (step 3, after the units and their REPLs, before the tools server) closes
  every open coding session (`run_control.authoring_sessions`, one per kind B group, row K5) leaf to
  root in the run's `teardown_order` (`open_sessions`): one open session is the step "authoring
  branch reset", several are "authoring branch reset (<group>)" each; then it closes the unclosed
  sessions, each its own reported step ("unclosed coding session i closed"); a reset
  whose patch could not be saved is ✓ "reset; saving its patch failed". A live session whose
  coder disconnect raised after its reset is two lines: the reset (✓, with its patch) and
  "coder disconnected ✗" with the error (C2d). The reset line is read from the ledger only when
  the close ran through (it returned, or it raised that recorded disconnect error itself); a close
  that timed out or was cancelled keeps the step's own failure. A
  `run_control.fatal` (a resumed seat's `ReactBudgetExhausted`, ruling D6) cancels the run task;
  `run_research` then runs `_interrupt_cleanup(..., fatal=)` in the run task itself (kill, the
  authoring-branch repair, close; recorded as `run.error`, not `run.interrupted`) and raises it.
  Once `graph.ainvoke` returns, the run task is unregistered (nothing may cancel the teardown) and
  `fatal` is checked once more. A human stop that came first wins over a later failure.
  A setup step after the preflight that fails (or a stop landing mid-setup) closes what the
  setup opened, leaf to root, on one `contextlib.AsyncExitStack` (D1d): first the run task is
  unregistered and the signal handlers restored (a stop during the closes then cuts none short
  and keeps the setup's error), then each sandbox (a half-started one too),
  the MCP client (a half-started one too), then the connector; once the graph is built the
  stack lets go and the teardown above owns them. A setup failure after `run.start` records
  `run.error` and `run.summary` before the closes, as a failure inside the graph does; a stop
  landing mid-setup takes a stop's path (`_interrupt_cleanup` in the run task; a tools server not yet made is a skipped step; the signal handlers restored after
  it, as for a stop during the graph; `UserInterruptionError`), D1e. A `run.error` that cannot be
  written leaves the setup's error standing and the closes still run.
  Every close in the setup teardown and the run's `finally` (sandboxes, MCP client; the
  connector already was) goes through `_closed`: a close that raises is
  recorded as `run.teardown.<what>_error` and never replaces the run's own outcome.
  Missing dependencies are constructed from `config/models.yaml`. Reads
  `tool_retry_cap` and the toolkit contract (`toolkits:`: its root, authoring branch and default
  environment) from `config/orchestration.yaml`, read once before the preflight and the contract bound
  then (`bind_run_contract`); the workers' REPL and shell run in the toolkit's default environment
  (`SandboxSettings.from_config`).  Creates per-run workspace
  (`<runtime_dir>/runs/{run_id}/`; `runtime_dir` from `config/orchestration.yaml`), wires one `PersistentSandbox`
  per executing unit (started at the unit's first turn, step 5 R2g: no process starts at launch),
  then tears every started one down after the graph completes or raises.
  Returns the request, final verdict, final state, and `RunMonitor`. Optional `run_id` pins
  the workspace/report/JSONL dir (defaults to an auto-generated uuid) — used by the detached
  entry below; otherwise behavior is unchanged.
  **Resume from the ledger (step 5 R2f):** `resume=True` first reads the run's ledger
  (`position.resume_refusal`), once (every replay below filters its own events out of these rows): a
  ledger whose first `run.start` carries no `ledger_format` (recorded before the ledger became the
  checkpoint) or another format than `LEDGER_FORMAT` (row BR: format 1 held the old report fields), a
  finished run (`run.finish`), or a ledger holding what only a started run writes (a
  node, `unit.turn.*` or `spawn.*` line) but no `run.start` (R2h) is refused before anything is
  launched or wired, recorded `run.resume.refused` (level 1, `{run_id, error}`), the connector closed,
  raised as `ResumeRefused` (a `PreflightError`; `_refuse_resume`); a stopped run resumes; a ledger
  with no `run.start` and nothing else a run writes starts fresh (and needs its request). **A resume runs on what its launch
  recorded:** the first `run.start`'s `report_jobs` (row RC0: each report class's jobs, bound at the launch by `RunLaunch.start` → `bind_run_report_jobs` and at a resume from the record), its `toolkit_ci` (step 6 K3: each toolkit's `ci.yaml` SHA-256 and job names, `toolkit_contract.ci_record` of the declarations the launch bound; a resume whose record is missing, or whose toolkit's file at its HEAD now differs, is refused before anything is written, `_toolkit_ci_refusal` → `toolkit_contract.ci_resume_problem`; and the
  coding pipelines' checkouts, row K8: a seat file that does not read, a changed one or one written before row
  K6 with `grant.children`, or a checkout a seat authors into that holds an edit nobody committed is refused,
  the files named, never reset, `_pipeline_refusal`), its `request`, `max_iterations` and `report_formats` (recorded since
  R2f; `position.recorded_launch`); `request=None` and the others unset take them, an explicit value
  that differs is refused the same way, naming each (`position.launch_mismatch`). The CLI's `request`
  is optional with `--resume`, and `run_research_nohup`'s resume argv names no request, cap or format. **The resume sequence (R2h; R1 §2)**, each step one mechanism's replay, none calling
  another's, nothing running a model before step 8: (0) rows read once, refusals; (1) the launch
  (dead-session prune, monitor, torn receipts, toolkits, seat files against their record, preflight); (2) receipts;
  the graph seats wired (`wire_seats`, dormant: lazy start); then `_restore_run`: (3-4) the spawn
  registry (`Spawner.restore`: instance table, children wired dormant), (6) every instance's turns
  (`Unit.restore`, graph seats and children: turns by key, role state, received scope, kept turn,
  the turn the run stopped in) and the graph's position (`position.replay`), (7) the channel
  (`RunControl.restore_inbox(inbox_state(rows))`, before any child's report is re-put, so a put
  recorded before the crash is deduped; `SeatRouter.tell_unanswered(open_queries(rows))`); the
  door's replay (calls in flight answered as interrupted, drafts restored) runs where each stopped
  turn goes on (`Unit._continuation`, before its conversation is rebuilt), so it has no step of its
  own; `run.resume {run_id, resume_at, step, in_flight}`; (8) `_start_resumed`:
  `Spawner.resume_children`, then `SeatRouter.restart` per instance (a resume of a kept turn the run
  stopped in goes on in its own turn id, its senders waiting again; an idle seat with a kept turn and
  a waking text is resumed; a seat stopped in a keyed turn is left to its caller); (9) the graph at
  `resume_at`. Resume needs a stable `run_id`. A coding link the run stopped in is restored where its
  holder's turn goes on (row K8, `units.pipeline.Chain.restore`): adopted, landed again or reopened
  from its last submission; no checkout is reset at a resume (the heal of Stage 2 retired with
  direct-branch mode, main's ruling Q2). **Every launch
  (fresh or resumed, once not refused) prunes dead coding sessions** (row K2, `_prune_dead_sessions`):
  for each declared toolkit, `merge_queue.prune_dead_sessions` removes the `ar/<run>/<link>` worktrees
  and branches of this run (a resume's process is new) or of a run whose recorded process is gone
  (`run_process_alive` False), their uncommitted work saved as a patch in its link folder; recorded
  `pipeline.session.pruned` (level 3) or `pipeline.session.prune_error` (level 2). It also prunes the
  pinned toolkit views (row K7, `_prune_dead_views`: `sandbox.toolkit_view.prune_views` with the same
  liveness rule; a view no running run holds deleted), recorded `toolkit.view.pruned` (level 5) or
  `toolkit.view.prune_error` (level 2). Once the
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
  one that crashed with a `failed` marker, or one a human stopped, `interrupted`, R2h) is
  **re-launched under `--resume`** to continue from its ledger (a finished run is reconnected to); `resume` and `overwrite` are mutually exclusive (overwrite wipes the ledger).
- `RunDied(run_id, reason, *, log_path=None, partial='')` — a detached run ended without a
  usable result (process died mid-run, or the pipeline raised).
- `ResearchState` — `TypedDict`; see the Architecture paragraph. `literature` and `verdicts`
  accumulate (`operator.add`), `literature_receipts` merges by handle, `human_nudges` and
  `human_thread` accumulate; `resume_at` is replaced. A resume decodes
  each recorded update by its annotations (`TypeAdapter(ResearchState)`) and folds it by its reducer.
- Monitor events are optional. When a monitor is supplied, graph nodes record
  node starts, search strategy/results, local retrieval paths, analyst reports,
  worker tool-result summaries (via consensus/agents), reviewer verdicts, and report
  composition events.
- `IOAgentLike` / `ReviewerLike` — minimal protocols for dependency injection.
- The graph routes on the reviewer's `assign_to` alone. Its `follow_up` brief, read off its filed turn
  (`reviewer.filed_briefs`, row BR) by one routing function, `review_update(verdict, briefs)` (the
  verdict, and beside it the follow-up's text when the verdict assigns a team, else `None`; the
  oracle's drivers call it too), into the state (`ResearchState.follow_ups`, aligned with `verdicts`;
  `latest_follow_up(state)`), becomes the librarian's `research(follow_up=…)` or the analysts'
  instructions with its version (`_build_task`: "Reviewer dispatch: <text>" then "(the reviewer's
  follow_up brief, version <sha256>)"); each earlier one is handed back to the reviewer beside its
  verdict (`review_arguments` → `previous_follow_ups`). A graph edge hands the filed brief in the
  receiver's task; step 6a unifies it with the spawn edge's inbox; a report to the human is published and
  sent. `max_iterations` caps librarian and analysis passes per run; a human reply changes no
  budget (the human nudges, the reviewer assigns).
- Live graph verification is opt-in (`--live`) through `run_research`:
  `tests/test_live_b_run.py`, `tests/test_live_blue_reviewer.py::test_human_replies_return_to_the_reviewer_until_done`
  and `::test_a_real_librarian_report_reaches_the_reviewer` (the reviewer scopes, a real librarian
  files, the reviewer's next turn reads it; the cell stops the run at that verdict).
- Live sandbox verification is opt-in:
  `pytest tests/test_live_sandbox.py --live -s`.
  Writes logs under `logs/dev/step-11/`.
- No graph server: `langgraph dev` (LangGraph Studio) left with LangGraph (row 6a L); nothing replaces it, a run is
  watched on its ledger (`monitor.jsonl`, `scripts/run_monitor.py`) until the agent map (6b).

## Dependencies
- External: `langsmith` (the optional run and node spans); no orchestration framework (row 6a L).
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
- `ROUTES` / `route(node, state, *, max_iterations, report_formats) -> str` (builder) — where each
  node may go and where it goes: the graph's edges and a resume's next node after the last that ended.
- `graph.position`: `NODE_START`/`NODE_END` (`orch.node.start`/`orch.node.end`; `NODE_EVENTS` both,
  `TEAM` = `orchestration`; `RUN_START`/`RUN_FINISH` the run lines a refusal reads); `Position(monitor,
  *, start=None)` (`wrap(name, body)`, `current` the running node's step, `next_step`);
  `Replay(state, resume_at, step, in_flight)`; `reducers(state_type)` (each accumulated key: its reducer and empty
  value) and `fold(state, update, reduced)` (in place; the loop's and the replay's one fold); `replay(rows, *, initial, state_type, route) -> Replay`;
  `resume_refusal(rows, run_id) -> str | None`; `recorded_launch(rows) -> dict | None` (the first
  `run.start`'s data); `launch_mismatch(launched, *, request=None, max_iterations=None,
  report_formats=None) -> str | None`.
- **Resume residuals** (R2f review): `compose_report` re-run after a crash before its node end mints
  its `rev:dN` receipts again (the first ones orphaned, as under the checkpointer); `human` re-run
  after the reply's files were minted re-sends the report and the human replies again; a re-run
  node's lines (and its units' events) are counted twice by ledger summaries; a ledger with node lines
  but no `run.start` (only by hand editing) is refused (R2h). R2h review: a `/steer` arriving while
  the restore steps run is queued ahead of the older pending texts `restore_inbox` then puts back; a
  `/status` during the restore reads seats not yet restored; the liveness refusal sees a process only
  once its launch recorded it (`RunLaunch.start`), so a resume started in the first instants of
  another's launch is not refused.
- `ResumeRefused(PreflightError)` (runtime) — a refused resume; nothing of the run was touched (the CLI
  writes no `result.json` for it). Raised first, before anything is written, when the run's recorded
  process (`runtime.json`, written by every launch through `RunLaunch.start`) is alive and is not this
  process (`run_process_alive`), whatever entry started either. `_refuse_resume(run_id, monitor, refusal, human_handler)`,
  `_restore_run(rows, seats, run_control, initial, *, max_iterations, report_formats) -> Replay` (steps
  3-7), `_start_resumed(seats)` (step 8), `_instances(seats)` (graph seats, then restored children) —
  the resume sequence (above). `position.RAN_PREFIXES` — event prefixes only a started run writes.
- `stamp_run_environments(run_id, *, analysis=None) -> str` — the launch's environment stamp (env
  plan B1): the run's `ReceiptStore.default_env` takes the orchestrator's fingerprint
  (`host_environment`) with its lock written (`fingerprint_and_lock` into `env_lock_dir`); with
  `analysis` (an `Environment`), its lock is written too. Returns the fingerprint; raises when an
  environment cannot be read (`run_research` records `env.fingerprint.error` and runs on).
- **Unit wiring lives in `units.wiring`** (Phase 3 step 5, W1; `units/DOCS.md`): `wire_unit` and its
  `RunContext`, `UnitProcesses`, `unit_tmp`/`unit_reach`/`unit_opener`, `issue_unit_keys`,
  `store_records`/`run_reconciler`/`RECONCILER_UNIT`, `bind_definition`, `run_on_seat`,
  `readonly_tools_for`, `channel_router`/`join_channel`/`attach_channel`, `SandboxSettings`,
  `_builtin_server_config`. This module imports what it uses of them (`RECONCILER_UNIT`, `RunContext`,
  `SandboxSettings`, `UnitProcesses`, `channel_router`, `run_on_seat`, `wire_unit`); every seat, starting or
  spawned, is wired by `wire_unit` (no role-specific seam).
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
  `RECONCILER_UNIT` (`units.wiring`). `bound_stores()` — the stores a run of this process bound (none
  when none holds them), what `wire_seats` hands each unit's key issue (`RunContext.stores`).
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
- `async wire_seats(seats: RunSeats, *, run_id, orch, keys, monitor, run_control, sandbox_settings,
  closing, human_handler=None, reviewer=None, io_agent=None, lead=None, workers=None, retrieval=None,
  seat_edits=None, resume=False) -> RunSeats` — every graph seat wired as `run_research` wires it
  (Phase 3 step 1 C3), one function for the run path and for `tests/invariants/drivers.py`: a seat left
  out is built from the configuration (the first `DEFAULT_WORKER_COUNT` `analyst_worker` members; a
  caller's worker without one gets `human_handler`); each seat's own file seeded with `seat_edits` (on a
  `resume`, read back) and the lead seat's grant read (`wire_seat_files`, `RunSeats.pipeline`); the
  run's workspace folders; the units' processes (`RunSeats.mcp_client`, a `units.wiring.UnitProcesses`)
  and the REPLs' closes pushed on `closing`; the run's `units.wiring.RunContext` (monitor, stop
  channel, processes, `keys` against `bound_stores()`, `orch`, `sandbox_settings`, `retrieval`, a
  `WebSource()`, the quick channel's router, `RunSeats.router`, and the run's instance table
  `units.run.Run.from_config(orch)` as `run_table`, made before any seat is wired so every holder's
  pipeline draws on its toolkit's one queue, row K5; the spawn registry takes the same table); each seat wired by
  `units.wiring.wire_unit` in seat order (reviewer, librarian, lead, workers: identity, store logins,
  an executing unit's shell, registry and REPL, opener, read-only tools, the channel; the REPLs land in
  `RunSeats.sandboxes`); the human's commands (`command_context`) on a connector with
  `attach_commands`; the run's registry over every declared toolkit (`RunSeats.registry`: the
  analysis task's catalogue), loaded with the shells' tools; each starting unit opened on the ledger
  (`open_unit_instances`). `seats` is filled as it goes, so a stop landing part-way finds the started
  shells and REPLs. `closing` receives the closes a later setup failure runs (the units' processes,
  REPLs, units' ends); once the run is under way the caller drops it and ends the run with `end_run`
  or a stop's cleanup. The ledger lines are those of the role seams it replaced, in the same order
  (W1); the workers' shells now start one per worker as each is wired, not all before any key.
- `RunSeats` — `reviewer`, `io_agent`, `lead`, `workers`, `retrieval`, `registry`, `mcp_client`
  (the units' processes, `units.wiring.UnitProcesses`; the name is the shell client's it replaced, which the
  teardowns close), `sandboxes`, `router`, `pipeline` (the lead seat's grant, or None), `spawner` (the run's spawn
  registry, `units.spawn.Spawner`, step 5 S1; every unit seat started in it); `all` = the reviewer, the librarian, the
  lead, then the workers (spawned children are the spawner's: `_instances`).
- `async prepare_run_environments(run_id, orch, monitor) -> (SandboxSettings,
  Exception | None)` — the environments reconciled (`_reconcile_environments`, in every declared
  toolkit), the first declared toolkit's analysis settings, the store stamped
  (`stamp_run_environments`; each other toolkit's analysis environment's lock written too); the stamp's error is returned for the caller
  to record once the ledger is open (`run_research`) or to raise (the drivers).
- `default_consensus(orch, *, run_id, monitor, registry, pipeline, human_handler=None,
  run_control=None) -> DebateToConverge` — the analysis pass production runs (its round cap from
  `orch`; the author credits are each toolkit's pool on the run's table, row K5; the
  lead's pipeline on its target toolkit's root and authoring branch, `pipeline` = `RunSeats.pipeline`,
  None for no pipeline; worktrees under `<run>/authoring`).
- `command_context(run_control, *, reviewer, io_agent, lead, workers, monitor, run_id)` — the
  human's slash-command context (`hitl.commands.CommandContext`: roster, ledger, status model,
  stop channel); the drivers send `/stop` through `dispatch_command` with it.
- `async open_unit_instances(seats, monitor)` / `async close_unit_instances(monitor, reason, spawner=None)` —
  `unit.spawn` for each starting unit (depth 0: instance = `agent_key`, definition =
  `definition_name`, no parent, no call; CLAUDE.md §9.7) and `unit.end` for every instance still
  open (recorded, never raised, idempotent), leaf to root in `spawner.teardown_order()` when given (else in
  the order they opened). Ends: `end_run` ("the run ended"), a stop's cleanup
  after its first step ("the run was stopped" / "the run failed"), a run error before `run.error`,
  a setup failure before its `run.error`, and the run's last `finally` (whatever is still open).
- `take_stop(task) -> bool` — the run task takes the cancel that delivered a stop or a channel
  failure and spends any other counted with it; returns whether an outer cancel came along. The
  three stop/D6 paths of `run_research` and the drivers' turn call it.
- `open_sessions(run_control, spawner=None) -> list[(group, session)]` — every coding session open on
  the run, leaf to root (`spawner.teardown_order()`, deepest instance first; a group the table does
  not hold after them, in opening order); the stop's step 3 and `end_run` close them in this order.
- `async end_run(run_control, *, sandboxes, mcp_client, launch, human_handler, monitor, spawner=None)` — the
  run's own teardown when no stop's cleanup ran (D8, leaf to root): the spawned units with their
  processes, deepest first (`end_units`), resumed seats (bounded), units'
  ends, REPLs, coding sessions left open (C2c), the units' processes (each shell, then each opener and
  each unit's `/tmp`: `UnitProcesses.shutdown`, the "MCP closed" step of a stop's cleanup too), the
  run's toolkit views (row K7: `sandbox.toolkit_view.release_views(run_id)`, a failure recorded
  `toolkit.view.release_error`), the store keys, the human channel.
- `report_formats_for(orch, requested=None) -> list[str]` — the run's report formats, validated.
- `async check_seat_topology(run_id, edits, *, resume, monitor, reviewer=None, io_agent=None, lead=None,
  workers=None)` — the launch's topology checked before the preflight: a resume takes no edits, a
  resume whose seat files exist reads them against the run's seat record, else
  `units.seats.seat_definitions` over each seat's template and edits; writes nothing; a refusal is
  recorded (`unit.seat.refused`, level 1) and raised (`SeatError`). `_seat_classes(...)` (each unit seat
  as its role class; the default workers counted as `default_workers` builds them), `_templates` (each
  seat's role template) and `_seat_members(templates, edits, units)` (the model member each seat runs: a
  seat whose edit names another model, that model's first member, a role's or the one `<role>/<member>`
  names; else a passed unit's model; else its role's member as the run builds it, worker seat `i` the
  `i`-th; rows K6, 6a M; `_seat_vendors` their providers) serve it and `wire_seat_files`:
  `seat_definitions(..., classes=, members=)` checks every seat holding `grant.author_tools` (any seat,
  row K6) against its member's vendor, before anything is written.
- `async wire_seat_files(run_id, units, *, edits=None, resume=False, monitor=None) -> {instance: Seat}`
  — each unit seat of `units` runs from its own file (`units.seats`): seeded from its role's template
  with its `edits` (checked by `seat_definitions`), or on a `resume` whose files exist read back against
  the run's seat record (edits refused in every branch; a resume whose launch wrote no files seeds them
  from the templates); each hash mirrored on the ledger (`unit.seat`); `RunSeats.pipeline` is the lead
  seat's `author_toolkit` (the debate's lead cycles take it; every other holder's chain reads its own
  grant, row K6); each seat set on its unit (`units.wiring.run_on_seat`: `seat`, `definition`, and a model
  role or prompt the file changes against what the unit ran on: that role's first member, §6, and that
  prompt). `_resumed_pipelines(run_id) -> list[str]` — the toolkits a resumed run's pipelines author
  into: every seat file's `grant.author_tools` (starting seats and spawned children), each read
  against the record (`SeatError` for a file that does not read); the starting templates' for a run
  without seat files. `_pipeline_refusal(run_id) -> str | None` — the resume's refusal for those
  (row K8): a seat file that does not read, or such a toolkit's checkout holding uncommitted changes
  (`merge_flow.check_toolkit_branch_clean`'s words); a wrong branch or an undeclared toolkit is left
  to the preflight.
- `default_workers(*, monitor=None, human_handler=None)` — the workers when the caller names none (each then runs from its seat file, `wire_seat_files`):
  one per member of the model role the worker's definition names, the first `DEFAULT_WORKER_COUNT`,
  each holding that definition (`wire_seats`, `_default_graph`).
- `async end_units(run_control, monitor, reason, spawner=None)` — the spawned units closed leaf to root
  (`spawner.close`), the resumed seats cancelled (bounded), then every open instance ended
  (`close_unit_instances`): `end_run`, the error path and the setup-error path.
- `record_run_process(run_id)` — writes `ledgers/<run>/runtime.json` (`RUN_PROCESS_FILE`: host, pid, the
  pid's start time), first thing in `run_research`'s launch; a resumed run overwrites it.
  `run_process_record(run_id)` → the record or None. `run_process_alive(run_id)` → True/False only for a
  well-formed record of this host (string host, integer pid and start time), None when unknown here (no
  record in this runtime dir, a malformed one, another host); nothing reads None as dead. `async sweep_dead_runs(store, run_id, monitor)` → the runs
  revoked: every other run with live keys in the store whose process is known gone, liveness checked
  again before each principal (`store.credentials.sweep`; a failed revoke `store.credentials.sweep_error`, level 2, the launch goes on).
- `bind_run_contract(orch, run_id)` / `release_run_contract(run_id)` — binds the process to `orch`'s
  toolkit contract (`toolkit_contract.bind`) and holds it for the run; `run_research` binds with the
  configuration it read once, before its preflight, and releases when it ends however it ends, so
  every reader (`toolkit()`) sees the contract the run was launched with. While a run of the process
  holds it, a run whose configuration declares another contract (or an invalid block) is refused; a
  run with the same contract shares it, and the toolkits' CI declarations the running runs bound
  (step 6 K3; refused when a toolkit's `ci.yaml` changed since); once none holds it, a later run binds
  its own configuration's whole contract, each toolkit's `ci.yaml` read afresh. With none holding it, an invalid block binds nothing; the preflight's contract
  check refuses it.
- `build_graph(..., human_handler=None)` — builds the loop over the six nodes
  (`review`, `literature`, `analysis`, `finalize_run`, `compose_report`, `human`).
- `ResearchGraph(nodes, route, *, run_id)` (builder) — the loop; `await ainvoke(state) -> dict` runs
  from `state["resume_at"]` or `review` to `END` and returns the final state (a node's exception ends it).
  `END = "__end__"`. `NodeCancelledError(node)` — a node's own `CancelledError` as its failure.
  `_span(name, **metadata)` — a LangSmith chain span with tracing on, else a null
  context.
- `run_request(request, ...)` — compatibility entry point; delegates to
  `run_research()` and returns the reviewer's last `ReviewerReport`.
- `review_arguments(state, *, run_id, max_iterations, formats, ledger, human_attended) ->
  (arguments, ReviewerRender)` / `literature_arguments(state) -> dict` (`builder.py`, C3) — the
  review and literature nodes' arguments from the graph's state, one function for the node and for
  `tests/invariants/drivers.py`.
- `run_research(request, ...)` — monitored high-level entry point; returns
  `ResearchRun`. Reads `tool_retry_cap` and the toolkit contract from
  `orchestration.yaml`, wires one persistent sandbox per executing unit (started lazily at its first
  turn), and shuts down sandboxes and the units' processes in `finally`.
- `ResearchRun(request, verdict, final_state, monitor)` — result object with
  `.markdown()` for grouped monitor output and `.summary()` for the end-of-run digest block
  (renders the recorded `run.summary` event, so a reconnected/replayed run reports exactly what
  the run computed).
- `load_orchestration_config` moved to `config_paths` (step 5 W1); this module calls it as
  `config_paths.load_orchestration_config()` (`RunLaunch.start`), so a test patches it
  there.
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
- 2026-11-22 — **Phase 3 steps 2–3** (rows S2, L1a, L1c, L1d, L1g-a/b, AC and their reviews; compacted 2026-11-23,
  detail in git history): a resume under a renamed toolkit refused before the preflight (`run.resume.refused`,
  `PreflightError`); unit store keys from each definition's `reach.stores`; per-unit processes (`UnitProcesses`: one
  shell server per executing unit over its reach, an opener and `/tmp` per unit) and the reviewer's and lead's read
  tools over their reach through their opener (`readonly_roots_for` retired); several toolkits per run, one per
  executing unit (`SandboxSettings.from_config(orch, contract)`, the run registry over every toolkit, every toolkit's
  environments reconciled); the launch topology (`run_research(seats=)`, `check_seat_topology` before the preflight,
  `wire_seat_files`, `RunSeats.pipeline`, `default_consensus(pipeline=)`, `_resumed_pipeline`, `_check_target`); a
  seat's prompt rebuilt when its prompt file, runtime or tool sets change. Rulings (user 11-22): one config file per
  seat; kind B's target pointer.
- 2026-11-22 → 11-23 — **Phase 3 step 5** (rows W1, S1, R2a, R2f, R2g, R2h and their reviews; compacted 2026-11-23,
  detail in git history): unit wiring moved to `units.wiring` (`wire_unit` per seat through the run's `RunContext`;
  the four role seams, `wire_lead`, `worker_mcp_client`, `_worker_toolkits`, `_run_on_seat`, `_attach_monitor`
  deleted; `bound_stores` public; `load_orchestration_config` in `config_paths`; ledger lines and receipts unchanged);
  the run's spawn registry (`RunSeats.spawner`) and tree teardown (`end_units`, `end_run`, `_interrupt_cleanup`,
  `close_unit_instances` take the spawner, children first, leaf to root; `Spawner.close` the run's stop step); the
  ledger as the run's checkpoint (`graph/position.py`: node lines, `replay`, `resume_refusal`, `recorded_launch`,
  `launch_mismatch`; the graph compiled without a checkpointer and entered at `resume_at`; keys per node and per
  debate turn; `author_credits_spent` in state; `graph/checkpoint.py`, `_refuse_pre_sole_io_checkpoint`, preflight
  `checkpointer_available` and the `langgraph-checkpoint-sqlite` pin deleted; `accepted` removed, keys passed
  unconditionally); lazy start (`start_seat_backends` deleted); one resume sequence (`_restore_run`,
  `_start_resumed`, `_instances`; `ResumeRefused` for a live, old-format, finished or mismatched run, the CLI writing
  no `result.json` for it; `run_research_nohup(resume=True)` re-launches a stopped run); residuals in Interfaces.
  Rulings (user 11-22/23): the ledger is the checkpoint, not backwards compatible; one lazy start for every unit;
  teardown leaf to root by the runtime's topology; a `/stop`ped run resumable, a finished one refused; (main) a resume
  runs on what its launch recorded.
- 2026-11-23 — DOC5 (step 5 docs pass): the stop order names the spawned units first; lazy start in the run path; `RunSeats.spawner`, the `spawner` argument of `end_run`/`end_units`/`close_unit_instances`, `graph.position` constants documented.
- 2026-11-23 — Row BR: `ResearchState.follow_up`; the review node reads the reviewer's `follow_up`
  brief off its filed turn; `literature_arguments` and `_build_task` read the state's, not a report field.
- 2026-11-23 — Row BR review: `ResearchState.follow_ups` (replaces `follow_up`), `review_update`,
  `latest_follow_up`, `ReviewerLike.review(..., previous_follow_ups=)`; the analysts' task carries the
  follow-up's version; `resume_refusal` refuses a ledger format other than `LEDGER_FORMAT` (2).
- 2026-11-24 — Row RC0 review: `RunLaunch.start` binds each report class's jobs to the run (`bind_run_report_jobs`, `agents.report_jobs.bind`; released with the launch), `run.start` records them (`report_jobs`) and a resume binds the recorded lists after its launch; `LEDGER_FORMAT` 3, so a run launched before RC0 (its seat files naming `validators`) is refused as an old format before any seat file is read (`ResumeRefused`, recorded, `result.json` untouched); `position.FORMAT_CHANGES` names what each format changed.
- 2026-11-24 — Row RC2 review 4: a resume whose recorded `report_jobs` this runtime cannot bind
  (`agents.report_jobs.resolve_classes`; a run launched before the `job` and `answer` classes) is refused
  beside `launch_mismatch`, before anything is written (`run.resume.refused`, `ResumeRefused`).
- 2026-11-28 — Phase 3 step 6 row K1: `wire_seat_files` and `check_seat_topology` bind no pipeline target (`_check_target` deleted); they still refuse holders naming two toolkits (`units.seats.pipeline_target`); `release_run_contract` only lets go of the contract. Two runs of one process may hold different targets.
- 2026-11-28 — Phase 3 step 6 row K3: `run.start` records `toolkit_ci` (`_bound_toolkit_ci`); a resume whose recorded toolkit CI is missing or differs from each toolkit's HEAD `ci.yaml` is refused (`_toolkit_ci_refusal`, `ResumeRefused`); `bind_run_contract` keeps the running runs' CI declarations and refuses a run beside them whose toolkit's `ci.yaml` changed.
- 2026-11-28 — Phase 3 step 6 row K2: every launch prunes the coding sessions (session worktrees and branches `ar/<run>/<link>`) of this run on a resume or of a run whose process is gone (`_prune_dead_sessions` → `merge_queue.prune_dead_sessions`), recorded `pipeline.session.pruned` / `pipeline.session.prune_error`. The resume heal of the root checkout stays (row K8 retires it); no coder writes the root checkout any more.
- 2026-11-29 — Phase 3 step 6 row K5: the credit fold left the graph (`ResearchState.author_credits_spent`, the analysis node's `AuthorCredits`/`credits=`): each toolkit's pool lives on the run's table (`RunContext.run_table`, made in `wire_seats` before the seats are wired, shared with the spawn registry) and is replayed from the ledger; `default_consensus` takes no `tool_author_cap`; the stop's step 3 and `end_run` close every open coding session (`run_control.authoring_sessions`, by group) leaf to root through `open_sessions`, after the units and their REPLs.
- 2026-11-29 — Phase 3 step 6 row K6: any seat may hold the grant (`grant.author_tools`): `_templates` returns the templates alone (no holders), `_seat_vendors` gives each seat's provider to `seat_definitions`, `units.seats.pipeline_target` deleted (one pipeline per holder); `RunSeats.pipeline` is the lead seat's grant, read for the debate's lead cycles.
- 2026-11-29 — Phase 3 step 6 row K7: the launch prunes the pinned toolkit views of runs no longer running (`_prune_dead_views`, beside `_prune_dead_sessions`; `toolkit.view.pruned`, `toolkit.view.prune_error`), and `end_run` releases the run's own (`toolkit.view.release_error`); a stopped run keeps its views until a launch finds it dead.
- 2026-11-29 — Phase 3 step 6 row K8: the resume-time authoring-branch heal retired (main's ruling Q2: a dirty root checkout is a person's edit since row K2); `_resumed_pipeline` became `_resumed_pipelines` (every seat file's grant, children included) and `_pipeline_refusal` refuses the resume, before anything is written, for a seat file that does not read (a pre-K6 `grant.children` included) or a dirty checkout a seat authors into; `run.resume.heal` is no longer written. Links the run stopped in are restored by `units.pipeline.Chain.restore`.
- 2026-11-29 — Row K8 review ruling 12: `_pipeline_refusal` names git's lock files (`index.lock`, `HEAD.lock`, the authoring branch's ref lock) left by a landing cut inside its fast-forward, so a person can remove them; residual: such a kill needs that person.
- 2026-11-30 — `position.FORMAT_CHANGES[4]`: a format-3 ledger is refused at resume, saying that since 2026-11-30
  an `author_chain` call files its chain as one list of links.
- 2026-11-30 — `_record_run_summary` is followed by `_record_run_metrics`: one `run.metrics` line
  (`monitor.metrics.ledger_metrics` over the run's ledger and its own receipt store; `{"error": ...}` when
  it cannot be computed) at every place the run records its summary.
- 2026-11-30 — The overseer, opt-in: `run_research(overseer=False)` (recorded on `run.start` as `overseer: true`
  only when on; a resume runs as recorded and refuses `overseer=True` for a run launched without it);
  `wire_seats(overseer=)` builds `OverseerAgent`, seeds its seat file with the others, wires it with no
  router, opens it on the ledger and sets `Spawner.overseer` (`RunSeats.overseer`; not in `RunSeats.all`);
  `_seat_classes(overseer=)` and `check_seat_topology(overseer=)` check its seat; `_resumed_pipelines` reads
  a seat holding no grant.
- 2026-11-30 — `run_research_nohup(overseer=False)` and `_default_launcher(overseer=)`: an overseen detached
  launch passes `--overseer`; its `--resume` re-launch runs as recorded.
- 2026-11-30 — `check_seat_topology` and `wire_seat_files` refuse an overseer seat edit other than `model`
  and `caps` (`_refuse_overseer_edits`, main's ruling C4).
- 2026-11-30 — `command_context`'s roster carries each seat's definition summary (`/help`).
- 2026-11-30 — Row 6a N: `position.FORMAT_CHANGES[5]`: a format-4 ledger is refused at resume, saying that a spawned unit
  is the name its parent gave it, its briefs are keyed `brief/<n>`, and each report is stamped with the brief it answers.
- 2026-11-30 — Row 6a M (main's ruling D1): `_seat_members` (the member each seat runs) replaces `_seat_vendors` as what `seat_definitions(members=)` reads; `_seat_vendors` derives the providers from it.
- 2026-11-30 — Row 6a M (main's ruling): no media check on a seat's member (the sanitiser's); `_seat_members` serves the vendor rules.
- 2026-12-01 — Row 6a L: LangGraph replaced by our own loop (`ResearchGraph`, ruled 2026-11-30: no framework fits; its
  limits forced a second resume path), behaviour unchanged (same nodes, routing, caps, node lines, resume); a task per
  node as before; a node's own `CancelledError` its failure (`NodeCancelledError`, review A1); LangSmith run and node spans; `position.reducers`/`fold` shared with the replay; `serve.py`,
  `langgraph.json`, `_default_graph` and the `langgraph`/`langgraph-cli` dependencies removed (no Studio entry).

# `auto_research.graph` — the run path and the router

## Purpose
Owns the run path (CLAUDE.md §8): launch (`run_research`, `run_request`), the run's team as a topology
of starting seats (`launch_topology`, `check_seat_topology`, `wire_seat_files`), the seats' wiring as a
production function (`wire_seats`, each seat through `units.wiring.wire_unit`), the router that runs the
root's turns and the human edge (`router.py`), unit instance identity on the ledger, teardown and
`/stop`, resume from the ledger, and detached runs (`detached.py`).

## Architecture
**No unit routes by turns** (step 6a row S; user rulings 2026-11-30). The run's team is a topology
(`schemas.topology.Topology`): its starting seats are the human's spawns made before the launch, each
its definition, its seat edits and an optional brief; one root holds the human edge. The default
topology is the configuration's `config/topology.yaml` (`configured_topology`; main's ruling S2-8: no
member is named in code), which names each seat's member; a configuration without the file runs the
config-free `schemas.topology.default_topology` (each seat on its definition's role's first member,
`launch_topology`). Either is the reviewer at the root, the librarian and the coordinating analyst
`analyst_lead` under it, the coordinator briefed to coordinate (`COORDINATOR_BRIEF`) and edited to hold
the catalog and the coding pipeline (`COORDINATOR_EDITS`). Every other edge is inside a unit's own turn:
`spawn`, `rebrief`, `wait_for_reply`, `ask`, `message` (`units.spawn`, `guard.channel`). A non-root
starting seat is idle until its parent briefs it; its human brief is prefixed to its parent's first
brief to it (Q1).

```
 route.turn{n} ─► root's turn route@n ─(filed)─► publish v<n+1> ─► send to the human ─┬─ reply ─► route.turn{n+1}
                                                                                     └─ done / unattended / timeout ─► route.end
```

- **The router** (`router.Router`) runs the root's turns, keyed `route@<n>`. A root holding the human
  edge runs `ReviewerAgent.route_turn`: every turn answers the request's receipt (Q2); the first
  carries the root's brief, a later one the human's reply (a nudge, never a receipt) and every file
  the human sent so far (`input:` receipts). Its `turn_end` renders the report (`ReviewerRender` over
  `report/v<k>/`); the router publishes it (`report.publish_report`: `rev:dN` receipts, the JSONL;
  `run.report {version, …}`), sends it through the human channel (`run.human.sent`; title, abstract,
  the PDF through `hitl.attachments.resolve_attachments`) and reads the reply: `done` (trimmed, any
  case, no file), an unattended run (no handler) and a handler `TimeoutError` end the run
  (`run.human.done` / `.unattended` / `.timeout`); any other reply is recorded (`run.human.reply
  {version, answer, files, notes}`, its files minted by `hitl.attachments.mint_reply_attachments`) and
  starts the root's next turn. A root without the human edge runs one turn from its brief
  (`Unit.run_brief`, keyed `route@0`; its brief the seat's, else the request). A failure of the root's
  turn ends the run (its parent is the human); a child's failure is told to its parent
  (`units.spawn`), and the run goes on.
- **Caps.** `max_briefs` (each child takes up to that many briefs from its parent, its spawn's
  included) replaces `max_iterations` and `debate_max_rounds`; `max_agents` and `max_depth` stay
  run-wide; a topology's `caps` may lower each. Every unit turn answers a minted brief.
- The report folders and every role's report JSONL live **beside the ledger**, outside every
  allow-list (`sandbox/workspace.report_dir`, `report_record_path`); a plain-text copy of each report
  of a turn sits in the seat's own agent folder for `read_file` (`guard/DOCS.md`).

**The ledger is the run's checkpoint** (CLAUDE.md §9.7 Resume). `route.turn {n, key, reply, files}` is
written before each root turn; `route.end {reason, turns}` when the run ends. A resume folds them with
`run.report` and `run.human.*` (`router.route_replay`): the root's turn the run stopped in is
re-issued under its key (its own record answers a turn that ended), a version already published is
not published again, a reply already recorded starts the next turn, an ended route ends. Each other
mechanism replays its own lines (the spawn registry, every instance's turns, the inboxes, the door);
nothing re-spawns recursively.

```
 run 1:  route.turn{0} ─► reviewer route@0 [spawns analyst_worker_0 … rebrief analyst_lead … killed]
 ledger: route.turn{0} · spawn.task/report lines · unit.turn.start/end · (no run.report)
 resume: spawn registry restored · turns restored · inboxes restored · route@0 re-issued by key
```

## Interfaces / Contracts
- `async run_research(request, *, topology=None, retrieval=None, chatter=10, monitor=None,
  monitor_jsonl=None, report_formats=None, human_handler=None, human_channel=None, run_id=None,
  resume=False, install_signal_handlers=False, overseer=False) -> ResearchRun` — the monitored
  entry. `topology`: a `Topology`, its serialized mapping, or a YAML/JSON file's path (default the
  configuration's, `configured_topology`), filled by `launch_topology`; checked at launch before any
  model call (`check_seat_topology`, recorded `unit.seat.refused`), its seats held for the preflight
  (`units.definitions.launch_seats`: the checks reading grants, toolkits and stores read each seat with
  its edits beside the templates), recorded on `run.start` (`topology`,
  `request`, `report_formats`, `report_jobs`, `ledger_format`). Resolves the human channel
  (`hitl.resolve_handler`), builds the `RunMonitor` before the preflight (each check lands as
  `preflight.<name>`), installs the run's cost meter, binds the toolkit contract, the stores and the
  report jobs, prunes dead coding sessions and pinned toolkit views, wires the seats (`wire_seats`)
  and runs the router. `overseer=True` (or a mapping of its `model`/`caps` edits) launches the run
  with the overseer. A `HarnessFault` that ends the run untold is sent to the human first
  (`_tell_human_of_fault`; `run.error` carries `human_told`); `run.summary` and `run.metrics` follow
  `run.finish` or `run.error`.
  **A stop tears down leaf to root, in the run task** (ruling D8; `_interrupt_cleanup`): the spawned
  units leaf to root (`Spawner.close`), resumed seats and awaited replies (`cancel_resumed`, which also
  cancels the run's background tasks: each spawned seat's life), each sandbox, every open coding session
  (`open_sessions`, leaf to root by the run's `teardown_order`), the MCP client, the store keys,
  `run.interrupted` + `run.summary`, the landing checklist (`_stop_checklist`), the connector last;
  every step bounded and recorded (`run.interrupt.step` / `step_error` / `step_timeout` /
  `step_skipped`); the caller gets `UserInterruptionError` with its artifacts. An outer cancel that is
  not a stop runs the same `finally` with its cancel spent (anyio 4.16), the original cancel ending
  the run. A setup step that fails closes what the setup opened, leaf to root, on one
  `contextlib.AsyncExitStack` (D1d). Every close goes through `_closed` (a raise recorded as
  `run.teardown.<what>_error`).
  **Resume** (`resume=True`): the ledger's rows are read once; refused before anything is launched
  (`ResumeRefused`, a `PreflightError`, recorded `run.resume.refused`): a run whose recorded process
  still runs, another `ledger_format` (`router.resume_refusal`, naming what changed:
  `router.FORMAT_CHANGES`), a finished run, a ledger holding what only a started run writes
  (`router.RAN_PREFIXES`) but no `run.start`, a request, topology or report formats that differ from
  the recorded launch (`router.launch_mismatch`; a given topology is read as the launch reads it and
  compared by canonical hash: identical proceeds, another is refused naming each difference,
  `router.topology_difference`; main's ruling S1-6), recorded report jobs this runtime cannot bind, a
  changed toolkit CI file, a toolkit the receipts recorded that the contract no longer declares, a
  dirty checkout a seat authors into or a git lock file (`_pipeline_refusal`). Then: the launch; the
  seats wired dormant from their recorded files; `_restore_run` (the spawn registry, every instance's
  turns, the inboxes and unanswered questions to the human); `run.resume`; `_start_resumed`
  (children's turns, resumes the run stopped in, idle seats a text wakes); the router from its own
  lines. A stopped run resumes; a finished one is refused.
- `async run_request(request, *, topology=None, chatter=10, monitor=None, monitor_jsonl=None,
  report_formats=None)` — runs `run_research` and returns the root's last report.
- `async run_research_nohup(request, *, chatter=10, report_formats=None, human_channel=None,
  topology=None, run_id='auto', overwrite=False, resume=False, overseer=False, poll_s=5.0, stream=…)`
  (`graph/detached.py`) — the run in a detached child (`python -m auto_research`, `--topology` for a
  file), reconnected by a deterministic `run_id`; `resume=True` re-launches a dead or stopped backend
  under `--resume` (its argv names no request, topology or format); `RunDied` when it died without a
  result. Liveness is process existence (`backend.pid`, PID-reuse-safe), never log freshness.
- `Router(*, root, request, human, brief, human_handler, monitor, receipts, run_id, formats)` —
  `await run(state=None) -> RouteResult` (`.verdict`, `.verdicts`, `.reason`, `.human_rounds`: the
  reports sent to the human, none when unattended or without the human edge; `.state()`); `await
  turn(state)` runs one root turn. A version the ledger shows published is read back whole (its
  research report from its JSONL); a root without the human edge whose route ended records no second
  `route.end`, and a resume of an ended route starts no seat (`_start_resumed` skipped); the root's
  `self:` citations publish under its own source.
- Monitor events written here: `run.start`, `run.resume`, `run.resume.refused`, `route.turn`,
  `route.end`, `run.report`, `run.human.*`, `run.finish`, `run.error`, `run.interrupted`,
  `run.interrupt.step*`, `run.teardown.*`, `run.summary`, `run.metrics`, `unit.spawn`/`unit.end` for
  the starting units, `unit.seat`, `unit.seat.refused`.
- Live verification is opt-in (`--live`): the role cells drive `run_research` (row LV re-checks them
  on the router).
- No graph server: a run is watched on its ledger (`monitor.jsonl`, `scripts/run_monitor.py`) until the
  agent map (6b).

## Dependencies
- External: `langsmith` (the optional run span); no orchestration framework.
- Internal: `auto_research.agents`, `auto_research.units`, `auto_research.models`,
  `auto_research.retrieval`, `auto_research.schemas`, `auto_research.monitor`, `auto_research.hitl`,
  `auto_research.sandbox`, `auto_research.store`, `auto_research.provenance`, `auto_research.report`,
  `auto_research.toolkit_contract`, `auto_research.preflight`. Nothing under `units/`, `guard/` or
  `harness/` imports this package (pinned by `tests/test_unit.py`).

## Dictionary-level reference
- `router.py`: `ROUTE_TURN`/`ROUTE_END`/`ROUTE_EVENTS` (`route.turn`/`route.end`), `RUN_START`,
  `RUN_FINISH`, `RAN_PREFIXES`, `END_REPLY = "done"`, `HUMAN_SENT`, `HUMAN_REPLY`, `HUMAN_ENDS`;
  `route_key(n)` (`route@<n>`); `RouteState` (`n`, `started`, `reply`, `files`, `replies`,
  `published`, `ended`, `sent`, `human_end`) and `route_replay(rows) -> RouteState`; `RouteResult`; `Router`;
  `version_dir(run_id, k)` (`report/v<k>/` with `figures/`); `report_message(report, *, attached)`;
  `FORMAT_CHANGES`; `resume_refusal(rows, run_id)`; `recorded_launch(rows)`;
  `launch_mismatch(launched, *, request, topology, report_formats)`; `topology_sha256(topology)` (the
  canonical hash: the serialized mapping, keys sorted); `topology_difference(recorded, given) -> str |
  None`.
- `launch_topology(topology=None) -> Topology` — the run's topology (default `configured_topology()`),
  each seat naming the member it runs (`units.spawn.default_model`) unless its edits name one.
- `configured_topology() -> Topology` — `config/topology.yaml` (`config_paths.topology_yaml`) when the
  configuration holds it, else `schemas.topology.default_topology()`; `read_topology(path)`.
- `check_topology_file()` — preflight `topology`: the configuration's `topology.yaml`, when present,
  passes the launch's seat checks (`_seat_definitions`), refused naming the file.
- `async check_seat_topology(run_id, topology, *, resume, monitor, overseer=None) -> {instance:
  UnitDefinition}` — the topology
  checked against the templates and the run's configuration (`units.seats.topology_definitions`:
  definitions, fields, report kinds, toolkits, reach, grants, caps, receipt sources, runtime pairing,
  pipeline vendors) before any file is written; refused as `SeatError`, recorded `unit.seat.refused`.
- `async wire_seat_files(run_id, topology, units, *, overseer=None, resume=False, monitor=None) ->
  {instance: Seat}` — each seat's own file written (or, on a resume, read back and verified) and run on
  (`units.wiring.run_on_seat`); a duck-typed stand-in (no `Unit`) gets none.
- `RunSeats` — `topology`, `units` (each starting seat's unit by instance), `root`, `retrieval`,
  `registry`, `mcp_client`, `sandboxes`, `router`, `spawner`, `overseer`; `all` its units.
- `async wire_seats(seats, *, topology, run_id, orch, keys, monitor, run_control, sandbox_settings,
  closing, human_handler=None, retrieval=None, resume=False, overseer=None) -> RunSeats` — the one
  wiring function for the run path and the oracle's drivers: each seat's unit
  (`_seat_unit`: the one place a seat's unit is made, so a test may stand one in), its parent pointer,
  the seat files, the workspace folders, the run's context (`units.wiring.RunContext`, its table under
  the topology's caps), each seat through `wire_unit`, the human's commands, the run's registry,
  `unit.spawn` for every starting unit (its parent named), and the spawn registry (`Spawner`: the root
  a starting unit, every other seat its parent's child, `Spawner.seat`).
- `command_context(run_control, *, units, monitor, run_id)` — the `/status`, `/steer`, `/stop`,
  `/help` context; `units` a callable returning every unit the spawn registry holds.
- `async open_unit_instances(seats, monitor)` / `async close_unit_instances(monitor, reason, spawner=None)`,
  `async end_units(...)`, `take_stop(task)`, `open_sessions(run_control, spawner=None)`,
  `async end_run(...)` — instance identity and the run's end, as before row S.
- `RunLaunch`, `bind_run_contract`/`release_run_contract`, `bind_run_stores`/`release_run_stores`,
  `bind_run_report_jobs`, `start_run_stores`, `StoreNotReady`, `record_run_process`,
  `run_process_alive`, `sweep_dead_runs`, `stamp_run_environments`, `prepare_run_environments`,
  `report_formats_for` — the launch's steps (unchanged by row S).
- `ResumeRefused(PreflightError)` — a refused resume; nothing of the run was touched (the CLI writes no
  `result.json`).
- `ResearchRun(request, verdict, final_state, monitor, …)` — `verdict` the root's last filed report;
  `final_state` the route's (`human_rounds`, `reason`, the published artifacts).
- `load_orchestration_config` lives in `config_paths` (step 5 W1).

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
- 2026-12-01 — Step 6a row S: no routing by turns. `builder.py`, `state.py`, `position.py` and the six nodes deleted with
  `consensus/`; the router (`router.py`) runs the root's keyed turns (`route@<n>`), publishes each report, sends it to the
  human and starts the root's next turn on a reply (`done`, unattended or a timeout ends the run); `run_research(topology=)`
  replaces `seats=`, `reviewer=`, `io_agent=`, `lead=`, `workers=`, `consensus=` and `max_iterations` (starting seats the
  human's spawns, each with an optional brief; `launch_topology`); `max_briefs` replaces `max_iterations` and
  `debate_max_rounds`; `LEDGER_FORMAT` 6 (`route.*` lines; the topology on `run.start`); `--topology` replaces
  `--max-iterations` in the CLI and the detached launcher.
- 2026-12-01 — Step 6a row S (rulings S2-8, S1-6, the grant checks; review S1 2-5, 9, 10): the default team
  is `config/topology.yaml` (`configured_topology`, `read_topology`, preflight `check_topology_file`), no
  member named in code; a resume given its recorded topology (canonical hash) proceeds, another is refused
  naming the difference (`router.topology_sha256`, `topology_difference`); `check_seat_topology` returns the
  seats' definitions, held for the preflight (`units.definitions.launch_seats`); the detached reconnect
  reads the verdict as the recorded root's report kind and takes a `Topology` object (written beside the
  run's records); a resume of an ended route starts no seat; `human_rounds` counts reports sent; the root
  publishes under its own source; a published version read back returns its research report.
- 2026-12-01 — Step 6a row S (main's rulings S1-7, S1-8, S1-R1): `run.start` records `human_attended` and `human_channel` (the handler's class), and a resume attended otherwise is refused naming the channel (`_attendance_refusal`); the detached auto `run_id` hashes the request and the topology's canonical hash (`resolve_run_id(topology=)`); `check_seat_topology(human_attended=)` refuses a human channel for a root without the human edge.

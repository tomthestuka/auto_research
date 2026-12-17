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
the coding pipeline (`COORDINATOR_EDITS`: its summary and grant; it executes like every analyst). Every other edge is inside a unit's own turn:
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
  {version, answer, files, notes, source}`, `source` where the answer came from, its files minted by `hitl.attachments.mint_reply_attachments`) and
  starts the root's next turn. A root without the human edge runs one turn from its brief
  (`Unit.run_brief`, keyed `route@0`; its brief the seat's, else the request). A failure of the root's
  turn ends the run (its parent is the human); a child's failure is told to its parent
  (`units.spawn`), and the run goes on.
- **Caps.** `max_briefs` (each child takes up to that many briefs from its parent, its spawn's
  included) replaces `max_iterations` and `debate_max_rounds`; `max_agents` and `max_depth` stay
  run-wide; a topology's `caps` may lower each. Every unit turn answers a minted brief. A human reply
  resets no `max_briefs` count (it counts per edge per run); restart intensity starts afresh at the
  parent's next fresh turn (`units/DOCS.md`).
- The report folders and every role's report JSONL live **beside the ledger**, outside every
  allow-list (`sandbox/workspace.report_dir`, `report_record_path`), so no role can read a record back
  and mint its own typed numbers as a receipt; a plain-text copy of each report of a turn sits in the
  seat's own agent folder for `read_file` (`guard/DOCS.md`).
- A report accepted with a format's file missing (a renderer defect) is recorded loudly
  (`reviewer.compose_report.renderer_error`, level 1) and published as it stands; it never holds the
  root in a loop it cannot leave. A run with no receipt store records `reviewer.compose_report.no_store`.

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
  resume=False, install_signal_handlers=False, requested_by='python') -> ResearchRun` — the monitored
  entry. `topology`: a `Topology`, its serialized mapping, or a YAML/JSON file's path (default the
  configuration's, `configured_topology`), filled by `launch_topology`; checked at launch before any
  model call (`check_seat_topology`, recorded `unit.seat.refused`), its seats held for the preflight
  (`units.definitions.launch_seats`: the checks reading grants, toolkits and stores read each seat with
  its edits beside the templates), recorded on `run.start` (`topology`,
  `request`, `report_formats`, `report_jobs`, `ledger_format`, `overseer`, `requested_by`). `requested_by`
  names who asked for this launch or resume, one of `REQUESTERS` (`ui`: the UI server's `run_access`; `cli`:
  `python -m auto_research` typed by a person; `python`: code or a notebook, the default), recorded on
  `run.start` and `run.resume` as told (the detached backend by its `--requested-by`), never read from the
  environment; record only (a resume compares nothing on it; nothing reads it yet; a ledger without it, older than this row, reads `unknown` to a reader); another
  value raises `ValueError` before anything is written. Resolves the human channel
  (`hitl.resolve_handler`), builds the `RunMonitor` before the preflight (each check lands as
  `preflight.<name>`), installs the run's cost meter, binds the toolkit contract, the stores and the
  report jobs, prunes dead coding sessions and pinned toolkit views, wires the seats (`wire_seats`)
  and runs the router. Every run holds the overseer (row ON; `units.overseer`), recorded on `run.start`
  as `overseer: true`; a resume runs as its launch recorded (a run launched before row ON, holding no key,
  resumes without it). A `HarnessFault` that ends the run untold is sent to the human first
  (`_tell_human_of_fault`; `run.error` carries `human_told`, true only when a channel posted it:
  `hitl.edge.channel_notify`, so a UI-only or terminal run records the human untold, ruling 5; a fault whose
  notice is already on the record, `HarnessFault.noticed`, is not noticed again: one record per fault, row
  T4); the stop
  checklist likewise is step `stop_checklist` only through a channel that posts (on a UI-only edge it is
  recorded for the UI as step `stop_checklist_recorded`, through the step's bounds; on a channel without
  `notify`, skipped); `run.summary` and `run.metrics` follow
  `run.finish` or `run.error`. `run.finish` carries `final_state` (as JSON) and the report paths
  (`report_jsonl`, `report_latex`, `report_pdf`, `report_html`), what a reader rebuilds the run from.
  **The run's lock and end marker** (row L): `run_research` holds the run's lock (`hold_run`, `run_lock`)
  from entry to exit, taken before any ledger read or write unless the caller holds it (the CLI does,
  re-entered here); a resume of a run another process holds is refused `ResumeRefused` "still running",
  writing nothing. The body (`_run_research`) records into `_RunEnd` (its monitor, its UI socket, whether
  `run.start` was recorded); `_end_ledger` then closes the socket and writes exactly one
  `run.end {status, error?}` (`monitor.events.RUN_END`), the ledger's last line, after `run.summary` and
  `run.metrics`: `finished`, `stopped` (`UserInterruptionError`), `failed` (after `run.start`), `refused`
  (before it: a refused resume, the topology, the preflight, a store, the UI socket); written with
  `record_now`, so a cancel landing in the end still writes it (the cancel re-raised after). **The run's
  UI socket** (`hitl.ui.RunSocket`, contract A) opens on every run, attended or not, after a resume's
  refusal check and before the launch step and preflight (so `--human ui`'s ping is answered), with the
  human edge and the monitor; `wire_seats(commands_to=(socket,))` attaches the run's commands; a bind
  failure (`UiSocketError`) is recorded `run.ui_socket.error` and refuses the launch.
  **A stop tears down leaf to root, in the run task** (ruling D8; `_interrupt_cleanup`): the spawned
  units leaf to root (`Spawner.close`; its checklist line is ✗ naming each child still closing or whose close failed,
  `Spawner.close_problems`), resumed seats and awaited replies (`cancel_resumed`, which also
  cancels the run's background tasks: each spawned seat's life), each sandbox, every open coding session
  (`open_sessions`, leaf to root by the run's `teardown_order`), the MCP client, the store keys,
  `run.interrupted` + `run.summary`, the landing checklist (`_stop_checklist`), the connector last;
  every step bounded and recorded (`run.interrupt.step` / `step_error` / `step_timeout` /
  `step_skipped`); the caller gets `UserInterruptionError` with its artifacts. **The checklist**,
  through the connector's `notify`, names every step in order, ✓, ✗ with the reason it failed, or
  "– skipped (reason)", then each command still running that the close cancels (the connector's
  `in_flight_commands()`, "/status answer – cancelled by /stop"), ending "cleanup complete" or "cleanup
  finished with failures". Each open coding session is a step ("authoring branch reset", "(<group>)"
  each when several); a reset whose patch could not be saved is ✓ "reset; saving its patch failed"; a
  coder whose disconnect raised after its reset is a second line, "coder disconnected ✗" (C2d); a reset
  `aclose` reports as failed is shown ✗, read back from the ledger (`_ledger_mark`/`_ledger_since`). An
  outer cancel during the cleanup, or one that landed with the stop's own (`_spend_cancels`), is held
  until every step ran, then re-raised. Once the run ends the run task is unregistered, so a late
  `/stop` cannot cancel the teardown. **A channel failure** (`run_control.fatal`, a resumed seat's
  `ReactBudgetExhausted`, ruling D6) cancels the run task; `run_research` runs the same cleanup in the
  run task (`_interrupt_cleanup(fatal=)`), recorded as `run.error` from `channel`, not
  `run.interrupted`, and raises it; `fatal` is checked once more after the router returns; a human stop
  that came first wins over a later failure. An outer cancel that is
  not a stop runs the same `finally` with its cancel spent (anyio 4.16), the original cancel ending
  the run. A setup step that fails closes what the setup opened, leaf to root, on one
  `contextlib.AsyncExitStack` (D1d): first the run task is unregistered and the signal handlers
  restored (a stop during the closes cuts none short and keeps the setup's error), then each sandbox,
  the units' processes, the connector; a setup failure after `run.start` records `run.error` and
  `run.summary` before the closes; a stop landing mid-setup takes a stop's path (D1e); a `run.error`
  that cannot be written leaves the setup's error standing and the closes still run. Every close goes
  through `_closed` (a raise recorded as `run.teardown.<what>_error`).
  **Resume** (`resume=True`): the ledger's rows are read once; refused before anything is launched
  (`ResumeRefused`, a `PreflightError`, recorded `run.resume.refused`, the ledger then ending `run.end`
  refused): a run whose process holds its lock (refused at entry, nothing written), another `ledger_format` (`router.resume_refusal`, naming what changed:
  `router.FORMAT_CHANGES`), a finished run, a ledger holding what only a started run writes
  (`router.RAN_PREFIXES`) but no `run.start`, a request, topology or report formats that differ from
  the recorded launch (`router.launch_mismatch`; a given topology is read as the launch reads it and
  compared by canonical hash: identical proceeds, another is refused naming each difference,
  `router.topology_difference`; main's ruling S1-6), recorded report jobs this runtime cannot bind, a
  changed toolkit CI file, a toolkit the receipts recorded that the contract no longer declares, a
  dirty checkout a seat authors into or a git lock file (`_pipeline_refusal`). Then: the launch; the
  seats wired dormant from their recorded files, but every instance a parent's stop ended
  (`units.run.stopped_set`, read before the wiring; row S5); `_restore_run` (the spawn registry, every instance's
  turns, the inboxes and unanswered questions to the human, then each stop the run died during completed
  once, `Spawner.complete_stops`); `run.resume`; `_start_resumed`
  (children's turns, resumes the run stopped in, idle seats a text wakes); the router from its own
  lines. A stopped run resumes; a finished one is refused.
- `async run_request(request, *, topology=None, chatter=10, monitor=None, monitor_jsonl=None,
  report_formats=None)` — runs `run_research` and returns the root's last report.
- `async run_research_nohup(request, *, chatter=10, report_formats=None, human_channel=None,
  topology=None, run_id='auto', overwrite=False, resume=False, poll_s=5.0, stream=…)`
  (`graph/detached.py`) — the run in a detached child (`python -m auto_research` in its own session,
  `--topology` for a file), so a killed kernel does not kill it; re-running the same call reconnects by
  a deterministic `run_id` (`'auto'`: a SHA-256 of the request and the topology's canonical hash,
  `resolve_run_id`; a named string forces a distinct run, validated path-safe). `overwrite=True` erases
  an existing run and starts fresh but refuses while it is alive. Liveness is the run's lock
  (`is_run_alive`: `run_lock.held_at(run_lock.lock_beside(run_dir))`, row L), never log freshness;
  `run_status(run_dir)` reads `alive` (the lock held), `done` (else the ledger's last line `run.end`),
  `dead` (a ledger that does not end so), `absent` (no ledger). Live progress streams to `stream`
  (default: the current cell's `sys.stdout`, resolved at call time; `None` silences) by following the
  run's `monitor.jsonl`; output is rebuilt from the ledger (`run_outcome(run_dir)`: the deciding
  `run.end`, the last not `refused`, and the `run.finish` before it; `reconstruct_run`: `stopped` raises
  `UserInterruptionError`, `failed` or only `refused` ends raise `RunDied`). The launcher
  (`_default_launcher`, `requested_by` a required keyword, no default: a launcher that does not say who asked raises `TypeError`, nothing spawned) spawns `_backend_argv(...)` (always naming
  `--requested-by`: `python` from `run_research_nohup`, launch and resume alike; `ui` from `run_access`)
  orphaned and returns its pid once the backend holds
  the run's lock (`await_backend_lock`: a backend that exits first raises `RunDied` naming its log at
  once; none within `run_launch_wait_s`, `env.RuntimeTimeouts`, raises `RunDied` too). `human_channel='cli'` is rejected (no stdin). `resume=True` re-launches a dead,
  failed or stopped backend under `--resume` (its argv names no request, topology or format; a
  finished run is reconnected to); `resume` and `overwrite` are mutually exclusive. `RunDied(run_id,
  reason, *, log_path=None, partial='')` when the process died before its ledger's `run.end` (no silent
  relaunch).
- `Router(*, root, request, human, brief, human_handler, monitor, receipts, run_id, formats)` —
  `await run(state=None) -> RouteResult` (`.verdict`, `.verdicts`, `.reason`, `.human_rounds`: the
  reports sent to the human, none when unattended or without the human edge; `.state()`); `await
  turn(state)` runs one root turn. A version the ledger shows published is read back whole (its
  research report from its JSONL); a root without the human edge whose route ended records no second
  `route.end`, and a resume of an ended route starts no seat (`_start_resumed` skipped); the root's
  `self:` citations publish under its own source.
- Monitor events written here: `run.start`, `run.resume`, `run.resume.refused`, `route.turn`,
  `route.end`, `run.report`, `run.human.*`, `run.finish`, `run.error`, `run.interrupted`,
  `run.interrupt.step*`, `run.teardown.*` (`session_error`, `connector_error`, `timeout`, …),
  `run.summary`, `run.metrics`, `unit.spawn`/`unit.end` for the starting units, `unit.seat`,
  `unit.seat.refused`, `reviewer.compose_report.renderer_error` / `.no_store`,
  `pipeline.session.pruned` / `prune_error`, `toolkit.view.pruned` / `prune_error` / `release_error`,
  `store.launch`, `store.launch.error`, `store.reconcile`, `store.retire.completed`, `store.credentials.sweep` / `sweep_error`,
  `env.fingerprint.error`.
- Live verification is opt-in (`--live`): the role cells drive `run_research` through the router
  (`run_research(topology=…)`; the reviewer-only topology too, `tests/test_live_blue_reviewer_only.py`).
- No graph server: a run is watched on its ledger (`monitor.jsonl`, `scripts/run_monitor.py`) until the
  agent map (6b).
- `detached.topology_file(run_directory, topology)`: a topology given as data (a `Topology` or its
  mapping) written to `topology.yaml` beside the run's records and its path returned, a path or `None` as
  given; read by `run_research_nohup` and `run_access.launch`. `run_research` mints a fresh run id through
  `run_access.new_run_id`.

## Residuals
- Outer-cancel teardown: a second cancel during the teardown still skips the rest of it; an
  anyio-scope caller re-delivers its cancel and the teardown aborts (every caller here is plain
  asyncio); an outer cancel during the normal-finish teardown is not spent; with nested expired
  timeouts the outer one may misreport.
- The liveness refusal sees a process only once its launch recorded it (`RunLaunch.start`), so a
  resume started in the first instants of another's launch is not refused.
- A ledger with no `run.start` and nothing else a run writes (its launch was refused) starts fresh and
  needs its request (`router.resume_refusal`).
- A kill between a version's publish (`publish_report`, which mints its `rev:dN`) and its `run.report`
  line publishes the version again at the resume (the first receipts orphaned).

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
  `version_dir(run_id, k)` (`report/v<k>/` with `figures/`; `version_path(run_id, k)` the same folder, made by nothing); `report_message(report, *, attached, retired=())` (the run's retirements as lines after the attachment line);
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
- `async check_seat_topology(run_id, topology, *, resume, monitor, overseer=True) -> {instance:
  UnitDefinition}` — the topology
  checked against the templates and the run's configuration (`units.seats.topology_definitions`:
  definitions, fields, report kinds, toolkits, reach, grants, caps, receipt sources, runtime pairing,
  pipeline vendors) before any file is written; refused as `SeatError`, recorded `unit.seat.refused`.
- `async wire_seat_files(run_id, topology, units, *, resume=False, monitor=None) ->
  {instance: Seat}` — each seat of `units` (the overseer's when `units` holds it) has its own file written (or, on a resume, read back and verified) and run on
  (`units.wiring.run_on_seat`); a duck-typed stand-in (no `Unit`) gets none.
- `RunSeats` — `topology`, `units` (each starting seat's unit by instance), `root`, `retrieval`,
  `registry`, `mcp_client`, `sandboxes`, `router`, `spawner`, `overseer`; `all` its units.
- `async wire_seats(seats, *, topology, run_id, orch, keys, monitor, run_control, sandbox_settings,
  closing, human_handler=None, retrieval=None, resume=False, overseer=True, stopped=frozenset(),
  commands_to=()) -> RunSeats`
  (`commands_to`, row U: objects that also take the run's `CommandContext` through `attach_commands`, the
  run's UI socket `hitl.ui.RunSocket`, so a headless run takes commands; one context for the handler and them)
  (`overseer`: the overseer's seat, gate and file, in every run; False only for a resumed run launched
  without it)
  (`stopped`, row S5: the seats a parent's stop ended, never built, wired, keyed or opened again) — the one
  wiring function for the run path and the oracle's drivers: each seat's unit
  (`_seat_unit`: the one place a seat's unit is made, so a test may stand one in), its parent pointer,
  the seat files, the workspace folders, the run's context (`units.wiring.RunContext`, its table under
  the topology's caps), each seat through `wire_unit`, the human's commands, the run's registry,
  `unit.spawn` for every starting unit (its parent named), and the spawn registry (`Spawner`: the root
  a starting unit, every other seat its parent's child, `Spawner.seat`; its `seat_closer` the run's
  `UnitProcesses.close`, so a parent's stop of a starting seat closes that seat's processes alone, row S3).
- `command_context(run_control, *, units, monitor, run_id, spawner=None)` — the `/status`, `/steer`, `/stop`,
  `/help` context; `units` a callable returning every unit the spawn registry holds; `spawner` (row S5)
  one returning the registry: the roster names each instance a parent's stop ended "stopped by <parent>",
  also one a resumed run never wired (its model from its seat file, `units.spawn.seat_model`), and
  `CommandContext.stopped_by` reads the registry (`/steer` refuses a stopped unit); `CommandContext.overseer`
  names the registry's overseer instance, told every announcement (`hitl.commands.announce_command`).
- `async open_unit_instances(seats, monitor)` / `async close_unit_instances(monitor, reason, spawner=None)` —
  `unit.spawn` for each starting unit (instance = its name, its topology parent named, no call, its `runtime`
  from `units.runtime.runtime_name`) and
  `unit.end` for every instance still open (recorded, never raised, idempotent), leaf to root in
  `spawner.teardown_order()` when given. Reasons: "the run ended" (`end_run`), "the run was stopped" /
  "the run failed" (a stop's or a channel failure's cleanup), "the run's setup failed", and the run's
  last `finally` for whatever is still open.
- `async end_units(run_control, monitor, reason, spawner=None, *, finished=False)` — the spawned units closed
  leaf to root (`spawner.close`), the resumed seats cancelled (bounded), then, for a run that finished
  (`finished`), every inbox still pending cleared (`RunControl.clear_inboxes`, `inbox.cleared` "the run
  ended": a finished run is never resumed, so nothing would deliver them), then every open instance ended. A
  stopped or failed run (a run incident) is resumable and keeps its inboxes pending for the resume.
- `take_stop(task) -> bool` — the run task takes the cancel that delivered a stop or a channel failure
  and spends any other counted with it; returns whether an outer cancel came along.
- `open_sessions(run_control, spawner=None) -> list[(group, session)]` — every coding session open on
  the run, leaf to root (`spawner.teardown_order()`; a group the table does not hold after them, in
  opening order); the stop's step and `end_run` close them in this order.
- `async end_run(run_control, *, sandboxes, mcp_client, launch, human_handler, monitor, spawner=None,
  finished=False)` — the run's own teardown when no stop's cleanup ran (D8, leaf to root): the spawned
  units, resumed seats (bounded), a finished run's pending inboxes cleared (`finished`, set by
  `_run_research` once the route returned whole), the units' ends, REPLs, coding sessions left open (C2c), the units' processes (each
  shell, each opener and each unit's `/tmp`), the run's toolkit views (`toolkit.view.release_error` on a
  failure), the store keys, the human channel.
- `RunLaunch(run_id, monitor, recorded_ci=None)` — the launch step and its end as one seam (S13a): `start()` →
  the configuration read once (`.orch`), `bind_run_contract`, `bind_run_stores`,
  `start_run_stores`, `bind_run_data_sets` (`recorded_ci`: a resume's recorded `toolkit_ci`); `hold(control)` gives the run control its keys; `revoke()` (recorded, never
  raised, idempotent); `release()`; `end()` = revoke, then release; an async context manager too.
  Live cells driving units outside the run use it (`tests/live_store.run_stores`).
- `bind_run_contract(orch, run_id)` / `release_run_contract`, `bind_run_stores` / `release_run_stores` —
  the toolkit contract and the `stores:` block bound for the run from the configuration read once;
  a second run of the process declaring another contract or store block is refused, one with the same
  shares it (and the toolkits' CI declarations the running runs bound); the last run's
  `release_run_contract` releases the data set pins too (`toolkit_contract.release_data_pins`).
  `bind_run_report_jobs`.
- `async bind_run_data_sets(orch, run_id, monitor, recorded=None)` (module data_sets) — after the store
  launch step's reconcile and before the preflight: a fresh launch pins each toolkit's `ci.yaml` data sets
  to the current products of the mirrored store (`toolkit_contract.resolve_data_pins`; a store that does
  not answer recorded `store.launch.error` and raised); a resume binds the pins its `run.start` recorded
  (`recorded`) and never resolves again. While another run of the process holds the contract, a fresh
  launch shares its pins and a resume recording others is refused. `run.start`'s `toolkit_ci` is
  `toolkit_contract.data_sets_record` (`{toolkit: {sha256, jobs, data_sets: {name: DataPin}}}`); a
  missing set is refused by preflight `toolkit_data_sets`.
- `async start_run_stores(run_id, keys, monitor)` — per bound store: started when local
  (`store.launch`), required ready, the dead runs' keys swept (`sweep_dead_runs`), then reconciled as
  the run's own reconciler login (`RECONCILER_UNIT`, `store.reconcile`), then, on that login, every
  retire a unit made whose deletion is unrecorded completed (`store.retire.complete_unit_retires`, one
  `store.retire.completed {store, recipe, unit, deleted, absent, left}` each); a failure recorded
  (`store.launch.error`) and raised. `StoreNotReady(RuntimeError)` — a store's servers are not running
  here, in the store's own words; the live cells skip on it and fail on a configuration defect.
- `async check_launch(payload) -> list[{path, message}]` — the launch's model-free checks (the CLI's `--check`,
  `run_access.check`; row C): `payload` `{request, topology, channel}`, each problem's `path` a JSON pointer into
  it: the request as `ResearchRequest`, the topology by `launch_topology`, the channel by
  `hitl.resolve.channel_problem` (`/channel`), then `check_seat_topology`'s first refusal (attended unless the
  channel is missing or `none`) at `/topology/seats/<index>/<field>`. Writes nothing.
- `hold_run(run_id, *, resume=False)` — a context manager holding the run's lock (`run_lock.hold`,
  re-entrant): `run_lock.RunStillRunning` when another process holds it, `ResumeRefused` "still running"
  for a resume. `async sweep_dead_runs(store, run_id, monitor)` (every other run with live keys whose
  process is known gone, `run_lock.gone`: its lock file here, free; a run with no lock here is left alone;
  `store.credentials.sweep` / `sweep_error`). `_prune_dead_sessions` and `_prune_dead_views` judge a run
  dead the same way.
- `stamp_run_environments(run_id, *, analysis=None) -> str` — the run's environment fingerprint and lock
  (its error recorded `env.fingerprint.error`, the run goes on); `prepare_run_environments(run_id, orch,
  monitor) -> (SandboxSettings, Exception | None)` — environments reconciled in every declared toolkit,
  the stamp's error returned for the caller to record; `report_formats_for(orch, requested=None)`.
- `ResumeRefused(PreflightError)` — a refused resume; nothing of the run was touched, its ledger ending
  `run.end` refused (none for a run still running: its ledger is its process's).
- `ResearchRun(request, verdict, final_state, monitor, …)` — `verdict` the root's last filed report;
  `final_state` the route's (`human_rounds`, `reason`, the published artifacts).
- `load_orchestration_config` lives in `config_paths` (step 5 W1).

## Changelog
Compacted 2026-11-21 (D1) and 2026-12-01 (row 6a D); detail in git history.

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
- 2026-11-23 → 11-24 — Rows BR, RC0, RC2 (compacted 2026-12-01, row 6a D; detail in history): the reviewer's
  follow-up read off its filed turn (gone with step 6a row S); `RunLaunch.start` binds each report class's jobs
  (`bind_run_report_jobs`), recorded on `run.start`; a resume whose recorded `report_jobs` this runtime cannot bind
  is refused; `LEDGER_FORMAT` 2 then 3, each older format refused at resume (`FORMAT_CHANGES`).
- 2026-11-28 → 11-29 — Phase 3 step 6 rows K1–K8: no pipeline target bound for the run (K1); `run.start` records
  `toolkit_ci`, a resume refused for a changed CI file (K3); dead coding sessions pruned at launch (K2); the credit
  fold left the graph for the run's table (K5); any seat holds the grant (K6); dead runs' pinned views pruned (K7);
  the resume-time authoring-branch heal retired, `_pipeline_refusal` refusing a dirty checkout or a git lock file
  (K8). Rulings: (main Q2) a dirty root checkout is a person's edit; (K8 ruling 12) git's lock files named for a
  person to remove.
- 2026-11-30 — `FORMAT_CHANGES[4]` (`links`); `run.metrics` beside every `run.summary`; the overseer opt-in
  (`run_research(overseer=)`, `--overseer`, recorded on `run.start`; its seat edits `model` and `caps` only, main's
  C4); `/help`'s roster carries summaries; row 6a N's `FORMAT_CHANGES[5]`; row 6a M's `_seat_members` (main: no media
  check on a seat's member).
- 2026-12-01 — Row 6a L: LangGraph replaced by our own loop (ruled 2026-11-30: no framework fits; its limits forced
  a second resume path), behaviour unchanged; `serve.py`, `langgraph.json` and the `langgraph`/`langgraph-cli`
  dependencies removed (no Studio entry).
- 2026-12-01 — Step 6a row S: no routing by turns. `builder.py`, `state.py`, `position.py` and the six nodes deleted
  with `consensus/`; the router (`router.py`) runs the root's keyed turns (`route@<n>`), publishes each report, sends
  it to the human and starts the root's next turn on a reply (`done`, unattended or a timeout ends the run);
  `run_research(topology=)` replaces `seats=`, `reviewer=`, `io_agent=`, `lead=`, `workers=`, `consensus=` and
  `max_iterations` (starting seats the human's spawns, each with an optional brief; `launch_topology`);
  `max_briefs` replaces `max_iterations` and `debate_max_rounds`; `LEDGER_FORMAT` 6 (`route.*` lines; the topology
  on `run.start`); `--topology` replaces `--max-iterations` in the CLI and the detached launcher. Rulings (main):
  the default team is `config/topology.yaml`, no member named in code (S2-8); a resume given its recorded topology
  proceeds, another is refused naming the difference (S1-6); `run.start` records the human channel and a resume
  attended otherwise is refused (S1-7, S1-8, S1-R1).
- 2026-12-01 — Row 6a D (docs): this changelog compacted by period (the step-6a row L and S entries kept whole in
  substance).
- 2026-12-01 — Row 6a D, nothing-lost review (b1–b5, b10, b12): the stop's checklist, the channel-failure
  path, the setup's order, the launch steps, `run_research_nohup`'s clauses, the events this package
  writes and the residuals (outer cancel, liveness, a fresh ledger, a re-publish) restored from the
  pre-6a text against the code; a human reply resets no `max_briefs` count.
- 2026-12-03 — Row S3 (subtree stop): `wire_seats` sets `Spawner.seat_closer` to the run's `UnitProcesses.close`, so a parent's stop closes a starting seat's processes (REPL, driver, shell, opener, `/tmp`) and no one else's.
- 2026-12-03 — Row S5 (subtree stop, resume): `run_research` reads the stopped set from the ledger before the wiring and passes it to `wire_seats(stopped=)`, which builds no stopped seat (main's ruling Q2); `_restore_run` completes each open stop (`Spawner.complete_stops`) after the inboxes, before `run.resume`.
- 2026-12-03 — Row S5 (subtree stop): `command_context(spawner=)`: the roster lists stopped instances, unwired ones included, "stopped by <parent>" with their seat-file model; `wire_seats` passes the run's spawn registry.
- 2026-12-04 — `FORMAT_CHANGES[7]` (row T1, module unit_repl): a unit may run several toolkits, each turn's start recording the commit each toolkit's REPL reads.
- 2026-12-05 — Row ON (user ruling, option A): the overseer in every run; `run_research(overseer=)`,
  `run_research_nohup(overseer=)`, the backend's `--overseer` and the resume refusal for it removed; the
  seat functions take `overseer: bool = True`; `run.start` records `overseer: true`; a resume reads it,
  an absent key (a run launched before row ON) resuming without the overseer; no `LEDGER_FORMAT` bump.
- 2026-12-07 — Row B (module ui_runtime): `detached.topology_file` factored out of `run_research_nohup`;
  `run_research` mints its id with `run_access.new_run_id`.
- 2026-12-07 — Row C (module ui_runtime): `async check_launch(payload) -> [{path, message}]` (the `--check` entry:
  request validation, `launch_topology`, then `check_seat_topology` with `human_attended` from the channel; a
  `SeatError` pointed at `/topology/seats/<index>/<field>`, a definition field under `edits`); `check_seat_topology`
  takes `human_attended`.
- 2026-12-07 — Row U (module ui_runtime): `wire_seats(commands_to=)`: the run's command context built once for a
  command-capable handler and each object named (the run's UI socket), which takes it unguarded.
- 2026-12-07 — Row H (module ui_runtime): `run.human.reply` data gains `source`; `run_research` binds the
  human edge (`hitl.edge.HumanEdge`) to the run's monitor and run control once each exists
  (`runtime._bind_edge`); `_channel_name` reads an edge's `channel_name` (its channel's class, as recorded
  before row H, so a resume's attendance check of an earlier run matches; `ui` for a UI-only run); the CLI's
  `--human` and the detached client take `ui`.
- 2026-12-07 — Row L (module ui_runtime): the run's lock is its one liveness fact and the ledger's `run.end` its one end
  marker (user ruling (a)): `run_research` holds the lock (`hold_run`) and ends every exit with one `run.end`
  (`_RunEnd`, `_end_ledger`), its last line; `run.finish` gains `final_state` and the report paths; the run's UI socket
  opened on every run before the preflight, its commands attached through `wire_seats(commands_to=)`, closed before
  `run.end`; `record_run_process`, `run_process_record`, `run_process_alive`, `RUN_PROCESS_FILE` (`runtime.json`)
  retired, the sweep and both prunes on `run_lock.gone`; `graph.detached` reads the lock and the ledger
  (`run_status`, `run_outcome`, `reconstruct_run`), `backend.pid` and `result.json` retired, the launcher's handshake
  (`_backend_argv`, `await_backend_lock`, `run_launch_wait_s`). Residuals (ruled): a ledger written before `run.end`
  existed reads died; on an NFS data dir mounted `local_lock` the lock is per host; a run from before the lock (no
  `run.lock`) is never judged dead by a sweep or prune; two launches of one id at once: the second's launcher can
  return the first's lock (the second backend exits refused).
- 2026-12-07 — Row L review (`logs/dev/reviews/ui_runtime_L.md`): `RunLaunch.start` holds the run's lock (released by
  `release()`), so a launch outside `run_research` (live cells, the oracle's drivers) is swept and pruned once its
  process is gone (L-1); `run_research_nohup` raises `RunDied` "the resume was refused: …" when the resume it launched
  ended `refused` (L-2), launches off the event loop (`asyncio.to_thread`, L-7); `run_status` reads only the ledger's
  last 64 KiB (`_ends_with_run_end`, L-6); a backend gone without an end is named so (L-10).
- 2026-12-07 — Row T1 (module ui_runtime): `_run_research` loads `.env` (`env.load_env_file`) before it builds the
  human handler ([F31]); `check_launch` refuses the channel at `/channel` by `hitl.resolve.channel_problem` (an
  unknown name, `auto`, `cli`, unset variables) and reads attendance as `channel != "none"`; `_tell_human_of_fault`
  and the stop checklist count the human told only through a channel's own `notify` (ruling 5).
- 2026-12-07 — Row T1 review: the stop checklist on a UI-only edge is step `stop_checklist_recorded` (bounded and
  cancel-safe as every step); `check_launch` reads a missing channel as unattended (one `/channel` problem).
- 2026-12-07 — Row T2 (module ui_runtime): `router.version_path(run_id, version)`, the report version's folder
  created by nothing (`version_dir` makes it over it); `detached.check_run_id`, the path-safe rule
  `resolve_run_id` holds a named run to.
- 2026-12-07 — Row T4 (module ui_runtime): `_tell_human_of_fault` notices a fault once (`HarnessFault.noticed`, main's ruling 3); docs: `check_launch` in the dictionary.
- 2026-12-08 — Row LV6b-P2 (module ui_e2e): `run_research`'s launch and resume close a killed launch's ping (`hitl.resolve.close_killed_pings`) after the UI socket opens and before `RunLaunch.start` and the preflight.
- 2026-12-08 — Row LV6b-R (module ui_e2e): `run.start` and `run.resume` record `requested_by` (`ui`, `cli`, `python`; `REQUESTERS`): `run_research(requested_by='python')`, the detached launcher's `--requested-by` (`run_research_nohup` `python`, `run_access` `ui`); record only, an older ledger reads `unknown` (user ruling).
- 2026-12-08 — Row LV6b-R D1 (module ui_e2e): `requested_by` a required keyword of `_backend_argv` and `_default_launcher`, no default (main's ruling D1: a launcher that forgets it fails instead of recording `python`).
- 2026-12-08 — Module retire, row RT2: `start_run_stores` completes a unit's cut-short retire after the reconcile pass (`store.retire.complete_unit_retires` on the run's reconciler login), each a `store.retire.completed` line.
- 2026-12-08 — Module retire, row RT5: the router's render reads the run's retirements (`store.retire.retirements`, when the run bound stores) at each attempt; `_publish` passes them to `publish_report(retired=)`, `_human` to `report_message(retired=)`.
- 2026-12-09 — Module data_sets, row DS1: `bind_run_data_sets` (the toolkits' data sets pinned at a fresh launch after the store reconcile, a resume's bound as recorded), `RunLaunch(recorded_ci=)`, `run.start` `toolkit_ci.<toolkit>.data_sets`.
- 2026-12-15 — Module data_sets, review L4, L8: `release_run_contract` releases the data set pins with the last
  run holding the contract; tests pin a resume's recorded pins through `run_research` and `store.launch.error`.
- 2026-12-16 — Module colead_shell, row ST4: the stop checklist's "child units closed leaf to root" is ✗, naming the children, when a child's close timed out or failed (it read ✓ after a `spawn.close_timeout`).
- 2026-12-16 — Module colead_shell, row ST4 (F6): `Spawner.close_problems()` names only children still closing after the last close ("still closing after N s") or whose close failed; a late close stays the ledger's `spawn.close_timeout`.
- 2026-12-17 — Row H1 (module ui_harness): `open_unit_instances` passes each starting seat's `runtime_name` to `open_instance`, so its `unit.spawn` names the harness.
- 2026-12-17 — Row H6 (module ui_harness): a finished run clears every inbox still pending before its units' `unit.end` (`end_run`/`end_units` `finished=`, `RunControl.clear_inboxes`, `inbox.cleared` "the run ended"), so a steer no step read reads not delivered; a stopped or failed run keeps them for its resume (`tests/test_steers_run_end.py`).
- 2026-12-17 — Module announce: `command_context` wires `CommandContext.overseer` from the spawn registry.

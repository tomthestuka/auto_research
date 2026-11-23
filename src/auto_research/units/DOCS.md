# `auto_research.units` — unit definitions

## Purpose
Phase 3 makes every graph role one unit, configured per instance (CLAUDE.md §9). A **definition**
is the data that configures one: one YAML file per definition, `config/units/<name>.yaml`
(§9.11 q1, ruled 2026-11-18). This package loads the definitions and resolves every name they hold
against today's code and configuration, and holds the unit itself (`units/unit.py`, step 1 C2):
the four graph role classes (`agents.roles`) are thin subclasses of `Unit`, each configured by its
definition.

## Architecture
- **One model, data only.** `schemas.unit.UnitDefinition` (Pydantic v2, `extra="forbid"`, frozen,
  every field required but `source`) checks the shape. Every choice is a name. The model imports only pydantic,
  so `auto_research.schemas` stays a leaf; its JSON Schema is what the agent map's forms use (step 6b).
- **Names resolve in the loader.** `units.definitions` holds one registry per kind of name, each
  entry importing today's object from where it lives (validators from `agents.react`,
  `agents.reviewer_tools`, `agents.librarian_tools`; report types and their surfaces; tool names;
  the cap readers in `agents.roles`). The model registry role and the prompt file are checked
  against `models.yaml` and `prompts/`, the toolkits against the bound toolkit contract
  (`toolkit_contract.toolkits()`, C3). A name that
  does not resolve fails the load with a `DefinitionError` naming the file and the field.
- **Configuration directory.** Definitions are read from `units/` in the configuration directory
  (`config_paths.config_dir()`, so `AUTO_RESEARCH_CONFIG_DIR` moves them with every other file).
- **A field exists only where two of today's roles differ, plus identity** (CLAUDE.md §1). Each
  field and the roles that justify it (`model`, `prompt` and `report` are load-bearing since C3:
  the unit runs on them):

| Field | Type | Today's values differ between |
|---|---|---|
| `name` | identifier, = file stem | identity: `reviewer`, `librarian_io`, `analyst_worker`, `analyst_lead` (each matches its model role, prompt file and channel address) |
| `source` | receipt handle prefix, optional | identity (user ruling 2026-11-19): reviewer `rev`, librarian_io `lib`; absent, the instance's name (`analyst_worker_<n>`, `analyst_lead`) |
| `model` | `models.yaml` role | every role (`reviewer`, `librarian_io`, `analyst_worker`, `analyst_lead`) |
| `prompt` | file in `prompts/` (a unit role's) | every role (`conventions.md` is loaded before each) |
| `report` | report kind name | every role; worker `worker_report` vs lead `lead_report`: one class (`AnalystReport`), different `prose_fields` and `status` values (§7) |
| `validators` | names, ≥1, in order | every role; reviewer and lead also run `turn_brief_problems` (their read-only report surface), worker and librarian do not |
| `tool_sets` | names | reviewer `[read_file, list_dir, web, papers]` vs librarian `[literature]` vs lead `[read_file, list_dir, web, catalog]` vs worker `[read_file, web]` |
| `execution` | strict bool | worker `true` (REPL + the builtin shell server's `bash_exec` and `list_dir`) vs the other three `false` |
| `toolkits` | `toolkits:` names | worker `[research_toolkit]` vs the other three `[]` |
| `coding_pipeline` | a `toolkits:` name or null (kind B's target, ruling 2026-11-22) | lead `research_toolkit` vs the other three `null` |
| `caps.react_loop` | `orchestration.yaml` key | librarian `librarian_react_loop_cap` vs the other three `react_loop_cap` |
| `reach.read` | place names | reviewer and lead `[run, papers, toolkits]` vs worker `[runs, software]` vs librarian `[]` |
| `reach.write` | place names (`own` only) | worker `[own]` vs the other three `[]` |
| `reach.stores` | `{store: reader\|producer}`, ≤ 1 entry | lead `{db: reader}` vs worker `{db: producer}` vs reviewer and librarian `{}` |

  Left out because no two roles differ today: the absolute cap and the grace window (same keys for
  all four), the report and channel tools (every unit has them), and a reach's network and
  environments (every jailed unit process has network today; environments follow from `execution`).
  Left out by scope: spawn grants for child units, environments per unit (step 5); a definition
  naming one is refused.
- **Reach by place name** (step 3, L1a; design rulings 2026-11-22). A definition names places, never
  paths, so it is one data file on any machine; `units.reach.resolve_reach(definition, run_id=,
  instance=)` resolves them per instance (`PLACES`): `run` (`runs/<run_id>/`), `runs` (every run's
  workspace: the runtime dir stays readable, ruling 2026-09-03; the worker keeps it for parity),
  `papers` (`papers_dir`), `toolkits` (every toolkit checkout of the run, source read, never run),
  `software` (`orchestration.yaml` `agent_fs_readonly`), `own` (the instance's folder, the only
  write place). A unit also reads its declared toolkits' checkouts without naming a place. Paths stay
  as configured (the jail binds each resolved and recreates the spelling). The jail binds what the
  `Reach` lists (step 3, L1b/L1c: each unit's opener, REPLs and shell server run over it,
  `graph.runtime.unit_reach`); this module decides no mount. The store a unit holds keys to and its
  role there are `reach.stores`, read by `graph.runtime.issue_unit_keys` (the store config's
  `roles: {producer: [patterns]}` is retired: an instance-name pattern cannot match a spawned
  instance's name).
- **Caps by reference** (C1 decision; C2 keeps the reference as the definition's form). A definition
  names the `orchestration.yaml` key; the value stays in `orchestration.yaml`, read by the same
  function production calls (`CAP_KEYS[key]()`: `roles._react_loop_cap`,
  `roles._librarian_react_loop_cap`, the latter keeping its fallback to `react_loop_cap`), looked up
  on `agents.roles` at each call. A number copied into the definition beside the config key would be
  a second source kept equal only by a check; a reference has one source.
- **Tool sets are tool names for now.** `TOOL_SETS` maps each set to the tool names it declares; a
  set groups in-process tools of one implementation (the librarian's `read_paper`, `web_fetch`,
  `text_search` are its own provider's, so they form `literature`). `execution: true` brings
  `EXECUTION_TOOLS` under the names the model is offered: the builtin shell server's `bash_exec` and
  `list_dir` (`mcp_builtin_bash_exec`, `mcp_builtin_list_dir`, run jailed) and the REPL's `list_env`,
  `use_env`. So the worker lists folders through its backend and names only `read_file` in-process,
  which is why `read_file` and `list_dir` are separate sets. `coding_pipeline: <toolkit>` brings
  `CODING_PIPELINE_TOOLS`; two sources declaring one tool name fail the load. The tools behind the
  names are today's providers, configured per turn from the definition (ruling Q2 (a), 2026-11-21);
  a unit's granted names are checked at each fresh turn's start (`Unit.check_granted`).
- **Validators, one call shape** (C2). Each name maps to a `Validator(function, call)`: `function`
  is today's object (its own signature) and `call(turn)` runs it on a `UnitTurn` (the turn's report
  workspace, the lead's cycle, the reviewer's lookup, budgets and render, `viewable`), reading the
  function through this module's names at call time. `Unit.validate` runs the definition's list in
  order and concatenates; `turn_end` runs it in place of the provider kind's
  (`guard.report.compose(validator=)`).

### Seat files (`units/seats.py`, step 3 L1g-b; CLAUDE.md §9.4, ruling 2026-11-22)
- **Definitions are templates; each seat runs from its own file**, `<DATA_DIR>/runs/<run_id>/seats/<instance>.yaml`
  (instances `reviewer`, `librarian_io`, `analyst_lead`, `analyst_worker_<n>`): its role's template
  (`config/units/`, never what a unit object held in an earlier run) with the launch's per-seat edits,
  validated by `UnitDefinition` and resolved like a definition (`resolve_problems`; the stem is the
  instance's, so the `name` = stem check is the template's only). An edit replaces a field whole (e.g.
  all of `caps`); `name` is not editable (a seat instantiates its definition).
- **Checked as the templates are** (`seat_definitions` → `_launch_problems`): an executing seat names
  exactly one toolkit (`toolkit_contract.unit_toolkit`, preflight `toolkit_grants`'s per-unit check;
  every declared toolkit's checkout is that item's); no seat's reach holds this repository or a toolkit
  an executing seat does not name (`units.reach`, each check taking the seats); each seat's model role
  names a runtime it can run on (`sandbox.coder.harness.check_unit_runtimes`); each seat's report is
  one its role class files (`report_problem`, `classes`); only a seat whose role drives a coding
  pipeline (`holders`: the analyst lead's) holds a `coding_pipeline` grant, and, when the run has
  executing seats, its target is a toolkit one of them runs (a tool it commits serves only the workers
  on that toolkit; with no worker unit, none can ask for a tool, so the pipeline is never offered).
- **When:** `graph.runtime.check_seat_topology`, in `run_research` before the preflight (a refusal
  spends nothing and is recorded, `unit.seat.refused`), writes nothing; `graph.runtime.wire_seat_files`,
  called by `wire_seats` (the one production function the run path and the oracle drivers share), writes
  the files (`seed`) before anything reads a seat's definition. A resume takes no edits (refused in every
  branch); one whose files exist reads them back (`read_seats`), one whose launch wrote none seeds them
  from the templates.
- **The run's seat record** (`record_path`: `<ledger_dir>/seats.json`, beside the checkpoint, out of
  every unit's reach, kept whether or not the run writes a ledger): each file's SHA-256 by instance,
  written by `seed`, read by a resume, which refuses a missing record, a seat with no recorded hash, or a
  file whose bytes differ. The ledger mirrors each hash (`unit.seat`: `instance`, `definition`, `path`,
  `sha256`, `how` = `seeded` | `read`). Only the runtime writes a seat's file.
- **Fresh turn:** `Unit.run_turn` reads the seat's file again first and verifies it against the hash
  the unit holds (`read_seat`), so a hand edit is refused there. That is all it does today: the writer
  (a runtime write during the run) and the re-wiring a changed file needs are step 5's. The folder is inside the `run`/`runs` places (read-only
  to units: navigation).
- **The coding pipeline's target** (kind B, ruling 2026-11-22): the lead seat's grant (`pipeline_target(
  definitions, holders)`; `RunSeats.pipeline`), bound for the run (`toolkit_contract.bind_pipeline`;
  another target while another run of the process holds the contract is refused) and read by the
  pipeline (`pipeline_toolkit()`); the check against another run's target runs at the topology check
  and before any file is written (`graph.runtime._check_target`, `toolkit_contract.check_pipeline`). The
  lead offers authoring only when its seat holds the grant (`authoring_possible`) and a worker on the
  target toolkit asks for a tool (`DebateToConverge._requested_on_target`); its turn names the target
  (a data line); a committed tool is noted on the tasks of the workers on the target only. A resume's branch heal reads the target from the
  lead's seat file against the record (`graph.runtime._resumed_pipeline`).

### The unit (`units/unit.py`, C2)

```
 graph node / debate / router            reviewer.review · librarian.research · worker.analyze · lead.run_cycle · seat.resume
   ▼
 role class (thin Unit subclass)         the turn's task (Unit.seed), report workspace, in-process source; reads the report back
   ▼
 Unit.run_turn(TurnTask)                 definition → caps (CAP_KEYS), free tools (Unit.free_tools), turn_end terminal,
   │                                     validator chain (Unit.validate); granted names checked (Unit.check_granted)
   ▼
 Unit._react → AgentRole._react_loop     report tools (guard.report) + quick channel (guard.channel) on harness.loop
```

- **No provider mutation.** A turn's source is built for that turn, with its fields as constructor
  arguments: `Unit.read_only_source(**turn)` (the reviewer, the lead) is the configured
  `ReadOnlyToolProvider`'s `for_turn` with the definition's sets (`papers` → `text_search`, `web`,
  `catalog`; never `open_paper`), minting under the unit's store and source;
  `Unit.execution_source(**turn)` (the worker) is a `SandboxToolProvider` over the unit's registry and
  sandbox; the librarian builds its own `LibrarianToolProvider` under `Unit.source`. A kept turn holds
  its own source and validator, so a resume reinstalls nothing.
- **The seat machinery** moved from `AgentRole` onto `Unit`: the quick channel (`_react`), the kept
  turn (`has_kept_turn`, `resume`, `_resume_kept`, `_kept_turn_rebuild`), one turn at a time, the
  wake (`_requeue_unread`), `ensure_run_control`, `_viewable_by_message`, `_history_seed`,
  `_task_figures`. `AgentRole` stays the bare loop host of the co-lead and the status monitor.
- **The execution backend** (`sandbox`, `registry`, `store_records`, `is_alive`) is a `Unit`
  attribute, set by the runtime on a unit with `execution: true`; a worker without one refuses its
  turn (ruling Q3, 2026-11-21).
- **Import plan.** `agents.roles` imports `units.unit` after `AgentRole` and `TurnOutcome` exist
  (`# noqa: E402`); `units.unit` reads those at the top and the rest of `agents`, `guard` and
  `units.definitions` inside its methods; `units.definitions` reads the cap readers lazily, so it no
  longer imports `agents.roles`. `tests/test_unit.py` imports each module of the cycle cold.

### The driver (`units/runtime.py`, step 3 DR3)

A unit's turns run on its driver, chosen by its model member's runtime (`RoleModelConfig.runtime`;
`Unit.driver`, built at wiring by `graph.runtime.bind_definition`, closed with the unit processes,
`UnitProcesses.shutdown`). `Unit._react` calls `driver.loop(...)` with the loop's own arguments where it
called `_react_loop`, so the channel, the kept turn, the wake and the turn's outcome stay the unit's.

```
 Unit.run_turn / Unit.resume ─► Unit._react ─► driver.loop(**loop kwargs)
   LoopDriver (auto_research)      = Unit._react_loop: our loop, the door in-process (DoorHook)
   SessionDriver (any other)       one runtime session per fresh turn, continued by its resumes;
                                   per turn: TurnState · tool_set · role_door (writes the lines) ·
                                   harness.driven.DrivenTurn over the session's events
```

- **Sessions.** A fresh turn closes any session an earlier turn kept and starts one from a
  `SessionSpec(unit, system, history, door, on_stop)`: the system prompt, the seed before the
  opening message, the session's `SessionDoor` and the driver's stop policy (`DrivenTurn.stop_decision`,
  for a runtime with a stop hook). The session is listed before it starts, so a cancel or a failure
  while it starts closes it, and stays listed until its `close` completed, so the run's shutdown
  retries a close cut short; `close()` closes every session whatever one close raised, then raises
  the first error. Closing the earlier session and starting this one run inside the turn's fault
  routing (`DrivenTurn.prepare`), so a session that fails to start is the unit's recorded
  `HarnessFault` (`harness_fault`, `no_report`, its parent told). A fresh turn's session is kept only when the turn filed; a resumed
  turn continues the kept session and opens on the text it was woken for. A resume rebuilds nothing
  from the ledger (`Driver.replays` is `False`: the session holds its conversation). A resume that
  finds its session closed ends at once, recorded (`<role>.resume.no_session`, level 3), the kept
  turn dropped and its texts left in the inbox for the seat's next turn.
- **The kept turn after an unfiled fresh turn** (DR3 review F1, every driver): a fresh turn that ends
  unfiled drops the kept turn, as one that raised does, so a text reaches the seat's next turn and
  never resumes a conversation the seat has moved past (our loop's old stale resume is gone; the
  oracle did not rely on it).
- **E13 pointers belong to their session.** A text handed back as a pointer is stamped with the id
  of the session that holds it (`InboxEntry.conversation`); when a session closes, every pointer
  into it, and every pointer not stamped yet (a turn that handed one back, then failed before its
  session was kept), becomes a full text again, so the next session receives it whole.
- **The session's door.** `SessionDoor.current` is what a transport takes (`guard.server.mcp_server`
  reads `tools`, `omit`, `call` of what it returns): bound to the open turn's `Door` and `DrivenTurn`, a
  call goes through the turn's door (its lines), takes the turn's grace countdown after the line (as
  our loop adds it), and is handed to the turn under the call id the door used
  (`DrivenTurn.door_result`); the result that answered the request's last call returns to the
  runtime only once the turn ran the caps check it made due (`DrivenTurn.result_held`), so a spent
  window ends the turn before the runtime samples again. The iteration on the door's lines is the
  turn's (the requests the budget counts), passed on every call. The guard's acceptance
  interrupts the runtime at once (`TurnState.on_accept = DrivenTurn.accepted_now`, ruling C6). For a
  runtime with `pre_tool_hook = False` (Codex) the accepted terminal call's result returns only once
  the turn has sent that interrupt (`DrivenTurn.interrupt_sent`, bounded by `INTERRUPT_TIMEOUT_S`).
- **Runtimes.** `RUNTIMES` maps a package name to `"module:attribute"` of a factory `(unit) ->
  harness.runtime.Runtime` (rows AC, AO add theirs); `driver_for` refuses an unregistered runtime
  and a unit granted the coding pipeline (its nested authoring loop edits its message list, step 6);
  the launch checks are `sandbox.coder.harness.check_coder_harness_supported` and `sandbox.coder.harness.check_unit_runtimes`.

### The claude-agent-sdk runtime (`units/runtimes/claude_agent_sdk.py`, step 3 row AC)

`ClaudeAgentRuntime(unit, *, transport=None)` is `RUNTIMES["claude-agent-sdk"]`: one session is one
`ClaudeSDKClient` whose CLI runs jailed over the unit's reach (`units.runtimes.agent_jail`, a launcher
script written to a runtime-owned folder outside the jail, `jail.launcher`, the member's pass-list
`agent_env_names`; an executing unit's in its default environment, `units.runtimes.agent_launcher`,
ruling (a) 2026-11-22), its prompt `SessionSpec.system` (with the runtime's tool-name note, ruling (b)),
the switches `SWITCHES`: its own compaction off (`DISABLE_COMPACT`), non-essential traffic off, the
non-streaming fallback off, the MCP result cap lifted (`MAX_MCP_OUTPUT_TOKENS`; the door's media and
volume limits bound a result); a member's `base_url` goes in as `ANTHROPIC_BASE_URL`. `transport`
replaces the CLI process for a test (`ClaudeSDKClient(transport=)`).

```
 DrivenTurn ──send/steer/interrupt──► ClaudeSDKClient ──stream-json──► CLI (jailed)
     ▲ next_event (Request · ToolResult · TextSampled · Stopped · Failed)      │
     └──── the reader maps the CLI's stream ◄─────────────────────────────────┘
 CLI ─ PreToolUse hook ─► waits until the call's Request was read ─► feeds call_ids ─► allow
                           (turn ending or over, or a stray: deny, every tool, no id fed)
 CLI ─ PostToolUse hook ─► a native result to the driver, held until SessionSpec.checked;
                           after our interrupt: continue:false (the result recorded, no request)
 CLI ─ mcp__guard__<tool> ─► SDK MCP server (guard.server.sdk_mcp_server) ─► SessionDoor ─► Door
 CLI ─ Stop hook ─► waits until the last Request was read ─► SessionSpec.on_stop ─► block | {}
```

- **Tools.** Our tools come only through the door, the SDK's in-process MCP server named `guard`; the
  CLI's own (ruling R6) are mapped from the unit's basic tools the door omits (`omit =
  basic_tools(definition)`, by its tool sets,
  `NATIVE`): `read_file` → `Read`, `Grep`; `list_dir`, `mcp_builtin_list_dir` → `Glob`; `web_search`
  → `WebSearch`; `web_fetch` → `WebFetch`; `mcp_builtin_bash_exec` → `Bash`. `tools=[...]` is the only
  limiter ([F12]); no `Edit`/`Write` (no unit holds an edit tool), no subagent, no other built-in.
  `permission_mode="bypassPermissions"`: the jail is the wall.
- **Requests.** With the partial stream events on, the CLI's `message_start`…`message_stop` frame
  one model request; its per-block assistant messages are gathered and emitted as one `Request`
  (calls under the door's names, `mcp__guard__` stripped; the stop from `message_delta`; usage). A
  whole assistant message carrying its stop with no stream open closes its request too.
- **Call order.** The CLI runs a call as soon as its block is out (measured, scratch AC/probe); its
  `PreToolUse` hook, which the CLI awaits, holds every call until the driver has read the
  `Request` holding it (`_settled`: the event queue empty, the driver waiting on `next_event`),
  then answers the door's resolver (`call_ids`, the CLI's `tool_use_id`, identical calls FIFO). Once
  the turn is ending or over (our interrupt, its result) every call is denied, ours and the CLI's own
  alike, and no id reaches the door (stateless review AC, fix 1). The CLI streams a call's result only
  after its `PostToolUse` hook answered (measured): a result of the CLI's own tool goes to the driver
  from that hook (`ToolResult`, text from `tool_response`) and is held until `SessionSpec.checked`
  (the driver read it and ran its caps check); the CLI's answer to a `mcp__guard__` call no door saw
  (an unknown name, a denial) is a `ToolResult` too, so the request's last result is in.
- **Interrupt.** With a door call in flight (the accepted `turn_end`'s included), `interrupt()` waits
  for it: its `PostToolUse` hook answers `continue: false`, so the CLI records the call's own result and
  ends `success` with no further request (an interrupt instead records it as rejected, and a resumed
  model reads its filing refused: `logs/dev/ac/probe_fix2_{a,b}.log`); after
  `INTERRUPT_FALLBACK_S` (15 s: half the driver's own wait, so the CLI is interrupted before the driver gives up) the CLI is interrupted. With none, the CLI is interrupted at once.
- **Texts.** `send` opens an SDK turn (a fresh session's first `send` carries `SessionSpec.history`
  rendered as text before the opening, and its figures through the sanitiser, `mcp_content`);
  `steer` writes a user message the CLI attaches at its next tool-result boundary. With
  `--replay-user-messages` the CLI echoes each user message as it takes it: a steer's echo is its
  `TextSampled`. A steer the CLI had not taken when the SDK turn ended starts a CLI turn of its own
  after the result (measured); the first echo of a CLI turn decides its owner: an opening of ours,
  or a steer, which makes it a **stray**, interrupted at once with its events dropped and its calls
  denied (an opening the stray took in is sent again once it ended, unless our turn was interrupted
  meanwhile: then that turn ends `Stopped(interrupted=True)`). The `init` never resets the owner (the
  CLI may echo the opening first). A steer never echoed by our turn's result leaves the queue and is
  handed back in full (`keeps_unsampled = False`); a stray's echo of it marks the stray.
- **Stops and ends.** `stop_hook = True`: the Stop hook asks `SessionSpec.on_stop` once the last
  request was read; a nudge blocks the stop (`{"decision": "block"}`) and the SDK turn goes on. A
  `ResultMessage` is `Stopped` (`interrupted` after our interrupt, `error_during_execution` or a
  `success` our `PostToolUse` ended), an error
  result `Failed` (`ClaudeTurnError`; the member's provider named when the API answered with a status,
  so a 401 is the unit's account-wide `ModelCallFailed`; else the unit's `HarnessFault`); the stream
  ending inside a session is `Failed`.
- **Cost.** Each `ResultMessage`'s cumulative `total_cost_usd` goes to the run's meter as a delta
  (`record_session_total`, one key per session process).
- **Compaction (row CX).** The CLI's own is off; ours (`units.runtime.session_context`) takes its
  sections from `fork(instruction, schema)`: a CLI process of its own on the session's options with
  `resume=<session_id>` (from `init`) and `fork_session` (the session itself untouched; the CLI reads
  its transcript `<home>/.claude/projects/<cwd slug>/<session_id>.jsonl`), `tools=[]`, no MCP server,
  no hook, `output_format` the schema's JSON schema; the answer is the result's `structured_output`
  (`None` when it holds none, so the compaction asks once more; the provider's error, a broken stream
  or `FORK_TIMEOUT_S` raise), its cost under a key of its own. Measured live
  (`logs/dev/cx/fork_cache_probe.md`, 2026-11-22): the fork reads none of the session's cache with
  `tools=[]` or with the session's tools kept and denied (the CLI's `StructuredOutput` tool changes
  the tools block either way), and the API takes the history's `tool_use` for undeclared tools. `reseed(history)` ends the CLI process and starts a new one on the
  same options, `history` going in before the next `send`'s text as a new session's does (the same
  seeding path); the cost key is new (a new process's cumulative figure). `transport` may be a
  factory `(options) -> transport`, called for each process (tests).

### What the SDK runtimes share (`units/runtimes/__init__.py`, step 3 rows AC, AO)

- `BASIC_TOOLS`: our tool names a runtime's own basic tools replace (ruling R6): `read_file`,
  `list_dir`, `web_search`, `web_fetch`, `mcp_builtin_bash_exec`, `mcp_builtin_list_dir` (read from
  `TOOL_SETS` and `EXECUTION_TOOLS`). Each runtime's `omit`; the door omits those the unit holds through its basic sets (`basic_tools`).
- `agent_jail(unit, *, label) -> AgentJail(policy, home, cwd)`: the runtime process's jail,
  `jail.unit_policy(kind="agent")` over the unit's reach (`graph.runtime.unit_reach`, which makes the
  runtime-owned folders first: its `read` and `write` read, its `write` writable, its declared
  toolkits read-only on top), its unit's `/tmp` (`graph.runtime.unit_tmp`, shared with its REPL and
  shell), a home of its own on local disk (`jail.private_tmp("agent-home", <its run folder>)`, seen
  at `/home/ar`), network on. `cwd` (a path inside the jail): its own folder when it writes one, else
  its home. The run is `unit.monitor.run_id`, the instance `unit.agent_key`; outside a run it raises.

### The openai-codex runtime (`units/runtimes/openai_codex.py`, step 3 row AO)

`CodexRuntime(unit)` is `RUNTIMES["openai-codex"]`: one session is one Codex app-server process
(`openai_codex.CodexClient`, JSON-RPC over stdio) and one thread, non-ephemeral (row CX forks and
reads it), its prompt `SessionSpec.system` (`baseInstructions`, replacing Codex's; with ruling (b)'s
`prompts/runtime_openai-codex.md` note on Codex's tool names after the conventions), the conversation
before the opening injected as Responses items (`thread/inject_items`, `history_items`), its figures
and documents sent with the next opening message through the sanitiser (`_media`).

```
 DrivenTurn ──send/steer/interrupt──► CodexClient ──JSON-RPC──► codex app-server (jailed)
     ▲ next_event (Request · ToolResult · TextSampled · Stopped · Failed)        │ notifications
     └──── the pump maps each turn's notifications ◄──────────────────────────────┘
 app-server ─ MCP (Streamable HTTP, bearer AR_DOOR_TOKEN) ─► DoorHttpServer ─► _Gate ─► SessionDoor ─► Door
 _Gate: waits for the call's item/started and for the driver to have read the Request holding it
        (emitted at rawResponse/completed), then calls the door under the item id (the model's call id)
```

- **Process.** `agent_jail(unit, label="codex")`; `agent_launcher` (ruling (a): an executing unit's
  app-server, and so its `exec_command`, runs in the unit's default environment, its REPL's) keeps the member's pass-list
  (`agent_env_names`, with `CODEX_HOME`, `AR_DOOR_TOKEN` and the member's key variable, the pool's
  live key copied into it). The jail is the wall for files; Codex's own sandbox only takes the network
  from the shell's commands (LV2 ruling 4): no thread `sandbox` mode, the session's
  `default_permissions` profile `PERMISSION_PROFILE` writing everywhere (`":root" = "write"`) with
  `network.enabled = false`, which Codex enforces with its seccomp filter alone, no nested bwrap
  (codex-rs `linux-sandbox/src/linux_run_main.rs`: full disk write and no managed proxy); approvals
  `never`, so a command asking for escalated permissions is refused. The app-server's own traffic
  (the model, the door, the hosted web search) is untouched. The launcher is written outside the jail (`jail.private_tmp("agent-launch",
  ...)`); `close` removes it and the session's home (its `CODEX_HOME` inside), so no session starts on
  what an earlier one wrote there (a `config.toml`, hooks). Login with the API key, held in memory
  (`cli_auth_credentials_store="ephemeral"`: no `auth.json`); the shell's environment excludes the
  door's token and the key (`shell_environment_policy`, the shell snapshot off: it replayed the
  process's environment past the policy); start, sign-in and the first thread are bounded by
  `START_TIMEOUT_S` (120 s). A member's `base_url` is `openai_base_url` for
  `openai` (a built-in provider id cannot be redeclared) and a provider block for any other vendor.
- **Settings** (`CONFIG`, process `--config` overrides; an unknown key is ignored silently, so the
  tests read each one's effect off the request body, the shell's environment and the session's
  home): goals, sub-agents, image generation, image viewing, the shell snapshot, plugins and apps (a
  marketplace synced over the network at start), the plan tool, `request_user_input`, bundled skills
  and the environment-context message off; since 0.171 also the sleep tool, `instant_interrupt` (a
  steer pre-empting the response in flight) and `unbounded_connection_retries` (a turn kept alive
  until a lost connection recovers), each on by default there; the hosted web
  search live; Codex's own compaction deferred (`model_auto_compact_token_limit`, it still fires near
  90% of the window, spike P2.5: row CX fires ours below it); `model_reasoning_effort` from the
  member's `parameters.reasoning.effort`. The member's model's bundled catalog entry is rewritten
  (`catalog`, `CATALOG_FIELDS`: direct tools, no tool-search hop for the door's tools, no
  `apply_patch`, no catalog-driven experimental tool such as `clock` or the asynchronous message
  tools) and passed as `model_catalog_json`; a model Codex bundles no entry for gets none. Parallel
  calls are on since 0.148 (`parallel_tool_calls` is sent `true` unless the model uses Responses
  Lite, `use_responses_lite`, which only bundled OpenAI models carry and `CATALOG_FIELDS` turns off
  for direct tools; no setting turns them off for any other model).
- **Tools** (R6). Codex keeps its shell as it ships it (unified exec, ruling S2: `exec_command`, a
  command still running past its wait going on as a background session, and `write_stdin` to such a
  session; a user setting cannot turn it off since 0.171) and the hosted web search; no edit (ruling: no unit holds an
  edit tool). The three MCP resource tools (`list_mcp_resources`, `list_mcp_resource_templates`,
  `read_mcp_resource`) no setting removes: their calls are `mcpToolCall` items of the server `codex`,
  logged as `codex.<tool>`. Every such call is a log and counted: a `Request` names each
  (`commandExecution` for `exec_command`, `write_stdin`, `webSearch`, `codex.<tool>`), and its
  `ToolResult` is the output Codex recorded for the model (its `function_call_output`; a hosted web
  search's, which has none, its item's completion). A shell call whose output says the command goes on
  in the background (`BACKGROUND`) is a background session: its `commandExecution` item completing
  later is a `ToolResult` of its own, `<call id>:completed` (`COMPLETED_SUFFIX`: the whole output and
  the exit code). Background commands are ended (`thread/backgroundTerminals/clean`) at an interrupt,
  a reseed (the old thread's) and the close (bounded by `CLEAN_TIMEOUT_S`);
  `definitions` (`NATIVE_DEFINITIONS`) records them on each `model_turn`. Our tools are the door, `DoorHttpServer` named `guard`, minus the unit's basic tools (`basic_tools(definition)`; the gate's `omit` is the turn's door's omit only, so the librarian keeps its literature `web_fetch`); its
  `tool_timeout_sec` is `door_timeout_s(unit)`: the longest toolkit call ceiling, the sandbox default
  or the longest `wait_for_reply`, plus `MEDIA_MARGIN_S` (600 s) for the result's media step.
- **Requests.** One model response is one `Request`, holding every call it made. The thread starts
  with raw events on (`experimentalRawEvents`, the SDK's `experimentalApi` default): each output
  item of the response (`rawResponseItem/completed`: assistant text, `function_call`,
  `web_search_call`) adds its text or call (`_raw_call`: the door's under their bare names, the
  shell as `commandExecution`, the resource tools as `codex.<tool>`, the web search as `webSearch`),
  and the response's end (`rawResponse/completed`, with that response's usage) emits the `Request`.
  That end comes before the response's calls drain, while `thread/tokenUsage/updated` comes only
  after they ran and a call's item may start on either side of it (measured on 0.171), so neither
  frames a request. A runtime call's result that completes before its `Request` is out waits for it.
  The usage update books the cost and reports the window. A call's output item
  (`function_call_output`) is the runtime call's result and marks the call recorded. A door call
  whose item started with no end of its response within `RESPONSE_GRACE_S` (5 s; a provider stream
  that dropped after the call: Codex sends no end for that attempt and runs the call before it
  retries) frames the request at the call (`_frame_late`, no usage, recorded
  `<role>.session.request_framed_at_call`), so the call runs and is counted at once.
- **The gate.** A door call is matched to a started call of the Codex turn in flight only (a call
  started and never sent is dropped at the turn's end, never a later turn's twin), and is answered
  as not run when that turn ends or the session closes first.
- **Steers.** `steer` is `turn/steer` (refused once the turn ended: `None`). Codex records a steer as a
  `userMessage` item just before the request that reads it: the first sign of a request after it
  (a reasoning, agent message or call item, or a usage update) emits its `TextSampled`. One recorded
  after the turn's last request is never sampled but stays in the thread (E13, spike P3); one taken
  but not recorded when the turn is interrupted is dropped (measured 2026-11-22). `keeps_unsampled`
  is therefore a property: `True` until a Codex turn of the session ended with such a dropped steer,
  `False` from then on (the driver hands the text back in full).
- **The accepted `turn_end`.** `pre_tool_hook = False`: nothing runs before Codex starts a call, so
  `SessionDoor.call` holds the accepted terminal call's result until the turn has sent its interrupt
  (`DrivenTurn.interrupt_sent`, bounded by `INTERRUPT_TIMEOUT_S`): a call the model put after
  `turn_end` in the same response never starts (it raced the interrupt before; review LV2 item 4).
- **Stops and ends.** `stop_hook = False`: Codex's hooks are trusted command hooks, so the driver's
  stop policy continues by a new Codex turn on the thread. `turn/completed` is `Stopped`
  (`interrupted` after our interrupt; the session also asks Codex to end any background shell,
  `thread/backgroundTerminals/clean`, and a failure there is recorded as
  `<role>.session.terminals_not_cleaned` while the turn still stops) or, `failed`, `Failed`: `CodexTurnFailed(message,
  status_code)`, the member's provider named when the provider answered (`turn_failure`: a status from
  the error kind, its `httpStatusCode` or `unexpected status NNN`, or the provider's JSON error body;
  Codex forwards no status for a 400), else the unit's `HarnessFault`. The notification stream
  ending or raising inside a turn is `Failed` with no provider.
- **Cost.** Each usage update's `last` token counts are priced on the run's meter under the unit's
  model role (`record_call`), as a chat call is.
- **Compaction (row CX).** Ours runs in Codex's own order (LV2 ruling 2): the driver hands back the
  counted request's held results (`harness.driven.DrivenTurn._compact`), `settle(call_ids)` waits
  until Codex recorded each output of the calls that record one (its function calls, the door's
  included; a hosted web search records none) (`SETTLE_TIMEOUT_S`, a give-up recorded as
  `<role>.session.outputs_not_recorded`), then the interrupt, so the fork reads the real results, never
  an interrupt's "aborted"; a request Codex starts meanwhile counts for nothing (`compaction_dropped`).
  The fork's requests are priced from their usage updates as the session's are (LV2 ruling 3).
  Codex's own cannot be switched off: `compacts_at` is
  `OWN_COMPACTION_SHARE` (0.9) of the window Codex last reported (`modelContextWindow`), where ours
  (`units.runtime.session_context`) ends the unit's window, so our forced trigger fires below it.
  `fork(instruction, schema)` forks the non-ephemeral thread (`thread/fork`, ephemeral; the thread
  untouched) and runs one turn there with the schema as its strict `outputSchema`; the answer is its
  last agent message, parsed (`None` when it does not parse: asked once more). The fork runs no tool
  of ours: the door answers its calls `NOT_RUN_IN_FORK` (`_Gate`) and the turn goes on; a call of
  Codex's own (its shell) starts before Codex says so, so it ends the fork turn at once (its
  background commands cleaned) as no answer; a failed turn or `FORK_TIMEOUT_S` raises.
  `contextCompaction` items count on `own_compactions` (the driver records each and runs ours).
  `reseed(history)` starts a new thread on the start's parameters with `history` injected
  (`_seed_thread`, the path a new session's history takes), first ending an old turn still running
  (one that did not stop for the compaction in time: interrupted, its background commands cleaned).
  A `Request` carries its response's own usage, so no `Usage` event follows it.

## Interfaces / Contracts
- `load_definitions(directory=None) -> dict[str, UnitDefinition]`: every `*.yaml` in `directory`
  (default `units_dir()`), keyed by name. Raises `DefinitionError` for an empty folder or any file
  that fails; the message starts with the file's path and names each failing field
  (`validators: unknown name 'x' (known: …)`, `reach: Extra inputs are not permitted`,
  `caps: Field required`). The declared toolkits are the bound toolkit contract's
  (`toolkit_contract.toolkits()`, C3), read once, only when a definition names a toolkit.
- `load_definition(path) -> UnitDefinition`: one file at any path, same checks (its `name` is its
  stem); a seat's own file is read by `units.seats.read_seat` (its stem is the instance's name).
- Reach checks at load: an unknown place (`reach.read: unknown place 'x' (known: …)`), a read-only
  place under `write` or `own` under `read`, a place named twice, a store no `stores:` entry declares
  (checked only when the configuration declares stores: a run without stores issues no keys), more
  than one store, a role other than `reader`/`producer`, and a store on a definition with neither
  `execution` nor the `catalog` tool set (its keys would reach nothing: only a unit's REPLs and the
  lead's catalog query use them, so a named store is never silently ignored).
- `resolve_reach(definition, *, run_id, instance) -> Reach(read, write, stores)` (`units.reach`):
  the instance's folders, each once, in place order, then its own toolkits' checkouts; `stores` as
  `(store, role)` pairs, as the definition holds them (hashable).
- `RUNTIME_PLACES` (`run`, `runs`, `papers`, `own`) and `make_runtime_roots(definition, *, run_id,
  instance)` (`units.reach`): the reach folders the runtime owns, made before a unit's processes start
  (`graph.runtime.unit_reach`), since a jail binds a root only if it exists when the process starts.
  The others (`toolkits`, `software`) are not the runtime's: each must exist at launch (the preflight
  checks the toolkits); one made later stays unbound in a process already running.
- `check_reach_excludes_other_toolkits()`: the launch preflight item `reach_excludes_other_toolkits`
  (after `reach_excludes_repo`): no folder an executing unit reads (its reach resolved for a stand-in
  run) is or holds a declared toolkit's checkout the unit does not name. Residual: the `runs` place
  holds the coding pipeline's authoring worktrees (`<run>/authoring`), which a worker reading `runs`
  can read.
- `check_reach_excludes_repo(definitions=None)` (and `check_reach_excludes_other_toolkits(definitions=None)`; `definitions` by name or instance, default the templates; the seats' check passes the seats): the launch preflight item `reach_excludes_repo` (after
  `unit_definitions`): every definition resolved for a stand-in run, and every folder a place may
  resolve to (`standing_roots()`, which the jails outside any unit bind); a folder that is, holds or
  lies inside this repository (`repo_root()`) fails the launch naming the definition (or `place
  <name>`) and the folder. It replaced the in-process refusal of governance file names (`PathGuard`,
  retired at L1d): this repository's code and governance files are absent from every jail, the
  units' openers included, by construction.
- `STANDING_PLACES` (`runs`, `papers`, `toolkits`, `software`) and `standing_roots(places=STANDING_PLACES)
  -> list[(place, folder)]` (`units.reach`): the folders a place resolves to for any run and instance
  (`runs` holds every `run` and `own`): what `check_reach_excludes_repo` checks beside the definitions,
  `store.health` keeps the store's folders away from, and `sandbox.jail.configured_roots` mirrors for
  a process outside any unit.
- `check_unit_definitions()`: the launch preflight item `unit_definitions` (after the toolkit
  contract): `load_definitions()` and a definition for each graph role, else `DefinitionError`.
  Each seat's wiring seam (`graph.runtime.bind_definition`, called by every `attach_*`) loads its
  definition too, so a bad definition fails at launch, never at a seat's first turn.
- `units.seats`: `seats_dir(run_id) -> Path`; `record_path(run_id) -> Path`; `seat_definitions(templates,
  edits=None, *, holders=frozenset(), classes=None) -> {instance: UnitDefinition}` (raises `SeatError`: an unknown
  seat, an unknown or `name` field, a value that does not validate or resolve, and what the templates'
  launch checks refuse, each naming the seat and the field); `seed(run_id, definitions) -> {instance:
  Seat}` (writes each file, replaced whole, then the record); `read_seats(run_id, instances) ->
  {instance: Seat}` (against the record); `read_seat(path, *, sha256=None) -> Seat` (refuses a changed
  file when `sha256` is given); `pipeline_target(definitions, holders) -> str | None`.
- `resolve_problems(definition, toolkit_names=None) -> list[str]`: every name of a definition that
  does not resolve (the loader's checks without the stem check), the seat files' check.
- `definition_json_schema() -> dict`: `UnitDefinition.model_json_schema()` (`additionalProperties:
  false`, every field required but `source`). Name membership is the loader's, not the schema's.
- Invariants: a definition's `name` equals its file stem; `reach.write` holds only `own`; `toolkits` non-empty requires
  `execution: true` (§9.6: a toolkit's tools run in the unit's backend); `validators` holds at least
  one name.
- `Unit` (`units/unit.py`), subclassed by `agents.roles.{ReviewerAgent, LibrarianIOAgent,
  AnalystWorkerAgent, AnalystLeadAgent}`:
  - `definition_name` (class attribute; the file stem), `definition` (loaded at first use from
    `units_dir()`, or set by the caller), `source` (the definition's `source`, else the instance's
    `agent_key`, else its role);
  - what the unit runs on comes from its definition (C3): with no `model` given, the members of the
    definition's `model` role (`_model_role`); with no `prompt`, its `prompt` file after the
    conventions (`_default_prompt`, `load_prompt(UNIT_PROMPTS[prompt])`); `report_kind` =
    `REPORTS[definition.report]`, whose class, fields and statuses every report workspace takes;
  - `run_turn(TurnTask) -> TurnEnd` — one fresh turn; raises `RuntimeError` before any model call
    when the source declares a tool the definition does not grant; the budget's honest failure
    (`ReactBudgetExhausted`) and contained failures (`UnitTurnFailed`) propagate as from the loop;
  - `seed(history, payload) -> list`, `read_only_source(**turn)`, `execution_source(**turn)`,
    `free_tools() -> frozenset[str]`, `validate(UnitTurn) -> list[str]`,
    `granted_tools(source) -> frozenset[str]` (a registry's tools but another declared toolkit's, by
    `toolkit_contract.owner`: the named toolkits', its MCP tools and a name no declared toolkit owns,
    which grounds nothing), `check_granted(source)`;
  - the seat machinery listed under Architecture.
- `units.runtime`: `RUNTIMES`, `OWN_RUNTIME` (`auto_research`), `runtime_name(unit)`,
  `runtime_factory(name)`, `driver_for(unit) -> Driver`; `Driver` (Protocol: `replays`, `async
  loop(**loop_kwargs) -> (messages, figures, documents)`, `async close()`); `LoopDriver(unit)`;
  `SessionDriver(unit, factory)`; `SessionSpec(unit, system, history, door, on_stop, checked)`; `SessionDoor`
  (`bind(door, driven)`, `unbind()`, `current()`, `tools`, `omit`, `list_tools()`, `async call(name,
  arguments, call_id=None) -> (call_id, outcome)`, `Door.call`'s shape; the iteration is always the
  turn's, never a resolver's; while the turn is `compacting` a call is answered `COMPACTING`, runs
  nothing and is recorded (`COMPACTING_EVENT`, `compaction_refused`); a result's papers are parsed
  before it reaches the turn and its hold (the transport's media step then reads the parse cache); each result carries its receipt into the shadow transcript). `session_context(unit,
  runtime) -> ContextHost` (row CX: `agents.compaction.context_host` with the runtime's fork and a
  window ending at the runtime's `compacts_at`), passed to each `DrivenTurn` as `context`. On `Unit`:
  `driver` (property, settable). Each turn `SessionDriver.loop`
  sets the turn's door `call_ids = runtime.call_ids` (when the runtime has one) and `omit =
  runtime.omit` (rows AC, AO).
- `units.runtimes.claude_agent_sdk`: `ClaudeAgentRuntime(unit, *, transport=None)` (`harness.runtime.
  Runtime`: `name="claude-agent-sdk"`, `stop_hook=True`, `keeps_unsampled=True`, `omit`, `requests`,
  `session_id`; `start(spec)`, `send(message)`, `steer(text) -> token | None`, `interrupt()`,
  `next_event()`, `close()`; `call_ids(name, arguments) -> (call_id, None) | awaitable`;
  `fork(instruction, schema) -> dict`, `reseed(history)`; `transport` a transport or a factory
  `(options) -> transport`); `ClaudeTurnError(text, status_code)`;
  `NATIVE` (our basic tool → the CLI's tools), `SERVER` (`"guard"`), `PREFIX` (`"mcp__guard__"`),
  `SWITCHES` (the CLI's environment switches), `HOOK_TIMEOUT_S`, `TURN_OVER` (a denied call's answer),
  `STOP_REASON`, `INTERRUPT_FALLBACK_S`; on the runtime also `definitions` (its own tools as offered,
  recorded on `model_turn` by `harness.driven`). `units.runtimes.agent_launcher(unit, member, binary,
  policy, folder, env, *, name="agent-jailed") -> (launcher, env)`: ruling (a), the SDK process in an
  executing unit's default environment (its REPL's and shell's `Environment`; a pipeline one sourced
  inside the jail through `envs.in_environment`, a human one sourced clean here), the member's
  pass-list kept; a unit that does not execute gets the plain `jail.launcher`.
- `units.runtimes`: `BASIC_TOOLS` (frozenset), `BASIC_SETS` (`("read_file", "list_dir", "web")`, the tool sets
  a runtime's own tools replace), `basic_tools(definition) -> frozenset[str]` (the tools of the definition's
  basic sets, plus `bash_exec` and `list_dir` when it executes: the omit set of its door),
  `note_tools(definition) -> frozenset[str]` (`basic_tools` plus `use_env` when it executes: what its runtime
  note is rendered for), `AgentJail(policy, home, cwd)` (frozen), `agent_jail(unit, *, label) -> AgentJail`,
  `agent_launcher(unit, member, binary, policy, folder, env, *, name="agent-jailed") -> (launcher, env)`.
- `units.runtimes.openai_codex`: `CodexRuntime(unit)` (`harness.runtime.Runtime`: `name="openai-codex"`,
  `stop_hook=False`, `keeps_unsampled` (property), `omit`, `requests`; `start(spec)`,
  `send(message)`, `steer(text) -> token | None`, `interrupt()`, `next_event()`, `close()`;
  `fork(instruction, schema) -> dict`, `reseed(history)`, `compacts_at` (property); no `call_ids`);
  `OWN_COMPACTION_SHARE` (0.9), `NOT_RUN_IN_FORK`;
  `CodexTurnFailed(message, status_code=None)`; `turn_failure(error) -> (CodexTurnFailed, by_provider)`;
  `catalog(launcher, env, model, out) -> Path | None`; `door_timeout_s(unit) -> int`;
  `history_items(messages) -> list[dict]`; `CONFIG`, `CATALOG_FIELDS`, `SERVER` (`"guard"`),
  `MEDIA_MARGIN_S`, `START_TIMEOUT_S`, `NATIVE_DEFINITIONS` (the runtime's `definitions`),
  `UNCLEAN_EVENT`, `USER_INPUT_ANSWER`, `NOT_RUN`.
- `UnitTurn(report, cycle=None, lookup=None, budgets=None, render=None, viewable=None)` — what the
  validators read. `TurnTask(action, messages, base, source, checks, images=(), task_receipt=None,
  share_messages=False, turn_id=None)` — one fresh turn. `TurnEnd(filed, messages, figures,
  documents, outcome)` — how it ended (`filed`: an accepted `turn_end`, D4).

## Residuals (accepted)
- (DR3 review) A seat with no channel keeps its filed session though `Unit` keeps no turn for it: an
  idle process until the next fresh turn or the run's end.
- (DR3 review) A fresh turn is told apart from a resume by the action (`resume`) and the session
  dict's identity; a caller reusing a kept session dict for a fresh turn would continue that session.
- (DR3 review) An unfiled resumed turn keeps its session (the kept turn stands) but hands an unread
  steer the runtime keeps back as full text, which then repeats in the runtime's history.
- (DR3 review) `history_base` on a session resume records `count` from the shadow transcript, which
  a ledger rebuild may not reproduce (the session never rebuilds from it).
- (DR3 review) The launch check keys definitions by model role, so two definitions sharing one role
  would hide one (each role is distinct today).
- (DR3 re-review) A `no_session` resume tells a seat sender "X ended its resumed turn" (the router's
  `channel.resume.end`) and a human sender nothing; the text then waits for a next turn the seat may
  never get. Reachable only after a teardown close or a stopped fresh turn.
- (DR3 re-review) After an unfiled fresh turn the router tells a sender the seat "has not started
  its turn yet" (`router.state`); the wording is wrong, and the text waits for a next turn (a worker
  in the debate's last round has none).
- (DR3 re-review) Requeued texts are appended after texts that arrived meanwhile and were never
  drained (`add_steer` appends): an order inversion that predates the driver (D5, both drivers).
- (DR3 re-review) A failed resume closes its session and drops the kept turn (`RoleEnd`); a text it
  had already steered in is lost with the session, though the sender is told the resume failed. Our
  loop behaves the same way.
- A validator name listed twice in one definition is accepted and would run twice.
- Only `*.yaml` files are read; a `*.yml` definition is ignored.
- Configuration faults outside the definition (`models.yaml` missing a required role, an invalid
  `toolkits:` block) raise their own errors, not `DefinitionError`.
- `check_granted` covers only the turn's in-process source; the report and channel tools are composed
  beside it and are granted to every unit.
- A tool no declared toolkit owns is still granted (`toolkit_contract.owner` is None; only fakes have one).
- A validator is not matched to its report kind at load (e.g. `lead_turn_problems` beside
  `worker_report`).
- The resolved reach binds each unit's processes (L1c: opener, REPLs, shell) and, through its opener,
  every in-process read for it (L1d); its `read` is what the reviewer's and the lead's read tools name
  (`graph.runtime._reach_read`). `tests/test_unit_reach.py` pins the resolved reach to fixed paths.
- A store named in `reach.stores` is checked at load only against a configuration that declares
  stores; one declaring none issues no keys at all.
- `read_only_source` mints under the unit's `receipts`, not the configured provider's; a lead wired
  without `receipts` mints nothing in its turn (`attach_lead_runtime` sets both to the run's store).
- Two spellings of `rev`/`lib` remain: the definition's `source`, and `REVIEWER_SOURCE` inside
  `reviewer_turn_problems` / `LIBRARIAN_SOURCE` as `LibrarianToolProvider`'s default. The units pass
  `Unit.source` wherever a role passed the constant; equality is pinned by
  `tests/test_unit_definitions.py`.
- A role files only its own report class (`Unit.report_models`: reviewer `ReviewerReport`,
  librarian `LiteratureReport`, worker and lead `AnalystReport`); a worker may file the lead's surface
  and back, the two kinds sharing one class.
- Two definitions declaring the same `source` are not refused; their units would mint into one handle
  namespace.
- `role` (the class attribute) still names the ledger's event prefix and team; it equals the
  definition's `model` and `name` for the four roles today.
- claude-agent-sdk (row AC): the CLI's `Bash` starts in the unit's default environment (ruling a);
  `use_env` switches only our REPL and shell; a native tool's image
  result reaches the ledger as text only; a fresh session's history (and a reseed's) goes in as text
  before the opening; the CLI prefixes one fixed line to the system prompt (spike P1); a unit
  without a write place starts the CLI in `/` inside the jail; member parameters other than `thinking`
  and `max_tokens` refuse the session's start.
- openai-codex (row AO): Codex's `exec_command` starts in the unit's default environment (ruling a);
  `use_env` switches only our REPL and shell; a model Codex bundles no catalog entry for (another vendor's endpoint) runs
  on Codex's defaults, where the door's tools may sit behind a tool-search hop (one more request with
  no call) (ruled residual); the request framing reads Codex's experimental raw events
  (`rawResponse/completed`, "internal-only" in its protocol), so a Codex release that drops them
  breaks the runtime loudly (no door call runs: each waits for a `Request`); a response streaming
  text for more than `RESPONSE_GRACE_S` after a door call's item started is framed in two requests;
  a compaction in Codex's order lets Codex start one more request after the outputs are recorded and
  before the interrupt (accepted trade-off of the "mimic Codex" ruling; measured: none reached the
  scripted provider, none was priced in the live cell's six compactions, 13 priced requests = 7 model
  turns + 6 forks; one interrupted mid-stream reports no usage and is not priced);
  a `Request` emitted at its call's start carries no usage (the usage update prices it on the meter;
  row CX's context bookkeeping reads usage); the MCP resource listers stay on the model's surface
  (logged); a provider reporting no usage leaves request boundaries to the calls (text-only requests
  before a call join its `Request`); the app-server's own environment (and so `/proc` of it, same uid
  in the jail) still holds the door's token and the key; the per-steer `keeps_unsampled` contract is
  a residual (ruling); a fresh session's history goes in as Responses message items, a tool
  round as text; once a Codex turn dropped a steer, every unsampled steer of that session is handed
  back in full (a text already in the thread may reach the model twice); a compaction of Codex's own
  (near 90% of the window, before row CX) counts as one request with no call; `agent_jail`'s unit `/tmp`
  of a unit with no execution backend is not among the `/tmp`s `UnitProcesses` removes.

## Open items for later steps
- Step 6: the pipeline grant becomes holdable by any unit; its target then travels with the session
  (today it is run-bound: `toolkit_contract.bind_pipeline`, one pipeline per run).
- Step 5: the runtime's writes of a seat's file during the run (a parent's grant, the human's
  command), each validated as `seat_definitions` validates, its hash adopted on the unit, in the run's
  seat record and on the ledger; a write re-applies what the seat's wiring derived from the old file
  (model member, prompt, driver: `graph.runtime._run_on_seat` and `bind_definition`); and the fresh
  turn's re-read moves before the turn's tool source is built (today it runs after, harmless while
  nothing writes during a run).

## Rulings
- **Identity** (user, 2026-11-19, option A): the librarian's definition is `librarian_io`, matching its
  model role, prompt file and channel address. A unit's receipt source is the optional `source`
  field, by default the instance's name; the reviewer keeps `rev` and librarian_io `lib`. This
  replaces CLAUDE.md §9.4's "name = receipt source" with "source, by default the instance name".

## Dependencies
- Internal: `schemas.unit`, `schemas` (report classes), `sandbox.workspace` and `env` (reach places),
  `store.config` (declared store names), `sandbox.registry` (served tool names), `agents.react`, `agents.reviewer_tools`,
  `agents.librarian_tools`, `agents.paper_tools`, `agents.report_edit`, `agents.prompts`,
  `agents.roles` (cap readers), `config_paths`, `models.registry`, `toolkit_contract`.
- External: `pydantic>=2`, `PyYAML`; `claude-agent-sdk` (`units.runtimes.claude_agent_sdk`); `openai-codex` (its `CodexClient` and bundled app-server; `units.runtimes.openai_codex`).
- Used by: `agents.roles` (the four graph roles subclass `Unit`), `tests/test_unit_definitions.py`,
  `tests/test_unit.py`; the agent map (step 6b).

## Dictionary-level reference
- `UnitDefinition` / `UnitCaps` / `ReachSpec` — from `schemas.unit` (see `schemas/DOCS.md`).
- `units.reach`: `PLACES` (place name → resolver of one `ReachContext(run_id, instance)`),
  `WRITE_PLACES` (`{"own"}`), `reach_problems(spec) -> list[str]`, `Reach(read, write, stores)`
  (frozen; exported as `auto_research.units.Reach`, the class step 5 extends with network,
  environments and `narrowed()`), `resolve_reach(definition, *, run_id, instance)`, `repo_root()`,
  `check_reach_excludes_repo()`.
- `DefinitionError(ValueError)` — a definition file that does not load. `units.seats.SeatError(DefinitionError)`
  — a seat's configuration the launch refuses. `units.seats.Seat(instance, path, definition, sha256)`
  (frozen); `SEAT_EVENT = "unit.seat"`. On `Unit`: `seat` (its `Seat`, set by the run's wiring).
- `units_dir() -> Path` — `config_dir() / "units"`.
- `load_definition(path) -> UnitDefinition`; `load_definitions(directory=None) -> dict[str, UnitDefinition]`.
- `definition_json_schema() -> dict`.
- `ReportKind(model, fields, status_values)` — a report a unit files: its class, the `prose_fields`
  and `status` values the role hands its report workspace today. The edit tools build their blocks
  from these (`react.report_blocks`): an analyst report also gets its `figures` block
  (`cited_figures`), and the blocks follow the report document's order, not this tuple's.
- `REPORTS` — `reviewer_report` (`ReviewerReport`, `REVIEWER_REPORT_FIELDS`, no status),
  `literature_report` (`LiteratureReport`, the fields of `LIBRARIAN_BLOCKS`, `succeeded | failed`),
  `worker_report` (`AnalystReport`, `WORKER_REPORT_FIELDS`, `WORKER_STATUS_VALUES`), `lead_report`
  (`AnalystReport`, `LEAD_REPORT_FIELDS`, `LEAD_STATUS_VALUES`).
- `Validator(function, call)` — a named validator: today's function and its `call(UnitTurn)`.
- `VALIDATORS` — `reviewer_turn_problems`, `librarian_turn_problems`
  (`LibrarianToolProvider.turn_problems`), `worker_report_problems`, `lead_turn_problems`,
  `turn_brief_problems`, each a `Validator`.
- `TOOL_SETS` — `read_file` (`read_file`), `list_dir` (`list_dir`), `web` (`web_search`, `web_fetch`), `papers`
  (`text_search`, `read_paper`), `literature` (`search_literature`, `read_paper`, `web_fetch`,
  `text_search`), `catalog` (`catalog_query`).
- `EXECUTION_TOOLS` — `mcp_builtin_bash_exec`, `mcp_builtin_list_dir` (the registry's served names of
  `mcp.builtin.bash_exec` / `mcp.builtin.list_dir`), `list_env`, `use_env`.
- `CODING_PIPELINE_TOOLS` — `author_chain`, `submit_for_review`, `respond_to_review`.
- `CAP_KEYS` — `react_loop_cap` → `roles._react_loop_cap`, `librarian_react_loop_cap` →
  `roles._librarian_react_loop_cap`.
- `UNIT_PROMPTS` — a unit prompt file to its prompt role (`agents.prompts.UNIT_ROLES`).
- `definition_of(name) -> UnitDefinition` — one definition by name from `units_dir()` (`Unit.definition`,
  `graph.runtime.default_workers`).
- `check_unit_definitions()` — the preflight item (Interfaces).
- On `Unit`: `report_models` (class attribute: the report classes the role files) and
  `report_problem(definition) -> str | None` (a definition naming another report class; the
  `definition` setter raises it as `DefinitionError`).

## Changelog
Compacted 2026-11-21 (D1); detail in git history.
- 2026-11-19 — Phase 3 step 1 C1: package created; `UnitDefinition` (`schemas/unit.py`), the four
  definitions under `config/units/`, the name registries, caps by reference to their
  `orchestration.yaml` key, `load_definitions`, `definition_json_schema`; the worker's `list_dir`
  comes with `execution`. Identity ruling (user, option A): `librarian_io`, optional `source`.
- 2026-11-21 — C2: the unit (`units/unit.py`) and the four roles as thin subclasses (rulings Q1 (a),
  Q2 (a), Q3); `Validator(function, call)`; preflight `unit_definitions` and the wiring-time load
  (`graph.runtime.bind_definition`). C3: the definition's `model`, `prompt` and `report` are what the unit runs on;
  toolkit names from the bound contract; each role's report class checked at load and at launch
  (`report_models`, `report_problem`); `definition_of`.
- 2026-11-22 — Step 3 L1a: `reach` (`ReachSpec`: `read`, `write`, `stores`) on every definition with
  today's values; `units/reach.py` (`PLACES`, `resolve_reach`, `Reach`, preflight
  `reach_excludes_repo`); store roles move from the store config's name patterns into
  `reach.stores` (`graph.runtime.issue_unit_keys` takes `{instance: definition}`). Rulings (2026-11-22, main/user): worker keeps
  `runs`; `agent_fs_allow` retires, `agent_fs_readonly` is the `software` place; no `network` or
  `environments` field until step 5; per-seat files go to the run folder (L1g), so the loader keeps
  `load_definition(path)` for one file at a path.
- 2026-11-22 — L1a review: `reach.stores` held as `(store, role)` pairs (written and dumped as a
  mapping, JSON Schema an object) so definitions stay hashable; `Reach.stores` likewise; a store on a
  definition with neither `execution` nor `catalog` is refused; `reach_excludes_repo` also covers
  `agent_fs_allow` and `agent_fs_readonly`; parity tests pinned to fixed paths.
- 2026-11-22 — L1a item 3 (option b, main): `seat_definition` deleted; `wire_lead` reads the lead's own
  definition, and tests pass a real lead (`tests.seats.no_call_lead`).
- 2026-11-22 — Step 3 L1c: the resolved `Reach` is what each unit's processes bind (opener, REPLs, one
  shell server per executing unit; `graph.runtime.unit_reach`); no change in this package.
- 2026-11-22 — L1c review fixes: `RUNTIME_PLACES`, `make_runtime_roots` (additive).
- 2026-11-22 — Step 3 DR3: `units/runtime.py` (the driver: `LoopDriver`, `SessionDriver`,
  `SessionDoor`, `SessionSpec`, `RUNTIMES`, `driver_for`); `Unit.driver`; `Unit._react` runs
  `driver.loop`; `_resume_kept` rebuilds from the ledger only for a driver that replays;
  `_requeue_unread` carries `in_conversation`/`noted`. Our loop unchanged (oracle, B23, B1 parity).
- 2026-11-22 — Step 3 L1d: `standing_roots()`/`STANDING_PLACES` replace `_jail_roots` (no
  `agent_fs_allow`); `check_reach_excludes_repo` checks every standing place; `Unit.execution_source`
  hands the worker's provider its opener (`unit.opener`); the reach is what every in-process read
  answers (`PathGuard` retired).
- 2026-11-22 — DR3 review: an unfiled fresh turn drops the kept turn (every driver); a resume with
  no session ends recorded (`resume.no_session`); sessions listed before they start and until their
  close completes; E13 pointers stamped with their session and cleared at its close.
- 2026-11-22 — DR3 re-review: session start and the earlier session's close inside the turn's
  fault routing (`DrivenTurn.prepare`); unstamped pointers cleared at any close; `close()` closes
  every session whatever one raised; residuals added.
- 2026-11-22 — Step 3 L1g-b (rulings 2026-11-22: one config file per seat; kind B's target): `units/seats.py`
  (seat files seeded or read by `graph.runtime.wire_seat_files`, hashed on the ledger as `unit.seat`,
  a resume refusing a file changed outside the runtime); `Unit.seat` and a fresh turn's read of it;
  `resolve_problems` (the loader's name checks without the stem check); `coding_pipeline` is a
  toolkit name or null (the lead's `research_toolkit`), checked against the contract; the run's
  pipeline target is bound from the seats (`toolkit_contract.bind_pipeline`).
- 2026-11-22 — Step 3 row AC: `units/runtimes/claude_agent_sdk.py` (`ClaudeAgentRuntime`, registered as
  `RUNTIMES["claude-agent-sdk"]`): the CLI jailed over the unit's reach, the door as its in-process MCP
  server, PreToolUse-gated calls feeding the door's call ids, the Stop hook asking the driver's stop
  policy, requests framed by the partial stream events, steers sampled by their echo, stray CLI turns
  interrupted and dropped, cost per turn to the meter; `SessionDriver.loop` sets each turn's door
  `call_ids`/`omit` from its runtime. Tests: `tests/test_unit_runtime_claude.py` (real SDK client over a
  faked CLI transport).
- 2026-11-22 — Step 3 row AO: `units/runtimes/__init__.py` (`BASIC_TOOLS`, `agent_jail`, shared with AC)
  and `units/runtimes/openai_codex.py` (`CodexRuntime`, registered as `RUNTIMES["openai-codex"]`): the
  app-server jailed over the unit's reach, our prompt as `baseInstructions`, a rewritten catalog entry
  (direct tools, no tool-search hop, one call per request), the door as Streamable-HTTP MCP behind a
  gate that runs each call under its item id once the driver read its request, requests framed by the
  usage updates, steers sampled at the first sign of the next request, a steer dropped at an interrupt
  reported through `keeps_unsampled`, background shells cleaned after an interrupt, failed turns
  classified provider or runtime (`turn_failure`), cost per request to the meter. Tests:
  `tests/test_unit_runtime_codex.py` (real app-server, jailed, against a scripted Responses API; the
  E13 mapping on Codex's own notification shapes). Live: the worker blue cell
  (`test_live_blue_input_validator.py`, `AUTO_RESEARCH_HARNESS=openai-codex`) passed on the GPT member.
- 2026-11-22 — Step 3 L1g-a (review): `Unit.granted_tools` refuses another declared toolkit's tools;
  preflight `reach_excludes_other_toolkits` (`units.reach.check_reach_excludes_other_toolkits`).
- 2026-11-22 — OR: `SessionDoor.call` awaits `DrivenTurn.result_held()` before returning (no request
  past a spent window; `harness/DOCS.md`).
- 2026-11-22 — L1g-b review fixes: the topology checked before the preflight (`graph.runtime.check_seat_topology`,
  recorded `unit.seat.refused`); seats checked as the templates (`_launch_problems`: `unit_toolkit`, the
  reach checks and `check_unit_runtimes` over the seats); a pipeline grant only on the lead's seat, the
  lead authoring only with it; the run's seat record (`record_path`, beside the checkpoint) replaces the
  ledger as what a resume checks (`read_seats`; `recorded_hashes` and `written_pipeline` removed); seeds
  from the role's template; `pipeline_target(definitions, holders)`.
- 2026-11-22 — Row CX (our compaction for SDK units, ruling R2): `units.runtime.session_context`
  (the unit's context host with the runtime's fork and window) passed to each `DrivenTurn`;
  `SessionDoor.call` refuses while compacting (`COMPACTING`) and carries each result's receipt;
  claude-agent-sdk `fork` (a forked CLI process, structured output) and `reseed` (a new CLI process,
  `_connect`, `_transport_for`), openai-codex `fork` (an ephemeral forked thread, strict
  `outputSchema`), `reseed` (`_seed_thread`, shared with `start`), `compacts_at`; `transcript`
  removed from both. Tests: `tests/test_session_compaction.py`.
- 2026-11-22 — Row AC stateless review fixes: every call denied once the turn is ending (no id fed);
  a door call in flight ends the turn through its PostToolUse (`continue: false`, the result recorded,
  measured) instead of an interrupt; non-streaming fallback off and a whole message closes its request;
  MCP result cap lifted; never-echoed steers handed back in full (`keeps_unsampled = False`); no re-send
  after our interrupt; the owner never reset at `init`; native results from PostToolUse, held on
  `SessionSpec.checked`; an unknown door name answered; `base_url` passed; runtime `definitions`.
  Rulings (a) `units.runtimes.agent_launcher` (the SDK process in the unit's default environment) and
  (b) the runtime's tool-name note (`agents.prompts.load_prompt(..., runtime=)`,
  `prompts/runtime_<package>.md`, read when present; `Unit._default_prompt` passes the member's runtime).
- 2026-11-22 — Row AO review fixes: the interactive shell, `apply_patch` (ruling), `request_user_input`,
  plugins/apps and the shell snapshot off by settings (each verified in the request body, the shell's
  environment or the session's home); the MCP resource tools logged as `codex.<tool>`; the shell's
  environment without the door's token and the key, the key in memory only; start bounded; one
  `Request` per request; started calls scoped to their Codex turn and the gate's wait ending with it;
  an interrupt's failed cleanup recorded and the turn still stopped; the seeded history's media sent
  with the next opening (`_seed_thread`, CX's reseed included); `definitions` of Codex's own tools.
- 2026-11-22 — OR review fixes: `SessionSpec.checked(call_id)` (default: nothing to wait for), bound to
  `SessionDriver._checked` → `DrivenTurn.native_checked`: a runtime with a post-tool hook
  (claude-agent-sdk, row AC) awaits it before its own tool's result goes back to its model;
  openai-codex has no such hook (residual in `harness/DOCS.md`).
- 2026-11-22 — L1g joint re-review: seats checked for a report their role files (`classes`) and for a
  pipeline target an executing seat runs; the concurrent-target check before any file; the fresh-turn
  read described as the hash verification it is (writer and re-wiring are step 5's).
- 2026-11-22 — Row AO, rulings (a)/(b): the Codex app-server starts through `agent_launcher` (an
  executing unit's shell runs in its default environment: interpreter and activation, tested);
  `prompts/runtime_openai-codex.md` names Codex's real tools (`shell_command`, its web search, the
  `guard` server's names) and reaches a Codex unit's `baseInstructions` (tested).
- 2026-11-22 — Row CX review fixes: forks return `None` for no structured answer (asked once more),
  bounded by `FORK_TIMEOUT_S`; Codex's fork lets our refused calls answer and ends on its own shell
  call as no answer; `own_compactions` from `contextCompaction`; Codex `reseed` ends an old turn
  still running; the `COMPACTING` refusal recorded; the Claude fork's cache measured live.
- 2026-11-22 — Row CX joint SDK re-review: `SessionDoor.call` parses a result's papers before the
  turn and its hold see it; Codex emits `Usage` for a request emitted at its call's start and cleans
  an abandoned turn's shell commands in `reseed`.
- 2026-11-22 — Row AC, SDK re-review items 2, 4, 5, 7, 11: `units.runtimes.basic_tools(definition)`
  (the omit set from the definition's basic tool sets `BASIC_SETS` and its execution tools, never a bare
  name: the librarian keeps its literature `web_fetch`), met by `SessionDriver.loop` with each runtime's
  `omit`; `note_tools(definition)` (what its runtime note is rendered for, `use_env` for an executing
  unit); the Claude CLI's shell commands run through `CLAUDE_CODE_SHELL_PREFIX` (a session script that
  unsets the model's key variables; its scrub switch needs socat and turns bypassPermissions off:
  `logs/dev/ac/probe_scrub.log`, `probe_shell_prefix.log`); `INTERRUPT_FALLBACK_S` is half the driver's
  `INTERRUPT_TIMEOUT_S`, both from our interrupt.
- 2026-11-22 — docs review fixes (step 3): the Codex omit and shell environment, the toolkit grant of an unowned tool, `claude-agent-sdk` dependency, `units.runtimes` helpers, `seat_definitions(classes=)`, launch check, the 15 s fallback.
- 2026-11-22 — Upgrade (subagent up): Codex 0.147.0 → 0.171.0, claude-agent-sdk 0.2.99 → 0.2.187.
  Codex: one `Request` per model response, framed by the raw events (`rawResponseItem/completed`,
  `rawResponse/completed`; parallel calls are always on since 0.148, #38499); the shell is the
  one-shot `exec_command` (`shell_command` is gone), its `write_stdin` kept off by `REQUIREMENTS` in
  the jail's `/etc/codex` (only a managed requirement can, 0.171); `sleep_tool`, `instant_interrupt`,
  `unbounded_connection_retries` off; catalog `experimental_supported_tools` emptied,
  `supports_parallel_tool_calls` dropped; the base instructions now reach the provider as the first
  developer message (0.162, #51156); an ephemeral `thread/fork` (the compaction fork) passes
  `excludeTurns`, which 0.171 requires. `prompts/runtime_openai-codex.md` names `exec_command`.
  claude-agent-sdk: no runtime change; `tests/test_unit_runtime_claude.py`'s faked CLI now sends the
  MCP `initialize` handshake the real CLI sends (in-process servers run over mcp's own transport
  since 0.2.140, #1218).
- 2026-11-22 — Row AC, LV2 item 1: on claude-agent-sdk a paper is read natively: the door's
  `read_paper` mints its receipt as everywhere, and the CLI's MCP server (`_PaperDoor`) hands the CLI
  the PDF copied into the unit's `/tmp` (`/tmp/papers/<handle>.pdf`) with a note that `Read` pages
  through it, in place of the parse with crops (`PAPER_TOOL`; the agent holds `Read` when its door serves
  `read_paper`); the CLI reader's `max_buffer_size` is twice the member's request limit
  (`MIN_BUFFER_BYTES` when none is documented); a process that dies or is closed before its turn's result
  books the requests it streamed from their stream usage (`_book_unfinished`, `record_call`), once.
  `note_tools` adds `read_paper` for a unit holding it.
- 2026-11-22 — LV2 for Codex (subagent up; user rulings): S2 over S1, the managed requirements file
  and `jail.JailPolicy.etc_files` removed, unified exec as shipped (`exec_command`, `write_stdin`,
  background sessions), each call logged and counted, results from the call outputs Codex recorded,
  a background command's end a result of its own, background commands cleaned at interrupt, reseed
  and close; compaction in Codex's order (`settle`, held results recorded before the interrupt;
  measured: the fork read `list_peers`' real answer where it read "aborted by user" before); the
  fork's cost booked from its usage (tested); the shell's commands without network
  (`PERMISSION_PROFILE`, free probe on the scripted provider: `curl` cannot resolve, `socket()` is
  refused, files read and written, the door files, an escalation refused).
- 2026-11-23 — Row AC, review UP+LV2 3a/3b/3c/5: `ClaudeAgentRuntime.native_documents = True`, copied
  each turn onto the session's door (`SessionDoor.native_documents`, `SessionDriver.loop`), whose result
  is then neither parsed nor counted at the door call (the transport hands the PDF itself); a native
  `Read` of a PDF hands the driver that file as a document of its `ToolResult` (`_read_documents`, the
  unit's `/tmp` mapped back), so media pressure and the size triggers count it where the CLI sends it;
  `_PaperDoor` words a `read_paper` result as "the paper" (`/tmp/papers/`) and any other document as
  "the attached document" (`/tmp/documents/`); `close` and `reseed` stop the reader, then book what no
  result reported, before the process ends (`_stopped`, `_book_unfinished`).
- 2026-11-22 — LV2 review fixes (subagent up): a door call's request framed at the call after
  `RESPONSE_GRACE_S` when its response never ends (a dropped stream); `settle` waits only on calls
  that record an output (not a hosted web search); the accepted `turn_end`'s result held in
  `SessionDoor.call` until the interrupt is sent (`pre_tool_hook = False`); `compaction_dropped` and
  `after_accept` say the runtime's own calls may have run, and `after_accept` logs them.
- 2026-11-23 — Row AC: `check_pdf_pager` (`pdf_pager` launch item; `PDF_PAGER`, `PDF_PAGER_PACKAGE`,
  `_pager_in_jail`: `command -v pdftoppm` in an agent jail with the launcher's `PATH`): a unit holding
  `read_paper` whose model role has a claude-agent-sdk member needs the host's `pdftoppm` (user ruling
  2026-11-23: `poppler-utils`, mounted through `/usr`).
- 2026-11-23 — Row AC, review UP+LV2 3b closed: a paged native `Read` (`type: "parts"`: `count` pages rendered
  by `pdftoppm -jpeg` under `outputDir` in the CLI's home) hands the driver those page images as figures of
  its `ToolResult` (`_read_pages`; `/home/ar` mapped back to the session's home on the host,
  `produced_by="read_file"`, the basic read `Read` stands for), so media pressure counts what the CLI sends; the ledger line keeps
  the response's JSON (no image bytes). Measured live: 8 paged Reads, `logs/dev/ac/live_blue_librarian_claude_2.md`.

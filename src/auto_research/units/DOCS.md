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
| `coding_pipeline` | strict bool | lead `true` vs the other three `false` |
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
  which is why `read_file` and `list_dir` are separate sets. `coding_pipeline: true` brings
  `CODING_PIPELINE_TOOLS`; two sources declaring one tool name fail the load. The tools behind the
  names are today's providers, configured per turn from the definition (ruling Q2 (a), 2026-11-21);
  a unit's granted names are checked at each fresh turn's start (`Unit.check_granted`).
- **Validators, one call shape** (C2). Each name maps to a `Validator(function, call)`: `function`
  is today's object (its own signature) and `call(turn)` runs it on a `UnitTurn` (the turn's report
  workspace, the lead's cycle, the reviewer's lookup, budgets and render, `viewable`), reading the
  function through this module's names at call time. `Unit.validate` runs the definition's list in
  order and concatenates; `turn_end` runs it in place of the provider kind's
  (`guard.report.compose(validator=)`).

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
  (`DrivenTurn.door_result`). The iteration on the door's lines is the turn's (the requests the
  budget counts), passed on every call. The guard's acceptance
  interrupts the runtime at once (`TurnState.on_accept = DrivenTurn.accepted_now`, ruling C6).
- **Runtimes.** `RUNTIMES` maps a package name to `"module:attribute"` of a factory `(unit) ->
  harness.runtime.Runtime` (rows AC, AO add theirs); `driver_for` refuses an unregistered runtime
  and a unit granted the coding pipeline (its nested authoring loop edits its message list, step 6);
  the launch check is `sandbox.coder.harness.check_coder_harness_supported`.

## Interfaces / Contracts
- `load_definitions(directory=None) -> dict[str, UnitDefinition]`: every `*.yaml` in `directory`
  (default `units_dir()`), keyed by name. Raises `DefinitionError` for an empty folder or any file
  that fails; the message starts with the file's path and names each failing field
  (`validators: unknown name 'x' (known: …)`, `reach: Extra inputs are not permitted`,
  `caps: Field required`). The declared toolkits are the bound toolkit contract's
  (`toolkit_contract.toolkits()`, C3), read once, only when a definition names a toolkit.
- `load_definition(path) -> UnitDefinition`: one file at any path, same checks (its `name` is its
  stem); a seat's own file is loaded this way (step 3, L1g).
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
- `check_reach_excludes_repo()`: the launch preflight item `reach_excludes_repo` (after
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
    `granted_tools(source) -> frozenset[str]`, `check_granted(source)`;
  - the seat machinery listed under Architecture.
- `units.runtime`: `RUNTIMES`, `OWN_RUNTIME` (`auto_research`), `runtime_name(unit)`,
  `runtime_factory(name)`, `driver_for(unit) -> Driver`; `Driver` (Protocol: `replays`, `async
  loop(**loop_kwargs) -> (messages, figures, documents)`, `async close()`); `LoopDriver(unit)`;
  `SessionDriver(unit, factory)`; `SessionSpec(unit, system, history, door, on_stop)`; `SessionDoor`
  (`bind(door, driven)`, `unbind()`, `current()`, `tools`, `omit`, `list_tools()`, `async call(name,
  arguments, call_id=None) -> (call_id, outcome)`, `Door.call`'s shape; the iteration is always the
  turn's, never a resolver's). On `Unit`: `driver` (property, settable).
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
- The toolkit grant is all-or-nothing until step 2: with `toolkits` declared, every tool the
  registry declares is granted (one toolkit serves a run today, step 0a).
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

## Open items for later steps
- The lead's pipeline target cannot be written down yet: `coding_pipeline: true` with `toolkits: []`,
  while §9.5 says a pipeline targets a toolkit the unit declares and declaring one requires
  `execution`. Step 6 decides.

## Rulings
- **Identity** (user, 2026-11-19, option A): the librarian's definition is `librarian_io`, matching its
  model role, prompt file and channel address. A unit's receipt source is the optional `source`
  field, by default the instance's name; the reviewer keeps `rev` and librarian_io `lib`. This
  replaces CLAUDE.md §9.4's "name = receipt source" with "source, by default the instance name"
  (carried into CLAUDE.md by its pending rewrite).

## Dependencies
- Internal: `schemas.unit`, `schemas` (report classes), `sandbox.workspace` and `env` (reach places),
  `store.config` (declared store names), `sandbox.registry` (served tool names), `agents.react`, `agents.reviewer_tools`,
  `agents.librarian_tools`, `agents.paper_tools`, `agents.report_edit`, `agents.prompts`,
  `agents.roles` (cap readers), `config_paths`, `models.registry`, `toolkit_contract`.
- External: `pydantic>=2`, `PyYAML`.
- Used by: `agents.roles` (the four graph roles subclass `Unit`), `tests/test_unit_definitions.py`,
  `tests/test_unit.py`; the agent map (step 6b).

## Dictionary-level reference
- `UnitDefinition` / `UnitCaps` / `ReachSpec` — from `schemas.unit` (see `schemas/DOCS.md`).
- `units.reach`: `PLACES` (place name → resolver of one `ReachContext(run_id, instance)`),
  `WRITE_PLACES` (`{"own"}`), `reach_problems(spec) -> list[str]`, `Reach(read, write, stores)`
  (frozen; exported as `auto_research.units.Reach`, the class step 5 extends with network,
  environments and `narrowed()`), `resolve_reach(definition, *, run_id, instance)`, `repo_root()`,
  `check_reach_excludes_repo()`.
- `DefinitionError(ValueError)` — a definition file that does not load.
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

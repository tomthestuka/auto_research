# `auto_research.units` — unit definitions

## Purpose
Phase 3 makes every role one unit, configured per instance (CLAUDE.md §9). A **definition**
is the data that configures one: one YAML file per definition, `config/units/<name>.yaml`
(§9.11 q1, ruled 2026-11-18). This package loads the definitions and resolves every name they hold
against today's code and configuration, and holds the unit itself (`units/unit.py`, step 1 C2):
the three role classes (`agents.roles`: reviewer, librarian, analyst) are thin subclasses of `Unit`,
each configured by its definition; a seat's edits (a topology's or a spawn's) configure an instance
further (`units.seats`).

## Architecture
- **One model, data only.** `schemas.unit.UnitDefinition` (Pydantic v2, `extra="forbid"`, frozen,
  every field required but `source`) checks the shape. Every choice is a name. The model imports only pydantic,
  so `auto_research.schemas` stays a leaf; its JSON Schema is what the agent map's forms use (step 6b).
- **Names resolve in the loader.** `units.definitions` holds one registry per kind of name, each
  entry importing today's object from where it lives (report types and their surfaces; tool names;
  the cap readers in `agents.roles`). The model registry role and the prompt file are checked
  against `models.yaml` and `prompts/`, the toolkits against the bound toolkit contract
  (`toolkit_contract.toolkits()`, C3). A name that
  does not resolve fails the load with a `DefinitionError` naming the file and the field.
- **Configuration directory.** Definitions are read from `units/` in the configuration directory
  (`config_paths.config_dir()`, so `AUTO_RESEARCH_CONFIG_DIR` moves them with every other file).
- **A field exists only where two of today's roles differ, plus identity** (CLAUDE.md §1). Each
  field and the roles that justify it (`model`, `prompt` and `report` are load-bearing since C3:
  the unit runs on them). Since step 6a row S the analyst template holds an executing analyst's
  values and the default topology's coordinating seat (`analyst_lead`, `config/topology.yaml`) the
  coordinator's as seat edits; both count as roles here:

| Field | Type | Today's values differ between |
|---|---|---|
| `name` | identifier, = file stem | identity: `reviewer`, `librarian_io`, `analyst` (one analyst since step 6a row S; each matches its model role and prompt file), and the `overseer` (every run's seat, row ON) |
| `summary` | one plain line, required (user ruling 2026-11-30) | identity: what the unit is for; read by the `spawn` tool's description, `list_peers`, the overseer's team view, `/help`'s roster and the JSON Schema |
| `source` | receipt handle prefix, optional | identity (user ruling 2026-11-19): reviewer `rev`, librarian_io `lib`; absent, the instance's name (`analyst_lead`, a child's name) |
| `model` | `models.yaml` role, or `<role>/<member>` | every role (`reviewer`, `librarian_io`, `analyst`); the coordinating seat `analyst/claude_opus_5` |
| `prompt` | file in `prompts/` (a unit role's) | every role (`conventions.md` is loaded before each) |
| `report` | report kind name | every role: `reviewer_report`, `literature_report`, `analyst_report` (`AnalystReport`) |
| `tool_sets` | names | reviewer `[read_file, web, papers, retire]` vs librarian `[literature]` vs analyst `[read_file, web]` (the coordinating seat's edits `[read_file, web]`) |
| `execution` | strict bool | analyst `true` (REPL + the builtin shell server's `bash_exec`; the coordinating seat's edits `false`) vs the others `false` |
| `toolkits` | `toolkits:` names | analyst `[research_toolkit]` vs the others `[]` (the coordinating seat's edits `[]`) |
| `caps.react_loop` | `orchestration.yaml` key | librarian `librarian_react_loop_cap` vs the others `react_loop_cap` |
| `reach.read` | place names | reviewer and the coordinating seat `[run, papers, toolkits]` vs analyst `[runs, software]` vs librarian `[]` |
| `reach.write` | place names (`own` only) | analyst `[own]` vs the others `[]` |
| `reach.stores` | `{store: reader\|producer}`, ≤ 1 entry | the coordinating seat `{db: reader}` vs analyst `{db: producer}` vs reviewer and librarian `{}` |
| `reach.network` | strict bool (step 5, ruling 2026-11-22) | `true` for every template today (a field by ruling: network is role config) |
| `reach.environments` | environment names (as `list_env` shows them) or `all` (step 5, ruling 2026-11-22) | analyst `all` vs the others `[]` |
| `grant` | the unit's allow-list `{spawn: [definition names], author_tools: [toolkit names], max_agents?, max_depth?}` or null (step 5; row K6, CLAUDE.md §9.7 Grants, rulings 2026-11-29) | every team template spawns `[analyst, librarian_io, reviewer]`, no caps, `author_tools: []`; the coordinating seat's edits `{spawn: [analyst], author_tools: [research_toolkit]}` (kind B's target); the overseer's null; a spawned unit's is the one its parent set |

  Left out because no two roles differ today: the absolute cap and the grace window (same keys for
  every role), the report and channel tools (every unit has them).
- **Network and environments** (step 5, user ruling 2026-11-22: role config items, on the reach). Both
  are enforced outside the model. `network: false` jails the unit's REPL and shell without the
  network (`sandbox.jail.unit_policy(network=)`, bwrap `--unshare-net`); its agent runtime's process
  keeps the network (its model API) and its opener never has it. On claude-agent-sdk the CLI's shell
  commands run through `CLAUDE_CODE_SHELL_PREFIX` inside a user and network namespace of their own
  (`claude_agent_sdk.NO_NETWORK`, `/usr/bin/unshare`: only loopback, the uid and mounts kept, no
  `setns` back into the CLI's namespace; measured); on openai-codex the shell's commands never had
  the network (its permission profile), and its hosted web search is on only for a unit holding the
  `web` tool set with network (`openai_codex._web_search`; the librarian, whose web is its
  `literature` set, no longer gets it). The loader refuses `network: false`
  beside a tool set that reaches the network from the orchestrator (`NETWORK_TOOL_SETS`: `web`,
  `literature`) or a store held by an execution backend (the REPL reaches its store over the
  network), since no jail holds those. `environments` names what the unit may list (`list_env`),
  point its shell at (`use_env`) and route a toolkit call to, besides its own default environment
  (the one its REPL runs in, always its own): `all` is every environment its toolkit's catalogue
  lists, built ones included as they appear during the run (an executing analyst's); `[]`
  is its default one only (and, without `execution`, none: a non-empty list or `all` needs
  `execution: true`; `all` stands alone, never in a list). A unit naming several toolkits holds each
  toolkit's default environment whatever its list names (`resolve_reach` appends each `ar-<default_env>`;
  main's ruling on row T1's F4: its tools run there, so `list_env` lists it, `use_env` reaches it and the
  shell and an SDK process bind it). Enforced at the tools by
  `sandbox.persistent.PersistentSandbox`, which filters the catalogue through
  `Reach.allows_environment`, so `list_env`, `use_env` and a routed toolkit call see only those (a
  tested environment outside the reach is answered as lying outside it,
  `agents.react._route_environment`), and in the jail: the shell server and an SDK agent process bind
  only those environments (`units.wiring.environment_binds`; `all` binds the pipeline's whole build
  folders, so one built later is visible); each REPL binds only its own environment. A named
  environment is bound as the catalogue lists it at the unit's start (one rebuilt mid-run is the old
  build until the unit restarts). The bytecode cache root stays bound read-only: it holds `.pyc`
  files only, runnable by no interpreter the jail lacks.
- **Grants** (step 5, CLAUDE.md §9.7; an allow-list since row K6, rulings 2026-11-29). A
  definition's `grant` names the definitions it may spawn; without one it spawns nothing. Loading a
  definition checks the names' shape only (a folder holding a subset of the definitions still loads);
  the launch preflight `unit_definitions` refuses a grant child the folder lacks and a named
  environment the run does not define (`run_scope`). The rules a spawn is held to are
  `units.run.Run`'s (below).
- **Reach by place name** (step 3, L1a; design rulings 2026-11-22). A definition names places, never
  paths, so it is one data file on any machine; `units.reach.resolve_reach(definition, run_id=,
  instance=)` resolves them per instance (`PLACES`): `run` (`runs/<run_id>/`), `runs` (every run's
  workspace: the runtime dir stays readable, ruling 2026-09-03; an executing analyst keeps it for parity),
  `papers` (`papers_dir`), `toolkits` (every toolkit checkout of the run, source read, never run),
  `software` (`orchestration.yaml` `agent_fs_readonly`), `own` (the instance's folder, the only
  write place). A unit also reads its declared toolkits' checkouts without naming a place. Paths stay
  as configured (the jail binds each resolved and recreates the spelling). The jail binds what the
  `Reach` lists (step 3, L1b/L1c: each unit's opener, REPLs and shell server run over it,
  `units.wiring.unit_reach`); this module decides no mount. The store a unit holds keys to and its
  role there are `reach.stores`, read by `units.wiring.issue_unit_keys` (the store config's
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
  `EXECUTION_TOOLS` under the names the model is offered: the builtin shell server's `bash_exec`
  (`mcp_builtin_bash_exec`, run jailed) and the REPL's `list_env`, `use_env`. No set lists folders or
  queries a store's catalog (row D1, user ruling 2026-12-04): a unit lists folders in its shell (`ls`)
  and finds stored data through its toolkit's catalog tool; a definition naming `list_dir` or `catalog`
  is refused at load as an unknown name. `grant.author_tools: [<toolkit>]` brings
  `CODING_PIPELINE_TOOLS`; two sources declaring one tool name fail the load. The tools behind the
  names are today's providers, configured per turn from the definition (ruling Q2 (a), 2026-11-21);
  a unit's granted names are checked at each fresh turn's start (`Unit.check_granted`).
- **A report's jobs are its class's, never the definition's** (row RC0, user ruling 3, 2026-11-23).
  A definition names no validator: `Unit.validate(UnitTurn)` runs every report of the turn through its
  class's jobs as `orchestration.yaml`'s `report_jobs` configures them (`agents.report_jobs.turn_problems`:
  the result report of the definition's `report` kind, then each open brief), giving the turn's
  `guard.jobs.Problem`s; the unit's `store_records` view is set on the turn (`UnitTurn.records`) so a
  brief's records are read there. `turn_end` runs it in place of the provider kind's
  (`guard.report.compose(validator=)`). A new role on an existing report kind gets its class's jobs
  with no line of its own; a definition cannot drop one. Preflight `unit_definitions` checks the
  classes first (`check_report_jobs`).

### The run's spawn registry (`units/run.py`, step 5 G1; CLAUDE.md §9.3.5, §9.7)
- **A rule-keeper, no wiring.** `Run(max_agents, max_depth, scope)` holds the run-wide caps (`max_agents`:
  every instance the run creates, starting units counted; `max_depth`: generations, starting units at
  depth 0; `orchestration.yaml`, defaults 20 and 5, `Run.from_config`), the run's scope
  (`units.reach.RunScope`) and one flat table of instances (`Run.instances`, name → `Instance`, each
  pointing at its parent by name). `start(definition, *, instance)` records a starting unit;
  `spawn(parent, definition, *, call, name=None)` records the child `name` (row 6a N: the name its
  parent gave it, the production spawn always passing it; omitted, the call, which serves direct
  callers of the API). Each returns the record or raises `SpawnRefused` (`rule` and message prefix:
  `grant`, `reach`, `max_agents`, `max_depth`, `name`: a name another instance holds, its holder named by
  `holder_text`); a refusal leaves the table unchanged. `Run.max_briefs` (`orchestration.yaml`
  `max_briefs`, default 3) is the briefs a parent may hand one child, its spawn's included.
  `Run.restart_failures`/`restart_window` (`orchestration.yaml` `restart_intensity: {failures, window}`,
  default 3 and 5, `restart_intensity(config)`, preflight `restart_intensity`; row 6a A) is the restart
  intensity: `Run.restart_refusal(turns)` returns the failed `ChildTurn`s among a parent's last `window`
  child turns when they are at least `failures`, else `None`; `child_turns(rows)` replays each parent's
  child turns from the ledger (every `spawn.report` whose `turn` is `filed` or `failed`, in sequence order;
  a line without `turn` reads from `filed`; `not_run` is skipped). It starts no process and writes no file or ledger line: the
  caller wires the record it returns (seat file, processes, channel seat, `unit.spawn`), keyed by
  the instance's name (row S1). A repeated request (the same parent, call and name, or the same starting
  instance) returns the recorded instance; a repeat naming another definition, a call or instance that
  is not one path segment, and a parent the run does not hold are the caller's errors (`ValueError`).
- **The rules of a spawn**, in order: the parent's grant names the child's definition, and the child's
  own grant names only definitions the parent's names (`grant`); the child's grant caps are at most
  what the parent holds (`max_agents`/`max_depth`: a grant lowers, never raises); the child's reach
  lies within the run's scope, not its parent's (`reach`: ruling 2026-11-22, replacing "monotone down
  the tree"); the child's generation is at most the parent's depth cap (`max_depth`); the run's count
  after it is at most the parent's count cap (`max_agents`). A starting unit is held to the reach,
  grant-cap and count rules against the run's own caps. An instance's caps are its spawner's, lowered
  by its own grant, so every ancestor's grant binds its descendants.
- **The run's scope** (`run_scope(config=None)`): every place (each resolves to what the run
  configures; a child's `own` is its own folder, `runs/<run>/<name>/`), the environments its
  declared toolkits define (`ar-<name>` per `envs/<name>/`) and the human ones (`human_envs`), and the
  network (on: nothing configures it off for a run today). `reach_beyond(spec, scope)` lists what a
  definition's reach asks beyond it; `environments: all` asks for the run's own. Today no
  configuration narrows the places or the network, so in production a reach lies beyond the run only
  by an environment (the place and network clauses bind once a run's scope can be narrowed, e.g. by
  the topology of step 6a). The environments are read when the `Run` is built: one the pipeline
  defines later is outside a named list (only `all` admits it); another toolkit's environments and the
  human bases pass the check though the unit's catalogue never offers them.

### Child units at runtime (`units/spawn.py`, step 5 S1; CLAUDE.md §9.7; rulings 2026-11-22/23)
- **`Spawner(run, context)`**: the run's spawn registry at runtime, built by `graph.runtime.wire_seats`
  (`RunSeats.spawner`) over `Run.from_config(orch)` and the run's `RunContext`. `start(instance, unit)`
  records each starting unit (`Run.start`: counted, reach within the run's scope) and gives a unit
  whose grant lists a definition to spawn, or that has children (a starting seat under it included,
  `has_children`; given as the child is seated, `_regrant_parent`, and after a restore), its `SpawnRight`
  (`unit.spawn_right`), with which the quick channel declares `regrant`, `rebrief` and `stop`, and `spawn` only
  when the grant lists a definition (`SpawnRight.tool_defs`, `guard.channel`; main's ruling, row 6a X:
  re-briefing a child is not spawning). Giving the right renders the unit's prompt again when it is the
  one its definition renders (`held_channel(unit)`: its grant's channel tools, `rebrief` with a right). A
  duck-typed seat is left out.
- **Names** (row 6a N, user ruling 2026-11-30): a parent names each child at the spawn;
  `spawn_name(raw)` makes it an identifier (`schemas.topology.instance_name`, the rule a starting seat's
  name follows too: stripped, lowercased, each run of characters outside
  `a-z0-9` one `_`, `_` trimmed from both ends; it must then match `^[a-z][a-z0-9_]*$` and hold at most
  `NAME_MAX` = 40 characters, else refused `name` with the rule). `Spawner.name_holder(name)` names who
  holds it: an instance of the run (`units.run.holder_text`: a starting unit, a child and its parent, a
  coding group), a unit's receipt source (`Spawner._sources`, source → instance: `rev` is the
  reviewer's), a name the run reserves (`RESERVED_NAMES`, held in `schemas.topology`: `human`, `coder`, `overseer`, `input`,
  `self`, and the run folder's own `authoring`, `seats`, `inputs`), a source the run's receipt store holds
  (a resumed run's earlier life), or an entry the run folder already holds (a child's folder is
  `runs/<run>/<name>`); a taken name is
  refused (`spawn.refused` rule `name`), naming its holder. The name is the child's instance, its
  receipt source and its folder; `unit.spawn` records it (`instance`) with the spawning call, and a
  resume reads both back (`units.run.spawned_instances` gives `(instance, parent, call)`).
- **A spawn** (`Spawner.spawn(parent, definition_name, name, brief, *, call, grant, model)`, from the channel's
  `spawn(definition, name, brief, grant, model)` with the call's id): an empty brief is answered; the parent's
  grant naming `definition_name` in its `spawn`, then the name (above), then the template holding the
  grant the call sets (`child_grant(grant)`: the `grant` argument validated as a `Grant`; omitted, the empty grant,
  CLAUDE.md §9.7 Grants), then the model the call chose (row 6a M, `Spawner._on_model`: one of
  `Spawner.model_choices()`, the template's `model` set to it, `<role>/<member>`; omitted, its role's first member, `Spawner.default_model`, the member it runs, so its grant's checks and its seat file name it;
  refused `rule: model` by `model_problem`: a runtime that cannot run a unit, `sandbox.coder.harness.member_runtime_problem`; for a
  child granted `author_tools`, a member off our loop or of a vendor no (coder, co-lead) pair passes against,
  each answered with the choices passing every one of these checks), then a grant that cannot work refused (`grant_problem`: `author_tools` on a report
  holding no briefs or naming more than one toolkit, a target neither the child nor a definition its grant
  may spawn runs (`definitions.pipeline_target_problem`, row 6a D2; at a regrant with the new grant applied and
  the child's live children counted, `Spawner.children_of`), a model member off our loop, no vendor pair passing
  against the child's own member, CLAUDE.md §9.7 Grants), then the brief judged by the `brief` class's
  jobs (`_judge_brief`: `TaskBrief`, both stages at the call; refused `rule: brief`, "spawn was not run:
  fix the brief and call spawn again." with the problems), then `Run.spawn` (the child's grant within the
  parent's, reach within the run's scope, caps); a refusal is answered as an error and recorded
  (`spawn.refused`), the run's table unchanged. Then the child's seat file (`seats.add_seat`,
  `unit.seat` how `spawned`), its role class (`agents.roles.UNIT_CLASSES`, the one lookup), its
  parent pointer (`Unit.parent_instance`) and receipt source (`Unit.instance_source`: its name; starting
  units unchanged), `run_on_seat`, `wiring.wire_unit(child, name, context)`, its own spawn right,
  `unit.spawn` with parent, call (`call_segment` of the call's id) `model` (its seat file's, row 6a M) and `runtime` (`runtime_name` of the unit, row H1; the
  seat file holds the choice, so a resume runs the child on it); its first brief handed through the
  one transport (`Spawner.brief`, key `brief/1`, below). All of this runs in the child's own task, which
  owns its life: wired over processes of its own (`dataclasses.replace(context,
  processes=UnitProcesses(), sandboxes=[])`; none starts at wiring: its REPL at the child's first turn, its shell at its first shell call), then
  each brief it is handed, one keyed turn each in order (`Child.queue`, `_briefs`), for the run's life;
  its REPL, driver, shell, opener and `/tmp` close in its `finally` (`spawn.close_error` recorded, never
  raised). The answer returns once the child is wired: its name, its address and receipt source; a child
  that fails to wire is answered as an error and recorded (`spawn.failed`, with its call); it stays
  counted.
- **One transport for every brief** (row 6a N; `Spawner.brief(parent, child, text, *, key, call=None)`):
  the spawn's (`brief/1`) and each re-brief's (`brief/<n>`) brief minted as the child's `input` receipt
  (producer `dispatch`, grounding nothing), the child holding it at once (`Child.status` `working`,
  `key`, `briefs` = n, `answers` = `{receipt, sha256}`: the receipt and the text's sha256, its version),
  recorded (`spawn.task {instance, key, n, task_receipt, sha256, parent, definition, source[, call]}`),
  then queued for the child's life task, whose turn is `Unit.run_brief(text, sender=parent, key=key)`
  (keyed, R2d): it opens with the child's history seed (its earlier turns from the ledger, compacted,
  `Unit._history_seed`), then the brief; a re-brief's task reads "<parent> hands you this brief, your
  next piece of work. ... building on what you did before, ...".
- **A re-brief** (`Spawner.rebrief(parent, child, brief, *, call)`, from the channel's `rebrief(child,
  brief)`; user rulings 3, 7, 10): the brief judged first (the `brief` class, as at a spawn), then
  refused (`rebrief.refused {parent, instance, call, rule, error}`, "rebrief was refused: <rule>: ...")
  when the run is ending (`stopping`), the parent's regrant withdrew it, the brief is empty (`brief`),
  the child is not the caller's direct child, has stopped, was never wired or its life task is over (a
  child that failed to start: nothing would run the brief) (`child`), its current
  brief has no report yet (`unpaired`: briefs and reports pair; an open `ask` of it blocks nothing), or
  it has had `Run.max_briefs` briefs (`max_briefs`). Else its next key `brief/<n+1>` through the one
  transport, and the run's overseer is told (`Overseer.notice`, never asked); the answer: "<child>
  took your brief brief/<n> (<n> of <max>). Its report arrives ...". A child whose brief failed may be
  re-briefed (its failure answered that brief).
- **Restart intensity** (row 6a A, user ruling 4 and main's rulings 1–7, 2026-11-30): a spawn or a re-brief
  by a parent at least `Run.restart_failures` of whose last `Run.restart_window` child turns
  (`Spawner.child_turns`, its children's brief turns in ledger order) ended without a filed report is
  refused, rule `restart_intensity`, recorded on the tool's own refusal line (`spawn.refused`,
  `rebrief.refused`) with `{told, notice, delivered[, recorded | notice_error]}`. Checked after the stop and
  withdrawal checks, before every other rule (and before the overseer). The parent reads "<tool> was
  refused: restart_intensity: <k> of your last <w> child turns ended without a report (<child> <key>, …).
  Work with what you have: file your report, saying what your children could not do, or ask your parent
  <P> | the human how to go on with message(to="<P>")." Its own parent is told once per newest failed turn
  (id `restart/<parent>/<child>/<key>`; `delivered` `earlier` after that): a seat by an inbox put of kind
  `alert` (a notice that wakes, `run_control.WAKING_KINDS`) and `SeatRouter.wake`, "<parent>'s <tool> was
  refused because <k> of its last <w> child turns ended without a report (…). <parent> was told to file what
  it has or ask you. message(to=\"<parent>\") gives it direction; its report reaches you when it files, and a
  new brief from you then (rebrief) starts its count afresh."; a starting unit's (parent `human`) through the
  run's notify (`router.human_handler.notify`), "… ; /steer <parent> <text> gives it direction, and your reply
  to its report starts its count afresh.", a failed notify recorded `delivered: false` with `notice_error`; on a
  human channel that posts nothing (a UI-only or terminal run) the alert is its `hitl.notice` line alone,
  recorded once: `delivered: false, recorded: true`, then `recorded: "earlier"` (read as alerted at a resume; one
  record per fault, row T4; read back at a resume by `alerted_notices(rows)`).
  A `regrant` that widens a child's `spawn` list is refused under the same rule (`regrant.refused`; main's
  ruling D2: the child would spawn in the parent's stead); a narrowing stays open; `ask` stays open (user
  ruling: ask anywhere to anywhere).
  **What counts:** a brief turn that ran and filed nothing (`spawn.report` `turn: failed`: the child's model
  call failing for it alone, its budget and grace spent, a harness fault, a process start failure). Not in
  the window: a run incident (no `spawn.report`), a brief no turn ran (`turn: not_run`: a never-briefed
  child told failed at a resume, a brief no longer read back), a wiring failure (`spawn.failed`), answer
  turns and message resumes; a filed report whose delivery faulted counts filed; a report filed with
  `status: failed` counts filed (main's ruling D3: honest work). **The window is the parent's current piece
  of work** (main's ruling D1): a fresh turn of the parent (`units.run.fresh_turn`: every turn start but a
  message resume and a link's `drive_authoring`) empties it, live through `Unit._react` →
  `Spawner.turn_started` right after its `unit.turn.start` line, on a resume through `child_turns` reading
  the same lines; a turn continued after a crash writes no start and keeps it. Checked again right before
  the spawn is recorded (after the brief's jobs and the overseer's review). A resume replays `child_turns`
  and the delivered alerts from the ledger (no state of its own).
- **Delivery.** A filed report: its text (`_for_reader`'s JSON, printed from the segments `_reader_segments`
  gives, which go on the put, `inbox.put` `segments`, row T2) and the receipts it cites
  (`agents.roles.cited_receipts`, `self:` as the child's source) into the parent's inbox, kind
  `report`, id `report/<child>/<key>` (one report per brief); a recorded failure (a harness fault, a
  model call failing, an unfiled end, an exhausted budget): its notice, same kind and id, holding the
  runtime's record shaped as a failed report, never the child's draft (`failure_record`: status
  `failed`, the cause in 300 characters and its reading, `failure_reading`, A4c moved from the graph's
  failed pass: a vendor's transient HTTP status a later brief may clear, a vendor's refusal or the
  runtime's own code likely to recur and to be reported to the human as a defect, a network failure
  after the retries), the parent told to weigh its work as missing. **Each is
  stamped with the brief it answers** (user ruling 10): the text names it, "filed its report on your
  brief (brief/2; receipt input:r3, version <12 hex>), status ...", and `spawn.report {instance,
  parent, key, msg_id, filed, turn, handles, answers {receipt, sha256}, briefs[, error]}` records it (`turn`:
  `filed`, `failed` or `not_run`, row 6a A), as the
  child's own `unit.turn.result` does (`Unit._answers`); the parent woken (`SeatRouter.wake`). An account-wide
  model failure (`UnitTurnFailed.account_wide`) is the run's incident (user ruling 2026-11-23): the run
  ends through `RunControl.fail`, nothing reaches the parent. Shown the report, the parent admits what
  it cites to its citable scope (`Unit._note_inbox` → `admit_received`).
- **Briefs** (row BR, CLAUDE.md §9.8). A spawned unit's every brief goes to its parent (the spawn
  edge's receiver): each brief of its filed turn (`Unit.filed_briefs`: a `tool_request`) is put first, kind `brief` (not waking: the report's put after it
  wakes the parent, so both are shown in one batch), id `brief/<child>/<key>/<brief id>`, its text the brief's document and version; no handle is listed or admitted (a
  brief grounds nothing). `spawn.report` records `briefs {id: sha256}`. A kill between a brief's put and
  `spawn.report` re-issues the delivery under the same ids on the resume (the child's turn answered
  from its record, its briefs rebuilt from `unit.turn.result`): the brief's put is dropped as a
  duplicate, the report's made once. Every unit under the root is a child of the spawn registry (a
  starting seat the human's spawn, step 6a row S), so this is the one transport.
- **Figures travel with the delivery** (step 6a row S, main's ruling (b)): the report's put carries
  the figures it placed (`InboxEntry.figures`, on `inbox.put`); its text names each by the label the
  parent places it by (`receive_child_report`); the parent's inbox hook attaches them as images once
  per session within the image budget (`Unit.attach_figures`, R7).
- **Children live for the run**: a parent's turn ending or failing stops none; `message` to a child
  that filed resumes its kept turn. **Teardown is leaf to root** (user ruling 2026-11-23):
  `Run.teardown_order()` is the run's one order (every spawned instance deepest first, newest first
  within a depth, then the starting units as they started); `Spawner.close()` shuts the spawn door
  (`SpawnRefused` `stopping`) and cancels and awaits each child in that order (bounded, `child_close_timeout_s`;
  `spawn.close_timeout`, recorded once per child), each closing its processes in its own task. A second close
  (the stop's own step, then the cleanup's first) awaits a child still closing and never cancels it again
  (`Task.cancelling()`), which would land inside its processes' shutdown; `close_problems()` lists the children
  still closing after the last close or whose close failed, for the stop checklist. It runs as the run's stop step
  (`RunControl.add_stop_step`: at `/stop` and a channel failure, before the run task's cancel ends the
  starting units' turns), first in `graph.runtime.end_units` (run end, a failed run) and in a stop's
  cleanup, and on the setup's close; the `unit.end` lines follow the same order
  (`RunMonitor.close_instances(order=)`).
- **A resumed run** (step 5 R2g; R1 §1 the spawn registry's row, §2 steps 3, 4, 8): `Spawner.restore(rows)`
  after the starting units are wired (the run's resume sequence, `graph.runtime._restore_run`, R2h)
  rebuilds the registry from its own lines only: `Run.restore(rows, definitions)` replays every created
  child (`units.run.spawned_instances`: each `unit.spawn` with a parent and each `spawn.failed`, once,
  in line order) as recorded, no rule checked again (the caps are a live rule at spawn time; two
  parents' lines may land in another order than their spawns were counted; a resume never refuses a
  run that was valid), so the count (every instance ever created), parents, depths and each
  instance's caps are the run's as it stopped; each child's definition is its
  seat file read against the run's seat record (a child that failed before its file: its template);
  each child's state from its last `spawn.task` (its current brief: key, count `n`, receipt and
  version; its receipt source, which joins the sources in use), the `spawn.report` of that key (filed or
  failed on it; none: working, re-issued) and `spawn.failed` without a brief (failed). Every `unit.end` today is the run's, so every instance is open again; a
  child that filed or failed stays so (never re-run). Each briefed child is wired again in its own run
  task (`_restored_life`: its seat file read back, class, parent pointer, source, `wire_unit`, its
  spawn right, `unit.spawn` again), dormant: no process starts; its turns are read back by the run's
  next step, as every instance's are (`Unit.restore`; R2h: no restore calls another's).
  Every unit's `Unit.restore` also admits again what the child reports it was shown cite
  (`_restore_received`: each `report` `inbox.put` to it that an `inbox.shown` names), so a parent cites
  a child's receipt after the resume as before.
  `Spawner.resume_children()` (the run's start step, after every instance's restore and the channel's)
  re-issues each child's unreported current brief under its `spawn.task` key (the brief read back from its
  `input` receipt's bytes, so the arguments match the record; a brief missing or changed since is the
  child's failure, told to its parent): its record answers a turn that ended,
  or the turn goes on in its own id (R2d), and its report reaches the parent once (its delivery id,
  R2c). A child opened but never briefed (killed between its `unit.spawn` and its `spawn.task`) is told
  to its parent as failed. A runtime that cannot continue the turn (`TurnNotResumable`) is a run
  incident (`RunControl.fail`), as an account-wide failure is.
- **Failure scopes** (user ruling 2026-11-23): a spawned unit's own failure (a crash, an unfiled end, an
  exhausted budget on a fresh or a resumed turn) is its recorded failure told once to its parent (its
  fresh turn by the spawner's `report`, `ParentNotice` stays silent; a resumed turn by the router's
  notice, `guard.channel.spawned_parent`); a starting seat under a parent is such a unit (its parent
  pointer set by the spawn registry, step 6a row S); the root's follows the run's rules (its failure
  ends the run, an exhausted resumed turn too, D6); an account-wide failure is the run's incident
  (`RunControl.fail`).
- **An interrupted spawn** (ruling Q8) is answered from the ledger (`guard.channel._interrupted_spawn`,
  registered with `guard.server.answer_interrupted`): the child its call opened (a `unit.spawn` of this
  parent naming the call, after the call started) is up, or none was; an interrupted `rebrief` likewise
  (`_interrupted_rebrief`: the `spawn.task` its call recorded). The children table, outside the
  conversation: `SpawnRight.table()` in `list_peers` (each child, its definition, receipts, "brief <n>
  of <max>" and state; a child at work with "for <time> on its brief, last step <time> ago",
  `SpawnRight._at_work`: `Child.since` and `RunMonitor.last_event_at`, display only, subtree stop row S2;
  a stopped child "stopped by <parent>; what it reported to you stays citable"); `SpawnRight.working()` counts as
  outstanding for `wait_for_reply`.

### A job to an existing unit (`units/spawn.py`, `units/unit.py`, row RC2; CLAUDE.md §9.7, §9.8; user rulings 2026-11-24)
- **Who asks whom.** Every unit the registry starts or wires (`Spawner.start`, `_wire`) is admitted
  (`Spawner._admit`: `Spawner.units[instance]`, `unit.ask_right = AskRight(spawner, instance)`); the quick
  channel declares `ask(to, brief)` to every seat holding one (no grant: no two roles differ). The units
  it may ask (`AskRight.peers(directory)`) are the units its channel directory lists, but itself. Refused,
  answered as an error and recorded (`job.refused {from, to, call, rule, error}`): the run ending
  (`stopping`), itself (`self`), `human` and `coder` (each named with the channel that reaches it), an
  unknown address (`unknown`, the units it may ask listed), and **an ask closing a cycle of waits**
  (`cycle`): the run's wait graph has an edge per open job (asker → asked), per working child
  (parent → child) and per message resume a sender waits for (`RunControl.resumed_by`: its `turn_end` is
  held until the resume ends), each counted while its waiter holds its turn lock (`Spawner._in_turn`: a
  unit whose turn ended takes a job at once, ruling Q2); an ask whose asked unit already waits on the
  asker through it is refused ("X waits on your work ..."). No depth cap: chains are bounded by the
  agent count and the cycle rule.
- **The brief** is the job's document (`agents.report_edit.JOB_BLOCKS`: `# question`, `# wanted`, and
  `# start_from` JSON lines, a receipt `{"handle": ...}` or a store record), parsed, both required
  blocks written, then judged by the `job` class's jobs (`orchestration.yaml` `report_jobs.job`), its
  write and `turn_end` stages at once (the ask is its consumption milestone), with the asker's receipt
  store and store records; a refusal lists its lines under `job · parse:` / `job · resolve:` and sends
  nothing (`rule: brief`). An accepted brief is minted as the asked unit's input receipt (`mint_brief`,
  cite-only) and recorded: `job.task {job, from, to, call, key "job/<id>", task_receipt, sha256}`, actor
  the asker; the job id is `<asker>/<call segment>` (made unique with `-<n>`). `ask` returns at once.
- **The answer turn** (`Unit.run_job(brief, *, sender, job, key)`): it waits for the turn the run stopped
  in (`after_unfinished`: a keyed turn its caller re-issues, or a resume of the kept turn that goes on;
  not when that turn is the job's own; `_clear_unfinished` signals it), then `_answer_job`, keyed (`keyed_turn`, entry `_answer_job`) and one turn at a
  time (`_one_turn_at_a_time`: a busy unit answers after its current turn, and a brief or route turn called
  meanwhile waits for the answer). One fresh turn of its own definition (prompt, tools, caps, its own
  history seed), action `job`, from a payload naming the job, the brief, its receipt and the asker; the
  role's `_brief_turn(payload, answer=...)` builds its own source with an **answer workspace**
  (`Unit._answer_workspace(job)`: an `AnswerReport` workspace, class `answer`, recorded as
  `answer_<job>.jsonl` in the unit's report folder; its scope the unit's normal one: its own receipts,
  the inputs, and what the reports it received cite, as its filed turns admitted them (`_admitted_before`,
  the `admitted` of each filed non-job `unit.turn.result`) and its children's and answers'), served first by the report
  tools (`guard.report.surface_of`); the turn's checks carry `report_class="answer"`, so `turn_end`
  runs the `answer` class's jobs (`Unit.validate`). Nothing of the role moves: its result report, its
  `filed_briefs`, counters (`_round`, `_reviews`, `_pass`), figure catalog, tool results and last report
  stay (the worker's answer figures go to a list of the turn's own); the turn's `unit.turn.result`
  holds the answer alone (no briefs, no role side outputs) and is rebuilt as an `AnswerReport`; a
  resumed run's role state is not restored from it. A **filed** answer becomes the kept turn a text
  resumes (`_restore_kept` and `_materialize_kept` rebuild it with its answer workspace, a worker's never
  bound to the round's tool results; the kept dict marks it, `kept_answer()`); a follow-up resuming it
  that spends its caps is that job's failure too (ruling Q1, `SeatRouter._resume`: the sender is told
  `OUT_OF_TURNS`, the run goes on); a **failed**
  one leaves the earlier kept turn as it was (`_seat_react`, `loop_hooks.RoleEnd`, `_restore_kept`; on
  an agent runtime the kept session stays open: `SessionDriver.loop` closes no other session as a `job`
  turn starts, and once a filed answer is the kept turn closes the session the earlier one held).
- **Delivery** (`Spawner._answer`): the filed answer (`_for_reader`, printed from and put with its segments as a
  report is) and the receipts it cites
  (`cited_receipts`: its answer and findings) into the asker's inbox, kind `answer` (waking), id
  `answer/<job>` (dropped when the run recorded it already); `job.answer {job, to, msg_id, filed,
  handles[, error]}`, actor the asked unit, the delivery's commit point; the asker woken
  (`SeatRouter.wake`). Shown the answer, the asker admits what it cites (`Unit._note_inbox`,
  `_restore_received` on a resume: kinds `report` and `answer`). An answer turn that **spends its caps**
  (`ReactBudgetExhausted`) is that job's failure, the run goes on (user ruling Q1, 2026-11-24): the
  asker reads, word for word, `OUT_OF_TURNS` with the asked unit's instance ("<unit> cannot answer this
  question within current round, out of turns. you may ask another peer, spawn a subagent on this, or
  wait for next round."). Any other recorded failure (a harness fault, a model call failing for it, an
  unfiled end) reaches the asker as "<unit> ended without an answer (...)", never silence
  (`ParentNotice` stays silent for a `job` turn); an account-wide failure or `TurnNotResumable` is the
  run's incident (`RunControl.fail`). The asker may end its turn with a job open (user ruling Q2): the
  answer wakes its kept turn and stays citable for its later turns.
- **Open jobs** count as outstanding for the asker's `wait_for_reply` (`AskRight.waiting`) and are
  listed by its `list_peers` (`AskRight.table`). `Spawner.close` cancels every open job first (a
  cancelled answer writes no `job.answer`; status `stopped`).
- **A resumed run**: `Spawner.restore` folds `job.task`/`job.answer` (`_restore_jobs`: open until its
  `job.answer`); `resume_children` re-issues each open job under its key, the brief read back from its
  input receipt: the asked unit's record answers a turn that ended (no model call; its put dropped
  when recorded), a turn the run stopped in goes on in its own id, else a fresh turn; the answer
  reaches the asker once. A run whose recorded `report_jobs` this runtime cannot bind (one launched
  before RC2, lacking `job`/`answer`) is refused at resume before anything is written
  (`graph.runtime.run_research`, beside `launch_mismatch`). An `ask` the run stopped during is answered from the ledger
  (`guard.channel._interrupted_ask`): the job its call sent, or none.

### A parent's stop of its subtree (`units/spawn.py`, row S1; plan `tmp_plan_subtree_stop.md`; user rulings 2026-12-02/03)
- **`Spawner.stop(parent, child, *, call, confirm=False) -> ToolOutcome`** (the `stop` tool's entry, row S2;
  `SpawnRight.stop`). Refused (answered as an error, `stop.refused {parent, instance, call, rule, error}`):
  the run ending (`stopping`), a caller already stopped or a child already stopped (`stopped`, by whom and
  how long ago), a unit that is not the caller's direct child (`child`). Never refused by restart intensity,
  never reviewed by the overseer.
- **The subtree** is `Run.subtree(child)`: the child and every instance under it by the table's parent
  pointers (coding groups included), the generations under it deepest first (a starting seat under another
  counts one below it), the run's order (`teardown_order`) within one. A unit an earlier stop ended keeps
  that stop's mark and line and is not stopped again.
- **Confirm.** Open work (`_open_work`): a unit on a brief ("working on your brief brief/1 for 14 min, last
  step 9 min ago": `Child.since`, `RunMonitor.last_event_at`, display only), a job's answer, a turn a
  message resumed (`RunControl.resumes_of`), a job it asked of a unit outside the subtree, its spawn
  waiting for the overseer (`Spawner._reviewing`), an open coding session. With open work, a stop stops
  only on `confirm` after a warning for that child in the caller's current turn (`Spawner._warned`, emptied
  at each turn start by `turn_started`); else nothing is stopped, `stop.warned {parent, instance, call,
  open}` is recorded and the work listed, ending "To stop it, call stop(child=…, confirm=true)." An idle
  subtree stops at once.
- **The stop, no model called.** (1) The mark, written with nothing awaited (`_record_now`, through
  `RunMonitor.record_now`), so no other task runs between a unit's mark, its line and the cancel of its
  work: every instance of the subtree in `Spawner.stopped` (`StopMark(by, child, call, at)`;
  `Child.stopped_by`, status `stopped`; `unit.stopped_by` on the unit; its kept turn dropped, so a text
  resumes nothing of it), the open jobs touching it set `stopped`, `unit.stop {instance, by, child, call,
  key, open}` per unit and per coding group whose link is open (row S4, below) leaf to root
  (`units.run.UNIT_STOP`), one failed `ChildTurn` in the caller's window
  (the brief the stop answers, the child's unanswered current one, else `stop`; `child_turns(rows)`
  replays it from the named child's `unit.stop`, whose `key` is the child's current brief), and every
  task running the subtree's work cancelled (`_tasks_of`: life tasks, answer turns of jobs asked of it or
  by it, message resumes; never the task running the stop). From the mark on nothing of the subtree is
  spawned, briefed, granted, asked or delivered: `spawn`, `rebrief`, `regrant` and `ask` by or to a stopped
  unit are refused (rule `stopped`; to a parent reaching a stopped child the refusal adds what to do: spawn
  a new unit, or carry on with its filed reports; a spawn's and an ask's checks repeat right before they
  record), `_turn`/`_deliver` deliver nothing of it, `_job_life` answers nothing of a closed job. (2) The
  rest runs in a task of its own (`_finish_stop`, shielded: a cancel of the call leaves no job unanswered
  and no unit unended), first the jobs: one asked of the subtree by a unit outside answered failed once
  (`job.answer` with `stopped`; "<unit> was stopped by <parent | you> before it answered job <id>; you may
  ask another peer[, spawn a subagent on this], or go on with what you have."), one the subtree asked closed
  (`job.stopped {job, by}`, its answer turn cancelled, its receiver live: a REPL call a cancel abandons
  kills that REPL, `sandbox.persistent.PersistentSandbox._call`, so the receiver's next call never reads the
  abandoned call's line). (3) Per unit leaf to root (`_end_stopped`, each wait bounded by
  `child_close_timeout_s`): its in-flight tool call aborted (`RunControl.abort`), its tasks awaited, a
  resume started meanwhile cancelled with them (`spawn.close_timeout` on a timeout), its processes closed
  (a spawned child's in its life task, ✗ on a `spawn.close_error` or a task still running; a starting
  seat's by `Spawner.seat_closer`, the run's `UnitProcesses.close` (row S3; ✗ "they close with the run's"
  for a registry built without one, ✗ on its error; run as a task of its own and waited for up to the
  bound, since a close runs every step after a cancel too: past it ✗ "still closing", `spawn.close_timeout
  {instance, what: "processes"}`, the close left running as a run background task), its store
  keys revoked (`RunKeys.revoke`), its inbox cleared (reason "stopped by <parent>"), `unit.end` "stopped by
  <parent>" (`RunMonitor.close_instance`; the checklist names the units it ended). (4) The overseer told
  (`Overseer.notice(kind="stop", stopped=[…])`); `stop.end {parent, instance, call, steps}`, the checklist
  `[[what, done, detail], …]`, which the caller reads with what stays citable, the brief the stop answers
  and its restart window.
- **A spawn waiting for the overseer** when its caller is stopped: the review runs on and its verdict is
  recorded (`Overseer._run` keeps its `_settle` task in the background, and the next review waits for it,
  one review at a time), the hand-out is never performed.
- **The tool and the channel (row S2):** `stop(child, confirm?)` is declared beside `rebrief`
  (`SpawnRight.tool_defs`, `agents.react.stop_tool_def`) and withdrawn with it (`withdrawn_names`), run by
  the channel with the call's id (`SpawnRight.stop`), an interrupted call answered from its lines
  (`guard.channel._interrupted_stop`); `hitl.router.SeatRouter` reads `unit.stopped_by` (set at the mark,
  on a child still being wired too): a text from or to a stopped unit is refused naming who stopped it,
  `list_peers` reads it stopped, nothing resumes it, and a sender waiting on a resume the stop cancelled
  is told once.
- Rows S3–S5 plug in: per-unit processes (`seat_closer`, built row S3), the coding pipeline (`unit.stopped_by`
  read by `Chain.close`, built row S4: "A holder its parent stopped" under the coding pipeline), the resume
  (built row S5, below).
- **A stop survives the run's death (row S5; main's rulings Q2–Q4):** the live stop ends the cancelled answer
  turn of a receiver outside the subtree on the ledger (`unit.turn.end`, outcome `stopped`, `by`;
  `Spawner._end_answer_turn`, before `stop.end`), so a resume never reads it as the turn the run stopped in.
  At a resume the set of stopped instances is read from the ledger before any wiring
  (`units.run.stopped_set`: every `unit.stop`, plus the whole subtree, by the ledger's parent pointers, of a
  stop still open, `open_stops`: a `unit.stop` and no `stop.end`). A stopped instance is never wired again,
  starting seats included (Q2): `graph.runtime.wire_seats(stopped=)` builds no unit for it; `Spawner.restore`
  marks it (`Spawner.stopped`, `Child.status` `stopped`, `stopped_by`), gives a stopped starting seat its table
  entry from its seat file, starts no life task, re-issues nothing, keeps its address on the channel
  (`SeatRouter.register_stopped`); `_restore_jobs` reads `job.stopped`, and a job asked by or of a stopped unit
  with neither line is `stopped` (never re-issued). `Spawner.complete_stops(rows)` (the resume sequence, after
  the inboxes and the human's open questions, before `run.resume`) completes each open stop once, writing
  only what the ledger lacks: the missing `unit.stop` lines (`resumed`, leaf to root, the named child's
  counted in its parent's restart window), the jobs (answered failed once / `job.stopped`, the outside
  receiver's answer turn ended and its unfinished mark cleared), each stopped holder's open links
  (`units.pipeline.Pipeline.close_stopped`), the inboxes cleared, `unit.end` "stopped by <parent>", the
  overseer told, `stop.end` (`resumed: true`). Lines it writes for a stopped holder's links are its stopper's
  (no line names a stopped unit as its actor after its `unit.stop` but its end and cleanup).

### Unit wiring (`units/wiring.py`, step 5 W1; ruling 2026-11-22)
An MTA unit is any agent harness inside the membrane, usable under any orchestrator (ruling
2026-11-22), so one instance is set up by one function of this package, from its definition (its
seat's file once the run wrote one) and what its run gives every unit, and the pipeline's run path
(`graph.runtime.wire_seats`) is one client of it. Step 5's spawn (row S1) calls the same function for
a child (the name its parent gave it), then opens the instance on the ledger itself
(`RunMonitor.open_instance(parent=, call=)`).

```
 RunContext (one per run)                      wire_unit(unit, instance, run)
 run_id · monitor · run_control                1 bind_definition: definition (its seat file) + driver
 processes: UnitProcesses ◄──── adopt ──────── 2 identity: agent_key = instance, report_dir, receipts,
 keys + stores (the run's bound ones)              run_control, monitor
 orch · sandbox_settings (first toolkit)       3 reach.stores → issue_unit_keys (store.credentials.issue)
 retrieval · web_source · router               4 execution → fresh /tmp, its shell (not started), its toolkit's
 registries {instance} · sandboxes [REPL]         registry (its own, row K7), its REPL, store_records, aborter; every
                                                  REPL starts at the unit's first turn (R2g), its
                                                  shell, built then, at its first shell call (TT);
                                                  its storing calls' space check, the retire context
                                               5 unit_opener over its reach
                                               6 unit.retrieval, unit.web_source (the run's)
                                               7 processes.adopt(instance): REPL, driver, opener, /tmp
                                               8 join_channel (router)
```

Every decision reads the definition's fields (`execution`, `tool_sets`, `reach`, `toolkits`), never a
role's name: a store login is `reach.stores` (its keys reach its REPL only; `store_records` its view of the
store's records), every team unit's REPL is `execution`, the reviewer's paper search the `papers` set. A duck-typed seat
that is no unit gets its identity and the channel only. No role-specific seam remains; tests and live
cells wire through `wire_unit` (an executing unit always with its shell, on its contract-bound toolkit). A definition naming a store the run binds (`run.stores`) is
refused at wiring, naming the instance and the store, when the run holds no key issuer or issues it no
credential. Nothing under `units/`, `guard/` or `harness/` imports `auto_research.graph`, and a
process that imports them and wires a unit holds none of it in `sys.modules` (`auto_research/__init__` loads `graph` lazily; `load_orchestration_config` lives in
`config_paths`; `tests/test_unit.py`).

### Seat files (`units/seats.py`, step 3 L1g-b; CLAUDE.md §9.4, ruling 2026-11-22)
- **Definitions are templates; each seat runs from its own file**, `<DATA_DIR>/runs/<run_id>/seats/<instance>.yaml`
  (the default topology's instances `reviewer`, `librarian_io`, `analyst_lead`; a spawned child's its
  name): its definition's template (`config/units/`, never what a unit object held in an earlier run)
  with the launch topology's seat edits,
  validated by `UnitDefinition` and resolved like a definition (`resolve_problems`; the stem is the
  instance's, so the `name` = stem check is the template's only). An edit replaces a field whole (e.g.
  all of `caps`); `name` is not editable (a seat instantiates its definition).
- **Checked as the templates are** (`seat_definitions` → `_launch_problems`): every toolkit a seat names is
  declared and an executing seat names at least one (`toolkit_contract.unit_toolkits`, row T1; every
  declared toolkit's checkout is preflight `toolkit_grants`'s); no seat's reach holds this repository or a toolkit
  an executing seat does not name (`units.reach`, each check taking the seats); each seat's model role
  names a runtime it can run on (`sandbox.coder.harness.check_unit_runtimes`); each seat's report is
  one its role class files (`report_problem`, `classes`); any seat may hold `grant.author_tools` (row
  K6) whose report files briefs and names one toolkit (`definitions.pipeline_grant_problem`), each
  holder's target a toolkit the holder runs, a definition its grant may spawn runs (that definition's
  template, `load_definitions`: a spawn changes only a child's grant and model) or one of its starting
  children runs (`children`: the topology's parent pointers, `topology_definitions`; those seats with
  their edits), since a tool it commits serves only the units on that toolkit
  (`definitions.pipeline_target_problem`, restored at row 6a D2: before it the check read only executing
  starting seats and skipped when none ran, so it never fired for the default team), and a (coder, co-lead) pair passing the three vendor rules against
  the seat's own member (`members`: the model member each seat runs, `graph.runtime._seat_members`;
  `sandbox.review.select_pipeline_pair`). No member is refused for the media it takes: any unit may be
  handed any medium, and the model-input sanitiser withholds what its member cannot take (user ruling
  2026-11-04; main's ruling on row 6a M).
- **When:** `graph.runtime.check_seat_topology`, in `run_research` before the preflight (a refusal
  spends nothing and is recorded, `unit.seat.refused`), writes nothing; `graph.runtime.wire_seat_files`,
  called by `wire_seats` (the one production function the run path and the oracle drivers share), writes
  the files (`seed`) before anything reads a seat's definition. A resume takes no edits (refused in every
  branch); one whose files exist reads them back (`read_seats`), one whose launch wrote none seeds them
  from the templates.
- **The run's seat record** (`record_path`: `<ledger_dir>/seats.json`, beside the ledger, out of
  every unit's reach, kept whether or not the run writes a ledger): each file's SHA-256 by instance,
  written by `seed`, read by a resume, which refuses a missing record, a seat with no recorded hash, or a
  file whose bytes differ. The ledger mirrors each hash (`unit.seat`: `instance`, `definition`, `path`,
  `sha256`, `how` = `seeded` | `read`). Only the runtime writes a seat's file.
- **Fresh turn:** `Unit.run_turn` reads the seat's file again first and verifies it against the hash
  the unit holds (`read_seat`), so a hand edit is refused there. A seat's file is written once (user
  ruling 2026-11-23: mid-run edits dropped), at the launch or at a spawn (`add_seat`), except a
  parent's `regrant`, which writes a new version holding the new grant only (`.versions/`, row K6b).
  The folder is inside the `run`/`runs` places (read-only to units: navigation).
- **The coding pipeline's target** (kind B, ruling 2026-11-22): each holder's own grant,
  `grant.author_tools: [<toolkit>]` (`pipeline.pipeline_target(unit)`, row K6: one pipeline per
  holder, any seat or child), which travels with each authoring session the holder builds
  (`build_authoring_session(target=…)`, row K1; no process-wide binding); a grant naming two toolkits is
  refused at the topology check and at spawn, before any file is written. Every turn of a holder holds
  the pipeline (`Unit._seat_react` → `Pipeline.open_turn`; `author_chain` is answered in a turn a
  message resumed, `guard.channel.RESUMED_AUTHORING`); the chain's texts name the credits its pool has
  left; a committed tool is announced to the units on the target only (`Chain.announce`, row K7). A
  resume reads every seat file's grant against the record (`graph.runtime._resumed_pipelines`) and
  refuses a checkout a seat authors into that holds an edit nobody committed (row K8;
  `_pipeline_refusal`).

### The unit (`units/unit.py`, C2)

```
 spawn registry / router / channel        unit.run_brief (a brief) · reviewer.route_turn (route@n) · a job's answer · seat.resume
   ▼
 role class (thin Unit subclass)         the turn's task (Unit.seed), report workspace, in-process source; reads the report back
   ▼
 Unit.run_turn(TurnTask)                 definition → caps (CAP_KEYS), free tools (Unit.free_tools), turn_end terminal,
   │                                     validator chain (Unit.validate); granted names checked (Unit.check_granted)
   ▼
 Unit._react → AgentRole._react_loop     report tools (guard.report) + quick channel (guard.channel) on harness.loop
```

- **No provider mutation.** A turn's source is built for that turn, with its fields as constructor
  arguments: `Unit.execution_source(**turn)`, every team unit's one provider (user ruling 2026-12-04, D9),
  is a `SandboxToolProvider` over the unit's registry and sandbox (its `web` tools on the unit's web
  source, `store_roles` its `reach.stores`), a role's own tools as `extra_tools` (the reviewer's
  `read_paper` and, with `papers`, `text_search`); the librarian's `LibrarianToolProvider` under
  `Unit.source` holds that source's granted tools as its `extra_tools` (its shell, environment and
  toolkit tools, declared before its literature tools). A kept turn holds
  its own source and validator, so a resume reinstalls nothing.
- **The seat machinery** moved from `AgentRole` onto `Unit`: the quick channel (`_react`), the kept
  turn (`has_kept_turn`, `resume`, `_resume_kept`, `_kept_turn_rebuild`), one turn at a time, the
  wake (`guard.channel.Inbox.requeue`, R2c), `ensure_run_control` (its fallback run control bound to the unit's ledger, R2c), `_viewable_by_message`, `_history_seed`,
  `attach_figures`, a holder's chain lines (`_load_exchange`, `_pin_state`, `_close_holder_turn`). `AgentRole`
  stays the bare loop host of the co-lead and the status monitor.
- **The execution backend** (`sandbox`, `registry`, `store_records`, `is_alive`) is a `Unit`
  attribute, set by the runtime on a unit with `execution: true`; an executing analyst without one
  refuses its turn (ruling Q3, 2026-11-21).

- **Import plan.** `agents.roles` imports `units.unit` after `AgentRole` and `TurnOutcome` exist
  (`# noqa: E402`); `units.unit` reads those at the top and the rest of `agents`, `guard` and
  `units.definitions` inside its methods; `units.definitions` reads the cap readers lazily, so it no
  longer imports `agents.roles`. `tests/test_unit.py` imports each module of the cycle cold.

### The toolkit a unit sees, after a landing (`units/unit.py`, `units/pipeline.py`, step 6 row K7)

CLAUDE.md §9.7 Kind B; rulings 2026-11-28 (Q1 the pinned view, 5 the notice) and 2026-11-29 (the holder's
same-turn call, the coders follow the toolkit).

```
 holder's submit_for_review lands a tool ─► Chain.advance ─► _reload_holder: runs the target?
                                                              Unit.move_toolkit(why="commit", toolkit=target):
                                                              registry.pin({target: HEAD}), the target's REPL
                                                              move_to(HEAD) (it restarts) → callable now
                       chain closed (nothing open, nothing queued; or the turn's close) ─► Chain.announce:
                       ≥ 1 landed → pipeline.chain.notice {toolkit, holder, chain, succeeded, text}
 every other unit, at its next FRESH turn (Unit.run_turn, a turn not answered from its record;
 an analyst's brief turn first, before its catalogue):
   Unit.take_toolkit ─► move_toolkit(why="fresh_turn")  (each toolkit's view to that toolkit's HEAD)
                     └► landing_notices(): the notices after its last fresh unit.turn.start (its first
                        fresh turn: after its own first unit.spawn), of toolkits it sees, not its own
                        ─► appended to the turn's first (task) message
 a kept turn a text resumes, or a turn continued after a stop, keeps its view and reads no notice
```

- **The pinned views** (Q1; row T1: one per toolkit): each REPL of an executing unit reads its toolkit at
  its `PersistentSandbox.pinned_commit` (`sandbox.pinned_commits` by name) through the commit's view bound
  at the checkout's path, and the unit's registry reads the same commits (`ToolkitRegistry.pin({name:
  commit})`); each moves only at the unit's fresh turn (every toolkit whose HEAD moved) or its own commit
  (the target alone: `Unit.move_toolkit(why, toolkit=<target>)`, one `unit.toolkit.view {toolkit, commit,
  from, why}` line per toolkit that moved from an earlier commit, with `analyst.toolkit.load_error` when
  the new commits' manifests leave a tool unserved; it returns that toolkit's new commit, the default's
  when none is named). Every turn start names the commit each toolkit's REPL reads (`unit.turn.start`
  `toolkits {name: commit}`), so `Unit.restore` pins a resumed unit's every view there
  (`_restore_toolkit_view`, per toolkit the latest of its turn starts and view lines; a commit the
  checkout no longer holds leaves that view to follow the head).
- **Who sees a toolkit** (`Unit.toolkits_seen`): the toolkits its definition runs and the one its grant
  authors into. Reading another toolkit's source (the `toolkits` place) is navigation: its landings are
  told only to the units that run it (main's ruling on row E1's F10, 2026-12-04).
- **The holder's answer at its commit** (`Chain._reload_holder`, row T1's F7): "Your toolkit <target> now
  reads at <sha10>: the tool is declared to you and callable in this turn." then "Your <target> REPL
  restarted on it, so its earlier variables are gone." when that REPL or a REPL of its pool was running
  (`PersistentSandbox.holds_session`), else "Your <target> REPL starts on it at its first call." (its
  other REPLs untouched); a target REPL whose start failed for good (T1-F5) reads "the tool is declared to
  you. Your <target> REPL could not start (<why>); brief a unit running <target> to call it." `analyst.toolkit.load_error` lists the
  problems of the toolkits that moved alone (`ToolkitRegistry.problems_of`, row T1's F8).
- **The notice**, word for word (`pipeline.chain_notice_text`): "<seat_id> has proposed addition of
  the toolkit: <chain>, of which <succeeded_chain> were added and available now." (`<seat_id>` the
  holder's instance, `<chain>` the tool names of the chain's briefs since its last notice in filing
  order, `<succeeded_chain>` those that landed, each list joined by ", "). A text, minting nothing; read
  from the ledger, so a resumed run tells it as the first run would have. Each fresh turn's start records
  how far its read reached (`unit.turn.start` `notices_through`, a ledger sequence): a notice posted
  between that read and the start line is told at the next fresh turn, never lost. A unit's first fresh
  turn is told every notice written after it came into existence (its own first `unit.spawn` line; a
  starting unit's precede the run's start), never one from before (main's ruling 2026-11-30, after LV6
  marked a starting unit told and showed it nothing). The notices join
  the turn's own message list in place (`_with_notices`), so a holder's chain, which marks
  positions in that list, keeps one conversation. A job's answer moves the view and takes no notice
  (ruling R5: notices are for the unit's own conversation; `take_toolkit(notices=False)`, its start
  moves no cursor); a brief turn, a child's own conversation, takes them.
- **The holder** that runs the target reads in `submit_for_review`'s answer that the tool is declared
  and callable in this turn and that its REPL's earlier variables are gone; the link's record says it
  "is callable in your own turn" (a holder running no toolkit: "becomes callable once the workers rerun",
  the text as the code words it).

### The coding pipeline on the unit (`units/pipeline.py`, step 6 row K4; CLAUDE.md §9.7 "Kind B")

```
 wire_unit ── grant names author_tools? ──────────► unit.pipeline = Pipeline(unit, queue=run_table.queue(target),
                                                                           run=run_table)   (else None)
 every turn of any holder through Unit.run_turn → Pipeline.open_turn / close_turn (row K6; the
 lead's own cycle went with step 6a row S)
   provider = execution_source(…); pipeline.open_turn adds pipeline.extra_tools(enabled)
   chain    = pipeline.begin(enabled=…, provider, outcome, messages, …)   one Chain per turn
     briefs / queue / brief          the turn's tool briefs (the report workspace shares chain.briefs)
     groups {<holder>/<call>: Group} the open links: session, spec, brief, mark, link_from
     open_ready: every queued link whose depends_on links ended, one credit (pipeline.link.open) and
                 one group each, at once (row K5); a start that failed gives its credit back
     advance(session) → _close_current(its group) → open_ready (the links it unblocked)
   turn_end ── Unit.validate: pipeline.exit_problems() (a group open) + the report classes' jobs
   finally Unit._close_holder_turn: chain.close(); pipeline.end(); its brief lines kept (chain_state)
```

- **One object per holder instance**, built by `wire_unit` for a definition whose grant names `author_tools`
  (a unit built outside the run's wiring gets one at first use: `Unit.pipeline`). It owns what the
  pre-6a lead's cycle and its `_ChainDriver` held: the chain (`Chain`; `roles._ChainDriver` stays its
  name for readers), the tools
  (`extra_tools`: `wait_for_reply`, `submit_for_review`, `respond_to_review`, `author_chain`, each
  executor reading the turn's chain at call time, the commit minted by `guard_commit`), the `coder`
  address (`coder_link`, the channel's `CoderLink`) and the exit rule (`exit_problems`).
- **Any holder** (row K6; CLAUDE.md §9.7 Kind B and Grants): every turn of a unit holding the grant declares
  the pipeline for the whole turn. `Unit._seat_react`, which every turn entry passes (a fresh turn, a
  brief, a job's answer, a kept turn a text resumes, a turn continued after a stop), holds it when no
  chain runs yet (since step 6a row S no role opens its own), the chain naming the turn's id on its ledger lines (its
  link cut's `rewrite` part): `Pipeline.open_turn(source, report, messages)` begins a chain on the
  turn's own message list
  (the loop shares it, so a closed link's cut edits the live conversation), its links built from the
  target alone (`target.root`, `target.authoring_branch`, `worktree_base` = the run's `authoring/`,
  set by `wire_unit`) and the unit's `human_handler`; adds `extra_tools(True)` to the turn's source
  and sets `source.pipeline` (the `coder` address); shares the report workspace's `briefs` (a tool brief
  is judged, locked and minted with the turn: an analyst's and an answer's surfaces mint receipted

  briefs at the lock, `guard.report`); and fills `UnitTurn.pipeline_target`. `close_turn` closes every
  open group, then releases the chain. `TurnChainOutcome(authored, committed, author_budget)` is such a
  turn's chain outcome.
- **Regrant** (row K6b, CLAUDE.md §9.7 Grants; main's rulings R1–R6 and B1–B6, 2026-11-29): a unit holding a spawn
  right declares `regrant(child, grant)` beside `spawn` (`SpawnRight.regrant` → `Spawner.regrant`), acting
  on its own direct children: the grant given replaces the child's whole allow-list, within the parent's
  own (`Run.regrant` checks it: a child only, `_within`, the caps, and returns the record without storing
  it), refused for a child that ended, a grant that cannot work (`grant_problem`) or a parent whose
  `regrant` was itself withdrawn; refusals are answered as errors and recorded (`regrant.refused`), the
  table and the seat file unchanged. Accepted: the child's seat file gets a new version
  (`seats.regrant_seat`: the grant only; the old bytes kept as `.versions/<name>.<n>.yaml`; the record's
  hash moved), `unit.regrant {instance, parent, grant, sha256, withdrawn}` on the ledger, and a notice in
  the child's inbox ("<parent> changed your grant: …", kind `notice`, one id per file version; it waits
  for the child's next turn and wakes nothing). **A regrant never acts mid-turn** (user ruling): all of it
  applies at the child's next turn start, fresh or a kept turn a text resumes (`Unit._take_regrant` →
  `Spawner._apply_grant`): the run's table, `run_on_seat` (definition and prompt), the spawn right
  rebuilt, the coding pipeline built on the toolkit's queue when newly granted and dropped when withdrawn,
  and the tools it withdraws (`channel_tools(definition)`: the channel tools a unit holds by its grant,
  `spawn` and `rebrief` when its grant lists a definition (`ask`, `message` every unit holds; `rebrief`
  with children too, `held_channel`, row 6a X);
  `withdrawn_names(before, after)`: `spawn`, `regrant`, `rebrief` and `stop` when no definition is left to
  spawn, `author_chain` when no toolkit is left; `regrant`, `rebrief` and `stop` stay usable while the unit has
  children,
  `Spawner._not_withdrawn` reading that at the call), refused from then on "withdrawn by <parent>"
  (`Unit.withdrawn`: the spawn registry, the pipeline's `author_chain` and, for a kept turn still
  declaring them, the channel's guard read it). Work started under the old grant keeps running: an open
  link lands with its commit, a chain's queued links open and spend credit, children go on. A kept turn's
  declared set grows by `spawn` and `regrant` (`Unit._granted_since`), never shrinks (an enum it already
  declares keeps its old choices: residual). A narrowed grant does not cascade: a grandchild spawned under
  the old grant may hold more than its parent now does (work started under the old grant). A resume
  reads each child's latest seat file and replays the withdrawn tools from the `unit.regrant` lines
  (`Spawner._withdrawn_by_regrant`); an interrupted `regrant` is answered from the ledger
  (`guard.channel._interrupted_regrant`). Residuals: a kill between the new seat file and `seats.json`
  leaves the run unresumable ("changed outside the runtime"); one between `seats.json` and the
  `unit.regrant` line resumes on the new grant without its withdrawn replay or notice.
- **A message is for conversation, a job is for work** (main's ruling B1, row K6): a kept turn a text
  resumes stays read-only (`guard.channel.RESUME_CLOSED`, its `turn_end` running no checks), so
  `author_chain` there is answered where authoring happens (`guard.channel.RESUMED_AUTHORING`: a fresh
  turn, a job sent with `ask`, the holder's next task); a holder authors on request through a job,
  whose answer turn is fresh and fully checked.
- **The pipeline's layout** (CLAUDE.md §9.7 Kind B, ruling Q3): `author_chain` takes `coder_member` and
  `colead_member` (member names, null the first passing pair); `Chain.choose_layout(coder, colead)`
  checks the pair by vendor against the holder's own model member (`sandbox.review.select_pipeline_pair`:
  coder ≠ holder, co-lead ≠ holder, coder ≠ co-lead), stores it on `Chain.layout`, and its refusal
  (naming the pairs that pass) is `author_chain`'s answer, filing nothing; `_build_session` passes the
  layout's coder and co-lead member (`build_authoring_session(colead_member=)`); a link opened with no
  layout chosen takes the default pair. A chain given an injected author or co-lead (a benchmark's, a
  correlated measurement's) keeps them.
- **Groups** (§9 ruling: a holder may run several kind B groups): each open link is a `Group`, an
  instance named `<holder>/<call>` (the door's call id, `guard.turn.CALL`; `link<n>` for a direct
  advance; `.<k>` for the k-th group one call opens), recorded in the run's instance table
  (`Run.open_group`, kind `group`, one generation below its holder, not counted against
  `max_agents`), with its own session, link record (`analyst.tool.link_record` carries `group`) and
  address: its name, and `coder` while it is the only group open (`Pipeline.pick`; `coder` with
  several open is refused naming each). Row K5 opens every link whose `depends_on` links have ended
  at once (`Chain.open_ready`), so independent links run in parallel, each session in its own
  worktree, and land one at a time through the merge queue (`sandbox.merge_queue`); a dependent link
  opens when its dependency's link ends (committed or not: its state reaches the coder as a fact).
  The drive tools take an optional `coder` argument naming the group (`wait_for_reply` without it,
  while several are open, waits for the first coder with news: `execute_wait_coders`). The cut that
  drops closed links' transcripts waits until no group is open (it removes a contiguous tail), then
  cuts from the earliest closed link's mark. A group open when the run stopped is restored at the
  resume (row K8, below).
- **One credit pool per toolkit** (row K5, CLAUDE.md §9.7 Kind B): `ToolkitQueue(toolkit, cap, spent,
  sessions)`, kept by the run's table (`Run.queue(toolkit)`, cap `tool_author_cap` per toolkit per
  run) and handed to every holder's pipeline by `wire_unit` (a unit built outside the run's wiring
  gets its own, `default_queue`). A credit is spent when a link opens (`take`, then the holder's
  `pipeline.link.open {toolkit, group, brief_id, credits_left}`); a link whose coding program failed
  to start (its session's start raised, or the session reports `start_failed`: the reason
  `START_FAILED`) gives it back (`refund`, `pipeline.link.refund {toolkit, group, reason}`; ruling
  2026-11-28); a landing conflict spends none (the merge queue's). `Run.restore` replays every pool
  from those lines (`ToolkitQueue.replay`), so a resumed run re-spends nothing. `sessions` holds the
  sessions open on the toolkit; `lock_path` is the merge queue's landing lock. A turn's
  `TurnChainOutcome.author_budget` is the pool as the turn left it.
- **The exit rule binds every holder:** `Unit.validate` refuses `turn_end` while any group is open,
  whatever the report class (it left the pre-6a lead's `lead_rules` at row K4); the refusal is listed
  first, unheaded.
- **A link the run stopped in** (row K8; ruling 7; main's K8 rulings): a holder's turn the run stopped
  in takes back its chain from the ledger (`Chain.restore(rows, actor, turn)`, called by
  `Unit._seat_react` right after `open_turn` on a continued turn): the briefs its `author_chain` calls filed are filed again as they were
  (`filed_chains`: an answered call, or the call the run stopped in once a link line follows it;
  `_refile`, a brief its drafts restored kept), the links opened, the closed links' results and the
  last rationale come back, and in a turn that has not ended (`_turn_ended`) each link it opened that
  never closed (`stopped_links`) is restored at no new credit (`_restore_link`), by where its landing
  stood (`_landing_state` over the link's own lines, `data.group`): its last landing line an intent
  (or the landing after it) whose SHA the authoring branch holds (`merge_queue.on_branch`) → **adopted**
  (the session reopened at that SHA, `AuthoringSession.adopt`: the commit tail with its environments
  built from the commit's own diff; the link closed committed by code alone, `_close_restored`, its
  `commit` receipt minted once, `_commit_minted`); a `pipeline.land.queue` line with nothing after it
  (or an intent the branch does not hold) → **landed again** (`_land_again`: the tree restored from
  its last submission, the CI pipeline run again, the co-lead's recorded verdict carried only for the
  identical changeset, manifest hash and brief version, then `session.commit` through the queue; a
  landing that does not go through leaves the link open). Its CI run goes through `gate_stage`, so a passing
  infrastructure failure runs again in place, and one it cannot get past is told as the CI pipeline unable to
  judge the restored tree, uncharged; the landing charges the submission, and a give-back that counts it
  (`merge_queue.COUNTED_RETURNS`) writes a `pipeline.link.counts` line, so a second stop resumes with the charge;
  the `pipeline.link.reopen` line records the session's counters; else → **reopened**
  (`build_authoring_session(reopen=merge_flow.Reopen(base, patch, entry))`: a fresh worktree at the
  base persisted beside the ledger, the snapshot the link's last `authoring.snapshot.saved` line names
  applied, the coder told what its last CI run and verdict said, read off the ledger; its coder started
  again with `reopen(brief, note)`). Each link opens with the coder and co-lead members its
  `pipeline.link.open` line names (`_restore_layout`), its recorded number, and its mark where its
  opening call is answered in the rebuilt conversation (`_opening_mark`). Its counters come from its
  last `pipeline.link.counts` line (`record_counts`, written after each submit and rebuttal returns; a
  submission in flight at the kill is not charged, main's ruling Q1); the counters (`COUNTERS`) are
  `submits_used` and `debates_used` (module stage_retry: a stage retries its passing failures within the call,
  so no refund counters remain). Briefs filed and never opened
  wait again and every ready one opens. The holder learns each link's state in one runtime notice
  (`msg_id` `pipeline.restore/<turn>/<k>`); each restored link writes `pipeline.link.reopen {group,
  brief_id, toolkit, outcome, sha, counters}`; a drive tool's call the run stopped in is answered
  `INTERRUPTED_DRIVE` when its holder had links open (`guard.server.answer_interrupted`). A link that
  cannot be restored closes as a failed link (`_fail_restored`), its credit spent.
- **A holder its parent stopped** (row S4; plan `tmp_plan_subtree_stop.md` §2.5; ruling Q6): its pipeline
  stops as one node. At the stop's mark (`Spawner.stop`, nothing awaited) each coding group of the subtree
  whose link is open (`Spawner._open_links`) gets its `unit.stop` (actor the group, `open` ["its coding link
  on '<tool>' (brief spec<n>) is open"]) before its holder's; a group whose link closed earlier gets none.
  The holder's cancelled turn closes its chain (`Chain.close`, which reads `unit.stopped_by` before the
  run-ending arm) in a task of its own, shielded, so a second cancel (the run's `/stop`, the run's end
  reaching a close that outlived the stop's wait) leaves nothing half closed: `_close_stopped(by)` first
  closes again a link whose close the stop cut (`Chain._closing`: its group already gone, its session
  not closed), then closes each open link, oldest first, each in its own try (a fault recorded
  `analyst.tool.close_failed`, the others still closed), reconciled by the authoring
  branch (`_landed`: the session's `last_commit_sha`, else the SHA its landing's intent line names,
  `_landing_state`, when `on_branch` holds it; the merge queue waits out a fast-forward the cancel cut, so
  the branch is settled). A link whose commit is on the branch closes **committed** (`_close_landed`: the
  commit tail its landing did not finish, `AuthoringSession.adopt`, a fault in it a note; the brief locked
  by the commit; the holder's view not moved). Every commit of the turn (`Chain._committed`, SHA →
  session, kept by `_close_current` and `_close_landed`) then holds its `commit` receipt, minted once
  (`_commit_minted`): a stop can cut the `submit_for_review` call that would have minted it. A link whose
  coding program never started (`session.start_failed`) closes `start_failed` through `_close_current`,
  its credit given back, as every start failure (main's ruling). Every
  other closes **stopped** (`_close_unlanded`: the brief locked `link_end` and minted; result `failed`,
  reason "stopped by <parent> before it committed"; `analyst.tool.link_record` status `stopped` with its
  fact; the session closed, so its coder disconnected and its tree reset with the work saved as a patch,
  `Chain.patches`; its credit stays spent, no refund). Each link's `analyst.tool.authored` carries
  `stopped: <parent>` and is followed by the group's `unit.end` "stopped by <parent>" (`_end_group`,
  before its holder's). Briefs filed and never opened close unopened (stranded, the queue emptied). One
  `pipeline.chain.stopped {holder, by, groups, unopened, committed}` (`CHAIN_STOPPED`) records it, and a
  landed tool is announced (`announce`). No model is called and no cut applied. A link's open, from its
  `pipeline.link.open` line through its group's registration (`_spend`, `_open`: `run.open_group`,
  `build_authoring_session`, a `connect` that only records), never yields to the event loop (the
  program starts after, in the background drive), so no stop cancels a link half opened; pinned by
  `tests/test_subtree_stop_pipeline.py` (main's ruling: an await added there fails that test).
- **Whether a turn may author** (step 6a row S): every turn of a holder holds the pipeline (above);
  the target is its definition's grant, read per link (`pipeline_target`).

### A unit's turns by key, and its resume (`units/unit.py`, step 5 R2d; CLAUDE.md §9.7 Resume)

Design R1 §0: a caller that lost its place re-issues the same entry with the same key; the unit
answers from its own lines. Three lines, actor = the instance:

| Line | Written by | Data |
|---|---|---|
| `unit.turn.start` | `Unit._react`, before the turn's history opens (every turn: fresh, brief, resume, drive_authoring; not again for a continued turn) | `key, turn, action, args_sha256, task_receipt, runtime, base` (+ `toolkits`, role fields); `runtime` = `runtime_name(unit)`, the runtime its model member names and `driver_for` wires the driver from |
| `unit.turn.diverged` | `keyed_turn`, a key re-issued with other arguments (`KeyDiverged` raised) | `key, turn, recorded, given` |
| `unit.turn.end` | `Unit._react`, once the driver returned or raised (after the loop's end hooks; a cancel writes none: unfinished) | `key, turn, action, outcome, error_type` + `failure_data` |
| `unit.turn.result` | `keyed_turn`, after the role adapter (the commit point of a keyed call) | `key, turn, entry, outcome, state, result` or `raised`, a filed turn's `admitted` and `briefs` (`{id: {value, sha256}}`, row BR) |

`outcome`: `filed`, `unfiled` (returned without an accepted `turn_end`: the harness's own `LoopEnd`
kind; the role's entry raises on it, nothing composed), `failed` (a `UnitTurnFailed`), `exhausted`, `fault`
(a `HarnessFault` or any other exception of our code). `key=` on `run_brief` and the reviewer's
`route_turn` (one decorator, `keyed_turn`, outside `_one_turn_at_a_time`); `None` runs as
before (its lines carry `key: null`). A key's latest record decides:

```
 other arguments          → a divergence (arguments_sha256 differs from the start's): recorded, raised
 unit.turn.result         → the result rebuilt (Unit._from_result: the role's _result_value), or the
                            recorded failure raised again (recorded_failure: same class and words)
 start, no end            → unfinished: the entry runs again; run_turn continues the SAME turn id
 end, no result           → failed/exhausted/fault raised again (`_carried_by`: a hook no role
                            overrides since step 6a row S; credits replay from the pool's lines);
                            filed/unfiled answered from the record (reports
                            restored, locked when filed) and the entry's tail runs
 nothing                  → a fresh turn
 an account-wide failure  → an incident (ruling 2026-11-23): never raised again, the turn goes on
 a second caller          → awaits the first call's future
```

**Continuing a turn** (`Unit._from_record`; the door's replay in `Unit._continuation`, shared with a
continued resume, R2h): the turn's open calls answered through the
door's replay (`guard.server.open_calls` / `record_interrupted`), its open batch closed (`results_end`),
one user text (`RESTARTED_TEXT`, `+ RESTARTED_BACKEND` for an executing unit) recorded as
`<role>.<action>.restarted`; then the conversation rebuilt (`agents.history.turn_ledger`) into
`task.messages`, the session (task index from its seed or latest compaction, compactions, the produced
pins `_pins`), the drafts restored on the source (`guard.report.restore_reports`) and a
`Continuation` (counter steps, the drafts' versions) handed to `AgentRole._react_loop`, which seeds
the turn's state with those versions and starts the loop with `harness.loop.replay_counters`, so a
crash grants no budget. The continued turn's end and result carry its key and real outcome.
`_history_seed` returns nothing for a re-issued call (no fork); a holder's continued turn takes back
what its chain did (`units.pipeline.Chain.restore` over `recorded_chain`: links opened, closed
links' results, the last chain's rationale; a link in flight is restored, row K8). A driver whose `resumes` is false raises
`units.runtime.TurnNotResumable` before anything is written, and no result is recorded for it (a run
incident, not the unit's end).

**What callers read comes from the record** (main's ruling: a partial peer summary changes a result):
an analyst's `last_tool_results` are rebuilt for the whole turn by `roles.recorded_tool_results` (the

call's `tool_result` line with its `call_context`, the result receipt's text, and a failed call's own
`stdout`, the one field `guard.receipts.call_record` adds); its figure catalog takes the turn's
pre-crash figures (`_restored_source`); the librarian's `captures` take the documents the turn opened
(`_restored_source`), its `last_receipts` the result's `opened`; the reviewer's render is put back on
the caller's `ReviewerRender`. Each role records
its state (`_turn_state`: counters, catalogs) with every result; `Unit.restore(rows)` replays them.

**The kept turn from the record** (main's ruling: a restored unit answers out of turn): `restore`
reads it off the turn lines (`_restore_kept`: the last fresh filed turn, moved by its resumes, dropped
by a later unfiled fresh turn or a failed resume) as a stub; the first text that resumes it builds its
source (`_materialize_kept`: the role's `_brief_turn`, counters untouched, the record path aligned to
the filed turn's versions, its reports restored and locked, its scope admitting the result's
`admitted`), so a restored unit starts no process before it is reached.

**A resume the run stopped in** (R2h; user ruling: a unit the run stopped mid-turn resumes mid-turn):
`_restore_kept` also notes the unit's last turn when it never ended (`unfinished_turn()` →
`Unfinished(resume, turn, senders)`): a resume of the kept turn counts once its history began (the
texts it was shown are in it; `senders`: who sent them, from the `inbox.shown` of its turn and their
`inbox.put`s); a resume killed before anything ran is not one (its texts are still pending). Any other
unfinished turn is its caller's to re-issue by key. At the run's start `SeatRouter.restart` calls
`resume()`, which goes on with that resume whatever waits in the inbox (`_continue_resume`: the kept
turn materialized, `_continuation` on the resume's own turn (calls in flight answered, batch closed,
the restart said, drafts), the loop on its rebuilt conversation in the same turn id with its counters
and the set its last call declared; the kept turn moves to it as `_resume_kept` moves it). An SDK
unit's continued resume reopens the kept turn's session (`SessionDriver` looks the recorded session
up along the kept-turn chain, `_chain`). A seat stopped in any other turn is held busy
(`SeatRouter._busy`) until its caller re-issues that key (`keyed_turn` → `_reissued` clears it and
wakes the seat afterwards for what still waits, `_pending_wake`): a text reaching it meanwhile (a
restored child's re-delivery, a peer's message) waits in its inbox for the re-issued turn, never
resuming the earlier kept turn. Residuals (R2h review): a crash right after `_continuation` wrote its
lines writes a second "restarted" part on the next resume; a key re-issued in the gap between a turn's
end line and its result line runs the entry's tail again from the record (`_from_record`), resetting
what that tail resets; a seat whose stopped turn's key is never re-issued (a divergent pass is refused)
stays busy; a child's report put, then cleared by its parent's exhausted resume, then a crash before
`spawn.report` is delivered again (the cleared id is forgotten).

### The driver (`units/runtime.py`, step 3 DR3)

A unit's turns run on its driver, chosen by its model member's runtime (`RoleModelConfig.runtime`;
`Unit.driver`, built at wiring by `units.wiring.bind_definition`, closed with the unit processes,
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
- **Sessions on the ledger, and after a process death** (step 5 R2e; R1 §3; probe P12). The driver
  writes `session.open {turn, runtime, session_id, home, reason, tools_sha256}` (`SESSION_OPEN`)
  once the runtime reports a session's id through `SessionSpec.on_session` (Claude: the id it chose,
  before its CLI starts; Codex: the thread's, right after `thread/start`; `reason` `fresh`,
  `compaction` for a compaction's reseed, `resume`, `reseed`, `failover` (row AUTH: the session going
  on on the key after a refused login); a resume adds `booked`, `booked_through`, `injected`; a
  runtime naming its `credential` adds `credential` (`login|primary|fallback1`) and `billed`
  (`subscription|api`), names only), and `session.closed {session_id, home, home_bytes}` when it closed
  one. **The login (row AUTH):** both SDK runtimes start from `models.logins.resolve_credential`
  (`agent_launcher(credential=)`): Claude the token `CLAUDE_CODE_OAUTH_TOKEN` and no key variable
  (`KEY_VARIABLES` holds it, so the CLI's shell commands never see it); Codex a copy of the user's
  `auth.json` in the session's `CODEX_HOME` (`cli_auth_credentials_store="file"`,
  `forced_login_method="chatgpt"`), written back at close when refreshed. A refused login is
  `Failed(LoginRefused)` (Claude: `api_error_status` 401/403/429, `AssistantMessage.error`, a rejecting
  `RateLimitEvent`; Codex: `codexErrorInfo` `unauthorized`/`usageLimitExceeded`, its reset from
  `account/rateLimits/updated`, drained from the client's global notifications when the failed turn
  is read: the SDK's one reader thread queues it before the turn's completion), and
  `fail_over` goes on on the key: Claude reopens its session id in a new CLI process; Codex closes its
  app-server and goes on in a new one on a new thread carrying the old rollout's items (R2e's resume
  path; main's ruling B, since Codex 0.171 refuses a live API-key login under a forced ChatGPT login). A session's home is kept (`units.runtimes.session_home`, below). `SessionDriver.resumes` is
  true: a turn the run stopped in (`continuing=`, R2d's `Unit._from_record`) goes on in the last
  session the ledger records for that turn (`Runtime.resume`, its counters replayed and its drafts'
  versions taken as our loop takes them), opening on the restart text with no history; a kept turn
  a text resumes in a new process (the unit restored, its session not opened by this process) goes on
  in the last session recorded for its line of turns (the fresh turn that filed it and each resume
  of it, read off `unit.turn.start`'s `base.through`) and opens on the text. A session that cannot be
  reopened (none recorded, the runtime now another, a runtime without `resume`, or
  `SessionNotResumable`: its home or record gone, a refusal, an active writer) is recorded
  `session.reseed {turn, reason, session_id}` and a new session starts on the ledger's rebuild of the
  turn (`SessionSpec.history`, the restart text or the woken text opening it), `reason: reseed`:
  never a silent fresh start. `resume.no_session` stays for a kept session this process opened and
  closed. The resume passes the recorded line plus `answers` (call id → the interrupted answer on our
  record, every `tool_result` line marked `interrupted`), `unfinished` (book what the dead process
  streamed), `booked_through` (what the session booked by its last line: a resume's, or its close's,
  `session.closed` recording the runtime's mark, so a /stop then a resume books nothing twice) and,
  for a turn the run stopped in, `tail` (`_tail`: the ledger's last request's calls, their answers,
  the texts shown after them), so the reopened session holds exactly the ledger's conversation (a
  request the ledger never recorded is cut; every call carries the ledger's answer). Also reseeded,
  recorded: a turn whose last request holds no call; a kept turn whose resume died mid-way
  (`_stale`: its session holds a turn the ledger's kept conversation does not); a door tool list whose
  hash differs from the session's (`tools_sha256`, the door's list). Before the first request after a
  restart our compaction's trigger reads the rebuilt context (`_compacted`; a death mid-batch skipped
  the check our loop makes at an iteration's top): when due, the conversation is compacted in place
  (our adapter's fork, no session up yet) and a session starts anew on the record (`session.reseed`).
  The SDK's own compaction stays off or deferred (§9.12).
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
  the turn has sent that interrupt (`DrivenTurn.interrupt_sent`, bounded by `runtime_interrupt_timeout_s`).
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

**Sessions across processes** (step 5 R2e; probe P12, live `logs/dev/r2e/`). The session id is ours
(`uuid4`, `ClaudeAgentOptions.session_id`), reported through `SessionSpec.on_session` before the CLI
starts (a compaction's reseed takes a new one, `reason: compaction`); a fork clears it
(`session_id=None` beside `resume` + `fork_session`). The CLI starts in a stable host folder (the
unit's own when it writes one, else `jail.private_tmp("agent-cwd", ...)`, outside the jail), so the
transcript `<home>/.claude/projects/<cwd>/<id>.jsonl` is found again. `resume(spec, session)`: the
transcript missing is `SessionNotResumable`; with `unfinished`, the requests the dead process streamed
past the last booking (`booked_through` of an earlier resume of the session; each request once by
message id, the CLI's synthetic answer skipped) are priced and booked (`_book_transcript`); then a CLI
process with `resume=<id>` and no `session_id` (the SDK refuses both), which pairs a dangling call
with its own interrupted answer at load (P12); a CLI that does not start is `SessionNotResumable`.
With `tail`, the transcript is first made to end as the ledger's turn does (`_rewrite_tail`: cut after
the entries of the ledger's last request; each of its calls answered in call order, the CLI's own
result entry when the call returned and the ledger's answer is no interrupted one, else an entry of
ours shaped as the CLI writes one with the ledger's text, a tool's own answer included; then the texts
the ledger showed after the batch), so the CLI's generic interrupted answer never replaces ours and a
request the ledger never recorded never reaches the model. `booked_through` (the last request a result
or a close booked) is what `session.closed` records. `close` keeps the home (the launcher's folder
goes); each start prunes it to the transcripts (`transcripts`: `.claude/projects/<cwd>/<id>.jsonl` and
its `<id>/` folder, no project `memory/`; `units.runtimes.prune_home`), so a new process starts as on
a fresh home.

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
  `NATIVE`): `read_file` → `Read`, `Grep`; `web_search`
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
  half `runtime_interrupt_timeout_s` (15 s: the driver's own wait, so the CLI is interrupted before the driver gives up) the CLI is interrupted. With none, the CLI is interrupted at once.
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
- **Cost.** Each `ResultMessage`'s cumulative `total_cost_usd` (Claude Code prices every request
  itself, its side requests and cache lifetimes included) goes to the run's meter as a delta
  (`record_session_total`, one key per session process). Requests a process streamed and no result
  reported (a process that died, a close mid-turn, a dead process's transcript) are priced by litellm
  from their usage (`models.providers.anthropic._anthropic_usage`), one `cost.call` each.
- **Size** (U1, user ruling 2026-12-02: the unit reads its runtime's own figure). `context_size()` asks
  the CLI for its own context figure (`get_context_usage`, a control request it answers while a call is
  held at `PreToolUse` or inside the door's handler: probe 2026-12-02, `totalTokens` 3,950 = the
  request's `message_start` input + cache read + cache write), within
  `orchestration.yaml` `runtime_context_usage_timeout_s` (10 s, `env.runtime_context_usage_timeout_s`); the driver asks it as it reads each request. Without an answer the request's own reading
  stands: `ModelResponse.prompt_tokens` from its `message_start` usage (never the final usage, which
  sums every pass of a server-side loop).
- **Compaction (row CX).** The CLI's own is off; ours (`units.runtime.session_context`) takes its
  sections from `fork(instruction, schema)`: a CLI process of its own on the session's options with
  `resume=<session_id>` (from `init`) and `fork_session` (the session itself untouched; the CLI reads
  its transcript `<home>/.claude/projects/<cwd slug>/<session_id>.jsonl`), `tools=[]`, no MCP server,
  no hook, `output_format` the schema's JSON schema; the answer is the result's `structured_output`
  (`None` when it holds none, so the compaction asks once more; the provider's error, a broken stream
  or `runtime_fork_timeout_s` raise), its cost under a key of its own. Measured live
  (`logs/dev/cx/fork_cache_probe.md`, 2026-11-22): the fork reads none of the session's cache with
  `tools=[]` or with the session's tools kept and denied (the CLI's `StructuredOutput` tool changes
  the tools block either way), and the API takes the history's `tool_use` for undeclared tools. `reseed(history)` ends the CLI process and starts a new one on the
  same options, `history` going in before the next `send`'s text as a new session's does (the same
  seeding path); the cost key is new (a new process's cumulative figure). `transport` may be a
  factory `(options) -> transport`, called for each process (tests).

### What the SDK runtimes share (`units/runtimes/__init__.py`, step 3 rows AC, AO)

- `BASIC_TOOLS`: our tool names a runtime's own basic tools replace (ruling R6): `read_file`,
  `web_search`, `web_fetch`, `mcp_builtin_bash_exec` (read from
  `TOOL_SETS` and `EXECUTION_TOOLS`). Each runtime's `omit`; the door omits those the unit holds through its basic sets (`basic_tools`).
- `agent_jail(unit, *, label) -> AgentJail(policy, home, cwd)`: the runtime process's jail,
  `jail.unit_policy(kind="agent")` over the unit's reach (`units.wiring.unit_reach`, which makes the
  runtime-owned folders first: its `read` and `write` read, its `write` writable, its declared
  toolkits read-only on top), its unit's `/tmp` (`units.wiring.unit_tmp`, shared with its REPL and
  shell), its home (`session_home`, seen at `/home/ar`), network on. `cwd` (a path inside the jail):
  its own folder when it writes one, else its home. The run is `unit.monitor.run_id`, the instance
  `unit.agent_key`; outside a run it raises.
- `session_home(run_id, instance) -> Path` (step 5 R2e, ruling 2026-11-23: the run folder):
  `<run folder>/.sessions/<instance>`, mode 0700, every session of the instance runs in it and it is
  kept at close (Claude's transcript, Codex's rollout and state). `SESSIONS_FOLDER = ".sessions"`: no
  instance path segment may start with a dot (`units.run`), so it lies in no unit's own folder, a
  unit's only write place; a reach reading `run` or `runs` (reviewer, every analyst) shows it
  read-only. Measured per session (R2e probe): Codex 2.6 MB (SQLite state, logs and thread history
  with WAL files, the rollout), Claude 0.24 MB.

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

- **Sessions across processes** (step 5 R2e; ruling main 2026-11-23). The thread id is reported
  through `SessionSpec.on_session` right after `thread/start` (`reason` the spec's, `compaction` for a
  reseed's new thread). `resume(spec, session)` reopens a recorded thread as a NEW thread started with
  raw events: Codex 0.171 takes `experimentalRawEvents` only on `thread/start`, and a thread reopened
  with `thread/resume` frames every request late (measured: +5 s per door call, a response's calls
  counted apart). The new thread carries the old rollout's Responses items in order (`_rollout_items`:
  messages, reasoning, calls and outputs; Codex's own developer message left to the new thread), then
  for a turn the run stopped in, cut to the ledger's turn (`_ledger_tail`: through the last call item
  of the ledger's last request; each of its calls answered as the ledger answers it, Codex's own
  output kept only for a call that returned and was not interrupted; the texts shown after it), else
  the door's interrupted answer for each call the rollout shows without its output; injected with
  `thread/inject_items`; the old thread is left as it ended. With `unfinished`, the responses past
  `booked_through` (the responses its close booked) are booked from the rollout's
  `token_usage_record` (one per response); with no count recorded none are, since each response was
  booked as it ended. A missing rollout or refused items is
  `SessionNotResumable`. Measured: the items read as the same conversation, framing intact, the first
  resumed request a cache miss (Codex keys the cache by thread), later ones hits. `close` keeps the
  home (the launcher's folder goes); each start prunes it to the rollouts (`rollouts`), so an
  agent-written `config.toml`, `AGENTS.md`, hooks, rules or memories never reach the next process.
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
  ...)`); `close` removes it and keeps the session's home (its `CODEX_HOME` inside), pruned at the
  next start to the rollouts, so no session starts on what an earlier one wrote there (a
  `config.toml`, hooks). Login with the API key, held in memory
  (`cli_auth_credentials_store="ephemeral"`: no `auth.json`); the shell's environment excludes the
  door's token and the key (`shell_environment_policy`, the shell snapshot off: it replayed the
  process's environment past the policy); start, sign-in and the first thread are bounded by
  `codex_start_timeout_s` (120 s). A member's `base_url` is `openai_base_url` for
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
  a reseed (the old thread's) and the close (bounded by `codex_clean_timeout_s`);
  `definitions` (`NATIVE_DEFINITIONS`) records them on each `model_turn`. Our tools are the door, `DoorHttpServer` named `guard`, minus the unit's basic tools (`basic_tools(definition)`; the gate's `omit` is the turn's door's omit only, so the librarian keeps its literature `web_fetch`); its
  `tool_timeout_sec` is `door_timeout_s(unit)`: the longest toolkit call ceiling, the sandbox default
  or the longest `wait_for_reply`, plus `door_media_margin_s` (600 s) for the result's media step.
- **Requests.** One model response is one `Request`, holding every call it made. The thread starts
  with raw events on (`experimentalRawEvents`, the SDK's `experimentalApi` default): each output
  item of the response (`rawResponseItem/completed`: assistant text, `function_call`,
  `web_search_call`) adds its text or call (`_raw_call`: the door's under their bare names, the
  shell as `commandExecution`, the resource tools as `codex.<tool>`, the web search as `webSearch`),
  and the response's end (`rawResponse/completed`, with that response's usage) emits the `Request`.
  That end comes before the response's calls drain, while `thread/tokenUsage/updated` comes only
  after they ran and a call's item may start on either side of it (measured on 0.171), so neither
  frames a request. A runtime call's result that completes before its `Request` is out waits for it.
  The response's end also books its cost, once (below); the usage update only reports the window. A call's output item
  (`function_call_output`) is the runtime call's result and marks the call recorded. A door call
  whose item started with no end of its response within `codex_response_grace_s` (5 s; a provider stream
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
  (`DrivenTurn.interrupt_sent`, bounded by `runtime_interrupt_timeout_s`): a call the model put after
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
- **Cost and size** (U1, user rulings 2026-12-02). Each response is booked once, at its
  `rawResponse/completed`, from OpenAI's own usage object Codex carries there
  (`usageMetadata.metadata`, its cache-write lifetimes included; probe 2026-12-02), priced by litellm
  under the unit's model role (`record_call`; `models.providers._responses.codex_response_usage`, the
  one Responses mapping); never from `thread/tokenUsage/updated`, a snapshot Codex also sends after a
  compaction, an overflow and a usage-limit error. The `Request`'s size is that response's
  `input_tokens`, cached and written tokens inside it, counted once (`ModelResponse.prompt_size` over the one
  mapping); the trigger
  adds its estimate of what was appended since. Codex's own compaction figure is only partly exposed
  (`last.totalTokens`, output included), so it is not read.
- **Compaction (row CX).** Ours runs in Codex's own order (LV2 ruling 2): the driver hands back the
  counted request's held results (`harness.driven.DrivenTurn._compact`), `settle(call_ids)` waits
  until Codex recorded each output of the calls that record one (its function calls, the door's
  included; a hosted web search records none) (`codex_settle_timeout_s`, a give-up recorded as
  `<role>.session.outputs_not_recorded`), then the interrupt, so the fork reads the real results, never
  an interrupt's "aborted"; a request Codex starts meanwhile counts for nothing (`compaction_dropped`).
  A fork's thread carries no raw events (Codex 0.171 takes them only on `thread/start`; probe
  2026-12-02), so the fork's responses are booked as the change each of its usage updates makes to the
  thread's cumulative usage (`_total_change`, from the thread's last reported total, `_totals`; a
  fork inherits it, probe 2026-12-02): a report Codex repeats (a usage-limit error) adds nothing, as
  does an overflow, which zeroes the counts (Codex's `TokenUsageInfo::fill_to_context_window`); LV2
  ruling 3, main's ruling B4.
  Codex's own cannot be switched off: `compacts_at` is
  `OWN_COMPACTION_SHARE` (0.9) of the window Codex last reported (`modelContextWindow`), where ours
  (`units.runtime.session_context`) ends the unit's window, so our forced trigger fires below it.
  `fork(instruction, schema)` forks the non-ephemeral thread (`thread/fork`, ephemeral; the thread
  untouched) and runs one turn there with the schema as its strict `outputSchema`; the answer is its
  last agent message, parsed (`None` when it does not parse: asked once more). The fork runs no tool
  of ours: the door answers its calls `NOT_RUN_IN_FORK` (`_Gate`) and the turn goes on; a call of
  Codex's own (its shell) starts before Codex says so, so it ends the fork turn at once (its
  background commands cleaned) as no answer; a failed turn or `runtime_fork_timeout_s` raises.
  `contextCompaction` items count on `own_compactions` (the driver records each and runs ours).
  `reseed(history)` starts a new thread on the start's parameters with `history` injected
  (`_seed_thread`, the path a new session's history takes), first ending an old turn still running
  (one that did not stop for the compaction in time: interrupted, its background commands cleaned).
  A `Request` carries its response's own usage, so no `Usage` event follows it.

### The co-lead (`units/colead.py`; row C1, module unit_repl; user correction and main's rulings 2026-12-04)
The coding pipeline's decorrelated reviewer is a regular MTA unit serving the pipeline, never a node of the
team: the run-only definition `colead` (`config/units/colead.yaml`: model role `analyst_colead`, prompt
`analyst_colead.md`, report kind `verdict`, judged by the `verdict` class's jobs; tool sets `[read_file]`,
`execution: true`, `toolkits: []`, reach read `[submission, software]`, write `[own]`, no store,
`network: false`, `environments: all`; no grant).
- **One instance per coding link**, `open_link_colead(holder=, number=, member=, target=, table=, call=,
  run_id=, author_provider=, reopen=) -> LinkReviews`, called by `Chain._build_session` through
  `Chain._open_colead` when the link opens on a holder unit's chosen layout (a chain given an injected
  co-lead or a correlated measurement keeps `sandbox.review.make_review_hook`): name
  `<holder>_l<n>_colead` (`colead_instance`; `n` the holder's n-th `pipeline.link.open` of the run), its
  seat file written (`units.seats.add_seat`, the template with `model: analyst_colead/<member>`) or read
  back at a reopen (written then when it never was), recorded on the instance table as the holder's member (`Run.open_member`, kind
  `member`: in `subtree` and `teardown_order`, counted in no cap; `spawned_instances` skips its
  `unit.spawn`, so a resume never wires it as a child), opened on the ledger (`unit.spawn` with
  `parent` the holder, `call` the group's segment, `model`, `runtime`). Off the channel (no router), so no
  `list_peers` names it. It ends with its link (`Chain._end_colead`: `unit.end` "its link closed", "its
  link did not open", or "stopped by <parent>" first in a stopped holder's close, before the group's end).
- **Each review a fresh keyed turn** `review/<k>` (`LinkReviews.__call__`, the session's `ReviewHook`;
  `next_key` counts the unit's review keys): its task (`review_task`: brief, diff, CI report,
  `submitted_tree`, the prior verdict and rebuttal, and `ci_store` when the tree holds a store tool)
  minted as its input receipt; `AnalystColeadAgent.review(task)` runs `Unit.run_turn` over
  `Unit.execution_source` with a `VerdictDraft` workspace and returns the filed `ToolReviewVerdict`, else
  raises `roles.VerdictUnfiled` (a budget spent, or a stop without `turn_end`). At the turn's start
  (`LinkReviews._begin`) the place `submission` is bound to the tree (`units.reach.bind_submission`) and
  recorded on `unit.turn.start` as `reach: {submission, base}` (`Unit._turn_start_fields`); its opener
  over that reach, a registry of its shell's tools only (`_ReviewRegistry`: no toolkit tool, what it runs is
  navigation; its shell's root, `root_of`, the submitted tree), an unstarted `PersistentSandbox` carrying its shell (no REPL: a REPL pins a toolkit view at a commit,
  the base, never the submitted tree; main told). The shell (`_ReviewShell`) starts once, at the turn's
  first shell call (a start that fails raises `ShellStartFailed`: the review turn's recorded failure, answered to the holder as `VerdictUnfiled` stop `infrastructure`, no submission spent; main's ruling, row C1-fix), jailed over the reach without network, the tree read-only and on its `PYTHONPATH`; its server runs in
  the toolkit's default environment (`SandboxSettings.environment`, which carries the server's own `mcp`, as
  every unit's shell does) and each `bash_exec` in the changed package's environment
  (`_package_environment`, set as the sandbox's `use_env` state `shell_environment` when it differs; the
  backend wraps the command there with the submitted tree on `PYTHONPATH`, `react._in_environment`; a
  `use_env` with no name returns the shell to the default, accepted; row CS1); the choice and its reason
  (`_package_environment` returns both: `package environment` (`(the toolkit's default)` when the package names it), or the default because no package names an
  environment, packages name several, the named `ar-<env>` is not built in this run, or the change could not
  be read) are recorded at the turn's start (`colead.shell_env {env, reason}`, actor the instance) and told in
  one line of the turn's instructions beside the submitted tree, never in the minted task (review F5); a tree holding a store tool first starts a
  throwaway CI store (`store.ci.CIStore`, the brief's validation records copied in, its socket folder
  bound, its relay plugin in `/tmp/ar-ci-plugins`, `AR_CI_PLUGINS`). The shell's start and close run in one
  host task of its own (`units.wiring._host_shell`, its `_make`/`_client` handle shape; row CS2: an MCP
  client's cancel scope is left by the task that entered it): the CI store (held before its start), the
  plugin file and the client built in a thread, the client started under `shell_start_s`, held until
  `_ReviewShell.close`, then shut down and the store stopped, all in that task; `close` sets the stop, cuts a
  start still under way and awaits the task shielded; a cut start waits for its build thread to return before
  the store stops (a cancel leaves a `CIStore.start` running in its thread; review F3). At the turn's end (`_end`) the
  shell and its CI store stop, the opener closes, the shell's home and the unit's `/tmp` are removed and
  the place is unbound; a cleanup fault is recorded (`colead.cleanup_failed`), never raised over the turn's
  verdict. `LinkReviews.close` closes the unit's driver too (an agent runtime's kept session). Measured: a
  review with a CI store and one shell call, 2.2 s.
- **Resume**: a review turn is never continued; the link's reopen (row K8) calls `open_link_colead(...,
  reopen=True)`, whose `close_interrupted` reads the unit's turns back and writes `unit.turn.end`
  outcome `interrupted` on each the run stopped in; the next review runs under a new key.
- `standalone_reviews(unit, target=, monitor=, author_provider=, allow_correlated=)`: reviews outside a
  run's pipeline (a hand-built session, a benchmark; `make_review_hook`), the unit wired in its monitor's
  run (else a fresh id) as instance `analyst_colead`, without a seat file or table.

### The overseer (`units/overseer.py`; user rulings 2026-11-30, 2026-12-05; main's rulings D1–D7)
A unit in every run that judges how work is cut, never what agents do. It reviews `spawn` only: an `ask`
is like a message, anywhere to anywhere, the honest path to a citable value (user ruling 2026-11-30), and
a `regrant` is never reviewed. **Always on** (row ON, user ruling 2026-12-05, option A): no switch; it
reviews every spawn the grants and caps let go, so a fixed team (no seat may spawn) never calls it, and a
run in which nothing spawns pays nothing for it (no process, no model call). `run.start` records
`overseer: true`; a resume runs as its launch recorded, so a run launched before row ON (no key) resumes
with no overseer seat, gate or line.

```
 spawn(definition, name, brief, grant)              (ask, regrant: never reviewed; rebrief: told, overseer.notice)
   │ the run's rules first: grant, grant_problem, the caps (Run.check_spawn, D4)
   ▼
 Overseer.review(caller, call, definition, brief, grant)  ── Spawner.overseer (None: no gate)
   task = review_task(the spawn, its name, the re-briefs since the last review) + team_view(spawner, ledger rows)
   overseer.request {key, from, call, definition, grant, task_receipt}
   OverseerAgent.review(task, key=overseer/<caller>/<call>)   keyed turn, own task, the run's context
     └ write_report / edit_report / turn_end over an OverseerVerdict draft (class overseer_verdict)
   overseer.review {key, from, call, definition, grant, verdict approved|rejected|failed, reasons, cost_usd,
                    compaction_cost_usd[, error][, resumed]}
   ▼
 approved → the spawn goes (caps checked again at creation; the call's tool answer unchanged)
 rejected → Review.answer(): "spawn was not approved by the overseer … Its reasons: … Revise the brief or the grant and call spawn again."
 no verdict (its turn failed, its model erred) → "spawn was not run: the overseer's review of it ended without a verdict (…)"
```

- **The seat.** `OverseerAgent` (a `Unit`, definition `config/units/overseer.yaml`, model role `overseer`,
  prompt `prompts/overseer.md` read alone: no `conventions.md`, it cites nothing and holds no channel). One
  per run, built and wired by `graph.runtime.wire_seats` (`overseer=False` only for a resumed run launched
  without it): its seat file seeded with the others from its template, unedited, wired by `wire_unit`
  with no router (off the quick channel: no unit messages or asks it), opened on the ledger, never started
  in the spawn registry (counted in no cap, holds no spawn right, asks and is asked nothing), held as `Spawner.overseer`
  (`Overseer`). It runs no process (`execution: false`, its opener never read) and calls no model before
  its first review; its lines at launch are its seat's (`unit.seat`, `unit.spawn`), at the end `unit.end`. Never spawnable: no grant may name it (`definitions.RUN_ONLY_DEFINITIONS`, refused by
  `resolve_problems`, so at launch, at a seat file and at a spawn). Its member runs on our own loop (the
  shipped member; an SDK member is untested).
- **A review** is one keyed turn (`OverseerAgent.review(task, key=)`, action `hand_out`, its lines
  `overseer.hand_out.*` apart from the gate's `overseer.review`): no tools but the report tools (its
  source declares none); its task is plain text, the spawn then the team as it stands
  (`team_view`: every unit of the run's instance table, i.e. instance, definition, parent and depth,
  its grant, its state (a child's from the registry: working, filed its report, failed; a starting
  unit's from its turns), the brief or task it works on (a child's `spawn.task` brief, a starting unit's
  latest turn's task receipt, read from the ledger, each cut at `VIEW_TEXT_CHARS`), then the open jobs
  with their briefs; ⟦ ⟧ printed as brackets; the spawn's own brief is shown whole; the new unit's name;
  the re-briefs and stops since its last review, `rebrief_notices(rows)`: each `overseer.notice {from, to,
  key, task_receipt}` (a `rebrief`) or `{from, to, kind: "stop", stopped}` (a parent's stop of its subtree,
  row S1) after the last `overseer.request`, written by `Overseer.notice`, which runs no turn and asks no
  verdict, user ruling 7; a child's brief in the view is its latest `spawn.task`, a stopped child's state
  "stopped by <parent>"). Its conversation
  carries across reviews through the seat's history seed (our compaction bounds it). The turn runs in a
  task of its own, in the run's context captured at wiring (its cost meter), cancelled with its caller.
  One review at a time, the whole of it (`Overseer._lock`: the view, the request line, the turn and the
  review line), so a queued spawn is judged on the team the one before it left (review E3 A4).
- **Its verdict** is an `OverseerVerdict` (`approved`, `reasons`) filed through its own `turn_end`, report
  class `overseer_verdict` (`orchestration.yaml` `report_jobs`: `overseer_written` (parse: written, no
  ⟦ ⟧), `overseer_rules` (route: approved set, reasons written)), as the co-lead's verdict is.
- **Failure.** A review that ends without a verdict is that spawn's honest failure, answered to the
  caller, never an approval; an account-wide failure, `TurnNotResumable`, or `FAILURE_LIMIT` (3) reviews
  failed in a row (a verdict resets the count; main's ruling C3: the gate on every spawn failing hits
  every agent) also stops the run (`RunControl.fail`, a run incident, resumable from the shell).
- **Cost** (`cost_usd` on `overseer.review`): the `cost.call` lines of the overseer's model role from the
  review's request line to the next request (the lock makes each that review's alone); of them,
  `compaction_cost_usd` those before the review's turn started: the fork compacting its earlier reviews
  into the turn's seed (main's ruling C6).
- **Its model** is the `models.yaml` role `overseer` (its first member; `--seats overseer=` switches it in a
  test session), its caps `orchestration.yaml`'s; its seat takes no edits (row ON: the seat edits of main's
  ruling C4 went with the launch switch that carried them).
- **Resume** (D5). A stopped keyed turn holds its seat busy until its key is re-issued, so the overseer's
  reviews are restored by the spawn registry (`Spawner.restore` → `Overseer.restore`: the unit's turns,
  every request key taken, a request without its review pending) and re-issued at the start
  (`Spawner.resume_children` → `Overseer.resume`): the task read back from its receipt, the overseer's
  record answering a turn that ended or its turn going on in its own id; a request whose turn never
  began is closed with no turn (`failed`, "the run stopped before its review began"; review E3 C1); the
  verdict recorded with `resumed: true`; the spawn is not performed (the caller's interrupted `spawn` was
  answered from the ledger: no child was created). A new review waits for those re-issues first. A spawn
  whose verdict is recorded is never reviewed again.
- **What each definition is for** reaches the overseer in its team view: the definitions a unit of the run
  may spawn (`spawnable`: every grant's `spawn` over the instance table), each with its template's
  `summary`; the prompt names none.

## Interfaces / Contracts
- `launch_seats(seats)` (a context manager) and `launch_definitions() -> dict[str, UnitDefinition]`
  (step 6a row S, main's ruling): `run_research` holds the launch's starting seats (instance ->
  definition, edits applied; `graph.runtime.check_seat_topology`'s answer) around its preflight, in a
  context variable; `launch_definitions` is every template by name and, inside, each seat as `seat
  <instance>`. Read by the launch checks reading grants, toolkits and stores: `unit_definitions`'
  grant and environment names, `author_reviewer_decorrelation`, `toolkit_grants`, `toolkit_stores`,
  `pdf_pager` and `check_unit_runtimes` (`coder_harness_supported`).
- `load_definitions(directory=None) -> dict[str, UnitDefinition]`: every `*.yaml` in `directory`
  (default `units_dir()`), keyed by name. Raises `DefinitionError` for an empty folder or any file
  that fails; the message starts with the file's path and names each failing field
  (`tool_sets: unknown name 'x' (known: …)`, `validators: Extra inputs are not permitted`,
  `caps: Field required`). The declared toolkits are the bound toolkit contract's
  (`toolkit_contract.toolkits()`, C3), read once, only when a definition names a toolkit. Every team
  unit executes (user ruling 2026-12-04 1): `execution: false` is refused (`execution: false, and every
  unit of the team executes; …`) outside `RUN_ONLY_DEFINITIONS` (the overseer); the schema refuses
  `execution: true` with `toolkits: []` and `reach.stores` without `execution`.
- `load_definition(path) -> UnitDefinition`: one file at any path, same checks (its `name` is its
  stem); a seat's own file is read by `units.seats.read_seat` (its stem is the instance's name).
- Reach checks at load: an unknown place (`reach.read: unknown place 'x' (known: …)`), a read-only
  place under `write` or `own` under `read`, a place named twice, a store no `stores:` entry declares
  (checked only when the configuration declares stores: a run without stores issues no keys), more
  than one store, a role other than `reader`/`producer`; `network: false` beside
  a `NETWORK_TOOL_SETS` set or a store on an executing unit; `environments` (non-empty or `all`)
  without `execution`; the `retire` tool set with no store in `reach.stores`.
- `resolve_reach(definition, *, run_id, instance) -> Reach(read, write, stores, network, environments)`
  (`units.reach`): the instance's folders, each once, in place order, then its own toolkits'
  checkouts; `stores` as `(store, role)` pairs, as the definition holds them (hashable); `network` as
  the definition holds it; `environments` `all`, or the names it lists followed by each of its toolkits'
  `ar-<default_env>` (row T1's F4) (`Reach`'s defaults, `True` and `"all"`, are what a unit
  held before step 5, so a test's hand-built reach keeps today's behaviour). An instance named
  `<name>` resolves `own` to `runs/<run>/<name>/`.
- `units.run`: `Run(max_agents, max_depth, scope, instances={}, author_cap=3, queues={})`,
  `Run.from_config(config=None)` (also `tool_author_cap`),
  `Run.start(definition, *, instance) -> Instance`, `Run.spawn(parent, definition, *, call) -> Instance`
  (`parent` an `Instance` of this run or its name), `Run.restore(rows, definitions) -> list[Instance]`
  (step 5 R2g: the spawned instances replayed from the ledger; row K5: every toolkit's pool too),
  `Run.queue(toolkit) -> ToolkitQueue` and `Run.open_group(holder, call) -> Instance` (row K5),
  `spawned_instances(rows)`, `queues_named(rows)`, `Run.instances`; `Instance(instance, definition,
  parent, call, depth, max_agents, max_depth, kind="unit")` (frozen; `kind` `group` with
  `definition` `None` for a kind B group); `SpawnRefused(rule, message)` (`.rule`); only `unit`
  instances count against `max_agents`.
  `units.reach`: `RunScope(read, write, network, environments)` (frozen; place and environment names),
  `run_scope(config=None)`, `reach_beyond(spec, scope) -> list[str]`.
- `RUNTIME_PLACES` (`run`, `runs`, `papers`, `own`) and `make_runtime_roots(definition, *, run_id,
  instance)` (`units.reach`): the reach folders the runtime owns, made before a unit's processes start
  (`units.wiring.unit_reach`), since a jail binds a root only if it exists when the process starts.
  The others (`toolkits`, `software`) are not the runtime's: each must exist at launch (the preflight
  checks the toolkits); one made later stays unbound in a process already running.
- Reading another toolkit's checkout is navigation (D11, 2026-12-04): the `toolkits` place reads every
  declared toolkit's source, and running another toolkit's tools stays refused by owner
  (`Unit.granted_tools`); `check_reach_excludes_other_toolkits` and its preflight item are gone. The
  `runs` place holds the coding pipeline's authoring worktrees (`<run>/authoring`), which an analyst
  reading `runs` can read (navigation).
- `check_reach_excludes_repo(definitions=None)` (`definitions` by name or instance, default the templates; the seats' check passes the seats): the launch preflight item `reach_excludes_repo` (after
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
  contract): every report class's jobs resolve (`check_report_jobs`), `load_definitions()`, and a
  definition for each role class (`reviewer`, `librarian_io`, `analyst`), else `DefinitionError`; then
  each template's and starting seat's grant and environments (`launch_definitions`).
  Each unit's wiring (`units.wiring.bind_definition`, called first by `wire_unit`) loads its
  definition too, so a bad definition fails at launch, never at a seat's first turn.
- `units.seats`: `seats_dir(run_id) -> Path`; `record_path(run_id) -> Path`; `seat_definitions(templates,
  edits=None, *, classes=None, members=None, children=None) -> {instance: UnitDefinition}` (`children`: each
  seat's starting children by instance, read by the pipeline target check; raises `SeatError`: an unknown
  seat, an unknown or `name` field, a value that does not validate or resolve, and what the templates'
  launch checks refuse, each naming the seat and the field); `seed(run_id, definitions) -> {instance:
  Seat}` (writes each file, replaced whole, then the record); `read_seats(run_id, instances) ->
  {instance: Seat}` (against the record); `topology_definitions(topology, config=None, *, classes=None,
  members=None) -> {seat: UnitDefinition}` (row 6a T1; a `schemas.topology.Topology`'s starting seats in
  order; raises `SeatError` naming the seat and the field: a definition that is no team definition of
  `config/units/` (the run's own `overseer` included), a cap above the run's `orchestration.yaml` value, a
  receipt source (its `source`, else its name) another seat mints under or the run reserves, an edit `seat_definitions` refuses, and what `Run.start`
  refuses for a starting unit under the topology's caps and the run's scope (its grant's caps, its reach,
  the seat count); no grant is compared with its parent seat's: the starting seats are the human's
  spawns, main's ruling); `read_seat(path, *, sha256=None) -> Seat` (refuses a changed
  file when `sha256` is given).
- `resolve_problems(definition, toolkit_names=None) -> list[str]`: every name of a definition that
  does not resolve (the loader's checks without the stem check), the seat files' check.
- `toolkits_reached(definition, *, children=(), templates=None) -> dict[str, tuple[str, ...]]` (main's
  ruling on row E1's F4, 2026-12-04): the toolkits a unit reaches, each valued by who runs it: its own
  `toolkits` first (valued `()`), then those a child runs (`children`: definitions as their seats hold
  them, named by `name`, or a mapping instance -> definition, named by instance) and those a template its
  `grant.spawn` names runs (`templates`, default `load_definitions()`), each valued by the names running it;
  a declared toolkit no reachable unit runs is left out. The one set `pipeline_target_problem` and the
  analyst's turn catalogue (`AnalystAgent._catalogue`) read.
- `pipeline_target_problem(definition, *, children=(), templates=None) -> str | None` (row 6a D2): why a
  holder's `grant.author_tools` target serves no unit: the target is not in `toolkits_reached(definition,
  children=, templates=)` (its `children`: definitions as their seats hold them: its starting children at
  launch, its live children at a regrant). The refusal, read by the unit setting the grant, says what the holder, the definitions it may
  spawn and its children run, and names the definitions running the target (or says none does). Called by
  the launch's seat checks (`seats._launch_problems`) and by `spawn.grant_problem(definition, *, children=())`
  (a spawn, no children yet; a regrant, `Spawner.children_of(child)`, `{instance: definition}`: every child under it, a starting seat
  included, but one that failed or stopped, each by its seat's definition). The spawn tool's `author_tools`
  description states the rule.
- `definition_json_schema() -> dict`: `UnitDefinition.model_json_schema()` (`additionalProperties:
  false`, every field required but `source`). Name membership is the loader's, not the schema's.
- Invariants: a definition's `name` equals its file stem; `reach.write` holds only `own`; `toolkits` non-empty requires
  `execution: true` (§9.6: a toolkit's tools run in the unit's backend), as does a non-empty
  `reach.environments`; a `grant` names at least one definition.
- `Unit` (`units/unit.py`), subclassed by `agents.roles.{ReviewerAgent, LibrarianIOAgent,
  AnalystAgent}`:
  - `definition_name` (class attribute; the file stem), `definition` (loaded at first use from
    `units_dir()`, or set by the caller), `source` (the definition's `source`, else the instance's
    `agent_key`, else its role);
  - what the unit runs on comes from its definition (C3): with no `model` given, the members of the
    definition's `model` role (`_model_role`); with no `prompt`, its `prompt` file after the
    conventions (`_default_prompt`, `load_prompt(UNIT_PROMPTS[prompt])`, with `retire=` when its tool sets
    hold `retire`); `report_kind` =
    `REPORTS[definition.report]`, whose class, fields and statuses every report workspace takes;
  - `run_turn(TurnTask) -> TurnEnd` — one fresh turn; raises `RuntimeError` before any model call
    when the source declares a tool the definition does not grant; the budget's honest failure
    (`ReactBudgetExhausted`) and contained failures (`UnitTurnFailed`) propagate as from the loop;
  - `seed(history, payload) -> list`, `execution_source(**turn)` (every team unit's one provider; `turn`
    may hold `extra_tools`, a role's own tools, followed by the `retire` set's tools
    (`agents.retire_tools.retire_tools` over `retire_context`, else a context with no store, each call
    refused for reach) for a definition holding the set; `space=` the unit's `space`, module retire),
    `free_tools() -> frozenset[str]`, `validate(UnitTurn) -> list[Problem]` (row RC0),
    `granted_tools(source) -> frozenset[str]` (``source``'s registry's tools, else the unit's own
    registry's (the librarian's provider holds its backend's tools as extra tools), but another declared toolkit's, by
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
  `SWITCHES` (the CLI's environment switches), `TURN_OVER` (a denied call's answer),
  `STOP_REASON` (its waits are settings: `claude_hook_timeout_s`, half `runtime_interrupt_timeout_s`); on the runtime also `definitions` (its own tools as offered,
  recorded on `model_turn` by `harness.driven`). `units.runtimes.agent_launcher(unit, member, binary,
  policy, folder, env, *, name="agent-jailed", credential=None) -> (launcher, env)`: ruling (a), the SDK process in an
  executing unit's default environment (its REPL's and shell's `Environment`; a pipeline one sourced
  inside the jail through `envs.in_environment`, a human one sourced clean here), the member's
  pass-list kept; a unit that does not execute gets the plain `jail.launcher`.
- `units.runtimes`: `BASIC_TOOLS` (frozenset), `BASIC_SETS` (`("read_file", "web")`, the tool sets
  a runtime's own tools replace), `basic_tools(definition) -> frozenset[str]` (the tools of the definition's
  basic sets, plus `bash_exec` when it executes: the omit set of its door),
  `note_tools(definition) -> frozenset[str]` (`basic_tools` plus `use_env` when it executes: what its runtime
  note is rendered for), `AgentJail(policy, home, cwd)` (frozen), `agent_jail(unit, *, label) -> AgentJail`,
  `agent_launcher(unit, member, binary, policy, folder, env, *, name="agent-jailed", credential=None) ->
  (launcher, env)` (the pass-list for `credential`, row AUTH).
- `units.runtimes.openai_codex`: `CodexRuntime(unit)` (`harness.runtime.Runtime`: `name="openai-codex"`,
  `stop_hook=False`, `keeps_unsampled` (property), `omit`, `requests`; `start(spec)`,
  `send(message)`, `steer(text) -> token | None`, `interrupt()`, `next_event()`, `close()`;
  `fork(instruction, schema) -> dict`, `reseed(history)`, `compacts_at` (property), `credential`,
  `fail_over(cause) -> label | None` (row AUTH); no `call_ids`); `LOGIN_ERRORS`;
  `OWN_COMPACTION_SHARE` (0.9), `NOT_RUN_IN_FORK`;
  `CodexTurnFailed(message, status_code=None)`; `turn_failure(error) -> (CodexTurnFailed, by_provider)`;
  `catalog(launcher, env, model, out) -> Path | None`; `door_timeout_s(unit) -> int`;
  `history_items(messages) -> list[dict]`; `CONFIG`, `CATALOG_FIELDS`, `SERVER` (`"guard"`),
  `NATIVE_DEFINITIONS` (the runtime's `definitions`),
  `UNCLEAN_EVENT`, `USER_INPUT_ANSWER`, `NOT_RUN`.
- `UnitTurn(report, cycle=None, lookup=None, budgets=None, render=None, viewable=None, records=None)`
  — what a turn's jobs read (defined in `guard.jobs`, re-exported here; row RC0). `TurnTask(action, messages, base, source, checks, images=(), task_receipt=None,
  share_messages=False, turn_id=None)` — one fresh turn. `TurnEnd(filed, messages, figures,
  documents, outcome)` — how it ended (`filed`: an accepted `turn_end`, D4).
- `units.overseer`: `OverseerAgent` (`Unit`; `role`/`definition_name` `"overseer"`, `report_models
  (OverseerVerdict,)`; keyed `review(task: str, *, key=None) -> OverseerVerdict`, raising when unfiled);
  `Overseer(unit, spawner)` (`review(caller, call, *, definition, brief, grant, name=None) -> Review`,
  `notice(caller, child, *, key=None, task_receipt=None, kind=REBRIEF_KIND, stopped=())`, `restore(rows)`,
  `resume()`); `REBRIEF_KIND`, `STOP_KIND` (`"rebrief"`, `"stop"`); `rebrief_notices(rows)`; `Review(approved, reasons="", failure=None)` with `answer() ->
  ToolOutcome`; `team_view(spawner, rows) -> str`; `review_task(*, caller, definition, brief, grant,
  view, name=None, notices=()) -> str`; `NOTICE` (`"overseer.notice"`); `OverseerDraft`; jobs `overseer_written(turn, verdict)`, `overseer_rules(turn, verdict)`;
  `OVERSEER` (`"overseer"`), `REQUEST` (`"overseer.request"`), `REVIEW` (`"overseer.review"`), `ACTION`
  (`"hand_out"`), `YOUR_TURN`, `VIEW_TEXT_CHARS` (4000), `FAILURE_LIMIT` (3).
- `units.run.Run.check_spawn(parent, definition, *, call) -> None`: the rules of `spawn` without recording
  (raises `SpawnRefused`); the overseer reviews only a spawn they let go.

## Residuals (accepted)
- (K9f R6) The credit refund at a link's open (`Chain._try_open`, a `connect()` that raised) almost
  never fires, since `connect()` only records; the start-failed refund is the one that does.
- (K8 re-review 6) A link number recomputed at a restore can shift when a brief cannot be filed again,
  and `compaction.seat_links` could then merge two links (needs a ledger from before the filing line).
- (K8 re-review) The holder-reload flag (`_holder_moved`) is not reset by a restored close.
- (6a review b11) The 2026-11-03 edge rule (a parent admits only what a child's filed report cites,
  once shown) is covered deterministically only (`tests/test_role_wiring_seams.py`); no live cell
  checks it through the topology launch since the graph's librarian cell went with row S.
- (R2e) A kept turn whose resume died mid-way is reseeded (its session holds more than the ledger);
  that resume's Claude requests stay unbooked (the CLI books at each SDK turn's result).
- (R2e) A Codex resume's first request misses the provider cache (a new thread keys a new cache);
  Claude's hits (same session id).
- (R2e) A Codex response that completed but whose usage report never reached the meter before the
  kill, with all its calls answered, is not booked (the window between drain and report).
- (R2e, other hosts) Homes live in the run folder: on an NFS data dir Codex's SQLite state (WAL)
  would sit on NFS (this machine's data dir is local ext4).
- (R2e) In a grace window a rebuilt SDK batch carries the countdown on the runtime's own results too
  (the agent read them without it); a door result under an id the door minted is placed by the
  turn's own line.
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
  its turn yet" (`router.state`); the wording is wrong, and the text waits for a next turn (a child
  whose parent re-briefs it no more has none).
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
- The resolved reach binds each unit's processes (L1c: opener, REPLs, shell) and, through its opener,
  every in-process read for it (L1d). `tests/test_unit_reach.py` pins the resolved reach to fixed paths.
- A store named in `reach.stores` is checked at load only against a configuration that declares
  stores; one declaring none issues no keys at all.
- `execution_source` mints under the unit's `receipts`; a unit wired without `receipts` mints nothing in
  its turn (`units.wiring.wire_unit` sets them to the run's store).
- Two spellings of `rev`/`lib` remain: the definition's `source`, and `REVIEWER_SOURCE` inside
  `reviewer_turn_problems` / `LIBRARIAN_SOURCE` as `LibrarianToolProvider`'s default. The units pass
  `Unit.source` wherever a role passed the constant; equality is pinned by
  `tests/test_unit_definitions.py`.
- A role files only its own report class (`Unit.report_models`: reviewer `ReviewerReport`,
  librarian `LiteratureReport`, analyst `AnalystReport`).
- Two definitions declaring the same `source` are not refused; their units would mint into one handle
  namespace.
- `role` (the class attribute) still names the ledger's event prefix and team; it equals the
  definition's `model` and `name` for the three role classes and the overseer today.
- claude-agent-sdk (row AC): the CLI's `Bash` starts in the unit's default environment (ruling a);
  `use_env` switches only our REPL and shell; a native tool's image
  result reaches the ledger as text only; a fresh session's history (and a reseed's) goes in as text
  before the opening; the CLI prefixes one fixed line to the system prompt (spike P1); a unit
  without a write place starts the CLI in `/` inside the jail; member parameters other than `thinking`
  refuse the session's start; the CLI's output cap (`CLAUDE_CODE_MAX_OUTPUT_TOKENS`) is the one our
  own adapter sends for the member (`models.providers.output_limit`: Anthropic's `MAX_TOKENS`).
- openai-codex (row AO): Codex's `exec_command` starts in the unit's default environment (ruling a);
  `use_env` switches only our REPL and shell; a model Codex bundles no catalog entry for (another vendor's endpoint) runs
  on Codex's defaults, where the door's tools may sit behind a tool-search hop (one more request with
  no call) (ruled residual); the request framing reads Codex's experimental raw events
  (`rawResponse/completed`, "internal-only" in its protocol), so a Codex release that drops them
  breaks the runtime loudly (no door call runs: each waits for a `Request`); a response streaming
  text for more than `codex_response_grace_s` after a door call's item started is framed in two requests;
  a compaction in Codex's order lets Codex start one more request after the outputs are recorded and
  before the interrupt (accepted trade-off of the "mimic Codex" ruling; measured: none reached the
  scripted provider, none was priced in the live cell's six compactions, 13 priced requests = 7 model
  turns + 6 forks; one interrupted mid-stream reports no usage and is not priced);
  a `Request` framed at its call (`_frame_late`) carries no usage and books nothing (Codex sends no
  end for that attempt); a dead thread's rollout is booked past the count of responses its close
  recorded, not by response id (one record per response, in order; main's ruling B3); the MCP resource listers stay on the model's surface
  (logged); a provider reporting no usage leaves request boundaries to the calls (text-only requests
  before a call join its `Request`); the app-server's own environment (and so `/proc` of it, same uid
  in the jail) still holds the door's token and the key; the per-steer `keeps_unsampled` contract is
  a residual (ruling); a fresh session's history goes in as Responses message items, a tool
  round as text; once a Codex turn dropped a steer, every unsampled steer of that session is handed
  back in full (a text already in the thread may reach the model twice); a compaction of Codex's own
  (near 90% of the window, before row CX) counts as one request with no call; `agent_jail`'s unit `/tmp`
  of a unit with no execution backend is not among the `/tmp`s `UnitProcesses` removes.
- **Turns by key and resume (step 5 R2d).** A kill between a turn's `unit.turn.end` and its entry's
  `unit.turn.result` re-runs the entry's tail on the re-issue (a second `*.filed` line, the librarian's
  memory laid down twice, a holder's `chain_state` twice); a kill between `unit.turn.start` and the
  history's `turn_start` starts the turn afresh under the key, its seed without the earlier turns'
  record; the model call in flight at a kill is never booked (its cost is lost from the ledger); a
  rebuilt `ToolResult` keeps no `elapsed_s` (0.0) nor a successful call's stderr (neither reaches the
  model or a peer); a continued librarian turn does not re-register the papers it stored in the
  knowledge base before the kill (their memory is not laid down); a continued holder's turn takes its
  chain back from the ledger (row K8, `Chain.restore`); the turn's REPL and shell variables are gone
  (the restart text says so).
- **R2d review round.** A kept turn rebuilt from the ledger takes a spawned unit's checks
  (`_brief_turn`); harmless because a resumed turn's `turn_end` is the channel's (its filed report
  stands, never checked again; finding (1) not reproduced, pinned by a test). A link in flight at the
  kill is restored by row K8 (adopted, landed again or reopened, above). The argument hash
  reads a model by its JSON, a path by its text and any other object (a handler, a co-lead, a
  render holder) by its type only, so a change inside such an object is no divergence. A rebuilt
  `ToolResult` reads its text byte for byte.
- **R2d residuals (review, 2026-11-23).** (a) A continued turn's silent-turn count is not replayed
  (it restarts at 0; the absolute ceiling still bounds the turn). (b) `history.turn_ledger` takes a
  turn's `grace_opened` lines by event prefix and sequence, not turn id: right only while a unit runs
  one turn at a time (its turn lock). (c) Every analyst result records its whole figure catalog, and
  each re-issue re-reads the whole ledger (once per result row in `restore`): cost, not correctness.
  (d) A kill between `unit.turn.end` and the result line re-runs the entry's tail (a second `*.filed`
  line, the librarian's memory laid down twice; above). (e) `RESTARTED_TEXT` stamps UTC, while the
  record's tags elsewhere use local time.
- **Jobs (row RC2, CLAUDE.md §13).** Nothing caps the jobs queued on one receiver (they wait FIFO on its
  turn lock); a job asked of a seat stopped in a keyed turn its caller never re-issues waits for ever; a
  wait outside the cycle rule (X ends its turn, Y asks X, X is resumed by a message and waits on Y) is
  bounded only by `wait_for_reply`'s timeout; `$args` citations have no oracle cell (covered in
  `tests/test_report_jobs.py`).
- **The overseer (2026-11-30).** The caps are checked before a review and again at creation, so another
  spawn landing during a review can still refuse an approved one (main's D4: a race, kept); a review
  re-issued at a resume records its verdict but hands nothing out (D5: the caller was told none was
  created); the team view cuts another unit's long brief at 4000 characters; reviews are serial, so a busy
  run's hand-outs queue behind one another (an SDK-runtime caller's MCP call can outlast Codex's
  `door_timeout_s`, which counts no review time); an SDK member for the overseer is untested; a stopped
  review whose re-issue fails to read its task back is recorded `failed` (`resumed`); a caller cancelled
  mid-review leaves its request open until a resume; the `call` on a review line can differ from the
  segment the approved child takes when another spawn took it meanwhile; each review reads the ledger
  twice on the event loop; once its turns pass the compaction floor, each review's seed runs a fork.
- (Row S4) An adoption's environment build inside a stopped holder's close can
  outlast `child_close_timeout_s` (the stop then records `spawn.close_timeout` and the shielded close
  finishes in the background, the group's `unit.end` after its holder's; the run's end shutting its event
  loop cuts it, and row S5's resume completes it); whether a CI run in flight in the holder's
  `submit_for_review` at the stop ends its jailed test process at the cancel is not tested here; the
  shield against a second cancel and the per-link fault catch are not exercised by a test (no
  deterministic second cancel or close fault reaches them through production's wiring).

## Open items for later steps
- A unit granted the coding pipeline whose reach has no network still drives an author harness whose
  shell has the network (`network: false` binds the unit's own processes only; CLAUDE.md §13).
- R2g residuals: a kill between a child's `add_seat` and its `unit.spawn` leaves a seat file the replay
  does not count (its spawn call is answered "no child was created"); a child that failed while it was
  wired has no recorded receipt source (it minted nothing, so a later child may take its name); the
  shell listing (`_LISTINGS`) is not refreshed when the default environment is rebuilt mid-run (a new
  `mcp` in it would keep the old listing until the next process).
- S1 residuals settled at step 6a row S: `agents.history.team_of` is the seat's own instance; no
  unit is held to a route (`assign_to` removed).
- Dropped (user ruling 2026-11-23, unlikely): mid-run edits of a seat's file. A seat's file is written once, at launch
  or at spawn (`add_seat`); a different configuration means a new unit. Relaxed for the grant alone (row K6b,
  CLAUDE.md §9.7 Grants): a parent's regrant writes a new version (`regrant_seat`), the old bytes kept.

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
- `units.wiring` (W1) also imports `sandbox` (`mcp_client`, `persistent`, `registry`, `jail`, `envs`,
  `opener`, `runner`, `builtin_server`), `provenance` (the run's receipt store), `hitl.router`
  (`SeatRouter`), `store.records`, `retrieval`, `sources` (defaults), `models` (`resolve`), most of
  them inside its functions; never `graph`.
- External: `pydantic>=2`, `PyYAML`; `claude-agent-sdk` (`units.runtimes.claude_agent_sdk`); `openai-codex` (its `CodexClient` and bundled app-server; `units.runtimes.openai_codex`).
- Used by: `agents.roles` (the three unit roles subclass `Unit`), `graph.runtime` (`wire_seats` wires
  each seat through `units.wiring.wire_unit`), `tests/test_unit_definitions.py`,
  `tests/test_unit.py`; the agent map (step 6b).

## Dictionary-level reference
- `UnitDefinition` / `UnitCaps` / `ReachSpec` / `Grant` — from `schemas.unit` (see `schemas/DOCS.md`;
  all four exported from `auto_research.units`).
- `units.pipeline` (rows K4, K5): `Pipeline(unit, *, queue=None, run=None)` (`chain`, `target`,
  `queue` (settable), `run`, `groups`, `declared()`, `session()` (the earliest open group's),
  `sessions() -> {address: session}`, `pick(address) -> (session, why)`, `begin(enabled=,
  **chain_fields) -> Chain`, `end()`, `no_session_text()`, `exit_problems() -> list[str]`,
  `coder_link() -> CoderLink`, `extra_tools(enabled) -> list[ExtraTool]`); `Chain(lead=,
  provider=, outcome=, messages=, toolkit_root=, worktree_base=, direct_branch=, colead=,
  human_handler=, coder=, allow_correlated_review=, authoring_enabled=True, pool=None, run=None)`
  (state: `authoring_enabled`, `brief`, `advance_chain`, `briefs`, `queue`, `brief_viewable`,
  `records`, `pool`, `run`, `attempted` (opening order), `closed` (closing order, aligned with
  `outcome.authored`), `groups`, `patches`, `pending_cuts`, `blocked`, `turn_id`, `link_records`;
  `specs`, `session_open`, `group` (the earliest open), `session`, `credits_left()`, `group_of(session)`;
  `advance(session=None)`, `open_ready()`, `state_lines`, `state_text`, `_build_session` (the test
  seam), `rebase`, `apply_cut`, `close`); `Group(name, number, session, spec, brief=None, mark=0,
  link_from=0)`; `ToolkitQueue(toolkit, cap, spent=0, sessions={})` (`left()`, `take()`, `refund()`,
  `replay(rows)`, `lock_path`), `default_queue(toolkit)`; `session_tools(session, *, chain, scope,
  no_session, author_chain, pick=None, sessions=None)` (with `pick`, each drive tool takes `coder`;
  also `drive_authoring`'s fixed-session tools, without it); `execute_wait_coders(sessions,
  arguments, chain=None)` (a session whose coding program did not start has its link closed as
  `start_failed`, `react._close_unstarted`); `coder_link_for(tools)`; `pipeline_target(unit)`;
  `recorded_chain`, `compact_coding_span`, `unanswered_call_ids`, `authoring_result` (a session whose
  coding program did not start, `AuthoringSession.start_failed`, yields `failed` with `cause:
  start_failed`, which `_close_current` refunds once; the link record carries `cause`; the drive
  tools' wait passes the chain so that link closes at the holder's next wait),
  `chain_decision` (moved from `agents.roles`, re-exported there under their old names);
  `PIPELINE_TOOLS`, `CHAIN_DRIVING_TOOLS`, `OPEN_GROUP`, `LINK_OPEN`, `LINK_REFUND`, `START_FAILED`,
  `CODER_ARG`; row K8: `Chain.restore(rows, actor, turn)` and its helpers (`_refile`, `_restore_link`,
  `_reopen_of`, `_restore_layout`, `_opening_mark`, `_land_again`, `_close_restored`,
  `_fail_restored`, `_open_state`), `Chain._open(..., reopen=, drive=, number=, mark=)` returning the
  session (a run ending when it registers, a stop requested while it connected: halted, `AuthoringSession.halt(control)`,
  and its coder handed nothing), `stopped_links`, `filed_chains`, `filed_chain_calls`, `record_counts(session)`, `COUNTS_EVENT`
  (`pipeline.link.counts`), `REOPEN_EVENT` (`pipeline.link.reopen`), `FILING_EVENT`
  (`pipeline.chain.filing {call, first}`, written before each `author_chain` runs), `COUNTERS`,
  `INTERRUPTED_DRIVE`, `Group.reopened`, `_carry_counts`, `_adopt_on_record`, `_unknown_brief`,
  `_close_session`, `_pruned_patch`; row S4: `CHAIN_STOPPED` (`pipeline.chain.stopped`), `Chain._close_stopped(by)`,
  `_landed(group) -> sha | None`, `_close_landed`, `_close_unlanded`, `_closed_result`, `_authored`,
  `_end_group`, `_record_link(..., status=)`; `Spawner._open_links(names) -> {group: open line}`.
- `Unit.pipeline` (set by `wire_unit`; lazily built from the definition otherwise) and
  `Unit._chain_driver` (the pipeline's running chain, under its pre-K4 name).
- `units.reach`: `PLACES` (place name → resolver of one `ReachContext(run_id, instance)`),
  `WRITE_PLACES` (`{"own"}`), `reach_problems(spec) -> list[str]`, `Reach(read, write, stores,
  network=True, environments="all")` (frozen; exported as `auto_research.units.Reach`;
  `allows_environment(name) -> bool`), `resolve_reach(definition, *, run_id, instance)`, `repo_root()`,
  `check_reach_excludes_repo()`; `RunScope`, `run_scope`, `reach_beyond` (step 5).
- `units.run`: `Run` (`teardown_order()`: the run's leaf-to-root order), `Instance`, `SpawnRefused`, `DEFAULT_MAX_AGENTS` (20), `DEFAULT_MAX_DEPTH` (5)
  (step 5; all but the defaults exported from `auto_research.units`).
- `units.spawn` (step 5 S1): `Spawner(run, context)` (`start`, `async spawn(parent, definition_name, name,
  brief, *, call, grant=None, model=None)`, `children`, `model_choices()` (row 6a M, read once per run); R2g: `async restore(rows)`, `async resume_children()`; row 6a
  N: `name_holder(name) -> str | None`, `async brief(parent, child, text, *, key, call=None) -> dict`,
  `async rebrief(parent, child, brief, *, call)`), `SpawnRight(spawner, instance, grant)` (`spawn(definition,
  name, brief, *, call, grant)`, `regrant`, `rebrief(child, brief, *, call)`, `stop(child, *, call,
  confirm=False)`, `tool_defs()`, `mine`,
  `working`, `table`), `Child` (instance, parent, definition, source, unit, status
  `starting|working|filed|failed|stopped|unbriefed`, task, briefs, key, answers, queue, go), `BRIEF_KEY =
  "brief"`, `brief_key(n)` (`brief/<n>`), `spawn_name(raw)`, `NAME_MAX` (40) and `RESERVED_NAMES` (both from `schemas.topology`),
  `REBRIEF_REFUSED` (`rebrief.refused`), `call_segment(call_id)` (a call id as one path segment,
  deterministic). `Spawner`, `SpawnRight` exported from `auto_research.units`. Row 6a A: `RESTART`
  (`restart_intensity`), `ALERT` (`alert`), `restart_refusal_text(failed, window, above)`,
  `restart_alert_text(parent, tool, failed, window, *, human)`, `Spawner.child_turns`; in `units.run`:
  `ChildTurn(child, key, failed)` (`label()`), `TURN_FILED|TURN_FAILED|TURN_NOT_RUN`, `child_turns(rows)`,
  `restart_intensity(config) -> (failures, window)`, `check_restart_intensity()`, `SAME_WORK_ACTIONS`,
  `fresh_turn(action)`, `Spawner.turn_started(instance, action)`,
  `DEFAULT_RESTART_FAILURES` (3), `DEFAULT_RESTART_WINDOW` (5), `Run.restart_refusal(turns)`.
  Row S1 (a parent's stop): `Spawner.stop(parent, child, *, call, confirm=False) -> ToolOutcome`,
  `SpawnRight.stop(child, *, call, confirm=False)`, `Spawner.stopped` (`{instance: StopMark(by, child, call,
  at)}`), `Spawner.stopped_by(instance) -> str | None`, `Spawner.seat_closer` (`async (instance)`: the run's
  `UnitProcesses.close`, set by `graph.runtime.wire_seats`, row S3),
  `Child.stopped_by`, `Child.since`; lines `STOP_REFUSED` (`stop.refused`), `STOP_WARNED` (`stop.warned`),
  `STOP_END` (`stop.end`), `JOB_STOPPED` (`job.stopped`); in `units.run`: `UNIT_STOP` (`unit.stop`),
  `STOP_KEY` (`stop`), `stopped_instances(rows) -> {instance: {by, child, call, key, open, sequence}}`,
  row S5: `open_stops(rows) -> [{by, child, call}]`, `ledger_parents(rows) -> {instance: parent}` (a coding
  group's its holder's), `stopped_set(rows) -> {instance: {by, child, call, ...}}`;
  `async Spawner.complete_stops(rows) -> [child]`, `Spawner._end_answer_turn(job, by) -> bool` (Q3);
  `seat_model(record)` (an instance's member handle from its seat file: `list_peers` and the roster for a
  stopped, unwired instance); `Unit.turn_state` (the unit's current turn's `guard.turn.TurnState`, set where
  each loop opens a turn, our own and the session driver's; SS6 Q1) and `Child.delivered` (the key whose
  report last reached the parent): `Spawner._await_accepted(units)` makes a stop wait, bounded by
  `runtime_interrupt_timeout_s + child_close_timeout_s` (past the session driver's own interrupt wait), for the delivery of a working child whose `turn_end` was accepted, which then
  stops as a filed child (its `unit.stop` key `None`, one turn counted under `stop`);
  `units.pipeline.open_links(rows, holder)`, `async Pipeline.close_stopped(rows, by, *, holder, monitor,
  run_id, source=None) -> [group]`;
  `Run.subtree(name) -> [instance]` (leaf to root); `run_control.RunControl.resumes_of(seat)` and
  `register_background(task, *, seat=None)`.
  Row 6a M: `choosable_members() -> [(<role>/<member>, RoleModelConfig)]` (every member of the unit-facing
  roles: those `config/units/` runs on, less `RUN_ONLY_DEFINITIONS`', in `models.yaml`'s order);
  `ModelChoice(name, member, input_usd, output_usd, images)` with `line()` (the spawn tool's line:
  "- <role>/<member>: <provider> <model id> on <runtime>, $<in> / $<out> per million input / output tokens | price unknown,
  takes images | text only, no images"); `model_choices()` (prices litellm's, `observability.prices.per_million`,
  read once per process so the description holds still; `None` when litellm cannot price it; images from
  `config/model_capabilities.yaml`;
  read once per run at the first unit granted `spawn`); `default_model(definition_name) -> <role>/<member>`
  (`Spawner.default_model` caches it per definition);
  `model_problem(definition, choice, choices) -> str | None`. `SpawnRight.tool_defs` renders the choices and
  each spawnable definition's default into `spawn`'s optional `model` (`agents.react.spawn_tool_def`).
  Row RC2: `Spawner.units` (every started or wired unit, by instance), `Spawner.jobs`, `async ask(requester,
  to, brief, *, call, peers)`; `AskRight(spawner, instance)` (`ask`, `peers(directory)`, `open`, `waiting`,
  `table`); `Job(id, requester, receiver, task_receipt, status open|answered|failed|stopped, task, sha256)`
  (`key` = `job/<id>`); `OUT_OF_TURNS`; `JOB_REFUSED`, `JOB_TASK`, `JOB_ANSWER` (`job.refused`, `job.task`,
  `job.answer`).
- On `Unit` (row RC2): `ask_right`; `async run_job(brief, *, sender, job, key=None)` (the answer to a job,
  after `after_unfinished(key)`; its keyed entry `_answer_job`), `_answer_workspace(job)` (a factory of the
  answer's workspace, called with the turn's scope), `_brief_turn(payload, *, answer=None)`;
  `units.unit.JOB_ACTION` (`job`), `JOB_ENTRY` (`_answer_job`), `RECEIVED_KINDS` (`report`, `answer`).
- On `Unit` (step 5 S1): `parent_instance`, `instance_source`, `spawn_right`; `mint_brief(brief)`,
  `run_brief(brief, *, sender)` (the one entry from a brief; the payload's brief with each written ⟦ ⟧
  printed as [ ], the minted receipt as written), `_brief_turn(payload)` (per role class:
  source, `UnitTurn`, read-back), `citable(lookup)` and `admit_received(handles)` (the citable scope
  widened by children's reports). `units.seats.add_seat(run_id, instance, definition)`.
- `units.unit` (step 5 R2d): `TURN_START`, `TURN_END`, `TURN_RESULT`, `TURN_EVENTS`, `TURN_DIVERGED`,
  `RAISED_OUTCOMES`, `RESTARTED_TEXT`, `RESTARTED_BACKEND`; `TurnRecord(turn, key, action, start, end,
  result)`, `Continuation(steps, versions)`, `Unfinished(resume, turn, senders)` (R2h),
  `keyed_turn(method)`, `KeyDiverged`, `handed_briefs(report)`, `brief_record(briefs)`,
  `briefs_from_record(data)` (row BR; `Unit.filed_briefs`: the briefs its last turn filed, by id,
  empty while a turn runs and after one that did not file; set by `run_turn`, recorded with the
  result line, rebuilt by `_from_result`),
  `arguments_sha256(args, kwargs)`, `failure_data(exc)`, `recorded_failure(data)`,
  `RecordedCause`, `RecordedFailure(message, error_type=)`, `end_outcome(filed=, error=)`;
  `TurnTask.continuing` / `.session`, `TurnEnd.restored` / `.turn`. On `Unit`: `turns`,
  `turn_of_key(key)`, `restore(rows)`, `resumed_turn_id()`, `unfinished_turn()` and the internal
  `_continuation`, `_continue_resume` (R2h); role hooks `_turn_result`,
  `_result_value`, `_turn_state`, `_restore_turn`, `_restored_source` (async), `_after_restored`,
  `_result_raised`, `_carried_by`.
- `units.runtime`: `Driver.resumes` (`LoopDriver` and `SessionDriver` true, step 5 R2e), `TurnNotResumable`;
  `SESSION_OPEN`, `SESSION_CLOSED`, `SESSION_RESEED` (the session lines); `SessionSpec.reason`,
  `SessionSpec.on_session(data)`. `units.runtimes`: `session_home`, `SESSIONS_FOLDER`, `prune_home`.
  `claude_agent_sdk`: `ClaudeAgentRuntime.resume`, `.home`, `.booked_through`, `transcripts`, `_rewrite_tail`.
  `openai_codex`: `CodexRuntime.resume`, `.home`, `.session_id`, `.booked_through`, `rollouts`,
  `_rollout_items`, `_rollout_state`, `_ledger_tail`. `units.runtime`: `_tail`.
- `units.definitions.NETWORK_TOOL_SETS` (`{"web", "literature"}`): the tool sets that reach the network
  from the orchestrator's process, refused beside `reach.network: false`.
- `DefinitionError(ValueError)` — a definition file that does not load. `units.seats.SeatError(DefinitionError)`
  — a seat's configuration the launch refuses. `units.seats.Seat(instance, path, definition, sha256)`
  (frozen); `SEAT_EVENT = "unit.seat"`. On `Unit`: `seat` (its `Seat`, set by the run's wiring).
- `units_dir() -> Path` — `config_dir() / "units"`.
- `load_definition(path) -> UnitDefinition`; `load_definitions(directory=None) -> dict[str, UnitDefinition]`.
- `definition_json_schema() -> dict`.
- `ReportKind(model, fields, status_values, briefs=())` — a report a unit files: its class, the
  `prose_fields` and `status` values the role hands its report workspace today, and the briefs it
  writes beside it (`briefs`: the analyst's `tool_request`, dropped for a holder by `Unit.report_briefs`; row BR). The edit tools build their blocks
  from these (`react.report_blocks`): an analyst report also gets its `figures` block
  (`cited_figures`), and the blocks follow the report document's order, not this tuple's.
- `REPORTS` — `reviewer_report` (`ReviewerReport`, `REVIEWER_REPORT_FIELDS`, no status),
  `literature_report` (`LiteratureReport`, the fields of `LIBRARIAN_BLOCKS`, `succeeded | failed`),
  `analyst_report` (`AnalystReport`, `ANALYST_REPORT_FIELDS`, `ANALYST_STATUS_VALUES`, briefs
  `("tool_request",)`).
- `TOOL_SETS` — `read_file` (`read_file`), `web` (`web_search`, `web_fetch`), `papers`
  (`text_search`, `read_paper`), `literature` (`search_literature`, `read_paper`, `web_fetch`,
  `text_search`), `retire` (`store_space`, `retire_product`; `agents.retire_tools`, module retire: a
  definition holding it with no store in `reach.stores` is refused at load, "tool_sets: retire needs a
  store in reach.stores").
- `EXECUTION_TOOLS` — `mcp_builtin_bash_exec` (the registry's served name of `mcp.builtin.bash_exec`),
  `list_env`, `use_env`.
- `CODING_PIPELINE_TOOLS` — `author_chain`, `submit_for_review`, `respond_to_review`.
- `CAP_KEYS` — `react_loop_cap` → `roles._react_loop_cap`, `librarian_react_loop_cap` →
  `roles._librarian_react_loop_cap`.
- `UNIT_PROMPTS` — a unit prompt file to its prompt role (`agents.prompts.UNIT_ROLES`).
- `definition_of(name) -> UnitDefinition` — one definition by name from `units_dir()` (`Unit.definition`,
  the spawn registry, the launch's seat checks, `monitor.metrics`).

- `check_unit_definitions()` — the preflight item (Interfaces).
- `units.wiring` (W1):
  - `async wire_unit(unit, instance, run)` — the steps above, in that order; raises what a step raises
    (a definition that does not load, a runtime with no adapter, a store the run does not bind or one
    it binds left without the unit's keys, a shell listing the launch probe cannot read; no process of the unit starts here); the caller closes `run.processes` and `run.sandboxes`.
  - `RunContext(run_id, monitor=None, run_control=None, processes=UnitProcesses(), keys=None,
    stores=(), orch=None, sandbox_settings=None, retrieval=None, web_source=None, router=None,
    run_table=None)` (`run_table`: the run's `units.run.Run`, whose toolkit queues every holder's
    pipeline draws on and where its groups are recorded, row K5), filled
    as units are wired: `registries` (instance → `ToolkitRegistry`, one per executing unit, loaded with
    its shell's tools and pinned with its REPL, row K7), `sandboxes` (each executing unit's REPL); `config()` (`orch`, else the configured
    `orchestration.yaml`), `settings_for(contract) -> SandboxSettings` (the prepared settings for the
    first declared toolkit, another's from the configuration, once per toolkit).
  - `UnitProcesses()` — each executing unit's shell (`add_shell(instance, client, tmp, listing) -> handle`:
    held unstarted, its `/tmp` kept; the handle, its REPL's `mcp_client`, starts it at a first call
    outside a turn), `async start(instance)` (once, every caller awaiting the one start; the server runs
    in a host task of its own, which closes it, since an MCP client's anyio scope is left by the task
    that entered it; a failed start raises again for every caller), `started(instance)`, every unit's
    driver and opener (`adopt(instance, seat, tmp=None)`: its driver, opener and `/tmp` closed with the
    run's, its REPL `seat.sandbox` held for `close` alone, since the run closes its REPLs with its
    sandboxes), `shell(instance)`, `list_kinds`/`describe`/`schema`
    (the first shell's listing, for `ToolkitRegistry.load_mcp`), `async shutdown()` (drivers, started
    shells newest first, openers, `/tmp`s, each step whatever the one before did; the first error
    raised at the end, a cancel first; a start still under way, a hung server, is cancelled and closed in
    its host task), `async close(instance)` (row S3: one unit's alone, as a parent's stop of a starting
    seat needs, `Spawner.seat_closer`: its driver first (the agent itself), then its REPL and its pool,
    its shell, its opener, its `/tmp`, each step whatever the one before did, errors as `shutdown`'s; its
    shell refuses to start again, "closed at its stop"; each process closed once: its driver, opener and
    `/tmp` leave the run's lists (rebound) before anything is awaited, and while a `shutdown` is under way,
    which holds them, it closes the REPL alone; idempotent; a jail's last processes may still be exiting,
    state D, when it returns). Step 5 R2g (user ruling Q7): nothing starts at wiring; a unit's REPL starts
    at its first turn (`Unit._start_processes`), an opener at its first read; its shell server is built
    (its command: the activation sourced, a new environment state's bytecode cache seeded, each a process)
    and started at its first shell-server call (`_Shell.call_tool` → `UnitProcesses.start`; row TT, main's
    ruling 2026-12-04: lazy start at first use, as another toolkit's REPL), a start failure raising out of
    that call as the turn's recorded failure; `add_shell(instance, make, tmp, listing)` holds the builder
    (`make() -> MCPToolClient`), run in a thread by the shell's host task. A start is bounded
    (`shell_start_timeout_s`, 120 s) and one after `shutdown` raises (`closed`), each the turn's recorded
    end. **A shell that failed to start stays failed for that unit** (an agent's crash is not salvaged,
    user ruling 2026-11-23; its parent may spawn another), and so does a toolkit REPL that never ran
    (`PersistentSandbox.start_for_unit`: the default's at the first turn, another toolkit's at its first
    call, main's ruling on row T1's F5); the REPL's restart inside a turn (a crash, a
    timeout, a changed environment, a commit) is a tool-level restart of a live agent, not a new start.
  - `async shell_listing(settings, contract, *, fresh=False) -> ShellListing` — the tools a unit's shell
    declares, from the real server started once as a launch probe (jailed over `jail.configured_roots`'
    read roots, a folder of its own `<data>/probes/shell`, no network), listed and closed; kept per
    process by (toolkit, interpreter, probe), each toolkit's registry loaded with its own toolkit's listing (main's ruling 2026-11-23: never an in-process reconstruction).
    `async check_shell_servers()` — preflight `shell_server` (an environment check): each declared
    toolkit's shell started fresh in its default environment, so an environment a shell cannot start in
    fails the launch.
  - `unit_tmp(run_id, instance, *, fresh=False)`, `unit_reach(unit, *, run_id, instance)`,
    `unit_opener(unit, *, run_id, instance, tmp)`, `_give_opener` — as their docstrings;
    moved unchanged from `graph.runtime`.
  - `_builtin_server_config(environment, toolkit_root, cwd=None, probe=None, *, reach, tmp=None, catalogue=None)` (`catalogue`: the toolkit's environment listing, read for a reach naming some environments; `environment_binds`) — one
    unit's jailed builtin shell server config (moved unchanged; `sandbox/DOCS.md`).
  - `SandboxSettings(environment, catalogue=None, probe=None)`; `.from_config(orch=None, contract=None)`
    (`orch` default the configured `orchestration.yaml`).
  - `async issue_unit_keys(keys, units, monitor, *, stores) -> {instance: Credentials}` — `stores`: the
    run's bound stores (the run path's `graph.runtime.bound_stores()`); otherwise as before.
  - `store_records(credentials, reconciler=None)`, `run_reconciler(keys, store)`, `RECONCILER_UNIT`.
  - `retirers(run) -> list[str]` — the run's live instances whose definition holds `retire` (module
    retire): holders from the instance table (`run.run_table`), live by the run's quick channel
    (`run.router`: on it, `stopped_by` None), so a unit its parent stopped, or one never on the channel
    (its wiring failed), is not named (review F6); without a channel the table alone.
    `_wire_retire(unit, instance, run)` (wiring step 4): an executing unit's `unit.space` (`store name ->
    store.retire.space_refusal(<the run's store>, retirers(run), own=<it holds retire>)`: a holder is told
    to call `store_space` itself, review F6; `None` for a store the run does not bind; read at each
    storing call, RT4), and for a
    definition holding `retire` its `unit.retire_context` (`agents.retire_tools.RetireContext`: run,
    instance, the run's stores its reach names, `run_reconciler` per store, the run's monitor; RT3).
  - `bind_definition(unit)` — its definition loaded and its driver built at wiring; `run_on_seat(unit, seat)` — the
    unit runs from its seat file (the definition, and a changed model role's first member or prompt).
  - `channel_router(*, run_id, run_control, human_handler=None, monitor=None, orch=None)`,
    `join_channel(seat, router, run_control)`, `attach_channel(seats, *, run_id, run_control,
    human_handler=None, monitor=None)` (a new router with `seats` on it).
- On `Unit`: `report_models` (class attribute: the report classes the role files) and
  `report_problem(definition) -> str | None` (a definition naming another report class; the
  `definition` setter raises it as `DefinitionError`).

## Changelog
Compacted 2026-11-21 (D1) and 2026-12-01 (row 6a D); detail in git history.
- 2026-11-19 — Phase 3 step 1 C1: package created; `UnitDefinition` (`schemas/unit.py`), the four
  definitions under `config/units/`, the name registries, caps by reference to their
  `orchestration.yaml` key, `load_definitions`, `definition_json_schema`; the worker's `list_dir`
  comes with `execution`. Identity ruling (user, option A): `librarian_io`, optional `source`.
- 2026-11-21 — C2: the unit (`units/unit.py`) and the four roles as thin subclasses (rulings Q1 (a),
  Q2 (a), Q3); `Validator(function, call)`; preflight `unit_definitions` and the wiring-time load
  (`graph.runtime.bind_definition`). C3: the definition's `model`, `prompt` and `report` are what the unit runs on;
  toolkit names from the bound contract; each role's report class checked at load and at launch
  (`report_models`, `report_problem`); `definition_of`.
- 2026-11-22 → 11-23 — **Phase 3 step 3** (rows L1a, L1c, L1d, L1g-a/b, DR3, AC, AO, OR, CX, the upgrade, LV2 and
  their reviews; compacted 2026-11-23, detail in git history): `reach` on every definition (`ReachSpec`,
  `units/reach.py`: `PLACES`, `resolve_reach`, `Reach`, standing places, preflight `reach_excludes_repo` and
  `reach_excludes_other_toolkits`), store roles on `reach.stores`; the resolved reach binds every unit's processes and
  in-process reads (`PathGuard` retired); the driver (`units/runtime.py`: `LoopDriver`, `SessionDriver`, `SessionDoor`,
  `SessionSpec`, `RUNTIMES`, `driver_for`); seat files (`units/seats.py`, the run's seat record, `resolve_problems`,
  `coding_pipeline` a toolkit name, `pipeline_target`); the claude-agent-sdk runtime (the CLI jailed, the door as its
  in-process MCP server, PreToolUse-gated calls, native and paged PDF reads, `check_pdf_pager`) and the openai-codex
  runtime (the app-server jailed, the door as Streamable-HTTP MCP behind a gate, requests framed by raw events, unified
  exec, shell commands without network, compaction in Codex's order); `units/runtimes/__init__.py` (`BASIC_TOOLS`,
  `agent_jail`, `agent_launcher`, `basic_tools`, `note_tools`); our compaction on SDK sessions (`session_context`,
  forks, reseeds); Codex 0.171, claude-agent-sdk 0.2.187. Rulings: (main/user 11-22) the worker keeps `runs`;
  `agent_fs_allow` retires and `agent_fs_readonly` is the `software` place; per-seat files in the run folder;
  `seat_definition` deleted, tests pass a real lead (option b, main); one config file per seat; kind B's target;
  our compaction for SDK units (R2); an SDK process in the unit's default environment (a); a runtime tool-name note per
  runtime (b); Codex's `apply_patch` off; unified exec as shipped (S2 over S1); (user 11-23) the host's
  `poppler-utils` for paged PDF reads.
- 2026-11-22 → 11-23 — **Phase 3 step 5** (rows G1, W1, S1, R2c–R2h and their reviews; compacted 2026-11-23, detail
  in git history): G1 `reach.network`, `reach.environments` and `grant` on every definition, `units/run.py` (`Run`,
  `Instance`, `SpawnRefused`; later `teardown_order`, `restore`, `spawned_instances`), `units.reach` `RunScope`,
  `run_scope`, `reach_beyond`; `network: false` held on both SDK runtimes and the environments limit in the jail
  (`environment_binds`); W1 `units/wiring.py` (`wire_unit`, `RunContext`, the seams moved from `graph.runtime`, the
  four role seams, `wire_lead` and `worker_mcp_client` deleted, an import-boundary test, a store-naming unit refused
  without keys); S1 `units/spawn.py` (`Spawner`, `SpawnRight`, `call_segment`), `Unit.run_brief`, the parent pointer
  and the instance's receipt source, the citable scope widened by a child's shown report, `seats.add_seat`, tree
  teardown; R2c per-delivery inbox ids (`_requeue_unread` removed); R2d keyed turns (`unit.turn.*`, `keyed_turn`,
  `KeyDiverged`, `Unit.restore`, mid-turn continuation, `TurnNotResumable`); R2e SDK session lines, kept homes,
  resume or reseed; R2g spawn restore and lazy start (`UnitProcesses.start`, `shell_listing`, `check_shell_servers`,
  `_restore_received`); R2h a resume the run stopped in continued in its own turn id, a seat busy until its stopped
  key is re-issued. Rulings: (user 11-22) network and environments are role config; any unit may spawn any unit; a
  unit usable under any orchestrator; (user 11-23) a child's crash is its failure delivered to its parent; an
  account-wide failure is the run's incident; teardown leaf to root by the runtime's topology; (main 11-23) Codex
  resumes as a new raw-events thread; what callers read comes from the record.
- 2026-11-23 → 11-24 — **Rows BR, RC0–RC6** (compacted 2026-12-01, row 6a D; detail in git history): briefs on
  edges (`ReportKind.briefs`, `Unit.filed_briefs`, recorded on `unit.turn.result`, delivered to the parent's inbox
  before the report); definitions name no validators (`Unit.validate` runs each report class's jobs, async;
  `UnitTurn` in `guard.jobs`); a job to an existing unit (`Spawner.ask`, `AskRight`, `Job`, the wait-graph cycle
  rule, `Unit.run_job`/`_answer_job`, `after_unfinished`, `_answer_workspace`, `kept_answer`, `_restore_jobs`); the
  jobs' residuals recorded. Rulings: (user 11-23) mid-run seat-file edits dropped, a seat's file written once;
  (RC0, user 3) definitions name no validators.
- 2026-11-28 — Value boxes rows 5, 9: a brief prints each written ⟦ ⟧ as [ ] (`escape_reserved`); the brief and
  answer texts ask for every value on a citation.
- 2026-11-28 → 11-30 — **Phase 3 step 6** (rows K1–K9, K6b and their reviews): the pipeline target travels with each
  session (K1); `units/pipeline.py` (`Pipeline`, `Chain`, `Group`; K4); one credit pool per toolkit
  (`ToolkitQueue`, `Run.queue`, replayed; K5); `start_failed` links closed and refunded (K9); any holder
  (`Pipeline.open_turn`/`close_turn` from `Unit._seat_react`, `TurnChainOutcome`, `choose_layout`; K6); regrant
  (`Spawner.regrant`, `Run.regrant`, `withdrawn_names`, seat-file versions; K6b); the pinned toolkit view and the
  ruled notice (`toolkits_seen`, `move_toolkit`, `landing_notices`, `take_toolkit`; K7); the crash reopen
  (`Chain.restore`: adopted, landed again or reopened; K8); `_refile` reads `links`. Rulings: (user 11-28/29) links in
  parallel through one queue and pool per toolkit; the grant an allow-list set by the parent, a subset of its own;
  a regrant applies at the child's next turn start (B1–B6); a message is conversation, a job is work (B1: no chain
  in a resumed turn); a job's answer moves the view and takes no notice (R5); a link the run stopped in is restored,
  never closed as interrupted (ruling 7, Q1–Q3); (main 11-30, LV6) a unit's first fresh turn is told every notice
  after its own first `unit.spawn`.
- 2026-11-30 — **The overseer and run metrics**: a Claude session's booking names its instance; `units/overseer.py`
  (`OverseerAgent`, `Overseer`, `team_view`, `review_task`, `FAILURE_LIMIT`, `SEAT_EDITS`), opt-in, gating `spawn`
  only; `spawn.channel_tools`, `out_of_turns`; `summary` in every template. Rulings: (user) the overseer reviews
  `spawn` only, `ask` ungated; (main C3, C4, C6, F1) three failed reviews a run incident, overseer edits only
  `model` and `caps`, a prompt names only the channel tools held, the out-of-turns text without the spawn option.
- 2026-11-30 → 12-01 — **Step 6a rows N, M, A, T1, S, X**: names at spawn (`spawn_name`, `name_holder`), the name
  the instance, receipt source and folder; one brief transport (`Spawner.brief`, `brief/<n>`, `rebrief`,
  `max_briefs`), each report stamped with what it answers (`answers`), the overseer told of a re-brief (N); the
  model at spawn (`model_choices`, `default_model`, `model_problem`; M); restart intensity (`restart_refusal`,
  `child_turns`, `spawn.report.turn`; A); `seats.topology_definitions` (T1); one `analyst` definition and report
  kind, every unit under the root a child of the spawn registry (`Spawner.seat`: a starting seat is the human's
  spawn, idle until its parent briefs it), `launch_seats`/`launch_definitions`, `Child.last_report` set in one
  site (S); `rebrief` and `regrant` follow having children, `spawn` the grant (`has_children`, `_regrant_parent`,
  `held_channel`; X). Rulings: (user 11-30) starting agents are the human's spawns, with optional first briefs; no
  routing by turns; a parent names each child and picks its model; one analyst definition, report and prompt;
  briefs and reports pair; a re-spawn limit and spend per subtree in code; (main) no media refusal at launch,
  spawn or seat edit (M); the restart window counts from the parent's current piece of work, an honestly filed
  failure is no failure (A); a parent with an empty spawn list keeps `regrant` and `rebrief` of its children (X a,
  F3 residual).
- 2026-12-01 — Row 6a D (docs): the body names the one analyst, the coordinating seat and the holder where it
  named the lead, the worker and the debate; the pipeline's target, the seat-file rule and the failure scopes
  restated for the topology; this changelog compacted by period.
- 2026-12-01 — Row 6a D, nothing-lost review (b6, b8, b11): a child's failure notice described (`failure_record`,
  `failure_reading`); three K-row residuals the changelog compaction removed restored under Residuals; the edge
  rule's live coverage gap recorded.
- 2026-12-01 — Row 6a D2 (main's ruling on review (c)1): the pipeline target check restored
  (`definitions.pipeline_target_problem`): a holder's target is a toolkit it runs, a definition its grant may
  spawn runs (the template) or, at launch, one of its starting children runs; checked at launch
  (`seats._launch_problems`, `seat_definitions(children=)` from `topology_definitions`) and at a spawn and a
  regrant (`spawn.grant_problem`). The check it replaces read only executing starting seats and skipped when
  none ran (never firing for the default team). Main's ruling: the two old assertions accepting such a target
  rewritten to the rule (`tests/test_seats.py`, `tests/test_pipeline_holder.py`); new `tests/test_pipeline_target.py`.
- 2026-12-01 — Row 6a D2 review (`tmp_review_6a_D2.md`): F1 (main's ruling) a regrant counts the child's live children (`Spawner.children_of`), so launch and regrant apply one rule; F2 the refusal says what the holder, its spawnable definitions and its children run and names the definitions running the target, the spawn tool's `author_tools` description states the rule; F5 the stale `seats.pipeline_target` clause removed. Residuals: a target reached only through a spawnable template passes even when caps or the overseer will never allow that spawn; a run launched before D2 resumes unchecked (resume takes no edits); grandchildren never count.
- 2026-12-01 — Row 6a P: a `rebrief` refused for an ended child or the `max_briefs` cap says to spawn a new unit only to a parent that may (`Spawner._spawns`: its grant lists a definition, not withdrawn); the children table's "none yet" names `spawn` only with a spawn list.
- 2026-12-01 — Row M1: the claude-agent-sdk runtime's `CLAUDE_CODE_MAX_OUTPUT_TOKENS` is `models.providers.output_limit(member)` (Anthropic's `MAX_TOKENS`), no longer a member's `max_tokens` parameter, which config load now refuses.
- 2026-12-02 — Row M1 round 3: `failure_reading` names a model call past its backstop (`AttemptTimeout`) as its limit ("ran past its 15-minute limit"), likely to recur, never a network fault (main's ruling D1).
- 2026-12-02 — `Unit._history_seed` holds a `ContextTooLarge` from the turn-boundary record (user ruling
  2026-12-02) and `_react` raises it inside the turn it opens, after `unit.turn.start`: the turn ends at once
  as the unit's recorded failure (`unit.turn.end`, outcome `fault`), no model call, its caller told.
- 2026-12-02 — Review C1-2: `_react` clears a held seed overflow on every turn and raises it only for a
  fresh turn (a resumed one never seeded).
- 2026-12-02 — Row U1 (user rulings: billing external, litellm alone; context size from each runtime): Codex units
  book each response once at `rawResponse/completed` from OpenAI's own usage object, never from
  `thread/tokenUsage/updated` (a fork's, without raw events, from its `last`), the request's size its input once;
  `_usage` and `_breakdown` deleted for `_responses.codex_response_usage`/`codex_breakdown_usage`; a dead thread's
  rollout books only past its recorded count. Claude units: `context_size()` (Claude Code's `get_context_usage`),
  `prompt_tokens` from `message_start` otherwise, unreported requests booked one row each (`_usage` deleted for
  `anthropic._anthropic_usage`). The spawn tool's model prices from litellm (`spawn._listed_price`).
- 2026-12-02 — Row U1 review fixes: a fork's responses booked as the change in the thread's cumulative usage (main's ruling B4); `runtime_context_usage_timeout_s` a setting (B6).
- 2026-12-03 — Row S (user ruling 2026-12-01, small tuning numbers are settings): the runtimes', spawn's and wiring's waits (`HOOK_TIMEOUT_S`, `INTERRUPT_FALLBACK_S` now half `runtime_interrupt_timeout_s`, Codex's `START/CLEAN/SETTLE_TIMEOUT_S`, `RESPONSE_GRACE_S`, `MEDIA_MARGIN_S`, `CLOSE_WAIT_S`, `SHELL_START_TIMEOUT_S`) are `orchestration.yaml` settings (`env.runtime_timeouts`, config/DOCS.md "Runtime waits"); defaults unchanged.
- 2026-12-03 — Row S1 (a parent's stop of its subtree; user rulings 2026-12-02/03): `Spawner.stop` (refusals, the confirm after a warning in the same turn, the mark, `unit.stop` lines, cancels, per-unit end leaf to root, jobs answered or closed, the overseer told, `stop.end`); stopped units refused spawn, rebrief, regrant and ask; `Run.subtree`, `stopped_instances`, a stop one failed turn in `child_turns`; `Overseer.notice(kind="stop")`, a stopped caller's review runs on.
- 2026-12-03 — Row S1 review fixes (logs/dev/reviews/SS1_subtree_stop.md): the mark's lines written with nothing awaited and the kept turn dropped at the mark; jobs answered or closed first, in a shielded task; units already stopped kept; a stopped caller's review holds the overseer's one-at-a-time order; the checklist reads close errors and ends; a stop counts under the brief it answers, else `stop`; refusals of a stopped child say what to do.
- 2026-12-03 — Subtree stop row S2: `SpawnRight.tool_defs` declares `stop` after `rebrief`; the children table shows a working child's time on its brief and since its last step (`SpawnRight._at_work`); `withdrawn_names` withdraws `stop` with `rebrief`; `Spawner.stop` marks a child still being wired on its unit too (`unit.stopped_by`, read by the channel).
- 2026-12-03 — Row S4 (a stopped holder's coding pipeline as one node; plan §2.5, main's rulings after S1): `Spawner.stop` writes a `unit.stop` per coding group whose link is open (`_open_links`), before its holder's; `Chain.close`'s stop arm (`_close_stopped`) closes each open link reconciled by the authoring branch (committed with its receipt minted once, or `stopped`, its work saved as a patch, its credit spent), writes each group's `unit.end` "stopped by <parent>" before its holder's, strands the briefs never opened and records `pipeline.chain.stopped`. Test `tests/test_subtree_stop_pipeline.py` (slow).
- 2026-12-03 — Row S4 review fixes (logs/dev/reviews/SS4_subtree_stop.md): the stop arm shielded in a task of its own; a close the stop cut closed again (`Chain._closing`) and every commit of the turn minted once (`Chain._committed`); each link closed in its own try; `_close_session` releases only a close that ran to its end.
- 2026-12-03 — Row S4, main's rulings after review: a link whose coding program never started closes `start_failed` at a stop, its credit given back (`_close_current`); the "opened while the stop cancels" residual removed, the property pinned instead by a quick test that a link's open never yields between its `pipeline.link.open` line and its group's registration.
- 2026-12-03 — Row S3 (subtree stop, the stopped units' processes): `UnitProcesses.close(instance)` closes one unit's REPL, driver, shell, opener and `/tmp` and refuses its shell's restart; `adopt(instance, seat, tmp)` keyed by instance; `Spawner.seat_closer` wired to it by `wire_seats`; slow `tests/test_subtree_stop_processes.py` (from the OS and the ledger: no process of a stopped starting seat or spawned child left, the peer's live, the stopped units' store keys revoked by a throwaway store).
- 2026-12-03 — Row S3 review fixes (logs/dev/reviews/SS3_subtree_stop.md): `UnitProcesses.close` takes its driver, opener and `/tmp` off the run's lists before any await and closes only the REPL while a `shutdown` is under way (C1, each process closed once), and closes the driver first (S1); `_end_stopped` runs the seat's close as its own task waited for up to `child_close_timeout_s` (C2: ✗ "still closing", `spawn.close_timeout`); tests: overlap in both orders, the bounded close, a session-leg cell (the stopped seat's kept session closed, the peer's open), the lists after a close (C3).
- 2026-12-03 — Row S5 (a stop survives the run's death; main's rulings Q2–Q4): `units.run.open_stops`, `ledger_parents`, `stopped_set`; `Spawner.restore` marks and never wires a stopped instance (a stopped starting seat its table entry from its seat file; its address kept by `SeatRouter.register_stopped`), `_restore_jobs` reads `job.stopped`; `Spawner.complete_stops` completes an open stop once; the live stop writes the outside receiver's `unit.turn.end` (outcome `stopped`, Q3); `units.pipeline.open_links`, `Pipeline.close_stopped` (a stopped holder's open links closed from the ledger and git, no coder started, its lines the stopper's). Tests `tests/test_subtree_stop_resume.py`, `tests/test_subtree_stop_complete.py` (quick), `tests/test_resume_e2e.py` S5 cells (slow).
- 2026-12-03 — Row S5 follow-ups (main's rulings): a stop waits for the delivery of a child whose `turn_end` was accepted (`Unit.turn_state`, `Child.delivered`, `Spawner._await_accepted`; SS6 Q1), the named child's `unit.stop` key the brief the stop answers (none once filed); `Pipeline.close_stopped` builds an adopted commit's environments (`sandbox.merge_flow.build_commit_environments`); `seat_model`; a stopped instance's model in `list_peers` and the roster.
- 2026-12-03 — Row S5 (main's call): a stop's wait for an accepted child is bounded by `runtime_interrupt_timeout_s + child_close_timeout_s`, so an agent runtime slow to stop (past `child_close_timeout_s`, within its own interrupt wait) still delivers the filed report; test `test_an_accepted_childs_report_outlasts_a_slow_interrupt`.
- 2026-12-04 — Row D1 (module unit_repl, user ruling 2026-12-04 3): `TOOL_SETS` loses `list_dir` and `catalog`, `EXECUTION_TOOLS` loses `mcp_builtin_list_dir` (a definition naming either set is refused at load as an unknown name); the store-keys rule for a non-executing unit deleted (its keys read the store's records for its briefs); `readonly_tools_for` drops `catalog=` and builds `ReadOnlyToolProvider(list_dir=False)`; `READ_ONLY_SETS` `{read_file, web, papers}`; `BASIC_TOOLS`/`BASIC_SETS` and the claude-agent-sdk `NATIVE` map lose the listing (`Glob`); `Unit.read_only_source` passes no catalog flag.
- 2026-12-04 — Row T1 (module unit_repl): a unit may run several toolkits. `_wire_execution` wires one REPL per toolkit it names (the default's `PersistentSandbox` holding the others', each in its toolkit's default environment), one registry over them, the shell in the first toolkit's default environment with every named toolkit bound read-only (the default alone on `PYTHONPATH`), `list_env` over the union of their catalogues (`_union_catalogue`); `Unit.move_toolkit(why, toolkit=None)` moves each view on its own (a holder's commit its target's alone, `Pipeline._reload_holder`); `unit.turn.start` `toolkits {name: commit}`; `_restore_toolkit_view` restores every toolkit's view; `_launch_problems` reads `unit_toolkits`.
- 2026-12-04 — Row E1 (module unit_repl, user rulings 2026-12-04 1, 4, Q5, Q6, Q15; D7–D11): every team unit
  executes. Templates: reviewer, librarian_io and analyst `execution: true` on `research_toolkit`,
  `environments: all`, `write: [own]`; stores reviewer and librarian `{db: reader}`, analyst `{db: producer}`;
  reads reviewer `[run, papers, toolkits, software]`, librarian `[software]`, analyst `[runs, software,
  papers, toolkits]`. `resolve_problems` refuses `execution: false` outside `RUN_ONLY_DEFINITIONS`.
  One provider per team unit (D9): `Unit.execution_source` (now with `store_roles` and the unit's
  `web_source`); `Unit.read_only_source`, `wiring.readonly_tools_for`, `READ_ONLY_SETS`, `_reach_read`
  and `wire_unit`'s read-only branch deleted (`wire_unit` sets `unit.retrieval` and `unit.web_source`);
  `granted_tools` reads the unit's registry when the source holds none. `check_reach_excludes_other_toolkits`
  and its preflight item deleted (D11). The librarian's literature provider reads its backend's granted
  tools at each reading (`agents.roles._LiveTools`, review F1).
- 2026-12-04 — Row O1-fix (module unit_repl; main's rulings on rows T1's and E1's reviews). E1-F10 (built by the
  coordinator): `Unit.toolkits_seen` is the toolkits the unit runs plus its author target; reading another
  toolkit's source is navigation, its landings told only to the units that run it. E1-F4:
  `definitions.toolkits_reached` (own toolkits, then those its children and the definitions its grant may spawn
  run, each named by who runs it), read by `pipeline_target_problem` and the analyst's catalogue. T1-F4:
  `resolve_reach` adds each named toolkit's `ar-<default_env>` to a listed `environments`. T1-F5:
  `Unit._start_processes` starts each REPL through `PersistentSandbox.start_for_unit`, so a toolkit REPL that
  never ran and cannot start is the turn's recorded failure, kept for the unit (another toolkit's at its
  first call, `ReplStartFailed` out of the call: a `HarnessFault`). T1-F7: `_reload_holder` names the
  target's REPL and says "restarted" only for a running one. T1-F8: `analyst.toolkit.load_error` reads
  `ToolkitRegistry.problems_of(moved)`.
- 2026-12-04 — Row O1-fix review (`unit_repl_O1fix.md`): F2 a call routed to another environment of a second
  toolkit starts that toolkit's pool alone; F4 `pipeline_target_problem` reads the templates only when the
  holder and its children leave the target out; F6 `_reload_holder` counts pool REPLs as running and words a
  target REPL whose start failed; F9 the catalogue labels children (brief) apart from spawnable definitions
  (spawn); F7 tests added. Awaiting a ruling: F1 (a REPL launched that dies while booting is the call's
  error), F3 (the catalogue built before a regrant applies), F5 (`_children_seats` beside
  `Spawner.children_of`).
- 2026-12-04 — Row O1-fix2: F3 `run_brief` and the job path apply a waiting regrant (`_take_regrant`) before
  `_brief_turn`, so the turn's catalogue reads the grant in force; F5 `Spawner.children_of` returns
  `{instance: definition}` (the pipeline-target check and the analyst's catalogue share it; `_children_seats` deleted).
- 2026-12-04 — Row C1 (module unit_repl; user correction and main's rulings 2026-12-04): the co-lead is a unit
  (`units/colead.py`: `AnalystColeadAgent`, `LinkReviews`, `open_link_colead`, `close_interrupted`,
  `review_task`, `standalone_reviews`), one instance per link under its holder; `units.reach` place
  `submission` (`bind_submission`); `Run.open_member` (kind `member`, in no cap) and `spawned_instances`
  skipping a co-lead's `unit.spawn`; `Unit._turn_start_fields` (the start line's role fields);
  `wiring._builtin_server_config(extra_ro=, extra_env=)`; the pipeline opens and ends each link's co-lead
  (`Chain._open_colead`, `Chain._end_colead`). No REPL for the co-lead (decided, main told).
- 2026-12-04 — Row C1-fix (main's rulings): a co-lead shell or CI store that does not start is the review
  turn's recorded failure (`units.colead.ShellStartFailed`), answered to the holder as `VerdictUnfiled` stop
  `infrastructure` (`roles.VerdictUnfiled`; like a vendor's transient stop it is a passing failure, and since
  module stage_retry the review stage retries it with a fresh review turn),
  never an error answered per shell call; a fault in the co-lead's own code still ends the holder's turn
  (2026-11-18). A stop completed at a resume leaves pipeline members out (`units.run.ledger_parents`, so
  `stopped_set`): no `unit.stop` for a co-lead; `Pipeline.close_stopped` ends each closed link's co-lead
  "stopped by" its stopper before the group's end, as live (review C1 F5).
- 2026-12-04 — Row TT (main's rulings): a unit's shell server is built and started at its first shell-server call,
  never at a turn's start (`Unit._start_processes` starts the REPL alone; a start failure raises out of that call
  as the turn's recorded failure, kept for the unit); its command (activation sourced, bytecode cache seeded) is
  built at that start, so wiring starts no process (`UnitProcesses.add_shell(instance, make, ...)`, the builder
  run in a thread by the host task). Tests: `test_lazy_start.py` (the wiring watched through `subprocess.Popen`;
  the spawned worker's shell at its first shell call; the reviewer starts none).
- 2026-12-04 — Row TT: `SessionDriver` hands its `DrivenTurn` the unit's stop gate (`Role.stop_gate`): after
  the run's stop no request is framed and the session is interrupted (`harness.driven`, `guard.stop`).
- 2026-12-05 — Row AUTH: both SDK runtimes start from `models.logins.resolve_credential`
  (`agent_launcher(credential=)`; `KEY_VARIABLES` gains `CLAUDE_CODE_OAUTH_TOKEN`), name it on
  `session.open` (`credential`, `billed`) and their costs (`billed`), and fail a refused login over
  (`fail_over`: Claude a new CLI process resuming its session; Codex a new app-server over R2e's
  resume path, main's ruling B); Codex's `CONFIG` drops `preferred_auth_method` (ignored by 0.171).
- 2026-12-05 — Row AUTH review fixes: a resumed booking is billed as the dead process's `session.open` recorded (#4); a reopen on the key that fails is `SessionNotResumable` and the driver reseeds (`reseed(history, reason=)`; Codex starts a new app-server, #6); the Codex reset is drained before the refusal is built (no watcher thread, #10); Claude's login signals are cleared at each request's `message_start` (#11); the failover `session.open` carries `booked_through` (#15); a Codex unit's `auth.json` copy is retired at close and before `prune_home` (#8, #9).
- 2026-12-05 — Row ON (user ruling, option A): the overseer in every run, no switch; it reviews every spawn
  the grants and caps let go, and a run in which nothing spawns never calls it. `SEAT_EDITS` and
  `seat_edit_problem` removed with the launch switch that carried them (main's ruling Q1: its model is the
  `overseer` role); `run.start` records `overseer: true`; a run recorded without it resumes without it.
- 2026-12-07 — Row C (module ui_runtime): `SeatError` gains `seat` and `field` (structured, `None` where a refusal names
  none; messages unchanged), set where it is raised in `units/seats.py` and `graph.runtime.check_seat_topology`.
- 2026-12-07 — Row T2 (module ui_runtime): `Spawner._deliver` and `_answer` print a filed report's or answer's
  text from its segments (`agents.roles._reader_segments`, then `bindings.print_segments`; the text unchanged)
  and put them with it (`add_steer(segments=)`, recorded on `inbox.put`) for the run's view.
- 2026-12-07 — Row T4 (module ui_runtime, main's ruling 3): the restart alert on a human channel that posts nothing is recorded once (`recorded` on the refusal line, read as alerted at a resume).
- 2026-12-07 — Row T4 review: `alerted_notices(rows)` factored out of the restore (a `recorded` alert read as raised, tested).
- 2026-12-08 — Module retire, rows RT3, RT4: `TOOL_SETS["retire"]` (`store_space`, `retire_product`), refused at load
  without a store in `reach.stores`; the reviewer template holds it; `Unit.execution_source` appends its tools and
  passes `space`; `Unit._default_prompt` passes `retire=`; `units.wiring` `_wire_retire` (wiring step 9: the space
  check on every executing unit's storing calls, the retire context) and `retirers(run)`.
- 2026-12-08 — Module retire, review fixes F1, F2a, F3, F4, F6: `retirers(run)` names only holders live on the run's quick channel (neither stopped nor unwired), and a storing call refused for space in a unit holding `retire` tells it to call `store_space` (`space_refusal(..., own=)`; F6). F1, F2a, F3, F4 are the store's and the tools' (`store/DOCS.md`, `agents/DOCS.md`).
- 2026-12-16 — Module colead_shell, rows CS2 and CS1 (S7: every review failed `ShellStartFailed`, `No module named 'mcp'`, then `colead.cleanup_failed`, cancel scope in a different task): the review shell starts and closes in one host task (`_ReviewShell` over `wiring._host_shell`, the CI store stopped in that task); its server runs in the toolkit's default environment and each command in the changed package's (`shell_environment`), the submitted tree its shell's root (`_ReviewRegistry`).
- 2026-12-16 — Module colead_shell, row ST4 (S7: `spawn.close_error CancelledError()` at the run's stop): `Spawner.close` cancels a child task once (a second close awaits it, bounded) and records `spawn.close_timeout` once per child; `Spawner.close_problems()`.
- 2026-12-16 — Module colead_shell, row ST4 (F6): `Spawner.close_problems()` names only children still closing after the last close ("still closing after N s") or whose close failed; a late close stays the ledger's `spawn.close_timeout`.
- 2026-12-16 — Module colead_shell, review fix F3: a review stopped while its CI store starts waits for the build thread (`_ReviewShell._made`) before the store stops, so no store server or folder outlives it.
- 2026-12-16 — Module colead_shell, review fix F5 (main's ruling): the review shell's environment is no silent fallback: `colead.shell_env {env, reason}` on the ledger and one line of the review turn's instructions name where its commands run and why (`AnalystColeadAgent.shell_env`).
- 2026-12-16 — Module colead_shell, review of ST2: `Chain._open` halts a session registered while the run is ending and starts no drive (a stop requested during its connect).
- 2026-12-16 — Module colead_shell, stop join fix: `Chain._open` halts a late-registered session with the run's control (`AuthoringSession.halt(control)`); a submit whose gate the halt ends raises `CancelledError`, so `record_counts` writes nothing for it.
- 2026-12-16 — Row R1 (module ui_launch_nav): `unit.turn.start` names its `runtime` (`units.runtime.runtime_name`, the name `driver_for` wires the driver from), so the agent map reads a unit's runtime from the record; additive, no `LEDGER_FORMAT` bump (every reader of the line reads named keys; `TurnRecord.start` keeps the whole dict).
- 2026-12-17 — Row H1 (module ui_harness): the spawner's child opener and `open_link_colead` pass `runtime=runtime_name(unit)` to `open_instance`; every `unit.spawn` names the harness, at launch, spawn and resume.
- 2026-12-17 — Module stage_retry, row SR1: `COUNTERS = ("submits_used", "debates_used")`; the refund counters `colead_refunds` and `infra_refunds` are gone (a stage retries its passing failure within the holder's call, `AuthoringSession.gate_stage` / `review_stage`).
- 2026-12-17 — Module stage_retry, review fixes: `Chain._land_again` runs the restored tree's CI through `AuthoringSession.gate_stage` (a passing infrastructure failure retried in place; one it cannot pass told as the CI pipeline unable to judge the restored tree, uncharged) and writes `record_counts` after a counted landing give-back; the `pipeline.link.reopen` line records the restored session's counters, so a second stop resumes with a charge made at the restart.

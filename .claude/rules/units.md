---
paths:
  - "src/auto_research/units/**"
  - "src/auto_research/guard/**"
  - "src/auto_research/harness/**"
  - "src/auto_research/graph/**"
  - "src/auto_research/agents/**"
  - "src/auto_research/schemas/unit.py"
  - "src/auto_research/schemas/topology.py"
  - "config/units/**"
  - "config/topology.yaml"
  - "tests/invariants/**"
  - "src/auto_research/sandbox/**"
  - "src/auto_research/*.py"
  - "src/auto_research/cli/**"
  - "src/auto_research/hitl/**"
  - "src/auto_research/monitor/**"
  - "config/**"
---
<!-- CLAUDE.md sections moved here 2026-12-16; loaded by Claude Code when an agent touches a file above -->

## 9. Phase 3 — generalize the MTA unit (the active phase)

### 9.1 Scope

**An MTA unit = any agent harness (steps 1, 2) + the MTA membrane (step 3)** (user ruling 2026-11-22, retiring the
2026-10-06 "decided against" list): the unit is usable under any orchestrator, ours or another (a LangGraph graph of
someone else's), and its mechanisms (harness, driver, door, channel, spawn registry, orchestration) are kept as
decoupled as possible: each owns its state and its replay, sharing only the instance id. One unit, configured per
instance; the roles as definitions; a new role costs a definition, not a class.

**Positioning** (investigation 2026-09-27 → 10-06, `tmp_landscape_071526.md` §7b): every primitive is anticipated
(receipts and exit gating: ECT, NabaOS, data-to-paper; taint: CaMeL, FIDES, TaintDroid; scoped citation: object
capabilities, Agent Zero Memory; every-edge validation: EnviSmart, Pydantic AI). What survives: the **composition**, the
**producer-class evidence rule** (what a unit read is navigation; only what a registered tool produced grounds a value)
and **self-laundering** as a named failure class. Describe the system in those terms, never as "the first" of anything.

**Runtimes (ruling 2026-11-22):** the unit runs
on `auto_research` (our harness), `claude-agent-sdk` or `openai-codex`, named by package, chosen per model member. The two callers (§3): an executing analyst,
the librarian and the reviewer run on both SDKs in the live blue and red cells (a holder stays on `auto_research` until K10), through a harness selector.
**Tool mapping:** a runtime's established basic tools (read, web, shell; no edit tool on either SDK, ruling 2026-11-22) are used as they are, their calls logged
into `monitor.jsonl` like the coder's (reads, minting nothing); we provide only what is ours (report tools, `turn_end`,
the channel, `view_receipt`, toolkit tools, papers and literature, the catalog, the REPL's environment tools, the coding
pipeline).

### 9.2 The unit — a membrane around an untrusted agent

The agent (a loop and its model, any runtime) is untrusted like the model alone; every rule sits outside it, on one of
four walls (ruling 2026-11-22). Its hooks may speed a rule up; none enforces one.

```
                      ┌───────────────────── MTA (outside the agent) ─────────────────────┐
 task, human/peer     │ DRIVER (lifecycle)                                                 │
 texts ───────────────┼─► start · send · steer · stop                                      │
                      │    stopped without an accepted turn_end → "file your report"       │
                      │    over budget → grace → stop → recorded failure                   │
                      │    a crash → the unit's recorded failure, parent told              │
                      │    context: our compaction (§9.12) → fork → reseed                 │
                      │  ┌────────────── bwrap jail (reach) ─────────────────┐            │
                      │  │ AGENT = loop + model                               │────────────┼─► model API
                      │  │ (auto_research | claude-agent-sdk | openai-codex)  │            │
                      │  │ basic tools: read, web, shell → logs                │            │
                      │  └──────────────────────┬─────────────────────────────┘            │
                      │                         │ the door (MCP; a direct call in-process)  │
                      │ TOOL SERVER (the guard)  ▼                                          │
                      │  IN:  input validator → toolkit tool (jailed) → receipt minted     │
                      │       channel: message · view_receipt · wait_for_reply · list_peers │
                      │  OUT: write/edit_report → turn_end validator → reports locked;      │
                      │       nothing runs after an accepted turn_end                       │
                      └─────────────────────────┼───────────────────────────────────────────┘
                                                ▼
                filed report + receipt closure: the only output (the agent's final text is discarded),
                                        or an honest failure (recorded)
```

| Wall | Mechanism | Holds |
|---|---|---|
| reach | bwrap, one jail per unit, one launcher | files, processes, network (§9.6) |
| the door | our validators in the tool handler | inputs validated, receipts minted, citation, report lock |
| credentials | each unit's own store keys; its model key inside its jail | a unit acts only as itself |
| the driver | lifecycle outside the agent | one exit, caps, faults, texts delivered, context |

- **The definition** (`config/units/<name>.yaml`, §9.4) configures all four walls: source, model (whose member names the
  runtime), prompt (replacing the runtime's own system prompt), report (judged by its class's jobs, §9.8), tool sets, execution, toolkits,
  coding pipeline, caps, spawn grants (step 5).
- **`auto_research` goes through the same door:** the guard leaves the harness's hooks and sits behind the door, so one
  oracle (`tests/invariants`) judges every runtime by its output; the harness stays guard-free (§8).
- **As built (step 3, 2026-11-22):** every unit's calls pass its door (`guard/server.py`; our loop through `DoorHook`,
  writing its own lines); a driver per unit (`units/runtime.py`: `LoopDriver` for `auto_research`, `SessionDriver` for a
  registered SDK runtime, one session per fresh turn, kept only when filed) owns the lifecycle, with the shared end
  records in `harness/loop.py` `TurnRun` and the SDK turn in `harness/driven.py` (interrupt at acceptance; a request after
  it recorded as `after_accept` only; a steer no request read handed back, a pointer only within its own session; a
  result answering a request last held until the caps check ran, so no request follows a spent window).
- **SDK runtimes (rows AC, AO; `units/runtimes/`):** each SDK process runs jailed over the unit's reach with the
  pass-list environment, an executing unit's in its default environment (ruling 2026-11-22), our prompt replacing the
  SDK's (`conventions.md`, the runtime's tool-name note `prompts/runtime_<package>.md` rendered for the tools the unit
  holds, then the role's file); its compaction off or deferred (§9.12).
  - **claude-agent-sdk:** the door as its in-process MCP server; calls held at PreToolUse until the driver read their
    request and denied once the turn is ending; a stop with a door call in flight ends at its PostToolUse
    (`continue: false`), so the CLI records the result (an interrupt records it as rejected; measured); native results
    go to the driver from PostToolUse; its tools Read, Grep, Glob, WebSearch, WebFetch, Bash, its shell commands run
    through a prefix that unsets the model key (`CLAUDE_CODE_SHELL_PREFIX`; the CLI's scrub switch needs socat and turns
    `bypassPermissions` off). A paper `read_paper` opens is handed to the CLI as the PDF itself, copied into the unit's
    `/tmp` (the receipt and quote checks unchanged), counted toward media pressure as the CLI sends it; the reader's
    buffer is twice the member's request limit; paged reads (rendered page images) count toward media pressure; a session that dies books its streamed requests.
  - The door omits only the tools of the unit's basic tool sets (`read_file`, `web`, the execution tools),
    so the librarian keeps its literature `web_fetch`; the runtime note is rendered for the tools the unit holds.
  - **openai-codex** (0.171): the app-server with the door as Streamable-HTTP MCP behind a gate that runs each call
    under the model's call id once the driver read its request; parallel calls are on (Codex 0.148+), so a request is
    one model response, framed by Codex's raw events (`rawResponse/completed`, before its calls run); its shell is
    unified exec as shipped (`exec_command`, `write_stdin`, background sessions; user ruling 2026-11-22), every call
    logged and counted, a background command's completion logged, leftover sessions cleaned at interrupt, reseed and
    close; shell commands run without network (a Codex permission profile: its seccomp filter, no nested bwrap; the
    app-server keeps the model API and the door); hosted web search; edit, `request_user_input`, plugins, sleep,
    instant interrupt and catalog extras off; the MCP resource tools, which no setting removes, logged as
    `codex.<tool>`; neither the door token nor the model key in its shell; the key in memory only; an accepted
    `turn_end`'s result is held until the interrupt is sent (no pre-tool hook); compaction follows Codex's own order
    (the held results handed back and recorded, then the interrupt, then the fork).
  - A unit member's (provider, runtime) pairing is checked at launch as the coder's is; a documented endpoint needs
    `base_url`; a unit granted the coding pipeline runs on `auto_research` until step 6.
  - **Sessions after a process death** (step 5 R2e; probe P12; ruling 2026-11-23): each session is on
    the ledger (`session.open {turn, runtime, session_id, home, reason, tools_sha256}` once its id is
    known: Claude's id is ours, recorded before its CLI starts; Codex's thread id right after
    `thread/start`; `session.closed`; `session.reseed {reason}`). Its home is kept in the run folder
    (`<run>/.sessions/<instance>`, in no unit's write place, read-only to a reach reading `run` or
    `runs`) and pruned at each process start to the session records (Claude's transcripts, Codex's
    rollouts), so nothing else an agent wrote there reaches its next process. A turn the run stopped in,
    and a kept turn a text resumes in a new process, go on in their recorded session: Claude
    `resume=<id>` (the CLI answers a dangling call itself); Codex a new thread started with raw events
    carrying the old rollout's items and our interrupted answers (Codex 0.171 takes raw events only
    on `thread/start`; a `thread/resume`d thread would frame every request late). The dead process's
    requests are booked from the transcript or rollout, past what the session's last line says it
    booked. The reopened session holds exactly the ledger's conversation: a request the ledger never
    recorded is cut and every call carries the ledger's answer (Claude: its transcript's tail
    rewritten; Codex: the carried items cut). A session that cannot be reopened (record gone, refused,
    a kept turn whose resume died, a changed tool list) restarts from the ledger's rebuild of the
    turn, recorded `session.reseed`; never a silent fresh start. Our compaction's trigger reads the
    rebuilt context before the first request after a restart.

```
                 task (input: receipt)    nudges    peer reports (+ receipt closure)
                           │                │                │
                           ▼                ▼                ▼
  ┌──────────────────────────────────── MTA unit ─────────────────────────────────────┐
  │ definition  config/units/<name>.yaml: source · model · prompt · report · validators │
  │             tool_sets · execution · toolkits · grant · caps                         │
  │ harness     loop · ToolSet · dispatch · budget + grace · context and compaction     │
  │ (guard-free) fault containment · hooks: before_turn inject after_model wrap_tool    │
  │                                         on_stop on_end                              │
  │ guard       exit          one exit · same-batch refusal · filing                    │
  │ (the door)  report        write_report · edit_report · turn_end (validator chain)   │
  │             channel       message · view_receipt · wait_for_reply · list_peers      │
  │             tool boundary inputs validated → run → receipt minted                   │
  │ tools       toolkit tools ─► evidence receipts   (in the unit's execution backend)  │
  │             harness reads ─► navigation receipts (read/list/web/shell)              │
  │             spawn         ─► child units · coding pipeline (only if granted)        │
  │ model inputs: sanitiser in ModelHandle.call                                         │
  └──────────────────────────────────────────┬──────────────────────────────────────────┘
                                             │ the only exit
                       filed report + receipt closure  │  or honest failure (recorded)
```

### 9.3 Invariants the unit enforces and no definition turns off

The trust boundary: a definition cannot relax one; a role's validator may add a refusal, never remove one. Since step 1
they hold for the one unit whatever its definition; `tests/invariants/` freezes each clause per role.
1. **One exit.** A unit ends only through an accepted `turn_end`; a call after it in the batch is answered, never run;
   it locks every report of the turn. Exhausting the cap (after grace) raises an honest failure and records it. No path
   composes an artifact on a model's behalf. The acceptance and the lock are one guard step on the turn's `TurnState`
   (`guard/turn.py`, T1); the refusal of every later call reads that state, so the rule holds at the door. A unit's
   turn also ends when the run or its parent stops it: recorded (`unit.end` "the run was stopped", or `unit.stop`
   and `unit.end` "stopped by <parent>"), nothing filed, nothing composed; a turn whose `turn_end` was accepted before its parent's stop delivers its report
   first (the stop waits for it; `tests/invariants/test_subtree_stop.py`). From a run's stop request, a unit sends no model
   request and runs no tool for the rest of the run (our loop holds at each iteration and before each request, an agent
   runtime's request is recorded `after_stop` and its session interrupted, the door answers a call "not run: the run
   is stopping"; `unit.stop.held`; row TT); every open coding session is halted at the same request (its CI runs
   stopped, its coder's tools answered not run, its coder interrupted, a link still connecting never driven), and a
   gate the stop ends leaves the lead's call cancelled, uncharged; the disconnect and the tree's reset stay in the
   teardown (module colead_shell); a turn whose `turn_end` was accepted still delivers its report.
2. **Runtime-minted receipts.** Every call's output and declared product is hashed and stamped by the runtime, with the
   environment it ran in.
3. **Every value a claim rests on is cited, with a fixed evidence predicate** (what may be cited; only an evidence box
   supports a result of the analysis): a receipt of a toolkit declared in the run's contract
   at a recorded commit (built step 2, run-wide); a pipeline `commit`; a paper by attribution with a locator; the task
   (cite-only). Every harness return, and a toolkit listing (`returns: "navigation"`), is navigation. A typed number is
   text and never a box; only the runtime draws a box; an evidence box's chain reaches the store (row VB, 2026-11-28).
4. **Texts are not evidence:** channel messages and a human's text mint no receipt and widen no citable scope.
5. **Reach is bounded by the run** (ruling 2026-11-22, replacing "monotone down the tree"): every spawned unit's
   filesystem reach, network and environments lie within the run's global scope (the places configured for the run, its
   toolkits' environments, network as the run allows); a unit's grant (what it may spawn, which toolkits it may author into) is set by its parent at spawn, a subset of
   the parent's own (step 6, 2026-11-29); the
   agent count and depth are run-wide caps; asking for more is refused at spawn (step 5).
6. **Commit ⇔ gate ∧ decorrelated review**, one tool per commit, on a branch; no concept of master.
7. **No write outside declared roots:** none into `auto_research`, none into a toolkit except through the pipeline's
   worktree, none into the human's conda environments or package cache.
8. **Contained failure.** A tool or provider exception becomes an `is_error` result or that unit's honest failure, never
   a dead run (F6/F15/E2); `ReactBudgetExhausted` is never caught inside the loop (no composed artifact); at the
   unit's boundary it is that unit's recorded failure (every unit under the root is a child, its failure delivered to its parent,
   a starting seat's too; the root's ends the run, a resumed exhaustion too; step 5, ruling 2026-11-23 two failure scopes). A fault of the harness itself (our code: the receipt
   store, the loop, a hook, a provider class) ends the unit's turn as its recorded failure (`HarnessFault`), never an
   `is_error` the model reads, and its parent is messaged (ruling 2026-11-18: "a harness failure kills the agent, with
   a message to its parent agent"; built step 1). A fault after the guard accepted `turn_end` is recorded with the guard's
   view (`guard_accepted`, T1). A cancel of the running task passes untouched; a `CancelledError` a
   tool raises while nobody cancels the task is that tool's fault (ruling 2026-11-19).
9. **Inputs are validated** (rulings 2026-11-03): the input validator is `turn_end`'s twin, binding what goes in.
   - **Tool inputs, before a call runs** (`guard/inputs.py`): every argument declares a kind (`data`: references into
     the unit's own results; `parameter`: its own reference or `{"value", "reason"}`, omitted ones the manifest's
     default, passed and recorded (a setting's declared default likewise, row VB); `path`; `setting`; `output`; `record`); a manifest without kinds is refused; a brief
     is never a source (its values are typed with a reason). Every declared tool, harness tools included, refuses an
     undeclared argument before running; an undeclared tool name is answered "no such tool found", runs nothing, mints
     nothing (rulings 2026-11-18; built step 1). A `$ref` resolves only the unit's own products, so no echo turns
     another unit's value into its evidence.
   - **Model inputs, before a provider sees them** (`models/sanitise.py`, A2 2026-11-04): a medium the member takes is
     sent; a PDF without a native channel becomes the local parse (text, plus crops for an image-taking member); an
     image for a text-only member or an unreadable document is withheld with a note naming peers that can view it; an
     image or PDF that does not decode is withheld with a note. Same input, same bytes.

### 9.4 What a unit definition holds

One data-only YAML per definition, `config/units/<name>.yaml` (ruling 2026-11-18), validated by
`schemas.unit.UnitDefinition` (frozen, `extra="forbid"`); every choice is a name resolved by `units.definitions`; its
JSON Schema feeds the agent map's forms (6b). Today: `reviewer`, `librarian_io`, `analyst`, and the run-only `overseer` (one in every run) and `colead` (one per coding link, row C1); no grant names a run-only one. **A
field exists only where two roles differ, plus identity.**

| Field | Meaning | Where roles differ |
|---|---|---|
| `name` | = file stem (the only check); by convention also the model role, prompt file and channel address | the librarian's is `librarian_io` (ruling 2026-11-19) |
| `summary` | one plain line on what the unit is for (user 2026-11-30), read by the `spawn` tool's description, `list_peers`, the overseer's team view, `/help` and the agent map | every role |
| `source` | receipt handle prefix; optional, default the instance name (ruling 2026-11-19, replacing "name = receipt source") | reviewer `rev`, librarian_io `lib`; an analyst its instance name |
| `model` | a `models.yaml` role (its first member runs) or one member, `<role>/<member>`; **load-bearing** (C3); a parent may choose any member of the unit-facing roles at spawn (6a row M) | every role |
| `prompt` | file in `prompts/`, after `conventions.md`; load-bearing | every role |
| `report` | report kind (class, fields, statuses); load-bearing | reviewer `reviewer_report`, librarian `literature_report`, analyst `analyst_report` |
| `tool_sets` | in-process tool groups | reviewer `[read_file, web, papers, retire]`, librarian `[literature]`, analyst `[read_file, web]`, co-lead `[read_file]` (a folder is listed with `ls` in the shell; `list_dir` retired, row D1) |
| `execution` | REPLs + the shell server's `bash_exec`, `list_env`, `use_env` | every template (module unit_repl: the reviewer reproduces a disputed value, the librarian checks data against the literature); the co-lead a shell only (no REPL: it runs no toolkit tool) |
| `toolkits` | names from the bound toolkit contract (`toolkit_contract.toolkits()`); non-empty needs `execution`; an executing unit names one or more, each once, unless its reach reads `submission`; the first is its default (its shell, default REPL and agent process start in that toolkit's `default_env`); one REPL per (toolkit, environment), each stamping its own commit (row T1) | every team template `[research_toolkit]`; the co-lead none |
| `caps.react_loop` | an `orchestration.yaml` key, read by production's reader (one source) | librarian `librarian_react_loop_cap`, others `react_loop_cap` |
| `reach` | places by name, resolved per instance (`units.reach`): `read` (`run`, `runs`, `papers`, `toolkits`, `software`, and `submission`, the submitted tree, read-only, bound at each review turn and recorded on `unit.turn.start`, row C1), `write` (`own` only), `stores` (`{store: reader\|producer}`, at most one; keys only with `execution`, row E1); a unit's own toolkits are read without naming them (step 3, L1a); `network` (bool: off jails the unit's REPL and shell without network) and `environments` (`all` or names; `[]` = the defaults only; every named toolkit's `default_env` is within reach; needs `execution`) (step 5, G1) | reviewer reads `[run, papers, toolkits, software]`, `{db: reader}`; librarian `[software]`, `{db: reader}`; the analyst template `[runs, software, papers, toolkits]`, writes `[own]`, `{db: producer}`; every template environments `all`, network on; the co-lead reads `[submission, software]`, no keys, network off; the coordinator's seat edits only summary, model and grant |
| `grant` | the unit's allow-list `Grant(spawn, author_tools, max_agents?, max_depth?)`: the definitions it may spawn, the toolkits its coding pipeline may author into (kind B's target; at most one today, needing a report kind that files briefs and a passing vendor pair), caps only lowering the run's (step 5 G1; step 6, rulings 2026-11-29: a child's grant is the one its parent passes at spawn, a subset of the parent's, omitted = nothing) | templates: `spawn` `[analyst, librarian_io, reviewer]`; `author_tools` only the coordinator's seat edit `[research_toolkit]` |

Grants, a reach's network and environments are definition fields since step 5 (G1); the spawn tool that uses a grant is S1.
A definition names no validator: each report class's jobs are `orchestration.yaml` `report_jobs` (ruling 3,
2026-11-23), checked by preflight `unit_definitions`, bound per run at launch and recorded on `run.start`, so none can be
dropped (§9.8).
Preflight's `reach_excludes_repo` refuses a reach that is, holds or lies inside this repository. Preflight's `unit_definitions` item and
every seat's wiring (`units.wiring.bind_definition`) load the definitions, so a bad one fails at launch naming file and
field; preflight also refuses a report kind the role class cannot file.

**One config file per seat** (ruling 2026-11-22, adopted the same day): definitions in `config/units/` are templates,
frozen at runtime like the rest of this repository; each seat's live config is its own file in the run folder,
`<DATA_DIR>/runs/<run_id>/seats/<instance>.yaml` (the split environments already use: definition in the repo, live
state under the data dir).
- **At launch** every seat's file is seeded from its role's template plus the topology given at launch, by one of two
  routes (ruling 2026-11-22): the agent map (6b) keeps the edited configuration in the browser and hands it to the
  launch; code passes it to the launch call, `run_research(topology=…)` (a `Topology`, its mapping or a YAML/JSON file: each seat's
  definition, `edits` and optional brief). Before
  preflight's paid checks the topology is checked as the templates are (`check_seat_topology`: unknown seat or field,
  report kind, toolkit grants, reach, runtime pairing, pipeline target; refused as `unit.seat.refused`, nothing
  written); the seats' wiring (`wire_seats`) then writes each file and the run's seat record (`<ledger_dir>/seats.json`,
  each file's SHA-256, mirrored on the ledger as `unit.seat`). Every seat runs from its own file, so one analyst can hold
  another toolkit.
- **A seat's file is written once** (ruling 2026-11-23, dropping mid-run edits as unlikely): at launch, or at spawn for
  a child (`units.seats.add_seat`, validated by the same schema, within the run's scope (§9.3.5), hashed into the
  record and the ledger); a different configuration means a new unit (spawn one), except the grant: a parent's
  `regrant(child, grant)` writes a new version of a direct child's file, grant only, the old bytes kept
  (`.versions/<instance>.<n>.yaml`, ledger `unit.regrant`; step 6 K6b, ruling 2026-11-29). A seat verifies its file at each
  fresh turn against the recorded hash; a resume takes no edits and refuses a missing or changed file. No runtime
  process has `config/` in reach.

### 9.7 Subagents per unit — on/off, two kinds

- **On/off by grant:** without a grant a unit declares no spawn tool; declarations never shrink mid-conversation; a
  child spawns only if its own definition grants it. **No general-purpose child** (ruling 2026-11-18): a grant names
  definitions, a spawn instantiates one of them with that definition's scope, a spawn naming anything else is refused.
  Run-wide caps (ruling 2026-11-18; in `orchestration.yaml`, kept by `units.Run`, step 5 G1): `max_agents: 20` (every instance
  created, starting and finished included), `max_depth: 5` (generations from the starting units, depth 0); a grant may
  lower them, never raise them; a spawn past either cap is refused.
- **Instance identity** (ruling 2026-11-18): every ledger event names its unit instance, its definition, its parent
  instance and the call that spawned it; a spawned instance is the name its parent gave it (6a row N), recorded with the spawning call, so it is the same
  on resume; `unit.spawn`/`unit.end` open and close an instance; step 6b's run view is built from these events alone.
  As built (step 1, C3): `unit.spawn` (team `run`, level 3, actor = instance name, data `{instance, definition, parent,
  call}`, plus `model` and `runtime` when known; a coding link's `coder.session_start` names its pipeline's `runtime`;
  additive, no LEDGER_FORMAT bump) and `unit.end` (`{instance, reason}`: "the run ended", "the run's setup failed", "the run failed", "the run
  was stopped", "stopped by <parent>"); every event whose actor is that name carries `MonitorEvent.unit`; a starting unit's instance is its
  name (depth 0), a spawned one the name its parent gave it at spawn (an identifier unique in the run, 6a row N); a monitor over an existing ledger rebuilds its instances. The event
  classes not yet stamped are tracked in §13.
- **Grants** (rulings 2026-11-29, replacing 2026-11-22's "any to any"): each unit's grant is an allow-list on its seat
  file (`spawn`, `author_tools`, caps); the starting units' come from the templates, a child's is what its parent passes
  in `spawn(…, grant=)`, a subset of the parent's (more refused; omitted = nothing; an empty `spawn` declares no spawn
  tool). `spawn` follows the grant's spawn list; `rebrief`, `regrant` and `stop` follow having children (a starting seat under
  the unit included), so a unit whose spawn list is empty still re-briefs and regrants the children it has, its
  prompt's rebrief guidance with them (main's ruling, row 6a X); a regrant that empties a spawn list withdraws
  `rebrief`, `regrant` and `stop` only while the unit has no children (read at the call, so a resume agrees). A unit wanting more asks its parent; it never changes its own grant. A parent may `regrant` an active direct
  child within its own grant (the whole allow-list, checked as at spawn); it applies at the child's next turn start,
  never mid-turn: a widened tool is declared, a narrowed one stays declared in a kept conversation and is refused
  "withdrawn by <parent>"; work started under the old grant (children, a filed chain's links) keeps running and a
  narrowing does not cascade to grandchildren; the child reads a notice that does not wake it. The total agent count is the only spawn
  cap besides depth (no concurrency or spend cap).
- **Kind A — a child unit:** a spawn returns at once with the child's instance name (ruling 2026-11-22); the child's
  filed report reaches the parent's inbox with its receipt closure, which enters the parent's citable scope;
  `wait_for_reply` lets time pass; `message` resumes a finished child on its kept conversation. **Children live for the
  run** (ruling 2026-11-22): peers message them out of turn, so a parent's turn ending or failing stops no child;
  teardown is at run end, `/stop` or the parent's own `stop` of that child (below), leaf to root **by the runtime's topology** (ruling 2026-11-23): one order,
  `units.run.Run.teardown_order()` (the instance table's parent pointers); at `/stop`, a channel failure, the run's end
  and a setup failure the spawn door shuts first, then every child, its turn and its processes, ends before its parent,
  the starting units last. **Built (S1; names and `model` 6a rows N, M):** `spawn(definition, name, brief, grant, model)` in the quick channel of a granted unit
  (`units/spawn.py` `Spawner`): the child's seat file, wiring (`wire_unit`, in the child's own run task) and `unit.spawn`
  are the runtime's; its turn starts from the brief through `Unit.run_brief`; its filed report or recorded failure
  reaches the parent's inbox (kind `report`), and the parent may cite what the report cites once shown it; `list_peers`
  lists a unit's children; a spawned instance's name is its receipt source (refused when taken: an instance, a
  unit's source, a reserved word, a source in the run's receipt store, a run-folder entry); a parent re-briefs a child
  that has filed (`rebrief`, up to `max_briefs` per child), every brief and ask paired with the one report answering it
  (`answers` on the filed record and the delivery; 6a row N); a child holds the coding pipeline when the grant its parent passed lists a toolkit; an interrupted `spawn` is answered from
  the ledger with what was done.
- **The human's words** (user ruling 2026-12-17): only an explicit reply answers a question (a Telegram reply-to; in
  the UI the asker's panel, opened by the thread's Reply). A Telegram reply-to a question already closed (answered or
  timed out) reaches its asker as a steer. A steer typed in an agent's panel reaches that agent. Anything else becomes
  one announcement: the dock box, a plain Telegram message, `/steer all`. It reaches every live unit of the team and
  the overseer, never a coding link's coder or co-lead (`hitl.commands.announce_command`). Each recipient gets one
  `inbox.put` of kind `announcement` (`announce/<id>/<instance>`), all under one `hitl.command {command: announce, to,
  announcement}`; a unit a parent's stop ended is skipped. It is delivered, woken and restored like a steer, and mints
  no receipt; a refusal (empty text, no live recipient) puts nothing and is answered. The terminal shows one question
  at a time, in the order asked.
- **A job to an existing unit** (row RC2, `units/spawn.py` `Spawner.ask`): any unit may ask any unit its channel lists
  (never itself, the human or the coder) a job, `ask(to, brief)`, the brief a `JobBrief` (`question`, `wanted`,
  `start_from`) judged once at the ask by the `job` class's jobs and minted as the receiver's input receipt; it returns
  at once. The receiver answers after its current turn, in a fresh turn of its own definition (keyed `job/<id>`; its
  result report, briefs and counters untouched), filing an `AnswerReport` with its normal citable scope; the answer and
  the receipts it cites reach the asker's inbox (kind `answer`, once, `job.answer` the commit point) and, shown, its
  citable scope. An ask that would close a cycle of units waiting in their turns (open jobs, working children, message
  resumes) is refused (`job.refused`). An answer turn out of turns is that job's failure, also when a follow-up resumes
  a kept answer turn (ruling Q1, 2026-11-24: the asker reads "<unit> cannot answer this question within current round,
  out of turns. you may ask another peer, spawn a subagent on this, or wait for next round."; the run goes on); any
  other recorded failure reaches the asker as such; an account-wide one is a run incident. The asker may end its turn
  with a job open (Q2). A failed answer leaves the kept turn as it was; a filed one becomes it. A resume re-issues open
  jobs by key after every stopped turn; an interrupted `ask` is answered from the ledger.
- **Resume** (rulings 2026-11-22, step 5): the run's ledger is its checkpoint (no checkpoint wheel; LangGraph's
  checkpointer retired, not backwards compatible: runs from before are not resumable). The run keeps one flat instance
  table (parent = a pointer, never an owner); each mechanism replays only its own events per instance, so nothing is
  re-spawned recursively. A run that died mid-turn resumes its units mid-turn, a call in flight answered as interrupted
  by the crash, an interrupted `spawn` answered with what was done (the child is up, named, or it is not); spawned
  children are restored. A resume starts from the shell or the agent map, never over the HITL channel (no
  always-on listener; a message sent while the run is down reaches nothing, and a resumed run drops held updates).
  `LEDGER_FORMAT` is 7 since 2026-12-04 (row T1: `unit.turn.start` names its `toolkits`, `unit.toolkit.view` per toolkit; 6, 6a row S: the router's `route.*`, one analyst, the `brief` class; 5, 6a row N: names, `brief/<n>` keys, `answers`; 4: `author_chain` files one `links` list; 3 since row RC0, `run.start` recording
  each report class's jobs; 2 since row BR): an older ledger,
  or a run whose recorded `report_jobs` this runtime cannot bind, is refused at resume.
  **Built (R2h):** one resume sequence in `run_research`, each step one mechanism's replay over the ledger's rows read
  once, nothing running a model before the start. First the refusals (each `ResumeRefused`; one taken after the lock is
  recorded `run.end {status: refused}`): the run's lock held (before anything is written), an old-format ledger, a finished
  run, a launch mismatch, a ledger holding what only a started run writes but no `run.start`. Then: the launch → the
  starting seats wired → the spawn registry (children wired dormant) → every instance's turns (`Unit.restore`) and the
  router's state (`route_replay`) → the inboxes and unanswered questions to the human (before any child's report is re-put, so a put
  recorded before the crash is delivered once) → `run.resume` → the start → the router at the root's turn it stopped in (re-issued by its `route@<n>` key). At the
  start children's turns go on; a kept-turn resume the run stopped in goes on in its own turn id, its senders waiting
  again; idle seats a text wakes are resumed; a seat stopped in a keyed turn is held busy until its caller re-issues the
  key, so a text waits for that turn. The door's replay (calls in flight answered, drafts) runs where each stopped turn
  goes on. The detached client re-launches a stopped run under `resume=True` (checkpoint: §9.10 row 5).
- **Two failure scopes, by blast radius** (ruling 2026-11-23; the Linux analogy: a user's process dies vs a kernel
  panic): an **agent crash** (its harness fault, its model call or tool failing for it alone) ends that agent as a
  recorded failure, never salvaged; its parent is told and re-spawns if it wants (a re-login). A **run incident**
  (anything that hits every agent: the runtime itself, the host, a shared account's key or credit, a store that does
  not answer a check once its client's retries are spent: transport failure, timeout or 5xx, `StoreUnreachable`, RC0;
  a refusal it answered is not one) stops the run; a shell resume restarts it from the ledger (§above). A `/stop`ped run is resumable, a finished one is not; a finished run clears every inbox still pending before its units end (`inbox.cleared` "the run ended"); a stopped or failed run keeps them for its resume; a coding
  link open at an incident or a stop is restored at the resume (step 6 row K8): reopened from its last submission at
  that submission's base, with its recorded coder and co-lead, at no credit (a submission in flight is not charged),
  the newest patch of later work named to coder and holder; a link in the queue lands again on the recorded verdict
  for the identical change; a commit that landed first is adopted (from `pipeline.land.intent`, else by its trailers),
  its environments built from its diff, never landed twice; a resume is refused, naming the files, for a dirty toolkit
  checkout or a git lock file (a person's work is never reset); every
  unit starts its processes lazily (built R2g, row TT): the REPL inside its first turn, the shell in a host task of
  its own at its first shell-server call, its command built then, so wiring starts no process; a start failure is the
  turn's recorded end and permanent for that unit; a toolkit REPL that never became ready (a ready line at boot) stays failed, the default's at the first turn, another's at its first call; a shell's
  tools listed by a launch probe of each toolkit's real server, preflight `shell_server`). **Spawn restore (built
  R2g):** the registry replays its own lines (`unit.spawn`, `spawn.failed`, `spawn.task` with its source,
  `spawn.report`) into the instance table as recorded; a briefed child is wired again dormant from its seat file;
  an unreported child's turn is re-issued under its `brief` key and its report reaches the parent once; a child
  opened but never briefed, or whose brief no longer reads back, is told to its parent as failed; a parent's
  received citable scope is rebuilt from the reports it was shown.
- **Kind B — the coding pipeline:** author harness + gate + decorrelated co-lead + `approve_edit`. It holds **two
  pointers** (ruling 2026-11-22): its **parent**, the unit instance that spawned it, and its **target**, the toolkit it
  works on, named by the grant (`author_tools: [<toolkit>]`), not inferred from the parent's own `toolkits:` (the default coordinating seat
  declares none and authors into one); any unit whose grant names a toolkit holds it (row K6: the vendors coder ≠
  holder, co-lead ≠ holder, coder ≠ co-lead checked at launch and spawn, the holder naming its pair or taking the first
  passing one, recorded on `pipeline.link.open`; a grant needs a report kind that files briefs, so not the librarian
  today); a chain opens in a fresh, brief, job or continued turn, never in a turn a message resumed (a message is
  conversation, a job is work); the target travels with its authoring session
  (`build_authoring_session(target=)`, `AuthoringSession.target`, passed to gate, review and commit; step 6 row K1). The brief is a `ToolSpec` brief report of the parent's turn (`author_chain`, one per link,
  `specN`; C3 2026-11-04), bound to its session by id and read live (the coder each turn, a revision as a diff; gate and
  co-lead each submission), every read recorded by version hash; the commit locks it, a link closing uncommitted locks
  it too, the commit receipt names the reviewed version; a `depends_on` link that did not commit is shown to the coder
  and co-lead as a fact (`spec1: not committed`; ruling 6, 2026-11-23), control flow unchanged. It returns a `commit`
  receipt or an honest failure; each stage of a submission retries its own passing infrastructure failure in place
  (user ruling 2026-12-17; `tool_author_stage_retries`, tenacity): the CI pipeline again on the same tree, the review
  as a fresh keyed turn of the same co-lead over the same tree, CI report and rebuttal, a landing's re-gate and
  re-review likewise; a cause likely to recur is not retried; spent or recurring, the holder reads one failure naming
  the stage and the submission counts; each retry a `pipeline.stage.retry` line; a commit (git) failure is not
  retried; a commit reloads the holder's registry, so it calls the new tool in the same turn
  (row K7). Every executing unit runs on a **pinned toolkit view** (`sandbox/toolkit_view.py`: one read-only export per
  commit under the data dir, bound by the jail at the toolkit's own path, pinned by owner marks under a views lock,
  pruned at run end and for dead runs); its REPL and registry move to the new tip only at its next fresh turn, where a
  peer on the target reads "<seat_id> has proposed addition of the toolkit: <chain>, of which <succeeded_chain> were
  added and available now." (a job turn moves the view but leaves the notice for the next result turn); a receipt
  stamps the view's commit; each coder turn starts on its worktree refreshed onto the tip (3-way; a conflict returned
  at no credit). Its coder is not a unit; its **co-lead is** (row C1, user 2026-12-04): one run-only `colead` instance
  per link, `<holder>_l<n>_colead`, a member of its holder (in no cap, off the channel, never listed by `list_peers`,
  ended by a subtree stop, its seat file written at `pipeline.link.open` with the link's chosen member), each review
  a fresh keyed turn `review/<k>` through its own door over the place `submission`; a shell only (no REPL: it runs
  no toolkit tool as a registered call, so all it runs is navigation; it runs the submitted tree's code, new
  tool included, through its shell; user D2, 2026-12-04; its shell's server runs in the toolkit's default environment
  and each command in the changed package's environment, recorded `colead.shell_env {env, reason}` and named in its
  review turn's instructions, a change to `envs/` running in the default and judged by the CI pipeline), no network or web, a throwaway CI store per review
  turn for a tree with a store tool, no store keys; a shell or CI store that fails to start is the review's
  infrastructure failure, retried within the review stage; a review in flight at a crash is re-run as a new keyed turn. A unit is told the
  landings of the toolkits it runs and of its author target only; a holder's task catalogue lists its own toolkits and
  those its children and spawnable definitions run.
- **The overseer** (user rulings 2026-11-30, 2026-12-05; `units/overseer.py`): in every run, no switch (row ON, option
  A): a fixed team (no seat may spawn) never calls it and a run in which nothing spawns pays nothing for it (its seat
  file and `unit.seat`/`unit.spawn` lines at launch, no process, no model call); recorded on `run.start` (`overseer:
  true`; a run recorded without it resumes without it); one seat per run, its model the `models.yaml` role `overseer`
  (no seat edits), off the channel, counted in no cap, never spawnable. Every
  `spawn` the run's rules let go (grant, caps, checked first) waits for its verdict (an `ask`, like a message anywhere
  to anywhere and the honest path to a citable value, and a `regrant` are never reviewed; user ruling 2026-11-30), a keyed turn filing an `OverseerVerdict` through its own `turn_end` (class `overseer_verdict`): approval
  lets it go, a rejection's reasons are the caller's answer (resubmission uncapped), a review without a verdict is the
  hand-out's failure, never an approval; 3 failed reviews in a row are a run incident. It judges how work is cut (one
  finishable task, new work, receiver, size, grant, proportion, fit to the caller's whole task), never the science; its
  task holds the hand-out and a view of the team from the instance table and the ledger; its conversation carries
  across reviews. Lines `overseer.request`, `overseer.review` (verdict, reasons, `cost_usd`, `compaction_cost_usd`). A
  resume re-issues a stopped review by key and records its verdict, performing nothing. The default team's coordinator, which
  spawns its working analysts, is reviewed too; the human chooses a fixed or a dynamic team by grants (user
  2026-12-05: the topology experiment cancelled as too expensive). `run.metrics` counts no verdict on work (the
  overseer's, the co-lead's) as a result report, and the overseer is no root of the team's tree (its own spend line).
- **No routing by turns** (user rulings 2026-11-30, built 6a row S): a parent reaches its children in its own turn;
  another round is a `rebrief` (a brief turn `brief/<n>` on the child, at most `max_briefs` per edge); a non-root
  reviewer files to its parent. **Resume** under the router: a topology identical to the recorded one (canonical hash,
  as the launch reads it) proceeds, another is refused naming the difference; whether a human attends is recorded on
  `run.start` (`human_attended`, `human_channel`) and a resume attended otherwise is refused naming the channel; the
  detached auto `run_id` hashes the request and the topology's canonical hash; a human channel given to a root without
  the human edge is refused at launch; a route turn answered from its end record renders its report again, so a resumed
  version keeps its tex/pdf/html.
- **A parent's stop** (user rulings 2026-12-02/03, built rows S1–S7; `units/spawn.py` `Spawner.stop`): a unit with
  children declares `stop(child, confirm)` beside `rebrief`; it ends the named direct child and every unit under it
  (`Run.subtree`, starting seats under it and coding groups included), so a parent ends a stalled child and the work
  below it; the reviewer may stop a starting seat (the human's spawns are its children). Refused (`stop.refused`,
  rules `stopping`, `stopped`, `child`): the run ending, a caller or child already stopped, a unit not the caller's
  direct child; never by restart intensity. **Confirm:** a subtree holding open work (a turn on a brief, with its time
  on the brief and since its last step, also shown in the children table; a job's answer; a turn a message resumed;
  a job asked of a unit outside it; a spawn awaiting the overseer; an open coding session) is stopped only on
  `confirm: true` after a warning for that child in the caller's same turn (`stop.warned`, nothing stopped, the work
  listed); an idle subtree stops at once. A child whose `turn_end` was accepted is waited for first (bounded by
  `runtime_interrupt_timeout_s + child_close_timeout_s`), so its filed report reaches its parent. **The stop, no model
  called:** the mark, written with nothing awaited: every unit of the subtree marked stopped, its kept turn dropped,
  `unit.stop {instance, by, child, call, key, open}` leaf to root, a coding group with an open link one node with its
  own `unit.stop` before its holder's, every task of the subtree's work cancelled; from here nothing of it is spawned,
  briefed, granted, asked, resumed or delivered, and a text to or from it is refused naming who stopped it. Then, in a
  shielded task the call waits for: a job asked of the subtree from outside answered failed once (`job.answer`,
  `stopped`), a job the subtree asked closed (`job.stopped`, the receiver's answer turn cancelled and ended on its
  ledger); per unit leaf to root, each wait bounded by `child_close_timeout_s` (`spawn.close_timeout`; a child is
  cancelled once, a later close waits for it, and the run's checklist names a child still closing or whose close
  failed): its tool call
  aborted, its turns awaited, its processes closed (a starting seat's through `UnitProcesses.close`), its store keys
  revoked, its inbox cleared, `unit.end` "stopped by <parent>"; a stopped holder's open links closed as one node
  (`Chain.close`: committed with its `commit` receipt minted once when the authoring branch holds it, `start_failed`
  with its credit refunded when its program never started, else `stopped`, coder disconnected, tree reset, work saved
  as a patch, credit spent; the group's `unit.end` before its holder's; briefs never opened stranded;
  `pipeline.chain.stopped`); the overseer told (`overseer.notice` kind `stop`, read at its next review; a stop is
  never reviewed, and a stopped caller's spawn under review is reviewed and never performed); `stop.end {parent,
  instance, call, steps}`, the checklist the caller reads with what stays citable (what the subtree filed), the
  brief the stop answers and its restart window. **A stop counts toward the restart limit:** one failed child turn
  in the caller's window, under the brief it answers, else `stop`. The human is not told beyond `/status` ("stopped
  by <parent>"), the ledger and the parent's report (ruling 2026-12-03). **Resume:** stopped units stay stopped; the
  stopped set is read from the ledger before any wiring (`units.run.stopped_set`: every `unit.stop`, plus the
  subtree of a stop with no `stop.end`), and a stopped instance is never wired again, a starting seat included
  (`wire_seats(stopped=)`), its address kept on the channel; `Spawner.complete_stops` completes a stop the run died
  in once, writing only what the ledger lacks (a stopped holder's open links closed from the ledger and git,
  `Pipeline.close_stopped`, no coder started), its `stop.end` marked `resumed`; the interrupted `stop` call is
  answered from the ledger. Oracle `tests/invariants/test_subtree_stop.py`; no `LEDGER_FORMAT` bump.

### 9.9 What dissolves — special cases today, definitions tomorrow

| Special case | Phase 3 | State |
|---|---|---|
| four role classes + `attach_*_runtime` | one `Unit` + four definitions | **built** (step 1; one `wire_unit` for every definition, step 5 W1) |
| per-role `*_turn_problems` | report classes' jobs in `orchestration.yaml` | **built** (row RC0) |
| input checks in `SandboxToolProvider` and the media guard | the unit's input validator | **built** (step 1: `guard/`, the sanitiser) |
| the three tool providers | tool sets composed per definition | step 1 configures them per definition; composition deferred (the door serves today's providers, configured per definition) |
| one toolkit contract | toolkits per unit; producer = toolkit + commit | **built** (step 2; several per run, one per executing unit: step 3, L1g) |
| global allow-list; `PersistentSandbox` for workers only | reach and execution per unit, one launcher | **built** (step 3, L1a–L1d: reach, launcher, per-unit processes, opener and readers); `PathGuard` and `agent_fs_allow` retired |
| the guard on our loop's hooks; one runtime | the guard behind one door, a driver outside the agent; three runtimes | **built** (step 3: door, driver, claude-agent-sdk, openai-codex) |
| one human analysis environment (F18) | toolkit-defined, pipeline-built, per call, fingerprinted | **done** (step 4) |
| role-shaped wiring (`attach_*_runtime`) and a role-name parent map | `wire_unit` from a definition; a spawned unit's parent its instance's pointer | **built** (step 5 W1, S1; starting units still reach their parent by the graph's routes until 6a) |
| LangGraph's checkpointer | the ledger as the run's checkpoint, each mechanism replaying its own lines | **built** (step 5 R2a–R2h) |
| processes started at launch (`start_seat_backends`) | every unit's processes started at first use (the REPL at its first turn, the shell at its first shell call) | **built** (step 5 R2g) |
| `merge_flow` and `author_chain` for the lead only | the pipeline granted per unit, targeting its toolkit | **built** (step 6) |
| `assign_to`, `DebateToConverge`, LangGraph | a `Topology` of seats; the router runs the root, every other edge in a unit's turn | **built** (step 6a rows L, S) |

### 9.11 Open questions

1. ~~Where definitions live~~ — ruled 2026-11-18 after surveying Codex, Claude Code, Google ADK, CrewAI,
   LangGraph/deepagents and DeepSeek's super-agent prototype: one YAML per definition (§9.4); prompts stay in
   `prompts/`; a topology file names the starting units and their parents.
2. ~~Routing~~ — ruled 2026-11-30: no routing by turns; our own router runs the root, every other edge inside a
   unit's turn (6a row S).
3. ~~Jail without `bwrap`~~ — ruled 2026-11-09: jailing is unconditional; no working jail, no launch.
4. **The librarian's toolkit:** literature search as a toolkit package (`lib_utils`), or `auto_research/sources` and no
   toolkit.
5. ~~F21~~ — closed 2026-11-09: the default REPL starts in `envs/analysis/` without a boot file.

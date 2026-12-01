# `auto_research.guard` — the MTA guard

## Purpose
The guard is the set of rules that make a harness loop a Minimal Trustable Agent (CLAUDE.md §2b,
§9.3): one exit, a validated report, receipts, the quick channel. Step 1 of Phase 3 moves these
rules out of the loop body and the providers into this package, as hook implementations
(`harness.loop.Hook`) and tool sets (`harness.tools.ToolSet`), with behaviour unchanged. Step 3 then
ports the guard to other agent SDKs (the step-1 harness plan).

## Architecture
- **Beside the harness, never inside it.** The harness (`auto_research.harness`) knows nothing of
  reports or receipts and never imports this package. The guard reaches the loop only through the
  harness's hook points and as tools composed into the loop's tool set.
- **No eager imports.** `guard/__init__.py` imports nothing, so each submodule loads only what it
  needs. `guard.report` reads `agents.react`, and `agents` imports the guard back. The cycle stays
  safe because `agents.react` re-exports the moved executors lazily (module `__getattr__`).
- **The turn's exit state (`turn.py`, step 3 T1).** `TurnState.report_class` holds the turn's result report class (`report.result_class`), which the door writes as `class` on `turn.accepted` (2026-11-30). One `TurnState` per unit turn, owned and
  written by the guard, never by the harness: which terminal call the guard accepted (`accepted`)
  and how many guarded non-terminal calls are running (`in_flight`; a terminal call is never counted,
  so a `turn_end` refused while others are in flight never counts itself). The guard records an acceptance where it
  accepts: `execute_turn_end` (a fresh turn) and `ChannelGuard` (a resumed turn's `turn_end`, the
  filed report standing). `accept` runs the turn's lock first, so the lock and the acceptance are
  one step; a second acceptance in one turn raises (`RuntimeError`, a wiring fault: the exit rules
  refuse every call after the first). `AgentRole._react_loop` makes one per loop (a loop of its own, such
  as `drive_authoring`'s, has its own) and passes it to `loop_hooks.tool_set` (the report
  tool set and the channel record into it) and `loop_hooks.role_hooks` (the exit hooks read it).
  This is what lets the exit rules hold behind the tool server's door with no loop object
  (rows TS, DR). The harness still keeps its own `ctx.terminal_call` to end its
  loop; the harness's fault record reads that one. It is set only once the whole
  wrap chain has returned, so a fault raised on the way out of an accepted call records
  `accepted_then_faulted: false`; the same record then carries the guard's view, `guard_accepted:
  true` (from `Filing`), so it says the turn's reports were accepted and locked. `ParentNotice` reads
  the guard's view (`TurnState.accepted`, step 3 DR2), so the parent hears that the `turn_end` had
  been accepted on that path too, and on a driven turn (`harness.driven`), which no loop object
  ends. **A closed turn** (`TurnState.close(reason)`, DR2): the driver records the end it decided (a
  spent budget, a failure, a stop); from then on `refusal` answers every call, `turn_end` included,
  and `accept` raises, so a decided end and an accepted `turn_end` exclude each other (the driver
  and the door share one event loop; `execute_turn_end` validates and accepts with no await
  between). `close` returns whether it decided the turn: `False`, and nothing changes, when the turn
  was closed already or its terminal call was accepted first, so the driver never records an
  accepted, locked report as exhausted (DR review F6). `on_accept`, when set, is told right after an
  acceptance (the driver of a turn on another runtime interrupts it there, ruling C6).
- **The exit guard (`exit.py`, B1; T1).** Two rules over a `TurnState`, callable without a loop:
  - `refusal(turn, name)`: once `turn` holds an accepted terminal call, a call is answered and never
    run (the door calls it before dispatch; `NOT_RUN` text unchanged); in a closed turn likewise
    (`CLOSED`).
  - `stop_answer(turn, stop)`: a unit that stops calling tools while nothing is accepted is told how
    to file (`TERMINAL_REQUIRED_NUDGE`); a `refusal` or `transient` stop gets nothing (the driver's
    "file your report").
  Three hooks adapt them to the `auto_research` loop (`loop_hooks.role_hooks`), each holding the
  loop's `TurnState`:
  - `SameBatchRefusal` (`wrap_tool`): `refusal`, then a non-terminal call counted in `in_flight`
    while it runs.
  - `TerminalRequired` (`on_stop`): `stop_answer`.
  - `Filing` (`on_end`): the filed form (`turn.accepted`) goes on the unit and on its turn's outcome;
    a filed end with nothing accepted in its state raises (`RuntimeError`, a wiring fault); an
    unfiled end records whether a draft was written; a failed end after the guard accepted records
    `guard_accepted: true` (absent otherwise, so every other failure record is unchanged).
  Importing `guard.exit` still loads `harness.loop` (the hook base classes) and
  `auto_research.models`; `turn.py` loads nothing of ours, and the two rules need only it and
  `harness.tools`. `stop_answer`'s `stop` is our `ModelResponse.stop` vocabulary; an SDK's stop event
  is mapped onto it by the driver.
  The role's own end state (the kept turn dropped after a failure, E12) stays in
  `loop_hooks.RoleEnd`, which subclasses `Filing`.
- **The report tool set (`report.py`, B1).** No provider declares `write_report`, `edit_report` or
  `turn_end`. `loop_hooks.tool_set` composes them beside the provider's tools (`compose`). Each one
  sits where the provider declared it before B1, so every definition, its key order and the list's
  order are unchanged (`tools_sha256` and every prompt are byte-identical; see Interfaces). Each
  surface names the provider tools on either side of the place (`follows`, `precedes`):
  - an executing analyst (`SandboxToolProvider`): after its `read_file`/web tools, before
    `list_env`/`use_env` and its extra tools;
  - the reviewer and an analyst without execution (`ReadOnlyToolProvider`): after every other tool
    it declares; the edit pair and `turn_end` before the extra tools;
  - the librarian: after all of its own tools.
  A provider tool found on neither side as named raises `RuntimeError` at the view (`_place`), so a
  new provider tool cannot move the report tools silently: `loop_hooks.tool_set` raises it before
  any model call.
  The tools act on a `ReportSurface`, read live at every view and every call (as the providers'
  branches read their attributes). A surface holds:
  - the edit pair's definitions and its executor;
  - the unit's validator (`turn_end` is declared only with one);
  - its warnings;
  - its lock.
  `surface_of` builds the surface of today's three report-writing providers (a job's answer workspace,
  row RC2, before any of them); a unit's validator
  (`units.unit.Unit.validate`: every report of the turn through its class's jobs, row RC0) is passed
  in and replaces the provider kind's, which runs the same pipeline for the provider's own class (the
  sandbox provider's workspace class, `literature_report`, or a read-only provider's `turn_end_validator`
  followed by every open brief's jobs). The flags are the loop caller's: a unit's come from its definition
  (`Unit.free_tools`, `turn_end` terminal). One
  view reads `provider.tool_definitions()` and the surface once (a `ToolSet.live` part; each
  report-tool call reads the surface again).
- **Report validation as a CI-style pipeline (`jobs.py`, row RC0; user ruling 2026-11-23).** A report
  class (a result report kind, a brief kind, the co-lead's verdict) runs an ordered list of named jobs,
  each listed under one of `parse`, `resolve`, `evidence`, `route`, `render` and run at one stage (a
  write, or `turn_end`). The classes' job lists are configuration (`orchestration.yaml`
  `report_jobs`, frozen for the run, ruling 3); the checks are named in `agents.report_jobs`.
  `jobs.run` holds two rules for every class: a report's `parse` problem stops that report's later
  jobs, and `render` jobs run only once every other job of every report of the turn is clean. A
  refusal lists each problem under `<report> · <job>:` (`grouped`; `result`, or `brief <id>`), the
  report's own words unchanged; `turn_end`'s header and footer are as before. A write runs the
  class's write-stage jobs on the parsed draft (the editor's own parse first) and, once accepted,
  notes its `resolve` and `evidence` jobs at `turn_end` ("turn_end will refuse until these are
  fixed:"). `UnitTurn` (what a turn's jobs read, moved here from `units.unit`) carries `records`, the
  unit's view of the store's records, and a per-run `memo` (the citation pass is computed once for its
  two jobs).
- **Fail closed.** A `turn_end` that runs while its unit holds no validator (a model call's snapshot
  outliving the role's validator) is refused with `TURN_END_UNAVAILABLE` and keeps the turn open; it
  never accepts unvalidated. A report tool runs only through the report surface, so a provider with
  no surface that declares `turn_end` itself is refused the same way (ruling by main, B1 review).
- **The librarian keeps its own editor.** Its `LiteratureReport` document (`LIBRARIAN_BLOCKS`), its
  notes (handles not opened in this pass, its own shape notes), its outline wording and its
  validator (`turn_problems`, with its own refusal texts) differ from the shared
  `execute_edit_report` over a `ReportWorkspace`. Moving it onto `ReportWorkspace` would change what
  the model reads, so its surface serves `LibrarianToolProvider._edit_report`, `turn_problems`,
  `_warnings` and `_lock` through the same tools. Its lock refusal text is the shared one.
- **The channel guard (`channel.py`, B4).** The quick channel (E12) as a tool set composed beside
  the seat's own and a `wrap_tool` hook acting by tool name, so its rules hold whichever tool set
  declares a tool (the provider, the report tool set). `Channel.tool_set(base, *, provider, free,
  terminal)`: a fresh turn is `base` then `message`, `list_peers`, `view_receipt` and, when `base`
  declares none, `wait_for_reply` (read live; `wait_for_reply` and `list_peers` free); a resumed
  turn declares exactly the kept definitions in order (both are `ToolSet.live` parts; a declared set never shrinks
  mid-conversation), the channel's names run by the channel, every other by `base`'s tool of that
  name, else `provider.execute`. `loop_hooks.tool_set(..., channel=)` composes it and checks the
  terminal names on the final set, so a resumed turn is checked against the kept definitions.
  `ChannelGuard` (`Channel.hook`, innermost `wrap_tool`): a call the harness answers itself
  (`harness.loop.harness_answer`: no such tool, garbled or undeclared arguments) passes untouched; then
  `wait_for_reply` with no working coder is the channel's wait; `turn_end` is refused while a seat
  this one resumed is still in its turn, and in a resumed turn answered without running ("Turn
  ended. Your filed report stands as filed.", accepted); in a resumed turn a `RESUME_CLOSED` name is
  refused. **Spawn (step 5 S1):** a seat holding a spawn right (`Seat.spawn`, the run's
  `units.spawn.SpawnRight`, given when its grant names any definition to spawn or it has children, row
  6a X) declares `spawn(definition, name, brief, grant?)` (only when its grant lists a definition),
  `regrant(child, grant)` and `rebrief(child, brief)` last
  (`SpawnRight.tool_defs()`; the child's allow-list chosen from the seat's own grant, omitted nothing:
  CLAUDE.md §9.7 Grants; the child named by its parent, row 6a N), from the start of its conversation;
  `ChannelGuard` runs each with the call's id (recorded on the child's `unit.spawn` or the re-brief's
  `spawn.task`), answered at once with the child's name or the refusal as an error;
  `list_peers` adds the children table (`SpawnRight.table()`), and `wait_for_reply` counts working
  children as outstanding. **Ask (row RC2):** a seat holding an ask right (`Seat.ask`, the run's
  `units.spawn.AskRight`, every unit of a run) declares `ask(to, brief)` after `spawn`, its `to` the units
  its directory lists but itself; `ChannelGuard` runs it with the call's id (a job is `<asker>/<call id>`),
  answered at once with the job's id or the refusal as an error; `list_peers` adds the open jobs, and
  `wait_for_reply` counts the units answering them as outstanding; `ParentNotice` stays silent for a
  `job` turn (the registry tells the asker); an `ask` the run stopped during is answered from the ledger
  (`_interrupted_ask`: the job its call sent, or none). `_parent_of(seat)` is the unit's parent pointer
  (`spawned_parent`: `Unit.parent_instance`, set for every unit under the root, a starting seat's included), else
  the human (the root's), for `ParentNotice` and `SeatRouter._resume`; `ParentNotice` leaves a spawned unit's fresh
  turn to its spawner (which delivers the failure once) and tells the parent of a resumed turn's fault.
  The channel reaches the seat and its coder only through `Seat` and `CoderLink`, built by
  `agents.roles.seat_channel` / `_coder_link`. `Inbox.delivered` records the texts shown
  (`RunControl.shown`, an `inbox.shown` line naming their ids and the turn) before noting them, so a
  resumed run's pending inbox is put − shown (step 5 R2c, `run_control.inbox_state`). `Inbox.inject` attaches the
  figures an entry shows (a child's delivered report's, `InboxEntry.figures`) as images on its message
  (`Injection.figures`), each once per session within the image budget (`Unit.attach_figures`, R7); a figure past the
  budget is named under the text by its receipt handle. The boundary hooks `Inbox`, `CoderEvent` and
  `ParentNotice` live here (re-exported by `agents.loop_hooks`, whose `role_hooks` places them).
  The module imports `auto_research.agents` only inside functions.
- **Report text copies (B5c, user ruling 2026-11-20).** After every accepted `write_report` /
  `edit_report` (the result or a brief), every `author_chain` that filed briefs, every
  `submit_for_review` / `respond_to_review` (`COPY_AFTER`) and every accepted `turn_end`,
  `write_report_copies(provider)` writes a plain-text copy of each report of the turn (the result's
  document with its state, each brief with its version, lock and receipt, the librarian's report)
  into the `reports` folder of the seat's own agent folder (`sandbox.workspace.report_copy_dir`),
  where `read_file` reaches it. A read of a copy is navigation, never evidence; the JSONL record stays
  beside the ledger, out of reach. A `reports` folder or copy that is a symbolic link is left alone
  (`O_NOFOLLOW`); a copy that cannot be written costs the copy, never the call.
- **Link tags (B5c).** `CoderEvent.wrap_tool` stamps a holder's chain-driving calls (`LINK_CALLS`, a
  text to the coder, a wait while a link is open) with the link's `link` and `brief_id` on their
  `tool_result` line (`link_tags(provider)`: the link open before the call, else the one it opened).
- **The tool-boundary guard (`inputs.py`, `receipts.py`, B23).** Every guarded tool's executor runs
  through one wrapper, written against `(tool name, arguments, the unit's Scope, call id) ->
  ToolOutcome` with no loop object (the step-1 harness plan: minting lives in our own tool handler, so step 3 runs
  the same functions inside an MCP tool handler).
  - *Tool inputs* (`inputs.py`, §9.3.9): the call's context (`call_context`: the shell's folder and
    environment, record pins with the store's bound, the manifest's defaults, figure and `output`
    arguments in the call's own folder `<cwd>/products/<fn>/<call id>`, `runtime_only`); the
    validator (`validated`: a tool whose `returns` cannot be recorded refused as one whose kinds
    cannot be checked, `provenance.inputs.returns_problems`; then argument kinds, then `$ref`s
    resolved against the unit's own receipts only, typed reasons set aside); the manifest's
    defaults in the context cover parameters and settings (`declared_defaults`); the products folder made (`made_products_dir`); no `path`
    argument inside a store's folders (`store_location_problem`).
  - *Receipts* (`receipts.py`): an in-process tool (`guard_call`) mints by its `Mint` rule after it
    ran; a toolkit or shell call an execution backend runs (`guard_toolkit_call`) is prepared, its
    inputs hashed (`hash_inputs`), bracketed in the unit's store (`bracket`), receipted
    (`provenance.capture.receipt_call`) with the environment, commit and toolkit root the backend
    reports (`Stamps`), the manifest's roles (`flat_returns(entry.returns)`, none for the shell) and
    the arguments its default filled (`defaulted`: the context's `defaults` the model left out) on
    every receipt, and its products' flags stamped; a coding-pipeline submission mints its
    `commit` (`guard_commit`); a paper's receipt is reused run-wide or minted and admitted
    (`paper_receipt`); a page's `web` receipt (`mint_page`).
  - *Refusal order and side effects are the providers' before B23*: a reach refusal, then the
    context (shell environment, record pins), then the backend's environment routing, then the
    validator, the products folder, the store location; a refusal mints nothing, and an executor's
    `NotRun` (refused before any work) is never minted.
  - *Execution stays with the providers*: the sandbox call, its timeout, the shell command's
    activation, the environment routing (it picks where code runs from the sandbox's catalogue; the
    guard records `env` as runtime-only and stamps what the backend reports), the in-process reads,
    the web fetch, an executing analyst's figure catalog and `results`. Each provider's `execute` routes a call
    through the guard with its execution (`SandboxToolProvider` is a `ToolBackend`).
  - *The ledger*: the wrapper returns the call's context and receipt call id on the `ToolOutcome`;
    `agents.loop_hooks.ReceiptLedger` (`wrap_tool`, placed by `role_hooks` as `Receipts`) puts them
    on the call's `tool_result` line (`run.ledger`), the result receipt on its history part, and
    pins what the call produced for compaction.
  - *Import footprint*: `inputs.py` and `receipts.py` load `harness.tools`, `provenance`,
    `schemas`, `toolkit_contract` and `config_paths`, never `harness.loop`, `models` or `agents`
    (pinned in a fresh interpreter by `tests/test_guard_tool_wrapper.py`). The package's own
    `auto_research/__init__.py` loads the graph lazily since step 5 (W1, PEP 562), so a plain
    `import auto_research.guard.…` loads no pipeline; the measurement still sets that `__init__` aside.
  - *An unknown tool*: a name the backend does not know gets the harness's answer word for word
    (`NO_SUCH_TOOL`, the same text as `harness.loop`'s), before a call id is allocated; nothing runs or
    is minted.
  - *Producers*: `mint_result` mints only under a listed harness producer
    (`provenance.store.HARNESS_PRODUCERS`) or a declared toolkit's; any other name raises
    (`ValueError`, a wiring fault). The brief's receipt (`mint_brief`, producer `TOOLSPEC_PRODUCER`)
    lives here, re-exported by `agents.react`, so the commit receipt reads nothing from `agents`.
  - The librarian's reads present a receipt they mint (its pages are read back from the stored
    text), so they call `mint_page` and `paper_receipt` at that point.
- **The tool server's door (`server.py`, step 3 TS).** One door through which every call into the
  unit's own tools passes, whatever runtime drives the unit (§9.2; ruling R6: a runtime keeps its own
  read, edit, web and shell). A `Door` is built from the unit's composed tool set (exactly what
  `loop_hooks.tool_set` composes: the same `Tool` objects, so receipts, ledger lines and result texts
  are the in-loop ones) and the turn's `TurnState` (required). Per call, in order:
  - after a fault of our own code (`Door.fault`): answered, never run;
  - serialisation over the turn's `in_flight`: a terminal call waits for any other terminal call,
    is refused at once while any other guarded call is in flight (`STILL_RUNNING`, naming the
    running calls; main's ruling 2026-11-22: an unbounded call such as `wait_for_reply` or
    `author_chain` never holds the turn open, and the model files again once it returned), and
    holds the door while it runs; a non-terminal call waits while the door is held, then counts in
    `TurnState.running()`. In the `auto_research` loop a terminal call always runs alone, so
    `in_flight` is 0 there and nothing changes;
  - `exit.refusal`: nothing runs after an accepted `turn_end` (checked after the wait, so a call
    queued behind an accepted `turn_end` is refused);
  - the caller's `wraps` (`CoderEvent` link tags, `OnResult`);
  - the call's record (`receipts.call_record`, the B23 ledger sink): the result receipt's handle,
    `call_context`/`call_id`, a failed call's own `stdout` where its text holds its stderr (the one
    part of its `ToolResult` stored nowhere else, step 5 R2d), the produced and paper pins
    (`session["produced"]`);
  - the channel's rules (`Channel.hook`, the `ChannelGuard`);
  - the harness's own answers (`harness.loop.harness_answer`: no such tool, garbled, undeclared
    arguments, the same texts), then the tool.
  `Door.call` writes the call's `tool_call` line before and `tool_result` line after through its
  `ledger` (a `harness.loop.LoopHost`, the role's `RoleHost`), in the loop's shape;
  `Door.dispatch` runs the same chain and writes no line, for a host that writes its own.
  Transports: (a) `DoorHook`, in-process, for the `auto_research` loop (row DR wires it); (b)
  `sdk_mcp_server`, the claude-agent-sdk's in-process MCP server; (c) `DoorHttpServer`,
  Streamable-HTTP MCP on loopback behind a bearer token (the coder's `EscalationServer` pattern,
  sharing its `LoopbackServer` and `with_bearer_auth`). (b) and (c) serve one lowlevel MCP server
  (`mcp_server`): raw schemas, no schema pre-check (every refusal is the guard's text). Results are
  text plus images (`mcp_content`, in a worker thread, ruling A3: a paper's first parse is a long
  Docling run): each medium through the model-input sanitiser for the member (MCP carries text and
  images, so a document goes as its local parse), then the adapters' own media handling
  (`models.providers._media`, reused: the bytes checked against the receipted hash, an image that
  does not decode withheld with a note, a declared type corrected to the bytes' own, the
  provider's shape and size limits with re-encoding; `limits` from `models.providers.media_limits`),
  so §9.3.9 holds on MCP. The HTTP server keeps FastMCP's loopback DNS-rebinding protection.
  - **Call ids.** Neither runtime hands the model's call id to an MCP handler, so `Door.call` takes
    no id from the transports: the driver or runtime adapter supplies `call_ids(name, arguments)`,
    answering the runtime's own `(call_id, iteration)` (rows AC, AO fill it). Its contract:
    - fed by an event the runtime orders **before** the MCP request: Claude's PreToolUse hook
      (`tool_use_id`; the CLI awaits it before calling the tool), Codex's `item/started`
      `mcpToolCall` notification (awaited); never a stream read racing the request (an assistant
      message's tool-use block is read by another task);
    - two identical calls (same name and arguments) are answered in the order of their pre-call
      events;
    - each id is answered once: an id used twice in one turn is the door's fault (`on_fault`),
      never silently shared;
    - an awaitable answer is waited for `CALL_ID_WAIT_S` (10 s), then the door mints an id; with no
      answer the door mints `door_<8 hex>_<n>`, both lines carrying `call_id_minted: true`;
    - a resolver that raises is the door's fault.
    `Door.call` returns `(call_id, outcome)`, the id it used with the outcome, so the driver keys
    the call's result by id (two parallel calls of one tool never swap results).
  - **One door per turn.** A door's fault, the documents its lines carried and its `TurnState`
    belong to one turn. The MCP servers take the door or a callable the driver points at each
    turn's door, read at every request, so nothing of one turn reaches the next.
  - **`store` and `session` are required** on `Door`, so a transport-hosted unit never drops a
    receipt handle or a pin by omission.
  - **The bearer token's variable** is `AR_DOOR_TOKEN` (`DoorHttpServer.token_env`): the runtime's
    process reads it, so row AO adds it to that process's variables
    (`sandbox.agent_env.agent_env_names(sets=...)`).
- **The door's replay at a resume (step 5 R2b; design R1 §1, the door's row; CLAUDE.md §9.7
  Resume).** The run's ledger is its checkpoint; the door owns two things a resumed turn needs, each
  replayed from the ledger rows alone (`monitor.events.read_rows`), keyed by `(instance, turn id)`
  (the rows' `actor` and the history turn). Both only read and return state; the run's resume
  sequence (row R2h, through the driver's restore, R2d) picks the unfinished turns and acts.
  - *Open calls* (`server.open_calls`): the calls of a turn's last model request (its last `model`
    history part) with no `tool_result` line of the instance, in call order; a call of the
    runtime's own tools counts as answered by its `runtime_tool_result` line (step 5 R2e: one still
    running at a kill is answered on our record too; the SDK session shows its own answer). Each is
    `started` (its `tool_call` or `runtime_tool_call` line is recorded) or not. `record_interrupted(host, call, rows)` answers it through the same line a
    live result takes (`result_line`, the door's own `tool_result` writer, now a module function):
    `is_error`, `interrupted: true`, with its history part, so the conversation rebuilt from the
    ledger (`agents.history.rebuild`) reads exactly the answer the ledger holds, and a second replay
    finds the call answered. The answer is the tool's own when its owner registered one
    (`answer_interrupted(tool, answer)`, ruling 2026-11-23: an interrupted call is answered with what
    was actually done; `answer(call, rows) -> text | None`), else "`<tool>` was interrupted when the
    run stopped at `<time>`; its result was not recorded. Call it again if you still need it." (a
    call that never started: "`<tool>` was not run: the run stopped at `<time>` before it started.
    ..."); `<time>` is the last row's, in UTC. The report tools register theirs (`guard.report`):
    a write whose own `report.saved` line (its call id) is recorded was saved, and the answer names
    the version the draft restores to; a `turn_end` whose `turn.accepted` line is recorded is
    answered as accepted (a `ToolOutcome`, not an error: the turn is filed, nothing to file again).
    The spawn tool registers its own (row S1, `guard/channel.py`). A
    tool's owner registers at import, so the resume sequence imports the unit wiring (which loads
    `guard.report` and `guard.channel`) before it answers.
  - *Report versions* (`report.py`): after each accepted write to a report of the turn (the calls of
    `COPY_AFTER`, `_composed_execute`, right after the tool ran), `save_versions(provider, turn)`
    writes every report whose bytes or state changed this turn as a create-once version file beside
    its record, `<record stem>.v<k>.json` (a brief's `<record stem>_brief_<id>.v<k>.json`; `k` one
    past the highest present, `O_EXCL`), and queues it on `TurnState.saved` tagged with the call
    the door is running (`guard.turn.CALL`, a context variable `Door.dispatch` sets). A brief's
    version carries its `state` (`locked_by`, `receipt`, `stranded`, `queued` in the cycle's
    queue). The door writes, after each call's chain and before its `tool_result` line, only that
    call's own `<role>.<action>.report.saved` lines `{turn, call, target, version, sha256, file[,
    state]}` through its host (the loop's `ctx.host`, or the door's own ledger on a transport), so
    two calls in flight at once never write each other's; then, for the `turn_end` the guard
    accepted in that call, `<role>.<action>.turn.accepted {turn, call, tool}`, after the
    acceptance's effects (the lock, the briefs' receipts) and their version lines: the acceptance's
    own commit point. A version file without its line was never saved. The record file is
    still rewritten at each write as the current copy every reader opens (the roles, the text
    copies, the freeze suite's drivers); the versions sit beside it, out of every reach.
    `report_drafts(rows)` returns each turn's latest version per target (first-saved order, the
    briefs' filing order) and `filed` (a `turn.accepted` line, or a `turn_end` result not an
    error); `restore_reports(provider, reports, turn=None)` puts every target back on the unit's
    report surface or raises `RestoreError`, never skipping one: the result (its record rewritten to
    the version); each brief re-created from its version on a fresh turn's surface (value, lock,
    receipt handle, stranded flag; no link bound, a link in flight being reset at the incident),
    into the workspace's and the cycle's briefs, and the cycle's queue as saved; a filed turn's
    result locked (a brief of a filed turn saved unlocked raises); the text copies rewritten. Not
    restored: the cycle's `brief` decision (its rationale), the chain driver's attempted links
    (R2d/R2f and step 6 own the chain).
  - *Residual:* a fault in the call's chain after a version was saved and before the door writes
    its line (a wrap hook raising on the way out) leaves that version uncommitted (its file without
    a line, ignored at a resume); the fault ends the unit's turn as its recorded failure anyway.

## Interfaces / Contracts
- **Tool-boundary parity (B23's contract).** For each role, driven through the freeze suite's
  drivers, the receipts minted, the ledger's `tool_call`/`tool_result` lines, `ledger_calls` and
  every tool result text equal the pre-B23 capture (`tests/test_guard_tool_wrapper.py`, fixture
  `tests/fixtures/guard_tool_wrapper_parity.json`; regenerate only for a meant change:
  `REGEN_GUARD_TOOL_WRAPPER_PARITY=1 pytest tests/test_guard_tool_wrapper.py -k regenerate`).
- A refusal of the tool-boundary guard is an error outcome the model reads; the call does not run
  and nothing is minted.
- **The ledger sink (B23 residual, closed at step 3 TS).** A call's record (`call_record`: its
  result receipt, `call_context`, `call_id`, pins) is written by the loop's `ReceiptLedger` hook and
  by the door, one function for both.
- **Door parity (TS's contract).** Each role's turn of the B23 scenario run with its tools served by
  the door records exactly what the same turn records on the loop's own path (receipts, `tool_call`/
  `tool_result` lines, `ledger_calls`, result texts), in both hostings: the door writing the lines
  (`Door.call`), and through the claude-agent-sdk's MCP server driven by the SDK's own router (the
  executing analyst's and the holder's turns, the resolver naming the loop's call ids, the texts the model
  reads from the MCP content compared too) (`tests/test_guard_door.py`, compared run against run,
  no golden file). The production loop already runs through the door (`DoorHook`, placed by
  `loop_hooks.role_hooks`, row DR3); the test swaps that `DoorHook` for a door built from the
  production door's own parts plus the ledger (and the loop's `CoderEvent` for the holder's link
  tags), and fails when a non-bare unit's loop has no door to swap. `DoorHook` itself is pinned
  against the pre-B23 path by the B23 golden (`tests/test_guard_tool_wrapper.py`). Through the MCP
  path the commit cell is left out: the holder's `submit_for_review` can find the scripted coder
  still finishing, so its text differs by timing.
- **Door residuals (TS, 2026-11-22).**
  - The door's `tool_call`/`tool_result` lines copy the loop's shape (`harness/loop.py`
    `_dispatch`/`_settle`), pinned by the door parity test; row DR1 may extract a shared builder
    while it is in `harness/loop.py`. Our loop keeps writing its own lines with `DoorHook` (main's
    ruling); the door writes lines only for the transport-hosted runtimes.
  - A call's runtime id and iteration reach the door's lines only through the driver's `call_ids`
    resolver; without it the id is minted (`call_id_minted`) and the line has no `iteration`, and
    history and compaction, keyed by the model's call ids, cannot join it.
  - **A call the client gave up on (row AO requirement).** A call keeps running, and counts in
    `in_flight`, until it returns, so a client that times it out leaves `turn_end` refused
    (`STILL_RUNNING`) for as long as it runs, and its result never reaches the model. The
    openai-codex door server's `tool_timeout_sec` must therefore exceed the longest door call the
    config allows (the pattern of L1f's `ci_run_limit_s`) **plus the `mcp_content` step** (a first
    Docling parse of a paper, ~40 s, and the wait behind the process-wide parse lock), and
    `wait_for_reply` must be bounded below it. A timeout in the `mcp_content` step comes after the
    call ran and minted, so the model reads a timeout for a call that succeeded. The
    claude-agent-sdk path cancels the handler (`control_cancel_request`).
  - With the door writing the lines, the exit refusal sits outside `wraps`: a call refused after an
    accepted `turn_end` gets no link tags and no `on_result` (hosted in the loop, as today).
  - `ModelCallFailed` and `ReactBudgetExhausted` raised inside a tool become `Door.fault`; the driver
    classifies them by type, as the loop does.
  - MCP results carry no PDF (a document goes as its local parse). Media limits apply per result,
    not over the runtime's whole request (image count and request bytes across the conversation).
  - `capability`, `limits` and `viewers` are fixed when an MCP server is built; the loop reads its
    image viewers at each call, so peer names in a note can go stale.
  - A ledger write, or `mcp_content`, raising escapes `Door.fault`: the transport answers the
    exception's text and the call has no `tool_result` line (a disk or IO fault).
  - A turn the driver closed with calls in flight answers `turn_end` with `STILL_RUNNING`, not the
    closed answer.
  - `_carried` is per door, not per conversation: a document already in a seeded or resumed
    conversation rides the door's line again, and a reopened document's parse is sent again.
  - No `tools/list_changed`: a change of the live tool set is not re-listed to a runtime, and a
    definition's `extra` keys (`defer_loading`) are not served over MCP.
  - `DoorHook` serves the loop's snapshot tool (`run.tool`), so it ignores `omit` (by design: the
    loop's set is the unit's whole set).
  - A runtime dispatching `edit_report` and `turn_end` in parallel could have `turn_end` refused
    (`STILL_RUNNING`) or, if it ran first, the edit refused after acceptance; codex serialises MCP
    tools, the in-process loop runs a terminal call alone.
  - The Claude SDK shows the door's tools as `mcp__guard__<tool>` while prompts and refusal texts
    name bare tools; row AC owns the mapping.
  - Every MCP call, a text-only one too, takes a worker thread for `mcp_content`; several threads
    waiting on the parse lock can starve other `to_thread` users.
  - `_media`'s verdict caches are plain dicts cleared at their cap; MCP adds threads to their users
    (a clear between another thread's set and read needs 2,048 distinct images).
- `compose(provider, *, free, terminal, validator=None, turn=None) -> ToolSet` is live: every view re-reads the
  provider and the surface. `validator` given, `turn_end` runs it in place of the provider kind's,
  and a read-only provider's surface is built with it before any workspace exists. For a provider with no surface (the co-lead, the status monitor,
  `drive_authoring`'s loop, a test double) its definitions equal `provider.tool_definitions()`.
- **Definition parity (B1's contract).** For each role, the composed definitions equal, key for key
  and in order, the list the pre-B1 provider declared. `tests/test_guard_exit.py` pins this against
  `tests/fixtures/report_tool_definitions.json`, captured from the pre-B1 tree through the freeze
  suite's drivers: each role's tool names and its three report definitions, the fixture's keys kept
  from before step 6a (`worker`, `lead`, `lead_pipeline`, `lead_catalog`, `worker_no_env`: an executing
  analyst and an analyst without execution, with and without authoring and the catalog). Regenerate
  it only for a definition change that is meant:
  `REGEN_REPORT_TOOL_DEFINITIONS=1 pytest tests/test_guard_exit.py -k regenerate` (the fixture's
  `_regenerate` key says the same). Run on the B1 tree, it reproduces the pre-B1 capture byte for
  byte.
- Tests that hold a bare provider read it through the production tool set with
  `tests/report_composition.with_report_tools` (built on `loop_hooks.tool_set`).
- A report tool's call reads the surface at the moment it runs: the workspace and validator the
  role has installed then. An edit with no editor installed answers
  "`<tool>` is not available for this role."
- `execute_turn_end` validates and warns, then locks and accepts. A refusal names every problem and
  keeps the model in the loop. The lock runs only on acceptance and locks every report of the turn:
  the result report, and each brief; a tool brief (`spec<n>`) is minted once (`lock_turn_reports`),
  the other briefs are recorded by their saved versions (ruling BR Q1). Given the turn's
  `TurnState`, the acceptance is recorded there and the lock runs inside `TurnState.accept`.
- An accepted `turn_end` is final for its batch (`exit.refusal` over the turn's `TurnState`, in the
  loop `SameBatchRefusal`). A locked report refuses edits. A resumed turn's report tools are
  answered by the channel guard, which records its accepted `turn_end` in the turn's `TurnState`.
- **The exit rules read only the guard's `TurnState`** (T1): the report tool set and the channel
  guard write it, the hooks read it; the harness's `LoopContext.terminal_call` is the loop's own.
  `turn` is optional on `compose`, `execute_turn_end`, `Channel.tool_set` and `loop_hooks.tool_set`
  only for test helpers that hold a bare provider: left out, nothing is recorded and the lock still
  runs on acceptance. The production loop always passes one (`_react_loop`); the door requires one
  (`Door` raises `TypeError` without a `TurnState`), and the driver (row DR) must pass one.
- **Residuals (B1; still open after step 1, they go when the providers dissolve).**
  - `guard.report` depends on private helpers of `agents.react` (`_edit_brief`, `_blocks`,
    `_report_values`, `_figure_problems`, `_draft_outline`, `_shape_notes_for`,
    `_referenced_figure_numbers`, `_is_figured`) and on `librarian_tools._report_tool_defs`. It also
    recognises the providers by class (`surface_of`).
  - `agents.react` re-exports the four moved functions through a module `__getattr__`. A test that
    monkeypatches `react.execute_turn_end` (or another of them) changes nothing production runs;
    patch `guard.report` instead.

## Dependencies
- Internal: `auto_research.harness` (`Hook`, `LoopContext`, `LoopEnd`, `Proceed`, `ToolRun`,
  `Tool`, `ToolOutcome`, `ToolSet`); `auto_research.models` (`ModelResponse`); `agents.react`
  (`ReportWorkspace`, the report definition builders, the editor's helpers, `report_warnings`,
  `mint_brief`, the provider classes); `agents.report_jobs` (`turn_problems`, `write_problems`,
  `preview_problems`, inside functions); `guard.jobs`;
  `agents.report_edit` (`change`, `reply_lines`, `WRITE_REPORT_TOOL`); `guard.server`
  (`answer_interrupted`, the report tools' answers registered at import, R2b); `agents.librarian_tools`
  (`LibrarianToolProvider`, `_report_tool_defs`); `schemas` (`FigureCitation`).
- `inputs.py` / `receipts.py`: `harness.tools` (`ToolOutcome`), `provenance` (`calls`, `capture`,
  `inputs`, `store`), `toolkit_contract` (`is_toolkit_producer`); inside functions `store.records`
  (`StoreRecordError`, `store_location_problem`), `sandbox.runner` (the tool return's protocol),
  `sources.receipts` (`mint_web_receipt`). No `harness.loop`, `models` or `agents` import.
- `server.py`: `guard.exit`, `guard.receipts`, `guard.turn`, `harness.loop` (`Hook`, `ToolRun`,
  `harness_answer`, `LoopHost`, `TOOL_CALL_EVENT`), `harness.tools`, `models.types` (`ToolCall`);
  inside functions `agents.history` (`HISTORY_KEY`, `decode_response`; the open-call replay),
  `harness.runtime` (`RUNTIME_TOOL_CALL_EVENT`), `mcp` (lowlevel `Server`, `StreamableHTTPSessionManager`), `starlette`,
  `models.sanitise`, `models.providers.MediaCapability`, `sandbox.coder.escalation_server`
  (`LoopbackServer`, `with_bearer_auth`).
- Depended on by: `agents/loop_hooks.py` (`tool_set`, `role_hooks`, `RoleEnd`, `ReceiptLedger` →
  `receipts.call_record`); `agents/roles.py`
  (`TurnState`, one per `_react_loop`); `agents/react.py`
  (lazy re-exports; the providers route calls through `receipts`); `agents/paper_tools.py`,
  `agents/librarian_tools.py` (`paper_receipt`, `mint_page`), `agents/roles.py` and `guard/report.py`
  (`mint_brief`, through `agents.react`'s re-export); tests.

## Dictionary-level reference
`guard/jobs.py` (row RC0; imports nothing of ours):
- `JOB_NAMES` — `("parse", "resolve", "evidence", "route", "render")`, the order a class lists its
  jobs in and a refusal shows them; `Stage` — `"write"` or `"turn_end"`; `RESULT` — `"result"`.
- `Job(name, stage, check)` — frozen; `check(turn, report) -> list[str]`; `name` one of `JOB_NAMES`.
- `Problem(report, job, text)` — a `NamedTuple`: the report (`result` or a brief's id), the job, the text.
- `UnitTurn(report, cycle=None, lookup=None, budgets=None, render=None, viewable=None, records=None,
  pipeline_target=None (the `ToolkitContract` the unit's coding pipeline authors into, row K1),
  memo={})` — frozen; what a turn's jobs read (re-exported by `units.unit`).
- `arun(reports, stage, turn) -> list[Problem]` — as `run`, every job run, an `async` check (one doing
  I/O, off the event loop) awaited; what a unit's `turn_end` runs.
- `run(reports, stage, turn) -> list[Problem]` — `reports`: `(report id, report, jobs)` in order; an
  `async` check is passed over (a write's note);
  clears `turn.memo`; rules 1 (a `parse` problem stops the report's later jobs) and 2 (`render` after
  every other job of every report is clean).
- `label(report_id)` — `result`, `answer`, `job` or `brief` (`NAMED`, rows RC2 and 6a N) or `brief <id>`; `grouped(problems) -> list[str]` — the refusal's
  lines, each `<report> · <job>:` once with `  - <text>` under it (a plain string listed first, unheaded).

`guard/inputs.py` (B23):
- `Scope(store=None, source=None, cwd=None, records=None, record_versions=None, opener=None)` — frozen;
  the unit a call runs for. `minting` (store and source set); `own_handles()` (the receipts a `$ref`
  may name). `opener`: the unit's (`sandbox.opener.Opener`, step 3 L1d), through which `hash_inputs`
  hashes a call's inputs and `guard_toolkit_call` finds its products and figures reachable, in the
  unit's own view (without one, no input is hashed and no product minted).
- `ToolEntry(producer, known=True, mcp=False, schema=None, module=None, fn=None, writes=(), returns=None)` — frozen;
  what the guard reads of a tool. `toolkit` (known, not MCP), `shell` (the builtin shell). `returns`:
  the manifest's `returns` as written (value boxes row 3; the provider passes `spec.get("returns")`).
- `async call_context(entry, call_id, arguments, scope, shell=None) -> (context, shell environment,
  refusal | None)` — see Architecture; `shell()` is the backend's lookup.
- `sendable(entry, args)`, `validated(entry, arguments, completed, scope) -> (sent, parents, refusal
  text | None)`, `kinds_of(entry)`, `made_products_dir(workdir, folder) -> refusal | None`,
  `store_location_problem(sent, names, cwd, records)`, `pinned_records(args, kinds)`,
  `named_version_problem(records, arguments, schema)`.
- `RUNTIME_ARGUMENTS` (`env`), `SHELL` (`mcp.builtin.bash_exec`), `STORE_TIMEOUT_S` (60).

`guard/receipts.py` (B23):
- `NotRun(outcome)` — an executor's refusal before any work; never minted.
- `Mint(kind="result", errors=False)` — `kind` `result` or `web` (a web error is never minted).
- `mint_result(scope, name, arguments, outcome, *, kind="result", fields=None)` (raises
  `ValueError` for a name no listed producer is), `async mint_web(scope,
  url, outcome)`, `async mint_page(scope, url, text) -> Receipt`, `mint_commit(scope, session, before,
  outcome)`.
- `async guard_call(name, arguments, scope, run, mint)`, `async guard_commit(scope, session, run)`,
  `mint_brief(brief, store, source) -> handle | None` (moved from `agents.react`, re-exported there),
  `TOOLSPEC_PRODUCER` (`toolspec`), `NO_SUCH_TOOL` (the harness's text, with `{name}`).
- `async paper_receipt(store, lookup, pdf, *, source, minter, title=None, ids=None, metadata=None)`.
- `Call(entry, call_id, context, args, sent, shell_env=None, route=None)`, `Stamps(env=None,
  env_default=True, environment=None, commit=..., toolkit_root=None)`, `Finish(prefix="", suffix="",
  result=None)`, `ToolBackend` (Protocol: `tool_entry`, `refused`, `shell_environment`, `route`,
  `run`, `stamps`, `finish`).
- `async hash_inputs(scope, args, outputs=())` (through `scope.opener`), `async bracket(scope, call, declared=(), given=())`,
  `async guard_toolkit_call(backend, name, arguments, scope)`.
- `CallRecord(receipt, ledger, pins)` — frozen; `call_record(store, name, outcome, pinned=()) ->
  CallRecord` (the ledger sink, TS): the result receipt's handle, `{call_context, call_id}` as the
  outcome carries them, `(tool, handle, grounds)` pins of the output and each paper not yet in
  `pinned`. `result_receipt(store, call_id)`, `paper_handle(store, document)`, `grounds(store,
  handle)` — moved from `agents.loop_hooks` (re-exported there).

`guard/server.py` (TS):
- `Door(tools, turn, *, store, session, channel=None, wraps=(), ledger=None, omit=(),
  call_ids=None, on_fault=None)` — see Architecture. `turn` must be a `TurnState` (`TypeError`);
  `store` and `session` are required.
  - `list_tools() -> list[dict]` — the served definitions in order (live; `omit` left out).
  - `tool(name)` — the served tool, or `None` (an omitted name too).
  - `async call(name, arguments, call_id=None, *, iteration=None) -> (call_id, ToolOutcome)` — the chain plus
    the `tool_call`/`tool_result` lines through `ledger` (`iteration` joins both when known; a
    document rides the line of the first result that carried it), returned with the id used. With
    no `call_id`, `call_ids(name, arguments)` (sync, or awaitable waited `CALL_ID_WAIT_S`) answers
    `(call_id, iteration)` or `None`; with no answer the door mints `door_<8 hex>_<n>` and both
    lines carry `call_id_minted: true`. An id used twice in one turn, or a resolver raising, is a
    fault (as below). An exception escaping the chain (a
    `CancelledError` too, unless the task itself is being cancelled) becomes `fault` (the first
    only), `on_fault(exc, name, call_id)` is called (awaited when it returns a coroutine), and the
    call is answered `FAULT_TEXT` with no `tool_result` line; every later call gets `FAULT_TEXT`.
  - `async dispatch(run: harness.loop.ToolRun, ctx=None) -> ToolOutcome` — the chain alone; fills
    `run.receipt`, `run.ledger`, `run.history`; pins into `ctx.session` (`ctx` default the door's
    `DoorContext`).
  - `fault`, `context` (`DoorContext(session)`), `tools`, `turn`, `omit`.
- `CALL_ID_WAIT_S` — 10.0, the bound on an awaitable `call_ids` answer.
- `DoorContext(session={}, host=None, turn_id=None)` — what a wrap hook sees when no loop hosts the
  door; `host` the door's `ledger`, `turn_id` its `turn_id` (a `RoleHost`'s), as a loop's context
  offers them.
- `async result_line(ledger, call, outcome, *, at={}, documents=(), history={})` — a call's
  `tool_result` line in the loop's shape (`at` joins the data, `history` the history part); the
  door's own lines and `record_interrupted` write through it (R2b).
- `OpenCall(instance, turn, action, tool, call_id, arguments, started, sequence, iteration,
  stopped_at)` — frozen; a call of a turn's last batch the ledger holds no result for (R2b).
- `open_calls(rows) -> {(instance, turn): [OpenCall]}`; `interrupted_outcome(call, rows=()) ->
  ToolOutcome`; `async record_interrupted(ledger, call, rows=()) -> ToolOutcome` (`ledger`:
  `RoleHost(unit, call.action, call.turn)`).
- `INTERRUPTED_TEXT`, `NOT_STARTED_TEXT` (`{tool}`, `{time}`); `InterruptedAnswer` (`(call, rows) ->
  str | ToolOutcome | None`; a text is answered `is_error`, an outcome as it is), `INTERRUPTED_ANSWERS` (tool → answer), `answer_interrupted(tool, answer)`.
- `DoorHook(door)` — `wrap_tool` answering every call with `door.dispatch(run, ctx)`.
- `FAULT_TEXT` — `"{name}: the runtime failed in its own code during this turn, so the turn is ending
  as a recorded failure. End your turn now."` (neutral on whether the call ran).
- `STILL_RUNNING` — `"{name} was not run: {running} still running. Call {name} again once {done}."`
  (e.g. "turn_end was not run: slow_read is still running. Call turn_end again once it has
  returned."); a running name the door did not count (counted by its host) reads "another call".
- `async mcp_content(outcome, capability, limits, viewers=()) -> list[mcp content]` — in a worker
  thread: text, then images; media through `models.sanitise.sanitise` with `native_documents` off,
  then `_media.plan_media(...).resolve` over `limits` (`MediaPlan().resolve`, the receipted read and
  decode check, when `limits` is `None`); every note appended to the text.
- `mcp_server(door, *, capability, limits, viewers=(), name="guard")` — a lowlevel
  `mcp.server.Server`; `door` a callable returning the current turn's door (a driver's reference,
  e.g. a bound `current` method), or a fixed door (anything not callable), read at each request: `tools/list` (`readOnlyHint` on a `read_only` tool), `tools/call`
  (`validate_input=False`) → `door.call(name, arguments)` → `CallToolResult(content=mcp_content(...),
  isError=...)`.
- `sdk_mcp_server(door, *, capability, limits, viewers=(), name="guard") -> {"type": "sdk", "name",
  "instance"}` — for `ClaudeAgentOptions.mcp_servers`.
- `DoorHttpServer(door, *, capability, limits, viewers=(), name="guard", host="127.0.0.1",
  token_env="AR_DOOR_TOKEN")` — `start()`, `url` (`http://127.0.0.1:<port>/mcp`), `token`,
  `env()` (`{token_env: token}`), `aclose()`.

`guard/turn.py` (T1):
- `TurnState(accepted=None, in_flight=0, closed=None, on_accept=None)` — a mutable dataclass, one
  per unit turn.
  - `accepted: tuple[str, dict] | None` — `(name, arguments)` of the terminal call the guard
    accepted.
  - `in_flight: int` — guarded non-terminal calls running now (counted by their caller with
    `running()`; a terminal call is never counted).
  - `closed: str | None` — the end the driver decided (`"exhausted"`, `"failed"`, `"stopped"`), or
    `None`.
  - `accept(name, arguments, lock=None)` — runs `lock`, then records `(name, dict(arguments))`;
    raises `RuntimeError` when the turn already holds an acceptance or is closed.
  - `close(reason) -> bool` — records the decided end; `False` (no change) when the turn was
    closed already or accepted first (DR2, review F6).
  - `on_accept: Callable[[], None] | None` — told after each acceptance is recorded.
  - `running()` — a context manager counting one non-terminal call in `in_flight`.
  - `saved: list[dict]` — report versions saved this turn whose `report.saved` line the door has
    still to write, each tagged `call`; `versions: dict[str, str]` — each target's last saved
    bytes' sha256 and state this turn (R2b).
- `CALL` — a `ContextVar[str | None]`: the id of the call the door is running in this task (R2b).

`guard/exit.py`:
- `TERMINAL_REQUIRED_NUDGE` — the text a loop that must file reads when it stops calling tools.
- `NOT_RUN` — the refusal's fixed phrase (read by the live red cells and the oracle).
- `CLOSED` — the closed turn's refusal phrase (`"was not run: your turn has ended"`, DR2; the
  reason is not shown to the model).
- `refusal(turn, name) -> ToolOutcome | None` — with `turn.accepted` set, "`<name>` was not run:
  your turn already ended with an accepted `<terminal>`, and the report it accepted stands."
  (`is_error`); with nothing accepted and `turn.closed` set, "`<name>` was not run: your turn has
  ended." (`is_error`); `None` otherwise.
- `stop_answer(turn, stop) -> str | None` — the nudge while nothing is accepted and `stop` is not
  `refusal`/`transient`; else `None`.
- `SameBatchRefusal(turn)` — `wrap_tool`: `refusal(turn, name)`, else the call run inside
  `turn.running()` (a call whose tool is flagged `terminal` runs uncounted).
- `TerminalRequired(turn)` — `on_stop(ctx, response)`: `stop_answer(turn, response.stop)`.
- `Filing(role, provider, outcome, turn)` — `on_end`: `filed` sets `role.last_filed_form` and
  `outcome.filed_form` to `turn.accepted` (raises `RuntimeError` when it is `None`). `unfiled`
  returns `{"unfiled_draft": bool}`, read from `provider.report_workspace.written_report`, or else
  `provider.written_report`. `failed` returns `{"guard_accepted": True}` when `turn.accepted` is set,
  else nothing.

`guard/report.py`:
- `REPORT_TOOLS` — `{"edit_report", "write_report", "turn_end"}`.
- `execute_turn_end(validator, arguments, warnings=None, lock=None, turn=None) -> ToolOutcome` —
  moved from `agents/react.py`; the refusal lists `validator()`'s problems grouped (`jobs.grouped`);
  `turn` given, an acceptance is `turn.accept("turn_end", arguments, lock)` (T1), else `lock()`.
- `execute_edit_report(workspace, arguments, tool="edit_report") -> ToolOutcome`,
  `execute_write_report(workspace, arguments)` — the shared editor over a `ReportWorkspace`: the
  document parsed (blocks, status, the model; refused as `result · parse`), then the class's
  write-stage jobs (`workspace.report_class`; a placed figure line the catalog lacks), refused as
  "nothing changed" with the groups; accepted, the class's `resolve`/`evidence` jobs at `turn_end`
  noted as "turn_end will refuse until these are fixed:"; a `report` other than `result` writes or edits that brief (`react._edit_brief`: a brief
  its report kind names, `workspace.brief_ids`, is created by its first write).
- `lock_turn_reports(workspace, store=None, source=None)` — locks the workspace and every brief, each
  tool brief minted once (`brief.type.receipted`; row BR).
- `ReportSurface(definitions, edit, validator, warnings=None, lock=None, follows=, precedes=)` — frozen.
  - `definitions() -> (edit_report def, write_report def)`, or `None` (no edit pair).
  - `edit(arguments, tool) -> Awaitable[ToolOutcome]`.
  - `validator() -> list[Problem]` (a plain text is listed unheaded), or `None` (no `turn_end`).
  - `follows`: the provider tools the report tools may sit right after. `precedes`: the provider
    tools that may come after them; `turn_end` sits right after the edit pair.
- `TURN_END_UNAVAILABLE` — what a `turn_end` running with no validator answers (`is_error`).
- `Validator` — `Callable[[], list[Problem]]`, a unit's validator.
- `surface_of(provider, validator=None) -> ReportSurface | None` — a job's answer first (row RC2: a
  provider with an `answer_workspace`, `_answer_surface`: the shared edit pair over it, `validator` or the
  `answer` class's jobs, no warnings, locked at `turn_end`, placed as the provider's kind places its report
  tools; `report_holder(provider)` names that workspace, else `report_workspace`), then an executing
  analyst's (`SandboxToolProvider` with a workspace: `validator` or its workspace class's jobs,
  `report_warnings`, `lock_turn_reports(ws)`), the reviewer's or an analyst's without execution
  (`ReadOnlyToolProvider`: edit pair with a workspace, its report kind's briefs and the tool briefs
  while its turn authors (`specs`); `turn_end`
  with `validator`, else with `turn_end_validator` plus every open brief's jobs
  (`_open_brief_problems`); lock with its receipts and source), the librarian's
  (`LibrarianToolProvider`'s own editor and lock, `validator` or the `literature_report` jobs); `None`
  otherwise.
- `compose(provider, *, free=frozenset(), terminal=frozenset(), validator=None, turn=None) -> ToolSet`
  — see Interfaces; `free` and `terminal` name the flagged tools, report tools included, as the
  caller passes them; `turn` is the loop's `TurnState`, where `turn_end` records its acceptance.
- `COPY_AFTER`; `write_report_copies(provider) -> Path | None` — the report text copies
  (Architecture).
- `REPORT_SAVED` (`report.saved`), `TURN_ACCEPTED` (`turn.accepted`); `save_versions(provider,
  turn)`; `RestoreError` (a `ValueError`); `SavedVersion(target, version, sha256, file, state=None)` (frozen; `load() -> dict`, `ValueError` when the file no longer holds the saved
  bytes); `TurnReports(instance, turn, versions, filed=False)`; `report_drafts(rows) -> {(instance,
  turn): TurnReports}`; `restore_reports(provider, reports, turn=None) -> list[str]` (the targets
  restored) — R2b, Architecture.

`guard/channel.py`:
- `CHANNEL_NAMES` (= `agents.react.CHANNEL_TOOLS`), `FREE_NAMES` (`wait_for_reply`, `list_peers`),
  `SPAWN` (= `agents.react.SPAWN_TOOL`, declared only with a spawn right, granted by
  `Unit.granted_tools` with a grant), `ASK` (= `agents.react.ASK_TOOL`, row RC2, declared with an ask
  right), `TURN_END`, `RESUME_CLOSED` (`edit_report`, `write_report`, `author_chain`,
  `submit_for_review`, `respond_to_review`; pinned to `agents.react`'s constants by
  `tests/test_guard_channel.py`).
- `Seat(agent_key, name, router, run_control=None, pending, note_human=None, receipt_source,
  reply_dir, receipts=None, model_label, model, spawn=None, ask=None)` — frozen; what the channel needs from its
  seat: `pending()` the seats it resumed still in their turn, `note_human(direction, text)` its
  exchange with the human (C4), `receipt_source()` / `reply_dir()` / `model()` read at each send.
- `CoderLink(session, declared, no_session_text, sessions=lambda: {})` — frozen; a holder's coders as
  callables, built from its coding pipeline (`units.pipeline.Pipeline.coder_link`, rows K4, K5):
  `sessions()` every open group's session by its address; a `message` to a group's name reaches that
  group's coder, `to="coder"` reaches the one open group and is refused, naming each address, while
  several are open; `list_peers` lists each open group when several are.
- `coding_sessions(tools) -> {address: session}` (row K5) and `coding_session(tools)` — the sessions a
  turn's source drives now: its pipeline's open groups' (`tools.pipeline.sessions()`; one: the
  earliest open, `tools.pipeline.session()`), else its one fixed `authoring_session`
  (`drive_authoring`, as `coder`), else none; `coder_event` reports the first stopped coder with news
  among them; `link_tags(provider, address=None)` the named group's tags (a drive call's `coder`
  argument or a `message`'s `to`), else the earliest open group's; read by `agents.loop_hooks.Segments`.
- `Channel(seat, *, coder=None, resumed=False, declared=None)` — `tool_set(base, *, provider,
  free, terminal, turn=None)` (see Architecture; `turn`, the loop's `TurnState`, kept as
  `Channel.turn`), `definitions()` (the composed set's definitions now; kept with a filed turn),
  `hook`, and the tools' executors `message` (`to="coder"`: a holder's send to its coder, refused
  in a resumed turn or without the coder declared), `list_peers` (names the coder only in a
  holder's own authoring turn, never in a resumed one; with a spawn right, the children table),
  `view_receipt`, `wait_for_reply`, `spawn(arguments, call_id)`, `ask(arguments, call_id)` (row RC2).
- `ChannelGuard(channel)` — the `wrap_tool` hook (see Architecture); a resumed turn's `turn_end` it
  answers is recorded with `channel.turn.accept("turn_end", arguments)` (T1).
- `LINK_CALLS` (`author_chain`, `submit_for_review`, `respond_to_review`); `link_tags(provider) ->
  dict` (Architecture).
- `Inbox(role, outcome)` (its `requeue` marks an item a runtime holds unanswered `in_conversation` and
  a shown one `noted` on its inbox entry, step 3 DR3), `CoderEvent(provider)`, `coder_event(provider)`,
  `ParentNotice(role, turn=None)` —
  moved from `agents/loop_hooks.py`. `coder_event` reads the authoring session's public state only
  (`drive_status`, `has_unread_result()`, `drive_failed`); while a stopped coder's result is unread
  it has a notice at every boundary, so `CoderEvent` repeats it until the holder reads the result with
  `wait_for_reply` (as before A3). `CoderEvent` tells a resumed turn nothing (ruling 2026-11-19).
  `ParentNotice` on a `resume` says the report filed in the earlier turn stands; after an accepted
  terminal call (`turn.accepted` set; without a `turn`, the loop's `ctx.terminal_call`; `role_hooks`
  passes the loop's `TurnState`, DR2) that the report is discarded with the failed turn;
  otherwise that the unit filed nothing this turn. It prints the cause through
  `harness.loop.safe_str`. Its `parent_told` is true only when the notice reached a seat on the
  run's channel (`router.directory`) or the human's `notify`.

## Changelog
Compacted 2026-11-21 (D1) and 2026-11-30 (by period); detail in git history.
- 2026-11-18 -> 2026-11-19 — Phase 3 step 1: the package opened. B1: the exit guard (`exit.py`) and
  the report tool set (`report.py`) moved out of the loop and the providers, definitions
  byte-identical per role; `turn_end` fails closed without a validator (ruling by main). B4: the
  quick channel (`channel.py`) replaced the provider wrapper. B23: the tool-boundary guard
  (`inputs.py`, `receipts.py`), receipts, ledger lines and result texts equal to the pre-B23 capture;
  the ledger sink a step-3 residual. A3 and the reviews: `ToolSet.live` parts, public session state,
  the parent's notice after an accepted terminal call.
- 2026-11-20 -> 2026-11-21 — B5c (user ruling 2026-11-20): plain-text report copies for `read_file`; link
  tags on the chain's rows. C2: `surface_of` / `compose(validator=)` take the unit's validator chain from
  its definition; no role installs state on a configured provider; each seat's declared set pinned by
  sha256. `exit.NOT_RUN`: the same-batch refusal's fixed phrase as a constant (wording unchanged), read
  by the live red cells' verdict (`tests/live_red.py`).
- 2026-11-22 — Phase 3 step 3 (T1, TS, DR2, DR3, L1d and their reviews). T1: `guard/turn.py`
  `TurnState`, the guard's own record of a unit turn (the accepted terminal call, calls in flight but
  never terminal ones), written where `turn_end` is accepted (`execute_turn_end`, `ChannelGuard` for a resumed turn) with the
  lock inside `accept`;
  `exit.refusal` and `exit.stop_answer` read it with no loop object; the exit hooks thin adapters over
  it; a failed end after the guard accepted carries `guard_accepted: true`. TS: `guard/server.py`, the
  door (`Door`: the exit refusal, `turn_end` against calls in flight, the call's record, the channel's
  rules, the harness's answers, its own lines; `Door.call` takes the runtime's call id from a driver's
  resolver, minting and saying so only without an answer, and returns `(call_id, outcome)`) and its
  transports (`DoorHook` in-process; `sdk_mcp_server` for claude-agent-sdk; `DoorHttpServer`,
  Streamable HTTP behind a bearer token, for openai-codex; `mcp_content` in a worker thread through the
  adapters' media checks; the MCP servers read the current turn's door at each request; `store` and
  `session` required; `FAULT_TEXT` neutral on whether the call ran; the resolver contract with
  `CALL_ID_WAIT_S`; the Codex timeout bound including `mcp_content`); the B23
  ledger-sink residual closed (`receipts.call_record`, written by `ReceiptLedger` and the door); door
  parity on the B23 scenario for both hostings; the re-review found the parity tests had compared
  production with itself, so they now swap production's `DoorHook` for a door writing its own lines,
  fail when a unit has none, and compare the texts the model reads; door residuals recorded.
  DR2/DR3: `TurnState.close(reason)` / `closed` / `on_accept` (the driver's decided end, every call of a
  closed turn answered `exit.CLOSED`, naming no reason, and `accept` raising; `close` returns whether it
  decided the turn and changes nothing on an accepted one);
  `ParentNotice` reads `TurnState.accepted` (T1 residual 1 closed: a fault on the way out of an
  accepted `turn_end` tells the parent it had been accepted); `Inbox.requeue` marks
  `in_conversation`/`noted`; a unit's loop runs its calls through the door. L1d: `Scope.opener` (input
  hashing and product reachability through the unit's opener; `backend.refused` in a worker thread);
  `ReportSurface.end_after` and `file_edit`'s place removed with the dead tool, `RESUME_CLOSED` dropping
  `file_edit`. T1 left refusal texts, definitions and the B23 parity unchanged; DR2 the oracle and the
  B23 and B1 parity.
- 2026-11-22 — Ruling (main, TS): a `turn_end` arriving while another guarded call is in flight is
  refused at once (`STILL_RUNNING`, naming the running calls) instead of waiting.
- 2026-11-23 — S1 (step 5): `spawn` in the quick channel (declared with `Seat.spawn`, run by
  `ChannelGuard` with the call id), the children table in `list_peers`, working children outstanding for
  `wait_for_reply`; `_parent_of(seat)` reads the instance's parent pointer first.
- 2026-11-23 — R2b (step 5): the door's replay at a resume. `open_calls` / `record_interrupted`
  answer a turn's open calls as interrupted (or not started) through `result_line`, the door's
  `tool_result` writer made a module function, `interrupted: true`; a per-tool answer seam
  (`answer_interrupted`; the report tools say a saved write was saved; spawn's is S1's). Report
  versions: each accepted write saves create-once `<stem>.v<k>.json` files, committed by the door's
  `<role>.<action>.report.saved` line; `report_drafts` / `restore_reports` replay them and a filed
  turn. `TurnState.saved`/`versions`, `DoorContext.host`/`turn_id`.
- 2026-11-23 — S1 review: `spawned_parent(seat)` (a failure's scope: a spawned unit's go to its parent);
  `ParentNotice` silent for a spawned unit's fresh turn (its spawner reports once); `spawn`'s answer to
  an interrupted call registered (`answer_interrupted`, ruling Q8).
- 2026-11-23 — R2b review fixes: briefs re-created at restore (value, lock, receipt, stranded, the
  cycle's queue; `RestoreError` for a target the surface cannot take, never skipped); the accepted
  `turn_end` committed by its own `turn.accepted` line (read as filed, answered as accepted);
  version lines tagged with their call (`guard.turn.CALL`) and written by that call alone; the
  residual of a chain fault between a save and its line recorded.
- 2026-11-23 — Step 5 R2c: `Inbox.delivered` records the texts shown (`inbox.shown`, through
  `RunControl.shown`) before noting them.
- 2026-11-23 — R2c review: `Inbox.requeue` hands the drained entry objects back (`RunControl.requeue`), replacing `Unit._requeue_unread`.
- 2026-11-23 — Step 5 R2d: `call_record` adds `stdout` to a failed call's ledger line when its text holds
  its stderr (the worker's `ToolResult` rebuilt from the record, `agents.roles.recorded_tool_results`).
- 2026-11-23 — Step 5 R2e: `open_calls` counts a runtime tool's call started by its `runtime_tool_call`
  line and answered by its `runtime_tool_result` line (was: answered by its call line), so an SDK
  call still running at a kill gets an interrupted answer on our record and the rebuilt batch closes.
- 2026-11-23 — DOC5: the import-footprint note says `auto_research/__init__` loads the graph lazily (step 5 W1).
- 2026-11-23 — Row BR (briefs on edges, CLAUDE.md §9.8): the edit pair declares the `report` target
  for every surface whose report kind writes briefs (`workspace.brief_ids`: the worker's
  `tool_request`, the lead's `what_to_probe`, the reviewer's `follow_up`), each brief's layout on the
  argument; `_workspace_definitions(workspace, specs)` (was `briefs`); `lock_turn_reports` mints only a
  tool brief; `restore_reports` validates a brief by its type (`react.brief_type`).
- 2026-11-23 — Row BR review: an empty write withdraws an open brief (not a tool brief): `save_versions`
  records `report.saved {target, version: 0, withdrawn: true}` and `report_drafts` drops the target, so a
  resume restores no withdrawn brief; `_interrupted_write` answers a withdrawal; the copies folder drops
  a withdrawn brief's copy; the door's summary says "withdrew".
- 2026-11-23 — Row RC0 (report validation as a CI-style pipeline): new `jobs.py` (`Job`, `Problem`,
  `UnitTurn` moved here with `records` and `memo`, `run` with its two rules, `grouped`); `execute_turn_end`
  and the write refusals list problems under `<report> · <job>:`; the write path runs the class's
  write-stage jobs after the parse and notes its turn-end `resolve`/`evidence` jobs ("turn_end will
  refuse until these are fixed:", replacing "Provenance —"); the surfaces' fallback validators run the
  class pipeline; a read-only surface's `turn_end_validator` is followed by every open brief's jobs.
- 2026-11-24 — Row RC0 review: `jobs.arun` (every job, an async one awaited) beside `run` (a job doing I/O
  is passed over: a write's note); `execute_turn_end` awaits a validator that returns an awaitable; the
  read-only surface's fallback and `_open_brief_problems` are async.
- 2026-11-24 — Row RC2 (a job to an existing unit): `guard/channel.py` `ASK`, `Seat.ask`, `Channel.ask`, the ask
  definition after `spawn`, `ChannelGuard` running it with the call id, open jobs in `list_peers` and
  `wait_for_reply`, `ParentNotice` silent for a `job` turn, `_interrupted_ask` registered with
  `answer_interrupted`; `guard/report.py` serves a job's answer workspace first (`_answer_surface`, placed as
  the provider kind places its report tools; `report_holder(provider)` for the saved versions, the restore
  and the text copies), and lists a write's problems under the class's label (`answer · <job>`);
  `guard/jobs.py` `NAMED` (`result`, `answer`, `job` named by their id) and `UnitTurn.report_class` (the
  result report's class when it is not the unit's kind); `guard/exit.py` reads the answer's draft for
  `unfiled_draft`.
- 2026-11-28 — Value boxes row 3: `ToolEntry.returns`; `validated` refuses a tool whose `returns` cannot
  be recorded before it runs ("This tool cannot run …", nothing minted); `guard_toolkit_call` passes
  `receipt_call(returns=flat_returns(entry.returns), defaulted=…)` (no roles for an MCP tool), so every
  receipt records the roles and the arguments a declared default filled, and the result's header gains
  the roles line; `call_context`'s `defaults` include settings' declared defaults.
- 2026-11-28 — Phase 3 step 6 row K1: `UnitTurn.pipeline_target`: the toolkit the unit's coding pipeline authors into, read by a tool brief's `depends_on_tools` job (was the process-wide target).
- 2026-11-28 — Phase 3 step 6 row K4: `CoderLink` is built from the unit's coding pipeline (`units.pipeline`); `coding_session(tools)` replaces the readers' `provider.authoring_session` (`coder_event`, `link_tags`); `report._read_only_surface` and `restore_reports`/the saved brief state read the holder's chain (`provider.pipeline.chain`) for spec briefs and the link queue; `report._extra_names` leaves out the pipeline's tools, which the report tools follow.
- 2026-11-29 — Phase 3 step 6 row K5: several kind B groups may be open at once: `CoderLink.sessions`, a `message` to a group's address, `coder` refused while several are open, `coding_sessions`, `coder_event` over every open coder, `link_tags(provider, address)`; the coder message's ledger recipient is the address used.
- 2026-11-29 — Row K5 review fixes: `message(to="coder", coder=<address>)` reaches the named group's coder (an unknown address refused naming the open ones); `coder_event` names the stopped coder's address while several are open.
- 2026-11-29 — Phase 3 step 6 row K6: `spawn` takes the child's `grant` (from the seat's own: `spawn`, `author_tools`, caps; omitted, nothing) and declares it from `SpawnRight.grant`; the worker's and an answer's report surfaces carry a holder's tool briefs (`specs` while the pipeline is declared, the pipeline's tools placed among the extra tools: `_all_extra_names`) and mint receipted briefs at the lock with the provider's store and source (`_pipeline_declared`).
- 2026-11-29 — Row K6 (main's ruling B1): in a resumed turn `author_chain` is answered `RESUMED_AUTHORING` ("author_chain runs in a fresh turn: a job sent to you with ask, or your next task, opens one; reply with what you need."), an error; `RESUME_CLOSED` unchanged for every unit.
- 2026-11-29 — Row K6b: `REGRANT_TOOL` (`regrant`), declared after `spawn` to a seat holding a spawn right and run by `ChannelGuard` (`Seat.spawn.regrant(child, grant)`).
- 2026-11-29 — Row K6b review: `Seat.withdrawn` (the unit's withdrawn tools): a kept turn still declaring a withdrawn `spawn` or `regrant` answers it "withdrawn by <parent>"; an interrupted `regrant` is answered from the ledger (`_interrupted_regrant`: the child's `unit.regrant` after the call started, else not changed).
- 2026-11-30 — `TurnState.report_class` (the turn's result report class), set by `report.save_versions`
  through `report.result_class(provider)` (the report holder's `report_class`, `answer` for a job's answer,
  `literature_report` for the librarian's own editor); the door writes it as `class` on `turn.accepted`
  (main's ruling: `monitor.metrics` reads a report's class where it was accepted, since a seat's kind can be
  edited at launch or spawn).
- 2026-11-30 — Main's ruling F3: the channel passes whether its seat holds a spawn right to the `list_peers` and
  `wait_for_reply` descriptions and to its wait, so a seat that spawns nothing reads of no child unit.
- 2026-11-30 — Row 6a N: `REBRIEF_TOOL` (`rebrief`), declared with `spawn` and `regrant` (`SpawnRight.tool_defs()`), run by
  `ChannelGuard` with the call's id (`Seat.spawn.rebrief(child, brief, call=)`), refused "withdrawn by <parent>" like
  them; `spawn` passes the child's `name`; an interrupted `rebrief` is answered from the ledger (`_interrupted_rebrief`:
  the `spawn.task` its call recorded after it started), an interrupted `spawn` reads its child's `unit.spawn` by the
  call recorded after the call started (a child is its name, no `<segment>-<n>`). Fixed: `_interrupted_regrant` read
  the ledger rows' `seq`, which they never carry (`sequence`), so an interrupted regrant was always answered "not
  changed". `guard.jobs.NAMED` holds `brief` (a task brief's problems are listed under `brief · <job>:`).
- 2026-12-01 — Step 6a row S: `_parent_of` is the unit's pointer else the human (no role map); a spawned unit's fresh-turn fault is its spawner's to deliver; `Inbox` attaches a delivered report's figures (main's ruling (b): R7 on the delivery path).
- 2026-12-01 — Step 6a row X (main's ruling a): a seat with children holds `rebrief` and `regrant` whatever its spawn
  list (`SpawnRight.tool_defs` declares `spawn` only for a grant listing a definition).
- 2026-12-01 — Row 6a D (docs): the report tools' places and surfaces named by provider (an executing analyst's,
  an analyst's without execution) and the holder where the body named the worker and the lead; the B1 fixture's
  pre-6a keys explained.

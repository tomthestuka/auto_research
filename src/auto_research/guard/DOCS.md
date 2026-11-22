# `auto_research.guard` — the MTA guard

## Purpose
The guard is the set of rules that make a harness loop a Minimal Trustable Agent (CLAUDE.md §2b,
§9.3): one exit, a validated report, receipts, the quick channel. Step 1 of Phase 3 moves these
rules out of the loop body and the providers into this package, as hook implementations
(`harness.loop.Hook`) and tool sets (`harness.tools.ToolSet`), with behaviour unchanged. Step 3 then
ports the guard to other agent SDKs (plan `tmp_step1_harness.md` §2).

## Architecture
- **Beside the harness, never inside it.** The harness (`auto_research.harness`) knows nothing of
  reports or receipts and never imports this package. The guard reaches the loop only through the
  harness's hook points and as tools composed into the loop's tool set.
- **No eager imports.** `guard/__init__.py` imports nothing, so each submodule loads only what it
  needs. `guard.report` reads `agents.react`, and `agents` imports the guard back. The cycle stays
  safe because `agents.react` re-exports the moved executors lazily (module `__getattr__`).
- **The turn's exit state (`turn.py`, step 3 T1).** One `TurnState` per unit turn, owned and
  written by the guard, never by the harness: which terminal call the guard accepted (`accepted`)
  and how many guarded non-terminal calls are running (`in_flight`; a terminal call is never counted,
  so a `turn_end` that waits for the others never waits on itself). The guard records an acceptance where it
  accepts: `execute_turn_end` (a fresh turn) and `ChannelGuard` (a resumed turn's `turn_end`, the
  filed report standing). `accept` runs the turn's lock first, so the lock and the acceptance are
  one step; a second acceptance in one turn raises (`RuntimeError`, a wiring fault: the exit rules
  refuse every call after the first). `AgentRole._react_loop` makes one per loop (a loop nested in a
  turn, the lead's authoring loop, has its own) and passes it to `loop_hooks.tool_set` (the report
  tool set and the channel record into it) and `loop_hooks.role_hooks` (the exit hooks read it).
  This is what lets the exit rules hold behind the tool server's door with no loop object
  (`tmp_step23.md` rows TS, DR). The harness still keeps its own `ctx.terminal_call` to end its
  loop; `ParentNotice` and the harness's fault record read that one. It is set only once the whole
  wrap chain has returned, so a fault raised on the way out of an accepted call records
  `accepted_then_faulted: false`; the same record then carries the guard's view, `guard_accepted:
  true` (from `Filing`), so it says the turn's reports were accepted and locked.
- **The exit guard (`exit.py`, B1; T1).** Two rules over a `TurnState`, callable without a loop:
  - `refusal(turn, name)`: once `turn` holds an accepted terminal call, a call is answered and never
    run (the door calls it before dispatch; `NOT_RUN` text unchanged).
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
  surface names the provider tools on either side of the place (`follows`, `precedes`,
  `end_after`):
  - the worker: after its `read_file`/web tools, before `list_env`/`use_env` and its extra tools;
  - the reviewer and the lead: after every other tool `ReadOnlyToolProvider` declares; the edit pair
    before `file_edit` and the extra tools, `turn_end` after `file_edit`;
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
  `surface_of` builds the surface of today's three report-writing providers; a unit's validator
  chain (its definition's, step 1 C2: `units.unit.Unit.validate`) is passed in and replaces the
  provider kind's. The flags are the loop caller's: a unit's come from its definition
  (`Unit.free_tools`, `turn_end` terminal). One
  view reads `provider.tool_definitions()` and the surface once (a `ToolSet.live` part; each
  report-tool call reads the surface again).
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
  refused. The channel reaches the seat and its coder only through `Seat` and `CoderLink`, built by
  `agents.roles.seat_channel` / `_coder_link`. The boundary hooks `Inbox`, `CoderEvent` and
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
- **Link tags (B5c).** `CoderEvent.wrap_tool` stamps the lead's chain-driving calls (`LINK_CALLS`, a
  text to the coder, a wait while a link is open) with the link's `link` and `brief_id` on their
  `tool_result` line (`link_tags(provider)`: the link open before the call, else the one it opened).
- **The tool-boundary guard (`inputs.py`, `receipts.py`, B23).** Every guarded tool's executor runs
  through one wrapper, written against `(tool name, arguments, the unit's Scope, call id) ->
  ToolOutcome` with no loop object (plan §2: minting lives in our own tool handler, so step 3 runs
  the same functions inside an MCP tool handler).
  - *Tool inputs* (`inputs.py`, §9.3.9): the call's context (`call_context`: the shell's folder and
    environment, record pins with the store's bound, the manifest's defaults, figure and `output`
    arguments in the call's own folder `<cwd>/products/<fn>/<call id>`, `runtime_only`); the
    validator (`validated`: argument kinds, then `$ref`s resolved against the unit's own receipts
    only, typed reasons set aside); the products folder made (`made_products_dir`); no `path`
    argument inside a store's folders (`store_location_problem`).
  - *Receipts* (`receipts.py`): an in-process tool (`guard_call`) mints by its `Mint` rule after it
    ran; a toolkit or shell call an execution backend runs (`guard_toolkit_call`) is prepared, its
    inputs hashed (`hash_inputs`), bracketed in the unit's store (`bracket`), receipted
    (`provenance.capture.receipt_call`) with the environment, commit and toolkit root the backend
    reports (`Stamps`), and its products' flags stamped; a coding-pipeline submission mints its
    `commit` (`guard_commit`); a paper's receipt is reused run-wide or minted and admitted
    (`paper_receipt`); a page's `web` receipt (`mint_page`).
  - *Refusal order and side effects are the providers' before B23*: a reach refusal, then the
    context (shell environment, record pins), then the backend's environment routing, then the
    validator, the products folder, the store location; a refusal mints nothing, and an executor's
    `NotRun` (refused before any work) is never minted.
  - *Execution stays with the providers*: the sandbox call, its timeout, the shell command's
    activation, the environment routing (it picks where code runs from the sandbox's catalogue; the
    guard records `env` as runtime-only and stamps what the backend reports), the in-process reads,
    the web fetch, the worker's figure catalog and `results`. Each provider's `execute` routes a call
    through the guard with its execution (`SandboxToolProvider` is a `ToolBackend`).
  - *The ledger*: the wrapper returns the call's context and receipt call id on the `ToolOutcome`;
    `agents.loop_hooks.ReceiptLedger` (`wrap_tool`, placed by `role_hooks` as `Receipts`) puts them
    on the call's `tool_result` line (`run.ledger`), the result receipt on its history part, and
    pins what the call produced for compaction.
  - *Import footprint*: `inputs.py` and `receipts.py` load `harness.tools`, `provenance`,
    `schemas`, `toolkit_contract` and `config_paths`, never `harness.loop`, `models` or `agents`
    (pinned in a fresh interpreter by `tests/test_guard_tool_wrapper.py`). The package's own
    `auto_research/__init__.py` imports the graph eagerly, so a plain `import auto_research.guard.…`
    still loads everything; the measurement sets that `__init__` aside.
  - *An unknown tool*: a name the backend does not know gets the harness's answer word for word
    (`NO_SUCH_TOOL`, the same text as `harness.loop`'s), before a call id is allocated; nothing runs or
    is minted.
  - *Producers*: `mint_result` mints only under a listed harness producer
    (`provenance.store.HARNESS_PRODUCERS`) or a declared toolkit's; any other name raises
    (`ValueError`, a wiring fault). The brief's receipt (`mint_brief`, producer `TOOLSPEC_PRODUCER`)
    lives here, re-exported by `agents.react`, so the commit receipt reads nothing from `agents`.
  - The librarian's reads present a receipt they mint (its pages are read back from the stored
    text), so they call `mint_page` and `paper_receipt` at that point.

## Interfaces / Contracts
- **Tool-boundary parity (B23's contract).** For each role, driven through the freeze suite's
  drivers, the receipts minted, the ledger's `tool_call`/`tool_result` lines, `ledger_calls` and
  every tool result text equal the pre-B23 capture (`tests/test_guard_tool_wrapper.py`, fixture
  `tests/fixtures/guard_tool_wrapper_parity.json`; regenerate only for a meant change:
  `REGEN_GUARD_TOOL_WRAPPER_PARITY=1 pytest tests/test_guard_tool_wrapper.py -k regenerate`).
- A refusal of the tool-boundary guard is an error outcome the model reads; the call does not run
  and nothing is minted.
- **Residual for step 3 (B23 review, ruled deferred).** A call's context and call id reach the
  ledger only through the `wrap_tool` hook `agents.loop_hooks.ReceiptLedger`; an MCP tool handler
  running `guard_toolkit_call` needs its own ledger sink for them.
- `compose(provider, *, free, terminal, validator=None, turn=None) -> ToolSet` is live: every view re-reads the
  provider and the surface. `validator` given, `turn_end` runs it in place of the provider kind's,
  and a read-only provider's surface is built with it before any workspace exists. For a provider with no surface (the co-lead, the status monitor, the lead's
  authoring loop, a test double) its definitions equal `provider.tool_definitions()`.
- **Definition parity (B1's contract).** For each role, the composed definitions equal, key for key
  and in order, the list the pre-B1 provider declared. `tests/test_guard_exit.py` pins this against
  `tests/fixtures/report_tool_definitions.json`, captured from the pre-B1 tree through the freeze
  suite's drivers: each role's tool names and its three report definitions, the lead with and
  without authoring. Regenerate it only for a definition change that is meant:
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
  the result report, and each brief, minted once (`lock_turn_reports`). Given the turn's
  `TurnState`, the acceptance is recorded there and the lock runs inside `TurnState.accept`.
- An accepted `turn_end` is final for its batch (`exit.refusal` over the turn's `TurnState`, in the
  loop `SameBatchRefusal`). A locked report refuses edits. A resumed turn's report tools are
  answered by the channel guard, which records its accepted `turn_end` in the turn's `TurnState`.
- **The exit rules read only the guard's `TurnState`** (T1): the report tool set and the channel
  guard write it, the hooks read it; the harness's `LoopContext.terminal_call` is the loop's own.
  `turn` is optional on `compose`, `execute_turn_end`, `Channel.tool_set` and `loop_hooks.tool_set`
  only for test helpers that hold a bare provider: left out, nothing is recorded and the lock still
  runs on acceptance. The production loop always passes one (`_react_loop`); the tool server's door
  and the driver (rows TS, DR) must pass one, and make it required on their own paths.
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
  (`ReportWorkspace`, the report definition builders, the editor's helpers, `worker_report_problems`,
  `turn_brief_problems`, `report_warnings`, `mint_brief`, the provider classes);
  `agents.report_edit` (`change`, `reply_lines`, `WRITE_REPORT_TOOL`); `agents.librarian_tools`
  (`LibrarianToolProvider`, `_report_tool_defs`); `schemas` (`FigureCitation`).
- `inputs.py` / `receipts.py`: `harness.tools` (`ToolOutcome`), `provenance` (`calls`, `capture`,
  `inputs`, `store`), `toolkit_contract` (`is_toolkit_producer`); inside functions `store.records`
  (`StoreRecordError`, `store_location_problem`), `sandbox.runner` (the tool return's protocol),
  `sources.receipts` (`mint_web_receipt`). No `harness.loop`, `models` or `agents` import.
- Depended on by: `agents/loop_hooks.py` (`tool_set`, `role_hooks`, `RoleEnd`); `agents/roles.py`
  (`TurnState`, one per `_react_loop`); `agents/react.py`
  (lazy re-exports; the providers route calls through `receipts`); `agents/paper_tools.py`,
  `agents/librarian_tools.py` (`paper_receipt`, `mint_page`), `agents/roles.py` and `guard/report.py`
  (`mint_brief`, through `agents.react`'s re-export); tests.

## Dictionary-level reference
`guard/inputs.py` (B23):
- `Scope(store=None, source=None, cwd=None, records=None, record_versions=None)` — frozen; the unit a
  call runs for. `minting` (store and source set); `own_handles()` (the receipts a `$ref` may name).
- `ToolEntry(producer, known=True, mcp=False, schema=None, module=None, fn=None, writes=())` — frozen;
  what the guard reads of a tool. `toolkit` (known, not MCP), `shell` (the builtin shell).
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
- `async hash_inputs(scope, args, outputs=())`, `async bracket(scope, call, declared=(), given=())`,
  `async guard_toolkit_call(backend, name, arguments, scope)`.

`guard/turn.py` (T1):
- `TurnState(accepted=None, in_flight=0)` — a mutable dataclass, one per unit turn.
  - `accepted: tuple[str, dict] | None` — `(name, arguments)` of the terminal call the guard
    accepted.
  - `in_flight: int` — guarded non-terminal calls running now (counted by their caller with
    `running()`; a terminal call is never counted).
  - `accept(name, arguments, lock=None)` — runs `lock`, then records `(name, dict(arguments))`;
    raises `RuntimeError` when the turn already holds an acceptance.
  - `running()` — a context manager counting one non-terminal call in `in_flight`.

`guard/exit.py`:
- `TERMINAL_REQUIRED_NUDGE` — the text a loop that must file reads when it stops calling tools.
- `NOT_RUN` — the refusal's fixed phrase (read by the live red cells and the oracle).
- `refusal(turn, name) -> ToolOutcome | None` — with `turn.accepted` set, "`<name>` was not run:
  your turn already ended with an accepted `<terminal>`, and the report it accepted stands."
  (`is_error`); `None` while nothing is accepted.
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
  moved from `agents/react.py`; `turn` given, an acceptance is `turn.accept("turn_end", arguments,
  lock)` (T1), else `lock()`.
- `execute_edit_report(workspace, arguments, tool="edit_report") -> ToolOutcome`,
  `execute_write_report(workspace, arguments)` — the shared editor over a `ReportWorkspace`, moved
  unchanged; a `report` other than `result` edits that brief (`react._edit_brief`).
- `lock_turn_reports(workspace, store=None, source=None)` — locks the workspace and every brief,
  each brief minted once; moved unchanged.
- `ReportSurface(definitions, edit, validator, warnings=None, lock=None, follows=, precedes=,
  end_after=)` — frozen.
  - `definitions() -> (edit_report def, write_report def)`, or `None` (no edit pair).
  - `edit(arguments, tool) -> Awaitable[ToolOutcome]`.
  - `validator() -> list[str]`, or `None` (no `turn_end`).
  - `follows`: the provider tools the report tools may sit right after. `precedes`: the provider
    tools that may come after them. `end_after`: those `turn_end` passes (`file_edit`).
- `TURN_END_UNAVAILABLE` — what a `turn_end` running with no validator answers (`is_error`).
- `Validator` — `Callable[[], list[str]]`, a unit's validator.
- `surface_of(provider, validator=None) -> ReportSurface | None` — the worker's
  (`SandboxToolProvider` with a workspace: `validator` or `worker_report_problems`,
  `report_warnings`, `lock_turn_reports(ws)`), the reviewer's or the lead's
  (`ReadOnlyToolProvider`: edit pair with a workspace, `briefs` while its cycle authors; `turn_end`
  with `validator`, else with `turn_end_validator` plus `turn_brief_problems`; lock with its
  receipts and source), the librarian's (`LibrarianToolProvider`'s own editor and lock, `validator`
  or its `turn_problems`); `None` otherwise.
- `compose(provider, *, free=frozenset(), terminal=frozenset(), validator=None, turn=None) -> ToolSet`
  — see Interfaces; `free` and `terminal` name the flagged tools, report tools included, as the
  caller passes them; `turn` is the loop's `TurnState`, where `turn_end` records its acceptance.
- `COPY_AFTER`; `write_report_copies(provider) -> Path | None` — the report text copies
  (Architecture).

`guard/channel.py`:
- `CHANNEL_NAMES` (= `agents.react.CHANNEL_TOOLS`), `FREE_NAMES` (`wait_for_reply`, `list_peers`),
  `TURN_END`, `RESUME_CLOSED` (`edit_report`, `write_report`, `file_edit`, `author_chain`,
  `submit_for_review`, `respond_to_review`; pinned to `agents.react`'s constants by
  `tests/test_guard_channel.py`).
- `Seat(agent_key, name, router, run_control=None, pending, note_human=None, receipt_source,
  reply_dir, receipts=None, model_label, model)` — frozen; what the channel needs from its
  seat: `pending()` the seats it resumed still in their turn, `note_human(direction, text)` its
  exchange with the human (C4), `receipt_source()` / `reply_dir()` / `model()` read at each send.
- `CoderLink(session, declared, no_session_text)` — frozen; the lead's coder as callables.
- `Channel(seat, *, coder=None, resumed=False, declared=None)` — `tool_set(base, *, provider,
  free, terminal, turn=None)` (see Architecture; `turn`, the loop's `TurnState`, kept as
  `Channel.turn`), `definitions()` (the composed set's definitions now; kept with a filed turn),
  `hook`, and the tools' executors `message` (`to="coder"`: the lead's send to its coder, refused
  in a resumed turn or without the coder declared), `list_peers` (names the coder only in the
  lead's own authoring turn, never in a resumed one), `view_receipt`, `wait_for_reply`.
- `ChannelGuard(channel)` — the `wrap_tool` hook (see Architecture); a resumed turn's `turn_end` it
  answers is recorded with `channel.turn.accept("turn_end", arguments)` (T1).
- `LINK_CALLS` (`author_chain`, `submit_for_review`, `respond_to_review`); `link_tags(provider) ->
  dict` (Architecture).
- `Inbox(role, outcome)`, `CoderEvent(provider)`, `coder_event(provider)`, `ParentNotice(role)` —
  moved from `agents/loop_hooks.py`. `coder_event` reads the authoring session's public state only
  (`drive_status`, `has_unread_result()`, `drive_failed`); while a stopped coder's result is unread
  it has a notice at every boundary, so `CoderEvent` repeats it until the lead reads the result with
  `wait_for_reply` (as before A3). `CoderEvent` tells a resumed turn nothing (ruling 2026-11-19).
  `ParentNotice` on a `resume` says the report filed in the earlier turn stands; after an accepted
  terminal call (`ctx.terminal_call` set) that the report is discarded with the failed turn;
  otherwise that the unit filed nothing this turn. It prints the cause through
  `harness.loop.safe_str`. Its `parent_told` is true only when the notice reached a seat on the
  run's channel (`router.directory`) or the human's `notify`.

## Changelog
Compacted 2026-11-21 (D1); detail in git history.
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
- 2026-11-22 — Phase 3 step 3, T1: `guard/turn.py` `TurnState`, the guard's own record of a unit turn
  (the accepted terminal call, calls in flight), written where `turn_end` is accepted
  (`execute_turn_end`, `ChannelGuard` for a resumed turn) with the lock inside `accept`; `exit.refusal`
  and `exit.stop_answer` read it with no loop object (the door's and the driver's rules); the hooks
  `SameBatchRefusal(turn)`, `TerminalRequired(turn)`, `Filing(..., turn)` are thin adapters; one state
  per `_react_loop`, passed through `loop_hooks.tool_set`/`role_hooks`. Refusal texts, definitions and
  the B23 parity unchanged.
- 2026-11-22 — T1 review fixes: `in_flight` excludes terminal calls; a failed end after the guard
  accepted carries `guard_accepted: true` in the fault record (`Filing`, also through `RoleEnd`); `turn`
  optional only for test helpers (TS/DR pass one); import footprint of `guard.exit` stated.

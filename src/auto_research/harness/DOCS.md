# `auto_research.harness` — the guard-free agent loop

## Purpose
The harness is the agent loop every unit and the bare-harness actors (co-lead, status monitor) run
on: tool registry and dispatch, budgets, context, fault containment (Phase 3 step 1). It holds the **tool registry** (A1), the **loop** (A2) and **context
management** (B5, compaction B5b/B5c), and, since Phase 3 step 3 (DR1), the **driven turn**: a unit
turn run over another agent runtime's events (`runtime.py`, `driven.py`).

## Architecture
- **Guard-free.** The harness knows nothing of receipts, citation, reports or `turn_end`'s
  validator. The MTA rules (CLAUDE.md §9.3) are the guard's (`auto_research.guard`, step 1 group B)
  and reach the harness only through its hook points (`wrap_tool`, `after_model`, `on_stop`,
  `inject`, `before_turn`; A2) and as opaque data on a `ToolOutcome` (`call_context`,
  `receipt_call_id`), which the harness carries and never reads.
- **Import boundary.** The harness's own source imports only the standard library and
  `auto_research.{harness, models, monitor, schemas, env, config_paths}` (`env` for the loop's caps
  and grace; ruling 2026-11-18). The rule binds the harness's own source, not what those packages
  import in turn. `tests/test_harness_tools.py` walks every `harness/**/*.py` with `ast`: a
  relative import is resolved against `auto_research.harness` (one above the top package is a
  breach), a bare `import auto_research` is a breach, a third-party import is a breach, and so is
  any `importlib.import_module` / `__import__`.
- **Tools.** A `Tool` is a name, a schema, an executor and the loop flags (`read_only`, `free`,
  `terminal`); provider passthrough keys (`strict`, `defer_loading`) ride in `extra`. Per-call
  timeouts stay with the sandbox, so a `Tool` carries none. A `ToolSet` is ordered and name-unique.
  It is a sequence of parts, each a function returning tools, read afresh on every view, so a
  composed set follows its live parts.
- **One snapshot per model call.** A live part can change between two views, even within one model
  turn's batch. The loop takes `snapshot()` once per model call: the definitions it sends and the
  tools its calls dispatch to come from that one reading, so they are the same objects.
- **The loop** (`loop.py`, A2). One model call per iteration (`tool_choice="auto"`, `cache_prefix`,
  the host's `call_options()`), each call of the response dispatched through the iteration's
  snapshot, the batch appended whole (every `tool_use` keeps its `tool_result`) before a terminal
  call is acted on. Budget: `cap` bounds the iterations that call a tool not flagged `free`;
  `absolute_cap` bounds every model turn. Neither is an exit for a loop whose snapshot holds a
  terminal tool: each opens the grace window, then `ReactBudgetExhausted` (§2b, D4). Silent turns
  are answered by `continuation_for` from the stop class; a hook's `on_stop` text blocks the end,
  and a blocked end is bounded by the ceiling alone, an unblocked one also by `SILENT_TURN_CAP`.
  Queued texts enter the conversation only at the top of an iteration, and never after a turn
  that left a provider-executed tool unresolved (the hold rule); the `paused` resend sends the turn
  back with nothing after it. Texts are shown one at a time: a text leaves the queue once its
  ledger line is written (the history the next turn is rebuilt from), so a record that fails leaves
  it and every later text queued, handed back when the turn ends; `delivered` is told of the ones
  shown either way, each hook in its own try (the first exception raised after all of them, or a
  note on the record's own exception when one is already in flight). A cancel there (a stop) ends
  the turn before any end runs, so the texts still queued are dropped, as every queued text is at a
  teardown.
- **Hooks.** A `Hook` has no-op defaults; a unit composes a list, called in order: `before_turn`;
  `inject(boundary=)` (drained at the top of each iteration and after each call), with `delivered`
  when shown and `requeue` for the ones never shown when the turn ends (bar a spent grace window);
  `after_model`; `wrap_tool(ctx, run, proceed)` (the first hook is the outermost layer: it may
  refuse, rewrite `run.arguments`, or inspect and replace the outcome, and set `run.receipt`,
  `run.ledger`, `run.history`, which the loop carries unread); `on_stop`; `on_end(ctx, end)`, whose
  mapping joins the end's record. Ending runs each hook's `requeue` and `on_end` in its own try, so
  one failing skips no later hook (the parent's notice runs last); the first exception is raised
  after all of them, a `ModelCallFailed` or `ReactBudgetExhausted` as itself (as a tool's passes),
  any other as an end fault. The shapes mirror the external SDKs' seams (the step-1 harness plan), so the
  guard can port to them.
- **Harness-native rules.** Inside the innermost `proceed`, in order: a name the snapshot does not
  declare is answered `"<name>: no such tool found. …"`; garbled arguments are answered; an
  undeclared argument (`Tool.undeclared_arguments`) is refused naming it (`"argument <n> is not one
  this tool takes"`, the toolkit validator's words); only then does the tool run. These three
  answers are `harness_answer(run)`, which a hook answering a call by name consults first, so the
  harness's answer comes first whichever layer answers.
- **Every fault is contained** (§9.3.8). `run_loop` routes every exception: the loop's own
  recorded failures (`ModelCallFailed`, `ReactBudgetExhausted`, `HarnessFault`) pass; a cancel of
  the running task (`Task.cancelling()`) or any other `BaseException` passes untouched, while a
  `CancelledError` a tool raises when nobody cancels this task (a cancelled future it awaited) is
  that tool's fault (ruling 2026-11-19), ranked as one in a concurrent group; another loop's `ModelCallFailed` or
  `ReactBudgetExhausted` escaping a tool or a hook passes as itself (account-wide detection reads
  its type) after this turn's end is run (texts handed back, `on_end`, `no_report`); any other
  exception — a tool's (a nested unit's `HarnessFault` included, kept as the cause), a hook's
  (`before_turn`, `inject`, `delivered`, `requeue`, `after_model`, `on_stop`, `on_end`), the
  host's (`record`, `part`, `model_turn`) or the loop's own settling of a result — ends the turn as
  this unit's `HarnessFault`, never shown to the model: texts handed back, every `on_end` (the
  parent told), `harness_fault` and `no_report` recorded. A fault while ending a `filed`,
  `unfiled` or `done` end makes the turn a `HarnessFault`: the `failed` end still runs (the parent
  told) without handing texts back twice, and the record carries the count the first end handed
  back. On a path already ending in a failure, a fault while ending joins that failure's record
  (`end_error`, `end_error_type`, beside the facts the other hooks added). Once this loop has
  decided its failure (`ModelCallFailed`, `ReactBudgetExhausted`, `HarnessFault`, or another
  loop's failure passing through), a later exception — a ledger refusing a record — never replaces
  it: the failure is raised as itself with the late exception as its note (`__notes__`) and
  context, raised from its own cause when none was set. Each line of a failure's end
  (`model_call_failed`, `harness_fault`, `grace_exhausted`, `no_report`) is written in its own try,
  a refusal noted on the failure, so the unfiled end is recorded once even when the failure's own
  record is refused. A ledger refusal after a completed end makes the turn a `HarnessFault`
  without ending it again. A fault after an accepted terminal call records
  `accepted_then_faulted: true`: the report goes with the failed turn (the caller discards it; the
  unit's `last_filed_form` is never read before the next turn resets it). Every cause is printed
  through `safe_repr` / `safe_str`, which cannot raise.
- **Parallel calls.** Each maximal run of consecutive calls whose tool is `read_only` and not
  `terminal` runs together (`asyncio.gather`); results are appended in call order, and a failure is
  raised after the whole group has finished, the gravest first (a `BaseException`, then a
  `ReactBudgetExhausted`, then an account-wide `ModelCallFailed`, then the first in call order).
  Every other call, every terminal tool included, runs alone, in order (Claude Code's rule), so a
  call after an accepted terminal call is always seen by the hooks that answer it.
- **Ends and their records.** `filed` (record `filed`), `unfiled` and `done` (a loop without a
  terminal tool), `exhausted` (`grace_exhausted`), `failed` (`model_call_failed` or
  `harness_fault`). Every end of a loop with a terminal tool other than `filed` also records
  `no_report`, after the cause's event.
- **Context** (`context.py`, B5; class-based compaction B5b, user rulings 2026-11-19; record layout
  B5c, user rulings 2026-11-20). **One compaction mechanism, ours, for every unit and every vendor**
  (provider server compaction off). It compacts ALL rounds, the latest included, into ONE user
  message; the conversation becomes `[system…, task, record]` (no assistant turn or tool call
  carried, so no thinking block must stay valid on any model). **The record, in order:** B1 a head
  line (compaction number, trigger, the moment now); B2 **Pinned** — the session's first task and
  every human ruling, word for word and tagged (the human's texts from the conversation, the
  previous record and `exchange()`, under the line that they are direction, never receipts); B3
  **Milestones** — one tagged line per coding link opened and closed (commit or rejection), CI
  pipeline or co-lead rejection, human ruling (pointing to Pinned) and report filed; B5+6 **the
  conversation with the human and the team** — ONE time-ordered thread of every text the unit was
  shown from the human or another member and every text it sent them, word for word,
  `- [r2.1 @14:05] sender → recipient: "…"`, under round headers that carry the date
  (`---- r2.1 · 2026-11-05 ----`); every text with the human whole, the last
  `compaction_recent_team_messages` (20) texts with the team whole and each older one one line
  (its tag, who to whom, the receipts it names: `_fold_team`, its blocks accounted `folded to one
  line by code`); **the other texts shown** (`H_SHOWN`, user ruling 2026-12-02: a child's report, a
  brief, an answer, a text not recognised, summarised by the fork like earlier briefings): one line
  each by code (`_shown_line`: its tag, what it is and who sent it, its status read from the
  runtime's delivery words only (`filed its report …, status <s>:`; "ended without a report", "ended
  without an answer" and "out of turns" read `status failed (…)`), the receipts it names, and the file
  holding its words, written by `ContextHost.keep_shown`; an older record's
  word-for-word `H_OTHER` items folded the same way; past the newest `compaction_texts_lines` (50) the older
  lines fold into one count line, `- N earlier texts you were shown (r1–r3): not listed; each one's
  words stay in its file under shown/`, `_fold_older`), earlier briefings word for word under
  `S_BRIEFINGS` only when no fork summarised them; B7′
  **coding links** — everything with the coding pipeline folds here (the chain's calls, texts to
  the coder, waits while a link is open: `link_tools`, `_is_link_call`): a closed link is one line
  (`_link_line`, user ruling 2026-12-02: `[r2 L3 coding of <tool> finished: committed <sha>; CI passed;
  co-lead approved]`, the round naming which holder turn's L3 it is, an uncommitted one its status and its reason in a few words, "no reason
  recorded" when none was; one line per link of the session (its ledger's links; a carried line stands only without them); past the newest 50
  the older ones fold into `- N earlier coding links: not listed; …` (`_fold_older`); no fork
  summarises a closed link (user ruling 2026-12-02); a closed link an older record
  wrote as a block shortened the same way, `_carried_link_line`); an OPEN link is its facts and a
  fork of that link's conversation only (`ContextHost.link_fork`), replaced by the closed line
  when it closes; then the chain's state lines (`chain()`); B9 **where the work stands** (the
  fork's done, open, current work, next) and B10 **how you got here** (the fork's `trajectory`: one
  forward-ordered paragraph, each "because …, therefore …" citing a tag or a handle); B11 **the
  calls** — an index, one line per call, `- [r t @time] tool → receipt` (a `view_receipt` call
  names the receipt it opened, `ContextHost.opened`; else `→ no receipt`), no arguments and no
  output, unconditionally (`index_entry`, user rulings 2026-12-01/02; view_receipt shows a toolkit
  result's arguments, result and full provenance); a carried full stub from an older record becomes its
  index line (`_terse_lines`); the receipts the fork lists in `needed` marked `needed: reopen with
  view_receipt` on the first line naming it, the call that made it (a forked compaction re-marks; a
  code-only one keeps the carried marks); past
  `compaction_index_entries` (200) lines the older ones fold into one count line at the block's
  top, `- N earlier calls (r1–r3): not listed; the ones that matter are named in your account
  above` (user ruling 2026-12-02; merged with a carried one), except a line marked needed or whose
  tag the record's own words (B9, B10) cite (`_bound_index`); B13 the fork's paper digests, one per
  paper (a newer digest replaces the carried one, user ruling 2026-12-02); old summaries as
  written; B14 the resume line naming the folder of the unit's report copies (`copies()`). Earlier
  rounds' briefings leave with the record (the fork writes what they decided); without a fork they
  are kept word for word. **Tags** (`Moment`, `tag`, `Timeline` from `ContextHost.timeline()`): `r`
  is the seat's own turn (`r{seat turn}`; since step 6a row S nothing is routed by passes or rounds, and
  an older ledger's `r{pass}.{round}` / `r{pass}` are read as recorded, `~` when inferred,
  `agents.history.place_label`), `t` the model call of the turn, `L` the coding link; local time `@HH:MM`;
  the date only on round headers; never relative. Known headings (`==== … ====` / `---- … ----`)
  let the next compaction carry the previous record forward (`parse_compaction`); a line already
  carried is not written twice. **The fork** (`ContextHost.fork(messages, definitions, feedback,
  guide)`) is the unit's own model over its unchanged live conversation, the tools its last call
  declared refused, the sections through native structured output, with the **tag index** code
  wrote (`guide`: every moment the record names) after its instruction (`prompts/session_compactor.md`;
  compaction has no model role of its own), so its trajectory cites
  moments that exist; a tag no moment carries is marked in place (`mark_tags`,
  `UNKNOWN_TAG_MARK`). When the conversation is past the forced line the fork reads it with the
  largest outputs replaced by their stubs (`fork_view`). The fork's answer is never discarded for
  its content (user ruling 2026-11-20): an answer missing a section is asked once more (the retry
  repeats the first ask and adds the problems after it, so the cached prefix is read whole), then
  kept with the missing sections as `None`; `ContextHost.check` marks an unknown handle in place and
  notes bare numbers (the record is navigation, never evidence). Only a fork that raises, or no
  structured answer twice, leaves a record without B9/B10 (the previous record's are carried). Every
  user message is classified by the host (`classify`: human, peer, runtime, earlier, other;
  `speaker`: who sent a human's or a member's text and its words): an earlier-turn record or an old
  summary is carried by class (`earlier_parts`: its first task pinned, its texts with members in the
  thread, placed by the timeline when it holds them, its outputs' index lines as index lines placed
  after the moment before them (its call lines are not listed: every output has its line), what the pipeline, the channel or a report tool answered folded away, its
  summaries as written), only runtime texts are dropped. The task is never a notice (`_task_of`).
  **Accounting is a seam in the compactor** (`Seams`, user design 2026-11-20): each block's class,
  size, fate and where it went (`Seams.block`, decided while gathering, reported when the record is
  built) and each block of the record as it is placed (`Seams.placed`); the per-class totals are
  recorded with the compaction event (`reconciliation`); the full per-block trace goes to
  `ContextHost.trace` or `compact(trace=)`, off by default in production. Only the fork calls are
  contained; building the record is our own code, so a fault there is a `HarnessFault`. What the
  runtime restates word for word (C5 + C4) larger than the window by itself raises
  `ContextTooLarge` from the hook. **The record's cap** (user rulings 2026-12-01): the built
  record is measured in tokens (`_record_tokens`: its encoded message at the characters per token
  the unit's own latest request showed, `_chars_per_token`: the encoded messages before the latest
  response reporting a size, plus the tools declared resident, over its size
  (`ModelResponse.prompt_size()`, the adapter's one-pass reading, a tool search's included) less its
  media's estimate; a response reading outside `MEASURED_CHARS_PER_TOKEN` (1.5–6) is passed over
  for the one before; none: the 3.5 estimate). Over
  `compaction_record_cap_tokens` (40,000): the fork is asked once more for shorter sections (the
  feedback names the size, the cap and a target; an answer missing a section is not taken), then
  the index bound halves until the record fits or nothing foldable is left; still over raises
  `ContextTooLarge` from `compact` (within a turn the turn ends as the unit's recorded failure, its
  parent told; at a turn boundary `history_seed` raises and the unit — `units.unit.Unit._history_seed`
  — holds it for the turn it opens, which starts and ends at once as its recorded failure, user
  ruling 2026-12-02). The reading is taken on
  the text the provider reads (`_read_text`: words, each call's name and arguments, each result's
  content; never the ledger's form, whose provider parts repeat an assistant turn), and the record
  is measured on its text at that reading; both go on the `…compaction` line (`record_tokens`,
  `chars_per_token`). The shorter answer is taken only when it builds a smaller record; the
  accounting trace holds the record built, once; a `needed` handle no index line carries is noted. Only the fork's sections and the index shrink: the
  task, the human's words, the texts shown (one line each), closed links (one line each), paper digests and carried summaries
  are never shortened. `Compaction.record_tokens` holds the measured size; a record built more than
  once notes each try. **When** (`ContextCompaction` at the top of each iteration,
  after the pending cut the unit hands over, never while held, a cold-cache one never while `busy()` (a forced or media-pressure one runs: the open link's record is its own fork, and `rebase(index)` re-anchors the lead's chain driver on the record), at least one round after
  the previous compaction): forced at window − min(max output, 20k) − 13k; media pressure (R3,
  `media_trigger`); a cold cache (idle past `compaction_cache_ttl_s` of the provider, or a key-pool
  label change) with a prompt of at least `compaction_cold_min_tokens` (stopped after three refills
  in a row); at a turn boundary (`history_seed`: the rebuilt earlier turn compacted with
  `keep_task=False`, the fork used when the turn is at least the cold floor, else code alone). Each
  compaction records its trigger, mode, the per-class sizes before and after, the window share
  freed, the fork's attempts and usage (`<label>.<action>.compaction`,
  `<label>.history.compaction`), and the next call's cache tokens
  (`<label>.<action>.compaction_cache`). `ContextBookkeeping` keeps the session counters, records
  provider context edits (a provider's own compaction as `server_compaction`, an anomaly) and drops
  a refused thinking block (B6.5). **What is not mechanism comes from the unit** through
  `ContextHost`.
- **One turn record, two runners (`TurnRun`, DR1).** What a unit turn keeps and how it ends —
  hooks, context, the queue of texts and its hand-back, every end and failure record, the fault
  routing above, the caps and grace window (`Budget`, `TurnRun._caps`, `_grace_suffix`) — is the
  base class `TurnRun` (a pure move out of the loop, 2026-11-22). `_Loop` runs a turn on our own
  model calls; `driven.DrivenTurn` runs one on another runtime. `TurnRun._decided(reason)` is told
  when an end is decided (a failure, a spent window) before anything is recorded: a no-op for the
  loop, the guard's `close` for a driven turn.
- **The driven turn (`runtime.py`, `driven.py`, DR1; review fixes
  F1-F6).** An agent SDK runs its own loop and model calls; the unit's tools are served by the door
  (`guard.server`), which this package never imports. The runtime contract (`Runtime`: `send`,
  `steer`, `interrupt`, a cancel-safe `next_event`, the flags `stop_hook` and `keeps_unsampled`,
  the counter `requests`; session calls `start`, `fork`, `reseed`, `close` for the unit's driver
  and compaction, and an optional `compacts_at`) yields five events: `Request` (one model request as a neutral
  `ModelResponse`, emitted before any of its calls reaches the door), `ToolResult` (the runtime's own
  tools only: the door's results never come on the stream), `TextSampled` (before the `Request` that
  read it), `Stopped` (`interrupted` is a stop, never a failure), `Failed` (`provider` set: the
  unit's `ModelCallFailed`; else its `HarnessFault`); an interrupt with no SDK turn running emits
  nothing. `DrivenTurn` maps them onto the loop's moments (and records each batch it places in its
  shadow transcript as our loop does, step 5 R2e: a `tool_result` line with its history part for a
  call that never returned or a result under a minted id, the runtime's own results carrying their
  part on their `runtime_tool_result` line, then a `tools` line with `results_end`, its suffix the
  countdown the door added; so `agents.history.rebuild` of an SDK turn equals its shadow transcript):
  - the caps check our loop makes before a model call runs as soon as the counted request's last
    result is in, of any kind (an accepted terminal call wins over a spent window): the door
    result that answered its last call is held back from the runtime (`result_held`, awaited by
    the driver's `SessionDoor.call`) until the check ran, so a spent window ends the turn
    (`ReactBudgetExhausted`, recorded, the runtime interrupted, then the result released) before the
    runtime samples again; a result of the runtime's own tool comes on the stream: a runtime with
    a post-tool hook holds it there until the turn read it and ran the check (`native_checked`,
    the session's `SessionSpec.checked`; claude-agent-sdk's PostToolUse). A grace window's notice is
    steered before the held result goes back. **Residual (openai-codex):** it has no post-tool
    hook, so when its own tool's result answers a request last the check runs as the turn reads
    that result, and the runtime may sample once more past a spent window (main's ruling
    2026-11-22: one request past a spent window is a bug; closed for the door and for Claude). A
    `Request` still takes the check if it is owed, then
    extends the shadow transcript (`ctx.messages`: requests, results, texts in neutral types; a call
    that never returned is answered "not run", so no call is left without a result), runs
    `model_turn` and `after_model`, logs the runtime's own tool calls and spends budget when any call
    is not free (the runtime's own tools never are). The countdown the door adds to that request's
    results (`result_suffix`) is computed before it spends: our loop's countdown for the same
    request;
  - the guard's acceptance (`accepted_now`, the guard's `TurnState.on_accept`) fixes the request
    that held it once (the runtime's `requests` then: its next request starts only after this
    result) and interrupts the runtime at once (ruling C6). A request the runtime still makes after
    it is recorded `after_accept` and nothing else: no budget, no iteration, no `model_turn`, no
    place in the shadow transcript; its calls meet the door's refusal;
  - a `Stopped` with the call accepted files the turn; with nothing accepted it goes through
    `stop_decision` (the loop's stop policy: `continuation_for`, then the hooks' `on_stop`;
    `silent_turn` and `nudge` recorded, the silent-turn cap and the ceiling as bounds): inside the
    runtime's turn when it has a stop hook, else by a new SDK turn carrying the nudge;
  - texts are drained from the hooks at every event and steered, each recorded shown (its line,
    `delivered`) only once the runtime took it; one no SDK turn takes stays queued with no line and
    is handed back as never shown; none is
    steered after the acceptance or once the end is decided, checked for every text. At the end a
    shown text no request read at or before the acceptance's request (E13) is handed back to its
    hook, `shown` set (its source notes it once) and `in_conversation` set when the turn filed and
    the text is in the runtime's history (a request read it, or the runtime keeps unread steers);
  - an unfiled end closes the guard's turn (`close("unfiled")`), so a call arriving after it is
    refused; any failure closes it before its end is recorded (a spent window only when the
    guard's `close` says no acceptance came first, F6), then interrupts the runtime and reads on to
    its `Stopped` (a `Failed` ends that read too: a runtime that failed has stopped), bounded by
    `runtime_interrupt_timeout_s`; a cancel passes with no end record, like the loop's;
  - the door's results arrive through `door_result`, keyed by the call id the door used (parallel
    calls of one tool keep their own results; only an id no request of the turn issued, one the
    door minted, answers the first open call of that name), into the shadow transcript with their figures and documents, its
    own faults through `fault` (ruling C8), and `poke` wakes the turn.
  The runtime's own tool calls are logs (ruling R3): `runtime_tool_call` / `runtime_tool_result`
  (level 7), never `tool_call` / `tool_result`; they mint nothing.
- **Compaction on a runtime (row CX; §9.12, ruling R2 2026-11-22).** One mechanism for every
  runtime: the SDK's own compaction is off (Claude `DISABLE_COMPACT`), or, where it cannot be
  (Codex), our window ends at the runtime's `compacts_at` so our forced trigger fires first.
  `DrivenTurn._compact` runs where our loop compacts, at an iteration's top: after the caps check,
  while the door still holds the request's last result. The round's results and the texts shown
  since are placed first, so `compaction_due` (the same triggers on the same counters: the
  `after_model` bookkeeping reads each `Request`'s usage) reads what the next request would carry,
  media included, with the tools the agent is offered (the door's less `omit`, plus the runtime's
  own `definitions`; also what `ContextTooLarge` and the accounting read). A compaction the
  runtime made on its own (`own_compactions` grew; Codex's `contextCompaction`) is recorded
  (`runtime_compaction`) and ours follows at once (trigger `runtime_compaction`), so C4 is restated
  word for word. When one is due and the runtime has `settle` (Codex), the counted request's held
  results are handed back first and `settle(call_ids)` awaited, so the runtime records them before
  the interrupt (LV2 ruling 2: an interrupt records a held call as aborted); then the runtime is
  interrupted and read to its `Stopped` within
  `runtime_interrupt_timeout_s` (`_to_stop`: a request it made meanwhile counts for nothing and is recorded
  with its text and calls, `compaction_dropped`, its own tools' calls as `runtime_tool_call`; the
  door refuses every call while `compacting`, each refusal a `compaction_refused` line; the stop
  policy stays silent; a runtime that does not stop in time is recorded, `compaction_stop_timeout`,
  and the record is written by code alone, the reseed ending that turn), the
  shadow transcript is compacted by `compact_turn` exactly as our loop's conversation is (the
  record built by code from what we hold: the human's and the team's texts (bounded as in our
  loop), an index line per call naming its receipt, the resume line; the sections from the `context` host's fork, which
  for a session is the runtime's own `Runtime.fork`), the session restarts on the messages before
  the record (`Runtime.reseed(history)`: the task) and the record is `send` as its next SDK turn
  (a fork that gives no structured answer is asked once more: the adapters return `None` for it and
  raise only on a provider or transport failure or past `runtime_fork_timeout_s`, 600 s),
  so the model reads `[system, task, record]`. The record comes from the shadow transcript, not the
  SDK's own transcript: the shadow holds our receipts and figure references, and is what the
  ledger replays. A text shown and not read yet is in the record, so it counts as read by the next
  request.
- **Driven-turn residuals** (DR review 2026-11-22, accepted):
  - if the bounded settle after a failure or cancel times out, the shielded read can take the
    session's next events; the session is closed at the turn's failure, so none follows;
  - a door fault arriving after the turn's last check is dropped;
  - on a failure or exhaustion, steers no request read are not handed back (as the loop's shown
    texts on a failed turn);
  - in stop-hook mode `stop_decision` runs in the runtime's callback (its exceptions are the
    adapter's to route to `fault`), its nudge can precede the silent response in the shadow
    transcript, and `iteration`/`output_tokens` can be one request stale;
  - a steer is placed in the shadow transcript after the request already running when it was sent;
  - a request read at a cap of a turn with no terminal tool is dropped unrecorded (no driven turn
    without a terminal tool exists);
  - the response is in the shadow transcript before `after_model` records `sent_len`, so the
    compaction trigger adds to the reported size only what follows it (tool results), never the
    response's own text, calls and thinking (our loop counts them); small beside the 13k forced
    margin (C2 review F4, 2026-12-02);
  - the grace notice opened at a request reaches the model with the next one (the countdown on the
    results is the loop's);
  - a spent window is decided when the next request arrives, so that request is made (its calls
    meet the closed door) where our loop makes none;
  - `TextSampled` arriving after the `Request` that read it counts one request late;
  - if recording a steer fails after the runtime took it, the text stays queued while the runtime
    holds it, so it is handed back unshown and repeated later (the turn ends as a `HarnessFault`);
  - with the interrupt at acceptance, a transport delivering `Stopped` before the door call returns
    would place `NOT_RETURNED` for `turn_end` in the shadow transcript and the `tool_result` line
    after `filed` (unlikely in-process: no await between the acceptance and the result);
  - `/stop` cancels the driver's task, not a door call running in the runtime's or the MCP
    server's task: a long toolkit call or `wait_for_reply` there runs on after the turn (bounded by
    the sandbox aborter and the teardown);
  - `Runtime.close` does not promise that `next_event` ends: a close while a resume reads events
    would hang it (the run's teardown order closes sessions after the units' turns end);
  - `_request` returns at a cap before recording that request (no driven turn without a terminal
    tool exists).
- **Live parts and the migration adapter.** `ToolSet.live(definitions, execute)` is a live part:
  every view calls `definitions()`, because declarations change between model calls (a holder's
  authoring tools, the report surface, the channel's coder tools), and each tool's executor calls
  `execute(name, args)`. The guards compose their tool sets from it (`guard.report.compose`,
  `guard.channel.Channel.tool_set`). `ToolSet.from_provider` is `live` over a pre-harness
  `ToolProvider` (`agents.react.ToolProvider`, matched structurally); roles move onto the harness
  one at a time through it.

## Interfaces / Contracts

- `run_loop(..., gate=None)`: any object with an awaitable `hold()`, awaited immediately before each
  `model.call` (nothing awaited between it and the request; row TT); `DrivenTurn(..., gate=None)`: an
  object with `requested()` and `hold()`; a request read while `requested()` is recorded `after_stop`
  (`AFTER_STOP_EVENT`: spends nothing, not framed, its calls dropped), the session interrupted, then
  `hold()`. The harness imports nothing of the gate (a unit's `guard.stop.StopGate`).
- `Tool.definition()` is the provider-neutral dict the model layer takes (`models/DOCS.md`):
  `{name, description, input_schema, **extra}`. For a tool read through `from_provider` it equals
  the provider's dict key for key, in the provider's key order: `roles._record_turn` hashes the
  declared definitions in insertion order (`history.dumps`) into the ledger's `tools_sha256`, so a
  reordered key would read as a changed tool set. A provider definition without `description` /
  `input_schema` gains `""` / `{"type": "object", "properties": {}}`, the defaults the adapters
  apply anyway.
- `Tool.undeclared_arguments(args)`: the sorted argument names the schema does not declare. A
  schema declares the names in its top-level `properties` and every name matching one of its
  `patternProperties` (unanchored, as JSON Schema reads a pattern; a pattern Python cannot compile
  matches nothing). A schema without a top-level `properties` object (`{"type": "object"}`, a
  top-level `anyOf` / `oneOf` / `$ref`) declares no name. `additionalProperties: true` or a schema
  object declares every name; an absent `additionalProperties` reads as `false`.
- `Tool` is frozen and compares by identity (`eq=False`), so it is hashable whatever its schema.
- `ToolSet` names are unique: a duplicate is a `ValueError` naming it, at construction, at
  `compose`, and on any view of a live set whose provider comes to declare a colliding name.
- Flag views (`free_names`, `terminal_names`) cover the tools currently declared; a name passed to
  `from_provider(free=...)` that the provider does not declare is in no view.
- `run_loop(...)` appends to `messages` in place and returns `LoopResult`. It raises only
  `ReactBudgetExhausted`, `ModelCallFailed`, `HarnessFault` (each after its ledger record, a
  nested unit's `ModelCallFailed` or `ReactBudgetExhausted` after this turn's `no_report`) and a
  cancel or other `BaseException`.
- Ledger lines go through `LoopHost.record(kind, ...)`; the host names them
  `<role>.<action>.<kind>`. Kinds, levels and data keys are the pre-harness loop's:
  `tool_call` (7: `iteration`, `tool`, `tool_call_id`, `args`), `tool_result` (7: `iteration`,
  `tool`, `tool_call_id`, `is_error`, `chars`, `figure_count`, `text`, the hooks' `run.ledger`,
  the history part with `figures`, `documents` and the hooks' `run.history`), `tools` (7, with the
  `results_end` part and its grace `suffix`), `filed` (3: `form`, `iteration`, `budget_used`,
  `requeued_texts`), `silent_turn` (4), `nudge` (4, `user` part), `paused_resend` (4),
  `grace_opened` (3), `grace_exhausted` (1), `model_call_failed` (1), `harness_fault` (1),
  `no_report` (3: `iterations`, `iteration`, `budget_used`, `requeued_texts`), `injection_held` (4),
  and one line per shown injection, named by its kind (3, `user` part). `model_turn` goes through
  `LoopHost.model_turn` with the definitions the call was offered.
- A driven turn writes the same kinds for the same moments (bar `tools`, `paused_resend`,
  `injection_held`: no batch or hold rule of ours), plus `runtime_tool_call` (7: `iteration`,
  `tool`, `tool_call_id`, `args`) and `runtime_tool_result` (7: `iteration`, `tool`,
  `tool_call_id`, `is_error`, `chars`, `text`) for the runtime's own tools; the door writes its
  calls' `tool_call` / `tool_result` lines. Its `iteration` counts every request it counts, silent
  ones included; `after_accept` (4: `request`, `stop`, `tools`, `content_chars`) records a request
  after the acceptance.
- Context ledger lines go through `ContextHost.record(event, ...)` with the full event name:
  `<label>.<action>.{compaction (3: trigger, number, mode, prompt_tokens, window, before, after,
  freed_share, problems, attempts, fork_input, sections, and the rewrite part op compact version 2
  with head, task, message, figures), compaction_cache (4: number, usage), server_compaction (2),
  thinking_dropped (2), thinking_stripped (2, rewrite part op strip_thinking), context_edit (4)}` and
  `<label>.history.compaction (3, the same data and through)`. `apply_compaction(messages, part,
  note=)` replays both shapes: version 2, and a retired segment boundary's part (under
  `part["note"]`, else `note`).
- The session dict a context hook reads holds `task_index`, `since`, `prompt_tokens` (the last
  response's `prompt_size()`, never its billed usage; a response recorded before row C2 decodes with no
  `prompt_tokens`, so a run resumed across C2 reads an old Anthropic server-tool turn (tool search, web
  search) at its summed usage, `_chars_per_token` up to halved, until the first fresh response: C2 review
  F3), `sent_len`
  (`open_session`; kept keys survive a resume, `sent_len` is reset), `last_call_at`, `key_label`,
  `compactions`, `refills` and `cache_pending`.
- **Compaction record residuals** (accepted, B5c review 2026-11-20):
  - an open link's start on the chain driver's path is the driver's in-memory `link_from` (its
    `mark` re-anchored on a mid-link compaction's record by `rebase`), trusted as the driver keeps it;
    a rebuild replays the cut from the `mark` its `coding_span` rewrite recorded;
  - `guard.report.write_report_copies` contains only `OSError`; any other fault of the copy is the call's;
  - a seat's report copies sit in its own agent folder, which another seat's shell may also write;
  - `analyst.tool.link_record` carries the whole `GateReport` and `ToolReviewVerdict`, not a digest;
  - the ledger reads behind a compaction (`seat_timeline`, `seat_links`, `turn_places`) are
    synchronous scans of the run ledger;
  - a B5b-layout record (its `==== What you were told… ====` headings) is not parsed for carry-forward
    (no run wrote one; the ledger-built blocks cover what it held);
  - a replay's in-turn `Point.until` is the row before the call's model row, so it admits rows other
    actors wrote while that call was in flight, which no reader of the record reads;
  - without a chain driver (the replay only, never the run path), `_link_start`'s timeline fallback
    cannot find an open link's start after a mid-link compaction: its opening call is in the record;
  - if the second open-link fork raises, the earlier record's summary for that link is dropped (the
    fresh "open" heading hides it); this needs a fork fault, judged implausible;
  - a record plus restated text at or above the forced line compacts every round: the refill breaker
    stops only cold-cache compactions and `ContextTooLarge` bounds the extreme (predates the change);
  - after a cut that kept the record, `_close_current`'s span holds the earlier outcome message; it
    only checks that the span has a model turn, so it is harmless;
  - peer texts that arrived after the record leave with the cut until the next compaction rebuilds
    them from the ledger (the existing cut's behaviour, over a narrower span).

## Dependencies
- Internal: `auto_research.schemas` (`DocumentRef`, `FigureRef`, `ToolResult` on `ToolOutcome`);
  `auto_research.models` (`ModelMessage`, `ModelResponse`, `ToolCall`, `ToolResultMessage`,
  `ToolResultPart`; `models.retry.is_exhausted_key_error` for `ModelCallFailed.account_wide`).
- `context.py` also reads `env.compaction_config` (at each call, so a patched config applies),
  `models.keys.key_pool` (the live key's label, for the cold-cache trigger) and `models.providers`
  (`media_limits`, `media_capability`, `_media.media_load`, `_dimensions`, `_pdf_page_count`).
- Depended on by: `agents/compaction.py` (the roles' `ContextHost`; re-exports), `agents/images.py`
  and `agents/history.py` (re-exports), `agents/loop_hooks.py` (`ContextTurn` and `Segments`
  subclass the context hooks), `units/unit.py` (`_history_seed`),
  `agents/react.py` (re-exports `ToolOutcome`); `agents/roles.py` (`_react_loop`
  runs `run_loop`; re-exports the failures and helpers under their old names);
  `agents/loop_hooks.py` (the roles' host and hooks); `units/spawn.py` and the router
  (`graph/router.py`) (contain `UnitTurnFailed`); the guard and the units (step 1 groups B, C).

## Dictionary-level reference
`harness/__init__.py` exports `Tool`, `ToolOutcome`, `ToolSet`.

`harness/context.py` (B5, B5b):
- `ContextHost(label, record, member, window, encode, part, fork=None, check=<none>,
  link_fork=None, links=<[]>, chain=<None>, timeline=<None>, exchange=<[]>, copies=<None>,
  classify=<"other">, speaker=<None>, earlier_parts=<whole text>, result_label=<none>,
  document_label=<none>, figure_label=<none>, grounds=<False>, link_tools=frozenset(),
  draft_tools=frozenset(), trace=None, max_output=<None>)` (frozen) — the unit's side:
  `record(event, *, level, summary, data=None)`; `member()`; `window(member)`; `max_output(member)`;
  `encode(message)`; `part(kind, *, turn, **extra)`; `async fork(messages, definitions, feedback,
  guide) -> ModelResponse` (its `parsed` the sections); `check(sections) -> (sections, notes)`;
  `async link_fork(messages, definitions, link) -> str | None` (an open link's record); `links() ->
  list[dict]` (each coding link: `link`, `round`, `brief_id`, `tool`, `status` committed | failed |
  needs_human | open, `opened`, `closed`, `commit_sha`, `reason`, `submissions_used`,
  `submission_cap`, `gate` {passed, failing_checks}, `review` {approved, issues}, `summary`,
  `events` [(time, text)], `inferred`); `chain() -> str | None`; `timeline() -> Timeline | None`;
  `exchange() -> [("to"|"from", text)]`; `copies() -> str | None`; `classify(message)`;
  `speaker(message) -> (sender, words) | None`; `earlier_parts(message)`; `result_label(part)`,
  `document_label(document)`, `figure_label(figure)` (receipt handles); `grounds(handle) -> bool`.
- Tags: `Moment(round="r?", at=None, turn=None, link=None)` (frozen); `Timeline(calls, results,
  users, starts, links, now, next=None, texts=None)` (`texts`: the ledger's thread,
  `{moment, sender, recipient, words}`; `user(text, before=None) -> Moment | None`, the latest
  showing of those words at or before `before` not yet taken; `link_at(time) -> int | None`);
  `CompactionStopped` (a fork its caller refused before sending; passes through `compact`); `tag(moment, *, turn=False, link=False) -> str`
  (`[r2.1 t3 L1 @14:05]`, `[~r?]` unplaced); `TAG_PATTERN`; `mark_tags(text, known) -> (text,
  notes)`; `UNKNOWN_TAG_MARK`.
- `open_session(messages, session=None) -> dict`.
- Hooks: `ContextBookkeeping(host)`, `ContextCompaction(host, *, cut=None, busy=None, rebase=None)`
  (`rebase(messages, index)`: told the record's index after a compaction).
- Compaction: `compact(host, messages, *, task_index, definitions, reason, number, keep_task=True,
  task_receipt=None, use_fork=True, trace=None) -> Compaction` (`text`, `figures`, `mode`,
  `sections`, `problems`, `notes`, `attempts`, `after`, `before`, `fork_input`, `task_index`,
  `inventory`: the seam's report, `guide`: the tag index the fork read); `compact_turn(host, action, turn_id,
  messages, session, *, definitions, busy=None, rebase=None, due=None) -> bool` (`due`:
  `compaction_due`'s answer when the caller asked it first); `compaction_due(host, messages, session,
  *, definitions, busy=None) -> (reason | None, estimate)` (compaction on, a member, a round since
  the last compaction, then `trigger`; a cold cache held while `busy()`); `trigger(host, messages, session, member,
  definitions) -> (reason | None, estimate)`; `fork_view(host, messages, definitions, line) ->
  (messages, replaced)`; `stub(host, part, call, *, cited) -> str` (the fork's view only); `index_entry(host, part, moment, call=None) -> str` (the record's line for a call);
  `ContextHost.opened(part, call)` and `ContextHost.keep_shown(text, name) -> path | None`;
  `Seams(trace=None)` (`block(cls, label, chars, fate, where)`, `placed(cls, label, chars, origin)`,
  `report() -> {before, after, reconciliation}`), `CLASSES`, `FATE_GROUPS`; `parse_compaction(text)`;
  `is_compaction_message(message)`; `history_seed(host, *, prompt, earlier) -> (opening, base |
  None)`; `Earlier(through, messages, definitions=[], task_receipt=None)`; `ContextTooLarge`.
  Constants: `PROGRESS_SECTIONS` (done, open_items, current_work, next_steps),
  `REASONING_SECTIONS` (trajectory), `FORK_TEXT_SECTIONS`, `FORK_LIST_SECTIONS` (needed,
  paper_digests), `COMPACTION_HEAD`, the record headings `H_PINNED`, `H_MILESTONES`, `H_THREAD`,
  `H_SHOWN` (`H_OTHER` read in a carried record only), `H_LINKS`, `H_STANDS`, `H_PATH`, `H_CALLS`,
  `H_DIGESTS`, `H_EARLIER` and sub-headings `S_FIRST_TASK`, `S_RULINGS`, `S_CHAIN`, `S_BRIEFINGS`, `RULINGS_NOTE`, `NEEDED_MARK`, `RESUME_LINE` (the record's
  last line starts with it), `NO_RECEIPT`; the fork view's `STUB_KEEP_CHARS` (300),
  `STUB_HEAD_CHARS` (1,500), `STUB_ARGS_CHARS` (300); `OUTPUT_RESERVE_TOKENS` (20,000),
  `FORCED_MARGIN_TOKENS` (13,000), `CHARS_PER_TOKEN` (3.5), `MEASURED_CHARS_PER_TOKEN` (1.5, 6.0),
  `REFILL_CALLS` (3), `REFILLS_TO_STOP` (3). `Compaction.record_tokens`, `Compaction.chars_per_token`.
- Replay and old shapes: `apply_compaction(messages, part, *, note=DEFAULT_SUMMARY_NOTE)`,
  `summary_message(summary, *, note=)`, `DEFAULT_SUMMARY_NOTE`, `KEEP_RECENT_TURNS` (4, old parts
  only), `has_server_compaction`; `record_context_edits`, `drop_thinking`,
  `strip_thinking(messages)`, `THINKING_TYPES`; `RESTATED_MARK`, `RESTATED_END`, `restated(state)`,
  `without_restated(text)` (a holder's coding-span cut).
- Media and images: `media_trigger(member, messages, kept=()) -> "media" | None`,
  `MEDIA_IMAGES_FRACTION` (0.8), `MEDIA_BYTES_FRACTION` (0.7), `document_tokens(document)`,
  `PDF_PAGE_TOKENS` (3,000); `image_tokens(path)` (`⌈w/28⌉·⌈h/28⌉` after the downscale to
  `MAX_LONG_EDGE` 2576, at most `MAX_IMAGE_TOKENS` 4784, `UNREADABLE_IMAGE_TOKENS` 1,600 for a file
  that does not decode), `keep_newest(sets)`, `IMAGE_BUDGET_TOKENS` (40,000),
  `IMAGE_LOW_WATER_TOKENS` (20,000), `IMAGE_BUDGET_COUNT` (40), `IMAGE_LOW_WATER_COUNT` (20).

`harness/tools.py`:
- `ToolOutcome` (dataclass) — one tool execution's result: `text` (what the model reads),
  `is_error`, `figures: list[FigureRef]`, `documents: list[DocumentRef]`, `result: ToolResult |
  None`, `call_context: dict | None`, `receipt_call_id: str | None` (the last two are guard data,
  opaque to the harness). Moved from `agents/react.py` unchanged.
- `Executor` — `Callable[[Mapping[str, Any]], Awaitable[ToolOutcome]]`.
- `Tool` (frozen dataclass, `eq=False`) — `name`, `description`, `input_schema: dict`,
  `execute: Executor`, `read_only=False` (may run concurrently with the batch's other read-only
  calls; MCP `readOnlyHint`), `free=False` (consumes no loop budget), `terminal=False` (can end the
  loop), `extra: Mapping` (provider passthrough keys); private `_key_order` (set by
  `live`). Methods `definition() -> dict`, `undeclared_arguments(args) -> list[str]`.
- `ToolProvider` (Protocol) — `tool_definitions() -> list[dict]`, `async execute(name, arguments)
  -> ToolOutcome`; the structural twin of `agents.react.ToolProvider`.
- `ToolSet(tools=())` — ordered, name-unique. `ToolSet.compose(*sets)` (order kept, duplicate →
  `ValueError`); `ToolSet.live(definitions, execute, *, free=(), terminal=(), read_only=())` (a
  live part: `definitions() -> Iterable[Mapping]` read per view, each definition's keys kept in
  order and those beyond name/description/schema as `extra`, every call routed to
  `async execute(name, args)`; the flag arguments name the tools carrying each flag);
  `ToolSet.from_provider(provider, *, free=(), terminal=(), read_only=())` (`live` over the
  provider's `tool_definitions` and `execute`, looked up at each call); `snapshot() -> ToolSet` (a static
  set of the tools every part holds now); `definitions() -> list[dict]`, `get(name) -> Tool |
  None`, `names() -> list[str]`, `free_names() -> frozenset[str]`, `terminal_names() ->
  frozenset[str]`, `name in set`, iteration over the current tools.

`harness/runtime.py` (DR1):
- `Runtime` (Protocol) — `name`, `stop_hook`, `keeps_unsampled`, `requests` (the `Request` events
  emitted so far); `async start(spec)`, `async send(message: ModelMessage)`, `async steer(text) ->
  token | None` (`None`: no SDK turn in flight), `async interrupt()` (the results it holds or is
  receiving stay in its history; its `Stopped` still arrives; with no turn running nothing happens), `async next_event() -> RuntimeEvent` (cancel-safe), `async
  fork(instruction, schema) -> dict | None` (`schema` a Pydantic model; a fork of the idle session
  running no tool, the session unchanged; `None`: no structured answer; raises on a provider or
  transport failure or past `runtime_fork_timeout_s`), `async reseed(history)` (the idle session restarted on a fresh
  conversation holding `history` before the next `send`; `requests` keeps counting), `async
  close()` (idempotent); optional `compacts_at: int | None` (where the runtime compacts on its own),
  `own_compactions: int` (compactions it made on its own), `definitions` (its own tools'), `async
  settle(call_ids)` (wait until the runtime recorded these calls' results, before a compaction's
  interrupt; bounded by the runtime), `async resume(spec, session)` (step 5 R2e: reopen a session an
  earlier process recorded in `start`'s place; `session` its `session.open` data plus `answers` and
  `unfinished`; raises `SessionNotResumable`; a runtime without it is reseeded by the driver), `async
  context_size() -> int | None` (U1: the size of the session's latest request as the runtime itself
  computes it for its own compaction, asked as the driver reads each request, its calls still held;
  `None`: no answer, the request's own `prompt_tokens` stand; a runtime without it is read by its
  requests' sizes). `close` keeps the session's home.
  `SessionNotResumable` (RuntimeError) — a recorded session that cannot be reopened (its record gone,
  a refusal); the driver records `session.reseed` and starts one on the ledger's rebuild.
  `LoginRefused(message, *, provider, reason, status=None, resets_at=None)` (RuntimeError, row AUTH) —
  the vendor refused the runtime's login (`reason` `unauthorized` | `usage_limit`; `status_code` =
  `status`, so a refusal no key relieves is today's account-wide `ModelCallFailed`). Optional
  `fail_over(cause) -> str | None`: the login refused (`models.logins.refuse_login`), the session
  going on on the next credential (the conversation kept, the SDK turn ended), its label returned;
  `None` when no key is left.
  A fork is bounded by the setting `runtime_fork_timeout_s` (600, `env.runtime_timeouts`).
- Events (frozen): `Request(response)`, `ToolResult(call_id, name, text, is_error=False,
  figures=(), documents=())` (the runtime's own tools only), `TextSampled(token)` (read by the next `Request`), `Stopped(stop=
  "end_turn", content="", interrupted=False)`, `Failed(cause, provider=None)`; `RuntimeEvent`.
- `RUNTIME_TOOL_CALL_EVENT` (`runtime_tool_call`), `RUNTIME_TOOL_RESULT_EVENT`
  (`runtime_tool_result`).

`harness/driven.py` (DR1):
- `DrivenTurn(*, runtime, opening, messages, tools, host, action, turn_id, cap, absolute_cap=None,
  grace_rounds=0, hooks=(), session=None, notices=Notices(), accepted, close, prepare=None,
  context=None)` — `context`: the unit's `ContextHost` for the session (its fork the runtime's;
  `None`: never compacts);
  `TurnRun` over a
  runtime (Architecture). `opening` is the message `send` starts the turn with (already the last of
  `messages` for a fresh turn; `None` for a resumed turn, which opens on the first text its hooks
  hand over, removed from the queue only once sent); `prepare()` runs first, inside the turn's
  fault routing (the driver brings its session up there); `tools` is the door's tool set (names and flags); `accepted()` the guard's accepted
  terminal call; `close(reason) -> bool` closes the guard's turn (`False`: accepted or closed
  first). Public: `run() -> LoopResult`, `poke()`, `accepted_now()`, `door_result(call_id, name,
  outcome, receipt=None)` (`receipt` rides the shadow result, as our loop's), `compacting` (a
  compaction is under way: the door runs nothing),
  a `Failed(LoginRefused)` from a runtime with `fail_over` (row AUTH, main's rule 9): a label →
  the counted batch placed, `FAILOVER_EVENT` (`auth.failover {instance, runtime, provider, from, to,
  reason, status, resets_at, outcome}`, names only, the notice as a user part) recorded,
  `FAILOVER_NOTICE` ("Your last request failed and was not answered; background commands you started
  have ended; start again any you still need, and continue from where you were.") sent and the turn
  goes on; a `SessionNotResumable` from `fail_over` → the session reseeded on the key from the shadow
  transcript (`Runtime.reseed(history, reason="failover")`, `outcome: "reseeded"`); any other failure →
  recorded `outcome: "failed"` and raised; `None` → today's path, account-wide (R6); in `_to_stop` (the
  turn stopping for a compaction) the switch is made with no notice, the compaction's record opening the
  next SDK turn, `async result_held()` (returns once the caps check the request's last result made due
  has run, or the turn interrupted the runtime or ended; any other result at once), `async
  native_checked(call_id)` (the same for the runtime's own tool's result, once the turn read its
  `ToolResult`),
  `fault(cause, tool="", call_id="")`, `result_suffix() -> str`, `async stop_decision(stop,
  content="") -> str | None`.
- `RUNTIME_COMPACTION_EVENT` (`runtime_compaction`), `COMPACTION_DROPPED_EVENT`
  (`compaction_dropped`), `STOP_TIMEOUT_EVENT` (`compaction_stop_timeout`) (row CX).
- The setting `runtime_interrupt_timeout_s` (30, `env.runtime_timeouts`; bounds every wait for the runtime's interrupt), `AFTER_ACCEPT_EVENT` (`after_accept`), `NOT_RETURNED` (the shadow's answer to a call that never returned),
  `RuntimeStreamEnded` (the stream ended inside a turn: a `HarnessFault`).

`harness/loop.py`:
- `run_loop(*, model, messages, tools, host, action, turn_id, cap, absolute_cap=None,
  grace_rounds=0, hooks=(), session=None, notices=Notices(), held=last_turn_has_unresolved_server_tool,
  call_options=None) -> LoopResult` — one turn's loop (see Architecture). `grace_rounds` applies only
  when the first snapshot holds a terminal tool; `held(messages)` is the injection hold rule;
  `call_options()` adds keyword arguments to each model call.
- `LoopResult` — `messages`, `figures`, `documents` (each once), `terminal_call`.
- `TurnRun(*, messages, tools, host, action, turn_id, cap, absolute_cap, grace_rounds, hooks,
  session, notices, held)` — one turn's record and ending (Architecture); `run()` routes every
  exception; a subclass supplies `_run()` and may override `_decided(reason)`. Helpers a subclass
  calls: `_drain`, `_delivered`, `_requeue`, `_end`, `_fault`, `_model_call_failed(exc, provider)`,
  `_exhausted`, `_caps() -> bool` (`True`: a turn with no terminal tool reached a cap),
  `_grace_suffix()`, `_filed()`, `_finish() -> LoopResult`.
- `Budget(cap, budget_cap, ceiling, grace_total, grace_used=0, ceiling_grace_end=None)` —
  `Budget.of(cap, absolute_cap, grace_rounds, *, terminal)`, `spend(ctx, consumed)`,
  `remaining(ctx)`.
- `TurnCounters(iteration, budget_used, in_grace, grace_used, ceiling_grace_end)` (`apply(ctx,
  budget)`) and `replay_counters(steps, *, free, grace_rounds) -> TurnCounters` (step 5 R2d): a turn's
  counters from its record, by the loop's own rules (each appended model turn one iteration; one whose
  calls are not all `free` spends a round, of the grace window once one is open; a ceiling window
  closes `grace_rounds` model turns after it opened; the batch the run stopped in counts as run).
  `steps`: `("model", call names)` and `("grace", "budget" | "ceiling", iteration)`, oldest first.
  `run_loop(counters=)` starts a turn the run stopped in with them, so a crash grants no budget.
- `LoopContext` — what hooks see: `action`, `turn_id`, `messages`, `session` (the host's dict,
  unread by the loop), `host`, `tools` (the current snapshot), `iteration`, `budget_used`,
  `in_grace`, `terminal_call` (`(name, arguments)` of the accepted terminal call); `held()`;
  `queue(kind, text)` (a text for the next legal boundary, never handed back).
- `Hook` — `before_turn`, `inject`, `delivered`, `requeue`, `after_model`, `wrap_tool`, `on_stop`,
  `on_end` (no-op defaults). `Proceed` — `Callable[[ToolRun], Awaitable[ToolOutcome]]`.
- `Injection(kind, text, item=None, source=None, summary=None, in_conversation=False, shown=False)`
  (`shown`: shown already, set by a driven turn when the runtime took it; `summary`:
  the source's own words for the ledger line recording it shown; default "<label> was told:
  <text>"; `in_conversation`: handed back by a driven turn although shown, the runtime keeping it
  unanswered in its history, E13); `ToolRun(call, tool, arguments, receipt=None,
  ledger={}, history={})`; `LoopEnd(kind, error=None)`.
- `LoopHost` (Protocol) — `label`, `agent`, `async record(kind, *, level, summary, data)`,
  `part(kind, **extra) -> dict`, `async model_turn(response, iteration, *, in_history, definitions)`.
- `Notices(grace_opened, grace_remaining)` — the grace texts (`{grace}`, `{remaining}`, `{finish}`).
- `UnitTurnFailed(message, *, agent, action, cause, provider="")` — the base of a unit's recorded
  failure: `agent`, `action`, `cause`, `provider`, `status_code`, `account_wide` (`False`). `ModelCallFailed(*, agent, action, cause, provider="")` —
  `account_wide`: status 401/403 or every key spent. `HarnessFault(*, agent, action, cause,
  tool="")`, `status_code` always `None` (no provider answered), with `told` (who was told of it before it was raised, set by the host's hook; class default `None`), `noticed` (whose record holds its notice: `told`'s recipient, or the human when a channel that posts nothing only recorded it for the UI; read so no later reader writes a second notice, module ui_runtime row T4) and `incident` (its cause a `RunIncident`; `account_wide` reads it, so the run stops). `RunIncident` — a fault of our code that hits every agent of the run (a shared service that did not answer once its own retries were spent; row RC0, user ruling 2026-11-23 two failure scopes): the turn it ends is the run's incident, never the unit's. `ReactBudgetExhausted` — a spent cap and grace window.
- `harness_answer(run) -> ToolOutcome | None` — the harness's own answer to a call it never runs
  (no such tool, `arguments_error` set, an undeclared argument, in that order), or `None`. For
  `arguments_error`: a call the output limit cut (`CUT_OFF_ARGUMENTS`, row CAP) reads "`{name}`
  was not run: the output budget ran out before its arguments were complete; re-issue it
  shorter, or split the work across several calls."; a call of a refused response
  (`REFUSED_TURN_ARGUMENTS`, review R1) "`{name}` was not run: the response stopped at a
  refusal, … so no call of that response runs. Re-issue the calls the work still needs in your
  next response."; any other (garbled JSON) "`{name}` was not run: its arguments were incomplete
  or not valid JSON (`{arguments_error}`). Re-issue the call with complete, valid JSON
  arguments."; the innermost
  layer (`_execute`) and the channel guard (`guard.channel.ChannelGuard`) both use it.
- `continuation_for(response, terminal) -> str | None`, `last_turn_has_unresolved_server_tool(messages)
  -> bool`, `provider_status(exc) -> int | None`, `safe_repr(value) -> str` / `safe_str(value) ->
  str` (`repr` / `str`, or a placeholder naming the type when that raises; the parent's and the
  reviewer's notices use `safe_str`); constants `SILENT_TURN_CAP` (2), `NO_SUCH_TOOL`,
  `UNDECLARED_ARGUMENT`, and the ledger event names the loop records: `NO_REPORT_EVENT`,
  `GRACE_EXHAUSTED_EVENT`, `MODEL_CALL_FAILED_EVENT`, `HARNESS_FAULT_EVENT` (together
  `UNFILED_EVENTS`, an unfiled end recorded as an honest failure), `TOOL_CALL_EVENT`,
  `SILENT_TURN_EVENT` (`data.stop` names the stop, e.g. `refusal`).

## Changelog
Compacted 2026-11-21 (D1), 2026-11-30 and 2026-12-02 (by period); detail in git history. The rulings behind current behaviour are stated in
the body (fault routing and the cancel rule, compaction).
- 2026-11-18 -> 2026-11-19 — Phase 3 step 1: package created. A1: `Tool`, `ToolSet` (live parts,
  one snapshot per model call), `ToolOutcome` moved from `agents/react.py`; the import boundary and
  its test. A2: the loop extracted from `AgentRole._react_loop`, guard-free, with the hook points,
  the harness-native answers, concurrent read-only groups, `HarnessFault` and `UnitTurnFailed`,
  the `no_report` record of every unfiled end. A3 and reviews R-A2/R-A2b/R-A3: every exception
  routed; a decided failure never replaced by a later one; per-hook isolation at the end; a
  `CancelledError` is a cancel only while the task is being cancelled (ruling 2026-11-19);
  `harness_answer` shared with the channel guard. B5: context management moved out of `agents/`.
- 2026-11-19 -> 2026-11-20 — B5b (user rulings 2026-11-19): class-based compaction replaced the
  segment boundary, the summariser role's condensation, the turn-boundary transcript and provider
  server compaction; the fork over the unit's own model. B5c (user rulings 2026-11-20): the record
  layout, the fork's answer never discarded, accounting as seams in the compactor, earlier records
  carried by class; compaction runs while a coding link is open (user ruling, B5c decision 2), with
  `rebase`; the cut resets the size estimate.
- 2026-11-21 — The `compactor` / `session_compactor` model roles and the no-op `CompactionPin` hook
  removed (user ruling 2026-11-21); the fork's instruction stays `prompts/session_compactor.md`. The
  loop's ledger event names are module constants (`UNFILED_EVENTS`, `TOOL_CALL_EVENT`,
  `SILENT_TURN_EVENT`, ...), used at their call sites and read by the live red cells' verdict
  (`tests/live_red.py`); names unchanged.
- 2026-11-22 — Phase 3 step 3 (DR1–DR3, OR, CX, rows AO and LV2, and their reviews): the context hook in
  `agents/loop_hooks.py` renamed `ContextTurn` (T1, docs); `TurnRun` and `Budget` extracted from `_Loop`
  (pure moves); `runtime.py` (the runtime contract, its events, the `runtime_tool_*` kinds) and
  `driven.py` (`DrivenTurn`, the turn on another runtime's events); `Injection.in_conversation` /
  `shown` (E13: a text in the runtime's history handed back as a pointer); no shared tool-line builder
  extracted (the door keeps its copy, a TS residual). The driven turn: the acceptance fixes its request
  once and interrupts at once (`accepted_now`, `TurnState.on_accept`); a request after it is
  `after_accept` only, carrying each call's arguments and the request's text, and its line (like
  `compaction_dropped`) says the door ran none of the request's calls and the runtime's own may have
  run, each logged; door results through `door_result`, never on the stream (its fallback by name only for an id no
  counted request issued); the caps check runs when the next request arrives, the countdown the loop's
  for each request; an exhaustion yields to an earlier acceptance; an unfiled end closes the guard's
  turn; texts recorded before they are sent, acceptance re-checked per text, a steer recorded shown only once the runtime took it
  (`injection_unsent` removed); a resumed turn opens on its first text, which leaves the queue only
  once sent; a session's start inside the turn's fault routing (`DrivenTurn(prepare=)`); both drains
  after an interrupt end on `Failed` as on `Stopped`; a request's own runtime calls logged before the
  caps check owed on it can end the turn. OR: the owed caps check runs as soon as the counted request's
  last result is in, the door's last result held (`result_held`; released after the check, at `_interrupt` and at
  the turn's end) and the runtime's own through
  `native_checked` (a post-tool hook; openai-codex has none, a residual), so a session makes no request
  past a spent window (`test_no_request_after_a_spent_window`, mutation-checked, and the oracle's four
  session-leg budget clauses, xfails removed); `_interrupt` sends, releases every held result, then
  awaits the acknowledgement within `runtime_interrupt_timeout_s` (no circular wait with a runtime that
  acknowledges only after its call in flight returned); a grace notice steered before the held
  result is released. CX (our compaction for SDK units): `context.compaction_due`, `compact_turn(due=)`
  (our loop unchanged); `DrivenTurn(context=)`, `_compact`, `_to_stop` (bounded by
  `compaction_stop_timeout`, then a code-only record), `stop_decision` silent while compacting;
  `Runtime.fork(instruction, schema)` (`None` for no answer, asked once more; `runtime_fork_timeout_s`) and
  `reseed(history)`, `transcript` removed (the record built from the shadow transcript), optional
  `compacts_at`; the trigger reads the round the next request carries; the runtime's own compaction
  recorded and followed by ours; a dropped request and a refused call recorded; the driver re-bases its request count after a reseed (requests an ended turn made and
  nobody read no longer shift an acceptance); a turn that
  stops calling tools is checked for compaction at its stop (its stop hook's nudge giving way to the
  record); `Usage` recorded as `request_usage` (the prompt size the trigger reads, with the
  conversation as it stood).
  Claude fork measured live (`logs/dev/cx/fork_cache_probe.md`): neither `tools=[]` nor the session's
  tools kept reads the session's cache, the API accepts history `tool_use` for undeclared tools,
  `tools=[]` kept. `DrivenTurn.interrupt_sent()`. DR1's moves left the oracle, the B23 and B1 parity and the loop
  tests unchanged; residuals listed.
- 2026-11-22 — Rulings: R3 (the runtime contract, its events, the `runtime_tool_*` kinds); DR design C1–C10, C6 as
  changed by main (interrupt at acceptance); OR (main's: a gap is a bug), no request past a spent
  window after any result; R2 (CX), our compaction for SDK units; LV2 ruling 2 (subagent up),
  `DrivenTurn._compact` hands back the counted request's held results and awaits the runtime's
  optional `settle(call_ids)` before its interrupt (Codex).
- 2026-11-23 — Step 5 R2d, R2e and row RC0: `TurnCounters`, `replay_counters`, `run_loop(counters=)` (a turn the run
  stopped in goes on with the counters its record left, no budget granted by a crash); `Runtime.resume` (optional),
  `SessionNotResumable`, `close` keeping the home; `DrivenTurn` records each placed batch (`_record_placed`) and the
  runtime's own placed results carry their history part (closing a step-3 gap: an SDK turn's ledger rebuilt with no
  tool result); `RunIncident`, `HarnessFault.incident`/`account_wide` (a fault caused by a run incident stops the run
  as an account-wide failure does).
- 2026-12-01 — Step 6a rows S and D: `Injection.figures` (a child's delivered report's figures on the injected message
  and its ledger part, so the rebuild attaches them where shown; `steer(text, *, figures=())` on both SDKs, through the
  sanitiser and the adapters' media checks); docs name a unit, a child, a holder and the router; the context tags read
  the seat's own turn (`r{seat turn}`), an older ledger's passes and rounds as recorded.
- 2026-12-01 → 12-02 — **Terse compaction record** (row C1, its rounds 2–3 and reviews C1, C1-2, C1-3; user rulings
  2026-12-01 and 2026-12-02, main's (8), (12)): every call one index line (`index_entry`; full stubs only in the fork's
  view, `fork_view`), the index bounded (`_bound_index`, `compaction_index_entries`, needed and cited lines kept, one
  count line); team texts past the last `compaction_recent_team_messages` one line each (`_fold_team`); the texts shown
  one line each (`H_SHOWN`, `keep_shown`) and a closed coding link one line keyed by its number and naming its round,
  both folding past the newest 50 (`compaction_texts_lines`, `_fold_older`); `_link_block` the open link's only (no
  fork writes a closed link's summary); one paper digest per paper; a `view_receipt` line naming the receipt it opened
  (nothing for a failed view); the record capped (`compaction_record_cap_tokens`, characters per token read on the
  provider's text both sides): a shorter fork answer (taken only when smaller), a halving bound, then `ContextTooLarge`;
  a turn-boundary overflow the opening turn's recorded failure (held by the unit); a shown text's status from the
  delivery's words only; a brief has no status.
- 2026-12-02 — Row C2 (user ruling): compaction reads each response's size (`ModelResponse.prompt_size()`: Anthropic's
  `message_start`, else the one-pass usage) in `ContextBookkeeping`, `_chars_per_token` and the driver's late-usage
  check, never the billed usage; `is_discovery_turn` and its skip removed (no adapter's size sums passes).
- 2026-12-02 — Row U1 (user ruling: context size the harness's job; an SDK runtime's unit reads its runtime's own
  figure): `Runtime.context_size()` (optional), asked by `DrivenTurn._sized` as each request is read and set as its
  `prompt_tokens`. Deleted (main's ruling B2: dead since Codex's requests carry their usage): the `Usage` event,
  `DrivenTurn._late_usage`, `REQUEST_USAGE_EVENT` (`request_usage`) and the reported-size bookkeeping.
- 2026-12-03 — Row D (docs pass): C2 review residuals F3 (an old Anthropic tool-search turn read at its summed usage after a resume across C2) and F4 (a driven turn's trigger leaves the response itself out of its estimate) recorded.
- 2026-12-03 — Row S (user ruling 2026-12-01, small tuning numbers are settings): the interrupt and fork bounds (`INTERRUPT_TIMEOUT_S`, `FORK_TIMEOUT_S`) are the settings `runtime_interrupt_timeout_s`, `runtime_fork_timeout_s` (`env.runtime_timeouts`); defaults unchanged.
- 2026-12-04 — Row TT: the duck-typed stop `gate` on `run_loop` (before each model call) and `DrivenTurn`
  (a request after the run's stop recorded `after_stop`, the session interrupted, then held).
- 2026-12-05 — Row CAP: `harness_answer` answers a call carrying `arguments_error` as incomplete or not valid JSON, so a call the output limit cut (`models.types.CUT_OFF_ARGUMENTS`) is answered as cut off, never run on what arrived (F-1, ledger ar-b6f9d331: a cut `author_chain` reached its tool as `{}`).
- 2026-12-05 — Row AUTH: `runtime.LoginRefused` and the optional `Runtime.fail_over`; `DrivenTurn`'s
  `Failed` branch fails a refused login over (`FAILOVER_EVENT` `auth.failover`, `FAILOVER_NOTICE`), the
  turn going on; no key left is today's account-wide failure.
- 2026-12-05 — Row CAP review fixes: `harness_answer` answers a cut-off call by telling the model to re-issue it shorter or split the work (review 5), and a call of a refused response as not run (`REFUSED_TURN_ARGUMENTS`, review R1).
- 2026-12-05 — Row AUTH review fixes: `DrivenTurn._fail_over(notify=)` also in `_to_stop` (#2), a reopen that fails reseeds on the key (`outcome`, #6), the notice names the ended background commands (#14); `ModelCallFailed.account_wide` is true for an unrelieved `LoginRefused` (R6).
- 2026-12-07 — Row T4 (module ui_runtime): `HarnessFault.noticed`, whose record holds the fault's notice (one record per fault, main's ruling 3).

# `auto_research.monitor` - run monitor

## Purpose
Records a durable, human-readable trace of a research run: inputs, agent
outputs, tool calls and results, spawned units' briefs and reports, the router's
turns, and final verdicts. It can also emit concise live progress lines to
a caller-provided stream. It is for library/CLI/notebook inspection, not runtime
agent context.

## Architecture
`events.py` provides a `RunMonitor` that stores sequence-numbered
`MonitorEvent` rows in memory and can optionally stream JSONL rows to a file
and compact progress lines to a terminal/notebook stream.
Recording is protected by a lock so concurrent unit turns, the router and agent calls do not
interleave writes. Markdown rendering groups events into logical team blocks in
this order: run, reviewer, librarians, analysts, tools, orchestration.
Live stream lines use the compact shape
`[HH:MM:SS] #NNNN $cost team(model) Llevel event actor: summary | detail` when the
event payload includes a model identifier; non-model events use just `team`. The `$cost`
column is the run's **accumulated** LLM spend at that event and is present only when a
cost meter is attached (otherwise the line is the pre-cost format, byte for byte).

`summary.py` derives the **end-of-run digest** from the event stream and renders it: what the
verdict was, how long the run took, what it cost (total, by role, and the coder's Agent-SDK
share), which tools were authored and committed, how much gate/co-lead rework was demanded, how
often a human was raised to, and — one labelled line each, full paths — where the report artifacts,
the run dir and the ledger itself are (recorded on `run.start`, so a run that produced no report
still says where to look). It is computed from the
ledger — never assembled at a call site — recorded back as one level-1 `run.summary` event, and
rendered from that stored dict by every consumer (live stream, detached follower,
`ResearchRun.summary()`, a replay of a run that died). `_format_stream_event` special-cases
`run.summary` and prints the block rather than a one-line summary.

**Cost lives here, and only here.** Each priced LLM call is one level-10 `cost.call` event
carrying the `CallCost` payload (role, member, provider, model, the token classes, litellm's
prompt-side and completion-side dollars, `price_source`, the vendor's usage object; `instance` when a unit's turn made the call; `group` and `link` on the coder's calls, the coding link's own `coder.session_start` values), and *every* event carries `cost_usd_total`. The monitor JSONL is therefore
the single source of truth for a run's spend as well as its trace ([J1]); there is no separate
cost ledger, so per-run attribution is intrinsic and cannot drift. The accumulator itself lives in
`observability.costs.CostMeter` and is attached as `RunMonitor.cost_meter` (duck-typed, so this
module imports nothing from `observability`).

`metrics.py` holds the **run's counters** (user ruling 2026-11-30: a fixed team, a team that spawns
and asks, and a team with an overseer compared by accepted evidence per dollar). `run_metrics(rows,
*, receipts)` is one pure function over ledger rows; nothing else is kept. It counts: spawns
(`spawn` calls requested, `spawn.refused` by rule, `spawn.failed` before a start, `spawn.task`
started, the last `spawn.report` filed or failed, the rest open; `not_sent`: calls answered before
the registry recorded anything, such as an empty brief or a call the door refused); jobs (`ask` calls
requested, `job.task` asked, `job.refused` by rule, `job.answer` answered or failed, the rest open,
`not_sent` likewise); channel texts by sender and receiver kind (`unit`, `human`, `coder`:
`channel.message`, its `route: coder` the coder's; `channel.reply` human → its asker's kind (a seat
or the coder) and an accepted `/steer` or announcement (`hitl.command.reply` `announce`, one per
announcement) human → unit; `coder.ask_lead` coder → unit,
`coder.ask_human` coder → human);
`wait_for_reply` calls and the seconds they parked (call line to result line, only a result that
opens `[waited `, so an interrupted call's answer adds no downtime); tokens and cost per instance
(`cost.call`'s `instance`) and per subtree (`unit.spawn`'s parent pointers), with `by_model_role` (the billed model role) inside an
instance (a coder's or co-lead's calls run in the holder's turn context); accepted result reports (never a
verdict on work, `VERDICT_CLASSES`: the overseer's and the co-lead's, main's ruling D1) by
class (`unit.turn.result` filed, the class from the `turn.accepted` line's `class`) and by class and
`status` (`report_status`; a reviewer report has none, `?`); accepted briefs
(each accepted turn's last `report.saved` per brief target, a withdrawn one dropped,
`agents.report_jobs.brief_class`); the citations in accepted result reports' claim texts
(`agents.roles.claim_texts`) by box (`provenance.boxes.box_of` over the receipt store: `evidence`,
`choice`, `fixed`, `paper`, `none`; `whole` for a whole-receipt cite; `unknown` without a store;
`error` when `box_of` raised, the first five named in `citation_errors`), counted twice: `citations`
every occurrence, `distinct_citations` each distinct citation once per box, keyed on (handle, JSON
pointer, quote) across every accepted result report of the run, so a value restated in several fields,
re-cited by a higher layer or re-filed each round counts once (main's ruling R1); and
`cost_per_evidence_citation` (the run's whole spend over the distinct evidence citations) and
`cost_per_result_report` (over every accepted result report, whatever its status: ruling R2); `None`
at zero. Whether a spawn or ask was prompted by a brief is not knowable from the ledger and is not
counted. **Past ledgers:** in a ledger whose `cost.call` lines name no instance at all (written before the
stamp), one goes to the one instance running its role when there is exactly one
(`attributed_by_role`), else to `unattributed[role]`; in a ledger that names instances, an unstamped
call (one booked outside every turn) is `unattributed`; a result whose
`turn.accepted` names no class takes `answer` for a job turn, else its definition template's
`report` (`classes_from_template` counts them: a seat's kind could have been edited at launch or
spawn); a result field the class no longer holds (a brief before ledger format 2) is dropped before
it is read; a report that still does not read is counted, its citations not (`reports_unread`); a
receipt store that does not load (an older schema, a damaged line) is named in `receipts_error` and
its value citations count `unknown`. The rendered block shows every one of these when present.
**Where it shows:** the run's end records it as one `run.metrics` line (level 1, after `run.summary`;
`graph.runtime._record_run_metrics`; a failure to compute is recorded as `{"error": ...}`); `/status` leads its
answer with the rendered block (`hitl.commands`); `python -m auto_research.monitor metrics <ledger
dir> [--receipts DIR] [--json]` computes it for any ledger. A reader inside the run's process uses
the run's own receipt store (`run_receipts`); one in another process (the shell) a read-only store
(`ReceiptStore.at(root, read_only=True)`), which skips a torn last line and writes nothing, so a
live run's receipts are never cut.

The monitor uses an XSPEC-style `chatter` level from 1 to 10. Higher values
record more detail; `chatter=10` is the full-chatty mode used for live run
inspection.

**The ledger is append-only.** Constructing a monitor over an existing JSONL **appends** and
continues its numbering (`_ledger_state`, plus a newline first if a hard kill left a torn line) —
it never truncates. A resumed run builds a new monitor over the same file, so erasing here threw
away everything recorded before the interruption. Only a deliberate fresh start is destructive, and
that is `run_research_nohup(overwrite=True)`, which removes the whole run dir. `write_jsonl()`
refuses the live path for the same reason (it writes chatter-filtered in-memory events, so it is an
export, not the record).

**One row reader; torn lines; durable lines** (Phase 3 step 5 R2a, R1 §4). Every reader of the
ledger goes through `read_rows` (streaming, byte-bounded, optional needle prefilter): the monitor's
own reopening and `from_jsonl`, `summary.summarize_jsonl`, `agents.history` (session history, human
exchange, chain lines, turn places), the status monitor's ledger tool, `provenance.calls.ledger_calls`,
`observability` (cost seed, usage rollup, run plot), the detached follower and `graph.runtime`'s stop
checklist. A **torn line** (a write cut by a kill: a partial line, a cut UTF-8 character; or by a lost
OS buffer: NUL fill; or any line that is not a JSON object) is skipped as an event that did not
happen. A monitor reopened over a ledger holding torn lines writes one `run.resume.torn` event
(team `run`, level 2, data `{file, lines: [{offset, bytes, after}]}`) before its first event, for
the lines the file does not already record at that moment (keyed by byte offset; `after` = the
sequence before it), so each torn line is recorded once even when two monitors opened the ledger
(a resume's and a setup's). A reader taking a window of a growing ledger (the detached follower,
the stop checklist's `_ledger_mark`/`_ledger_since`) bounds it at `ledger_end`, so a line still
being written is wholly in the next window, never cut into a torn fragment. The receipt store's torn last line is recorded under the same event by
`graph.runtime` on a resume (`file: "receipts.jsonl"`). **No fsync** (user ruling 2026-11-23, Q5; CLAUDE.md §13): a line is flushed at its write (open, write, close), which a killed process (SIGKILL,
OOM) never loses, since the page cache outlives it. Measured on this WSL2 ext4 disk: 11 us per line
flushed against 4.3 ms with `fdatasync`; syncing every ledger line, receipt line and blob took the
quick tier from 121 s to 142 s (+17 %; 12,138 ledger lines) and would block the event loop ~4 ms
per event. **Residual:** a host or VM loss (`wsl --shutdown`, a reboot) can lose the last seconds
of lines, leaving the ledger behind effects that reached disk (receipts, the store, git, report
files); the torn/NUL rule covers the lost tail itself; a resume re-runs from the older ledger (ruled).
**Residuals** (R2a review): reopening a ledger another process is still writing
ends its unfinished line with a newline (`_terminate_partial_line`), splitting that event into two
torn lines; `ReceiptStore._load` in a process other than the run's would cut a receipt line the run
is still writing (only the run's process opens its store today).
`run.start` carries `ledger_format` (`LEDGER_FORMAT = 7`): the ledger is the run's checkpoint from
format 1 on (CLAUDE.md §9.7, Resume); 2 (row BR) records briefs as reports of their own; 3 (row RC0)
records each report class's jobs; 4 (2026-11-30) records an `author_chain` call's chain as one list,
`links`; 5 (row 6a N) names a spawned unit by the name its parent gave it, keys its briefs `brief/<n>`
and stamps each report with what it answers; 6 (step 6a row S) records the run's topology on
`run.start` and the router's `route.turn`/`route.end` lines (no `orch.node.*`), one `analyst`
definition and report class, no `follow_up` or `what_to_probe` brief; the refusal
of a ledger without it, or with another format, belongs to the resume sequence (R2h).

**JSONL vs human-visible split:** when a `jsonl_path` is set, ALL events (levels
1–10) are always written to the JSONL file regardless of `chatter`. Only events
at `level <= chatter` are kept in memory, rendered in Markdown, and written to
the optional live stream. This means the log file is always a complete
diagnostic trace, while terminal/notebook output is filtered by `chatter`.

**Every field is recorded whole** (2026-10-17), one tool call per line pair, like a Claude Code
session file: a role's `*.tool_call` line (written before the call runs) carries the model's
arguments; its `*.tool_result` line carries the returned text and, for a worker's call, the
runtime's `call_context` (`provenance.calls.resolve_call_args`), so the pair rebuilds the arguments
the call ran with (`provenance.calls.ledger_calls`). An agent reading the ledger is bounded by its
own windowed tools, never by the record.

**The ledger is each agent's session history** (2026-10-18, B1). A ReAct loop also records its
turn's start (`*.turn_start`), every returned model turn whole (`*.model_turn`), the nudges it
appends, and marks each conversation-bearing event with a `data["history"]` part, so
`agents/history.py` rebuilds every call an agent made from this file alone.

**Unit instance identity** (CLAUDE.md §9.7, ruling 2026-11-18; Phase 3 step 1 C3). Every unit
instance opens on the ledger with one `unit.spawn` line (team `run`, level 3, actor = the instance's
name; data `{instance, definition, parent, call}` plus `model` and `runtime` when given) and closes with one `unit.end` line (level 3,
data `{instance, reason}`). Between them every event whose `actor` is that name carries
`MonitorEvent.unit` = `UnitIdentity(instance, definition, parent, call)`. A starting unit is depth
0: instance = its name (`agent_key`), no call; a starting seat under a parent in the topology names
that parent (the human's spawn, step 6a row S), the root none. A spawned unit's instance is
the name its parent gave it (`instance_id`, row 6a N), recorded with the spawning call, so a resume
names the same instance. `unit.end`
reasons written by `graph.runtime`: "the run ended" (`end_run`, the last `finally`), "the run's
setup failed", "the run failed", "the run was stopped" (a stop's cleanup; "the run failed" for a
fatal one). A monitor built over an existing ledger rebuilds its instances (`_ledger_state`), so
a resumed run spawns no open instance twice and reopens one that ended. Unstamped: events whose
actor is not a unit's name — `run.*`, `preflight.*`, `store.*`, `env.*`, `cost.call` (actor = the
model role; its data names the instance whose turn made the call since 2026-11-30, `instance`), the coding pipeline's
`coder.*`/`gate.*`/`review.*` rows, and any router event naming a unit by a literal
string that is not the seat's `agent_key`. The `unit` key is written only when set, so every other
JSONL line is unchanged. A coder's `coder.tool_use` line carries `id` (the vendor's call id) and Claude's `coder.tool_result` line
`tool_use_id`, the id of the call it answers (Codex's use line holds its own output).

## Interfaces / Contracts
- `RunMonitor(chatter=10, run_id=None, jsonl_path=None, stream=None, cost_meter=None)` creates one
  monitor. `chatter` must be in `1..10`; `stream` is an optional text stream that receives
  one concise line per visible event, prefixed with the event team and optional
  model string; `cost_meter` is any object exposing `.total_usd` (the run's
  `observability.costs.CostMeter`), whose reading is stamped on every event as `cost_usd_total`.
  `run_research` sets both the meter and the monitor's `run_id` (the **run's** id, so a log line
  names the run dir a reader can open).
- `await RunMonitor.record(team, event, *, level, summary, actor=None,
  data=None)` always streams to JSONL; stores in memory and returns the event
  only when `level <= chatter`; when `stream` is set, also writes one compact
  progress line for visible events.
- `RunMonitor.record_now(...)` - the same, for a caller that cannot await, written before it returns
  (`record` delegates to it): the inbox's `inbox.*` lines (`run_control.RunControl`, step 5 R2c).
- `RunMonitor.events` returns a stable tuple snapshot.
- `RunMonitor.events_by_team()` returns events grouped in report order.
- `RunMonitor.render_markdown(grouped=True)` returns a Markdown report.
- `RunMonitor.write_jsonl(path=None)` writes all events as JSONL.
- `RunMonitor.write_markdown(path, *, grouped=True)` writes a Markdown report. Pass `grouped=False` for sequential (pipeline-order) output.
- `RunMonitor.from_jsonl(path, *, chatter=10)` reconstructs a RunMonitor from a previously written JSONL file (for offline rendering); torn lines skipped.
- `read_rows(path, *, start=0, end=None, needles=(), require=(), torn=None) -> Iterator[dict]` - the
  one ledger row reader: the JSON-object rows of a JSONL record, oldest first, streamed. `start`/`end`
  bound the bytes (a line crossing `end` is not read); only lines holding one of `needles` (if given)
  and every one of `require` are parsed (and only those checked for tearing); a torn line is skipped
  and appended to `torn` as a `TornLine`; a blank line is skipped; an absent file has no rows.
- Monitor payloads are converted to JSON-safe values. Pydantic models are
  dumped in JSON mode, paths become strings, and unknown objects fall back to
  `repr()`.

- `CURRENT_INSTANCE` (`events.py`): a `ContextVar[str | None]`, the unit instance whose turn runs in this
  context, set by `agents.roles._one_turn_at_a_time` (every turn entry, a message resume, the lead's
  authoring) and read by `observability.costs.CostMeter` (`cost.call`'s `instance`).
- `metrics.run_metrics(rows, *, receipts=None, template=...) -> dict` (above); keys `spawns`,
  `rebriefs` (`refused` by rule), `jobs`, `messages` (`"<sender kind>-><receiver kind>"`; the launch ping's lines, asker `PREFLIGHT`, count toward none), `waits` (`calls`, `idle_s`), `cost_usd`,
  `subscription_usd` (of `cost_usd`, the `cost.call` rows `billed: subscription`: an official harness on its
  vendor's login, row AUTH, main's ruling R9; `render_metrics`' spend line "of which billed to a subscription"),
  `llm_calls`, `tokens`, `instances` (`{definition, parent, cost_usd, calls, tokens, by_model_role,
  subtree_cost_usd, subtree_tokens}`), `roots` (each root's subtree cost: a starting unit, or an instance whose
  parent the ledger does not hold, the overseer never; with the overseer's own spend and `unattributed`
  they sum to `cost_usd`, row 6a A, row ON), `unattributed`,
  `attributed_by_role`, `reports`, `briefs`,
  `classes_from_template`, `reports_unread`, `citations` (`BOXES`), `cost_per_evidence_citation`,
  `cost_per_result_report`.
- `metrics.ledger_metrics(path, *, receipts=None, store=None)`: over a ledger folder (its
  `monitor.jsonl`) or a JSONL file; boxes by `store`, else the store at `receipts` (default
  `receipts` beside the ledger) opened by `open_receipts` (the process's own, else read-only).
- `metrics.run_receipts(run_id)`: the run's store as the run holds it (`ReceiptStore.for_run`).
- `metrics.recorded_metrics(path) -> dict | None`: the last `run.metrics` payload on a ledger.
- `metrics.render_metrics(metrics) -> str`: the plain-text block (`/status`, the CLI).
- `python -m auto_research.monitor metrics <ledger> [--receipts DIR] [--json]` (`__main__.py`).
- `await RunMonitor.open_instance(name, *, definition, parent=None, call=None, model=None, runtime=None) -> UnitIdentity`
  (`model`: a spawned unit's model as its seat file names it, recorded on `unit.spawn` when given, row 6a M;
  `runtime`: the agent harness it runs on, `units.runtime.runtime_name`, recorded likewise, row H1)
  (`unit.spawn`; opening a name already open records nothing, nor a name holding a `unit.stop` line, written
  here or read back from the ledger: a stopped instance is never opened again, main's ruling Q4, row S5) and `await
  RunMonitor.close_instances(*, reason) -> list[str]` (`unit.end` for each open instance, once).
  Callers: `graph.runtime.open_unit_instances` / `close_unit_instances` / `end_units`.
- `await RunMonitor.close_instance(name, *, reason) -> bool`: `unit.end` for one open instance (a parent's
  stop of its subtree ends each of its instances so, leaf to root, `units.spawn.Spawner.stop`); `False`, and
  nothing written, for a name never opened or already ended (a reopened ledger knows which).
- `RunMonitor.last_event_at(actor) -> float | None`: when `actor` last recorded an event in this process
  (`time.monotonic`), a display clock only (a parent's "last step N ago"); lines whose actor is the unit a thing was done to (`inbox.put`, `inbox.cleared`, `spawn.task`, `unit.regrant`, `unit.seat`, `unit.spawn`, `unit.stop`, `unit.end`) are not its steps; ledger order stays by `sequence`.
- Instance identity residuals (C3): the starting units' `unit.spawn` lines precede `run.start`;
  the unstamped classes above.
- `events.RUN_END = "run.end"`, `events.END_STATUSES = ("finished", "stopped", "failed", "refused")`: the
  line a run's process writes as it ends, its last (`graph.runtime.run_research`'s `_end_ledger`, row L:
  every process that held the run's lock writes exactly one, after `run.summary` and `run.metrics` and after
  the run's UI socket closed); `refused` marks an attempt refused before it ran (before `run.start`),
  which leaves the run's state as its last other end says (`run_access.run_summary`).

## Dependencies
- External: `pydantic`.
- Internal: used by `auto_research.agents`, `auto_research.units`,
  `auto_research.graph`, and `auto_research.cli`.

## Dictionary-level reference
- `TEAM_ORDER` - canonical team grouping order for reports.
- `LEDGER_FORMAT = 7` - the ledger format `run.start` carries (`data["ledger_format"]`); 2 since row BR, 3 since row RC0, 4 since 2026-11-30 (`author_chain` files `links`), 5 since row 6a N (children named by their parents, briefs keyed `brief/<n>`, `answers` stamps, the `brief` report class), 6 since step 6a row S (the topology on `run.start`, `route.*` lines, one `analyst` report class), 7 since row T1 (`unit.turn.start` `toolkits {name: commit}`, `unit.toolkit.view` one line per toolkit); what each changed, as a resume refusal says it: `graph.router.FORMAT_CHANGES`.
- `TORN_EVENT = "run.resume.torn"` - the event recording skipped torn lines, `{file, lines}`.
- `ledger_end(path) -> int` - the byte after the last newline (0 for an absent or line-less file):
  where a window over a growing ledger ends.
- `TornLine(offset, size, after=None)` - a torn line: first byte, bytes (newline included when
  present), the `sequence` read before it; `.record()` is its ledger form `{offset, bytes, after}`.
- `TEAM_LABELS` - display labels for known team names.
- `validate_chatter(chatter: int) -> int` - validates the `1..10` chatter
  range.
- `default_monitor_jsonl_path(stem: str = "run") -> Path` - returns a
  timestamped monitor JSONL path under `<runtime_dir>/monitors/`
  (`runtime_dir` from `config/orchestration.yaml`).
- `MonitorEvent` - Pydantic event row with `run_id`, `sequence`,
  `created_at`, `team`, `event`, `level`, `summary`, optional `actor`,
  JSON-safe `data`, `cost_usd_total` (the run's accumulated spend at that event; `None`
  without a meter, so pre-cost logs still validate) and `unit` (`UnitIdentity | None`).
- `UnitIdentity(instance, definition, parent=None, call=None)` - frozen; `MonitorEvent.unit`.
- `instance_id(name, *, parent=None, call=None) -> str` - `name`, for a starting unit and for a spawned
  one (the name its parent gave it, row 6a N); a starting unit with a call, or a spawned one without, raises.
- `RunMonitor` - lock-protected event collector, Markdown/JSONL renderer, and optional
  live progress-line streamer.
- `CURRENT_INSTANCE` - the running turn's instance (`events.py`; Interfaces).
- `metrics.METRICS_EVENT = "run.metrics"`; `metrics.TOKEN_CLASSES`; `metrics.BOXES` (the citation
  counters); `metrics.run_metrics`, `ledger_file`, `open_receipts`, `run_receipts`, `ledger_metrics`,
  `recorded_metrics`, `render_metrics` (Interfaces).
- `summary.build_run_summary(events) -> dict` - derive the end-of-run digest from monitor events
  (`MonitorEvent`s or plain JSONL dicts).
- `summary.summarize_jsonl(path) -> dict` - same, read from a monitor JSONL (needed below
  `chatter=10`, where `cost.call` events exist only in the file).
- `summary.render_run_summary(summary) -> str` - render a stored digest as the plain-text block.
- `summary.summary_from_events(events) -> dict | None` - the `run.summary` payload already
  recorded, so consumers render what the run computed instead of recomputing it.

## Changelog
Compacted 2026-11-21 (D1) and 2026-12-02 (by period); detail in git history.
- 2026-05-28 -> 2026-09-25 — `RunMonitor` (JSONL streaming, grouped Markdown, offline
  reconstruction, progress lines, paired `*.tool_call`/`*.tool_result`); the ledger as the single
  source of truth for spend ([J1]: `cost.call`, `cost_usd_total`, `run.summary`); [R1] the verdict line
  reads `assign_to`.
- 2026-10-17 -> 2026-10-18 — every field recorded whole, `call_context` on `*.tool_result`; the ledger
  as session history ([B1]: `*.turn_start`, `*.model_turn`, `*.nudge`, `data["history"]` parts) and
  the context events (`*.compaction` and its kin, `*.history.unreadable` / `.unavailable`).
- 2026-11-21 — Phase 3 step 1 C3: unit instance identity (`UnitIdentity`, `instance_id`,
  `open_instance`, `close_instances`, `MonitorEvent.unit`), rebuilt from an existing ledger on resume.
- 2026-11-22 → 11-24 — **Phase 3 step 5** (R2a, R2c, S1, DOC5) and rows BR, RC0: one row reader `read_rows` for every
  ledger reader (torn and NUL lines skipped and counted, a cut UTF-8 tail no longer breaking a reopening);
  `run.resume.torn` recorded once per torn line, checked against the file; windows over a growing ledger end at
  `ledger_end`; `run.start` carries `ledger_format`; residuals recorded (reopening a live ledger, the receipt cut
  outside the run's process); no fsync (user ruling Q5, 2026-11-23; measured +17 % on the quick tier);
  `close_instances(order=)` ends names leaf to root first (S1); `record_now` for the inbox's lines (R2c);
  `LEDGER_FORMAT` 2 (briefs are reports of their own, BR) and 3 (`run.start` records each report class's jobs, RC0
  review), each older format refused at resume before anything is read or written.
- 2026-11-30 — `LEDGER_FORMAT` 4 (main's ruling: `author_chain` files one `links` list, the crash reopen (row K8) files its
  briefs again from it). **Run metrics** (user ruling: compare team shapes by accepted evidence per dollar):
  `metrics.py` (`run_metrics`, `run.metrics` at the run's end, in `result.json`, at the head of `/status`, `python -m
  auto_research.monitor metrics`); `CURRENT_INSTANCE` stamped on every `cost.call` (main's ruling; closes its
  instance-identity gap); the result class read from `turn.accepted`'s `class` (main's ruling, templates only the
  past-ledger fallback); review (main's rulings R1, R2): distinct citations and cost per distinct evidence citation,
  `report_status`, `not_sent` and `open` counts, coder ↔ human texts by asker, error boxes, the role fallback only on a
  ledger with no stamped `cost.call`.
- 2026-11-30 → 12-01 — **Step 6a** rows N, M, A, S, D: `LEDGER_FORMAT` 5 (names at spawn, `brief/<n>` keys, `answers
  {receipt, sha256}`, the `brief` class; `instance_id` returns the name) and 6 (the router's `route.*` lines, the
  topology on `run.start`, one analyst definition and report; `instance_id` admits a parent with no call), each older
  format refused at resume; `open_instance(model=)`; a `cost.call` keeps the billed model role and member beside
  `instance`, `cost_by_role` renamed `cost_by_model_role` and the metrics' `by_role` `by_model_role` (main's ruling D2);
  `run_metrics` gains `roots` (each root's subtree cost) and `rebriefs.refused`, both in `/status`; the summary reads
  the root's report from `reviewer.route.filed`, counts `human_rounds` from `run.finish`, and falls back to the route's
  end for its status (S review S1 9); `history.team_of` is the seat's own; the lock's writers named as units and the
  router.
- 2026-12-02 — Row U1: the `cost.call` payload as `observability.CallCost` now holds it (litellm's dollars, the vendor's usage object).
- 2026-12-03 — Row S1 (subtree stop): `RunMonitor.close_instance(name, *, reason)` ends one instance (`unit.end`), `last_event_at(actor)` a display clock.
- 2026-12-03 — Row S5 (subtree stop, resume): `RunMonitor.open_instance` writes nothing for a name holding a `unit.stop` line (`STOPPED_EVENT`; tracked live and read back by `_instances_of`, which now also returns the stopped names).
- 2026-12-04 — `LEDGER_FORMAT` 7 (row T1, module unit_repl): a unit may run several toolkits; `unit.turn.start` records `toolkits {name: commit}` in place of `toolkit`, `unit.toolkit.view` names its toolkit, one line per moved toolkit; a format-6 ledger is refused at resume.
- 2026-12-05 — Row AUTH (main's ruling R9): `run_metrics` `subscription_usd` (in `run.metrics`, `result.json`, `/status`).
- 2026-12-05 — Row ON (main's ruling D1): a verdict on work (`VERDICT_CLASSES`: `overseer_verdict`, the co-lead's
  `verdict`) is counted in no report figure (`reports`, `report_status`, `cost_per_result_report`); the overseer,
  in every run now, is an instance with its own spend and no root (`OVERSEER_DEFINITION`): roots, its spend and
  the unattributed spend sum to the run's total.
- 2026-12-07 — Row B (module ui_runtime): `events.RUN_END` and `END_STATUSES` named (the writer is row L's).
- 2026-12-07 — Row L (module ui_runtime): `run.end` written by every process that held the run's lock, its ledger's last
  line (`graph.runtime._end_ledger`); `result.json` retired, `run.metrics` read from the ledger. Residual (ruled): a
  ledger written before `run.end` existed reads died.
- 2026-12-08 — Row LV6b-P (module ui_e2e): `metrics.PREFLIGHT` and `summary.PREFLIGHT` (= `hitl.router.PREFLIGHT`, a test pins them): the launch ping's question and answer count toward no message and no HITL raise.
- 2026-12-16 — Rows R1, R2 (module ui_launch_nav): `unit.turn.start` carries `runtime` (the unit's model member's runtime); a coder's `cost.call` (role `coder`, booked under its holder's `instance`) carries `group` and `link`, the link's `coder.session_start` values; both additive, no `LEDGER_FORMAT` bump.
- 2026-12-17 — Row R3 (module ui_launch_nav): a `coder.tool_use` line carries `id` (the vendor's call id) and a `coder.tool_result` line
  `tool_use_id`; additive, no `LEDGER_FORMAT` bump. `summary` counts `*.tool_result` lines and reads neither field.
- 2026-12-17 — Row H1 (module ui_harness): `RunMonitor.open_instance(runtime=)` adds `runtime` to `unit.spawn` (the unit's agent harness, `runtime_name`), so a resumed unit, which writes no `unit.turn.start`, still names it; additive, no `LEDGER_FORMAT` bump.
- 2026-12-17 — Module announce: an accepted announcement counts as one human → unit message.

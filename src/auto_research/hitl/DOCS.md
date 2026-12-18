# `auto_research.hitl` — raise-to-human clarification channel

## Purpose

The cross-cutting **raise-to-human** channel (CLAUDE.md §9.7/§9.8): a single injectable
`HumanHandler` every role uses when blocked, plus pluggable connector backends (CLI stdin,
Slack, Telegram, WhatsApp), an auto-detecting resolver, and the launch-time channel ping. It is a
**clarification** channel, fully decoupled from toolkit merging — the runtime never asks a
human to merge.

## Architecture

A role reaches the human with `message(to="human")` (E12: every unit via
`guard.channel.Channel`, the coder via `sandbox.merge_flow`), routed by **`router.py`**'s
`SeatRouter`. The call builds a `HumanQuery` and returns at once; the router awaits the resolved
`HumanHandler` in a background task (the connector still blocks on its reply — decision #1, no
durable suspend-resume, §12) and delivers the `HumanResponse` to the sender's inbox as a nudge. No
fabrication, no silent hang: with no handler wired `human` is not an address, and
`resolve_human` raises `HumanInputRequired` (the §9.8 headless fail-safe) for a direct call.

- **`router.py`** — the quick channel between any two seats, the human one endpoint (E12).
  `SeatRouter(run_control, human_handler=None, *, monitor=None, mirror=True, store=None)`:
  `register(key, seat)`, `directory(sender)` (every other seat, then `human` when attended),
  `seat(key)`, `state(key)` (working / finished / not started, or "stopped by <parent>", for
  `list_peers`), `stopped_by(key)` (the parent whose stop ended the seat:
  `units.spawn.Spawner.stop` marks the unit `stopped_by`, row S2 of the subtree stop),
  `register_stopped(key, by, *, role="", model=None)` (row S5: a resumed run's stopped, never-wired instance
  keeps its address as a `StoppedSeat(agent_key, stopped_by, role, model)`, `model` its member's handle from
  its seat file, so `list_peers` names its model; a live seat registered under the name is kept),
  `record_message(sender, to, text, *, route)` (ledgers a holder's text to its coder),
  `send(sender, to, text, *, handles, receipt_source, reply_dir, kind, model) -> (text,
  is_error)` (never blocks; a text from a stopped seat is refused, "message was not sent: you were stopped
  by <parent>."; a text to one is refused naming who stopped it, the seats the sender may reach listed
  without the stopped ones: "message was not sent: <unit> was stopped by <parent | you>. Seats you can
  reach: …"; a stopped seat stays in the directory, so its address stays declared and `list_peers` reads
  its state), `ask_human(query, *, deliver, receipt_source)` (the background wait;
  raises `HumanInputRequired` unattended), `outstanding(key)` (an open question to the human, seats
  `key` resumed, and seats it texted while they worked that have neither texted it back nor ended that
  turn, `RunControl.owed_by`), `deliver_reply(key, text, *,
  handles=(), kind="reply")` (the human's answer to a seat's query into its inbox, resuming a seat
  that filed meanwhile; the production path the invariant drivers deliver a reply through, C3). Routes: live seat →
  its `RunControl` inbox; a seat with a kept turn → inbox + resume task (registered on
  `RunControl.register_resumed`, a notice to the sender seat when it ends); not started → inbox;
  A stopped seat is resumed by nothing: `wake`, `_resume_waiting` and `restart` pass it by; a resume of
  it a parent's stop cancels tells each seat it was resumed for, once, "<unit>'s resumed turn ended:
  <parent | you> stopped it." (`_tell_stopped`, kind `notice`, read by the task's done callback, so a resume
  cancelled before its first step tells them too; a cancel by the run's
  own stop tells nobody, and a seat the same stop ended reads nothing).
  `wake(key, entries)` (D5) resumes an idle seat with a kept turn for the texts its filing batch
  drained and put back (`(sender, kind)` each), through `_resume_waiting(key)`: a seat's message,
  the human's reply, a steer, a child's report, an answer or an alert (`run_control.WAKING_KINDS`, from a
  seat or the human) wakes it; a
  notice or a coder's text waits for its next turn; one resume reads them all; a sending seat
  still in its own turn waits for it (`register_resumed`), one that has finished only gets the
  end notice, so two idle seats never wait on each other (board D7). Every resume re-checks the
  seat's inbox when it ends, so a text that arrived as it filed is read by one more resume. A
  resumed turn that raises `ReactBudgetExhausted` ends the run (ruling D6; but the resume of a filed
  answer to a job, `seat.kept_answer()`, row RC2: that job's failure, ruling Q1, the sender told
  `OUT_OF_TURNS`, the run goes on): `_resume` records
  `channel.resume.exhausted` (level 1), drains the seat's inbox, clears its kept turn, calls
  `RunControl.fail(exc)` and re-raises (`_start_resume` reads the task's exception, so asyncio has
  nothing to warn about); any other failure stays the sender's news (`channel.resume.error`), and a
  `HarnessFault` whose notice is on no record (`noticed` unset) also reaches the seat's parent
  (`guard.channel._parent_of`; the human through the connector's `notify`, a failed notice recorded
  as `channel.notice.error`); a recipient the fault's notice already reached (`noticed`: told, or recorded
  for the UI) gets no second one (one record per fault, row T4). Every resume starts through `_start_resume`, which
  marks the seat busy (`_resuming`) until its loop ends, so a text arriving in between joins the
  inbox that resume reads (`_busy` routes it "live") instead of starting a second; human →
  background wait, reply (`kind="reply"`) or notice (timeout/fault) to the sender's inbox, a filed
  sender resumed reply-only. Texts mint no receipt; the handles a text attaches or names in its
  prose that are receipts of the run travel with it (`InboxEntry.handles`) and are listed for the
  recipient, who may open any receipt anyway (view is global, user ruling 2026-10-27); an attached
  handle not in the run is named back to the sender. A human attachment resolves through the run's
  `RunView`. The human's files are minted with
  `attachments.mint_reply_attachments(..., parent=None)` — the reply text is never a receipt.
  Mirror: seat-to-seat texts are posted with the handler's `notify(text)` when it has one and
  `orchestration.yaml: channel_mirror` is on. Ledger: `channel.message`, `channel.reply`,
  `channel.reply.timeout`/`.error`/`.unanswered`, `channel.resume`/`.end`/`.error`,
  `channel.mirror.error`; a router built over a ledger (a monitor with `record_now`) refuses a
  `RunControl` that records no inbox on it (`inbox.put`/`.shown`/`.cleared`, step 5 R2c; the run binds
  it where it builds the control). A query's answer, timeout notice or fault notice is put in the
  asker's inbox (`deliver_reply(..., msg_id="answer/<query id>")`) **before** the line closing the
  query, and that put closes it too: a crash between leaves the answer pending, a crash before it
  leaves the query open, told at the resume.
  **At a resume (step 5 R2c; design R1 §1, the channel's row; ruling 2026-11-23):** a message sent
  while the run is down reaches nothing, and every start drops the connector's held updates
  (`TelegramHandler.start`, fresh or resumed). `open_queries(rows) -> list[OpenQuery]` replays the
  ledger rows: each seat's question to the human (`channel.message` to `human`) no closing line
  (`QUERY_CLOSED`: `channel.reply`, `.timeout`, `.error`, `.unanswered`, or an `inbox.put` of
  `answer/<query id>`, `ANSWER_PREFIX`) answers, in order; it only
  reads (a coder's `coder.ask_human` is not one: its session is reset at an incident).
  `await tell_unanswered(queries) -> list[str]` tells each asker by a notice in its inbox (id
  `unanswered/<query id>`, so a second resume tells it once; a notice waits for the seat's next
  turn) that its question went unanswered because the run stopped and that it may ask again, then
  records `channel.reply.unanswered`, closing the query; nothing is posted to the human again.
  `restart(key)` (step 5 R2h) is a resumed run's start for one seat, once its inbox is restored: a seat
  whose resume of its kept turn the run stopped in (`Unit.unfinished_turn()`, an `Unfinished` with
  `resume=True`) goes on with it (`_start_resume`; the seats whose texts that resume was shown wait
  for it again, `register_resumed`, and hear how it ended); a seat stopped in another turn is left to
  the caller that re-issues it by key (`_busy` holds it busy until then, so no text resumes its earlier
  kept turn); any other seat goes through `_resume_waiting` (a kept turn and a waking text resume it).
  Residual: the senders a continued resume registers as waiting may not be live (they are not yet, at
  the start); one that never waits only gets the end notice later, as a finished sender does.

- **`base.py`** — `HumanHandler` type, `HumanInputRequired`, and `resolve_human` (the one
  chokepoint that calls a handler, normalizes sync/async + bare-`str` returns, and enforces
  the fail-safe). `HumanInputRequired` is re-exported from `sandbox.merge_flow` for
  back-compat.
- **`resolve.py`** — the auto-detection chokepoint (decision #4): `resolve_handler` picks a
  concrete handler by precedence (explicit handler → explicit channel → **auto**, where
  `sys.stdin.isatty()` → CLI else the `orchestration.yaml: human_channel` default).
  `CHANNELS` is the one table of human channels (row T1): name (`ui`, `none`, `cli`, `telegram`, `slack`,
  `whatsapp`) → `ChannelEntry(handler, env_vars, detached)`, `handler` the `(module, attribute)` of its class or
  function (`None` for `none`), `env_vars` the variable names its connector reads (each connector's `ENV_VARS`
  is this tuple, the same object), `detached` whether a detached run may be attended on it (`cli` not). It is
  read by `build_human_handler`, the CLI's `--human` choices (plus `auto`), `run_access` (`channels`,
  `_channel_of`, `launch`) and the launch check (`channel_problem`, `/channel`). `channel_of(handler)` names a
  handler by the table (a stand-in by the connector its `stands_in_for` names); `channel_named(recorded)`
  maps `run.start`'s recorded class name (or a name) back. `make_human_channel_check` builds the
  launch-time preflight ping (decision #5): it pings the channel itself (through an edge, the edge's channel;
  row T4, main's ruling 1), so a channel error fails the launch at once, naming it, and the UI never stands
  in for the channel's test; on `ui` alone there is no ping (not applicable; see `make_human_channel_check` below). Every attended handler leaves `resolve_handler` wrapped in
  one `HumanEdge` (an edge is kept as it is; `None` stays `None`).
- **`edge.py`** — the human edge on two front-ends (step 6b row H, user ruling 2026-12-07):
  `HumanEdge(inner, *, monitor=None, run_control=None)` is every attended run's handler. Its call registers
  the question open and waits on the channel's own call (`inner`) and on an answer from the UI at once; the
  first answer wins and the other wait is cancelled (an answer the UI was told was taken wins a tie; a
  channel answer that finished in the same moment is recorded `hitl.answer_dropped {query_id, source,
  text}`). A blank UI answer is refused. A UI answer is echoed to the channel through its `notify`
  ("Answered from the UI: …") in a task beside the answer's delivery (the run control's background
  tasks once bound), so a slow channel delays nothing; a failed echo is recorded `hitl.echo_error`, the
  answer stands. With no inner (`--human ui`) the wait is
  `commands.wait_reply_or_stop`, bounded by `resolve.response_timeout_s()`: a stop returns
  `STOP_SENTINEL`, the window's end raises `TimeoutError`. A channel that fails (an error, not its own
  `TimeoutError`; ruling 7, row T1) leaves the UI answering for the rest of the window, recorded once (row
  T4): `hitl.notice {text, query_id, channel, error}` at level 2, "The <channel> channel failed: <symptom>;
  answer here"; the window's end raises the channel's error, as it would have without the UI. Every other
  attribute is the channel's
  (`attach_commands`, `in_flight_commands`, `start`, `aclose`, …), so the edge offers what its channel
  offers. `HumanResponse.source` is `ui` for a UI answer, else the table's channel name: the connector's
  own (`telegram`, `cli`, `slack`, `whatsapp` each set it), else `resolve.channel_of(inner)` (a stand-in by
  the connector it stands in for), `None` for a handler the table does not hold; never a class name.
  **Told** (ruling 5): only a channel's post tells a person. `channel_notify(handler)` is the `notify` that
  posts (an edge's channel's, `None` for a UI-only edge or the terminal's); every "was the human told" reader
  checks it (`graph.runtime._tell_human_of_fault`, the stop checklist, `Spawner`'s restart alert,
  `guard.channel._notice`), so the edge's `hitl.notice` line alone records the human untold; the seat-to-seat
  mirror calls it directly and writes no `hitl.notice` (the UI shows `channel.message`). **One record per
  fault** (row T4, main's ruling 3): a notice to a channel that posts nothing is its `hitl.notice` line
  alone, no `channel.notice.error` (`SeatRouter._notify_human` records an error only for a connector with no
  `notify` or one that raised); a harness fault's notice on the record (`HarnessFault.noticed`, set by
  `guard.channel.ParentNotice` from `_notice`, the router and `_tell_human_of_fault`; the router also sets `told`
  when its channel posted) is not written again by a later reader; the
  restart alert on such a channel is recorded once (its refusal line `delivered: false, recorded: true`, then
  `recorded: "earlier"`, which a resume reads as alerted, `units.spawn.alerted_notices`).
- **Connectors** (`cli.py`, `slack.py`, `telegram.py`, `whatsapp.py`) — each a `HumanHandler`.
  The Slack/Telegram/Twilio clients are injectable so the send/reply logic is unit-tested without
  those libraries or any network; the real clients are imported lazily inside their `_build_*`
  helpers, so `import auto_research.hitl` never requires `python-telegram-bot`/`twilio`/`slack_bolt`.
- **`attachments.py`** — files on the channel, by receipt ([E11]). `resolve_attachments` turns a
  role's receipt handles into `HumanAttachment`s inside that role's citable view, re-hashing each
  one first, so a connector only ever sees paths the runtime vouched for; `mint_reply_attachments`
  turns the files a connector saved from the human's reply into receipts a role can view; they ground
  nothing (`produced_by="human_reply"` is not evidence under `provenance.store.is_evidence`, R7).
  The callers (the human-bound `message` router, `hitl.router.SeatRouter`, and the run's router at the
  root's report to the human, `graph.router.Router`) own both calls; connectors never
  touch the receipt store.
- **`commands.py`** — the channel-agnostic HITL **slash-command** dispatcher (§12 Stage 3). A
  command-capable connector recognizes a leading-`/` message and calls `dispatch_command(text, ctx)`
  instead of routing it as a reply, so a human drives the run *any time*: `/help` (commands +
  live team/role/model roster), `/status [q]` (the `status_monitor` reporter *investigates* the
  run's ledger through `MonitorToolProvider` and answers — no fallback digest), `/steer <id> <msg>`
  (queue a message for a role's next step — addressed by its **roster id**, the number `/help`
  prints; `/steer all <msg>` is the announcement, below; a role a parent's stop ended is refused, naming who
  stopped it, `CommandContext.stopped_by`, row S5), `/stop` (interrupt the run now — see `graph/DOCS.md`). **Acks (ruling
  D8):** `dispatch_command(text, ctx, *, ack=None)` sends `STOP_ACK` ("/stop received, cleaning
  up…") or `STATUS_ACK` ("/status received, monitor agent investigating…") through the connector's
  `ack` before the work starts; `/stop` then returns an empty reply (its outcome is the landing
  checklist the run posts), `/status` the monitor's answer; `/steer` keeps its one reply with
  buttons. Telegram and Slack run every command (and Telegram every button) in its own task
  (`_spawn`), so `/stop` never queues behind a slow `/status`; `aclose` cancels the ones still
  running; `in_flight_commands()` names the ones still running (for the /stop checklist). A
  `/stop` while the run is already stopping or failing answers so, without a second stop; with no
  run in flight (`RunControl.running` false) it still flags the stop (a reply-wait unblocks) and
  answers that there is nothing to clean up; the ack is bounded (`_ACK_TIMEOUT_S`, 3 s); a `/status` whose monitor fails answers with
  the error. Slack posts acks through `_post` (not `notify`, which would turn on the mirror), so on
  Slack the landing checklist is recorded as skipped. Every outcome is immediate and deterministic: an
  unknown command, an unknown/out-of-range id, a role *name* where an id belongs, or a missing
  message answers with ⚠️ plus the valid options and queues nothing. `CommandContext` carries the run-scoped `run_control`/roster/JSONL/status
  hook, built by `graph.runtime.command_context` and wired by `run_research` via each connector's
  `attach_commands`. **A test sends a control action the production way**: through
  `dispatch_command` with that context (`tests/invariants/drivers.py`: `Run.command("/stop")`), so
  the stop is taken by the run task's own `take_stop` (Phase 3 step 1 C3; CLAUDE.md §3). `wait_reply_or_stop` is the
  shared reply-wait so `/stop` releases a connector awaiting a human reply (returns
  `run_control.STOP_SENTINEL`). **Command-capable connectors are Telegram + Slack** (always
  listening); CLI/WhatsApp have no background listener so commands don't fit cleanly there (§13).
  **One steer path** (row U): `steer_unit(ctx, key, text) -> (reply, accepted)` queues a steer for a unit by
  its instance name (refused, nothing queued: a name the roster lacks, an empty text, a unit a parent's stop
  ended); `/steer <id>` resolves the roster id and calls it, and the
  run's UI socket calls it by name through `steer_command(ctx, to, text, *, source)`, which records the
  same `hitl.command` / `hitl.command.reply` lines `dispatch_command` does. `dispatch_command(…, source=None)`
  records `source` on every `hitl.command` line (the socket passes `"ui"`; the connectors leave it None)
  and `to` (the instance the id names, `all`, or the target as typed) on a `/steer`; its reply is a
  `CommandReply` whose `accepted` says whether the command took effect.
  **The announcement** (user ruling 2026-12-17): only an explicit reply answers a question (a Telegram
  reply-to; in the UI the asker's panel) and a steer typed in an agent's panel stays that agent's; anything
  else the human says (the UI's dock box, a plain Telegram message, `/steer all <text>`) is one announcement
  through `announce_command(ctx, text, *, source=None) -> CommandReply`. Recipients: the roster's units a
  parent's stop did not end, then the run's overseer (`CommandContext.overseer`, `() -> instance | None`,
  wired by `graph.runtime.command_context` from the spawn registry), in order, each once; never a coding
  link's coder or co-lead (the roster holds neither). One id (`uuid4().hex[:12]`); per recipient
  `run_control.add_steer(key, text, kind="announcement", msg_id="announce/<id>/<key>")`
  (`commands.ANNOUNCE_PREFIX`), delivered and woken like a steer (`run_control.ANNOUNCEMENT` is in
  `WAKING_KINDS`), the agent reading `[Announcement from the human to the whole team] <text>`. Recorded
  `hitl.command {command: "announce", text, source, announcement, to}` before the puts, then
  `hitl.command.reply {command: "announce", reply, accepted, to}`, whose `to` and reply name only the units
  put (each put reads the stop again, so a unit a parent stopped while the first line was written is left
  out); refused, putting nothing: an empty text, or no live recipient ("Every role was stopped by its parent"). `/steer all` delegates to it (its lines are the
  announcement's, `source` as `dispatch_command` got it); the run's counters read an accepted one as one
  human → unit message.
- **`ui.py`** — the run's UI socket (step 6b, master plan contract A; row U): `RunSocket(run_id, *, monitor,
  edge=None)`, HTTP over a Unix socket at `<ledger_dir>/ui.sock` (`run_access.socket_path`): a starlette app
  served by a `uvicorn.Server` subclass whose `capture_signals` installs nothing (the run's own SIGINT and
  SIGTERM handlers stay), as a task of the run's own loop, lifespan off, no access log, no logging configuration
  (`log_config=None`; uvicorn's own loggers set to `warning`, process-wide, as the escalation server's). `start()` removes a stale file (the run holds its lock, so nothing else serves it), binds the socket
  itself through its folder's descriptor (`/proc/self/fd/<n>/ui.sock`, row L: a Unix socket address holds 107
  bytes, a record folder may lie deeper; a client of a deep path connects the same way) and makes it 0600 before it listens (uvicorn's own `uds` bind chmods it 0o666), then returns once
  it serves (a second `start` on one object is refused); `aclose()` asks the server to exit, waits at most
  `ui_socket_close_timeout_s` (5 s; `env.RuntimeTimeouts.ui_socket_close_s`), then cancels the request tasks
  still running and the server (uvicorn cuts them only on its own graceful timeout), and removes the file only
  if it is the one this object bound (device and inode), so a refused second launch's close leaves a live
  run's socket; idempotent, and it removes the file even when cancelled.
  Endpoints, each `POST`, each reply `{ok, text}`: `/steer {to, text}` → `steer_command`; `/announce {text}` →
  `announce_command(ctx, text, source="ui")` (the dock box: the human's word to the whole team), an accepted one
  echoed "Announced to the team from the UI: <text>" to the run's channel where it posts (`edge.channel_notify`),
  in a task the run control holds (`register_background`, so a stop cancels it), a failed echo recorded
  `hitl.echo_error` with the announcement standing; `/status
  {question}` and `/stop {}` → `dispatch_command` without an ack (the reply is the monitor's answer, the
  stop's acknowledgement); `/answer {query_id, text}` → `edge.answer(query_id, text, source="ui") ->
  (accepted, reason)` (row H's human edge), one `hitl.answer {query_id, accepted, source: "ui", reason?}`
  line per call (`reason` only when refused). 200 when the call took effect; 409 when refused (a command
  before `attach_commands`, "the run is starting"; a refused command, production's reply; an answer with no
  edge, "the run is unattended", or an edge without `answer`; the edge's refusal); 422 `{ok: false, text}`
  for a malformed body (bad JSON, a missing, mistyped or unknown field; an empty body reads as `{}`); 500
  `{ok: false, text}` naming a fault of ours (the dispatch or the edge raising; the `hitl.answer` line still
  written); 404 for another path.
  `RunControl` itself lives in the leaf module `auto_research.run_control` (imported by agents,
  graph, and hitl without cycles); the agents' `_react` loop reads it (steer injection + stop-break)
  and the router and every unit's turn honor `/stop`.

This package stays independent of `auto_research.graph` (it reads `orchestration.yaml`
directly) so the preflight can import it without pulling the graph/LLM stack.

## Interfaces / Contracts

- `HumanHandler = Callable[[HumanQuery], HumanResponse | str | Awaitable[...]]` — the
  injectable interface (`run_research(..., human_handler=fn)`).
- `async resolve_human(handler, query) -> HumanResponse` — call + normalize; raises
  `HumanInputRequired` when `handler is None`.
- `resolve_handler(human_handler, human_channel) -> HumanHandler | None` — the CLI-vs-library
  decision; explicit handler/channel override the `isatty` auto-detect.
- `build_human_handler(name, **cfg) -> HumanHandler | None` — a name of `CHANNELS` (its class built with
  `cfg`, one per run; `ui`: a `HumanEdge` with no channel);
  raises `ValueError` on an unknown name and a clear `RuntimeError` when a selected
  connector's env keys are missing.
- `make_human_channel_check(handler, *, timeout_s=None) -> Callable[[], Awaitable[None]]` —
  the preflight ping: passes only when the channel returns a non-empty reply within the
  timeout; raises otherwise, at once on a channel error, naming it (an edge's channel is pinged itself, row
  T4). The connector's `start()` (when it has one) runs before the timeout
  starts, so the window measures only the human's reply; a failing start raises "did not start".
  Registered by `auto_research.preflight` only when a handler is resolved.
  **The ping proves the remote channel; the UI may see it but never answers it** (the user's ruling,
  2026-12-08, row LV6b-P of ui_e2e). With a channel (Telegram, Slack, the terminal): the channel is pinged as
  before, and on the edge's bound monitor the ping is written as a seat's question is
  (`router.question_line`: `channel.message` to `human` from `router.PREFLIGHT`, its `query_id`; after the
  ask, as the router does) and closed by a `QUERY_CLOSED` line (`router.reply_line`: `channel.reply` with
  the channel's `source`; `channel.reply.timeout` at the window; `channel.reply.error` on a channel fault or a
  cancelled launch; each shielded); a ping a killed launch of the run left open (SIGKILL, or SIGTERM: no
  handler is installed before the preflight) is closed `channel.reply.unanswered` in one place:
  `resolve.close_killed_pings(monitor)`, called by `graph.runtime` at the start of every launch and resume,
  whatever the channel (a channel, `ui` alone, headless), before the preflight (main's ruling on review 2 #2,
  row LV6b-P2), so no page holds a question for ever (`SeatRouter.tell_unanswered` skips a `PREFLIGHT`
  question: the resume's rows predate that close; review 2 #1).
  While the ping is in flight the edge refuses a UI answer for it (`HumanEdge.pinging`; 409, "the launch
  ping is answered on <channel> only"), and the page shows it read-only. On `ui` alone there is no remote
  channel to prove: nothing is put to the edge or the ledger, and the check returns its note "not applicable:
  …" (`preflight.human_channel`'s `data.note`). The check is not sent once an earlier check failed
  (`not_run_after_failure = "not sent"`, main's ruling #9: its line reads "not sent: an earlier check failed
  (<names>)"). Accepted residuals (main's rulings): an edge whose run control is already stopped answers a
  ping with the stop text, which passes the check (one edge reused across `run_research` calls only); an
  answer the channel gives at the window's last instant is followed by `channel.reply.timeout` and a refused
  launch.
- `cli.TerminalHandler` — the attended terminal's handler, `await handler(query) -> HumanResponse` (source
  `cli`), and `attach_commands(ctx)` (the run's command context); the channel table's entry, built per run, so a run's
  command context never outlives it. It renders the query's Markdown `message` to stderr with `rich` (`cli._render`: a titled
  rule + `rich.markdown.Markdown`; degrades to plain text on a non-tty), then reads the answer through
  prompt_toolkit's prompt (`PromptSession.prompt_async`, input from the current app session, output on stderr
  beside the question, so a redirected stdout stays the run's) on the run's event loop. **One question at a
  time** (main's ruling 2026-12-17): the questions open at once wait for the terminal's turn (`_turn()`, an
  `asyncio.Lock` per event loop, made lazily in the running loop, first come first served), then each is shown
  and the line entered answers it. Each waits at most `response_timeout_s()` from when it is shown, then raises
  `TimeoutError`. **A typed line answers only the question shown when its typing began** (user ruling
  2026-12-17): when the shown question closes (answered from the UI: the edge cancels the terminal's call; or
  timed out) with the prompt's buffer empty, the prompt ends and the next question is shown at once; with
  typing begun, the prompt stays, and the line, once entered, answers no question: it goes to the closed
  question's asker as a steer (`hitl.commands.steer_command(ctx, asker, text, source="cli")`, as a Telegram
  reply-to a closed question), the run's reply printed to stderr; before the run attached its commands it is
  refused with a notice ("That line reached nobody: …"); only then is the next question shown. The held
  line waits at most `response_timeout_s()` from its question's close: not entered by then, its prompt ends,
  the terminal says "That line was not sent: …", and the next question is shown (main's ruling on the module
  review), so a half-typed line never holds the terminal for ever. `aclose()` (the run's close,
  `graph.runtime._close_connector`) ends every held line the same way ("That line was not sent: the run
  ended."). A failed pass-on is logged. The prompt runs with `handle_sigint=False` and `set_exception_handler=False`, so the
  run's own SIGINT handler and loop exception handler stay installed, and binds Ctrl-C (a keystroke in the
  prompt's raw mode) to raising SIGINT, so it interrupts the run as at the terminal otherwise. No thread reads
  the terminal: a prompt nobody answers holds nothing at the process's exit (the bpo-39812 daemon-thread
  reader retired), and a cancelled prompt restores the terminal's mode.
- `SlackHandler(*, app=None, socket_handler=None, channel=None, timeout_s=None)` — Socket
  Mode; posts to `SLACK_HUMAN_CHANNEL`, awaits a threaded reply via a Future resolved by
  `on_message`. The query's Markdown `message` is rendered as one or more `markdown` blocks
  (`_blocks`); `_chunk` splits a body over the 12000-char block limit at paragraph/line
  boundaries (the per-message ceiling is 50 blocks), and the notification `text` carries
  `query.headline`. `start()`/`aclose()` manage the socket. `start()` also installs
  `_SocketRotationDowngradeFilter` on the `slack_sdk.socket_mode.aiohttp` logger, demoting the
  benign websocket-rotation ERROR ("Cannot write to closing transport") to WARNING while leaving
  genuine errors untouched. `timeout_s` defaults to the shared `response_timeout_s()` when unset.
  Built per spec; **not live-tested**.
- `TelegramHandler(*, app=None, token=None, chat_id=None, timeout_s=None)` — **the recommended
  reliable channel** (CLAUDE.md §12/[E4]): long polling (`getUpdates`) — **outbound-only**, no public
  URL, and Telegram retains updates ≤24h so a reconnect is lossless. Its own app comes from
  `_build_telegram_app`, whose bot waits up to `_READ_TIMEOUT_S` (30 s) for a Bot API answer —
  python-telegram-bot's `read_timeout`, default 5 s, which failed a launch ping the API answered in
  26.6 s (D2); long polling keeps its own `get_updates_read_timeout`. Posts to `TELEGRAM_CHAT_ID`
  (auth: `TELEGRAM_BOT_TOKEN` from BotFather) and awaits a reply via a Future resolved by `on_message`.
  **Multi-question ready:** `_pending` maps every posted `message_id → Future`, so a Telegram
  **reply-to** (`reply_to_message.message_id`) routes to the right pending query even with several open
  (future parallel analysts). **Only an explicit reply answers** (user ruling 2026-12-17): `_route` returns the
  open question a reply-to names (any chunk of it), else nothing; any other text is passed on (`_pass_on`, in
  a task of its own kept in `_tasks`, which `aclose` cancels and whose failure is logged, `_pass_on_done`), its
  outcome posted: **a reply-to a closed question** (answered, from the UI too, or timed out; main's ruling
  (b) 2026-12-17) goes to the agent that asked it as a steer, `commands.steer_command(ctx, asker, text,
  source="telegram")`, recorded as a UI steer is, its refusal posted as is (an asker off the roster: the coder,
  the launch ping; one a parent stopped); `__call__`'s close maps each of the question's message ids, every
  chunk and file message, to `HumanQuery.asked_by` (`_closed`, last 200); anything else (a plain message, a
  reply to a message that is no question) is the human's announcement to the whole team,
  `commands.announce_command(ctx, text, source="telegram")`; an edit to a message passed on (`_passed_on`,
  last 200 ids) gets "Edits are not passed on; send a new message."; before the run
  wired its command context the human is told the message reached nobody: with a question open (the launch
  ping is asked then), that a reply to the question answers it (long-press it, then Reply); else to send it
  again shortly. **Sending** (`_send_md`):
  the query (`_query_markdown`: header, body, hint) goes as a Bot API 10.1 **rich message**
  (`_send_rich` → `bot.do_api_request("sendRichMessage", rich_message={"markdown": …})`, since
  python-telegram-bot 22.8 does not wrap it), which renders headings, GFM tables, `$…$`/`$$…$$` math and
  `<details>` natively; parts are ≤30000 chars / ≤400 block lines (`_RICH_CHUNK`, `_RICH_MAX_LINES`; `_block_lines`
  counts a fenced block once) under
  the 32768-char / 500-block limits. A `BadRequest` falls back to HTML for that part; a missing method
  (`AttributeError`/`EndPointNotFound`) sets `_rich=False` for the handler's life;
  `orchestration.yaml: telegram_rich_messages` (default `true`) turns the rich path off. **HTML
  fallback** (`_html_chunks`): `_chunk_md(text, size, *, max_lines=None)` packs `_md_blocks` (a fence,
  or a run of non-blank lines, with each heading glued to the block after it) so a cut never orphans a
  heading or splits a fence/table; an oversize block is split by lines with the fence re-opened
  (a split table repeats its header + separator rows in every part); each
  chunk is measured after `_md_to_html` and re-split if it exceeds 4096. `_md_to_html` renders the HTML
  subset (bold/italic, code, links, headings→bold, bullets→`•`), turns a GFM table into an aligned
  `<pre>` (≤60 chars wide) or a bullet list (`_table_to_md`), and groups quoted lines into one
  `<blockquote>`, `expandable` past 3 lines; `_send` falls back to plain text if Telegram rejects the
  HTML. **Edits** are routed apart (`filters.UpdateType.EDITED_MESSAGE` → `handle_edit`): new-message
  handlers match only `UpdateType.MESSAGE`, so an edited command is never re-run, and an edit to a reply
  already taken as an answer (`_answered`, last 200 ids) gets a notice asking for a new message.
  **Attachments** ([E11]): the query's `attachments` go inside its last rich part — a
  `**Attachments**` section of `![](tg://photo?id=aN "handle — caption")` / `tg://document?id=aN`
  links, `rich_message.media` naming each `attach://aN`, and each file uploaded as its own top-level
  `InputFile` field (python-telegram-bot uploads only top-level files). A PNG/JPEG within `sendPhoto`'s
  limits (10 MB, width + height ≤ 10000, ratio ≤ 20; `_is_photo`) goes as a photo, anything else as a
  document; over 50 MB it is not sent and a note goes both into the message and into
  `HumanResponse.notes` (`_sendable`). When the rich part falls back to HTML (or there are more than
  50 media), the files follow as `send_photo`/`send_document` replies to it (`_send_files`; a rejected
  photo is re-sent as a document), each registered so a reply to any of them answers the question.
  **Inbound**: photos and documents route like text (`_route`: reply-to only; `handle_media`); the caption
  is the answer; files sent as no reply to an open question (`_unrouted_files`): a non-empty caption is
  announced, then a notice says files reach an agent only as a reply to its question and these were not
  passed on (an album once, `_unrouted_albums`); an album (shared `media_group_id`) answers
  once, `_ALBUM_SETTLE_S` after its last item. Files download (`getFile`, ≤ 20 MB) into the query's
  `reply_dir` as `<message_id>_<safe name>` (`_safe_filename`); no `reply_dir`, an oversize file or a
  failed download becomes a note, never an error. The reply hint offers files only when `reply_dir` is set.
  `start()`/`aclose()` manage the `Application` + polling; `timeout_s` defaults to the shared
  `response_timeout_s()`. Live: `tests/test_live_telegram_render.py` (opt-in,
  `--live` with `AUTO_RESEARCH_LIVE_TELEGRAM=1`; `…_REPLY=1` adds a round trip) and the cross-channel
  `tests/test_live_hitl.py`.
- `WhatsAppHandler(*, client=None, from_number=None, to_number=None, timeout_s=None,
  poll_interval_s=5)` — **deprecated** (Twilio bills per message; prefer `slack`/`cli` — emits a
  `DeprecationWarning` on construction, CLAUDE.md §13). Sends the Markdown `message` body raw (no
  per-channel polish). `timeout_s` defaults to the shared `response_timeout_s()` when unset.
  Twilio: sends, then **polls** `messages.list` for the inbound reply
  (no public webhook). Auth is via a Twilio **API key** (`TWILIO_ACCOUNT_SID` +
  `TWILIO_API_KEY_SID` + `TWILIO_API_KEY_SECRET`), not the root Auth Token, so a leaked key is
  revoked on its own. Live-tested via `tests/test_live_whatsapp.py` (opt-in).

The schemas `HumanQuery` (`id`, `kind ∈ {clarify_science, clarify_code, blocked, report}`, Markdown
`message`, `asked_by`, `model`, `attachments`, `reply_dir`, `created_at`; `sender_label`/`headline`
properties), `HumanAttachment`, and `HumanResponse` (`query_id`, `answer`, `attachments`, `notes`, `created_at`) live in `auto_research.schemas` (the
protocol, §7).
- Each chat connector's `ENV_VARS` is its `CHANNELS` entry's `env_vars` (the same tuple), unpacked into the
  constants its constructor reads: `TelegramHandler` (`TOKEN_ENV`, `CHAT_ENV`), `SlackHandler` (`CHANNEL_ENV`,
  `BOT_TOKEN_ENV`, `APP_TOKEN_ENV`), `WhatsAppHandler` (`FROM_ENV`, `TO_ENV`, `ACCOUNT_ENV`, `KEY_SID_ENV`,
  `KEY_SECRET_ENV`); `resolve.channel_problem` asks `env.env_names_set` which are set (this process or
  `.env`), so the list of names is the table's alone. `run_research` loads `.env` (`env.load_env_file`)
  before it builds the handler ([F31]), so a channel configured only there starts.

## Dependencies

- Internal: `auto_research.schemas` (`HumanQuery`/`HumanResponse`); reads
  `config/orchestration.yaml` directly. Imported by `auto_research.preflight` (channel check),
  `auto_research.graph.runtime` (resolve + thread), `auto_research.units.wiring` (`channel_router` builds the `SeatRouter`, `join_channel` puts each unit on it),
  `auto_research.guard.channel` (`Channel.message` → `SeatRouter.send`), `auto_research.sandbox.merge_flow`
  (the coder's `message`). `router.py` imports `auto_research.hitl.attachments` and, lazily,
  `auto_research.schemas`.
- External: `starlette` and `uvicorn` (the run's UI socket, `ui.py`; `httpx` its client in tests and the UI
  server), pinned in `environment.yml`.
- External: `rich` (CLI Markdown rendering) and `prompt_toolkit` (the terminal's line reader) — hard deps, in `environment.yml`. Optional, lazy:
  `python-telegram-bot` (Telegram — the recommended channel), `slack_bolt` (Slack), `twilio`
  (WhatsApp — deprecated).

## Dictionary-level reference

- `HumanHandler` — injectable `(HumanQuery) -> HumanResponse` (sync/async; bare str ok).
- `HumanInputRequired(RuntimeError)` — headless fail-safe.
- `resolve_human(handler, query)` — call + normalize + fail-safe.
- `resolve_handler(human_handler, human_channel)` — precedence resolver / auto-detect.
- `build_human_handler(name, **cfg)` — name→connector factory, by `CHANNELS`.
- `CHANNELS: Mapping[str, ChannelEntry]`, `ChannelEntry(handler, env_vars=(), detached=True)` — the one channel
  table; `channel_target(name)` (the class or function, imported; `None` for `none`); `channel_of(handler) ->
  str | None`; `channel_named(recorded) -> str | None`; `channel_problem(channel) -> str | None` (why a
  detached launch cannot be attended on it: not a table name, `auto` included; not `detached`; its variables
  unset, named, never a value).
- `channel_notify(handler)` (`edge.py`) — the `notify` that posts to a person, or `None` (ruling 5).
- `HumanEdge(inner=None, *, monitor=None, run_control=None)` (`edge.py`) — `__call__(query)`;
  `answer(query_id, text, *, source="ui") -> (accepted, reason)` (reason `""` when taken, else saying the
  question is not open, or the launch ping answered on the channel only); `pinging(query_id, live)` (the
  launch ping in flight, row LV6b-P); `open_ids()`; `notify(text)` (records `hitl.notice {text}`, then the channel's
  `notify`); `bind(*, monitor=None, run_control=None)` (`run_research` gives each once it exists);
  `channel_name` (the channel's class name, as `run.start` recorded it before row H, `ui` for none);
  `inner`. `answer` and `open_ids` run on the run's event loop. `UI = "ui"`.
- `ping_timeout_s()` — preflight ping timeout from `orchestration.yaml`.
- `response_timeout_s()` — the shared mid-run human-response window from `orchestration.yaml`
  (`human_response_timeout_s`, default 3600s/1h); every channel (CLI/Slack/WhatsApp) waits at
  most this long for a reply before raising. Decoupled from the LLM prompt-cache TTL on purpose
  (the default cache is ~5min — far too short to govern a human deadline, and overshooting it
  only costs one cheap cold prefix re-prefill on resume).
- `make_human_channel_check(handler, *, timeout_s=None)` — preflight ping check factory.
- `cli.TerminalHandler` — the attended terminal (contracts above): one question at a
  time (`cli._turn()`), read by prompt_toolkit's prompt, a line typed for a closed question a steer to its asker.
- `SlackHandler` / `TelegramHandler` / `WhatsAppHandler` — connector classes (see contracts above).
- `resolve_attachments(lookup, handles) -> (list[HumanAttachment], list[str])` — resolve handles in
  the sender's `ScopedLookup`; the second list is one model-readable sentence per handle not attached
  (not citable, or bytes no longer matching). A paper/page sends its original file (`source_path`); a
  text receipt is named `<handle>.txt`.
- `mint_reply_attachments(store, *, source, response, parent) -> list[Receipt]` — one receipt per
  saved file (`FIGURE_MIME_TYPES` → `figure`, else `data`; `produced_by="human_reply"`, parent =
  the reply's receipt); fills each attachment's `handle` in place. Missing files are skipped.
- `PREFLIGHT` (`"preflight"`, the launch ping's asker, no unit), `question_line(query, *, attachments=())`,
  `reply_line(query_id, response, *, files=())` — the data of a question's `channel.message` and its
  `channel.reply`, one shape for a seat's and the launch ping's (row LV6b-P).
- `OpenQuery(query_id, asked_by, text, asked_at)`, `open_queries(rows)`, `QUERY_CLOSED`,
  `SeatRouter.tell_unanswered(queries)` — a resumed run's open questions to the human (step 5 R2c).
- `SeatRouter.restart(key)` — a resumed run's start for one seat (step 5 R2h; above).
- `steer_unit(ctx, key, text) -> (str, bool)`, `steer_command(ctx, to, text, *, source=None) -> CommandReply`,
  `CommandReply.accepted` — the one steer path and its recorded form (row U; above).
- `announce_command(ctx, text, *, source=None) -> CommandReply`, `ANNOUNCE_PREFIX` (`"announce/"`),
  `CommandContext.overseer` — the human's announcement to the whole team (above).
- `RunSocket`, `UiSocketError`, `SOURCE` (`"ui"`) — the run's UI socket (`ui.py`, above).
- `TelegramHandler.handle_media(update)` — answer an open question with a photo/document/album.
- `TelegramHandler.notify(text)` — post Markdown as a read-only notice (`disable_notification`, rich
  then HTML); registers no pending question, so a reply to it answers nothing. Called by E12's seat
  router for each seat-to-seat text when `orchestration.yaml: channel_mirror` is on.
- Unrouted Telegram messages — a text, file or album replying to no open question answers nothing:
  its words are passed on (`_pass_on`: to the asker of a closed question its reply-to names, else announced
  to the team), its files are not passed on and the human is told so
  once (`_unrouted_files`; an album once, `_unrouted_albums`). Slack and WhatsApp are not pursued and still
  answer the single open question with a plain reply.

## Changelog
Compacted 2026-11-21 (D1) and 2026-12-02 (by period); detail in git history.
- 2026-06-15 -> 2026-07-31 — the package (Phase 2 step 5): `HumanQuery`/`HumanResponse`,
  `HumanHandler`, `resolve_handler`, CLI/Slack/WhatsApp connectors (WhatsApp/Twilio deprecated), the
  launch ping; Telegram recommended [E4]; `commands.py` (`/help`, `/status`, `/steer`, `/stop`).
  Rulings: `/stop` forceful, buttons replace flags, no status fallback.
- 2026-09-12 -> 2026-09-25 — CLI stdin on a daemon thread (ruling); Telegram rich messages [E8] and
  media both ways [E11] (ruling: Telegram only; Slack dropped by ruling, bolt-python#1529); the quick
  channel `SeatRouter` [E12] (texts mint no receipt; `ask_human` retired; an unmatched plain reply
  gets a notice, rulings).
- 2026-10-06 -> 2026-10-27 — receipted files through `read_receipted` [F26]; ledger fields whole
  (user ruling); `SeatRouter.wake` (ruling D5); a resumed seat's `ReactBudgetExhausted` ends the run
  (ruling D6); acks and one task per command (ruling D8); view is global (user ruling 2026-10-27): a
  text's handles are listed for the recipient, never widen its citable scope.
- 2026-11-04 -> 2026-11-05 — Telegram read timeout (D2); the channel ping starts the connector first
  (D2 ruling); half-started connectors closed (D1b); live tests opt in by marker (user ruling).
- 2026-11-18 -> 2026-11-21 — Phase 3 step 1: `_resume`'s end notice skips a recipient a
  `HarnessFault` already told and adds the parent of one nobody was told of (A2, A3); a seat reaches
  the router through `guard.channel.Channel` (B4); `SeatRouter.deliver_reply` (C3).
- 2026-11-22 → 11-23 — **Phase 3 step 5** (W1, S1, R2c, R2h and their reviews): the run's `SeatRouter` built by
  `units.wiring.channel_router`, each unit joining as it is wired; `_resume` asks the instance's parent pointer first, a
  child's `report` entry waking its parent; a spawned unit's exhausted resumed turn is its failure told to its parent
  (`RunControl.fail` stays for a starting unit's, D6); `open_queries`, `SeatRouter.tell_unanswered` (an open question
  told to its asker at a resume, never re-posted), the answer put before its closing `channel.reply*` line, an unbound
  run control over a ledger refused; `TelegramHandler.start` drops held updates on a resumed run too (ruling
  2026-11-23); `SeatRouter.restart(key)` at a resumed run's start, `_busy` holding a seat stopped in a keyed turn
  until its caller re-issues it.
- 2026-11-24 — Row RC2 review 6: a resumed turn of a filed answer to a job that spends its caps is that job's failure
  (ruling Q1, user 2026-11-24): no D6 run end, the sender told `OUT_OF_TURNS` with the seat's name.
- 2026-11-30 — `/status` leads with the run's counters (`monitor.metrics`, by code from the ledger and receipts,
  computed before the monitor is asked and shown whatever it answers, a failure said in their place); a resumed answer
  turn out of turns tells its asker `units.spawn.out_of_turns`, the spawn option only for an asker holding `spawn`
  (main's ruling F1); `RosterEntry` carries `summary`, `/help` printing it.
- 2026-12-01 — Step 6a rows A, S, D: `wake` resumes a seat for an `alert` (a child's spawn or rebrief refused by
  restart intensity); the human edge is the router's; a child's report reaches its parent's inbox with its placed
  figures (`InboxEntry.figures`, recorded and restored), attached as images where shown; every unit reaches the human
  through the channel.
- 2026-12-03 — Subtree stop row S2: `SeatRouter.stopped_by`; `send` refuses a text from or to a stopped seat; `state` reads it stopped; `wake`, `_resume_waiting` and `restart` pass it by; a resume the stop cancels tells the seats it was resumed for (`_tell_stopped`).
- 2026-12-03 — Subtree stop row S5: `SeatRouter.register_stopped` and `StoppedSeat`: a stopped instance a resumed run never wires keeps its address (directory, state "stopped by <parent>", texts refused naming who stopped it, never restarted or resumed).
- 2026-12-03 — Subtree stop row S5: `CommandContext.stopped_by`; `/steer` refuses a stopped role naming who stopped it, `/steer all` leaves stopped roles out.
- 2026-12-03 — A text to a working seat is a reply owed (`_to_seat` → `RunControl.note_owed`), counted by
  `outstanding` until that seat texts the sender back or either one's turn ends (an answer to an owed text owes
  nothing back), so `wait_for_reply` holds for it (S7 run 1b:
  a helper's waits on a busy worker and lead returned at once); kept in-process only, a resumed run starts with none.
- 2026-12-07 — Row B (module ui_runtime): each connector's environment variables named as class constants
  (`ENV_VARS`), read by the connector and `run_access.channels`.
- 2026-12-07 — Row B2 (module ui_runtime): `run_access.channels` reads each connector's `ENV_VARS` through
  `env.env_names_set` (`.env` included, names only).
- 2026-12-07 — Row U (module ui_runtime): `ui.py`, the run's UI socket (`RunSocket`, contract A); `steer_unit`, the
  one steer path, and `steer_command`; `dispatch_command(source=)` recording `source` and a steer's `to`; its reply a
  `CommandReply` with `accepted`. starlette, uvicorn and httpx pinned in `environment.yml`.
- 2026-12-07 — Row U review (`logs/dev/reviews/ui_runtime_U.md`): the close cuts calls still running (U-1) and
  removes only the file it bound (U-2); a fault answers 500 `{ok, text}`, its `hitl.answer` recorded (U-3); an
  empty body reads as `{}` (U-8).
- 2026-12-07 — Row H (module ui_runtime): `edge.HumanEdge`, the human edge on two front-ends (a channel and
  the UI; first answer wins, a UI answer echoed to the channel, `hitl.notice` lines); `resolve_handler`
  wraps every attended handler in one; `build_human_handler("ui")`; `channel.reply` data gains `source`;
  the Telegram and CLI connectors name theirs (`telegram`, `cli`); the terminal's read shared across
  questions. Review (`logs/dev/reviews/ui_runtime_H.md`): a tie's channel answer recorded, the echo beside
  the delivery, a blank UI answer refused. Residuals: a UI answer carries no files; the CLI's `input()`
  stays waiting after a UI answer (its line goes to the next question); a channel that raises fails the
  question even while the UI could still answer; a channel without `notify` (the CLI) hears no echo.
- 2026-12-07 — Row L (module ui_runtime): `run_research` opens the run's socket on every run before the preflight (its
  commands attached by `wire_seats(commands_to=)`) and closes it before `run.end`; the socket binds through its
  folder's descriptor, so a record folder deeper than a Unix socket address's 107 bytes serves (the path refusal
  retired; awaiting main's ruling). Residual (ruled): a UI answer carries no files; the terminal channel's `input()`
  is left waiting when a UI answer wins. `coder.ask_human` (`sandbox.merge_flow`) records its query's `query_id`,
  so the UI answers a coding agent's question by id.
- 2026-12-07 — Row T1 (module ui_runtime, main's rulings 2, 3, 5, 7, 8): one channel table `resolve.CHANNELS`
  (`ChannelEntry`; `channel_of`, `channel_named`, `channel_problem`, `channel_target`), read by
  `build_human_handler`, the CLI's `--human`, `run_access` and the launch check; each connector's `ENV_VARS` is
  its entry's tuple; a reply's `source` is the table's name (Slack and WhatsApp set theirs; a stand-in named by
  `stands_in_for`); `edge.channel_notify` and the told readers (a `hitl.notice` alone tells nobody; the mirror
  writes none); a failing channel leaves the UI answering (`hitl.channel_error`, the notice); `HumanEdge`'s
  `inner` defaults to `None`; `.env` loaded before the handler is built ([F31]).
- 2026-12-07 — Row T1 review (`logs/dev/reviews/ui_runtime_T1.md`): the launch ping names a failed channel's error
  (`HumanEdge.channel_error`, #1); the failure notice reads "The <channel> channel failed: …" (#12); tests for every
  told reader, the mirror, the window's rest and the ping (#4).
- 2026-12-07 — Row T4 (module ui_runtime, main's rulings 1, 3): the launch ping pings an edge's channel itself
  (a channel error fails it at once, naming it; the UI never stands in), `HumanEdge.channel_error` retired; one
  record per fault: a channel's failure is one `hitl.notice {text, query_id, channel, error}` (level 2;
  `hitl.channel_error` retired), `SeatRouter._notify_human` records no `channel.notice.error` for a notice only
  recorded for the UI and returns whether the notice is on the record, a resume's fault notice is skipped for a
  recipient `HarnessFault.noticed` names, the restart alert on a channel that posts nothing is recorded once.
- 2026-12-07 — Row T4 review: `guard.channel._tell` deleted (tests call `_notice`); the router's resume notice sets `told` when its channel posted.
- 2026-12-08 — Row LV6b-P (module ui_e2e; the user's ruling, refined): the launch ping proves the remote channel: with a channel, pinged there and recorded on the ledger (`question_line`, `reply_line`, `PREFLIGHT`), a UI answer for it refused, a killed launch's ping closed `.unanswered`; on `ui` alone not applicable; not sent after an earlier check failed (main's #9); two accepted residuals.
- 2026-12-08 — Row LV6b-P review 2 (module ui_e2e): `tell_unanswered` skips a launch ping (no unit; the resume's own ping closes it); the not-applicable check is run after a failed check too.
- 2026-12-08 — Row LV6b-P2 (module ui_e2e; main's ruling on review 2 #2): a killed launch's ping is closed in one place, `close_killed_pings`, at the start of every launch and resume before the preflight, whatever the channel (the check no longer closes it).
- 2026-12-08 — Module ui_e2e row LV6b (the live cell): the stale line "a UI-only edge is pinged, the UI answering" corrected to the ruled rule (no ping on `ui` alone); the live cell `tests/test_live_blue_ui.py` drives the launch-ping rules end to end on real models.
- 2026-12-17 — Module announce (user ruling 2026-12-17): `announce_command`, one announcement to every live team unit and the overseer (kind `announcement`, one put each under one id, `hitl.command` `announce`); `/steer all` delegates to it; `CommandContext.overseer`.
- 2026-12-17 — Module announce, Telegram (user ruling 2026-12-17): only a reply-to answers a question (no single-open fallback; `_ambiguous_notice` and `_open_count` retired); any other text is announced to the team, a caption sent without a reply too, with a notice that files go only with a reply; before the run takes messages the human is told the words reached nobody. Slack and WhatsApp keep the plain reply to a single open question.
- 2026-12-17 — Module announce, UI socket: `POST /announce {text}` → `announce_command` (source `ui`), echoed to the run's channel in the background (`hitl.echo_error` when the echo fails).
- 2026-12-17 — Module announce review: each put re-reads a parent's stop, the reply line's `to` naming only the units put; on Telegram a plain message before the run takes messages, with a question open, is told to reply to it; a failed announcement task is logged; an edit to an announced message gets a notice; docstrings say reply-to only.
- 2026-12-17 — Module announce (main's ruling (d)): the terminal shows and answers one question at a time, in the order asked, each window from when it is shown; a UI answer frees it for the next (residual: a line typed for the question just answered from the UI answers the next one).
- 2026-12-17 — Module announce (main's ruling (b)): a Telegram reply-to a closed question (answered, from the UI, or timed out) reaches its asker as a steer through `steer_command`, a refusal posted as is; `_closed` maps each closed question's message ids to its asker; `_announce` became `_pass_on`.
- 2026-12-17 — Module small_defects row 4 (user ruling; main's option 1): a typed line answers only the question shown when its typing began. The terminal reads through prompt_toolkit's cancellable prompt (`cli.TerminalHandler`); a question closed with nothing typed ends the prompt, one closed while typing goes on until Enter and its line reaches the closed question's asker as a steer (`steer_command`, source `cli`; refused "reached nobody" before the run takes commands), then the next question is shown. The shared `input()` read on a daemon thread (`_stdin_read`, `_read_stdin_line`) and the residual are gone; `prompt_toolkit` declared in `environment.yml`.
- 2026-12-17 — Module small_defects review of row 4: the `cli` channel names the class `cli.TerminalHandler`, built per run like every connector (the module-level `cli_stdin_handler` instance is gone): `channel_of` named an instance of it no channel, and its command context outlived its run.
- 2026-12-17 — Module small_defects review (main's rulings): a line held for a closed question waits at most `response_timeout_s()` from the close, then is not sent with a notice and the terminal passes to the next question; `TerminalHandler.aclose()` ends held lines at the run's close.

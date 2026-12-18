# `ui/server` — the agent map's UI server

## Purpose

The HTTP server behind the agent map (CLAUDE.md §9.10 row 6b): it serves the built web bundle and contract C's
API (`tmp_plan_master_6b.md` §5) to one browser on this machine. It **listens** to a run's ledger and **talks**
to a run only through the run's UI socket; it sits outside the runtime, which imports none of it, and it
imports only `auto_research.schemas` and `auto_research.run_access` from the runtime (contract B). Start it with
`python -m ui.server [--port N]` from the repository root; it prints the one URL that signs a browser in.

## Architecture

```
 browser ──HTTP/SSE──► uvicorn 127.0.0.1:<port>
                         │ PolicyHeaders       every response: the app's policy (a report file its own),
                         │                     nosniff, no referrer
                         │ TrustedHostMiddleware   Host ∉ {127.0.0.1, localhost} → 400 (DNS rebinding)
                         │ OriginCheck         a write (not GET/HEAD/OPTIONS) without our Origin → 403
                         │ SessionMiddleware   the itsdangerous-signed cookie, key fresh per start
                         │ SignedIn            no signed session → 401 (but /auth)
                         ▼
                       routes: /auth · stream (events) · talk (answer, steer, announce, status, stop) · runs and design
                         │ no route matched
                         ▼
                       _Bundle: /api/... → 404 JSON; a write → 404; a read → the file under dist,
                                else dist/index.html (the web's own routes); no index.html → 503
```

- **Layout** (module plan `tmp_plan_module_ui_server.md`): `__init__.py` re-exports `create_app`;
  `__main__.py` the entry; `app.py` the app; `security.py` the walls; `models.py` contract C's shapes (the
  coordinator's); `fold.py` ledger rows → view updates (S1); `stream.py` the SSE stream (S2); `talk.py` the
  run's socket (S3); `routes.py` runs, sessions, reports, design, launch, resume (S4); `openapi.json` the
  app's committed OpenAPI, the web's TypeScript source.
- **Sign-in:** `python -m ui.server` mints a token per start and prints `http://127.0.0.1:<port>/auth?token=…`;
  `GET /auth` compares in constant time and, on a match, sets the signed session and redirects (303) to `/`, so
  the token leaves the address bar at once. The cookie holds signed state, never the token; its key is fresh at
  each start (ruling 11), so a restart signs every browser out. The cookie is named per port (`ar_ui_<port>`):
  cookies are not scoped by port, so two servers on one host keep their own.
- **Walls, wheel first (CLAUDE.md §1):** Host and cookie are Starlette's (`TrustedHostMiddleware`,
  `SessionMiddleware`), the bundle lookup is `StaticFiles.get_response` (which keeps a path inside `dist`); the
  Origin check and the policy headers are ours (rulings 5, 6; round 2's 1, 2b). `SameSite=Strict` and `HttpOnly` keep the cookie
  from cross-site requests and scripts; the Origin check refuses a write another page sends; the Host check
  refuses a page reaching us under its own name. No websocket is served (the handshake is refused, 403).
  The cookie carries no age (`max_age=None`, a browser-session cookie): itsdangerous reads a signature's age
  from the clock, which steps back on this machine, and the fresh key already bounds it to one start. An empty
  token signs nobody in. uvicorn runs with `proxy_headers=False` (no client names its own address).
- **Policy headers** (main's round-2 rulings 1, 2b): every response says `X-Content-Type-Options: nosniff`,
  so a browser runs no agent bytes as script unless they are served as one (the app's `script-src 'self'`
  admits any same-origin URL), and `Referrer-Policy: no-referrer`. A report file (`report.html` and its
  figures) gets its own policy, with no sandbox: a sandbox gives the page an opaque origin, so the
  session cookie would not reach the report's own figure links; its inline script runs, cannot fetch
  (`connect-src 'none'`) or submit (`form-action 'none'`) itself, and it loads images only from this
  server. Without a sandbox it shares the app's origin, so a framed report's script would reach its
  parent's `fetch`, which passes every wall (review S0b1c F1, probed in Chromium): a report is never framed
  (`frame-ancestors 'none'`, main's round-3 ruling 1), and the web opens it in a tab of its own (`noopener`).
  Whether a report reads right under it is checked in a real browser (row E). Residual (review S1d0c F3):
  unframed, a report's script can still open the app in a new window (`window.open('/')`, a click being a
  user gesture) and use its `fetch`; only pinning `script-src` to the hash of the renderer's script closes
  that. Its only script today is the renderer's constant one, every written text escaped.
- **Residuals:** the sign-in token stays reusable while the server runs (main's round-2 ruling 3), and
  uvicorn's access log prints it with every sign-in (`GET /auth?token=… 303`), on the same terminal as the
  printed URL; it dies at restart. The token URL stays in the browser's history.
- **Bundle behind the routes:** the bundle is the router's `default` (what runs when no route matched), so a
  later row's router is included anywhere in `create_app` and a method mismatch on a real route stays a 405.
- **OpenAPI:** the routes `/docs`, `/redoc` and `/openapi.json` are off; `app.openapi()` still builds the
  document, which documents every 422 as `Problems` and holds in its components `StreamEvent` (an SSE body no
  response model states) and the runtime's `ResearchRequest` (the check and launch bodies take `request` and
  `topology` as mappings, so the runtime's check answers at its JSON-pointer paths). The design routes declare
  the runtime's own models (`auto_research.schemas`: `Topology`, `UnitDefinition` through `Templates`), so
  every shape the web reads is a named component; the web's types are generated from this file alone. `python -m ui.server --openapi` writes it (sorted keys, indent 2);
  `tests/test_ui_server_boundary.py` fails while the committed copy differs.

## Interfaces / Contracts

- `create_app(*, token: str, port: int, dist: Path) -> FastAPI` (`ui.server.create_app`).
- `GET /auth?token=<token>` → 303 `/` with the session cookie; any other token → 401 `{"reason"}`.
- Every other path without the signed session → 401 `{"reason"}`; a Host outside the allow-list → 400; a write
  whose `Origin` is not `http://127.0.0.1:<port>` or `http://localhost:<port>` → 403 `{"reason"}`.
- Every response carries `Content-Security-Policy`: `security.APP_CSP`, or `security.REPORT_CSP` for
  `/api/runs/<id>/reports/...` (`security.csp_for(path)`), and `security.FIXED_HEADERS`
  (`X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`), refusals and an unhandled fault's 500
  included.
- A request refused for what it holds → 422 `Problems`: each `path` a JSON pointer into the body (`""` for a
  body that is not JSON), `/query/<name>` or `/path/<name>` for a parameter.
- Unknown `/api/...` path or a write no route takes → 404 `{"reason"}`; a read elsewhere → the bundle's file or
  `index.html` (`Cache-Control: no-cache`; a missing `/assets/...` file is a 404); no `dist/index.html` → 503 `{"reason": "the web bundle is not built (build ui/web)"}`.
- `python -m ui.server [--port N]` (default 8765): prints `sign in: http://127.0.0.1:<port>/auth?token=<token>`,
  serves on 127.0.0.1 only; no host flag. `python -m ui.server --openapi` writes `ui/server/openapi.json`.

**The run view** (`fold.py`, row S1): the UI's only ledger logic: a run's `monitor.jsonl` rows (dicts as
`monitor.events.read_rows` yields them) in, contract C updates (`StreamEvent`) out; a live run read in batches
and a replay of the whole ledger fold to the same view. It imports nothing from the runtime; the event names
and keys it reads are module constants.
- `RunView(*, segments: Callable[[str], list[Segment]], alive: bool = True)`: `segments` is production's
  text-to-segments (`run_access.segments`), called once per written text; a runtime notice is plain text.
- `.apply(rows) -> list[StreamEvent]`: one batch; the updates in sequence order, each stamped with the row it
  changed on, then one `activity {instance, seq}` per unit that wrote in the batch (its last row). A row at
  or below `.seq` is skipped (a ledger recreated under one run id needs a new view).
- `.set_alive(alive)`: process liveness; with no end (below), not alive reads `died`; stamped at `.seq`.
  When whether the run runs or reads dead changes (here or by a row: a `run.end`, or any row after one), the
  run, every unit (`can_steer`, `status`) and every question and report held open (`open`) are re-sent.
- `.snapshot()`: the run, every unit (parents first, siblings in opening order), every conversation entry in
  ledger order. The stream sends it first, then each `set_alive`'s updates (stamped at `.seq`, so a
  reconnect by `Last-Event-ID` that skips rows up to it would miss them: review S0b1c F2; main's round-3
  ruling: a reconnect re-sends the whole view, row S2b).
- `.seq`: the last row applied (0 before any).
- Units: opened by `unit.spawn` (or a `spawn.failed` naming a `definition` for one never opened); kind
  `overseer` (a top node), `colead` (under its holder) or `unit`. Status `not_started` -> `unit.turn.start`
  `working` -> `unit.turn.end` `filed` | `failed`; `waiting` inside a `wait_for_reply` call, and for the root
  from `run.human.sent` to the human's reply, done, timeout or unattended line. A parent's `unit.stop`:
  `stopped`, `stopped_by` that parent, final. `unit.end` "the run was stopped" over a status not filed,
  failed or stopped: `stopped`; "the run failed" over working or waiting: `failed`; "the run ended" or "the
  run's setup failed" over working or waiting: `stopped`, `stopped_by` None (a cancelled turn writes no turn
  end; main's round-2 ruling 4); a resume's `unit.spawn` restores the status these replaced (a continuing
  turn writes no turn line). While the run reads dead (no end, its process gone: a kill writes no
  `unit.end`), a unit working or waiting reads `stopped`, `stopped_by` None, and reads as its rows left it
  once the process lives again (a resume; main's round-3 ruling 3); a parent's stop stays final. Spend: `cost.call`
  `total_cost_usd` by `data.instance`. `can_steer`: the run runs, kind `unit`, not stopped. `steers` (row H5 of
  ui_harness, `UnitSteer`): what the human sent the unit, in the order first put, from its inbox lines
  (`_steer_row`, keyed by the line's `to`): an `inbox.put` with `from` human and `kind` steer or announcement
  (`HUMAN_PUTS`; module announce: the unit's copy of an announcement to the team) opens one `queued`, its `kind` kept
  (`sent_at` its `created_at`; a later put of the same `msg_id`, a `requeued` one, queues it again, `turn` and
  `state_at` cleared); `inbox.shown` naming its id makes it `delivered` (`turn`, `state_at`); `inbox.cleared`
  naming it `not_delivered` (`reason`, `state_at`). A report, a peer's message, a human reply and a notice reach
  the same inbox and are not kept. `since` (row SV of
  ui_attention): the `created_at` of the row at which the status the rows give last changed; a status liveness
  alone changes (`set_alive`: a working unit of a run reading dead shows `stopped`) keeps that row's time, so
  liveness changes no `since` (a run with an end reads the same alive or not). What model a unit runs (row M1 of
  ui_launch_nav): `provider` is its latest `cost.call` (by `data.instance`) whose `data.role` is not `coder`
  (the pipeline books its coder's calls under the holder's instance with role `coder`: they belong to the link,
  not to the holder; the spend still counts in `cost_usd`); `model_id` its latest `unit.turn.start`
  `data.model` (by actor), else its latest such `cost.call`'s `model`; `runtime` (its harness) its latest `session.open`
  `data.runtime`, `unit.turn.start` `data.runtime` (by actor) or `unit.spawn` `data.runtime` (row H2 of ui_harness: a
  spawn, also a resume's reopen, names it before any turn): None where none names it, never inferred.
  `model` stays the member its spawn recorded.
- Run (row S1b, main's round-2 ruling 8): its state is `run_access.run_summary`'s, read from the rows alone.
  The run has an **end** when the last row read is a `run.end` (`monitor.events.RUN_END`, the line a run's
  process writes last): its state is then the last `run.end` whose `status` is not `refused` (`finished`,
  `stopped`, `failed`; a missing status reads `failed`, as in `run_summary`; an unknown one, which production
  never writes and `run_summary` cannot read, reads `failed` too), or, when every end was refused, `failed`
  before any `run.start` (a launch refused before it ran) and no end after one. With no end the run reads
  `running` while its process lives, else `died`: any row after a `run.end` (a resume's, `run.resume` among
  them, or a refused attempt's own rows before its `refused` end) reads running again, and a process killed
  before its `run.end` reads `died`. `run.finish`, `run.error` and `run.interrupted` decide nothing. One
  difference from `run_summary`, by design: a ledger whose last row is a `run.end` reads as its ends say
  whenever a process holds the lock (the one that wrote it, before its exit, the CLI's lock spanning
  `asyncio.run`'s shutdown; or a resume that has not yet written its first row), where `run_summary` reads
  `running`; no UI socket serves in any of these windows, so nothing could be steered. Residuals (review
  `logs/dev/reviews/ui_server_S1b.md`): the fold reads rows in sequence order and `run_summary` in file
  order, so a ledger whose numbering does not increase in file order can read differently (production's
  monitor numbers every line under one lock, F1); a refused resume reads `running` for the moment between
  its `run.resume.refused` and its `run.end refused`, as `run_summary` does (F7); a line written after
  `run.end` would read the run `died` in both readers (row L's contract: `run.end` is the last line, F8).
  Spend: the last row's `cost_usd_total`.
- Launch (row L2 of ui_launch_nav): the rows before the run's first `run.start` fold into one `launch` entity
  (`LaunchUpdate {state, checks: [LaunchCheck {name, result, note}], passed, total, error}`). The first row of any
  kind makes it (`starting`, no check: the store's start comes first); `preflight.<name>`
  (`preflight.Preflight.run_checklist`) adds a check (`ok` True `passed`, with a `warning` `warning` (its note the
  warning), False `failed` (its note the `error`), None `not_run` (its `note`)) and state `checking`;
  `preflight.summary` sets `passed` and `total`; a `run.end` `refused` or `failed` sets `refused` and its `error`;
  any row after a refused end (a launch again under the id) starts a fresh list; `run.start` sends `started`
  once. Each change is sent; the snapshot (after the run, before the units) holds the launch only while the run
  has not started, and rows after the first `run.start` (a resume's checks) send none.
- Links (row K1 of ui_launch_nav): `pipeline.link.open` (actor the holder; `group`, `brief_id`, `toolkit`, `coder`)
  opens a `link` entity, id `<group>#<brief_id>`; every later line of the session carries the same `group` and
  `brief_id` (the session's tagging monitor; checked on the freeze suite's chain ledger: `gate.result`,
  `review.result` and `commit` all carry `group`, `brief_id` and `link`, so two parallel links of a holder stay
  apart) and says what changed. Its `number` is the count of the holder's `pipeline.link.open` lines up to its own,
  run-wide (production's co-lead numbering, `Chain._open_colead`; pinned by a test calling it), so it is unique per
  holder across the holder's turns and is the one the person sees; the `link` its coder lines carry restarts in each
  turn (`coder.session_start` gives it, `tag` in the fold: the key of the link's spend). Its `colead` is
  `colead_of(holder, number)` (`units.colead.colead_instance`'s format, copied, pinned by a test), set at the open,
  and that co-lead unit's `UnitUpdate.link` names the link (`parent` stays its holder). `call` and `brief_index`
  (row W7): the holder writes `pipeline.chain.filing {call, first}` before each `author_chain` call runs; the link
  opened by the holder's group named after that call (the segment `merge_queue.link_name` makes of its id, `.<k>`
  for the k-th group of the call: `fold._segment`, pinned) takes its `call` and the index of its brief in the
  call's `links` (the `spec<n>` number less `first`); None when no filing names the group. `last_seq`: the sequence
  of the link's latest `coder.text`, `coder.tool_use` or `coder.tool_result` line (each such line sends the link, so
  the web refetches the activity exactly then). Status: `coding` at open, a new session
  (a resume's restore) and a rejection; `checking` from `coder.ci.start` (back to `coding` at `coder.ci.result`) and
  `gate.start`; `reviewing` once the gate passed or the co-lead approved; `committed` at `commit` (its `commit_sha`),
  or at a `link_record` or a `link.reopen` that adopts one; `stopped` for the groups a `pipeline.chain.stopped`
  names (or a `link_record` `stopped`); `failed` at `coder.start_failed` (the coding program never started);
  `closed` at any other `analyst.tool.link_record` (ended with no commit). An ended link changes only through a new
  session or a reopen. A restart's gate on the tree of a link that waited in the merge queue
  (`Chain._land_again`, written after `run.resume` and before the link's own `pipeline.link.reopen` line) is the
  approved submission's gate again: while a link is restoring (after a `run.resume`, until its `link.reopen`) a
  `gate.start` or `gate.result` on a link whose last submission the co-lead approved updates that submission and
  opens none; after the reopen line a gate is the driven coder's next submission. A submission is opened by
  `gate.start` or `gate.result`: `gate` `passed`/`rejected` (its
  `failing` the `failing_checks`, else the first line of the reason), `review` `approved`/`rejected` (its `issues`)
  on the latest submission the gate passed; the pipeline writes nothing for a `submit_for_review` met by a closed
  link, so a cap of one gives one submission. `unjudged` (small_defects row 1): why a submission that still waits
  for a verdict (its gate's, or the co-lead's after a gate that passed) will never get one, set on the link's last
  submission when the link ends: the `reason` of an uncommitted `analyst.tool.link_record` (else `the link ended
  (status <status>), no reason recorded`), `stopped by <by>` from `pipeline.chain.stopped`; and `the review ended without a verdict` when a gate opens the next submission while the
  last one passed with no review. A decided submission (a gate rejection, a co-lead verdict) never gets one; a
  gate the stop cut runs again on the same submission (the stop does not charge it), which clears its reason, as
  does a verdict that lands on it. `cost_usd`: the sum of `cost.call` with role `coder` whose `group`
  and `link` (the turn's own, above) match (row R2 of ui_launch_nav books them so; None while no booked call names the link). The snapshot
  sends links after the units, in the order they opened.
- Stop (row S1 of ui_launch_nav, user report 7): one `stop` entity per run, `StopUpdate {state requested|stopping|
  stopped|ended|cleared, steps [StopStep {kind requested|accepted|unit_ended|link_closed|notice|ended, at, text,
  unit, source}]}`, `at` the row's `created_at`. A `hitl.command` stop opens it (`requested`, `source`); the
  `hitl.command.reply` for stop answers it (step `accepted`, its `text` the reply, state `stopping`: production
  accepts every /stop, one sent to a run already stopping or ending on a failure is answered "already stopping" or
  "already ending" as accepted, so the fold has no refused state); while it is `requested` or `stopping`, every `unit.end`
  (`unit_ended`, its `instance` and `reason`, in ledger order), `pipeline.chain.stopped` (`link_closed`, its
  `holder`, the line's summary) and `hitl.notice` (`notice`, its text, the landing checklist) adds a step; a
  `run.end` ends it, step `ended` (its `text` the end's `error`): state `stopped` for status `stopped`, `ended` for
  any other status the stop met (a failure the run was already ending on, a finish); an end a resume attempt
  refused (`refused`) closes nothing. A /stop sent while one is closing adds nothing (the run answers it already
  stopping); one after the stop ended starts a new entity. `run.resume` clears it: the snapshot holds
  no stop and the stream sends one last `stop` update with state `cleared` and no steps (a state outside the
  closed set a snapshot holds). The run's own state is untouched: `RunUpdate.state` reads `running` until the
  run's `run.end`. The snapshot sends the stop after the links.
- Conversation: `channel.message` to `human` -> `question`, closed (re-sent) by `channel.reply*` or an
  `inbox.put` of `answer/<id>`; `channel.reply` -> `reply` (sender `human`, its `source`); the reply's
  timeout, error and unanswered lines -> `notice`; `run.report` -> `report` (closed, no text); `run.human.sent`
  gives that version's report its message and query id, open (a new entry when no `run.report` came first);
  `run.human.reply`, `run.human.done` -> `reply`, report closed; `run.human.timeout`, `.unattended` ->
  `notice`, report closed; `hitl.command` -> `notice` (sender `human`, its `source`); `hitl.command.reply` ->
  `notice` (sender `run`); both carry `command` (`status`, `steer`, `announce`, `stop`, `help`; a bare `/` is
  `help`, an unknown command None) and, for a steer, `to`: the command line's `to`, and on the reply (whose line
  names none) the last steer line's. An announcement (`ANNOUNCE`, module announce) is one entry: the human's line
  (`to` None; its recipients are a list, read per unit in `steers`); its accepted reply adds none, the outcome being
  each unit's copy; a refused one (`accepted` false: an empty text, every unit stopped) stands as the run's notice. The run's own lines (row SV) are entries of kind `run` (sender `run`, no text, field
  `run`): the first `run.start` `started` (a resume's own `run.start` adds none), each `run.resume` `resumed`, a
  `run.end` whose status decides the state that status (`finished`, `stopped`, `failed`; one with no or an
  unknown status `failed`; `refused` none). A `run.resume.refused` line is a `notice` (sender `run`) marked `run: refused`,
  its text the line's summary, the run's own words ("Resume refused: why"); the web ends "Resuming…" on the mark. A question or report reads `open` only while the run runs (an end or a dead process
  closes it, a resume reopens it until its own rows close or re-send it; main's round-2 ruling 6): nothing
  awaits a reply otherwise.

**The event stream** (`stream.py`, row S2): `GET /api/runs/{run_id}/events` -> `text/event-stream`
(`sse_starlette.EventSourceResponse`, pings every 15 s); a ledger not yet written is waited for (polled every
`LEDGER_POLL_S` 0.2 s, up to `LEDGER_WAIT_S` 30 s for a run nobody holds, and as long as the run's process
holds its lock (`run_access.is_running`: the store's start may take longer; row L1 of ui_launch_nav; that wait has
no bound of its own: a process that holds the lock and never writes a line keeps the stream open until the client
disconnects, each open stream polling the ledger every `LEDGER_POLL_S`); ended early by
the client's disconnect), then 404
`{"reason": "no run <id>"}`. Each
event: `event` = the update's type, `id` = its `seq`, `data` = the update's data JSON. A connection builds a
`RunView` with liveness read first (`run_access.is_running`), then reads the ledger from byte 0
(`run_access.rows_from`). Without `Last-Event-ID` (or one that is not an integer) it sends `snapshot()`; with
`Last-Event-ID: n` it folds the rows up to `n` silently and sends the rest's updates, then re-sends the run,
every unit and every question and report at the view's `seq` (main's ruling 2: liveness may have changed while
the browser was away; closed entries are included because a run not running shows every entry closed),
dropping the updates the re-send repeats. Then it follows:
`watchfiles.awatch(<ledger folder>, watch_filter=None, rust_timeout=LIVENESS_MS, yield_on_timeout=True,
recursive=False)` wakes it at any change in the folder and at least every `LIVENESS_MS` (2000 ms). At each wake,
in a worker thread: liveness, then the new complete lines, folded and sent, then `set_alive`'s updates (a
process found gone wrote every row it ever will, so its `run.end` is folded before `died` could be read).
Receipts (`run_access.receipts`) load once per batch, after its rows. The client's disconnect and the server's
shutdown set the watcher's stop event, which ends the follower at once. It follows only while the run's process
lives: a process not alive at the start or found gone at a wake is read once more (liveness, then rows), then
gets one `end` (the run's final `RunUpdate`, id `view.seq`) and the stream closes; the client's disconnect or
the server's shutdown sends no `end`. Any exception while reading the view is logged and sent as one `error
{reason}` with `retry: ERROR_RETRY_MS` (600 000 ms) and no `id`, and the stream closes. `end` relies on
ui_runtime row L's lock being held before the ledger's first line.

- Contract C's stream events (`models.StreamEvent`): `run`, `launch`, `unit`, `link`, `stop`, `conversation`, `activity` from the
  fold; `end` (its data the run's final `RunUpdate`) closes the stream of a run that does not run; `error`
  (`StreamError {reason}`, the person's text) closes a stream whose view could not be read; the browser
  closes its `EventSource` on either (main's round-3 rulings, row S2b).
- Residual (main's round-3 ruling 4): the events one row makes share its `seq` as their SSE id, and a
  snapshot's ids follow the row each entity last changed on, not the order sent; a connection dropped inside
  such a group or inside a snapshot resumes after the last id the browser saw and loses the rest of it.
  Near implausible on loopback with the server alive.

**Runs, design, launch** (`routes.py`, row S4): thin routes over `run_access`, blocking ones as `def` routes in
FastAPI's threadpool. Every refusal is `{"reason"}` (`Refused`), but a check's problems (422 `Problems`) and a
duplicate (409 `Duplicate`).
- `GET /api/runs` -> `list[RunListItem]` (row SV): each `RunSummary` and `waiting`, the questions and reports
  awaiting the human (`run_access.open_questions`, `open` and not asked by `preflight`, the launch ping, answered
  on its channel only), counted only while the summary reads `running` (`run_summary` reads `run_access.is_running` first, so
  the count agrees with the state shown; 0 otherwise: a run that does not run has no ledger read for it). `launching` (row L1): the summary reads `running` and the ledger holds no `run.start` (a resume's ledger
  holds one; read only for a run that runs). `GET /api/runs/{run_id}` -> `RunListItem` (the same item), 404 for
  an absent run; a run whose lock is held and whose ledger does not exist yet is `{id, state: running,
  launching: true}` (the backend holds the lock before its first ledger line).
- `GET /api/runs/{run_id}/links/{link}/activity` -> `LinkActivity {link, entries: [LinkEntry]}` (row K2 of
  ui_launch_nav; `link` the link id, URL-encoded, read to the route's end as a `path` parameter since a group holds
  a `/`): the link's own coder lines in ledger order (`fold.link_activity`, rows read by `run_access.rows_from`,
  matched by `group` and `brief_id`; the route reads with `needles` for the coder lines and the link's open and
  reopen lines, so it parses no other line).
  A session that starts again (`coder.session_start`, `pipeline.link.reopen`) answers no tool use of the one
  before. `?after=<seq>` (integer, at least 0): only the entries written or completed after that sequence (an entry
  whose result line came after it too: its result is news); the web keeps the link's `last_seq` it fetched at. A `LinkEntry` is `{seq, at, kind}`: `text` (`coder.text`: `text`) or `tool`
  (`coder.tool_use`: `tool`, `input`, and `result` and `is_error` when recorded: the Claude runtime writes a tool's
  result as a `coder.tool_result` line, joined to the tool use whose `id` its `tool_use_id` names while that use is
  still without a result; a result naming none, or a ledger written before the ids, takes the oldest use of the
  session still without an id and without a result; the Codex runtime's use holds its output, taken as the result). `seq` is the text's or the use's own line. Nothing is cut:
  an entry is as long as the ledger line. 404 for an absent run and for a link the run never opened.
- `GET /api/runs/{run_id}/links/{link}/brief` -> `LinkBrief {link, call, index, brief}` (small_defects row 1;
  `link` URL-encoded as for the activity): `call` and `index` as the fold computes them (`LinkUpdate.call`,
  `brief_index`), `brief` the item at `index` of the `links` of the holder's `author_chain` call row
  (`<role>.<phase>.tool_call`, `tool` `author_chain`, `tool_call_id` the call, `args` parsed from JSON) on the
  ledger, so a compaction that replaced the call in the holder's session view does not hide it
  (`fold.link_brief`; the route reads with `needles` for the link opens, the filings and `author_chain`). A link
  no filing names, or whose call row is absent, answers `call`/`index`/`brief` as far as known, `brief` None. 404
  for an absent run and for a link the run never opened.
- `GET /api/runs/{run_id}/units/{instance}/session` -> `UnitSession` (no turns for an unknown instance); 404 for
  an absent run. It is `run_access.session`'s `SessionView`, each entry a `UnitSessionEntry` (its
  `SessionEntry` plus two fields, row SV): `brief`, on a `user` entry whose text is a task the runtime sent (its
  payload's JSON object, with `your_turn`) holding a string `brief`: that brief, one plain segment (the text the
  receiver read: the runtime escaped ⟦ ⟧ and drew no box in it); `title`, on a `tool_call` or `tool_result`:
  the tool's own name, the last part of the manifest key its result's receipt records as producer (the
  receipt its ledger line names, `data.history.result_receipt`, when the receipt records a `toolkit`), found by
  (turn, call id), or by call id alone for a call an earlier turn made (a turn's seed carries it) when one
  result line of the unit names that id; None for a harness tool, a call with no toolkit receipt yet (in
  flight, refused before running), and a call id that two entries of the same kind in the turn share (a
  scripted model's ids repeat across turns, so which call it is cannot be told).
- `GET /api/runs/{run_id}/reports/{version}/{path}` -> a file under published report `version`'s folder (a
  `run.report` line names the version; `run_access.report_folder` gives its folder), through
  `StaticFiles.get_response`, with the report CSP; 404 for no such run, an unpublished version (its folder may
  hold a draft), no such file, an unreadable file, or a path leaving the folder.
- `GET /api/design/schemas|templates|models|default-topology|channels|seat-schema` -> `run_access`'s, typed
  `DesignSchemas`, `Templates`, `Models`, `Topology`, `list[Channel]` and a JSON Schema (FastAPI's
  `response_model`; the JSON as `run_access` returns it); `GET /api/design/runs/{run_id}/topology` -> the recorded
  topology as `Topology`, 404 for no run or no topology, 409 `{"reason"}` for one recorded in an older shape that
  today's `Topology` does not read (main's ruling Q2, row E1 of ui_e2e).
- `POST /api/design/check` (`CheckBody`) -> `list[Problem]`: `run_access.check(request, topology, channel or
  "ui")`, the channel's problem included (`/channel`); 500 `{"reason"}` when the check's process did not answer.
- `POST /api/runs` (`LaunchBody`) -> the check's problems -> 422 `Problems`, nothing started; else
  `run_access.launch` (the request mapping as sent) under a process lock (`_ACTING`, shared with resume) -> 201
  `Launched`; `LaunchDuplicate` -> 409 `Duplicate`; `LaunchRefused` -> 422 `[{path, message}]` (`/run_id`,
  `/channel`); a `ValidationError` of `ResearchRequest` or `Topology` raised by the launch -> 422 at
  `/request/...` or `/topology/...`; `run_access.LaunchFailed` (the backend did not start: its start helper
  failed, exited non-zero or did not answer, or the backend died; or it held no run lock within
  `run_launch_wait_s`, when it may still be starting and the runs list will show it) -> 500 `{"reason"}`.
- `POST /api/runs/{run_id}/resume` -> 202 `Launched`; 404 for an absent run; `ResumeRefusedError` -> 409
  `Refused`; `LaunchFailed` -> 500 `Refused`.

**Talking to a run** (`talk.py`, row S3; contract C over A): `POST /api/runs/{run_id}/answer` (`AnswerBody`),
`/steer` (`SteerBody`), `/announce` (`AnnounceBody {text}`: the human's words to every live agent of the team,
module announce), `/status` (`StatusBody`; no body or `{}` means a plain status), `/stop` (no body). Each
body is checked here first (our 422 `Problems`), then sent as ASCII JSON to the run's UI socket
(production's `hitl.ui.RunSocket`) through `run_access.connect`, an httpx client that reaches it through its record
folder's descriptor (any depth of folder; the descriptor closed with the client). The run's reply `{ok, text}`
passes through unchanged as `TalkReply` with its status: 200 took effect, 409 refused, 422 malformed, 500 its
own fault. Whether the run answered is httpx's signal:
- `ConnectError` (no socket file, or a stale one nobody listens on), or an `OSError` opening `run_access.connect`
  (no record folder) -> 404 `Refused` when the run has no ledger;
  else 409 `{ok: false}`, saying "is running, but its connection to this page does not answer" while `run_access.is_running`, else
  "is not running".
- `TimeoutException` past `TALK_TIMEOUT_S` (300 s per httpx step: connect, write, read) -> 504; a connect
  timeout says nothing was sent, a later one that the run may still act.
- Any other `TransportError`, or a reply that is not `{ok, text}` -> 502 ("It may have acted on it").
A socket file is never read as a running run. Each call uses a fresh client and is never retried.

## Dependencies

- Imports: `fastapi` (core), `starlette`, `uvicorn`, `itsdangerous` (through `SessionMiddleware`), `pydantic`,
  `sse-starlette`, `watchfiles`, `anyio`; `ui.server.models`. From the runtime: only `auto_research.schemas` and
  `auto_research.run_access`,
  pinned by `tests/test_ui_server_boundary.py`, which also fails on any runtime import of `ui`.
- Dependants: the web bundle (`ui/web`, its TypeScript generated from `openapi.json`); tests
  `tests/test_ui_server_*.py`.

## Dictionary-level reference

- `app.create_app` — the app: walls, `/auth`, the rows' routers, the bundle, the 422 handler, the OpenAPI hook.
- `app.NOT_BUILT` — the 503 reason when the bundle is missing.
- `app._Bundle` — the router's default: 404 for `/api` and writes, the bundle's file or `index.html`, else 503.
- `app._problems` — the `RequestValidationError` handler (422 `Problems`); `app._pointer` — RFC 6901 pointer.
- `app._openapi` — the OpenAPI document with `StreamEvent`, `Problems` and `ResearchRequest` in its components,
  422s as `Problems`.
- `security.HOSTS`, `READS`, `SIGN_IN`, `SIGNED_IN` — allowed hosts, read methods, the sign-in path, the
  session key.
- `security.APP_CSP`, `REPORT_CSP`, `csp_for(path)` — the policies (ruling 6, round 2's 2b) and the choice
  by path; `FIXED_HEADERS` — nosniff and no-referrer, on every response (round 2's 1).
- `security.origins(port)`, `token_matches(given, token)`, `cookie_name(port)`.
- `security.PolicyHeaders`, `OriginCheck`, `SignedIn` — our ASGI walls; `security.walls(*, port)` — the middleware list,
  outermost first.
- `fold.RunView`; constants `HUMAN`, `ANSWER_PREFIX`, `QUESTION_CLOSERS`, `RUN_END`, `END_STATES`, `RUN_START`,
  `RUN_RESUME`, `REPORT_NOTICES`, `CODER_ROLE`,
  `RUN_STOPPED`, `RUN_FAILED`, `RUN_ENDED`, `WAIT_TOOL`, `SOURCES`, `KINDS`, `COMMANDS`, `STEER`, `ANNOUNCE`, `HUMAN_PUTS`;
  `fold._command(data)` (a command line's command, `""` as `help`).
- `stream.LEDGER_WAIT_S`, `LEDGER_POLL_S`, `ERROR_RETRY_MS`; `_ledger(run_id, request)` (the bounded wait);
  `_Follower.alive`, `_Follower.end()`; `_resent(updates, view)`; `_key(event)`; `_sse(event, *, retry, with_id)`.
- `stream.router`; `stream.events` (the route); `stream.LIVENESS_MS`; `stream.open_streams()` (connections
  following now); `stream._Follower` (one connection's view, cursor and per-batch receipt lookup; `start(last)`,
  `step()`); `stream._follow`, `_last_id`, `_sse`.
- `talk.router` (prefix `/api/runs/{run_id}`); `talk.answer`, `steer`, `announce`, `status`, `stop` (the routes);
  `talk._talk(run_id, call, body)` (one call to the socket and its mapping); `talk._said(status, ok, text)`;
  `talk.TALK_TIMEOUT_S` (300 s; a `/status` runs the status monitor's model loop); `talk._RESPONSES` (the
  OpenAPI's 404/409/500/502/504).
- `routes.router` (the `/api` router); `routes._ACTING` (one launch or resume at a time in this server);
  `routes._problems(body)` (`run_access.check`, the channel included); `routes._report_folder(run_id,
  version)` (a published version's `run_access.report_folder`, else `None`); `routes._pointer`, `_READ_AS`,
  `_refused`, `_first_problem`; `routes._exists`, `_reason`, `_no_run`; `talk._unreachable(run_id)`.
- `routes.PREFLIGHT` (`hitl.router.PREFLIGHT`, the launch ping's asker); `routes._waiting(summary)`;
  `routes._unit_session(run_id, instance)`, `_brief(entry)`, `_titles(run_id, instance)` (row SV).
- `routes._launching(summary)`, `routes._item(summary)` (row L1).
- `models.LinkUpdate` (`number`, `colead`, `call`, `brief_index`, `last_seq`, `runtime`), `LinkSubmission`, `LinkStatus`,
  `LinkEntry`, `LinkActivity`, `LinkBrief`; `LinkSubmission.unjudged`; `fold.colead_of(holder, number)`,
  `fold.link_activity(rows, link, after)`, `fold.link_brief(rows, link)`, `LINK_OPEN`, `LINK_REOPEN`, `LINK_CLOSED`,
  `CHAIN_STOPPED`, `FILING_EVENT`, `AUTHOR_CHAIN`, `TOOL_CALL_SUFFIX`, `BRIEF_ID`, `CODER_LINES`, `LINK_ENDED`,
  `UNREVIEWED`, `_segment`; `fold._link_row`, `_filed_by`, `_submission`, `_undecided`, `_unjudged`,
  `_next_submission`; `routes.activity`, `routes.brief`.
- `models.StopUpdate`, `StopStep`; `fold.HITL_NOTICE`, `STOP_ACTIVE`, `RunView._stop_row`.
- `models.LaunchUpdate`, `LaunchCheck`, `LaunchState`, `CheckResult`; `fold.PREFLIGHT_PREFIX`, `PREFLIGHT_SUMMARY`,
  `LAUNCH_ENDED`; `fold._launch_row`, `_check`, `_count`.
- `models.RunListItem` (`RunSummary` + `waiting`, `launching`), `UnitSession`, `UnitSessionTurn`, `UnitSessionEntry`
  (`SessionEntry` + `brief`, `title`): the runtime's models extended, never copied; `models.RunMark`,
  `Command` (the literals of `ConversationEntry.run` and `.command`).
- `models.Templates`, `Models`, `DesignSchemas` — `RootModel` names for the design routes' answers
  (`dict[str, UnitDefinition]`, `dict[str, list[str]]`, `dict[str, dict]`), the runtime's models, never copies.
- `__main__.DEFAULT_PORT` (8765), `DIST` (`ui/web/dist`), `OPENAPI`, `openapi_document()`, `main(argv)`.

## Changelog

- 2026-12-07 — Row S0: the app, the walls (CSP, Host, Origin, signed cookie, sign-in), the bundle behind the
  routes, 422 as `Problems`, the entry and the committed OpenAPI.
- 2026-12-07 — Row S0 review (`logs/dev/reviews/ui_server_S0.md`): the cookie carries no age, an empty token
  signs nobody in, a missing asset is a 404, `index.html` is `no-cache`, uvicorn ignores proxy headers.
- 2026-12-07 — Row S1: `fold.RunView`, the run view folded from ledger rows; review F1 fixed (a resumed
  unit returns to its status before the run's stop or failure; `logs/dev/reviews/ui_server_S1.md`).
- 2026-12-07 — Row S0b (main's round-2 rulings 1, 2b, 3): `nosniff` and `no-referrer` on every response
  (`Csp` renamed `PolicyHeaders`); the report policy without a sandbox; the reusable sign-in token and its
  line in uvicorn's access log recorded as residuals.
- 2026-12-07 — Row S1c (rulings 4, 6): a unit working or waiting at "the run ended" or "the run's setup
  failed" reads `stopped` by nobody, restored at a resume; a question or report reads open only while the
  run runs, re-sent with every unit when that changes.
- 2026-12-07 — Rows S0b, S1c review (`logs/dev/reviews/ui_server_S0b1c.md`): DOCS corrected on what a report's
  script can reach (its parent's `fetch` when framed, F1) and on what the stream re-sends after `set_alive` (F2).
- 2026-12-07 — Row S2: the run's event stream (`stream.py`): snapshot or `Last-Event-ID` resume, then follow by
  watchfiles and byte cursor, liveness at least every `LIVENESS_MS`; review (`logs/dev/reviews/ui_server_S2.md`):
  every change in the folder wakes the follower (F2), shutdown stops the watcher (F5), a liveness test (F3).
  Residuals: each open stream holds one anyio worker-thread slot (default 40, shared with `def` routes); a new
  connection folds the whole ledger in memory; a ledger rewritten shorter under one run id is not followed.
- 2026-12-07 — Row S4: `routes.py`, the run, session, report-file, design, check, launch and resume routes over
  `run_access`; an unavailable or unknown channel is a problem at `/channel`; review
  (`logs/dev/reviews/ui_server_S4.md`): an unreadable report file is a 404 (F6), a run with no topology says so
  (F7). Residuals: a `..` run id in a URL, the launch lock covering this server only, `/api/runs` reading every
  ledger.
- 2026-12-07 — Row S1d (main's round-3 ruling 3): a dead run's working or waiting units read `stopped` by
  nobody until the process lives again; every unit and open entry is re-sent when the run starts or stops
  reading dead (an end or resume row, `set_alive`). Contract C's stream `end` and `error` events and the
  dropped-group residual (ruling 4) documented.
- 2026-12-07 — Row S0c (main's round-3 ruling 1): `REPORT_CSP` ends `frame-ancestors 'none'`; the web opens a
  report in a tab of its own.
- 2026-12-07 — Row S2b: the stream waits up to 30 s for a ledger, re-sends the run, units, questions and reports
  after `Last-Event-ID`, ends a run whose process is gone with `end` and closes, and closes an unreadable view
  with `error` and a long retry; review (`logs/dev/reviews/ui_server_S2b.md`): liveness re-read before `end`
  (F1), no id on `error` (F6). Residuals: a mid-row drop loses a reply or notice (F4), a shutdown waits up to
  30 s for a stream waiting for its ledger (F5), a watcher that cannot start reads as an unreadable view (F8).
- 2026-12-07 — Row S3: `talk.py`, the answer, steer, status and stop routes over the run's UI socket (httpx
  `uds=`), its `{ok, text}` passed through; not running 409, absent 404, silent 504, broken 502; review
  (`logs/dev/reviews/ui_server_S3.md`): ASCII JSON body (F2), a running run's silent socket said so (F3), a
  connect timeout sends nothing (F4); a guard test that each command reaches its own (F1). Residuals: the
  timeout bounds each httpx step, not the whole call (F5); the OpenAPI types every 422 as `Problems`, though a
  run-side 422 passes through as `{ok, text}` (F6); a permission error on the socket reads as not running (one
  user for UI and run). Row S4b (part): the 409 `Duplicate` carries `run_state`.
- 2026-12-07 — Row S1b (main's round-2 ruling 8): the run's state from its `run.end` lines as
  `run_access.run_summary` reads them (a `refused` attempt skipped; an end only while the last row is a
  `run.end`; all refused: `failed` before `run.start`, no end after); `run.finish`, `run.error`,
  `run.interrupted` and the `run.resume` branch dropped (`RUN_ENDS` gone; `RUN_END`, `END_STATES`,
  `RUN_START`); a change of whether the run runs re-sends the run too. Residual: a deciding end reads as such
  while the process still holds its lock, where `run_summary` reads `running`.
  Review (`logs/dev/reviews/ui_server_S1b.md`): no defect; wording of the unknown status and of the window
  corrected (F2-F4); guards pinning the fold's line names to production's (F5) and a stream following a
  `run.end` written while the process lives (F6); residuals F1, F7, F8.
- 2026-12-07 — Row S4b: routes and talk adopt `run_access` (talk through `connect`; the channel checked once by
  `check`; the report folder from `report_folder`, still only a published version; `LaunchRefused` and a
  launch's `ValidationError` 422 at their paths; `RunDied` 500 on launch and resume); review
  (`logs/dev/reviews/ui_server_S4b.md`): the published-version gate kept (F1), residuals R1-R6 there.
- 2026-12-07 — Row E1 of ui_e2e: the design routes typed with the runtime's models (`Topology`, `Templates`,
  `Models`, `DesignSchemas`), `ResearchRequest` in the components; a recorded topology in an older shape 409;
  `run_access.LaunchFailed` -> 500 on launch and resume (`_died`, the class-name match, deleted).
- 2026-12-08 — Row SV of ui_attention (main's ruling 1): `UnitUpdate.since`; conversation entries of kind `run`
  (started, resumed, the deciding end's status); `command` and `to` on command notices; `GET /api/runs` ->
  `RunListItem` with `waiting` (live runs only, the launch ping excluded); the session route -> `UnitSession`
  with each task's `brief` and each toolkit call's `title` (read from its result's receipt); the web's type
  generator keeps a field named `title`.
- 2026-12-16 — Rows M1, L1 of ui_launch_nav: `UnitUpdate` gains `provider`, `model_id`, `runtime` (read from
  `cost.call` but a coder's, `unit.turn.start`, `session.open`); `GET /api/runs/{id}` answers `RunListItem`, and a
  run holding its lock before its first ledger line reads running and launching; `RunListItem.launching`
  (list and run); the stream waits for the ledger while the lock is held.
- 2026-12-16 — Row L2 of ui_launch_nav: the `launch` stream event (`LaunchUpdate`, `LaunchCheck`) folded from the
  rows before `run.start`; `test_ui_server_fold`'s guard for unknown rows starts after a `run.start` (before it
  any row is the launch's).
- 2026-12-16 — Rows K1, K2 of ui_launch_nav: the `link` stream entity (`LinkUpdate`, its `LinkSubmission`s, status
  read from the pipeline's lines by `group` and `brief_id`; spend from role-`coder` `cost.call`s naming the link),
  `UnitUpdate.link` on a co-lead, and `GET /api/runs/{id}/links/{link}/activity` (`LinkActivity`); the gate, review
  and commit lines carry the link's tags today, so no runtime row is needed to tell two parallel links apart.
- 2026-12-16 — Row S1 of ui_launch_nav: the `stop` stream entity (`StopUpdate`, `StopStep`), folded from the /stop command, its
  reply, `unit.end`, `pipeline.chain.stopped`, `hitl.notice` and `run.end` stopped; cleared by `run.resume` with a
  `cleared` update; the run's own state unchanged.
- 2026-12-17 — Review fixes of ui_launch_nav (server): a link's `number` is run-wide per holder (production's co-lead
  numbering, the co-lead named at the open); `LinkUpdate` gains `call`, `brief_index` (from `pipeline.chain.filing`)
  and `last_seq`; `number` and `colead` are never null; the activity route takes `?after=` and no longer pairs a
  result with a tool use of an earlier session; a restart's gate on an approved link is no new submission; the stop
  closes with any `run.end` but a refused one (state `ended` new, `refused` removed: production accepts every /stop);
  the fold's copied line names are pinned to production's. Open: results carry no id on the
  coder's lines, so pairing is by order within a session.
- 2026-12-16 — The activity route and `_launching` read with `needles` (`run.start`; the coder and link lines), not the whole ledger.
- 2026-12-16 — Row R3 of ui_launch_nav: `link_activity` joins a `coder.tool_result` to its call by id (`tool_use_id` = the
  use's `id`), so a call left unanswered by an interruption no longer takes a later call's result; lines without ids keep
  the pairing in order within a session.
- 2026-12-16 — Row C1 of ui_launch_nav: a `run.resume.refused` line folds into a `notice` marked `run: refused` (`RunMark`
  gains `refused`), with the run's own summary as its text; the server's own words in `talk.py` (a run not running, not
  answering, timed out or broken off) are plain sentences, "UI socket" no longer shown. OpenAPI regenerated.
- 2026-12-16 — Row H2 of ui_harness: the fold reads an agent's `runtime` from its `unit.spawn` line (a later turn start or
  `session.open` refines it); `LinkUpdate` gains `runtime`, the coder's harness from the link's latest
  `coder.session_start`, None when unnamed. OpenAPI and `api.ts` regenerated.
- 2026-12-16 — Row H5 of ui_harness (a steer looked dropped once the panel closed): `UnitUpdate.steers`
  (`UnitSteer {msg_id, text, sent_at, state, state_at, turn, reason}`), folded from the unit's `inbox.put`,
  `inbox.shown` and `inbox.cleared` lines, the human's steers only. OpenAPI and `api.ts` regenerated.
- 2026-12-17 — Module announce (the user's ruling 2026-12-17): `POST /api/runs/{id}/announce` (`AnnounceBody`) to
  the run's `/announce`; `Command` and the fold's `COMMANDS` gain `announce` (the human's line in the thread, its
  reply folded into it); `UnitSteer.kind` (`steer` | `announcement`), the fold keeping each unit's copy of an
  announcement among its steers with the same states. OpenAPI and `api.ts` regenerated.
- 2026-12-17 — Module announce review F4: a refused announcement's `hitl.command.reply` stays in the thread as the
  run's notice (command `announce`), so the human's words never read as told to anyone unanswered.
- 2026-12-17 — Module small_defects row 1 (step 7's run: a stop left "Submission 2 · not judged yet" forever, and a
  compacted holder hid a link's brief): `LinkSubmission.unjudged` says why a submission will never be judged, from
  the line that ended the link or the next submission's gate; `GET /api/runs/{id}/links/{link}/brief`
  (`LinkBrief`, `fold.link_brief`) reads a link's brief from the holder's `author_chain` call row on the ledger.
  OpenAPI and `api.ts` regenerated.
- 2026-12-17 — Module small_defects review (main's ruling): `coder.start_failed` gives a submission no `unjudged` reason; a link record with no reason reads `the link ended (status <s>), no reason recorded`.

## 8. The system as it stands

After Phase 3 steps 5, 6 and 6a and rows RC and VB; the module `DOCS.md` holds each interface. Phase 3 extracts this system; it does not rebuild it.

**Foundation.** `schemas`; `models` over six vendors (every call streamed but Google's: silence limit `model_silence_timeout_s` 120 s, attempt
backstop `model_attempt_timeout_s` 3600 s retried at most once (row CAP), a vendor's `retry-after` honoured, the SDKs' own retries
off, each client closed after its call, a failed attempt's usage booked; key failover, transient retry, the sanitiser, volume limits quoted
from vendor docs, provider tool search `defer_loading`, Anthropic context editing off, `schema_limits`: Anthropic's
documented strict-schema limits, checked over every structured output by the quick test `tests/test_schema_limits.py`); `observability` (LangSmith, cost
on every ledger line: litellm's cost functions over each vendor's own usage object, at the price map litellm loaded at
launch (preflight `model_prices` refuses a member it cannot price; the map recorded on `run.start`, a resume priced at
it), Claude Code's own cost for its processes, no price arithmetic of ours (§9.12); litellm pinned in
`environment.yml`); `storage` (SQLite); `config_paths` (`AUTO_RESEARCH_CONFIG_DIR`; every runtime YAML read through `config_paths.load_yaml`, libyaml's C
parser, row TT); `preflight` (every no-LLM check
before any model call; `toolkit_returns` refuses a declared toolkit tool without `returns`, row VB); `provenance`
(receipts, the citation grammar `citation.lark`, value boxes and the lineage walk `boxes.py`, §7).

**The unit** (step 1), three packages with an import boundary pinned by tests:
- `harness/` — the guard-free loop of every unit, the co-lead included (row C1), and of the bare-harness status monitor (`BARE_ROLES`, the monitor alone): `Tool`/`ToolSet`
  (live parts, one snapshot per model call); dispatch ("no such tool found" and undeclared arguments answered before
  anything runs); `read_only` calls concurrent, all others serial; budget, grace, `ReactBudgetExhausted`; silent turns;
  texts arriving during the filing batch re-queued (`SeatRouter.wake`); fault containment (§9.3.8); hooks
  `before_turn`, `inject`, `after_model`, `wrap_tool`, `on_stop`, `on_end`; context and compaction (§9.12); the runtime contract (`harness/runtime.py`) and an SDK turn
  (`harness/driven.py` `DrivenTurn`). It knows
  nothing of receipts, citation or reports.
- `guard/` — the MTA rules as hooks and tool sets: the exit (a `TurnState` per turn, written where `turn_end` is
  accepted and read by the exit rules with no loop object, T1); the report tools (failing closed without a validator; text
  copies for `read_file`); the quick channel (`message`, `view_receipt`, `wait_for_reply`, `list_peers`; inbox texts
  name sender, receipts and reply address; coder-event and parent-notice hooks); the tool-boundary wrapper (validate →
  pin and bracket → run → mint), hosted behind the door (`guard/server.py`, TS): every call into a unit's own tools
  passes one `Door` per turn (nothing after an accepted `turn_end`, a `turn_end` refused while another call runs, the
  call's record on its ledger line under the runtime's call id, the channel rules, the harness's answers), served
  in-process (`DoorHook`), as the claude-agent-sdk's in-process MCP server, or as Streamable-HTTP MCP behind a bearer
  token (openai-codex); results' media pass the sanitiser and the adapters' media checks. Step 5: the channel's `spawn`
for a granted unit, the inbox on the ledger, and the door's replay of a stopped turn (calls in flight answered as
interrupted, versioned report drafts restored). Row RC: the channel's `ask` (a job to an existing unit, §9.7); every
report judged by its class's jobs (`guard/jobs.py`, a CI-style pipeline; the jobs in `agents/report_jobs.py`, §9.8).
Row VB: the lineage job (`citations_lineage`) on every result class and `answer`; written ⟦ ⟧ refused by every
class's parse job and printed as brackets in every channel text a unit wrote.
- `units/` — `Unit` (definition + harness + guard) and the loader; the three role classes are thin subclasses holding
  their turn's task adapter and role state (Q1 a); the definition configures today's providers per turn and its granted
  names are checked each fresh turn (Q2 a). Roles: reviewer (the root's `route_turn`;
  renders and compiles in `turn_end`), librarian, analyst (one definition: every team unit executes, running its toolkits' tools in
  its backend; an analyst files a `tool_request` to its parent; a coordinating one spawns and re-briefs children; any holder
  of `author_tools` drives `author_chain`, one brief per link).
  Step 3 adds the driver (`units/runtime.py`: `LoopDriver`, `SessionDriver`), the SDK adapters (`units/runtimes/`) and
  the seat files (`units/seats.py`). Step 5 adds: `units/wiring.py` `wire_unit(unit, instance, RunContext)`, which wires
  any definition from its fields (identity, store logins, an executing unit's shell, registry and REPL, opener,
  read-only tools, the channel; the pipeline's `wire_seats` is one client; nothing under `units/`, `guard/`, `harness/`
  imports `graph`, pinned by a test); `units/run.py` `Run` (caps, the run's scope, one flat instance
  table, `teardown_order`); `units/spawn.py` `Spawner` (kind A, §9.7); `Unit.run_brief` (any definition starts from a
  brief); keyed turns (`unit.turn.start/end/result`: a re-issued key is answered from the record); a unit's REPL started at its
  first turn, its shell server built and started at its first shell-server call (lazy start; row TT).

**Run path and router** (step 6a row S). A run's team is a `Topology` (`schemas/topology.py`): starting seats, the
human's spawns, each a definition with edits and an optional brief, one root holding the human edge (user ruling
2026-12-03: a non-root seat's brief from the human sets its role, never its work: as a CEO does not assign each
engineer's task, making the team work is its parent's job, so a seat's work comes from its parent's brief). `run_research(
topology=)` takes a `Topology`, its mapping or a file; with none it runs `config/topology.yaml` (`configured_topology`;
without the file, the config-free `default_topology`). The launch checks the topology before any model call
(`check_seat_topology`), holds each seat's definition for the preflight (`units.definitions.launch_seats`: checks
reading grants, toolkits and stores read every seat with its edits beside the templates) and records it on
`run.start`. The router (`graph/router.py`) runs the root's keyed turns (`route@<n>`): a filed report is published and
sent, the reply starts the next turn, `done` / unattended / timeout end the run; every other edge is inside a unit's
turn (`spawn`, `rebrief`, `wait_for_reply`, `ask`, `message`). `run_research` and the oracle's drivers call the same
production functions (`check_seat_topology`, `wire_seats`, `Router`, `command_context`, `take_stop`, `end_run`).
`consensus/` and `DebateToConverge` are gone; one cap per parent→child edge, `max_briefs` (3).

**Spawning and resume** (step 5, §9.7). A unit whose grant lists a definition declares `spawn(definition, name, brief, grant, model)`
(every team template lists `analyst`, `librarian_io`, `reviewer`; the default topology's coordinating seat `[analyst]`; a child's grant is the one its parent passes, omitted = nothing); a child's reach, network and environments lie within the run's scope,
`max_agents` 20 and `max_depth` 5 are run-wide; the spawn returns at once, the child's filed report (or recorded
failure) reaches the parent's inbox and its citations the parent's citable scope; children live for the run, torn
down leaf to root by the instance table's parent pointers, unless their parent stops one: `stop(child, confirm)` ends
the child and every unit under it, coding links included, leaf to root, no model called, and they stay stopped across
a resume (§9.7). **The ledger is the run's checkpoint:** the router
(`graph/router.py`) keeps nothing outside the ledger; each mechanism records and replays its own lines per instance (the router's `route.turn`/`route.end` folded with `run.report` and `run.human.*`; `unit.turn.*`; the door's calls in flight and report versions; the inbox; the
spawn registry; SDK `session.*`); one resume sequence in `run_research`, started from the shell (`--run-id <id> --resume`,
no question: the launch's recorded one) or the agent map, refuses a live, finished or old-format run, then restores and continues mid-turn. An agent crash is that
agent's recorded failure, a run incident stops the run.

**Coding pipeline.** `ToolSpec` brief → author harness (`claude-agent-sdk`/`openai-codex`) in an isolated worktree, beside its holder
on the channel (the coder runs the pipeline's tests and regression jobs, with their return checks, on its tree through
`run_ci`, at no cost to the submissions; the scans run only on a submission, L1f) → the **CI pipeline** (2026-11-09), required jobs held by the orchestration: change scope, environments,
no-fabrication, structural, minting (argument kinds, return roles `structural.return_roles`: every new or changed
tool declares `returns`, with `$stdout` (and `$products` beside an output argument); placed products and figures, figure shape, G15), the change's tests twice (a skip or xfail
fails; `live` tests listed for the co-lead; a `data("<name>")` test skipped in CI fails; `layer_b.returns.roles` judges
each watched tool's recorded returns and arguments against its declared roles: a value no pattern covers, an echo
declared measured, a constant that varies, plus findings for the co-lead), earlier fast tests and the toolkit's
jobs the toolkit declares in its own `ci.yaml` (frozen at launch, outside the coder's change scope, run as `toolkit.<name>`; step 6 row K3) → the decorrelated co-lead → `approve_edit`, one commit per tool. **Commit ⇔ gate ∧
review.** A persuaded commit advances the chain, and every commit goes through one tail (C1, C2, 2026-11-04).
Per-attempt base refs, resets with a saved patch, submission snapshots. A tree with a store tool, a data test, or a declared job whose tests take the `store`/`seed` fixture gets a
throwaway CI store per test run (`store/ci.py`), seeded with the brief's validation records, every store call judged from its
records and a final sweep failing any write outside a call. A fault outside the change is `infrastructure`; one likely
to pass costs no submission (up to three). A coding program that does not start closes its link `start_failed`
(one fact sentence to the holder, the credit refunded, undelivered messages listed); a second for the same coder member
is a run incident.

**Sandbox and reach.** Each unit's reach (place names resolved per instance; `agent_fs_readonly` is the `software`
place; `network` and `environments` on the definition since step 5); every in-process read for a unit (`read_file`, input hashing, product reachability) is answered
inside its jail by its opener (L1d; `PathGuard` and `agent_fs_allow` retired); a `bwrap` jail **on unconditionally**
(ruling 2026-11-09) for the REPL, shell, author harnesses, environment builds and the network-denied CI run; `.git`
read-only for the coder; an SDK process (an author harness or an SDK unit, §9.2) keeps only its pass-list
(`agent_env_names`: identity, locale, proxy, CA bundles, `PATH`, `HOME`, `SHELL`, the member's key and base URL, the
harness switches, what the runtime sets for it), every other `.env` key unset before `bwrap` runs (L1e); per unit (L1c) a unit's opener, REPLs and shell run over its resolved reach and share
one private `/tmp` (fresh at the unit's start, read-only to the opener; store keys and bytecode fallbacks in each
process's own home), one shell server per executing unit, and the opener (`sandbox/opener.py`, host `/usr/bin/python3
-I -S`, no network, empty environment) answers in-process reads inside the unit's reach only, handing back a descriptor;
the runtime makes the reach folders it owns before a unit's processes start; no toolkit code in the orchestrator (manifests read as data). Every jailed process starts
through one launcher (`jail.command`/`jail.launcher`, L1b); REPL and shell share `jail.unit_policy` (toolkit read-only,
private `/tmp`, no API credentials); a unit's store keys reach only its
REPL; no jail mounts a store; no admin secret reaches a model's process; jailed Python reads a read-only bytecode cache
per environment fingerprint (4a).

**Data store** (step 0b, `store/DOCS.md`): S3 bytes + a Postgres catalog. The clients agents use (the toolkit's `storelib`, boto3)
stay natively compatible with real online S3: a local server's gap is closed on the service side (its configuration,
a server-side component, or upstream), never by a client special case (user ruling 2026-12-04). The launch starts a local store (versitygw,
Postgres; both outlive the run; alive is read from `server.lock`, the kernel's lock every server holds, and serving
from each server's own answer: the health endpoints, Postgres's ping), revokes dead runs' keys and reconciles before
preflight; whether the store answered is the wheels' signal, never ours (§1: botocore's transport errors or a 5xx
after its standard-mode retries, psycopg's broken connection, libpq's ping at connect), and every catalog connection
goes through `store.catalog.connect`/`aconnect`, which retries the connection (never a statement) with tenacity within
`store_catalog_retry_s`; no answer at a unit's call is a run incident, an answered refusal that call's store error; each unit holds its own S3
user and login for the run, with the role its definition's `reach.stores` names (reviewer and librarian `reader`, every analyst `producer`, the co-lead none; module unit_repl). The catalog holds products by recipe hash, "current"
per (bucket, kind, subject), flags and events, written by agents only through SECURITY DEFINER functions; the
reconciler verifies by hash, adopts expired complete uploads, flags orphans and disk edits, and moves "current" to the
newest verified, unflagged product of a declared toolkit's tool on its authoring branch. The human overrides as `ar_human` and retires a product to free its space (`retire`: state
`retired`, its reason and the deleted objects recorded, never re-produced). A `reviewer` retires too (module retire, 2026-12-08; tool set `retire`: `store_space`, `retire_product`), through the runtime's reconciler login acting for it (`by: {run, instance}` on the catalog's `retire` event), the admin key deleting its bytes: refused for a product an unfinished run's receipts read or write, an unfinished run's open toolkit call names, or a live claim is made from (each with its recipe ancestors), one that cannot be made again (a human ingest, a tool no declared toolkit holds, an input no longer held, a nondeterministic verdict) and one being made; a recipe a unit retired is made again by the same tool once its deletion is recorded, the human's retire staying final. Every retire moves its versions from `catalog.object` into `catalog.retired_object` (catalog version 3), so every reader, the toolkit's included, sees only live versions. A storing toolkit call is refused under `store_min_free_gib` of free disk, naming the run's live retirers; the report to the human lists the run's retirements. A unit finds stored data through the toolkit's `data_catalog` in its REPL (navigation; `catalog_query` and the `catalog` tool set retired, row D1).

**HITL, report, entry.** `human_handler`; Telegram and CLI; `/stop` (cancellation, leaf-to-root cleanup, landing
checklist; from its request nothing new starts in any unit for the rest of the run: no model request sent or framed,
no tool run, `guard.stop.StopGate`, row TT), `/steer`, `/status`, the first two answered at once; resume from the ledger, from the shell or the agent map (above).
**One liveness fact, one end marker** (step 6b, row T1): a run holds the kernel lock `<ledger_dir>/run.lock` while it
runs (`backend.pid`, `runtime.json` and `result.json` retired; the detached launcher waits for the lock,
`run_launch_wait_s`); every process that held it ends the ledger with one `run.end {status: finished | stopped |
failed | refused}`. Every attended handler is a `hitl.edge.HumanEdge`: the run's channel plus the UI socket
`<ledger_dir>/ui.sock` (answer, steer, status, stop; recorded with source `ui`), open from before preflight until
just before `run.end`; the first answer wins and a UI answer is echoed to the channel; `--human ui` is the UI alone;
the channels are one table, `hitl.resolve.CHANNELS`. **The launch ping proves a remote channel only** (user rulings
2026-12-08): with a channel (Telegram, Slack, the terminal) it is sent there and recorded as a question from
`preflight`, which the agent map shows read-only (a UI answer for it is refused, 409); on `ui` alone there is none
(`preflight.human_channel` reads "not applicable"); it is not sent once an earlier check failed ("not sent: an
earlier check failed (<names>)"); a killed launch's ping is closed `channel.reply.unanswered` at the start of every
launch and resume, before preflight (`hitl.resolve.close_killed_pings`). `run.start` and `run.resume` name who asked,
`requested_by` (`ui` through `run_access`, `cli` typed at the shell, `python` from code), told to a detached backend
on its command line and never guessed; a ledger without it reads `unknown`.
The reviewer writes plain text;
`report/render.py` is the only LaTeX author; `report.html` draws each cited value in its box with its chain, its reproduce code running the
toolkit at the result's commit, and reads as an article in the agent map's look, each boxed value's popover stepping back to the store object (module report_polish); one `v<k>/` folder per report. Entry: `run_research()`, `python -m auto_research`, the
notebook, detached `run_research_nohup`. Benchmarks (parked, §13): `gate_bench` (seeded-defect catch rate),
`author_bench` (authoring reliability per coder), `science_bench` (seat trees). Accepted PI questions #2, #7, #12
(`tmp_handoff_closed.md` §1).

**The agent map** (step 6b, `ui/`; outside the runtime, which never imports it). A UI server (`ui/server/`, FastAPI,
`python -m ui.server`, 127.0.0.1 only, a sign-in token exchanged for a signed cookie, a Host allow-list, Origin on
writes, a CSP; a report's files under their own CSP) and a browser app (`ui/web/`, React + TypeScript, shadcn/ui, React
Flow; built files committed, so running needs no Node; its types generated from the server's committed OpenAPI). The
server imports only `auto_research.run_access` (the facade over production's readers: runs, the ledger by byte cursor,
a unit's session by `agents.history.turns_for`, open questions, schemas and templates, the no-model check, launch and
resume) and `auto_research.schemas`: it folds a run's ledger into run, unit, conversation and activity updates sent
as SSE by sequence; talks through the run's UI socket; checks a topology with `python -m auto_research --check`
(errors by JSON pointer, shown on the seat they concern); launches or resumes a detached run (`--human ui` unless a
channel is named; a duplicate refused naming the run; one typed launch failure, `run_access.LaunchFailed`). Its
browser tests (`tests/test_ui_e2e.py`, slow) drive Playwright's Chromium against production's detached backend on
scripted models. The run view has two levels in two places (module ui_attention, 2026-12-08): the run level in
fixed chrome (top bar, the dock holding the thread with the human, the open question or report marked in the thread, the one
answer box at its foot, a ⌘K palette; only `/status`, `/stop`, `/steer` typed there are commands), a unit in a panel floating over the
map (Activity, Brief, Details, its own steer box), the map fitted beside it.

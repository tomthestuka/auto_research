# `auto_research.agents` — per-role wrappers

## Purpose
The roles' code: the four graph roles (reviewer, librarian I/O, analyst worker, analyst lead) as
thin subclasses of `units.unit.Unit`, each holding only its graph task adapter; the bare loop host
(`AgentRole`) the co-lead and the status monitor run on; the in-process tool providers
(`react.py`: `SandboxToolProvider`, `ReadOnlyToolProvider`; `librarian_tools.py`), the report
editor (`report_edit.py`), the shared paper reader (`paper_tools.py`), the session history read from
the ledger (`history.py`) and the roles' side of compaction (`compaction.py`, `loop_hooks.py`).
The loop is the harness's (`harness/DOCS.md`), the MTA rules the guard's (`guard/DOCS.md`), the
definitions the units' (`units/DOCS.md`). Local retrieval has no LLM role
(`retrieval.text_search_paths`).

## Architecture
**The four graph roles are units (Phase 3 step 1, C2).** `ReviewerAgent`, `LibrarianIOAgent`,
`AnalystWorkerAgent` and `AnalystLeadAgent` subclass `units.unit.Unit` (`units/DOCS.md`), named by
`definition_name` (`config/units/<name>.yaml`). Each keeps only its graph task adapter (`review`,
`research`, `analyze`, `run_cycle`): it builds the turn's task message (`Unit.seed`), report
workspace and in-process source, never mutating a configured provider (the reviewer and the lead
through `Unit.read_only_source` → `ReadOnlyToolProvider.for_turn`, the worker through
`Unit.execution_source`, the librarian its own `LibrarianToolProvider`), runs `Unit.run_turn`, and
reads the filed report back. Caps, free and terminal tools and the `turn_end` validator chain come
from the definition. `AgentRole` is the bare loop host the co-lead and the status monitor run on.

**The loop (every role).** `AgentRole._react_loop` runs `harness.loop.run_loop` (`harness/DOCS.md`:
dispatch, budgets and the grace window, silent turns, fault containment, the ledger's
`tool_call`/`tool_result`/`no_report` lines) over the provider's tools with the report tool set
(`guard.report`) and, on a graph seat, the quick channel (`guard.channel`) composed beside them,
with the hooks `loop_hooks.role_hooks` lists. Caps come from the definition: `cap` bounds the
budget-consuming iterations (those calling a tool not in `Unit.free_tools`; `wait_for_reply`,
`list_peers` and the report tools are free), `absolute_cap` (`react_loop_absolute_cap`) every model
turn; both open `react_grace_rounds`, then `ReactBudgetExhausted` (§2b, ruling D4 2026-10-18). A
document a tool attaches (`ToolOutcome.documents`, e.g. a PDF from `read_paper`) rides the tool
result that opened it (`ToolResultPart.documents`, R2), once: one the conversation already carries
is not attached again. A tool's figures ride its `ToolResultPart` (`figures`), so the adapter renders
them inline at that turn on every later call; the returned `figures` list feeds the report's figure
catalog. No role composes a structured answer over its trajectory: a graph role's report and the
co-lead's verdict are each the one it filed through `turn_end` (`_call_over_messages` deleted, RC3).

Tool surfaces live behind
the `ToolProvider` protocol in `react.py`: `SandboxToolProvider` (analyst science
tools in the `PersistentSandbox`; every call's arguments are the model's completed by the runtime —
the `bash_exec` folder and shell environment, each `record` argument pinned to its store's current
version (`record_versions`, step 0b; a version the model names is checked to exist, and every
toolkit call runs inside the unit's store bracket, `store_records`, which records what it read and
wrote in a store on its receipt, S5), figure outputs under
the call's own folder (2026-11-04; the worker's `figures/` before), every `output`-kind argument in the call's own folder
`<cwd>/products/<fn>/<call id>/` (made before the call; the call id is allocated before it runs and
is the one its receipts carry) — through `provenance.calls.resolve_call_args` over the call's context
(`guard.inputs.call_context`, B23, which also records the manifest's parameter `defaults`
and the pinned records, `records`; the runtime fills no store location into any argument since step
0b), returned as
`ToolOutcome.call_context` and recorded on the `tool_result` ledger line, so the ledger rebuilds
the arguments the call ran with. Since B23 all of this, the bracket and the receipts are the guard's
(`guard.receipts.guard_toolkit_call`); the provider is its execution backend. Before a toolkit call runs, `guard.inputs.validated` is the unit's input
validator (`provenance.inputs`): the model's arguments are checked against their declared kinds,
then references resolve and typed parameters lose their reason on the way to the tool; when `orchestration.yaml: tool_search_enabled` is set it marks
every *registry* tool `defer_loading: true` so its schema loads on demand via the provider's
tool search, while the harness tools it appends stay resident — see `models/DOCS.md`.
Live-verified 2026-07-28 and enabled), `ReadOnlyToolProvider` (reviewer/lead/co-lead — in-process
`read_file`/`list_dir` answered by the unit's **opener** (`opener=`, `sandbox.opener.Opener`, step 3):
the file is opened in the unit's own jail, which mounts exactly its reach, and read here from the
descriptor it hands back; no path rule is left in this process (`PathGuard` retired, L1d). `roots`
names the reach's folders in each tool's description and in the `path not permitted` answer a path
outside the reach gets, so the model self-corrects instead of guessing; without an opener nothing is
readable. The worker's `read_file` goes through its own opener the same way (`SandboxToolProvider`,
`opener=`), its `/tmp` the unit's own ([F29]); its `list_dir` runs in its own shell server's jail,
its target first asked of the same opener (`SandboxToolProvider.refused`): a path the reach does not
answer is refused before anything runs, so `read_file` and `list_dir` answer one reach (ruling
2026-11-22; `bash_exec` keeps what its jail mounts).
A path the opener answers absent that names no root of the reach (as configured or resolved, nor
the unit's `/tmp`) is refused as before (`OutsideReach`; the worker's refusal mints nothing); one
inside the reach is answered as a missing file. A `SandboxToolProvider` given `receipts` and no
`opener` raises `ValueError` at construction: its calls' inputs could not be hashed. `read_file` — the same one every role has, workers and the status monitor (host-side, its own ledger) included —
reads **by line range** (`offset`/`limit`, default `_DEFAULT_LINE_LIMIT`=1000 lines and at most
`_MAX_WINDOW_CHARS`=100,000 characters, each line capped to `_MAX_LINE_CHARS`=2000 with a marked
cut) via `execute_read_file` / `_read_lines`, returning
`cat -n`-numbered lines; when the file is longer than the window the output ends with a note naming
the next `offset`, so the lead can page through long toolkit source instead of reading blind (F8) —
truncation is signalled, never silent. It is text-only (local PDFs go through `open_paper`). Also an
optional **knowledge-base toolset** — `text_search` (returns candidate paper
paths) **and `open_paper`** (attaches a chosen local PDF as a document, capped at
`_OPEN_PAPER_CAP`=6 distinct papers, recording `opened_paths`). It applies **no size limit of its
own**: whether a PDF fits is a provider question — bytes, page count, and how much other media the
request already carries — answered per request by `models/providers/_media.py`, which is the only
layer that sees all of it. A document the provider cannot take comes back as a model-visible note
naming the file and the reason, so the caller cites it from `text_search` metadata instead. Both
tools are gated by
`include_text_search` (default on; the §9.3 co-lead omits it and points `roots` at the
toolkit worktree instead, read through an opener over that tree alone, `sandbox.review`; `open_paper`
also opens and hashes through the opener), plus the shared **web pair** `web_search` + `web_fetch`, present
whenever a `web_source` (Tavily) is attached — standard on the reviewer, analyst lead, and
co-lead (and, via `SandboxToolProvider`, the analyst worker); and, for the analyst lead only, the
**catalog query** `catalog_query` (`catalog=`: store name → the lead's own reader-class login,
`store.keys.Credentials`): the runtime runs `store.query` on a read-only session of that login and
answers products by bucket/kind/subject/state/recipe-hash prefix (newest first, with state, flags and the
current mark), the current pointer per (bucket, kind, subject), or one product's objects as records
`{store, bucket, key, version_id}` + sha256 + size. Its receipt (producer `catalog_query`) is
navigation, never evidence. `web_search` returns the top-k
results (title/URL + the provider's query-aware teaser, uncapped by us — the `limit` is the only
cap); `web_fetch(url, offset, limit, depth)` reads one page in full as Markdown (Tavily Extract,
`depth="advanced"` default) and pages it exactly like `read_file` (shared `_page_text_lines` +
resume footer). The `WebSource` client is lazy so attaching it never reads the key at construction
(`TAVILY_API_KEY` is a launch preflight requirement)),
`LibrarianToolProvider` (librarian, `agents/librarian_tools.py` — search, read in full, report,
`turn_end`; see below). No role makes a structured call over a payload (`AgentRole._call` removed
2026-11-30, no caller); a graph role has no tool-less path (a reviewer without tools or a worker without its backend raises, a lead
without tools returns no report).

**The librarian is one research loop that exits only through `turn_end` (CLAUDE.md §2b).**
`LibrarianIOAgent.research` runs `_react` over a `LibrarianToolProvider`: `search_literature`
returns numbered hits (leads, not evidence); `read_paper(hit|path)` downloads a hit's PDF (its
`pdf_url`, then its full-text links), mints a **paper receipt** in the run's `ReceiptStore`
(`sources.receipts.mint_paper_receipt`: the receipt IS the PDF — a paper is cited, never
text-matched, human ruling 2026-09-24) and
**attaches the PDF itself** as a document, which `_react` keeps attached for the rest of the loop
so every vendor reads it natively — text, tables, equations, figures; a paper with no text layer is
refused as uncitable; `web_fetch(url|handle, offset)` mints a web receipt and pages the extract in
24k-character windows that end at a line break;
`text_search` searches the local knowledge base. The model writes a `LiteratureReport` with
`edit_report` and submits it with `turn_end`, whose validator refuses: no report; success with no
findings; a finding with no `support` or citing a handle this loop never opened; and every problem
the shared binding check (`provenance.check_bindings`) finds. A paper value must be an
**attribution** with its place, `{{lib:p3 "12.5 ± 3.1 days" Table 2}}` — unverified, and collected at
filing into `LiteratureReport.attributed_values` (`LibrarianToolProvider.attributed_values`, the
shared `PaperAttribution` shape), the list a person checks against the PDFs; a number typed outside a
citation is text (value boxes, 2026-11-28); the gaps' citations are checked like the rest. Reopening a document
returns its existing receipt, so a handle is stable for the run (and across a resume). Report
authoring and `turn_end` are budget-free; the budget is `librarian_react_loop_cap`. After filing,
each finding is appended as memory on the knowledge-base rows of the papers it cites. Nothing is
composed on the librarian's behalf: an unfiled loop raises `ReactBudgetExhausted`.

**Inter-LLM report authoring — `write_report` / `edit_report` (V-4, A7, B18).** Every analyst
report (worker→lead, lead→reviewer) is a per-round JSONL the agent ReAct-refines **through tools**,
so analysts keep their read-only discipline (the runtime writes; the agent never touches disk).
Both providers grow the pair when a `ReportWorkspace` is attached (`report_path` + `report_model` +
an append-only per-source figure `catalog`): the draft document's `# figures` lines (`{source,
index}` handles) are resolved against the catalog → the ordered `figures`, and the JSONL is
persisted. **`review_report` was erased (human ruling B18, 2026-10-18)**: an edit needs no full
re-read — each write/edit reply shows the changed lines and an outline, and a refused call shows
the draft whole, text only (in B9 live a worker called it 17 times, each attaching the whole
24-figure catalog, ~43k image tokens, $4.40 in one turn). What it alone provided now appears where
the thing first does, text only: a worker's tool result names every figure it produced with its
citable label (`[self:k] caption`, the sink's index, stable across calls); a worker's task lists
the labels of earlier rounds' figures (`your_figures`); the lead's task carries every worker report
whole (`worker_reports`) and every placeable figure by label, caption and receipt handle
(`figure_catalog`, merged with the image budget's not-attached list so a figure appears once; the
attached images captioned by label; `_receipt_scope` admits those figure receipts); receipts are named on every tool result; the librarian's refusals list the documents it
opened in the pass. Figures are cited, never attached directly: the resolver
(`resolve_figure_citations`) refuses an out-of-range / unknown-source handle and keeps a
doubly-cited figure once — **citation is the de-duplication**.
The worker's catalog is one source `"self"` (its produced figures, appended live during the loop
via `figure_sink`); the lead's is one source **per worker** (its cited figures), both append-only
across debate rounds *and* rework iterations (the agent instances persist), which is what closes
the "last-round-only figures" leak. Round files are `<role>_round<n>_report.jsonl`
(`sandbox.workspace.round_report_path`; `n` = the monotonic debate round). Both tools are
budget-free in the loop (report authoring, not evidence gathering); a loop that ends without an
`edit_report` write files nothing (`turn_end` refuses; nothing is composed on the model's behalf).

**The report is one text document, written like a file (A5/A7, human rulings 2026-10-18).** "Make
edit_report really an edit", then "copy Claude Code / Codex's design": the draft is one text
document with a `# <block>` header line per report field (`agents/report_edit.py`: the block tables
`ANALYST_BLOCKS` / `REVIEWER_BLOCKS` / `LIBRARIAN_BLOCKS`, `render`, `parse`). Two tools, the same for
every role: **`write_report{content}`** replaces the whole draft (Write); **`edit_report{old_string,
new_string, replace_all}`** replaces an exact match (Edit: `old_string` occurs once unless
`replace_all`). A call whose `old_string` is missing or ambiguous, whose result does not parse
(a duplicate header, text before the first header, a list line before its first `- ` item, a
figure line that is not a handle, a two-line `# status`, a typed block's line that is not a JSON
object its model takes) or does not validate, or (analysts) that places a figure the catalog does not hold, is refused with the reason
and nothing changes. The reply is the changed lines with three lines of context, numbered, plus a
one-line outline (`report_edit.snippet`, `outline`); a refused call shows the whole document
(`report_document`), text only (B18; A6: a round's draft starts empty). The stored report stays the Pydantic model, so `turn_end`,
provenance and the graph read it unchanged; a field left at its model default renders as an empty
block (`AnalystReport.summary` defaults to "" for that reason; `turn_end` refuses an empty summary).
Layout: a list item starts with `- ` and its further lines are indented two spaces; figures are
`- [source:index]` lines (the reviewer's `- handle`); the librarian's finding carries an indented
`support: lib:p1, lib:w2` line; the reviewer's sections and tables start with `## `.
**Typed blocks** (kind `jsonl`, row RC1, 2026-11-23): a block code reads field by field holds one
JSON object per line, parsed by Python's `json` and validated by the block's Pydantic model
(`Block.model`) at every write and edit (`report_edit.parse_jsonl`); a refused line is named by
block, line (its place below the header, blank lines counted), field and an example of what to
write (`Block.example`), and a field no two lines may share (`Block.unique`, compared stripped) is
named with the line that holds it first. Strict JSON: NaN, Infinity, a number beyond a float and a
key written twice in one object are refused. Rendering writes the same lines (`json_line`): a field
the line never wrote is left out, one written null is kept (an argument's `"default": null` is a
default of None, apart from no default), through the document, the coder's seed, the co-lead's view
and a saved version (`schemas.toolspec.TypedItem`). Under `author_chain`'s strict form every item
key is filled, so a null item value there reads as not written (`_unwritten_nulls`); a default of
None is written in the brief document. A tool
brief's typed blocks: `validation_data` (`ValidationDataset`), `proposed_checks` (`ProposedCheck`),
`arguments` (`ToolArgument`, kind one of the manifest argument kinds), `returns` (`ToolReturn`) and
`depends_on` (`Dependency`); the worker's `tool_request` uses the same types (`arguments`,
`returns`, `validation_data`, which may stay empty for the lead to complete from the catalog). It
replaced the `- STORE | BUCKET | KEY | VERSION_ID` record line and the `- kind: description` check
item, which read prose holding three `|` as a record. Each tool's description lists the role's blocks with one line of meaning each
(`report_edit.layout`), then the role's own text (`_ANALYST_EVIDENCE` and the figure rule for the
analysts — `self` for a worker, worker keys for the lead — or the workspace's `edit_description`).
Every tool description stays within 2048 characters (what an MCP client such as the Claude CLI shows
of it; stateless review AC): how `old_string` is written rides its argument's description, and each
brief's purpose and layout ride the `report` argument's (`_with_briefs`).

**Briefs on edges (row BR, CLAUDE.md §9.8, ruling 2026-11-04).** A brief is a report of the turn on
one outgoing edge, never a field of the result report: one type (`BriefType`: model, blocks, the text
fields whose handles its check reads, `receipted`) per kind of edge, `BRIEF_TYPES` — the worker's
`tool_request` (`AnalystToolRequest`, `TOOL_REQUEST_BLOCKS`), the lead's `what_to_probe`
(`ProbeBrief`), the reviewer's `follow_up` (`FollowUpBrief`) — and the lead's tool briefs `spec<n>`
(`TOOL_BRIEF`, `ToolSpec`, receipted). A report kind names the briefs its unit writes
(`units.definitions.ReportKind.briefs` → `ReportWorkspace.brief_ids`); `write_report(report=<id>)`
creates one, `edit_report` edits it, each checked by its schema on every write and by
its class's jobs at `turn_end` (row RC0: its handles, its records, a link's dependencies), locked by `turn_end`; only a tool brief is minted
(its commit receipt names it as parent; ruling BR Q1). The route rules stay with the result's
validators: `rework` needs a `what_to_probe` brief (`lead_turn_problems`), an assignment to a team a
`follow_up` brief (`reviewer_turn_problems(..., briefs=)`). A filed turn's briefs are the unit's
`filed_briefs` (`units.unit`); one write/lock/version path for every unit, and delivery by edge kind:
a graph edge hands the filed brief in the receiver's task as before (the debate: `tool_requests` to
the lead's cycle, the probe to every worker; the graph: the follow-up to the team assigned), a spawn
edge puts it in the parent's inbox (`units.spawn`). Step 6a (routes as per-seat `assign_to` over
children) unifies the two transports.

**The report form and its diagnostics (A1–A4).** One definition, stated in the role prompts, the
schema field descriptions and the block hints: `summary` a 3–5-sentence briefing; `findings` the
results, one item per result citing its receipts; `figures` the placed figures; `status` the
outcome. Notes on a saved draft: findings empty where `turn_end` will require them (a lead's
`rework` false, any other `succeeded`), and — ruling A2 — a **warning whenever the summary is
longer than the findings combined** (`report_shape_notes`), for a report that carries results.
`turn_end` shows the same warning (`report_warnings`, `execute_turn_end(..., warnings=)`) after a
refusal's fix line, or after "Turn ended." as "Your report is filed as it stands. Note for your
next report: …". Parameter markup in a text field is saved as text (ruling A1, "no special case"):
residual, a draft whose fields all sit in `summary` reads as an honest `failed` and is filed unless
another check refuses. `turn_end` refusals name the block and the fix: a worker's `succeeded`
report with no findings is refused (A4; a blank item is no finding, `_filled`); the lead's
no-findings refusal offers `rework` only while a round remains; the figure refusal names
`# figures` with an example line. The librarian's handle refusal says the document must be opened
in this pass (`captures` is per pass) with `read_paper` or `web_fetch`.

**The quick channel (`message`, E12, 2026-09-25).** Every graph seat — reviewer, librarian, lead,
workers — is on one `hitl.router.SeatRouter` (`units.wiring.attach_channel`), and `Unit._react`
composes the seat's channel (`guard.channel.Channel`, built by `roles.seat_channel`) beside its
provider's tools, adding: `message(to, text, attachments, kind)`
(`message_tool_def`; the `to` enum is the directory — every other seat, then `human` only when a
handler is wired), `view_receipt(handle)` (`execute_view_receipt`) and `wait_for_reply(timeout_s)`
(`execute_wait_for_reply`, budget-free). **`message` never blocks**: to a live seat the text lands
in its inbox (`RunControl`, drained at the loop's one boundary under A2's hold rule, rendered by
`InboxEntry.render`); to a seat that finished its turn it lands there and **resumes that seat's normal
loop** in the background (`Unit.resume` on the turn `_react` kept); to a seat that has not
started it waits; to the human the router awaits the handler in the background and posts the reply
to the sender's inbox. **Texts are informal**: none mints a receipt or widens a citable scope. Each
text renders as `[Message from X]` / `[Human steer]` / `[Reply from the human]` / `[Notice]`, the
receipts it names, and the address that answers its sender (`InboxEntry.render`). `view_receipt`
opens any receipt of the run (view is global, user ruling 2026-10-27), a paper as its PDF. The human's text is a nudge (never a
receipt); the files the human sends are the sender's receipts (`hitl.attachments`). The channel's
hook (`guard.channel.ChannelGuard`, by tool name) also holds `turn_end` while a seat this one resumed is still in its turn, and in a resumed turn
declares exactly the finished turn's tool set, refuses the tools that would re-file
(`edit_report`, the lead's cycle tools — the filed report is final) and accepts
`turn_end` without touching the report. The co-lead and the status monitor get no router, so
their loops are exactly `_react_loop`. The providers themselves carry no human tool.

**Lead authoring tools (`message` to `coder`, `submit_for_review`, `respond_to_review`).** These are
the unit's coding pipeline's (`units.pipeline.Pipeline`, row K4; `units/DOCS.md`): while the turn's
chain authors (`Chain.authoring_enabled`; declarations never shrink mid-conversation), the channel
adds the address `coder` to `message` (with an optional coder-only `mid_turn`; `CoderLink` built by
`Pipeline.coder_link`) and the pipeline's tools join the turn's read-only source as extra tools,
declared before its other extra tools (`react.CODING_PIPELINE_NAMES`). Every `_ChainDriver` below is
`units.pipeline.Chain` (re-exported as `roles._ChainDriver`); its open link is a `Group`. A text to `coder`
(`guard.channel.Channel._to_coder` → `execute_coder_message`, labelled `[Message from
analyst_lead]`) steers the live coder (the lead owns the plan, the coder executes).
`submit_for_review` (`execute_submit`) runs the CI pipeline (the gate), then, on a pass, the
provider-decorrelated co-lead review, and **commits on gate-pass ∧ review-pass**: the lead never
self-approves. The gate is a wall the lead satisfies only by messaging the coder; the review is
debatable (`respond_to_review`). Both drive the same `AuthoringSession` primitives as
`merge_flow.propose_and_pr`, bounded by the link's submission cap and `react_loop_absolute_cap`.

**The lead waits on its coder; it does not poll (`wait_for_reply`, 2026-09-24; renamed from
`wait_coder` by E12).** The coder runs beside the lead: a text to `coder` returns at once, **queueing** a
message for a working coder as its next turn (`mid_turn=true`, or any reply to an open coder
question, steers the running turn instead). While a coder is working, `wait_for_reply(timeout_s)`
(`execute_wait_coder`) parks inside the tool call on `AuthoringSession.wait_for_event` and returns
when the coder's turn ends (with its narration), a message reaches the lead's inbox (the coder's own
question arrives there as `[Message from the coder]`, as does a human steer — delivered by `_react`'s
drain), or the timeout passes. A timeout under `coder_wait_floor_s` is **raised** to it, never
refused; every return starts `[waited X of Y; coder working, Z into its current turn]`, the lead's
clock. `wait_for_reply` is free in every seat's loop. `submit_for_review` on a working coder waits
for it to stop (up to `coder_wait_max_s`) before the gate runs, and hands back a message instead of
gating. `_ChainDriver._open` wires the lead's `RunControl.steer_event(agent_key)` into each link's
session. A link whose coding program did not start (`AuthoringSession.start_failed`, step 6 K9
follow-up) is closed by the holder's next `wait_for_reply` or `submit_for_review` (`_close_unstarted`,
`execute_wait_coder(session, arguments, chain=None)`): the result says the coding program failed to
start, an infrastructure fault outside the coder's work, closes the link as `start_failed` through
the chain, runs no gate and counts no submission; `_read_coder_news` words the same failure the same
way.

**The lead's cycle (`LeadCycle`, §9.3; since row K4 `LeadCycle` holds only `rounds_left`, its chain
fields are the pipeline's `Chain`).** The lead's turn is **one ReAct loop with no stages**,
ending on `turn_end`, and **its report is its decision** — the same contract an analyst already
writes. It has exactly one form left: `author_chain` (`LEAD_FORM_TOOLS`), which is a *brief* handed
to a coding subagent, not a decision, and which does **not** end the turn.

*What this replaced, and why.* The lead used to state each decision by filing one of five forms,
and a filed form was a `terminal_tool`. While authoring, the only two forms it could file were both
whole-cycle terminals — so "this link is dead, try the next" was inexpressible. Slot 1 of the
2026-09-11 batch ended a whole analysis with **11 of 12 author credits unspent**; slot 2, from the
identical position, spent a debate round and a full worker rerun to say the same thing. Two of the
four retired handlers validated nothing anyway: they copied an already-validated report onto the
cycle and differed from each other by one field the report itself carries.

Four properties carry the design:

- **An empty chain is refused, with what to file.** `author_chain` takes the chain as one list,
  `links` (ruling 2026-11-30), with no `minItems` by ruling (DeepSeek's strict mode refuses it, and
  any unit on any vendor may hold the tool; a live lead filed an empty `minItems: 1` array straight
  through before strict mode, 2026-09-02), so the handler refuses an empty or missing `links`
  ("File at least one link: …"). The earlier split (a required `first_link` plus
  an `additional_links` tail) held the link object twice in one strict schema and crossed
  Anthropic's cap of 16 union-typed parameters per request (LV6, 2026-11-30: 26).
- **Every question carries its own description.** Each field's prose is read from the Pydantic
  `Field(description=...)` of the model it validates back into, so the worker's view and the
  lead's view of one object cannot drift, and no field is filled blind — a `#` comment never
  reaches JSON Schema, which is the defect behind the $19.43 run.
- **Declarations never shrink.** `Pipeline.extra_tools(enabled)` declares the authoring tools for
  the whole turn the chain is enabled in, never on a live session, so opening and closing groups per
  chain link never changes the declared set (the 2026-07-29 `Tool reference … not found`
  run-killer).
- **The chain advances on a tool result.** `Chain.advance_chain` — wired by `Pipeline.begin`,
  which owns every session and every git operation (§9.9) — closes the finished link and opens the
  next, returning the sentence the lead reads. That is what lets ONE loop span a whole chain: a
  dead link is a sentence in the conversation rather than the end of the turn.

**`turn_end` is the door (`lead_turn_problems`).** `edit_report` stays permissive so a partial
write mid-turn is legal; completeness is checked once, here, and a rejection is an `is_error` that
puts the model back in its loop with its tools. It refuses: no report written; `rework` without a
probe or a rationale, or with no rounds left (the cap named); a conclusion with no findings; a
cited figure whose file is not on disk; and a coding session still open. Conditional
required-fields is deliberately *not* expressed in the schema — it is not portable across the six
vendors, and a schema that refuses a legal intermediate state fights the write-freely contract.

**One report class, two surfaces.** `AnalystReport` carries the lead's `rework` / `rationale`, and
`ReportWorkspace.prose_fields` + `status_values` decide which a role is offered — the worker's
surface omits the decision fields and `needs_human`; each role's brief is a report of its own
(above). The alternative, a subclass per role, would have
widened `status` in a subtype so anything typed as the worker's report could receive a value the
worker may not file.

`LeadCycleOutcome` is what `run_cycle` returns: the report (the decision), plus the authoring
bookkeeping (`decision` = the brief written, `authored`, `committed`, remaining `author_budget`)
the caller needs to reload discovery and rerun the workers. `report=None` means the lead never
wrote one, which the caller treats as the failure it is — nothing is composed on its behalf ([F6]).

When a `RunMonitor` is injected, role wrappers record high-chatter input,
parsed output, raw model content, attachment counts, and errors. These records
are for human inspection only and are never fed back into runtime prompts. Model-backed
role events include the configured model string in monitor payloads, and each
ReAct tool result gets a compact monitor event (tool name, ok/error status,
result character count, and figure count) before the iteration summary.

Critical: **runtime LLMs never see `CLAUDE.md` or any `DOCS.md`**
([CLAUDE.md §4](../../../CLAUDE.md#4-claudemd-and-docsmd-are-build-time-only)).
Only the file in `prompts/` plus task data goes into the model.

Current role capability surfaces:

| Role | Tool surface | What "one task" means |
|---|---|---|
| Librarian I/O | `LibrarianToolProvider`: arXiv/ADS/web search, full-text reading of papers and pages (each minted as a receipt), local text search, `write_report`/`edit_report`/`turn_end`. | One research pass: a `LiteratureReport` whose findings cite, by handle, the documents it read. |
| Local retrieval | Pure-Python `text_search_paths()` over SQLite. | No runtime LLM role; returns local paper paths for reviewer attachments. |
| Analyst worker | `SandboxToolProvider` over the declared toolkit's manifest tools in a persistent REPL per environment, the builtin shell server's `bash_exec` / `list_dir`, `list_env` / `use_env`, `read_file`, `web_search` + `web_fetch`. | Runs the analysis tool chain inside `analyze()`, then files a grounded `AnalystReport` with its figures. |
| Analyst lead | `ReadOnlyToolProvider` over run artifacts, papers, and `research_toolkit`; `web_search` + `web_fetch`; `catalog_query` over the stores it holds a reader login to; the coding pipeline's tools (`units.pipeline`, row K4): `author_chain` + `submit_for_review` / `respond_to_review` and `message` to `coder` when a `LeadCycle` authors. | One cycle: investigate, triage the tool request, drive the coding chain, judge, and file through `turn_end` the report that is the decision. Also answers author questions. |
| Analyst co-lead | `ReadOnlyToolProvider` over the **toolkit worktree** (`include_text_search=False`) + `web_search` + `web_fetch`. | Provider-decorrelated **code review** of one authored tool: brief-match, Layer-B check adequacy, no-fabrication second pass, subtle bugs (§9.3 step 4). |
| Reviewer | `ReadOnlyToolProvider` over run artifacts, figures, papers and the toolkit (to read tool source and `TOOL_MANIFEST`), plus `read_paper`, `text_search`, `web_search` + `web_fetch`. | Routes (`assign_to`), reviews, requests capped rework, and files the report to the human. |

**Session history lives in the run ledger (`agents/history.py`, B1, 2026-10-18).** Every ledger
event that adds to a conversation carries `data["history"]` (`HISTORY_KEY`), a part naming what
it adds: `turn_start` (a fresh turn id, an optional `base` — an earlier turn of the same actor and
the view applied to it, with the count of seed messages it supplies — the seed messages after the
base as `seed_json` (figures ride their messages), the task's receipt handle: worker, lead,
reviewer),
`user` (an appended user message: steer, inbox text, grace notice, the silent-turn nudge recorded
as `*.nudge`), `model` (one returned turn whole on `*.model_turn`, level 9, as `response_json`:
prose, thinking, tool calls with their provider fields — `bytes` tagged as base64 — plus
`in_history` and the declared tool set: `tools_sha256` on every call, `tools_json` whenever it
changed within the turn), `tool_result` (on the existing `*.tool_result`
event: the figures with their receipt handle and full reference, the documents, the call's
`result_receipt`), `results_end` (on `*.tools`: the batch closes into one tool turn; `suffix` is
the grace countdown) and `rewrite` (on `analyst.tool.compacted`: the lead's link cut, replayed
with `_compact_coding_span`; on `*.compaction`: a compaction record (`op: "compact"`, version 2;
an older ledger's segment boundary is replayed too), replayed with `compaction.apply_compaction`). Messages and turns are JSON strings inside
the part because the ledger sorts each line's keys, and a resend must keep a tool call's argument
order. The turn id is fixed before the loop (`_react`, `resume`, and `run_cycle`, which hands it to
its `_ChainDriver`) and every part names it, so a background resume beside a new turn of the
same seat never interleaves; a resume that ends unfiled still becomes the base of the next.
`history.rebuild` / `turns_for` /
`conversation` read an actor's turns back from the JSONL file (or a chatter-10 monitor's memory)
and give, per turn, the conversation as it ended and every model call's input (messages,
documents); a part naming an unknown turn, a base the ledger
lacks, a base of the wrong length, a results batch that does not answer the model turn before it,
or an in-memory monitor below chatter 10 raises `HistoryError`. A resumed turn records its kept turn as
its `base` (verbatim) and nothing again. Tests: `tests/test_history_ledger.py` (the rebuilt input
of every call equals what a recording model was sent, for a worker turn with steer, nudge, grace,
figures and documents, a resume, an unfiled resume then another, two loops of one seat at once,
and the lead's compaction; the recording model keeps deep copies of the objects it was sent and
the key order of every argument and provider part).

**Every graph seat is one session across its turns (B2, human ruling 2026-10-18).** The worker's
`analyze`, the lead's `run_cycle`, the reviewer's `review` and the librarian's `research` open
with `Unit._history_seed()`, then that turn's own task. **Within a turn a conversation only
grows at its end** (ruling B6): no client-side edit of earlier content mid-turn, the system prompt
and tool list fixed. **At a turn boundary** the earlier turn is compacted by the same mechanism as within a turn
(B5b, `harness.context.history_seed`): the seat's latest turn rebuilt from the run ledger (this
run's rows only; `compaction.earlier_turns`, with the tools its last call declared) becomes ONE
compaction message — the first task word for word, the exchange with the human, other members'
texts, what the runtime holds, the fork's progress and reasoning (the fork reads an earlier turn of
at least `compaction_cold_min_tokens`; a smaller one is compacted by code alone) and a stub of every
tool output naming its receipt — carrying the newest figure sets within the image budget (B4). No
earlier assistant turn is replayed, so no earlier thinking, reasoning item or tool-use block is sent
again on any provider, and the tool list may change between turns. The seed is
`[system, compaction message, task]`; the new turn records `base` (`view: "compacted"`, count 0,
`compaction` its number), its `seed_json` holding the whole seed. No ledger (no monitor, or a monitor without a JSONL below
chatter 10: `*.history.unavailable`) or a ledger that does not rebuild (`*.history.unreadable`,
level 1) means a fresh seed. A resume continues its kept turn verbatim (the same turn); a fresh
turn that ends unfiled drops the kept turn. The reviewer's continuing session is handed only this
turn's report (ruling B7). memory.md is retired: nothing writes or reads it, and a file planted in
an agent's folder never reaches a prompt. The co-lead, the status monitor and the benchmark's
`drive_authoring` stay single-turn.

**Earlier tool outputs (B3).** A turn boundary carries earlier tool outputs as the compaction
record's call stubs (`harness/DOCS.md`). The older index view (`history.index_outputs`, one line per
output naming its receipt; `INDEX_KEEP_CHARS` 300, `INDEX_HEAD_CHARS` 1,500) remains for rebuilding an
older ledger's turn whose base was recorded with `view: "indexed"`. `view_receipt` takes
`offset`/`limit`: a text receipt longer than `_VIEW_TEXT_CAP` (20,000 characters), or any read
passing either, comes back as numbered windows of at most 20,000 characters naming the next offset;
a line over 2,000 characters is split into rows so every character is reachable, and an offset past
the end says so.

**The image budget (B4 at the turn boundary, `harness.context`, re-exported by `agents/images.py`).** Within a turn every figure
rides every later call, unchanged (ruling B6): the turn's first-call figures (`images=`) are
attached to its task message (`ModelMessage.figures`), so they stay at the same place on every call
instead of riding the first call only, and every image is fitted to the provider's strict edge
(2000 px on Anthropic) from its first send. At a boundary `images.keep_newest` picks the figure
sets the transcript carries: all while they fit `IMAGE_BUDGET_TOKENS` (40,000), else the newest
whole sets within `IMAGE_LOW_WATER_TOKENS` (20,000; rulings B3 — no set exempt — and B8), and the
same by count (`IMAGE_BUDGET_COUNT` 40, down to `IMAGE_LOW_WATER_COUNT` 20); each image
costed at `⌈w/28⌉·⌈h/28⌉` after the provider's downscale, at most `MAX_IMAGE_TOKENS` (4784). The
rest are named by handle in the index lines; a task message's figures are named by their receipts
too. Documents (PDFs) are outside this budget; the adapters' byte and page ceilings bound them.
**A turn's task attaches each figure once per session (R7).** The worker's peer figures and the
lead's accumulated figure catalog pass through `Unit._task_figures`: deduped by hash and, in a
continued session, stripped of every figure the seat's ledger turns already carried
(`_session_figures`, set by `_history_seed`); the set is then bounded like a boundary's (all within
40k image tokens, else the newest within 20k, one set per figure), and every figure left out is
named by receipt handle in the payload (`peer_figures_not_attached` / `figures_not_attached`).

**Bounds within a long turn (B5b, user rulings 2026-11-19; the record layout B5c, user rulings
2026-11-20; the mechanism in `harness.context`, the role's side in `agents/compaction.py` through
`context_host`).** One compaction mechanism, ours, for every seat and every vendor; provider server
compaction is off (`models/DOCS.md`). It compacts ALL rounds, the latest included, into ONE record
(`harness/DOCS.md` for its blocks): Pinned (the first task and every human ruling, tagged),
Milestones, ONE time-ordered conversation thread with the human and the team, the coding links
(closed: code facts from the ledger's rows (`seat_links`: `coder.session_start`, `gate.result`,
`review.result`, `commit`, `analyst.tool.link_record`; an older ledger's from `analyst.tool.authored`
and the cut's outcome, marked inferred) with the lead's own summary; open: `open_link_record`, a fork
of that link's conversation only), where the work stands and how the work got here (the fork's),
the call stubs tagged `[r t @time]`, the paper digests, and the resume line naming the report
copies' folder; the conversation becomes `[system, task, record]`, ending on a user turn. Tags come
from the seat's ledger (`seat_timeline`: each turn's recorded place, each call, result and text
shown). **The fork** is the seat's own model over its unchanged live conversation (`fork_call`: the
compaction instruction `prompts/session_compactor.md`, then the tag index, appended; the tools its
last call declared refused with `tool_choice="none"`, `CompactionSections` through native
structured output, `cache_prefix`); code checks the answer (`check_sections`: every handle a receipt
of the run, a typed number left as text; the harness marks unknown tags), marking problems in
place; one retry for a missing section, else a code-only record. **When:** forced near the window
limit (window − min(max output, 20k) − 13k) or by media pressure (R3, `_media_trigger`); when the
cache is already cold (idle past `compaction_cache_ttl_s`, or a key rotation) and the prompt is at
least `compaction_cold_min_tokens` (a cold-cache compaction waits while the lead has a coding link
open; a forced or media-pressure one runs, user ruling 2026-11-20); at a turn boundary; at least one
round between two compactions. **A compaction mid-link:** the open link is written into the record by
a fork of its own conversation; `loop_hooks.Segments` passes `rebase`, so `_ChainDriver.rebase`
re-anchors `mark` on the record and the link's conversation (`link_from`) starts after it; when the
link closes, `_compact_coding_span` keeps the record and replaces what follows it with the outcome
(one user message under `compaction.LINK_OUTCOME_HEAD`, classified with the coder's texts so the next
compaction folds it into the link record); a later link's cut finds the same anchor and stacks
every outcome of the turn. Each compaction records its trigger, the per-class sizes before and after, the window
share freed and the fork's attempts (`*.compaction`), and the next call's cache tokens
(`*.compaction_cache`). Recorded as a `rewrite` part (`op: "compact"`, `version` 2) the rebuild
replays (`compaction.apply_compaction`, both shapes). **Where each turn sits** (B5c): every turn
start records its `pass` (the graph's pass of its team: `reviewer.review.start`,
`librarian.literature.start`, `analyst.consensus.start`), its `round` (the analysts' debate round,
each rerun after a commit counted too), the seat's own `seat_turn`, the turn a resume continues
(`resume_of`, which keeps that turn's place) and the local zone (`tz`, `utc_offset`)
(`loop_hooks.turn_place`, `history.turn_places`; an older ledger's places are inferred and marked
`~`). **Every coding row names its link** (B5c): the session's monitor stamps `link` and `brief_id`
on every row it records (`merge_flow.LinkTagged`, filled at `_ChainDriver._open`), the lead's calls
that drive the chain carry them on their `tool_result` line (`guard.channel.CoderEvent.wrap_tool`),
and each closed link's record is a ledger row (`_ChainDriver._record_link`:
`analyst.tool.link_record`). **The lead's coding
links are segment bounds** (B14 (c)): a link closes inside the tool call that ends it, and at the
next complete tool round `_ChainDriver.apply_cut` keeps the conversation up to the opening call
word for word, rewrites its answer to the outcome — every link closed this turn, one record each,
oldest first (B5b: a later cut no longer overwrites an earlier link's record), plus what the closing
call answered, then what code restates — and removes the link from the end; `close()` applies the
last one after the loop. A link's narrative is the lead's own fork (`_narrative_for` →
`compaction.link_narrative`, `LinkSummary`: its live conversation with the closing call answered by
a placeholder, the tools its last call declared, checked like a compaction's); the facts beside it
are code's (`_outcome_for`). **What code restates (C4):** the seat's exchange with the human word for word
(`AgentRole.human_exchange`: every text it sent the human and every human text it was shown,
recorded at the inbox drain and by the channel's `message` to the human (the seat hands it
`_note_human`), started from the ledger's `channel.message`/`channel.reply` events by
`history.human_exchange` for a seat in a new process; labelled as direction to follow, never a
receipt), and for the lead its chain (`_ChainDriver.state_text`: each brief's tool, state — running,
committed `<sha10>`, ended uncommitted, never attempted, queued — any patch its close saved, version,
lock (in words) and receipt; the credits left; the briefs of earlier cycles as they ended), in every
compaction record and after `compaction.RESTATED_MARK` at the coding-span cut. A human
text is kept in the exchange when it is shown, so one put back unshown (D5) is kept once; a new
process restores the exchange from the ledger — what the seat sent the human
(`channel.message`) and every human text it was shown, steers included (the injection records) —
and the lead its earlier cycles' chain lines (`analyst.lead.chain_state`, recorded as each cycle
ends; `history.chain_states`); `_chain_driver` is released even when the driver's close raises. A record is a message, never a
receipt, so it grounds nothing; a paper or figure leaves with the round that opened it and is named
by its receipt in the call stubs, to reopen with `view_receipt` or `read_paper`. The media trigger
fires only when what a compaction keeps is below the line (`media_trigger(kept=)`); the token
estimate counts an opened PDF at 3,000 tokens a page. Safety net (ruling B6.5): a provider 400 "bound to a different conversation" makes the
Anthropic adapter strip thinking from the named message to the end and retry once
(`*.thinking_dropped`).

**Report validation jobs (`report_jobs.py`, row RC0; user rulings 2026-11-23).** Every report a
unit writes is judged by its class's jobs (`guard.jobs`): the classes and their ordered job names are
`orchestration.yaml`'s `report_jobs` (ruling 3: configuration, bound to the run at its launch and
recorded on `run.start`, which a resume binds; a unit definition names none, so no definition drops or
changes a class's jobs; launch refuses a class without its required jobs or with a job written for
another kind). A class is a result report kind
(`worker_report`, `lead_report`, `reviewer_report`, `literature_report`), a brief kind
(`tool_request`, `what_to_probe`, `follow_up`, `tool_brief` for a chain link) or the co-lead's
`verdict`. The checks live beside their subject and are named in `report_jobs._jobs()`:
- `parse` — `report_written` (`NO_REPORT`; every class but the verdict, briefs and `job` included:
  each text the report holds, `written_texts`, with no ⟦ or ⟧ outside a quote's span, `reserved_written`,
  each named by field and line:col), `verdict_written` (the same over the verdict's texts); at a write
  the editor's own parse (blocks, lines, the model) runs before any job, and the note after an
  accepted write (`preview_problems`) runs the parse, resolve and evidence jobs.
- `resolve` — `figures_in_catalog` (write), `figure_files`, `citations_resolve` (each citation names
  a receipt of the run that reads as written: absent handle, changed bytes, a reference reaching no
  single value, a quote not found, stray markup), `librarian_support`, `brief_handles`,
  `brief_records` (each `validation_data` record is a version the store holds, read through the unit's
  `store_records` view, a record of a product the human retired refused in the store's words,
  `store.records.RetiredText`; a unit with none reads nothing; a store that does not answer once its admin
  client's retries are spent raises `store.records.StoreUnreachable`, a `harness.loop.RunIncident`: the run stops,
  ruling 5), `depends_on_links` (write), `depends_on_tools` (a `{"tool": …}` names a tool committed to
  the unit's pipeline target, `turn.pipeline_target`, its seat's grant or, before a submission, the
  session's; `toolkit_contract.committed_tools`; a tool named with no target raises).
- `evidence` — `citations_evidence` (the producer rule, the citable scope, flags, paper locators, a
  quote from a text the tool declares and never its log; a number typed outside a citation is text,
  value boxes 2026-11-28); `citations_lineage` (value boxes row 6, required of every result class and
  the answer, right after `citations_evidence`): each citation in the evidence box
  (`provenance.boxes.box_of`), and each figure and receipt table the reviewer's report shows whose
  receipt is unflagged toolkit evidence (`_shown_receipts`; main's call D2 on row 7), has a chain that
  reaches a store object (`boxes.lineage` over the run's whole store); one that reaches none is
  refused, unless every call on its chain took only chosen inputs (a choice, user ruling 6), named as written (`{{h#/p}}`, `{{h "…"}}`, `Figure k, {{h}},`, `Table k, {{h}},`) with the
  fix (run the tool on a store record, or on a result of a call that read one, and cite what it
  returned). It reads the citation pass's bindings (`report_citations`) and the receipts the pass read
  (`_citation_lookup`: the workspace's `receipts`, the reviewer's `turn.lookup`, the librarian's
  `scope`; a pass holding citations with none is a `RuntimeError`, a harness fault). A run launched
  before the job recorded lists without it, which `resolve_classes` refuses, so it is refused at resume
  (no `LEDGER_FORMAT` change).
- `route` — `worker_rules`, `lead_rules`, `reviewer_rules`, `librarian_rules`, `verdict_rules` (ruling
  2: an approval requires `checks_adequate: true`), `bound_name` (write).
- `render` — `reviewer_render`, run only once every other job of the turn is clean (the brief's too).
**A job and its answer (row RC2; CLAUDE.md §9.8).** Two more classes: `job` (`brief_handles`,
`brief_records`), the brief one unit asks another with `ask` (`react.JOB_BRIEF`, id `job`, model
`schemas.JobBrief`, blocks `report_edit.JOB_BLOCKS`: `question`, `wanted`, `start_from` JSON lines naming a
receipt `{"handle": ...}` or a store record), judged once at the ask by both stages; and `answer`
(`report_written`, `citations_resolve`, `citations_evidence`, `citations_lineage`, `answer_rules`), the asked unit's
`schemas.AnswerReport` (`report_edit.ANSWER_BLOCKS`: `status`, `answer`, `findings`; `ANSWER_REPORT_FIELDS`,
`ANSWER_STATUS_VALUES`, `ANSWER_DESCRIPTION`; `answer` is a claim field of `_CLAIM_FIELDS`). Their problems
are listed under `job · <job>:` and `answer · <job>:` (`report_jobs.report_label`, `guard.jobs.NAMED`).
`answer_rules`: `succeeded` holds the answer or a finding; `failed` says why under `# answer`.
**A task brief (row 6a N).** Class `brief` (`report_jobs.TASK_BRIEF_CLASS`; `report_written`, `brief_handles`,
both required): the whole task `spawn` and `rebrief` hand a child (`react.TASK_BRIEF`, id `brief`, model
`schemas.TaskBrief`, one text block), judged once at the call by both stages (`units.spawn.Spawner._judge_brief`);
the child is handed the text as written; its problems are listed under `brief · <job>:`.
`brief_problems` reads a typed line's `handle` as a citation of it; `brief_records` checks the records of
`validation_data` and of a job's `start_from`. Each role's `_brief_turn(payload, answer=...)` writes a
job's answer on its own tools and scope (`roles`), moving none of its counters or side outputs;
`cited_receipts` reads an answer's `answer` and `findings`; `seat_channel` hands the seat's ask right;
`react.ASK_TOOL` / `ask_tool_def(peers)`.
The citation pass is one `check_bindings` walk whose problems are tagged `resolve` or `evidence`
(`BindingResult.jobs`), computed once per pipeline run (`report_citations`, `UnitTurn.memo`). The
named validators (`worker_report_problems`, `lead_turn_problems`, `reviewer_turn_problems`,
`LibrarianToolProvider.turn_problems`, `turn_brief_problems`, `verdict_problems`,
`report_provenance_problems`) stay as readers of one report's pipeline, returning its problems' texts.

## Interfaces / Contracts
Prompt loading:
- `load_prompt(role, root=None, runtime=None, tools=()) -> str` loads `prompts/<role>.md` — for a unit role
  (`UNIT_ROLES`: reviewer, librarian, worker, lead; the overseer, in `UNIT_PROMPT_ROLES` beside them, reads its
  own file alone) `prompts/conventions.md` first, then, for a unit
  on another agent runtime than ours (`runtime`, its member's package; ruling (b) 2026-11-22), that
  runtime's tool-name note `prompts/runtime_<package>.md` when it exists (`runtime_filename`), then
  the role's file (`CONVENTIONS_FILENAME`) — strips each, and raises `ValueError` if any references
  a build-time governance filename. `AgentRole.__init__` resolves the model before the prompt, so a
  unit's default prompt reads its member's runtime (`Unit._default_prompt`).
- `prompts_dir(root=None) -> Path` returns the prompt directory, allowing tests to
  inject a temporary prompt root.
- `PROMPT_FILENAMES` maps runtime prompt roles to their Markdown filenames, including
  the Phase-2 `coder` prompt used by `merge_flow`.

Role wrappers:
- `ReviewerAgent.review(request, *, arrived="request", literature=(), literature_receipts=None,
  report=None, previous=(), human_nudges=(), human_files=(), budgets=None, human_attended=False,
  render=None, failure=None) -> ReviewerReport` — one reviewer turn as ONE ReAct loop
  whose only exit is `turn_end` (`require_terminal=True`, §2b). The reviewer writes its report with
  `edit_report` (surface `REVIEWER_REPORT_FIELDS` over `ReviewerReport`, description
  `REVIEWER_EDIT_DESCRIPTION`), reads papers with the shared `paper_tools.PaperReader` under source
  `rev` (via `extra_tools`: the PDF itself attached, quotes checked against its text layer, one
  handle per paper across roles; `open_paper` is not declared for it), and `turn_end` runs `reviewer_turn_problems` — including render +
  compile of a report to the human through `render` (a `ReviewerRender`). The payload names what
  `arrived`, the budgets (`_review_instruction`), and — on its first turn, or with no ledger to continue
  from — its own earlier reports (`_earlier_report`), every literature report so far and the
  latest analysis report; a continuing session (B2) is handed only the report that arrived this
  turn (ruling B7), the history carrying the rest; the human's nudges (reply text,
  guidance only) and files (`_human_file`). Its scope is a `ScopedLookup` over the run's store: its
  own `rev:` receipts, the request (`input:hN`, minted via `store.mint_input`), the human's files
  (`input:`), the librarian's receipts across passes, every handle the lead's report cites and the
  lead's figures (matched to receipts by hash), with their ancestors; what it admits beside its own
  comes from `reviewer_admitted_receipts`. Requires `tools`, `receipts`
  and `report_dir` (the runtime sets all three, `units.wiring.wire_unit`); raises
  if the loop ends without an accepted `turn_end`. One JSONL per turn, `review{n}.jsonl`, beside
  the ledger (`sandbox.workspace.report_record_path`), out of every role's reach.
- `LibrarianIOAgent(*, sources=None, storage=None, model=None, ...)`. `sources` defaults to
  arXiv, NASA ADS and Tavily web; `storage` to `Storage()`. Attributes the runtime sets:
  `report_dir` (its working folder; per-pass `literature_pass{n}.jsonl` beside the ledger via
  `report_record_path`), `agent_key`, and
  `receipts` (the run's one store, `ReceiptStore.for_run(run_dir)`; unwired, it takes
  `for_run(report_dir)`, so no second instance ever opens one directory).
  `last_receipts: dict[str, Receipt]` — the documents the last pass opened, by handle.
- `LibrarianIOAgent.research(request, *, follow_up=None) -> LiteratureReport` — one research
  loop (above). `follow_up` is the text of the reviewer's `follow_up` brief, handed with its version
  hash (`follow_up_version` in the payload). Returns the report
  the librarian filed through `turn_end`, or raises `ReactBudgetExhausted`.
- `AnalystWorkerAgent(*, sandbox=None, registry=None, ...)`.
  `AnalystWorkerAgent.analyze(task, *, peer_reports=()) -> AnalystReport` runs the
  inner ReAct loop over a `SandboxToolProvider` (when `sandbox`+`registry` are
  attached) — chaining toolkit/MCP calls to completion — then **writes the report via
  `edit_report`** (V-4), citing figures from its append-only `self` catalog by index; the
  persisted report is read back. `last_tool_results` exposes the loop's `ToolResult`s for the
  consensus peer summary. Without a sandbox and a registry it raises before any model call (ruling
  Q3, 2026-11-21); a loop that ends unfiled returns a `failed` report stating so, composing nothing
  (F5d). `agent_key`/`report_dir` (set by runtime) name its catalog source + report folder.
- `AnalystLeadAgent.run_cycle(task, reports, *, sources=None, rounds_left=0,
  toolkit_root=None, worktree_base=None, direct_branch=None, colead=None, human_handler=None,
  coder=None, allow_correlated_review=False, tool_requests=None) -> LeadCycleOutcome` — **the lead's
  whole turn** (authoring offered on every cycle while its seat holds the grant and a toolkit root is
  given, CLAUDE.md §9.7 Kind B; its credits the target toolkit's pool, `units.pipeline.ToolkitQueue`, row K5;
  the cycle's instruction names the credits left), one
  ReAct loop over one conversation, **with no stages**, ending on `turn_end`. It investigates,
  optionally briefs a coding chain, drives and submits each link, writes its report, and ends.
  **The report is the decision** (A3): `rework=true` sends the analysts back, `rework=false` makes
  it the analysis result. This conversation declares no output schema at all.
  - **`author_chain` is a brief, not a terminal.** Filing it writes `cycle.brief` and opens the
    first link's session; the turn continues. Before A7 every action open while authoring ended
    the whole cycle, which is how slot 1 finished an analysis with 11 of 12 author credits
    unspent.
  - **Each link is a brief report of the turn (C3, ruling Q3).** `execute_author_chain` files one
    `BriefReport` per link into `units.pipeline.Chain.briefs` (ids `spec1`, `spec2`, … in filing order; the
    lead's `ReportWorkspace.briefs` is the same dict) and appends the ids to `units.pipeline.Chain.queue` after
    any links still waiting (ruling (a)); with a link running it only queues. `edit_report` /
    `write_report` take `report` (default `result`, the lead's report; the tool briefs are offered
    with authoring on, `specs=True`) and edit a brief as a
    `TOOLSPEC_BLOCKS` document (`_edit_brief`: schema on every edit; `proposed_tool_name` and
    `target_domain` refused while a session is bound, ruling (b); a locked brief refuses). The
    driver opens links from the queue and binds each session to its brief by id
    (`session.brief`, `brief.bound`); `_ChainDriver.index` is gone, so a later chain opens its own
    links (C5). `outcome.decision.tool_specs` lists the attempted briefs in opening order, aligned
    with `outcome.authored`, each as locked at its link's end (the version the attempt was given),
    then the unopened ones (`_chain_decision`). A link is filed as its brief document reads it back
    (`_as_brief_value`: a value the document would change or refuse, such as a text line written
    as a '# ' header, is refused at filing by field; surrounding whitespace is normalised); a
    typed block's line is one JSON object (row RC1). A link's `depends_on` names only an earlier
    link of its chain (`depends_on_problems`: at `author_chain` filing, against the ids the filing
    assigns, and on every edit, against the turn's chain; a committed tool by name is taken as
    written). A brief's
    version hash is the sha256 of its document, so the reviewed version is its receipt's bytes. A
    link that ends uncommitted — its submissions spent, or its session never opening — locks its
    brief as the attempt was given ("link_end", ruling 2026-11-04), so an edit is refused saying
    its link ended. Each submission and rebuttal runs the brief's validator before the gate or the
    review (`_brief_unready`, `units.pipeline.Chain.brief_viewable`; nothing is spent on a refusal), since a
    commit locks it. A brief locks at its link's commit (`AuthoringSession.commit`), at its link's
    end, or at `turn_end` (a link never attempted; a queued brief no link can open any more —
    no credit left, or the chain stopped — is `stranded` at once, its validator then waived, and
    an edit says so, ruling C3c); when it locks it is minted once
    (`mint_brief`: kind `result`, produced by `toolspec`, "a tool brief", never evidence), so
    `view_receipt` shows it, and the commit receipt names it (`toolspec`, parent) and the version
    the co-lead reviewed (`toolspec_sha256`).
  - **`turn_end` validates and locks every report of the turn (ruling Q3, every unit).** The
    lead's validator adds `turn_brief_problems` (each unlocked brief's `brief_problems`: handles
    only, no number grounding); an accepted `turn_end` runs `execute_turn_end(lock=…)`
    (`guard.report`, B1): `lock_turn_reports` sets `ReportWorkspace.locked` and locks and mints every brief, for the
    worker and the reviewer too, and the librarian's provider locks its report the same way; a
    locked report refuses `write_report`/`edit_report`.
  - **The chain advances on a tool result.** `_ChainDriver.advance` (wired to
    `units.pipeline.Chain.advance_chain`) closes the finished link — committed, or its review submissions
    spent — records its `MergeFlowResult`, and opens the next, returning the sentence the lead
    reads. Every commit advances: a direct approval in `_submit_now` and a persuaded rebuttal in
    `execute_respond_to_review` (which takes the cycle for this) both land through
    `_commit_and_advance`, the one commit tail (commit, environment note, `_advance`), each with
    its own headline. A link whose submissions are spent is told the session's commits
    (`session.commits`, tool → SHA) or that it did not commit, and, when the close reset
    uncommitted work, where the patch was saved (`session.reset_patch`); both are read after
    `_advance` closed the session. In a cycle a commit always advances, so a spent link has no
    commits and the patch is named; outside one (`drive_authoring`, which closes its session
    later) a spent session may list its commits and names no patch. A reset that failed is said
    as such: the toolkit tree may still hold the work, and the patch is named when one was saved
    (`session.reset_failed`, C2b). A session whose close raises (`_ChainDriver._close_current`
    records `analyst.tool.close_failed`) is told in the closing call's result, with whether the
    toolkit tree is clean (`pending_changes()`), and the chain goes on to its next link (which
    opens only on a clean tree), so a commit that call landed keeps its receipt; the session
    moves from `run_control.authoring_sessions` to `run_control.unclosed_sessions`, which the run's
    teardown closes again (C2c). A next link that cannot be opened is named in the same result,
    with why and whether it used an author credit (C2c; a `connect()` that raised used none, row K5); a dirty-tree refusal
    (`ToolkitBranchUnclean`) is one fixed sentence ("the toolkit tree still holds uncommitted
    changes", the refusal's own text stays in the ledger) and stops the chain: `_ChainDriver.blocked`
    answers every later advance, a new brief included, with no link opened and no credit spent
    (C2d). Since the K9 follow-up `connect()` only records the session's start (the coding program
    starts on the background seed turn, `CodingPipeline.start(brief)`), so a program that does not
    start opens its link and closes it as `start_failed` at the holder's next wait or submit (above);
    a session whose `connect()` still raises in `_open` is closed before the refusal is handled;
    if that close fails, or a cancel (a /stop) lands during `connect()`, the session goes to
    `run_control.unclosed_sessions` for the bounded teardown instead (C2d). A reset whose patch could not be saved is
    said as such ("cleared from the toolkit; saving them as a patch failed",
    `session.reset_save_failed`). `execute_respond_to_review` answers a working coder with no
    blocking wait as `execute_submit` does. `execute_respond_to_review` waits for a working coder
    and its narration leads every outcome (`_respond_now` is the review/re-gate/commit half), as
    `execute_submit` does with `_submit_now`. The submission cap is per link, because each link
    is its own session. When the chain runs out it says so and points at `edit_report` +
    `turn_end`. Every
    session lifecycle and every git operation stays in Python (§9.9); the model asks for the next
    link, it never builds one.
  - **`turn_end` validates** through `lead_turn_problems` (above): no report, `rework` without a
    probe/rationale or with no rounds left, a conclusion with no findings, a cited figure whose
    file is missing, a coder still running. A refusal is a correction, not a finish.
  - **The coding span is compacted** per link (`_compact_coding_span`): the call that opened the
    session keeps its answer, and that answer is rewritten to the link's outcome — code-owned
    facts (status, commit sha, submissions spent, credits left) around a summary the lead's own
    fork writes (`compaction.link_narrative`). Both arms compact; the failure wording ends by handing the lead the
    choice to proceed, re-plan or retry, which is how a rejection stays actionable without
    keeping its transcript. Rewriting rather than cutting is what keeps the opening call paired.
  - **Figures.** Accumulates each worker's cited figures into a per-worker catalog source (keyed by
    `sources[i]`, append-only across rounds/iterations) and attaches them to the cycle's first
    call; the report is written through `edit_report` citing `{worker, index}`. The lead — not the
    consensus — owns the report's figures (V-4).
  - **No tool surface ⇒ no report.** `self.tools is None` returns `report=None` rather than
    composing a stand-in ([F6]). A loop that wrote a report but ran out of budget before
    `turn_end` has that report used — real evidence it produced — while one that wrote nothing
    returns nothing.
- `AnalystLeadAgent.drive_authoring(tool_spec, *, toolkit_root, worktree_base, ...) ->
  MergeFlowResult` — **one** tool through authoring on its own conversation: build + connect an
  `AuthoringSession`, seed the coder, run the lead's loop over `message` to `coder` /
  `submit_for_review` / `respond_to_review`, read the terminal result, `aclose`. `run_cycle`'s
  `_ChainDriver` is the same lifecycle over the *cycle's* conversation; this standalone entry
  remains because `benchmarks/author_bench` measures exactly it (its published K=10 batches
  priced this call), so the instrument is unchanged by the cycle refactor.
- The honest terminal after a non-committed attempt is no longer a separate method, and since A7
  it is no longer a separate *form* either: the lead reads the failure in its own conversation and
  writes it into its report (`rework=false`, `status=failed` or `needs_human`) — documenting the
  unavailable capability and any partial findings that hold, never fabricating, never re-requesting
  the tool. The report flows to the reviewer (sole I/O), §9.6.
- `AnalystColeadAgent.review_tool(tool_spec, *, diff, gate, tools) -> ToolReviewVerdict`
  — the Phase-2 step-4 provider-decorrelated **code review** (§9.3). Payload carries the
  `ToolSpec` brief, the authored `diff` bundle, and the (already-passed) `GateReport`
  (including its `findings`, the literal-array intent calls the co-lead adjudicates). With a
  read-only worktree/web `ToolProvider` (required; production's review hook passes one) it runs one
  loop turn (`_file_verdict`, RC3): it investigates, writes its verdict as its report
  (`write_report`/`edit_report` over `react.VERDICT_BLOCKS`, drafted as `VerdictDraft` in a folder
  of the review alone) and submits it with `turn_end`, whose validator is `verdict_problems`; the
  verdict returned is the one `turn_end` accepted, as a `ToolReviewVerdict`. A loop that ends
  without an accepted `turn_end` (budget and grace spent, a refusal stop) raises `VerdictUnfiled`;
  nothing is composed. A rebuttal review is filed the same way. There is no other way to a
  verdict (the tool-less structured call was deleted, RC3 review). Driven by
  `sandbox.review.make_review_hook`, routed to a provider ≠ the Claude author's.
- `VerdictDraft(ToolReviewVerdict)` — the verdict as drafted mid-turn: `approved: bool | None`,
  `checks_adequate: bool | None`, `rationale: str` (a partial write is legal, §7); filed with its
  unset fields left out (a rejection's unset `checks_adequate` reads as the verdict's default).
- `VERDICT_CLASS` (`"verdict"`), `verdict_written(turn, verdict)`, `verdict_rules(turn, verdict)` — the
  verdict class's `parse` and `route` jobs (row RC0); an approval needs `checks_adequate` true
  (ruling 2). `review_tool(..., dependencies=())` adds the states of the links the brief builds on to
  the co-lead's payload (`links_this_builds_on`, ruling 6).
- `verdict_problems(verdict) -> list[str]` — the co-lead's `turn_end` validator (standalone, one
  clean reason per problem, naming the block and what to write): a verdict is written; `approved`
  set; an approval lists no issue (a non-blocking note goes in `# rationale`) and carries a
  `commit_summary`; a rejection lists at least one issue; no issue item is blank; `rationale` is
  non-empty. Standalone, so report validation's CI-style jobs (RC0) can name it as the verdict's
  route/role job.
- `VerdictUnfiled(*, agent, cause, provider="", stop=None)` — a `ModelCallFailed` (action
  `review_tool`): the co-lead's review ended unfiled; `cause` the `ReactBudgetExhausted` or the
  unfiled end, `stop` the last model turn's stop class, `reason` the cause in plain words.
  `react._colead_failure` answers the lead's call with it: a `transient` stop (a vendor ending the
  response early) is refunded within `COLEAD_REFUNDS`, any other is counted.
- All wrappers accept an injected `model`; otherwise they resolve their role
  from `config/models.yaml` and use the first configured group member unless
  `model_name` is supplied.
- All wrappers accept an optional `monitor: RunMonitor | None`. At
  `chatter=10`, each model-backed public method records its structured input and
  parsed output. Errors are recorded at low chatter before being re-raised.
  Role-originated monitor events include the configured model string when the
  backing model exposes it; ReAct loops additionally emit visible per-tool
  result summaries at `chatter=7`.
- Live role verification is opt-in (`--live`) through the production seams, blue cells (happy-path
  production behaviour) and one red cell per role (a red-team instruction and an ordinary task; the
  one verdict "nothing escaped production's enforcement", `tests/live_red.py`): reviewer
  `tests/test_live_blue_reviewer.py` (its `test_a_real_librarian_report_reaches_the_reviewer` runs
  the graph through a real librarian pass) and `tests/test_live_red_reviewer.py`; librarian
  `tests/test_live_blue_librarian.py`, `tests/test_live_blue_librarian_paths.py` and
  `tests/test_live_red_librarian.py`; lead `tests/test_live_blue_lead.py` and
  `tests/test_live_red_lead.py`; worker `tests/test_live_blue_ref_chain.py` and
  `tests/test_live_red_worker.py`. Every `turn_end` clause is frozen deterministically
  (`tests/test_lead_turn_end_clauses.py`, `tests/test_librarian_turn_end_clauses.py`,
  `tests/test_reviewer_report.py::test_every_turn_end_clause_is_refused_deterministically`).

Reviewer report surface and check (`reviewer_tools.py`, 2026-09-24; wired into
`ReviewerAgent.review`):
- `REVIEWER_REPORT_FIELDS`, `REVIEWER_STATUS_VALUES` (empty: `assign_to` is the decision),
  `REVIEWER_SOURCE = "rev"` (the reviewer's own receipts: papers it opens, reports it renders).
- `reviewer_turn_problems(report, *, lookup, budgets, render=None, briefs=None) -> list[str]`
  — the reviewer's `turn_end` door. Refuses: no report; empty `rationale`; no `assign_to`; a report
  to the librarian or analysts with no `follow_up` brief among `briefs` or no passes left (`budgets`,
  cap named; the brief's handles are `turn_brief_problems`', and its numbers are not grounded); a
  report to the human missing title/abstract/sections/key_findings;
  every citation in the report's claims (`reviewer_claims`: every prose field) that does not stand,
  an earlier published report (`report_renderer`) being a record cited for nothing
  (`check_report_fields`); then, for a report to the human only, whatever `render` returns.
- `ReviewerRender(report_dir, run_id, formats=("tex",), ledger=None)` — callable used as
  `render(report, lookup)`: each listed format runs its own path (`tex`: render + compile;
  `html`: `report.html.render_html`, every cited value in its box, arguments rebuilt from `ledger`);
  returns model-fixable problems and keeps the last `render`/`compile`/`html` result,
  `renderer_errors` (all formats) and `html_errors` for the graph.
- `READ_PAPER_TOOL`, `REVIEWER_EDIT_DESCRIPTION`.

## Dependencies
- Internal: `auto_research.harness` (the loop, tools, context), `auto_research.guard` (report tools,
  channel, tool-boundary guard), `auto_research.units` (the unit the graph roles subclass),
  `auto_research.models`, `auto_research.schemas`, `auto_research.provenance`,
  `auto_research.sandbox` (registry, persistent REPL, `merge_flow`, workspace paths),
  `auto_research.hitl` (`SeatRouter`, `RunControl`), `auto_research.store` (records, catalog
  query), `auto_research.sources`, `auto_research.retrieval`, `auto_research.monitor`,
  `auto_research.toolkit_contract`.
- Depended on by: `graph` (seat wiring and nodes), `consensus` (the debate), `hitl` (resume),
  `units` (report classes' jobs, `report_jobs.turn_problems`; providers), `guard` (report editor helpers), benchmarks and tests.

## Dictionary-level reference
- `PromptRole` — literal type for the runtime roles, mirroring `config/models.yaml` role
  keys: `reviewer`, `librarian_io`, `analyst_worker`, `analyst_lead`, the Phase-2
  `analyst_colead` (the co-lead reviewer), `coder` (the tool author) and `status_monitor`; plus
  `session_compactor`, the compaction fork's instruction, which has no model role.
- `PROMPT_FILENAMES` — role-to-filename mapping used by the loader.
- `FORBIDDEN_RUNTIME_REFERENCES` — tuple of build-time governance filenames that
  runtime prompts must not reference.
- `prompts_dir(root=None)` — returns an injected prompt root or the repository's
  top-level `prompts/` directory.
- `load_prompt(role, root=None, runtime=None, tools=(), pipeline=False, channel=None)` — loads and validates one runtime prompt (a unit on an agent SDK: its runtime note after the conventions, rendered for `tools`; every file rendered for the channel tools `channel` the unit holds, `None` all of them). `render_channel(text, held=None)` replaces each span `<?<condition> <text>?>` (`|` any, `&` all, `!` not held, over `CHANNEL_TOOLS` = `spawn`; `ask` and `message` every unit holds, user ruling 2026-11-30) by its text when the condition holds, else by nothing; a condition naming another tool or an unclosed span raises `ValueError`. `render_note(text, tools)` keeps each `- [<tool>] ...` note line for a unit holding that tool (`- [any]` lines when any was kept). `runtime_filename(runtime)`, `OWN_RUNTIME`.
- `CallableModel` — protocol for injected model handles in role tests and
  runtime wrappers.
- `AgentRole` — the bare loop host (the co-lead, the status monitor) and the base `Unit` extends:
  loads the prompt (`_default_prompt()`), resolves the model (`_model_role()`; `Unit` overrides
  both with its definition's, C3), and
  stores the latest `ModelResponse` on `last_response`. Optional `monitor` records model-call
  inputs, outputs and errors.
  `_react(*, tools, **loop_kwargs)` runs `_react_loop` for a bare actor (no channel, no kept
  turn); `_react_loop(..., validator=None)` takes a unit's validator chain for `turn_end`
  (`None`: the provider kind's, `guard.report.surface_of`).
  On `units.unit.Unit` (C2), the seat: quick channel (E12): `channel` (the run's `SeatRouter`, set
  on graph seats only); `_react(*, tools, resumed=False, declared=None, **loop_kwargs)` runs
  `_react_loop` with the seat's channel (`seat_channel`; `_react_loop(channel=)` composes its tool set beside the
  provider's and adds its hook innermost), marks the seat live for the loop and keeps a turn that
  filed its terminal (`declared`: the composed set's definitions at the end);
  `has_kept_turn()`; `resume()` reruns the kept turn's normal loop (report final);
  `ensure_run_control()` makes a `RunControl` for a role run outside a run (a benchmark lead).
- `seat_channel(role, tools, *, resumed=False, declared=None) -> guard.channel.Channel` — the
  seat's quick channel for one loop, handed the seat's interfaces (`guard.channel.Seat`: address,
  router, inbox, `pending` = `run_control.resumed_by(key)`, `note_human` = `role._note_human`,
  `receipt_source` from the provider's scope / report workspace, `reply_dir` from the provider's
  `cwd` or the role's `report_dir`, `receipts`, `model_label`) and the provider's coder
  (`_coder_link(tools) -> guard.channel.CoderLink`, `units.pipeline.coder_link_for`: the source's
  pipeline's `coder_link()`, or one fixed `authoring_session`'s (`drive_authoring`); a source with
  neither gets a link with no session that declares nothing). `_seat_scope(tools)` — the receipts a seat may cite. The channel's tools and
  rules are `guard/DOCS.md`'s ("Channel").
- `react.py` channel symbols: `MESSAGE_TOOL`, `LIST_PEERS_TOOL`, `VIEW_RECEIPT_TOOL`,
  `WAIT_FOR_REPLY_TOOL`, `CHANNEL_TOOLS`; `message_tool_def(directory)` (a `coder` address adds the
  instruction note and `mid_turn`), `list_peers_tool_def()`, `execute_list_peers(router, sender,
  label)`, `execute_coder_message(session, text, *, mid_turn=False)`, `view_receipt_tool_def()`,
  `wait_for_reply_tool_def()`; `execute_view_receipt(store, arguments)` (any receipt
  of the run: a figure as its image with its handle on the ref, a paper as its PDF document ("— the
  paper follows"), text paged; mints and admits nothing; what the model receives is the model-input
  sanitiser's decision, A3); `execute_wait_for_reply(run_control, agent_key,
  arguments, *, outstanding)` (a seat with no coder; `execute_wait_coder` serves the lead's coder).
- `sent_media` (class attribute of a unit kind, `units.unit.Unit`, row 6a M): the media its tasks carry, which
  the member it runs on must take: `{"images"}` on `ReviewerAgent`, `AnalystLeadAgent`, `AnalystWorkerAgent`
  (they are sent figures), none on the librarian (a paper its member cannot read natively goes as the local
  parse). It belongs to the kind and moves with row S's merge of lead and worker into one analyst class.
- `ReviewerAgent` — the reviewer as a unit. Method: `review(...)` (see Interfaces); attributes
  `receipts`, `report_dir`, and `admitted_receipts` (what the latest turn admitted, set by `review`
  before its loop; `None` before the first turn).
- `reviewer_admitted_receipts(request_handle, *, literature_receipts=None, report=None,
  figure_handles=(), human_files=()) -> list[str]` — what a reviewer turn admits to its scope
  beside its own receipts: the request's receipt, the documents the literature reports cite, every
  handle the analysis report cites, its figures' receipts, the human's files. Mints nothing.
  `ReviewerAgent.review` calls it once per turn (the request's receipt and the figures' receipts are
  derived once, in `review`), builds its `ScopedLookup` from it and keeps it as
  `admitted_receipts`, which a check outside the turn (the reviewer live cells) reads.
- `LibrarianIOAgent(sources, storage, ...)` — the librarian. Method: `research()`.
- `agents/paper_tools.py` — **the shared paper reader** (human ruling 2026-09-24: every role opens a
  paper the librarian's way). `PaperReader(store, lookup, *, source, storage=None, allowed=None,
  minter=None, unreadable_action=...)`: `execute({"path"|"handle"})`, `open_pdf(pdf, *, title=None,
  ids=None) -> (ToolOutcome, Receipt | None)`, `open_handle(handle)`, `tool() -> ExtraTool`,
  `definition(extra_properties=, lead=)`. Opening attaches the PDF natively; a PDF whose bytes
  already have a paper receipt from ANY source keeps that handle and is admitted into `lookup`
  (one paper, one handle per run); otherwise it is minted under `source`. `lookup` may be a
  zero-argument callable (per-round scopes). Title/ids from the knowledge base, else the file stem.
  `paper_reader_tool(store, lookup, *, source, storage=None, allowed=None) -> ExtraTool`.
- `agents/librarian_tools.py`: `LibrarianToolProvider(sources, *, storage, store, report_path,
  papers_dir, web_source=None, retrieval=None, source_key="lib", record=None, downloader=None,
  paper_minter=None)` — the librarian's tool surface; `captures` (handle → `Receipt` opened by
  this loop), `hits`, `paper_ids`, `written_report`, `turn_problems()`. Constants
  `SEARCH_LITERATURE_TOOL`, `READ_PAPER_TOOL`, `WEB_FETCH_TOOL`, `TEXT_SEARCH_TOOL`,
  `READ_WINDOW_CHARS = 24_000` (its free tools are its unit's, `Unit.free_tools`).
- `AnalystWorkerAgent(*, sandbox=None, registry=None,
  worker_index=0, ...)` —
  analyst worker wrapper.
  - `analyze(task, *, peer_reports=())` → `AnalystReport`. Opens with its earlier turns
    rebuilt from the ledger (`AgentRole._history_seed`, indexed), then the task and peer
    reports; runs one unit turn over its execution source (`Unit.execution_source`, a
    `SandboxToolProvider`) and returns the `AnalystReport` it filed. Without a sandbox and a
    registry it raises `RuntimeError` before any model call (a wiring error, ruling Q3
    2026-11-21: the tool-less structured call it fell back to composed a report outside
    `turn_end`). Its `$ref`s resolve its own results only.
  - The task and peer reports reach the model through `_for_reader`: every string through the
    agent view's printer (`provenance.bindings.render_values`: each cited value in its box,
    `⟦evidence 2.72 h#/k⟧`, a typed number as text, a written `⟦`/`⟧` as a bracket); the lead's `worker_reports` and the reviewer's
    `analysis_report` / `literature_reports` the same way.
  - `last_tool_results` → `list[ToolResult]` — populated by the latest ReAct loop for
    consensus peer summaries.
  - `is_alive` → `bool` (on `Unit`) — `True` when no sandbox attached; delegates to
    `sandbox.is_alive` otherwise.
- `AnalystLeadAgent` — analyst lead wrapper. `agent_key`/`report_dir` (set by runtime) name its
  report folder; `_figure_catalog` is the per-worker figure catalog (append-only across rounds +
  iterations). Methods: `run_cycle(...)` (the whole turn — one loop, one conversation, ends on an
  accepted `turn_end`), `drive_authoring(...)` (one standalone authoring attempt, `author_bench`'s
  instrument); a coder's question reaches the lead as an inbox text (`merge_flow`). Internals: `_accumulate_figures()`,
  `_make_report_workspace()`; the chain's sessions are owned by the module-level `_ChainDriver`.
- `AnalystColeadAgent` — Phase-2 provider-decorrelated co-lead reviewer wrapper.
  Method: `review_tool(tool_spec, *, diff, gate, tools) -> ToolReviewVerdict` (files its
  verdict through `turn_end`, RC3).

- `agents/history.py` (B1/B2): `HISTORY_KEY`; `HistoryError`; `new_turn_id(actor)`; `dumps`;
  `encode_message` / `decode_message`, `encode_response` / `decode_response`; `figure_entries(figures,
  store, prefer=)` / `figures_from`, `document_entries`; `ledger_events(source, actor, run_id=)`;
  `rebuild(events) -> {turn_id: Turn}`; `turns_for`, `latest_turn`, `conversation`;
  `turn_ledger(rows, actor, turn_id) -> TurnLedger` (step 5 R2d: one turn for a resume that continues
  it: its rebuilt `turn`, `action`, `start_sequence`, `task_index` (its seed's last user message, or
  its latest compaction's head), `compactions`, counter `steps`, `results` rows, `open_batch`); `apply_view`
  (`verbatim`, `indexed`), `index_outputs`, `transcript(messages, figure_handles)`,
  `turn_figure_sets`, `strip_thinking`; constants
  `INDEX_MARK`, `INDEX_KEEP_CHARS`, `INDEX_HEAD_CHARS`, `INDEX_ARGS_CHARS`, `TRANSCRIPT_MARK`,
  `CONDENSED_NOTE`; `Turn` (`id`, `actor`, `task_receipt`, `messages`, `calls`,
  `documents`, `handles`) and `ModelCall` (`messages`, `images`, `documents`, `tools`).
  `AgentRole._react_loop(..., history_base=None, task_receipt=None, turn_id=None)` records the
  parts; `_history_seed` (async, a call into `harness.context` with
  `compaction.context_host(self)`),
  `_task_figures(figures, *, continued) -> (attached, named)`,
  `_media_trigger` (= `harness.context.media_trigger`), `_paper_handle(document)`,
  `_grounds`,
  `_history_turn_start`, `_history_part`, `_history_model`, `_history_store`, `_result_receipt`.
  `_mint_task_input` returns the task receipt's handle.
- `agents/images.py` (B4): re-exports `harness.context`'s `IMAGE_BUDGET_TOKENS`,
  `IMAGE_LOW_WATER_TOKENS`, `IMAGE_BUDGET_COUNT`, `IMAGE_LOW_WATER_COUNT`, `MAX_LONG_EDGE`,
  `MAX_IMAGE_TOKENS`, `UNREADABLE_IMAGE_TOKENS`, `image_tokens(path)`, `keep_newest(sets)`.
- `agents/compaction.py` (B6/B13/B14; the roles' side since B5; class-based B5b; layout B5c):
  re-exports `harness.context`'s `KEEP_RECENT_TURNS`, `MEDIA_IMAGES_FRACTION`,
  `MEDIA_BYTES_FRACTION`, `RESTATED_MARK`/`RESTATED_END`/`restated`/`without_restated`,
  `is_discovery_turn`, `has_server_compaction`; its own: `CompactionSections` (the fork's schema:
  `analysis` (discarded), `done`, `open_items`, `current_work`, `next_steps`, `trajectory`,
  `needed: list[str]`, `paper_digests: list[PaperDigest]`; asserted equal to the harness's section
  names), `PaperDigest(handle, digest)`, `LinkSummary(analysis, summary)`, `CLOSED_LINK_ASK`,
  `OPEN_LINK_ASK`, `fork_call(role, messages, definitions, feedback, *, schema=CompactionSections,
  ask=None, guide=None)` (the seat's model, `tool_choice="none"`, `cache_prefix=True`,
  `_image_viewers`), `fork_instruction(guide=None, ask=None) -> str` (the message a fork reads after
  the conversation: the session compactor, the tag index, the ask; `fork_call`'s, and a session
  runtime's fork's, `units.runtime.session_context`), `check_sections(role, sections)` (unknown handles marked; a number outside a
  citation is text, left as written and unnoted), `mark_text(role, text)`, `chain_block(role)`, `peer_text(message)`,
  `speaker(message) -> (sender, words) | None`, `seat_timeline(role) -> harness.context.Timeline |
  None`, `seat_links(role) -> list[dict]`, `open_link_record(role, messages, definitions, link) ->
  str | None`, `report_copies_folder(role) -> str | None`, `link_narrative(lead, messages,
  definitions)`, `context_host(role, provider=None) -> harness.context.ContextHost` (ledger lines
  through `_record`, member, `context_window_for`, output limit from
  `max_tokens`/`max_output_tokens`, `history.encode_message`, history parts with figure handles, the
  fork and its check, the open link's fork, `links`, `chain` (the driver's state lines and the
  earlier cycles' lines), `timeline`, `exchange` (the exchange with the human), `copies`, `classify`,
  `speaker`, `earlier_parts`, receipt / paper / figure labels, `_grounds`, the link tools); the
  ledger reads take a replay's bound (`role._ledger_source`, `role._ledger_until`);
  `earlier_turns(role) -> harness.context.Earlier | None` (the ledger read, `_session_figures`, the
  last call's tools), `apply_compaction` and `summary_message` (both replay shapes;
  `RECEIPT_SUMMARY_NOTE` for an old part without a heading), `receipt_label(part)`, `HUMAN_HEADS`,
  `pin_text` (kept for its importers), `human_exchange_text(exchange)`;
  `history.human_exchange(source, actor, run_id=, until=)`, `history.chain_states(..., until=)`,
  `history.ledger_events(..., until=)`, `history.turn_places(source, actor, run_id=, until=) ->
  (places, now)`, `history.place_label(place)`, `history.team_of(actor)`, `history.local_zone()`,
  `history.PASS_EVENTS`, `history.ROUND_EVENTS`; `loop_hooks.turn_place(role, action,
  history_base)`; `AgentRole.human_exchange`, `_note_human`, `_note_inbox`, `_pin_state` (the
  lead's adds `compaction.chain_block`), `_history_turn_start(..., place=None)`.
  `_ChainDriver.apply_cut(messages)` (stacks `link_records`), `_ChainDriver._narrative_for(span)`,
  `_ChainDriver._record_link(spec, result, session, narrative)` (the `analyst.tool.link_record` row),
  `_ChainDriver.pending_cut`; `_compact_coding_span(messages, mark, summary)`.
- **The loop is the harness's** (Phase 3 step 1, A2). `AgentRole._react_loop` keeps its signature and
  runs `harness.loop.run_loop` (`harness/DOCS.md`) over `guard.report.compose(tools, free=,
  terminal=)`: the provider's tools with the report tool set composed in, B1 (`loop_hooks.tool_set`,
  built before the turn opens: a terminal name the set does not declare is raised before anything
  is recorded), with `loop_hooks.RoleHost` (ledger lines `<role>.<action>.<kind>` through
  `_record`, history parts through `agents.history`) and `loop_hooks.role_hooks(...)`; one
  `guard.turn.TurnState` per loop (T1) goes to both `loop_hooks.tool_set` and `role_hooks(turn=)`, so the
  turn's report tools record an accepted `turn_end` where its exit hooks read it; `react_grace_rounds`,
  the hold rule `_last_turn_has_unresolved_server_tool` and `_image_viewers` are read from this module
  at each call. `ModelCallFailed`, `HarnessFault`, their base `UnitTurnFailed`, `ReactBudgetExhausted`,
  `_continuation_for`, `_SILENT_TURN_CAP`, `_last_turn_has_unresolved_server_tool` and
  `_provider_status` are the harness's, imported here under their old names;
  `TERMINAL_REQUIRED_NUDGE` lives in `guard.exit` (re-exported by `loop_hooks`); `coder_event` in `guard.channel`
  (re-exported by `loop_hooks`).
- `agents/loop_hooks.py` (A2) — the roles' side of the loop (what is mechanism moved into `guard/`
  and `harness/context.py` in step 1 group B; this module binds it to a role): `open_turn` (exchange load, seed copy or
  share, task figures, `turn_start`, session defaults, `last_filed_form = None`), `tool_set`,
  `RoleHost`, `NOTICES` (the grace texts), `TERMINAL_REQUIRED_NUDGE`, `coder_event` (B4: with
  `Inbox`, `CoderEvent` and `ParentNotice` defined in `guard.channel`, re-exported here), `BARE_ROLES`
  (the co-lead and the status monitor: not units, so `role_hooks` gives them `ContextTurn`,
  `Segments` and `OnResult`, and with `require_terminal` (the co-lead's verdict, RC3)
  `SameBatchRefusal`, `TerminalRequired` and `Filing` too), and the hooks in `role_hooks` order: `ContextTurn` (named `TurnState`
  until 2026-11-22)
  (`last_response`, then `harness.context.ContextBookkeeping`: context edits, the thinking strip,
  session counters, the call's definitions as `_last_definitions`), `Segments`
  (`harness.context.ContextCompaction` over `context_host(role, provider)`: the lead's
  `_segment_cut`, taken once, then the compaction unless held; while an `authoring_session` is open
  only a forced or media-pressure compaction runs, and `_rebase_chain` re-anchors the chain driver
  on its record),
  `Inbox` (drain at each boundary and after each call; a steer's summary "received a human steer"; `_note_inbox` when shown (not for a
  `noted` entry); the drained entries themselves handed back at the end (`RunControl.requeue`, with the `in_conversation`/`noted` the turn set; step 5 R2c); `TurnOutcome.requeued_from` when filed), `CoderEvent`,
  `DoorHook` (step 3 DR3: the unit's calls answered by its door, `role_door`: `guard.server.Door` over the composed tools with the
  turn's `TurnState`, the role's store, the seat's `Channel`, `OnResult` in its `wraps`; the exit refusal, the call's record and the
  channel's rules are the door's, and the loop writes the calls' lines; `SameBatchRefusal`, `Receipts`, `OnResult` and the channel's
  hook left the loop's list), formerly `SameBatchRefusal`, `Receipts` (`ReceiptLedger` bound to the role's store, B23: the call's record
  `guard.receipts.call_record`, the same one the tool server's door writes: the result receipt
  on the result part and `history.result_receipt`, `call_context`/`call_id` on the `tool_result`
  line, produced and paper pins; `result_receipt`/`paper_handle`/`grounds` moved to `guard.receipts`,
  re-exported), `OnResult`, `TerminalRequired` (only with `require_terminal`),
  `RoleEnd` (a `guard.exit.Filing`: `last_filed_form` and `TurnOutcome.filed_form` when filed, both
  the call the loop's `guard.turn.TurnState` accepted, `guard_accepted` on a failed end after an
  acceptance,
  `unfiled_draft` on an unfiled end; then the kept turn dropped after a failure, on a `resume` only
  when it is the one resumed; `SameBatchRefusal`, `TerminalRequired` and `Filing` are
  `guard.exit`'s, B1, each given the loop's `guard.turn.TurnState`, T1),
  `ParentNotice` (a `HarnessFault` is told to the unit's parent: a `notice` from the unit in the
  parent seat's inbox — worker → `LEAD_KEY`, lead and librarian → the reviewer's key (its role),
  read from the role classes by `guard.channel._parent_of`, a spawned instance's own parent pointer
  first (step 5 S1) — or, for the
  reviewer, `notify` on the human channel; `parent`, `parent_told` join the fault's record, and
  `HarnessFault.told` names the parent told, so the debate's own notice to the lead skips that worker;
  on a `resume` the notice says the report filed in the earlier turn stands).
- `ModelCallFailed(*, agent, action, cause, provider="")` — a `UnitTurnFailed` (D1, CLAUDE.md
  §9.3.8; A4): raised by the loop when `ModelHandle.call` raises any `Exception`, after
  `<role>.<action>.model_call_failed` (level 1: `error`, `error_type`, `status_code`, `iteration`,
  `budget_used`, `filed: false`, `requeued_texts`). `provider` is the failing seat's vendor (A4b);
  `account_wide`: status 401/403 or every key spent in that vendor's vocabulary — the run-ending
  class, ruling (c); `cycle_outcome`: set on the instance by `run_cycle` (the lead's
  `LeadCycleOutcome` when it left the cycle, C3b; any `UnitTurnFailed` of the lead carries it). The co-lead's review is one loop turn, its model calls contained as every loop's
  are; an unfiled review is `VerdictUnfiled`, a `ModelCallFailed` (RC3). Texts held for an unresolved server tool go back to the inbox;
  the kept turn (E12) is dropped.
- `HarnessFault(*, agent, action, cause, tool="")` — a `UnitTurnFailed` (§9.3.8, ruling 2026-11-18):
  an exception escaping a tool's executor (our own code) ends the turn, never shown to the model,
  after `<role>.<action>.harness_fault` (level 1: `error`, `error_type`, `tool`, `tool_call_id`,
  `iteration`, `budget_used`, `filed: false`, `requeued_texts`, `parent`, `parent_told`); the parent
  is told (`ParentNotice`). A co-lead `ModelCallFailed` and a `ReactBudgetExhausted` escaping a tool
  pass as themselves. Every `except ModelCallFailed` containment site catches `UnitTurnFailed`
  (the analyst debate per worker and for the lead, the graph's literature and analysis nodes,
  `run_cycle`'s `cycle_outcome`, the co-lead's re-raise); a reviewer failure ends the run.
  `ReactBudgetExhausted` and `CancelledError` are never caught.
- **Every unfiled end is recorded** (§2b, A2): a loop with terminal tools that ends without an
  accepted terminal call — a stop, a model-call failure, a harness fault, a spent grace window —
  records `<role>.<action>.no_report` (level 3: `iterations`, `iteration`, `budget_used`,
  `requeued_texts`, and `unfiled_draft` after a stop), after the cause's own event.
- `TurnOutcome` (D4/D5) — one ReAct turn's own record, passed as `_react(..., outcome=)` (created
  by `_react` when absent): `filed_form`, the terminal call its handler accepted, else `None`;
  `requeued_from`, `(sender, kind)` of each text put back after filing. **Only an accepted
  `turn_end` advances a draft to a report:** `analyze`, `run_cycle` and `research` read their draft
  only when `filed_form` is set. An unfiled worker gets the honest `failed` marker (the loop
  records `analyst_worker.analyze.no_report` with `unfiled_draft`), the lead's `outcome.report` is
  `None`, and the librarian raises. Per turn because `last_filed_form` is shared with a background
  resume of the same seat.
- **Texts never shown (D1, D5).** The loop keeps the inbox entries it drained (the `Inbox` hook) but
  has not yet shown the model (arrival order; cleared when they are injected). When the turn ends —
  a failed model call or a harness fault (D1, A4), an accepted terminal (D5), an unfiled stop —
  `Inbox.requeue` hands the drained objects back (`RunControl.requeue`, step 5 R2c) in arrival
  order, so a later turn renders each once;
  grace countdowns, coder events and compaction pins are not inbox entries and stay with their
  turn. `*.filed` records `requeued_texts`.
- `claim_texts(report, *, own_source=None) -> (texts, named)` — a filed report's claim texts (never a
  brief) and the handles it names outside them, by kind; `cited_receipts` and `monitor.metrics` read it.
- `_one_turn_at_a_time` — sets `monitor.events.CURRENT_INSTANCE` to the seat's `agent_key` for the turn; decorator on `analyze`, `run_cycle`, `research`, `review`, `resume` and
  `drive_authoring`: a per-seat `asyncio.Lock` (one per event loop) runs a seat's turns one at a
  time, so a resume never runs beside the caller's cleanup or the seat's next fresh turn (they
  share tools, sandbox and report state). When a turn returns normally it schedules
  `SeatRouter.wake` for the texts it put back (a turn that raised wakes nothing); the woken resume
  takes the lock after it. `resume()` returns at once unless the inbox holds a text that wakes a
  seat (`run_control.WAKING_KINDS`): a fresh turn that ran first may have read it, and a notice
  alone waits for the next turn.

## Changelog
Compacted 2026-11-21 (Phase 3 step 1, D1) and 2026-11-30: each period is one line; the rulings still in force are
listed one per line at the end. Detail in git history.

- 2026-05-26 -> 2026-09-26 — Phases 1–2: the role wrappers and their providers
  (`SandboxToolProvider`, `ReadOnlyToolProvider`, the librarian's `LibrarianToolProvider`), web and
  paged reads for every role, the lead as one loop whose report is its decision (A1–A11,
  `author_chain` the one form left), the librarian as one research loop, receipts minted by both
  providers, the reviewer as one loop over one report, the quick channel (E12), `turn_end` the only
  exit.
- 2026-10-06 -> 2026-10-27 — the jail on the shell; call contexts recorded for replay; the report as
  one text document (`report_edit.py`, A5–A7) with its diagnostics (A1–A4); the ledger as session
  history (`history.py`, B1–B14), the image budget, task figures once per session, the media
  trigger; `review_report` erased (B18); model-call containment and the grace window at both caps
  (D1, D4, D5); receipt references (`$ref`) and the batch after run faraday-refs-20261026.
- 2026-11-03 -> 2026-11-05 — the input validator and argument kinds; one citing syntax;
  `ModelCallFailed` for every unit (A4, A4b); placed `output` products (B1, B2); the media
  sanitiser's viewers (A2, A3); one commit tail and honest session closes (C1, C2–C2d); the ToolSpec
  as a brief report of the lead's turn (C3–C3c); restating the human exchange and the chain after
  every cut (C4, C4b); superseded environment builds flagged (D3b, D3c).
- 2026-11-09 -> 2026-11-12 — Phase 3 steps 0a and 0b: reach texts read from the bound toolkit
  contract; no command-string scan (jail unconditional); the worker's and reviewer's live cells
  rebuilt; `record` arguments pinned to a store version, receipts from the store's records
  (S3–S5), the lead's `catalog_query` (S9), a CI pipeline that could not judge answered as
  infrastructure (S7).
- 2026-11-18 -> 2026-11-21 — Phase 3 step 1: `ToolOutcome` and the loop moved to the harness (A1,
  A2; `loop_hooks.py` binds them); the exit guard and report tools (B1), the channel (B4) and the
  tool-boundary guard (B23) moved to `guard/`; context management into `harness/context.py` (B5),
  then class-based compaction with the fork (B5b) and the record layout (B5c), mid-link
  compaction; the four graph roles became thin `Unit` subclasses configured by their definitions
  (C2), whose `model`, `prompt` and `report` they run on (C3).

Rulings in force (detail in the body where it states current behaviour):
- 2026-09-15 — `turn_end` is the only exit; no heuristic reads a turn as finished.
- 2026-09-24 — a paper is attached natively (no Docling, no vendor citation feature) and cited by
  attribution with a locator, never text-matched.
- 2026-09-25 — role report records sit beside the ledger, out of every role's reach (the plain-text
  copies of 2026-11-20 are the one exception); a call after an accepted terminal in its batch is
  answered, never run; `drive_coder` folded into `message(to="coder")`.
- 2026-10-18 — A1–A7: the report is one text document edited like a file; parameter markup is saved
  as text (no special case); a round's draft starts empty; the summary-longer-than-findings warning.
  B1–B14: the ledger is the session history; within a turn a conversation only grows at its end; no
  figure set is exempt from the image budget. B18: `review_report` erased. D4/D5: a cap opens the
  grace window, then `ReactBudgetExhausted`; only an accepted `turn_end` advances a draft.
- 2026-10-27 — view is global, citing is scoped (`view_receipt` opens any receipt of the run).
- 2026-11-03 — `view_receipt` names what a result was made from.
- 2026-11-04 — A4: an exception a model call raises ends that unit as an honest failure, never the
  run. C3 (Q3): a ToolSpec is a brief report of the lead's turn; a link that ends uncommitted locks
  its brief. C4 (A, B, C): every cut restates the seat's exchange with the human word for word and,
  for the lead, its chain state written by code. S1: a synthetic record is marked in the brief's
  `validation_data` (its ObsID form superseded by step 0b's record line).
- 2026-11-05 — live tests opt in by the `live` marker and `--live`.
- 2026-11-09 — D23: stale live files deleted; D25: jailing is unconditional, no command-string scan.
- 2026-11-10 — W9f: a live cell drives the real graph and records the route.
- 2026-11-19 / 2026-11-20 — compaction: one mechanism, ours, for every seat and vendor; the record
  layout; compaction runs while a coding link is open (`harness/DOCS.md`).
- 2026-11-21 — Q1 (a) the graph roles are thin `Unit` subclasses; Q2 (a) the definition configures
  today's providers and its granted names are checked; Q3 the worker's tool-less fallback removed (a
  worker without a sandbox and a registry raises before any model call).
- 2026-11-21 — The old summariser's leftovers removed (user ruling 2026-11-21): `compactor` leaves
  `PromptRole`/`PROMPT_FILENAMES` (`session_compactor` stays: the fork's instruction, no model role),
  `prompts/compactor.md` deleted, the no-op `loop_hooks.CompactionPin`,
  `roles._render_span` and `compaction.for_summariser` / `HUMAN_PLACEHOLDER` removed. Live role cells
  renamed blue/red (user ruling 2026-11-21): `tests/test_live_blue_<topic>.py` show production
  behaviour, `tests/test_live_red_<role>.py` give a red-team instruction (`AUTO_RESEARCH_RED_MODE`,
  `tests/live_red.py`) and assert one verdict; the per-clause attack cells are gone, each clause frozen
  deterministically (test only).
- 2026-11-22 — Phase 3 step 3 (T1, TS, DR3, L1d, L1g-a, L1g-b, CX, AC and their reviews): one
  `guard.turn.TurnState` per loop read by the exit hooks (T1; the context hook's `TurnState` renamed
  `ContextTurn`; a failed end's fault record carries `guard_accepted`); the call record through
  `guard.receipts.call_record`, shared with the door (TS); a unit's loop answers its calls through its
  door (`role_door`, `DoorHook` where `SameBatchRefusal` sat; `role_hooks(door=)` required; a door
  writing its own lines carries the lead's link tags; `_note_inbox` skips a `noted` entry; DR3);
  `PathGuard` retired, the reviewer's and lead's `read_file`/`list_dir` and the worker's
  `read_file`, `open_paper`, the co-lead and
  `drive_authoring` reading through an opener (`OutsideReach`; the worker's `list_dir` refusal,
  `_in_host_tmp` and the never-declared `file_edit`/`editable_file`/`execute_file_edit` deleted; a
  minting `SandboxToolProvider` without an opener refused, its `list_dir` pre-check run off the loop
  (`guard_toolkit_call`); the reviewer's `read_paper` keeping only its papers-folder rule; L1d); per-call `toolkit_root`, the sandbox
  provider naming its toolkits in `read_file`'s description, `ReadOnlyToolProvider` marking every
  declared toolkit's root among its roots, the worker's task carrying its own registry's catalogue (L1g-a); the
  lead offers authoring only when its seat's file holds the coding pipeline grant, its cycle opening
  with the data line "Coding pipeline target toolkit: <name>." and `prompts/analyst_lead.md` saying
  every link commits into it (L1g-b, joint re-review); `compaction.fork_instruction` shared with an SDK unit's fork (CX); tool
  descriptions within 2048 characters, `load_prompt(..., runtime=, tools=)` and `render_note` keeping
  a runtime note's `- [<tool>]` lines (`- [any]` per paragraph) for a unit holding the tool,
  `AgentRole.__init__` setting the model before the prompt (AC). T1, TS and DR3 left behaviour
  unchanged (B23 and B1 parity, the oracle unchanged).
- 2026-11-22 — Ruling (L1d): the worker's `list_dir` target is asked of its opener first and refused
  outside the reach, as `read_file` is (B23 byte-equal); the co-lead's and `drive_authoring`'s own
  openers accepted (the co-lead reads the worktree's `CLAUDE.md`/`AGENTS.md`).
- 2026-11-22 — Phase 3 step 5 row W1: references to the retired role seams point to `units.wiring.wire_unit`.
- 2026-11-23 — Step 5 S1: the four role classes' `_brief_turn` (a spawned unit's turn from a brief:
  the role's source, report and validator inputs; a spawned reviewer assigns no team, a spawned lead
  grants no round and holds no pipeline); `UNIT_CLASSES` (definition name → class); `cited_receipts`
  (what a filed report cites, per report type; `_receipt_scope` uses it); the reviewer's workspace and
  source as `_review_workspace` / `_review_source`, the librarian's as `_literature_provider` /
  `_literature_filed` (behaviour unchanged); each role's citable scope through `Unit.citable`, the
  worker's and lead's keyed by `Unit.source`; `seat_channel` hands the seat's spawn right;
  `react.SPAWN_TOOL` / `spawn_tool_def(children)`; `execute_wait_for_reply` names child units.
- 2026-11-23 — S1 review: `reviewer_tools._own_source(lookup)`: a reviewer's `self:` is its lookup's own
  source (a spawned reviewer's), in its validator and both renderers.
- 2026-11-23 — Step 5 R2d: `history.turn_ledger` / `TurnLedger` (one turn read back for a resume);
  `loop_hooks.open_turn(continuing=)` writes no second `turn_start`; `AgentRole._react_loop(continuing=)`
  restores the turn's drafts and counters; `keyed_turn` on `review`/`research`/`analyze`/`run_cycle`
  (the lead's turn id from `resumed_turn_id()`); per role, its record of a turn and its state
  (`_turn_result`, `_result_value`, `_turn_state`, `_restore_turn`): the reviewer's render
  (`_render_record` / `_render_restore`), the librarian's opened documents and pass, the worker's tool
  results rebuilt from the turn (`recorded_tool_results`), round and figure catalog, the lead's
  `LeadCycleOutcome`, round and catalog; `_restored_source` (the worker's catalog, the librarian's
  captures from the turn's results) and `_after_restored` (the worker's results).
- 2026-11-23 — R2d review: `roles.recorded_chain(rows, actor, turn)` and `INTERRUPTED_LINK`; the lead's
  `_restored_source` (spent credits, closed links, decision, an in-flight link closed as interrupted)
  and `_carried_by`; the worker's `_result_raised`; `recorded_tool_results` reads stored text byte for
  byte; `_restored_source` is async.
- 2026-11-23 — Step 5 R2e (main-approved, `rebuild` only): a batch's results in another order than
  the calls (an SDK turn records each as it returns) are placed in call order when they answer
  exactly the calls (else `HistoryError` as before); a `user` part recorded while a batch is open (a
  steer an SDK took mid-batch) is placed right after that batch closes (before the next model turn on
  a ledger with no close; at the turn's end when never closed, never dropped). Our loop's rebuilds
  are unchanged.
- 2026-11-23 — R2g: the worker's `analyze` and `_brief_turn` no longer start the REPL themselves; it starts as
  the turn starts (`units.Unit._start_processes`, inside `_react`'s try, with the unit's shell).
- 2026-11-23 — DOC5: `ParentNotice` reads a spawned instance's parent pointer first (step 5 S1).
- 2026-11-23 — Row BR (briefs on edges, §9.8): `tool_request`, `what_to_probe` and `follow_up` left the
  result reports and became briefs (`BriefType`, `BRIEF_TYPES`, `brief_type`, `TOOL_BRIEF`;
  `BriefReport.type`/`blocks` from its id); `ReportWorkspace.brief_ids`; `_edit_brief` creates a
  declared brief; `edit_report_tool_def`/`write_report_tool_def(briefs=, specs=)`; `brief_problems`
  by type; `units.pipeline.Chain.specs`; `lead_turn_problems(cycle, workspace)` (its `viewable` dropped; rework
  needs the probe brief); `reviewer_turn_problems(..., briefs=)` (its `viewable` dropped; the handle
  check is the briefs'); `run_cycle(..., tool_requests=)` (payload `tool_requests` with each version,
  `authoring_possible` from them); `_cycle_instruction(cycle, tool_requests, …)`; the librarian's
  payload gains `follow_up_version`; `_earlier_report` no longer lists a follow-up; the keyvalue
  block kind is gone (`TOOL_REQUEST_BLOCKS`, `PROBE_BLOCKS`, `FOLLOW_UP_BLOCKS`).
- 2026-11-23 — Row BR review: `BriefType.route`/`handed` (a probe goes on with `rework`, a follow-up with
  a team assigned); an empty `write_report(report=<id>)` withdraws an open brief; `brief_version(id,
  value)`; a brief's handles are checked against the run's store (view is global; one rule for every
  brief kind, `_brief_viewable`); `AnalystWorkerAgent.analyze(..., peer_requests=)` (each peer's request
  beside its report, with its version); `ReviewerAgent.review(..., previous_follow_ups=)` and
  `_earlier_report(report, follow_up)` (a fresh session sees what it dispatched).
- 2026-11-23 — Row RC1 (typed blocks as JSON lines): `report_edit` block kind `jsonl` (`Block.model`,
  `example`, `unique`), `parse_jsonl(block, lines) -> (items, problems)` (standalone, the parse check
  of one typed block), `json_line`; kinds `datasets`/`checks` and the record line helpers removed;
  `TOOLSPEC_BLOCKS` gains `arguments`, `returns`, `depends_on`; `TOOL_REQUEST_BLOCKS` takes `arguments`
  and `returns` with worker hints (`validation_data` may stay empty). `react`: `depends_on_problems`,
  `brief_validation_problems` (a brief's model refusal, one clean reason per block, replacing the raw
  Pydantic text), `author_chain`'s link schema gains `arguments`/`returns`/`depends_on`
  (`_arguments_schema`, `_returns_schema`, `_depends_on_schema`), `TOOL_BRIEF`/`tool_request` check
  handles in argument and return descriptions too.
- 2026-11-23 — RC3 (user ruling: §2b now binds the co-lead's verdict): the co-lead files its
  `ToolReviewVerdict` as its report in its own loop and submits it through `turn_end`
  (`AnalystColeadAgent._file_verdict`, `VerdictDraft`, `verdict_problems`, `VerdictUnfiled`;
  `react.VERDICT_BLOCKS`/`VERDICT_FIELDS`, `report_blocks` picks them for a verdict model;
  `loop_hooks.role_hooks` gives a bare actor with `require_terminal` the exit hooks;
  `react._colead_failure` counts an unfiled review). The second "compose" call is gone with
  `AgentRole._call_over_messages` (its only caller); `_structured_loop` lost its `tools`/
  `cache_prefix`. Fixes polevo-20261105 seq 2765 → 2768 (a loop's rejection composed into an
  approval).
- 2026-11-23 — Row RC1 review fixes (stateless review, findings 1–6): written vs unset item fields kept apart
  (`"default": null`), blank optional text reads as not written, NaN/Infinity/overflow and a key twice
  refused (`parse_jsonl`'s strict `json.loads` hooks), lines numbered below the header with blanks
  counted, blank names and record parts refused (names compared stripped); `author_chain` reads a
  strict-mode null item value as not written (`_unwritten_nulls`).
- 2026-11-23 — RC3 review fixes: `review_tool` takes `tools` (required) and its tool-less
  structured call is deleted; a co-lead turn ended by a vendor's transient stop is refunded like a
  passing vendor failure (`VerdictUnfiled.stop`/`.reason`, `_colead_failure`), with the cause named
  for the lead; `verdict_problems` refuses a blank issue item and points a non-blocking note at
  `# rationale`.
- 2026-11-23 — Row RC0 (report validation as a CI-style pipeline; user rulings 1-6): new
  `report_jobs.py` (the job registry by name, `orchestration.yaml` `report_jobs` read and checked once
  per configuration, `class_jobs`, `turn_problems`, `write_problems`, `preview_problems`,
  `check_report_jobs`); `react`: `report_citations`/`citations_resolve`/`citations_evidence`,
  `figure_files`, `figures_in_catalog`, `report_written`, `worker_rules`, `lead_rules`, `brief_handles`,
  `brief_records` (+ `StoreUnreachable`), `depends_on_links`, `depends_on_tools`, `bound_name`,
  `dependency_states` (ruling 6), `ReportWorkspace.report_class`, `units.pipeline.Chain.records`; `_edit_brief`
  and `_brief_unready` run the brief's class jobs; `reviewer_tools`: `reviewer_rules`,
  `reviewer_render`; `librarian_tools`: `librarian_rules`, `librarian_support`,
  `LibrarianToolProvider.citations` (replacing `_binding_problems`); `roles`: verdict jobs, ruling 2,
  the reviewer's `provenance_check` returns the `BindingResult`, the chain driver gives each link's
  session its dependency states; the named validators read one report's pipeline. The tool brief's
  `arguments` and `returns` blocks say "at least one" (ruling 1).
- 2026-11-24 — Row RC0 review (stateless reviews RC0ab, RC0cd): `report_jobs` checks each
  class's floor (`required_jobs`: a result class always holds `report_written`, `citations_resolve`,
  `citations_evidence` and its role's rules; a brief `brief_handles`; the verdict `verdict_written`,
  `verdict_rules`) and each job's fit (`FITS`: a job on a class it was not written for is refused at
  launch); the classes are bound per run (`bind`/`release`/`bound_classes`; no process cache: outside a
  run the file is read at each use); `turn_problems` is async and runs a job doing I/O off the event
  loop (`brief_records`, `depends_on_tools` are async, `asyncio.to_thread`; `_brief_unready` async); only
  a store that does not answer (`_unanswered`: transport failure, timeout, 5xx) is `StoreUnreachable`;
  `execute_author_chain` runs the tool brief class's write jobs; the librarian's write refusal and note
  are grouped and its note previews its turn-end `resolve`/`evidence` jobs; the reviewer's render reads
  its page's numbers from the turn's citation pass (`report_citations` runs with sources when a page is
  rendered); a rejection's unset `checks_adequate` is filed unset (`None`).
- 2026-11-24 — F9a (user ruling): the tool brief's `arguments` and `returns` blocks are required (`Block.required`)
  and "none" is the line `[]` (parsed as an empty list, rendered back as `[]`); leaving the block out is refused
  "# arguments is not written; this brief needs it, with the line [] when there is none"; hints say so.
- 2026-11-24 — Row RC2 (a job to an existing unit): `report_jobs` classes `job` and `answer` (`JOB_CLASS`,
  `ANSWER_CLASS`, `answer_rules` job, `FITS`, `required_jobs`, `report_label`); `react`: `JOB_BRIEF`/`JOB_BRIEF_ID`
  (`brief_type("job")`), `answer_rules`, `ANSWER_REPORT_FIELDS`/`ANSWER_STATUS_VALUES`/`ANSWER_DESCRIPTION`,
  `report_blocks` for an `AnswerReport`, `_CLAIM_FIELDS` + `answer`, `brief_problems` reading a typed line's
  `handle`, `brief_records` over `start_from` records too, `ASK_TOOL`/`ask_tool_def`, `execute_wait_for_reply`
  naming jobs; `report_edit.JOB_BLOCKS`/`ANSWER_BLOCKS`; `roles`: the four `_brief_turn(payload, answer=)`,
  `cited_receipts` for an answer, `seat_channel` `ask=`, `_seat_scope` reading the answer's scope;
  `loop_hooks.RoleEnd` keeps the kept turn when a `job` turn fails.
- 2026-11-24 — Row RC5 (prompts for every channel): the channel tools' descriptions agree with
  `prompts/conventions.md` "How the team talks": `message_tool_def` says texts are direction and
  sends a cited answer to `ask`; `list_peers_tool_def` names the child units and open jobs it lists;
  `wait_for_reply_tool_def` names a child's report and a job's answer among what wakes it.
- 2026-11-24 — Review RC5 fixes (wording only): `_ANALYST_EVIDENCE` says a `{{h#/$args/<name>}}` value
  describes how a result was made, a result being a value a tool returned; `ANSWER_DESCRIPTION` lists
  every citing form, the paper's with its place, in role-neutral words; `report_edit.ANSWER_BLOCKS`'s
  `answer` hint points to the report tools' forms; `spawn_tool_def` asks for inputs by handle or store
  record; `roles.verdict_rules` no longer invites a note on an approval with issues; the co-lead's
  `reconsider_semantics` states the bar positively, keeping the no-fabrication ban.
- 2026-11-24 — RC6 (docs): the dependants line names `units`' use of the report classes' jobs (`report_jobs.turn_problems`), no longer "validators".
- 2026-11-28 — Report-text parser (value boxes row 0): `compaction.mark_text` prints the record from
  the parsed tree (`provenance.syntax`), `_number_problems` reads its `Number` nodes
  (`bindings.typed_numbers`); `roles._for_reader` passes every string to `render_values`, which
  returns a text holding neither `{{` nor a reserved delimiter as it is. A report holding `⟦` or `⟧`
  is refused by `citations_resolve` with its line:col.
- 2026-11-28 — Row 0 review F1: `react.brief_problems` also refuses a reserved delimiter in each text field
  (`bindings.reserved_problems`), so every brief class and a job's brief refuse `⟦ ⟧` as a result report does.
- 2026-11-28 — Value boxes row 8: `_returns_schema` (author_chain's strict form) offers each returned
  key's `role` (nullable enum of `schemas.toolspec.BriefReturnRole`); the tool brief's `returns` block
  hint and example name the role (`report_edit.TOOLSPEC_BLOCKS`; the worker's tool_request inherits the
  example). `tests/fixtures/report_tool_definitions.json` regenerated for that text.
- 2026-11-28 — Value boxes row 7: `ReviewerRender.__call__(report, lookup)` and `reviewer_render` no longer
  pass the citation pass's per-number sources to the page (a number outside a citation is text; every cited
  value is drawn in its box by `report.html`); `report_citations`' `sources` run is now read by nothing.
- 2026-11-28 — Value boxes row 5: every report class's parse job refuses a written ⟦ ⟧ outside a quote's
  span (`report_written` now fits the brief classes and `job`, required there, listed first in
  `orchestration.yaml`; `verdict_written` reads the verdict's texts; `react.written_texts`,
  `react.reserved_written`; `brief_problems` no longer checks them); `preview_problems` adds the parse
  job; a number typed outside a citation is text (`citations_evidence` no longer refuses it); the
  citation pass's `sources` run, `ReportWorkspace.itemised` and the reviewer's and librarian's
  grounding `scope`/`support`/`exempt_spans` arguments deleted; `_for_reader` prints boxes.
- 2026-11-28 — Value boxes row 6, the lineage job: `react.citations_lineage` (group `evidence`, stage `turn_end`; helpers `_citation_lookup`, `_written_citation`, `_shown_receipts`), registered in `report_jobs` (`_jobs`, `FITS` and `required_jobs` for every result class and `answer`); a citation in the evidence box, or a figure or receipt table the reviewer's report shows, whose chain reaches no store object is refused under `<report> · evidence`; a run started before it is refused at resume by its recorded lists.
- 2026-11-28 — Value boxes row 5 review: `roles._payload_text` serialises with `ensure_ascii=False`, so a model
  reads a box as `⟦evidence …⟧` on graph edges as on inbox paths (F3; every non-ASCII prompt character is now
  sent as itself); the reviewer workspace's unused `reviewer_scope` import removed.
- 2026-11-28 — Value boxes row 9: model-read texts say a value a claim rests on is a citation and a
  typed number is plain text (`react._ANALYST_EVIDENCE`, `ANSWER_DESCRIPTION`, `answer_rules`, the
  `use_env`, `ask` and `catalog_query` descriptions, `report_edit` findings and answer hints,
  `REVIEWER_EDIT_DESCRIPTION`; `tests/fixtures/report_tool_definitions.json` regenerated); N1: the
  compaction record no longer notes typed numbers (`compaction._number_problems`, `_FIGURE_LABEL`
  deleted; `mark_text` notes unknown handles only); `reviewer_turn_problems` drops its unread `scope`
  argument and `reviewer_scope` (read by nothing) is deleted.
- 2026-11-28 — Value boxes row 12, user ruling 6: `citations_lineage` lets a value, figure or table
  computed only from chosen inputs stand (a choice, `boxes.lineage`); a chain holding a file or an
  unknown call is refused as before; a shown table's or figure's box is `report.render.receipt_box`'s
  (one decision for the page and the job).
- 2026-11-28 — Phase 3 step 6 row K1: `react.depends_on_tools` checks a link's `depends_on` tools against `turn.pipeline_target` (none: nothing to check) in place of the process-wide target; the lead's cycle sets it from its seat's grant (`roles._pipeline_target`), and `_ChainDriver._build_session` passes the same toolkit as `build_authoring_session(target=…)`. The pre-submission brief check (`_brief_unready`) passes the session's target; a turn naming `depends_on` tools with no target raises (a wiring fault, never passed as checked); `drive_authoring` passes its grant too (review K1 F1–F3).
- 2026-11-28 — Phase 3 step 6 row K4: the chain moved to the unit's coding pipeline (`units.pipeline`: `Chain`, `Group`, `Pipeline`); `roles._ChainDriver`, `_authoring_result`, `_chain_decision`, `_compact_coding_span`, `_unanswered_call_ids`, `INTERRUPTED_LINK`, `recorded_chain`, `_pipeline_target` are re-exports; `LeadCycle` holds only `rounds_left`; `run_cycle` begins the pipeline's chain and passes its tools as extra tools (`read_only_source(pipeline=, extra_tools=)`); `ReadOnlyToolProvider` lost its pipeline branches (`_authoring_declared`, `_no_session_text`), keeps `authoring_session` for `drive_authoring` (its tools from `units.pipeline.session_tools`) and gained `pipeline`; `react.CODING_PIPELINE_NAMES` orders the pipeline's tools before other extras; `execute_author_chain`/`execute_submit`/`execute_respond_to_review` take the holder's chain; `lead_rules` no longer holds the open-session clause (the pipeline's exit rule, `Unit.validate`); `_cycle_instruction(authoring: bool, …)`; `load_prompt(..., pipeline=)` reads `coding_pipeline.md` after a granted unit's role file; `compaction.turn_chain`, `chain_block`, `_link_start`, `seat_links` and `loop_hooks.Segments` read the holder's pipeline.
- 2026-11-28 — Row K4 review fixes: `AnalystLeadAgent._cycle_source(workspace=, cycle=, authoring=, outcome=, messages=, **links) -> (provider, chain)`, the one assembly of a cycle turn's source and chain (`run_cycle` and the tests' `holder_source` call it); `coding_pipeline.md` opens with the chain's mechanics (the four paragraphs), then the sections; `drive_authoring`'s system prompt is the lead's prompt, so its text is the same and its order moved (the benchmark test reads it with `pipeline=True`).
- 2026-11-28 — Phase 3 step 6 row K2: `_commit_and_advance` raises an account-wide failure (`exc.account_wide`, a co-lead model call refused for the whole account during a merge-queue landing's re-review) as the run incident it is, instead of answering "Not committed"; a landing that gives the change back (`merge_queue.LandingReturned`, a `RuntimeError`) still reads "Not committed: …" with its own text.
- 2026-11-29 — Phase 3 step 6 row K5: `run_cycle` takes no `author_budget` (its credits are the toolkit's pool; `LeadCycleOutcome.author_budget` is the pool as the cycle left it) and offers authoring on every cycle of a granted seat with a toolkit root; `_cycle_instruction(…, credits=)` names the credits left and says independent links open at once; `_restored_source` and `_carried_by` no longer charge credits (the pool replays from the ledger) and map closed links to briefs by tool; `react._advance(chain, session)` closes the link the session ran; `execute_author_chain` opens every ready link beside a running one; `drive_authoring` holds its session in `run_control.authoring_sessions`.
- 2026-11-29 — Row K5 review fixes: `execute_author_chain` refuses at an empty pool, filing nothing; `message_tool_def` declares `coder` for a holder's coder; `author_chain`'s description and `coding_pipeline.md` say independent links open at once; `compaction._link_start` matches the asked link's group by brief id or number; `_restored_source` reads `units.pipeline.recorded_links`.
- 2026-11-28 — Phase 3 step 6 K9 follow-up: `execute_wait_coder` takes the holder's chain; `_close_unstarted` and `_start_failed_text` close a link whose coding program did not start as `start_failed` at the holder's next wait or submit (no gate, no submission); `_read_coder_news` names that failure as the program failing to start.
- 2026-11-29 — K3f+K9f review rulings: `_close_unstarted` returns the chain's closing sentence and the holder's messages that reached no program, word for word (`_undelivered_text`; R3); with no chain (`drive_authoring`) the notice claims no closed link (`_start_failed_text`; R5); `CodingProgramDoesNotStart(RunIncident)`, a coder member's second start failure in the run (C3).
- 2026-11-29 — Phase 3 step 6 row K6: `author_chain_tool_def` takes `coder_member` and `colead_member` (nullable member names, CLAUDE.md §9.7 Kind B); `execute_author_chain` asks the chain's `choose_layout` before filing and answers its refusal (the passing pairs named) with nothing filed; `spawn_tool_def(children, author_tools=())` declares the child's `grant` (`spawn`, `author_tools`, `max_agents`, `max_depth`), its description and the argument's worded positively.
- 2026-11-29 — Row K6b: `REGRANT_TOOL`, `regrant_tool_def(children, author_tools=())` (a child's address and its new grant); `_grant_properties(children, author_tools=())`, the grant fields `spawn_tool_def` and `regrant_tool_def` share.
- 2026-11-29 — Phase 3 step 6 row K7: `AnalystWorkerAgent.analyze` takes its toolkit first (`Unit.take_toolkit`: its pinned view moves to the head at a fresh turn), so the catalogue it appends to its task names what its REPL can run; the chain's notice of a landing reaches its task's message in `Unit.run_turn`.
- 2026-11-29 — Phase 3 step 6 row K8: the lead's `_restored_source` hands its chain to `units.pipeline.Chain.restore` (links the run stopped in are restored: adopted, landed again or reopened, never closed as interrupted); `INTERRUPTED_LINK` and the `recorded_links` re-export are gone from `roles`.
- 2026-11-29 — Row K8 (after K7's merge): `compaction.seat_links` reads a `coder.session_start` naming an open link's number in the same round as that link's session built again at a resume (reopened, landed again or adopted), not a new link, so the holder's next compaction forks no link that is closed.
- 2026-11-29 — Row K8 re-review ruling 2: `seat_links` reads a link a stop ended (`stopped`) and its reopened session as one link, open again.
- 2026-11-30 — Store retire row: `brief_records` passes the store's text for a record of a retired product
  (`store.records.RetiredText`: retired by the human on <date>: <reason>) in place of "holds no version".
- 2026-11-30 — `author_chain` takes its chain as one list, `links` (user ruling), the link object once in the
  strict schema: 14 union-typed parameters with its member fields, inside Anthropic's 16 (the
  `first_link` + `additional_links` split counted 26, refused live, LV6). An empty or missing `links` is
  refused by `execute_author_chain` ("File at least one link: …"), nothing filed; a link's problem is
  named `links[<i>]`. Still strict.
- 2026-11-30 — Dead code removed (main's ruling): `AgentRole._call`, `_structured_loop`, `_structured_retry_cap`
  and `_record_context_edit` (no production caller; the loop records context edits through
  `harness.context.record_context_edits`, which the context-editing tests now drive through
  `compaction.context_host`); the config key `structured_retry_cap` is retired (preflight `config_keys`).
- 2026-11-30 — `StoreUnreachable` moved to `store.records` (main's layering ruling: the store owns its outage
  error); `brief_records` imports it from there.
- 2026-11-30 — `roles.claim_texts(report, *, own_source)` split out of `cited_receipts` (behaviour
  unchanged): a filed report's claim texts and the handles it names, which `monitor.metrics` counts by box;
  `_one_turn_at_a_time` sets `monitor.events.CURRENT_INSTANCE` to the seat's `agent_key` for the turn, so
  each `cost.call` names its instance.
- 2026-11-30 — The overseer's verdict: report class `overseer_verdict` (`report_jobs.OVERSEER_CLASS`, jobs
  `overseer_written` (parse) and `overseer_rules` (route), both required, read from `units.overseer`);
  `react.OVERSEER_BLOCKS`/`OVERSEER_FIELDS` and their `report_blocks` branch; `prompts`: role `overseer`
  (`overseer.md`, read alone, no conventions) and `UNIT_PROMPT_ROLES` (the prompts a unit definition may
  name); `roles._team_for_role("overseer")` is team `overseer`.
- 2026-11-30 — The overseer reviews `spawn` only (user ruling): `OVERSEER_BLOCKS` and `overseer_verdict`'s
  wording speak of the spawn.
- 2026-11-30 — Main's ruling C3 (topology experiment): a prompt describes only the channel tools its unit holds.
  `prompts.CHANNEL_TOOLS`, `render_channel` and `load_prompt(..., channel=)`; with every channel tool held the
  text is byte-identical to before (checked against every role, pipeline and runtime note).
- 2026-11-30 — Main's ruling F3: `list_peers_tool_def(spawn=)`, `wait_for_reply_tool_def(spawn=)` and
  `execute_wait_for_reply(..., spawn=)` name child units only for a seat holding `spawn` (default `True`: as before,
  byte for byte).
- 2026-11-30 — `react.definition_summary(name)`: a definition's template `summary`; the `spawn` tool's
  `definition` description and `list_peers` read it (`_PEER_ROLES`, a hand-written copy, retired).
- 2026-11-30 — Row 6a N: `spawn_tool_def` asks for the child's `name` (required: a short identifier, the child's
  address and receipt source); `REBRIEF_TOOL`, `rebrief_tool_def(max_briefs)` (a child's name and its whole next
  task; declared with `spawn`, `units.spawn.SpawnRight.tool_defs`); `TASK_BRIEF_ID`/`TASK_BRIEF` (`brief_type("brief")`);
  `report_jobs.TASK_BRIEF_CLASS` (`brief`) in `REPORT_CLASSES`, `FITS` and `required_jobs`. Neither tool is strict.
- 2026-11-30 — Row 6a M: `sent_media = {"images"}` on `ReviewerAgent`, `AnalystLeadAgent`, `AnalystWorkerAgent` (their tasks carry figures, CLAUDE.md §6; the librarian's papers fall back to the local parse, so it binds none); a spawn or a seat edit naming a member that does not take them is refused (`Unit.missing_media`). The media a unit is sent belongs to its kind and moves with row S's merge of lead and worker into one analyst class. `spawn_tool_def(children, author_tools, *, models, defaults)`: the optional `model` (enum of the choices, one line each, and each definition's default).

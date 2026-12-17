# `auto_research.agents` — per-role wrappers

## Purpose
The roles' code: the three unit roles (reviewer, librarian I/O, analyst) as thin subclasses of
`units.unit.Unit`, each holding only its turn's task adapter; the bare loop host
(`AgentRole`) the co-lead and the status monitor run on; the in-process tool providers
(`react.py`: `SandboxToolProvider`, `ReadOnlyToolProvider`; `librarian_tools.py`), the report
editor (`report_edit.py`), the shared paper reader (`paper_tools.py`), the session history read from
the ledger (`history.py`) and the roles' side of compaction (`compaction.py`, `loop_hooks.py`).
The loop is the harness's (`harness/DOCS.md`), the MTA rules the guard's (`guard/DOCS.md`), the
definitions the units' (`units/DOCS.md`). Local retrieval has no LLM role
(`retrieval.text_search_paths`).

## Architecture
**The three unit roles are units (Phase 3 step 1, C2; one analyst since step 6a row S).**
`ReviewerAgent`, `LibrarianIOAgent` and `AnalystAgent` subclass `units.unit.Unit` (`units/DOCS.md`),
named by `definition_name` (`config/units/<name>.yaml`; `UNIT_CLASSES`). Every turn answers a minted
brief (`Unit.run_brief`, its `_brief_turn` the role's), and the root holding the human edge runs
`ReviewerAgent.route_turn` (the router's, `graph/router.py`): each builds the turn's task message
(`Unit.seed`), report workspace and in-process source, never mutating a configured provider (every
team unit executes, user ruling 2026-12-04 1: the reviewer and every analyst through
`Unit.execution_source`, the reviewer's `read_paper` and `text_search` as its extra tools; the librarian
its own `LibrarianToolProvider`, holding that source's granted tools as extra tools), runs
`Unit.run_turn`, and reads the filed report back. A child's delivered
report reaches its parent through the spawn registry (`units.spawn`): `receive_child_report` folds its
placed figures into the parent's catalog (an analyst's slot `<child>`, labelled `[<child>:k]`; the
reviewer's by receipt handle) and the parent may cite what it cites. Caps, free and terminal tools and the `turn_end` validator chain come
from the definition. `AgentRole` is the bare loop host the co-lead and the status monitor run on.

**The loop (every role).** `AgentRole._react_loop` runs `harness.loop.run_loop` (`harness/DOCS.md`:
dispatch, budgets and the grace window, silent turns, fault containment, the ledger's
`tool_call`/`tool_result`/`no_report` lines) over the provider's tools with the report tool set
(`guard.report`) and, on a unit seat, the quick channel (`guard.channel`) composed beside them,
with the hooks `loop_hooks.role_hooks` lists. Caps come from the definition: `cap` bounds the
budget-consuming iterations (those calling a tool not in `Unit.free_tools`; `wait_for_reply`,
`list_peers` and the report tools are free), `absolute_cap` (`react_loop_absolute_cap`) every model
turn; both open `react_grace_rounds`, then `ReactBudgetExhausted` (§2b, ruling D4 2026-10-18). A
document a tool attaches (`ToolOutcome.documents`, e.g. a PDF from `read_paper`) rides the tool
result that opened it (`ToolResultPart.documents`, R2), once: one the conversation already carries
is not attached again. A tool's figures ride its `ToolResultPart` (`figures`), so the adapter renders
them inline at that turn on every later call; the returned `figures` list feeds the report's figure
catalog. No role composes a structured answer over its trajectory: a unit's report and the
co-lead's verdict are each the one it filed through `turn_end` (`_call_over_messages` deleted, RC3).

Tool surfaces live behind
the `ToolProvider` protocol in `react.py`: `SandboxToolProvider` (analyst science
tools in the `PersistentSandbox`; every call's arguments are the model's completed by the runtime —
the `bash_exec` folder and shell environment, each `record` argument pinned to its store's current
version (`record_versions`, step 0b; a version the model names is checked to exist, and every
toolkit call runs inside the unit's store bracket, `store_records`, which records what it read and
wrote in a store on its receipt, S5), figure outputs under
the call's own folder (2026-11-04; the analyst's `figures/` before), every `output`-kind argument in the call's own folder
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
Live-verified 2026-07-28 and enabled; `store_roles`: a tool whose manifest `writes` a store where the
unit holds `reader` keys is refused before it runs, "this tool writes store <s>, where you hold reader
keys; brief or ask an analyst that produces it", the tool staying declared; `space` (module retire, RT4):
`store name -> refusal text | None`, read at each call of a tool whose manifest `writes` that store, its text
the refusal (`store.retire.space_refusal`: under `store_min_free_gib`, naming the run's units that may retire
products, or the human's command), `ReadOnlyToolProvider`
(the co-lead, the overseer's review source and the benchmark's `drive_authoring` — in-process
`read_file`, and `list_dir` for the co-lead and the authoring driver alone (`list_dir=True`, the default;
a team unit's provider is built with `list_dir=False`, row D1), answered by the unit's **opener** (`opener=`, `sandbox.opener.Opener`, step 3):
the file is opened in the unit's own jail, which mounts exactly its reach, and read here from the
descriptor it hands back; no path rule is left in this process (`PathGuard` retired, L1d). `roots`
names the reach's folders in each tool's description and in the `path not permitted` answer a path
outside the reach gets, so the model self-corrects instead of guessing; without an opener nothing is
readable. An executing analyst's `read_file` goes through its own opener the same way (`SandboxToolProvider`,
`opener=`), its `/tmp` the unit's own ([F29]); it lists folders in its shell (`bash_exec`, which keeps
what its jail mounts). `read_file` on a folder answers `<path> is a folder; list it in your shell (ls)`
(`FOLDER_HINT_SHELL`), or, from a provider declaring `list_dir`, `... list it with list_dir`
(`FOLDER_HINT_LIST_DIR`); `SandboxToolProvider.refused` refuses nothing today (row D1 removed the
builtin listing's reach check with the listing).
A path the opener answers absent that names no root of the reach (as configured or resolved, nor
the unit's `/tmp`) is refused as before (`OutsideReach`; an executing unit's refusal mints nothing); one
inside the reach is answered as a missing file. A `SandboxToolProvider` given `receipts` and no
`opener` raises `ValueError` at construction: its calls' inputs could not be hashed. `read_file` — the same one every role has, executing analysts and the status monitor (host-side, its own ledger) included —
reads **by line range** (`offset`/`limit`, default `_DEFAULT_LINE_LIMIT`=1000 lines and at most
`_MAX_WINDOW_CHARS`=100,000 characters, each line capped to `_MAX_LINE_CHARS`=2000 with a marked
cut) via `execute_read_file` / `_read_lines`, returning
`cat -n`-numbered lines; when the file is longer than the window the output ends with a note naming
the next `offset`, so a reader can page through long toolkit source instead of reading blind (F8) —
truncation is signalled, never silent. It is text-only; its description names the turn's PDF reader
(`open_paper` when declared, else an extra `read_paper`, else none). Also an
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
whenever a `web_source` (Tavily) is attached — standard on the reviewer, every analyst and the
co-lead (an executing analyst's via `SandboxToolProvider`). No unit queries a store's catalog
in-process: `catalog_query` and `store/query.py` were dropped (row D1, user ruling 2026-12-04); stored
data is found through the toolkit's catalog tool (navigation), and receipts an earlier run minted under
`catalog_query` still read as "a catalog listing". `web_search` returns the top-k
results (title/URL + the provider's query-aware teaser, uncapped by us — the `limit` is the only
cap); `web_fetch(url, offset, limit, depth)` reads one page in full as Markdown (Tavily Extract,
`depth="advanced"` default) and pages it exactly like `read_file` (shared `_page_text_lines` +
resume footer). The `WebSource` client is lazy so attaching it never reads the key at construction
(`TAVILY_API_KEY` is a launch preflight requirement)),
`LibrarianToolProvider` (librarian, `agents/librarian_tools.py` — search, read in full, report,
`turn_end`; see below). No role makes a structured call over a payload (`AgentRole._call` removed
2026-11-30, no caller); a unit role has no tool-less path (a reviewer or an analyst without its sandbox
and registry raises before any model call).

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
report (child→parent) is a per-turn JSONL the agent ReAct-refines **through tools**,
so analysts keep their read-only discipline (the runtime writes; the agent never touches disk).
Both providers grow the pair when a `ReportWorkspace` is attached (`report_path` + `report_model` +
an append-only per-source figure `catalog`): the draft document's `# figures` lines (`{source,
index}` handles) are resolved against the catalog → the ordered `figures`, and the JSONL is
persisted. **`review_report` was erased (human ruling B18, 2026-10-18)**: an edit needs no full
re-read — each write/edit reply shows the changed lines and an outline, and a refused call shows
the draft whole, text only (in B9 live an executing analyst called it 17 times, each attaching the whole
24-figure catalog, ~43k image tokens, $4.40 in one turn). What it alone provided now appears where
the thing first does, text only: an executing analyst's tool result names every figure it produced
with its citable label (`[self:k] caption`, the sink's index, stable across calls); its task lists
the labels of earlier turns' figures (`your_figures`); a child's delivered report names each figure
it placed with the label its parent places it by (`[<child>:k] caption`, `receive_child_report`), the
images attached once per session within the budget (step 6a row S); receipts are named on every tool result; the librarian's refusals list the documents it
opened in the pass. Figures are cited, never attached directly: the resolver
(`resolve_figure_citations`) refuses an out-of-range / unknown-source handle and keeps a
doubly-cited figure once — **citation is the de-duplication**.
An analyst's catalog holds the source `"self"` (its produced figures, appended live during the loop
via `figure_sink`) and one source **per child** (the figures each child's delivered report placed,
`receive_child_report`, deduped by file and hash), append-only for the unit's life across its turns,
which is what closes the "last-round-only figures" leak; the reviewer places a child's figure by its
receipt handle. Round files are `<role>_round<n>_report.jsonl`
(`sandbox.workspace.round_report_path`; `n` = the unit's own turn count). Both tools are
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
provenance and the router read it unchanged; a field left at its model default renders as an empty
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
`depends_on` (`Dependency`); an analyst's `tool_request` uses the same types (`arguments`,
`returns`, `validation_data`, which may stay empty for the holder to complete from the catalog). It
replaced the `- STORE | BUCKET | KEY | VERSION_ID` record line and the `- kind: description` check
item, which read prose holding three `|` as a record. Each tool's description lists the role's blocks with one line of meaning each
(`report_edit.layout`), then the role's own text (`_FIGURE_SOURCE` and `_ANALYST_EVIDENCE` for an
analyst — `self` for its own figures, a child's name for that child's — or the workspace's
`edit_description`).
Every tool description stays within 2048 characters (what an MCP client such as the Claude CLI shows
of it; stateless review AC): how `old_string` is written rides its argument's description, and each
brief's purpose and layout ride the `report` argument's (`_with_briefs`).

**Briefs on edges (row BR, CLAUDE.md §9.8, ruling 2026-11-04).** A brief is a report of the turn on
one outgoing edge, never a field of the result report: one type (`BriefType`: model, blocks, the text
fields whose handles its check reads, `receipted`) per kind of edge, `BRIEF_TYPES` — an analyst's
`tool_request` (`AnalystToolRequest`, `TOOL_REQUEST_BLOCKS`; the `what_to_probe` and `follow_up` briefs
went with step 6a row S: a parent's brief to its child is a spawn's or a rebrief's, class `brief`) —
and a holder's tool briefs `spec<n>` (`TOOL_BRIEF`, `ToolSpec`, receipted). A report kind names the briefs its unit writes
(`units.definitions.ReportKind.briefs` → `ReportWorkspace.brief_ids`); `write_report(report=<id>)`
creates one, `edit_report` edits it, each checked by its schema on every write and by
its class's jobs at `turn_end` (row RC0: its handles, its records, a link's dependencies), locked by `turn_end`; only a tool brief is minted
(its commit receipt names it as parent; ruling BR Q1). A filed turn's briefs are the unit's
`filed_briefs` (`units.unit`); one write/lock/version path for every unit, and one transport: the spawn
registry puts each in the parent's inbox with the child's report (`units.spawn`, kind `brief`).

**The report form and its diagnostics (A1–A4).** One definition, stated in the role prompts, the
schema field descriptions and the block hints: `summary` a 3–5-sentence briefing; `findings` the
results, one item per result citing its receipts; `figures` the placed figures; `status` the
outcome. Notes on a saved draft: findings empty where `turn_end` will require them (`succeeded`), and — ruling A2 — a **warning whenever the summary is
longer than the findings combined** (`report_shape_notes`), for a report that carries results.
`turn_end` shows the same warning (`report_warnings`, `execute_turn_end(..., warnings=)`) after a
refusal's fix line, or after "Turn ended." as "Your report is filed as it stands. Note for your
next report: …". Parameter markup in a text field is saved as text (ruling A1, "no special case"):
residual, a draft whose fields all sit in `summary` reads as an honest `failed` and is filed unless
another check refuses. `turn_end` refusals name the block and the fix: an analyst's `succeeded`
report with no findings is refused (A4; a blank item is no finding, `_filled`); an empty summary is
refused, a `failed` one told to say what was attempted and what blocked it (main's ruling S2-11); the
figure refusal (an analyst whose own tools produced figures and places none) names `# figures` with
an example line. The librarian's handle refusal says the document must be opened
in this pass (`captures` is per pass) with `read_paper` or `web_fetch`.

**The quick channel (`message`, E12, 2026-09-25).** Every unit — the starting seats and every
spawned child — is on one `hitl.router.SeatRouter` (`units.wiring.attach_channel`), and `Unit._react`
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
opens any receipt of the run (view is global, user ruling 2026-10-27), a paper as its PDF; a toolkit
result (user rulings 2026-12-01/02) reads `<handle>  <tool>`, then "Arguments:" as a reader takes them
(`_arguments_view`, from `provenance.refs.call_arguments`: a reference as written, `h#/pointer`, a
typed parameter with its reason, a store record as `store:bucket/key@version`, an absolute path (or a
file the call read, named relative) as its file name, the call's output folder said so, each `Receipt.defaulted` one marked "the manifest's default"; "none", "not
recorded" and "no longer read back" told apart; a written ⟦ ⟧ printed as a bracket), then "Result:"
and the text as before, then `PROVENANCE_HEAD`, "Full provenance, newest first (outputs ← tool ←
inputs):" (`_provenance_view` over `provenance.boxes.provenance`, read as a lineage: one line per call
the result rests on, `<what it produced: its result, then its figures and products>  ← <tool> ← <its
first input>`, each further input on its own line under the first input's arrow; references as
written, files as `name (handle)` or `name (no receipt)`, store objects as `store:bucket/key@version`;
a product or figure a later call read is named on its own call's line; newest first by the store's
minting order, the oldest line the origin; past `view_receipt_provenance_lines` (30) calls the older ones fold into
`… N earlier calls; view_receipt <each folded call a shown call took> continues the chain`, then the
first `view_receipt_provenance_origins` (30) origins, the calls that took no earlier receipt and named no reference, in the same newest-first order, then `… N more origins (calls that took no earlier receipt)`; a paged view shows the arguments and the provenance on its first
window only. The human's text is a nudge (never a
receipt); the files the human sends are the sender's receipts (`hitl.attachments`). The channel's
hook (`guard.channel.ChannelGuard`, by tool name) also holds `turn_end` while a seat this one resumed is still in its turn, and in a resumed turn
declares exactly the finished turn's tool set, refuses the tools that would re-file
(`edit_report`, `author_chain` — the filed report is final; a chain opens only in a fresh, brief or
job turn) and accepts
`turn_end` without touching the report. The co-lead and the status monitor get no router, so
their loops are exactly `_react_loop`. The providers themselves carry no human tool.

**A holder's authoring tools (`message` to `coder`, `submit_for_review`, `respond_to_review`).** These are
the unit's coding pipeline's (`units.pipeline.Pipeline`, row K4; `units/DOCS.md`): while the turn's
chain authors (`Chain.authoring_enabled`; declarations never shrink mid-conversation), the channel
adds the address `coder` to `message` (with an optional coder-only `mid_turn`; `CoderLink` built by
`Pipeline.coder_link`) and the pipeline's tools join the turn's read-only source as extra tools,
declared before its other extra tools (`react.CODING_PIPELINE_NAMES`). Every `_ChainDriver` below is
`units.pipeline.Chain` (re-exported as `roles._ChainDriver`); its open link is a `Group`. A text to `coder`
(`guard.channel.Channel._to_coder` → `execute_coder_message`, labelled `[Message from
<holder>]`) steers the live coder (the holder owns the plan, the coder executes); a halted session's
answer (`send` → `"not_run"`, the run is stopping) is `guard.stop.NOT_RUN` for `message`, an error.
`drive_authoring` halts a session registered while the run is ending and ends as the stop does.
`submit_for_review` (`execute_submit`) runs the CI pipeline (the gate), then, on a pass, the
provider-decorrelated co-lead review, and **commits on gate-pass ∧ review-pass**: the holder never
self-approves. The gate is a wall the holder satisfies only by messaging the coder; the review is
debatable (`respond_to_review`). Both drive the same `AuthoringSession` primitives as
`merge_flow.propose_and_pr`, bounded by the link's submission cap and `react_loop_absolute_cap`.
**Each stage retries its own infrastructure failure** (user ruling 2026-12-17; `tool_author_stage_retries`):
`_submit_now` runs the gate through `AuthoringSession.gate_stage` (the CI pipeline again on the same tree while it
could not judge the change for a passing cause) and, in a chain, the review through `review_stage` (a fresh co-lead
review turn over the same tree and CI report while the co-lead fails for a passing cause); with no chain
(`drive_authoring`, the benchmarks) the review is `run_review_step`, a failure raised at once. `_respond_now` runs
the reconsideration through `review_stage(last_gate, lead_rebuttal=...)` (the same rebuttal and prior verdict on
each attempt) and a persuaded co-lead's re-gate through `gate_stage`. The submission (`submits_used`) or debate turn
(`debates_used`) is counted once per call, never by a retry; a stage whose retries are spent, or whose failure is
likely to recur, is one counted error result naming the stage and its cause (`_gate_infrastructure_failure`,
`_colead_failure`; a spent one names its attempts), nothing committed. A stop's cancel during a gate stage leaves the
submission uncharged.

**The holder waits on its coder; it does not poll (`wait_for_reply`, 2026-09-24; renamed from
`wait_coder` by E12).** The coder runs beside the holder: a text to `coder` returns at once, **queueing** a
message for a working coder as its next turn (`mid_turn=true`, or any reply to an open coder
question, steers the running turn instead). While a coder is working, `wait_for_reply(timeout_s)`
(`execute_wait_coder`) parks inside the tool call on `AuthoringSession.wait_for_event` and returns
when the coder's turn ends (with its narration), a message reaches the holder's inbox (the coder's own
question arrives there as `[Message from the coder]`, as does a human steer — delivered by `_react`'s
drain), or the timeout passes. A timeout under `coder_wait_floor_s` is **raised** to it, never
refused; every return starts `[waited X of Y; coder working, Z into its current turn]`, the holder's
clock. `wait_for_reply` is free in every seat's loop. `submit_for_review` on a working coder waits
for it to stop (up to `coder_wait_max_s`) before the gate runs, and hands back a message instead of
gating. `_ChainDriver._open` wires the holder's `RunControl.steer_event(agent_key)` into each link's
session. A link whose coding program did not start (`AuthoringSession.start_failed`, step 6 K9
follow-up) is closed by the holder's next `wait_for_reply` or `submit_for_review` (`_close_unstarted`,
`execute_wait_coder(session, arguments, chain=None)`): the result says the coding program failed to
start, an infrastructure fault outside the coder's work, closes the link as `start_failed` through
the chain, runs no gate and counts no submission; `_read_coder_news` words the same failure the same
way.

**A holder's turn (step 6a row S; rows K4, K6).** Any unit whose grant names `author_tools` holds the
coding pipeline for every turn (`Unit._seat_react` → `units.pipeline.Pipeline.open_turn`): one ReAct
loop, ending on `turn_end`, its report its result. `author_chain` (`LEAD_FORM_TOOLS`) is a *brief* to
the coding pipeline, never a terminal: each link is a brief report of the turn (`spec1`, `spec2`, …,
`execute_author_chain`), the drive tools (`submit_for_review`, `respond_to_review`,
`wait_for_reply`) are declared for the whole turn and free (`Unit.free_tools`), and a closed link's
span is cut from the conversation and replaced by its record. `author_chain` takes the chain as one
list, `links`, with no `minItems` (user ruling 2026-11-30; DeepSeek's strict mode refuses it), and
refuses an empty one naming what to file ("File at least one link: …", nothing filed); each field's
prose is its model's `Field(description=…)`; the declarations never shrink mid-conversation; the chain
advances on a tool result, so one loop spans a whole chain and a dead link is a sentence, never the end
of the turn (before A7 a filed form ended the cycle: slot 1, 2026-09-11, ended with 11 of 12 credits
unspent). When the turn ends the chain is closed
and released (`Unit._close_holder_turn`; released even when the close raised, a close's fault after
the turn's own failure recorded as `analyst.lead.cleanup_failed`, both event names kept for old
ledgers) and the briefs it filed, as they ended, are kept (`analyst.lead.chain_state`, labelled
`(turn N)`) and restated after every cut of the
holder's later turns ("Your briefs of earlier turns, as they ended:", `compaction.chain_block`, C4). A
holder files no `tool_request` (`Unit.report_briefs`); an analyst without the grant files it to its
parent. One report class, `analyst_report` (`AnalystReport`: summary, findings, uncertainty, status
succeeded|failed, figures), its jobs `orchestration.yaml` `report_jobs.analyst_report`.

When a `RunMonitor` is injected, role wrappers record high-chatter input,
parsed output, raw model content, attachment counts, and errors. These records
are for human inspection only and are never fed back into runtime prompts. Model-backed
role events include the configured model string in monitor payloads, and each
ReAct tool result gets a compact monitor event (tool name, ok/error status,
result character count, and figure count) before the iteration summary.

Critical: **runtime LLMs never see `CLAUDE.md` or any `DOCS.md`**
([CLAUDE.md §4](../../../.claude/rules/prompts.md#4-claudemd-and-docsmd-are-build-time-only)).
Only the file in `prompts/` plus task data goes into the model.

Current role capability surfaces:

| Role | Tool surface | What "one task" means |
|---|---|---|
| Librarian I/O | `LibrarianToolProvider`: arXiv/ADS/web search, full-text reading of papers and pages (each minted as a receipt), local text search, `write_report`/`edit_report`/`turn_end`. | One research pass: a `LiteratureReport` whose findings cite, by handle, the documents it read. |
| Local retrieval | Pure-Python `text_search_paths()` over SQLite. | No runtime LLM role; returns local paper paths for reviewer attachments. |
| Analyst (executing) | `SandboxToolProvider` over the declared toolkit's manifest tools in a persistent REPL per environment, the builtin shell server's `bash_exec`, `list_env` / `use_env`, `read_file`, `web_search` + `web_fetch`. | Runs the analysis tool chain inside its brief turn, then files a grounded `AnalystReport` with its figures. |
| Analyst (coordinating) | `ReadOnlyToolProvider` over run artifacts, papers, and `research_toolkit`; `web_search` + `web_fetch`; the coding pipeline's tools (`units.pipeline`, row K4): `author_chain` + `submit_for_review` / `respond_to_review` and `message` to `coder` while its turn holds the pipeline; `spawn`/`rebrief` of its working analysts. | One brief: cut it into tasks, spawn analysts on them, weigh their reports, drive the coding chain when a tool is missing, and file through `turn_end` the analysis that answers the brief. Also answers author questions. |
| Analyst co-lead | `ReadOnlyToolProvider` over the **toolkit worktree** (`include_text_search=False`) + `web_search` + `web_fetch`. | Provider-decorrelated **code review** of one authored tool: brief-match, Layer-B check adequacy, no-fabrication second pass, subtle bugs (§9.3 step 4). |
| Reviewer | `ReadOnlyToolProvider` over run artifacts, figures, papers and the toolkit (to read tool source and `TOOL_MANIFEST`), plus `read_paper`, `text_search`, `web_search` + `web_fetch`. | Hands its children their work inside its turn (`spawn`, `rebrief`), reviews their reports, and files the report the router sends to the human. |

**Session history lives in the run ledger (`agents/history.py`, B1, 2026-10-18).** Every ledger
event that adds to a conversation carries `data["history"]` (`HISTORY_KEY`), a part naming what
it adds: `turn_start` (a fresh turn id, an optional `base` — an earlier turn of the same actor and
the view applied to it, with the count of seed messages it supplies — the seed messages after the
base as `seed_json` (figures ride their messages), the task's receipt handle: analyst,
reviewer),
`user` (an appended user message: steer, inbox text, grace notice, the silent-turn nudge recorded
as `*.nudge`), `model` (one returned turn whole on `*.model_turn`, level 9, as `response_json`:
prose, thinking, tool calls with their provider fields — `bytes` tagged as base64 — plus
`in_history` and the declared tool set: `tools_sha256` on every call, `tools_json` whenever it
changed within the turn), `tool_result` (on the existing `*.tool_result`
event: the figures with their receipt handle and full reference, the documents, the call's
`result_receipt`), `results_end` (on `*.tools`: the batch closes into one tool turn; `suffix` is
the grace countdown) and `rewrite` (on `analyst.tool.compacted`: a holder's link cut, replayed
with `_compact_coding_span`; on `*.compaction`: a compaction record (`op: "compact"`, version 2;
an older ledger's segment boundary is replayed too), replayed with `compaction.apply_compaction`). Messages and turns are JSON strings inside
the part because the ledger sorts each line's keys, and a resend must keep a tool call's argument
order. The turn id is fixed before the loop (`_react`, `resume`; a holder's turn hands it to its
chain) and every part names it, so a background resume beside a new turn of the
same seat never interleaves; a resume that ends unfiled still becomes the base of the next.
`history.rebuild` / `turns_for` /
`conversation` read an actor's turns back from the JSONL file (or a chatter-10 monitor's memory)
and give, per turn, the conversation as it ended and every model call's input (messages,
documents); a part naming an unknown turn, a base the ledger
lacks, a base of the wrong length, a results batch that does not answer the model turn before it,
or an in-memory monitor below chatter 10 raises `HistoryError`. A resumed turn records its kept turn as
its `base` (verbatim) and nothing again. Tests: `tests/test_history_ledger.py` (the rebuilt input
of every call equals what a recording model was sent, for an analyst turn with steer, nudge, grace,
figures and documents, a resume, an unfiled resume then another, two loops of one seat at once,
and a holder's compaction; the recording model keeps deep copies of the objects it was sent and
the key order of every argument and provider part).

**Every unit is one session across its turns (B2, human ruling 2026-10-18).** Each brief turn
(`Unit.run_brief`), job turn and the reviewer's route turn open with `Unit._history_seed()`, then that
turn's own task. **Within a turn a conversation only
grows at its end** (ruling B6): no client-side edit of earlier content mid-turn, the system prompt
and tool list fixed. **At a turn boundary** the earlier turn is compacted by the same mechanism as within a turn
(B5b, `harness.context.history_seed`): the seat's latest turn rebuilt from the run ledger (this
run's rows only; `compaction.earlier_turns`, with the tools its last call declared) becomes ONE
compaction message — the first task word for word, the exchange with the human, other members'
texts, what the runtime holds, the fork's progress and reasoning (the fork reads an earlier turn of
at least `compaction_cold_min_tokens`; a smaller one is compacted by code alone) and an index line
per call naming its receipt — carrying the newest figure sets within the image budget (B4). No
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
record's index lines (`harness/DOCS.md`), each output one `view_receipt` away. The older index view (`history.index_outputs`, one line per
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
**A delivered report attaches each figure once per session (R7; step 6a row S, main's ruling (b)).**
A child's placed figures travel with its delivery (`InboxEntry.figures`); the inbox hook
(`guard.channel.Inbox`) passes them through `Unit.attach_figures`: deduped by hash and stripped of
every figure the session already carried (`_session_figures`: its earlier turns', read by
`_history_seed`, reset for a fresh session, plus each attached since); the set is then bounded like a
boundary's (all within 40k image tokens, else the newest within 20k, one set per figure), and every
figure left out is named by receipt handle under the message's text.

**Bounds within a long turn (B5b, user rulings 2026-11-19; the record layout B5c, user rulings
2026-11-20; the mechanism in `harness.context`, the role's side in `agents/compaction.py` through
`context_host`).** One compaction mechanism, ours, for every seat and every vendor; provider server
compaction is off (`models/DOCS.md`). It compacts ALL rounds, the latest included, into ONE record
(`harness/DOCS.md` for its blocks): Pinned (the first task and every human ruling, tagged),
Milestones, ONE time-ordered conversation thread with the human and the team, the coding links
(closed: code facts from the ledger's rows (`seat_links`: `coder.session_start`, `gate.result`,
`review.result`, `commit`, `analyst.tool.link_record`; an older ledger's from `analyst.tool.authored`
and the cut's outcome, marked inferred), one line each; open: `open_link_record`, a fork
of that link's conversation only), where the work stands and how the work got here (the fork's),
the index of calls tagged `[r t @time]` (one line each, bounded, harness/DOCS.md), the paper digests,
and the resume line naming the report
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
least `compaction_cold_min_tokens` (a cold-cache compaction waits while the holder has a coding link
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
start records its `pass` and `round` (none since step 6a row S: nothing is routed by turns, so
`history.PASS_EVENTS` is empty; an older ledger's are read), the seat's own `seat_turn`, the turn a resume continues
(`resume_of`, which keeps that turn's place) and the local zone (`tz`, `utc_offset`)
(`loop_hooks.turn_place`, `history.turn_places`; an older ledger's places are inferred and marked
`~`). **Every coding row names its link** (B5c): the session's monitor stamps `link` and `brief_id`
on every row it records (`merge_flow.LinkTagged`, filled at `_ChainDriver._open`), the holder's calls
that drive the chain carry them on their `tool_result` line (`guard.channel.CoderEvent.wrap_tool`),
and each closed link's record is a ledger row (`_ChainDriver._record_link`:
`analyst.tool.link_record`). **A holder's coding
links are segment bounds** (B14 (c)): a link closes inside the tool call that ends it, and at the
next complete tool round `_ChainDriver.apply_cut` keeps the conversation up to the opening call
word for word, rewrites its answer to the outcome — every link closed this turn, one record each,
oldest first (B5b: a later cut no longer overwrites an earlier link's record), plus what the closing
call answered, then what code restates — and removes the link from the end; `close()` applies the
last one after the loop. The outcome is code's facts alone (`_outcome_for`; user ruling 2026-12-02:
no fork summarises a closed link). **What code restates (C4):** the seat's exchange with the human word for word
(`AgentRole.human_exchange`: every text it sent the human and every human text it was shown, an
announcement included (its head in `compaction.HUMAN_HEADS` and `history._HUMAN_HEADS`),
recorded at the inbox drain and by the channel's `message` to the human (the seat hands it
`_note_human`), started from the ledger's `channel.message`/`channel.reply` events by
`history.human_exchange` for a seat in a new process; labelled as direction to follow, never a
receipt), and for a holder its chain (`_ChainDriver.state_text`: each brief's tool, state — running,
committed `<sha10>`, ended uncommitted, never attempted, queued — any patch its close saved, version,
lock (in words) and receipt; the credits left; the briefs of earlier turns as they ended), in every
compaction record and after `compaction.RESTATED_MARK` at the coding-span cut. A human
text is kept in the exchange when it is shown, so one put back unshown (D5) is kept once; a new
process restores the exchange from the ledger — what the seat sent the human
(`channel.message`) and every human text it was shown, steers included (the injection records) —
and a holder its earlier turns' chain lines (`analyst.lead.chain_state`, recorded as each turn's
chain closes; `history.chain_states`); `_chain_driver` is released even when the driver's close raises. A record is a message, never a
receipt, so it grounds nothing; a paper or figure leaves with the round that opened it and is named
by its receipt in the index of calls, to reopen with `view_receipt` or `read_paper`. The media trigger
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
(`analyst_report`, `reviewer_report`, `literature_report`), a brief kind
(`tool_request`, `tool_brief` for a chain link, `brief` for a spawn's or a rebrief's), the co-lead's
`verdict` or the overseer's `overseer_verdict` (`overseer_written`, `overseer_rules`, in
`units.overseer`). The checks live beside their subject and are named in `report_jobs._jobs()`:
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
  client's attempts are spent, as the store's own `store.records.unanswered` reads it, or whose catalog
  does not answer the retirement check (a `StoreUnreachable` already), raises
  `store.records.StoreUnreachable` naming the record (`the store did not answer the check of <store>
  <bucket>/<key> (…)`), a `harness.loop.RunIncident`: the run stops, ruling 5), `depends_on_links` (write), `depends_on_tools` (a `{"tool": …}` names a tool committed to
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
- `route` — `analyst_rules`, `reviewer_rules`, `librarian_rules`, `verdict_rules` (ruling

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
named validators (`analyst_report_problems`, `reviewer_turn_problems`,
`LibrarianToolProvider.turn_problems`, `turn_brief_problems`, `verdict_problems`,
`report_provenance_problems`) stay as readers of one report's pipeline, returning its problems' texts.

## Interfaces / Contracts
Prompt loading:
- `load_prompt(role, root=None, runtime=None, tools=(), pipeline=False, channel=None, retire=False) -> str`
  loads `prompts/<role>.md` — for a unit role
  (`UNIT_ROLES`: `reviewer`, `librarian_io`, `analyst`; the overseer, in `UNIT_PROMPT_ROLES` beside them, reads its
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
- `ReviewerAgent.route_turn(request, *, reply=None, files=(), brief=None, render=None,
  human_attended=False, key=None) -> ReviewerReport` — one turn of the root holding the human edge
  (`graph.router`, keyed `route@<n>`) as ONE ReAct loop whose only exit is `turn_end`
  (`require_terminal=True`, §2b). Its brief is the request (its receipt the turn's `task_receipt`: every
  route turn answers it, Q2), the first turn carrying the human's `brief` for the seat, a later one the
  human's `reply` (a nudge) and every file the human sent so far (`files`, `input:` receipts). It writes
  its report with `edit_report` (surface `REVIEWER_REPORT_FIELDS` over `ReviewerReport`, description
  `REVIEWER_EDIT_DESCRIPTION`), reads papers with the shared `paper_tools.PaperReader` under source
  `rev`, hands work to its children inside the turn (`spawn`, `rebrief`, `wait_for_reply`, `ask`; its
  `your_turn` names only the channel tools it holds, `units.spawn.held_channel`), and
  `turn_end` runs the `reviewer_report` class's jobs and, with `render` (a `ReviewerRender`), compiles
  the report. Its scope (`admitted_receipts`, kept before the loop): its own `rev:` receipts, the
  request, the human's files, and what its children's reports cite (`Unit.citable`). Records
  `reviewer.route.filed {report, path}`. Requires `tools`, `receipts` and `report_dir`
  (`units.wiring.wire_unit`); raises if the loop ends without an accepted `turn_end`. One JSONL per turn,
  `review{n}.jsonl`, beside the ledger.
- `LibrarianIOAgent(*, sources=None, storage=None, model=None, ...)`. `sources` defaults to
  arXiv, NASA ADS and Tavily web; `storage` to `Storage()`. Attributes the runtime sets:
  `report_dir` (its working folder; per-pass `literature_pass{n}.jsonl` beside the ledger via
  `report_record_path`), `agent_key`, and
  `receipts` (the run's one store, `ReceiptStore.for_run(run_dir)`; unwired, it takes
  `for_run(report_dir)`, so no second instance ever opens one directory).
  `last_receipts: dict[str, Receipt]` — the documents the last pass opened, by handle.
- `LibrarianIOAgent` turns run from a brief (`Unit.run_brief`; its record `literature_brief{n}.jsonl`,
  a job's answer `literature_answer.jsonl`): one research loop (above), returning the report it filed
  through `turn_end`, or raising `ReactBudgetExhausted`.
- `AnalystAgent(*, sandbox=None, registry=None, ...)` — the one analyst. Its turn from a brief
  (`Unit.run_brief`, `_brief_turn`): every analyst runs the inner ReAct loop over a
  `SandboxToolProvider` — chaining toolkit/MCP calls to completion, a holder with its pipeline's tools —
  then writes its report with `write_report`/`edit_report` (V-4), placing figures from its append-only
  catalog (`self` its own tools', one slot per child). The persisted report is read back; `last_tool_results` exposes the
  loop's `ToolResult`s. Without a sandbox and a registry an executing analyst raises before any model
  call (ruling Q3); a loop that ends unfiled raises (nothing composed, F5d), its spawner delivering the
  runtime's record of the failure to its parent. `receive_child_report(child, report)` folds a child's
  placed figures into its slot and returns their labels; `attach_figures` (on `Unit`) attaches a
  delivered report's figures once per session within the image budget (R7).
- `AnalystAgent.drive_authoring(tool_spec, *, toolkit_root, worktree_base, ...) ->
  MergeFlowResult` — **one** tool through authoring on its own conversation: build + connect an
  `AuthoringSession`, seed the coder, run the holder's loop over `message` to `coder` /
  `submit_for_review` / `respond_to_review`, read the terminal result, `aclose`. A holder's turn's
  chain (`units.pipeline.Chain`) is the same lifecycle over the turn's conversation; this standalone entry
  remains because `benchmarks/author_bench` measures exactly it (its published K=10 batches
  priced this call), so the instrument is unchanged by the cycle refactor.
- The honest terminal after a non-committed attempt is no longer a separate method, and since A7
  it is no longer a separate *form* either: the holder reads the failure in its own conversation and
  writes it into its report (`status=failed`, or `succeeded` with the findings that hold) —
  documenting the unavailable capability, never fabricating, never re-requesting the tool. The
  report flows to its parent, and up the tree to the root, the sole I/O.
- (Row C1: the co-lead is a unit, `units.colead.AnalystColeadAgent.review(task)`; what follows is the
  review as it stood before, kept for its payload, now `units.colead.review_task`.)
  `AnalystColeadAgent.review_tool(tool_spec, *, diff, gate, tools) -> ToolReviewVerdict`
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
  `sandbox.review.review_failure` classifies it: a `transient` stop (a vendor ending the response early) or an
  `infrastructure` one (its shell or CI store did not start) is a passing failure the review stage retries with a
  fresh review turn (`AuthoringSession.review_stage`, `tool_author_stage_retries`); any other is counted at once;
  `react._colead_failure` words what reaches the holder.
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
  `tests/test_live_blue_reviewer.py` (the root reports to the human and takes the reply) and
  `tests/test_live_red_reviewer.py`; librarian
  `tests/test_live_blue_librarian.py`, `tests/test_live_blue_librarian_paths.py` and
  `tests/test_live_red_librarian.py`; the coordinating analyst `tests/test_live_blue_lead.py` and
  `tests/test_live_red_lead.py`; an executing analyst `tests/test_live_blue_ref_chain.py` and
  `tests/test_live_red_worker.py`; the reviewer-only topology `tests/test_live_blue_reviewer_only.py`
  (the cells' file names kept from before step 6a). Every `turn_end` clause is frozen
  deterministically (`tests/test_report_jobs.py` for `analyst_rules`,
  `tests/test_librarian_turn_end_clauses.py`,
  `tests/test_reviewer_report.py::test_every_turn_end_clause_is_refused_deterministically`).

Reviewer report surface and check (`reviewer_tools.py`, 2026-09-24; wired into
`ReviewerAgent.route_turn` and its brief turns):
- `REVIEWER_REPORT_FIELDS`, `REVIEWER_STATUS_VALUES` (empty: the report carries no route),
  `REVIEWER_SOURCE = "rev"` (the reviewer's own receipts: papers it opens, reports it renders).
- `reviewer_turn_problems(report, *, lookup, render=None) -> list[str]`
  — the reviewer's `turn_end` door. Refuses: no report; empty `rationale`; a report missing
  title/abstract/sections/key_findings (every report goes to the human, step 6a row S);
  every citation in the report's claims (`reviewer_claims`: every prose field) that does not stand,
  an earlier published report (`report_renderer`) being a record cited for nothing
  (`check_report_fields`); then whatever `render` returns.
- `ReviewerRender(report_dir, run_id, formats=("tex",), ledger=None, retirements=None)` — callable used as
  `render(report, lookup)`: each listed format runs its own path (`tex`: render + compile;
  `html`: `report.html.render_html`, every cited value in its box, arguments rebuilt from `ledger`);
  returns model-fixable problems and keeps the last `render`/`compile`/`html` result,
  `renderer_errors` (all formats) and `html_errors` for the router.
- `READ_PAPER_TOOL`, `REVIEWER_EDIT_DESCRIPTION`.

## Dependencies
- Internal: `auto_research.harness` (the loop, tools, context), `auto_research.guard` (report tools,
  channel, tool-boundary guard), `auto_research.units` (the unit the three roles subclass),
  `auto_research.models`, `auto_research.schemas`, `auto_research.provenance`,
  `auto_research.sandbox` (registry, persistent REPL, `merge_flow`, workspace paths),
  `auto_research.hitl` (`SeatRouter`, `RunControl`), `auto_research.store` (records, catalog
  query), `auto_research.sources`, `auto_research.retrieval`, `auto_research.monitor`,
  `auto_research.toolkit_contract`.
- Depended on by: `graph` (seat wiring and the router), `hitl` (resume),
  `units` (report classes' jobs, `report_jobs.turn_problems`; providers), `guard` (report editor helpers), benchmarks and tests.

## Dictionary-level reference
- `PromptRole` — literal type for the runtime roles, mirroring `config/models.yaml` role
  keys: `reviewer`, `librarian_io`, `analyst`, the Phase-2
  `analyst_colead` (the co-lead reviewer), `coder` (the tool author) and `status_monitor`; plus
  `session_compactor`, the compaction fork's instruction, which has no model role.
- `PROMPT_FILENAMES` — role-to-filename mapping used by the loader.
- `FORBIDDEN_RUNTIME_REFERENCES` — tuple of build-time governance filenames that
  runtime prompts must not reference.
- `prompts_dir(root=None)` — returns an injected prompt root or the repository's
  top-level `prompts/` directory.
- `load_prompt(role, root=None, runtime=None, tools=(), pipeline=False, channel=None, retire=False)` — loads and validates one runtime prompt (a unit on an agent SDK: its runtime note after the conventions, rendered for `tools`; every file rendered for the channel tools `channel` the unit holds, `None` all of them, for `pipeline` → `author_tools` and for `retire` → `retire`, its tool sets holding `retire`). `render_channel(text, held=None, *, extra=())` replaces each span `<?<condition> <text>?>` (`|` any, `&` all, `!` not held, over `SPAN_TERMS`: `CHANNEL_TOOLS` = `spawn` and `rebrief` (row 6a X), plus `author_tools` and `retire` given in `extra`; no span turns on `execution`, every team unit executing, row E1; `ask` and `message` every unit holds, user ruling 2026-11-30) by its text when the condition holds, else by nothing; a condition naming another term or an unclosed span raises `ValueError`. `render_note(text, tools)` keeps each `- [<tool>] ...` note line for a unit holding that tool (`- [any]` lines when any was kept). `runtime_filename(runtime)`, `OWN_RUNTIME`.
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
  on unit seats only); `_react(*, tools, resumed=False, declared=None, **loop_kwargs)` runs
  `_react_loop` with the seat's channel (`seat_channel`; `_react_loop(channel=)` composes its tool set beside the
  provider's and adds its hook innermost), marks the seat live for the loop and keeps a turn that
  filed its terminal (`declared`: the composed set's definitions at the end);
  `has_kept_turn()`; `resume()` reruns the kept turn's normal loop (report final);
  `ensure_run_control()` makes a `RunControl` for a role run outside a run (a benchmark's holder).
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
  paper follows"), text paged, a toolkit result with its arguments and full provenance
  (`_arguments_view`, `_provenance_view`, `_argument_shown`, `_tool_name`); mints and admits nothing; what the model receives is the model-input
  sanitiser's decision, A3); `execute_wait_for_reply(run_control, agent_key,
  arguments, *, outstanding)` (a seat with no coder; `execute_wait_coder` serves a holder's coder).
- `ReviewerAgent` — the reviewer as a unit. Method: `route_turn(...)` (see Interfaces); attributes
  `receipts`, `report_dir`, and `admitted_receipts` (a property: what its latest route turn admitted
  before its loop, the request's receipt and the human's files, then what its children's reports cite;
  read by a check outside the turn, the reviewer live cells). `receive_child_report(child, report)`
  returns each placed figure as its receipt handle and caption.
- `LibrarianIOAgent(sources, storage, ...)` — the librarian; its turns run from a brief (`run_brief`).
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
- `agents/retire_tools.py` (module retire, RT3): the `retire` tool set, extra tools of a unit's
  provider (`Unit.execution_source`, for a definition holding the set). `STORE_SPACE_TOOL = "store_space"`,
  `RETIRE_PRODUCT_TOOL = "retire_product"`. `RetireContext(run_id, instance, stores, reconciler, monitor=None,
  tools=<the declared toolkits' manifest keys>)`: `stores` the bound stores of its reach by name,
  `reconciler(store) -> Credentials | None` the runtime's reconciler login (`units.wiring.run_reconciler`),
  through which it reads the catalog and acts (Q6). `retire_tools(context, scope) -> list[ExtraTool]`, each
  answer minted `Mint("result")` under `scope` (a record of where it looked, never evidence; producers
  `store_space`, `retire_product` in `provenance.store.NOT_EVIDENCE_NAMES`).
  - `store_space {store}`: line 1 the free space of the disk holding a local store's data and the floor
    (`store_min_free_gib`; a remote store: "free space not known"); then every product not retired,
    largest first, `<hash12> <bucket>/<kind>/<subject> <state> <size>[ current] — retirable` or `— kept:
    being made` / `— kept: not re-producible (<why>)` (a nondeterministic product among them, review F3) /
    `— kept: read by unfinished run <ids>; product <hash12> is being made from it` (either clause, review
    F2(a)), at most `store_space_lines`, the rest `… <n> more products (<size>)`. An unfinished run whose
    receipts cannot be read is named once under line 1 ("run <ids>'s receipts cannot be read, so every
    product counts as in use by it") and every product reads `— kept: an unfinished run's receipts cannot be
    read (above)` (review F4).
  - `retire_product {store, recipe, reason}` (`recipe` a whole hash or a unique prefix of ≥ 12 hex
    characters): the rules in order, each an `is_error` naming its fact and a ledger line
    `store.retire.refused {instance, store, recipe, rule, detail}`: `reach`, `unknown`, `retired`,
    `claimed` (a live claim), `not_reproducible` (`store.retire.reproducible_problem` over the declared
    tools), `in_use` (:class:`InUse` from `_in_use`: `store.retire.products_in_use` over
    :func:`versions_in_use` of :func:`unfinished_runs`, `store.retire.products_being_made_from`, and the
    unfinished runs whose receipts cannot be read, each a clause of "product <hash12> (<name>) stays, in
    use: …"); then `store.retire.retire_product(…, unit={run, instance})` (a `RetireRefused`, also one the
    core reads from a raced catalog refusal, mapped to its rule, `ingested` and `nondeterministic` →
    `not_reproducible`; a store that does not answer raises `records.StoreUnreachable` out of the tool, a
    run incident; review F4),
    the ledger line `store.retire {instance, run, store, recipe, bucket, kind, subject, size, reason,
    previous_state, pointer, deleted, absent, left, completed}` (actor the instance), and the answer
    `retired <hash12> (<bucket>/<kind>/<subject>, <size>): <reason>`, the pointer line, `deleted <n>
    version(s)`, and that the report to the human lists it.
  - `unfinished_runs() -> list[str]` (Q2): every run under the runtime dir (`run_access.runs`) that is
    running, or started, not ended `finished` and resumable here (`graph.router.resume_refusal` `None`).
  - `versions_in_use(store_name, runs) -> ({(store, bucket, key, version): runs}, unreadable)` (Q3): each
    run's receipts, read-only (`run_access.receipts`), `inputs[].object` and `writes[]` of that store;
    `unreadable` the runs whose receipt record does not replay (`OSError`, `ValueError`: counted as using
    every product, review F4).
  - `InUse(runs, making, unreadable)`, `.facts(recipe_hash) -> [clause]` (the runs and the productions
    keeping it; `unreadable` is said once by the caller).
- `AnalystAgent(*, sandbox=None, registry=None, human_handler=None, model=None, ...)` — the one analyst (step 6a row S).
  - Its turn from a brief (`Unit.run_brief` → `_brief_turn`): opens with its earlier turns rebuilt
    from the ledger (`Unit._history_seed`), then its brief and its catalogue (`_catalogue`: the tools of
    every toolkit `units.definitions.toolkits_reached` gives it, its own registry's first, then each toolkit
    only a child or a definition its grant may spawn runs, from an unpinned registry over those checkouts
    refreshed when a HEAD moved, each block "Available tools in <toolkit>, run by your children <instances>
    (brief one to call these)" and/or "the definitions <names> your grant may spawn (spawn one to call
    these)"; a toolkit no unit it reaches runs is left out, main's ruling on E1's F4); runs
    one unit turn over its execution source (`Unit.execution_source`, a `SandboxToolProvider`) and returns
    the `AnalystReport` it filed. An analyst without a sandbox and a registry raises `RuntimeError` before
    any model call (a wiring error, ruling Q3). Its `$ref`s
    resolve its own results only.
  - What another unit reads of a report: every string's segments (`provenance.bindings.text_segments`: each
    cited value in its box, `⟦evidence 2.72 h#/k⟧`, a typed number as text, a written `⟦`/`⟧` as a bracket),
    printed by the one printer (`bindings.print_segments`, row T4): a child's delivered report from
    `_reader_segments` (`bindings.json_segments`), the segments recorded on its delivery (row T2); `_for_reader`
    reads the same printed text back as data.
  - `last_tool_results` → `list[ToolResult]` — populated by the latest ReAct loop.
  - `_restore_received(rows)` (an `AnalystAgent` override): after the unit's own, every child report
    delivered to it (`inbox.put` kind `report` with `figures`) folded into the catalog again in put
    order, append-only and deduped, so a label a delivered text names resolves after a resume
    (review S2 4).
  - `receive_child_report(child, report) -> list[str]` — a child's placed figures folded into its
    catalog slot (append-only, deduped by file and hash), returned as `[<child>:k] caption` labels.
  - `drive_authoring(...)` (one standalone authoring attempt, `author_bench`'s instrument); a coder's
    question reaches the holder as an inbox text (`merge_flow`). Internals: `_make_report_workspace()`,
    `_catalogue()`, `_figure_catalog` (`self` and one slot per child).
  - `is_alive` → `bool` (on `Unit`) — `True` when no sandbox attached; delegates to
    `sandbox.is_alive` otherwise.
- `AnalystColeadAgent` — the co-lead, a unit since row C1 (`units.colead`), read lazily from this package.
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
  `attach_figures(figures) -> (attached, named)` (on `Unit`: a delivered report's figures, R7),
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
  `has_server_compaction`; its own: `CompactionSections` (the fork's schema:
  `analysis` (discarded), `done`, `open_items`, `current_work`, `next_steps`, `trajectory`,
  `needed: list[str]`, `paper_digests: list[PaperDigest]`; asserted equal to the harness's section
  names), `PaperDigest(handle, digest)`, `LinkSummary(analysis, summary)` (an open link's),
  `OPEN_LINK_ASK`, `fork_call(role, messages, definitions, feedback, *, schema=CompactionSections,
  ask=None, guide=None)` (the seat's model, `tool_choice="none"`, `cache_prefix=True`,
  `_image_viewers`), `fork_instruction(guide=None, ask=None) -> str` (the message a fork reads after
  the conversation: the session compactor, the tag index, the ask; `fork_call`'s, and a session
  runtime's fork's, `units.runtime.session_context`), `check_sections(role, sections)` (unknown handles marked; a number outside a
  citation is text, left as written and unnoted), `mark_text(role, text)`, `chain_block(role)`, `peer_text(message)`,
  `speaker(message) -> (sender, words) | None`, `seat_timeline(role) -> harness.context.Timeline |
  None`, `seat_links(role) -> list[dict]`, `open_link_record(role, messages, definitions, link) ->
  str | None`, `report_copies_folder(role) -> str | None`, `context_host(role, provider=None) -> harness.context.ContextHost` (ledger lines
  through `_record`, member, `context_window_for`, output limit from
  its adapter (`models.providers.output_limit`: Anthropic's `MAX_TOKENS`, none elsewhere), `history.encode_message`, history parts with figure handles, the
  fork and its check, the open link's fork, `links`, `chain` (the driver's state lines and the
  earlier turns' lines), `timeline`, `exchange` (the exchange with the human), `copies`, `classify`,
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
  history_base)`; `AgentRole.human_exchange`, `_note_human`, `_note_inbox`, `_pin_state` (a
  holder's adds `compaction.chain_block`), `_history_turn_start(..., place=None)`.
  `_ChainDriver.apply_cut(messages)` (stacks `link_records`),
  `_ChainDriver._record_link(group, result)` (the `analyst.tool.link_record` row, facts only),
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
  (`harness.context.ContextCompaction` over `context_host(role, provider)`: a holder's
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
  parent seat's inbox — the parent its instance's pointer, a starting seat's the topology's
  (`guard.channel._parent_of`, one parent rule since step 6a row S) — or, for the root, `notify` on
  the human channel; `parent`, `parent_told` join the fault's record, and `HarnessFault.told` names
  the parent told, so neither a resume's end notice (`SeatRouter`) nor the run's message to the
  human (`_tell_human_of_fault`) tells it twice;
  on a `resume` the notice says the report filed in the earlier turn stands).

- `ModelCallFailed(*, agent, action, cause, provider="")` — a `UnitTurnFailed` (D1, CLAUDE.md
  §9.3.8; A4): raised by the loop when `ModelHandle.call` raises any `Exception`, after
  `<role>.<action>.model_call_failed` (level 1: `error`, `error_type`, `status_code`, `iteration`,
  `budget_used`, `filed: false`, `requeued_texts`). `provider` is the failing seat's vendor (A4b);
  `account_wide`: status 401/403 or every key spent in that vendor's vocabulary — the run-ending
  class, ruling (c). The co-lead's review is one loop turn, its model calls contained as every loop's
  are; an unfiled review is `VerdictUnfiled`, a `ModelCallFailed` (RC3). Texts held for an unresolved server tool go back to the inbox;
  the kept turn (E12) is dropped.
- `HarnessFault(*, agent, action, cause, tool="")` — a `UnitTurnFailed` (§9.3.8, ruling 2026-11-18):
  an exception escaping a tool's executor (our own code) ends the turn, never shown to the model,
  after `<role>.<action>.harness_fault` (level 1: `error`, `error_type`, `tool`, `tool_call_id`,
  `iteration`, `budget_used`, `filed: false`, `requeued_texts`, `parent`, `parent_told`); the parent
  is told (`ParentNotice`). A co-lead `ModelCallFailed` and a `ReactBudgetExhausted` escaping a tool
  pass as themselves. Every `except ModelCallFailed` containment site catches `UnitTurnFailed`
  (the spawn registry per child, delivering the failure to its parent; the co-lead's re-raise); the
  root's failure ends the run.
  `ReactBudgetExhausted` and `CancelledError` are never caught.
- **Every unfiled end is recorded** (§2b, A2): a loop with terminal tools that ends without an
  accepted terminal call — a stop, a model-call failure, a harness fault, a spent grace window —
  records `<role>.<action>.no_report` (level 3: `iterations`, `iteration`, `budget_used`,
  `requeued_texts`, and `unfiled_draft` after a stop), after the cause's own event.
- `TurnOutcome` (D4/D5) — one ReAct turn's own record, passed as `_react(..., outcome=)` (created
  by `_react` when absent): `filed_form`, the terminal call its handler accepted, else `None`;
  `requeued_from`, `(sender, kind)` of each text put back after filing. **Only an accepted
  `turn_end` advances a draft to a report:** every turn entry (`run_brief`, `route_turn`, a job's
  answer) reads its draft only when `filed_form` is set; an unfiled turn raises (the loop records
  `<role>.brief.no_report` with `unfiled_draft`), nothing composed. Per turn because `last_filed_form` is shared with a background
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
- `_one_turn_at_a_time` — sets `monitor.events.CURRENT_INSTANCE` to the seat's `agent_key` for the turn; decorator on `run_brief`, `route_turn`, `resume` and
  `drive_authoring`: a per-seat `asyncio.Lock` (one per event loop) runs a seat's turns one at a
  time, so a resume never runs beside the caller's cleanup or the seat's next fresh turn (they
  share tools, sandbox and report state). When a turn returns normally it schedules
  `SeatRouter.wake` for the texts it put back (a turn that raised wakes nothing); the woken resume
  takes the lock after it. `resume()` returns at once unless the inbox holds a text that wakes a
  seat (`run_control.WAKING_KINDS`): a fresh turn that ran first may have read it, and a notice
  alone waits for the next turn.

## Changelog
Compacted 2026-11-21 (Phase 3 step 1, D1), 2026-11-30, 2026-12-01 (row 6a D) and 2026-12-02: each period is one line; the
rulings still in force are listed one per line at the end. Detail in git history.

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
  (C2), whose `model`, `prompt` and `report` they run on (C3); the old summariser's leftovers removed
  (`compactor`, `CompactionPin`, `_render_span`, `for_summariser`); live cells renamed blue/red.
- 2026-11-22 — Phase 3 step 3 (T1, TS, DR3, L1d, L1g-a, L1g-b, CX, AC): one `guard.turn.TurnState` per
  loop read by the exit hooks (`ContextTurn` renamed); the call record shared with the door; a unit's
  loop answers its calls through its door (`role_door`, `DoorHook`); `PathGuard` retired, every read
  through the unit's opener (`OutsideReach`); toolkit roots per call; authoring offered only on a
  granted seat; `compaction.fork_instruction` shared with an SDK unit's fork; tool descriptions within
  2048 characters; `load_prompt(..., runtime=, tools=)`, `render_note`. Behaviour unchanged.
- 2026-11-23 — Phase 3 step 5 (W1, S1, R2d, R2e, R2g, DOC5): each role's `_brief_turn` (a spawned unit
  starts from a brief), `UNIT_CLASSES`, `cited_receipts`, each role's citable scope through
  `Unit.citable`, `seat_channel`'s spawn right, `spawn_tool_def`; keyed turns and a role's record of a
  turn for a resume (`history.turn_ledger`, `_turn_result`, `_restore_turn`, `recorded_tool_results`);
  an SDK batch's results placed in call order on `rebuild`; the REPL started at the turn's start;
  `ParentNotice` reads a spawned instance's parent pointer.
- 2026-11-23 -> 2026-11-24 — Rows BR, RC0–RC6: briefs as reports of their own (`BriefType`,
  `BRIEF_TYPES`, `_edit_brief`, an empty write withdraws one); typed JSON-line blocks
  (`report_edit` kind `jsonl`, `parse_jsonl`, `json_line`, `brief_validation_problems`); the co-lead's
  verdict through its own `turn_end` (`_file_verdict`, `VerdictDraft`, `verdict_problems`,
  `VerdictUnfiled`, `_call_over_messages` deleted); report validation as a CI-style pipeline
  (`report_jobs.py`: the job registry, `FITS`, `required_jobs`, per-run binding, async I/O jobs,
  `StoreUnreachable`); `ask` and its answer (`JOB_BRIEF`, `answer_rules`, `ANSWER_*`); the channel tools'
  descriptions agree with `conventions.md` "How the team talks".
- 2026-11-28 — Value boxes rows 0–12: the report-text parser in `compaction.mark_text` and
  `_for_reader`; a written ⟦ ⟧ refused by every class's parse job (`written_texts`, `reserved_written`);
  a typed number is text (`citations_evidence` no longer refuses it; the `sources` run, `itemised` and
  the grounding scopes deleted); the lineage job (`citations_lineage`, `_citation_lookup`,
  `_shown_receipts`); a brief's `returns` role; model-read texts say a value a claim rests on is a
  citation.
- 2026-11-28 -> 2026-11-30 — Phase 3 step 6 (K1–K9, K6b): the chain moved to the unit's coding pipeline
  (`units.pipeline`; `roles._ChainDriver` and friends re-exported); `depends_on_tools` reads
  `turn.pipeline_target`; credits from the toolkit's pool; links in parallel; `start_failed` links
  closed at the holder's next wait or submit; `CodingProgramDoesNotStart`; `author_chain` takes
  `coder_member`/`colead_member` and one `links` list; `regrant_tool_def`; the pinned toolkit view
  moved at a fresh turn; the crash reopen through `Chain.restore`; an account-wide co-lead failure in a
  landing is a run incident.
- 2026-11-30 — Store retire (`brief_records` passes `RetiredText`); dead structured-output code
  removed (`AgentRole._call`, `_structured_loop`, `_structured_retry_cap`, `_record_context_edit`);
  `StoreUnreachable` moved to `store.records`; `claim_texts`; `CURRENT_INSTANCE` per turn; the
  overseer's class (`overseer_verdict`, `OVERSEER_BLOCKS`, role `overseer`, `UNIT_PROMPT_ROLES`);
  `render_channel` and `load_prompt(..., channel=)`; `definition_summary` (`_PEER_ROLES` retired).
- 2026-11-30 -> 2026-12-01 — Step 6a rows N, M, S, X: `spawn` asks the child's `name`; `rebrief` and
  the task brief class `brief` (`TASK_BRIEF`); `spawn`'s optional `model`; one `AnalystAgent` (lead and
  worker merged: `analyst.md`, `analyst_report`, `analyst_rules`, every turn from a minted brief), the
  reviewer's `route_turn` replacing `review`; `LibrarianIOAgent.research`, `LeadCycle`,
  `LeadCycleOutcome`, `lead_turn_problems`, `reviewer_admitted_receipts`, the `what_to_probe` and
  `follow_up` briefs and `assign_to` removed; `receive_child_report`, `_restore_received`; a holder's
  chain lines kept per turn (`Unit._close_holder_turn`); R7 on the delivery path
  (`Unit.attach_figures`); `CHANNEL_TOOLS` holds `rebrief`; `_grant_properties` gives no empty `spawn`
  enum.
- 2026-12-01 — Row 6a D (docs): the body names the one analyst, the holder and a unit's children where
  it named the lead, the worker, the debate and the graph; the live-cell list and `UNIT_ROLES` match the
  code; the overseer's class listed with the result classes; this changelog compacted by period; the
  `author_chain` design properties restored (nothing-lost review b7).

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
  run. C3 (Q3): a ToolSpec is a brief report of the holder's turn; a link that ends uncommitted locks
  its brief. C4 (A, B, C): every cut restates the seat's exchange with the human word for word and,
  for a holder, its chain state written by code. S1: a synthetic record is marked in the brief's
  `validation_data` (its ObsID form superseded by step 0b's record line).
- 2026-11-05 — live tests opt in by the `live` marker and `--live`.
- 2026-11-09 — D23: stale live files deleted; D25: jailing is unconditional, no command-string scan.
- 2026-11-10 — W9f: a live cell drives the production run path and records the route.
- 2026-11-19 / 2026-11-20 — compaction: one mechanism, ours, for every seat and vendor; the record
  layout; compaction runs while a coding link is open (`harness/DOCS.md`).
- 2026-11-21 — Q1 (a) the unit roles are thin `Unit` subclasses; Q2 (a) the definition configures
  today's providers and its granted names are checked; Q3 the tool-less fallback removed (an
  executing analyst without a sandbox and a registry raises before any model call).
- 2026-11-21 — the old summariser's leftovers removed; live role cells blue/red, the per-clause attack
  cells retired, each clause frozen deterministically (user).
- 2026-11-22 — L1d: a `list_dir` target is asked of the unit's opener first and refused outside the
  reach, as `read_file` is; the co-lead's and `drive_authoring`'s own openers accepted.
- 2026-11-23 — RC3 (user): §2b binds the co-lead's verdict, filed through its own `turn_end`.
- 2026-11-23 — RC0 rulings 1–6 (user): report validation is a CI-style pipeline of each class's jobs in
  `orchestration.yaml`, frozen per run; an approval needs `checks_adequate` (2); a store outage in a
  check is a run incident (5); a failed dependency is a fact in the dependent brief (6).
- 2026-11-24 — F9a (user): a tool brief's `arguments` and `returns` blocks are required, `[]` for none.
- 2026-11-28 — Value boxes (user ruling 6): a value computed only from chosen inputs is a choice and
  passes the lineage job.
- 2026-11-29 — K3f/K9f (R3, R5, C3): a start-failed link's close returns the chain's sentence and the
  undelivered messages word for word; a second start failure of a coder member is a run incident.
  K8 ruling 2: a link a stop ended and its reopened session are one link.
- 2026-11-30 — `author_chain` files one strict `links` list (user: one concept, one field); dead
  structured-output code removed and `StoreUnreachable` owned by the store (main); the overseer reviews
  `spawn` only (user); a prompt describes only the channel tools its unit holds (main's C3, F3).
- 2026-11-30 — Row 6a M (main): no member is refused for the media it takes; the sanitiser withholds
  what a member cannot read (user ruling 2026-11-04).
- 2026-12-01 — Step 6a row S (main): a `failed` analyst report says what was attempted and what blocked
  it (S2-11); a reviewer turn answered from its end record renders again (S1-R2); a delivered report's
  figures attach once per session (main's (b)).
- 2026-12-01 — Rows 6a D2 and P (model-read texts): the status monitor's `brief_history` descriptions name spawns,
  turns, the `analyst.`/`spawn.`/`route.`/`reviewer.` prefixes and a unit's instance name, no longer graph nodes; the
  spawn and regrant tools' `author_tools` description states the target rule (D2 review); the root's `your_turn` names
  `rebrief` and `spawn` only when held (`held_channel`); `read_file` names the PDF reader the turn declares;
  `rebrief`'s and a grant's descriptions name no tool the unit may lack (review 6a P F1); example handles
  `spectral_fit:…`; `tests/fixtures/report_tool_definitions.json` regenerated (every role's `tools_sha256`).
- 2026-12-01 → 12-02 — Rows M1 and C1 (terse compaction record, `view_receipt`): `context_host`'s output limit is the
  member's adapter's (`models.providers.output_limit`); a co-lead review cut by the model call's backstop
  (`AttemptTimeout`) is counted against the holder's budget, never refunded (main's ruling D1); `view_receipt` shows
  "Arguments:" (a reference as written), the result, what the call made, and "Full provenance, most recent first" as a
  lineage with left arrows only (`_arguments_view`, `_provenance_view`, `PROVENANCE_HEAD`,
  `view_receipt_provenance_lines`; `_made_from`, `_call_view`, `_linked` retired), telling "no arguments" and "no
  longer read back" from "not recorded", printing a written ⟦ ⟧ as a bracket; the provenance shows the newest 30 calls,
  a fold line naming the frontier, then the origins (main's (4)), a call naming only an `$args` reference no origin;
  `compaction.opened_receipt` (nothing for a failed view), `keep_shown`, `SHOWN_FOLDER`; the record's calls are index
  lines (`CompactionSections.needed`); the closed-link summary fork removed (`link_narrative`, `CLOSED_LINK_ASK`,
  `_ChainDriver._narrative_for`): a closed link is code facts only, `seat_links` and `LinkSummary` the open link's and
  the facts' only; every role's `tools_sha256` moved (a resumed SDK session restarts from the ledger). User rulings
  2026-12-01 and 2026-12-02 (C1 rounds 1–3). Residual (deferred by the user): the provenance lists every origin after
  its fold line, unbounded (200 origin inputs gave 403 lines).
- 2026-12-02 — P1: `view_receipt` provenance lists only the first `view_receipt_provenance_origins` (30, `env.compaction_config`) origins, in the walk's newest-first order like the fold, then one `… N more origins` line; the unbounded-origins residual closes.
- 2026-12-02 — Row C2: `compaction` no longer re-exports `is_discovery_turn` (removed from `harness.context`: no adapter's size sums passes).
- 2026-12-03 — Subtree stop row S2: `react.STOP_TOOL`, `react.stop_tool_def()` (`child`, `confirm`; non-strict), declared by `units.spawn.SpawnRight.tool_defs` after `rebrief`.
- 2026-12-03 — Store liveness row S1: `_unanswered` deleted; `brief_records` reads `store.records.unanswered` (a 429
  and botocore's throttling and transient codes now read as the store not answering).
- 2026-12-03 — Store liveness row C1 (main's ruling): `execute_catalog_query` re-raises `StoreUnreachable` (a
  catalog that does not answer is a run incident, as every other catalog read's), no longer an error result
  telling the model to call again.
- 2026-12-03 — Subtree stop row S5: `_image_viewers` names no peer a parent's stop ended; `turn_state` set on the unit where our loop opens a turn (read by a parent's stop, SS6 Q1).
- 2026-12-03 — Row ST: `brief_records` names the record when its catalog half (the retirement check) does not answer too, not only its S3 half.
- 2026-12-04 — Row D1 (module unit_repl, user ruling 2026-12-04 3): `catalog_query_tool_def`, `execute_catalog_query` and `CATALOG_QUERY_TOOL` deleted; `ReadOnlyToolProvider(list_dir=True)` keeps `list_dir` for the co-lead and the authoring driver until row C1, `catalog=` gone; `FOLDER_HINT_SHELL`/`FOLDER_HINT_LIST_DIR` and `folder_hint=` on `execute_read_file`, `_read_lines`, `_open_in_reach`; `SandboxToolProvider.refused` returns None (the builtin listing's reach check gone with the listing); `author_chain`'s description sends listings to the shell.
- 2026-12-04 — Row T1 (module unit_repl): `SandboxToolProvider.run` runs a toolkit tool in its own toolkit's REPL (`call_tool(toolkit=)`, `_toolkit_repl`: the registry's `toolkit_of` and the sandbox's `repl_of`); `_route_environment` tests a package naming no environment in its own toolkit's default environment (that toolkit's REPL's), no longer the unit's default REPL's; `list_env`/`use_env` read the union of the unit's toolkits' catalogues.
- 2026-12-04 — Row E1 (module unit_repl, user rulings 2026-12-04 1, Q5, Q15; D8, D9): every team unit
  executes. The reviewer's turn source is its execution source with `read_paper` and `text_search` as
  extra tools (`librarian_tools.text_search_tool`, receipted as before); the librarian's
  `LibrarianToolProvider(extra_tools=)` holds its execution source's granted tools before its own
  (`LibrarianIOAgent._backend_tools`), one `text_search` definition and run for both
  (`text_search_definition`, `run_text_search`); the analyst's non-executing branch deleted. Review
  fixes: the librarian's backend tools are read at each reading (`roles._LiveTools`), so a toolkit view
  the turn moves to is what it declares (F1); `SandboxToolProvider`'s `read_file` description and
  refusal name the unit's reach as its opener mounts it ("Your reach: …", F3) and the PDF reader the turn
  declares; the librarian's support refusal says a tool's value is cited in the claim (F7).
  `SandboxToolProvider(store_roles=)` refuses a store-writing tool for a reader before it runs.
  `SPAN_TERMS` loses `execution`, `load_prompt` its `execution` argument. R3: model-read texts name "the
  toolkit's catalog tool (data_catalog)" (`report_edit`'s `validation_data` and `start_from` hints).
- 2026-12-04 — Row O1-fix (module unit_repl; main's rulings on T1's and E1's reviews): `AnalystAgent._catalogue` lists
  every toolkit `toolkits_reached` gives (its own registry's, then each one only its children or spawnable
  definitions run, labelled with who runs them; `_reached_catalogue`; children from `Spawner.children_of`), E1-F4. `list_env`
  marks each toolkit's default environment `default_of: <toolkit>` (`_toolkit_defaults`; its description says
  so), T1-F9. A second toolkit's REPL that cannot start at its first call raises `ReplStartFailed` out of
  `SandboxToolProvider.run` (a `HarnessFault`: the turn's recorded failure), T1-F5.
- 2026-12-04 — Row O1-fix2: `AnalystAgent._catalogue` reads its children through `Spawner.children_of`
  (`_children_seats` deleted, F5).
- 2026-12-04 — Row C1 (module unit_repl): `AnalystColeadAgent` and its private loop (`review_tool`,
  `_file_verdict`, its temporary workspace) leave `roles.py`; the co-lead is a unit (`units.colead`), read
  lazily as `agents.AnalystColeadAgent`. `VerdictDraft`, `VerdictUnfiled`, `verdict_*` stay here.
  `ReadOnlyToolProvider` declares no `list_dir` (the constructor parameter and its answer gone,
  `_list_in_reach` and `FOLDER_HINT_LIST_DIR` deleted): a folder's read sends the reader to its shell.
  `prompts.UNIT_PROMPT_ROLES` gains `analyst_colead`. The parked benchmark's `drive_authoring` is adapted
  (its loop text names `read_file` only; it lists no folder).
- 2026-12-04 — `conventions.md` "How the team talks": a response's calls run in order and a long call holds the rest (send a hand-off or `message` first); a brief's time limit counts from its arrival, read with `date` in the shell (user ruling; the S7 audit's prompt gaps).
- 2026-12-04 — Row TT: `Role.stop_gate` (the unit's `guard.stop.StopGate` over its run_control, recording
  `unit.stop.held` through `_record`), passed to its loop (`gate=`) and its door (`role_door`).
- 2026-12-07 — Row T2 (module ui_runtime): `roles._reader_segments(item, store)`, a report as its reader reads it
  delivered, as recorded segments (`bindings.json_segments(…, indent=1)`; prints to
  `json.dumps(_for_reader(item, store), ensure_ascii=False, indent=1)`).
- 2026-12-07 — Row T4 (module ui_runtime, main's ruling 5): `roles._for_reader` reads back the text
  `bindings.print_segments(json_segments(...))` prints, so it and a delivery share one path (its own walk over
  `render_values` gone).
- 2026-12-08 — Module retire, rows RT3, RT4: `agents/retire_tools.py` (`store_space`, `retire_product`,
  `RetireContext`, `retire_tools`, `unfinished_runs`, `versions_in_use`); `SandboxToolProvider(space=)`
  refuses a storing call under the store's space floor; `load_prompt(..., retire=)` and the span term
  `retire`; `provenance.store.NOT_EVIDENCE_NAMES` names the two producers.
- 2026-12-08 — Module retire, row RT5: `ReviewerRender.retirements` (read at each attempt into `retired`, every format, before the formats' early return) passed to both renderers; `roles._render_record`/`_render_restore` keep `retired`, so a resumed version sends and publishes the same list.
- 2026-12-08 — Module retire, review fixes F1, F2a, F3, F4, F6: `retire_tools` keeps and refuses a product a live claim is being made from (`InUse`, `store.retire.products_being_made_from`; F2a) and a nondeterministic one (`not_reproducible`; F3); `versions_in_use` returns the runs whose receipts cannot be read, which keep every product (named once by `store_space`, refused `in_use`), and a raced catalog refusal is answered by its rule (F4); `SandboxToolProvider`'s space refusal tells a unit holding `retire` to call `store_space` (F6).
- 2026-12-08 — Module retire, main's ruling F2(b): `retire_tools.open_call_records(rows)` (the store records a run's toolkit calls still in flight name: a door `tool_call` line with no `tool_result` of the same unit and call id; a record without a version names its key) feeds `versions_in_use`, so an unfinished run's open call keeps the products it names and their recipe ancestors.
- 2026-12-16 — Module colead_shell, row CS3: the refunds `react._colead_failure` and `react._gate_infrastructure_failure` grant are the settings `tool_author_colead_refunds` and `tool_author_infra_refunds`, read at the call; the constants `COLEAD_REFUNDS`, `INFRA_REFUNDS` are gone.
- 2026-12-16 — Module colead_shell, review of ST2: `execute_coder_message` answers a halted session's `not_run` as not run; `drive_authoring` halts a session registered after the stop.
- 2026-12-16 — Module colead_shell, stop join fix: `submit_for_review` gives its submission back when the run's stop ends its gate (`CancelledError` from `run_gate_step`), so a submission in flight is not charged; `drive_authoring` halts a late-registered session with the run's control.
- 2026-12-17 — Module stage_retry, row SR1: `_submit_now` and `_respond_now` run the gate and review through `AuthoringSession.gate_stage` / `review_stage` (each stage retries its passing infrastructure failure in place, user ruling 2026-12-17); the refunds are gone; `_colead_failure(exc, chain)` and `_gate_infrastructure_failure(gate, *, persuaded=False)` word a spent or recurring failure, counted; the classification moved to `sandbox.review.review_failure`.
- 2026-12-17 — Module announce: the human's announcement (`[Announcement from the human to the whole team]`) is a human text: kept word for word by the compaction (`HUMAN_HEADS`) and read back by `history.human_exchange` (event suffix `.announcement`).

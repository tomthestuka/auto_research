# `auto_research.schemas` — inter-agent message protocol

## Purpose
Defines, in one place, every Pydantic v2 model that flows between agents. These
schemas double as the protocol: bad data fails loudly at the boundary, and the
schema files are the human-readable contract.

## Architecture
One module per logical message family:

- `base.py` — shared Pydantic configuration.
- `figures.py` — artifact references.
- `tools.py` — structured tool/shell/database action requests and reviews.
- `requests.py` — top-level human request.
- `search.py` — literature search messages.
- `analysis.py` — analyst task/report messages.
- `review.py` — reviewer verdicts.
- `toolspec.py` — `AnalystToolRequest` (the `tool_request` brief an analyst without the coding
  pipeline files to its parent), the holder→coder tool-authoring brief (`ToolSpec`), and
  `AuthoringDecision` — which **no model fills any more**: the holder files `author_chain` and
  `units.pipeline.chain_decision` constructs it (its validator is kept as an assertion on the
  harness's own construction, where the state it rejects is unreachable).
- `merge.py` — Phase-2 tool-authoring flow results (gate report, co-lead review,
  `propose_and_pr` outcome).
- `unit.py` — the unit definition (Phase 3 step 1, C1): the data in `config/units/<name>.yaml`.
  Imports only pydantic; the names it holds are resolved by `auto_research.units` (its DOCS.md).
- `topology.py` — a run's starting team as data (Phase 3 step 6a, row T1): `Topology`, a tree of
  `SeatSpec`s under one root holding the human edge, and the run's caps. Imports only pydantic and
  `schemas.unit`, so the agent map (6b) reads it without the runtime; the checks needing the templates
  and the run's configuration are `units.seats.topology_definitions` (its DOCS.md). The launch takes one
  (`graph.runtime.run_research(topology=)`, step 6a row S).

**Every field a model fills carries `Field(description=...)`, and that is load-bearing rather than
tidy.** A `#` comment never reaches the JSON Schema (or tool `input_schema`) the model is given, so
a field explained only in a comment is a field filled blind. A live run died on exactly that
(2026-09-01, $19.43): `AuthoringDecision.tool_specs` was optional in the schema, no field carried a
description, and the rule making the chain mandatory lived in a validator the model could not see.
`tests/test_schema_descriptions.py` makes the rule permanent — it walks every model a model fills
and fails on an undescribed field. Two exemptions, both by name: models the *runtime* resolves
rather than the model (`FigureRef`), and auto-set bookkeeping (`id`, `created_at`, whose
descriptions say "set automatically; leave it alone").

All public models are re-exported from `auto_research.schemas`. Figures are
carried by **reference** (`FigureRef`), never embedded
([CLAUDE.md §7](../../../CLAUDE.md#7-schemas--protocols)).

## Interfaces / Contracts
- All schema classes inherit from `MessageModel`, which forbids unknown fields
  and validates assignment.
- All messages are JSON serializable with Pydantic v2 `model_dump(mode="json")`.
- Required free-text fields use non-empty string validation.
- `FigureRef` carries only metadata: `path`, `caption`, `mime_type`,
  `produced_by`, `created_at`, `sha256`, and optional `thumbnail_b64`.
  Figure bytes are never stored in messages.
- `FigureCitation` (V-4) is a figure *placement handle*: `source` (a catalog name — `"self"`
  for an agent's own figures, or a child's instance name for one of its children's figures,
  step 6a row S) + `index` (1-based, `≥1`). An authoring agent emits these in
  `edit_report`; the runtime resolves each to a real `FigureRef`, in citation order (so the
  report-local number "Figure k" = the k-th cited). The two coordinate systems stay separate:
  `{source, index}` is the *selection* handle (the catalog menu), "Figure k" is the *reference*
  (the finished report).
- `FiguredReport` is the base for inter-LLM reports carrying figures by citation:
  `cited_figures: list[FigureCitation]` (what the model emits) + the runtime-resolved, ordered
  `figures: list[FigureRef]`. `AnalystReport` extends it; the reviewer's `ReviewerReport` does not
  (it places figures by receipt handle). Citation *is* the de-duplication — cited figures are placed and ordered, uncited catalog
  figures are dropped — so no separate figure-dedup pass exists.
- `Receipt` (`schemas/artifacts.py`, provenance P0) is the runtime's record of one artifact of
  any kind (`figure | result | data | paper | web | human | commit`). It is **minted by the
  runtime, never declared by a tool or a model**: `sha256` is computed over the stored bytes at
  `path`, and `produced_by` / `call_id` / `toolkit_commit` / `args_sha256` are stamped by the code
  that ran the work. `inputs` are the files the call read, hashed before it ran, and the store
  object versions it read pinned (from the store's access log, hashed by the runtime); `writes` the
  object versions it wrote in a store (from the store's version listing); `parents` are the
  receipts it derives from; `flags` (`failed`, `synthetic`, `undeclared_write`, `unverified`)
  propagate to descendants. Its `handle`
  is `<source>:<letter><n>` (letters `f r d p w h c`, one per kind), so a handle names its kind;
  the validator refuses a handle whose letter disagrees with `kind`, and a figure receipt without
  `caption`/`mime_type`. `to_figure_ref()` is the multimodal-boundary view. Minting, lookup and
  the claim check live in `auto_research.provenance` (see its DOCS.md).
- `DocumentRef` carries only metadata: `path`, `title`, `mime_type`,
  `created_at`, and `sha256`. Document bytes are loaded only at provider-call
  boundaries for models configured with document support.
- `SearchSource` is currently one of `"arxiv"`, `"nasa_ads"`, `"web"`, or
  `"local"`.
- `SearchRequest.max_results` is bounded to `1..100`.
- `SearchResult.pdf_url` is optional and is used by source adapters that can
  offer a direct paper PDF download.
- `SearchResult.full_text_links` carries resolver/source-button candidates such
  as ADS `esource` links; `pdf_url` is the selected PDF-like download target.
- `SearchResult.local_path` (`Path | None`) is set only for records with a downloaded
  local file. Online/external search results usually leave it `None`; local retrieval
  returns stored PDF paths separately for reviewer `DocumentRef` attachments.
- `ReviewerReport` carries no route (step 6a row S: no routing by turns; `Assignee`, `assign_to` and
  `FollowUpBrief` removed): a root's report is published and sent to the human by the router; the
  reviewer hands its children their work inside its turn (`spawn`, `rebrief`).
- `AnalystToolRequest` (Phase 2) is the brief an analyst without the coding pipeline files to its parent as
  its `tool_request` (a report of its turn on that edge, CLAUDE.md §9.8) when the toolkit lacks a capability or an in-use tool
  misbehaves (CLAUDE.md §9.3). It carries only what the worker is qualified to state:
  `request_kind` (`"new_capability"`|`"fix_existing"`, default `new_capability`),
  `science_context`/`expected_behavior` (prose), a *suggested* `proposed_tool_name`,
  `observed_issue` (the symptom, for `fix_existing` defect reports — §9.3 L5),
  `validation_data: list[ValidationDataset]` (may be empty: the holder completes it from the
  catalog; row RC1), `arguments: list[ToolArgument]` and `returns: list[ToolReturn]` (required, `[]`
  for none, user rulings 1 and F9a: the signature it expects, which the holder carries over), and
  free-text `notes` (where it may *suggest* check ideas).
  The architectural calls — `target_domain`, `disposition`, `proposed_checks` — are **not**
  here: they are the holder's (the unit whose grant lists the toolkit), and excluding them keeps the
  brief's schema free of any open map (§7).
- `OverseerVerdict(approved: bool, reasons: str, min 1)` (`review.py`, 2026-11-30) — the overseer's verdict
  on a spawn (`units.overseer`), filed through its own `turn_end`; a rejection's reasons are the
  caller's answer. It cites nothing.
- `TaskBrief(brief: str, min 1)` (`analysis.py`, row 6a N) — the whole task `spawn` or `rebrief` hands a
  child, judged once at the call (class `brief`); grounds nothing.
- `JobBrief(question, wanted: str, min 1; start_from: list[JobInput] = [])` (`analysis.py`, row RC2) — the
  brief of a job one unit asks another with `ask`, judged at the ask and minted as the asked unit's input
  receipt; it grounds nothing. `JobInput` (a `TypedItem`): `{"handle": ...}` (a receipt to open) or a whole
  store record `{store, bucket, key, version_id}`, exactly one. `AnswerReport(status: succeeded|failed =
  failed, answer: str = "", findings: list[str] = [])` — the asked unit's answer, filed in a turn of its
  own; its numbers are cited as a result report's.
- `ToolSpec` (Phase 2) is the **holder→coder** tool-authoring brief a holder (any unit whose grant
  lists the target toolkit, CLAUDE.md §9.7 kind B) files on `author_chain`, from its own need or from
  a child's `AnalystToolRequest`. It is the
  **opening prompt of a coding session** — what an engineer reads before touching the toolkit —
  and a *brief, not a frozen contract*: `science_context`/`expected_behavior` (prose), `proposed_tool_name`,
  `target_domain` + `disposition` (`"extend_existing"`|`"new_package"`, the holder's
  call), `validation_data: list[ValidationDataset]` (≥1 required: the CI pipeline copies them into
  its store), advisory `proposed_checks: list[ProposedCheck]` (open-ended `kind` hint, not an enum),
  the signature `arguments: list[ToolArgument]` and `returns: list[ToolReturn]` (≥1 each, ruling 1),
  `depends_on:
  list[Dependency]` (earlier links of its chain or committed tools; row RC1), optional
  `replication_tolerance`, auto `id`/`created_at`, plus `request_kind` and `observed_issue`
  carried over from the request. The **committed tests, not the spec, are authoritative**;
  tolerances are holder-finalised, hence optional. `target_domain`/`disposition` are the holder's
  stated *intent*: the deterministic gate verifies where the tool actually landed from the diff
  (the touched `*_utils` packages), not from these fields, so a descriptive `target_domain`
  degrades only the coder brief — it cannot doom the gate ([A12], gate change 2026-07-09). An
  honest authoring failure (`MergeFlowResult.status` `failed`) is a correct outcome, never a trigger
  to fabricate.
- The Phase-2 **tool-authoring flow** types (`merge.py`): `GateReport` (the deterministic
  gate's verdict — `layer_a`/`layer_b: list[CheckResult]`, `passed`, `report_hash`),
  `ToolReviewVerdict` (the provider-decorrelated co-lead's code-review verdict —
  `approved`, `issues`, `checks_adequate`, `commit_summary`), and `MergeFlowResult` (what
  `merge_flow.propose_and_pr` returns — `status` ∈ `committed|failed|needs_human`,
  `branch`, `commit_sha`, `gate_report`, `review`). These make the coder's rework loop legible
  end-to-end through the gate (step 3), provider-decorrelated review (step 4), and the
  `approve_edit` atomic commit (step 6).
- The **librarian's report** (`literature.py`): `LiteratureReport` (`summary`, `findings`, `gaps`,
  `status` ∈ `succeeded|failed`, default `failed`) and `LiteratureFinding` (`claim`, `support` —
  handles such as `lib:p3`/`lib:w1` of documents the librarian read). Permissive by design so a
  partial `edit_report` write is legal; completeness is the librarian's `turn_end`. There is no
  bibliography field: references derive from the cited receipts' `title` + `ids`.

- `UnitDefinition` (`unit.py`, not a message: configuration) is frozen, `extra="forbid"`, every field
  required but `source`; step 5 (user rulings 2026-11-22) adds `grant` and the reach's `network` and
  `environments`, each required (a field nobody names is refused, not defaulted).
  It checks shape only; every name it holds is resolved by `units.definitions.load_definitions`.

- `Topology` (`topology.py`, configuration) is frozen, `extra="forbid"`. **The starting seats are the human's
  spawns, made before launch** (user ruling 1, 2026-11-30): the human grants every one of them, so a seat's
  `parent` says whom it reports to and nothing about its rights; **no seat's grant is compared with its
  parent's** (main's ruling, row T1); a seat's grant is held only to the run's caps and scope, as a launch
  seat edit is. A debate is no topology concept (a coordinating analyst's behaviour, plan `tmp_step6a.md`).
  - Checked by the model (data alone; each refusal names the seat and the field and says what to write):
    a seat's name follows the rule of a spawned child's (`instance_name`, which `units.spawn.spawn_name`
    calls: a name it leaves unchanged) and is none of `RESERVED_NAMES` (the set spawn refuses, moved here
    from `units.spawn`); names unique; exactly one root (no parent); every parent a seat; no cycle; `human`
    on the root only; a `brief`, when given, not blank; each cap a whole number (`max_agents` ≥ 1,
    `max_depth` ≥ 0, `max_briefs` ≥ 1) or null (the run's).
  - Checked by `units.seats.topology_definitions(topology, config)` (templates and configuration): a team
    definition of `config/units/` (not the run's own `overseer`); each cap at most the run's
    `orchestration.yaml` value (read by `Run.from_config`); each seat its own receipt source (its
    definition's `source`, else its name; none of `RESERVED_NAMES`), so no two seats mint under one; each seat's `edits` as a
    launch seat edit (`seat_definitions`, the one validator); each seat started as `Run.start` starts a
    unit under the topology's caps (its grant's caps, its reach within the run's scope, the seat count).
  - Serialized form: the model's dump (`model_dump(mode="json")` as YAML or JSON, read back by
    `model_validate` / `model_validate_json`; `schema_version` 1 is written). JSON Schema:
    `Topology.model_json_schema()`. No builder: the constructor call is as short (`default_topology()`).

## Dependencies
- External: `pydantic>=2`.
- Imported by: every other submodule (this is the protocol).

## Dictionary-level reference
- `MessageModel(BaseModel)` — shared base class; `extra="forbid"` and
  `validate_assignment=True`.
- `FigureRef(path: Path, caption: str, mime_type: str, produced_by: str,
  created_at: datetime, sha256: str, thumbnail_b64: str | None = None,
  receipt: str | None = None)` —
  serializable artifact image reference. `sha256` must be a 64-character
  lowercase hexadecimal digest. `receipt` is the figure receipt's handle when the ref was made
  from one (`Receipt.to_figure_ref`); the model-input sanitiser names it in the note replacing the
  image for a text-only member (A3).
- `Receipt(handle, kind, path, sha256, produced_by, created_at, call_id=None, toolkit=None,
  toolkit_commit=None, toolkit_root=None, env=None, env_untested=False, args_sha256=None, inputs=[], writes=[], parents=[], flags=[], caption=None,
  mime_type=None, title=None, ids={}, source_sha256=None, parser=None, commit_sha=None, returned_sha256=None,
  returns={}, defaulted=[])` — the
  runtime's record of one artifact (`returned_sha256`: the JSON blob of the keys a toolkit tool
  returned beside its stdout, what a `$ref` resolves against); `.source` is the handle's source; `.to_figure_ref()`.
- `Receipt.returns` (value boxes row 3, 2026-11-28): the roles the producing toolkit tool's manifest
  declares for what it returns, at the commit it ran at, flattened (`provenance.inputs.flat_returns`):
  a pointer pattern, `$stdout` or `$products` → `measured` | `constant` | `log` |
  `echo:<argument>[,<argument>…]` (`ReturnRole`, a pattern-checked string); `{"": "navigation"}` for a
  listing tool (`NAVIGATION`); `{}` when none is declared (receipts minted before, harness calls).
  Every receipt a call mints carries it. `Receipt.defaulted`: the arguments the manifest's declared
  default filled because the caller left them out. Both default empty, so an older receipt loads.
- `InputFile(path=None, object=None, sha256, basis="content"|"listing"|"object", receipt=None)` — one
  input a call read: a file or folder (`path`), or a store object version (`object`, basis `object`,
  its `sha256` the object's); exactly one of the two. `receipt`: the in-run receipt whose bytes these
  are, or whose call wrote that version.
- `StoreObject(store, bucket, key, version_id, size, sha256=None, delete_marker=False, overwrote=None,
  declared=True)` — one object version as the runtime recorded it from the store (`store.records`):
  `sha256` the runtime's (None for a delete marker or bytes it could not read); for a write,
  `overwrote` the key's latest version before the call and `declared` whether the tool's manifest
  names the store in `writes`.
- `ReceiptFlag` — `failed`, `synthetic` (read in a bucket the store declares synthetic),
  `undeclared_write`, `unverified` (also: a toolkit call whose toolkit commit could not be read); any one makes a receipt unable to ground a number.
- `Receipt.toolkit` (Phase 3 step 2) is the declared name of the toolkit whose tool produced the
  artifact, recorded at mint time (`toolkit_contract.owner`), so the receipt names its toolkit
  whatever contract later reads it; `None` for a harness producer and on receipts minted before
  2026-11-22 (read by the producer's first segment). Evidence is the producer-name rule plus a
  `toolkit_commit` (`toolkit_contract.is_toolkit_receipt`); the recorded name serves the resume check
  and the HTML display.
- `Receipt.toolkit_root` names the toolkit checkout the
  toolkit tool ran from (stamped only on toolkit producers; the commit is stamped on every call).
- `KIND_LETTER` / `LETTER_KIND` / `HANDLE_PATTERN` / `ArtifactKind` / `ReceiptFlag` — the handle
  scheme.
- `DocumentRef(path: Path, title: str, mime_type: str, created_at: datetime,
  sha256: str)` — serializable document attachment reference. Bytes stay out of
  messages and logs.
- `document_from_file(path: str | Path, *, title: str | None = None) ->
  DocumentRef` — builds a document reference from a local file path.
- `ResearchRequest(question: str, context: str | None = None,
  constraints: list[str] = [])` — the human's top-level ask entering the
  reviewer loop.
- `SearchSource` — literal source label: `"arxiv"`, `"nasa_ads"`, `"web"`, or
  `"local"`.
- `FullTextLink(link_type: str, url: HttpUrl, title: str | None = None)` —
  candidate full-text or source link.
- `SearchRequest(query: str, sources: list[SearchSource] = [],
  max_results: int = 10, since: date | None = None)` — request to search
  literature or local memory.
- `SearchResult(source: SearchSource, title: str, url: HttpUrl | None = None,
  abstract: str | None = None, authors: list[str] = [],
  published: date | None = None, identifiers: dict[str, str] = {},
  keywords: list[str] = [], pdf_url: HttpUrl | None = None,
  full_text_links: list[FullTextLink] = [],
  local_path: Path | None = None)` — normalized metadata for one paper or
  authoritative web result. `local_path` is present only when a result has a stored local
  file.
- `AnalysisTask(question: str, instructions: str | None = None,
  literature: list[SearchResult] = [],
  previous_report: AnalystReport | None = None)` — the pre-6a analyst task, exported; no production
  path builds one since step 6a row S (every unit turn answers a minted brief, `TaskBrief`); live
  cells still construct it.
- `AnalystReport(FiguredReport)` — `summary: str`, `findings: list[str] = []`,
  `uncertainty: str | None = None`, `status: Literal["succeeded", "failed"]` — plus the inherited
  `cited_figures: list[FigureCitation]` and runtime-resolved `figures: list[FigureRef]` (V-4). The one
  analyst's report (step 6a row S: no `rework`, `rationale` or `needs_human`); a toolkit gap/defect is
  its `tool_request` brief, never a field here. Figures are placed by citation (its own `[self:k]`, a
  child's `[<child>:k]`).
- `ReviewerReport` (`review.py`, 2026-09-24) — the one report the reviewer files per review
  through `edit_report`/`turn_end`: verdict fields (`accepted`, `rationale`)
  + `title`, `abstract`, `sections:
  list[ReviewerSection(heading, body)]`, `key_findings`, `figures: list[Handle]` (figure receipts,
  in 'Figure k' order), `tables: list[ReviewerTable(caption, receipt | columns+rows)]`. Permissive
  (every field defaulted); what each decision requires is checked at `turn_end`
  (`agents/reviewer_tools`). `prose_fields() -> dict[label, str | list[str]]`
  is the single enumeration of its prose, in reading order, walked by both the quote check and the
  renderer; table rows are joined per row with `" | "`. No references field: the bibliography is
  built from the cited paper/web receipts.
- `ResearchReport(run_id, request_question, created_at, report: ReviewerReport, receipts:
  list[Receipt], artifacts: dict[str, Handle])` (`report.py`) — the machine handle
  (`report.jsonl`), written by the runtime after the final review: the filed report, every receipt
  it cites with their ancestors, the handles of the other published files by format, and
  `paper_attributions: list[PaperAttribution(handle, value, locator)]` — every value the report
  attributes to a paper, for a human to verify against the PDF.
- `ToolKind` — a plain string naming the tool a call runs: a harness producer (`mcp.builtin.bash_exec`,
  …) or a toolkit tool's key `<toolkit>.<package>.<tool>`.
- `ToolCallRequest(requested_by: str = "analyst", kind: ToolKind,
  purpose: str = "", command: str | None = None, arguments: dict[str, Any] = {},
  working_dir: Path | None = None, timeout_s: int = 300,
  network_required: bool = False)` — structured request for sandboxed execution,
  built from a **provider-native tool call**: `kind` is the tool name and
  `arguments` is the per-tool-schema-constrained argument map (real typed values,
  e.g. a nested `indices` object — never a hand-serialized JSON string).
  `requested_by`/`purpose` are runtime metadata and default, because the model
  authors a native tool call, not this envelope. Separate from `AnalystReport`.
- `ToolCallReview(approved: bool, rationale: str, revised_request:
  ToolCallRequest | None = None)` — a review of a proposed tool action (exported; no production
  caller).
- `ToolResult(tool_name: str, stdout: str, stderr: str, exit_code: int,
  figures: list[FigureRef] = [], elapsed_s: float)` — result of a sandboxed
  tool execution. Produced by an executing unit's `SandboxToolProvider`, recorded in
  the run ledger (every seat's session history). Figures are `FigureRef` objects returned by tools.
  `exit_code=127` indicates "tool unavailable".
- `ValidationDataset(store: str, bucket: str, key: str, version_id: str)` — one record in a data
  store a `ToolSpec`'s checks run against: an object version, in the shape of a `record` argument
  and of the catalog query's object rows (step 0b). All four required, non-empty; a record in one of
  the store's `synthetic_buckets` marks every result computed on it synthetic.
- `ProposedCheck(kind: str, description: str, tolerance: float | None = None)` — one
  *advisory* verification check; `kind` is an open free-text hint (§9.4 open menu), not an
  enum. Every field is a closed scalar (no open map) so the enclosing `ToolSpec` stays valid
  under any provider's strict structured output.
- `ArgumentKind` — `Literal["data", "parameter", "path", "setting", "output", "record"]`, the kinds a
  toolkit manifest argument declares; equal to `provenance.inputs.ARG_KINDS` (pinned by
  `tests/test_typed_blocks.py`; schemas imports nothing from provenance). `JsonScalar` — `str | int |
  float | bool`.
- `TypedItem` — base of a typed block's item model (`ProposedCheck`, `ToolArgument`, `ToolReturn`,
  `Dependency`): a field the item never wrote is left out of every dump, one written null is kept;
  a blank text value of an optional field reads as not written (review of RC1). `Word` — a stripped,
  non-empty string (names, check text, dependency targets); `RecordPart` — a non-blank string kept
  exactly (a `ValidationDataset` part; a key may hold spaces); `Finite` — a float without NaN or
  infinity (`ProposedCheck.tolerance`, a numeric default).
- `ToolArgument(name: str, kind: ArgumentKind, type: str | None = None, default: JsonScalar |
  list[JsonScalar | None] | None = None, description: str | None = None)` — one argument of the tool
  a brief asks for (row RC1).
- `ToolReturn(key: str, type: str | None = None, description: str | None = None, role: BriefReturnRole |
  None = None)` — one key of the value the tool returns (row RC1), with its role when the brief states
  it (value boxes row 8; `BriefReturnRole = Literal["measured", "echo", "constant"]`, distinct from a
  receipt's recorded `ReturnRole`). Advisory: the coder declares the roles in the manifest's `returns`,
  and nothing compares the two (§13 residual).
- `Dependency(link: str | None = None, tool: str | None = None)` — what a chain link builds on:
  exactly one of an earlier link's brief id (`spec<n>`) or a committed tool's name (row RC1; that
  the link is earlier is checked by `agents.react.depends_on_problems`, which knows the chain).
- `AnalystToolRequest(request_kind: "new_capability"|"fix_existing" = "new_capability",
  science_context: str, expected_behavior: str, proposed_tool_name: str,
  observed_issue: str | None = None, validation_data: list[ValidationDataset] = [],
  arguments: list[ToolArgument] (≥1), returns: list[ToolReturn] (≥1),
  notes: str | None = None)` — an analyst's `tool_request` brief to its parent (CLAUDE.md §9.8).
  Carries only what the analyst can judge; the holder adds `target_domain`/`disposition`/
  `proposed_checks` when it finalises a `ToolSpec`. Excluding those open/architectural fields keeps
  the brief's schema free of open maps (§7).
- `ToolSpec(id: str = auto, created_at: datetime = now, science_context: str,
  expected_behavior: str, proposed_tool_name: str, target_domain: str,
  disposition: "extend_existing"|"new_package", validation_data: list[ValidationDataset]
  (≥1), proposed_checks: list[ProposedCheck] = [], arguments: list[ToolArgument] (≥1),
  returns: list[ToolReturn] (≥1), depends_on: list[Dependency] = [],
  replication_tolerance: float | None = None,
  notes: str | None = None)` — Phase-2 tool-authoring brief (CLAUDE.md §9.3). `disposition`
  is the holder's call; `proposed_checks`/tolerances are advisory and holder-finalised
  (the committed tests are authoritative). `id` auto-generates (`toolspec-<hex>`) when omitted.
  Adds `request_kind: "new_capability"|"fix_existing"` (default `new_capability`) and
  `observed_issue: str | None` (the symptom, for `fix_existing` defect reports — §9.3 L5).
- `CheckResult(name: str, layer: "A"|"B", passed: bool, detail: str = "")` — one gate
  check; `detail` is the machine-readable reason fed back to the author on failure.
- `GATE_JOBS` — the gate's CI jobs in report order (`change_scope`, `environments`, `no_fabrication`,
  `structural`, `minting`, `tests`, `regression`), all required; `required_jobs(declared=())` — every
  job a report lists: `GATE_JOBS`, then each of the toolkit's declared jobs (its `ci.yaml`, step 6 K3)
  as `toolkit.<name>`; `jobs_pass(jobs, declared=())` — the verdict they give (every required job
  listed in that order, none failed, `tests` passed). `GateReport.declared: tuple[str, ...]` — the
  declared job names the gate ran; the report's validator requires them.
- `GateJob(name: str, status: "pass"|"fail"|"skip", reason: str = "", checks: list[str] = [])` (frozen) —
  one job of the gate's CI pipeline (`sandbox.gate.JOBS`): `fail` names its failing checks, `skip`
  says why it did not run.
- `GateReport(passed: bool, jobs: tuple[GateJob, ...] = (), layer_a: list[CheckResult] = [],
  layer_b: list[CheckResult] = [], findings: list[CheckResult] = [], reason: str = "",
  report_hash: str = "", infrastructure: "" | "passing" | "recurring" = "")` — the deterministic gate's
  verdict (§9.4); `infrastructure` names a failure whose cause lies outside the change (S7 ruling B: the
  CI pipeline's throwaway store did not start, `passing`; the real store did not answer, `recurring`); `jobs` lists every required
  job in order and `passed` is derived from them (a validator refuses `passed=True` the jobs do not
  give, a pass with no jobs included, and a report whose listed jobs give another verdict); `report_hash` seeds the §9.9 atomic-commit message.
  `findings` are **non-failing** observations (the literal-array landmine) the mechanical
  gate records for the step-4 co-lead to judge — they never flip `passed`. Produced by
  `gate.run_gate` (step 3).
- `ToolReviewVerdict(approved: bool, rationale: str, issues: list[str] = [],
  checks_adequate: bool = True, commit_summary: str = "")` — the provider-decorrelated
  co-lead's code-review verdict (§9.3 step 4); distinct from the reviewer's `ReviewerReport`.
  `commit_summary` is the one-line imperative commit subject the co-lead drafts when
  approving; it becomes the §9.9 atomic-commit message (`approve_edit` falls back to the tool
  name if empty).
- `MergeFlowResult(tool_spec_id: str, status: "committed"|"failed"|"needs_human",
  branch: str | None = None, commit_sha: str | None = None, gate_report: GateReport | None = None,
  review: ToolReviewVerdict | None = None, reason: str = "", cause: "start_failed" | None = None)`
  — return type of `merge_flow.propose_and_pr`. `committed` ⇔ gate-pass ∧ co-lead review-pass.
  `cause` names a failure outside the coder's work beside `reason`: `start_failed`, the coding
  program did not start (an infrastructure fault costing no submission; step 6 K9 follow-up).
- `HumanQuery(id, kind: "clarify_science"|"clarify_code"|"blocked"|"report", message: str,
  asked_by: str, model: str = "", attachments: list[HumanAttachment] = [], reply_dir: Path | None =
  None, created_at)` — a blocked role's raise-to-human
  clarification (§9.7); no `approve` kind (the runtime never asks a human to merge). `message`
  is the body in **Markdown** (the raising LLM composes it — the clarification channels carry
  free-form NL, so Markdown is the container, not a fixed question/context shape; connectors
  polish it per channel). `model` is the backing model id (e.g. `claude-sonnet-4-6`); the
  `sender_label` property renders `"<asked_by> (<model>)"` for connector message bodies, or just
  the role when `model` is blank. The `headline` property is a one-line summary of `message`
  (first meaningful line, capped) for notifications, the Slack thread label, the monitor, and the
  headless fail-safe.
  `report` is a filed report sent for discussion. `attachments` are receipted files built only by
  `hitl.attachments.resolve_attachments` (a model names handles, never paths); `reply_dir` is where
  a connector saves the files the human answers with (`None` = it saves none).
- `HumanAttachment(handle: Handle | None, path: Path, filename: str, mime_type: str, caption: str =
  "")` — one file by reference. Outbound: `handle` names the receipt, `path` the runtime's copy of
  its bytes. Inbound: `handle` is `None` until `mint_reply_attachments` mints it.
- `HumanResponse(query_id: str, answer: str, attachments: list[HumanAttachment] = [], notes:
  list[str] = [], created_at)` — the human's reply. `answer` holds only the human's words; `notes`
  are the connector's own (an attachment too large to send or download). Both are the typed
  contract behind the injectable `human_handler`.
- `LiteratureFinding(claim: str, support: list[str] = [])` — one claim and the handles of the
  documents behind it. Every number in `claim` sits inside a quote binding.
- `LiteratureReport(summary: str = "", findings: list[LiteratureFinding] = [], gaps: list[str] = [],
  attributed_values: list[PaperAttribution] = [], status: Literal["succeeded", "failed"] = "failed")`
  — the librarian's filed report. Field descriptions are the prose the librarian's `edit_report`
  tool shows the model; `attributed_values` is set by the runtime at filing, never by the model.
- `attributed_values` uses the shared `artifacts.PaperAttribution(handle, value, locator)` (0f's), the
  one verify-list shape across roles (human ruling); title and ids resolve from the receipt.
- `UnitDefinition(name, source: str | None = None, model, prompt, report, tool_sets:
  tuple[str, ...], execution: bool (strict), toolkits: tuple[str, ...],
  grant: Grant | None, caps: UnitCaps, reach: ReachSpec)` (property `author_toolkit`: the one toolkit its
  grant's `author_tools` names, or `None`) — one unit definition (`config/units/<name>.yaml`); `name` matches
  `NAME_PATTERN` (`^[a-z][a-z0-9_]*$`); `model` a models.yaml role or one member of it, `<role>/<member>`
  (row 6a M); `source` is a receipt handle prefix (`SOURCE_PATTERN`, the
  part of `HANDLE_PATTERN` before `:`), absent meaning the instance's name (user ruling 2026-11-19); non-empty `toolkits`, and a
  non-empty `reach.environments` or `all`, require `execution`. Field meanings
  and the roles each one separates: `units/DOCS.md`.
- `UnitCaps(react_loop: str)` — the `orchestration.yaml` key holding the unit's tool budget.
- `SeatSpec(name, definition, parent: str | None = None, human: bool = False (strict), brief: str | None = None,
  edits: dict[str, Any] = {})` — one starting seat (`topology.py`): its instance name, the definition it
  instantiates, the seat it reports to, the human edge, the human's first brief for it, its field edits.
- `TopologyCaps(max_agents, max_depth, max_briefs: int | None = None)` — the run's caps under a topology,
  each at most the run's configured value; null: the run's.
- `Topology(schema_version: Literal[1] = 1, name, seats: tuple[SeatSpec, ...], caps: TopologyCaps = TopologyCaps())`
  — a run's starting team; `name` matches `NAME_PATTERN`.
- `default_topology()` — the default starting team (step 6a row S): `reviewer` (root, human) →
  `librarian_io`, and `analyst_lead` (definition `analyst`, brief `COORDINATOR_BRIEF`, edits
  `COORDINATOR_EDITS`: read tools and the catalog, no execution, `grant {spawn: [analyst], author_tools:
  [research_toolkit]}`, the `db` reader store; no model, main's ruling S2-8); its working analysts are
  its own spawns. Config-free: the launch names each seat's member where the configuration is read
  (`config/topology.yaml` names each; without it, each seat's definition's role's first member)
  (`graph.runtime.launch_topology`). A root without the human edge is valid (main's ruling).
  `reviewer_only()` — the reviewer alone; `run_research(topology=reviewer_only())` runs end to end (it builds its
  team by `spawn`, files to the human, resumes after a kill; row 6a X).
- `instance_name(raw) -> str | None` — `raw` made an instance's name (stripped, lowercased, each run of
  other characters one `_`, `_` trimmed), `None` when it breaks `NAME_RULE`; `NAME_MAX` (40),
  `NAME_RULE`, `RESERVED_NAMES` (`human`, `coder`, `overseer`, `input`, `self`, `authoring`, `seats`,
  `inputs`).
- `ReachSpec(read: tuple[str, ...], write: tuple[str, ...], stores: tuple[(str, "reader" | "producer"), ...]
  (≤ 1 entry), network: bool (strict), environments: tuple[str, ...] | "all")` — frozen,
  `extra="forbid"`, every field required: the places the unit reads and writes (names resolved per
  instance by `units.reach`), the store role it holds in the one store it names, whether its REPL and
  shell reach the network, and the environments it may use besides its default one (names as
  `list_env` shows them, `ENVIRONMENT_PATTERN`; `all`: every one its catalogue lists, never inside a
  list; `[]`: its default one only).
- `Grant(spawn: tuple[str, ...] = () (each `NAME_PATTERN`), author_tools: tuple[str, ...] = () (each
  `NAME_PATTERN`), max_agents: int | None (≥ 1, strict), max_depth: int | None (≥ 1, strict))` — frozen,
  `extra="forbid"`: a unit's allow-list (CLAUDE.md §9.7 Grants, rulings 2026-11-29): the definitions it may spawn,
  the toolkits its coding pipeline may author into (one today, `units.definitions.pipeline_grant_problem`),
  and lower run-wide caps for the spawns it and its descendants make (`units.run.Run` enforces them).
  Empty lists hold nothing; a starting unit's comes from its template, a spawned unit's is the one its
  parent set (`spawn(..., grant=)`), within the parent's own.
  `stores` is written as a mapping (`{db: reader}`), held as pairs so the definition stays hashable,
  dumped as a mapping, and described as an object in the JSON Schema.

## Changelog
Compacted 2026-11-21 (D1) and 2026-11-30 (by period); detail in git history.
- 2026-05-26 -> 2026-09-25 — the Pydantic v2 protocol (messages, `FigureRef`/`DocumentRef`, tool
  envelopes, sandbox results); Phase 2's `ToolSpec`, `GateReport`, `ToolReviewVerdict`,
  `MergeFlowResult`, `HumanQuery`/`HumanResponse`; `Field(description=...)` on every model-filled
  field; `AnalystReport.status` default `failed` (F9) and the lead's `rework`/`rationale`/
  `what_to_probe` (A3); `Receipt`, `LiteratureReport`, `ReviewerReport`, `ResearchReport` (2026-09-24;
  `LatexReport`, `ReviewVerdict`, `ReportSection`, `Reference` deleted; ruling: papers cited, never
  text-checked: `PaperAttribution`); attachments [E11]; `ReviewerReport.assign_to` [R1].
- 2026-10-06 -> 2026-11-04 — `Receipt.env`/`env_untested`; replay fields; report-form descriptions
  (A1, A7: `summary` defaults to ""); `Receipt.returned_sha256`; descriptions teach value references
  and the one citing syntax; `FigureRef.receipt` (A3).
- 2026-11-09 -> 2026-11-10 — Phase 3 steps 0a/0b: `GateJob`, `GateReport.jobs` (the CI pipeline);
  descriptions name no toolkit package; `StoreObject`; `ValidationDataset` as a store record;
  `GateReport.infrastructure` (ruling B).
- 2026-11-19 — Phase 3 step 1 C1: `unit.py` (`UnitDefinition`, `UnitCaps`, `NAME_PATTERN`,
  `SOURCE_PATTERN`), exported from the package; `UnitDefinition.source` (user identity ruling,
  option A).
- 2026-11-22 — Phase 3 steps 2–3 (S2, L1a, L1g-b): `Receipt.toolkit` (the producing toolkit's declared
  name, recorded at mint time), `unverified` also marking a toolkit call whose commit could not be read;
  `ReachSpec` and `UnitDefinition.reach` (required), exported; `UnitDefinition.coding_pipeline` is the
  toolkit the unit's coding pipeline authors into (`str | None`, kind B's target, ruling 2026-11-22),
  replacing the bool.
- 2026-11-22 — Step 5 row G1: `ReachSpec.network` and `ReachSpec.environments` (user rulings 2026-11-22:
  role config items on the reach), `Grant` and `UnitDefinition.grant` (any unit may spawn any unit),
  `ENVIRONMENT_PATTERN`; a non-empty `environments` requires `execution`.
- 2026-11-23 — Row BR (briefs on edges, CLAUDE.md §9.8, ruling 2026-11-04): `AnalystReport.tool_request`,
  `AnalystReport.what_to_probe` and `ReviewerReport.follow_up` removed; new `ProbeBrief`, `FollowUpBrief`
  (exported); `AnalystToolRequest` is the worker's `tool_request` brief.
- 2026-11-23 — Row RC1 (typed blocks): new `ToolArgument`, `ToolReturn`, `Dependency` (exported),
  `ArgumentKind`, `JsonScalar`; `ToolSpec` gains `arguments`, `returns`, `depends_on`;
  `AnalystToolRequest` gains optional `arguments`, `returns`, and its `validation_data` may be empty
  (the lead completes it from the catalog; the lead's `ToolSpec` keeps ≥1).
- 2026-11-23 — Row RC1 review fixes: `TypedItem` (written vs unset fields in every dump, blank optional
  text unwritten), `Word`, `RecordPart`, `Finite`; `ValidationDataset` refuses a blank part;
  `ProposedCheck`, `ToolArgument`, `ToolReturn`, `Dependency` are `TypedItem`s.
- 2026-11-23 — Row RC0: `UnitDefinition.validators` removed (user ruling 3: each report class's jobs are
  `orchestration.yaml`'s `report_jobs`; a definition naming `validators` is refused as an extra
  input); `ToolSpec` and `AnalystToolRequest` require `arguments` and `returns`, at least one each
  (ruling 1), their descriptions saying so.
- 2026-11-24 — Row RC0 review: `ToolReviewVerdict.checks_adequate: bool | None` (a rejection's unset
  judgement is filed as `None`, never as true); `toolspec.MIN_SIGNATURE` (1) sets the fewest `arguments`
  and `returns` entries, kept flippable pending the user's ruling on a tool taking no argument (F9a).
- 2026-11-24 — F9a (user ruling): `MIN_SIGNATURE = 0`; `arguments` and `returns` stay required (no default) and
  may be an explicit empty list.
- 2026-11-24 — Row RC2: `JobInput` (a `start_from` line: a receipt handle, or a whole store record),
  `JobBrief` (`question`, `wanted`, `start_from`: a job one unit asks another; grounds nothing) and
  `AnswerReport` (`status` succeeded|failed, default failed; `answer`; `findings`), in `schemas/analysis.py`,
  exported.
- 2026-11-28 — Value boxes row 3: `Receipt.returns` (`dict[str, ReturnRole]`, default `{}`) and
  `Receipt.defaulted` (`list[str]`, default `[]`); `NAVIGATION = "navigation"`; `ReturnRole` (one
  recorded role). Older receipt lines load with both empty.
- 2026-11-28 — Value boxes row 8: `ToolReturn.role` (`BriefReturnRole`: measured, echo, constant;
  optional), so a brief can state each returned value's role; `GATE_JOBS`' minting comment names the
  return roles.
- 2026-11-28 — Value boxes row 9: field descriptions a model reads say each value a claim rests on is a
  citation (`AnalystReport.findings`, `AnswerReport.answer`, `ReviewerReport.abstract`,
  `LiteratureFinding.claim`), replacing "every number its own citation".
- 2026-11-28 — Phase 3 step 6 row K3: `required_jobs(declared)`, `jobs_pass(jobs, declared)` and `GateReport.declared`: our seven jobs, then every job the toolkit declares (`toolkit.<name>`), each required.
- 2026-11-29 — Phase 3 step 6 row K5: `ToolSpec.depends_on`'s description says a link naming an earlier link opens once that link has ended, and one naming none opens at once.
- 2026-11-28 — Phase 3 step 6 K9 follow-up: `MergeFlowResult.cause` (`"start_failed"` or `None`), the machine-readable cause of a link whose coding program did not start.
- 2026-11-29 — Phase 3 step 6 row K6 (CLAUDE.md §9.7 Grants): `Grant.children` renamed `spawn` (default `()`, an empty list allowed), `UnitDefinition.coding_pipeline` folded into `Grant.author_tools` (read through the `author_toolkit` property); a seat file of the old shape is refused at its read (`units.seats.read_seat`).
- 2026-11-30 — `OverseerVerdict` (`schemas.review`): `approved` and `reasons` (non-empty), the overseer's verdict on
  a spawn, filed through its own `turn_end` (`units.overseer`; an ask unreviewed since the same day's ruling).
- 2026-11-30 — `OverseerVerdict` describes a verdict on a spawn (the overseer reviews `spawn` only, user ruling).
- 2026-11-30 — `UnitDefinition.summary` (required, one line, min 1): what the unit is for, the one source the
  spawn tool, `list_peers`, the overseer's view, `/help` and the JSON Schema read (user ruling).
- 2026-11-30 — Row 6a N: `TaskBrief` (`brief`), the task brief of `spawn` and `rebrief`, judged at the call by the
  `brief` class's jobs.
- 2026-11-30 — Row 6a M: `UnitDefinition.model` names a role or one member of it, `<role>/<member>` (pattern; resolved by `models.resolve`).
- 2026-12-01 — Row 6a T1: `topology.py` (`SeatSpec`, `TopologyCaps`, `Topology`, `default_topology`,
  `reviewer_only`), exported; the instance-name rule (`instance_name`, `NAME_MAX`, `NAME_RULE`) and
  `RESERVED_NAMES` moved here from `units.spawn`, which calls them. Rulings (main): structural checks
  here, template and configuration checks in `units.seats.topology_definitions`; no grant subset
  between starting seats (the human's spawns).
- 2026-12-01 — Step 6a row S: one `AnalystReport` (no `rework`/`rationale`, status succeeded|failed); `ProbeBrief`, `FollowUpBrief`, `Assignee` and `ReviewerReport.assign_to` removed; `COORDINATOR_BRIEF`/`COORDINATOR_EDITS` and the default topology's coordinating seat; `ToolCallRequest.requested_by` defaults to `analyst`.
- 2026-12-01 — Step 6a row S (main's ruling S2-8): `COORDINATOR_EDITS` names no model; `config/topology.yaml` names each seat's member. `AnalystReport.status`: a failed report says what was attempted and what blocked it (ruling S2-11).
- 2026-12-01 — Step 6a row X: `reviewer_only()` launched from code and tested end to end (no schema change).
- 2026-12-01 — Row 6a D (docs): the lead/worker wording replaced by the holder and the analyst's parent (`AnalystToolRequest`, `ToolSpec`, `FigureCitation`'s child source); the stale `AnalystReport.status` line (`ok`/`needs_human`) removed; `AnalysisTask`, `ToolCallReview` documented as exported without a production caller; `topology.py` is the launch's input.
- 2026-12-01 — Row 6a D2: `FigureCitation.source`'s description (model-read) names `'self'` and a child's name (its `[<child>:index]` label), no longer `analyst_worker_0` and the analyst lead.
- 2026-12-01 — Row 6a P: `UnitDefinition.source`'s description gives `spectral_fit` as the instance-name example, no longer `analyst_worker_0`.

---
paths:
  - "src/auto_research/schemas/**"
  - "src/auto_research/provenance/**"
  - "src/auto_research/report/**"
  - "src/auto_research/guard/**"
  - "src/auto_research/agents/**"
  - "prompts/**"
---
<!-- CLAUDE.md sections moved here 2026-12-16; loaded by Claude Code when an agent touches a file above -->

## 7. Schemas & protocols

All inter-agent messages are **Pydantic v2** models in `schemas`, failing loudly and early: `ResearchRequest`,
`SearchRequest`/`SearchResult`, `LiteratureReport`, `AnalysisTask`/`AnalystReport`, `ReviewerReport` (title, abstract, sections, key findings, figure handles, tables), `ResearchReport` (the published JSONL envelope),
`Receipt`, `ToolSpec`, `JobBrief`/`AnswerReport` (a job and its answer, §9.7), `HumanQuery`/`HumanResponse`,
`UnitDefinition`, `OverseerVerdict`. Keep the set minimal.

**One analyst report** (step 6a row S): `AnalystReport` holds `summary`, `findings`, `uncertainty`, `status`
(succeeded | failed) and figures; another round is a `rebrief`, never a report field (`rework`, `rationale`,
`needs_human` retired); a failed report says in its summary what was attempted and what blocked it (refused at
`turn_end` otherwise); `tool_request` is a brief of its own (§9.8). `ReviewerReport` has no `assign_to`. Conditional
requirements live in the `turn_end` validator, so a partial write mid-turn is legal and no vendor-unportable
conditional schema is needed.

**Figures by reference, never by value:** a tool writes the image into the call's own folder and returns a `FigureRef`
(`path`, `caption`, `mime_type`, `produced_by`, `created_at`, `sha256`, optional thumbnail); messages carry the refs;
bytes load only at the multimodal-call boundary; the runtime recomputes every declared field. A figure's citable label
arrives where the figure first appears (B18, 2026-10-18).

### Receipts — every artifact by reference, hashed by the runtime

Built 2026-09-24 (`schemas/artifacts.py`, `auto_research.provenance`; normalisation detail in `provenance/DOCS.md`).
- **One shape** (`figure | result | data | paper | web | human | commit`), handles `<source>:<letter><n>`
  (`spectral_fit:r12`, `lib:p4`, `rev:d1`, `input:h1`): the unit's receipt source (§9.4), then the kind's letter.
- **Minted by the runtime, never declared:** the hash is over the bytes the runtime stored; the producer (tool kind,
  toolkit commit, call id, argument hash, environment fingerprint) is stamped by the code that ran the work; a returned
  figure is re-hashed (a disagreeing hash overridden with a note, a missing file dropped). Receipts: every call's output;
  every product declared under `products` in the call's folder `<workdir>/products/<fn>/<call id>/` (ruling 2026-11-04:
  only opt-in output is minted, a store write by the store's records, scratch by nothing); every page fetched, paper
  opened (the PDF), file a human sends, task handed in (`input`). A human's text mints nothing. Every receipt a
  toolkit call mints records the roles its manifest declared at that commit (`Receipt.returns`, flattened: pattern →
  `measured`, `constant`, `log`, `echo:<arg>[,<arg>]`, or `navigation` for a listing) and the arguments the manifest's
  default filled (`Receipt.defaulted`); every toolkit call's arguments are stored; the call's reply names the roles
  (`[roles: /fit measured · $stdout log]`); receipts minted before 2026-11-28 load with both empty and read by value
  (value boxes).
- **Evidence vs record** (ruling 2026-09-25): evidence only from a declared toolkit's tool (`<toolkit>.<pkg>.<tool>`), a
  `commit` (minted when `submit_for_review` commits: tool, SHA, branch, submissions), a paper, or the request. Citing
  anything else is refused, naming it ("a file you read", "a web page", "shell output", "a task brief", "a tool brief",
  "a catalog listing", "a listing a tool returned": a toolkit tool declaring `returns: "navigation"`, such as
  `data_catalog`, whose receipt also passes by no `$ref`, answered "pass the store record the listing names"). Briefs (a task `brief`, a `tool_request`, a tool brief `spec<n>`, a job's brief: reports of their own on the turn's edges, §9.8) are exempt and ground nothing downstream.
- **Ancestry:** files a call names are hashed before it runs; an input an earlier receipt produced is its parent, so
  `failed`/`synthetic` propagate to every descendant (a flagged receipt describes, never grounds). Values pass between
  toolkit calls **by reference** (2026-10-26), `{"$ref": "<handle>#<json-pointer>"}`, resolving only the caller's own
  results (ruling 2026-11-03): a peer's value enters once the caller's own tool reproduced it.
- **Argument kinds** (rulings 2026-11-03): output by reference only; a parameter by reference or typed with its reason
  (`<handle>#/$args/<name>`); paths and settings typed; `output` the call's folder; `record` a store object, typed,
  never a reference (2026-11-12). No typed digit is compared (`RetypeCheck` removed); a chosen value carries who chose
  it and why.
- **View is global, citing is scoped** (ruling 2026-10-27): any unit opens any receipt; it rests a value only on its own
  receipts, the run's inputs, and what the reports it received cite, with ancestors.
- **Store objects** (step 0b): (store, bucket, key, version_id) + our SHA-256, minted from the store's records (version
  listing before and after the call, the gateway log by the unit's keys); a `record` without a version is pinned to the
  latest before the call (no unpinned read); a read of an in-run write links it as parent; a call's flags (`failed`,
  `undeclared_write`, `unverified`, `synthetic`) are stamped on the production (product and generation) the call made;
  a later read carries those live at the generation that recorded the version it read and, through recipe ancestry,
  at the generations of its inputs' versions; a claim does not outlive the call that opened it (the unit's login gives
  up any claim it still holds at each call's open and close); only `ar_human` clears one, on every generation up to
  the clear.
- **One receipt store per run** (`ReceiptStore.for_run`), append-only, replayed on resume, beside the ledger and out of
  every role's reach, so no role re-mints another's evidence.
- **One citing syntax, one formal grammar** (rulings 2026-11-03, 2026-11-28): `provenance/citation.lark` (the `lark`
  wheel, LALR; versioned with `syntax.GRAMMAR_VERSION`) is the spec; `syntax.parse` lexes and parses a text into a tree
  (`Doc[Text | Number | Cite]`), every problem a diagnostic at its line:col, all found in one pass; every check and view
  reads that tree, and each view prints from it, escaping written text. Inside `{{ }}`: `{{handle}}` a whole receipt
  (no value, no box); `{{handle#/json-pointer}}` a returned value, which **is its reference** (2026-10-27; shown at 3
  significant digits, full value a click away); `{{handle#/$args/<name>}}` what call h was given, any argument kind, any
  call, a listing's included (ruling 4, 2026-11-23; D2 2026-11-28): it describes the call, in the choice or fixed box
  (a `$ref` into another call still passes only a chosen or passed value, 2026-11-03; a `$args` value that came in by
  `$ref` from a flagged receipt is refused too); `{{handle "…"}}` an exact span of a text receipt: a toolkit tool's
  declared text (`$stdout`, `$products`) or the request; a paper value attributed with a locator,
  `{{lib:p3 "4.0 ± 0.2 %" Table 2}}` (only papers). A bracketed handle outside a citation (`[h#/k]`, `[… h …]`) is
  refused as markup. A derived number needs a toolkit tool (`tool_request`); the shell grounds nothing (`echo`,
  write-then-read, `python -c`; 2026-09-25).
- **A typed number is text** (user ruling 2026-11-28, retiring 2026-11-03's refusal): a number outside a citation is
  shown as typed, never checked, never boxed, and supports no claim; the uncited-number refusal, its exemption list
  (kept only for the CI pipeline's returned-value check, `bindings.ungrounded_numbers`) and RC4's `$args` hints are
  retired. What `turn_end` checks is every citation: it resolves, lies in the unit's citable scope, a quote is exact and
  comes from a declared text output or the request (never a log; a quote restating a value the tool returned is
  refused with its pointer), a paper value carries its locator, a flagged receipt's values and quotes are refused, its
  `$args` included (a whole cite still describes), and an
  evidence box's chain reaches the store (the lineage job, §9.8).
- **Reserved delimiters ⟦ ⟧** (rulings 2026-11-28): only the runtime draws them, around a boxed value. Every report
  class's parse job refuses a written ⟦ or ⟧ outside a quote's span (inside one they are the receipt's own text, which
  the span must match, F5); a channel text, a child's brief and every other written text a model reads print them as
  `[` `]` (F2); the HTML and LaTeX views escape all written text, so no writer draws a box.
- **Value boxes** (rulings 2026-11-24, 2026-11-28; `provenance/boxes.py` `box_of`, decided from the receipt alone, so
  every check and view agrees, on resume too): **evidence** (a key the manifest declares `measured`, an undeclared key
  equal to no argument of its call, a quote of measured text), **choice** (not from data: a `$args` value the caller
  typed or passed by `$ref`, a key echoing one, the request's words, a value a tool computed only from chosen inputs:
  every call on its chain read no store object and no untracked file, its arguments typed parameters, declared defaults
  or `$ref`s to such values, never a setting or path as written; a file whose bytes a receipt holds is followed like a
  `$ref`; user ruling 6, 2026-11-28), **fixed** (a key declared `constant`, a `$args` value the manifest's
  default filled, an echo of one or of an argument the call was not given, a value in a commit record), **paper** (a
  paper's attribution). The role at a pointer is the deepest covering manifest pattern, a literal before `*` at equal
  depth (equal-depth patterns with different roles are refused at the manifest); a key declared an echo, or an
  undeclared key equal to an argument's leaf, takes that argument's box (a value that came in by `$ref`: its origin's
  box and lineage), and an echo of several arguments is evidence or fixed only when every one is. A quote takes its text's role: a quote from a text declared
  `log` is refused (ruling 1; every log quote, main's call C3), as is a quote of the JSON shown for a tool that printed nothing; a
  quote whose every number the caller typed is a choice. A flagged receipt gets no box; the evidence box is drawn only
  for a value whose chain reaches a store object (`boxes.lineage`, the walk the lineage job runs, which tells a chain of
  only choices from one holding a file or an unknown call: the latter stays evidence and is refused); a value citation
  given no box reads as written, in braces. Neither the request nor a commit record is lineage-checked. **Readers:**
  agents see `⟦evidence 2.72 h#/k⟧`, `⟦choice 0.9 h#/$args/cl⟧`, `⟦fixed 2 h#/$args/band/0⟧`,
  `⟦paper "1.10 ± 0.08" lib:p4 Table 2⟧` (one decision, one printer: `bindings.text_segments` decides each
  citation's box, `bindings.print_segments` prints the segments as agents read them, through `render_values` and
  `roles._for_reader`; a delivered report's segments are recorded on its delivery, and the agent map shows them as
  they are); the HTML page draws
  each box in its colour and border style, no letter (user ruling 2026-12-17), its popover naming the class and
  saying why, a legend under the title; LaTeX one `xcolor` macro per box (a value framed in its colour, a quote in
  its colour; grey print does not tell the classes apart, an accepted limit); a table or figure shown from its receipt carries its box.
- **Normalisation** on both sides of a comparison, never on what is rendered: NFC never NFKC; U+2212 reads `-`;
  paper/web text without whitespace except between digits, math-italic letters as plain (`𝜎` as `σ`); a needle never
  inside a longer number or after a sign it lacks (`0.51` ≠ `-0.51`, `10.51`); `2-8` is a range, `+/-` an error bar; a
  failed quote is answered with the receipt holding it or the closest passage, never with text that lost its sign.
- **Phase 3:** a tool of a toolkit **declared in the run's contract, at a recorded commit,** grounds (built step 2;
  run-wide, since a unit calls only its own toolkits and citing is already scoped); the receipt records its toolkit
  (`Receipt.toolkit`); the producer stamp carries the environment fingerprint (built, step 4).

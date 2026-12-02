# provenance — DOCS

## Purpose

Bind every claim a unit makes to the artifact it rests on. The runtime mints a **receipt**
for each artifact (tool output, figure, data file, paper, web page, human answer, commit), and a
role's report prose cites receipts by handle. The check that a report's numbers actually come
from the receipts it cites runs at the role's single exit, `turn_end` (CLAUDE.md §2b).

## Architecture

```
tool call / fetch / ask_human ──► ReceiptStore.mint ──► receipts.jsonl (append-only) + blobs/<sha>
                                         │ handle "<source>:<letter><n>"
report prose ──► syntax.parse (citation.lark: lex → parse) ──► Doc[Text | Number | Cite] + diagnostics
                     │
                     ├ check_bindings / check_report_fields (bind + check each citation) ──► problems, each at line:col
                     ├ render_bindings (quote → text, cite → marker, value → display) for a page
                     └ render_values ({{h#/k}} → "⟦evidence 2.72 h#/k⟧", box from boxes.box_of) for a model
                       (each view prints from the tree through syntax.print_text, escaping its text)
```

- **The citing syntax is one grammar** (rulings 2026-11-28): `citation.lark`, read by the `lark`
  wheel (LALR, contextual lexer), is the formal spec of CLAUDE.md §7's forms, versioned
  (`syntax.GRAMMAR_VERSION`). `syntax.parse` lexes and parses a text into a `Doc`: its nodes tile the
  source (`Text`, `Number`: `NUMBER_RE` outside every citation, `Cite`), every problem a
  `Diagnostic` (`code`, `severity`, `range` with line:col, `message`, `fix`) found in one pass. The
  top level reads every character; what a writer may not leave is a token class the checks refuse:
  `⟦`/`⟧` (`RESERVED`, the delimiters only the runtime draws; inside a quote's span they are the quoted
  text's own, grammar version 2, main's call F5), a `}}` closing nothing, a `{{` that
  opens no valid citation (the parser's syntax error, naming the forms it expected; reading resumes
  right after it), and a bracketed handle outside every citation (the grammar's second start rule,
  `outside`, read over the text with each citation replaced by spaces). A value reference written
  inside a quote or a locator is read as itself, never as quoted text.

- **Receipts are runtime-minted.** The sha256 is computed over the bytes the runtime stored; the
  producer, call id, toolkit commit and args hash are stamped by the caller that ran the work. A
  tool's own claims about its output are never trusted (the gap figure references had).
- **One store per run**, shared by every role, so a handle means the same artifact everywhere and
  survives a resume (the JSONL is replayed on construction, through `monitor.events.read_rows`).
  Blobs are content-addressed. **Torn lines** (step 5 R2a, R1 §4): lines and blobs are flushed,
  never fsynced (as the run's ledger: a killed process loses nothing; a host or VM loss can lose the
  last receipt lines while the run's ledger or the store kept later writes, the residual
  `monitor/DOCS.md` records with the measurements; no fsync by user ruling 2026-11-23). A torn **last** line
  (a write cut by a kill or a lost OS buffer: its receipt was never handed out) is moved to
  `receipts.torn` and cut off the record at load, so the next receipt starts on its own line and the
  record never holds a fragment; `ReceiptStore.torn` names it and a resume records it on the run's
  ledger (`run.resume.torn`, `file: "receipts.jsonl"`, `graph.runtime._record_torn_receipts`). A
  damaged line before the last refuses the load (`ValueError`): the record itself is broken.
  Residual: a load in a process other than the run's would cut a receipt line the run is still
  writing (only the run's process opens its store today).
- **Inputs are hashed once per run** (cache key: path, size, mtime); a directory is hashed by its
  listing. An input whose bytes an in-run receipt produced links to it as a parent (the in-toto
  materials→products chain), so ancestry is walkable.
- **References link a call to the results it used** (`refs.py`, 2026-10-26). A toolkit argument
  `{"$ref": "<handle>#<json-pointer>"}` is replaced, before the call runs, by the value at that
  pointer in the JSON the receipt holds; the receipt becomes a parent of everything the call mints.
  Only the caller's own toolkit results resolve (user ruling 2026-11-03, the unit's input
  validator): another unit's result is refused with "reproduce it with a tool run of yours", so no
  tool echo can make a peer's value the caller's evidence; a navigation receipt, a failed result or
  changed bytes is refused with a sentence the model acts on. The ledger and the receipt's
  `args_sha256` keep the references as written; the values they stand for are fixed by the
  parent's hash and the pointer. This replaced the retyping measured in run 32814459, where every
  derived input was typed into the arguments, so no call had a parent and two hand-built plot
  inputs carried altered error bars.
- **The input validator decides which arguments must be references** (`inputs.py`, user rulings
  2026-11-03; CLAUDE.md §9.3.9). Every argument of a toolkit tool declares a `kind` in its
  manifest: `data` (a tool's output: references into what the caller's own tools returned, never
  a call's arguments), `parameter` (a reference to the caller's own result, or a typed
  `{"value": …, "reason": "…"}`, or left out for the declared `default`), `path` (typed, or a
  reference to a file the caller's own tool wrote), `setting` (typed), `output` (where the tool
  writes: the runtime fills it, below) and `record` (an object in a named store,
  `{"store", "bucket", "key"[, "version_id"]}` or a non-empty list of them; step 0b: the runtime
  pins a record without a `version_id` to the store's current one before the call, `record_pins`, and the call's
  arguments keep the pinned version). A manifest entry may also declare `reads` (the stores the tool
  reads without a `record` argument, through the catalog; validated like `writes`; it makes the
  package a store package for the CI pipeline, S7) and `writes` (the stores the
  tool creates products in) and `algorithm_version` (text, required with `writes`, part of a
  product's identity), checked by `spec_problems`. A tool names records, never a store's location:
  the retired kind `store` and an argument named `obs_db_root` are refused with `record` as the
  replacement. `check_arguments` judges
  the arguments as the model wrote them, before the runtime pins records and fills defaults
  (`calls.resolve_call_args`); an argument the manifest does not declare is refused, and so is a
  reason on any kind but a parameter. `tool_values` then gives the tool plain values. The call's
  arguments, which `args_sha256` hashes, keep each reason and reference, so a chosen value and why
  it was chosen sit behind the handle of the call that used it: `<handle>#/$args/<name>` reaches
  it (`refs.argument_value`). Passed into a later call (a `$ref`, `refs.point`), only a typed
  parameter or a reference is reachable that way (a setting, a path or a default carries no source;
  the 2026-11-03 rule). In a report, `{{h#/$args/<name>}}` names what call h was given, any argument
  kind (user ruling 4, 2026-11-23; `argument_value(given=True)`): a `resolve` reference that describes
  the call and grounds no result (a flag on the call refuses it, as every citation of a flagged
  receipt: main's call, value boxes row 4, 2026-11-28), rendered labelled as given
  to call h (the model's `render_values`, the report's LaTeX and HTML). This
  replaced the copy refusal (`RetypeCheck`, 2026-10-26 → 2026-11-03), which compared typed floats
  with what results held: by ruling, a typed number now enters only with its reason, shown in every
  result built on it, and nothing compares its digits. The ledger studies behind the design (three
  runs, 926 calls) are the case tables of `tests/test_input_cases.py`.
  A toolkit tool prints summary lines with its result and returns the dict beside them (coder
  contract rule 5), and the result text keeps only the print; so `receipt_call(returned=)` stores
  the returned keys as one JSON blob named on the receipt (`returned_sha256`, hash-checked on every
  read), and a reference resolves against that. A brief that names a handle not in the run is
  refused at the author's `turn_end` (`brief_handle_problems`: every brief's text fields, through
  `agents.react.turn_brief_problems`: an analyst's `tool_request` or a tool brief; row BR; the
  `what_to_probe` and `follow_up` briefs went with step 6a row S).
- **View is global, citing is scoped** (user ruling 2026-10-27). Any unit opens any receipt of the
  run (`RunView`: `view_receipt`, a `$ref`, a message's handles); what it may rest a number on is
  its own `ScopedLookup`.
- **Value references** (user ruling 2026-10-27: every value passes as a handle, the validator
  renders it). Report prose writes `{{<handle>#/<json-pointer>}}`; `check_bindings` resolves it
  against the result's returned value (`refs.returned_value`) in the writer's citing scope and
  refuses a flagged result, a text-only one, a missing key or a pointer at a list or dict. The value
  is shown at `DISPLAY_DIGITS` (3) significant digits (`display_value`), the full value one click
  away on the page. A typed number outside a citation is text (ruling 2026-11-28): shown
  as typed, never checked or boxed. `COPY_MIN_DIGITS` (3) now gates only a quote that copies a
  returned value (refused with its pointer) and a bare-number quote below that many digits. Text after a quote is accepted only for a paper: in run faraday-refs-20261026,
  `{{h "key": 2.71}}` read `key` as the quote and hid 46 of 83 numbers in the unchecked locator.
- **Evidence vs record** (human ruling 2026-09-25: "citing in a report must be to sth it has
  produced, not just read"). Every receipt is a record; only `store.is_evidence(receipt)` receipts
  back a number: a toolkit tool's return and its files/figures (the receipt records a toolkit the
  run's contract declares and the toolkit commit its tool ran at, `toolkit_contract.is_toolkit_receipt`;
  Phase 3 step 2, run-wide), a
  `commit`, a paper (attributed), and the request (`input:`, `research_request`, cite-only).
  `_Resolved.entry` is the one gate: a cited non-evidence receipt is refused by name
  (`NOT_EVIDENCE_NAMES`: "a file you read", "a web page", "shell output", "a task brief", "a tool brief", …); in
  scope it is skipped silently. This closes line-number grounding (`read_file`'s `cat -n`) and the
  existence-over-everything-read coincidence class, and makes the shell typed-number rule
  unnecessary (deleted).
- **Flags propagate.** `failed` (the producing call failed), `synthetic` (it read an object in a
  bucket its store declares synthetic, `stores:` `synthetic_buckets`), `undeclared_write` (it wrote
  in a store its manifest does not name in `writes`, wrote what the store's listing does not show,
  or removed a version) and `unverified` (the runtime could not establish what it read or wrote in a
  store) pass to every descendant (`mint(flags=)` plus every parent's). A flagged receipt can be
  cited to describe what happened; it cannot ground a number.
- **Store reads and writes come from the store's own records** (step 0b S5, `store.records`). The
  executing unit's provider brackets each sandbox call: the store's version listing under the unit's
  writable area before and after, and the access log's lines by the unit's keys during it. Each
  object version the call read pinned joins its `inputs` (`InputFile(basis="object", object=…)`),
  linked to the in-run call that wrote that version when the bytes match (`ReceiptStore.object_writer`,
  else `unverified` with a note); what it wrote is `Receipt.writes` on the result receipt. Every hash
  is the runtime's (GET by version id). The obs-db rules (ObsID folders, `catalog.json`, the
  `synth…` folder regex) are retired (not backwards compatible: a receipt with basis `obsdb` no
  longer loads).
- **Output arguments are the runtime's** (user rulings 2026-11-04, plan item B1). An `output`
  argument names where a tool writes its opt-in science artifacts, and its manifest entry names
  its `shape`: a `folder` (`outdir`), a `file` (`save_path`, `log_path`, `outfile`) or a `prefix`
  for file names (`save_path_prefix`). The runtime places each in the call's own folder,
  `<unit workdir>/products/<fn>/<call id>/`, made before the call runs: a folder is that folder
  whatever the model wrote; a file or prefix keeps only the model's file name (`.`, `..`, blank or
  a non-text value give the default: the file name of the manifest's `default`, which so sets the
  extension, else the argument's name, or `fn` for a prefix; a folder declares no default). The
  call id is
  allocated before the call and passed to `receipt_call`, so the folder's name and the receipts'
  `call_id` agree. The placement is recorded in the call's context (`output_args`,
  `products_dir`), so the ledger rebuilds the placed paths and `args_sha256` matches. An output is
  never hashed as an input. A reason or a reference on one is refused. A tool that still
  names a figure `save_path`/`save_path_prefix` with another kind keeps `FIGURE_PATH_ARGS`; a
  declared `output` wins over the legacy name; figures land in the call's folder too (B2), so two
  calls naming one file never collide (an unnamed one is `<fn>.png`; a ledger before 2026-11-04
  rebuilds with its `figures_dir` and `<fn>_<stamp_ms>`).
- **Only declared products are minted** (user ruling 2026-11-04, opt-in output; plan item B2). A
  tool's return carries `"products": [{"path": …, "caption": …}]` (`capture.PRODUCT_KEYS`: the
  figure keys a tool can know; the runtime computes `sha256` from the bytes, `produced_by`, the call
  id and the time from the call, `mime_type` from the file name). `receipt_call` mints each as a
  `data` receipt over the file's own bytes when it is a file inside the call's products folder
  (and a returned figure the same way: ruling 2026-11-04, figures are opt-in artifacts),
  reached through no link, answered by the unit's opener as a regular file that is not itself a link
  (`capture._reachable(opener)`, step 3; without an opener nothing is minted), within `_MAX_PRODUCTS`
  (20); the folder is anchored
  below the unit's working folder as the runtime made it (a folder the tool replaced by a link is
  not followed), the declared path must resolve to exactly its place there (a `..` is read after
  the link it follows, as the kernel does), and the receipt names that resolved file. Residual: a
  link swapped in between that check and the hash (a process outliving its call) is not caught.
  Every other product is named in a
  `[provenance]` note the model reads (outside the folder, absent, through a link, malformed, past
  the cap, or a tool with no output argument and so no folder). Nothing else a call writes is
  minted: the earlier rule (`data_products`: a named-argument path the call changed, or an
  absolute path printed in its output) is gone, so a parameter file or a cache is scratch, never a
  receipt, and a store write is named on the result receipt's `writes` from the store's own records. A declared product passes to a later call as
  `{"$ref": "<handle>"}` (`refs.resolve_one`, unchanged).
- **Inputs are hashed in the unit's own view** (step 3, L1d): `inputs_before` asks the unit's opener
  (`sandbox.opener`) for every path a call names; the receipt names the path as the unit spells it
  (`/tmp/x` is the unit's own `/tmp`, [F29]) and hashes the bytes the runtime read from the
  descriptor the opener handed back. The run's one input cache is keyed by the unit's view too (the
  opener's `/tmp`), so two units' `/tmp/x` of one size and mtime are hashed apart (L1d review F1). A
  path the opener answers as absent, as neither file nor folder, or as too large to list is no input
  (as before); a path it could not answer (it timed out or died) is named on the call and marks its
  receipts `unverified` (`CallInputs.unhashed`), never dropped silently. A minting provider without
  an opener is refused at construction (`agents.react.SandboxToolProvider`).
  **Ruled diff** (L1d, "the opener answers only the reach"): a folder input's listing leaves out a
  link that resolves outside the unit's reach (the host listing followed it), so such a folder hashes
  differently from its pre-L1d receipt; every other tree hashes as `store._listing` does
  (`tests/test_opener_receipts.py`).
  **Residuals:** a file rewritten in the same mtime tick (~4 ms here) at the same size reuses the
  stale hash within one unit (pre-existing); a product is found reachable by the opener's `stat`
  and then hashed by the runtime from the host path (a process swapping the file in between is not
  caught; a link is, by `_product_problem`'s host resolve); inputs only the REPL mounts (an
  environment's prefix, the bytecode cache) are not hashed; `open_paper` hashes through the opener
  but `document_from_file` stats on the host.
- **One citing syntax** (user ruling 2026-11-03). Citations are `{{src:r12}}` (a whole receipt),
  `{{src:r12#/p}}` (a returned value; `#/$args/<name>` a value the call was given), `{{src:r12 "…"}}`
  (a bounded substring of a text receipt) and a paper's attribution with its place. Each is checked
  on its own and drawn in its box for a reader; a number typed outside one is text (value boxes,
  2026-11-28: the refusal of 2026-11-03 and its `$args` hints of row RC4 are retired).
- **Normalisation** applies to both sides of a comparison and never to what is rendered: NFC (not
  NFKC, which turns `10²³` into `1023`); U+2212 before a digit → `-` (sign-preserving); whitespace
  collapses; paper/web additionally rejoin line-end hyphens, expand ligatures, and drop whitespace
  except between two digits (PDF extraction splits `4 . 0 ± 0 . 2`; measured by the librarian
  session on the Docling cache).
- **Boundary rule** closes the sign-flip hole found in data-to-paper: a needle starting with a
  digit may not follow a digit, `.`, or a sign (`+/-` excepted, it is an error bar); one starting
  with a sign may not follow a digit or `.` (a range, not a minus); one ending in a digit may not
  precede a digit, `.digit` or an exponent.
- **Value boxes** (value boxes row 4, rulings 2026-11-24 and 2026-11-28, main's calls on the row 4
  review; `boxes.py`): every cited value is decided into one of four boxes by code, from the
  receipt alone (`Receipt.returns`, the roles the manifest declared at the commit the tool ran at,
  and `Receipt.defaulted`, the arguments its default filled), never by the writer: **evidence** (a
  key declared `measured`; an undeclared key equal to no argument of its call), **choice**
  (`{{h#/$args/x}}` the caller wrote or passed by `$ref`; the research request's words; a value a
  tool computed only from chosen inputs, user ruling 6, below),
  **fixed** (a key declared `constant`; `{{h#/$args/x}}` the default filled; a coding-pipeline
  commit record), **paper** (a paper's attribution). A key declared an echo, or an undeclared key
  equal to an argument's leaf, takes **that argument's box**: fixed when the default filled it or
  the call was not given it (the value is the tool's own), a choice when the caller typed it, and
  for a value that came in by `$ref` the box and lineage of the value it came from (at the same
  place inside it); echoing several arguments, evidence or fixed only when every one is, else a
  choice. The role at a pointer is the deepest covering pattern, a literal before a `*` at equal
  depth (D1). A quote takes the role of the text the tool printed (`$stdout`) or of its declared
  products (`$products`): a text declared a `log` is refused (logs are navigation: read them, cite
  nothing from them); the JSON the runtime shows for a tool that printed nothing is refused ("cite it
  as `{{h#/<pointer>}}`"); measured or undeclared text is evidence, a choice when every number in
  the quote is one the caller typed (a number, or a string holding it whole; never a default, never
  a value that came in by `$ref`). A receipt carrying any flag gets no box, its `$args` included
  (a flagged receipt describes, never grounds or boxes; the citation check refuses it too). A
  whole-receipt cite and a receipt that is no evidence get no box; scope and the evidence rule stay
  with the citation checks. **The lineage walk** (`store_end`) goes breadth first over the run's
  whole store from the cited receipt and ends at the first receipt whose call read a store object
  pinned (an `object` input) or made one (a write that is not a delete marker: anything in the store
  is science data), following parents (`$ref` receipts and in-run input bytes) except one the call
  named only through `{"$ref": "h#/$args/…"}` (a parameter passed on carries no data: the walk
  follows where that argument itself came from by `$ref`, none for a typed value), every
  `inputs[].receipt` (already among the parents of every receipt `mint` writes), and from a product
  or figure its call's result receipt (same source and call id, which holds the call's writes); a
  visited set stops cycles; it reads receipts only, no catalog. Reaching no store object, the walk
  (`lineage`) tells **only choices** from unknown (user ruling 6, 2026-11-28): every receipt it
  visited is an unflagged toolkit result whose call read no file and no store object, wrote none and
  has its arguments on record, each a typed parameter (`{"value", "reason"}`), filled by the
  manifest's default, a `$ref` the walk visits, or the output folder the runtime placed
  (`<workdir>/products/<fn>/<call id>`), or a product or figure of such a call; such a value is a
  **choice** ("computed by <tool> from chosen inputs (every call on its chain was given only typed
  parameters, declared defaults or such values)", `boxes.CHOSEN_CHAIN`), its quotes and its
  products' too, and the lineage job lets it stand. A setting, a path or a record typed as written
  is no choice for the walk (it names what the tool reads: an ObsID, a file; review F1/F2, the
  ruling's own list). A file the call read whose bytes a receipt of the run holds (`inputs[].receipt`,
  named by a path argument as written or relative to the unit's folder) is followed like a `$ref`:
  its lineage is its origin's (main's call on review F4), so a chosen-only product passed on as a file
  stays a choice and a store-backed one evidence. No choice either: an untracked file anywhere on the
  chain (no receipt holds its bytes; a typed parameter naming one), a delete marker, a missing or flagged receipt or one
  whose arguments are not on record: such a value stays evidence with no store object, which the
  lineage job refuses. **Residual (row 12 review F3):** "only choices" is read from what the receipt
  records, so a tool given only typed parameters that reads what no argument names (the network, a
  REPL session's state, a file its code opens) shows as a choice: it supports no claim either
  (`conventions.md`), but it is no longer refused. **Residuals:** a folder passed as
  a `path` is hashed as a listing and links no receipt, so a chain through a folder of products
  reaches no store object (review C7); an echo of a whole container passed by `$ref` takes the
  container's declared role, and reads a choice when none covers it; the arguments of a call
  minted before 2026-11-28 whose tool returned no keys were never stored, so its quotes stay evidence.
- **A typed number is text** (user ruling 2026-11-28, value boxes): a number outside a citation is
  never checked and is shown as written, never in a box. What `check_bindings` holds is every
  citation: it resolves, lies in the unit's citable scope, a quote is exact and comes from a text the
  tool declares (`boxes.quote_refusal`: never its log, never the values it returned shown as text), a
  paper's value carries its place, a receipt carrying any flag is cited for nothing (a whole cite of
  it describes what happened). A returned value equal to an argument of its call is no echo to
  refuse: its box says it is a choice (or fixed, when the manifest's default gave it). What a
  listing's call was given (`{{h#/$args/…}}`) is citable, a choice (D2); a `$ref` to a listing is
  refused with "pass the store record the listing names" (D3). Every problem names its line:col.
  The reserved delimiters are refused by each report class's parse job (`agents.react.report_written`,
  `agents.roles.verdict_written`, through `reserved_problems`), not here.
- **Exemptions** (numbers that name things: Figure/Table/Eq. references, 4-digit years, source
  designations, …, `bindings._EXEMPT_RES`) remain only for one reader outside the report checks:
  the CI pipeline's returned-value check (`ungrounded_numbers`, `sandbox.returns`).

## Interfaces / Contracts

- `ReceiptStore(root)`: `mint(...) -> Receipt`, `hash_input(path) -> InputFile`, `get(handle)`,
  `text(handle)`, `verify(handle)`, `ancestors(handle)`, `receipts(source=, kind=)`.
  Implements `ReceiptLookup`. Thread-safe minting (one lock). `torn: list[TornLine]` — the torn
  last line its load cut off (empty otherwise; the resume takes and records it).
- `check_bindings(prose, lookup, *, own_source=None, label="this text") -> BindingResult` — every
  citation's problems, each `"<label>, line L:C: …"`.
- `check_report_fields(fields, lookup, *, own_source=None) -> BindingResult` — each list item
  labelled on its own (`finding 2`), one lookup's answers shared.
- `render_bindings(prose, *, own_source, quote, cite, value=None) -> str` — `value(binding)`
  renders a value reference (left as written without one).
- `syntax.parse(source) -> Doc` (cached; immutable); `Doc(source, nodes, diagnostics)`, `.cites`,
  `.numbers`; `Text`/`Number(start, end, text)`; `Cite(start, end, handle, pointer=None, quote=None,
  locator=None)`, `.form` (`value`, `quote`, `whole`; the handle as written, `self:` unresolved);
  `Diagnostic(code, severity, range, message, fix, expected=())`, `code` one of `reserved`, `open`,
  `close`, `markup`; `Range(start, end)` of `Position(offset, line, column)`, printed
  `line L:C`; `syntax.print_text(doc, cite, escape, start=0, end=None) -> str` — one view's
  printer: each citation beginning in the range as `cite(c)` (`None`: as written), every other
  character through `escape`; `GRAMMAR_VERSION`, `GRAMMAR_PATH`, `RESERVED`, `NUMBER_RE`.
- `bindings.bind_cite(cite, own_source) -> Binding` (`self:` resolved in a quote or a whole cite);
  `bindings.reserved_problems(text | doc, label) -> list[str]` (each written `⟦`/`⟧` outside a quote's
  span by line:col, up to `_MAX_LISTED`; the one refusal every report class's parse job runs);
  `Binding.pointer` (a value reference's JSON pointer, else `None`);
  `syntax.Doc.at(offset) -> Position` (a problem's line:col);
  `bindings.display_value(value) -> str` (an int whole, a float to `DISPLAY_DIGITS` significant
  digits, `e` notation outside 1e-3..1e6); `bindings.referenced_value(lookup, binding)`;
  `bindings.render_values(prose, lookup, *, own_source=None) -> str` — the agent view's printer, from
  the parser's tree: each citation with a value in its box (`bindings.boxed_citation(lookup, binding)
  -> str | None`: `⟦evidence 2.72 h#/k⟧`, `⟦choice 0.9 h#/$args/cl⟧`, `⟦fixed 2 h#/$args/band/0⟧`, a
  quote `⟦evidence "kT = 1.23" h⟧`, a paper's value `⟦paper "1.10 ± 0.08" lib:p4 Table 2⟧`; the value
  from the receipt, a quote's span and the locator escaped; drawn only for a citation that stands, an
  evidence box only once its chain reaches a store object); a whole cite, a citation with no box and
  a typed number as written; a `⟦`/`⟧` the writer typed prints as `[`/`]`
  (`bindings.escape_reserved(text)`, which channel delivery uses too); `DISPLAY_DIGITS = 3`,
  `COPY_MIN_DIGITS = 3` (gates quote copies and bare-number quotes only).
- `boxes.box_of(lookup, citation) -> Boxed` (`lookup`: the run's store or a lookup over it, read
  through its `.store`; `citation`: anything with `handle`, `pointer`, `quote`, as
  `bindings.bind_cite` gives it, `self:` resolved); `boxes.Boxed(box, why, store_object=None,
  refusal=None)`: `box` a `boxes.Box` (`EVIDENCE`, `CHOICE`, `FIXED`, `PAPER`, a `StrEnum` whose
  values are the words the views print) or `None`; `why` the decision in words (an evidence box
  names the store object its chain reaches, `db raw/k@v3`, or "its chain reaches no store object";
  a choice the argument's source, `refs.argument_source`; a fixed value the commit; a `$args`
  citation that does not read, no box and the reading's error); `store_object`
  the `StoreObject` an evidence value's chain reaches; `refusal` the text a check returns for a
  quote from a declared log or of the JSON shown for a tool that printed nothing (its box `None`;
  it names the receipt and pointer form to cite instead). A flagged receipt's `box` is `None`.
  `boxes.quote_refusal(lookup, citation) -> str | None` — that refusal alone, for a quote of a
  toolkit result or product, without deciding a box or walking a chain (the citation check's
  reader). `boxes.role_at(returns, pointer) -> str | None` (the
  recorded role at a JSON pointer, or of `$stdout`/`$products`; `{"": "navigation"}` covers
  everything). `boxes.lineage(lookup, handle) -> Lineage` (the lineage walk;
  `boxes.Lineage(store_object=None, only_choices=False)`: the store object the chain reaches, else
  whether every call on it took only chosen inputs) and `boxes.store_end(lookup, handle) ->
  StoreObject | None` (its store object); `boxes.provenance(lookup, handle) -> list[Step]` (every receipt
  the result rests on, most recent first, then the store objects reached; `Step(handle, receipt,
  store_object, sources, made)`, `Source(kind, key, target)` with kind `ref`, `args`, `file`, `object`,
  `call` or `parent`, `key` a reference as written or a file's name, an `$args` reference whose
  value was typed kept with no target; `object_key(store_object)`, `store:bucket/key@version`; steps
  newest first by the store's minting order, never the clock; one call-id index per walk), read by
  `view_receipt`.
  `boxes.STDOUT`, `boxes.PRODUCTS`, `boxes.LOG`.
- `RunView(store)` — a `ScopedLookup` that sees every receipt of the run (viewing, never citing).
- `ReceiptStore.for_run(run_dir) -> ReceiptStore` — the one store per run in this process; every
  role gets its store here (two instances on one directory would mint duplicate handles).
- `ReceiptStore.at(root, *, read_only=False) -> ReceiptStore` — the process's one store over the receipts
  folder `root` (`for_run` calls it); with `read_only` and no store held, an unregistered reader that skips a
  torn last line, never cuts it, and refuses `mint` and `put_blob` (`.read_only`).
- `store.is_evidence(receipt) -> bool` (a toolkit result per `toolkit_contract.is_toolkit_receipt`:
  recorded toolkit declared, recorded toolkit commit; never a receipt of a listing tool,
  `store.is_navigation(receipt)`: `Receipt.returns == {"": "navigation"}`);
  `store.not_evidence_name(receipt, default=None)` (how a refusal names a non-evidence receipt:
  `NAVIGATION_NAME = "a listing a tool returned"` for a listing, else `NOT_EVIDENCE_NAMES` by producer,
  else `default`; used by `_Resolved.entry` and `refs.resolve_one`);
  `REQUEST_PRODUCER = "research_request"`, `NOT_EVIDENCE_NAMES` (producer → how a refusal names it);
  `HARNESS_PRODUCERS` — every producer the runtime mints that is not a toolkit tool (`mcp` for every
  MCP kind, `docling` for a parsed document's figures): a toolkit's declared name equals and prefixes
  none of them (`toolkit_contract`), so no configuration makes one evidence. A new harness producer
  is added here.
- `calls.resolve_call_args(arguments, context) -> dict` — the arguments an executing unit's call runs with
  (the model's, completed by the runtime's context; `output_args` + `products_dir` place every
  output argument in the call's own folder; `records` replaces each record argument with its pinned
  value); `calls.args_digest(args)` — the
  `Receipt.args_sha256` hash; `calls.ledger_calls(path) -> list[LedgerCall]` — every call in a
  ledger that minted receipts, with its rebuilt `ran_args` (what the receipts hash) and `sent_args`
  (what the tool received: without the runtime-only `env` / `shell_env`); a call answered without
  running, or one that does not rebuild, is left out; `calls.calls_by_receipt(calls, receipts) ->
  {handle: LedgerCall}` — a receipt matched to its call by identity (source = actor, `call_id`
  named on the `tool_result` line) and proven by the rebuilt-args hash; unmatched otherwise. Any
  subset of receipts in any order. `calls.FIGURE_PATH_ARGS`.
- `ScopedLookup(store, *, own_source, admitted=())` — what one agent may cite: its own receipts
  (live) plus admitted handles and their ancestors; `.admit(handles)`, `.handles()`.
- `capture.inputs_before(store, args, *, cwd, skip_keys, opener=None) -> CallInputs` (the files and
  folders the arguments name that the unit's `opener` answers, hashed in its view and named in its
  spelling: `/tmp/x` is the unit's own `/tmp` [F29]; without an opener, none) and
  `capture.receipt_call(store, *, source, produced_by, args, text, failed, state, figures, cwd,
  toolkit_root, kind, fields, parents=(), returned=None, call_id=None, products=(), products_dir=None,
  reads=(), writes=(), flags=(), opener=None) -> CallReceipts` (`opener`: the unit's, for the products'
  and figures' reachability) (`reads`/`writes`/`flags`: a `store.records.CallIO`'s) — one tool call to receipts (`products` minted as above, inside `products_dir`); `call_id` is the id the caller allocated before the call ran (it names the
  call's products folder), a fresh one otherwise; `parents`
  (the call's `$ref` receipts) go on every receipt it mints; `.header()` is the line the model sees
  (`[receipt h] ← parents`), and for a toolkit call a second line naming its roles
  (`capture.roles_line`: `[roles: /fit_stat measured · /obsid echo of obsid · $products log]`,
  `[roles: navigation]`, `[roles: none declared]`). `returns=` (the manifest's roles, flattened;
  `None` for a call with no manifest: recorded `{}`, no line) and `defaulted=` (the arguments the
  manifest's default filled) go on every receipt the call mints (value boxes row 3). Every receipt of a toolkit producer records its toolkit
  (`Receipt.toolkit`, `toolkit_contract.owner`). The recorded name decides no evidence status:
  `owner` is the producer's first segment and `is_toolkit_receipt` requires the producer inside the
  recorded toolkit, so evidence is the producer-name rule plus a recorded commit; the field serves the
  resume check (`check_resumed_toolkits`) and the HTML display (`report.html._tool_name`); one whose commit is `None` on a call that did not
  fail is marked `unverified` with a note (it and its descendants ground nothing).
  `capture.toolkit_commit(root)` reads HEAD (read-only): a full SHA-1 or SHA-256 object name, else
  `None`. A unit's REPL whose boot commit does not read refuses to start (`PersistentSandbox.start`),
  so its calls fail as a failed start does.
- `refs.resolve_refs(args, store, usable) -> (resolved_args, parents)` — every `{"$ref": …}` in an
  argument tree replaced by its value; `usable(handle)` is the caller's scope; raises `RefError`
  (its message is the model's) on the first that does not resolve, so nothing runs. A `data`
  receipt the caller's tool wrote resolves to its path while the file hashes to its receipt
  (digest cached by path, size and mtime); `<handle>#/$args/<name>` to an argument of the
  caller's earlier call. A brief (`input:`) is never a source: it is informal, like a message
  (user ruling 2026-11-03); a value it states is typed with its reason.
- `inputs.check_arguments(tool, arguments, schema, *, runtime=frozenset()) -> str | None` — the
  refusal for arguments, as written, that break their kinds (`runtime`: names the runtime consumes,
  `env`); `inputs.tool_values(args, schema, store, usable) -> ToolValues(sent, parents)` — the
  completed arguments as the tool receives them, used by the tool-boundary guard
  (`guard.inputs.validated`, the one call path of a toolkit tool, B23).
  `ledger_calls(...).sent_args` keep the references; `report.html.reproduce_code` resolves them
  from the store for a rerun.
- Invariant: every problem string names what is wrong and what to do, because it is returned to
  the model as a `turn_end` refusal. Only a receipt the text itself cites produces a problem; a
  scope receipt that is missing, stale or flagged silently grounds nothing.

## Dependencies

`schemas.artifacts` (Receipt, InputFile, handle pattern), `schemas.figures` (FigureRef, via
`Receipt.to_figure_ref`), the `lark` wheel (`syntax`, pinned in `environment.yml`). Standard
library only otherwise. Used by `agents.react` (minting in the
tool providers, the report tools, `turn_end`), the librarian tools, the reviewer tools and the
report renderer.

## Dictionary-level reference

- `ReceiptStore.mint(*, source, kind, produced_by, data=None, path=None, call_id=None,
  toolkit_commit=None, args=None, inputs=(), parents=(), failed=False, flags=(), **fields)` (`flags`:
  the caller's own marks; `writes=` passes through `fields`) — exactly one of
  `data` (stored as a blob) / `path` (hashed in place). `fields` carries the kind-specific receipt
  fields (`caption`, `mime_type`, `title`, `ids`, `source_sha256`, `parser`, `commit_sha`).
- `ReceiptStore.hash_input(path, opener=None) -> InputFile` — cached per (path, size, mtime); links
  `receipt` when the bytes match an in-run receipt. With `opener` (every unit call, step 3) the path is
  stat'ed, listed (`Opener.listing`) or read (from the descriptor it hands back) in the unit's own view
  and named as that view spells it; a FIFO or device raises `OSError`; without one, on the host.
- `ReceiptStore.object_writer(store, bucket, key, version_id) -> Receipt | None` — the result receipt
  whose call wrote that object version (`Receipt.writes`, delete markers excepted), indexed on replay.
- `ReceiptStore.text(handle) -> str | None` — the text a quote is checked against (result, web,
  paper, human; a data file when it decodes as UTF-8).
- `ReceiptStore.verify(handle) -> str | None` — re-hash; a problem sentence or `None`.
- `ReceiptStore.ancestors(handle) -> list[Receipt]` — transitive parents.
- `normalise(text, kind) -> str`; `bounded_find(hay, needle) -> bool`.
- `parse_bindings(prose, *, own_source) -> list[Binding]` — the tree's citations (`syntax.parse`), `self:` resolved to `own_source` in a quote or a whole cite.
- `Binding(start, end, handle, quote)`; `BindingResult(problems, bindings, jobs)`, `.cited`,
  `.add(job, problem)`, `.by_job(job)` — each problem tagged with its report-validation job (row
  RC0, `guard.jobs`): `resolve` (the citation names something readable as written: a handle that is
  no receipt of the run, worded "which is not a receipt of this run", changed bytes, an unreadable
  reference, a quote not found, stray markup) or `evidence` (what it names may ground the claim:
  out of the citable scope, "which is not a receipt you can cite"; navigation; flagged; a paper's
  locator; a bare or copied quote; a quote from a declared log or of returned values shown as text).
  `is_args(pointer)` — a reference into a call's arguments.
- `sha256_file(path)`.
- `capture.parse_products(raw) -> (list[DeclaredProduct], notes)` — the one reading of a returned
  `products` list (exactly `PRODUCT_KEYS`, each non-empty text), used by `receipt_call`'s caller
  and the gate; `capture.DeclaredProduct(path, caption)`; `capture.PRODUCT_KEYS = ("path",
  "caption")`. `CallInputs` holds `inputs` and `started_ns` (the pre-call stats it held for the
  removed rule are gone).
- `capture.call_started_ns()` — call start on `CLOCK_REALTIME_COARSE` so it compares with mtimes.
- `store.checkable_text(raw)` — the decode rule behind `ReceiptStore.text`.
- `bindings.ungrounded_numbers(prose, usable, *, masked)` — the number-grounding loop the CI
  pipeline's returned-value check uses (`sandbox.returns`).
- `bindings._Resolved.listing(handle) -> Receipt | None` — a listing tool's receipt in the unit's
  scope, for a `{{h#/$args/…}}` citation of it.
- `refs.REF_KEY = "$ref"`; `refs.is_ref(value)` (exactly one key, a string); `refs.split_ref(text)
  -> (handle, pointer)` (no `#`: the whole value); `refs.refs_in(args) -> list[str]`.
- `refs.passable(store, handle) -> bool` — a toolkit tool's result (kind `result`, evidence, not
  `input:`); the only kind a reference resolves.
- `refs.returned_value(store, handle)` — the receipt's JSON, its `CONSOLE_SEPARATOR` tail set
  aside (`sandbox.runner.normalize_tool_raw` writes it); `RefError` on changed bytes or plain text.
- `refs.resolve_one(store, text, usable) -> (value, handle)`; RFC 6901 pointers (`~0`, `~1`); a
  miss names the keys or the index bound that exist.
- `refs.handles_named(text) -> list[str]` — every handle-shaped string a text names, bracketed or
  bare, once each (a message's handles).
- `inputs.ARG_KINDS = ("data", "parameter", "path", "setting", "output", "record")`;
  `inputs.RECORD_KEYS = ("store", "bucket", "key", "version_id")`; `inputs.record_value(value) -> dict | None`
  (one record: `store`, `bucket` and `key` required, `version_id` optional, each non-blank text and
  no reference, no other key); `inputs.declared_records(schema) -> list[str]`;
  `inputs.CurrentVersion = Callable[[str, str, str], str]` (`(store, bucket, key) -> version_id`,
  raising `inputs.NoSuchRecord` for an absent object, its subclass `inputs.RetiredRecord` (its text the
  store's: when and why the human retired the object's product) for a retired one, any other exception a store fault: the
  interface the store seam supplies, passed as `SandboxToolProvider(record_versions=)` and read by
  `guard.inputs.call_context`);
  `inputs.record_pins(arguments, schema, current) -> {argument: pinned value}` (each record argument
  holding a record without a `version_id`, the same record or list with every `version_id` set; raises `RecordPinError` — a
  `LookupError`, its message the model's — when `current` is `None`, finds no object or fails; a
  `RetiredRecord` is passed on in the store's words, `argument <name>: <its text>`);
  `inputs.WRITES_KEY = "writes"`, `inputs.ALGORITHM_VERSION_KEY = "algorithm_version"`;
  `inputs.spec_problems(tool, spec) -> list[str]` (the whole manifest entry: `manifest_problems` of
  its `args_schema`, a `writes` that is not a non-empty list of distinct store names, an
  `algorithm_version` that is not text or is absent beside `writes`, `returns_problems` of its
  `returns`; used by the registry and the gate's `structural.argument_kinds`);
  `inputs.RETURNS_KEY = "returns"`, `inputs.TEXT_OUTPUTS = ("$stdout", "$products")`,
  `inputs.VALUE_ROLES = ("measured", "constant")`, `inputs.TEXT_ROLES = ("measured", "log")`,
  `inputs.ECHO = "echo"`; `inputs.returns_problems(tool, returns, schema=None, writes=None) ->
  list[str]` (value boxes row 3: `None` declares nothing; else `"navigation"` (refused beside
  `writes` or an `output` argument: a listing writes no products) or a non-empty mapping whose keys are `$stdout`/`$products` (role `measured` or `log`;
  `$products` only on a tool with an `output` argument) or RFC 6901 pointer patterns (`/`-led, no
  empty segment, `~0`/`~1` escapes, a `*` segment any key or index) with role `measured`,
  `constant` or `{"role": "echo", "of": <argument> | [<argument>, …]}` naming declared arguments;
  two patterns of equal depth that can name one value with different roles are refused (an echo of
  the same arguments in another order is one role); checked at
  launch, by the CI pipeline and at the call, `guard.inputs.validated`); `inputs.flat_returns(returns)
  -> dict[str, str]` (what `Receipt.returns` records: an echo as `echo:<a>[,<b>…]`, a listing as
  `{"": "navigation"}`, none as `{}`);
  `inputs.RETIRED_KINDS = ("store",)` (refused by `manifest_problems`, naming `record`);
  `inputs.OUTPUT_SHAPE_KEY = "shape"`, `inputs.OUTPUT_SHAPES = ("folder", "file", "prefix")`;
  `inputs.declared_outputs(schema) -> {argument: shape}` (what `guard.inputs.call_context` records as
  `output_args`); `inputs.declared_output_names(schema) -> {argument: file name}` (a file or
  prefix output's manifest `default`, recorded as `output_names`); `inputs.output_name(value) ->
  str` (the file name an output keeps, `""` for none); `inputs.declared_kinds(schema)`,
  `inputs.declared_defaults(schema)` (parameters and settings with a `default`, `inputs.DEFAULTED_KINDS`,
  which `guard.inputs.call_context` records as `defaults`; a setting's since value boxes row 3); `inputs.manifest_problems(tool, schema) -> list[str]` (no kind, an unknown kind, an
  optional parameter without a default, an output without a known shape, a store's location: refused
  at launch, at the gate and at the call).
- `refs.VALUE_KEY, refs.REASON_KEY = "value", "reason"`; `refs.typed_parameter(value) -> (value,
  reason) | None` (exactly those two keys, a non-empty reason, no reference inside; a JSON string
  of one is read as the REPL would).
- `refs.ARGS_POINTER = "/$args"`; `refs.point(store, handle, pointer)` (the returned value, or the
  arguments under `/$args`); `refs.argument_value(store, handle, pointer, *, given=False)` (`given`:
  a report's reference to what the call was given, any argument as recorded);
  `refs.argument_source(store, handle, pointer) -> str` ("chosen by X: reason", or "passed from
  <the reference at the pointer>", followed through a `$args` chain to its reason);
  `refs.received_arguments(store, handle) -> dict` (a call's arguments as its tool received them:
  typed parameters unwrapped, references resolved; `leaves()` excludes every number in it, so an
  echo of a value a reference carried is never credited to the echoing call);
  `refs.call_arguments(store, handle)` (the call's recorded arguments, `{}` when absent or changed).
- `refs.unviewable_handles(text, viewable)`, `refs.brief_handle_problems(field, text, viewable)` —
  the handles a brief names that are not receipts of the run, and the `turn_end` refusal naming
  them.
- `ReceiptStore.put_blob(data) -> (path, sha256)` (content-addressed, atomic) and
  `ReceiptStore.blob_path(sha256)`; `receipt_call(returned=)` sets `returned_sha256`.

## Changelog
Compacted 2026-11-21 (D1) and 2026-11-30 (by period); detail in git history. Rulings in force are listed one per line.
- 2026-09-24 -> 2026-10-07 — created: `Receipt`, the run store, grounding (normalisation, boundary
  rule, exemptions); `is_evidence` [R7]; only allow-listed, non-link files receipted [F22][F26];
  `Receipt.env` and environment stamps (env plan B1–B3b); input hashing never ends a call.
- 2026-10-17 — provenance replay: `calls.resolve_call_args`, `ledger_calls`, number sources for the
  HTML report.
- 2026-10-26 -> 2026-10-27 — receipt references (`refs.py`, `$ref`), value references
  `{{h#/pointer}}`, view global and citing scoped; the copy refusal `RetypeCheck` (removed
  2026-11-03).
- 2026-11-03 -> 2026-11-04 — the input validator's tool-input job (`inputs.py`, argument kinds; owner
  of a `$ref` is self); one citing syntax (`{{ }}`); the `output` kind and only declared products
  minted (B1–B3, E1g); a tool brief is "a tool brief", never evidence (C3).
- 2026-11-09 -> 2026-11-11 — Phase 3 steps 0a/0b: the toolkit producer from the bound contract
  (`TOOLKIT_PRODUCER_PREFIX` removed); host `/tmp` never receipted (ruling D25); the `record` kind and
  one record shape (S3); receipts from the store's own records (S5), the commit a call's process
  imported, carried flags; "a catalog listing" (S9); manifest `reads` (S7); `RETIRED_STORE_ARGS`
  removed (domain-neutral ruling).
- 2026-11-19 — Phase 3 step 1 B23: the callers of the tool-boundary functions moved from the
  providers to the guard (`guard/inputs.py`, `guard/receipts.py`); this package unchanged.

Rulings in force:
- 2026-09-24 — papers are cited by attribution with a locator, never text-matched.
- 2026-09-25 — evidence is what the analysis produced (`is_evidence`, human ruling R7).
- 2026-10-06 — a receipted file that changed on disk is alerted and still sent (human ruling).
- 2026-10-26 — a reference may name a receipt the caller can open but not cite.
- 2026-10-27 — the batch after run faraday-refs-20261026: value references, view global.
- 2026-11-03 — the input validator binds what goes in (a `$ref` resolves only the caller's own
  results); the copy refusal removed (ruling 1); a brief is informal, never a source (brief
  parameters purged); a chosen value is stated through its call's argument only; one citing syntax.
- 2026-11-04 — the `output` argument kind; a file or prefix output's manifest `default` names its
  default file (main session); only declared products are minted; a returned figure is minted only
  inside the call's folder (B3).
- 2026-11-10 — no shim for the removed observation-path fill (human ruling); one record shape for the
  catalog and the toolkit helper (coordinator); manifest `reads` (main ruling 2).
- 2026-11-11 — no domain name in `src/` (domain-neutral ruling).
- 2026-11-22 — Phase 3 steps 2–3 (S2, L1d and their reviews): `is_evidence` reads the recorded toolkit
  and requires a recorded toolkit commit; `receipt_call` records `Receipt.toolkit` (which decides no
  evidence status: resume check and display only) and marks a commit-less toolkit result `unverified`;
  `toolkit_commit` accepts SHA-256 object names (S2). Input hashing and the products-reachability check
  go through the unit's opener (`inputs_before(opener=)`, `receipt_call(opener=)`,
  `ReceiptStore.hash_input(path, opener)`); `capture._allow_listed` and `_stat` replaced by
  `_reachable(opener)` (regular, not a link, inside the reach; nothing without an opener); receipts
  spell `/tmp` paths as the unit's jail does [F29]; the input cache keyed by the unit's view (F1); an
  input the opener could not answer marks the call `unverified` with a note (`CallInputs.unhashed`,
  F8); the product note reads "could not be read inside your reach"; the listing change for a link
  leaving the reach recorded as a ruled diff (F4); residuals recorded (L1d).
- 2026-11-22 — Ruling (main, S2): close every commit gap at its root, then require the commit.
- 2026-11-22 — Phase 3 step 5 R2a: the load reads through `monitor.events.read_rows`; a torn last
  line goes to `receipts.torn` and is cut off (`ReceiptStore.torn`, recorded on resume), a damaged
  earlier line refuses; no fsync (measured, residual in `monitor/DOCS.md`); `calls.ledger_calls`
  reads through `read_rows`.
- 2026-11-23 — R2a review: residual recorded (the load's cut outside the run's process).
- 2026-11-23 — DOC5: the torn-lines note cites the no-fsync ruling.
- 2026-11-23 — Row BR: a brief's handles are checked by the briefs' validator (`turn_brief_problems`)
  for every brief type; the refusal texts of `capture`/`inputs` name "a tool_request brief".
- 2026-11-23 — Row RC4: the uncited-number refusal names a typed value's `{{h#/$args/<name>}}`
  citation when a call the unit may cite was given it (`_Resolved.arguments`, `_given_as`; any
  digit count, integers and strings included); a setting holds none (`refs.argument_value`).
- 2026-11-23 — RC4 review: a short number's hint only from the receipts the text rests on; every
  argument of a call holding the value, the band edge beside a typed neighbour first; the scope scan
  skips non-toolkit receipts, reads each arguments blob once, skips file and `$args` references and
  oversized results, confirms a match by `argument_value` (300 receipts: 118 → 40 ms per check);
  `given` restored as it was (no `OSError` caught).
- 2026-11-23 — Row RC0: `BindingResult.jobs`/`add`/`by_job` (each problem tagged `resolve` or
  `evidence`, texts unchanged); a cited handle that is no receipt of the run reads "which is not a
  receipt of this run" (resolve), apart from one outside the citable scope (evidence, wording kept);
  `{{h#/$args/<name>}}` reads any argument the call was given (user ruling 4; `argument_value(given=)`,
  `_Resolved.given`/`arguments` include settings, so a typed setting is offered its `$args`
  citation), is not refused for a flag on the call, and renders "[given to call h: …]" for a model;
  a `$ref` into another call still reaches only a chosen or passed value; `referenced_value` reads a
  `$args` reference without the call's returned value.
- 2026-11-24 — Row RC0 review: a `{{h#/$args/<name>}}` whose argument was passed in by `$ref` keeps the flag
  rule (the call or the receipt it was read from flagged: refused under evidence; `_carried`), so a
  flagged result is not laundered through a later call's arguments; `ARGS_HINT_EVERY_KIND` says
  whether a refusal's hint offers `$args` for a setting too (False since the F2 ruling, 2026-11-24).
- 2026-11-24 — Review RC5 (wording only): the echo refusal shows the call's argument as a value given
  to that call (with its reason when one was typed); the uncited-number refusal says a `$args`
  citation describes the call, a result being the value a tool returned. `_given_as` unchanged
  (awaits the F2 ruling).
- 2026-11-24 — F2 ruled (user): the refusal hint offers `{{h#/$args/<name>}}` only for a parameter typed
  with its reason or a value passed by reference, never for a setting; `ARGS_HINT_EVERY_KIND = False`.
- 2026-11-28 — en-dash fix (value boxes row 1): the source-designation exemption in `bindings._EXEMPT_RES` accepts U+2013 as the sign ("Swift J1727.8–1613", "4U 1630–47", "GX 339–4"); `NUMBER_RE` unchanged, so "2–8 keV" and "PD 2–8" stay refused. Residual: "ABC 1000–2000" now exempt in the en-dash spelling too, as it already was with hyphen and U+2212.
- 2026-11-28 — Value boxes row 3 (roles on receipts): a manifest entry's `returns` (`inputs.RETURNS_KEY`)
  is shape-checked by `returns_problems` inside `spec_problems` (launch, CI pipeline, call) and
  recorded flattened on every receipt the call mints (`flat_returns`, `receipt_call(returns=,
  defaulted=)`, `Receipt.returns`/`defaulted`); a toolkit call's header gains a roles line
  (`capture.roles_line`); `declared_defaults` fills settings' declared defaults too (no shipped
  manifest declared one); a listing tool's receipts are no evidence (`store.is_navigation`), refused
  as "a listing a tool returned" in a citation and a `$ref` (`store.not_evidence_name`, used by
  `bindings._Resolved.entry` and `refs.resolve_one`). Equal-depth overlapping patterns with different
  roles are refused outright (the plan's precedence tie-break then only orders equal roles).
- 2026-11-28 — Row 3 review (stateless review): `"navigation"` refused beside an `output`
  argument (a listing's product read by a later call would ground it, navigation being no flag);
  an echo of the same arguments in another order is not a conflict; the conflict hint names the fix
  that always applies (replace the `*` pattern by its keys). Its rulings are in CLAUDE.md §7, its residuals in CLAUDE.md §13 "Value boxes residuals".
- 2026-11-28 — Report-text parser (value boxes row 0, rulings 2026-11-28: `lark`, one versioned
  grammar, `⟦ ⟧` reserved): new `syntax.py` + `citation.lark` (lex → parse → `Doc[Text | Number |
  Cite]` with diagnostics as data, all in one pass); `CITE_RE`, `QUOTE_RE`, `VALUE_RE`, `_MARKUP_LEFT`
  and `_H` deleted, `parse_bindings`, `check_bindings` (markup, numbers), `render_bindings`,
  `render_values` read the tree (`bind_cite`, `typed_numbers`); `NUMBER_RE` moved to `syntax` (the
  parser's number pass, unchanged; `_EXEMPT_RES` unchanged). Parity: every refusal and view
  byte-identical on the suites' reports; a written `⟦`/`⟧` is refused (`resolve`) by its line:col,
  and the agent view prints one as a bracket. Deviation from the regexes (differential fuzz, 600k
  texts): a quote citation following an unclosed quote and a value reference on one line, which the
  regexes lost to their value-first scan, is read (the stray `{{` before it still refused).
- 2026-11-28 — Row 0 review (stateless review): `reserved_problems` shared by the citation
  pass and every brief and job (`agents.react.brief_problems`); the grammar's hand-copied handle patterns pinned by a test.
- 2026-11-28 — Value boxes row 4 (box decision and lineage walk): new `boxes.py` (`Box`, `Boxed`,
  `role_at`, `box_of`, `store_end`), read by nothing yet (rows 5–7 print and check boxes through it).
  Decided on the plan's §2.3 cases from the receipt alone; a returned value equal to a defaulted
  argument reads fixed (main's call on row 3); every quote from a text declared a log is refused
  (main's brief; user ruling 1 names a number). The walk also follows a product's or figure's call
  result (same source and call id), since a call's writes are named on its result receipt only.
- 2026-11-28 — Row 4 review (stateless review): the walk does not follow a parent named
  only by a `$args` reference (F2); a product's log-quote refusal names the call's result receipt (F3); a
  `$args` citation that does not read has no box (F4); a quoted number held whole by a string
  argument reads as given (F5). Design questions C1–C7 were ruled (CLAUDE.md §7, changelog 2026-11-24 → 11-28); residuals in CLAUDE.md §13 "Value boxes residuals".
- 2026-11-28 — Main's calls on the row 4 review: every toolkit call's arguments blob is stored, also
  for a tool that returned no keys (`capture.receipt_call`, F1); a citation of a flagged receipt is
  refused whatever its form, `$args` included (`bindings._reference_problem`: one rule for every flag),
  which keeps the frozen cell's refusal of a failed call's `$args`; an echo of a value that came in by
  `$ref` takes the box and lineage of its source (C1); a quote of the JSON shown for a tool that
  printed nothing is refused, and quote demotion reads only what the caller typed (C2/C5); every
  log quote refused (C3); a write ends the walk (C4); an echo of an argument the call was not given
  is fixed (C6); a folder input is a residual (C7).
- 2026-11-28 — Value boxes row 5 (boxes in citation checks and model text; user rulings §6, main's
  calls D2, D3, F2, F5): a typed number is text — the uncited-number refusal, its hints (`_given_as`,
  `_rounded_from`, `_quotable`, `_Resolved.given`/`arguments`/`_dereferenced`, `ARGS_HINT_EVERY_KIND`)
  and the number sources for the page (`NumberSource`, `number_sources`, `sources=`,
  `BindingResult.numbers`, `scope`/`support`/`exempt_spans`/`itemised`) deleted; the echo refusal
  removed (a returned value equal to an argument reads as a choice, or fixed when defaulted);
  `check_bindings` refuses a quote from a declared log or of the returned values shown as text
  (`boxes.quote_refusal`), accepts `{{h#/$args/…}}` on a listing call (D2), and names each problem's
  line:col (`syntax.Doc.at`); `refs.resolve_one` answers a `$ref` to a listing with "pass the store
  record the listing names" (D3); `render_values` prints each citation in its box
  (`boxed_citation`, `escape_reserved`); grammar version 2: a quote's span may hold ⟦ ⟧ (F5); the
  reserved-delimiter refusal moved to each report class's parse job. `_EXEMPT_RES`, `typed_numbers`,
  `ungrounded_numbers` stay for the CI pipeline's returned-value check and the compaction note.
- 2026-11-28 — Row 5 review (stateless review): `boxed_citation` draws a box only for a
  citation that stands (the same `check_bindings` over it, in the reader's scope), so a brief's misquote
  reads as written (F1); its fallback catches read errors only (n5); `refs.brief_handle_problems` names
  the line:col of the first unknown handle (n3); `ungrounded_numbers` keeps one table-driven test (n4).
- 2026-11-28 — Row 6 review F5 (main's call): `boxed_citation` draws the evidence box only for a value
  whose chain reaches a store object (`boxes.store_end`, as the lineage job requires); one that reaches
  none reads as written.
- 2026-11-28 — Row 10: `inputs.required_returns_problems(tool, spec)`: launch's rule that a declared
  toolkit tool declares `returns` (absent, or `returns_problems` of it); read by the registry.
- 2026-11-28 — Value boxes row 9 (N1): `bindings.typed_numbers` deleted with its one reader, the
  compaction record's note of typed numbers; `_EXEMPT_RES`, `_scanned_numbers` and
  `ungrounded_numbers` stay for the CI pipeline's returned-value check (`sandbox.returns`).
- 2026-11-28 — Value boxes row 12, user ruling 6: `boxes.lineage` / `Lineage` (the walk tells "only
  choices" from unknown; `store_end` reads it); `box_of` boxes a value computed only from chosen inputs
  as a choice ("computed by <tool> from chosen inputs", `CHOSEN_CHAIN`: every argument on the chain a
  typed parameter, a declared default, a `$ref` or the placed output folder; a setting or path as
  written, or any file, keeps it evidence); `bindings.boxed_citation` draws it `⟦choice …⟧`.
- 2026-11-28 — Value boxes row 12, main's call on review F4: a file a call read whose bytes a receipt
  of the run holds is followed like a `$ref` (`boxes._linked_file`): a chosen-only product passed on
  as a file stays a choice; only an untracked file makes a chain unknown.
- 2026-11-30 — Store retire row: `inputs.RetiredRecord` (a `NoSuchRecord`); `record_pins` passes its text (the
  store's: retired by the human on <date>: <reason>) to the model; every other refusal unchanged.
- 2026-11-30 — `ReceiptStore.at(root, *, read_only=False)`: the process's one store over a receipts folder
  (`for_run` calls it); `read_only` when this process holds none returns an unregistered store whose load
  skips a torn last line without cutting it and which mints and stores nothing (`ReceiptStore.read_only`), so
  `python -m auto_research.monitor metrics` over a live run's ledger never cuts a line the run is writing
  (main's condition, CLAUDE.md §13 R2a).
- 2026-11-30 — Run metrics review: a read-only store reads the record's whole lines as they stand
  (`ledger_end`), skips a torn line that ends it and refuses one a whole line follows (damage), as the
  writer refuses it.
- 2026-12-01 — Docs drift fixed: a typed number is text (2026-11-28); `COPY_MIN_DIGITS` gates only quote copies and bare-number quotes.
- 2026-12-01 — Step 6a row S: a brief is an analyst's `tool_request` or a tool brief (`refs.unviewable_handles` docstring).
- 2026-12-01 — Row 6a D (docs): a unit's claims, an executing unit's calls and REPL, where the body named a
  graph role and a worker.
- 2026-12-02 — `boxes.provenance(lookup, handle) -> list[Step]` (`Step`, `Source`, `object_key`): every
  receipt a result rests on, most recent first, over the edges `lineage` walks (never stopping at the first
  store object), then the store objects reached; read by `view_receipt`'s "Full provenance" (user ruling
  2026-12-02).

# `auto_research.report` — rendering and publishing the reviewer's report

## Purpose
Turns the reviewer's filed `ReviewerReport` into the run's durable artifacts: a LaTeX document
compiled to PDF (the human handle) and, when configured, a JSONL machine handle — and makes each
published file a receipt, so the report is an artifact like any other (human 2026-09-24).

## Architecture
The reviewer writes plain text with receipt bindings and never writes LaTeX; this module is the
only author of LaTeX (human 2026-09-24). That split is what lets the quote check run on the very
text the model wrote.
- `render.py` — `render_report` prints each run of prose from its parsed tree (`provenance.syntax`:
  `_inline` renders each citation, `syntax.print_text` escapes every other character with LaTeX's
  one fixed map; the page's `_render_range` is the same printer with HTML escaping), and writes `report.tex` for **lualatex** (DejaVu
  Serif plus luaotfload fallbacks, so χ², ± and ≲ typeset as written). Every value and quote the
  prose cites is typeset in the box `provenance.boxes.box_of` decides from its receipt, one
  `xcolor` box led by its letter (E, C, F, P): a value framed in the box's colour on a tint of it
  (`\arEvidence`, `\arChoice`, `\arFixed`, `\arPaper`), a quote as coloured text that breaks
  across lines (`\arEvidenceQuote` …); a table or figure shown from its receipt carries its box on
  its reference (`receipt_box`); a legend under the title; a number written outside a
  citation is text, and written text is escaped, so it can draw no box. Figures are copied into
  `figures/<sha12><ext>` after re-hashing against their receipt ([D4]+[D5]); a tool-computed table
  is typeset from its receipt's stored bytes; references come from the cited paper/web receipts'
  titles and ids ([C4]); a provenance appendix lists every cited handle. A value attributed to a
  paper (`{{lib:p4 "value" Table 2}}` — papers are cited, never text-checked, human 2026-09-24) is
  typeset with its reference, and every such value is listed in a "Values to verify against the
  PDFs" appendix (`report_attributions`). `compile_report` runs
  lualatex twice and separates missing glyphs (the model's to fix) from errors (the renderer's).
  Both run **inside the reviewer's `turn_end`** (`agents/reviewer_tools.ReviewerRender`), so the
  final report is validated at the role's edge rather than composed after it.
- `html.py` — with `html` in `report_formats`, `render_html` writes one self-contained
  `report.html` (also inside the reviewer's `turn_end`). Every value and quote the prose cites is a
  button in its box (`provenance.boxes.box_of`: `class="num box box-<box>"`, `data-box`, an
  `aria-label` naming the box; evidence green, choice blue, fixed grey, paper amber, each also with
  its own border style and its letter E, C, F, P drawn by CSS `::before`), opening (tap, or hover with a mouse) a popover that says what the box
  means and why (an evidence value's chain to the store object it reaches, a choice's chooser and
  reason, a fixed value's default and commit, a paper value's place), then a button to the chain
  behind its receipt; a legend under the title. A table or figure shown from a toolkit receipt
  carries its box on its reference button (`class="cite box box-evidence"`, a popover with the
  store object its chain reaches). A whole-receipt cite is an unboxed `cite`
  button; a citation `box_of` gives no box is drawn unboxed with the reason; a number written
  outside a citation is text (ruling 2026-11-28). The chain is a two-column
  z-chain, data | tool: each step's inputs (an in-run file named by the step that made it, an
  store object version, a raw file with its hash) → the tool as `<toolkit root>/<package>.<fn>`
  with its commit, the arguments it was sent (rebuilt from the run ledger,
  `provenance.calls.ledger_calls`, and proven by the receipt's hash) and a "copy reproduce code"
  button → its outputs, `◄─(environment)`. Replay is the reader's (user ruling 2026-10-16): the
  runtime re-runs nothing. Model, tool and receipt text reach the page only through
  `html.escape`, so no written text can draw a box; the page loads nothing external and carries one
  script of its own. Paragraph line breaks are kept; a quote's locator is shown only for a paper
  attribution (as in the .tex). Tables go through `render.check_table`, the check the `.tex` uses (now also refusing a
  quote split across cells). The copy-reproduce code names the call's working folder and says that
  output arguments point into the run's folders and that a tool needing an earlier call's session
  needs that call first. Enforcement: a quote of a text the tool declares a log (`Boxed.refusal`, a
  guard: the citation checks refuse it first; the `.tex` refuses it too), and a quote spanning two
  table cells, are model-fixable problems
  (nothing is written; nor while another format has one); the written page is parsed back by
  `check_page` and removed when refused — a popover target that does not exist, a duplicate id, a
  source outside the report folder, a link scheme other than http(s), a forbidden tag, an inline
  handler or style, other than one script, copy-block arguments that do not parse back, or a box
  other than a button naming one of the four boxes with its class and `data-box` agreeing. A renderer fault (refused page, exception) is recorded,
  never the model's, and never stops the other format.
- `figures.py` — `stage_figure_receipts`.
- `publish.py` — after the reviewer's final report is accepted, with no model: mints `rev:dN`
  receipts for `report.tex`/`report.pdf`/`report.html`/`report.jsonl` whose parents are the receipts the report
  cites (so a failed/synthetic flag propagates to the report), and writes the JSONL
  (`ResearchReport`: the filed report + the receipt closure) when `jsonl` is configured.
- `writers.py` — `write_report_jsonl` and the TeX log reader `_errors_with_context`.

The graph's `compose_report` node calls `publish_report`; the `.tex`/PDF already exist by then.

## Interfaces / Contracts
- `render_report(report, lookup, report_dir, *, run_id, own_source="rev") -> RenderResult` —
  writes `report_dir/report.tex` only when no model-fixable problem stands; `RenderResult(tex_path,
  problems, cited, references, figures)`. Problems (sentences for `turn_end`): a figure handle that is
  missing, not a figure, or whose bytes no longer match; a table filling both forms or neither; a
  table receipt that does not parse as delimited text; a built table with a ragged row; a quote of
  a text the tool declares a log (`Boxed.refusal`).
- `compile_report(report_dir, *, compiler="lualatex", run=subprocess.run, timeout_s=120) ->
  CompileResult(pdf_path, glyph_problems, errors)` — a missing compiler is an error, never a pass.
- `stage_figure_receipts(handles, lookup, report_dir) -> (list[(Receipt, relpath)], problems)` —
  sha-named copies, verified first, deduplicated by handle.
- `parse_delimited(text) -> list[list[str]] | None` — CSV/TSV/`;`/Markdown pipe rows; `#` lines
  dropped; `None` unless header + ≥1 row, ≥2 columns, every row as wide as the header.
- `latex_escape(text) -> str` — the ten LaTeX specials; Unicode passes through.
- `report_attributions(report, lookup, *, own_source) -> list[Attribution]` — every value the report
  attributes to a paper, in reading order, each once (over `provenance.paper_attributions`).
- `publish_report(report, *, store, run_id, request_question, report_dir, formats, tex_path=None,
  pdf_path=None, own_source="rev") -> PublishResult(research_report, jsonl_path, artifacts)` —
  `artifacts` maps format → minted handle.
- `cited_handles(report, *, own_source) -> list[str]` — prose bindings, figures, table receipts, in
  reading order. `receipt_closure(store, handles) -> list[Receipt]` — cited first, then ancestors.
- `write_report_jsonl(report, path) -> Path` — one JSONL line.
- `check_table(table, number, lookup) -> (rows, note, problems)` (`render.py`) — the one table check
  both formats use (one form filled, a receipt that is evidence and a toolkit result or file:
  `provenance.store.is_evidence` and `toolkit_contract.is_toolkit_receipt`, so never a listing, a
  read, the shell, a paper, a commit or the request, named by `not_evidence_name`; never a text the
  tool declares a log, `$stdout` or `$products` role `log`, as ruling 1 refuses its numbers one at a
  time; a receipt that parses as a table, rows as wide as the columns; `note` = the receipt's F26 drift note).
- `render_html(report, lookup, report_dir, *, run_id, ledger, own_source="rev", write=True) ->
  HtmlResult(html_path, problems, errors, chains)` — `ledger` the run's `monitor.jsonl` (absent:
  the chain shows no arguments). `check_page(path) -> list[str]`; `reproduce_code(receipt, call, lookup=None) -> (code,
  args_json)` (a `$ref` argument is resolved in the code from the parent's stored bytes; the
  toolkit runs at the receipt's stamped commit — the checkout when its HEAD is that commit, else
  that commit extracted with `git archive` into a temp folder; a call whose ledger names no module
  and function — every toolkit call runs in a unit's REPL, which records both — gets one comment line
  saying it has no reproduce code; every argument the runtime placed in the
  call's own folder, an output or a figure path, points at a fresh `tempfile.mkdtemp` folder with
  its file name kept, so a rerun leaves the run's products as they are); `HTML_NAME` (`report.html`).
- A value reference `{{h#/pointer}}` renders at `provenance.bindings.display_value` (`2.48e7` as
  2.48×10⁷ in HTML, `$2.48\times10^{7}$` in TeX), in its box; in HTML it opens a value-first
  popover (its box in words and why, the full value, the field, the result's chain one click
  further); a quote's popover says its box and why, then where it is quoted from (a paper value:
  its locator). In TeX a value given to a call (`{{h#/$args/x}}`) and a paper value are their
  box, then the cite (`\arChoice{0.990}~[h]`, `\arPaper{1.10 ± 0.08}~[1]`). A chain step shows its arguments as
  `key = value` (a `$ref` argument as the value it carried and its source), inputs by name, and
  hashes, commit and environment fingerprint in a collapsed **verify** section.
- `publish_report(..., html_path=None)` mints `report.html` as a `rev:` receipt like the others.

## Dependencies
- External: stdlib (`re`, `csv`, `shutil`, `subprocess`, `pathlib`, `urllib.parse`, `html`,
  `html.parser`, `ast`, `hashlib`); lualatex with
  fontspec and the DejaVu/FreeSerif fonts.
- Internal: `auto_research.provenance` (incl. `provenance.calls` for the ledger rebuild),
  `auto_research.schemas.{review,report,artifacts}`, `auto_research.env` (`env_lock_dir`, read for an
  environment's name).
- Used by: `auto_research.agents.reviewer_tools` (render, compile), `auto_research.graph.builder`
  (`compose_report` → `publish_report`).

## Dictionary-level reference
- The functions above — see Interfaces. `RenderResult`, `CompileResult`, `PublishResult` —
  dataclasses as named there.
- `receipt_box(lookup, receipt) -> Boxed | None` (`render.py`) — the box of a table or figure shown
  from its receipt: evidence with its chain's store object for a toolkit receipt that is evidence and
  unflagged, a choice when its chain reaches none and every call on it took only chosen inputs
  (`provenance.boxes.lineage`, user ruling 6), else `None` (a figure parsed from a paper). `BOX_LETTER` — E, C, F, P.
- `BOX_MEANING` (`render.py`) — each `provenance.boxes.Box` in the words both views print (the
  popovers, both legends). `BOX_LATEX` — each box's `xcolor` name and macro and its colour (the
  page's light values: evidence `0A7D33`, choice `0B57D0`, fixed `6B6B70`, paper `9A5400`).
- The page's colour tokens (`html._CSS`): `--box-<box>` and `--box-<box>-bg` on `:root`, redefined
  for dark mode under `@media (prefers-color-scheme: dark)` guarded by
  `:root:not([data-theme="light"])` and again under `:root[data-theme="dark"]`; border styles
  solid / dashed / dotted / double (evidence, choice, fixed, paper). Paper's light colour is
  `#9a5400` (the plan's `#b06000` is 4.2:1 on its tint, under WCAG AA); every pair ≥ 4.6:1.
- `MAIN_FONT` (`DejaVu Serif`), `FALLBACK_FONTS`, `LATEX_COMPILER` (`lualatex`), `TEX_NAME`
  (`report.tex`), `MAX_TABLE_ROWS` (60; further rows are counted in a note naming the receipt),
  `JSONL_NAME` (`report.jsonl`).

## Changelog
Compacted 2026-10-19 (every entry); detail in git history.

- 2026-06-03 -> 2026-08-10 — pdflatex report: references, figure staging, JSONL/LaTeX writers, compile
  loop, `\href` paper links, [D1] `_sanitize_href_display`, `_errors_with_context`, [D6] preamble.
- 2026-09-09 — F5e: `compose_latex_report` → `ReviewerAgent.author_latex_report` (superseded 09-24).
- 2026-09-24 — Reviewer as a unit (5c): `render.py` (`render_report`, `compile_report`, `parse_delimited`,
  `latex_escape`), `figures.stage_figure_receipts`, `publish.py`; lualatex (ruling); closes [D4], [D5],
  [C4]. Deleted `references.py`, `stage_figures`, `stage_papers`, `write_report_latex`,
  `_sanitize_href_display`, `validate_latex_figures`, `validate_report_links`, `compile_latex`,
  `report_retry_cap`. Ruling: paper values attributed (`paper_attributions`).
- 2026-10-06 — [F26] receipted files read through `provenance.store.read_receipted`.
- 2026-10-17 — Provenance replay step 3 (+ two review rounds): `html.py`, `report.html` with per-number
  popovers, `publish_report(html_path=)`, `check_page`, `check_table` (both formats), `_unbalanced`.
  User ruling: a table receipt must be evidence. Figures embedded as `data:image/…;base64`, SVG linked.
- 2026-10-26 — `reproduce_code(lookup=)`: arguments passed by `$ref` stay references in the JSON and
  a `_ref` resolver in the notebook lines reads each from the run's receipt store, so the rerun
  receives the values the call did (driven by `tests/test_refs.py`).
- 2026-10-26 — Review round 1: the chain's data column shows each result a step took by `$ref`
  (`_ref_html`, "passed by $ref, step n"); the reproduce resolver reads the returned-value blob
  and asserts its sha256 before use.
- 2026-10-26 — Review round 2: `check_page` reads the two reproduce shapes as exact alternatives, and a
  call with references must use the `_ref(...)` shape.
- 2026-10-27 — Value references render at their display value with a value-first popover (HTML)
  and typeset in TeX; chain steps show arguments as values and fold hashes into **verify**; the
  reproduce code runs the toolkit at the result's commit and imports an in-process call through
  its manifest (run faraday-refs-20261026: 218 of 249 blocks ran the live checkout; the lead's
  `data_catalog` block raised `NameError`). `_unbalanced` reads value references.
- 2026-10-27 — Stateless review (confirmed, fixed): the reproduce code evicts the toolkit package from
  `sys.modules` (a second block ran the first block's commit), extracts the commit when the checkout
  is dirty, names git's reason when a commit cannot be read, and falls back for a Python without
  extraction filters; only a float value is typeset as ×10ⁿ (`source1` read as `sourc×10¹`); a
  nested `$ref` argument shows its value; one `_Resolved` per page.
- 2026-11-03 — Chosen values on the page (plan `tmp_plan_handles_only.md`, build item 6): a value
  reference `{{h#/$args/<name>}}` renders the argument a call was given, and its popover says who
  chose it and why (`refs.argument_source`, following a `$args` chain to the reason at its end);
  `_arguments_html` shows a typed parameter as its value and its reason; `reproduce_code` hands
  the tool what it received (typed parameters unwrapped, `$args` references inlined, a file
  reference as its path, hash-checked; a `$args` value that could not be read when the page was
  made raises in the notebook). Stateless review (6 findings): fixed — the popover names the
  reference at the pointer and follows `$args` chains, the notebook fails loudly, a large returned
  value no longer bars citing the arguments, tests for each new path
  (`tests/test_report_chosen_values.py`; each of four mutations fails a test). Accepted:
  `check_page`'s reproduce-block check compares `data-args` with the literal it was built from,
  so it guards escaping only.
- 2026-11-03 — One citing syntax: `{{handle}}` renders as `[handle]` did (the binding is the same);
  table-cell and page refusals name the `{{ }}` forms. The page's "scoped" number rendering is
  now a backstop the check never reaches (every number is bound before rendering).
- 2026-11-03 — A whole-receipt citation in a table cell reads as one binding (`_unbalanced` strips
  `CITE_RE`); a table citing a flagged receipt is refused (`check_table`); the page refuses any
  number the check left unbound instead of rendering it "scoped" (the `_held` popover and the
  `scoped` class are gone).
- 2026-11-04 — `reproduce_code` points placed outputs and figure paths (`call.context`
  `output_args`, `figure_args`) at a fresh folder (plan item B2).
- 2026-11-04 — Review of B2: the reproduce code's warning names only the other output-like arguments.
- 2026-11-04 — H2: an `obsdb` input reads `observation <mission> <obsid>` under either layout (`observations.obsid_mission`), so HEASARC's tree names the mission, not the prefix folder.
- 2026-11-09 — Phase 3 step 0a W2: a toolkit result is told by `toolkit_contract.is_toolkit_producer` (the declared toolkit name), not a `research_toolkit.` prefix: `render.check_table`, the HTML tool name and environment label, and `reproduce_code`, whose package is the producer's second segment (B4).
- 2026-11-10 — Phase 3 step 0b S9 follow-up (main ruling 4): `reproduce_code`'s in-process branch (import through the package's `TOOL_MANIFEST`) is deleted with the lead's in-process catalog read, its only source; a call with no recorded module and function gets a comment saying so. Test: `tests/test_report_html.py::test_a_call_whose_ledger_names_no_module_gets_no_reproduce_code` (replaces the in-process pin).
- 2026-11-10 — Step 0b S5 (harness env): `compile_report` runs the LaTeX compiler without the store admin secrets (`store.config.without_admin_secrets`), since it typesets model-written text.
- 2026-11-22 — Phase 3 step 2 (S2): the HTML tool name marks a toolkit tool by the toolkit its receipt
  recorded (`Receipt.toolkit`), so a page rendered under another contract keeps the mark; an
  unrecorded (older) receipt by `is_toolkit_producer` as before.
- 2026-11-22 — Phase 3 step 2 (S2 review): `render.check_table` asks `toolkit_contract.is_toolkit_receipt` (toolkit result at a recorded commit), so the table rule and the evidence rule's toolkit half are one predicate; a commit-less (pre-step-2) receipt backs no table.
- 2026-11-23 — Row RC0 (ruling 4): a `{{h#/$args/<name>}}` value, any argument kind, renders labelled as
  given to call h: in the LaTeX the value, then "(given to call [ref])" (`render._value_latex`); on the
  page its popover opens "Given to call [h]: argument …" and says it describes the call and no result
  rests on it (`html._value_pop`).
- 2026-11-28 — Report-text parser (value boxes row 0): `render._inline`, `render._unbalanced` and
  `html._Prose.segments`/`_render_range` read the parsed tree (`provenance.syntax.parse`), each view
  printing through `syntax.print_text` with its own escape; the citation regexes and the NUL slot
  markers are gone. Output byte-identical on the suites' reports.
- 2026-11-28 — Value boxes row 7 (`tmp_value_boxes.md` §2.5, rulings §5–§7): every value and quote
  printed in its box (`provenance.boxes.box_of`) in both views — HTML `class="num box box-<box>"`
  with `data-box`, `aria-label`, a popover naming the box and why, a legend, colour tokens for
  light and both dark selectors, a border style per box; LaTeX one `xcolor` macro per box and a
  legend; a whole cite unboxed; a number outside a citation is text (the page's uncited-number
  refusal, `check_page`'s loose-number scan and `render_html`'s `numbers` are gone; `check_page`
  refuses a box the renderer never draws); a quote of a declared log refused in both views;
  `check_table` asks `is_evidence` and `is_toolkit_receipt` (main's call on row 3's residual 1).
  `agents/reviewer_tools.ReviewerRender.__call__` takes `(report, lookup)` (no scope or numbers).
  Stateless review (`tmp_review_value_boxes_7.md`): fixed — a table cited by a declared log refused
  (F1), the legend names the prose only (F3), the box meanings cover the request, commit records and
  an unverified paper value (F4), the skipped compile cell holds boxes in the title, a heading, a
  table caption and cell (F5), reference chips and unboxed values drawn neutral so no reference
  reads as a choice box (D3 b).
- 2026-11-28 — Main's calls on review 7: a quote typeset as coloured text after its box letter,
  never framed, so it breaks at any length (F2); every box carries its letter in both views, E, C,
  F, P (D1); a table or figure shown from its receipt carries its box like a value (`receipt_box`;
  its lineage is row 6's) (D2).
- 2026-11-28 — Value boxes row 12, user ruling 6: `BOX_MEANING[CHOICE]` reads "not from data: a value
  someone chose (…), or one a tool computed only from choices" (both legends, the popovers); a value,
  table or figure computed only from chosen inputs is drawn in the choice box, its popover saying
  "computed by <tool> from chosen inputs" (`receipt_box`: "written/drawn by <tool> from chosen
  inputs").

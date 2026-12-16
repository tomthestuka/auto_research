---
paths:
  - "src/auto_research/guard/**"
  - "src/auto_research/agents/**"
  - "src/auto_research/schemas/**"
  - "config/orchestration.yaml*"
  - "src/auto_research/report/**"
  - "src/auto_research/provenance/**"
---
<!-- CLAUDE.md sections moved here 2026-12-16; loaded by Claude Code when an agent touches a file above -->

### 9.8 Reports and validators

- Every report type carries `status` (default `failed`); its fields are **claims** (grounded; default for text) or
  **briefs** (exempt, ground nothing downstream: `tool_request`; a task `brief` is the spawn's or `rebrief`'s); no
  route fields remain (6a row S). Brief classes: `brief` (spawn, `rebrief`, the root's seat brief), `tool_request`
  (offered only to a unit holding no `author_tools`, delivered to the parent with the report), `tool_brief`, `job`,
  `answer`; every brief reaches its receiver through the spawn registry (one transport). `write_report`, `edit_report` and `turn_end` are generated from the type.
- **A report is the document on an edge** (ruling 2026-11-04): a turn holds one result report and one brief per
  outgoing edge; `write_report`/`edit_report` take a target (`report`, default the result); each type is judged by its class's jobs;
  `turn_end` validates every report, then locks them all. A live brief locks at its consumption milestone and at
  `turn_end`; every consumer records the version read. **Built for every brief (rows BR, 6a N, S):** one type per kind of edge (`brief`, `tool_request`, the tool
  briefs `spec<n>`, a job's brief) and one write/lock/version path for every unit; a tool brief is named by its
  commit, no other brief is evidence. A brief may be withdrawn by an empty write before `turn_end`; its handles must be
  receipts of the run (view is global). One transport: a spawn's or a `rebrief`'s brief is judged at the call and minted
  as the child's input; a `tool_request` reaches the parent's inbox with the child's report (kind `brief`, delivered once
  across a resume); every consumer records the version it read.
- **Validation is a CI-style pipeline** (row RC0, rulings 2026-11-23; `guard/jobs.py`, `agents/report_jobs.py`): each
  report class (the result kinds, the brief kinds with `tool_brief` for a link, `job`, `answer`, the co-lead's
  `verdict`) runs the jobs `orchestration.yaml` `report_jobs` lists, in order parse → resolve → evidence → route →
  render, frozen for the run (§9.4); each class has required jobs and a job on a class it was not written for is
  refused at launch. A report's parse problem stops its later jobs; render runs only when every other job of the turn
  is clean; a refusal lists problems under `<report> · <job>:` and returns to the loop as an `is_error`. Resolve:
  handles are receipts of the run ("not a receipt of this run"; "not a receipt you can cite" is evidence's); a brief's
  `validation_data` and a job's `start_from` records exist in the store; a link's `depends_on {"tool"}` names a tool
  committed to the target toolkit. Evidence: the producer rule unchanged. Route: role rules; an approval needs
  `checks_adequate: true` (ruling 2).
- **Row VB** (rulings 2026-11-28): **parse** (`report_written`; the co-lead's `verdict_written`), required on every
  class, refuses a written ⟦ or ⟧ outside a quote's span in every text field; every citation problem names its
  line:col. **The lineage job** (`citations_lineage`, group evidence, after `citations_evidence`), required on every
  result class and `answer`: every citation in the evidence box, and every figure and receipt table the report shows
  from a toolkit receipt, needs a chain reaching a store object (`boxes.store_end`: breadth first over the run's whole
  store, view being global, ending at a call that read a pinned store object or wrote one, anything in the store being
  science data; following parents, in-run input bytes and a product's or figure's call result, never a parent named
  only through a `$args` reference; receipts only, no catalog query); one reaching none is refused where it is written,
  with what to cite instead. A run launched before the job is refused at resume by its recorded `report_jobs` (no
  ledger-format bump). Boxes stay inside briefs, drawn for their readers; a tool brief's `returns` line may state each
  value's role (`ToolReturn.role`: measured, echo, constant), not compared with the manifest.
- **Typed blocks** (rulings 1, 2026-11-23, and F9a, 2026-11-24): a brief's typed blocks (`validation_data`,
  `proposed_checks`, `arguments`, `returns`, `depends_on`, a job's `start_from`) hold one JSON object per line,
  validated by the block's model at every write and edit; `arguments` and `returns` are required on every tool brief,
  `[]` for none; a refused line names its block, line, field and an example.

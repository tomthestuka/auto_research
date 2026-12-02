# `prompts/` — runtime system prompts

## Purpose
Holds the **only** text that runtime LLM agents see as their system prompt. One
file per agent role.

Per [§3](../CLAUDE.md#3-coding-agent-contract-read-this-every-session) and
[§4](../CLAUDE.md#4-claudemd-and-docsmd-are-build-time-only) of the project
`CLAUDE.md`: **`CLAUDE.md` and any `DOCS.md` must never enter a runtime LLM's
context.** Build-time governance lives in `CLAUDE.md` / `DOCS.md`; runtime
governance lives here.

## Architecture
Plain Markdown files, one per role. A unit's prompt file is named by its definition
(`config/units/<name>.yaml`, `prompt`; Phase 3 step 1 C3) and loaded at construction
(`Unit._default_prompt` → `agents.prompts.load_prompt`, `conventions.md` first); the co-lead, the
status monitor and the coder load their role's file by role name. The contents are the system
prompt of every provider call. Task-specific information is
injected via the Pydantic schemas in `auto_research.schemas` — not by editing the
prompt at runtime.

Prompt loading is centralized in `auto_research.agents.prompts`, which rejects
runtime prompt text that names build-time governance files.

## Interfaces / Contracts
Runtime prompt files:
- `conventions.md` — what every unit follows, loaded before the role's own file for the
  reviewer, librarian and analyst (`agents.prompts.UNIT_ROLES`): the report and `turn_end`
  as the one exit, receipts and handles (the same string for everyone; `view_receipt` opens any; a
  toolkit reply's `[roles: …]` line), what can be cited versus where to look, a result of the
  analysis resting on evidence boxes and a peer's finding resting on plain numbers or only on
  choice, fixed or paper boxes treated as unsupported until its evidence is shown, writing a number
  (value boxes: a typed number is text; a cited value is shown in the box the runtime draws,
  `⟦evidence …⟧`, `⟦choice …⟧`, `⟦fixed …⟧`, `⟦paper …⟧`, the forms `provenance.bindings.render_values`
  prints, pinned by `tests/test_prompts.py`; the writer writes the citation: a value reference
  `{{h#/key}}`, a value a call was given `{{h#/$args/<name>}}`, a quote of a text the tool marks
  measured, the request quoted, a paper attribution, a derived number from a tool), derivations in sympy inside toolkit tools carrying their conventions, writing prose (a
  scientist's paper register; terms coined during the run are described in plain words), working
  with the data store (tools are the one way in; a record `{store, bucket, key, version_id}` names a
  store file; reads pinned to a version; products written once under recipe-built names, reused for
  a repeated recipe; a refused write is read and reconsidered; a peer's claim is waited for; the
  catalog's runtime-kept current product is the default and a cited record stays fixed; flags pass
  to results; scratch stays in the call's folder), how the team talks (row RC5: `message` for talk,
  direction only; `ask` for a quick job, a `question`/`wanted`/`start_from` brief whose filed answer's
  receipts become citable; `spawn` for a formal task with its own report; a brief for a hand-off on
  the route; the report and `turn_end`, whose problems are listed under the check that found them;
  which to choose; a job open or a child working across the turn's end; an asked unit out of turns
  for the round; answering a job with an answer report), and honest outcomes. Each role file then
  holds its job and the scope it owns.
- `reviewer.md` — the root holding the human edge (step 6a row S): scopes each request (science case,
  distinguishing observables, staged plan with feasibility checks, every named resource confirmed),
  hands each step to its child units inside its turn (`rebrief(child, brief)`; `spawn` a unit it lacks,
  in a span kept only for a unit holding `spawn`; `wait_for_reply` for their reports), follows up
  results that open a sharper in-scope question, files its report to the human (published and sent by
  the router) ending with a Next steps section, and reads the human's reply as a nudge (direction, not
  evidence) in its next turn. Consults the librarian before each decision for the community's
  approach (`ask` for a bounded question whose answer it cites, `message` for a clarification, a brief
  for a researched answer).
- `librarian_io.md` — the librarian as a deep research agent: plan the research questions
  (prior measurements, methods and pitfalls, standard practice, tool usage), search (short keyword
  queries; the `web` source for documentation, code, data-product notes and discussions), read
  papers and pages in full, follow the citation trail, and file a `LiteratureReport` whose findings
  cite what was read by handle. A web page supports a finding stated in words; a value is
  attributed to the paper that published it. Observation and data work belongs to the analysts.
  Examples are domain-neutral.
- `analyst.md` — the one analyst (step 6a row S), its spans rendered for what the unit's definition
  holds (`agents.prompts.render_channel`; terms `spawn`, `execution`, `author_tools`): its job (an
  executing analyst runs the toolkit's tools; a coordinating one, holding `spawn`, cuts its brief into
  tasks, spawns analysts to run them on the data, weighs their reports and re-briefs where the evidence
  is thin: "## Coordinating analysts"), what the team owns, its tools, how it works (investigate, then
  report: the analysis-is-tool-driven / authors-no-code policy, `bash`/`python -c` read-only inspection),
  weighing what it is told, adjudicating on evidence, writing its report (`summary`, `findings`,
  `uncertainty`, `status`, figures placed as `[self:k]` or `[<child>:k]`), requesting or fixing a tool (a
  `tool_request` brief to its parent without `author_tools`; with them, the coding pipeline's guidance,
  `coding_pipeline.md`), and honest failure handling (`message` to `human` where offered, status
  `failed`, never fabricate). It merges the former `analyst_worker.md` and `analyst_lead.md`.
- `analyst_colead.md` — the Phase-2 provider-decorrelated **co-lead code reviewer** (loaded
  by the `review` hook for the structured `ToolReviewVerdict`): code-review-only scope (never
  the science finding, never a merge), what the CI pipeline ran (its jobs by name; the change's
  `live` tests it lists under `live_tests_not_run`, judged by the co-lead), brief-match +
  check-adequacy judgment, the
  independent no-fabrication second pass, subtle-bug hunting, and read-only worktree/web
  investigation, and the three output classes (a science artifact stored as a store product is a
  reject; only the function a manifest entry names stores, library code writes locally and calls no
  other manifest tool; a changed writer bumps its `algorithm_version`; synthetic data is a product
  the tests seed). On approval it also drafts `commit_summary` — the one-line commit subject
  `merge_flow.approve_edit` uses for the working-branch commit (step 6), with `checks_adequate`
  true (an approval rests on adequate tests), and reads `links_this_builds_on` (each earlier link
  with its state) as a fact. Sectioned (what you are given, the bar, what to check, your verdict,
  reconsidering after a rebuttal). The role name `analyst_colead` mirrors `config/models.yaml`.
- `status_monitor.md` — the light role that answers the HITL `/status` command over the run's own
  event log (loaded by `hitl/commands.py::make_status_answer`). A **reporter, not a participant**:
  it describes what the ledger shows, grounds every number in an event it read, and says when the
  log is silent rather than guessing. It filters by event prefix (`analyst.`, `spawn.`, `route.`) and by
  a unit's instance name (`actor`, a spawned unit's being the name its parent gave it).
- `coder.md` — the Phase-2 tool author's system prompt (loaded by `merge_flow` and passed
  to the Claude Agent SDK; the toolkit's checkout and its template package are named in the
  seeded context, `merge_flow._build_structure_context`, so the prompt names neither): the three
  output classes and how the `minting` job checks each (an artifact
  under an `output` argument with its `shape`, returned under `products`/`figures`; a store product
  stored once per recipe through the toolkit's store helper by the manifest tool that declares
  `writes` + `algorithm_version`, its record returned, tested on the CI pipeline's throwaway store with
  inputs staged through the `seed` fixture; scratch), the `record` argument kind and `reads`, the
  manifest's `returns` (each returned value's role, `$stdout`/`$products`, `"navigation"`; value boxes
  row 8) and what the minting job checks of it,
  the real package layout (`lib/` + `skills/` + wrapped-asset subdirs
  + `tests/` + `README.md`), the two-halves split and design-for-extension principle, the
  **build-the-general-capability principle** (parameterize the variable axis with sensible
  defaults — a concrete value the brief names becomes an argument default — so the tool serves
  the class of question, not the one-off), a **slow-tool call-timeout** note (declare
  `call_timeout_s` in the package `tool_config.yaml` so the sandbox doesn't SIGTERM a legitimately
  long tool at ~300s), the
  README↔`TOOL_MANIFEST` audience split, the store helper as a library the coder calls and leaves
  unchanged,
  no-fabrication rules, the web → `message` to `lead` (the coder's address for its holder) →
  `message` to `human` escalation ladder, the

  committed-tests requirement, the test classes (fast, `slow`, `data("<name>")` on a data set the
  pipeline binds, `live` listed for the co-lead; every test of the change runs and passes), and the
  CI pipeline's jobs (`sandbox.gate.JOBS`). The role name `coder` mirrors `config/models.yaml`.

- `session_compactor.md` — not a role's system prompt: the instruction appended to a unit's own
  live conversation when the runtime compacts it (`agents.compaction.fork_call`, B5b/B5c): record
  the conversation through the structured sections (`CompactionSections`: done, open, current
  work, next steps, the trajectory, receipts still needed, paper digests), while the runtime writes
  the rest of the record itself; values only as `{{handle#/pointer}}` citations; the
  no-fabrication ban.

Each file is the complete system prompt for that role: identity, responsibilities,
output expectations, and scope/escalation rules. **Prompts do not enumerate tools
or tool arguments** — the available tools, their argument schemas, and their
descriptions are supplied to the model through tool loading (native function
calling, `ToolkitRegistry.tool_definitions()` + manifest descriptions), not the
prompt. The agent layer loads each prompt verbatim — do not embed templating
logic here.

## Dependencies
- Read by: `auto_research.agents.prompts` (`load_prompt`, `UNIT_ROLES`), for the units through
  their definitions (`units.definitions.UNIT_PROMPTS`); `agents.compaction` (the fork's
  instruction); `sandbox.merge_flow` (`coder.md`).
- Read at: agent construction; `session_compactor.md` at each compaction.

## Dictionary-level reference
- `reviewer.md` — system prompt for the reviewer role.
- `librarian_io.md` — system prompt for the librarian (research loop → `turn_end`).
- `analyst.md` — system prompt for the one analyst role (spans for `spawn`, `execution`, `author_tools`).
- `coding_pipeline.md` — how a unit granted the coding pipeline plans, briefs and drives it
  (choosing between its own chain and a `tool_request` to its coordinator, planning the chain,
  writing the brief, owning the verification checks, settling the design, driving the coder, and the
  chain's mechanics: `author_chain`, briefs as reports, the coder's texts, `wait_for_reply`); read
  after the role's file by every unit whose grant names `author_tools` (`load_prompt(...,
  pipeline=True)`, rows K4, K6).
- `analyst_colead.md` — system prompt for the Phase-2 provider-decorrelated co-lead reviewer.
- `coder.md` — system prompt for the Phase-2 tool author (Claude Agent SDK).
- `status_monitor.md` — system prompt for the `/status` reporter over the monitor ledger.
- `conventions.md` — what every unit follows, loaded before each unit role's own file.
- `runtime_claude-agent-sdk.md`, `runtime_openai-codex.md` — an agent runtime's tool-name note: the
  runtime's own tools for the basic tool names the prompts use, and how the team's tools are named
  there; loaded after `conventions.md` for a unit whose member names that runtime (ruling (b),
  2026-11-22; `agents.prompts.load_prompt(runtime=)`). Every runtime in `units.runtime.RUNTIMES` has
  one (pinned by `tests/test_unit_runtime_claude.py`).
- `session_compactor.md` — the compaction fork's instruction (a prompt, not a model role).

## Changelog
Compacted 2026-11-21 (D1) and 2026-11-30 (by period); detail in git history.
- 2026-05-26 -> 2026-09-25 — the prompt set (reviewer, librarian, worker, lead, `coder`,
  `analyst_colead`, `status_monitor`); §9.6 failure classification; the librarian's research loop
  with paper values attributed; a receipt for every number; `coder.md`'s return contract [G15]; the
  reviewer's `assign_to` [R1/R2]; the quick channel [E12]. Superseded rulings: worker arithmetic
  via `python -c` (2026-09-24, by R7); a typed copy answered with its reference (2026-10-26, by the
  copy refusal's removal on 2026-11-03).
- 2026-10-07 -> 2026-10-27 — the co-lead flags production-threatening issues only (user, after the
  B5 live cell); the reviewer consults the librarian before deciding; every number in digits (user
  ruling 2026-10-17); the report form and the report as one text document (A1, A7); evidence-gated
  debate and receipt references; `conventions.md` loaded first for every unit role (2026-10-27).
- 2026-11-03 -> 2026-11-05 — a `$ref` names the caller's own results; the one citing syntax; the
  manuscript register and evidence as assumption-to-check in `conventions.md` (user instructions);
  honest-failure wording for the reviewer (A4b, A4c); briefs as reports (C3); the three output
  classes (B4; rulings: Q1 as the checkable science-artifact rule); the human's texts reach a
  summariser as a placeholder (C4b); the regression job in `coder.md`. The synthetic-ObsID ruling S1
  and the obs-db fixture texts (H1, H2) retired with step 0b.
- 2026-11-09 -> 2026-11-10 — Phase 3 steps 0a/0b: the prompts name no toolkit, package or data source
  (W6, decisions D2/D10–D12/D18/D26: the domain is the toolkit's README); "Working with the data store"
  (S10).
- 2026-11-19 -> 2026-11-20 — Phase 3 step 1: `session_compactor.md` rewritten as THE compaction
  instruction, read by each unit's own model as a fork (B5b), then describing the record code writes
  (B5c, user rulings 2026-11-20); `compactor.md` deleted with the `compactor` / `session_compactor`
  model roles (user ruling 2026-11-21); `session_compactor.md` stays, the fork's instruction.
- 2026-11-22 — Phase 3 step 3, the runtime notes (ruling (b)): `runtime_claude-agent-sdk.md` and
  `runtime_openai-codex.md` (the Codex note drafted by row AC from row AO's mapping, for AO to
  correct); tagged per tool, `- [<our tool name>] text` lines (`read_file`, `list_dir`,
  `mcp_builtin_list_dir`, `mcp_builtin_bash_exec`, `web_search`, `web_fetch`, `use_env`; `any`: when
  any is kept) kept only for a unit holding that tool (`agents.prompts.render_note`,
  `units.runtimes.note_tools`), untagged lines always; the Claude note's `[read_paper]` line (its own
  paragraph): the paper's PDF in the unit's `/tmp`, read with `Read`, cited by its handle (LV2 item 1).
- 2026-11-23 — Row BR (briefs on edges, CLAUDE.md §9.8): the worker's `tool_request`, the lead's
  `what_to_probe` and the reviewer's `follow_up` are briefs of their own (`write_report` with `report`
  set to the brief's id), in `analyst_worker.md`, `analyst_lead.md` (tool requests arrive as
  `tool_requests` with their versions), `reviewer.md`; `librarian_io.md` names `follow_up_version`;
  `conventions.md`: a child's briefs arrive with its report, direction to act on.
- 2026-11-24 — Row RC5 (user ruling: units are prompted on every channel): `conventions.md`'s "The
  team channel" becomes "How the team talks" (`message`, `ask` with its job brief and the answer's
  citable receipts, `spawn`, a brief on the route, the report and `turn_end` naming each problem
  under its check; which to use; an asked unit out of turns; answering a job); a value a call was
  given (`{{h#/$args/<name>}}`, any argument) states what the call worked on, the result is a value a
  tool returned (ruling 4, 2026-11-23); the worker's `tool_request` and the lead's spec name their
  typed blocks (`arguments`, `returns` with `[]` for none, `depends_on`, `validation_data`,
  `proposed_checks`); the reviewer, lead and worker `ask` for what they will cite; the co-lead writes
  `checks_adequate` true on approval, reads `links_this_builds_on`, and is sectioned (it passed 12,000
  characters).
- 2026-11-24 — Review RC5 fixes: `conventions.md` sends a missing derivation to the analysts' tool
  request (a member without a toolkit names it in the work it hands them, or records it as open),
  says `view_receipt` shows a given value's reason, names each member a unit of the run, and offers a
  brief only where the report tools list one; `analyst_lead.md`: a tool request's records when it has
  them, and an answer's receipts among what it may cite; `coder.md`: the brief's `arguments`/`returns`
  are the interface, and a link marked `not committed` is built as briefed with the lead told.
- 2026-11-28 — Value boxes row 8: `coder.md` teaches `returns` on every manifest entry (each returned
  key's role as a JSON pointer pattern: measured, echo with `of`, constant; `$stdout` and `$products`
  measured or log; `"navigation"` for a listing), constants that shape a result as declared defaults,
  return rule 6 (what the minting job checks of the roles) and the regression job's root-level checks;
  tests call each tool on two inputs that differ.
- 2026-11-28 — Value boxes row 9: `conventions.md` "Evidence" and "Writing a number" rewritten for
  the rules as built (a typed number is text; a cited value is shown in its box, drawn only by the
  runtime from a citation it resolved; a result rests on evidence boxes; a peer's finding resting on
  plain numbers or only on choice, fixed or paper boxes is asked for its evidence and treated as
  unsupported until it is shown; the `[roles: …]` line; a log is cited through the tool's returned
  values); "How the team talks" says values are cited. `analyst_worker.md`, `analyst_lead.md`,
  `reviewer.md`, `librarian_io.md` drop the old number rule (every number its own citation, the
  brief "exempt from grounding", `edit_report` placing numbers) and carry the evidence-box rule;
  `session_compactor.md` says a typed number is plain text (the record no longer notes them).
  Kept to its earlier length (the drivers' worker turn sits about 900 tokens under the cold-cache
  floor, `compaction_cold_min_tokens`, so a longer `conventions.md` makes the turn-boundary
  compaction fork in scripted tests).
- 2026-11-28 — Value boxes row 12, user ruling 6: `conventions.md`'s choice line reads "not from data: what
  a call was given, a value computed only from choices, or the request's words" (about four tokens
  longer).
- 2026-11-28 — Phase 3 step 6 row K3: `coder.md` and `analyst_colead.md` name the toolkit's own CI jobs
  (`toolkit.<name>`, declared in its `ci.yaml`, run after `regression` and in `run_ci`); the regression
  job no longer runs the checks outside the packages, the toolkit's jobs do.
- 2026-11-28 — Phase 3 step 6 row K4: `coding_pipeline.md` (new) holds the authoring guidance moved word for word out of `analyst_lead.md` (its four chain paragraphs and the sections Planning the chain … Driving the coder); a unit granted the coding pipeline reads it after its role's file (`load_prompt(..., pipeline=True)`), so the lead's whole prompt keeps its text (same paragraphs, same length), reordered.
- 2026-11-29 — Phase 3 step 6 row K5: `coding_pipeline.md` says every link whose `depends_on` links have ended opens at once, each with its own coder in its own tree, a link needing an earlier link's code names it in `depends_on`, and a session is named by its address as `coder` while several are open (the sequential "back-to-back" wording retired); the `author_chain` tool description and the `depends_on` field description say the same; `message` holds an optional `coder` argument for a holder's coder.
- 2026-11-29 — Phase 3 step 6 row K6 (main's ruling B2): `coding_pipeline.md` opens with the holder's choice (ruling 9): a small tool through its own `author_chain`, one in the team's wider plan through a `tool_request` to its coordinator.
- 2026-11-30 — Main's ruling C3 (topology experiment): a prompt describes only the channel tools its unit
  holds. The text about `spawn` sits in spans `<?<condition> <text>?>` (`agents.prompts.render_channel`):
  `conventions.md` "How the team talks" (the `spawn` bullet; the choosing paragraph and the line on handing out a
  separable sub-question, one variant each with and without `spawn`). `ask` and `message` every unit holds (user
  ruling 2026-11-30), so their text stays. With `spawn` held, each prompt reads as before, byte for byte.
- 2026-11-30 — Row 6a N (main's approval): `conventions.md`'s `spawn` bullet says to name the child (the name is its
  address and its receipts' source) and that `rebrief` hands a child its next brief once its report, or its failure,
  is in your inbox, which it works on from what it did before.
- 2026-12-01 — Step 6a row S: `analyst.md` replaces `analyst_worker.md` and `analyst_lead.md` (spans on `spawn`, `execution`, `author_tools`; a coordination section for a unit holding `spawn`); `reviewer.md` hands work to its children inside its turn (no `assign_to`), its `spawn` sentence in a span; `conventions.md` names `rebrief` and the one brief; `coder.md` and `analyst_colead.md` name the holder "the unit that briefed you" (main's ruling: any unit may hold the pipeline).
- 2026-12-01 — Step 6a row X (main's ruling a): `conventions.md`'s rebrief guidance moved out of the `spawn` span into
  a `rebrief` span of its own ("Your child units: `rebrief`"), read by every unit holding `rebrief`: one whose
  grant lists a definition to spawn, or one with children (a reviewer whose spawn list is empty still re-briefs
  its starting seats).
- 2026-12-01 — Step 6a row X review F5: `reviewer.md`'s two rebrief sentences in `rebrief` spans (a reviewer without
  children or a spawn list reads neither).
- 2026-12-01 — Row 6a D (docs): `UNIT_ROLES` named as `reviewer`, `librarian_io`, `analyst`; the coder's `lead` address explained.
- 2026-12-01 — Row 6a D2: `status_monitor.md` speaks of spawns and turns, the root's `route.*` lines and a unit's instance name (no graph node, no `analyst_lead.` prefix, no "two workers").
- 2026-12-01 — Row 6a D2 review F3: `status_monitor.md`'s prefixes said precisely (`spawn.` the briefs and reports, `unit.spawn` a unit's start, `route.` the line opening each of the root's turns, `reviewer.` the reviewer's).
- 2026-12-01 — Row 6a P: example handles in `conventions.md`, `analyst.md` and `reviewer.md` use `spectral_fit` (the README's), no longer the retired `analyst_worker_0`; `analyst.md`'s "rebrief the analysts whose results it changes" sits in an `author_tools&rebrief` span (a holder without children reads none of it; with both held the text reads as before).
- 2026-12-02 — `session_compactor.md` (row C1, user rulings 2026-12-01): the runtime's part of the record named as
  it now is (the latest texts with members word for word, earlier ones a line naming their receipts; an index
  of calls, one line each, view_receipt opening each with its arguments; the index keeps the calls the
  sections cite by tag); `needed` marks index lines; a result known only by its index line is said so.
- 2026-12-02 — `session_compactor.md` (row C1 rounds 2-3): the texts shown and closed coding links are one line
  each in the record, older calls counted not listed; the sections carry what each report, answer and link
  found and delivered.
- 2026-12-02 — `session_compactor.md`: the closed coding link's section removed (no fork summarises a closed
  link, user ruling 2026-12-02); the open link's section stays.

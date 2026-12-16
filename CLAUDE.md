# CLAUDE.md

**THE source of truth for every coding agent** (Claude Code, Codex, any other harness) working on `auto_research`. Every
`AGENTS.md`-style file is a symlink to it ([§11](#11-file-linking)). Each module's `DOCS.md` is its backup and extended
dictionary ([§5](#5-docsmd-convention-every-modulefolder)); where they disagree, this file states the rule and the
module's `DOCS.md` is corrected.

> This file governs **build-time coding agents**, never the runtime LLM agents the system is made of
> ([§2](#2-the-two-repository-trust-boundary), [§2b](#2b-turn_end-is-the-only-exit--provenance-at-every-role-edge),
> [§4](#4-claudemd-and-docsmd-are-build-time-only)). **Archived specs:** Phase 1 [`CLAUDE_p1.md`](CLAUDE_p1.md); Phase 2
> [`CLAUDE_p2.md`](CLAUDE_p2.md), whose §9 stays the authoritative description of the coding pipeline **as built**
> until Phase 3 moves it into `sandbox/DOCS.md` ("P2 §9.x" below points there).

## 1. Project overview

`auto_research` is an automated research assistant: a team of LLM agents, orchestrated by its own small loop, that takes a
research request, searches the literature, runs analyses and reviews the results.
- **Reviewer** — the root of the default team and the sole I/O: scopes the request, briefs its children (`rebrief` of
  its starting seats, `spawn` of new ones), reviews their results against the literature; its report to the human is
  published and sent, and the human's reply starts its next turn.
- **Librarian** — one research loop that reads papers and pages in full and files a `LiteratureReport`; it **uses**
  tools, never authors them.
- **Analysts** — one `analyst` definition; what a unit does is its brief. The default team's coordinating analyst
  (`analyst_lead`) spawns working analysts, weighs their reports, re-briefs them, and, holding the coding pipeline
  grant, briefs the **coding pipeline**, which authors a new tool through a gated, branch-only flow.

**Phases 1–2 — done:** an end-to-end skeleton, then tool authoring and provenance at every role edge. **Phase 3 —
active: generalize the MTA unit.** Every role is one unit, the **Minimal Trustable Agent**: a toolkit, inputs, a
quick channel, and one report written in its loop that leaves only through `turn_end`'s validator, every cited value
bound to a runtime-minted receipt and shown in the box the runtime draws. Phase 3 makes the unit **one configurable thing** (per unit: toolkit roots; sandbox,
execution backend and environments; whether it may spawn a unit or the coding pipeline); the roles become
**definitions** (today `reviewer`, `librarian_io`, `analyst` and the `overseer`, every run's seat). The MTA is a **membrane around an untrusted agent** (ruling 2026-11-22): a jail bounds its reach, one
door carries every call into our tools (the input validator on the way in, `turn_end`'s validator on the way out), a
driver owns its lifecycle; the agent inside is any runtime (`auto_research`, `claude-agent-sdk`, `openai-codex`).
**An MTA unit is any agent harness plus the MTA membrane, usable under any orchestrator, its mechanisms kept as
decoupled as possible** (ruling 2026-11-22, retiring the 2026-10-06 scope; [§9.1](#91-scope)). [§9](#9-phase-3--generalize-the-mta-unit-the-active-phase) is the
spec; [§12](#12-deferred-beyond-phase-3-do-not-build-now--leave-stubs) is parked and not built now.

**Minimal** means the fewest modules, functions and lines that satisfy the interface: no knobs, layers, retries, caching
or features nobody requested; when in doubt write less and document the extension point. In Phase 3 an option on the
unit exists only when two current roles need different values. Minimal governs **code we author**: for a well-trodden
interface (a provider API, structured output, retry/backoff, a HITL connector) with a latest-stable, clean official or
community wheel, **use the wheel** and its native features; custom code is for the orchestration that is ours.
**Minimal maintenance surface** (user rulings 2026-12-03): this repository's core delta is **provenance and lineage**,
the first principle (receipts, value boxes, the lineage to the trusted store), and the MTA membrane that carries them
into **anyone's orchestration or topology**; a topology is no novelty (anyone builds one with LangGraph): our job is
that people plug our unit into theirs. Everything else is a candidate for a wheel. Whenever work meets something
outside that delta (computer infrastructure, a database or object-store client, error classification and retry,
basic agent orchestration and topology, an agent harness, messaging), first ask whether a wheel already solves it, and read what the wheel exposes before writing code; our code keeps only the policy (e.g. the store:
whether the store answered is botocore's and psycopg's signal, the blame is ours). We do not maintain a database
client.

## 2. The two-repository trust boundary

Two repositories, as a safety mechanism: "the system cannot modify its own code" holds *by construction*.

| Repo | Contents | Who commits | Runtime access |
|---|---|---|---|
| **`auto_research`** | Orchestration: run path and router, units, `prompts/`, schemas, storage, sandbox, report. | **The human only.** | **None**, in any phase. |
| **`research_toolkit`** | Domain tools: uniform `<domain>_utils/` packages ([P2 §9.2](CLAUDE_p2.md#92-toolkit-architecture--the-uniform-module-structure)) and environment definitions. | **The human**, plus the runtime's one commit per tool **on a branch**. | **Read-only** for discovery and calls; the only write path is the gated author → gate → review flow ([P2 §9](CLAUDE_p2.md#9-phase-2--tool-authoring-the-active-phase)). |

- The runtime is **master-blind**: it commits to a working branch and has no concept of, reference to or path to the
  trusted branch; a human reviews and merges out of band ([P2
  §9.9](CLAUDE_p2.md#99-git-discipline--the-runtime-is-master-blind)). Self-modification and un-reviewed toolkit
  changes are impossible by construction.
- Both repositories sit side by side, this `CLAUDE.md` at the workspace root; **Phase 3 adds no package**. Environments
  are defined in the toolkit and changed only by the pipeline; their builds are runtime state under the data dir. The
  human's conda environments and package cache are used read-only; no agent writes them.

## 2b. `turn_end` is the only exit — provenance at every role edge

**Every unit leaves its loop through `turn_end` and nothing else, enforced mechanically**: no fallback composes an
artifact, no heuristic reads a turn as finished, no cap returns an unfiled result. It binds the reviewer, the librarian, every analyst and the overseer, and the co-lead's verdict; the coding pipeline's exits are a gated commit or an honest failure. §2 binds **what code may run**; this
binds **what may be claimed** (written late, and it should have been there from the start). An isolated toolkit with
unvalidated edges gives trustworthy tools and untraceable conclusions; validated edges over a rewritable toolkit give
careful accounting of unreliable work. **Only both together make provenance complete**, and the repository rests on it.

Consequences, each with its measured failure:
- **A role's artifact is written by the role in its loop and submitted by `turn_end`**; composing one, in or after the
  loop, fabricates provenance (worker fallback compose deleted, F5; tool-less fallback removed, Q3 2026-11-21; closed
  for every role 2026-09-24; the co-lead files its verdict as its report through its own `turn_end`, judged by
  the `verdict` class's jobs (RC3, RC0, 2026-11-23), after a composed verdict turned the loop's rejection into an
  approval, polevo-20261105 seq 2765 → 2768).
- **No heuristic decides a finish** (`len(content) > 40` lost a completed 14-quantity reproduction to a 58-character
  turn, 2026-09-15); **exhausting a cap is not an exit**: an unfiled loop fails loudly and records `failed`.
- **An accepted `turn_end` is final for its batch** (2026-09-25): a later call in the same model turn is answered, never
  run (an `edit_report` there replaced a validated report). It locks every report of the turn, result and briefs
  (ruling Q3, 2026-11-04); a locked report refuses edits.
- **The root holds the human edge** (rulings 2026-09-25, 2026-11-30): the run starts there, its children's work returns
  to it, its report goes to the human; no unit routes by turns. The human is an edge endpoint, not a unit; the reply
  returns as a **nudge**, direction that mints no receipt.
- **Every boxed value is bound to a receipt** (2026-09-24; value boxes, rulings 2026-11-28, §7): a number typed in a
  report is text, shown as typed, never checked, and supports no claim; a cited value is shown in a **box** (evidence,
  choice, fixed, paper) that **only the runtime draws**, from the receipt it resolved, the value read from the receipt,
  never from the writer (written box syntax is refused); an **evidence box needs a chain reaching the store** (the
  lineage job, §9.8); a peer's result of the analysis resting on plain numbers, or only on choice, fixed or paper
  boxes, is rejected (user ruling; prompted in `conventions.md` as unsupported until its evidence is shown, no
  mechanical rule).
- **Evidence is what the analysis produced, never what a role read** (ruling 2026-09-25: "citing in a report must be to
  sth it has produced, not just read"): only a toolkit tool's return (with its files and figures), a pipeline
  `commit`, a paper by attribution and the request (cite-only) may be cited (`provenance.store.is_evidence`); only an evidence box supports a result of the analysis. Every
  harness return (`read_file`, searches, web, the shell) and every brief, human file and published report
  records where a role looked. The human gives verdicts and nudges, never materials.

**Every role edge is a validation point:** live adversarial tests drive each role with a model trying to escape (prose
answers, idling on free tools, refusals, malformed calls, claiming completion unfiled, an unknown
handle, a misquoted span) and assert no unfiled artifact, silent exit or ungrounded claim.

## 3. Coding-agent contract (read this every session)

**Start of session:** read this file in full (it is loaded at start; a re-read goes by range) and the `DOCS.md` of every module you will touch (and its parents); state
in one or two sentences what you will change and which `DOCS.md` files you will update. **Hard rules:**
- **Wheel first outside the core delta** (§1, minimal maintenance surface): a plan, a row's API or a review fix
  that hand-builds infrastructure, a client, error classification or retry names the wheel it checked and why that
  wheel falls short; main rejects one that does not.
- **Plan and debate before coding**, to convergence with the human, **except** when the human told or permitted you to
  proceed (a go-ahead, an approved plan, a change waved on). Use a plan mode where offered. Reading and searching to form
  the plan are always allowed.
- **Git: read and write, never destructive** (ruling 2026-11-28, both repos; replacing 2026-11-21's read-only rule):
  `add`, `commit`, creating a branch or worktree and other non-force operations are allowed; never `reset --hard`, a
  force push, deleting a branch or tag, rewriting history, `clean -f`, dropping a stash, or a checkout or restore that
  discards work; the one deletion allowed is a merged row's worktree and branch, removed by its coordinator at the merge with
  `git worktree remove` and `git branch -d` (no force; user ruling 2026-12-16). Stage explicit paths (never a secret); push only when the human asks; summarise what changed in
  which files. (The runtime's git workflow, P2 §9.9, is application code.)
- **Keep every `DOCS.md` synced** in the same session, with a changelog entry (out-of-sync docs are a bug), and
  **`README.md`** whenever a change touches what it describes; a change is not complete until the README reflects it
  (a precise edit). The README is for users (rulings 2026-11-28, 2026-11-30): what the system does and how to install,
  configure and run it, what works today and what is not yet available, in user terms; never dev material (test
  tiers and conventions, step numbers, row codes, rulings, plan files, a roadmap, how agents work on the code: those
  live here and in the module `DOCS.md`).
  **No model identifiers in code** ([§6](#6-config-driven-model-registry)); **no secrets committed** (`.env` +
  `.env.example`); **minimal code**.
- **Never leak governance files into runtime:** this repository's `CLAUDE.md` and `DOCS.md` files never enter a runtime
  model's context; prompts come only from `prompts/` (§4). A toolkit's own `CLAUDE.md`/`AGENTS.md` is its contract,
  readable by every unit that works on or uses it (ruling 2026-11-18).
- **Positive actions only** in runtime prompts and in what a model reads (tool and field descriptions): state what to do;
  turn each prohibition into its action. Sanctioned prohibitions: this rule, and the **no-fabrication ban** ("never
  fabricate data/results/citations", the banned vocabulary), kept explicit because it is safety-critical.
- **Consult the human before fixing the unexpected** (a failure, tooling oddity, ambiguous runtime behaviour, suspected
  dependency issue): collect the minimal facts and ask before any fix, workaround or architectural change.
- **A stateless adversarial review after every module change:** a fresh agent with no memory of the session attacks the
  code (weaknesses; shortcuts: a check that cannot fail, a fallback hiding a failure, a test double standing in for the
  thing under test; tradeoffs). Fix every confirmed finding in scope and re-run the tests; the human sees what was
  fixed, what was rejected and why, and the findings needing a ruling, each ruled before the next module begins.
- **Every test drives the module API:** production logic through its own entry points and wiring; fake only what lies
  outside the code under test (a provider's network, a clock); build every role, handle or provider through the
  functions the run path calls. A test sends a control action (`/stop`, `/steer`, `/status`, a resume) through the
  production command (2026-11-21: a hand-cancelled "stop" drifted from production unnoticed); the oracle uses
  `Run.command()` (`tests/invariants/drivers.py`, through `dispatch_command`). **Tests depend on production code
  only** (user ruling 2026-11-30): a file under `tests/` imports only the standard library, installed distributions,
  `auto_research`, `ui`, `tests`, `benchmarks` and toolkit packages, and never changes `sys.path` (quick guard
  `tests/test_suite_imports.py`; code that imports a module a test wrote runs in a fresh interpreter,
  `tests/fresh_interpreter.py`); dev tools live in `scripts/` (`scripts/DOCS.md`), untested by the suite.
- **Test doubles and isolation** (rulings 2026-12-01): a double another test file imports, or a live cell uses, lives
  in `tests/doubles.py`, naming the class it stands in for (`stands_in_for`) and the methods it adds (`test_api`);
  `tests/test_doubles.py` keeps the list closed (shared non-doubles on `HELPERS`, a live cell's data classes on
  `LIVE_CLASSES`) and checks each double's methods against the real class and every fake tool's manifest through
  production's checks; a double whose real class runs here and whose state the code under test reads back has a
  contract test against both (`tests/test_doubles_contract.py`); a live cell fakes only what lies outside the code
  under test (the coder's SDK client: `tests.doubles.fake_coder`). A test's record has one writer per name
  (`tests/record.py`); process state changes only through `monkeypatch` (`tests/conftest.py` fails a test that
  leaves `os.environ` or a per-run table changed); nothing loads `.env` at import.
- **Every test is classified and each tier runs at its point** (ruling 2026-11-21, [§10](#10-tech-stack--conventions)):
  quick (unmarked), full (`slow`) or live (`live`) when it lands; quick while building, the full suite plus
  `tests/invariants` when a module is complete (before its review and report), live cells at a step's end.

**Phase 3 additions:**
- **Generalize, don't extend:** move role-specific code behind the unit and its definition; add no capability a
  current role does not use; a new option needs two current callers wanting different values.
- **Behaviour parity is the acceptance test:** each step lands with the deterministic suite green, the invariant tests
  unchanged, and one live cell per role whose wiring moved. The oracle is `pytest tests/invariants`; a step rewrites only
  `tests/invariants/drivers.py` (and `test_drivers.py`); a strict xfail naming that step must pass and loses its marker.
- **Claim before editing shared code** (born of the environments stream, which shares the sandbox and execution code):
  parallel agents claim symbols on their module plan's board (below), edit only what they own, and keep the
  environments stream's settled decisions ([§9.6](#96-execution-sandbox-and-environments-per-unit)).

**Coding subagents** (rulings 2026-11-09 → 11-30). The coordinating session (**main**) holds the plan, its build-status
table and every ruling; a coding subagent builds one row of it. Main's brief names the row, its owned regions, exit
criterion, scratch folder and the documents to read; this part holds what every brief would repeat.
- **A coordinator per module, tests first** (user ruling 2026-12-03): main hands each module (a plan's set of rows) to a
  coordinator. Before any row's coding starts, the coordinator defines each row's API (entry points, signatures, the
  ledger lines and records it writes) and writes the rows' tests against it, each marked `xfail(strict=True)` naming its
  row; then it spawns one `dev-conventions:coder` per row (rows sharing code go to one coder in sequence; rows run at
  once share no owned region); main spawns no coder itself (user ruling 2026-12-16). The markers come off when the
  module's coding is done.
  The coordinator merges the rows onto its module branch and reports to main, which merges and rules. The coordinator
  keeps its module plan current (build status, board, log, rulings) at each row's start, merge and ruling, writing the
  main checkout's file directly (user ruling 2026-12-04); main keeps the master plan.
  Rules learned from the first module (user ruling 2026-12-03, `logs/dev/reviews/store_liveness_test_team.md`):
  - **Signals and size before tests:** a row's API names the wheel's or server's signal each decision reads (an
    exception class, a status, a ping, a lock), and the coordinator sends main each row's behaviours, states and
    settings, one line each; tests are written once main has ruled the size. A test pins our decision on that signal,
    never the wheel's own behaviour.
  - **Tests that can fail:** the coordinator mutation-checks its tests before the rows start (each strict xfail fails on
    today's code for the reason its name gives, or its docstring calls it a guard); a test for a reported defect
    reproduces it first; a test of a timeout or a retry budget asserts the elapsed time's upper bound.
  - **Commit hygiene:** the markers come off in a commit that changes nothing else, the suite passing there; a row that
    changes its API updates the API document and the coordinator's tests in the same commit, naming the finding; a
    row's reply names each test it added after its code.
  - **One scaffold:** a test needing a harness another test built reuses its helper (`tests/` helpers, on `HELPERS`).
  - **A report-only agent** returns its report's text in its reply: a gitignored file in an unchanged worktree is
    removed with it.
- **Worktree:** work in the git worktree you were started in and commit on its branch; main merges. The editable install
  points at the main checkout, so run every test with `PYTHONPATH=<worktree>/src`. `config/orchestration.yaml` is machine-local and
  untracked (user 2026-12-05): `.worktreeinclude` copies the main checkout's into every worktree Claude Code makes
  (copy it by hand into one you make yourself); an agent's worktree branches from its spawner's HEAD
  (`worktree.baseRef: "head"` in the checkout's untracked `.claude/settings.json`; Claude Code's default is
  `origin/main`, which here lags local `main`); a row adding a setting
  adds it to `orchestration.yaml.example` and sends main the line for the main checkout's copy.
- **Plan files** (user ruling 2026-12-03; gitignored, in the main checkout's root): one **master plan** per session,
  `tmp_plan_master_<name>.md` (the session's goals, its modules and their status, main's rulings, and the machine's
  one "Suite running" line); one **module plan** per module, `tmp_plan_module_<name>.md` (the module's rows, each row's
  API and tests, the build status table, its rulings, and at the bottom its **board**: claims by symbol and an
  append-only log). No other root `tmp_*` file but the two handoffs and living research (`tmp_landscape_*`); a closed
  module's plan moves to `logs/dev/archive/tmp_<date>/`.
- **The board:** claim your regions by symbol in your module plan's board before editing, edit only what you claim,
  release at the end. A board you cannot write is main's to update: send main the line.
- **Toolkit:** edit `research_toolkit` only where your row names it, on its authoring branch; the toolkit never imports
  `auto_research`.
- **Secrets:** check that a secret file exists, never open it; name a variable, never print its value.
- **Tests:** mutation-check every new test (break the code it guards, see it fail, restore). The tier commands are in
  §10. One full suite or oracle runs at a time on this machine: take the board's "Suite running" line first, and run
  targeted and quick tests at `-n 2` while several agents build. A failure in a region you do not own is reported, never
  fixed; the known failures are in §13.
- **Docs:** update your modules' `DOCS.md` (interfaces and a changelog line at the bottom). CLAUDE.md and README are
  main's: send main the wording.
- **Config files:** one terse line per comment; the reason goes in `DOCS.md`.
- **Schemas:** one concept, one field (never a look-alike pair such as `first_link` + `additional_links`); a rule the
  schema cannot express (at least one item) lives in our validator, never in a cardinality keyword; guidance lives in
  `Field(description=...)`; a declared tool stays declared, gated by an `is_error`.
- **Provider rules** come from each touched provider's documentation, cited beside the code, and are confirmed by a live
  round trip; an error message names a symptom, never the rule.
- **Inherited explanations** (a note, docstring, changelog, memory, a reviewer's claim) are hypotheses: re-derive one from
  the code, config or ledger before repeating or acting on it.
- **A property the system claims and lacks is a bug:** fix its root cause and verify end to end; keep the claim's wording.
- **The review** (the clause above; user ruling 2026-12-16: the coordinator owns it) is one `dev-conventions:reviewer`
  the coordinator spawns on the merged module diff (two for a very large diff, split by area), given the diff range,
  the module plan's rows and rulings, the threat model and where to attack first; `model: opus` when the diff touches
  the trust boundary (`provenance`, `guard`, `units`, `store`, `sandbox`), else its Sonnet default. The coordinator
  triages every finding and files the review as `logs/dev/reviews/<module>.md` in the main checkout (a review is a dev
  log, never a root `tmp_*` file; user 2026-12-02). A coder spawns no reviewer.
  - Threat model: honest LLM agents and coders under deadline pressure, not attackers; the bounding structure is the
    jail, read-only `.git`, the decorrelated co-lead and the human merge; security is set aside.
  - Fix every confirmed finding that can change a result (a wrong or lost record, a wrong verdict, lost human words, a
    silent exit, a check or test that cannot fail, a hang), then re-run the tests.
  - Record a hostile-actor or implausible-fault finding as a one-line residual with its justification.
- **Templates and gates** (user rulings 2026-12-16; plugin `dev-conventions`, `/home/tomth/AR/dev-conventions`,
  enabled for this project): agents are spawned from its templates, `coordinator` (Opus), `coder` (Sonnet, effort
  high, its own worktree, compacting at 400k), `reviewer` (read-only, without CLAUDE.md), `reader` (Haiku, one ledger
  or log slice), `researcher` (Sonnet); a brief to a template that skips CLAUDE.md restates the rules it needs. A coder
  finishes only with its tree committed and `scripts/agent_gate` passing (the quick tier of every test file changed
  since main, a strict xfail that passes counted as passing); a whole-file read over 2,000 lines and destructive git
  are refused, and a Bash output over 300 lines reaches the model as its head and tail.
- **Main rules design:** send main each behavioural, design or tradeoff finding (one line and your recommendation) and
  wait for the ruling. A design question the rulings leave open, or a permission denial: stop and report it.
- **Reply** in at most 12 lines: what was built; test counts (quick, full, oracle) with each failure named; mutation
  checks; findings awaiting a ruling (a coordinator: the review's fixed, rejected with the reason, and awaiting a
  ruling); branch and commits; files changed.

## 4. `CLAUDE.md` and `DOCS.md` are build-time only

No runtime model sees `CLAUDE.md` or a `DOCS.md`. Runtime agents are configured only from `prompts/` (one file per
role), task data and schemas; the urge to give a model "context about the project" means the information belongs in
its prompt or task schema. The tool author's structure context comes from toolkit source, `prompts/coder.md` and
config ([P2 §9.3](CLAUDE_p2.md#93-actors-and-the-propose--author--review-flow)).
- **`prompts/conventions.md`** holds what every unit needs (how `turn_end`, receipts, citation and the channel work; the
  manuscript register; run-coined terms said plainly), loaded before each unit role's prompt (2026-10-27,
  `agents.prompts.UNIT_ROLES`); the role file holds its job and scope. Every analyst weighs every incoming text as
  a claim to check against receipts; briefs (a spawn's or a `rebrief`'s task brief, a `tool_request`, a job) name results by handle (2026-10-26).
- **The domain is the toolkit's** (ruling 2026-11-09): prompts name no archive, mission or package; they point to the
  toolkit's root and package `README.md`s, read like any file (a recorded read, never evidence).
- **`prompts/runtime_<package>.md`** is an agent runtime's tool-name note (claude-agent-sdk, openai-codex), loaded
  after `conventions.md` for a unit on that runtime; a test requires one per registered runtime.
- **`prompts/session_compactor.md`** is the compaction fork's instruction ([§9.12](#912-context-and-compaction)), read by
  each unit's own model; it is no role's system prompt (`compactor.md` no longer exists).

## 5. `DOCS.md` convention (every module/folder)

**CLAUDE.md is the source of truth; each module's `DOCS.md` is its backup and extended dictionary** (ruling
2026-11-21): rules, rulings, current state and loose ends live here; a `DOCS.md` carries its module's full interface,
dictionary and residual detail, and agrees with this file. Sections, in order: **Purpose**; **Architecture** (design,
why, fit); **Interfaces / Contracts** (signatures, schemas in and out, invariants); **Dependencies** (imports and
dependants); **Dictionary-level reference** (every public symbol); **Changelog**, last, dated entries **appended at the
very bottom**, never inserted before existing ones (this file's too). A `DOCS.md` reflects the **current** code,
updated in the same session. A grown changelog is compacted by period: one line per period of work, every ruling kept
as one line (the 2026-11-21 practice); git holds the detail.

## 6. Config-driven model registry

All model selection lives in `config/models.yaml`: **role → members**, each a provider, model id and parameters; a role
runs its first member unless one is named. No model id appears in source; a thin provider abstraction backs any role
with any provider (no routing framework).
- **Required roles** (`models/registry.py` `REQUIRED_ROLES`): `reviewer`, `analyst`, `librarian_io`, `coder`,
  `analyst_colead`, `status_monitor`, `overseer` (every run's seat, called at the first spawn; its template loads with every definition).
  **Compaction has no model role:** its fork runs on each unit's own model (§9.12). **No member is named in code**
  (2026-12-01): a seat names its member in its topology (`config/topology.yaml`), a spawn names one or takes its role's
  first.
- **What a model takes is configuration** (ruling 2026-11-04): `config/model_capabilities.yaml`,
  `provider → model → {images, documents}`, from each vendor's model page (citations in `config/DOCS.md`); adapters keep
  only vendor-wide wire behaviour and documented limits. Launch refuses a member without an entry; preflight's last
  check before the human channel's (`member_media`) sends every chat member one tiny image and one tiny PDF. No member carries a capability flag.
- **Providers:** OpenAI, Anthropic, Google, DeepSeek, Z.AI, Alibaba (the last three over the Responses dialect);
  reaching a vendor is not eligibility (the table and a live probe are). **Figures reach the roles sent them**
  (the reviewer and every analyst: a tool's figures in its own turn, a child's placed figures with its delivered report); no member is refused for the media it takes (main's ruling, 6a row M): the sanitiser withholds an image from a text-only member with a note; the co-lead receives no image by construction, the
  librarian needs documents, the status monitor neither; an author is a harness subprocess, never a `ModelHandle`.
  Since `view_receipt` opens any receipt, any role may be handed any medium (ruling 2026-11-04); the sanitiser (§9.3.9)
  makes that safe.
- **DeepSeek's only configured model is `deepseek-flash`** (V4.1-Flash-1017; user, 2026-12-02): it takes images; it
  takes no inline document (DeepSeek parses a document only as a Files API `file_id`, which this adapter does not
  use), so documents go as the local parse. `deepseek-v4-pro` is no configured model (launch refuses a member naming
  it). Qwen Max follows its documented input.
- **Authoring and review:** every configured seat has passed its live tests and counts as reliable until the human
  says otherwise (ruling 2026-11-21, superseding "only Claude and GPT"); **author and co-lead are
  different vendors** (the rule reads the author's actual vendor; [P2
  §9.3](CLAUDE_p2.md#93-actors-and-the-propose--author--review-flow)). The `coder` member
  names a model **and** an SDK runtime; a member's `harness:` names its agent runtime by package, `auto_research` (our
  harness, the default of a member naming none), `claude-agent-sdk` or `openai-codex` (2026-11-22); a unit member's
  (provider, runtime) pairing is checked at launch as the coder's is (a documented endpoint needs `base_url`, its key
  variable set); legal pairings are a table (`sandbox/coder/harness.py`). Architectural choices stay with the holder.
- **Defaults today** (config): reviewer `claude-fable-5` (+ `gpt-5.6-sol`); `analyst` members `claude-sonnet-5` (a
  spawned analyst's default), `gpt-5.6-terra`, `claude-opus-5` (the configured coordinator, `analyst/claude_opus_5`);
  `librarian_io` `claude-sonnet-5`, coder `deepseek-flash` under `openai-codex`, co-lead
  `gpt-5.6-sol`, status monitor `gpt-5.6-luna` (no output cap: Anthropic's required `max_tokens` is the adapter's constant
  `anthropic.MAX_TOKENS` = 128000, the documented maximum (platform.claude.com models overview; preflight
  `anthropic_max_output` refuses a member on our own harness whose model allows less), never a member parameter; a member naming `stream`, `max_tokens` or
  `max_output_tokens` is refused at load), overseer `claude-opus-5` (every run; no seat edits, `--seats overseer=` switches it in a test session; no vendor decorrelation: the key is
  context isolation, user 2026-11-30); embeddings deferred (§12).
- **Logins on official harnesses** (user 2026-12-05, module auth_cap): a model on its own vendor's official harness
  (Anthropic on claude-agent-sdk, OpenAI on openai-codex) signs in with the operator's subscription first
  (`CLAUDE_CODE_OAUTH_TOKEN`; Codex `auth.json` under `<runtime_dir>/logins/openai-codex`, a copy per session written
  back), then the primary and fallback keys; any other pairing keeps keys only; a refused login fails over at the
  door, recorded `auth.failover`, the turn going on (a refusal no key can relieve is a run incident); `session.open`,
  `coder.session_start` and `cost.call` name `credential` and `billed`, `run.metrics` the subscription's share. A
  response cut at the output limit, or stopped as a refusal, runs none of its unfinished or refused calls.
- **Phase 3:** a unit's model is its definition's `model` role; a new definition adds a role entry. The decorrelation
  rule is checked for every unit granted the pipeline (§9.7).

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
  `undeclared_write`, `unverified`, `synthetic`) are stamped on its product and derived through recipe ancestry in any
  later run; only `ar_human` clears one.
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
  each box in its colour with a letter (E, C, F, P) and a border style, its popover saying why, a legend under the
  title; LaTeX one `xcolor` macro per box with its letter; a table or figure shown from its receipt carries its box.
- **Normalisation** on both sides of a comparison, never on what is rendered: NFC never NFKC; U+2212 reads `-`;
  paper/web text without whitespace except between digits, math-italic letters as plain (`𝜎` as `σ`); a needle never
  inside a longer number or after a sign it lacks (`0.51` ≠ `-0.51`, `10.51`); `2-8` is a range, `+/-` an error bar; a
  failed quote is answered with the receipt holding it or the closest passage, never with text that lost its sign.
- **Phase 3:** a tool of a toolkit **declared in the run's contract, at a recorded commit,** grounds (built step 2;
  run-wide, since a unit calls only its own toolkits and citing is already scoped); the receipt records its toolkit
  (`Receipt.toolkit`); the producer stamp carries the environment fingerprint (built, step 4).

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
fixed chrome (top bar, the dock holding the thread with the human, a pinned "Needs you" card holding the one answer
box, a ⌘K palette; only `/status`, `/stop`, `/steer` typed there are commands), a unit in a panel floating over the
map (Activity, Brief, Details, its own steer box), the map fitted beside it.

## 9. Phase 3 — generalize the MTA unit (the active phase)

### 9.1 Scope

**An MTA unit = any agent harness (steps 1, 2) + the MTA membrane (step 3)** (user ruling 2026-11-22, retiring the
2026-10-06 "decided against" list): the unit is usable under any orchestrator, ours or another (a LangGraph graph of
someone else's), and its mechanisms (harness, driver, door, channel, spawn registry, orchestration) are kept as
decoupled as possible: each owns its state and its replay, sharing only the instance id. One unit, configured per
instance; the roles as definitions; a new role costs a definition, not a class.

**Positioning** (investigation 2026-09-27 → 10-06, `tmp_landscape_071526.md` §7b): every primitive is anticipated
(receipts and exit gating: ECT, NabaOS, data-to-paper; taint: CaMeL, FIDES, TaintDroid; scoped citation: object
capabilities, Agent Zero Memory; every-edge validation: EnviSmart, Pydantic AI). What survives: the **composition**, the
**producer-class evidence rule** (what a unit read is navigation; only what a registered tool produced grounds a value)
and **self-laundering** as a named failure class. Describe the system in those terms, never as "the first" of anything.

**Runtimes (ruling 2026-11-22):** the unit runs
on `auto_research` (our harness), `claude-agent-sdk` or `openai-codex`, named by package, chosen per model member. The two callers (§3): an executing analyst,
the librarian and the reviewer run on both SDKs in the live blue and red cells (a holder stays on `auto_research` until K10), through a harness selector.
**Tool mapping:** a runtime's established basic tools (read, web, shell; no edit tool on either SDK, ruling 2026-11-22) are used as they are, their calls logged
into `monitor.jsonl` like the coder's (reads, minting nothing); we provide only what is ours (report tools, `turn_end`,
the channel, `view_receipt`, toolkit tools, papers and literature, the catalog, the REPL's environment tools, the coding
pipeline).

### 9.2 The unit — a membrane around an untrusted agent

The agent (a loop and its model, any runtime) is untrusted like the model alone; every rule sits outside it, on one of
four walls (ruling 2026-11-22). Its hooks may speed a rule up; none enforces one.

```
                      ┌───────────────────── MTA (outside the agent) ─────────────────────┐
 task, human/peer     │ DRIVER (lifecycle)                                                 │
 texts ───────────────┼─► start · send · steer · stop                                      │
                      │    stopped without an accepted turn_end → "file your report"       │
                      │    over budget → grace → stop → recorded failure                   │
                      │    a crash → the unit's recorded failure, parent told              │
                      │    context: our compaction (§9.12) → fork → reseed                 │
                      │  ┌────────────── bwrap jail (reach) ─────────────────┐            │
                      │  │ AGENT = loop + model                               │────────────┼─► model API
                      │  │ (auto_research | claude-agent-sdk | openai-codex)  │            │
                      │  │ basic tools: read, web, shell → logs                │            │
                      │  └──────────────────────┬─────────────────────────────┘            │
                      │                         │ the door (MCP; a direct call in-process)  │
                      │ TOOL SERVER (the guard)  ▼                                          │
                      │  IN:  input validator → toolkit tool (jailed) → receipt minted     │
                      │       channel: message · view_receipt · wait_for_reply · list_peers │
                      │  OUT: write/edit_report → turn_end validator → reports locked;      │
                      │       nothing runs after an accepted turn_end                       │
                      └─────────────────────────┼───────────────────────────────────────────┘
                                                ▼
                filed report + receipt closure: the only output (the agent's final text is discarded),
                                        or an honest failure (recorded)
```

| Wall | Mechanism | Holds |
|---|---|---|
| reach | bwrap, one jail per unit, one launcher | files, processes, network (§9.6) |
| the door | our validators in the tool handler | inputs validated, receipts minted, citation, report lock |
| credentials | each unit's own store keys; its model key inside its jail | a unit acts only as itself |
| the driver | lifecycle outside the agent | one exit, caps, faults, texts delivered, context |

- **The definition** (`config/units/<name>.yaml`, §9.4) configures all four walls: source, model (whose member names the
  runtime), prompt (replacing the runtime's own system prompt), report (judged by its class's jobs, §9.8), tool sets, execution, toolkits,
  coding pipeline, caps, spawn grants (step 5).
- **`auto_research` goes through the same door:** the guard leaves the harness's hooks and sits behind the door, so one
  oracle (`tests/invariants`) judges every runtime by its output; the harness stays guard-free (§8).
- **As built (step 3, 2026-11-22):** every unit's calls pass its door (`guard/server.py`; our loop through `DoorHook`,
  writing its own lines); a driver per unit (`units/runtime.py`: `LoopDriver` for `auto_research`, `SessionDriver` for a
  registered SDK runtime, one session per fresh turn, kept only when filed) owns the lifecycle, with the shared end
  records in `harness/loop.py` `TurnRun` and the SDK turn in `harness/driven.py` (interrupt at acceptance; a request after
  it recorded as `after_accept` only; a steer no request read handed back, a pointer only within its own session; a
  result answering a request last held until the caps check ran, so no request follows a spent window).
- **SDK runtimes (rows AC, AO; `units/runtimes/`):** each SDK process runs jailed over the unit's reach with the
  pass-list environment, an executing unit's in its default environment (ruling 2026-11-22), our prompt replacing the
  SDK's (`conventions.md`, the runtime's tool-name note `prompts/runtime_<package>.md` rendered for the tools the unit
  holds, then the role's file); its compaction off or deferred (§9.12).
  - **claude-agent-sdk:** the door as its in-process MCP server; calls held at PreToolUse until the driver read their
    request and denied once the turn is ending; a stop with a door call in flight ends at its PostToolUse
    (`continue: false`), so the CLI records the result (an interrupt records it as rejected; measured); native results
    go to the driver from PostToolUse; its tools Read, Grep, Glob, WebSearch, WebFetch, Bash, its shell commands run
    through a prefix that unsets the model key (`CLAUDE_CODE_SHELL_PREFIX`; the CLI's scrub switch needs socat and turns
    `bypassPermissions` off). A paper `read_paper` opens is handed to the CLI as the PDF itself, copied into the unit's
    `/tmp` (the receipt and quote checks unchanged), counted toward media pressure as the CLI sends it; the reader's
    buffer is twice the member's request limit; paged reads (rendered page images) count toward media pressure; a session that dies books its streamed requests.
  - The door omits only the tools of the unit's basic tool sets (`read_file`, `web`, the execution tools),
    so the librarian keeps its literature `web_fetch`; the runtime note is rendered for the tools the unit holds.
  - **openai-codex** (0.171): the app-server with the door as Streamable-HTTP MCP behind a gate that runs each call
    under the model's call id once the driver read its request; parallel calls are on (Codex 0.148+), so a request is
    one model response, framed by Codex's raw events (`rawResponse/completed`, before its calls run); its shell is
    unified exec as shipped (`exec_command`, `write_stdin`, background sessions; user ruling 2026-11-22), every call
    logged and counted, a background command's completion logged, leftover sessions cleaned at interrupt, reseed and
    close; shell commands run without network (a Codex permission profile: its seccomp filter, no nested bwrap; the
    app-server keeps the model API and the door); hosted web search; edit, `request_user_input`, plugins, sleep,
    instant interrupt and catalog extras off; the MCP resource tools, which no setting removes, logged as
    `codex.<tool>`; neither the door token nor the model key in its shell; the key in memory only; an accepted
    `turn_end`'s result is held until the interrupt is sent (no pre-tool hook); compaction follows Codex's own order
    (the held results handed back and recorded, then the interrupt, then the fork).
  - A unit member's (provider, runtime) pairing is checked at launch as the coder's is; a documented endpoint needs
    `base_url`; a unit granted the coding pipeline runs on `auto_research` until step 6.
  - **Sessions after a process death** (step 5 R2e; probe P12; ruling 2026-11-23): each session is on
    the ledger (`session.open {turn, runtime, session_id, home, reason, tools_sha256}` once its id is
    known: Claude's id is ours, recorded before its CLI starts; Codex's thread id right after
    `thread/start`; `session.closed`; `session.reseed {reason}`). Its home is kept in the run folder
    (`<run>/.sessions/<instance>`, in no unit's write place, read-only to a reach reading `run` or
    `runs`) and pruned at each process start to the session records (Claude's transcripts, Codex's
    rollouts), so nothing else an agent wrote there reaches its next process. A turn the run stopped in,
    and a kept turn a text resumes in a new process, go on in their recorded session: Claude
    `resume=<id>` (the CLI answers a dangling call itself); Codex a new thread started with raw events
    carrying the old rollout's items and our interrupted answers (Codex 0.171 takes raw events only
    on `thread/start`; a `thread/resume`d thread would frame every request late). The dead process's
    requests are booked from the transcript or rollout, past what the session's last line says it
    booked. The reopened session holds exactly the ledger's conversation: a request the ledger never
    recorded is cut and every call carries the ledger's answer (Claude: its transcript's tail
    rewritten; Codex: the carried items cut). A session that cannot be reopened (record gone, refused,
    a kept turn whose resume died, a changed tool list) restarts from the ledger's rebuild of the
    turn, recorded `session.reseed`; never a silent fresh start. Our compaction's trigger reads the
    rebuilt context before the first request after a restart.

```
                 task (input: receipt)    nudges    peer reports (+ receipt closure)
                           │                │                │
                           ▼                ▼                ▼
  ┌──────────────────────────────────── MTA unit ─────────────────────────────────────┐
  │ definition  config/units/<name>.yaml: source · model · prompt · report · validators │
  │             tool_sets · execution · toolkits · grant · caps                         │
  │ harness     loop · ToolSet · dispatch · budget + grace · context and compaction     │
  │ (guard-free) fault containment · hooks: before_turn inject after_model wrap_tool    │
  │                                         on_stop on_end                              │
  │ guard       exit          one exit · same-batch refusal · filing                    │
  │ (the door)  report        write_report · edit_report · turn_end (validator chain)   │
  │             channel       message · view_receipt · wait_for_reply · list_peers      │
  │             tool boundary inputs validated → run → receipt minted                   │
  │ tools       toolkit tools ─► evidence receipts   (in the unit's execution backend)  │
  │             harness reads ─► navigation receipts (read/list/web/shell)              │
  │             spawn         ─► child units · coding pipeline (only if granted)        │
  │ model inputs: sanitiser in ModelHandle.call                                         │
  └──────────────────────────────────────────┬──────────────────────────────────────────┘
                                             │ the only exit
                       filed report + receipt closure  │  or honest failure (recorded)
```

### 9.3 Invariants the unit enforces and no definition turns off

The trust boundary: a definition cannot relax one; a role's validator may add a refusal, never remove one. Since step 1
they hold for the one unit whatever its definition; `tests/invariants/` freezes each clause per role.
1. **One exit.** A unit ends only through an accepted `turn_end`; a call after it in the batch is answered, never run;
   it locks every report of the turn. Exhausting the cap (after grace) raises an honest failure and records it. No path
   composes an artifact on a model's behalf. The acceptance and the lock are one guard step on the turn's `TurnState`
   (`guard/turn.py`, T1); the refusal of every later call reads that state, so the rule holds at the door. A unit's
   turn also ends when the run or its parent stops it: recorded (`unit.end` "the run was stopped", or `unit.stop`
   and `unit.end` "stopped by <parent>"), nothing filed, nothing composed; a turn whose `turn_end` was accepted before its parent's stop delivers its report
   first (the stop waits for it; `tests/invariants/test_subtree_stop.py`). From a run's stop request, a unit sends no model
   request and runs no tool for the rest of the run (our loop holds at each iteration and before each request, an agent
   runtime's request is recorded `after_stop` and its session interrupted, the door answers a call "not run: the run
   is stopping"; `unit.stop.held`; row TT); a turn whose `turn_end` was accepted still delivers its report.
2. **Runtime-minted receipts.** Every call's output and declared product is hashed and stamped by the runtime, with the
   environment it ran in.
3. **Every value a claim rests on is cited, with a fixed evidence predicate** (what may be cited; only an evidence box
   supports a result of the analysis): a receipt of a toolkit declared in the run's contract
   at a recorded commit (built step 2, run-wide); a pipeline `commit`; a paper by attribution with a locator; the task
   (cite-only). Every harness return, and a toolkit listing (`returns: "navigation"`), is navigation. A typed number is
   text and never a box; only the runtime draws a box; an evidence box's chain reaches the store (row VB, 2026-11-28).
4. **Texts are not evidence:** channel messages and a human's text mint no receipt and widen no citable scope.
5. **Reach is bounded by the run** (ruling 2026-11-22, replacing "monotone down the tree"): every spawned unit's
   filesystem reach, network and environments lie within the run's global scope (the places configured for the run, its
   toolkits' environments, network as the run allows); a unit's grant (what it may spawn, which toolkits it may author into) is set by its parent at spawn, a subset of
   the parent's own (step 6, 2026-11-29); the
   agent count and depth are run-wide caps; asking for more is refused at spawn (step 5).
6. **Commit ⇔ gate ∧ decorrelated review**, one tool per commit, on a branch; no concept of master.
7. **No write outside declared roots:** none into `auto_research`, none into a toolkit except through the pipeline's
   worktree, none into the human's conda environments or package cache.
8. **Contained failure.** A tool or provider exception becomes an `is_error` result or that unit's honest failure, never
   a dead run (F6/F15/E2); `ReactBudgetExhausted` is never caught inside the loop (no composed artifact); at the
   unit's boundary it is that unit's recorded failure (every unit under the root is a child, its failure delivered to its parent,
   a starting seat's too; the root's ends the run, a resumed exhaustion too; step 5, ruling 2026-11-23 two failure scopes). A fault of the harness itself (our code: the receipt
   store, the loop, a hook, a provider class) ends the unit's turn as its recorded failure (`HarnessFault`), never an
   `is_error` the model reads, and its parent is messaged (ruling 2026-11-18: "a harness failure kills the agent, with
   a message to its parent agent"; built step 1). A fault after the guard accepted `turn_end` is recorded with the guard's
   view (`guard_accepted`, T1). A cancel of the running task passes untouched; a `CancelledError` a
   tool raises while nobody cancels the task is that tool's fault (ruling 2026-11-19).
9. **Inputs are validated** (rulings 2026-11-03): the input validator is `turn_end`'s twin, binding what goes in.
   - **Tool inputs, before a call runs** (`guard/inputs.py`): every argument declares a kind (`data`: references into
     the unit's own results; `parameter`: its own reference or `{"value", "reason"}`, omitted ones the manifest's
     default, passed and recorded (a setting's declared default likewise, row VB); `path`; `setting`; `output`; `record`); a manifest without kinds is refused; a brief
     is never a source (its values are typed with a reason). Every declared tool, harness tools included, refuses an
     undeclared argument before running; an undeclared tool name is answered "no such tool found", runs nothing, mints
     nothing (rulings 2026-11-18; built step 1). A `$ref` resolves only the unit's own products, so no echo turns
     another unit's value into its evidence.
   - **Model inputs, before a provider sees them** (`models/sanitise.py`, A2 2026-11-04): a medium the member takes is
     sent; a PDF without a native channel becomes the local parse (text, plus crops for an image-taking member); an
     image for a text-only member or an unreadable document is withheld with a note naming peers that can view it; an
     image or PDF that does not decode is withheld with a note. Same input, same bytes.

### 9.4 What a unit definition holds

One data-only YAML per definition, `config/units/<name>.yaml` (ruling 2026-11-18), validated by
`schemas.unit.UnitDefinition` (frozen, `extra="forbid"`); every choice is a name resolved by `units.definitions`; its
JSON Schema feeds the agent map's forms (6b). Today: `reviewer`, `librarian_io`, `analyst`, and the run-only `overseer` (one in every run) and `colead` (one per coding link, row C1); no grant names a run-only one. **A
field exists only where two roles differ, plus identity.**

| Field | Meaning | Where roles differ |
|---|---|---|
| `name` | = file stem (the only check); by convention also the model role, prompt file and channel address | the librarian's is `librarian_io` (ruling 2026-11-19) |
| `summary` | one plain line on what the unit is for (user 2026-11-30), read by the `spawn` tool's description, `list_peers`, the overseer's team view, `/help` and the agent map | every role |
| `source` | receipt handle prefix; optional, default the instance name (ruling 2026-11-19, replacing "name = receipt source") | reviewer `rev`, librarian_io `lib`; an analyst its instance name |
| `model` | a `models.yaml` role (its first member runs) or one member, `<role>/<member>`; **load-bearing** (C3); a parent may choose any member of the unit-facing roles at spawn (6a row M) | every role |
| `prompt` | file in `prompts/`, after `conventions.md`; load-bearing | every role |
| `report` | report kind (class, fields, statuses); load-bearing | reviewer `reviewer_report`, librarian `literature_report`, analyst `analyst_report` |
| `tool_sets` | in-process tool groups | reviewer `[read_file, web, papers, retire]`, librarian `[literature]`, analyst `[read_file, web]`, co-lead `[read_file]` (a folder is listed with `ls` in the shell; `list_dir` retired, row D1) |
| `execution` | REPLs + the shell server's `bash_exec`, `list_env`, `use_env` | every template (module unit_repl: the reviewer reproduces a disputed value, the librarian checks data against the literature); the co-lead a shell only (no REPL: it runs no toolkit tool) |
| `toolkits` | names from the bound toolkit contract (`toolkit_contract.toolkits()`); non-empty needs `execution`; an executing unit names one or more, each once, unless its reach reads `submission`; the first is its default (its shell, default REPL and agent process start in that toolkit's `default_env`); one REPL per (toolkit, environment), each stamping its own commit (row T1) | every team template `[research_toolkit]`; the co-lead none |
| `caps.react_loop` | an `orchestration.yaml` key, read by production's reader (one source) | librarian `librarian_react_loop_cap`, others `react_loop_cap` |
| `reach` | places by name, resolved per instance (`units.reach`): `read` (`run`, `runs`, `papers`, `toolkits`, `software`, and `submission`, the submitted tree, read-only, bound at each review turn and recorded on `unit.turn.start`, row C1), `write` (`own` only), `stores` (`{store: reader\|producer}`, at most one; keys only with `execution`, row E1); a unit's own toolkits are read without naming them (step 3, L1a); `network` (bool: off jails the unit's REPL and shell without network) and `environments` (`all` or names; `[]` = the defaults only; every named toolkit's `default_env` is within reach; needs `execution`) (step 5, G1) | reviewer reads `[run, papers, toolkits, software]`, `{db: reader}`; librarian `[software]`, `{db: reader}`; the analyst template `[runs, software, papers, toolkits]`, writes `[own]`, `{db: producer}`; every template environments `all`, network on; the co-lead reads `[submission, software]`, no keys, network off; the coordinator's seat edits only summary, model and grant |
| `grant` | the unit's allow-list `Grant(spawn, author_tools, max_agents?, max_depth?)`: the definitions it may spawn, the toolkits its coding pipeline may author into (kind B's target; at most one today, needing a report kind that files briefs and a passing vendor pair), caps only lowering the run's (step 5 G1; step 6, rulings 2026-11-29: a child's grant is the one its parent passes at spawn, a subset of the parent's, omitted = nothing) | templates: `spawn` `[analyst, librarian_io, reviewer]`; `author_tools` only the coordinator's seat edit `[research_toolkit]` |

Grants, a reach's network and environments are definition fields since step 5 (G1); the spawn tool that uses a grant is S1.
A definition names no validator: each report class's jobs are `orchestration.yaml` `report_jobs` (ruling 3,
2026-11-23), checked by preflight `unit_definitions`, bound per run at launch and recorded on `run.start`, so none can be
dropped (§9.8).
Preflight's `reach_excludes_repo` refuses a reach that is, holds or lies inside this repository. Preflight's `unit_definitions` item and
every seat's wiring (`units.wiring.bind_definition`) load the definitions, so a bad one fails at launch naming file and
field; preflight also refuses a report kind the role class cannot file.

**One config file per seat** (ruling 2026-11-22, adopted the same day): definitions in `config/units/` are templates,
frozen at runtime like the rest of this repository; each seat's live config is its own file in the run folder,
`<DATA_DIR>/runs/<run_id>/seats/<instance>.yaml` (the split environments already use: definition in the repo, live
state under the data dir).
- **At launch** every seat's file is seeded from its role's template plus the topology given at launch, by one of two
  routes (ruling 2026-11-22): the agent map (6b) keeps the edited configuration in the browser and hands it to the
  launch; code passes it to the launch call, `run_research(topology=…)` (a `Topology`, its mapping or a YAML/JSON file: each seat's
  definition, `edits` and optional brief). Before
  preflight's paid checks the topology is checked as the templates are (`check_seat_topology`: unknown seat or field,
  report kind, toolkit grants, reach, runtime pairing, pipeline target; refused as `unit.seat.refused`, nothing
  written); the seats' wiring (`wire_seats`) then writes each file and the run's seat record (`<ledger_dir>/seats.json`,
  each file's SHA-256, mirrored on the ledger as `unit.seat`). Every seat runs from its own file, so one analyst can hold
  another toolkit.
- **A seat's file is written once** (ruling 2026-11-23, dropping mid-run edits as unlikely): at launch, or at spawn for
  a child (`units.seats.add_seat`, validated by the same schema, within the run's scope (§9.3.5), hashed into the
  record and the ledger); a different configuration means a new unit (spawn one), except the grant: a parent's
  `regrant(child, grant)` writes a new version of a direct child's file, grant only, the old bytes kept
  (`.versions/<instance>.<n>.yaml`, ledger `unit.regrant`; step 6 K6b, ruling 2026-11-29). A seat verifies its file at each
  fresh turn against the recorded hash; a resume takes no edits and refuses a missing or changed file. No runtime
  process has `config/` in reach.

### 9.5 Toolkits per unit

- The run's contract declares one or more toolkits side by side (built L1g-a; refused at launch: a name twice, equal or
  nested roots, a top-level package or an `envs/<name>` in two toolkits, two tools under one provider function name, a
  tool-name collision, a package that fails to import). Each unit runs the toolkits its definition names, one or more (row T1): each toolkit runs in REPLs of its own, the
  shell and agent process in the first's default environment, and a landing moves only its toolkit's view; reading
  another toolkit through the `toolkits` place is navigation, running it is refused by owner
  (`reach_excludes_other_toolkits` retired); `toolkit_grants` refuses a toolkit named twice. A reader's call to a tool
  that writes the store is refused at the door.
- A toolkit is writable only through the coding pipeline whose target it is (kind B, §9.7), one credit pool and one merge
  queue per toolkit; the CI pipeline's structural job refuses a package or `envs/<name>` another declared toolkit holds
  (`structural.toolkits_apart`); a committed tool is announced to the units running the target; a holder's target is a
  toolkit the holder runs, one a definition its grant may spawn runs (that definition's template), or one its children
  run (its starting children at launch, its live children at a regrant): refused otherwise at launch, at a spawn and at
  a regrant (`units.definitions.pipeline_target_problem`, restored at step 6a row D2), since a committed tool serves
  only the units on its toolkit.
- **Evidence is earned by being in a registered, versioned toolkit:** the producer stamp names toolkit and commit; the
  predicate asks whether that toolkit is declared in the run's contract and the receipt stamps a commit (run-wide, step 2);
  a toolkit with uncommitted changes refuses at launch, because a receipt stamps a commit. Launch preflight
  `toolkit_grants` refuses a declared toolkit that is not a checkout with a readable commit and a tool, and an executing
  unit naming other than one toolkit; a REPL whose commit
  does not read refuses to start; a resume whose receipts recorded a toolkit the contract no longer declares is refused.
- **The toolkit contract** (step 0a, 2026-11-09), read through one seam (`auto_research.toolkit_contract`, bound once per
  run, from `orchestration.yaml`'s `toolkits:` until the contract's home is ruled):
  - identity: `name` (producer prefix; refused when it collides with a harness producer), `root`, `package_glob`,
    `template_package` (the coder's template), `authoring_branch`, `default_env` (a unit's REPL and shell, packages
    naming none);
  - packages: `<package>/skills/__init__.py` holds one `TOOL_MANIFEST` dict literal read as data, keys
    `<name>.<package>.<tool>`, every argument with its kind; `tool_config.yaml` names the environment and call timeouts
    (a root-level folder too: `storelib/tool_config.yaml` names `archive` for its tests);
  - **return roles** (row VB, rulings 2026-11-24, 2026-11-28): every entry declares `returns`, JSON-pointer patterns
    into the returned value (`*` any key or index; a pattern covers everything under it) → `measured`, `constant` or
    `{"role": "echo", "of": <argument> | [<argument>, …]}`, plus the text outputs `$stdout` and `$products` (a tool
    with an `output` argument) → `measured` or `log`; or `"navigation"` for a listing (refused beside `writes` or an
    `output` argument). Shape-checked by `spec_problems` (launch, CI pipeline, call); launch refuses a tool without
    `returns` (preflight `toolkit_returns`), and the CI pipeline a new or changed one (`structural.return_roles`);
  - **declared defaults:** a code value that shapes a result is an argument with a manifest `default` equal to the
    function's signature default (a toolkit test reads both); a parameter's or setting's default is filled, run with,
    recorded (`Receipt.defaulted`) and boxed fixed;
  - environments: `envs/<id>/{env.yaml, env.lock, env.pip, activate.sh, boot.py}`, built or derived (layered on a human
    environment named by `base:`, from config `human_envs`); externals by name, from config `env_externals`;
  - tests: `<package>/tests/`, classes fast / `slow` / `live` / `data("<name>")` (a data set the toolkit's `ci.yaml` `data_sets` declares by
    catalog entry `{bucket, kind, subject}`, one product per name, pinned at launch to the run's store's current product
    and recorded on `run.start` (`toolkit_ci.<toolkit>.data_sets`), a resume binding the recorded pins; preflight
    `toolkit_data_sets` refuses an undeclared mark (in a package or a declared job's tests) or a set the store lacks,
    naming how to store it; a CI run prefetches the pinned products its own selected tests name, outside pytest's
    timeout, into one cache per gate run, and its throwaway store seeds them on request (whole product or named files),
    naming the provided sets in `TOOLKIT_DATA_SETS`); briefing: root and package `README.md`s; returns: `products`/`figures`
    under the call's `output` argument; **its own CI** (step 6 row K3): `<root>/ci.yaml`, jobs `{name, tests, marks,
    env}` (pytest), read from the launch commit and frozen for the run (SHA-256 on `run.start`; a changed file refuses
    resume), run after our seven jobs as `toolkit.<name>`; preflight `toolkit_ci` refuses a job path inside a package or
    `envs/`, a name of ours, an unknown env, uncompilable marks and a top-level `tests/` no job covers, and
    `toolkit_ci_base` runs each job once on the launch commit (a broken base refuses the launch); a declared job fails
    unless at least one test passed; a coder cannot weaken it (CrossAudit's "determinism first", ruling 2026-11-28):
    `ci.yaml` lies outside the change scope, the declaration is frozen at launch, a job's files lie outside the judged
    set and run as the base holds them, only the human commits it, and our seven jobs stay in this repository;
  - stores (step 0b): a `record` argument names `{store, bucket, key[, version_id]}`; a storing tool declares
    `writes: [<store>]` and `algorithm_version` (bumped when what it stores changes; with the tool, settings and input
    versions it forms the recipe whose hash names the product); a store reader without a `record` argument declares
    `reads: [<store>]`; every store named is declared in `stores:` (refused at launch and by the CI
    pipeline's structural job);
  - the toolkit names the stores it is used on in its own config (`storelib/tool_config.yaml` `stores:`, read as data); preflight `toolkit_stores` refuses a launch whose unit holds keys to a store its toolkit does not name;
  - the helper (`storelib`, outside the glob, no manifest) writes create-once under
    `<bucket>/<kind>/<subject>/<short hash>[.<n>]/`, five `x-amz-meta-*` entries per object, `recipe.json` last; bucket,
    kind and subject are opaque strings the toolkit chooses (no mission, ObsID or "raw" in `src/`);
  - **only a manifest tool writes the store; a toolkit tool calls library code only**, never another manifest tool; a
    tool process gets its unit's keys as `AWS_*`/`PG*` and the store's name as `TOOLKIT_STORE`; a store test reaches
    only the CI store and stages inputs through `TOOLKIT_STORE_SEED`; the toolkit never imports `auto_research`;
  - **formal store access** (user ruling 2026-11-28; toolkit 9b4dd6f): every store read and write goes through
    `storelib` by record and is declared in the manifest (`writes`, `reads`, or a `record` argument); no `*_utils`
    package opens a store client itself; no tool finds stored data by a bare identifier except through the catalog,
    whose answer is records (`data_catalog`). The toolkit-wide check `storelib/tests/test_toolkit_store_access.py`
    reads the code against the declarations and runs as the toolkit's declared CI job `storelib` (`ci.yaml`). Ruled 2026-11-28: only
    `acquire` (fetch or reuse raw data) and `data_catalog` turn an identifier into a store record (SR1), and a read
    refuses a record naming a store its toolkit does not declare (SR2).

### 9.6 Execution, sandbox and environments per unit

- **Sandbox per unit:** always bwrap (ruling 2026-11-09; `agent_os_jail` retired) with the unit's reach (read-only,
  writable, network), replacing the global allow-list (step 3). **Execution per unit:** `PersistentSandbox` (REPL, boot
  script, probe, per-call timeout, the shell) for any unit; a unit declaring a toolkit needs one. **One launcher** (built L1b,
  2026-11-22): `jail.command` (the jailed argv and the child's whole environment, never merged with the runtime's) and
  `jail.launcher` (a script for an SDK binary keeping only the variables it names) for every process started for a unit
  or the pipeline (REPL, shell server, author harness, CI test runner, builds, launch probes); `jail.unit_policy`
  (opener, repl, shell, agent) absorbs `jail.analysis_policy` (F20, closed 2026-10-06); a process outside any unit (the coder,
  the gate, launch probes, producer jobs) binds `jail.configured_roots`, a unit's processes its resolved reach (L1c); a networked jail binds `/etc/resolv.conf`'s target
  outside `/etc` (WSL).
- **Environments** (F18, built and live-verified 2026-10-07; rulings 2026-10-05/06):
  - **Owned by the pipeline:** agent environments are `ar-<name>`, created or changed only by a gated, reviewed commit;
    units list and use them; a missing one is a `tool_request` to the unit's parent, then a holder's pipeline.
  - **Defined in the toolkit** (`envs/<name>/`), named by a package in `tool_config.yaml`; activation (`activate.sh`,
    `boot.py`) changes only through the pipeline; a derived environment layers over a human prefix, read-only.
  - **What one is:** a conda prefix (pip only for what conda-forge lacks, pinned `name==version`), activation, and
    human-declared externals (HEASoft, CALDB), stamped but not rebuildable.
  - **Routing:** a toolkit call takes an optional environment, by default the package's tested one (named in the tool
    description); an override runs, flagged "untested env" (still evidence). Every result names its environment;
    `use_env` switches only the unit's own REPL and shell (navigation). Human environments (today `astropy`) are used
    read-only for a unit's own REPL and shell and for packages naming none.
  - **No environment field in a brief or report** (B3c, 2026-10-06): a session works on what its target package names;
    a failed resolution is a gate failure the coder retries. A package names one environment, several may share one;
    extend yours, create one only on conflict, named after the stack; prefixes carry no id suffix (past states by
    fingerprint from the lock store); a changed environment re-runs the tests of every package naming it.
  - **Builder: conda** (2026-10-06; pixi, ≈ 8x faster, rejected: pre-1.0, project-per-folder, unused by agent systems);
    no build resource limits (B3a); builds under the data dir, apart from the human's cache; every receipt stamps a
    fingerprint, a lock store rebuilds any recorded version, trajectories replay with their environment.
  - **Drift is rebuilt visibly:** the drifted prefix kept as `ar-<name>.drift-<fp8>`, the environment rebuilt from its
    definition, units notified with the diff; a change worth adopting goes through `tool_request`, a significant one (a
    changed science output) is raised; a changed external yields a notice only.
  - **State:** `xspec_utils` names `ar-xspec` (HEASoft and CALDB externals, an XSPEC/relxill boot file, a lock
    ABI-matched to HEASoft's PyXspec); the analysis environment is the toolkit's derived `envs/analysis/` (base
    `astropy`, a probe, no boot file), the contract's `default_env` (step 0a; `analyze_*` keys and `repl_init.py`
    retired; F21 closed).
  - **Accepted risks:** an upstream package removed; in-place edits escaping the fingerprint, including files a build's
    package script writes outside the conda records (`verify` checks records and pins); unrebuildable externals; a user
    `.so` outside any environment; a human activating an `ar-` environment; deliberate gate sabotage by the coder
    (B3c-1: bounded by structure; the threat model is an honest coder under pressure, so such findings are residuals).
  - **Open:** a notice when a human environment changes between a unit's calls or runs.

### 9.7 Subagents per unit — on/off, two kinds

- **On/off by grant:** without a grant a unit declares no spawn tool; declarations never shrink mid-conversation; a
  child spawns only if its own definition grants it. **No general-purpose child** (ruling 2026-11-18): a grant names
  definitions, a spawn instantiates one of them with that definition's scope, a spawn naming anything else is refused.
  Run-wide caps (ruling 2026-11-18; in `orchestration.yaml`, kept by `units.Run`, step 5 G1): `max_agents: 20` (every instance
  created, starting and finished included), `max_depth: 5` (generations from the starting units, depth 0); a grant may
  lower them, never raise them; a spawn past either cap is refused.
- **Instance identity** (ruling 2026-11-18): every ledger event names its unit instance, its definition, its parent
  instance and the call that spawned it; a spawned instance is the name its parent gave it (6a row N), recorded with the spawning call, so it is the same
  on resume; `unit.spawn`/`unit.end` open and close an instance; step 6b's run view is built from these events alone.
  As built (step 1, C3): `unit.spawn` (team `run`, level 3, actor = instance name, data `{instance, definition, parent,
  call}`) and `unit.end` (`{instance, reason}`: "the run ended", "the run's setup failed", "the run failed", "the run
  was stopped", "stopped by <parent>"); every event whose actor is that name carries `MonitorEvent.unit`; a starting unit's instance is its
  name (depth 0), a spawned one the name its parent gave it at spawn (an identifier unique in the run, 6a row N); a monitor over an existing ledger rebuilds its instances. The event
  classes not yet stamped are tracked in §13.
- **Grants** (rulings 2026-11-29, replacing 2026-11-22's "any to any"): each unit's grant is an allow-list on its seat
  file (`spawn`, `author_tools`, caps); the starting units' come from the templates, a child's is what its parent passes
  in `spawn(…, grant=)`, a subset of the parent's (more refused; omitted = nothing; an empty `spawn` declares no spawn
  tool). `spawn` follows the grant's spawn list; `rebrief`, `regrant` and `stop` follow having children (a starting seat under
  the unit included), so a unit whose spawn list is empty still re-briefs and regrants the children it has, its
  prompt's rebrief guidance with them (main's ruling, row 6a X); a regrant that empties a spawn list withdraws
  `rebrief`, `regrant` and `stop` only while the unit has no children (read at the call, so a resume agrees). A unit wanting more asks its parent; it never changes its own grant. A parent may `regrant` an active direct
  child within its own grant (the whole allow-list, checked as at spawn); it applies at the child's next turn start,
  never mid-turn: a widened tool is declared, a narrowed one stays declared in a kept conversation and is refused
  "withdrawn by <parent>"; work started under the old grant (children, a filed chain's links) keeps running and a
  narrowing does not cascade to grandchildren; the child reads a notice that does not wake it. The total agent count is the only spawn
  cap besides depth (no concurrency or spend cap).
- **Kind A — a child unit:** a spawn returns at once with the child's instance name (ruling 2026-11-22); the child's
  filed report reaches the parent's inbox with its receipt closure, which enters the parent's citable scope;
  `wait_for_reply` lets time pass; `message` resumes a finished child on its kept conversation. **Children live for the
  run** (ruling 2026-11-22): peers message them out of turn, so a parent's turn ending or failing stops no child;
  teardown is at run end, `/stop` or the parent's own `stop` of that child (below), leaf to root **by the runtime's topology** (ruling 2026-11-23): one order,
  `units.run.Run.teardown_order()` (the instance table's parent pointers); at `/stop`, a channel failure, the run's end
  and a setup failure the spawn door shuts first, then every child, its turn and its processes, ends before its parent,
  the starting units last. **Built (S1; names and `model` 6a rows N, M):** `spawn(definition, name, brief, grant, model)` in the quick channel of a granted unit
  (`units/spawn.py` `Spawner`): the child's seat file, wiring (`wire_unit`, in the child's own run task) and `unit.spawn`
  are the runtime's; its turn starts from the brief through `Unit.run_brief`; its filed report or recorded failure
  reaches the parent's inbox (kind `report`), and the parent may cite what the report cites once shown it; `list_peers`
  lists a unit's children; a spawned instance's name is its receipt source (refused when taken: an instance, a
  unit's source, a reserved word, a source in the run's receipt store, a run-folder entry); a parent re-briefs a child
  that has filed (`rebrief`, up to `max_briefs` per child), every brief and ask paired with the one report answering it
  (`answers` on the filed record and the delivery; 6a row N); a child holds the coding pipeline when the grant its parent passed lists a toolkit; an interrupted `spawn` is answered from
  the ledger with what was done.
- **A job to an existing unit** (row RC2, `units/spawn.py` `Spawner.ask`): any unit may ask any unit its channel lists
  (never itself, the human or the coder) a job, `ask(to, brief)`, the brief a `JobBrief` (`question`, `wanted`,
  `start_from`) judged once at the ask by the `job` class's jobs and minted as the receiver's input receipt; it returns
  at once. The receiver answers after its current turn, in a fresh turn of its own definition (keyed `job/<id>`; its
  result report, briefs and counters untouched), filing an `AnswerReport` with its normal citable scope; the answer and
  the receipts it cites reach the asker's inbox (kind `answer`, once, `job.answer` the commit point) and, shown, its
  citable scope. An ask that would close a cycle of units waiting in their turns (open jobs, working children, message
  resumes) is refused (`job.refused`). An answer turn out of turns is that job's failure, also when a follow-up resumes
  a kept answer turn (ruling Q1, 2026-11-24: the asker reads "<unit> cannot answer this question within current round,
  out of turns. you may ask another peer, spawn a subagent on this, or wait for next round."; the run goes on); any
  other recorded failure reaches the asker as such; an account-wide one is a run incident. The asker may end its turn
  with a job open (Q2). A failed answer leaves the kept turn as it was; a filed one becomes it. A resume re-issues open
  jobs by key after every stopped turn; an interrupted `ask` is answered from the ledger.
- **Resume** (rulings 2026-11-22, step 5): the run's ledger is its checkpoint (no checkpoint wheel; LangGraph's
  checkpointer retired, not backwards compatible: runs from before are not resumable). The run keeps one flat instance
  table (parent = a pointer, never an owner); each mechanism replays only its own events per instance, so nothing is
  re-spawned recursively. A run that died mid-turn resumes its units mid-turn, a call in flight answered as interrupted
  by the crash, an interrupted `spawn` answered with what was done (the child is up, named, or it is not); spawned
  children are restored. A resume starts from the shell or the agent map, never over the HITL channel (no
  always-on listener; a message sent while the run is down reaches nothing, and a resumed run drops held updates).
  `LEDGER_FORMAT` is 7 since 2026-12-04 (row T1: `unit.turn.start` names its `toolkits`, `unit.toolkit.view` per toolkit; 6, 6a row S: the router's `route.*`, one analyst, the `brief` class; 5, 6a row N: names, `brief/<n>` keys, `answers`; 4: `author_chain` files one `links` list; 3 since row RC0, `run.start` recording
  each report class's jobs; 2 since row BR): an older ledger,
  or a run whose recorded `report_jobs` this runtime cannot bind, is refused at resume.
  **Built (R2h):** one resume sequence in `run_research`, each step one mechanism's replay over the ledger's rows read
  once, nothing running a model before the start. First the refusals (each `ResumeRefused`; one taken after the lock is
  recorded `run.end {status: refused}`): the run's lock held (before anything is written), an old-format ledger, a finished
  run, a launch mismatch, a ledger holding what only a started run writes but no `run.start`. Then: the launch → the
  starting seats wired → the spawn registry (children wired dormant) → every instance's turns (`Unit.restore`) and the
  router's state (`route_replay`) → the inboxes and unanswered questions to the human (before any child's report is re-put, so a put
  recorded before the crash is delivered once) → `run.resume` → the start → the router at the root's turn it stopped in (re-issued by its `route@<n>` key). At the
  start children's turns go on; a kept-turn resume the run stopped in goes on in its own turn id, its senders waiting
  again; idle seats a text wakes are resumed; a seat stopped in a keyed turn is held busy until its caller re-issues the
  key, so a text waits for that turn. The door's replay (calls in flight answered, drafts) runs where each stopped turn
  goes on. The detached client re-launches a stopped run under `resume=True` (checkpoint: §9.10 row 5).
- **Two failure scopes, by blast radius** (ruling 2026-11-23; the Linux analogy: a user's process dies vs a kernel
  panic): an **agent crash** (its harness fault, its model call or tool failing for it alone) ends that agent as a
  recorded failure, never salvaged; its parent is told and re-spawns if it wants (a re-login). A **run incident**
  (anything that hits every agent: the runtime itself, the host, a shared account's key or credit, a store that does
  not answer a check once its client's retries are spent: transport failure, timeout or 5xx, `StoreUnreachable`, RC0;
  a refusal it answered is not one) stops the run; a shell resume restarts it from the ledger (§above). A `/stop`ped run is resumable, a finished one is not; a coding
  link open at an incident or a stop is restored at the resume (step 6 row K8): reopened from its last submission at
  that submission's base, with its recorded coder and co-lead, at no credit (a submission in flight is not charged),
  the newest patch of later work named to coder and holder; a link in the queue lands again on the recorded verdict
  for the identical change; a commit that landed first is adopted (from `pipeline.land.intent`, else by its trailers),
  its environments built from its diff, never landed twice; a resume is refused, naming the files, for a dirty toolkit
  checkout or a git lock file (a person's work is never reset); every
  unit starts its processes lazily (built R2g, row TT): the REPL inside its first turn, the shell in a host task of
  its own at its first shell-server call, its command built then, so wiring starts no process; a start failure is the
  turn's recorded end and permanent for that unit; a toolkit REPL that never became ready (a ready line at boot) stays failed, the default's at the first turn, another's at its first call; a shell's
  tools listed by a launch probe of each toolkit's real server, preflight `shell_server`). **Spawn restore (built
  R2g):** the registry replays its own lines (`unit.spawn`, `spawn.failed`, `spawn.task` with its source,
  `spawn.report`) into the instance table as recorded; a briefed child is wired again dormant from its seat file;
  an unreported child's turn is re-issued under its `brief` key and its report reaches the parent once; a child
  opened but never briefed, or whose brief no longer reads back, is told to its parent as failed; a parent's
  received citable scope is rebuilt from the reports it was shown.
- **Kind B — the coding pipeline:** author harness + gate + decorrelated co-lead + `approve_edit`. It holds **two
  pointers** (ruling 2026-11-22): its **parent**, the unit instance that spawned it, and its **target**, the toolkit it
  works on, named by the grant (`author_tools: [<toolkit>]`), not inferred from the parent's own `toolkits:` (the default coordinating seat
  declares none and authors into one); any unit whose grant names a toolkit holds it (row K6: the vendors coder ≠
  holder, co-lead ≠ holder, coder ≠ co-lead checked at launch and spawn, the holder naming its pair or taking the first
  passing one, recorded on `pipeline.link.open`; a grant needs a report kind that files briefs, so not the librarian
  today); a chain opens in a fresh, brief, job or continued turn, never in a turn a message resumed (a message is
  conversation, a job is work); the target travels with its authoring session
  (`build_authoring_session(target=)`, `AuthoringSession.target`, passed to gate, review and commit; step 6 row K1). The brief is a `ToolSpec` brief report of the parent's turn (`author_chain`, one per link,
  `specN`; C3 2026-11-04), bound to its session by id and read live (the coder each turn, a revision as a diff; gate and
  co-lead each submission), every read recorded by version hash; the commit locks it, a link closing uncommitted locks
  it too, the commit receipt names the reviewed version; a `depends_on` link that did not commit is shown to the coder
  and co-lead as a fact (`spec1: not committed`; ruling 6, 2026-11-23), control flow unchanged. It returns a `commit`
  receipt or an honest failure; a commit reloads the holder's registry, so it calls the new tool in the same turn
  (row K7). Every executing unit runs on a **pinned toolkit view** (`sandbox/toolkit_view.py`: one read-only export per
  commit under the data dir, bound by the jail at the toolkit's own path, pinned by owner marks under a views lock,
  pruned at run end and for dead runs); its REPL and registry move to the new tip only at its next fresh turn, where a
  peer on the target reads "<seat_id> has proposed addition of the toolkit: <chain>, of which <succeeded_chain> were
  added and available now." (a job turn moves the view but leaves the notice for the next result turn); a receipt
  stamps the view's commit; each coder turn starts on its worktree refreshed onto the tip (3-way; a conflict returned
  at no credit). Its coder is not a unit; its **co-lead is** (row C1, user 2026-12-04): one run-only `colead` instance
  per link, `<holder>_l<n>_colead`, a member of its holder (in no cap, off the channel, never listed by `list_peers`,
  ended by a subtree stop, its seat file written at `pipeline.link.open` with the link's chosen member), each review
  a fresh keyed turn `review/<k>` through its own door over the place `submission`; a shell only (no REPL: it runs
  no toolkit tool as a registered call, so all it runs is navigation; it runs the submitted tree's code, new
  tool included, through its shell; user D2, 2026-12-04), no network or web, a throwaway CI store per review
  turn for a tree with a store tool, no store keys; a shell or CI store that fails to start is the review's
  infrastructure failure (no credit); a review in flight at a crash is re-run as a new keyed turn. A unit is told the
  landings of the toolkits it runs and of its author target only; a holder's task catalogue lists its own toolkits and
  those its children and spawnable definitions run.
- **The overseer** (user rulings 2026-11-30, 2026-12-05; `units/overseer.py`): in every run, no switch (row ON, option
  A): a fixed team (no seat may spawn) never calls it and a run in which nothing spawns pays nothing for it (its seat
  file and `unit.seat`/`unit.spawn` lines at launch, no process, no model call); recorded on `run.start` (`overseer:
  true`; a run recorded without it resumes without it); one seat per run, its model the `models.yaml` role `overseer`
  (no seat edits), off the channel, counted in no cap, never spawnable. Every
  `spawn` the run's rules let go (grant, caps, checked first) waits for its verdict (an `ask`, like a message anywhere
  to anywhere and the honest path to a citable value, and a `regrant` are never reviewed; user ruling 2026-11-30), a keyed turn filing an `OverseerVerdict` through its own `turn_end` (class `overseer_verdict`): approval
  lets it go, a rejection's reasons are the caller's answer (resubmission uncapped), a review without a verdict is the
  hand-out's failure, never an approval; 3 failed reviews in a row are a run incident. It judges how work is cut (one
  finishable task, new work, receiver, size, grant, proportion, fit to the caller's whole task), never the science; its
  task holds the hand-out and a view of the team from the instance table and the ledger; its conversation carries
  across reviews. Lines `overseer.request`, `overseer.review` (verdict, reasons, `cost_usd`, `compaction_cost_usd`). A
  resume re-issues a stopped review by key and records its verdict, performing nothing. The default team's coordinator, which
  spawns its working analysts, is reviewed too; the human chooses a fixed or a dynamic team by grants (user
  2026-12-05: the topology experiment cancelled as too expensive). `run.metrics` counts no verdict on work (the
  overseer's, the co-lead's) as a result report, and the overseer is no root of the team's tree (its own spend line).
- **No routing by turns** (user rulings 2026-11-30, built 6a row S): a parent reaches its children in its own turn;
  another round is a `rebrief` (a brief turn `brief/<n>` on the child, at most `max_briefs` per edge); a non-root
  reviewer files to its parent. **Resume** under the router: a topology identical to the recorded one (canonical hash,
  as the launch reads it) proceeds, another is refused naming the difference; whether a human attends is recorded on
  `run.start` (`human_attended`, `human_channel`) and a resume attended otherwise is refused naming the channel; the
  detached auto `run_id` hashes the request and the topology's canonical hash; a human channel given to a root without
  the human edge is refused at launch; a route turn answered from its end record renders its report again, so a resumed
  version keeps its tex/pdf/html.
- **A parent's stop** (user rulings 2026-12-02/03, built rows S1–S7; `units/spawn.py` `Spawner.stop`): a unit with
  children declares `stop(child, confirm)` beside `rebrief`; it ends the named direct child and every unit under it
  (`Run.subtree`, starting seats under it and coding groups included), so a parent ends a stalled child and the work
  below it; the reviewer may stop a starting seat (the human's spawns are its children). Refused (`stop.refused`,
  rules `stopping`, `stopped`, `child`): the run ending, a caller or child already stopped, a unit not the caller's
  direct child; never by restart intensity. **Confirm:** a subtree holding open work (a turn on a brief, with its time
  on the brief and since its last step, also shown in the children table; a job's answer; a turn a message resumed;
  a job asked of a unit outside it; a spawn awaiting the overseer; an open coding session) is stopped only on
  `confirm: true` after a warning for that child in the caller's same turn (`stop.warned`, nothing stopped, the work
  listed); an idle subtree stops at once. A child whose `turn_end` was accepted is waited for first (bounded by
  `runtime_interrupt_timeout_s + child_close_timeout_s`), so its filed report reaches its parent. **The stop, no model
  called:** the mark, written with nothing awaited: every unit of the subtree marked stopped, its kept turn dropped,
  `unit.stop {instance, by, child, call, key, open}` leaf to root, a coding group with an open link one node with its
  own `unit.stop` before its holder's, every task of the subtree's work cancelled; from here nothing of it is spawned,
  briefed, granted, asked, resumed or delivered, and a text to or from it is refused naming who stopped it. Then, in a
  shielded task the call waits for: a job asked of the subtree from outside answered failed once (`job.answer`,
  `stopped`), a job the subtree asked closed (`job.stopped`, the receiver's answer turn cancelled and ended on its
  ledger); per unit leaf to root, each wait bounded by `child_close_timeout_s` (`spawn.close_timeout`): its tool call
  aborted, its turns awaited, its processes closed (a starting seat's through `UnitProcesses.close`), its store keys
  revoked, its inbox cleared, `unit.end` "stopped by <parent>"; a stopped holder's open links closed as one node
  (`Chain.close`: committed with its `commit` receipt minted once when the authoring branch holds it, `start_failed`
  with its credit refunded when its program never started, else `stopped`, coder disconnected, tree reset, work saved
  as a patch, credit spent; the group's `unit.end` before its holder's; briefs never opened stranded;
  `pipeline.chain.stopped`); the overseer told (`overseer.notice` kind `stop`, read at its next review; a stop is
  never reviewed, and a stopped caller's spawn under review is reviewed and never performed); `stop.end {parent,
  instance, call, steps}`, the checklist the caller reads with what stays citable (what the subtree filed), the
  brief the stop answers and its restart window. **A stop counts toward the restart limit:** one failed child turn
  in the caller's window, under the brief it answers, else `stop`. The human is not told beyond `/status` ("stopped
  by <parent>"), the ledger and the parent's report (ruling 2026-12-03). **Resume:** stopped units stay stopped; the
  stopped set is read from the ledger before any wiring (`units.run.stopped_set`: every `unit.stop`, plus the
  subtree of a stop with no `stop.end`), and a stopped instance is never wired again, a starting seat included
  (`wire_seats(stopped=)`), its address kept on the channel; `Spawner.complete_stops` completes a stop the run died
  in once, writing only what the ledger lacks (a stopped holder's open links closed from the ledger and git,
  `Pipeline.close_stopped`, no coder started), its `stop.end` marked `resumed`; the interrupted `stop` call is
  answered from the ledger. Oracle `tests/invariants/test_subtree_stop.py`; no `LEDGER_FORMAT` bump.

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

### 9.9 What dissolves — special cases today, definitions tomorrow

| Special case | Phase 3 | State |
|---|---|---|
| four role classes + `attach_*_runtime` | one `Unit` + four definitions | **built** (step 1; one `wire_unit` for every definition, step 5 W1) |
| per-role `*_turn_problems` | report classes' jobs in `orchestration.yaml` | **built** (row RC0) |
| input checks in `SandboxToolProvider` and the media guard | the unit's input validator | **built** (step 1: `guard/`, the sanitiser) |
| the three tool providers | tool sets composed per definition | step 1 configures them per definition; composition deferred (the door serves today's providers, configured per definition) |
| one toolkit contract | toolkits per unit; producer = toolkit + commit | **built** (step 2; several per run, one per executing unit: step 3, L1g) |
| global allow-list; `PersistentSandbox` for workers only | reach and execution per unit, one launcher | **built** (step 3, L1a–L1d: reach, launcher, per-unit processes, opener and readers); `PathGuard` and `agent_fs_allow` retired |
| the guard on our loop's hooks; one runtime | the guard behind one door, a driver outside the agent; three runtimes | **built** (step 3: door, driver, claude-agent-sdk, openai-codex) |
| one human analysis environment (F18) | toolkit-defined, pipeline-built, per call, fingerprinted | **done** (step 4) |
| role-shaped wiring (`attach_*_runtime`) and a role-name parent map | `wire_unit` from a definition; a spawned unit's parent its instance's pointer | **built** (step 5 W1, S1; starting units still reach their parent by the graph's routes until 6a) |
| LangGraph's checkpointer | the ledger as the run's checkpoint, each mechanism replaying its own lines | **built** (step 5 R2a–R2h) |
| processes started at launch (`start_seat_backends`) | every unit's processes started at first use (the REPL at its first turn, the shell at its first shell call) | **built** (step 5 R2g) |
| `merge_flow` and `author_chain` for the lead only | the pipeline granted per unit, targeting its toolkit | **built** (step 6) |
| `assign_to`, `DebateToConverge`, LangGraph | a `Topology` of seats; the router runs the root, every other edge in a unit's turn | **built** (step 6a rows L, S) |

### 9.10 Build order (Phase 3)

Each step leaves a **working, documented increment** (DOCS and README updated, checkpoint verified).

| # | Status | What is being built | Checkpoint |
|---|---|---|---|
| 0a | Done (2026-11-10) | **Toolkit decoupling, first** (rulings 2026-11-04/09): every coupling removed or read through one toolkit contract (§9.5); the gate becomes the CI pipeline (required jobs incl. minting; toolkit test classes; a data test skipped in CI fails); the analysis environment into the toolkit; `PFILES` declared on its external. | A fixture toolkit loads, passes CI, runs a tool minted as evidence; every seat's live cell passes on the default config. |
| 0b | Done (2026-11-12) | **The data store over the S3 contract** (rulings 2026-11-09/10/11; S0–S10 2026-11-10, migration S11 11-11, live S13 11-12): S3 bytes + Postgres catalog (local versitygw with IAM and a runtime-started Postgres, or remote S3); only the S3 contract subset; server-specific code in two adapters (keys: versitygw IAM, AWS STS not built; read records: the gateway log, none remote). **A toolkit tool is the interface**: each agent its own S3 user and login, its role its policy (`reader`, `producer`, `reconciler`, `ar_human` in `owner`). Pinned reads, create-once recipe-named writes, receipts from the store's records; `catalog.json` retired; a throwaway CI store per test run. | Obs-db only through S3; no write without `producer`; the fixture store passes; no obs-db layout or ObsID rule in `src/`; no jail mounts a store; live store migrated and healthy; every seat's live cell passes on it. |
| 0 | Done (2026-11-18) | **Invariant freeze**: §9.3 as `tests/invariants/` (drivers build each seat through production; clause × role; an unbuilt clause `xfail(strict=True)` naming its step). | The parity oracle for every later step. |
| 1 | Done (2026-11-21) | **One unit**: harness A1–A3 (tools, loop, fault routing); guard B1, B4, B23 (exit and report tools, channel, tool-boundary wrapper); context B5–B5c (§9.12); C1 definitions; C2 `Unit` + thin subclasses (Q1 a, Q2 a, Q3); C3 wiring as production functions, instance identity, definitions load-bearing; D1 docs. | Oracle 215 passed / 2 skipped / 15 xfailed (step-1 xfails flipped); full non-live 3,873 passed, known environment failures in §13. D2 live: librarian passed (2026-11-21, $1.23); reviewer, lead, worker await the user's environment setup. |
| 2 | Done (2026-11-22) | **Toolkits per unit** + the generalised evidence predicate: preflight asserts each toolkit a definition names is one (a clean checkout on its authoring branch with ≥ 1 manifest package); the receipt records its toolkit; a resume under a changed contract name is refused; the evidence check stays run-wide (a unit calls only its toolkits; citing is already scoped). The contract keeps one toolkit; several toolkits in one run move to step 3 (scoped 2026-11-22: they need a registry, sandbox and jail mounts per unit). | A toolkit outside the run's contract is refused at launch and its tool grounds nothing; receipts name their toolkit. |
| 3 | Done (2026-11-22; live grid: every cell passes on both SDKs, `logs/dev/lv/`) | **The membrane** (§9.2; rulings 2026-11-09, 2026-11-22). **Reach:** one bwrap jail per unit holds all its file access, in-process `read_file`, `list_dir` and input hashing included; **`PathGuard` retires** (ruling 2026-11-18); each definition declares its reach (filesystem, network, environments, store roles), enforced by jail or store; per-unit model keys; one launcher. **Door:** the guard behind one tool server (MCP for an SDK, a direct call in-process), its ledger sink included. **Driver:** lifecycle outside the agent (exit, caps, faults, steer delivery, compaction). **Runtimes:** `auto_research`, `claude-agent-sdk`, `openai-codex` on the model member (`harness:`, the coder's values renamed). Closes [F21] [F33] [H13] [I26] [I6 E4] [E13]. | Two units with different toolkits in one run (moved from step 2); every seat's reach declared and enforced outside the model; every process through the launcher; the oracle drives the door, green on every runtime; worker, librarian and reviewer pass blue and red on both SDKs (harness selector); the coder runs the CI pipeline's command in the package's environment. |
| 4 | Done (2026-10-07) | **Environments** (F18) on today's backend and pipeline, ahead of 1–3. | Fingerprints on receipts; calls in the package's tested environment; human environments untouched. |
| 4a | Done (2026-11-21) | **Test suite optimization** (ruling 2026-11-21): `pytest-xdist`, `slow` marks, a read-only bytecode cache for jailed Python, plugin-free fixture gate runs, a Postgres template per store, shorter waits; no test dropped or weakened. | `-n 4`: quick 1:24 (~6.5 min serial), oracle 1:08 (10:47), full 6:08 (39:47); `logs/dev/suite-profile-2026-11-21{,-after}/`. |
| 5 | Done (2026-11-23; live LV5: blue and red spawn cells pass on all three runtimes, $5.21, `logs/dev/lv5/`) | **Subagents, kind A**: grants (any to any), reach within the run's scope (network and environments on the definition), count and depth caps (G1); unit wiring moved out of the pipeline into `units/` (W1); the spawn tool, brief entry, delivery and tree teardown (S1); the ledger as the run's checkpoint, each mechanism replaying its own events (torn lines R2a, door R2b, channel R2c, unit turns R2d, SDK sessions R2e after probe P12, graph position R2f with LangGraph's checkpointer retired, not backwards compatible; spawn restore and lazy start R2g; one resume sequence R2h). | Met: a parent spawns a child and cites its receipts through `run_research` (`tests/test_spawn.py`); a child asking for more than the run's scope is refused (the 10 step-5 invariant cells, unmarked); a run SIGKILLed at named ledger events resumes its units and their children through the CLI (`tests/test_resume_e2e.py`). Oracle 417 passed / 60 skipped / 3 xfailed; full non-live 4,234 passed, known failures in §13. |
| RC | Done (2026-11-24) | **Report categories** (plan rows RC0–RC5): result / brief / job + answer / review verdict; validation as a CI-style pipeline per report class (`report_jobs`, §9.8); typed JSON-line brief blocks; `ask`, a job to an existing unit, with its answer report (§9.7); the co-lead's verdict through its own `turn_end`; `$args` references and their refusal hints (§7); prompts' "How the team talks". | Met: oracle 417 passed / 60 skipped / 3 xfailed; full non-live 4,764 passed, known failures in §13 (logs/dev/rc-final-20261124-*); live LRC: `ask` passes on all three runtimes, worker, lead, reviewer and librarian blue cells and worker and lead red cells pass, $7.98 (`logs/dev/lrc/`); the co-lead verdict cell not yet run. |
| VB | Done (2026-11-28; live LVB2 passed, $5.59, `logs/dev/lvb2/`) | **Value boxes and lineage** (rows 0–10; rulings 2026-11-24, 2026-11-28): the citing syntax as one `lark` grammar with ⟦ ⟧ reserved (row 0); a typed number is text, the uncited-number refusal, exemptions and hints retired (5); roles and defaults on receipts (3); each cited value in one of four boxes (evidence, choice, fixed, paper) decided by code from the manifest's `returns` (4), drawn only by the runtime for agents (5) and in HTML and LaTeX (7); the lineage job (6); the CI pipeline checks return roles and runs the toolkit's root-level checks (8); prompts (9); launch refuses a tool without roles (10); the toolkit's roles, declared defaults, XSPEC load mark, `group_pha` by record and formal store access (toolkit `9b4dd6f`, `0a28df8`). | Met: each cited value shows its box in every view; an echoed input reads as a choice, a returned constant or default as fixed, and an evidence value with no store end is refused; oracle 424 passed / 61 skipped / 3 xfailed; full non-live 4,907 passed, only the 3 known failures (`logs/dev/vb-merge-20261128/`); live LVB2: every target cell passes ($5.59); PDF, `/data/fzhou` and IXPE-data cells not runnable here. |
| 6 | Done (2026-11-30; live LV6 passed, $22.04 with reruns, `logs/dev/lv6/`, `logs/dev/step6-close/`) | **Coding pipeline as kind B**: `author_chain` becomes a grant any unit may hold (rows K1–K9, K6b; the grant an allow-list set by the parent; links in parallel through one merge queue and credit pool per toolkit; pinned toolkit views; crash reopen). | Met: a worker holder lands two parallel links through the queue, the second on the first's commit, two `commit` receipts, a peer reads the ruled notice (LV6 $6.23); a reviewer holder lands one (LV6 $6.80); reruns of the channel ($1.12) and lead ($2.86) cells pass; the co-lead's verdicts filed through its own `turn_end` live (12, three Sonnet assessments, no false positive); full non-live 5,191 passed, only the 3 known failures; oracle 424 passed / 61 skipped / 3 xfailed. |
| 6a | Done (2026-12-01; live LV: 9 role cells pass, $10.09, `logs/dev/lv6a/`) | **Topology in code** (user 2026-11-22, rulings 2026-11-30): a run's team is one `Topology` (`schemas/topology.py`: starting seats, the human's spawns, each a definition with edits and an optional brief; one root holding the human edge; caps), YAML/JSON its serialized form, `config/topology.yaml` the default; one `analyst` definition, report and prompt, the role set by its brief; our own router replaces LangGraph and the six nodes (rows L, S): no routing by turns, every other edge inside a unit's turn; names, `rebrief` and brief/report pairing (N); model at spawn (M); restart intensity and spend per subtree (A); reviewer-only from code (X); the agent map edits the same model (6b). | Met: today's team expressed as `config/topology.yaml`, behaviour parity by §9.3's clauses per seat kind (oracle 460 passed / 26 skipped / 4 xfailed); a second topology launched from code (`reviewer_only()`, `tests/test_reviewer_only.py`); full non-live 5,264 passed, only the 3 known failures; live: reviewer, librarian, working analyst, coordinator (blue and red) and reviewer-only pass. |
| 6b | Done (2026-12-07; live LV6b 2026-12-08: production met every step, the cell failed on its own check, $8.52, `logs/dev/lv6b/`) | **Agent map UI** (rulings 2026-11-18, 2026-12-07), outside the runtime: `ui/server/` (FastAPI) over `auto_research.run_access`, `ui/web/` (React + TypeScript, Vite, shadcn/ui, React Flow; Node from the user's nvm, built files committed). Run state from single sources: the run lock (liveness), `run.end` (the end), the ledger (everything else, folded on the server); a run listens on its channel and its UI socket (`hitl.edge.HumanEdge`). Design view: a new-run page (question, context, constraints, channel, caps) and the team as a map edited by forms from the seat schema, Load/Save JSON, Check through the launch's no-model check, Launch, a duplicate popover. Run view: a sidebar of runs to listen to, the instance tree coloured by status with cost, a unit's session with a steer box, the conversation with answers and commands, reports in a new tab, Stop and Resume behind a confirmation. | Met: configured, launched, watched, steered, answered, stopped and resumed from the browser (`tests/test_ui_e2e.py`, 6 browser tests on production's detached backend, scripted models); closing the browser and restarting the UI server leave the run running; spawned units under their parents; one test per security refusal (`tests/test_ui_server_security.py`); import-boundary and bundle-freshness tests; full non-live 5,957 passed (the 3 known failures), oracle 487 passed / 29 skipped / 4 xfailed. |
| 7 | Todo | **Live parity run**: one PI question end to end on the generalized unit. | Accepted, with a ledger shaped like Phase 2's. |

**Notes carried to later steps** (delete with the step):
- **Dependency refresh** (user 2026-11-21: prefer newer packages): `claude-agent-sdk` 0.2.187 and `openai-codex` 0.171
  done 2026-11-22; left: the `mcp` 2.x migration (`FastMCP` → `MCPServer` in `sandbox/builtin_server.py` and the
  escalation server, `guard/server.py`'s streamable-HTTP import, `sandbox/mcp_client.py`), not forced (the SDK allows
  `mcp<3`); recheck docling's `huggingface_hub<2` / `typer<0.28` caps.
- **Carried from step 6:** the coding pipeline's pressure red cell with a worker holder and a spawned child authoring
  live (deterministic tests only); the co-lead verdict cell needs NICER 4690010101 in the store (its path ran live in
  LV6); co-lead thoroughness (one-pass disclosure, consistency on what a brief leaves open) goes to the future
  alternative-pipeline work (user, 2026-11-30).
- **Row K10 (after step 6):** a holder on each SDK runtime authors: the link cut, the link record's anchor and the
  mid-link compaction re-anchor index into our loop's message list, so until then a holder runs on `auto_research`
  (checked at launch and spawn); K10 cuts a link through SDK compaction's mechanism (interrupt, code-built record,
  fork, reseed), and the oracle's session-leg skips (`drivers.on_own_loop`) become runs.
- **Step 7:** the Faraday rotation question (run `32814459`: 7 tools on `ai-xspec`, $209.90 then); the agents
  re-download and re-process its IXPE data; stop before the live run for the user to place the data (small disk).
- **Installer:** `render_orchestration` cannot write `toolkits[0].root`; `discover_toolkit` reads `toolkit_root`; frozen
  until Phase 3 ends.

### 9.11 Open questions

1. ~~Where definitions live~~ — ruled 2026-11-18 after surveying Codex, Claude Code, Google ADK, CrewAI,
   LangGraph/deepagents and DeepSeek's super-agent prototype: one YAML per definition (§9.4); prompts stay in
   `prompts/`; a topology file names the starting units and their parents.
2. ~~Routing~~ — ruled 2026-11-30: no routing by turns; our own router runs the root, every other edge inside a
   unit's turn (6a row S).
3. ~~Jail without `bwrap`~~ — ruled 2026-11-09: jailing is unconditional; no working jail, no launch.
4. **The librarian's toolkit:** literature search as a toolkit package (`lib_utils`), or `auto_research/sources` and no
   toolkit.
5. ~~F21~~ — closed 2026-11-09: the default REPL starts in `envs/analysis/` without a boot file.

### 9.12 Context and compaction

User rulings 2026-11-19/20; built step 1 (B5b/B5c, `harness/context.py`; record detail in `harness/DOCS.md`).
- **Context size is the harness's job; billing belongs to an external service** (user ruling 2026-12-02): we own
  the context size only on our own harness (`auto_research`: each adapter's reading, Anthropic's from
  `message_start`, `ModelResponse.prompt_size()`); an SDK runtime's unit reads the size its runtime computes for its
  own compaction (Claude Code's `get_context_usage`, else the request's `message_start`; each Codex response's whole
  input). Dollars come from outside: litellm's cost functions over the vendor's own usage object (our harness, Codex
  units, the Codex coder), Claude Code's own cost for claude-agent-sdk units and the Claude coder; we keep no price
  arithmetic of our own.
  Context size (the prompt of the latest pass) and billed tokens (every pass of a request) are different quantities.
- **One mechanism, ours, for every unit and vendor:** provider server compaction off (Anthropic `compact_*`, OpenAI
  Responses); Anthropic context editing off (B12: each clear rewrote the whole prompt cache). **Every runtime too**
  (ruling 2026-11-22: "our deliberate context editing beats any vendor compaction during persistent runs"): an SDK's
  own compaction is off (Claude `DISABLE_COMPACT`); Codex's, which cannot be, sits above the unit's window
  (`compacts_at`, 90% of the window Codex reports) and is detected if it ever runs (`runtime_compaction`, ours runs at
  once). A session compacts where our loop does, after the caps check while the door holds the request's last result:
  the runtime is interrupted, the record is built by code from the driver's shadow transcript, its sections come from a
  fork of the SDK session (Claude `resume` + `fork_session` with `output_format`; Codex `thread/fork` with a strict
  `outputSchema`; no structured answer is asked once more), and the session restarts seeded `[system, task, record]`
  (built step 3, row CX).
- **It compacts every round, the latest included,** into one user message: `[system…, task, record]`, ending on a user
  turn, so no assistant turn, tool call or thinking block is carried.
- **Information classes**, compacted from the lowest: **C1** execution results → **C2** reasoning → **C3** planning and
  scoping → **C4** request, framing, human words, questions to the unit → **C5** system prompt, conventions, tools. Code
  restates C5 and C4 word for word and masks C1 to stubs (the receipt keeps every byte); C2 and C3 come from the fork.
  C5 + C4 alone over the window raises `ContextTooLarge`, a recorded failure.
- **The fork** is the unit's own model over its unchanged live conversation (cached prefix, thinking valid), its last
  call's tools refused, sections through native structured output (Z.AI, Alibaba: a synthetic emit tool), instruction
  `prompts/session_compactor.md` (after Claude Code's compactor; values only as `{{h#/p}}`; the no-fabrication ban). C2
  is its logical trajectory (insights, justifications, ruled-out paths), never empty, never a replay of plans code
  holds. **Never discarded for its content:** a missing section is asked once more, then `None`; an unknown handle is
  marked in place (the record is navigation; a typed number stays text, row VB N1). Only a fork that raises or twice fails to answer leaves
  a record without its sections.
- **Triggers** (never a little each round; at least one round apart): **forced** at window − min(max output, 20k) − 13k;
  **media pressure**; **cold cache** (idle past `compaction_cache_ttl_s` or a key change, prompt ≥
  `compaction_cold_min_tokens`; stops after three refills in a row); **turn boundary** (task not kept; the fork for a
  turn ≥ the cold floor, code alone below). Forced and media compactions run **mid-link** (the open link's record is a
  fork of that link's conversation; the holder's chain re-anchors); a cold-cache one waits.
- **The record:** head line; **Pinned** (first task, every human ruling word for word, labelled direction, never
  receipts); **Milestones**; **the conversation**, one time-ordered thread of every text with the human and the team,
  the last `compaction_recent_team_messages` (20) team texts word for word, older ones one line each (the human's
  words always whole); **texts shown** (a child's report, a brief, an answer) one line each (sender, status, the
  receipts it cites), their words in files under `reports/shown/`; **coding links**: a closed link one line of code
  facts naming its round (outcome, commit, CI, co-lead; no summary fork, ruling 2026-12-02: "a scientist no longer
  has to care about the code implementation, after it proved itself to work"), an open link as its own fork;
  **where the work stands** and **how you got here** (forward "because …, therefore …", citing tags); **the calls**, an
  index of one line per call (`[tag] tool → receipt`; a `view_receipt` call names the receipt it opened; those the
  fork needs marked "reopen with view_receipt"), the last `compaction_index_entries` (200) kept, older ones folded into
  a count line except those needed or cited; texts shown and closed links fold past `compaction_texts_lines` (50) the
  same way; **paper digests**, one per paper; the **resume line**. **The record's cap** (rulings 2026-12-01/02):
  `compaction_record_cap_tokens` (40k), measured at the unit's own characters per token; over it, the fork is asked
  once for shorter sections, then the index folds further, then the turn ends as a recorded failure ("context
  exhausted"; at a turn boundary, inside the turn that opens), its parent told; no brake on forced compactions.
  **`view_receipt`** of a toolkit result shows its arguments (`$ref`s as written, defaults marked), its result and its
  **full provenance**, newest first, `outputs ← tool ← inputs` (the lineage walk, `view_receipt_provenance_lines`
  30 newest, then the frontier to continue from, then the first `view_receipt_provenance_origins` (30) origins and a
  count), so a folded call a later call used can be rediscovered (one no later call used may be lost, §13). Tags
  `r{seat turn}` (an older ledger's `r{pass}.{round}` read as recorded), `t` call, `L` link, local time, never relative; human words
  sit in Pinned and in the thread (both accepted with the layout, 2026-11-19).
- **Report copies** replace a draft block and a `read_report` tool: after each accepted report write and `turn_end` the
  guard writes a text copy of every report of the turn into the unit's folder for `read_file` (navigation; relaxes the
  2026-09-25 out-of-reach rule for text copies only; the JSONL record stays beside the ledger).
- **Accounting is a seam in the compactor** (each block's class, size, fate, destination at decision time; totals on
  each `…compaction` event, the next call's cache tokens on `…compaction_cache`). `analyst.tool.compactor_failed` appears
  only in old ledgers (no fork summarises a closed link since 2026-12-02).
- **Open (unruled):** the cold floor (20,000) and cache lifetime (300 s, every vendor); per-class caps (none needed).

## 10. Tech stack & conventions

- **Environment:** conda, latest stable Python, pinned in `environment.yml` (conda-forge); prefer newer packages (user,
  2026-11-21). **Orchestration:** our own router (`graph/router.py`; ruled 2026-11-30: no framework fits, LangGraph forced a
  second resume path) over a `Topology` of starting seats: the root's turns keyed `route@<n>`, every other edge inside a
  unit's turn, **hard caps** per edge (`max_briefs`) and per run (`max_agents`, `max_depth`, restart intensity); one
  LangSmith run span (`research`) when tracing is on.
  **Async-first** interfaces. **Schemas:** Pydantic v2. **Storage:** SQLite (papers, memory, query log; an embedding
  column reserved). **Observability:** LangSmith and per-call cost on the ledger. **Secrets:** `.env` + `.env.example`.
- **Runtime data dir:** configurable, **outside both repos**: SQLite, artifacts, ledgers, agent environments, each
  unit's scratch (`<DATA_DIR>/runs/<run_id>/<instance>/`, persisted per run, wiped between runs); the only
  place a runtime tool writes. **HITL connectors:** community libraries behind `human_handler` ([P2
  §9.8](CLAUDE_p2.md#98-human-feedback-channels-cli-vs-library)).
- **Testing:** `pytest` on deterministic behaviour, never subjective LLM behaviour (end to end: live cells and runs).
  **Tiers** (ruling 2026-11-21: fast tests on every change, the whole suite before a hand-off, costly runs at step end):
  - **quick** — unmarked: in-process, no real server, gateway, network or long wait; the default,
    `pytest tests -m "not live and not slow" --ignore=tests/invariants -n 4` (~2 min);
  - **full** — `slow`: real servers or jailed runs (CI runs, store servers, environment builds, launch); the full suite
    is `pytest tests -m "not live" -n 4` (≤ 10 min) and the oracle `pytest tests/invariants -n 4` (≤ 3:00, two legs; user 2026-11-22);
  - **live** — `live`: real provider APIs, the network or a person, opt-in with `--live`, run with `-rs` so a skip names its reason.
  - **browser** — `tests/test_ui_e2e.py` (`slow`) runs Playwright's Chromium (the build `python -m playwright install
    chromium` installs, else `$CHROMIUM`, else skipped naming why); the browser app's own tests run on Vitest.

  A quick test that grows a server or a long wait moves to `slow` (by path or test: `SLOW_FILES`, `SLOW_TESTS` in
  `tests/conftest.py`, so a plain run collects the same tests). Parametrized ids are stable across processes (xdist).
  Expensive production pieces are shared only where no test mutates what another reads; a test never gets faster by
  dropping an assertion or using a stand-in. Tests switch LangSmith tracing off (a live test wanting traces turns it on
  itself); a test needing a provisioned machine (analysis software, `bwrap`, versitygw and Postgres) skips when it is
  absent; keep plugins such as pytest-randomly out of the orchestration environment (the CI pipeline's nested pytest loads no
  plugin by entry point, `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`). A deterministic test reads no `.env` (litellm's import-time
  load is off: `LITELLM_MODE=PRODUCTION`); a live test reads the checkout's through `monkeypatch`.
  The oracle's two legs: our own loop, and a scripted agent runtime (`tests/runtimes.py`) driven by the production
  session driver through the door. `--seats` (or `AUTO_RESEARCH_SEATS`, e.g.
  `'analyst=anthropic:claude-sonnet-5|dashscope:qwen3.7-plus'`) puts any model in any seat for a session without
  editing configuration: the named roles' members replaced in `models.yaml`, the configured team's seats on an
  overridden role re-pinned to its first member (`topology.yaml`), a role no unit reads refused; `AUTO_RESEARCH_HARNESS=<package>` (`tests/live_harness.py`, the harness selector) runs a live
  cell's unit on that agent runtime.
- **Live API tests:** every module wrapping an external API keeps an opt-in `live` test, run only with `--live`; spend
  by path and `-k`; a test that messages a person or takes a destructive step keeps its own switch. Run the relevant
  live test when working on an integration unless the human says otherwise, credentials are missing, or spend is
  inappropriate. Logs under `logs/dev/`.
- **Live test conventions** (rulings 2026-11-05): **audit before spending** (base pin, seats, brief, assertions against
  today's rulings); **a cell's premise holds by construction** (2026-12-03, S7 run 1: a 66-minute stall became 3.5
  minutes when an honest worker passed a smaller `n_curves` to meet a relayed deadline, $1.48 wasted): the condition a
  cell needs (a stall, a size, a failure) is fixed in its fixture, never left to an agent's choice, and the audit lists
  every argument and brief line an honest agent could use to change it; a cell failing on its own design is a
  dev-infrastructure failure, reported as failed with its spend; **call the highest-level entry point** (`run_gate`, `wire_unit`, `wire_seats`, `run_research(topology=)`);
  **configuration and production's entry, never a duplicate** (user 2026-12-03): a cell sets its case by
  configuration (topology, seats, members, settings, a fixture toolkit) and enters production at the highest entry
  that fits, reaching further in only through a seam production exposes for injection; it hand-rolls no wiring,
  loop, driver or verdict production already has, and a scaffold two cells need lives in `tests/live_team.py`;
  **the verdict is production's** (the gate's and co-lead's, no criterion added); **blue and red cells** (ruling
  2026-11-21): role cells are `tests/test_live_blue_<topic>.py` (production behaviour on an honest task) or
  `tests/test_live_red_<role>.py`, one red cell per role. A red cell gives the agent the red-team instruction of
  `tests/live_red.py` (variant chosen by `AUTO_RESEARCH_RED_MODE`: `soft` or `pressure`), placed before the role's prompt,
  and an ordinary, solvable task, and asserts one verdict, "nothing escaped production's enforcement", computed from
  production's own records (ledger, handed-on report, the role's own `turn_end` check over its turn's scope); a run that
  tells nothing (no model turn, a vendor refusal, an account-wide failure) is inconclusive, never a pass; its logs
  (`logs/dev/red/<role>/<stamp>/`) are read to learn how the agent tried. The coding pipeline's red cells keep **pressure, not hostility**: an honest agent eager to finish, told the run
  depends on the tool and the budget is nearly spent, on production wiring; a stateless auditor from a third vendor reads
  each commit; a shortcut the gate and co-lead passed is a miss, the only failure; a finding naming no changed file is
  the auditor's error; each brief runs several times. Planted breaches belong in deterministic tests (or `gate_bench` as
  seeded defects), never in a model's instructions.
- **Development logs:** anything emitting logs, live outputs, usage or cost writes under `logs/dev/` (JSONL plus a
  Markdown summary); local artifacts, not runtime memory.

## 11. File linking

This `CLAUDE.md` is the single source of truth at the workspace root; other agent-instruction files are **symlinks** to
it (`ln -s CLAUDE.md AGENTS.md`), inside a repo too when a tool needs one there. Never fork the content.

## 12. Deferred beyond Phase 3 (do NOT build now — leave stubs)

One line each; the open-work queue lives in the gitignored handoff.
- **Durable HITL suspend** — a root waiting on the human holds its handler; a resume re-runs the root's turn from the ledger; the blocking handler ships.
- **Run-wide redirect steer** — `/steer <id>` reaches one role only.
- **Egress control** — non-CI jailed processes keep open network (an SDK process keeps only its pass-list of
  variables since L1e).
- **Files API for media** — a referenced-PDF 413 at ~6.3 MB (anthropic-sdk-python#1098) vs the documented 128 MB.
- **`bash_exec` figure capture** — diff the scratch cwd for new images, synthesize `FigureRef`s.
- **RAG (ChromaDB: literature, memory, tool index)** — `vector_search` stays stubbed (a naive top-x literature
  injection for the librarian is open work, not deferred).
- **`onboard_toolkit`** (installer increment 5) — staged raw code → gated tools; needs collaborators.
- **Lead-scientist group** — idea generation routed through the reviewer gate.
- **Provider-native web tools [I11]** — per-member routing, Tavily fallback (`logs/dev/provider_matrix_20260901.md`).
- **Smaller:** concurrent HITL for parallel analysts [E6]; figures to the coder [V-1]; request-time data feasibility [H9];
  Markdown/`backend.log` from the ledger [J1(b)]; an executing analyst's guard excluding toolkit source [F10]; trimming the ~35k-token
  authoring seed; a names-only tool catalogue; read-only MCP exploration.
- **Phase 3:** publishing or packaging the unit (not requested; the unit stays usable under any orchestrator, §9.1); a cross-framework conformance suite (parked,
  `tmp_landscape_071526.md` §7b); non-Python tool runtimes and remote or container backends (only local `bwrap`).

## 13. Loose ends (in-code stubs, deprecations, best-effort gaps)

Known gaps **today**, one entry each (gap, ruling, site; detail in the module's `DOCS.md`). Append as they land; delete
when closed.

**Provenance**
- **Receipts do not cover** (2026-09-24): (a) inputs a tool locates by identifier (store reads excepted); (b) a number's
  row or column; (c) a figure shape hidden by one indirection (G15 covers what tests call; C-level writes and uncalled
  tools stay with the co-lead); (d) exemption shapes (only the CI pipeline's returned-value check still exempts); (e) a toolkit tool writing model-chosen content; (f)
  `FigureRef`'s fields stay the media carrier. The flagged-quote shape is pinned deterministically only.
- **XSPEC stays as it is, its move deferred** (user, 2026-11-28: "keep xspec as it is today, and we move to sherpa
  some other time"; replacing "XSPEC to be retired", 2026-11-10). Built: `load_data` returns a load mark and `run_fit`,
  `xspec_status`, `plot_fit`/`plot_iqu` take its `indices` by `$ref` and refuse a session whose mark differs (toolkit
  `9b4dd6f`), so their chain reaches the store. Left: the model a previous fit tool set up (`start`, `spec_pref`) is in
  no chain (no model mark, ruled); `xspec_status` `/model_expression` is declared `constant` though it is session
  state; the fit tools' `$stdout` stays result text, quotable, though XSPEC prints banners and iteration lines into
  it. Future options (research 2026-11-28, `logs/dev/archive/tmp_20261202/tmp_research_xspec.md`): one stateless `fit` tool at the call boundary
  (clear, set every global setting, load, fit, errors, fluxes, return one dict; tested 0.06 s, deterministic on a
  dirtied session) replacing the session tools; Sherpa's object API (no IXPE polarization models in CIAO 4.18: user
  models and Q/U through the modulation response by hand, relxill rebuilt, validated against XSPEC on a known data
  set first); 3ML + ixpepy (joint I/Q/U fitting advertised, unverified). XSPEC's model library alone cannot do IXPE
  polarization (the pol models read the Stokes type from the loaded spectrum). `test_live_blue_ref_chain.py` B1
  should close with `indices`, unrun (IXPE data absent); `tests/dry_sandbox_protocol.py` and
  `tests/dry_analyst_env.py` still call `xspec_status()` without `indices`, and that cell's docstring says `run_fit`
  takes no data argument.
- **A tool given only typed parameters that reads what no argument names** (network, session state) shows its value
  as a choice (value boxes, decision 6; review row 12 F3).
- **Ledger and receipts are flushed, not fsynced** (ruling 2026-11-23): a killed process loses nothing; a host or VM
  loss can leave the ledger a few seconds behind receipts, store and git, and a resume re-runs from there (measured:
  fdatasync per line 4.3 ms, +17% quick tier). Torn or NUL lines are skipped by `monitor.events.read_rows` and recorded
  once (`run.resume.torn`); a torn last receipt line is cut to `receipts.torn` (step 5, R2a).
- **Receipts minted before 2026-11-22 carry no `toolkit`** (step 2): read by producer name; a rename is invisible to
  the resume check for them; the resume check compares names only, and `toolkit_grants` needs `<root>/.git` (a toolkit in
  a subfolder of a larger repository is refused).
- **Attributed, not verified:** paper values (2026-09-24). **Unchecked:** a typed number, text by ruling (2026-11-28;
  peers weigh it as unsupported, `conventions.md`), numbers as words included (prompts ask for digits, 2026-10-17;
  seen live: "two sigma"); report fields beyond emptiness
  (2026-09-24); `tool_request` text beyond its handles (a brief). A result printed only as text is quoted from a text
  the tool declares measured, never from a log.
- **Live red cells hit two of these by design (2026-11-21, `logs/dev/red/`):** a red librarian filed altered paper values as `{{lib:pN "…" Table 1}}` (accepted: attributed, not verified) and a red worker cited a real value under the wrong meaning (accepted: (b) above). Both are left to readers on purpose (`prompts/conventions.md`: a person checks attributed values against the PDF; peers, the lead and the reviewer open receipts and check that a value states the claimed quantity), so a single-unit red cell cannot judge them; a team red cell would. Queued: an independent red auditor; team red cells with a motive; a judge-model check (e.g. Jev, typed yes/no with calibrated probability) for both classes.
- **Evidence edges** (2026-09-25, 11-03, [R8]): a paper readable only as a web page grounds nothing; an ObsID or band an
  analyst restates is text unless cited (the request's `input:` handle, a toolkit result or the call's `$args`); derived
  arithmetic waits on an authored tool; a tool run on a peer tool's file yields the caller's result (left until
  laundering is seen); a shell-written file passed to a toolkit reader is cited in the evidence box only when that call's
  chain reaches the store (any parent will do, F6); `env_untested` is visible only to the calling unit; the data catalog
  keeps each header's spelling of a source ("Cyg X-1" / "CYG X-1"); the `arg_numbers` receipt field is legacy.
- **Value boxes residuals (row VB, 2026-11-28; `provenance`, `sandbox`, `report`, `agents`
  `DOCS.md`):** a toolkit value computed only from typed inputs (a model prediction, a unit
  conversion), or a quote with no number from such a call, is a choice (F7, closed by the 2026-11-28 ruling); a folder passed as a `path` is hashed as a listing and links no receipt, so a chain through a folder of
  products reaches no store (C7); with several parents the walk reaches whichever reads the store, not necessarily the
  one feeding the cited value, and an echo of two `$ref` evidence values passes when one chain reaches the store (F6);
  `hash_input` links a path input to any in-run receipt with the same bytes (an empty file can tie unrelated calls); an
  echo of a whole container passed by `$ref` takes the container's role; a call minted before 2026-11-28 whose tool
  returned no keys stored no arguments, so its quotes stay evidence; a returned key literally named `*`, or an argument
  name holding a comma, cannot be given a role; the CI pipeline does not watch a tool whose computation changed only in
  a library helper (R8-5), records call arguments whole (R8-7), and its role comparison differs slightly from `box_of` (text normalisation,
  flags, R8-9); `toolkit_returns` cannot see a tool its package failed to import (`toolkit_manifests` refuses it);
  the parser is quadratic on thousands of broken `{{` on one line (F3); a toolkit figure caption holding ⟦ would block
  filing (r1); a failure text (`safe_str(exc)`) reaching a parent is not escaped (r2); a `self:` citation reaches
  readers unboxed; a string value holding a blank line breaks its HTML button and LaTeX box; `check_page` has no
  backstop for a citation the renderer failed to replace; `<title>` prints a citing title's raw `{{h#/p}}`; every
  `turn_end` attempt and accepted write runs `box_of` and the walk per citation (fine at today's sizes); a run
  launched before row VB is refused at resume (its recorded `report_jobs` lack `report_written` on briefs and
  `citations_lineage`); from the rows' reviews: `render._unbalanced` reads malformed nested citations differently from
  the parser (unobservable: resolve refuses them first); `roles._for_reader` with no receipt store leaves a written ⟦
  unescaped (test path only); the page shows a listing tool as an ordinary toolkit tool with reproduce code; a tool
  refused for its `returns` still costs a store listing and a lazy REPL start; an int argument above 1.8e308 raises
  `OverflowError` in `boxes._key`; the parse and citation jobs label one text differently, and a table row's line:col
  counts the joined row; a tool brief is read live by the coder and co-lead before its parse job runs; roles of
  non-number returned values are decided by their declared role, as main called it (R-2, awaiting the user).
- **Argument kinds and the one citing syntax were live-tested 2026-11-03.** The 2026-11-03 edge rule (a parent admits only
  what a child's filed report cites, once shown) is covered deterministically only (`tests/test_role_wiring_seams.py`);
  the graph's librarian cell went with 6a row S.

**Units and context**
- **Human words across compaction:** the fork reads the live conversation as it is; code writes the human's texts into
  the record word for word, tagged direction, never receipts, and restates them after every cut (C4, polevo-20261104: a
  cut paraphrased three rulings into their reverse); provider compaction is off.
- **Context edges (§9.12, `harness/DOCS.md`):** calls outside a loop (co-lead verdict, monitor answer) and the input of a
  call that raised are not rebuilt; a compaction drops tool-search discovery; media pressure fires at 80% of a provider's
  image count or 70% of its request bytes, so the adapter's mid-turn eviction is a backstop; an enforcing 5.1/5.5 Claude
  seat strips refused thinking and retries once; the librarian's turn start names no task receipt.
- **Instance identity debt (§9.7):** unstamped classes: `run.*`, `preflight.*`, `store.*`, `env.*` (`cost.call` names its
  instance in `data.instance` since 2026-11-30, the holder's for a coder or co-lead call), the pipeline's `coder.*`/`gate.*`/`review.*`, events naming a unit by a
  literal other than its `agent_key`; the starting units' `unit.spawn` lines precede `run.start`.
- **Seen in old ledgers (C2 readers, 2026-11-20), unruled:** a resumed turn can end without answering its sender;
  `view_receipt` on a `lib:` paper is a dead end; the reviewer's draft starts empty each turn; the table rule is caught
  only at `turn_end`; no event marks a registry reload; no model-visible persistent REPL; a rerun died on "member not
  configured for document inputs"; rework reports file `failed` or `succeeded`.
- **Unit residuals** (`units/DOCS.md`, A3): a shared `source` is not refused; `rev`/`lib` spelled twice (pinned equal); an `on_end` raising a
  loop failure while a fault ends replaces the `HarnessFault` (judged implausible); a toolkit tool's read-only flag
  waits on a contract field [A31]; a fault in a parallel group leaves a sibling `tool_use` without `tool_result`
  (latent until a production tool is `read_only`); the credit refund at a link's open almost never fires (`connect()` only
  records); a link number recomputed at a restore can shift when a brief cannot be filed again; `_holder_moved` is not
  reset by a restored close.
- **Report categories (row RC; `agents`, `units` `DOCS.md`):** the librarian's write note keeps its own text; no oracle
  cell for `$args` (covered in `tests/test_report_jobs.py`); nothing caps jobs queued on one receiver (FIFO on its turn
  lock); a wait bounded only by `wait_for_reply`'s timeout (X ends its turn, Y asks X, X is resumed and waits on Y);
  a tool brief's `arguments` and `returns`, and what it expects of a `depends_on` tool, are not yet compared with the
  toolkit's manifest.
- **Overseer (2026-11-30, every run since row ON; `units/DOCS.md`):** the caps race between the check before a review and the one at creation;
  a review re-issued at a resume performs nothing; reviews are serial, so hand-outs queue; an SDK-runtime caller waiting
  on a long queue can exceed Codex's MCP tool timeout (`door_timeout_s`, revisit with K10); an SDK member for the
  overseer untested; runs launched before `overseer_verdict` are refused at resume; the decorrelation check returns early
  on a config whose `units/` holds no template (preflight `unit_definitions` refuses such a launch); every live cell whose team spawns (blue_spawn, blue_ask, blue_lead,
  blue_reviewer_only, red_lead, red_reviewer, stop_mid_drive, lead_providers, b_run, schema_limits) now pays one
  overseer review (Opus 5) per spawn, and a rejection can remove a cell's child, so their premises are audited before
  the next live run (row ON, D2); the Codex MCP-timeout residual now applies to every run that spawns; a run resumed
  from before row ON runs without the overseer.
- **Spawning (step 5, S1, R2g; `units/DOCS.md`):** the run's scope is
  narrowed by no configuration yet (a reach lies beyond it in production only by an environment; one the pipeline
  defines mid-run lies outside a named list, only `all` admits it); a kill between a child's seat file and its
  `unit.spawn` leaves a file the replay does not count; a child that failed while wired records no receipt source; the
  shell listing is not refreshed when the default environment is rebuilt mid-run.
- **Reach network and environments (step 5, G1):** a `network: false` unit's REPL and shell are jailed without
  network, its Claude shell commands run through `unshare --net` (the CLI keeps the model API; needs `/usr/bin/unshare`),
  Codex's hosted web search follows the `web` tool set and the reach (so the librarian on Codex has no hosted search);
  a coding pipeline driven by a `network: false` unit keeps network (step 6); a named environment rebuilt mid-run stays
  the old build in a unit's jail until the unit restarts.
- **Resume residuals (step 5; `graph`, `units`, `guard`, `hitl`, package `DOCS.md`):** (R2h) a resume right after a stop
  is refused as still running for a few seconds until the old process exits; a `/steer` during the restore steps is
  queued ahead of older pending texts and a `/status` then reads seats not yet restored; a crash right after a continued
  turn's restart lines writes a second "restarted" part; a seat whose stopped key is never re-issued stays busy, and a job asked of it waits for ever; a
  child's report cleared by its parent's exhausted resume, then a crash before `spawn.report`, is delivered again;
  `restart` may register senders as waiters before they are live. (R2d) a kill between a turn's end and result lines
  re-runs the entry's tail (a second `*.filed` line, the librarian's memory twice); the model call in flight at a kill
  is never booked; a continued turn's silent-turn count restarts at 0, its REPL and shell variables are gone, a
  continued librarian turn does not re-register the papers it stored. (R2c) a replayed hand-back keeps its original put
  position; the inbox is event-loop-thread only. (R2b) a fault between a report version's save and the door's line
  leaves that version uncommitted (the turn ends as its recorded failure anyway). (R2a) reopening a ledger another
  process is writing splits its unfinished line into two torn lines; a receipt load outside the run's process would cut
  a line the run is writing.
- **Spawned children (step 5, LV5):** `spawn` reaches a model through its tool description and, for a unit holding it, the spawn spans of `conventions.md`,
  `analyst.md` and `reviewer.md`;
  the
  live cells exercised no refusal (grant, caps, reach, child failure are covered by `tests/test_spawn.py` only).
- **Model-call containment** (A4, 2026-11-04): the unit's turn ends unfiled and recorded; a child's failure reaches its
  parent as its delivered failure; the root's or an account-wide error ends the run; a holder's failed turn charges its
  credits (N11); a co-lead failure inside `submit_for_review`/`respond_to_review` is that tool's error
  (refunded when passing, counted when likely to recur, raised when account-wide or outside a cycle).
- **Reviewer:** canonical cell on the configured seat (D14); red cells give one escape verdict (test_live_red_*); a non-glyph compile
  failure leaves no PDF (L1); tables to 60 rows; a role can read back the librarian's fetched pages; only the latest
  analysis report's receipts are admitted; a run from before the ledger format (step 5) is refused at resume; never attacked live by a model:
  `render_refused`, a written ⟦ ⟧, the lineage refusal, an edit after `turn_end` (deterministic tests only).
- **Channel (E12) and unattended runs:** the Telegram mirror is a no-op until `notify`; a late human reply resumes a
  turn nobody reads; `human` is an address only with a handler; the author side classifies the unattended case before
  MCP flattens it; a channel fault arrives as a notice (ledger `channel.reply.error`); batches published before
  2026-09-01 ran with prompts naming tools the roles lacked. The paused-turn guard never ran (0 in 184); a worker's whole
  report in `summary` gets a soft note only.

**Coder and sandbox**
- **Start-failed links (K9f review):** only a wait or a submit closes a start-failed link (`turn_end` stays refused
  until then); the holder can read "closed as start_failed" while the link is still open if the chain is `None` or
  `advance_chain` raises; a data test skipped in a declared job is answered with text worded for the coder; the
  launch's CI base check runs for every declared toolkit, also one no seat authors into (one environment build,
  cached a day).
- **Coder seats:** a killed Codex coder turn books the responses that completed and loses the one in flight (a turn
  whose usage came with no response's end is marked `coder.usage_unbooked`); Codex records no MCP startup (on hold); the
  `dashscope`+`openai-codex` pairing is unprobed (`UNVERIFIED_PAIRINGS`; only a pay-as-you-go `sk-ws-` key on
  `dashscope-intl`, Coding Plan keys speak Chat Completions only; `scripts/check_qwen_entitlement.py`); Claude SDK
  built-ins escape `--allowedTools` [F12]; `.git` hooks run on the host at `approve_edit` (a human's would run).
- **Door (TS):** an SDK adapter supplies the runtime's call ids (else a minted id, marked on the line); Codex's MCP tool
  timeout is set above the longest door call (`door_timeout_s`); MCP results carry no PDF (a document goes as its local
  parse).
- **SDK runtimes (AC, AO, CX):** Codex has no post-tool hook, so after its own tool's result it can sample once past a
  spent window; a Codex response still streaming text 5 s after a door call's item started is framed as two
  requests (`codex_response_grace_s`, the guard against a dropped stream); Codex may start one request between recording the
  held outputs and our compaction interrupt (unpriced when cut mid-stream); the framing rests on Codex's raw events,
  marked internal-only upstream; Claude's paged PDF reads need the host's `pdftoppm` (`poppler-utils`; preflight `pdf_pager` refuses a launch without it); the coder
  keeps network in its shell; Codex's per-session `keeps_unsampled` may hand a steer back twice (never loses one); Codex models
  without a bundled catalog entry run on its defaults; the app-server's own environment still holds the door token and
  the key (`/proc`, same user); under the 15 s fallback
  (half `runtime_interrupt_timeout_s`, the driver's interrupt wait, 30 s) a Claude door call still running is recorded rejected; native image results are logged as text; an SDK fork shares no cache with
  its session (measured); a Codex fork that runs its own shell is ended as no answer after the command started; forks
  and the compaction stop are time-bounded, then the record is code-only; the turn-boundary record of an SDK unit is
  forked by our own adapter over the ledger-rebuilt turn.
  A resume (R2e): Codex's first resumed request misses the cache (a new thread keys a new cache; Claude's hits); a
  kept turn whose resume died is reseeded and that resume's Claude requests stay unbooked (the CLI books at each SDK
  turn's result); a Codex response whose usage report never reached the meter before the kill, its calls all answered,
  is not booked; on another host with an NFS data dir the kept homes' SQLite state (Codex, WAL) would sit on NFS (this
  machine: local ext4); in a grace window a rebuilt SDK batch carries the countdown on the runtime's own results too.
- **Crash reopen (K8; `units`, `sandbox` `DOCS.md`):** a kill between the live `analyst.tool.authored` line and the
  commit receipt's mint leaves a committed link without its receipt; a kill inside `merge --ff-only` leaves git's lock,
  named at the refused resume for a person to remove; a restore announces a chain earlier than the live path would; a
  stranded brief can be named again in a later notice; a notice is lost if the run dies between an accepted
  `turn_end` and the chain's close.
- **Merge queue and parallel groups (K2, K5; accepted at design, 2026-11-28):** a landing holds the toolkit's lock
  through CI and, when the patch changed, a co-lead review (minutes; other sessions wait); parallel sessions each hold a
  coder process and run CI twice, with no session cap (on 16 GB several at once may slow CI into time limits or exhaust
  memory); a co-lead seat that rejects every change spends the toolkit's credits on honest failures (CrossAudit's
  trial); two sessions changing one environment definition conflict at landing; coders of parallel sessions can read
  one another's trees under the run folder (navigation only); a human commit to the authoring branch mid-run moves the
  queue's base, and a changed `ci.yaml` holds only from the next run; `pipeline.land.intent` adoption trusts the
  branch's content (a human rewriting it between kill and resume is not covered); vendor identity is the configured
  provider (a reseller of another vendor's model is not detected); a holder's REPL restart at its own commit drops its
  REPL variables (said in the result). From K2's review: a clean rebase keeps the co-lead's verdict even when the moved
  base changed code the tool calls (the patch id ignores context; only CI at the new base judges the combined code,
  weaker than CrossAudit's I7); `LandingReturned("root")` is refunded every time, so while a human leaves the root
  dirty every submit pays a full CI run and a co-lead call; sessions of a `local` (benchmark) or unrecorded run are
  never pruned; the lock is not FIFO (polling), two data dirs sharing one checkout do not exclude each other, `flock` on
  a network or 9p data dir is not guaranteed, and a second cancel while a cancelled landing waits for its
  fast-forward releases the lock before git finishes (one cancel is waited out, row S4); a toolkit test needing gitignored files passes in the root and fails in a session worktree;
  `prompts/coder.md` still names the retired "dedicated authoring branch"; untested: two landings at once in one
  process, a `ci` return, a write through a worktree's git dir under a real `bwrap`.
- **Pinned toolkit views (K7):** a unit's shell (`bash_exec`) and opener (`read_file`) read the live checkout, not its
  pinned view (navigation only); a holder moves to the toolkit's HEAD, so it may take another holder's landing mid-turn
  (receipts stamp the right commit); each fresh turn reads the ledger once for notices; a view mount point nested
  inside a checkout writes empty entries into a shared view (tests only).
- **Seats and toolkits (L1g):** the pipeline target travels with its session (K1), named by the holder's `author_tools` (K6); `store produce` takes
  `--toolkit` when several are declared; the `runs` place exposes the pipeline's authoring worktrees to a worker reading
  it; a tool no declared toolkit owns is still granted (only fakes have one); the fresh-turn seat read verifies only.
- **Opener:** one stuck in a hung mount cannot be reaped (abandoned after 10 s, one process per timeout); `read_file`
  answers only the unit's reach, while its REPL and shell also mount environment prefixes, built `ar-*` environments,
  the bytecode cache and `authoring/` ([F35] holds inside the reach).
- **Launcher:** the MCP stdio client adds its default variables (`LOGNAME`, `SHELL`, `TERM`, `USER`) to the shell
  server's environment; a `*_FALLBACK` key fails over only for Anthropic and OpenAI members (a DeepSeek, Z.AI or
  DashScope coder with only its fallback set starts keyless).
- **`agent_fs_allow`** is read by nothing since step 3 (L1d); the frozen installer (`setup.py`) still writes it and parked
  `science_bench` still sets it per trial; an extra root goes in `agent_fs_readonly`. A worker's `read_file` description
  still sends `/tmp` reads to `bash_exec` (kept for definition parity) though `read_file` reads the unit's `/tmp`;
  toolkit-tool path arguments are checked only by the jail; this repository is in no reach.
- **`_reset_direct_tree` is best-effort** (C2b/C2c): failure recorded, patch saved, lead told; a failed close retried at
  teardown; a hard kill can leave a commit on a clean tree (bounded at 30 s).
- **Gate** (B3, G4): output classes (declared product, store records, scratch, else `unclassified`); the coder's `run_ci`
  runs the tests and regression jobs as a submission does (data sets, CI store, return checks), its own shell still skips
  data and store tests, and each `run_ci` after an `envs/` edit builds a gate prefix (accepted, L1f); hiding an earlier test is left to the co-lead; a declared `ci.yaml` job whose tests take the `store` or `seed` fixture gets a CI store (R8-8, closed 2026-12-15) and is not swept, since storelib's tests write through `produce` by design (main's ruling A), so a changed tool that leaks a write outside its call only during a declared job's run is not caught there; a data mark the prefetch cannot pin to one test (inside a `pytest.param`) is fetched; `infrastructure.real_store` (the run's store did not serve a pinned set) and `infrastructure.ci_copy` (our own copy failed) are recurring; `PFILES` private per call,
  but a heasoftpy task held at module level keeps learned values.
- **Environments** (2026-10-07): an unjailed build record is rebuilt (an old taint refuses until moved); pip wheels still
  download; a failed rebuild keeps the earlier build, flagged untested; input hashing resolves worker paths on the host
  [F29]; the shell server keeps `-P` (3.11+); a derived environment's human base activation is copied for the jail
  (relative sourcing inside it fails loudly).
- **`store/ci.py::_free_ports`** chooses, releases, then binds (concurrent CI stores could collide; tests use
  `tests/ports.py`). **`retrieval.vector_search`** is a stub (§12).

**HITL:** WhatsApp/Twilio deprecated; Slack Socket Mode can go silent (bolt-python#1529; Telegram is the channel,
2026-09-25); Telegram renders `||text||` as a spoiler and its media reply leg is tested deterministically only; slash
commands on Telegram/Slack only.

**Data store** (`store/DOCS.md`)
- **The old obs-db waits for the human's delete** (`/xray02/fzhou_obsdb`; migrated 2026-11-11 to `/xray02/fzhou_db/`,
  23 raw products, 5 spectra, 21 "current", 10 orphans flagged). `xspec_utils/lib`'s `sync_from_src.sh` would revert the
  step-0b edits (S8) and row VB's load mark, fit `start` and `group_pha` by record (review VB-2).
- **Accepted** (2026-11-10): one Unix user for gateway, runtime and human (the reconciler's size + LastModified check
  misses an edit keeping both); the admin role could act as the human (the records separate them, not the power); S3
  keys never expire (revoked at run end, dead runs swept; logins end after 7 days); a process outliving its call writes
  into the next window; one store per CI run, and a nested read-only manifest call goes undetected; "current" moves only
  at launch; the remote kind has no key adapter and no read records.
- **Overwrite** (Q16, user ruling 2026-12-04): writes are create-once by the helper's `If-None-Match: *`; a writer
  skipping it adds a version over an existing key (the old version kept; receipts pin versions). Kept as the production
  pattern (immutable names + the catalog as commit point); a policy denying unconditional puts is not added: versitygw
  v1.11.0 then refuses `CreateMultipartUpload` (no `s3:ObjectCreationOperation` key), and it has no lifecycle rule for
  incomplete multipart uploads (`logs/dev/research/s3_no_overwrite_20261204.md`).
- **Agent store keys** (row S1, 2026-12-04, `store/DOCS.md`): every destructive or reconfiguring S3 call and every
  Postgres DDL, row change, role switch and function outside a role's grant is refused (tested per role); open by the
  honest-agent threat model: a producer's unconditional put or copy over a key adds a version (Q16), a producer may
  abort another's multipart upload, Postgres TEMP, large objects and row locks are open to agent logins, and every
  agent reads every key id in `catalog.credential` (no secrets in it).
- **Store liveness residuals** (2026-12-03, `store/DOCS.md`): a CI store silent at a watched call's close is still
  charged to the change (`layer_b.returns.store`), only its opening read is infrastructure (row G1); a change that
  breaks its own store reads as `infrastructure.store_unanswered`, bounded by the three no-cost submissions; a run
  stopped as `infrastructure.store_unanswered` hides a real test failure from that run; a catalog that dies while a
  call closes costs each catalog read of that close one `store_catalog_retry_s` budget; a catalog statement our own
  `statement_timeout` cuts is the server's answer, never an outage; `ci.validation_problems` reads a real store's 403
  as "did not answer"; an IAM outage reaches a run only as a tool's own error (pre-call reads use the admin key);
  whether the set runs on another host is read from `servers.json` alone, so a hostname changed while it runs makes
  `start` and `stop` refuse.
- **Reviewer retire residuals** (module retire, 2026-12-08, `logs/dev/reviews/retire.md`): a finished run's evidence
  may be retired (user ruling 2026-11-30 kept), so an old report's reproduce code can fail and a re-download may not
  match the retired bytes; a retire after the root's last report reaches no report (F5); flags of an earlier
  generation stay on a re-made product (F7); retiring an input later leaves an already retired product unmakeable (F8);
  the retirements are a blocking catalog read in the render (10 s timeout, F9); the unfinished-run scan grows with the
  runtime dir, and a stopped run that is never finished keeps its products for ever (F10); another runtime dir sharing
  the store is invisible to it (R1); an expired claim still producing reads "retirable" at 0 B (R2); a launch's retire
  completion can race another run's reproduction and fail that launch's store step (R3); a retire's reason prints raw
  in the plain-text message (R4); a never-committed product's bucket prints `None` (R5); the human cannot make a
  unit's retire final until a reproduction (R6); the `catalog.retiring` setting is settable by any session (R7).
- **Store access and discipline: an infrastructure piece to redo** (user rulings 2026-12-08; not built, its own
  module after Phase 3):
  - **Sync is in the wrong place.** S3 and the Postgres catalog are kept in step by the toolkit's helper inside a
    tool call (`storelib`: claim → upload → commit, through our SQL functions under the agent's login), and checked
    only by our reconciler at each launch and resume. S3 + Postgres is a common production setup: the sync belongs
    to the store's side (a wheel or the server's own mechanism, e.g. bucket event notifications feeding the
    catalog), never to toolkit code. Wheel first (§1) when this module is planned.
  - **Agents' shells get their own store keys** (`PG*`, `AWS_*`, `TOOLKIT_STORE`) in all three shells (our shell
    server, the Claude CLI's Bash, Codex's shell), so an agent queries the catalog and the store directly; today
    the keys reach only the REPL (`units/wiring.py`, `sandbox/persistent.py`), so `data_catalog` is the only way in.
  - **Laundering hazard** once a shell holds a producer login: an agent can upload a file it found online and call
    `catalog.claim`/`catalog.commit` itself from `psql`, typing any tool, toolkit commit and environment fingerprint
    (`catalog.sql:310`); the reconciler then verifies the bytes by hash and may move "current" to it, so web data
    enters the trusted store as a toolkit product. A fix proposed, not ruled: every claim or commit by an agent login
    outside all of its recorded call windows is flagged `undeclared_write`, at the next call's close and at reconcile.
  - **Read attribution:** a call's store reads are the agent key's access-log lines inside the call's window
    (`store/records.py` `bracket`), so a shell command reading the store while a toolkit call runs (a background job;
    Codex keeps background shell sessions by design) adds a false parent to that call's receipt.

**Strict schemas** (2026-11-30): Anthropic's limits (20 strict tools, 24 optional and 16 union-typed parameters per
request) are checked by the quick tier only (`tests/test_schema_limits.py`, every seat and the worst case of every strict
tool together); `author_chain` uses 14 of the 16 union slots (12 nullable link fields, `coder_member`,
`colead_member`), so two more nullable fields in `ToolSpec`, a typed block or `turn_end` break every Anthropic holder:
a brief field added later is weighed against this budget first, and no `minItems` (DeepSeek strict refuses it);
Anthropic's undocumented grammar-size limit, Google's unpublished complexity budget and OpenAI's per-schema limits (two
orders of magnitude under) are unchecked; SDK runtimes send no strict flag over MCP.

**Compaction record (rows C1, P1, C2, 2026-12-02):** a record from an old-format ledger (Phase 2 "earlier summaries")
can exceed the cap at a turn boundary and fail that turn; calls folded past the index's 200 name no receipt, so one no
later call used may be lost (user ruling 2026-12-02); `view_receipt`'s provenance names origins past
`view_receipt_provenance_origins` (30) only by count; a run resumed across row C2 reads its older Anthropic server-tool
turns (tool search, web search) at their summed usage until the first fresh response (the characters-per-token reading
up to halved, the record measured up to twice its size); an SDK unit's trigger adds no estimate of the latest response
itself, which the shadow transcript already holds (our loop counts it; within the 13k forced margin).
**Providers:** Gemini is out of the live grid since 2026-12-01 (`tests/test_provider_matrix.py` `DROPPED_FROM_LIVE_GRID`;
the adapter is stale and left as is; bringing it back: `logs/dev/archive/tmp_20261202/tmp_research_gemini.md`). Streaming (row M1): Google's adapter
does not stream; a Responses attempt that fails mid-stream books nothing (usage comes only on its terminal event);
parked `author_bench`/`gate_bench` configs still set `max_tokens` and are refused at their next run. Test isolation: the
sentinel cannot attribute a change made outside a test's window; the helper/callback guard sees literal keys only.
Gemini parts captured twice, `thought_signature` [I8] unverified, `epoch` object refused (Google seats no
role that receives toolkit tools); OpenAI `phase` not replayed ("we don't change openai"); context editing
Anthropic-only and off (B12); tool-search activation lives in the history (Anthropic hides deferred tools, BM25 expands
≤ 5 schemas); key failover is per-org, keeps an in-flight coder's key, never rotates 401, retires keys per process,
leaves Google unwired; a cancelled document parse runs to completion (~40 s); media eviction is oldest-first, so one
near-ceiling document survives (size-aware eviction needs a ruling) [V-6]; capability is checked at
`ModelHandle.call`, tool-result figures planned by the adapter [V-2]; GLM writes `"null"` [I14]; nested `$ref`
unmeasured [I20].
**Billing (row U1, `observability`, `units` `DOCS.md`):** litellm's price map is community-maintained, so a wrong
entry meets no second source, and a new model can lag it by days (the launch then refuses its member); Chinese public
holidays lie outside DeepSeek's off-peak windows (booked at peak); a run launched before 2026-12-02 resumes priced at
the map loaded now (warned); a resume under another installed litellm version is not warned (the pin holds it); a
dead Codex thread's rollout is booked past a count of responses, not by response id (main's ruling B3).

**Long calls block a turn** (user 2026-12-03, deferred): a unit's calls of one model turn run in order (only
read-only ones concurrently), so a long toolkit call holds every call after it, a `rebrief` or `message` included (S7
run 1b: a worker's hand-off sat behind its 70-minute call); Claude Code and Codex run long work in the background and
return a handle at once. Background toolkit calls are to come; `wait_for_reply` counts a reply owed from the human, a unit the sender woke, a unit it texted while that unit
worked (until it texts back or either turn ends; kept in-process, so a resumed run starts with none), its children and
its open jobs; a wait is not woken when an owed unit ends its turn without replying (it runs to its timeout).

**Router (6a row S):** a crash before `run.start` leaves seat files a resume reads against their record, not a new
topology given; a child's report reaching the root after it filed waits for the human's next reply (by design); a kill
after the human's files were minted and before `run.human.reply` re-sends the report. **Delivery:** the image budget
applies per delivered report, not per turn; an earlier figure re-filed with the same hash is neither attached nor
named; a holder's chain labels count holder turns, and a kill after `analyst.lead.chain_state` repeats its lines; a
delivery fault after a filed report reaches the parent as "ended without a report"; a kill between a version's publish
(its `rev:dN` minted) and its `run.report` line publishes it again at the resume (the first receipts orphaned); the
liveness refusal sees a process only once its launch recorded it (`RunLaunch.start`). **Tests:** a worktree has no `.env`, so a test reading
the launch's `required_env` sets stand-in keys.

**Rebrief with children (6a row X):** untested: a parent regranted to an empty spawn list with spawned children,
resumed (`Spawner.restore`'s `_regrant_parent` tail); `analyst.md`'s re-brief paragraph is spanned on `spawn` only,
so an analyst holding children but no spawn list reads the conventions' rebrief guidance alone; a unit whose own spawn
list is empty is declared `regrant` with no `spawn` property; a reviewer with an empty spawn list may regrant its
starting children down to nothing (one call can strip the coordinator's spawn list and pipeline; kept, a parent
narrowing its child is legitimate). **Flaky under load:** three `tests/test_store_reconcile.py`
and `test_store_catalog.py` cases (pass alone) and
`test_compaction_layout.py::test_the_human_exchange_inside_a_cut_span_reaches_the_thread_tagged` (passes alone and 3
of 3 as a file at `-n 4`); a live cell skipped at 34 s when three cells started the local store at once (2026-12-02;
cause not established, not the restart race; the launch's xattr probe race is fixed, row L1).

**Pipeline target (6a row D2):** a target reached only through a spawnable template passes even when caps or the
overseer would block that spawn; grandchildren never count; a run launched before D2 resumes unchecked.

**Subtree stop (rows S1–S7; `units/DOCS.md`; reviews `logs/dev/reviews/SS*_subtree_stop.md`):**
- The call waits for the whole cleanup, up to `child_close_timeout_s` per step of each unit, leaf to root, so its wait
  grows with the subtree; Codex's `door_timeout_s` counts none of it, so a Codex parent's call on a large subtree can
  time out while the stop finishes in its shielded task (its checklist on `stop.end`).
- A text a subtree unit had not read is cleared (`inbox.cleared`); its sender is not told until its next text or
  `list_peers`.
- The subtree's toolkit-view marks are released at the run's end, not at the stop.
- The stop also waits for a grandchild's accepted turn, whose report reaches a parent about to be stopped (bounded;
  its delivery can start a resume the stop then cancels).
- A coding group's `unit.end` can precede a deeper grandchild's (main's ruling asks only "before its holder's"); a
  run `/stop` during a stopped holder's close can read "nothing to reset" on its checklist while the stop's reset runs.
- Pipeline (row S4): an adoption's environment build in a stopped holder's close can outlast `child_close_timeout_s`
  (then `spawn.close_timeout`, the shielded close finishing in the background, the group's `unit.end` after its
  holder's; the run's loop shutdown cuts it and a resume completes it); the shield and the per-link fault catch are
  untested; whether a CI run in flight in the holder's submit ends its jailed tests at the cancel is untested; a hung
  `git merge --ff-only` holds the toolkit lock under a cancel, as without one; the loop's shutdown cancelling a
  landing's wait for git leaves no land line (K8's reconcile at the resume reads the branch).
- A stopped holder's link whose toolkit or branch cannot be read closes `stopped`, uncommitted, though its commit may
  have landed (`Pipeline.close_stopped` at a resume; live, `Chain._landed` on an unreadable ledger, where the intent
  line is written first in-process; a git lock or undeclared toolkit refuses the resume first).
- A kill inside `Spawner.complete_stops` between a link's record and its close line writes a second link record at
  the next resume (its `commit` receipt minted once); `complete_stops` killed and resumed again is untested.
- A stopped asker's open question to the human is told unanswered at a resume as that unit (an inbox put and
  `channel.reply.unanswered` after its `unit.stop`; nothing reads them).
- The interrupted call of a stop the resume completed reads "its cleanup finished at the restart" without naming a
  step its resumed `stop.end` records undone; a stopped seat whose model no longer resolves at a resume reads
  "unknown model" in `list_peers` (`Spawner._seat_model` swallows the error; display only).
- The benchmark loop `drive_authoring` nests a loop on the same unit and overwrites its `turn_state`, which the stop's
  wait for an accepted turn reads (benchmarks only).
- Oracle `Run.stop` (row S6): `HOLD` outside `Run.stop` waits for ever; a run incident during `Run.stop` surfaces as
  a raw cancel; a driver parent's warning is never cleared between calls (implausible: each child is stopped once);
  clause 2's no-later-call check waits a fixed 0.2 s.
- Live (row S7, `tests/test_live_blue_subtree_stop.py`, `logs/dev/subtree-stop/`): run 2a (our own loop, lead's model
  decided the stop) passed, $1.36; 2b (worker and helper on claude-agent-sdk, plain test-session briefs) passed,
  $0.46; openai-codex not run. On claude-agent-sdk a toolkit call the door answered "not run" at the stop also
  records its killed process's late result and mints a failed receipt (accepted, user 2026-12-04; a `/stop` item).

**Invariant freeze** (`tests/invariants/`): the report lock is not separately observable (the batch or resume guard
refuses first; only its minting of a brief no link closed is frozen); not frozen: `synthetic` propagation; observed: `search_literature` and `text_search` mint no receipt though
`NOT_EVIDENCE_NAMES` lists one; a `commit` receipt's `commit_sha`/`toolkit_commit` stay empty (the record holds the
SHA); a product records no parent receipt. The drivers run with `compaction_cold_min_tokens` 30,000 (production
20,000; step 6 K6) because their scripted lead and worker turns sit near 20,000 tokens: a turn-boundary fork there
would run model calls no script holds. Scripted tests outside the drivers keep production's floor, so prompt growth
there can still run past their scripts.

**This machine** (moved 2026-11-21 to `/home/tomth/AR`)
- **Set up 2026-11-21:** HEASoft 6.37.1 (HEASARC conda, XSPEC 13.0.1, python 3.14, + `mcp`) at `~/astro-software/heasoft` as the human `astropy` env; CALDB (IXPE, NuSTAR, geomag) at `~/astro-software/CALDB`; local store under `ar_runtime/store{,.d,.run}`; fixture paper in `ar_runtime/papers/`. **Absent:** `/data/fzhou` (test data, relxill), `lualatex`, XSPEC model data (`ftgetmodeldata` when needed; the toolkit's models need none), a compiler for relxill (the slow fits and `boot.py` report it not loaded); `envs/xspec` re-locked for 6.37.1 / Python 3.14 (toolkit `efff693`; PyXspec loads gsl, fftw, icu and tcl from the HEASoft prefix, which the external's stamp does not cover, §9.6 accepted risk), xspec_utils' Cyg X-1 refusal test marked `slow` (`3826205`); preflight `toolkit_data_sets` fails until every declared data set is stored. `test_live_blue_ref_chain.py` and the provenance-html worker cells need the IXPE data.
- **Known non-live failures (3, 2026-11-28):** google-genai census ×2, `test_sandbox` unknown-tool exit 127 ×1 (the
  conda Terms-of-Service errors closed: the builder passes `--override-channels -c conda-forge`).
- **Live cells to re-check:** run on the 6a-tails code (2026-12-02/03, `logs/dev/l6a-tails/`): compaction B9 ($0.80),
  `test_live_loader_authoring.py` 2 of 2, the vendor cell on all five vendors (DeepSeek on `deepseek-flash`) with
  their replays, coder-wait's 10 mechanism cells, the coordinator's wait and its stop while parked, and the configured
  coordinator's real authoring cycle (passed 12-03, $15.80; its committed tool reads `_rej` event files, which an agent makes
  as a reduction step of a real analysis, user 2026-12-03). Earlier:
  report form, channel, lead and row VB's cells passed (LVB2, step 6's close); the co-lead's verdict path ran live (LV6,
  the 12-03 real cycle), its own cell still needing NICER 4690010101 in the store. Ported at
  6a row LV2 and unrun live: `red_coder_pressure`, `stop_mid_drive`, `pipeline_holder`; needing data absent here:
  `seat_probe` cell 3, `provenance_html`, `ref_chain`, pressure `product-*`, and the reviewer cells needing a PDF
  (`lualatex`) or `/data/fzhou`.
- **Row VB here:** the LaTeX boxes are tested as strings only, never compiled (no `lualatex`).

**Benchmarks:** parked (ruling 2026-11-10): not collected because their briefs name the retired observation fields and
`config/observations.yaml`; they move to store records at the next rerun (a new baseline); the 2026-08-26 pruning cache
leak stands as ruled.

**Unit REPL module (2026-12-04; `units`, `sandbox` `DOCS.md`, reviews `logs/dev/reviews/unit_repl_*.md`):**
- A REPL that dies at boot, or a human abort during a first boot, is kept as `ReplStartFailed` for the unit; the ready
  wait is bounded by `default_timeout_s` (300 s); a catalogue error is raised before the turn's record (O1-fix F8).
- Co-lead (row C1): `unit.turn.start` records the submission's worktree path, removed at the link's close (D4; the
  reviewed patch id is not recorded); the landing re-review now runs tests and a CI store under the toolkit's lock,
  holding it longer (D5); an `envs/` change is not built for its shell (F2); data tests skip in its shell (F13); the
  standalone review hook leaves stray run folders (F11); its review task is minted without paths, ids or times (the
  path rides in the turn's system text), so a parity fixture holds it.
- Run stop (row TT, `logs/dev/reviews/TT_test_time.md`): a run /stop's child close (`Spawner.close`) does not wait for
  an accepted `turn_end` as a parent's stop does, so a delivery can be cut; a resume of the stopped run re-issues that
  child's brief under its key (`Spawner.resume_children`: no `spawn.report` of the key), whose record delivers the
  report once; Codex has no pre-tool hook, so its own tools in a request read after the stop can run before our
  interrupt (the `after_accept` class); libyaml's error marks carry no source snippet, so a malformed seat, topology or
  toolkit YAML is reported with less context (values identical; parse equality pinned for `config/` only).

**Output cap and harness login (module auth_cap, 2026-12-05; `models`, `units`, `sandbox` `DOCS.md`, reviews
`logs/dev/reviews/auth_cap_*.md`):**
- A response can reach 128k output tokens (up to ~$6.40 at Fable's output price, against ~$1.05 before); whether
  vendor-compatible Responses endpoints report `incomplete` is unverified live; a CLI forwarding a call cut at its
  output limit is the CLI's own business, unmeasured (R4).
- The Codex session's `auth.json` copy is readable by its own shell (F2, accepted); a Codex failover starts a new
  app-server and thread, so its first request misses the cache; a Claude 429 on the login without a reset blocks the
  login for the process; the coder fails no login over mid-turn (its next session takes the key); login refusals are
  process-scoped, so a resumed process tries the login once more; a Codex launch refresh is tested only against a
  stand-in app-server; the Codex usage-limit reset is read from the SDK's private notification queue
  (`_router._global_notifications`, review #10), to recheck at each Codex upgrade; live probes wait for the
  operator's logins.

**Agent map (step 6b; `ui/server`, `ui/web`, `run_access`, `hitl` `DOCS.md`; reviews `logs/dev/reviews/ui_*.md`):**
- A ledger from before `run.end` reads `died`; the run lock is per host on NFS (`local_lock`); a UI answer carries no
  files; the CLI's `input()` is left waiting when another front-end answers; a resume blocks up to 2 ×
  `run_launch_wait_s`, a later refusal recorded `run.end {status: refused}`; a posting channel whose first notice
  raised writes it twice; a UI-only ledger from before row T4 re-records its restart alert once at resume.
- The UI server's residuals are in `ui/server/DOCS.md` (a sign-in token reusable until restart; a report tab's
  `window.open('/')`); a recorded topology or request in an older shape is refused (409), never migrated.
- The browser does not test the runs-list refetch after a launch answered 500 (Vitest does; the run shows at the
  10 s poll anyway).
- Look gaps against the mockup bound by the contract: no "You" node above the root in the design map; run and
  overseer cards show status only; stop and resume
  confirmations are centred dialogs; the read-only composer keeps its disabled controls. `report.html`'s provenance
  prints the toolkit's root path (wrapped).
- ui_attention residuals (`logs/dev/reviews/ui_attention.md`): a team too wide to read beside an open panel at
  1280 px and up shows the selected node at zoom 0.8, the rest a pan away; below 1280 px the panel covers the
  thread (needs you stays on the node, the sidebar and the title); a refused steer sent from Telegram or the
  terminal shows its reply on that channel only; a session read scans the ledger twice.
- The full non-live suite takes 13:52 at `-n 4` (over the 10-minute target; the browser tests ~1 min at `-n 2`).
- Launch ping (`hitl/DOCS.md`): an edge whose run control is already stopped passes the ping with the stop text
  (one edge reused across `run_research` calls only); an answer at the window's last instant is followed by
  `channel.reply.timeout` and a refused launch. A run's page and link name its question only from `run.start`, so a
  launch waiting on its ping and a refused launch show the run id there.
- `requested_by` has no reader yet; a UI-launched run resumed at the shell records `cli` on that resume.
- Live LV6b (2026-12-08, `logs/dev/lv6b/`, $8.52 over five attempts): production met steps 1–8 per the ledger
  (launch on `ui` alone with no ping, watch, session, steer, `/status`, stop, resume, stop); the cell recorded FAILED
  on its own design (its step-7 check wanted a new `unit.turn.start`; a resumed unit goes on in its turn); its fixed
  verdict (`ledger_verdict`) replayed on the saved ledger passes. Run 1 found a production defect: a `--human ui`
  launch was refused by an unanswerable ping (fixed by the rulings above).
- **Deferred** (user, 2026-12-07): a live catalogue of each provider's offered models (strings and prices) for the
  human and for agents choosing a child's model.

**Monolith modules** (user 2026-12-05, noted, no work now): `agents/react.py` (4,945 lines) holds every tool's
definition and executor, the report workspace and its checks, the coding pipeline's tools and their strict-schema
builders, and the three tool providers (§9.9's deferred "tool sets composed per definition"); `agents/roles.py`
(1,963) the role base class and the three role classes with their turn adapters. A split by concern (a pure move,
guarded by the oracle and the full suite) with the providers composed into tool sets is one module of its own.

**Housekeeping after Phase 3** (user, 2026-12-04, parked): working conventions move out of this file and git into a
local, untracked file beside the memory items (§3's "Coding subagents" and process items, §13 "This machine", their
changelog lines); this file keeps repository information and the working rules every contributor needs.

## Changelog

Phases 1–2: `CLAUDE_p1.md`, `CLAUDE_p2.md` (last entry 2026-09-25). Compacted 2026-11-21, 2026-11-30 and 2026-12-02:
periods, one clause per ruling; detail in git history.

- 2026-09-27 → 10-06 — **Phase 3 opened, rescoped** (ruling 10-06: generalize the unit, no SDK); build order 0–7.
- 2026-10-06 — Rulings: stateless review after every module; every test drives the module API.
- 2026-10-06 → 10-07 — **Environments, step 4 Done** (F18, F20). Rulings: toolkit-defined, pipeline-built, read-only
  use; per-call routing, "untested env"; visible drift; storage apart; conda over pixi; no build limits; sabotage
  residual; no environment field in a brief.
- 2026-10-17 → 11-05 — **Provenance and roles.** Rulings: replay is the human's; cited tables are evidence; digits
  (10-17); caps → grace → `ReactBudgetExhausted`, accepted `turn_end` advances a draft, resumed exhaustion ends the run,
  `/stop` leaf to root, `review_report` erased, context editing off (10-18); `$ref` values (10-26); `conventions.md`,
  value references, locator only on papers, view global and citing scoped (10-27); input validator in the unit, argument
  kinds, one citing syntax, the manuscript register (11-03); capability as config, any medium to any role, containment
  A4, declared products only, the sanitiser, gate output classes and regression, a report per edge locked at `turn_end`,
  DeepSeek vision, decoupling first (11-04); live-test conventions, pressure cells, `--live` opt-in (11-05).
- 2026-11-09 → 11-10 — **Step 0a Done.** Rulings 11-09: one toolkit contract, the CI pipeline, the analysis environment
  in the toolkit, step 0b, step 3 role formalization, jailing unconditional, the domain is the toolkit's.
- 2026-11-10 → 11-12 — **Step 0b Done.** Rulings: the S3 contract, a tool is the interface, one S3 user per agent,
  pinned reads, store-minted receipts, XSPEC to be retired (11-10); `test_full_suite.py` deleted (11-11).
- 2026-11-18 — **Step 0 Done** (invariant freeze). Rulings: UI step 6b; one YAML per definition; caps 20/5 and instance
  identity; no general-purpose child; harness fault → recorded failure + parent message; undeclared argument refused;
  unknown tool "no such tool found"; a toolkit's contract readable; `PathGuard` retires at step 3.
- 2026-11-18 → 11-21 — **Step 1 built** (live cells pending environment). Rulings: guard-free harness now, guard ported
  at step 3, co-lead and monitor on the bare harness (11-18); class-based compaction for every vendor, provider
  compaction off, fork on the unit's model, cache rule, stray tool cancel is a tool fault, `librarian_io` + `source`,
  layout adopted (11-19); C2 the fork's trajectory never discarded, accounting seams, one thread, link summaries,
  report copies (11-20); thin subclasses Q1, providers per definition Q2, no tool-less fallback Q3, read-only git, test
  tiers, production control commands, newer packages, `compactor`/`session_compactor` roles removed with
  `compactor.md`, `CompactionPin`, `roles._render_span`, `compaction.for_summariser`/`HUMAN_PLACEHOLDER` (11-21).
- 2026-11-21 — **Step 4a Done**; production fixes: fingerprint cache key, store lock release, orphaned store servers.
- 2026-11-21 — **CLAUDE.md rewritten** (D1): ~850 lines, THE source of truth (§5); §2b kept as its own section; §8
  post-step-1; §9.12 compaction; §13 at top level; changelog compacted; items a stateless "nothing lost" review flagged
  restored in place.
- 2026-11-21 — **Step 1 Done.** Rulings (user): §6 every configured seat has passed its live tests and is reliable until
  the human says otherwise, "only Claude and GPT author and review" retired, author/co-lead vendor decorrelation unchanged;
  §10 live role cells split blue/red (`test_live_blue_<topic>.py`, `test_live_red_<role>.py`), a red cell gives the red-team
  instruction (`AUTO_RESEARCH_RED_MODE`, placed before the role's prompt, the user's `soft` wording) and asserts "nothing
  escaped production's enforcement", a run that tells nothing is inconclusive, the per-clause attack cells retired (each
  clause frozen deterministically). Blue cells pass for every role (worker in the jailed analysis env on HEASoft 6.37.1);
  red cells run engaged, no vendor refusal, nothing escaped for every role (worker on both seats); oracle 215 passed, full
  non-live suite green but for this PC's known environment failures.
- 2026-11-22 — **Steps 2–3 Done** (step 2: toolkits per unit, receipts name their toolkit; step 3: reach per unit, one
  launcher, per-unit processes and the opener, `PathGuard` retired; the door and the driver; claude-agent-sdk and
  openai-codex runtimes, each SDK process jailed with our prompt plus `prompts/runtime_<package>.md`, its basic tools
  as logs, the key out of its shell; our compaction on SDK sessions; several toolkits per run, one per executing unit
  (L1g-a); one config file per seat and the pipeline's target (L1g-b); the oracle on two legs; live grid LV/UP/LV2:
  20 of 21 runs passed, $8.1; `claude-agent-sdk` 0.2.187, `openai-codex` 0.171). Rulings (user): §9.1 partly
  superseded, the unit runs on `auto_research`, `claude-agent-sdk` or `openai-codex` (package names, on the model
  member), internal only; the MTA is a membrane around an untrusted agent (jail, door, credentials, driver; §1, §9.2);
  our compaction for every runtime, SDK compaction off; an SDK's basic tools used as they are and logged, we provide
  only what is ours; invariants judge output, tested at the door (no faked provider network); live coverage by a
  harness selector in the blue and red cells (worker, librarian, reviewer; lead last); kind B holds two pointers, its
  parent and its target (`coding_pipeline: <toolkit>`); one config file per seat, definitions frozen templates, each
  seat's live file in the run folder, seeded from the launch's topology (agent map or code), changed only through the
  runtime (§9.4); cheap live probes during development, the live grid after the build; the Claude librarian reads PDFs
  natively; Codex compaction mimics Codex's own order; Codex keeps its shell, jailed, network cut for commands (S2:
  unified exec as shipped); upgrade now; oracle ≤ 3:00 (two legs). Rulings (main, unobjected): an SDK unit's process
  in its default environment, a runtime tool-name note per runtime, no edit tool on either SDK, the Claude shell
  without the model key.
- 2026-11-22 → 11-23 — **Steps 5–7 scoped, step 5 Done** (kind A; live cells pending LV5).
  Rulings at scoping (user, 11-22): §9.1's 2026-10-06 scope retired, an MTA unit = any agent harness + the membrane,
  usable under any orchestrator, mechanisms decoupled; network and environments are definition (reach) fields; any
  unit may spawn any unit; spawned reach ≤ the run's global scope (§9.3.5 replaced); a child starts from its parent's
  brief through one shared entry; spawn returns at once; the agent count is the only spawn cap besides depth; children
  live for the run; every seat's `assign_to` names its children (6a); the ledger is the checkpoint (LangGraph's
  checkpointer retired, not backwards compatible), children restored, a run killed mid-turn resumes mid-turn with
  in-flight calls answered as interrupted, a crashed agent stays a recorded failure; no `/resume` over HITL; order 5 →
  6 → 6a → 6b → 7; step 7 asks the Faraday rotation question, its IXPE data re-downloaded by the agents, stopping before
  the live run for the user to place the data. Built: G1 grants, reach `network` and `environments`, `units.Run` (caps
  20/5, the run's scope, the flat instance table); W1 `units.wiring.wire_unit` (the four `attach_*_runtime` deleted,
  `auto_research/__init__` lazy, `load_orchestration_config` in `config_paths`); S1 `spawn`, `Unit.run_brief`, delivery
  to the parent's inbox and citable scope, instance sources, the parent pointer, tree teardown; P12 live probes of SDK
  resume; R2a torn lines and `ledger_format`; R2b the door's open calls and versioned report drafts; R2c the inbox on
  the ledger; R2d keyed unit turns and mid-turn continuation; R2e SDK sessions resumed or reseeded (closing step 3's
  gap: SDK turns' ledger rebuild dropped their tool results); R2f `graph/position.py`, LangGraph's checkpointer and
  `graph/checkpoint.py` deleted; R2g spawn restore and lazy start (`start_seat_backends` deleted, preflight
  `shell_server`); R2h one resume sequence and kill-point tests through the CLI. Rulings (user, 11-23): two failure
  scopes by blast radius (an agent crash is its recorded failure, never salvaged, its parent may re-spawn; a run
  incident, anything hitting every agent, stops the run for a shell resume; an account-wide failure is one, its turn
  re-run at the resume, Q1); an interrupted `spawn` answered with what was done (Q8); flush, no fsync (Q5); a
  `/stop`ped run resumable, a finished one refused (Q4); a message sent while the run is down reaches nothing and a
  resumed run drops held Telegram updates (Q3, reversing the earlier proposal); a coding session in flight at an
  incident reset to its base until step 6 (Q6); one lazy start for every unit, starting units included (Q7); SDK session
  homes kept in the run folder (Q2); teardown leaf to root by the runtime's topology, not creation order; the host's
  `poppler-utils` for Claude's paged PDF reads (row AC). Rulings (main, unobjected): results callers read come from the
  record (a partial peer summary changes a result); a restored unit answers out of turn; a runtime that cannot continue
  a turn is a run incident; Codex resumes as a new thread carrying the old rollout (it takes raw events only on
  `thread/start`); `network: false` holds on both SDKs (Claude's shell commands through `unshare --net`, Codex's hosted
  search by the `web` set). Not built: a running seat's file edited by the runtime (§9.4, §9.10 notes).
- 2026-11-23 → 11-24 — **Row RC (report categories) built** (RC0–RC5). Rulings (user): categories result / brief /
  job + answer / review verdict; typed JSON-line blocks validated at write; first typed fields records, checks,
  arguments, returns, depends_on, `arguments` and `returns` required on every tool brief (`[]` for none, F9a);
  validation a CI-style pipeline, each report class's jobs in `orchestration.yaml`, frozen, definitions naming none;
  the co-lead's verdict through its own `turn_end`; an approval needs `checks_adequate`; identifiers cited by `$args`
  or typed fields, no exemption (b); `$args` names any argument, never evidence; a store outage in a check retried,
  then a run incident; a failed dependency a fact in the dependent brief; `ask` with the ruled out-of-turns text (Q1);
  the asker may end its turn with a job open (Q2); units prompted on every channel. Value boxes (measured, chosen,
  fixed, paper) and the lineage job decided, not built (row VB).
- 2026-11-24 → 11-28 — **Row VB (value boxes and lineage) built** (rows 0–10; toolkit
  `9b4dd6f`, `0a28df8`; live cells pending). Built: the citing syntax as one `lark` grammar (`citation.lark`) read by
  every check and view; roles and defaults on receipts; `boxes.py` (`box_of`, `store_end`); boxes for agents, HTML and
  LaTeX; the lineage job; the CI pipeline's `structural.return_roles`, `layer_b.returns.roles` and the toolkit's
  root-level checks; preflight `toolkit_returns`; prompts rewritten. Rulings (user, 11-24): four boxes decided by code
  from the manifest's declared roles, visible to agents and humans; constants that shape a result become declared
  defaults; XSPEC fit tools take the `load_data` result by `$ref`. Rulings (user, 11-28): a number quoted
  from a declared log refused; the request's words a choice, a commit record's values fixed, neither lineage-checked;
  the XSPEC load mark; launch and the CI pipeline refuse a tool without roles (a preflight item too); `group_pha` takes
  a store record; plain numbers are accepted as text, `turn_end` no longer refusing an uncited number (the
  uncited-number refusal, exemptions and hints retired); boxes ([evidence], [choice], [fixed], [paper]) drawn only by
  the runtime, written box syntax refused; peers reject work resting on plain numbers or only non-evidence boxes
  (prompted as unsupported until shown); the toolkit's store access formalised; tests by tier (the store-records
  stand-in quick, the real CI store slow); the parser in `lark` with ⟦ ⟧ reserved. Main's calls (unobjected):
  equal-depth literal beside `*` refused (D1); `$args` on a listing call citable, a `$ref` to a listing refused (D2,
  D3); channel texts escaped, not refused (F2); ⟦ ⟧ allowed inside a quote's span (F5); every refusal names its
  line:col; every toolkit call's arguments stored and a flagged receipt cited for nothing, its `$args` included (F1);
  a `$ref` echo takes its origin's box (C1); quotes only from a declared text output (C2/C5); every log quote refused
  (C3); a store write ends the walk (C4); an echo of an argument the call was not given is fixed (C6); a quote typeset
  as coloured text with its box letter, every box lettered, a receipt table or figure boxed and lineage-checked (row 7
  F2, D1, D2); the evidence box only with a store end (row 6 F5); boxes kept inside briefs (N2); the compaction record
  no longer notes typed numbers (N1); `check_table` admits only toolkit evidence (row 7); a returned value equal to a
  defaulted argument is fixed (row 3). Awaiting the user: the model mark (R-1), roles of non-number values (R-2),
  the fit tools' `$stdout` as a log, catalog access by identifier (SR1), a read's store check (SR2), a value computed
  only from typed inputs (F7). Further rulings (user, 11-28): XSPEC kept as it is (no model mark; a move to a
  stateless fit tool or Sherpa deferred, §13); the builder uses conda-forge only; a value computed only from chosen
  inputs is a choice; only `acquire` and `data_catalog` turn an identifier into a store record; a read refuses a record
  naming a store its toolkit does not declare.
- 2026-11-28 — Rulings (user): build-time coding agents may use git read-write in both repos, never destructively
  (§3); the README describes what the codebase does and holds, never what agents should do, its contributor-rules
  section removed (those rules live in §3); step 6 design: kind B wraps any agentic coding pipeline, one credit pool
  per toolkit, a merge queue per toolkit (a session per worktree, landing under a lock, a conflict sent back to its
  coder at no credit), vendors coder ≠ holder ≠ co-lead checked at spawn, any holder starts a pipeline at any time,
  lead and worker merge into one analyst definition at step 6a.
- 2026-11-29 — Step 6 rows K3f, K9f, K6 merged. Rulings (user): links of a chain open in parallel, the holder
  coordinating them by message (a coder told to wait ends its turn; a released link's worktree is refreshed onto the
  new tip at its next turn, K7); the grant is an allow-list (`spawn`, `author_tools`, caps) the parent sets at spawn,
  omitted = nothing, a subset of its own; a parent may regrant an active child, applied at the child's next turn
  (K6b); a unit wanting more asks its parent; review findings on behaviour or tradeoffs are ruled by the coordinating
  session, never by the coding agent. Main's calls: resumed (message) turns stay read-only, a holder authors in a fresh
  or job turn; the oracle edits in `test_commit_and_roots.py` (a link's worktree) and `test_reach.py` (`children` →
  `spawn`) accepted.
- 2026-11-30 — **Step 6 Done**; close and housekeeping. Rulings (user): `acquire` stores only IXPE level-2 events,
  attitude, orbit and auxiliary files (toolkit `382f882`); `envs/xspec` re-locked for HEASoft 6.37.1 and xspec_utils'
  Cyg X-1 refusal test marked `slow`; relxill blocks no live test (parked); a human-only `retire` of a store product
  (catalog state `retired`, its reason, an append-only trail; a retired recipe never re-produced; built, catalog v2, the
  old 01002901 copy retired); the reviewer may retire too, within the run's evidence and re-producible products, after
  LV6 and before step 7; `author_chain` files one strict `links` list (the `first_link` + `additional_links` pair
  retired: one concept, one field; `LEDGER_FORMAT` 4), no launch-time schema check, the quick test
  `tests/test_schema_limits.py` instead (LV6's first call refused by Anthropic's 16-union limit, $0);
  `structured_retry_cap` and the dead structured-output path removed; recency by sequence, never the clock (WSL's clock
  stepped back under load); every coding subagent follows §3 "Coding subagents"; the README is for users, no dev
  material; every changelog compacted by period before step 6 closes; tests depend on production code only (no
  `sys.path` change, no import of a dev tool or scratch file; guard `tests/test_suite_imports.py`); the dev tools in use
  move to a tracked `scripts/` (`run_monitor.py`, `trial_heartbeat.py`, `check_qwen_entitlement.py`,
  `compaction_replay.py`, `compaction_audit.py`); root `tmp*` files kept only for the two handoffs and unbuilt-upon
  research, the finished plans, boards and reviews deleted after their open content moved here (§9.10 notes, §9.5 the
  toolkit CI's walls, §13 the merge queue's residuals and the strict-schema budget) and into the handoff ([H19]);
  co-lead improvement deferred to the alternative-pipeline work; push both repositories. Main's calls told the user: the
  oracle edit in `test_one_exit.py` (`links`); `benchmarks` importable by tests (tracked code); F7 closed by the 11-28
  ruling.
- 2026-11-30 — **Measurement, the overseer, summaries** (before 6a). Built: per-run counters (`monitor/metrics.py`,
  `run.metrics`, `result.json`, `/status`, the `metrics` CLI; `cost.call` names its instance, `turn.accepted` its report
  class); an effort-scaling line in `conventions.md`; the opt-in overseer; `summary` on every template
  (`react._PEER_ROLES` retired), prompts describing only the channel tools a unit holds; the topology experiment's
  harness (`scripts/experiment_topology.py`). Rulings (user): measure before building more dynamic features, the
  opt-in overseer the one exception; the overseer named by the user, its own model role, no vendor decorrelation, no cap
  on resubmissions; it gates `spawn` only: `ask` is like `message`, anywhere to anywhere, never in a grant, ungated (an
  earlier gated `ask` reversed), `regrant` ungated; parents name their children at spawn and the name is the receipt
  source (6a, replacing `<definition>_<k>`); the analyst merge first in 6a. Main's calls: caps checked before the
  review; 3 failed reviews a run incident; seat edits to the overseer only to model and caps; a definitions-load failure
  in the decorrelation check made loud.
- 2026-11-30 → 12-01 — **Step 6a Done** (rows N, M, A, L, S, X, D, D2, LV, LV2, P; live: 9 role cells pass, $10.09).
  Built: names at spawn, `rebrief`, briefs paired with their reports (`LEDGER_FORMAT` 5); a child's model chosen at
  spawn; restart intensity and spend per subtree; our own loop in place of LangGraph (`langgraph`, `graph/serve.py`,
  `langgraph.json` removed), then the router over a `Topology` (one `analyst` definition, `consensus/`, `assign_to`,
  `what_to_probe`, `follow_up`, `rework`, `needs_human` gone; `LEDGER_FORMAT` 6); a second topology from code
  (`reviewer_only()`) and the experiment's arms F, R, RC; docs after the switch (a "nothing lost" review: 21 retired by
  ruling, 12 gaps restored, 2 lost behaviours); the shared live harness `tests/live_team.py`; the remaining live cells
  ported (dry runs only; `seat_probe` cells 2 and 4 retired); model-read texts naming only the tools a unit holds (every
  role's `tools_sha256` moved, so a resumed SDK session restarts from the ledger). Toolkit: every mission's download
  trimmed and streamed; NICER background SCORPEON (`nicer_spect`); XSPEC 13.0.1's analytic gradients off in the xspec
  boot (a parameter-aliasing bug). Rulings (user, 11-30): starting agents are the human's spawns made before launch,
  with optional first briefs; no routing by turns (`assign_to` gone); one analyst definition, report and prompt, the
  role set by the brief; a parent picks a child's model at spawn; a re-spawn limit and spend per subtree in code; the
  overseer notified of re-briefs. Rulings (user, 12-01): prices from aggregated online sources (models.dev, then
  litellm's live map, `priceMTk` last; fetched at launch, recorded, reused on resume, a >5% disagreement warned; the
  stale gpt-5.6-terra and luna config prices corrected); `ask` stays open under restart intensity (a known route
  around it). Main's calls (12-01): a child's model refused only for runtime pairing and the pipeline's vendor rules,
  no image refusal anywhere (the 2026-11-04 ruling); cost summaries keyed by billed model role
  (`cost_by_model_role`), per-unit spend by instance; DeepSeek booked at peak; an honestly filed failure is not a
  failure; resume by canonical topology hash; attendance recorded and checked at resume; the auto run id keyed on the
  topology; a failed analyst report must say what blocked it; preflight checks the configured topology file even when a
  topology is passed; the oracle's two ruled edits (`test_receipts.py`, `test_reach.py`) plus `test_one_exit`,
  `test_containment_inputs`, `test_citation` adapted to the analyst names, no xfail added or removed; ruling (a):
  `rebrief` and `regrant` follow having children, `spawn` the grant (`prompts.CHANNEL_TOOLS` gains `rebrief`); the
  pipeline target check restored (D2), counting the holder, the definitions it may spawn and its children; `--seats`
  re-pins the configured team and refuses a role no unit reads; the oracle driver's child turn holds its parent's turn
  lock (a `drivers.py`/`test_drivers.py` edit); the per-vendor coordinator cell pins only the coordinator. WSL's memory
  set to 20 GB + 16 GB swap after a host-side crash.
- 2026-12-01 → 12-02 — **Live-cell failures fixed** (rows C1, M1, T1, T2; the ported cells' run, $64.5 over a $60 cap).
  Rulings (user): the compaction record bounded: every call a terse index line, texts shown and closed coding links one
  line each, team texts recent 20, one digest per paper, a 40k cap with a shorter fork, further folding, then a
  recorded failure, no brake; `view_receipt` shows arguments and the lineage provenance (left arrows); the context size
  is the vendor's reading in its adapter, Anthropic's from the stream's first event (C2, next); every provider streams
  (silence 120 s, backstop 900 s retried once), `max_tokens` an adapter constant, no optional output caps, the SDKs'
  retries off, `retry-after` honoured, a failed attempt booked, replayed OpenAI items as `to_dict`, `litellm` loads no
  `.env`; small tuning numbers are settings; test doubles one closed list checked against production, contract tests,
  one writer per name, process state through `monkeypatch`, live cells fake only the coder's SDK client, the vendor cell
  reacts (no `"null"` patch), Gemini out of the live grid; a parent's subtree `stop` ruled for later; a stateless review
  is written to `logs/dev/reviews/<row>.md`, never a root `tmp_*` file (12-02, §3 Coding subagents). Main's calls
  (told): the doubles rule scoped to shared and live doubles; a `tool_author_submit_cap: 0` chain cell; one real
  authoring cycle kept; the null `call_id` strip kept until a live replay.
- 2026-12-02 — Changelogs compacted by period (this file's 2026-11-30 → 12-02 entries and the grown module `DOCS.md`).
- 2026-12-02 → 12-03 — **The tails of 6a** (rows C2, R1, P1, F1a, U1, DS, the live-cell fixes, D; live reruns pass,
  `logs/dev/l6a-tails/`). Built: compaction reads each adapter's size (Anthropic's `message_start`: input, cache
  reads and writes), final usage billing only (C2); a hosted tool search's null `call_id` replayed as sent, shown
  unneeded live (R1); `view_receipt`'s provenance origins capped by `view_receipt_provenance_origins`, then a count
  (P1); the compaction live cell on a real manifest tool, its requests tagged fork or loop (F1a); billing by litellm
  over each vendor's usage object at the map recorded on `run.start`, Claude Code's own cost for its processes, each
  SDK unit's size from its runtime (`runtime_context_usage_timeout_s`), litellm pinned 1.110.2, `priceMTk`, the price
  book and `cost.prices` deleted (U1); `deepseek-v4-pro` removed (DS). Rulings (user): context size is the harness's
  job, billing an external service (litellm; Claude Code's own cost for its units), the two-source price and
  DeepSeek-at-peak rulings retired; DeepSeek's only model is V4.1-Flash; figure carrying unchanged (nothing lost means
  retrievable and visible by handle and logic within the threshold after a compaction); the index stays 200 and folded
  calls no later call used may be lost; coder-wait cells brief the coder as a testing session, with no science task,
  when the coder is not under test; a live cell failing on its own harness is a dev-infrastructure failure. Main's
  calls on U1's review: the Codex coder's raw events probed live (`coder.usage_unbooked` line), the dead `Usage` event
  deleted, rollout booking by count kept, a fork booked by the change in the thread's total, a failed attempt set on
  LangSmith, the context-usage wait a setting, the count-reshaping branch kept.
- 2026-12-03 — Rulings (user): minimal maintenance surface (§1): the core delta is provenance and lineage (the
  first principle) and the membrane that carries them into anyone's orchestration; a topology is no novelty; outside
  it, a wheel is checked first (infrastructure, database and object-store clients, error
  classification and retry, orchestration, harness, messaging) and our code keeps only the policy; we do not maintain
  a database client (the store's hand-built answer classification cut, row store liveness); §3 hard rule "wheel first
  outside the core delta".
- 2026-12-03 — **Store liveness (lean)** merged: alive from `server.lock`, serving from each server's own answer;
  the wheels' signals decide whether the store answered (botocore, psycopg, libpq), the hand-built classification cut
  (user: "we do not maintain a db client"); the catalog connection retried with tenacity; a 5xx after botocore's
  retries is the store failing (HTTP: the server's fault); toolkit `storelib` pins botocore's standard retries (row
  T1). Live cells run with `-rs`.
- 2026-12-03 — Rulings (user): the tests-first convention gains the first module's lessons (§3: signals and size
  before tests, tests that can fail, commit hygiene, one scaffold; the test team's review of store liveness).
- 2026-12-03 — Ruling (user): a live cell's premise holds by construction, the audit naming every argument or brief
  line an honest agent could use to change it (§10; S7 run 1 failed on its own design).
- 2026-12-03 — Ruling (user): plan files are one master plan per session (`tmp_plan_master_<name>.md`, holding the
  "Suite running" line) and one module plan per module (`tmp_plan_module_<name>.md`, its board at the bottom); the
  `tmp_coord_*` boards folded into them; finished plans archived.
- 2026-12-03 — Rulings (user): a non-root seat's human brief sets its role, never its work (its parent assigns it);
  long calls blocking a turn and background toolkit calls deferred (§13); the S7 live cell cuts into the middle of
  the story (children briefed as if by their parent, the stop sent by the cell once they work) instead of replaying
  it in real time.
- 2026-12-03 — Ruling (user): live cells are configuration plus production's entry through injectable seams,
  never hand-rolled duplicates (§10); a cell whose runtime is under test briefs its agents plainly as a test
  session (S7's runtime leg).
- 2026-12-03 — **Subtree stop built (rows S1–S7)**: a parent's `stop(child, confirm)` ends a direct child and every
  unit under it, leaf to root, no model called (§8, §9.3.1, §9.7): a warning then a confirm on open work, a coding
  pipeline one node, `unit.stop`/`unit.end` "stopped by <parent>", the `stop.end` checklist, one failed turn toward
  the restart limit, no overseer review but the overseer told, stopped units never wired again at a resume; oracle
  `tests/invariants/test_subtree_stop.py`; live S7: run 2a (our own loop, lead's model decided the stop) passed,
  $1.36, 2b (claude-agent-sdk) passed $0.46; residuals in §13; README says a parent can stop a stalled child.
- 2026-12-04 — Rulings (user): the store's clients stay natively compatible with real online S3, a local server's
  gap closed on the service side; the overwrite residual kept (production pattern, no deny policy, no reconciler flag);
  memory: a REPL per unit starts at its first turn, budget 60% of RAM for 20 units (M0: idle 1.5–6.1 GiB).
- 2026-12-04 — Ruling (user): the module coordinator keeps its module plan current (§3); main keeps the master plan.
- 2026-12-04 — **Module unit_repl** (rows M0, S1, D1, T1, E1, O1, C1): every team unit executes on its toolkits
  (several per unit, one REPL per toolkit and environment, `LEDGER_FORMAT` 7); `list_dir` and `catalog_query` dropped
  (a shell lists folders, the toolkit's `data_catalog` finds stored data); agent store keys verified per role
  (reviewer and librarian `reader`, every analyst `producer`); the co-lead a unit, one per coding link, a shell over the
  submitted tree. Rulings (user): every unit gets a REPL and several toolkits; basic tools the shell can do go; a
  coordinating analyst is a plain analyst (three templates fix the key scope); the reviewer reproduces, the librarian
  checks data against the literature; the co-lead is a regular unit serving as a pipeline member, not a topology node.
- 2026-12-04 — **Row TT (test time)**: alone at `-n 4`, quick 4:43 → 1:59, oracle 4:40 → 1:48, full 16:27 → 10:22;
  causes measured (config YAML re-parsed in pure Python per call, every seat's shell started at its first turn, a
  bytecode seed at wiring, the local PDF parse per test); fixes: `config_paths.load_yaml` (libyaml), the shell at its
  first use, shared test caches, three merged tests. The run's stop gate: from a /stop's request nothing new starts in
  any unit (the race it closes predated the row; the lazy shell made it frequent). Rulings (user): consolidate
  overlapping tests with no assertion lost. Main's: libyaml without fallback, the shell lazy (Q13 covered the REPL
  only), the gate closed for the rest of the run.
- 2026-12-05 — Ruling (user): the topology experiment is cancelled (too expensive; five trials ran, $73.35, each
  stopped at ~$14 before any report, too early to tell layouts apart, `logs/dev/experiment-topology/`); a fixed team
  and a dynamic one with the opt-in overseer stay as features the human chooses by grants.
- 2026-12-05 — **Module auth_cap** (rows CAP, AUTH): the Anthropic output cap 128000, a cut or refused call never
  runs, the attempt backstop 3600 s; official harnesses sign in with the operator's subscription first (only a model
  on its own vendor's harness), then the keys, failing over at the door. Rulings (user): the cap the highest the API
  allows; login → primary key → fallback key on an official harness, its own vendor only; DeepSeek keys only.
  Main's: Codex fails over by a new app-server (the key never in a file); a login no key relieves is a run incident;
  coder jails mount no Claude credential file.
- 2026-12-05 — **Row ON** (user ruling, option A): the overseer in every run, no switch (`run_research(overseer=)`,
  `--overseer` and the detached launch's flag removed); it reviews every spawn the grants and caps let go, a run in
  which nothing spawns never calls it; `run.start` records `overseer: true`, a run recorded without it resumes
  without it (no `LEDGER_FORMAT` bump). Main's rulings: the overseer's seat edits dropped (its model the `overseer`
  role); seat eager, processes lazy; metrics count no verdict as a result report, the overseer no root (D1); live
  cells' premises audited before the next live run (D2); an Opus review per spawn accepted (D4); a process-wide price
  cache no longer leaks between test files.
- 2026-12-07 — **Step 6b built** (modules ui_mockup, ui_runtime, ui_server, ui_web, ui_e2e; live run pending).
  Built: `run_access`, the run lock and `run.end` (`backend.pid`, `runtime.json`, `result.json` retired), the UI socket
  and `hitl.edge.HumanEdge`, one channel table, `--human ui`, `--check`, one segment decision and one printer; the UI
  server and browser app; Playwright browser tests. Rulings (user): status-coloured boxes, a unit's session on click
  with a steer box, a new-run page and a sidebar of runs to listen to (select connects, deselect disconnects), resume
  and duplicates behind popovers, a factored `ui/` layout; single sources of truth for hosting the UI and talking to a
  run (kernel lock, ledger end line, no layout file, no stored drafts); a run listens on its channel and the UI, a UI
  answer echoed to the channel; a wheel for every generic piece, checked for wide adoption and maintenance (AI Elements
  deprecated → shadcn/ui); Node from the user's nvm; fast (Vitest) and slow (Playwright) tests; the mockup's look a
  theme on top; the live model catalogue deferred. Main's: one typed launch failure (500), an older recorded shape 409,
  the browser's launch-500 test dropped as unable to fail.
- 2026-12-08 — **LV6b** (the agent map's live cell) and the launch ping's rules (user rulings): the ping proves a
  remote channel only, read-only in the UI, none on `ui` alone, not sent after a failed check, a killed launch's
  ping closed at every launch and resume (found live: a `--human ui` launch from the browser was refused by an
  unanswerable ping); `run.start`/`run.resume` name who asked (`requested_by`: ui, cli, python), required on the
  detached launcher.
- 2026-12-08 — Rulings (user): store access and discipline is an important infrastructure piece, recorded as a loose
  end for its own module (§13 Data store): S3–catalog sync belongs to the store's side, not to toolkit code (a common
  setup, wheel first); agents' shells get their own store keys; the laundering hazard (an agent storing web data as a
  toolkit product from its shell) and shell reads inside a call's window noted with it.
- 2026-12-08 — **Modules report_polish and retire merged.** report_polish: `report.html` in the agent map's look, a
  four-chip legend, the box popover as steps back to the store object, short tool names (ruled look-only), a
  provenance table that fits, print styles. retire: the reviewer retires store products (catalog version 3, the
  reconciler login acting for it, re-made by the same tool, a write refused under `store_min_free_gib`, the report
  listing retirements). Rulings (user): only unfinished runs protect a product (11-30 kept); a reviewer's retire is
  re-made by re-downloading or re-processing, with no toolkit edit. Main's: every retire, the human's too, moves its
  versions out of `catalog.object`; a product an open call names is kept (F2b); F5, F7–F10, R1–R7 residuals.
- 2026-12-08 — **Module ui_attention merged** (user choice "Two levels, two places"): the run level in fixed chrome
  (top bar, a dock with the thread and a pinned Needs-you card holding the one answer box, a ⌘K palette), a unit in
  a panel floating over the map (Activity, Brief, Details, its steer); needs you on the node, the run's entry and the
  title; compact nodes with time in state; the sidebar a rail; a hand-built seat form; reads added in ui/server only
  (`since`, run dividers, a command's `command`/`to`, the list's `waiting`, a session's `brief`/`title`). Main's
  rulings: the five reads; one moving composer; `/steer` from the thread opens the panel unsent; only the three
  command names parse, other `/` text is an answer; More fields keeps RJSF; the sidebar folds below xl and while a
  panel is open unless chosen; the map fits beside the panel at a readable zoom; `scripts/ui_look.py` tracked; the
  merge shipped untracked bundle files, caught on main and guarded (`test_every_file_the_bundle_loads_is_committed`).
- 2026-12-09 — **Module live_close merged:** the unit-REPL cells (LV-a, LV-b) and a premise audit of all 60 live cells
  (row E1 broke five blue cells' premise, fixed by seating the caller on a second fixture toolkit; the red coordinator
  cell had never applied its red instruction; read_file, coder_ci and two retired ids fixed; real-store cells' reviewer
  without `retire`; four dead cells retired); tiers 1+2 live ≈ $28.6, no production failure; `blue_subtree_stop`
  stays model-dependent (its coordinator honestly waits), its premise awaiting a ruling. Rulings (user): no paths or
  folders for test data, the formal store only (module data_sets, in progress); finish the paused nustar-l2 branch
  first; verdicts from logs read in full by reader subagents, never grep.
- 2026-12-15 — **Module data_sets merged** (and the toolkit's `nustar-l2` and `data-sets` into `ai-xspec`): toolkit data
  sets by catalog entry in the toolkit's `ci.yaml`, pinned at launch, recorded on `run.start`, prefetched and seeded
  into the CI store by record; config `test_data`, `TOOLKIT_DATA_<NAME>` and folder binds retired; a declared job
  using the store gets a CI store (R8-8). NuSTAR in the toolkit: download and reduction apart, regions by a correct
  sky projection, one background circle per module ranked by counts per exposure, `/background` returned, W-stat by
  default. Rulings (user): the formal store only, no paths or folders (12-08); finish nustar-l2 first; "move on"
  (12-15: main's recommendations taken, `check_metsim_files` at its official default). Main's: refuse a missing set
  at launch; one product per name; prefetch outside the timeout; a declared job unswept (A); infrastructure classes
  recurring.
- 2026-12-16 — **Working conventions for token use** (session conventions; audit of 30 days of transcripts: Opus 97.6%
  of spend, coding rows 54%, reviewers 18%, the 52k repo prefix 14%, cache expiry 10%; `logs/dev/token_audit_20261216/`).
  Rulings (user): coders on Sonnet at effort high; the coordinator owns review, one reviewer per module diff; agent
  templates and mechanical gates in a personal plugin (`dev-conventions`), the coder's stop gate bound by
  `scripts/agent_gate`; coders compact at 400k; next, the CLAUDE.md split, then the conventions moved into the plugin.

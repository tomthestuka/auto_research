# CLAUDE.md

**THE source of truth for every coding agent** (Claude Code, Codex, any other harness) working on `auto_research`,
with the files it maps below. Every `AGENTS.md`-style file is a symlink to it ([§11](#11-file-linking)). Each module's
`DOCS.md` is its backup and extended dictionary ([§5](#5-docsmd-convention-every-modulefolder)); where they disagree,
this file and its mapped files state the rule and the module's `DOCS.md` is corrected.

> This file governs **build-time coding agents**, never the runtime LLM agents the system is made of
> ([§2](#2-the-two-repository-trust-boundary), [§2b](#2b-turn_end-is-the-only-exit--provenance-at-every-role-edge),
> [§4](.claude/rules/prompts.md)). **Archived specs:** Phase 1 [`CLAUDE_p1.md`](CLAUDE_p1.md); Phase 2
> [`CLAUDE_p2.md`](CLAUDE_p2.md), whose §9 stays the authoritative description of the coding pipeline **as built**
> until Phase 3 moves it into `sandbox/DOCS.md` ("P2 §9.x" below points there).

## 0. Where the rest lives (split 2026-12-16, user ruling: the file loaded into every agent stays small)

Section numbers are unchanged, so "CLAUDE.md §9.7" anywhere still names its text. **Rules** in `.claude/rules/` are
loaded by Claude Code when an agent reads or edits a file their `paths:` header names; on a harness that does not
(Codex), read the ones for the files you touch. **Reference** in `.claude/reference/` is read when the work needs it.
After a compaction, read again the rule files of the files you are working on.

| § | Where | Loaded when an agent touches (`ar/` = `src/auto_research/`) |
|---|---|---|
| 1, 2, 2b, 3, 5, 11 | this file | always |
| 4 build-time only, prompts | `.claude/rules/prompts.md` | `prompts/**`, `ar/agents/prompts.py` |
| 6 model registry | `.claude/rules/models.md` | `config/models.yaml`, `config/model_capabilities.yaml`, `ar/models/**`, `ar/observability/**`, `ar/preflight.py`, `ar/sandbox/coder/**`, `ar/harness/**` |
| 7 schemas, receipts, citing, value boxes | `.claude/rules/provenance.md` | `ar/schemas/**`, `ar/provenance/**`, `ar/report/**`, `ar/guard/**`, `ar/agents/**`, `prompts/**` |
| 9 head, 9.1–9.4, 9.7, 9.9, 9.11 the unit, spawning, the coding pipeline, resume | `.claude/rules/units.md` | `ar/units/**`, `ar/guard/**`, `ar/harness/**`, `ar/graph/**`, `ar/agents/**`, `ar/schemas/unit.py`, `ar/schemas/topology.py`, `config/units/**`, `config/topology.yaml`, `tests/invariants/**`, `ar/sandbox/**`, `ar/*.py`, `ar/cli/**`, `ar/hitl/**`, `ar/monitor/**`, `config/**` |
| 9.5 toolkits | `.claude/rules/toolkits.md` | `ar/toolkit_contract.py`, `ar/sandbox/**`, `ar/store/**`, `ar/preflight.py`, `ar/units/**` |
| 9.6 sandbox and environments | `.claude/rules/sandbox.md` | `ar/sandbox/**`, `ar/env.py` |
| 9.8 reports and validators | `.claude/rules/reports.md` | `ar/guard/**`, `ar/agents/**`, `ar/schemas/**`, `config/orchestration.yaml*`, `ar/report/**`, `ar/provenance/**` |
| 9.12 context and compaction | `.claude/rules/compaction.md` | `ar/harness/**`, `ar/units/runtimes/**` |
| 10 tech stack, tests, live cells | `.claude/rules/testing.md` | `tests/**`, `benchmarks/**`, `scripts/**`, `environment.yml`, `pyproject.toml` |
| 8 the system as it stands | `.claude/reference/system.md` | before a change that crosses modules |
| 9.10 Phase 3 build order | `.claude/reference/build_order.md` | planning a step |
| 12 deferred, 13 loose ends | `.claude/reference/loose_ends.md` | before calling something a new defect, and to record one |
| Changelog | `.claude/reference/changelog.md` | to read rulings in date order; append each change there |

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
closed 2026-12-17: generalize the MTA unit** (step 7, a real run, finished; Phase 4 is defined next by the user). Every role is one unit, the **Minimal Trustable Agent**: a toolkit, inputs, a
quick channel, and one report written in its loop that leaves only through `turn_end`'s validator, every cited value
bound to a runtime-minted receipt and shown in the box the runtime draws. Phase 3 makes the unit **one configurable thing** (per unit: toolkit roots; sandbox,
execution backend and environments; whether it may spawn a unit or the coding pipeline); the roles become
**definitions** (today `reviewer`, `librarian_io`, `analyst` and the `overseer`, every run's seat). The MTA is a **membrane around an untrusted agent** (ruling 2026-11-22): a jail bounds its reach, one
door carries every call into our tools (the input validator on the way in, `turn_end`'s validator on the way out), a
driver owns its lifecycle; the agent inside is any runtime (`auto_research`, `claude-agent-sdk`, `openai-codex`).
**An MTA unit is any agent harness plus the MTA membrane, usable under any orchestrator, its mechanisms kept as
decoupled as possible** (ruling 2026-11-22, retiring the 2026-10-06 scope; [§9.1](.claude/rules/units.md#91-scope)). [§9](.claude/rules/units.md#9-phase-3--generalize-the-mta-unit-the-active-phase) is the
spec; [§12](.claude/reference/loose_ends.md#12-deferred-beyond-phase-3-do-not-build-now--leave-stubs) is parked and not built now.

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

**Start of session:** read this file (loaded at start), the rules and reference files §0 maps to your work, and the
`DOCS.md` of every module you will touch (and its parents); state in one or two sentences what you will change and
which `DOCS.md` files you will update. **The way of working** (main, coordinators, coders, review and triage, plan
files and the board, worktrees, replies, handoffs, log audits, live-run discipline) is the `dev-conventions` plugin
(`/home/tomth/AR/dev-conventions`, enabled here: its skill, agent templates and hooks) with the user-level
`~/.claude/CLAUDE.md` (user ruling 2026-12-16); this section holds what is particular to auto_research.

**Hard rules:**
- **Main** hands each module to a `dev-conventions:coordinator`, spawns no coder itself, merges module branches and
  rules design findings; it loads the `dev-conventions` skill before coordinating.
- **Wheel first outside the core delta** (§1, minimal maintenance surface): a plan, a row's API or a review fix
  that hand-builds infrastructure, a client, error classification or retry names the wheel it checked and why that
  wheel falls short; main rejects one that does not.
- **Git** (rulings 2026-11-28, 2026-12-16): read and write in both repos, never destructive (user-level rules); the
  one deletion allowed is a merged row's worktree and branch, removed by its coordinator at the merge. The runtime's
  git workflow (P2 §9.9) is application code.
- **Keep every `DOCS.md` synced** (§5) in the same session, and **`README.md`** whenever a change touches what it
  describes, a precise edit (rulings 2026-11-28, 2026-11-30): for users, never dev material (test tiers and
  conventions, step numbers, row codes, rulings, plan files, a roadmap, how agents work on the code: those live here
  and in the module `DOCS.md`); CLAUDE.md and the README are main's: other agents send main the wording. **No model identifiers in code** ([§6](.claude/rules/models.md#6-config-driven-model-registry));
  **no secrets committed** (`.env` + `.env.example`); **minimal code**.
- **Never leak governance files into runtime:** this repository's `CLAUDE.md`, its mapped files and `DOCS.md` files
  never enter a runtime model's context; prompts come only from `prompts/` (§4). A toolkit's own `CLAUDE.md`/`AGENTS.md`
  is its contract, readable by every unit that works on or uses it (ruling 2026-11-18).
- **Positive actions only** in runtime prompts and in what a model reads (tool and field descriptions): state what to do;
  turn each prohibition into its action. Sanctioned prohibitions: this rule, and the **no-fabrication ban** ("never
  fabricate data/results/citations", the banned vocabulary), kept explicit because it is safety-critical.
- **A stateless adversarial review after every module change** (the skill's Review): the human sees what was fixed,
  what was rejected and why, and the findings needing a ruling, each ruled before the next module begins.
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
- **Every test is classified and each tier runs at its point** (ruling 2026-11-21, [§10](.claude/rules/testing.md#10-tech-stack--conventions)):
  quick (unmarked), full (`slow`) or live (`live`) when it lands; quick while building, the full suite plus
  `tests/invariants` when a module is complete (before its review and report), live cells at a step's end.
- **Schemas:** one concept, one field (never a look-alike pair such as `first_link` + `additional_links`); a rule the
  schema cannot express (at least one item) lives in our validator, never in a cardinality keyword; guidance lives in
  `Field(description=...)`; a declared tool stays declared, gated by an `is_error`.
- **Config:** a small tuning number is a setting in `config/orchestration.yaml` beside its family, its reason in
  `config/DOCS.md`; a config file carries one terse line per comment.

**Phase 3 additions:**
- **Generalize, don't extend:** move role-specific code behind the unit and its definition; add no capability a
  current role does not use; a new option needs two current callers wanting different values.
- **Behaviour parity is the acceptance test:** each step lands with the deterministic suite green, the invariant tests
  unchanged, and one live cell per role whose wiring moved. The oracle is `pytest tests/invariants`; a step rewrites only
  `tests/invariants/drivers.py` (and `test_drivers.py`); a strict xfail naming that step must pass and loses its marker.
- **Claim before editing shared code** (born of the environments stream, which shares the sandbox and execution code):
  parallel agents claim symbols on their module plan's board, edit only what they own, and keep the environments
  stream's settled decisions ([§9.6](.claude/rules/sandbox.md#96-execution-sandbox-and-environments-per-unit)).

**Bindings** (the values the `dev-conventions` skill names by role):

| Binding | auto_research |
|---|---|
| Plan files | the main checkout's root (the handoff's working rules at its top): `tmp_plan_master_<name>.md` (with the "Suite running" line), `tmp_plan_module_<name>.md`; handoffs `tmp_handoff_run_todos.md`, `tmp_handoff_closed.md`; living research `tmp_landscape_*`; a closed module's plan is deleted once its rulings are in the changelog |
| Tests | quick `pytest tests -m "not live and not slow" --ignore=tests/invariants -n 4`; full `pytest tests -m "not live" -n 4`; oracle `pytest tests/invariants -n 4`; live only with `--live -rs`; at `-n 2` while several agents build; in a worktree with `PYTHONPATH=<worktree>/src` (the editable install points at the main checkout) |
| Known failures | §13, `.claude/reference/loose_ends.md` ("Known non-live failures", "Flaky under load") |
| Worktrees | `worktree.baseRef: "head"` in the tracked `.claude/settings.json` (Claude Code's default, `origin/main`, lags local `main` here); `.worktreeinclude` copies the machine-local `config/orchestration.yaml` (user 2026-12-05); a worktree made by hand gets it copied by hand; a row adding a setting adds it to `orchestration.yaml.example` and sends main the line for the main checkout's copy |
| Guards | the plugin's hooks refuse a whole-file read over 2,000 lines and destructive git, and cut a Bash output over 300 lines to its head and tail |
| Coder stop gate | `scripts/agent_gate`: the quick tier of every test file changed since `main`; a strict xfail that passes counts as passing; unbuilt strict xfails and a source change with no test are a note shown once |
| Review | the trust boundary attacked first: `provenance`, `guard`, `units`, `store`, `sandbox`; the threat model's bounding structure: the jail, read-only `.git`, the decorrelated co-lead and the human merge; filed as `logs/dev/reviews/<module>.md` in the main checkout (a dev log, never a root `tmp_*` file; user 2026-12-02) |
| Logs | a run's ledger `ledgers/<run_id>/monitor.jsonl` and its receipts, audited by `reader` windows; dev logs, live outputs, usage and cost under `logs/dev/` |
| Toolkit | `research_toolkit` is edited only where a row names it, with the user's approval for that task (never carried over; offer "edit research_toolkit directly" as an option), on its authoring branch; its reliability-bearing modules are built by the user and a build agent, never the runtime coder; never add `-e ../research_toolkit` to `environment.yml`; the toolkit never imports `auto_research` |
| Live spend | the user's own keys (§13 "This machine"): keep it deliberate and reported, each cell audited before it spends |

## 5. `DOCS.md` convention (every module/folder)

**CLAUDE.md is the source of truth; each module's `DOCS.md` is its backup and extended dictionary** (ruling
2026-11-21): rules, rulings, current state and loose ends live here; a `DOCS.md` carries its module's full interface,
dictionary and residual detail, and agrees with this file. Sections, in order: **Purpose**; **Architecture** (design,
why, fit); **Interfaces / Contracts** (signatures, schemas in and out, invariants); **Dependencies** (imports and
dependants); **Dictionary-level reference** (every public symbol); **Changelog**, last, dated entries **appended at the
very bottom**, never inserted before existing ones (this file's changelog too, `.claude/reference/changelog.md`). A `DOCS.md` reflects the **current** code,
updated in the same session. A grown changelog is compacted by period: one line per period of work, every ruling kept
as one line (the 2026-11-21 practice); git holds the detail.

## 11. File linking

This `CLAUDE.md` is the single source of truth at the workspace root; other agent-instruction files are **symlinks** to
it (`ln -s CLAUDE.md AGENTS.md`), inside a repo too when a tool needs one there. Never fork the content.

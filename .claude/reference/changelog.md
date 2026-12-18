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
- 2026-12-16 — **CLAUDE.md split** (user go, session conventions): the always-loaded file keeps §1, §2, §2b, §3, §5 and
  §11 plus the map (§0); §4, §6, §7, §9 (but 9.10) and §10 move word for word to `.claude/rules/*.md`, each loaded by
  Claude Code when an agent touches a file its `paths:` names (checked live: `units.md` attached on reading
  `units/run.py`); §8, §9.10, §12, §13 and this changelog to `.claude/reference/`, read on demand; section numbers
  unchanged; every original line kept (a script compared line multisets), 7 lines edited; 251 KB → 29 KB.
- 2026-12-16 — Split review (`logs/dev/reviews/claude_split.md`): globs widened (the coding pipeline's §9.7 on
  `sandbox/`, `config/**`, `hitl/`, `monitor/`, `cli/`, top-level modules; report jobs on `report/`, `provenance/` and
  `orchestration.yaml`; model rules on `preflight.py`, `sandbox/coder/`, `harness/`; toolkits on `units/`; provenance
  on `prompts/`); the §0 map generated from the headers; tier commands and the known-failures file named in §3;
  rules re-read after a compaction; anchors repointed to the files now holding them.
- 2026-12-16 — **Working conventions moved to the `dev-conventions` plugin** (user go): the generic rules of §3 and of
  19 memory items now live in its always-on `user/CLAUDE.md` (linked as `~/.claude/CLAUDE.md`), its
  `dev-conventions` skill and its agent templates; §3 keeps auto_research's rules, a Main line and a **Bindings**
  table (plan files, tests, known failures, worktrees, gate, guards, review, logs, toolkit, live spend); live-cell
  wiring rules to `testing.md`, the collector-test rule to `models.md`. A stateless "nothing lost" check found 23
  gaps (git deletion loosened, main's rules on-demand only, board rules weakened, dropped how-tos), all fixed.
- 2026-12-16 — **Module colead_shell merged** (found live in S7): a co-lead's shell server in the toolkit's default
  environment, its commands in the package's; the review shell opened and closed in one task; a stop halts every open
  coding session at once (CI stopped, coder tools refused, the coder interrupted through its SDK); the gate's pytest off
  the run's event loop (it had frozen the whole run, the UI socket included, for each gate test run); a child
  cancelled once at a stop; `agent_gate` reads passing strict xfails; `tool_author_colead_refunds` and
  `tool_author_infra_refunds` settings. Rulings (user): stop, fix, resume; fix all found problems; commit messages in
  Conventional Commits (prompt only); coordinators spawn coders concurrently.
- 2026-12-16 — **Hygiene as you go** (user rulings): a closed module's plan is deleted once its rulings are in the
  changelog, no longer archived; "clean up", "wrap up" and "end session" are one procedure, stated in the plugin's
  user file; the plugin's `/handoff` skill removed (the main skill holds its rules).
- 2026-12-17 — **Module ui_launch_nav** (user reports from the S7 launch): the launch checks stream in place of "run
  not found"; the agent panel is a resizable pane beside the map (react-resizable-panels) with a way back (the empty
  map, the agent again, Esc, browser Back, "← Conversation" below 1280 px); Details show the model as recorded and
  the agent runtime (`unit.turn.start` gains `runtime`; additive, no ledger format bump); a coding link is one node
  with its co-lead under it and its own panel (Brief, Coder, CI, Review, Commit, spend; coder `cost.call` lines carry
  `group` and `link`, `coder.tool_use` its call id); Stop and Resume show their progress; the UI text rewritten
  plainly. Rulings (main): the runtime shown only when recorded; a holder's spend includes its coders (review F8
  rejected).
- 2026-12-17 — Modules ui_harness, dev_small, ui_dock merged after step 7. ui_harness: `unit.spawn` records `model`
  and `runtime`, `coder.session_start` its `runtime`; Details shows provider, model id and harness on one line; the run
  map is top-down like the new-run map (one layout); Activity lists steers from the ledger with their states; a
  finished run clears pending inboxes ("the run ended"), a stopped or failed one keeps them. dev_small: the trial
  heartbeat reads the run lock (`run_lock.held_at`) as the backend's liveness, not ledger activity (user ruling);
  the flaky cancelled-teardown test raced an exiting inner jail (no leak), fixed in the test. ui_dock: the dock's
  "Needs you" card removed (user ruling): the open entry stays in the thread marked waiting, one box at the foot, a
  jump line when it is out of view. Step 7 found a failed attempt's `failed` flag outliving its successful retry
  (loose ends).
- 2026-12-17 — Module report_marks merged (user ruling): the E/C/F/P letters are gone from the report, its PDF and
  the web UI; a box keeps its colour, tint and (HTML) border style, the popover and legend name the class. Main's
  rulings: in the PDF the classes differ by colour alone (grey print does not separate them), accepted; ui/mockup
  stays the frozen design record with its letters.
- 2026-12-17 — Module stage_retry merged (user ruling: each stage's failure retries within the stage):
  `AuthoringSession.gate_stage`/`review_stage` on tenacity under `tool_author_stage_retries {retries: 2, wait_s: 10}`;
  the co-lead and CI-infrastructure refunds, their settings and counters deleted (`COUNTERS` = submits_used,
  debates_used); `pipeline.stage.retry` ledger line; a landing's re-gate and re-review use the stages and its
  infrastructure and co-lead give-backs count (main's Q2); a restart's queued landing retries its gate and records a
  counted give-back; the commit stage does not retry (main's Q1: it needs an idempotent landing first).
- 2026-12-17 — Module announce merged (user ruling "make them all announce"): only an explicit reply answers a
  question (Telegram reply-to, the asker's panel via the thread's Reply); the dock box, a plain Telegram message and
  `/steer all` are one announcement to every live team unit and the overseer, never a link's coder or co-lead (inbox
  kind `announcement`); a plain Telegram message before the run takes messages is told it reached nobody, never
  dropped. Main's rulings: no special case for the launch ping (a reply-to confirms it); a reply-to a closed question
  reaches its asker as a steer; a panel with its agent's question open answers; `/steer all` is the announcement; the
  terminal shows one question at a time (residual: a line typed for a question just answered from the UI answers the
  next). Supersedes ui_dock F1.
- 2026-12-17 — Module flag_generation merged (S7's failed flag outliving its retry): catalog v4, a flag, an object
  row and a retired row record their generation; reads, promotion and the pointer rules read it; a clear covers every
  generation up to it (main's rulings A1, B1); a claim does not outlive the call that opened it, given up at each
  call's open and close (main's F1 ruling, row G3); the live catalog upgrades at the next store start (dry run on a
  copy: S7's products clean at generation 3, the human's clears kept).
- 2026-12-17 — **Phase 3 closed** (user ruling): step 7 ran for real from the UI (run 4985c8ca…, finished, $135.16)
  and its results rebuilt the README (a real value followed back to the store; the request described, never quoted:
  user ruling). Closing modules: ui_harness, dev_small, ui_dock, report_marks, stage_retry, flag_generation, announce;
  main green (full 6258 passed, 3 known; oracle 487). Research for Phase 4 in logs/dev/research/ (agent_discipline,
  background_calls, step7_audit). Phase 4 is the user's to define; CLAUDE.md is archived as CLAUDE_p3.md then.
- 2026-12-17 — Module small_defects merged (user: "fix those little defects"): a never-judged submission says why
  (the link record's reason, "stopped by <by>", "the review ended without a verdict"); the Brief tab reads the holder's
  call from the ledger; a holder's 2+ coding links fold into one map node; `store_statement_timeout_s` setting; the paid
  member_media check is not sent after a failed check; `store start` refuses a bad socket folder in one message; the
  terminal channel on prompt_toolkit (main's ruling): one question at a time, a line typed for a question that closed
  goes to its asker as a steer, an unentered line is dropped after the response window, the run's close ends it; the
  cli channel is built per run. Its first coordinator was stopped by safeguards; a second finished from the branches.
- 2026-12-17 — Module test_health merged (user: "we fix the failing tests; first make sure they didn't expose
  production failures"): two production races fixed (a stop missed a Claude coder whose reply had just woken its
  drive: an eager interrupt in `AuthoringSession.halt`; a build's heartbeat named its environment before
  `env.build.start`: the start is recorded first and awaited); the rest were the tests' own (the oracle snapshot
  counted Vite's cache; scripted runtimes settled by loop passes; the web suite's 5 s limit, now 15 s by its config;
  the census and exit-code tests behind today's SDK and code). Known non-live failures: none. Its first coordinator was
  stopped by safeguards; a second finished from the branch.

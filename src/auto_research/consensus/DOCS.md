# `auto_research.consensus` — analyst-worker debate

## Purpose
Drives the analyst workers and the lead to a filed analysis report through bounded debate, behind a
swappable `ConsensusStrategy` interface (CLAUDE.md §8). The strategy owns every count (the round
cap, the author credits, the registry reload, the worker reruns); the lead's report owns the
decision.

## Architecture
**`DebateToConverge`**, one analysis pass:
- Each worker runs one turn (`AnalystWorkerAgent.analyze`, its own ReAct loop over its execution
  backend) and files an `AnalystReport`; the strategy executes no tool itself.
- The lead takes one **cycle** (`lead.run_cycle`): one loop over one conversation that ends on an
  accepted `turn_end`. **Its report is its decision** (A3): `rework=true` with `what_to_probe`
  sends the workers back for another round; `rework=false` makes the report the analysis result.
- A rework round hands every worker the lead's probe verbatim (`_augment_with_probe`) and, per
  worker, a truncated summary of its PEERS' last tool results (`_with_peer_tools`, B8; built per
  worker and per round, never written into the shared task, never shown to the lead) with its
  peers' filed reports (`revision_task`).
- Hard cap: `max_rounds` (default 3). The cycle is told the rounds left after it (`rounds_left`), and
  the lead's `turn_end` refuses `rework` with no round left (`lead_turn_problems`), so a lead at the
  cap files the result.
- **Authoring** (when `toolkit_root` is set): a worker's `tool_request` is the lead's to triage;
  inside its cycle the lead may brief a coding chain (`author_chain`), drive each link through the
  CI pipeline and the co-lead review (`agents/DOCS.md`), and go on. A cycle with ≥1 commit (or one
  that authored a chain) is followed by `_resume_after_authoring`: per-link notes on the task
  (`_augment_with_authored_tool`, `_augment_with_failed_tool`), the run's `registry` and the
  registry of every worker on the toolkit the chain committed into (`toolkit_root`) reloaded, each
  once, and those workers' backends restarted when ≥1 tool committed (a worker on another toolkit
  keeps its registry and session; with no `toolkit_root`, or a registry naming no toolkits, every
  worker counts; `_serves_target`), then the workers rerun **once**; with nothing committed
  but credits left they rerun on the failure note; with credits spent and nothing committed the
  rerun is skipped (A11) and the next cycle judges the existing reports. Every commit spends a
  credit, so `tool_author_cap` bounds the reruns; it counts tools per analysis, never refilled across
  the reviewer's send-backs (human ruling 2026-09-09, N11).
- A cycle that ends with no report raises: nothing is composed on the lead's behalf ([F6]).

**Containment (D1, A4, CLAUDE.md §9.3.8).** A worker whose turn ended in a `UnitTurnFailed` (a
`ModelCallFailed` or a `HarnessFault`) filed nothing: its slot is `None`, the lead receives only the
filed reports with their `sources`, and a peer's revision sees only filed peers. Before the cycle
that follows such a worker round the lead gets one runtime **notice** in its inbox naming who filed
nothing and what ended each (`_notify_lead`; navigation, never a receipt); a worker already told to
the lead by its own `HarnessFault` notice is skipped. With every worker failed the lead still runs on
no reports. A lead's `UnitTurnFailed` propagates (the graph's `analysis` node returns the pass to the
reviewer, A4b) after `lead_cycle` charges the credits its cycle spent (`cycle_outcome`, C3b) and,
when authoring could have run, the toolkit is reloaded and the workers' backends restarted (A4b
ruling (b)). `ReactBudgetExhausted` and any other exception propagate.

## Interfaces / Contracts
- `ConsensusStrategy` protocol: `async run(workers, lead, task) -> AnalystReport`.
- Worker objects provide `analyze(task, *, peer_reports=()) -> AnalystReport`.
- Lead objects provide one method: `run_cycle(task, reports, *, sources=None, rounds_left=0,
  author_budget=0, toolkit_root=None, worktree_base=None, direct_branch=None, colead=None,
  human_handler=None) -> LeadCycleOutcome`. `sources` names each report's worker, so the lead keys
  its per-worker figure catalog (V-4).
- The production strategy is built by `graph.runtime.default_consensus` (Phase 3 step 1 C3), and the
  invariant drivers call the same methods the run does: `lead_cycle`, `revision_task`,
  `author_budget`.
- Monitor events (optional `monitor`): `analyst.consensus.start`, `analyst.worker.failed` (level 2),
  `analyst.lead.notice`, `analyst.lead.cycle`, `analyst.lead.convergence`,
  `analyst.lead.adjudication`, `analyst.toolkit.reload_error`; a worker's events name it by its
  `agent_key` (C3).
- Live verification is opt-in (`--live`): a full run drives `DebateToConverge`
  (`tests/test_live_b_run.py`).

## Dependencies
- Internal: `auto_research.agents` (`UnitTurnFailed`, `HarnessFault`, `ModelCallFailed`),
  `auto_research.schemas`, `auto_research.monitor`.
- Depended on by: `graph` (`analysis` node, `default_consensus`), `tests/invariants/drivers.py`.

## Dictionary-level reference
- `WorkerLike`, `LeadLike`, `ConsensusStrategy` — the protocols above.
- `DebateToConverge(max_rounds=3, monitor=None, registry=None, tool_retry_cap=3,
  tool_author_cap=3, toolkit_root=None, worktree_base=None, direct_branch=None,
  human_handler=None, colead=None, run_control=None)` (frozen dataclass; `tool_retry_cap` accepted,
  unused). Methods:
  - `run(workers, lead, task) -> AnalystReport` — the pass (Architecture);
  - `author_budget() -> int` — credits left this analysis (0 without a toolkit);
  - `lead_cycle(lead, workers, reports, task, *, debate_round, failures=None, notify=True)` — one
    lead cycle on the filed reports, notice first when `notify`, credits charged on return or
    failure;
  - `revision_task(workers, task, index, reports, last_round=None) -> (task, peer_reports)` — worker
    `index`'s revision turn;
  - internals: `_initial_reports`, `_revision_round`, `_run_worker` (`None` on a
    `UnitTurnFailed`, recorded `analyst.worker.failed`), `_notify_lead`, `_resume_after_authoring`,
    `_reload_toolkit`, `_serves_target`, `_with_peer_tools`.
- Module functions: `_augment_with_authored_tool`, `_augment_with_failed_tool`,
  `_augment_with_probe` (the lead's `what_to_probe`, or a reviewer's `follow_up`, handed to every
  worker verbatim), `_filed(workers, reports) -> (sources, reports)`, `_peers_for`,
  `_peer_tool_summary`, `_source_keys`, `_failure_cause`.

## Changelog
Compacted 2026-11-21 (D1); detail in git history.
- 2026-05-26 -> 2026-09-25 — Phases 1–2: `DebateToConverge` (cap 3, lead adjudication, figure
  propagation); lead authoring and one rerun per chain (A8), rerun on ≥1 commit (A11); `LeadLike` →
  `run_cycle`, the lead's report as its decision; `IODebateToConverge` deleted. Rulings: N11
  per-analysis author credits, never refilled (human 2026-09-09); F9 the chain continues past a failed
  link; ruling 18 commit and rework separate.
- 2026-10-18 -> 2026-11-11 — a worker's failed model call contained (D1, A4), the lead's failure
  reloads the toolkit and charges its spent credits (A4b, C3b); the peer-tool summary per worker
  (B8); reload errors named (`analyst.toolkit.load_error`); stale live files deleted (ruling D23;
  `tests/test_full_suite.py` deleted by human ruling 2026-11-11).
- 2026-11-18 -> 2026-11-21 — Phase 3 step 1: the debate contains `UnitTurnFailed` (A2) and tells the
  lead of a worker round's missing workers once (A3); C3: `author_budget`, `lead_cycle`,
  `revision_task` as methods the run and the invariant drivers share; worker events name the worker
  by its `agent_key`. Body rewritten for the forms retired in 2026-09 (D1).
- 2026-11-22 — Phase 3 step 3 (L1g-a): `_reload_toolkit` reloads the run's registry and each
  registry serving the committed toolkit once (load errors gathered across them), restarting only the
  workers on that toolkit (`_serves_target`).
- 2026-11-22 — Step 3 L1g-a (review): `lead_cycle` hands the lead its task with the run's tool
  catalogue (`sandbox.registry.with_catalogue`).
- 2026-11-22 — L1g joint re-review: the lead is offered the coding pipeline (`toolkit_root`) only when a
  worker on the target toolkit files a tool request (`_requested_on_target`); a committed tool is noted
  only on the rerun tasks of the workers on the target (`_initial_reports(authored=)`).

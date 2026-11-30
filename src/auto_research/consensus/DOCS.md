# `auto_research.consensus` — analyst-worker debate

## Purpose
Drives the analyst workers and the lead to a filed analysis report through bounded debate, behind a
swappable `ConsensusStrategy` interface (CLAUDE.md §8). The strategy owns every count (the round
cap, the worker reruns); the lead's report owns the decision. A landed tool reaches each worker at
its next fresh turn (`units.unit.Unit.take_toolkit`, row K7), never through the strategy.

## Architecture
**`DebateToConverge`**, one analysis pass:
- Each worker runs one turn (`AnalystWorkerAgent.analyze`, its own ReAct loop over its execution
  backend) and files an `AnalystReport`; the strategy executes no tool itself.
- The lead takes one **cycle** (`lead.run_cycle`): one loop over one conversation that ends on an
  accepted `turn_end`. **Its report is its decision** (A3): `rework=true` with its `what_to_probe`
  brief sends the workers back for another round; `rework=false` makes the report the analysis result.
- A rework round hands every worker the lead's probe verbatim (`_augment_with_probe`) and, per
  worker, a truncated summary of its PEERS' last tool results (`_with_peer_tools`, B8; built per
  worker and per round, never written into the shared task, never shown to the lead) with its
  peers' filed reports (`revision_task`).
- Hard cap: `max_rounds` (default 3). The cycle is told the rounds left after it (`rounds_left`), and
  the lead's `turn_end` refuses `rework` with no round left (`lead_turn_problems`), so a lead at the
  cap files the result.
- **Briefs on the debate's edges** (row BR, CLAUDE.md §9.8): the strategy reads each unit's filed
  briefs (`Unit.filed_briefs`), never a report field: each filing worker's `tool_request` brief goes to
  the lead's cycle by worker key (`run_cycle(..., tool_requests=)`, `_tool_requests`); authoring is
  offered on every cycle of a run with a pipeline target (any time for a holder, CLAUDE.md §9.7 Kind B, row K5;
  the old offer gate `_requested_on_target` is retired); the lead's
  `what_to_probe` brief (`_probe`) goes to every worker verbatim (`_augment_with_probe(task, report,
  probe)`). A graph edge hands the filed brief in the receiver's task as before; a spawn edge puts it
  in the parent's inbox (`units.spawn`); step 6a (routes as per-seat `assign_to` over children)
  unifies the two transports.
- **Authoring** (when `toolkit_root` is set): a worker's `tool_request` brief is the lead's to triage;
  inside its cycle the lead may brief a coding chain (`author_chain`), drive each link through the
  CI pipeline and the co-lead review (`agents/DOCS.md`), and go on. A cycle with ≥1 commit (or one
  that authored a chain) is followed by `_resume_after_authoring`: a failure note on the task for each
  link that did not commit (`_augment_with_failed_tool`), then the workers rerun **once**; each
  rerun is a fresh turn, so the worker's own view of the toolkit moves to the landed head there and
  the chain's ruled notice opens its task (row K7, `units.unit.Unit.take_toolkit`; the strategy
  reloads and restarts nothing). The run's `registry` (the lead's catalogue) is read again at each
  cycle when a checkout moved (`ToolkitRegistry.refresh`); with nothing committed
  but credits left they rerun on the failure note; with credits spent and nothing committed (the
  cycle's `outcome.author_budget`, the pool as the cycle left it) the rerun is skipped (A11) and the
  next cycle judges the existing reports. The strategy counts no credit (row K5): each link opened
  spends one from the target toolkit's pool (`units.pipeline.ToolkitQueue`, `tool_author_cap` per
  toolkit per run, kept on the run's table and shared by every holder), so the pool bounds the
  reruns, never refilled across the reviewer's send-backs (human ruling 2026-09-09, N11).
- A cycle that ends with no report raises: nothing is composed on the lead's behalf ([F6]).

**Containment (D1, A4, CLAUDE.md §9.3.8).** A worker whose turn ended in a `UnitTurnFailed` (a
`ModelCallFailed` or a `HarnessFault`) filed nothing: its slot is `None`, the lead receives only the
filed reports with their `sources`, and a peer's revision sees only filed peers. Before the cycle
that follows such a worker round the lead gets one runtime **notice** in its inbox naming who filed
nothing and what ended each (`_notify_lead`; navigation, never a receipt); a worker already told to
the lead by its own `HarnessFault` notice is skipped. With every worker failed the lead still runs on
no reports. A lead's `UnitTurnFailed` propagates (the graph's `analysis` node returns the pass to the
reviewer, A4b; the credits its cycle spent stay spent on the toolkit's pool); a tool its chain landed
reaches each worker at its next fresh turn, as after any landing (row K7, replacing A4b ruling (b)'s
reload).
`ReactBudgetExhausted` and any other exception propagate.

**Re-executed on a resume, never restored** (step 5 R2f; design R1, the orchestration row). Given
the graph's `step`, every unit turn of a pass carries a key: worker turns
`analysis@<step>/r<w>/<worker>/<phase>` (`w` the pass's worker round: the initial round 0, each
revision or rerun +1; `phase` `initial|revision|rerun`), lead cycles `analysis@<step>/lead/<n>` (`n`
from 0); a unit answers a key it finished from its own record (`units.unit.keyed_turn`), so a pass
re-run after a crash re-spends nothing finished and re-reaches its round. The pass reads only what
its calls returned: each worker's tool results are taken as its call returns (`_Pass.results`; a call
answered from its record restores them first, R2d), never re-read off the units at a round's start.
The lead's notice has the id `notice/<step>/<w>`, so a re-executed pass puts it once (the inbox
dedupes by id, R2c). Before each keyed call `_Pass.issue` checks the path: a key its unit never ran
while the unit ran a key of this pass not yet re-issued is a **divergence**; so is a pass that ends
(the lead filed its result, or its failure ends the pass) with a key of the pass a unit ran left
un-reissued (`_Pass.close`): recorded `orch.resume.diverged` (team `orchestration`, level 1,
`{key, ran}`, `key` `null` at the pass's end) and raised `ResumeDiverged`, so the resume is refused
(Temporal's non-determinism rule). The author credits are no state of the pass (row K5): each
toolkit's pool is replayed from the ledger's `pipeline.link.open` / `pipeline.link.refund` lines by
the run's table (`units.run.Run.restore`), so a resume never refills them ([A30]).

## Interfaces / Contracts
- `ConsensusStrategy` protocol: `async run(workers, lead, task, *, step=None) -> AnalystReport`
  (the graph passes `step`).
- Worker objects provide `analyze(task, *, peer_reports=(), key=None) -> AnalystReport`.
- Lead objects provide one method: `run_cycle(task, reports, *, sources=None, rounds_left=0,
  toolkit_root=None, worktree_base=None, direct_branch=None, colead=None,
  human_handler=None, key=None, tool_requests=None) -> LeadCycleOutcome` (its `author_budget` the
  credits its toolkit's pool has left as the cycle ends). `sources` names each report's worker, so the
  lead keys its per-worker figure catalog (V-4).
- The production strategy is built by `graph.runtime.default_consensus` (Phase 3 step 1 C3), and the
  invariant drivers call the same methods the run does: `lead_cycle`, `revision_task`.
- Monitor events (optional `monitor`): `analyst.consensus.start`, `analyst.worker.failed` (level 2),
  `analyst.lead.notice`, `analyst.lead.cycle`, `analyst.lead.convergence`,
  `analyst.lead.adjudication`, `orch.resume.diverged`; a worker's
  events name it by its `agent_key` (C3). A re-executed pass records its events again.
- Live verification is opt-in (`--live`): a full run drives `DebateToConverge`
  (`tests/test_live_b_run.py`).

## Dependencies
- Internal: `auto_research.agents` (`UnitTurnFailed`, `HarnessFault`, `ModelCallFailed`),
  `auto_research.schemas`, `auto_research.monitor`.
- Depended on by: `graph` (`analysis` node, `default_consensus`), `tests/invariants/drivers.py`.

## Dictionary-level reference
- `WorkerLike`, `LeadLike`, `ConsensusStrategy` — the protocols above.
- `DebateToConverge(max_rounds=3, monitor=None, registry=None, tool_retry_cap=3,
  toolkit_root=None, worktree_base=None, direct_branch=None,
  human_handler=None, colead=None, run_control=None)` (frozen dataclass; `tool_retry_cap` accepted,
  unused). Methods:
  - `run(workers, lead, task, *, step=None) -> AnalystReport` — the pass (Architecture); `step`
    keys its turns;
  - `lead_cycle(lead, workers, reports, task, *, debate_round, failures=None, notify=True,
    pass_=None)` — one lead cycle on the filed reports, notice first when `notify`, its pipeline
    target (`toolkit_root`) offered on every cycle; its catalogue from `_lead_catalogue` (the recorded
    text for a key the lead ran, else the refreshed run registry, recorded `analyst.lead.catalogue`);
  - `revision_task(workers, task, index, reports, last_round=None) -> (task, peer_reports)` — worker
    `index`'s revision turn;
  - internals: `_initial_reports`, `_revision_round`, `_run_worker` (`None` on a
    `UnitTurnFailed`, recorded `analyst.worker.failed`), `_notify_lead`, `_resume_after_authoring`,
    `_with_peer_tools`.
- Module functions: `_augment_with_failed_tool`,
  `_augment_with_probe(task, verdict, probe)` (the lead's `what_to_probe` brief and its report's
  rationale, handed to every worker verbatim), `_filed_briefs`, `_probe`, `_tool_requests`, `_filed(workers, reports) -> (sources, reports)`, `_peers_for`,
  `_peer_tool_summary`, `_source_keys`, `_key_of`, `_failure_cause`, `_tool_results` (the units'
  attribute snapshot, kept for `revision_task` without `last_round` and the drivers).
- `ResumeDiverged(RuntimeError)`; `_Pass(step, results, round, cycles, issued)` — a pass in
  progress (`worker_key`, `lead_key`, `notice_id`, `issue`, `close`).

## Changelog
Compacted 2026-11-21 (D1) and 2026-11-30 (by period); detail in git history.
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
- 2026-11-22 — Phase 3 step 3 (L1g-a, its review and the L1g joint re-review): `_reload_toolkit`
  reloads the run's registry and each registry serving the committed toolkit once (load errors gathered
  across them), restarting only the workers on that toolkit (`_serves_target`); `lead_cycle` hands the
  lead its task with the run's tool catalogue (`sandbox.registry.with_catalogue`); the lead is offered
  the coding pipeline (`toolkit_root`) only when a worker on the target toolkit files a tool request
  (`_requested_on_target`), and a committed tool is noted only on the rerun tasks of the workers on the
  target (`_initial_reports(authored=)`).
- 2026-11-23 — Step 5 R2f: the pass is re-executed on a resume: `run(step=, credits=)` keys every
  worker and lead turn (`analysis@<step>/r<w>/<worker>/<phase>`, `analysis@<step>/lead/<n>`), takes
  each worker's tool results as its call returns, puts the lead's notice as `notice/<step>/<w>`, refuses
  a diverged path (`orch.resume.diverged`, `ResumeDiverged`), and charges a holder the graph seeds from
  `ResearchState.author_credits_spent` (`_AuthorCredits` → `AuthorCredits`; closes [A30] for resume).
- 2026-11-23 — R2f review fixes: `key`/`step`/`credits` in the protocols and passed unconditionally
  (`accepted` removed); `_Pass.close`: a pass ending before re-reaching a recorded key is a divergence.
- 2026-11-23 — Row BR: the debate reads the units' filed briefs (`_filed_briefs`, `_probe`,
  `_tool_requests`); `LeadLike.run_cycle` takes `tool_requests`; `_augment_with_probe` takes the probe;
  `_resume_after_authoring(..., probe=)`.
- 2026-11-23 — Row BR review: `revision_task(..., requests=None) -> (task, peer_reports, peer_requests)`
  (each peer's `tool_request` brief of the round, read before the round's workers run,
  `_round_requests`), given to a revising worker as `analyze(..., peer_requests=)` when any is filed
  (parity: workers saw their peers' requests in their reports before BR); `_augment_with_probe` adds the
  probe brief's version line (the workers' record of the version read).
- 2026-11-24 — Row RC0 review (F3): a worker's account-wide failure (a run incident: the account, or a
  store that does not answer a brief's record check) is re-raised by the debate, never carried on as
  that worker's failure; the run stops.
- 2026-11-29 — Phase 3 step 6 row K5: the strategy counts no author credit: `AuthorCredits`, `author_budget`, `run(credits=)`, `_Pass.credits`, `tool_author_cap` and `lead_cycle`'s charge lines removed (each toolkit's pool, `units.pipeline.ToolkitQueue` on the run's table, is drawn as links open and replayed from the ledger); the offer gate `_requested_on_target` retired (authoring offered on every cycle of a run with a pipeline target, CLAUDE.md §9.7 Kind B).
- 2026-11-29 — Phase 3 step 6 row K7: the debate reloads nothing. `_reload_toolkit`, `_serves_target`, the failure-path reload after a lead's failed cycle (with its `analyst.toolkit.reload_error`) and `_augment_with_authored_tool` retired; `_initial_reports` lost `authored=`. A landed tool reaches each reran worker at its fresh turn (its pinned view moved, the chain's ruled notice in its first message; `units.unit.Unit.take_toolkit`); `lead_cycle` refreshes the run's registry (`ToolkitRegistry.refresh`) before the lead's catalogue. The rerun after a commit is unchanged.
- 2026-11-29 — Row K7 (K8's finding, main's ruling): a lead cycle re-issued under a key the lead ran reads the catalogue its record holds (`_lead_catalogue`: each fresh key's catalogue text recorded `analyst.lead.catalogue {key, catalogue}`, read back by `_recorded_catalogue`), so a tool landed since never changes the re-executed cycle's arguments (KeyDiverged); a fresh key reads the run's registry, refreshed when a checkout moved.

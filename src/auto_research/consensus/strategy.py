"""Debate-to-converge consensus strategy."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from auto_research.agents.roles import HarnessFault, ModelCallFailed, UnitTurnFailed  # noqa: F401
from auto_research.monitor import RunMonitor
from auto_research.sandbox.registry import with_catalogue
from auto_research.schemas import (
    AnalysisTask,
    AnalystReport,
    ToolResult,
)


class WorkerLike(Protocol):
    """Worker interface needed by consensus."""

    async def analyze(
        self,
        task: AnalysisTask,
        *,
        peer_reports: Sequence[AnalystReport] = (),
        key: str | None = None,
    ) -> AnalystReport:
        """Produce or revise one analysis report (``key``: the turn's key, step 5 R2f). A revision with
        a peer's ``tool_request`` brief is also given ``peer_requests`` (aligned with
        ``peer_reports``; ``None`` for a peer that filed none)."""


class LeadLike(Protocol):
    """Lead interface needed by consensus — one cycle, one call.

    The five separate actions this used to name (judge convergence, adjudicate, decide authoring,
    drive it, finalize an honest failure) are branches the lead now takes *inside* one ReAct loop
    by filing a form, so consensus asks for a cycle and reads which form came back. What consensus
    keeps is the counting: the round cap, the authoring budget, and the reload/restart/rerun.
    """

    async def run_cycle(
        self,
        task: AnalysisTask,
        reports: Sequence[AnalystReport],
        *,
        sources: Sequence[str] | None = None,
        rounds_left: int = 0,
        author_budget: int = 0,
        toolkit_root: Path | None = None,
        worktree_base: Path | None = None,
        direct_branch: str | None = None,
        colead: Any | None = None,
        human_handler: Any | None = None,
        key: str | None = None,
        tool_requests: Mapping[str, Any] | None = None,
    ) -> Any:
        """Run one cycle and return its :class:`~auto_research.agents.react.LeadCycleOutcome`.

        ``sources`` names each report's worker (V-4), so the lead keys its per-worker figure
        catalog and can cite any worker's figure from any round. ``tool_requests``: the
        ``tool_request`` brief each of those workers filed, by worker key (CLAUDE.md §9.8).
        ``rounds_left`` and ``author_budget`` are the caps consensus owns; the rest is the
        authoring wiring the lead needs to build a session per chain link (§9.9: that code, never
        the model, issues git).
        """


class ConsensusStrategy(Protocol):
    """Consensus policy interface."""

    async def run(
        self,
        workers: Sequence[WorkerLike],
        lead: LeadLike,
        task: AnalysisTask,
        *,
        step: int | None = None,
        credits: AuthorCredits | None = None,
    ) -> AnalystReport:
        """Run consensus and return a final report (``step``: the graph's step, keying the pass's
        turns; ``credits``: the run's author credits, charged by the pass; step 5 R2f)."""


@dataclass
class AuthorCredits:
    """How many authoring credits the run's analysis has already spent (N11: never refilled).

    A mutable holder, because :class:`DebateToConverge` is frozen. In a run the graph holds the
    count (``ResearchState.author_credits_spent``, step 5 R2f) and hands each pass a holder seeded
    from it; a caller outside the graph uses the strategy's own, which survives every re-entry of
    ``run()`` that a reviewer send-back causes.
    """

    spent: int = 0


class ResumeDiverged(RuntimeError):
    """A resumed pass asked a unit for a turn under a key it never ran while it ran a later key of the
    same pass: the re-execution took another path than the run it resumes (design R1, the
    orchestration row; Temporal's non-determinism rule). The resume is refused."""


@dataclass
class _Pass:
    """One analysis pass in progress (one ``run()``): its graph step (``None`` outside the graph:
    no keys), the credits it charges, its worker rounds (each a key segment ``r<w>``) and lead cycles
    (``lead/<n>``), each worker's tool results of the latest round (the peers' summary), and the keys
    it issued (the divergence check)."""

    step: int | None
    credits: AuthorCredits
    results: list[list[ToolResult]]
    round: int = -1
    cycles: int = 0
    issued: set[str] = field(default_factory=set)

    def worker_key(self, worker: Any, index: int, phase: str) -> str | None:
        return None if self.step is None else f"analysis@{self.step}/r{self.round}/{_key_of(worker, index)}/{phase}"

    def lead_key(self) -> str | None:
        return None if self.step is None else f"analysis@{self.step}/lead/{self.cycles}"

    def notice_id(self) -> str | None:
        return None if self.step is None else f"notice/{self.step}/{self.round}"

    def _ran(self, unit: Any) -> list[str]:
        """The keys of this pass ``unit`` holds a turn of (its record, ``Unit.turns``), in order."""
        turns = getattr(unit, "turns", None)
        if self.step is None or not isinstance(turns, Mapping):
            return []
        prefix = f"analysis@{self.step}/"
        return list(dict.fromkeys(r.key for r in turns.values()
                                  if isinstance(getattr(r, "key", None), str) and r.key.startswith(prefix)))

    async def issue(self, unit: Any, key: str | None, monitor: Any) -> None:
        """Refuse a key ``unit`` never ran while it ran a key of this pass the pass has not re-issued
        yet (:meth:`_diverged`); else note it issued."""
        if key is None:
            return
        ran = self._ran(unit)
        ahead = [k for k in ran if k not in self.issued]
        if key not in ran and ahead:
            await self._diverged(unit, monitor, ahead, key=key)
        self.issued.add(key)

    async def close(self, units: Sequence[Any], monitor: Any) -> None:
        """At the pass's end: a key of this pass a unit ran and the pass never re-issued means the
        re-execution took another path (:meth:`_diverged`), never a turn silently left behind."""
        for unit in units:
            left = [k for k in self._ran(unit) if k not in self.issued]
            if left:
                await self._diverged(unit, monitor, left)

    async def _diverged(self, unit: Any, monitor: Any, ran: list[str], *, key: str | None = None) -> None:
        """Record ``orch.resume.diverged {key, ran}`` and raise :class:`ResumeDiverged`."""
        name = getattr(unit, "agent_key", None) or "unit"
        what = (f"{name} was asked for {key}, which it never ran, while it ran {', '.join(ran)}" if key
                else f"the pass ended without re-reaching what {name} ran: {', '.join(ran)}")
        if monitor is not None:
            await monitor.record("orchestration", "orch.resume.diverged", level=1,
                                 summary=f"Resume refused: {what}", actor=getattr(unit, "agent_key", None),
                                 data={"key": key, "ran": ran})
        raise ResumeDiverged(f"the resumed pass diverged ({what}); the run took another path and cannot resume")


@dataclass(frozen=True)
class DebateToConverge:
    """Bounded analyst debate with lead convergence checks.

    Each worker's ``analyze()`` runs its own ReAct tool loop and returns a report grounded in
    real tool results (with the loop's figures attached), so this strategy executes no tools
    itself. Between rounds each worker's task gains a summary of what its PEERS' tools returned
    last round (:meth:`_with_peer_tools`), built per worker and never written back into the
    shared task. ``registry`` is reloaded after a chain commits (:meth:`_reload_toolkit`), so
    the reran workers can call the new tool; ``tool_retry_cap`` is accepted for call-site
    compatibility and unused (the worker's loop self-corrects).
    """

    max_rounds: int = 3
    monitor: RunMonitor | None = None
    registry: Any | None = None  # ToolkitRegistry | None — used for reload() after authoring
    tool_retry_cap: int = 3  # accepted, unused (the worker's react loop self-corrects)
    # --- Phase-2 step-7 authoring/resume (§9.10). All optional: when toolkit_root is unset
    # the strategy behaves exactly as Phase-1 debate (no authoring path). ---
    tool_author_cap: int = 3  # max authoring attempts per ANALYSIS (the 3-gap chain bound)
    # Credits already spent, carried across `run()` calls (N11). `tool_author_cap` is documented
    # as a per-analysis ceiling, but the budget used to be a local initialised inside `run()`, and
    # `run()` is re-entered on every reviewer send-back — so a send-back silently refilled it and
    # the real ceiling was `max_iterations x tool_author_cap` (36, not 12). Human ruling
    # 2026-09-09: per-analysis, never refilled. The strategy is built once per run
    # (`graph/builder.py`, `graph/runtime.py`) and the node closes over it. In a run the graph's
    # state holds the count and hands `run()` a holder of its own (`credits=`, step 5 R2f, so a
    # resume folds it back); this one serves a caller outside the graph. A mutable holder because the
    # strategy itself is frozen.
    _credits: AuthorCredits = field(default_factory=AuthorCredits)
    toolkit_root: Path | None = None
    worktree_base: Path | None = None
    direct_branch: str | None = None  # runtime authoring branch (e.g. "ai"); None ⇒ worktree mode
    human_handler: Any | None = None
    colead: Any | None = None  # GPT co-lead; None ⇒ propose_and_pr builds one from config
    # Carried so the lead can publish its live authoring session for interrupt cleanup; a /stop is
    # never *polled* here — it cancels the run task (``RunControl.interrupt``).
    run_control: Any | None = None

    async def run(
        self,
        workers: Sequence[WorkerLike],
        lead: LeadLike,
        task: AnalysisTask,
        *,
        step: int | None = None,
        credits: AuthorCredits | None = None,
    ) -> AnalystReport:
        """Run worker debate until the lead files a report, authoring tools as needed.

        Workers gather evidence via their own tool loops inside ``analyze()``. The lead then takes
        one **cycle** — a single ReAct loop over a single conversation (``run_cycle``) in which it
        investigates, may brief the coding pipeline with ``author_chain``, and ends on
        ``turn_end``. Its filed report *is* its decision (A3): ``rework`` true with
        its ``what_to_probe`` brief asks for another round, ``rework`` false is the result. This method acts
        on the outcome (``LeadCycleOutcome``) and owns every count: the debate round cap, the
        authoring budget, the registry reload, the sandbox restart and the worker rerun. The loop
        chooses *what*; this chooses *how many times*.

        A cycle that briefed a chain ends before judging, because a committed tool is evidence
        the current reports predate: the workers rerun **once** on whatever committed (or on the
        failure note) and the lead judges the fresh reports in the next cycle (A8/A11). Bounded by
        ``tool_author_cap``, which does not consume debate rounds. The rerun is driven by the
        **commit count** as well as by the brief: a report filed while a chain had committed tools
        still needs those tools callable before any report is final.

        ``step`` (the graph's step of this pass, step 5 R2f): every unit turn of the pass carries a
        key, ``analysis@<step>/r<w>/<worker>/<phase>`` (``w`` the pass's worker round) and
        ``analysis@<step>/lead/<n>``, and the lead's notice the id ``notice/<step>/<w>``, so a pass
        re-executed on a resume re-spends no finished turn; it reads only what each call returned.
        ``credits``: the holder the pass charges (the graph's count); default the strategy's own.
        """

        if not workers:
            raise ValueError("at least one worker is required")
        if self.max_rounds < 1:
            raise ValueError("max_rounds must be at least 1")

        await _record(
            self.monitor,
            "analyst.consensus.start",
            level=5,
            summary="Analyst debate started",
            data={"task": task, "worker_count": len(workers), "max_rounds": self.max_rounds},
        )

        # --- initial reports (each worker runs its own tool loop internally) ---
        # What ended each worker that filed nothing in the latest worker round (its cause, for the
        # lead's notice); refilled by every round, local to this analysis.
        failures: dict[str, UnitTurnFailed] = {}
        pass_ = _Pass(step=step, credits=credits if credits is not None else self._credits,
                      results=[[] for _ in workers])
        reports = await self._initial_reports(workers, task, failures=failures, pass_=pass_)

        debate_round = 0
        # The worker round the lead was last told about: each worker round makes a new reports
        # list, and a cycle that reruns no worker (credits spent, nothing committed) keeps the
        # list, so the same missing workers are told once.
        told: list[AnalystReport | None] | None = None
        while True:
            # Only the workers that filed reach the lead (D1): a worker whose turn a provider
            # error ended filed nothing, and nothing is filed on its behalf. The lead is told who
            # is missing, so a thinner set reads as a failure and never as agreement.
            try:
                outcome = await self.lead_cycle(
                    lead, workers, reports, task, debate_round=debate_round, failures=failures,
                    notify=reports is not told, pass_=pass_,
                )
            except UnitTurnFailed:
                # The lead's turn ended on a failed model call (A4b): the pass returns to the
                # reviewer without a report (its spent credits are charged by `lead_cycle`). A tool
                # its chain committed before the failure must be callable in the next pass, and the
                # cycle's commit count went with the failure, so whenever authoring could have run
                # the toolkit is reloaded and the workers' backends restarted (ruling (b)).
                if self.toolkit_root is not None:
                    try:
                        await self._reload_toolkit(workers)
                    except Exception as reload_exc:  # noqa: BLE001 — the lead's failure is the news
                        # Said loudly, and the lead's failure still reaches the graph node, which
                        # returns the pass to the reviewer.
                        await _record(
                            self.monitor, "analyst.toolkit.reload_error", level=1,
                            summary=f"Reloading the toolkit after the lead's failure failed: "
                            f"{reload_exc!r}",
                            data={"error": repr(reload_exc)},
                        )
                await pass_.close([*workers, lead], self.monitor)  # the pass ends here
                raise
            told = reports
            author_budget = outcome.author_budget
            report = outcome.report
            await _record(
                self.monitor,
                "analyst.lead.cycle",
                level=6,
                summary=(
                    f"Lead ended its cycle ({outcome.filed or 'nothing filed'}); "
                    f"rework={bool(getattr(report, 'rework', False))}, "
                    f"committed={outcome.committed}"
                ),
                actor="analyst_lead",
                data={
                    "filed": outcome.filed,
                    "round_index": debate_round + 1,
                    "committed": outcome.committed,
                    "author_budget": author_budget,
                    "decision": outcome.decision,
                    # The report IS the decision (A3), so the scoring pass reads these two rather
                    # than scraping a decision tool's arguments (A11 in the build order).
                    "rework": bool(getattr(report, "rework", False)),
                    "status": getattr(report, "status", None),
                },
            )

            if outcome.authored_chain or outcome.committed >= 1:
                # Acting on the commit count, NOT only on which form was filed: an honest
                # terminal (§9.6) is reachable from inside the authoring stage, and filing it
                # there ends the CHAIN, never the analysis. Whatever committed still has to
                # become callable before any report is final — [A11] is the only thing that
                # makes a freshly authored tool usable in the same run, and gating the resume
                # on `authored_chain` alone let a mid-chain terminal discard it (observed live:
                # two gated, approved, committed tools returned `exit 127 Tool not registered`).
                # Terminates: each pass here needs ≥1 commit and every commit spends an author
                # credit, so `tool_author_cap` bounds how often this branch can be taken.
                reports, task = await self._resume_after_authoring(
                    workers, task, outcome, reports, failures=failures, pass_=pass_, probe=_probe(lead)
                )
                continue

            if outcome.wants_another_round and debate_round + 1 < self.max_rounds:
                debate_round += 1
                await _record(
                    self.monitor,
                    "analyst.lead.convergence",
                    level=7,
                    summary=f"Lead sent the analysts back for round {debate_round + 1}",
                    actor="analyst_lead",
                    data={
                        "round_index": debate_round,
                        "what_to_probe": _probe(lead),
                    },
                )
                task = _augment_with_probe(task, outcome.report, _probe(lead))
                reports = await self._revision_round(workers, task, reports, debate_round,
                                                     failures=failures, pass_=pass_)
                continue

            if outcome.report is None:
                # Nothing the lead produced: no report written, and none composed on its behalf.
                # Composing one here would put a runtime-authored report into the record, which
                # sits closer to fabrication than the failure it hides ([F6]).
                raise RuntimeError(
                    "the analyst lead ended its cycle without writing a report "
                    f"(filed={outcome.filed!r}); nothing was written to stand in for it"
                )
            await _record(
                self.monitor,
                "analyst.lead.adjudication",
                level=5,
                summary="Lead filed the final analyst report",
                actor="analyst_lead",
                data={
                    "report": outcome.report,
                    "round_index": debate_round + 1,
                    "filed": outcome.filed,
                },
            )
            await pass_.close([*workers, lead], self.monitor)
            return outcome.report

    def author_budget(self, credits: AuthorCredits | None = None) -> int:
        """The author credits this analysis has left: none without a toolkit, else the cap minus what
        earlier cycles of this analysis already spent (never refilled on re-entry, N11); ``credits``
        the holder counted (default the strategy's own)."""
        if self.toolkit_root is None:
            return 0
        return max(0, self.tool_author_cap - (credits if credits is not None else self._credits).spent)

    async def lead_cycle(
        self,
        lead: LeadLike,
        workers: Sequence[WorkerLike],
        reports: Sequence[AnalystReport | None],
        task: AnalysisTask,
        *,
        debate_round: int,
        failures: Mapping[str, BaseException] | None = None,
        notify: bool = True,
        pass_: _Pass | None = None,
    ) -> Any:
        """One cycle of the lead on the reports of the workers that filed (D1), aligned with
        ``workers``. With ``notify`` (once per worker round) the lead is first told which workers
        filed nothing and what ended each (``failures``, :meth:`_notify_lead`). The cycle gets the
        rounds the cap still allows after this one (what ``rework`` is measured against), the author
        credits left (:meth:`author_budget`) and the coding pipeline's target; the credits it spent
        are charged to this analysis, whether it filed or failed (C3b; per analysis, never
        refilled, N11). ``pass_`` (inside :meth:`run`): the pass's credits, the cycle's key and the
        notice's id."""
        credits = pass_.credits if pass_ is not None else self._credits
        if notify:
            await self._notify_lead(lead, workers, reports, failures,
                                    msg_id=pass_.notice_id() if pass_ is not None else None)
        task = with_catalogue(task, self.registry)  # the lead's: every toolkit's tools
        budget = self.author_budget(credits)
        sources, filed = _filed(workers, reports)
        requests = _tool_requests(workers, reports)
        key = pass_.lead_key() if pass_ is not None else None
        if pass_ is not None:
            await pass_.issue(lead, key, self.monitor)
            pass_.cycles += 1
        try:
            outcome = await lead.run_cycle(
                task,
                filed,
                key=key,
                sources=sources,
                # Rounds the cap still allows AFTER this cycle — what a rework report is measured
                # against, so the lead's turn_end validator refuses rework with the cap named.
                rounds_left=max(0, self.max_rounds - debate_round - 1),
                author_budget=budget,
                # The pipeline is offered when a worker on its target toolkit asks for a tool: a
                # tool it commits serves only the workers on that toolkit.
                toolkit_root=self.toolkit_root if self._requested_on_target(workers, reports) else None,
                worktree_base=self.worktree_base or self.toolkit_root,
                direct_branch=self.direct_branch,
                colead=self.colead,
                human_handler=self.human_handler,
                tool_requests=requests,
            )
        except UnitTurnFailed as exc:
            spent = getattr(exc, "cycle_outcome", None)
            if spent is not None:
                credits.spent += max(0, budget - spent.author_budget)
            raise
        credits.spent += max(0, budget - outcome.author_budget)
        return outcome

    def revision_task(
        self,
        workers: Sequence[WorkerLike],
        task: AnalysisTask,
        index: int,
        reports: Sequence[AnalystReport | None],
        last_round: Sequence[list[ToolResult]] | None = None,
        requests: Sequence[Any] | None = None,
    ) -> tuple[AnalysisTask, list[AnalystReport], list[Any]]:
        """Worker ``index``'s revision turn in a debate round: its task with what its peers' tools
        returned in ``last_round`` (:meth:`_with_peer_tools`), its peers' filed reports of the round
        (``reports``, aligned with ``workers``) and, aligned with those, each peer's ``tool_request``
        brief of that round (``requests``, aligned with ``workers``, default each worker's filed one:
        :func:`_round_requests`), ``None`` where a peer filed none (CLAUDE.md §9.8)."""
        requests = list(requests) if requests is not None else _round_requests(workers)
        peers = [i for i, report in enumerate(reports) if i != index and report is not None]
        return (self._with_peer_tools(workers, task, index, last_round), _peers_for(reports, index),
                [requests[i] for i in peers])

    async def _resume_after_authoring(
        self,
        workers: Sequence[WorkerLike],
        task: AnalysisTask,
        outcome: Any,
        reports_unchanged: list[AnalystReport | None],
        *,
        failures: dict[str, UnitTurnFailed] | None = None,
        pass_: _Pass | None = None,
        probe: str | None = None,
    ) -> tuple[list[AnalystReport | None], AnalysisTask]:
        """Rerun the workers once on whatever the chain committed (A8/A11); ``probe``: the cycle's
        ``what_to_probe`` brief, handed on when its report also asks for another round.

        Each authored link leaves a provenance note on the task so a reran worker uses the new
        tool rather than re-reporting the gap, and a non-commit leaves a failure note so the
        lead's next cycle adapts instead of repeating the plan. Discovery is reloaded and the
        sandboxes restarted only when ≥1 tool committed — there is new code to import only then;
        a chain that committed nothing still reruns so the workers see the failure note.
        """
        specs = list(outcome.decision.tool_specs) if outcome.decision is not None else []
        notes: list[tuple[Any, Any]] = []
        for spec, result in zip(specs, outcome.authored):
            if result.status == "committed":
                notes.append((spec, result))  # for the workers on the target toolkit only, below
            else:
                task = _augment_with_failed_tool(task, spec, result)
        # The two outcomes are separate branches on two budgets, but one report can carry both —
        # and when it does, the probe rides along here rather than being lost (ruling 18). The
        # rerun is still charged to an AUTHOR CREDIT, never to a debate round: charging a round
        # would let a three-link chain exhaust the debate cap, and charging nothing would make
        # rework unbounded. "The tool now exists, and here is what to point it at."
        if getattr(outcome.report, "rework", False):
            task = _augment_with_probe(task, outcome.report, probe)
        if outcome.committed >= 1:
            await self._reload_toolkit(workers)
        exhausted = outcome.committed == 0 and outcome.author_budget <= 0
        await _record(
            self.monitor,
            "analyst.tool.chain_resume",
            level=6,
            summary=(
                f"Resuming after authoring: committed={outcome.committed}, "
                f"budget_left={outcome.author_budget}"
            ),
            actor="analyst_lead",
            data={
                "committed": outcome.committed,
                "author_budget": outcome.author_budget,
                "rerunning_workers": not exhausted,
            },
        )
        if exhausted:
            # Credits spent with nothing ever committed: there is no capability to rerun on, and
            # rerunning would only re-surface the same gap at the cost of a full worker round. The
            # existing reports carry the failure notes, so the lead judges them and files its
            # honest terminal in the next cycle (§9.6). The same list, so the caller knows no
            # worker round ran and tells the lead nothing twice.
            return reports_unchanged, task
        reports = await self._initial_reports(workers, task, phase="rerun", failures=failures,
                                              authored=notes, pass_=pass_)
        return reports, task

    async def _reload_toolkit(self, workers: Sequence[WorkerLike]) -> None:
        """Make what the chain committed callable: reload discovery, restart each worker backend.

        The workers whose registry serves the toolkit the chain committed into (``toolkit_root``)
        have their registry reloaded and their backend restarted, each registry once (workers on one
        toolkit share one); a worker on another toolkit keeps its session. The run's registry
        (``registry``, the analysis task's catalogue) is reloaded too. With no ``toolkit_root``, or a
        registry that names no toolkits, every worker counts as touched. Load problems after the
        reload are said loudly (``analyst.toolkit.load_error``).
        """
        touched = [worker for worker in workers if self._serves_target(getattr(worker, "registry", None))]
        registries = list({id(r): r for r in (self.registry, *(getattr(w, "registry", None) for w in touched))
                           if r is not None and hasattr(r, "reload")}.values())
        broken: dict[str, str] = {}
        misnamed: list[str] = []
        unchecked: list[str] = []
        for registry in registries:
            registry.reload()
            broken.update(getattr(registry, "import_errors", None) or {})
            misnamed += [e for e in getattr(registry, "key_errors", None) or [] if e not in misnamed]
            unchecked += [e for e in getattr(registry, "manifest_errors", None) or [] if e not in unchecked]
        if broken:  # the commit's package (or another) now exposes no tools: say so loudly
            await _record(
                self.monitor, "analyst.toolkit.load_error", level=2,
                summary="toolkit packages expose no tools after the reload: "
                + "; ".join(f"{pkg} ({why})" for pkg, why in sorted(broken.items())),
                data={"import_errors": broken},
            )
        if misnamed:  # a key outside the toolkit contract is not served: say so loudly
            await _record(
                self.monitor, "analyst.toolkit.load_error", level=2,
                summary="manifest keys outside the toolkit's naming, not served after the reload: "
                + "; ".join(misnamed),
                data={"key_errors": misnamed},
            )
        if unchecked:  # a tool whose arguments declare no kind refuses every call: say so
            await _record(
                self.monitor, "analyst.toolkit.load_error", level=2,
                summary="toolkit arguments the input validator cannot check after the reload: "
                + "; ".join(unchecked),
                data={"manifest_errors": unchecked},
            )
        for worker in touched:
            sandbox = getattr(worker, "sandbox", None)
            if sandbox is not None and hasattr(sandbox, "restart"):
                await sandbox.restart()

    def _requested_on_target(self, workers: Sequence[WorkerLike], reports: Sequence[Any]) -> bool:
        """Whether a worker whose registry serves the pipeline's target filed a ``tool_request``
        brief with its report (``reports`` aligned with ``workers``)."""
        return any(report is not None and "tool_request" in _filed_briefs(worker)
                   and self._serves_target(getattr(worker, "registry", None))
                   for worker, report in zip(workers, reports))

    def _serves_target(self, registry: Any) -> bool:
        """Whether ``registry`` serves the toolkit the chain commits into (``toolkit_root``); True
        when either is unknown."""
        contracts = getattr(registry, "contracts", None)
        if self.toolkit_root is None or not callable(contracts):
            return True
        target = Path(self.toolkit_root).resolve()
        return any(Path(contract.root).resolve() == target for contract in contracts())

    async def _revision_round(
        self,
        workers: Sequence[WorkerLike],
        task: AnalysisTask,
        reports: list[AnalystReport | None],
        debate_round: int,
        *,
        failures: dict[str, UnitTurnFailed] | None = None,
        pass_: _Pass | None = None,
    ) -> list[AnalystReport | None]:
        """One debate round: every worker revises with its peers' filed reports in view.

        A worker whose previous turn failed is asked again: each round is a new turn (D1).
        """
        revised: list[AnalystReport | None] = []
        if failures is not None:
            failures.clear()
        pass_ = pass_ or _Pass(step=None, credits=self._credits, results=_tool_results(workers))
        pass_.round += 1
        # Every worker sees its peers' results of the SAME round — the one their reports came
        # from: the results each call of that round returned with (`_run_worker`), and the tool
        # requests each filed then (read before any worker of this round runs).
        last_round, requests = list(pass_.results), _round_requests(workers)
        for index, worker in enumerate(workers):
            revision, peer_reports, peer_requests = self.revision_task(
                workers, task, index, reports, last_round, requests)
            report = await self._run_worker(
                worker, index, revision, debate_round, peer_reports=peer_reports, phase="revision",
                failures=failures, pass_=pass_, peer_requests=peer_requests,
            )
            revised.append(report)
            if report is None:
                continue
            await _record(
                self.monitor,
                "analyst.worker.revision",
                level=7,
                summary=f"Analyst worker {index + 1} revised report",
                actor=_source_keys(workers)[index],  # the unit, so the event names its instance
                data={"round_index": debate_round, "report": report},
            )
        return revised

    async def _initial_reports(
        self, workers: Sequence[WorkerLike], task: AnalysisTask, *, phase: str = "initial",
        failures: dict[str, UnitTurnFailed] | None = None,
        authored: Sequence[tuple[Any, Any]] = (),
        pass_: _Pass | None = None,
    ) -> list[AnalystReport | None]:
        """Each worker produces an initial report via its own tool loop.

        Aligned with ``workers`` by index; ``None`` marks a worker whose turn a failed model
        call ended (D1, A4), so the others still report. ``authored``: the (brief, result) of each
        tool the chain committed, noted on the task of each worker on the pipeline's target toolkit
        (:meth:`_serves_target`), the only workers that can call it.
        """
        reports: list[AnalystReport | None] = []
        if failures is not None:
            failures.clear()
        pass_ = pass_ or _Pass(step=None, credits=self._credits, results=_tool_results(workers))
        pass_.round += 1
        last_round = list(pass_.results)
        for index, worker in enumerate(workers):
            # A rerun sees what its peers' tools returned in the round before; a first round has
            # no peers' round to see.
            worker_task = (
                self._with_peer_tools(workers, task, index, last_round)
                if phase == "rerun" else task
            )
            if authored and self._serves_target(getattr(worker, "registry", None)):
                for spec, result in authored:
                    worker_task = _augment_with_authored_tool(worker_task, spec, result)
            report = await self._run_worker(worker, index, worker_task, 0, phase=phase,
                                            failures=failures, pass_=pass_)
            reports.append(report)
            if report is None:
                continue
            await _record(
                self.monitor,
                "analyst.worker.initial_report",
                level=7,
                summary=f"Analyst worker {index + 1} produced initial report",
                actor=_source_keys(workers)[index],  # the unit, so the event names its instance
                data={"report": report},
            )
        return reports

    async def _run_worker(
        self,
        worker: WorkerLike,
        index: int,
        task: AnalysisTask,
        debate_round: int,
        *,
        peer_reports: Sequence[AnalystReport] | None = None,
        phase: str = "initial",
        failures: dict[str, UnitTurnFailed] | None = None,
        pass_: _Pass | None = None,
        peer_requests: Sequence[Any] = (),
    ) -> AnalystReport | None:
        """One worker's turn, or ``None`` when its recorded failure ended it unfiled (D1, A4, A2).

        Contains :class:`UnitTurnFailed` only, and never an account-wide one (a run incident,
        re-raised) — the worker's honest failure: a failed model call
        (``analyst_worker.<action>.model_call_failed``) or a fault in the runtime's own code
        (``analyst_worker.<action>.harness_fault``), each already in the ledger. The failure is put
        in ``failures`` under the worker's key, for the lead's notice. ``ReactBudgetExhausted`` and
        every other exception propagate unchanged.

        With ``pass_`` the turn carries its key and the tool results it returned with are kept as
        this round's (``pass_.results``; a turn answered from its record returns its recorded ones,
        step 5 R2d; a turn that filed nothing returned none).
        """
        key = pass_.worker_key(worker, index, phase) if pass_ is not None else None
        if pass_ is not None:
            await pass_.issue(worker, key, self.monitor)
            pass_.results[index] = []
        try:
            if peer_reports is None:
                report = await worker.analyze(task, key=key)
            elif any(request is not None for request in peer_requests):
                report = await worker.analyze(task, peer_reports=peer_reports, key=key,
                                              peer_requests=list(peer_requests))
            else:
                report = await worker.analyze(task, peer_reports=peer_reports, key=key)
            if pass_ is not None:
                pass_.results[index] = list(getattr(worker, "last_tool_results", None) or [])
            return report
        except UnitTurnFailed as exc:
            if exc.account_wide:
                # A run incident (the account, or a shared service such as the store: user ruling
                # 2026-11-23, two failure scopes): the run stops; the debate does not carry on.
                raise
            key = getattr(worker, "agent_key", None) or f"analyst_worker_{index}"
            if failures is not None:  # what ended it, for the lead's notice (`_notify_lead`)
                failures[key] = exc
            await _record(
                self.monitor,
                "analyst.worker.failed",
                # The unit's own `model_call_failed` / `harness_fault` event is the level-1 line;
                # this one records that the debate carried on.
                level=2,
                summary=(
                    f"{key} filed no report this round ({_failure_cause(exc)}: "
                    f"{type(exc.cause).__name__}); the debate carries on with the workers that "
                    "filed"
                ),
                actor=key,
                data={
                    "round_index": debate_round,
                    "error": repr(exc.cause),
                    "error_type": type(exc.cause).__name__,
                    "status_code": exc.status_code,
                    "phase": phase,
                },
            )
            return None

    async def _notify_lead(
        self,
        lead: LeadLike,
        workers: Sequence[WorkerLike],
        reports: Sequence[AnalystReport | None],
        failures: Mapping[str, BaseException] | None = None,
        *,
        msg_id: str | None = None,
    ) -> None:
        """Tell the lead, through its inbox, which workers filed nothing this round (D1), and what
        ended each (``failures``, by worker key). A worker whose harness fault the unit itself
        already told the lead of (``HarnessFault.told``) is left out.

        A runtime notice (kind ``notice``): navigation, never a receipt. Delivered at the first
        boundary of the lead's next loop. No-op when every worker filed. ``msg_id``: the put's
        deterministic id (``notice/<step>/<w>``), so a pass re-executed on a resume puts it once.
        """
        keys = _source_keys(workers)
        missing = [key for key, report in zip(keys, reports) if report is None]
        if not missing:
            return
        control = getattr(lead, "run_control", None)
        if control is None and callable(getattr(lead, "ensure_run_control", None)):
            control = lead.ensure_run_control()
        if control is None:
            return
        lead_key = getattr(lead, "agent_key", None) or "analyst_lead"
        filed = [key for key, report in zip(keys, reports) if report is not None]
        failures = failures or {}
        # A worker whose harness fault the unit itself already told the lead of is not told twice.
        missing = [key for key in missing
                   if not (isinstance(failures.get(key), HarnessFault) and failures[key].told == lead_key)]
        if not missing:
            return
        causes = {_failure_cause(failures.get(key), ended=True) for key in missing}
        if len(causes) == 1:
            what = f"{causes.pop()} {'its' if len(missing) == 1 else 'their'} turn"
            head = f"{', '.join(missing)} filed no report in the latest worker round: {what}."
        else:
            head = "These workers filed no report in the latest worker round: " + "; ".join(
                f"{key} ({_failure_cause(failures.get(key), ended=True)} its turn)" for key in missing
            ) + "."
        text = (
            f"{head} The reports in this "
            f"cycle come from: {', '.join(filed) if filed else 'no worker'}. Weigh the analysis "
            "as one with these workers missing."
        )
        control.add_steer(lead_key, text, sender="runtime", kind="notice", msg_id=msg_id)
        await _record(
            self.monitor,
            "analyst.lead.notice",
            level=4,
            summary=f"Lead told that {', '.join(missing)} filed no report this round",
            actor=lead_key,
            data={"missing": missing, "filed": filed, "message": text},
        )

    def _with_peer_tools(
        self,
        workers: Sequence[WorkerLike],
        task: AnalysisTask,
        index: int,
        last_round: Sequence[list[ToolResult]] | None = None,
    ) -> AnalysisTask:
        """Worker ``index``'s task: the shared task plus what its PEERS' tools returned last round.

        Built per worker and per round from each worker's ``last_tool_results``, never written
        back into the shared task (B8): the summary used to be appended to the shared
        ``instructions`` after every round, so it stacked round on round, carried each worker's own
        calls back to it, and reached the lead too. The worker's own results are in its session.
        """
        keys = _source_keys(workers)
        results = last_round if last_round is not None else _tool_results(workers)
        peers = [(keys[i], results[i]) for i in range(len(workers)) if i != index]
        summary = _peer_tool_summary(peers)
        if not summary:
            return task
        return task.model_copy(
            update={"instructions": "\n\n".join(filter(None, [task.instructions, summary]))}
        )


def _augment_with_authored_tool(task: AnalysisTask, tool_spec: Any, result: Any) -> AnalysisTask:
    """Append authored-tool provenance to the task so reran workers know to use it (§9.10)."""
    sha = (getattr(result, "commit_sha", "") or "")[:12]
    note = (
        "A new toolkit capability was just authored and committed and is now available — "
        f"use it instead of reporting the gap again:\n"
        f"  tool: {tool_spec.proposed_tool_name} (domain: {tool_spec.target_domain}, "
        f"disposition: {tool_spec.disposition})\n"
        f"  provenance: branch {getattr(result, 'branch', '')}, commit {sha}\n"
        f"  intent: {tool_spec.expected_behavior}"
    )
    new_instructions = "\n\n".join(filter(None, [task.instructions, note]))
    # A copy, so no other task field (the literature) is dropped on the way.
    return task.model_copy(update={"instructions": new_instructions})


def _augment_with_failed_tool(task: AnalysisTask, tool_spec: Any, result: Any) -> AnalysisTask:
    """Append a note that an authoring attempt did NOT commit, so reran workers refine their
    request and the lead's next ``decide_authoring`` adapts (a different approach / revised brief)
    instead of repeating the failed plan (A11 recovery)."""
    # N8: the reason reaches the workers, the remediation does not. The raw
    # `ToolkitBranchUnclean` text carries a §9.9 citation, an internal repo path and two
    # destructive git commands, and it appeared three times in slot 4's worker prompt — in a role
    # whose own prompt forbids it from touching git. A worker needs to know the capability is
    # still missing; what a human should type is not its business.
    reason = _worker_safe_reason(getattr(result, "reason", "") or "")
    note = (
        "An attempt to author a new tool did NOT commit — the capability is still missing. "
        "Consider a different approach or a revised brief before requesting it again:\n"
        f"  tool: {tool_spec.proposed_tool_name} (domain: {tool_spec.target_domain})\n"
        f"  outcome: {getattr(result, 'status', 'failed')}\n"
        f"  reason: {reason}"
    )
    new_instructions = "\n\n".join(filter(None, [task.instructions, note]))
    # A copy, so no other task field (the literature) is dropped on the way.
    return task.model_copy(update={"instructions": new_instructions})


def _worker_safe_reason(reason: str) -> str:
    """The failure reason with operator remediation stripped (N8).

    Keeps the first paragraph — what went wrong, which is what an analyst acts on — and drops any
    line that is a shell command or a "review and clean" instruction addressed to a human.
    """
    kept: list[str] = []
    for line in reason.splitlines():
        stripped = line.strip()
        if stripped.startswith(("git ", "$ ", "> ")) or " git -C " in stripped:
            continue
        if stripped.lower().startswith(("review and clean", "uncommitted paths")):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def _filed_briefs(unit: Any) -> Mapping[str, Any]:
    """The briefs ``unit``'s last turn filed (``Unit.filed_briefs``, CLAUDE.md §9.8), by id."""
    return getattr(unit, "filed_briefs", None) or {}


def _probe(lead: Any) -> str | None:
    """The ``what_to_probe`` brief the lead's cycle filed, as its text, or ``None``."""
    brief = _filed_briefs(lead).get("what_to_probe")
    return brief.value.what_to_probe if brief is not None else None


def _round_requests(workers: Sequence[Any]) -> list[Any]:
    """Each worker's ``tool_request`` brief of its latest filed turn (its value), aligned with
    ``workers``; ``None`` for one that filed none."""
    briefs = [_filed_briefs(worker).get("tool_request") for worker in workers]
    return [brief.value if brief is not None else None for brief in briefs]


def _tool_requests(workers: Sequence[Any], reports: Sequence[AnalystReport | None]) -> dict[str, Any]:
    """The ``tool_request`` brief each worker that filed handed on with its report (its value, an
    ``AnalystToolRequest``), by worker key: the debate's edge from the workers to the lead
    (CLAUDE.md §9.8)."""
    return {key: _filed_briefs(worker)["tool_request"].value
            for key, worker, report in zip(_source_keys(workers), workers, reports)
            if report is not None and "tool_request" in _filed_briefs(worker)}


def _augment_with_probe(task: AnalysisTask, verdict: Any, probe: str | None) -> AnalysisTask:
    """Hand the lead's ``what_to_probe`` brief (and its report's ``rationale``) to every worker,
    verbatim: the debate's edge from the lead to the workers (CLAUDE.md §9.8).

    A rework report's probe is the next round's instruction to every worker, word for word, so
    what the lead wrote is what the workers read. Returns the task unchanged without a probe.
    """
    raw, probe = probe, (probe or "").strip()
    if not probe:
        return task
    from auto_research.agents.react import brief_version

    rationale = (getattr(verdict, "rationale", None) or "").strip()
    note = "\n".join(
        filter(
            None,
            [
                "The analyst lead reviewed this round and asks for one more, on this specifically:",
                f"  what to probe: {probe}",
                f"  why: {rationale}" if rationale else "",
                # The version of the brief handed on: the workers' record of what they read (§9.8).
                f"  (the lead's what_to_probe brief, version {brief_version('what_to_probe', raw)})",
            ],
        )
    )
    new_instructions = "\n\n".join(filter(None, [task.instructions, note]))
    # A copy, so no other task field (the literature) is dropped on the way.
    return task.model_copy(update={"instructions": new_instructions})


def _key_of(worker: Any, index: int) -> str:
    """One worker's source key (:func:`_source_keys`)."""
    return getattr(worker, "agent_key", None) or f"analyst_worker_{index}"


def _source_keys(workers: Sequence[Any]) -> list[str]:
    """Stable per-worker catalog source keys (V-4), aligned to the reports list by index.

    Uses each worker's ``agent_key`` (its working-folder name, set by runtime), falling back to a
    positional ``analyst_worker_<i>`` so a caller-supplied fake still keys cleanly.
    """
    return [_key_of(w, i) for i, w in enumerate(workers)]


def _peers_for(reports: Sequence[AnalystReport | None], index: int) -> list[AnalystReport]:
    """The other workers' filed reports (a failed worker's ``None`` is no peer report)."""
    return [
        report
        for report_index, report in enumerate(reports)
        if report_index != index and report is not None
    ]


def _filed(
    workers: Sequence[Any], reports: Sequence[AnalystReport | None]
) -> tuple[list[str], list[AnalystReport]]:
    """The source keys and reports of the workers that filed, aligned (D1)."""
    pairs = [
        (key, report) for key, report in zip(_source_keys(workers), reports) if report is not None
    ]
    return [key for key, _ in pairs], [report for _, report in pairs]


_TOOL_STDOUT_LIMIT = 400  # chars per result for cross-worker sharing


def _tool_results(workers: Sequence[Any]) -> list[list[ToolResult]]:
    """Each worker's latest tool results, copied (a snapshot of one round)."""
    return [list(getattr(worker, "last_tool_results", []) or []) for worker in workers]


def _peer_tool_summary(peers: Sequence[tuple[str, list[ToolResult]]]) -> str:
    """A truncated summary of the given peers' tool results, labelled by each peer's key."""
    if not any(results for _, results in peers):
        return ""
    parts: list[str] = ["Peer tool execution summary (truncated):"]
    for label, results in peers:
        if not results:
            continue
        parts.append(f"  {label}:")
        for r in results:
            status = "OK" if r.exit_code == 0 else f"FAILED({r.exit_code})"
            stdout_snippet = r.stdout[:_TOOL_STDOUT_LIMIT] if r.stdout else ""
            line = f"    {r.tool_name} [{status}]"
            if stdout_snippet:
                line += f": {stdout_snippet}"
            if r.figures:
                line += f"  figures={[str(f.path) for f in r.figures]}"
            parts.append(line)
    return "\n".join(parts)


async def _record(
    monitor: RunMonitor | None,
    event: str,
    *,
    level: int,
    summary: str,
    actor: str | None = None,
    data: Mapping[str, Any] | None = None,
) -> None:
    if monitor is not None:
        team = event.split(".", 1)[0]
        await monitor.record(team, event, level=level, summary=summary, actor=actor, data=data)


def _failure_cause(exc: BaseException | None, *, ended: bool = False) -> str:
    """What ended a worker's turn, in words: a failed model call or a fault of the runtime's own
    code (``ended``: the phrase that precedes "its turn")."""
    if isinstance(exc, HarnessFault):
        return "a fault in the runtime's own code ended" if ended else "a fault in the runtime's own code"
    return "a failed model call ended" if ended else "its model call failed"

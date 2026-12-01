"""The research loop: six nodes routed on the reviewer's ``assign_to`` (our own loop since row 6a L)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from auto_research.agents.roles import HarnessFault, ModelCallFailed, UnitTurnFailed  # noqa: F401
from auto_research.consensus import ConsensusStrategy, DebateToConverge, LeadLike, WorkerLike
from auto_research.graph.position import Position, fold, reducers
from auto_research.graph.state import ResearchState
from auto_research.harness.loop import safe_repr, safe_str
from auto_research.monitor import RunMonitor
from auto_research.provenance import ReceiptStore
from auto_research.provenance.store import INPUT_SOURCE
from auto_research.report import publish_report
from auto_research.retrieval import RetrievalBackend
from auto_research.sandbox.registry import ToolkitRegistry
from auto_research.sandbox.workspace import ledger_dir as _ledger_dir
from auto_research.sandbox.workspace import report_dir as _report_dir
from auto_research.schemas import (
    AnalysisTask,
    AnalystReport,
    ResearchRequest,
    ReviewerReport,
)
from auto_research.schemas.literature import LiteratureReport
from auto_research.schemas.artifacts import Receipt


class IOAgentLike(Protocol):
    """Minimal interface required of the librarian."""

    last_receipts: dict[str, Receipt]

    async def research(
        self,
        request: ResearchRequest,
        *,
        follow_up: str | None = None,
        key: str | None = None,
    ) -> LiteratureReport:
        """Research the literature for ``request`` and return the report it filed."""


class ReviewerLike(Protocol):
    """Minimal interface used by the review node."""

    async def review(
        self,
        request: ResearchRequest,
        *,
        arrived: str = "request",
        literature: Sequence[LiteratureReport] = (),
        literature_receipts: Mapping[str, Receipt] | None = None,
        report: AnalystReport | None = None,
        previous: Sequence[ReviewerReport] = (),
        previous_follow_ups: Sequence[str | None] = (),
        human_nudges: Sequence[str] = (),
        human_files: Sequence[str] = (),
        budgets: Mapping[str, int] | None = None,
        human_attended: bool = False,
        render: Any | None = None,
        failure: str | None = None,
        key: str | None = None,
    ) -> ReviewerReport:
        """Run one reviewer turn and return the report it filed through ``turn_end``.

        ``failure`` is passed only on a ``*_failed`` arrival (A4b): the runtime's notice."""


def review_arguments(
    state: Mapping[str, Any],
    *,
    run_id: str,
    max_iterations: int,
    formats: Sequence[str],
    ledger: Path | None,
    human_attended: bool,
) -> tuple[dict[str, Any], Any]:
    """The review node's arguments to ``reviewer.review(state["request"], **arguments)`` from the
    graph's state, and the turn's ``ReviewerRender`` (a report to the human is rendered into the
    ``v<k>`` folder of the next report, ``human_rounds + 1``). The passes left per capped team are
    ``max_iterations`` minus those spent; a pass that filed no report reaches the reviewer as the
    runtime's notice (``pass_failure``, A4b) on a ``*_failed`` arrival."""
    from auto_research.agents.reviewer_tools import ReviewerRender

    arrived = state.get("arrived", "request")
    render = ReviewerRender(
        report_dir=_version_dir(run_id, state.get("human_rounds", 0) + 1),
        run_id=run_id, formats=tuple(formats), ledger=ledger,
    )
    arguments: dict[str, Any] = {
        "arrived": arrived,
        "literature": state.get("literature") or [],
        "literature_receipts": state.get("literature_receipts") or {},
        "report": state.get("report"),
        "previous": state.get("verdicts") or [],
        "previous_follow_ups": state.get("follow_ups") or [],
        "human_nudges": state.get("human_nudges") or [],
        "human_files": state.get("human_thread") or [],
        "budgets": {
            "librarian": max_iterations - state.get("lit_iterations", 0),
            "analysts": max_iterations - state.get("analysis_iterations", 0),
        },
        "human_attended": human_attended,
        "render": render,
    }
    if arrived.endswith("_failed"):
        arguments["failure"] = state.get("pass_failure")
    return arguments, render


def review_update(verdict: ReviewerReport, briefs: Mapping[str, Any] | None) -> dict[str, Any]:
    """The graph's state update for a filed review (the one routing rule of the reviewer's brief,
    CLAUDE.md §9.8): the verdict, and beside it the text of its ``follow_up`` brief (``briefs``: the
    reviewer's ``filed_briefs``) when the verdict assigns a team (the brief type's route), else
    ``None``. The review node and the oracle's drivers both build the state with it."""
    brief = (briefs or {}).get("follow_up")
    handed = brief is not None and brief.type.handed(verdict)
    return {"verdicts": [verdict], "follow_ups": [brief.value.follow_up if handed else None]}


def latest_follow_up(state: Mapping[str, Any]) -> str | None:
    """The latest review's follow_up brief text (:func:`review_update`), or ``None``."""
    follow_ups = state.get("follow_ups") or []
    return follow_ups[-1] if follow_ups else None


def literature_arguments(state: Mapping[str, Any]) -> dict[str, Any]:
    """The literature node's arguments to ``io_agent.research(state["request"], **arguments)``: the
    reviewer's latest ``follow_up`` brief (its questions for this pass), as the state holds it."""
    return {"follow_up": latest_follow_up(state)}


def _build_task(
    state: ResearchState,
    *,
    extra_instructions: Sequence[str] = (),
) -> AnalysisTask:
    """Reconstruct the current AnalysisTask from graph state. It names no tools: each worker adds
    its own toolkit's catalogue at its turn, the lead the run's (``sandbox.registry.with_catalogue``)."""
    request = state["request"]
    instructions_parts: list[str] = []
    if request.context:
        instructions_parts.append(request.context)
    follow_up = latest_follow_up(state)
    if follow_up:
        from auto_research.agents.react import brief_version

        label = "Reviewer feedback for revision" if state.get("report") else "Reviewer dispatch"
        # The brief's text verbatim, and its version: the analysts' record of what they read (§9.8).
        instructions_parts.append(f"{label}: {follow_up}\n(the reviewer's follow_up brief, version "
                                  f"{brief_version('follow_up', follow_up)})")
    instructions_parts.extend(extra_instructions)
    return AnalysisTask(
        question=request.question,
        instructions="\n\n".join(instructions_parts) or None,
        previous_report=state.get("report"),
    )


def build_graph(
    *,
    reviewer: ReviewerLike,
    io_agent: IOAgentLike,
    retrieval: RetrievalBackend | None = None,
    workers: Sequence[WorkerLike],
    lead: LeadLike,
    consensus: ConsensusStrategy | None = None,
    max_iterations: int = 3,
    registry: ToolkitRegistry | None = None,
    monitor: RunMonitor | None = None,
    run_id: str | None = None,
    receipts: ReceiptStore | None = None,
    report_formats: list[str] | None = None,
    human_handler: Any | None = None,
    position: Position | None = None,
) -> Any:
    """Build the research loop (:class:`ResearchGraph`): the reviewer is the sole I/O (human 2026-09-25).

    Every turn starts at the reviewer and routes on its report's ``assign_to``:
    - ``librarian`` — a literature pass on the reviewer's questions, then back to the reviewer;
    - ``analysts`` — an analysis pass (``DebateToConverge``), then back to the reviewer;
    - ``human`` — the report is published and sent to the human (``human_handler``); a reply
      returns to the reviewer as a nudge (its files as ``input:`` receipts), and an exact
      ``done`` (or no handler) ends the run.
    The librarian and analysis edges are each capped at ``max_iterations`` passes per run; the
    reviewer's ``turn_end`` refuses an assignment past its cap. The human is an edge endpoint, not
    a unit: the human node runs no model, so resuming re-sends the report and waits again.

    No checkpointer (step 5 R2f): each node writes its position on the run's ledger
    (``position``, ``graph.position``) and the graph is entered at ``state["resume_at"]`` when a
    resume gives one (the node :func:`graph.position.replay` names), else at the reviewer. Every unit
    call inside a node carries a key built from the node's step (``review@<step>``,
    ``literature@<step>``, the debate's ``analysis@<step>/…``), so a node re-run on a resume re-spends
    no turn that finished: ``review``, ``research`` and the strategy's ``run`` take ``key=`` /
    ``step=`` (the protocols below).
    """

    if max_iterations < 1:
        raise ValueError("max_iterations must be at least 1")

    if registry is not None:
        _registry = registry
    else:
        # Standalone path (real runs always inject a registry): every declared toolkit.
        from auto_research.toolkit_contract import toolkits

        _registry = ToolkitRegistry(toolkits())
    consensus_strategy = consensus or DebateToConverge(
        max_rounds=max_iterations, monitor=monitor, registry=_registry
    )
    _run_id = run_id or uuid.uuid4().hex
    _report_formats: list[str] = report_formats if report_formats is not None else ["jsonl", "tex"]
    _position = position if position is not None else Position(monitor)

    async def review_node(state: ResearchState) -> dict[str, Any]:
        """One reviewer turn; a report to the human is rendered inside its own ``turn_end``.

        The ``.tex`` and PDF are therefore finished when the reviewer's loop returns; this node
        only records where they are, and any compile failure that was the renderer's rather than
        the model's, loudly (it never holds the reviewer in a loop it cannot leave).
        """
        arguments, render = review_arguments(
            state, run_id=_run_id, max_iterations=max_iterations, formats=_report_formats,
            ledger=getattr(monitor, "jsonl_path", None), human_attended=human_handler is not None,
        )
        arrived, budgets = arguments["arrived"], arguments["budgets"]
        await _record(
            monitor,
            "reviewer.review.start",
            level=3,
            summary=f"Reviewer turn started ({arrived} arrived)",
            actor="reviewer",
            data={"arrived": arrived, "budgets": budgets},
        )
        verdict = await reviewer.review(state["request"], **arguments, key=f"review@{_position.current}")
        await _record(
            monitor,
            "reviewer.review.verdict",
            level=2,
            summary=f"Reviewer assigned its report to the {verdict.assign_to}",
            actor="reviewer",
            data={"verdict": verdict},
        )
        # The reviewer's follow_up brief, read off its filed turn (``Unit.filed_briefs``): the graph's
        # edge hands it to the team the report assigns (CLAUDE.md §9.8).
        update: dict[str, Any] = review_update(verdict, getattr(reviewer, "filed_briefs", None))
        if verdict.assign_to == "human" and "tex" in _report_formats:
            tex = render.render.tex_path if render.render is not None else None
            pdf = render.compile.pdf_path if render.compile is not None else None
            update["report_latex"] = tex
            update["report_pdf"] = pdf
            compile_errors = list(render.compile.errors) if render.compile is not None else []
            if compile_errors or pdf is None:
                await _record(
                    monitor,
                    "reviewer.compose_report.renderer_error",
                    level=1,
                    summary="The report was accepted but no PDF was produced — a renderer defect",
                    actor="reviewer",
                    data={"errors": compile_errors, "tex": str(tex) if tex else None},
                )
        if verdict.assign_to == "human" and "html" in _report_formats:
            page = render.html.html_path if render.html is not None else None
            update["report_html"] = page
            if page is None:
                await _record(
                    monitor,
                    "reviewer.compose_report.renderer_error",
                    level=1,
                    summary="The report was accepted but no HTML page was produced — a renderer defect",
                    actor="reviewer",
                    data={"errors": render.html_errors, "format": "html"},
                )
        return update

    async def literature_node(state: ResearchState) -> dict[str, Any]:
        await _record(
            monitor,
            "librarian.literature.start",
            level=3,
            summary="Literature node started",
            data={
                "lit_iterations": state.get("lit_iterations", 0),
                "question": state["request"].question,
            },
        )
        try:
            report = await io_agent.research(state["request"], **literature_arguments(state),
                                             key=f"literature@{_position.current}")
        except UnitTurnFailed as exc:
            return await _failed_pass(
                monitor, exc, team="librarian",
                counter="lit_iterations", passes=state.get("lit_iterations", 0),
                recipient=getattr(reviewer, "agent_key", None) or "reviewer",
            )
        await _record(
            monitor,
            "librarian.literature.report",
            level=3,
            summary=(
                f"Librarian filed {len(report.findings)} finding(s), status {report.status}"
            ),
            actor="librarian_io",
            data={"report": report, "documents": sorted(io_agent.last_receipts)},
        )
        return {
            "literature": [report],
            # What the filed report cites, as on every edge (user ruling 2026-11-03): the reviewer
            # may open anything the librarian opened, and cite only what its report rests on.
            "literature_receipts": _literature_cited(report, io_agent),
            "lit_iterations": state.get("lit_iterations", 0) + 1,
            "arrived": "librarian",
            "pass_failure": None,
        }

    async def analysis_node(state: ResearchState) -> dict[str, Any]:
        task = _build_task(state)
        await _record(
            monitor,
            "analyst.analysis.start",
            level=3,
            summary="Analyst consensus node started",
            data={
                "analysis_iterations": state.get("analysis_iterations", 0),
                "task": task,
            },
        )
        # The run's author credits are each toolkit's pool (row K5), replayed from the ledger's link
        # lines on a resume, never the graph's state.
        try:
            report = await consensus_strategy.run(workers, lead, task, step=_position.current)
        except UnitTurnFailed as exc:
            # A worker's failure is contained inside the debate (D1); what reaches here is the
            # lead's, the one unit that files the analysis.
            failed = await _failed_pass(
                monitor, exc, team="analysts",
                counter="analysis_iterations", passes=state.get("analysis_iterations", 0),
                recipient=getattr(reviewer, "agent_key", None) or "reviewer",
            )
            return failed
        await _record(
            monitor,
            "analyst.analysis.report",
            level=5,
            summary="Analyst consensus returned report",
            data={"report": report},
        )
        return {
            "report": report,
            "analysis_iterations": state.get("analysis_iterations", 0) + 1,
            "arrived": "analysts",
            "pass_failure": None,
        }

    async def finalize_run_node(state: ResearchState) -> dict[str, Any]:
        """Pass the reviewer's report to the human through to publishing (§9.6).

        Every analysis — including an honest ``failed``/``needs_human`` outcome — is adjudicated
        by the reviewer (the sole I/O; the analyst lead gets no bypass). This node only records
        the outcome and forwards the report; it is always published, so an honest failure is
        *documented*, never silent. The no-fabrication guarantee lives in the reviewer's prompt
        and in its ``turn_end`` check, not in suppressing the report.
        """
        report = state.get("report")
        verdict = _latest_verdict(state)
        if report is None:
            passes = state.get("analysis_iterations", 0)
            await _record(
                monitor,
                "run.report_without_analysis",
                level=2,
                summary=(
                    f"The reviewer reported to the human with no analysis report: {passes} "
                    "analysis pass(es) ran and filed none (A4b)"
                    if passes else "The reviewer reported to the human before any analysis ran"
                ),
                data={"verdict": verdict, "analysis_passes": passes},
            )
        elif getattr(report, "status", "failed") != "succeeded":
            # An absent status is not a success (F9): the harness never infers a terminal state.
            status = getattr(report, "status", "failed")
            await _record(
                monitor,
                "run.honest_failure",
                level=1,
                summary=f"Analysis ended with honest status '{status}' — reviewer-adjudicated, documented",
                data={"status": status, "report": report, "verdict": verdict},
            )
        return {"verdict": verdict}

    async def compose_report_node(state: ResearchState) -> dict[str, Any]:
        """Publish the report to the human: receipts for its files, and the JSONL when configured.

        No model runs here. The reviewer wrote the report inside its loop and its ``turn_end``
        rendered and compiled the ``.tex``; what remains is making the report an artifact
        (``rev:dN`` receipts whose parents are the receipts it cites) and the machine handle. Each
        report to the human has its own folder (``v<k>``), so an earlier ``rev:dN`` keeps its bytes.
        """
        verdict = state["verdict"]
        store = receipts if receipts is not None else getattr(reviewer, "receipts", None)
        result: dict[str, Any] = {"report_artifacts": {}}
        if store is None:
            await _record(
                monitor,
                "reviewer.compose_report.no_store",
                level=1,
                summary="No receipt store in this run, so the report was not published",
                actor="reviewer",
            )
            return result
        published = publish_report(
            verdict,
            store=store,
            run_id=_run_id,
            request_question=state["request"].question,
            report_dir=_version_dir(_run_id, state.get("human_rounds", 0) + 1),
            formats=_report_formats,
            # Only this run's formats: a resumed checkpoint's earlier files are not republished.
            tex_path=state.get("report_latex") if "tex" in _report_formats else None,
            pdf_path=state.get("report_pdf") if "tex" in _report_formats else None,
            html_path=state.get("report_html") if "html" in _report_formats else None,
        )
        result["report_artifacts"] = dict(published.artifacts)
        if published.research_report is not None:
            result["research_report"] = published.research_report
            result["report_jsonl"] = published.jsonl_path
        await _record(
            monitor,
            "run.report",
            level=1,
            summary="Research report artifacts published",
            data={
                "artifacts": published.artifacts,
                "jsonl": str(published.jsonl_path) if published.jsonl_path else None,
                "tex": str(state.get("report_latex")) if state.get("report_latex") else None,
                "pdf": str(state.get("report_pdf")) if state.get("report_pdf") else None,
                "html": str(state.get("report_html")) if state.get("report_html") else None,
            },
        )
        return result

    async def human_node(state: ResearchState) -> dict[str, Any]:
        """Send the published report to the human and bring the reply back to the reviewer.

        The human is an edge endpoint, not a unit (human 2026-09-25): no model runs here. The
        reply's text is a nudge (human 2026-09-25): it reaches the reviewer as guidance and is
        never a receipt, so a number in it grounds nothing. Files the human sends are data, minted
        as ``input:`` receipts that ground only where cited. The reply ``done`` ends the run; so
        does a run no human attends, once the report is published.
        """
        rounds = state.get("human_rounds", 0) + 1
        if human_handler is None:
            await _record(
                monitor, "run.human.unattended", level=2,
                summary="No human attends this run: the report is published and the run ends",
            )
            return {"human_rounds": rounds, "arrived": "end"}
        from auto_research.hitl import resolve_human
        from auto_research.schemas.hitl import HumanQuery

        verdict = state["verdict"]
        store = receipts if receipts is not None else getattr(reviewer, "receipts", None)
        # The PDF when there is one, else the HTML page (`report_formats` without `tex`).
        artifacts = state.get("report_artifacts") or {}
        pdf = artifacts.get("pdf") or artifacts.get("html")
        extra: dict[str, Any] = {}
        if pdf is not None and store is not None:
            from auto_research.hitl.attachments import resolve_attachments
            from auto_research.provenance import ScopedLookup

            attachments, problems = resolve_attachments(
                ScopedLookup(store, own_source="rev", admitted=[pdf]), [pdf]
            )
            if problems:
                # The runtime minted this PDF itself; a handle it cannot resolve is a defect.
                raise RuntimeError(f"the published report cannot be attached: {problems}")
            extra["attachments"] = attachments
        reply_dir = _ledger_dir(_run_id) / "human_replies" / f"v{rounds}"
        reply_dir.mkdir(parents=True, exist_ok=True)
        query = HumanQuery(
            kind="report",
            message=_report_message(verdict, attached=bool(extra)),
            asked_by="reviewer",
            model=_model_label(reviewer),
            # Outside every role's allow-list, beside the ledger: a file the human sends is read
            # through its receipt, never re-read from disk and re-minted as the reviewer's own.
            reply_dir=reply_dir,
            **extra,
        )
        await _record(
            monitor, "run.human.sent", level=1,
            summary=f"Report {rounds} sent to the human", actor="reviewer",
            data={"query": query, "attachment": pdf},
        )
        try:
            response = await resolve_human(human_handler, query)
        except TimeoutError:
            await _record(
                monitor, "run.human.timeout", level=1,
                summary="The human did not reply; the published report stands and the run ends",
            )
            return {"human_rounds": rounds, "arrived": "end"}
        if response.answer.strip().lower() == END_REPLY and not response.attachments:
            await _record(monitor, "run.human.done", level=1, summary="The human ended the run")
            return {"human_rounds": rounds, "arrived": "end"}
        files: list[str] = []
        if response.attachments:
            if store is None:
                raise RuntimeError("the human's files need the run's receipt store to be minted")
            from auto_research.hitl.attachments import mint_reply_attachments

            files = [
                r.handle for r in mint_reply_attachments(
                    store, source=INPUT_SOURCE, response=response, parent=None,
                )
            ]
        nudge = response.answer
        if response.notes:
            nudge += "\n\n[channel notes] " + " ".join(response.notes)
        await _record(
            monitor, "run.human.reply", level=1,
            summary="The human replied; the reviewer takes it up", actor="human",
            data={"answer": response.answer, "files": files, "notes": response.notes},
        )
        return {
            "human_rounds": rounds, "human_nudges": [nudge], "human_thread": files,
            "arrived": "human",
        }

    bodies = {
        "review": review_node, "literature": literature_node, "analysis": analysis_node,
        "finalize_run": finalize_run_node, "compose_report": compose_report_node, "human": human_node,
    }
    return ResearchGraph(
        {name: _position.wrap(name, body) for name, body in bodies.items()},
        lambda node, state: route(node, state, max_iterations=max_iterations, report_formats=_report_formats),
        run_id=_run_id,
    )


class NodeCancelledError(Exception):
    """A node raised ``asyncio.CancelledError`` while nobody cancelled the run: that node's failure
    (LangGraph's class of the same name)."""

    def __init__(self, node: str) -> None:
        super().__init__(f"Node {node!r} raised asyncio.CancelledError")
        self.node = node


def _span(name: str, **metadata: Any) -> Any:
    """A LangSmith chain span when tracing is on (``LANGCHAIN_TRACING_V2=true``, as
    ``observability.tracing`` reads it), else nothing: the run's model calls group under it."""
    if os.getenv("LANGCHAIN_TRACING_V2", "").lower() != "true":
        return contextlib.nullcontext()
    from langsmith import trace

    return trace(name, run_type="chain", metadata=metadata)


class ResearchGraph:
    """The research loop: run a node, fold what it returned into the state, go where :func:`route`
    says, until :data:`END`. ``nodes``: each node's body (its ledger lines included,
    :meth:`Position.wrap`); ``route(node, state)``: the node after ``node``."""

    def __init__(self, nodes: Mapping[str, Any], route: Any, *, run_id: str) -> None:
        self.nodes, self.route, self.run_id = dict(nodes), route, run_id

    async def _node(self, node: str, state: dict[str, Any]) -> dict[str, Any]:
        async with _span(node):
            return await self.nodes[node](state)

    async def ainvoke(self, state: Mapping[str, Any]) -> dict[str, Any]:
        """Run from ``state["resume_at"]`` (a resume, :func:`graph.position.replay`), else from the
        reviewer: the reviewer is the sole I/O, the run starts at it and every team's work returns to
        it. Returns the final state; a node's exception ends the run with it, and so does a
        ``CancelledError`` a node raised while nobody cancelled the run, as :class:`NodeCancelledError`
        (a failure, as LangGraph turned it, never a silent stop). Each node runs in a
        task of its own on a copy of the context, so a context variable a node sets stays its own.
        With tracing on, the run is one LangSmith span and each node a span under it."""
        reduced = reducers(ResearchState)
        current: dict[str, Any] = {key: empty() for key, (_, empty) in reduced.items()}
        fold(current, state, reduced)
        node = current.get("resume_at") or "review"
        async with _span("research", run_id=self.run_id):
            while node != END:
                try:
                    update = await asyncio.create_task(self._node(node, dict(current)))
                except asyncio.CancelledError as exc:
                    if asyncio.current_task().cancelling():
                        raise  # the run is cancelled (a stop, a delivered failure)
                    raise NodeCancelledError(node) from exc
                fold(current, update, reduced)
                node = self.route(node, current)
        return current


#: The route that ends the run (the value LangGraph's ``END`` had, so the ledger's ``run.resume``
#: line reads as before).
END = "__end__"


#: Where each node may go next (:func:`route` chooses).
ROUTES: dict[str, tuple[str, ...]] = {
    "review": ("literature", "analysis", "finalize_run"),
    "literature": ("review",),
    "analysis": ("review",),
    "finalize_run": ("compose_report", "human"),
    "compose_report": ("human",),
    "human": ("review", END),
}


def route(node: str, state: Mapping[str, Any], *, max_iterations: int, report_formats: Sequence[str]) -> str:
    """The node the graph goes to after ``node`` on ``state``: the graph's edges, and the node a
    resume enters after the last node that ended (``graph.position.replay``)."""
    if node == "review":
        verdict = _latest_verdict(state)
        target = verdict.assign_to if verdict is not None else None
        # `turn_end` refuses a report with no assignee or one past its cap, so reaching either
        # here is a harness defect, raised rather than routed somewhere the reviewer did not name.
        if target == "librarian" and state.get("lit_iterations", 0) < max_iterations:
            return "literature"
        if target == "analysts" and state.get("analysis_iterations", 0) < max_iterations:
            return "analysis"
        if target == "human":
            return "finalize_run"
        raise RuntimeError(f"the reviewer's filed report cannot be routed (assign_to={target!r})")
    if node == "finalize_run":
        # report_formats=[] writes no report files; the human still receives the report's text.
        return "compose_report" if report_formats else "human"
    if node == "human":
        return "review" if state.get("arrived") == "human" else END
    return ROUTES[node][0]


#: The whole reply that ends the run. Plain text: a chat connector reads `/…` as a command.
END_REPLY = "done"


def _version_dir(run_id: str, version: int) -> Path:
    """The folder of the ``version``-th report to the human, with its figures folder."""
    d = _report_dir(run_id) / f"v{version}"
    (d / "figures").mkdir(parents=True, exist_ok=True)
    return d


def _report_message(report: ReviewerReport, *, attached: bool) -> str:
    """The message the human receives with the report: its title, abstract and how to answer."""
    where = "The report is attached." if attached else "The report's text follows."
    body = [f"**{report.title}**", "", report.abstract, "", where]
    if not attached:
        for section in report.sections:
            body += ["", f"**{section.heading}**", "", section.body]
    body += [
        "",
        f"Reply to discuss it with the reviewer, or reply `{END_REPLY}` to end the run.",
    ]
    return "\n".join(body)


def _model_label(role: Any) -> str:
    """The model behind a role, for the human's message header (blank when unknown)."""
    config = getattr(getattr(role, "model", None), "config", None)
    label = getattr(config, "model", None)
    return label if isinstance(label, str) else ""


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


def _literature_cited(report: Any, io_agent: Any) -> dict[str, Any]:
    """The receipts a filed ``LiteratureReport`` cites: its findings' ``support`` handles and the
    handles bound in its summary, claims and gaps (``self:`` read as the librarian's, as its
    ``turn_end`` reads it). Only a report filed through ``turn_end`` is citable downstream; the
    documents the librarian opened and its report does not cite stay viewable, never citable."""
    from auto_research.agents.librarian_tools import LIBRARIAN_SOURCE
    from auto_research.provenance import parse_bindings

    def bound(text: str) -> list[str]:
        return [b.handle for b in parse_bindings(text or "", own_source=LIBRARIAN_SOURCE)]

    cited: list[str] = []
    for finding in getattr(report, "findings", None) or []:
        cited.extend(f"{LIBRARIAN_SOURCE}:{h.split(':', 1)[1]}" if h.startswith("self:") else h
                     for h in getattr(finding, "support", None) or [])
        cited.extend(bound(getattr(finding, "claim", "")))
    cited.extend(bound(getattr(report, "summary", "")))
    for gap in getattr(report, "gaps", None) or []:
        cited.extend(bound(gap))
    store = getattr(io_agent, "receipts", None)
    opened = dict(getattr(io_agent, "last_receipts", None) or {})
    out: dict[str, Any] = {}
    for handle in dict.fromkeys(cited):
        receipt = opened.get(handle) or (store.get(handle) if store is not None else None)
        if receipt is not None:
            out[handle] = receipt
    return out


#: Characters of the exception's message the reviewer's notice carries.
_FAILURE_MESSAGE_CHARS = 300


async def _failed_pass(
    monitor: RunMonitor | None, exc: UnitTurnFailed, *, team: str, counter: str, passes: int,
    recipient: str = "reviewer",
) -> dict[str, Any]:
    """The state a pass whose unit's recorded failure (a failed model call or a fault in the
    runtime's own code) returns: no report (§2b), the pass counted against the team's cap, and the
    runtime's notice for the reviewer (A4b, ruled option 1). A harness fault the unit already told
    ``recipient`` of (``HarnessFault.told``) gets no second notice.

    An account-wide provider error (401/403, every key spent) is re-raised and ends the run, as it
    did before A4b (ruling (c); its own ruling is pending, CLAUDE.md §13).
    """
    if _account_wide(exc):
        raise exc
    cause = exc.cause
    message = safe_str(cause)[:_FAILURE_MESSAGE_CHARS]
    kind, reading = _failure_kind(exc)
    raised = (f"{exc.agent}'s model call raised" if isinstance(exc, ModelCallFailed)
              else f"{exc.agent}'s turn hit a fault in the runtime's own code "
              f"(running {getattr(exc, 'tool', '') or 'a tool'}), which raised")
    notice = (f"{raised} {type(cause).__name__} ({message}), so its pass "
              f"filed no report. {reading}")
    if isinstance(exc, HarnessFault) and exc.told == recipient:
        notice = None  # the unit's own notice already waits in the reviewer's inbox
    what = "model call failed" if isinstance(exc, ModelCallFailed) else "turn hit a fault in the runtime's own code"
    await _record(
        monitor, f"{'analyst' if team == 'analysts' else team}.failed", level=1,
        summary=f"A {team} pass ended without a report: {exc.agent}'s {what}",
        actor=exc.agent,
        data={"unit": exc.agent, "action": exc.action, "error_type": type(cause).__name__,
              "error": safe_repr(cause), "status_code": exc.status_code, "kind": kind,
              "passes_used": passes + 1},
    )
    return {counter: passes + 1, "arrived": f"{team}_failed", "pass_failure": notice}


def _failure_kind(exc: UnitTurnFailed) -> tuple[str, str]:
    """``(kind, what the reviewer reads)`` for a unit's recorded failure (A4c).

    ``vendor``: the provider answered with an error status. ``network``: the provider could not be
    reached. ``runtime``: no provider answered, so the exception came from the runtime's own code
    and recurs on the same input — a defect for the human, not a reason to reassign.
    """
    from auto_research.models.retry import is_transient_provider_error

    transient = is_transient_provider_error(exc.cause, exc.provider)
    if exc.status_code is not None:
        if transient:
            return "vendor", (f"The vendor answered with HTTP {exc.status_code}: a vendor error "
                              "(capacity or rate), which a later pass may clear.")
        # A refusal of the request the runtime built ("prompt is too long", a medium) recurs on
        # the same input, like a runtime defect (A4c review).
        return "vendor", (f"The vendor refused this request with HTTP {exc.status_code}: the same "
                          "request is likely to be refused again. Report it to the human as a "
                          "defect of the system.")
    if transient:
        return "network", ("The vendor could not be reached after the retries: a network "
                           "failure, which a later pass may clear.")
    return "runtime", ("The exception was raised in the runtime's own code (it carries no vendor "
                       "status), so the same pass is likely to fail the same way. Report it to "
                       "the human as a defect of the system.")


def _account_wide(exc: UnitTurnFailed) -> bool:
    """A failure of the account rather than of this pass: an auth refusal, or every key spent —
    read in the vocabulary of the seat that failed (``exc.provider``), which may be the co-lead's
    inside the lead's pass (``ModelCallFailed.account_wide``, shared with the lead's
    ``submit_for_review``, C3b)."""
    return exc.account_wide


def _latest_verdict(state: Mapping[str, Any]) -> ReviewerReport | None:
    verdicts = state.get("verdicts") or []
    if verdicts:
        return verdicts[-1]
    return state.get("verdict")

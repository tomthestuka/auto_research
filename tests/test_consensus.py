"""Deterministic tests for step-9 consensus."""

import asyncio
from pathlib import Path

import pytest

from tests.briefs import filed
from auto_research.agents.react import (
    TURN_END_TOOL,
    LeadCycleOutcome,
)
from auto_research.consensus import DebateToConverge
from auto_research.schemas import AnalysisTask, AnalystReport
from auto_research.schemas.figures import FigureRef


class FakeWorker:
    def __init__(self, name: str):
        self.name = name
        self.calls = 0
        self.peer_counts: list[int] = []

    async def analyze(self, task: AnalysisTask, *, peer_reports=(), key=None):
        self.calls += 1
        self.peer_counts.append(len(peer_reports))
        return AnalystReport(
            summary=f"{self.name} round {self.calls}: {task.question}",
            findings=[f"{self.name} finding {self.calls}"],
        )


class FakeLead:
    """A lead that files one form per cycle, the way ``run_cycle`` does.

    It mirrors the production handler in the one place that matters here: another round is only
    filed while ``rounds_left`` allows one, because the real ``request_another_round`` handler
    refuses it once the cap is spent (the cap is Python's, not the model's).
    """

    def __init__(self, converge_on: int):
        self.converge_on = converge_on
        self.cycles = 0
        self.judged_rounds: list[int] = []
        self.rounds_left_seen: list[int] = []
        self.final_reports: list[AnalystReport] = []
        self.adjudicate_sources: list[str] | None = None
        self.adjudicate_reports: list[AnalystReport] = []

    async def run_cycle(
        self, task, reports, *, sources=None, rounds_left=0, author_budget=0, **kwargs
    ):
        self.cycles += 1
        self.judged_rounds.append(self.cycles)
        self.rounds_left_seen.append(rounds_left)
        if self.cycles < self.converge_on and rounds_left > 0:
            # A3: the report IS the decision — `rework` asks for another round, and its
            # what_to_probe brief (CLAUDE.md §9.8) reaches every worker verbatim.
            self.filed_briefs = filed("what_to_probe", "refit the segment")
            return LeadCycleOutcome(
                filed=TURN_END_TOOL,
                report=AnalystReport(
                    summary=f"round {self.cycles}: not settled",
                    rework=True,
                    rationale=f"round {self.cycles}",
                ),
                author_budget=author_budget,
            )
        self.filed_briefs = {}
        # V-4: the consensus hands the lead the worker source keys; the lead owns figures.
        self.adjudicate_sources = list(sources) if sources is not None else None
        self.adjudicate_reports = list(reports)
        report = AnalystReport(
            summary=f"final from {len(reports)} reports",
            findings=[report.findings[0] for report in reports],
        )
        self.final_reports.append(report)
        return LeadCycleOutcome(
            filed=TURN_END_TOOL, report=report, author_budget=author_budget
        )


def test_debate_to_converge_stops_when_lead_accepts():
    workers = [FakeWorker("w1"), FakeWorker("w2")]
    lead = FakeLead(converge_on=1)

    final = asyncio.run(
        DebateToConverge(max_rounds=3).run(workers, lead, AnalysisTask(question="Plan replication."))
    )

    assert final.summary == "final from 2 reports"
    assert lead.judged_rounds == [1]
    assert [worker.calls for worker in workers] == [1, 1]


def test_debate_to_converge_revises_with_peer_reports():
    workers = [FakeWorker("w1"), FakeWorker("w2")]
    lead = FakeLead(converge_on=2)

    final = asyncio.run(
        DebateToConverge(max_rounds=3).run(workers, lead, AnalysisTask(question="Plan replication."))
    )

    assert final.findings == ["w1 finding 2", "w2 finding 2"]
    assert lead.judged_rounds == [1, 2]
    assert [worker.peer_counts for worker in workers] == [[0, 1], [0, 1]]


def test_debate_to_converge_hard_cap_adjudicates():
    workers = [FakeWorker("w1"), FakeWorker("w2")]
    lead = FakeLead(converge_on=99)

    final = asyncio.run(
        DebateToConverge(max_rounds=3).run(workers, lead, AnalysisTask(question="Plan replication."))
    )

    assert final.findings == ["w1 finding 3", "w2 finding 3"]
    assert lead.judged_rounds == [1, 2, 3]
    assert [worker.calls for worker in workers] == [3, 3]


def test_debate_to_converge_requires_worker():
    with pytest.raises(ValueError, match="at least one worker"):
        asyncio.run(
            DebateToConverge(max_rounds=3).run([], FakeLead(converge_on=1), AnalysisTask(question="x"))
        )


def _make_fig(name: str) -> FigureRef:
    from datetime import UTC, datetime
    return FigureRef(
        path=Path(f"/tmp/{name}.png"),
        caption=name,
        mime_type="image/png",
        produced_by="research_toolkit.t.test",
        created_at=datetime.now(UTC),
        sha256="a" * 64,
    )


class FakeWorkerWithTools(FakeWorker):
    """Worker whose analyze() returns a report carrying tool figures.

    Mirrors the ReAct shape: the worker runs its own tool loop inside analyze(),
    attaches the loop's figures to its report, and exposes last_tool_results for
    the consensus peer summary.
    """

    def __init__(self, name: str, figures: list[FigureRef]):
        super().__init__(name)
        self._figures = figures
        self.is_alive = True
        self.last_tool_results: list = []

    async def analyze(self, task: AnalysisTask, *, peer_reports=(), key=None):
        from auto_research.schemas import ToolResult

        self.calls += 1
        self.peer_counts.append(len(peer_reports))
        self.last_tool_results = [
            ToolResult(tool_name="fake_plot", stdout="", stderr="", exit_code=0,
                       elapsed_s=0.0, figures=self._figures)
        ]
        return AnalystReport(
            summary=f"{self.name} round {self.calls}: {task.question}",
            findings=[f"{self.name} finding {self.calls}"],
            figures=list(self._figures),
        )


class FakeRegistry:
    pass


def test_consensus_feeds_worker_figures_and_sources_to_lead():
    """V-4: the consensus hands the lead each worker's report + its source key, and returns the
    lead's report VERBATIM (no last-round figure force-carry — the lead now owns citation)."""
    fig_w1 = _make_fig("w1_plot")
    fig_w2 = _make_fig("w2_plot")
    w1 = FakeWorkerWithTools("w1", [fig_w1])
    w2 = FakeWorkerWithTools("w2", [fig_w2])
    w1.agent_key, w2.agent_key = "analyst_worker_0", "analyst_worker_1"
    lead = FakeLead(converge_on=1)

    final = asyncio.run(
        DebateToConverge(max_rounds=3, registry=FakeRegistry()).run(
            [w1, w2], lead, AnalysisTask(question="Propagate figures.")
        )
    )

    # source keys are aligned to the reports by worker index
    assert lead.adjudicate_sources == ["analyst_worker_0", "analyst_worker_1"]
    # the reports handed to the lead carried each worker's figures (the lead accumulates + cites)
    seen = {str(f.path) for r in lead.adjudicate_reports for f in r.figures}
    assert str(fig_w1.path) in seen and str(fig_w2.path) in seen
    # the strategy returns the lead's report unmodified — no figure overwrite
    assert final is lead.final_reports[-1]


def test_consensus_source_keys_fall_back_to_positional():
    """Workers without an agent_key key positionally (analyst_worker_<i>)."""
    workers = [FakeWorker("w1"), FakeWorker("w2")]
    lead = FakeLead(converge_on=1)
    asyncio.run(
        DebateToConverge(max_rounds=3).run(workers, lead, AnalysisTask(question="x"))
    )
    assert lead.adjudicate_sources == ["analyst_worker_0", "analyst_worker_1"]


def test_the_debate_hands_each_brief_on_its_edge_and_reads_no_report_field():
    """CLAUDE.md §9.8 (row BR): the workers' tool_request briefs reach the lead's cycle by worker key
    (a worker that filed nothing hands none on); the lead's what_to_probe brief reaches every worker
    verbatim as the next round's instruction."""
    from auto_research.agents.react import brief_version
    from auto_research.schemas import AnalystToolRequest

    request = AnalystToolRequest(arguments=[{"name": "x", "kind": "parameter"}], returns=[{"key": "y"}], science_context="c", expected_behavior="b", proposed_tool_name="sum_bands",
                                 validation_data=[{"store": "db", "bucket": "d", "key": "k/s/a.dat",
                                                   "version_id": "v1"}])

    class Worker:
        def __init__(self, key, asks):
            self.agent_key, self.asks, self.tasks, self.last_tool_results = key, asks, [], []
            self.peer_requests: list = []
            self.filed_briefs: dict = {}

        async def analyze(self, task, *, peer_reports=(), key=None, peer_requests=None):
            self.tasks.append(task.instructions or "")
            if peer_requests is not None:
                self.peer_requests.append(list(peer_requests))
            self.filed_briefs = filed("tool_request", request) if self.asks else {}
            return AnalystReport(summary=self.agent_key, findings=["f"], status="succeeded")

    class Lead(FakeLead):
        handed: list = []

        async def run_cycle(self, task, reports, **kwargs):
            self.handed.append(kwargs["tool_requests"])
            return await super().run_cycle(task, reports, **kwargs)

    workers = [Worker("analyst_worker_0", True), Worker("analyst_worker_1", False)]
    lead = Lead(converge_on=2)
    asyncio.run(DebateToConverge(max_rounds=3).run(workers, lead, AnalysisTask(question="q")))
    assert lead.handed[0] == {"analyst_worker_0": request}
    version = brief_version("what_to_probe", "refit the segment")
    assert all(t.endswith("what to probe: refit the segment\n  why: round 1\n"
                          f"  (the lead's what_to_probe brief, version {version})") for t in
               [w.tasks[1] for w in workers])
    assert not any("refit the segment" in w.tasks[0] for w in workers)
    # Its peer's request of the round reaches the other worker's revision beside its report (parity);
    # the requesting worker is handed none of its own.
    assert workers[1].peer_requests == [[request]] and workers[0].peer_requests == []

"""The graph's resume from the run's ledger (Phase 3 step 5, row R2f; design R1 §1, the orchestration
row, and §5; CLAUDE.md §9.7 Resume: the ledger is the run's checkpoint, LangGraph's checkpointer retired).

Each node writes ``orch.node.start``/``orch.node.end`` (its returned update); a resume folds the state
back through the state's reducers and enters the graph at the node the run stopped in, re-run under its
own step, every unit call inside it keyed by that step, so a turn that finished is answered from its
unit's record. The debate is re-executed, reading only what its calls returned; the author credits are
the state's; a re-execution that asks a unit for a key it never ran while it ran a later one is refused.

Quick: the graph (``build_graph``) over a real ledger with stand-in units; the position's replay and
refusal through their entry points. Slow: production's ``run_research`` with real seats on the fixture
toolkit, their model scripted at the network boundary (the oracle's ``ScriptedProvider``), stopped in
round 2 of a debate through the production ``/stop`` and resumed.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from auto_research.agents.react import TURN_END_TOOL, LeadCycleOutcome
from auto_research.schemas import AnalysisTask, AnalystReport, ResearchRequest


@pytest.fixture(autouse=True)
def _no_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


class _Kill(BaseException):
    """A process death at a chosen point: nothing in the code under test catches it."""


def _rows(path: Path) -> list[dict]:
    from auto_research.monitor.events import read_rows

    return list(read_rows(path))


def _initial(max_iterations: int = 3) -> dict[str, Any]:
    """The run's input, as ``run_research`` gives it to the graph."""
    return {"request": ResearchRequest(question="q"), "report": None, "verdict": None, "verdicts": [],
            "arrived": "request", "human_rounds": 0, "lit_iterations": 0, "analysis_iterations": 0,
            "max_iterations": max_iterations}


def _replay(path: Path, *, max_iterations: int = 3) -> Any:
    from auto_research.graph.builder import route
    from auto_research.graph.position import replay
    from auto_research.graph.state import ResearchState

    return replay(_rows(path), initial=_initial(max_iterations), state_type=ResearchState,
                  route=lambda node, state: route(node, state, max_iterations=max_iterations, report_formats=[]))


class _Librarian:
    """A librarian stand-in: files a report resting on a page it opened (a real receipt)."""

    def __init__(self, store: Any) -> None:
        self.store, self.research_calls, self.last_receipts = store, 0, {}

    async def research(self, request, *, follow_up=None, key=None):
        from auto_research.schemas.literature import LiteratureReport

        self.research_calls += 1
        page = self.store.mint(source="lib", kind="web", produced_by="web_fetch",
                               data=f"page {self.research_calls}", env_default=False)
        self.last_receipts = {page.handle: page}
        return LiteratureReport(summary=f"Pass {self.research_calls}", status="succeeded",
                                findings=[{"claim": "A claim.", "support": [page.handle]}])


def _graph(path: Path, reviewer: Any, *, consensus: Any = None, lead: Any = None, start: Any = None,
           workers: Any = None, io_agent: Any = None, monitor: Any = None) -> Any:
    from auto_research.graph import build_graph
    from auto_research.graph.position import Position
    from auto_research.monitor import RunMonitor
    from tests.test_graph import FakeLead, FakeRetrieval, FakeWorker

    monitor = monitor or RunMonitor(run_id="orch", jsonl_path=path)
    from auto_research.provenance import ReceiptStore

    return build_graph(
        reviewer=reviewer, io_agent=io_agent or _Librarian(ReceiptStore.for_run(path.parent / "run")), retrieval=FakeRetrieval(),
        workers=workers or [FakeWorker("w1")], lead=lead or FakeLead(), consensus=consensus,
        max_iterations=3, report_formats=[], monitor=monitor, run_id="orch",
        position=Position(monitor, start=start),
    )


def _enter(graph: Any, start: Any) -> dict:
    return asyncio.run(graph.ainvoke({**start.state, "resume_at": start.resume_at}))


# ── quick: the position on the ledger ─────────────────────────────────────────────────────────


def test_each_node_writes_its_step_and_update_and_the_replay_folds_them_through_the_reducers(tmp_path):
    from auto_research.schemas import ReviewerReport
    from tests.test_graph import FakeReviewer

    path = tmp_path / "monitor.jsonl"
    final = asyncio.run(_graph(path, FakeReviewer(("librarian", "analysts", "human"))).ainvoke(_initial()))
    rows = _rows(path)
    starts = [(r["data"]["step"], r["data"]["node"]) for r in rows if r["event"] == "orch.node.start"]
    assert starts == [(0, "review"), (1, "literature"), (2, "review"), (3, "analysis"), (4, "review"),
                      (5, "finalize_run"), (6, "human")]
    ends = [r for r in rows if r["event"] == "orch.node.end"]
    assert [(e["data"]["step"], e["data"]["node"]) for e in ends] == starts
    assert ends[1]["data"]["update"]["lit_iterations"] == 1

    replayed = _replay(path)
    from auto_research.graph.builder import END

    assert replayed.resume_at == END and replayed.step == 7 and not replayed.in_flight
    state = replayed.state
    # Accumulated keys folded by their reducers, models and paths decoded, plain keys replaced.
    assert len(state["verdicts"]) == len(final["verdicts"]) == 3
    assert all(isinstance(v, ReviewerReport) for v in state["verdicts"])
    assert [r.summary for r in state["literature"]] == [r.summary for r in final["literature"]]
    assert set(state["literature_receipts"]) == set(final["literature_receipts"])
    assert state["report"] == final["report"] and state["verdict"] == final["verdict"]
    assert (state["lit_iterations"], state["analysis_iterations"], state["human_rounds"]) == (1, 1, 1)
    assert "author_credits_spent" not in state, "the credits are the toolkits' pools (row K5)"


def test_a_run_stopped_in_a_node_reenters_that_node_under_its_step_and_the_finished_ones_stay_done(tmp_path):
    from auto_research.provenance import ReceiptStore
    from tests.test_graph import FakeReviewer

    path = tmp_path / "monitor.jsonl"
    reviewer = FakeReviewer(("librarian", "analysts", "human"))

    class Dies:
        last_receipts: dict = {}

        async def research(self, request, **kwargs):
            raise _Kill()

    with pytest.raises(_Kill):
        asyncio.run(_graph(path, reviewer, io_agent=Dies()).ainvoke(_initial()))
    start = _replay(path)
    assert (start.resume_at, start.step, start.in_flight) == ("literature", 1, True)
    assert start.state["arrived"] == "request" and len(start.state["verdicts"]) == 1

    # The new process: the reviewer's first turn is not run again, the librarian runs under step 1.
    again = FakeReviewer(("analysts", "human"))
    io_agent = _Librarian(ReceiptStore.for_run(tmp_path / "run"))
    final = _enter(_graph(path, again, io_agent=io_agent, start=start), start)
    assert io_agent.research_calls == 1 and again.arrivals == ["librarian", "analysts"]
    assert len(final["verdicts"]) == 3 and final["lit_iterations"] == 1
    starts = [(r["data"]["step"], r["data"]["node"]) for r in _rows(path) if r["event"] == "orch.node.start"]
    assert starts[:3] == [(0, "review"), (1, "literature"), (1, "literature")]
    assert starts[3:5] == [(2, "review"), (3, "analysis")]

    # Stopped between nodes: the graph's own route after the last node that ended.
    cut = tmp_path / "cut.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    end = max(i for i, line in enumerate(lines) if '"orch.node.end"' in line and '"literature"' in line)
    cut.write_text("".join(lines[: end + 1]), encoding="utf-8")
    between = _replay(cut)
    assert (between.resume_at, between.step, between.in_flight) == ("review", 2, False)
    assert between.state["arrived"] == "librarian"


def test_the_toolkits_pool_is_replayed_from_the_ledger_and_a_resume_does_not_refill_it(tmp_path):
    """N11 across a resume ([A30]), row K5: the first analysis pass's lead opens a link (one credit
    from the toolkit's pool, its ``pipeline.link.open`` line); the run dies in the second pass's lead
    cycle; the new process's run table, restored from the ledger (``Run.restore``, as the spawn
    registry's replay calls it), holds the cap minus that credit, and the resumed pass's lead draws
    from it, on a strategy built afresh."""
    from auto_research.consensus import DebateToConverge
    from auto_research.monitor.events import read_rows
    from auto_research.units.pipeline import Chain
    from tests.test_graph import FakeReviewer, FakeWorker

    path = tmp_path / "monitor.jsonl"

    class SpendingLead:
        """A lead whose cycle opens one link through production's chain (its credit spent on the
        toolkit's pool and recorded on the ledger), then files."""

        agent_key = role = "analyst_lead"
        run_control = None

        def __init__(self, table, monitor, die_on: int | None = None):
            self.pipeline = type("P", (), {"queue": table.queue("research_toolkit")})()
            self.monitor, self.left, self.die_on = monitor, [], die_on

        async def _record(self, event, *, level, summary, data=None):
            await self.monitor.record("analysts", event, level=level, summary=summary,
                                      actor=self.agent_key, data=data)

        async def run_cycle(self, task, reports, **kwargs):
            self.left.append(self.pipeline.queue.left())
            if len(self.left) == self.die_on:
                raise _Kill()
            chain = Chain(lead=self, pool=self.pipeline.queue, outcome=LeadCycleOutcome(filed=None))
            assert await chain._spend("analyst_lead/call_1", "spec1")
            return LeadCycleOutcome(filed=TURN_END_TOOL, author_budget=self.pipeline.queue.left(),
                                    report=AnalystReport(summary="final", findings=["f"], status="succeeded"))

    def debate():
        return DebateToConverge(max_rounds=2, toolkit_root=tmp_path)

    first_table, monitor = _table(), graph_monitor(path)
    first = SpendingLead(first_table, monitor, die_on=2)
    with pytest.raises(_Kill):
        asyncio.run(_graph(path, FakeReviewer(("analysts", "analysts", "human")), consensus=debate(),
                           lead=first, monitor=monitor).ainvoke(_initial()))
    assert first.left == [3, 2]
    opened = [r for r in _rows(path) if r["event"] == "pipeline.link.open"]
    assert [(r["data"]["toolkit"], r["data"]["group"]) for r in opened] == [("research_toolkit", "analyst_lead/call_1")]

    start = _replay(path)
    assert start.resume_at == "analysis"
    table = _table()
    table.restore(list(read_rows(path)), {})
    monitor = graph_monitor(path)  # the new process's, reopening the ledger
    again = SpendingLead(table, monitor)
    _enter(_graph(path, FakeReviewer(("human",)), consensus=debate(), lead=again,
                  workers=[FakeWorker("w1")], start=start, monitor=monitor), start)
    assert again.left == [2], "the credit spent before the crash is not refilled"
    assert table.queue("research_toolkit").left() == 1


def _table() -> Any:
    """A run's instance table holding three author credits per toolkit."""
    from auto_research.units import Run, RunScope

    return Run(max_agents=20, max_depth=5, author_cap=3,
               scope=RunScope(read=frozenset(), write=frozenset(), network=True, environments=frozenset()))


def graph_monitor(path: Path) -> Any:
    """A monitor on the run's ledger (the lead's lines land beside the graph's)."""
    from auto_research.monitor import RunMonitor

    return RunMonitor(run_id="orch", jsonl_path=path)


def test_a_reexecuted_pass_that_asks_for_a_key_its_unit_never_ran_while_it_ran_a_later_one_is_refused(tmp_path):
    from auto_research.consensus import DebateToConverge
    from auto_research.consensus.strategy import ResumeDiverged
    from auto_research.monitor import RunMonitor

    class Worker:
        agent_key = "analyst_worker_0"
        last_tool_results: list = []

        def __init__(self, ran: list[str]):
            self.turns = {f"t{i}": SimpleNamespace(key=key) for i, key in enumerate(ran)}
            self.calls: list[str] = []

        async def analyze(self, task, *, peer_reports=(), key=None):
            self.calls.append(key)
            return AnalystReport(summary="s", findings=["f"])

    class Lead:
        turns: dict = {}

        async def run_cycle(self, task, reports, *, key=None, **kwargs):
            return LeadCycleOutcome(filed=TURN_END_TOOL, report=AnalystReport(
                summary="final", findings=["f"], status="succeeded"))

    path = tmp_path / "monitor.jsonl"
    debate = DebateToConverge(max_rounds=2, monitor=RunMonitor(run_id="orch", jsonl_path=path))
    # The same path as recorded: the recorded key is answered, the next one is new.
    same = Worker(["analysis@4/r0/analyst_worker_0/initial"])
    asyncio.run(debate.run([same], Lead(), AnalysisTask(question="q"), step=4))
    assert same.calls == ["analysis@4/r0/analyst_worker_0/initial"]
    # Another path: the unit ran a rerun of round 0 that this re-execution would reach only later.
    other = Worker(["analysis@4/r0/analyst_worker_0/rerun", "analysis@3/r0/analyst_worker_0/initial"])
    with pytest.raises(ResumeDiverged, match="never ran"):
        asyncio.run(debate.run([other], Lead(), AnalysisTask(question="q"), step=4))
    assert other.calls == [], "nothing runs once the path diverged"
    (line,) = [r for r in _rows(path) if r["event"] == "orch.resume.diverged"]
    assert line["data"] == {"key": "analysis@4/r0/analyst_worker_0/initial",
                            "ran": ["analysis@4/r0/analyst_worker_0/rerun"]}


def test_a_reexecuted_pass_that_ends_before_reaching_a_key_its_unit_ran_is_refused(tmp_path):
    """A pass whose lead now files its result at once, while the unit ran a round-2 revision in the
    run it resumes: the recorded key is never re-reached, so the path diverged (never orphaned)."""
    from auto_research.consensus import DebateToConverge
    from auto_research.consensus.strategy import ResumeDiverged
    from auto_research.monitor import RunMonitor

    class Worker:
        agent_key = "analyst_worker_0"
        last_tool_results: list = []
        turns = {"t0": SimpleNamespace(key="analysis@4/r0/analyst_worker_0/initial"),
                 "t1": SimpleNamespace(key="analysis@4/r1/analyst_worker_0/revision")}

        async def analyze(self, task, *, peer_reports=(), key=None):
            return AnalystReport(summary="s", findings=["f"])

    class Lead:
        turns = {"t0": SimpleNamespace(key="analysis@4/lead/0")}

        async def run_cycle(self, task, reports, *, key=None, **kwargs):
            return LeadCycleOutcome(filed=TURN_END_TOOL, report=AnalystReport(
                summary="final", findings=["f"], status="succeeded"))

    path = tmp_path / "monitor.jsonl"
    debate = DebateToConverge(max_rounds=2, monitor=RunMonitor(run_id="orch", jsonl_path=path))
    with pytest.raises(ResumeDiverged, match="without re-reaching"):
        asyncio.run(debate.run([Worker()], Lead(), AnalysisTask(question="q"), step=4))
    (line,) = [r for r in _rows(path) if r["event"] == "orch.resume.diverged"]
    assert line["data"] == {"key": None, "ran": ["analysis@4/r1/analyst_worker_0/revision"]}


def test_the_leads_notice_of_a_missing_worker_is_put_once_when_its_pass_is_reexecuted(tmp_path):
    """R2c's dedupe: the notice's id is ``notice/<step>/<w>``, so the re-executed pass puts it once."""
    from auto_research.consensus import DebateToConverge
    from auto_research.harness.loop import ModelCallFailed
    from auto_research.run_control import RunControl

    class Failing:
        agent_key = "analyst_worker_1"

        async def analyze(self, task, *, peer_reports=(), key=None):
            raise ModelCallFailed(agent=self.agent_key, action="analyze", cause=RuntimeError("down"),
                                  provider="openai")

    class Filing:
        agent_key = "analyst_worker_0"
        last_tool_results: list = []

        async def analyze(self, task, *, peer_reports=(), key=None):
            return AnalystReport(summary="s", findings=["f"])

    control = RunControl()

    class Lead:
        agent_key = "analyst_lead"
        run_control = control

        async def run_cycle(self, task, reports, *, key=None, **kwargs):
            return LeadCycleOutcome(filed=TURN_END_TOOL, report=AnalystReport(
                summary="final", findings=["f"], status="succeeded"))

    for _ in range(2):  # the pass, then the same pass re-executed after a restart
        asyncio.run(DebateToConverge(max_rounds=1).run([Filing(), Failing()], Lead(),
                                                       AnalysisTask(question="q"), step=7))
    (notice,) = control.peek_inbox("analyst_lead")
    assert notice.msg_id == "notice/7/0" and "analyst_worker_1" in notice.text


@pytest.mark.parametrize("rows, refused", [
    ([{"event": "run.start", "data": {}}], "recorded before the ledger became the run's checkpoint"),
    ([{"event": "run.start", "data": {"ledger_format": 1}}, {"event": "reviewer.review.x", "data": {}}],
     "recorded in ledger format 1, this runtime reads format 5"),
    ([{"event": "run.start", "data": {"ledger_format": 2}}, {"event": "reviewer.review.x", "data": {}}],
     "recorded in ledger format 2, this runtime reads format 5"),
    ([{"event": "run.start", "data": {"ledger_format": 3}}, {"event": "reviewer.review.x", "data": {}}],
     "this runtime reads format 5"),
    ([{"event": "run.start", "data": {"ledger_format": 4}}, {"event": "reviewer.review.x", "data": {}}],
     "a spawned unit is the name its parent gave it"),
    ([{"event": "run.start", "data": {"ledger_format": 5}}, {"event": "run.finish", "data": {}}], "finished"),
    ([{"event": "run.start", "data": {"ledger_format": 5}}, {"event": "run.interrupted", "data": {}}], None),
    ([{"event": "preflight.ok", "data": {}}], None),
    ([{"event": "unit.spawn", "data": {}}, {"event": "unit.seat", "data": {}}], None),
    ([{"event": "orch.node.start", "data": {"step": 0, "node": "review"}}], "no run.start"),
    ([{"event": "reviewer.review.x", "data": {}}, {"event": "unit.turn.start", "data": {}}], "no run.start"),
    ([{"event": "spawn.task", "data": {}}], "no run.start"),
], ids=["old format", "format 1 (report fields, before row BR)", "format 2 (definitions named validators, before RC0)",
        "format 3 (author_chain first_link + additional_links, before 2026-11-30)",
        "format 4 (children named by their call, before row 6a N)", "finished", "stopped", "nothing ran",
        "launch refused after wiring",
        "node line without run.start", "turn line without run.start", "spawn line without run.start"])
def test_a_resume_is_refused_for_an_old_ledger_and_a_finished_run_only(rows, refused):
    from auto_research.graph.position import resume_refusal

    said = resume_refusal(rows, "r1")
    assert (said is None) if refused is None else (refused in said)


@pytest.mark.parametrize("ledger, said", [
    ([{"event": "run.start", "data": {"run_id": "r1"}}], "recorded before the ledger"),
    ([{"event": "run.start", "data": {"run_id": "r1", "ledger_format": 1}}], "recorded in ledger format 1"),
    ([{"event": "run.start", "data": {"run_id": "r1", "ledger_format": 5}},
      {"event": "run.finish", "data": {"run_id": "r1"}}], "finished; there is nothing to resume"),
    ([{"event": "orch.node.start", "data": {"run_id": "r1", "step": 0, "node": "review"}}],
     "holds what a started run writes but no run.start"),
], ids=["old format", "format 1", "finished", "node lines without run.start"])
def test_run_research_refuses_such_a_resume_before_its_launch_and_records_why(tmp_path, monkeypatch, ledger, said):
    from auto_research import run_research
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.graph.runtime import ResumeRefused

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    path = tmp_path / "monitor.jsonl"
    path.write_text("".join(json.dumps({"run_id": "r1", "sequence": i + 1, "team": "run", "level": 1,
                                        "summary": "s", **row}) + "\n" for i, row in enumerate(ledger)))

    def launched(*args, **kwargs):
        raise AssertionError("a refused resume launches nothing")

    monkeypatch.setattr("auto_research.graph.runtime.RunLaunch", launched)
    with pytest.raises(ResumeRefused, match=said):
        asyncio.run(run_research("q", run_id="r1", resume=True, monitor_jsonl=path, human_handler=None,
                                 human_channel="none"))
    (refused,) = [r for r in _rows(path) if r["event"] == "run.resume.refused"]
    assert said in refused["data"]["error"]


_LAUNCH = {"event": "run.start", "data": {"run_id": "r1", "ledger_format": 5, "max_iterations": 3,
                                          "report_formats": ["jsonl"],
                                          "request": {"question": "q", "context": None, "constraints": []}}}


@pytest.mark.parametrize("given, said", [
    ({"request": "another question"}, "its request ('q'; this resume gives 'another question')"),
    ({"request": None, "max_iterations": 2}, "max_iterations=3 (this resume gives 2)"),
    ({"request": None, "report_formats": ["tex"]}, "report formats ['jsonl'] (this resume gives ['tex'])"),
], ids=["question", "max_iterations", "formats"])
def test_a_resume_giving_another_request_cap_or_format_than_its_launch_is_refused(tmp_path, monkeypatch, given,
                                                                                   said):
    from auto_research import run_research
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.preflight import PreflightError

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    path = tmp_path / "monitor.jsonl"
    path.write_text(json.dumps({"sequence": 1, "team": "run", "level": 1, "summary": "s", **_LAUNCH}) + "\n")

    def launched(*args, **kwargs):
        raise AssertionError("a refused resume launches nothing")

    monkeypatch.setattr("auto_research.graph.runtime.RunLaunch", launched)
    request = given.pop("request")
    with pytest.raises(PreflightError, match="a resume runs on what its launch recorded"):
        asyncio.run(run_research(request, run_id="r1", resume=True, monitor_jsonl=path, human_handler=None,
                                 human_channel="none", **given))
    (refused,) = [r for r in _rows(path) if r["event"] == "run.resume.refused"]
    assert said in refused["data"]["error"]


def test_a_resume_giving_the_recorded_values_or_none_is_not_refused():
    from auto_research.graph.position import launch_mismatch
    from auto_research.schemas import ResearchRequest

    launched = _LAUNCH["data"]
    assert launch_mismatch(launched) is None
    assert launch_mismatch(launched, request=ResearchRequest(question="q"), max_iterations=3,
                           report_formats=["jsonl"]) is None


# ── slow: production's run_research, stopped in round 2 of a debate and resumed ───────────────


class _Connector:
    """The human channel: takes the run's commands (as Telegram does) and ends the run when asked."""

    def __init__(self) -> None:
        self.context = None

    async def __call__(self, query):
        from auto_research.schemas.hitl import HumanResponse

        return HumanResponse(query_id=query.id, answer="done")

    def attach_commands(self, context) -> None:
        self.context = context


def _setup(tmp_path: Path, monkeypatch) -> None:
    """The fixture toolkit and its configuration, the networks outside the code under test faked
    and the preflight's paid checks left out, as ``tests/test_spawn.py`` sets a run up."""
    from auto_research.config_paths import CONFIG_DIR_ENV
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.models import keys, registry
    from auto_research.sources import WebSource, downloads
    import sys

    from tests.fixtures import toolkit as fixture
    from tests.invariants import drivers

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    for name, value in drivers._STAND_IN_KEYS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(keys, "_POOLS", {})
    prefix = Path(sys.prefix)
    toolkit_root = fixture.build_toolkit(tmp_path / "toolkit", env_base=prefix.name)
    config_dir = fixture.write_config(tmp_path / "config", toolkit_root, analysis_prefix=prefix,
                                      **drivers._DEFAULT_CONFIG)
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config_dir))
    drivers._clear_config_caches()
    monkeypatch.setattr(downloads, "download_pdf", drivers._download)
    monkeypatch.setattr(WebSource, "search", drivers._web_search)
    monkeypatch.setattr(WebSource, "fetch", drivers._web_fetch)
    monkeypatch.setattr(registry, "provider_for", lambda vendor: drivers._Unscripted(vendor))

    async def database_only(*, human_handler=None, monitor=None):
        from auto_research.storage import check_database_health

        check_database_health()

    monkeypatch.setattr("auto_research.graph.runtime.run_preflight", database_only)


def _launch(tmp_path: Path, nets: dict[str, Any], human: _Connector, *, resume: bool) -> Any:
    """One process of the run: its seats built afresh on the scripted networks ``nets`` (reviewer,
    lead, two workers), launched through production's ``run_research``; a resume gives no request,
    cap or formats (it runs on what its launch recorded)."""
    from auto_research import run_research
    from auto_research.agents import AnalystLeadAgent, AnalystWorkerAgent, LibrarianIOAgent, ReviewerAgent
    from auto_research.models.types import ModelHandle, RoleModelConfig
    from auto_research.storage import Storage
    from tests.invariants.drivers import QUESTION, _sources

    def handle(cls, net):
        return ModelHandle(role=cls.role, provider=net,
                           config=RoleModelConfig(name="fake", provider="anthropic", model="fake"))

    launch = {} if resume else {"max_iterations": 2, "report_formats": []}
    return run_research(
        None if resume else ResearchRequest(question=QUESTION),
        reviewer=ReviewerAgent(model=handle(ReviewerAgent, nets["reviewer"])),
        io_agent=LibrarianIOAgent(sources=_sources(), storage=Storage(),
                                  model=handle(LibrarianIOAgent, nets["librarian"])),
        lead=AnalystLeadAgent(model=handle(AnalystLeadAgent, nets["lead"])),
        workers=[AnalystWorkerAgent(model=handle(AnalystWorkerAgent, nets[f"w{i}"]), worker_index=i,
                                    human_handler=human) for i in range(2)],
        chatter=10, run_id="orch-resume", monitor_jsonl=tmp_path / "monitor.jsonl",
        human_handler=human, resume=resume, **launch,
    )


def _nets() -> dict[str, Any]:
    from tests.invariants.drivers import ScriptedProvider

    return {name: ScriptedProvider() for name in ("reviewer", "librarian", "lead", "w0", "w1")}


@pytest.mark.slow  # production's run_research: two jailed worker REPLs, twice
def test_a_debate_stopped_in_round_two_resumes_there_and_respends_nothing_of_round_one(tmp_path, monkeypatch):
    from auto_research.hitl.commands import dispatch_command
    from auto_research.run_control import UserInterruptionError
    from tests.invariants.drivers import FOLLOW_UP, brief_content, report_content, report_tools

    _setup(tmp_path, monkeypatch)
    write, _, end = report_tools("worker")
    human = _Connector()

    async def stop(sent):  # the human's /stop arrives while worker 0 revises in round 2
        await dispatch_command("/stop", human.context)
        await asyncio.sleep(30)

    nets = _nets()
    nets["reviewer"].load([(write, {"content": report_content("reviewer", assign_to="analysts")}),
                           (write, {"report": "follow_up", "content": brief_content("follow_up", FOLLOW_UP)}),
                           (end, {"summary": "filed"})])
    nets["w0"].load([(write, {"content": report_content("worker")}), (end, {"summary": "filed"}), stop])
    nets["w1"].load([(write, {"content": report_content("worker")}), (end, {"summary": "filed"})])
    nets["lead"].load([(write, {"content": report_content("lead", what_to_probe="Tabulate row 2 again.")}),
                       (write, {"report": "what_to_probe",
                                "content": brief_content("what_to_probe", "Tabulate row 2 again.")}),
                       (end, {"summary": "filed"})])
    with pytest.raises(UserInterruptionError):
        asyncio.run(asyncio.wait_for(_launch(tmp_path, nets, human, resume=False), timeout=300))
    assert not any(net.script for net in nets.values()), "the first process made every scripted call"
    first = len(_rows(tmp_path / "monitor.jsonl"))

    # A new process: seats and networks afresh, each scripted with only what is left to do.
    again, human = _nets(), _Connector()
    again["w0"].load([(write, {"content": report_content("worker")}), (end, {"summary": "filed"})])
    again["w1"].load([(write, {"content": report_content("worker")}), (end, {"summary": "filed"})])
    # The lead's cycle declares the coding pipeline's tools (offered on every cycle, step 6 row K5), so
    # its second cycle opens over the cold-cache floor and its earlier turn is compacted by a fork of
    # its own model first: two prose answers, no structured record (asked once more), code alone.
    fork = ["The earlier cycle asked for round 2.", "The earlier cycle asked for round 2."]
    again["lead"].load([*fork, (write, {"content": report_content("lead")}), (end, {"summary": "filed"})])
    again["reviewer"].load([(write, {"content": report_content("reviewer", assign_to="human")}),
                            (end, {"summary": "filed"})])
    result = asyncio.run(asyncio.wait_for(_launch(tmp_path, again, human, resume=True), timeout=300))

    assert result.verdict.assign_to == "human"
    assert not any(net.errors for net in again.values()), [net.errors for net in again.values()]
    assert not any(net.script for net in again.values()), "every scripted call was made"
    # Round 1 re-spent nothing: each network was called for round 2 and after only.
    assert {name: len(net.sent) for name, net in again.items()} == {
        "reviewer": 2, "librarian": 0, "lead": 4, "w0": 2, "w1": 2}
    rows = _rows(tmp_path / "monitor.jsonl")
    later = rows[first:]
    # The resume ran on its launch's request, cap and formats (it was given none of them).
    launches = [r["data"] for r in rows if r["event"] == "run.start"]
    assert len(launches) == 2 and all(
        launches[1][k] == launches[0][k] for k in ("request", "max_iterations", "report_formats"))
    assert launches[0]["max_iterations"] == 2 and launches[0]["report_formats"] == []
    (resumed,) = [r for r in later if r["event"] == "run.resume"]
    assert resumed["data"] | {"run_id": None} == {"run_id": None, "resume_at": "analysis", "step": 1,
                                                  "in_flight": True}
    starts = [r["data"]["key"] for r in rows if r["event"] == "unit.turn.start" and r["data"].get("key")]
    for key in ("analysis@1/r0/analyst_worker_0/initial", "analysis@1/r0/analyst_worker_1/initial",
                "analysis@1/lead/0", "analysis@1/r1/analyst_worker_0/revision"):
        assert starts.count(key) == 1, (key, starts)  # the stopped revision went on in its own turn
    assert {"analysis@1/r1/analyst_worker_1/revision", "analysis@1/lead/1", "review@2"} <= set(starts)
    assert not [r for r in rows if r["event"] == "orch.resume.diverged"]
    assert [r["event"] for r in rows].count("run.finish") == 1


@pytest.mark.slow  # production's run_research: two jailed worker REPLs
def test_each_node_keys_its_units_turn_by_its_step_through_production(tmp_path, monkeypatch):
    """The keys a resume re-issues, pinned on production's ledger: the reviewer's turns ``review@0``
    and ``review@2``, the librarian's pass between them ``literature@1``."""
    from tests.invariants.drivers import FOLLOW_UP, QUESTION, brief_content, handles_shown, report_content, report_tools

    _setup(tmp_path, monkeypatch)
    write, _, end = report_tools("reviewer")
    nets, human = _nets(), _Connector()
    nets["reviewer"].load([
        (write, {"content": report_content("reviewer", assign_to="librarian")}),
        (write, {"report": "follow_up", "content": brief_content("follow_up", FOLLOW_UP)}), (end, {"summary": "filed"}),
        (write, {"content": report_content("reviewer", assign_to="human")}), (end, {"summary": "filed"}),
    ])
    nets["librarian"].load([
        ("search_literature", {"source": "arxiv", "query": QUESTION}), ("read_paper", {"hit": 1}),
        lambda sent: (write, {"content": report_content("librarian", support=handles_shown(sent, "lib", "p")[-1:])}),
        (end, {"summary": "filed"}),
    ])
    result = asyncio.run(asyncio.wait_for(_launch(tmp_path, nets, human, resume=False), timeout=300))
    assert result.verdict.assign_to == "human"
    assert not any(net.errors for net in nets.values()) and not any(net.script for net in nets.values())
    keys = [(r["actor"], r["data"].get("key")) for r in _rows(tmp_path / "monitor.jsonl")
            if r["event"] == "unit.turn.start"]
    assert keys == [("reviewer", "review@0"), ("librarian_io", "literature@1"), ("reviewer", "review@2")]

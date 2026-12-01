"""The run's router (step 6a row S, ``graph.router``): the root's route turns, the human edge, the route's
lines on the ledger and a resume folded from them. The root is a stand-in recording what each turn is
handed (the reviewer's own turn is ``tests/invariants``'); the publishing, the human channel and the
ledger are production's."""

from __future__ import annotations

import asyncio

import pytest

from auto_research.graph.router import (
    END_REPLY,
    ROUTE_END,
    ROUTE_TURN,
    RouteState,
    Router,
    launch_mismatch,
    resume_refusal,
    route_replay,
)
from auto_research.monitor import RunMonitor
from auto_research.monitor.events import LEDGER_FORMAT, read_rows
from auto_research.provenance import ReceiptStore
from auto_research.schemas import HumanResponse, ResearchRequest
from auto_research.schemas.review import ReviewerReport, ReviewerSection


def _report(n: int) -> ReviewerReport:
    return ReviewerReport(accepted=True, rationale=f"r{n}", title=f"Report {n}", abstract="A.",
                          sections=[ReviewerSection(heading="H", body="b")], key_findings=["k"])


class _Root:
    """The root holding the human edge: each route turn files report ``n`` and records what it was handed."""

    def __init__(self) -> None:
        self.agent_key = "reviewer"
        self.turns: list[dict] = []

    async def route_turn(self, request, *, reply=None, files=(), brief=None, render=None,
                         human_attended=False, key=None):
        self.turns.append({"key": key, "reply": reply, "files": list(files), "brief": brief,
                           "attended": human_attended, "render": render})
        return _report(len(self.turns))


class _Human:
    def __init__(self, replies):
        self.replies, self.queries = list(replies), []

    async def __call__(self, query):
        self.queries.append(query)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return HumanResponse(query_id=query.id, answer=reply)


def _router(tmp_path, monkeypatch, root, *, human=True, handler=None, brief=None, formats=("jsonl",)):
    monkeypatch.setattr("auto_research.graph.router._report_dir", lambda run_id: tmp_path / "report")
    monkeypatch.setattr("auto_research.graph.router._ledger_dir", lambda run_id: tmp_path / "ledger")
    monitor = RunMonitor(jsonl_path=tmp_path / "ledger" / "monitor.jsonl", run_id="r1")
    return Router(root=root, request=ResearchRequest(question="Q?"), human=human, brief=brief,
                  human_handler=handler, monitor=monitor, receipts=ReceiptStore(tmp_path / "receipts"),
                  run_id="r1", formats=list(formats)), monitor


def _events(monitor) -> list[str]:
    return [e.event for e in monitor.events]


def test_an_unattended_root_files_once_its_report_is_published_and_the_run_ends(tmp_path, monkeypatch):
    root = _Root()
    router, monitor = _router(tmp_path, monkeypatch, root, brief="Coordinate the team.")
    result = asyncio.run(router.run())
    assert result.reason == "unattended" and result.verdict == _report(1) and result.human_rounds == 1
    (turn,) = root.turns
    assert turn["key"] == "route@0" and turn["brief"] == "Coordinate the team." and turn["reply"] is None
    assert not turn["attended"] and turn["render"].report_dir == tmp_path / "report" / "v1"
    names = _events(monitor)
    assert names.index(ROUTE_TURN) < names.index("run.report") < names.index("run.human.unattended") < names.index(ROUTE_END)
    assert result.report_jsonl == tmp_path / "report" / "v1" / "report.jsonl"


def test_a_reply_starts_the_roots_next_turn_and_done_ends_the_run(tmp_path, monkeypatch):
    root = _Root()
    human = _Human(["Tabulate the second product too.", END_REPLY.upper()])
    router, monitor = _router(tmp_path, monkeypatch, root, handler=human, brief="Coordinate.")
    result = asyncio.run(router.run())
    assert result.reason == "done" and len(root.turns) == 2 and len(human.queries) == 2
    first, second = root.turns
    assert (first["key"], second["key"]) == ("route@0", "route@1")
    assert second["reply"] == "Tabulate the second product too." and second["brief"] is None  # the seat's brief once
    assert second["render"].report_dir == tmp_path / "report" / "v2"  # each report its own folder
    assert first["attended"] and "Report 1" in human.queries[0].message
    replies = [e for e in monitor.events if e.event == "run.human.reply"]
    assert [e.data["version"] for e in replies] == [1]


def test_a_handler_timeout_ends_the_run_and_the_report_stands(tmp_path, monkeypatch):
    root = _Root()
    router, monitor = _router(tmp_path, monkeypatch, root, handler=_Human([TimeoutError()]))
    result = asyncio.run(router.run())
    assert result.reason == "timeout" and len(root.turns) == 1 and "run.report" in _events(monitor)


def test_a_root_without_the_human_edge_runs_one_turn_from_its_brief(tmp_path, monkeypatch):
    class _Lone:
        agent_key = "analyst_lead"

        def __init__(self):
            self.briefs = []

        async def run_brief(self, brief, *, sender, key=None):
            self.briefs.append((brief, sender, key))
            return "its report"

    lone = _Lone()
    router, monitor = _router(tmp_path, monkeypatch, lone, human=False)
    result = asyncio.run(router.run())
    assert result.verdict == "its report" and result.reason == "filed"
    assert lone.briefs == [("Q?", "human", "route@0")]
    assert _events(monitor) == [ROUTE_TURN, ROUTE_END]


def test_a_resume_folds_the_route_from_its_lines(tmp_path, monkeypatch):
    root = _Root()
    router, monitor = _router(tmp_path, monkeypatch, root, handler=_Human(["Again.", END_REPLY]))
    asyncio.run(router.run())
    rows = list(read_rows(tmp_path / "ledger" / "monitor.jsonl"))
    ended = route_replay(rows)
    assert ended.ended == "done" and ended.n == 1 and ended.published.keys() == {1, 2}
    # Cut the ledger after the first reply: the resume goes on at the root's next turn, handed the reply.
    cut = next(i for i, r in enumerate(rows) if r["event"] == "run.human.reply") + 1
    state = route_replay(rows[:cut])
    assert (state.n, state.started, state.reply, state.ended) == (1, False, "Again.", None)
    # Cut inside the first turn: it is re-issued under its key, its line not written again.
    state = route_replay(rows[:1 + next(i for i, r in enumerate(rows) if r["event"] == ROUTE_TURN)])
    assert (state.n, state.started) == (0, True) and state.resumed


def test_a_published_version_is_not_published_again_on_a_resume(tmp_path, monkeypatch):
    root = _Root()
    router, monitor = _router(tmp_path, monkeypatch, root, handler=_Human([END_REPLY]))
    state = RouteState(n=0, started=True, published={1: {"version": 1, "artifacts": {"jsonl": "rev:d1"},
                                                         "jsonl": str(tmp_path / "x.jsonl")}})
    result = asyncio.run(router.run(state))
    assert result.artifacts == {"jsonl": "rev:d1"} and ROUTE_TURN not in _events(monitor)
    assert "run.report" not in _events(monitor) and result.reason == "done"


def test_a_resume_refuses_another_format_a_finished_run_and_a_passed_topology():
    started = {"event": "run.start", "data": {"ledger_format": LEDGER_FORMAT - 1}}
    assert "ledger format" in resume_refusal([started], "r1")
    assert "finished" in resume_refusal([{"event": "run.finish"}], "r1")
    assert "no run.start" in resume_refusal([{"event": ROUTE_TURN}], "r1")
    assert resume_refusal([{"event": "run.start", "data": {"ledger_format": LEDGER_FORMAT}}], "r1") is None
    assert "topology" in launch_mismatch({"request": {"question": "Q?"}}, topology=object())


@pytest.mark.parametrize("given", [None, "dict"])
def test_the_launch_topology_names_every_seats_member(given):
    from auto_research.graph.runtime import launch_topology
    from auto_research.schemas.topology import default_topology

    topology = launch_topology(None if given is None else default_topology().model_dump(mode="json"))
    models = {seat.name: seat.edits["model"] for seat in topology.seats}
    assert models["analyst_lead"] == "analyst/claude_opus_5"  # its edit, as the default topology names it
    assert all("/" in model for model in models.values())  # every seat names the member it runs

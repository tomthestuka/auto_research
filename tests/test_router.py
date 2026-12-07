"""The run's router (step 6a row S, ``graph.router``): the root's route turns, the human edge, the route's
lines on the ledger and a resume folded from them. The root is a stand-in recording what each turn is
handed (the reviewer's own turn is ``tests/invariants``'); the publishing, the human channel and the
ledger are production's."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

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

REPO = Path(__file__).resolve().parents[1]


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
    assert result.reason == "unattended" and result.verdict == _report(1) and result.human_rounds == 0  # nothing was sent (review S1 9)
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
    assert result.reason == "done" and len(root.turns) == 2 and len(human.queries) == 2 == result.human_rounds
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


def test_a_resume_given_its_recorded_topology_proceeds_and_another_is_refused_naming_the_difference():
    """Main's ruling S1-6: a topology identical to the recorded one (by canonical hash, as the launch reads
    it) proceeds; another is refused, naming each difference."""
    from auto_research.graph.router import topology_sha256
    from auto_research.graph.runtime import launch_topology
    from auto_research.schemas.topology import SeatSpec, default_topology

    recorded = launch_topology(default_topology())
    launched = {"request": {"question": "Q?"}, "topology": recorded.model_dump(mode="json")}
    # The same team in another serialized order of its keys hashes the same, so it proceeds.
    again = launch_topology(json.loads(json.dumps(recorded.model_dump(mode="json"), sort_keys=True)))
    assert topology_sha256(again) == topology_sha256(launched["topology"])
    assert launch_mismatch(launched, topology=again) is None
    assert launch_mismatch(launched, topology=None) is None
    seats = list(recorded.seats)
    seats[1] = seats[1].model_copy(update={"brief": "Find the papers."})
    seats[2] = seats[2].model_copy(update={"edits": {**seats[2].edits, "model": "analyst/gpt_5_6"}})
    other = recorded.model_copy(update={"seats": (*seats, SeatSpec(name="extra", definition="analyst",
                                                                  parent="reviewer"))})
    said = launch_mismatch(launched, topology=other)
    assert said is not None and said.startswith("the run was launched on another topology than this resume gives")
    assert "seat librarian_io with other brief" in said and "seat analyst_lead with other edits.model" in said
    assert "no seat extra (the given topology adds them)" in said


@pytest.mark.parametrize("given", [None, "dict"])
def test_the_launch_topology_names_every_seats_member(given):
    """Main's ruling S2-8: no member is named in code. The configuration's ``topology.yaml`` names each
    seat's member (the coordinator's ``analyst/claude_opus_5``); a topology naming none (the config-free
    ``default_topology``) runs each seat on its definition's role's first member."""
    from auto_research.graph.runtime import launch_topology
    from auto_research.schemas.topology import default_topology

    topology = launch_topology(None if given is None else default_topology().model_dump(mode="json"))
    models = {seat.name: seat.edits["model"] for seat in topology.seats}
    assert models["analyst_lead"] == ("analyst/claude_opus_5" if given is None else "analyst/claude_sonnet_5")
    assert all("/" in model for model in models.values())  # every seat names the member it runs


def test_the_configured_topology_is_the_default_topology_with_each_seats_member_named():
    """``config/topology.yaml`` and its ``.example`` hold the default team (``schemas.default_topology``)
    with each seat's member named, and pass the preflight item that reads them."""
    from auto_research.config_paths import repo_config_dir
    from auto_research.graph.runtime import check_topology_file, read_topology
    from auto_research.preflight import build_default_preflight
    from auto_research.schemas.topology import default_topology

    for name in ("topology.yaml", "topology.yaml.example"):
        configured = read_topology(repo_config_dir() / name)
        unnamed = configured.model_copy(update={"seats": tuple(
            seat.model_copy(update={"edits": {k: v for k, v in seat.edits.items() if k != "model"}})
            for seat in configured.seats)})
        assert unnamed == default_topology(), name
        assert all("/" in seat.edits["model"] for seat in configured.seats), name
    assert "topology" in build_default_preflight().names()
    check_topology_file()


def test_the_topology_preflight_item_refuses_a_file_naming_an_unknown_member(tmp_path, monkeypatch):
    from auto_research.config_paths import CONFIG_DIR_ENV
    from auto_research.graph.runtime import check_topology_file
    from tests.fixtures.toolkit import copy_repo_config

    config = copy_repo_config(tmp_path / "config")
    (config / "orchestration.yaml").write_bytes((REPO / "config" / "orchestration.yaml").read_bytes())
    text = (REPO / "config" / "topology.yaml").read_text(encoding="utf-8")
    (config / "topology.yaml").write_text(text.replace("analyst/claude_opus_5", "analyst/no_such_member"))
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
    with pytest.raises(RuntimeError, match="no_such_member"):
        check_topology_file()
    (config / "topology.yaml").unlink()
    check_topology_file()  # no file: the config-free default runs, nothing to check


def test_a_version_published_before_a_kill_is_read_back_whole_and_an_ended_lone_route_ends_once(
        tmp_path, monkeypatch):
    """Review S1 5: a version the ledger shows published is not published again, and the resumed run
    returns its research report as the first life did (read from its JSONL). Review S1 3: a root without
    the human edge whose route ended records no second ``route.end``."""
    root = _Root()
    router, monitor = _router(tmp_path, monkeypatch, root, handler=_Human([END_REPLY]))
    first = asyncio.run(router.run())
    assert first.research_report is not None
    rows = list(read_rows(tmp_path / "ledger" / "monitor.jsonl"))
    cut = rows[:1 + next(i for i, r in enumerate(rows) if r["event"] == "run.report")]
    again, monitor = _router(tmp_path, monkeypatch, _Root(), handler=_Human([END_REPLY]))
    result = asyncio.run(again.run(route_replay(cut)))
    assert "run.report" not in _events(monitor) and result.research_report == first.research_report

    class _Lone:
        async def run_brief(self, brief, *, sender, key=None):
            return "its report"

    lone, monitor = _router(tmp_path, monkeypatch, _Lone(), human=False)
    ended = asyncio.run(lone.run(RouteState(n=0, started=True, ended="filed")))
    assert ended.reason == "filed" and _events(monitor) == []


def test_a_human_channel_for_a_root_without_the_human_edge_is_refused():
    """Main's ruling S1-R1: a run given a human channel whose root holds no human edge would never reach
    that human; the launch refuses it before anything is written."""
    from auto_research.graph.runtime import check_seat_topology, launch_topology
    from auto_research.schemas.topology import SeatSpec, Topology
    from auto_research.units.seats import SeatError

    lone = launch_topology(Topology(name="lone", seats=(SeatSpec(name="reviewer", definition="reviewer"),)))
    with pytest.raises(SeatError, match="the root holds no human edge"):
        asyncio.run(check_seat_topology("r1", lone, resume=False, monitor=None, human_attended=True))
    asyncio.run(check_seat_topology("r1", lone, resume=False, monitor=None, human_attended=False))


def test_the_route_reply_names_where_the_human_answered(tmp_path, monkeypatch):
    """``run.human.reply`` carries the answer's ``source`` (step 6b row H): through the run's human edge, the
    channel's name in the one table (``hitl.resolve.CHANNELS``, row T1) when its connector names none; a
    stand-in is named by the connector it stands in for, never by its class."""
    from auto_research.hitl.edge import HumanEdge

    class _Telegram(_Human):
        stands_in_for = "auto_research.hitl.telegram.TelegramHandler"

    root = _Root()
    router, monitor = _router(tmp_path, monkeypatch, root, handler=HumanEdge(_Telegram(["Go on.", END_REPLY])))
    asyncio.run(router.run())
    assert [e.data["source"] for e in monitor.events if e.event == "run.human.reply"] == ["telegram"]

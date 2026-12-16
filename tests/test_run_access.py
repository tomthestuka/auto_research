"""Row B (module ui_runtime, step 6b): ``auto_research.run_access``, the one runtime module the UI server imports
(master plan contract B). Every function gathers production code; these tests drive it over ledgers written by
production's own writer (``RunMonitor``) and turns driven through production's loop (``tests.test_history_ledger``'s
scaffold), never a hand-written ledger line format.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from auto_research.monitor import RunMonitor
from auto_research.schemas import HumanQuery, ResearchRequest

@pytest.fixture
def runtime(tmp_path, monkeypatch):
    """A runtime dir of the test's own (``AUTO_RESEARCH_RUNTIME_DIR``, read per call)."""
    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "rt"))
    return tmp_path / "rt"


def _monitor(run_id: str) -> RunMonitor:
    from auto_research import run_access

    return RunMonitor(run_id=run_id, jsonl_path=run_access.ledger_path(run_id), chatter=10)


def _record(monitor: RunMonitor, event: str, data: dict, *, actor: str | None = None, team: str = "run") -> None:
    asyncio.run(monitor.record(team, event, level=1, summary=event, actor=actor, data=data))


def _started(run_id: str, question: str = "why is the sky blue", *, attended: bool = True,
             handler: str = "TelegramHandler") -> RunMonitor:
    from auto_research.graph.runtime import launch_topology
    from auto_research.monitor.events import LEDGER_FORMAT

    monitor = _monitor(run_id)
    _record(monitor, "run.start", {
        "run_id": run_id, "request": ResearchRequest(question=question).model_dump(mode="json"),
        "topology": launch_topology().model_dump(mode="json"), "ledger_format": LEDGER_FORMAT,
        "human_attended": attended, "human_channel": handler if attended else None})
    return monitor


@pytest.mark.xfail(strict=True, reason="needles on rows_from (ui_launch_nav, main's ruling on review F7)")
def test_rows_from_with_needles_parses_only_the_lines_holding_one_and_moves_the_cursor_past_all(runtime):
    """``rows_from(run_id, offset, needles=...)`` hands back only the complete lines holding one of the needles (the
    reader's own filter, ``monitor.events.read_rows``), and the offset past every complete line read, so a follower
    that filters never reads a line twice and never misses one."""
    from auto_research import run_access

    monitor = _started("r2")
    _record(monitor, "run.note", {"n": 1})
    _record(monitor, "coder.text", {"n": 2})
    everything, end = run_access.rows_from("r2", 0)
    rows, offset = run_access.rows_from("r2", 0, needles=('"coder.',))
    assert [row["event"] for row in rows] == ["coder.text"] and offset == end
    assert run_access.rows_from("r2", offset, needles=('"run.start"',)) == ([], offset)


def test_paths_and_identity_are_production_s(runtime):
    from auto_research import run_access
    from auto_research.graph.detached import resolve_run_id
    from auto_research.sandbox.workspace import ledger_dir, resolve_record

    assert run_access.ledger_path("r1") == resolve_record("r1", "monitor.jsonl")
    assert run_access.socket_path("r1") == ledger_dir("r1") / "ui.sock"
    request = ResearchRequest(question="q")
    assert run_access.run_id_for(request, None) == resolve_run_id(request, "auto", topology=None)
    minted = {run_access.new_run_id() for _ in range(3)}
    assert len(minted) == 3 and all(len(rid) == 32 for rid in minted)


def test_rows_from_reads_only_complete_new_lines(runtime):
    from auto_research import run_access

    monitor = _started("r1")
    _record(monitor, "run.note", {"n": 1})
    rows, offset = run_access.rows_from("r1", 0)
    assert [row["event"] for row in rows] == ["run.start", "run.note"]
    path = run_access.ledger_path("r1")
    line = json.dumps({"event": "run.partial", "data": {}}) + "\n"
    with path.open("a", encoding="utf-8") as out:
        out.write(line[:10])  # a line still being written
    assert run_access.rows_from("r1", offset) == ([], offset)
    with path.open("a", encoding="utf-8") as out:
        out.write(line[10:] + line[:10])  # its writer finishes it and starts another
    rows, mid = run_access.rows_from("r1", offset)
    assert [row.get("event") for row in rows] == ["run.partial"] and mid == offset + len(line)
    with path.open("a", encoding="utf-8") as out:
        out.write(line[10:])  # the monitor's open file ends no other writer's line
    _record(monitor, "run.note", {"n": 2})
    rows, later = run_access.rows_from("r1", mid)
    assert [row.get("event") for row in rows] == ["run.partial", "run.note"]
    assert [row.get("data", {}).get("n") for row in rows if row.get("event") == "run.note"] == [2]
    assert later > mid
    assert run_access.rows_from("absent", 0) == ([], 0)


def test_a_finished_run_reads_finished_with_its_question_reports_and_cost(runtime):
    from auto_research import run_access
    from auto_research.schemas.run_view import RunSummary

    monitor = _started("r1", "why is the sky blue")
    _record(monitor, "run.report", {"version": 1, "html": "/x/v1/report.html"})
    _record(monitor, "run.finish", {"run_id": "r1", "verdict": {}, "cost_usd": 0.0})
    _record(monitor, "run.end", {"status": "finished"})
    summary = run_access.run_summary("r1")
    assert isinstance(summary, RunSummary)
    assert (summary.id, summary.question, summary.state) == ("r1", "why is the sky blue", "finished")
    assert summary.attended is True and summary.channel == "telegram"  # the channel's name (B-14)
    assert summary.reports == [1] and summary.resumable is False and summary.started
    json.loads(summary.model_dump_json())  # JSON-ready


def test_a_run_ended_by_nothing_reads_died_and_resumable(runtime):
    from auto_research import run_access

    _started("r2")
    summary = run_access.run_summary("r2")
    assert summary.state == "died" and summary.resumable is True


def test_a_run_whose_request_was_recorded_in_an_older_shape_is_not_resumable(runtime):
    """Row E2 of ui_e2e (review F3): a run whose recorded request today's ``ResearchRequest`` does not read is
    refused at resume ("older shape", main's ruling F9), so its summary does not offer the resume."""
    from auto_research import run_access
    from auto_research.graph.runtime import launch_topology
    from auto_research.monitor.events import LEDGER_FORMAT

    monitor = _monitor("old")
    _record(monitor, "run.start", {
        "run_id": "old", "request": {"query": "why is the sky blue"},
        "topology": launch_topology().model_dump(mode="json"), "ledger_format": LEDGER_FORMAT,
        "human_attended": False, "human_channel": None})
    _record(monitor, "run.end", {"status": "stopped"})
    summary = run_access.run_summary("old")
    assert summary.state == "stopped" and summary.resumable is False
    with pytest.raises(run_access.ResumeRefusedError, match="older shape"):
        run_access.resume("old")


@pytest.mark.parametrize(("handler", "channel", "resumable"), [
    ("HumanEdge", "ui", True), ("TelegramHandler", "telegram", True), ("function", None, False)])
def test_a_run_s_channel_is_its_name_and_resumable_only_where_resume_reopens_it(runtime, handler, channel, resumable):
    """Review B-6, B-14: the channel a run's ``run.start`` recorded (its handler's class) reads as the channel's name
    by the connector table (``HumanEdge`` is row H's ``ui``); a channel no detached resume reopens (the terminal's
    function handler) is no channel name and the run is not resumable."""
    from auto_research import run_access

    _started("rc", handler=handler)
    summary = run_access.run_summary("rc")
    assert (summary.channel, summary.resumable, summary.state) == (channel, resumable, "died")


def test_a_stopped_run_and_a_refused_resume_after_it(runtime):
    """The last ``run.end`` decides, a refused attempt's skipped: a resume refused after a stop leaves it stopped."""
    from auto_research import run_access

    monitor = _started("r3")
    _record(monitor, "run.interrupted", {"reason": "human /stop", "by": "human"})
    _record(monitor, "run.end", {"status": "stopped"})
    _record(monitor, "run.resume.refused", {"run_id": "r3", "error": "x"})
    _record(monitor, "run.end", {"status": "refused", "error": "x"})
    summary = run_access.run_summary("r3")
    assert summary.state == "stopped" and summary.resumable is True


def test_a_launch_refused_before_it_started_reads_failed_with_its_error(runtime):
    from auto_research import run_access

    monitor = _monitor("r4")
    _record(monitor, "unit.seat.refused", {"error": "seat x: model: unknown"})
    _record(monitor, "run.end", {"status": "refused", "error": "seat x: model: unknown"})
    summary = run_access.run_summary("r4")
    assert summary.state == "failed" and "unknown" in (summary.error or "")


def test_runs_lists_every_run_newest_first(runtime):
    from auto_research import run_access

    _started("old")
    _started("new")
    assert [s.id for s in run_access.runs()][:2] == ["new", "old"]


def test_open_questions_name_both_kinds_and_whether_each_is_open(runtime):
    from auto_research import run_access

    monitor = _started("r5")
    _record(monitor, "channel.message", {"from": "librarian_io", "to": "human", "route": "human",
                                         "query_id": "q-seat", "text": "which band?"},
            actor="librarian_io", team="channel")
    _record(monitor, "channel.message", {"from": "librarian_io", "to": "human", "route": "human",
                                         "query_id": "q-done", "text": "ok?"}, actor="librarian_io", team="channel")
    _record(monitor, "channel.reply", {"query_id": "q-done", "answer": "yes", "files": [], "notes": []},
            actor="librarian_io", team="channel")
    query = HumanQuery(kind="report", message="report 1", asked_by="reviewer")
    _record(monitor, "run.human.sent", {"version": 1, "query": query.model_dump(mode="json"), "attachment": None},
            actor="reviewer")
    found = {q.query_id: q for q in run_access.open_questions("r5")}
    assert found["q-seat"].open is True and found["q-seat"].kind == "question"
    assert found["q-done"].open is False
    assert found[query.id].open is True and found[query.id].kind == "report"
    assert "".join(s.text for s in found["q-seat"].text if s.type == "plain") == "which band?"


def test_segments_are_the_boxes_production_draws_for_a_reader(tmp_path):
    """``text_segments`` and ``render_values`` print from one tree: drawn back as ⟦kind shown handle⟧, the
    segments are the reader's text, character for character."""
    from auto_research.provenance import ReceiptStore
    from auto_research.provenance.bindings import render_values, text_segments
    from tests.fixtures.store_records import store_read
    from tests.fixtures.toolkit import RECORDED_COMMIT

    store = ReceiptStore(tmp_path / "receipts")
    fit = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.demo_utils.fit",
                     toolkit_commit=RECORDED_COMMIT, data='{"kT": 1.2345}', inputs=[store_read()])
    prose = f"kT {{{{{fit.handle}#/kT}}}} then ⟦typed⟧ and {{{{nope:r9#/x}}}}."
    segments = text_segments(prose, store)
    boxes = [s for s in segments if s.type == "box"]
    assert [(b.kind, b.shown, b.handle) for b in boxes] == [("evidence", "1.23", f"{fit.handle}#/kT")]
    drawn = "".join(s.text if s.type == "plain" else f"⟦{s.kind} {s.shown} {s.handle}⟧" for s in segments)
    assert drawn == render_values(prose, store)


def test_a_quote_and_a_paper_value_are_boxes_with_their_place(tmp_path):
    """A quote's box shows it in its quote marks; a paper value's carries its place (``locator``), drawn
    back after the handle as ``render_values`` prints it."""
    from auto_research.provenance import ReceiptStore, sha256_file
    from auto_research.provenance.bindings import render_values, text_segments
    from tests.fixtures.store_records import store_read
    from tests.fixtures.toolkit import RECORDED_COMMIT

    store = ReceiptStore(tmp_path / "receipts")
    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(b"%PDF-1.7\nPD = 4.0 plain ascii body")
    paper = store.mint(source="lib", kind="paper", produced_by="read_paper", path=pdf, title="T",
                       source_path=pdf, source_sha256=sha256_file(pdf))
    printed = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.xspec_utils.fit",
                         toolkit_commit=RECORDED_COMMIT, data="slope = 1.27 over 3 bins", inputs=[store_read()])
    prose = f'PD {{{{{paper.handle} "4.0 ± 0.2 %" Table 2}}}}; slope {{{{{printed.handle} "slope = 1.27"}}}}.'
    segments = text_segments(prose, store)
    boxes = [(s.kind, s.shown, s.handle, s.locator) for s in segments if s.type == "box"]
    assert boxes == [("paper", '"4.0 ± 0.2 %"', paper.handle, "Table 2"),
                     ("evidence", '"slope = 1.27"', printed.handle, None)]
    drawn = "".join(s.text if s.type == "plain" else
                    f"⟦{s.kind} {s.shown} {s.handle}{f' {s.locator}' if s.locator else ''}⟧" for s in segments)
    assert drawn == render_values(prose, store)


class _Script:
    """The worker's model in this file's session test: answers each call with its script's next response."""

    def __init__(self, script):
        self.script = list(script)

    async def call(self, messages, **kwargs):
        return self.script.pop(0)


def test_a_session_is_the_ledger_rebuild_with_texts_as_segments(runtime, tmp_path):
    from auto_research import run_access
    from auto_research.models.types import ModelMessage, ModelResponse, ToolCall
    from auto_research.provenance import ReceiptStore
    from auto_research.provenance.bindings import render_values
    from auto_research.run_control import RunControl
    from auto_research.sandbox.workspace import run_dir
    from auto_research.schemas.run_view import SessionView
    from tests.fixtures.store_records import store_read
    from tests.fixtures.toolkit import RECORDED_COMMIT
    from tests.test_history_ledger import _Tools, _worker

    store = ReceiptStore.for_run(run_dir("r6"))
    fit = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.demo_utils.fit",
                     toolkit_commit=RECORDED_COMMIT, data='{"kT": 1.2345}', inputs=[store_read()])
    monitor = _started("r6")
    script = [ModelResponse(content=f"kT is {{{{{fit.handle}#/kT}}}}.",
                            tool_calls=[ToolCall(id="c1", name="note", arguments={"text": "hi"})], stop="tool_use"),
              ModelResponse(tool_calls=[ToolCall(id="c2", name="turn_end", arguments={})])]
    worker = _worker(_Script(script), monitor)
    worker.run_control = RunControl()
    seed = [ModelMessage(role="system", content="you are a worker"),
            ModelMessage(role="user", content="the task: " + render_values(f"{{{{{fit.handle}#/kT}}}}", store))]
    from tests.test_history_ledger import _figure, _png
    from auto_research.schemas import DocumentRef
    import hashlib
    from datetime import UTC, datetime

    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4 tiny")
    doc = DocumentRef(path=pdf, title="doc", mime_type="application/pdf", created_at=datetime(2026, 12, 7, tzinfo=UTC),
                      sha256=hashlib.sha256(pdf.read_bytes()).hexdigest())
    asyncio.run(worker._react_loop(
        seed_messages=seed, tools=_Tools(_figure(_png(tmp_path / "f.png")), doc), action="analyze", cap=3,
        require_terminal=True, terminal_tools=frozenset({"turn_end"}), free_tools=frozenset({"turn_end"})))
    view = run_access.session("r6", "analyst_worker_0")
    assert isinstance(view, SessionView) and len(view.turns) == 1
    entries = view.turns[0].entries
    said = next(e for e in entries if e.kind == "assistant" and any(s.type == "box" for s in e.segments))
    assert [(s.kind, s.shown) for s in said.segments if s.type == "box"] == [("evidence", "1.23")]
    call = next(e for e in entries if e.kind == "tool_call" and e.name == "note")
    assert call.call_id == "c1" and call.arguments == {"text": "hi"}
    assert any(e.kind == "tool_result" and e.call_id == "c1" for e in entries)
    # Main's ruling 4 (row T2): a box is only what a delivery recorded; a user message no delivery recorded
    # reads as the plain text it is, even holding a drawn-looking box (the delivered case:
    # tests/test_run_access_tail.py).
    task = next(e for e in entries if e.kind == "user")
    assert all(s.type == "plain" for s in task.segments) and "⟦evidence 1.23" in task.segments[0].text
    json.loads(view.model_dump_json())


def test_a_unit_s_cost_is_production_s_per_instance_spend(runtime):
    """Review B-8: a session's cost is ``monitor.metrics``'s spend for the instance, so a ledger from before
    ``cost.call`` named its instance gives a role's spend to the one instance of that role."""
    from auto_research import run_access

    monitor = _started("r9")
    _record(monitor, "unit.spawn", {"instance": "solo", "definition": "analyst", "parent": None}, actor="solo")
    _record(monitor, "unit.spawn", {"instance": "rev", "definition": "reviewer", "parent": None}, actor="rev")
    _record(monitor, "cost.call", {"role": "analyst", "total_cost_usd": 0.5}, team="observability")
    _record(monitor, "cost.call", {"role": "reviewer", "total_cost_usd": 2.0}, team="observability")
    assert (run_access.session("r9", "solo").cost_usd, run_access.session("r9", "rev").cost_usd) == (0.5, 2.0)


def test_design_reads_are_the_configuration_s(runtime):
    from auto_research import run_access
    from auto_research.graph.runtime import configured_topology, launch_topology
    from auto_research.units.definitions import definition_of

    templates = run_access.templates()
    assert {"reviewer", "analyst", "librarian_io"} <= set(templates)
    assert templates["analyst"] == definition_of("analyst").model_dump(mode="json")
    assert run_access.default_topology() == launch_topology(configured_topology()).model_dump(mode="json")
    seat = run_access.seat_schema()
    edits = seat["properties"]["edits"]["properties"]
    assert "name" not in edits and "model" in edits
    assert set(run_access.models()) >= {"reviewer", "analyst"}
    member = next(iter(run_access.models()["analyst"]))
    choices = set(edits["model"]["enum"])  # the unit-facing roles, each whole and by member (B-15)
    assert {"analyst", f"analyst/{member}", "reviewer", "librarian_io"} <= choices
    assert not any(c.split("/")[0] in {"coder", "status_monitor", "overseer", "analyst_colead"} for c in choices)
    assert set(json.dumps(seat["properties"]["definition"]).split('"')) >= set(templates)
    assert {"Topology", "SeatSpec", "UnitDefinition"} <= set(run_access.schemas())


def test_channels_say_which_can_run_here(runtime, monkeypatch, tmp_path):
    """Review B-9: a connector's variables count when set in this process or in the ``.env`` the launch loads
    (``env.env_names_set``, names only: nothing is set here, no value leaves it)."""
    import os

    from auto_research import env, run_access
    from auto_research.hitl import SlackHandler

    dotenv = tmp_path / ".env"
    dotenv.write_text("SLACK_HUMAN_CHANNEL=c1\nSLACK_BOT_TOKEN=xb\nSLACK_APP_TOKEN=\n", encoding="utf-8")
    monkeypatch.setattr(env, "_ENV_FILE", dotenv)
    for var in ("TELEGRAM_BOT_TOKEN", *SlackHandler.ENV_VARS):
        monkeypatch.delenv(var, raising=False)
    found = {c.name: c for c in run_access.channels()}
    assert found["ui"].available and found["none"].available
    assert not found["telegram"].available and "TELEGRAM_BOT_TOKEN" in found["telegram"].why
    assert not found["cli"].available  # a detached run has no terminal
    # an empty value is unset; the launch check's own words (hitl.resolve.channel_problem, row T1)
    assert not found["slack"].available and "SLACK_APP_TOKEN" in found["slack"].why
    assert "SLACK_BOT_TOKEN" not in found["slack"].why and "SLACK_HUMAN_CHANNEL" not in found["slack"].why
    assert "xb" not in json.dumps([c.model_dump() for c in found.values()])
    assert not any(var in os.environ for var in SlackHandler.ENV_VARS)
    monkeypatch.setenv("SLACK_APP_TOKEN", "xa")
    assert {c.name: c for c in run_access.channels()}["slack"].available
    monkeypatch.setenv("SLACK_BOT_TOKEN", "")  # set but empty: the launch's load_dotenv keeps it, so it is unset
    assert "SLACK_BOT_TOKEN" in {c.name: c for c in run_access.channels()}["slack"].why


@pytest.fixture
def launched(monkeypatch):
    """Every backend ``run_access`` would spawn, recorded instead (``graph.detached._default_launcher``): a
    test never starts a real run, and a refusal that regresses fails here rather than launching. A resumed
    stand-in takes the run up as a backend does past its checks: its ``run.start`` on the ledger (row T2, L-2:
    ``run_access.resume`` returns once the backend decided)."""
    calls: list[dict] = []

    def record(request, run_id, run_directory, **kw):
        calls.append({"request": request, "run_id": run_id, **kw})
        if kw.get("resume"):
            _record(_monitor(run_id), "run.start", {"run_id": run_id})
        return 0

    monkeypatch.setattr("auto_research.graph.detached._default_launcher", record)
    return calls


def test_a_launch_duplicate_of_a_finished_run_is_refused_naming_it(runtime, launched):
    from auto_research import run_access

    request = ResearchRequest(question="dup")
    rid = run_access.run_id_for(request, None)
    monitor = _started(rid, "dup")
    _record(monitor, "run.finish", {"run_id": rid, "verdict": {}})
    _record(monitor, "run.end", {"status": "finished"})
    with pytest.raises(run_access.LaunchDuplicate) as refused:
        run_access.launch(request, None, channel="ui")
    assert (refused.value.state, refused.value.run_state, refused.value.run_id) == ("finished", "finished", rid)
    assert launched == []


def test_a_launch_duplicate_of_a_stopped_run_names_its_state(runtime, launched):
    """Review B-13: a run that exists and is not running is ``finished`` to a launch, with its own state
    (``run_state``) beside it, so the UI can offer to resume it."""
    from auto_research import run_access

    monitor = _started("r10")
    _record(monitor, "run.end", {"status": "stopped"})
    with pytest.raises(run_access.LaunchDuplicate) as refused:
        run_access.launch(ResearchRequest(question="q"), None, run_id="r10")
    assert (refused.value.state, refused.value.run_state) == ("finished", "stopped") and launched == []


def test_a_resume_of_a_finished_run_is_refused_with_production_s_reason(runtime, launched):
    from auto_research import run_access

    monitor = _started("r7")
    _record(monitor, "run.finish", {"run_id": "r7", "verdict": {}})
    _record(monitor, "run.end", {"status": "finished"})
    with pytest.raises(run_access.ResumeRefusedError) as refused:
        run_access.resume("r7")
    assert "finished" in refused.value.reason
    assert launched == []


def test_a_launch_hands_the_backend_its_channel_and_topology_file(runtime, launched):
    """Review B-5: a launch's own path, through the launcher: the channel as given, a topology given as data
    written beside the run's records and passed as its path."""
    import yaml

    from auto_research import run_access

    topology = run_access.default_topology()
    rid = run_access.launch(ResearchRequest(question="q"), topology, channel="none", new_id=True)
    assert len(rid) == 32 and len(launched) == 1
    call = launched[0]
    assert (call["run_id"], call["human_channel"], call.get("resume", False)) == (rid, "none", False)
    assert yaml.safe_load(call["topology"].read_text(encoding="utf-8")) == topology


def test_a_run_holding_its_lock_before_its_run_start_refuses_a_second_launch(runtime, launched):
    """Review B-1, row L: a backend holding the run's lock though its ledger holds no ``run.start`` yet (the
    launch's checks take minutes) is running: a second launch or a resume at its id is refused."""
    from auto_research import run_access
    from tests.test_run_lock import _holder, _stop

    proc = _holder("busy")
    try:
        with pytest.raises(run_access.LaunchDuplicate) as refused:
            run_access.launch(ResearchRequest(question="q"), None, run_id="busy")
        assert refused.value.state == "running" and launched == []
        with pytest.raises(run_access.ResumeRefusedError):
            run_access.resume("busy")
    finally:
        _stop(proc)
    assert launched == []


@pytest.mark.parametrize(("attended", "channel"), [(True, "telegram"), (False, "none")])
def test_a_resume_reopens_the_channel_its_launch_recorded(runtime, launched, attended, channel):
    """Review B-3, B-5: a stopped run resumes under ``--resume`` on the channel its ``run.start`` recorded
    (its handler's class mapped back to its name)."""
    from auto_research import run_access

    monitor = _started("r8", attended=attended)
    _record(monitor, "run.end", {"status": "stopped"})
    run_access.resume("r8")
    assert [(c["run_id"], c["human_channel"], c["resume"]) for c in launched] == [("r8", channel, True)]


def test_a_launch_and_a_resume_tell_the_backend_the_ui_asked(runtime, launched):
    """Row LV6b-R (review D2): ``run_access`` names itself to the launcher (``requested_by="ui"``), which puts it
    on the backend's command line (``--requested-by``), so ``run.start``/``run.resume`` record ``ui`` (the
    browser test pins the ledger; this pins the path at the quick tier)."""
    from auto_research import run_access
    from auto_research.graph import detached

    rid = run_access.launch(ResearchRequest(question="q"), None, channel="none", new_id=True)
    monitor = _started("r9", attended=False)
    _record(monitor, "run.end", {"status": "stopped"})
    run_access.resume("r9")
    assert [(c["run_id"], c.get("requested_by")) for c in launched] == [(rid, "ui"), ("r9", "ui")]
    for resume in (False, True):
        argv = detached._backend_argv("q", "r", chatter=10, report_formats=None, human_channel="none",
                                      resume=resume, requested_by="ui")
        assert argv[argv.index("--requested-by") + 1] == "ui"


@pytest.mark.parametrize(("code", "out", "problems"), [
    (0, "[]", []), (1, '[{"path": "/channel", "message": "unset"}]', [("/channel", "unset")]),
    (1, "", None), (1, "[]", None), (0, '[{"path": "/x", "message": "m"}]', None), (2, "[]", None), (0, "oops", None)])
def test_check_reads_the_entry_s_answer_and_never_a_crash_as_clean(monkeypatch, code, out, problems):
    """Review B-4: exit 0 with no problem, exit 1 with at least one; anything else (a crash exits 1 with no
    output) raises instead of reading as a clean check. The row C entry is outside this row: its process faked."""
    import subprocess

    from auto_research import run_access

    from auto_research.env import runtime_timeouts

    def answer(argv, **kw):
        assert argv[1:4] == ["-m", "auto_research", "--check"]
        assert kw["timeout"] == runtime_timeouts().ui_check_s  # orchestration.yaml ui_check_timeout_s
        return subprocess.CompletedProcess(argv, code, stdout=out, stderr="Traceback")

    monkeypatch.setattr(run_access.subprocess, "run", answer)
    if problems is None:
        with pytest.raises(RuntimeError, match="did not run"):
            run_access.check("q", None, "none")
    else:
        assert [(p.path, p.message) for p in run_access.check("q", None, "none")] == problems


def test_a_check_that_does_not_answer_in_time_raises(monkeypatch):
    import subprocess

    from auto_research import run_access

    def hang(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    monkeypatch.setattr(run_access.subprocess, "run", hang)
    with pytest.raises(RuntimeError, match="did not answer"):
        run_access.check("q", None, "none")


def test_run_access_imports_only_production():
    """A guard (not a row behaviour): the module the UI imports pulls in no test or dev code."""
    import ast
    from pathlib import Path

    import auto_research.run_access as module

    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    names = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    names |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    assert not any(name.startswith(("tests", "scripts", "benchmarks", "ui")) for name in names)


def test_reading_a_run_writes_nothing(runtime):
    """Review B-12: the UI's reads create no record folder for a run that has none."""
    from auto_research import run_access
    from auto_research.sandbox.workspace import ledger_dir

    run_access.session("nobody", "analyst")
    run_access.open_questions("nobody")
    assert run_access.run_summary("nobody").state == "absent"
    assert not ledger_dir("nobody").exists()


def test_an_unknown_end_status_reads_failed_naming_it_never_a_raise(runtime):
    """Main's S1b (b): a ``run.end`` status this runtime does not know (a newer writer, a torn edit) reads
    ``failed`` with the status named, so one odd ledger never breaks the whole runs list."""
    from auto_research import run_access

    monitor = _started("r_odd")
    _record(monitor, "run.end", {"status": "exploded"})
    summary = run_access.run_summary("r_odd")
    assert summary.state == "failed" and "exploded" in (summary.error or "")
    assert "r_odd" in [s.id for s in run_access.runs()]
    _record(monitor, "run.end", {"status": ["not", "a", "name"]})  # unhashable: still read, never raised (review T3 F1)
    assert run_access.run_summary("r_odd").state == "failed"


def test_a_request_given_as_its_mapping_is_launched_as_the_request(runtime, launched):
    """The UI sends JSON: ``launch`` reads a request mapping as ``ResearchRequest`` before anything else, so the
    launcher (``detached._backend_argv``) is handed the model it takes."""
    from auto_research import run_access

    rid = run_access.launch({"question": "why?", "constraints": ["c1"]}, None, channel="ui", new_id=True)
    assert launched[0]["run_id"] == rid
    assert launched[0]["request"] == ResearchRequest(question="why?", constraints=["c1"])

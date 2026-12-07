"""Row T2 (module ui_runtime, step 6b tail; main's rulings 1, 4 of 2026-12-07 and ui_server's (a), report folder,
connect, resume reasons).

The delivery test (ruling 1: a delivered text's segments recorded on its delivery's ledger line, shown by the
session; a round trip through each delivery printer) is the row's own first test, written by its agent before its
code: the delivery paths are named in its brief.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from auto_research.monitor import RunMonitor
from auto_research.schemas import ResearchRequest

pytestmark = pytest.mark.xfail(strict=True, reason="row T2: run_access tail (run_id, report folder, connect)")


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "rt"))
    return tmp_path / "rt"


@pytest.mark.parametrize("bad", ["2026/12/07", "..", "a b", ""])
def test_a_launch_run_id_follows_production_s_rule(runtime, bad):
    from auto_research import run_access

    with pytest.raises(run_access.LaunchRefused) as refused:
        run_access.launch(ResearchRequest(question="q"), None, channel="ui", run_id=bad)
    assert refused.value.path == "/run_id"


def test_a_report_folder_is_where_the_router_published_that_version(runtime):
    from auto_research import run_access
    from auto_research.graph.router import version_dir

    assert run_access.report_folder("r1", 2) == version_dir("r1", 2)
    with pytest.raises(ValueError):
        run_access.report_folder("../x", 1)


def test_connect_reaches_the_run_s_socket_however_deep_its_folder(tmp_path, monkeypatch):
    from auto_research import run_access
    from auto_research.hitl.ui import RunSocket

    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / ("d" * 120)))
    monitor = RunMonitor(run_id="r2", jsonl_path=run_access.ledger_path("r2"), chatter=10)

    async def go():
        sock = RunSocket("r2", monitor=monitor)
        await sock.start()
        try:
            async with run_access.connect("r2") as client:
                assert isinstance(client, httpx.AsyncClient)
                reply = await client.post("/stop", json={})
            assert reply.status_code == 409 and "starting" in reply.json()["text"]
        finally:
            await sock.aclose()

    asyncio.run(go())


class _Script:
    """The worker's model here: answers each call with its script's next response."""

    def __init__(self, script):
        self.script = list(script)

    async def call(self, messages, **kwargs):
        return self.script.pop(0)


def test_a_model_typed_bracket_in_a_tool_result_reads_as_the_plain_text_it_is(runtime, tmp_path):
    """Ruling 4: only a delivered text's recorded segments are boxes; a ⟦ ⟧ a model typed into a tool's
    arguments, echoed in its result, shows as the plain text it is."""
    from auto_research import run_access
    from auto_research.models.types import ModelMessage, ModelResponse, ToolCall
    from auto_research.run_control import RunControl
    from tests.test_history_ledger import _worker

    monitor = RunMonitor(run_id="r3", jsonl_path=run_access.ledger_path("r3"), chatter=10)
    from auto_research.agents.react import ReadOnlyToolProvider, ToolOutcome

    async def echo(args):  # a harness tool returning what it read, as read_file or the shell does
        return ToolOutcome(text=args["text"])

    tools = ReadOnlyToolProvider(roots=[tmp_path], include_text_search=False, include_open_paper=False,
                                 turn_end_validator=lambda: [],
                                 extra_tools=[({"name": "echo", "description": "echo", "input_schema": {
                                     "type": "object", "properties": {"text": {"type": "string"}}}}, echo)])
    typed = "the model wrote ⟦evidence 9.99 x:r1#/k⟧ here"
    script = [ModelResponse(tool_calls=[ToolCall(id="c1", name="echo", arguments={"text": typed})],
                            stop="tool_use"),
              ModelResponse(tool_calls=[ToolCall(id="c2", name="turn_end", arguments={})])]
    worker = _worker(_Script(script), monitor)
    worker.run_control = RunControl()
    seed = [ModelMessage(role="system", content="s"), ModelMessage(role="user", content="the task")]
    asyncio.run(worker._react_loop(
        seed_messages=seed, tools=tools, action="analyze", cap=3,
        require_terminal=True, terminal_tools=frozenset({"turn_end"}), free_tools=frozenset({"turn_end"})))
    entries = run_access.session("r3", "analyst_worker_0").turns[0].entries
    result = next(e for e in entries if e.kind == "tool_result" and e.call_id == "c1")
    assert all(s.type == "plain" for s in result.segments)
    assert typed in "".join(s.text for s in result.segments)


def test_a_delivered_report_and_answer_are_recorded_as_the_segments_the_parent_read(runtime, tmp_path):
    """Ruling 1: a child's filed report and a job's answer reach the parent through production's delivery
    (``units.spawn.Spawner``: ``_deliver``, ``_answer``), printed for their reader inside a JSON document; the
    delivery's ledger line (``inbox.put``) records the text's segments, which print back
    (``bindings.print_segments``) exactly to the text the parent read in its turn, and the session shows the
    boxes with the receipt's own values (a quote's and a string's ``"``, ``\\`` and newline unescaped)."""
    from types import SimpleNamespace

    from auto_research import run_access
    from auto_research.agents import history
    from auto_research.agents.react import ReadOnlyToolProvider
    from auto_research.agents.roles import _for_reader
    from auto_research.models.types import ModelMessage, ModelResponse, ToolCall, ToolResultMessage
    from auto_research.monitor.events import read_rows
    from auto_research.provenance import ReceiptStore, sha256_file
    from auto_research.provenance.bindings import print_segments, text_segments
    from auto_research.run_control import INBOX_PUT, RunControl
    from auto_research.sandbox.workspace import run_dir
    from auto_research.schemas import AnalystReport
    from auto_research.schemas.analysis import AnswerReport
    from auto_research.units import Run, RunScope
    from auto_research.units.definitions import definition_of
    from auto_research.units.spawn import Child, Job, Spawner
    from tests.fixtures.store_records import store_read
    from tests.fixtures.toolkit import RECORDED_COMMIT
    from tests.test_history_ledger import _worker

    store = ReceiptStore.for_run(run_dir("r4"))
    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(b"%PDF-1.7\nPD = 4.0 plain ascii body")
    paper = store.mint(source="lib", kind="paper", produced_by="read_paper", path=pdf, title="T",
                       source_path=pdf, source_sha256=sha256_file(pdf)).handle
    label = 'say "hi" a\\b\nline2'
    fit = store.mint(source="w1", kind="result", produced_by="research_toolkit.demo_utils.fit",
                     toolkit_commit=RECORDED_COMMIT, inputs=[store_read()],
                     data=json.dumps({"kT": 1.2345, "label": label})).handle
    printed = store.mint(source="w1", kind="result", produced_by="research_toolkit.xspec_utils.fit",
                         toolkit_commit=RECORDED_COMMIT, data="slope = 1.27 over 3 bins", inputs=[store_read()]).handle
    report = AnalystReport(summary=f"kT {{{{{fit}#/kT}}}}; label {{{{{fit}#/label}}}} ⟦typed⟧", status="succeeded",
                           findings=[f'slope {{{{{printed} "slope = 1.27"}}}}',
                                     f'PD {{{{{paper} "4.0 ± 0.2 %" Table 2}}}}'])
    answer = AnswerReport(answer=f'the label is {{{{{fit}#/label}}}}, slope {{{{{printed} "slope = 1.27"}}}}',
                          status="succeeded")

    monitor = RunMonitor(run_id="r4", jsonl_path=run_access.ledger_path("r4"), chatter=10)
    control = RunControl(ledger=monitor)
    run = Run(max_agents=20, max_depth=5, scope=RunScope(
        read=frozenset({"run", "runs", "papers", "toolkits", "software"}), write=frozenset({"own"}), network=True,
        environments=frozenset()))
    run.start(definition_of("analyst"), instance="analyst_worker_0")
    spawner = Spawner(run, context=SimpleNamespace(run_id="r4", run_control=control, monitor=monitor, router=None))
    spawner.units["w2"] = SimpleNamespace(receipts=store, source="w2")
    child = Child(instance="w1", parent="analyst_worker_0", definition="analyst", source="w1",
                  unit=SimpleNamespace(receipts=store), key="brief/1")
    job = Job(id="analyst_worker_0/c9", requester="analyst_worker_0", receiver="w2", sha256="0" * 64)

    async def deliver():
        await spawner._deliver(child, report, None, key="brief/1")
        await spawner._answer(job, answer, None)

    asyncio.run(deliver())
    # The parent reads both in its turn (its inbox drained by production's loop).
    worker = _worker(_Script([ModelResponse(tool_calls=[ToolCall(id="c1", name="turn_end", arguments={})])]),
                     monitor)
    worker.run_control = control
    tools = ReadOnlyToolProvider(roots=[tmp_path], include_text_search=False, include_open_paper=False,
                                 turn_end_validator=lambda: [])
    asyncio.run(worker._react_loop(
        seed_messages=[ModelMessage(role="system", content="s"), ModelMessage(role="user", content="the task")],
        tools=tools, action="analyze", cap=3, require_terminal=True, terminal_tools=frozenset({"turn_end"}),
        free_tools=frozenset({"turn_end"})))

    rows = list(read_rows(run_access.ledger_path("r4")))
    puts = [r["data"] for r in rows if r["event"] == INBOX_PUT and r["data"]["to"] == "analyst_worker_0"]
    assert [p["kind"] for p in puts] == ["report", "answer"]
    turn = list(history.turns_for(run_access.ledger_path("r4"), "analyst_worker_0").values())[-1]
    read = [m.content for m in turn.messages if isinstance(m, ModelMessage) and m.role == "user"]
    read += [p.content for m in turn.messages if isinstance(m, ToolResultMessage) for p in m.results]
    for put, filed in zip(puts, (report, answer)):
        assert print_segments(put["segments"]) == put["text"]
        assert any(put["text"] in text for text in read), "the parent read the recorded text"
        # What the model reads is unchanged: the report as JSON, each value in its drawn box.
        assert json.dumps(_for_reader(filed, store), ensure_ascii=False, indent=1) in put["text"]

    view = run_access.session("r4", "analyst_worker_0")
    shown = [s for t in view.turns for e in t.entries if e.kind == "user" for s in e.segments]
    boxes = [(s.kind, s.shown, s.handle, s.locator) for s in shown if s.type == "box"]
    expected = [(s.kind, s.shown, s.handle, s.locator) for text in (report.summary, *report.findings, answer.answer)
                for s in text_segments(text, store) if s.type == "box"]
    assert len(expected) == 6 and sorted(boxes) == sorted(expected)
    assert ("evidence", label, f"{fit}#/label", None) in boxes, "a string value as the receipt holds it"
    assert ("evidence", '"slope = 1.27"', printed, None) in boxes
    assert ("paper", '"4.0 ± 0.2 %"', paper, "Table 2") in boxes
    assert not any("⟦" in s.text for s in shown if s.type == "plain"), "a typed ⟦ ⟧ prints as a bracket"


@pytest.mark.slow
def test_a_resume_the_backend_refuses_raises_with_the_backend_s_own_reason(runtime):
    """Review L-2: a resume ``run_access`` lets go but the detached backend refuses (here: the run recorded
    report jobs this runtime cannot bind, which only the backend checks) raises ``ResumeRefusedError`` with
    the backend's own reason, read from the ``run.end`` its refused attempt wrote; the backend is production's
    (``python -m auto_research --resume``), started by production's launcher."""
    from auto_research import run_access
    from auto_research.graph.runtime import launch_topology
    from auto_research.monitor.events import LEDGER_FORMAT, read_rows
    from tests.test_run_access import _monitor, _record

    monitor = _monitor("r5")
    _record(monitor, "run.start", {
        "run_id": "r5", "request": ResearchRequest(question="q").model_dump(mode="json"),
        "topology": launch_topology().model_dump(mode="json"), "ledger_format": LEDGER_FORMAT,
        "human_attended": False, "human_channel": None, "report_jobs": {"no_such_class": ["report_written"]}})
    assert run_access.run_summary("r5").resumable, "run_access itself lets this resume go"
    with pytest.raises(run_access.ResumeRefusedError) as refused:
        run_access.resume("r5")
    assert "report jobs this runtime cannot bind" in refused.value.reason
    end = list(read_rows(run_access.ledger_path("r5")))[-1]
    assert end["event"] == "run.end" and end["data"]["status"] == "refused"
    assert refused.value.reason == end["data"]["error"]

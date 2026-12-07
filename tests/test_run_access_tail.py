"""Row T2 (module ui_runtime, step 6b tail; main's rulings 1, 4 of 2026-12-07 and ui_server's (a), report folder,
connect, resume reasons).

The delivery test (ruling 1: a delivered text's segments recorded on its delivery's ledger line, shown by the
session; a round trip through each delivery printer) is the row's own first test, written by its agent before its
code: the delivery paths are named in its brief.
"""

from __future__ import annotations

import asyncio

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

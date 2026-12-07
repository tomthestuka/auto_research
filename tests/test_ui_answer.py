"""Rows U and H together (module ui_runtime, step 6b): an answer sent through the run's UI socket reaches the
question's asker through production's delivery, and the call is on the ledger with its source (contract A).
The marker comes off once both rows are merged."""

from __future__ import annotations

import asyncio
import shutil
import tempfile

import httpx
import pytest

from auto_research.monitor import RunMonitor
from auto_research.monitor.events import read_rows
from auto_research.run_control import RunControl
from auto_research.schemas import HumanQuery

pytestmark = pytest.mark.xfail(strict=True, reason="rows U and H: the socket's /answer through the human edge")


@pytest.fixture
def runtime(monkeypatch):
    root = tempfile.mkdtemp(prefix="aru", dir="/tmp")
    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", root)
    yield root
    shutil.rmtree(root, ignore_errors=True)


def test_an_answer_through_the_socket_reaches_the_asker_once(runtime):
    from auto_research import run_access
    from auto_research.hitl.edge import HumanEdge
    from auto_research.hitl.router import SeatRouter
    from auto_research.hitl.ui import RunSocket

    monitor = RunMonitor(run_id="r1", jsonl_path=run_access.ledger_path("r1"), chatter=10)
    control = RunControl(ledger=monitor)
    edge = HumanEdge(None, monitor=monitor, run_control=control)
    router = SeatRouter(control, human_handler=edge, monitor=monitor)
    got: list[str] = []

    async def deliver(text, handles, kind):
        got.append(text)

    async def go():
        sock = RunSocket("r1", monitor=monitor, edge=edge)
        await sock.start()
        try:
            query = HumanQuery(kind="clarify_science", message="which band?", asked_by="analyst_a")
            router.ask_human(query, deliver=deliver)
            for _ in range(200):
                if query.id in edge.open_ids():
                    break
                await asyncio.sleep(0.01)
            transport = httpx.AsyncHTTPTransport(uds=str(run_access.socket_path("r1")))
            async with httpx.AsyncClient(transport=transport, base_url="http://run") as client:
                first = await client.post("/answer", json={"query_id": query.id, "text": "2-8 keV"})
                second = await client.post("/answer", json={"query_id": query.id, "text": "again"})
            assert first.status_code == 200 and first.json()["ok"] is True
            assert second.status_code == 409 and "not open" in second.json()["text"]
            for _ in range(200):
                if got:
                    break
                await asyncio.sleep(0.01)
        finally:
            await sock.aclose()
        return query.id

    query_id = asyncio.run(go())
    assert got and "2-8 keV" in got[0]
    rows = list(read_rows(monitor.jsonl_path))
    answers = [row["data"] for row in rows if row["event"] == "hitl.answer"]
    assert [(a["query_id"], a["accepted"], a["source"]) for a in answers] == [
        (query_id, True, "ui"), (query_id, False, "ui")]
    assert [row["data"]["source"] for row in rows if row["event"] == "channel.reply"] == ["ui"]

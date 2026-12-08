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


# ── row LV6b-P (the user's ruling (a), 2026-12-08): the launch ping on a UI-only edge is a recorded question ──

#: The launch ping recorded and answered through the page (``tmp_plan_module_ui_e2e.md`` row LV6b-P).
PING = pytest.mark.xfail(strict=True, reason="row LV6b-P (ui_e2e): the launch ping recorded on a UI-only edge")


def _ping_run(run_id: str, *, timeout_s: float, answer: str | None) -> tuple[list[dict], list, list, BaseException | None]:
    """Production's launch ping (``hitl.resolve.make_human_channel_check``) on a UI-only edge with the run's
    monitor bound, its socket serving; ``answer`` (when given) sent through the socket once the edge holds
    the ping open. Returns the ledger's rows, the open queries seen while it waited and after, and the check's
    error (``None``: it passed)."""
    from auto_research import run_access
    from auto_research.hitl.edge import HumanEdge
    from auto_research.hitl.resolve import make_human_channel_check
    from auto_research.hitl.router import open_queries
    from auto_research.hitl.ui import RunSocket

    monitor = RunMonitor(run_id=run_id, jsonl_path=run_access.ledger_path(run_id), chatter=10)
    control = RunControl(ledger=monitor)
    edge = HumanEdge(None, monitor=monitor, run_control=control)
    seen: list = []

    async def go() -> BaseException | None:
        sock = RunSocket(run_id, monitor=monitor, edge=edge)
        await sock.start()
        check = asyncio.ensure_future(make_human_channel_check(edge, timeout_s=timeout_s)())
        try:
            for _ in range(500):
                if edge.open_ids():
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            seen.append(open_queries(read_rows(run_access.ledger_path(run_id))))
            if answer is not None and edge.open_ids():
                transport = httpx.AsyncHTTPTransport(uds=str(run_access.socket_path(run_id)))
                async with httpx.AsyncClient(transport=transport, base_url="http://run") as client:
                    reply = await client.post("/answer", json={"query_id": edge.open_ids()[0], "text": answer})
                assert reply.status_code == 200 and reply.json()["ok"] is True, reply.text
            try:
                await check
                return None
            except Exception as exc:  # noqa: BLE001 - the test reads the check's outcome
                return exc
        finally:
            await sock.aclose()

    error = asyncio.run(go())
    rows = list(read_rows(run_access.ledger_path(run_id)))
    return rows, seen[0] if seen else [], open_queries(rows), error


@PING
def test_the_launch_ping_on_a_ui_only_edge_is_a_recorded_question_the_page_can_answer(runtime):
    """The ping is written as a seat's question is (``channel.message`` to ``human``, from ``preflight``, its
    query id), so the page's fold and ``run_access.open_questions`` show it with its answer box; an answer
    through the run's socket passes the check and closes the question on the ledger with its source."""
    rows, while_waiting, after, error = _ping_run("ping1", timeout_s=20, answer="yes")
    asked = [r for r in rows if r["event"] == "channel.message" and r["data"].get("to") == "human"]
    assert len(asked) == 1 and asked[0]["data"]["from"] == "preflight" and asked[0]["data"].get("query_id"), asked
    query_id = asked[0]["data"]["query_id"]
    assert [q.query_id for q in while_waiting] == [query_id], "open while the launch waits for it"
    assert error is None, error
    assert after == [], "closed once answered"
    replies = [r for r in rows if r["event"] == "channel.reply" and r["data"].get("query_id") == query_id]
    assert len(replies) == 1 and replies[0]["data"].get("source") == "ui", replies


@PING
def test_an_unanswered_launch_ping_is_closed_on_the_ledger(runtime):
    """A ping nobody answers fails the launch as today and leaves no open question behind (a resume tells
    every open question's asker it went unanswered; ``preflight`` is no unit to tell)."""
    rows, while_waiting, after, error = _ping_run("ping2", timeout_s=0.5, answer=None)
    assert len(while_waiting) == 1, "the ping was an open question while it waited"
    assert error is not None and "did not reply" in str(error), error
    assert after == [], "no open question left behind"

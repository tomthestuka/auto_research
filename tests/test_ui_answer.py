"""Rows U and H together (module ui_runtime, step 6b): an answer sent through the run's UI socket reaches the
question's asker through production's delivery, and the call is on the ledger with its source (contract A).
The marker comes off once both rows are merged."""

from __future__ import annotations

import asyncio
import json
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


# ── row LV6b-P (the user's ruling, refined 2026-12-08): the launch ping proves a remote channel ────────────
# With an inner channel (Telegram, Slack, the terminal) the ping goes to that channel and is recorded on the
# ledger, so the page shows it read-only; only the channel's reply counts and an answer from the UI is refused.
# On ``ui`` alone there is no remote channel to prove: no ping; the check passes as not applicable.

def _preflight_ping(run_id: str, inner: object, *, timeout_s: float, during=None) -> tuple[list[dict], BaseException | None, float]:
    """Production's launch checklist holding only the ``human_channel`` check, built as
    ``preflight.build_default_preflight`` builds it (``make_human_channel_check``) over a human edge with
    ``inner`` (``None``: ``ui`` alone), the run's monitor and socket wired; ``during(edge, client, rows)`` runs
    once the ping is on the ledger, while the check waits. Returns the ledger's rows, the checklist's error
    (``None``: it passed) and the seconds it took."""
    import time

    from auto_research import run_access
    from auto_research.hitl.edge import HumanEdge
    from auto_research.hitl.resolve import make_human_channel_check
    from auto_research.hitl.ui import RunSocket
    from auto_research.preflight import Preflight

    monitor = RunMonitor(run_id=run_id, jsonl_path=run_access.ledger_path(run_id), chatter=10)
    control = RunControl(ledger=monitor)
    edge = HumanEdge(inner, monitor=monitor, run_control=control)
    preflight = Preflight()
    preflight.register("human_channel", make_human_channel_check(edge, timeout_s=timeout_s))

    async def go() -> BaseException | None:
        sock = RunSocket(run_id, monitor=monitor, edge=edge)
        await sock.start()
        checklist = asyncio.ensure_future(preflight.run_checklist(monitor=monitor))
        try:
            if during is not None:
                for _ in range(1000):
                    rows = list(read_rows(run_access.ledger_path(run_id)))
                    if any(r["event"] == "channel.message" and r["data"].get("to") == "human" for r in rows):
                        break
                    await asyncio.sleep(0.01)
                transport = httpx.AsyncHTTPTransport(uds=str(run_access.socket_path(run_id)))
                async with httpx.AsyncClient(transport=transport, base_url="http://run") as client:
                    await during(edge, client, rows)
            try:
                await checklist
                return None
            except Exception as exc:  # noqa: BLE001 - the test reads the checklist's outcome
                return exc
        finally:
            await sock.aclose()

    started = time.monotonic()
    error = asyncio.run(go())
    return list(read_rows(run_access.ledger_path(run_id))), error, time.monotonic() - started


def test_on_ui_alone_the_launch_ping_is_not_applicable(runtime):
    """``--human ui`` alone has no remote channel to prove: nothing is put to the edge or the ledger as a
    question, the check passes at once (well inside its window) and its ledger line names it not applicable."""
    rows, error, took = _preflight_ping("ping-ui", None, timeout_s=30)
    assert error is None, error
    assert took < 5, f"the check waited {took:.1f} s"
    assert not [r for r in rows if r["event"] == "channel.message"], "no question was put"
    line = [r for r in rows if r["event"] == "preflight.human_channel"]
    assert len(line) == 1 and line[0]["data"].get("ok") is True, line
    assert "not applicable" in json.dumps(line[0]["data"]), line[0]["data"]


def test_on_a_channel_attended_run_the_launch_ping_is_recorded_and_only_the_channel_answers_it(runtime):
    """With an inner channel the ping goes to the channel as today and is written on the ledger as a question
    (``channel.message`` to ``human`` from ``preflight``, its query id), so the page shows it; an answer from
    the UI for it is refused with a plain reason naming the ping, while the channel's own reply passes the check
    and closes the question on the ledger."""
    from auto_research.hitl.router import open_queries
    from tests.doubles import ScriptedHuman

    released = []

    async def held(query):
        while not released:
            await asyncio.sleep(0.01)
        return "here"

    refused: list = []

    async def during(edge, client, rows):
        asked = [r for r in rows if r["event"] == "channel.message" and r["data"].get("to") == "human"]
        assert len(asked) == 1 and asked[0]["data"].get("from") == "preflight" and asked[0]["data"].get("query_id")
        assert [q.query_id for q in open_queries(rows)] == [asked[0]["data"]["query_id"]], "open on the ledger"
        reply = await client.post("/answer", json={"query_id": asked[0]["data"]["query_id"], "text": "from the page"})
        refused.append(reply)
        released.append(True)

    rows, error, _ = _preflight_ping("ping-tg", ScriptedHuman([held]), timeout_s=20, during=during)
    assert error is None, error
    assert refused and refused[0].status_code == 409 and refused[0].json()["ok"] is False, refused
    assert "ping" in refused[0].json()["text"].lower(), refused[0].json()
    asked = [r for r in rows if r["event"] == "channel.message" and r["data"].get("to") == "human"]
    query_id = asked[0]["data"]["query_id"]
    replies = [r for r in rows if r["event"] == "channel.reply" and r["data"].get("query_id") == query_id]
    assert len(replies) == 1 and replies[0]["data"].get("source") != "ui", replies
    assert open_queries(rows) == [], "closed once the channel answered"


def test_the_launch_ping_counts_toward_no_message_and_raises_nobody(runtime):
    """Review LV6b-P #1: the ping's question and answer on a channel-attended run, as the check writes them,
    count toward no unit's message (``run.metrics``) and no HITL raise (the run summary): ``preflight`` is no
    unit; the two modules' spelling of the asker is the router's."""
    from auto_research import run_access
    from auto_research.hitl.router import PREFLIGHT
    from auto_research.monitor import metrics, summary
    from tests.doubles import ScriptedHuman

    rows, error, _ = _preflight_ping("ping-m", ScriptedHuman(["here"]), timeout_s=20)
    assert error is None and any(r["event"] == "channel.reply" for r in rows), rows
    assert metrics.PREFLIGHT == summary.PREFLIGHT == PREFLIGHT
    assert metrics.ledger_metrics(run_access.ledger_path("ping-m"))["messages"] == {}
    assert summary.summarize_jsonl(run_access.ledger_path("ping-m"))["hitl_raises"] == 0


def test_a_ping_a_killed_launch_left_open_is_closed_once_at_the_next_launch(runtime):
    """Review LV6b-P #2 (main's ruling: one place, the launch's start): a launch killed while its ping waited
    leaves the question open on the ledger (its ``channel.message`` and nothing after); the next launch's
    ``close_killed_pings`` closes it ``channel.reply.unanswered`` once (a second call closes nothing), and the
    check itself writes no such line, so the page holds one live question. Where the launch calls it:
    ``tests/test_ui_e2e.py``'s relaunch on ``ui`` alone."""
    from auto_research import run_access
    from auto_research.hitl.router import PREFLIGHT, open_queries, question_line
    from auto_research.schemas import HumanQuery
    from tests.doubles import ScriptedHuman

    async def killed() -> None:
        monitor = RunMonitor(run_id="ping-k", jsonl_path=run_access.ledger_path("ping-k"), chatter=10)
        stale = HumanQuery(kind="blocked", asked_by=PREFLIGHT, message="Reply to confirm.")
        await monitor.record("channel", "channel.message", level=3, actor=PREFLIGHT, summary="the killed ping",
                             data=question_line(stale))
        return stale.id

    from auto_research.hitl.resolve import close_killed_pings

    stale_id = asyncio.run(killed())
    monitor = RunMonitor(run_id="ping-k", jsonl_path=run_access.ledger_path("ping-k"), chatter=10)
    assert asyncio.run(close_killed_pings(monitor)) == [stale_id]
    assert asyncio.run(close_killed_pings(monitor)) == []
    rows, error, _ = _preflight_ping("ping-k", ScriptedHuman(["here"]), timeout_s=20)
    assert error is None, error
    assert [r["data"]["query_id"] for r in rows if r["event"] == "channel.reply.unanswered"] == [stale_id]
    assert open_queries(rows) == []

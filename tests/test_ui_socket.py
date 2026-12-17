"""Row U (module ui_runtime, step 6b): the run's UI socket (master plan contract A).

HTTP over a Unix socket at ``<ledger_dir>/ui.sock`` (starlette app served by uvicorn in the run's own loop; httpx as
client): ``/steer``, ``/status``, ``/stop`` through production's command dispatch (``hitl.commands``), ``/answer``
handed to the human edge (row H; the answer's own path is ``tests/test_ui_answer.py``). Every reply ``{ok, text}``;
every call on the ledger with ``source: "ui"``. Driven through ``hitl.ui.RunSocket`` with production's
``CommandContext`` and ``RunControl``; the status model is the one thing faked (``status_answer``).
"""

from __future__ import annotations

import asyncio
import os
import signal
import stat

import httpx
import pytest

from auto_research.hitl.commands import CommandContext
from auto_research.monitor import RunMonitor
from auto_research.monitor.events import read_rows
from auto_research.run_control import RunControl


@pytest.fixture
def runtime(tmp_path_factory, monkeypatch):
    """A short runtime dir: a Unix socket's path is at most 107 bytes."""
    import tempfile

    root = tempfile.mkdtemp(prefix="aru", dir="/tmp")
    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", root)
    yield root
    import shutil

    shutil.rmtree(root, ignore_errors=True)


def _monitor(run_id: str) -> RunMonitor:
    from auto_research import run_access

    return RunMonitor(run_id=run_id, jsonl_path=run_access.ledger_path(run_id), chatter=10)


def _client(run_id: str) -> httpx.AsyncClient:
    from auto_research import run_access

    return httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=str(run_access.socket_path(run_id))),
                             base_url="http://run", timeout=30)


def _context(run_id: str, monitor: RunMonitor, control: RunControl, answers: list[str]) -> CommandContext:
    async def status_answer(question: str) -> str:  # the status monitor's model, the one thing faked
        answers.append(question)
        return f"all calm ({question})"

    return CommandContext(run_control=control, roster=lambda: [("analyst", "analyst_a", "m", "works"),
                                                               ("reviewer", "reviewer", "m", "reviews")],
                          monitor_jsonl_path=monitor.jsonl_path, status_answer=status_answer, monitor=monitor,
                          run_id=run_id, stopped_by=lambda key: None)


def _lines(monitor: RunMonitor, event: str) -> list[dict]:
    return [row["data"] for row in read_rows(monitor.jsonl_path) if row.get("event") == event]


def test_the_socket_opens_owner_only_at_the_ledger_and_is_gone_after_close(runtime):
    from auto_research import run_access
    from auto_research.hitl.ui import RunSocket

    async def go() -> None:
        before = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
        sock = RunSocket("r1", monitor=_monitor("r1"))
        await sock.start()
        try:
            path = run_access.socket_path("r1")
            assert path.exists() and stat.S_IMODE(os.stat(path).st_mode) == 0o600
            # Serving installs no signal handler: the run's own (Ctrl-C, SIGTERM → the stop) stay.
            assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before
        finally:
            await sock.aclose()
        assert not run_access.socket_path("r1").exists()

    asyncio.run(go())


def test_a_stale_socket_file_is_replaced(runtime):
    from auto_research import run_access
    from auto_research.hitl.ui import RunSocket

    path = run_access.socket_path("r2")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("left by a dead run")

    async def go() -> None:
        sock = RunSocket("r2", monitor=_monitor("r2"))
        await sock.start()
        try:
            async with _client("r2") as client:
                reply = await client.post("/stop", json={})
            assert reply.status_code == 409  # answered by the socket: it serves
        finally:
            await sock.aclose()

    asyncio.run(go())


def test_commands_wait_for_the_run_s_wiring(runtime):
    from auto_research.hitl.ui import RunSocket

    async def go() -> None:
        monitor = _monitor("r3")
        sock = RunSocket("r3", monitor=monitor)
        await sock.start()
        try:
            async with _client("r3") as client:
                for path, body in (("/steer", {"to": "analyst_a", "text": "x"}), ("/status", {"question": ""}),
                                   ("/stop", {})):
                    reply = await client.post(path, json=body)
                    assert reply.status_code == 409 and reply.json()["ok"] is False
                    assert "starting" in reply.json()["text"]
        finally:
            await sock.aclose()

    asyncio.run(go())


def test_steer_by_instance_status_and_stop_go_through_production_s_dispatch(runtime):
    from auto_research.hitl.ui import RunSocket

    async def go() -> None:
        monitor = _monitor("r4")
        control = RunControl(ledger=monitor)
        asked: list[str] = []
        sock = RunSocket("r4", monitor=monitor)
        await sock.start()
        sock.attach_commands(_context("r4", monitor, control, asked))
        run_task = asyncio.create_task(asyncio.sleep(60))
        control.register_run_task(run_task)
        try:
            async with _client("r4") as client:
                steered = await client.post("/steer", json={"to": "analyst_a", "text": "look at the residuals"})
                assert steered.status_code == 200 and steered.json()["ok"] is True
                assert [e.text for e in control.peek_inbox("analyst_a")] == ["look at the residuals"]
                unknown = await client.post("/steer", json={"to": "nobody", "text": "x"})
                assert unknown.status_code == 409 and "nobody" in unknown.json()["text"]
                status = await client.post("/status", json={"question": "how far?"})
                assert status.json() == {"ok": True, "text": status.json()["text"]}
                assert "all calm (how far?)" in status.json()["text"] and asked == ["how far?"]
                stopped = await client.post("/stop", json={})
                assert stopped.status_code == 200 and stopped.json()["ok"] is True
            assert control.stop_requested
        finally:
            run_task.cancel()
            await sock.aclose()
        commands = _lines(monitor, "hitl.command")
        assert [c["command"] for c in commands] == ["steer", "steer", "status", "stop"]
        assert {c["source"] for c in commands} == {"ui"}
        steer = commands[0]
        assert steer["to"] == "analyst_a"

    asyncio.run(go())


def test_a_stopped_unit_is_refused_by_name(runtime):
    from auto_research.hitl.ui import RunSocket

    async def go() -> None:
        monitor = _monitor("r5")
        control = RunControl(ledger=monitor)
        sock = RunSocket("r5", monitor=monitor)
        await sock.start()
        context = _context("r5", monitor, control, [])
        context.stopped_by = lambda key: "reviewer" if key == "analyst_a" else None
        sock.attach_commands(context)
        try:
            async with _client("r5") as client:
                reply = await client.post("/steer", json={"to": "analyst_a", "text": "x"})
            assert reply.status_code == 409 and "stopped by reviewer" in reply.json()["text"]
            assert control.peek_inbox("analyst_a") == []
        finally:
            await sock.aclose()

    asyncio.run(go())


def test_an_answer_on_an_unattended_run_is_refused(runtime):
    from auto_research.hitl.ui import RunSocket

    async def go() -> None:
        monitor = _monitor("r6")
        sock = RunSocket("r6", monitor=monitor)  # no human edge: nobody attends
        await sock.start()
        try:
            async with _client("r6") as client:
                reply = await client.post("/answer", json={"query_id": "q1", "text": "yes"})
            assert reply.status_code == 409 and "unattended" in reply.json()["text"]
        finally:
            await sock.aclose()
        assert _lines(monitor, "hitl.answer") == [{"query_id": "q1", "accepted": False, "source": "ui",
                                                   "reason": reply.json()["text"]}]

    asyncio.run(go())


def test_a_malformed_call_is_answered_not_crashed(runtime):
    from auto_research.hitl.ui import RunSocket

    async def go() -> None:
        sock = RunSocket("r7", monitor=_monitor("r7"))
        await sock.start()
        try:
            async with _client("r7") as client:
                reply = await client.post("/steer", content=b"not json")
                assert reply.status_code == 422 and reply.json()["ok"] is False
                assert (await client.post("/nothing", json={})).status_code == 404
        finally:
            await sock.aclose()

    asyncio.run(go())


def test_a_socket_deeper_than_the_kernel_s_address_limit_serves(tmp_path, monkeypatch):
    """Row L: the socket is bound through its folder's descriptor, so a record folder whose ``ui.sock`` path
    is over 107 bytes (a Unix socket address's limit) still serves; a client reaches it the same way."""
    import os

    from auto_research import run_access
    from auto_research.hitl.ui import RunSocket

    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / ("x" * 90)))
    path = run_access.socket_path("r8")
    assert len(os.fsencode(path)) > 107

    async def go() -> httpx.Response:
        sock = RunSocket("r8", monitor=None)
        await sock.start()
        folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            transport = httpx.AsyncHTTPTransport(uds=f"/proc/self/fd/{folder}/{path.name}")
            async with httpx.AsyncClient(transport=transport, base_url="http://run", timeout=30) as client:
                return await client.post("/status", json={"question": "?"})
        finally:
            os.close(folder)
            await sock.aclose()

    reply = asyncio.run(go())
    assert reply.status_code == 409 and "not wired" in reply.json()["text"]
    assert not path.exists()


def test_the_steer_command_and_the_socket_share_one_steer_path(monkeypatch):
    """``/steer <id> <text>`` from a connector and the socket's steer by name are one function (review U-5:
    both driven, each seen calling ``steer_unit``)."""
    from auto_research.hitl import commands

    control = RunControl()
    context = CommandContext(run_control=control, roster=lambda: [("analyst", "analyst_a", "m", "")])
    reply, accepted = commands.steer_unit(context, "analyst_a", "hi")
    assert accepted and [e.text for e in control.peek_inbox("analyst_a")] == ["hi"]
    reply, accepted = commands.steer_unit(context, "ghost", "hi")
    assert not accepted and "ghost" in reply

    seen: list[tuple[str, str]] = []
    real = commands.steer_unit

    def spy(ctx, key, text):
        seen.append((key, text))
        return real(ctx, key, text)

    monkeypatch.setattr(commands, "steer_unit", spy)
    asyncio.run(commands.dispatch_command("/steer 1 from a phone", context, source="telegram"))
    asyncio.run(commands.steer_command(context, "analyst_a", "from the UI", source="ui"))
    assert seen == [("analyst_a", "from a phone"), ("analyst_a", "from the UI")]


def test_a_close_cuts_a_call_still_running_within_its_bound(runtime, monkeypatch):
    """Review U-1: past ``ui_socket_close_timeout_s`` the close cuts a call in flight (a slow /status) and
    returns; the cut call writes nothing after the close."""
    from auto_research import env
    from auto_research.hitl.ui import RunSocket

    waits = env.runtime_timeouts()._replace(ui_socket_close_s=0.3)
    monkeypatch.setattr(env, "runtime_timeouts", lambda: waits)

    async def go() -> float:
        monitor = _monitor("r9")
        control = RunControl(ledger=monitor)
        context = _context("r9", monitor, control, [])

        async def slow(question: str) -> str:
            await asyncio.sleep(30)
            return "late"

        context.status_answer = slow
        sock = RunSocket("r9", monitor=monitor)
        await sock.start()
        sock.attach_commands(context)
        client = _client("r9")
        call = asyncio.create_task(client.post("/status", json={"question": "?"}))
        for _ in range(200):
            if _lines(monitor, "hitl.command"):
                break
            await asyncio.sleep(0.01)
        started = asyncio.get_running_loop().time()
        await sock.aclose()
        elapsed = asyncio.get_running_loop().time() - started
        await asyncio.sleep(0.2)
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)
        await client.aclose()
        assert _lines(monitor, "hitl.command.reply") == []
        return elapsed

    assert asyncio.run(go()) < 3


def test_a_close_removes_only_the_socket_it_bound(runtime):
    """Review U-2: a socket object that never served (a refused second launch's) leaves the live run's file."""
    from auto_research import run_access
    from auto_research.hitl.ui import RunSocket

    async def go() -> None:
        live = RunSocket("r10", monitor=_monitor("r10"))
        await live.start()
        try:
            await RunSocket("r10", monitor=None).aclose()
            assert run_access.socket_path("r10").exists()
        finally:
            await live.aclose()
        assert not run_access.socket_path("r10").exists()

    asyncio.run(go())


def test_an_edge_that_raises_is_answered_and_recorded(runtime):
    """Review U-3: a fault in the edge's answer still replies ``{ok, text}`` and leaves its ``hitl.answer`` line."""
    from auto_research.hitl.ui import RunSocket

    class Broken:
        def answer(self, query_id, text, *, source):
            raise RuntimeError("edge fault")

    async def go():
        monitor = _monitor("r11")
        sock = RunSocket("r11", monitor=monitor, edge=Broken())
        await sock.start()
        try:
            async with _client("r11") as client:
                reply = await client.post("/answer", json={"query_id": "q1", "text": "yes"})
        finally:
            await sock.aclose()
        return monitor, reply

    monitor, reply = asyncio.run(go())
    assert reply.status_code == 500 and reply.json()["ok"] is False and "edge fault" in reply.json()["text"]
    assert [(a["query_id"], a["accepted"]) for a in _lines(monitor, "hitl.answer")] == [("q1", False)]


@pytest.mark.parametrize("fails", [False, True], ids=["posted", "failed"])
def test_an_announcement_from_the_ui_is_echoed_to_the_run_s_channel(runtime, fails):
    """The dock box's announcement, accepted, is echoed to the run's channel (production's edge over the Telegram
    connector, its network faked), a refused one is not; an echo that fails is recorded ``hitl.echo_error`` and the
    announcement stands."""
    from auto_research.hitl.edge import HumanEdge
    from auto_research.hitl.telegram import TelegramHandler
    from auto_research.hitl.ui import RunSocket
    from tests.doubles import FakeTelegramApp

    app = FakeTelegramApp()
    if fails:
        async def refused(**kwargs):
            raise RuntimeError("telegram is down")

        app.bot.send_message = refused

    async def go():
        monitor = _monitor("r12")
        control = RunControl(ledger=monitor)
        sock = RunSocket("r12", monitor=monitor, edge=HumanEdge(TelegramHandler(app=app, chat_id="555")))
        await sock.start()
        try:
            sock.attach_commands(_context("r12", monitor, control, []))
            async with _client("r12") as client:
                refused = await client.post("/announce", json={"text": " "})  # echoed nothing
                reply = await client.post("/announce", json={"text": "Wrap up by noon."})
            for _ in range(300):
                if app.bot.sent or _lines(monitor, "hitl.echo_error"):
                    break
                await asyncio.sleep(0.01)
        finally:
            await sock.aclose()
        return monitor, control, reply, refused

    monitor, control, reply, refused = asyncio.run(go())
    assert refused.status_code == 409 and reply.status_code == 200 and reply.json()["ok"], reply.text
    assert [e.kind for e in control.peek_inbox("reviewer")] == ["announcement"]
    if fails:
        (error,) = _lines(monitor, "hitl.echo_error")
        assert app.bot.sent == [] and "telegram is down" in error["error"]
    else:
        assert [m["text"] for m in app.bot.sent] == ["Announced to the team from the UI: Wrap up by noon."]
        assert _lines(monitor, "hitl.echo_error") == []

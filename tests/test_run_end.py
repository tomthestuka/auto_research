"""Row L (module ui_runtime, step 6b): ``run_research``'s end marker and the run's UI socket on the run path.

Runs the real ``run_research`` on the hermetic wiring the stop tests use (``tests.test_react_ceiling``,
``tests.test_connector_close``): no model is called; the reviewer is a stand-in. Asserted from the run's own
ledger: exactly one ``run.end``, its last line, after ``run.summary`` and ``run.metrics``; ``run.finish``
carrying the final state; a launch refused before ``run.start`` ending ``refused``; the socket serving
while the run is in flight, its commands attached by ``wire_seats(commands_to=)`` (review U-4), and closed
before ``run.end``. Also: a coding agent's question to the human is listed by ``run_access.open_questions``
until its reply line names it (main's F3 tail).
"""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path

import httpx
import pytest

from auto_research.monitor.events import RUN_END, read_rows
from tests.doubles import ClosingConnector
from tests.test_connector_close import _launch, _run
from tests.test_react_ceiling import _hermetic_run


def _events(ledger: Path) -> list[str]:
    return [row["event"] for row in read_rows(ledger)]


def test_a_finished_run_ends_its_ledger_with_one_run_end_after_its_summary(tmp_path, monkeypatch):
    _hermetic_run(tmp_path, monkeypatch)
    run = _run(tmp_path, ClosingConnector(), monkeypatch)
    rows = list(read_rows(tmp_path / "monitor.jsonl"))
    events = [row["event"] for row in rows]
    assert events.count(RUN_END) == 1 and events[-1] == RUN_END
    assert rows[-1]["data"] == {"status": "finished"}
    assert events.index("run.finish") < events.index("run.summary") < events.index("run.metrics") < len(events) - 1
    (finish,) = [row["data"] for row in rows if row["event"] == "run.finish"]
    assert finish["final_state"]["verdict"]["title"] == "T" == run.verdict.title
    assert {"report_jsonl", "report_latex", "report_pdf", "report_html"} <= set(finish)


def test_a_launch_refused_before_run_start_ends_refused_naming_why(tmp_path, monkeypatch):
    _hermetic_run(tmp_path, monkeypatch)

    async def _refused(*, human_handler=None, monitor=None):
        raise RuntimeError("the preflight refused the launch")

    monkeypatch.setattr("auto_research.graph.runtime.run_preflight", _refused)
    with pytest.raises(RuntimeError, match="refused the launch"):
        _run(tmp_path, ClosingConnector(), monkeypatch)
    rows = list(read_rows(tmp_path / "monitor.jsonl"))
    assert "run.start" not in [row["event"] for row in rows]
    assert rows[-1]["event"] == RUN_END and rows[-1]["data"]["status"] == "refused"
    assert "refused the launch" in rows[-1]["data"]["error"]


def test_a_run_that_fails_after_its_start_ends_failed(tmp_path, monkeypatch):
    _hermetic_run(tmp_path, monkeypatch)

    class Failing:
        async def route_turn(self, request, **_):
            raise RuntimeError("the reviewer broke")

    with pytest.raises(RuntimeError, match="the reviewer broke"):
        _launch(monkeypatch, tmp_path, ClosingConnector(), Failing())
    rows = list(read_rows(tmp_path / "monitor.jsonl"))
    events = [row["event"] for row in rows]
    assert events.count(RUN_END) == 1 and events[-1] == RUN_END
    assert rows[-1]["data"]["status"] == "failed" and "the reviewer broke" in rows[-1]["data"]["error"]
    assert events.index("run.error") < events.index("run.metrics") < len(events) - 1


def _post(path: Path, route: str, body: dict) -> httpx.Response:
    """One call to the run's socket, reached through its folder's descriptor (its path may be deep)."""
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        transport = httpx.HTTPTransport(uds=f"/proc/self/fd/{folder}/{path.name}")
        with httpx.Client(transport=transport, base_url="http://run", timeout=30) as client:
            return client.post(route, json=body)
    finally:
        os.close(folder)


def test_the_socket_serves_while_the_run_is_in_flight_and_closes_before_run_end(tmp_path, monkeypatch):
    """A ``/stop`` posted to the run's socket while the root's turn runs is the production command (accepted:
    ``wire_seats(commands_to=)`` attached the run's commands): the run stops, its ledger ends ``stopped``,
    and the socket file is gone, closed before ``run.end``."""
    from auto_research import run_access
    from auto_research.run_control import UserInterruptionError

    from auto_research.hitl.ui import RunSocket

    _hermetic_run(tmp_path, monkeypatch)
    seen: dict = {}
    close = RunSocket.aclose

    async def aclose(self):  # the ledger's last line when the socket closes: run.end comes after
        seen["at_close"] = _events(tmp_path / "monitor.jsonl")[-1]
        await close(self)

    monkeypatch.setattr(RunSocket, "aclose", aclose)

    class Stopping:
        async def route_turn(self, request, **_):
            ledger = tmp_path / "monitor.jsonl"
            run_id = next(row for row in read_rows(ledger) if row["event"] == "run.start")["data"]["run_id"]
            path = seen["path"] = run_access.socket_path(run_id)
            # Posted from a thread of its own: the stop cancels this turn before the reply reaches it.
            seen["thread"] = threading.Thread(target=lambda: seen.update(stop=_post(path, "/stop", {})))
            seen["thread"].start()
            await asyncio.sleep(30)  # the stop cancels this turn
            raise AssertionError("the stop never landed")

    with pytest.raises(UserInterruptionError):
        _launch(monkeypatch, tmp_path, ClosingConnector(), Stopping())
    seen["thread"].join(30)
    assert seen["stop"].status_code == 200 and seen["stop"].json()["ok"], seen["stop"].text
    rows = list(read_rows(tmp_path / "monitor.jsonl"))
    events = [row["event"] for row in rows]
    assert events.count(RUN_END) == 1 and events[-1] == RUN_END and rows[-1]["data"]["status"] == "stopped"
    (stop,) = [row["data"] for row in rows if row["event"] == "hitl.command"]
    assert (stop["command"], stop["source"]) == ("stop", "ui")
    assert events.index("hitl.command") < events.index("run.interrupted") < len(events) - 1
    assert not seen["path"].exists() and seen["at_close"] != RUN_END


def test_a_coders_question_is_open_until_its_reply_names_it(monkeypatch):
    """Main's F3 tail: the coder's ``coder.ask_human`` records its query's id, so the UI can answer it; it
    is listed as an open question asked by ``coder`` until a ``channel.reply*`` line names the id (or the
    unattended run's ``coder.ask_human.unattended``)."""
    from types import SimpleNamespace

    from auto_research import run_access
    from auto_research.hitl.router import SeatRouter
    from auto_research.monitor import RunMonitor
    from auto_research.run_control import RunControl
    from auto_research.sandbox.merge_flow import _make_ask_human_handler

    monitor = RunMonitor(run_id="rq", jsonl_path=run_access.ledger_path("rq"), chatter=10)
    answer = asyncio.Event()

    class Human:
        async def __call__(self, query):
            from auto_research.schemas import HumanResponse

            await answer.wait()
            return HumanResponse(query_id=query.id, answer="use the 2-8 keV band")

    async def go() -> list:
        control = RunControl(ledger=monitor)
        lead = SimpleNamespace(channel=SeatRouter(control, Human(), monitor=monitor))
        ask = _make_ask_human_handler(Human(), lead=lead, monitor=monitor)
        await ask("which band?")
        await asyncio.sleep(0.05)
        asked = run_access.open_questions("rq")
        answer.set()
        for _ in range(100):
            await asyncio.sleep(0.02)
            if not run_access.open_questions("rq")[0].open:
                break
        return asked

    asked = asyncio.run(go())
    ((question,), (closed,)) = asked, run_access.open_questions("rq")
    assert (question.kind, question.asked_by, question.open) == ("question", "coder", True)
    assert "which band?" in str(question.text)
    assert closed.query_id == question.query_id and not closed.open
    rows = list(read_rows(run_access.ledger_path("rq")))
    (asked_line,) = [row for row in rows if row["event"] == "coder.ask_human"]
    (answered,) = [row for row in rows if row["event"] == "coder.ask_human.answer"]
    assert asked_line["data"]["query_id"] == answered["data"]["query_id"] == question.query_id


def test_a_coders_question_closes_with_the_process_that_asked_it(monkeypatch):
    """Review L-3: a coding agent's question asked before a ``run.end`` (its process stopped, ended or died
    into a resume, which never asks it again) is no longer open."""
    from auto_research import run_access
    from auto_research.monitor import RunMonitor

    monitor = RunMonitor(run_id="rc", jsonl_path=run_access.ledger_path("rc"), chatter=10)
    monitor.record_now("run", "coder.ask_human", level=3, summary="asked",
                       data={"kind": "blocked", "message": "which band?", "query_id": "q1"})
    assert run_access.open_questions("rc")[0].open
    monitor.record_now("run", RUN_END, level=1, summary="ended", data={"status": "stopped"})
    assert not run_access.open_questions("rc")[0].open


def test_a_cancel_landing_in_the_sockets_close_still_writes_run_end_then_is_raised(tmp_path):
    """Review L-9: ``_end_ledger`` writes ``run.end`` even when a cancel lands in the socket's close, and
    re-raises the cancel after it."""
    from auto_research.graph.runtime import _end_ledger, _RunEnd
    from auto_research.monitor import RunMonitor

    class Socket:
        async def aclose(self):
            raise asyncio.CancelledError

    monitor = RunMonitor(run_id="rx", jsonl_path=tmp_path / "monitor.jsonl", chatter=10)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_end_ledger(_RunEnd(monitor=monitor, socket=Socket()), "rx", None, "stopped", "human /stop"))
    rows = list(read_rows(tmp_path / "monitor.jsonl"))
    assert rows[-1]["event"] == RUN_END and rows[-1]["data"] == {"status": "stopped", "error": "human /stop"}


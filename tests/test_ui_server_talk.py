"""Talking to a run from the browser (step 6b, row S3; contract C's talk routes over contract A;
``tmp_plan_module_ui_server.md``): ``POST /api/runs/{run_id}/answer|steer|announce|status|stop`` reach the run's UI
socket through ``run_access.connect`` (httpx over the Unix socket, by its record folder's descriptor), and the run's reply passes through as it
came (``{ok, text}``, 200 / 409 / 422). The run side is production's own (main's ruling 10, never a stand-in):
``hitl.ui.RunSocket`` serving the run's human edge (``hitl.edge.HumanEdge``) and question router
(``hitl.router.SeatRouter``) on a loop of its own (``tests/ui_server_runs.socket_run``), as
``tests/test_ui_answer.py`` wires them."""

from __future__ import annotations

import pytest

from tests.test_ui_server_security import BASE, _client, _signed_in
from tests.ui_server_runs import socket_run


ORIGIN = {"origin": BASE}
RID = "talk"


def _app():
    return _signed_in(_client())


@pytest.fixture
def short_runtime(monkeypatch):
    """A runtime dir short enough for a Unix socket's path (107 bytes; pytest's ``tmp_path`` can be longer)."""
    import shutil
    import tempfile

    from auto_research.env import RUNTIME_DIR_ENV

    root = tempfile.mkdtemp(prefix="arui", dir="/tmp")
    monkeypatch.setenv(RUNTIME_DIR_ENV, root)
    yield root
    shutil.rmtree(root, ignore_errors=True)


def test_an_answer_reaches_the_asker_once_and_a_second_is_refused(short_runtime):
    from auto_research import run_access
    from auto_research.monitor.events import read_rows
    from auto_research.schemas import HumanQuery

    with socket_run(RID) as run:
        query = run.ask(HumanQuery(kind="clarify_science", message="which band?", asked_by="analyst_a"))
        app = _app()
        first = app.post(f"/api/runs/{RID}/answer", headers=ORIGIN, json={"query_id": query.id, "text": "2-8 keV"})
        second = app.post(f"/api/runs/{RID}/answer", headers=ORIGIN, json={"query_id": query.id, "text": "again"})
        assert first.status_code == 200 and first.json() == {"ok": True, "text": "the answer was delivered"}
        assert second.status_code == 409 and second.json()["ok"] is False and "not open" in second.json()["text"]
        assert run.delivered(within=5.0) == ["2-8 keV"]
    rows = list(read_rows(run_access.ledger_path(RID)))
    assert [r["data"]["source"] for r in rows if r["event"] == "channel.reply"] == ["ui"]


@pytest.mark.parametrize("call,body", [("steer", {"to": "analyst_a", "text": "use 2-8 keV"}),
                                       ("announce", {"text": "use 2-8 keV"}), ("status", {"question": ""}), ("status", {}), ("stop", {})])
def test_a_command_the_run_refuses_passes_its_reply_through(short_runtime, call, body):
    """Before the run wires its commands the socket refuses every command (409 ``{ok, text}``): the browser
    reads the run's own words. ``/status`` takes an empty question (a plain status)."""
    with socket_run(RID):
        answer = _app().post(f"/api/runs/{RID}/{call}", headers=ORIGIN, json=body)
    assert answer.status_code == 409 and answer.json() == {
        "ok": False, "text": "the run is starting: its commands are not wired yet"}


def test_a_run_with_no_socket_is_not_running_and_an_absent_run_is_404(short_runtime):
    from auto_research import run_access
    from tests.ui_server_runs import book_calls

    book_calls(run_access.ledger_path(RID), (), opened=(("reviewer", {"definition": "reviewer"}),))
    app = _app()
    for call in ("answer", "steer", "announce", "status", "stop"):
        body = {"answer": {"query_id": "q", "text": "t"}, "steer": {"to": "reviewer", "text": "t"},
                "announce": {"text": "t"}}.get(call, {})
        answer = app.post(f"/api/runs/{RID}/{call}", headers=ORIGIN, json=body)
        assert answer.status_code == 409 and answer.json()["ok"] is False and "not running" in answer.json()["text"]
        assert app.post(f"/api/runs/nobody/{call}", headers=ORIGIN, json=body).status_code == 404


def test_a_malformed_call_is_refused_here_as_problems(short_runtime):
    """Our own 422 (``Problems``, a pointer per field), not the socket's (``{ok, text}``)."""
    with socket_run(RID):
        answer = _app().post(f"/api/runs/{RID}/steer", headers=ORIGIN, json={"text": "no unit named"})
    assert answer.status_code == 422 and [p["path"] for p in answer.json()["problems"]] == ["/to"]


def test_each_command_reaches_its_own_command_in_the_run(short_runtime):
    """Guard (S3 review F1: a route calling another command passed every test): with the run's commands
    wired, a steer reaches ``/steer`` (refused: no such unit), an announcement reaches ``/announce`` (refused:
    the empty roster has no agent to read it; module announce) and a stop reaches ``/stop`` (the run's stop
    requested); the ledger names each command and its source."""
    from auto_research import run_access
    from auto_research.monitor.events import read_rows

    with socket_run(RID, commands=True) as run:
        app = _app()
        steer = app.post(f"/api/runs/{RID}/steer", headers=ORIGIN, json={"to": "nobody", "text": "use 2-8 keV"})
        assert steer.status_code == 409 and steer.json()["ok"] is False and "nobody" in steer.json()["text"]
        told = app.post(f"/api/runs/{RID}/announce", headers=ORIGIN, json={"text": "use 2-8 keV"})
        assert told.status_code == 409 and told.json()["ok"] is False and "nothing runs" in told.json()["text"]
        assert not run.control.stop_requested
        stop = app.post(f"/api/runs/{RID}/stop", headers=ORIGIN, json={})
        assert stop.status_code == 200 and stop.json()["ok"] is True and run.control.stop_requested
    rows = list(read_rows(run_access.ledger_path(RID)))
    sent = [(r["data"]["command"], r["data"].get("source")) for r in rows if r["event"] == "hitl.command"]
    assert sent == [("steer", "ui"), ("announce", "ui"), ("stop", "ui")]


def _live_run(tmp_path, monkeypatch, then):
    """A scripted ``run_research`` (``tests/test_spawn.py``'s scaffold) in a thread of its own, whose root
    holds its first model call until the test has talked to it through the UI server (``then(app)``, the
    run's own socket behind it); returns ``(what the root read next, the run's error or None, the reply)``."""
    import asyncio
    import threading
    import time

    from tests.invariants.drivers import CLAIM, report_content
    from tests.test_spawn import _launch, _research_run
    from tests.ui_server_runs import RUN_ID, _ledger_options

    reviewer_net, _child, _product, run_id = _research_run(tmp_path, monkeypatch)
    ready, talked = threading.Event(), threading.Event()
    seen: list[str] = []

    async def hold(sent):
        ready.set()
        while not talked.is_set():
            await asyncio.sleep(0.05)
        return ("write_report", {"content": report_content("reviewer", claim=CLAIM)})

    reviewer_net.load([hold, lambda sent: seen.append(sent.user_text()) or ("turn_end", {"summary": "filed"})])
    outcome: dict = {}

    def run() -> None:
        try:
            asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, **_ledger_options()), timeout=300))
        except BaseException as exc:  # noqa: BLE001 - the test reads how the run ended
            outcome["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(120), "the root is in its first model call"
    deadline = time.monotonic() + 20
    from auto_research import run_access

    while not run_access.socket_path(RUN_ID).exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    reply = then(_app())
    talked.set()
    thread.join(120)
    return seen, outcome.get("error"), reply


@pytest.mark.slow
def test_a_steer_from_the_browser_reaches_the_runs_root(tmp_path, monkeypatch):
    from auto_research import run_access
    from auto_research.monitor.events import read_rows
    from tests.ui_server_runs import RUN_ID

    seen, error, reply = _live_run(tmp_path, monkeypatch, lambda app: app.post(
        f"/api/runs/{RUN_ID}/steer", headers=ORIGIN, json={"to": "reviewer", "text": "Use the 2-8 keV band."}))
    assert reply.status_code == 200 and reply.json()["ok"] is True, reply.text
    assert error is None and seen and "Use the 2-8 keV band." in seen[0]
    rows = list(read_rows(run_access.ledger_path(RUN_ID)))
    assert [(r["data"]["command"], r["data"]["source"]) for r in rows if r["event"] == "hitl.command"] == [
        ("steer", "ui")]


@pytest.mark.slow
def test_a_stop_from_the_browser_stops_the_run(tmp_path, monkeypatch):
    from auto_research import run_access
    from auto_research.run_control import UserInterruptionError
    from tests.ui_server_runs import RUN_ID

    _seen, error, reply = _live_run(tmp_path, monkeypatch, lambda app: app.post(
        f"/api/runs/{RUN_ID}/stop", headers=ORIGIN, json={}))
    assert reply.status_code == 200 and reply.json()["ok"] is True, reply.text
    assert isinstance(error, UserInterruptionError)
    assert run_access.run_summary(RUN_ID).state == "stopped"


@pytest.fixture
def deep_runtime(monkeypatch, tmp_path):
    """A runtime dir deep enough that its socket's path passes 107 bytes, a Unix socket address's limit:
    the run binds it through its folder (``hitl.ui.RunSocket``) and a client connects so too
    (``run_access.connect``)."""
    from auto_research import run_access
    from auto_research.env import RUNTIME_DIR_ENV

    root = tmp_path / ("deep_" * 20)
    monkeypatch.setenv(RUNTIME_DIR_ENV, str(root))
    assert len(str(run_access.socket_path(RID))) > 107, "premise"
    return root


def test_an_answer_reaches_a_run_whose_socket_path_is_past_the_address_limit(deep_runtime):
    from auto_research.schemas import HumanQuery

    with socket_run(RID) as run:
        query = run.ask(HumanQuery(kind="clarify_science", message="which band?", asked_by="analyst_a"))
        answer = _app().post(f"/api/runs/{RID}/answer", headers=ORIGIN, json={"query_id": query.id, "text": "2-8 keV"})
        assert answer.status_code == 200 and answer.json()["ok"] is True, answer.text
        assert run.delivered(within=5.0) == ["2-8 keV"]

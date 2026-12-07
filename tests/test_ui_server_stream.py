"""A run's event stream (step 6b, row S2; contract C ``GET /api/runs/{id}/events``;
``tmp_plan_module_ui_server.md``): server-sent events whose ``id`` is the ledger sequence. A fresh
connection gets the run's view folded so far (``RunView.snapshot``), then one update per change as rows
reach the ledger, read by byte cursor (``run_access.rows_from``) when the ledger folder changes
(``watchfiles``); ``Last-Event-ID`` resumes after that row with no snapshot; a closed connection ends its
follower. Slow: a real uvicorn server (``tests/ui_server_runs.served``), the ledger written meanwhile by
production's monitor and cost meter, as a run's process writes it."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from tests.test_ui_server_security import TOKEN
from tests.ui_server_runs import book_calls, priced_ledger, served

pytestmark = [pytest.mark.slow, pytest.mark.xfail(strict=True, reason="row S2: ui/server/stream.py not built")]

RID = "stream-run"
#: How soon a row written to the ledger reaches a connected browser, at most (s).
REACH_S = 3.0


def _ledger(tmp_path, monkeypatch) -> Path:
    from auto_research import run_access
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    return run_access.ledger_path(RID)


def _app(port: int):
    from ui.server import create_app

    return create_app(token=TOKEN, port=port, dist=Path("/nonexistent/ui-web-dist"))


class _Events:
    """The events one connection received, read in a thread: ``(event, id, data)`` each."""

    def __init__(self, base: str, *, last: int | None = None) -> None:
        import httpx

        self.client = httpx.Client(base_url=base, timeout=httpx.Timeout(10, read=None))
        assert self.client.get(f"/auth?token={TOKEN}").status_code == 303
        headers = {} if last is None else {"last-event-id": str(last)}
        self.response = self.client.send(self.client.build_request("GET", f"/api/runs/{RID}/events",
                                                                   headers=headers), stream=True)
        self.got: list[tuple[str, int, dict]] = []
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self) -> None:
        event, ident = None, None
        try:
            for line in self.response.iter_lines():
                if line.startswith("event:"):
                    event = line.split(":", 1)[1].strip()
                elif line.startswith("id:"):
                    ident = int(line.split(":", 1)[1].strip())
                elif line.startswith("data:") and event is not None:
                    self.got.append((event, ident, json.loads(line.split(":", 1)[1])))
                    event = None
        except Exception:  # noqa: BLE001 - the connection closed under the reader
            pass

    def wait_for(self, check, within: float) -> float:
        start = time.monotonic()
        while time.monotonic() - start < within:
            if check(self.got):
                return time.monotonic() - start
            time.sleep(0.05)
        raise AssertionError(f"not within {within}s: {self.got[-5:]}")

    def close(self) -> None:
        """Close the connection as a browser does: the socket shut, so the server sees the disconnect (the
        reader thread blocked in ``recv`` keeps ``response.close`` from sending anything)."""
        import socket

        stream = self.response.extensions["network_stream"]
        stream.get_extra_info("socket").shutdown(socket.SHUT_RDWR)
        self.thread.join(5)
        self.response.close()
        self.client.close()


def test_a_fresh_connection_gets_the_view_then_each_new_row(tmp_path, monkeypatch):
    path = _ledger(tmp_path, monkeypatch)
    rows = priced_ledger(path)
    with served(_app) as base:
        events = _Events(base)
        try:
            events.wait_for(lambda got: {"run", "unit"} <= {e for e, _, _ in got}, REACH_S)
            units = {d["instance"]: d for e, _, d in events.got if e == "unit"}
            assert set(units) == {"reviewer", "worker", "overseer"}
            assert all(i <= rows[-1]["sequence"] for _, i, _ in events.got)
            before = len(events.got)
            written = book_calls(path, (("worker", 2000),))[-1]
            took = events.wait_for(lambda got: any(e == "unit" and d["instance"] == "worker" and i == written["sequence"]
                                                    for e, i, d in got[before:]), REACH_S)
            assert took < REACH_S
            new = [(e, i) for e, i, _ in events.got[before:]]
            assert all(i > rows[-1]["sequence"] for _, i in new), "only the new row's updates follow"
        finally:
            events.close()


def test_last_event_id_resumes_after_that_row_with_no_view(tmp_path, monkeypatch):
    path = _ledger(tmp_path, monkeypatch)
    rows = priced_ledger(path)
    cut = rows[3]["sequence"]  # after the three instances opened and the reviewer's call
    with served(_app) as base:
        events = _Events(base, last=cut)
        try:
            events.wait_for(lambda got: any(e == "unit" and d["instance"] == "worker" for e, _, d in got), REACH_S)
            time.sleep(0.5)
            assert all(i > cut for _, i, _ in events.got), events.got
            assert not any(e == "unit" and d["instance"] == "reviewer" for e, _, d in events.got), \
                "nothing about the reviewer changed after the cut"
        finally:
            events.close()


def test_a_closed_connection_ends_its_follower(tmp_path, monkeypatch):
    from ui.server import stream

    path = _ledger(tmp_path, monkeypatch)
    priced_ledger(path)
    with served(_app) as base:
        events = _Events(base)
        events.wait_for(lambda got: bool(got), REACH_S)
        assert stream.open_streams() == 1
        events.close()
        # Well under the follower's liveness wake (``stream.LIVENESS_MS``), so only the disconnect can end it.
        deadline = time.monotonic() + 0.5
        while stream.open_streams() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert stream.open_streams() == 0


def test_an_absent_run_has_no_stream(tmp_path, monkeypatch):
    import httpx

    _ledger(tmp_path, monkeypatch)
    with served(_app) as base:
        with httpx.Client(base_url=base) as client:
            client.get(f"/auth?token={TOKEN}")
            answer = client.get("/api/runs/nobody/events")
            assert answer.status_code == 404 and "nobody" in answer.json()["reason"], "the run is named"


def test_a_run_whose_process_dies_reads_died_with_no_new_row(tmp_path, monkeypatch):
    """Liveness is read with no ledger change (review F3): a process that recorded itself as the run's
    (production's ``record_run_process``) and is killed reads ``died`` within the follower's timeout."""
    import subprocess
    import sys

    path = _ledger(tmp_path, monkeypatch)
    priced_ledger(path)
    process = subprocess.Popen([sys.executable, "-c",
                                "import time; from auto_research.graph.runtime import record_run_process; "
                                f"record_run_process({RID!r}); print('ready', flush=True); time.sleep(600)"],
                               stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == "ready"
        with served(_app) as base:
            events = _Events(base)
            try:
                events.wait_for(lambda got: any(e == "run" and d["state"] == "running" for e, _, d in got), REACH_S)
                assert any(e == "unit" and d["can_steer"] for e, _, d in events.got), "a running run's unit is steerable"
                before = len(events.got)
                process.kill()
                process.wait()
                events.wait_for(lambda got: any(e == "run" and d["state"] == "died" for e, _, d in got[before:]),
                                REACH_S)
                assert all(not d["can_steer"] for e, _, d in events.got[before:] if e == "unit")
            finally:
                events.close()
    finally:
        process.kill()
        process.wait()

"""A run's event stream (step 6b, row S2; contract C ``GET /api/runs/{id}/events``;
``tmp_plan_module_ui_server.md``): server-sent events whose ``id`` is the ledger sequence. A fresh
connection gets the run's view folded so far (``RunView.snapshot``), then one update per change as rows
reach the ledger, read by byte cursor (``run_access.rows_from``) when the ledger folder changes
(``watchfiles``); ``Last-Event-ID`` resumes after that row with no snapshot; a closed connection ends its
follower. Slow: a real uvicorn server (``tests/ui_server_runs.served``), the ledger written meanwhile by
production's monitor and cost meter, as a run's process writes it."""

from __future__ import annotations

import contextlib
import json
import threading
import time
from pathlib import Path

import pytest

from tests.test_ui_server_security import TOKEN
from tests.ui_server_runs import RUN_ID, book_calls, human_run, priced_ledger, run_process, served

pytestmark = pytest.mark.slow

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

    def __init__(self, base: str, *, last: int | None = None, run: str = RID) -> None:
        import httpx

        self.client = httpx.Client(base_url=base, timeout=httpx.Timeout(10, read=None))
        assert self.client.get(f"/auth?token={TOKEN}").status_code == 303
        headers = {} if last is None else {"last-event-id": str(last)}
        self.response = self.client.send(self.client.build_request("GET", f"/api/runs/{run}/events",
                                                                   headers=headers), stream=True)
        self.got: list[tuple[str, int, dict]] = []
        self.retry: int | None = None
        self.ended = threading.Event()  # the server ended the stream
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
                elif line.startswith("retry:"):
                    self.retry = int(line.split(":", 1)[1].strip())
                elif line.startswith("data:") and event is not None:
                    self.got.append((event, ident, json.loads(line.split(":", 1)[1])))
                    event = None
            self.ended.set()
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
        with contextlib.suppress(OSError):  # a stream the server ended is closed already
            stream.get_extra_info("socket").shutdown(socket.SHUT_RDWR)
        self.thread.join(5)
        self.response.close()
        self.client.close()


def test_a_fresh_connection_gets_the_view_then_each_new_row(tmp_path, monkeypatch):
    path = _ledger(tmp_path, monkeypatch)
    rows = priced_ledger(path)
    with run_process(RID), served(_app) as base:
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


def test_last_event_id_resumes_after_that_row_and_resends_what_liveness_decides(tmp_path, monkeypatch):
    """With ``Last-Event-ID`` the view is not sent again; the rows after it are, and the run, every unit and
    every open entry are re-sent once (liveness may have changed while the browser was away: ruling 2)."""
    path = _ledger(tmp_path, monkeypatch)
    rows = priced_ledger(path)
    cut = rows[3]["sequence"]  # after the three instances opened and the reviewer's call
    with run_process(RID), served(_app) as base:
        events = _Events(base, last=cut)
        try:
            events.wait_for(lambda got: any(e == "unit" and d["instance"] == "worker" and i == rows[-1]["sequence"]
                                            for e, i, d in got), REACH_S)
            time.sleep(0.5)
            assert all(i > cut for _, i, _ in events.got), events.got
            assert {d["instance"] for e, _, d in events.got if e == "unit"} == {"reviewer", "worker", "overseer"}
            assert [d["state"] for e, _, d in events.got if e == "run"][-1] == "running"
            assert not events.ended.is_set(), "a running run's stream stays open"
        finally:
            events.close()


def test_a_closed_connection_ends_its_follower(tmp_path, monkeypatch):
    from ui.server import stream

    path = _ledger(tmp_path, monkeypatch)
    priced_ledger(path)
    with run_process(RID), served(_app) as base:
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

    from ui.server import stream

    _ledger(tmp_path, monkeypatch)
    monkeypatch.setattr(stream, "LEDGER_WAIT_S", 1)  # the wait for a ledger after a launch (row S2b)
    with served(_app) as base:
        with httpx.Client(base_url=base) as client:
            client.get(f"/auth?token={TOKEN}")
            answer = client.get("/api/runs/nobody/events")
            assert answer.status_code == 404 and "nobody" in answer.json()["reason"], "the run is named"


def test_a_run_whose_process_dies_reads_died_with_no_new_row(tmp_path, monkeypatch):
    """Liveness is read with no ledger change (review F3): the run's process killed reads ``died`` within the
    follower's liveness wake, its units no longer steerable."""
    path = _ledger(tmp_path, monkeypatch)
    priced_ledger(path)
    with run_process(RID) as process, served(_app) as base:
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


def test_a_run_end_written_while_the_process_lives_reads_its_end_then_ends_the_stream(tmp_path, monkeypatch):
    """Guard (row S1b review F6, added after the code): the run's process writes ``run.end {stopped}`` (by
    production's monitor, as ``_end_ledger`` does) while it still holds its lock: the stream reads ``stopped``
    and its units unsteerable, and keeps following; the process gone, the ``end`` event reads ``stopped``."""
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import RUN_END

    path = _ledger(tmp_path, monkeypatch)
    priced_ledger(path)
    with run_process(RID) as process, served(_app) as base:
        events = _Events(base)
        try:
            events.wait_for(lambda got: any(e == "unit" and d["can_steer"] for e, _, d in got), REACH_S)
            before = len(events.got)
            RunMonitor(run_id=RID, jsonl_path=path).record_now(
                "run", RUN_END, level=1, summary="Research run ended: stopped", data={"status": "stopped"})
            events.wait_for(lambda got: any(e == "run" and d["state"] == "stopped" for e, _, d in got[before:]),
                            REACH_S)
            assert all(not d["can_steer"] for e, _, d in events.got[before:] if e == "unit")
            assert not events.ended.is_set(), "the stream follows while the process lives"
            process.kill()
            process.wait()
            assert events.ended.wait(REACH_S + 3), "the server ended the stream"
            assert events.got[-1][0] == "end" and events.got[-1][2]["state"] == "stopped"
            assert not any(e == "run" and d["state"] == "died" for e, _, d in events.got[before:])
        finally:
            events.close()


def test_a_run_not_running_gets_its_view_then_end_and_the_stream_closes(tmp_path, monkeypatch):
    path = _ledger(tmp_path, monkeypatch)
    rows = priced_ledger(path)  # no process holds it: it died
    with served(_app) as base:
        events = _Events(base)
        try:
            assert events.ended.wait(REACH_S), "the server ended the stream"
            assert {"run", "unit"} <= {e for e, _, _ in events.got}
            (end,) = [(i, d) for e, i, d in events.got if e == "end"]
            assert events.got[-1][0] == "end" and end[1] == {"state": "died", "cost_usd": rows[-1]["cost_usd_total"]}
        finally:
            events.close()


def test_a_live_run_whose_process_ends_sends_end_and_closes(tmp_path, monkeypatch):
    from ui.server import stream

    path = _ledger(tmp_path, monkeypatch)
    priced_ledger(path)
    with run_process(RID) as process, served(_app) as base:
        events = _Events(base)
        try:
            events.wait_for(lambda got: any(e == "run" and d["state"] == "running" for e, _, d in got), REACH_S)
            process.kill()
            process.wait()
            assert events.ended.wait(stream.LIVENESS_MS / 1000 + REACH_S), "the stream ended"
            assert events.got[-1][0] == "end" and events.got[-1][2]["state"] == "died"
        finally:
            events.close()


def test_a_stream_opened_before_its_ledger_waits_for_it_within_a_bound(tmp_path, monkeypatch):
    """Opened right after a launch, before the run wrote its ledger: the stream waits and then follows; a
    ledger that never comes is a 404 after ``LEDGER_WAIT_S``."""
    import httpx

    from ui.server import stream

    path = _ledger(tmp_path, monkeypatch)
    assert stream.LEDGER_WAIT_S == 30
    with run_process(RID), served(_app) as base:
        events = _Events.__new__(_Events)
        opened = threading.Thread(target=_Events.__init__, args=(events, base), daemon=True)
        opened.start()
        time.sleep(1.0)
        priced_ledger(path)
        opened.join(REACH_S)
        try:
            events.wait_for(lambda got: any(e == "unit" and d["instance"] == "worker" for e, _, d in got), REACH_S)
        finally:
            events.close()
    monkeypatch.setattr(stream, "LEDGER_WAIT_S", 1)
    with served(_app) as base, httpx.Client(base_url=base) as client:
        client.get(f"/auth?token={TOKEN}")
        start = time.monotonic()
        answer = client.get("/api/runs/never-written/events")
        assert answer.status_code == 404 and 1 <= time.monotonic() - start < 1 + REACH_S


def test_a_fold_that_fails_sends_an_error_with_a_long_retry_and_closes(tmp_path, monkeypatch):
    """A text production cannot segment (here ``run_access.segments`` raising, standing in for a receipt
    store of an older format that no longer loads) ends the stream with one ``error {reason}`` and a long
    ``retry``, so the browser shows why and does not refold the ledger every 3 s."""
    from auto_research import run_access
    from ui.server import stream

    human_run(tmp_path, monkeypatch)  # a run with a question and a report: texts to segment

    def unreadable(text, lookup):
        raise ValueError("the receipt store does not load")

    monkeypatch.setattr(run_access, "segments", unreadable)
    with served(_app) as base:
        events = _Events(base, run=RUN_ID)
        try:
            assert events.ended.wait(REACH_S), "the server ended the stream"
            (error,) = [d for e, _, d in events.got if e == "error"]
            assert "receipt store does not load" in error["reason"] and events.got[-1][0] == "error"
            assert events.retry == stream.ERROR_RETRY_MS >= 60_000
        finally:
            events.close()


def test_a_resume_of_a_dead_run_sends_each_thing_once_then_end(tmp_path, monkeypatch):
    """Guard (S2b review F2): reconnecting after the run's process died, with rows after the cut that change
    units the re-send also carries, sends the run once (died), each unit once, then ``end``: the re-send
    repeats nothing."""
    path = _ledger(tmp_path, monkeypatch)
    rows = priced_ledger(path)
    with served(_app) as base:
        events = _Events(base, last=rows[3]["sequence"])
        try:
            assert events.ended.wait(REACH_S), "the server ended the stream"
            kinds = [e for e, _, _ in events.got]
            assert kinds.count("run") == 1 and kinds[-1] == "end"
            assert [d["state"] for e, _, d in events.got if e == "run"] == ["died"]
            units = [d["instance"] for e, _, d in events.got if e == "unit"]
            assert sorted(units) == ["overseer", "reviewer", "worker"], "each unit once"
        finally:
            events.close()

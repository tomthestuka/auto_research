"""Row L (module ui_runtime, step 6b): one liveness fact and one end marker (user ruling 2026-12-07, round 3 (a)).

A run's process holds a kernel lock (flock) on ``<ledger_dir>/run.lock`` for its whole life; ``backend.pid`` and
``runtime.json`` retire. Every process that held the lock ends the ledger with one ``run.end`` line, its last;
``result.json`` retires. Liveness is read without taking the lock (``F_OFD_GETLK``), so no reader can block a run
that is starting. Driven through ``auto_research.run_lock``, ``run_research``, the CLI and the detached client.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from auto_research.monitor import RunMonitor
from auto_research.schemas import ResearchRequest
from auto_research.schemas.review import ReviewerReport


SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "rt"))
    return tmp_path / "rt"


def _holder(run_id: str, *, then: str = "time.sleep(60)") -> subprocess.Popen:
    """A process holding ``run_id``'s lock through production's ``run_lock.hold``; prints ``held`` once it does."""
    code = textwrap.dedent(f"""
        import sys, time
        from auto_research import run_lock
        with run_lock.hold({run_id!r}):
            print("held", flush=True)
            {then}
    """)
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, env=env)
    assert proc.stdout.readline().strip() == "held"
    return proc


def _stop(proc: subprocess.Popen) -> None:
    proc.kill()
    proc.wait()


def _ledger(run_id: str, *events: tuple[str, dict]) -> Path:
    from auto_research import run_access

    monitor = RunMonitor(run_id=run_id, jsonl_path=run_access.ledger_path(run_id), chatter=10)
    for event, data in events:
        asyncio.run(monitor.record("run", event, level=1, summary=event, data=data))
    return run_access.ledger_path(run_id)


def _start(run_id: str) -> tuple[str, dict]:
    from auto_research.graph.runtime import launch_topology
    from auto_research.monitor.events import LEDGER_FORMAT

    return ("run.start", {"run_id": run_id, "request": ResearchRequest(question="q").model_dump(mode="json"),
                          "topology": launch_topology().model_dump(mode="json"), "ledger_format": LEDGER_FORMAT,
                          "human_attended": False, "human_channel": None, "overseer": True})


def test_the_lock_is_the_liveness_fact_across_processes(runtime):
    from auto_research import run_access, run_lock

    assert run_lock.held("r1") is False
    proc = _holder("r1")
    try:
        assert run_lock.held("r1") is True and run_access.is_running("r1") is True
        with pytest.raises(run_lock.RunStillRunning):
            with run_lock.hold("r1"):
                pass
    finally:
        _stop(proc)  # a SIGKILL: the kernel releases the lock with the process
    assert run_lock.held("r1") is False and run_access.is_running("r1") is False
    assert (run_access.ledger_path("r1").parent / "run.lock").exists()


def test_holding_is_reentrant_in_one_process_and_released_at_the_outer_exit(runtime):
    from auto_research import run_lock

    with run_lock.hold("r2"):
        with run_lock.hold("r2"):
            assert run_lock.held("r2")
        probe = subprocess.run([sys.executable, "-c", "from auto_research import run_lock; "
                                "print(run_lock.held('r2'))"], capture_output=True, text=True,
                               env={**os.environ, "PYTHONPATH": str(SRC)}, check=True)
        assert probe.stdout.strip() == "True"  # still held after the inner exit
    assert run_lock.held("r2") is False


def test_a_reader_probing_never_blocks_a_run_taking_its_lock(runtime):
    """``held`` reads the lock without taking it: a reader hammering it while the run starts costs the run nothing."""
    from auto_research import run_lock

    run_lock.held("r3")  # the lock file exists
    stop = threading.Event()

    def hammer() -> None:
        while not stop.is_set():
            run_lock.held("r3")

    readers = [threading.Thread(target=hammer) for _ in range(4)]
    for reader in readers:
        reader.start()
    try:
        for _ in range(200):
            with run_lock.hold("r3"):
                pass
    finally:
        stop.set()
        for reader in readers:
            reader.join()


def test_a_child_process_of_the_run_does_not_keep_its_lock(runtime):
    """The lock lives with the run's process alone: a tool, REPL or SDK process it started never inherits it."""
    from auto_research import run_lock

    # close_fds=False: only the lock's own close-on-exec keeps it from the child (subprocess's default closes
    # every descriptor, so the test could not fail on a descriptor left inheritable).
    proc = _holder("r4", then="import subprocess; child = subprocess.Popen([sys.executable, '-c', "
                             "'import time; time.sleep(30)'], close_fds=False); print(child.pid, flush=True); "
                             "time.sleep(60)")
    child = int(proc.stdout.readline())
    try:
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait()
        assert run_lock.held("r4") is False
    finally:
        os.kill(child, signal.SIGKILL)


def test_a_resume_of_a_live_run_is_refused_and_writes_nothing(runtime):
    from auto_research.graph import run_research
    from auto_research.graph.runtime import ResumeRefused

    ledger = _ledger("r5", _start("r5"))
    before = ledger.read_bytes()
    proc = _holder("r5")
    try:
        with pytest.raises(ResumeRefused, match="still running"):
            asyncio.run(run_research(None, run_id="r5", resume=True, human_channel="none", monitor_jsonl=ledger))
    finally:
        _stop(proc)
    assert ledger.read_bytes() == before


def test_a_refused_resume_ends_its_ledger_with_run_end_refused(runtime):
    from auto_research.graph import run_research
    from auto_research.graph.runtime import ResumeRefused
    from auto_research.monitor.events import read_rows

    ledger = _ledger("r6", _start("r6"), ("run.finish", {"run_id": "r6", "verdict": {}}),
                     ("run.end", {"status": "finished"}))
    with pytest.raises(ResumeRefused):
        asyncio.run(run_research(None, run_id="r6", resume=True, human_channel="none", monitor_jsonl=ledger))
    rows = list(read_rows(ledger))
    assert rows[-1]["event"] == "run.end" and rows[-1]["data"]["status"] == "refused"
    assert "finished" in rows[-1]["data"]["error"]


@pytest.mark.real_backend  # the CLI resumes a finished run, refused before any model call
def test_the_cli_writes_no_result_file_and_the_ledger_ends_with_run_end(runtime):
    from auto_research.monitor.events import read_rows
    from auto_research.sandbox.workspace import ledger_dir, run_dir

    ledger = _ledger("r7", _start("r7"), ("run.finish", {"run_id": "r7", "verdict": {}}),
                     ("run.end", {"status": "finished"}))
    done = subprocess.run([sys.executable, "-m", "auto_research", "--run-id", "r7", "--resume", "--human", "none"],
                          capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(SRC)}, timeout=300)
    assert done.returncode != 0
    assert list(read_rows(ledger))[-1]["event"] == "run.end"
    for folder in (ledger_dir("r7"), run_dir("r7")):
        assert not any(folder.rglob("result.json")) and not any(folder.rglob("backend.pid"))
        assert not any(folder.rglob("runtime.json"))


def test_the_detached_client_reads_the_ledger_not_a_result_file(runtime):
    from auto_research.graph.detached import reconstruct_run, run_status
    from auto_research.run_control import UserInterruptionError
    from auto_research.sandbox.workspace import run_dir

    verdict = ReviewerReport(accepted=True, rationale="fine").model_dump(mode="json")
    _ledger("r8", _start("r8"), ("run.finish", {"run_id": "r8", "verdict": verdict,
                                                "final_state": {"verdict": verdict, "human_rounds": 0},
                                                "report_html": None}),
            ("run.end", {"status": "finished"}))
    assert run_status(run_dir("r8")) == "done"
    run = reconstruct_run("q", run_dir("r8"), "r8")
    assert run.verdict.rationale == "fine"
    _ledger("r9", _start("r9"), ("run.interrupted", {"reason": "human /stop", "by": "human"}),
            ("run.end", {"status": "stopped"}))
    with pytest.raises(UserInterruptionError):
        reconstruct_run("q", run_dir("r9"), "r9")
    _ledger("r10", _start("r10"))
    assert run_status(run_dir("r10")) == "dead"
    proc = _holder("r10")
    try:
        assert run_status(run_dir("r10")) == "alive"
    finally:
        _stop(proc)


def test_the_launcher_returns_once_the_backend_holds_its_lock(runtime, monkeypatch):
    """The detached launch's handshake: the backend takes its lock a moment after it starts; the launcher
    returns only then, so no reader sees a launched run as absent or dead."""
    from auto_research import run_lock
    from auto_research.graph import detached

    code = ("import time; time.sleep(1.5); from auto_research import run_lock\n"
            "with run_lock.hold('r11'):\n    time.sleep(30)\n")
    monkeypatch.setattr(detached, "_backend_argv", lambda *a, **k: [sys.executable, "-c", code], raising=True)
    monkeypatch.setenv("PYTHONPATH", str(SRC))
    started = time.monotonic()
    pid = detached._default_launcher("q", "r11", detached.run_dir("r11"), chatter=10, report_formats=None,
                                     human_channel="none", requested_by="python")
    try:
        assert run_lock.held("r11") is True
        assert time.monotonic() - started < 30
    finally:
        os.kill(pid, signal.SIGKILL)


def test_a_backend_that_dies_before_its_lock_is_a_launch_failure_naming_its_log(runtime, monkeypatch):
    from auto_research.graph import detached

    monkeypatch.setattr(detached, "_backend_argv",
                        lambda *a, **k: [sys.executable, "-c", "import sys; print('boom'); sys.exit(3)"], raising=True)
    started = time.monotonic()
    with pytest.raises(detached.RunDied) as died:
        detached._default_launcher("q", "r12", detached.run_dir("r12"), chatter=10, report_formats=None,
                                   human_channel="none", requested_by="python")
    assert time.monotonic() - started < 30  # the child's exit ends the wait, not run_launch_wait_s
    assert died.value.log_path is not None and "boom" in died.value.log_path.read_text()


def test_no_runtime_module_names_the_retired_records():
    """A guard: every reader moved to the lock and the ledger's end line."""
    import re

    # Whole names only: ``result.jsonl_path`` (a report's JSONL) is not ``result.json``.
    names = ("backend.pid", "runtime.json", "result.json", "run_process_alive", "record_run_process")
    found = [f"{path.relative_to(SRC)}: {name}" for path in SRC.rglob("*.py")
             for name in names if re.search(rf"\b{re.escape(name)}\b", path.read_text(encoding="utf-8"))]
    assert found == []

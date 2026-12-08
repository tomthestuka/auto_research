"""Deterministic tests for the detached (nohup-style) run entry (E5).

Covers the pure logic — run_id resolution, liveness as the run's lock (held by a REAL process,
step 6b row L), run status, reconstruction from the ledger's `run.finish` and `run.end` — and
`run_research_nohup`'s attach/launch/overwrite behavior against a fake launcher writing the ledger.
The real pipeline is never spawned here; the actual detached `Popen` is an opt-in live check.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from auto_research.graph import detached as d
from auto_research.graph.detached import (
    RunDied,
    _proc_create_time,
    is_run_alive,
    reconstruct_run,
    resolve_run_id,
    run_research_nohup,
    run_status,
)
from auto_research.monitor import RunMonitor
from auto_research.schemas.review import ReviewerReport
from tests.test_run_lock import _holder, _stop


@pytest.fixture
def rundir(tmp_path, monkeypatch):
    """Point `run_dir()` (and the runtime dir the run lock lives under) at a tmp tree so tests never touch
    the real runtime dir."""
    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(d, "run_dir", lambda rid: tmp_path / "runs" / rid)
    return lambda rid: tmp_path / "runs" / rid


@pytest.fixture
def sleeper():
    """Spawn real, short-lived processes so liveness runs against genuine pids."""
    procs: list[subprocess.Popen] = []

    def _spawn() -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        procs.append(p)
        return p

    yield _spawn
    for p in procs:
        try:
            p.kill()
            p.wait()
        except Exception:  # noqa: BLE001 — already gone
            pass


def _line(rd: Path, event: str, data: dict) -> None:
    """One line on the run's ledger (beside ``rd``), as the run's monitor writes it."""
    rd.mkdir(parents=True, exist_ok=True)
    RunMonitor(run_id=rd.name, jsonl_path=d._record(rd, "monitor.jsonl")).record_now(
        "run", event, level=1, summary=event, data=data)


def _finished(rd: Path, rationale: str, accepted: bool = True, **finish) -> None:
    """A run that finished (row L): ``run.finish`` with the root's verdict, then ``run.end`` finished."""
    verdict = ReviewerReport(accepted=accepted, rationale=rationale).model_dump(mode="json")
    _line(rd, "run.finish", {"verdict": verdict, **finish})
    _line(rd, "run.end", {"status": "finished"})


# --- run_id resolution ---

def test_resolve_run_id_auto_deterministic():
    a = resolve_run_id("cyg x-1 polarization")
    assert a == resolve_run_id("cyg x-1 polarization")   # same question → same id (reconnect)
    assert len(a) == 32 and a != resolve_run_id("a different question")


def test_resolve_run_id_named_and_validated():
    assert resolve_run_id("q", "my-run_1") == "my-run_1"
    with pytest.raises(ValueError):
        resolve_run_id("q", "bad id!")   # not path-safe


# --- liveness: the run's lock, not log freshness ---

def test_liveness_is_the_run_lock(rundir):
    rd = rundir("r")
    _line(rd, "run.start", {})
    proc = _holder("r")
    try:
        assert is_run_alive(rd) and run_status(rd) == "alive"
    finally:
        _stop(proc)
    assert not is_run_alive(rd) and run_status(rd) == "dead"


def test_spawn_orphaned_breaks_ancestry(tmp_path):
    # Double-fork: the backend must NOT be our child — a graceful VSCode/Jupyter
    # teardown kills process trees by walking parent→child /proc links, which
    # start_new_session alone does not sever (a real logout killed a live run).
    log = tmp_path / "backend.log"
    pid = d._spawn_orphaned([sys.executable, "-c", "import time; time.sleep(30)"], log)
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        ppid = int(stat.rsplit(")", 1)[1].split()[1])  # field 4 (ppid) = rhs[1]
        assert ppid != os.getpid(), "backend is still our direct child"
        assert d._proc_create_time(pid) is not None    # liveness fields readable
        assert log.exists()                            # intermediary wired the log file
    finally:
        os.kill(pid, signal.SIGKILL)


def test_a_zombie_reads_as_exited(sleeper):
    # A backend that died (e.g. at preflight) lingers as a zombie until its spawner reaps it;
    # /proc/<pid>/stat still exists, but the launcher's wait must read it as exited at once.
    p = sleeper()
    assert _proc_create_time(p.pid) is not None
    p.kill()
    deadline = time.time() + 5.0
    while time.time() < deadline:   # wait for state Z without reaping (no p.poll()/wait())
        stat = Path(f"/proc/{p.pid}/stat").read_text()
        if stat.rsplit(")", 1)[1].split()[0] == "Z":
            break
        time.sleep(0.05)
    else:
        pytest.fail("child never became a zombie")
    assert _proc_create_time(p.pid) is None


def test_status_absent_and_done(rundir):
    rd = rundir("r")
    assert run_status(rd) == "absent"
    _line(rd, "run.end", {"status": "failed", "error": "boom"})
    assert run_status(rd) == "done"   # the ledger ends with run.end and no process holds the lock
    _line(rd, "run.resume", {})
    assert run_status(rd) == "dead"   # a later line not followed by an end: the resume died


# --- reconstruction from disk ---

def test_reconstruct_done(rundir):
    rd = rundir("r")
    _finished(rd, "looks good", final_state={"analysis_iterations": 2})
    run = reconstruct_run("cyg x-1", rd, "rid")
    assert run.verdict.accepted and run.verdict.rationale == "looks good"
    assert run.final_state["analysis_iterations"] == 2
    assert run.request.question == "cyg x-1"


def test_a_refused_resume_leaves_the_run_as_it_ended(rundir):
    """A refused attempt's ``run.end`` is skipped: the run reads as its last other end says."""
    rd = rundir("r")
    _finished(rd, "kept")
    _line(rd, "run.end", {"status": "refused", "error": "Resume refused: the run finished"})
    assert run_status(rd) == "done" and reconstruct_run("q", rd, "rid").verdict.rationale == "kept"


def test_reconstruct_reads_the_verdict_as_the_report_its_recorded_root_files(rundir):
    """Review S1 2: a run whose root is an analyst (no human edge) finished with the analyst's report;
    reconstructed by the root's report kind its topology recorded, never as a reviewer's."""
    from auto_research.schemas import AnalystReport
    from auto_research.schemas.topology import SeatSpec, Topology

    rd = rundir("r")
    filed = AnalystReport(summary="The ratios are tabulated.", findings=["one"], status="succeeded")
    topology = Topology(name="lone", seats=(SeatSpec(name="boss", definition="analyst"),))
    _line(rd, "run.start", {"topology": topology.model_dump(mode="json")})
    _line(rd, "run.finish", {"verdict": filed.model_dump(mode="json")})
    _line(rd, "run.end", {"status": "finished"})
    run = reconstruct_run("q", rd, "rid")
    assert run.verdict == filed


def test_reconstruct_failed_raises(rundir):
    rd = rundir("r")
    _line(rd, "run.end", {"status": "failed", "error": "boom"})
    with pytest.raises(RunDied) as exc:
        reconstruct_run("q", rd, "rid")
    assert "boom" in str(exc.value)


def test_reconstruct_a_refused_launch_raises_naming_the_refusal(rundir):
    rd = rundir("r")
    _line(rd, "run.end", {"status": "refused", "error": "preflight: no key"})
    with pytest.raises(RunDied, match="refused: preflight: no key"):
        reconstruct_run("q", rd, "rid")


# --- overwrite guardrail (alive → refuse, dead → erase) ---

def test_overwrite_refuses_when_alive(rundir):
    rid = resolve_run_id("q1"); rd = rundir(rid)
    rd.mkdir(parents=True)
    (rd / "keep.txt").write_text("x")
    proc = _holder(rid)
    launched: list = []
    try:
        with pytest.raises(RuntimeError, match="still running"):
            asyncio.run(run_research_nohup("q1", overwrite=True, poll_s=0.01,
                                           _launcher=lambda *a, **k: launched.append(1)))
    finally:
        _stop(proc)
    assert (rd / "keep.txt").exists()   # a live run is never wiped
    assert not launched                 # and never relaunched


def test_overwrite_erases_when_dead(rundir):
    rid = resolve_run_id("q2"); rd = rundir(rid)
    _line(rd, "run.start", {})          # dead: no lock held, no run.end
    (rd / "stale.txt").write_text("old")

    def _fake_launch(request, run_id, run_directory, **kw):
        _finished(run_directory, "fresh", accepted=False)
        return 4242

    run = asyncio.run(run_research_nohup("q2", overwrite=True, poll_s=0.01, _launcher=_fake_launch))
    assert not (rd / "stale.txt").exists()   # dead run erased
    assert run.verdict.rationale == "fresh"


# --- attach vs launch ---

def test_attach_alive_does_not_relaunch(rundir):
    """A live run re-invoked → attaches (never launches), returns once its ledger ends and its lock is free."""
    rid = resolve_run_id("q3"); rd = rundir(rid)
    _line(rd, "run.start", {})
    proc = _holder(rid)
    launched: list = []

    async def _drive():
        task = asyncio.create_task(run_research_nohup(
            "q3", poll_s=0.02, _launcher=lambda *a, **k: launched.append(1)))
        await asyncio.sleep(0.1)   # let it observe "alive" and start tailing
        _finished(rd, "done")
        await asyncio.sleep(0.1)
        assert not task.done()     # its process still holds the lock: still alive
        _stop(proc)
        return await task

    try:
        run = asyncio.run(_drive())
    finally:
        _stop(proc)
    assert run.verdict.accepted
    assert not launched            # attached to the live run, never relaunched


def test_absent_launches_then_tails(rundir):
    def _fake_launch(request, run_id, run_directory, **kw):
        _finished(run_directory, "ok")
        return 1

    run = asyncio.run(run_research_nohup("q4", poll_s=0.01, _launcher=_fake_launch))
    assert run.verdict.accepted


def test_dead_at_entry_raises_rundied(rundir):
    rid = resolve_run_id("q5"); rd = rundir(rid)
    _line(rd, "run.start", {})
    with pytest.raises(RunDied):
        asyncio.run(run_research_nohup("q5", poll_s=0.01, _launcher=lambda *a, **k: None))


# --- detached ⇒ no stdin, so cli HITL is rejected up front ---

def test_cli_channel_rejected():
    with pytest.raises(ValueError, match="cli"):
        asyncio.run(run_research_nohup("q", human_channel="cli"))


# --- live streaming: follow the backend's monitor.jsonl, chatter-filtered ---

def _emit_events(jsonl: Path):
    """Write real monitor events (the exact on-disk shape the backend streams) — L3 and L8.
    Synchronous (no event loop) so it is safe to call from inside a running `run_research_nohup`."""
    from auto_research.monitor import MonitorEvent
    events = [
        MonitorEvent(run_id="r", sequence=1, team="analysts", event="lvl3_event", level=3,
                     summary="low-level detail"),
        MonitorEvent(run_id="r", sequence=2, team="analysts", event="lvl8_event", level=8,
                     summary="high-level detail"),
    ]
    jsonl.parent.mkdir(parents=True, exist_ok=True)
    with jsonl.open("w", encoding="utf-8") as f:
        for e in events:
            f.write(json.dumps(e.model_dump(mode="json"), sort_keys=True) + "\n")


def test_drain_jsonl_chatter_filters(tmp_path):
    import io

    from auto_research.graph.detached import _drain_jsonl
    jsonl = tmp_path / "monitor.jsonl"
    _emit_events(jsonl)

    lo = io.StringIO()
    _drain_jsonl(jsonl, 0, chatter=2, stream=lo)
    assert lo.getvalue() == ""                       # both events above chatter=2

    mid = io.StringIO()
    off = _drain_jsonl(jsonl, 0, chatter=5, stream=mid)
    assert "lvl3_event" in mid.getvalue() and "lvl8_event" not in mid.getvalue()
    assert off == jsonl.stat().st_size               # all complete lines consumed

    hi = io.StringIO()
    _drain_jsonl(jsonl, 0, chatter=10, stream=hi)
    assert "lvl3_event" in hi.getvalue() and "lvl8_event" in hi.getvalue()


def test_drain_jsonl_leaves_partial_line(tmp_path):
    import io

    from auto_research.graph.detached import _drain_jsonl
    jsonl = tmp_path / "monitor.jsonl"
    _emit_events(jsonl)
    full = jsonl.read_bytes()
    jsonl.write_bytes(full + b'{"partial": ')       # a not-yet-complete trailing line
    off = _drain_jsonl(jsonl, 0, chatter=10, stream=io.StringIO())
    assert off == len(full)                          # stops at the last newline; partial left


def test_stream_relays_events_during_run(rundir):
    import io

    buf = io.StringIO()

    def _fake_launch(request, run_id, run_directory, **kw):
        run_directory.mkdir(parents=True, exist_ok=True)
        _emit_events(d._record(run_directory, "monitor.jsonl"))
        _finished(run_directory, "ok")
        return 1

    run = asyncio.run(run_research_nohup(
        "q_stream", chatter=5, poll_s=0.01, stream=buf, _launcher=_fake_launch))
    assert run.verdict.accepted
    out = buf.getvalue()
    assert "lvl3_event" in out and "lvl8_event" not in out   # streamed live, chatter-filtered


def test_the_auto_run_id_keys_on_the_request_and_the_topology():
    """Main's ruling S1-8: the same question on another team starts its own run (the topology's canonical
    hash is in the key, as the launch reads it); the same call reconnects."""
    from auto_research.schemas.topology import reviewer_only

    configured = resolve_run_id("q")
    assert configured == resolve_run_id("q", topology=None)
    assert resolve_run_id("q", topology=reviewer_only()) == resolve_run_id("q", topology=reviewer_only())
    assert resolve_run_id("q", topology=reviewer_only()) != configured


def test_a_backend_that_ends_before_the_launcher_reads_its_lock_is_launched(rundir, monkeypatch):
    """Row L: a backend that held the run's lock and already ended (a quick refusal: its ledger grew and ends
    with ``run.end``) between two of the launcher's reads is launched, its end read from the ledger; never a
    ``RunDied`` "exited before it held the run's lock"."""
    rd = rundir("quick")
    src = str(Path(d.__file__).resolve().parents[2])
    code = ("from auto_research import run_lock\n"
            "from auto_research.monitor import RunMonitor\n"
            "from auto_research.sandbox.workspace import ledger_dir\n"
            "with run_lock.hold('quick'):\n"
            "    RunMonitor(run_id='quick', jsonl_path=ledger_dir('quick') / 'monitor.jsonl').record_now(\n"
            "        'run', 'run.end', level=1, summary='end', data={'status': 'refused', 'error': 'no'})\n")
    monkeypatch.setattr(d, "_backend_argv", lambda *a, **k: [sys.executable, "-c", code])
    monkeypatch.setenv("PYTHONPATH", src)
    monkeypatch.setattr(d, "_LAUNCH_POLL_S", 5.0)  # the launcher reads again only after the backend ended
    pid = d._default_launcher("q", "quick", rd, chatter=10, report_formats=None, human_channel="none",
                         requested_by="python")
    assert pid > 0 and run_status(rd) == "done"


def test_the_status_reads_the_ledgers_last_line_past_a_long_one(rundir):
    """Review L-6: the status reads only the ledger's tail; a ``run.end`` after a line longer than the tail's
    window reads done, and a last line longer than the window, not an end, reads dead."""
    rd = rundir("long")
    _line(rd, "run.finish", {"final_state": {"text": "x" * (3 * d._TAIL_BYTES)}})
    assert run_status(rd) == "dead"
    _line(rd, "run.end", {"status": "finished"})
    assert run_status(rd) == "done"


def test_a_backend_holding_no_lock_within_the_wait_is_a_launch_failure_in_bounded_time(rundir, monkeypatch):
    """§3 (a timeout's test bounds the elapsed time): a backend that lives on but never holds the run's lock
    is a ``RunDied`` once ``run_launch_wait_s`` has passed, naming the setting."""
    from auto_research import env

    rd = rundir("slow")
    monkeypatch.setattr(d, "_backend_argv", lambda *a, **k: [sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(env, "runtime_timeouts", lambda: env.RuntimeTimeouts(run_launch_wait_s=1.0))
    started = time.monotonic()
    with pytest.raises(RunDied, match="run_launch_wait_s") as died:
        d._default_launcher("q", "slow", rd, chatter=10, report_formats=None, human_channel="none",
                            requested_by="python")
    assert 1.0 <= time.monotonic() - started < 10
    pid = int(str(died.value).split("pid ")[1].split(")")[0])
    os.kill(pid, signal.SIGKILL)



@pytest.mark.xfail(strict=True, reason="row LV6b-R D1 (ui_e2e): the launcher names who asked, no default")
def test_a_launcher_call_that_does_not_say_who_asked_is_refused(tmp_path, monkeypatch):
    """Main's ruling D1 (2026-12-08): ``requested_by`` is a required keyword of ``_backend_argv`` and
    ``_default_launcher``, so a launcher that forgets to say who asked fails at once instead of recording
    ``python`` silently; nothing is spawned."""
    from auto_research.graph import detached as d

    with pytest.raises(TypeError, match="requested_by"):
        d._backend_argv("q", "rid", chatter=5, report_formats=None, human_channel="none")
    spawned: list = []
    monkeypatch.setattr(d, "_spawn_orphaned", lambda *a, **k: spawned.append(a) or 0)
    with pytest.raises(TypeError, match="requested_by"):
        d._default_launcher("q", "rid", tmp_path / "run", chatter=5, report_formats=None, human_channel="none")
    assert spawned == [], "nothing was spawned"

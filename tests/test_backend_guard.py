"""No test launches a real backend by accident (module ui_runtime row T4, main's ruling 4).

A real detached backend (``python -m auto_research``) runs the launch preflight, which calls model providers.
``tests/conftest.py``'s autouse ``_no_real_backend`` makes ``graph.detached``'s spawn of one, and any ``subprocess.Popen`` of one, fail at once unless
the test carries ``@pytest.mark.real_backend``. Reason: T2's spend incident (a mutation that removed
``run_access.launch``'s run-id refusal launched real backends that called model providers).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent


class _SpawnReached(RuntimeError):
    """The guard let a spawn through to production's spawner (the guard is broken)."""


def _no_spawn_below_the_guard(monkeypatch):
    """Nothing below the guard can start a process: a broken guard fails these tests, never launches."""
    import types

    from auto_research.graph import detached

    def reached(*args, **kwargs):
        raise _SpawnReached(f"a spawn reached production's spawner: {args[:1]}")

    monkeypatch.setattr(detached, "subprocess", types.SimpleNamespace(run=reached, Popen=reached))


def test_a_test_without_the_marker_cannot_spawn_a_real_backend(tmp_path, monkeypatch):
    from auto_research.graph import detached

    _no_spawn_below_the_guard(monkeypatch)
    log = tmp_path / "backend.log"
    for argv in ([sys.executable, "-m", "auto_research", "q", "--run-id", "x"],
                 [sys.executable, "-I", "-m", "auto_research", "q"]):
        with pytest.raises(AssertionError, match="real_backend"):
            detached._spawn_orphaned(argv, log)
    assert not log.exists()  # refused before anything started


def test_a_launch_whose_launcher_is_not_replaced_fails_loudly_instead_of_launching(monkeypatch):
    """The incident's path: ``run_access.launch`` reaching production's launcher with nothing patched."""
    from auto_research import run_access
    from auto_research.schemas import ResearchRequest

    _no_spawn_below_the_guard(monkeypatch)
    with pytest.raises(AssertionError, match="real_backend"):
        run_access.launch(ResearchRequest(question="q"), run_access.default_topology(), channel="ui", run_id="guarded")


def test_a_direct_subprocess_of_the_backend_is_refused_and_the_check_entry_is_not(tmp_path):
    """A test starting ``python -m auto_research`` itself (``subprocess.run``) is refused too; the launch check
    (``--check``, no model call) runs. The interpreter named does not exist, so a broken guard fails here with
    ``FileNotFoundError`` instead of launching."""
    import subprocess

    missing = str(tmp_path / "no-python")
    with pytest.raises(AssertionError, match="real_backend"):
        subprocess.run([missing, "-m", "auto_research", "--run-id", "x", "--resume"], check=False)
    with pytest.raises(FileNotFoundError):
        subprocess.run([missing, "-m", "auto_research", "--check", "f.json"], check=False)


def test_a_stand_in_spawn_still_runs(tmp_path):
    """A spawn of anything but the backend (a stand-in child, as the launcher's own tests use) is the real one."""
    import os
    import signal

    from auto_research.graph import detached

    pid = detached._spawn_orphaned([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path / "child.log")
    try:
        assert pid > 0
    finally:
        os.kill(pid, signal.SIGKILL)


@pytest.mark.real_backend
def test_the_marker_leaves_production_s_spawn_in_place():
    from auto_research.graph import detached

    import subprocess

    assert not getattr(detached._spawn_orphaned, "refuses_real_backend", False)
    assert subprocess.Popen.__name__ == "Popen"


#: Every test file that launches a real backend (``real_backend`` anywhere in it), with why.
MARKED = {
    "test_run_access_tail.py": "a resume production's launcher starts; the backend refuses before any model call",
    "test_run_lock.py": "the CLI's refused resume of a finished run, its ledger ending run.end",
    "test_resume_e2e.py": "the CLI's refused resume of a finished run after the kill legs",
    "test_live_b_run.py": "the detached live cell",
    "test_live_env_pipeline.py": "a live run through run_research_nohup",
    "test_live_blue_ui.py": "a live run launched from the browser through run_access.launch (LV6b)",
    "test_backend_guard.py": "the marker's own test",
}


def test_the_marker_is_used_only_where_a_test_really_launches():
    """The opt-in stays a decision: a file newly naming ``real_backend`` is added here, saying why it launches
    (the name is searched in the source, so a marked class, a ``pytest.param`` mark or an alias counts)."""
    named = {path.name for path in TESTS.rglob("*.py")
             if path.name != "conftest.py" and "real_backend" in path.read_text(encoding="utf-8")}
    assert named == set(MARKED)

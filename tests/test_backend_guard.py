"""No test launches a real backend by accident (module ui_runtime row T4, main's ruling 4).

A real detached backend (``python -m auto_research``) runs the launch preflight, which calls model providers.
``tests/conftest.py``'s autouse ``_no_real_backend`` makes ``graph.detached``'s spawn of one fail at once unless
the test carries ``@pytest.mark.real_backend``. Reason: T2's spend incident (a mutation that removed
``run_access.launch``'s run-id refusal launched real backends that called model providers).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent


def test_a_test_without_the_marker_cannot_spawn_a_real_backend(tmp_path):
    from auto_research.graph import detached

    log = tmp_path / "backend.log"
    with pytest.raises(AssertionError, match="real_backend"):
        detached._spawn_orphaned([sys.executable, "-m", "auto_research", "q", "--run-id", "x"], log)
    assert not log.exists()  # refused before anything started


def test_a_launch_whose_launcher_is_not_replaced_fails_loudly_instead_of_launching():
    """The incident's path: ``run_access.launch`` reaching production's launcher with nothing patched."""
    from auto_research import run_access
    from auto_research.schemas import ResearchRequest

    with pytest.raises(AssertionError, match="real_backend"):
        run_access.launch(ResearchRequest(question="q"), run_access.default_topology(), channel="ui", run_id="guarded")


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

    assert not getattr(detached._spawn_orphaned, "refuses_real_backend", False)
    assert detached._spawn_orphaned.__module__ == detached.__name__


#: Every test that launches a real backend, by node: the marker's whole use.
MARKED = {
    "test_run_access_tail.py::test_a_resume_the_backend_refuses_raises_with_the_backend_s_own_reason",
    "test_live_b_run.py",  # its module (pytestmark): the detached live cell
    "test_live_env_pipeline.py",  # its module: a live run through run_research_nohup
    "test_backend_guard.py::test_the_marker_leaves_production_s_spawn_in_place",
}


def _marked_in(path: Path) -> set[str]:
    """The tests (``file::name``) or modules (``file``) of ``path`` that carry ``real_backend``."""
    tree = ast.parse(path.read_text(encoding="utf-8"))

    def names_marker(node: ast.AST) -> bool:
        return any(isinstance(n, ast.Attribute) and n.attr == "real_backend" for n in ast.walk(node))

    found = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "pytestmark" for t in node.targets) \
                and names_marker(node.value):
            found.add(path.name)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(map(names_marker, node.decorator_list)):
            found.add(f"{path.name}::{node.name}")
    return found


def test_the_marker_is_used_only_where_a_test_really_launches():
    """The opt-in stays a decision: a test newly marked ``real_backend`` is added here, naming why it launches."""
    marked = set().union(*(_marked_in(path) for path in TESTS.rglob("test_*.py")))
    assert marked == MARKED

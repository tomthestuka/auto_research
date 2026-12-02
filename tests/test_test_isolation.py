"""Test isolation (ruled 2026-12-01, row T2): one writer per name, process state through ``monkeypatch``.

Three guards: this file's AST check that a helper and the callback it runs never write one key of a
shared record (the 2026-12-01 ``status_after`` bug in ``test_live_coder_wait.py``, which made a live cell
unable to pass); ``tests.record.Record``, which refuses a second write at run time (the live harnesses
use it); and ``tests/conftest.py``'s ``_a_process_state_unchanged``, which fails a test that leaves
``os.environ`` or a per-run binding table changed. The checks of the last two are here too.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest

from tests.record import Record

pytest_plugins = ("pytester",)

TESTS = Path(__file__).resolve().parent


# ── guard A: a helper and its callback share no key ───────────────────────────────────────


def _functions(tree: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def _keys_written(fn: ast.AST, name: str) -> dict[str, int]:
    """``{key: line}`` of every ``name["key"] = ...`` (or ``+=``) in ``fn``'s own body, nested defs too."""
    out: dict[str, int] = {}
    for node in ast.walk(fn):
        targets = node.targets if isinstance(node, ast.Assign) else \
            [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign)) else []
        for target in targets:
            if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name) \
                    and target.value.id == name and isinstance(target.slice, ast.Constant) \
                    and isinstance(target.slice.value, str):
                out.setdefault(target.slice.value, node.lineno)
    return out


def _params(fn) -> list[str]:
    a = fn.args
    return [p.arg for p in (*a.posonlyargs, *a.args, *a.kwonlyargs)]


def shared_keys(source: str) -> list[str]:
    """Every key a helper and a callback it is handed both write into one record: the helper calls one of
    its parameters with a local record as an argument, and a caller hands it, for that parameter, a
    function that writes the same key into the matching parameter."""
    tree = ast.parse(source)
    fns = _functions(tree)
    by_name: dict[str, list] = {}
    for fn in fns:
        by_name.setdefault(fn.name, []).append(fn)
    found = []
    for helper in fns:
        params = _params(helper)
        for call in (n for n in ast.walk(helper) if isinstance(n, ast.Call)):
            if not (isinstance(call.func, ast.Name) and call.func.id in params):
                continue
            slot = params.index(call.func.id)
            for position, arg in enumerate(call.args):
                if not isinstance(arg, ast.Name):
                    continue
                mine = _keys_written(helper, arg.id)
                if not mine:
                    continue
                # Every call of the helper in this module: the function it hands for that parameter.
                for caller in fns:
                    for site in (n for n in ast.walk(caller) if isinstance(n, ast.Call)):
                        if not (isinstance(site.func, ast.Name) and site.func.id == helper.name):
                            continue
                        handed = site.args[slot] if slot < len(site.args) else next(
                            (k.value for k in site.keywords if k.arg == call.func.id), None)
                        if not isinstance(handed, ast.Name):
                            continue
                        local = [f for f in _functions(caller) if f.name == handed.id and f is not caller]
                        for callback in local or by_name.get(handed.id, []):
                            cb_params = _params(callback)
                            if position >= len(cb_params):
                                continue
                            theirs = _keys_written(callback, cb_params[position])
                            for key in sorted(set(mine) & set(theirs)):
                                found.append(f"{helper.name} (line {mine[key]}) and {callback.name} (line "
                                             f"{theirs[key]}) both write {key!r}")
    return found


def test_no_helper_and_its_callback_write_one_key_of_a_shared_record():
    """A helper that runs a scenario keeps its own facts apart from the scenario's: no key written by both
    (one writer per name). Scans every Python file under ``tests/``."""
    found = []
    for path in sorted(TESTS.rglob("*.py")):
        found += [f"{path.relative_to(TESTS.parent)}: {f}" for f in shared_keys(path.read_text(encoding="utf-8"))]
    assert not found, "one writer per name:\n" + "\n".join(found)


def test_the_guard_finds_the_bug_it_was_written_for():
    """The 2026-12-01 shape: a helper's ``finally`` and its scenario both write ``status_after``."""
    bug = '''
def _mechanism(cell, scenario):
    observed = {"cell": cell}
    try:
        scenario(1, observed)
    finally:
        observed["status_after"] = "clean"
    return observed

def test_floor():
    def scenario(session, observed):
        observed["status_after"] = "working"
    _mechanism("floor", scenario)
'''
    assert shared_keys(bug) == ["_mechanism (line 7) and scenario (line 12) both write 'status_after'"]
    assert shared_keys(bug.replace('observed["status_after"] = "working"', 'observed["drive_status"] = 1')) == []


# ── guard B: the write-once record ───────────────────────────────────────────────────────────


def test_a_record_refuses_a_second_write_to_one_name():
    record = Record(cell="floor")
    record["status_after"] = "working"
    with pytest.raises(KeyError, match="status_after"):
        record["status_after"] = "clean"
    with pytest.raises(KeyError, match="cell"):
        record.update(cell="other")
    with pytest.raises(KeyError, match="cell"):
        record |= {"cell": "x"}
    record.replace("status_after", "clean")  # the one deliberate overwrite
    assert record == {"cell": "floor", "status_after": "clean"}
    assert record.setdefault("cell", "ignored") == "floor"


# ── guard C: the process-state sentinel ─────────────────────────────────────────────────────


def test_the_sentinel_reports_and_restores_a_leaked_variable(pytester, monkeypatch):
    """A test that sets a variable outside ``monkeypatch``, or leaves a run bound, fails at teardown, and the
    next test starts clean: run in a pytester session over this repository's ``conftest.py``."""
    conftest = (TESTS / "conftest.py").read_text(encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, (str(TESTS.parent), os.environ.get("PYTHONPATH")))))
    pytester.makeconftest(conftest)
    pytester.makepyfile(test_leak='''
import os

def test_leaks():
    os.environ["AR_TEST_LEAK"] = "1"

def test_binds():
    from auto_research.agents import report_jobs
    report_jobs._BOUND_RUNS.add("run-leaked")

def test_clean(monkeypatch):
    from auto_research.agents import report_jobs
    assert "AR_TEST_LEAK" not in os.environ and not report_jobs._BOUND_RUNS
    monkeypatch.setenv("AR_TEST_FINE", "1")
''')
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "-p", "no:randomly", "-q")
    result.assert_outcomes(passed=3, errors=2)
    out = result.stdout.str()
    assert "test_leaks changed process state outside monkeypatch: os.environ['AR_TEST_LEAK'] set" in out, out
    assert "test_binds changed process state outside monkeypatch: auto_research.agents.report_jobs._BOUND_RUNS " \
           "holds ['run-leaked']" in out, out
    assert "AR_TEST_FINE" not in os.environ


def test_a_deterministic_test_reads_no_dotenv_and_its_key_is_one_it_sets(monkeypatch):
    """A deterministic test runs as it would on a host with no ``.env``: production's loader
    (``env._ENV_FILE``) points at an absent file, so ``check_required_env`` loads nothing it did not set."""
    from auto_research import env

    assert env._ENV_FILE.name == "absent.env" and not env._ENV_FILE.exists(), env._ENV_FILE
    assert os.environ.get("LITELLM_MODE") == "PRODUCTION"  # litellm's import-time .env load is off

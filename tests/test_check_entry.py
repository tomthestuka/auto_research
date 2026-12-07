"""Row C (module ui_runtime, step 6b): the no-model check entry (main's rulings Q2, Q3, 2026-12-07).

``python -m auto_research --check <file.json>`` reads ``{request, topology, channel}`` and runs the checks the launch
runs on them before any paid step (``launch_topology``, then ``check_seat_topology``), printing what production
finds as ``[{path, message}]`` (``path`` a JSON pointer into the file's object); exit 0 when nothing is found, 1
otherwise; nothing written. ``run_access.check`` runs it as a subprocess.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.xfail(strict=True, reason="row C: the no-model check entry not built")

SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "rt"))
    return tmp_path / "rt"


def _check(tmp_path: Path, payload: dict) -> tuple[int, list[dict]]:
    path = tmp_path / "check.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    done = subprocess.run([sys.executable, "-m", "auto_research", "--check", str(path)], capture_output=True,
                          text=True, env={**os.environ, "PYTHONPATH": str(SRC)}, timeout=300)
    return done.returncode, json.loads(done.stdout)


def _default() -> dict:
    from auto_research import run_access

    return run_access.default_topology()


def test_the_configured_team_passes_and_nothing_is_written(runtime, tmp_path):
    code, problems = _check(tmp_path, {"request": {"question": "why?"}, "topology": _default(), "channel": "ui"})
    assert (code, problems) == (0, [])
    assert not (runtime / "ledgers").exists() and not (runtime / "runs").exists()


def test_each_problem_points_into_what_was_sent(runtime, tmp_path):
    topology = _default()
    index = 1
    topology["seats"][index]["edits"]["model"] = "no_such_role/no_such_member"
    code, problems = _check(tmp_path, {"request": {"question": "why?"}, "topology": topology, "channel": "ui"})
    assert code == 1 and len(problems) == 1
    assert problems[0]["path"] == f"/topology/seats/{index}/edits/model"
    assert topology["seats"][index]["name"] in problems[0]["message"]

    broken = copy.deepcopy(_default())
    del broken["seats"][0]["definition"]
    code, problems = _check(tmp_path, {"request": {}, "topology": broken, "channel": "ui"})
    assert code == 1
    assert {"/request/question", "/topology/seats/0/definition"} <= {p["path"] for p in problems}


def test_a_channel_given_to_a_root_without_the_human_edge_is_refused_there(runtime, tmp_path):
    topology = _default()
    root = next(i for i, seat in enumerate(topology["seats"]) if seat.get("parent") is None)
    topology["seats"][root]["human"] = False
    code, problems = _check(tmp_path, {"request": {"question": "q"}, "topology": topology, "channel": "telegram"})
    assert code == 1 and problems[0]["path"] == f"/topology/seats/{root}/human"
    assert _check(tmp_path, {"request": {"question": "q"}, "topology": topology, "channel": "none"}) == (0, [])


def test_run_access_check_returns_the_entry_s_problems(runtime):
    from auto_research import run_access
    from auto_research.schemas.run_view import Problem

    topology = _default()
    topology["seats"][1]["edits"]["model"] = "no_such_role/no_such_member"
    found = run_access.check({"question": "q"}, topology, "ui")
    assert [type(p) for p in found] == [Problem] and found[0].path == "/topology/seats/1/edits/model"
    assert run_access.check({"question": "q"}, _default(), "ui") == []

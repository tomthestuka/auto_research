"""Deterministic tests of `run_research_nohup`'s resume plumbing against a fake launcher: the
overwrite/resume guard, a dead backend re-launching under `--resume`, a crashed (`failed`) run
recovering, and the launcher adding `--resume` to its argv. The resume itself (the ledger as the
run's checkpoint) is `tests/test_orch_resume.py`'s and the units' own resume tests'.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from auto_research.graph import detached as d
from auto_research.graph.detached import (
    RunDied,
    _proc_create_time,
    resolve_run_id,
    run_research_nohup,
)
from auto_research.schemas.review import ReviewerReport


# ── run_research_nohup resume plumbing (fake launcher) ────────────────────────

@pytest.fixture
def rundir(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "run_dir", lambda rid: tmp_path / "runs" / rid)
    return lambda rid: tmp_path / "runs" / rid


def _write_pid(rd: Path, pid: int, create_time) -> None:
    rd.mkdir(parents=True, exist_ok=True)
    d._record(rd, "backend.pid").write_text(json.dumps({"pid": pid, "create_time": create_time}))


def _done_result(rationale: str) -> str:
    return json.dumps({
        "status": "done",
        "verdict": ReviewerReport(accepted=True, rationale=rationale).model_dump(mode="json"),
    })


def test_overwrite_and_resume_mutually_exclusive():
    with pytest.raises(ValueError, match="mutually exclusive"):
        asyncio.run(run_research_nohup("q", overwrite=True, resume=True))


def test_dead_backend_plus_resume_relaunches(rundir):
    rid = resolve_run_id("q_resume"); rd = rundir(rid)
    _write_pid(rd, 2, 1)                    # pid 2 with a bogus start-time → dead, no result.json
    d._record(rd, "monitor.jsonl").write_text("")
    calls: list[dict] = []

    def _fake_launch(request, run_id, run_directory, **kw):
        calls.append(kw)
        run_directory.mkdir(parents=True, exist_ok=True)
        d._record(run_directory, "result.json").write_text(_done_result("resumed"))
        return 4242

    run = asyncio.run(run_research_nohup("q_resume", resume=True, poll_s=0.01,
                                         _launcher=_fake_launch))
    assert run.verdict.rationale == "resumed"
    assert calls and calls[0].get("resume") is True    # re-launched under --resume


def test_dead_backend_without_resume_still_raises(rundir):
    rid = resolve_run_id("q_dead"); rd = rundir(rid)
    _write_pid(rd, 2, 1)                    # dead, no result.json
    d._record(rd, "monitor.jsonl").write_text("")
    with pytest.raises(RunDied):
        asyncio.run(run_research_nohup("q_dead", resume=False, poll_s=0.01,
                                       _launcher=lambda *a, **k: None))


def test_failed_result_plus_resume_recovers(rundir):
    rid = resolve_run_id("q_failed"); rd = rundir(rid); rd.mkdir(parents=True)
    d._record(rd, "result.json").write_text(json.dumps({"status": "failed", "error": "boom"}))
    d._record(rd, "monitor.jsonl").write_text("")
    calls: list[dict] = []

    def _fake_launch(request, run_id, run_directory, **kw):
        calls.append(kw)
        d._record(run_directory, "result.json").write_text(_done_result("recovered"))
        return 111

    run = asyncio.run(run_research_nohup("q_failed", resume=True, poll_s=0.01,
                                         _launcher=_fake_launch))
    assert run.verdict.rationale == "recovered"        # stale failed marker cleared + relaunched
    assert calls[0].get("resume") is True


def test_a_detached_launch_takes_the_overseer(rundir):
    calls: list[dict] = []

    def _fake_launch(request, run_id, run_directory, **kw):
        calls.append(kw)
        d._record(run_directory, "result.json").write_text(_done_result("overseen"))
        return 111

    rundir(resolve_run_id("q_overseen"))
    asyncio.run(run_research_nohup("q_overseen", overseer=True, poll_s=0.01, _launcher=_fake_launch))
    assert calls[0].get("overseer") is True


def test_default_launcher_adds_resume_flag(rundir, monkeypatch):
    captured: dict = {}

    def _fake_spawn(argv, log):
        captured["argv"] = argv
        return 4321

    monkeypatch.setattr(d, "_spawn_orphaned", _fake_spawn)
    monkeypatch.setattr(d, "_proc_create_time", lambda pid: 123)

    d._default_launcher("q", "rid_r", rundir("rid_r"), chatter=5, report_formats=None,
                        human_channel="none", max_iterations=2, resume=True)
    # A resume runs on what its launch recorded: its argv names no request, cap or format.
    assert "--resume" in captured["argv"] and "q" not in captured["argv"]
    assert "--max-iterations" not in captured["argv"]

    d._default_launcher("q", "rid_n", rundir("rid_n"), chatter=5, report_formats=None,
                        human_channel="none", max_iterations=None, resume=False)
    assert "--resume" not in captured["argv"] and "--overseer" not in captured["argv"]
    # An overseen launch names it; its resume runs as the launch recorded and names it not.
    d._default_launcher("q", "rid_o", rundir("rid_o"), chatter=5, report_formats=None,
                        human_channel="none", max_iterations=None, resume=False, overseer=True)
    assert "--overseer" in captured["argv"]
    d._default_launcher("q", "rid_o", rundir("rid_o"), chatter=5, report_formats=None,
                        human_channel="none", max_iterations=None, resume=True, overseer=True)
    assert "--overseer" not in captured["argv"]

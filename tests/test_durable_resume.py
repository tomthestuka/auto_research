"""Deterministic tests of `run_research_nohup`'s resume plumbing against a fake launcher: the
overwrite/resume guard, a dead backend re-launching under `--resume`, a crashed (`failed`) run
recovering, and the backend's argv adding `--resume`. Liveness is the run's lock and the end its
ledger's `run.end` (step 6b row L). The resume itself (the ledger as the
run's checkpoint) is `tests/test_orch_resume.py`'s and the units' own resume tests'.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from auto_research.graph import detached as d
from auto_research.graph.detached import (
    RunDied,
    resolve_run_id,
    run_research_nohup,
)
from tests.test_detached import _finished, _line, rundir  # noqa: F401 — the fixture, shared


# ── run_research_nohup resume plumbing (fake launcher) ────────────────────────

def test_overwrite_and_resume_mutually_exclusive():
    with pytest.raises(ValueError, match="mutually exclusive"):
        asyncio.run(run_research_nohup("q", overwrite=True, resume=True))


def test_dead_backend_plus_resume_relaunches(rundir):
    rid = resolve_run_id("q_resume"); rd = rundir(rid)
    _line(rd, "run.start", {})               # no lock held, no run.end → dead
    calls: list[dict] = []

    def _fake_launch(request, run_id, run_directory, **kw):
        calls.append(kw)
        _finished(run_directory, "resumed")
        return 4242

    run = asyncio.run(run_research_nohup("q_resume", resume=True, poll_s=0.01,
                                         _launcher=_fake_launch))
    assert run.verdict.rationale == "resumed"
    assert calls and calls[0].get("resume") is True    # re-launched under --resume


def test_dead_backend_without_resume_still_raises(rundir):
    rid = resolve_run_id("q_dead"); rd = rundir(rid)
    _line(rd, "run.start", {})               # dead: no lock held, no run.end
    with pytest.raises(RunDied):
        asyncio.run(run_research_nohup("q_dead", resume=False, poll_s=0.01,
                                       _launcher=lambda *a, **k: None))


def test_failed_result_plus_resume_recovers(rundir):
    rid = resolve_run_id("q_failed"); rd = rundir(rid)
    _line(rd, "run.end", {"status": "failed", "error": "boom"})
    calls: list[dict] = []

    def _fake_launch(request, run_id, run_directory, **kw):
        calls.append(kw)
        _finished(run_directory, "recovered")
        return 111

    run = asyncio.run(run_research_nohup("q_failed", resume=True, poll_s=0.01,
                                         _launcher=_fake_launch))
    assert run.verdict.rationale == "recovered"        # the failed run relaunched, its new end read
    assert calls[0].get("resume") is True


def test_the_backend_argv_adds_the_resume_flag():
    argv = d._backend_argv("q", "rid_r", chatter=5, report_formats=None, human_channel="none",
                           topology="team.yaml", resume=True, requested_by="python")
    # A resume runs on what its launch recorded: its argv names no request, topology or format.
    assert "--resume" in argv and "q" not in argv
    assert "--topology" not in argv
    argv = d._backend_argv("q", "rid_n", chatter=5, report_formats=None, human_channel="none",
                           topology=None, resume=False, requested_by="python")
    assert "--resume" not in argv and "q" in argv


def test_a_resume_its_backend_refuses_is_told_as_refused_not_as_the_earlier_end(rundir):
    """Review L-2: a stopped run re-launched under --resume whose backend refuses the resume (its own
    ``run.end`` refused, past the relaunch) raises ``RunDied`` naming the refusal, never the earlier stop."""
    rid = resolve_run_id("q_refused"); rd = rundir(rid)
    _line(rd, "run.end", {"status": "stopped", "error": "human /stop"})

    def _fake_launch(request, run_id, run_directory, **kw):
        _line(run_directory, "run.resume.refused", {"error": "the toolkit holds uncommitted edits"})
        _line(run_directory, "run.end", {"status": "refused", "error": "Resume refused: uncommitted edits"})
        return 7

    with pytest.raises(RunDied, match="the resume was refused: Resume refused: uncommitted edits"):
        asyncio.run(run_research_nohup("q_refused", resume=True, poll_s=0.01, _launcher=_fake_launch))


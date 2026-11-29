"""A coding link the run stopped in, restored at a resume (Phase 3 step 6 row K8; ruling 7; main's K8
rulings).

Quick, through the module API: a session reopened by ``merge_flow.build_authoring_session(reopen=)`` on a
real git checkout (its tree at the recorded base, its last submission applied, its coder told; a
submission that no longer applies left named; a base the branch never held refused), the adoption tail
(``AuthoringSession.adopt``) on a landed commit, the merge queue's adoption readers
(``merge_queue.on_branch``, ``commit_manifest``) and the readers a resume decides with, over ledger rows
shaped as production writes them (``units.pipeline``: ``stopped_links``, ``filed_chains``, the landing
state). The CLI kill points are ``tests/test_resume_e2e.py``'s (slow).
"""

from __future__ import annotations

import asyncio
import json
import subprocess

import pytest

from tests.test_merge_flow import _FakeClient, _coder_edits, _direct_session, _git, _toolkit_repo


def _out(repo, *args) -> str:
    return subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, text=True).stdout.strip()


def _ai_repo(tmp_path):
    repo = _toolkit_repo(tmp_path)
    (repo / "demo_utils" / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "demo_utils" / "tests" / ".gitkeep").write_text("")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "tests dir")
    _git(repo, "checkout", "-q", "-b", "ai")
    return repo


def _submitted(tmp_path, repo):
    """A session whose coder wrote its tool and submitted once (the snapshot taken), then closed as a
    crash leaves it; ``(its base, its link folder, the snapshot's patch)``."""
    session = _direct_session(tmp_path, repo)
    _coder_edits(session.worktree)
    assert asyncio.run(session.run_gate_step()).passed
    base, link_dir = session._base_ref, session._link_dir
    patch = link_dir / "submissions" / "fit_retbb_hss" / "submit_01.patch"
    assert patch.is_file()
    asyncio.run(session.aclose())
    return base, link_dir, patch


def test_a_reopened_link_sits_at_its_recorded_base_with_its_last_submission_and_its_coder_told(tmp_path):
    from auto_research.sandbox.merge_flow import Reopen

    repo = _ai_repo(tmp_path)
    base, _link_dir, patch = _submitted(tmp_path, repo)
    # Another link landed meanwhile: the tip moved past the recorded base.
    (repo / "README.md").write_text("moved\n")
    _git(repo, "commit", "-qam", "another link landed")
    assert _out(repo, "rev-parse", "ai") != base
    entry = {"index": 1, "gate_passed": True, "review_approved": False, "review_issues": ["test the empty case"]}
    session = _direct_session(tmp_path, repo, reopen=Reopen(base_ref=base, patch=patch, entry=entry))
    try:
        assert session._base_ref == base and _out(session.worktree, "rev-parse", "HEAD") == base
        assert (session.worktree / "demo_utils" / "lib" / "retbb.py").is_file()
        assert session.restored_submission == entry
        note = session.restored_note
        assert "ALREADY CONTAINS" in note and "test the empty case" in note and "passed the CI pipeline" in note
        # Its program has not started: whatever reaches it first carries its task with the note.
        client = _FakeClient()
        session._backend._client = client
        asyncio.run(session.connect())

        async def say() -> None:
            await session.send("Address the reviewer's issue.")
            await session._drive_task

        asyncio.run(say())
        (sent,) = client.queries
        assert sent.startswith(session.initial_message) and "Address the reviewer's issue." in sent
        assert sent.endswith(note)
    finally:
        asyncio.run(session.aclose())


def test_a_submission_that_no_longer_applies_leaves_the_tree_at_its_base_and_is_named(tmp_path):
    from auto_research.sandbox.merge_flow import Reopen

    repo = _ai_repo(tmp_path)
    base, link_dir, patch = _submitted(tmp_path, repo)
    broken = link_dir / "broken.patch"
    broken.write_text("diff --git a/nowhere b/nowhere\n--- a/nowhere\n+++ b/nowhere\n@@ -1 +1 @@\n-x\n+y\n")
    session = _direct_session(tmp_path, repo, reopen=Reopen(base_ref=base, patch=broken, entry={"index": 2}))
    try:
        assert not (session.worktree / "demo_utils" / "lib" / "retbb.py").exists()
        assert session.restored_submission["unapplied"] == str(broken)
        assert str(broken) in session.restored_note and "no longer applies" in session.restored_note
    finally:
        asyncio.run(session.aclose())


def test_a_base_the_authoring_branch_never_held_is_refused(tmp_path):
    from auto_research.sandbox.merge_flow import Reopen

    repo = _ai_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "elsewhere")
    (repo / "README.md").write_text("elsewhere\n")
    _git(repo, "commit", "-qam", "off the branch")
    stray = _out(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "ai")
    with pytest.raises(RuntimeError, match="is not on ai"):
        _direct_session(tmp_path, repo, reopen=Reopen(base_ref=stray))


def test_an_adopted_landing_is_recorded_as_the_sessions_commit_with_the_commit_tail(tmp_path):
    from auto_research.sandbox import merge_queue
    from auto_research.sandbox.merge_flow import Reopen

    repo = _ai_repo(tmp_path)
    landed = _direct_session(tmp_path, repo)
    _coder_edits(landed.worktree)
    gate = asyncio.run(landed.run_gate_step())
    asyncio.run(landed.run_review_step(gate))
    sha = asyncio.run(landed.commit("Add retbb"))
    asyncio.run(landed.aclose())
    assert merge_queue.on_branch(repo, "ai", sha)
    assert merge_queue.commit_manifest(repo, sha) == {"demo_utils/lib/retbb.py": "changed",
                                                      "demo_utils/tests/test_retbb.py": "changed"}

    events: list[tuple[str, dict]] = []

    class Ledger:
        async def record(self, team, event, **kwargs):
            events.append((event, kwargs.get("data") or {}))

    adopting = _direct_session(tmp_path, repo, reopen=Reopen(base_ref=sha), monitor=Ledger())
    try:
        asyncio.run(adopting.adopt(sha))
        assert adopting.last_commit_sha == sha and adopting.commits == [sha] and adopting._base_ref == sha
        assert ("commit", {"tool": "fit_retbb_hss", "commit_sha": sha, "branch": "ai", "adopted": True}) in [
            (e, {k: d.get(k) for k in ("tool", "commit_sha", "branch", "adopted")}) for e, d in events]
        assert not adopting.pending_changes()
    finally:
        asyncio.run(adopting.aclose())
    assert _out(repo, "rev-list", "--count", f"{sha}..ai") == "0"  # never landed again


def test_the_queue_readers_tell_a_landed_commit_and_a_deleted_file(tmp_path):
    from auto_research.sandbox import merge_queue

    repo = _ai_repo(tmp_path)
    base = _out(repo, "rev-parse", "ai")
    (repo / "README.md").unlink()
    (repo / "demo_utils" / "lib" / "new.py").write_text("X = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "change")
    sha = _out(repo, "rev-parse", "ai")
    assert merge_queue.commit_manifest(repo, sha) == {"README.md": "deleted", "demo_utils/lib/new.py": "changed"}
    _git(repo, "checkout", "-q", "-b", "side", base)
    (repo / "side.txt").write_text("s\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "side")
    side = _out(repo, "rev-parse", "side")
    assert merge_queue.on_branch(repo, "ai", sha) and merge_queue.on_branch(repo, "ai", base)
    assert not merge_queue.on_branch(repo, "ai", side)
    assert not merge_queue.on_branch(repo, "no-such-branch", sha)


# ── the readers a resume decides with, over ledger rows as production writes them ────────────


def _rows(*rows):
    return [{"sequence": i + 1, **row} for i, row in enumerate(rows)]


HOLDER, TURN = "analyst_lead", "analyst_lead#t1"


def _chain_call(call: str, tool: str = "author_chain", args: dict | None = None):
    return {"actor": HOLDER, "event": f"{HOLDER}.run_cycle.tool_call",
            "data": {"tool": tool, "tool_call_id": call, "args": json.dumps(args or {"first_link": {"n": call}})}}


def _result(call: str, error: bool, tool: str = "author_chain"):
    return {"actor": HOLDER, "event": f"{HOLDER}.run_cycle.tool_result",
            "data": {"tool": tool, "tool_call_id": call, "is_error": error}}


def _open(group: str, brief: str):
    return {"actor": HOLDER, "event": "pipeline.link.open",
            "data": {"group": group, "brief_id": brief, "toolkit": "research_toolkit", "coder": "c", "colead": "l"}}


def test_a_resume_reads_the_links_left_open_and_the_chains_filed():
    from auto_research.units.pipeline import _turn_ended, filed_chains, stopped_links

    start = {"actor": HOLDER, "event": "unit.turn.start", "data": {"turn": TURN}}
    rows = _rows(
        start,
        _chain_call("c1"), _result("c1", True),                   # refused: nothing filed
        _chain_call("c2"), _open("g/c2", "spec1"), _open("g/c2.2", "spec2"), _result("c2", False),
        {"actor": HOLDER, "event": "analyst.tool.authored", "data": {"brief_id": "spec1"}},
        _chain_call("c3"), _open("g/c3", "spec3"),               # the call the run stopped in, links opening
        _chain_call("c4"),                                       # stopped before filing anything
    )
    assert [d["group"] for d in stopped_links(rows, HOLDER, TURN)] == ["g/c2.2", "g/c3"]
    assert stopped_links(rows, HOLDER, TURN)[0]["sequence"] == 6
    assert [a["first_link"]["n"] for a in filed_chains(rows, HOLDER, TURN)] == ["c2", "c3"]
    assert not _turn_ended(rows, HOLDER, TURN)
    ended = rows + [{"sequence": 99, "actor": HOLDER, "event": "unit.turn.end", "data": {"turn": TURN}}]
    assert _turn_ended(ended, HOLDER, TURN)
    accepted = rows + [{"sequence": 99, "actor": HOLDER, "event": f"{HOLDER}.turn.accepted", "data": {"turn": TURN}}]
    assert _turn_ended(accepted, HOLDER, TURN)
    # Another turn's links are not this turn's.
    assert stopped_links(rows, HOLDER, "analyst_lead#t2") == []


def test_a_links_landing_state_is_its_last_landing_line():
    from auto_research.units.pipeline import _landing_state

    queue = {"event": "pipeline.land.queue", "data": {"verdict": {"approved": True}, "manifest_sha256": "m1"}}
    intent = {"event": "pipeline.land.intent", "data": {"sha": "abc"}}
    land = {"event": "pipeline.land", "data": {"sha": "abc"}}
    returned = {"event": "pipeline.land.returned", "data": {"reason": "conflict"}}
    gate = {"event": "gate.result", "data": {"passed": True}}
    assert _landing_state([gate]) == ("open", None, None)
    assert _landing_state([gate, queue]) == ("queued", None, queue["data"])
    assert _landing_state([queue, intent]) == ("intent", "abc", queue["data"])
    assert _landing_state([queue, intent, land]) == ("intent", "abc", queue["data"])
    assert _landing_state([queue, returned]) == ("open", None, None)
    # A failed fast-forward (an intent, then the change submitted again): the later queue line decides.
    assert _landing_state([queue, intent, queue]) == ("queued", None, queue["data"])

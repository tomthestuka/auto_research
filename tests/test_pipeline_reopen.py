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

from tests.test_merge_flow import _coder_edits, _direct_session, _git, _toolkit_repo
from tests.doubles import RecordingClaudeClient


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
        client = RecordingClaudeClient()
        session._backend._client = client
        asyncio.run(session.connect())

        async def say() -> None:
            await session.send("Address the reviewer's issue.")
            await session._drive_task

        asyncio.run(say())
        (sent,) = client.queries
        # Its task, the text, then the note; the coder's turn first moves the tree onto the moved tip
        # (row K7's refresh at a coder turn's start), and says so ahead of them.
        assert session.initial_message in sent and "Address the reviewer's issue." in sent
        assert sent.index(session.initial_message) < sent.index("Address the reviewer's issue.")
        assert sent.endswith(note) and "The authoring branch moved" in sent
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
            "data": {"tool": tool, "tool_call_id": call, "args": json.dumps(args or {"links": [{"n": call}]})}}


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
    assert [a["links"][0]["n"] for a in filed_chains(rows, HOLDER, TURN)] == ["c2", "c3"]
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


# ── review K8 fixes ─────────────────────────────────────────────────────────────────────────


class _Ledger:
    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    async def record(self, team, event, **kwargs):
        self.events.append((event, kwargs.get("data") or {}))


def test_a_filing_line_gives_a_kept_turns_briefs_their_filed_ids():
    """Review K8-5: a turn resumed after an earlier one filed spec1 and spec2 files from spec3; its filing
    line says so, so the restore files the brief again as spec3, not over spec1."""
    from auto_research.units.pipeline import FILING_EVENT, filed_chain_calls

    start = {"actor": HOLDER, "event": "unit.turn.start", "data": {"turn": TURN}}
    filing = {"actor": HOLDER, "event": FILING_EVENT, "data": {"call": "c9", "first": 3}}
    rows = _rows(start, filing, _chain_call("c9"), _open("g/c9", "spec3"))
    assert filed_chain_calls(rows, HOLDER, TURN) == [({"links": [{"n": "c9"}]}, 3)]


def test_a_landing_that_ends_without_landing_writes_its_failed_line_and_leaves_the_queue(tmp_path, monkeypatch):
    """Review K8-8: a refused fast-forward lands nothing, gives nothing back to the coder, and writes
    ``pipeline.land.failed``, so a resume never lands the change on that older approval."""
    from auto_research.sandbox import merge_queue
    from auto_research.units.pipeline import _landing_state

    repo = _ai_repo(tmp_path)
    ledger = _Ledger()
    session = _direct_session(tmp_path, repo, monitor=ledger)
    _coder_edits(session.worktree)
    gate = asyncio.run(session.run_gate_step())
    asyncio.run(session.run_review_step(gate))

    def refuse(root, sha):
        raise RuntimeError("Not possible to fast-forward")

    monkeypatch.setattr(merge_queue, "fast_forward", refuse)
    with pytest.raises(RuntimeError, match="could not fast-forward"):
        asyncio.run(session.commit("Add retbb"))
    asyncio.run(session.aclose())
    names = [e for e, _ in ledger.events]
    assert names.index("pipeline.land.queue") < names.index("pipeline.land.intent") < names.index("pipeline.land.failed")
    assert _landing_state([{"event": e, "data": d} for e, d in ledger.events])[0] == "open"


def test_a_landing_whose_intent_line_was_lost_is_found_by_its_trailers(tmp_path):
    """Main's K8 ruling 12: the landed commit names its run and link in its trailers."""
    from auto_research.sandbox import merge_queue

    repo = _ai_repo(tmp_path)
    base = _out(repo, "rev-parse", "ai")
    session = _direct_session(tmp_path, repo)
    _coder_edits(session.worktree)
    gate = asyncio.run(session.run_gate_step())
    asyncio.run(session.run_review_step(gate))
    sha = asyncio.run(session.commit("Add retbb"))
    run, link = session.run_id, session.link
    asyncio.run(session.aclose())
    assert merge_queue.landed_by_trailers(repo, "ai", run=run, link=link, since=base) == sha
    assert merge_queue.landed_by_trailers(repo, "ai", run=run, link="another_link", since=base) is None
    assert merge_queue.landed_by_trailers(repo, "ai", run="another-run", link=link, since=base) is None
    assert merge_queue.landed_by_trailers(repo, "ai", run=run, link=link, since=sha) is None


def test_a_re_landing_given_back_leaves_the_submissions_it_found(tmp_path):
    """Review K8-3: the submission the run stopped in is charged when it lands at the restart; a landing
    given back (a conflict on the moved base) refunds that charge, never one the coder had spent."""
    from types import SimpleNamespace

    from auto_research.units.pipeline import Chain

    repo = _ai_repo(tmp_path)
    session = _direct_session(tmp_path, repo)
    (session.worktree / "README.md").write_text("the coder's\n")
    gate = asyncio.run(session.run_gate_step())
    asyncio.run(session.run_review_step(gate))
    (repo / "README.md").write_text("another link's\n")  # the base moves under a conflicting landing
    _git(repo, "commit", "-qam", "another link landed")
    session.submits_used = 2
    chain = Chain(lead=SimpleNamespace(run_control=None))
    queued = {"verdict": {"approved": True, "rationale": "ok", "issues": [], "commit_summary": "x"},
              "manifest_sha256": None, "patch_id": session.reviewed_patch_id}
    try:
        landed, why = asyncio.run(chain._land_again(session, queued))
        assert landed is None and "does not apply onto it cleanly" in why
        assert session.submits_used == 2
    finally:
        asyncio.run(session.aclose())


def test_a_reopened_links_mark_falls_back_to_its_compaction_record_or_to_no_cut():
    """Main's K8 ruling 9: the opening answer gone, the mark is the last compaction record (the live
    re-anchor), else 0, where no cut applies."""
    from types import SimpleNamespace

    from auto_research.harness.context import COMPACTION_HEAD
    from auto_research.models import ModelMessage
    from auto_research.units.pipeline import Chain

    messages = [ModelMessage(role="system", content="s"), ModelMessage(role="user", content="task")]
    chain = Chain(lead=SimpleNamespace(run_control=None), messages=messages)
    assert chain._opening_mark([], HOLDER, 5) == 0
    messages.append(ModelMessage(role="user", content=f"{COMPACTION_HEAD}\nthe record"))
    assert chain._opening_mark([], HOLDER, 5) == 2


def test_a_restored_note_names_the_work_saved_after_the_last_submission():
    """Main's K8 ruling 13: the prune's patch of the tree is named to the reopened coder."""
    from auto_research.sandbox.merge_flow import _restored_note

    assert "after that point is saved as a patch at /p/pruned_x_1.patch" in _restored_note(
        {"index": 2, "gate_passed": True, "pruned": "/p/pruned_x_1.patch"})
    none_submitted = _restored_note({"index": None, "pruned": "/p/pruned_x_1.patch"})
    assert "before its first submission" in none_submitted and "/p/pruned_x_1.patch" in none_submitted

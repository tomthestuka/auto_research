"""Row K2 (Phase 3 step 6): parallel authoring sessions land on one toolkit through the merge queue.

Each session is built by production's ``merge_flow.build_authoring_session`` on the authoring branch:
its own worktree (``authoring/<toolkit>/<link>/tree``) on its own branch (``ar/<run>/<link>``). Each is
submitted through the lead's production tool, ``react.execute_submit``: the real CI pipeline
(``gate.run_gate``, only its pytest process answered by a stand-in that passes), the real review hook
(``review.make_review_hook``) and the real landing (``merge_queue.land``: the toolkit's ``flock``, the
re-application onto a moved base, ``approve_edit`` with its trailers, the root checkout's
fast-forward). Faked: the co-lead's model (its verdict) and the coder process (its edit is written
into its tree, as the author would; its instructions are recorded).
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from auto_research import toolkit_contract
from auto_research.schemas import ToolReviewVerdict, ToolSpec
from tests.fixtures import toolkit as fixture
from tests.test_toolkits_per_unit import _contract, _entry, build_mini, configure  # noqa: F401 (fixture)

KIT, PKG, ENV = "beta_toolkit", "beta_utils", "beta"
MANIFEST = f"{PKG}/skills/__init__.py"
HEADER = "TOOL_MANIFEST: dict = {\n"


@pytest.fixture
def kit(tmp_path, configure, monkeypatch):  # noqa: F811 — the fixture imported above
    """One toolkit declared (``beta_toolkit``, one package, ``count_words`` committed on the authoring
    branch), the runtime dir (the landing locks) under ``tmp_path``."""
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    root = build_mini(tmp_path / "kit", toolkit=KIT, package=PKG, env=ENV)
    (root / PKG / "tests").mkdir()
    (root / PKG / "tests" / "__init__.py").write_text("", encoding="utf-8")
    fixture.git(root, "add", "-A")
    fixture.git(root, "commit", "-qm", "the package's tests folder")
    configure(_contract(KIT, root, PKG, ENV))
    return root


def _spec(tool: str) -> ToolSpec:
    return ToolSpec(
        science_context="Counts of a text file.", expected_behavior=f"{tool}(path) -> stdout",
        proposed_tool_name=tool, target_domain=PKG, disposition="extend_existing",
        arguments=[{"name": "path", "kind": "path"}], returns=[{"key": "stdout"}],
        validation_data=[{"store": "db", "bucket": "data", "key": "k/s/a.txt", "version_id": "v1"}],
    )


def _tool_test(tool: str, fn: str) -> str:
    return (f"from {PKG}.lib.words import {fn}\n\n\n"
            f"def test_{tool}_counts(tmp_path):\n"
            '    path = tmp_path / "t.txt"\n'
            '    path.write_text("a b\\nc\\n", encoding="utf-8")\n'
            f'    assert "stdout" in {fn}(str(path))\n')


def write_tool(tree: Path, tool: str, fn: str, *, where: str, comment: str = "") -> None:
    """The coder's edit in its own tree: ``tool`` published (its manifest entry placed at the ``top``
    of the dict or the ``bottom``), with its test; ``comment`` a first line of the manifest file."""
    manifest = tree / MANIFEST
    text = manifest.read_text(encoding="utf-8")
    entry = _entry(KIT, PKG, tool, fn)
    text = (text.replace(HEADER, HEADER + entry, 1) if where == "top"
            else text[: text.rindex("}")] + entry + "}\n")
    manifest.write_text(comment + text, encoding="utf-8")
    (tree / PKG / "tests" / f"test_{tool}.py").write_text(_tool_test(tool, fn), encoding="utf-8")


async def _pass_runner(worktree, test_paths, **_kwargs):
    """The CI pipeline's pytest process, outside the code under test: the tests pass, twice alike."""
    from auto_research.schemas.merge import CheckResult

    return {"results": [CheckResult(name="layer_b.pytest", layer="B", passed=True)], "deterministic": True}


class _Colead:
    """The co-lead's model, outside the code under test: approves (or follows ``verdicts``), keeping
    the diff of every review it gives."""

    config = SimpleNamespace(provider="openai", model="stand-in")

    def __init__(self, verdicts: list[bool] | None = None) -> None:
        self.diffs: list[str] = []
        self.verdicts = list(verdicts or [])

    async def call(self, messages, **_kwargs):
        """One review: the diff its task shows kept, its verdict written and filed in one batch (row C1:
        the co-lead is a unit, ``units.colead``; this is its model)."""
        import json

        from auto_research.models import ModelResponse
        from auto_research.models.types import ToolCall
        from tests.invariants.drivers import verdict_document

        task = json.loads(next(m.content for m in messages if m.role == "user"))
        self.diffs.append(task["diff"])
        approved = self.verdicts.pop(0) if self.verdicts else True
        name = task["tool_spec"]["proposed_tool_name"]
        document = verdict_document(approved, issues=[] if approved else ["the merged manifest needs a look"],
                                    rationale="the test checks the count",
                                    commit_summary=f"Add {name}" if approved else "")
        return ModelResponse(stop="tool_use", tool_calls=[
            ToolCall(id=f"w{len(self.diffs)}", name="write_report", arguments={"content": document}),
            ToolCall(id=f"e{len(self.diffs)}", name="turn_end", arguments={"summary": "filed"})])


def _colead_unit(model):
    """The co-lead unit (``units.colead``) on the model ``model``."""
    from auto_research.units.colead import AnalystColeadAgent

    return AnalystColeadAgent(model=model)


class _Coder:
    """The author process's client (``sdk_client_factory``), outside the code under test: it records
    each instruction and the tree it was given, and applies ``on_turn(tree)`` per turn."""

    def __init__(self, options, on_turn=None) -> None:
        self.tree = Path(options.cwd)
        self.options = options
        self.instructions: list[str] = []
        self.on_turn = on_turn

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    async def interrupt(self) -> None:
        return None

    async def query(self, message: str, session_id: str = "default") -> None:
        self.instructions.append(message)
        if self.on_turn is not None:
            self.on_turn(self.tree)

    async def receive_response(self):
        from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

        yield AssistantMessage(content=[TextBlock(text="Done.")], model="fake")
        yield ResultMessage(subtype="success", duration_ms=0, duration_api_ms=0, is_error=False,
                            num_turns=1, session_id="scripted", total_cost_usd=0.0)


class Session(SimpleNamespace):
    """A built session and what observes it: its co-lead, its coder client, its CI runs."""


def open_session(root: Path, tmp_path: Path, tool: str, *, colead: _Colead | None = None,
                 on_turn=None, run: str = "r1") -> Session:
    """A session on the authoring branch, built as a run builds one (``build_authoring_session``
    with the run's authoring folder and the authoring branch), its CI runs counted."""
    from auto_research.sandbox.gate import run_gate
    from auto_research.sandbox.merge_flow import build_authoring_session
    from tests.test_merge_flow import _coder_member

    target = toolkit_contract.toolkit_named(KIT)
    seen = Session(colead=colead or _Colead(), coder=None, ci=[])

    async def ci(worktree, spec):
        report = await run_gate(worktree, spec, target=target, test_runner=_pass_runner)
        seen.ci.append(report)
        return report

    def client(options):
        seen.coder = _Coder(options, on_turn)
        return seen.coder

    seen.session = build_authoring_session(
        _spec(tool), target=target, lead=object(), toolkit_root=root,
        worktree_base=tmp_path / "runtime" / "runs" / run / "authoring", direct_branch=fixture.BRANCH,
        coder=_coder_member("stand-in"), colead=_colead_unit(seen.colead), run_gate=ci, sdk_client_factory=client,
    )
    return seen


def submit(seen: Session):
    """The lead's ``submit_for_review`` on this session (production's tool body), then the coder turn
    it may have started, in one event loop."""
    from auto_research.agents.react import execute_submit

    async def go():
        out = await execute_submit(seen.session)
        await _settle(seen.session)
        return out

    return asyncio.run(go())


def _tip(root: Path) -> str:
    return fixture.git(root, "rev-parse", fixture.BRANCH).strip()


def _session_branches(root: Path) -> list[str]:
    return fixture.git(root, "for-each-ref", "--format=%(refname:short)", "refs/heads/ar/").split()


def _assert_only_fast_forwards(root: Path, landed: list[str]) -> None:
    """The authoring branch moved only by fast-forwards of the root checkout, through ``landed`` in
    order, each one's parent the previous tip (linear history, one commit per tool)."""
    reflog = fixture.git(root, "reflog", "show", "--format=%H %gs", fixture.BRANCH).strip().splitlines()
    moves = [line.split(" ", 1) for line in reflog[:-1]][::-1]  # oldest first, the branch's creation dropped
    moves = [m for m in moves if not m[1].startswith("commit")]  # the fixture's own setup commits
    assert [sha for sha, _ in moves] == landed, reflog
    assert all("Fast-forward" in why for _, why in moves), reflog
    for sha in landed:
        assert len(fixture.git(root, "rev-list", "--parents", "-n1", sha).split()) == 2  # one parent


def test_two_sessions_on_one_toolkit_land_in_order_and_a_moved_base_reruns_the_ci(kit, tmp_path):
    """Two sessions opened off the same tip: the first lands by fast-forward; the second finds the
    branch moved, re-applies its change onto the new tip, runs the CI pipeline again there and,
    its patch id unchanged, lands without a second review; the root checkout only fast-forwarded,
    each session's worktree and branch gone at close, the commit's trailers binding the verdict."""
    from auto_research.sandbox.merge_queue import trailers_of, verdict_sha256

    b0 = _tip(kit)
    first = open_session(kit, tmp_path, "count_lines")
    second = open_session(kit, tmp_path, "count_text")
    assert first.session.worktree != second.session.worktree
    assert first.session.worktree.parent.parent.name == KIT and first.session.link_branch == "ar/r1/count_lines"
    write_tool(first.session.worktree, "count_lines", "count_lines", where="top")
    write_tool(second.session.worktree, "count_text", "count_words", where="bottom")
    assert fixture.git(kit, "status", "--porcelain").strip() == ""  # no coder writes the root checkout

    out1 = submit(first)
    assert "COMMITTED count_lines" in out1.text, out1.text
    sha1 = _tip(kit)
    assert sha1 != b0 and len(first.ci) == 1 and len(first.colead.diffs) == 1

    out2 = submit(second)
    assert "COMMITTED count_text" in out2.text, out2.text
    sha2 = _tip(kit)
    assert fixture.git(kit, "rev-parse", f"{sha2}~1").strip() == sha1
    # The base moved: the CI pipeline ran again, at the new tip; the patch id held, so no second review.
    assert len(second.ci) == 2 and second.ci[0].base == b0 and second.ci[1].base == sha1
    assert len(second.colead.diffs) == 1
    assert second.session.submits_used == 1
    # Both tools are on the branch, in the root checkout's own tree.
    text = (kit / MANIFEST).read_text(encoding="utf-8")
    assert f"{KIT}.{PKG}.count_lines" in text and f"{KIT}.{PKG}.count_text" in text
    _assert_only_fast_forwards(kit, [sha1, sha2])
    # The trailers name the brief, the CI report, the co-lead's member and its verdict.
    trailers = trailers_of(kit, sha2)
    assert trailers["AR-Tool"] == "count_text" and trailers["AR-Link"] == "count_text"
    assert trailers["AR-Run"] == "r1" and trailers["AR-Colead"] == "openai/stand-in"
    assert trailers["AR-Gate-Report"] == second.ci[1].report_hash
    assert trailers["AR-Verdict"] == verdict_sha256(second.session.last_review)
    assert trailers["AR-Patch-Id"] == second.session.reviewed_patch_id != ""
    # Closed: each session's worktree and branch are gone; only the authoring branch remains.
    for seen in (first, second):
        asyncio.run(seen.session.aclose())
        assert not seen.session.worktree.exists()
    assert _session_branches(kit) == []
    assert len(fixture.git(kit, "worktree", "list").strip().splitlines()) == 1


@pytest.mark.parametrize("approves", [True, False], ids=["re-approved", "re-rejected"])
def test_a_rebased_change_whose_patch_changed_is_reviewed_again(kit, tmp_path, approves):
    """The first session also puts a line above the manifest; the second's change re-applies cleanly
    but its patch now reads that line as context: a different patch id, so the co-lead is asked
    again before anything lands. Approving, it lands; rejecting, nothing lands, the submission is not
    counted and the coder is handed the co-lead's issues."""
    first = open_session(kit, tmp_path, "count_lines")
    second = open_session(kit, tmp_path, "count_text", colead=_Colead([True, approves]))
    write_tool(first.session.worktree, "count_lines", "count_lines", where="bottom",
               comment="# The beta toolkit's published tools.\n")
    write_tool(second.session.worktree, "count_text", "count_words", where="top")
    assert "COMMITTED" in submit(first).text
    sha1 = _tip(kit)
    out = submit(second)
    assert len(second.ci) == 2 and len(second.colead.diffs) == 2  # CI and the co-lead again, at the new base
    assert second.session._base_ref != sha1 if approves else second.session._base_ref == sha1
    if approves:
        assert "COMMITTED count_text" in out.text, out.text
        assert second.session.submits_used == 1
        _assert_only_fast_forwards(kit, [sha1, _tip(kit)])
        return
    assert out.is_error and "Not committed" in out.text and "co-lead rejected it" in out.text, out.text
    assert _tip(kit) == sha1 and second.session.submits_used == 0
    assert any("REJECTED" in i and "merged manifest" in i for i in second.coder.instructions)


async def _settle(session) -> None:
    """Wait for the coder turn a returned landing started."""
    while session.drive_status == "working":
        await session.wait_for_event(5.0)


def test_a_conflict_returns_the_session_to_its_coder_spending_no_submission(kit, tmp_path):
    """Both sessions add their entry at the bottom of the manifest: the second's change conflicts
    with the landed first. Nothing lands; the tree sits on the new tip with the conflict marked; the
    coder is handed the conflict as its next turn; the submission is refunded (no credit is ever
    spent by a landing: credits are spent when a link opens). After the coder resolves it, the next
    submission lands."""
    first = open_session(kit, tmp_path, "count_lines")
    found: list[str] = []

    def resolve(tree: Path) -> None:
        """The coder's turn: it reads the conflicted file, then keeps both tools (the new base's
        manifest with its own entry added)."""
        found.append((tree / MANIFEST).read_text(encoding="utf-8"))
        (tree / MANIFEST).write_text(fixture.git(tree, "show", f"HEAD:{MANIFEST}"), encoding="utf-8")
        write_tool(tree, "count_text", "count_words", where="bottom")

    second = open_session(kit, tmp_path, "count_text", on_turn=resolve)
    write_tool(first.session.worktree, "count_lines", "count_lines", where="bottom")
    write_tool(second.session.worktree, "count_text", "count_words", where="bottom")
    assert "COMMITTED" in submit(first).text
    sha1 = _tip(kit)
    session = second.session
    state: dict = {}

    async def go():
        from auto_research.agents.react import execute_submit

        out = await execute_submit(session)
        state.update(submits=session.submits_used, gate=session.last_gate, review=session.last_review,
                     base=session._base_ref, head=fixture.git(session.worktree, "rev-parse", "HEAD").strip(),
                     ci=len(second.ci), reviews=len(second.colead.diffs))
        await _settle(session)
        return out, await execute_submit(session)

    out, again = asyncio.run(go())
    assert out.is_error and "Not committed" in out.text and "does not apply onto it cleanly" in out.text, out.text
    assert MANIFEST in out.text and "not counted" in out.text
    # Nothing landed: the submission refunded, the old verdicts dropped, the tree on the new tip.
    assert state == {"submits": 0, "gate": None, "review": None, "base": sha1, "head": sha1, "ci": 1,
                     "reviews": 1}
    # The coder got the conflict, naming the file, and its tree held the conflict marked.
    instruction = second.coder.instructions[0]
    assert "conflict markers" in instruction and MANIFEST in instruction
    assert len(found) == 1 and "<<<<<<<" in found[0] and ">>>>>>>" in found[0]
    # Resolved, the next submission lands, counted as the first.
    assert "COMMITTED count_text" in again.text, again.text
    assert session.submits_used == 1
    _assert_only_fast_forwards(kit, [sha1, _tip(kit)])


def test_a_change_git_refuses_whole_keeps_every_part_and_names_the_saved_patch(kit, tmp_path):
    """The first session deletes a file the second one edits: ``git apply --3way`` refuses the second
    change whole. Its other files still land in the tree at the new tip, the refused file is named
    to the coder, and the whole change is saved in the link folder; nothing lands, nothing counted."""
    readme = f"{PKG}/README.md"
    first = open_session(kit, tmp_path, "count_lines")
    second = open_session(kit, tmp_path, "count_text")
    write_tool(first.session.worktree, "count_lines", "count_lines", where="top")
    (first.session.worktree / readme).unlink()
    write_tool(second.session.worktree, "count_text", "count_words", where="bottom")
    (second.session.worktree / readme).write_text("# beta_utils\n\nCounts words and text.\n", encoding="utf-8")
    assert "COMMITTED" in submit(first).text
    sha1 = _tip(kit)
    out = submit(second)
    session = second.session
    assert out.is_error and "does not apply onto it cleanly" in out.text and readme in out.text, out.text
    assert _tip(kit) == sha1 and session.submits_used == 0 and session._base_ref == sha1
    # The parts that applied are in the tree at the new tip; the refused one is named with the patch.
    assert (session.worktree / PKG / "tests" / "test_count_text.py").is_file()
    assert f"{KIT}.{PKG}.count_text" in (session.worktree / MANIFEST).read_text(encoding="utf-8")
    saved = list(session._link_dir.glob("landing_*.patch"))
    assert len(saved) == 1 and "Counts words and text." in saved[0].read_text(encoding="utf-8")
    instruction = second.coder.instructions[0]
    assert readme in instruction and str(saved[0]) in instruction and ".rej" in instruction


def test_an_account_wide_failure_of_the_landings_review_stops_the_submission(kit, tmp_path):
    """The base moved and the patch changed, so the co-lead is asked again; its model call fails for
    the whole account (an auth refusal): the submit raises it, as a run incident, rather than telling
    the lead to submit again."""
    from auto_research.harness.loop import ModelCallFailed

    class Refused(Exception):
        status_code = 401

    class FailingColead(_Colead):
        async def call(self, messages, **kwargs):
            if self.diffs:
                raise Refused("401")
            return await super().call(messages, **kwargs)

    first = open_session(kit, tmp_path, "count_lines")
    second = open_session(kit, tmp_path, "count_text", colead=FailingColead())
    write_tool(first.session.worktree, "count_lines", "count_lines", where="bottom",
               comment="# The beta toolkit's published tools.\n")
    write_tool(second.session.worktree, "count_text", "count_words", where="top")
    assert "COMMITTED" in submit(first).text
    with pytest.raises(ModelCallFailed) as raised:
        submit(second)
    assert raised.value.account_wide


def test_a_lock_held_by_a_killed_process_does_not_block_a_landing(kit, tmp_path):
    """Another process holds the toolkit's landing lock: the landing waits for it; once that process is
    killed (SIGKILL: it releases nothing itself) the kernel frees the lock and the landing goes on."""
    from auto_research.sandbox.merge_queue import lock_path

    seen = open_session(kit, tmp_path, "count_lines")
    write_tool(seen.session.worktree, "count_lines", "count_lines", where="top")
    path = lock_path(KIT)
    path.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [sys.executable, "-c", "import fcntl, os, sys, time\n"
         f"fd = os.open({str(path)!r}, os.O_RDWR | os.O_CREAT)\n"
         "fcntl.flock(fd, fcntl.LOCK_EX)\nprint('held', flush=True)\ntime.sleep(600)\n"],
        stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        b0 = _tip(kit)

        async def go():
            from auto_research.agents.react import execute_submit

            task = asyncio.ensure_future(execute_submit(seen.session))
            await asyncio.sleep(1.5)
            waited = not task.done() and _tip(kit) == b0
            os.kill(holder.pid, signal.SIGKILL)
            return waited, await asyncio.wait_for(task, 60)

        waited, out = asyncio.run(go())
    finally:
        holder.kill()
        holder.wait()
    assert waited, "the landing did not wait for the lock another process held"
    assert "COMMITTED count_lines" in out.text, out.text
    assert _tip(kit) != b0


def test_the_launch_prunes_the_sessions_of_a_run_no_longer_running(kit, tmp_path):
    """A session left open by a run whose process is gone (its record names a dead pid): the launch
    (``graph.runtime._prune_dead_sessions``) removes its worktree and branch, its uncommitted work
    saved as a patch in its link folder; a session of a run with no record here is left alone."""
    import json
    import socket

    from auto_research.graph.runtime import _prune_dead_sessions
    from auto_research.sandbox.workspace import ledger_dir

    dead = open_session(kit, tmp_path, "count_lines", run="deadrun")
    alive = open_session(kit, tmp_path, "count_text", run="unknownrun")
    write_tool(dead.session.worktree, "count_lines", "count_lines", where="top")
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    record = ledger_dir("deadrun") / "runtime.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"host": socket.gethostname(), "pid": gone.pid, "create_time": 1}))

    pruned = _prune_dead_sessions("thisrun")
    assert [(name, entry.branch) for name, entry in pruned] == [(KIT, "ar/deadrun/count_lines")]
    (_, entry), = pruned
    assert not dead.session.worktree.exists() and entry.patch is not None
    assert "count_lines" in Path(entry.patch).read_text(encoding="utf-8")
    assert Path(entry.patch).parent == dead.session.worktree.parent  # the link folder, kept
    assert alive.session.worktree.is_dir()
    assert _session_branches(kit) == ["ar/unknownrun/count_text"]
    assert fixture.git(kit, "status", "--porcelain").strip() == ""


def test_the_coders_jail_reads_its_worktrees_git_dir_and_writes_none_of_it(kit, tmp_path):
    """``jail.coder_policy`` over a session's tree: the tree writable, its ``.git`` pointer, its git dir
    and the repository's common dir read-only."""
    from auto_research.sandbox.jail import coder_policy

    seen = open_session(kit, tmp_path, "count_lines")
    tree = seen.session.worktree
    policy = coder_policy(label="k2-test", extra_rw=(str(tree.parent), str(tree)))
    gitdir = Path((tree / ".git").read_text(encoding="utf-8").split(":", 1)[1].strip()).resolve()
    assert str(tree) in policy.rw and str(tree / ".git") in policy.ro
    assert str(gitdir) in policy.ro and str((kit / ".git").resolve()) in policy.ro
    assert not any(Path(entry).resolve() in (gitdir, (kit / ".git").resolve()) for entry in policy.rw)

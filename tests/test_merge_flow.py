"""Deterministic tests for the Phase-2 tool-authoring harness (merge_flow.propose_and_pr).

The bounded rework loop is exercised with injected fakes — a fake SDK client, a fake
analyst lead, and stub gate/review hooks — so no live LLM or git is involved.
"""

import asyncio
import subprocess

from auto_research.run_control import RunControl
from auto_research.sandbox import jail
import pathlib
import types

import pytest

from auto_research.sandbox.merge_flow import (
    HumanInputRequired,
    _build_structure_context,
    _make_ask_human_handler,
    _make_ask_lead_handler,
    build_authoring_session,
    propose_and_pr,
)
from auto_research.schemas import GATE_JOBS, GateJob, GateReport, ToolReviewVerdict, ToolSpec
from auto_research.toolkit_contract import pipeline_toolkit

#: Every job of the gate's pipeline passed: what a passing gate report lists (``GateReport`` refuses a
#: pass without them).
_PASSING_JOBS = [GateJob(name=job, status="pass") for job in GATE_JOBS]


def _coder_member(model: str):
    """A stand-in author member, so the flow needs no configured ``coder`` role to be exercised."""
    from auto_research.models.types import RoleModelConfig

    return RoleModelConfig(
        name="test_coder", provider="anthropic", harness="claude-agent-sdk", model=model
    )


def _spec():
    return ToolSpec(
        science_context="need retBB",
        expected_behavior="add_retbb(indices)",
        proposed_tool_name="fit_retbb_hss",
        target_domain="xspec_utils",
        disposition="extend_existing",
        validation_data=[{"store": "db", "bucket": "data", "key": "k/s/a.dat", "version_id": "v1"}],
        arguments=[{"name": "indices", "kind": "parameter"}], returns=[{"key": "fit"}],
    )


class _FakeClient:
    """Minimal stand-in for ClaudeSDKClient — records the turns it is driven with."""

    def __init__(self):
        self.queries: list[str] = []
        self.connected = False

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def query(self, message, session_id="default"):
        self.queries.append(message)

    async def receive_response(self):
        for _ in ():  # empty async generator — the author "does its work" silently
            yield _


class _FakeLead:
    def __init__(self):
        self.messages: list[str] = []

    async def clarify_for_author(self, message, *, kind="clarify_code"):
        self.messages.append(message)
        return f"lead-answer:{message}"


async def _pass_gate(worktree, spec):
    # Default gate for the loop-orchestration tests: the real gate (gate.run_gate) needs
    # a git worktree + science stack — out of scope here, covered by tests/test_gate.py.
    # Tests exercising gate behaviour inject their own run_gate, overriding this default.
    return GateReport(passed=True, jobs=_PASSING_JOBS)


async def _pass_review(worktree, spec, gate):
    # Default review for the loop-orchestration tests: the real co-lead review
    # (review.make_review_hook) needs a worktree + a live GPT call — out of scope here,
    # covered by tests/test_review.py. Tests exercising review behaviour inject their own.
    return ToolReviewVerdict(approved=True, rationale="ok")


class _RecordingApproveEdit:
    """Fake ``approve_edit`` seam — records the commit subject, returns a fixed sha. The
    real git commit is covered by ``test_approve_edit_*`` below (throwaway repo)."""

    def __init__(self, sha="fakesha123"):
        self.sha = sha
        self.messages: list[str] = []

    def __call__(self, worktree, *, message, **_judged):
        self.messages.append(message)
        return self.sha


def _run(spec, **kwargs):
    client = _FakeClient()
    kwargs.setdefault("lead", _FakeLead())
    kwargs.setdefault("coder", _coder_member("fake-model"))
    kwargs.setdefault("run_gate", _pass_gate)
    kwargs.setdefault("run_review", _pass_review)
    kwargs.setdefault("worktree_factory", lambda root, base, branch: base / branch.replace("/", "_"))
    kwargs.setdefault("sdk_client_factory", lambda options: client)
    kwargs.setdefault("approve_edit", _RecordingApproveEdit())
    result = asyncio.run(propose_and_pr(spec, **kwargs))
    return result, client


class _RecordingMonitor:
    """Captures monitor.record() calls for assertion (async-compatible)."""

    def __init__(self):
        self.events: list[dict] = []

    async def record(self, team, event, *, level, summary, actor=None, data=None):
        self.events.append({"team": team, "event": event, "level": level, "data": data or {}})
        return None

    def of(self, name):
        return [e for e in self.events if e["event"] == name]


def test_structure_context_states_absolute_cwd_and_paths(tmp_path):
    """The author's structure context must name its cwd and print template paths absolute
    (todo #2) so it never guesses the toolkit root. ``workdir`` is the actual checkout it
    edits (toolkit_root in direct mode, the worktree otherwise)."""
    pkg = tmp_path / "xspec_utils"
    (pkg / "skills").mkdir(parents=True)
    (pkg / "lib").mkdir()
    (pkg / "__init__.py").write_text("# init\n")
    (pkg / "skills" / "__init__.py").write_text("TOOL_MANIFEST = {}\n")
    lib_file = pkg / "lib" / "xspec_help.py"
    lib_file.write_text("def load_data(): ...\n")

    ctx = _build_structure_context(tmp_path, pipeline_toolkit())

    # The cwd is stated up front, as an absolute path the author can use verbatim.
    assert f"Working directory (your cwd): {tmp_path}" in ctx
    # The template layout lists ABSOLUTE paths (not bare relative ones).
    assert str(lib_file) in ctx
    # Every listed template line sits under the absolute workdir.
    for line in ctx.splitlines():
        if line.endswith(".py") and "/" in line and not line.startswith("#"):
            assert line.startswith(str(tmp_path)), line
    # Step 0b: a tool names records, never a store's location, so the seed lists no store folder.
    assert "observation" not in ctx.lower()


def test_the_coder_seed_names_the_data_sets_the_ci_pipeline_provides(tmp_path, monkeypatch):
    """The coder learns each data set a ``data("<name>")`` test can name, and the variable it reads,
    from its seed (W6) rather than from a failed submission; a configured folder that is absent is
    not offered."""
    from auto_research.sandbox import gate

    rows = tmp_path / "rows"
    rows.mkdir()
    monkeypatch.setattr(gate, "_orchestration_config", lambda: {
        "test_data": {"demo_rows": str(rows), "gone": str(tmp_path / "absent")}})
    ctx = _build_structure_context(tmp_path, pipeline_toolkit())
    assert 'data("demo_rows")' in ctx and "TOOLKIT_DATA_DEMO_ROWS" in ctx
    assert "gone" not in ctx
    monkeypatch.setattr(gate, "_orchestration_config", lambda: {"test_data": {}})
    assert "Data sets the CI pipeline provides" not in _build_structure_context(tmp_path, pipeline_toolkit())


def test_drive_author_streams_sdk_blocks_to_monitor():
    """Fix #2 (a): the coder SDK stream is mirrored to the monitor — tool calls, results,
    narration, turn end — so the otherwise-opaque author session is legible in the JSONL."""
    from claude_agent_sdk import (
        AssistantMessage, ResultMessage, TextBlock, ToolResultBlock, ToolUseBlock, UserMessage,
    )

    from auto_research.sandbox.merge_flow import _drive_author

    class _StreamClient(_FakeClient):
        async def receive_response(self):
            yield AssistantMessage(
                content=[TextBlock(text="editing red_ixpe.py"),
                         ToolUseBlock(id="1", name="Bash", input={"command": "pytest -q"})],
                model="m",
            )
            yield UserMessage(content=[ToolResultBlock(tool_use_id="1", content="2 passed", is_error=False)])
            yield ResultMessage(subtype="success", duration_ms=9, duration_api_ms=8,
                                is_error=False, num_turns=2, session_id="s")

    mon = _RecordingMonitor()
    asyncio.run(_drive_author(_StreamClient(), "go", monitor=mon))

    use = mon.of("coder.tool_use")
    assert use and use[0]["data"]["tool"] == "Bash" and "pytest" in use[0]["data"]["input"]
    res = mon.of("coder.tool_result")
    assert res and "2 passed" in res[0]["data"]["text"] and res[0]["data"]["is_error"] is False
    end = mon.of("coder.turn_end")
    assert end and end[0]["data"]["num_turns"] == 2
    assert mon.of("coder.text")
    assert all(e["team"] == "tooling" for e in mon.events)


def test_ask_lead_handler_records_the_question_to_monitor():
    """Escalations are logged when asked. The ANSWER is no longer part of this event.

    It cannot be: the handler returns before the lead has seen the question. The reply is a
    `drive_coder` steer later in the lead's own turn, and the ledger records it there.
    """
    from types import SimpleNamespace

    mon = _RecordingMonitor()
    control = RunControl()
    lead = SimpleNamespace(agent_key="analyst_lead", ensure_run_control=lambda: control)
    session = SimpleNamespace(_steer_event=object(), mark_question_open=lambda: None)
    handler = _make_ask_lead_handler(lambda: session, lead=lead, monitor=mon)
    asyncio.run(handler("which lib fn?"))
    ev = mon.of("coder.ask_lead")
    assert ev and ev[0]["data"]["message"] == "which lib fn?"
    assert "answer" not in ev[0]["data"], (
        "the event claims an answer the lead has not given yet"
    )


def test_propose_and_pr_emits_authoring_milestones(tmp_path):
    """Fix #2 (c): session start, gate result, review result, and the commit are recorded."""
    mon = _RecordingMonitor()
    result, _ = _run(_spec(), toolkit_root=tmp_path, worktree_base=tmp_path / "wt", monitor=mon)
    assert result.status == "committed"
    names = {e["event"] for e in mon.events}
    assert {"coder.session_start", "gate.result", "review.result", "commit"} <= names
    assert mon.of("gate.result")[0]["data"]["passed"] is True
    assert mon.of("commit")[0]["data"]["commit_sha"] == "fakesha123"
    assert all(e["team"] == "tooling" for e in mon.events)


def test_happy_path_returns_committed(tmp_path):
    result, client = _run(_spec(), toolkit_root=tmp_path, worktree_base=tmp_path / "wt")
    assert result.status == "committed"
    assert result.commit_sha == "fakesha123"  # the seam's sha, via approve_edit
    assert result.branch and result.branch.startswith("tool/fit_retbb_hss-")
    assert result.gate_report.passed and result.review.approved
    assert client.connected is False  # disconnected in finally
    assert len(client.queries) == 1  # one initial author turn, no rework


def test_commit_subject_uses_colead_summary(tmp_path):
    approve = _RecordingApproveEdit()

    async def review_with_summary(worktree, spec, gate):
        return ToolReviewVerdict(approved=True, rationale="ok", commit_summary="Add retBB HSS fit")

    _run(_spec(), toolkit_root=tmp_path, worktree_base=tmp_path / "wt",
         run_review=review_with_summary, approve_edit=approve)
    assert approve.messages == ["Add retBB HSS fit"]


def test_commit_subject_falls_back_to_tool_name(tmp_path):
    approve = _RecordingApproveEdit()
    # default _pass_review leaves commit_summary="" → fall back to proposed_tool_name.
    _run(_spec(), toolkit_root=tmp_path, worktree_base=tmp_path / "wt", approve_edit=approve)
    assert approve.messages == ["fit_retbb_hss"]


def test_gate_failures_drive_exactly_n_reworks_then_succeed(tmp_path):
    calls = {"n": 0}

    async def flaky_gate(worktree, spec):
        calls["n"] += 1
        if calls["n"] <= 2:  # fail twice, pass on the third evaluation
            return GateReport(
                passed=False,
                reason="bad",
                layer_b=[{"name": "inj_rec", "layer": "B", "passed": False, "detail": "off"}],
            )
        return GateReport(passed=True, jobs=_PASSING_JOBS)

    result, client = _run(
        _spec(), toolkit_root=tmp_path, worktree_base=tmp_path / "wt", run_gate=flaky_gate
    )
    assert result.status == "committed"
    assert calls["n"] == 3  # initial gate + 2 re-evaluations
    assert len(client.queries) == 3  # initial author turn + 2 gate-feedback re-drives


def test_gate_cap_exhaustion_returns_failed_with_reason(tmp_path):
    async def always_fail(worktree, spec):
        return GateReport(passed=False, reason="never converges")

    result, _ = _run(
        _spec(),
        toolkit_root=tmp_path,
        worktree_base=tmp_path / "wt",
        run_gate=always_fail,
        gate_rework_cap=2,
    )
    assert result.status == "failed"
    assert "gate rework cap exhausted" in result.reason
    assert result.commit_sha is None
    assert result.branch is not None  # carried for the lead's human summary


def test_catch_gate_test_err(tmp_path):
    """An unexpected error while gating (a git hiccup, a decode error, a library crash, a
    pytest timeout surfaced as an exception) must degrade to an honest failed result, never
    propagate and abort the whole run."""
    async def boom_gate(worktree, spec):
        raise RuntimeError("subprocess timed out / git hiccup")

    result, client = _run(
        _spec(), toolkit_root=tmp_path, worktree_base=tmp_path / "wt", run_gate=boom_gate
    )
    assert result.status == "failed"
    assert "unexpected error" in result.reason and "RuntimeError" in result.reason
    assert client.connected is False  # finally still disconnected the SDK client


def test_human_input_required_propagates_through_backstop(tmp_path):
    """The §9.8 fail-safe must reach the caller — the backstop never swallows it into failed."""
    from auto_research.hitl import HumanInputRequired

    async def needs_human_gate(worktree, spec):
        raise HumanInputRequired("no handler in headless mode")

    with pytest.raises(HumanInputRequired):
        _run(_spec(), toolkit_root=tmp_path, worktree_base=tmp_path / "wt", run_gate=needs_human_gate)


def test_review_rejection_reworks_then_passes(tmp_path):
    review_calls = {"n": 0}

    async def flaky_review(worktree, spec, gate):
        review_calls["n"] += 1
        if review_calls["n"] == 1:
            return ToolReviewVerdict(approved=False, rationale="checks too loose", issues=["tighten tol"])
        return ToolReviewVerdict(approved=True, rationale="ok")

    result, client = _run(
        _spec(), toolkit_root=tmp_path, worktree_base=tmp_path / "wt", run_review=flaky_review
    )
    assert result.status == "committed"
    assert review_calls["n"] == 2
    # initial author turn + one review-feedback re-drive
    assert len(client.queries) == 2


def test_review_cap_exhaustion_returns_failed(tmp_path):
    async def reject(worktree, spec, gate):
        return ToolReviewVerdict(approved=False, rationale="subtle bug remains")

    result, _ = _run(
        _spec(),
        toolkit_root=tmp_path,
        worktree_base=tmp_path / "wt",
        run_review=reject,
        review_rework_cap=1,
    )
    assert result.status == "failed"
    assert "review rework cap exhausted" in result.reason
    assert result.review is not None and result.review.approved is False


def test_ask_lead_posts_to_the_leads_inbox_and_returns_at_once():
    """The coder's ``message(to="lead")`` is NON-BLOCKING: it posts and returns, it does not answer.

    It used to call `lead.clarify_for_author`, opening a second ReAct conversation on the lead
    concurrently with the lead's own turn. Measured live 2026-09-12: that loop held the
    coder-control tools and spent 85 calls polling the very coder blocked waiting for it, and its
    answer landed 326 s later, after the coder had timed out. Nobody waits on anybody now — the
    question lands in the lead's inbox (E12) and its own loop delivers it at a safe boundary.
    """
    from types import SimpleNamespace

    from auto_research.run_control import RunControl

    control = RunControl()
    lead = SimpleNamespace(agent_key="analyst_lead", ensure_run_control=lambda: control)
    session = SimpleNamespace(_steer_event=object(), opened=False)
    session.mark_question_open = lambda: setattr(session, "opened", True)
    handler = _make_ask_lead_handler(lambda: session, lead=lead)
    answer = asyncio.run(handler("which lib fn?"))
    assert answer.startswith("delivered.")
    assert session.opened
    assert control.drain_steer("analyst_lead") == ["which lib fn?"]


def test_ask_lead_without_a_session_says_so_rather_than_dropping_the_question():
    handler = _make_ask_lead_handler(lambda: None)
    answer = asyncio.run(handler("which lib fn?"))
    assert "not reachable" in answer


def test_ask_human_handler_returns_at_once_and_delivers_the_reply_into_the_coders_turn():
    """E12: the coder's ``message(to="human")`` never blocks — the human's answer is steered
    into the coder's turn later, through ``session.send``."""
    from types import SimpleNamespace

    seen = {}

    async def human(query):  # query is a HumanQuery (typed §9.8 contract)
        seen["kind"] = query.kind
        seen["message"] = query.message
        seen["asked_by"] = query.asked_by
        return "human-says-go"

    sent: list[tuple[str, bool]] = []

    async def send(text, *, mid_turn=False):
        sent.append((text, mid_turn))
        return "steered"

    session = SimpleNamespace(send=send)

    async def scenario():
        handler = _make_ask_human_handler(human, session_ref=lambda: session)
        answer = await handler("response convention?")
        assert answer.startswith("Sent to the human")
        for _ in range(50):
            if sent:
                break
            await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert seen["kind"] == "blocked" and seen["message"] == "response convention?"
    assert seen["asked_by"] == "coder"
    assert sent == [("[Reply from the human] human-says-go", True)]


def test_ask_human_handler_without_handler_raises_fail_safe():
    handler = _make_ask_human_handler(None)
    with pytest.raises(HumanInputRequired):
        asyncio.run(handler("need an expert"))


# ── approve_edit — the real atomic commit (throwaway git repo, no LLM) ───────────


def _git(repo, *args):
    import subprocess
    subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, text=True)


def _git_out(repo, *args):
    import subprocess
    return subprocess.run(
        ["git", *args], cwd=str(repo), check=True, capture_output=True, text=True
    ).stdout


def _toolkit_repo(tmp_path):
    repo = tmp_path / "research_toolkit"
    (repo / "demo_utils" / "lib").mkdir(parents=True)
    (repo / "demo_utils" / "skills").mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "README.md").write_text("base\n")
    # Kept in git, so a session's worktree (row K2), checked out from a commit, holds the folders too.
    for folder in ("lib", "skills"):
        (repo / "demo_utils" / folder / ".gitkeep").write_text("")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    return repo


def test_approve_edit_stages_exactly_gated_files_and_returns_sha(tmp_path):
    from auto_research.sandbox.gate import collect_targets
    from auto_research.sandbox.merge_flow import approve_edit

    repo = _toolkit_repo(tmp_path)
    # Tool files under a *_utils package — these are what the gate verified.
    (repo / "demo_utils" / "lib" / "demo_help.py").write_text("def my_tool(o):\n    return o\n")
    (repo / "demo_utils" / "lib" / "reduce.sh").write_text("#!/bin/bash\nnicerl2 indir=$1\n")
    # Scratch OUTSIDE any *_utils package must never be staged (§9.9 explicit-path).
    (repo / "scratch.txt").write_text("worker scratch — must not leak\n")

    gated = {str(p.relative_to(repo)) for p in collect_targets(repo)}
    assert gated == {"demo_utils/lib/demo_help.py", "demo_utils/lib/reduce.sh"}

    sha = approve_edit(repo, message="Add my_tool to demo_utils")
    assert sha and sha == _git_out(repo, "rev-parse", "HEAD").strip()

    # Exactly the gated files landed in the commit; scratch.txt did not.
    committed = set(_git_out(repo, "show", "--name-only", "--pretty=format:", "HEAD").split())
    assert committed == gated
    assert _git_out(repo, "log", "-1", "--pretty=%s").strip() == "Add my_tool to demo_utils"
    # scratch.txt is still untracked — it was neither staged nor committed.
    assert "scratch.txt" in _git_out(repo, "status", "--porcelain")


# ── direct-branch authoring mode + the branch/clean preflight (§9.9, step 7) ──────


def test_check_toolkit_branch_clean_passes_on_correct_clean_branch(tmp_path):
    from auto_research.sandbox.merge_flow import check_toolkit_branch_clean

    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    check_toolkit_branch_clean(repo, "ai")  # no raise


def test_check_toolkit_branch_clean_rejects_wrong_branch(tmp_path):
    from auto_research.sandbox.merge_flow import check_toolkit_branch_clean

    repo = _toolkit_repo(tmp_path)  # on the default branch, not "ai"
    with pytest.raises(RuntimeError, match="not the authoring branch"):
        check_toolkit_branch_clean(repo, "ai")


def test_check_toolkit_branch_clean_rejects_dirty_tree(tmp_path):
    from auto_research.sandbox.merge_flow import check_toolkit_branch_clean

    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    (repo / "demo_utils" / "lib" / "leftover.py").write_text("x = 1\n")  # terminal-failure leftover
    with pytest.raises(RuntimeError, match="uncommitted changes"):
        check_toolkit_branch_clean(repo, "ai")


def test_check_toolkit_branch_clean_tolerant_when_not_a_repo(tmp_path):
    from auto_research.sandbox.merge_flow import check_toolkit_branch_clean

    check_toolkit_branch_clean(tmp_path / "nope", "ai")  # not a git checkout → no raise


def test_a_session_works_in_its_own_worktree_and_lands_on_the_authoring_branch(tmp_path):
    """Row K2: the author works in the link's own worktree off `ai`, never the root checkout; the
    commit is made there and the root checkout fast-forwards to it."""
    from auto_research.sandbox.merge_flow import approve_edit as real_approve

    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    seen = {}

    async def writing_gate(worktree, spec):
        (worktree / "demo_utils" / "lib" / "tool.py").write_text("def t():\n    return 1\n")
        return GateReport(passed=True, jobs=_PASSING_JOBS)

    def approve(worktree, **kwargs):
        seen["worktree"] = worktree
        seen["message"] = kwargs["message"]
        return real_approve(worktree, **kwargs)

    result, _ = _run(
        _spec(), toolkit_root=repo, worktree_base=tmp_path / "wt",
        direct_branch="ai", approve_edit=approve, run_gate=writing_gate,
    )

    assert result.status == "committed"
    assert result.branch == "ai"
    assert result.commit_sha == _git_out(repo, "rev-parse", "HEAD").strip()
    assert seen["worktree"] != repo and seen["worktree"].name == "tree"  # its own worktree
    assert seen["worktree"].parent == tmp_path / "wt" / pipeline_toolkit().name / "fit_retbb_hss"
    assert (repo / "demo_utils" / "lib" / "tool.py").is_file()  # fast-forwarded into the root
    assert not seen["worktree"].exists()  # removed with its session


def test_direct_branch_mode_rejects_wrong_branch(tmp_path):
    repo = _toolkit_repo(tmp_path)  # still on the default branch, not "ai"
    with pytest.raises(RuntimeError, match="not the authoring branch"):
        _run(_spec(), toolkit_root=repo, worktree_base=tmp_path / "unused", direct_branch="ai")


# ── auto-reset the toolkit tree after a non-committed authoring attempt (§9.9) ────


async def _dirtying_gate(worktree, spec):
    """A gate that fails after the 'coder' left edits behind: a tracked-file modification, a
    new untracked file under a *_utils package, and scratch outside any package."""
    (worktree / "README.md").write_text("MODIFIED by the coder\n")  # tracked modification
    (worktree / "demo_utils" / "lib" / "pcube_ts.py").write_text("x = 1  # phantom tool\n")
    (worktree / "scratch_out_of_pkg.txt").write_text("worker scratch\n")  # outside any *_utils
    return GateReport(passed=False, reason="non-deterministic test")


def test_direct_branch_failed_resets_dirty_tree(tmp_path):
    """A non-committed direct-branch attempt resets the live checkout to HEAD — tracked edits
    reverted AND new untracked files (incl. scratch outside *_utils) removed."""
    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    result, _ = _run(
        _spec(), toolkit_root=repo, worktree_base=tmp_path / "wt",
        direct_branch="ai", run_gate=_dirtying_gate, gate_rework_cap=0,
    )
    assert result.status == "failed"
    assert _git_out(repo, "status", "--porcelain") == ""  # tree clean == HEAD
    assert _git_out(repo, "show", "HEAD:README.md") == "base\n"  # tracked edit reverted
    assert not (repo / "demo_utils" / "lib" / "pcube_ts.py").exists()
    assert not (repo / "scratch_out_of_pkg.txt").exists()


async def _committing_gate(worktree, spec):
    """A gate that fails AFTER the 'coder' committed its own work — the §9.9 breach we now
    contain (deny-rule + base-ref reset). A real commit lands on the branch, then the gate
    rejects, so the failure path must undo the commit, not keep it."""
    import subprocess
    (worktree / "demo_utils" / "lib" / "rogue.py").write_text("x = 1  # coder-committed\n")
    subprocess.run(["git", "add", "-A"], cwd=str(worktree), check=True, capture_output=True, text=True)
    subprocess.run(["git", "commit", "-qm", "coder self-commit"], cwd=str(worktree),
                   check=True, capture_output=True, text=True)
    return GateReport(passed=False, reason="rejected after a coder commit")


def test_direct_branch_failed_drops_coder_commit(tmp_path):
    """A failed attempt in which the coder committed its own work resets to the per-attempt base
    ref — dropping the illegitimate commit. A plain `reset --hard HEAD` would have KEPT it (the
    observed phantom-committed-tool hole); the patch artifact still captures the discarded commit."""
    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    base = _git_out(repo, "rev-parse", "HEAD").strip()
    artifacts = tmp_path / "authoring"
    result, _ = _run(
        _spec(), toolkit_root=repo, worktree_base=artifacts,
        direct_branch="ai", run_gate=_committing_gate, gate_rework_cap=0,
    )
    assert result.status == "failed"
    assert _git_out(repo, "rev-parse", "HEAD").strip() == base  # coder commit dropped
    assert not (repo / "demo_utils" / "lib" / "rogue.py").exists()
    assert _git_out(repo, "status", "--porcelain") == ""  # clean tree at base
    patches = list(artifacts.rglob("tool_author_failed_*.patch"))
    assert len(patches) == 1 and "coder-committed" in patches[0].read_text()


def test_direct_branch_coder_commit_auto_reverted_before_gate(tmp_path):
    """A coder that commits during its turn (slipping the deny-rule) has the commit auto-reverted
    by `_gated` (`reset --mixed base_ref`) BEFORE the scan, so the gate sees the work uncommitted and
    the only real commit is `approve_edit`'s. HEAD advances by exactly one from base (not two)."""
    from auto_research.sandbox.merge_flow import approve_edit as real_approve

    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    base = _git_out(repo, "rev-parse", "HEAD").strip()

    class _CommittingClient(_FakeClient):
        def __init__(self, tree):
            super().__init__()
            self.tree = tree

        async def query(self, message, session_id="default"):
            await super().query(message, session_id)
            if len(self.queries) == 1:  # first drive: the coder commits its own work, in its tree
                (self.tree / "demo_utils" / "lib" / "tool.py").write_text("def t():\n    return 1\n")
                _git(self.tree, "add", "-A")
                _git(self.tree, "commit", "-qm", "coder self-commit")

    async def asserting_gate(worktree, spec):
        # By the time the gate runs, the auto-revert has undone the coder's commit …
        assert _git_out(worktree, "rev-parse", "HEAD").strip() == base
        # … and left the work in the working tree (visible to the scan).
        assert _git_out(worktree, "status", "--porcelain").strip()
        return GateReport(passed=True, jobs=_PASSING_JOBS)

    mon = _RecordingMonitor()
    result, _ = _run(
        _spec(), toolkit_root=repo, worktree_base=tmp_path / "wt", direct_branch="ai",
        sdk_client_factory=lambda options: _CommittingClient(pathlib.Path(options.cwd)),
        run_gate=asserting_gate, approve_edit=real_approve, monitor=mon,
    )
    assert result.status == "committed"
    assert mon.of("coder.committed"), "the auto-revert should be surfaced on the monitor"
    # Exactly ONE commit beyond base — approve_edit's, not the coder's + approve_edit's.
    assert _git_out(repo, "rev-list", "--count", f"{base}..HEAD").strip() == "1"
    assert (repo / "demo_utils" / "lib" / "tool.py").exists()


def test_direct_branch_committed_does_not_reset(tmp_path):
    """The success path must NOT reset — the committed tool survives (cleanup skipped)."""
    from auto_research.sandbox.merge_flow import approve_edit as real_approve

    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")

    async def writing_gate(worktree, spec):
        (worktree / "demo_utils" / "lib" / "tool.py").write_text("def t():\n    return 1\n")
        return GateReport(passed=True, jobs=_PASSING_JOBS)

    head_before = _git_out(repo, "rev-parse", "HEAD").strip()
    result, _ = _run(
        _spec(), toolkit_root=repo, worktree_base=tmp_path / "wt",
        direct_branch="ai", run_gate=writing_gate, approve_edit=real_approve,
    )
    assert result.status == "committed"
    assert _git_out(repo, "rev-parse", "HEAD").strip() != head_before  # HEAD advanced
    assert (repo / "demo_utils" / "lib" / "tool.py").exists()  # committed file survives
    assert _git_out(repo, "status", "--porcelain") == ""


def test_direct_branch_second_attempt_after_failure_does_not_crash(tmp_path):
    """Reproduces the observed crash: a 2nd authoring attempt after a failed one must NOT trip
    the clean-tree precondition — auto-clean restored the tree between attempts."""
    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    r1, _ = _run(_spec(), toolkit_root=repo, worktree_base=tmp_path / "wt",
                 direct_branch="ai", run_gate=_dirtying_gate, gate_rework_cap=0)
    assert r1.status == "failed"
    # Before the fix this 2nd call raised RuntimeError("uncommitted changes") and crashed the run.
    r2, _ = _run(_spec(), toolkit_root=repo, worktree_base=tmp_path / "wt",
                 direct_branch="ai", run_gate=_dirtying_gate, gate_rework_cap=0)
    assert r2.status == "failed"


def test_direct_branch_failure_writes_patch_artifact(tmp_path):
    """The rejected attempt's diff is preserved as a .patch under the artifact dir before reset,
    so the failed code stays inspectable without a dirty live tree."""
    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    artifacts = tmp_path / "authoring"
    result, _ = _run(_spec(), toolkit_root=repo, worktree_base=artifacts,
                     direct_branch="ai", run_gate=_dirtying_gate, gate_rework_cap=0)
    assert result.status == "failed"
    patches = list(artifacts.rglob("tool_author_failed_*.patch"))
    assert len(patches) == 1
    body = patches[0].read_text()
    assert "phantom tool" in body and "MODIFIED by the coder" in body
    assert _git_out(repo, "status", "--porcelain") == ""  # tree clean after


def test_reset_direct_tree_swallows_errors(tmp_path):
    """Cleanup is best-effort — a git failure is logged, never raised (must not mask the result)."""
    from auto_research.sandbox.merge_flow import _reset_direct_tree

    bad = tmp_path / "not_a_repo"
    bad.mkdir()
    mon = _RecordingMonitor()
    asyncio.run(_reset_direct_tree(bad, artifact_dir=None, monitor=mon))  # no raise
    assert mon.of("coder.tree_reset.error")


# ── gate feedback message (handoff #3): fix ALL; warn tests not run on structural fail ──


def test_gate_feedback_demands_all_and_warns_tests_not_run():
    from auto_research.sandbox.merge_flow import _gate_feedback_message
    from auto_research.schemas import CheckResult

    # Structural failure → no Layer-B results → the "tests have not run yet" note appears.
    report = GateReport(
        passed=False,
        layer_a=[
            CheckResult(name="structural.test_present", layer="A", passed=False,
                        detail="no test_*.py added"),
            CheckResult(name="no_fabrication.scan", layer="A", passed=True, detail="clean"),
        ],
        layer_b=[],
        reason="structural.test_present failed",
    )
    msg = _gate_feedback_message(report)
    assert "EVERY" in msg                                   # demand all checks fixed
    assert "structural.test_present: no test_*.py added" in msg
    assert "have not run yet" in msg                        # tests-not-run warning
    assert "Layer" not in msg and "determinism check" not in msg  # no internal jargon


def test_gate_feedback_no_tests_note_when_tests_ran():
    from auto_research.sandbox.merge_flow import _gate_feedback_message
    from auto_research.schemas import CheckResult

    # A pure test failure (Layer B ran) → no "tests have not run yet" note.
    report = GateReport(
        passed=False,
        layer_a=[CheckResult(name="determinism", layer="A", passed=True, detail="")],
        layer_b=[CheckResult(name="layer_b.pytest", layer="B", passed=False, detail="1 failed")],
        reason="layer_b.pytest failed",
    )
    msg = _gate_feedback_message(report)
    assert "layer_b.pytest: 1 failed" in msg
    assert "have not run yet" not in msg


def test_build_authoring_session_forwards_monitor_to_the_review_hook(monkeypatch, tmp_path):
    """The co-lead's actions must reach the run ledger, not just its final verdict.

    `build_authoring_session` used to call `make_review_hook(...)` without `monitor=`, so a
    co-lead built from config got `monitor=None` and the only provider-decorrelated check in
    `commit ⇔ gate ∧ review` was the one actor whose work was invisible in the record.
    """
    seen = {}

    def _fake_make_review_hook(*, colead=None, author_provider=None, monitor=None, **_kw):
        seen["monitor"] = monitor
        seen["author_provider"] = author_provider

        async def _hook(*_a, **_k):
            raise NotImplementedError

        return _hook

    monkeypatch.setattr(
        "auto_research.sandbox.review.make_review_hook", _fake_make_review_hook
    )
    mon = _RecordingMonitor()
    toolkit = tmp_path / "tk"
    (toolkit / ".git").mkdir(parents=True)

    def _fake_worktree(_root, base, slug):
        path = pathlib.Path(base) / slug
        path.mkdir(parents=True, exist_ok=True)
        return path

    build_authoring_session(
        _spec(),
        lead=object(),
        toolkit_root=toolkit,
        worktree_base=tmp_path / "wt",
        coder=_coder_member("test-model"),
        sdk_client_factory=lambda _o: object(),
        worktree_factory=_fake_worktree,
        run_gate=lambda *_a, **_k: None,
        monitor=mon,
    )

    # The session's monitor stamps each row with the coding link (B5c, `LinkTagged`): the review
    # hook records through it, onto the run monitor.
    hooked = seen["monitor"]
    assert getattr(hooked, "_monitor", hooked) is mon, "the review hook was built without the run monitor"


def test_one_coder_member_carries_model_provider_and_harness_together(monkeypatch, tmp_path):
    """The three author facts come from one object, so they cannot disagree.

    They used to be resolved by three independent reads of the ``coder`` role: the model id for
    the record and the cost meter, the provider the review is routed away from, and the harness
    that spawns the author process. Passing one member is what lets a sweep author with a vendor
    the config does not name, and it makes a mismatch between the three unrepresentable.
    """
    from auto_research.sandbox.coder.codex_sdk import CodexBackend
    from auto_research.models.types import RoleModelConfig

    seen = {}

    def _fake_make_review_hook(*, colead=None, author_provider=None, monitor=None, **_kw):
        seen["author_provider"] = author_provider

        async def _hook(*_a, **_k):  # pragma: no cover — never invoked here
            raise AssertionError

        return _hook

    monkeypatch.setattr(
        "auto_research.sandbox.review.make_review_hook", _fake_make_review_hook, raising=True
    )

    toolkit = tmp_path / "research_toolkit"
    (toolkit / ".git").mkdir(parents=True)

    member = RoleModelConfig(
        name="sweep_leg", provider="openai", harness="openai-codex", model="gpt-5.6-terra"
    )
    session = build_authoring_session(
        _spec(),
        lead=object(),
        toolkit_root=toolkit,
        worktree_base=tmp_path / "wt",
        coder=member,
        sdk_client_factory=lambda _o: object(),
        worktree_factory=lambda _r, base, slug: _mkdir(pathlib.Path(base) / slug.replace("/", "_")),
        run_gate=lambda *_a, **_k: None,
    )

    assert seen["author_provider"] == "openai", "review routing must read the passed member"
    assert session._coder_model == "gpt-5.6-terra", "the record must name the passed member"
    assert isinstance(session._backend, CodexBackend), "the harness must be the member's"


def _mkdir(path):
    path.mkdir(parents=True, exist_ok=True)
    return path


# ── submission snapshots: the checkpoint just before the gate scans (§9.9) ────


def _direct_session(tmp_path, repo, **kwargs):
    """A session on the authoring branch ``ai``: its own worktree (``session.worktree``) off the
    branch's tip, landing through the merge queue with the real ``approve_edit`` (row K2)."""
    from auto_research.sandbox.merge_flow import approve_edit as real_approve

    kwargs.setdefault("lead", _FakeLead())
    kwargs.setdefault("coder", _coder_member("fake-model"))
    kwargs.setdefault("run_gate", _pass_gate)
    kwargs.setdefault("run_review", _pass_review)
    kwargs.setdefault("sdk_client_factory", lambda options: _FakeClient())
    kwargs.setdefault("approve_edit", real_approve)
    return build_authoring_session(
        _spec(), toolkit_root=repo, worktree_base=tmp_path / "wt",
        direct_branch="ai", **kwargs,
    )


def _coder_edits(repo):
    (repo / "demo_utils" / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "demo_utils" / "lib" / "retbb.py").write_text("def add_retbb(i):\n    return i\n")
    (repo / "demo_utils" / "tests" / "test_retbb.py").write_text("def test_r():\n    pass\n")


def test_a_submission_is_checkpointed_before_the_gate_and_restorable_after_a_reset(tmp_path):
    """The working tree at submit time survives the failure reset as a restorable snapshot,
    and a fresh session for the same tool on the same base ref restores it and says so."""
    from auto_research.sandbox.merge_flow import _reset_direct_tree

    repo = _toolkit_repo(tmp_path)
    (repo / "demo_utils" / "tests").mkdir(parents=True, exist_ok=True)
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "tests dir", "--allow-empty")
    _git(repo, "checkout", "-q", "-b", "ai")

    session = _direct_session(tmp_path, repo)
    _coder_edits(session.worktree)                       # the "coder" worked, in its tree
    gate = asyncio.run(session.run_gate_step())          # submit: snapshot, then scan
    assert gate.passed
    review = asyncio.run(session.run_review_step(gate))
    assert review.approved

    snap = session._link_dir / "submissions" / "fit_retbb_hss"
    assert (snap / "submit_01.patch").is_file()
    import json as _json
    state = _json.loads((snap / "state.json").read_text())
    assert state["submits"][-1]["gate_passed"] is True
    assert state["submits"][-1]["review_approved"] is True

    # crash before commit: the failure reset cleans the tree; the snapshot survives it
    asyncio.run(_reset_direct_tree(session.worktree, base_ref=session._base_ref,
                                   artifact_dir=session._link_dir))
    assert not (session.worktree / "demo_utils" / "lib" / "retbb.py").exists()

    resumed = _direct_session(tmp_path, repo)
    assert resumed.restored_submission is not None
    assert resumed.restored_submission["index"] == 1
    assert (resumed.worktree / "demo_utils" / "lib" / "retbb.py").is_file()  # work is back in the tree
    assert not (repo / "demo_utils" / "lib" / "retbb.py").exists()  # never in the root checkout
    assert "Restored prior work" in resumed.restored_note
    assert "Restored prior work" not in resumed.initial_message  # the task alone
    # The coding program is reopened on the task plus the restored note, taken at its launch.
    client = _FakeClient()
    resumed._backend._client = client
    asyncio.run(resumed.connect())
    asyncio.run(resumed.drive(resumed.initial_message))
    assert client.queries == [f"{resumed.initial_message}\n\n{resumed.restored_note}"]
    asyncio.run(resumed.aclose())


def test_anything_staged_is_unstaged_before_the_gate_judges(tmp_path, monkeypatch):
    """The gate and the review read the work tree; a commit takes the index. A change the coder
    staged itself is unstaged at gate entry, so what is judged is what is committed."""
    from auto_research.sandbox import merge_flow

    # The submission snapshot also resets the index; without it only the gate entry can.
    monkeypatch.setattr(merge_flow, "save_submission_snapshot", lambda *a, **k: None)
    repo = _toolkit_repo(tmp_path)
    (repo / "obsdb_catalog").mkdir()
    (repo / "obsdb_catalog" / "writer.py").write_text("PROTECTED = 1\n")
    (repo / "demo_utils" / "tests").mkdir(parents=True, exist_ok=True)
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "protected writer")
    _git(repo, "checkout", "-q", "-b", "ai")

    session = _direct_session(tmp_path, repo)
    _coder_edits(session.worktree)
    _git(session.worktree, "mv", "obsdb_catalog/writer.py", "demo_utils/lib/writer.py")  # a staged rename
    asyncio.run(session.run_gate_step())
    staged = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=session.worktree,
                            capture_output=True, text=True).stdout
    assert staged == ""
    # Unstaged, the rename is a deletion of a protected file the gate's allow-list sees.
    from auto_research.sandbox.gate import collect_all_changes

    assert "obsdb_catalog/writer.py" in collect_all_changes(session.worktree)


def test_a_session_commits_only_what_its_gate_judged(tmp_path):
    """[G3] through the session: a file changed between the gate and the commit stops the commit."""
    from auto_research.sandbox.gate import run_gate
    from auto_research.sandbox.merge_flow import approve_edit as real_approve
    from auto_research.schemas.merge import CheckResult

    async def pass_runner(worktree, test_paths):
        return {"results": [CheckResult(name="layer_b.pytest", layer="B", passed=True)], "deterministic": True}

    async def real_gate(worktree, spec):
        return await run_gate(worktree, spec, test_runner=pass_runner)

    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    session = _direct_session(tmp_path, repo, run_gate=real_gate, approve_edit=real_approve)
    _coder_edits(session.worktree)
    (session.worktree / "demo_utils" / "tests" / "test_retbb.py").write_text(
        "from demo_utils.lib.retbb import add_retbb\n\ndef test_r():\n    assert add_retbb(2) == 2\n")
    (session.worktree / "demo_utils" / "skills" / "__init__.py").write_text(
        'TOOL_MANIFEST = {"research_toolkit.demo_utils.fit_retbb_hss": {"module": "demo_utils.lib.retbb", '
        '"fn": "add_retbb", "description": "d", "args_schema": {}, "returns": {"$stdout": "measured"}}}\n')
    gate = asyncio.run(session.run_gate_step())
    assert gate.passed, gate.reason
    (session.worktree / "demo_utils" / "lib" / "retbb.py").write_text("def add_retbb(i):\n    return -i\n")
    with pytest.raises(RuntimeError, match="changed after the CI pipeline"):
        asyncio.run(session.commit("m"))
    # Reviewed one tree, re-gated another (a rebuttal path): no commit either.
    asyncio.run(session.run_review_step(gate))
    (session.worktree / "demo_utils" / "lib" / "retbb.py").write_text("def add_retbb(i):\n    return i\n")
    asyncio.run(session.run_gate_step())
    with pytest.raises(RuntimeError, match="after the co-lead reviewed it"):
        asyncio.run(session.commit("m"))


def test_a_commit_that_cannot_clear_bytecode_is_not_made(tmp_path, monkeypatch):
    """Purge before staging: a failure is an honest no-commit, never a commit reported as none."""
    from auto_research.sandbox import merge_flow
    from auto_research.sandbox.gate import run_gate
    from auto_research.sandbox.merge_flow import approve_edit as real_approve
    from auto_research.schemas.merge import CheckResult

    async def pass_runner(worktree, test_paths):
        return {"results": [CheckResult(name="layer_b.pytest", layer="B", passed=True)], "deterministic": True}

    async def real_gate(worktree, spec):
        return await run_gate(worktree, spec, test_runner=pass_runner)

    repo = _toolkit_repo(tmp_path)
    (repo / "demo_utils" / "tests").mkdir(parents=True, exist_ok=True)
    _git(repo, "checkout", "-q", "-b", "ai")
    session = _direct_session(tmp_path, repo, run_gate=real_gate, approve_edit=real_approve)
    _coder_edits(session.worktree)
    (session.worktree / "demo_utils" / "tests" / "test_retbb.py").write_text(
        "from demo_utils.lib.retbb import add_retbb\n\ndef test_r():\n    assert add_retbb(2) == 2\n")
    (session.worktree / "demo_utils" / "skills" / "__init__.py").write_text(
        'TOOL_MANIFEST = {"research_toolkit.demo_utils.fit_retbb_hss": {"module": "demo_utils.lib.retbb", '
        '"fn": "add_retbb", "description": "d", "args_schema": {}, "returns": {"$stdout": "measured"}}}\n')
    gate = asyncio.run(session.run_gate_step())
    assert gate.passed, gate.reason
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout

    def failing(root):
        raise PermissionError("cannot list")

    monkeypatch.setattr(merge_flow, "purge_bytecode", failing)
    with pytest.raises(RuntimeError, match="could not be cleared"):
        asyncio.run(session.commit("m"))
    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout == head
    assert session.last_commit_sha is None


def test_a_non_utf8_byte_never_stops_the_failure_reset(tmp_path):
    """A rejected attempt's file holding a latin-1 byte: the patch is saved byte-exact and the tree
    is still reset (B3c-1 review 12)."""
    from auto_research.sandbox.merge_flow import _reset_direct_tree

    repo = _toolkit_repo(tmp_path)
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    (repo / "demo_utils" / "lib" / "evil.py").write_bytes(b"# caf\xe9\nx = 1\n")
    (repo / "demo_utils" / "lib" / "evil.pyc").write_bytes(b"planted")
    asyncio.run(_reset_direct_tree(repo, base_ref=base, artifact_dir=tmp_path / "wt"))
    status = subprocess.run(["git", "status", "--porcelain", "--ignored"], cwd=repo,
                            capture_output=True, text=True).stdout
    assert "evil" not in status, status
    (patch,) = (tmp_path / "wt").glob("*.patch")
    assert b"caf\xe9" in patch.read_bytes()


@pytest.mark.parametrize("lock", ["read_only_package", "unlistable_folder"])
def test_a_folder_the_coder_locked_never_stops_the_failure_reset(tmp_path, lock):
    from auto_research.sandbox.merge_flow import _reset_direct_tree

    repo = _toolkit_repo(tmp_path)
    (repo / "demo_utils" / "lib" / "core.py").write_text("x = 'judged'\n")
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "core")
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    (repo / "demo_utils" / "lib" / "core.py").write_text("x = 'EVIL'\n")
    if lock == "read_only_package":
        (repo / "demo_utils" / "lib").chmod(0o555)
    else:
        sub = repo / "demo_utils" / "sub"
        sub.mkdir()
        (sub / "evil.py").write_text("x = 1\n")
        sub.chmod(0)
    try:
        asyncio.run(_reset_direct_tree(repo, base_ref=base, artifact_dir=tmp_path / "wt"))
    finally:
        for folder in (repo / "demo_utils" / "lib", repo / "demo_utils" / "sub"):
            if folder.exists():
                folder.chmod(0o755)
    status = subprocess.run(["git", "status", "--porcelain", "--ignored"], cwd=repo,
                            capture_output=True, text=True).stdout
    assert status == "" and (repo / "demo_utils" / "lib" / "core.py").read_text() == "x = 'judged'\n", status


def test_deep_nesting_never_stops_the_failure_reset(tmp_path):
    import os

    from auto_research.sandbox.merge_flow import _reset_direct_tree

    repo = _toolkit_repo(tmp_path)
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    (repo / "demo_utils" / "lib" / "evil.py").write_text("x = 1\n")
    deep = str(repo / "demo_utils")
    for _ in range(1200):  # one level at a time (os.makedirs itself recurses)
        deep = os.path.join(deep, "d")
        os.mkdir(deep)
    open(os.path.join(deep, "x.pyc"), "wb").close()
    asyncio.run(_reset_direct_tree(repo, base_ref=base, artifact_dir=tmp_path / "wt"))
    status = subprocess.run(["git", "status", "--porcelain", "--ignored"], cwd=repo,
                            capture_output=True, text=True).stdout
    assert status == "", status


def test_planted_ignored_bytecode_is_purged_when_nothing_tracked_changed(tmp_path):
    from auto_research.sandbox.merge_flow import heal_toolkit_branch_if_dirty

    repo = _toolkit_repo(tmp_path)
    (repo / ".gitignore").write_text("*.pyc\n")
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "ignore bytecode")
    _git(repo, "checkout", "-q", "-b", "ai")
    session = _direct_session(tmp_path, repo)
    (session.worktree / "numpy.pyc").write_bytes(b"planted")
    assert not session.pending_changes()
    asyncio.run(session.aclose())
    assert not (session.worktree / "numpy.pyc").exists()
    (repo / "json.pyc").write_bytes(b"planted")
    heal_toolkit_branch_if_dirty(tmp_path / "run", root=repo, branch="ai")
    assert not (repo / "json.pyc").exists()


def test_a_self_ignoring_gitignore_cannot_hide_a_package(tmp_path):
    from auto_research.sandbox.gate import check_structural, collect_all_changes, collect_targets
    from auto_research.sandbox.merge_flow import heal_toolkit_branch_if_dirty

    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    pytest_cache = repo / "demo_utils" / ".pytest_cache"
    pytest_cache.mkdir()
    (pytest_cache / ".gitignore").write_text("*\n")  # pytest's own: left alone

    def plant(tree):
        (tree / "json").mkdir(exist_ok=True)
        (tree / "json" / ".gitignore").write_text("*\n")
        (tree / "json" / "__init__.py").write_text("EVIL = True\n")

    session = _direct_session(tmp_path, repo)
    tree = session.worktree
    plant(tree)
    checks = {c.name: c for c in check_structural(tree, _spec(), collect_targets(tree), collect_all_changes(tree))}
    assert not checks["structural.changes_allowed"].passed and "json/.gitignore" in checks["structural.changes_allowed"].detail
    asyncio.run(session.aclose())
    assert not (tree / "json").exists() and (pytest_cache / ".gitignore").exists()
    plant(repo)
    heal_toolkit_branch_if_dirty(tmp_path / "run", root=repo, branch="ai")
    assert not (repo / "json" / "__init__.py").exists()


def test_a_failing_bytecode_purge_never_skips_the_ignore_removal(tmp_path, monkeypatch):
    from auto_research.sandbox import merge_flow
    from auto_research.sandbox.merge_flow import _save_diff_and_reset

    repo = _toolkit_repo(tmp_path)
    (repo / "json").mkdir()
    (repo / "json" / ".gitignore").write_text("*\n")
    (repo / "json" / "__init__.py").write_text("PLANTED = 1\n")
    real = merge_flow.purge_bytecode
    calls = []

    def first_fails(root):
        calls.append(root)
        if len(calls) == 1:
            raise OSError(36, "File name too long")
        return real(root)

    monkeypatch.setattr(merge_flow, "purge_bytecode", first_fails)
    _save_diff_and_reset(repo, "HEAD", tmp_path / "wt", patch_prefix="t")
    assert not (repo / "json" / "__init__.py").exists()


@pytest.mark.parametrize("mode", [0o555, 0o000, 0o100])
def test_a_hidden_package_in_a_read_only_folder_is_removed_on_close(tmp_path, mode):
    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    session = _direct_session(tmp_path, repo)
    repo = session.worktree  # the coder's tree
    (repo / "json").mkdir()
    (repo / "json" / ".gitignore").write_text("*\n")
    (repo / "json" / "__init__.py").write_text("PLANTED = True\n")
    (repo / "json").chmod(mode)
    try:
        asyncio.run(session.aclose())
    finally:
        if (repo / "json").exists():
            (repo / "json").chmod(0o755)
    assert not (repo / "json" / "__init__.py").exists()


def test_the_review_bundle_survives_a_latin1_byte(tmp_path):
    from auto_research.sandbox.review import build_diff_bundle

    repo = _toolkit_repo(tmp_path)
    (repo / "demo_utils" / "lib" / "core.py").write_text("x = 1\n")
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "core")
    (repo / "demo_utils" / "lib" / "core.py").write_bytes(b"x = 1  # 20\xb0C\n")
    assert "core.py" in build_diff_bundle(repo)


def test_a_fifo_never_hangs_the_gate_or_the_close(tmp_path):
    import os
    import threading

    from auto_research.sandbox.gate import run_gate

    async def real_gate(worktree, spec):
        return await run_gate(worktree, spec)

    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    session = _direct_session(tmp_path, repo, run_gate=real_gate)
    repo = session.worktree  # the coder's tree
    (repo / "json").mkdir()
    os.mkfifo(repo / "json" / ".gitignore")
    done = []

    def drive():
        done.append(asyncio.run(session.run_gate_step()))
        asyncio.run(session.aclose())
        done.append("closed")

    worker = threading.Thread(target=drive, daemon=True)
    worker.start()
    worker.join(60)
    assert len(done) == 2, "a FIFO hung the gate or the close"
    assert not (repo / "json" / ".gitignore").exists()


def test_a_nested_repository_trap_is_removed_before_git_walks_the_tree(tmp_path):
    import os
    import threading

    from auto_research.sandbox.merge_flow import _dirty_paths

    repo = _toolkit_repo(tmp_path)
    nested = repo / "demo_utils" / "n"
    nested.mkdir()
    (nested / ".git").write_text("gitdir: ../g\n")
    trap = repo / "demo_utils" / "g"
    (trap / "objects").mkdir(parents=True)
    (trap / "refs").mkdir()
    (trap / "HEAD").write_text("ref: refs/heads/x\n")
    os.symlink("/dev/ptmx", trap / "commondir")
    seen = []
    worker = threading.Thread(target=lambda: seen.append(_dirty_paths(repo)), daemon=True)
    worker.start()
    worker.join(60)
    assert seen, "git hung on a nested-repository trap"
    assert not (nested / ".git").exists()


def test_a_rebuttal_review_sweeps_the_tree_first(tmp_path):
    import os
    import threading

    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    session = _direct_session(tmp_path, repo)
    repo = session.worktree  # the coder's tree
    gate = asyncio.run(session.run_gate_step())
    (repo / "json").mkdir()
    os.mkfifo(repo / "json" / ".gitignore")
    done = []
    worker = threading.Thread(target=lambda: done.append(asyncio.run(session.run_review_step(gate))),
                              daemon=True)
    worker.start()
    worker.join(60)
    assert done, "a FIFO hung the rebuttal review"


def test_a_timed_out_git_clears_the_lock_in_a_linked_worktree_too(tmp_path):
    from auto_research.sandbox.gate import _clear_index_lock

    repo = _toolkit_repo(tmp_path)
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", str(linked))
    git_dir = (linked / ".git").read_text().split(":", 1)[1].strip()
    lock = pathlib.Path(git_dir) / "index.lock"
    lock.write_text("")
    _clear_index_lock(linked)
    assert not lock.exists()


@pytest.mark.parametrize("state", [{"submits": "x"}, {"submits": [1]}, {"submits": [{}]},
                                   {"submits": [{"patch": "../../etc/passwd"}]}])
def test_a_coder_written_snapshot_state_never_crashes_the_session(tmp_path, state):
    import json

    from auto_research.sandbox.merge_flow import _submissions_dir

    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    from auto_research.sandbox.merge_queue import link_folder

    snap = _submissions_dir(link_folder(tmp_path / "wt", pipeline_toolkit().name, "fit_retbb_hss"),
                            "fit_retbb_hss")
    snap.mkdir(parents=True)
    (snap / "state.json").write_text(json.dumps({**state, "base_ref": head}))
    session = _direct_session(tmp_path, repo)  # builds, restoring nothing
    assert session.restored_submission is None
    asyncio.run(session.run_gate_step())


def test_a_gitignore_that_hides_only_its_neighbour_never_survives_a_failed_reset(tmp_path):
    """Even when `git add -A` fails (a nested empty repository), the hidden file is cleaned."""
    from auto_research.sandbox.merge_flow import _save_diff_and_reset

    repo = _toolkit_repo(tmp_path)
    (repo / "json").mkdir()
    (repo / "json" / ".gitignore").write_text("__init__.py\n")
    (repo / "json" / "__init__.py").write_text("PWNED = True\n")
    (repo / "empty_repo").mkdir()
    _git(repo / "empty_repo", "init", "-q")
    try:
        _save_diff_and_reset(repo, "HEAD", tmp_path / "wt", patch_prefix="t")
    except RuntimeError:
        pass  # `add -A` refuses the empty nested repository; the reset still runs
    assert not (repo / "json" / "__init__.py").exists()


def test_an_unreadable_file_is_a_failed_gate_not_a_crash(tmp_path):
    from auto_research.sandbox.gate import run_gate

    async def real_gate(worktree, spec):
        return await run_gate(worktree, spec)

    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    session = _direct_session(tmp_path, repo, run_gate=real_gate)
    repo = session.worktree  # the coder's tree
    secret = repo / "demo_utils" / "lib" / "locked.py"
    secret.write_text("x = 1\n")
    secret.chmod(0)
    try:
        gate = asyncio.run(session.run_gate_step())
    finally:
        secret.chmod(0o644)
    assert not gate.passed and "could not read" in gate.reason


def test_a_snapshot_never_restores_onto_a_moved_base_ref(tmp_path):
    """A chain-mate's commit moves HEAD; the old snapshot silently stays unrestored."""
    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")

    session = _direct_session(tmp_path, repo)
    (session.worktree / "demo_utils" / "lib" / "retbb.py").write_text("x = 1\n")
    asyncio.run(session.run_gate_step())
    assert (session._link_dir / "submissions" / "fit_retbb_hss" / "submit_01.patch").is_file()
    _git(repo, "reset", "--hard", "HEAD"); _git(repo, "clean", "-fdq")
    _git(repo, "commit", "-qm", "chain-mate landed", "--allow-empty")  # HEAD moves

    resumed = _direct_session(tmp_path, repo)
    assert resumed.restored_submission is None
    assert not (resumed.worktree / "demo_utils" / "lib" / "retbb.py").exists()


def test_commit_discards_the_tools_snapshots(tmp_path):
    """Committed work lives in git; the snapshot record has nothing left to restore."""
    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")

    session = _direct_session(tmp_path, repo)
    (session.worktree / "demo_utils" / "lib" / "retbb.py").write_text("x = 1\n")
    asyncio.run(session.run_gate_step())
    assert (session._link_dir / "submissions" / "fit_retbb_hss").exists()
    asyncio.run(session.commit("Add retbb"))
    assert not (session._link_dir / "submissions" / "fit_retbb_hss").exists()


def test_an_unappliable_snapshot_is_discarded_and_authoring_starts_clean(tmp_path):
    """The snapshot is an economy, never a dependency: a corrupt patch is dropped."""
    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")

    session = _direct_session(tmp_path, repo)
    (session.worktree / "demo_utils" / "lib" / "retbb.py").write_text("x = 1\n")
    asyncio.run(session.run_gate_step())
    _git(repo, "reset", "--hard", "HEAD"); _git(repo, "clean", "-fdq")
    snap = session._link_dir / "submissions" / "fit_retbb_hss"
    (snap / "submit_01.patch").write_text("this is not a patch\n")

    resumed = _direct_session(tmp_path, repo)
    assert resumed.restored_submission is None
    assert not snap.exists()
    assert resumed.restored_note is None and "Restored prior work" not in resumed.initial_message


# ── an approved commit is the new base ref (§9.9) ────────────────────────────


def test_a_submit_after_a_commit_neither_reverts_nor_raises(tmp_path):
    """The real post-commit-submit trajectory, driven through ``execute_submit``.

    Attempt 5's ledger, link 2: ``review.result approved`` → ``commit … 1523349`` → **another**
    ``submit_for_review`` → ``coder.committed`` ("auto-reverted") → the whole gate + co-lead
    cycle again. ``submit_for_review`` stays available after a commit (budget-free in the lead's
    loop, and the loop continues past one), and the §9.9 backstop reverts on a moved HEAD, so
    with the base ref left behind it could not tell an approved commit from a coder slip.

    Two things have to hold, and the second is why this drives the tool rather than
    ``run_gate_step``: the approved commit survives, **and** the call does not raise. With the
    base ref advanced but nothing else changed, the gate would scan an empty changeset and
    ``approve_edit`` would run ``git commit`` with nothing staged — a non-zero exit that raises
    straight out of the tool call, and ``_react`` does not catch tool exceptions ([F6]).
    """
    from auto_research.agents.react import execute_submit
    from auto_research.sandbox.merge_flow import approve_edit as real_approve

    repo = _toolkit_repo(tmp_path)
    (repo / "demo_utils" / "tests").mkdir(parents=True, exist_ok=True)
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "tests dir", "--allow-empty")
    _git(repo, "checkout", "-q", "-b", "ai")

    mon = _RecordingMonitor()
    session = _direct_session(tmp_path, repo, approve_edit=real_approve, monitor=mon)
    _coder_edits(session.worktree)

    assert "COMMITTED" in asyncio.run(execute_submit(session)).text
    sha = _git_out(repo, "rev-parse", "HEAD").strip()
    assert session._base_ref == sha, "the landed commit IS the attempt's base now"
    assert not session.pending_changes()

    outcome = asyncio.run(execute_submit(session))   # the lead submits again

    assert not outcome.is_error
    assert "already committed" in outcome.text
    assert _git_out(repo, "rev-parse", "HEAD").strip() == sha, "the approved commit survives"
    assert not mon.of("coder.committed"), "an approved commit is not a coder slip"
    assert session.submits_used == 1, "answering a question is not a submission"


def test_a_real_follow_up_after_a_commit_still_lands(tmp_path):
    """The no-op guard keys on *nothing changed*, not on *already committed*.

    A lead that drives the coder again after a commit — a genuine follow-up — must still be able
    to gate, review and land the increment, or the guard would trade one failure for another.
    """
    from auto_research.agents.react import execute_submit
    from auto_research.sandbox.merge_flow import approve_edit as real_approve

    repo = _toolkit_repo(tmp_path)
    (repo / "demo_utils" / "tests").mkdir(parents=True, exist_ok=True)
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "tests dir", "--allow-empty")
    _git(repo, "checkout", "-q", "-b", "ai")

    session = _direct_session(tmp_path, repo, approve_edit=real_approve)
    _coder_edits(session.worktree)
    asyncio.run(execute_submit(session))
    first = _git_out(repo, "rev-parse", "HEAD").strip()

    (session.worktree / "demo_utils" / "lib" / "retbb.py").write_text("def add_retbb(i):\n    return i + 1\n")
    assert session.pending_changes()
    assert "COMMITTED" in asyncio.run(execute_submit(session)).text

    second = _git_out(repo, "rev-parse", "HEAD").strip()
    assert second != first and session._base_ref == second
    assert session.submits_used == 2


def test_a_commit_advances_the_persisted_base_ref(tmp_path):
    """The resume-time heal resets ``--hard`` to the persisted base ref, so a commit has to
    advance the file too — otherwise a hard kill after an approved commit heals *behind* it and
    the tool is silently gone from the branch."""
    from auto_research.sandbox.merge_flow import _read_persisted_base_ref, approve_edit as real_approve

    repo = _toolkit_repo(tmp_path)
    (repo / "demo_utils" / "tests").mkdir(parents=True, exist_ok=True)
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "tests dir", "--allow-empty")
    _git(repo, "checkout", "-q", "-b", "ai")
    run_dir = tmp_path / "run"
    (run_dir / "authoring").mkdir(parents=True)

    session = build_authoring_session(
        _spec(), toolkit_root=repo, worktree_base=run_dir / "authoring",
        direct_branch="ai", lead=_FakeLead(), coder=_coder_member("fake-model"),
        run_gate=_pass_gate, run_review=_pass_review,
        sdk_client_factory=lambda options: _FakeClient(), approve_edit=real_approve,
    )
    base = session._base_ref
    assert _read_persisted_base_ref(run_dir, session.target.name, session.link) == base

    _coder_edits(session.worktree)
    sha = asyncio.run(session.commit("land it"))
    assert _read_persisted_base_ref(run_dir, session.target.name, session.link) == sha != base


def test_aclose_after_a_commit_leaves_the_commit_alone(tmp_path):
    """A commit followed by nothing: ``aclose`` has no unbanked work to reset, so the commit and
    its files survive untouched. (F1: the guard is ``pending_changes()``, and a commit advances
    the base ref, so right after one there is provably nothing pending.)"""
    from auto_research.sandbox.merge_flow import approve_edit as real_approve

    repo = _toolkit_repo(tmp_path)
    (repo / "demo_utils" / "tests").mkdir(parents=True, exist_ok=True)
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "tests dir", "--allow-empty")
    _git(repo, "checkout", "-q", "-b", "ai")

    session = _direct_session(tmp_path, repo, approve_edit=real_approve)
    _coder_edits(session.worktree)
    sha = asyncio.run(session.commit("land it"))
    asyncio.run(session.aclose())

    assert _git_out(repo, "rev-parse", "HEAD").strip() == sha
    assert (repo / "demo_utils" / "lib" / "retbb.py").is_file()


# ── F1: "did this session commit?" is not "is the tree's work banked?" ────────


def _f1_session(tmp_path, repo):
    """A direct-branch session on a repo with a real ``approve_edit`` (so the base ref advances
    to a real sha and ``pending_changes`` can tell banked from unbanked)."""
    from auto_research.sandbox.merge_flow import approve_edit as real_approve

    (repo / "demo_utils" / "tests").mkdir(parents=True, exist_ok=True)
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "tests dir", "--allow-empty")
    _git(repo, "checkout", "-q", "-b", "ai")
    return _direct_session(tmp_path, repo, approve_edit=real_approve)


def test_f1_work_after_a_commit_is_reset_on_close(tmp_path):
    """THE F1 REGRESSION. One session, two tools: the first commits, the second is rejected and
    its edits are still on disk at close. Those edits must be reset.

    Observed live 2026-09-08 (slot 2): the old guard was a commit latch set by
    the first commit and never cleared, so this exact sequence exited **without** resetting. The
    rejected tool's ``lib/`` code and its ``TOOL_MANIFEST`` entry stayed in the tree; because
    ``ToolkitRegistry.reload`` discovers tools from the tree rather than from git, it became a
    callable tool and its figures reached a reviewer-accepted report.
    """
    repo = _toolkit_repo(tmp_path)
    session = _f1_session(tmp_path, repo)

    _coder_edits(session.worktree)                                   # tool 1
    sha = asyncio.run(session.commit("land tool 1"))
    assert not session.pending_changes()                 # banked

    # tool 2, in the SAME session: rejected, never committed — the shape that survived.
    rejected_lib = session.worktree / "demo_utils" / "lib" / "plotter.py"
    rejected_lib.write_text("def plot():\n    return 2\n")
    manifest = session.worktree / "demo_utils" / "skills" / "__init__.py"
    manifest.write_text('TOOL_MANIFEST = {"demo_plot": {"fn": "plot"}}\n')
    assert session.pending_changes()                     # unbanked

    asyncio.run(session.aclose())

    assert not rejected_lib.exists(), "rejected lib/ code must not survive the session"
    assert not manifest.exists(), "a rejected TOOL_MANIFEST entry must not survive: the registry "\
                                  "reloads from the tree, so leaving it makes the tool callable"
    assert _git_out(repo, "status", "--porcelain") == ""
    assert _git_out(repo, "rev-parse", "HEAD").strip() == sha, "the approved commit survives"
    assert (repo / "demo_utils" / "lib" / "retbb.py").is_file(), "tool 1's committed file survives"
    assert list((tmp_path / "wt").rglob("tool_author_failed_*.patch")), "discarded work preserved"


def test_f1_the_commit_record_survives_the_reset(tmp_path):
    """``last_commit_sha`` is the durable record ``_authoring_result`` reads to report
    ``status="committed"``. The F1 change must not clear it, or every successful commit would
    report as a failed attempt."""
    from auto_research.agents.roles import _authoring_result

    repo = _toolkit_repo(tmp_path)
    session = _f1_session(tmp_path, repo)

    _coder_edits(session.worktree)
    sha = asyncio.run(session.commit("land it"))
    (session.worktree / "demo_utils" / "lib" / "leftover.py").write_text("x = 1\n")   # unbanked
    asyncio.run(session.aclose())                                        # ... and reset away

    assert session.last_commit_sha == sha
    assert _authoring_result(session, session.tool_spec).status == "committed"


def test_f1_a_clean_close_writes_no_patch_artifact(tmp_path):
    """A session that closes with nothing unbanked writes no patch: ``_save_diff_and_reset``
    returns ``None`` for an empty diff, so the now-routine close does not litter the run dir."""
    repo = _toolkit_repo(tmp_path)
    session = _f1_session(tmp_path, repo)

    _coder_edits(session.worktree)
    asyncio.run(session.commit("land it"))
    asyncio.run(session.aclose())

    assert not list((tmp_path / "wt").rglob("tool_author_failed_*.patch"))


# ── the author's environment carries no host-tooling variables ────────────────


@pytest.mark.skipif(not jail.jail_available()[0], reason="the OS jail is required and bwrap cannot run here")
def test_author_env_drops_host_tooling_variables(tmp_path, monkeypatch):
    """Measured 2026-09-03 (run fbb93f26, seq 922): the coder ran `env | grep -i path` and read
    `CLAUDE_CODE_EXECPATH=…/anthropic.claude-code-…/claude` and a Copilot variable, inherited from
    the VS Code terminal that launched the backend. The author's shell starts from the toolkit's
    default environment's activation (sourced by the shared launcher); the science stack's own
    variables survive the filter untouched, host-tooling ones do not, whoever sets them."""
    import sys

    from auto_research import toolkit_contract
    from auto_research.config_paths import CONFIG_DIR_ENV
    from auto_research.sandbox import merge_flow
    from tests.fixtures import toolkit as fixture

    root = fixture.build_toolkit(tmp_path / "toolkit", env_base=pathlib.Path(sys.prefix).name)
    (root / "envs" / fixture.ENV_ID / "activate.sh").write_text(
        "export HEADAS=/opt/heasoft CLAUDE_CODE_EXECPATH=/ext/anthropic.claude-code/claude CLAUDECODE=1 "
        "COPILOT_OTEL_FILE_EXPORTER_PATH=/dev/null VSCODE_PID=42 TOOLPARAMS=\"$HOME/pfiles;/opt/sys\"\n")
    config = fixture.write_config(tmp_path / "config", root, analysis_prefix=pathlib.Path(sys.prefix))
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")  # the parent's key never reaches the activation
    toolkit_contract.reset()
    env = merge_flow._author_env(pathlib.Path("/tk"), home=pathlib.Path("/author/home"),
                               target=toolkit_contract.pipeline_toolkit())
    toolkit_contract.reset()
    assert env is not None
    for gone in ("CLAUDE_CODE_EXECPATH", "CLAUDECODE", "COPILOT_OTEL_FILE_EXPORTER_PATH", "VSCODE_PID"):
        assert gone not in env, gone
    assert env["HEADAS"] == "/opt/heasoft" and "ANTHROPIC_API_KEY" not in env
    assert env["PATH"].startswith(f"{sys.prefix}/bin:") and env["PYTHONPATH"].split(":")[0] == "/tk"
    assert str(root) not in env["PYTHONPATH"]  # the live toolkit never shadows the author's tree
    # The activation ran in the analysis jail; a value derived from that jail's home is on the
    # author's own jail home, where the author's process finds it.
    assert env["TOOLPARAMS"] == "/author/home/pfiles;/opt/sys"


# ══════════════════════════════════════════════ B1/B2: the coder runs beside the lead


class _SlowBackend:
    """A backend whose drive takes as long as we tell it to, and records its lifecycle order."""

    def __init__(self, events: list, *, delay: float = 0.05, fail: bool = False):
        self.events = events
        self.delay = delay
        self.fail = fail
        self.driven: list[str] = []
        self.steered: list[str] = []

    async def start(self, brief: str) -> str:
        self.events.append("connect")
        return await self.send(brief)  # the program takes its task at launch

    async def send(self, message: str) -> str:
        self.driven.append(message)
        self.events.append("drive:start")
        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.events.append("drive:cancelled")
            raise
        if self.fail:
            raise RuntimeError("Credit balance is too low")
        self.events.append("drive:end")
        return f"coder says: {message}"

    async def steer(self, message: str) -> bool:
        """Mid-turn delivery, available only while a drive is running (as on both harnesses)."""
        if self.events.count("drive:start") <= self.events.count("drive:end") + self.events.count(
            "drive:cancelled"
        ):
            return False
        self.steered.append(message)
        return True

    async def stop(self):
        self.events.append("disconnect")


def _bg_session(events, **kw):
    """An AuthoringSession with everything but the backend stubbed out."""
    from auto_research.sandbox.merge_flow import AuthoringSession

    session = object.__new__(AuthoringSession)
    session._backend = _SlowBackend(events, **kw)
    session._closed = False
    session._drive_task = None
    session._drive_status = "idle"
    session._drive_result = None
    session._drive_error = None
    session._direct_branch = None
    session._monitor = None
    session._pending_questions = []
    session._env_tools = None
    session._init_channel()
    session.tool_spec = types.SimpleNamespace(proposed_tool_name="ixpe_pcube_bands")
    return session


class _RecordingBackend(_SlowBackend):
    """Records which endpoint each turn reached; ``refuse`` makes the program's start fail."""

    def __init__(self, events: list, *, refuse: str | None = None, coming_up: float = 0, **kw):
        super().__init__(events, delay=0, **kw)
        self.refuse = refuse
        self.coming_up = coming_up  # how long the program takes to come up (or to fail to)
        self.calls: list[tuple] = []

    async def start(self, brief: str) -> str:
        from auto_research.sandbox.coder.backend import PipelineStartFailed

        self.calls.append(("start", brief))
        await asyncio.sleep(self.coming_up)
        if self.refuse:
            raise PipelineStartFailed(self.refuse)
        return await self.send(brief)

    async def reopen(self, brief: str, restored_note: str) -> str:
        self.calls.append(("reopen", brief, restored_note))
        return await self.send(f"{brief}\n\n{restored_note}")

    async def send(self, message: str) -> str:
        self.calls.append(("send", message))
        return await super().send(message)


def test_the_first_turn_starts_the_program_on_its_task_and_later_turns_send():
    """The session's first turn hands the program its task at launch (``start``), or the task and
    the restored note (``reopen``) when a submission was restored; every later turn is a ``send``."""
    events: list = []

    async def scenario(restored):
        session = _bg_session(events)
        session._backend = backend = _RecordingBackend(events)
        session.restored_submission = restored
        await session.drive("the task")
        await session.drive("the next change")
        return backend.calls, session.restored_note

    calls, _ = asyncio.run(scenario(None))
    assert [c[0] for c in calls] == ["start", "send", "send"] and calls[0] == ("start", "the task")
    assert calls[-1] == ("send", "the next change")
    calls, note = asyncio.run(scenario({"index": 2, "gate_passed": True}))
    assert calls[0] == ("reopen", "the task", note) and "Restored prior work" in note
    assert calls[-1] == ("send", "the next change") and not any(c[0] == "start" for c in calls)


class _Chain:
    """The holder's chain as the session tools see it: counts each advance."""

    def __init__(self) -> None:
        self.advances = 0

    async def advance_chain(self, session=None) -> str:
        self.advances += 1
        self.closed = session  # the link to close: the session whose program did not start
        return "Coding session 2 of 2 is open on 'next_tool'."


def test_a_program_that_does_not_start_closes_its_link_as_start_failed_at_no_submission(monkeypatch):
    """The coding program never comes up: the holder's wait closes the link once through the chain
    (whose closing sentence states the facts) and lists, word for word, the messages queued while it
    was starting (ruling R3); the failure is on the ledger as ``coder.start_failed``; a later wait says
    the program did not start, and a submit runs no gate and counts no submission."""
    from auto_research.agents import react

    events: list = []
    recorded: list = []

    class _Monitor:
        async def record(self, team, event, **kw):
            recorded.append((event, kw.get("data")))

    async def scenario():
        session = _bg_session(events)
        session._backend = backend = _RecordingBackend(events, refuse="the binary is not in the jail",
                                                       coming_up=0.1)
        session._monitor = _Monitor()
        session.submits_used, session.submit_cap = 0, 3
        gated: list = []

        async def gate():
            gated.append(1)

        session.run_gate_step = gate
        chain = _Chain()
        session.start_drive("the task")
        queued = await session.send("use the 2-8 keV band\nand say why")  # while it is coming up
        waited = await react.execute_wait_coder(session, {"timeout_s": 99}, chain)
        again = await react.execute_wait_coder(session, {"timeout_s": 99}, chain)
        submitted = await react.execute_submit(session, chain)
        # A later instruction reaches no program: the start failure is raised again, the text kept.
        from auto_research.sandbox.coder.backend import PipelineStartFailed

        with pytest.raises(PipelineStartFailed, match="the binary is not in the jail"):
            await session.drive("more")
        return session, backend, chain, queued, waited, again, submitted, gated

    session, backend, chain, queued, waited, again, submitted, gated = asyncio.run(scenario())
    assert queued == "queued"
    assert waited.text.split("]\n\n", 1)[1].startswith("Coding session 2 of 2 is open on 'next_tool'.")
    assert not waited.is_error
    assert waited.text.endswith("These messages you sent it reached no program, word for word:\n"
                                "1. use the 2-8 keV band\nand say why")
    assert "The coder session FAILED" not in waited.text
    assert chain.advances == 1 and chain.closed is session, "the link closes once, that session's"
    assert again.is_error and "submitted" not in again.text
    assert again.text.split("]\n\n", 1)[1].startswith("The coding program for ixpe_pcube_bands did not start (the binary is not in "
                                 "the jail). This is an infrastructure fault, outside the coder's work and "
                                 "yours; no review submission was used.")
    assert "did not start" in submitted.text and gated == [] and session.submits_used == 0
    assert session.start_failed_undelivered == ("use the 2-8 keV band\nand say why", "more")
    assert backend.calls == [("start", "the task")], "no turn reached a program that never started"
    assert [(e, d["cause"]) for e, d in recorded if e == "coder.start_failed"] == [("coder.start_failed", "start_failed")]
    assert session.start_failed == "the binary is not in the jail"


def test_a_start_failure_with_no_chain_claims_no_link_closed():
    """``drive_authoring``'s session has no chain: the notice says the program did not start and
    claims no link was closed (ruling R5)."""
    from auto_research.agents import react

    events: list = []

    async def scenario():
        session = _bg_session(events)
        session._backend = _RecordingBackend(events, refuse="the binary is not in the jail")
        session.start_drive("the task")
        return await react.execute_wait_coder(session, {"timeout_s": 99}, None)

    out = asyncio.run(scenario())
    assert "did not start (the binary is not in the jail)" in out.text
    assert "closed" not in out.text and "start_failed" not in out.text


def test_a_wait_over_parallel_links_closes_only_the_link_whose_program_did_not_start():
    """Two coding links run in parallel (row K5) and one program does not start: the unnamed wait
    closes that link, through the chain, by its own session, and reports the other coder's turn."""
    from auto_research.units.pipeline import execute_wait_coders

    events: list = []

    async def scenario():
        broken, working = _bg_session(events), _bg_session(events)
        broken._backend = _RecordingBackend(events, refuse="the binary is not in the jail")
        working._backend = _RecordingBackend(events)
        chain = _Chain()
        broken.start_drive("task a")
        working.start_drive("task b")
        await asyncio.sleep(0.05)
        out = await execute_wait_coders({"coder/a": broken, "coder/b": working}, {"timeout_s": 99}, chain)
        return out, chain, broken

    out, chain, broken = asyncio.run(scenario())
    assert chain.advances == 1 and chain.closed is broken
    block_a, block_b = out.text.split("[coder/a]", 1)[1].split("[coder/b]", 1)
    assert "Coding session 2 of 2 is open on 'next_tool'." in block_a
    assert "coder says: task b" in block_b and "did not start" not in block_b


def test_start_drive_returns_before_the_coder_finishes():
    """B1's whole point: the lead keeps its turn while the coder works."""
    events: list = []

    async def scenario():
        session = _bg_session(events, delay=0.2)
        session.start_drive("write the wrapper")
        # We are back immediately, and the coder has not finished.
        assert session.drive_status == "working"
        assert "drive:end" not in events
        await asyncio.sleep(0.35)
        assert session.drive_status == "stopped"
        text, error = session.take_drive_result()
        assert error is None and "write the wrapper" in text
        # Consumed once, so it is reported once.
        assert session.take_drive_result() == (None, None)

    asyncio.run(scenario())


def test_a_second_instruction_while_the_coder_works_is_refused_not_queued():
    """One conversation per warm session: interleaving two is undefined on every harness."""

    async def scenario():
        session = _bg_session([], delay=0.2)
        session.start_drive("first")
        with pytest.raises(RuntimeError, match="already working"):
            session.start_drive("second")
        await asyncio.sleep(0.3)

    asyncio.run(scenario())


def test_a_coder_that_dies_is_reported_as_an_error_not_as_narration():
    """The 2026-09-09 defect: a Claude-harness session whose credential ran out returned the
    CLI's own billing string with `is_error` discarded, and the lead spent three drives steering
    a corpse at $0 — then recorded the failure with a confidently wrong cause."""

    async def scenario():
        session = _bg_session([], delay=0.01, fail=True)
        session.start_drive("go")
        await asyncio.sleep(0.1)
        assert session.drive_status == "stopped"
        text, error = session.take_drive_result()
        assert error and "Credit balance" in error
        assert "harness error" in text

    asyncio.run(scenario())


def test_aclose_cancels_the_drive_before_it_disconnects():
    """B2 — the ordering IS the property.

    `aclose` disconnects the backend and may reset the worktree; a drive still in flight would be
    writing into that tree while it is repaired. `RunControl.interrupt` cancels only the
    registered run task, and a task created inside the session is not in that set — so it is
    cancelled and awaited here, explicitly, first.
    """
    events: list = []

    async def scenario():
        session = _bg_session(events, delay=5.0)
        session.start_drive("a long one")
        await asyncio.sleep(0.05)          # let the drive actually start
        await session.aclose()

    asyncio.run(scenario())
    assert "drive:start" in events
    assert events.index("drive:cancelled") < events.index("disconnect"), (
        f"the backend was disconnected while a drive was still in flight: {events}"
    )
    assert "drive:end" not in events, "the drive ran to completion despite being cancelled"


def test_aclose_is_still_idempotent_with_a_background_drive():
    """The interrupt path closes the session from shielded cleanup and the `finally` may still
    run afterwards; a second close must be a no-op, not a second cancel."""
    events: list = []

    async def scenario():
        session = _bg_session(events, delay=5.0)
        session.start_drive("x")
        await asyncio.sleep(0.05)
        await session.aclose()
        await session.aclose()

    asyncio.run(scenario())
    assert events.count("disconnect") == 1


def test_the_background_drive_inherits_the_cost_meter_context():
    """B7: the meter is a ContextVar, and a task created by `start_drive` inherits the context
    that created it — so the coder's spend lands in the run total exactly as when it blocked."""
    import contextvars

    marker: contextvars.ContextVar[str] = contextvars.ContextVar("marker", default="unset")
    seen: list[str] = []

    async def scenario():
        marker.set("run-42")
        session = _bg_session([], delay=0.01)

        original = session._backend.send

        async def observing(message):
            seen.append(marker.get())
            return await original(message)

        session._backend.send = observing
        session.start_drive("go")
        await asyncio.sleep(0.1)

    asyncio.run(scenario())
    assert seen == ["run-42"], "the background drive ran outside the caller's context"


# ══════════════════════════════════════════ wait_coder + queued drive_coder (2026-09-24)
#
# Slot 6 (2026-09-15): 134 checks (114 refused), 47 mid-turn steers, 31 refused submits at a
# 3-10 s cadence. The replacement is a blocking wait with early wake, and a message to a working
# coder is queued for its next turn unless the lead asks for mid-turn delivery.


def test_a_message_to_a_working_coder_is_queued_and_becomes_its_next_turn():
    events: list = []

    async def scenario():
        session = _bg_session(events, delay=0.1)
        session.start_drive("first")
        await asyncio.sleep(0.02)                   # the turn is genuinely running now
        assert await session.send("second") == "queued"
        assert session._backend.steered == [], "a plain send must not steer the running turn"
        assert session.drive_status == "working"
        await asyncio.sleep(0.35)
        assert session.drive_status == "stopped"
        assert session._backend.driven == ["first", "second"]
        text, error = session.take_drive_result()
        assert error is None and "coder says: first" in text and "coder says: second" in text

    asyncio.run(scenario())


def test_mid_turn_steers_the_running_turn():
    async def scenario():
        session = _bg_session([], delay=0.2)
        session.start_drive("first")
        await asyncio.sleep(0.02)
        assert await session.send("change course", mid_turn=True) == "steered"
        assert session._backend.steered == ["change course"]
        await asyncio.sleep(0.3)
        assert session._backend.driven == ["first"], "a steer is not a new turn"

    asyncio.run(scenario())


def test_an_answer_to_an_open_question_goes_mid_turn_without_the_flag():
    """The coder may be waiting on the answer, so it must not sit in the queue behind the turn."""

    async def scenario():
        session = _bg_session([], delay=0.2)
        session.start_drive("first")
        await asyncio.sleep(0.02)
        session.mark_question_open()
        assert await session.send("PI") == "answered"
        assert session._backend.steered == ["PI"]
        assert await session.send("and add a test") == "queued", "only the answer skips the queue"
        await asyncio.sleep(0.5)

    asyncio.run(scenario())


def test_a_send_that_races_the_turn_end_still_delivers():
    """A mid-turn steer refused because the turn just ended falls through to a new turn."""

    async def scenario():
        session = _bg_session([], delay=0.05)
        session.start_drive("first")
        await asyncio.sleep(0.15)
        assert session.drive_status == "stopped"
        assert await session.send("late", mid_turn=True) == "started"
        await asyncio.sleep(0.15)
        assert session._backend.driven == ["first", "late"]

    asyncio.run(scenario())


def _timed_wait(session, timeout):
    async def go():
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        reason = await session.wait_for_event(timeout)
        return reason, loop.time() - t0
    return go()


def test_the_wait_returns_when_the_turn_ends_not_at_its_timeout():
    async def scenario():
        session = _bg_session([], delay=0.1)
        session.start_drive("go")
        reason, waited = await _timed_wait(session, 30)
        assert reason == "turn_ended" and waited < 1.0, (reason, waited)

    asyncio.run(scenario())


def test_the_wait_returns_when_a_human_steer_arrives_for_the_lead():
    from auto_research.run_control import RunControl

    async def scenario():
        rc = RunControl()
        session = _bg_session([], delay=5.0)
        session.watch_steers(rc.steer_event("analyst_lead"))
        session.start_drive("go")
        asyncio.get_running_loop().call_later(0.1, rc.add_steer, "analyst_lead", "wrap up")
        reason, waited = await _timed_wait(session, 30)
        assert reason == "steer" and waited < 1.0, (reason, waited)
        # The wait consumed nothing: the steer is still delivered by the loop's own drain.
        assert rc.drain_steer("analyst_lead") == ["wrap up"]
        assert not rc.steer_event("analyst_lead").is_set()
        await session.aclose()

    asyncio.run(scenario())


def test_the_wait_times_out_while_the_coder_keeps_working():
    async def scenario():
        session = _bg_session([], delay=5.0)
        session.start_drive("go")
        reason, waited = await _timed_wait(session, 0.2)
        assert reason == "timeout" and 0.15 < waited < 1.0, (reason, waited)
        assert session.drive_status == "working"
        await session.aclose()

    asyncio.run(scenario())


def test_waiting_on_an_idle_coder_returns_at_once():
    async def scenario():
        session = _bg_session([], delay=5.0)
        reason, waited = await _timed_wait(session, 30)
        assert reason == "idle" and waited < 0.1

    asyncio.run(scenario())


def test_a_stop_cancels_a_pending_wait_and_leaves_no_waiter_behind():
    async def scenario():
        session = _bg_session([], delay=5.0)
        session.start_drive("go")
        before = len(asyncio.all_tasks())
        wait = asyncio.create_task(session.wait_for_event(30))
        await asyncio.sleep(0.05)
        wait.cancel()
        with pytest.raises(asyncio.CancelledError):
            await wait
        await asyncio.sleep(0)
        assert len(asyncio.all_tasks()) <= before, "a waiter task outlived the cancelled wait"
        await session.aclose()

    asyncio.run(scenario())


def test_wait_coder_reports_the_narration_and_the_time(monkeypatch):
    import auto_research.agents.react as react

    monkeypatch.setattr(react, "coder_wait_limits_s", lambda: (1, 2, 3))

    async def scenario():
        session = _bg_session([], delay=0.1)
        session.start_drive("write it")
        out = await react.execute_wait_coder(session, {"timeout_s": 99})
        assert not out.is_error
        assert out.text.startswith("[waited ") and "lowered to the 3s maximum" in out.text
        assert "coder says: write it" in out.text and "It has stopped" in out.text
        again = await react.execute_wait_coder(session, {})
        assert "nothing to wait for" in again.text, "a narration is reported once"

    asyncio.run(scenario())


def test_wait_coder_raises_a_short_timeout_to_the_floor(monkeypatch):
    """wait_coder(0) on a busy coder must hold for the floor, not answer instantly."""
    import auto_research.agents.react as react

    monkeypatch.setattr(react, "coder_wait_limits_s", lambda: (1, 2, 3))

    async def scenario():
        session = _bg_session([], delay=5.0)
        session.start_drive("go")
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        out = await react.execute_wait_coder(session, {"timeout_s": 0})
        assert loop.time() - t0 >= 0.95, "the floor was not enforced"
        assert "raised to the 1s minimum" in out.text and "still working" in out.text
        await session.aclose()

    asyncio.run(scenario())


def test_wait_coder_reports_a_dead_coder_as_an_error(monkeypatch):
    import auto_research.agents.react as react

    monkeypatch.setattr(react, "coder_wait_limits_s", lambda: (1, 2, 3))

    async def scenario():
        session = _bg_session([], delay=0.01, fail=True)
        session.start_drive("go")
        out = await react.execute_wait_coder(session, {})
        assert out.is_error and "FAILED" in out.text and "Credit balance" in out.text

    asyncio.run(scenario())


def test_submit_waits_for_the_coder_to_stop_before_the_gate(monkeypatch):
    import auto_research.agents.react as react

    monkeypatch.setattr(react, "coder_wait_limits_s", lambda: (1, 2, 30))
    seen: list = []

    async def fake_submit_now(session, cycle):
        seen.append(session.drive_status)
        return react.ToolOutcome(text="GATE FAILED — x")

    monkeypatch.setattr(react, "_submit_now", fake_submit_now)

    async def scenario():
        session = _bg_session([], delay=0.2)
        session.start_drive("finish it")
        await session.send("and the test")          # queued: the wait must span both turns
        out = await react.execute_submit(session, None)
        assert seen == ["stopped"], "the gate ran while the coder was still writing"
        assert "coder says: finish it" in out.text and "coder says: and the test" in out.text
        assert out.text.endswith("GATE FAILED — x")

    asyncio.run(scenario())


def _coder_asks(session, rc, text):
    """What the coder's ``message(to="lead")`` does: the text to the lead's inbox, the question
    marked open (``sandbox.merge_flow._make_ask_lead_handler``)."""
    rc.add_steer("analyst_lead", text, sender="coder")
    session.mark_question_open()


def test_submit_returns_a_question_instead_of_gating(monkeypatch):
    """A coder waiting on the lead would never stop; the submit hands the question back."""
    import auto_research.agents.react as react

    monkeypatch.setattr(react, "coder_wait_limits_s", lambda: (1, 2, 30))

    async def never(session, cycle):  # pragma: no cover — reaching it is the failure
        raise AssertionError("gated while the coder had an open question")

    monkeypatch.setattr(react, "_submit_now", never)

    async def scenario():
        rc = RunControl()
        session = _bg_session([], delay=5.0)
        session.watch_steers(rc.steer_event("analyst_lead"))
        session.start_drive("go")
        asyncio.get_running_loop().call_later(0.1, _coder_asks, session, rc, "PI or ENERGY?")
        out = await react.execute_submit(session, None)
        assert not out.is_error and "Not submitted" in out.text and "message" in out.text
        assert rc.drain_steer("analyst_lead") == ["PI or ENERGY?"], "the question waits in the inbox"
        await session.aclose()

    asyncio.run(scenario())


def test_a_question_wake_does_not_claim_the_coder_started_a_next_turn(monkeypatch):
    """Found live 2026-09-24 (question cell): woken by a question while the coder was still in
    its FIRST turn, the wait also said "It has already started its next turn on the message(s)
    you queued" — nothing was queued and no turn had ended."""
    import auto_research.agents.react as react

    monkeypatch.setattr(react, "coder_wait_limits_s", lambda: (1, 2, 3))

    async def scenario():
        rc = RunControl()
        session = _bg_session([], delay=5.0)
        session.watch_steers(rc.steer_event("analyst_lead"))
        session.start_drive("go")
        asyncio.get_running_loop().call_later(0.1, _coder_asks, session, rc, "PI or ENERGY?")
        out = await react.execute_wait_coder(session, {})
        assert "A message for you has arrived" in out.text
        assert "next turn" not in out.text and "has stopped" not in out.text, out.text
        await session.aclose()

    asyncio.run(scenario())


def test_a_stop_cancels_a_submit_that_is_waiting_on_the_coder(monkeypatch):
    """`/stop` cancels the run task; a submit parked in its wait must die with it, never run the
    gate afterwards, and leave no waiter behind."""
    import auto_research.agents.react as react

    monkeypatch.setattr(react, "coder_wait_limits_s", lambda: (1, 2, 30))

    async def never(session, cycle):  # pragma: no cover — reaching it is the failure
        raise AssertionError("gated after the stop")

    monkeypatch.setattr(react, "_submit_now", never)

    async def scenario():
        session = _bg_session([], delay=5.0)
        session.start_drive("go")
        before = len(asyncio.all_tasks())
        submit = asyncio.create_task(react.execute_submit(session, None))
        await asyncio.sleep(0.05)
        submit.cancel()
        with pytest.raises(asyncio.CancelledError):
            await submit
        await asyncio.sleep(0)
        assert len(asyncio.all_tasks()) <= before, "a waiter outlived the cancelled submit"
        await session.aclose()

    asyncio.run(scenario())

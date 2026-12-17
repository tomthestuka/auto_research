"""A coding link the run stopped in, restored by ``units.pipeline.Chain.restore`` over the ledger a real
session wrote (Phase 3 step 6 row K8; main's re-review ruling 7).

Quick. Each test runs a holder's chain live on the fixture toolkit (a real git checkout, the declared
toolkit contract, the real merge queue and its git trailers, a real ``RunMonitor`` ledger): it files
``author_chain`` (``agents.react.execute_author_chain``), its link opens a real ``AuthoringSession``
whose coder is the scripted Claude SDK client (the only fake: the author process), it submits
(``execute_submit``) and the runtime records what it records. The CI pipeline and the co-lead's verdict
of the live phase are the session's two seams (``_run_gate``, ``_run_review``): the real ones are
``tests/test_gate.py``'s and ``tests/test_review.py``'s, and the CLI kill cell
(``tests/test_resume_e2e.py``) runs them through a resume. The run then "dies": the ledger is read as
a kill left it (cut at a named line), and a fresh chain restores the turn from it. The holder's own
lines the door writes (the turn's start, its calls) are written through the same monitor.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from auto_research.models.types import RoleModelConfig
from auto_research.monitor import RunMonitor
from auto_research.monitor.events import read_rows
from auto_research.schemas import GateReport, ToolReviewVerdict
from tests.test_toolkits_per_unit import configure, two_toolkits  # noqa: F401 — the configured toolkit

HOLDER = "analyst_lead"


class _Holder:
    """The unit holding the chain: its identity, its ledger and its record (what ``Chain`` reads)."""

    def __init__(self, monitor: RunMonitor) -> None:
        self.agent_key = self.role = HOLDER
        self.monitor = monitor
        self.run_control = None
        self.model = SimpleNamespace(config=SimpleNamespace(provider="deepseek"))
        self.definition = SimpleNamespace(author_toolkit="research_toolkit", toolkits=())
        self.human_exchange = ()
        self.pipeline = object()  # a holder (``compaction.seat_links`` reads only its presence)

    async def _record(self, event, level=5, summary="", data=None):
        await self.monitor.record("analyst", event, level=level, summary=summary or event, actor=HOLDER,
                                  data=dict(data or {}))


class _Run:
    """One holder's run on the configured fixture toolkit, live then restored."""

    def __init__(self, tmp_path, monkeypatch, root, run_id):
        from auto_research.sandbox import merge_flow
        from auto_research.sandbox.workspace import run_dir
        from tests.invariants.drivers import _CoderScript
        from tests.doubles import ScriptedCoderClient

        self.root, self.run_id = root, run_id
        self.ledger = tmp_path / f"{run_id}.jsonl"
        self.monitor = RunMonitor(chatter=1, jsonl_path=self.ledger, run_id=run_id)
        self.holder = _Holder(self.monitor)
        self.coder = _CoderScript()
        monkeypatch.setattr(merge_flow, "_default_sdk_client_factory",
                            lambda options: ScriptedCoderClient(options, self.coder))
        self.worktree_base = run_dir(run_id) / "authoring"
        self.worktree_base.mkdir(parents=True, exist_ok=True)
        from auto_research.units.pipeline import ToolkitQueue

        self.pool = ToolkitQueue(toolkit="research_toolkit", cap=5)
        self.sessions: list = []

    def chain(self):
        from auto_research.units.pipeline import Chain, TurnChainOutcome

        chain = Chain(lead=self.holder, outcome=TurnChainOutcome(), messages=[], toolkit_root=self.root,
                      worktree_base=self.worktree_base, direct_branch="ai", pool=self.pool,
                      coder=RoleModelConfig(name="test_coder", provider="anthropic", harness="claude-agent-sdk",
                                            model="fake"))
        chain.advance_chain = chain.advance
        return chain

    async def line(self, event, data, team="run"):
        await self.monitor.record(team, event, level=5, summary=event, actor=HOLDER, data=data)

    async def file_and_open(self, chain, turn, call, *, tool=None):
        """The holder's turn ``turn`` files one link by ``author_chain`` call ``call`` (its door lines, the
        filing line, the call), and the link opens; returns its session once its coder's turn ended."""
        from auto_research.agents.react import execute_author_chain
        from auto_research.guard.turn import CALL
        from auto_research.units.pipeline import FILING_EVENT
        from tests.invariants.drivers import brief_step

        _name, arguments = brief_step(tool) if tool else brief_step()
        await self.line("unit.turn.start", {"turn": turn})
        await self.line(f"{HOLDER}.run_cycle.tool_call",
                        {"tool": "author_chain", "tool_call_id": call, "args": json.dumps(arguments)}, team="analyst")
        await self.holder._record(FILING_EVENT, data={"call": call, "first": len(chain.specs) + 1})
        token = CALL.set(call)
        try:
            outcome = await execute_author_chain(chain, arguments)
        finally:
            CALL.reset(token)
        assert not outcome.is_error, outcome.text
        await self.line(f"{HOLDER}.run_cycle.tool_result",
                        {"tool": "author_chain", "tool_call_id": call, "is_error": False}, team="analyst")
        session = chain.session
        await session._drive_task
        return session

    async def submit(self, chain, session, *, approved):
        """``submit_for_review`` on the open link, the CI pipeline and the co-lead its two seams."""
        from auto_research.agents.react import execute_submit
        from auto_research.units.pipeline import record_counts

        from tests.test_merge_flow import _PASSING_JOBS

        async def gate(worktree, spec):
            return GateReport(passed=True, jobs=_PASSING_JOBS)

        async def review(worktree, spec, gate_report, **kwargs):
            return ToolReviewVerdict(approved=approved, rationale="ok" if approved else "test the empty case",
                                     issues=[] if approved else ["test the empty case"], commit_summary="Add it")

        session._run_gate, session._run_review = gate, review
        outcome = await execute_submit(session, chain)
        await record_counts(session)
        return outcome

    def kill_at(self, through, nth=1):
        """The run dies right after the ``nth`` line named ``through``: the ledger holds the rows through
        it and nothing after (as ``tests/resume_backend.py``'s SIGKILL leaves it); returns them."""
        rows = self.rows(through=through, nth=nth)
        self.ledger.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return rows

    def rows(self, through=None, nth=1):
        """The ledger as a kill left it: every row, or the rows through the ``nth`` line named ``through``."""
        rows = list(read_rows(self.ledger))
        if through is None:
            return rows
        seen = 0
        for i, row in enumerate(rows):
            if row.get("event") == through:
                seen += 1
                if seen == nth:
                    return rows[:i + 1]
        raise AssertionError(f"no {through} line in the ledger")

    def after(self, mark):
        return list(read_rows(self.ledger))[mark:]

    def close(self):
        for session in self.sessions:
            asyncio.run(session.aclose())


def _git(root, *args):
    import subprocess

    return subprocess.run(["git", *args], cwd=str(root), check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def run(tmp_path, monkeypatch, two_toolkits, request):
    root, _beta = two_toolkits
    held = _Run(tmp_path, monkeypatch, root, f"restore-{request.node.name[-40:].replace('_', '-')}")
    yield held
    held.close()


def test_a_link_reopens_at_its_snapshots_base_with_its_submission_counted_and_no_credit(run):
    """After a submission the co-lead rejected; a sibling landed since (the tip moved): the link reopens
    at the base its snapshot was taken at, its tree holding that submission, its one submission carried
    from the ledger, its coder started again, and no credit spent (re-review rulings 1 and 7)."""
    from tests.invariants.drivers import coder_edit

    run.coder.load([coder_edit(), {}])
    live = run.chain()

    async def phase():
        session = await run.file_and_open(live, "t1", "c1")
        await run.submit(live, session, approved=False)
        return session._base_ref

    snapshot_base = asyncio.run(phase())
    (run.root / "README.md").write_text("a sibling landed\n")
    _git(run.root, "commit", "-qam", "a sibling landed")
    # The coder's refresh (row K7) had persisted the moved tip as the link's base since its snapshot.
    from auto_research.sandbox.merge_flow import _base_ref_path
    from auto_research.sandbox.merge_queue import link_name

    _base_ref_path(run.worktree_base, "research_toolkit", link_name(f"{HOLDER}/c1")).write_text(
        _git(run.root, "rev-parse", "ai"), encoding="utf-8")
    rows = run.rows()
    mark = len(rows)
    restored = run.chain()

    async def restore():
        await restored.restore(rows, HOLDER, "t1")
        (group,) = restored.groups.values()
        await group.session._drive_task
        return group

    group = asyncio.run(restore())
    run.sessions.append(group.session)
    assert group.reopened and group.session.submits_used == 1 and run.pool.spent == 1
    assert group.session.restored_submission["index"] == 1
    assert group.session.restored_submission["review_approved"] is False
    assert (group.session.worktree / "demo_utils" / "lib" / "demo_totals.py").is_file()
    later = run.after(mark)
    (reopened,) = [r for r in later if r["event"] == "pipeline.link.reopen"]
    assert reopened["data"]["outcome"] == "reopened" and reopened["data"]["submits_used"] == 1
    assert not [r for r in later if r["event"] == "pipeline.link.open"]
    # It reopened at the snapshot's base (where its patch applies); the coder's refresh then moved it
    # onto the moved tip.
    assert [r for r in later if r["event"] == "authoring.snapshot.restored"]
    (refreshed,) = [r for r in later if r["event"] == "coder.refreshed"]
    assert refreshed["data"]["from"] == snapshot_base != refreshed["data"]["to"] == _git(run.root, "rev-parse", "ai")
    assert "Restored prior work" in run.coder.briefs[-1]


def test_a_landing_cut_after_its_fast_forward_is_adopted_and_announced_once(run):
    """Killed right after ``pipeline.land``: the restore adopts the commit (never lands it again),
    records it committed under its brief and announces the chain once; a second restore over the same
    turn announces nothing again (``_recorded_results``)."""
    from tests.invariants.drivers import NEW_TOOL, coder_edit

    run.coder.load([coder_edit()])
    live = run.chain()

    async def phase():
        session = await run.file_and_open(live, "t1", "c1")
        await run.submit(live, session, approved=True)

    asyncio.run(phase())
    landed = _git(run.root, "rev-parse", "ai")
    cut = run.kill_at("pipeline.land")
    mark = len(cut)
    restored = run.chain()
    asyncio.run(restored.restore(cut, HOLDER, "t1"))
    assert not restored.groups and restored.result_of["spec1"].status == "committed"
    assert restored.result_of["spec1"].commit_sha == landed and restored.briefs["spec1"].locked_by == "commit"
    later = run.after(mark)
    assert [r["data"]["outcome"] for r in later if r["event"] == "pipeline.link.reopen"] == ["adopted"]
    assert not [r for r in later if r["event"] in ("pipeline.land.intent", "pipeline.land.queue")]
    (notice,) = [r for r in later if r["event"] == "pipeline.chain.notice"]
    assert notice["data"]["succeeded"] == [NEW_TOOL]
    assert _git(run.root, "rev-parse", "ai") == landed
    # A second restore of the same turn, over the ledger as it now stands, announces nothing again.
    again = run.chain()
    mark = len(run.rows())
    asyncio.run(again.restore(run.rows(), HOLDER, "t1"))
    assert not [r for r in run.after(mark) if r["event"] == "pipeline.chain.notice"]


def test_a_landing_whose_intent_line_was_lost_is_adopted_by_its_trailers(run):
    """Killed with the queue line the last of its landing (the intent line lost): the authoring branch
    holds the commit naming this run and link, so it is adopted, never landed again (ruling 12)."""
    from tests.invariants.drivers import coder_edit

    run.coder.load([coder_edit()])
    live = run.chain()
    asyncio.run(run.file_and_open(live, "t1", "c1"))
    asyncio.run(run.submit(live, live.session, approved=True))
    landed = _git(run.root, "rev-parse", "ai")
    cut = run.kill_at("pipeline.land.queue")
    mark = len(cut)
    restored = run.chain()
    asyncio.run(restored.restore(cut, HOLDER, "t1"))
    later = run.after(mark)
    assert [(r["data"]["outcome"], r["data"]["sha"]) for r in later if r["event"] == "pipeline.link.reopen"] == [
        ("adopted", landed)]
    assert _git(run.root, "rev-parse", "ai") == landed


def test_an_adoption_whose_session_cannot_be_rebuilt_is_still_recorded_committed_once(run, monkeypatch):
    """Ruling 4: the commit on the branch is the fact. A session that will not rebuild leaves the link
    recorded committed from the record (``_adopt_on_record``), its receipt version the reviewed one."""
    from auto_research.units.pipeline import Chain
    from tests.invariants.drivers import coder_edit

    run.coder.load([coder_edit()])
    live = run.chain()
    asyncio.run(run.submit(live, asyncio.run(run.file_and_open(live, "t1", "c1")), approved=True))
    cut = run.kill_at("pipeline.land")
    mark = len(cut)

    async def refuse(self, spec):
        raise RuntimeError("the worktree could not be opened")

    monkeypatch.setattr(Chain, "_build_session", refuse)
    restored = run.chain()
    asyncio.run(restored.restore(cut, HOLDER, "t1"))
    assert restored.result_of["spec1"].status == "committed"
    assert [r.status for r in restored.outcome.authored].count("committed") == 1
    later = run.after(mark)
    assert [r["data"]["outcome"] for r in later if r["event"] == "pipeline.link.reopen"] == ["adopted"]
    assert [r["data"]["result"]["status"] for r in later if r["event"] == "analyst.tool.authored"] == ["committed"]


def test_a_link_reads_only_its_own_lines_when_an_earlier_link_shared_its_name(run):
    """Review K8-6: an earlier turn's link of the same group name landed; this turn's link opened and the
    run died. Its landing state is its own (open), so it reopens and never adopts the other commit."""
    from tests.invariants.drivers import coder_edit

    run.coder.load([coder_edit(), {}, {}])
    first = run.chain()
    asyncio.run(run.submit(first, asyncio.run(run.file_and_open(first, "t1", "c1")), approved=True))
    asyncio.run(first.close())
    second = run.chain()
    asyncio.run(run.file_and_open(second, "t2", "c1", tool="band_totals_again"))
    rows = run.rows()
    mark = len(rows)
    restored = run.chain()

    async def restore():
        await restored.restore(rows, HOLDER, "t2")
        (group,) = restored.groups.values()
        await group.session._drive_task
        return group

    run.sessions.append(asyncio.run(restore()).session)
    assert [r["data"]["outcome"] for r in run.after(mark) if r["event"] == "pipeline.link.reopen"] == ["reopened"]


def test_an_account_wide_failure_during_a_restore_is_the_runs_incident(run, monkeypatch):
    """Review K8-1: what hits every agent is raised, never recorded as the link's failure."""
    from auto_research.units.pipeline import Chain
    from tests.invariants.drivers import coder_edit

    run.coder.load([coder_edit()])
    asyncio.run(run.file_and_open(run.chain(), "t1", "c1"))
    rows = run.rows()

    class AccountWide(RuntimeError):
        account_wide = True

    async def fail(self, spec):
        raise AccountWide("the account's credit is spent")

    monkeypatch.setattr(Chain, "_build_session", fail)
    mark = len(rows)
    with pytest.raises(AccountWide):
        asyncio.run(run.chain().restore(rows, HOLDER, "t1"))
    assert not [r for r in run.after(mark) if r["event"] == "analyst.tool.authored"]


def test_a_reopened_link_whose_program_fails_to_start_gives_no_credit_back(run):
    """Review K8-2: the credit was spent when the link first opened; a start failure after the reopen
    closes it as start_failed with no refund."""
    from tests.invariants.drivers import coder_edit

    run.coder.load([coder_edit(), {}])
    asyncio.run(run.file_and_open(run.chain(), "t1", "c1"))
    rows = run.rows()
    restored = run.chain()

    async def restore_then_fail():
        await restored.restore(rows, HOLDER, "t1")
        (group,) = restored.groups.values()
        await group.session._drive_task
        group.session.start_failed = "the CLI did not start"
        await restored._close_current(group)

    mark = len(rows)
    asyncio.run(restore_then_fail())
    assert run.pool.spent == 1
    assert not [r for r in run.after(mark) if r["event"] == "pipeline.link.refund"]


def test_seat_links_reads_a_reopened_links_sessions_as_one_link(run):
    """``compaction.seat_links``: the session the restore built again for link 1 is link 1, so the
    holder's next compaction forks no link that the restore closed."""
    from auto_research.agents.compaction import seat_links
    from tests.invariants.drivers import coder_edit

    run.coder.load([coder_edit()])
    live = run.chain()
    asyncio.run(run.submit(live, asyncio.run(run.file_and_open(live, "t1", "c1")), approved=True))
    asyncio.run(run.chain().restore(run.kill_at("pipeline.land"), HOLDER, "t1"))
    links = seat_links(run.holder)
    assert len(links) == 1 and links[0]["status"] == "committed", links


def test_a_stopped_link_restores_naming_the_work_its_stop_saved_and_stays_one_link(run):
    """Re-review ruling 2: a ``/stop`` saves the coder's work after its last submission as a patch (the
    stop's cleanup); the resume reopens the link naming that patch to its coder, and ``seat_links``
    reads the stopped link and its reopened session as one link."""
    from auto_research.agents.compaction import seat_links
    from tests.invariants.drivers import coder_edit

    run.coder.load([coder_edit(), {}])
    live = run.chain()

    async def until_the_stop():
        session = await run.file_and_open(live, "t1", "c1")
        await run.submit(live, session, approved=False)
        (session.worktree / "demo_utils" / "lib" / "later.py").write_text("LATER = 1\n")  # after its submission
        run.holder.run_control = SimpleNamespace(stop_requested=True, fatal=None, unclosed_sessions=[],
                                                 authoring_sessions={})
        await live.close()  # the turn ends with the run: the link is recorded stopped
        await session.aclose()  # the stop's cleanup: the tree's work saved as a patch
        run.holder.run_control = None
        return session.reset_patch

    patch = asyncio.run(until_the_stop())
    assert patch is not None and "later.py" in patch.read_text(encoding="utf-8")
    rows = run.rows()
    restored = run.chain()

    async def restore():
        await restored.restore(rows, HOLDER, "t1")
        (group,) = restored.groups.values()
        await group.session._drive_task
        return group

    group = asyncio.run(restore())
    run.sessions.append(group.session)
    assert group.session.restored_submission["pruned"] == str(patch)
    assert str(patch) in run.coder.briefs[-1]
    links = seat_links(run.holder)
    assert len(links) == 1 and links[0]["status"] == "open", links


def test_a_landed_commit_is_never_recorded_failed_even_when_its_record_faults(run, monkeypatch):
    """Re-review ruling 3: the session will not rebuild and the record from the ledger faults too; the
    link is still committed, never a failed link."""
    from auto_research.units.pipeline import Chain
    from tests.invariants.drivers import coder_edit

    run.coder.load([coder_edit()])
    live = run.chain()
    asyncio.run(run.submit(live, asyncio.run(run.file_and_open(live, "t1", "c1")), approved=True))
    cut = run.kill_at("pipeline.land")

    async def refuse(self, *args, **kwargs):
        raise RuntimeError("a write fault")

    monkeypatch.setattr(Chain, "_build_session", refuse)
    monkeypatch.setattr(Chain, "_adopt_on_record", refuse)
    restored = run.chain()
    asyncio.run(restored.restore(cut, HOLDER, "t1"))
    assert restored.result_of["spec1"].status == "committed"
    later = run.after(len(cut))
    assert [r["data"]["outcome"] for r in later if r["event"] == "pipeline.link.reopen"] == ["adopted"]
    assert not [r for r in later if r["event"] == "analyst.tool.authored"
                and r["data"]["result"]["status"] == "failed"]


# ── a link that waited in the merge queue, landed again at the restart (module stage_retry) ─────────


def _queued_at_the_stop(run, live, session):
    """The run stops while the link's approved change waits in the merge queue: another landing holds
    the toolkit's lock (``merge_queue.toolkit_lock``), and the stop's cancel ends the holder's call after
    the queue line. Nothing landed; the submission in flight wrote no counts line."""
    from auto_research.sandbox.merge_queue import QUEUE_EVENT, toolkit_lock

    async def go():
        async with toolkit_lock("research_toolkit"):
            call = asyncio.ensure_future(run.submit(live, session, approved=True))
            async with asyncio.timeout(20):  # a hang guard
                while not [r for r in run.rows() if r.get("event") == QUEUE_EVENT]:
                    await asyncio.sleep(0.02)
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call

    asyncio.run(go())


def _restored_ci(monkeypatch, answers):
    """The CI pipeline of the sessions the restore builds (``gate.run_gate``, the default gate hook's): its
    n-th run answered by ``answers[n]``, ``None`` a pass over the tree's changeset as the real one reads
    it (``gate.changeset_manifest``, what binds the queued verdict)."""
    from auto_research.sandbox import gate
    from tests.test_merge_flow import _PASSING_JOBS

    answers = list(answers)

    async def run_gate(worktree, spec, **kwargs):
        answer = answers.pop(0) if answers else None
        return answer if answer is not None else GateReport(
            passed=True, jobs=_PASSING_JOBS, manifest=gate.changeset_manifest(worktree, kwargs.get("target")))

    monkeypatch.setattr(gate, "run_gate", run_gate)


def test_a_counted_landing_give_back_at_the_restart_is_on_the_ledger_for_the_next_resume(run, monkeypatch,
                                                                                       tmp_path):
    """The run stopped while a link waited to land; at the restart its landing is charged, the base has
    moved and the landing's CI run there cannot judge the change, retries spent: the give-back counts the
    submission (main's ruling Q2). The restart's reopen line and a counts line hold the charge, so a second
    stop and resume reopens the link with it."""
    from auto_research.run_control import RunControl
    from tests.invariants.drivers import coder_edit
    from tests.test_stage_retry import _infra_gate, stage_retries

    stage_retries(tmp_path, monkeypatch, retries=0, wait_s=0)
    run.coder.load([coder_edit(), {}])
    live = run.chain()
    session = asyncio.run(run.file_and_open(live, "t1", "c1"))
    _queued_at_the_stop(run, live, session)
    (run.root / "README.md").write_text("a sibling landed\n")
    _git(run.root, "commit", "-qam", "a sibling landed")
    _restored_ci(monkeypatch, [None, _infra_gate("passing")])
    rows = run.rows()
    mark = len(rows)
    run.holder.run_control = RunControl()
    first = run.chain()
    asyncio.run(first.restore(rows, HOLDER, "t1"))
    (group,) = first.groups.values()
    later = run.after(mark)
    assert group.session.submits_used == 1
    (returned,) = [r["data"] for r in later if r["event"] == "pipeline.land.returned"]
    assert returned["reason"] == "infrastructure" and returned["counted"] is True, returned
    (reopened,) = [r["data"] for r in later if r["event"] == "pipeline.link.reopen"]
    assert reopened["outcome"] == "reopened" and reopened["submits_used"] == 1, reopened
    counts = [r["data"] for r in later if r["event"] == "pipeline.link.counts"]
    assert counts and counts[-1]["submits_used"] == 1, counts
    # A second stop before the holder submits again (its cleanup closes the session); the next resume
    # reopens the link with the charge.
    asyncio.run(group.session.aclose())
    rows = run.rows()
    second = run.chain()

    async def restore():
        await second.restore(rows, HOLDER, "t1")
        (again,) = second.groups.values()
        await again.session._drive_task
        return again

    again = asyncio.run(restore())
    run.sessions.append(again.session)
    assert again.session.submits_used == 1


@pytest.mark.parametrize("spent", [False, True], ids=["retried", "spent"])
def test_a_queued_links_restored_ci_run_retries_a_passing_infrastructure_failure(run, monkeypatch, tmp_path,
                                                                                spent):
    """At the restart the CI pipeline runs again on the queued link's restored tree and cannot judge it (a
    passing cause outside the change): its gate stage runs it again in place and the link lands; with its
    retry spent the holder is told the CI pipeline could not judge the restored tree, naming the cause, and
    the submission is not charged (nothing landed; a submission in flight is not charged)."""
    from auto_research.run_control import RunControl
    from tests.invariants.drivers import coder_edit
    from tests.test_stage_retry import _infra_gate, stage_retries

    stage_retries(tmp_path, monkeypatch, retries=1, wait_s=0)
    run.coder.load([coder_edit()])
    live = run.chain()
    session = asyncio.run(run.file_and_open(live, "t1", "c1"))
    _queued_at_the_stop(run, live, session)
    _restored_ci(monkeypatch, [_infra_gate("passing"), _infra_gate("passing") if spent else None])
    rows = run.rows()
    mark = len(rows)
    run.holder.run_control = RunControl()
    restored = run.chain()
    asyncio.run(restored.restore(rows, HOLDER, "t1"))
    later = run.after(mark)
    retries = [r["data"] for r in later if r["event"] == "pipeline.stage.retry"]
    assert [(r["stage"], r["attempt"]) for r in retries] == [("gate", 1)], retries
    (reopened,) = [r["data"] for r in later if r["event"] == "pipeline.link.reopen"]
    (told,) = run.holder.run_control.drain_steer(HOLDER)
    if spent:
        (group,) = restored.groups.values()
        run.sessions.append(group.session)
        assert reopened["outcome"] == "reopened" and reopened["submits_used"] == 0, reopened
        assert group.session.submits_used == 0
        assert "could not judge its restored tree" in told and "the throwaway store did not start" in told, told
        assert "does not pass on its restored tree" not in told, told
    else:
        assert reopened["outcome"] == "landed", reopened
        assert restored.result_of["spec1"].status == "committed"

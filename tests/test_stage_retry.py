"""Module stage_retry (user ruling 2026-12-17): each stage of a coding link's submission retries its own
infrastructure failure, keeping everything upstream; the holder's submission is counted once.

```
holder ─ submit_for_review ─► [gate] ─pass─► [review] ─approve─► [commit] ─► COMMITTED
   gate infrastructure "passing"         ─► the gate runs again on the same tree
   co-lead fails on a passing cause      ─► a fresh review turn, same tree, same gate report
   retries spent                         ─► one failure naming the stage and cause, counted
   a recurring cause                     ─► no retry, counted (unchanged)
```

Row SR1: the gate and review stages of ``submit_for_review`` and ``respond_to_review``
(``AuthoringSession.gate_stage`` / ``review_stage``, tenacity under the one setting
``tool_author_stage_retries: {retries, wait_s}``; each retry a ``pipeline.stage.retry`` ledger row).
Row SR2: the landing's re-gate and re-review at a moved base (``merge_queue._land``) use the same stages.

Driven through production's entry points: the oracle's ``run_chain`` (a run's coding link, its co-lead a
unit whose model is scripted), ``tests/test_chain_advance.py``'s holder cycle (its CI verdict and co-lead
verdicts as that file injects them), ``tests/test_coder_ci_run.py``'s session under the run's ``/stop``, and
``tests/test_merge_queue.py``'s landings on a real toolkit. Faked only: the co-lead's and holder's models,
the coder's client and the CI pipeline's report or its pytest process.
"""

from __future__ import annotations

import asyncio
import shutil
import time

import pytest
import yaml

from auto_research.models import ModelResponse
from tests.test_merge_queue import kit  # noqa: F401 — the landing tests' toolkit (fixture)
from tests.test_toolkits_per_unit import configure  # noqa: F401 — the fixture ``kit`` needs

RETRY_EVENT = "pipeline.stage.retry"


def stage_retries(tmp_path, monkeypatch, *, retries: int = 2, wait_s: float = 0) -> None:
    """This process configured with ``tool_author_stage_retries`` over the configuration it reads now
    (a copy of it, the setting added), as a run's ``orchestration.yaml`` holds it."""
    from auto_research.config_paths import CONFIG_DIR_ENV, config_dir

    folder = tmp_path / "stage_retry_config"
    shutil.copytree(config_dir(), folder, dirs_exist_ok=True)
    path = folder / "orchestration.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data = dict(data or {})
    data["tool_author_stage_retries"] = {"retries": retries, "wait_s": wait_s}
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    monkeypatch.setenv(CONFIG_DIR_ENV, str(folder))


def _infra_gate(kind: str = "passing"):
    """A CI pipeline's report that could not judge the change (``GateReport.infrastructure``)."""
    from auto_research.sandbox import gate
    from auto_research.schemas import GATE_JOBS, CheckResult, GateJob, GateReport

    return GateReport(
        passed=False, jobs=tuple(GateJob(name=j, status="fail" if j == "tests" else "pass") for j in GATE_JOBS),
        layer_b=[CheckResult(name=gate.INFRA_STORE_START if kind == "passing" else gate.INFRA_REAL_STORE,
                             layer="B", passed=False, detail="the throwaway store did not start (boom)")],
        infrastructure=kind)


def _rows(events, name=RETRY_EVENT):
    """The data of each ledger row ``name`` among ``events`` (dict rows of a ledger, or a recorder's pairs)."""
    out = []
    for row in events:
        if isinstance(row, tuple):
            event, data = row
        else:
            event, data = row.get("event"), row.get("data") or {}
        if event == name:
            out.append(data)
    return out


# ── SR1 through a run's coding link (the oracle's chain) ─────────────────────────────────────────────


def _transient() -> ModelResponse:
    """A co-lead model call its vendor ended early: the review turn ends unfiled, a passing cause."""
    return ModelResponse(content="", stop="transient")


def _colead_turns(rows):
    return [r for r in rows if r.get("event") == "unit.turn.start" and str(r.get("actor", "")).endswith("_colead")]


def test_a_colead_failing_twice_on_a_passing_cause_is_restarted_and_the_one_submission_commits(tmp_path):
    """Step 7 link 3's case: the co-lead's review ends without a verdict on a cause outside the change, twice;
    the review stage starts a fresh review turn of the same co-lead over the same tree and the same CI
    report, and the third approves. One CI run, one submission, one COMMITTED, two retry rows; the third
    turn's model call carries nothing of the failed ones."""
    from tests.invariants.drivers import review_script, run_chain

    chain = asyncio.run(run_chain(tmp_path, colead=[_transient(), _transient(), *review_script(True)], submits=1,
                                  config={"tool_author_stage_retries": {"retries": 2, "wait_s": 0}}))
    assert chain.lead.error is None, chain.lead.error
    (only,) = chain.lead.results_named("submit_for_review")
    assert "COMMITTED" in only.text and not only.is_error, only.text
    assert len(chain.lead.commits()) == 1
    rows = chain.run.ledger_events()
    assert len([r for r in rows if r.get("event") == "gate.start"]) == 1, "the CI pipeline ran once"
    assert len(_colead_turns(rows)) == 3, "three review turns of the one co-lead"
    retries = _rows(rows)
    assert [(r["stage"], r["attempt"]) for r in retries] == [("review", 1), ("review", 2)], retries
    assert all("transient" in r["cause"] and "link" in r and "wait_s" in r for r in retries), retries
    counts = _rows(rows, "pipeline.link.counts")
    assert counts and counts[-1]["submits_used"] == 1, counts
    assert set(counts[-1]) >= {"submits_used", "debates_used"} and "colead_refunds" not in counts[-1], counts
    third = chain.run.colead_calls()[2]
    assert [getattr(m, "role", None) for m in third.messages] == ["system", "user"], third.messages


@pytest.mark.slow
def test_a_colead_shell_that_does_not_start_is_restarted_with_a_fresh_review_turn(tmp_path, monkeypatch):
    """The failure the ruling answers: the co-lead's shell does not start on its first review turn (the
    shell server's process start fails once; ``units.colead.ShellStartFailed``, answered as an unfiled
    verdict, stop ``infrastructure``). The review stage starts a fresh review turn; its shell starts, it
    runs a command and approves: one CI run, one submission, one COMMITTED, one retry row naming the start
    failure. Slow: the second turn's shell is a real, jailed server."""
    from auto_research.sandbox.mcp_client import MCPToolClient
    from tests.invariants.drivers import review_script, run_chain

    real = MCPToolClient.start
    starts = {"n": 0}

    async def start_once_failing(self):
        """The shell server's process start (outside the code under test): the co-lead's first one fails (a
        review turn's shell starts in its host task, ``units.colead._ReviewShell``; the launch's probes
        start theirs elsewhere)."""
        if asyncio.current_task().get_name() == "review shell":
            starts["n"] += 1
            if starts["n"] == 1:
                raise OSError("the shell server's process did not start (boom)")
        return await real(self)

    monkeypatch.setattr(MCPToolClient, "start", start_once_failing)
    shell = [("mcp_builtin_bash_exec", {"command": "ls"})]
    chain = asyncio.run(run_chain(tmp_path, colead=[shell, shell, *review_script(True)], submits=1,
                                  config={"tool_author_stage_retries": {"retries": 2, "wait_s": 0}}))
    assert chain.lead.error is None, chain.lead.error
    (only,) = chain.lead.results_named("submit_for_review")
    assert "COMMITTED" in only.text and not only.is_error, only.text
    assert len(chain.lead.commits()) == 1
    rows = chain.run.ledger_events()
    assert len([r for r in rows if r.get("event") == "gate.start"]) == 1, "the CI pipeline ran once"
    assert len(_colead_turns(rows)) == 2, "two review turns of the one co-lead"
    assert starts["n"] == 2, starts
    ran = [r["data"] for r in rows if str(r.get("actor", "")).endswith("_colead")
           and str(r.get("event", "")).endswith(".tool_result") and r["data"].get("tool") == "mcp_builtin_bash_exec"]
    assert len(ran) == 1 and not ran[0]["is_error"], ran  # the fresh turn's shell ran its command
    retries = _rows(rows)
    assert [(r["stage"], r["attempt"]) for r in retries] == [("review", 1)], retries
    assert "shell did not start" in retries[0]["cause"] and "boom" in retries[0]["cause"], retries
    assert _rows(rows, "pipeline.link.counts")[-1]["submits_used"] == 1


def test_spent_review_retries_are_one_counted_failure_naming_the_stage(tmp_path):
    """Retries 2: three review turns end unfiled on a passing cause; the holder reads one failure naming the
    co-lead review, its cause and its 3 attempts, counted; its next submission is reviewed and commits."""
    from tests.invariants.drivers import review_script, run_chain

    colead = [_transient(), _transient(), _transient(), *review_script(True)]
    chain = asyncio.run(run_chain(tmp_path, colead=colead, submits=2, config={
        "tool_author_submit_cap": 2, "tool_author_stage_retries": {"retries": 2, "wait_s": 0}}))
    first, second = chain.lead.results_named("submit_for_review")[:2]
    assert first.is_error and "co-lead review" in first.text and "transient" in first.text, first.text
    assert "3 attempts" in first.text and "this call counts against your budget" in first.text, first.text
    assert "COMMITTED" in second.text, second.text
    rows = chain.run.ledger_events()
    assert len([r for r in rows if r.get("event") == "gate.start"]) == 2
    assert [r["attempt"] for r in _rows(rows)] == [1, 2]
    assert _rows(rows, "pipeline.link.counts")[-1]["submits_used"] == 2


def test_a_colead_failure_likely_to_recur_is_not_retried(tmp_path):
    """Guard (unchanged classification): a refusal stop is likely to recur, so the review stage does not
    retry it; the holder reads it once, counted, and its next submission commits."""
    from tests.invariants.drivers import review_script, run_chain

    colead = [ModelResponse(content="", stop="refusal"), *review_script(True)]
    chain = asyncio.run(run_chain(tmp_path, colead=colead, submits=2, config={
        "tool_author_submit_cap": 2, "tool_author_stage_retries": {"retries": 2, "wait_s": 0}}))
    first, second = chain.lead.results_named("submit_for_review")[:2]
    assert first.is_error and "refused" in first.text and "counts against your budget" in first.text, first.text
    assert "COMMITTED" in second.text, second.text
    rows = chain.run.ledger_events()
    assert _rows(rows) == [] and len(_colead_turns(rows)) == 2


# ── SR1 through the holder's cycle (its CI report and co-lead injected) ─────────────────────────────


def _gate_sequence(monkeypatch, reports):
    """The holder cycle's CI pipeline: each call answered by the next of ``reports`` (``None``: a pass)."""
    import tests.test_chain_advance as chain

    real = chain._pass_gate
    reports = list(reports)

    async def gate(worktree, spec):
        report = reports.pop(0) if reports else None
        return report if report is not None else await real(worktree, spec)

    monkeypatch.setattr(chain, "_pass_gate", gate)


def test_a_passing_ci_infrastructure_failure_reruns_the_ci_on_the_same_tree(tmp_path, monkeypatch):
    """The CI pipeline could not judge the change (its throwaway store did not start): the gate stage runs it
    again on the same tree within the one submission; it passes, the co-lead reviews once, it commits."""
    import tests.test_chain_advance as chain
    from tests.doubles import EventRecorder
    from tests.test_colead_failure import ONE

    stage_retries(tmp_path, monkeypatch, retries=2, wait_s=0)
    _gate_sequence(monkeypatch, [_infra_gate("passing")])
    recorder = EventRecorder()
    outcome, model, built, queries, reviews, *_ = chain._cycle(
        tmp_path, monkeypatch, [[ONE], [chain.SUBMIT], *chain.FINISH], verdicts=[True], monitor=recorder)
    (said,) = model.seen[2][1]
    assert "COMMITTED" in said, said
    assert [r.status for r in outcome.authored] == ["committed"]
    assert len(model.gate_specs) == 2 and len(reviews) == 1
    assert built[0][1].submits_used == 1
    retries = _rows(recorder.events)
    assert [(r["stage"], r["attempt"]) for r in retries] == [("gate", 1)], retries
    assert "the throwaway store did not start (boom)" in retries[0]["cause"]


def test_spent_ci_retries_are_one_counted_failure_naming_the_stage(tmp_path, monkeypatch):
    """Retries 2: the CI pipeline cannot judge the change three times; the holder reads one failure naming the
    CI pipeline, its cause and its 3 attempts, counted, and no review ran; the next submission commits."""
    import tests.test_chain_advance as chain
    from tests.test_colead_failure import ONE

    stage_retries(tmp_path, monkeypatch, retries=2, wait_s=0)
    _gate_sequence(monkeypatch, [_infra_gate("passing")] * 3)
    outcome, model, built, queries, reviews, *_ = chain._cycle(
        tmp_path, monkeypatch, [[ONE], [chain.SUBMIT], [chain.SUBMIT], *chain.FINISH], verdicts=[True])
    (said,) = model.seen[2][1]
    assert "The CI pipeline could not judge the change: the throwaway store did not start (boom)" in said, said
    assert "3 attempts" in said and "this call counts against your budget" in said, said
    assert [r.status for r in outcome.authored] == ["committed"]
    assert len(model.gate_specs) == 4 and len(reviews) == 1
    assert built[0][1].submits_used == 2


def test_a_recurring_ci_infrastructure_failure_is_not_retried(tmp_path, monkeypatch):
    """Guard (unchanged classification): a CI fault likely to recur until a human acts is said once and
    counted; the gate stage does not run it again."""
    import tests.test_chain_advance as chain
    from tests.test_colead_failure import ONE

    stage_retries(tmp_path, monkeypatch, retries=2, wait_s=0)
    _gate_sequence(monkeypatch, [_infra_gate("recurring")])
    outcome, model, built, *_ = chain._cycle(
        tmp_path, monkeypatch, [[ONE], [chain.SUBMIT], [chain.SUBMIT], *chain.FINISH], verdicts=[True])
    (said,) = model.seen[2][1]
    assert "likely to recur" in said and "counts against your budget" in said, said
    assert len(model.gate_specs) == 2 and built[0][1].submits_used == 2


class _VendorError(Exception):
    """A provider error as an SDK raises it: a status code and a message (outside the code under test)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status


class _RecordingColead:
    """The co-lead's model: one turn per review that files the verdict (``True``/``False``) or raises (an
    exception), keeping what each call was sent."""

    def __init__(self, verdicts):
        self.verdicts = list(verdicts)
        self.sent: list[list] = []

    async def call(self, messages, **_kwargs):
        from tests.test_colead_verdict_filed import filing

        self.sent.append(list(messages))
        verdict = self.verdicts.pop(0)
        if isinstance(verdict, BaseException):
            raise verdict
        return filing({
            "approved": verdict, "rationale": "ok" if verdict else "the edge case is untested",
            "issues": [] if verdict else ["edge case untested"],
            "commit_summary": "Add tool_0" if verdict else "",
        })


def _recording_hook(verdicts):
    from auto_research.sandbox.review import make_review_hook
    from auto_research.units.colead import AnalystColeadAgent

    model = _RecordingColead(verdicts)
    return make_review_hook(AnalystColeadAgent(model=model, prompt="co-lead"), author_provider="anthropic"), model


def test_a_rebuttal_review_failing_on_a_passing_cause_is_restarted_with_the_rebuttal(tmp_path, monkeypatch):
    """``respond_to_review``: the co-lead's reconsideration fails on an overloaded vendor; the review stage
    starts a fresh turn carrying the same rebuttal and prior verdict, which is persuaded; one debate turn
    counted, one commit."""
    import tests.test_chain_advance as chain
    from tests.test_colead_failure import ONE

    stage_retries(tmp_path, monkeypatch, retries=2, wait_s=0)
    hook, colead = _recording_hook([False, _VendorError(529, "overloaded"), True])
    outcome, model, built, *_ = chain._cycle(
        tmp_path, monkeypatch, [[ONE], [chain.SUBMIT], [chain.REBUT], *chain.FINISH], verdicts=[],
        review_hook=hook)
    (said,) = model.seen[3][1]
    assert "PERSUADED" in said and "COMMITTED" in said, said
    assert [r.status for r in outcome.authored] == ["committed"]
    assert built[0][1].debates_used == 1 and built[0][1].submits_used == 1
    restarted = colead.sent[2]
    assert [m.role for m in restarted] == ["system", "user"], restarted
    assert chain.REBUT[1]["message"] in restarted[-1].content
    # The prior verdict the rebuttal answers, as the failed turn had it.
    assert "the edge case is untested" in restarted[-1].content, restarted[-1].content
    assert "edge case untested" in restarted[-1].content, restarted[-1].content


def test_a_persuaded_colead_whose_ci_rerun_cannot_judge_is_rerun_in_place(tmp_path, monkeypatch):
    """A persuaded co-lead re-runs the CI pipeline before committing; that run could not judge the change, so
    the gate stage runs it again in place (no 'submit again'); it passes and the change commits."""
    import tests.test_chain_advance as chain
    from tests.test_colead_failure import ONE

    stage_retries(tmp_path, monkeypatch, retries=2, wait_s=0)
    _gate_sequence(monkeypatch, [None, _infra_gate("passing")])
    hook, _ = _recording_hook([False, True])
    outcome, model, built, *_ = chain._cycle(
        tmp_path, monkeypatch, [[ONE], [chain.SUBMIT], [chain.REBUT], *chain.FINISH], verdicts=[],
        review_hook=hook)
    (said,) = model.seen[3][1]
    assert "COMMITTED" in said, said
    assert len(model.gate_specs) == 3
    assert built[0][1].debates_used == 1 and built[0][1].submits_used == 1


def test_the_stage_retries_are_one_setting_and_the_refunds_are_gone(tmp_path, monkeypatch):
    """Retries 0 (read at the call): a passing co-lead failure is not retried, and the holder reads it as
    spent, counted. The two refund settings and their counters are gone; the K8 counters are two."""
    import tests.test_chain_advance as chain
    from auto_research.config_paths import repo_config_dir
    from auto_research.units.pipeline import COUNTERS
    from tests.doubles import EventRecorder
    from tests.test_colead_failure import ONE

    stage_retries(tmp_path, monkeypatch, retries=0, wait_s=0)
    hook, colead = _recording_hook([_VendorError(529, "busy"), True])
    recorder = EventRecorder()
    outcome, model, built, *_ = chain._cycle(
        tmp_path, monkeypatch, [[ONE], [chain.SUBMIT], [chain.SUBMIT], *chain.FINISH], verdicts=[],
        review_hook=hook, monitor=recorder)
    (said,) = model.seen[2][1]
    assert "busy" in said and "this call counts against your budget" in said, said
    assert _rows(recorder.events) == [] and len(colead.sent) == 2
    assert built[0][1].submits_used == 2
    assert COUNTERS == ("submits_used", "debates_used")
    assert not hasattr(built[0][1], "colead_refunds") and not hasattr(built[0][1], "infra_refunds")
    example = yaml.safe_load((repo_config_dir() / "orchestration.yaml.example").read_text(encoding="utf-8"))
    assert example["tool_author_stage_retries"] == {"retries": 2, "wait_s": 10}
    assert "tool_author_colead_refunds" not in example and "tool_author_infra_refunds" not in example


# ── SR1 under the run's /stop ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("where", ["attempt", "wait"])
def test_a_stop_during_a_stage_retry_charges_nothing(tmp_path, monkeypatch, where):
    """The human's ``/stop`` lands while the gate stage retries: during its second CI run (``attempt``), or
    during the wait before it (``wait``, ``wait_s`` 30). The lead's call ends as the stop's cancel ends it:
    unanswered, no ``pipeline.link.counts``, the submission not counted; a stop in the wait does not sit the
    wait out. Built as ``tests/test_coder_ci_run.py``'s stop at a submission's gate; bounds are hang guards
    except the wait's, which is the point."""
    from auto_research.sandbox.gate import CiStopped
    from auto_research.units.pipeline import COUNTS_EVENT, session_tools
    from tests.doubles import EventRecorder
    from tests.invariants.drivers import open_run
    from tests.test_coder_ci_run import _session

    holder: dict = {"runs": 0}

    async def gate(_worktree, _spec):
        holder["runs"] += 1
        if holder["runs"] == 1:
            return _infra_gate("passing")
        holder["gate"].set()
        while not holder["session"]._halted:
            await asyncio.sleep(0.01)
        raise CiStopped("the CI pipeline's runs were stopped")

    recorder = EventRecorder()
    session, _ = _session(tmp_path, monkeypatch, run_gate=gate, monitor=recorder)
    holder["session"] = session
    submit = next(run for tool, run in session_tools(lambda: session) if tool["name"] == "submit_for_review")

    async def go():
        holder["gate"] = asyncio.Event()
        # The run's configuration is the oracle's (wait_s 0): the wait this case needs is set on it.
        retries = {"tool_author_stage_retries": {"retries": 2, "wait_s": 30 if where == "wait" else 0}}
        async with open_run(tmp_path / "run", config=retries) as run:
            run.control.authoring_sessions["analyst_lead/link1"] = session
            release = asyncio.Event()

            async def held_step():
                await release.wait()

            run.control.add_stop_step(held_step)

            async def stop_in_the_retry():
                try:
                    async with asyncio.timeout(20):
                        if where == "attempt":
                            await holder["gate"].wait()
                        else:
                            while not _rows(recorder.events):
                                await asyncio.sleep(0.01)
                        await run.command("/stop")
                        await asyncio.sleep(0.1)
                except TimeoutError:
                    pass  # the retry never came: the assertions below say what happened instead
                release.set()

            watcher = asyncio.ensure_future(stop_in_the_retry())
            answered = None
            started = time.monotonic()
            try:
                answered = await submit({})
                await asyncio.sleep(30)  # an answered call: the stop's cancel still lands in the run task
            except asyncio.CancelledError:
                pass
            elapsed = time.monotonic() - started
            try:
                await watcher
            except asyncio.CancelledError:
                pass
            run.control.authoring_sessions.pop("analyst_lead/link1", None)
            await session.aclose()
            return answered, elapsed

    answered, elapsed = asyncio.run(go())
    events = [event for event, _ in recorder.events]
    assert answered is None, answered.text
    assert COUNTS_EVENT not in events, events
    assert session.submits_used == 0, session.submits_used
    assert [(r["stage"], r["attempt"]) for r in _rows(recorder.events)] == [("gate", 1)]
    if where == "wait":
        assert holder["runs"] == 1, "the second CI run started after the stop"
        assert elapsed < 10, f"the stop sat out the retry's wait ({elapsed:.1f} s)"


def test_a_session_halted_during_a_review_attempt_starts_no_further_review(kit, tmp_path, monkeypatch):  # noqa: F811
    """The human's ``/stop`` lands while the co-lead re-reviews a change at its landing (the base moved and
    its patch changed), and that review then fails on a passing cause (an overloaded vendor): the review
    stage starts no second review turn; the holder's call ends as the stop's cancel ends it, unanswered,
    nothing landed, and no ``pipeline.link.counts`` line is written. The stop goes through the production
    command on the run's ``RunControl``, its steps held until the review stage has had its turn; the
    landing scaffold is ``tests/test_merge_queue.py``'s (a real toolkit, the co-lead a unit whose model is
    scripted)."""
    from auto_research.graph.runtime import command_context
    from auto_research.hitl.commands import dispatch_command
    from auto_research.run_control import RunControl
    from auto_research.agents.react import execute_submit
    from auto_research.units.pipeline import COUNTS_EVENT, record_counts
    from tests.doubles import EventRecorder
    from tests.test_merge_queue import _tip, open_session, submit, write_tool

    stage_retries(tmp_path, monkeypatch, retries=2, wait_s=0)
    control = RunControl()
    commands = command_context(control, units=dict, monitor=None, run_id="r1")

    def stopped_mid_review(model):
        """The landing's co-lead model: its review at the landing sees the run's ``/stop`` arrive, then its
        vendor fails; any other review approves."""
        approve = model.call

        async def call(messages, **kwargs):
            if len(model.diffs) == 1:  # the review at the landing
                model.diffs.append("stopped")
                await dispatch_command("/stop", commands)
                raise _VendorError(529, "overloaded")
            return await approve(messages, **kwargs)

        model.call = call

    recorder = EventRecorder()
    first = open_session(kit, tmp_path, "count_lines")
    second = open_session(kit, tmp_path, "count_text", monitor=recorder)
    stopped_mid_review(second.colead)
    write_tool(first.session.worktree, "count_lines", "count_lines", where="bottom",
               comment="# The beta toolkit's published tools.\n")
    write_tool(second.session.worktree, "count_text", "count_words", where="top")
    assert "COMMITTED" in submit(first).text
    landed = _tip(kit)
    session = second.session

    async def go():
        control.register_run_task(asyncio.current_task())
        control.authoring_sessions["analyst_lead/link2"] = session
        release = asyncio.Event()

        async def held_step():
            await release.wait()

        control.add_stop_step(held_step)

        async def release_after_the_stop():
            try:
                async with asyncio.timeout(20):  # a hang guard
                    while not control.stop_requested:
                        await asyncio.sleep(0.01)
            except TimeoutError:
                pass
            await asyncio.sleep(0.5)  # the review stage's next attempt has had its turn
            release.set()

        watcher = asyncio.ensure_future(release_after_the_stop())
        answered = None
        try:
            answered = await execute_submit(session)  # the holder's call, its counts line after it
            await record_counts(session)
            await asyncio.sleep(30)  # an answered call: the stop's cancel still lands in the run task
        except asyncio.CancelledError:
            pass
        await watcher
        control.authoring_sessions.pop("analyst_lead/link2", None)
        await session.aclose()
        return answered

    answered = asyncio.run(go())
    events = [event for event, _ in recorder.events]
    assert answered is None, answered.text
    assert second.colead.diffs[1:] == ["stopped"], "a review turn started after the stop"
    assert _tip(kit) == landed, "the change landed after the stop"
    assert COUNTS_EVENT not in events, events
    assert [(r["stage"], r["attempt"]) for r in _rows(recorder.events)] == [("review", 1)]


# ── SR2: the landing at a moved base ────────────────────────────────────────────────────────────────


def _flaky_ci(monkeypatch, answers):
    """The CI pipeline (``gate.run_gate``) for the sessions opened after this call: its n-th run answered
    by ``answers[n]`` when that is a report, else run for real."""
    from auto_research.sandbox import gate

    real = gate.run_gate
    calls = {"n": 0}

    async def run_gate(worktree, spec, **kwargs):
        n = calls["n"]
        calls["n"] += 1
        answer = answers[n] if n < len(answers) else None
        return answer if answer is not None else await real(worktree, spec, **kwargs)

    monkeypatch.setattr(gate, "run_gate", run_gate)
    return calls


@pytest.mark.parametrize("spent", [False, True], ids=["retried", "spent"])
def test_the_landings_ci_rerun_at_a_moved_base_retries_in_place(kit, tmp_path, monkeypatch, spent):  # noqa: F811
    """The second session's base moved: its landing re-runs the CI pipeline there, which cannot judge the
    change (a passing cause). The landing's gate stage runs it again in place and the change lands, counted
    once; with retries 1 and both runs failing, nothing lands and the submission counts (main's Q2)."""
    from tests.doubles import EventRecorder
    from tests.test_merge_queue import _tip, open_session, submit, write_tool

    stage_retries(tmp_path, monkeypatch, retries=1, wait_s=0)
    first = open_session(kit, tmp_path, "count_lines")
    write_tool(first.session.worktree, "count_lines", "count_lines", where="top")
    _flaky_ci(monkeypatch, [None, _infra_gate("passing"), _infra_gate("passing") if spent else None])
    recorder = EventRecorder()
    second = open_session(kit, tmp_path, "count_text", monitor=recorder)
    write_tool(second.session.worktree, "count_text", "count_words", where="bottom")
    assert "COMMITTED" in submit(first).text
    sha1 = _tip(kit)
    out = submit(second)
    assert len(second.ci) == 3, second.ci
    assert second.session.submits_used == 1
    assert [(r["stage"], r["attempt"]) for r in _rows(recorder.events)] == [("gate", 1)]
    returned = _rows(recorder.events, "pipeline.land.returned")
    if spent:
        assert out.is_error and "Not committed" in out.text and _tip(kit) == sha1, out.text
        assert [(r["reason"], r["counted"]) for r in returned] == [("infrastructure", True)], returned
    else:
        assert "COMMITTED count_text" in out.text, out.text
        assert returned == []


@pytest.mark.parametrize("spent", [False, True], ids=["retried", "spent"])
def test_the_landings_rereview_at_a_moved_base_retries_on_a_passing_failure(kit, tmp_path, monkeypatch,  # noqa: F811
                                                                             spent):
    """The rebased change's patch changed, so the co-lead reviews it again; that review fails on an overloaded
    vendor. The landing's review stage starts a fresh review turn and the change lands, counted once; with
    retries 1 and both failing, nothing lands and the submission counts (main's Q2)."""
    from tests.test_merge_queue import _tip, open_session, submit, write_tool

    def overloaded(model, failures):
        """The landing's co-lead model, its reviews after the first failing ``failures`` times."""
        approve = model.call

        async def call(messages, **kwargs):
            nonlocal failures
            if model.diffs and failures:
                failures -= 1
                raise _VendorError(529, "overloaded")
            return await approve(messages, **kwargs)

        model.call = call

    from tests.doubles import EventRecorder

    stage_retries(tmp_path, monkeypatch, retries=1, wait_s=0)
    recorder = EventRecorder()
    first = open_session(kit, tmp_path, "count_lines")
    second = open_session(kit, tmp_path, "count_text", monitor=recorder)
    overloaded(second.colead, 2 if spent else 1)
    write_tool(first.session.worktree, "count_lines", "count_lines", where="bottom",
               comment="# The beta toolkit's published tools.\n")
    write_tool(second.session.worktree, "count_text", "count_words", where="top")
    assert "COMMITTED" in submit(first).text
    sha1 = _tip(kit)
    out = submit(second)
    assert second.session.submits_used == 1
    retries = _rows(recorder.events)
    assert [(r["stage"], r["attempt"]) for r in retries] == [("review", 1)], retries
    assert "overloaded" in retries[0]["cause"], retries
    returned = _rows(recorder.events, "pipeline.land.returned")
    if spent:
        assert out.is_error and "Not committed" in out.text and _tip(kit) == sha1, out.text
        assert len(second.colead.diffs) == 1
        assert [(r["reason"], r["counted"]) for r in returned] == [("colead", True)], returned
    else:
        assert "COMMITTED count_text" in out.text, out.text
        assert len(second.colead.diffs) == 2
        assert returned == []

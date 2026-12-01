"""Spawned children restored on a resume (Phase 3 step 5, row R2g; CLAUDE.md §9.7 Resume; R1 §1, §2).

Quick: the registry's replay (``units.run.Run.restore``) over ledger rows: every instance ever created
counts again (opened children and one that failed while it was wired), parents, depths and caps as
recorded, a re-opened instance once, and the rules still refuse a spawn past the cap.

Slow: production's ``run_research`` twice on the spawn tests' scripted run (``tests/test_spawn.py``),
the second a resume (``resume=True``) in a fresh process's objects: the reviewer spawned child A,
which filed, and child B, which was in its model call when the human's ``/stop`` came. On the resume,
the reviewer's own turn goes on, A (restored dormant, its kept turn read back from the ledger) answers
the reviewer's ``message`` on its filed turn, B's turn goes on in its own turn id and its report reaches
the reviewer once, the run's count holds every earlier instance (a spawn past ``max_agents`` is
refused) and a new child takes a receipt source no earlier child held.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.store_records import RECORD as STORE_RECORD


def _scope():
    from auto_research.units import RunScope

    return RunScope(read=frozenset({"run", "papers", "toolkits"}), write=frozenset({"own"}), network=True,
                    environments=frozenset())


def test_the_registry_replays_its_instances_counts_and_caps_from_its_own_lines():
    from auto_research.units import Run, SpawnRefused
    from auto_research.units.definitions import definition_of

    reviewer = definition_of("reviewer")
    rows = [
        {"event": "unit.spawn", "actor": "reviewer", "data": {"instance": "reviewer", "parent": None}},
        {"event": "unit.spawn", "actor": "alpha", "data": {"parent": "reviewer", "call": "c1"}},
        {"event": "spawn.failed", "actor": "bravo", "data": {"instance": "bravo", "parent": "reviewer"}},
        {"event": "unit.spawn", "actor": "alpha_child", "data": {"parent": "alpha", "call": "c9"}},
        {"event": "unit.end", "actor": "alpha", "data": {"reason": "the run was stopped"}},
        {"event": "unit.spawn", "actor": "alpha", "data": {"parent": "reviewer", "call": "c1"}},  # re-opened
        {"event": "inbox.put", "actor": "reviewer", "data": {"msg_id": "x"}},
    ]
    run = Run(max_agents=5, max_depth=5, scope=_scope())
    run.start(reviewer, instance="reviewer")
    names = ("alpha", "bravo", "alpha_child")
    restored = run.restore(rows, {n: reviewer for n in names})
    assert [i.instance for i in restored] == list(names)
    assert [i.depth for i in restored] == [1, 1, 2] and restored[2].parent == "alpha"
    assert [i.call for i in restored] == ["c1", "bravo", "c9"], "the spawning call as its line recorded it"
    assert list(run.instances) == ["reviewer", *names]
    run.spawn("reviewer", reviewer, call="c3")  # the fifth instance of the run
    with pytest.raises(SpawnRefused, match="max_agents"):
        run.spawn("reviewer", reviewer, call="c4")
    assert run.teardown_order()[:2] == ["alpha_child", "c3"]


def test_a_replay_records_the_table_as_recorded_whatever_order_two_parents_lines_landed_in():
    """R2g review: the caps are a live rule at spawn time. Parent ``p1`` (its grant: 3 instances) counted
    its child as the run's third, then ``p2`` (no grant: the run's 20) its child as the fourth; their
    ``unit.spawn`` lines landed in the other order. The replay records both as they were, refusing
    nothing, and the live rule still holds after it."""
    from auto_research.schemas.unit import Grant
    from auto_research.units import Run, SpawnRefused
    from auto_research.units.definitions import definition_of

    reviewer = definition_of("reviewer")
    low = reviewer.model_copy(update={"grant": Grant(spawn=reviewer.grant.spawn, max_agents=3)})
    rows = [{"event": "unit.spawn", "actor": "p2/c1", "data": {"parent": "p2", "call": "c1"}},
            {"event": "unit.spawn", "actor": "p1/c1", "data": {"parent": "p1", "call": "c1"}}]
    run = Run(max_agents=20, max_depth=5, scope=_scope())
    run.start(low, instance="p1")
    run.start(reviewer, instance="p2")
    restored = run.restore(rows, {"p1/c1": reviewer, "p2/c1": reviewer})
    assert [(i.instance, i.parent, i.depth) for i in restored] == [("p2/c1", "p2", 1), ("p1/c1", "p1", 1)]
    assert run.instances["p1/c1"].max_agents == 3 and run.instances["p2/c1"].max_agents == 20
    with pytest.raises(SpawnRefused, match="max_agents"):
        run.spawn("p1", reviewer, call="c2")  # the fifth, past p1's cap of 3


def test_a_replay_naming_a_child_without_its_definition_is_refused():
    from auto_research.units import Run
    from auto_research.units.definitions import definition_of

    run = Run(max_agents=5, max_depth=5, scope=_scope())
    run.start(definition_of("reviewer"), instance="reviewer")
    with pytest.raises(ValueError, match="definition was not given"):
        run.restore([{"event": "unit.spawn", "actor": "reviewer/c1", "data": {"parent": "reviewer"}}], {})


# ── slow: a run stopped with its children, resumed ────────────────────────────────────────────


def _launch(reviewer_net, run_id: str, tmp_path: Path, human, *, resume: bool):
    from auto_research import run_research
    from auto_research.agents.roles import ReviewerAgent
    from auto_research.models.types import ModelHandle, RoleModelConfig
    from auto_research.schemas import ResearchRequest
    from tests.invariants.drivers import QUESTION
    from tests.seats import no_call_lead
    from tests.test_spawn import _NeverRouted

    reviewer = ReviewerAgent(model=ModelHandle(
        role="reviewer", provider=reviewer_net,
        config=RoleModelConfig(name="fake", provider="anthropic", model="fake")))
    never = _NeverRouted()
    return run_research(
        ResearchRequest(question=QUESTION), reviewer=reviewer, io_agent=never, retrieval=None, workers=[],
        lead=no_call_lead(), consensus=never, max_iterations=1, chatter=10, run_id=run_id,
        monitor_jsonl=tmp_path / "monitor.jsonl", report_formats=[], human_handler=human, resume=resume,
    )


def _children(scripts: dict[str, list[Any]]):
    """One scripted network for every child: each call answered from the script of the child whose
    brief its conversation holds (``brief-<name>``), so children running side by side keep their
    own order."""
    def answer(sent):
        text = sent.user_text()
        name = next(n for n in scripts if f"brief-{n}" in text)
        item = scripts[name].pop(0)
        return item(sent) if callable(item) else item

    return answer


@pytest.mark.slow
def test_a_stopped_run_resumes_its_filed_and_its_mid_turn_child(tmp_path, monkeypatch):
    from auto_research.hitl.commands import dispatch_command
    from auto_research.models import registry
    from auto_research.run_control import UserInterruptionError
    from tests.invariants import drivers
    from tests.invariants.drivers import CLAIM
    from tests.test_orch_resume import _Connector  # takes the run's commands, answers the report "done"
    from tests.test_spawn import _human_report, _ledger, _research_run

    # Starting units counted: the reviewer and the lead (the librarian here is no unit); A and B make 4.
    reviewer_net, child_net, _product, run_id = _research_run(tmp_path, monkeypatch, config={"max_agents": 5})
    alpha, beta = "alpha", "beta"
    human = _Connector()

    async def stop_and_hold(sent):  # the human's /stop arrives while B is in its model call
        await dispatch_command("/stop", human.context)
        await asyncio.Event().wait()

    async def hold(sent):
        await asyncio.Event().wait()

    reviewer_net.load([
        ("spawn", {"definition": "reviewer", "name": alpha, "brief": "brief-alpha: review the band ratio study."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("spawn", {"definition": "reviewer", "name": beta, "brief": "brief-beta: review one row of it."}),
        hold,
    ])
    scripts = {"alpha": [("write_report", {"content": _human_report(CLAIM)}), ("turn_end", {"summary": "filed"})],
               "beta": [stop_and_hold]}
    child_net.load([_children(scripts)] * 3)
    with pytest.raises(UserInterruptionError):
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human, resume=False), timeout=300))
    assert not reviewer_net.errors and not child_net.errors and not any(scripts.values())
    first = _ledger(tmp_path)
    assert [r["actor"] for r in first if r["event"] == "spawn.report"] == [alpha]
    beta_turn = next(r["data"]["turn"] for r in first if r["actor"] == beta and r["event"] == "unit.turn.start")
    assert not [r for r in first if r["actor"] == beta and r["event"] == "unit.turn.end"], "B was mid-turn"

    # A new process: every object afresh, each network scripted with only what is left to do.
    reviewer_net, child_net, human = drivers.ScriptedProvider(), drivers.ScriptedProvider(), _Connector()
    monkeypatch.setattr(registry, "provider_for",
                        lambda vendor: child_net if vendor == "openai" else drivers._Unscripted(vendor))
    shown: list[str] = []
    plan = [("message", {"to": alpha, "text": "ping: is your filed review final?"}),
            ("spawn", {"definition": "reviewer", "name": "gamma", "brief": "brief-gamma: review the second row."}),
            ("spawn", {"definition": "reviewer", "name": "delta", "brief": "brief-delta: review the third row."})]
    wrote: list[bool] = []

    def reviewer(sent):
        text = sent.user_text()
        if plan:
            return plan.pop(0)
        if not ("pong-from-alpha" in text and f"[Report from {beta}]" in text
                and text.count("[Report from ") >= 3):
            return ("wait_for_reply", {"timeout_s": 60})
        if not wrote:
            wrote.append(True)
            shown.append(text)
            return ("write_report", {"content": _human_report(CLAIM)})
        return ("turn_end", {"summary": "filed"})

    reviewer_net.load([reviewer] * 20)
    scripts = {"alpha": [("message", {"to": "reviewer", "text": "pong-from-alpha: it is final."}),
                         ("turn_end", {"summary": "answered"})],
               "beta": [("write_report", {"content": _human_report(CLAIM)}), ("turn_end", {"summary": "filed"})],
               "gamma": [("write_report", {"content": _human_report(CLAIM)}), ("turn_end", {"summary": "filed"})]}
    child_net.load([_children(scripts)] * 6)
    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human, resume=True), timeout=300))

    assert result.verdict.assign_to == "human"
    assert not reviewer_net.errors and not child_net.errors, (reviewer_net.errors, child_net.errors)
    assert not any(scripts.values()), scripts
    rows = _ledger(tmp_path)
    later = rows[len(first):]
    # A answered on its kept turn (restored from the ledger): a resume of its filed turn.
    assert [r["data"]["action"] for r in later if r["actor"] == alpha and r["event"] == "unit.turn.start"] == ["resume"]
    # B's turn went on in its own turn id (no new start) and its report reached the reviewer once.
    assert not [r for r in later if r["actor"] == beta and r["event"] == "unit.turn.start"]
    assert [r["data"]["turn"] for r in later if r["actor"] == beta and r["event"] == "unit.turn.end"] == [beta_turn]
    reports = [r["data"] for r in rows if r["event"] == "spawn.report"]
    assert [d["instance"] for d in reports].count(beta) == 1 and [d["instance"] for d in reports].count(alpha) == 1
    (b_report,) = [d for d in reports if d["instance"] == beta]
    assert b_report["filed"] and b_report["msg_id"] == f"report/{beta}/brief/1"
    puts = [r["data"]["msg_id"] for r in rows if r["event"] == "inbox.put"]
    assert puts.count(f"report/{beta}/brief/1") == 1
    assert shown[0].count(f"[Report from {beta}]") == 1
    # The count held every earlier instance: the fifth was started, the sixth refused.
    refused = [r["data"] for r in later if r["event"] == "spawn.refused"]
    assert [d["rule"] for d in refused] == ["max_agents"], refused
    gamma = [r["data"] for r in later if r["event"] == "spawn.task" and r["data"]["parent"] == "reviewer"]
    sources = {r["data"]["instance"]: r["data"]["source"] for r in rows if r["event"] == "spawn.task"}
    assert len(gamma) == 1 and sources[alpha] == alpha and sources[beta] == beta
    assert gamma[0]["source"] == gamma[0]["instance"] == "gamma"
    # The restored children were opened again on the ledger and ended with the run.
    for child in (alpha, beta):
        assert [r["event"] for r in later if r["actor"] == child and r["event"] in ("unit.spawn", "unit.end")] == [
            "unit.spawn", "unit.end"]
    assert [r["event"] for r in rows].count("run.finish") == 1
    assert json.dumps(b_report)  # recorded as a plain line


def _cut_ledger(tmp_path: Path, keep) -> list[dict]:
    """The run's ledger as a kill right after its last row ``keep(rows)`` keeps leaves it (the rows
    after it never written); returns the kept rows."""
    from tests.test_spawn import _ledger

    rows = _ledger(tmp_path)
    kept = rows[: keep(rows) + 1]
    (tmp_path / "monitor.jsonl").write_text("".join(json.dumps(r) + "\n" for r in kept), encoding="utf-8")
    return kept


def _fresh_nets(monkeypatch):
    from auto_research.models import registry
    from tests.invariants import drivers

    reviewer_net, child_net = drivers.ScriptedProvider(), drivers.ScriptedProvider()
    monkeypatch.setattr(registry, "provider_for",
                        lambda vendor: child_net if vendor == "openai" else drivers._Unscripted(vendor))
    return reviewer_net, child_net


@pytest.mark.slow
def test_a_parent_shown_a_childs_report_before_the_stop_cites_its_receipt_after_the_resume(tmp_path, monkeypatch):
    """The receipts a child's report cites enter its parent's citable scope when the parent is shown
    the report; a resume rebuilds that scope from the ledger (its ``inbox.shown`` of the report)."""
    from auto_research.hitl.commands import dispatch_command
    from auto_research.run_control import UserInterruptionError
    from tests.invariants.drivers import handles_in, handles_shown, report_content, tool_named
    from tests.test_orch_resume import _Connector
    from tests.test_spawn import _research_run

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    source, human = "band_worker", _Connector()
    cited: list[str] = []

    async def stop(sent):  # shown the report (in this conversation), the parent is stopped
        cited.extend(handles_in(sent.user_text(), source, "r"))
        await dispatch_command("/stop", human.context)
        await asyncio.Event().wait()

    reviewer_net.load([("spawn", {"definition": "analyst_worker", "name": source,
                                  "brief": f"Run the band summary on {product}."}),
                       ("wait_for_reply", {"timeout_s": 120}), stop])
    child_net.load([
        lambda sent: (tool_named(sent, "band_pa_summary"), {"csv_path": str(product), "src": dict(STORE_RECORD)}),
        lambda sent: ("write_report", {"content": report_content(
            "worker", claim=f"The band ratio is {{{{{handles_shown(sent, source, 'r')[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    with pytest.raises(UserInterruptionError):
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human, resume=False), timeout=300))
    assert cited, "the parent was shown the child's report before the stop"

    reviewer_net, child_net = _fresh_nets(monkeypatch)
    human = _Connector()
    reviewer_net.load([
        ("write_report", {"content": report_content(
            "reviewer", assign_to="human", claim=f"The band ratio is {{{{{cited[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human, resume=True), timeout=300))
    assert not reviewer_net.errors and not reviewer_net.script and not child_net.sent
    assert cited[0] in " ".join(result.verdict.key_findings), "the child's receipt, cited after the resume"


@pytest.mark.slow
def test_a_childs_brief_put_before_a_kill_reaches_its_parent_once_after_the_resume(tmp_path, monkeypatch):
    """Row BR: the run killed right after a spawned worker's tool_request brief was put in its
    parent's inbox, before its report's put and its ``spawn.report`` (the delivery's commit point).
    The resume re-issues the delivery under the same ids (the child's turn answered from its record,
    its briefs rebuilt from the result line): the brief's put is not repeated, the report's is made,
    and the parent is shown each once."""
    from tests.invariants.drivers import CLAIM, NEW_TOOL, brief_content, report_content
    from tests.test_orch_resume import _Connector
    from tests.test_spawn import _human_report, _ledger, _research_run

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    child = "counter"
    brief_id, report_id = f"brief/{child}/brief/1/tool_request", f"report/{child}/brief/1"
    reviewer_net.load([
        ("spawn", {"definition": "analyst_worker", "name": child, "brief": f"Total the band counts of {product}."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("write_report", {"content": _human_report(CLAIM)}),
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([
        ("write_report", {"content": report_content("worker", tool_request=NEW_TOOL)}),
        ("write_report", {"report": "tool_request", "content": brief_content("tool_request", NEW_TOOL)}),
        ("turn_end", {"summary": "filed"}),
    ])
    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, _Connector(), resume=False), timeout=300))
    kept = _cut_ledger(tmp_path, lambda rows: next(
        i for i, r in enumerate(rows) if r["event"] == "inbox.put" and r["data"]["msg_id"] == brief_id))
    assert not [r for r in kept if r["event"] == "spawn.report" or r["data"].get("msg_id") == report_id]

    reviewer_net, child_net = _fresh_nets(monkeypatch)
    shown: list[str] = []

    def reviewer(sent):
        text = sent.user_text()
        if f"[Report from {child}]" not in text:
            return ("wait_for_reply", {"timeout_s": 60})
        if not shown:
            shown.append(text)
            return ("write_report", {"content": _human_report(CLAIM)})
        return ("turn_end", {"summary": "filed"})

    reviewer_net.load([reviewer] * 10)
    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, _Connector(), resume=True),
                                          timeout=300))

    assert result.verdict.assign_to == "human"
    assert not reviewer_net.errors and not child_net.sent, "the child's turn was answered from its record"
    rows = _ledger(tmp_path)
    puts = [r["data"]["msg_id"] for r in rows if r["event"] == "inbox.put"]
    assert puts.count(brief_id) == 1 and puts.count(report_id) == 1
    # The re-issued delivery carried the brief its record rebuilt (its version on the commit line).
    assert [list(r["data"]["briefs"]) for r in rows if r["event"] == "spawn.report"] == [["tool_request"]]
    assert shown[0].count(f"[Brief from {child}]") == 1 and shown[0].count(f"[Report from {child}]") == 1


@pytest.mark.slow
def test_a_child_that_failed_is_never_run_again_and_a_never_briefed_one_is_told_once(tmp_path, monkeypatch):
    """A child whose last ``spawn.report`` says it failed stays failed (never re-issued); a child the run
    opened but never briefed (the kill fell between its ``unit.spawn`` and its ``spawn.task``) is told
    to its parent as failed, once."""
    from tests.invariants.drivers import CLAIM
    from tests.invariants.test_drivers import _bad_request
    from tests.test_orch_resume import _Connector
    from tests.test_spawn import _human_report, _ledger, _research_run

    reviewer_net, child_net, _product, run_id = _research_run(tmp_path, monkeypatch)
    failed, unbriefed = "alpha", "beta"
    reviewer_net.load([
        ("spawn", {"definition": "reviewer", "name": failed, "brief": "brief-alpha: review the study."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("spawn", {"definition": "reviewer", "name": unbriefed, "brief": "brief-beta: review one row."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("write_report", {"content": _human_report(CLAIM)}),
        ("turn_end", {"summary": "filed"}),
    ])
    scripts = {"alpha": [_bad_request()],
               "beta": [("write_report", {"content": _human_report(CLAIM)}), ("turn_end", {"summary": "filed"})]}
    child_net.load([_children(scripts)] * 3)
    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, _Connector(), resume=False), timeout=300))
    # The kill: right after B opened, before its brief line (everything after it never written).
    kept = _cut_ledger(tmp_path, lambda rows: next(i for i, r in enumerate(rows)
                                                   if r["event"] == "unit.spawn" and r["actor"] == unbriefed))
    assert [r["data"]["filed"] for r in kept if r["event"] == "spawn.report"] == [False]

    reviewer_net, child_net = _fresh_nets(monkeypatch)
    seen: list[str] = []

    def write(sent):
        seen.append(sent.user_text())
        return ("write_report", {"content": _human_report(CLAIM)})

    reviewer_net.load([("wait_for_reply", {"timeout_s": 120}), write, ("turn_end", {"summary": "filed"})])
    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, _Connector(), resume=True),
                                          timeout=300))
    assert result.verdict.assign_to == "human" and not reviewer_net.errors
    assert not child_net.sent, "neither child ran again"
    later = _ledger(tmp_path)[len(kept):]
    reports = [r["data"] for r in later if r["event"] == "spawn.report"]
    assert [(d["instance"], d["filed"]) for d in reports] == [(unbriefed, False)], reports
    assert "before it was handed its brief" in reports[0]["error"]
    assert seen[0].count(f"[Report from {unbriefed}]") == 1 and f"[Report from {failed}]" not in seen[0][
        seen[0].index("spawn was interrupted"):]
    assert not [r for r in later if r["event"] == "unit.turn.start" and r["actor"] in (failed, unbriefed)]


@pytest.mark.slow
def test_a_brief_that_cannot_be_read_back_is_the_childs_failure_told_to_its_parent(tmp_path, monkeypatch):
    """A mid-turn child whose brief (its input receipt's bytes) no longer reads back is not re-run on a
    brief it cannot prove: its failure reaches its parent, which is not left waiting."""
    from auto_research.hitl.commands import dispatch_command
    from auto_research.provenance import ReceiptStore
    from auto_research.run_control import UserInterruptionError
    from auto_research.sandbox.workspace import run_dir
    from tests.invariants.drivers import CLAIM
    from tests.test_orch_resume import _Connector
    from tests.test_spawn import _human_report, _ledger, _research_run

    reviewer_net, child_net, _product, run_id = _research_run(tmp_path, monkeypatch)
    child, human = "beta", _Connector()

    async def stop_and_hold(sent):
        await dispatch_command("/stop", human.context)
        await asyncio.Event().wait()

    async def hold(sent):
        await asyncio.Event().wait()

    reviewer_net.load([("spawn", {"definition": "reviewer", "name": child, "brief": "brief-beta: review one row."}),
                       hold])
    child_net.load([stop_and_hold])
    with pytest.raises(UserInterruptionError):
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human, resume=False), timeout=300))
    first = _ledger(tmp_path)
    (task,) = [r["data"] for r in first if r["event"] == "spawn.task"]
    blob = Path(ReceiptStore.for_run(run_dir(run_id)).get(task["task_receipt"]).path)
    blob.write_bytes(b"another brief")  # its bytes no longer match the receipt

    reviewer_net, child_net = _fresh_nets(monkeypatch)
    seen: list[str] = []

    def write(sent):
        seen.append(sent.user_text())
        return ("write_report", {"content": _human_report(CLAIM)})

    reviewer_net.load([("wait_for_reply", {"timeout_s": 120}), write, ("turn_end", {"summary": "filed"})])
    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, _Connector(), resume=True),
                                          timeout=300))
    assert result.verdict.assign_to == "human" and not reviewer_net.errors and not child_net.sent
    reports = [r["data"] for r in _ledger(tmp_path)[len(first):] if r["event"] == "spawn.report"]
    assert [(d["instance"], d["filed"]) for d in reports] == [(child, False)]
    assert "cannot be read back" in reports[0]["error"]
    assert f"[Report from {child}]" in seen[0] and "ended without a report" in seen[0]

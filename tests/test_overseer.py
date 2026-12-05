"""The overseer: an opt-in unit reviewing every spawn before it goes (user rulings 2026-11-30;
``units.overseer``).

Quick: the verdict's report class through its jobs (``agents.report_jobs``); no grant may name the
overseer (``units.definitions``); the team view and the review's task (``units.overseer``); the
caller's answers.

Slow: production's ``run_research`` on the spawn tests' scripted run (``tests/test_spawn.py``), launched
with ``overseer=True``, the overseer's model network scripted on its own vendor: an approved spawn
goes, its review on the ledger; a rejected one returns the reasons and nothing spawns, and the revised
hand-out goes; an ``ask`` and a ``regrant`` go unreviewed (user ruling 2026-11-30); a review that ends without a verdict is
the hand-out's failure; a run launched without the overseer holds no seat, gate or line of it; a run
stopped mid-review re-issues the review at its resume, records its verdict and performs nothing.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

APPROVE = "# approved\ntrue\n# reasons\nOne finishable review task no unit covers.\n"
REJECT = "# approved\nfalse\n# reasons\nSplit-the-brief: name the row to review.\n"


def _verdict(content: str) -> list:
    return [("write_report", {"content": content}), ("turn_end", {"summary": "filed"})]


# ── quick ─────────────────────────────────────────────────────────────────────────────────────


def test_the_verdict_is_judged_by_its_class_jobs():
    from auto_research.agents.report_jobs import OVERSEER_CLASS, texts, turn_problems
    from auto_research.guard.jobs import UnitTurn
    from auto_research.units.overseer import OverseerDraft

    def problems(report):
        holder = SimpleNamespace(written_report=report, briefs={})
        return texts(asyncio.run(turn_problems(OVERSEER_CLASS, UnitTurn(report=holder))))

    assert problems(None) == ["Write your verdict with write_report first: approved and reasons, as the "
                              "tool's description lays them out."]
    assert problems(OverseerDraft()) == [
        "# approved is empty: write true to let the spawn go, or false to return it.",
        "# reasons is empty: with false, write what to change in the brief or the grant; with true, what "
        "makes the cut sound."]
    assert problems(OverseerDraft(approved=False, reasons="Split it.")) == []
    assert problems(OverseerDraft(approved=True, reasons="sound ⟦x⟧")), "a written box delimiter is refused"


def test_no_grant_names_the_overseer():
    from auto_research.schemas.unit import Grant
    from auto_research.units.definitions import definition_of, resolve_problems

    reviewer = definition_of("reviewer")
    granted = reviewer.model_copy(update={"grant": Grant(spawn=("reviewer", "overseer"))})
    assert [p for p in resolve_problems(granted) if p.startswith("grant.spawn: overseer")]
    assert not [p for p in resolve_problems(reviewer) if "overseer" in p]
    assert definition_of("overseer").grant is None


def test_the_team_view_shows_each_unit_its_grant_state_and_the_open_jobs():
    from auto_research.schemas.unit import Grant
    from auto_research.units import Run, RunScope
    from auto_research.units.definitions import definition_of
    from auto_research.units.overseer import review_task, team_view
    from auto_research.units.spawn import Child, Job, Spawner

    scope = RunScope(read=frozenset({"run", "runs", "papers", "toolkits", "software"}), write=frozenset({"own"}), network=True,
                     environments=frozenset())
    spawner = Spawner(Run(max_agents=20, max_depth=5, scope=scope), context=SimpleNamespace(run_id=None))
    reviewer = definition_of("reviewer")
    spawner.run.start(reviewer, instance="reviewer")
    child = reviewer.model_copy(update={"grant": Grant()})
    spawner.run.spawn("reviewer", child, call="c1", name="alpha")
    spawner.children["alpha"] = Child(instance="alpha", parent="reviewer", definition="reviewer",
                                            source="alpha", status="filed")
    spawner.jobs["reviewer/c2"] = Job(id="reviewer/c2", requester="reviewer", receiver="alpha")
    view = team_view(spawner, [])
    summaries = {name: definition_of(name).summary for name in reviewer.grant.spawn}
    assert view.splitlines() == [
        "Definitions a unit of this run may spawn:",
        *(f"- {name}: {summaries[name]}" for name in sorted(reviewer.grant.spawn)),
        "Units:",
        "- reviewer — reviewer; starting unit, depth 0; not started",
        f"  grant: spawn [{', '.join(reviewer.grant.spawn)}], author_tools []",
        "- alpha — reviewer; child of reviewer, depth 1; filed its report",
        "  grant: none (it spawns and authors nothing)",
        "Open jobs:",
        "- job reviewer/c2: reviewer asked alpha",
    ]
    task = review_task(caller="reviewer", definition="analyst", brief="Fit ⟦row⟧ 2.",
                       grant=Grant(), view=view)
    assert task.startswith("Spawn by: reviewer\nDefinition to start: analyst\n"
                           "Grant the new unit would hold: none (it spawns and authors nothing)\nBrief:\n"
                           "    Fit [row] 2.\n\nThe team as it stands:\nDefinitions a unit of this run may spawn:")


def test_the_callers_answer_names_the_reasons_or_the_failure():
    from auto_research.units.overseer import Review

    rejected = Review(approved=False, reasons="Name the row.").answer()
    assert rejected.is_error and rejected.text == (
        "spawn was not approved by the overseer, which reviews how work is cut before it is handed out. "
        "Its reasons:\nName the row.\nRevise the brief or the grant and call spawn again.")
    failed = Review(approved=False, failure=RuntimeError("no verdict")).answer()
    assert failed.is_error and failed.text == (
        "spawn was not run: the overseer's review of it ended without a verdict (RuntimeError: no verdict). "
        "Call spawn again to submit it for review again.")


class _Seat:
    """The overseer's seat as the gate reaches it: each review answered by the test (``answers``), the
    ledger rows the gate reads (``rows``); everything a review records lands in ``rows`` too."""

    def __init__(self, rows: list) -> None:
        from auto_research.units.definitions import definition_of

        self.rows, self.tasks, self.answers = rows, [], []
        self.definition = definition_of("overseer")

    def mint_brief(self, task):
        return f"input:h{len(self.tasks) + 1}"

    def turn_of_key(self, key):
        return None

    def _ledger_rows(self):
        return list(self.rows)

    async def review(self, task, *, key):
        self.tasks.append(task)
        return await self.answers.pop(0)(key)


class _Control:
    """The run's stop channel as the gate reaches it: what ends the run (``fail``) is kept."""

    def __init__(self) -> None:
        self.failed: list[BaseException] = []

    def register_background(self, task) -> None:
        pass

    def fail(self, exc) -> bool:
        self.failed.append(exc)
        return True


def _gate(rows: list, control=None):
    from auto_research.units import Run, RunScope
    from auto_research.units.definitions import definition_of
    from auto_research.units.overseer import Overseer
    from auto_research.units.spawn import Spawner

    class Monitor:
        async def record(self, team, event, *, level, actor, summary, data):
            rows.append({"event": event, "actor": actor, "data": data})

    scope = RunScope(read=frozenset({"run", "runs", "papers", "toolkits", "software"}), write=frozenset({"own"}), network=True,
                     environments=frozenset())
    spawner = Spawner(Run(max_agents=20, max_depth=5, scope=scope),
                      context=SimpleNamespace(run_id=None, run_control=control, monitor=Monitor()))
    spawner.run.start(definition_of("reviewer"), instance="reviewer")
    seat = _Seat(rows)
    return Overseer(seat, spawner), seat, spawner


def test_a_queued_review_sees_what_the_one_before_it_created_and_pays_only_its_own_calls():
    """Review E3 A1, A4: one review at a time, the whole of it: a hand-out queued behind another is
    judged on the team the first one left, and its cost is its own calls alone (its instance's, main's
    ruling D2 on row 6a M)."""
    from auto_research.schemas import OverseerVerdict
    from auto_research.schemas.unit import Grant
    from auto_research.units.definitions import definition_of

    rows: list = []
    gate, seat, spawner = _gate(rows)
    release = asyncio.Event()

    async def first(key):
        # Its seed's compaction fork, then its turn (main's ruling C6: the fork's cost named apart).
        rows.append({"event": "cost.call", "data": {"role": "overseer", "instance": "overseer", "total_cost_usd": 1.0}})
        rows.append({"event": "unit.turn.start", "actor": "overseer", "data": {"key": key}})
        rows.append({"event": "cost.call", "data": {"role": "overseer", "instance": "overseer", "total_cost_usd": 2.0}})
        await release.wait()
        # The first hand-out went: its child is in the table before the second review is built.
        spawner.run.spawn("reviewer", definition_of("reviewer").model_copy(update={"grant": Grant()}), call="c1", name="alpha")
        return OverseerVerdict(approved=True, reasons="sound")

    async def second(key):
        rows.append({"event": "cost.call", "data": {"role": "overseer", "instance": "overseer", "total_cost_usd": 0.5}})
        rows.append({"event": "cost.call", "data": {"role": "reviewer", "total_cost_usd": 9.0}})
        # Another unit's call on the overseer's own model role (review 6a M D2): not the review's.
        rows.append({"event": "cost.call", "data": {"role": "overseer", "instance": "alpha", "total_cost_usd": 4.0}})
        return OverseerVerdict(approved=False, reasons="covered by alpha")

    seat.answers = [first, second]

    async def both():
        one = asyncio.create_task(gate.review("reviewer", "c1", definition="reviewer", brief="row 1", grant=Grant()))
        two = asyncio.create_task(gate.review("reviewer", "c2", definition="reviewer", brief="row 1 again",
                                              grant=Grant()))
        await asyncio.sleep(0.05)
        assert len(seat.tasks) == 1, "the second review waits for the first, view included"
        release.set()
        return await one, await two

    one, two = asyncio.run(both())
    assert one.approved and not two.approved
    assert "- alpha — reviewer; child of reviewer, depth 1" in seat.tasks[1]
    reviews = [r["data"] for r in rows if r["event"] == "overseer.review"]
    assert [(d["key"], d["cost_usd"], d["compaction_cost_usd"]) for d in reviews] == [
        ("overseer/reviewer/c1", 3.0, 1.0), ("overseer/reviewer/c2", 0.5, 0.5)]


def test_three_reviews_failed_in_a_row_are_a_run_incident():
    """Main's ruling C3: the overseer gates every hand-out, so its failing again and again hits every
    agent; a verdict between failures resets the count."""
    from auto_research.harness.loop import RunIncident
    from auto_research.schemas import OverseerVerdict
    from auto_research.schemas.unit import Grant
    from auto_research.units.overseer import FAILURE_LIMIT

    rows: list = []
    control = _Control()
    gate, seat, _spawner = _gate(rows, control)

    async def fails(key):
        raise RuntimeError("the review ended without an accepted turn_end")

    async def files(key):
        return OverseerVerdict(approved=False, reasons="Split it.")

    seat.answers = [fails, fails, files, *[fails] * FAILURE_LIMIT]

    async def run(n):
        return [await gate.review("reviewer", f"c{i}", definition="reviewer", brief="b", grant=Grant())
                for i in range(n)]

    outcomes = asyncio.run(run(3))
    assert [o.failure is not None for o in outcomes] == [True, True, False] and not control.failed
    outcomes = asyncio.run(run(FAILURE_LIMIT))
    assert all(o.failure is not None and not o.approved for o in outcomes)
    (incident,) = control.failed
    assert isinstance(incident, RunIncident) and f"failed {FAILURE_LIMIT} reviews in a row" in str(incident)


def test_the_overseers_seat_takes_edits_to_its_model_and_caps_only():
    """Main's ruling C4: refused at the launch's seat check, before any file."""
    from auto_research.graph.runtime import check_seat_topology
    from auto_research.units.seats import SeatError
    from tests.test_seats import _seat_topology, _units

    def topology(edits):
        asyncio.run(check_seat_topology("c4", _seat_topology(_units(1)), resume=False, monitor=None,
                                        overseer=edits))

    topology({"model": "analyst", "caps": {"react_loop": "react_loop_cap"}})
    with pytest.raises(SeatError, match="seat overseer: reach, tool_sets: the overseer's seat takes edits to "
                                        "caps and model only"):
        topology({"tool_sets": ["web"], "reach": {"read": ["run"]}})


def test_the_hand_outs_brief_is_shown_whole():
    """Review E3 A3: the team view cuts a long brief; the hand-out's own brief goes to review whole."""
    from auto_research.units.overseer import VIEW_TEXT_CHARS, review_task

    brief = "x" * (VIEW_TEXT_CHARS + 50) + " the tail"
    task = review_task(caller="reviewer", definition="reviewer", brief=brief, grant=None, view="")
    assert "the tail" in task and "cut at" not in task


# ── slow: production's run_research ───────────────────────────────────────────────────────────


def _overseen(tmp_path: Path, monkeypatch, *, config: dict | None = None):
    """The spawn tests' run (``tests/test_spawn._research_run``) with the overseer's network of its own:
    its model role is on the ``google`` stand-in vendor, scripted here. Returns ``(reviewer's network,
    children's, overseer's, run_id)``."""
    from auto_research.models import registry
    from tests.invariants import drivers
    from tests.test_spawn import _research_run

    reviewer_net, child_net, _product, run_id = _research_run(tmp_path, monkeypatch, config=config)
    overseer_net = drivers.ScriptedProvider()
    vendors = {"openai": child_net, "google": overseer_net}
    monkeypatch.setattr(registry, "provider_for", lambda vendor: vendors.get(vendor) or drivers._Unscripted(vendor))
    return reviewer_net, child_net, overseer_net, run_id


def _launch(reviewer_net, run_id, tmp_path, *, overseer=True, human=None, resume=False):
    from tests.test_spawn import _launch as launch

    return launch(reviewer_net, run_id, tmp_path, human=human, overseer=overseer, resume=resume)


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=300))


def _child_files() -> list:
    from tests.invariants.drivers import CLAIM
    from tests.test_spawn import _human_report

    return [("write_report", {"content": _human_report(CLAIM)}), ("turn_end", {"summary": "filed"})]


def _reviewer_files(seen: list[str] | None = None):
    from tests.invariants.drivers import CLAIM
    from tests.test_spawn import _human_report

    def write(sent):
        if seen is not None:
            seen.append(sent.results_text())
        return ("write_report", {"content": _human_report(CLAIM)})

    return [write, ("turn_end", {"summary": "filed"})]


@pytest.mark.slow
def test_an_approved_spawn_goes_and_its_review_is_on_the_ledger(tmp_path, monkeypatch):
    from tests.test_spawn import _ledger

    reviewer_net, child_net, overseer_net, run_id = _overseen(tmp_path, monkeypatch)
    reviewer_net.load([
        ("spawn", {"definition": "reviewer", "name": "alpha", "brief": "brief-alpha: review the band ratio study."}),
        ("wait_for_reply", {"timeout_s": 120}),
        *_reviewer_files(),
    ])
    child_net.load(_child_files())
    overseer_net.load(_verdict(APPROVE))

    result = _run(_launch(reviewer_net, run_id, tmp_path))

    assert result.verdict.title  # the root filed its report to the human
    assert not reviewer_net.errors and not child_net.errors and not overseer_net.errors
    assert not overseer_net.script and not child_net.script
    rows = _ledger(tmp_path)
    (request,) = [r for r in rows if r["event"] == "overseer.request"]
    (review,) = [r for r in rows if r["event"] == "overseer.review"]
    assert request["actor"] == review["actor"] == "overseer"
    assert {k: review["data"][k] for k in ("key", "from", "call", "definition", "grant", "verdict")} == {
        "key": "overseer/reviewer/c1_0", "from": "reviewer", "call": "c1_0", "definition": "reviewer",
        "grant": {"spawn": [], "author_tools": [], "max_agents": None, "max_depth": None}, "verdict": "approved"}
    assert review["data"]["reasons"] == "One finishable review task no unit covers."
    assert isinstance(review["data"]["cost_usd"], float)
    assert request["data"]["task_receipt"].startswith("input:")
    # Its task: the hand-out and the team as it stands; its tools: the report tools alone.
    task = overseer_net.sent[0].user_text()
    assert "Spawn by: reviewer\nDefinition to start: reviewer" in task
    assert "brief-alpha: review the band ratio study." in task and "- reviewer — reviewer; starting unit" in task
    assert set(overseer_net.sent[0].tools) == {"write_report", "edit_report", "turn_end"}
    # The review came before the child: the child spawned once, under the call's own name.
    order = [r["event"] for r in rows if (r["event"], r["actor"]) in (
        ("overseer.review", "overseer"), ("unit.spawn", "alpha"))]
    assert order == ["overseer.review", "unit.spawn"]
    seat = [r for r in rows if r["event"] == "unit.seat" and r["actor"] == "overseer"]
    assert seat and seat[0]["data"]["definition"] == "overseer"
    assert not [r for r in rows if r["event"] == "inbox.put" and r["data"].get("to") == "overseer"]


@pytest.mark.slow
def test_a_rejected_spawn_returns_its_reasons_and_the_revised_one_goes(tmp_path, monkeypatch):
    from tests.test_spawn import _ledger

    reviewer_net, child_net, overseer_net, run_id = _overseen(tmp_path, monkeypatch)
    seen: list[str] = []
    reviewer_net.load([
        ("spawn", {"definition": "reviewer", "name": "alpha", "brief": "brief-alpha: review everything."}),
        lambda sent: seen.append(sent.results_text()) or (
            "spawn", {"definition": "reviewer", "name": "alpha", "brief": "brief-alpha: review row 2 of the study."}),
        ("wait_for_reply", {"timeout_s": 120}),
        *_reviewer_files(),
    ])
    child_net.load(_child_files())
    overseer_net.load([*_verdict(REJECT), *_verdict(APPROVE)])

    _run(_launch(reviewer_net, run_id, tmp_path))

    assert not reviewer_net.errors and not child_net.errors and not overseer_net.errors
    assert ("spawn was not approved by the overseer, which reviews how work is cut before it is handed out. "
            "Its reasons:\nSplit-the-brief: name the row to review.\nRevise the brief or the grant and call "
            "spawn again.") in seen[0]
    rows = _ledger(tmp_path)
    assert [r["data"]["verdict"] for r in rows if r["event"] == "overseer.review"] == ["rejected", "approved"]
    children = [r["actor"] for r in rows if r["event"] == "unit.spawn" and r["data"].get("parent") == "reviewer" and r["data"].get("call")]
    assert len(children) == 1, "the rejected hand-out started nothing"
    assert not [r for r in rows if r["event"] == "spawn.refused"]
    # One overseer, one conversation: its second review opens on its first.
    second = overseer_net.sent[2].user_text()
    assert "brief-alpha: review row 2 of the study." in second and "brief-alpha: review everything." in second


@pytest.mark.slow
def test_an_ask_and_a_regrant_go_unreviewed(tmp_path, monkeypatch):
    """User ruling 2026-11-30: the overseer reviews spawn only; an ask is like a message, anywhere to
    anywhere, the honest path to a citable value."""
    from tests.test_ask_reports import JOB
    from tests.test_spawn import _ledger

    reviewer_net, child_net, overseer_net, run_id = _overseen(tmp_path, monkeypatch)
    child = "alpha"
    reviewer_net.load([
        ("spawn", {"definition": "reviewer", "name": "alpha", "brief": "brief-alpha: review the band ratio study."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("ask", {"to": child, "brief": JOB}),
        ("regrant", {"child": child, "grant": {"spawn": ["reviewer"]}}),
        ("wait_for_reply", {"timeout_s": 120}),
        *_reviewer_files(),
    ])
    child_net.load([*_child_files(), ("write_report", {"content": "# status\nfailed\n# answer\nNo product.\n"}),
                    ("turn_end", {"summary": "answered"})])
    overseer_net.load(_verdict(APPROVE))

    _run(_launch(reviewer_net, run_id, tmp_path))

    assert not reviewer_net.errors and not child_net.errors and not overseer_net.errors
    assert not overseer_net.script and len(overseer_net.sent) == 2, "one review: the spawn's"
    rows = _ledger(tmp_path)
    assert [r["data"]["definition"] for r in rows if r["event"] == "overseer.review"] == ["reviewer"]
    assert [r["data"]["to"] for r in rows if r["event"] == "job.task"] == [child], "the ask went unreviewed"
    assert [r for r in rows if r["event"] == "job.answer"]
    assert [r for r in rows if r["event"] == "unit.regrant"], "the regrant went unreviewed"


@pytest.mark.slow
def test_a_spawn_the_caps_refuse_is_never_reviewed(tmp_path, monkeypatch):
    """Main's ruling D4: the run's caps are checked before the overseer, so it never reviews a hand-out
    the caps would refuse (the starting reviewer, librarian and lead fill ``max_agents: 3``)."""
    from tests.test_spawn import _ledger

    reviewer_net, child_net, overseer_net, run_id = _overseen(tmp_path, monkeypatch, config={"max_agents": 3})
    reviewer_net.load([
        ("spawn", {"definition": "reviewer", "name": "alpha", "brief": "brief-alpha: review the band ratio study."}),
        *_reviewer_files(),
    ])

    _run(_launch(reviewer_net, run_id, tmp_path))

    assert not reviewer_net.errors and not overseer_net.sent
    rows = _ledger(tmp_path)
    assert [r["data"]["rule"] for r in rows if r["event"] == "spawn.refused"] == ["max_agents"]
    assert not [r for r in rows if r["event"] in ("overseer.request", "overseer.review")]


@pytest.mark.slow
def test_a_review_without_a_verdict_is_the_hand_outs_failure(tmp_path, monkeypatch):
    """The overseer's turn spends its caps and grace without filing: the spawn is answered as not run,
    never approved, and nothing spawns; the run goes on."""
    from tests.test_spawn import _ledger

    caps = {"react_loop_cap": 2, "react_loop_absolute_cap": 6, "react_grace_rounds": 1}
    reviewer_net, child_net, overseer_net, run_id = _overseen(tmp_path, monkeypatch, config=caps)
    seen: list[str] = []
    reviewer_net.load([
        ("spawn", {"definition": "reviewer", "name": "alpha", "brief": "brief-alpha: review the band ratio study."}),
        *_reviewer_files(seen),
    ])
    overseer_net.load([("view_receipt", {"handle": "overseer:h1"})] * 6)

    result = _run(_launch(reviewer_net, run_id, tmp_path))

    assert result.verdict.title, "the run went on"
    assert not reviewer_net.errors and not child_net.errors
    rows = _ledger(tmp_path)
    (review,) = [r["data"] for r in rows if r["event"] == "overseer.review"]
    assert review["verdict"] == "failed" and review["error"].startswith("ReactBudgetExhausted")
    assert "spawn was not run: the overseer's review of it ended without a verdict (ReactBudgetExhausted" in seen[0]
    assert not [r for r in rows if r["event"] == "unit.spawn" and r["data"].get("parent") == "reviewer" and r["data"].get("call")]


@pytest.mark.slow
def test_a_run_without_the_overseer_holds_no_seat_gate_or_line_of_it(tmp_path, monkeypatch):
    from tests.test_spawn import _ledger

    reviewer_net, child_net, overseer_net, run_id = _overseen(tmp_path, monkeypatch)
    reviewer_net.load([
        ("spawn", {"definition": "reviewer", "name": "alpha", "brief": "brief-alpha: review the band ratio study."}),
        ("wait_for_reply", {"timeout_s": 120}),
        *_reviewer_files(),
    ])
    child_net.load(_child_files())

    _run(_launch(reviewer_net, run_id, tmp_path, overseer=False))

    assert not reviewer_net.errors and not child_net.errors and not overseer_net.sent
    rows = _ledger(tmp_path)
    assert not [r for r in rows if r["event"].startswith("overseer.") or r["actor"] == "overseer"]
    start = next(r for r in rows if r["event"] == "run.start")
    assert "overseer" not in start["data"]
    assert [r for r in rows if r["event"] == "unit.spawn" and r["data"].get("parent") == "reviewer" and r["data"].get("call")]


@pytest.mark.slow
def test_a_review_the_run_stopped_in_is_reissued_at_the_resume_and_performs_nothing(tmp_path, monkeypatch):
    from auto_research.hitl.commands import dispatch_command
    from auto_research.models import registry
    from auto_research.run_control import UserInterruptionError
    from tests.invariants import drivers
    from tests.doubles import DoneConnector as _Connector
    from tests.test_spawn import _ledger

    reviewer_net, child_net, overseer_net, run_id = _overseen(tmp_path, monkeypatch)
    human = _Connector()

    async def stop_and_hold(sent):  # the human's /stop arrives while the overseer is in its model call
        await dispatch_command("/stop", human.context)
        await asyncio.Event().wait()

    reviewer_net.load([("spawn", {"definition": "reviewer", "name": "alpha", "brief": "brief-alpha: review the study."})])
    overseer_net.load([stop_and_hold])
    with pytest.raises(UserInterruptionError):
        _run(_launch(reviewer_net, run_id, tmp_path, human=human))
    first = _ledger(tmp_path)
    assert [r["event"] for r in first if r["event"] in ("overseer.request", "overseer.review")] == [
        "overseer.request"]
    turn = next(r["data"]["turn"] for r in first if r["actor"] == "overseer" and r["event"] == "unit.turn.start")

    # A new process: every object afresh, each network scripted with only what is left to do.
    reviewer_net, child_net, overseer_net = (drivers.ScriptedProvider() for _ in range(3))
    vendors = {"openai": child_net, "google": overseer_net}
    monkeypatch.setattr(registry, "provider_for", lambda vendor: vendors.get(vendor) or drivers._Unscripted(vendor))
    seen: list[str] = []
    write, end = _reviewer_files(seen)

    async def after_the_review(sent):
        # The root's model answers once the re-issued review recorded its verdict: a root filing first
        # ends the run, whose teardown cancels a review still in flight.
        for _ in range(1200):
            if any(r["event"] == "overseer.review" for r in _ledger(tmp_path)[len(first):]):
                break
            await asyncio.sleep(0.05)
        return write(sent)

    reviewer_net.load([after_the_review, end])
    overseer_net.load(_verdict(APPROVE))
    result = _run(_launch(reviewer_net, run_id, tmp_path, human=_Connector(), resume=True))

    assert result.verdict.title  # the root filed its report to the human
    assert not reviewer_net.errors and not overseer_net.errors and not overseer_net.script
    rows = _ledger(tmp_path)
    later = rows[len(first):]
    (review,) = [r["data"] for r in later if r["event"] == "overseer.review"]
    assert review["verdict"] == "approved" and review["resumed"] and review["key"] == "overseer/reviewer/c1_0"
    # The overseer's turn went on in its own id; the hand-out was never performed.
    assert not [r for r in later if r["actor"] == "overseer" and r["event"] == "unit.turn.start"]
    assert [r["data"]["turn"] for r in later if r["actor"] == "overseer" and r["event"] == "unit.turn.end"] == [turn]
    assert not [r for r in rows if r["event"] == "unit.spawn" and r["data"].get("parent") == "reviewer" and r["data"].get("call")]
    assert "no child was created" in seen[0]


@pytest.mark.slow
def test_a_review_whose_turn_never_began_is_closed_at_the_resume_without_a_model_call(tmp_path, monkeypatch):
    """Review E3 C1: a kill between a review's request line and its turn: the resume records the review
    as never begun, pays for no turn, and hands nothing out."""
    from auto_research.models import registry
    from tests.invariants import drivers
    from tests.test_spawn import _ledger
    from tests.test_spawn_resume import _cut_ledger

    reviewer_net, child_net, overseer_net, run_id = _overseen(tmp_path, monkeypatch)
    reviewer_net.load([
        ("spawn", {"definition": "reviewer", "name": "alpha", "brief": "brief-alpha: review the band ratio study."}),
        ("wait_for_reply", {"timeout_s": 120}),
        *_reviewer_files(),
    ])
    child_net.load(_child_files())
    overseer_net.load(_verdict(APPROVE))
    _run(_launch(reviewer_net, run_id, tmp_path))
    first = _cut_ledger(tmp_path, lambda rows: next(i for i, r in enumerate(rows) if r["event"] == "overseer.request"))

    reviewer_net, child_net, overseer_net = (drivers.ScriptedProvider() for _ in range(3))
    vendors = {"openai": child_net, "google": overseer_net}
    monkeypatch.setattr(registry, "provider_for", lambda vendor: vendors.get(vendor) or drivers._Unscripted(vendor))
    seen: list[str] = []
    reviewer_net.load(_reviewer_files(seen))
    result = _run(_launch(reviewer_net, run_id, tmp_path, resume=True))

    assert result.verdict.title  # the root filed its report to the human
    assert not reviewer_net.errors and not overseer_net.sent, "the overseer was never called"
    later = _ledger(tmp_path)[len(first):]
    (review,) = [r["data"] for r in later if r["event"] == "overseer.review"]
    assert review["verdict"] == "failed" and review["resumed"] and "before its review began" in review["error"]
    assert not [r for r in later if r["event"] == "unit.spawn" and r["data"].get("parent") == "reviewer" and r["data"].get("call")]
    assert "no child was created" in seen[0]


# ── row ON: the overseer in every run, no switch (user ruling 2026-12-05, option A) ──────────────


@pytest.mark.xfail(strict=True, reason="row ON: the overseer's switch is removed")
def test_no_entry_point_takes_an_overseer_switch():
    """Row ON: the overseer runs in every run, so no entry point names it: ``run_research``, the
    detached launch and its backend's argv, the CLI."""
    import inspect

    from auto_research import run_research
    from auto_research.cli.main import build_parser
    from auto_research.graph import detached

    assert "overseer" not in inspect.signature(run_research).parameters
    assert "overseer" not in inspect.signature(detached.run_research_nohup).parameters
    assert "overseer" not in inspect.signature(detached._default_launcher).parameters
    assert not [a for a in build_parser()._actions if "--overseer" in a.option_strings]


@pytest.mark.slow
@pytest.mark.xfail(strict=True, reason="row ON: every run launched holds the overseer")
def test_a_run_that_spawns_nothing_holds_the_overseer_and_never_calls_it(tmp_path, monkeypatch):
    """Row ON: the seat exists in every run (its file, ``unit.seat``, ``run.start`` ``overseer: true``)
    and costs nothing until a spawn: no model call, no ``overseer.*`` line, no call booked to it."""
    from tests.test_spawn import _launch as launch, _ledger

    reviewer_net, child_net, overseer_net, run_id = _overseen(tmp_path, monkeypatch)
    reviewer_net.load(_reviewer_files())

    result = _run(launch(reviewer_net, run_id, tmp_path))

    assert result.verdict.title and not reviewer_net.errors
    assert not overseer_net.sent, "the overseer's model was never called"
    rows = _ledger(tmp_path)
    start = next(r for r in rows if r["event"] == "run.start")
    assert start["data"]["overseer"] is True
    assert [r["data"]["definition"] for r in rows if r["event"] == "unit.seat" and r["actor"] == "overseer"] == ["overseer"]
    assert not [r for r in rows if r["event"].startswith("overseer.")]
    assert not [r for r in rows if r["event"] == "cost.call" and (r.get("data") or {}).get("role") == "overseer"]


@pytest.mark.slow
@pytest.mark.xfail(strict=True, reason="row ON: a spawn is reviewed with no switch")
def test_a_spawn_in_a_run_launched_with_no_switch_is_reviewed(tmp_path, monkeypatch):
    from tests.test_spawn import _launch as launch, _ledger

    reviewer_net, child_net, overseer_net, run_id = _overseen(tmp_path, monkeypatch)
    reviewer_net.load([
        ("spawn", {"definition": "reviewer", "name": "alpha", "brief": "brief-alpha: review the band ratio study."}),
        ("wait_for_reply", {"timeout_s": 120}),
        *_reviewer_files(),
    ])
    child_net.load(_child_files())
    overseer_net.load(_verdict(APPROVE))

    _run(launch(reviewer_net, run_id, tmp_path))

    assert not reviewer_net.errors and not child_net.errors and not overseer_net.errors
    assert not overseer_net.script, "the overseer filed its verdict"
    rows = _ledger(tmp_path)
    assert [r["data"]["verdict"] for r in rows if r["event"] == "overseer.review"] == ["approved"]
    order = [r["event"] for r in rows if (r["event"], r["actor"]) in (
        ("overseer.review", "overseer"), ("unit.spawn", "alpha"))]
    assert order == ["overseer.review", "unit.spawn"]


@pytest.mark.slow
def test_a_run_whose_launch_recorded_no_overseer_resumes_without_it(tmp_path, monkeypatch):
    """Guard (row ON): a run launched before the overseer was always on, its ``run.start`` holding no
    ``overseer``, resumes as recorded: no seat, gate or line of the overseer, and a spawn goes
    unreviewed. The run is cut right after its ``run.start`` and every trace of the overseer taken out
    (its lines, its seat file and record entry), so its ledger and seat files are what such a run left."""
    import json

    from auto_research.models import registry
    from auto_research.units.seats import record_path, seats_dir
    from tests.invariants import drivers
    from tests.test_spawn import _launch as launch, _ledger
    from tests.test_spawn_resume import _cut_ledger

    reviewer_net, child_net, overseer_net, run_id = _overseen(tmp_path, monkeypatch)
    reviewer_net.load(_reviewer_files())
    _run(launch(reviewer_net, run_id, tmp_path))
    first = _cut_ledger(tmp_path, lambda rows: next(i for i, r in enumerate(rows) if r["event"] == "run.start"))
    kept = []
    for row in first:
        if row.get("actor") == "overseer":
            continue
        if row["event"] == "run.start":
            row["data"].pop("overseer", None)
        kept.append(row)
    (tmp_path / "monitor.jsonl").write_text("".join(json.dumps(r) + "\n" for r in kept), encoding="utf-8")
    (seats_dir(run_id) / "overseer.yaml").unlink(missing_ok=True)
    record = json.loads(record_path(run_id).read_text(encoding="utf-8"))
    record.pop("overseer", None)
    record_path(run_id).write_text(json.dumps(record), encoding="utf-8")

    reviewer_net, child_net, overseer_net = (drivers.ScriptedProvider() for _ in range(3))
    vendors = {"openai": child_net, "google": overseer_net}
    monkeypatch.setattr(registry, "provider_for", lambda vendor: vendors.get(vendor) or drivers._Unscripted(vendor))
    reviewer_net.load([
        ("spawn", {"definition": "reviewer", "name": "alpha", "brief": "brief-alpha: review the band ratio study."}),
        ("wait_for_reply", {"timeout_s": 120}),
        *_reviewer_files(),
    ])
    child_net.load(_child_files())
    result = _run(launch(reviewer_net, run_id, tmp_path, resume=True))

    assert result.verdict.title and not reviewer_net.errors and not child_net.errors
    assert not overseer_net.sent
    later = _ledger(tmp_path)[len(kept):]
    assert not [r for r in later if r["event"].startswith("overseer.") or r.get("actor") == "overseer"]
    assert [r for r in later if r["event"] == "unit.spawn" and r["actor"] == "alpha"], "the spawn went unreviewed"

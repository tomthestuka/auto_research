"""A parent's re-brief of its child (row 6a N; user rulings 3, 7 and 10, 2026-11-30; ``units.spawn``).

Slow: production's ``run_research`` on the spawn tests' scripted run (``tests/test_spawn.py``): the
reviewer spawns a worker, re-briefs it once it has reported, and the child's second brief turn opens
with its own history; a re-brief while the child's brief is unpaired is refused and goes once the report
is in; an open ``ask`` of the child blocks nothing; the brief cap per child (``max_briefs``) refuses the
one past it; each report is stamped with the brief it answers; an overseen run's overseer is told of a
re-brief (``overseer.notice``), reads it at its next review, and is never asked.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.test_spawn import _human_report, _launch, _ledger, _research_run

CHILD = "counter"
FIRST = "Say how many rows the product holds."
SECOND = "Now say which band holds the most counts."


def _child_turns(answer: str = "# status\nsucceeded\n# answer\nThe product holds two rows.\n"):
    """The child's model, one dispatcher for every turn: a brief turn writes its report and files; a job
    turn (an ``ask``) writes its answer and files. Each turn's first call is kept (``openings``)."""
    from tests.invariants.drivers import CLAIM, report_content

    openings: list = []

    def turn(sent):
        last = sent.messages[-1]
        results = getattr(last, "results", None) or ()
        if results and results[-1].name == "write_report" and not results[-1].is_error:
            return ("turn_end", {"summary": "filed"})
        openings.append(sent)
        task = next(m.content for m in reversed(sent.messages)
                    if getattr(m, "role", None) == "user" and isinstance(m.content, str))
        if "asks you this job" in task:
            return ("write_report", {"content": answer})
        return ("write_report", {"content": report_content("worker", claim=CLAIM)})

    return turn, openings


def test_a_child_whose_life_ended_takes_no_brief_and_a_name_the_run_folder_holds_is_refused(tmp_path, monkeypatch):
    """Review 6a N B2: a child that failed to start (its life task over) is refused a re-brief, which nothing
    would ever run; B1: a child's folder is ``runs/<run>/<name>``, so a name the run folder already holds (the
    coding worktrees, the seat files) is refused."""
    from types import SimpleNamespace

    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.sandbox.workspace import run_dir
    from auto_research.units import Run, RunScope
    from auto_research.units.definitions import definition_of
    from auto_research.units.spawn import Child, Spawner

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    rows: list = []

    class Monitor:
        async def record(self, team, event, *, level, actor, summary, data):
            rows.append({"event": event, "data": data})

    spawner = Spawner(Run(max_agents=20, max_depth=5, scope=RunScope(
        read=frozenset({"run", "runs", "papers", "toolkits", "software"}), write=frozenset({"own"}), network=True,
        environments=frozenset())), context=SimpleNamespace(run_id="rb", run_control=None, monitor=Monitor()))
    spawner.run.start(definition_of("reviewer"), instance="reviewer")

    async def ended():
        return None

    async def go():
        task = asyncio.create_task(ended())
        await task
        spawner.children[CHILD] = Child(instance=CHILD, parent="reviewer", definition="analyst",
                                        source=CHILD, unit=SimpleNamespace(), status="failed", task=task, briefs=1)
        return await spawner.rebrief("reviewer", CHILD, SECOND, call="c2")

    outcome = asyncio.run(go())
    assert outcome.is_error and outcome.text.startswith(f"rebrief was refused: child: {CHILD} has ended (failed)")
    assert [r["data"]["rule"] for r in rows if r["event"] == "rebrief.refused"] == ["child"]
    assert not [r for r in rows if r["event"] == "spawn.task"] and spawner.children[CHILD].queue.empty()
    (run_dir("rb") / "notes").mkdir(parents=True)
    assert spawner.name_holder("notes") == "the run's folder holds it"
    assert spawner.name_holder("authoring") == spawner.name_holder("seats") == "the run reserves it"


@pytest.mark.slow
def test_a_rebrief_waits_for_the_report_continues_the_childs_history_and_stops_at_the_cap(tmp_path, monkeypatch):
    from tests.invariants.drivers import CLAIM
    from tests.test_ask_reports import JOB

    reviewer_net, child_net, _product, run_id = _research_run(tmp_path, monkeypatch, config={"max_briefs": 2})
    answers: list[str] = []

    def seen(item):
        def call(sent):
            answers.append(sent.results_text())
            return item
        return call

    reviewer_net.load([
        ("spawn", {"definition": "analyst", "name": CHILD, "brief": FIRST}),
        # Unpaired: the child is still on its first brief.
        ("rebrief", {"child": CHILD, "brief": SECOND}),
        seen(("wait_for_reply", {"timeout_s": 120})),
        # An open ask of the child blocks nothing (user ruling 10).
        ("ask", {"to": CHILD, "brief": JOB}),
        ("rebrief", {"child": CHILD, "brief": SECOND}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("wait_for_reply", {"timeout_s": 120}),
        # Past the cap: its spawn's brief and one re-brief are the two max_briefs allows.
        ("rebrief", {"child": CHILD, "brief": "A third piece of work."}),
        lambda sent: answers.append(sent.results_text()) or ("write_report", {"content": _human_report(CLAIM)}),
        ("turn_end", {"summary": "filed"}),
    ])
    turn, openings = _child_turns()
    child_net.load([turn] * 6)

    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))

    assert not reviewer_net.errors and not child_net.errors and not reviewer_net.script
    rows = _ledger(tmp_path)
    # The refusals, in the parent's words and on the ledger.
    assert (f"rebrief was refused: unpaired: {CHILD} is still working on its brief brief/1"
            in answers[0]), answers[0]
    assert (f"rebrief was refused: max_briefs: {CHILD} has had its 2 briefs from you, the run's cap per child "
            "of 2" in answers[-1])
    assert [r["data"]["rule"] for r in rows if r["event"] == "rebrief.refused"] == ["unpaired", "max_briefs"]
    # One transport: each brief a spawn.task, keyed brief/<n>, from the parent; the second by the rebrief's call.
    tasks = [r["data"] for r in rows if r["event"] == "spawn.task"]
    assert [(t["key"], t["n"], t["parent"]) for t in tasks] == [("brief/1", 1, "reviewer"), ("brief/2", 2, "reviewer")]
    assert tasks[1]["call"] == "c5_0"
    # Each brief paired with exactly one report, stamped with that brief's receipt and version.
    reports = [r["data"] for r in rows if r["event"] == "spawn.report"]
    assert [(r["key"], r["filed"]) for r in reports] == [("brief/1", True), ("brief/2", True)]
    for task, report in zip(tasks, reports, strict=True):
        assert report["answers"] == {"receipt": task["task_receipt"], "sha256": task["sha256"]}
        assert report["msg_id"] == f"report/{CHILD}/{task['key']}"
    results = {r["data"]["key"]: r["data"] for r in rows if r["event"] == "unit.turn.result" and r["actor"] == CHILD}
    assert results["brief/2"]["answers"] == reports[1]["answers"]
    # The ask's answer is stamped with the job it answers.
    (job,) = [r["data"] for r in rows if r["event"] == "job.task"]
    (answer,) = [r["data"] for r in rows if r["event"] == "job.answer"]
    assert answer["answers"] == {"receipt": job["task_receipt"], "sha256": job["sha256"]}
    # The second brief's turn opens with the child's history (its earlier turns from the ledger), then the
    # re-brief; the first opened on the system prompt and its brief alone.
    starts = [r["data"] for r in rows if r["event"] == "unit.turn.start" and r["actor"] == CHILD]
    assert [s["key"] for s in starts if s["action"] == "brief"] == ["brief/1", "brief/2"]
    (second,) = [s for s in openings if SECOND in str(s.messages[-1].content)]
    first = openings[0]
    assert [getattr(m, "role", None) for m in first.messages] == ["system", "user"]
    assert [getattr(m, "role", None) for m in second.messages] == ["system", "user", "user"]
    record, task = second.messages[1].content, second.messages[2].content
    assert record.startswith("[The runtime compacted your conversation") and FIRST in record
    assert FIRST not in task and "your next piece of work" in task
    brief2 = next(s for s in starts if s["key"] == "brief/2")
    assert brief2["base"] is not None, "the turn continues the child's earlier turns"


@pytest.mark.slow
def test_an_overseen_run_tells_the_overseer_of_a_rebrief_and_asks_nothing(tmp_path, monkeypatch):
    """User ruling 7: a re-brief needs no approval; the overseer is told, reads it at its next review,
    and the team view shows the child's current brief."""
    from tests.invariants.drivers import CLAIM
    from tests.test_overseer import APPROVE, _launch as _overseen_launch, _overseen, _verdict

    reviewer_net, child_net, overseer_net, run_id = _overseen(tmp_path, monkeypatch)
    reviewer_net.load([
        ("spawn", {"definition": "analyst", "name": CHILD, "brief": FIRST}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("rebrief", {"child": CHILD, "brief": SECOND}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("spawn", {"definition": "analyst", "name": "second_counter", "brief": "Count the rows again."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("write_report", {"content": _human_report(CLAIM)}),
        ("turn_end", {"summary": "filed"}),
    ])
    turn, _openings = _child_turns()
    child_net.load([turn] * 6)
    tasks: list[str] = []

    def review(sent):
        tasks.append(sent.user_text())
        return _verdict(APPROVE)[0]

    overseer_net.load([review, _verdict(APPROVE)[1], review, _verdict(APPROVE)[1]])

    asyncio.run(asyncio.wait_for(_overseen_launch(reviewer_net, run_id, tmp_path), timeout=300))

    assert not reviewer_net.errors and not child_net.errors and not overseer_net.errors
    assert not reviewer_net.script and not overseer_net.script, "two reviews, one per spawn"
    rows = _ledger(tmp_path)
    assert [r["data"]["from"] for r in rows if r["event"] == "overseer.request"] == ["reviewer", "reviewer"]
    (notice,) = [r for r in rows if r["event"] == "overseer.notice"]
    task2 = next(r["data"] for r in rows if r["event"] == "spawn.task" and r["data"]["key"] == "brief/2")
    assert notice["actor"] == "overseer" and notice["data"] == {
        "from": "reviewer", "to": CHILD, "key": "brief/2", "task_receipt": task2["task_receipt"]}
    # Read at its next review, never in a turn of its own: its first review saw no re-brief.
    assert "Re-briefs and stops since your last review" not in tasks[0]
    told = tasks[1].split("Re-briefs and stops since your last review", 1)[1].split("The team as it stands:", 1)
    assert f"- reviewer handed {CHILD} its brief brief/2." in told[0]
    assert SECOND in told[1] and FIRST not in told[1], "the team view shows the child's current brief"
    assert "Name of the new unit: second_counter" in tasks[1]

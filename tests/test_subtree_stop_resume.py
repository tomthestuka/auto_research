"""A parent's stop of its subtree and the run's death (row S5 of the subtree-stop plan; main's rulings Q2-Q4,
2026-12-03; API: ``logs/dev/subtree-stop/subtree_stop_api.md``).

Quick, on production's pieces: which stops a ledger holds open and which instances they end
(``units.run.open_stops``, ``stopped_set``), read before any wiring; the monitor never opens a stopped
instance again (``RunMonitor.open_instance``, live and over a reopened ledger); and, on a run wired as
production wires it (the oracle's ``open_run``), the answer turn of a unit outside the subtree that the stop
cancelled ends on the ledger (``unit.turn.end``, outcome ``stopped``) at the stop itself.

The kill-point resumes are in ``tests/test_resume_e2e.py`` (slow).
"""

from __future__ import annotations

import pytest

from tests.test_subtree_stop import JOB, LEAD, LIBRARIAN, _filed, _hang, _rows, _run, _until

S5 = pytest.mark.xfail(strict=True, reason="row S5: a stop survives the run's death (not built yet)")


def _spawn(name, parent, call=None, seq=0):
    data = {"instance": name, "definition": "analyst", "parent": parent, "call": call}
    return {"event": "unit.spawn", "actor": name, "sequence": seq, "data": data}


def _stop(name, seq, *, child="worker", call="s1", by=LEAD):
    return {"event": "unit.stop", "actor": name, "sequence": seq,
            "data": {"instance": name, "by": by, "child": child, "call": call, "key": None, "open": []}}


@S5
def test_a_stop_cut_after_its_leaf_is_marked_is_open_and_ends_its_whole_subtree():
    """A kill after the leaf's ``unit.stop`` and before the child's: the stop is open, and the instances it
    ends are the child's whole subtree by the ledger's own parent pointers, read with no instance table."""
    from auto_research.units.run import open_stops, stopped_set

    rows = [_spawn("reviewer", None, seq=1), _spawn(LEAD, "reviewer", seq=2), _spawn("other", LEAD, "c0", 3),
            _spawn("worker", LEAD, "c1", 4), _spawn("helper", "worker", "c2", 5), _stop("helper", 6)]
    assert open_stops(rows) == [{"by": LEAD, "child": "worker", "call": "s1"}]
    held = stopped_set(rows)
    assert set(held) == {"helper", "worker"}, held
    assert all((v["by"], v["child"], v["call"]) == (LEAD, "worker", "s1") for v in held.values())
    done = [*rows, _stop("worker", 7),
            {"event": "stop.end", "actor": LEAD, "sequence": 8,
             "data": {"parent": LEAD, "instance": "worker", "call": "s1", "steps": []}}]
    assert open_stops(done) == []
    assert set(stopped_set(done)) == {"helper", "worker"}
    # Another call's end closes nothing of this stop.
    other = [*rows, {"event": "stop.end", "actor": LEAD, "sequence": 7,
                     "data": {"parent": LEAD, "instance": "worker", "call": "s9", "steps": []}}]
    assert open_stops(other) == [{"by": LEAD, "child": "worker", "call": "s1"}]


@S5
def test_a_stopped_instance_is_never_opened_again_on_the_ledger(tmp_path):
    """Q4: once an instance holds a ``unit.stop`` line, opening it again writes nothing, in the process that
    stopped it and in a monitor reopened over its ledger (a resume)."""
    from auto_research.monitor import RunMonitor

    path = tmp_path / "monitor.jsonl"

    async def live():
        monitor = RunMonitor(chatter=10, jsonl_path=path, run_id="r")
        await monitor.open_instance("worker", definition="analyst", parent=LEAD, call="c1")
        await monitor.open_instance("other", definition="analyst", parent=LEAD, call="c2")
        monitor.record_now("run", "unit.stop", level=2, actor="worker", summary="worker stopped by lead",
                           data={"instance": "worker", "by": LEAD, "child": "worker", "call": "s1"})
        await monitor.close_instance("worker", reason=f"stopped by {LEAD}")
        await monitor.close_instance("other", reason="the run ended")
        await monitor.open_instance("worker", definition="analyst", parent=LEAD, call="c1")

    async def reopened():
        monitor = RunMonitor(jsonl_path=path, run_id="r")
        await monitor.open_instance("worker", definition="analyst", parent=LEAD, call="c1")
        await monitor.open_instance("other", definition="analyst", parent=LEAD, call="c2")

    def spawns(name):
        from auto_research.monitor.events import read_rows

        return [r for r in read_rows(path) if r["event"] == "unit.spawn" and r["actor"] == name]

    _run(live())
    assert len(spawns("worker")) == 1, "the process that stopped it opened it again"
    _run(reopened())
    assert len(spawns("worker")) == 1, "a resumed monitor opened a stopped instance again"
    assert len(spawns("other")) == 2, "an instance the run ended is opened again at a resume, as before"


@S5
def test_the_answer_turn_a_stop_cancels_outside_its_subtree_ends_on_the_ledger(tmp_path):
    """Q3: the coordinator (stopped by the reviewer) had asked the librarian (outside its subtree) a job, and
    the librarian was in its answer turn. The stop closes the job (``job.stopped``) and the librarian's
    cancelled answer turn ends on the ledger once (``unit.turn.end`` keyed ``job/<id>``, outcome ``stopped``),
    before ``stop.end``; the librarian takes its next turn."""
    from tests.invariants.drivers import open_run

    seen: dict[str, object] = {}

    async def go():
        async with open_run(tmp_path) as run:
            spawner = run.spawner
            lead, librarian = run.models["lead"], run.models["librarian"]
            lead.load([("ask", {"to": LIBRARIAN, "brief": JOB}), _hang])
            librarian.load([_hang, _hang])

            async def stop(sent):
                await _until(lambda: len(librarian.sent) == 1 and len(lead.sent) == 2,
                             what="the librarian's answer turn")
                seen["job"] = next(j for j in spawner.jobs.values() if j.requester == LEAD).id
                await spawner.stop("reviewer", LEAD, call="s1")
                await spawner.stop("reviewer", LEAD, call="s2", confirm=True)
                return ("rebrief", {"child": LIBRARIAN, "brief": "Find one paper on band ratios."})

            async def then_file(sent):
                await _until(lambda: len(librarian.sent) == 2, what="the librarian's next turn")
                return _filed()[0]

            turn = await run.turn("reviewer", [("rebrief", {"child": LEAD, "brief": "Tabulate the ratios."}),
                                               stop, then_file, _filed()[1]])
            return turn, _rows(run)

    turn, rows = _run(go())
    assert turn.filed, turn.error
    key = f"job/{seen['job']}"
    ends = [r for r in rows if r["event"] == "unit.turn.end" and r["actor"] == LIBRARIAN
            and r["data"].get("key") == key]
    assert len(ends) == 1 and ends[0]["data"]["outcome"] == "stopped", ends
    (closed,) = [r for r in rows if r["event"] == "job.stopped"]
    (end,) = [r for r in rows if r["event"] == "stop.end"]
    assert closed["sequence"] < ends[0]["sequence"] < end["sequence"]
    starts = [r["data"].get("key") for r in rows if r["event"] == "unit.turn.start" and r["actor"] == LIBRARIAN]
    assert starts == [key, "brief/1"], starts
    assert not [r for r in rows if r["event"] == "unit.stop" and r["actor"] == LIBRARIAN]


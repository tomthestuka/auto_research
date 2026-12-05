"""A parent's stop of its own subtree (row S1 of the subtree-stop plan; user rulings 2026-12-02/03;
``units.spawn.Spawner.stop``).

Quick, on the registry's own pieces: the subtree leaf to root (``Run.subtree``); the stop lines read back
(``units.run.stopped_instances``, ``child_turns``: one failed turn per stop, under the named child); one
instance ended on the ledger (``RunMonitor.close_instance``); the overseer's notice of a stop
(``units.overseer.rebrief_notices``); the resumes of one seat (``RunControl.resumes_of``).

Quick, through production's entry points on a run wired as production wires it (the oracle's
``open_run``: ``wire_seats``, the run's spawn registry, real model handles over scripted provider
networks; the reviewer at the root, the coordinator ``analyst_lead`` and the librarian under it, two
working analyst seats under the coordinator): the stop is called as the ``stop`` tool will call it (row
S2), from inside the parent's turn (``Spawner.stop``), and the parent's other calls are its real tools.

1. an idle child stops without a confirm: ``unit.stop``, ``unit.end`` "stopped by", ``stop.end`` with its
   checklist; rebrief, regrant and ask of it answer that it was stopped, and the children table says so;
2. a stalled child: a stop warns (``stop.warned``, nothing cancelled), a ``confirm`` without a warning in
   the turn warns, a confirmed one stops; each stop is one failed turn in the caller's restart window, and
   at the limit its next spawn is refused ``restart_intensity``;
3. a subtree at work: a grandchild in its turn, a job the child asked out, a job a unit outside asked in, a
   message resume in flight: all cancelled; the outside asker is answered once; ``unit.end`` leaf to root;
   nothing of the subtree acts after its ``unit.stop``;
4. refusals (not a child, already stopped, the run ending) and, in an overseen run, the overseer told
   (``overseer.notice`` kind ``stop``), never asked;
5. a spawn by the child waiting for the overseer when its parent stops it: its review runs on and is
   recorded, the hand-out never performed (no instance is left orphaned).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from tests.invariants.drivers import CLAIM, report_content

JOB = "# question\nWhat band ratio does the product give?\n# wanted\nThe ratio, a number with its receipt.\n"
LEAD, WORKER0, WORKER1, LIBRARIAN = "analyst_lead", "analyst_worker_0", "analyst_worker_1", "librarian_io"
#: What a stopped unit may still leave on the ledger after its ``unit.stop``: its end, its cleanup, and the
#: stop's own record of its jobs (``job.stopped``, a ``job.answer`` naming the stop).
CLEANUP = {"unit.stop", "unit.end", "inbox.cleared", "spawn.close_error", "spawn.close_timeout", "job.stopped"}


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=240))


async def _until(predicate, *, what: str, timeout: float = 60.0) -> None:
    """Wait until ``predicate()`` holds (the run's own tasks run meanwhile)."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not predicate():
        if loop.time() > end:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.01)


async def _hang(sent):
    """A model call that never answers: a stalled vendor (the provider network lies outside the code)."""
    await asyncio.Event().wait()


def _last_result(sent) -> str:
    return str(sent.messages[-1].results[-1].content)


def _rows(run, event=None):
    return [r for r in run._ledger_events() if event is None or r["event"] == event]


def _filed(role: str = "reviewer") -> list:
    return [("write_report", {"content": report_content(role, claim=CLAIM)}), ("turn_end", {"summary": "filed"})]


def _after_stop(rows, names):
    """Every line a stopped unit wrote after its ``unit.stop`` but its end and cleanup."""
    stopped_at = {r["actor"]: r["sequence"] for r in rows if r["event"] == "unit.stop"}
    return [(r["actor"], r["event"]) for r in rows if r.get("actor") in names and r["actor"] in stopped_at
            and r["sequence"] > stopped_at[r["actor"]] and r["event"] not in CLEANUP
            and not (r["event"] == "job.answer" and r["data"].get("stopped"))]


# ── quick: the registry's pieces ──────────────────────────────────────────────────────────────


def _registry():
    from auto_research.schemas.unit import Grant
    from auto_research.units import Run, RunScope
    from auto_research.units.definitions import definition_of

    run = Run(max_agents=20, max_depth=5, scope=RunScope(read=frozenset({"run", "runs", "papers", "toolkits", "software"}),
                                                         write=frozenset({"own"}), network=True,
                                                         environments=frozenset()))
    reviewer = definition_of("reviewer")
    run.start(reviewer, instance="root")
    run.start(reviewer.model_copy(update={"grant": Grant(spawn=("reviewer",))}), instance="lead", parent="root")
    # A starting seat under another starting seat: both at depth 0, the helper one generation below.
    run.start(reviewer.model_copy(update={"grant": Grant()}), instance="helper", parent="lead")
    run.spawn("lead", reviewer.model_copy(update={"grant": Grant(spawn=("reviewer",))}), call="c1", name="kid")
    run.spawn("kid", reviewer.model_copy(update={"grant": Grant()}), call="c2", name="grandkid")
    run.open_group("kid", "c3")
    run.spawn("root", reviewer.model_copy(update={"grant": Grant()}), call="c4", name="other")
    return run


def test_a_subtree_is_its_root_and_every_instance_under_it_leaf_to_root():
    run = _registry()
    assert run.subtree("lead") == ["kid/c3", "grandkid", "kid", "helper", "lead"]
    assert run.subtree("kid") == ["kid/c3", "grandkid", "kid"]
    assert run.subtree("other") == ["other"]
    assert run.subtree("nobody") == []
    # A topology may list a seat before its parent: the seat still comes down first (one generation below).
    from auto_research.schemas.unit import Grant
    from auto_research.units.definitions import definition_of

    early = _registry()
    seat = definition_of("reviewer").model_copy(update={"grant": Grant()})
    early.start(seat, instance="listed_first", parent="listed_second")
    early.start(seat, instance="listed_second", parent="root")
    assert early.subtree("listed_second") == ["listed_first", "listed_second"]


def test_the_stop_lines_read_back_and_count_one_failed_turn_under_the_named_child():
    from auto_research.units.run import child_turns, stopped_instances

    def stop(seq, instance, child, key=None):
        return {"event": "unit.stop", "sequence": seq, "actor": instance,
                "data": {"instance": instance, "by": "p", "child": child, "call": "c9", "key": key, "open": []}}

    rows = [{"event": "spawn.report", "sequence": 1, "actor": "a",
             "data": {"instance": "a", "parent": "p", "key": "brief/1", "turn": "filed"}},
            stop(2, "a_child", "a", key="brief/1"), stop(3, "a", "a", key="brief/2"), stop(4, "b", "b")]
    turns = child_turns(rows)
    assert [(t.label(), t.failed) for t in turns["p"]] == [("a brief/1", False), ("a brief/2", True),
                                                           ("b stop", True)]
    assert "a_child" not in turns, "only the named child counts, in its parent's window"
    stopped = stopped_instances(list(reversed(rows)))
    assert set(stopped) == {"a_child", "a", "b"}
    assert stopped["a_child"] == {"by": "p", "child": "a", "call": "c9", "key": "brief/1", "open": [], "sequence": 2}
    # A fresh turn of the parent empties its window, the stop's turn too.
    rows.append({"event": "unit.turn.start", "sequence": 5, "actor": "p", "data": {"action": "brief"}})
    assert child_turns(rows).get("p") is None


def test_one_instance_ends_on_the_ledger_once_and_the_run_end_skips_it(tmp_path):
    from auto_research.monitor import RunMonitor

    async def go():
        monitor = RunMonitor(chatter=10, jsonl_path=tmp_path / "monitor.jsonl", run_id="r")
        for name in ("a", "b"):
            await monitor.open_instance(name, definition="analyst")
        await monitor.record("run", "door.call", level=3, actor="a", summary="a's step", data={})
        stepped = monitor.last_event_at("a")
        await monitor.record("run", "inbox.put", level=3, actor="a", summary="a text for a", data={})
        first = await monitor.close_instance("a", reason="stopped by p")
        again = await monitor.close_instance("a", reason="stopped by p")
        never = await monitor.close_instance("z", reason="stopped by p")
        rest = await monitor.close_instances(reason="the run ended")
        return first, again, never, rest, (stepped, monitor.last_event_at("a")), monitor.last_event_at("z")

    first, again, never, rest, (stepped, last), unknown = _run(go())
    assert (first, again, never, rest) == (True, False, False, ["b"])
    # A unit's last step is its own: a text put in its inbox and its end are not.
    assert stepped is not None and last == stepped and unknown is None
    reopened = __import__("auto_research.monitor", fromlist=["RunMonitor"]).RunMonitor(
        jsonl_path=tmp_path / "monitor.jsonl", run_id="r")
    assert _run(reopened.close_instance("a", reason="again")) is False, "a reopened ledger knows it ended"


def test_the_overseer_reads_a_stop_beside_the_rebriefs_since_its_last_review():
    from auto_research.units.overseer import rebrief_notices

    rows = [{"event": "overseer.notice", "data": {"from": "p", "to": "c", "key": "brief/2"}},
            {"event": "overseer.request", "data": {}},
            {"event": "overseer.notice", "data": {"from": "p", "to": "c", "key": "brief/3"}},
            {"event": "overseer.notice", "data": {"from": "p", "to": "c", "kind": "stop", "stopped": ["g", "c"]}},
            {"event": "overseer.notice", "data": {"from": "p", "to": "d", "kind": "stop", "stopped": ["d"]}}]
    assert rebrief_notices(rows) == ["- p handed c its brief brief/3.",
                                     "- p stopped c and the units under it (g).", "- p stopped d."]


def test_the_resumes_of_one_seat_are_found_whoever_waits_on_them():
    from auto_research.run_control import RunControl

    async def go():
        control = RunControl()
        waited = asyncio.create_task(asyncio.Event().wait())
        background = asyncio.create_task(asyncio.Event().wait())
        other = asyncio.create_task(asyncio.Event().wait())
        control.register_resumed("sender", "seat", waited)
        control.register_background(background, seat="seat")
        control.register_background(other)
        found = control.resumes_of("seat")
        for task in (waited, background, other):
            task.cancel()
        await asyncio.wait({waited, background, other})
        await asyncio.sleep(0)
        return found, [waited, background], control.resumes_of("seat")

    found, expected, after = _run(go())
    assert found == expected and after == []


def test_the_run_ending_refuses_a_stop_and_records_why():
    from auto_research.units.spawn import Child, Spawner

    rows: list = []

    class Monitor:
        async def record(self, team, event, *, level, actor, summary, data):
            rows.append({"event": event, "actor": actor, "data": data})

        def record_now(self, team, event, *, level, actor, summary, data):
            rows.append({"event": event, "actor": actor, "data": data})

    spawner = Spawner(_registry(), context=SimpleNamespace(run_id=None, run_control=None, monitor=Monitor(),
                                                           router=None))
    spawner.children["kid"] = Child(instance="kid", parent="lead", definition="reviewer", source="kid", status="idle")
    spawner.closed = True
    outcome = _run(spawner.stop("lead", "kid", call="c9"))
    assert outcome.is_error and outcome.text.startswith("stop was refused: stopping: the run is ending")
    assert [(r["event"], r["data"]["rule"]) for r in rows] == [("stop.refused", "stopping")]
    assert not spawner.stopped


# ── quick: production's run (the oracle's open_run) ───────────────────────────────────────────


def test_an_idle_child_stops_at_once_and_is_refused_every_later_brief_grant_and_job(tmp_path):
    from tests.invariants.drivers import open_run

    seen: dict[str, str] = {}

    async def go():
        async with open_run(tmp_path, workers=1) as run:
            spawner = run.spawner

            async def stop(sent):
                seen["stop"] = (await spawner.stop("reviewer", LIBRARIAN, call="s1")).text
                return ("rebrief", {"child": LIBRARIAN, "brief": "Find the band-ratio papers."})

            def keep(name, item):
                def call(sent):
                    seen[name] = _last_result(sent)
                    return item
                return call

            script = [stop,
                      keep("rebrief", ("regrant", {"child": LIBRARIAN, "grant": {}})),
                      keep("regrant", ("ask", {"to": LIBRARIAN, "brief": JOB})),
                      keep("ask", ("list_peers", {})),
                      keep("list_peers", _filed()[0]), _filed()[1]]
            turn = await run.turn("reviewer", script)
            return turn, _rows(run), spawner

    turn, rows, spawner = _run(go())
    assert turn.filed, turn.error
    assert seen["stop"].startswith(f"Stopped {LIBRARIAN} and its subtree ({LIBRARIAN}), leaf to root:"), seen["stop"]
    assert "Its filed reports stay citable." in seen["stop"]
    assert "This stop counts toward your restart limit: 1 of your last 100 child turns" in seen["stop"]
    assert not [r for r in rows if r["event"] == "stop.warned"], "an idle subtree needs no confirm"
    (stop,) = [r for r in rows if r["event"] == "unit.stop"]
    assert stop["actor"] == LIBRARIAN and stop["data"] == {"instance": LIBRARIAN, "by": "reviewer",
                                                           "child": LIBRARIAN, "call": "s1", "key": None, "open": []}
    ends = [r for r in rows if r["event"] == "unit.end" and r["actor"] == LIBRARIAN]
    assert ends[0]["data"]["reason"] == "stopped by reviewer" and ends[0]["sequence"] > stop["sequence"]
    (end,) = [r["data"] for r in rows if r["event"] == "stop.end"]
    steps = {what: (done, detail) for what, done, detail in end["steps"]}
    assert steps["turns ended"][0] and steps["ended on the ledger"][0] and steps["inboxes cleared"][0]
    # A starting seat's processes are the run's, closed for it alone (row S3, ``UnitProcesses.close``).
    assert steps["processes closed"] == (True, LIBRARIAN)
    for tool in ("rebrief", "regrant"):
        assert seen[tool].startswith(f"{tool} was refused: stopped: {LIBRARIAN} was stopped by reviewer"), seen[tool]
    assert seen["ask"].startswith(f"ask was not sent: {LIBRARIAN} was stopped by reviewer"), seen["ask"]
    assert seen["ask"].endswith("; ask another unit, or answer from what you have."), seen["ask"]
    (line,) = [ln for ln in seen["list_peers"].splitlines() if ln.startswith(f"- {LIBRARIAN} — librarian_io, receipts")]
    assert line.endswith("; brief 0 of 100; stopped by reviewer; what it reported to you stays citable."), line
    assert spawner.stopped_by(LIBRARIAN) == "reviewer" and spawner.children[LIBRARIAN].status == "stopped"


def test_a_warning_holds_for_the_turn_it_was_read_in():
    """The confirm rule: a ``confirm`` stops only after a warning for that child in the caller's current
    turn; every turn start of the caller (``Spawner.turn_started``, which ``Unit._react`` calls) empties
    the warnings it was given, a message resume's too."""
    from auto_research.units.spawn import Child, Spawner

    rows: list = []

    class Monitor:
        async def record(self, team, event, *, level, actor, summary, data):
            rows.append({"event": event, "actor": actor, "data": data})

        def record_now(self, team, event, *, level, actor, summary, data):
            rows.append({"event": event, "actor": actor, "data": data})

    async def go():
        spawner = Spawner(_registry(), context=SimpleNamespace(run_id=None, run_control=None, monitor=Monitor(),
                                                               router=None))
        task = asyncio.create_task(asyncio.Event().wait())
        spawner.children["kid"] = Child(instance="kid", parent="lead", definition="reviewer", source="kid",
                                        status="working", key="brief/1", briefs=1, task=task)
        first = await spawner.stop("lead", "kid", call="c1", confirm=True)
        spawner.turn_started("lead", "resume")
        second = await spawner.stop("lead", "kid", call="c2", confirm=True)
        held = task.done()
        third = await spawner.stop("lead", "kid", call="c3", confirm=True)
        # The lead's own parent stops the lead's subtree next: a unit an earlier stop ended keeps that stop.
        spawner.children["lead"] = Child(instance="lead", parent="root", definition="reviewer", source="lead",
                                         status="idle")
        rows.append({"event": "mark"})
        await spawner.stop("root", "lead", call="c4")
        return first, second, held, third, task.cancelled(), spawner

    first, second, held, third, cancelled, spawner = _run(go())
    for warned in (first, second):
        assert not warned.is_error and warned.text.startswith("kid's subtree holds open work:\n- kid: working on "
                                                              "your brief brief/1"), warned.text
        assert warned.text.endswith('To stop it, call stop(child="kid", confirm=true).')
    assert not held, "a warning cancels nothing"
    assert third.text.startswith("Stopped kid and its subtree (grandkid, kid), leaf to root:") and cancelled
    assert [r["event"] for r in rows].count("stop.warned") == 2
    earlier = rows[:rows.index({"event": "mark"})]
    assert [r["actor"] for r in earlier if r["event"] == "unit.stop"] == ["grandkid", "kid"]
    assert {"grandkid", "kid", "kid/c3"} <= set(spawner.stopped), "the coding group is marked with its holder"
    later = rows[rows.index({"event": "mark"}):]
    assert [r["actor"] for r in later if r["event"] == "unit.stop"] == ["helper", "lead"]
    assert spawner.stopped_by("grandkid") == spawner.stopped_by("kid") == "lead"
    assert spawner.stopped_by("helper") == "root"


def test_a_stalled_child_is_stopped_on_a_confirm_after_its_warning_and_counts_toward_the_restart_limit(tmp_path):
    from tests.invariants.drivers import open_run

    seen: dict[str, object] = {}

    async def go():
        async with open_run(tmp_path, workers=1,
                            config={"restart_intensity": {"failures": 2, "window": 5}}) as run:
            spawner = run.spawner
            run.models["lead"].load([_hang])

            async def warn_then_stop(sent):
                await _until(lambda: len(run.models["lead"].sent) == 1, what="the lead's model call")
                lead = spawner.children[LEAD]
                seen["warned"] = await spawner.stop("reviewer", LEAD, call="s1", confirm=True)
                seen["after_warning"] = (lead.status, lead.task.done(), dict(spawner.stopped))
                seen["stopped"] = await spawner.stop("reviewer", LEAD, call="s2", confirm=True)
                seen["librarian"] = await spawner.stop("reviewer", LIBRARIAN, call="s3")
                seen["turns"] = [(t.label(), t.failed) for t in spawner.child_turns["reviewer"]]
                return ("spawn", {"definition": "analyst", "name": "fresh", "brief": "Count the rows."})

            def refused(sent):
                seen["spawn"] = _last_result(sent)
                return _filed()[0]

            turn = await run.turn("reviewer", [("rebrief", {"child": LEAD, "brief": "Tabulate the ratios."}),
                                               warn_then_stop, refused, _filed()[1]])
            return turn, _rows(run)

    turn, rows = _run(go())
    assert turn.filed, turn.error
    warned = seen["warned"]
    assert not warned.is_error and warned.text.startswith(
        f"{LEAD}'s subtree holds open work:\n- {LEAD}: working on your brief brief/1 for "), warned.text
    assert "last step" in warned.text and f'call stop(child="{LEAD}", confirm=true).' in warned.text
    assert seen["after_warning"] == ("working", False, {}), "a warning stops and cancels nothing"
    (line,) = [r for r in rows if r["event"] == "stop.warned"]
    assert line["actor"] == "reviewer" and line["data"]["instance"] == LEAD and line["data"]["call"] == "s1"
    assert line["data"]["open"][0].startswith(f"{LEAD}: working on your brief brief/1")
    stopped = seen["stopped"].text
    assert stopped.startswith(f"Stopped {LEAD} and its subtree ({WORKER0}, {LEAD}), leaf to root:"), stopped
    assert f"Your brief brief/1 to {LEAD} is answered by this stop." in stopped
    assert "1 of your last 5 child turns ended without a report; spawn and rebrief go while fewer than 2 did." in stopped
    assert [(r["actor"], r["data"]["key"]) for r in rows if r["event"] == "unit.stop"] == [
        (WORKER0, None), (LEAD, "brief/1"), (LIBRARIAN, None)]
    assert seen["turns"] == [(f"{LEAD} brief/1", True), (f"{LIBRARIAN} stop", True)]
    assert seen["spawn"].startswith("spawn was refused: restart_intensity: 2 of your last 5 child turns ended "
                                    f"without a report ({LEAD} brief/1, {LIBRARIAN} stop)"), seen["spawn"]
    # The lead's brief turn was cancelled: nothing of it reached the reviewer, nothing ran after its stop.
    assert not [r for r in rows if r["event"] == "spawn.report" and r["data"]["instance"] == LEAD]
    assert _after_stop(rows, {LEAD, WORKER0, LIBRARIAN}) == []
    ends = [r["actor"] for r in rows if r["event"] == "unit.end" and r["data"]["reason"] == "stopped by reviewer"]
    assert ends == [WORKER0, LEAD, LIBRARIAN]


def test_refusals_name_the_rule_and_a_stop_is_never_refused_for_the_restart_limit(tmp_path):
    from tests.invariants.drivers import open_run

    seen: dict[str, object] = {}

    async def go():
        async with open_run(tmp_path, workers=1,
                            config={"restart_intensity": {"failures": 1, "window": 5}}) as run:
            spawner = run.spawner

            async def stops(sent):
                seen["not_child"] = await spawner.stop("reviewer", WORKER0, call="s1")
                seen["first"] = await spawner.stop("reviewer", LIBRARIAN, call="s2")
                seen["again"] = await spawner.stop("reviewer", LIBRARIAN, call="s3")
                # At the restart limit now (one failed turn of one), a stop still goes.
                seen["at_limit"] = await spawner.stop("reviewer", LEAD, call="s4")
                seen["by_stopped"] = await spawner.stop(LEAD, WORKER0, call="s5")
                return _filed()[0]

            await run.turn("reviewer", [stops, _filed()[1]])
            return _rows(run)

    rows = _run(go())
    assert seen["not_child"].is_error and seen["not_child"].text == (
        f"stop was refused: child: {WORKER0} is not a child unit of reviewer; a unit stops only its own children")
    assert not seen["first"].is_error
    assert seen["again"].is_error and seen["again"].text.startswith(
        f"stop was refused: stopped: {LIBRARIAN} was stopped by reviewer "), seen["again"].text
    assert not seen["at_limit"].is_error and seen["at_limit"].text.startswith(f"Stopped {LEAD}")
    assert seen["by_stopped"].text.startswith("stop was refused: stopped: you were stopped by reviewer ")
    assert [(r["data"]["instance"], r["data"]["rule"]) for r in rows if r["event"] == "stop.refused"] == [
        (WORKER0, "child"), (LIBRARIAN, "stopped"), (WORKER0, "stopped")]


def test_a_subtree_at_work_is_cancelled_leaf_to_root_and_its_outside_asker_answered_once(tmp_path):
    """The coordinator under the reviewer at work: one worker in its brief turn, the other in a turn a
    message resumed, a job the coordinator asked the librarian (outside) in its answer turn, a job the
    reviewer (outside) asked the coordinator waiting for its turn. The reviewer's confirmed stop cancels
    all of it; the reviewer reads its job's answer once; the librarian lives on."""
    from tests.invariants.drivers import open_run

    seen: dict[str, object] = {}

    async def go():
        async with open_run(tmp_path, workers=2) as run:
            spawner, control = run.spawner, run.control
            lead, librarian = run.models["lead"], run.models["librarian"]
            worker0, worker1 = run.models["worker"], run.peer_models[0]

            async def then_worker0(sent):
                await _until(lambda: spawner.children[WORKER1].status == "filed", what="worker 1's report")
                return ("rebrief", {"child": WORKER0, "brief": "Sum the counts of each band."})

            async def then_message(sent):
                await _until(lambda: len(worker0.sent) == 1 and len(librarian.sent) == 1,
                             what="worker 0's brief turn and the librarian's answer turn")
                return ("message", {"to": WORKER1, "text": "Which row holds the most counts?"})

            async def then_hang(sent):
                await _until(lambda: len(worker1.sent) == 3, what="worker 1's resumed turn")
                await _hang(sent)

            lead.load([("rebrief", {"child": WORKER1, "brief": "Count the rows of the product."}),
                       then_worker0, ("ask", {"to": LIBRARIAN, "brief": JOB}), then_message, then_hang])
            worker1.load([*_filed("worker"), _hang])
            worker0.load([_hang])
            librarian.load([_hang])

            async def ask_lead(sent):
                await _until(lambda: len(lead.sent) == 5, what="the coordinator at work")
                return ("ask", {"to": LEAD, "brief": JOB})

            async def stop(sent):
                asked = next(j for j in spawner.jobs.values() if j.requester == "reviewer")
                outward = next(j for j in spawner.jobs.values() if j.requester == LEAD)
                resumes = control.resumes_of(WORKER1)
                seen["before"] = (asked.status, outward.status, len(resumes))
                seen["warned"] = await spawner.stop("reviewer", LEAD, call="s1")
                seen["stopped"] = await spawner.stop("reviewer", LEAD, call="s2", confirm=True)
                seen["after"] = (asked.status, outward.status, outward.task.cancelled(),
                                 all(t.cancelled() for t in resumes), control.resumes_of(WORKER1),
                                 spawner.children[LIBRARIAN].status, spawner.stopped_by(LIBRARIAN))
                seen["job_ids"] = (asked.id, outward.id)
                return _filed()[0]

            turn = await run.turn("reviewer", [("rebrief", {"child": LEAD, "brief": "Tabulate the ratios."}),
                                               ask_lead, stop, _filed()[1]])
            return turn, _rows(run)

    turn, rows = _run(go())
    assert turn.filed, turn.error
    assert seen["before"] == ("open", "open", 1)
    warned = seen["warned"].text
    for expected in (f"- {WORKER0}: working on {LEAD}'s brief brief/1", f"- {WORKER1}: in a turn a message resumed",
                     f"- {LEAD}: working on your brief brief/1", f"- {LEAD}: answering reviewer's job",
                     f"- {LEAD}: waits on its job {LEAD}/"):
        assert expected in warned, (expected, warned)
    asked, outward = seen["job_ids"]
    assert seen["after"] == ("stopped", "stopped", True, True, [], "idle", None), seen["after"]
    subtree = {LEAD, WORKER0, WORKER1}
    stops = [r for r in rows if r["event"] == "unit.stop"]
    assert [r["actor"] for r in stops][-1] == LEAD and {r["actor"] for r in stops} == subtree
    ends = [r for r in rows if r["event"] == "unit.end" and r["actor"] in subtree]
    assert [r["actor"] for r in ends][-1] == LEAD and len(ends) == 3
    assert all(r["data"]["reason"] == "stopped by reviewer" for r in ends)
    assert min(r["sequence"] for r in ends) > max(r["sequence"] for r in stops), "every stop line comes first"
    assert _after_stop(rows, subtree) == []
    # The job the reviewer asked: answered once, failed, naming the stop; the job the lead asked: closed.
    answers = [r["data"] for r in rows if r["event"] == "job.answer"]
    assert answers == [{"job": asked, "to": "reviewer", "msg_id": f"answer/{asked}", "filed": False, "handles": [],
                        "answers": answers[0]["answers"], "stopped": "reviewer"}]
    puts = [r["data"] for r in rows if r["event"] == "inbox.put" and r["data"].get("msg_id") == f"answer/{asked}"]
    assert len(puts) == 1 and puts[0]["text"].startswith(f"{LEAD} was stopped by you before it answered job")
    assert [r["data"] for r in rows if r["event"] == "job.stopped"] == [{"job": outward, "by": "reviewer"}]
    # The jobs are settled before any unit's end, so a cancel of the stop call leaves none of them open.
    settled = [r["sequence"] for r in rows if r["event"] in ("job.answer", "job.stopped")]
    assert max(settled) < min(r["sequence"] for r in ends)
    assert not [r for r in rows if r["event"] == "unit.stop" and r["actor"] == LIBRARIAN]
    (end,) = [r["data"] for r in rows if r["event"] == "stop.end"]
    steps = {what: done for what, done, _detail in end["steps"]}
    assert steps["turns ended"] and steps["jobs closed"]


@pytest.mark.parametrize("leg", ["auto_research", "scripted"])
def test_a_child_whose_turn_end_was_accepted_before_its_stop_keeps_its_report(tmp_path, leg):
    """SS6 Q1 (main's ruling): the worker's ``turn_end`` is accepted in the batch its parent's confirmed stop
    lands in (the coordinator warned while the worker worked, then stops it the moment the worker's
    ``turn_end`` is accepted). The filed report stands: delivered to the coordinator once
    (``spawn.report`` filed, one ``inbox.put``), the report locked by its acceptance, and the worker stopped
    after it (its ``unit.stop`` after the delivery, the stop answering no brief).

    Each leg pins where the stop lands, read when it is called: on our own loop nothing yields between the
    acceptance and the delivery, so the worker has filed and its report is delivered by then (the moment is
    unreachable there, and this pins that); on an SDK session the driver awaits the runtime's interrupt
    after the acceptance, so the worker is still working, its report undelivered: the case itself."""
    from tests.invariants.drivers import open_run

    seen: dict[str, object] = {}

    async def go():
        async with open_run(tmp_path, leg=leg) as run:
            spawner = run.spawner
            lead, worker = run.models["lead"], run.models["worker"]
            warned = asyncio.Event()

            async def report_after_warning(sent):
                await warned.wait()
                return _filed("worker")[0]

            async def warn(sent):
                await _until(lambda: len(worker.sent) == 1, what="the worker's turn")
                seen["warned"] = (await spawner.stop(LEAD, WORKER0, call="s1")).text
                warned.set()
                loop = asyncio.get_running_loop()
                end = loop.time() + 60
                while not any(r["event"].endswith("turn.accepted") and r["actor"] == WORKER0
                              for r in run._ledger_events()):
                    if loop.time() > end:
                        raise AssertionError("the worker's turn_end was never accepted")
                    await asyncio.sleep(0)  # the next step of the loop: the stop lands as early as it can
                seen["at_stop"] = (spawner.children[WORKER0].status, any(
                    r["event"] == "spawn.report" and r["data"].get("instance") == WORKER0 for r in run._ledger_events()))
                seen["stopped"] = (await spawner.stop(LEAD, WORKER0, call="s2", confirm=True)).text
                return _filed("worker")[0]

            lead.load([("rebrief", {"child": WORKER0, "brief": "Count the rows of the product."}), warn,
                       _filed("worker")[1]])
            worker.load([report_after_warning, _filed("worker")[1]])
            turn = await run.turn("reviewer", [("rebrief", {"child": LEAD, "brief": "Tabulate the ratios."}),
                                               ("wait_for_reply", {"timeout_s": 60}), *_filed()])
            return turn, _rows(run)

    turn, rows = _run(go())
    assert seen["at_stop"] == (("filed", True) if leg == "auto_research" else ("working", False)), seen["at_stop"]
    assert seen["warned"].startswith(f"{WORKER0}'s subtree holds open work"), seen["warned"]
    reports = [r for r in rows if r["event"] == "spawn.report" and r["data"]["instance"] == WORKER0]
    assert [(r["data"]["key"], r["data"]["filed"]) for r in reports] == [("brief/1", True)], reports
    puts = [r for r in rows if r["event"] == "inbox.put" and r["data"].get("msg_id") == f"report/{WORKER0}/brief/1"]
    assert len(puts) == 1, puts
    (stop,) = [r for r in rows if r["event"] == "unit.stop" and r["actor"] == WORKER0]
    assert stop["sequence"] > reports[0]["sequence"], "the worker was stopped before its filed report reached its parent"
    assert "is answered by this stop" not in str(seen["stopped"]), seen["stopped"]
    # One turn counted under ``stop`` (the filed brief's report stays a filed turn), on the ledger as in-process.
    from auto_research.units.run import child_turns

    assert not [r for r in rows if r["actor"] == WORKER0 and r["event"].endswith("report.saved")
                and r["sequence"] > stop["sequence"]], "the report changed after the stop"
    assert [(t.key, t.failed) for t in child_turns(rows)[LEAD]] == [("brief/1", False), ("stop", True)]


def test_an_accepted_childs_report_outlasts_a_slow_interrupt(tmp_path, monkeypatch):
    """SS6 Q1 with an agent runtime slow to stop: the session driver waits up to
    ``runtime_interrupt_timeout_s`` (here 3 s) for the runtime's interrupt after the worker's ``turn_end``
    was accepted, and this runtime takes 1.5 s, longer than ``child_close_timeout_s`` (here 0.5 s). The
    coordinator's confirmed stop waits past both, so the filed report still reaches it once, before the
    worker is stopped."""
    from tests.doubles import ScriptedRuntime
    from tests.invariants.drivers import open_run

    interrupt = ScriptedRuntime.interrupt

    async def slow_interrupt(self):
        await asyncio.sleep(1.5)
        await interrupt(self)

    monkeypatch.setattr(ScriptedRuntime, "interrupt", slow_interrupt)
    seen: dict[str, object] = {}

    async def go():
        config = {"child_close_timeout_s": 0.5, "runtime_interrupt_timeout_s": 3}
        async with open_run(tmp_path, leg="scripted", config=config) as run:
            spawner = run.spawner
            lead, worker = run.models["lead"], run.models["worker"]
            warned = asyncio.Event()

            async def report_after_warning(sent):
                await warned.wait()
                return _filed("worker")[0]

            async def stop(sent):
                await _until(lambda: len(worker.sent) == 1, what="the worker's turn")
                await spawner.stop(LEAD, WORKER0, call="s1")
                warned.set()
                await _until(lambda: any(r["event"].endswith("turn.accepted") and r["actor"] == WORKER0
                                         for r in run._ledger_events()), what="the worker's acceptance")
                seen["at_stop"] = spawner.children[WORKER0].status
                seen["stopped"] = (await spawner.stop(LEAD, WORKER0, call="s2", confirm=True)).text
                return _filed("worker")[0]

            # Each runtime samples once more while its interrupt is slow: that request is held until it lands.
            lead.load([("rebrief", {"child": WORKER0, "brief": "Count the rows of the product."}), stop,
                       _filed("worker")[1], _hang])
            worker.load([report_after_warning, _filed("worker")[1], _hang])
            turn = await run.turn("reviewer", [("rebrief", {"child": LEAD, "brief": "Tabulate the ratios."}),
                                               ("wait_for_reply", {"timeout_s": 60}), *_filed(), _hang])
            return turn, _rows(run)

    turn, rows = _run(go())
    assert seen["at_stop"] == "working", seen["at_stop"]
    reports = [r for r in rows if r["event"] == "spawn.report" and r["data"]["instance"] == WORKER0]
    assert [(r["data"]["key"], r["data"]["filed"]) for r in reports] == [("brief/1", True)], reports
    (stop,) = [r for r in rows if r["event"] == "unit.stop" and r["actor"] == WORKER0]
    assert stop["sequence"] > reports[0]["sequence"] and stop["data"]["key"] is None, stop
    assert "is answered by this stop" not in str(seen["stopped"]), seen["stopped"]


@pytest.mark.parametrize("leg", ["auto_research", "scripted"])
def test_an_acceptance_of_an_earlier_turn_never_holds_a_stop_back(tmp_path, leg):
    """SS5c 1: the worker filed brief/1 (its turn state still holds that acceptance), then is re-briefed and
    stopped as brief/2 is handed (its model call takes 3 s); the coordinator's confirmed stop does not wait
    for that earlier acceptance: it stops the worker on brief/2 at once, brief/2 answered by the stop, never
    filed."""
    import time

    from tests.invariants.drivers import open_run

    seen: dict[str, object] = {}

    async def go():
        async with open_run(tmp_path, leg=leg) as run:
            spawner = run.spawner
            lead, worker = run.models["lead"], run.models["worker"]

            async def slow_work(sent):
                await asyncio.sleep(3)
                return _filed("worker")[0]

            async def act(sent):
                await _until(lambda: spawner.children[WORKER0].status == "filed", what="brief/1 filed")
                await spawner.rebrief(LEAD, WORKER0, "Sum the counts of each band.", call="rb2")
                await spawner.stop(LEAD, WORKER0, call="s1")  # brief/2 handed, its turn about to open
                started = time.monotonic()
                seen["stopped"] = (await spawner.stop(LEAD, WORKER0, call="s2", confirm=True)).text
                seen["elapsed"] = time.monotonic() - started
                return _filed("worker")[0]

            lead.load([("rebrief", {"child": WORKER0, "brief": "Count the rows of the product."}), act,
                       _filed("worker")[1]])
            worker.load([*_filed("worker"), slow_work, _filed("worker")[1]])
            turn = await run.turn("reviewer", [("rebrief", {"child": LEAD, "brief": "Tabulate the ratios."}),
                                               ("wait_for_reply", {"timeout_s": 60}), *_filed()])
            return turn, _rows(run)

    turn, rows = _run(go())
    assert seen["elapsed"] < 2.5, seen["elapsed"]
    assert "Your brief brief/2 to analyst_worker_0 is answered by this stop." in str(seen["stopped"]), seen["stopped"]
    reports = [(r["data"]["key"], r["data"]["filed"]) for r in rows
               if r["event"] == "spawn.report" and r["data"]["instance"] == WORKER0]
    assert reports == [("brief/1", True)], reports
    (stop,) = [r["data"] for r in rows if r["event"] == "unit.stop" and r["actor"] == WORKER0]
    assert stop["key"] == "brief/2", stop


# ── slow: an overseen run (production's run_research, the overseer's network scripted) ─────────


@pytest.mark.slow
def test_a_spawn_waiting_for_the_overseer_is_never_performed_once_its_caller_is_stopped(tmp_path, monkeypatch):
    """A child's spawn waits for the overseer's review when its parent stops it: the warning names the
    review; the review runs on and its verdict is recorded; the grandchild is never started (the run's
    table never holds it, so nothing is orphaned); the overseer is told of the stop and asked nothing."""
    from auto_research.units.spawn import Spawner
    from tests.test_overseer import APPROVE, _launch, _overseen, _reviewer_files, _verdict
    from tests.test_spawn import _ledger

    held: dict[str, Spawner] = {}
    real_init = Spawner.__init__

    def init(self, run, context):
        real_init(self, run, context)
        held["spawner"] = self

    monkeypatch.setattr(Spawner, "__init__", init)
    reviewer_net, child_net, overseer_net, run_id = _overseen(tmp_path, monkeypatch)
    seen: dict[str, object] = {}

    async def stop(sent):
        spawner = held["spawner"]
        await _until(lambda: spawner._reviewing.get("alpha") == "beta" and len(overseer_net.sent) == 3,
                     what="alpha's spawn of beta in the overseer's review")
        seen["warned"] = await spawner.stop("reviewer", "alpha", call="s1")
        seen["stopped"] = await spawner.stop("reviewer", "alpha", call="s2", confirm=True)
        # The reviewer files once the review ran on to its verdict (the run's end would cancel it).
        await _until(lambda: any(r["event"] == "overseer.review" and r["data"]["from"] == "alpha"
                                 for r in _ledger(tmp_path)), what="the review of alpha's spawn")
        return _reviewer_files()[0](sent)

    async def approve_once_stopped(sent):
        await _until(lambda: "alpha" in held["spawner"].stopped, what="alpha's stop")
        return _verdict(APPROVE)[0]

    reviewer_net.load([
        ("spawn", {"definition": "reviewer", "name": "alpha", "brief": "brief-alpha: review the band ratio study.",
                   "grant": {"spawn": ["reviewer"]}}),
        stop, _reviewer_files()[1]])
    child_net.load([("spawn", {"definition": "reviewer", "name": "beta", "brief": "brief-beta: review one row."})])
    overseer_net.load([*_verdict(APPROVE), approve_once_stopped, _verdict(APPROVE)[1]])

    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))

    assert result.verdict.title and not reviewer_net.errors and not child_net.errors and not overseer_net.errors
    assert not overseer_net.script, "the review ran on to its verdict"
    warned = seen["warned"].text
    assert "- alpha: working on your brief brief/1" in warned and "- alpha: its spawn of beta waits for the " \
                                                                    "overseer's review" in warned, warned
    assert seen["stopped"].text.startswith("Stopped alpha and its subtree (alpha), leaf to root:")
    rows = _ledger(tmp_path)
    (stopped,) = [r for r in rows if r["event"] == "unit.stop"]
    reviews = [r for r in rows if r["event"] == "overseer.review"]
    assert [(r["data"]["from"], r["data"]["verdict"]) for r in reviews] == [("reviewer", "approved"),
                                                                            ("alpha", "approved")]
    assert reviews[1]["sequence"] > stopped["sequence"], "the review ran on past the stop"
    assert not [r for r in rows if r["actor"] == "beta" or (r["data"] or {}).get("instance") == "beta"]
    assert "beta" not in held["spawner"].run.instances
    assert _after_stop(rows, {"alpha"}) == []
    # The overseer is told of the stop, never asked: one request per spawn, none for the stop.
    assert [r["data"]["from"] for r in rows if r["event"] == "overseer.request"] == ["reviewer", "alpha"]
    (notice,) = [r for r in rows if r["event"] == "overseer.notice"]
    assert notice["actor"] == "overseer" and notice["data"] == {"from": "reviewer", "to": "alpha", "kind": "stop",
                                                               "stopped": ["alpha"]}
    (end,) = [r["data"] for r in rows if r["event"] == "stop.end"]
    assert ["overseer told", True, ""] in end["steps"]

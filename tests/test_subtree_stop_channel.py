"""The ``stop`` tool and the channel's side of a parent's stop of its subtree (row S2 of the subtree-stop
plan; user rulings 2026-12-02/03; ``agents.react.stop_tool_def``, ``guard.channel``, ``hitl.router``).

Quick, through production's entry points on a run wired as production wires it (the oracle's
``open_run``: ``wire_seats``, the run's spawn registry, real model handles over scripted provider networks;
the reviewer at the root, the coordinator ``analyst_lead`` and the librarian under it, a working analyst
under the coordinator). Every stop is the model's own ``stop`` call through the channel.

1. an idle child: ``stop`` is declared beside ``rebrief``; the call stops it at once; afterwards a peer's
   ``message`` to it is refused naming who stopped it (the units it may reach listed without it), the
   stopping parent's names "you", and ``list_peers`` reads it stopped;
2. a child at work: the children table shows the time on its brief and since its last step; a ``stop``
   lists its work and stops nothing, a ``confirm`` given then stops it;
3. a sender waiting on a turn a message resumed is told, once, when the stop cancels that turn; and a
   stopped unit holding a kept turn again is resumed by nothing (``SeatRouter.wake``, ``restart``);
4. a ``stop`` the run stopped during is answered from the ledger at each point it can be cut
   (``guard.server.open_calls``, ``interrupted_outcome``): nothing recorded, a warning, the subtree's stop
   lines without the call's end, the call's end.
"""

from __future__ import annotations

import asyncio

from tests.invariants.drivers import CLAIM, report_content

LEAD, WORKER0, LIBRARIAN = "analyst_lead", "analyst_worker_0", "librarian_io"
STOPPED_NOTICE = f"{LIBRARIAN}'s resumed turn ended: reviewer stopped it."


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=240))


async def _until(predicate, *, what: str, timeout: float = 60.0) -> None:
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
    """The last tool result the model was sent (a text injected after it, such as a child's report, may
    follow it)."""
    return str(_last(sent).content)


def _last(sent):
    return next(m for m in reversed(sent.messages) if getattr(m, "results", None)).results[-1]


def _filed(role: str) -> list:
    return [("write_report", {"content": report_content(role, claim=CLAIM)}), ("turn_end", {"summary": "filed"})]


def _keep(seen: dict, name: str, item):
    def call(sent):
        seen[name] = _last_result(sent)
        return item
    return call


def test_an_idle_child_is_stopped_by_the_tool_and_the_channel_reaches_it_no_more(tmp_path):
    from tests.invariants.drivers import open_run

    seen: dict[str, object] = {}

    async def go():
        async with open_run(tmp_path, workers=1) as run:
            spawner, router = run.spawner, run.router
            lead = run.models["lead"]
            lead.load([("message", {"to": LIBRARIAN, "text": "Which paper gives the band ratio?"}),
                       _keep(seen, "lead_message", ("list_peers", {})),
                       _keep(seen, "lead_peers", _filed("lead")[0]), _filed("lead")[1]])

            async def stopped(sent):
                seen["stop"] = _last_result(sent)
                # A call of the stopped unit still in flight (an SDK runtime's door) sends nothing.
                seen["from_stopped"] = await router.send(LIBRARIAN, LEAD, "Here is the paper.")
                seen["tools"] = list(sent.tools)
                seen["state"] = router.state(LIBRARIAN)
                return ("message", {"to": LIBRARIAN, "text": "Are you there?"})

            async def lead_filed(sent):
                await _until(lambda: spawner.children[LEAD].status == "filed", what="the coordinator's report")
                return ("list_peers", {})

            script = [("stop", {"child": LIBRARIAN}), stopped,
                      _keep(seen, "own_message", ("rebrief", {"child": LEAD, "brief": "Tabulate the band ratios."})),
                      lead_filed, _keep(seen, "peers", _filed("reviewer")[0]), _filed("reviewer")[1]]
            turn = await run.turn("reviewer", script)
            return turn, run._ledger_events()

    turn, rows = _run(go())
    assert turn.filed, turn.error
    assert "stop" in seen["tools"] and seen["tools"].index("stop") == seen["tools"].index("rebrief") + 1
    assert seen["stop"].startswith(f"Stopped {LIBRARIAN} and its subtree ({LIBRARIAN}), leaf to root:"), seen["stop"]
    assert [r["data"]["call"] for r in rows if r["event"] == "unit.stop"] and \
        [r["actor"] for r in rows if r["event"] == "unit.stop"] == [LIBRARIAN]
    assert seen["state"] == "stopped by reviewer"
    assert seen["from_stopped"] == ("message was not sent: you were stopped by reviewer.", True)
    # The stopping parent's own text, and a peer's.
    assert seen["own_message"].startswith(f"message was not sent: {LIBRARIAN} was stopped by you. Seats you can "
                                          "reach: "), seen["own_message"]
    reach = seen["lead_message"].split("Seats you can reach: ", 1)
    assert reach[0] == f"message was not sent: {LIBRARIAN} was stopped by reviewer. ", seen["lead_message"]
    assert LIBRARIAN not in reach[1] and "reviewer" in reach[1], reach[1]
    assert not [r for r in rows if r["event"] == "channel.message" and r["data"]["to"] == LIBRARIAN]
    (line,) = [ln for ln in str(seen["lead_peers"]).splitlines() if ln.startswith(f"- {LIBRARIAN} — ")]
    assert line.endswith("; stopped by reviewer."), line
    (child,) = [ln for ln in str(seen["peers"]).splitlines() if ln.startswith(f"- {LIBRARIAN} — librarian_io,")]
    assert child.endswith("; stopped by reviewer; what it reported to you stays citable."), child


def test_a_working_childs_time_shows_in_the_table_and_its_stop_waits_for_a_confirm(tmp_path):
    from tests.invariants.drivers import open_run

    seen: dict[str, object] = {}

    async def go():
        async with open_run(tmp_path, workers=1) as run:
            spawner = run.spawner
            run.models["librarian"].load([_hang])

            async def at_work(sent):
                await _until(lambda: len(run.models["librarian"].sent) == 1, what="the librarian's model call")
                return ("list_peers", {})

            def warned(sent):
                seen["warning"] = _last(sent)
                seen["after_warning"] = (spawner.children[LIBRARIAN].status, dict(spawner.stopped))
                return ("stop", {"child": LIBRARIAN, "confirm": True})

            script = [("rebrief", {"child": LIBRARIAN, "brief": "Find the band-ratio papers."}), at_work,
                      _keep(seen, "table", ("stop", {"child": LIBRARIAN})), warned,
                      _keep(seen, "stopped", _filed("reviewer")[0]), _filed("reviewer")[1]]
            turn = await run.turn("reviewer", script)
            return turn, run._ledger_events()

    turn, rows = _run(go())
    assert turn.filed, turn.error
    (line,) = [ln for ln in str(seen["table"]).splitlines() if ln.startswith(f"- {LIBRARIAN} — librarian_io,")]
    assert "; brief 1 of " in line and "; working on your brief for " in line and ", last step " in line, line
    assert line.endswith(" ago."), line
    warning = seen["warning"]
    assert not warning.is_error and str(warning.content).startswith(
        f"{LIBRARIAN}'s subtree holds open work:\n- {LIBRARIAN}: working on your brief brief/1"), warning.content
    assert seen["after_warning"] == ("working", {}), "a warning stops nothing"
    assert seen["stopped"].startswith(f"Stopped {LIBRARIAN} and its subtree ({LIBRARIAN}), leaf to root:")
    assert f"Your brief brief/1 to {LIBRARIAN} is answered by this stop." in seen["stopped"]
    events = [r["event"] for r in rows]
    assert events.index("stop.warned") < events.index("unit.stop") < events.index("stop.end")


def test_a_sender_waiting_on_a_resumed_turn_hears_that_the_stop_ended_it(tmp_path):
    """The coordinator texts the librarian, which filed: its kept turn resumes and the coordinator waits
    for it. The reviewer stops the librarian: the resumed turn is cancelled and the coordinator, outside the
    subtree, reads once how it ended."""
    from tests.invariants.drivers import open_run

    seen: dict[str, object] = {}

    async def go():
        async with open_run(tmp_path, workers=1) as run:
            spawner = run.spawner
            librarian, lead = run.models["librarian"], run.models["lead"]
            librarian.load([*run.file_script("librarian"), _hang])

            def waited(sent):
                seen["wait"] = _last_result(sent)
                seen["lead_read"] = "\n".join(str(getattr(m, "content", "")) for m in sent.messages)
                return _filed("lead")[0]

            lead.load([("message", {"to": LIBRARIAN, "text": "Which paper gives the band ratio?"}),
                       ("wait_for_reply", {}), waited, _filed("lead")[1]])

            async def librarian_filed(sent):
                await _until(lambda: spawner.children[LIBRARIAN].status == "filed", what="the librarian's report")
                seen["kept"] = run.units[LIBRARIAN]._kept_turn
                return ("rebrief", {"child": LEAD, "brief": "Ask the librarian which paper gives the ratio."})

            async def resumed(sent):
                filed = len(run.file_script("librarian"))
                await _until(lambda: len(librarian.sent) == filed + 1, what="the librarian's resumed turn")
                return ("stop", {"child": LIBRARIAN})

            async def lead_filed(sent):
                seen["stopped"] = _last_result(sent)
                # The stop dropped its kept turn; with one held again (the window S1's review names), a text
                # put back for it while its filing batch ran, or a resumed run's start, still resumes nothing.
                unit, router, control = run.units[LIBRARIAN], run.router, run.control
                unit._kept_turn = seen["kept"]
                control.add_steer(LIBRARIAN, "One more question.", sender=LEAD, kind="message")
                router.wake(LIBRARIAN, [(LEAD, "message")])
                router.restart(LIBRARIAN)
                seen["woken"] = (control.resumes_of(LIBRARIAN), LIBRARIAN in router._resuming)
                unit._kept_turn = None
                await _until(lambda: spawner.children[LEAD].status == "filed", what="the coordinator's report")
                return _filed("reviewer")[0]

            script = [("rebrief", {"child": LIBRARIAN, "brief": "Find the band-ratio papers."}), librarian_filed,
                      resumed, _keep(seen, "warned", ("stop", {"child": LIBRARIAN, "confirm": True})),
                      lead_filed, _filed("reviewer")[1]]
            turn = await run.turn("reviewer", script)
            return turn, run._ledger_events()

    turn, rows = _run(go())
    assert turn.filed, turn.error
    assert f"- {LIBRARIAN}: in a turn a message resumed" in str(seen["warned"]), seen["warned"]
    assert seen["stopped"].startswith(f"Stopped {LIBRARIAN}"), seen["stopped"]
    notices = [r["data"] for r in rows if r["event"] == "inbox.put" and r["data"].get("to") == LEAD
               and r["data"].get("from") == LIBRARIAN and r["data"].get("kind") == "notice"]
    assert [n["text"] for n in notices] == [STOPPED_NOTICE], notices
    assert seen["wait"].endswith("A message for you has arrived; it is delivered right after this result."), \
        seen["wait"]
    assert STOPPED_NOTICE in seen["lead_read"], "the coordinator reads how the turn it waited on ended"
    assert not [r for r in rows if r["event"] in ("channel.resume.end", "channel.resume.error")
                and r["actor"] == LIBRARIAN]
    assert seen["kept"] is not None and seen["woken"] == ([], False), "a stopped unit is resumed by nothing"
    assert len([r for r in rows if r["event"] == "channel.resume" and r["actor"] == LIBRARIAN]) == 1


def test_an_interrupted_stop_is_answered_with_what_its_call_recorded(tmp_path):
    """A stop's call cut by the run's stop at each point of its record: the ledger read back as the
    resume reads it (``open_calls``), the call answered by its tool's own answer."""
    from auto_research.guard.server import interrupted_outcome, open_calls
    from tests.invariants.drivers import open_run

    async def go():
        async with open_run(tmp_path, workers=1) as run:
            run.models["librarian"].load([_hang])

            async def at_work(sent):
                await _until(lambda: len(run.models["librarian"].sent) == 1, what="the librarian's model call")
                return ("stop", {"child": LIBRARIAN})

            script = [("rebrief", {"child": LIBRARIAN, "brief": "Find the band-ratio papers."}), at_work,
                      ("stop", {"child": LIBRARIAN, "confirm": True}), ("stop", {"child": WORKER0}),
                      *_filed("reviewer")]
            turn = await run.turn("reviewer", script)
            return turn, run._ledger_events()

    turn, rows = _run(go())
    assert turn.filed, turn.error

    def answer_cut_before(event: str, nth: int = 0) -> str:
        """The answer to the reviewer's open ``stop`` call in the ledger cut right before its ``nth``
        ``event`` line (``None``: right after the call's start line)."""
        at = [i for i, r in enumerate(rows) if r["event"] == event][nth]
        cut = rows[:at]
        calls = [c for (actor, _turn), found in open_calls(cut).items() if actor == "reviewer"
                 for c in found if c.tool == "stop"]
        assert len(calls) == 1, calls
        outcome = interrupted_outcome(calls[0], cut)
        assert outcome.is_error
        return outcome.text

    head = "stop was interrupted when the run stopped at "
    # The first stop, killed before its warning: nothing was recorded.
    text = answer_cut_before("stop.warned")
    assert text.startswith(head) and text.endswith(f"; {LIBRARIAN} was not stopped. Call stop again if you "
                                                    "still need it."), text
    # The first stop, killed after its warning: the work it listed, nothing stopped.
    tool_results = [i for i, r in enumerate(rows) if r["event"].endswith(".tool_result") and r["actor"] == "reviewer"]
    warned_at = next(i for i, r in enumerate(rows) if r["event"] == "stop.warned")
    after_warning = rows[:next(i for i in tool_results if i > warned_at)]
    (call,) = [c for (actor, _t), found in open_calls(after_warning).items() if actor == "reviewer"
               for c in found if c.tool == "stop"]
    text = interrupted_outcome(call, after_warning).text
    assert f"; nothing was stopped: {LIBRARIAN}'s subtree held open work:\n- {LIBRARIAN}: working on your brief " \
           "brief/1" in text, text
    assert text.endswith(f'then stop(child="{LIBRARIAN}", confirm=true).'), text
    # The confirmed stop, killed after its stop lines, before its end: stopped, its cleanup the restart's.
    text = answer_cut_before("stop.end")
    assert text.startswith(head) and text.endswith(
        f"; {LIBRARIAN} and its subtree ({LIBRARIAN}) were stopped, and its cleanup finished at the restart. "
        "What they reported to you stays citable; list_peers shows your children now."), text
    # Killed after its end, before its result line.
    end_at = next(i for i, r in enumerate(rows) if r["event"] == "stop.end")
    after_end = rows[:next(i for i in tool_results if i > end_at)]
    (call,) = [c for (actor, _t), found in open_calls(after_end).items() if actor == "reviewer"
               for c in found if c.tool == "stop"]
    # Every step of its end done (a starting seat's processes closed for it alone, row S3).
    assert interrupted_outcome(call, after_end).text.endswith(
        "were stopped, and its cleanup finished before the run stopped. What they reported to you stays "
        "citable; list_peers shows your children now.")
    # Its end written at the restart (``Spawner.complete_stops``, ``resumed``, row S5): finished there.
    resumed_end = [{**r, "data": {**r["data"], "resumed": True}} if r["event"] == "stop.end" else r for r in after_end]
    assert interrupted_outcome(call, resumed_end).text.endswith(
        "were stopped, and its cleanup finished at the restart. What they reported to you stays citable; "
        "list_peers shows your children now.")
    # A refused stop (the worker is the coordinator's child), killed after its refusal.
    refused_at = next(i for i, r in enumerate(rows) if r["event"] == "stop.refused")
    after_refusal = rows[:next(i for i in tool_results if i > refused_at)]
    (call,) = [c for (actor, _t), found in open_calls(after_refusal).items() if actor == "reviewer"
               for c in found if c.tool == "stop"]
    text = interrupted_outcome(call, after_refusal).text
    assert text.startswith(head) and text.endswith(
        f"; it was refused: child: {WORKER0} is not a child unit of reviewer; a unit stops only its own children"), text

"""The quick channel as a guard (``auto_research.guard.channel``, Phase 3 step 1 B4).

The channel's tools are a tool set composed beside a seat's own, and its rules on the seat's other
tools are a ``wrap_tool`` hook acting by name: ``turn_end`` held while a seat this one resumed is
still in its turn, a resumed turn answering the tools that would re-file and its ``turn_end``, a
``wait_for_reply`` with no working coder being the channel's wait. Driven through the seats as
``run_research`` wires them (``tests/invariants/drivers.py``); only the model's network and the
human are scripted, and a network that must wait is held by an event. Every wait is bounded, so a
regression fails instead of hanging.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import pytest

from auto_research.agents import react
from auto_research.agents.react import (
    CHANNEL_TOOLS,
    LIST_PEERS_TOOL,
    WAIT_FOR_REPLY_TOOL,
    list_peers_tool_def,
    message_tool_def,
    view_receipt_tool_def,
    wait_for_reply_tool_def,
)
from auto_research.agents.report_edit import WRITE_REPORT_TOOL
from auto_research.guard import channel as guard_channel
from auto_research.models.types import ModelResponse, ToolCall
from tests.invariants.drivers import NEW_TOOL, ROLES, open_run, report_content, report_tools
from tests.doubles import ScriptedHuman

#: The bound on every wait in this module, in seconds.
BOUND = 60
CLOSED = "is closed in this turn: your report is filed and final"
TURN_ENDED = "Turn ended. Your filed report stands as filed."


def _garbled(name: str) -> ModelResponse:
    """A call whose arguments did not parse as JSON, as an adapter reports one."""
    return ModelResponse(content="", stop="tool_use", tool_calls=[
        ToolCall(id=f"g-{name}", name=name, arguments={}, arguments_error="Expecting value")])


def _hold(provider, wait) -> None:
    """Hold ``provider``'s network: before call ``n`` answers, ``await wait(n)`` (bounded)."""
    answer, calls = provider.call, [0]

    async def call(*args, **kwargs):
        calls[0] += 1
        await asyncio.wait_for(wait(calls[0]), BOUND)
        return await answer(*args, **kwargs)

    provider.call = call


async def _until(condition) -> None:
    async def poll():
        while not condition():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(poll(), BOUND)


def run_definition_grant(run, role: str):
    """The grant ``role``'s seat holds in these runs: its template's, or for the coordinating lead its seat
    edits' (step 6a row S: the default topology's ``analyst_lead``)."""
    return run._seat(role).definition.grant


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, 4 * BOUND))


# ── the names the guard acts on ──────────────────────────────────────────────────────────────


def test_the_guards_names_are_the_tools_it_acts_on():
    assert guard_channel.CHANNEL_NAMES == CHANNEL_TOOLS
    assert guard_channel.FREE_NAMES == {WAIT_FOR_REPLY_TOOL, LIST_PEERS_TOOL}
    assert guard_channel.TURN_END == react.TURN_END_TOOL
    assert guard_channel.RESUME_CLOSED == {
        react.EDIT_REPORT_TOOL, WRITE_REPORT_TOOL, react.AUTHOR_CHAIN_TOOL,
        react.SUBMIT_TOOL, react.RESPOND_TO_REVIEW_TOOL,
    }


# ── every seat, wired as run_research wires it ───────────────────────────────────────────────


@pytest.mark.parametrize("role", ROLES)
def test_each_seat_declares_the_channel_beside_its_tools_and_a_resume_keeps_the_set(role, tmp_path):
    """The channel's definitions follow the seat's own, exactly as the channel builds them; the
    filed turn's set is kept whole; the resumed turn declares that set, answers the tools that
    would re-file without running them, and its ``turn_end`` without running it."""
    write, _, end = report_tools(role)

    async def go():
        async with open_run(tmp_path) as run:
            first = await run.turn(role, run.file_script(role))
            seat = run._seat(role)
            kept = list(seat._kept_turn["declared"])
            directory = run.router.directory(run.unit(role))
            held = run_definition_grant(run, role)
            # Row 6a M: the run's model choices and each definition's default, rendered from its config;
            # the briefs each child takes, the run's cap (step 6a row S, ``max_briefs``).
            from auto_research.units.spawn import default_model, model_choices

            offered = (model_choices(), {name: default_model(name) for name in held.spawn},
                       run.spawner.run.max_briefs)
            resumed = await run.resume(role, [
                (write, {"content": report_content(role, claim="A second account.")}),
                (end, {"summary": "again"}),
            ])
            return first, kept, directory, resumed, held, offered

    first, kept, directory, resumed, held, (choices, defaults, max_briefs) = _run(go())
    assert first.filed
    names = [d["name"] for d in kept]
    assert first.sent[-1].tools == names, "the kept set is the set the filed turn declared"
    own = [d for d in kept if d["name"] not in {*CHANNEL_TOOLS, react.SPAWN_TOOL, react.REGRANT_TOOL,
                                                react.REBRIEF_TOOL, react.STOP_TOOL, react.ASK_TOOL}]
    expected = [message_tool_def(directory), list_peers_tool_def(), view_receipt_tool_def()]
    if "wait_for_reply" not in {d["name"] for d in own}:
        expected.append(wait_for_reply_tool_def())
    # Step 5: a seat whose grant names definitions to spawn (every shipped one) declares spawn last,
    # offering the child a grant from its own (row K6: the lead's toolkit among its author_tools).
    spawnable = held.spawn
    expected.append(react.spawn_tool_def(spawnable, held.author_tools, models=choices, defaults=defaults))
    # Row K6b: regrant comes with spawn.
    expected.append(react.regrant_tool_def(spawnable, held.author_tools))
    # Row 6a N: rebrief comes with spawn, naming the run's briefs per child.
    expected.append(react.rebrief_tool_def(max_briefs))
    # Subtree stop row S2: stop comes with rebrief.
    expected.append(react.stop_tool_def())
    # Row RC2: every unit of a run may ask another a job; declared last, its peers the units it may ask.
    expected.append(react.ask_tool_def([p for p in directory if p not in ("human", "coder")]))
    assert kept[len(own):] == expected, "the channel's definitions follow the seat's own, unchanged"
    assert all(sent.tools == names for sent in resumed.sent), "a resumed turn declares the kept set"
    seen = [(r.name, r.is_error, r.text) for r in resumed.tool_results]
    assert seen[0][:2] == (write, True) and CLOSED in seen[0][2]
    assert seen[1] == (end, False, TURN_ENDED)
    assert resumed.report == first.report, "the filed report stands"


# ── seats talking to each other ──────────────────────────────────────────────────────────────


def test_turn_end_is_held_while_a_resumed_seat_works_then_accepted(tmp_path):
    """Worker 0 texts worker 1, which filed: worker 1 resumes beside it, its re-filing refused, and
    reads the text. Worker 0's turn_end is held while worker 1 works, and accepted once worker 1's
    resumed turn ended and its answer and the end notice arrived; worker 1's filed report stands."""

    async def go():
        async with open_run(tmp_path, workers=2) as run:
            sender, peer = run.unit("worker"), run.unit("worker", 1)
            await run.peer_result(seat=1)
            stored = run.report_file("worker", 1).read_text(encoding="utf-8")
            release = asyncio.Event()

            async def peer_waits(n):
                await release.wait()

            async def sender_waits(n):
                if n == 4:  # its turn_end after the wait: once the resumed turn has ended
                    await _until(lambda: not run.control.resumed_by(sender))

            peer_model = run.peer_models[0]
            peer_model.load([
                ("write_report", {"content": report_content("worker", claim="A second account.")}),
                ("message", {"to": sender, "text": "The background region is 3 arcmin."}),
                ("turn_end", {"summary": "answered"}),
            ])
            _hold(peer_model, peer_waits)
            _hold(run.models["worker"], sender_waits)

            def wait_step(sent):
                release.set()  # held once: the peer answers now
                return ("wait_for_reply", {"timeout_s": 30})

            turn = await run.turn("worker", [
                ("message", {"to": peer, "text": "Which background region did you use?"}),
                ("turn_end", {"summary": "early"}),
                wait_step,
                *run.file_script("worker"),
            ])
            after = run.report_file("worker", 1).read_text(encoding="utf-8")
            return sender, peer, turn, peer_model.sent, stored, after

    sender, peer, turn, peer_sent, stored, after = _run(go())
    seen = [(r.name, r.is_error) for r in turn.tool_results]
    assert seen == [("message", False), ("turn_end", True), ("wait_for_reply", False),
                    ("write_report", False), ("turn_end", False)]
    assert turn.tool_results[1].text == (
        f"turn_end was not accepted yet: {peer} is still working on your message. Call "
        "wait_for_reply, then turn_end once it has ended.")
    assert turn.filed
    resumed_sent = peer_sent[-3:]
    assert f"[Message from {sender}] Which background region did you use?" in resumed_sent[0].user_text()
    assert CLOSED in resumed_sent[1].results_text(), "the resumed turn's re-filing is refused"
    read = "\n".join(s.user_text() for s in turn.sent[3:])
    assert f"[Message from {peer}] The background region is 3 arcmin." in read
    assert f"[Notice] {peer} ended its resumed turn." in read
    assert after == stored, "the peer's filed report stands"


def test_stop_cancels_a_resumed_seat(tmp_path):
    async def go():
        async with open_run(tmp_path, workers=2) as run:
            sender, peer = run.unit("worker"), run.unit("worker", 1)
            await run.peer_result(seat=1)
            never = asyncio.Event()

            async def hang(n):  # the resumed turn hangs on its model until the stop cancels it
                await never.wait()

            peer_model = run.peer_models[0]
            peer_model.load([("turn_end", {"summary": "never"})])
            _hold(peer_model, hang)
            reply, is_error = await run.router.send(sender, peer, "still there?")
            await _until(lambda: run.control.resumed_by(sender) == [peer])
            # The run's background tasks (each spawned seat's life, step 6a row S) are stopped too.
            background = len([t for t in run.control._background if not t.done()])
            cancelled = await asyncio.wait_for(run.control.cancel_resumed(), BOUND)
            after = (run.control.resumed_by(sender), run.control.is_live(peer))
            peer_model.script.clear()
            return is_error, cancelled - background, after

    is_error, resumed, after = _run(go())
    assert not is_error and resumed == 1
    assert after == ([], False)


def test_list_peers_names_each_address_with_its_role_model_and_state(tmp_path):
    """Free; the directory with what each peer does and whether a text reaches it live, resumes it,
    or waits for its turn, and the human only when one is attending."""

    async def go():
        async with open_run(tmp_path, workers=2, human=ScriptedHuman([], optional=True)) as run:
            await run.peer_result(seat=1)
            turn = await run.turn("worker", [("list_peers", {}), *run.file_script("worker")])
            return run.unit("worker"), run.unit("worker", 1), run.unit("reviewer"), turn

    me, peer, reviewer, turn = _run(go())
    out = turn.results_named("list_peers")[0]
    assert not out.is_error
    from auto_research.units.definitions import definition_of

    # What each peer does: its definition's summary (user ruling 2026-11-30).
    worker_does, reviewer_does = (definition_of(n).summary.rstrip(".") for n in ("analyst", "reviewer"))
    assert f"{peer} — {worker_does} (" in out.text and "a text resumes it" in out.text
    assert f"{reviewer} — {reviewer_does} (" in out.text and "not started" in out.text
    assert "- human" in out.text and f"{me} —" not in out.text, "a seat does not list itself"


# ── a unit's fault, told to its parent ───────────────────────────────────────────────────────


def _lock_blobs(store, mode: int) -> None:
    """Make the receipt store's blob folders unwritable (``0o500``) or writable again: a disk fault
    from outside our code, which fails every write of a new blob."""
    store.blobs.mkdir(parents=True, exist_ok=True)
    for folder in (store.blobs, *[p for p in store.blobs.iterdir() if p.is_dir()]):
        folder.chmod(mode)


@pytest.mark.skipif(os.geteuid() == 0, reason="chmod does not stop root writing: the disk fault cannot be made")
def test_a_resumed_turns_harness_fault_tells_the_parent_its_filed_report_stands(tmp_path):
    """A fault in our own code ends the worker's turn and its lead is told. On a fresh turn the
    notice says the worker filed nothing; on a resumed turn, that its earlier report stands."""

    async def go():
        nonlocal run
        async with open_run(tmp_path) as run:
            lead = run.unit("lead")

            def fetch(sent):
                _lock_blobs(run.receipts, 0o500)
                return ("web_fetch", {"url": "https://x.test/p"})

            try:
                await run.turn("worker", [fetch])
            finally:
                _lock_blobs(run.receipts, 0o700)
            fresh = [t.text for t in run.inbox_of("lead")]
            run.control.drain_inbox(lead)
            await run.turn("worker", run.file_script("worker"))
            try:
                await run.resume("worker", [fetch], text="Please look once more.")
            finally:
                _lock_blobs(run.receipts, 0o700)
            return fresh, [t.text for t in run.inbox_of("lead")], run.unit("worker")

    run = None
    fresh, resumed, unit = _run(go())
    # A fresh turn's fault reaches the parent as the spawn registry's delivery: the runtime's record of
    # the failure (step 6a row S, ``units.spawn``), its words the fault notice's.
    (fresh_notice,) = [t for t in fresh if "fault in the runtime's own code" in t]
    assert "ended without a report on your brief" in fresh_notice and "Weigh its work as missing." in fresh_notice
    (resumed_notice,) = [t for t in resumed if "fault in the runtime's own code" in t]
    assert resumed_notice.startswith(f"{unit}'s resumed turn ended on a fault")
    assert "filed in its earlier turn stands as filed" in resumed_notice
    assert "filed nothing" not in resumed_notice


def test_a_notice_to_a_parent_off_the_channel_is_recorded_as_untold():
    """``parent_told`` is true only when the parent is a seat on the run's channel."""
    from auto_research.hitl.router import SeatRouter
    from auto_research.run_control import RunControl

    control = RunControl()
    router = SeatRouter(control)
    router.register("analyst_worker_0", SimpleNamespace())
    role = SimpleNamespace(channel=router, run_control=control)
    assert not asyncio.run(guard_channel._notice(role, "analyst_lead", "analyst_worker_0", "x"))[0]
    assert control.peek_inbox("analyst_lead") == []
    router.register("analyst_lead", SimpleNamespace())
    assert asyncio.run(guard_channel._notice(role, "analyst_lead", "analyst_worker_0", "x"))[0]


def test_a_seat_without_a_spawn_right_is_told_of_no_child_unit():
    """Main's ruling F3: the channel's ``list_peers`` and ``wait_for_reply`` descriptions, and its wait's
    "nothing outstanding" text, name child units only to a seat holding a spawn right."""
    from auto_research.harness.tools import ToolSet
    from auto_research.hitl.router import SeatRouter
    from auto_research.run_control import RunControl

    control = RunControl()
    router = SeatRouter(control)
    router.register("u", SimpleNamespace())
    right = SimpleNamespace(children=["analyst"], grant=SimpleNamespace(author_tools=()), working=lambda: [],
                            tool_defs=lambda: [react.spawn_tool_def(["analyst"])])
    for spawn in (right, None):
        seat = guard_channel.Seat(agent_key="u", name="u", router=router, run_control=control, spawn=spawn)
        channel = guard_channel.Channel(seat)

        async def nothing(name, arguments):
            raise AssertionError(name)

        channel.tool_set(ToolSet.live(lambda: [], nothing), provider=SimpleNamespace(execute=nothing))
        described = " ".join(d["description"] for d in channel.definitions()
                             if d["name"] in (react.LIST_PEERS_TOOL, react.WAIT_FOR_REPLY_TOOL))
        waited = asyncio.run(channel.wait_for_reply({"timeout_s": 1}))
        assert ("child unit" in described) == (spawn is not None), described
        assert ("child unit" in waited.text) == (spawn is not None), waited.text


# ── the human, and the lead's coder ──────────────────────────────────────────────────────────


def test_a_message_to_the_human_is_kept_in_the_seats_exchange(tmp_path):
    """The seat hands the channel its exchange with the human (C4); the channel never reaches into it. The seat
    waits for the reply inside its turn, so it never arrives after the turn filed (which would resume the seat on
    a model call no script holds: the human edge answers a few loop steps later than a bare handler, row T1)."""

    async def go():
        async with open_run(tmp_path, human=ScriptedHuman([lambda query: "noted"], optional=True)) as run:
            await run.turn("worker", [("message", {"to": "human", "text": "Which band do you want?"}),
                                      ("wait_for_reply", {}), *run.file_script("worker")])
            return run._seat("worker").human_exchange

    assert ("to", "Which band do you want?") in _run(go())


def test_a_lead_with_the_coder_declared_waits_on_the_channel_and_its_resume_reaches_no_coder(tmp_path):
    """The lead's provider declares wait_for_reply for the whole authoring cycle; before a session
    opens the call is the channel's wait (nothing outstanding returns at once), a text to the coder
    names the stage, and list_peers names the coder. Its resumed turn lists no coder."""

    async def go():
        async with open_run(tmp_path, pipeline=True) as run:
            worker = await run.turn("worker", run.file_script("worker", tool_request=NEW_TOOL))
            lead = await run.turn("lead", [
                ("list_peers", {}),
                ("wait_for_reply", {"timeout_s": 5}),
                ("message", {"to": "coder", "text": "Start on the band totals."}),
                *run.file_script("lead"),
            ], handed=[worker])
            resumed = await run.resume("lead", [("list_peers", {}), ("turn_end", {"summary": "read"})])
            return lead, resumed

    lead, resumed = _run(go())
    from auto_research.agents.react import AUTHOR_CHAIN_TOOL

    names = lead.sent[0].tools
    assert names.count("wait_for_reply") == 1 and names.index("wait_for_reply") < names.index("message")
    assert "- coder" in lead.results_named("list_peers")[0].text
    waited = lead.results_named("wait_for_reply")[0]
    assert not waited.is_error and "Nothing is outstanding" in waited.text
    to_coder = lead.results_named("message")[0]
    assert to_coder.is_error and AUTHOR_CHAIN_TOOL in to_coder.text
    listed = resumed.results_named("list_peers")[0]
    assert not listed.is_error and "- coder" not in listed.text
    assert resumed.results_named("turn_end")[0].text == TURN_ENDED


def test_a_resumed_turn_answers_a_garbled_or_undeclared_turn_end_as_the_harness_does(tmp_path):
    """The channel's rules defer to the harness's own answer (``harness_answer``): a resumed turn's
    garbled turn_end and one with an argument it does not take are the harness's refusals."""

    async def go():
        async with open_run(tmp_path) as run:
            await run.turn("worker", run.file_script("worker"))
            return await run.resume("worker", [
                _garbled("turn_end"),
                ("turn_end", {"summary": "x", "bogus": 1}),
                ("turn_end", {"summary": "x"}),
            ])

    resumed = _run(go())
    seen = [(r.name, r.is_error, r.text) for r in resumed.tool_results]
    assert seen[0][1] and "its arguments were incomplete or not valid JSON" in seen[0][2]
    assert seen[1][1] and "argument bogus is not one this tool takes" in seen[1][2]
    assert seen[2] == ("turn_end", False, TURN_ENDED)


def test_a_resumed_turn_hears_nothing_of_the_coder():
    """Ruling 2026-11-19: the coder's stop notice reaches the lead's own authoring turn only."""
    session = SimpleNamespace(drive_status="stopped", has_unread_result=lambda: True, drive_failed=False,
                              tool_spec=SimpleNamespace(proposed_tool_name="band_totals"))
    hook = guard_channel.CoderEvent(SimpleNamespace(authoring_session=session))
    fresh = asyncio.run(hook.inject(SimpleNamespace(action="cycle"), boundary=True))
    resumed = asyncio.run(hook.inject(SimpleNamespace(action="resume"), boundary=True))
    assert [i.kind for i in fresh] == ["coder_event"] and resumed == ()


def test_the_coder_notice_reads_a_real_sessions_public_state():
    """A3: ``coder_event`` reads the authoring session through ``has_unread_result`` and
    ``drive_failed`` only: it has a notice while a result is unread (one at every boundary, as
    before A3) and none once the result is taken."""
    from auto_research.sandbox.merge_flow import AuthoringSession

    async def go(error):
        session = object.__new__(AuthoringSession)
        session._drive_task = asyncio.ensure_future(asyncio.sleep(0))
        await session._drive_task
        session._drive_status = "stopped"
        session._drive_result, session._drive_error = "wrote it", error
        session.tool_spec = SimpleNamespace(proposed_tool_name="band_totals")
        provider = SimpleNamespace(authoring_session=session)
        first = guard_channel.coder_event(provider)
        session.take_drive_result()
        return first, guard_channel.coder_event(provider)

    stopped, after = asyncio.run(go(None))
    assert "has stopped" in stopped and after is None
    failed, _ = asyncio.run(go("RuntimeError('x')"))
    assert "FAILED" in failed

"""The driver (Phase 3 step 3, DR3/DR4): ``units.runtime``, a unit's turns on its runtime.

Driven through production entry points: seats built by the freeze suite's drivers as
``run_research`` builds them, turns through each role's entry point (``Run.turn``), a resume through
the channel (``Run.resume``), ``/stop`` through the production command (``Run.command``), the launch
check through ``check_coder_harness_supported``. The seat's driver is a ``SessionDriver`` over
``tests.runtimes.ScriptedRuntime`` (the agent: it asks the seat's scripted model for each request
and calls the real door); its ``auto_research`` twin runs the same script on our own loop. Quick
tier.
"""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path

import pytest

from auto_research.guard import exit as guard_exit
from auto_research.units.runtime import (
    LoopDriver,
    SessionDriver,
    driver_for,
    runtime_name,
)
from tests.invariants.drivers import open_run, report_tools
from tests.runtimes import scripted
from tests.doubles import ScriptedRuntime


@pytest.fixture(autouse=True)
def _no_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


def _on_session(run, role: str, **options):
    """Put ``role``'s seat on a scripted runtime session; the factory keeps its sessions."""
    factory = scripted(**options)
    run.seats[role].driver = SessionDriver(run.seats[role], factory)
    return factory


def _kinds(turn) -> list[str]:
    # The driver's lifecycle lines (``unit.turn.*``, step 5 R2d) frame every turn; these read the
    # turn's own lines between them.
    return [e["event"].rsplit(".", 1)[-1] for e in turn.events if not e["event"].startswith("unit.turn.")]


# ── which driver ───────────────────────────────────────────────────────────────────────────


def test_a_seat_runs_on_its_members_runtime(tmp_path, monkeypatch):
    """``auto_research`` (every seat today) is the unit's own loop; another runtime needs a
    registered adapter; a unit granted the coding pipeline stays on our loop until step 6."""
    from auto_research.units import runtime as units_runtime

    async def go():
        async with open_run(tmp_path, pipeline=True) as run:  # the lead holding the coding pipeline
            worker, lead = run.seats["worker"], run.seats["lead"]
            assert runtime_name(worker) == "auto_research" and isinstance(worker.driver, LoopDriver)

            for unit in (worker, lead):
                member = unit.model.config.model_copy(update={"harness": "claude-agent-sdk"})
                monkeypatch.setattr(unit, "model", dataclasses.replace(unit.model, config=member))
            monkeypatch.delitem(units_runtime.RUNTIMES, "claude-agent-sdk")  # an unregistered runtime
            with pytest.raises(ValueError, match="no unit runtime is registered"):
                driver_for(worker)
            monkeypatch.setitem(units_runtime.RUNTIMES, "claude-agent-sdk", "tests.runtimes:ScriptedRuntime")
            assert isinstance(driver_for(worker), SessionDriver)
            with pytest.raises(ValueError, match="coding pipeline"):
                driver_for(lead)

    asyncio.run(go())


@pytest.mark.parametrize("role,match", [("reviewer", "no unit runtime serves"),
                                        ("analyst", "no unit runtime serves"),
                                        ("analyst_colead", "no unit runtime serves")])  # a unit since row C1
def test_launch_refuses_a_runtime_a_role_cannot_run_on(role, match, monkeypatch):
    from auto_research.sandbox.coder.harness import check_coder_harness_supported
    from auto_research.units import runtime as units_runtime
    from tests.seats import seat, seated

    monkeypatch.delitem(units_runtime.RUNTIMES, "claude-agent-sdk")  # an unregistered runtime
    with seated(**{role: seat("anthropic", "claude-sonnet-5", harness="claude-agent-sdk")}):
        with pytest.raises(ValueError, match=match):
            check_coder_harness_supported()


def test_launch_accepts_a_registered_runtime_on_a_unit(monkeypatch):
    from auto_research.sandbox.coder.harness import check_coder_harness_supported
    from auto_research.units import runtime as units_runtime
    from tests.seats import seat, seated

    monkeypatch.setitem(units_runtime.RUNTIMES, "claude-agent-sdk", "tests.runtimes:ScriptedRuntime")
    with seated(reviewer=seat("anthropic", "claude-sonnet-5", harness="claude-agent-sdk")):
        try:
            check_coder_harness_supported()
        except ValueError as exc:  # only the coder's own pairing may still be refused here
            assert "reviewer" not in str(exc), exc


# ── a turn on a session ────────────────────────────────────────────────────────────────────


def test_the_same_turn_records_alike_on_our_loop_and_on_a_session(tmp_path):
    """Cross-runtime parity: one script on ``auto_research`` and on a scripted session files the
    same report through the same tool results, ending in the same record."""
    async def one(folder: Path, session: bool):
        folder.mkdir()
        async with open_run(folder) as run:
            if session:
                _on_session(run, "worker")
            return await run.turn("worker", run.file_script("worker"))

    loop = asyncio.run(one(tmp_path / "loop", False))
    door = asyncio.run(one(tmp_path / "door", True))
    assert loop.filed and door.filed, (loop.error, door.error)
    assert [(r.name, r.is_error, r.text) for r in loop.tool_results] == [
        (r.name, r.is_error, r.text) for r in door.tool_results]
    assert loop.report == door.report

    def shape(turn, kinds):
        """Each record of ``kinds``: its kind, level and data keys (the history part aside)."""
        return [(e["event"].rsplit(".", 1)[-1], e["level"],
                 sorted(k for k in e.get("data", {}) if k not in ("history", "model")))
                for e in turn.events if e["event"].rsplit(".", 1)[-1] in kinds]

    ends = {"filed", "no_report", "grace_exhausted", "model_call_failed", "harness_fault"}
    assert shape(loop, ends) == shape(door, ends) == [
        ("filed", 3, ["budget_used", "form", "iteration", "requeued_texts"])]
    for kind in ("filed", "tool_call", "tool_result"):
        assert shape(loop, {kind}) == shape(door, {kind}), kind
    (lf,), (df,) = ([e["data"] for e in t.events if e["event"].endswith(".filed")] for t in (loop, door))
    assert (lf["form"], lf["iteration"], lf["budget_used"]) == (df["form"], df["iteration"], df["budget_used"])


def test_a_stop_without_turn_end_is_answered_by_a_new_sdk_turn(tmp_path):
    async def go():
        async with open_run(tmp_path) as run:
            factory = _on_session(run, "worker")
            answer = "I have finished the analysis and everything is consistent with the request."
            turn = await run.turn("worker", [answer, *run.file_script("worker")])
            return turn, factory.sessions

    turn, (session,) = asyncio.run(go())
    assert turn.filed, turn.error
    assert session.sent[1] == guard_exit.TERMINAL_REQUIRED_NUDGE and len(session.sent) == 2
    assert "nudge" in _kinds(turn) and "silent_turn" in _kinds(turn)


def test_a_stop_hook_session_is_nudged_inside_its_turn(tmp_path):
    async def go():
        async with open_run(tmp_path) as run:
            factory = _on_session(run, "worker", stop_hook=True)
            answer = "I have finished the analysis and everything is consistent with the request."
            turn = await run.turn("worker", [answer, *run.file_script("worker")])
            return turn, factory.sessions

    turn, (session,) = asyncio.run(go())
    assert turn.filed, turn.error
    assert session.sent == [session.sent[0]]  # no second SDK turn: the hook blocked the stop
    assert any(getattr(m, "content", None) == guard_exit.TERMINAL_REQUIRED_NUDGE
               for m in session.conversation)


def test_a_resume_continues_the_kept_session_on_the_text_it_was_woken_for(tmp_path):
    _, _, end = report_tools("worker")

    async def go():
        async with open_run(tmp_path) as run:
            factory = _on_session(run, "worker")
            first = await run.turn("worker", run.file_script("worker"))
            resumed = await run.resume("worker", [[(end, {"summary": "read"}), ("list_peers", {})]],
                                       text="Is the ratio final?")
            return first, resumed, factory.sessions

    first, resumed, sessions = asyncio.run(go())
    assert first.filed and resumed.filed, (first.error, resumed.error)
    (session,) = sessions  # the resume continued the session the filed turn kept
    assert len(session.sent) == 2 and "Is the ratio final?" in session.sent[1]
    by_tool = {r.name: r for r in resumed.tool_results}
    assert not by_tool[end].is_error
    assert by_tool["list_peers"].is_error and guard_exit.NOT_RUN in by_tool["list_peers"].text


def test_a_text_taken_but_never_read_before_the_acceptance_points_to_itself_next_time(tmp_path):
    """E13: a text the session took as the turn ran, which no request read before the accepted
    ``turn_end``, goes back to the inbox marked ``in_conversation``: its next delivery points to it
    above, and its words reach the runtime once."""
    async def go():
        async with open_run(tmp_path) as run:
            factory = _on_session(run, "worker", hold_steers=True)
            unit = run.unit("worker")
            script = run.file_script("worker")

            def deliver(sent):
                run.control.add_steer(unit, "the late note", sender="runtime", kind="notice")
                return script[0](sent) if callable(script[0]) else script[0]

            turn = await run.turn("worker", [deliver, *script[1:]])
            return turn, factory.sessions, run.control.peek_inbox(unit)

    turn, (session,), inbox = asyncio.run(go())
    assert turn.filed, turn.error
    assert session.steers == ["[Notice] the late note"]
    (entry,) = inbox
    assert entry.in_conversation and "above in this conversation" in entry.render()


_SPENT = {"react_loop_cap": 2, "react_loop_absolute_cap": 20, "react_grace_rounds": 2}
#: Loop passes a runtime's steer takes (an RPC the driver waits on), counted, never a wall-clock wait.
_STEER_PASSES = 10


class _Prompt(ScriptedRuntime):
    """A runtime that asks for its next request the moment a door result is back (it waits for the
    driver only until the driver has read its events and waits for the next, as an SDK's pre-tool
    hook does), counting each request as it starts it."""

    asked = 0

    async def _model(self, conversation, definitions):
        self.asked += 1
        return await super()._model(conversation, definitions)

    async def steer(self, text: str, *, figures=()) -> str | None:
        for _ in range(_STEER_PASSES):  # a steer is a request to the runtime: the driver waits on it
            await asyncio.sleep(0)
        return await super().steer(text)


class _SlowInterrupt(_Prompt):
    """A runtime that acknowledges its interrupt only once its door call in flight returned (an RPC
    answered when the turn has aborted, its tool call included)."""

    in_door = 0
    waited: float | None = None

    async def start(self, spec) -> None:
        await super().start(spec)
        door, call = spec.door, spec.door.call

        async def counted(*args, **kwargs):
            self.in_door += 1
            try:
                return await call(*args, **kwargs)
            finally:
                self.in_door -= 1

        door.call = counted

    async def interrupt(self) -> None:
        import time

        issued = time.monotonic()
        await super().interrupt()
        while self.in_door:
            await asyncio.sleep(0.01)
        self.waited = time.monotonic() - issued


@pytest.mark.parametrize("batch,runtime", [
    ("door", _Prompt),
    ("door+door", _Prompt),  # the request's last door result is the one held
    # The runtime's own tool's result answers last: held by the runtime (a post-tool hook awaiting
    # ``SessionSpec.checked``) until the driver read it and ran the check.
    ("door+native", _Prompt),
    ("native+door", _Prompt),
    # The interrupt is acknowledged only once the held door call returned: the result goes back
    # once the interrupt is issued, never after its acknowledgement (no circular wait).
    ("door", _SlowInterrupt),
], ids=["door", "batch", "door-then-native", "native-then-door", "slow-interrupt"])
def test_no_request_after_a_spent_window(batch, runtime, tmp_path, monkeypatch):
    """The caps check our loop makes before its next model call runs as soon as the request's last
    result is in, the door holding that result back: a spent window ends the turn
    (``ReactBudgetExhausted``, recorded) with the runtime interrupted before it samples again, so the
    session makes exactly the requests the budget and the grace window allow, as our loop does,
    whether the request's last result is a door result (held) or the runtime's own tool's."""
    from auto_research import env
    from auto_research.harness.loop import ReactBudgetExhausted

    waits = env.runtime_timeouts()._replace(interrupt_s=10.0)
    monkeypatch.setattr(env, "runtime_timeouts", lambda: waits)  # a circular wait would end at it

    async def go():
        async with open_run(tmp_path, config=_SPENT) as run:
            factory = _on_session(run, "worker", runtime=runtime)
            step = run.harness_call("worker", "list_env").step()
            item = {"door": step, "door+door": [step, step], "door+native": [step, ("Read", {})],
                    "native+door": [("Read", {}), step]}[batch]
            turn = await run.turn("worker", [item] * (_SPENT["react_loop_cap"] + _SPENT["react_grace_rounds"]))
            return turn, factory.sessions

    turn, (session,) = asyncio.run(go())
    allowed = _SPENT["react_loop_cap"] + _SPENT["react_grace_rounds"]
    assert isinstance(turn.error, ReactBudgetExhausted), turn.error
    assert session.requests == len(turn.sent) == allowed and session.interrupts == 1
    assert session.asked == allowed  # none started after the window, either
    # The grace window's notice reached the runtime before the held result: the request right
    # after the window opened read it, as our loop's next model call does.
    (notice,) = [e["data"]["message"] for e in turn.events if e["event"].endswith(".grace")]
    assert notice in turn.sent[_SPENT["react_loop_cap"]].user_text()
    assert notice not in turn.sent[_SPENT["react_loop_cap"] - 1].user_text()
    # The interrupt was answered at once, never after a wait the held result caused.
    assert getattr(session, "waited", 0.0) < waits.interrupt_s / 2
    assert "grace_exhausted" in _kinds(turn) and "after_accept" not in _kinds(turn)
    assert not turn.filed


def test_no_request_after_a_spent_window_with_a_slow_driver(tmp_path, monkeypatch):
    """As :func:`test_no_request_after_a_spent_window` with the driver slow over the window's last
    request (its ledger line for the request's own tool waiting, in loop passes, until the runtime has either stepped
    on or is held by the driver): the runtime calls its tools only once the driver has read the
    request and waits for its next event, as an SDK's pre-tool hook holds them, so the request's
    last result is still held until the caps check ran and the turn ends before the runtime
    samples again. A runtime that stepped on at once (the queue empty, the driver not yet back)
    sends its next request before the driver knows the calls: this fails it every time (10 of
    10). Only the door result first is the case: with the runtime's own tool first the old runtime
    passed too (its own result is held until the driver read it), so that order pins nothing here."""
    from auto_research.agents.loop_hooks import RoleHost
    from auto_research.harness.loop import ReactBudgetExhausted
    from auto_research.harness.runtime import RUNTIME_TOOL_CALL_EVENT

    allowed = _SPENT["react_loop_cap"] + _SPENT["react_grace_rounds"]
    record, lines, factories = RoleHost.record, [], []

    async def slow(self, kind, **kwargs):  # the ledger's write, slowed (load lies outside the code)
        if kind == RUNTIME_TOOL_CALL_EVENT:
            lines.append(kind)
            if len(lines) == allowed:  # the window's last request: its runtime tool's line
                (session,) = factories[0].sessions
                while not (session.asked > allowed or session.held_by_driver):
                    await asyncio.sleep(0)  # as long as the runtime goes on without the driver
        return await record(self, kind, **kwargs)

    monkeypatch.setattr(RoleHost, "record", slow)

    async def go():
        async with open_run(tmp_path, config=_SPENT) as run:
            factory = _on_session(run, "worker", runtime=_Prompt)
            factories.append(factory)
            step = run.harness_call("worker", "list_env").step()
            item = [step, ("Read", {})]  # the door result first, then the runtime's own tool's
            turn = await run.turn("worker", [item] * allowed)
            return turn, factory.sessions

    turn, (session,) = asyncio.run(go())
    assert len(lines) == allowed  # every request of the window was read, the last one slowly
    assert isinstance(turn.error, ReactBudgetExhausted), turn.error
    assert session.requests == len(turn.sent) == allowed and session.interrupts == 1
    assert session.asked == allowed
    assert "grace_exhausted" in _kinds(turn) and "after_accept" not in _kinds(turn)


def test_a_provider_error_on_a_session_is_the_units_model_call_failed(tmp_path):
    from auto_research.harness.loop import ModelCallFailed

    class Unauthorized(Exception):
        status_code = 401

    async def refuse(conversation, definitions):
        raise Unauthorized("invalid key")

    async def go():
        async with open_run(tmp_path) as run:
            factory = _on_session(run, "worker", respond=refuse)
            turn = await run.turn("worker", [])
            return turn, factory.sessions

    turn, (session,) = asyncio.run(go())
    assert isinstance(turn.error, ModelCallFailed) and turn.error.account_wide
    assert session.closed and "model_call_failed" in _kinds(turn)


def test_stop_ends_a_session_turn_with_no_end_record(tmp_path):
    """``/stop`` mid-request: the session is interrupted and closed, and the turn writes no end of
    its own (no ``filed``, ``no_report`` or failure line), as our loop's cancelled turn writes none."""
    async def go():
        async with open_run(tmp_path) as run:
            factory = _on_session(run, "worker")
            unit = run.unit("worker")
            mark = len(run._ledger_events())

            async def stop(sent):
                await run.command("/stop")
                await asyncio.sleep(3600)

            with pytest.raises(asyncio.CancelledError):
                await run.turn("worker", [stop])
            events = [e for e in run._ledger_events()[mark:] if e.get("actor") == unit]
            return factory.sessions, events

    (session,), events = asyncio.run(go())
    assert session.interrupts == 1 and session.closed
    kinds = [e["event"] if e["event"].startswith("unit.turn.") else e["event"].rsplit(".", 1)[-1]
             for e in events]
    # The brief its parent handed it (``spawn.task``, step 6a row S), then the turn opened and was cut
    # by the stop before its first request returned: nothing else, and no driver end either (a
    # cancelled turn is unfinished, step 5 R2d).
    assert kinds == ["task", "unit.turn.start", "turn_start"], kinds


# ── the session's lifecycle (DR3 review) ───────────────────────────────────────────────────


@pytest.mark.parametrize("on_session", [False, True])
def test_an_unfiled_fresh_turn_drops_the_kept_turn_and_its_own_session(tmp_path, on_session):
    """A fresh turn that ends unfiled leaves nothing to resume: the earlier kept turn is dropped
    (a text reaches the seat's next turn), and on a session driver both sessions are closed (the
    filed one at the fresh turn's start, the unfiled one at its end)."""
    from tests.invariants.drivers import STOP

    async def go():
        async with open_run(tmp_path) as run:
            factory = _on_session(run, "worker") if on_session else None
            first = await run.turn("worker", run.file_script("worker"))
            kept = run.seats["worker"].has_kept_turn()
            second = await run.turn("worker", [STOP])
            reply, _ = await run.router.send(run.unit("lead"), run.unit("worker"), "Is it final?")
            return first, kept, second, run.seats["worker"].has_kept_turn(), reply, factory

    first, kept, second, still, reply, factory = asyncio.run(go())
    assert first.filed and kept and not second.filed
    assert not still and "has not started its turn yet" in reply
    if factory is not None:
        assert [s.closed for s in factory.sessions] == [True, True]


def test_a_fresh_turn_closes_the_session_the_last_filed_turn_kept(tmp_path):
    """Two filed worker turns on a session: the second closes the session the first kept.

    Since row TT (main's ruling on consolidating tests over one setup), the first turn also makes the
    assertions of ``test_a_worker_files_on_a_session_and_the_runtime_is_interrupted_at_acceptance``: the
    door serves the seat's tools (its lines, its receipts); the accepted ``turn_end`` is the last thing
    the runtime sees (ruling C6): interrupted, no request after it, the turn filed, its session kept."""
    async def go():
        async with open_run(tmp_path) as run:
            factory = _on_session(run, "worker")
            turn = await run.turn("worker", run.file_script("worker"))
            (session,) = factory.sessions
            after_first = (session.interrupts, session.requests, session.closed)
            await run.turn("worker", run.file_script("worker"))
            return turn, after_first, factory.sessions

    turn, (interrupts, requests, closed), (first, second) = asyncio.run(go())
    # (absorbed) The first turn files on its session, interrupted at its acceptance, the session kept.
    assert turn.filed, turn.error
    _, _, end = report_tools("worker")
    assert interrupts == 1 and requests == 2 and not closed
    assert [r.name for r in turn.tool_results] == [report_tools("worker")[0], end]
    assert "filed" in _kinds(turn) and "no_report" not in _kinds(turn)
    # The second, fresh turn closes the session the first kept.
    assert first.closed and not second.closed

def test_a_resume_with_its_session_closed_ends_recorded_and_leaves_the_text(tmp_path):
    """The kept session is gone (closed by a teardown): the resume ends at once with a record,
    runs nothing, faults nothing, and the text waits in the inbox for the seat's next turn."""
    async def go():
        async with open_run(tmp_path) as run:
            _on_session(run, "worker")
            seat = run.seats["worker"]
            await run.turn("worker", run.file_script("worker"))
            await seat.driver.close()
            resumed = await run.resume("worker", [], text="Is the ratio final?")
            return resumed, [e.text for e in run.control.peek_inbox(run.unit("worker"))], seat

    resumed, inbox, seat = asyncio.run(go())
    assert resumed.error is None and not seat.has_kept_turn()
    assert "no_session" in _kinds(resumed) and "harness_fault" not in _kinds(resumed)
    assert any("Is the ratio final?" in text for text in inbox)


def test_a_pointer_into_a_closed_session_is_delivered_in_full_to_the_next(tmp_path):
    """E13: a text taken but unread before ``turn_end`` points into the session that holds it; once
    that session closes (the next fresh turn), the text reaches the new session in full."""
    async def go():
        async with open_run(tmp_path) as run:
            factory = _on_session(run, "worker", hold_steers=True)
            unit = run.unit("worker")
            script = run.file_script("worker")

            def deliver(sent):
                run.control.add_steer(unit, "the late note XYZZY", sender="runtime", kind="notice")
                return script[0](sent) if callable(script[0]) else script[0]

            await run.turn("worker", [deliver, *script[1:]])
            pointer = [(e.in_conversation, e.conversation) for e in run.control.peek_inbox(unit)]
            factory.options["hold_steers"] = False
            second = await run.turn("worker", run.file_script("worker"))
            return pointer, second, factory.sessions

    pointer, second, (s1, s2) = asyncio.run(go())
    assert pointer == [(True, "analyst_worker_0/s1")]
    assert second.filed, second.error
    assert s1.closed and any("XYZZY" in t for t in s2.steers)
    assert any("XYZZY" in str(getattr(m, "content", "")) for m in s2.conversation)
    assert not any("[Unanswered]" in t for t in s2.steers)


def test_a_session_whose_start_fails_is_the_units_recorded_fault_with_its_parent_told(tmp_path):
    """DR3 re-review F1: the session starts inside the turn's fault routing, so a runtime that fails
    to start (its CLI died) is the worker's ``HarnessFault``, recorded (``harness_fault``,
    ``no_report``) with the lead told (by the spawn registry's delivery of its brief's outcome, once:
    step 6a row S), and the started session is closed."""
    from auto_research.harness.loop import HarnessFault
    from tests.doubles import ScriptedRuntime

    class FailingStart(ScriptedRuntime):
        async def start(self, spec):
            await super().start(spec)
            raise OSError("the CLI died while starting")

    async def go():
        async with open_run(tmp_path) as run:
            seat = run.seats["worker"]
            factory = scripted(FailingStart)
            seat.driver = SessionDriver(seat, factory)
            failed = await run.turn("worker", [])
            notices = [e.text for e in run.control.peek_inbox(run.unit("lead"))]
            return failed, factory.sessions, notices, len(seat.driver._sessions)

    failed, (started,), notices, left = asyncio.run(go())
    assert isinstance(failed.error, HarnessFault) and isinstance(failed.error.cause, OSError)
    assert failed.error.told is None  # the guard leaves a spawned unit's fresh turn to its spawner
    kinds = _kinds(failed)
    # The fault and its record, then the delivery of the failure to its parent (`inbox.put`, `spawn.report`).
    assert kinds[-4:] == ["harness_fault", "no_report", "put", "report"], kinds
    assert any("fault in the runtime's own code" in text for text in notices)
    assert started.closed and left == 0


def test_a_close_cut_short_is_retried_and_one_failing_close_stops_no_other(tmp_path):
    from tests.doubles import ScriptedRuntime

    class InterruptedClose(ScriptedRuntime):
        cut = True

        async def close(self):
            if InterruptedClose.cut:
                InterruptedClose.cut = False
                raise asyncio.CancelledError  # a stop's bounded step cut the close short
            await super().close()

    class Plain(ScriptedRuntime):
        pass

    async def go():
        async with open_run(tmp_path) as run:
            seat = run.seats["worker"]
            closing = scripted(InterruptedClose)
            driver = seat.driver = SessionDriver(seat, closing)
            await run.turn("worker", run.file_script("worker"))
            other = Plain(seat)
            driver._sessions[-1] = ({}, other, None, "other")  # a second session still listed
            with pytest.raises(asyncio.CancelledError):
                await driver.close()
            left = len(driver._sessions)
            await driver.close()
            return closing.sessions, other, left, len(driver._sessions)

    (kept,), other, left, after = asyncio.run(go())
    assert other.closed and left == 1  # the other closed although the first close was cut short
    assert after == 0 and kept.closed  # the cut close retried by the next shutdown


def test_a_pointer_handed_back_by_a_turn_that_then_faults_reaches_the_next_session_in_full(
        tmp_path, monkeypatch):
    """DR3 re-review F2 (the reviewer's probe): the pointer is handed back at the filed end, a hook
    then raises (a fault after the acceptance), the session closes unkept: the pointer becomes the
    full text again and the next session receives it whole."""
    from auto_research.agents import loop_hooks

    original = loop_hooks.RoleEnd.on_end
    armed = {"on": False}

    async def on_end(self, ctx, end):
        out = await original(self, ctx, end)
        if end.kind == "filed" and armed["on"]:
            armed["on"] = False
            raise OSError("no space left writing the report copy")
        return out

    monkeypatch.setattr(loop_hooks.RoleEnd, "on_end", on_end)

    async def go():
        async with open_run(tmp_path) as run:
            factory = _on_session(run, "worker", hold_steers=True)
            unit = run.unit("worker")
            script = run.file_script("worker")

            def deliver(sent):
                run.control.add_steer(unit, "the late note XYZZY", sender="runtime", kind="notice")
                return script[0](sent) if callable(script[0]) else script[0]

            armed["on"] = True
            first = await run.turn("worker", [deliver, *script[1:]])
            inbox = [(e.in_conversation, e.conversation) for e in run.control.peek_inbox(unit)]
            factory.options["hold_steers"] = False
            second = await run.turn("worker", run.file_script("worker"))
            return first, inbox, second, factory.sessions

    first, inbox, second, (s1, s2) = asyncio.run(go())
    assert first.error is not None and s1.closed
    assert inbox == [(False, None)]
    assert second.filed, second.error
    assert any("XYZZY" in t for t in s2.steers) and not any("[Unanswered]" in t for t in s2.steers)

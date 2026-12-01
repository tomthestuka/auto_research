"""The guard's record of a unit turn (Phase 3 step 3, T1): ``guard/turn.py`` and the exit rules that
read it (``guard/exit.py``), with no loop object.

Driven through production: the report tool set as ``loop_hooks.tool_set`` composes it (its
``turn_end`` executor records the acceptance and runs the lock), the hooks as
``loop_hooks.role_hooks`` places them on a seat built as ``run_research`` builds it, and a resumed
turn through the freeze suite's drivers (the channel guard accepts its ``turn_end``). Quick tier.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from auto_research.agents import loop_hooks
from auto_research.agents.react import (
    EDIT_REPORT_TOOL,
    TURN_END_TOOL,
    ReadOnlyToolProvider,
    ReportWorkspace,
)
from auto_research.agents.roles import TurnOutcome
from auto_research.guard import exit as guard_exit
from auto_research.guard.turn import TurnState
from auto_research.guard.report import execute_turn_end
from auto_research.harness.loop import HarnessFault, Hook, LoopEnd, ToolRun
from auto_research.harness.tools import Tool, ToolOutcome
from auto_research.models import ToolCall
from auto_research.schemas import AnalystReport
from tests.invariants.drivers import NOT_RUN, open_run, report_tools
from tests.test_harness_loop import _calls, _loop


@pytest.fixture(autouse=True)
def _no_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Model calls are traced to no service: the drivers' scripted provider is the only network."""
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


def _run(coro):
    return asyncio.run(coro)


def _lead(tmp_path: Path, problems: list[str]) -> tuple[ReadOnlyToolProvider, ReportWorkspace]:
    """A lead's provider with a report workspace and a validator returning ``problems`` (live)."""
    workspace = ReportWorkspace(report_path=tmp_path / "r.jsonl", report_model=AnalystReport, catalog={})
    provider = ReadOnlyToolProvider(roots=[tmp_path], report_workspace=workspace,
                                    turn_end_validator=lambda: list(problems))
    return provider, workspace


def test_the_report_tool_set_records_an_accepted_turn_end_with_its_lock(tmp_path):
    """A refused ``turn_end`` leaves the turn open and unlocked; an accepted one is recorded in the
    turn's state in the same step as the lock, and the exit rules read that state alone."""
    problems = ["Write the report first."]
    provider, workspace = _lead(tmp_path, problems)
    turn = TurnState()
    tools = loop_hooks.tool_set(provider, free=frozenset(), terminal=frozenset({TURN_END_TOOL}), turn=turn)

    refused = _run(tools.get(TURN_END_TOOL).execute({"summary": "s"}))
    assert refused.is_error and turn.accepted is None and not workspace.locked
    assert guard_exit.refusal(turn, EDIT_REPORT_TOOL) is None
    assert guard_exit.stop_answer(turn, "end_turn") == guard_exit.TERMINAL_REQUIRED_NUDGE

    problems.clear()
    accepted = _run(tools.get(TURN_END_TOOL).execute({"summary": "s"}))
    assert not accepted.is_error, accepted.text
    assert turn.accepted == (TURN_END_TOOL, {"summary": "s"}) and workspace.locked

    after = guard_exit.refusal(turn, EDIT_REPORT_TOOL)
    assert after.is_error and after.text == (
        f"{EDIT_REPORT_TOOL} {NOT_RUN} {TURN_END_TOOL}, and the report it accepted stands.")
    assert guard_exit.stop_answer(turn, "end_turn") is None
    # Reaching the executor a second time means no rule answered the call first: a wiring fault.
    with pytest.raises(RuntimeError, match="accepted after turn_end"):
        _run(tools.get(TURN_END_TOOL).execute({"summary": "again"}))


def test_a_stop_is_answered_from_the_turns_state():
    """The terminal nudge while nothing is accepted; a refusal or a transient still ends the loop."""
    turn = TurnState()
    assert guard_exit.stop_answer(turn, "end_turn") == guard_exit.TERMINAL_REQUIRED_NUDGE
    assert guard_exit.stop_answer(turn, None) == guard_exit.TERMINAL_REQUIRED_NUDGE
    assert guard_exit.stop_answer(turn, "refusal") is None
    assert guard_exit.stop_answer(turn, "transient") is None


def _hook(hooks: list, kind: type) -> object:
    (found,) = [h for h in hooks if isinstance(h, kind)]
    return found


def test_the_hooks_role_hooks_places_read_the_state_they_are_given(tmp_path):
    """On a seat built as ``run_research`` builds it: the door ``role_hooks`` places (step 3 DR3)
    counts a running call and refuses once its state holds an acceptance; the stop hook asks for
    the report until then; the filing record is the state's accepted call, and a filed end the
    state never accepted is a wiring fault."""
    from auto_research.guard.server import DoorHook
    from auto_research.harness.tools import ToolSet

    async def go():
        async with open_run(tmp_path) as run:
            seat = run.seats["worker"]
            turn, outcome = TurnState(), TurnOutcome()
            seen: list[int] = []

            async def proceed(args) -> ToolOutcome:
                seen.append(turn.in_flight)
                return ToolOutcome(text="ran")

            schema = {"type": "object", "properties": {}}
            peers = Tool(name="list_peers", description="", input_schema=schema, execute=proceed)
            # A terminal call is not counted: a turn_end waiting for the others never waits on itself.
            terminal = Tool(name=TURN_END_TOOL, description="", input_schema=schema,
                            execute=proceed, terminal=True)
            door = loop_hooks.role_door(seat, ToolSet([peers, terminal]), turn, session={})
            hooks = loop_hooks.role_hooks(seat, seat.tools, outcome=outcome, require_terminal=True,
                                          on_result=None, turn=turn, door=door)
            batch = _hook(hooks, DoorHook)
            assert batch.door is door
            stop = _hook(hooks, guard_exit.TerminalRequired)
            end = _hook(hooks, loop_hooks.RoleEnd)

            def call(tool: Tool) -> ToolRun:
                return ToolRun(call=ToolCall(id=f"t-{tool.name}", name=tool.name, arguments={}),
                               tool=tool, arguments={})

            ran = await batch.wrap_tool(None, call(peers), None)
            await batch.wrap_tool(None, call(terminal), None)
            nudged = await stop.on_stop(None, SimpleNamespace(stop="end_turn"))
            with pytest.raises(RuntimeError, match="no terminal call accepted"):
                await end.on_end(None, LoopEnd("filed"))
            turn.accept(TURN_END_TOOL, {"summary": "s"})
            after = await batch.wrap_tool(None, call(peers), None)
            quiet = await stop.on_stop(None, SimpleNamespace(stop="end_turn"))
            await end.on_end(None, LoopEnd("filed"))
            failed = await end.on_end(SimpleNamespace(action="analyze", messages=[]),
                                      LoopEnd("failed", RuntimeError("x")))
            assert failed == {"guard_accepted": True}
            return ran, nudged, after, quiet, seen, seat.last_filed_form, outcome.filed_form, turn

    ran, nudged, after, quiet, seen, filed, outcome_form, turn = _run(go())
    assert ran.text == "ran" and seen == [1, 0] and turn.in_flight == 0
    assert nudged == guard_exit.TERMINAL_REQUIRED_NUDGE and quiet is None
    assert after.is_error and NOT_RUN in after.text and len(seen) == 2
    assert filed == outcome_form == (TURN_END_TOOL, {"summary": "s"})


def test_a_resumed_turns_turn_end_is_recorded_so_a_call_after_it_is_answered_never_run(tmp_path):
    """A resumed turn's ``turn_end`` is accepted by the channel guard (the filed report stands); it
    records the acceptance in the turn's state, so the turn files and a call after it in the batch
    is refused."""
    _, _, end = report_tools("worker")

    async def go():
        async with open_run(tmp_path) as run:
            first = await run.turn("worker", run.file_script("worker"))
            resumed = await run.resume("worker", [[(end, {"summary": "read"}), ("list_peers", {})]])
            return first, resumed

    first, resumed = _run(go())

    assert first.filed, first.error
    assert resumed.filed, (resumed.error, [(r.name, r.text) for r in resumed.tool_results])
    by_tool = {r.name: r for r in resumed.tool_results}
    assert not by_tool[end].is_error
    assert by_tool["list_peers"].is_error and f"list_peers {NOT_RUN} {end}" in by_tool["list_peers"].text


def test_a_fault_after_the_guard_accepted_turn_end_is_recorded_as_accepted():
    """A layer outside the executor raises on the way out of an accepted ``turn_end`` (an
    ``on_result`` callback, the ledger hook): the harness never saw the call return, so its own
    view says nothing was accepted; the fault record also carries the guard's view, through
    ``Filing``, so the record says the turn's reports were accepted and locked."""
    turn, locked = TurnState(), []

    async def turn_end(args):
        return await execute_turn_end(lambda: [], args, lock=lambda: locked.append(True), turn=turn)

    class RaisesOnTheWayOut(Hook):
        async def wrap_tool(self, ctx, run, proceed):
            await proceed(run)
            raise RuntimeError("the result callback broke")

    end = Tool(name=TURN_END_TOOL, description="", execute=turn_end, terminal=True,
               input_schema={"type": "object", "properties": {"summary": {"type": "string"}}})
    role = SimpleNamespace(last_filed_form=None)
    hooks = [RaisesOnTheWayOut(), guard_exit.SameBatchRefusal(turn),
             guard_exit.Filing(role, object(), None, turn)]
    coro, host, _ = _loop([_calls((TURN_END_TOOL, {"summary": "s"}))], [end], hooks=hooks)
    with pytest.raises(HarnessFault):
        asyncio.run(coro)

    (fault,) = host.named("harness_fault")
    assert locked == [True] and turn.accepted == (TURN_END_TOOL, {"summary": "s"})
    assert fault["accepted_then_faulted"] is False and fault["guard_accepted"] is True
    assert role.last_filed_form is None


# ── a turn the driver closed (step 3 DR2) ─────────────────────────────────────────────────────


def test_a_closed_turn_refuses_every_call_and_never_accepts_a_turn_end():
    """``TurnState.close`` records the end the driver decided (an exhausted budget, a failure): the
    exit rule answers every call, ``turn_end`` included, and an acceptance after it is a wiring
    fault; the first reason stands."""
    turn = TurnState()
    assert guard_exit.refusal(turn, TURN_END_TOOL) is None
    turn.close("exhausted")
    turn.close("failed")

    refused = guard_exit.refusal(turn, TURN_END_TOOL)
    assert turn.closed == "exhausted"
    assert refused is not None and refused.is_error
    assert refused.text == f"{TURN_END_TOOL} {guard_exit.CLOSED}."
    with pytest.raises(RuntimeError, match="closed"):
        turn.accept(TURN_END_TOOL, {"summary": "late"})
    assert turn.accepted is None


def test_a_turn_closed_after_its_acceptance_keeps_the_acceptance():
    """A fault after an accepted ``turn_end`` closes the turn; the acceptance stands, and a call is
    answered as after any accepted ``turn_end``."""
    turn = TurnState()
    turn.accept(TURN_END_TOOL, {"summary": "s"})
    turn.close("failed")
    refused = guard_exit.refusal(turn, EDIT_REPORT_TOOL)
    assert turn.accepted == (TURN_END_TOOL, {"summary": "s"})
    assert refused is not None and NOT_RUN in refused.text


def test_the_same_batch_hook_runs_nothing_in_a_closed_turn():
    """On the loop, ``SameBatchRefusal`` answers a closed turn's call with the closed refusal and
    the tool never runs (the door applies the same ``refusal`` before dispatch)."""
    turn, ran = TurnState(), []

    async def edit(args):
        ran.append(args)
        return ToolOutcome(text="edited")

    tool = Tool(name=EDIT_REPORT_TOOL, description="", execute=edit,
                input_schema={"type": "object", "properties": {}})
    run = ToolRun(call=ToolCall(id="c1", name=EDIT_REPORT_TOOL, arguments={}), tool=tool, arguments={})
    turn.close("exhausted")

    async def proceed(r):
        return await r.tool.execute(r.arguments)

    outcome = _run(guard_exit.SameBatchRefusal(turn).wrap_tool(SimpleNamespace(), run, proceed))
    assert outcome.is_error and guard_exit.CLOSED in outcome.text and ran == []


def test_the_parents_notice_reads_the_guards_acceptance_for_a_fault_on_the_way_out(tmp_path):
    """A fault raised on the way out of an accepted ``turn_end`` (the harness never saw the call
    return): the parent's notice reads the guard's ``TurnState``, so it says the ``turn_end`` had
    been accepted and the report goes with the failed turn (T1 residual 1, DR2)."""
    from auto_research.guard.channel import ParentNotice
    from auto_research.hitl.router import SeatRouter
    from auto_research.run_control import RunControl

    class Human:  # the root's parent (step 6a row S): a spawned unit's fresh turn is its spawner's to tell
        def __init__(self):
            self.sent = []

        def notify(self, text):
            self.sent.append(text)

    turn = TurnState()
    control = RunControl()
    human = Human()
    router = SeatRouter(control, human, mirror=False)
    unit = SimpleNamespace(role="reviewer", channel=router, run_control=control)

    async def turn_end(args):
        return await execute_turn_end(lambda: [], args, turn=turn)

    class RaisesOnTheWayOut(Hook):
        async def wrap_tool(self, ctx, run, proceed):
            await proceed(run)
            raise RuntimeError("the result callback broke")

    end = Tool(name=TURN_END_TOOL, description="", execute=turn_end, terminal=True,
               input_schema={"type": "object", "properties": {"summary": {"type": "string"}}})
    hooks = [RaisesOnTheWayOut(), guard_exit.SameBatchRefusal(turn), ParentNotice(unit, turn)]
    coro, _, _ = _loop([_calls((TURN_END_TOOL, {"summary": "s"}))], [end], hooks=hooks)
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(coro)

    (notice,) = human.sent
    assert caught.value.told == "human"
    assert f"after its {TURN_END_TOOL} had been accepted" in notice
    assert "discarded with the failed turn" in notice


def test_role_hooks_give_the_parents_notice_the_loops_turn(tmp_path):
    """Production wiring: the notice in ``role_hooks`` holds the same ``TurnState`` as the exit
    hooks."""
    from auto_research.guard.channel import ParentNotice

    from auto_research.harness.tools import ToolSet
    from tests.seats import no_call_lead

    turn, lead = TurnState(), no_call_lead()
    hooks = loop_hooks.role_hooks(lead, object(), outcome=TurnOutcome(), require_terminal=True,
                                  on_result=None, turn=turn,
                                  door=loop_hooks.role_door(lead, ToolSet(), turn, session={}))
    (notice,) = [h for h in hooks if isinstance(h, ParentNotice)]
    assert notice.turn is turn

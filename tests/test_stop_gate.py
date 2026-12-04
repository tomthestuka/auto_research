"""The run's stop gate (row TT, main's ruling 2026-12-04): once the run's stop is requested, nothing new
starts in any unit: no model request is sent (our loop) or framed (an agent runtime's session is
interrupted at it), and no tool runs (the door answers "not run"), while the stop's steps still close
the children leaf to root before the run task's cancel (``guard.stop``).

The measured failure it closes: the stop's cancel of the run task waits for its steps (``Spawner.close``),
and meanwhile the root's turn ran its tool call and sent its next model request (the oracle's
``test_a_cancel_is_never_contained`` failing on the root's second request). Here a stop step held on an
event (production's ``RunControl.add_stop_step``) stands in for a slow child close, so the window is open
for as long as the test holds it, never for a measured time.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.invariants.drivers import OWN_LEG, SESSION_LEG, open_run

#: A hang guard only: every outcome below is decided by an event, never by elapsed time.
GUARD_S = 120


def _held(rows: list[dict], unit: str) -> bool:
    return any(r["event"] == "unit.stop.held" and r.get("actor") == unit for r in rows)


@pytest.mark.parametrize("leg", [OWN_LEG, SESSION_LEG])
def test_a_stop_during_a_held_child_close_sends_no_second_model_request(leg, tmp_path):
    """The reviewer's first request sends ``/stop`` and calls ``web_fetch``. While the stop's step is
    held: the call is answered not run (no page fetched, no receipt), and no second request is sent
    (our loop) or framed (the session: interrupted at it, recorded after the stop). Released, the turn
    ends cancelled and the run's stop completes."""
    async def go():
        async with open_run(tmp_path, leg=leg) as run:
            release = asyncio.Event()

            async def slow_child_close():
                await release.wait()

            run.control.add_stop_step(slow_child_close)
            unit, model = run.unit("reviewer"), run.models["reviewer"]
            seen: dict = {}

            async def first(sent):
                await run.command("/stop")
                return ("web_fetch", {"url": "https://x.test/p"})

            async def watch():
                async with asyncio.timeout(GUARD_S):
                    while not _held(run.ledger_events(), unit) and len(model.sent) < 3:
                        await asyncio.sleep(0.01)
                seen["calls"], seen["rows"] = len(model.sent), run.ledger_events()
                release.set()

            watcher = asyncio.ensure_future(watch())
            with pytest.raises(asyncio.CancelledError):
                await run.turn("reviewer", [first, ("web_fetch", {"url": "https://x.test/q"}),
                                            ("web_fetch", {"url": "https://x.test/r"})])
            await watcher
            return seen, run.ledger_events(), unit, run.receipts.receipts(kind="web")

    seen, rows, unit, pages = asyncio.run(go())
    mine = [r for r in seen["rows"] if r.get("actor") == unit]
    assert _held(seen["rows"], unit), "the reviewer never held at the stop"
    results = [r["data"] for r in mine if r["event"].endswith(".tool_result") and r["data"].get("tool") == "web_fetch"]
    # Every call that reached the door was answered not run (on our loop the call always reaches it; a
    # session interrupted at its request may never send it), and no page was fetched.
    assert all("not run: the run is stopping" in d.get("text", "") for d in results), results
    assert results or leg == SESSION_LEG, "the loop's call never reached the door"
    assert pages == [], "a page was fetched after the stop"
    model_turns = [r for r in mine if r["event"].endswith(".model_turn")]
    if leg == OWN_LEG:
        assert seen["calls"] == 1, "a model request was sent after the stop"
        assert len(model_turns) == 1
    else:
        # The runtime samples on its own: the request whose sampling sent the stop is read by the driver
        # after it, so it is never framed (no model_turn), recorded after the stop, its call not run, and
        # the session is interrupted there (no further request).
        after = [r for r in mine if r["event"].endswith(".after_stop")]
        assert seen["calls"] == 1 and not model_turns and len(after) == 1, (seen["calls"], model_turns, after)
        assert after[0]["data"]["tools"] == ["web_fetch"]


def test_the_door_runs_no_call_once_a_stop_is_requested():
    """``guard.server.Door``: a call arriving once the run's stop is requested is answered not run and
    reaches no tool, ``turn_end`` included; before it, the same call runs."""
    from auto_research.guard.server import Door
    from auto_research.guard.stop import StopGate
    from auto_research.guard.turn import TurnState
    from auto_research.harness.tools import Tool, ToolOutcome, ToolSet
    from auto_research.run_control import RunControl

    ran: list[str] = []

    async def probe(arguments):
        ran.append(arguments.get("x", ""))
        return ToolOutcome(text="ran")

    async def turn_end(arguments):
        ran.append("turn_end")
        return ToolOutcome(text="Turn ended.")

    schema = {"type": "object", "properties": {"x": {"type": "string"}}}
    tools = ToolSet([Tool(name="probe", description="d", input_schema=schema, execute=probe),
                     Tool(name="turn_end", description="end", input_schema=schema, execute=turn_end,
                          terminal=True)])
    control = RunControl()
    door = Door(tools, TurnState(), store=lambda: None, session={}, gate=StopGate(control))

    async def go():
        before = (await door.call("probe", {"x": "1"}, "c1"))[1]
        control.request_stop("test")
        after = (await door.call("probe", {"x": "2"}, "c2"))[1]
        ending = (await door.call("turn_end", {}, "c3"))[1]
        return before, after, ending

    before, after, ending = asyncio.run(go())
    assert before.text == "ran" and not before.is_error
    for refused, name in ((after, "probe"), (ending, "turn_end")):
        assert refused.is_error and refused.text == f"{name} was not run: the run is stopping.", refused
    assert ran == ["1"]


def test_a_task_the_stop_never_cancels_ends_cancelled_once_the_stop_steps_end():
    """``StopGate.hold``: with no stop it returns; with one, a task the stop's cancel never reaches
    (not the run task, no child of it) waits for the stop's steps, then ends cancelled; the hold is
    recorded once."""
    from auto_research.guard.stop import HELD_EVENT, StopGate
    from auto_research.run_control import RunControl

    lines: list[str] = []

    async def record(event, summary, data):
        lines.append(event)

    async def go():
        control = RunControl()
        gate = StopGate(control, record)
        await gate.hold()  # no stop: at once
        release = asyncio.Event()
        stepped: list[str] = []

        async def step():
            await release.wait()
            stepped.append("closed")

        control.add_stop_step(step)
        control.register_run_task(asyncio.ensure_future(asyncio.Event().wait()))  # the run task, elsewhere
        assert control.interrupt("test")
        waiting = asyncio.ensure_future(gate.hold())
        again = asyncio.ensure_future(gate.hold())  # a second hold of the same unit: no second line
        await asyncio.sleep(0.05)
        assert not waiting.done() and not again.done(), "a hold returned while the stop's step was held"
        release.set()
        for held in (waiting, again):
            with pytest.raises(asyncio.CancelledError):
                await held
        return stepped

    assert asyncio.run(go()) == ["closed"] and lines == [HELD_EVENT]


def test_the_loop_holds_before_its_hooks_so_a_compaction_fork_sends_no_request_after_the_stop():
    """Review TT 1: a hook's ``before_turn`` may fork on the unit's model (``harness.context``'s
    compaction); the loop's gate holds at the top of each iteration, before the caps check and the hooks,
    so once the stop is requested (here during the iteration's tool call) neither the hook nor a second
    model call runs."""
    from auto_research.harness.loop import Hook, run_loop
    from auto_research.harness.tools import Tool, ToolOutcome, ToolSet
    from auto_research.models.types import ModelHandle, ModelMessage, ModelResponse, RoleModelConfig, ToolCall
    from tests.doubles import RecordingLoopHost

    class Gate:  # the duck-typed gate the harness reads (guard.stop.StopGate's hold)
        def __init__(self):
            self.stopping = False

        async def hold(self):
            if self.stopping:
                raise asyncio.CancelledError("the run is stopping")

    class Provider:  # the network
        def __init__(self):
            self.calls = 0

        async def call(self, messages, config, **kwargs):
            self.calls += 1
            return ModelResponse(stop="tool_use", tool_calls=[ToolCall(id=f"c{self.calls}", name="probe",
                                                                       arguments={})])

    class Forking(Hook):  # stands where a compaction would fork on the model, at the iteration's top
        def __init__(self):
            self.tops = 0

        async def before_turn(self, ctx):
            self.tops += 1

    gate, provider, hook = Gate(), Provider(), Forking()

    async def probe(arguments):
        gate.stopping = True  # the stop arrives while the call runs
        return ToolOutcome(text="probed")

    tools = ToolSet([Tool(name="probe", description="p", input_schema={"type": "object", "properties": {}},
                          execute=probe)])
    model = ModelHandle(role="t", provider=provider,
                        config=RoleModelConfig(name="fake", provider="anthropic", model="fake"))

    async def go():
        await run_loop(model=model, messages=[ModelMessage(role="user", content="the task")], tools=tools,
                       host=RecordingLoopHost(), action="act", turn_id="t1", cap=5, hooks=[hook], gate=gate)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(go())
    assert provider.calls == 1 and hook.tops == 1, (provider.calls, hook.tops)

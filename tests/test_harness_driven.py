"""A unit turn driven over another agent runtime's events (Phase 3 step 3, DR1): ``harness.driven``.

Driven through ``DrivenTurn.run`` with the guard's own exit state and rules (``guard.turn.TurnState``,
``guard.exit``, ``guard.report.execute_turn_end``) and the production exit hooks
(``SameBatchRefusal``, ``TerminalRequired``). Two things stand in for what lies outside the driver:
the agent runtime (:class:`_Runtime`: a script of model requests, run as an SDK runs its loop) and the
door's dispatch (:class:`_Door`: ``guard.exit.refusal``, then the tool, the countdown the turn hands
it; row TS builds the real door, row DR4 drives this through it). Quick tier.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest

from auto_research.guard import exit as guard_exit
from auto_research.guard.report import execute_turn_end
from auto_research.guard.turn import TurnState
from auto_research.harness.driven import DrivenTurn
from auto_research.harness.loop import (
    HarnessFault,
    Hook,
    Injection,
    ModelCallFailed,
    ReactBudgetExhausted,
)
from auto_research.harness.runtime import (
    RUNTIME_TOOL_CALL_EVENT,
    RUNTIME_TOOL_RESULT_EVENT,
    Failed,
    Request,
    Stopped,
    TextSampled,
    ToolResult,
)
from auto_research.harness.tools import Tool, ToolOutcome, ToolSet
from auto_research.models.types import ModelMessage, ModelResponse, ToolCall
from tests.doubles import RecordingLoopHost

END = "turn_end"
WORK = "work"
FREE = "peek"
READ = "read"
LONG_ANSWER = "I have looked at everything and I am confident in the result I found."


@dataclass
class Stop:
    """A request with no tool call, then the runtime's stop."""

    stop: str = "end_turn"
    content: str = LONG_ANSWER
    sample: bool = True


@dataclass
class Fail:
    cause: BaseException
    provider: str | None = None


@dataclass
class Calls:
    """One request with these calls (``(name, arguments)``; a name the door does not serve is the
    runtime's own tool); ``sample`` emits ``TextSampled`` for every pending steer before it."""

    calls: list[tuple[str, dict]] = field(default_factory=list)
    sample: bool = True
    #: The door calls run together, as a runtime runs read-only tools in parallel.
    parallel: bool = False


class _Door:
    """The door's dispatch as the agent sees it: the exit rule, then the tool, the countdown."""

    def __init__(self, tools: ToolSet, turn: TurnState) -> None:
        self.tools, self.turn = tools, turn
        self.driven: DrivenTurn | None = None
        self.ran: list[str] = []

    async def __call__(self, name: str, arguments: dict, call_id: str) -> ToolOutcome:
        refused = guard_exit.refusal(self.turn, name)
        if refused is not None:
            return refused
        tool = self.tools.snapshot().get(name)
        self.ran.append(name)
        if tool.terminal:
            outcome = await tool.execute(arguments)
        else:
            with self.turn.running():
                outcome = await tool.execute(arguments)
        if self.driven is not None:  # as the session's door hands a result to the turn
            outcome.text += self.driven.result_suffix()
            self.driven.door_result(call_id, name, outcome)
            self.driven.poke()
        return outcome


class _Runtime:
    """An agent runtime over a script of requests: each request's door calls go to the door, its
    own tools answer in place; one SDK turn per ``send``; ``interrupt`` stops it between steps."""

    name = "stub"

    def __init__(self, script: list[Any], door: _Door, *, stop_hook: bool = False,
                 keeps_unsampled: bool = False, eager: bool = False) -> None:
        self.script, self.door = list(script), door
        self.stop_hook, self.keeps_unsampled, self.eager = stop_hook, keeps_unsampled, eager
        self.events: asyncio.Queue = asyncio.Queue()
        self.sent: list[str] = []
        self.steers: list[str] = []
        self.requests = 0
        self.interrupts = 0
        self.on_stop = None
        self._turn: asyncio.Task | None = None
        self._stop = False
        self._unsampled: list[str] = []

    async def send(self, message: ModelMessage) -> None:
        self.sent.append(message.content)
        self._stop = False
        self._turn = asyncio.ensure_future(self._run())

    async def steer(self, text: str, *, figures=()) -> str | None:
        if self._turn is None or self._turn.done():
            return None
        self.steers.append(text)
        token = f"s{len(self.steers)}"
        self._unsampled.append(token)
        return token

    async def interrupt(self) -> None:
        if self._turn is None or self._turn.done():
            return  # no turn running: nothing happens, nothing is emitted
        self.interrupts += 1
        self._stop = True

    async def next_event(self):
        return await self.events.get()

    async def _settle(self) -> None:
        # An SDK's request and a tool's run take time: the driver reads each event (and wakes on a
        # poke) before the runtime takes its next step, as it does against a real model. An eager
        # runtime takes its next step at once (the Claude CLI starts the next request as soon as a
        # result is back).
        for _ in range(0 if self.eager else 50):
            await asyncio.sleep(0)

    async def _run(self) -> None:
        while True:
            await self._settle()
            if self._stop:
                self.events.put_nowait(Stopped(stop="end_turn", interrupted=True))
                return
            if not self.script:  # the test's script ran out: the turn fails loudly, never hangs
                if self.eager:  # an eager runtime past its acceptance simply stops
                    self.events.put_nowait(Stopped(stop="end_turn"))
                else:
                    self.events.put_nowait(Failed(AssertionError("the runtime's script ran out")))
                return
            item = self.script.pop(0)
            if isinstance(item, Fail):
                self.events.put_nowait(Failed(item.cause, item.provider))
                return
            sample = item.sample
            if sample:
                for token in self._unsampled:
                    self.events.put_nowait(TextSampled(token))
                self._unsampled = []
            self.requests += 1
            if isinstance(item, Stop):
                self.events.put_nowait(Request(ModelResponse(stop=item.stop, content=item.content)))
                await self._settle()
                if self.stop_hook and self.on_stop is not None:
                    reason = await self.on_stop(item.stop, item.content)
                    if reason is not None:
                        continue
                self.events.put_nowait(Stopped(stop=item.stop, content=item.content))
                return
            calls = [ToolCall(id=f"c{self.requests}_{i}", name=n, arguments=a)
                     for i, (n, a) in enumerate(item.calls)]
            self.events.put_nowait(Request(ModelResponse(stop="tool_use", tool_calls=calls)))
            await self._settle()
            served = set(self.door.tools.snapshot().names())
            if item.parallel:
                await asyncio.gather(*(self.door(c.name, dict(c.arguments), c.id) for c in calls))
                continue
            for call in calls:
                if call.name in served:  # the door hands its result to the turn itself
                    await self.door(call.name, dict(call.arguments), call.id)
                else:
                    self.events.put_nowait(ToolResult(call.id, call.name, f"{call.name} output", False))
                await self._settle()


def _tools(turn: TurnState, problems: list[str] | None = None) -> ToolSet:
    async def work(args):
        return ToolOutcome(text="worked")

    async def end(args):
        return await execute_turn_end(lambda: list(problems or []), args, turn=turn)

    async def read(args):
        # The first file is slow: parallel reads return out of order.
        for _ in range(200 if args.get("path") == "slow" else 0):
            await asyncio.sleep(0)
        return ToolOutcome(text=f"contents of {args.get('path')}")

    schema = {"type": "object", "properties": {"summary": {"type": "string"}}}
    return ToolSet([
        Tool(name=READ, description="", execute=read, read_only=True,
             input_schema={"type": "object", "properties": {"path": {"type": "string"}}}),
        Tool(name=WORK, description="", input_schema={"type": "object", "properties": {}}, execute=work),
        Tool(name=FREE, description="", input_schema={"type": "object", "properties": {}}, execute=work,
             free=True),
        Tool(name=END, description="", input_schema=schema, execute=end, terminal=True),
    ])


class _Texts(Hook):
    """Hands over ``texts`` at the first drain; keeps what is handed back."""

    def __init__(self, texts: list[str]) -> None:
        self.texts, self.back, self.shown = list(texts), [], []

    async def inject(self, ctx, *, boundary):
        out = [Injection("message", t, item=t) for t in self.texts]
        self.texts = []
        return out

    def delivered(self, ctx, items):
        self.shown.extend(i.item for i in items)

    def requeue(self, ctx, items):
        self.back.extend((i.item, i.in_conversation) for i in items)
        self.shown_back = [i.item for i in items if i.shown]
        return len(items)


def _driven(script, *, hooks=(), cap=5, grace=1, absolute_cap=None, stop_hook=False,
            keeps_unsampled=False, problems=None, require_terminal=True, eager=False, host=None):
    turn = TurnState()
    tools = _tools(turn, problems)
    door = _Door(tools, turn)
    runtime = _Runtime(script, door, stop_hook=stop_hook, keeps_unsampled=keeps_unsampled,
                       eager=eager)
    host = host or RecordingLoopHost()
    exit_hooks = [guard_exit.SameBatchRefusal(turn)]
    if require_terminal:
        exit_hooks.append(guard_exit.TerminalRequired(turn))
    driven = DrivenTurn(
        runtime=runtime, opening=ModelMessage(role="user", content="the task"),
        messages=[ModelMessage(role="user", content="the task")], tools=tools, host=host,
        action="act", turn_id="t1", cap=cap, absolute_cap=absolute_cap, grace_rounds=grace,
        hooks=[*hooks, *exit_hooks],
        accepted=lambda: turn.accepted, close=turn.close,
    )
    door.driven = driven
    runtime.on_stop = driven.stop_decision
    turn.on_accept = driven.accepted_now  # as the session driver wires the guard's acceptance
    return driven, runtime, host, turn, door


def _run(driven):
    return asyncio.run(asyncio.wait_for(driven.run(), 10))


# ── filing ─────────────────────────────────────────────────────────────────────────────────


def test_an_accepted_turn_end_files_and_the_runtime_is_interrupted_at_once():
    """Ruling C6: the door's ``turn_end`` result is the last thing the runtime sees; the driver
    interrupts it at once, and the interrupted stop files the turn (a stop, never a failure)."""
    driven, runtime, host, turn, _ = _driven([
        Calls([(WORK, {})]), Calls([(END, {"summary": "s"})]),
        Calls([(WORK, {})]),  # never requested: the runtime is interrupted first
    ])
    result = _run(driven)

    assert result.terminal_call == (END, {"summary": "s"})
    assert runtime.interrupts == 1 and runtime.requests == 2 and len(runtime.script) == 1
    assert host.kinds()[-1] == "filed" and "no_report" not in host.kinds()
    (filed,) = host.named("filed")
    assert filed["form"] == END and filed["budget_used"] == 2
    assert turn.accepted is not None and turn.closed is None


def test_the_runtimes_own_tools_are_logged_and_spend_budget():
    """Ruling R3: a call to one of the runtime's own tools is a log under its own kinds, never a
    ``tool_call``; it spends budget (only declared free tools are free)."""
    driven, _, host, _, door = _driven([
        Calls([("Bash", {"command": "ls"})]), Calls([(FREE, {})]), Calls([(END, {"summary": "s"})]),
    ])
    _run(driven)

    (call,) = host.named(RUNTIME_TOOL_CALL_EVENT)
    (result,) = host.named(RUNTIME_TOOL_RESULT_EVENT)
    assert call["tool"] == "Bash" and call["args"] == '{"command": "ls"}'
    assert result["text"] == "Bash output" and not result["is_error"]
    assert "tool_call" not in host.kinds() and door.ran == [FREE, END]
    assert host.named("filed")[0]["budget_used"] == 2  # Bash and turn_end; peek is free


# ── stops ──────────────────────────────────────────────────────────────────────────────────


def test_a_stop_without_turn_end_is_nudged_by_a_new_turn_on_a_runtime_without_a_stop_hook():
    driven, runtime, host, _, _ = _driven([Stop(), Calls([(END, {"summary": "s"})])])
    _run(driven)

    assert runtime.sent == ["the task", guard_exit.TERMINAL_REQUIRED_NUDGE]
    (silent,) = host.named("silent_turn")
    assert silent["continued"] is True and silent["stop"] == "end_turn"
    assert host.named("nudge")[0]["message"] == guard_exit.TERMINAL_REQUIRED_NUDGE
    assert host.kinds()[-1] == "filed"


def test_a_stop_hook_runtime_is_nudged_inside_its_turn():
    driven, runtime, host, _, _ = _driven([Stop(), Calls([(END, {"summary": "s"})])], stop_hook=True)
    _run(driven)

    assert runtime.sent == ["the task"]  # no second SDK turn: the hook blocked the stop
    assert host.named("nudge")[0]["message"] == guard_exit.TERMINAL_REQUIRED_NUDGE
    assert host.kinds()[-1] == "filed"


def test_a_refusal_ends_the_turn_unfiled():
    driven, runtime, host, _, _ = _driven([Stop(stop="refusal", content="")])
    result = _run(driven)

    assert result.terminal_call is None and runtime.sent == ["the task"]
    assert host.named("silent_turn")[0]["continued"] is False
    assert host.kinds()[-1] == "no_report"


def test_a_blocked_stop_is_bounded_by_the_ceiling_then_the_grace_window():
    """A model that never files is nudged until the absolute ceiling, whose grace window then
    ends the turn as the budget's honest failure (§2b)."""
    driven, _, host, turn, _ = _driven([Stop()] * 10, cap=5, absolute_cap=3, grace=1)
    with pytest.raises(ReactBudgetExhausted):
        _run(driven)
    assert "grace_opened" in host.kinds() and "grace_exhausted" in host.kinds()
    assert host.kinds()[-1] == "no_report" and turn.closed == "exhausted"


# ── budget and grace ───────────────────────────────────────────────────────────────────────


def test_a_spent_budget_opens_grace_by_a_steer_counts_down_on_the_doors_results_then_fails():
    driven, runtime, host, turn, _ = _driven([Calls([(WORK, {})])] * 6, cap=2, grace=1)
    with pytest.raises(ReactBudgetExhausted):
        _run(driven)

    assert len(runtime.steers) == 1 and runtime.steers[0].startswith("You have run out of rounds")
    assert host.named("grace")[0]["message"] == runtime.steers[0]
    grace_kinds = [k for k in host.kinds() if k in ("grace_opened", "grace_exhausted", "no_report")]
    assert grace_kinds == ["grace_opened", "grace_exhausted", "no_report"]
    assert turn.closed == "exhausted" and runtime.interrupts == 1
    # The decided end and an acceptance exclude each other (C4): a turn_end now reaching the door
    # is refused.
    assert guard_exit.CLOSED in guard_exit.refusal(turn, END).text
    results = [m for m in driven.ctx.messages if getattr(m, "role", None) == "tool"]
    assert results and "grace round(s) left" in results[-1].results[-1].content


def test_a_turn_end_in_the_last_grace_request_files():
    driven, _, host, turn, _ = _driven([Calls([(WORK, {})]), Calls([(WORK, {})]),
                                        Calls([(END, {"summary": "s"})])], cap=2, grace=1)
    result = _run(driven)
    assert result.terminal_call is not None and host.kinds()[-1] == "filed"
    assert "grace_exhausted" not in host.kinds() and turn.closed is None


# ── failures ───────────────────────────────────────────────────────────────────────────────


def test_a_provider_error_is_the_units_model_call_failed():
    error = RuntimeError("401 unauthorized")
    error.status_code = 401
    driven, _, host, turn, _ = _driven([Calls([(WORK, {})]), Fail(error, provider="anthropic")])
    with pytest.raises(ModelCallFailed) as caught:
        _run(driven)
    assert caught.value.account_wide and caught.value.cause is error
    assert [k for k in host.kinds() if k in ("model_call_failed", "no_report")] == [
        "model_call_failed", "no_report"]
    assert turn.closed == "failed"


def test_a_runtime_crash_is_the_units_harness_fault():
    driven, _, host, turn, _ = _driven([Fail(OSError("the CLI exited"))])
    with pytest.raises(HarnessFault) as caught:
        _run(driven)
    assert isinstance(caught.value.cause, OSError) and turn.closed == "failed"
    assert host.named("harness_fault")[0]["error_type"] == "OSError"


def test_a_door_fault_ends_the_turn_never_shown_to_the_model():
    """Ruling C8: the door hands its fault to the turn, which interrupts the runtime and ends as
    the unit's ``HarnessFault`` naming the call."""
    driven, runtime, host, turn, _ = _driven([Calls([(WORK, {})]), Calls([(WORK, {})])] * 3)

    async def go():
        task = asyncio.ensure_future(driven.run())
        while runtime.requests < 1:
            await asyncio.sleep(0)
        driven.fault(KeyError("receipt store"), tool=WORK, call_id="c1_0")
        return await task

    with pytest.raises(HarnessFault) as caught:
        asyncio.run(go())
    assert caught.value.tool == WORK and runtime.interrupts == 1 and turn.closed == "failed"
    assert host.named("harness_fault")[0]["tool_call_id"] == "c1_0"


def test_a_cancel_stops_the_runtime_and_passes_with_no_end_record():
    driven, runtime, host, turn, _ = _driven([Calls([(WORK, {})])] * 50, cap=40)

    async def go():
        task = asyncio.ensure_future(driven.run())
        while runtime.requests < 2:
            await asyncio.sleep(0)
        task.cancel()
        await task

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(go())
    assert runtime.interrupts == 1 and turn.closed == "stopped"
    assert not {"filed", "no_report", "harness_fault"} & set(host.kinds())


# ── texts (E13) ────────────────────────────────────────────────────────────────────────────


def test_a_text_is_steered_into_the_turn_and_recorded_shown_once():
    source = _Texts(["hello"])
    driven, runtime, host, _, _ = _driven([Calls([(WORK, {})]), Calls([(END, {"summary": "s"})])],
                                          hooks=[source])
    _run(driven)
    assert runtime.steers == ["hello"] and source.shown == ["hello"] and source.back == []
    assert [d["message"] for d in host.named("message")] == ["hello"]


@pytest.mark.parametrize("keeps", [True, False])
def test_a_text_no_request_read_before_the_acceptance_is_handed_back(keeps):
    """E13: steered, never read before ``turn_end`` was accepted: handed back to its source, marked
    ``in_conversation`` when the runtime keeps it in its history (the next turn points to it)."""
    source = _Texts(["late"])
    driven, runtime, _, _, _ = _driven([Calls([(WORK, {})], sample=False),
                                        Calls([(END, {"summary": "s"})], sample=False)],
                                       hooks=[source], keeps_unsampled=keeps)
    _run(driven)
    assert runtime.steers == ["late"] and source.back == [("late", keeps)]


def test_no_text_is_steered_after_the_acceptance():
    source = _Texts([])
    driven, runtime, _, turn, _ = _driven([Calls([(END, {"summary": "s"})])], hooks=[source])
    turn_accept = turn.accept

    def accept(name, arguments, lock=None):
        turn_accept(name, arguments, lock)
        source.texts = ["after"]

    turn.accept = accept
    _run(driven)
    assert runtime.steers == [] and source.back == [("after", False)]


# ── review fixes (F1-F6) ───────────────────────────────────────────────────────────────────


def test_an_eager_runtimes_request_after_the_acceptance_counts_for_nothing():
    """F2: the runtime starts its next request at once; the acceptance itself interrupts it, and a
    request it still makes is recorded as ``after_accept`` only: no budget, no iteration, no
    ``model_turn``, its call refused, and no call left without a result in the shadow."""
    driven, runtime, host, _, door = _driven(
        [Calls([(WORK, {})]), Calls([(END, {"summary": "s"})]), Calls([(WORK, {})])], eager=True)
    result = _run(driven)

    assert result.terminal_call == (END, {"summary": "s"}) and runtime.requests == 3
    (after,) = host.named("after_accept")
    assert after["tools"] == [WORK] and door.ran == [WORK, END]
    (filed,) = host.named("filed")
    assert filed["budget_used"] == 2 and filed["iteration"] == 2
    assert len(host.named("model_turn")) == 2
    calls = [c.id for m in result.messages if isinstance(m, ModelResponse) for c in m.tool_calls]
    answered = [p.tool_call_id for m in result.messages if getattr(m, "role", None) == "tool"
                for p in m.results]
    assert calls == answered == ["c1_0", "c2_0"]


def test_a_text_read_only_after_the_acceptance_is_handed_back_even_if_turn_end_comes_again():
    """F1 (the reviewer's probe): the acceptance's request is fixed once; a refused ``turn_end`` in a
    later request never moves it, so a text read only there is handed back. F3: as a pointer on
    every runtime, since it is in the runtime's history."""
    for keeps in (False, True):
        source = _Texts(["please also check X"])
        driven, runtime, host, _, _ = _driven(
            [Calls([(WORK, {})], sample=False), Calls([(END, {"summary": "s"})], sample=False),
             Calls([(WORK, {}), (END, {"summary": "again"})], sample=True)],
            hooks=[source], eager=True, keeps_unsampled=keeps)
        _run(driven)
        assert host.kinds()[-1] == "filed"
        assert source.back == [("please also check X", True)], keeps
        assert source.shown_back == ["please also check X"]


def test_a_text_read_by_the_acceptances_own_request_is_answered():
    source = _Texts(["hi"])
    driven, _, _, _, _ = _driven([Calls([(WORK, {})], sample=False),
                                  Calls([(END, {"summary": "s"})], sample=True)], hooks=[source])
    _run(driven)
    assert source.back == []


def test_an_unfiled_turn_hands_a_shown_text_back_marked_shown_and_closes_the_turn():
    """F3: a shown text handed back is marked ``shown`` (its source notes it once); an unfiled end
    closes the guard's turn, so a call arriving after it is refused."""
    source = _Texts(["late"])
    driven, _, host, turn, _ = _driven([Calls([(WORK, {})], sample=False),
                                        Stop(stop="refusal", content="", sample=False)],
                                       hooks=[source])
    _run(driven)
    assert host.kinds()[-1] == "no_report"
    assert source.back == [("late", False)] and source.shown_back == ["late"]
    assert turn.closed == "unfiled" and guard_exit.CLOSED in guard_exit.refusal(turn, END).text


def test_the_grace_countdown_matches_our_loop_with_two_grace_rounds():
    """F4: cap 2, grace 2: each request's results carry our loop's countdown for that request,
    taken from a run of the loop itself on the same script."""
    from auto_research.harness.loop import run_loop
    from tests.test_harness_loop import _calls, _handle
    from tests.doubles import RecordingLoopHost as LoopHost

    turn = TurnState()
    model, _ = _handle([_calls((WORK, {}))] * 6)
    messages = [ModelMessage(role="user", content="the task")]

    async def loop_turn():
        with pytest.raises(ReactBudgetExhausted):
            await run_loop(model=model, messages=messages, tools=_tools(turn), host=LoopHost(),
                           action="act", turn_id="t1", cap=2, grace_rounds=2)

    asyncio.run(loop_turn())
    loop = [m.results[0].content for m in messages if getattr(m, "role", None) == "tool"]
    driven, _, _, _, _ = _driven([Calls([(WORK, {})])] * 6, cap=2, grace=2)
    with pytest.raises(ReactBudgetExhausted):
        _run(driven)
    ours = [m.results[0].content for m in driven.ctx.messages if getattr(m, "role", None) == "tool"]
    assert len(loop) == 4 and "1 grace round(s) left" in loop[2]
    assert ours == loop


def test_a_spent_window_never_records_an_accepted_turn_as_exhausted():
    """F6: with no grace window the ceiling's records await before the end is decided; an
    acceptance landing there wins: the turn files, nothing records it exhausted."""
    class Accepting(RecordingLoopHost):
        turn = None

        async def record(self, kind, *, level, summary, data=None):
            await super().record(kind, level=level, summary=summary, data=data)
            if kind == "grace_opened" and self.turn.accepted is None:
                self.turn.accept(END, {"summary": "in the gap"})

    host = Accepting()
    driven, _, _, turn, _ = _driven([Calls([(FREE, {})])] * 6, cap=5, absolute_cap=3, grace=0,
                                    host=host)
    host.turn = turn
    result = _run(driven)
    assert result.terminal_call == (END, {"summary": "in the gap"})
    assert "grace_exhausted" not in host.kinds() and host.kinds()[-1] == "filed"
    assert turn.closed is None


def test_parallel_calls_of_one_tool_keep_their_own_results_whatever_order_they_return_in():
    """The door's results are keyed by the call id the door used (TS re-review): two parallel calls
    of one tool returning out of order are each answered with their own result in the turn's
    transcript (the kept turn, compaction and a resume read it)."""
    driven, _, _, _, _ = _driven([Calls([(READ, {"path": "slow"}), (READ, {"path": "fast"})],
                                        parallel=True),
                                  Calls([(END, {"summary": "s"})])])
    result = _run(driven)
    (first,) = [m for m in result.messages if getattr(m, "role", None) == "tool"][:1]
    assert [(p.tool_call_id, p.content) for p in first.results] == [
        ("c1_0", "contents of slow"), ("c1_1", "contents of fast")]


def test_a_text_no_sdk_turn_takes_is_never_recorded_shown_and_goes_back_unshown():
    """DR3 review F5: a steer the runtime does not take writes no line; the text stays queued and
    is handed back as never shown (its source shows it in full later)."""
    source = _Texts(["not taken"])
    driven, runtime, host, _, _ = _driven([Calls([(WORK, {})]), Calls([(END, {"summary": "s"})])],
                                          hooks=[source])

    async def refuse(text, *, figures=()):
        return None

    runtime.steer = refuse
    _run(driven)
    assert host.named("message") == []
    assert source.back == [("not taken", False)] and source.shown_back == []


def test_a_resumes_opening_text_whose_send_fails_is_handed_back():
    """A resumed turn opens on the text it was woken for; a send that raises (the runtime's fault)
    leaves that text with the rest, handed back to its source, never lost."""
    source = _Texts(["wake"])
    driven, runtime, host, _, _ = _driven([], hooks=[source])
    driven.opening = None

    async def broken(message):
        raise OSError("the session's pipe is gone")

    runtime.send = broken
    with pytest.raises(HarnessFault):
        _run(driven)
    assert source.back == [("wake", False)] and host.named("message") == []


# ── row AO review: drains, the caps check, late door results ────────────────────────────────


class _FailsOnInterrupt(_Runtime):
    """A runtime whose interrupted turn ends ``Failed`` (its own cleanup raised), never ``Stopped``."""

    async def _run(self) -> None:
        while True:
            await self._settle()
            if self._stop:
                self.events.put_nowait(Failed(RuntimeError("cleanup failed")))
                return
            item = self.script.pop(0)
            self.requests += 1
            calls = [ToolCall(id=f"c{self.requests}_{i}", name=n, arguments=a)
                     for i, (n, a) in enumerate(item.calls)]
            self.events.put_nowait(Request(ModelResponse(stop="tool_use", tool_calls=calls)))
            await self._settle()
            for call in calls:
                await self.door(call.name, dict(call.arguments), call.id)
                await self._settle()


def test_a_runtime_that_fails_after_the_interrupt_ends_the_drain():
    """A cancel interrupts the runtime and reads on to its end: a ``Failed`` ends it as a
    ``Stopped`` does, at once (it used to wait out ``INTERRUPT_TIMEOUT_S``)."""
    driven, runtime, _, turn, door = _driven([Calls([(WORK, {})])] * 50, cap=40)
    failing = _FailsOnInterrupt(list(runtime.script), door)
    driven.runtime = failing

    async def go():
        task = asyncio.ensure_future(driven.run())
        while failing.requests < 2:
            await asyncio.sleep(0)
        task.cancel()
        await asyncio.wait_for(asyncio.shield(task), 5)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(go())
    assert turn.closed == "stopped" and not driven._in_flight


class _ResultsLate(_Runtime):
    """A runtime whose own tools' results come only after its next request (a call still running
    when the model is sampled again): the caps check then runs on that next request."""

    async def _run(self) -> None:
        while self.script:
            await self._settle()
            item = self.script.pop(0)
            self.requests += 1
            calls = [ToolCall(id=f"c{self.requests}_{i}", name=n, arguments=a)
                     for i, (n, a) in enumerate(item.calls)]
            self.events.put_nowait(Request(ModelResponse(stop="tool_use", tool_calls=calls)))
        self.events.put_nowait(Stopped(stop="end_turn"))


def test_the_runtimes_own_call_is_logged_even_when_the_caps_check_ends_the_turn_on_its_request():
    """The caps check owed since a request runs when the next one arrives, and ends the turn there:
    the runtime's own call in that request (already running) is still logged."""
    driven, runtime, host, _, door = _driven([], cap=1, grace=0)
    driven.runtime = _ResultsLate([Calls([("Bash", {"command": "first"})]),
                                   Calls([("Bash", {"command": "second"})])], door)
    with pytest.raises(ReactBudgetExhausted):
        _run(driven)
    assert [c["args"] for c in host.named(RUNTIME_TOOL_CALL_EVENT)] == [
        '{"command": "first"}', '{"command": "second"}']


def test_a_late_result_of_an_earlier_call_never_answers_the_current_one():
    """``door_result``'s fallback by name serves only an id the door minted (the runtime named
    none); a late result under an id an earlier request issued answers nothing."""
    from auto_research.models.types import ToolResultPart

    driven, _, _, _, _ = _driven([])
    driven._issued = {"c1_0", "c2_0"}
    driven._calls = [ToolCall(id="c2_0", name=READ, arguments={})]
    driven.door_result("c1_0", READ, ToolOutcome(text="late"))
    assert driven._results == {}
    driven.door_result("door_ab12_1", READ, ToolOutcome(text="minted"))
    assert driven._results == {"c2_0": ToolResultPart(tool_call_id="c2_0", name=READ, content="minted")}

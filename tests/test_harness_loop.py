"""The harness loop (``auto_research.harness.loop``, Phase 3 step 1 A2), driven through
``run_loop`` with a scripted provider beneath a real ``ModelHandle`` (only the provider network is
faked) and real ``Tool``s / ``ToolSet``s. The host is the ledger seam: it records what the loop
writes. The roles' wiring of the same loop is exercised by ``tests/invariants``.
"""

from __future__ import annotations

import asyncio

import pytest

from auto_research.harness.loop import (
    NO_SUCH_TOOL,
    UNDECLARED_ARGUMENT,
    HarnessFault,
    Hook,
    Injection,
    ModelCallFailed,
    ReactBudgetExhausted,
    UnitTurnFailed,
    run_loop,
)
from auto_research.harness.tools import Tool, ToolOutcome, ToolSet
from auto_research.models.types import (
    ModelHandle,
    ModelMessage,
    ModelResponse,
    RoleModelConfig,
    ToolCall,
    ToolResultMessage,
)

END = "finish"


class _Provider:
    """The network: answers each model call from a script (a response, or an exception to raise),
    and keeps what each call was sent."""

    def __init__(self, script):
        self.script = list(script)
        self.sent: list[dict] = []

    async def call(self, messages, config, **kwargs):
        self.sent.append({"messages": list(messages), "tools": [t["name"] for t in kwargs["tools"]]})
        if not self.script:
            raise AssertionError("a model call past the end of the script")
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _handle(script) -> tuple[ModelHandle, _Provider]:
    provider = _Provider(script)
    return ModelHandle(role="t", provider=provider,
                       config=RoleModelConfig(name="fake", provider="anthropic", model="fake")), provider


def _calls(*calls) -> ModelResponse:
    return ModelResponse(stop="tool_use", tool_calls=[
        ToolCall(id=f"c{i}-{name}", name=name, arguments=dict(args)) for i, (name, args) in enumerate(calls)
    ])


class _Host:
    label = "tester"
    agent = "tester_0"

    def __init__(self):
        self.events: list[tuple[str, int, dict]] = []

    async def record(self, kind, *, level, summary, data=None):
        self.events.append((kind, level, dict(data or {})))

    def part(self, kind, **extra):
        return {"history": {"part": kind, **{k: v for k, v in extra.items() if k not in ("figures", "documents")}}}

    async def model_turn(self, response, iteration, *, in_history, definitions):
        self.events.append(("model_turn", 9, {"in_history": in_history, "tools": [d["name"] for d in definitions]}))

    def kinds(self):
        return [k for k, _, _ in self.events]

    def named(self, kind):
        return [d for k, _, d in self.events if k == kind]


def _tool(name, run=None, *, properties=None, **flags) -> Tool:
    async def default(args):
        return ToolOutcome(text=f"{name} ok")
    return Tool(name=name, description=name,
                input_schema={"type": "object", "properties": properties or {}},
                execute=run or default, **flags)


def _loop(script, tools, *, hooks=(), cap=5, **kwargs):
    model, provider = _handle(script)
    host = _Host()
    messages = [ModelMessage(role="user", content="the task")]
    coro = run_loop(model=model, messages=messages, tools=ToolSet(tools), host=host, action="act",
                    turn_id="t1", cap=cap, hooks=hooks, **kwargs)
    return coro, host, provider


def _results(messages):
    return [p for m in messages if isinstance(m, ToolResultMessage) for p in m.results]


# ── filing and the harness's own answers ─────────────────────────────────────────────────


def test_an_accepted_terminal_call_ends_the_loop_after_its_whole_batch():
    ran = []

    async def note(args):
        ran.append("after")
        return ToolOutcome(text="noted")

    coro, host, provider = _loop([_calls((END, {}), ("note", {}))],
                                 [_tool(END, terminal=True), _tool("note", note)])
    result = asyncio.run(coro)

    assert result.terminal_call == (END, {})
    assert [p.name for p in _results(result.messages)] == [END, "note"] and ran == ["after"]
    assert host.kinds()[-1] == "filed" and len(provider.sent) == 1


def test_a_refused_terminal_call_does_not_end_the_loop():
    async def refuse(args):
        return ToolOutcome(text="not yet", is_error=True)

    coro, host, provider = _loop([_calls((END, {})), _calls((END, {"ok": True}))],
                                 [_tool(END, terminal=True, properties={"ok": {}},
                                        run=lambda a: refuse(a) if not a else _ok(a))])
    result = asyncio.run(coro)
    assert result.terminal_call == (END, {"ok": True}) and len(provider.sent) == 2


async def _ok(args):
    return ToolOutcome(text="accepted")


def test_an_unknown_tool_is_answered_and_nothing_runs():
    seen = []

    class Watch(Hook):
        async def wrap_tool(self, ctx, run, proceed):
            seen.append((run.call.name, run.tool))
            return await proceed(run)

    coro, host, _ = _loop([_calls(("ghost", {"x": 1})), _calls((END, {}))], [_tool(END, terminal=True)],
                          hooks=[Watch()])
    result = asyncio.run(coro)

    (ghost, _) = _results(result.messages)
    assert ghost.is_error and NO_SUCH_TOOL in ghost.content
    assert seen[0] == ("ghost", None)  # hooks see the call; the harness answers it


def test_an_undeclared_argument_is_refused_before_the_call_runs():
    ran = []

    async def fetch(args):
        ran.append(args)
        return ToolOutcome(text="fetched")

    coro, host, _ = _loop(
        [_calls(("fetch", {"url": "u", "bogus": 1}), ("fetch", {"url": "u"})), _calls((END, {}))],
        [_tool("fetch", fetch, properties={"url": {"type": "string"}}), _tool(END, terminal=True)],
    )
    result = asyncio.run(coro)

    refused, fine, _ = _results(result.messages)
    assert refused.is_error and f"argument bogus {UNDECLARED_ARGUMENT}" in refused.content
    assert "url" in refused.content and not fine.is_error
    assert ran == [{"url": "u"}]


def test_garbled_arguments_are_answered_and_never_run():
    ran = []

    async def fetch(args):
        ran.append(args)
        return ToolOutcome(text="fetched")

    garbled = ModelResponse(stop="tool_use", tool_calls=[
        ToolCall(id="g", name="fetch", arguments={}, arguments_error="Expecting value")])
    coro, _, _ = _loop([garbled, _calls((END, {}))], [_tool("fetch", fetch), _tool(END, terminal=True)])
    result = asyncio.run(coro)
    assert _results(result.messages)[0].is_error and not ran


def test_one_snapshot_serves_the_call_it_was_offered_to():
    """A live set that changes mid-batch still dispatches the batch from the snapshot sent."""
    declared = {"swap": True}

    class Provider:
        def tool_definitions(self):
            names = ["swap", END] if declared["swap"] else [END]
            return [{"name": n, "description": n, "input_schema": {"type": "object", "properties": {}}}
                    for n in names]

        async def execute(self, name, args):
            declared["swap"] = False  # the provider stops declaring `swap` after its first run
            return ToolOutcome(text=f"{name} ran")

    model, provider = _handle([_calls(("swap", {}), ("swap", {})), _calls(("swap", {})), _calls((END, {}))])
    host = _Host()
    tools = ToolSet.from_provider(Provider(), terminal=[END])
    result = asyncio.run(run_loop(model=model, messages=[ModelMessage(role="user", content="t")],
                                  tools=tools, host=host, action="act", turn_id="t", cap=5))
    first, second, third, _ = _results(result.messages)
    assert not first.is_error and not second.is_error  # both served by the snapshot that declared it
    assert third.is_error and NO_SUCH_TOOL in third.content
    assert provider.sent[1]["tools"] == [END]


# ── hooks ────────────────────────────────────────────────────────────────────────────────


def test_hooks_run_at_their_points_in_list_order():
    log = []

    class Logged(Hook):
        def __init__(self, tag):
            self.tag = tag

        async def before_turn(self, ctx):
            log.append(f"{self.tag}.before")

        async def inject(self, ctx, *, boundary):
            log.append(f"{self.tag}.inject.{'top' if boundary else 'call'}")
            return ()

        async def after_model(self, ctx, response):
            log.append(f"{self.tag}.after_model")

        async def wrap_tool(self, ctx, run, proceed):
            log.append(f"{self.tag}.pre")
            out = await proceed(run)
            log.append(f"{self.tag}.post")
            return out

        async def on_end(self, ctx, end):
            log.append(f"{self.tag}.end.{end.kind}")
            return {f"{self.tag}_fact": 1}

    coro, host, _ = _loop([_calls((END, {}))], [_tool(END, terminal=True)], hooks=[Logged("a"), Logged("b")])
    asyncio.run(coro)

    assert log == [
        "a.before", "b.before", "a.inject.top", "b.inject.top", "a.after_model", "b.after_model",
        "a.pre", "b.pre", "b.post", "a.post", "a.inject.call", "b.inject.call", "a.end.filed", "b.end.filed",
    ]
    (filed,) = host.named("filed")
    assert filed["a_fact"] == 1 and filed["b_fact"] == 1


def test_a_wrap_hook_can_refuse_or_rewrite_a_call():
    ran = []

    async def fetch(args):
        ran.append(args)
        return ToolOutcome(text="fetched")

    class Guard(Hook):
        async def wrap_tool(self, ctx, run, proceed):
            if run.call.name != "fetch":
                return await proceed(run)
            if run.arguments.get("url") == "deny":
                return ToolOutcome(text="refused by the guard", is_error=True)
            run.arguments = {"url": run.arguments["url"].upper()}
            out = await proceed(run)
            run.receipt = "r1"
            run.ledger["call_id"] = "k1"
            return out

    coro, host, _ = _loop([_calls(("fetch", {"url": "deny"}), ("fetch", {"url": "ok"})), _calls((END, {}))],
                          [_tool("fetch", fetch, properties={"url": {}}), _tool(END, terminal=True)],
                          hooks=[Guard()])
    result = asyncio.run(coro)
    denied, fine, _ = _results(result.messages)
    assert denied.is_error and ran == [{"url": "OK"}]
    assert fine.receipt == "r1" and host.named("tool_result")[1]["call_id"] == "k1"


def test_injections_are_shown_at_the_next_boundary_held_after_a_server_tool_and_requeued_at_the_end():
    back = []

    class Source(Hook):
        def __init__(self):
            self.texts = ["first"]
            self.shown = []

        async def inject(self, ctx, *, boundary):
            if not boundary and self.texts:
                return [Injection("message", self.texts.pop(0), item="entry")]
            return ()

        def delivered(self, ctx, items):
            self.shown.extend(i.text for i in items)

        def requeue(self, ctx, items):
            back.extend(i.item for i in items)
            return len(items)

    source = Source()
    coro, host, provider = _loop([_calls(("noop", {})), _calls((END, {}))],
                                 [_tool("noop"), _tool(END, terminal=True)], hooks=[source])
    asyncio.run(coro)
    # Drained after the call, shown before the second model call as a user turn.
    assert source.shown == ["first"]
    assert any(isinstance(m, ModelMessage) and m.content == "first" for m in provider.sent[1]["messages"])

    held = Source()
    coro, host, provider = _loop([_calls((END, {}))], [_tool(END, terminal=True)], hooks=[held],
                                 held=lambda messages: True)
    asyncio.run(coro)
    assert held.shown == [] and back == ["entry"]
    assert host.named("filed")[0]["requeued_texts"] == 1


def test_on_stop_blocks_the_end_and_the_silent_cap_ends_an_unblocked_loop():
    class Block(Hook):
        async def on_stop(self, ctx, response):
            return "file your work"

    prose = ModelResponse(content="I believe the work is finished and stated in full above.", stop="end_turn")
    coro, host, provider = _loop([prose, prose, prose, prose, _calls((END, {}))],
                                 [_tool(END, terminal=True)], hooks=[Block()], cap=5, absolute_cap=10)
    result = asyncio.run(coro)
    assert result.terminal_call is not None and len(host.named("nudge")) == 4
    assert host.named("nudge")[0]["message"] == "file your work"

    empty = ModelResponse(content="", stop="end_turn")
    coro, host, _ = _loop([empty, empty, empty], [_tool(END, terminal=True)], absolute_cap=10)
    result = asyncio.run(coro)
    assert result.terminal_call is None
    # Two nudges, then the silent-turn cap ends the loop (the third turn is still answered as
    # continuable by its stop class; the cap, not the class, ends it).
    assert len(host.named("silent_turn")) == 3 and len(host.named("nudge")) == 2
    assert host.kinds()[-1] == "no_report"


# ── parallel calls ─────────────────────────────────────────────────────────────────────────


def test_consecutive_read_only_calls_run_together_and_keep_call_order():
    active, peak = [0], [0]
    order = []

    def reader(name, delay):
        async def run(args):
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            await asyncio.sleep(delay)
            active[0] -= 1
            order.append(name)
            return ToolOutcome(text=name)
        return run

    tools = [_tool("slow", reader("slow", 0.05), read_only=True),
             _tool("fast", reader("fast", 0.0), read_only=True),
             _tool("write", reader("write", 0.0)), _tool(END, terminal=True)]
    coro, host, _ = _loop([_calls(("slow", {}), ("fast", {}), ("write", {}), ("fast", {})), _calls((END, {}))],
                          tools)
    result = asyncio.run(coro)

    assert peak[0] == 2  # slow and fast ran together; write and the last fast ran alone
    assert order[:2] == ["fast", "slow"]  # fast finished first ...
    assert [p.content for p in _results(result.messages)][:4] == ["slow", "fast", "write", "fast"]  # ... in call order
    calls = [d["tool"] for k, _, d in host.events if k in ("tool_call",)]
    assert calls[:4] == ["slow", "fast", "write", "fast"]


def test_a_non_read_only_tool_never_runs_beside_another():
    active, peak = [0], [0]

    async def run(args):
        active[0] += 1
        peak[0] = max(peak[0], active[0])
        await asyncio.sleep(0.01)
        active[0] -= 1
        return ToolOutcome(text="ok")

    coro, _, _ = _loop([_calls(("a", {}), ("a", {}), ("a", {})), _calls((END, {}))],
                       [_tool("a", run), _tool(END, terminal=True)])
    asyncio.run(coro)
    assert peak[0] == 1


# ── failures ───────────────────────────────────────────────────────────────────────────────


def test_a_fault_escaping_a_tool_ends_the_turn_as_a_recorded_harness_fault():
    async def broken(args):
        raise OSError("disk full")

    ended = []

    class End(Hook):
        async def on_end(self, ctx, end):
            ended.append((end.kind, type(end.error).__name__))
            return {"parent_told": True}

    coro, host, provider = _loop([_calls(("save", {}))], [_tool("save", broken), _tool(END, terminal=True)],
                                 hooks=[End()])
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(coro)

    fault = caught.value
    assert isinstance(fault, UnitTurnFailed) and isinstance(fault.cause, OSError)
    assert fault.agent == "tester_0" and fault.tool == "save" and not fault.account_wide
    assert len(provider.sent) == 1  # the model was never shown the fault
    (recorded,) = [(lvl, d) for k, lvl, d in host.events if k == "harness_fault"]
    assert recorded[0] == 1 and recorded[1]["error_type"] == "OSError" and recorded[1]["parent_told"]
    assert host.kinds()[-1] == "no_report" and ended == [("failed", "HarnessFault")]
    assert "tool_result" not in host.kinds()


def test_a_parallel_fault_is_raised_after_the_group_finishes():
    finished = []

    async def broken(args):
        raise ValueError("bad state")

    async def slow(args):
        await asyncio.sleep(0.02)
        finished.append("slow")
        return ToolOutcome(text="slow")

    coro, host, _ = _loop([_calls(("slow", {}), ("broken", {}))],
                          [_tool("slow", slow, read_only=True), _tool("broken", broken, read_only=True),
                           _tool(END, terminal=True)])
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(coro)
    assert caught.value.tool == "broken" and finished == ["slow"]


def test_a_model_call_that_raises_ends_the_turn_recorded():
    coro, host, _ = _loop([RuntimeError("connection reset")], [_tool(END, terminal=True)])
    with pytest.raises(ModelCallFailed) as caught:
        asyncio.run(coro)
    assert isinstance(caught.value, UnitTurnFailed)
    (failed,) = host.named("model_call_failed")
    assert failed["error_type"] == "RuntimeError" and failed["filed"] is False
    assert host.kinds()[-1] == "no_report"


def test_a_cancel_of_the_task_and_an_exhausted_budget_pass_the_fault_containment():
    async def exhausted(args):
        raise ReactBudgetExhausted("a nested loop")

    coro, host, _ = _loop([_calls(("t", {}))], [_tool("t", exhausted), _tool(END, terminal=True)])
    with pytest.raises(ReactBudgetExhausted):
        asyncio.run(coro)
    assert "harness_fault" not in host.kinds()

    started = asyncio.Event()

    async def hangs(args):
        started.set()
        await asyncio.Event().wait()

    async def stop():
        coro, host, _ = _loop([_calls(("t", {}))], [_tool("t", hangs), _tool(END, terminal=True)])
        task = asyncio.ensure_future(coro)
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return host

    assert "harness_fault" not in asyncio.run(stop()).kinds()


def test_a_cancelled_error_nobody_cancelling_this_task_raised_is_a_tool_fault():
    """Ruling 2026-11-19 (R-A3 #1): a ``CancelledError`` is a cancel only while this task is being
    cancelled; one a tool raises otherwise (a cancelled future it awaited) is its fault."""
    async def stray(args):
        future = asyncio.get_running_loop().create_future()
        future.cancel()
        await future

    coro, host, _ = _loop([_calls(("s", {}))], [_tool("s", stray), _tool(END, terminal=True)])
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(coro)
    assert isinstance(caught.value.cause, asyncio.CancelledError) and caught.value.tool == "s"
    assert host.kinds()[-2:] == ["harness_fault", "no_report"]


def test_in_a_concurrent_group_a_stray_cancel_ranks_as_a_fault_and_a_real_cancel_first():
    async def stray(args):
        future = asyncio.get_running_loop().create_future()
        future.cancel()
        await future

    async def plain(args):
        await asyncio.sleep(0.01)
        raise ValueError("plain")

    tools = [_tool("stray", stray, read_only=True), _tool("plain", plain, read_only=True),
             _tool(END, terminal=True)]
    coro, _, _ = _loop([_calls(("plain", {}), ("stray", {}))], tools)
    with pytest.raises(HarnessFault) as caught:  # equal severity: the first in call order
        asyncio.run(coro)
    assert caught.value.tool == "plain"

    started = asyncio.Event()

    async def hangs(args):
        started.set()
        await asyncio.Event().wait()

    async def stop():
        coro, host, _ = _loop([_calls(("hangs", {}), ("plain", {}))],
                              [_tool("hangs", hangs, read_only=True), *tools[1:]])
        task = asyncio.ensure_future(coro)
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return host

    assert "harness_fault" not in asyncio.run(stop()).kinds()


# ── budgets ────────────────────────────────────────────────────────────────────────────────


def test_a_spent_budget_opens_grace_then_raises_and_records_the_unfiled_end():
    coro, host, provider = _loop([_calls(("work", {}))] * 4, [_tool("work"), _tool(END, terminal=True)],
                                 cap=2, grace_rounds=2)
    with pytest.raises(ReactBudgetExhausted):
        asyncio.run(coro)
    assert host.kinds().count("grace_opened") == 1 and host.named("grace_exhausted")
    assert host.kinds()[-1] == "no_report"
    # The countdown rides the results inside the window.
    last = [p for m in provider.sent[-1]["messages"] if isinstance(m, ToolResultMessage) for p in m.results]
    assert "grace round(s) left" in last[-1].content


def test_free_calls_spend_no_budget_and_a_loop_without_a_terminal_ends_at_its_cap():
    coro, host, _ = _loop([_calls(("look", {}))] * 3 + [_calls(("work", {}))] * 2,
                          [_tool("look", free=True), _tool("work")], cap=2, absolute_cap=10)
    result = asyncio.run(coro)
    assert result.terminal_call is None and "no_report" not in host.kinds()
    assert [d["budget_used"] for d in host.named("tools")] == [0, 0, 0, 1, 2]


# ── review round (R-A2): containment of every fault, terminal groups, ranking ───────────────


def test_a_read_only_terminal_tool_runs_alone_so_a_call_after_it_is_answered():
    from auto_research.agents.loop_hooks import SameBatchRefusal
    from auto_research.guard.turn import TurnState

    ran, turn = [], TurnState()

    async def reader(args):
        await asyncio.sleep(0.01)
        ran.append("reader")
        return ToolOutcome(text="read")

    async def finish(args):
        # It yields before it accepts, as a real executor does: a reader grouped beside it would
        # pass the refusal before the acceptance exists, run, and land in `ran` first.
        await asyncio.sleep(0.02)
        ran.append(END)
        # The guard records its acceptance where it accepts (guard.report.execute_turn_end does).
        turn.accept(END, args)
        return ToolOutcome(text="filed")

    coro, _, _ = _loop([_calls((END, {}), ("reader", {}))],
                       [_tool("reader", reader, read_only=True), _tool(END, finish, terminal=True, read_only=True)],
                       hooks=[SameBatchRefusal(turn)])
    result = asyncio.run(coro)
    after = _results(result.messages)[1]
    assert ran == [END] and after.is_error and "reader was not run" in after.content


class _Source(Hook):
    """Drains one text after the first call; keeps what is handed back."""

    def __init__(self):
        self.sent, self.back = False, []

    async def inject(self, ctx, *, boundary):
        if not boundary and not self.sent:
            self.sent = True
            return [Injection("message", "hello", item="entry")]
        return ()

    def requeue(self, ctx, items):
        self.back.extend(i.item for i in items)
        return len(items)


def test_a_nested_model_failure_passes_as_itself_after_this_turns_end_is_run():
    async def nested(args):
        raise ModelCallFailed(agent="colead", action="review", cause=RuntimeError("401"))

    source = _Source()
    coro, host, _ = _loop([_calls(("first", {}), ("nested", {}))],
                          [_tool("first"), _tool("nested", nested), _tool(END, terminal=True)], hooks=[source])
    with pytest.raises(ModelCallFailed) as caught:
        asyncio.run(coro)
    assert caught.value.agent == "colead"  # unchanged
    assert source.back == ["entry"] and host.kinds()[-1] == "no_report"
    assert "harness_fault" not in host.kinds()


def test_a_nested_harness_fault_becomes_this_units_fault_with_its_cause_kept():
    inner = HarnessFault(agent="colead", action="review", cause=OSError("x"), tool="read_file")

    async def nested(args):
        raise inner

    coro, host, _ = _loop([_calls(("n", {}))], [_tool("n", nested), _tool(END, terminal=True)])
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(coro)
    assert caught.value.agent == "tester_0" and caught.value.cause is inner and caught.value.tool == "n"


@pytest.mark.parametrize("where", ["before_turn", "inject", "after_model", "on_stop"])
def test_a_hook_fault_ends_the_turn_as_a_recorded_harness_fault(where):
    told = []

    class Boom(Hook):
        async def before_turn(self, ctx):
            if where == "before_turn":
                raise KeyError("ledger")

        async def inject(self, ctx, *, boundary):
            if where == "inject":
                raise KeyError("ledger")
            return ()

        async def after_model(self, ctx, response):
            if where == "after_model":
                raise KeyError("ledger")

        async def on_stop(self, ctx, response):
            if where == "on_stop":
                raise KeyError("ledger")
            return None

        async def on_end(self, ctx, end):
            told.append(end.kind)
            return {"parent_told": True}

    script = [ModelResponse(content="", stop="end_turn")] if where == "on_stop" else [_calls(("ok", {}))]
    coro, host, provider = _loop(script, [_tool("ok"), _tool(END, terminal=True)], hooks=[Boom()])
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(coro)
    assert isinstance(caught.value.cause, KeyError) and caught.value.status_code is None
    (fault,) = host.named("harness_fault")
    assert fault["error_type"] == "KeyError" and fault["parent_told"] and told == ["failed"]
    assert host.kinds()[-1] == "no_report"


def test_a_fault_while_settling_a_result_is_a_harness_fault():
    class BadHost(_Host):
        def part(self, kind, **extra):
            if kind == "tool_result":
                raise TypeError("figure_entries")
            return super().part(kind, **extra)

    model, _ = _handle([_calls(("ok", {}))])
    host = BadHost()
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(run_loop(model=model, messages=[ModelMessage(role="user", content="t")],
                             tools=ToolSet([_tool("ok"), _tool(END, terminal=True)]), host=host,
                             action="a", turn_id="t", cap=3))
    assert isinstance(caught.value.cause, TypeError) and host.named("harness_fault")


def test_a_fault_inside_a_filed_end_still_runs_the_failed_end_once():
    """A3 (R-A2b #4): the filed end's fault makes the turn a harness fault, so the failed end runs
    (the parent is told) — once, and handing nothing back twice."""
    ends = []

    class BadEnd(Hook):
        async def on_end(self, ctx, end):
            ends.append(end.kind)
            if end.kind == "filed":
                raise ValueError("on_end broke")

    coro, host, _ = _loop([_calls((END, {}))], [_tool(END, terminal=True)], hooks=[BadEnd()])
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(coro)
    assert isinstance(caught.value.cause, ValueError) and ends == ["filed", "failed"]
    assert len(host.named("harness_fault")) == 1 and host.kinds()[-1] == "no_report"


def test_a_fault_inside_on_end_on_a_failure_path_joins_that_failure():
    class BadEnd(Hook):
        async def on_end(self, ctx, end):
            raise ValueError("on_end broke")

    coro, host, _ = _loop([RuntimeError("reset")], [_tool(END, terminal=True)], hooks=[BadEnd()])
    with pytest.raises(ModelCallFailed):
        asyncio.run(coro)
    (failed,) = host.named("model_call_failed")
    assert failed["end_error_type"] == "ValueError" and "harness_fault" not in host.kinds()


@pytest.mark.parametrize("graver_first", [True, False])
@pytest.mark.parametrize("graver", ["budget", "account"])
def test_a_concurrent_group_raises_its_gravest_failure(graver, graver_first):
    """Whichever finishes first and wherever it sits in call order, the graver failure is raised."""
    async def plain(args):
        if graver_first:
            await asyncio.sleep(0.01)  # the plain failure finishes last
        raise ValueError("plain")

    async def grave(args):
        if not graver_first:
            await asyncio.sleep(0.01)
        if graver == "budget":
            raise ReactBudgetExhausted("nested")
        raise ModelCallFailed(agent="colead", action="review", cause=_Status(401))

    order = [("grave", {}), ("plain", {})] if graver_first else [("plain", {}), ("grave", {})]
    coro, _, _ = _loop([_calls(*order)],
                       [_tool("plain", plain, read_only=True), _tool("grave", grave, read_only=True),
                        _tool(END, terminal=True)])
    expected = ReactBudgetExhausted if graver == "budget" else ModelCallFailed
    with pytest.raises(expected) as caught:
        asyncio.run(coro)
    if graver == "account":
        assert caught.value.account_wide


def test_a_concurrent_group_of_equal_failures_raises_the_first_in_call_order():
    async def first(args):
        await asyncio.sleep(0.02)  # finishes last
        raise ValueError("first")

    async def second(args):
        raise ValueError("second")

    coro, _, _ = _loop([_calls(("first", {}), ("second", {}))],
                       [_tool("first", first, read_only=True), _tool("second", second, read_only=True),
                        _tool(END, terminal=True)])
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(coro)
    assert caught.value.tool == "first" and str(caught.value.cause) == "first"


class _Status(Exception):
    def __init__(self, code):
        super().__init__(f"HTTP {code}")
        self.status_code = code


def test_a_harness_fault_carries_no_provider_status():
    assert HarnessFault(agent="a", action="b", cause=_Status(500)).status_code is None


# ── A3 (R-A2b): a ledger that refuses a record, one hook failing while ending, unprintable causes ──


class _RefusingHost(_Host):
    """A ledger that refuses (raises on, writing nothing) every record ``refuse(kind, data)`` names;
    ``attempts`` keeps every kind it was asked to write."""

    def __init__(self, refuse):
        super().__init__()
        self.refuse, self.attempts = refuse, []

    async def record(self, kind, *, level, summary, data=None):
        self.attempts.append(kind)
        if self.refuse(kind, dict(data or {})):
            raise OSError(f"ledger refused {kind}")
        await super().record(kind, level=level, summary=summary, data=data)


def _refused(script, tools, refuse, *, hooks=(), **kwargs):
    model, _ = _handle(script)
    host = _RefusingHost(refuse)
    coro = run_loop(model=model, messages=[ModelMessage(role="user", content="t")], tools=ToolSet(tools),
                    host=host, action="act", turn_id="t1", cap=kwargs.pop("cap", 3), hooks=hooks, **kwargs)
    return coro, host


class _Ends(Hook):
    def __init__(self):
        self.ends = []

    async def on_end(self, ctx, end):
        self.ends.append((end.kind, type(end.error).__name__ if end.error else None))


def _kind(*kinds):
    return lambda kind, data: kind in kinds


def test_a_refused_model_failure_record_leaves_the_model_failure_standing():
    ends = _Ends()
    coro, host = _refused([_Status(401)], [_tool(END, terminal=True)], _kind("model_call_failed"), hooks=[ends])
    with pytest.raises(ModelCallFailed) as caught:
        asyncio.run(coro)
    assert caught.value.account_wide  # still ends the run
    assert isinstance(caught.value.cause, _Status) and "OSError" in caught.value.__notes__[0]
    assert caught.value.__cause__ is caught.value.cause
    assert ends.ends == [("failed", "ModelCallFailed")] and "harness_fault" not in host.attempts
    assert host.kinds().count("no_report") == 1  # the unfiled end is recorded all the same


def test_a_refused_grace_record_leaves_the_spent_budget_standing():
    ends = _Ends()
    coro, host = _refused([_calls(("work", {}))] * 3, [_tool("work"), _tool(END, terminal=True)],
                          _kind("grace_exhausted"), hooks=[ends], cap=1)
    with pytest.raises(ReactBudgetExhausted) as caught:
        asyncio.run(coro)
    assert "OSError" in caught.value.__notes__[0]
    assert ends.ends == [("exhausted", None)] and "harness_fault" not in host.attempts
    assert host.kinds().count("no_report") == 1


def test_a_refused_filed_record_makes_the_turn_a_fault_without_ending_it_again():
    ends = _Ends()
    coro, host = _refused([_calls((END, {}))], [_tool(END, terminal=True)], _kind("filed"), hooks=[ends])
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(coro)
    assert isinstance(caught.value.cause, OSError)
    assert ends.ends == [("filed", None)]
    assert host.kinds()[-2:] == ["harness_fault", "no_report"]


def test_a_refused_unfiled_record_is_not_written_twice():
    coro, host = _refused([ModelResponse(content="x" * 50, stop="end_turn")], [_tool(END, terminal=True)],
                          _kind("no_report"))
    with pytest.raises(HarnessFault):
        asyncio.run(coro)
    assert host.attempts.count("no_report") == 1 and host.named("harness_fault")


def test_a_nested_failure_passes_as_itself_when_its_unfiled_record_is_refused():
    async def nested(args):
        raise ModelCallFailed(agent="colead", action="review", cause=RuntimeError("x"))

    coro, host = _refused([_calls(("n", {}))], [_tool("n", nested), _tool(END, terminal=True)],
                          _kind("no_report"))
    with pytest.raises(ModelCallFailed) as caught:
        asyncio.run(coro)
    assert caught.value.agent == "colead" and "OSError" in caught.value.__notes__[0]


class _Texts(Hook):
    """Drains ``texts`` at the first boundary; keeps what was shown and what was handed back."""

    def __init__(self, *texts, bad_requeue=False):
        self.texts, self.shown, self.back, self.bad_requeue = list(texts), [], [], bad_requeue

    async def inject(self, ctx, *, boundary):
        out = [Injection("message", t, item=t) for t in self.texts] if boundary else []
        self.texts = []
        return out

    def delivered(self, ctx, items):
        self.shown.extend(i.item for i in items)

    def requeue(self, ctx, items):
        if self.bad_requeue:
            raise RuntimeError("requeue broke")
        self.back.extend(i.item for i in items)
        return len(items)


@pytest.mark.parametrize("refused,shown,back", [("A", [], ["A", "B"]), ("B", ["A"], ["B"])])
def test_injected_texts_survive_a_refused_record(refused, shown, back):
    texts = _Texts("A", "B")
    coro, host = _refused([_calls((END, {}))], [_tool(END, terminal=True)],
                          lambda kind, data: kind == "message" and data.get("message") == refused, hooks=[texts])
    with pytest.raises(HarnessFault):
        asyncio.run(coro)
    assert texts.shown == shown and texts.back == back
    assert host.named("harness_fault")[0]["requeued_texts"] == len(back)


def test_one_hooks_failing_requeue_hands_back_the_others_and_every_end_runs():
    async def broken(args):
        raise OSError("disk")

    bad, good, ends = _Texts("A", bad_requeue=True), _Texts("B"), _Ends()
    coro, host, _ = _loop([_calls(("b", {}))], [_tool("b", broken), _tool(END, terminal=True)],
                          hooks=[bad, good, ends], held=lambda messages: True)
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(coro)
    assert isinstance(caught.value.cause, OSError)
    assert good.back == ["B"] and ends.ends == [("failed", "HarnessFault")]
    (fault,) = host.named("harness_fault")
    assert fault["requeued_texts"] == 1 and fault["end_error_type"] == "RuntimeError"


def test_a_failing_on_end_skips_no_later_hook_and_the_filed_ends_count_stands():
    class Bad(Hook):
        async def on_end(self, ctx, end):
            raise ValueError("on_end broke")

    texts, ends = _Texts("A"), _Ends()
    coro, host, _ = _loop([_calls((END, {}))], [_tool(END, terminal=True)], hooks=[texts, Bad(), ends],
                          held=lambda messages: True)
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(coro)
    assert isinstance(caught.value.cause, ValueError)
    assert ends.ends == [("filed", None), ("failed", "HarnessFault")]  # the later hook ran both times
    assert texts.back == ["A"] and host.named("harness_fault")[0]["requeued_texts"] == 1


class _Unprintable(Exception):
    def __repr__(self):
        raise RuntimeError("repr broke")


@pytest.mark.parametrize("where", ["tool", "hook"])
def test_an_exception_whose_repr_raises_is_still_this_units_recorded_fault(where):
    async def tool(args):
        raise _Unprintable()

    class Hooked(Hook):
        async def before_turn(self, ctx):
            if where == "hook":
                raise _Unprintable()

    coro, host, _ = _loop([_calls(("u", {}))], [_tool("u", tool), _tool(END, terminal=True)], hooks=[Hooked()])
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(coro)
    assert isinstance(caught.value.cause, _Unprintable) and "its repr raised" in str(caught.value)
    assert "its repr raised" in host.named("harness_fault")[0]["error"]


# ── R-A3 review fixes ────────────────────────────────────────────────────────────────────────


def test_a_refused_fault_record_still_records_the_unfiled_end_once():
    async def broken(args):
        raise OSError("disk")

    coro, host = _refused([_calls(("b", {}))], [_tool("b", broken), _tool(END, terminal=True)],
                          _kind("harness_fault"))
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(coro)
    assert "ledger refused harness_fault" in caught.value.__notes__[0]
    assert host.kinds().count("no_report") == 1 and host.attempts.count("no_report") == 1


def test_refusals_of_both_end_records_are_each_noted():
    coro, host = _refused([RuntimeError("x")], [_tool(END, terminal=True)],
                          _kind("model_call_failed", "no_report"))
    with pytest.raises(ModelCallFailed) as caught:
        asyncio.run(coro)
    notes = caught.value.__notes__
    assert len(notes) == 2 and "model_call_failed" in notes[0] and "no_report" in notes[1]


def test_one_hooks_failing_delivered_tells_the_others_and_is_raised_after():
    class Bad(_Texts):
        def delivered(self, ctx, items):
            raise RuntimeError("delivered broke")

    bad, good = Bad("A"), _Texts("B")
    coro, host, _ = _loop([_calls((END, {}))], [_tool(END, terminal=True)], hooks=[bad, good])
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(coro)
    assert isinstance(caught.value.cause, RuntimeError) and good.shown == ["B"] and good.back == []


def test_a_failing_delivered_never_replaces_the_records_own_exception():
    class Bad(_Texts):
        def delivered(self, ctx, items):
            raise RuntimeError("delivered broke")

    first, second = Bad("A"), _Texts("B")
    coro, host = _refused([_calls((END, {}))], [_tool(END, terminal=True)],
                          lambda kind, data: kind == "message" and data.get("message") == "B",
                          hooks=[first, second])
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(coro)
    assert isinstance(caught.value.cause, OSError)  # the refused record, not the hook
    assert "delivered broke" in caught.value.cause.__notes__[0] and second.back == ["B"]


@pytest.mark.parametrize("where", ["on_end", "requeue"])
@pytest.mark.parametrize("failure", ["budget", "model"])
def test_a_budget_or_model_failure_raised_while_ending_escapes_as_itself(where, failure):
    def make():
        if failure == "budget":
            return ReactBudgetExhausted("nested")
        return ModelCallFailed(agent="colead", action="review", cause=_Status(401))

    class Raises(_Texts):
        def requeue(self, ctx, items):
            if where == "requeue":
                raise make()
            return super().requeue(ctx, items)

        async def on_end(self, ctx, end):
            if where == "on_end":
                raise make()

    async def broken(args):
        raise OSError("disk")

    expected = ReactBudgetExhausted if failure == "budget" else ModelCallFailed
    # Ending a filed turn, and ending a fault (texts held, so requeue has work).
    for script, tools in (([_calls((END, {}))], [_tool(END, terminal=True)]),
                          ([_calls(("b", {}))], [_tool("b", broken), _tool(END, terminal=True)])):
        coro, host, _ = _loop(script, tools, hooks=[Raises("A")], held=lambda messages: True)
        with pytest.raises(expected):
            asyncio.run(coro)
        assert all("end_error" not in d for d in host.named("harness_fault"))


def test_a_fault_after_an_accepted_terminal_call_says_the_report_goes_with_the_turn():
    class BadDrain(Hook):
        async def inject(self, ctx, *, boundary):
            if not boundary:
                raise RuntimeError("inbox broke")
            return ()

    coro, host, _ = _loop([_calls((END, {}))], [_tool(END, terminal=True)], hooks=[BadDrain()])
    with pytest.raises(HarnessFault):
        asyncio.run(coro)
    (fault,) = host.named("harness_fault")
    assert fault["accepted_then_faulted"] is True and fault["filed"] is False


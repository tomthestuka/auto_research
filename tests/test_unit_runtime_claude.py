"""The claude-agent-sdk unit runtime (Phase 3 step 3, row AC): ``units.runtimes.claude_agent_sdk``.

Driven through production: seats built by the freeze suite's drivers as ``run_research`` builds them,
turns through each role's entry point (``Run.turn``), on production's ``SessionDriver`` over the
real ``ClaudeAgentRuntime``, its real ``ClaudeSDKClient`` (control protocol, hooks, the in-process
MCP server serving the unit's real door). Faked is only the SDK's transport, the CLI's side of the
stream protocol (:class:`FakeCli`): it streams each content block as its own message with the
partial stream events, awaits the ``PreToolUse`` and ``Stop`` hooks as the CLI does, calls the door
over MCP, echoes user messages (``--replay-user-messages``), attaches a mid-turn message at the next
tool-result boundary and runs a message it had not taken when a turn ended as a turn of its own (the
CLI's behaviour measured live in scratch AC/probe). Its model is the seat's scripted model handle.
Quick tier: no process, no network.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from types import SimpleNamespace
from typing import Any

import pytest
from claude_agent_sdk._internal.transport import Transport

from auto_research.models.types import ModelMessage, ToolResultMessage, ToolResultPart
from auto_research.units.runtime import SessionDriver
from auto_research.units.runtimes import BASIC_TOOLS
from auto_research.units.runtimes.claude_agent_sdk import PREFIX, ClaudeAgentRuntime
from tests.invariants.drivers import open_run, report_tools


@pytest.fixture(autouse=True)
def _no_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


#: What the CLI records for a call an interrupt cut short (measured, ``logs/dev/ac/probe_fix2_a.log``).
REJECTED = "The user doesn't want to proceed with this tool use. The tool use was rejected."


class FakeCli(Transport):
    """The Claude CLI's side of the SDK's stream protocol (module docstring). ``log`` records what
    it did in order: ``("pre", id)`` a ``PreToolUse`` hook answered, ``("mcp", name)`` a door call over
    MCP, ``("native", name)``, ``("echo", text)``, ``("stop_hook", decision)``, ``("result", subtype)``,
    ``("interrupt",)``."""

    def __init__(self, unit: Any, *, native: Any = None, error_status: int | None = None) -> None:
        self.unit = unit
        self.runtime: Any = None
        self.native = native or (lambda name, args: f"{name}: done")
        self.error_status = error_status
        self.log: list[tuple] = []
        self.conversation: list = []
        self.tools: list[str] = []
        self.described: dict[str, str] = {}  # each served tool's description, as listed over MCP
        self._out: asyncio.Queue = asyncio.Queue()
        self._pending: dict[str, asyncio.Future] = {}
        self._inputs: list[dict] = []
        self._wake = asyncio.Event()
        self._hooks: dict[str, list[str]] = {}
        self._interrupt = False
        self._ids = itertools.count(1)
        self._ready = False
        self._task: asyncio.Task | None = None
        self.cost = 0.0

    # -- the transport --

    async def connect(self) -> None:
        self._ready = True
        self._task = asyncio.ensure_future(self._main())

    async def write(self, data: str) -> None:
        for line in data.splitlines():
            if not line.strip():
                continue
            message = json.loads(line)
            kind = message.get("type")
            if kind == "control_request":
                await self._control(message)
            elif kind == "control_response":
                response = message["response"]
                future = self._pending.pop(response["request_id"], None)
                if future is not None and not future.done():
                    future.set_result(response.get("response") or {})
            elif kind == "user":
                self._inputs.append(message)
                self._wake.set()

    async def read_messages(self):
        while True:
            item = await self._out.get()
            if item is None:
                return
            yield item

    async def close(self) -> None:
        self._ready = False
        if self._task is not None:
            self._task.cancel()
        self._out.put_nowait(None)

    def is_ready(self) -> bool:
        return self._ready

    async def end_input(self) -> None:
        return None

    # -- the CLI's side --

    def _put(self, message: dict) -> None:
        self._out.put_nowait({"session_id": "fake-session", "uuid": f"u{next(self._ids)}", **message})

    async def _control(self, message: dict) -> None:
        request = message["request"]
        if request["subtype"] == "initialize":
            self._hooks = {event: [i for m in matchers for i in m["hookCallbackIds"]]
                           for event, matchers in (request.get("hooks") or {}).items()}
        elif request["subtype"] == "interrupt":
            self._interrupt = True
            self.log.append(("interrupt",))
        self._put({"type": "control_response",
                   "response": {"subtype": "success", "request_id": message["request_id"], "response": {}}})

    async def _ask(self, request: dict) -> dict:
        rid = f"cli_{next(self._ids)}"
        future = asyncio.get_running_loop().create_future()
        self._pending[rid] = future
        self._put({"type": "control_request", "request_id": rid, "request": request})
        return await future

    async def _hook(self, event: str, data: dict, tool_use_id: str | None = None) -> dict:
        out: dict = {}
        for callback in self._hooks.get(event, ()):
            out = await self._ask({"subtype": "hook_callback", "callback_id": callback,
                                   "input": {"hook_event_name": event, **data}, "tool_use_id": tool_use_id})
        return out

    async def _mcp(self, method: str, params: dict) -> dict:
        answer = await self._ask({"subtype": "mcp_message", "server_name": "guard", "message": {
            "jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": params}})
        return answer["mcp_response"]["result"]

    async def _main(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            while self._inputs:
                await self._turn(self._inputs.pop(0))

    def _attach(self, message: dict) -> None:
        content = message["message"]["content"]
        text = content if isinstance(content, str) else "\n\n".join(
            b["text"] for b in content if b.get("type") == "text")
        self.log.append(("echo", text))
        self._put({"type": "user", "message": {"role": "user", "content": content}})
        self.conversation.append(ModelMessage(role="user", content=text))

    async def _end(self, subtype: str, *, is_error: bool = False, status: int | None = None) -> None:
        self.cost += 0.01
        self.log.append(("result", subtype))
        self._put({"type": "result", "subtype": subtype, "duration_ms": 1, "duration_api_ms": 1,
                   "is_error": is_error, "num_turns": 1, "total_cost_usd": self.cost,
                   "stop_reason": None, "api_error_status": status,
                   **({"errors": ["the API answered 401"]} if status else {})})

    async def _calls(self, calls: list) -> tuple[list, str | None]:
        """Run one response's calls in order, each between its PreToolUse and PostToolUse hooks, as
        the CLI does; ``(results, how the turn ends here or None)``. An interrupt that lands while a
        call runs records that call as rejected and ends the turn (``error_during_execution``); the
        PostToolUse hook answers before the call's result streams, and ``continue: false`` ends the
        turn after the result is recorded (``success``), all as measured
        (``logs/dev/ac/probe_fix2_{a,b}.log``)."""
        parts = []
        for call in calls:
            ours = call.name in self.tools
            name = (PREFIX + call.name) if ours else call.name
            self.log.append(("ask_pre", call.id))
            pre = await self._hook("PreToolUse", {"tool_name": name, "tool_input": dict(call.arguments)},
                                   tool_use_id=call.id)
            self.log.append(("pre", call.id))
            denied = (pre.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny"
            if denied:
                self.log.append(("denied", call.name))
                text, error = pre["hookSpecificOutput"].get("permissionDecisionReason", "denied"), True
            elif ours:
                self.log.append(("mcp", call.name))
                result = await self._mcp("tools/call", {"name": call.name, "arguments": dict(call.arguments)})
                text = "".join(c.get("text", "") for c in result["content"] if c["type"] == "text")
                error = bool(result.get("isError"))
            else:
                self.log.append(("native", call.name))
                text, error = self.native(call.name, dict(call.arguments)), False
            if self._interrupt:  # the interrupt landed while the call ran
                text, error = REJECTED, True
            post: dict = {}
            if not denied and not self._interrupt:  # the hook answers before the result streams
                post = await self._hook("PostToolUse", {"tool_name": name, "tool_input": dict(call.arguments),
                                                        "tool_response": text}, tool_use_id=call.id)
            self._put({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": call.id, "content": text, "is_error": error}]}})
            parts.append(ToolResultPart(tool_call_id=call.id, name=call.name, content=text, is_error=error))
            if self._interrupt:
                return parts, "error_during_execution"
            if post.get("continue") is False:
                self.log.append(("post_stop", call.name))
                return parts, "success"
        return parts, None

    async def _turn(self, first: dict) -> None:
        self._interrupt = False
        self._put({"type": "system", "subtype": "init", "cwd": "/", "tools": []})
        self._attach(first)
        listed = (await self._mcp("tools/list", {}))["tools"]
        self.tools = [t["name"] for t in listed]
        self.described.update({t["name"]: t.get("description") or "" for t in listed})
        definitions = [{"name": t["name"], "description": t.get("description", ""),
                        "input_schema": t.get("inputSchema", {})} for t in listed]
        while True:
            if self._interrupt:
                return await self._end("error_during_execution", is_error=True)
            if self.error_status is not None:
                return await self._end("error_during_execution", is_error=True, status=self.error_status)
            system = ModelMessage(role="system", content=self.runtime.spec.system)
            response = await self.unit.model.call([system, *self.conversation], tools=definitions,
                                                  tool_choice="auto")
            mid = f"msg_{next(self._ids)}"
            self._put({"type": "stream_event", "event": {"type": "message_start", "message": {
                "id": mid, "usage": {"input_tokens": 7, "cache_read_input_tokens": 3}}}})
            blocks = ([{"type": "text", "text": response.content}] if response.content else []) + [
                {"type": "tool_use", "id": call.id,
                 "name": (PREFIX + call.name) if call.name in self.tools else call.name,
                 "input": dict(call.arguments)} for call in response.tool_calls]
            # As the CLI does, a call starts running (its PreToolUse hook asked) as soon as its block
            # is out, while the rest of the response still streams.
            tools: asyncio.Task | None = None
            for block in blocks:
                self._put({"type": "assistant", "message": {"id": mid, "model": "fake", "content": [block],
                                                            "usage": {"input_tokens": 7}}})
                if block["type"] == "tool_use" and tools is None:
                    tools = asyncio.ensure_future(self._calls(response.tool_calls))
                    for _ in range(20):
                        await asyncio.sleep(0)
            stop = "tool_use" if response.tool_calls else "end_turn"
            self._put({"type": "stream_event", "event": {"type": "message_delta", "delta": {"stop_reason": stop},
                                                          "usage": {"output_tokens": 5}}})
            self._put({"type": "stream_event", "event": {"type": "message_stop"}})
            self.log.append(("message_stop",))
            self.conversation.append(response)
            if tools is None:
                out = await self._hook("Stop", {"stop_hook_active": False,
                                                "last_assistant_message": response.content})
                self.log.append(("stop_hook", out.get("decision")))
                if out.get("decision") == "block":
                    feedback = f"Stop hook feedback:\n{out['reason']}"
                    self._put({"type": "user", "message": {"role": "user", "content": feedback}})
                    self.conversation.append(ModelMessage(role="user", content=feedback))
                    continue
                return await self._end("success")
            parts, ended = await tools
            self.conversation.append(ToolResultMessage(results=parts))
            if ended is not None:
                return await self._end(ended, is_error=ended != "success")
            while self._inputs and not self._interrupt:  # a message sent mid-turn joins at the boundary
                self._attach(self._inputs.pop(0))


def _on_claude(run, role: str = "worker", **options: Any) -> list[tuple[ClaudeAgentRuntime, FakeCli]]:
    """Put ``role``'s seat on production's ``SessionDriver`` over the Claude runtime, each session's
    transport a :class:`FakeCli`; returns the sessions built, in order."""
    sessions: list[tuple[ClaudeAgentRuntime, FakeCli]] = []

    def factory(unit: Any) -> ClaudeAgentRuntime:
        cli = FakeCli(unit, **options)
        runtime = ClaudeAgentRuntime(unit, transport=cli)
        cli.runtime = runtime
        sessions.append((runtime, cli))
        return runtime

    run.seats[role].driver = SessionDriver(run.seats[role], factory)
    return sessions


#: A turn of these tests takes well under a second of work: one stuck past this fails, with every
#: task's stack printed, instead of hanging the suite.
STUCK_S = 60


def _run(coro: Any) -> Any:
    async def bounded():
        try:
            return await asyncio.wait_for(coro, STUCK_S)
        except TimeoutError:
            for task in asyncio.all_tasks():
                task.print_stack()
            raise

    return asyncio.run(bounded())


def _kinds(turn) -> list[str]:
    return [e["event"].rsplit(".", 1)[-1] for e in turn.events]


def _lines(turn, kind: str) -> list[dict]:
    return [e["data"] for e in turn.events if e["event"].endswith(f".{kind}")]


def test_a_worker_files_through_the_door_over_the_sdks_mcp_server(tmp_path):
    """Each report call reaches the door over the SDK's MCP server after the CLI's ``PreToolUse``
    hook, under the CLI's own call id; the accepted ``turn_end`` interrupts the session (ruling C6),
    the turn files, and the session is kept for a resume."""
    write, _, end = report_tools("worker")

    async def go():
        async with open_run(tmp_path) as run:
            sessions = _on_claude(run)
            turn = await run.turn("worker", run.file_script("worker"))
            return turn, sessions

    turn, [(runtime, cli)] = _run(go())
    assert turn.filed, turn.error
    assert [r.name for r in turn.tool_results] == [write, end]
    calls = _lines(turn, "tool_call")
    assert [c["tool"] for c in calls] == [write, end]
    assert all(not c.get("call_id_minted") for c in calls)
    ids = [c["tool_call_id"] for c in calls]
    # The hook answered before the call reached the door, and the door's lines carry its id.
    assert [e for e in cli.log if e[0] in ("pre", "mcp")] == [
        ("pre", ids[0]), ("mcp", write), ("pre", ids[1]), ("mcp", end)]
    # Each hook was asked while its response still streamed, and answered only after the response
    # ended (the Request read by the driver before any of its calls reaches the door).
    order = [e for e in cli.log if e[0] in ("ask_pre", "pre", "message_stop")]
    assert order == [("ask_pre", ids[0]), ("message_stop",), ("pre", ids[0]),
                     ("ask_pre", ids[1]), ("message_stop",), ("pre", ids[1])], order
    # The acceptance stops the turn after turn_end returned (its PostToolUse hook), so the CLI
    # records the door's answer, never a rejection; no interrupt reaches the CLI.
    assert ("post_stop", end) in cli.log and ("interrupt",) not in cli.log and runtime.requests == 2
    (filed,) = [p for m in cli.conversation if isinstance(m, ToolResultMessage) for p in m.results
                if p.name == end]
    assert not filed.is_error and filed.content == turn.tool_results[-1].text
    assert "filed" in _kinds(turn) and "no_report" not in _kinds(turn)


def test_the_door_serves_no_basic_tool_and_the_agent_gets_claude_codes_own(tmp_path):
    """Ruling R6: the worker's ``read_file``, web tools, shell and listing are Claude Code's
    (``tools=[...]``, the only limiter, [F12]); the door lists none of them over MCP."""
    async def go():
        async with open_run(tmp_path) as run:
            sessions = _on_claude(run)
            await run.turn("worker", run.file_script("worker"))
            return sessions

    [(runtime, cli)] = _run(go())
    assert not set(cli.tools) & BASIC_TOOLS and "turn_end" in cli.tools
    options = runtime._client.options
    assert sorted(options.tools) == ["Bash", "Glob", "Grep", "Read", "WebFetch", "WebSearch"]
    assert options.setting_sources == [] and options.env["DISABLE_COMPACT"] == "1"
    assert options.system_prompt == runtime.spec.system and options.cli_path.endswith("claude-jailed")


def test_the_runtimes_own_tool_calls_are_logs_and_mint_nothing(tmp_path):
    """Ruling R3: a ``Bash`` call is recorded as ``runtime_tool_call``/``runtime_tool_result``, never
    as a door call, and no receipt names it."""
    async def go():
        async with open_run(tmp_path) as run:
            _on_claude(run, native=lambda name, args: "listing: a b c")
            turn = await run.turn("worker", [("Bash", {"command": "ls"}), *run.file_script("worker")])
            return turn

    turn = _run(go())
    assert turn.filed, turn.error
    (call,) = _lines(turn, "runtime_tool_call")
    (result,) = _lines(turn, "runtime_tool_result")
    assert call["tool"] == "Bash" and json.loads(call["args"]) == {"command": "ls"}
    assert result["tool"] == "Bash" and result["text"] == "listing: a b c" and not result["is_error"]
    assert "Bash" not in [c["tool"] for c in _lines(turn, "tool_call")]


def test_a_stop_without_turn_end_is_nudged_inside_the_sdk_turn_by_its_stop_hook(tmp_path):
    """The CLI's Stop hook asks the driver's stop policy once the last request was read: the nudge
    blocks the stop, the same SDK turn goes on and files (one result only)."""
    from auto_research.guard import exit as guard_exit

    async def go():
        async with open_run(tmp_path) as run:
            sessions = _on_claude(run)
            answer = "I have finished the analysis and everything is consistent with the request."
            turn = await run.turn("worker", [answer, *run.file_script("worker")])
            return turn, sessions

    turn, [(runtime, cli)] = _run(go())
    assert turn.filed, turn.error
    assert ("stop_hook", "block") in cli.log
    assert [e for e in cli.log if e[0] == "result"] == [("result", "success")]
    assert any(guard_exit.TERMINAL_REQUIRED_NUDGE in str(getattr(m, "content", ""))
               for m in cli.conversation)
    assert "nudge" in _kinds(turn) and "silent_turn" in _kinds(turn)


def test_a_text_sent_mid_turn_is_read_by_the_next_request_and_shown_once(tmp_path):
    """A text the driver steers into the SDK turn joins the CLI's conversation at the next tool
    boundary; its echo is its ``TextSampled``, so the turn files with nothing handed back."""
    async def go():
        async with open_run(tmp_path) as run:
            sessions = _on_claude(run)
            unit = run.unit("worker")
            script = run.file_script("worker")

            def deliver(sent):
                run.control.add_steer(unit, "the mid-turn note QUAGGA", sender="runtime", kind="notice")
                return ("list_peers", {})

            turn = await run.turn("worker", [deliver, *script])
            return turn, sessions, run.control.peek_inbox(unit)

    turn, [(runtime, cli)], inbox = _run(go())
    assert turn.filed, turn.error
    assert any(e[0] == "echo" and "QUAGGA" in e[1] for e in cli.log)
    assert not inbox
    shown = [e for e in turn.events if "QUAGGA" in json.dumps(e.get("data", {}))
             and e["event"].rsplit(".", 1)[-1] in ("notice", "steer", "message")]
    assert len(shown) == 1, shown


def test_a_text_the_cli_took_only_after_the_result_runs_as_a_stray_turn_and_is_dropped(tmp_path):
    """A text steered as the turn ends that the CLI had not taken starts a CLI turn of its own after
    the result (the CLI's queue): the runtime interrupts that stray turn and none of its events reach
    the driver; the next unit turn starts on its own session's events."""
    async def go():
        async with open_run(tmp_path) as run:
            sessions = _on_claude(run)
            runtime_holder: list = []
            script = run.file_script("worker")

            async def late(sent):
                # Steered while the report is being written, after the boundary that would attach it.
                runtime, cli = sessions[0]
                token = await runtime.steer("the late note OKAPI")
                runtime_holder.append(token)
                return script[1](sent) if callable(script[1]) else script[1]

            turn = await run.turn("worker", [script[0], late])
            for _ in range(50):
                await asyncio.sleep(0)
            return turn, sessions, runtime_holder

    turn, [(runtime, cli)], tokens = _run(go())
    assert turn.filed, turn.error
    assert tokens and tokens[0] is not None
    results = [e for e in cli.log if e[0] == "result"]
    assert len(results) == 2  # the filed turn, then the stray one the runtime interrupted
    assert any(e[0] == "echo" and "OKAPI" in e[1] for e in cli.log)
    assert runtime._events.empty() and runtime.requests == 2


def test_a_provider_error_is_the_units_model_call_failed(tmp_path):
    """A turn the CLI ends with the API's status (401) is the provider's failure: the unit's
    ``ModelCallFailed``, account-wide, the session closed."""
    from auto_research.harness.loop import ModelCallFailed

    async def go():
        async with open_run(tmp_path) as run:
            sessions = _on_claude(run, error_status=401)
            turn = await run.turn("worker", [])
            return turn, sessions

    turn, [(runtime, cli)] = _run(go())
    assert isinstance(turn.error, ModelCallFailed) and turn.error.account_wide, turn.error
    assert runtime._client is None and "model_call_failed" in _kinds(turn)


def test_the_cost_of_each_sdk_turn_reaches_the_runs_meter(tmp_path):
    from auto_research.observability.costs import install_cost_meter

    async def go():
        async with open_run(tmp_path) as run:
            _on_claude(run)
            meter = install_cost_meter(run_id=run.seats["worker"].monitor.run_id,
                                       monitor=run.seats["worker"].monitor)
            turn = await run.turn("worker", run.file_script("worker"))
            return turn, meter

    turn, meter = _run(go())
    assert turn.filed, turn.error
    assert meter.total_usd == pytest.approx(0.01)


def test_launch_refuses_a_unit_member_pairing_claude_agent_sdk_with_another_vendor():
    """The SDK's CLI speaks the Anthropic dialect only (``HARNESS_ENDPOINTS``): a worker member naming
    it on another vendor's model is refused at launch, as the coder's pairing is."""
    from auto_research.sandbox.coder.harness import check_coder_harness_supported
    from tests.seats import seat, seated

    with seated(analyst_worker=seat("openai", "gpt-5.6-terra", harness="claude-agent-sdk")):
        with pytest.raises(ValueError, match="pairs openai with claude-agent-sdk, which does not exist"):
            check_coder_harness_supported()


# ── the runtime's own bookkeeping, message by message (stateless review AC, probes p1–p4) ───────


class _Client:
    """The SDK client's surface the runtime calls between messages: what it sent, nothing more."""

    def __init__(self) -> None:
        self.log: list[tuple] = []

    async def query(self, content: Any) -> None:
        self.log.append(("query", content if isinstance(content, str) else "<blocks>"))

    async def interrupt(self) -> None:
        self.log.append(("interrupt",))


def _bare() -> ClaudeAgentRuntime:
    unit = SimpleNamespace(agent_key="analyst_worker_0", role="analyst_worker",
                           model=SimpleNamespace(config=SimpleNamespace(provider="anthropic")))
    runtime = ClaudeAgentRuntime(unit)
    runtime._client = _Client()
    runtime.spec = SimpleNamespace(history=(), on_stop=None)
    return runtime


def _messages():
    from claude_agent_sdk import (
        AssistantMessage, ResultMessage, StreamEvent, SystemMessage, TextBlock, ToolResultBlock,
        ToolUseBlock, UserMessage,
    )

    def init():
        return SystemMessage(subtype="init", data={"session_id": "s"})

    def echo(text):
        return UserMessage(content=text)

    def event(e):
        return StreamEvent(uuid="u", session_id="s", event=e)

    def result(subtype="success", is_error=False):
        return ResultMessage(subtype=subtype, duration_ms=1, duration_api_ms=1, is_error=is_error,
                             num_turns=1, session_id="s")

    async def request(runtime, text="hi", calls=(), mid="m1"):
        await runtime._on(event({"type": "message_start", "message": {"id": mid, "usage": {}}}))
        await runtime._on(AssistantMessage(content=[TextBlock(text=text), *calls], model="x", message_id=mid))
        await runtime._on(event({"type": "message_delta",
                                 "delta": {"stop_reason": "tool_use" if calls else "end_turn"}, "usage": {}}))
        await runtime._on(event({"type": "message_stop"}))

    def tool_result(call_id, text, is_error=True):
        return UserMessage(content=[ToolResultBlock(tool_use_id=call_id, content=text, is_error=is_error)])

    return SimpleNamespace(init=init, echo=echo, result=result, request=request, tool_result=tool_result,
                           use=ToolUseBlock, assistant=AssistantMessage, text=TextBlock)


def _drain(runtime) -> list:
    out = []
    while not runtime._events.empty():
        out.append(runtime._events.get_nowait())
    return out


def _denied(answer: dict) -> bool:
    return (answer.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny"



def test_a_steer_never_echoed_by_the_result_is_handed_back_and_the_next_opening_stays_ours():
    """p1: the CLI never echoed a steer by our turn's result: it leaves the queue (handed back in
    full, ``keeps_unsampled`` false), so the session's next opening is still judged ours."""
    from auto_research.harness.runtime import Request, Stopped

    m = _messages()

    async def go():
        runtime = _bare()
        await runtime.send(ModelMessage(role="user", content="OPEN1"))
        await runtime._on(m.init())
        await runtime._on(m.echo("OPEN1"))
        assert await runtime.steer("STEER-A") is not None
        await m.request(runtime)
        await runtime._on(m.result())
        first = _drain(runtime)
        await runtime.send(ModelMessage(role="user", content="OPEN2"))
        await runtime._on(m.init())
        await runtime._on(m.echo("OPEN2"))
        await m.request(runtime)
        return runtime, first, _drain(runtime)

    runtime, first, second = _run(go())
    assert [type(e) for e in first] == [Request, Stopped] and not runtime.keeps_unsampled
    assert [type(e) for e in second] == [Request] and ("interrupt",) not in runtime._client.log


def test_an_opening_echoed_before_the_turns_init_is_still_ours():
    """p2: the init never resets whose turn it is (the CLI may echo the opening first)."""
    from auto_research.harness.runtime import Request, Stopped

    m = _messages()

    async def go():
        runtime = _bare()
        await runtime.send(ModelMessage(role="user", content="OPEN1"))
        await runtime._on(m.echo("OPEN1"))
        await runtime._on(m.init())
        await m.request(runtime)
        await runtime._on(m.result())
        return runtime, _drain(runtime)

    runtime, events = _run(go())
    assert [type(e) for e in events] == [Request, Stopped] and ("interrupt",) not in runtime._client.log


def test_after_our_interrupt_every_call_is_denied_and_a_door_call_in_flight_ends_the_turn_on_return():
    """p3 and review fix 2: once the turn is ending, a call of the CLI's own (``Bash``) or of ours is
    denied and no id reaches the door; an interrupt while a door call runs waits for its return,
    whose ``PostToolUse`` ends the turn (``continue: false``) with nothing sent to the CLI."""
    from auto_research.harness.runtime import Stopped

    m = _messages()

    async def go():
        runtime = _bare()
        runtime._getters = 1  # the driver waits on its next event
        await runtime.send(ModelMessage(role="user", content="OPEN1"))
        await runtime._on(m.init())
        await runtime._on(m.echo("OPEN1"))
        await m.request(runtime, calls=[m.use(id="t1", name=f"{PREFIX}turn_end", input={}),
                                        m.use(id="t2", name="Bash", input={"command": "touch x"})])
        _drain(runtime)
        runtime._getters = 1
        door = await runtime._pre_tool({"tool_name": f"{PREFIX}turn_end", "tool_input": {}}, "t1", None)
        await runtime.interrupt()  # the guard accepted turn_end while its call runs
        bash = await runtime._pre_tool({"tool_name": "Bash", "tool_input": {"command": "touch x"}}, "t2", None)
        post = await runtime._post_tool({"tool_name": f"{PREFIX}turn_end"}, "t1", None)
        await runtime._on(m.result())
        return runtime, door, bash, post, _drain(runtime)

    runtime, door, bash, post, events = _run(go())
    assert door == {} and _denied(bash) and runtime._door_ids == {"t1"}
    assert post == {"continue_": False, "stopReason": "The turn has ended."}
    assert runtime._client.log == [("query", "OPEN1")]  # no interrupt reached the CLI
    (stopped,) = events
    assert isinstance(stopped, Stopped) and stopped.interrupted


def test_an_opening_a_stray_took_in_is_not_sent_again_once_our_turn_was_interrupted():
    """p4: a stray turn (a late steer) took in our resumed opening; our turn is interrupted before
    the stray ended: at its result our turn ends (``Stopped``), and nothing is sent again."""
    from auto_research.harness.runtime import Stopped

    m = _messages()

    async def go():
        runtime = _bare()
        await runtime.send(ModelMessage(role="user", content="OPEN1"))
        await runtime._on(m.init())
        await runtime._on(m.echo("OPEN1"))
        await runtime.steer("LATE")
        await m.request(runtime)
        await runtime._on(m.result())
        _drain(runtime)
        await runtime.send(ModelMessage(role="user", content="OPEN2"))
        await runtime._on(m.init())
        await runtime._on(m.echo("LATE"))  # the stray's opening: interrupted at once
        await runtime._on(m.echo("OPEN2"))  # it took our opening in at a boundary
        await runtime.interrupt()           # our driver stops the resumed turn
        await asyncio.sleep(0)
        await runtime._on(m.result("error_during_execution", True))
        return runtime, _drain(runtime)

    runtime, events = _run(go())
    assert runtime._client.log.count(("query", "OPEN2")) == 1  # never sent again
    (stopped,) = events
    assert isinstance(stopped, Stopped) and stopped.interrupted and not runtime._in_turn


def test_a_response_with_no_stream_events_is_one_request_and_an_unknown_door_name_is_answered():
    """Review fix 3: a whole assistant message carrying its stop (no stream events) closes its
    request. Minor: the CLI's answer to a ``mcp__guard__`` name no door serves answers that call
    in the driver's transcript (a ``ToolResult``), so the request's last result is in."""
    from auto_research.harness.runtime import Request, ToolResult

    m = _messages()

    async def go():
        runtime = _bare()
        await runtime.send(ModelMessage(role="user", content="OPEN1"))
        await runtime._on(m.init())
        await runtime._on(m.echo("OPEN1"))
        await runtime._on(m.assistant(content=[m.use(id="t9", name=f"{PREFIX}nope", input={})], model="x",
                                      message_id="m1", stop_reason="tool_use"))
        await runtime._on(m.tool_result("t9", "No such tool available: mcp__guard__nope"))
        return _drain(runtime)

    request, answer = _run(go())
    assert isinstance(request, Request) and [c.name for c in request.response.tool_calls] == ["nope"]
    assert isinstance(answer, ToolResult) and answer.name == "nope" and answer.is_error


#: What the Claude CLI shows of an MCP tool's description; it cuts the rest (stateless review AC).
CLI_DESCRIPTION_LIMIT = 2048


def test_every_tool_a_units_door_serves_is_described_within_what_the_cli_shows(tmp_path):
    """Each role's door, served over MCP for a filing turn on this runtime, lists every tool with a
    description of at most 2048 characters (the report layouts ride the arguments); the lead's
    report tools with their brief layout too."""
    from auto_research.agents.react import (
        LEAD_REPORT_FIELDS, LEAD_STATUS_VALUES, edit_report_tool_def, write_report_tool_def,
    )

    async def go():
        described: dict[tuple[str, str], str] = {}
        async with open_run(tmp_path) as run:
            for role in ("reviewer", "librarian", "worker", "lead"):
                sessions = _on_claude(run, role)
                turn = await run.turn(role, run.file_script(role))
                assert turn.filed, (role, turn.error)
                for _, cli in sessions:
                    described.update({(role, name): text for name, text in cli.described.items()})
        return described

    described = _run(go())
    assert {role for role, _ in described} == {"reviewer", "librarian", "worker", "lead"}
    for tool in (edit_report_tool_def(LEAD_REPORT_FIELDS, LEAD_STATUS_VALUES, briefs=True),
                 write_report_tool_def(LEAD_REPORT_FIELDS, LEAD_STATUS_VALUES, briefs=True)):
        described[("lead+briefs", tool["name"])] = tool["description"]
    over = {key: len(text) for key, text in described.items() if len(text) > CLI_DESCRIPTION_LIMIT}
    assert not over, over


# ── rulings (a) and (b): the unit's environment and its runtime's tool-name note ────────────────


@pytest.mark.slow
def test_an_executing_units_sdk_process_starts_in_its_default_environment(tmp_path):
    """Ruling (a): the launcher of a worker's SDK process starts it, inside its jail, in the
    environment its REPL and shell run in: that environment's ``bin`` first on ``PATH``, its
    ``python`` the one a bare ``python`` finds, the toolkit on ``PYTHONPATH``, the member's pass-list
    kept and nothing else of this process. The binary here prints what it was started with."""
    import os
    import subprocess

    from auto_research.units.runtimes import agent_jail, agent_launcher

    probe = tmp_path / "bin" / "probe"
    probe.parent.mkdir()
    probe.write_text('#!/bin/sh\necho "PATH=$PATH"\necho "PY=$(command -v python)"\n'
                     'echo "PP=$PYTHONPATH"\necho "SW=$DISABLE_COMPACT"\necho "LEAK=$AR_TEST_LEAK"\n')
    probe.chmod(0o755)

    async def go():
        async with open_run(tmp_path / "run") as run:
            worker = run.seats["worker"]
            place = agent_jail(worker, label="probe")
            folder = tmp_path / "launch"
            folder.mkdir()
            launcher, env = agent_launcher(worker, worker.model.config, str(probe), place.policy, folder,
                                           {"DISABLE_COMPACT": "1"})
            child = {**os.environ, **env, "AR_TEST_LEAK": "secret"}
            done = subprocess.run([str(launcher)], env=child, capture_output=True, text=True, timeout=60,
                                  cwd=place.cwd if place.cwd != place.policy.home_at else str(place.home))
            return worker.sandbox.environment, worker.sandbox._toolkit_root, done

    environment, root, done = _run(go())
    assert done.returncode == 0, done.stderr
    lines = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
    assert lines["PATH"].split(":")[0] == str(environment.prefix / "bin"), lines
    assert lines["PY"] == str(environment.prefix / "bin" / "python"), lines
    assert str(root) in lines["PP"].split(":") and lines["SW"] == "1" and lines["LEAK"] == "", lines


def test_a_unit_on_this_runtime_reads_its_tool_name_note_after_the_conventions():
    """Ruling (b): a unit whose member names claude-agent-sdk reads ``prompts/runtime_claude-agent-sdk.md``
    between ``conventions.md`` and its role's prompt, rendered for the tools it holds (re-review
    item 5); on our own loop it reads no note."""
    from auto_research.agents.prompts import load_prompt, prompts_dir, render_note
    from auto_research.agents.roles import AnalystWorkerAgent
    from auto_research.units.definitions import definition_of
    from auto_research.units.runtimes import note_tools
    from tests.seats import seat, seated

    raw = (prompts_dir() / "runtime_claude-agent-sdk.md").read_text(encoding="utf-8").strip()
    note = render_note(raw, note_tools(definition_of("analyst_worker")))
    conventions = (prompts_dir() / "conventions.md").read_text(encoding="utf-8").strip()
    with seated(analyst_worker=seat("anthropic", "claude-sonnet-5", harness="claude-agent-sdk")):
        on_sdk = AnalystWorkerAgent().prompt
    with seated(analyst_worker=seat("anthropic", "claude-sonnet-5")):
        on_ours = AnalystWorkerAgent().prompt
    assert on_sdk.index(conventions) < on_sdk.index(note)
    assert "## Your tools on this runtime" not in on_ours and on_ours == load_prompt("analyst_worker")
    assert "mcp__guard__turn_end" in note


@pytest.mark.parametrize("runtime", ["claude-agent-sdk", "openai-codex"])
def test_each_roles_runtime_note_names_only_the_tools_it_holds(runtime):
    """Re-review item 5: the note is rendered from what the unit holds: the librarian (no basic tool)
    is told of no shell or reader; the reviewer of a reader and the web, never of a shell for `bash`
    (Codex reads files with its shell command); the worker of its shell, and that ``use_env`` moves its REPL while that shell stays in its default
    environment."""
    from auto_research.agents.prompts import load_prompt
    from auto_research.units.definitions import definition_of
    from auto_research.units.runtimes import note_tools

    def note(role: str, definition: str) -> str:
        text = load_prompt(role, runtime=runtime, tools=note_tools(definition_of(definition)))
        start = text.index("## Your tools on this runtime")
        return text[start:text.index("\n\n#", start + 1) if "\n\n#" in text[start + 1:] else None]

    shell = {"claude-agent-sdk": "`Bash`", "openai-codex": "`shell_command`"}[runtime]
    librarian = note("librarian_io", "librarian_io")
    reviewer = note("reviewer", "reviewer")
    worker = note("analyst_worker", "analyst_worker")
    assert shell not in librarian and "web_fetch" not in librarian and "basic tools" not in librarian
    assert "say `bash`" not in reviewer and "where these instructions say `web`" in reviewer
    assert shell in worker and "say `bash`" in worker and "`use_env` switches the environment of your REPL" in worker
    assert "use_env" not in reviewer


def test_a_seat_moving_the_unit_to_another_runtime_rebuilds_its_note():
    """Re-review item 4: a seat whose model role is on another runtime (or holds other tools) gets a
    prompt with that runtime's note, though its prompt file is the same."""
    from auto_research.agents.roles import AnalystWorkerAgent
    from auto_research.graph.runtime import _run_on_seat
    from tests.seats import seat, seated

    with seated(analyst_worker=seat("anthropic", "claude-sonnet-5"),
                reviewer=seat("anthropic", "claude-sonnet-5", harness="claude-agent-sdk")):
        worker = AnalystWorkerAgent()
        before = worker.prompt
        moved = worker.definition.model_copy(update={"model": "reviewer"})
        _run_on_seat(worker, SimpleNamespace(definition=moved))
    assert "## Your tools on this runtime" not in before
    assert "## Your tools on this runtime" in worker.prompt and "`Bash`" in worker.prompt


@pytest.mark.slow
def test_the_real_cli_starts_in_the_units_jail_and_environment_and_answers_the_handshake(tmp_path):
    """The session's real CLI process, started through its launcher (the jail over the worker's reach,
    its default environment's activation) by the SDK's own transport, answers the SDK's initialize
    request; no model is called (no network spend)."""
    from auto_research.units.runtime import SessionDoor, SessionSpec

    async def go():
        async with open_run(tmp_path) as run:
            worker = run.seats["worker"]
            runtime = ClaudeAgentRuntime(worker)
            spec = SessionSpec(unit=worker, system="You are a test.", history=(), door=SessionDoor(),
                               on_stop=lambda stop, content: None)
            try:
                await runtime.start(spec)
                info = await runtime._client.get_server_info()
            finally:
                await runtime.close()
            return info

    info = _run(go())
    assert info and info.get("commands") is not None, info


def test_every_registered_unit_runtime_has_its_tool_name_note():
    """Ruling (b): a note is read only when its file exists (a test's scripted runtime has none), so
    every runtime a member may name (``units.runtime.RUNTIMES``) must ship its note."""
    from auto_research.agents.prompts import prompts_dir, runtime_filename
    from auto_research.units.runtime import RUNTIMES

    missing = [name for name in RUNTIMES if not (prompts_dir() / runtime_filename(name)).is_file()]
    assert RUNTIMES and not missing, missing


def test_a_native_result_goes_to_the_driver_from_its_hook_and_is_held_until_checked():
    """OR review (B): the CLI streams a call's result only after its PostToolUse hook answered, so
    the hook hands the CLI's own tool's result to the driver (``ToolResult``) and holds it until the
    driver has read it and run its caps check (``SessionSpec.checked``); the streamed copy is not
    handed over twice."""
    from auto_research.harness.runtime import Request, ToolResult

    m = _messages()

    async def go():
        runtime = _bare()
        gate = asyncio.Event()
        asked: list[str] = []

        async def checked(call_id: str) -> None:
            asked.append(call_id)
            await gate.wait()

        runtime.spec = SimpleNamespace(history=(), on_stop=None, checked=checked)
        runtime._getters = 1
        await runtime.send(ModelMessage(role="user", content="OPEN1"))
        await runtime._on(m.init())
        await runtime._on(m.echo("OPEN1"))
        await m.request(runtime, calls=[m.use(id="b1", name="Bash", input={"command": "ls"})])
        hook = asyncio.ensure_future(runtime._post_tool(
            {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_response": {"stdout": "a b"}}, "b1", None))
        await asyncio.sleep(0)
        held = not hook.done()
        gate.set()
        answer = await hook
        await runtime._on(m.tool_result("b1", "a b", is_error=False))
        return held, asked, answer, _drain(runtime)

    held, asked, answer, events = _run(go())
    assert held and asked == ["b1"] and answer == {}
    assert [type(e) for e in events] == [Request, ToolResult]
    assert events[1].text == "a b" and not events[1].is_error


def test_the_librarian_keeps_its_own_web_fetch_on_either_sdk(tmp_path):
    """Re-review item 2: the door omits only what the unit holds as a basic tool, by its tool sets
    (``units.runtimes.basic_tools``): the librarian's literature ``web_fetch`` stays ours, on the
    Claude runtime and with the Codex runtime's own ``omit``."""
    from auto_research.units.runtimes import basic_tools
    from auto_research.units.runtimes.openai_codex import CodexRuntime
    from tests.runtimes import ScriptedRuntime

    async def go():
        async with open_run(tmp_path) as run:
            unit = run.seats["librarian"]
            sessions = _on_claude(run, "librarian")
            claude = await run.turn("librarian", run.file_script("librarian"))
            codex_omit = CodexRuntime(unit).omit
            listed: list = []

            def codex_like(seat):
                runtime = ScriptedRuntime(seat, native_tools=())
                runtime.omit = codex_omit
                original = runtime.start

                async def start(spec):
                    await original(spec)
                    listed.extend(d["name"] for d in spec.door.list_tools())
                runtime.start = start
                return runtime

            unit.driver = SessionDriver(unit, codex_like)
            codex = await run.turn("librarian", run.file_script("librarian"))
            return claude, sessions, codex, listed, unit.definition, codex_omit

    claude, [(runtime, cli)], codex, listed, definition, codex_omit = _run(go())
    assert claude.filed and codex.filed, (claude.error, codex.error)
    assert "web_fetch" not in codex_omit and "web_fetch" not in basic_tools(definition)
    assert "web_fetch" in cli.tools and "web_fetch" in listed
    assert runtime._client is None or not runtime._client.options.tools  # no basic tool of the CLI's


def test_the_shell_prefix_hides_the_model_key_from_the_clis_shell(tmp_path):
    """Re-review item 7 (parity with Codex): the CLI runs each shell command through
    ``CLAUDE_CODE_SHELL_PREFIX`` (measured: ``logs/dev/ac/probe_shell_prefix.log``), the session's
    script, which unsets the model's key variables before ``bash`` runs the command."""
    import subprocess

    from auto_research.units.runtimes.claude_agent_sdk import _shell_prefix

    prefix = _shell_prefix(tmp_path, SimpleNamespace(key_env="MY_CLAUDE_KEY"))
    env = {"PATH": "/usr/bin:/bin", "ANTHROPIC_API_KEY": "k1", "ANTHROPIC_AUTH_TOKEN": "k2",
           "MY_CLAUDE_KEY": "k3", "AR_KEEP": "kept"}
    done = subprocess.run([str(prefix), "env; echo ran"], env=env, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0 and "ran" in done.stdout, done.stderr
    assert "k1" not in done.stdout and "k2" not in done.stdout and "k3" not in done.stdout
    assert "AR_KEEP=kept" in done.stdout


def test_the_session_hands_the_cli_its_shell_prefix_bound_in_the_jail(tmp_path):
    """The session's options carry the prefix, a script in its runtime-owned launch folder, which
    the CLI's jail binds read-only."""
    from pathlib import Path

    async def go():
        async with open_run(tmp_path) as run:
            sessions = _on_claude(run)
            await run.turn("worker", run.file_script("worker"))
            (runtime, _), = sessions
            prefix = Path(runtime._options.env["CLAUDE_CODE_SHELL_PREFIX"])
            launcher = Path(runtime._options.cli_path).read_text()
            return runtime, prefix, prefix.read_text(), launcher

    runtime, prefix, script, launcher = _run(go())
    assert prefix.parent == runtime._launch and "unset" in script and "ANTHROPIC_API_KEY" in script
    assert f"--ro-bind {prefix.parent.resolve()} {prefix.parent.resolve()}" in launcher


def test_a_deferred_interrupt_reaches_the_cli_before_the_driver_gives_up():
    """Re-review item 11: with a door call in flight, the deferred interrupt falls back to the CLI's
    own interrupt within half the driver's wait (both counted from our interrupt)."""
    from auto_research.harness.driven import INTERRUPT_TIMEOUT_S
    from auto_research.units.runtimes import claude_agent_sdk as module

    assert module.INTERRUPT_FALLBACK_S < INTERRUPT_TIMEOUT_S

    async def go(monkeypatch_value: float):
        runtime = _bare()
        await runtime.send(ModelMessage(role="user", content="OPEN1"))
        runtime._flight.add("t1")  # a door call runs
        original = module.INTERRUPT_FALLBACK_S
        module.INTERRUPT_FALLBACK_S = monkeypatch_value
        try:
            await runtime.interrupt()
            early = list(runtime._client.log)
            await asyncio.sleep(monkeypatch_value * 5)
        finally:
            module.INTERRUPT_FALLBACK_S = original
        return early, runtime._client.log

    early, late = _run(go(0.01))
    assert ("interrupt",) not in early and ("interrupt",) in late

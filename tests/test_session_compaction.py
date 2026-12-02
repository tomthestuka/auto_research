"""Our compaction on a unit that runs on another agent runtime (Phase 3 step 3, row CX; CLAUDE.md
§9.12, ruling R2 of 2026-11-22).

Driven through production: the worker seat built by the freeze suite's drivers as ``run_research``
builds it, its turn through its entry point (``Run.turn``), on production's ``SessionDriver`` and
``DrivenTurn``, with the unit's own context host (``units.runtime.session_context``: the record
built by ``harness.context`` from the shadow transcript, the sections from the runtime's fork). The
runtime is ``tests.runtimes.ScriptedRuntime`` (quick), the real ``ClaudeAgentRuntime`` over the
CLI's faked transport (quick), and the real ``CodexRuntime`` on the real jailed app-server over a
scripted Responses API (slow). Faked is only what lies outside the code under test: the provider
network, the CLI's side of its stream.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from typing import Any

import pytest

from auto_research.agents.prompts import load_prompt
from auto_research.env import CompactionConfig
from auto_research.harness import context
from auto_research.models.types import ModelMessage, ModelResponse, ModelUsage, ToolCall
from auto_research.units.runtime import COMPACTING, COMPACTING_EVENT, SessionDriver, session_context
from tests.invariants.drivers import open_run, report_content, report_tools
from tests.runtimes import scripted

RULING = "keep the band at 2-8 keV and say so in the report"
PEER = "which band did you fit, and with which model?"
DONE = "Listed the peers; nothing fitted yet."


@pytest.fixture(autouse=True)
def _no_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


def _compaction(monkeypatch: pytest.MonkeyPatch, **kw: Any) -> None:
    cfg = CompactionConfig(enabled=True, **kw)
    monkeypatch.setattr("auto_research.env.compaction_config", lambda: cfg)


def _window(unit: Any, tokens: int = 100_000, max_tokens: int = 8_000) -> None:
    """The seat's member with its forced line at ``tokens - max_tokens - 13k``. The output reserve
    is its adapter's (``providers.output_limit``: 20k for every member here, Anthropic's 21k cap
    or none), so the window is set ``20k - max_tokens`` above ``tokens``."""
    member = unit.model.config.model_copy(update={"context_tokens": tokens + 20_000 - max_tokens})
    unit.model = dataclasses.replace(unit.model, config=member)


def _sections(**over: Any) -> dict:
    return {"analysis": "pass", "done": DONE, "open_items": "The fit the human asked for.",
            "current_work": f"Answering the human: \"{RULING}\".", "next_steps": "File the report.",
            "trajectory": "Because the task asked for a fit, therefore I looked at the team first.",
            "needed": [], "paper_digests": [], **over}


def _kinds(turn: Any) -> list[str]:
    return [e["event"].rsplit(".", 1)[-1] for e in turn.events]


def _lines(turn: Any, kind: str) -> list[dict]:
    return [e["data"] for e in turn.events if e["event"].endswith("." + kind)]


def _compactions(turn: Any) -> list[dict]:
    return [e["data"] for e in turn.events if e["event"].endswith(".compaction")]


def _record_of(messages: list) -> str:
    (record,) = [m for m in messages if context.is_compaction_message(m)]
    return record.content


# ── on the scripted runtime ────────────────────────────────────────────────────────────────


def test_a_forced_compaction_restarts_the_session_on_the_record(tmp_path, monkeypatch):
    """A request whose prompt passes the forced line: at the next iteration's top (the door holding
    its result) the runtime is interrupted, its own fork writes the sections, code writes the record
    from the shadow transcript (the human's ruling and the peer's question word for word, a stub per
    call, the resume line), and the session restarts seeded ``[system, task, record]``: the next
    request reads exactly that, and the turn files."""
    _compaction(monkeypatch)

    async def go():
        async with open_run(tmp_path) as run:
            factory = scripted()
            unit = run.seats["worker"]
            unit.driver = SessionDriver(unit, factory)
            _window(unit)  # the forced line: 100k - 8k - 13k = 79k
            key = run.unit("worker")

            def first(sent):
                run.control.add_steer(key, RULING, sender="human", kind="steer")
                run.control.add_steer(key, PEER, sender="analyst_lead", kind="message")
                return ModelResponse(stop="tool_use", content="I look at the team first.",
                                     tool_calls=[ToolCall(id="c1", name="list_peers", arguments={})],
                                     usage=ModelUsage(input_tokens=60_000))

            def second(sent):
                # The texts reach the runtime with this request, whose prompt passes the line; its
                # call runs a toolkit tool, whose output the runtime receipts.
                name, arguments = run.evidence_steps("worker")[0](sent)
                return ModelResponse(stop="tool_use", tool_calls=[
                    ToolCall(id="c2", name=name, arguments=arguments)], usage=ModelUsage(input_tokens=90_000))

            fork = ModelResponse(stop="end_turn", parsed=_sections())
            turn = await run.turn("worker", [first, second, fork, *run.file_script("worker")])
            (result,) = [r for r in run.receipts.receipts(kind="result") if r.toolkit]
            return turn, factory.sessions, run._model("worker").sent, result.handle

    turn, (session,), sent, handle = asyncio.run(go())
    assert turn.filed, turn.error
    (data,) = _compactions(turn)
    assert data["trigger"] == "forced" and data["mode"] == "fork", data
    # The fork: the session's own model over its conversation, the compaction instruction last.
    (instruction,) = session.forks
    assert instruction.startswith(load_prompt("session_compactor"))
    assert instruction.endswith("Write the compaction record now.")
    # The session restarted on [task]; the record opened its next SDK turn.
    (history,) = session.reseeds
    assert len(history) == 1 and history[0].role == "user" and not context.is_compaction_message(history[0])
    after = sent[3]  # the request after the fork: write_report
    system, task, record = after.messages
    assert system.role == "system" and task.content == history[0].content
    assert context.is_compaction_message(record) and session.sent[-1] == record.content
    text = record.content
    assert text.startswith(context.COMPACTION_HEAD)
    assert context.H_PINNED in text and RULING in text.split(context.H_PINNED, 1)[1]
    assert context.H_THREAD in text and PEER in text.split(context.H_THREAD, 1)[1]
    calls = text.split(context.H_CALLS, 1)[1]
    assert "] list_peers → no receipt\n" in calls and f"→ {handle}\n" in calls  # each names its receipt
    assert DONE in text.split(context.H_STANDS, 1)[1]
    assert context.RESUME_LINE in text.rsplit("\n\n", 1)[1]
    # Nothing of the earlier rounds is carried: no assistant turn, no tool round.
    assert all(isinstance(m, ModelMessage) for m in after.messages)
    assert "compaction" in _kinds(turn) and "no_report" not in _kinds(turn)


def test_a_call_the_runtime_makes_while_it_is_stopped_for_the_record_is_not_run(tmp_path, monkeypatch):
    """The door runs nothing while the runtime's turn is stopped for a compaction: a call reaching it
    then is answered with :data:`COMPACTING`, writes no line and has no place in the record."""
    _compaction(monkeypatch)
    seen: list[str] = []

    async def go():
        async with open_run(tmp_path) as run:
            factory = scripted()
            unit = run.seats["worker"]
            unit.driver = SessionDriver(unit, factory)
            _window(unit)
            first = ModelResponse(stop="tool_use", tool_calls=[
                ToolCall(id="c1", name="list_peers", arguments={})], usage=ModelUsage(input_tokens=90_000))

            async def fork(sent):
                # The runtime's turn is stopped and the fork is running: a late call of the
                # runtime's reaches the door now.
                _, outcome = await factory.sessions[0].spec.door.call("list_peers", {}, "late")
                seen.append(outcome.text)
                return ModelResponse(stop="end_turn", parsed=_sections())

            turn = await run.turn("worker", [first, fork, *run.file_script("worker")])
            return turn

    turn = asyncio.run(go())
    assert turn.filed, turn.error
    assert seen == [COMPACTING.format(name="list_peers")]
    calls = [e["data"] for e in turn.events if e["event"].endswith(".tool_call")]
    assert "late" not in [c.get("tool_call_id") for c in calls]
    (refused,) = _lines(turn, COMPACTING_EVENT)
    assert refused["tool"] == "list_peers" and refused["tool_call_id"] == "late"


@pytest.mark.parametrize("chars,compacts", [(4_000, False), (200_000, True)])
def test_the_trigger_reads_the_round_the_next_request_would_carry(tmp_path, monkeypatch, chars, compacts):
    """The forced trigger counts the round's results before the next request (as our loop's does): a
    60k-token prompt plus a 200k-character result of the runtime's own tool passes the 79k line;
    the same prompt with a short result does not."""
    _compaction(monkeypatch)

    async def go():
        async with open_run(tmp_path) as run:
            factory = scripted(native=lambda name, args: "x" * chars)
            unit = run.seats["worker"]
            unit.driver = SessionDriver(unit, factory)
            _window(unit)
            first = ModelResponse(stop="tool_use", usage=ModelUsage(input_tokens=60_000),
                                  tool_calls=[ToolCall(id="c1", name="Bash", arguments={"command": "cat big"})])
            fork = [ModelResponse(stop="end_turn", parsed=_sections())] if compacts else []
            turn = await run.turn("worker", [first, *fork, *run.file_script("worker")])
            return turn, run._model("worker").sent

    turn, sent = asyncio.run(go())
    assert turn.filed, turn.error
    assert [d["trigger"] for d in _compactions(turn)] == (["forced"] if compacts else [])
    if compacts:
        assert [m.role for m in sent[2].messages] == ["system", "user", "user"]
        record = sent[2].messages[2].content
        assert "x" * 1_000 not in record and "Bash → no receipt" in record  # an index line, no output


def test_a_request_the_runtime_makes_while_stopping_counts_for_nothing_and_is_recorded(tmp_path, monkeypatch):
    """A request the runtime still makes as it stops for the compaction: one line holds its text and
    calls, its own tool's call is logged, its door call is refused with a line of its own; it has
    no place in the record and spends nothing."""
    from auto_research.harness.driven import COMPACTION_DROPPED_EVENT
    from auto_research.harness.runtime import Request
    from tests.doubles import ScriptedRuntime

    class Late(ScriptedRuntime):
        async def interrupt(self) -> None:
            if not self.forks and not self.reseeds:
                late = ModelResponse(stop="tool_use", content="one more look first", tool_calls=[
                    ToolCall(id="n1", name="Bash", arguments={"command": "ls"}),
                    ToolCall(id="d1", name="list_peers", arguments={})])
                self.requests += 1
                self._emit(Request(late))
                await self.spec.door.call("list_peers", {}, "d1")
            await super().interrupt()

    _compaction(monkeypatch)

    async def go():
        async with open_run(tmp_path) as run:
            factory = scripted(Late)
            unit = run.seats["worker"]
            unit.driver = SessionDriver(unit, factory)
            _window(unit)
            first = ModelResponse(stop="tool_use", tool_calls=[
                ToolCall(id="c1", name="list_peers", arguments={})], usage=ModelUsage(input_tokens=90_000))
            fork = ModelResponse(stop="end_turn", parsed=_sections())
            turn = await run.turn("worker", [first, fork, *run.file_script("worker")])
            return turn, run._model("worker").sent

    turn, sent = asyncio.run(go())
    assert turn.filed, turn.error
    (dropped,) = _lines(turn, COMPACTION_DROPPED_EVENT)
    assert dropped["content"] == "one more look first"
    assert [c["tool"] for c in dropped["calls"]] == ["Bash", "list_peers"]
    assert [d["tool_call_id"] for d in _lines(turn, "runtime_tool_call")] == ["n1"]
    assert [d["tool_call_id"] for d in _lines(turn, COMPACTING_EVENT)] == ["d1"]
    assert "d1" not in [d["tool_call_id"] for d in _lines(turn, "tool_call")]
    assert "one more look first" not in _record_of(sent[2].messages)


def test_a_compaction_the_runtime_made_on_its_own_is_recorded_and_ours_follows(tmp_path, monkeypatch):
    """Codex may compact on its own (it cannot be switched off): the driver records it and runs our
    compaction at the next iteration's top, whatever the size, so the human's words are restated
    word for word again."""
    from auto_research.harness.driven import RUNTIME_COMPACTION_EVENT

    _compaction(monkeypatch)

    async def go():
        async with open_run(tmp_path) as run:
            factory = scripted()
            unit = run.seats["worker"]
            unit.driver = SessionDriver(unit, factory)
            _window(unit)

            def first(sent):
                factory.sessions[0].own_compactions += 1  # as Codex's contextCompaction item counts
                return ModelResponse(stop="tool_use", tool_calls=[
                    ToolCall(id="c1", name="list_peers", arguments={})], usage=ModelUsage(input_tokens=1_000))

            fork = ModelResponse(stop="end_turn", parsed=_sections())
            return await run.turn("worker", [first, fork, *run.file_script("worker")])

    turn = asyncio.run(go())
    assert turn.filed, turn.error
    (seen,) = _lines(turn, RUNTIME_COMPACTION_EVENT)
    assert seen["count"] == 1
    assert [d["trigger"] for d in _compactions(turn)] == [RUNTIME_COMPACTION_EVENT]


def test_a_runtime_that_does_not_stop_in_time_is_compacted_by_code_and_restarted(tmp_path, monkeypatch):
    """A runtime that does not stop within the bound: recorded, the record written by code alone (no
    fork of a session still running), the session restarted on it, and the turn goes on."""
    from auto_research.harness.driven import STOP_TIMEOUT_EVENT
    from tests.doubles import ScriptedRuntime

    class Stuck(ScriptedRuntime):
        async def interrupt(self) -> None:
            if self.reseeds:  # the restarted session stops as asked
                await super().interrupt()
            # before it, the interrupt is taken and never acted on

        async def _model(self, conversation: list, definitions: list[dict]) -> Any:
            if self.requests and not self.reseeds:
                await asyncio.Event().wait()  # its next request never returns
            return await super()._model(conversation, definitions)

    _compaction(monkeypatch)
    monkeypatch.setattr("auto_research.harness.driven.INTERRUPT_TIMEOUT_S", 0.5)

    async def go():
        async with open_run(tmp_path) as run:
            factory = scripted(Stuck)
            unit = run.seats["worker"]
            unit.driver = SessionDriver(unit, factory)
            _window(unit)
            first = ModelResponse(stop="tool_use", tool_calls=[
                ToolCall(id="c1", name="list_peers", arguments={})], usage=ModelUsage(input_tokens=90_000))
            turn = await run.turn("worker", [first, *run.file_script("worker")])
            return turn, factory.sessions

    turn, (session,) = asyncio.run(go())
    assert turn.filed, turn.error
    assert _lines(turn, STOP_TIMEOUT_EVENT)
    (data,) = _compactions(turn)
    assert data["mode"] == "code" and not session.forks and len(session.reseeds) == 1


def test_our_forced_line_sits_below_where_codex_compacts_on_its_own(tmp_path, monkeypatch):
    """Codex cannot switch its own compaction off (spike P2.5): the session's window ends where Codex
    would compact (``compacts_at``, from the window it reported), so our forced trigger fires on a
    prompt Codex would still carry; below the line nothing fires."""
    from auto_research.units.runtimes.openai_codex import OWN_COMPACTION_SHARE, CodexRuntime

    _compaction(monkeypatch)

    async def go():
        async with open_run(tmp_path) as run:
            unit = run.seats["worker"]
            _window(unit, tokens=400_000, max_tokens=8_000)  # our own window, larger than Codex's
            runtime = CodexRuntime(unit)
            runtime._window = 258_400  # what Codex reports for a 272k catalog window (95%)
            host = session_context(unit, runtime)
            own = runtime.compacts_at
            assert own == int(258_400 * OWN_COMPACTION_SHARE)
            messages = [ModelMessage(role="system", content="s"), ModelMessage(role="user", content="t"),
                        ModelResponse(stop="tool_use", tool_calls=[ToolCall(id="c", name="x", arguments={})])]

            def due(prompt: int) -> str | None:
                session = context.open_session(messages, {})
                session.update(prompt_tokens=prompt, sent_len=len(messages))
                return context.compaction_due(host, messages, session, definitions=[])[0]

            # The session's window is Codex's; the reserve is the member's adapter's (20k).
            line = own - context.OUTPUT_RESERVE_TOKENS - context.FORCED_MARGIN_TOKENS
            return own, line, due(line - 1), due(line), due(own - 1)

    own, line, below, at, near = asyncio.run(go())
    assert line < own
    assert below is None and at == "forced" and near == "forced"


# ── on the Claude runtime (the CLI's side of its stream faked) ────────────────────────────


class ForkCli:
    """The CLI's side of a fork process (``resume`` + ``fork_session``): it answers the SDK's
    initialize, and the one message it is sent with a result carrying ``answer`` as its
    ``structured_output`` (spike P1, item 6; ``None``: a result without one). ``asked``: what it
    was sent."""

    def __init__(self, options: Any, answer: dict | None) -> None:
        self.options = options
        self.answer = answer
        self.asked: list[str] = []
        self._out: asyncio.Queue = asyncio.Queue()
        self._ready = False

    async def connect(self) -> None:
        self._ready = True

    async def write(self, data: str) -> None:
        for line in data.splitlines():
            if not line.strip():
                continue
            message = json.loads(line)
            if message.get("type") == "control_request":
                self._out.put_nowait({"type": "control_response", "response": {
                    "subtype": "success", "request_id": message["request_id"], "response": {}}})
            elif message.get("type") == "user":
                self.asked.append(message["message"]["content"])
                self._out.put_nowait({
                    "type": "result", "subtype": "success", "duration_ms": 1, "duration_api_ms": 1,
                    "is_error": False, "num_turns": 1, "session_id": "fork-session", "uuid": "r1",
                    "total_cost_usd": 0.02, "structured_output": self.answer})

    async def read_messages(self):
        while True:
            item = await self._out.get()
            if item is None:
                return
            yield item

    async def close(self) -> None:
        self._ready = False
        self._out.put_nowait(None)

    def is_ready(self) -> bool:
        return self._ready

    async def end_input(self) -> None:
        return None


@pytest.mark.parametrize("chars,compacts", [(4_000, False), (200_000, True)])
def test_a_claude_session_compacts_through_a_fork_of_its_own_and_a_new_cli_process(
        tmp_path, monkeypatch, chars, compacts):
    """On claude-agent-sdk, a request whose round passes the forced line (a 200k-character ``Bash``
    result; a short one does not): the sections come from a CLI process resuming a fork of the
    session (``resume`` = its session id, ``fork_session``, no tool but the structured output,
    ``schema`` as ``output_format``); a fork whose result holds no structured answer is asked once
    more; then the session restarts as a new CLI process whose first message is the task, then the
    record. The CLI's own compaction stays off."""
    from auto_research.units.runtimes.claude_agent_sdk import ClaudeAgentRuntime
    from tests.doubles import FakeClaudeCli

    _compaction(monkeypatch)
    processes: list[tuple[Any, Any]] = []
    answers: list[Any] = [None, _sections()]  # the first fork answers without a structured answer

    async def go():
        async with open_run(tmp_path) as run:
            unit = run.seats["worker"]
            _window(unit, tokens=60_000)  # the forced line: 60k - 8k - 13k = 39k
            runtimes: list[ClaudeAgentRuntime] = []

            def transport(options: Any) -> Any:
                if options.fork_session:
                    cli: Any = ForkCli(options, answers.pop(0))
                else:
                    cli = FakeClaudeCli(unit, native=lambda name, args: "x" * chars)
                    cli.runtime = runtimes[-1]
                processes.append((options, cli))
                return cli

            def factory(u: Any) -> ClaudeAgentRuntime:
                runtimes.append(ClaudeAgentRuntime(u, transport=transport))
                return runtimes[-1]

            unit.driver = SessionDriver(unit, factory)
            first = ModelResponse(stop="tool_use", tool_calls=[
                ToolCall(id="b1", name="Bash", arguments={"command": "cat big"}),
                ToolCall(id="p1", name="list_peers", arguments={})])
            turn = await run.turn("worker", [first, *run.file_script("worker")])
            return turn, run._model("worker").sent

    turn, sent = asyncio.run(go())
    assert turn.filed, turn.error
    if not compacts:
        assert not _compactions(turn) and len(processes) == 1
        return
    (data,) = _compactions(turn)
    assert data["trigger"] == "forced" and data["mode"] == "fork" and len(data["attempts"]) == 2, data
    assert data["sections"]["done"] == DONE
    (first, _), (fork_options, fork), (again, _), (second, cli) = processes
    assert not first.fork_session and not second.fork_session and again.fork_session
    assert first.env["DISABLE_COMPACT"] == "1" and second.system_prompt == first.system_prompt
    assert fork_options.resume == "fake-session" and fork_options.fork_session
    assert fork_options.tools == [] and fork_options.mcp_servers == {} and not fork_options.hooks
    assert fork_options.output_format["type"] == "json_schema"
    assert fork_options.output_format["schema"]["title"] == "CompactionSections"
    (instruction,) = fork.asked
    assert instruction.startswith(load_prompt("session_compactor"))
    # The new process's first message: the task, then the record; nothing of the earlier rounds.
    after = next(x for x in sent if context.COMPACTION_HEAD in str(getattr(x.messages[-1], "content", "")))
    opening = after.messages[-1].content
    record = opening[opening.index(context.COMPACTION_HEAD):]
    assert opening.startswith(sent[0].messages[1].content) and context.RESUME_LINE in record
    assert [m.role for m in after.messages] == ["system", "user"] and "x" * 2_000 not in opening


# ── on the Codex runtime (the real app-server, the provider network scripted) ──────────────


@pytest.mark.slow
def test_a_codex_session_compacts_through_a_forked_thread_and_a_new_thread(tmp_path, monkeypatch):
    """On openai-codex, a request reported past the forced line (its shell call's output): the sections come
    from a turn on an ephemeral fork of the thread with the schema as its strict ``outputSchema``.
    The fork's call of our tool is answered "not run" and its turn goes on; an answer that does not
    parse is asked once more (a second fork). The session then goes on in a new thread holding the
    task, opened by the record, with nothing of the earlier rounds. Codex's own compaction point
    (from the window it reported) lies above our forced line."""
    from auto_research.units.runtimes.openai_codex import NOT_RUN_IN_FORK
    from tests.test_unit_runtime_codex import _session, _turn_on_codex, door_call, message, shell_call

    _compaction(monkeypatch)
    write, _, end = report_tools("worker")
    forks: list[dict] = []

    def respond(body: dict) -> list[dict]:
        sent = json.dumps(body.get("input"))
        if ((body.get("text") or {}).get("format") or {}).get("type") == "json_schema":
            forks.append(body)
            return [[door_call("list_peers", {}, f"fork_lp{len(forks)}")],
                    [message("I am still writing the record.")],
                    [message(json.dumps(_sections()))]][min(len(forks), 3) - 1]
        if json.dumps(context.COMPACTION_HEAD)[1:-1] in sent:
            if "call_w" not in sent:
                return [door_call(write, {"content": report_content("worker")}, "call_w")]
            return [door_call(end, {"summary": "filed"}, "call_e")]
        if "call_big" in sent:
            return [message("Still reading the output.")]
        # The shell's output reaches the model truncated (unified exec, ruling S2), so the prompt the
        # provider reports carries the request past the forced line.
        return {"items": [shell_call("head -c 200000 /dev/zero | tr '\\0' x", "call_big")], "usage": 50_000}

    async def body(run, fake, driver):
        _window(run.seats["worker"], tokens=60_000)  # the forced line: 60k - 8k - 13k = 39k
        turn = await run.turn("worker", [])
        runtime = _session(driver)
        unit = run.seats["worker"]
        host = session_context(unit, runtime)
        messages = [ModelMessage(role="system", content="s"), ModelMessage(role="user", content="t"),
                    ModelResponse(stop="tool_use", tool_calls=[ToolCall(id="c", name="x", arguments={})])]
        session = context.open_session(messages, {})
        session.update(prompt_tokens=runtime.compacts_at - 1, sent_len=len(messages))
        due = context.compaction_due(host, messages, session, definitions=[])[0]
        return (turn, list(fake.requests), runtime.compacts_at, runtime._window, due,
                (host.window(unit.model.config), unit.model.config.context_tokens))

    turn, requests, own, reported, due, window = asyncio.run(_turn_on_codex(tmp_path, [respond] * 12, body))
    assert turn.filed, turn.error
    (data,) = _compactions(turn)
    assert data["trigger"] == "forced" and data["mode"] == "fork" and len(data["attempts"]) == 2, data
    assert data["sections"]["done"] == DONE
    # The fork: the thread's conversation and the record asked for, strict; our tool not run there.
    assert all(f["text"]["format"]["strict"] for f in forks) and len(forks) == 3
    assert "call_big" in json.dumps(forks[0]["input"])
    assert NOT_RUN_IN_FORK.format(name="list_peers") in json.dumps(forks[1]["input"])
    # The new thread: the task, then the record; no earlier call or result.
    after = [r for r in requests if json.dumps(context.COMPACTION_HEAD)[1:-1] in json.dumps(r["input"])
             and r not in forks]
    assert after and all("call_big" not in json.dumps(r["input"]) for r in after)
    assert [c["tool"] for c in _lines(turn, "tool_call")] == [write, end]
    # Codex compacts on its own past `own`; a prompt just below it is already past our line.
    assert reported and own == int(reported * 0.9) and due == "forced" and window[0] <= window[1]


@pytest.mark.slow
def test_a_codex_compaction_hands_back_the_held_result_before_its_interrupt(tmp_path, monkeypatch):
    """LV2 ruling 2, Codex's own order: a door result the driver holds when the forced line is
    passed goes back to Codex and is recorded before the interrupt, so the fork reads the real
    output, never "aborted"; the wait is only for calls Codex records an output for (the request's
    hosted web search records none: no stall, nothing reported missing); a request Codex started
    meanwhile counts for nothing. Ruling 3: every request, the fork's included, is priced on the
    run's meter from its token usage."""
    from tests.test_unit_runtime_codex import _turn_on_codex, door_call, message

    _compaction(monkeypatch)
    write, _, end = report_tools("worker")
    forks: list[dict] = []

    def respond(body: dict) -> Any:
        sent = json.dumps(body.get("input"))
        if ((body.get("text") or {}).get("format") or {}).get("type") == "json_schema":
            forks.append(body)
            return [message(json.dumps(_sections()))]
        if json.dumps(context.COMPACTION_HEAD)[1:-1] in sent:
            if "call_w" not in sent:
                return [door_call(write, {"content": report_content("worker")}, "call_w")]
            return [door_call(end, {"summary": "filed"}, "call_e")]
        if "call_lp" in sent:
            return [message("I have read the peers.")]
        # A prompt past the forced line (60k - 8k - 13k = 39k) while list_peers' result is held; a
        # hosted web search in the same response records no call output (review LV2 item 2).
        return {"items": [{"type": "web_search_call", "status": "completed",
                           "action": {"type": "search", "query": "peers"}},
                          door_call("list_peers", {}, "call_lp")], "usage": 50_000}

    async def body(run, fake, driver):
        _window(run.seats["worker"], tokens=60_000)
        turn = await run.turn("worker", [])
        return turn, list(fake.requests)

    turn, requests = asyncio.run(_turn_on_codex(tmp_path, [respond] * 12, body))
    assert turn.filed, turn.error
    (data,) = _compactions(turn)
    assert data["trigger"] == "forced" and data["mode"] == "fork", data
    (fork,) = forks
    outputs = [i for i in fork["input"] if i.get("type") == "function_call_output" and i.get("call_id") == "call_lp"]
    assert outputs, "the fork's conversation holds no output for the held call"
    text = json.dumps(outputs[0]["output"])
    assert "aborted" not in text and "You can message" in text  # list_peers' own answer
    assert not _lines(turn, "outputs_not_recorded")
    # Every provider request (the fork's too) is priced from its token usage.
    priced = [e for e in turn.events if e["event"] == "cost.call"]
    assert len(priced) == len(requests), (len(priced), len(requests))


def test_codexs_own_compaction_is_counted_for_the_driver():
    """Codex's ``contextCompaction`` item (its own compaction, which cannot be switched off) counts
    on ``own_compactions``, which the driver records and follows with ours."""
    from tests.test_unit_runtime_codex import _mapped

    notes = [("item/started", {"item": {"type": "contextCompaction", "id": "k1"}}),
             ("item/completed", {"item": {"type": "contextCompaction", "id": "k1"}})]
    runtime = _counted(notes)
    assert runtime.own_compactions == 1
    assert _mapped(notes)[0] == []  # no event of its own on the stream


def _counted(notes: list) -> Any:
    from auto_research.models.types import RoleModelConfig
    from auto_research.units.runtimes.openai_codex import CodexRuntime
    from tests.test_unit_runtime_codex import _note

    class Unit:
        model = type("Handle", (), {"config": RoleModelConfig(name="m", provider="openai", model="m"),
                                    "role": "analyst_worker"})()

    async def go():
        runtime = CodexRuntime(Unit())
        runtime._thread, runtime._turn = "th", "tu"
        for method, params in notes:
            await runtime._on_note(_note(method, params))
        return runtime

    return asyncio.run(go())


# ── the driver's own bookkeeping around a compaction (row CX re-review) ──────────────────────


def test_the_request_count_stays_aligned_after_a_reseed_drops_unread_requests(monkeypatch):
    """A runtime that did not stop in time makes requests the reseed drops unread: the driver
    re-bases on the runtime's count, so a request after the acceptance is still recorded
    ``after_accept`` (no budget, no ``model_turn``)."""
    from auto_research.harness import driven as drv
    from auto_research.harness.runtime import Request
    from tests import test_harness_driven as H

    class Stubborn(H._Runtime):
        """Ignores the compaction's interrupt; its reseed restarts it on the rest of the script."""

        def __init__(self, *a: Any, after: Any = (), **k: Any) -> None:
            super().__init__(*a, **k)
            self.after, self.reseeds, self.stubborn = list(after), 0, True

        async def interrupt(self) -> None:
            if not self.stubborn:
                await super().interrupt()

        async def _settle(self) -> None:
            await super()._settle()
            if self.stubborn and self.door.ran:
                await asyncio.Event().wait()  # busy: it does not stop for the interrupt

        async def reseed(self, history: list) -> None:
            self.reseeds += 1
            if self._turn is not None and not self._turn.done():
                self._turn.cancel()
                await asyncio.gather(self._turn, return_exceptions=True)
            while not self.events.empty():
                self.events.get_nowait()
            self.script, self.stubborn, self.eager = list(self.after), False, True

    @dataclasses.dataclass
    class Host:
        fork: Any = None

    monkeypatch.setattr(drv, "INTERRUPT_TIMEOUT_S", 0.2)
    asked = {"n": 0}

    def due(host: Any, messages: Any, session: Any, **kw: Any) -> tuple[str | None, int]:
        asked["n"] += 1
        return ("forced", 0) if asked["n"] == 1 else (None, 0)

    box: dict[str, Any] = {}

    async def compact(host: Any, action: Any, turn_id: Any, messages: list, session: Any, **kw: Any) -> bool:
        for _ in range(2):  # still running: two requests the driver never reads
            box["rt"].requests += 1
            box["rt"].events.put_nowait(Request(ModelResponse(stop="end_turn", content="still going")))
        messages[:] = [ModelMessage(role="user", content="the task"), ModelMessage(role="user", content="RECORD")]
        return True

    monkeypatch.setattr(drv, "compaction_due", due)
    monkeypatch.setattr(drv, "compact_turn", compact)
    script = [H.Calls([(H.WORK, {})])]
    driven, _, host, turn, door = H._driven(script, eager=True)
    runtime = box["rt"] = Stubborn(script, door, eager=False,
                                   after=[H.Calls([(H.END, {"summary": "done"})]), H.Calls([(H.WORK, {})])])
    driven.runtime, driven.context = runtime, Host()
    turn.on_accept = driven.accepted_now
    result = asyncio.run(asyncio.wait_for(driven.run(), 3))
    assert result.terminal_call is not None and runtime.reseeds == 1
    assert host.named("after_accept"), "the request after the acceptance was counted as a real one"


def test_a_request_after_the_acceptance_is_recorded_with_its_arguments():
    """The ``after_accept`` line names each call with its arguments and the request's text, as the
    line of a request dropped while stopping for a compaction does."""
    from tests import test_harness_driven as H

    driven, _, host, _, _ = H._driven(
        [H.Calls([(H.WORK, {})]), H.Calls([(H.END, {"summary": "s"})]), H.Calls([(H.WORK, {"n": 7})])],
        eager=True)
    asyncio.run(asyncio.wait_for(driven.run(), 5))
    (after,) = host.named("after_accept")
    assert after["calls"] == [{"tool": H.WORK, "tool_call_id": after["calls"][0]["tool_call_id"],
                               "args": json.dumps({"n": 7})}]


@pytest.mark.parametrize("stop_hook", [False, True])
def test_a_turn_that_stops_calling_tools_is_compacted_before_it_goes_on(tmp_path, monkeypatch, stop_hook):
    """A request with no call never reaches the held-result point: the compaction is checked at its
    stop too (inside the runtime's stop hook the nudge gives way), and the turn goes on from the
    record instead of a nudge."""
    _compaction(monkeypatch)

    async def go():
        async with open_run(tmp_path) as run:
            factory = scripted(stop_hook=stop_hook)
            unit = run.seats["worker"]
            unit.driver = SessionDriver(unit, factory)
            _window(unit)
            first = ModelResponse(stop="tool_use", tool_calls=[
                ToolCall(id="c1", name="list_peers", arguments={})], usage=ModelUsage(input_tokens=1_000))
            talk = ModelResponse(stop="end_turn", content="I think the work is complete now.",
                                 usage=ModelUsage(input_tokens=90_000))
            fork = ModelResponse(stop="end_turn", parsed=_sections())
            turn = await run.turn("worker", [first, talk, fork, *run.file_script("worker")])
            return turn, factory.sessions, run._model("worker").sent

    turn, (session,), sent = asyncio.run(go())
    assert turn.filed, turn.error
    assert [d["trigger"] for d in _compactions(turn)] == ["forced"]
    assert not _lines(turn, "nudge") and session.reseeds
    assert [m.role for m in sent[3].messages] == ["system", "user", "user"]


def test_a_usage_reported_after_its_request_is_what_the_trigger_reads(tmp_path, monkeypatch):
    """A runtime that emits a request before its usage reports the usage afterwards (``Usage``) with
    the request's size as it reads it: recorded (``request_usage``), and the size is what the trigger
    reads, so a large prompt compacts though every request arrived with no usage."""
    from auto_research.harness.driven import REQUEST_USAGE_EVENT
    from auto_research.harness.runtime import Usage
    from tests.doubles import ScriptedRuntime

    class LateUsage(ScriptedRuntime):
        late: Any = None

        async def _model(self, conversation: list, definitions: list[dict]) -> Any:
            response = await super()._model(conversation, definitions)
            if response.parsed is None:
                self.late = response.usage
                response = response.model_copy(update={"usage": ModelUsage()})
            return response

        async def _settled(self) -> None:
            if self.late is not None:
                usage, self.late = self.late, None
                self._emit(Usage(usage, size=usage.input_tokens))
            await super()._settled()

    _compaction(monkeypatch)

    async def go():
        async with open_run(tmp_path) as run:
            factory = scripted(LateUsage)
            unit = run.seats["worker"]
            unit.driver = SessionDriver(unit, factory)
            _window(unit)
            first = ModelResponse(stop="tool_use", tool_calls=[
                ToolCall(id="c1", name="list_peers", arguments={})], usage=ModelUsage(input_tokens=90_000))
            fork = ModelResponse(stop="end_turn", parsed=_sections())
            return await run.turn("worker", [first, fork, *run.file_script("worker")])

    turn = asyncio.run(go())
    assert turn.filed, turn.error
    line = _lines(turn, REQUEST_USAGE_EVENT)[0]
    assert line["usage"]["input_tokens"] == 90_000 and line["size"] == 90_000
    assert [d["trigger"] for d in _compactions(turn)] == ["forced"]


def test_the_runtime_s_own_context_figure_is_the_size_the_trigger_reads(tmp_path, monkeypatch):
    """A runtime that computes its own context size (Claude Code's ``get_context_usage``) is asked it
    as each request is read: a request whose usage reads small compacts on the runtime's figure (user
    ruling 2026-12-02: an SDK runtime's unit reads the size its runtime computes)."""
    from tests.doubles import ScriptedRuntime

    class OwnFigure(ScriptedRuntime):
        asked = 0

        async def context_size(self) -> int | None:
            self.asked += 1
            return 90_000 if self.asked == 1 else None  # the first request's; the record's is small

    _compaction(monkeypatch)

    async def go():
        async with open_run(tmp_path) as run:
            factory = scripted(OwnFigure)
            unit = run.seats["worker"]
            unit.driver = SessionDriver(unit, factory)
            _window(unit)
            first = ModelResponse(stop="tool_use", tool_calls=[
                ToolCall(id="c1", name="list_peers", arguments={})], usage=ModelUsage(input_tokens=1_000))
            fork = ModelResponse(stop="end_turn", parsed=_sections())
            turn = await run.turn("worker", [first, fork, *run.file_script("worker")])
            return turn, factory.sessions

    turn, sessions = asyncio.run(go())
    assert turn.filed, turn.error
    assert [d["trigger"] for d in _compactions(turn)] == ["forced"]
    assert sessions[0].asked >= 2  # each request read is asked


def test_codex_requests_carry_their_responses_usage():
    """Codex's request is emitted at its response's end (``rawResponse/completed``) with that
    response's own usage (the driver records it and its trigger reads it); the thread's usage update
    after the calls ran adds no event."""
    from auto_research.harness.runtime import Request
    from tests.test_unit_runtime_codex import _RESPONSE_USAGE, _USAGE, _done, _door_item, _mapped, _raw

    mcp = {"type": "mcpToolCall", "id": "m1", "server": "guard", "tool": "list_peers", "arguments": {},
           "status": "inProgress"}
    events, _ = _mapped([("item/started", {"item": mcp}), _raw(_door_item("m1", "list_peers")),
                         _done(_RESPONSE_USAGE), ("thread/tokenUsage/updated", _USAGE)])
    assert [type(e) for e in events] == [Request]
    assert events[0].response.usage.input_tokens == 6 and events[0].response.usage.cache_read_tokens == 4


def test_codex_reseed_after_a_turn_that_did_not_stop_ends_its_shell_commands():
    """A reseed over a Codex turn still running (it did not stop for the compaction in time): the
    turn is interrupted and its background shell commands are cleaned, as its completion would have."""
    from auto_research.models.types import RoleModelConfig
    from auto_research.units.runtimes.openai_codex import CodexRuntime

    asked: list[tuple] = []

    class Client:
        def turn_interrupt(self, thread: str, turn: str) -> None:
            asked.append(("interrupt", thread, turn))

        def _request_raw(self, method: str, params: dict) -> dict:
            asked.append((method, params.get("threadId")))
            return {}

        def thread_start(self, params: dict) -> Any:
            asked.append(("thread/start",))
            return type("R", (), {"thread": type("T", (), {"id": "th2"})()})()

    class Unit:
        model = type("Handle", (), {"config": RoleModelConfig(name="m", provider="openai", model="m"),
                                    "role": "analyst_worker"})()

    async def go():
        runtime = CodexRuntime(Unit())
        runtime._client, runtime._thread, runtime._turn, runtime._params = Client(), "th1", "tu1", {}
        runtime._pump = asyncio.ensure_future(asyncio.Event().wait())  # a turn never completing
        await runtime.reseed([])
        return runtime

    runtime = asyncio.run(go())
    assert ("interrupt", "th1", "tu1") in asked
    assert ("thread/backgroundTerminals/clean", "th1") in asked
    assert asked[-1] == ("thread/start",) and runtime._thread == "th2"


def test_a_papers_parse_runs_before_its_result_is_handed_to_the_turn(tmp_path, monkeypatch):
    """The result's media step parses each paper (a first parse is a long Docling run); on a session
    it runs before the door result reaches the turn and its hold, so no wait of the turn is spent on
    it (the transport then reads the parse cache)."""
    from auto_research.harness import driven as drv
    from auto_research.models.providers import _doc_parse

    order: list[str] = []
    monkeypatch.setattr(_doc_parse, "parse_document", lambda document, **kw: order.append("parse"))
    handed = drv.DrivenTurn.door_result

    def spy(self: Any, call_id: str, name: str, outcome: Any, **kw: Any) -> None:
        order.append(f"result:{name}")
        return handed(self, call_id, name, outcome, **kw)

    monkeypatch.setattr(drv.DrivenTurn, "door_result", spy)

    async def go():
        async with open_run(tmp_path) as run:
            unit = run.seats["librarian"]
            unit.driver = SessionDriver(unit, scripted())
            return await run.turn("librarian", run.file_script("librarian"))

    turn = asyncio.run(go())
    assert turn.filed, turn.error
    read = order.index("result:read_paper")
    assert "parse" in order[:read], order

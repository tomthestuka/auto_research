"""The tool server's door (``guard/server.py``, Phase 3 step 3, row TS).

Every call into a unit's own tools passes one door, for any agent runtime. These tests hold:

- **door parity**: each role's turn of the B23 scenario (``tests/test_guard_tool_wrapper.py``, driven
  through the freeze suite's seats as ``run_research`` builds them) run with production's
  ``DoorHook`` swapped for a door writing its own lines (what a transport-hosted runtime uses), and
  through the claude-agent-sdk's MCP server, gives the receipts, ``tool_call``/``tool_result``
  ledger lines, rebuilt calls and the texts the model read of the same turn on production's path,
  byte for byte (after the B23 capture's stable placeholders); a unit whose loop has no door to
  swap fails the hosting;
- the exit rules at the door: nothing runs after an accepted ``turn_end``; ``turn_end`` is refused
  while another call is in flight, and a call arriving while it runs waits and is then refused;
- the harness's own answers, omitted names and a fault in the runtime's own code;
- the MCP transports: the claude-agent-sdk's in-process server through the SDK's own request router
  (images through the sanitiser), and the Streamable-HTTP server behind its token (``slow``).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from tests.test_guard_tool_wrapper import (
    _lead_script,
    _librarian_script,
    _reviewer_script,
    _dump,
    _worker_script,
)
from tests.invariants.drivers import open_run


@pytest.fixture(autouse=True)
def _no_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


# ── door parity: the B23 scenario through the door ───────────────────────────────────────────

#: The tool lines' event suffixes, and the one a hosting writes for the loop's own result line
#: (the text the model read), kept apart from the door's lines.
MODEL_READ = "model_read"


class _DoorLines:
    """The role's loop host with its own tool lines moved aside: the door writes the
    ``tool_call``/``tool_result`` lines through the real host (its ledger sink); the loop's own
    ``tool_result`` line, the text the model read, is recorded as ``model_read``."""

    def __init__(self, host: Any) -> None:
        self._host = host

    def __getattr__(self, name: str) -> Any:
        return getattr(self._host, name)

    async def record(self, kind: str, **kwargs: Any) -> None:
        if kind == "tool_call":
            return
        await self._host.record(MODEL_READ if kind == "tool_result" else kind, **kwargs)


def _door_hosting(monkeypatch: pytest.MonkeyPatch, mode: str) -> list[str]:
    """Serve every unit loop's calls through a door that writes its own lines: production's
    ``DoorHook`` (``loop_hooks.role_hooks``) is swapped for a host over a door built from the
    production door's own parts (its tool set, ``TurnState``, store, session, channel, wraps) plus
    the ledger and, for the lead's link tags, the loop's ``CoderEvent``. ``mode`` ``"sink"``
    answers each call with ``Door.call``; ``"mcp"`` the same through the claude-agent-sdk's
    in-process MCP server driven by the SDK's own router (the door's ``call_ids`` resolver names
    the loop's call id and iteration, as a driver reads them from its runtime's pre-call event,
    first in first out per identical call; the model reads the MCP content). A loop with no
    ``DoorHook`` must be a bare one (the co-lead, the status monitor), else the hosting fails.
    Returns the labels of the loops swapped."""
    from collections import defaultdict, deque

    from auto_research.agents import roles
    from auto_research.agents.loop_hooks import BARE_ROLES
    from auto_research.guard.channel import CoderEvent
    from auto_research.guard.server import Door, DoorHook, sdk_mcp_server
    from auto_research.harness.loop import Hook
    from auto_research.harness.tools import ToolOutcome
    from auto_research.models.providers import MediaCapability

    real = roles.run_loop
    swapped: list[str] = []

    def key(name, arguments):
        return name, json.dumps(dict(arguments), sort_keys=True, default=str)

    class Sink(Hook):
        def __init__(self, door: Door, pending: dict) -> None:
            self.door = door

        async def wrap_tool(self, ctx, run, proceed):
            _, outcome = await self.door.call(run.call.name, run.arguments, run.call.id,
                                              iteration=ctx.iteration + 1)
            return outcome

    class Mcp(Hook):
        """The runtime's side: the call goes to the SDK MCP server; its pre-call event (here the
        loop's own call) is what the driver's resolver answers from."""

        def __init__(self, door: Door, pending: dict) -> None:
            from claude_agent_sdk._internal.query import Query

            config = sdk_mcp_server(lambda: door, capability=MediaCapability(images=True, native_documents=True),
                                    limits=None)
            self.name = config["name"]
            self.query = Query(transport=None, is_streaming_mode=True,
                               sdk_mcp_servers={self.name: config["instance"]})
            self.pending = pending
            self.opened = False

        async def wrap_tool(self, ctx, run, proceed):
            if not self.opened:
                self.opened = True
                await _sdk_handshake(self.query, self.name)
            self.pending[key(run.call.name, run.arguments)].append((run.call.id, ctx.iteration + 1))
            answer = await self.query._handle_sdk_mcp_request(self.name, {
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": run.call.name, "arguments": dict(run.arguments)}})
            result = answer["result"]
            text = "".join(c["text"] for c in result["content"] if c["type"] == "text")
            return ToolOutcome(text=text, is_error=bool(result.get("isError")))

    async def run_loop(*, tools, host, hooks, session=None, **kwargs):
        doors = [h for h in hooks if isinstance(h, DoorHook)]
        if not doors:
            assert host.role.role in BARE_ROLES, f"{host.label}'s loop has no door to swap"
            return await real(tools=tools, host=host, hooks=hooks, session=session, **kwargs)
        (production,) = doors
        made = production.door
        pending: dict = defaultdict(deque)
        coder = [h for h in hooks if isinstance(h, CoderEvent)]
        door = Door(made.tools, made.turn, store=made.store, session=made.context.session,
                    channel=made.channel, wraps=[*coder, *made.wraps], ledger=host,
                    call_ids=lambda name, arguments: (
                        pending[key(name, arguments)].popleft() if pending[key(name, arguments)] else None),
                    on_fault=made.on_fault)
        served = {"sink": Sink, "mcp": Mcp}[mode](door, pending)
        swapped.append(host.label)
        return await real(tools=tools, host=_DoorLines(host), session=session,
                          hooks=[served if h is production else h for h in hooks], **kwargs)

    monkeypatch.setattr(roles, "run_loop", run_loop)
    return swapped


def _capture(run: Any) -> dict:
    """The B23 capture (``_dump``) and the texts the units' models read from their tools, in order
    (the loop's ``tool_result`` lines, or a door hosting's ``model_read`` lines). A bare actor (the
    co-lead) has no door and writes its loop's lines in both hostings, so its lines are left out."""
    from auto_research.agents.loop_hooks import BARE_ROLES
    from tests.test_guard_tool_wrapper import _Stable

    events = [json.loads(line) for line in run.ledger.read_text(encoding="utf-8").splitlines()]
    read = [e for e in events if e.get("event", "").endswith("." + MODEL_READ)] or [
        e for e in events if e.get("event", "").endswith(".tool_result")
        and e.get("actor") not in BARE_ROLES]
    return {**_dump(run), "read": _Stable(run.root)([e["data"]["text"] for e in read])}


async def _roles(tmp_path: Path) -> dict:
    """The B23 scenario's four role turns (``test_guard_tool_wrapper._roles``), captured."""
    async with open_run(tmp_path) as run:
        librarian = await run.turn("librarian", _librarian_script(run))
        reviewer = await run.turn("reviewer", _reviewer_script(run))
        worker = await run.turn("worker", _worker_script(run))
        lead = await run.turn("lead", _lead_script(run), handed=[worker])
        for turn in (reviewer, librarian, worker, lead):
            assert turn.filed, (turn.role, turn.error)
        return _capture(run)


async def _worker_and_lead(tmp_path: Path) -> dict:
    """The B23 scenario's worker and lead turns (toolkit calls, figures, the shell, the channel),
    captured; the librarian's and reviewer's papers are left out (each paper's local parse is a
    long Docling run on the MCP path)."""
    async with open_run(tmp_path) as run:
        worker = await run.turn("worker", _worker_script(run))
        lead = await run.turn("lead", _lead_script(run), handed=[worker])
        assert worker.filed and lead.filed, (worker.error, lead.error)
        return _capture(run)


async def _commit(tmp_path: Path) -> dict:
    """One approved coding link through the lead's turn (``run_chain``), captured."""
    from tests.invariants.drivers import run_chain

    chain = await run_chain(tmp_path)
    assert chain.lead.filed and chain.lead.commits(), chain.lead.error
    return _capture(chain.run)


def _loop_and_door(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, scenario,
                   units: set[str]) -> None:
    """``scenario`` on production's path, then with each unit's door writing its own lines
    (``mode``): every receipt, tool line, rebuilt call and text the model read is equal, and every
    unit in ``units`` (loop labels) ran through the swapped door."""
    (tmp_path / "loop").mkdir()
    (tmp_path / "door").mkdir()
    loop = asyncio.run(scenario(tmp_path / "loop"))
    with monkeypatch.context() as patched:
        swapped = _door_hosting(patched, mode)
        door = asyncio.run(scenario(tmp_path / "door"))
    assert units <= set(swapped), swapped
    assert loop["ledger"] and loop["receipts"] and loop["read"], "the scenario recorded nothing"
    for part in ("receipts", "ledger", "ledger_calls", "read"):
        assert door[part] == loop[part], (part, _first_difference(door[part], loop[part]))


def _first_difference(door: list, loop: list) -> Any:
    """The first entry where ``door`` and ``loop`` differ, narrowed to its differing keys."""
    for n, (a, b) in enumerate(zip(door, loop)):
        if a != b:
            if isinstance(a, dict) and isinstance(b, dict):
                inner = (a.get("data"), b.get("data")) if isinstance(a.get("data"), dict) else (a, b)
                return n, {k: (inner[0].get(k), inner[1].get(k)) for k in set(inner[0]) | set(inner[1])
                           if inner[0].get(k) != inner[1].get(k)}
            return n, (a, b)
    return len(door), len(loop)


ROLE_UNITS = {"librarian_io", "reviewer", "analyst"}  # the loop labels (one analyst, step 6a row S)


def test_each_roles_tools_through_the_door_record_exactly_as_in_the_loop(tmp_path, monkeypatch):
    """Door parity, the door writing the lines (its ledger sink): every receipt, ledger line,
    rebuilt call and result text of each role's turn equals production's in-loop path."""
    _loop_and_door(tmp_path, monkeypatch, "sink", _roles, ROLE_UNITS)


def test_tools_through_the_sdk_mcp_server_record_exactly_as_in_the_loop(tmp_path, monkeypatch):
    """Door parity through the MCP path (the SDK's router, the server's content, the resolver's
    call ids): the worker's and the lead's receipts, lines, rebuilt calls, and the texts the model
    read from the MCP content, equal the loop's."""
    _loop_and_door(tmp_path, monkeypatch, "mcp", _worker_and_lead, {"analyst"})


@pytest.mark.slow
def test_a_commit_through_the_door_records_exactly_as_in_the_loop(tmp_path, monkeypatch):
    """Door parity of the coding pipeline's ``commit`` receipt: one approved link, the door writing
    the lines. (Through the MCP path the lead's ``submit_for_review`` can find the background coder
    still finishing its turn, a timing the scripted coder does not fix, so its text differs there.)"""
    _loop_and_door(tmp_path, monkeypatch, "sink", _commit, {"analyst"})


# ── the exit rules and the harness's answers at the door ─────────────────────────────────────


async def _outcome(door: Any, *args: Any, **kwargs: Any) -> Any:
    """The outcome of ``door.call`` (which returns the call id with it)."""
    return (await door.call(*args, **kwargs))[1]


class _Unit:
    """Plain harness tools with no provider behind them: a report draft, a terminal ``turn_end``
    accepting into the turn's state, a slow read, a tool that raises."""

    def __init__(self) -> None:
        from auto_research.guard.turn import TurnState

        self.turn = TurnState()
        self.events: list[str] = []
        self.release = asyncio.Event()
        self.validating = asyncio.Event()  # opened: turn_end's validation may finish
        self.validating.set()

    def tools(self):
        from auto_research.harness.tools import Tool, ToolOutcome, ToolSet

        async def edit(args):
            self.events.append(f"edit {args.get('text')}")
            return ToolOutcome(text="edited")

        async def slow(args):
            self.events.append("slow start")
            await self.release.wait()
            self.events.append("slow end")
            return ToolOutcome(text="read")

        async def turn_end(args):
            self.events.append("turn_end")
            await self.validating.wait()
            self.turn.accept("turn_end", args)
            return ToolOutcome(text="Turn ended.")

        async def broken(args):
            raise KeyError("a fault of our own code")

        schema = {"type": "object", "properties": {"text": {"type": "string"}}}
        none = {"type": "object", "properties": {}}
        return ToolSet([
            Tool(name="edit_report", description="edit", input_schema=schema, execute=edit),
            Tool(name="slow_read", description="read", input_schema=none, execute=slow),
            Tool(name="broken", description="raises", input_schema=none, execute=broken),
            Tool(name="turn_end", description="end", input_schema=schema, execute=turn_end, terminal=True),
        ])

    def door(self, **kwargs):
        from auto_research.guard.server import Door

        kwargs.setdefault("store", lambda: None)
        kwargs.setdefault("session", {})
        return Door(self.tools(), self.turn, **kwargs)


def test_nothing_runs_after_an_accepted_turn_end():
    from auto_research.guard.exit import NOT_RUN

    unit = _Unit()
    door = unit.door()

    async def go():
        ended = await _outcome(door, "turn_end", {"text": "done"}, "c1")
        late = await _outcome(door, "edit_report", {"text": "replaced"}, "c2")
        again = await _outcome(door, "turn_end", {}, "c3")
        return ended, late, again

    ended, late, again = asyncio.run(go())
    assert not ended.is_error and unit.turn.accepted == ("turn_end", {"text": "done"})
    assert late.is_error and NOT_RUN in late.text and again.is_error and NOT_RUN in again.text
    assert unit.events == ["turn_end"]


def test_turn_end_is_refused_while_a_call_is_in_flight_and_a_call_behind_it_is_refused():
    """``turn_end`` is refused at once while another guarded call runs, naming it (main's ruling: an
    unbounded call never holds the turn open), and accepted once that call has returned; a call
    arriving while ``turn_end`` runs waits for it, then is answered by the exit rule."""
    from auto_research.guard.exit import NOT_RUN
    from auto_research.guard.server import STILL_RUNNING

    unit = _Unit()
    door = unit.door()

    async def go():
        reading = asyncio.create_task(_outcome(door, "slow_read", {}, "c1"))
        while unit.turn.in_flight == 0:
            await asyncio.sleep(0)
        early = await _outcome(door, "turn_end", {"text": "early"}, "c2")
        unit.release.set()
        read = await reading
        unit.validating.clear()
        ending = asyncio.create_task(_outcome(door, "turn_end", {"text": "done"}, "c3"))
        while "turn_end" not in unit.events:
            await asyncio.sleep(0)
        behind = asyncio.create_task(_outcome(door, "edit_report", {"text": "late"}, "c4"))
        for _ in range(20):
            await asyncio.sleep(0)
        held = list(unit.events)
        unit.validating.set()
        return early, read, held, await ending, await behind

    early, read, held, ended, behind = asyncio.run(go())
    assert early.is_error and early.text == STILL_RUNNING.format(
        name="turn_end", running="slow_read is", done="it has returned")
    assert early.text == ("turn_end was not run: slow_read is still running. Call turn_end again once "
                          "it has returned.")
    assert read.text == "read" and held == ["slow start", "slow end", "turn_end"]
    assert not ended.is_error and unit.turn.accepted == ("turn_end", {"text": "done"})
    assert behind.is_error and NOT_RUN in behind.text and unit.turn.in_flight == 0
    assert unit.events == ["slow start", "slow end", "turn_end"]


def test_the_doors_own_answers_state_positive_actions():
    from tests.test_prompts import model_text_problems

    from auto_research.guard.server import FAULT_TEXT, STILL_RUNNING

    text = STILL_RUNNING.format(name="turn_end", running="wait_for_reply, author_chain are",
                                done="they have returned")
    assert model_text_problems(text) == []
    assert model_text_problems(FAULT_TEXT.format(name="turn_end")) == []


def test_the_door_gives_the_harnesss_own_answers_and_serves_no_omitted_name():
    from auto_research.harness.loop import NO_SUCH_TOOL, UNDECLARED_ARGUMENT

    unit = _Unit()
    door = unit.door(omit={"slow_read"})

    async def go():
        return (await _outcome(door, "nothing", {}, "c1"), await _outcome(door, "slow_read", {}, "c2"),
                await _outcome(door, "edit_report", {"text": "a", "colour": "red"}, "c3"))

    unknown, omitted, undeclared = asyncio.run(go())
    assert "slow_read" not in [d["name"] for d in door.list_tools()]
    assert unknown.text == f"nothing: {NO_SUCH_TOOL}. Call one of the tools declared to you in this turn."
    assert omitted.text.startswith(f"slow_read: {NO_SUCH_TOOL}")
    assert undeclared.is_error and f"argument colour {UNDECLARED_ARGUMENT}" in undeclared.text
    assert unit.events == []


def test_a_fault_of_our_own_code_is_the_doors_fault_and_nothing_runs_after_it():
    """An exception escaping a call is the runtime's fault (§9.3.8): the driver is told once
    (``on_fault``), and every later call is answered without running."""
    from auto_research.guard.server import FAULT_TEXT

    unit = _Unit()
    told: list[tuple[str, str]] = []
    door = unit.door(on_fault=lambda exc, name, call_id: told.append((type(exc).__name__, name, call_id)))

    async def go():
        return await _outcome(door, "broken", {}, "c1"), await _outcome(door, "edit_report", {"text": "x"}, "c2")

    faulted, after = asyncio.run(go())
    assert told == [("KeyError", "broken", "c1")] and isinstance(door.fault, KeyError)
    assert faulted.text == FAULT_TEXT.format(name="broken") and faulted.is_error
    assert after.text == FAULT_TEXT.format(name="edit_report") and unit.events == []


def test_the_door_needs_the_turns_state():
    from auto_research.guard.server import Door

    with pytest.raises(TypeError, match="TurnState"):
        Door(_Unit().tools(), None, store=lambda: None, session={})


# ── the channel's rules, the call's record and call ids at the door ──────────────────────────


class _Waiting:
    """The channel's wait, recorded rather than parked (a seat's inbox lies outside the door)."""

    calls: list[dict] = []


def _channel_door(*, resumed: bool = False, pending: tuple[str, ...] = ()):
    """A door over plain report tools and a ``wait_for_reply`` the provider declares, with the
    seat's quick channel (``guard.channel.Channel``, composed as ``loop_hooks.tool_set`` composes
    it; its seat's router lists no peer)."""
    from types import SimpleNamespace

    from auto_research.guard.channel import Channel, Seat
    from auto_research.guard.server import Door
    from auto_research.harness.tools import Tool, ToolOutcome, ToolSet

    unit = _Unit()

    async def provider_wait(args):
        unit.events.append("provider wait")
        return ToolOutcome(text="the provider's wait")

    class Seated(Channel):
        async def wait_for_reply(self, arguments):
            unit.events.append("channel wait")
            return ToolOutcome(text="a reply")

    base = ToolSet([*unit.tools(), Tool(name="wait_for_reply", description="wait",
                                        input_schema={"type": "object", "properties": {}},
                                        execute=provider_wait)])
    seat = Seat(agent_key="analyst_worker_0", name="analyst_worker_0",
                router=SimpleNamespace(directory=lambda key: []), pending=lambda: list(pending))
    channel = Seated(seat, resumed=resumed, declared=base.definitions() if resumed else None)
    tools = channel.tool_set(base, provider=SimpleNamespace(execute=None),
                             terminal=frozenset({"turn_end"}), turn=unit.turn)
    return unit, Door(tools, unit.turn, store=lambda: None, session={}, channel=channel)


def test_the_channels_rules_hold_at_the_door():
    """The channel's rules on the seat's other tools (``ChannelGuard``), at the door: a resumed
    turn closes the report tools and answers its ``turn_end`` without running it (accepted, the
    filed report standing); ``turn_end`` waits while a seat this one resumed is still in its turn;
    ``wait_for_reply`` with no working coder is the channel's wait."""
    from auto_research.guard.channel import RESUME_CLOSED

    unit, door = _channel_door(resumed=True)

    async def resumed():
        return await _outcome(door, "edit_report", {"text": "x"}, "c1"), await _outcome(door, "turn_end", {}, "c2")

    closed, ended = asyncio.run(resumed())
    assert "edit_report" in RESUME_CLOSED and closed.is_error and "is closed in this turn" in closed.text
    assert ended.text == "Turn ended. Your filed report stands as filed." and unit.turn.accepted == ("turn_end", {})
    assert unit.events == []

    unit, door = _channel_door(pending=("analyst_worker_1",))

    async def fresh():
        return await _outcome(door, "turn_end", {}, "c1"), await _outcome(door, "wait_for_reply", {}, "c2")

    held, waited = asyncio.run(fresh())
    assert held.is_error and held.text.startswith("turn_end was not accepted yet: analyst_worker_1 is still working")
    assert waited.text == "a reply" and unit.events == ["channel wait"] and unit.turn.accepted is None


def test_the_door_writes_the_calls_record_and_pins_what_it_produced(tmp_path):
    """The call's record at the door (``guard.receipts.call_record``): the result receipt on the
    ``tool_result`` line, the call's receipt id and the pin in the unit's session (what compaction
    reads for a unit on any runtime)."""
    from auto_research.guard.inputs import Scope
    from auto_research.guard.receipts import Mint, guard_call
    from auto_research.guard.server import Door
    from auto_research.guard.turn import TurnState
    from auto_research.harness.tools import Tool, ToolOutcome, ToolSet
    from auto_research.provenance import ReceiptStore

    store = ReceiptStore(tmp_path / "receipts")
    scope = Scope(store=store, source="unit_a")

    async def found(args):
        return ToolOutcome(text=f"found {args['path']}")

    async def read(args):
        return await guard_call("read_file", args, scope, found, Mint("result"))

    tools = ToolSet([Tool(name="read_file", description="read", execute=read,
                          input_schema={"type": "object", "properties": {"path": {"type": "string"}}})])
    host = _Host()
    session: dict = {}
    door = Door(tools, TurnState(), store=lambda: store, session=session, ledger=host)
    asyncio.run(_outcome(door, "read_file", {"path": "a.txt"}, "toolu_1", iteration=3))

    (receipt,) = store.receipts()
    assert session["produced"] == [("read_file", receipt.handle, False)]
    call, result = host.lines
    assert call == ("tool_call", {"iteration": 3, "tool": "read_file", "tool_call_id": "toolu_1",
                                  "args": '{"path": "a.txt"}'})
    assert result[1]["call_id"] == receipt.call_id and result[1]["history"]["result_receipt"] == receipt.handle


class _Host:
    """A ``LoopHost`` recording the door's lines."""

    label = "unit_a"

    def __init__(self) -> None:
        self.lines: list[tuple[str, dict]] = []

    async def record(self, kind, *, level, summary, data=None):
        self.lines.append((kind, dict(data or {})))

    def part(self, kind, **extra):
        return {"history": {"part": kind, **{k: v for k, v in extra.items() if k not in ("figures", "documents")}}}


def test_a_call_takes_the_runtimes_own_id_and_a_minted_one_says_so():
    """With no id given, the driver's resolver names the runtime's own id and iteration (from its
    pre-call event); with no answer the door mints one and both lines say so."""
    host = _Host()
    known = {"edit_report": ("toolu_9", 2)}
    unit = _Unit()
    door = unit.door(ledger=host, call_ids=lambda name, arguments: known.get(name))

    async def go():
        await _outcome(door, "edit_report", {"text": "a"})
        await _outcome(door, "turn_end", {"text": "b"})

    asyncio.run(go())
    ids = [(kind, data["tool_call_id"], data.get("iteration"), data.get("call_id_minted")) for kind, data in host.lines
           if kind in ("tool_call", "tool_result")]  # the call lines (an accepted turn_end adds its own)
    assert ids[:2] == [("tool_call", "toolu_9", 2, None), ("tool_result", "toolu_9", 2, None)]
    (minted,) = {line[1] for line in ids[2:]}
    assert minted.startswith("door_") and all(line[2:] == (None, True) for line in ids[2:])


def test_the_door_returns_its_call_id_and_holds_the_resolvers_contract(monkeypatch):
    """``Door.call`` returns the id it ran the call under (given, resolved or minted) with the
    outcome, so a driver
    keys results by it; an awaited resolver that never answers is waited for a bound, then the id
    is minted and marked; an id answered twice in one turn, or a resolver that raises, is the
    door's fault (``on_fault``), never a silently shared id."""
    from auto_research import env

    waits = env.runtime_timeouts()._replace(door_call_id_wait_s=0.05)
    monkeypatch.setattr(env, "runtime_timeouts", lambda: waits)

    async def never(name, arguments):
        await asyncio.Event().wait()

    async def go(resolver, *names):
        host, told = _Host(), []
        unit = _Unit()
        door = unit.door(ledger=host, call_ids=resolver,
                         on_fault=lambda exc, name, call_id: told.append(str(exc)))
        results = [await door.call(name, {"text": "x"}) for name in names]
        return results, host, told

    ((late_id, late),), host, told = asyncio.run(go(never, "edit_report"))
    assert late.text == "edited" and late_id.startswith("door_") and not told
    assert [data.get("call_id_minted") for _, data in host.lines] == [True, True]

    ((given_id, given),), _, _ = asyncio.run(go(lambda name, arguments: ("toolu_1", 4), "edit_report"))
    assert (given_id, given.text) == ("toolu_1", "edited")

    ((first_id, _), (_, second)), host, told = asyncio.run(
        go(lambda name, arguments: ("toolu_1", 4), "edit_report", "edit_report"))
    assert first_id == "toolu_1" and second.text.startswith("edit_report: the runtime failed")
    assert told == ["the call id 'toolu_1' was used twice in one turn"]
    assert [kind for kind, _ in host.lines] == ["tool_call", "tool_result"]

    def broken(name, arguments):
        raise LookupError("no pre-call event")

    ((_, faulted),), host, told = asyncio.run(go(broken, "edit_report"))
    assert faulted.is_error and told == ["no pre-call event"] and host.lines == []


# ── the MCP transports ────────────────────────────────────────────────────────────────────────

#: A 1x1 PNG.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGD4DwABBAEAwS2OUAAAAABJRU5ErkJggg=="
)


def _jpeg() -> bytes:
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (4, 4), (200, 30, 30)).save(out, format="JPEG")
    return out.getvalue()


def _figure(tmp_path: Path, name: str, data: bytes, mime: str = "image/png"):
    from auto_research.schemas import FigureRef

    path = tmp_path / name
    path.write_bytes(data)
    return FigureRef(path=path, caption=f"Figure {name}", mime_type=mime, produced_by="view_receipt",
                     created_at=datetime.now(timezone.utc), sha256=hashlib.sha256(data).hexdigest(),
                     receipt=f"analyst_worker_0:{name}")


def _figure_tools(tmp_path: Path):
    """A ``view_receipt`` returning the figure its ``handle`` names (``ratio``: a PNG;
    ``mislabelled``: JPEG bytes declared PNG; ``broken``: bytes that do not decode)."""
    from auto_research.guard.turn import TurnState
    from auto_research.harness.tools import Tool, ToolOutcome, ToolSet

    figures = {"ratio": _figure(tmp_path, "ratio.png", _PNG),
               "mislabelled": _figure(tmp_path, "mislabelled.png", _jpeg()),
               "broken": _figure(tmp_path, "broken.png", b"\x89PNG\r\n\x1a\nnot an image")}

    async def view(args):
        handle = args["handle"]
        return ToolOutcome(text=f"[receipt {handle}] the figure",
                           figures=[figures[handle.rsplit(":", 1)[-1]]] if ":" in handle else [])

    schema = {"type": "object", "properties": {"handle": {"type": "string"}}, "required": ["handle"]}
    return ToolSet([Tool(name="view_receipt", description="Open a receipt.", input_schema=schema,
                         execute=view, read_only=True)]), TurnState()


#: The media limits of a provider that takes PNG and JPEG images (``models.providers._media``).
def _limits():
    from auto_research.models.providers._media import MediaLimits

    return MediaLimits(image_mimes=frozenset({"image/png", "image/jpeg"}))


def _door(tools, turn):
    from auto_research.guard.server import Door

    return Door(tools, turn, store=lambda: None, session={})


async def _sdk_handshake(query: Any, name: str) -> None:
    """The MCP handshake the CLI opens each SDK server's session with (the SDK serves its in-process
    servers over mcp's own transport since 0.2.140, which answers nothing before it)."""
    await query._handle_sdk_mcp_request(name, {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "claude-code", "version": "test"}}})
    await query._handle_sdk_mcp_request(name, {"jsonrpc": "2.0", "method": "notifications/initialized"})


def _sdk_request(config: dict, method: str, params: dict) -> dict:
    """One JSON-RPC request through the claude-agent-sdk's own router for an SDK MCP server, as
    its client registers the servers of ``ClaudeAgentOptions.mcp_servers``, after the CLI's handshake."""
    from claude_agent_sdk._internal.query import Query

    query = Query(transport=None, is_streaming_mode=True,
                  sdk_mcp_servers={config["name"]: config["instance"]})
    message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}

    async def go() -> dict:
        await _sdk_handshake(query, config["name"])
        return await query._handle_sdk_mcp_request(config["name"], message)

    return asyncio.run(go())


def _view(config: dict, handle: str) -> dict:
    return _sdk_request(config, "tools/call", {"name": "view_receipt", "arguments": {"handle": handle}})["result"]


def test_the_sdk_mcp_server_serves_the_door_with_media_for_the_member(tmp_path):
    """Transport (b): the tools the door serves, by name with their own schemas; a call runs through
    the door; a figure reaches an image-taking member as image content and a text-only member as
    the sanitiser's note; a refusal is the guard's text, never a schema pre-check's."""
    from auto_research.guard.server import sdk_mcp_server
    from auto_research.models.providers import MediaCapability

    tools, turn = _figure_tools(tmp_path)
    seeing = sdk_mcp_server(_door(tools, turn), capability=MediaCapability(images=True, native_documents=True),
                            limits=_limits())
    listed = _sdk_request(seeing, "tools/list", {})["result"]["tools"]
    assert [(t["name"], t["inputSchema"], t["annotations"]["readOnlyHint"]) for t in listed] == [
        ("view_receipt", tools.get("view_receipt").input_schema, True)]

    text, image = _view(seeing, "h:ratio")["content"]
    assert text == {"type": "text", "text": "[receipt h:ratio] the figure"}
    assert image == {"type": "image", "data": base64.b64encode(_PNG).decode(), "mimeType": "image/png"}

    blind = sdk_mcp_server(_door(tools, turn), capability=MediaCapability(images=False, native_documents=False),
                           limits=_limits(), viewers=["analyst_worker_1"])
    (note,) = _view(blind, "h:ratio")["content"]
    assert note["text"].startswith("[receipt h:ratio] the figure\n\n[withheld] Your model reads text")
    assert "analyst_worker_0:ratio.png" in note["text"] and "analyst_worker_1" in note["text"]

    refused = _sdk_request(seeing, "tools/call", {"name": "view_receipt", "arguments": {"handle": "h", "page": 2}})
    assert refused["result"]["isError"] is True
    assert refused["result"]["content"][0]["text"].startswith("view_receipt was not run: argument page")


def test_mcp_images_get_the_adapters_media_checks(tmp_path):
    """§9.3.9 on the MCP path, through the adapters' own media handling: an image whose declared type
    differs from its bytes is sent as the bytes' type; one that does not decode is withheld with
    the note; a file changed after its receipt is sent with the note naming the mismatch."""
    from auto_research.guard.server import sdk_mcp_server
    from auto_research.models.providers import MediaCapability

    tools, turn = _figure_tools(tmp_path)
    config = sdk_mcp_server(_door(tools, turn), capability=MediaCapability(images=True, native_documents=True),
                            limits=_limits())

    text, image = _view(config, "h:mislabelled")["content"]
    assert image["mimeType"] == "image/jpeg" and base64.b64decode(image["data"]) == _jpeg()

    (withheld,) = _view(config, "h:broken")["content"]
    assert "[withheld]" in withheld["text"] and "analyst_worker_0:broken.png" in withheld["text"]

    (tmp_path / "ratio.png").write_bytes(_jpeg())
    text, _ = _view(config, "h:ratio")["content"]
    assert "[changed] ratio.png" in text["text"]


def test_a_transport_serves_each_turns_own_door(tmp_path):
    """One door per turn: a server built on the driver's reference to the current door takes the
    next turn's door at its next call, so a fault of one turn never answers the next."""
    from auto_research.guard.server import FAULT_TEXT, Door, sdk_mcp_server
    from auto_research.models.providers import MediaCapability

    first, second = _Unit(), _Unit()
    current = {"door": first.door()}
    config = sdk_mcp_server(lambda: current["door"], capability=MediaCapability(images=True, native_documents=True),
                            limits=_limits())

    def call(name: str) -> dict:
        return _sdk_request(config, "tools/call", {"name": name, "arguments": {"text": "x"} if name != "broken" else {}})["result"]

    assert call("broken")["content"][0]["text"] == FAULT_TEXT.format(name="broken")
    assert call("edit_report")["content"][0]["text"] == FAULT_TEXT.format(name="edit_report")
    current["door"] = second.door()
    assert call("edit_report")["content"][0]["text"] == "edited" and second.events == ["edit x"]
    assert isinstance(current["door"], Door) and current["door"].fault is None


@pytest.mark.slow
def test_the_http_mcp_server_serves_the_door_behind_its_token(tmp_path):
    """Transport (c): a Streamable-HTTP MCP client lists and calls the door's tools with the bearer
    token; a request without it, or with another, is answered 401."""
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    from auto_research.guard.server import DoorHttpServer
    from auto_research.models.providers import MediaCapability

    tools, turn = _figure_tools(tmp_path)

    async def go():
        server = DoorHttpServer(_door(tools, turn), capability=MediaCapability(images=True, native_documents=False),
                                limits=_limits())
        await server.start()
        try:
            assert server.url.startswith("http://127.0.0.1:") and server.env() == {"AR_DOOR_TOKEN": server.token}
            client = httpx.AsyncClient(headers={"Authorization": f"Bearer {server.token}"}, timeout=30)
            async with client, streamable_http_client(server.url, http_client=client) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    names = [t.name for t in (await session.list_tools()).tools]
                    result = await session.call_tool("view_receipt", {"handle": "h:ratio"})
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            async with httpx.AsyncClient(timeout=30) as bare:
                refused = [(await bare.post(server.url, json=body, headers=headers)).status_code
                           for headers in ({}, {"Authorization": "Bearer wrong"})]
            return names, result, refused
        finally:
            await server.aclose()

    names, result, refused = asyncio.run(go())
    assert names == ["view_receipt"] and not result.isError
    assert result.content[0].text == "[receipt h:ratio] the figure" and result.content[1].mimeType == "image/png"
    assert refused == [401, 401]

"""The tool server: the door through which every call into the unit's own tools passes, whatever
agent runtime drives the unit (CLAUDE.md §9.2, §9.3; Phase 3 step 3, row TS).

The unit's own tools are the report tools, ``turn_end``, the channel, ``view_receipt``, toolkit
tools, papers and literature, the catalog, the REPL environment tools and the coding pipeline; a
runtime keeps its own read, edit, web and shell (ruling R6). The door is built from the unit's
composed tool set (``agents.loop_hooks.tool_set``: the same ``Tool`` objects the ``auto_research``
loop dispatches to, so receipts, ledger lines and result texts are the in-loop ones) and the turn's
``guard.turn.TurnState``:

- :class:`Door` — transport-free: :meth:`Door.list_tools`, :meth:`Door.call` (the call's ledger
  lines written through the door's own sink) and :meth:`Door.dispatch` (the guard chain alone, for a
  host that writes its own lines). Nothing runs after an accepted ``turn_end``; a ``turn_end`` is
  refused while another guarded call is in flight (:data:`STILL_RUNNING`), and holds the door while
  it runs.
- the transports: (a) :class:`DoorHook`, in-process, for the ``auto_research`` loop; (b)
  :func:`sdk_mcp_server`, the claude-agent-sdk's in-process MCP server; (c)
  :class:`DoorHttpServer`, Streamable-HTTP MCP behind a bearer token, for openai-codex. (b) and (c)
  serve one MCP server (:func:`mcp_server`), whose results carry text and images, the images and
  documents passed through the model-input sanitiser for the member and the adapters' own media
  handling (§9.3.9). The servers read the current turn's door at each request (one door per turn),
  and take the runtime's own call ids from the driver's resolver (``Door.call_ids``).
"""

from __future__ import annotations

import asyncio
import inspect
import itertools
import json
import secrets
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import Any

from auto_research.guard.exit import refusal
from auto_research.guard.receipts import call_record
from auto_research.guard.turn import CALL, TurnState
from auto_research.harness.loop import (
    TOOL_CALL_EVENT,
    Hook,
    LoopHost,
    Proceed,
    ToolRun,
    harness_answer,
)
from auto_research.harness.tools import ToolOutcome, ToolSet
from auto_research.models.types import ToolCall

#: How a call is answered once the door has failed in the runtime's own code (:attr:`Door.fault`):
#: the driver ends the unit's turn as its recorded failure (§9.3.8); the model reads only this.
FAULT_TEXT = (
    "{name}: the runtime failed in its own code during this turn, so the turn is ending as a "
    "recorded failure. End your turn now."
)

#: How a terminal call is answered while other guarded calls are in flight (main's ruling: refused at
#: once, never waiting, so an unbounded call such as ``wait_for_reply`` cannot hold the turn open).
STILL_RUNNING = "{name} was not run: {running} still running. Call {name} again once {done}."


@dataclass
class DoorContext:
    """What a ``wrap_tool`` hook inside the door sees of its host when no loop runs the unit:
    ``session``, the unit's session dict (the produced pins, ``session["produced"]``); ``host``, the
    door's ``ledger`` (``None`` without one) and ``turn_id``, the turn it writes for (the role's
    ``RoleHost.turn_id``), read as a loop's context offers them."""

    session: dict[str, Any] = field(default_factory=dict)
    host: Any = None
    turn_id: str | None = None


class Door:
    """The guard behind one unit turn's tools (module docstring).

    ``tools``: the unit's composed set; ``turn``: the turn's state, where ``turn_end`` records its
    acceptance and the exit rules read it (required). ``store()``: the unit's receipt store, read at
    each call, for the call's record (``guard.receipts.call_record``). ``channel``: the seat's quick
    channel (``guard.channel.Channel``), whose rules (``Channel.hook``) hold on every call. ``wraps``:
    further ``wrap_tool`` hooks, outermost first (``guard.channel.CoderEvent``'s link tags, the
    caller's ``OnResult``); each is called with a :class:`DoorContext` when no loop hosts the door.
    ``ledger``: a ``harness.loop.LoopHost`` (``label``, ``record``, ``part``; the role's
    ``RoleHost``) through which :meth:`call` writes the call's ``tool_call`` and ``tool_result``
    lines. ``session``: the unit's session dict (its produced pins). ``store`` and ``session`` are
    required, so no caller drops a receipt handle or a pin by leaving them out. ``omit``: tool names
    the door does not serve (a runtime's own basic tools, R6): neither listed nor run.
    ``call_ids(name, arguments)``: the runtime's own id for a call :meth:`call` is given none, as
    ``(call_id, iteration)`` or ``None`` (may be awaitable, waited for ``door_call_id_wait_s``). Its
    contract: it is fed by an event its runtime orders **before** the MCP request (Claude's
    PreToolUse hook, which the CLI awaits before calling the tool; Codex's ``item/started``
    ``mcpToolCall`` notification, awaited), never by a stream read that races the request; two
    identical calls (same name and arguments) are answered in the order of their pre-call events;
    each id is answered once (an id used twice in one turn is the door's fault). A resolver that
    raises is the door's fault. ``on_fault(exc, name, call_id)``: called once, when an exception
    escapes a call or the resolver (:attr:`fault`). ``gate``: the run's stop (``guard.stop.StopGate``);
    a call arriving once it is requested is answered :data:`guard.stop.NOT_RUN` and runs nothing (row
    TT, main's ruling 2026-12-04: after a stop nothing new starts).

    One door serves one turn: a fault, the documents its lines carried and the turn's state stay
    with it. A transport that outlives a turn resolves the current door at each call."""

    def __init__(
        self,
        tools: ToolSet,
        turn: TurnState,
        *,
        store: Callable[[], Any],
        session: dict[str, Any],
        channel: Any = None,
        wraps: Sequence[Hook] = (),
        ledger: LoopHost | None = None,
        omit: Iterable[str] = (),
        call_ids: Callable[[str, Mapping[str, Any]], Any] | None = None,
        on_fault: Callable[[BaseException, str, str], Any] | None = None,
        gate: Any = None,
    ) -> None:
        if not isinstance(turn, TurnState):
            raise TypeError("Door needs the turn's guard.turn.TurnState: its exit rules read it")
        self.tools = tools
        self.turn = turn
        self.store = store
        self.channel = channel
        self.wraps = tuple(wraps)
        self.ledger = ledger
        self.context = DoorContext(session, ledger, getattr(ledger, "turn_id", None))
        self.omit = frozenset(omit)
        self.call_ids = call_ids
        self.on_fault = on_fault
        self.gate = gate
        self._minted = (f"door_{secrets.token_hex(4)}", itertools.count(1))
        self._used: set[str] = set()  # the call ids this turn's lines carry
        #: The first exception that escaped a call (a fault of the runtime's own code), or ``None``.
        self.fault: BaseException | None = None
        self._closing = False  # a terminal call holds the door
        self._running: list[str] = []  # the names of the non-terminal calls in flight
        self._idle: asyncio.Condition | None = None
        self._carried: set[str] = set()  # documents the door's own lines already carried

    # -- what the door serves --

    def list_tools(self) -> list[dict]:
        """The definitions the door serves, in order (read live, as the loop reads each view)."""
        return [tool.definition() for tool in self.tools if tool.name not in self.omit]

    def tool(self, name: str) -> Any:
        """The served tool named ``name``, or ``None`` (an omitted name included)."""
        return None if name in self.omit else self.tools.get(name)

    # -- one call --

    async def call(self, name: str, arguments: Mapping[str, Any], call_id: str | None = None, *,
                   iteration: int | None = None) -> tuple[str, ToolOutcome]:
        """Run one call through the door and write its ledger lines through ``ledger``: the
        ``tool_call`` line before it runs, the ``tool_result`` line after, in the shape the
        ``auto_research`` loop writes them (``iteration`` joins both when known). Returns
        ``(call_id, outcome)``, the id the door used with the outcome, so a driver keys the result
        by it.

        The id: ``call_id`` when given, else the runtime's own from ``call_ids`` (an awaitable
        answer waited for at most ``door_call_id_wait_s``), else one the door mints
        (``door_<8 hex>_<n>``), both lines saying so (``call_id_minted``). An id used twice in one
        turn is a fault, never reused. An exception escaping the call or the resolver becomes
        :attr:`fault`: ``on_fault`` is told, the call is answered with :data:`FAULT_TEXT` and no
        ``tool_result`` line, and so is every later call."""
        at: dict[str, Any] = {}
        try:
            if call_id is None and self.call_ids is not None:
                found = await self._resolved(name, arguments)
                if found is not None:
                    call_id, known = found
                    iteration = iteration if iteration is not None else known
            if call_id is None:
                prefix, count = self._minted
                call_id, at["call_id_minted"] = f"{prefix}_{next(count)}", True
            if call_id in self._used:
                raise RuntimeError(f"the call id {call_id!r} was used twice in one turn")
            self._used.add(call_id)
        except Exception as exc:  # noqa: BLE001 — the resolver is the driver's code: its fault
            return await self._failed(exc, name, call_id or "")
        if iteration is not None:
            at = {"iteration": iteration, **at}
        run = ToolRun(call=ToolCall(id=call_id, name=name, arguments=dict(arguments)),
                      tool=self.tool(name), arguments=dict(arguments))
        if self.ledger is not None:
            await self.ledger.record(
                TOOL_CALL_EVENT, level=7, summary=f"{self.ledger.label} calling {name}",
                data={**at, "tool": name, "tool_call_id": call_id,
                      "args": json.dumps(dict(arguments), default=str, sort_keys=True)},
            )
        try:
            outcome = await self.dispatch(run)
        except asyncio.CancelledError as exc:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise  # a cancel of this task passes (§9.3.8)
            return await self._failed(exc, name, call_id)
        except Exception as exc:  # noqa: BLE001 — the runtime's own fault, recorded by the driver
            return await self._failed(exc, name, call_id)
        if self.ledger is not None:
            await self._result_line(run, outcome, at)
        return call_id, outcome

    async def _resolved(self, name: str, arguments: Mapping[str, Any]) -> tuple[str, int | None] | None:
        """The runtime's own ``(call_id, iteration)`` from ``call_ids``, or ``None`` (no answer, or
        an awaitable answer later than ``door_call_id_wait_s``, ``env.runtime_timeouts``)."""
        from auto_research.env import runtime_timeouts

        assert self.call_ids is not None
        found = self.call_ids(name, arguments)
        if inspect.isawaitable(found):
            try:
                found = await asyncio.wait_for(found, runtime_timeouts().door_call_id_wait_s)
            except TimeoutError:
                return None
        return found

    async def dispatch(self, run: ToolRun, ctx: Any = None) -> ToolOutcome:
        """The guard chain for one call, writing no ledger line: after a fault, the call answered;
        the door's serialisation (a terminal call waits for another terminal call, is refused while
        any other call is in flight (:data:`STILL_RUNNING`, unless the turn is already accepted) and
        holds the door while it runs; any other call waits while it is held, then counts in
        ``turn.in_flight``); ``guard.exit.refusal`` (nothing runs after an accepted terminal call);
        ``wraps``; the call's record onto ``run`` (``receipt``, ``ledger``, ``history``) and its
        pins into ``ctx.session["produced"]``; the channel's rules; the harness's own answers
        (``harness.loop.harness_answer``); the tool. ``ctx`` is the host loop's context, else the
        door's own (:class:`DoorContext`)."""
        ctx = ctx if ctx is not None else self.context
        name = run.call.name
        if self.fault is not None:
            return ToolOutcome(text=FAULT_TEXT.format(name=name), is_error=True)
        if self.gate is not None and self.gate.requested():
            from auto_research.guard.stop import NOT_RUN as STOPPING

            return ToolOutcome(text=STOPPING.format(name=name), is_error=True)
        terminal = run.tool is not None and run.tool.terminal
        idle = self._condition()
        counted = ExitStack()
        async with idle:
            await idle.wait_for(lambda: not self._closing)
            if terminal:
                if self.turn.accepted is None and self.turn.in_flight:
                    return self._still_running(name)
                self._closing = True
            else:
                counted.enter_context(self.turn.running())
                self._running.append(name)
                counted.callback(self._running.remove, name)
        try:
            refused = refusal(self.turn, name)
            if refused is not None:
                return refused
            accepted, tagged = self.turn.accepted, CALL.set(run.call.id)
            try:
                outcome = await self._chain(ctx)(run)
            finally:
                CALL.reset(tagged)
            await self._commit_lines(ctx, run.call, accepted is None and self.turn.accepted is not None)
            return outcome
        finally:
            counted.close()
            async with idle:
                if terminal:
                    self._closing = False
                idle.notify_all()

    # -- inside --

    async def _commit_lines(self, ctx: Any, call: ToolCall, accepted: bool) -> None:
        """The call's own commit lines, before its ``tool_result`` line: the ``report.saved`` line
        of each version it saved (``turn.saved`` entries tagged with its id, queued by
        ``guard.report.save_versions``), then, when it is the ``turn_end`` the guard accepted, the
        ``turn.accepted`` line, after the acceptance's effects and their versions. A resume reads
        these (``guard.report.report_drafts``)."""
        host, turn_id = getattr(ctx, "host", None), getattr(ctx, "turn_id", None)
        mine = [entry for entry in self.turn.saved if entry.get("call") == call.id]
        self.turn.saved[:] = [entry for entry in self.turn.saved if entry.get("call") != call.id]
        if host is None:
            return  # no ledger: nothing replays this turn
        for entry in mine:
            await host.record(
                "report.saved", level=7,
                summary=(f"{host.label} withdrew {entry['target']}" if entry.get("withdrawn")
                         else f"{host.label} saved {entry['target']} version {entry['version']}"),
                data={"turn": turn_id, **entry})
        if accepted:
            await host.record("turn.accepted", level=7,
                              summary=f"{host.label}'s {call.name} was accepted",
                              data={"turn": turn_id, "call": call.id, "tool": call.name,
                                    # The result report's class (``TurnState.report_class``), for
                                    # ``monitor.metrics``; ``None`` for a turn writing none.
                                    "class": self.turn.report_class})

    def _still_running(self, name: str) -> ToolOutcome:
        running = list(dict.fromkeys(self._running)) or ["another call"]
        one = len(running) == 1
        return ToolOutcome(
            text=STILL_RUNNING.format(
                name=name, running=", ".join(running) + (" is" if one else " are"),
                done="it has returned" if one else "they have returned"),
            is_error=True,
        )

    def _condition(self) -> asyncio.Condition:
        if self._idle is None:
            self._idle = asyncio.Condition()
        return self._idle

    def _chain(self, ctx: Any) -> Proceed:
        proceed: Proceed = self._execute
        if self.channel is not None:
            proceed = _layer(self.channel.hook, ctx, proceed)
        proceed = self._recorded(ctx, proceed)
        for hook in reversed(self.wraps):
            proceed = _layer(hook, ctx, proceed)
        return proceed

    def _recorded(self, ctx: Any, inner: Proceed) -> Proceed:
        async def record(run: ToolRun) -> ToolOutcome:
            outcome = await inner(run)
            produced = ctx.session.setdefault("produced", [])
            done = call_record(self.store(), run.call.name, outcome, produced)
            produced.extend(done.pins)
            run.receipt = done.receipt
            run.history["result_receipt"] = done.receipt
            run.ledger.update(done.ledger)
            return outcome
        return record

    @staticmethod
    async def _execute(run: ToolRun) -> ToolOutcome:
        answer = harness_answer(run)
        if answer is not None:
            return answer
        assert run.tool is not None
        return await run.tool.execute(run.arguments)

    async def _failed(self, exc: BaseException, name: str, call_id: str) -> tuple[str, ToolOutcome]:
        if self.fault is None:
            self.fault = exc
            if self.on_fault is not None:
                told = self.on_fault(exc, name, call_id)
                if asyncio.iscoroutine(told):
                    await told
        return call_id, ToolOutcome(text=FAULT_TEXT.format(name=name), is_error=True)

    async def _result_line(self, run: ToolRun, outcome: ToolOutcome, at: Mapping[str, Any]) -> None:
        """The ``tool_result`` line (:func:`result_line`); a document rides the line of the first
        result that carried it this turn."""
        assert self.ledger is not None
        nested = [d for d in outcome.documents if d.sha256 not in self._carried]
        self._carried.update(d.sha256 for d in nested)
        await result_line(self.ledger, run.call, outcome, at={**at, **run.ledger},
                          documents=nested, history=run.history)


async def result_line(ledger: LoopHost, call: ToolCall, outcome: ToolOutcome, *,
                      at: Mapping[str, Any] = {}, documents: Sequence[Any] = (),
                      history: Mapping[str, Any] = {}) -> None:
    """A call's ``tool_result`` line through ``ledger``, as the loop writes it
    (``harness.loop._Loop._settle``): ``at`` joins the line's data (the iteration, the call's
    record, ``interrupted``), ``history`` its history part (the result receipt), so the
    conversation rebuilt from the ledger (``agents.history.rebuild``) reads what the model read."""
    await ledger.record(
        "tool_result", level=7,
        summary=f"{ledger.label} tool {call.name} {'failed' if outcome.is_error else 'returned'}",
        data={**at, "tool": call.name, "tool_call_id": call.id, "is_error": outcome.is_error,
              "chars": len(outcome.text), "figure_count": len(outcome.figures), "text": outcome.text,
              **ledger.part("tool_result", figures=outcome.figures, documents=list(documents),
                            **history)},
    )


def _layer(hook: Hook, ctx: Any, inner: Proceed) -> Proceed:
    async def layer(run: ToolRun) -> ToolOutcome:
        return await hook.wrap_tool(ctx, run, inner)
    return layer


class DoorHook(Hook):
    """Transport (a), in-process: the ``auto_research`` loop's calls answered by ``door``
    (:meth:`Door.dispatch` with the loop's context, so the produced pins land in the loop's
    session). It never proceeds to the loop's own execution; the loop writes the call's lines,
    reading what the door put on the call (``receipt``, ``ledger``, ``history``)."""

    def __init__(self, door: Door) -> None:
        self.door = door

    async def wrap_tool(self, ctx: Any, run: ToolRun, proceed: Proceed) -> ToolOutcome:
        return await self.door.dispatch(run, ctx)


# ── MCP: one server for both SDK transports ───────────────────────────────────────────────────


def _current(door: Any) -> Callable[[], Any]:
    """A callable returning the current turn's door: ``door`` itself when it is callable (a
    driver's reference, e.g. a bound ``current`` method), else a fixed door."""
    return door if callable(door) else (lambda: door)


async def mcp_content(outcome: ToolOutcome, capability: Any, limits: Any,
                      viewers: Sequence[str] = ()) -> list[Any]:
    """``outcome`` as MCP content for a member of ``capability`` (``models.providers.
    MediaCapability``) whose provider sets ``limits`` (``models.providers.media_limits``, ``None``
    for a provider with none): its text, then its figures as images. Each medium passes the
    model-input sanitiser (§9.3.9; MCP carries text and images, so a document goes as its local
    parse, with its crops for a member that takes images), then the adapters' own media handling
    (``models.providers._media``: the bytes checked against the figure's receipted hash, an image
    that does not decode withheld, a declared type corrected to the bytes' own, the provider's
    shape and size limits with re-encoding), each note appended to the text. Run in a worker
    thread: a paper's first parse is a long Docling run (ruling A3), and the event loop runs on."""
    return await asyncio.to_thread(_mcp_content, outcome, capability, limits, tuple(viewers))


def _mcp_content(outcome: ToolOutcome, capability: Any, limits: Any, viewers: tuple[str, ...]) -> list[Any]:
    from mcp import types

    from auto_research.models.providers import MediaCapability
    from auto_research.models.providers._media import MediaPlan, iter_media, plan_media
    from auto_research.models.sanitise import sanitise
    from auto_research.models.types import ToolResultMessage, ToolResultPart

    part = ToolResultPart(content=outcome.text, is_error=outcome.is_error,
                          figures=outcome.figures, documents=outcome.documents)
    if part.figures or part.documents:
        member = MediaCapability(images=capability.images, native_documents=False)
        (message, *_), _, _ = sanitise([ToolResultMessage(results=[part])], (), (), member,
                                       viewers=viewers)
        part = message.results[0]
    images, notes = [], []
    if part.figures:
        message = ToolResultMessage(results=[part])
        plan = plan_media(iter_media([message]), limits) if limits is not None else MediaPlan()
        for figure in part.figures:
            try:
                resolved = plan.resolve(figure)
            except OSError as exc:
                notes.append(f"[withheld] {figure.path.name}: unreadable ({exc}).")
                continue
            if resolved.note:
                notes.append(resolved.note)
            if not resolved.dropped:
                images.append(types.ImageContent(type="image", data=resolved.b64(),
                                                 mimeType=resolved.mime))
    text = "\n\n".join([part.content, *notes]) if notes else part.content
    return [types.TextContent(type="text", text=text), *images]


def mcp_server(door: Door | Callable[[], Door], *, capability: Any, limits: Any,
               viewers: Sequence[str] = (), name: str = "guard") -> Any:
    """The door as an MCP server (``mcp.server.lowlevel.Server``). ``door`` is the turn's door, or
    a callable the driver points at each turn's door, read at every request, so nothing of one
    turn (a fault, its turn state) reaches the next. ``tools/list`` serves :meth:`Door.list_tools`
    (a ``read_only`` tool with ``readOnlyHint``); ``tools/call`` runs :meth:`Door.call` with no id
    (the door's ``call_ids`` names the runtime's own, else the door mints one), with no schema
    pre-check, so every refusal the model reads is the guard's; the result is
    :func:`mcp_content`."""
    from mcp import types
    from mcp.server.lowlevel import Server

    current = _current(door)
    server = Server(name)

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        door = current()
        return [
            types.Tool(name=tool.name, description=tool.description, inputSchema=tool.input_schema,
                       annotations=types.ToolAnnotations(readOnlyHint=True) if tool.read_only else None)
            for tool in door.tools if tool.name not in door.omit
        ]

    @server.call_tool(validate_input=False)
    async def call_tool(tool: str, arguments: dict[str, Any]) -> types.CallToolResult:
        _, outcome = await current().call(tool, arguments or {})
        return types.CallToolResult(content=await mcp_content(outcome, capability, limits, viewers),
                                    isError=outcome.is_error)

    return server


def sdk_mcp_server(door: Door | Callable[[], Door], *, capability: Any, limits: Any,
                   viewers: Sequence[str] = (), name: str = "guard") -> dict[str, Any]:
    """Transport (b): the claude-agent-sdk's in-process MCP server config (what
    ``claude_agent_sdk.create_sdk_mcp_server`` returns) over :func:`mcp_server`, for
    ``ClaudeAgentOptions.mcp_servers={name: ...}``; the model sees each tool as
    ``mcp__<name>__<tool>``."""
    return {"type": "sdk", "name": name, "instance": mcp_server(
        door, capability=capability, limits=limits, viewers=viewers, name=name)}


class DoorHttpServer:
    """Transport (c): :func:`mcp_server` over Streamable HTTP on the loopback interface, an
    ephemeral port, every request carrying the per-session bearer token (the coder's
    ``EscalationServer`` pattern, sharing its ``LoopbackServer``), with FastMCP's loopback
    DNS-rebinding protection. ``url`` and ``env()`` (the token under ``token_env``, default
    ``AR_DOOR_TOKEN``; the runtime's process reads it, so its name joins the process's allowed
    variables, ``sandbox.agent_env.agent_env_names(sets=...)``) are what a runtime needs;
    :meth:`start`, then :meth:`aclose`. ``door`` as :func:`mcp_server` takes it (a server living
    across turns is given a callable)."""

    def __init__(self, door: Door | Callable[[], Door], *, capability: Any, limits: Any,
                 viewers: Sequence[str] = (), name: str = "guard", host: str = "127.0.0.1",
                 token_env: str = "AR_DOOR_TOKEN") -> None:
        from auto_research.sandbox.coder.escalation_server import LoopbackServer

        self._server = mcp_server(door, capability=capability, limits=limits, viewers=viewers,
                                  name=name)
        self._loopback = LoopbackServer(host)
        self.token_env = token_env
        self.token = secrets.token_urlsafe(32)

    @property
    def url(self) -> str:
        return self._loopback.url("/mcp")

    def env(self) -> dict[str, str]:
        """The environment entry the runtime reads its bearer token from."""
        return {self.token_env: self.token}

    async def start(self) -> None:
        from contextlib import asynccontextmanager

        from mcp.server.fastmcp.server import StreamableHTTPASGIApp
        from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
        from mcp.server.transport_security import TransportSecuritySettings
        from starlette.applications import Starlette
        from starlette.routing import Route

        from auto_research.sandbox.coder.escalation_server import with_bearer_auth

        # The loopback defaults FastMCP applies (the coder's server): DNS-rebinding protection.
        manager = StreamableHTTPSessionManager(app=self._server, security_settings=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"],
            allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"],
        ))

        @asynccontextmanager
        async def lifespan(_app: Any):
            async with manager.run():
                yield

        app = Starlette(routes=[Route("/mcp", endpoint=StreamableHTTPASGIApp(manager))],
                        lifespan=lifespan)
        await self._loopback.start(with_bearer_auth(app, self.token))

    async def aclose(self) -> None:
        await self._loopback.aclose()


# ── open calls at a resume (step 5 R2b; design R1 §1, the door's row; CLAUDE.md §9.7 Resume) ───

#: How a call that was running when the run stopped is answered, unless its tool answers for itself
#: (:data:`INTERRUPTED_ANSWERS`). ``{tool}``, ``{time}`` (when the run stopped).
INTERRUPTED_TEXT = ("{tool} was interrupted when the run stopped at {time}; its result was not "
                    "recorded. Call it again if you still need it.")
#: How a call of the batch that had not started when the run stopped is answered.
NOT_STARTED_TEXT = ("{tool} was not run: the run stopped at {time} before it started. Call it again "
                    "if you still need it.")


@dataclass(frozen=True)
class OpenCall:
    """A call the model made in its turn's last batch that the ledger holds no result for: the run
    stopped while it ran (``started``: its ``tool_call`` line is recorded, at ledger ``sequence``)
    or before it started. ``instance`` is the unit instance (the rows' ``actor``), ``turn`` the
    history turn id, ``action`` the turn's action (its ``turn_start`` line's ``<role>.<action>``),
    ``stopped_at`` the time of the ledger's last row, as the answer states it."""

    instance: str
    turn: str
    action: str | None
    tool: str
    call_id: str
    arguments: dict[str, Any]
    started: bool
    sequence: int | None
    iteration: int | None
    stopped_at: str


#: A tool's own answer to its interrupted call: ``answer(call, rows) -> text | ToolOutcome | None``
#: over the run's ledger rows, saying what was actually done (a text: an ``is_error`` answer; a
#: ``ToolOutcome``: taken as it is, e.g. an accepted ``turn_end``; ``None``: the plain answer).
#: Filled by the tool's owner at import with :func:`answer_interrupted`.
InterruptedAnswer = Callable[[OpenCall, Sequence[Mapping[str, Any]]], "str | ToolOutcome | None"]
INTERRUPTED_ANSWERS: dict[str, InterruptedAnswer] = {}


def answer_interrupted(tool: str, answer: InterruptedAnswer) -> None:
    """Register ``tool``'s own answer to an interrupted call (ruling 2026-11-23: an interrupted call
    is answered with what was actually done; a tool whose effect can be checked on the ledger says
    so, e.g. ``spawn``: the child is up, named, or no child was created)."""
    INTERRUPTED_ANSWERS[tool] = answer


def _stopped_at(rows: Sequence[Mapping[str, Any]]) -> str:
    from datetime import UTC, datetime

    for row in reversed(rows):
        try:
            return datetime.fromisoformat(str(row["created_at"])).astimezone(UTC).strftime(
                "%Y-%m-%d %H:%M:%S UTC")
        except (KeyError, ValueError):
            continue
    return "an unrecorded time"


def open_calls(rows: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], list[OpenCall]]:
    """Each turn's open calls from the run's ledger rows (``monitor.events.read_rows``), keyed by
    ``(instance, turn id)``, in the model's call order: the calls of the turn's last model request
    (its last ``model`` history part) with no ``tool_result`` line of the instance (an interrupted
    answer counts, so a second replay finds none); a call of the runtime's own tools counts as
    answered by its ``runtime_tool_result`` line (step 5 R2e: one still running when the run
    stopped is answered on our record too, so the conversation rebuilt from it closes its batch;
    the SDK session shows its own answer). Reads only; the resume sequence answers the unfinished
    turns' (:func:`record_interrupted`)."""
    from auto_research.agents.history import HISTORY_KEY, decode_response
    from auto_research.harness.runtime import RUNTIME_TOOL_CALL_EVENT, RUNTIME_TOOL_RESULT_EVENT

    rows = list(rows)
    actions: dict[tuple[str, str], str] = {}
    batches: dict[tuple[str, str], list[ToolCall]] = {}
    answered: set[tuple[str, str]] = set()
    started: dict[tuple[str, str], Mapping[str, Any]] = {}
    for row in rows:
        actor, event, data = row.get("actor"), str(row.get("event") or ""), row.get("data") or {}
        if not actor or not isinstance(data, Mapping):
            continue
        part = data.get(HISTORY_KEY) or {}
        kind, turn_id = part.get("part"), part.get("turn")
        if kind == "turn_start" and turn_id:
            actions[(actor, turn_id)] = event.rsplit(".", 2)[-2] if event.count(".") >= 2 else None
        elif kind == "model" and turn_id and part.get("in_history", True):
            batches[(actor, turn_id)] = list(decode_response(json.loads(part["response_json"])).tool_calls)
        if event.endswith(("." + TOOL_CALL_EVENT, "." + RUNTIME_TOOL_CALL_EVENT)):
            started[(actor, str(data.get("tool_call_id")))] = row
        elif event.endswith(".tool_result"):
            answered.add((actor, str(data.get("tool_call_id"))))
        elif event.endswith("." + RUNTIME_TOOL_RESULT_EVENT):
            answered.add((actor, str(data.get("tool_call_id"))))  # the runtime's own tool
    stopped = _stopped_at(rows)
    found: dict[tuple[str, str], list[OpenCall]] = {}
    for (actor, turn_id), calls in batches.items():
        iterations = [started[(actor, c.id)].get("data", {}).get("iteration")
                      for c in calls if (actor, c.id) in started]
        for call in calls:
            if (actor, call.id) in answered:
                continue
            line = started.get((actor, call.id))
            found.setdefault((actor, turn_id), []).append(OpenCall(
                instance=actor, turn=turn_id, action=actions.get((actor, turn_id)), tool=call.name,
                call_id=call.id, arguments=dict(call.arguments), started=line is not None,
                sequence=line.get("sequence") if line is not None else None,
                iteration=next((i for i in iterations if i is not None), None), stopped_at=stopped))
    return found


def interrupted_outcome(call: OpenCall, rows: Sequence[Mapping[str, Any]] = ()) -> ToolOutcome:
    """The answer a resumed turn records for ``call``: its tool's own answer
    (:data:`INTERRUPTED_ANSWERS`, read over ``rows``; a text is ``is_error``), else the plain one
    (``is_error``) for a call that ran
    (:data:`INTERRUPTED_TEXT`) or never started (:data:`NOT_STARTED_TEXT`)."""
    own = INTERRUPTED_ANSWERS.get(call.tool)
    text = own(call, rows) if own is not None else None
    if isinstance(text, ToolOutcome):
        return text  # what the tool's own record shows it did (an accepted turn_end)
    if text is None:
        plain = INTERRUPTED_TEXT if call.started else NOT_STARTED_TEXT
        text = plain.format(tool=call.tool, time=call.stopped_at)
    return ToolOutcome(text=text, is_error=True)


async def record_interrupted(ledger: LoopHost, call: OpenCall,
                             rows: Sequence[Mapping[str, Any]] = ()) -> ToolOutcome:
    """Answer ``call`` as interrupted through the same line a live result takes (:func:`result_line`:
    its ``tool_result`` line with its history part, marked ``interrupted: true``), so the
    conversation rebuilt from the ledger and the ledger agree. ``ledger`` is the unit's host for
    ``call.turn`` (the role's ``RoleHost(unit, call.action, call.turn)``). Returns the answer."""
    outcome = interrupted_outcome(call, rows)
    at = {"iteration": call.iteration} if call.iteration is not None else {}
    await result_line(ledger, ToolCall(id=call.call_id, name=call.tool, arguments=call.arguments),
                      outcome, at={**at, "interrupted": True})
    return outcome


__all__ = [
    "FAULT_TEXT", "INTERRUPTED_ANSWERS", "INTERRUPTED_TEXT", "NOT_STARTED_TEXT",
    "STILL_RUNNING", "Door", "DoorContext", "DoorHook", "DoorHttpServer", "InterruptedAnswer",
    "OpenCall", "answer_interrupted", "interrupted_outcome", "mcp_content", "mcp_server", "open_calls",
    "record_interrupted", "result_line", "sdk_mcp_server",
]

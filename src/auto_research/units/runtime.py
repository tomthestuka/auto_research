"""The driver: a unit's lifecycle outside the agent, for any agent runtime (Phase 3 step 3, DR3).

A unit's turn is run by its driver; the runtime that drives the model is the member's
(``models.yaml`` ``harness:``, ``RoleModelConfig.runtime``):

- :class:`LoopDriver` — ``auto_research``: the unit's own loop (``AgentRole._react_loop``: our model
  calls, the door in-process through ``guard.server.DoorHook``), exactly as before the driver;
- :class:`SessionDriver` — another runtime (claude-agent-sdk, openai-codex; the oracle's
  ``scripted``): one runtime session per fresh turn, continued by the turn's resumes; each unit turn
  is a ``harness.driven.DrivenTurn`` over the session's events, its tools served by the turn's door
  (``guard.server.Door``, which writes the calls' lines) through the session's
  :class:`SessionDoor`; its context is ours (§9.12, ruling R2): :func:`session_context` gives the
  turn the unit's compaction with the runtime's own fork (row CX).

Both take the loop's keyword arguments (``Unit._react`` calls :meth:`Driver.loop` where it called
``_react_loop``), so the channel, the kept turn, the wake and the turn's outcome stay the unit's.
Rows AC and AO register their runtimes in :data:`RUNTIMES`.
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib
import itertools
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from auto_research.harness.tools import ToolOutcome, ToolSet

#: The runtimes a unit may run on besides ``auto_research``: package name → ``"module:attribute"``
#: of a factory ``(unit) -> harness.runtime.Runtime``. Rows AC (claude-agent-sdk) and AO
#: (openai-codex) add theirs; a member naming a runtime not listed here is refused at launch
#: (``sandbox.coder.harness.check_coder_harness_supported``).
RUNTIMES: dict[str, str] = {
    "claude-agent-sdk": "auto_research.units.runtimes.claude_agent_sdk:ClaudeAgentRuntime",
    "openai-codex": "auto_research.units.runtimes.openai_codex:CodexRuntime",
}

#: Our own loop's runtime name (``RoleModelConfig.runtime``'s default).
OWN_RUNTIME = "auto_research"


class Driver(Protocol):
    """What a unit's turns run on."""

    #: Whether a resumed turn re-sends its kept conversation (our loop), so it is rebuilt from the
    #: ledger first (B8); a session holds its conversation itself.
    replays: bool

    async def loop(self, **loop_kwargs: Any) -> tuple[list, list, list]:
        """One unit turn: ``AgentRole._react_loop``'s arguments and return shape."""

    async def close(self) -> None:
        """Take down whatever outlives a turn (a runtime session); idempotent."""


def runtime_name(unit: Any) -> str:
    """The runtime the unit's model member names; ``auto_research`` for a model with no member
    configuration (a test's scripted model)."""
    return getattr(getattr(getattr(unit, "model", None), "config", None), "runtime", OWN_RUNTIME)


def runtime_factory(name: str) -> Callable[[Any], Any]:
    """The registered factory of runtime ``name`` (:data:`RUNTIMES`), imported on use."""
    target = RUNTIMES.get(name)
    if target is None:
        known = ", ".join(sorted(RUNTIMES)) or "none yet"
        raise ValueError(f"no unit runtime is registered as {name!r} (registered: {known})")
    module, _, attribute = target.partition(":")
    return getattr(importlib.import_module(module), attribute)


def driver_for(unit: Any) -> Driver:
    """The unit's driver, by its member's runtime. A definition granted the coding pipeline runs on
    ``auto_research`` until step 6 (the lead's nested authoring loop edits its message list)."""
    name = runtime_name(unit)
    if name == OWN_RUNTIME:
        return LoopDriver(unit)
    definition = getattr(unit, "definition", None)
    if getattr(definition, "coding_pipeline", False):
        raise ValueError(
            f"{getattr(unit, 'agent_key', None) or unit.role}: a unit granted the coding pipeline "
            f"runs on {OWN_RUNTIME} until Phase 3 step 6; its member names {name!r}")
    return SessionDriver(unit, runtime_factory(name))


class LoopDriver:
    """``auto_research``: the unit's own loop, unchanged."""

    replays = True

    def __init__(self, unit: Any) -> None:
        self.unit = unit

    async def loop(self, **loop_kwargs: Any) -> tuple[list, list, list]:
        return await self.unit._react_loop(**loop_kwargs)

    async def close(self) -> None:
        return None


@dataclass(frozen=True)
class SessionSpec:
    """What a runtime session starts from: the unit (its member, folder, reach and keys are the
    adapter's to read), the system prompt (``conventions.md`` + the role's), the conversation
    before the opening message (neutral messages: the earlier turn's record and the task's
    preamble), the session's door, the driver's stop policy for a runtime with a stop hook
    (``on_stop(stop, content) -> nudge | None``), and ``checked(call_id)``, which a runtime able to
    hold its own tool's result (a post-tool hook: claude-agent-sdk's PostToolUse) awaits before that
    result goes back to its model, so a spent window ends the turn before it samples again
    (``DrivenTurn.native_checked``; a runtime with no such hook, openai-codex, leaves it unused)."""

    unit: Any
    system: str
    history: Sequence[Any]
    #: The session's door; ``door.current`` is what a transport (``guard.server.sdk_mcp_server``,
    #: ``DoorHttpServer``) takes.
    door: SessionDoor
    on_stop: Callable[[str, str], Any]
    checked: Callable[[str], Awaitable[None]] = field(default=lambda call_id: _passed())


async def _passed() -> None:
    """``SessionSpec.checked`` of a spec built with no driver: nothing to wait for."""


class SessionDoor:
    """The door a session's transports serve, across the session's turns: :meth:`current` is the
    callable ``guard.server.mcp_server`` takes (it reads ``tools``, ``omit`` and ``call`` of what
    it returns, at every request), returning this proxy bound to the open turn's ``Door`` and
    ``DrivenTurn``. A call goes through the turn's door (which writes its lines), then carries the
    grace countdown the turn hands (``result_suffix``, after the line, as our loop adds it), then
    is handed to the turn (``door_result``: the door's results never come on the runtime's
    stream), and the call returns once the turn let it (``DrivenTurn.result_held``: the request's
    last result waits for the caps check it made due)."""

    def __init__(self) -> None:
        self._door: Any = None
        self._driven: Any = None
        #: The runtime hands a result's document to its agent as the file itself (claude-agent-sdk,
        #: ``SessionDriver.loop``): no parse, and the agent's own read of it is what is counted.
        self.native_documents = False

    def bind(self, door: Any, driven: Any) -> None:
        self._door, self._driven = door, driven

    def unbind(self) -> None:
        self._door = self._driven = None

    def current(self) -> SessionDoor:
        return self

    @property
    def tools(self) -> ToolSet:
        return self._door.tools if self._door is not None else ToolSet()

    @property
    def omit(self) -> frozenset[str]:
        return self._door.omit if self._door is not None else frozenset()

    def list_tools(self) -> list[dict]:
        return self._door.list_tools() if self._door is not None else []

    async def call(self, name: str, arguments: Mapping[str, Any],
                   call_id: str | None = None) -> tuple[str, ToolOutcome]:
        """``Door.call``'s shape: the call id the door used, and the outcome. The iteration is the
        turn's (the driver counts the requests the budget counts), never the runtime's own."""
        from auto_research.guard.receipts import result_receipt

        door, driven = self._door, self._driven
        if door is None:
            return call_id or "", ToolOutcome(
                text=f"{name} was not run: no turn of this unit is open.", is_error=True)
        if driven.compacting:  # the runtime's turn is being stopped for our compaction (row CX)
            if door.ledger is not None:
                await door.ledger.record(
                    COMPACTING_EVENT, level=4,
                    summary=f"{door.ledger.label}: {name} was not run (the turn is stopping for a compaction)",
                    data={"tool": name, "tool_call_id": call_id,
                          "args": json.dumps(dict(arguments), default=str, sort_keys=True)})
            return call_id or "", ToolOutcome(text=COMPACTING.format(name=name), is_error=True)
        used, outcome = await door.call(name, arguments, call_id, iteration=driven.ctx.iteration)
        suffix = driven.result_suffix()
        if suffix:
            outcome = dataclasses.replace(outcome, text=outcome.text + suffix)
        # The result's media step (the transport's ``guard.server.mcp_content``) parses each paper;
        # a first parse is a long Docling run (~40 s), so it runs here, before the result is handed
        # to the turn and held: the transport then reads the parse cache, and no wait of the turn
        # (a compaction's stop, row CX) is spent on it.
        if outcome.documents and not self.native_documents:
            from auto_research.models.providers._doc_parse import parse_document

            for document in outcome.documents:
                await asyncio.to_thread(parse_document, document)
        # The output's receipt rides its shadow result, as our loop's does, so a compaction's stub
        # names it.
        # A document the transport hands as the file reaches the shadow result only where the agent
        # reads it (the runtime's own read, ``ToolResult.documents``), never here.
        shadow = dataclasses.replace(outcome, documents=[]) if self.native_documents else outcome
        driven.door_result(used, name, shadow,
                           receipt=result_receipt(door.store(), outcome.receipt_call_id))
        driven.poke()
        accepted = driven.accepted()
        if accepted is not None and accepted[0] == name and \
                getattr(driven.runtime, "pre_tool_hook", True) is False:
            # A runtime with no pre-tool hook (Codex) would start a call the model put after
            # ``turn_end`` in the same response as soon as this result is back: it goes back only
            # once the turn's interrupt is out (bounded: a turn that never sends one has ended).
            from auto_research.harness.driven import INTERRUPT_TIMEOUT_S

            try:
                await asyncio.wait_for(driven.interrupt_sent(), INTERRUPT_TIMEOUT_S)
            except TimeoutError:
                pass
        # The result that answered the request's last call waits for the caps check it made due:
        # a spent window ends the turn, the runtime interrupted, before the runtime samples again.
        await driven.result_held()
        return used, outcome


class SessionDriver:
    """A unit on another runtime (module docstring). ``factory(unit)`` builds a session's runtime."""

    replays = False

    def __init__(self, unit: Any, factory: Callable[[Any], Any]) -> None:
        self.unit = unit
        self.factory = factory
        #: Open sessions by their unit session dict (the kept turn's), so a resume continues one.
        #: A session stays listed until its ``close`` completed (a close cut short is retried).
        self._sessions: dict[int, tuple[dict, Any, SessionDoor, str]] = {}
        self._driven: Any = None
        self._serial = itertools.count(1)

    async def _on_stop(self, stop: str, content: str = "") -> str | None:
        driven = self._driven
        return await driven.stop_decision(stop, content) if driven is not None else None

    async def _checked(self, call_id: str) -> None:
        driven = self._driven
        if driven is not None:
            await driven.native_checked(call_id)

    async def loop(
        self, *, seed_messages: Sequence[Any], tools: Any, action: str, cap: int,
        images: Sequence[Any] = (), on_result: Any = None, share_messages: bool = False,
        require_terminal: bool = False, free_tools: frozenset[str] = frozenset(),
        absolute_cap: int | None = None, terminal_tools: frozenset[str] = frozenset(),
        history_base: Mapping[str, Any] | None = None, task_receipt: str | None = None,
        turn_id: str | None = None, outcome: Any = None, session: dict[str, Any] | None = None,
        channel: Any = None, validator: Any = None,
    ) -> tuple[list, list, list]:
        from auto_research.agents import loop_hooks
        from auto_research.env import react_grace_rounds
        from auto_research.guard.turn import TurnState
        from auto_research.harness.driven import DrivenTurn
        from auto_research.units.runtimes import basic_tools
        from auto_research.models.types import ModelMessage

        unit = self.unit
        resumed = action == RESUME_ACTION
        kept = self._sessions.get(id(session)) if session is not None else None
        if resumed and kept is None:
            # The kept session was closed (by the run's teardown, or a turn since): a resume has
            # nothing to continue. It ends here, recorded; the texts it was woken for stay in the
            # inbox for the seat's next turn, which delivers them in full.
            unit._kept_turn = None
            await unit._record(
                f"{unit.role}.resume.{NO_SESSION_EVENT}", level=3,
                summary=f"{unit.agent_key or unit.role} had no session left to resume; the texts "
                        "wait for its next turn",
                data={"texts": len(unit.run_control.peek_inbox(unit.agent_key))
                      if getattr(unit, "run_control", None) is not None else 0},
            )
            return list(seed_messages), [], []
        turn = TurnState()
        tool_set = loop_hooks.tool_set(tools, free=free_tools, terminal=terminal_tools,
                                       channel=channel, validator=validator, turn=turn)
        opened = await loop_hooks.open_turn(
            unit, seed_messages=seed_messages, share_messages=share_messages, images=images,
            action=action, turn_id=turn_id, history_base=history_base,
            task_receipt=task_receipt, session=session,
        )
        host = loop_hooks.RoleHost(unit, action, opened.turn_id)
        held: list[Any] = []
        door = loop_hooks.role_door(
            unit, tool_set, turn, channel=channel, on_result=on_result, session=opened.session,
            ledger=host, link_tags=tools,
            on_fault=lambda exc, name, call_id: held[0].fault(exc, name, call_id) if held else None,
        )
        hooks = loop_hooks.role_hooks(unit, tools, outcome=outcome, require_terminal=require_terminal,
                                      on_result=on_result, turn=turn, door=door)
        key, keep = id(opened.session), False
        try:
            prepare = None
            if kept is None:
                # A fresh turn starts its own session; one kept for an earlier turn's resumes ends
                # here. Listed before it starts, so a cancel or a failure while it starts closes
                # it; started inside the turn's fault routing (``DrivenTurn.prepare``), so a
                # session that fails to start (or an earlier one that fails to close) is the unit's
                # recorded ``HarnessFault``, its parent told.
                proxy, runtime = SessionDoor(), self.factory(unit)
                sid = f"{unit.agent_key or unit.role}/s{next(self._serial)}"
                self._sessions[key] = (opened.session, runtime, proxy, sid)
                system = "\n\n".join(m.content for m in opened.messages
                                      if isinstance(m, ModelMessage) and m.role == "system")
                history = [m for m in opened.messages[:-1]
                           if not (isinstance(m, ModelMessage) and m.role == "system")]
                spec = SessionSpec(unit=unit, system=system, history=history, door=proxy,
                                   on_stop=self._on_stop, checked=self._checked)

                async def prepare() -> None:
                    await self.close(keep=key)
                    await runtime.start(spec)

                opening = opened.messages[-1]
            else:
                _, runtime, proxy, sid = kept
                opening = None  # a resume opens on the text it was woken for (``DrivenTurn``)
            # The runtime's side of the turn's door (rows AC, AO): its own call ids, from the event
            # it orders before each call (``Door.call_ids``); and ``omit``, our tools its own basic
            # tools replace (ruling R6, ``units.runtimes.BASIC_TOOLS``), which the door does not serve.
            door.call_ids = getattr(runtime, "call_ids", None)
            # A runtime handing a paper to its agent as the file itself (claude-agent-sdk) needs no
            # parse of it (``SessionDoor.call``).
            proxy.native_documents = bool(getattr(runtime, "native_documents", False))
            # Only what the unit holds as a basic tool, by its tool sets (``units.runtimes.basic_tools``:
            # the librarian's literature ``web_fetch`` stays ours).
            door.omit = frozenset(getattr(runtime, "omit", ())) & basic_tools(unit.definition)
            driven = DrivenTurn(
                runtime=runtime, opening=opening, messages=opened.messages, tools=tool_set,
                host=host, action=action, turn_id=opened.turn_id, cap=cap,
                absolute_cap=absolute_cap,
                grace_rounds=react_grace_rounds() if terminal_tools else 0, hooks=hooks,
                session=opened.session, notices=loop_hooks.NOTICES,
                accepted=lambda: turn.accepted, close=turn.close, prepare=prepare,
                context=session_context(unit, runtime),
            )
            held.append(driven)
            # The acceptance itself interrupts the runtime (ruling C6): told as the guard accepts.
            turn.on_accept = driven.accepted_now
            proxy.bind(door, driven)
            self._driven = driven
            try:
                result = await driven.run()
            finally:
                proxy.unbind()
                self._driven = None
            # A fresh turn is kept for a resume only once filed (E12); a resumed turn that ends
            # leaves its kept turn as it was.
            keep = kept is not None or result.terminal_call is not None
            if keep:
                self._stamp_pointers(sid)
        finally:
            if not keep:
                await self._close_one(key)
        return result.messages, result.figures, result.documents

    def _inbox(self) -> list[Any]:
        control = getattr(self.unit, "run_control", None)
        return list(control.peek_inbox(self.unit.agent_key)) if control is not None else []

    def _stamp_pointers(self, sid: str) -> None:
        """A text handed back as a pointer (E13) points into the session that holds it: stamped
        with that session's id, so it is delivered in full anywhere else (:meth:`_close_one`)."""
        for entry in self._inbox():
            if getattr(entry, "in_conversation", False) and getattr(entry, "conversation", None) is None:
                entry.conversation = sid

    async def _close_one(self, key: int) -> None:
        """Close one session; it leaves the registry only once its close completed, and the
        pointers into it become full texts again: those stamped with it, and any not stamped yet
        (a turn that handed one back, then failed before its session was kept, F2)."""
        entry = self._sessions.get(key)
        if entry is None:
            return
        _, runtime, _, sid = entry
        await runtime.close()
        self._sessions.pop(key, None)
        for text in self._inbox():
            if getattr(text, "in_conversation", False) and getattr(text, "conversation", None) in (sid, None):
                text.in_conversation, text.conversation = False, None

    async def close(self, keep: int | None = None) -> None:
        """Close every open session but ``keep`` (a fresh turn's start, the run's end): each one
        whatever an earlier one's close raised; the first error is raised at the end."""
        errors: list[BaseException] = []
        for key in [k for k in self._sessions if k != keep]:
            try:
                await self._close_one(key)
            except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 — raised after the rest
                errors.append(exc)
        if errors:
            raise next((e for e in errors if isinstance(e, asyncio.CancelledError)), errors[0])


def session_context(unit: Any, runtime: Any) -> Any:
    """The unit's context host (``agents.compaction.context_host``) for a session on ``runtime``
    (row CX, ruling R2): our compaction whole, but its fork is the runtime's own (``Runtime.fork``:
    the session's model over its conversation, :func:`agents.compaction.fork_instruction`, the
    sections as structured output), and its window ends where the runtime would compact on its own
    (``compacts_at``), so our forced trigger fires first."""
    from auto_research.agents import compaction
    from auto_research.models.types import ModelResponse

    host = compaction.context_host(unit)

    async def fork(messages: list, definitions: list, feedback: str | None, guide: str = "") -> Any:
        instruction = "\n\n".join(filter(None, [compaction.fork_instruction(guide), feedback]))
        return ModelResponse(stop="end_turn",
                             parsed=await runtime.fork(instruction, compaction.CompactionSections))

    def window(member: Any) -> int | None:
        limits = [w for w in (host.window(member), getattr(runtime, "compacts_at", None)) if w]
        return min(limits) if limits else None

    return dataclasses.replace(host, fork=fork, window=window)


#: The ledger kind of a call the door refused while the turn stopped for a compaction.
COMPACTING_EVENT = "compaction_refused"
#: How the door answers a call the runtime makes while its turn is stopped for our compaction.
COMPACTING = ("{name} was not run: the runtime is compacting your conversation. The record of it "
              "comes next; call {name} again from there if the work still needs it.")

#: The action of a resumed turn (``Unit._resume_kept``).
RESUME_ACTION = "resume"
#: The ledger kind (``<role>.resume.<kind>``) of a resume that found its session closed.
NO_SESSION_EVENT = "no_session"


__all__ = [
    "COMPACTING", "COMPACTING_EVENT", "NO_SESSION_EVENT", "OWN_RUNTIME", "RESUME_ACTION", "RUNTIMES", "Driver", "LoopDriver", "SessionDoor", "SessionDriver", "SessionSpec",
    "driver_for", "runtime_factory", "runtime_name", "session_context",
]

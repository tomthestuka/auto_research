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
import hashlib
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
    #: Whether a turn the run stopped in can be continued in the same turn id (step 5 R2d: the
    #: unit's ``_react`` hands it ``continuing=``). Our loop does; a session runtime's resume is row
    #: R2e (its session reopened, or a new one seeded from the ledger's rebuild).
    resumes: bool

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
    """The unit's driver, by its member's runtime. A unit holding the coding pipeline runs on
    ``auto_research``: the pipeline's own rule (its link cut edits the holder's message list;
    row K10 lifts it), checked at launch and at spawn too."""
    name = runtime_name(unit)
    if name == OWN_RUNTIME:
        return LoopDriver(unit)
    definition = getattr(unit, "definition", None)
    if getattr(definition, "author_toolkit", False):
        raise ValueError(
            f"{getattr(unit, 'agent_key', None) or unit.role}: a unit holding the coding pipeline "
            f"runs on {OWN_RUNTIME}, the runtime whose loop the pipeline's link cut edits; its member "
            f"names {name!r}")
    return SessionDriver(unit, runtime_factory(name))


class TurnNotResumable(RuntimeError):
    """A turn the run stopped in, on a runtime that cannot continue it yet (step 5 R2d; R2e builds
    the session runtimes' resume)."""


class LoopDriver:
    """``auto_research``: the unit's own loop, unchanged."""

    replays = True
    resumes = True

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
    checked: Callable[[str], Awaitable[None]] = field(default=lambda *_: _passed())
    #: Why the session starts (step 5 R2e): ``fresh`` (a fresh turn's), ``reseed`` (a recorded
    #: session that could not be reopened, started anew from the ledger's rebuild).
    reason: str = "fresh"
    #: ``on_session(data)``, awaited by the runtime once it knows a session's id (claude-agent-sdk:
    #: the id it chose, before its CLI starts; openai-codex: the thread's, right after it opened),
    #: for its start, a resume (``Runtime.resume``) and a compaction's reseed: ``data`` holds
    #: ``session_id`` and ``reason`` (``fresh``, ``reseed``, ``resume``, ``compaction``) and what a
    #: resume did (``booked``, ``injected``); the driver writes the ``session.open`` line.
    on_session: Callable[[dict], Awaitable[None]] = field(default=lambda *_: _passed())


async def _passed(*_: Any) -> None:
    """A spec field's default with no driver: nothing to wait for or record."""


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
            from auto_research.env import runtime_timeouts

            try:
                await asyncio.wait_for(driven.interrupt_sent(), runtime_timeouts().interrupt_s)
            except TimeoutError:
                pass
        # The result that answered the request's last call waits for the caps check it made due:
        # a spent window ends the turn, the runtime interrupted, before the runtime samples again.
        await driven.result_held()
        return used, outcome


class SessionDriver:
    """A unit on another runtime (module docstring). ``factory(unit)`` builds a session's runtime.

    Its sessions are on the ledger (step 5 R2e): ``session.open {turn, runtime, session_id, home,
    reason, tools_sha256}`` once the runtime knows a session's id (:data:`SESSION_OPEN`),
    ``session.closed`` when the driver closed it, ``session.reseed`` when a recorded session could
    not be reopened. Their homes are kept (``units.runtimes.session_home``), so a turn the run
    stopped in goes on in its own session in a new process (``continuing=``), and so does the kept
    turn a text resumes there."""

    replays = False
    #: A turn the run stopped in goes on in its recorded session (``Runtime.resume``), else in a
    #: session started anew from the ledger's rebuild (step 5 R2e).
    resumes = True

    def __init__(self, unit: Any, factory: Callable[[Any], Any]) -> None:
        self.unit = unit
        self.factory = factory
        #: Open sessions by their unit session dict (the kept turn's), so a resume continues one.
        #: A session stays listed until its ``close`` completed (a close cut short is retried).
        self._sessions: dict[int, tuple[dict, Any, SessionDoor, str]] = {}
        self._driven: Any = None
        self._serial = itertools.count(1)
        #: The session ids this process opened (a kept session it closed is not reopened here).
        self._opened: set[str] = set()
        #: The unit turn a session line names (the turn running when the runtime reports one).
        self._turn: str | None = None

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
        channel: Any = None, validator: Any = None, continuing: Any = None,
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
        # A session an earlier process recorded (step 5 R2e): the one a turn the run stopped in
        # ran in, or the one a kept turn rebuilt from the ledger was filed in.
        recorded: dict[str, Any] | None = None
        if continuing is not None:
            # A resume of the kept turn the run stopped in (R2h) went on in the kept turn's session.
            recorded = self._recorded(self._chain(turn_id) if turn_id else set())
        elif resumed and kept is None:
            recorded = self._recorded(self._chain((history_base or {}).get("through")))
            if recorded is None or recorded.get("session_id") in self._opened:
                # The kept session was closed (by the run's teardown, or a turn since): a resume
                # has nothing to continue. It ends here, recorded; the texts it was woken for stay
                # in the inbox for the seat's next turn, which delivers them in full.
                unit._kept_turn = None
                await unit._record(
                    f"{unit.role}.resume.{NO_SESSION_EVENT}", level=3,
                    summary=f"{unit.agent_key or unit.role} had no session left to resume; the texts "
                            "wait for its next turn",
                    data={"texts": len(unit.run_control.peek_inbox(unit.agent_key))
                          if getattr(unit, "run_control", None) is not None else 0},
                )
                return list(seed_messages), [], []
        reopen = continuing is not None or (resumed and kept is None)
        turn = TurnState()
        unit.turn_state = turn  # the current turn's record, read by a parent's stop (row S5, SS6 Q1)
        tool_set = loop_hooks.tool_set(tools, free=free_tools, terminal=terminal_tools,
                                       channel=channel, validator=validator, turn=turn)
        opened = await loop_hooks.open_turn(
            unit, seed_messages=seed_messages, share_messages=share_messages, images=images,
            action=action, turn_id=turn_id, history_base=history_base,
            task_receipt=task_receipt, session=session, continuing=continuing is not None,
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
        if continuing is not None:
            turn.versions.update(continuing.versions)  # its drafts are on ``tools`` already (R2d)
        key, keep = id(opened.session), False
        self._turn = opened.turn_id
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
                # A fresh turn opens on its seed's last message; a kept turn reopened here opens
                # on the first text its hooks hand over (``DrivenTurn``), the rebuilt kept
                # conversation all before it.
                conversation = [m for m in opened.messages
                                if not (isinstance(m, ModelMessage) and m.role == "system")]
                history = conversation if resumed else conversation[:-1]
                spec = SessionSpec(unit=unit, system=system, history=history, door=proxy,
                                   on_stop=self._on_stop, checked=self._checked,
                                   on_session=lambda data, runtime=runtime: self._session_line(runtime, data))

                async def prepare() -> None:
                    if action == "job":
                        # An answer to a job keeps the kept turn's session open (row RC2: a failed
                        # answer leaves the kept turn as it was); every other one ends here.
                        kept_session = (getattr(unit, "_kept_turn", None) or {}).get("session")
                        for other in [k for k in self._sessions if k not in (key, id(kept_session))]:
                            await self._close_one(other)
                    else:
                        await self.close(keep=key)
                    if not reopen:
                        await runtime.start(spec)
                        return
                    driven = held[0]
                    if await self._compacted(driven):
                        # Due on the rebuilt context (a death mid-batch skipped the check): the
                        # record replaces the conversation, so a session starts anew on it.
                        rest = [m for m in driven.ctx.messages
                                if not (isinstance(m, ModelMessage) and m.role == "system")]
                        driven.opening = rest[-1]
                        await self._reseed(runtime, dataclasses.replace(spec, history=rest[:-1]), recorded,
                                           "a compaction was due on the context rebuilt at the restart")
                        return
                    await self._reopen(runtime, spec, recorded, unfinished=continuing is not None,
                                       tail=_tail(opened.messages) if continuing is not None else None,
                                       stale=None if continuing is not None else self._stale(
                                           self._chain((history_base or {}).get("through")), opened.turn_id))

                opening = None if resumed else opened.messages[-1]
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
                context=session_context(unit, runtime), gate=getattr(unit, "stop_gate", None),
            )
            if continuing is not None:
                # The turn's counters as its record left them, so a crash grants no budget.
                from auto_research.harness.loop import replay_counters

                replay_counters(continuing.steps, free=tool_set.snapshot().free_names(),
                                grace_rounds=react_grace_rounds() if terminal_tools else 0,
                                ).apply(driven.ctx, driven.budget)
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
            keep = kept is not None or result.terminal_call is not None or (resumed and reopen)
            if keep:
                self._stamp_pointers(sid)
        finally:
            if not keep:
                await self._close_one(key)
        if action == "job" and kept is None and keep:
            # A filed answer to a job is the kept turn now (row RC2): the session the earlier kept turn
            # held ends, as a fresh turn's start ends it. A close that fails is recorded; the answer stands.
            try:
                await self.close(keep=key)
            except Exception as exc:  # noqa: BLE001 — the filed answer is the turn's outcome
                await unit._record(f"{unit.role}.session.close_error", level=2,
                                   summary=f"{unit.agent_key or unit.role}: an earlier session did not close: {exc!r}",
                                   data={"error": repr(exc)})
        return result.messages, result.figures, result.documents

    # -- sessions on the ledger (step 5 R2e) --

    def _rows(self) -> list[dict[str, Any]]:
        """The run's ledger rows of this unit's instance (none without a ledger file)."""
        reader = getattr(self.unit, "_ledger_rows", None)
        if reader is None:
            return []
        try:
            rows = reader()
        except Exception:  # noqa: BLE001 — no ledger to read: nothing was recorded
            return []
        actor = self.unit.agent_key or self.unit.role
        return [r for r in rows if r.get("actor") == actor]

    def _recorded(self, turns: set[str]) -> dict[str, Any] | None:
        """The last session the ledger records for one of ``turns`` on this runtime (its
        ``session.open`` data, with what earlier resumes of it booked), or ``None``."""
        found: dict[str, Any] | None = None
        rows = self._rows()
        for row in rows:
            data = row.get("data") or {}
            if row.get("event") == SESSION_OPEN and data.get("turn") in turns and data.get("session_id"):
                found = dict(data)
        if found is None:
            return None
        # What the session booked by its last line (a resume's, or its close's): a resume books past it.
        for row in rows:
            data = row.get("data") or {}
            if row.get("event") in (SESSION_OPEN, SESSION_CLOSED) and data.get("session_id") == found["session_id"] \
                    and data.get("booked_through") is not None:
                found["booked_through"] = data["booked_through"]
        found["answers"] = {
            str(data["tool_call_id"]): str(data.get("text") or "")
            for data in (row.get("data") or {} for row in rows
                         if str(row.get("event") or "").endswith(".tool_result"))
            if data.get("interrupted") and data.get("tool_call_id")}
        return found

    def _chain(self, through: str | None) -> set[str]:
        """The turns of a kept turn's line (``through``, the turn a resume continues, then each
        resume back to the fresh turn that filed it), as the unit's turn lines record them."""
        turns: dict[str, Any] = getattr(self.unit, "turns", None) or {}
        chain: set[str] = set()
        while through and through not in chain:
            chain.add(through)
            record = turns.get(through)
            if record is None or record.action != RESUME_ACTION:
                break
            through = ((record.start or {}).get("base") or {}).get("through")
        return chain

    async def _reopen(self, runtime: Any, spec: SessionSpec, recorded: dict[str, Any] | None, *,
                      unfinished: bool, tail: dict[str, Any] | None = None, stale: str | None = None) -> None:
        """Reopen ``recorded`` (``Runtime.resume``: the session made to hold the conversation the
        ledger holds, no history; ``tail``: a turn the run stopped in, the ledger's last request and
        its answers), else start a session anew on the ledger's rebuild (``spec.history``), the
        cause recorded as ``session.reseed`` (never a silent fresh start). ``stale``: why the
        recorded session holds more than the ledger's kept turn."""
        from auto_research.harness.runtime import SessionNotResumable

        resume = getattr(runtime, "resume", None)
        if recorded is None:
            reason = "no session of the turn is on the ledger"
        elif recorded.get("runtime") != getattr(runtime, "name", None):
            reason = f"the session was {recorded.get('runtime')}'s; the member now names {runtime.name}"
        elif resume is None:
            reason = f"{getattr(runtime, 'name', 'the runtime')} cannot reopen a session"
        elif stale is not None:
            reason = stale
        elif unfinished and tail is None:
            reason = "the ledger's last request holds no call to cut the session at"
        elif recorded.get("tools_sha256") not in (None, self._tools_sha(runtime)):
            reason = "the tools its model is offered changed since the session was recorded"
        else:
            try:
                await resume(dataclasses.replace(spec, history=()),
                             {**recorded, "unfinished": unfinished, "tail": tail})
                return
            except SessionNotResumable as exc:
                reason = str(exc)
        await self._reseed(runtime, spec, recorded, reason)

    async def _reseed(self, runtime: Any, spec: SessionSpec, recorded: dict[str, Any] | None,
                      reason: str) -> None:
        """A session started anew on ``spec.history`` (the ledger's rebuild), recorded
        ``session.reseed {turn, reason, session_id}`` first."""
        await self.unit._record(
            SESSION_RESEED, level=2,
            summary=f"{self.unit.agent_key or self.unit.role}: its session starts anew from the ledger "
                    f"({reason})",
            data={"turn": self._turn, "reason": reason,
                  "session_id": (recorded or {}).get("session_id")})
        await runtime.start(dataclasses.replace(spec, reason="reseed"))

    async def _compacted(self, driven: Any) -> bool:
        """Our compaction's trigger on the conversation a reopened turn goes on from, before its
        first request (a death mid-batch skipped the check our loop makes at an iteration's top):
        when due, the conversation is compacted in place, the fork our own adapter's over it (no
        session is up yet). ``True`` when it compacted."""
        from auto_research.agents import compaction
        from auto_research.harness.context import compact_turn

        definitions, due = driven._due()
        if due[0] is None:
            return False
        await compact_turn(compaction.context_host(self.unit), driven.action, driven.ctx.turn_id,
                           driven.ctx.messages, driven.ctx.session, definitions=definitions, due=due)
        return True

    def _stale(self, chain: set[str], current: str) -> str | None:
        """Why a kept turn's recorded session cannot be reopened as it is: a resume of the kept turn
        (other than ``current``) started and never ended, so the session holds a turn the ledger's
        kept conversation does not."""
        for turn, record in (getattr(self.unit, "turns", None) or {}).items():
            through = ((record.start or {}).get("base") or {}).get("through")
            if turn != current and record.action == RESUME_ACTION and record.end is None and through in chain:
                return (f"a resume of the kept turn ({turn}) ended with its process; the session holds a "
                        "turn the ledger's kept conversation does not")
        return None

    def _tools_sha(self, runtime: Any) -> str:
        """A hash of the door's tools as the runtime's model is offered them (a resume whose hash
        differs from its session's would miss the provider's cache and meet other tools)."""
        return hashlib.sha256(json.dumps(self._driven_tools(runtime), sort_keys=True, default=str)
                              .encode("utf-8")).hexdigest()

    async def _session_line(self, runtime: Any, data: Mapping[str, Any]) -> None:
        """``session.open`` for a session ``runtime`` reports (``SessionSpec.on_session``): the turn,
        the runtime, its id and home, why it opened, a hash of the tools its model is offered (a
        resume whose hash differs misses the provider's cache), and what a resume did."""
        session_id = str(data.get("session_id") or "")
        self._opened.add(session_id)
        line = {"turn": self._turn, "runtime": getattr(runtime, "name", None), "session_id": session_id,
                "home": str(getattr(runtime, "home", None) or "") or None, **dict(data),
                "tools_sha256": self._tools_sha(runtime)}
        credential = getattr(runtime, "credential", None)
        if credential is not None:  # what the process signs in with, by name only (row AUTH)
            line.update(credential=credential.label, billed=credential.billed)
        await self.unit._record(
            SESSION_OPEN, level=4,
            summary=f"{self.unit.agent_key or self.unit.role} opened session {session_id} ({line['reason']})",
            data=line)

    def _driven_tools(self, runtime: Any) -> list[Any]:
        """The door's tools as the runtime's model is offered them (its MCP list)."""
        for _, held, proxy, _ in self._sessions.values():
            if held is runtime:
                return list(proxy.list_tools())
        return []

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
        (a turn that handed one back, then failed before its session was kept, F2). A session the
        runtime reported is recorded closed (``session.closed``), with its home's size."""
        entry = self._sessions.get(key)
        if entry is None:
            return
        _, runtime, _, sid = entry
        await runtime.close()
        self._sessions.pop(key, None)
        for text in self._inbox():
            if getattr(text, "in_conversation", False) and getattr(text, "conversation", None) in (sid, None):
                text.in_conversation, text.conversation = False, None
        session_id = getattr(runtime, "session_id", None)
        if session_id:
            home = getattr(runtime, "home", None)
            try:
                size = await asyncio.to_thread(_size, home) if home is not None else None
                await self.unit._record(
                    SESSION_CLOSED, level=4,
                    summary=f"{self.unit.agent_key or self.unit.role} closed session {session_id}",
                    data={"session_id": session_id, "home": str(home) if home else None, "home_bytes": size,
                          "booked_through": getattr(runtime, "booked_through", None)})
            except Exception:  # noqa: BLE001 — a record that fails never fails the close
                pass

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


def _tail(messages: Sequence[Any]) -> dict[str, Any] | None:
    """The end of a turn the run stopped in, as the ledger's rebuild holds it (``Unit._from_record``
    closed its batch): its last request's calls in order, their answers, and the texts shown after
    them before the restart text (the opening); ``None`` when that request holds no call."""
    from auto_research.models.types import ModelMessage, ModelResponse, ToolResultMessage

    last = next((i for i in range(len(messages) - 1, -1, -1)
                 if isinstance(messages[i], ModelResponse) and messages[i].tool_calls), None)
    if last is None or last + 1 >= len(messages) or not isinstance(messages[last + 1], ToolResultMessage) \
            or any(isinstance(m, ModelResponse) for m in messages[last + 1:]):
        return None
    return {"calls": [c.id for c in messages[last].tool_calls],
            "results": {p.tool_call_id: {"text": p.content, "is_error": p.is_error}
                        for p in messages[last + 1].results},
            "texts": [m.content for m in messages[last + 2:-1]
                      if isinstance(m, ModelMessage) and m.role == "user"]}


def _size(folder: Any) -> int:
    """The bytes the files under ``folder`` hold (0 for a missing folder)."""
    import os

    total = 0
    for root, _, names in os.walk(folder):
        for name in names:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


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

#: A unit's runtime sessions on the ledger (step 5 R2e; actor: the instance), written by
#: :class:`SessionDriver`: ``session.open {turn, runtime, session_id, home, reason, tools_sha256}``
#: once the runtime knows a session's id (``reason``: ``fresh``, ``resume``, ``reseed``,
#: ``compaction``, ``failover``; a resume adds what it booked and injected; ``credential``
#: ``login|primary|fallback1`` and ``billed`` ``subscription|api`` for a runtime that names them, row
#: AUTH), ``session.closed {session_id, home, home_bytes}`` once the driver closed it,
#: ``session.reseed {turn, reason, session_id}`` when a recorded session could not be reopened and
#: one starts anew from the ledger's rebuild.
SESSION_OPEN = "session.open"
SESSION_CLOSED = "session.closed"
SESSION_RESEED = "session.reseed"


__all__ = [
    "COMPACTING", "COMPACTING_EVENT", "NO_SESSION_EVENT", "OWN_RUNTIME", "RESUME_ACTION", "RUNTIMES",
    "SESSION_CLOSED", "SESSION_OPEN", "SESSION_RESEED", "Driver", "LoopDriver", "SessionDoor", "SessionDriver", "SessionSpec",
    "TurnNotResumable",
    "driver_for", "runtime_factory", "runtime_name", "session_context",
]

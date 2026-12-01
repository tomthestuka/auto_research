"""A scripted agent runtime (``harness.runtime.Runtime``) for tests of the driver and the oracle's
door leg (Phase 3 step 3, rows DR4 and OR).

:class:`ScriptedRuntime` runs its own loop as an agent SDK does, keeping its own conversation: each
model request is answered by ``respond(conversation, definitions)`` (by default the unit's own model
handle, so a seat's scripted provider network answers it from the same script items our loop would
read); each call it issues goes to the session's door (``SessionSpec.door``, the real door), a name
the door does not serve being one of the runtime's own tools (answered in place; with
``native_tools`` given, a name in neither is answered as an SDK answers a tool it does not have: an
error in its own words, :data:`NO_SUCH_NATIVE`, logged as its own); a door result's figures and
documents reach the next request on its tool result, as an SDK hands a tool's media to its model; its
own tool's result waits for the driver (``SessionSpec.checked``), as a post-tool hook does; a
request with no call ends its SDK turn (``Stopped``), unless the runtime has a stop hook and the
driver's stop policy blocks it. Steers join the conversation before the next request (``TextSampled``); ``hold_steers``
keeps them out of the next request (the E13 race: taken, never read). ``interrupt`` stops the turn
between steps. A request's failure is ``Failed``: the provider's error with the vendor named, any
other a failure of the runtime. ``fork`` asks the same model over the conversation plus the
instruction (tools declared, refused, the schema as structured output; row CX), ``reseed`` restarts
the conversation on the prompt and the history given.

Between steps the runtime waits until the driver has read its events, as a runtime waits on the
network: the driver's reactions (an interrupt after an accepted ``turn_end``) land where they would.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Awaitable, Callable, Collection, Sequence
from typing import Any

from auto_research.harness.runtime import Failed, Request, Stopped, TextSampled, ToolResult
from auto_research.models.types import ModelMessage, ToolResultMessage, ToolResultPart

Respond = Callable[[list, list[dict]], Awaitable[Any]]

#: How the scripted runtime answers a call of a name it neither has nor finds on the door (an SDK's
#: own words, never the door's; ``native_tools`` given).
NO_SUCH_NATIVE = "Error: No such tool available: {name}"


class ScriptedRuntime:
    """One session (module docstring). ``unit``: the unit it runs for; ``respond``: the model."""

    name = "scripted"

    def __init__(self, unit: Any, *, respond: Respond | None = None, stop_hook: bool = False,
                 keeps_unsampled: bool = True, hold_steers: bool = False, eager: bool = False,
                 native: Callable[[str, dict], str] | None = None,
                 native_tools: Collection[str] | None = None) -> None:
        self.unit = unit
        self.respond = respond or self._model
        self.stop_hook = stop_hook
        self.keeps_unsampled = keeps_unsampled
        self.hold_steers = hold_steers
        #: Start each step at once, without waiting for the driver to read the events (a runtime
        #: that sends its next request as soon as a result is back).
        self.eager = eager
        self._call: asyncio.Future | None = None
        self.native = native or (lambda name, args: f"{name}: done")
        #: The runtime's own tools; ``None``: every name the door does not serve is one.
        self.native_tools = None if native_tools is None else frozenset(native_tools)
        self.spec: Any = None
        self.conversation: list = []
        self.sent: list[str] = []
        self.steers: list[str] = []
        self.interrupts = 0
        self.forks: list[str] = []
        #: Compactions the runtime made on its own (a test raises it, as Codex's notifications do).
        self.own_compactions = 0
        self.reseeds: list[list] = []
        self.requests = 0
        self.closed = False
        self._events: asyncio.Queue = asyncio.Queue()
        self._turn: asyncio.Task | None = None
        self._stop = False
        self._pending: list[tuple[str, str]] = []
        self._tokens = itertools.count(1)

    async def _model(self, conversation: list, definitions: list[dict]) -> Any:
        return await self.unit.model.call(conversation, tools=definitions, tool_choice="auto",
                                          cache_prefix=True)

    # -- the contract --

    async def start(self, spec: Any) -> None:
        self.spec = spec
        system = [ModelMessage(role="system", content=spec.system)] if spec.system else []
        self.conversation = [*system, *spec.history]

    async def send(self, message: ModelMessage) -> None:
        self.sent.append(message.content)
        self.conversation.append(message)
        self._stop = False
        self._turn = asyncio.ensure_future(self._run())

    async def steer(self, text: str, *, figures=()) -> str | None:
        if self._turn is None or self._turn.done() or self._stop:
            return None
        token = f"steer{next(self._tokens)}"
        self.steers.append(text)
        self._pending.append((token, text))
        return token

    async def interrupt(self) -> None:
        """Stop the turn at its next step, cancelling a model request in flight; its ``Stopped``
        follows on the stream. With no turn running it does nothing."""
        if self._turn is None or self._turn.done():
            return
        self.interrupts += 1
        self._stop = True
        if self._call is not None and not self._call.done():
            self._call.cancel()

    async def next_event(self) -> Any:
        return await self._events.get()

    async def fork(self, instruction: str, schema: type) -> dict:
        """The session's model over its conversation plus ``instruction``, its tools declared and
        refused, ``schema`` as structured output (a script item answers it); the conversation
        unchanged. Each fork's instruction is kept (``forks``)."""
        self.forks.append(instruction)
        response = await self.unit.model.call(
            [*self.conversation, ModelMessage(role="user", content=instruction)], schema=schema,
            tools=self.spec.door.list_tools(), tool_choice="none", cache_prefix=True)
        return response.parsed

    async def reseed(self, history: list) -> None:
        """A fresh conversation: the session's prompt, then ``history``; each reseed's history kept
        (``reseeds``)."""
        self.reseeds.append(list(history))
        if self._turn is not None and not self._turn.done():  # a turn that did not stop ends here
            self._turn.cancel()
            await asyncio.gather(self._turn, return_exceptions=True)
        while not self._events.empty():
            self._events.get_nowait()
        system = [ModelMessage(role="system", content=self.spec.system)] if self.spec.system else []
        self.conversation = [*system, *history]

    async def close(self) -> None:
        self.closed = True
        if self._turn is not None and not self._turn.done():
            self._turn.cancel()

    # -- the runtime's own loop --

    async def _settled(self) -> None:
        """Wait until the driver has read every event, then a little longer (its reactions)."""
        if self.eager:
            await asyncio.sleep(0)
            return
        while not self._events.empty():
            await asyncio.sleep(0)
        for _ in range(20):
            await asyncio.sleep(0)

    def _emit(self, event: Any) -> None:
        self._events.put_nowait(event)

    async def _run(self) -> None:
        try:
            await self._loop()
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001 — the runtime's own failure, told to the driver
            cause = exc if isinstance(exc, Exception) else RuntimeError(repr(exc))
            if cause is not exc:
                cause.__cause__ = exc
            self._emit(Failed(cause))

    async def _loop(self) -> None:
        while True:
            await self._settled()
            if self._stop:
                self._emit(Stopped(interrupted=True))
                return
            if self._pending and not self.hold_steers:
                for token, text in self._pending:
                    self.conversation.append(ModelMessage(role="user", content=text))
                    self._emit(TextSampled(token))
                self._pending = []
            definitions = self.spec.door.list_tools()
            self._call = asyncio.ensure_future(self.respond(list(self.conversation), definitions))
            try:
                response = await self._call
            except asyncio.CancelledError:
                task = asyncio.current_task()
                if self._stop and not (task is not None and task.cancelling()):
                    self._emit(Stopped(interrupted=True))  # the interrupt cancelled the request
                    return
                raise
            except Exception as exc:  # noqa: BLE001 — the provider's error, named by vendor
                provider = getattr(getattr(getattr(self.unit, "model", None), "config", None),
                                   "provider", "") or "scripted"
                self._emit(Failed(exc, provider=provider))
                return
            self.requests += 1
            self.conversation.append(response)
            self._emit(Request(response))
            await self._settled()
            if not response.tool_calls:
                if self.stop_hook and self.spec.on_stop is not None:
                    reason = await self.spec.on_stop(response.stop, response.content or "")
                    if reason is not None:
                        self.conversation.append(ModelMessage(role="user", content=reason))
                        continue
                self._emit(Stopped(stop=response.stop, content=response.content or ""))
                return
            served = {d["name"] for d in definitions}
            parts = []
            for call in response.tool_calls:
                # The whole batch reaches the door, an interrupt notwithstanding: what the guard
                # answers after an accepted turn_end is what the oracle reads.
                media: dict[str, list] = {}
                if call.name in served:  # the door hands its result to the driver itself
                    _, outcome = await self.spec.door.call(call.name, dict(call.arguments), call.id)
                    text, error = outcome.text, outcome.is_error
                    media = {"figures": list(outcome.figures), "documents": list(outcome.documents)}
                else:
                    if self.native_tools is not None and call.name not in self.native_tools:
                        text, error = NO_SUCH_NATIVE.format(name=call.name), True
                    else:
                        text, error = self.native(call.name, dict(call.arguments)), False
                    self._emit(ToolResult(call.id, call.name, text, error))
                    # Its own tool's result waits, as a post-tool hook waits, until the driver read
                    # it and ran the check it made due (``SessionSpec.checked``).
                    checked = getattr(self.spec, "checked", None)
                    if checked is not None:
                        await checked(call.id)
                parts.append(ToolResultPart(tool_call_id=call.id, name=call.name, content=text,
                                            is_error=error, **media))
                await self._settled()
            self.conversation.append(ToolResultMessage(results=parts))


def scripted(runtime: type[ScriptedRuntime] | None = None, **options: Any) -> Callable[[Any], ScriptedRuntime]:
    """A ``SessionDriver`` factory of :class:`ScriptedRuntime` (or ``runtime``) sessions with
    ``options`` (the factory's ``options`` dict, read at each build, so a test may change it between
    turns); each built session is kept on the factory's ``sessions`` list."""
    sessions: list[ScriptedRuntime] = []
    kind = runtime or ScriptedRuntime

    def factory(unit: Any) -> ScriptedRuntime:
        built = kind(unit, **factory.options)  # type: ignore[attr-defined]
        sessions.append(built)
        return built

    factory.sessions = sessions  # type: ignore[attr-defined]
    factory.options = dict(options)  # type: ignore[attr-defined]
    return factory


__all__ = ["NO_SUCH_NATIVE", "ScriptedRuntime", "scripted"]

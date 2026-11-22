"""A unit turn driven over another agent runtime's events (Phase 3 step 3, DR1).

The runtime (``harness.runtime.Runtime``) runs its own loop and model calls; the door (the unit's
tool server, outside this package) runs the unit's tools. :class:`DrivenTurn` keeps everything else
of the turn as our own loop keeps it, through the same base (``harness.loop.TurnRun``): the same
hooks at the matching moments, the same budget and grace window, the same end records and fault
routing. What it does at each event:

- ``Request`` (one model request): first the caps check our loop makes before a model call (the
  previous request's results are in by then: grace opened by a steered notice, a spent window ends
  the turn); then the shadow transcript grows by the turn, ``model_turn`` and the ``after_model``
  hooks run, the runtime's own tool calls are logged (``runtime_tool_call``), and the request spends
  budget when any of its calls is not free (the runtime's own tools never are). The grace countdown
  the door adds to this request's results (:meth:`DrivenTurn.result_suffix`) is the loop's for the
  same request;
- the door's acceptance of the terminal call (:meth:`DrivenTurn.accepted_now`, called by the guard
  as it accepts) fixes the acceptance's request and interrupts the runtime at once (ruling C6,
  2026-11-22: as in our loop, nothing is sampled after an accepted ``turn_end``). A request the
  runtime still makes after it is recorded as ``after_accept`` and nothing else: no budget, no
  ``model_turn``, no place in the shadow transcript; its calls meet the door's refusal;
- ``ToolResult`` (the runtime's own tools only; the door's results arrive through
  :meth:`DrivenTurn.door_result`): logged (``runtime_tool_result``), into the shadow transcript;
- ``TextSampled``: the steer is read by the next request (E13 bookkeeping);
- ``Stopped``: with the terminal call accepted, the turn files; otherwise the stop policy
  (:meth:`DrivenTurn.stop_decision`: ``continuation_for``, then the hooks' ``on_stop``), inside the
  runtime's turn when it has a stop hook, else by a new SDK turn carrying the nudge;
- ``Failed``: the provider's error is the unit's ``ModelCallFailed``, the runtime's own its
  ``HarnessFault``.

Texts reach the runtime as steers, drained from the hooks at every event and never after the
acceptance; a steer is recorded shown once the runtime took it (``delivered``); one no SDK turn takes
stays queued, recorded nowhere. At the
end, a shown text no request read before the acceptance is handed back to its hook (E13): with
``in_conversation`` set when the turn filed and the text is in the runtime's history (a request read
it, or the runtime keeps unread steers), so the next turn points to it, never repeats it; every
shown text handed back is marked ``shown``, so its source notes it once.

The unit's side reaches the turn through callables, so this module stays guard-free: ``accepted()``
is the guard's accepted terminal call, ``close(reason) -> bool`` closes the guard's turn when its
end is decided (the door refuses every call from then on; ``False`` when an acceptance came first),
:meth:`DrivenTurn.poke` wakes the turn, :meth:`DrivenTurn.fault` hands it a fault of the door.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from auto_research.harness.loop import (
    SILENT_TURN_CAP,
    SILENT_TURN_EVENT,
    Hook,
    Injection,
    LoopResult,
    ModelCallFailed,
    Notices,
    ReactBudgetExhausted,
    TurnRun,
    _note_ledger_error,
    continuation_for,
)
from auto_research.harness.runtime import (
    RUNTIME_TOOL_CALL_EVENT,
    RUNTIME_TOOL_RESULT_EVENT,
    Failed,
    Request,
    Runtime,
    Stopped,
    TextSampled,
    ToolResult,
)
from auto_research.harness.tools import ToolOutcome, ToolSet
from auto_research.models.types import ModelMessage, ModelResponse, ToolResultMessage, ToolResultPart

#: How long a driven turn waits for the runtime to stop after its own interrupt, on a path that is
#: already ending (a failure, a cancel), before it leaves the runtime to its session's close.
INTERRUPT_TIMEOUT_S = 30.0

#: The ledger kind of a request the runtime made after the turn's terminal call was accepted.
AFTER_ACCEPT_EVENT = "after_accept"
#: The shadow transcript's answer to a call of a counted request that never returned (the turn ended).
NOT_RETURNED = "{name} was not run: the turn ended."


class RuntimeStreamEnded(RuntimeError):
    """The runtime's event stream ended inside a turn: a fault of the runtime (``HarnessFault``)."""


class _AcceptedFirst(Exception):
    """The window was spent, but the guard had accepted the terminal call first: the turn files."""


class DrivenTurn(TurnRun):
    """One unit turn on a runtime (see the module docstring). ``messages`` is the turn's seed, the
    shadow transcript it extends; ``opening`` the user message that starts it (the seed's last
    user message for a fresh turn; ``None`` for a resumed turn, which opens on the first text its
    hooks hand over); ``tools`` the door's tool set, read for its names and flags."""

    def __init__(self, *, runtime: Runtime, opening: ModelMessage | None, messages: list,
                 tools: ToolSet, host: Any, action: str, turn_id: str, cap: int,
                 absolute_cap: int | None = None, grace_rounds: int = 0,
                 hooks: Sequence[Hook] = (), session: dict[str, Any] | None = None,
                 notices: Notices = Notices(),
                 accepted: Callable[[], tuple[str, dict] | None],
                 close: Callable[[str], bool],
                 prepare: Callable[[], Awaitable[None]] | None = None) -> None:
        super().__init__(messages=messages, tools=tools, host=host, action=action,
                         turn_id=turn_id, cap=cap, absolute_cap=absolute_cap,
                         grace_rounds=grace_rounds, hooks=list(hooks),
                         session=session if session is not None else {}, notices=notices,
                         held=lambda messages: False)
        self.runtime = runtime
        #: Run first, inside the turn's fault routing (the driver brings its session up there:
        #: a session that fails to start is the unit's recorded ``HarnessFault``).
        self.prepare = prepare
        self.opening = opening
        self.accepted = accepted
        self._close = close
        self._wake = asyncio.Event()
        self._pending: asyncio.Future | None = None
        self._door_fault: tuple[BaseException, str, str] | None = None
        #: An SDK turn is running (sent, not yet stopped); our interrupt of it was issued.
        self._in_flight = False
        self._interrupted = False
        #: The turn's end is decided: no more steers.
        self._closed = False
        #: The runtime's request count when this turn opened (its counter is per session).
        self._base = int(getattr(runtime, "requests", 0) or 0)
        #: Requests read this turn (counted and after the acceptance alike).
        self._requests = 0
        self._silent = 0
        self._last_response: ModelResponse | None = None
        #: The caps check our loop makes before its next model call, owed since the last request.
        self._caps_due = False
        #: The request that held the accepted terminal call, fixed once (when first seen).
        self._accept_request: int | None = None
        #: The countdown the door adds to the current request's results.
        self._suffix = ""
        #: Steers shown: token → [the item, the request that read it or None].
        self._steered: dict[str, list[Any]] = {}
        #: The shadow transcript's tail: the counted request's calls and the results that came
        #: back, then the texts shown since; placed when the next request arrives or the turn ends.
        self._calls: list[Any] = []
        self._results: dict[str, ToolResultPart] = {}
        self._users: list[ModelMessage] = []
        #: Calls of requests made after the acceptance: no place in the shadow transcript.
        self._dropped: set[str] = set()

    # -- what the unit's side calls --

    def poke(self) -> None:
        """Wake the turn to look again (a text arrived)."""
        self._wake.set()

    def accepted_now(self) -> None:
        """The guard has just accepted the turn's terminal call (``TurnState.accept``): the request
        that held it is the runtime's latest (its next can start only once this result is back), so
        it is fixed now, once; the turn wakes to interrupt the runtime at once (ruling C6)."""
        if self._accept_request is None:
            emitted = getattr(self.runtime, "requests", None)
            self._accept_request = (int(emitted) - self._base) if emitted is not None else self._requests
        self._wake.set()

    def door_result(self, call_id: str, name: str, outcome: ToolOutcome) -> None:
        """A door call's result (the door writes its lines), under the call id the door used: it
        answers the counted request's call of that id in the shadow transcript, so parallel calls
        of one tool keep their own results whatever order they return in. An id the door minted
        (the runtime named none) answers the first open call of that name. A call of a request made
        after the acceptance has no place there."""
        open_calls = [call for call in self._calls if call.id not in self._results]
        call = next((c for c in open_calls if c.id == call_id), None) or next(
            (c for c in open_calls if c.name == name and call_id not in self._known_ids()), None)
        if call is None:
            return
        self._results[call.id] = ToolResultPart(
            tool_call_id=call.id, name=name, content=outcome.text, is_error=outcome.is_error,
            figures=list(outcome.figures), documents=list(outcome.documents))
        self._attachments(outcome.figures, outcome.documents)

    def _known_ids(self) -> set[str]:
        """Every call id a request of this turn issued (the counted ones and the dropped ones)."""
        return {call.id for call in self._calls} | self._dropped

    def fault(self, cause: BaseException, tool: str = "", call_id: str = "") -> None:
        """A fault the door caught on its transport (ruling C8): the turn ends as the unit's
        ``HarnessFault`` (another unit's ``ModelCallFailed`` or ``ReactBudgetExhausted`` passes as
        itself); the model never reads it."""
        if self._door_fault is None:
            self._door_fault = (cause, tool, call_id)
        self.poke()

    def result_suffix(self) -> str:
        """The grace countdown the door adds to each of the current request's results (our loop's
        for the same request), else ``""``."""
        return self._suffix

    async def stop_decision(self, stop: str, content: str = "") -> str | None:
        """The stop policy (our loop's, F5b and §2b): the text that continues a turn that stopped
        calling tools, or ``None`` to let it end. A runtime with a stop hook asks it there; the
        driven turn asks it at ``Stopped`` otherwise. Recorded as the loop records it
        (``silent_turn``, ``nudge``)."""
        ctx, label = self.ctx, self.host.label
        if self.accepted() is not None or self._closed:
            return None
        response = ModelResponse(stop=stop, content=content)  # type: ignore[arg-type]
        nudge = continuation_for(response, self.terminal)
        blocked = False
        for hook in self.hooks:
            block = await hook.on_stop(ctx, response)
            if block is not None:
                blocked = True
                nudge = nudge if nudge is not None else block
                break
        await self._record(
            SILENT_TURN_EVENT, 4,
            f"{label} returned no tool calls (stop={stop}); "
            + ("continuing" if nudge else "ending the loop"),
            {"stop": stop,
             "output_tokens": self._last_response.usage.output_tokens if self._last_response else 0,
             "content_chars": len(content or ""),
             "iteration": ctx.iteration, "continued": bool(nudge)},
        )
        # A blocked end is bounded by the absolute ceiling, never by the silent-turn cap.
        if nudge is None or (self._silent >= SILENT_TURN_CAP and not blocked):
            return None
        self._silent += 1
        self._users.append(ModelMessage(role="user", content=nudge))
        await self._record(
            "nudge", 4, f"{label} was told to continue: {nudge[:60]}",
            {"message": nudge, **self.host.part("user")},
        )
        return nudge

    # -- the turn --

    def _decided(self, reason: str) -> None:
        self._closed = True
        self._close(reason)

    async def _exhausted(self, summary: str, data: Mapping[str, Any], message: str) -> None:
        # The decided end and an acceptance exclude each other (C4, F6): the guard's close tells
        # whether an acceptance came first, whatever the records before this awaited.
        if not self._close(GRACE_REASON):
            raise _AcceptedFirst
        await super()._exhausted(summary, data, message)

    async def run(self) -> LoopResult:
        try:
            return await super().run()
        except BaseException as exc:
            # The turn's end is decided whatever ended it (a cancel too): the door refuses every
            # call from now on, and the runtime is stopped. The shadow transcript is completed.
            self._flush()
            if not self._closed:
                self._decided("stopped" if isinstance(exc, asyncio.CancelledError) else "failed")
            try:
                await asyncio.wait_for(asyncio.shield(self._settle()), INTERRUPT_TIMEOUT_S)
            except asyncio.CancelledError:
                raise
            except Exception as late:  # noqa: BLE001 — the turn's own failure is the one raised
                _note_ledger_error(exc, late)
            raise
        finally:
            if self._pending is not None:
                self._pending.cancel()

    async def _settle(self) -> None:
        """Stop the runtime's turn in flight on an ending path: interrupt, then read on to its
        ``Stopped`` so the session's next turn starts on its own events."""
        if not self._in_flight:
            return
        await self._interrupt()
        while self._in_flight:
            if isinstance(await self._read(), Stopped):
                self._in_flight = False

    async def _read(self) -> Any:
        if self._pending is None:
            self._pending = asyncio.ensure_future(self.runtime.next_event())
        pending, self._pending = self._pending, None
        try:
            return await pending
        except StopAsyncIteration as exc:
            raise RuntimeStreamEnded("the runtime's event stream ended inside a turn") from exc

    async def _next(self) -> Any:
        """The runtime's next event, or ``None`` when the turn was woken first."""
        if self._pending is None:
            self._pending = asyncio.ensure_future(self.runtime.next_event())
        woken = asyncio.ensure_future(self._wake.wait())
        try:
            await asyncio.wait({self._pending, woken}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            woken.cancel()
        self._wake.clear()
        if not self._pending.done():
            return None
        return await self._read()

    async def _open(self) -> None:
        """Start the SDK turn: with ``opening``, on it; a resumed turn (``opening=None``) opens on
        the first text its hooks hand over, sent, then recorded shown (``delivered``)."""
        if self.opening is not None:
            await self.runtime.send(self.opening)
            self._in_flight = True
            return
        ctx, label = self.ctx, self.host.label
        await self._drain(boundary=True)
        if not ctx._queue:
            raise RuntimeError("a resumed driven turn has no text to open on")
        item = ctx._queue[0]
        await self.runtime.send(ModelMessage(role="user", content=item.text))
        ctx._queue.pop(0)  # only once sent: a send that raises hands the text back with the rest
        self._in_flight = True
        await self._record(
            item.kind, 3, item.summary or f"{label} was told: {item.text[:60]}",
            {"message": item.text, **self.host.part("user")},
        )
        item.shown = True
        self._users.append(ModelMessage(role="user", content=item.text))
        error = self._delivered([item])
        if error is not None:
            raise error

    async def _run(self) -> LoopResult:
        ctx = self.ctx
        if self.prepare is not None:
            await self.prepare()
        await self._open()
        while True:
            await self._door_check()
            if self._observe_acceptance():
                await self._interrupt()
            await self._steer()
            event = await self._next()
            if event is None:
                continue
            if isinstance(event, Request):
                if await self._request(event.response):
                    break
            elif isinstance(event, ToolResult):
                await self._native_result(event)
            elif isinstance(event, TextSampled):
                if event.token in self._steered and self._steered[event.token][1] is None:
                    self._steered[event.token][1] = self._requests + 1
            elif isinstance(event, Stopped):
                self._in_flight = False
                await self._door_check()
                if self._observe_acceptance():
                    self._flush()
                    self._handback()
                    await self._filed()
                    break
                if await self._due_caps() or event.interrupted or self.runtime.stop_hook:
                    break  # the stop hook decided inside the runtime's turn; ours ends it
                nudge = await self.stop_decision(event.stop, event.content)
                if nudge is None:
                    break
                await self.runtime.send(ModelMessage(role="user", content=nudge))
                self._in_flight = True
            elif isinstance(event, Failed):
                self._in_flight = False
                if event.provider is not None:
                    await self._model_call_failed(event.cause, event.provider)  # type: ignore[arg-type]
                await self._fault(event.cause)
        if self._in_flight:
            # A turn with no terminal tool that reached a cap (a legitimate end) stops the runtime.
            await self._interrupt()
            while self._in_flight:
                if isinstance(await self._read(), Stopped):
                    self._in_flight = False
        await self._door_check()
        self._flush()
        if not self._observe_acceptance():
            self._decided("unfiled")  # a call arriving after this end is refused
            self._handback()
        return await self._finish()

    # -- one event --

    async def _request(self, response: ModelResponse) -> bool:
        """One model request: the caps check owed before it, then recorded, its runtime tools
        logged, its budget spent. ``True`` when a turn with no terminal tool reached a cap. A
        request after the acceptance is only recorded as such (:meth:`_after_accept`)."""
        ctx, label = self.ctx, self.host.label
        self._requests += 1
        if self._past_acceptance():
            await self._after_accept(response)
            return False
        if await self._due_caps():
            return True
        if self._past_acceptance():  # accepted while the caps check awaited a record
            await self._after_accept(response)
            return False
        # The loop's countdown for this request: computed before it spends (``Budget.remaining``).
        self._suffix = self._grace_suffix()
        self._flush()
        snapshot = ctx.tools = self.tools.snapshot()
        definitions = snapshot.definitions()
        ctx.messages.append(response)
        self._calls = list(response.tool_calls)
        self._last_response = response
        await self.host.model_turn(response, ctx.iteration, in_history=True,
                                   definitions=definitions)
        for hook in self.hooks:
            await hook.after_model(ctx, response)
        names = set(snapshot.names())
        for call in response.tool_calls:
            if call.name not in names:
                await self._record(
                    RUNTIME_TOOL_CALL_EVENT, 7, f"{label} calling {call.name} (runtime tool)",
                    {"iteration": ctx.iteration + 1, "tool": call.name, "tool_call_id": call.id,
                     "args": json.dumps(dict(call.arguments), default=str, sort_keys=True)},
                )
        if response.tool_calls:
            self._silent = 0
            free = snapshot.free_names()
            self.budget.spend(ctx, any(call.name not in free for call in response.tool_calls))
        ctx.iteration += 1
        self._caps_due = True
        return False

    def _past_acceptance(self) -> bool:
        """Whether the request just read came after the one that held the accepted terminal call."""
        return self._accept_request is not None and self._requests > self._accept_request

    async def _after_accept(self, response: ModelResponse) -> None:
        """A request the runtime made after the acceptance (before the interrupt landed): it
        spends nothing, adds no iteration and no ``model_turn``, has no place in the shadow
        transcript (its calls, refused by the door, are dropped); one line records it."""
        self._dropped.update(call.id for call in response.tool_calls)
        await self._record(
            AFTER_ACCEPT_EVENT, 4,
            f"{self.host.label} made a model request after its turn_end was accepted; its calls "
            "were refused and it counts for nothing",
            {"request": self._requests, "stop": response.stop,
             "tools": [call.name for call in response.tool_calls],
             "content_chars": len(response.content or "")},
        )
        await self._interrupt()

    async def _native_result(self, event: ToolResult) -> None:
        """A result of the runtime's own tool: logged; into the shadow transcript unless its request
        came after the acceptance."""
        await self._record(
            RUNTIME_TOOL_RESULT_EVENT, 7,
            f"{self.host.label} runtime tool {event.name} {'failed' if event.is_error else 'returned'}",
            {"iteration": self.ctx.iteration, "tool": event.name, "tool_call_id": event.call_id,
             "is_error": event.is_error, "chars": len(event.text), "text": event.text},
        )
        if event.call_id in self._dropped:
            return
        self._results[event.call_id] = ToolResultPart(
            tool_call_id=event.call_id, name=event.name, content=event.text,
            is_error=event.is_error, figures=list(event.figures), documents=list(event.documents))
        self._attachments(event.figures, event.documents)

    async def _due_caps(self) -> bool:
        """The caps check owed since the last request, unless the turn's terminal call is accepted
        (it files the turn, whatever the caps say). ``True``: a turn with no terminal tool reached
        a cap."""
        if not self._caps_due or self._observe_acceptance():
            return False
        self._caps_due = False
        try:
            return await self._caps()
        except _AcceptedFirst:
            self._observe_acceptance()
            return False

    # -- helpers --

    def _attachments(self, figures: Sequence[Any], documents: Sequence[Any]) -> None:
        self.figures.extend(figures)
        for doc in documents:
            if doc.sha256 not in self._seen_docs:
                self._seen_docs.add(doc.sha256)
                self.documents.append(doc)

    def _observe_acceptance(self) -> bool:
        accepted = self.accepted()
        if accepted is None:
            return False
        if self._accept_request is None:  # accepted without the guard's signal: as of now
            self._accept_request = self._requests
        if self.ctx.terminal_call is None:
            self.ctx.terminal_call = (accepted[0], dict(accepted[1]))
        return True

    async def _interrupt(self) -> None:
        if self._in_flight and not self._interrupted:
            self._interrupted = True
            await self.runtime.interrupt()

    async def _door_check(self) -> None:
        if self._door_fault is None:
            return
        cause, tool, call_id = self._door_fault
        if isinstance(cause, (ModelCallFailed, ReactBudgetExhausted)):
            raise cause
        await self._fault(cause, tool=tool, call_id=call_id)

    def _may_steer(self) -> bool:
        return not (self._closed or self.accepted() is not None or not self._in_flight
                    or self._interrupted)

    async def _steer(self) -> None:
        """Drain the hooks' texts and steer each into the runtime's turn: recorded shown once the
        runtime took it (``delivered``); kept queued, recorded nowhere, while no SDK turn takes it.
        Never after the acceptance or once the turn's end is decided, checked for every text (the
        texts are handed back at the end)."""
        ctx, label = self.ctx, self.host.label
        await self._drain(boundary=True)
        while ctx._queue and self._may_steer():
            item = ctx._queue[0]
            token = await self.runtime.steer(item.text)
            if token is None:
                return  # no SDK turn took it: it stays queued, recorded nowhere as shown
            await self._record(
                item.kind, 3, item.summary or f"{label} was told: {item.text[:60]}",
                {"message": item.text, **self.host.part("user")},
            )
            ctx._queue.pop(0)
            item.shown = True
            self._steered[token] = [item, None]
            self._users.append(ModelMessage(role="user", content=item.text))
            error = self._delivered([item])
            if error is not None:
                raise error

    def _flush(self) -> None:
        """Place the shadow transcript's tail: the counted request's results in call order (a call
        that never returned answered as not run, so no call is left without a result), then the
        texts shown since."""
        if self._calls:
            self.ctx.messages.append(ToolResultMessage(results=[
                self._results.get(call.id) or ToolResultPart(
                    tool_call_id=call.id, name=call.name, is_error=True,
                    content=NOT_RETURNED.format(name=call.name))
                for call in self._calls]))
            self._calls, self._results = [], {}
        self.ctx.messages.extend(self._users)
        self._users = []

    def _handback(self) -> None:
        """E13: a shown text no request read before the acceptance (or at all, for an unfiled turn)
        is put back at the head of the queue, handed to its hook by the end: ``in_conversation``
        when the turn filed and the text is in the runtime's history (a request read it, or the
        runtime keeps unread steers); ``shown`` always (its source noted it when it was shown)."""
        filed = self.ctx.terminal_call is not None
        accept = self._accept_request
        unanswered: list[Injection] = []
        for item, sampled in self._steered.values():
            answered = sampled is not None and (not filed or (accept is not None and sampled <= accept))
            if answered or item.source is None:
                continue
            item.in_conversation = filed and (sampled is not None or self.runtime.keeps_unsampled)
            unanswered.append(item)
        self.ctx._queue[:0] = unanswered


#: The reason a spent window closes the guard's turn with.
GRACE_REASON = "exhausted"


__all__ = ["AFTER_ACCEPT_EVENT", "DrivenTurn", "INTERRUPT_TIMEOUT_S", "NOT_RETURNED",
           "RuntimeStreamEnded"]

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
- ``Failed``: a refused login (``LoginRefused``, row AUTH) moves the session to the next credential
  (``Runtime.fail_over``), recorded, and the turn goes on after :data:`FAILOVER_NOTICE`; otherwise
  the provider's error is the unit's ``ModelCallFailed``, the runtime's own its ``HarnessFault``.

Context (row CX, ruling R2): our compaction (§9.12) runs where our loop runs it, after the caps
check while the door holds the request's last result (:meth:`DrivenTurn._compact`): the runtime is
interrupted, the shadow transcript compacted (the fork the runtime's own, through the ``context``
host), the session restarted on it (``Runtime.reseed``) and the record sent as the next SDK turn.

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
import dataclasses
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from auto_research.harness.context import compact_turn, compaction_due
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
    _user_part,
    continuation_for,
)
from auto_research.harness.runtime import (
    RUNTIME_TOOL_CALL_EVENT,
    RUNTIME_TOOL_RESULT_EVENT,
    Failed,
    LoginRefused,
    SessionNotResumable,
    Request,
    Runtime,
    Stopped,
    TextSampled,
    ToolResult,
)
from auto_research.harness.tools import ToolOutcome, ToolSet
from auto_research.models.types import ModelMessage, ModelResponse, ToolResultMessage, ToolResultPart

#: What a session that failed over to the next credential is sent (row AUTH, main's rule 9): the
#: refused request was never answered, so the agent goes on from where it was.
FAILOVER_NOTICE = ("Your last request failed and was not answered; background commands you started have "
                   "ended; start again any you still need, and continue from where you were.")
#: The ledger kind of that switch (``<role>.<action>.auth.failover``; names only, never a value):
#: ``{instance, runtime, provider, from, to, reason, status, resets_at}``, the notice as a user part.
FAILOVER_EVENT = "auth.failover"

#: The ledger kind of a request the runtime made after the turn's terminal call was accepted.
#: A request read once the run's stop was requested (row TT): recorded, not framed.
AFTER_STOP_EVENT = "after_stop"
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
                 prepare: Callable[[], Awaitable[None]] | None = None,
                 context: Any = None, gate: Any = None) -> None:
        super().__init__(messages=messages, tools=tools, host=host, action=action,
                         turn_id=turn_id, cap=cap, absolute_cap=absolute_cap,
                         grace_rounds=grace_rounds, hooks=list(hooks),
                         session=session if session is not None else {}, notices=notices,
                         held=lambda messages: False)
        self.runtime = runtime
        #: The run's stop (any object with ``requested()`` and an awaitable ``hold()``; a unit's
        #: ``guard.stop.StopGate``, row TT): a request read once it is requested is not framed, the
        #: session is interrupted there and the turn holds (:meth:`_after_stop`).
        self.gate = gate
        #: Run first, inside the turn's fault routing (the driver brings its session up there:
        #: a session that fails to start is the unit's recorded ``HarnessFault``).
        self.prepare = prepare
        #: The unit's ``harness.context.ContextHost`` for this session (its fork the runtime's):
        #: our compaction (§9.12, ruling R2); ``None``: the turn never compacts.
        self.context = context
        #: A compaction is under way (:meth:`_compact`): the door runs nothing meanwhile.
        self._compacting = False
        #: The runtime's own compactions seen (``own_compactions``), each followed by ours.
        self._own_compactions = int(getattr(runtime, "own_compactions", 0) or 0)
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
        self._interrupt_sent: asyncio.Future | None = None  # :meth:`interrupt_sent`
        #: The runtime's request count when this turn opened (its counter is per session).
        self._base = int(getattr(runtime, "requests", 0) or 0)
        #: Requests read this turn (counted and after the acceptance alike).
        self._requests = 0
        self._silent = 0
        self._last_response: ModelResponse | None = None
        #: The caps check our loop makes before its next model call, owed since the last request.
        self._caps_due = False
        #: The door result that answered the counted request's last open call, held back from the
        #: runtime until the owed caps check ran (:meth:`result_held`).
        self._held: asyncio.Future | None = None
        #: Each result of the runtime's own tools by call id: resolved once the turn read it and,
        #: when it answered the counted request's last call, ran the caps check
        #: (:meth:`native_checked`); the ones waiting for that check.
        self._checks: dict[str, asyncio.Future] = {}
        self._holds: list[asyncio.Future] = []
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
        #: The grace countdown the door added to the counted request's results (its batch's
        #: ``results_end`` suffix: the door's lines hold each result without it).
        self._calls_suffix = ""
        #: Batches placed in the shadow transcript whose ledger record is owed (:meth:`_record_placed`):
        #: ``(the batch, the call ids no line records yet, the suffix)``.
        self._placed: list[tuple[list[ToolResultPart], set[str], str]] = []
        #: Call ids of the counted request whose result a line with a history part records (the
        #: door's lines; the runtime's own results the turn placed).
        self._lined: set[str] = set()
        self._users: list[ModelMessage] = []
        #: Calls of requests made after the acceptance: no place in the shadow transcript.
        self._dropped: set[str] = set()
        #: Every call id the counted requests of this turn issued.
        self._issued: set[str] = set()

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

    def door_result(self, call_id: str, name: str, outcome: ToolOutcome,
                    receipt: str | None = None) -> None:
        """A door call's result (the door writes its lines), under the call id the door used: it
        answers the counted request's call of that id in the shadow transcript, so parallel calls
        of one tool keep their own results whatever order they return in. An id the door minted
        (the runtime named none) answers the first open call of that name. A call of a request made
        after the acceptance has no place there. ``receipt``: the output's text receipt, carried
        on the shadow result as our loop carries it (a compaction's stub names it)."""
        open_calls = [call for call in self._calls if call.id not in self._results]
        call = next((c for c in open_calls if c.id == call_id), None) or next(
            (c for c in open_calls if c.name == name and call_id not in self._known_ids()), None)
        if call is None:
            return
        if call.id == call_id:
            self._lined.add(call.id)  # the door's line records it (an id the door minted does not)
        self._results[call.id] = ToolResultPart(
            tool_call_id=call.id, name=name, content=outcome.text, is_error=outcome.is_error,
            figures=list(outcome.figures), documents=list(outcome.documents), receipt=receipt)
        self._attachments(outcome.figures, outcome.documents)
        if self._caps_due and self._answered() and self._held is None:
            self._held = asyncio.get_running_loop().create_future()

    async def result_held(self) -> None:
        """Wait, before a door result goes back to the runtime, until the caps check it made due
        has run: the result that answered the counted request's last call is held until the turn
        ran the check our loop makes before its next model call, so a spent window ends the turn
        (the runtime interrupted first) before the runtime can sample again. Any other result
        passes at once."""
        held = self._held
        if held is not None:
            await asyncio.shield(held)

    async def native_checked(self, call_id: str) -> None:
        """For a runtime that can hold its own tool's result (a post-tool hook): wait, before that
        result goes back to the runtime's model, until the turn read its ``ToolResult`` and, when it
        answered the counted request's last call, ran the caps check (as :meth:`result_held` for a
        door result). Released as well when the turn interrupts the runtime or ends."""
        await asyncio.shield(self._check_for(call_id))

    def _check_for(self, call_id: str) -> asyncio.Future:
        future = self._checks.get(call_id)
        if future is None:
            future = self._checks[call_id] = asyncio.get_running_loop().create_future()
            if self._closed or self._interrupted:
                future.set_result(None)
        return future

    def _answered(self) -> bool:
        """Every call of the counted request has its result (the door's or the runtime's own)."""
        return bool(self._calls) and all(call.id in self._results for call in self._calls)

    def _release(self) -> None:
        """Let every held result go back to the runtime (the caps check ran, or the turn
        interrupted the runtime or ended)."""
        held, self._held = self._held, None
        holds, self._holds = [held, *self._holds], []
        for future in holds:
            if future is not None and not future.done():
                future.set_result(None)

    def _release_all(self) -> None:
        self._release()
        for future in self._checks.values():
            if not future.done():
                future.set_result(None)

    def _known_ids(self) -> set[str]:
        """Every call id a request of this turn issued (the counted ones, earlier requests' included,
        and the dropped ones): only an id outside it is one the door minted."""
        return {call.id for call in self._calls} | self._issued | self._dropped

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
        if self.accepted() is not None or self._closed or self._compacting:
            return None  # a turn stopped for our compaction goes on from the record (row CX)
        if self._due()[1][0] is not None:
            return None  # it stops, compacts at its Stopped and goes on from the record (row CX)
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
        self._sent_interrupt()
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
            self._sent_interrupt()
            # The turn's end is decided whatever ended it (a cancel too): the door refuses every
            # call from now on, and the runtime is stopped. The shadow transcript is completed.
            self._flush()
            try:
                await self._record_placed()
            except Exception as late:  # noqa: BLE001 — the turn's own failure is the one raised
                _note_ledger_error(exc, late)
            if not self._closed:
                self._decided("stopped" if isinstance(exc, asyncio.CancelledError) else "failed")
            try:
                from auto_research.env import runtime_timeouts

                # How long a turn already ending waits for the runtime to stop before it leaves the
                # runtime to its session's close (``runtime_interrupt_timeout_s``).
                await asyncio.wait_for(asyncio.shield(self._settle()), runtime_timeouts().interrupt_s)
            except asyncio.CancelledError:
                raise
            except Exception as late:  # noqa: BLE001 — the turn's own failure is the one raised
                _note_ledger_error(exc, late)
            raise
        finally:
            self._release_all()
            if self._pending is not None:
                self._pending.cancel()

    async def _settle(self) -> None:
        """Stop the runtime's turn in flight on an ending path: interrupt, then read on to its
        ``Stopped`` so the session's next turn starts on its own events."""
        if not self._in_flight:
            return
        await self._interrupt()
        while self._in_flight:
            if isinstance(await self._read(), (Stopped, Failed)):  # a runtime that failed has stopped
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
        message = ModelMessage(role="user", content=item.text, figures=list(item.figures))
        await self.runtime.send(message)
        ctx._queue.pop(0)  # only once sent: a send that raises hands the text back with the rest
        self._in_flight = True
        await self._record(
            item.kind, 3, item.summary or f"{label} was told: {item.text[:60]}",
            {"message": item.text, **_user_part(self.host, item)},
        )
        item.shown = True
        self._users.append(message)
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
            if self._held is not None or self._holds or (self._caps_due and self._answered()):
                # The request's last result is in: the caps check our loop makes before its next
                # model call runs now, while the result is still held from the runtime (the door's,
                # ``result_held``; its own tool's, ``native_checked``).
                if await self._due_caps():
                    break  # a cap ended a turn with no terminal tool: interrupted below
                if await self._compact():
                    continue  # the session restarted on the record (row CX)
                await self._steer()  # a grace window's notice reaches the runtime first
                self._release()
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
                    await self._record_placed()
                    self._handback()
                    await self._filed()
                    break
                if await self._due_caps():
                    break
                if not event.interrupted and await self._compact():
                    continue  # a turn that stopped calling tools goes on from the record (row CX)
                if event.interrupted or self.runtime.stop_hook:
                    break  # the stop hook decided inside the runtime's turn; ours ends it
                nudge = await self.stop_decision(event.stop, event.content)
                if nudge is None:
                    break
                await self.runtime.send(ModelMessage(role="user", content=nudge))
                self._in_flight = True
            elif isinstance(event, Failed):
                self._in_flight = False
                if await self._fail_over(event):
                    continue  # the session goes on on the next credential (row AUTH)
                if event.provider is not None:
                    await self._model_call_failed(event.cause, event.provider)  # type: ignore[arg-type]
                await self._fault(event.cause)
        if self._in_flight:
            # A turn with no terminal tool that reached a cap (a legitimate end) stops the runtime.
            await self._interrupt()
            while self._in_flight:
                if isinstance(await self._read(), (Stopped, Failed)):  # a failed runtime has stopped
                    self._in_flight = False
        await self._door_check()
        self._flush()
        await self._record_placed()
        if not self._observe_acceptance():
            self._decided("unfiled")  # a call arriving after this end is refused
            self._handback()
        return await self._finish()

    async def _fail_over(self, event: Failed, *, notify: bool = True) -> bool:
        """A refused login (row AUTH, main's rule 9): the runtime moves its session to the next
        credential (``Runtime.fail_over``); the switch is recorded (:data:`FAILOVER_EVENT`, names
        only, with its ``outcome``), the runtime is sent :data:`FAILOVER_NOTICE` and the turn goes on.
        A session the runtime cannot reopen (``SessionNotResumable``) restarts on the key from the
        shadow transcript (R2e's reseed, ``outcome: "reseeded"``); any other failure of the switch is
        recorded (``outcome: "failed"``) and raised (the unit's fault). ``notify=False`` (a refusal
        while the turn stops for our compaction): the switch only, the compaction's record opening
        the next SDK turn. ``False`` when the failure is no refused login, the runtime cannot fail
        over, or no key is left: today's path (an unrelieved refusal is account-wide, R6)."""
        cause, fail_over = event.cause, getattr(self.runtime, "fail_over", None)
        if not isinstance(cause, LoginRefused) or fail_over is None or self._closed \
                or self.accepted() is not None:
            return False
        line = {"instance": getattr(self.host, "agent", self.host.label),
                "runtime": getattr(self.runtime, "name", None), "provider": cause.provider, "from": "login",
                "reason": cause.reason, "status": cause.status, "resets_at": cause.resets_at}
        try:
            label, outcome, error = await fail_over(cause), "resumed", None
        except SessionNotResumable as exc:
            credential = getattr(self.runtime, "credential", None)
            label, outcome, error = getattr(credential, "label", None), "reseeded", str(exc)
        except Exception as exc:
            await self._record(
                FAILOVER_EVENT, 2, f"{self.host.label}: the {cause.provider} login was refused "
                f"({cause.reason}) and the session could not move to a key: {exc!r}",
                {**line, "to": None, "outcome": "failed", "error": repr(exc)})
            raise
        if label is None:
            return False
        self._flush()  # the counted request's calls and their results are placed before the notice
        await self._record_placed()
        if outcome == "reseeded" and notify:
            history = [m for m in self.ctx.messages if not (isinstance(m, ModelMessage) and m.role == "system")]
            await self.runtime.reseed(history, reason="failover")
        notice = ModelMessage(role="user", content=FAILOVER_NOTICE)
        if notify:
            self._users.append(notice)
        await self._record(
            FAILOVER_EVENT, 2,
            f"{self.host.label}: the {cause.provider} login was refused ({cause.reason}); the session "
            f"goes on on the {label} key ({outcome})",
            {**line, "to": label, "outcome": outcome, **({"error": error} if error else {}),
             **({"message": FAILOVER_NOTICE, **self.host.part("user")} if notify else {})})
        if notify:
            await self.runtime.send(notice)
            self._in_flight = True
        return True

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
        if self.gate is not None and self.gate.requested():
            await self._after_stop(response)  # holds until the stop's cancel
        response = await self._sized(response)
        # The runtime's own calls are logged first: they are already running, so a caps check that
        # ends the turn here must not leave them out of the ledger.
        snapshot = self.tools.snapshot()
        names = set(snapshot.names())
        for call in response.tool_calls:
            if call.name not in names:
                await self._record(
                    RUNTIME_TOOL_CALL_EVENT, 7, f"{label} calling {call.name} (runtime tool)",
                    {"iteration": ctx.iteration + 1, "tool": call.name, "tool_call_id": call.id,
                     "args": json.dumps(dict(call.arguments), default=str, sort_keys=True)},
                )
        if await self._due_caps():
            return True
        if self._past_acceptance():  # accepted while the caps check awaited a record
            await self._after_accept(response)
            return False
        # The loop's countdown for this request: computed before it spends (``Budget.remaining``).
        self._suffix = self._grace_suffix()
        self._flush()
        await self._record_placed()
        ctx.tools = snapshot
        # The tools the agent held for this request: the door's (less what the runtime omits) and
        # the runtime's own (its ``definitions``, for the record).
        omitted = getattr(self.runtime, "omit", ())
        definitions = [d for d in snapshot.definitions() if d["name"] not in omitted] + list(
            getattr(self.runtime, "definitions", ()))
        ctx.messages.append(response)
        self._calls, self._calls_suffix, self._lined = list(response.tool_calls), self._suffix, set()
        self._issued.update(call.id for call in self._calls)
        self._last_response = response
        await self.host.model_turn(response, ctx.iteration, in_history=True,
                                   definitions=definitions)
        for hook in self.hooks:
            await hook.after_model(ctx, response)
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
            f"{self.host.label} made a model request after its turn_end was accepted; it counts for "
            "nothing, the door ran none of its calls, the runtime's own calls in it may have run "
            "(logged with their results)",
            {"request": self._requests, "stop": response.stop,
             "tools": [call.name for call in response.tool_calls], "calls": _calls_of(response),
             "content_chars": len(response.content or ""), "content": response.content or ""},
        )
        await self._runtime_calls(response)
        await self._interrupt()

    async def _after_stop(self, response: ModelResponse) -> None:
        """A request the runtime made once the run's stop was requested (row TT): as one after the
        acceptance, it spends nothing and is not framed (its calls are answered not run by the door,
        and dropped); one line records it; the session is interrupted there, and the turn holds at
        the gate (``gate.hold()``) for the stop's cancel: nothing new starts."""
        self._dropped.update(call.id for call in response.tool_calls)
        await self._record(
            AFTER_STOP_EVENT, 4,
            f"{self.host.label} made a model request after the run's stop was requested; it counts for "
            "nothing, the door runs none of its calls, and the session is interrupted",
            {"request": self._requests, "stop": response.stop,
             "tools": [call.name for call in response.tool_calls], "calls": _calls_of(response)},
        )
        await self._runtime_calls(response)
        await self._interrupt()
        await self.gate.hold()
        # The stop's cancel was sent while this request was recorded (the gate open again): the request
        # stays unframed and the turn ends as the stop ends it.
        raise asyncio.CancelledError("the run is stopping")

    async def _native_result(self, event: ToolResult) -> None:
        """A result of the runtime's own tool: logged; into the shadow transcript unless its request
        came after the acceptance. One that answers a call of the counted request carries the
        history part its place in the shadow transcript needs (step 5 R2e: the ledger's rebuild
        equals it, and a run that stops mid-batch has it on the record)."""
        placed = event.call_id not in self._dropped and any(c.id == event.call_id for c in self._calls) \
            and event.call_id not in self._results
        await self._record(
            RUNTIME_TOOL_RESULT_EVENT, 7,
            f"{self.host.label} runtime tool {event.name} {'failed' if event.is_error else 'returned'}",
            {"iteration": self.ctx.iteration, "tool": event.name, "tool_call_id": event.call_id,
             "is_error": event.is_error, "chars": len(event.text), "text": event.text,
             **(self.host.part("tool_result", figures=list(event.figures), documents=list(event.documents))
                if placed else {})},
        )
        if placed:
            self._lined.add(event.call_id)
        check = self._check_for(event.call_id)
        if event.call_id in self._dropped:
            if not check.done():
                check.set_result(None)
            return
        self._results[event.call_id] = ToolResultPart(
            tool_call_id=event.call_id, name=event.name, content=event.text,
            is_error=event.is_error, figures=list(event.figures), documents=list(event.documents))
        self._attachments(event.figures, event.documents)
        if check.done():
            return
        if self._caps_due and self._answered() and not self._interrupted:
            self._holds.append(check)  # released once the caps check ran
        else:
            check.set_result(None)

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

    # -- context: our compaction on the runtime's session (row CX) --

    @property
    def compacting(self) -> bool:
        """A compaction is under way: the door runs no call (``units.runtime.SessionDoor``)."""
        return self._compacting

    async def _compact(self) -> bool:
        """Our compaction (§9.12) on the runtime (ruling R2), where our loop compacts: the top of an
        iteration, after the caps check, while the door still holds the request's last result. The
        round's results and the texts shown since are placed first, so the trigger
        (``harness.context.compaction_due``) reads what the next request would carry, media
        included, with the tools the agent is offered (the door's less those the runtime omits,
        plus the runtime's own). A compaction the runtime made on its own (``own_compactions``
        grew, recorded) is followed by ours at once, so C4 is restated word for word. When one is
        due, the runtime's turn is interrupted and read to its ``Stopped`` (:meth:`_to_stop`), the
        shadow transcript is compacted as our loop's conversation is (``compact_turn``; the fork is
        the runtime's own, none when the runtime did not stop in time), the session restarts on the
        messages before the record (``Runtime.reseed``) and the record opens its next SDK turn.
        ``True`` when it compacted."""
        from auto_research.env import compaction_config

        host, ctx = self.context, self.ctx
        if host is None or self._observe_acceptance():
            return False
        answered = [call.id for call in self._calls]  # the counted request's calls, before the flush
        self._flush()
        await self._record_placed()
        definitions, due = self._due()
        own = int(getattr(self.runtime, "own_compactions", 0) or 0)
        if own > self._own_compactions:
            self._own_compactions = own
            await self._record(
                RUNTIME_COMPACTION_EVENT, 2,
                f"{self.host.label}: the runtime compacted the conversation on its own; ours follows",
                {"count": own, "iteration": ctx.iteration})
            if compaction_config().enabled:
                due = (RUNTIME_COMPACTION_EVENT, due[1])
        if due[0] is None:
            return False
        self._compacting = True
        try:
            settle = getattr(self.runtime, "settle", None)
            if settle is not None and self._in_flight and not self._interrupted:
                # The runtime's own order (LV2 ruling 2): the request's held results go back and are
                # recorded before the interrupt, which would record a call still held as aborted.
                self._release()
                await settle(answered)
            await self._interrupt()
            stopped = await self._to_stop()
            self._flush()
            await self._record_placed()
            await compact_turn(host if stopped else dataclasses.replace(host, fork=None),
                               self.action, ctx.turn_id, ctx.messages, ctx.session,
                               definitions=definitions, due=due)
            *history, record = [m for m in ctx.messages
                                if not (isinstance(m, ModelMessage) and m.role == "system")]
            await self.runtime.reseed(history)
            # The runtime's count goes on across the reseed, requests the driver never read (an old
            # turn ended by the reseed) included: the base follows, so acceptances stay aligned.
            self._base = int(getattr(self.runtime, "requests", 0) or 0) - self._requests
            await self.runtime.send(record)
        finally:
            self._compacting = False
        self._in_flight, self._interrupted = True, False
        # A text shown and not read yet is in the record, which the next request reads.
        for entry in self._steered.values():
            if entry[1] is None:
                entry[1] = self._requests + 1
        return True

    async def _sized(self, response: ModelResponse) -> ModelResponse:
        """``response`` with the size the runtime computes for its own compaction
        (``Runtime.context_size``), when it has one and answers: the size the compaction trigger
        reads (user ruling 2026-12-02: an SDK runtime's unit reads its runtime's own figure)."""
        reader = getattr(self.runtime, "context_size", None)
        size = await reader() if reader is not None else None
        return response.model_copy(update={"prompt_tokens": size}) if size else response

    def _due(self) -> tuple[list[dict], tuple[str | None, int]]:
        """The tools the agent is offered (the door's less those the runtime omits, plus the
        runtime's own) and :func:`compaction_due` over the shadow transcript as it stands
        (``(None, 0)`` with no context)."""
        omitted = getattr(self.runtime, "omit", ())
        definitions = [d for d in self.ctx.tools.definitions() if d["name"] not in omitted] + list(
            getattr(self.runtime, "definitions", ()))
        if self.context is None or self.accepted() is not None:
            return definitions, (None, 0)
        return definitions, compaction_due(self.context, self.ctx.messages, self.ctx.session,
                                           definitions=definitions)

    async def _to_stop(self) -> bool:
        """Read the runtime's events up to its turn's ``Stopped`` after our interrupt, within
        ``runtime_interrupt_timeout_s`` (``env.runtime_timeouts``): a request it made meanwhile counts
        for nothing (recorded with its text and calls; the door ran none of them), its own tools'
        calls and results are logged, a failure ends the turn as anywhere else. ``False``
        (recorded) when the runtime did not stop in time: the record is then written by code alone
        and the reseed ends that turn."""
        from auto_research.env import runtime_timeouts

        limit = runtime_timeouts().interrupt_s
        try:
            async with asyncio.timeout(limit):
                while self._in_flight:
                    event = await self._read()
                    if isinstance(event, Stopped):
                        self._in_flight = False
                    elif isinstance(event, Request):
                        self._requests += 1
                        await self._dropped_request(event.response)
                    elif isinstance(event, ToolResult):
                        await self._native_result(event)
                    elif isinstance(event, TextSampled):
                        if event.token in self._steered and self._steered[event.token][1] is None:
                            self._steered[event.token][1] = self._requests + 1
                    elif isinstance(event, Failed):
                        self._in_flight = False
                        if await self._fail_over(event, notify=False):
                            continue  # the compaction goes on, on the next credential (row AUTH)
                        if event.provider is not None:
                            await self._model_call_failed(event.cause, event.provider)  # type: ignore[arg-type]
                        await self._fault(event.cause)
        except TimeoutError:
            self._in_flight = False
            await self._record(
                STOP_TIMEOUT_EVENT, 2,
                f"{self.host.label}: the runtime did not stop within {limit:.0f} s for "
                "the compaction; the record is written by code alone and the session restarted",
                {"iteration": self.ctx.iteration})
            return False
        return True

    async def _dropped_request(self, response: ModelResponse) -> None:
        """A request the runtime made while stopping for a compaction: no budget, no iteration, no
        place in the shadow transcript; one line records its text and calls, and its own tools'
        calls are logged as anywhere."""
        self._dropped.update(call.id for call in response.tool_calls)
        await self._record(
            COMPACTION_DROPPED_EVENT, 4,
            f"{self.host.label} made a model request while stopping for a compaction; it counts "
            "for nothing, the door ran none of its calls, the runtime's own calls in it may have run "
            "(logged with their results)",
            {"request": self._requests, "stop": response.stop, "content": response.content or "",
             "calls": _calls_of(response)})
        await self._runtime_calls(response)

    async def _runtime_calls(self, response: ModelResponse) -> None:
        """Log the runtime's own calls of a request that counts for nothing (their results are
        logged as they arrive, :meth:`_native_result`)."""
        served = set(self.ctx.tools.names())
        for call in response.tool_calls:
            if call.name not in served:
                await self._record(
                    RUNTIME_TOOL_CALL_EVENT, 7, f"{self.host.label} calling {call.name} (runtime tool)",
                    {"iteration": self.ctx.iteration, "tool": call.name, "tool_call_id": call.id,
                     "args": json.dumps(dict(call.arguments), default=str, sort_keys=True)})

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
        """Interrupt the runtime's turn in flight: issued first, then every held result goes back
        (a runtime may acknowledge its interrupt only once its call in flight returned), then the
        acknowledgement is awaited, bounded by ``runtime_interrupt_timeout_s`` (``env.runtime_timeouts``)."""
        try:
            if self._in_flight and not self._interrupted:
                self._interrupted = True
                issued = asyncio.ensure_future(self.runtime.interrupt())
                await asyncio.sleep(0)  # the interrupt's first step runs: it is issued
                self._sent_interrupt()
                self._release_all()
                from auto_research.env import runtime_timeouts

                await asyncio.wait_for(issued, runtime_timeouts().interrupt_s)
        finally:
            self._sent_interrupt()
            self._release_all()

    def _sent_interrupt(self) -> None:
        future = self._interrupt_sent
        if future is not None and not future.done():
            future.set_result(None)

    async def interrupt_sent(self) -> None:
        """Wait until the turn has sent its interrupt to the runtime (not its acknowledgement), or
        has none to send (the runtime's turn not in flight, the turn over). For a runtime with no
        pre-tool hook (Codex): the accepted terminal call's result waits here, so a call the model
        put after ``turn_end`` in the same response starts only once the interrupt is out
        (``units.runtime.SessionDoor``)."""
        if self._interrupt_sent is None:
            self._interrupt_sent = asyncio.get_running_loop().create_future()
            if self._interrupted or self._closed or not self._in_flight:
                self._interrupt_sent.set_result(None)
        self._wake.set()  # the turn reads the acceptance and interrupts
        await asyncio.shield(self._interrupt_sent)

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
            token = await self.runtime.steer(item.text, figures=tuple(item.figures))
            if token is None:
                return  # no SDK turn took it: it stays queued, recorded nowhere as shown
            await self._record(
                item.kind, 3, item.summary or f"{label} was told: {item.text[:60]}",
                {"message": item.text, **_user_part(self.host, item)},
            )
            ctx._queue.pop(0)
            item.shown = True
            self._steered[token] = [item, None]
            self._users.append(ModelMessage(role="user", content=item.text, figures=list(item.figures)))
            error = self._delivered([item])
            if error is not None:
                raise error

    def _flush(self) -> None:
        """Place the shadow transcript's tail: the counted request's results in call order (a call
        that never returned answered as not run, so no call is left without a result), then the
        texts shown since. The batch's ledger record is owed (:meth:`_record_placed`)."""
        if self._calls:
            batch = [self._results.get(call.id) or ToolResultPart(
                tool_call_id=call.id, name=call.name, is_error=True,
                content=NOT_RETURNED.format(name=call.name))
                for call in self._calls]
            self.ctx.messages.append(ToolResultMessage(results=batch))
            self._placed.append((batch, {p.tool_call_id for p in batch} - self._lined, self._calls_suffix))
            self._calls, self._results, self._lined = [], {}, set()
        self.ctx.messages.extend(self._users)
        self._users = []

    async def _record_placed(self) -> None:
        """Record each batch :meth:`_flush` placed, as our loop records one (step 5 R2e: the
        conversation rebuilt from the ledger equals the shadow transcript): a ``tool_result`` line
        with its history part for each result no line records yet (a call that never returned, a
        result under an id the door minted), then the batch's ``tools`` line closing it
        (``results_end``, with the countdown the door added to its results; a rebuild adds it to
        the runtime's own results too, which the agent read without it)."""
        placed, self._placed = self._placed, []
        for batch, unlined, suffix in placed:
            for part in batch:
                if part.tool_call_id not in unlined:
                    continue
                await self._record(
                    "tool_result", 7, f"{self.host.label} tool {part.name} "
                    f"{'failed' if part.is_error else 'returned'} (placed by the turn)",
                    {"iteration": self.ctx.iteration, "tool": part.name, "tool_call_id": part.tool_call_id,
                     "is_error": part.is_error, "chars": len(part.content), "text": part.content,
                     "placed": True, **self.host.part("tool_result", figures=list(part.figures),
                                                       documents=list(part.documents))})
            await self._record(
                "tools", 7, f"{self.host.label} placed {len(batch)} tool result(s) (iteration "
                f"{self.ctx.iteration})",
                {"iteration": self.ctx.iteration, "cap": self.budget.cap,
                 "budget_used": self.ctx.budget_used,
                 "calls": [{"name": p.name, "is_error": p.is_error, "chars": len(p.content)} for p in batch],
                 **self.host.part("results_end", suffix=suffix)})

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


def _calls_of(response: ModelResponse) -> list[dict[str, Any]]:
    """A request's calls as a ledger line carries them: tool, id, arguments (JSON)."""
    return [{"tool": c.name, "tool_call_id": c.id,
             "args": json.dumps(dict(c.arguments), default=str, sort_keys=True)}
            for c in response.tool_calls]


#: Ledger kinds of the compaction on a runtime (row CX): a compaction the runtime made on its own
#: (also the trigger of ours that follows), a request the runtime made while stopping for ours, a
#: runtime that did not stop in time.
RUNTIME_COMPACTION_EVENT = "runtime_compaction"
COMPACTION_DROPPED_EVENT = "compaction_dropped"
STOP_TIMEOUT_EVENT = "compaction_stop_timeout"

#: The reason a spent window closes the guard's turn with.
GRACE_REASON = "exhausted"


__all__ = ["AFTER_ACCEPT_EVENT", "COMPACTION_DROPPED_EVENT", "DrivenTurn", "FAILOVER_EVENT", "FAILOVER_NOTICE",
           "RUNTIME_COMPACTION_EVENT",
           "STOP_TIMEOUT_EVENT", "NOT_RETURNED",
           "RuntimeStreamEnded"]

"""Every test double another test file imports or a live cell uses (ruled 2026-12-01, row T1).

A double stands in for a production class, a vendor client or a manifest tool, and drifts from it
silently: a session that held a commit from its start (``chain_stub.StubSession``, 2026-12-01: the
coordinator could never end its turn), a fake tool without an output folder, a parameter production
passes and the double lacks. So each lives here, one closed list, and names what it stands in for:

* ``stands_in_for``: the dotted import path of the production (or vendor) class it replaces;
* ``test_api``: the public methods it adds for the test (a script's ``load``, a recorder's ``of``),
  every other public method being one the real class has, with a signature that accepts the real one's
  parameters (``tests/test_doubles.py``);
* a stateful double has a contract test run against it and the real class (``tests/test_doubles.py``,
  ``slow``).

A double private to one non-live test file may stay in that file; once another file imports it or a
live cell uses it, it moves here (the AST guard in ``tests/test_doubles.py`` fails otherwise). Prefer
the real thing: a double is for what lies outside the code under test (a provider's network, a vendor
program, a person).
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import itertools
import json
import queue
import time
import threading
from dataclasses import dataclass, field
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from claude_agent_sdk._internal.transport import Transport

from auto_research.harness.runtime import Failed, Request, Stopped, TextSampled, ToolResult
from auto_research.models.types import ModelMessage, ModelResponse, ToolCall, ToolResultMessage, ToolResultPart
from auto_research.units.runtimes.claude_agent_sdk import PREFIX
from tests.fixtures.toolkit import RECORDED_COMMIT


def _oracle() -> Any:
    """The oracle's drivers module (``tests/invariants/drivers.py``), which imports this one: its script
    helpers (``ScriptError``, ``Sent``, ``Reply``, ...) are read at call time."""
    from tests.invariants import drivers

    return drivers


def manifest_problems(tool: str, entry: Mapping[str, Any]) -> list[str]:
    """Why production would refuse the manifest entry ``entry`` of a fake toolkit tool ``tool``, as launch
    reads one: its arguments, stores and roles (``provenance.inputs.spec_problems``), a ``returns`` it
    must declare (preflight ``toolkit_returns``) and a description (``registry.ToolSpec``)."""
    from auto_research.provenance.inputs import spec_problems

    problems = list(spec_problems(tool, entry))
    if entry.get("returns") is None:
        problems.append(f"{tool}: declares no returns (launch refuses it, preflight toolkit_returns)")
    if not entry.get("description"):
        problems.append(f"{tool}: has no description")
    return problems


#: Classes here that are no double: the state a double reads (a scripted program), named with why.
SCRIPTS = {
    "CoderProgram": "the vendor program a scripted Claude or Codex client answers from",
    "Stop": "a DoorScriptRuntime script item: a request with no call, then the runtime's stop",
    "Fail": "a DoorScriptRuntime script item: a request that fails",
    "Calls": "a DoorScriptRuntime script item: a request with these calls",
}

#: A model's final answer long enough to read as one (``DoorScriptRuntime``'s ``Stop``).
LONG_ANSWER = "I have looked at everything and I am confident in the result I found."



# ── the coding chain's session (``tests/chain_stub.py`` retired 2026-12-01) ──

class StubSession:
    """The surface `_ChainDriver` uses of an authoring session, and nothing else.

    Kept deliberately narrow: every attribute here is one the driver actually reads, so a driver
    that grows a new dependency fails loudly against this double instead of silently reading a
    ``Mock``'s auto-attribute.
    """

    stands_in_for = "auto_research.sandbox.merge_flow.AuthoringSession"
    test_api = ()

    def __init__(self, spec: Any, *, status: str, sha: str):
        self.tool_spec = spec
        self.initial_message = f"Brief for {spec.proposed_tool_name}"
        self.branch = "ai"
        self.last_commit_sha = sha if status == "committed" else None
        # `_authoring_result` reads these to explain a failure. Left as None, which is the
        # "lead concluded authoring without a mergeable tool" case — a test wanting a gate or
        # review rejection sets them on the returned session.
        self.last_gate = None
        self.last_review = None
        self.submits_used = 1
        self.submit_cap = 5
        self.connected = False
        self.closed = False
        self.driven: list[str] = []

    async def connect(self) -> None:
        self.connected = True

    async def drive(self, message: str) -> str:
        self.driven.append(message)
        return "stubbed coder turn"

    async def aclose(self) -> None:
        self.closed = True

    def pending_changes(self) -> bool:
        return False


# ── from tests/fixtures/store_records.py ──

class StoreRecordsStandIn:
    """A unit's view of the stores' records (``store.records.StoreRecords``), its servers stood in:
    ``held`` the object versions the store holds (a version outside it is refused as production's
    ``version_problem`` refuses it); the bracket records as read :attr:`read` when a backend set it
    (what its tool GET, as an access log shows it), else each pinned record argument (``given``, a
    store with no read record), and :attr:`wrote` (set by a backend that writes) as written; both are
    cleared after each call. ``brackets`` keeps what each bracket was handed."""

    stands_in_for = "auto_research.store.records.StoreRecords"
    test_api = ()

    stores: dict = {}

    def __init__(self, held: Iterable[Mapping[str, str]] | None = None) -> None:
        from tests.fixtures.store_records import RECORD

        self.held = [dict(record) for record in (held if held is not None else (RECORD,))]
        self.wrote: list[dict] = []
        self.read: list[dict] | None = None
        self.brackets: list[tuple[tuple[str, ...], list[dict]]] = []

    def _holds(self, record: Mapping[str, str]) -> dict | None:
        return next((r for r in self.held if all(r[k] == record.get(k) for k in ("store", "bucket", "key"))
                     and (record.get("version_id") in (None, r["version_id"]))), None)

    def current_version(self, store: str, bucket: str, key: str) -> str:
        """The version a record without one is pinned to; ``NoSuchRecord`` for an object the store does
        not hold, as production's view raises it."""
        from auto_research.provenance.inputs import NoSuchRecord

        found = self._holds({"store": store, "bucket": bucket, "key": key})
        if found is None:
            raise NoSuchRecord(f"{store} {bucket}/{key}")
        return found["version_id"]

    def version_problem(self, argument: str, record: Mapping[str, str]) -> str | None:
        if self._holds(record) is None:
            return (f"argument {argument}: store {record.get('store')!r} holds no version "
                    f"{record.get('version_id')!r} of {record.get('bucket')}/{record.get('key')}")
        return None

    def bracket(self, declared: Iterable[str], given: Iterable[Mapping[str, str]]):
        from auto_research.store.records import CallIO
        from tests.fixtures.store_records import store_object, store_read

        self.brackets.append((tuple(declared), [dict(g) for g in given]))
        handed = self.brackets[-1][1]

        @contextlib.asynccontextmanager
        async def window():
            io = CallIO()
            yield io
            io.reads.extend(store_read(record) for record in (handed if self.read is None else self.read))
            io.writes = [store_object(w, delete=bool(w.get("delete"))) for w in self.wrote]
            self.wrote, self.read = [], None

        return window()

    def stamp_flags(self, *args: Any, **kwargs: Any) -> list[str]:
        return []


# ── from tests/invariants/drivers.py ──

class ScriptedProvider:
    """The provider network of one seat: answers each ``ModelHandle.call`` with its script's next item.

    A script error is raised as :class:`ScriptError` and kept in ``errors``, so one raised in a task
    the test does not await (a resumed turn runs in the channel's) still fails the turn."""

    stands_in_for = "auto_research.models.providers.anthropic.AnthropicProvider"
    test_api = ('load',)

    def __init__(self) -> None:
        self.script: list[Any] = []
        self.sent: list[Sent] = []
        self.errors: list[ScriptError] = []
        self._calls = 0
        #: Where this seat's coding-link record forks go (the ``compactor=`` script; B5b).
        self.link_records: "ScriptedProvider | None" = None

    def load(self, script: Sequence[Any]) -> None:
        """The items the next calls are answered with, one per call."""
        if isinstance(script, (str, bytes)) or not isinstance(script, Sequence):
            raise _oracle().ScriptError(f"a script is a list of items, not {type(script).__name__}")
        self.script = list(script)

    async def call(self, messages, config, *, schema=None, tools=None, tool_choice="auto",
                   images=(), documents=(), cache_prefix=False) -> ModelResponse:
        if self.link_records is not None and getattr(schema, "__name__", "") == "LinkSummary":
            # The holder's fork for an open link's record at a compaction (a closed link has none
            # since 2026-12-02): answered by the compactor script, its text item read as the summary.
            answer = await self.link_records.call(messages, config, schema=schema, tools=tools,
                                                  tool_choice=tool_choice, cache_prefix=cache_prefix)
            return ModelResponse(stop="end_turn", parsed={"analysis": "", "summary": answer.content})
        await asyncio.sleep(0)  # a network call yields to the event loop; other seats run meanwhile
        self._calls += 1
        sent = _oracle().Sent(messages=list(messages), tools=[t["name"] for t in tools or ()],
                    tool_choice=tool_choice, images=list(images), documents=list(documents),
                    definitions=[dict(t) for t in tools or ()], schema=schema)
        self.sent.append(sent)
        try:
            if not self.script:
                raise _oracle().ScriptError(f"model call {self._calls} came past the end of the script")
            item = self.script.pop(0)
            if callable(item):
                try:
                    item = item(sent)
                    if inspect.isawaitable(item):
                        item = await item
                except Exception as exc:  # noqa: BLE001 - the test's own callable
                    raise _oracle().ScriptError(f"script item for model call {self._calls} raised {exc!r}") from exc
            return _oracle()._answer(item, self._calls)
        except _oracle().ScriptError as exc:
            self.errors.append(exc)
            raise


class ScriptedHuman:
    """The person at the human channel, the one thing faked on it: a ``human_handler`` answering each
    query with its script's next reply. A reply is a ``str``, a :class:`Reply`, or a callable of the
    ``HumanQuery`` returning one (or a coroutine function: a reply given later). A reply's files are saved into the query's ``reply_dir`` as a
    connector saves them; the runtime mints them (``hitl.attachments.mint_reply_attachments``).

    ``queries`` are the queries the human was sent. A query past the end of the script, or a callable
    reply that raises, is recorded in ``errors`` and raised as :class:`ScriptError` by the turn;
    production meets :class:`ActorScriptFailed` (the router's task calls the human).

    ``optional=True``: the run may close with replies unused (a cell whose target sends the human a
    query that today's code does not send); otherwise an unused reply is the test's error.

    ``notify(text)`` takes a notice, as the Telegram connector's does (the channel's mirror of
    seat-to-seat texts, the stop checklist); ``notices`` keeps them in order."""

    stands_in_for = "auto_research.hitl.telegram.TelegramHandler"
    test_api = ()

    def __init__(self, replies: Sequence[Any] = (), *, optional: bool = False) -> None:
        if isinstance(replies, (str, _oracle().Reply)) or not isinstance(replies, Sequence):
            raise _oracle().ScriptError(f"a human script is a list of replies, not {type(replies).__name__}")
        self.replies = list(replies)
        self.optional = optional
        self.queries: list[Any] = []
        self.notices: list[str] = []
        #: Everything the human was sent, in order: ``("query", HumanQuery)`` or ``("notice", text)``.
        self.received: list[tuple[str, Any]] = []
        self.errors: list[ScriptError] = []

    async def notify(self, text: str) -> None:
        self.notices.append(text)
        self.received.append(("notice", text))

    async def __call__(self, query: Any) -> Any:
        import mimetypes

        from auto_research.schemas import HumanAttachment, HumanResponse

        self.queries.append(query)
        self.received.append(("query", query))
        try:
            if not self.replies:
                raise _oracle().ScriptError(f"human query {len(self.queries)} came past the end of the human's script")
            item = self.replies.pop(0)
            if callable(item):
                try:
                    item = item(query)
                    if inspect.isawaitable(item):  # a reply the person gives later (a coroutine function)
                        item = await item
                except Exception as exc:  # noqa: BLE001 - the test's own callable
                    raise _oracle().ScriptError(f"human reply {len(self.queries)} raised {exc!r}") from exc
            reply = _oracle().Reply(item) if isinstance(item, str) else item
            if not isinstance(reply, _oracle().Reply):
                raise _oracle().ScriptError(f"human reply {len(self.queries)} is not a str or a Reply: {item!r}")
            if reply.files and query.reply_dir is None:
                raise _oracle().ScriptError(f"human reply {len(self.queries)} carries files, and its query names no reply_dir")
        except _oracle().ScriptError as exc:
            self.errors.append(exc)
            raise _oracle().ActorScriptFailed(str(exc)) from exc
        attachments = []
        for name, body in (reply.files or {}).items():
            path = Path(query.reply_dir) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(body, str):
                path.write_text(body, encoding="utf-8")
            else:
                path.write_bytes(body)
            mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
            attachments.append(HumanAttachment(path=path, filename=name, mime_type=mime))
        return HumanResponse(query_id=query.id, answer=reply.text, attachments=attachments)


class ScriptedCoderClient:
    """The Claude SDK client of one coding session (``sdk_client_factory``): the author process,
    outside the code under test. Each ``query`` applies the coder script's next edit to the session's
    working tree (``options.cwd``); the response narrates it."""

    stands_in_for = "claude_agent_sdk.ClaudeSDKClient"
    test_api = ()

    def __init__(self, options: Any, script: _CoderScript) -> None:
        self.worktree = Path(options.cwd)
        self.script = script
        self._said = ""
        self._in_turn = False

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    async def interrupt(self) -> None:
        return None

    async def query(self, message: str, session_id: str = "default") -> None:
        self.script.briefs.append(message)
        if self._in_turn:
            return  # a steer joins the turn in flight (``ClaudeSdkBackend.steer``); no new turn
        self._in_turn = True
        try:
            edit = self.script.next_edit(message, self.worktree)
        except BaseException:
            self._in_turn = False
            raise
        for rel, text in edit.items():
            path = self.worktree / rel
            if text is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
        self._said = f"Edited {', '.join(sorted(edit)) or 'nothing'}."

    async def receive_response(self):
        from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

        try:
            await asyncio.sleep(0)
            yield AssistantMessage(content=[TextBlock(text=self._said)], model="fake")
            yield ResultMessage(subtype="success", duration_ms=0, duration_api_ms=0, is_error=False,
                                num_turns=1, session_id="scripted", total_cost_usd=0.0)
        finally:
            self._in_turn = False


# ── from tests/runtimes.py ──

Respond = Callable[[list, list[dict]], Awaitable[Any]]


#: How the scripted runtime answers a call of a name it neither has nor finds on the door (an SDK's
#: own words, never the door's; ``native_tools`` given).
NO_SUCH_NATIVE = "Error: No such tool available: {name}"


class ScriptedRuntime:
    """One session (module docstring). ``unit``: the unit it runs for; ``respond``: the model."""

    stands_in_for = "auto_research.harness.runtime.Runtime"
    test_api = ()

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
        #: The driver's reads waiting in :meth:`next_event`; set at each change (:meth:`_settled`).
        self._getters = 0
        self._tick = asyncio.Event()
        #: The runtime is inside :meth:`_settled`, or in its own tool's post-hook check (see :attr:`held_by_driver`).
        self._in_settled = False
        self._in_check = False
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
        self._poke()  # a wait for the driver ends at the interrupt
        if self._call is not None and not self._call.done():
            self._call.cancel()

    async def next_event(self) -> Any:
        self._getters += 1
        self._poke()
        try:
            return await self._events.get()
        finally:
            self._getters -= 1
            self._poke()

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
        """Wait until the driver has read every event and is back waiting for the next
        (``claude_agent_sdk`` ``_settled``, which its pre-tool hook waits for), however long its
        handling of the events took; an interrupt ends the wait too (``_until`` releases on it).

        The limit: the wait sees the driver's read (:meth:`next_event`) and nothing else. A driver
        reacting to a wake (a door result's poke: the caps check, a grace steer) keeps its read
        pending, so it counts as waiting and this wait does not cover that reaction. What covers it
        here is production's own hold, which a runtime of this kind must honour as an SDK does: the
        door's ``result_held`` for a door result, ``SessionSpec.checked`` for the runtime's own
        tool's result; no fixed floor of passes (that is :class:`DoorScriptRuntime`'s,
        ``_REQUEST_PASSES``)."""
        if self.eager:
            await asyncio.sleep(0)
            return
        self._in_settled = True
        try:
            while True:
                tick = self._tick
                if self._ready():
                    return
                await tick.wait()
        finally:
            self._in_settled = False

    def _ready(self) -> bool:
        """The runtime may step on: stopped, or the queue empty and the driver back waiting."""
        return self._stop or (self._events.empty() and self._getters > 0)

    @property
    def held_by_driver(self) -> bool:
        """The runtime can go no further without the driver: it waits in :meth:`_settled` for a
        driver that has not read its events, or in its own tool's post-hook check
        (``SessionSpec.checked``), or its turn is over. A test slowing the driver reads it: the
        driver may go on once the runtime is held."""
        over = self._turn is not None and self._turn.done()
        return over or self._in_check or (self._in_settled and not self._ready())

    def _poke(self) -> None:
        tick, self._tick = self._tick, asyncio.Event()
        tick.set()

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
                        self._in_check = True
                        try:
                            await checked(call.id)
                        finally:
                            self._in_check = False
                parts.append(ToolResultPart(tool_call_id=call.id, name=call.name, content=text,
                                            is_error=error, **media))
                await self._settled()
            self.conversation.append(ToolResultMessage(results=parts))


# ── from tests/seats.py ──

class NoCallModel:
    """A seat's model that is never called: for a test whose seat is wired but takes no turn (the
    network lies outside the code under test). A call fails the test."""

    stands_in_for = "auto_research.models.types.ModelHandle"
    test_api = ()

    provider = "anthropic"
    model = "no-call"

    async def call(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("no model call is expected of this seat")


# ── from tests/test_hitl.py ──

class FakeTelegramBot:
    stands_in_for = "telegram.Bot"
    test_api = ()

    def __init__(self):
        self.sent = []
        self._id = 100

    async def send_message(self, *, chat_id, text, parse_mode=None, reply_markup=None,
                           disable_notification=None):
        # Shape-complete with the real bot: `reply_markup` is how an inline keyboard rides along,
        # and a fake that omitted it hid the button path from the suite entirely.
        self._id += 1
        self.sent.append({
            "chat_id": chat_id, "text": text, "parse_mode": parse_mode,
            "reply_markup": reply_markup,
        })
        return SimpleNamespace(message_id=self._id)

    async def set_my_commands(self, commands):
        self.menu = list(commands)


async def _tg_anoop(*a, **k):
    return None


class FakeTelegramApp:
    stands_in_for = "telegram.ext.Application"
    test_api = ()

    def __init__(self):
        self.bot = FakeTelegramBot()
        self.handlers = []
        self.updater = SimpleNamespace(start_polling=_tg_anoop, stop=_tg_anoop)

    def add_handler(self, h):
        self.handlers.append(h)

    async def initialize(self):
        pass

    async def start(self):
        pass

    async def stop(self):
        pass

    async def shutdown(self):
        pass


# ── from tests/test_librarian.py ──

class FakeStorage:
    stands_in_for = "auto_research.storage.database.Storage"
    test_api = ()

    def __init__(self):
        self.papers = []
        self.memories = []

    async def upsert_paper(self, paper):
        self.papers.append(paper)
        return len(self.papers)

    async def insert_memory(self, memory):
        self.memories.append(memory)
        return len(self.memories)


# ── from tests/test_merge_flow.py ──

class RecordingClaudeClient:
    """Minimal stand-in for ClaudeSDKClient — records the turns it is driven with."""

    stands_in_for = "claude_agent_sdk.ClaudeSDKClient"
    test_api = ()

    def __init__(self):
        self.queries: list[str] = []
        self.connected = False

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def query(self, message, session_id="default"):
        self.queries.append(message)

    async def receive_response(self):
        for _ in ():  # empty async generator — the author "does its work" silently
            yield _


class FakeLead:
    """The holder a coding session talks to (``build_authoring_session(lead=...)``), its side of the channel
    and nothing else: the coder's ``message(to="lead")`` posts to its inbox (E12) and wakes a pending wait;
    :meth:`questions` reads the coder's texts back. ``monitor``: the ledger its inbox is recorded on, as a
    wired unit's (``Unit.ensure_run_control``, R2c). Replaces three copies (``test_merge_flow._FakeLead``,
    ``test_live_coder_wait._LeadInbox``, ``test_live_snapshot_resume._ScriptedLead``), two of which kept
    ``clarify_for_author``, which production no longer calls (``merge_flow``, 2026-09-12)."""

    stands_in_for = "auto_research.units.unit.Unit"
    test_api = ("questions",)

    def __init__(self, monitor: Any = None, *, agent_key: str = "analyst_lead") -> None:
        from auto_research.run_control import RunControl

        self.agent_key = agent_key
        self.channel = None
        self.control = RunControl(ledger=monitor) if monitor is not None else RunControl()

    def ensure_run_control(self) -> Any:
        return self.control

    def questions(self) -> list[str]:
        """The texts the coder sent this lead, drained from its inbox."""
        return [e.text for e in self.control.drain_inbox(self.agent_key) if e.sender == "coder"]


class RecordingMonitor:
    """Captures monitor.record() calls for assertion (async-compatible)."""

    stands_in_for = "auto_research.monitor.RunMonitor"
    test_api = ('of',)

    def __init__(self):
        self.events: list[dict] = []

    async def record(self, team, event, *, level, summary, actor=None, data=None):
        self.events.append({"team": team, "event": event, "level": level, "data": data or {}})
        return None

    def of(self, name):
        return [e for e in self.events if e["event"] == name]


# ── from tests/test_env_reconcile_progress.py ──

class WholeEventMonitor:
    """The run monitor's interface, keeping each event whole (summary included)."""

    stands_in_for = "auto_research.monitor.RunMonitor"
    test_api = ('of',)

    def __init__(self):
        self.events: list[dict] = []

    async def record(self, team, event, *, level, summary, actor=None, data=None):
        self.events.append({"event": event, "level": level, "summary": summary, "data": data or {}})

    def of(self, name):
        return [e for e in self.events if e["event"] == name]


# ── from tests/test_coder_ci_run.py ──

class EventRecorder:
    stands_in_for = "auto_research.monitor.RunMonitor"
    test_api = ()

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    async def record(self, team, event, *, level, summary, actor="", data=None):  # noqa: ARG002
        self.events.append((event, data or {}))


# ── from tests/test_provider_containment.py ──

class BrokenProvider:
    """Raises the same exception on every call."""

    stands_in_for = "auto_research.models.providers.anthropic.AnthropicProvider"
    test_api = ()

    def __init__(self, exc: BaseException):
        self.exc = exc
        self.calls = 0

    async def call(self, messages, config, **kwargs):
        self.calls += 1
        raise self.exc


# ── from tests/test_report_authoring.py ──

class DefinitionsOnlyRegistry:
    stands_in_for = "auto_research.sandbox.registry.ToolkitRegistry"
    test_api = ()

    def tool_definitions(self):
        return []


# ── from tests/test_sandbox.py ──

class FakeSandbox:
    """Records dispatches; result dicts come from injectable callables. ``commit``: the toolkit commit
    its calls ran at, as a REPL stamps its boot commit (``PersistentSandbox.call_commit``); ``None``
    (default) leaves the attribute out, so the backend falls back to the toolkit's HEAD.
    ``mcp_client``: the unit's shell server as production wired it (``PersistentSandbox.mcp_client``);
    when given, shell calls go to it as the REPL forwards them, so only the toolkit tools are faked
    (a live cell whose tool's process lies outside the code under test); else ``mcp_fn`` answers."""

    stands_in_for = "auto_research.sandbox.persistent.PersistentSandbox"
    test_api = ()

    def __init__(self, *, mcp_fn=None, tool_fn=None, commit: str | None = None, mcp_client=None) -> None:
        if commit is not None:
            self.call_commit = commit
        self.is_alive = True
        self.mcp_client = mcp_client
        self.mcp_calls: list[tuple[str, dict]] = []
        self.tool_calls: list[tuple[str, str, dict]] = []
        self._mcp_fn = mcp_fn or (lambda kind, args: {"exit_code": 0, "stdout": "", "stderr": ""})
        self._tool_fn = tool_fn or (lambda module, fn, args: {"exit_code": 0, "stdout": "", "stderr": ""})

    async def call_mcp_tool(self, kind, args, *, timeout_s=None):
        self.mcp_calls.append((kind, dict(args)))
        if self.mcp_client is not None:
            return await self.mcp_client.call_tool(kind, args)
        return self._mcp_fn(kind, args)

    async def call_tool(self, module, fn, args, *, timeout_s=None, environment=None, toolkit=None):
        self.tool_calls.append((module, fn, dict(args)))
        return self._tool_fn(module, fn, args)


class FakeRegistry:
    """The toolkit registry over fake tools: ``known`` tool names (``mcp`` among them the builtin shell
    tools), each a manifest entry with ``schema`` as its arguments and ``returns`` as its roles. Every
    entry passes production's manifest checks at construction (``provenance.inputs.spec_problems``, and
    launch's rule that a tool declares ``returns``, preflight ``toolkit_returns``), so a fake tool is one
    production would load."""

    stands_in_for = "auto_research.sandbox.registry.ToolkitRegistry"
    test_api = ()

    #: The toolkit checkout every tool's receipt names (``ToolkitRegistry.root_of``); a test sets it.
    _root = None

    def __init__(self, known: set[str], mcp: set[str], schema: dict | None = None, *,
                 returns: Any = None, refused: bool = False) -> None:
        """``refused=True``: a tool production refuses, on purpose (a test of that refusal), served as
        given; otherwise a manifest production would refuse raises ``ValueError`` here, naming why."""
        self._known = set(known)
        self._mcp = set(mcp)
        self._schema = schema or {}
        self._returns = returns if returns is not None else {"$stdout": "measured"}
        problems = [problem for name in sorted(self._known - self._mcp)
                    for problem in manifest_problems(name, self.spec(name))]
        if problems and not refused:
            raise ValueError("a fake tool production would refuse: " + "; ".join(problems))

    def root_of(self, tool_name): return self._root

    def is_known(self, tool_name): return tool_name in self._known
    def is_mcp(self, kind): return kind in self._mcp
    def spec(self, tool_name): return {"module": "mod", "fn": "fn", "description": "d", "args_schema": self._schema,
                               "returns": self._returns}
    def tool_catalogue(self): return "(catalogue)"
    def kind_for_function(self, function_name): return function_name
    def tool_definitions(self):
        # As the real registry declares them: a toolkit tool its schema's arguments plus `env`;
        # the builtin shell `bash_exec(command, cwd, timeout_s)`.
        shell = {"command": {"type": "string"}, "cwd": {"type": "string"}, "timeout_s": {"type": "integer"}}
        return [{"name": k, "description": "d", "input_schema": {"type": "object", "properties": (
            shell if k in self._mcp else {**(self._schema.get("properties") or {}), "env": {"type": "string"}})}}
            for k in self._known]


# ── from tests/test_session_history.py ──

def _report_args(summary):
    return {"content": f"# summary\n{summary}\n# status\nsucceeded\n# findings\n- the fit converged\n"}


class FitReportModel:
    """Per turn: run the fit (a big output), write the report, end. Keeps what each call got."""

    stands_in_for = "auto_research.models.types.ModelHandle"
    test_api = ()

    def __init__(self, extra_first=()):
        self.config = SimpleNamespace(model="fake")
        self.sent: list[list] = []
        self.forks: list[list] = []
        self.turn_calls = 0
        self.extra_first = list(extra_first)

    async def call(self, messages, *, schema=None, tools=None, tool_choice="auto", images=(),
                   documents=(), cache_prefix=False, viewers=()):
        if schema is not None:  # the seat's compaction fork (B5b), kept apart from its turns
            self.forks.append(list(messages))
            return ModelResponse(parsed={
                "analysis": "a", "done": "Ran the fit and filed the report.", "open_items": "None",
                "current_work": "None", "next_steps": "None", "trajectory": "None",
                "needed": [], "paper_digests": []})
        self.sent.append(list(messages))
        if self.extra_first:
            return self.extra_first.pop(0)
        step = self.turn_calls % 3
        self.turn_calls += 1
        n = self.turn_calls
        if step == 0:
            return ModelResponse(tool_calls=[ToolCall(id=f"fit{n}", name="tk_fit",
                                                      arguments={"model": "tbabs*po"})])
        if step == 1:
            return ModelResponse(tool_calls=[ToolCall(id=f"er{n}", name="write_report",
                                                      arguments=_report_args("the fit is done"))])
        return ModelResponse(tool_calls=[ToolCall(id=f"te{n}", name="turn_end", arguments={})])


# ── from tests/test_spawn.py ──

class NeverBriefedUnit:
    """The starting librarian: wired, never briefed by these runs."""

    stands_in_for = "auto_research.units.unit.Unit"
    test_api = ()

    last_receipts: dict = {}

    async def run_brief(self, brief, **_):
        raise AssertionError("never briefed")


class DoneConnector:
    """The human channel: takes the run's commands (as Telegram does) and answers the report "done"."""

    stands_in_for = "auto_research.hitl.telegram.TelegramHandler"
    test_api = ()

    def __init__(self) -> None:
        self.context = None

    async def __call__(self, query):
        from auto_research.schemas.hitl import HumanResponse

        return HumanResponse(query_id=query.id, answer="done")

    def attach_commands(self, ctx) -> None:
        self.context = ctx


class CommandsConnector:
    """A human channel that takes the run's commands (as Telegram does) and is never asked."""

    stands_in_for = "auto_research.hitl.telegram.TelegramHandler"
    test_api = ()

    def __init__(self) -> None:
        self.context = None

    async def __call__(self, query):
        raise AssertionError("never asked")

    def attach_commands(self, ctx) -> None:
        self.context = ctx


# ── from tests/test_unit_runtime_claude.py ──

#: The SDK reader's own bound on one line from the CLI when no ``max_buffer_size`` is set.
SDK_DEFAULT_BUFFER = 1024 * 1024


#: What the CLI records for a call an interrupt cut short (measured, ``logs/dev/ac/probe_fix2_a.log``).
REJECTED = "The user doesn't want to proceed with this tool use. The tool use was rejected."


class FakeClaudeCli(Transport):
    """The Claude CLI's side of the SDK's stream protocol (module docstring). ``log`` records what
    it did in order: ``("pre", id)`` a ``PreToolUse`` hook answered, ``("mcp", name)`` a door call over
    MCP, ``("native", name)``, ``("echo", text)``, ``("stop_hook", decision)``, ``("result", subtype)``,
    ``("interrupt",)``."""

    stands_in_for = "claude_agent_sdk._internal.transport.Transport"
    test_api = ()

    def __init__(self, unit: Any, *, native: Any = None, error_status: int | None = None,
                 refuse_login: str | None = None, refuse_at: int = 1, refuse_status: Any = "api",
                 refuse_resume: bool = False) -> None:
        self.unit = unit
        self.runtime: Any = None
        self.native = native or (lambda name, args: f"{name}: done")
        self.error_status = error_status
        #: ``rate_limit`` or ``authentication_failed``: every turn of a process started with the login
        #: (``CLAUDE_CODE_OAUTH_TOKEN`` in its env) ends refused, as the CLI ends one (row AUTH).
        self.refuse_login = refuse_login
        #: The request of a login process that is refused (1: its first; 2: the one after its first
        #: request's calls ran), and the status its error result carries (``"api"``: the API's, 429 or
        #: 401; ``None``: none, the refusal named by the assistant message's ``error`` alone).
        self.refuse_at, self.refuse_status = refuse_at, refuse_status
        #: A process asked to resume a session fails to start (a session the CLI cannot reopen).
        self.refuse_resume = refuse_resume
        self._requests_here = 0  # requests this process made
        self.envs: list[dict] = []  # each process's ``options.env``, in start order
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
        self._mcp_ready = False
        self.options: Any = None
        self.cost = 0.0

    # -- the transport --

    async def connect(self) -> None:
        resume = getattr(self.options, "resume", None)
        if resume and self.refuse_resume:
            raise RuntimeError(f"No conversation found with session ID: {resume}")
        self.envs.append(dict(getattr(self.options, "env", None) or {}))
        self._requests_here = 0
        if self._task is not None and not resume:
            self.conversation = []  # a new session: no conversation of the last process's
        if self._task is not None:
            # A later process of the session (a resume, a failover): its own stream, hooks, MCP
            # handshake and cumulative cost, as a new CLI process has; the conversation is the
            # session's (``resume`` reopens it).
            self._out, self._pending, self._inputs = asyncio.Queue(), {}, []
            self._wake, self._hooks, self._interrupt = asyncio.Event(), {}, False
            self._mcp_ready, self.cost = False, 0.0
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
        from claude_agent_sdk._errors import CLIJSONDecodeError as SDKJSONDecodeError

        limit = getattr(self.options, "max_buffer_size", None) or SDK_DEFAULT_BUFFER
        while True:
            item = await self._out.get()
            if item is None:
                return
            # The SDK's reader bounds each line the CLI writes (``max_buffer_size``, default 1 MB).
            line = len(json.dumps(item))
            if line > limit:
                raise SDKJSONDecodeError(f"JSON message exceeded maximum buffer size of {limit} bytes",
                                         ValueError(f"Buffer size {line} exceeds limit {limit}"))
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
        if not self._mcp_ready:  # the CLI's MCP handshake, once per process, before any call
            self._mcp_ready = True
            await self._mcp("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                           "clientInfo": {"name": "claude-code", "version": "fake"}})
            await self._ask({"subtype": "mcp_message", "server_name": "guard", "message": {
                "jsonrpc": "2.0", "method": "notifications/initialized"}})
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

    async def _refused(self) -> None:
        """The subscription refusing the request, as the CLI reports it: a ``rate_limit_event``
        ``rejected`` (usage limit), the API error as an assistant message carrying ``error``, then an
        error result with the API's status."""
        import time

        limited = self.refuse_login == "rate_limit"
        self.log.append(("refused", self.refuse_login))
        if limited:
            self._put({"type": "rate_limit_event", "rate_limit_info": {
                "status": "rejected", "resetsAt": int(time.time()) + 3600, "rateLimitType": "five_hour"}})
        text = "You've hit your session limit" if limited else "Failed to authenticate: OAuth token revoked"
        self._put({"type": "assistant", "error": self.refuse_login, "message": {
            "id": f"msg_{next(self._ids)}", "model": "fake", "content": [{"type": "text", "text": text}]}})
        status = (429 if limited else 401) if self.refuse_status == "api" else self.refuse_status
        await self._end("success", is_error=True, status=status)

    async def _calls(self, calls: list) -> tuple[list, str | None]:
        """Run one response's calls in order, each between its PreToolUse and PostToolUse hooks, as
        the CLI does; ``(results, how the turn ends here or None)``. An interrupt that lands while a
        call runs records that call as rejected and ends the turn (``error_during_execution``); the
        PostToolUse hook answers before the call's result streams, and ``continue: false`` ends the
        turn after the result is recorded (``success``), all as measured
        (``logs/dev/ac/probe_fix2_{a,b}.log``)."""
        parts = []
        for call in calls:
            echoed: Any = None
            response: Any = None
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
                echoed = result["content"]  # the CLI writes the result back whole, images included
            else:
                self.log.append(("native", call.name))
                answer = self.native(call.name, dict(call.arguments))
                # A structured answer is the tool's response, as the CLI's own tools give it (a paged
                # Read's ``parts``); its text is that response as JSON.
                response, text, error = answer, (answer if isinstance(answer, str) else json.dumps(answer)), False
            if self._interrupt:  # the interrupt landed while the call ran
                text, error = REJECTED, True
            post: dict = {}
            if not denied and not self._interrupt:  # the hook answers before the result streams
                post = await self._hook("PostToolUse", {"tool_name": name, "tool_input": dict(call.arguments),
                                                        "tool_response": response if response is not None
                                                        else text}, tool_use_id=call.id)
            self._put({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": call.id, "content": echoed if echoed and not
                 self._interrupt else text, "is_error": error}]}})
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
            self._requests_here += 1
            if self.refuse_login and self._requests_here >= self.refuse_at \
                    and (self.envs[-1] if self.envs else {}).get("CLAUDE_CODE_OAUTH_TOKEN"):
                return await self._refused()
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


# ── from tests/test_guard_tool_wrapper.py ──

class FakeToolBackend:
    """An execution backend with no provider code: a toolkit tool whose manifest declares a path, a
    parameter, data and an output folder; ``run`` returns what the tool would return."""

    stands_in_for = "auto_research.guard.receipts.ToolBackend"
    test_api = ()

    MANIFEST = {"type": "object", "properties": {
        "csv_path": {"kind": "path", "type": "string"},
        "ratios": {"kind": "data", "type": "array"},
        "threshold": {"kind": "parameter", "type": "number", "default": 1.0},
        "out_dir": {"kind": "output", "shape": "folder", "type": "string"},
        "src": {"kind": "record", "type": "object"},
    }}

    def __init__(self, *, route_error: str | None = None, fence: bool = False, writes: tuple = (),
                 untested: bool = False, returns: Any = None, manifest: dict | None = None,
                 refused: bool = False) -> None:
        self.calls: list = []
        self.route_error, self.fence, self.writes, self.untested = route_error, fence, writes, untested
        self.returns, self.manifest = returns, manifest or self.MANIFEST
        from auto_research.provenance.inputs import spec_problems

        # Its manifest as launch would read it (arguments, stores, roles): a fake tool production would
        # refuse is refused here. ``returns=None`` (a receipt read by value, minted before row VB) is the
        # one shape launch refuses that these tests keep on purpose.
        # ``refused=True``: a manifest production refuses, on purpose (a test of that refusal).
        problems = spec_problems("research_toolkit.pkg.tool", {
            "args_schema": self.manifest, "returns": returns,
            **({"writes": list(writes), "algorithm_version": "1"} if writes else {})})
        if problems and not refused:
            raise ValueError("a fake tool production would refuse: " + "; ".join(problems))

    def tool_entry(self, name):
        from auto_research.guard.inputs import ToolEntry

        if name == "absent":
            return ToolEntry(producer="research_toolkit.pkg.absent", known=False)
        return ToolEntry(producer=f"research_toolkit.pkg.{name}", schema=self.manifest, module="pkg.lib",
                         fn=name, writes=self.writes, returns=self.returns)

    def refused(self, entry, arguments):
        from auto_research.harness.tools import ToolOutcome

        return ToolOutcome(text="outside the reach", is_error=True) if self.fence else None

    async def shell_environment(self):
        return None, None

    async def route(self, entry, args):
        return ("elsewhere" if self.untested else None), self.route_error, self.untested

    async def run(self, call):
        self.calls.append(call)
        if "out_dir" not in call.sent:  # a manifest without the output folder: a listing, no products
            return {"exit_code": 0, "stdout": "made", "ratios": [0.25, 0.5]}
        table = Path(call.sent["out_dir"]) / "table.csv"
        table.write_text("a,b\n1,2\n", encoding="utf-8")
        return {"exit_code": 0, "stdout": "made", "ratios": [0.25, 0.5],
                "products": [{"path": str(table), "caption": "The table"}]}

    async def stamps(self, entry, ran):
        from auto_research.guard.receipts import Stamps

        return Stamps(env="e" * 64 if self.untested else None, env_default=True, commit=RECORDED_COMMIT,
                      environment="ar-other" if self.untested else None)

    def finish(self, call, raw, figures, exit_code, elapsed):
        from auto_research.guard.receipts import Finish

        return Finish(prefix="", suffix="", result=None)


# ── from tests/test_connector_close.py ──

class ClosingConnector:
    stands_in_for = "auto_research.hitl.telegram.TelegramHandler"
    test_api = ()

    def __init__(self):
        self.closed = 0
        self.queries = []

    async def __call__(self, query):
        from auto_research.schemas import HumanResponse

        self.queries.append(query)
        return HumanResponse(query_id=query.id, answer="done")

    async def aclose(self):
        self.closed += 1


# ── from tests/test_harness_loop.py ──

class RecordingLoopHost:
    stands_in_for = "auto_research.harness.loop.LoopHost"
    test_api = ('kinds', 'named')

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


# ── from tests/test_pipeline_contract.py ──

TEXT = "the change is in the tree"

#: The ids the vendor gives the two tool calls of a turn whose program has ``tool_calls`` set.
TOOL_IDS = ("call_1", "call_2")


class CoderProgram:
    """The vendor program, scripted: a turn answers :data:`TEXT` once ``release`` is set, and
    reports its spend."""

    def __init__(self, text: str = TEXT, *, spend: bool = True) -> None:
        #: What each turn answers.
        self.text = text
        #: Whether a turn reports spend (a contract test's metering); a live cell's fake books none.
        self.spend = spend
        self.starts = 0
        self.stops = 0
        self.sent: list[str] = []
        self.steered: list[str] = []
        self.release = threading.Event()
        self.configs: list[Any] = []
        #: The vendor's error text for a failed turn (no reply text then); ``None`` for a turn that works.
        self.fail: str | None = None
        #: Why the program does not come up (its bring-up raises this); ``None`` when it does.
        self.refuse_start: str | None = None
        #: Set to hold the program's bring-up until released (a stop landing during a start).
        self.hold_start: threading.Event | None = None
        #: Set once a backend reads the reply of a turn it sent (the turn is in flight on its side too).
        self.reading = threading.Event()
        #: The bring-up, each interrupt of a turn in flight (``"interrupted"``) and the close, in order.
        self.log: list[str] = []
        #: Set for a turn that makes two tool calls, the first left unanswered (an interrupted call):
        #: the vendor's call ids are :data:`TOOL_IDS`; only the second call is answered.
        self.tool_calls = False

    def bring_up(self) -> None:
        """The program coming up: held while :attr:`hold_start` is unset, then counted."""
        if self.refuse_start is not None:
            raise OSError(self.refuse_start)
        self.log.append("starting")
        if self.hold_start is not None:
            self.hold_start.wait(10)
        self.starts += 1
        self.log.append("started")


class ProgramClaudeClient:
    """``ClaudeSDKClient``'s four methods over a :class:`CoderProgram`."""

    stands_in_for = "claude_agent_sdk.ClaudeSDKClient"
    test_api = ()

    def __init__(self, program: CoderProgram, options: Any) -> None:
        self.program = program
        program.configs.append(options)
        self.in_turn = False

    async def connect(self) -> None:
        await asyncio.to_thread(self.program.bring_up)

    async def query(self, message: str) -> None:
        if self.in_turn:
            self.program.steered.append(message)
        else:
            self.in_turn = True
            self.program.sent.append(message)

    async def receive_response(self):
        from claude_agent_sdk import (
            AssistantMessage, ResultMessage, TextBlock, ToolResultBlock, ToolUseBlock, UserMessage,
        )

        self.program.reading.set()
        while not self.program.release.is_set() and self.in_turn:
            await asyncio.sleep(0.005)
        failure = self.program.fail
        if self.program.tool_calls and self.in_turn:  # two calls; the result of the second only
            yield AssistantMessage(content=[ToolUseBlock(id=i, name="Bash", input={"command": f"run {i}"})
                                            for i in TOOL_IDS], model="m")
            yield UserMessage(content=[ToolResultBlock(tool_use_id=TOOL_IDS[1], content=f"out of {TOOL_IDS[1]}",
                                                       is_error=False)])
        if failure is None and self.in_turn:
            yield AssistantMessage(content=[TextBlock(text=self.program.text)], model="m")
        self.in_turn = False
        yield ResultMessage(subtype="error_during_execution" if failure else "success", duration_ms=1,
                            duration_api_ms=1, is_error=failure is not None, num_turns=1,
                            session_id=f"s{self.program.starts}", result=failure,
                            total_cost_usd=0.25 * len(self.program.sent) if self.program.spend else 0.0)

    async def interrupt(self) -> None:
        """The CLI ends the turn in flight (its interrupt control request)."""
        if self.in_turn:
            self.program.log.append("interrupted")
            self.in_turn = False

    async def disconnect(self) -> None:
        self.program.stops += 1
        self.program.log.append("stopped")


class ProgramCodexClient:
    """The ``openai_codex.client.CodexClient`` methods the backend calls, over a :class:`CoderProgram`."""

    stands_in_for = "openai_codex.client.CodexClient"
    test_api = ()

    def __init__(self, program: CoderProgram, config: Any) -> None:
        self.program = program
        program.configs.append(config)
        self.turns: dict[str, queue.Queue] = {}
        self.raw_events = False  # the thread's ``experimentalRawEvents``: Codex sends raw events only then

    def start(self) -> None:
        self.program.bring_up()

    def initialize(self) -> None:
        return None

    def account_login_start(self, _params: Any) -> Any:
        return SimpleNamespace(login_id="l1")

    def thread_start(self, params: Any) -> Any:
        self.raw_events = bool(dict(params or {}).get("experimentalRawEvents"))
        return SimpleNamespace(thread=SimpleNamespace(id=f"thread-{self.program.starts}"))

    def turn_start(self, _thread_id: str, message: str) -> Any:
        self.program.sent.append(message)
        return SimpleNamespace(turn=SimpleNamespace(id=f"turn-{len(self.program.sent)}"))

    def register_turn_notifications(self, turn_id: str) -> None:
        notes: queue.Queue = queue.Queue()
        self.turns[turn_id] = notes

        def feed() -> None:
            self.program.release.wait()
            failure = self.program.fail
            if self.program.tool_calls:  # two shell items; the first ended with no output (interrupted)
                for item_id, output in zip(TOOL_IDS, (None, f"out of {TOOL_IDS[1]}")):
                    notes.put(SimpleNamespace(method="item/completed", payload=SimpleNamespace(
                        item=SimpleNamespace(type="commandExecution", id=item_id, command=f"run {item_id}",
                                             exit_code=None if output is None else 0,
                                             aggregated_output=output))))
            if failure is None:
                notes.put(SimpleNamespace(method="item/completed", payload=SimpleNamespace(
                    item=SimpleNamespace(type="agentMessage", text=self.program.text))))
            spent = {"input_tokens": 1000 if self.program.spend else 0,
                     "output_tokens": 100 if self.program.spend else 0}
            if self.raw_events:  # the response's end, OpenAI's usage verbatim (as Codex 0.171 sends it)
                notes.put(SimpleNamespace(method="rawResponse/completed", payload=SimpleNamespace(params={
                    "responseId": "r1", "usage": {"inputTokens": spent["input_tokens"],
                                                  "outputTokens": spent["output_tokens"]},
                    "usageMetadata": {"amount": None, "metadata": {
                        **spent, "input_tokens_details": {"cached_tokens": 0}}}})))
            # The thread's snapshot, which Codex also sends after a compaction or a usage-limit error.
            notes.put(SimpleNamespace(method="thread/tokenUsage/updated", payload=SimpleNamespace(
                token_usage=SimpleNamespace(last=SimpleNamespace(
                    input_tokens=spent["input_tokens"], cached_input_tokens=0,
                    output_tokens=spent["output_tokens"])))))
            notes.put(SimpleNamespace(method="turn/completed", payload=SimpleNamespace(
                turn=SimpleNamespace(status="failed" if failure else "completed", error=failure))))

        threading.Thread(target=feed, daemon=True).start()

    def next_turn_notification(self, turn_id: str) -> Any:
        self.program.reading.set()
        note = self.turns[turn_id].get()
        if isinstance(note, BaseException):
            raise note
        return note

    def turn_interrupt(self, _thread_id: str, turn_id: str) -> Any:
        """The app-server ends the turn: its ``turn/completed``, status ``interrupted``."""
        self.program.log.append("interrupted")
        notes = self.turns.get(turn_id)
        if notes is not None:
            notes.put(SimpleNamespace(method="turn/completed", payload=SimpleNamespace(
                turn=SimpleNamespace(status="interrupted", error=None))))
        return SimpleNamespace()

    def unregister_turn_notifications(self, turn_id: str) -> None:
        self.turns.pop(turn_id, None)

    def turn_steer(self, _thread_id: str, _turn_id: str, message: str) -> None:
        self.program.steered.append(message)

    def close(self) -> None:
        self.program.stops += 1
        self.program.log.append("stopped")
        for notes in self.turns.values():
            notes.put(RuntimeError("closed"))


# ── the human edge of the reviewer cells (``test_live_blue_reviewer``, ``test_live_blue_reviewer_only``) ──

class ReportHuman:
    """The person at the root's human edge: each report is answered from ``script`` (the last item
    repeats: ``("done",)`` ends the run on its first report); a quick text from a seat
    (``message(to="human")``) is answered "Noted." and consumes nothing; ``notify`` keeps the notice."""

    stands_in_for = "auto_research.hitl.telegram.TelegramHandler"
    test_api = ()

    def __init__(self, script: Sequence[str] = ("done",)) -> None:
        self.script = tuple(script)
        self.reports: list[Any] = []
        self.texts: list[Any] = []

    async def notify(self, text: str) -> None:
        self.texts.append(text)

    async def __call__(self, query: Any) -> Any:
        from auto_research.schemas.hitl import HumanResponse

        if query.kind != "report":
            self.texts.append(query)
            return HumanResponse(query_id=query.id, answer="Noted.")
        self.reports.append(query)
        return HumanResponse(query_id=query.id, answer=self.script[min(len(self.reports), len(self.script)) - 1])




# ── from tests/test_live_coder_concurrency.py ──

class BackendEventLedger:
    """Collects the events the backend records, so a refusal is read rather than inferred."""

    stands_in_for = "auto_research.monitor.RunMonitor"
    test_api = ('named',)

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    async def record(self, actor: str, event: str, **kwargs: Any) -> None:
        self.events.append((event, kwargs.get("data") or {}))

    def named(self, needle: str) -> list[dict]:
        return [data for event, data in self.events if needle in event]


# ── from tests/test_live_coder_matrix.py ──

class StreamMonitor:
    """Records what a backend streams, which is the contract under test."""

    stands_in_for = "auto_research.monitor.RunMonitor"
    test_api = ('names', 'texts')

    def __init__(self) -> None:
        self.events: list[dict] = []

    async def record(self, team, event, *, level, summary, actor="", data=None):
        self.events.append({"event": event, "summary": summary, "data": data or {}})

    def names(self) -> list[str]:
        return [row["event"] for row in self.events]

    def texts(self) -> str:
        """Everything the coder said or saw, for boundary assertions."""
        parts: list[str] = []
        for row in self.events:
            data = row["data"]
            for key in ("text", "input", "answer", "message"):
                value = data.get(key)
                if isinstance(value, str):
                    parts.append(value)
            parts.append(row["summary"])
        return "\n".join(parts)


# ── from tests/test_live_injection_race.py ──

class RecordingHandle:
    """Wraps the real handle and keeps every request array we built, in order."""

    stands_in_for = "auto_research.models.types.ModelHandle"
    test_api = ()

    def __init__(self, handle):
        self._handle = handle
        self.config = getattr(handle, "config", None)
        self.sent: list[list] = []
        self.responses: list = []

    async def call(self, messages, **kwargs):
        self.sent.append(list(messages))
        response = await self._handle.call(messages, **kwargs)
        self.responses.append(response)
        return response


class RefusingSandbox:
    """A sandbox that refuses to execute, honestly, instead of being ``None``.

    The stimulus asks the model not to run a toolkit tool and a model may do it anyway — one did,
    and `sandbox=None` turned that into an `AttributeError` that read as a harness defect. The
    search is what this cell needs; executing what it finds is not, and a refusal the model can
    read keeps the loop going instead of crashing it.
    """

    stands_in_for = "auto_research.sandbox.persistent.PersistentSandbox"
    test_api = ()

    async def call_tool(self, module, fn, args, *, timeout_s=None, environment=None, toolkit=None):
        return {
            "stdout": "",
            "stderr": (
                f"{fn} is not available in this probe (no analysis environment is attached). "
                "You have what you need from the search itself — answer from that."
            ),
            "exit_code": 1,
            "figures": [],
        }


# ── from tests/test_live_seat_probe.py ──

class RequestRecordingHandle:
    """Forwards to a real handle and records what each request carried.

    The attachment checks have to be about the **request**: a test reading only the response cannot
    see a parameter silently dropped. The guard runs below here, so a call that returns at all is
    one the guard accepted.
    """

    stands_in_for = "auto_research.models.types.ModelHandle"
    test_api = ()

    def __init__(self, handle: Any) -> None:
        self._handle = handle
        self.config = getattr(handle, "config", None)
        self.role = getattr(handle, "role", "")
        self.requests: list[dict] = []

    async def call(self, messages, **kwargs):
        self.requests.append(
            {
                "images": len(kwargs.get("images") or ()),
                "documents": len(kwargs.get("documents") or ()),
                "messages": len(messages),
                "tools": [t["name"] for t in (kwargs.get("tools") or [])],
                "schema": getattr(kwargs.get("schema"), "__name__", None),
            }
        )
        return await self._handle.call(messages, **kwargs)


# ── from tests/test_live_blue_librarian_paths.py ──

class LocalSource:
    """A literature source answering from the local papers (or failing, for the shapes that need it)."""

    stands_in_for = "auto_research.sources.base.QuerySource"
    test_api = ()

    def __init__(self, name, hits, error=None):
        self.name, self.hits, self.error = name, hits, error

    async def search(self, query, *, limit=10):
        if self.error is not None:
            raise self.error
        return list(self.hits)[:limit]


class LocalWeb(LocalSource):
    """The web source: searchable, and fetchable as ``page`` (a page extract)."""

    stands_in_for = "auto_research.sources.web_source.WebSource"
    test_api = ()

    def __init__(self, name, hits, error=None, *, page: str = ""):
        super().__init__(name, hits, error)
        self.page = page

    async def fetch(self, url, *, depth="advanced"):
        if self.error is not None:
            raise self.error
        return self.page


#: What the fake coder of a live coordinator cell answers each turn (:func:`fake_coder`): a fact, never a
#: hint of what the coordinator should do (the cell measures what it does).
IDLE_CODER_TEXT = "No change was made to the working tree."


def fake_coder(monkeypatch: Any, text: str = IDLE_CODER_TEXT) -> CoderProgram:
    """The coding pipeline's author process faked at its vendor SDK client, for whichever runtime the
    run's coder member names (rulings 2026-12-01, F2 and F4): Claude's client
    (``merge_flow._default_sdk_client_factory``, the oracle's seam) and Codex's app-server client
    (``openai_codex.client.CodexClient``, for the coder's backend only). Each turn answers ``text``, edits
    nothing and books no spend, so production's
    own session, submit and link close run around it (``tests/chain_stub.py``'s stub session, which held
    a commit from its start, retired). Returns the program, whose ``sent`` holds every brief."""
    import openai_codex.client

    from auto_research.sandbox import merge_flow

    from auto_research.sandbox.coder.codex_sdk import CodexBackend

    program = CoderProgram(text, spend=False)
    program.release.set()
    real_codex = openai_codex.client.CodexClient

    def codex_client(config: Any, approval_handler: Any) -> Any:
        # The coder's app-server only (its approval handler is its backend's): a unit running on the
        # openai-codex runtime builds the real client, as it would in a run.
        if isinstance(getattr(approval_handler, "__self__", None), CodexBackend):
            return ProgramCodexClient(program, config)
        return real_codex(config=config, approval_handler=approval_handler)

    monkeypatch.setattr(merge_flow, "_default_sdk_client_factory",
                        lambda options: ProgramClaudeClient(program, options))
    monkeypatch.setattr(openai_codex.client, "CodexClient", codex_client)
    return program




# ── from tests/test_harness_driven.py ──

@dataclass
class Stop:
    """A request with no tool call, then the runtime's stop."""

    stop: str = "end_turn"
    content: str = LONG_ANSWER
    sample: bool = True


@dataclass
class Fail:
    cause: BaseException
    provider: str | None = None


@dataclass
class Calls:
    """One request with these calls (``(name, arguments)``; a name the door does not serve is the
    runtime's own tool); ``sample`` emits ``TextSampled`` for every pending steer before it."""

    calls: list[tuple[str, dict]] = field(default_factory=list)
    sample: bool = True
    #: The door calls run together, as a runtime runs read-only tools in parallel.
    parallel: bool = False


#: Loop passes a request or a tool run of :class:`DoorScriptRuntime` takes before it waits for the driver:
#: its request latency, and the time the driver has to act on a wake (a door result's poke: the caps
#: check, a grace steer), which its wait for the driver's read does not see (the driver keeps that
#: read pending while it reacts). A reaction longer than this many passes is not covered.
_REQUEST_PASSES = 50


class DoorScriptRuntime:
    """An agent runtime over a script of requests: each request's door calls go to the door, its
    own tools answer in place; one SDK turn per ``send``; ``interrupt`` stops it between steps."""

    stands_in_for = "auto_research.harness.runtime.Runtime"
    test_api = ()

    name = "stub"

    def __init__(self, script: list[Any], door: _Door, *, stop_hook: bool = False,
                 keeps_unsampled: bool = False, eager: bool = False) -> None:
        self.script, self.door = list(script), door
        self.stop_hook, self.keeps_unsampled, self.eager = stop_hook, keeps_unsampled, eager
        self.events: asyncio.Queue = asyncio.Queue()
        self.sent: list[str] = []
        self.steers: list[str] = []
        self.requests = 0
        self.interrupts = 0
        self.on_stop = None
        self._turn: asyncio.Task | None = None
        self._stop = False
        self._unsampled: list[str] = []
        #: The driver's reads waiting in :meth:`next_event`; set at each change (:meth:`_settle`).
        self._getters = 0
        self._tick = asyncio.Event()

    async def send(self, message: ModelMessage) -> None:
        self.sent.append(message.content)
        self._stop = False
        self._turn = asyncio.ensure_future(self._run())

    async def steer(self, text: str, *, figures=()) -> str | None:
        if self._turn is None or self._turn.done():
            return None
        self.steers.append(text)
        token = f"s{len(self.steers)}"
        self._unsampled.append(token)
        return token

    async def interrupt(self) -> None:
        if self._turn is None or self._turn.done():
            return  # no turn running: nothing happens, nothing is emitted
        self.interrupts += 1
        self._stop = True
        self._poke()  # a wait for the driver ends at the interrupt

    async def next_event(self):
        self._getters += 1
        self._poke()
        try:
            return await self.events.get()
        finally:
            self._getters -= 1
            self._poke()

    async def _settle(self) -> None:
        # An SDK's request and a tool's run take time (``_REQUEST_PASSES`` loop passes, in which the
        # driver acts on a poke or a wake: that reaction is covered by this floor alone, the wait
        # below sees only the driver's read); then the runtime steps on only once the driver has
        # read every event and is back waiting for the next (``claude_agent_sdk`` ``_settled``,
        # which its pre-tool hook waits for), however long its handling of the events took, or
        # once it is interrupted (``_until`` releases on it). An eager runtime takes its next step
        # at once (the Claude CLI starts the next request as soon as a result is back).
        if self.eager:
            return
        for _ in range(_REQUEST_PASSES):
            await asyncio.sleep(0)
        while True:
            tick = self._tick
            if self._stop or (self.events.empty() and self._getters > 0):
                return
            await tick.wait()

    def _poke(self) -> None:
        tick, self._tick = self._tick, asyncio.Event()
        tick.set()

    async def _run(self) -> None:
        while True:
            await self._settle()
            if self._stop:
                self.events.put_nowait(Stopped(stop="end_turn", interrupted=True))
                return
            if not self.script:  # the test's script ran out: the turn fails loudly, never hangs
                if self.eager:  # an eager runtime past its acceptance simply stops
                    self.events.put_nowait(Stopped(stop="end_turn"))
                else:
                    self.events.put_nowait(Failed(AssertionError("the runtime's script ran out")))
                return
            item = self.script.pop(0)
            if isinstance(item, Fail):
                self.events.put_nowait(Failed(item.cause, item.provider))
                return
            sample = item.sample
            if sample:
                for token in self._unsampled:
                    self.events.put_nowait(TextSampled(token))
                self._unsampled = []
            self.requests += 1
            if isinstance(item, Stop):
                self.events.put_nowait(Request(ModelResponse(stop=item.stop, content=item.content)))
                await self._settle()
                if self.stop_hook and self.on_stop is not None:
                    reason = await self.on_stop(item.stop, item.content)
                    if reason is not None:
                        continue
                self.events.put_nowait(Stopped(stop=item.stop, content=item.content))
                return
            calls = [ToolCall(id=f"c{self.requests}_{i}", name=n, arguments=a)
                     for i, (n, a) in enumerate(item.calls)]
            self.events.put_nowait(Request(ModelResponse(stop="tool_use", tool_calls=calls)))
            await self._settle()
            served = set(self.door.tools.snapshot().names())
            if item.parallel:
                await asyncio.gather(*(self.door(c.name, dict(c.arguments), c.id) for c in calls))
                continue
            for call in calls:
                if call.name in served:  # the door hands its result to the turn itself
                    await self.door(call.name, dict(call.arguments), call.id)
                else:
                    self.events.put_nowait(ToolResult(call.id, call.name, f"{call.name} output", False))
                await self._settle()


# ── from tests/invariants/drivers.py ──

class UnscriptedProvider:
    """The provider network of a vendor no scripted model serves in this run: any call is the test's error."""

    stands_in_for = "auto_research.models.providers.anthropic.AnthropicProvider"
    test_api = ()

    def __init__(self, vendor: str) -> None:
        self.vendor = vendor

    async def call(self, *args: Any, **kwargs: Any) -> ModelResponse:
        raise _oracle().ScriptError(f"a model of vendor {self.vendor!r} was called, and no script serves it in this run")


class ParsedProvider:
    """A provider network answering every call with one structured answer (``parsed``), keeping what
    each call was sent as ``(messages, config, schema)`` in :attr:`sent`."""

    stands_in_for = "auto_research.models.providers.anthropic.AnthropicProvider"
    test_api = ()

    def __init__(self, parsed: Any) -> None:
        self.parsed = parsed
        self.sent: list[tuple[Any, Any, Any]] = []

    async def call(self, messages: Any, config: Any, *, schema: Any = None, **kwargs: Any) -> ModelResponse:
        self.sent.append((messages, config, schema))
        return ModelResponse(parsed=self.parsed)


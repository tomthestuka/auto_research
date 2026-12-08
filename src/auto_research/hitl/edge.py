"""The human edge on two front-ends (step 6b row H; user ruling 2026-12-07, round 3).

Every human question of a run reaches one :class:`HumanEdge`: it waits on the run's channel (Telegram, the
terminal, …, or none for ``--human ui``) and on an answer from the UI at once. The first answer wins and the
other wait is cancelled; a UI answer is echoed to the channel. ``HumanResponse.source`` names where the answer
came from (``ui``, or the channel's name in ``hitl.resolve.CHANNELS``), so the reply lines can carry it. A channel
that fails (an error, not its timeout) leaves the UI answering for the rest of the response window (row T1).

```
 question ─► HumanEdge ─┬─ channel(query)        (inner; absent for --human ui)
                        └─ answer(query_id, text) (the UI, through the run's socket)
                 first answer wins; a UI answer is echoed through the channel's notify
```

``answer`` and ``open_ids`` are called on the run's event loop (the run's socket serves on it).
"""

from __future__ import annotations

import asyncio
from typing import Any

from auto_research.hitl import resolve as _resolve
from auto_research.hitl.base import HumanHandler, resolve_human
from auto_research.run_control import STOP_SENTINEL
from auto_research.schemas import HumanQuery, HumanResponse

#: The source of an answer typed in the UI, and the channel name of a UI-only run.
UI = "ui"


class HumanEdge:
    """A run's human handler: its channel ``inner`` (or ``None`` for a UI-only run) plus the UI.

    ``monitor`` takes the run's notices (``hitl.notice``); ``run_control``'s stop unblocks a UI-only
    question with :data:`~auto_research.run_control.STOP_SENTINEL`, as the Telegram connector's does. Both
    are bound by ``run_research`` once they exist (:meth:`bind`). Every other attribute is the channel's,
    so the edge offers exactly what its channel offers (``attach_commands``, ``start``, ``aclose``, …).
    """

    def __init__(self, inner: HumanHandler | None = None, *, monitor: Any = None, run_control: Any = None) -> None:
        self._inner = inner
        self.monitor = monitor
        self.run_control = run_control
        self._open: dict[str, asyncio.Future] = {}
        self._pings: set[str] = set()  # the launch pings in flight on the channel (answered there only)
        self._echoes: set[asyncio.Task] = set()  # echoes in flight when no run control holds them

    def __getattr__(self, name: str) -> Any:
        inner = self.__dict__.get("_inner")
        if inner is None or name.startswith("__"):
            raise AttributeError(name)
        return getattr(inner, name)

    @property
    def inner(self) -> HumanHandler | None:
        return self._inner

    @property
    def channel_name(self) -> str:
        """The channel as ``run.start`` records it: the channel's class name (as before row H, so a resume
        of an earlier run reads the same name), ``ui`` for a UI-only run."""
        return UI if self._inner is None else type(self._inner).__name__

    def bind(self, *, monitor: Any = None, run_control: Any = None) -> None:
        """Give the edge the run's monitor and run control, each once it exists."""
        if monitor is not None:
            self.monitor = monitor
        if run_control is not None:
            self.run_control = run_control

    def open_ids(self) -> list[str]:
        """The ids of the questions waiting for an answer, oldest first."""
        return [qid for qid, fut in self._open.items() if not fut.done()]

    def pinging(self, query_id: str, live: bool) -> None:
        """Mark the launch ping ``query_id`` in flight on the channel (``live``) or over: while it is, an answer
        from the UI for it is refused (the ping proves the channel; the user's ruling, row LV6b-P)."""
        (self._pings.add if live else self._pings.discard)(query_id)

    def answer(self, query_id: str, text: str, *, source: str = UI) -> tuple[bool, str]:
        """Answer an open question from the UI: ``(True, "")`` when taken, else ``(False, reason)``."""
        if query_id in self._pings:
            where = _resolve.channel_of(self._inner) or "the run's human channel"
            return False, f"the launch ping is answered on {where} only: it proves that channel works"
        fut = self._open.get(query_id)
        if fut is None or fut.done():
            return False, f"the question {query_id} is not open (answered, timed out, or never asked)"
        if not text.strip():
            return False, "the answer is empty; write the answer's text"
        fut.set_result((text, source))
        return True, ""

    async def notify(self, text: str) -> None:
        """A notice to the human: recorded on the run's ledger (``hitl.notice``, which the UI shows), then sent
        to the channel. Only the channel's post tells a person (:func:`channel_notify`); the line alone does not."""
        if self.monitor is not None:
            await self.monitor.record("channel", "hitl.notice", level=3, actor="human",
                                      summary=f"notice to the human: {text[:80]}", data={"text": text})
        notify = getattr(self._inner, "notify", None)
        if notify is not None:
            await notify(text)

    async def __call__(self, query: HumanQuery) -> HumanResponse:
        if query.id in self._open:
            raise RuntimeError(f"the question {query.id} is already open")
        ui: asyncio.Future = asyncio.get_running_loop().create_future()
        self._open[query.id] = ui
        channel: asyncio.Future | None = None
        loop = asyncio.get_running_loop()
        window, asked = _resolve.response_timeout_s(), loop.time()
        try:
            if self._inner is None:
                return _from_ui(query, await _wait_ui(ui, self.run_control, window))
            channel = asyncio.ensure_future(resolve_human(self._inner, query))
            await asyncio.wait({channel, ui}, return_when=asyncio.FIRST_COMPLETED)
            if not ui.done():  # the channel answered (or failed) first
                error = _error_of(channel)
                if error is None:
                    ui.cancel()
                    response = channel.result()
                    if response.source is None:
                        response = response.model_copy(update={"source": self._derived_source()})
                    return response
                # The channel failed (ruling 7): said where the UI reads it; the UI answers for the rest of
                # the window, and when it does not, the channel's error is the caller's, as before.
                await self._channel_failed(query, error)
                try:
                    got = await _wait_ui(ui, self.run_control, max(0.0, window - (loop.time() - asked)))
                except TimeoutError:
                    raise error from None
                return _from_ui(query, got)
            # The UI answered first (an answer it was told was taken wins a tie with the channel).
            dropped = _answer_of(channel)
            channel.cancel()
            await asyncio.gather(channel, return_exceptions=True)
            text, source = ui.result()
            if dropped is not None:  # the channel answered in the same moment: its words are kept here
                await self._record("hitl.answer_dropped", level=2,
                                   summary=f"the channel's answer to {query.id} came with the UI's; the UI's taken",
                                   data={"query_id": query.id, "source": dropped.source or self._derived_source(),
                                         "text": dropped.answer})
            # The echo runs beside the answer's delivery: a slow channel neither delays it nor, if the run
            # stops meanwhile, loses an answer the UI was told was taken.
            self._spawn_echo(text, source, dropped is not None)
            return HumanResponse(query_id=query.id, answer=text, source=source)
        finally:
            self._open.pop(query.id, None)
            if not ui.done():
                ui.cancel()
            if channel is not None and not channel.done():
                channel.cancel()

    def _derived_source(self) -> str | None:
        """The channel's name (``hitl.resolve.CHANNELS``) for an answer whose connector names no source of its
        own: a stand-in's is the connector it stands in for (``stands_in_for``); ``None`` for a handler the
        table does not hold (a class name is never a source)."""
        return _resolve.channel_of(self._inner)

    async def _channel_failed(self, query: HumanQuery, error: BaseException) -> None:
        """Record the channel's failure once (row T4, main's ruling 3: one record per fault), as the notice the
        UI shows, worded ``The <channel> channel failed: <symptom>; answer here``, naming the channel and its
        error (level 2, an alert)."""
        name = _resolve.channel_of(self._inner)
        label = f"The {name} channel" if name else "The human channel"
        symptom = str(error) or type(error).__name__
        text = f"{label} failed: {symptom}; answer here"
        await self._record("hitl.notice", level=2,
                           summary=f"the channel failed on {query.id}; the UI still answers: {error!r}",
                           data={"text": text, "query_id": query.id, "channel": name, "error": repr(error)})

    def _spawn_echo(self, text: str, source: str, dropped: bool) -> None:
        if getattr(self._inner, "notify", None) is None:
            return
        task = asyncio.ensure_future(self._echo(text, source, dropped))
        if self.run_control is not None:
            self.run_control.register_background(task)  # a stop cancels it with the run's other waits
        else:
            self._echoes.add(task)
            task.add_done_callback(self._echoes.discard)

    async def _echo(self, text: str, source: str, dropped: bool) -> None:
        """Tell the channel a UI answer closed its question; a failed echo is recorded, the answer stands."""
        where = "the UI" if source == UI else source
        note = " (your reply here came at the same moment and was not taken)" if dropped else ""
        try:
            await self._inner.notify(f"Answered from {where}{note}: {text}")
        except Exception as exc:  # noqa: BLE001 — the answer was taken; the channel's copy is a courtesy
            await self._record("hitl.echo_error", level=2,
                               summary=f"the UI's answer was not echoed to the channel: {exc!r}",
                               data={"error": repr(exc)})

    async def _record(self, event: str, *, level: int, summary: str, data: dict) -> None:
        if self.monitor is not None:
            await self.monitor.record("channel", event, level=level, actor="human", summary=summary, data=data)


def channel_notify(handler: Any) -> Any:
    """The ``notify`` that posts to a person on ``handler``'s channel, or ``None`` where none does: through a
    :class:`HumanEdge`, its channel's (a UI-only edge's ``None``: a ``hitl.notice`` line alone tells nobody;
    ruling 5); any other handler, its own. A caller asking "was the human told?" reads this."""
    if isinstance(handler, HumanEdge):
        return getattr(handler.inner, "notify", None)
    return getattr(handler, "notify", None)


def _from_ui(query: HumanQuery, got: Any) -> HumanResponse:
    """The response to ``query`` from a UI wait's result (``(text, source)``, or the stop's sentinel)."""
    if got == STOP_SENTINEL:
        return HumanResponse(query_id=query.id, answer=STOP_SENTINEL, source=UI)
    text, source = got
    return HumanResponse(query_id=query.id, answer=text, source=source)


def _error_of(channel: asyncio.Future) -> BaseException | None:
    """The channel's error when its call failed (not its own timeout, which ends the question), else ``None``."""
    if channel.cancelled():
        return None
    error = channel.exception()
    return None if error is None or isinstance(error, TimeoutError) else error


def _answer_of(channel: asyncio.Future) -> HumanResponse | None:
    """The channel's answer when its call finished with one, else ``None``."""
    if not channel.done() or channel.cancelled() or channel.exception() is not None:
        return None
    return channel.result()


async def _wait_ui(ui: asyncio.Future, run_control: Any, window: float) -> Any:
    from auto_research.hitl.commands import wait_reply_or_stop

    return await wait_reply_or_stop(ui, run_control, window)


__all__ = ["HumanEdge", "UI", "channel_notify"]

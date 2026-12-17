"""A run's event stream (step 6b, row S2; contract C ``GET /api/runs/{id}/events``): server-sent events
whose ``id`` is the ledger sequence, each a view update the run's :class:`~ui.server.fold.RunView` made.

A stream opened before its run's ledger exists (right after a launch) waits for it up to
:data:`LEDGER_WAIT_S`. A connection folds the ledger from its start: with no ``Last-Event-ID`` it sends the
view (``RunView.snapshot``); with ``Last-Event-ID: n`` it folds the rows up to ``n`` silently, sends the
updates of the rest, then re-sends the run, every unit and every question and report, which read whether
the run runs (main's ruling 2). Then it follows while the run's process lives: ``watchfiles`` wakes it when
the ledger's folder changes, and at least every :data:`LIVENESS_MS`; at each wake it reads whether the
run's process lives, then the ledger's new complete lines from its byte cursor (``run_access.rows_from``),
folds and sends them, then the liveness change. A run whose process does not live (at the start, or found
gone at a wake) gets one ``end`` event, its final run update, and the stream closes; a view that cannot be
read gets one ``error`` event with a long ``retry`` (:data:`ERROR_RETRY_MS`), and the stream closes (main's
rulings). The wheels hold the rest (CLAUDE.md §1): ``sse_starlette`` the framing, the pings, the client's
disconnect and the server's shutdown, which stop the watcher at once; ``watchfiles`` the file events."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import aclosing
from pathlib import Path
from typing import Any

import anyio
from fastapi import APIRouter, Request
from sse_starlette import EventSourceResponse, ServerSentEvent
from starlette.responses import JSONResponse, Response
from watchfiles import awatch

from auto_research import run_access
from ui.server.fold import RunView
from ui.server.models import StreamError, StreamEvent

#: The longest a follower sleeps without a ledger change (ms): how soon a run whose process died with no
#: end line reads ``died``, and the bound on a row written while the watcher was starting.
LIVENESS_MS = 2000
#: The longest a stream opened before its run's ledger exists waits for it (s) when no process holds the run's
#: lock: a browser opens the stream right after a launch, before the run's process wrote its first line (main's
#: ruling); then a 404. A run whose process holds the lock is waited for as long as it does.
LEDGER_WAIT_S = 30
#: How often that wait looks for the ledger (s).
LEDGER_POLL_S = 0.2
#: The ``retry`` sent with an ``error`` event (ms): a browser that reconnects anyway waits this long, rather
#: than refolding the ledger every 3 s, the SSE default (main's ruling 5).
ERROR_RETRY_MS = 600_000

log = logging.getLogger(__name__)
router = APIRouter()
_following = 0


def open_streams() -> int:
    """The connections following a run now."""
    return _following


@router.get("/api/runs/{run_id}/events", response_model=None, response_class=EventSourceResponse, responses={
    200: {"description": "The run's view updates as server-sent events: `event` the update's type, `id` "
                         "the ledger sequence, `data` its JSON. A run whose process does not live ends with "
                         "one `end` (its final run update), a view that cannot be read with one `error`; "
                         "the stream then closes.",
          "content": {"text/event-stream": {"schema": {"$ref": "#/components/schemas/StreamEvent"}}}},
    404: {"description": "No such run: no ledger within the wait for one (a stream opened right after a "
                         "launch waits for the run's first line)."}})
async def events(run_id: str, request: Request) -> Response:
    """The run's view, then each change, as server-sent events (resumed after ``Last-Event-ID``)."""
    ledger = await _ledger(run_id, request)
    if ledger is None:
        return JSONResponse({"reason": f"no run {run_id}"}, 404)
    stop = anyio.Event()  # set at the client's disconnect or the server's shutdown: the watcher returns

    async def closed(_message: Any) -> None:
        stop.set()

    return EventSourceResponse(_follow(run_id, ledger, _last_id(request), stop),
                               client_close_handler_callable=closed, shutdown_event=stop)


async def _ledger(run_id: str, request: Request) -> Path | None:
    """The run's ledger, waited for while its process holds the run's lock (the store's start may take
    long) and up to :data:`LEDGER_WAIT_S` for a run nobody holds; None when it did not come, or the client
    left while it waited."""
    started = anyio.current_time()
    while not run_access.ledger_path(run_id).is_file():
        if anyio.current_time() - started >= LEDGER_WAIT_S and not run_access.is_running(run_id):
            break
        if await request.is_disconnected():
            return None
        await anyio.sleep(LEDGER_POLL_S)
    ledger = run_access.ledger_path(run_id)
    return ledger if ledger.is_file() else None


def _last_id(request: Request) -> int | None:
    """The ``Last-Event-ID`` a reconnecting client sent; None when absent or not a sequence."""
    try:
        return int(request.headers["last-event-id"])
    except (KeyError, ValueError):
        return None


class _Follower:
    """One connection's view and cursor. Its reads run in a worker thread, one at a time."""

    def __init__(self, run_id: str) -> None:
        self.run_id, self.offset = run_id, 0
        self._lookup: Any = None
        #: Whether the run's process lived at the last read, which came before the rows read after it.
        self.alive = run_access.is_running(run_id)
        self.view = RunView(segments=self._segments, alive=self.alive)

    def _segments(self, text: str) -> list:
        # The receipts are loaded once per batch, after its rows were read: a text cites receipts minted
        # before it was written, so the lookup holds every one the batch's texts cite.
        if self._lookup is None:
            self._lookup = run_access.receipts(self.run_id)
        return run_access.segments(text, self._lookup)

    def _rows(self) -> list[dict[str, Any]]:
        self._lookup = None
        rows, self.offset = run_access.rows_from(self.run_id, self.offset)
        return rows

    def start(self, last: int | None) -> list[StreamEvent]:
        """The view (``last`` None), or the updates after row ``last`` and the re-send (:func:`_resent`)."""
        rows = self._rows()
        if last is None:
            self.view.apply(rows)
            return self.view.snapshot()
        self.view.apply(row for row in rows if _seq(row) <= last)
        return _resent(self.view.apply(rows), self.view)  # the rows up to ``last`` are skipped as applied

    def step(self) -> list[StreamEvent]:
        """The updates since the last read. Liveness is read before the rows: a process found gone wrote
        every row it ever will, so an end line it wrote is folded before ``died`` could be read."""
        self.alive = run_access.is_running(self.run_id)
        return self.view.apply(self._rows()) + self.view.set_alive(self.alive)

    def end(self) -> StreamEvent:
        """The stream's last event for a run whose process is gone: the run's final update, at the last row."""
        run = self.view.snapshot()[0]  # the snapshot opens with the run
        return StreamEvent(type="end", seq=self.view.seq, data=run.data)


def _resent(updates: list[StreamEvent], view: RunView) -> list[StreamEvent]:
    """``updates`` (the rows after ``Last-Event-ID``), then the run, every unit and every question and report
    re-sent at the view's sequence (main's ruling 2): the silent fold read whether the run runs as it is now,
    which may have changed while the browser was away, so ``can_steer`` and ``open`` would stay as the browser
    last read them. An update the re-send repeats is dropped from ``updates``."""
    again = [event for event in view.snapshot()
             if event.type != "conversation" or event.data.open is not None]  # type: ignore[union-attr]
    repeated = {_key(event) for event in again}
    return ([event for event in updates if _key(event) not in repeated]
            + [event.model_copy(update={"seq": view.seq}) for event in again])


def _key(event: StreamEvent) -> tuple[str, Any]:
    """Which entity an update is of: the run, a unit by instance, a link by id, an entry by its sequence."""
    data: Any = event.data
    if event.type == "unit":
        return ("unit", data.instance)
    if event.type == "link":
        return ("link", data.id)
    if event.type == "conversation":
        return ("conversation", data.seq)
    return (event.type, data.seq if event.type == "activity" else "")


def _seq(row: dict[str, Any]) -> int:
    seq = row.get("sequence")
    return seq if type(seq) is int else 0


async def _follow(run_id: str, ledger: Path, last: int | None, stop: anyio.Event) -> AsyncIterator[ServerSentEvent]:
    global _following
    _following += 1
    follower: _Follower | None = None
    try:
        try:
            follower = await anyio.to_thread.run_sync(_Follower, run_id)
            for event in await anyio.to_thread.run_sync(follower.start, last):
                yield _sse(event)
            while not stop.is_set():
                if follower.alive:
                    # Every change in the folder wakes it, unfiltered: a change a filter dropped would still
                    # restart the timeout (``backend.log`` beside the ledger), so liveness would not be read
                    # while it grows.
                    watch = awatch(ledger.parent, watch_filter=None, stop_event=stop, rust_timeout=LIVENESS_MS,
                                   yield_on_timeout=True, recursive=False)
                    async with aclosing(watch) as wakes:
                        async for _changes in wakes:
                            for event in await anyio.to_thread.run_sync(follower.step):
                                yield _sse(event)
                            if not follower.alive:
                                break
                    if follower.alive:
                        return  # the client left or the server stops: no end, a browser reconnects
                # Read once more before the end: a run that started between the liveness read and the rows
                # (a resume taking its lock) is followed, not ended (review S2b F1).
                for event in await anyio.to_thread.run_sync(follower.step):
                    yield _sse(event)
                if not follower.alive:
                    yield _sse(follower.end())
                    return
        except Exception as exc:  # noqa: BLE001 - any failure to read the view is shown, then the stream closes
            log.exception("the view of run %s cannot be read", run_id)
            reason = f"the run's view cannot be read: {type(exc).__name__}: {exc}"
            # No id: rows folded before the failure were never sent, so a reconnect must not skip them (F6).
            yield _sse(StreamEvent(type="error", seq=follower.view.seq if follower else 0,
                                   data=StreamError(reason=reason)), retry=ERROR_RETRY_MS, with_id=False)
    finally:
        _following -= 1


def _sse(event: StreamEvent, *, retry: int | None = None, with_id: bool = True) -> ServerSentEvent:
    return ServerSentEvent(data=event.data.model_dump_json(), event=event.type,
                           id=str(event.seq) if with_id else None, retry=retry)


__all__ = ["ERROR_RETRY_MS", "LEDGER_POLL_S", "LEDGER_WAIT_S", "LIVENESS_MS", "open_streams", "router"]

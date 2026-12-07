"""A run's event stream (step 6b, row S2; contract C ``GET /api/runs/{id}/events``): server-sent events
whose ``id`` is the ledger sequence, each a view update the run's :class:`~ui.server.fold.RunView` made.

A connection folds the ledger from its start: with no ``Last-Event-ID`` it sends the view
(``RunView.snapshot``); with ``Last-Event-ID: n`` it folds the rows up to ``n`` silently and sends the
updates of the rest. Then it follows: ``watchfiles`` wakes it when the ledger's folder changes, and at
least every :data:`LIVENESS_MS`; at each wake it reads whether the run's process lives, then the ledger's
new complete lines from its byte cursor (``run_access.rows_from``), folds and sends them, then the
liveness change. The wheels hold the rest (CLAUDE.md §1): ``sse_starlette`` the framing, the pings, the
client's disconnect and the server's shutdown, which stop the watcher at once; ``watchfiles`` the file
events."""

from __future__ import annotations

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
from ui.server.models import StreamEvent

#: The longest a follower sleeps without a ledger change (ms): how soon a run whose process died with no
#: end line reads ``died``, and the bound on a row written while the watcher was starting.
LIVENESS_MS = 2000

router = APIRouter()
_following = 0


def open_streams() -> int:
    """The connections following a run now."""
    return _following


@router.get("/api/runs/{run_id}/events", response_model=None, response_class=EventSourceResponse, responses={
    200: {"description": "The run's view updates as server-sent events: `event` the update's type, `id` "
                         "the ledger sequence, `data` its JSON.",
          "content": {"text/event-stream": {"schema": {"$ref": "#/components/schemas/StreamEvent"}}}},
    404: {"description": "No such run."}})
async def events(run_id: str, request: Request) -> Response:
    """The run's view, then each change, as server-sent events (resumed after ``Last-Event-ID``)."""
    ledger = run_access.ledger_path(run_id)
    if not ledger.is_file():
        return JSONResponse({"reason": f"no run {run_id}"}, 404)
    stop = anyio.Event()  # set at the client's disconnect or the server's shutdown: the watcher returns

    async def closed(_message: Any) -> None:
        stop.set()

    return EventSourceResponse(_follow(run_id, ledger, _last_id(request), stop),
                               client_close_handler_callable=closed, shutdown_event=stop)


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
        self.view = RunView(segments=self._segments, alive=run_access.is_running(run_id))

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
        """The view (``last`` None), or the updates after row ``last``."""
        rows = self._rows()
        if last is None:
            self.view.apply(rows)
            return self.view.snapshot()
        self.view.apply(row for row in rows if _seq(row) <= last)
        return self.view.apply(rows)  # the rows up to ``last`` are skipped as applied

    def step(self) -> list[StreamEvent]:
        """The updates since the last read. Liveness is read before the rows: a process found gone wrote
        every row it ever will, so an end line it wrote is folded before ``died`` could be read."""
        alive = run_access.is_running(self.run_id)
        return self.view.apply(self._rows()) + self.view.set_alive(alive)


def _seq(row: dict[str, Any]) -> int:
    seq = row.get("sequence")
    return seq if type(seq) is int else 0


async def _follow(run_id: str, ledger: Path, last: int | None, stop: anyio.Event) -> AsyncIterator[ServerSentEvent]:
    global _following
    _following += 1
    try:
        follower = await anyio.to_thread.run_sync(_Follower, run_id)
        for event in await anyio.to_thread.run_sync(follower.start, last):
            yield _sse(event)
        # Every change in the folder wakes it, unfiltered: a change a filter dropped would still restart the
        # timeout (``backend.log`` beside the ledger), so liveness would not be read while it grows.
        watch = awatch(ledger.parent, watch_filter=None, stop_event=stop, rust_timeout=LIVENESS_MS, yield_on_timeout=True, recursive=False)
        async with aclosing(watch) as wakes:
            async for _changes in wakes:
                for event in await anyio.to_thread.run_sync(follower.step):
                    yield _sse(event)
    finally:
        _following -= 1


def _sse(event: StreamEvent) -> ServerSentEvent:
    return ServerSentEvent(data=event.data.model_dump_json(), event=event.type, id=str(event.seq))


__all__ = ["LIVENESS_MS", "open_streams", "router"]

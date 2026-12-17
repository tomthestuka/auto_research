"""The run's UI socket (step 6b, contract A): HTTP over a Unix socket in the run's record folder.

A starlette app served by uvicorn in the run's own event loop, at ``<ledger_dir>/ui.sock``
(``run_access.socket_path``), owner-only. It talks to the run and reads nothing: the UI reads the ledger.

- ``POST /steer {to, text}`` → ``hitl.commands.steer_command`` (the one steer path, by instance name);
- ``POST /announce {text}`` → ``hitl.commands.announce_command`` (the human's word to the whole team, the dock
  box); an accepted one is echoed to the run's channel where it posts, in the background;
- ``POST /status {question}`` and ``POST /stop {}`` → ``hitl.commands.dispatch_command`` without an
  acknowledgement, so the reply is the command's outcome;
- ``POST /answer {query_id, text}`` → the run's human edge (``edge.answer(query_id, text, source="ui")
  -> (accepted, reason)``), one ``hitl.answer`` line per call.

Every reply is ``{ok, text}``: 200 when the call took effect, 409 when it was refused (a command before the
run wired its commands, an unknown or stopped unit, an answer on an unattended run or to a question not
open), 422 for a malformed body. Every command is recorded with ``source: "ui"``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
from collections.abc import Iterator
from typing import Any

import uvicorn
from pydantic import BaseModel, ConfigDict, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from auto_research import env
from auto_research.run_access import socket_path

#: Where every command the socket passes on came from.
SOURCE = "ui"


class UiSocketError(RuntimeError):
    """The run's UI socket could not open (its bind or its server failed)."""


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Steer(_Body):
    to: str
    text: str


class _Announce(_Body):
    text: str


class _Status(_Body):
    question: str = ""


class _Stop(_Body):
    pass


class _Answer(_Body):
    query_id: str
    text: str


class _Server(uvicorn.Server):
    """uvicorn's server without its signal handlers: the run's own (Ctrl-C, SIGTERM → the stop) stay."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


def _reply(ok: bool, text: str, status: int | None = None) -> JSONResponse:
    return JSONResponse({"ok": ok, "text": text}, status_code=status or (200 if ok else 409))


class RunSocket:
    """The run's UI socket: :meth:`start` serves it, :meth:`attach_commands` takes the run's command context
    once its seats are wired (``graph.runtime.wire_seats(commands_to=…)``), :meth:`aclose` closes it.

    ``monitor``: the run's ledger (``hitl.answer`` lines); ``edge``: the run's human edge, ``None`` for an
    unattended run (every answer refused)."""

    def __init__(self, run_id: str, *, monitor: Any, edge: Any = None) -> None:
        self.run_id, self.monitor, self.edge = run_id, monitor, edge
        self.commands: Any = None
        self._server: _Server | None = None
        self._task: asyncio.Task | None = None
        self._bound: tuple[int, int] | None = None  # (device, inode) of the file this socket bound
        self._app = Starlette(routes=[Route(f"/{name}", handler, methods=["POST"]) for name, handler in (
            ("steer", self._steer), ("announce", self._announce), ("status", self._status), ("stop", self._stop),
            ("answer", self._answer))])
        self._echoes: set[asyncio.Task] = set()  # echoes in flight when no run control holds them

    def attach_commands(self, ctx: Any) -> None:
        """Take the run's command context (``hitl.commands.CommandContext``); commands are refused before."""
        self.commands = ctx

    async def start(self) -> None:
        """Bind the socket owner-only (a stale file a dead run left removed first: the run holds its lock, so
        nothing else serves it) and serve it in this loop; returns once it serves."""
        if self._task is not None:
            raise UiSocketError(f"the run's UI socket already serves for run {self.run_id}")
        path = socket_path(self.run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            # Bound through its folder's descriptor (row L): a Unix socket's address holds at most 107
            # bytes, and a run's record folder may lie deeper (a test's temporary runtime dir does).
            folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                sock.bind(f"/proc/self/fd/{folder}/{path.name}")
            finally:
                os.close(folder)
            os.chmod(path, 0o600)  # before it listens (uvicorn's own uds bind makes it 0o666)
            found = os.stat(path)
            self._bound = (found.st_dev, found.st_ino)
        except OSError as exc:
            sock.close()
            path.unlink(missing_ok=True)
            raise UiSocketError(f"the run's UI socket could not bind at {path}: {exc}") from exc
        config = uvicorn.Config(self._app, lifespan="off", access_log=False, log_config=None, log_level="warning")
        self._server = server = _Server(config)
        self._task = task = asyncio.create_task(server.serve(sockets=[sock]), name=f"ui-socket:{self.run_id}")
        while not server.started:
            if task.done():
                self._task = None
                sock.close()
                self._unlink()
                error = task.exception() if not task.cancelled() else None
                raise UiSocketError(f"the run's UI socket did not start at {path}: {error!r}") from error
            await asyncio.sleep(0.01)

    async def aclose(self) -> None:
        """Stop serving, bounded by ``ui_socket_close_timeout_s`` (calls still running then cut), and remove
        the socket file this object bound (never another's). Idempotent."""
        task, server = self._task, self._server
        try:
            if task is not None and server is not None:
                server.should_exit = True
                done, _ = await asyncio.wait({task}, timeout=env.runtime_timeouts().ui_socket_close_s)
                if not done:
                    # uvicorn cuts its request tasks only on its own graceful timeout: cut them here.
                    server.force_exit = True
                    cut = list(server.server_state.tasks)
                    for running in (*cut, task):
                        running.cancel()
                    await asyncio.wait({*cut, task})
                if not task.cancelled():
                    task.exception()  # retrieved: a server fault at the close changes nothing now
        finally:
            self._task = None
            self._unlink()

    def _unlink(self) -> None:
        """Remove the socket file if it is still the one this object bound."""
        path = socket_path(self.run_id)
        with contextlib.suppress(FileNotFoundError):
            found = os.stat(path)
            if (found.st_dev, found.st_ino) == self._bound:
                path.unlink()
        self._bound = None

    # -- endpoints ---------------------------------------------------------------------------------

    async def _steer(self, request: Request) -> JSONResponse:
        from auto_research.hitl.commands import steer_command

        return await self._command(request, _Steer, lambda body: steer_command(
            self.commands, body.to, body.text, source=SOURCE))

    async def _announce(self, request: Request) -> JSONResponse:
        from auto_research.hitl.commands import announce_command

        async def run(body: _Announce) -> Any:
            reply = await announce_command(self.commands, body.text, source=SOURCE)
            if reply.accepted:
                self._spawn_echo(body.text)
            return reply

        return await self._command(request, _Announce, run)

    def _spawn_echo(self, text: str) -> None:
        """Echo an announcement made in the UI to the run's channel where it posts (``edge.channel_notify``), in
        the background: the run control holds the task, so a stop cancels it with the run's other waits."""
        from auto_research.hitl.edge import channel_notify

        notify = channel_notify(self.edge)
        if notify is None:
            return
        task = asyncio.ensure_future(self._echo(notify, text))
        control = getattr(self.commands, "run_control", None)
        if control is not None:
            control.register_background(task)
        else:
            self._echoes.add(task)
            task.add_done_callback(self._echoes.discard)

    async def _echo(self, notify: Any, text: str) -> None:
        """Post the echo; a failed one is recorded (``hitl.echo_error``) and the announcement stands."""
        try:
            await notify(f"Announced to the team from the UI: {text.strip()}")
        except Exception as exc:  # noqa: BLE001 — the team has it; the channel's copy is a courtesy
            if self.monitor is not None:
                with contextlib.suppress(Exception):
                    await self.monitor.record("channel", "hitl.echo_error", level=2, actor="human",
                                              summary=f"the UI's announcement was not echoed to the channel: {exc!r}",
                                              data={"error": repr(exc)})

    async def _status(self, request: Request) -> JSONResponse:
        from auto_research.hitl.commands import dispatch_command

        return await self._command(request, _Status, lambda body: dispatch_command(
            f"/status {body.question}", self.commands, source=SOURCE))

    async def _stop(self, request: Request) -> JSONResponse:
        from auto_research.hitl.commands import dispatch_command

        return await self._command(request, _Stop, lambda body: dispatch_command(
            "/stop", self.commands, source=SOURCE))

    async def _command(self, request: Request, model: type[_Body], run: Any) -> JSONResponse:
        body = await _parsed(request, model)
        if isinstance(body, JSONResponse):
            return body
        if self.commands is None:
            return _reply(False, "the run is starting: its commands are not wired yet")
        try:
            reply = await run(body)
        except Exception as exc:  # noqa: BLE001 — a fault of ours still answers {ok, text}
            return _reply(False, f"the command failed: {type(exc).__name__}: {exc}", 500)
        return _reply(reply.accepted, str(reply))

    async def _answer(self, request: Request) -> JSONResponse:
        body = await _parsed(request, _Answer)
        if isinstance(body, JSONResponse):
            return body
        status: int | None = None
        if self.edge is None:
            accepted, reason = False, "the run is unattended: no question waits for a human answer"
        elif not hasattr(self.edge, "answer"):
            accepted, reason = False, "this run's human channel takes no answer from the UI"
        else:
            try:
                accepted, reason = self.edge.answer(body.query_id, body.text, source=SOURCE)
            except Exception as exc:  # noqa: BLE001 — a fault of ours still answers {ok, text}, recorded
                accepted, reason, status = False, f"the answer failed: {type(exc).__name__}: {exc}", 500
        data = {"query_id": body.query_id, "accepted": accepted, "source": SOURCE}
        if not accepted:
            data["reason"] = reason
        if self.monitor is not None:
            with contextlib.suppress(Exception):  # a ledger fault never costs the human the answer's outcome
                await self.monitor.record("run", "hitl.answer", level=2, actor="human", data=data,
                                          summary=f"human answered {body.query_id} from the UI"
                                                  + ("" if accepted else " (refused)"))
        return _reply(accepted, "the answer was delivered" if accepted else reason, status)


async def _parsed(request: Request, model: type[_Body]) -> _Body | JSONResponse:
    """The call's body as ``model`` (an empty body read as ``{}``), or the 422 naming what is wrong with it."""
    try:
        return model.model_validate_json(await request.body() or b"{}")
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, err['loc'])) or 'body'}: {err['msg']}" for err in exc.errors())
        return _reply(False, f"malformed call: {problems}", 422)


__all__ = ["RunSocket", "UiSocketError", "SOURCE"]

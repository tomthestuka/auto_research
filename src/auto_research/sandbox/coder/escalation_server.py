"""Serve the coder's ``message`` tool (to the lead or the human) to a harness that connects over HTTP.

The Claude Agent SDK can host these two tools in-process, so its backend hands them straight to
the SDK. Codex takes MCP servers by command or by URL, and the handlers must not move out of this
process: a text to the lead lands in the live lead's inbox mid-run, and one to the human reaches
the run's actual HITL connector. A subprocess server would need both proxied back, so instead the
server runs here and the author is given a localhost URL.

Bound to the loopback interface on an ephemeral port, and gated on a per-session bearer token
handed to the harness through an environment variable, so a co-tenant process on the same host
cannot pose as the author and ask the human questions. The loopback serving (:class:`LoopbackServer`)
and the token check (:func:`with_bearer_auth`) are shared with the unit's tool server
(``guard.server.DoorHttpServer``).
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Awaitable, Callable
from typing import Any


_MESSAGE_SCHEMA_DESCRIPTION = (
    "Your text, in Markdown — the ask first, then any needed facts."
)

#: The coder's one channel tool (E12), identical on both harnesses.
MESSAGE_DESCRIPTION = (
    "Send a text to the analyst lead (to='lead': a code, convention or which-library-function "
    "question) or to the real human (to='human': a genuine expert-science unknown), in Markdown, "
    "and keep working: it returns at once, and the answer reaches you inside your turn, or as "
    "your next turn if you have stopped."
)

#: The coder's CI run ([F33], [H13]), identical on both harnesses.
CI_RUN_DESCRIPTION = (
    "Run your change's tests on your working tree the way the CI pipeline runs them: twice, in the "
    "environment your package names, with the data sets and the throwaway store the pipeline "
    "provides and no network, then the toolkit's earlier fast tests (the regression job), with the "
    "checks of what each tool your tests call returns and writes. Returns each job's status and "
    "every failed check. It takes minutes and costs no submission: run it and make it pass before "
    "you report the work done, and message the lead when a check fails for a reason outside your "
    "change."
)


async def route_message(
    ask_lead: Callable[..., Awaitable[str]],
    ask_human: Callable[..., Awaitable[str]],
    to: str,
    text: str,
) -> str:
    """Dispatch the coder's ``message`` to the handler its address names."""
    if to == "lead":
        return await ask_lead(text)
    if to == "human":
        return await ask_human(text)
    raise ValueError(f"'{to}' is not an address: send to 'lead' or 'human'.")


class EscalationServer:
    """A running Streamable-HTTP MCP endpoint exposing the coder's ``message`` tool (plus the
    environment tools with ``env_tools``, and ``run_ci`` with ``ci_run``).

    ``url`` and ``token_env`` are what a harness needs: the endpoint to connect to, and the name
    of the environment variable its process will read the bearer token from.
    """

    def __init__(
        self,
        ask_lead: Callable[..., Awaitable[str]],
        ask_human: Callable[..., Awaitable[str]],
        *,
        host: str = "127.0.0.1",
        token_env: str = "AR_ESCALATION_TOKEN",
        env_tools: Any | None = None,
        ci_run: Callable[[], Awaitable[str]] | None = None,
    ) -> None:
        self._env_tools = env_tools
        self._ci_run = ci_run
        self._ask_lead = ask_lead
        self._ask_human = ask_human
        self._loopback = LoopbackServer(host)
        self.token_env = token_env
        self.token = secrets.token_urlsafe(32)

    @property
    def port(self) -> int | None:
        return self._loopback.port

    @property
    def url(self) -> str:
        if self.port is None:
            raise RuntimeError("EscalationServer.url read before start()")
        return self._loopback.url("/mcp")

    async def route(self, to: str, text: str) -> str:
        return await route_message(self._ask_lead, self._ask_human, to, text)

    def env(self) -> dict[str, str]:
        """The environment entry the harness needs to authenticate."""
        return {self.token_env: self.token}

    def _build_app(self) -> Any:
        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP("escalation")

        @mcp.tool(description=MESSAGE_DESCRIPTION)
        async def message(to: str, text: str) -> str:
            f"""{_MESSAGE_SCHEMA_DESCRIPTION}"""
            return await self.route(to, text)

        if self._env_tools is not None:
            from auto_research.sandbox.coder.env_tools import (
                ENV_ACTIVATE_DESCRIPTION, ENV_PIN_DESCRIPTION, ENV_SOLVE_DESCRIPTION,
            )

            tools = self._env_tools

            @mcp.tool(description=ENV_SOLVE_DESCRIPTION)
            async def env_solve(env_id: str, specs: list[str]) -> str:
                return await tools.solve(env_id, specs)

            @mcp.tool(description=ENV_PIN_DESCRIPTION)
            async def env_pin_wheels(env_id: str, requirements: list[str]) -> str:
                return await tools.pin(env_id, requirements)

            @mcp.tool(description=ENV_ACTIVATE_DESCRIPTION)
            async def cand_env_activate(env_id: str = "") -> str:
                return await tools.activate(env_id or None)

        if self._ci_run is not None:
            ci_run = self._ci_run

            @mcp.tool(description=CI_RUN_DESCRIPTION)
            async def run_ci() -> str:
                return await ci_run()

        app = mcp.streamable_http_app()
        return with_bearer_auth(app, self.token)

    async def start(self) -> None:
        """Bind an ephemeral loopback port and serve until :meth:`aclose`."""
        await self._loopback.start(self._build_app())

    async def aclose(self) -> None:
        """Stop serving. Idempotent, and reached from interrupt cleanup as well as a finally."""
        await self._loopback.aclose()


class LoopbackServer:
    """An ASGI app served on the loopback interface, on an ephemeral port, until :meth:`aclose`:
    the transport the coder's :class:`EscalationServer` and the unit's tool server
    (``guard.server.DoorHttpServer``) share. ``port`` is known once :meth:`start` returns."""

    def __init__(self, host: str = "127.0.0.1") -> None:
        self.host = host
        self.port: int | None = None
        self._server: Any | None = None
        self._task: asyncio.Task | None = None

    def url(self, path: str) -> str:
        if self.port is None:
            raise RuntimeError("the server's url read before start()")
        return f"http://{self.host}:{self.port}{path}"

    async def start(self, app: Any) -> None:
        """Bind an ephemeral loopback port and serve ``app`` until :meth:`aclose`."""
        import uvicorn

        config = uvicorn.Config(app, host=self.host, port=0, log_level="warning", access_log=False)
        server = uvicorn.Server(config)
        self._server = server
        self._task = asyncio.create_task(server.serve())
        # uvicorn publishes its bound sockets once startup completes; port 0 means the kernel
        # chose it, so the URL is only knowable after that.
        while not getattr(server, "started", False):
            if self._task.done():  # startup failed — surface its exception rather than hang
                await self._task
                raise RuntimeError("the loopback server exited during startup")
            await asyncio.sleep(0.01)
        socket = server.servers[0].sockets[0]
        self.port = socket.getsockname()[1]

    async def aclose(self) -> None:
        """Stop serving. Idempotent, and reached from interrupt cleanup as well as a finally."""
        server, self._server = self._server, None
        task, self._task = self._task, None
        if server is not None:
            server.should_exit = True
        if task is not None:
            try:
                await asyncio.wait_for(task, timeout=10)
            except (TimeoutError, asyncio.TimeoutError):
                task.cancel()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — teardown never masks the caller's result
                pass


def with_bearer_auth(app: Any, token: str) -> Any:
    """Wrap an ASGI app so every request must carry the session's bearer token."""

    async def guarded(scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers") or []}
        if headers.get("authorization", "") != f"Bearer {token}":
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [(b"content-type", b"text/plain")],
                }
            )
            await send({"type": "http.response.body", "body": b"unauthorized"})
            return
        await app(scope, receive, send)

    return guarded

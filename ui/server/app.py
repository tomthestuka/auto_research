"""The UI server's app (step 6b, row S0; ``ui/server/DOCS.md``): the walls (``security.walls``), the
sign-in, the routers of the later rows, the web bundle behind them all, and refusals of a malformed
body as :class:`~ui.server.models.Problems`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from pydantic.json_schema import models_json_schema
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send

from auto_research.schemas import ResearchRequest
from ui.server import security
from ui.server import stream
from ui.server import talk
from ui.server.models import Problem, Problems, StreamEvent
from ui.server.routes import router as routes_router

#: What a browser reads when the web bundle is missing.
NOT_BUILT = "the web bundle is not built (build ui/web)"
_REF = "#/components/schemas/"


def create_app(*, token: str, port: int, dist: Path) -> FastAPI:
    """The app ``python -m ui.server`` serves on 127.0.0.1:``port``: ``token`` signs a browser in once
    at ``GET /auth?token=``; ``dist`` is the built web bundle."""
    app = FastAPI(title="agent map", docs_url=None, redoc_url=None, openapi_url=None,
                  middleware=security.walls(port=port),
                  exception_handlers={RequestValidationError: _problems})

    @app.get(security.SIGN_IN, include_in_schema=False)
    async def sign_in(request: Request) -> Response:
        if not security.token_matches(request.query_params.get("token", ""), token):
            return JSONResponse({"reason": "not the token this server printed"}, 401)
        request.session[security.SIGNED_IN] = True
        return RedirectResponse("/", 303)

    # The later rows' routers are included here (S2 stream, S3 talk, S4 routes).
    app.include_router(routes_router)
    app.include_router(stream.router)
    app.include_router(talk.router)
    app.router.default = _Bundle(dist)
    app.openapi = lambda: _openapi(app)  # type: ignore[method-assign]
    return app


class _Bundle:
    """What no route matched: an unknown ``/api`` path or a write is a 404; any other read is the
    bundle's file (StaticFiles' lookup, which keeps it inside ``dist``), else its ``index.html`` (the
    web's own routes; never for a missing ``/assets/`` file, which is a 404)."""

    def __init__(self, dist: Path) -> None:
        self.dist, self.files = dist, StaticFiles(directory=dist, check_dir=False)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope["path"]
        if path == "/api" or path.startswith("/api/") or scope["method"] not in ("GET", "HEAD"):
            response: Response = JSONResponse({"reason": "no such route"}, 404)
        elif not (self.dist / "index.html").is_file():
            response = JSONResponse({"reason": NOT_BUILT}, 503)
        else:
            try:
                response = await self.files.get_response(path.lstrip("/"), scope)
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                if path.startswith("/assets/"):
                    response = JSONResponse({"reason": "no such file"}, 404)
                else:
                    response = await self.files.get_response("index.html", scope)
                    response.headers["cache-control"] = "no-cache"
        await response(scope, receive, send)


def _pointer(parts: tuple[Any, ...] | list[Any]) -> str:
    """A JSON pointer (RFC 6901) of ``parts``."""
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


async def _problems(request: Request, exc: RequestValidationError) -> JSONResponse:
    """A request refused for what it holds: each problem's path a pointer into the body (a malformed
    JSON body: ``""``), or ``/query/...``, ``/path/...`` for the other places."""
    found = []
    for error in exc.errors():
        loc = list(error.get("loc", ()))
        if error.get("type") == "json_invalid":
            path = ""
        elif loc and loc[0] == "body":
            path = _pointer(loc[1:])
        else:
            path = _pointer(loc)
        found.append(Problem(path=path, message=str(error.get("msg", ""))))
    return JSONResponse(Problems(problems=found).model_dump(), 422)


def _openapi(app: FastAPI) -> dict[str, Any]:
    """The app's OpenAPI: every 422 documented as :class:`Problems` (what ``_problems`` sends), and in the
    components the event stream's :class:`StreamEvent` (an SSE body no response model states) and the
    runtime's ``ResearchRequest`` (the check and launch bodies take it as a mapping, so the runtime's check
    answers at its JSON-pointer paths; row E1 of ui_e2e)."""
    if app.openapi_schema is None:
        document = get_openapi(title=app.title, version=app.version, routes=app.routes)
        schemas = document.setdefault("components", {}).setdefault("schemas", {})
        _, top = models_json_schema([(StreamEvent, "serialization"), (Problems, "serialization"),
                                     (ResearchRequest, "validation")], ref_template=_REF + "{model}")
        for name, schema in top.get("$defs", {}).items():
            schemas.setdefault(name, schema)
        for operation in (op for item in document.get("paths", {}).values() for op in item.values()):
            if "422" in operation.get("responses", {}):
                operation["responses"]["422"]["content"] = {
                    "application/json": {"schema": {"$ref": _REF + "Problems"}}}
        for name in ("HTTPValidationError", "ValidationError"):
            schemas.pop(name, None)
        app.openapi_schema = document
    return app.openapi_schema

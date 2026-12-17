"""Talking to a run (step 6b, row S3; contract C's talk routes over contract A): ``POST
/api/runs/{run_id}/answer|steer|announce|status|stop`` pass the call to the run's UI socket
(``run_access.connect``, which reaches it through its folder, so any depth of record folder works) and hand
its reply back as it came.

The run's socket is production's (``hitl.ui.RunSocket``): HTTP over a Unix socket, every reply ``{ok, text}``
with 200 (took effect), 409 (refused), 422 (malformed) or 500 (its own fault), each passed through unchanged
as :class:`~ui.server.models.TalkReply`. The wheel carries it (CLAUDE.md §1): httpx over ``uds=``; whether the
run answered is httpx's signal: a connection refused or a missing socket file (``httpx.ConnectError``),
or no record folder to reach it through (``OSError`` opening ``run_access.connect``), is a 409, its words
saying whether the run's process lives (``run_access.is_running``; a 404 when the run has no ledger
either); no connection or no answer within :data:`TALK_TIMEOUT_S` (``httpx.TimeoutException``) a 504; any other transport failure, or a reply that is no ``{ok, text}``, a 502. A socket file is never
read as a running run: only a connection that answers is. A body is checked here first (our own 422
:class:`~ui.server.models.Problems`), so the socket sees only well-formed calls; one the run still refuses
(a lone surrogate, sent escaped) comes back as its own 422 ``{ok, text}``."""

from __future__ import annotations

import json
from typing import Any

import httpx
from fastapi import APIRouter
from pydantic import BaseModel, ValidationError
from starlette.responses import JSONResponse

from auto_research import run_access
from ui.server.models import AnnounceBody, AnswerBody, Refused, StatusBody, SteerBody, TalkReply

#: The longest the server waits on the run's socket for each step of a call (s; httpx's connect, write and
#: read timeouts): a ``/status`` runs the status monitor, a model loop over the ledger, before it answers.
TALK_TIMEOUT_S = 300.0

router = APIRouter(prefix="/api/runs/{run_id}")

_TALK = {"model": TalkReply}
_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"description": "The run took the call; its words."},
    404: {"model": Refused, "description": "No such run (no ledger under this id)."},
    409: {**_TALK, "description": "The run refused the call, or it is not running; its words or ours."},
    500: {**_TALK, "description": "The run's own fault while taking the call; its words."},
    502: {**_TALK, "description": "The run's socket broke off or answered with no {ok, text}."},
    504: {**_TALK, "description": f"The run did not answer within {TALK_TIMEOUT_S:g} s; it may still act."},
}


def _said(status: int, ok: bool, text: str) -> JSONResponse:
    return JSONResponse(TalkReply(ok=ok, text=text).model_dump(), status)


async def _talk(run_id: str, call: str, body: BaseModel | None) -> JSONResponse:
    """Send ``body`` (``{}`` for none) to the run's ``/<call>`` and return its reply, status and words as they
    came; our own words for a run absent, not running, silent or answering out of contract."""
    try:
        client = run_access.connect(run_id)
    except OSError:  # no record folder to reach the socket through
        return _unreachable(run_id)
    try:
        async with client:
            # ASCII JSON: a lone surrogate the browser escaped stays an escape (httpx's ``json=`` cannot encode it).
            answer = await client.post(f"/{call}", content=json.dumps(body.model_dump() if body else {}),
                                       headers={"content-type": "application/json"}, timeout=TALK_TIMEOUT_S)
    except httpx.ConnectTimeout:
        return _said(504, False, f"Run {run_id} did not take /{call} within {TALK_TIMEOUT_S:g} s. Nothing was sent.")
    except httpx.ConnectError:
        return _unreachable(run_id)
    except httpx.TimeoutException:
        return _said(504, False, f"Run {run_id} did not answer /{call} within {TALK_TIMEOUT_S:g} s. "
                                 "It may still act on it.")
    except httpx.TransportError as exc:
        return _said(502, False, f"Run {run_id} broke off /{call} before answering ({type(exc).__name__}). "
                                 "It may have acted on it.")
    try:
        reply = TalkReply.model_validate_json(answer.content)
    except ValidationError:
        return _said(502, False, f"Run {run_id} answered /{call} (HTTP {answer.status_code}) in a form this server "
                                 "could not read.")
    return JSONResponse(reply.model_dump(), answer.status_code)


def _unreachable(run_id: str) -> JSONResponse:
    """No socket answered: 404 for a run with no ledger, else 409 saying whether its process lives."""
    if not run_access.ledger_path(run_id).is_file():
        return JSONResponse(Refused(reason=f"no run {run_id}").model_dump(), 404)
    if run_access.is_running(run_id):
        return _said(409, False, f"Run {run_id} is running, but its connection to this page does not answer. "
                                 "It may not be open yet, or it could not open.")
    return _said(409, False, f"Run {run_id} is not running.")


@router.post("/answer", response_model=TalkReply, responses=_RESPONSES)
async def answer(run_id: str, body: AnswerBody) -> JSONResponse:
    """The human's answer to the run's open question ``query_id`` (the first answer from any front-end wins)."""
    return await _talk(run_id, "answer", body)


@router.post("/steer", response_model=TalkReply, responses=_RESPONSES)
async def steer(run_id: str, body: SteerBody) -> JSONResponse:
    """A steer to the unit instance ``to`` (production's ``/steer``)."""
    return await _talk(run_id, "steer", body)


@router.post("/announce", response_model=TalkReply, responses=_RESPONSES)
async def announce(run_id: str, body: AnnounceBody) -> JSONResponse:
    """The human's words to the whole team (production's ``/announce``): every live agent reads them at its
    next step (the user's ruling 2026-12-17)."""
    return await _talk(run_id, "announce", body)


@router.post("/status", response_model=TalkReply, responses=_RESPONSES)
async def status(run_id: str, body: StatusBody | None = None) -> JSONResponse:
    """The run's status, answering ``question`` (empty or no body: a plain status)."""
    return await _talk(run_id, "status", body or StatusBody())


@router.post("/stop", response_model=TalkReply, responses=_RESPONSES)
async def stop(run_id: str) -> JSONResponse:
    """Stop the run (production's ``/stop``); answers once the run acknowledged it."""
    return await _talk(run_id, "stop", None)


__all__ = ["TALK_TIMEOUT_S", "router"]

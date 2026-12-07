"""The UI server's read and act routes (step 6b, row S4; contract C; ``ui/server/DOCS.md``): runs, a unit's
session, a report's files, the design forms, the launch check, launch and resume. Each is a thin route over
``auto_research.run_access`` (contract B): its answer what ``run_access`` returns, a typed refusal its HTTP
status. A route that blocks is a plain ``def`` (FastAPI runs it in its threadpool)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response
from starlette.staticfiles import StaticFiles

from auto_research import run_access
from auto_research.schemas import ResearchRequest
from auto_research.schemas.run_view import Channel, Problem, RunSummary, SessionView
from ui.server.models import CheckBody, Duplicate, LaunchBody, Launched, Problems, Refused

router = APIRouter(prefix="/api")

#: A launch or resume decides "is there a run under this id" and starts one: held by one request at a time,
#: so two requests from this server never start two backends on one ledger.
_ACTING = threading.Lock()
#: The keys of a ``run.report`` line naming a published file; the report's folder holds them all.
_REPORT_FILES = ("jsonl", "tex", "pdf", "html")
_ABSENT = {404: {"model": Refused, "description": "No such run (no ledger under this id)."}}


def _reason(status: int, reason: str) -> JSONResponse:
    return JSONResponse(Refused(reason=reason).model_dump(), status)


def _no_run(run_id: str) -> JSONResponse:
    return _reason(404, f"no run {run_id}")


def _exists(run_id: str) -> bool:
    """Whether the run has a ledger (``run_summary``'s ``absent`` otherwise)."""
    return run_access.ledger_path(run_id).is_file()


# ── runs ─────────────────────────────────────────────────────────────────────────────────────


@router.get("/runs")
def list_runs() -> list[RunSummary]:
    """Every run with a ledger, newest started first."""
    return run_access.runs()


@router.get("/runs/{run_id}", response_model=RunSummary, responses=_ABSENT)
def run_summary(run_id: str) -> Any:
    summary = run_access.run_summary(run_id)
    return _no_run(run_id) if summary.state == "absent" else summary


@router.get("/runs/{run_id}/units/{instance}/session", response_model=SessionView, responses=_ABSENT)
def session(run_id: str, instance: str) -> Any:
    """A unit's whole recorded conversation, turn by turn (no turns for an instance the run never had)."""
    return run_access.session(run_id, instance) if _exists(run_id) else _no_run(run_id)


def _report_folder(run_id: str, version: int) -> Path | None:
    """The folder of report ``version``'s files, as its ``run.report`` line names them; ``None`` when
    the run, the version or a single folder is not there."""
    if not _exists(run_id):
        return None
    for data in run_access.reports(run_id):
        if data.get("version") == version:
            folders = {Path(data[key]).parent for key in _REPORT_FILES if data.get(key)}
            return folders.pop() if len(folders) == 1 else None
    return None


@router.get("/runs/{run_id}/reports/{version}/{path:path}", response_class=Response,
            responses={200: {"description": "The report's file."}, **_ABSENT})
async def report_file(run_id: str, version: int, path: str, request: Request) -> Response:
    """A file under report ``version``'s folder (``StaticFiles``' lookup keeps the path inside it); its
    CSP is the report's own (``security.csp_for``)."""
    folder = await run_in_threadpool(_report_folder, run_id, version)
    if folder is None:
        return _reason(404, f"no report {version} in run {run_id}")
    try:
        return await StaticFiles(directory=folder, check_dir=False).get_response(path, request.scope)
    except HTTPException:  # not found, or unreadable (Starlette says 401, which the web reads as signed out)
        return _reason(404, f"no file {path} in report {version}")


# ── design ───────────────────────────────────────────────────────────────────────────────────


@router.get("/design/schemas")
def design_schemas() -> dict[str, dict[str, Any]]:
    """The JSON Schemas of a topology, a seat and a unit definition, by model name."""
    return run_access.schemas()


@router.get("/design/templates")
def design_templates() -> dict[str, dict[str, Any]]:
    """Each definition a seat may instantiate, by name."""
    return run_access.templates()


@router.get("/design/models")
def design_models() -> dict[str, list[str]]:
    """Each model role and its members' names, in order."""
    return run_access.models()


@router.get("/design/default-topology")
def design_default_topology() -> dict[str, Any]:
    """The team a launch with no topology runs."""
    return run_access.default_topology()


@router.get("/design/channels")
def design_channels() -> list[Channel]:
    """The human channels a run may be launched with, and whether each can run here."""
    return run_access.channels()


@router.get("/design/seat-schema")
def design_seat_schema() -> dict[str, Any]:
    """A seat's JSON Schema restricted to what a seat may edit."""
    return run_access.seat_schema()


@router.get("/design/runs/{run_id}/topology", response_model=dict[str, Any],
            responses={404: {"model": Refused, "description": "No such run, or none recorded a topology."}})
def design_run_topology(run_id: str) -> Any:
    """The topology the run's launch recorded."""
    if not _exists(run_id):
        return _no_run(run_id)
    topology = run_access.run_topology(run_id)
    return _reason(404, f"run {run_id} recorded no topology") if topology is None else topology


def _problems(body: CheckBody) -> list[Problem]:
    """The launch's problems with ``body``: a channel ``run_access.channels`` does not offer here, then
    the launch's model-free checks (``run_access.check``), each path a pointer into the body."""
    channel = body.channel or "ui"
    offered = {c.name: c for c in run_access.channels()}
    found = []
    if channel not in offered:
        found.append(Problem(path="/channel", message=f"no channel {channel}; one of {', '.join(offered)}"))
    elif not offered[channel].available:
        found.append(Problem(path="/channel", message=f"channel {channel} cannot run here: {offered[channel].why}"))
    return found + run_access.check(body.request, body.topology, channel)


@router.post("/design/check", response_model=list[Problem],
             responses={500: {"model": Refused, "description": "The check did not run."}})
def design_check(body: CheckBody) -> Any:
    """What the launch would refuse in ``body``; empty when it would pass the checks."""
    try:
        return _problems(body)
    except RuntimeError as exc:  # the check's process did not answer (``run_access.check``)
        return _reason(500, str(exc))


# ── act ──────────────────────────────────────────────────────────────────────────────────────


@router.post("/runs", status_code=201, response_model=Launched,
             responses={409: {"model": Duplicate, "description": "A run already holds this id."},
                        422: {"model": Problems}, 500: {"model": Refused, "description": "The check did not run."}})
def launch(body: LaunchBody) -> Any:
    """Check ``body`` (any problem: 422, nothing started), then start a detached run under ``run_id``,
    a fresh id (``new_id``) or production's id for this request and topology."""
    try:
        problems = _problems(body)
    except RuntimeError as exc:
        return _reason(500, str(exc))
    if problems:
        return JSONResponse(Problems(problems=problems).model_dump(), 422)
    request = ResearchRequest.model_validate(body.request)
    try:
        with _ACTING:
            run_id = run_access.launch(request, body.topology, channel=body.channel or "ui", run_id=body.run_id,
                                       new_id=body.new_id)
    except run_access.LaunchDuplicate as exc:
        duplicate = Duplicate(duplicate=exc.state, run_id=exc.run_id, run_state=exc.run_state)  # type: ignore[arg-type]
        return JSONResponse(duplicate.model_dump(), 409)
    return Launched(run_id=run_id)


@router.post("/runs/{run_id}/resume", status_code=202, response_model=Launched,
             responses={409: {"model": Refused, "description": "The resume was refused, with its reason."},
                        **_ABSENT})
def resume(run_id: str) -> Any:
    """Re-launch a stopped or died run on the human channel its launch recorded."""
    if not _exists(run_id):
        return _no_run(run_id)
    try:
        with _ACTING:
            run_access.resume(run_id)
    except run_access.ResumeRefusedError as exc:
        return _reason(409, exc.reason)
    return Launched(run_id=run_id)


__all__ = ["router"]

"""The UI server's read and act routes (step 6b, row S4; contract C; ``ui/server/DOCS.md``): runs, a unit's
session, a report's files, the design forms, the launch check, launch and resume. Each is a thin route over
``auto_research.run_access`` (contract B): its answer what ``run_access`` returns, a typed refusal its HTTP
status. A route that blocks is a plain ``def`` (FastAPI runs it in its threadpool)."""

from __future__ import annotations

import json
import threading
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response
from starlette.staticfiles import StaticFiles

from auto_research import run_access
from auto_research.schemas import ResearchRequest, Topology
from auto_research.schemas.run_view import Channel, PlainSegment, Problem, RunSummary, SessionEntry
from ui.server.fold import AUTHOR_CHAIN, FILING_EVENT, LINK_OPEN, LINK_REOPEN, RUN_START, link_activity, link_brief
from ui.server.models import (
    CheckBody,
    DesignSchemas,
    Duplicate,
    LaunchBody,
    Launched,
    LinkActivity,
    LinkBrief,
    Models,
    Problems,
    Refused,
    RunListItem,
    Templates,
    UnitSession,
    UnitSessionEntry,
    UnitSessionTurn,
)

router = APIRouter(prefix="/api")

#: A launch or resume decides "is there a run under this id" and starts one: held by one request at a time,
#: so two requests from this server never start two backends on one ledger.
_ACTING = threading.Lock()
_ABSENT = {404: {"model": Refused, "description": "No such run (no ledger under this id)."}}


def _reason(status: int, reason: str) -> JSONResponse:
    return JSONResponse(Refused(reason=reason).model_dump(), status)


def _no_run(run_id: str) -> JSONResponse:
    return _reason(404, f"no run {run_id}")


def _exists(run_id: str) -> bool:
    """Whether the run has a ledger (``run_summary``'s ``absent`` otherwise)."""
    return run_access.ledger_path(run_id).is_file()


# ── runs ─────────────────────────────────────────────────────────────────────────────────────


#: Who asks the launch ping (``hitl.router.PREFLIGHT``): answered on its channel only, never awaiting the browser.
PREFLIGHT = "preflight"


def _waiting(summary: RunSummary) -> int:
    """What awaits the human in ``summary``'s run: its open questions and reports but the launch ping, while its
    process holds the run's lock (``running``: ``run_summary`` read ``run_access.is_running`` first, so the
    count agrees with the state shown); 0 otherwise, so a run that does not run has no ledger read for it."""
    if summary.state != "running":
        return 0
    return sum(1 for query in run_access.open_questions(summary.id) if query.open and query.asked_by != PREFLIGHT)


def _launching(summary: RunSummary) -> bool:
    """Whether the run's process holds its lock and the ledger holds no ``run.start`` yet: its launch is
    checking (a resume's ledger holds the first start already). Read only for a run that runs."""
    if summary.state != "running":
        return False
    rows, _ = run_access.rows_from(summary.id, 0, needles=(f'"{RUN_START}"',))
    return not any(row.get("event") == RUN_START for row in rows)


def _item(summary: RunSummary) -> RunListItem:
    return RunListItem(**dict(summary), waiting=_waiting(summary), launching=_launching(summary))


@router.get("/runs")
def list_runs() -> list[RunListItem]:
    """Every run with a ledger, newest started first, each with what awaits the human (:func:`_waiting`) and
    whether its launch is still running (:func:`_launching`)."""
    return [_item(summary) for summary in run_access.runs()]


@router.get("/runs/{run_id}", response_model=RunListItem, responses=_ABSENT)
def run_summary(run_id: str) -> Any:
    """One run as the list shows it. A run whose process holds its lock before its first ledger line (the
    store starts first) reads running and launching, not absent."""
    summary = run_access.run_summary(run_id)
    if summary.state == "absent":
        # The lock is read after the ledger: a run that wrote its first line between the two reads is found.
        if not run_access.is_running(run_id):
            return _no_run(run_id)
        summary = run_access.run_summary(run_id)
        return _item(summary) if summary.state != "absent" else RunListItem(id=run_id, state="running",
                                                                           launching=True)
    return _item(summary)


@router.get("/runs/{run_id}/units/{instance}/session", response_model=UnitSession, responses=_ABSENT)
def session(run_id: str, instance: str) -> Any:
    """A unit's whole recorded conversation, turn by turn (no turns for an instance the run never had):
    ``run_access.session``'s, each task's brief and each toolkit tool's name added (:func:`_unit_session`)."""
    return _unit_session(run_id, instance) if _exists(run_id) else _no_run(run_id)


#: The lines ``link_activity`` folds (the coder's lines, the link's open and reopen), so the route parses no other.
_LINK_NEEDLES = ('"coder.', f'"{LINK_OPEN}"', f'"{LINK_REOPEN}"')


@router.get("/runs/{run_id}/links/{link:path}/activity", response_model=LinkActivity, responses={
    404: {"model": Refused, "description": "No such run, or no such coding link in it."}})
def activity(run_id: str, link: str, after: int | None = Query(
        default=None, ge=0, description="Only the entries written or completed after this ledger sequence "
                                        "(a tool use whose result came after it is one).")) -> Any:
    """What a coding link's coder did, in ledger order: its texts and its tool uses with their results
    (``fold.link_activity``). ``link`` is the link's id, ``<group>#<brief_id>`` (a group holds a ``/``: the
    id is URL-encoded, and read to the route's end)."""
    if not _exists(run_id):
        return _no_run(run_id)
    rows, _ = run_access.rows_from(run_id, 0, needles=_LINK_NEEDLES)
    found = link_activity(rows, link, after)
    return found if found is not None else _reason(404, f"no link {link} in run {run_id}")


#: The lines ``link_brief`` folds (the links' opens, the holders' filings and their ``author_chain`` calls).
_BRIEF_NEEDLES = (f'"{LINK_OPEN}"', f'"{FILING_EVENT}"', f'"{AUTHOR_CHAIN}"')


@router.get("/runs/{run_id}/links/{link:path}/brief", response_model=LinkBrief, responses={
    404: {"model": Refused, "description": "No such run, or no such coding link in it."}})
def brief(run_id: str, link: str) -> Any:
    """A coding link's brief as its holder filed it, read from the holder's ``author_chain`` call row on the
    ledger (``fold.link_brief``), so a compaction of the holder's session does not hide it. ``link`` is the
    link's id, URL-encoded as for its activity."""
    if not _exists(run_id):
        return _no_run(run_id)
    rows, _ = run_access.rows_from(run_id, 0, needles=_BRIEF_NEEDLES)
    found = link_brief(rows, link)
    return found if found is not None else _reason(404, f"no link {link} in run {run_id}")


#: The history part a tool result's ledger line carries (``agents.history``: ``data.history.part``).
_RESULT_PART = "tool_result"


def _unit_session(run_id: str, instance: str) -> UnitSession:
    """``run_access.session`` with each entry's ``brief`` (:func:`_brief`) and ``title`` (:func:`_titles`)."""
    view = run_access.session(run_id, instance)
    titles, results = _titles(run_id, instance)

    def title(turn: Any, shared: Counter[tuple[str, str | None]], entry: SessionEntry) -> str | None:
        """A call's title by its own turn's result line; a call an earlier turn made (a turn's seed carries
        it) by its call id, when one result line of the unit names that id. A call id twice in the turn's
        entries (a scripted model's ids repeat across turns) has none: which call it is cannot be told."""
        if entry.kind not in ("tool_call", "tool_result") or not entry.call_id:
            return None
        if shared[(entry.kind, entry.call_id)] > 1:
            return None
        if (turn.id, entry.call_id) in titles:
            return titles[(turn.id, entry.call_id)]
        return titles.get((None, entry.call_id)) if results.get(entry.call_id) == 1 else None

    return UnitSession(run_id=view.run_id, instance=view.instance, cost_usd=view.cost_usd, turns=[
        UnitSessionTurn(id=turn.id, event=turn.event, task_receipt=turn.task_receipt, entries=[
            UnitSessionEntry(**dict(entry), brief=_brief(entry), title=title(turn, shared, entry))
            for entry in turn.entries])
        for turn, shared in ((turn, Counter((e.kind, e.call_id) for e in turn.entries)) for turn in view.turns)])


def _brief(entry: SessionEntry) -> list[Any] | None:
    """A task's brief as its receiver read it: a ``user`` entry whose text is the task the runtime sends (its
    payload's JSON, ``agents.roles._payload_text``: an object with ``your_turn``) holding a ``brief``. The brief
    is the text the receiver read there (a ⟦ ⟧ its writer typed already printed as a bracket; the runtime draws
    no box in a brief), so it is one plain segment."""
    if entry.kind != "user" or not entry.segments or not all(isinstance(s, PlainSegment) for s in entry.segments):
        return None
    try:
        task = json.loads("".join(s.text for s in entry.segments))
    except ValueError:
        return None
    if not isinstance(task, dict) or "your_turn" not in task or not isinstance(task.get("brief"), str) \
            or not task["brief"]:
        return None
    return [PlainSegment(text=task["brief"])]


def _titles(run_id: str, instance: str) -> tuple[dict[tuple[str | None, str], str | None], dict[str, int]]:
    """Each tool call's own name in ``instance``'s turns, from its result's ledger line (a history part
    ``tool_result``): by (turn, call id) and by ``(None, call id)``, and how many result lines name each call
    id. The name is read from the receipt the line names (``data.history.result_receipt``), whose producer is
    the tool's manifest key ``<toolkit>.<package>.<tool>`` when the receipt records its toolkit; any other
    call (a harness tool, a result that minted no toolkit receipt) has none."""
    rows, _ = run_access.rows_from(run_id, 0)
    lookup = run_access.receipts(run_id)
    titles: dict[tuple[str | None, str], str | None] = {}
    results: dict[str, int] = {}
    for row in rows:
        data = row.get("data")
        history = data.get("history") if isinstance(data, Mapping) else None
        if row.get("actor") != instance or not isinstance(history, Mapping) or history.get("part") != _RESULT_PART \
                or not data.get("tool_call_id"):
            continue
        call_id, turn = str(data["tool_call_id"]), history.get("turn")
        handle = history.get("result_receipt")
        receipt = lookup.get(str(handle)) if handle else None
        name = receipt.produced_by.rsplit(".", 1)[-1] if receipt is not None and receipt.toolkit \
            and receipt.produced_by.startswith(f"{receipt.toolkit}.") else None
        titles[(str(turn) if turn else None, call_id)] = name
        titles[(None, call_id)] = name
        results[call_id] = results.get(call_id, 0) + 1
    return titles, results


def _report_folder(run_id: str, version: int) -> Path | None:
    """Report ``version``'s folder (``run_access.report_folder``) once a ``run.report`` line published it;
    ``None`` for a run with no ledger or a version not published (its folder may hold a draft's files)."""
    if not _exists(run_id) or not any(data.get("version") == version for data in run_access.reports(run_id)):
        return None
    return run_access.report_folder(run_id, version)


@router.get("/runs/{run_id}/reports/{version}/{path:path}", response_class=Response,
            responses={200: {"description": "The report's file."}, **_ABSENT})
async def report_file(run_id: str, version: int, path: str, request: Request) -> Response:
    """A file under published report ``version``'s folder (``StaticFiles``' lookup keeps the path inside
    it); its CSP is the report's own (``security.csp_for``)."""
    folder = await run_in_threadpool(_report_folder, run_id, version)
    if folder is None:
        return _reason(404, f"no report {version} in run {run_id}")
    try:
        return await StaticFiles(directory=folder, check_dir=False).get_response(path, request.scope)
    except HTTPException:  # not found, or unreadable (Starlette says 401, which the web reads as signed out)
        return _reason(404, f"no file {path} in report {version}")


# ── design ───────────────────────────────────────────────────────────────────────────────────


@router.get("/design/schemas", response_model=DesignSchemas)
def design_schemas() -> Any:
    """The JSON Schemas of a topology, a seat and a unit definition, by model name."""
    return run_access.schemas()


@router.get("/design/templates", response_model=Templates)
def design_templates() -> Any:
    """Each definition a seat may instantiate, by name."""
    return run_access.templates()


@router.get("/design/models", response_model=Models)
def design_models() -> Any:
    """Each model role and its members' names, in order."""
    return run_access.models()


@router.get("/design/default-topology", response_model=Topology)
def design_default_topology() -> Any:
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


@router.get("/design/runs/{run_id}/topology", response_model=Topology,
            responses={404: {"model": Refused, "description": "No such run, or none recorded a topology."},
                       409: {"model": Refused, "description": "The run recorded its topology in an older shape, "
                                                              "which today's Topology does not read."}})
def design_run_topology(run_id: str) -> Any:
    """The topology the run's launch recorded."""
    if not _exists(run_id):
        return _no_run(run_id)
    topology = run_access.run_topology(run_id)
    if topology is None:
        return _reason(404, f"run {run_id} recorded no topology")
    try:  # main's ruling Q2: a run launched under an older shape is said so, never a 500 from the response's check
        return Topology.model_validate(topology)
    except ValidationError as exc:
        return _reason(409, f"run {run_id} recorded its topology in an older shape, which today's topology does "
                            f"not read ({exc.error_count()} problem(s), first: {_first_problem(exc)})")


def _first_problem(exc: ValidationError) -> str:
    """The first of ``exc``'s problems as ``<pointer>: <message>``."""
    error = exc.errors()[0]
    return f"{_pointer('', error['loc']) or '/'}: {error['msg']}"


def _problems(body: CheckBody) -> list[Problem]:
    """The launch's model-free problems with ``body`` (``run_access.check``, the channel included), each
    path a pointer into the body."""
    return run_access.check(body.request, body.topology, body.channel or "ui")


def _pointer(prefix: str, parts: tuple[Any, ...] | list[Any]) -> str:
    """``prefix`` followed by a JSON pointer (RFC 6901) of ``parts`` (``app._pointer``'s rule)."""
    return prefix + "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


#: The body field a model the launch reads stands for, by the model's name (pydantic's ``ValidationError.title``).
_READ_AS = {ResearchRequest.__name__: "/request", Topology.__name__: "/topology"}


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
                        422: {"model": Problems},
                        500: {"model": Refused, "description": "The check did not run, or the run's backend did not "
                                                               "start or held no run lock in time, when it may still "
                                                               "be starting (run_access.LaunchFailed: its reason)."}})
def launch(body: LaunchBody) -> Any:
    """Check ``body`` (any problem: 422, nothing started), then start a detached run under ``run_id``,
    a fresh id (``new_id``) or production's id for this request and topology. A refusal of the launch's own
    (``LaunchRefused``, or a request it cannot read) is a 422 at its path; a backend that died at its start
    a 500 with why (``run_access.LaunchFailed``)."""
    try:
        problems = _problems(body)
    except RuntimeError as exc:
        return _reason(500, str(exc))
    if problems:
        return _refused(problems)
    try:
        with _ACTING:
            run_id = run_access.launch(body.request, body.topology, channel=body.channel or "ui",
                                       run_id=body.run_id, new_id=body.new_id)
    except run_access.LaunchDuplicate as exc:
        duplicate = Duplicate(duplicate=exc.state, run_id=exc.run_id, run_state=exc.run_state)  # type: ignore[arg-type]
        return JSONResponse(duplicate.model_dump(), 409)
    except run_access.LaunchRefused as exc:
        return _refused([Problem(path=exc.path, message=exc.message)])
    except ValidationError as exc:  # the launch reading the request (or topology) mapping
        if exc.title not in _READ_AS:
            raise
        return _refused([Problem(path=_pointer(_READ_AS[exc.title], error["loc"]), message=error["msg"])
                         for error in exc.errors()])
    except run_access.LaunchFailed as exc:  # the backend did not start, died, or held no lock within the wait
        return _reason(500, exc.reason)
    return Launched(run_id=run_id)


def _refused(problems: list[Problem]) -> JSONResponse:
    return JSONResponse(Problems(problems=problems).model_dump(), 422)


@router.post("/runs/{run_id}/resume", status_code=202, response_model=Launched,
             responses={409: {"model": Refused, "description": "The resume was refused, with its reason."},
                        500: {"model": Refused, "description": "The run's backend did not start or held no run "
                                                               "lock in time, when it may still be starting "
                                                               "(run_access.LaunchFailed: its reason)."},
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
    except run_access.LaunchFailed as exc:
        return _reason(500, exc.reason)
    return Launched(run_id=run_id)


__all__ = ["router"]

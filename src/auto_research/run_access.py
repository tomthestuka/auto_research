"""The one runtime module the UI server imports (step 6b, contract B): a run's state, records and actions.

It **gathers** production's own functions and re-implements none: paths from ``sandbox.workspace``, the
ledger through ``monitor.events.read_rows``, a run's launch and resume refusal from ``graph.router``, a
unit's conversation from ``agents.history``, open questions from ``hitl.router.open_queries`` and the
router's fold (``graph.router.route_replay``), cited values in their boxes from
``provenance.bindings.text_segments``, the design forms from the schemas and the configuration, and a
launch or resume through ``graph.detached``'s launcher (a detached ``python -m auto_research``). Every
return is a JSON-ready model of ``schemas.run_view`` or plain JSON data.

A run's state (:func:`run_summary`) is read from its process and its ledger alone: ``running`` while its
process lives (:func:`is_running`), else the last ``run.end`` line (``monitor.events.RUN_END``), a refused
attempt's skipped; a ledger whose last row is no ``run.end`` reads ``died``.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from auto_research.monitor.events import END_STATUSES, RUN_END, ledger_end, read_rows
from auto_research.sandbox.workspace import ledger_dir, resolve_record, run_dir
from auto_research.schemas.run_view import (
    Channel,
    OpenQuestion,
    PlainSegment,
    Problem,
    RunSummary,
    SessionEntry,
    SessionTurn,
    SessionView,
)

#: The ledger's file name under the run's record folder.
LEDGER = "monitor.jsonl"
#: The UI socket's file name under the run's record folder (row U serves it).
SOCKET = "ui.sock"
#: A coding agent's question to the human (``sandbox.merge_flow``), its ``query_id`` recorded since row L.
CODER_ASKED = "coder.ask_human"
#: The line closing a coding agent's question on an unattended run (no human to answer it).
CODER_UNATTENDED = "coder.ask_human.unattended"
#: The ``run.end`` status of an attempt refused before it ran: it leaves the run as its last other end says.
_REFUSED = "refused"


class LaunchDuplicate(RuntimeError):
    """A launch at an id a run already holds (its ledger has a ``run.start``, or its process holds the lock):
    ``state`` ``running`` while it runs, else ``finished`` (it exists and is not running); ``run_state`` what
    :func:`run_summary` reads it as when it is not running (``stopped``, ``died``, ``failed``, ``finished``;
    review B-13), so a caller can offer to resume it; ``None`` while it runs."""

    def __init__(self, state: str, run_id: str, run_state: str | None = None) -> None:
        self.state, self.run_id, self.run_state = state, run_id, run_state
        super().__init__(f"run {run_id} already exists ({run_state or state})")


class LaunchRefused(ValueError):
    """A launch refused before anything ran, for a problem in what was given: ``path`` a JSON pointer into
    the launch's ``{request, topology, channel, run_id}`` (``/run_id``, ``/channel``), ``message`` why. The
    one refusal type for a launch problem that names a path (the UI answers it 422)."""

    def __init__(self, path: str, message: str) -> None:
        self.path, self.message = path, message
        super().__init__(f"{path}: {message}")


class ResumeRefusedError(RuntimeError):
    """A resume refused before anything ran: ``reason`` says why (production's own words where it has them)."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class LaunchFailed(RuntimeError):
    """A launch or resume whose detached backend was not seen taking the run up: the start helper failed
    (``OSError``), exited non-zero (``subprocess.CalledProcessError``) or did not answer within its 60 s
    (``subprocess.TimeoutExpired``), or the backend died before it held the run's lock, or held none within
    ``run_launch_wait_s`` (``graph.detached.RunDied``; then it may still be starting, and the runs list will
    show it). ``reason`` says why; ``str(exc)`` is ``reason``. The one type for every way the start fails
    (main's ruling, ui_server review S4b F2)."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _start_failure(exc: BaseException) -> LaunchFailed:
    """``exc``, raised starting a detached backend, as :class:`LaunchFailed` with why."""
    if isinstance(exc, subprocess.TimeoutExpired):
        return LaunchFailed(f"the run's backend did not start: its start helper did not answer within "
                            f"{exc.timeout:g} s")
    if isinstance(exc, subprocess.CalledProcessError):
        said = (exc.stderr or exc.stdout or "")
        said = said.decode("utf-8", errors="replace") if isinstance(said, bytes) else said
        return LaunchFailed(f"the run's backend did not start: its start helper exited {exc.returncode}"
                            + (f": {said.strip()[-2000:]}" if said.strip() else ""))
    if isinstance(exc, OSError):
        return LaunchFailed(f"the run's backend did not start: {exc}")
    return LaunchFailed(str(exc))  # ``RunDied``: its own words, naming the run, why and its log


def _start_errors() -> tuple[type[BaseException], ...]:
    """What starting a detached backend raises when it does not start (each read as :class:`LaunchFailed`)."""
    from auto_research.graph.detached import RunDied

    return (RunDied, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired)


# -- paths and identity ----------------------------------------------------------------------------


def ledger_path(run_id: str) -> Path:
    """The run's ledger (``monitor.jsonl``), where production reads it (``workspace.resolve_record``)."""
    return resolve_record(run_id, LEDGER)


def socket_path(run_id: str) -> Path:
    """The run's UI socket (``ui.sock`` in its record folder)."""
    return ledger_dir(run_id) / SOCKET


def report_folder(run_id: str, version: int) -> Path:
    """The folder the router published report ``version`` of the run in (``graph.router.version_path``, the
    folder ``version_dir`` makes), created by nothing here; an unsafe ``run_id`` is refused (``ValueError``,
    ``graph.detached.check_run_id``)."""
    from auto_research.graph.detached import check_run_id
    from auto_research.graph.router import version_path

    return version_path(check_run_id(run_id), int(version))


def connect(run_id: str) -> Any:
    """An ``httpx.AsyncClient`` speaking to the run's UI socket (:data:`SOCKET`, row U), its own async
    context manager (``async with connect(run_id) as client``). It reaches the socket through its folder's
    descriptor, as the run binds it (``hitl.ui.RunSocket.start``), so any depth of record folder works
    (a Unix socket's address holds at most 107 bytes); the descriptor is closed with the client. Raises
    ``OSError`` when the run's record folder does not exist."""
    import os

    import httpx

    path = socket_path(run_id)

    class _RunClient(httpx.AsyncClient):
        def __init__(self) -> None:
            self._folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                super().__init__(transport=httpx.AsyncHTTPTransport(uds=f"/proc/self/fd/{self._folder}/{path.name}"),
                                 base_url="http://run")
            except BaseException:
                os.close(self._folder)
                raise

        async def aclose(self) -> None:
            try:
                await super().aclose()
            finally:
                self._release()

        async def __aexit__(self, *exc: Any) -> None:  # httpx's own exit closes its transport, not aclose()
            try:
                await super().__aexit__(*exc)
            finally:
                self._release()

        def _release(self) -> None:
            if self._folder is not None:
                os.close(self._folder)
                self._folder = None

    return _RunClient()


def run_id_for(request: Any, topology: Any) -> str:
    """The id a detached launch of ``request`` on ``topology`` takes (``graph.detached.resolve_run_id``,
    ``auto``): the same request and team reconnect to the same run."""
    from auto_research.graph.detached import resolve_run_id

    return resolve_run_id(request, "auto", topology=topology)


def new_run_id() -> str:
    """A fresh run id (32 hex characters): the one function a run's id is minted with (``run_research``)."""
    return uuid.uuid4().hex


# -- state -----------------------------------------------------------------------------------------


def is_running(run_id: str) -> bool:
    """Whether the run's process lives: it holds the run's lock (``run_lock.held``, the kernel's answer)."""
    from auto_research import run_lock

    return run_lock.held(run_id)


def _rows(run_id: str) -> list[dict[str, Any]]:
    path = ledger_path(run_id)
    return list(read_rows(path, end=ledger_end(path)))


#: The ``run.end`` statuses a run that ended reads as its state (``refused`` decides none).
_ENDED = frozenset(END_STATUSES) - {_REFUSED}


def _state(rows: Sequence[Mapping[str, Any]], started: bool) -> tuple[str, str | None]:
    """Where a run that is not running stands, from its ledger ``rows`` (module docstring): its state and
    the error its deciding end names."""
    if not rows or rows[-1].get("event") != RUN_END:
        return "died", None
    ends = [row.get("data") or {} for row in rows if row.get("event") == RUN_END]
    decided = [end for end in ends if end.get("status") != _REFUSED]
    if decided:
        end = decided[-1]
        status = end.get("status")
        if not isinstance(status, str) or status not in _ENDED:  # a status this runtime does not write reads failed, named (main's S1b b)
            return "failed", f"the run's end line names an unknown status {status!r}" + (
                f": {end['error']}" if end.get("error") else "")
        return str(status), end.get("error")
    if started:
        return "died", None  # a started run whose every later attempt was refused never ended
    return "failed", ends[-1].get("error")


def _recorded_request(launched: Mapping[str, Any]) -> Any:
    """The ``ResearchRequest`` a run's ``run.start`` recorded, or ``None`` when today's model does not read it (a
    request recorded in an older shape: no resume reruns it, main's ruling F9)."""
    from pydantic import ValidationError

    from auto_research.schemas import ResearchRequest

    try:
        return ResearchRequest.model_validate(launched.get("request") or {})
    except ValidationError:
        return None


def run_summary(run_id: str) -> RunSummary:
    """One run as its process and ledger say (module docstring); ``absent`` with no ledger."""
    from auto_research.graph.router import REPORT_EVENT, recorded_launch, resume_refusal

    path = ledger_path(run_id)
    if not path.is_file():
        return RunSummary(id=run_id, state="absent")
    # The lock first (review L-4): a run that writes its run.end and exits between the two reads then reads
    # as its end says, never as died.
    running = is_running(run_id)
    rows = _rows(run_id)
    launched = recorded_launch(rows)
    state, error = ("running", None) if running else _state(rows, launched is not None)
    start_row = next((row for row in rows if row.get("event") == "run.start"), rows[0] if rows else {})
    request = (launched or {}).get("request") or {}
    return RunSummary(
        id=run_id,
        question=request.get("question"),
        started=start_row.get("created_at"),
        state=state,  # type: ignore[arg-type]
        attended=(launched or {}).get("human_attended") if launched is not None else None,
        channel=_channel_of(launched) if launched is not None else None,
        cost_usd=rows[-1].get("cost_usd_total") if rows else None,
        error=error,
        resumable=(not running and state != "finished" and launched is not None
                   and _channel_of(launched) is not None and resume_refusal(rows, run_id) is None
                   and _recorded_request(launched) is not None),
        reports=[int(row["data"]["version"]) for row in rows
                 if row.get("event") == REPORT_EVENT and (row.get("data") or {}).get("version") is not None],
    )


def runs() -> list[RunSummary]:
    """Every run with a ledger under the runtime dir (its record folder, or a run folder of the layout
    before 2026-09-14), newest started first."""
    from auto_research.env import runtime_data_dir

    root = runtime_data_dir()
    ids = {path.parent.name for folder in ("ledgers", "runs") for path in (root / folder).glob(f"*/{LEDGER}")}
    summaries = [run_summary(run_id) for run_id in ids]
    return sorted(summaries, key=lambda s: s.started or "", reverse=True)


# -- content ---------------------------------------------------------------------------------------


def rows_from(run_id: str, offset: int, needles: Sequence[str] = ()) -> tuple[list[dict[str, Any]], int]:
    """The ledger's complete lines from byte ``offset`` (``read_rows`` bounded at ``ledger_end``) and the
    offset to read from next: a follower reads each line once, and never a line still being written. With
    ``needles``, only the lines holding one are parsed and returned (the offset still moves past every
    complete line)."""
    path = ledger_path(run_id)
    end = ledger_end(path)
    if end <= offset:
        return [], offset
    return list(read_rows(path, start=offset, end=end, needles=needles)), end


def receipts(run_id: str) -> Any:
    """The run's whole receipt store, as a reader in another process holds it (view is global): read-only,
    writing nothing (``ReceiptStore.at``; the run's own instance when this process holds it)."""
    from auto_research.provenance import ReceiptStore

    # ``ledger_dir/receipts`` is where ``ReceiptStore.for_run`` keeps it (``record_beside``, legacy_ok=False),
    # named here without its mkdir: a reader creates no record folder (review B-12).
    return ReceiptStore.at(ledger_dir(run_id) / "receipts", read_only=True)


def segments(text: str, lookup: Any) -> list:
    """A writer's text as a reader reads it (``provenance.bindings.text_segments``)."""
    from auto_research.provenance.bindings import text_segments

    return text_segments(text, lookup)


def open_questions(run_id: str) -> list[OpenQuestion]:
    """Every question to the human the ledger holds, oldest first: each seat's (``channel.message`` to the
    human; open while ``hitl.router.open_queries`` holds it) and each published report's
    (``run.human.sent``; open until a reply, ``done``, a timeout or an unattended end recorded for its
    version, ``graph.router.route_replay``); and each coding agent's (``coder.ask_human`` with its
    ``query_id``, asked by ``coder``; open until a ``hitl.router.QUERY_CLOSED`` line, or the unattended
    run's ``coder.ask_human.unattended``, names its id, or its process ended: a ``run.end`` after it)."""
    from auto_research.graph.router import HUMAN_SENT, route_replay
    from auto_research.hitl.router import HUMAN, QUERY_CLOSED, open_queries

    rows = _rows(run_id)
    still = {query.query_id for query in open_queries(rows)}
    closed = {str(data["query_id"]) for row in rows if row.get("event") in (*QUERY_CLOSED, CODER_UNATTENDED)
              and isinstance(data := row.get("data"), Mapping) and data.get("query_id")}
    # A coding agent's question lives as long as the process that asked it (review L-3): one asked before a
    # ``run.end`` is closed by it (a stop, an end or a refused attempt; a resume never asks it again).
    ended = [index for index, row in enumerate(rows) if row.get("event") == RUN_END]
    route = route_replay(rows)
    lookup = receipts(run_id)
    found: list[OpenQuestion] = []
    for index, row in enumerate(rows):
        event, data = row.get("event"), row.get("data") or {}
        if not isinstance(data, Mapping):
            continue
        if event == "channel.message" and data.get("to") == HUMAN and data.get("query_id"):
            found.append(OpenQuestion(
                query_id=str(data["query_id"]), asked_by=str(data.get("from") or row.get("actor") or ""),
                text=segments(str(data.get("text") or ""), lookup), asked_at=row.get("created_at"),
                kind="question", open=str(data["query_id"]) in still))
        elif event == CODER_ASKED and data.get("query_id"):
            found.append(OpenQuestion(
                query_id=str(data["query_id"]), asked_by="coder",
                text=segments(str(data.get("message") or ""), lookup), asked_at=row.get("created_at"),
                kind="question", open=str(data["query_id"]) not in closed
                and not any(end > index for end in ended)))
        elif event == HUMAN_SENT and data.get("version") is not None:
            query = data.get("query") or {}
            version = int(data["version"])
            found.append(OpenQuestion(
                query_id=str(query.get("id") or f"report-v{version}"),
                asked_by=str(query.get("asked_by") or row.get("actor") or ""),
                text=segments(str(query.get("message") or ""), lookup), asked_at=row.get("created_at"),
                kind="report", open=version not in route.replies and version not in route.human_end))
    return found


def _entries(message: Any, lookup: Any, delivered: Mapping[str, list]) -> list[SessionEntry]:
    """One rebuilt message as entries: a model's text as segments (written: its citations boxed); a text the
    unit received (a user message, a tool result) as it read it, plain but where it holds a delivered text
    the runtime drew boxes in (:func:`_received`, main's ruling 4); the system prompt as written
    (configuration, whose examples of a box are text); each call and each result."""
    from auto_research.models.types import ModelMessage, ModelResponse, ToolResultMessage

    if isinstance(message, ModelResponse):
        said = [SessionEntry(kind="assistant", segments=segments(message.content, lookup))] if message.content else []
        return said + [SessionEntry(kind="tool_call", name=call.name, call_id=call.id, arguments=dict(call.arguments))
                       for call in message.tool_calls]
    if isinstance(message, ToolResultMessage):
        return [SessionEntry(kind="tool_result", segments=_received(part.content, delivered), name=part.name,
                             call_id=part.tool_call_id, is_error=part.is_error) for part in message.results]
    if isinstance(message, ModelMessage):
        if message.role == "assistant":
            return [SessionEntry(kind="assistant", segments=segments(message.content, lookup))]
        if message.role == "user":
            return [SessionEntry(kind="user", segments=_received(message.content, delivered))]
        return [SessionEntry(kind=message.role, segments=[PlainSegment(text=message.content)])]
    return []


def _delivered(rows: Sequence[Mapping[str, Any]], instance: str) -> dict[str, list]:
    """Every text delivered to ``instance`` with the boxes the runtime drew in it, by the text the unit read
    (``bindings.print_segments`` of the segments its ``inbox.put`` recorded; main's ruling 1)."""
    from auto_research.provenance.bindings import print_segments
    from auto_research.run_control import INBOX_PUT
    from auto_research.schemas.run_view import BoxSegment

    found: dict[str, list] = {}
    for row in rows:
        data = row.get("data")
        if row.get("event") == INBOX_PUT and isinstance(data, Mapping) and data.get("to") == instance \
                and data.get("segments"):
            try:
                parts = [part if part.get("type") == "plain" else
                         BoxSegment.model_validate({k: v for k, v in part.items() if k != "drawn"})
                         for part in data["segments"]]
                found.setdefault(print_segments(data["segments"]), parts)
            except (AttributeError, KeyError, TypeError, ValueError):  # a line this runtime cannot read: plain
                continue
    return {text: parts for text, parts in found.items() if text}


def _received(text: str, delivered: Mapping[str, list]) -> list:
    """A text a unit received, as it read it: plain, but each delivered text it holds (:func:`_delivered`)
    shown by its recorded segments, so a box is only what the runtime drew at a delivery; a ⟦ ⟧ a model
    typed (a tool's output, the compaction record) reads as the plain text it is (main's ruling 4)."""
    from auto_research.schemas.run_view import BoxSegment

    spans: list[tuple[int, int, list]] = []
    for printed, parts in delivered.items():
        at = text.find(printed)
        while at != -1:
            spans.append((at, at + len(printed), parts))
            at = text.find(printed, at + len(printed))
    out: list = []

    def plain(piece: str) -> None:
        if piece:
            if out and isinstance(out[-1], PlainSegment):
                out[-1] = PlainSegment(text=out[-1].text + piece)
            else:
                out.append(PlainSegment(text=piece))

    at = 0
    for start, end, parts in sorted(spans, key=lambda span: (span[0], -span[1])):
        if start < at:
            continue  # inside a delivered text already shown
        plain(text[at:start])
        for part in parts:
            if isinstance(part, BoxSegment):
                out.append(part)
            else:
                plain(str(part.get("text") or ""))
        at = end
    plain(text[at:])
    return out


def session(run_id: str, instance: str) -> SessionView:
    """A unit's whole conversation, turn by turn (``agents.history.turns_for`` over the run's ledger),
    its texts as segments (a delivered text by the segments its delivery recorded), and its spend as
    ``monitor.metrics.run_metrics`` attributes it (review B-8)."""
    from auto_research.agents.history import turns_for
    from auto_research.monitor.metrics import run_metrics

    path = ledger_path(run_id)
    lookup = receipts(run_id)
    turns = turns_for(path, instance) if path.is_file() else {}
    rows = _rows(run_id)
    delivered = _delivered(rows, instance)
    spent = run_metrics(rows)["instances"].get(instance) or {}
    cost = float(spent.get("cost_usd") or 0.0)
    return SessionView(run_id=run_id, instance=instance, cost_usd=cost, turns=[
        SessionTurn(id=turn.id, event=turn.event, task_receipt=turn.task_receipt,
                    entries=[entry for message in turn.messages for entry in _entries(message, lookup, delivered)])
        for turn in turns.values()])


def run_topology(run_id: str) -> dict[str, Any] | None:
    """The topology the run's ``run.start`` recorded (``graph.router.recorded_launch``), or ``None``."""
    from auto_research.graph.router import recorded_launch

    return (recorded_launch(_rows(run_id)) or {}).get("topology")


def reports(run_id: str) -> list[dict[str, Any]]:
    """Each published report version's ``run.report`` data, in order."""
    from auto_research.graph.router import REPORT_EVENT

    return [dict(row.get("data") or {}) for row in _rows(run_id) if row.get("event") == REPORT_EVENT]


# -- design ----------------------------------------------------------------------------------------


def schemas() -> dict[str, dict[str, Any]]:
    """The JSON Schemas of a topology, a seat and a unit definition."""
    from auto_research.schemas import SeatSpec, Topology, UnitDefinition

    return {model.__name__: model.model_json_schema() for model in (Topology, SeatSpec, UnitDefinition)}


def templates() -> dict[str, dict[str, Any]]:
    """Each definition a seat may instantiate (the configuration's ``units/`` less the run's own units,
    ``units.definitions.RUN_ONLY_DEFINITIONS``), by name, as JSON."""
    from auto_research.units.definitions import RUN_ONLY_DEFINITIONS, load_definitions

    return {name: definition.model_dump(mode="json") for name, definition in load_definitions().items()
            if name not in RUN_ONLY_DEFINITIONS}


def models() -> dict[str, list[str]]:
    """Each model role of the registry (``models.yaml``) and its members' names, in order."""
    from auto_research.models import load_registry

    return {role: [member.name for member in group.members]
            for role, group in load_registry().config.roles.items()}


def seat_schema() -> dict[str, Any]:
    """A seat's JSON Schema restricted to what a seat may edit: ``definition`` one of :func:`templates`;
    ``edits`` any unit definition field but ``name`` (``units.seats.seat_definitions`` refuses it), none
    required, ``edits.model`` a unit-facing role (``units.spawn.choosable_members``, the models a parent may
    choose at spawn) whole or by member, ``<role>`` and ``<role>/<member>`` (review B-15)."""
    from auto_research.models import model_role
    from auto_research.schemas import SeatSpec, UnitDefinition
    from auto_research.units.spawn import choosable_members

    seat = SeatSpec.model_json_schema()
    unit = UnitDefinition.model_json_schema()
    fields = {name: dict(spec) for name, spec in unit["properties"].items() if name != "name"}
    members = [name for name, _ in choosable_members()]
    choices = [*dict.fromkeys(model_role(name) for name in members), *members]
    fields["model"] = {**{k: v for k, v in fields["model"].items() if k != "pattern"}, "enum": choices}
    seat["properties"]["definition"] = {**{k: v for k, v in seat["properties"]["definition"].items()
                                           if k != "pattern"}, "enum": sorted(templates())}
    seat["properties"]["edits"] = {**seat["properties"]["edits"], "properties": fields, "additionalProperties": False}
    if unit.get("$defs"):
        seat["$defs"] = {**seat.get("$defs", {}), **unit["$defs"]}
    return seat


def default_topology() -> dict[str, Any]:
    """The team a launch with no topology runs (``graph.runtime.configured_topology``), each seat naming
    its member (``launch_topology``), as JSON."""
    from auto_research.graph.runtime import configured_topology, launch_topology

    return launch_topology(configured_topology()).model_dump(mode="json")


def channels() -> list[Channel]:
    """Every human channel of the one table (``hitl.resolve.CHANNELS``), and whether a detached run may be
    launched on it here (``hitl.resolve.channel_problem``, the launch check's own words in ``why``): not a
    channel the table marks not detached (the terminal's), nor one whose variables are unset where the launch
    finds them (``env.env_names_set``: this process or the ``.env`` it loads; names, never a value)."""
    from auto_research.hitl.resolve import CHANNELS, channel_problem

    return [Channel(name=name, available=(why := channel_problem(name)) is None, why=why) for name in CHANNELS]


def _channel_of(launched: Mapping[str, Any]) -> str | None:
    """The name of the channel a run's ``run.start`` recorded (``human_channel``, its handler's class, read
    through the table: ``hitl.resolve.channel_named``): ``none`` when nobody attended; ``None`` for a channel
    no detached resume reopens (one the table does not hold, or marks not detached: the terminal's), so the
    run is not resumable (review B-6, B-14)."""
    from auto_research.hitl.resolve import CHANNELS, channel_named

    recorded = launched.get("human_channel")
    if not launched.get("human_attended") or recorded is None:
        return "none"
    name = channel_named(recorded)
    return name if name is not None and CHANNELS[name].detached else None


# -- check and actions -----------------------------------------------------------------------------


def _json(value: Any) -> Any:
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


def check(request: Any, topology: Any, channel: str) -> list[Problem]:
    """The launch's model-free checks of ``{request, topology, channel}`` (``python -m auto_research
    --check <file>``, row C, in a process of its own): each problem with a JSON pointer into that object."""
    from auto_research.env import runtime_timeouts

    if isinstance(request, str):
        from auto_research.schemas import ResearchRequest

        request = ResearchRequest(question=request)
    payload = {"request": _json(request), "topology": _json(topology), "channel": channel}
    with tempfile.TemporaryDirectory(prefix="ar-check-") as folder:
        path = Path(folder) / "launch.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        limit = runtime_timeouts().ui_check_s
        try:
            done = subprocess.run([sys.executable, "-m", "auto_research", "--check", str(path)],
                                  capture_output=True, text=True, check=False, timeout=limit)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"the launch check did not answer within {limit:g} s "
                               "(orchestration.yaml ui_check_timeout_s)") from exc
    try:
        found = json.loads(done.stdout)
        problems = [Problem.model_validate(problem) for problem in found]
    except (ValueError, TypeError):
        problems = None
    # exit 0 with no problem, exit 1 with at least one; anything else (a crash exits 1 too) did not check (review B-4)
    if problems is None or done.returncode not in (0, 1) or bool(problems) != (done.returncode == 1):
        raise RuntimeError(f"the launch check did not run (exit {done.returncode}): {done.stderr.strip()[-2000:]}")
    return problems


def launch(request: Any, topology: Any, *, channel: str = "ui", run_id: str | None = None,
           new_id: bool = False) -> str:
    """Start a detached run of ``request`` on ``topology`` (``graph.detached``'s launcher, a topology given
    as data written beside the run's records) attended on ``channel``, and return its id: ``run_id`` when
    given (``graph.detached.resolve_run_id``'s rule: path-safe, ``auto`` the request's own), else a fresh
    one (``new_id``), else :func:`run_id_for`. Raises :class:`LaunchRefused` for an unsafe ``run_id``
    (``/run_id``) or a channel a detached run cannot be attended on (``/channel``, ``hitl.resolve.channel_problem``), and :class:`LaunchDuplicate` when a run already
    holds that id (its ledger has a ``run.start``, or its process holds the lock), and :class:`LaunchFailed`
    when the backend does not start. A request given as its mapping is read as ``ResearchRequest`` first (a
    mapping that does not read raises pydantic's error)."""
    from auto_research.graph.detached import _default_launcher, check_run_id, resolve_run_id, topology_file
    from auto_research.graph.router import recorded_launch
    from auto_research.hitl.resolve import channel_problem

    if (why := channel_problem(channel)) is not None:  # the launch check's own rule (row T1)
        raise LaunchRefused("/channel", f"channel {channel}: {why}")
    if isinstance(request, Mapping):  # the UI's JSON: read as the request the launcher takes (row T5)
        from auto_research.schemas import ResearchRequest

        request = ResearchRequest.model_validate(request)
    if run_id is not None and run_id != "auto":
        try:
            rid = check_run_id(run_id)  # resolve_run_id's rule for a named run
        except ValueError as exc:
            raise LaunchRefused("/run_id", str(exc)) from exc
    elif run_id == "auto":
        rid = resolve_run_id(request, run_id, topology=topology)  # a topology that does not read raises its own
    else:
        rid = new_run_id() if new_id else run_id_for(request, topology)
    if is_running(rid):
        raise LaunchDuplicate("running", rid)
    if recorded_launch(_rows(rid)) is not None:
        raise LaunchDuplicate("finished", rid, run_summary(rid).state)
    directory = run_dir(rid)
    try:
        _default_launcher(request, rid, directory, chatter=10, report_formats=None, human_channel=channel,
                          topology=topology_file(directory, topology), requested_by="ui")
    except _start_errors() as exc:
        raise _start_failure(exc) from exc
    return rid


def resume(run_id: str) -> None:
    """Re-launch a stopped or died run under ``--resume`` on the human channel its launch recorded, and
    return once its backend took the run up (:func:`_await_resumed`). Raises :class:`ResumeRefusedError`
    while it runs, for a run that never started, with production's reason (``graph.router.resume_refusal``:
    a finished run, another ledger format), for a recorded request today's ``ResearchRequest`` does not read
    ("recorded in an older shape"), and with the backend's own reason when it refuses the resume
    (its ``run.end`` refused, or its log; review L-2); raises :class:`LaunchFailed` when the backend does not
    start (a death its log names as a refused resume stays :class:`ResumeRefusedError`)."""
    from auto_research.graph.detached import RunDied, _default_launcher
    from auto_research.graph.router import recorded_launch, resume_refusal

    if is_running(run_id):
        raise ResumeRefusedError(f"run {run_id} is still running")
    rows = _rows(run_id)
    launched = recorded_launch(rows)
    if launched is None:
        raise ResumeRefusedError(f"run {run_id} never started; there is nothing to resume")
    reason = resume_refusal(rows, run_id)
    if reason is not None:
        raise ResumeRefusedError(reason)
    request = _recorded_request(launched)
    if request is None:  # main's ruling F9 (ui_e2e review E1): a 409 with why, never a raw 500
        raise ResumeRefusedError(f"run {run_id}'s request was recorded in an older shape that this runtime does "
                                 "not read, so it cannot resume; start it again as a new run")
    channel = _channel_of(launched)
    if channel is None:
        raise ResumeRefusedError(f"the run was launched on the human channel {launched.get('human_channel')}, "
                                 "which a detached resume cannot reopen")
    path = ledger_path(run_id)
    log = resolve_record(run_id, _BACKEND_LOG)
    before, log_before = ledger_end(path), (log.stat().st_size if log.is_file() else 0)
    try:
        _default_launcher(request, run_id, run_dir(run_id), chatter=10, report_formats=None, human_channel=channel,
                          resume=True, requested_by="ui")
    except RunDied as exc:
        reason = _logged_refusal(log, log_before)
        if reason is not None:
            raise ResumeRefusedError(reason) from exc
        raise _start_failure(exc) from exc
    except _start_errors() as exc:
        raise _start_failure(exc) from exc
    _await_resumed(run_id, before, log, log_before)


#: The detached backend's own output (``graph.detached``), where a refusal before its ledger is printed.
_BACKEND_LOG = "backend.log"
#: How the backend's log names a refused resume (``graph.runtime.ResumeRefused``, raised to the CLI's exit).
_LOGGED_REFUSAL = re.compile(r"ResumeRefused: (.+)")


def _logged_refusal(log: Path, start: int) -> str | None:
    """The last refused resume the backend's log printed past byte ``start``, in its own words, or ``None``."""
    try:
        with log.open("rb") as handle:
            handle.seek(start)
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    found = _LOGGED_REFUSAL.findall(text)
    return found[-1].strip() if found else None


def _await_resumed(run_id: str, before: int, log: Path, log_before: int) -> None:
    """Wait until the resumed backend decides past ledger byte ``before`` (review L-2): its ``run.start``
    (every check passed), or its ``run.end`` (``refused``: :class:`ResumeRefusedError` with the error the
    backend wrote; any other end returns, the run's state saying it), or its exit with neither (refused,
    with the refusal its log printed, else naming the log). Bounded by ``run_launch_wait_s``
    (``orchestration.yaml``, the detached launch's wait): a backend still checking then returns, its ledger
    telling the rest."""
    import time

    from auto_research.env import runtime_timeouts

    path = ledger_path(run_id)
    deadline = time.monotonic() + runtime_timeouts().run_launch_wait_s
    while True:
        alive = is_running(run_id)  # read before the ledger: an exit after it leaves its end on the ledger
        for row in read_rows(path, start=before, end=ledger_end(path)):
            if row.get("event") == "run.start":
                return
            if row.get("event") == RUN_END:
                end = row.get("data") or {}
                if end.get("status") == _REFUSED:
                    raise ResumeRefusedError(str(end.get("error") or "the backend refused the resume"))
                return
        if not alive:
            raise ResumeRefusedError(_logged_refusal(log, log_before)
                                     or f"the backend exited before it resumed the run; its log: {log}")
        if time.monotonic() > deadline:
            return
        time.sleep(_RESUME_POLL_S)


#: How often a resume reads the backend's ledger while it decides.
_RESUME_POLL_S = 0.05


__all__ = [
    "LaunchDuplicate", "LaunchFailed", "LaunchRefused", "ResumeRefusedError", "channels", "check", "connect", "default_topology",
    "is_running", "launch", "ledger_path", "models", "new_run_id", "open_questions", "receipts", "report_folder",
    "reports", "resume", "rows_from", "run_id_for", "run_summary", "run_topology", "runs", "schemas", "seat_schema",
    "segments", "session", "socket_path", "templates",
]

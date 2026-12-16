"""One MTA unit (CLAUDE.md §9.2; Phase 3 step 1, C2).

A :class:`Unit` is a graph seat configured by its definition (``config/units/<name>.yaml``,
:mod:`auto_research.units.definitions`): its caps, its free and terminal tools, its report kind
(whose class's jobs validate it, ``orchestration.yaml`` ``report_jobs``) and the tool names it is
granted come from there. It holds the seat machinery every graph role
shares: the quick channel (E12), the kept turn a text resumes, one turn at a time, the history seed,
the turn's figures. :meth:`Unit.run_turn` runs one fresh turn: the turn's in-process source (an
existing provider, built for this turn by the role's task adapter through
:meth:`Unit.execution_source`, never mutated) composed with the
report tools (``guard.report``) and the channel (``guard.channel``) on the harness loop, exit only by
an accepted ``turn_end`` whose validator runs every report of the turn through its class's jobs
(§2b, §9.3.1; row RC0).

The four graph roles (``agents.roles``) are thin subclasses: each builds its turn's task message,
report workspace and source, and reads the filed report back. The co-lead and the status monitor
are not units; they run on :class:`~auto_research.agents.roles.AgentRole`, the bare loop host.

Imports: ``agents.roles`` imports this module after ``AgentRole`` and ``TurnOutcome`` are defined,
so it reads those at the top and everything else of ``agents`` inside the methods.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
import weakref
import re
from collections.abc import Callable, Mapping, Sequence
import dataclasses
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from auto_research.agents.roles import AgentRole, TurnOutcome, _one_turn_at_a_time
from auto_research.guard.jobs import UnitTurn  # what a turn's jobs read (moved to guard.jobs, row RC0)
from auto_research.models import ModelMessage
from auto_research.schemas import DocumentRef, FigureRef


@dataclass
class TurnTask:
    """One fresh turn, as a role's task adapter hands it to :meth:`Unit.run_turn`.

    ``action`` labels the ledger lines (``brief``, ``route``, ``job``);
    ``messages`` is the seed (:meth:`Unit.seed`) and ``base`` the earlier turn it continues
    (:meth:`Unit._history_seed`); ``source`` the turn's in-process tools; ``checks`` what its
    validators read. ``share_messages`` runs the loop on ``messages`` itself and ``turn_id`` fixes
    the turn's id before the loop (the lead's chain driver edits that list and names that turn).
    """

    action: str
    messages: list
    base: Mapping[str, Any] | None
    source: Any
    checks: UnitTurn
    images: Sequence[FigureRef] = ()
    task_receipt: str | None = None
    share_messages: bool = False
    turn_id: str | None = None
    #: A turn the run stopped in, continued (set by ``Unit.run_turn`` from a re-issued key's record,
    #: step 5 R2d): its counters and drafts, and its session as the ledger left it.
    continuing: Continuation | None = None
    session: dict[str, Any] | None = None


@dataclass
class TurnEnd:
    """How a turn ended: ``filed`` is an accepted ``turn_end`` (``outcome.filed_form``, ruling D4),
    with the trajectory, the figures its tools produced and the documents a tool attached."""

    filed: bool
    messages: list
    figures: list[FigureRef] = field(default_factory=list)
    documents: list[DocumentRef] = field(default_factory=list)
    outcome: TurnOutcome = field(default_factory=TurnOutcome)
    #: The turn came from its record (step 5 R2d): answered from it, or continued after the run
    #: stopped in it, so what its source holds covers only this process's calls; ``turn`` its id.
    restored: bool = False
    turn: str | None = None


# ── a unit's turns on the ledger, by key (step 5 R2d; CLAUDE.md §9.7 Resume) ──────────────────

#: The driver's lifecycle lines of every unit turn (``Unit._react``): ``unit.turn.start {key, turn,
#: action, task_receipt, base}`` before the turn's history opens; ``unit.turn.end {key, turn,
#: action, outcome, error_type, …}`` once it returned or raised (after the loop's end hooks); and the
#: role's own record of a turn entry (:func:`keyed_turn`), ``unit.turn.result {key, turn, entry,
#: outcome, result | raised}``, written after the role adapter: the commit point of a keyed call.
TURN_START = "unit.turn.start"
TURN_END = "unit.turn.end"
TURN_RESULT = "unit.turn.result"
TURN_EVENTS = (TURN_START, TURN_END, TURN_RESULT)
#: A key re-issued with arguments other than its turn's: ``{key, turn, recorded, given}`` (the hashes).
TURN_DIVERGED = "unit.turn.diverged"
#: An executing unit's toolkit view moved (row K7, the pinned view): ``{toolkit, commit, from, why}``,
#: ``why`` ``fresh_turn`` (a landing since its last fresh turn) or ``commit`` (its own chain landed a tool
#: into the toolkit it runs). Its turn starts name the commit it reads (``unit.turn.start`` ``toolkit``),
#: so a resume restores the pin (:meth:`Unit.restore`).
TOOLKIT_VIEW = "unit.toolkit.view"


class KeyDiverged(RuntimeError):
    """A turn entry re-issued with its key and arguments other than those its recorded turn ran
    with: the caller's replay left the path its record holds (raised, recorded, never answered)."""


def _with_notices(messages: list, notices: Sequence[str]) -> list:
    """``messages`` itself, ``notices`` (texts, minting nothing) put at the end of the turn's first
    message, the task's user message (row K7); unchanged with none. The list is changed in place: a
    turn that shares its conversation (the lead's cycle, whose chain marks positions in it) keeps
    one list."""
    if not notices:
        return messages
    text = "\n\n".join(notices)
    last = messages[-1] if messages else None
    if isinstance(last, ModelMessage) and last.role == "user":
        messages[-1] = last.model_copy(update={"content": f"{last.content}\n\n{text}"})
    else:
        messages.append(ModelMessage(role="user", content=text))
    return messages


def _canonical(value: Any) -> Any:
    """An entry's argument as its hash reads it: a model by its JSON, a path by its text, mappings and
    sequences item by item, a plain value as itself, anything else (a handler, a co-lead, a render
    holder) by its type alone."""
    from pathlib import PurePath

    dump = getattr(value, "model_dump", None)
    if dump is not None:
        return dump(mode="json")
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, PurePath):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): _canonical(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_canonical(v) for v in value]
    return f"<{type(value).__name__}>"


def arguments_sha256(args: Sequence[Any], kwargs: Mapping[str, Any]) -> str:
    """The SHA-256 of a turn entry's arguments (:func:`_canonical`), recorded with its key."""
    import hashlib
    import json

    text = json.dumps({"args": _canonical(list(args)), "kwargs": _canonical(dict(kwargs))},
                      sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
#: The ends a re-issued key answers by raising the recorded failure again (ruling 2026-11-23: an
#: agent that itself crashed stays a recorded failure, not retried); ``filed`` and ``unfiled`` (a
#: returned end with no accepted ``turn_end``) are returned.
RAISED_OUTCOMES = ("failed", "exhausted", "fault")
#: The inbox kinds whose handles a seat may cite once shown: a child's report (step 5) and the answer
#: to a job it asked (row RC2).
RECEIVED_KINDS = ("report", "answer")
#: A turn answering a job another unit asked (row RC2): its ``action`` on the ledger, and its keyed
#: entry (:meth:`Unit.run_job`), whose result is the filed ``AnswerReport`` and moves no role state.
JOB_ACTION = "job"
JOB_ENTRY = "_answer_job"
#: The text a turn the run stopped in is shown when it goes on (one user message, R1 §3).
RESTARTED_TEXT = "The run restarted at {time}; your turn goes on from where it stopped."
RESTARTED_BACKEND = " Your REPL and shell started fresh: earlier variables and background jobs are gone."


@dataclass
class TurnRecord:
    """One unit turn as its lines hold it: ``start``, ``end`` and ``result`` are the lines' data
    (``None`` until written). ``key`` is the caller's (``None`` for a call without one)."""

    turn: str
    key: str | None
    action: str
    start: dict[str, Any]
    end: dict[str, Any] | None = None
    result: dict[str, Any] | None = None


class Unfinished(NamedTuple):
    """The turn a unit's run stopped in (:meth:`Unit.unfinished_turn`): whether it is a resume of the
    kept turn, its id, and who sent the texts that resume was shown."""

    resume: bool
    turn: str
    senders: tuple[str, ...] = ()


@dataclass
class Continuation:
    """A turn the run stopped in, continued in the same turn id (``AgentRole._react_loop``): its
    model turns and grace windows (``harness.loop.replay_counters``) and the versions of the drafts
    already restored on its source (``guard.turn.TurnState.versions``)."""

    steps: list[tuple]
    versions: dict[str, str] = field(default_factory=dict)


@dataclass
class _Call:
    """A turn entry in progress (:func:`keyed_turn`): its key, the earlier record of that key (a
    re-issued call), whether its first turn took that record, and the turn it ran and its end."""

    key: str | None
    unit: Any = None
    record: TurnRecord | None = None
    taken: bool = False
    turn: str | None = None
    end: dict[str, Any] | None = None
    #: The turn's citable scope (a ``ScopedLookup``), whose admitted receipts a kept turn rebuilt in
    #: a new process admits again (:meth:`Unit._restore_kept`).
    scope: Any = None
    #: The hash of the entry's arguments (:func:`arguments_sha256`), recorded with its key.
    args_sha256: str | None = None

    def pending(self) -> TurnRecord | None:
        """The earlier record a re-issued call's first turn continues, until that turn takes it."""
        return self.record if self.record is not None and not self.taken else None


_CALL: contextvars.ContextVar[_Call | None] = contextvars.ContextVar("unit_turn_call", default=None)


class RecordedCause(Exception):
    """The cause of a recorded failure raised again from the ledger (its type and words)."""

    def __init__(self, text: str, *, type_name: str = "", status_code: int | None = None) -> None:
        super().__init__(text)
        self.type_name = type_name
        self.status_code = status_code

    def __repr__(self) -> str:
        return str(self)


class RecordedFailure(RuntimeError):
    """A turn entry's recorded failure of a type the ledger cannot rebuild, raised again
    (``error_type`` names the original)."""

    def __init__(self, message: str, *, error_type: str) -> None:
        super().__init__(message)
        self.error_type = error_type


def failure_data(exc: BaseException) -> dict[str, Any]:
    """What a turn's end or result records of the exception that ended it, enough to raise it again
    (:func:`recorded_failure`)."""
    from auto_research.harness.loop import HarnessFault, UnitTurnFailed, safe_repr, safe_str

    data: dict[str, Any] = {"error_type": type(exc).__name__, "message": safe_str(exc)}
    if isinstance(exc, UnitTurnFailed):
        data.update(agent=exc.agent, action=exc.action, provider=exc.provider,
                    status_code=exc.status_code, account_wide=bool(exc.account_wide),
                    cause_type=type(exc.cause).__name__, cause=safe_repr(exc.cause))
        if isinstance(exc, HarnessFault):
            data["tool"] = exc.tool
    return data


def recorded_failure(data: Mapping[str, Any]) -> BaseException:
    """The recorded failure (:func:`failure_data`) as an exception of its own class, its words
    unchanged; another class reads as a :class:`RecordedFailure`."""
    from auto_research.harness.loop import HarnessFault, ModelCallFailed, ReactBudgetExhausted

    kind, message = str(data.get("error_type") or ""), str(data.get("message") or "")
    cause = RecordedCause(str(data.get("cause") or message), type_name=str(data.get("cause_type") or ""),
                          status_code=data.get("status_code"))
    exc: BaseException
    if kind == "ModelCallFailed":
        exc = ModelCallFailed(agent=str(data.get("agent") or ""), action=str(data.get("action") or ""),
                              cause=cause, provider=str(data.get("provider") or ""))
        exc.status_code = data.get("status_code")
    elif kind == "HarnessFault":
        exc = HarnessFault(agent=str(data.get("agent") or ""), action=str(data.get("action") or ""),
                           cause=cause, tool=str(data.get("tool") or ""))
        exc.incident = bool(data.get("account_wide"))
    elif kind == "ReactBudgetExhausted":
        exc = ReactBudgetExhausted(message)
    else:
        return RecordedFailure(message, error_type=kind)
    exc.args = (message,)
    return exc


def end_outcome(*, filed: bool, error: BaseException | None) -> str:
    """A turn's outcome: ``filed``; ``unfiled`` (returned without an accepted ``turn_end``);
    ``exhausted`` (its caps and grace spent); ``failed`` (its model call, or a failure it passed);
    ``fault`` (our own code raised)."""
    from auto_research.harness.loop import HarnessFault, ReactBudgetExhausted, UnitTurnFailed

    if error is None:
        return "filed" if filed else "unfiled"
    if isinstance(error, ReactBudgetExhausted):
        return "exhausted"
    if isinstance(error, HarnessFault):
        return "fault"
    if isinstance(error, UnitTurnFailed):
        return "failed"
    return "fault"


def _incident(data: Mapping[str, Any] | None) -> bool:
    """A recorded end the run, not the agent, owns (ruling 2026-11-23, two failure scopes): an
    account-wide model failure is resumed, never raised again."""
    return bool(data) and bool((data.get("raised") or data).get("account_wide"))


def _align_record(source: Any, drafts: Any) -> None:
    """Point a rebuilt turn source's result record at the record its filed turn wrote (the file its
    saved versions sit beside, ``guard.report``), so restoring the report rewrites that record."""
    import re
    from pathlib import Path

    saved = drafts.versions.get("result")
    holder = getattr(source, "answer_workspace", None) or getattr(source, "report_workspace", None) or source
    current = getattr(holder, "report_path", None)
    if saved is None or current is None:
        return
    version = Path(saved.file)
    base = re.sub(r"\.v\d+\.json$", "", version.name)
    holder.report_path = version.with_name(base + Path(current).suffix)


def _scope_of(checks: Any) -> Any:
    """A turn's citable scope, as its validators read it: the reviewer's ``lookup``, a report
    workspace's ``receipts``, the librarian's provider's ``scope``."""
    for found in (getattr(checks, "lookup", None), getattr(getattr(checks, "report", None), "receipts", None),
                  getattr(getattr(checks, "report", None), "scope", None)):
        if found is not None and hasattr(found, "admit"):
            return found
    return None


def _answer_value(data: Mapping[str, Any]) -> Any:
    """A recorded answer to a job (``unit.turn.result``'s ``result``) as the ``AnswerReport`` it was."""
    from auto_research.schemas import AnswerReport

    report = data.get("report")
    return None if report is None else AnswerReport.model_validate(report)


def handed_briefs(report: Any) -> dict[str, Any]:
    """The briefs a filed turn hands on (CLAUDE.md §9.8), in filing order: every brief of its report
    workspace whose route its filed report takes (``BriefType.handed``: a probe only with ``rework``, a
    follow-up only with a team assigned), but a tool brief (``spec<n>``, consumed by its coding session
    inside the turn)."""
    briefs = getattr(report, "briefs", None) or {}
    filed = getattr(report, "written_report", None)
    return {brief_id: brief for brief_id, brief in briefs.items()
            if not brief.type.receipted and brief.type.handed(filed)}


def brief_record(briefs: Mapping[str, Any]) -> dict[str, Any]:
    """Filed briefs as a turn's result line keeps them: each one's value and version hash."""
    return {brief_id: {"value": brief.value.model_dump(mode="json"), "sha256": brief.sha256}
            for brief_id, brief in briefs.items()}


def briefs_from_record(data: Mapping[str, Any]) -> dict[str, Any]:
    """Filed briefs rebuilt from :func:`brief_record` (locked, as ``turn_end`` left them)."""
    from auto_research.agents.react import BriefReport, brief_type

    return {brief_id: BriefReport(id=brief_id, value=brief_type(brief_id).model.model_validate(entry["value"]),
                                  locked_by="turn_end")
            for brief_id, entry in data.items()}


def keyed_turn(method: Callable) -> Callable:
    """A turn entry of a unit (``run_brief``, the reviewer's ``route_turn``)
    taking ``key=`` (step 5 R2d; design R1 §0: re-issue by key, the performer dedups from its own
    record). Outside ``_one_turn_at_a_time``. Without a key the entry runs as before. With one, the
    unit's own record of it decides (:meth:`Unit.turn_of_key`):

    - its ``unit.turn.result``: the result rebuilt from the record (no model call), or the recorded
      failure raised again (an account-wide one is an incident: the turn goes on);
    - a turn started and never ended: the entry runs again, its turn continued in the same turn id
      (:meth:`Unit.run_turn`), the call in flight answered as interrupted;
    - a turn ended with no result line: a recorded failure is raised again; a filed or unfiled end
      is answered from the record (:meth:`Unit.run_turn`) and the entry's tail runs;
    - nothing: a fresh turn.

    A second caller of a key whose call runs awaits that call. Every entry writes its
    ``unit.turn.result`` once a turn ran (:meth:`Unit._record_result`)."""

    @functools.wraps(method)
    async def wrapper(self: Unit, *args: Any, key: str | None = None, **kwargs: Any) -> Any:
        if key is not None:
            running = self._running_keys.get(key)
            if running is not None:
                return await asyncio.shield(running)
        record = self.turn_of_key(key) if key is not None else None
        digest = arguments_sha256(args, kwargs)
        if record is not None and record.start.get("args_sha256") not in (None, digest):
            # The caller re-issued its key with other arguments: its record answers another call
            # (Temporal's non-determinism rule), so nothing is answered from it.
            await self._turn_line(TURN_DIVERGED, f"{self.agent_key or self.role}: key {key} re-issued "
                                  "with other arguments", {"key": key, "turn": record.turn,
                                                           "recorded": record.start.get("args_sha256"),
                                                           "given": digest})
            raise KeyDiverged(f"{self.agent_key or self.role}: key {key!r} was re-issued with arguments "
                              f"other than those its turn {record.turn} ran with")
        if record is not None and record.result is not None and not _incident(record.result):
            return self._from_result(record.result, kwargs)
        if (record is not None and record.result is None and record.end is not None
                and record.end.get("outcome") in RAISED_OUTCOMES and not _incident(record.end)):
            failure = recorded_failure(record.end)
            carried = self._carried_by(record, kwargs)
            if carried is not None:
                failure.cycle_outcome = carried
            if method.__name__ != JOB_ENTRY:
                self._result_raised(method.__name__)
            raise failure
        if record is not None:
            self._reissued(record.turn)
        future: asyncio.Future | None = None
        if key is not None:
            future = asyncio.get_running_loop().create_future()
            # Read once whatever happens, so a call nobody else awaited leaves no warning.
            future.add_done_callback(lambda f: f.cancelled() or f.exception())
            self._running_keys[key] = future
        call = _Call(key=key, unit=self, record=record, args_sha256=digest)
        token = _CALL.set(call)
        try:
            try:
                result = await method(self, *args, **kwargs)
            except Exception as exc:
                from auto_research.units.runtime import TurnNotResumable

                if not isinstance(exc, TurnNotResumable):  # a run incident, never the agent's end
                    await self._record_result(call, method.__name__, raised=exc, kwargs=kwargs)
                if future is not None:
                    future.set_exception(exc)
                raise
            except BaseException:
                if future is not None:
                    future.cancel()
                raise
            await self._record_result(call, method.__name__, result=result, kwargs=kwargs)
            if future is not None:
                future.set_result(result)
            return result
        finally:
            _CALL.reset(token)
            if key is not None and self._running_keys.get(key) is future:
                del self._running_keys[key]

    return wrapper


#: A holder's chain line of an earlier turn, as :meth:`Unit._close_holder_turn` labels it.
_TURN_LABEL = re.compile(r"^\(turn (\d+)\) ")


class Unit(AgentRole):
    """A graph seat: an :class:`AgentRole` configured by its definition, with the seat machinery.

    ``definition_name`` names the definition file (``config/units/<name>.yaml``); the definition
    is loaded once, at first use (:attr:`definition`), or set by the caller. ``source`` is the
    receipt source the unit mints under: the definition's, else the instance's name.
    """

    definition_name: str
    #: The report classes this role's task adapter files (its report workspace or editor reads
    #: them back); its definition's ``report`` must name one (:meth:`report_problem`).
    report_models: tuple[type, ...] = ()
    #: The seat's own file (``units.seats.Seat``, CLAUDE.md §9.4), set by its run
    #: (``units.wiring.run_on_seat``): the unit runs from it, and reads it again at each fresh turn.
    seat: Any | None = None
    #: The run's receipt store and the unit's work folder; the runtime sets both.
    receipts: Any | None = None
    report_dir: Any | None = None
    #: The execution backend (``definition.execution``): the jailed REPL and the toolkit registry,
    #: set by the runtime (``units.wiring.wire_unit``); ``store_records`` its view of the
    #: stores' records, set with its store keys.
    sandbox: Any | None = None
    registry: Any | None = None
    store_records: Any | None = None
    #: The paper knowledge base and the web source its turns' tools read (``units.wiring.wire_unit``,
    #: the run's); ``None``: each tool builds its default (``SqliteRetrievalBackend``, ``WebSource``).
    retrieval: Any | None = None
    web_source: Any | None = None
    #: What its ``retire`` tools act with (``agents.retire_tools.RetireContext``), set by
    #: ``units.wiring.wire_unit`` for a definition holding the set; ``None``: a context with no store
    #: (each call refused for reach). ``space``: ``store name -> refusal text | None``, the storing
    #: calls' space check (``SandboxToolProvider``'s ``space``, RT4), set at wiring; ``None``: none.
    retire_context: Any | None = None
    space: Any | None = None
    #: A spawned instance's parent (its instance name) and its own receipt source, set by the run's
    #: spawn registry (``units.spawn``, step 5); ``None`` for a starting unit, whose parent is the
    #: graph's (``guard.channel._parent_of``) and whose source is its definition's or its name.
    parent_instance: str | None = None
    instance_source: str | None = None
    #: The unit's right to spawn and to re-brief and regrant its children (``units.spawn.SpawnRight``),
    #: given by the run's spawn registry when its grant lists a definition to spawn or it has children;
    #: the quick channel declares ``rebrief`` and ``regrant`` with it, and ``spawn`` per its grant.
    spawn_right: Any | None = None
    #: The unit's right to ask another unit of the run a job (``units.spawn.AskRight``, row RC2),
    #: given by the run's spawn registry to every unit it starts or wires; the quick channel declares
    #: ``ask`` with it.
    ask_right: Any | None = None

    @property
    def withdrawn(self) -> dict[str, str]:
        """The tools the unit's parent withdrew by a regrant (row K6b, CLAUDE.md §9.7 Grants), each by the parent
        that withdrew it: every call of one is refused "withdrawn by <parent>" from the regrant on, while
        work started before it keeps running; a fresh turn after it declares none of them."""
        return self.__dict__.setdefault("_withdrawn", {})

    def _granted_since(self, declared: list[dict]) -> list[dict]:
        """A kept turn's declared set with the channel tools a regrant has granted since it was kept
        (those of the spawn right: ``spawn``, ``regrant``, ``rebrief``), each one not yet declared appended."""
        right = self.spawn_right
        names = {d.get("name") for d in declared}
        if right is None:
            return declared
        return [*declared, *(d for d in right.tool_defs() if d.get("name") not in names)]

    def _take_regrant(self) -> None:
        """Apply a regrant waiting for this turn's start (``units.spawn.Spawner._apply_grant``): the
        grant changes at a turn's start, never mid-turn (CLAUDE.md §9.7 Grants)."""
        apply = self.__dict__.pop("_apply_regrant", None)
        if apply is not None:
            self.__dict__.pop("_regrant_seat", None)
            apply()

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        # The quick channel (E12): the run's SeatRouter, set by run_research on the graph seats, and
        # the last finished turn kept so a message can resume it.
        self.channel: Any | None = None
        self._kept_turn: dict[str, Any] | None = None
        # The form its last loop filed (set as each loop opens, guard.exit): None before any, so a
        # kept turn restored from the ledger resumes before this process ran a turn (R2g).
        self.last_filed_form: Any | None = None
        # (sender, kind) of texts the last turn put back when it filed, woken for when it ends (D5).
        self._pending_wake: list[tuple[str, str]] = []
        # The receipts the reports of its child units cite (step 5), admitted to every citable
        # scope the unit builds (:meth:`citable`), its open turn's included.
        self._received: list[str] = []
        self._citing: weakref.WeakSet = weakref.WeakSet()
        #: The briefs its last turn filed, by id (CLAUDE.md §9.8: ``tool_request``; a tool brief is the
        #: coding pipeline's, consumed inside the turn): what the
        #: edge's receiver is handed (the graph or the debate for a starting unit, its parent's inbox
        #: for a spawned one). Empty while a turn runs and after one that did not file; recorded with
        #: the turn's result and rebuilt from it (:meth:`_record_result`, :meth:`_from_result`).
        self.filed_briefs: dict[str, Any] = {}

    # ── the definition ──────────────────────────────────────────────────────────────────────

    @property
    def definition(self) -> Any:
        """The unit's definition (``UnitDefinition``): its seat's file once the run wired it
        (:attr:`seat`), else loaded from the configuration directory at first use
        (``units.definitions.load_definition``)."""
        loaded = self.__dict__.get("_definition")
        if loaded is None:
            from auto_research.units.definitions import definition_of

            loaded = definition_of(self.definition_name)
            self.definition = loaded
        return loaded

    @definition.setter
    def definition(self, value: Any) -> None:
        problem = type(self).report_problem(value)
        if problem:
            from auto_research.units.definitions import DefinitionError

            raise DefinitionError(problem)
        self._definition = value

    @classmethod
    def report_problem(cls, definition: Any) -> str | None:
        """Why ``definition``'s report is not one this role files, or ``None``."""
        from auto_research.units.definitions import REPORTS

        kind = REPORTS.get(definition.report)
        if cls.report_models and (kind is None or kind.model not in cls.report_models):
            names = ", ".join(m.__name__ for m in cls.report_models)
            return (f"{definition.name}: its report {definition.report!r} is not one the "
                    f"{cls.__name__} files ({names})")
        return None

    def _default_prompt(self) -> str:
        """The system prompt when none is given: the definition's ``prompt`` file, after the shared
        conventions and, on an agent SDK, its runtime's tool-name note (``agents.prompts.load_prompt``
        of its prompt role and its member's runtime)."""
        from auto_research.agents import roles
        from auto_research.units.definitions import UNIT_PROMPTS
        from auto_research.units.runtime import runtime_name
        from auto_research.units.runtimes import note_tools
        from auto_research.units.spawn import held_channel

        # Its member's runtime: a unit on an agent SDK reads that runtime's tool-name note too,
        # rendered for the tools it holds; a unit granted the coding pipeline reads its guidance
        # after its own file (row K4); every file describes only the channel tools it holds.
        return roles.load_prompt(UNIT_PROMPTS[self.definition.prompt], runtime=runtime_name(self),
                                 tools=note_tools(self.definition),
                                 pipeline=bool(self.definition.author_toolkit),
                                 channel=held_channel(self), retire="retire" in self.definition.tool_sets)

    @property
    def pipeline(self) -> Any:
        """The unit's coding pipeline (``units.pipeline.Pipeline``, kind B, row K4) when its definition
        names ``grant.author_tools``, else ``None``: set by ``units.wiring.wire_unit``; a unit built outside
        the run's wiring gets one at first use."""
        if "_pipeline" not in self.__dict__:
            from auto_research.units.pipeline import Pipeline

            self._pipeline = Pipeline(self) if self.definition.author_toolkit else None
        return self._pipeline

    @pipeline.setter
    def pipeline(self, value: Any) -> None:
        self._pipeline = value

    @property
    def _chain_driver(self) -> Any:
        """The pipeline's running chain (``Pipeline.chain``), under the name its readers used before
        row K4; ``None`` with no pipeline or no turn running."""
        pipeline = self.pipeline
        return pipeline.chain if pipeline is not None else None

    @_chain_driver.setter
    def _chain_driver(self, value: Any) -> None:
        if self.pipeline is not None:
            self.pipeline.chain = value

    def _model_role(self) -> str:
        """The ``models.yaml`` role backing the unit when no model is given: the definition's ``model``."""
        return self.definition.model

    @property
    def report_kind(self) -> Any:
        """The report the unit files (``units.definitions.ReportKind``): the definition's ``report``,
        its class and the fields and statuses its report tools offer."""
        from auto_research.units.definitions import REPORTS

        return REPORTS[self.definition.report]

    @property
    def report_briefs(self) -> tuple[str, ...]:
        """The briefs the unit writes beside its report (its report kind's ``briefs``), less a
        ``tool_request`` when it holds a coding pipeline: a holder briefs the pipeline itself, and a
        unit holding none files its request to its parent with its report (step 6a row S)."""
        briefs = self.report_kind.briefs
        if self.definition.author_toolkit:
            briefs = tuple(b for b in briefs if b != "tool_request")
        return briefs

    @property
    def driver(self) -> Any:
        """What this unit's turns run on (``units.runtime``, step 3 DR3): built from its model
        member's runtime at first use (``auto_research``: its own loop), or set by the caller."""
        driver = self.__dict__.get("_driver")
        if driver is None:
            from auto_research.units.runtime import driver_for

            driver = self._driver = driver_for(self)
        return driver

    @driver.setter
    def driver(self, value: Any) -> None:
        self._driver = value

    @property
    def source(self) -> str:
        """The receipt source the unit mints under: a spawned instance's own (``instance_source``, so
        it never shares a starting unit's ``rev`` or ``lib``), else the definition's ``source``, else
        the instance's name (its ``agent_key``; a unit run outside a run is named by its role, as its
        ledger lines and ``ensure_run_control`` name it)."""
        return self.instance_source or self.definition.source or self.agent_key or self.role

    @property
    def is_alive(self) -> bool:
        """True while the attached sandbox is running (or when no sandbox is used)."""
        if self.sandbox is None:
            return True
        return bool(self.sandbox.is_alive)

    # ── its turns on the ledger (step 5 R2d) ───────────────────────────────────────────────────

    @property
    def turns(self) -> dict[str, TurnRecord]:
        """Its turns as their lines hold them, by turn id, in recording order."""
        return self.__dict__.setdefault("_turns", {})

    @property
    def _turn_keys(self) -> dict[str, str]:
        """The latest turn of each key."""
        return self.__dict__.setdefault("_keys", {})

    @property
    def _running_keys(self) -> dict[str, asyncio.Future]:
        """The keyed calls running now (a second caller awaits the first)."""
        return self.__dict__.setdefault("_running", {})

    def turn_of_key(self, key: str) -> TurnRecord | None:
        """The latest turn the unit ran for ``key``, as its lines hold it, or ``None``."""
        turn = self._turn_keys.get(key)
        return self.turns.get(turn) if turn is not None else None

    def _note_turn(self, event: str, data: Mapping[str, Any]) -> None:
        """Fold one of the unit's turn lines (:data:`TURN_EVENTS`) into :attr:`turns`."""
        turn = str(data.get("turn") or "")
        if not turn:
            return
        if event == TURN_START:
            record = self.turns[turn] = TurnRecord(turn=turn, key=data.get("key"),
                                                   action=str(data.get("action") or ""), start=dict(data))
            if record.key is not None:
                self._turn_keys[record.key] = turn
            return
        record = self.turns.get(turn)
        if record is None:
            return
        if event == TURN_END:
            record.end = dict(data)
        elif event == TURN_RESULT:
            record.result = dict(data)

    async def _turn_line(self, event: str, summary: str, data: Mapping[str, Any]) -> None:
        await self._record(event, level=4, summary=summary, data=dict(data))
        self._note_turn(event, data)

    def restore(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Read the unit's own turn lines from the run's ledger rows (``monitor.events.read_rows``):
        its turns by key (:meth:`turn_of_key`), its role state as each recorded result left it
        (:meth:`_restore_turn`), what the child reports it was shown cite (:meth:`_restore_received`)
        and its kept turn (:meth:`_restore_kept`). Reads only; the run's
        resume sequence calls it (R1 §2 step 6)."""
        actor = self.agent_key or self.role
        for row in rows:
            if row.get("actor") == actor and row.get("event") in TURN_EVENTS:
                self._note_turn(str(row["event"]), row.get("data") or {})
        for record in self.turns.values():
            if (record.result is not None and record.result.get("state") is not None
                    and record.result.get("entry") != JOB_ENTRY):  # an answer moves no role state (RC2)
                self._restore_turn(record.result["state"], record.result, rows)
        self._restore_received(rows)
        self._restore_kept(rows)
        self._restore_toolkit_view(rows)

    def _restore_received(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Admit again what the reports of its child units, and the answers to its jobs (RC2), cite that
        it was shown before the run stopped (R2g review): each ``report`` or ``answer`` put in its inbox (``inbox.put``) whose id an
        ``inbox.shown`` to it names, as :meth:`_note_inbox` admitted it when shown."""
        from auto_research.run_control import INBOX_PUT, INBOX_SHOWN

        actor = self.agent_key or self.role
        reports: dict[str, Sequence[str]] = {}
        for row in rows:
            data = row.get("data") or {}
            if not isinstance(data, Mapping) or data.get("to") != actor:
                continue
            if row.get("event") == INBOX_PUT and data.get("kind") in RECEIVED_KINDS and data.get("msg_id"):
                reports[str(data["msg_id"])] = tuple(str(h) for h in data.get("handles") or ())
            elif row.get("event") == INBOX_SHOWN:
                for msg_id in data.get("msg_ids") or ():
                    if str(msg_id) in reports:
                        self.admit_received(reports[str(msg_id)])

    # -- the role's record of a turn entry: what its caller reads --

    def _turn_result(self, entry: str, value: Any, kwargs: Mapping[str, Any]) -> dict[str, Any]:
        """What a caller reads of entry ``entry``'s returned ``value``, as the ledger keeps it: the
        filed report (a role adds its side outputs). ``kwargs`` are the entry's."""
        dump = getattr(value, "model_dump", None)
        return {"report": dump(mode="json")} if dump is not None else {}

    def _result_value(self, entry: str, data: Mapping[str, Any], kwargs: Mapping[str, Any], *,
                      turn: str | None = None) -> Any:
        """Entry ``entry``'s returned value rebuilt from its :meth:`_turn_result` (no model call);
        a role restores its side outputs here, as the entry left them."""
        report = data.get("report")
        return None if report is None else self.report_kind.model.model_validate(report)

    def _turn_start_fields(self) -> dict[str, Any]:
        """What a role adds to its fresh turn's ``unit.turn.start`` line (the co-lead: the reach bound
        for the turn, ``units.colead``); none by default."""
        return {}

    def _turn_state(self) -> dict[str, Any] | None:
        """The role's state a later turn reads (its counters, catalogs), recorded with each result."""
        return None

    def _restore_turn(self, state: Mapping[str, Any], result: Mapping[str, Any],
                      rows: Sequence[Mapping[str, Any]] = ()) -> None:
        """Put back the role's state as a recorded result row left it (:meth:`_turn_state`; ``rows``
        the run's ledger rows, for what a role rebuilds from its turn's record)."""
        return None

    async def _record_result(self, call: _Call, entry: str, *, result: Any = None,
                             raised: BaseException | None = None, kwargs: Mapping[str, Any]) -> None:
        """Write ``unit.turn.result`` for a turn entry once a turn ran (the commit point of a keyed
        call): the entry's outcome, its result (:meth:`_turn_result`; for a failure, what the
        failure carried, a lead cycle's outcome) or the recorded failure, and the role's state."""
        if call.turn is None:
            return
        outcome = (call.end or {}).get("outcome") or end_outcome(filed=False, error=raised)
        data: dict[str, Any] = {"key": call.key, "turn": call.turn, "entry": entry, "outcome": outcome,
                                "state": self._turn_state(), "answers": self._answers(call.turn)}
        admitted = getattr(call.scope, "_admitted", None)
        if outcome == "filed" and admitted is not None:
            data["admitted"] = sorted(admitted)
        if outcome == "filed" and raised is None and self.filed_briefs and entry != JOB_ENTRY:
            data["briefs"] = brief_record(self.filed_briefs)
        try:
            if raised is None and entry == JOB_ENTRY:  # the answer alone: no role's side outputs (RC2)
                data["result"] = Unit._turn_result(self, entry, result, kwargs)
            elif raised is None:
                data["result"] = self._turn_result(entry, result, kwargs)
            else:
                data["raised"] = failure_data(raised)
                carried = getattr(raised, "cycle_outcome", None)
                if carried is not None:
                    data["result"] = self._turn_result(entry, carried, kwargs)
            await self._turn_line(TURN_RESULT, f"{self.agent_key or self.role}'s {entry} ended "
                                  f"({outcome})", data)
        except Exception as exc:  # noqa: BLE001 — the turn's own end stands; its record is noted
            if raised is not None:
                raised.add_note(f"recording its result then raised: {exc!r}")
                return
            raise

    def _answers(self, turn: str) -> dict[str, Any] | None:
        """What turn ``turn``'s report answers (user ruling 10, row 6a N), written by the runtime: the
        receipt its start names (``task_receipt``: a brief, a job; the root's route turn names the
        request, step 6a row S, so every turn answers one) and its version (the receipt's sha256).
        ``None`` with no receipt store or nothing to name."""
        record = self.turns.get(turn)
        handle = (record.start.get("task_receipt") if record is not None else None) or None
        store = self.receipts
        if store is None:
            return {"receipt": handle, "sha256": None} if handle else None
        receipt = store.get(handle) if handle else None
        return {"receipt": handle, "sha256": receipt.sha256 if receipt is not None else None} if handle else None

    def _from_result(self, data: Mapping[str, Any], kwargs: Mapping[str, Any]) -> Any:
        """A re-issued key's answer from its ``unit.turn.result``: the value rebuilt, or the
        recorded failure raised again (with a lead cycle's outcome, as it carried it)."""
        entry = str(data.get("entry") or "")
        if entry == JOB_ENTRY:
            # A job's answer (RC2): the filed answer, or its failure; the role's briefs and side
            # outputs stay as its own turns left them.
            if data.get("raised"):
                raise recorded_failure(data["raised"])
            return _answer_value(data.get("result") or {})
        self.filed_briefs = {} if data.get("raised") else briefs_from_record(data.get("briefs") or {})
        if data.get("raised"):
            failure = recorded_failure(data["raised"])
            if data.get("result") is not None:
                failure.cycle_outcome = self._result_value(entry, data["result"], kwargs,
                                                           turn=data.get("turn"))
            self._result_raised(entry)
            raise failure
        return self._result_value(entry, data.get("result") or {}, kwargs, turn=data.get("turn"))

    def _result_raised(self, entry: str) -> None:
        """A re-issued entry raises its recorded failure: the role's side outputs as the live entry
        left them when it raised (the worker's tool results: none)."""
        return None

    def _carried_by(self, record: TurnRecord, kwargs: Mapping[str, Any]) -> Any:
        """What a recorded failure carried, rebuilt for a turn whose result line was never written
        (the lead's cycle outcome, so its spent credits are charged, N11), or ``None``."""
        return None

    def _entry_call(self) -> _Call | None:
        """The turn entry of THIS unit in progress (a task another unit's turn started inherits
        that turn's context, never its call)."""
        call = _CALL.get()
        return call if call is not None and call.unit is self else None

    def resumed_turn_id(self) -> str | None:
        """The turn id a re-issued call's turn continues (its earlier record's), or ``None``: an
        entry that fixes its turn's id before the loop (the lead's chain driver) takes it."""
        call = self._entry_call()
        pending = call.pending() if call is not None else None
        return pending.turn if pending is not None else None

    def _ledger_rows(self) -> list[dict[str, Any]]:
        """This run's ledger rows (the unit's monitor's file)."""
        from auto_research.agents.history import HistoryError
        from auto_research.monitor.events import read_rows

        path = getattr(self.monitor, "jsonl_path", None)
        if path is None:
            raise HistoryError(f"{self.agent_key or self.role}: no ledger file to resume a turn from")
        run_id = getattr(self.monitor, "run_id", None)
        return [r for r in read_rows(path) if run_id is None or r.get("run_id") == run_id]

    # ── the seat: the quick channel, the kept turn, one turn at a time ─────────────────────────

    async def _react(self, *, tools: Any, resumed: bool = False, **kwargs: Any
                     ) -> tuple[list, list[FigureRef], list[DocumentRef]]:
        """One unit turn between its lifecycle lines (step 5 R2d): ``unit.turn.start`` before it
        (not for a turn continued in its own id, ``continuing=``, whose start is on the ledger) and
        ``unit.turn.end`` once it returned or raised (a cancel writes none: the turn is unfinished).
        The key is the entry's (:func:`keyed_turn`), on its first turn only."""
        from auto_research.agents.history import new_turn_id
        from auto_research.units.runtime import runtime_name

        continuing = kwargs.get("continuing")
        if continuing is not None and not getattr(self.driver, "resumes", False):
            from auto_research.units.runtime import TurnNotResumable

            raise TurnNotResumable(f"{self.agent_key or self.role}: its runtime cannot continue a turn "
                                   "the run stopped in yet (step 5 R2e)")
        kwargs.setdefault("turn_id", new_turn_id(getattr(self, "agent_key", None) or self.role))
        outcome: TurnOutcome = kwargs.setdefault("outcome", TurnOutcome())
        call = self._entry_call()
        # The entry's own turn: its first, or the turn of its record it continues (same id).
        mine = call is not None and not resumed and (
            call.turn is None or (continuing is not None and call.turn == kwargs["turn_id"]))
        key = call.key if mine else None
        if mine:
            call.turn = kwargs["turn_id"]
        line = {"key": key, "turn": kwargs["turn_id"], "action": kwargs.get("action")}
        if continuing is None:
            pinned = getattr(self.sandbox, "pinned_commits", None)
            pinned = ({name: commit for name, commit in pinned.items() if isinstance(commit, str)}
                      if isinstance(pinned, Mapping) else {})
            # How far the landing notices its first message carries reach (row K7, landing_notices).
            through = self.__dict__.pop("_notices_through", None)
            await self._turn_line(TURN_START, f"{self.agent_key or self.role} started a "
                                  f"{kwargs.get('action')} turn", {
                                      **line, "args_sha256": call.args_sha256 if mine else None,
                                      "task_receipt": kwargs.get("task_receipt"),
                                      # The runtime its model member names (the one ``driver_for`` wires
                                      # the driver from), so the agent map reads it from the record.
                                      "runtime": runtime_name(self),
                                      "base": dict(kwargs["history_base"]) if kwargs.get("history_base")
                                      else None,
                                      # The commit each toolkit's REPL reads this turn (rows K7, T1).
                                      **({"toolkits": pinned} if pinned else {}),
                                      **self._turn_start_fields(),
                                      **({"notices_through": through} if isinstance(through, int)
                                         and kwargs.get("action") not in ("resume", JOB_ACTION) else {})})
            right = getattr(self, "spawn_right", None)
            if getattr(right, "spawner", None) is not None:  # a new piece of work: its restart window
                right.spawner.turn_started(right.instance, kwargs.get("action"))  # starts afresh (6a A, D1)
        try:
            # The earlier turns did not fit the record (``_history_seed``): a fresh turn ends here; a
            # turn the unit resumes never seeded, so it clears what a seed left (review 13).
            overflow = self.__dict__.pop("_seed_overflow", None)
            if overflow is not None and continuing is None and not resumed:
                raise overflow
            await self._start_processes(tools)
            result = await self._seat_react(tools=tools, resumed=resumed, **kwargs)
        except Exception as exc:
            end = {**line, "outcome": end_outcome(filed=False, error=exc), **failure_data(exc)}
            try:
                await self._turn_line(TURN_END, f"{line['turn']} ended ({end['outcome']})", end)
            except Exception as ledger:  # noqa: BLE001 — the turn's own failure is the news
                exc.add_note(f"recording its end then raised: {ledger!r}")
            if mine:
                call.end = end
            raise
        end = {**line, "outcome": end_outcome(filed=outcome.filed_form is not None, error=None),
               "error_type": None}
        await self._turn_line(TURN_END, f"{line['turn']} ended ({end['outcome']})", end)
        if mine:
            call.end = end
        return result

    async def _start_processes(self, tools: Any) -> None:
        """The unit's REPL, started at its first turn and held after (step 5 R2g, user ruling Q7: one
        lazy start for every unit, starting units included): ``sandbox``, the turn's tools' own when
        they hold another; a REPL that died since is started again. Inside the turn, so a start that
        fails is the turn's recorded failure; a toolkit REPL that never ran and could not start stays
        failed for the unit (``PersistentSandbox.start_for_unit``, main's ruling on row T1's F5: each
        other toolkit's REPL starts at its first call, the same way). Its shell server starts at its
        first shell-server call (``units.wiring.UnitProcesses.start``; row TT, main's ruling), a start
        that fails raising out of that call as the turn's recorded failure, kept for the unit. An agent
        runtime's process starts in its driver's loop; an opener at its first read."""
        for sandbox in dict.fromkeys(s for s in (self.sandbox, getattr(tools, "sandbox", None)) if s is not None):
            start = getattr(sandbox, "start_for_unit", None)
            if start is not None:
                await start()
            elif hasattr(sandbox, "is_alive") and not sandbox.is_alive:
                await sandbox.start()

    # ── the toolkit a unit sees: its pinned view, and the landings it is told (row K7) ─────────

    def toolkits_seen(self) -> list[str]:
        """The toolkits this unit sees (CLAUDE.md §9.7 Kind B): those its definition runs (``toolkits``) and the
        one its grant authors into (``author_tools``). Reading another toolkit's source (the ``toolkits``
        place) is navigation: its landings are told only to the units that run it (main's ruling on row
        E1's F10, 2026-12-04). A unit with no definition to read sees none."""
        definable = "_definition" in self.__dict__ or getattr(type(self), "definition_name", None) is not None
        if not definable:
            return []
        definition = self.definition
        names = [*definition.toolkits, *([definition.author_toolkit] if definition.author_toolkit else [])]
        return list(dict.fromkeys(names))

    async def move_toolkit(self, *, why: str, toolkit: str | None = None) -> str | None:
        """An executing unit's view of each toolkit it runs moved to that checkout's HEAD (rows K7, T1):
        its registry reads that toolkit's manifests at that commit and the toolkit's REPL restarts on it
        (one not started takes it at its start); the other toolkits' views are untouched. ``toolkit``:
        that one alone (a holder's commit moves its target's); ``None``: each it runs (a fresh turn).
        Each view that moved from an earlier commit is recorded (``unit.toolkit.view``, one line per
        toolkit). Returns the new commit of ``toolkit`` (of its default toolkit when ``None``) when that
        view moved from an earlier one, else ``None`` (nothing moved, or a first pin). A unit with no
        backend, or a toolkit whose commit does not read, moves nothing there."""
        sandbox, registry = self.sandbox, self.registry
        if sandbox is None or registry is None or not hasattr(sandbox, "repl_of") or not hasattr(registry, "pin"):
            return None
        from auto_research.provenance.capture import toolkit_commit
        from auto_research.toolkit_contract import unit_toolkits

        try:
            contracts = unit_toolkits(self.definition)
        except ValueError:
            return None
        if toolkit is not None:
            contracts = [c for c in contracts if c.name == toolkit]
        if not contracts:
            return None
        heads = {c.name: await asyncio.to_thread(toolkit_commit, c.root) for c in contracts}
        repls = {name: sandbox.repl_of(name) for name in heads}
        before = {name: repl.pinned_commit for name, repl in repls.items()}
        heads = {name: head for name, head in heads.items()
                 if head is not None and not (head == before[name] and head == registry.pinned.get(name))}
        if not heads:
            return None
        await asyncio.to_thread(registry.pin, heads, owner=getattr(sandbox, "_view_owner", None))
        moved: dict[str, str] = {}
        for name, head in heads.items():
            await repls[name].move_to(head)
            if before[name] is not None and before[name] != head:
                moved[name] = head
                await self._record(TOOLKIT_VIEW, level=4,
                                   summary=f"{self.agent_key or self.role} reads {name} at {head[:10]} "
                                           f"(was {before[name][:10]}; {why})",
                                   data={"toolkit": name, "commit": head, "from": before[name], "why": why})
        if moved:
            # What the new commits' manifests leave unserved is said loudly (the launch refuses it; a
            # landing reaches no launch check): the problems of the toolkits that moved alone (T1-F8).
            problems = registry.problems_of(moved)
            if any(problems.values()):
                said = [*(f"{pkg} ({why_})" for pkg, why_ in sorted(problems["import_errors"].items())),
                        *problems["key_errors"], *problems["manifest_errors"]]
                at = ", ".join(f"{name} at {head[:10]}" for name, head in moved.items())
                await self._record("analyst.toolkit.load_error", level=2,
                                   summary=f"{at} serves not every tool: " + "; ".join(said), data=problems)
        return moved.get(toolkit if toolkit is not None else contracts[0].name)

    def landing_notices(self, *, restarted: str | None = None) -> list[str]:
        """The ruled notices (CLAUDE.md §9.7 Kind B) of every chain that landed a tool into a toolkit this unit
        sees (:meth:`toolkits_seen`), posted by another holder since this unit's last fresh turn
        started: each chain's ``pipeline.chain.notice`` line past what its latest ``unit.turn.start``
        of a fresh turn (a resumed turn is no fresh turn) says it was told (``notices_through``, the
        ledger sequence its read reached; else that line's own), in ledger order, so a notice posted
        between that read and that line is told at the next fresh turn. A unit's first fresh turn reads
        every notice posted since the unit opened (its first ``unit.spawn`` line; a starting unit's
        precede the run's start): a unit spawned after a chain closed starts on the toolkit as it
        stands and is told none of it (LV6, 2026-11-30: a starting worker idle until the landing was
        marked told and shown nothing). ``restarted``: the id of a recorded turn killed before anything
        of it ran, whose start line marked notices it never showed; that line is no fresh turn's read.
        A run with no ledger file, none. Sets :attr:`_notices_through` for the turn's start line
        (``Unit._react``)."""
        from auto_research.monitor.events import read_rows
        from auto_research.units.pipeline import CHAIN_NOTICE

        seen = set(self.toolkits_seen())
        path = getattr(self.monitor, "jsonl_path", None)
        if not seen or path is None:
            return []
        actor = self.agent_key or self.role
        run_id = getattr(self.monitor, "run_id", None)
        told: int | None = None
        opened: int | None = None
        through = 0
        notices: list[tuple[int, str]] = []
        for row in read_rows(path, needles=(f'"{TURN_START}"', f'"{CHAIN_NOTICE}"', '"unit.spawn"')):
            data = row.get("data") or {}
            if (run_id is not None and row.get("run_id") != run_id) or not isinstance(data, Mapping):
                continue
            sequence = row.get("sequence") if isinstance(row.get("sequence"), int) else 0
            if row.get("event") == "unit.spawn" and row.get("actor") == actor and opened is None:
                opened = sequence
            elif (row.get("event") == TURN_START and row.get("actor") == actor
                    and data.get("action") not in ("resume", JOB_ACTION)
                    and (restarted is None or data.get("turn") != restarted)):
                marked = data.get("notices_through")
                told = marked if isinstance(marked, int) else sequence
            elif row.get("event") == CHAIN_NOTICE:
                through = max(through, sequence)
                if data.get("toolkit") in seen and data.get("holder") != actor and data.get("text"):
                    notices.append((sequence, str(data["text"])))
        self._notices_through = max(through, told or 0)
        since = told if told is not None else (opened or 0)
        return [text for sequence, text in notices if sequence > since]

    async def take_toolkit(self, *, notices: bool = True, restarted: str | None = None) -> list[str]:
        """The fresh-turn hook of row K7, run before a fresh turn's task is read and again as it starts
        (idempotent until the turn's start line): an executing unit's view moves to its toolkit's HEAD
        (:meth:`move_toolkit`), and the notices of every landing it has not been told
        (:meth:`landing_notices`) are returned for the turn's first message. A turn answered or
        continued from its record keeps its view and is told nothing; with ``notices`` false (a job's
        answer, ruling R5: the notices are for the unit's own conversation) the view moves and no
        notice is taken. ``restarted``: :meth:`landing_notices`'s."""
        call = self._entry_call()
        if call is not None and call.pending() is not None:
            return []
        await self.move_toolkit(why="fresh_turn")
        if not notices:
            self.__dict__.pop("_notices_through", None)
            return []
        return self.landing_notices(restarted=restarted)

    def _restore_toolkit_view(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """A resumed unit reads each toolkit at the commit its last turn read (rows K7, T1): per
        toolkit, its latest ``unit.turn.start`` ``toolkits`` entry or ``unit.toolkit.view`` ``commit``,
        whichever came last."""
        sandbox, registry = self.sandbox, self.registry
        if sandbox is None or not hasattr(sandbox, "repl_of"):
            return
        actor = self.agent_key or self.role
        commits: dict[str, str] = {}
        for row in rows:
            data = row.get("data") or {}
            if row.get("actor") != actor or not isinstance(data, Mapping):
                continue
            if row.get("event") == TURN_START and isinstance(data.get("toolkits"), Mapping):
                commits.update({name: commit for name, commit in data["toolkits"].items() if isinstance(commit, str)})
            elif (row.get("event") == TOOLKIT_VIEW and isinstance(data.get("commit"), str)
                    and isinstance(data.get("toolkit"), str)):
                commits[data["toolkit"]] = data["commit"]
        for name, commit in commits.items():
            try:
                repl = sandbox.repl_of(name)
            except KeyError:  # a toolkit its seat no longer runs: nothing of it to restore
                continue
            if registry is not None and hasattr(registry, "pin"):
                try:
                    registry.pin({name: commit}, owner=getattr(sandbox, "_view_owner", None))
                except Exception:  # noqa: BLE001 — a pin a resume cannot take leaves the view to follow the head
                    # The checkout no longer holds it (a human rewrote the branch): the view follows the
                    # head at the unit's next start, as a unit's first turn does.
                    continue
            repl.pinned_commit = commit

    async def _seat_react(
        self,
        *,
        tools: Any,
        resumed: bool = False,
        declared: list[dict] | None = None,
        **kwargs: Any,
    ) -> tuple[list, list[FigureRef], list[DocumentRef]]:
        """Run :meth:`_react_loop`, as a seat of the quick channel when one is wired (E12).

        With a router the seat's quick channel (``guard.channel.Channel``, built by
        ``roles.seat_channel``) is composed beside the provider's tools with its hook, the seat is
        marked live for the loop's duration (so a text to it lands in its inbox rather than
        resuming it), and a turn that ends on its terminal tool is kept, so a later message can
        resume it. Without one this is exactly the loop.
        """
        from auto_research.agents.history import new_turn_id

        # The turn's id is fixed here, before the loop, so every part the loop records names THIS
        # turn even when another loop of the same seat runs beside it (a background resume).
        kwargs.setdefault(
            "turn_id", new_turn_id(getattr(self, "agent_key", None) or self.role)
        )
        # A regrant applies at every turn's start, a kept turn a text resumes included (row K6b): its
        # declared set grows by what the grant now gives (it never shrinks; a withdrawn tool stays
        # declared there and is refused).
        self._take_regrant()
        if declared is not None:
            declared = self._granted_since(declared)
        # A unit with no definition to read (a bare loop built by hand) holds no grant.
        definable = "_definition" in self.__dict__ or getattr(type(self), "definition_name", None) is not None
        pipeline = self.pipeline if definable else None
        if pipeline is None or pipeline.chain is not None:
            # No grant, or a turn whose role holds the chain itself (the lead's cycle, with the
            # debate's links: a residual, folded at step 6a when lead and worker become one analyst).
            return await self._channel_react(tools=tools, resumed=resumed, declared=declared, **kwargs)
        # Every other turn of a holder, whatever its entry (row K6; CLAUDE.md §9.7 Kind B; main's ruling B1): a
        # fresh turn, a brief, a job's answer, a kept turn a text resumes, a turn continued after a
        # stop. The pipeline is held for the whole turn, its tools declared, its chain editing the
        # loop's own conversation and naming this turn on its ledger lines.
        from auto_research.guard.report import report_holder

        chain = pipeline.open_turn(tools, report_holder(tools), kwargs["seed_messages"])
        chain.turn_id = kwargs["turn_id"]
        kwargs["share_messages"] = True
        failure: BaseException | None = None
        try:
            if kwargs.get("continuing") is not None:
                # A turn the run stopped in goes on: its chain takes back what it did, and the links it
                # left open are restored (row K8, ``units.pipeline.Chain.restore``).
                await chain.restore(self._ledger_rows(), getattr(self, "agent_key", None) or self.role,
                                    kwargs["turn_id"])
            return await self._channel_react(tools=tools, resumed=resumed, declared=declared, **kwargs)
        except BaseException as exc:
            failure = exc
            raise
        finally:
            await self._close_holder_turn(pipeline, chain, failure)

    async def _close_holder_turn(self, pipeline: Any, chain: Any, failure: BaseException | None) -> None:
        """A holder's turn is over, however it ended: its chain closed and released (released even when
        the close raised, C4b), and the briefs it filed, as they ended, kept for the restated state of the
        holder's later turns (C4) and on the ledger (``analyst.lead.chain_state``, so a new process restores
        them, C4b). A cleanup fault after the turn's own failure is recorded, never raised over it
        (§9.3.8: a ``ReactBudgetExhausted`` is never replaced)."""
        try:
            await pipeline.close_turn()
            lines = chain.state_lines()
            if lines:
                self._load_exchange()
                earlier = self._earlier_chain
                n = 1 + max((int(m.group(1)) for line in earlier if (m := _TURN_LABEL.match(line))), default=0)
                ended = [f"(turn {n}) {line[2:]}" for line in lines]
                earlier.extend(ended)
                await self._record("analyst.lead.chain_state", level=6,
                                   summary=f"{len(ended)} brief(s) of this turn, as they ended",
                                   data={"lines": ended})
        except Exception as cleanup:
            if failure is None:
                raise
            await self._record("analyst.lead.cleanup_failed", level=1,
                               summary=f"Closing the turn's chain after its failure failed: {cleanup!r}",
                               data={"error": repr(cleanup), "failure": repr(failure)})

    def _load_exchange(self) -> None:
        """The exchange, and a holder's chain lines of its earlier turns, from the run's ledger once (C4b)."""
        super()._load_exchange()
        if "_earlier_chain" in self.__dict__:
            return
        from auto_research.agents.history import chain_states

        key, monitor = getattr(self, "agent_key", None), getattr(self, "monitor", None)
        self._earlier_chain: list[str] = (
            chain_states(monitor, key, run_id=getattr(monitor, "run_id", None))
            if key and monitor is not None else []
        )

    def _pin_state(self) -> str | None:
        """The exchange with the human, then a holder's chain as the runtime holds it
        (``compaction.chain_block``)."""
        from auto_research.agents.compaction import chain_block

        self._load_exchange()
        parts = [part for part in [super()._pin_state(), chain_block(self)] if part]
        return "\n\n".join(parts) or None

    async def _channel_react(
        self,
        *,
        tools: Any,
        resumed: bool = False,
        declared: list[dict] | None = None,
        **kwargs: Any,
    ) -> tuple[list, list[FigureRef], list[DocumentRef]]:
        """:meth:`_seat_react`'s loop, once the turn's coding pipeline is held (or there is none)."""
        from auto_research.agents import roles
        from auto_research.agents.history import new_turn_id
        from auto_research.agents.react import LIST_PEERS_TOOL, WAIT_FOR_REPLY_TOOL

        coder = roles._coder_link(tools)
        if getattr(self, "channel", None) is None and (
            coder.session() is not None or coder.declared()
        ):
            # The lead reaches its coder only through `message(to="coder")`, so a lead that runs
            # authoring must be on a channel however it was built — a one-seat channel (no human,
            # no peers) when run_research did not put it on the team's.
            from auto_research.hitl.router import SeatRouter

            self.channel = SeatRouter(self.ensure_run_control(), monitor=self.monitor)
            self.channel.register(self.agent_key, self)
        # The turn's id is fixed here, before the loop, so every part the loop records names THIS
        # turn even when another loop of the same seat runs beside it (a background resume).
        kwargs.setdefault(
            "turn_id", new_turn_id(getattr(self, "agent_key", None) or self.role)
        )
        # This turn's own outcome (D4): whether ITS turn_end was accepted, and who sent the texts
        # it put back after filing (D5). Per turn, so a background resume of the same seat cannot
        # overwrite it the way it can the shared `last_filed_form`.
        outcome: TurnOutcome = kwargs.setdefault("outcome", TurnOutcome())
        session: dict[str, Any] = kwargs.setdefault("session", {})
        if getattr(self, "channel", None) is None:
            try:
                return await self.driver.loop(tools=tools, **kwargs)
            except Exception:
                if not resumed and kwargs.get("action") != JOB_ACTION:
                    self._kept_turn = None
                raise
        channel = roles.seat_channel(self, tools, resumed=resumed, declared=declared)
        kwargs["free_tools"] = frozenset(kwargs.get("free_tools", frozenset())) | {
            WAIT_FOR_REPLY_TOOL, LIST_PEERS_TOOL
        }
        control = getattr(self, "run_control", None)
        if control is not None:
            control.set_live(self.agent_key, True)
        try:
            result = await self.driver.loop(tools=tools, channel=channel, **kwargs)
        except Exception:
            # A fresh turn that ends unfiled leaves the kept turn from an earlier round stale: a
            # text resuming it would continue a session that has moved past it (B2 review). An
            # answer to a job that failed leaves it as it was (RC2): the job ran beside the seat's work.
            if not resumed and kwargs.get("action") != JOB_ACTION:
                self._kept_turn = None
            raise
        finally:
            if control is not None:
                control.set_live(self.agent_key, False)
        if outcome.filed_form is not None and kwargs.get("terminal_tools"):
            self._kept_turn = {
                "messages": result[0],
                # The turn that left this conversation: a resume continues it in the ledger.
                "turn_id": kwargs["turn_id"],
                # The turn's own source and validator: a resume runs on them as they ended.
                "tools": tools,
                "declared": channel.definitions(),
                "session": session,
                "kwargs": {
                    k: v for k, v in kwargs.items()
                    if k in ("cap", "free_tools", "absolute_cap", "terminal_tools", "validator")
                },
                "job": kwargs.get("action") == JOB_ACTION,  # a filed answer to a job (RC2)
            }
        elif kwargs.get("terminal_tools") and not resumed and kwargs.get("action") != JOB_ACTION:
            # A fresh turn that ended unfiled leaves the kept turn from an earlier round stale, as
            # a fresh turn that raised does (B2 review): a text then reaches the seat's next turn,
            # never a resume of a conversation the seat has moved past (step 3 DR3 review F1).
            self._kept_turn = None
        if outcome.requeued_from and self.has_kept_turn():
            # D5: texts that arrived in the batch that filed were put back in the inbox. The
            # seat is woken once the whole turn — the role method and its cleanup — is over
            # (`_one_turn_at_a_time`), so the resume never runs beside it.
            self.__dict__.setdefault("_pending_wake", []).extend(outcome.requeued_from)
        return result

    def has_kept_turn(self) -> bool:
        """Whether this seat finished a turn a message can resume (E12)."""
        return getattr(self, "_kept_turn", None) is not None

    @_one_turn_at_a_time
    async def resume(self) -> None:
        """Resume the kept turn to read what reached the inbox: the seat's normal loop, normal
        tools and cap, exit only by ``turn_end`` — with the filed report final (E12)."""
        from auto_research.run_control import WAKING_KINDS

        kept = getattr(self, "_kept_turn", None)
        if kept is None:
            return
        # A resume the run stopped in (step 5 R2h): it goes on in its own turn id whatever waits.
        unfinished = self.unfinished_turn()
        continued = unfinished.turn if unfinished is not None and unfinished.resume else None
        control = getattr(self, "run_control", None)
        if continued is None and control is not None and not any(
            entry.kind in WAKING_KINDS for entry in control.peek_inbox(self.agent_key)
        ):
            # A fresh turn that ran first (the seat's turns run one at a time) already read what
            # this resume was started for; a notice alone waits for the seat's next turn.
            return
        # Live before the first await: a second text arriving while this resume reads the ledger
        # lands in the inbox instead of starting a second resume of the same turn (B8 review).
        if control is not None:
            control.set_live(self.agent_key, True)
        try:
            if "pending" in kept:  # restored from the ledger (step 5 R2d): built now, at its first use
                kept = await self._materialize_kept(kept)
            if continued is not None:
                self._clear_unfinished()
                await self._continue_resume(kept, continued)
            else:
                await self._resume_kept(kept)
        finally:
            if control is not None:
                control.set_live(self.agent_key, False)

    def unfinished_turn(self) -> "Unfinished | None":
        """The turn the run stopped in, as :meth:`restore` read it (:class:`Unfinished`): a resume of
        the kept turn that had begun (its texts shown, its calls made), which :meth:`resume` goes on
        with in its own turn id, or any other, which its caller re-issues by key; ``None`` when the
        unit's last turn ended (or a resume was killed before anything of it ran: the texts it was
        woken for are still in its inbox)."""
        return self.__dict__.get("_unfinished")

    def _clear_unfinished(self) -> None:
        """The turn the run stopped in is the seat's no longer: a job waiting for it (:meth:`after_unfinished`)
        takes the seat after it (row RC2)."""
        self._unfinished = None
        cleared = self.__dict__.pop("_unfinished_cleared", None)
        if cleared is not None:
            cleared.set()

    def kept_answer(self) -> bool:
        """Whether the kept turn a text resumes is a filed answer to a job (row RC2)."""
        kept = getattr(self, "_kept_turn", None) or {}
        if "pending" in kept:
            record = self.turns.get(kept["pending"])
            return record is not None and record.action == JOB_ACTION
        return bool(kept.get("job"))

    def _reissued(self, turn: str) -> None:
        """Its caller re-issued the turn the run stopped in (:func:`keyed_turn`, R2h): the seat is no
        longer held busy for it (``SeatRouter._busy``), and once the entry is over it is woken for
        what still waits in its inbox (a turn answered from its record shows none of it), as a turn
        that filed is (``_pending_wake``, D5)."""
        unfinished = self.unfinished_turn()
        if unfinished is None or unfinished.resume or unfinished.turn != turn:
            return
        self._clear_unfinished()
        control = getattr(self, "run_control", None)
        if control is not None and self.agent_key:
            self.__dict__.setdefault("_pending_wake", []).extend(
                (entry.sender, entry.kind) for entry in control.peek_inbox(self.agent_key))

    async def _continue_resume(self, kept: dict[str, Any], turn: str) -> None:
        """Go on with a resume of the kept turn the run stopped in (step 5 R2h; user ruling: a unit
        the run stopped mid-turn resumes mid-turn): the door's replay of that turn (its calls in
        flight answered as interrupted, its batch closed, the restart said: :meth:`_continuation`),
        then the loop on its conversation rebuilt from the ledger, in the same turn id, with its
        counters and the set its last call declared; the texts it was shown are in that
        conversation. Like :meth:`_resume_kept`, the kept turn moves to it."""
        from auto_research.guard.report import report_drafts

        actor = self.agent_key or self.role
        rows = self._ledger_rows()
        drafts = report_drafts(rows).get((actor, turn))
        ledger, session, continuing = await self._continuation(rows, self.turns[turn], kept["tools"], drafts)
        messages = ledger.turn.messages
        declared = next((c.tools for c in reversed(ledger.turn.calls) if c.tools is not None), kept["declared"])
        saved_form, saved_response = self.last_filed_form, self.last_response
        try:
            await self._react(turn_id=turn, seed_messages=messages, share_messages=True, tools=kept["tools"],
                              action="resume", resumed=True, declared=declared, require_terminal=True,
                              session=session, continuing=continuing, **kept["kwargs"])
        finally:
            self.last_filed_form, self.last_response = saved_form, saved_response
            if self._kept_turn is kept:
                kept["messages"], kept["turn_id"] = messages, turn

    async def _resume_kept(self, kept: dict[str, Any]) -> None:
        from auto_research.agents.history import new_turn_id

        tools = kept["tools"]  # its REPL started again, if it died, as the turn starts (_start_processes)
        saved_form, saved_response = self.last_filed_form, self.last_response
        turn_id = new_turn_id(getattr(self, "agent_key", None) or self.role)
        # B8: the kept turn is resumed from its rebuild in the run ledger — the record, not the
        # process's memory of it — whenever the ledger holds it (it always does in a run). The
        # rebuilt list becomes the kept list, so a failure or a later resume sees what this one
        # appended.
        # A runtime session holds its own conversation: only our loop re-sends the kept one.
        rebuilt, diverged = (await self._kept_turn_rebuild(kept) if self.driver.replays
                             else (None, False))
        if rebuilt is not None:
            kept["messages"] = rebuilt
        try:
            await self._react(
                turn_id=turn_id,
                seed_messages=kept["messages"], share_messages=True, tools=tools,
                action="resume", resumed=True, declared=kept["declared"],
                require_terminal=True,
                # A diverged kept list is recorded whole rather than by a base the ledger would
                # rebuild differently (which would poison every later rebuild of this seat).
                history_base=(
                    {"through": kept["turn_id"], "view": "verbatim",
                     "count": len(kept["messages"])}
                    if kept.get("turn_id") and not diverged else None
                ),
                session=kept.get("session"),
                **kept["kwargs"],
            )
        finally:
            self.last_filed_form, self.last_response = saved_form, saved_response
            # The kept list is shared, so whatever this resume appended is on it whether or not it
            # filed; the turn that recorded those appends is the one a next resume continues.
            if self._kept_turn is not None and self._kept_turn["messages"] is kept["messages"]:
                self._kept_turn["turn_id"] = turn_id

    async def _kept_turn_rebuild(self, kept: Mapping[str, Any]) -> tuple[list | None, bool]:
        """``(the kept turn rebuilt from the ledger, diverged)``.

        ``(None, False)`` without a ledger or turn id. A rebuild that does not match the kept list
        in memory is ``(None, True)``, recorded as ``*.history.diverged`` at level 1 with the first
        message that differs; the kept list is resumed then.
        """
        monitor, turn_id = self.monitor, kept.get("turn_id")
        if monitor is None or not turn_id or (
            getattr(monitor, "jsonl_path", None) is None and getattr(monitor, "chatter", 10) < 10
        ):
            return None, False
        from auto_research.agents.history import conversation, encode_message

        actor = getattr(self, "agent_key", None) or self.role
        first_diff = None
        try:
            rebuilt = await asyncio.to_thread(
                conversation, monitor, actor, turn_id, run_id=getattr(monitor, "run_id", None)
            )
            error = None
        except Exception as exc:  # noqa: BLE001 — the kept list still holds the turn
            rebuilt, error = None, repr(exc)
        if rebuilt is not None:
            mine = [encode_message(m) for m in kept["messages"]]
            theirs = [encode_message(m) for m in rebuilt]
            if mine == theirs:
                return rebuilt, False
            first_diff = next(
                (i for i, (a, b) in enumerate(zip(mine, theirs)) if a != b), min(len(mine), len(theirs))
            )
            error = "the ledger's rebuild differs from the kept turn"
        await self._record(
            f"{self.role}.history.diverged", level=1,
            summary=f"{actor}: resuming from the kept turn (the ledger rebuild did not serve)",
            data={"error": error, "turn": turn_id, "first_differing_message": first_diff},
        )
        return None, True

    def _viewable_by_message(self, handle: str) -> bool:
        """A receipt of this run: any seat may open it, so a brief may name it (view is global)."""
        from auto_research.agents import roles

        return roles._seat_viewable(self, handle)

    def ensure_run_control(self) -> Any:
        """This seat's RunControl, creating one when the role runs without a run (a benchmark's
        lead), so the coder's messages still reach its inbox; its inbox recorded on the unit's
        ledger when its monitor keeps one and the control records on none yet (step 5 R2c: a run
        binds its own where it builds it)."""
        from auto_research.run_control import RunControl

        ledger = self.monitor if callable(getattr(self.monitor, "record_now", None)) else None
        if self.run_control is None:
            self.run_control = RunControl(ledger=ledger)
        elif ledger is not None and getattr(self.run_control, "ledger", ledger) is None:
            self.run_control.bind_ledger(ledger)
        if not self.agent_key:
            self.agent_key = self.role
        return self.run_control

    # ── the citable scope: what the reports it received cite ──────────────────────────────────

    def citable(self, lookup: Any) -> Any:
        """``lookup`` (a turn's ``ScopedLookup``; ``None`` passes) widened by what the reports of the
        unit's child units cite, now and as later ones are shown to it (:meth:`admit_received`): the
        one mechanism by which a received report's receipts become citable, as the lead's are its
        workers' (``agents.roles._receipt_scope``)."""
        if lookup is not None:
            lookup.admit(self._received)
            self._citing.add(lookup)
        return lookup

    def admit_received(self, handles: Sequence[str]) -> None:
        """Admit ``handles`` (the receipts a child's filed report cites) to the unit's citable scope:
        every scope it built (:meth:`citable`) and every one it builds later."""
        fresh = [h for h in handles if h not in self._received]
        self._received.extend(fresh)
        for lookup in list(self._citing):
            lookup.admit(fresh)

    def _note_inbox(self, entry: Any) -> None:
        """A text the seat is shown (``AgentRole._note_inbox``); a child's report (``report``) and the
        answer to a job it asked (``answer``, row RC2), each put only by the run's spawn registry, admit
        the receipts they cite (:meth:`admit_received`)."""
        super()._note_inbox(entry)
        if getattr(entry, "kind", None) in RECEIVED_KINDS:
            self.admit_received(tuple(getattr(entry, "handles", ()) or ()))

    async def _history_seed(self) -> tuple[list, dict | None]:
        """This seat's opening messages for its next turn, and the base to record (B2). A turn starting
        while the run's stop is under way holds first (``guard.stop``, row TT): its record may fork on
        the model.

        Every unit is one session across its turns (human ruling 2026-10-18): each brief turn and
        the reviewer's route turn open with this, then that turn's own task.

        At a turn boundary the earlier turns become ONE user message: the seat's latest turn,
        rebuilt from the run ledger (this run's rows only), is compacted by the same mechanism as
        within a turn (the record of ``harness.context``, user rulings 2026-11-19/20), with its
        task not kept. A turn of at least the cold-cache floor (``compaction_cold_min_tokens``) is
        read by a fork of the seat's own model over that turn's conversation, with the tools its
        last call declared refused; a smaller one is compacted by code alone. No earlier assistant
        turn is replayed, so no earlier thinking is sent, on any provider. Empty — a fresh seed —
        with no ledger to read, no earlier turn, or a ledger that does not rebuild (recorded at
        level 1).

        The mechanism is the harness's (``harness.context.history_seed``); the ledger read of the
        earlier turns is this role's (``compaction.earlier_turns``).
        """
        gate = getattr(self, "stop_gate", None)
        if gate is not None:
            await gate.hold()
        from auto_research.agents import compaction
        from auto_research.harness import context

        self._seed_overflow = None
        call = self._entry_call()
        if call is not None and call.pending() is not None:
            # A re-issued call's turn is the ledger's (``run_turn``): no seed, no fork.
            return [], None
        # A fresh session carries no figure; the earlier turns' read notes those a continued one does.
        self._session_figures = set()
        try:
            return await context.history_seed(
                compaction.context_host(self), prompt=self.prompt,
                earlier=await compaction.earlier_turns(self),
            )
        except context.ContextTooLarge as exc:
            # The earlier turns do not fit the record's cap (user ruling 2026-12-02): the turn this
            # seed opens starts and ends at once as the unit's recorded failure (``_react``), its
            # caller told, rather than failing before any turn exists.
            self._seed_overflow = exc
            return [], None

    def attach_figures(self, figures: Sequence[FigureRef], *, also: Sequence[str] = ()
                       ) -> tuple[list[FigureRef], list[dict[str, str | None]]]:
        """``(figures to attach to the message showing them, the rest named by handle)`` (R7): a
        child's report's placed figures, as its delivery shows them (step 6a row S).

        Each figure once per session, by hash: one the session carried already (its earlier turns,
        ``_session_figures``, read by :meth:`_history_seed`; or attached earlier in this session) is
        named in its transcript. The set is then bounded like a boundary's (``images.keep_newest``,
        one set per figure): all while they fit 40k image tokens, else the newest within 20k; every
        figure left out is named by its receipt handle, which ``view_receipt`` opens. ``also``: the hashes
        attached to an earlier message of the same drain. Nothing is noted here: a figure is carried once
        the message showing it is shown (:meth:`carry_figures`), so a text handed back unshown attaches
        its figures again when it is shown."""
        from auto_research.agents import images as image_budget
        from auto_research.agents.history import figure_entries

        seen: set[str] = {*self.__dict__.get("_session_figures", ()), *also}
        fresh: list[FigureRef] = []
        for figure in figures:
            if figure.sha256 not in seen and all(f.sha256 != figure.sha256 for f in fresh):
                fresh.append(figure)
        kept = image_budget.keep_newest([[f] for f in fresh])
        kept_ids = {id(f) for f in kept}
        left = [f for f in fresh if id(f) not in kept_ids]
        named = [
            {"handle": entry["handle"], "caption": entry["ref"].get("caption")}
            for entry in figure_entries(left, self.receipts)
        ]
        return kept, named

    def carry_figures(self, figures: Sequence[FigureRef]) -> None:
        """Note ``figures`` as carried by the session: the message attaching them was shown."""
        self.__dict__.setdefault("_session_figures", set()).update(f.sha256 for f in figures)

    # ── a turn ──────────────────────────────────────────────────────────────────────────────

    def seed(self, history: list | None, payload: Mapping[str, Any]) -> list:
        """A fresh turn's opening: the earlier turns (``history``) or the system prompt, then the
        task as one user message."""
        from auto_research.agents.roles import _payload_text

        return [
            *(history or [ModelMessage(role="system", content=self.prompt)]),
            ModelMessage(role="user", content=_payload_text(payload)),
        ]

    def execution_source(self, **turn: Any) -> Any:
        """This turn's tools, the one provider of every team unit (user ruling 2026-12-04, D9): a
        ``SandboxToolProvider`` over the unit's registry and sandbox, in its work folder, with the web
        tools when the definition grants ``web`` (the unit's web source), minting under the unit's
        store and source, refusing a store-writing tool where the unit holds reader keys (its
        ``reach.stores``); ``turn`` holds the turn's fields (``figure_sink``, ``report_workspace``,
        ``extra_tools``: a role's own tools), followed by the ``retire`` set's tools when the definition
        holds it (``agents.retire_tools``); a storing tool is refused under the store's space floor
        (``space``, set at its wiring). Its reads and input hashing go through the unit's opener
        (``unit.opener``, set at its wiring)."""
        from auto_research.agents import roles

        web = "web" in self.definition.tool_sets
        if "retire" in self.definition.tool_sets:
            turn["extra_tools"] = [*turn.get("extra_tools", ()), *self._retire_tools()]
        return roles.SandboxToolProvider(
            self.registry, self.sandbox, cwd=self.report_dir, opener=getattr(self, "opener", None),
            web_source=(self.web_source or roles.WebSource()) if web else None,
            receipts=self.receipts,
            receipt_source=self.source if self.receipts is not None else None,
            store_records=self.store_records,
            store_roles=dict(self.definition.reach.stores),
            space=self.space,
            **turn,
        )

    def _retire_tools(self) -> list[Any]:
        """The ``retire`` set's tools over the unit's retire context, each answer receipted under its
        source."""
        from auto_research.agents.retire_tools import RetireContext, retire_tools
        from auto_research.guard.inputs import Scope

        context = self.retire_context or RetireContext(
            run_id="", instance=self.agent_key or self.definition.name, stores={}, reconciler=lambda _store: None)
        scope = Scope(store=self.receipts, source=self.source if self.receipts is not None else None,
                      opener=getattr(self, "opener", None))
        return retire_tools(context, scope)

    def free_tools(self) -> frozenset[str]:
        """The tools that cost the unit no budget: the report tools, free on every graph loop
        (ruling 2026-09-15: refining a report is not evidence gathering, and a refused ``turn_end``
        must not cost a grace round), and with the coding pipeline its drive tools, bounded by the
        session's own submit and debate caps, and the wait (a short timeout is raised to the
        configured floor, so the absolute ceiling bounds it). The absolute ceiling bounds them all."""
        from auto_research.agents.react import RESPOND_TO_REVIEW_TOOL, SUBMIT_TOOL, WAIT_FOR_REPLY_TOOL
        from auto_research.guard.report import REPORT_TOOLS

        pipeline = {SUBMIT_TOOL, RESPOND_TO_REVIEW_TOOL, WAIT_FOR_REPLY_TOOL}
        return frozenset(REPORT_TOOLS | (pipeline if self.pipeline is not None else set()))

    async def validate(self, checks: UnitTurn) -> list[Any]:
        """The turn's problems (``guard.jobs.Problem``): every report of the turn through its class's
        jobs, as ``orchestration.yaml`` configures them (row RC0, ruling 3): the result report of the
        definition's report kind, then each open brief. A definition names no job, so none is dropped."""
        import dataclasses

        from auto_research.agents.report_jobs import turn_problems

        if checks.records is None and self.store_records is not None:
            checks = dataclasses.replace(checks, records=self.store_records)  # a brief's records are read there
        # The exit rule of a holder of the coding pipeline, whatever its report class (row K4): no
        # turn ends while one of its kind B groups is open.
        open_work = self.pipeline.exit_problems() if self.pipeline is not None else []
        # A turn answering a job files an ``answer`` (row RC2): its class's jobs judge it.
        return [*open_work, *await turn_problems(checks.report_class or self.definition.report, checks)]

    def granted_tools(self, source: Any) -> frozenset[str]:
        """Every tool name the definition grants this unit: the report and channel tools, its sets'
        tools, its backend's, the coding pipeline's, and with toolkits the tools ``source``'s
        registry declares, but another declared toolkit's."""
        from auto_research.agents.react import CHANNEL_TOOLS, WAIT_FOR_REPLY_TOOL
        from auto_research.guard.report import REPORT_TOOLS
        from auto_research.units.definitions import CODING_PIPELINE_TOOLS, EXECUTION_TOOLS, TOOL_SETS

        definition = self.definition
        granted = set(REPORT_TOOLS) | set(CHANNEL_TOOLS)
        for name in definition.tool_sets:
            granted |= set(TOOL_SETS[name])
        if definition.execution:
            granted |= set(EXECUTION_TOOLS)
        if self.pipeline is not None:
            granted |= {*CODING_PIPELINE_TOOLS, WAIT_FOR_REPLY_TOOL}
        if definition.grant is not None and definition.grant.spawn:
            from auto_research.guard.channel import REBRIEF_TOOL, REGRANT_TOOL, SPAWN

            granted |= {SPAWN, REGRANT_TOOL, REBRIEF_TOOL}
        if self.ask_right is not None:  # every unit of a run may ask another (row RC2)
            from auto_research.guard.channel import ASK

            granted.add(ASK)
        # The turn's source's registry, else the unit's own (the librarian's provider holds its backend's
        # tools as extra tools, ``agents.roles.LibrarianIOAgent``).
        registry = getattr(source, "registry", None) or self.registry
        if definition.toolkits and registry is not None:
            # Every tool but another declared toolkit's (`toolkit_contract.owner`: the declared
            # toolkit a tool's key names): the toolkits the definition names, the backend's MCP
            # tools, and a name no declared toolkit owns (which grounds nothing, §9.3.3).
            from auto_research.toolkit_contract import owner

            for name in (d.get("name") for d in registry.tool_definitions()):
                kind = registry.kind_for_function(name)
                if registry.is_mcp(kind) or owner(kind) in (None, *definition.toolkits):
                    granted.add(name)
        return frozenset(granted)

    def check_granted(self, source: Any) -> None:
        """A wiring fault, raised before any model call: ``source`` declares a tool its unit's
        definition does not grant."""
        declared = [d.get("name") for d in source.tool_definitions()]
        stray = sorted(set(declared) - self.granted_tools(source))
        if stray:
            raise RuntimeError(
                f"{self.agent_key or self.role}: the turn's tools declare {', '.join(stray)}, which "
                f"its definition ({self.definition_name}) does not grant"
            )

    # ── a turn from a brief (a spawned unit's, step 5) ────────────────────────────────────────

    def mint_brief(self, brief: str) -> str | None:
        """The brief a unit was handed as its input receipt (``input:hN``, a dispatched brief, which
        grounds nothing; idempotent per text), or ``None`` without a store or text."""
        if self.receipts is None or not str(brief or "").strip():
            return None
        return self.receipts.mint_input(str(brief)).handle

    @keyed_turn
    @_one_turn_at_a_time
    async def run_brief(self, brief: str, *, sender: str) -> Any:
        """One fresh turn from ``brief``, the task ``sender`` (its parent's instance) handed it: the
        one entry every definition shares (user ruling Q3, 2026-11-22). The brief is minted as the
        turn's input receipt (:meth:`mint_brief`); the turn runs through :meth:`run_turn` on the
        source, report and validator inputs the unit's report kind takes (:meth:`_brief_turn`), so
        its prompt, tools and report are its definition's, its report's jobs its class's. Returns the filed report;
        raises when the turn ends without an accepted ``turn_end`` (nothing is composed for it)."""
        from auto_research.provenance.bindings import escape_reserved

        task_receipt = self.mint_brief(brief)
        call = self._entry_call()
        # A re-brief (row 6a N, ``brief/<n>`` past the spawn's ``brief/1``): the next piece of work.
        again = call is not None and isinstance(call.key, str) and call.key.startswith("brief/") \
            and call.key != "brief/1"
        opening = (f"{sender} hands you this brief, your next piece of work. Do the work it asks with your "
                   "tools, building on what you did before, write" if again else
                   f"{sender} started you with this brief. Do the work it asks with your tools, write")
        payload: dict[str, Any] = {
            # A ⟦ ⟧ the parent wrote prints as a bracket: only the runtime draws a box (review F2, row 5).
            "brief": escape_reserved(brief),
            "brief_receipt": task_receipt,
            "from": sender,
            "your_turn": (
                f"{opening} your report with write_report and edit_report, then call turn_end: your filed "
                f"report and the receipts it cites go to {sender}. Rest every value on a citation of a "
                "receipt you produced or one a report you received cites."
            ),
        }
        history, base = await self._history_seed()
        self._take_regrant()  # the turn's task reads the grant in force (O1-fix2 F3)
        source, checks, filed = await self._brief_turn(payload)
        end = await self.run_turn(TurnTask(
            action="brief", messages=self.seed(history, payload), base=base, source=source,
            checks=checks, task_receipt=task_receipt,
        ))
        report = filed() if end.filed else None
        if inspect.isawaitable(report):  # the librarian's read-back records and lays down its filing
            report = await report
        if end.restored:
            self._after_restored(end)
        if report is None:
            raise RuntimeError(f"{self.agent_key or self.role}'s turn from its brief ended without an "
                               "accepted turn_end")
        return report

    async def _brief_turn(self, payload: dict[str, Any], *, answer: Any = None
                          ) -> tuple[Any, UnitTurn, Callable[[], Any]]:
        """``(source, checks, filed)`` of a turn from a brief: the turn's tools, what its validators
        read, and how its filed report is read back; ``payload`` (the turn's task) may gain what the
        source names (its environment). Each role class supplies its own, by its report kind.

        ``answer`` (a turn answering a job, row RC2: :meth:`_answer_workspace`'s factory, called with
        the turn's citable scope) makes the turn write that answer instead of its report: the source is
        the role's own, its ``answer_workspace`` the answer's, served first by the report tools
        (``guard.report.surface_of``); no counter, figure catalog or result workspace of the role moves."""
        raise NotImplementedError(f"{type(self).__name__} runs no turn from a brief")

    # ── a job another unit asked (row RC2) ─────────────────────────────────────────────────────

    def _answer_workspace(self, job: str) -> Callable[[Any], Any]:
        """A factory of the answer workspace of job ``job``: called with the turn's citable scope, it
        returns a report workspace for an ``AnswerReport`` (class ``answer``) recorded in the unit's
        report folder as ``answer_<job>.jsonl``, citing under the unit's source."""
        from pathlib import Path

        from auto_research.agents.react import (
            ANSWER_DESCRIPTION, ANSWER_REPORT_FIELDS, ANSWER_STATUS_VALUES, ReportWorkspace,
        )
        from auto_research.agents.report_jobs import ANSWER_CLASS
        from auto_research.schemas import AnswerReport
        from auto_research.units.spawn import call_segment

        if self.report_dir is None:
            raise RuntimeError(f"{self.agent_key or self.role} answers a job in its report folder; the "
                               "runtime wires one (units.wiring.wire_unit)")

        def build(scope: Any) -> Any:
            if scope is not None and hasattr(scope, "admit"):
                # The unit's citable scope (CLAUDE.md §7: view is global, citing is scoped): its own
                # receipts and the inputs, plus what the reports it received cite, as its filed turns
                # admitted them (each ``unit.turn.result``'s ``admitted``) and its children's and answers'.
                scope.admit(self._admitted_before())
            return ReportWorkspace(
                report_path=Path(self.report_dir) / f"answer_{call_segment(job)}.jsonl",
                report_model=AnswerReport, catalog={}, prose_fields=ANSWER_REPORT_FIELDS,
                status_values=ANSWER_STATUS_VALUES, report_class=ANSWER_CLASS, receipts=scope,
                receipt_source=self.source, edit_description=ANSWER_DESCRIPTION,
                viewable=self._viewable_by_message,
            )
        return build

    def _admitted_before(self) -> list[str]:
        """What the unit's filed turns (but answers to jobs) admitted to their citable scope: the receipts
        the reports they received cite (their ``unit.turn.result`` ``admitted``), oldest first, once."""
        admitted: dict[str, None] = {}
        for record in self.turns.values():
            result = record.result or {}
            if result.get("outcome") == "filed" and result.get("entry") != JOB_ENTRY:
                admitted.update(dict.fromkeys(result.get("admitted") or ()))
        return list(admitted)

    async def after_unfinished(self, key: str | None = None) -> None:
        """Return once the turn the run stopped in (a resumed run, R2h) is no longer the seat's: its
        caller re-issued it (:meth:`_reissued`), or the seat's resume of its kept turn went on with it
        (:meth:`resume`), so a job takes the seat after that turn, never before it. A turn the run
        stopped in under ``key`` itself (the job's own) is not waited for."""
        while True:
            unfinished = self.unfinished_turn()
            if unfinished is None:
                return
            record = self.turns.get(unfinished.turn)
            if key is not None and record is not None and record.key == key:
                return
            await self.__dict__.setdefault("_unfinished_cleared", asyncio.Event()).wait()

    async def run_job(self, brief: str, *, sender: str, job: str, key: str | None = None) -> Any:
        """Answer job ``job`` that ``sender`` asked (row RC2): once the seat is free (after a turn the
        run stopped in, :meth:`after_unfinished`; after its current turn, the seat's turn lock), one
        fresh turn of its own definition (:meth:`_answer_job`). Returns the filed ``AnswerReport``;
        raises when the turn ends without an accepted ``turn_end``."""
        await self.after_unfinished(key)
        return await self._answer_job(brief, sender=sender, job=job, key=key)

    @keyed_turn
    @_one_turn_at_a_time
    async def _answer_job(self, brief: str, *, sender: str, job: str) -> Any:
        """The turn answering a job (:meth:`run_job`; keyed ``job/<id>`` by the run's spawn registry, so
        a resumed run re-issues it and the unit's own record answers it): the brief minted as the turn's
        input receipt, the seat's own history as its seed, its definition's tools and caps, and an
        answer workspace of its own (:meth:`_answer_workspace`) judged by the ``answer`` class's jobs.
        Its result report, briefs, counters and side outputs stay as they were; a filed answer becomes
        the kept turn a text resumes, a failed one leaves the kept turn as it was."""
        from auto_research.agents.report_jobs import ANSWER_CLASS

        task_receipt = self.mint_brief(brief)
        payload: dict[str, Any] = {
            "job": job,
            "brief": brief,
            "brief_receipt": task_receipt,
            "from": sender,
            "your_turn": (
                f"{sender} asks you this job. Answer it with your tools, write your answer with "
                "write_report and edit_report, then call turn_end: your filed answer and the receipts it "
                f"cites go to {sender}. Your result report stands as filed. Rest every value on a "
                "citation of a receipt you produced or one a report you received cites; the receipts the job names "
                "are for you to open with view_receipt."
            ),
        }
        history, base = await self._history_seed()
        self._take_regrant()  # as run_brief: the catalogue reads the grant in force
        source, checks, filed = await self._brief_turn(payload, answer=self._answer_workspace(job))
        checks = dataclasses.replace(checks, report_class=ANSWER_CLASS)
        end = await self.run_turn(TurnTask(
            action=JOB_ACTION, messages=self.seed(history, payload), base=base, source=source,
            checks=checks, task_receipt=task_receipt,
        ))
        report = filed() if end.filed else None
        if report is None:
            raise RuntimeError(f"{self.agent_key or self.role}'s turn answering job {job} ended without an "
                               "accepted turn_end")
        return report

    async def run_turn(self, task: TurnTask) -> TurnEnd:
        """Run one fresh turn: the loop over ``task.source`` with the report tools and the channel,
        its caps, free and terminal tools from the definition and its reports' jobs from their
        classes (:meth:`validate`); the only exit is
        an accepted ``turn_end`` (§2b), else the budget's honest failure is raised."""
        from auto_research.agents import roles
        from auto_research.agents.react import TURN_END_TOOL
        from auto_research.units.definitions import CAP_KEYS

        self._take_regrant()  # a regrant applies at the turn's start (row K6b)
        if self.seat is not None:
            # A seat reads its file at each fresh turn (§9.4): a change the runtime wrote takes effect
            # here; a file changed outside the runtime is refused (its hash is the recorded one).
            from auto_research.units.seats import read_seat

            self.seat = read_seat(self.seat.path, sha256=self.seat.sha256)
            self.definition = self.seat.definition
        if self.pipeline is not None and task.checks is not None and task.checks.pipeline_target is None:
            # A holder's tool briefs are checked against its grant's toolkit (row K6), whatever its role.
            task.checks = dataclasses.replace(task.checks, pipeline_target=self.pipeline.target)
        definition = self.definition
        self.check_granted(task.source)
        job = task.action == JOB_ACTION  # an answer files no brief and leaves the role's own (RC2)
        if not job:
            self.filed_briefs = {}
        outcome = TurnOutcome()
        options: dict[str, Any] = {}
        call = self._entry_call()
        if call is not None and call.turn is None:
            call.scope = _scope_of(task.checks)
        record = call.pending() if call is not None else None
        restarted: str | None = None  # a recorded turn nothing of which ran: it starts afresh
        if record is not None:
            call.taken = True
            ended = await self._from_record(task, record, call, outcome)
            if ended is not None:
                if ended.filed and not job:
                    self.filed_briefs = handed_briefs(task.checks.report)
                return ended
            if task.continuing is not None:
                options["continuing"] = task.continuing
                options["session"] = task.session
            else:
                restarted = record.turn
        if task.share_messages:
            options["share_messages"] = True
        if task.turn_id is not None:
            options["turn_id"] = task.turn_id
        seed = task.messages
        if record is None or restarted is not None:
            # A fresh turn (row K7): the unit's toolkit view moves to the head, and the landings it has
            # not been told reach its first message. A turn killed before anything of it ran starts
            # afresh: its own start line marked notices it never showed, so they are told now.
            seed = _with_notices(seed, await self.take_toolkit(notices=not job, restarted=restarted))
        messages, figures, documents = await self._react(
            seed_messages=seed,
            tools=task.source,
            outcome=outcome,
            action=task.action,
            cap=CAP_KEYS[definition.caps.react_loop](),
            images=task.images,
            free_tools=self.free_tools(),
            absolute_cap=roles._react_loop_absolute_cap(),
            require_terminal=True,
            terminal_tools=frozenset({TURN_END_TOOL}),
            task_receipt=task.task_receipt,
            history_base=task.base,
            validator=lambda: self.validate(task.checks),
            **options,
        )
        if outcome.filed_form is not None and not job:
            self.filed_briefs = handed_briefs(task.checks.report)
        return TurnEnd(filed=outcome.filed_form is not None, messages=messages, figures=figures,
                       documents=documents, outcome=outcome, restored=record is not None,
                       turn=record.turn if record is not None else None)

    async def _restored_source(self, source: Any, ledger: Any) -> None:
        """A turn source rebuilt for a turn from its record (answered or continued) takes back what
        its calls before the run stopped left on it; a role whose source keeps such state (the
        worker's figure catalog, the librarian's opened documents) restores it from ``ledger``
        (``agents.history.TurnLedger``)."""
        return None

    def _after_restored(self, end: TurnEnd) -> None:
        """After a turn from its record (``end.restored``) and the entry's own tail: what the tail
        read off this process's source is read off the whole turn's record instead (the worker's
        tool results)."""
        return None

    async def _from_record(self, task: TurnTask, record: TurnRecord, call: _Call,
                           outcome: TurnOutcome) -> TurnEnd | None:
        """A re-issued call's turn from its record (step 5 R2d). A turn that ended filed or unfiled
        (its end line, or its accepted ``turn_end`` on the ledger) is answered as it ended, its
        reports put back on ``task.source`` (a filed turn's locked) and kept for a text to resume;
        returns its :class:`TurnEnd`. A turn the run stopped in returns ``None`` with ``task`` made
        its continuation: its open calls answered as interrupted (``guard.server``), its batch
        closed, one text saying the run restarted, its conversation rebuilt from the ledger into
        ``task.messages``, the same turn id, its session and counters (:class:`Continuation`)."""
        from auto_research.agents.history import turn_ledger
        from auto_research.guard.report import TURN_END_TOOL, report_drafts, restore_reports

        actor = self.agent_key or self.role
        rows = self._ledger_rows()
        drafts = report_drafts(rows).get((actor, record.turn))
        end = record.end
        if end is None and not any(
                ((r.get("data") or {}).get("history") or {}).get("turn") == record.turn
                for r in rows if r.get("actor") == actor):
            # Killed between its start line and its history: nothing of the turn ran, so it starts
            # afresh under the key (its seed without the earlier turns' record, which a re-issued
            # call does not fork).
            return None
        filed = bool((end or {}).get("outcome") == "filed" or (drafts is not None and drafts.filed))
        ended = filed or (end or {}).get("outcome") == "unfiled"
        if not ended and not getattr(self.driver, "resumes", False):
            # Checked before anything is written: the turn stays as the run left it, for a runtime
            # that can continue it (row R2e); a run incident, never the unit's recorded end.
            from auto_research.units.runtime import TurnNotResumable

            raise TurnNotResumable(f"{self.agent_key or self.role}: its runtime cannot continue the "
                                   f"turn {record.turn} the run stopped in")
        call.turn = record.turn
        if ended:
            ledger = turn_ledger(rows, actor, record.turn)
            if drafts is not None:
                restore_reports(task.source, drafts)
            if filed:
                outcome.filed_form = (TURN_END_TOOL, {})
            self.last_filed_form = outcome.filed_form
            line = {"key": record.key, "turn": record.turn, "action": record.action}
            call.end = end or {**line, "outcome": "filed" if filed else "unfiled", "error_type": None}
            if end is None:
                await self._turn_line(TURN_END, f"{record.turn} ended ({call.end['outcome']})", call.end)
            if filed and self.channel is not None:
                self._keep_from_record(task.source, ledger, record, checks=task.checks)
            await self._restored_source(task.source, ledger)
            return TurnEnd(filed=filed, messages=ledger.turn.messages, outcome=outcome, restored=True,
                           turn=record.turn)
        ledger, task.session, task.continuing = await self._continuation(rows, record, task.source, drafts)
        task.messages[:] = ledger.turn.messages
        task.share_messages, task.turn_id, task.images, task.base = True, record.turn, (), None
        await self._restored_source(task.source, ledger)
        return None

    async def _continuation(self, rows: Sequence[Mapping[str, Any]], record: TurnRecord, source: Any,
                            drafts: Any) -> tuple[Any, dict[str, Any], Continuation]:
        """The door's replay of a turn the run stopped in, where it goes on (step 5 R2d; R1 §2 steps
        5-6): its calls in flight answered as interrupted (``guard.server.open_calls``,
        ``record_interrupted``) and its open batch closed on the ledger first, then one text saying
        the run restarted, so the conversation rebuilt from the ledger (``agents.history.turn_ledger``)
        is the one the model continues; its drafts restored on ``source`` (``guard.report``), their
        versions seeding the turn's state. Returns ``(the turn's ledger, its session, its
        Continuation)``."""
        from datetime import UTC, datetime

        from auto_research.agents.history import turn_ledger
        from auto_research.agents.loop_hooks import RoleHost
        from auto_research.guard.report import restore_reports
        from auto_research.guard.server import open_calls, record_interrupted
        from auto_research.guard.turn import TurnState

        actor = self.agent_key or self.role
        before = turn_ledger(rows, actor, record.turn)
        host = RoleHost(self, before.action or record.action, record.turn)
        answered = [await record_interrupted(host, c, rows)
                    for c in open_calls(rows).get((actor, record.turn), [])]
        if before.open_batch:
            await host.record("tools", level=7,
                              summary=f"{host.label}'s batch closed at the restart "
                                      f"({len(answered)} call(s) interrupted)",
                              data={"restarted": True, **host.part("results_end")})
        text = RESTARTED_TEXT.format(time=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"))
        if self.definition.execution:
            text += RESTARTED_BACKEND
        await host.record("restarted", level=3, summary=f"{actor} resumed its turn {record.turn}",
                          data={"message": text, **host.part("user")})
        ledger = turn_ledger(self._ledger_rows(), actor, record.turn)
        session = {"task_index": ledger.task_index, "task_receipt": record.start.get("task_receipt"),
                   "produced": self._pins(ledger), **({"compactions": ledger.compactions}
                                                      if ledger.compactions else {})}
        # Its drafts back on the source before its role reads the source's state back; the versions
        # they are seed the turn's own state (an unchanged report is not saved again).
        restored = TurnState()
        if drafts is not None:
            restore_reports(source, drafts, restored)
        return ledger, session, Continuation(steps=ledger.steps, versions=dict(restored.versions))

    def _pins(self, ledger: Any) -> list[tuple[str, str, bool]]:
        """The receipts a continued turn's calls produced before the run stopped, pinned for its
        compaction as the calls pinned them (``guard.receipts.call_record``)."""
        from auto_research.guard.receipts import grounds, paper_handle

        store = self._history_store()
        pins: list[tuple[str, str, bool]] = []
        for row in ledger.results:
            data = row.get("data") or {}
            name, part = str(data.get("tool") or ""), (data.get("history") or {})
            handles = [part.get("result_receipt")]
            for doc in part.get("documents") or ():
                handles.append(paper_handle(store, DocumentRef.model_validate(doc)))
            for handle in handles:
                if handle and all(p[1] != handle for p in pins):
                    pins.append((name, handle, grounds(store, handle)))
        return pins

    # -- the kept turn from the record (step 5 R2d: a restored unit answers a text out of turn) --

    def _kept_kwargs(self, checks: UnitTurn) -> dict[str, Any]:
        """The loop arguments a kept turn resumes with, as ``run_turn`` and ``_seat_react`` gave its
        fresh turn (the channel's free tools included)."""
        from auto_research.agents import roles
        from auto_research.agents.react import LIST_PEERS_TOOL, TURN_END_TOOL, WAIT_FOR_REPLY_TOOL
        from auto_research.units.definitions import CAP_KEYS

        return {"cap": CAP_KEYS[self.definition.caps.react_loop](),
                "free_tools": self.free_tools() | {WAIT_FOR_REPLY_TOOL, LIST_PEERS_TOOL},
                "absolute_cap": roles._react_loop_absolute_cap(),
                "terminal_tools": frozenset({TURN_END_TOOL}),
                "validator": lambda: self.validate(checks)}

    def _keep_from_record(self, source: Any, ledger: Any, record: TurnRecord, *, checks: UnitTurn,
                          turn_id: str | None = None, task_index: int | None = None) -> None:
        """Keep a filed turn read from the ledger for a text to resume (E12): its conversation as
        the ledger holds it (``ledger``, of ``turn_id``: the latest resume of it), the source its
        reports were restored on, the set its last call declared, its session and loop arguments."""
        declared = next((c.tools for c in reversed(ledger.turn.calls) if c.tools is not None), None)
        self._kept_turn = {
            "messages": ledger.turn.messages, "turn_id": turn_id or record.turn, "tools": source,
            "declared": declared,
            "session": {"task_index": ledger.task_index if task_index is None else task_index,
                        "task_receipt": record.start.get("task_receipt"), "produced": self._pins(ledger)},
            "kwargs": self._kept_kwargs(checks),
            "job": record.action == JOB_ACTION,
        }

    def _restore_kept(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """The kept turn as the unit's turn lines leave it (:meth:`restore`): its last fresh turn,
        kept when filed and dropped when a later fresh turn ended otherwise; a resume of it moves it
        to the resume's conversation, and a resume that failed drops it (``_seat_react``,
        ``loop_hooks.RoleEnd``). Kept as a stub: its source is built when a text resumes it
        (:meth:`_materialize_kept`), so a restored unit starts no process before it is reached."""
        kept: tuple[TurnRecord, str] | None = None
        for record in self.turns.values():
            outcome = (record.end or {}).get("outcome")
            if record.action == "resume":
                if kept is not None and record.end is not None:
                    kept = None if outcome in RAISED_OUTCOMES else (kept[0], record.turn)
                continue
            if record.action == "drive_authoring" or record.end is None:
                continue
            if record.action == JOB_ACTION and outcome != "filed":
                continue  # a failed answer to a job leaves the kept turn as it was (RC2)
            kept = (record, record.turn) if outcome == "filed" else None
        self._kept_turn = None if kept is None else {"pending": kept[0].turn, "turn_id": kept[1]}
        # The turn the run stopped in (:meth:`unfinished_turn`): the unit's last, never ended. A resume
        # of the kept turn counts once something of it ran (its history); its texts were shown then.
        last = next(reversed(self.turns.values()), None)
        self._unfinished = None
        if last is not None and last.end is None:
            resume = last.action == "resume"
            actor = self.agent_key or self.role
            if not resume or (kept is not None and any(
                    ((r.get("data") or {}).get("history") or {}).get("turn") == last.turn
                    for r in rows if r.get("actor") == actor)):
                # Who sent the texts that resume was shown (``inbox.shown`` of its turn): they wait
                # for it again as they did (``SeatRouter.restart``).
                shown = {str(i) for r in rows if r.get("event") == "inbox.shown" and r.get("actor") == actor
                         and (r.get("data") or {}).get("turn") == last.turn
                         for i in (r.get("data") or {}).get("msg_ids") or ()}
                senders = tuple(dict.fromkeys(
                    str((r.get("data") or {}).get("from") or "") for r in rows
                    if r.get("event") == "inbox.put" and str((r.get("data") or {}).get("msg_id")) in shown))
                self._unfinished = Unfinished(resume, last.turn, senders if resume else ())

    async def _materialize_kept(self, kept: dict[str, Any]) -> dict[str, Any]:
        """A kept turn restored from the ledger made resumable: the source of its role's turn
        (``_brief_turn``; its counters left as they were), its filed reports restored and locked on
        it (``guard.report.restore_reports``), its scope admitting what it admitted, then kept as a
        turn filed in this process is (:meth:`_keep_from_record`)."""
        from auto_research.agents.history import turn_ledger
        from auto_research.guard.report import report_drafts, restore_reports

        actor = self.agent_key or self.role
        rows = self._ledger_rows()
        origin = self.turns[kept["pending"]]
        # Building a turn's source moves no state a caller reads: the counters and the side outputs
        # stay as the restore left them (a brief turn's preparation resets the worker's results).
        held = {a: self.__dict__[a] for a in ("_round", "_reviews", "_pass", "last_tool_results",
                                               "last_receipts") if a in self.__dict__}
        try:
            if origin.action == JOB_ACTION:  # a filed answer to a job (RC2): its own workspace
                job = str((origin.key or "").removeprefix("job/"))
                source, checks, _ = await self._brief_turn({}, answer=self._answer_workspace(job))
                checks = dataclasses.replace(checks, report_class="answer")
            else:
                source, checks, _ = await self._brief_turn({})
        finally:
            self.__dict__.update(held)
        if (origin.action != JOB_ACTION and isinstance(getattr(source, "results", None), list)
                and isinstance(held.get("last_tool_results"), list)):
            # As live: the results a caller reads are the kept turn's source's own list.
            source.results = held["last_tool_results"]
        drafts = report_drafts(rows).get((actor, origin.turn))
        if drafts is not None:
            _align_record(source, drafts)
            restore_reports(source, drafts)
        scope = _scope_of(checks)
        if scope is not None and origin.result is not None:
            scope.admit(origin.result.get("admitted") or ())
        task_index = turn_ledger(rows, actor, origin.turn).task_index
        self._keep_from_record(source, turn_ledger(rows, actor, kept["turn_id"]), origin,
                               checks=checks, turn_id=kept["turn_id"], task_index=task_index)
        return self._kept_turn

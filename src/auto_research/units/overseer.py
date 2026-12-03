"""The overseer: an opt-in unit that reviews each spawn before it goes (user rulings 2026-11-30).

When a run is launched with it (``run_research(overseer=True)``), every ``spawn(definition, brief,
grant)`` is routed to it once the run's own rules let the spawn go (``units.spawn.Spawner``: the grant,
the caps): the call waits for its verdict, goes on an approval, and on a rejection returns its reasons
to the caller as the tool's answer, so the caller may revise and spawn again (no cap). An ``ask`` is
never reviewed (user ruling 2026-11-30: an ask is like a message, anywhere to anywhere, the honest path
to a citable value), nor is a ``regrant``. A ``rebrief`` is not reviewed either, but the overseer is told
(user ruling 7, row 6a N): :meth:`Overseer.notice` records ``overseer.notice``, which wakes nothing, and
its next review's task lists every re-brief since its last review (the team view shows each child's
current brief). It judges how the work is cut, never
what the agents do; it shares no context with the units it reviews (its model role is its own, ruling
C5: "the key is context isolation, not provider").

:class:`OverseerAgent` is a unit of its own definition (``config/units/overseer.yaml``): one seat per
run, started with the run (never spawnable: no grant may name it, ``units.definitions
.RUN_ONLY_DEFINITIONS``), off the quick channel (no unit messages or asks it), counted in no cap. Each
review is one keyed turn (:meth:`OverseerAgent.review`) whose task is the spawn and a live view of
the team (:func:`team_view`, from the run's instance table and ledger), minted as its input receipt;
the turn files an ``OverseerVerdict`` through ``turn_end`` (report class ``overseer_verdict``, judged by
:func:`overseer_written` and :func:`overseer_rules`). Its own conversation carries across reviews (the
seat's history seed: our compaction bounds it).

:class:`Overseer` is the gate the spawn registry holds: it renders the review's task, records
``overseer.request`` (the key and the task's receipt) and ``overseer.review`` (the verdict, its reasons
and the review turn's cost), and answers the caller. A review that ends without a verdict (its turn
fails, its model errs) is that spawn's honest failure, answered to the caller, never an approval; an
account-wide failure, a turn the runtime cannot continue, or :data:`FAILURE_LIMIT` reviews failed in a
row (the gate on every spawn failing hits every agent; main's ruling C3) is a run incident
(``RunControl.fail``).

Resume: a stopped keyed turn holds its seat busy until its key is re-issued, so :meth:`Overseer.resume`
re-issues every review whose request is on the ledger without its verdict (the overseer's own record
answers a turn that ended; one the run stopped in goes on). Its verdict is recorded (``resumed``), but
the spawn is not performed: the caller's interrupted call was answered from the ledger ("no child was
created"), and it spawns again if it still wants the child, under a new review. A spawn whose
verdict is recorded is never reviewed again.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from auto_research.agents.react import OVERSEER_FIELDS, ReadOnlyToolProvider, ReportWorkspace, definition_summary
from auto_research.agents.report_jobs import OVERSEER_CLASS
from auto_research.agents.roles import _one_turn_at_a_time
from auto_research.guard.jobs import UnitTurn
from auto_research.harness.tools import ToolOutcome
from auto_research.schemas import OverseerVerdict
from auto_research.units.unit import TurnTask, Unit, keyed_turn

#: The definition and its instance in a run (its report class: ``OVERSEER_CLASS``).
OVERSEER = "overseer"
#: Its ledger lines (team ``run``, actor ``overseer``): ``overseer.request {key, from, call,
#: definition, grant, task_receipt}`` before a review's turn; ``overseer.review {key, from, call,
#: definition, grant, verdict (approved | rejected | failed), reasons, cost_usd, compaction_cost_usd[, error][,
#: resumed]}`` after it.
REQUEST = "overseer.request"
REVIEW = "overseer.review"
#: A re-brief the overseer is told of (row 6a N, user ruling 7): ``{from, to, key, task_receipt}``; a
#: parent's stop of its subtree (row S1): ``{from, to, kind: "stop", stopped}`` (a line without ``kind``
#: is a re-brief's).
NOTICE = "overseer.notice"
#: The kinds of what the overseer is told of: a re-brief, a stop.
REBRIEF_KIND, STOP_KIND = "rebrief", "stop"
#: A review turn's action (its lines ``overseer.hand_out.*``, apart from the gate's ``overseer.review``).
ACTION = "hand_out"
#: What a review's task ends with.
YOUR_TURN = ("Review this spawn against the team as it stands. Write your verdict with write_report "
             "(approved, reasons), then call turn_end.")
#: Reviews failed in a row that end the run as a run incident (main's ruling C3, 2026-11-30).
FAILURE_LIMIT = 3
#: The fields a launch may edit on the overseer's seat (main's ruling C4): the model it runs on and its
#: caps; its tools, reach, execution and grant are fixed by what it is.
SEAT_EDITS = frozenset({"model", "caps"})


def seat_edit_problem(edits: Mapping[str, Mapping[str, Any]] | None) -> str | None:
    """Why the launch's ``edits`` to the overseer's seat are refused, or ``None``."""
    fields = sorted(set((edits or {}).get(OVERSEER) or ()) - SEAT_EDITS)
    if not fields:
        return None
    return (f"seat {OVERSEER}: {', '.join(fields)}: the overseer's seat takes edits to "
            f"{' and '.join(sorted(SEAT_EDITS))} only")
#: The longest brief or task text the team view shows of one unit (characters); the rest is cut.
VIEW_TEXT_CHARS = 4000


# ── the verdict as a report: its draft and its jobs ──────────────────────────────────────────────


class OverseerDraft(OverseerVerdict):
    """The verdict as the overseer drafts it in its loop: ``approved`` and ``reasons`` may be unset
    mid-turn (a partial write is legal, CLAUDE.md §7); ``turn_end`` accepts only what the class's jobs
    pass, and the filed draft is returned as an ``OverseerVerdict``."""

    approved: bool | None = None  # type: ignore[assignment]
    reasons: str = ""


def overseer_written(turn: Any, verdict: Any | None) -> list[str]:
    """Job ``parse`` of the overseer's verdict at ``turn_end``: a verdict is written, and its text
    holds no ⟦ or ⟧ (the delimiters only the runtime draws)."""
    if verdict is None:
        return ["Write your verdict with write_report first: approved and reasons, as the tool's "
                "description lays them out."]
    from auto_research.agents.react import reserved_written

    return reserved_written(verdict)


def overseer_rules(turn: Any, verdict: Any) -> list[str]:
    """Job ``route`` of the overseer's verdict: it approves or rejects, and states its reasons."""
    problems = []
    if verdict.approved is None:
        problems.append("# approved is empty: write true to let the spawn go, or false to return it.")
    if not str(verdict.reasons or "").strip():
        problems.append("# reasons is empty: with false, write what to change in the brief or the grant; "
                        "with true, what makes the cut sound.")
    return problems


# ── the unit ────────────────────────────────────────────────────────────────────────────────


class _ReviewSource(ReadOnlyToolProvider):
    """A review turn's tools: none of its own; the report tools (``write_report``, ``edit_report``,
    ``turn_end``) are composed in over its report workspace (``guard.report``). Its view arrives in the
    task."""

    def tool_definitions(self) -> list[dict]:
        return []

    async def execute(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        return ToolOutcome(text="no such tool found", is_error=True)


class OverseerAgent(Unit):
    """The overseer's seat (module docstring): one keyed turn per review, filing an ``OverseerVerdict``."""

    role = "overseer"
    definition_name = OVERSEER
    report_models = (OverseerVerdict,)

    @keyed_turn
    @_one_turn_at_a_time
    async def review(self, task: str) -> OverseerVerdict:
        """One review: ``task`` (the spawn and the team as it stands, :func:`review_task`) minted as
        the turn's input receipt; the turn writes the verdict and files it with ``turn_end``. Returns the
        filed verdict; raises when the turn ends without an accepted ``turn_end``."""
        from auto_research.sandbox.workspace import report_record_path

        if self.receipts is None or self.report_dir is None:
            raise RuntimeError("the overseer needs the run's receipt store and a report folder; the runtime "
                               "wires both (units.wiring.wire_unit)")
        from auto_research.models import ModelMessage

        task_receipt = self.mint_brief(task)
        history, base = await self._history_seed()
        # The task as plain text (its view is a text for a reader, not data), then the instruction.
        messages = [*(history or [ModelMessage(role="system", content=self.prompt)]),
                    ModelMessage(role="user", content=f"{task}\n\n{YOUR_TURN}")]
        self._reviews = getattr(self, "_reviews", 0) + 1
        workspace = ReportWorkspace(
            report_path=report_record_path(Path(self.report_dir), f"review{self._reviews}.jsonl"),
            report_model=OverseerDraft, catalog={}, own_source=self.source, prose_fields=OVERSEER_FIELDS,
            status_values=(), report_class=OVERSEER_CLASS, edit_description="",
        )
        source = _ReviewSource(roots=[], include_text_search=False, include_open_paper=False,
                               report_workspace=workspace, receipts=self.receipts, receipt_source=self.source)
        end = await self.run_turn(TurnTask(
            action=ACTION, messages=messages, base=base, source=source,
            checks=UnitTurn(report=workspace), task_receipt=task_receipt,
        ))
        if not end.filed or workspace.written_report is None:
            raise RuntimeError("the overseer's review ended without an accepted turn_end")
        return OverseerVerdict.model_validate(workspace.written_report.model_dump(mode="json"))

    def _turn_state(self) -> dict[str, Any]:
        return {"reviews": getattr(self, "_reviews", 0)}

    def _restore_turn(self, state: Mapping[str, Any], result: Mapping[str, Any],
                      rows: Sequence[Mapping[str, Any]] = ()) -> None:
        self._reviews = int(state.get("reviews") or 0)


# ── the team view ──────────────────────────────────────────────────────────────────────────────


_CHILD_STATES = {"starting": "starting", "working": "working", "filed": "filed its report",
                 "failed": "failed (ended without a report)", "stopped": "stopped",
                 "unbriefed": "starting"}


def _grant_line(grant: Any) -> str:
    if grant is None or (not grant.spawn and not grant.author_tools):
        return "none (it spawns and authors nothing)"
    parts = [f"spawn [{', '.join(grant.spawn)}]", f"author_tools [{', '.join(grant.author_tools)}]"]
    parts += [f"{cap} {getattr(grant, cap)}" for cap in ("max_agents", "max_depth") if getattr(grant, cap) is not None]
    return ", ".join(parts)


def _shown(text: str, *, cut: bool = True) -> str:
    """A brief or task as a review shows it: ⟦ ⟧ printed as brackets (only the runtime draws a box);
    in the team view (``cut``), cut at :data:`VIEW_TEXT_CHARS`."""
    from auto_research.provenance.bindings import escape_reserved

    text = escape_reserved(str(text or "").strip())
    if cut and len(text) > VIEW_TEXT_CHARS:
        text = text[:VIEW_TEXT_CHARS] + f" … (cut at {VIEW_TEXT_CHARS} characters)"
    return text


def _receipt_text(run_id: str | None, handle: str | None) -> str | None:
    """The bytes of input receipt ``handle`` as text (a brief, a job, a unit's task), or ``None``."""
    if not run_id or not handle:
        return None
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir

    try:
        read = ReceiptStore.for_run(run_dir(run_id)).read(handle)
    except Exception:  # noqa: BLE001 — a receipt the view cannot read is named, never fatal
        return None
    if read is None or read.data is None:
        return None
    return read.data.decode("utf-8", errors="replace")


def _unit_state(unit: Any) -> str:
    """A starting unit's state from its turns: working while a turn runs, else its last turn's end."""
    turns = list(getattr(unit, "turns", {}).values()) if unit is not None else []
    if not turns:
        return "not started"
    last = turns[-1]
    if last.end is None:
        return "working"
    return {"filed": "filed its report", "unfiled": "ended without a report"}.get(
        str(last.end.get("outcome")), str(last.end.get("outcome") or "ended"))


def spawnable(spawner: Any) -> list[str]:
    """The definitions some unit of the run may spawn now: every grant's ``spawn`` over the run's
    instance table (each unit's live definition, a regrant included), sorted."""
    names: set[str] = set()
    for name, instance in spawner.run.instances.items():
        definition = getattr(spawner.units.get(name), "definition", None) or instance.definition
        grant = getattr(definition, "grant", None)
        names.update(grant.spawn if grant is not None else ())
    return sorted(names)


def team_view(spawner: Any, rows: Sequence[Mapping[str, Any]]) -> str:
    """The team as it stands, for a review (user rulings 2026-11-30): the definitions a unit of the run
    may spawn (:func:`spawnable`), each with its template's ``summary``; every unit of the run's instance
    table (``spawner.run.instances``: instance, definition, parent, depth) with its grant, state
    (a child's from the registry, a starting unit's from its turns) and the brief or task it works on
    (a child's ``spawn.task`` brief, a starting unit's latest turn's task receipt, read from the run's
    ledger ``rows``), then the open jobs with their briefs."""
    run_id = getattr(spawner.context, "run_id", None)
    briefs: dict[str, str] = {}
    tasks: dict[str, str] = {}
    for row in rows:
        event, data = row.get("event"), row.get("data") or {}
        if event == "spawn.task" and data.get("task_receipt"):
            briefs[str(data.get("instance"))] = str(data["task_receipt"])
        elif event == "unit.turn.start" and data.get("task_receipt") and row.get("actor"):
            tasks[str(row["actor"])] = str(data["task_receipt"])
    lines = ["Definitions a unit of this run may spawn:"]
    lines += [f"- {name}: {definition_summary(name)}" for name in spawnable(spawner)]
    lines.append("Units:")
    for name, instance in spawner.run.instances.items():
        if getattr(instance, "kind", "unit") != "unit" or instance.definition is None:
            continue
        unit = spawner.units.get(name)
        child = spawner.children.get(name)
        definition = getattr(unit, "definition", None) or instance.definition
        where = (f"child of {instance.parent}, depth {instance.depth}" if instance.parent
                 else f"starting unit, depth {instance.depth}")
        state = _CHILD_STATES.get(child.status, child.status) if child is not None else _unit_state(unit)
        if child is not None and child.stopped_by:
            state = f"stopped by {child.stopped_by}"
        lines.append(f"- {name} — {definition.name}; {where}; {state}")
        lines.append(f"  grant: {_grant_line(definition.grant)}")
        handle, label = (briefs.get(name), "brief") if child is not None else (tasks.get(name), "task")
        text = _receipt_text(run_id, handle)
        if text is not None:
            lines.append(f"  {label}:\n" + "\n".join(f"    {line}" for line in _shown(text).splitlines()))
    jobs = [job for job in spawner.jobs.values() if job.status == "open"]
    lines.append("Open jobs:" if jobs else "Open jobs: none.")
    for job in jobs:
        lines.append(f"- job {job.id}: {job.requester} asked {job.receiver}")
        text = _receipt_text(run_id, job.task_receipt)
        if text is not None:
            lines.append("  brief:\n" + "\n".join(f"    {line}" for line in _shown(text).splitlines()))
    return "\n".join(lines)


def review_task(*, caller: str, definition: str, brief: str, grant: Any, view: str, name: str | None = None,
                notices: Sequence[str] = (), model: str | None = None) -> str:
    """A review's task: the spawn (its caller, the definition to start, the new unit's name, the model
    it would run on (row 6a M), the grant it would hold, the brief), then the re-briefs since the last
    review (``notices``, row 6a N), then the team as it stands (:func:`team_view`)."""
    head = [f"Spawn by: {caller}", f"Definition to start: {definition}",
            *([f"Name of the new unit: {name}"] if name else []),
            *([f"Model the new unit would run on: {model}"] if model else []),
            f"Grant the new unit would hold: {_grant_line(grant)}"]
    # The spawn's own brief whole: the overseer judges what goes out (review E3 A3).
    head.append("Brief:\n" + "\n".join(f"    {line}" for line in _shown(brief, cut=False).splitlines()))
    told = ("\n\nRe-briefs and stops since your last review (each child's current brief and state are under "
            "Units):\n" + "\n".join(notices)) if notices else ""
    return "\n".join(head) + told + "\n\nThe team as it stands:\n" + view


def rebrief_notices(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """The re-briefs and stops the overseer was told of since its last review (``overseer.notice`` lines
    after the last ``overseer.request``), one line each."""
    notices: list[str] = []
    for row in rows:
        data = row.get("data") or {}
        if row.get("event") == REQUEST:
            notices = []
        elif row.get("event") == NOTICE and data.get("kind") == STOP_KIND:
            under = [str(name) for name in data.get("stopped") or () if name != data.get("to")]
            notices.append(f"- {data.get('from')} stopped {data.get('to')}"
                           + (f" and the units under it ({', '.join(under)})" if under else "") + ".")
        elif row.get("event") == NOTICE:
            notices.append(f"- {data.get('from')} handed {data.get('to')} its brief {data.get('key')}.")
    return notices


# ── the gate ───────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Review:
    """A review's outcome for its caller: ``approved``, and when not, the caller's answer (:meth:`answer`)."""

    approved: bool
    reasons: str = ""
    failure: BaseException | None = None

    def answer(self) -> ToolOutcome:
        """The ``spawn`` call's answer when the spawn does not go."""
        if self.failure is not None:
            from auto_research.harness.loop import safe_str

            return ToolOutcome(text=(
                "spawn was not run: the overseer's review of it ended without a verdict "
                f"({type(self.failure).__name__}: {safe_str(self.failure)[:300]}). Call spawn again to "
                "submit it for review again."), is_error=True)
        return ToolOutcome(text=(
            "spawn was not approved by the overseer, which reviews how work is cut before it is handed "
            f"out. Its reasons:\n{self.reasons.strip()}\nRevise the brief or the grant and call spawn again."),
            is_error=True)


class Overseer:
    """The run's gate on spawns (module docstring): ``unit`` the overseer's seat, ``spawner`` the
    run's spawn registry (its instance table, children and jobs make the view). Built by the run's
    wiring, in the run's context (its cost meter), which every review turn runs in."""

    def __init__(self, unit: OverseerAgent, spawner: Any) -> None:
        self.unit = unit
        self.spawner = spawner
        self._context = contextvars.copy_context()
        self._keys: set[str] = set()
        self._pending: dict[str, Mapping[str, Any]] = {}
        self._resumed: list[asyncio.Task] = []
        #: Held for the whole of one review (view, request line, turn, review line).
        self._lock = asyncio.Lock()
        #: Reviews failed in a row (a verdict resets it); :data:`FAILURE_LIMIT` of them is a run incident.
        self._failures = 0

    # -- a review -----------------------------------------------------------------------------

    def _key(self, caller: str, call: str) -> str:
        base = f"overseer/{caller}/{call}"
        key, n = base, 1
        while key in self._keys or self.unit.turn_of_key(key) is not None:
            n += 1
            key = f"{base}-{n}"
        self._keys.add(key)
        return key

    async def review(self, caller: str, call: str, *, definition: str, brief: str, grant: Any,
                     name: str | None = None, model: str | None = None) -> Review:
        """Review ``caller``'s spawn by its call ``call`` of ``definition`` on ``brief``, the new unit
        holding ``grant``: its verdict, or the review's
        failure (never an approval). A run incident stops the run (``RunControl.fail``) and is answered
        as the review's failure. Waits for the reviews a resume re-issued first.

        One review at a time, the whole of it (review E3 A1, A4): the team view is built, the request
        recorded and the turn run under :attr:`_lock`, so a review queued behind another sees what the
        earlier spawn created and its cost window holds its own calls alone."""
        for task in list(self._resumed):
            await asyncio.wait({task})
        async with self._lock:
            key = self._key(caller, call)
            rows = self._rows()
            task = review_task(caller=caller, definition=definition, brief=brief, grant=grant,
                               view=team_view(self.spawner, rows), name=name, notices=rebrief_notices(rows),
                               model=model)
            receipt = self.unit.mint_brief(task)
            line = {"key": key, "from": caller, "call": call, "definition": definition,
                    "grant": grant.model_dump(mode="json")}
            await self._record(REQUEST, f"{caller}'s spawn of {definition} sent to the overseer",
                               {**line, "task_receipt": receipt})
            return await self._run(key, task, line)

    async def _run(self, key: str, task: str, line: Mapping[str, Any], *, resumed: bool = False) -> Review:
        """The review's turn in a task of its own, in the run's context (cancelled with its caller, but
        for a caller its parent's stop ended: then the review runs on and its verdict is recorded,
        the hand-out not performed; row S1), then its ``overseer.review`` line (:meth:`_settle`)."""
        turn = asyncio.get_running_loop().create_task(self.unit.review(task, key=key),
                                                      context=self._context.copy())
        control = getattr(self.spawner.context, "run_control", None)
        if control is not None:
            control.register_background(turn)
        settled = asyncio.ensure_future(self._settle(key, turn, line, resumed=resumed))
        try:
            return await asyncio.shield(settled)
        except asyncio.CancelledError:
            stopped = getattr(self.spawner, "stopped_by", lambda _name: None)(line.get("from"))
            if stopped is None:
                turn.cancel()
                raise
            # Its caller was stopped by its parent (row S1): the review runs on and its verdict is recorded;
            # the hand-out is not performed (its caller's turn is over).
            if control is not None:
                control.register_background(settled)
            self._resumed.append(settled)  # the next review waits for it: one review at a time
            raise

    async def _settle(self, key: str, turn: asyncio.Task, line: Mapping[str, Any], *, resumed: bool) -> Review:
        """A review's turn awaited, then its ``overseer.review`` line (:meth:`_run`)."""
        from auto_research.harness.loop import UnitTurnFailed, safe_str
        from auto_research.units.runtime import TurnNotResumable

        control = getattr(self.spawner.context, "run_control", None)
        try:
            verdict = await turn
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — the hand-out's honest failure, answered to its caller
            await self._record(REVIEW, f"the overseer's review of {line['from']}'s spawn failed",
                               {**line, "verdict": "failed", "reasons": "", **self._cost(key),
                                "error": f"{type(exc).__name__}: {safe_str(exc)[:500]}",
                                **({"resumed": True} if resumed else {})})
            self._failures += 1
            incident: BaseException | None = None
            if isinstance(exc, TurnNotResumable) or (isinstance(exc, UnitTurnFailed) and exc.account_wide):
                incident = exc  # a run incident (user ruling 2026-11-23)
            elif self._failures >= FAILURE_LIMIT:
                # The overseer gates every hand-out, so failing again and again hits every agent: a run
                # incident by the two-scopes ruling (main's ruling C3), resumable from the shell.
                from auto_research.harness.loop import RunIncident

                incident = RunIncident(f"the overseer failed {self._failures} reviews in a row, the last "
                                       f"({type(exc).__name__}: {safe_str(exc)[:300]}); no hand-out can go")
                incident.__cause__ = exc
            if incident is not None and control is not None:
                control.fail(incident)
            return Review(approved=False, failure=exc)
        self._failures = 0
        word = "approved" if verdict.approved else "rejected"
        await self._record(REVIEW, f"the overseer {word} {line['from']}'s spawn of {line['definition']}",
                           {**line, "verdict": word, "reasons": verdict.reasons, **self._cost(key),
                            **({"resumed": True} if resumed else {})})
        return Review(approved=bool(verdict.approved), reasons=verdict.reasons)

    async def notice(self, caller: str, child: str, *, key: str | None = None, task_receipt: str | None = None,
                     kind: str = REBRIEF_KIND, stopped: Sequence[str] = ()) -> None:
        """Tell the overseer of ``caller``'s re-brief of ``child`` (row 6a N, user ruling 7), or, ``kind``
        :data:`STOP_KIND`, of its stop of ``child`` and the units under it (``stopped``, leaf to root; row
        S1: a stop is never reviewed, the overseer is told): recorded (``overseer.notice``), read at its
        next review (:func:`rebrief_notices`); nothing runs and no verdict is asked."""
        if kind == STOP_KIND:
            await self._record(NOTICE, f"{caller} stopped {child} and its subtree ({', '.join(stopped)})",
                               {"from": caller, "to": child, "kind": STOP_KIND, "stopped": list(stopped)})
            return
        await self._record(NOTICE, f"{caller} handed {child} its brief {key}",
                           {"from": caller, "to": child, "key": key, "task_receipt": task_receipt})

    # -- a resumed run --------------------------------------------------------------------------

    def restore(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Read the overseer's turns and its reviews back from the run's ledger rows: every request
        key is taken, and a request without its review is pending (:meth:`resume`)."""
        self.unit.restore(rows)
        reviewed = set()
        for row in rows:
            data = row.get("data") or {}
            if row.get("event") == REQUEST:
                self._keys.add(str(data.get("key")))
                self._pending[str(data.get("key"))] = data
            elif row.get("event") == REVIEW:
                reviewed.add(str(data.get("key")))
        for key in reviewed:
            self._pending.pop(key, None)

    def resume(self) -> None:
        """Re-issue every pending review by its key (module docstring), each in a task of its own: its
        task read back from its receipt, so the arguments match the record; its verdict recorded
        (``resumed``); the hand-out not performed."""
        control = getattr(self.spawner.context, "run_control", None)
        for key, data in list(self._pending.items()):
            line = {k: data[k] for k in ("key", "from", "call", "definition", "grant") if k in data}
            task = asyncio.get_running_loop().create_task(self._reissue(key, data, line),
                                                          context=self._context.copy())
            self._resumed.append(task)
            if control is not None:
                control.register_background(task)
        self._pending.clear()

    async def _reissue(self, key: str, data: Mapping[str, Any], line: Mapping[str, Any]) -> None:
        async with self._lock:
            if self.unit.turn_of_key(key) is None:
                # The run stopped before the review's turn began: nothing holds the seat, and nothing
                # would be handed out, so no turn is paid for (review E3 C1).
                await self._record(REVIEW, f"the overseer's review {key} never began",
                                   {**line, "verdict": "failed", "reasons": "", **self._cost(key), "resumed": True,
                                    "error": "the run stopped before its review began; nothing was handed out"})
                return
            task = _receipt_text(getattr(self.spawner.context, "run_id", None), data.get("task_receipt"))
            if task is None:
                await self._record(REVIEW, f"the overseer's review {key} cannot be re-issued",
                                   {**line, "verdict": "failed", "reasons": "", **self._cost(key), "resumed": True,
                                    "error": f"its task ({data.get('task_receipt')}) cannot be read back"})
                return
            await self._run(key, task, line, resumed=True)

    # -- records ----------------------------------------------------------------------------------

    def _rows(self) -> list[dict[str, Any]]:
        """The run's ledger rows; none for a unit wired without a ledger file (the table alone)."""
        from auto_research.agents.history import HistoryError

        try:
            return self.unit._ledger_rows()
        except HistoryError:
            return []

    def _cost(self, key: str) -> dict[str, float]:
        """The review's cost, as its ``overseer.review`` line records it: ``cost_usd``, every
        ``cost.call`` line of the overseer's model role from the review's request line to the next
        request (reviews run one at a time under the lock, so every such line is this review's), and
        ``compaction_cost_usd``, those of them before the review's turn started (the fork that compacts
        its earlier reviews into the turn's seed, main's ruling C6)."""
        total, before, seen, started = 0.0, 0.0, False, False
        for row in self._rows():
            data = row.get("data") or {}
            event = row.get("event")
            if event == REQUEST:
                if seen:
                    break
                seen = data.get("key") == key
            elif seen and event == "unit.turn.start" and row.get("actor") == OVERSEER:
                started = True
            elif seen and event == "cost.call" and data.get("instance") == OVERSEER:  # its own calls alone
                cost = float(data.get("total_cost_usd") or 0.0)
                total += cost
                before += 0.0 if started else cost
        return {"cost_usd": round(total, 6), "compaction_cost_usd": round(before, 6)}

    async def _record(self, event: str, summary: str, data: Mapping[str, Any]) -> None:
        monitor = getattr(self.spawner.context, "monitor", None)
        if monitor is not None:
            await monitor.record("run", event, level=3, actor=OVERSEER, summary=summary,
                                 data=json.loads(json.dumps(dict(data), default=str)))


__all__ = ["NOTICE", "REBRIEF_KIND", "STOP_KIND", "OVERSEER", "OVERSEER_CLASS", "Overseer", "OverseerAgent", "OverseerDraft", "REQUEST",
           "REVIEW", "Review", "overseer_rules", "overseer_written", "rebrief_notices", "review_task", "team_view"]

"""The run's spawn registry at runtime: child units, kind A (Phase 3 step 5, row S1; CLAUDE.md §9.7).

:class:`Spawner` holds the run's rules (``units.run.Run``: grants, caps, the run's scope, the flat
instance table) and what the run gives every unit it wires (``units.wiring.RunContext``), and keeps
its own table of the children it started. A unit whose grant lists a definition to spawn, or that has
children (starting seats under it included), gets its :class:`SpawnRight`, with which the quick
channel declares ``regrant`` and ``rebrief``, and ``spawn`` only when its grant lists a definition
(``guard.channel``; main's ruling, row 6a X: re-briefing a child is not spawning). A spawn by ``parent`` of a definition, named ``name``, on a brief, by its call
``call``:

1. the rules: the spawn door open (:meth:`Spawner.close` shuts it), the grant, the name (made an
   identifier, :func:`spawn_name`, and new in the run: :meth:`Spawner.name_holder`), the brief judged
   by the ``brief`` class's jobs, the reach within the run's scope, the caps (``Run.spawn``; a refusal
   is answered to the parent and recorded, ``spawn.refused``); the name is the child's instance and its
   receipt source (row 6a N);
2. the child's own run task, which owns its life: its seat file (``units.seats.add_seat``: its
   definition's template holding the grant its parent set at the spawn, within its own: the spawn's
   ``grant`` argument, omitted holding nothing, CLAUDE.md §9.7 Grants), hashed on the run's seat record and the
   ledger (``unit.seat``); its role class (``agents.roles.UNIT_CLASSES``, the one lookup), parent
   pointer and receipt source; its wiring (``units.wiring.wire_unit`` over processes of its own,
   started in this task so they close in it); ``unit.spawn`` with parent and call; its first brief
   handed (:meth:`Spawner.brief`); then it runs each brief it is handed, one turn each, until the run's
   end, when it closes its REPL, driver, shell, opener and ``/tmp``;
3. the spawn returns the child's name once it is wired, or why it did not start (``spawn.failed``).

**Starting seats under a parent** (step 6a row S, user ruling 1, 2026-11-30): every seat of the run's
topology but the root is its parent's child from the launch (:meth:`Spawner.seat`), the human's spawn:
wired by the run's ``wire_seats``, idle until its parent's first ``rebrief``, which is its ``brief/1``;
the brief the human wrote for it before the launch (``SeatSpec.brief``) opens that first brief (main's
ruling Q1). From there it is any child: its reports reach its parent, ``max_briefs`` counts its briefs,
it comes down leaf to root.

**One transport for every brief** (:meth:`Spawner.brief`): the spawn's and each ``rebrief``'s. A brief
is minted as the child's input receipt and recorded (``spawn.task``: key ``brief/<n>``, its receipt and
version), and the child's life task runs it as the keyed turn ``brief/<n>`` (``Unit.run_brief``), which
opens with the child's history seed (its earlier turns from the ledger). A ``rebrief`` by the parent
(:meth:`Spawner.rebrief`) is refused while the child's current brief has no report yet (user ruling 10:
briefs and reports pair), past ``max_briefs`` (``Run.max_briefs``, the spawn's brief counted), and for a
child that is not the caller's or has stopped; the run's overseer is told of it, never asked.

**Restart intensity** (row 6a A, user ruling 4, 2026-11-30): when at least ``Run.restart_failures`` of a
parent's last ``Run.restart_window`` child turns (its children's brief turns, in ledger order) ended
without a filed report, its next ``spawn`` or ``rebrief`` is refused (rule :data:`RESTART`) with what to
do instead, and its own parent is told once per newest failure: a seat by an alert that wakes it (inbox
kind :data:`ALERT`), the human by the run's notify. A failure is a brief turn that ran and filed nothing;
a run incident (no ``spawn.report``) and a brief no turn ran (``turn`` ``not_run``) are not counted. The
count is replayed from the ledger on a resume (``units.run.child_turns``).

When a brief's turn ends, its filed report and the receipts it cites, or its recorded failure (a
crash, an unfiled end, an exhausted budget), reach the parent's inbox (kind ``report``, id
``report/<child>/<key>``, ``spawn.report``), stamped with what it answers (``answers``: the brief's
receipt and version), and wake it; shown the report, the parent may cite what it cites
(``Unit.citable``). An account-wide model failure (``UnitTurnFailed.account_wide``) is the run's
incident, never the child's outcome (user ruling 2026-11-23): it ends the run (``RunControl.fail``). A
child lives for the run: its parent's turn ending stops nothing; ``message`` to a child that filed
resumes its kept turn.

The run comes down leaf to root (user ruling 2026-11-23): :meth:`Spawner.close` shuts the spawn door,
then cancels and awaits each child in the run's order (``Run.teardown_order``: deepest first), so every
instance's descendants end, processes included, before it; it runs before the run task is cancelled at
a stop (``RunControl.add_stop_step``) and first in every teardown of the run.

**Jobs** (row RC2; CLAUDE.md §9.7): every unit the registry starts or wires gets its :class:`AskRight`,
with which the quick channel declares ``ask``. An ask by ``requester`` of unit ``to`` on a brief, by its
call ``call`` (:meth:`Spawner.ask`): the rules (the door open; ``to`` a unit the asker's directory
lists, never itself, the human or the coder; no cycle of waits: an ask whose edge would close a cycle
of open jobs and working children is refused, ``job.refused``); the brief parsed as a job's document and
judged by the ``job`` class's jobs (its write and ``turn_end`` stages at once: the ask is its
consumption milestone); the job ``<requester>/<call>`` recorded (``job.task``, its brief minted as the
receiver's input receipt); its own task runs ``Unit.run_job`` keyed ``job/<id>`` (after the receiver's
current turn); the filed answer and the receipts it cites, or its recorded failure, reach the asker's
inbox (kind ``answer``, id ``answer/<id>``, ``job.answer``, the commit point; stamped with the job's
receipt and version, ``answers``) and wake it; shown the answer, the asker may cite what it cites. An answer turn that spends its caps is that job's failure
(user ruling Q1, 2026-11-24: :data:`OUT_OF_TURNS`), the run goes on; an account-wide failure is the
run's incident. A resumed run re-issues every open job by its key (:meth:`resume_children`).

**The overseer** (every run's, user rulings 2026-11-30, 2026-12-05; ``units.overseer``): with
:attr:`Spawner.overseer` set (unset only in a resumed run launched without it), a spawn the rules above let go (its caps checked first, ``Run.check_spawn``)
waits for its verdict; a rejection, or a review without a verdict, is the call's answer, and nothing is
recorded as started. An ``ask`` and a ``regrant`` are never reviewed (user ruling 2026-11-30).

Imports: nothing of ``auto_research.graph``; the heavier modules where
they are used.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import hashlib
import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from auto_research.harness.tools import ToolOutcome
from auto_research.schemas.topology import NAME_MAX, NAME_RULE, RESERVED_NAMES, instance_name
from auto_research.units.run import (STOP_KEY, TURN_FAILED, TURN_FILED, TURN_NOT_RUN, UNIT_STOP, ChildTurn, Run,
                                     SpawnRefused, child_turns)
from auto_research.units.runtime import runtime_name

#: The keys of a child's briefs (row 6a N): ``brief/<n>``, the spawn's ``brief/1`` (``spawn.task``'s
#: ``key``; the report's inbox id ``report/<child>/<key>``).
BRIEF_KEY = "brief"
#: A child's re-brief by its parent (row 6a N): ``rebrief.refused``, actor the parent.
REBRIEF_REFUSED = "rebrief.refused"
#: The rule refusing a parent's spawn or re-brief once enough of its children's turns failed (row 6a A).
RESTART = "restart_intensity"
#: The inbox kind of the alert its own parent reads: a notice that wakes (``run_control.WAKING_KINDS``).
ALERT = "alert"


def restart_refusal_text(failed: Any, window: int, above: str) -> str:
    """What a parent reads when its restart intensity refuses its spawn or re-brief (row 6a A): ``failed``
    its failed child turns among its last ``window``, ``above`` its own parent (an instance, or ``human``)."""
    who = "the human" if above == "human" else f"your parent {above}"
    return (f"{len(failed)} of your last {window} child turns ended without a report "
            f"({', '.join(t.label() for t in failed)}). Work with what you have: file your report, saying what "
            f"your children could not do, or ask {who} how to go on with message(to=\"{above}\").")


def alerted_notices(rows: Any) -> set[str]:
    """The restart alerts a run already raised, by notice id, read from its refusal lines: delivered (``True``,
    ``earlier``) or recorded for the UI on a channel that posts nothing (``recorded``; row T4), so a resume
    raises none of them again."""
    return {str(data.get("notice")) for row in rows
            if row.get("event") in ("spawn.refused", REBRIEF_REFUSED, REGRANT_REFUSED)
            and isinstance(data := row.get("data") or {}, Mapping) and data.get("rule") == RESTART
            and (data.get("delivered") in (True, "earlier") or data.get("recorded"))
            and data.get("notice")}


def restart_alert_text(parent: str, tool: str, failed: Any, window: int, *, human: bool) -> str:
    """What ``parent``'s own parent reads when ``parent``'s ``tool`` call was refused by its restart
    intensity (row 6a A): a seat by an alert in its inbox, the human by the run's notify."""
    head = (f"{parent}'s {tool} was refused because {len(failed)} of its last {window} child "
            f"turns ended without a report ({', '.join(t.label() for t in failed)}). {parent} was told to file "
            "what it has or ask you")
    if human:
        return (f"{head}; /steer {parent} <text> gives it direction, and your reply to its report starts its count "
                "afresh.")
    return (f"{head}. message(to=\"{parent}\") gives it direction; its report reaches you when it files, and a new "
            "brief from you then (rebrief) starts its count afresh.")


# A child's name follows the rule every instance's does (``schemas.topology``: :data:`NAME_MAX`, the names
# the run reserves, :data:`RESERVED_NAMES`), so a starting seat and a spawned child are named alike.


def brief_key(n: int) -> str:
    """The key of a child's ``n``-th brief (its spawn's is 1)."""
    return f"{BRIEF_KEY}/{n}"


def spawn_name(raw: Any) -> str:
    """The name a parent gave its child, made an identifier (row 6a N; ``schemas.topology.instance_name``):
    stripped and lowercased, each run of characters outside ``a-z`` and ``0-9`` one ``_``, ``_`` trimmed
    from both ends; the result starts with a letter and holds at most :data:`NAME_MAX` characters, else
    :class:`SpawnRefused` (rule ``name``) states the rule."""
    name = instance_name(raw)
    if name is None:
        raise SpawnRefused("name", f"give the child a name of {NAME_RULE} ('Disk heating' gives 'disk_heating')")
    return name

#: The asker's inbox text when the asked unit's answer turn spent its caps and grace (user ruling Q1,
#: 2026-11-24), word for word, ``{unit}`` its instance name; an asker holding no ``spawn`` reads it without
#: the spawn option (:data:`OUT_OF_TURNS_NO_SPAWN`, main's ruling F1, 2026-11-30; :func:`out_of_turns`).
OUT_OF_TURNS = ("{unit} cannot answer this question within current round, out of turns. you may ask another "
                "peer, spawn a subagent on this, or wait for next round.")
OUT_OF_TURNS_NO_SPAWN = ("{unit} cannot answer this question within current round, out of turns. you may ask "
                         "another peer, or wait for next round.")
#: A job's ledger lines (team ``run``): ``job.refused`` and ``job.task`` (actor the asker), ``job.answer``
#: (actor the asked unit; the delivery's commit point).
JOB_REFUSED = "job.refused"
JOB_TASK = "job.task"
JOB_ANSWER = "job.answer"

#: A parent's stop of its subtree (row S1; :meth:`Spawner.stop`), actor the parent: ``stop.refused {parent,
#: instance, call, rule, error}``, ``stop.warned {parent, instance, call, open}`` (nothing stopped; a
#: ``confirm`` in the same turn stops it), ``stop.end {parent, instance, call, steps}`` (the checklist,
#: ``[[what, done, detail], ...]``); each stopped instance's ``unit.stop`` is ``units.run.UNIT_STOP``. A job
#: a stopped unit asked is closed by ``job.stopped {job, by}``, actor the asker.
STOP_REFUSED = "stop.refused"
STOP_WARNED = "stop.warned"
STOP_END = "stop.end"
JOB_STOPPED = "job.stopped"

def _ago(seconds: float) -> str:
    """A duration as a parent reads it: seconds under two minutes, then whole minutes."""
    seconds = max(0.0, seconds)
    return f"{seconds:.0f} s" if seconds < 120 else f"{seconds // 60:.0f} min"

#: A call id as an instance's path segment (``units.run._SEGMENT``).
_SEGMENT_CHARS = re.compile(r"[^A-Za-z0-9_.\-]")


def failure_reading(exc: BaseException | None) -> str:
    """What a parent reads of its child's failed turn beside the failure (A4c, moved from the graph's
    failed pass at step 6a row S): a recorded unit failure's kind, ``vendor`` (an HTTP status: transient,
    which a later brief may clear, or a refusal of the request the runtime built, likely to recur),
    ``limit`` (a call past its backstop, ``model_attempt_timeout_s``: likely to recur),
    ``network`` (unreachable after the retries) or ``runtime`` (no vendor status: the runtime's own code,
    likely to recur); ``""`` for anything else."""
    from auto_research.harness.loop import UnitTurnFailed
    from auto_research.models.providers._streaming import AttemptTimeout
    from auto_research.models.retry import is_transient_provider_error

    if not isinstance(exc, UnitTurnFailed):
        return ""
    if isinstance(exc.cause, AttemptTimeout):
        # Retried once, then given up (user ruling 2026-12-02): likely to recur, never "network".
        return (f"The model call {exc.cause}, on its one retry too: the same brief is likely to "
                "run as long again. A smaller piece of work may finish.")
    transient = is_transient_provider_error(exc.cause, exc.provider)
    if exc.status_code is not None:
        if transient:
            return (f"The vendor answered with HTTP {exc.status_code}: a vendor error (capacity or rate), "
                    "which a later brief may clear.")
        return (f"The vendor refused this request with HTTP {exc.status_code}: the same request is likely to "
                "be refused again. Report it to the human as a defect of the system.")
    if transient:
        return "The vendor could not be reached after the retries: a network failure, which a later brief may clear."
    return ("The exception was raised in the runtime's own code (it carries no vendor status), so the same "
            "brief is likely to fail the same way. Report it to the human as a defect of the system.")


def failure_record(failure: BaseException | None) -> dict[str, str]:
    """The runtime's own record of a child's turn that ended without a report (step 6a row S), shaped as
    a filed report's body: ``status`` ``failed`` and a ``summary`` of what ended it, with its reading
    (:func:`failure_reading`); never the child's unfiled draft."""
    from auto_research.harness.loop import safe_str

    said = f"{type(failure).__name__}: {safe_str(failure)[:300]}." if failure is not None else "No report was filed."
    return {"status": "failed", "summary": " ".join(filter(None, [said, failure_reading(failure)]))}


def seat_model(record: Any) -> Any:
    """The model handle of an instance's seat (its table record's definition, read from its seat file):
    what ``list_peers`` names for a stopped instance a resumed run never wired (row S5). ``None`` when the
    record names no definition or its member does not resolve."""
    from auto_research.models import resolve

    model = getattr(getattr(record, "definition", None), "model", None)
    try:
        return resolve(model).handles[0] if model else None
    except Exception:  # noqa: BLE001 — a peer's line without its model, never a failed resume
        return None


def call_segment(call_id: str) -> str:
    """``call_id`` as one path segment (recorded on the child's ``unit.spawn``): kept when it is one,
    else its other characters as ``_``, cut to fit, with a short hash of the id (deterministic, so a
    replay of the same call names the same child); ``spawn`` for an empty id."""
    if not str(call_id or ""):
        return "spawn"
    segment = _SEGMENT_CHARS.sub("_", str(call_id))
    if not segment[0].isalnum() and segment[0] != "_":
        segment = "c" + segment
    if segment == call_id and len(segment) <= 120:
        return segment
    digest = hashlib.sha256(str(call_id).encode("utf-8")).hexdigest()[:8]
    return f"{segment[:111]}-{digest}"


@dataclass
class Child:
    """One child unit the run started: its instance (the name its parent gave it), parent,
    definition, receipt source, the unit and its task, its state (``starting``, ``working`` on a brief,
    ``filed`` or ``failed`` on its current brief, ``stopped``), and its briefs: how many it was handed
    (:attr:`briefs`), the current one's key and what its report answers (:attr:`answers`)."""

    instance: str
    parent: str
    definition: str
    source: str
    unit: Any = None
    #: ``starting``, ``idle`` (a starting seat no brief reached yet), ``working``, ``filed``, ``failed``,
    #: ``stopped`` (see the class docstring).
    status: str = "starting"
    task: asyncio.Task | None = field(default=None, repr=False)
    #: The briefs it was handed so far (``spawn.task`` lines; its spawn's brief is the first).
    briefs: int = 0
    #: Its current brief's key (``brief/<n>``) and the stamp its report carries: ``{receipt, sha256}``.
    key: str | None = None
    answers: dict[str, Any] | None = None
    #: The briefs its life task runs next, one turn each: ``(text, key)``.
    queue: asyncio.Queue = field(default_factory=asyncio.Queue, repr=False)
    #: A restored child's start (:meth:`Spawner.resume_children`), set when its turn goes on.
    go: asyncio.Event | None = field(default=None, repr=False)
    #: A starting seat's brief from the human (``SeatSpec.brief``), opening its first brief (step 6a row S).
    standing: str | None = None
    #: Its last brief's filed report, or what ended that turn without one (the other ``None``): what its
    #: parent was handed.
    last_report: Any = field(default=None, repr=False)
    last_failure: BaseException | None = field(default=None, repr=False)
    #: The parent whose stop ended it, with the units under it (:meth:`Spawner.stop`, row S1); ``None``
    #: while it lives (``stopped`` alone: stopped with the run).
    stopped_by: str | None = None
    #: When its current brief was handed (``time.monotonic``, this process; display only: the time on
    #: its brief a parent reads).
    since: float | None = field(default=None, repr=False)
    #: The key of the last brief whose report (or recorded failure) reached its parent (its ``spawn.report``
    #: written): what a parent's stop waits for once the child's ``turn_end`` was accepted (SS6 Q1).
    delivered: str | None = None


@dataclass(frozen=True)
class StopMark:
    """What marks a unit stopped by a parent's stop of its subtree (:meth:`Spawner.stop`, row S1): the
    parent (``by``), the direct child its call named (``child``), the call, and when (``time.monotonic``,
    display only)."""

    by: str
    child: str
    call: str
    at: float


@dataclass
class Job:
    """One job a unit asked another (row RC2): its id ``<requester>/<call>``, who asked and who answers,
    the brief's input receipt, its state (``open``, ``answered``, ``failed``, ``stopped``) and its task."""

    id: str
    requester: str
    receiver: str
    task_receipt: str | None = None
    status: str = "open"
    #: The version of its brief (the sha256 of the document handed), stamped on its answer.
    sha256: str | None = None
    task: asyncio.Task | None = field(default=None, repr=False)

    @property
    def key(self) -> str:
        """The receiver's keyed turn (``Unit.run_job``); the inbox id is ``answer/<id>``."""
        return f"job/{self.id}"


@dataclass(frozen=True)
class AskRight:
    """A unit's right to ask another unit of the run a job (row RC2), as its quick channel holds it:
    :meth:`ask`, the units it may ask (:meth:`peers`) and its open jobs (:meth:`open`, :meth:`waiting`,
    :meth:`table`)."""

    spawner: "Spawner"
    instance: str

    async def ask(self, to: str, brief: str, *, call: str, peers: Any = ()) -> ToolOutcome:
        return await self.spawner.ask(self.instance, to, brief, call=call, peers=peers)

    def peers(self, directory: Any) -> list[str]:
        """The units of ``directory`` (the asker's channel directory) it may ask: every unit but itself."""
        return [p for p in directory if p != self.instance and p in self.spawner.units]

    def open(self) -> list[Job]:
        return [j for j in self.spawner.jobs.values() if j.requester == self.instance and j.status == "open"]

    def waiting(self) -> list[str]:
        """The units answering its open jobs."""
        return list(dict.fromkeys(j.receiver for j in self.open()))

    def table(self) -> str:
        return "Your open jobs:\n" + "\n".join(
            f"- job {j.id} — asked of {j.receiver}; its answer arrives in your inbox." for j in self.open())


@dataclass(frozen=True)
class SpawnRight:
    """A unit's right to spawn, as its quick channel holds it: its own grant (``grant``, the allow-list
    every child's grant lies within: the definitions it may spawn, :attr:`children`, and the toolkits it
    may author into), :meth:`spawn`, and its children's table (:meth:`table`, :meth:`working`)."""

    spawner: "Spawner"
    instance: str
    grant: Any

    @property
    def children(self) -> tuple[str, ...]:
        """The definitions the unit may spawn (its grant's ``spawn``)."""
        return tuple(self.grant.spawn)

    async def spawn(self, definition: str, name: str, brief: str, *, call: str, grant: Any = None,
                    model: str | None = None) -> ToolOutcome:
        return await self.spawner.spawn(self.instance, definition, name, brief, call=call, grant=grant, model=model)

    async def regrant(self, child: str, grant: Any = None) -> ToolOutcome:
        return await self.spawner.regrant(self.instance, child, grant)

    async def rebrief(self, child: str, brief: str, *, call: str) -> ToolOutcome:
        return await self.spawner.rebrief(self.instance, child, brief, call=call)

    async def stop(self, child: str, *, call: str, confirm: bool = False) -> ToolOutcome:
        return await self.spawner.stop(self.instance, child, call=call, confirm=confirm)

    def tool_defs(self) -> list[dict]:
        """The tools the right declares: ``regrant``, ``rebrief`` and ``stop`` (they follow having children,
        row 6a X; ``stop`` row S2 of the subtree stop), and ``spawn`` when the grant lists a definition to
        spawn."""
        from auto_research.agents.react import rebrief_tool_def, regrant_tool_def, spawn_tool_def, stop_tool_def

        spawn = [spawn_tool_def(self.children, self.grant.author_tools, models=self.spawner.model_choices(),
                                defaults={name: self.spawner.default_model(name) for name in self.children})]
        return [*(spawn if self.children else []), regrant_tool_def(self.children, self.grant.author_tools),
                rebrief_tool_def(self.spawner.run.max_briefs), stop_tool_def()]

    def mine(self) -> list[Child]:
        return [c for c in self.spawner.children.values() if c.parent == self.instance]

    def working(self) -> list[str]:
        """The children still in their turn from a brief."""
        return [c.instance for c in self.mine() if c.status in ("starting", "working")]

    def table(self) -> str:
        """The children table, outside the conversation: each child, its definition, receipt source,
        briefs handed and state; a child at work with the time on its brief and since its last step
        (:meth:`_at_work`, plan §2.8: what shows a stall)."""
        mine = self.mine()
        if not mine:
            return "Your child units: none yet" + ("; spawn starts one." if self.children else ".")
        states = {"starting": "starting", "idle": "waiting for its first brief from you",
                  "working": "working on your brief",
                  "filed": "filed its report (in your inbox)",
                  "failed": "ended without a report (the notice is in your inbox)",
                  "stopped": "stopped with the run"}
        cap = self.spawner.run.max_briefs
        return "Your child units:\n" + "\n".join(
            f"- {c.instance} — {c.definition}, receipts {c.source}:…; brief {c.briefs} of {cap}; "
            + (f"stopped by {c.stopped_by}; what it reported to you stays citable" if c.stopped_by
               else states.get(c.status, c.status) + self._at_work(c)) + "." for c in mine)

    def _at_work(self, child: Child) -> str:
        """For a child at work (``starting``, ``working``): how long it has held its brief and since its last
        step (``RunMonitor.last_event_at``), on this process's monotonic clock (display only)."""
        if child.status not in ("starting", "working"):
            return ""
        now = time.monotonic()
        held = f" for {_ago(now - child.since)}" if child.status == "working" and child.since is not None else ""
        last = getattr(getattr(self.spawner.context, "monitor", None), "last_event_at", lambda _n: None)(child.instance)
        return held + (f", last step {_ago(now - last)} ago" if last is not None else "")


#: A child's grant changed by its parent (CLAUDE.md §9.7 Grants, row K6b): ``{instance, parent, grant, sha256,
#: withdrawn}``, actor the child; ``regrant.refused`` a refusal, actor the parent.
REGRANT = "unit.regrant"
REGRANT_REFUSED = "regrant.refused"


def _version_count(path: Any) -> int:
    """How many earlier versions of the seat file at ``path`` the run keeps (``units.seats.regrant_seat``)."""
    return len(list((path.parent / ".versions").glob(f"{path.stem}.*.yaml")))


def _grant_text(grant: Any) -> str:
    return (f"spawn [{', '.join(grant.spawn)}], author_tools [{', '.join(grant.author_tools)}]"
            + (f", max_agents {grant.max_agents}" if grant.max_agents is not None else "")
            + (f", max_depth {grant.max_depth}" if grant.max_depth is not None else ""))


def channel_tools(definition: Any) -> frozenset[str]:
    """The channel tools a unit of ``definition`` holds by its grant among those a prompt describes for
    some units only (``agents.prompts.CHANNEL_TOOLS``), the one rule its spawn right and its prompt
    follow: ``spawn`` and ``rebrief`` when its grant lists a definition to spawn (an empty list declares
    no spawn tool). A unit with children holds ``rebrief`` whatever its grant (:func:`held_channel`, row
    6a X). ``ask`` and ``message`` every unit holds (user ruling 2026-11-30)."""
    grant = getattr(definition, "grant", None)
    return frozenset({"spawn", "rebrief"}) if grant is not None and grant.spawn else frozenset()


def held_channel(unit: Any) -> frozenset[str]:
    """The channel tools ``unit`` holds as its prompt describes them: its grant's (:func:`channel_tools`),
    and ``rebrief`` with a spawn right (``Spawner._grant``: a unit with children holds one, row 6a X)."""
    held = channel_tools(getattr(unit, "definition", None))
    return held | {"rebrief"} if getattr(unit, "spawn_right", None) is not None else held


def _stamp_text(answers: Mapping[str, Any]) -> str:
    """What a report answers, as its reader sees it (user ruling 10): the brief's receipt and version."""
    receipt = answers.get("receipt")
    version = str(answers.get("sha256") or "")[:12]
    return ", ".join(filter(None, [f"receipt {receipt}" if receipt else "", f"version {version}" if version else ""]))


def out_of_turns(unit: str, asker: Any) -> str:
    """The out-of-turns text for an asker (a unit, or anything holding a ``definition``) about ``unit``:
    the spawn option only for an asker holding ``spawn`` (:func:`channel_tools`)."""
    held = channel_tools(getattr(asker, "definition", None))
    return (OUT_OF_TURNS if "spawn" in held else OUT_OF_TURNS_NO_SPAWN).format(unit=unit)


def withdrawn_names(before: Any, after: Any) -> list[str]:
    """The tools a change from grant ``before`` to ``after`` withdraws by the grant alone: ``spawn``
    (``regrant``, ``rebrief``, ``stop``) when no definition is left to spawn, ``author_chain`` when no toolkit
    is left to author into. A unit with children keeps ``regrant``, ``rebrief`` and ``stop`` whatever this
    list says (row 6a X: they follow having children; ``Spawner._not_withdrawn`` reads it when a call is
    made, so the record and its replay need no count of children; ``Spawner.stop`` refuses a unit that is
    not the caller's child)."""
    from auto_research.agents.react import AUTHOR_CHAIN_TOOL
    from auto_research.guard.channel import REBRIEF_TOOL, REGRANT_TOOL, SPAWN, STOP_TOOL

    names = []
    if before.spawn and not after.spawn:
        names += [SPAWN, REGRANT_TOOL, REBRIEF_TOOL, STOP_TOOL]
    if before.author_tools and not after.author_tools:
        names.append(AUTHOR_CHAIN_TOOL)
    return names


def child_grant(requested: Any) -> Any:
    """The grant a spawn's ``grant`` argument sets on the child (CLAUDE.md §9.7 Grants): a ``schemas.unit.Grant``
    from its object; omitted (``None``), the empty grant (it spawns none and authors none). Raises
    :class:`SpawnRefused` (rule ``grant``) naming the field for one that does not validate."""
    from pydantic import ValidationError

    from auto_research.schemas.unit import Grant

    if requested is None or isinstance(requested, Grant):
        return requested or Grant()
    if not isinstance(requested, Mapping):
        raise SpawnRefused("grant", "give the child's grant as an object {spawn, author_tools, max_agents, "
                                    "max_depth}, or leave it out for a child that spawns and authors nothing")
    try:
        return Grant.model_validate(dict(requested))
    except ValidationError as exc:
        fields = "; ".join(f"grant.{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
        raise SpawnRefused("grant", fields) from exc


def grant_problem(definition: Any, *, children: Any = ()) -> str | None:
    """Why ``definition``'s grant cannot work for a unit of it, or ``None`` (CLAUDE.md §9.7 Grants, row K6): its
    ``author_tools`` need a report filing briefs and at most one toolkit
    (``units.definitions.pipeline_grant_problem``), a target the unit, a definition its grant may spawn or
    one of its ``children`` runs (``units.definitions.pipeline_target_problem``, row 6a D2: checked at a
    spawn, which has none yet, and at a regrant with the grant applied and the child's live children,
    :meth:`Spawner.children_of`), a model member on our loop (the pipeline's own rule,
    ``sandbox.coder.harness.pipeline_runtime_problem``) and a (coder, co-lead) pair passing the three
    vendor rules against that member (``sandbox.review.select_pipeline_pair``)."""
    from auto_research.sandbox.coder.harness import pipeline_runtime_problem
    from auto_research.sandbox.review import PipelineVendorRefused, holder_provider, select_pipeline_pair
    from auto_research.units.definitions import pipeline_grant_problem, pipeline_target_problem

    if definition.author_toolkit is None:
        return None
    problem = (pipeline_grant_problem(definition) or pipeline_target_problem(definition, children=children)
               or pipeline_runtime_problem(definition))
    if problem is not None:
        return problem
    try:
        select_pipeline_pair(holder_provider(definition), holder=f"a {definition.name}")
    except PipelineVendorRefused as exc:
        return f"grant.author_tools: {exc}"
    return None


def choosable_members() -> list[tuple[str, Any]]:
    """The models a parent may choose for a child at spawn (row 6a M), as ``(<role>/<member>, member)``
    in ``config/models.yaml``'s order: every member of the unit-facing roles, those the team's
    definitions run on (``config/units/`` less the run's own units, ``RUN_ONLY_DEFINITIONS``)."""
    from auto_research.models import load_registry, model_role
    from auto_research.units.definitions import RUN_ONLY_DEFINITIONS, load_definitions

    facing = {model_role(d.model) for name, d in load_definitions().items() if name not in RUN_ONLY_DEFINITIONS}
    return [(f"{role}/{member.name}", member) for role, group in load_registry().config.roles.items()
            if role in facing for member in group.members]


@dataclass(frozen=True)
class ModelChoice:
    """One model a parent may choose at spawn (row 6a M): its name ``<role>/<member>``, the member, its
    price per million input and output tokens as litellm prices it (``observability.prices.per_million``;
    ``None`` when litellm cannot) and whether it takes images (``config/model_capabilities.yaml``)."""

    name: str
    member: Any
    input_usd: float | None
    output_usd: float | None
    images: bool

    def line(self) -> str:
        """The choice as the spawn tool lists it, one line."""
        price = ("price unknown" if self.input_usd is None or self.output_usd is None else
                 f"${self.input_usd:g} / ${self.output_usd:g} per million input / output tokens")
        return (f"- {self.name}: {self.member.provider} {self.member.model} on {self.member.runtime}, {price}, "
                + ("takes images" if self.images else "text only, no images"))


def model_choices() -> tuple[ModelChoice, ...]:
    """Every model a spawn may choose (:func:`choosable_members`), priced and with its image support."""
    from auto_research.models.capabilities import capability_for

    choices = []
    for name, member in choosable_members():
        price = _listed_price(member.provider, member.model)
        choices.append(ModelChoice(name=name, member=member,
                                   input_usd=None if price is None else round(price[0], 4),
                                   output_usd=None if price is None else round(price[1], 4),
                                   images=capability_for(member.provider, member.model).images))
    return tuple(choices)


@functools.lru_cache(maxsize=None)
def _listed_price(provider: str, model: str) -> tuple[float, float] | None:
    """litellm's price of the model per million input and output tokens, read once per process so
    the spawn tool's description holds still within it (a provider priced by time of day would
    move it hourly); ``None`` when litellm cannot price it (shown as unknown, never as free)."""
    from auto_research.observability.prices import per_million

    try:
        return per_million(provider, model)
    except Exception:  # noqa: BLE001 — litellm refused: the price is unknown
        return None


def default_model(definition_name: str) -> str:
    """The model a child of ``definition_name`` runs on when its parent names none: its template's model
    role's first member (or the member it names), as ``<role>/<member>``."""
    from auto_research.models import resolve
    from auto_research.units.definitions import definition_of

    group = resolve(definition_of(definition_name).model)
    return f"{group.role}/{group.handles[0].config.name}"


def model_problem(definition: Any, choice: ModelChoice, choices: tuple[ModelChoice, ...]) -> str | None:
    """Why a child of ``definition`` (its grant set) cannot run on ``choice``, as the instruction its
    parent reads, or ``None`` (row 6a M): its runtime can run a unit
    (``sandbox.coder.harness.member_runtime_problem``),
    and, for a child whose grant lists ``author_tools``, it runs on our loop and its vendor lets a
    (coder, co-lead) pair pass the three vendor rules (``sandbox.review.select_pipeline_pair``). A refusal
    names the choices passing every one of these checks (``choices``)."""
    found = _model_reason(definition, choice)
    if found is None:
        return None
    reason, leave = found
    passing = [c.name for c in choices if _model_reason(definition, c) is None]
    instead = f"choose one of {', '.join(passing)}" if passing else "no model the spawn tool lists passes"
    return f"{reason}; {instead}, or leave {leave}"


def _model_reason(definition: Any, choice: ModelChoice) -> tuple[str, str] | None:
    """The first check of :func:`model_problem` that ``choice`` fails, as (why, what to leave out), or ``None``."""
    from auto_research.models import model_role
    from auto_research.sandbox.coder.harness import member_runtime_problem
    from auto_research.sandbox.review import PipelineVendorRefused, select_pipeline_pair
    from auto_research.units.runtime import OWN_RUNTIME

    # A member taking no images is a choice like any other: any unit may be handed any medium and the
    # model-input sanitiser withholds what its member cannot take with a note (user ruling 2026-11-04);
    # the spawn tool shows "text only" so the parent chooses knowingly (main's ruling on row 6a M).
    runtime = member_runtime_problem(model_role(choice.name), choice.member)
    if runtime is not None:
        return f"{choice.name} cannot run a unit in this run ({runtime})", "model out"
    if definition.author_toolkit is None:
        return None
    pipeline = "author_tools out of its grant"
    if choice.member.runtime != OWN_RUNTIME:
        return (f"{choice.name} runs on {choice.member.runtime}, and a child holding author_tools runs on "
                f"{OWN_RUNTIME}"), pipeline
    try:
        select_pipeline_pair(choice.member.provider, holder=definition.name)
    except PipelineVendorRefused:
        return (f"{choice.name} is from {choice.member.provider}, and a child holding author_tools needs a "
                "vendor apart from its coding pipeline's coder and co-lead"), pipeline
    return None


class Spawner:
    """The run's spawn registry at runtime (module docstring): ``run`` the rules and instance table,
    ``context`` what each child is wired with (its monitor, stop channel and quick channel too)."""

    def __init__(self, run: Run, context: Any) -> None:
        self.run = run
        self.context = context
        self.children: dict[str, Child] = {}
        self.closed = False
        #: Every receipt source the run's units hold, by the instance holding it (a name no child takes).
        self._sources: dict[str, str] = {}
        #: Every unit the registry started or wired, by instance (what a job may be asked of), and the
        #: run's jobs by id (row RC2).
        self.units: dict[str, Any] = {}
        self.jobs: dict[str, Job] = {}
        #: The run's overseer (``units.overseer.Overseer``; every run's, row ON): every spawn the rules
        #: let go waits for its verdict. ``None``: no gate (a resumed run launched without it).
        self.overseer: Any = None
        self._model_choices: tuple[ModelChoice, ...] | None = None
        self._defaults: dict[str, str] = {}
        #: Each parent's child turns in ledger order (row 6a A: its restart intensity), appended at each
        #: ``spawn.report`` whose turn ran, replayed from the ledger on a resume (``units.run.child_turns``).
        self.child_turns: dict[str, list[ChildTurn]] = {}
        #: The restart alerts delivered (their ids), replayed from the refusal lines on a resume.
        self._alerted: set[str] = set()
        #: Every instance a parent's stop ended, by name (:meth:`stop`, row S1): from its mark on, nothing
        #: is spawned, briefed, granted, asked or delivered by or to it.
        self.stopped: dict[str, StopMark] = {}
        #: The children each parent was warned of in its current turn (:meth:`stop`'s confirm rule),
        #: emptied at each of its turn starts (:meth:`turn_started`).
        self._warned: dict[str, set[str]] = {}
        #: The spawn each parent has waiting for the overseer's review, by the name it gives the child.
        self._reviewing: dict[str, str] = {}
        #: How a starting seat's own processes close at a stop (its shell, REPL, driver, opener and
        #: ``/tmp`` belong to the run's ``UnitProcesses``): ``async (instance) -> None``, the run's
        #: ``UnitProcesses.close`` (``graph.runtime.wire_seats``, row S3). ``None`` (a registry built
        #: outside the run path): they close with the run's, a ✗ on the stop's checklist.
        self.seat_closer: Any = None
        #: The children whose processes did not close cleanly (``spawn.close_error``), read by a stop's checklist.
        self._close_failed: set[str] = set()
        #: The children whose close outlasted ``child_close_timeout_s`` (``spawn.close_timeout``, recorded once
        #: each), with the bound; read, with ``_close_failed``, by the run's stop checklist (:meth:`close_problems`).
        self._close_timed_out: dict[str, float] = {}

    def model_choices(self) -> tuple[ModelChoice, ...]:
        """The models a spawn may choose (:func:`model_choices`), read from config once per run (at the
        first unit granted ``spawn``, its wiring)."""
        if self._model_choices is None:
            self._model_choices = model_choices()
        return self._model_choices

    def default_model(self, definition_name: str) -> str:
        """A child's model when its parent names none (:func:`default_model`), read once per definition."""
        if definition_name not in self._defaults:
            self._defaults[definition_name] = default_model(definition_name)
        return self._defaults[definition_name]

    # -- the run's starting units ---------------------------------------------------------------

    def start(self, instance: str, unit: Any, *, parent: str | None = None) -> None:
        """Record ``unit``, a starting unit of the run, as ``instance`` (``Run.start``: counted, its
        reach within the run's scope, else ``SpawnRefused``; ``parent``, the seat it reports to in the
        run's topology) and give it its spawn right when its definition holds a grant. A seat that is no
        unit (a duck-typed fake) is left out."""
        from auto_research.units.unit import Unit

        if not isinstance(unit, Unit):
            return
        self.run.start(unit.definition, instance=instance, parent=parent)
        self._sources[unit.source] = instance
        self._grant(unit, instance)
        self._admit(unit, instance)

    def seat(self, instance: str, unit: Any, *, parent: str, brief: str | None = None,
             resume: bool = False) -> Child | None:
        """Record ``unit``, a starting seat of the run under ``parent`` (step 6a row S), as ``parent``'s
        child: started in the run's table (:meth:`start`, its parent pointer recorded for the teardown
        order), its parent pointer set on the unit, idle until its parent's first ``rebrief``, which
        ``brief`` (the human's, written before the launch) opens. Its life task runs the briefs it is
        handed (:meth:`_seat_life`); on a ``resume`` it waits for :meth:`resume_children` first, its
        state read back by :meth:`restore`."""
        from auto_research.units.unit import Unit

        if not isinstance(unit, Unit):
            return None  # a duck-typed fake standing in a seat (a test's): no child of the registry
        self.start(instance, unit, parent=parent)
        unit.parent_instance = parent
        child = Child(instance=instance, parent=parent, definition=unit.definition.name, source=unit.source,
                      unit=unit, status="idle", standing=brief)
        if resume:
            child.go = asyncio.Event()
        self.children[instance] = child
        self._regrant_parent(parent)  # a parent re-briefs its children whatever its spawn list (row 6a X)
        child.task = asyncio.create_task(self._seat_life(child))
        control = self.context.run_control
        if control is not None:
            control.register_background(child.task)
        return child

    async def _seat_life(self, child: Child) -> None:
        """A starting seat's life task: (on a resume, once :meth:`resume_children` lets it go, its current
        brief's turn re-issued when it had not reported) each brief it is handed, as a child's. Its
        processes are the run's (started in its turns, its shell in a host task of its own), closed by
        the run's teardown, or by its parent's stop through :attr:`seat_closer` once this task ended."""
        try:
            if child.go is not None:
                await child.go.wait()
                if child.status == "working":
                    try:
                        text = self._brief_of({"task_receipt": (child.answers or {}).get("receipt"),
                                               "instance": child.instance})
                    except Exception as exc:  # noqa: BLE001 — its parent is told; nobody is left waiting
                        child.status = "failed"
                        await self._deliver(child, None, exc, key=str(child.key), ran=False)
                    else:
                        child.queue.put_nowait((text, str(child.key)))
            await self._briefs(child)
        except asyncio.CancelledError:
            if child.status in ("starting", "working"):
                child.status = "stopped"
            raise

    def _admit(self, unit: Any, instance: str) -> None:
        """``unit`` may be asked a job and may ask one (row RC2)."""
        self.units[instance] = unit
        unit.ask_right = AskRight(self, instance)

    def children_of(self, instance: str) -> dict[str, Any]:
        """``{instance: definition}`` of ``instance``'s live children (every child under it, a starting seat
        included, but one that failed or stopped), each definition as its seat file holds it (its edits
        included; the run's table when no seat is wired): what a regrant's pipeline target check counts (row
        6a D2) and the analyst's catalogue names (row O1-fix2 F5: the one reading)."""
        found: dict[str, Any] = {}
        for held in self.children.values():
            if held.parent != instance or held.status in ("failed", "stopped"):
                continue
            seat = getattr(getattr(held, "unit", None), "seat", None)
            record = self.run.instances.get(held.instance)
            definition = getattr(seat, "definition", None) or getattr(record, "definition", None)
            if definition is not None:
                found[held.instance] = definition
        return found

    def has_children(self, instance: str) -> bool:
        """Whether any instance of the run's table has ``instance`` as its parent (a starting seat under
        it included)."""
        return any(child.parent == instance for child in self.children.values())

    def _grant(self, unit: Any, instance: str) -> None:
        """Give ``unit`` its spawn right when its grant lists a definition to spawn or it has children
        (row 6a X: ``rebrief`` and ``regrant`` follow having children, ``spawn`` the grant); its prompt,
        when it is the one its definition renders, rendered again for the channel tools it now holds."""
        from auto_research.schemas.unit import Grant

        if unit.spawn_right is not None or not ("spawn" in channel_tools(unit.definition)
                                                or self.has_children(instance)):
            return
        default = getattr(unit, "_default_prompt", None)
        before = default() if default is not None else None
        unit.spawn_right = SpawnRight(self, instance, unit.definition.grant or Grant())
        if before is not None and getattr(unit, "prompt", None) == before:
            unit.prompt = default()
        self.model_choices()  # read at wiring, never inside a model call's tool snapshot

    def _regrant_parent(self, parent: str) -> None:
        """``parent``'s spawn right once it has a child (:meth:`_grant`); a parent not yet started gets it
        at its :meth:`start`."""
        unit = self.units.get(parent)
        if unit is not None:
            self._grant(unit, parent)

    # -- a spawn --------------------------------------------------------------------------------

    def name_holder(self, name: str) -> str | None:
        """Who holds ``name`` in the run, as a refusal names it, or ``None`` when it is free (row 6a N): an
        instance of the run (a unit, a child, a coding group), a unit's receipt source, an address the run
        reserves, or a source the run's receipt store holds (a resumed run's earlier life)."""
        from auto_research.units.run import holder_text

        held = self.run.instances.get(name)
        if held is not None:
            return holder_text(held)
        if name in self._sources:
            return f"it is {self._sources[name]}'s receipt source"
        if name in RESERVED_NAMES:
            return "the run reserves it"
        run_id = getattr(self.context, "run_id", None)
        if run_id:
            from auto_research.provenance import ReceiptStore
            from auto_research.sandbox.workspace import run_dir

            if any(r.source == name for r in ReceiptStore.for_run(run_dir(run_id)).receipts()):
                return "it is a receipt source of this run"
            if (run_dir(run_id) / name).exists():  # the child's folder would be one the run already holds
                return "the run's folder holds it"
        return None

    def _free_name(self, raw: Any) -> str:
        """``raw`` as a child's name (:func:`spawn_name`), refused (rule ``name``) when the run holds it."""
        name = spawn_name(raw)
        holder = self.name_holder(name)
        if holder is not None:
            raise SpawnRefused("name", f"{name} is taken: {holder}; choose another name")
        return name

    async def spawn(self, parent: str, definition_name: str, name: str, brief: str, *, call: str,
                    grant: Any = None, model: str | None = None) -> ToolOutcome:
        """Start a child ``name`` of ``parent`` from definition ``definition_name`` on ``brief`` (module
        docstring) holding ``grant`` (CLAUDE.md §9.7 Grants: the allow-list its parent sets, within the
        parent's own; omitted, it holds nothing), on ``model`` (row 6a M: one of :meth:`model_choices`,
        checked by :func:`model_problem` and written on its seat file; omitted, its definition's); the
        answer the parent reads: the child's name once it is wired, or why it did not start."""
        from auto_research.units.definitions import DefinitionError, definition_of

        if not str(brief or "").strip():
            return ToolOutcome(text="spawn was not run: write the child's brief, its whole task.", is_error=True)
        segment = call_segment(call)
        record = self.run.instances.get(parent)
        held = record.definition.grant if record is not None else None
        try:
            if self.closed:
                raise SpawnRefused("stopping", "the run is ending, so no unit is started")
            self._not_stopped(parent)
            self._not_withdrawn(parent, "spawn")
            self._restart_check(parent)
            if held is None or definition_name not in held.spawn:
                named = ", ".join(held.spawn) if held is not None and held.spawn else "none"
                raise SpawnRefused("grant", f"{parent} may spawn {named}; {definition_name or '(no definition)'} "
                                            "is not among them")
            name = self._free_name(name)
            try:
                definition = definition_of(definition_name).model_copy(update={"grant": child_grant(grant)})
            except DefinitionError as exc:
                raise SpawnRefused("grant", str(exc)) from exc
            # A grant that cannot work is refused here as at launch (CLAUDE.md §9.7 Grants), before the run's
            # table records anything.
            if model is not None:
                definition = self._on_model(definition, model)
            else:  # the member it runs, its role's first: the one its grant's checks and its seat file name
                definition = definition.model_copy(update={"model": self.default_model(definition_name)})
            problem = grant_problem(definition)
            if problem is not None:
                raise SpawnRefused("grant", problem)
            problems = await self._judge_brief(parent, brief)
            if problems:
                return await self._refuse_brief("spawn", parent, name, segment, problems,
                                                data={"definition": definition_name})
            if self.overseer is not None:
                # The run's overseer (units.overseer): a hand-out the run's rules let go waits for the
                # overseer's verdict; a rejection, or a review without one, is the call's answer.
                self.run.check_spawn(parent, definition, call=segment, name=name)
                self._reviewing[parent] = name  # open work a stop of the parent's subtree names (row S1)
                try:
                    review = await self.overseer.review(parent, segment, definition=definition_name,
                                                        brief=brief, grant=definition.grant, name=name,
                                                        model=definition.model)
                finally:
                    self._reviewing.pop(parent, None)
                if not review.approved:
                    return review.answer()
                if self.closed:
                    raise SpawnRefused("stopping", "the run is ending, so no unit is started")
                name = self._free_name(name)  # another spawn may have taken it meanwhile
            # Again after the awaits above (the brief's jobs, the overseer's review): a child's failure
            # delivered meanwhile counts (review 6a A F5), and a stop of the parent meanwhile refuses it
            # (row S1: nothing is awaited from here to the record, so a stop's mark either comes first and
            # refuses it or finds the child in the run's table and stops it with its parent).
            self._not_stopped(parent)
            self._restart_check(parent)
            self.run.spawn(parent, definition, call=segment, name=name)
        except SpawnRefused as exc:
            alert = await self._alert(parent, "spawn", exc)
            await self._record("spawn.refused", level=2, actor=parent,
                               summary=f"{parent}'s spawn of {definition_name} refused: {exc}",
                               data={"parent": parent, "definition": definition_name, "call": segment,
                                     "rule": exc.rule, "error": str(exc), **alert,
                                     **({"model": model} if model is not None else {})})
            return ToolOutcome(text=f"spawn was refused: {exc}", is_error=True)
        child = Child(instance=name, parent=parent, definition=definition.name, source=name)
        self._sources[name] = name
        self.children[name] = child
        ready: asyncio.Future = asyncio.get_running_loop().create_future()
        child.task = asyncio.create_task(self._life(child, definition, segment, brief, ready))
        control = self.context.run_control
        if control is not None:
            control.register_background(child.task)  # a net under every teardown; `close` orders it
        failure = await asyncio.shield(ready)
        if failure is not None:
            return ToolOutcome(text=(f"{name} ({definition.name}) did not start: the runtime failed "
                                     f"while wiring it ({type(failure).__name__}: {failure}). Carry on "
                                     "without it."), is_error=True)
        return ToolOutcome(text=(
            f"Started {name} ({definition.name}) on your brief; its receipts are {name}:…. Its "
            "report arrives in your inbox when it files: call wait_for_reply when you need it before "
            f"going on, and message(to=\"{name}\") to reach it."))

    def _on_model(self, definition: Any, model: Any) -> Any:
        """``definition`` running on ``model``, the spawn's choice (row 6a M): one of :meth:`model_choices`
        that :func:`model_problem` lets go, else :class:`SpawnRefused` (rule ``model``) saying what to
        choose."""
        choices = self.model_choices()
        choice = next((c for c in choices if c.name == str(model).strip()), None)
        if choice is None:
            raise SpawnRefused("model", f"{str(model).strip() or '(empty)'} is not a model you may choose; choose "
                                        f"one the spawn tool lists ({', '.join(c.name for c in choices)}), or "
                                        "leave model out")
        definition = definition.model_copy(update={"model": choice.name})
        problem = model_problem(definition, choice, choices)
        if problem is not None:
            raise SpawnRefused("model", problem)
        return definition

    async def _judge_brief(self, parent: str, brief: str) -> str:
        """The refusal's lines when ``brief`` cannot be handed (class ``brief``'s jobs, both stages, at
        the call: its text holds no ⟦ ⟧ and the handles it names are receipts of the run), else ``""``."""
        from types import SimpleNamespace

        from auto_research.agents.react import TASK_BRIEF_ID, BriefReport
        from auto_research.agents.report_jobs import TASK_BRIEF_CLASS, class_jobs
        from auto_research.guard.jobs import UnitTurn, arun, grouped, run
        from auto_research.schemas import TaskBrief

        unit = self.units.get(parent)
        report = BriefReport(id=TASK_BRIEF_ID, value=TaskBrief(brief=brief))
        turn = UnitTurn(report=SimpleNamespace(receipts=getattr(unit, "receipts", None), viewable=None),
                        records=getattr(unit, "store_records", None))
        reports = [(TASK_BRIEF_CLASS, report, class_jobs(TASK_BRIEF_CLASS))]
        problems = run(reports, "write", turn) + await arun(reports, "turn_end", turn)
        return "\n".join(grouped(problems)) if problems else ""

    async def _refuse_brief(self, tool: str, parent: str, child: str, segment: str, problems: str, *,
                            data: Mapping[str, Any]) -> ToolOutcome:
        """A brief that cannot be handed: recorded (``spawn.refused``, ``rebrief.refused``; rule
        ``brief``) and answered."""
        event = "spawn.refused" if tool == "spawn" else REBRIEF_REFUSED
        await self._record(event, level=2, actor=parent, summary=f"{parent}'s {tool} of {child} refused: brief",
                           data={"parent": parent, "instance": child, "call": segment, **data, "rule": "brief",
                                 "error": problems})
        return ToolOutcome(text=f"{tool} was not run: fix the brief and call {tool} again.\n{problems}",
                           is_error=True)

    # -- a regrant (CLAUDE.md §9.7 Grants, row K6b) -------------------------------------------------------

    async def regrant(self, parent: str, child: str, grant: Any = None) -> ToolOutcome:
        """Change ``child``'s grant to ``grant`` (the whole allow-list, as at a spawn: omitted fields
        hold nothing), within ``parent``'s own. Refused (answered as an error, ``regrant.refused``) for a
        unit that is not ``parent``'s child, a child that has ended, a grant beyond the parent's or one
        that cannot work (:func:`grant_problem`). Otherwise the child's seat file gets a new version
        (``units.seats.regrant_seat``, ``unit.regrant`` on the ledger) and the child is told by a notice,
        which does not wake it. Nothing else changes until the child's next turn start (user ruling: a
        regrant never acts mid-turn), when :meth:`_apply_grant` applies all of it: the run's table, the
        definition, the spawn right, the coding pipeline, the prompt, and the tools it withdraws, refused
        from then on "withdrawn by <parent>" (:attr:`Unit.withdrawn`); work started under the old grant
        (open links, a chain's queued links, children) keeps running."""
        from auto_research.schemas.unit import Grant
        from auto_research.units.seats import regrant_seat

        held = self.children.get(child)
        try:
            if self.closed:
                raise SpawnRefused("stopping", "the run is ending, so no grant changes")
            self._not_stopped(parent)
            self._not_withdrawn(parent, "regrant")
            if held is None or held.parent != parent:
                raise SpawnRefused("grant", f"{child} is not a child unit of {parent}; a unit regrants only its "
                                            "own children")
            self._not_stopped(child, by_caller=False, caller=parent)
            if held.unit is None or held.status in ("failed", "stopped"):
                raise SpawnRefused("grant", f"{child} has ended ({held.status}); its grant stays as it was")
            unit = held.unit
            current = getattr(unit, "_regrant_seat", None) or unit.seat
            definition = current.definition.model_copy(update={"grant": child_grant(grant)})
            before = (current.definition.grant or Grant()).spawn
            if set(definition.grant.spawn) - set(before):
                # A wider spawn list would let the child spawn in the parent's stead (main's ruling D2);
                # a narrowing stays open.
                self._restart_check(parent)
            problem = grant_problem(definition, children=self.children_of(child))
            if problem is not None:
                raise SpawnRefused("grant", problem)
            record = self.run.regrant(parent, child, definition)  # checked; recorded at the turn start
            seat = regrant_seat(self.context.run_id, child, definition)
        except SpawnRefused as exc:
            alert = await self._alert(parent, "regrant", exc)
            await self._record(REGRANT_REFUSED, level=2, actor=parent,
                               summary=f"{parent}'s regrant of {child} refused: {exc}",
                               data={"parent": parent, "instance": child, "rule": exc.rule, "error": str(exc),
                                     **alert})
            return ToolOutcome(text=f"regrant was refused: {exc}", is_error=True)
        new = definition.grant
        withdrawn = withdrawn_names(current.definition.grant or Grant(), new)
        unit._regrant_seat = seat
        unit._apply_regrant = lambda: self._apply_grant(unit, child, seat, record, parent)
        await self._record(REGRANT, level=3, actor=child,
                           summary=f"{parent} changed {child}'s grant: {_grant_text(new)}",
                           data={"instance": child, "parent": parent, "grant": new.model_dump(mode="json"),
                                 "sha256": seat.sha256, "withdrawn": withdrawn})
        control = self.context.run_control
        if control is not None:
            control.add_steer(child, f"{parent} changed your grant: {_grant_text(new)}. It applies from your "
                              "next turn's start; work you started keeps running.", sender=parent, kind="notice",
                              # One id per version of the seat's file: a grant given again is told again.
                              msg_id=f"regrant/{child}/{_version_count(seat.path)}")
        return ToolOutcome(text=(f"{child}'s grant is now {_grant_text(new)}. It applies from its next turn's "
                                 "start; work it started keeps running; it was told."))

    def _withdrawn_by_regrant(self, rows: Any) -> None:
        """Replay the ``unit.regrant`` lines (a resume, row K6b): each child's withdrawn tools, by the
        parent that withdrew them, as its last regrants left them."""
        from auto_research.schemas.unit import Grant

        restored: dict[str, dict[str, str]] = {}
        for row in rows:
            data = row.get("data") or {}
            if row.get("event") != REGRANT or not isinstance(data, Mapping):
                continue
            held = restored.setdefault(str(data.get("instance")), {})
            granted = Grant.model_validate(data.get("grant") or {})
            for name in withdrawn_names(granted, Grant()):
                held.pop(name, None)  # what the new grant gives is not withdrawn
            held.update(dict.fromkeys(data.get("withdrawn") or (), str(data.get("parent"))))
        self._restored_withdrawn = restored

    def _spawns(self, instance: str) -> bool:
        """Whether ``instance`` may call ``spawn`` now: its grant lists a definition to spawn and its parent
        has not withdrawn it, so a refusal names ``spawn`` only to a unit that can use it."""
        unit = self.units.get(instance)
        return ("spawn" in channel_tools(getattr(unit, "definition", None))
                and "spawn" not in (getattr(unit, "withdrawn", None) or {}))

    def _not_withdrawn(self, instance: str, tool: str) -> None:
        """Raise :class:`SpawnRefused` (rule ``grant``) when ``instance``'s parent withdrew ``tool``; never for
        ``regrant`` or ``rebrief`` while ``instance`` has children (row 6a X: they follow having children)."""
        if tool in ("regrant", "rebrief") and self.has_children(instance):
            return
        by = getattr(self.units.get(instance), "withdrawn", {}).get(tool)
        if by is not None:
            raise SpawnRefused("grant", f"{tool} was withdrawn by {by}; ask {by} if you need it")

    def _apply_grant(self, unit: Any, instance: str, seat: Any, record: Any, parent: str) -> None:
        """At ``unit``'s turn start after a regrant: the run's table holds its new grant (``record``, as
        ``Run.regrant`` checked it); it runs from its new seat file (``units.wiring.run_on_seat``:
        definition and prompt); the tools the change withdraws are refused, "withdrawn by ``parent``", and
        what it gives is no longer withdrawn; it holds the spawn right its grant gives and the coding
        pipeline its ``author_tools`` names (built on the toolkit's queue when newly granted; dropped
        when withdrawn, its groups having closed with the turn that held them)."""
        from auto_research.sandbox.workspace import run_dir
        from auto_research.schemas.unit import Grant
        from auto_research.units.pipeline import Pipeline
        from auto_research.units.wiring import run_on_seat

        old, new = unit.definition.grant or Grant(), seat.definition.grant or Grant()
        for name in withdrawn_names(new, Grant()):  # what the new grant gives is no longer withdrawn
            unit.withdrawn.pop(name, None)
        unit.withdrawn.update(dict.fromkeys(withdrawn_names(old, new), parent))
        self.run.instances[instance] = record
        run_on_seat(unit, seat)
        default = getattr(unit, "_default_prompt", None)
        rendered = default() if default is not None else None  # its prompt as rendered with its old right
        unit.spawn_right = None
        self._grant(unit, instance)
        if rendered is not None and unit.prompt == rendered:
            unit.prompt = default()  # the channel tools it now holds (rebrief withdrawn or kept)
        target = seat.definition.author_toolkit
        held = unit.__dict__.get("_pipeline")
        if target is None:
            if held is None or not held.groups:
                unit.pipeline = None
        elif held is None or held.target is None or held.target.name != target:
            unit.pipeline = Pipeline(unit, queue=self.run.queue(target), run=self.run,
                                     worktree_base=run_dir(self.context.run_id) / "authoring")

    # -- restart intensity (row 6a A) -------------------------------------------------------------

    def _above(self, instance: str) -> str:
        """Who ``instance`` answers to: its parent's instance, or ``human`` for a starting unit."""
        from auto_research.hitl.router import HUMAN

        record = self.run.instances.get(instance)
        return record.parent if record is not None and record.parent else HUMAN

    def turn_started(self, instance: str, action: Any) -> None:
        """``instance`` started a turn (``Unit._react``, right after its ``unit.turn.start`` line): a fresh
        one (``units.run.fresh_turn``: a brief, a routed turn, a job; never a message resume) begins a new
        piece of work, so its restart window starts empty (main's ruling D1), as ``child_turns`` replays it.
        Every turn start empties the stop warnings it was given (:meth:`stop`: a ``confirm`` holds only in
        the turn its warning was read in)."""
        from auto_research.units.run import fresh_turn

        self._warned.pop(instance, None)  # a stop's warning holds for the turn it was given in (row S1)
        if fresh_turn(action):
            self.child_turns.pop(instance, None)

    def _restart_check(self, parent: str) -> None:
        """Raise :class:`SpawnRefused` (rule :data:`RESTART`) when at least ``Run.restart_failures`` of
        ``parent``'s last ``Run.restart_window`` child turns failed; the failed turns ride on the
        exception (``failed``) for :meth:`_alert`."""
        failed = self.run.restart_refusal(self.child_turns.get(parent, ()))
        if failed is None:
            return
        exc = SpawnRefused(RESTART, restart_refusal_text(failed, self.run.restart_window, self._above(parent)))
        exc.failed = failed
        raise exc

    async def _alert(self, parent: str, tool: str, exc: SpawnRefused) -> dict[str, Any]:
        """For a restart-intensity refusal of ``parent``'s ``tool`` call: its own parent told (an alert in
        a seat's inbox that wakes it; the human by the run's notify), once per newest failed turn (its id
        ``restart/<parent>/<child>/<key>``). Returns what the refusal line records: ``{told, notice,
        delivered}`` (``delivered`` ``earlier`` for an alert sent before; on a human channel that posts nothing,
        ``delivered`` false and ``recorded`` true, then ``earlier``: its ``hitl.notice`` is the one record, row T4);
        ``{}`` for any other rule."""
        from auto_research.hitl.router import HUMAN

        failed = getattr(exc, "failed", None)
        if exc.rule != RESTART or not failed:
            return {}
        above = self._above(parent)
        newest = failed[-1]
        msg_id = f"restart/{parent}/{newest.child}/{newest.key}"
        told: dict[str, Any] = {"told": above, "notice": msg_id}
        router = getattr(self.context, "router", None)
        handler = getattr(router, "human_handler", None) if above == HUMAN else None
        from auto_research.hitl.edge import channel_notify

        # A human channel that posts nothing (a UI-only or terminal run) records the alert for the UI only:
        # nobody is told (ruling 5), and it is recorded once (``recorded``; one record per fault, row T4).
        record_only = above == HUMAN and channel_notify(handler) is None
        if msg_id in self._alerted:
            return {**told, "delivered": False, "recorded": "earlier"} if record_only else {**told, "delivered": "earlier"}
        text = restart_alert_text(parent, tool, failed, self.run.restart_window, human=above == HUMAN)
        if above == HUMAN:
            notify = getattr(handler, "notify", None)
            try:
                if notify is None:
                    raise RuntimeError("the human channel takes no notice")
                result = notify(text)
                if hasattr(result, "__await__"):
                    await result
            except Exception as error:  # noqa: BLE001 — recorded on the refusal line, never the call's fault
                return {**told, "delivered": False, "notice_error": repr(error)}
            if record_only:
                self._alerted.add(msg_id)
                return {**told, "delivered": False, "recorded": True}
        else:
            control = self.context.run_control
            if control is None:
                return {**told, "delivered": False, "notice_error": "the run has no inboxes"}
            control.add_steer(above, text, sender=parent, kind=ALERT, msg_id=msg_id)
            if router is not None and hasattr(router, "wake"):
                router.wake(above, [(parent, ALERT)])
        self._alerted.add(msg_id)
        return {**told, "delivered": True}

    # -- a re-brief (row 6a N) --------------------------------------------------------------------

    async def rebrief(self, parent: str, child: str, brief: str, *, call: str) -> ToolOutcome:
        """Hand ``child``, a direct child of ``parent``, its next brief (module docstring): its next key
        ``brief/<n>``, through the one transport (:meth:`brief`). Refused (answered as an error,
        ``rebrief.refused``) for a unit that is not ``parent``'s child, a child that has stopped or was
        never wired, a child whose current brief has no report yet (user ruling 10), past
        ``Run.max_briefs`` (the spawn's brief counted), and a brief its class's jobs refuse. An overseen
        run's overseer is told (``units.overseer.Overseer.notice``), never asked (user ruling 7)."""
        segment = call_segment(call)
        held = self.children.get(child)
        # Judged first: nothing is awaited between the checks below and the child taking the brief.
        problems = await self._judge_brief(parent, brief) if str(brief or "").strip() else ""
        try:
            if self.closed:
                raise SpawnRefused("stopping", "the run is ending, so no brief is handed")
            self._not_stopped(parent)
            self._not_withdrawn(parent, "rebrief")
            if held is not None and held.parent == parent:
                self._not_stopped(child, by_caller=False, caller=parent)
            self._restart_check(parent)
            if not str(brief or "").strip():
                raise SpawnRefused("brief", "write the child's brief, its whole next task")
            if held is None or held.parent != parent:
                raise SpawnRefused("child", f"{child or '(no child)'} is not a child unit of {parent}; a unit "
                                            "re-briefs only its own children")
            if held.unit is None or held.status == "stopped" or held.task is None or held.task.done():
                raise SpawnRefused("child", f"{child} has ended ({held.status})"
                                            + ("; spawn a new unit for this work" if self._spawns(parent) else ""))
            if held.status in ("starting", "working"):
                raise SpawnRefused("unpaired", f"{child} is still working on its brief {held.key}; its report "
                                               "arrives in your inbox, and wait_for_reply waits for it, then call "
                                               "rebrief again")
            if held.briefs >= self.run.max_briefs:
                raise SpawnRefused("max_briefs", f"{child} has had its {held.briefs} briefs from you, the run's "
                                                 f"cap per child of {self.run.max_briefs}"
                                                 + ("; spawn a new unit for further work" if self._spawns(parent)
                                                    else ""))
        except SpawnRefused as exc:
            alert = await self._alert(parent, "rebrief", exc)
            await self._record(REBRIEF_REFUSED, level=2, actor=parent,
                               summary=f"{parent}'s rebrief of {child} refused: {exc}",
                               data={"parent": parent, "instance": child, "call": segment, "rule": exc.rule,
                                     "error": str(exc), **alert})
            return ToolOutcome(text=f"rebrief was refused: {exc}", is_error=True)
        if problems:
            return await self._refuse_brief("rebrief", parent, child, segment, problems, data={})
        key = brief_key(held.briefs + 1)
        if held.briefs == 0 and held.standing:
            # A starting seat's first brief opens with the one the human wrote for it (main's ruling Q1).
            brief = f"{held.standing.strip()}\n\n{brief}"
        await self.brief(parent, held, brief, key=key, call=segment)
        if self.overseer is not None:
            # The overseer's view of who does what stays current; it reads this at its next review.
            await self.overseer.notice(parent, child, key=key, task_receipt=(held.answers or {}).get("receipt"))
        return ToolOutcome(text=(
            f"{child} took your brief {key} ({key.rsplit('/', 1)[1]} of {self.run.max_briefs}). Its report "
            "arrives in your inbox when it files: call wait_for_reply when you need it before going on."))

    # -- a parent's stop of its subtree (row S1; plan tmp_plan_subtree_stop.md §2) -------------------

    def stopped_by(self, instance: str) -> str | None:
        """The parent whose stop ended ``instance`` (with the units under the child it named), or ``None``."""
        mark = self.stopped.get(instance)
        return mark.by if mark is not None else None

    def _stopped_text(self, instance: str, *, by_caller: bool) -> str:
        mark = self.stopped[instance]
        who = "you were" if by_caller else f"{instance} was"
        under = "" if mark.child == instance else f" with {mark.child}'s subtree"
        return (f"{who} stopped by {mark.by}{under} {_ago(time.monotonic() - mark.at)} ago; "
                + ("its" if not by_caller else "your") + " filed reports stay citable")

    def _not_stopped(self, instance: str, *, by_caller: bool = True, caller: str | None = None) -> None:
        """Raise :class:`SpawnRefused` (rule ``stopped``) when a parent's stop ended ``instance``; to a
        ``caller`` reaching a stopped child, the refusal says what to do instead."""
        if instance in self.stopped:
            text = self._stopped_text(instance, by_caller=by_caller)
            if caller is not None:
                text += ("; spawn a new unit for this work" if self._spawns(caller)
                         else "; carry on with what its filed reports give you")
            raise SpawnRefused("stopped", text)

    def _open_work(self, names: list[str], caller: str) -> dict[str, list[str]]:
        """What each unit of ``names`` (a subtree of ``caller``'s) is doing that a stop would end, by unit,
        each item one line (plan §2.2): its turn on a brief (time on the brief and since its last step), a
        job's answer, a turn a message resumed, a job it asked of a unit outside ``names``, a spawn waiting
        for the overseer, an open coding session."""
        now = time.monotonic()
        monitor = getattr(self.context, "monitor", None)
        control = getattr(self.context, "run_control", None)
        inside = set(names)
        out: dict[str, list[str]] = {}

        def step(name: str) -> str:
            last = getattr(monitor, "last_event_at", lambda _n: None)(name)
            return f", last step {_ago(now - last)} ago" if last is not None else ""

        for name in names:
            items: list[str] = []
            child = self.children.get(name)
            if child is not None and child.status in ("starting", "working"):
                whose = "your" if child.parent == caller else f"{child.parent}'s"
                held = f" for {_ago(now - child.since)}" if child.since is not None else ""
                items.append(f"working on {whose} brief {child.key}{held}{step(name)}" if child.key
                             else f"starting{step(name)}")
            for job in self.jobs.values():
                if job.status != "open":
                    continue
                if job.receiver == name:
                    items.append(f"answering {job.requester}'s job {job.id}{step(name)}")
                elif job.requester == name and job.receiver not in inside:
                    items.append(f"waits on its job {job.id} asked of you" if job.receiver == caller else
                                 f"waits on its job {job.id} asked of {job.receiver}, whose answer turn ends with "
                                 "this stop")
            if control is not None and hasattr(control, "resumes_of") and control.resumes_of(name):
                items.append(f"in a turn a message resumed{step(name)}")
            if name in self._reviewing:
                items.append(f"its spawn of {self._reviewing[name]} waits for the overseer's review")
            pipeline = getattr(self.units.get(name), "__dict__", {}).get("_pipeline")
            for group in getattr(pipeline, "groups", None) or {}:
                items.append(f"its coding session {group} is open")
            if items:
                out[name] = items
        return out

    def _open_links(self, names: list[str]) -> dict[str, str]:
        """The coding groups of ``names`` whose link is open now (row S4: each stops as one node with its
        holder, its own ``unit.stop`` before the holder's), each with the line its ``open`` names."""
        out: dict[str, str] = {}
        for name in names:
            record = self.run.instances.get(name)
            if getattr(record, "kind", "unit") != "group":
                continue
            pipeline = getattr(self.units.get(record.parent), "__dict__", {}).get("_pipeline")
            group = (getattr(pipeline, "groups", None) or {}).get(name)
            if group is not None:
                tool = getattr(group.spec, "proposed_tool_name", "?")
                out[name] = f"its coding link on '{tool}' (brief {getattr(group.brief, 'id', '?')}) is open"
        return out

    def _tasks_of(self, names: list[str]) -> dict[str, list[asyncio.Task]]:
        """The tasks running work of each unit of ``names``: its life task (its brief turns), the answer
        turns of jobs asked of it, the turns a message resumed (``RunControl.resumes_of``), and the answer
        turns of the jobs it asked of units outside ``names`` (ruling 2026-12-03 Q1: cancelled)."""
        control = getattr(self.context, "run_control", None)
        # The task running the stop itself is never one of them (a caller answering a job its child asked).
        me = asyncio.current_task()
        out: dict[str, list[asyncio.Task]] = {}
        for name in names:
            held: list[asyncio.Task] = []
            child = self.children.get(name)
            if child is not None and child.task is not None:
                held.append(child.task)
            held += [j.task for j in self.jobs.values() if j.task is not None and j.status == "open"
                     and (j.receiver == name or j.requester == name)]
            if control is not None and hasattr(control, "resumes_of"):
                held += control.resumes_of(name)
            out[name] = [t for t in dict.fromkeys(held) if not t.done() and t is not me]
        return out

    async def stop(self, parent: str, child: str, *, call: str, confirm: bool = False) -> ToolOutcome:
        """Stop ``child``, a direct child of ``parent``, and every unit under it (row S1; plan
        tmp_plan_subtree_stop.md §2). Refused (answered as an error, ``stop.refused {parent, instance, call,
        rule, error}``) while the run is ending (``stopping``), for a unit that is not the caller's direct
        child (``child``) and for one already stopped (``stopped``, by whom and when); never by restart
        intensity, never reviewed by the overseer.

        A subtree holding open work (:meth:`_open_work`) is stopped only on a ``confirm`` given after a
        warning for that child in the caller's current turn: otherwise nothing is stopped, the warning is
        recorded (``stop.warned {parent, instance, call, open}``) and answered, listing the work. An idle
        subtree stops at once. A unit whose current brief turn's ``turn_end`` the guard accepted is waited
        for first (:meth:`_await_accepted`, SS6 Q1): its report reaches its parent, it stops as a filed unit,
        and the refusals, the subtree and its work are read again. Then, no model called:

        1. **mark** (nothing awaited, its lines through ``record_now``): every instance of the subtree
           (``Run.subtree``, its coding groups included; one an earlier stop ended keeps that stop) stopped,
           its kept turn dropped, so from here no spawn, brief, grant, ask, resume or delivery is made by or
           to it; the open jobs touching it closed; ``unit.stop {instance, by, child, call, key, open}`` for
           each unit and each coding group whose link is open (:meth:`_open_links`; its holder's chain closes
           it, ``units.pipeline.Chain.close``, row S4), leaf to root; the caller's restart window takes one failed child turn (the brief the
           stop answers, else ``stop``; Q4); every task running the subtree's work cancelled
           (:meth:`_tasks_of`), so nothing of it acts after its ``unit.stop``;
        2. in a task of its own the call waits for (:meth:`_finish_stop`, shielded: a cancel of the call
           leaves nothing half done): each job asked of the subtree by a unit outside answered failed once
           (``job.answer``), each the subtree asked closed (``job.stopped {job, by}``); then per unit, leaf
           to root (:meth:`_end_stopped`): its in-flight tool call aborted, its tasks awaited (each bounded by
           ``child_close_timeout_s``; ``spawn.close_timeout``), its processes closed (a spawned child's in its
           own task; a starting seat's by :attr:`seat_closer`), its store keys revoked, its inbox cleared,
           ``unit.end`` "stopped by <parent>"; the overseer told (``overseer.notice`` kind ``stop``);
           ``stop.end {parent, instance, call, steps}`` closes the call, whose answer is its checklist."""
        from auto_research.units.run import STOP_KEY, UNIT_STOP

        segment = call_segment(call)
        held = self.children.get(child)

        async def refused() -> ToolOutcome | None:
            try:
                if self.closed:
                    raise SpawnRefused("stopping", "the run is ending, so its own teardown stops every unit")
                self._not_stopped(parent)
                if held is None or held.parent != parent:
                    raise SpawnRefused("child", f"{child or '(no child)'} is not a child unit of {parent}; a unit "
                                                "stops only its own children")
                self._not_stopped(child, by_caller=False)
            except SpawnRefused as exc:
                await self._record(STOP_REFUSED, level=2, actor=parent,
                                   summary=f"{parent}'s stop of {child} refused: {exc}",
                                   data={"parent": parent, "instance": child, "call": segment, "rule": exc.rule,
                                         "error": str(exc)})
                return ToolOutcome(text=f"stop was refused: {exc}", is_error=True)
            return None

        if (answer := await refused()) is not None:
            return answer
        names = self.run.subtree(child)
        units = [n for n in names if getattr(self.run.instances.get(n), "kind", "unit") == "unit"]
        work = self._open_work(units, parent)
        if work and not (confirm and child in self._warned.get(parent, ())):
            self._warned.setdefault(parent, set()).add(child)
            listed = [f"{name}: {item}" for name in units for item in work.get(name, ())]
            await self._record(STOP_WARNED, level=2, actor=parent,
                               summary=f"{parent} was warned: {child}'s subtree holds open work",
                               data={"parent": parent, "instance": child, "call": segment, "open": listed})
            return ToolOutcome(text=(
                f"{child}'s subtree holds open work:\n" + ";\n".join(f"- {line}" for line in listed) + ".\n"
                "Stopping ends this work; what they filed stays citable. To stop it, call "
                f"stop(child=\"{child}\", confirm=true)."))
        # 0. A unit whose turn's turn_end is accepted has filed (SS6 Q1, main's ruling): its report reaches its
        # parent before it is stopped, so it is never cancelled between its acceptance and its delivery. Time
        # passed, so the refusals, the subtree and its work are read again.
        if await self._await_accepted(units):
            if (answer := await refused()) is not None:
                return answer
            names = self.run.subtree(child)
            units = [n for n in names if getattr(self.run.instances.get(n), "kind", "unit") == "unit"]
            work = self._open_work(units, parent)
        # 1. The mark, its lines and the cancels, written with nothing awaited (``_record_now``), so no other
        # task runs between a unit's mark, its ``unit.stop`` line and the cancel of its work. A unit an earlier
        # stop ended keeps that stop's mark and line (it is not stopped twice).
        names = [n for n in names if n not in self.stopped]
        units = [n for n in units if n in names]
        unpaired = held.key if held.status in ("starting", "working") else None  # the brief the stop answers
        mark = StopMark(by=parent, child=child, call=segment, at=time.monotonic())
        for name in names:
            self.stopped[name] = mark
            record = self.children.get(name)
            if record is not None:
                record.stopped_by, record.status = parent, "stopped"
            # A child still being wired holds its unit before the registry admits it (``_wire``): marked too,
            # so the channel (``SeatRouter``) and the pipeline read the stop on it once it joins.
            unit = self.units.get(name) or getattr(record, "unit", None)
            if unit is not None:
                unit.stopped_by = parent
                if getattr(unit, "_kept_turn", None) is not None:
                    unit._kept_turn = None  # a text resumes nothing of it from here
        answered = [j for j in self.jobs.values() if j.status == "open" and j.receiver in names
                    and j.requester not in names]
        closed = [j for j in self.jobs.values() if j.status == "open" and j.requester in names]
        tasks = self._tasks_of(units)
        for job in (*answered, *closed):
            job.status = "stopped"
        links = self._open_links(names)
        for name in names:
            if name not in units and name not in links:
                continue  # a coding group whose link closed earlier: nothing of it to stop
            record = self.children.get(name)
            self._record_now(UNIT_STOP, level=2, actor=name,
                             summary=f"{name} stopped by {parent}" + ("" if name == child else f" with {child}"),
                             data={"instance": name, "by": parent, "child": child, "call": segment,
                                   # The named child's: the brief the stop answers (None once it filed it,
                                   # so the ledger counts the stop under ``stop`` as this process does, SS6 Q1).
                                   "key": unpaired if name == child else record.key if record is not None else None,
                                   "open": [links[name]] if name in links else list(work.get(name, ()))})
        # One failed turn in the caller's window (Q4): under the brief the stop answers, else ``stop``.
        self.child_turns.setdefault(parent, []).append(ChildTurn(child=child, key=unpaired or STOP_KEY, failed=True))
        for held_tasks in tasks.values():
            for task in held_tasks:
                task.cancel()
        # 2. The rest runs in a task of its own, so a cancel of the call (the run's /stop, the caller's own
        # stop by its parent) leaves no job unanswered and no unit unended; the call waits for it.
        finish = asyncio.ensure_future(self._finish_stop(parent, child, segment, units, tasks, answered, closed))
        control = getattr(self.context, "run_control", None)
        if control is not None:
            control.register_background(finish)
        steps = await asyncio.shield(finish)
        return ToolOutcome(text=self._stop_answer(parent, child, unpaired, units, steps))

    async def _await_accepted(self, units: list[str]) -> list[str]:
        """Wait, bounded by ``runtime_interrupt_timeout_s + child_close_timeout_s`` (past the session driver's
        own interrupt wait), for the delivery of each unit of ``units`` working on a
        brief whose current turn's ``turn_end`` the guard accepted (``Unit.turn_state``; SS6 Q1): on an
        agent runtime the driver awaits the runtime's interrupt after the acceptance, and a stop landing
        there would drop a filed report. Returns the units waited for; one still undelivered at the bound
        is stopped as any working unit is."""
        from auto_research.env import runtime_timeouts

        def accepted(name: str) -> tuple[Any, str] | None:
            """The accepted turn state of ``name``'s current brief turn and that brief's key, when its brief turn
            has started (its record under the key: a turn state left by an earlier turn, a job's or the brief
            before, is not this brief's) and its acceptance is not yet delivered."""
            held = self.children.get(name)
            if held is None or held.status != "working" or not held.key or held.delivered == held.key:
                return None
            unit, state = held.unit, getattr(held.unit, "turn_state", None)
            record = unit.turn_of_key(held.key) if hasattr(unit, "turn_of_key") else None
            if state is None or state.accepted is None or record is None:
                return None
            return state, held.key

        def pending(name: str, state: Any, key: str) -> bool:
            held = self.children.get(name)
            # Until the delivery of that brief: the same turn state, the same brief, not yet delivered.
            return (held is not None and held.key == key and held.delivered != key
                    and getattr(held.unit, "turn_state", None) is state and held.status in ("working", "filed"))

        waited = {n: found for n in units if (found := accepted(n)) is not None}
        if waited:
            loop = asyncio.get_running_loop()
            # Past the driver's own wait for the runtime's interrupt (it ends the turn before the delivery).
            timeouts = runtime_timeouts()
            end = loop.time() + timeouts.interrupt_s + timeouts.child_close_s
            while any(pending(n, *found) for n, found in waited.items()) and loop.time() < end:
                await asyncio.sleep(0.01)
        return list(waited)

    async def _finish_stop(self, parent: str, child: str, segment: str, units: list[str],
                           tasks: Mapping[str, list[asyncio.Task]], answered: list[Job],
                           closed: list[Job]) -> list[list[Any]]:
        """:meth:`stop` after its mark: the jobs answered and closed first (nothing waits on the units'
        ends for them), each unit ended leaf to root (:meth:`_end_stopped`), the overseer told, ``stop.end``.
        Returns the checklist."""
        for job in answered:
            await self._answer_stopped(job, parent)
        for job in closed:
            await self._record(JOB_STOPPED, level=3, actor=job.requester,
                               summary=f"{job.requester}'s job {job.id} of {job.receiver} closed: stopped by {parent}",
                               data={"job": job.id, "by": parent})
        steps = await self._end_stopped(units, tasks, parent)
        for job in closed:  # Q3: the outside receiver's answer turn the stop cancelled ends on the ledger
            if job.receiver not in units:
                await self._end_answer_turn(job, parent)
        if answered or closed:
            steps.append(["jobs closed", True, ", ".join(j.id for j in (*answered, *closed))])
        if self.overseer is not None:
            try:
                await self.overseer.notice(parent, child, kind="stop", stopped=units)
                steps.append(["overseer told", True, ""])
            except Exception as exc:  # noqa: BLE001 — recorded on the call's end; the stop stands
                steps.append(["overseer told", False, f"{type(exc).__name__}: {exc}"[:200]])
        await self._record(STOP_END, level=2, actor=parent, summary=f"{parent} stopped {child} and its subtree",
                           data={"parent": parent, "instance": child, "call": segment, "steps": steps})
        return steps

    async def _end_answer_turn(self, job: Job, by: str) -> bool:
        """The answer turn of ``job`` (asked by a unit ``by``'s stop ended, of a unit outside that subtree)
        that the stop cancelled, ended on the receiver's ledger (``unit.turn.end`` keyed ``job/<id>``,
        outcome ``stopped``, ``by``; main's ruling Q3), so the receiver reads it as finished, also at a
        resume. Nothing when the turn never started or already ended, or while its task still runs.
        Returns whether it wrote the line."""
        from auto_research.units.unit import TURN_END

        unit = self.units.get(job.receiver)
        record = unit.turn_of_key(job.key) if unit is not None and hasattr(unit, "turn_of_key") else None
        if record is None or record.end is not None or (job.task is not None and not job.task.done()):
            return False
        end = {"key": record.key, "turn": record.turn, "action": record.action, "outcome": "stopped",
               "error_type": None, "by": by}
        await unit._turn_line(TURN_END, f"{record.turn} ended (stopped: {by} stopped {job.requester})", end)
        unfinished = unit.unfinished_turn() if hasattr(unit, "unfinished_turn") else None
        if unfinished is not None and unfinished.turn == record.turn:
            unit._clear_unfinished()  # a resume read it as the turn the run stopped in: ended now
        return True

    def _record_now(self, event: str, *, level: int, actor: str, summary: str, data: dict) -> None:
        """A line written before this returns (``RunMonitor.record_now``): what :meth:`stop` writes between
        its mark and its cancels, so nothing else runs between them."""
        monitor = getattr(self.context, "monitor", None)
        if monitor is not None:
            monitor.record_now("run", event, level=level, actor=actor, summary=summary, data=data)

    async def _end_stopped(self, units: list[str], tasks: Mapping[str, list[asyncio.Task]],
                           parent: str) -> list[list[Any]]:
        """:meth:`stop`'s per-unit end over the stopped ``units`` (leaf to root), their cancelled ``tasks``
        awaited (with any turn a message resumed meanwhile); returns the checklist ``[[what, done, detail],
        ...]``, one line per kind of step, ✗ with the units it failed for."""
        from auto_research.env import runtime_timeouts

        control = getattr(self.context, "run_control", None)
        monitor = getattr(self.context, "monitor", None)
        reason = f"stopped by {parent}"
        wait = runtime_timeouts().child_close_s  # one unit's close: its REPL, shell and session
        failed: dict[str, list[str]] = {}
        ended: list[str] = []

        def fail(what: str, name: str, why: str) -> None:
            failed.setdefault(what, []).append(f"{name}: {why}")

        for name in units:
            if control is not None:
                try:
                    await asyncio.wait_for(control.abort(name), timeout=wait)
                except (TimeoutError, asyncio.TimeoutError):
                    fail("tool calls aborted", name, f"the abort took over {wait:.0f} s")
            held = list(tasks.get(name, []))
            if control is not None and hasattr(control, "resumes_of"):
                late = [t for t in control.resumes_of(name) if t not in held]
                for task in late:  # a resume started before its kept turn was dropped
                    task.cancel()
                held += late
            if held:
                _done, pending = await asyncio.wait(held, timeout=wait)
                if pending:
                    fail("turns ended", name, f"still running after {wait:.0f} s")
                    await self._record("spawn.close_timeout", level=2, actor=name,
                                       summary=f"{name} did not close within {wait:.0f} s",
                                       data={"instance": name})
            record = self.run.instances.get(name)
            if record is not None and record.call is None:  # a starting seat: its processes are the run's
                if self.seat_closer is None:
                    fail("processes closed", name, "they close with the run's")
                else:
                    # Its own task, waited for up to the bound: a close runs each of its steps whatever
                    # the one before did, a cancel included, so only a wait bounds it. Past the bound it
                    # goes on as one of the run's background tasks and the checklist says so.
                    closing = asyncio.ensure_future(self.seat_closer(name))
                    closing.add_done_callback(lambda t: t.cancelled() or t.exception())
                    done, _pending = await asyncio.wait({closing}, timeout=wait)
                    if not done:
                        fail("processes closed", name, f"still closing after {wait:.0f} s")
                        await self._record("spawn.close_timeout", level=2, actor=name,
                                           summary=f"{name}'s processes did not close within {wait:.0f} s",
                                           data={"instance": name, "what": "processes"})
                        if control is not None:
                            control.register_background(closing)
                    elif closing.cancelled() or closing.exception() is not None:
                        exc = closing.exception() if not closing.cancelled() else asyncio.CancelledError()
                        fail("processes closed", name, f"{type(exc).__name__}: {exc}"[:200])
            elif name in self._close_failed:
                fail("processes closed", name, "spawn.close_error recorded")
            else:
                life = getattr(self.children.get(name), "task", None)
                if life is not None and not life.done():
                    fail("processes closed", name, f"its task still running after {wait:.0f} s")
            credentials = getattr(control, "credentials", None)
            if credentials is not None:
                try:
                    await asyncio.wait_for(credentials.revoke(name), timeout=wait)
                except Exception as exc:  # noqa: BLE001 — on the checklist; the run's end revokes it again
                    fail("store keys revoked", name, f"{type(exc).__name__}: {exc}"[:200])
            if control is not None:
                control.clear_inbox(name, reason=reason)
            closer = getattr(monitor, "close_instance", None)
            if closer is not None and await closer(name, reason=reason):
                ended.append(name)
        listed = ", ".join(units)
        return [[what, what not in failed, "; ".join(failed.get(what, ())) or listed]
                for what in ("tool calls aborted", "turns ended", "processes closed", "store keys revoked")] + [
            ["inboxes cleared", True, listed],
            # A unit stopped while it was being wired was never opened on the ledger: nothing to end.
            ["ended on the ledger", True, ", ".join(ended) or "none was open"]]

    async def _answer_stopped(self, job: Job, by: str, *, wake: bool = True) -> None:
        """A job asked of a unit ``by``'s stop ended, by a unit outside that subtree: answered failed once
        (kind ``answer``, ``job.answer`` with ``stopped``), the asker woken."""
        asker = self.units.get(job.requester)
        more = ("you may ask another peer, spawn a subagent on this, or go on with what you have"
                if "spawn" in channel_tools(getattr(asker, "definition", None))
                else "you may ask another peer, or go on with what you have")
        who = "you" if job.requester == by else by
        text = f"{job.receiver} was stopped by {who} before it answered job {job.id}; {more}."
        msg_id = f"answer/{job.id}"
        control = self.context.run_control
        if control is not None:
            control.add_steer(job.requester, text, sender=job.receiver, kind="answer", msg_id=msg_id)
        await self._record(JOB_ANSWER, level=3, actor=job.receiver,
                           summary=f"{job.receiver} was stopped before it answered job {job.id}",
                           data={"job": job.id, "to": job.requester, "msg_id": msg_id, "filed": False,
                                 "handles": [], "answers": {"receipt": job.task_receipt, "sha256": job.sha256},
                                 "stopped": by})
        router = self.context.router
        if wake and router is not None and hasattr(router, "wake"):
            router.wake(job.requester, [(job.receiver, "answer")])

    def _stop_answer(self, parent: str, child: str, unpaired: str | None, units: list[str],
                     steps: list[list[Any]]) -> str:
        """What the caller reads once its stop ran (plan §2.6): the checklist, what stays citable, the brief
        the stop answers (``unpaired``: the child's brief it was working on), and its restart window."""
        lines = [f"- {'✓' if done else '✗'} {what}: {detail}" if detail else f"- {'✓' if done else '✗'} {what}"
                 for what, done, detail in steps]
        answered = f" Your brief {unpaired} to {child} is answered by this stop." if unpaired else ""
        window = list(self.child_turns.get(parent, ()))[-self.run.restart_window:]
        failed = sum(1 for t in window if t.failed)
        return (f"Stopped {child} and its subtree ({', '.join(units)}), leaf to root:\n" + "\n".join(lines)
                + f"\nIts filed reports stay citable.{answered} This stop counts toward your restart limit: "
                f"{failed} of your last {self.run.restart_window} child turns ended without a report; spawn and "
                f"rebrief go while fewer than {self.run.restart_failures} did.")

    # -- the one transport of every brief (row 6a N) ---------------------------------------------

    async def brief(self, parent: str, child: Child, text: str, *, key: str, call: str | None = None) -> dict:
        """Hand ``child`` the brief ``text`` under ``key`` (``brief/<n>``) for ``parent``: minted as the
        child's input receipt, recorded (``spawn.task {instance, key, n, task_receipt, sha256, parent,
        definition, source, call}``), the child ``working`` on it, and queued for its life task, which
        runs it as the keyed turn ``key`` (:meth:`_turn`). Returns the stamp its report will carry,
        ``{receipt, sha256}`` (the brief's receipt and version)."""
        receipt = child.unit.mint_brief(text)
        answers = {"receipt": receipt, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}
        n = int(key.rsplit("/", 1)[1])
        # The child holds the brief before anything is awaited, so a second rebrief meanwhile is refused.
        child.status, child.key, child.briefs, child.answers = "working", key, n, answers
        child.since = time.monotonic()
        await self._record("spawn.task", level=3, actor=child.instance,
                           summary=f"{parent} handed {child.instance} ({child.definition}) its brief {key}",
                           data={"instance": child.instance, "key": key, "n": n, "task_receipt": receipt,
                                 "sha256": answers["sha256"], "parent": parent, "definition": child.definition,
                                 "source": child.source, **({"call": call} if call is not None else {})})
        child.queue.put_nowait((text, key))
        return answers

    async def _briefs(self, child: Child) -> None:
        """The child's life after its wiring: each brief it is handed, one keyed turn each, in order, for
        the run's life (a message resumes its kept turn between them)."""
        while True:
            text, key = await child.queue.get()
            await self._turn(child, text, key)

    # -- the child's life, in its own task -------------------------------------------------------

    async def _life(self, child: Child, definition: Any, call: str, brief: str, ready: asyncio.Future) -> None:
        """The child's run task: wired (in this task, over processes of its own), handed its first brief
        (:meth:`brief`), then each brief's turn and report (:meth:`_briefs`) until the run's end, when it
        closes what it started."""
        from auto_research.units.wiring import UnitProcesses

        context = dataclasses.replace(self.context, processes=UnitProcesses(), sandboxes=[])
        try:
            try:
                await self._wire(child, definition, call, context)
                await self.brief(child.parent, child, brief, key=brief_key(1), call=call)
            except Exception as exc:  # noqa: BLE001 — the child's failure to start, answered to its parent
                child.status = "failed"
                await self._record("spawn.failed", level=1, actor=child.instance,
                                   summary=f"{child.instance} ({definition.name}) did not start: {exc!r}",
                                   data={"instance": child.instance, "parent": child.parent, "call": call,
                                         "definition": definition.name, "error": repr(exc)})
                ready.set_result(exc)
                return
            ready.set_result(None)
            await self._briefs(child)
        except asyncio.CancelledError:
            if child.status in ("starting", "working"):
                child.status = "stopped"
            raise
        finally:
            if not ready.done():
                ready.set_result(RuntimeError("the run ended while the child was wired"))
            await self._close_processes(child, context)

    async def _wire(self, child: Child, definition: Any, call: str, context: Any, *, seat: Any = None) -> Any:
        """The child's seat file (``seat``: its file read back on a resume, else written now), unit,
        pointer and source, wiring and ledger opening (on a resume, opened again)."""
        from auto_research.agents.roles import UNIT_CLASSES
        from auto_research.units.seats import SEAT_EVENT, add_seat
        from auto_research.units.wiring import run_on_seat, wire_unit

        cls = UNIT_CLASSES.get(definition.name)
        if cls is None:
            raise ValueError(f"no unit class runs definition {definition.name}")
        if seat is None:
            seat = add_seat(context.run_id, child.instance, definition)
            await self._record(SEAT_EVENT, level=3, actor=child.instance,
                               summary=f"{child.instance}: seat file written ({definition.name}, sha256 {seat.sha256[:12]})",
                               data={"instance": child.instance, "definition": definition.name,
                                     "path": str(seat.path), "sha256": seat.sha256, "how": "spawned"})
        unit = cls(monitor=context.monitor)
        unit.parent_instance, unit.instance_source = child.parent, child.source
        run_on_seat(unit, seat)
        child.unit = unit
        await wire_unit(unit, child.instance, context)
        self._grant(unit, child.instance)
        # A restored child: the tools its parent withdrew by a regrant stay withdrawn (row K6b).
        unit.withdrawn.update(getattr(self, "_restored_withdrawn", {}).get(child.instance, {}))
        self._admit(unit, child.instance)
        opener = getattr(context.monitor, "open_instance", None)
        if opener is not None:
            await opener(child.instance, definition=definition.name, parent=child.parent, call=call,
                         model=seat.definition.model, runtime=runtime_name(unit))
        return unit

    async def _close_processes(self, child: Child, context: Any) -> None:
        """The child's REPL, then its driver, shell, opener and ``/tmp`` (``UnitProcesses``), in the
        task that started them; a fault is recorded, never raised past the teardown."""
        try:
            for sandbox in reversed(context.sandboxes):
                await sandbox.shutdown()
            await context.processes.shutdown()
        except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 — recorded; the teardown goes on
            self._close_failed.add(child.instance)
            await self._record("spawn.close_error", level=2, actor=child.instance,
                               summary=f"{child.instance}'s processes did not close cleanly: {exc!r}",
                               data={"instance": child.instance, "error": repr(exc)})

    async def _turn(self, child: Child, brief: str, key: str) -> None:
        """One brief's turn on the child (``Unit.run_brief`` keyed ``key``: opening with its history seed),
        then its report or recorded failure delivered (:meth:`_deliver`)."""
        from auto_research.harness.loop import UnitTurnFailed

        try:
            # Keyed (R2d), so a resumed run re-issues it and the child's own record answers it.
            report = await child.unit.run_brief(brief, sender=child.parent, key=key)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — the child's recorded failure is its parent's news
            from auto_research.units.runtime import TurnNotResumable

            if child.stopped_by is not None:
                return  # stopped by its parent (row S1): the stop answers the brief
            child.status = "failed"
            if isinstance(exc, TurnNotResumable) or (isinstance(exc, UnitTurnFailed) and exc.account_wide):
                # The account (or a runtime that cannot continue the turn the run stopped in), not
                # the child: a run incident (user ruling 2026-11-23), resumable; nothing reaches the
                # parent as the child's outcome, and its brief stays unpaired (no rebrief follows it).
                child.status = "stopped"
                control = self.context.run_control
                if control is not None:
                    control.fail(exc)
                return
            await self._deliver(child, None, exc, key=key)
        else:
            if child.stopped_by is not None:
                return  # stopped by its parent (row S1): nothing more of it reaches its parent
            child.status = "filed"
            await self._deliver(child, report, None, key=key)

    async def _deliver(self, child: Child, report: Any, failure: BaseException | None, *, key: str,
                       ran: bool = True) -> None:
        """The child's filed report on its brief ``key`` and the receipts it cites, or its failure, into
        its parent's inbox (kind ``report``, id ``report/<child>/<key>``: one report per brief), stamped
        with the brief it answers (``answers``: its receipt and version, user ruling 10), recorded
        (``spawn.report``), the parent woken. A fault while reading the report back is recorded
        (``spawn.failed``) and the parent still told.

        The line's ``turn`` says what the brief's turn did (row 6a A): ``filed`` (a report was filed, its
        delivery's fault included), ``failed`` (the turn ended without one), ``not_run`` (``ran`` false: no
        turn ran on the brief, the run's doing); a turn that ran joins its parent's child turns
        (:attr:`Spawner.child_turns`, its restart intensity).

        Each brief its filed turn hands on (``Unit.filed_briefs``: a ``tool_request``; CLAUDE.md §9.8)
        goes to the parent first, the receiver of
        every brief of a spawned unit: kind ``brief``, which wakes nobody (the report's put after it
        does, so both are shown together), id ``brief/<child>/<key>/<brief id>``, its document and
        version in the text, so a delivery re-issued on a resume puts each once
        (``RunControl.add_steer``'s dedupe). A brief grounds nothing: no handle is admitted for it."""
        from auto_research.harness.loop import safe_str

        if child.instance in self.stopped:
            return  # stopped by its parent (row S1): from its stop's mark on, nothing of it is delivered
        # What its last brief came to, on every delivery path (main's ruling S2-7): read by the oracle.
        child.last_report, child.last_failure = report, failure
        store = getattr(child.unit, "receipts", None)
        turn = TURN_FILED if report is not None else TURN_FAILED if ran else TURN_NOT_RUN
        answers = child.answers if child.key == key else None
        on = f"your brief ({key}" + (f"; {_stamp_text(answers)}" if answers else "") + ")"
        handles: list[str] = []
        text = ""
        segments: list[dict] = []
        if report is not None:
            try:
                from auto_research.agents.roles import _reader_segments, cited_receipts
                from auto_research.provenance.bindings import print_segments

                handles = [h for h in cited_receipts(report, store=store, own_source=child.source)
                           if store is None or store.get(h) is not None]
                # The text as the segments it is printed from (the report in its reader's boxes, as JSON),
                # recorded on the put for the run's view (step 6b, main's ruling 1).
                segments = [{"type": "plain", "text": (f"{child.instance} ({child.definition}) filed its report "
                                                       f"on {on}, status {getattr(report, 'status', None)}:\n")},
                            *_reader_segments(report, store)]
                receive = getattr(self.units.get(child.parent), "receive_child_report", None)
                labels = receive(child.instance, report) if callable(receive) else []
                if labels:
                    segments.append({"type": "plain", "text": (
                        "\nThe figures its report placed, each with the label you place it by in your "
                        "report:\n" + "\n".join(f"- {label}" for label in labels))})
                text = print_segments(segments)
            except Exception as exc:  # noqa: BLE001 — a delivery fault never vanishes
                await self._record("spawn.failed", level=1, actor=child.instance,
                                   summary=f"{child.instance}'s report could not be delivered: {exc!r}",
                                   data={"instance": child.instance, "parent": child.parent, "error": repr(exc)})
                report, failure, handles, segments = None, exc, [], []
        if report is None:
            text = (f"{child.instance} ({child.definition}) ended without a report on {on}. The runtime's "
                    f"record of it:\n{json.dumps(failure_record(failure), ensure_ascii=False, indent=1)}\n"
                    "Weigh its work as missing.")
        msg_id = f"report/{child.instance}/{key}"
        if turn != TURN_NOT_RUN:  # counted before the parent is woken: its next spawn reads it
            self.child_turns.setdefault(child.parent, []).append(
                ChildTurn(child=child.instance, key=key, failed=turn == TURN_FAILED))
        control = self.context.run_control
        briefs = dict(getattr(child.unit, "filed_briefs", None) or {}) if report is not None else {}
        if control is not None:
            # The briefs' puts and the report's put stay adjacent, nothing awaited between them: the
            # parent's next drain shows them in one batch, and a kill between them is covered by the
            # delivery's re-issue under the same ids (the briefs' puts dropped as duplicates).
            for brief_id, brief in briefs.items():
                control.add_steer(
                    child.parent,
                    (f"{child.instance} ({child.definition}) filed its {brief_id} brief with its report "
                     f"(version {brief.sha256[:12]}):\n{brief.document().rstrip()}"),
                    sender=child.instance, kind="brief", msg_id=f"brief/{child.instance}/{key}/{brief_id}")
            # The figures its report placed travel with it: its parent is shown them as images
            # (``guard.channel.Inbox``), their labels in the text.
            control.add_steer(child.parent, text, sender=child.instance, kind="report",
                              handles=tuple(handles), msg_id=msg_id, segments=tuple(segments),
                              figures=tuple(getattr(report, "figures", None) or ()) if report is not None else ())
        await self._record("spawn.report", level=3, actor=child.instance,
                           summary=(f"{child.instance} {'filed its report' if report is not None else 'failed'}"
                                    f" on {key} → {child.parent}"),
                           data={"instance": child.instance, "parent": child.parent, "key": key,
                                 "msg_id": msg_id, "filed": report is not None, "turn": turn, "handles": handles,
                                 "answers": answers,
                                 "briefs": {b: brief.sha256 for b, brief in briefs.items()},
                                 **({"error": repr(failure)} if failure is not None else {})})
        child.delivered = key
        router = self.context.router
        if router is not None and hasattr(router, "wake"):
            router.wake(child.parent, [(child.instance, "report")])

    # -- a job to an existing unit (row RC2) ------------------------------------------------------

    async def ask(self, requester: str, to: str, brief: str, *, call: str, peers: Any = ()) -> ToolOutcome:
        """Ask unit ``to`` a job on ``brief`` for ``requester`` (module docstring): the job's id at once,
        or why it was not sent. ``peers`` is the asker's channel directory."""
        from auto_research.hitl.router import HUMAN

        segment = self._job_segment(requester, call)
        refusal: tuple[str, str] | None = None
        if self.closed:
            refusal = ("stopping", "the run is ending, so no job is sent")
        elif requester in self.stopped:
            refusal = ("stopped", self._stopped_text(requester, by_caller=True))
        elif to in self.stopped:
            refusal = ("stopped", self._stopped_text(to, by_caller=False)
                       + "; ask another unit, or answer from what you have")
        elif to == requester:
            refusal = ("self", "answer it yourself with your own tools")
        elif to == HUMAN:
            refusal = ("human", 'the human answers by message: message(to="human") reaches them')
        elif to == "coder":
            refusal = ("coder", 'the coder is reached with message(to="coder") inside your authoring turn')
        elif to not in self.units or to not in peers:
            units = ", ".join(p for p in peers if p in self.units and p != requester) or "none"
            refusal = ("unknown", f"{to or '(no unit)'} is not a unit you can ask; the units you can ask: {units}")
        elif self._waits_on(to, requester):
            refusal = ("cycle", f"{to} waits on your work, so it cannot answer before you do; message(to=\"{to}\") "
                                "reaches it with a question, or answer from what you have")
        if refusal is not None:
            return await self._refuse_job(requester, to, segment, refusal[0], refusal[1])
        document, task_problems = await self._judge_job(requester, brief)
        if task_problems:
            return await self._refuse_job(requester, to, segment, "brief", task_problems,
                                          head="ask was not sent: fix the job brief and call ask again.\n")
        for name in (requester, to):  # a stop meanwhile (row S1): nothing is awaited from here to the job
            if name in self.stopped:
                return await self._refuse_job(requester, to, segment, "stopped",
                                              self._stopped_text(name, by_caller=name == requester))
        receiver = self.units[to]
        job = Job(id=f"{requester}/{segment}", requester=requester, receiver=to,
                  task_receipt=receiver.mint_brief(document),
                  sha256=hashlib.sha256(document.encode("utf-8")).hexdigest())
        self.jobs[job.id] = job
        await self._record(JOB_TASK, level=3, actor=requester, summary=f"{requester} asked {to} job {job.id}",
                           data={"job": job.id, "from": requester, "to": to, "call": segment, "key": job.key,
                                 "task_receipt": job.task_receipt, "sha256": job.sha256})
        self._start_job(job, document)
        return ToolOutcome(text=(
            f"Asked {to}: job {job.id}. {to} answers it in a turn of its own, after the turn it is in; the "
            "answer arrives in your inbox with the receipts it cites, which you may then cite. Call "
            "wait_for_reply when you need it before going on."))

    def _job_segment(self, requester: str, call: str) -> str:
        base = call_segment(call)
        segment, n = base, 1
        while f"{requester}/{segment}" in self.jobs:
            n += 1
            segment = f"{base}-{n}"
        return segment

    def _in_turn(self, instance: str) -> bool:
        """Whether ``instance`` holds its turn lock now (a fresh turn, a resume, an answer turn): only a
        unit in a turn can wait on another; one whose turn ended takes a job at once."""
        held = getattr(self.units.get(instance), "__dict__", {}).get("_turn_lock")
        return held is not None and held[1].locked()

    def _waits_on(self, start: str, target: str) -> bool:
        """Whether ``start`` waits on ``target`` through the run's waits, followed edge by edge; an edge
        X → Y counts while X is in a turn (:meth:`_in_turn`): an open job (asker → asked), a working
        child (parent → child), and a seat X's message resumed whose resume X waits for
        (``RunControl.resumed_by``: X's ``turn_end`` is held until it ends)."""
        edges: dict[str, set[str]] = {}
        for job in self.jobs.values():
            if job.status == "open":
                edges.setdefault(job.requester, set()).add(job.receiver)
        for child in self.children.values():
            if child.status in ("starting", "working"):
                edges.setdefault(child.parent, set()).add(child.instance)
        control = getattr(self.context, "run_control", None)
        if control is not None:
            for name in self.units:
                edges.setdefault(name, set()).update(control.resumed_by(name))
        edges = {x: ys for x, ys in edges.items() if self._in_turn(x)}
        seen, stack = set(), [start]
        while stack:
            node = stack.pop()
            if node == target:
                return True
            if node not in seen:
                seen.add(node)
                stack.extend(edges.get(node, ()))
        return False

    async def _judge_job(self, requester: str, brief: str) -> tuple[str, str]:
        """The brief as a job's document and, when it cannot be sent, the refusal's lines: its blocks
        parsed (``agents.report_edit.JOB_BLOCKS``), then the ``job`` class's jobs, both stages."""
        from types import SimpleNamespace

        from pydantic import ValidationError

        from auto_research.agents.react import JOB_BRIEF_ID, BriefReport
        from auto_research.agents.report_edit import JOB_BLOCKS, parse
        from auto_research.agents.report_jobs import JOB_CLASS, class_jobs
        from auto_research.guard.jobs import Problem, UnitTurn, arun, grouped, run
        from auto_research.schemas import JobBrief

        values, texts = parse(brief, JOB_BLOCKS)
        for block in JOB_BLOCKS[:2]:
            if not texts and not str(values.get(block.field) or "").strip():
                texts.append(f"# {block.name} is empty: write {block.hint}.")
        report = None
        if not texts:
            try:
                report = BriefReport(id=JOB_BRIEF_ID, value=JobBrief.model_validate(values))
            except ValidationError as exc:
                from auto_research.agents.react import brief_validation_problems

                texts.extend(brief_validation_problems(exc, JOB_BLOCKS))
        problems = [Problem(JOB_CLASS, "parse", t) for t in texts]
        if report is not None:
            unit = self.units.get(requester)
            turn = UnitTurn(report=SimpleNamespace(receipts=getattr(unit, "receipts", None), viewable=None),
                            records=getattr(unit, "store_records", None))
            reports = [(JOB_CLASS, report, class_jobs(JOB_CLASS))]
            problems = run(reports, "write", turn) + await arun(reports, "turn_end", turn)
        if problems:
            return "", "\n".join(grouped(problems))
        return report.document(), ""

    async def _refuse_job(self, requester: str, to: str, segment: str, rule: str, error: str, *,
                          head: str = "ask was not sent: ") -> ToolOutcome:
        await self._record(JOB_REFUSED, level=2, actor=requester,
                           summary=f"{requester}'s ask of {to or '(no unit)'} refused ({rule})",
                           data={"from": requester, "to": to, "call": segment, "rule": rule, "error": error})
        return ToolOutcome(text=f"{head}{error}" + ("" if head.endswith("\n") else "."), is_error=True)

    def _start_job(self, job: Job, brief: str) -> None:
        job.task = asyncio.create_task(self._job_life(job, brief))
        control = self.context.run_control if self.context is not None else None
        if control is not None:
            control.register_background(job.task)  # a net under every teardown; `close` orders it

    async def _job_life(self, job: Job, brief: str) -> None:
        """The job's task: the asked unit's answer turn (``Unit.run_job``, keyed), then the delivery."""
        from auto_research.harness.loop import UnitTurnFailed

        try:
            report = await self.units[job.receiver].run_job(brief, sender=job.requester, job=job.id, key=job.key)
        except asyncio.CancelledError:
            if job.status == "open":
                job.status = "stopped"
            raise
        except Exception as exc:  # noqa: BLE001 — the answer turn's failure is the asker's news
            from auto_research.units.runtime import TurnNotResumable

            if job.status != "open":
                return  # closed by a parent's stop (row S1), which answers it or closes it
            if isinstance(exc, TurnNotResumable) or (isinstance(exc, UnitTurnFailed) and exc.account_wide):
                # A run incident (user ruling 2026-11-23), never this job's outcome: the run stops, and a
                # shell resume re-issues the job.
                job.status = "stopped"
                control = self.context.run_control
                if control is not None:
                    control.fail(exc)
                return
            job.status = "failed"
            await self._answer(job, None, exc)
        else:
            if job.status != "open":
                return  # closed by a parent's stop (row S1), which answers it or closes it
            job.status = "answered"
            await self._answer(job, report, None)

    async def _answer(self, job: Job, report: Any, failure: BaseException | None) -> None:
        """The answer and the receipts it cites, or why none came, into the asker's inbox (kind
        ``answer``, id ``answer/<job>``, dropped when the run recorded it already), ``job.answer``, the
        asker woken."""
        from auto_research.harness.loop import ReactBudgetExhausted, safe_str

        unit = self.units.get(job.receiver)
        store = getattr(unit, "receipts", None)
        answers = {"receipt": job.task_receipt, "sha256": job.sha256}
        on = f"job {job.id} ({_stamp_text(answers)})"
        handles: list[str] = []
        segments: list[dict] = []
        if report is not None:
            try:
                from auto_research.agents.roles import _reader_segments, cited_receipts
                from auto_research.provenance.bindings import print_segments

                handles = [h for h in cited_receipts(report, store=store, own_source=getattr(unit, "source", None))
                           if store is None or store.get(h) is not None]
                # Recorded on the put as its segments, as a child's report is (main's ruling 1).
                head = f"{job.receiver} filed its answer to {on}, status {report.status}:\n"
                segments = [{"type": "plain", "text": head}, *_reader_segments(report, store)]
                text = print_segments(segments)
            except Exception as exc:  # noqa: BLE001 — a delivery fault never vanishes
                report, failure, handles, segments = None, exc, [], []
        if report is None:
            if isinstance(failure, ReactBudgetExhausted):
                text = out_of_turns(job.receiver, self.units.get(job.requester))
            else:
                text = (f"{job.receiver} ended without an answer to {on} ({type(failure).__name__}: "
                        f"{safe_str(failure)[:300]}). Weigh its answer as missing: ask another unit, or "
                        "answer from what you have.")
        msg_id = f"answer/{job.id}"
        control = self.context.run_control
        if control is not None:
            control.add_steer(job.requester, text, sender=job.receiver, kind="answer", handles=tuple(handles),
                              msg_id=msg_id, segments=tuple(segments))
        await self._record(JOB_ANSWER, level=3, actor=job.receiver,
                           summary=f"{job.receiver} {'answered' if report is not None else 'failed'} job {job.id}",
                           data={"job": job.id, "to": job.requester, "msg_id": msg_id, "filed": report is not None,
                                 "handles": handles, "answers": answers,
                                 **({"error": repr(failure)} if failure is not None else {})})
        router = self.context.router
        if router is not None and hasattr(router, "wake"):
            router.wake(job.requester, [(job.receiver, "answer")])

    # -- a resumed run (step 5 R2g; R1 §2 steps 3, 4 and 8) ---------------------------------------

    async def restore(self, rows: Any) -> list[str]:
        """Rebuild the registry from its own events in the run's ledger rows (``monitor.events.
        read_rows``) and wire every child again, dormant; returns the children restored. After the
        starting units (:meth:`start`), before anything runs (R1 §2 steps 3-4, 6 for the children):

        - the run's instance table and count (``Run.restore``: every instance ever created, parents,
          depths, caps), each child's definition from its seat file read against the run's record;
        - each parent's child turns and the restart alerts delivered (row 6a A), from the
          ``spawn.report`` lines and the restart refusals' lines;
        - each child's state from its own lines: its last ``spawn.task`` (its current brief: key, count,
          receipt and version; its receipt source), the ``spawn.report`` of that key (filed or failed on
          it; none: working on it, R2c), ``spawn.failed`` without a brief (it never started); an
          instance whose last end
          is the run's (every ``unit.end`` today) is open again; a child that filed or failed stays so
          (user ruling: an agent's crash is not salvaged);
        - every briefed child wired in its own run task (its seat file read back, class, parent
          pointer, source, ``wire_unit``, its spawn right, opened on the ledger again), dormant: no
          process starts (each starts at the child's first turn). Its turns are read back by the run's
          next step, as every instance's are (``Unit.restore``, R2h: no restore calls another's);
        - every instance a parent's stop ended or is ending (``units.run.stopped_set``, row S5; main's
          ruling Q2) marked stopped (:attr:`stopped`, ``Child.stopped_by``) and never wired: no life
          task, no keys, no processes, nothing opened on the ledger or re-issued; a stopped starting seat
          (which ``graph.runtime.wire_seats`` left unbuilt) gets its table entry and its ``Child`` record
          here, from its seat file; each keeps its address on the channel
          (``SeatRouter.register_stopped``). An open stop is completed by :meth:`complete_stops`.

        Nothing runs until :meth:`resume_children`."""
        from auto_research.units.definitions import definition_of
        from auto_research.units.run import spawned_instances, stopped_set
        from auto_research.units.seats import read_seats, record_path

        rows = list(rows)
        run_id = self.context.run_id
        spawned = spawned_instances(rows)
        stopped = stopped_set(rows)
        self._mark_restored_stops(rows, stopped)
        # Each parent's restart intensity (row 6a A): its child turns and the alerts already delivered.
        self.child_turns = child_turns(rows)
        self._alerted = alerted_notices(rows)
        try:
            held = set(json.loads(record_path(run_id).read_text(encoding="utf-8")))
        except (OSError, ValueError):
            held = set()
        seats = read_seats(run_id, [name for name, _parent, _call in spawned if name in held])
        tasks: dict[str, Mapping[str, Any]] = {}
        reports: dict[str, dict[str, Mapping[str, Any]]] = {}
        failed: set[str] = set()
        self._withdrawn_by_regrant(rows)
        for row in rows:
            event, data = row.get("event"), row.get("data") or {}
            if event == "spawn.task":
                tasks[str(data.get("instance"))] = data
            elif event == "spawn.report":
                reports.setdefault(str(data.get("instance")), {})[str(data.get("key"))] = data
            elif event == "spawn.failed":
                failed.add(str(data.get("instance")))
        definitions = {}
        for name, _parent, _call in spawned:
            if name in seats:
                definitions[name] = seats[name].definition
            else:  # it failed before its seat file was written: counted under its definition's template
                kind = next((str((r.get("data") or {}).get("definition")) for r in rows
                             if r.get("event") == "spawn.failed" and (r.get("data") or {}).get("instance") == name), "")
                from auto_research.schemas.unit import Grant

                definitions[name] = definition_of(kind).model_copy(update={"grant": Grant()})
        # The starting seats a stop ended (never wired, Q2): in the table before their children are.
        starting = {str(r.get("actor")): (r.get("data") or {}) for r in rows if r.get("event") == "unit.spawn"
                    and isinstance(r.get("data"), Mapping) and r["data"].get("parent") and not r["data"].get("call")}
        unwired = [n for n in starting if n in stopped and n not in self.children and n not in self.run.instances]
        for name, seat in read_seats(run_id, unwired).items() if unwired else ():
            parent = str(starting[name]["parent"])
            self.run.start(seat.definition, instance=name, parent=parent)
            source = seat.definition.source or name
            self._sources[source] = name
            self.children[name] = Child(instance=name, parent=parent, definition=seat.definition.name,
                                        source=source, status="stopped", stopped_by=str(stopped[name]["by"]))
        self.run.restore(rows, definitions)
        for child in self.children.values():
            # A starting seat (step 6a row S, registered by ``seat`` before the restore): its brief count,
            # current key and state from its own lines, as a spawned child's are read below.
            task, told = tasks.get(child.instance), reports.get(child.instance, {})
            if task is None:
                continue
            if child.instance in stopped:  # a stopped starting seat: its brief read back, its state kept
                child.key, child.briefs = str(task.get("key")), int(task.get("n") or 1)
                child.answers = {"receipt": task.get("task_receipt"), "sha256": task.get("sha256")}
                continue
            child.key, child.briefs = str(task.get("key")), int(task.get("n") or 1)
            child.answers = {"receipt": task.get("task_receipt"), "sha256": task.get("sha256")}
            delivered = told.get(child.key)
            child.status = (("filed" if delivered.get("filed") else "failed") if delivered is not None
                            else "working")
            child.delivered = child.key if delivered is not None else None
        restored: list[str] = []
        for name, parent, call in spawned:
            task = tasks.get(name)
            told = reports.get(name, {})
            # Its current brief's report; a child never briefed was told failed under brief/1 once.
            delivered = told.get(str(task.get("key"))) if task is not None else next(reversed(told.values()), None)
            status = (("filed" if delivered.get("filed") else "failed") if delivered is not None
                      else "working" if task is not None else "failed" if name in failed else "unbriefed")
            source = str((task or {}).get("source") or "")
            child = Child(instance=name, parent=parent, definition=definitions[name].name, source=source or name,
                          status=status, delivered=str(task.get("key")) if task is not None and delivered else None)
            if task is not None:
                child.key, child.briefs = str(task.get("key")), int(task.get("n") or 1)
                child.answers = {"receipt": task.get("task_receipt"), "sha256": task.get("sha256")}
            self.children[name] = child
            self._sources[child.source] = name
            if name in stopped:  # ended by a parent's stop (Q2): never wired, nothing re-issued
                child.status, child.stopped_by = "stopped", str(stopped[name]["by"])
                continue
            if task is None:
                continue  # never briefed: told to its parent at resume_children, or failed already
            if not source:
                raise ValueError(f"{name}: its spawn.task line names no receipt source; the run cannot resume it")
            ready: asyncio.Future = asyncio.get_running_loop().create_future()
            go = asyncio.Event()
            child.task = asyncio.create_task(self._restored_life(child, seats[name], task, ready, go, call))
            child.go = go
            control = self.context.run_control
            if control is not None:
                control.register_background(child.task)
            failure = await asyncio.shield(ready)
            if failure is not None:
                raise RuntimeError(f"{name} could not be wired again on the resume: {failure!r}") from failure
            restored.append(name)
        for parent in {child.parent for child in self.children.values()}:
            self._regrant_parent(parent)  # a parent whose children were restored after it was wired
        router = getattr(self.context, "router", None)
        if router is not None and hasattr(router, "register_stopped"):
            for name, child in self.children.items():  # their addresses stay; nothing reaches them
                if child.status == "stopped" and child.stopped_by is not None:
                    router.register_stopped(name, child.stopped_by, role=child.definition,
                                            model=seat_model(self.run.instances.get(name)))
        self._restore_jobs(rows)
        if self.overseer is not None:  # its turns and its reviews (units.overseer), dormant
            self.overseer.restore(rows)
        return restored

    def _mark_restored_stops(self, rows: Any, stopped: Mapping[str, Mapping[str, Any]]) -> None:
        """Every instance of ``stopped`` (``units.run.stopped_set``) marked as its stop marked it
        (:attr:`stopped`), when its ``unit.stop`` line was written (now, for one an open stop has yet to
        mark): what the refusals of a spawn, brief, grant, ask or message by or to it read."""
        from datetime import datetime, timezone

        written: dict[str, float] = {}
        for row in rows:
            data = row.get("data") or {}
            if row.get("event") == UNIT_STOP and isinstance(data, Mapping) and data.get("instance"):
                try:
                    stamp = datetime.fromisoformat(str(row.get("created_at")).replace("Z", "+00:00"))
                    ago = (datetime.now(timezone.utc) - stamp).total_seconds()
                except (TypeError, ValueError):
                    continue
                written.setdefault(str(data["instance"]), time.monotonic() - max(0.0, ago))
        for name, stop in stopped.items():
            self.stopped.setdefault(name, StopMark(by=str(stop["by"]), child=str(stop["child"]), call=str(stop["call"]),
                                                   at=written.get(name, time.monotonic())))

    def _restore_jobs(self, rows: Any) -> None:
        """The run's jobs from their lines (row RC2): each ``job.task`` a job, open until its
        ``job.answer`` (the delivery's commit point) closed it; one a parent's stop closed
        (``job.stopped``, row S1) is ``stopped``, and so is one asked by or of a stopped unit that holds
        neither line (row S5: its stop is open; :meth:`complete_stops` answers or closes it). A stopped
        job is never re-issued."""
        answered: dict[str, bool] = {}
        closed: set[str] = set()
        for row in rows:
            data = row.get("data") or {}
            if row.get("event") == JOB_ANSWER:
                answered[str(data.get("job"))] = bool(data.get("filed"))
            elif row.get("event") == JOB_STOPPED:
                closed.add(str(data.get("job")))
        for row in rows:
            data = row.get("data") or {}
            if row.get("event") != JOB_TASK:
                continue
            job_id = str(data.get("job"))
            status = "open" if job_id not in answered else "answered" if answered[job_id] else "failed"
            if status == "open" and (job_id in closed or str(data.get("from")) in self.stopped
                                     or str(data.get("to")) in self.stopped):
                status = "stopped"
            self.jobs[job_id] = Job(id=job_id, requester=str(data.get("from")), receiver=str(data.get("to")),
                                    task_receipt=data.get("task_receipt"), status=status,
                                    sha256=data.get("sha256"))

    async def complete_stops(self, rows: Any) -> list[str]:
        """Complete every stop the run's ledger ``rows`` hold open (``units.run.open_stops``: a kill came
        between its first ``unit.stop`` and its ``stop.end``; row S5), idempotently, writing only the lines
        the ledger lacks, no model called, in a live stop's order: the subtree's missing ``unit.stop``
        lines (``resumed``), leaf to root, every mark before any end, the caller's restart window taking
        the stop's failed turn with the named child's; the jobs (one asked of the subtree from outside
        answered failed once, :meth:`_answer_stopped`; one the subtree asked closed, ``job.stopped``, and
        its outside receiver's cancelled answer turn ended, :meth:`_end_answer_turn`, Q3); each stopped
        holder's open links (``units.pipeline.Pipeline.close_stopped``, its groups ended); each unit's
        inbox cleared; ``unit.end`` "stopped by <parent>" for each, leaf to root; the overseer told;
        ``stop.end`` with its checklist and ``resumed``. Nothing of the subtree was wired (Q2), so no
        process or key is held. Called by the resume sequence after :meth:`restore`, every unit's restore,
        the inboxes and the human's open questions, before ``run.resume``. Returns the children whose
        stop it completed."""
        from auto_research.units.pipeline import LINK_OPEN, Pipeline, open_links
        from auto_research.units.run import ledger_parents, open_stops, stopped_set

        rows = list(rows)
        # Every closed job whose outside receiver's cancelled answer turn never ended (a kill, or a live
        # stop whose wait for that turn ran past its bound): ended now, else the receiver stays busy.
        for row in rows:
            data = row.get("data") or {}
            job = self.jobs.get(str(data.get("job"))) if row.get("event") == JOB_STOPPED else None
            if job is not None and job.receiver not in self.stopped:
                await self._end_answer_turn(job, str(data.get("by")))
        stops = open_stops(rows)
        if not stops:
            return []
        held, parents = stopped_set(rows), ledger_parents(rows)
        marked = {str(d.get("instance")) for r in rows if r.get("event") == UNIT_STOP
                  and isinstance(d := r.get("data") or {}, Mapping)}
        answered = {str((r.get("data") or {}).get("job")) for r in rows if r.get("event") == JOB_ANSWER}
        closed_jobs = {str((r.get("data") or {}).get("job")) for r in rows if r.get("event") == JOB_STOPPED}
        group_ends = {str(r.get("actor")) for r in rows if r.get("event") == "unit.end"}
        groups = {str(d["group"]) for r in rows if r.get("event") == LINK_OPEN
                  and isinstance(d := r.get("data") or {}, Mapping) and d.get("group")}
        reported = {(str(d.get("instance")), str(d.get("key"))) for r in rows if r.get("event") == "spawn.report"
                    and isinstance(d := r.get("data") or {}, Mapping)}
        first: dict[str, int] = {}
        for row in rows:
            data = row.get("data") or {}
            name = (str(row.get("actor")) if row.get("event") == "unit.spawn"
                    else str(data.get("group")) if row.get("event") == LINK_OPEN and isinstance(data, Mapping) else None)
            if name:
                first.setdefault(name, int(row.get("sequence") or 0))
        monitor = getattr(self.context, "monitor", None)
        control = getattr(self.context, "run_control", None)
        done: list[str] = []
        for stop in stops:
            by, child, call = stop["by"], stop["child"], stop["call"]
            reason = f"stopped by {by}"

            def depth(name: str) -> int:
                n = 0
                while name != child and name in parents and n <= len(parents):
                    name, n = parents[name], n + 1
                return n

            names = sorted((n for n, d in held.items() if (d.get("by"), d.get("child"), d.get("call")) == (by, child, call)),
                           key=lambda n: (-depth(n), -first.get(n, 0)))
            holders = {n: open_links(rows, n) for n in names if n not in groups}
            open_groups = {str(link["group"]) for links in holders.values() for link in links}
            units = [n for n in names if n not in groups]
            # 1. The marks the kill cut, leaf to root, before anything else (nothing of a unit after it).
            newly: list[str] = []
            for name in names:
                if name in marked or (name in groups and name not in open_groups):
                    continue
                record = self.children.get(name)
                key = record.key if record is not None else None
                if name == child and key and (name, key) in reported:
                    key = None  # as the live mark writes it: the brief the stop answers, none once filed
                await self._record(UNIT_STOP, level=2, actor=name,
                                   summary=f"{name} stopped by {by}" + ("" if name == child else f" with {child}"),
                                   data={"instance": name, "by": by, "child": child, "call": call, "key": key,
                                         "open": [], "resumed": True})
                newly.append(name)
                if name == child:  # one failed turn in the caller's window (Q4): the brief the stop answers
                    self.child_turns.setdefault(by, []).append(ChildTurn(child=child, key=key or STOP_KEY, failed=True))
            # 2. The jobs: asked of the subtree from outside, answered once; asked by it, closed once.
            jobs: list[str] = []
            for job in list(self.jobs.values()):
                if job.id in answered:
                    continue
                if job.receiver in units and job.requester not in units and job.id not in closed_jobs:
                    # No wake: nothing runs before the run's start; its restart reads the inbox.
                    job.status = "stopped"
                    await self._answer_stopped(job, by, wake=False)
                    answered.add(job.id)
                    jobs.append(job.id)
                elif job.requester in units:
                    job.status = "stopped"
                    if job.id not in closed_jobs:
                        await self._record(JOB_STOPPED, level=3, actor=job.requester,
                                           summary=f"{job.requester}'s job {job.id} of {job.receiver} closed: {reason}",
                                           data={"job": job.id, "by": by})
                        closed_jobs.add(job.id)
                        jobs.append(job.id)
                    if job.receiver not in units:
                        await self._end_answer_turn(job, by)
            # 3. Each stopped holder's open links, each group ended before its holder.
            links: list[str] = []
            for name, opened in holders.items():
                if opened:
                    record = self.children.get(name)
                    links += await Pipeline.close_stopped(
                        rows, by, holder=name, monitor=monitor, run_id=self.context.run_id,
                        source=record.source if record is not None else None)
            for name in names:  # a group whose close ran before the kill, its end cut
                if name in groups and name in marked and name not in group_ends and name not in links:
                    await self._record("unit.end", level=3, actor=name, summary=f"{name} ended: {reason}",
                                       data={"instance": name, "reason": reason})
            # 4. Inboxes cleared and each unit ended on the ledger, leaf to root.
            ended: list[str] = []
            for name in units:
                if control is not None:
                    control.clear_inbox(name, reason=reason)
                closer = getattr(monitor, "close_instance", None)
                if closer is not None and await closer(name, reason=reason):
                    ended.append(name)
            listed = ", ".join(units)
            steps: list[list[Any]] = [
                ["marked", True, ", ".join(newly) or "before the run stopped"],
                ["processes closed", True, "with the process the run stopped in"],
                *([["jobs closed", True, ", ".join(jobs)]] if jobs else []),
                *([["coding links closed", True, ", ".join(links)]] if links else []),
                ["inboxes cleared", True, listed],
                ["ended on the ledger", True, ", ".join(ended) or "before the run stopped"]]
            # 5. The overseer told once, then the stop's end.
            if self.overseer is not None and not any(
                    r.get("event") == "overseer.notice" and (d := r.get("data") or {}).get("kind") == "stop"
                    and d.get("from") == by and d.get("to") == child for r in rows):
                try:
                    await self.overseer.notice(by, child, kind="stop", stopped=units)
                    steps.append(["overseer told", True, ""])
                except Exception as exc:  # noqa: BLE001 — recorded on the stop's end; the stop stands
                    steps.append(["overseer told", False, f"{type(exc).__name__}: {exc}"[:200]])
            await self._record(STOP_END, level=2, actor=by, summary=f"{by} stopped {child} and its subtree (completed "
                                                                       "at the restart)",
                               data={"parent": by, "instance": child, "call": call, "steps": steps, "resumed": True})
            done.append(child)
        return done

    async def resume_children(self) -> None:
        """Start what the restored children left unfinished (R1 §2 step 8; the resume sequence calls it
        after the door's, the drivers' and the channel's restores): each child whose current brief had
        not reported re-issues its turn under that brief's key (its own record answers a turn that
        ended, or its turn goes on in its own id, R2d), and its report reaches its parent once (its
        delivery's id, R2c); a child opened but never briefed is told to its parent as failed. An
        the overseer's reviews the run stopped in are re-issued first (``units.overseer``)."""
        if self.overseer is not None:
            self.overseer.resume()
        for child in list(self.children.values()):
            if child.status == "unbriefed":
                child.status = "failed"
                await self._deliver(child, None, RuntimeError(
                    "the run stopped while it was being started, before it was handed its brief"),
                    key=brief_key(1), ran=False)
            elif child.go is not None:
                child.go.set()
        for job in list(self.jobs.values()):
            if job.status != "open" or job.task is not None:
                continue
            # Re-issued under its key (row RC2): the asked unit's own record answers a turn that ended,
            # or its turn goes on in its own id; the answer reaches the asker once (its inbox id).
            try:
                if job.receiver not in self.units:
                    raise RuntimeError(f"{job.receiver} is not a unit of the resumed run")
                brief = self._brief_of({"task_receipt": job.task_receipt, "instance": job.id})
            except Exception as exc:  # noqa: BLE001 — its asker is told; nobody is left waiting
                job.status = "failed"
                await self._answer(job, None, exc)
                continue
            self._start_job(job, brief)

    async def _restored_life(self, child: Child, seat: Any, task: Mapping[str, Any],
                             ready: asyncio.Future, go: asyncio.Event, call: str) -> None:
        """A restored child's run task: wired again from its seat file (dormant; the run reads its turns
        back, ``Unit.restore``), then, once the run resumes (:meth:`resume_children`), its current brief's
        turn re-issued when it had not reported; then each brief it is handed, as :meth:`_life`."""
        from auto_research.units.wiring import UnitProcesses

        context = dataclasses.replace(self.context, processes=UnitProcesses(), sandboxes=[])
        try:
            try:
                await self._wire(child, seat.definition, call, context, seat=seat)
            except Exception as exc:  # noqa: BLE001 — the resume's failure, raised by `restore`
                ready.set_result(exc)
                return
            ready.set_result(None)
            await go.wait()
            if child.status == "working":
                try:
                    brief = self._brief_of(task)
                except Exception as exc:  # noqa: BLE001 — its parent is told; nobody is left waiting
                    child.status = "failed"
                    await self._deliver(child, None, exc, key=str(child.key), ran=False)
                else:
                    child.queue.put_nowait((brief, str(child.key)))
            await self._briefs(child)
        except asyncio.CancelledError:
            if child.status in ("starting", "working"):
                child.status = "stopped"
            raise
        finally:
            if not ready.done():
                ready.set_result(RuntimeError("the run ended while the child was wired"))
            await self._close_processes(child, context)

    def _brief_of(self, task: Mapping[str, Any]) -> str:
        """The brief a ``spawn.task`` line handed its child, read back from its input receipt's bytes
        (the same text, so the re-issued call's arguments are the recorded ones); raises when they are
        missing or changed since the receipt."""
        from auto_research.provenance import ReceiptStore
        from auto_research.sandbox.workspace import run_dir

        handle = str(task.get("task_receipt") or "")
        read = ReceiptStore.for_run(run_dir(self.context.run_id)).read(handle) if handle else None
        if read is None or read.data is None or read.changed:
            raise RuntimeError(f"{task.get('instance')}: its brief ({handle or 'no receipt'}) cannot be read back "
                               "as it was handed (missing, or its bytes changed since)")
        return read.data.decode("utf-8")

    # -- the run's end ---------------------------------------------------------------------------

    async def close(self) -> None:
        """Shut the spawn door, then cancel and await each child leaf to root (``Run.teardown_order``),
        each closing its processes in its own task before its parent's turn and processes end.
        Idempotent: a child an earlier close already cancelled is awaited again (bounded by
        ``child_close_timeout_s``) and never cancelled twice, which would cut its processes' close short;
        a timeout is recorded once per child. Every open job is cancelled first (row RC2): a cancelled
        answer writes no ``job.answer``, so a resume re-issues it."""
        from auto_research.env import runtime_timeouts

        wait = runtime_timeouts().child_close_s  # one child's close: its REPL, shell and session
        self.closed = True
        jobs = [j.task for j in self.jobs.values() if j.task is not None and not j.task.done()]
        for task in jobs:
            task.cancel()
        if jobs:
            await asyncio.wait(jobs, timeout=wait)
        for job in self.jobs.values():
            if job.status == "open":
                job.status = "stopped"  # cancelled, even before its task first ran
        for name in self.run.teardown_order():
            child = self.children.get(name)
            task = child.task if child is not None else None
            if task is None or task.done():
                continue
            if not task.cancelling():  # one cancel only: a second lands inside the close under way
                task.cancel()
            done, _ = await asyncio.wait({task}, timeout=wait)
            if not done:
                if name not in self._close_timed_out:
                    self._close_timed_out[name] = wait
                    await self._record("spawn.close_timeout", level=2, actor=name,
                                       summary=f"{name} did not close within {wait:g} s",
                                       data={"instance": name})
            elif not task.cancelled() and task.exception() is not None:
                self._close_failed.add(name)
                await self._record("spawn.close_error", level=2, actor=name,
                                   summary=f"{name}'s task ended on {task.exception()!r}",
                                   data={"instance": name, "error": repr(task.exception())})

    def close_problems(self) -> list[str]:
        """The children not closed after the last close (still closing past ``child_close_timeout_s``) or whose
        close failed (``spawn.close_error``), each as ``"<name>: <why>"`` as a parent's stop words them, for the
        run's stop checklist; empty when every child closed (a late close stays on the ledger as its
        ``spawn.close_timeout``)."""
        def running(name: str) -> bool:
            task = getattr(self.children.get(name), "task", None)
            return task is not None and not task.done()

        return [*(f"{name}: still closing after {wait:g} s" for name, wait in self._close_timed_out.items()
                  if running(name) and name not in self._close_failed),
                *(f"{name}: spawn.close_error recorded" for name in sorted(self._close_failed))]

    def teardown_order(self) -> list[str]:
        """The run's leaf-to-root order (``Run.teardown_order``), for the ``unit.end`` lines."""
        return self.run.teardown_order()

    async def _record(self, event: str, *, level: int, actor: str, summary: str, data: dict) -> None:
        monitor = getattr(self.context, "monitor", None)
        if monitor is not None:
            await monitor.record("run", event, level=level, actor=actor, summary=summary, data=data)


__all__ = ["JOB_STOPPED", "STOP_END", "STOP_REFUSED", "STOP_WARNED", "StopMark", "seat_model",
           "failure_reading", "failure_record", "ALERT", "RESTART", "restart_alert_text", "restart_refusal_text", "REGRANT", "REGRANT_REFUSED", "channel_tools", "withdrawn_names", "AskRight", "BRIEF_KEY", "Child", "NAME_MAX", "REBRIEF_REFUSED", "RESERVED_NAMES", "brief_key", "spawn_name", "JOB_ANSWER", "JOB_REFUSED", "JOB_TASK", "Job", "OUT_OF_TURNS", "OUT_OF_TURNS_NO_SPAWN", "out_of_turns",
           "SpawnRight", "Spawner", "call_segment", "child_grant", "grant_problem",
           "ModelChoice", "choosable_members", "default_model", "model_choices", "model_problem"]

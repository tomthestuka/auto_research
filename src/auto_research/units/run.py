"""The run's spawn registry (Phase 3 step 5; CLAUDE.md §9.3.5, §9.7; user rulings 2026-11-22).

:class:`Run` keeps the rules a unit instance is created under and nothing else: it starts no process,
writes no file and opens no ledger line. It holds the run-wide caps (``max_agents``: every instance the
run creates, starting units counted; ``max_depth``: generations, starting units at depth 0), the run's
scope (``units.reach.RunScope``) and one flat table of instances, each pointing at its parent. A caller
asks :meth:`Run.start` for a starting unit and :meth:`Run.spawn` for a child; each returns the
instance's record (:class:`Instance`) or raises :class:`SpawnRefused` naming the rule, and a refused
request leaves the table as it was. A child's instance is the name its parent gave it (row 6a N; the
spawn registry makes it an identifier, ``units.spawn.spawn_name``), one in the run: a name another
instance holds is refused (rule ``name``). Wiring a recorded instance (its seat file, processes,
channel seat, ``unit.spawn`` line) is the caller's, keyed by :attr:`Instance.instance`; a request
repeating an instance already recorded (the same parent, call and name, or the same starting
instance) returns that record.

The rules of a spawn by ``parent`` of ``definition``:

* **grant**: the parent's grant names ``definition`` in its ``spawn`` list (no general-purpose child),
  and the child's own grant (the one its parent set, CLAUDE.md §9.7 Grants) names only definitions and toolkits
  the parent's names (``spawn``, ``author_tools``);
* **caps of the child's grant**: each at most what the parent holds (a grant lowers, never raises);
* **reach**: the child's reach lies within the run's scope, not within its parent's (ruling
  2026-11-22, superseding "monotone down the tree" for reach);
* **max_depth**: the child's generation at most the parent's depth cap;
* **max_agents**: the run's count after it at most the parent's count cap;
* **name**: no other instance of the run holds the child's name.

The run also holds ``max_briefs``, the briefs a parent may hand one child (its spawn's brief and each
re-brief; row 6a N), which the spawn registry counts (``units.spawn.Spawner.rebrief``), and its **restart
intensity** (row 6a A, user ruling 4, 2026-11-30): when at least ``failures`` of a parent's last ``window``
child turns ended without a filed report (:func:`child_turns`, :meth:`Run.restart_refusal`), its next
``spawn`` or ``rebrief`` is refused (rule ``restart_intensity``) and its own parent is told.

A unit's caps are the run's, lowered by its own grant and every ancestor's (a grant is refused above
what its parent holds, so each instance's record carries the lowest).

The run also keeps **one toolkit queue per toolkit** a coding pipeline targets (Phase 3 step 6, row K5;
CLAUDE.md §9.7 Kind B): :meth:`Run.queue` returns the toolkit's ``units.pipeline.ToolkitQueue`` (its credit
pool of ``tool_author_cap`` for the run, the sessions open on it, its landing lock), one object shared
by every holder on that toolkit; :meth:`Run.restore` replays each pool from the ledger's link lines.
Each open kind B group is an instance of the table too (:meth:`Run.open_group`, ``<holder>/<call>``,
kind ``group``): it has a parent and comes down before it (:meth:`teardown_order`), and it is no unit,
so it is not counted against ``max_agents``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from auto_research.schemas.unit import UnitDefinition
from auto_research.units.reach import RunScope, reach_beyond, run_scope

#: The caps a run holds when ``orchestration.yaml`` names none (user ruling 2026-11-18).
DEFAULT_MAX_AGENTS = 20
DEFAULT_MAX_DEPTH = 5
#: A toolkit's author credits for the run when ``orchestration.yaml`` names no ``tool_author_cap``.
DEFAULT_AUTHOR_CAP = 3
#: The briefs a parent may hand one child when ``orchestration.yaml`` names no ``max_briefs`` (user
#: ruling 3, 2026-11-30): its spawn's brief and each re-brief.
DEFAULT_MAX_BRIEFS = 3

#: The restart intensity when ``orchestration.yaml`` names none (user ruling 4, 2026-11-30): a parent at
#: least 3 of whose last 5 child turns failed spawns and re-briefs no more.
DEFAULT_RESTART_FAILURES = 3
DEFAULT_RESTART_WINDOW = 5

#: A call id, starting instance's or child's name: one path segment (an instance's folder is
#: ``runs/<run>/<name>``).
_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]{0,127}$")


class SpawnRefused(Exception):
    """A start or spawn the run refuses; :attr:`rule` names the rule (``grant``, ``reach``,
    ``max_agents``, ``max_depth``, ``name``, ``max_briefs``, ``restart_intensity``) and the message starts
    with it."""

    def __init__(self, rule: str, message: str) -> None:
        super().__init__(f"{rule}: {message}")
        self.rule = rule


@dataclass(frozen=True)
class ChildTurn:
    """One child brief turn's end, as its ``spawn.report`` line holds it (row 6a A): the child, the brief's
    key and whether the turn ended without a filed report (``failed``)."""

    child: str
    key: str
    failed: bool

    def label(self) -> str:
        return f"{self.child} {self.key}"


@dataclass(frozen=True)
class Instance:
    """One instance of the run: its name (a child's: the one its parent gave it), its definition, its
    parent's instance and the call that spawned it (``None`` for a starting unit), its generation, and
    the caps the spawns it makes are held to. ``kind`` is ``unit``, or ``group`` for a kind B group a
    holder's call opened (row K5), which has no definition of its own (``definition`` ``None``)."""

    instance: str
    definition: UnitDefinition | None
    parent: str | None
    call: str | None
    depth: int
    max_agents: int
    max_depth: int
    kind: str = "unit"


def _cap(value: Any, key: str, floor: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < floor:
        raise ValueError(f"{key}: give a whole number of at least {floor}, got {value!r}")
    return value


@dataclass
class Run:
    """The run's spawn registry: caps, scope and the flat instance table (see the module docstring)."""

    max_agents: int
    max_depth: int
    scope: RunScope
    #: Every instance the run has created, by name, in creation order.
    instances: dict[str, Instance] = field(default_factory=dict)
    #: Each toolkit's author credits for the run (``tool_author_cap``, CLAUDE.md §9.7 Kind B).
    author_cap: int = DEFAULT_AUTHOR_CAP
    #: One queue per targeted toolkit, by toolkit name (:meth:`queue`).
    queues: dict[str, Any] = field(default_factory=dict)
    #: The briefs a parent may hand one child (``max_briefs``, row 6a N).
    max_briefs: int = DEFAULT_MAX_BRIEFS
    #: The restart intensity (``restart_intensity``, row 6a A): ``failures`` of a parent's last ``window``
    #: child turns.
    restart_failures: int = DEFAULT_RESTART_FAILURES
    restart_window: int = DEFAULT_RESTART_WINDOW

    def __post_init__(self) -> None:
        _cap(self.max_agents, "max_agents", 1)
        _cap(self.max_depth, "max_depth", 0)
        _cap(self.author_cap, "tool_author_cap", 0)
        _cap(self.max_briefs, "max_briefs", 1)
        restart_intensity({"restart_intensity": {"failures": self.restart_failures, "window": self.restart_window}})

    @classmethod
    def from_config(cls, config: Mapping[str, Any] | None = None) -> "Run":
        """A run under ``config`` (``orchestration.yaml``, default the configured one): its
        ``max_agents``, ``max_depth`` and ``max_briefs`` (defaults :data:`DEFAULT_MAX_AGENTS`,
        :data:`DEFAULT_MAX_DEPTH`, :data:`DEFAULT_MAX_BRIEFS`) and its scope (``units.reach.run_scope``)."""
        from auto_research.env import _orch_config

        config = dict(config) if config is not None else _orch_config()
        failures, window = restart_intensity(config)
        return cls(max_agents=config.get("max_agents", DEFAULT_MAX_AGENTS),
                   max_depth=config.get("max_depth", DEFAULT_MAX_DEPTH), scope=run_scope(config),
                   author_cap=config.get("tool_author_cap", DEFAULT_AUTHOR_CAP),
                   max_briefs=config.get("max_briefs", DEFAULT_MAX_BRIEFS),
                   restart_failures=failures, restart_window=window)

    def restart_refusal(self, turns: Any) -> list[ChildTurn] | None:
        """The failed turns among a parent's last :attr:`restart_window` child turns (``turns``, its
        :class:`ChildTurn` s in ledger order) when they are at least :attr:`restart_failures` (its next
        spawn or re-brief then refused, row 6a A); else ``None``."""
        failed = [t for t in list(turns)[-self.restart_window:] if t.failed]
        return failed if len(failed) >= self.restart_failures else None

    # -- the toolkits' queues (row K5) -----------------------------------------------------------

    def queue(self, toolkit: str) -> Any:
        """The run's queue on ``toolkit`` (``units.pipeline.ToolkitQueue``): made at its first ask with
        :attr:`author_cap` credits, the same object for every holder that targets it."""
        from auto_research.units.pipeline import ToolkitQueue

        held = self.queues.get(toolkit)
        if held is None:
            held = self.queues[toolkit] = ToolkitQueue(toolkit=toolkit, cap=self.author_cap)
        return held

    def open_group(self, holder: str, call: str) -> Instance:
        """Record the kind B group ``<holder>/<call>`` that ``holder``'s call opened (row K5): one
        generation below it, its caps, no definition, not counted against ``max_agents``. A repeat
        returns the record; raises ``ValueError`` for a holder this run does not hold."""
        _segment(call, "call")
        parent = self.instances.get(holder)
        if parent is None:
            raise ValueError(f"{holder}: not an instance of this run")
        name = f"{holder}/{call}"
        held = self.instances.get(name)
        if held is not None:
            if held.kind != "group":
                raise ValueError(f"{name}: already a unit instance of this run")
            return held
        record = Instance(instance=name, definition=None, parent=holder, call=call, depth=parent.depth + 1,
                          max_agents=parent.max_agents, max_depth=parent.max_depth, kind="group")
        self.instances[name] = record
        return record

    def open_member(self, holder: str, instance: str, definition: UnitDefinition, *, call: str) -> Instance:
        """Record ``instance``, a unit serving ``holder``'s coding pipeline (the co-lead of one link,
        ``units.colead``, row C1): one generation below its holder, so a stop of the holder and the
        run's teardown reach it; kind ``member``, counted in no cap (no spawn rule applies: no grant
        names it). A repeat returns the record; raises ``ValueError`` for a holder this run does not hold."""
        _segment(instance, "instance")
        parent = self.instances.get(holder)
        if parent is None:
            raise ValueError(f"{holder}: not an instance of this run")
        held = self.instances.get(instance)
        if held is not None:
            return held
        record = Instance(instance=instance, definition=definition, parent=holder, call=call,
                          depth=parent.depth + 1, max_agents=parent.max_agents, max_depth=parent.max_depth,
                          kind="member")
        self.instances[instance] = record
        return record

    # -- the two requests ---------------------------------------------------------------------

    def start(self, definition: UnitDefinition, *, instance: str, parent: str | None = None) -> Instance:
        """Record ``instance``, a starting unit of ``definition`` (depth 0, counted; ``parent``, the seat
        it reports to in the run's topology, its pointer for the teardown order, step 6a row S). Raises
        :class:`SpawnRefused` when its grant asks for more than the run's caps, its reach lies beyond
        the run's scope or the run's count is spent."""
        _segment(instance, "instance")
        held = self._held(instance, definition)
        if held is not None:
            return held
        self._grant_caps(definition, self.max_agents, self.max_depth, instance)
        self._reach(definition, instance)
        self._count(self.max_agents, instance)
        return self._record(definition, instance, parent=parent, call=None, depth=0,
                            caps=(self.max_agents, self.max_depth))

    def spawn(self, parent: Instance | str, definition: UnitDefinition, *, call: str,
              name: str | None = None) -> Instance:
        """Record the child ``name`` of ``parent`` (its record or name) that its call ``call`` spawns
        from ``definition``. The production spawn (``units.spawn.Spawner.spawn``) always passes the
        name the parent gave; omitted, the name is the call, which serves direct callers of this API.
        Raises :class:`SpawnRefused` naming the rule it breaks (module docstring), ``ValueError`` for a
        parent this run does not hold."""
        parent, name, held = self._spawn_rules(parent, definition, call=call, name=name)
        if held is not None:
            return held
        return self._record(definition, name, parent=parent.instance, call=call, depth=parent.depth + 1,
                            caps=(parent.max_agents, parent.max_depth))

    def check_spawn(self, parent: Instance | str, definition: UnitDefinition, *, call: str,
                    name: str | None = None) -> None:
        """The rules :meth:`spawn` holds a spawn to, checked without recording it: raises
        :class:`SpawnRefused` as :meth:`spawn` would now (the overseer reviews only a hand-out the
        rules let go; ``units.overseer``). The table is unchanged."""
        self._spawn_rules(parent, definition, call=call, name=name)

    def _spawn_rules(self, parent: Instance | str, definition: UnitDefinition, *, call: str,
                     name: str | None = None) -> tuple[Instance, str, Instance | None]:
        """``(parent's record, the child's name, its record when this call already spawned it)``,
        once every rule of a spawn holds (module docstring), else :class:`SpawnRefused`."""
        _segment(call, "call")
        name = call if name is None else name
        _segment(name, "name")
        held_parent = self.instances.get(parent if isinstance(parent, str) else parent.instance)
        if held_parent is None or (not isinstance(parent, str) and held_parent is not parent):
            raise ValueError(f"{parent if isinstance(parent, str) else parent.instance}: not an instance of this run")
        parent = held_parent
        taken = self.instances.get(name)
        if taken is not None and (taken.parent != parent.instance or taken.call != call):
            raise SpawnRefused("name", f"{name} is taken: {holder_text(taken)}; choose another name")
        held = self._held(name, definition)
        if held is not None:
            return parent, name, held
        grant = parent.definition.grant
        if grant is None or not grant.spawn:
            raise SpawnRefused("grant", f"{parent.instance} ({parent.definition.name}) holds no grant to spawn, "
                                        "so it spawns no unit")
        if definition.name not in grant.spawn:
            raise SpawnRefused("grant", f"{parent.instance}'s grant names {', '.join(grant.spawn)}; "
                                        f"{definition.name} is not among them")
        self._within(parent, definition)
        self._grant_caps(definition, parent.max_agents, parent.max_depth, name)
        self._reach(definition, name)
        if parent.depth + 1 > parent.max_depth:
            raise SpawnRefused("max_depth", f"{name} would be generation {parent.depth + 1}, past the cap of "
                                            f"{parent.max_depth} {parent.instance} holds")
        self._count(parent.max_agents, name)
        return parent, name, None

    def regrant(self, parent: str, instance: str, definition: UnitDefinition) -> Instance:
        """Check ``definition`` (the same definition with another grant) for ``instance``, a child of
        ``parent`` (CLAUDE.md §9.7 Grants, row K6b): the new grant lies within the parent's grant and caps, as at
        a spawn. Returns the instance's record under it (its caps again the parent's, lowered by the new
        grant), for the caller to put in :attr:`instances` when the grant applies (the child's next turn
        start); the table is unchanged here. Raises :class:`SpawnRefused` (rule ``grant``) for an
        instance that is not ``parent``'s child unit, or a grant beyond the parent's."""
        held = self.instances.get(instance)
        if held is None or held.kind != "unit" or held.parent != parent:
            raise SpawnRefused("grant", f"{instance} is not a child unit of {parent}; a unit regrants only "
                                        "its own children")
        owner = self.instances[parent]
        self._within(owner, definition)
        self._grant_caps(definition, owner.max_agents, owner.max_depth, instance)
        grant = definition.grant
        max_agents = grant.max_agents if grant is not None and grant.max_agents is not None else owner.max_agents
        max_depth = grant.max_depth if grant is not None and grant.max_depth is not None else owner.max_depth
        return Instance(instance=instance, definition=definition, parent=parent, call=held.call, depth=held.depth,
                        max_agents=max_agents, max_depth=max_depth)

    @staticmethod
    def _within(parent: Instance, definition: UnitDefinition) -> None:
        """The child's allow-list lies within its parent's (CLAUDE.md §9.7 Grants): what it may spawn and the
        toolkits it may author into."""
        from auto_research.schemas.unit import Grant

        grant = parent.definition.grant or Grant()  # a parent holding none grants nothing
        if definition.grant is None:
            return
        for part, allowed in (("spawn", grant.spawn), ("author_tools", grant.author_tools)):
            beyond = [name for name in getattr(definition.grant, part) if name not in allowed]
            if beyond:
                raise SpawnRefused("grant", f"the child's grant.{part} names {', '.join(beyond)}, which "
                                            f"{parent.instance}'s grant does not")

    # -- a resumed run ---------------------------------------------------------------------------

    def restore(self, rows: Any, definitions: Mapping[str, UnitDefinition]) -> list[Instance]:
        """Record again every spawned instance the run's ledger rows (``monitor.events.read_rows``)
        hold (:func:`spawned_instances`), as recorded: parent, depth and the caps it holds as its
        spawn gave them (its parent's, lowered by its own grant), with no rule checked again (R2g
        review: the caps are a live rule at spawn time, and the lines of two parents' spawns may land
        in another order than the spawns were counted; a resume never refuses a run that was valid).
        The count is every instance ever created; an instance opened twice (re-opened by a resume) is
        recorded once. ``definitions``: each spawned instance's definition (its seat's file). The
        starting units are recorded first (:meth:`start`); a child whose parent the run does not hold
        raises ``ValueError``. Reads only its own events (R1 §1, the spawn registry's row); returns the
        instances restored, in order. Each toolkit queue's pool is replayed from its own link lines
        (``ToolkitQueue.replay``, row K5), so a resumed run re-spends no credit."""
        rows = list(rows)
        for name in [*self.queues, *(n for n in queues_named(rows) if n not in self.queues)]:
            self.queue(name).replay(rows)
        restored: list[Instance] = []
        for name, parent_name, call in spawned_instances(rows):
            if name in self.instances:
                continue
            parent = self.instances.get(parent_name)
            if parent is None:
                raise ValueError(f"{name}: its parent {parent_name} is not an instance of this run")
            if name not in definitions:
                raise ValueError(f"{name}: a spawned instance of this run whose definition was not given")
            restored.append(self._record(definitions[name], name, parent=parent.instance,
                                         call=call, depth=parent.depth + 1,
                                         caps=(parent.max_agents, parent.max_depth)))
        return restored

    # -- the order the run comes down in -------------------------------------------------------

    def teardown_order(self) -> list[str]:
        """Every instance, leaf to root (user ruling 2026-11-23: "/stop tears the tree leaf -> root"):
        the spawned instances deepest first (newest first within a generation), so each instance's
        descendants come before it, then the starting units in the order they started. The one order
        every teardown of the run follows (``units.spawn.Spawner.close``, the ``unit.end`` lines)."""
        spawned = [i for i in reversed(self.instances.values()) if i.parent is not None]
        deepest = sorted(spawned, key=lambda i: -i.depth)  # stable: newest first within a depth
        return [i.instance for i in deepest] + [i.instance for i in self.instances.values() if i.parent is None]

    def subtree(self, name: str) -> list[str]:
        """``name`` and every instance under it (its coding groups included), leaf to root: the
        generations under ``name`` deepest first (a starting seat under another counts one below it,
        though both start at depth 0), the run's one order (:meth:`teardown_order`) within a generation;
        ``[]`` for a name the run does not hold. What a parent's stop of ``name`` ends
        (``units.spawn.Spawner.stop``)."""
        if name not in self.instances:
            return []
        below: dict[str, int] = {name: 0}
        grew = True
        while grew:  # parent pointers point up: widen until no instance under the set is left out
            grew = False
            for record in self.instances.values():
                if record.parent in below and record.instance not in below:
                    below[record.instance] = below[record.parent] + 1
                    grew = True
        return sorted((n for n in self.teardown_order() if n in below), key=lambda n: -below[n])

    # -- the rules ----------------------------------------------------------------------------

    def _held(self, name: str, definition: UnitDefinition) -> Instance | None:
        """The record of ``name`` when the run holds it (a repeated request), else ``None``; a repeat
        naming another definition is a caller's error."""
        held = self.instances.get(name)
        if held is not None and held.definition != definition:
            raise ValueError(f"{name}: already an instance of {held.definition.name}, with another definition")
        return held

    @staticmethod
    def _grant_caps(definition: UnitDefinition, max_agents: int, max_depth: int, name: str) -> None:
        grant = definition.grant
        if grant is None:
            return
        for cap, asked, held in (("max_agents", grant.max_agents, max_agents),
                                 ("max_depth", grant.max_depth, max_depth)):
            if asked is not None and asked > held:
                raise SpawnRefused(cap, f"{name}'s grant asks {cap} {asked}, above the {held} it may hold")

    def _reach(self, definition: UnitDefinition, name: str) -> None:
        problems = reach_beyond(definition.reach, self.scope)
        if problems:
            raise SpawnRefused("reach", f"{name} ({definition.name}): " + "; ".join(problems))

    def _count(self, cap: int, name: str) -> None:
        units = sum(1 for i in self.instances.values() if i.kind == "unit")
        if units + 1 > cap:
            raise SpawnRefused("max_agents", f"{name} would be unit {units + 1} of the run, past "
                                             f"the cap of {cap}")

    def _record(self, definition: UnitDefinition, name: str, *, caps: tuple[int, int], **fields: Any) -> Instance:
        """Record ``name``; its caps are ``caps`` (what its spawner holds), lowered by its own grant
        (which :meth:`_grant_caps` held to at most ``caps``)."""
        grant = definition.grant
        max_agents, max_depth = caps
        if grant is not None:
            max_agents = grant.max_agents if grant.max_agents is not None else max_agents
            max_depth = grant.max_depth if grant.max_depth is not None else max_depth
        record = Instance(instance=name, definition=definition, max_agents=max_agents, max_depth=max_depth, **fields)
        self.instances[name] = record
        return record


def spawned_instances(rows: Any) -> list[tuple[str, str, str]]:
    """``(instance, parent, call)`` of every instance the run's spawn registry created, as its ledger
    rows hold them, in creation order: each opened child (``unit.spawn`` with a parent and a call) and each child
    that failed while it was wired (``spawn.failed``, counted as the run counted it), each once."""
    seen: dict[str, tuple[str, str]] = {}
    for row in rows:
        event, data = row.get("event"), row.get("data") or {}
        if event not in ("unit.spawn", "spawn.failed") or not isinstance(data, Mapping) or not data.get("parent"):
            continue
        if event == "unit.spawn" and not data.get("call"):
            continue  # a starting seat under its parent (step 6a row S): the launch's, never the registry's
        if event == "unit.spawn" and str(data.get("definition") or "") == "colead":
            continue  # a pipeline's member (a link's co-lead, row C1): its pipeline reopens it, never the registry
        name = str(data.get("instance") or row.get("actor") or "") if event == "spawn.failed" else str(row.get("actor") or "")
        if name and name not in seen:
            seen[name] = (str(data["parent"]), str(data.get("call") or name))
    return [(name, parent, call) for name, (parent, call) in seen.items()]


def restart_intensity(config: Mapping[str, Any]) -> tuple[int, int]:
    """``(failures, window)`` of ``config``'s ``restart_intensity`` (row 6a A; defaults
    :data:`DEFAULT_RESTART_FAILURES`, :data:`DEFAULT_RESTART_WINDOW`): whole numbers, ``failures`` at
    least 1 and at most ``window``; else ``ValueError`` naming the key."""
    held = config.get("restart_intensity")
    if held is None:
        held = {}
    if not isinstance(held, Mapping) or set(held) - {"failures", "window"}:
        raise ValueError(f"restart_intensity: give {{failures: <n>, window: <w>}}, got {held!r}")
    failures = _cap(held.get("failures", DEFAULT_RESTART_FAILURES), "restart_intensity.failures", 1)
    window = _cap(held.get("window", DEFAULT_RESTART_WINDOW), "restart_intensity.window", 1)
    if failures > window:
        raise ValueError(f"restart_intensity: failures ({failures}) are counted within the window ({window}); "
                         "give failures at most window")
    return failures, window


def check_restart_intensity() -> None:
    """Preflight: the configured ``orchestration.yaml`` ``restart_intensity`` reads (:func:`restart_intensity`)."""
    from auto_research.env import _orch_config

    restart_intensity(_orch_config())


#: A ``spawn.report`` line's ``turn`` (row 6a A): the child's brief turn filed, ended without a filed
#: report, or never ran on the brief (the run's doing: a resume told a never-briefed child failed, a brief
#: no longer read back). A run incident writes no ``spawn.report``.
TURN_FILED, TURN_FAILED, TURN_NOT_RUN = "filed", "failed", "not_run"


#: The turn actions that go on with a parent's current piece of work (row 6a A, main's ruling D1): a
#: message resume and a coding link's authoring turn. Every other turn start (a brief, a routed turn, a
#: job) begins a new piece of work and its restart window afresh.
SAME_WORK_ACTIONS = frozenset({"resume", "drive_authoring"})


def fresh_turn(action: Any) -> bool:
    """Whether a unit turn started with ``action`` begins a new piece of work (:data:`SAME_WORK_ACTIONS`)."""
    return action not in SAME_WORK_ACTIONS


#: A parent's stop of its subtree (``units.spawn.Spawner.stop``): one line per stopped instance, actor the
#: instance, ``{instance, by, child, call, key, open}`` (``child`` the direct child the call named, ``key``
#: the instance's current brief, ``open`` its open work), written leaf to root before anything is cancelled.
UNIT_STOP = "unit.stop"
#: The key a stop counts under when the named child held no brief (row S1, Q4).
STOP_KEY = "stop"


def stopped_instances(rows: Any) -> dict[str, dict[str, Any]]:
    """Every instance a parent's stop ended, from the run's ledger ``rows`` (its :data:`UNIT_STOP` line):
    ``{instance: {by, child, call, key, open, sequence}}``, the first line of each (a stop is never
    undone). What a resumed run reads to keep a stopped unit stopped."""
    out: dict[str, dict[str, Any]] = {}
    for row in sorted(rows, key=lambda r: r.get("sequence") or 0):
        data = row.get("data") or {}
        if row.get("event") != UNIT_STOP or not isinstance(data, Mapping) or not data.get("instance"):
            continue
        out.setdefault(str(data["instance"]), {
            "by": data.get("by"), "child": data.get("child"), "call": data.get("call"), "key": data.get("key"),
            "open": list(data.get("open") or ()), "sequence": row.get("sequence")})
    return out


def open_stops(rows: Any) -> list[dict[str, Any]]:
    """Every stop the run's ledger ``rows`` hold open (row S5): a stop ``{by, child, call}`` one of whose
    :data:`UNIT_STOP` lines names it and no ``stop.end`` (``{parent: by, instance: child, call}``) closes it,
    in ledger order. A run killed between a stop's first mark and its end resumes it
    (``units.spawn.Spawner.complete_stops``)."""
    ordered = sorted(rows, key=lambda r: r.get("sequence") or 0)
    ended = {(str(d.get("parent")), str(d.get("instance")), str(d.get("call"))) for r in ordered
             if r.get("event") == "stop.end" and isinstance(d := r.get("data") or {}, Mapping)}
    out: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in ordered:
        data = row.get("data") or {}
        if row.get("event") != UNIT_STOP or not isinstance(data, Mapping) or not data.get("by"):
            continue
        stop = (str(data.get("by")), str(data.get("child")), str(data.get("call")))
        if stop not in ended:
            out.setdefault(stop, {"by": stop[0], "child": stop[1], "call": stop[2]})
    return list(out.values())


def ledger_parents(rows: Any) -> dict[str, str]:
    """Each instance's parent by the run's ledger ``rows`` alone (no instance table): a ``unit.spawn``
    line's ``parent`` (a starting seat's or a child's) and a coding group's holder (the
    ``pipeline.link.open`` line naming its ``group``). A pipeline's member (a link's co-lead, row C1) is left
    out: its link's close ends it, so a stop completed at a resume never marks or ends it as a unit."""
    from auto_research.units.pipeline import LINK_OPEN

    out: dict[str, str] = {}
    for row in rows:
        data = row.get("data") or {}
        if not isinstance(data, Mapping):
            continue
        if row.get("event") == "unit.spawn" and row.get("actor") and data.get("parent"):
            if str(data.get("definition") or "") == "colead":
                continue
            out.setdefault(str(row["actor"]), str(data["parent"]))
        elif row.get("event") == LINK_OPEN and data.get("group") and row.get("actor"):
            out.setdefault(str(data["group"]), str(row["actor"]))
    return out


def stopped_set(rows: Any) -> dict[str, dict[str, Any]]:
    """Every instance a stop ended or is ending, from the run's ledger ``rows`` alone (row S5; read before
    any wiring, the launch holding no instance table yet): :func:`stopped_instances`, and for each stop
    still open (:func:`open_stops`) every instance under its ``child`` by the ledger's own parent pointers
    (:func:`ledger_parents`), the child included, each ``{by, child, call}``; an instance an earlier stop
    ended keeps that stop's."""
    out = stopped_instances(rows)
    parents = ledger_parents(rows)
    for stop in open_stops(rows):
        below = {stop["child"]}
        grew = True
        while grew:
            grew = False
            for name, parent in parents.items():
                if parent in below and name not in below:
                    below.add(name)
                    grew = True
        for name in below:
            out.setdefault(name, dict(stop))
    return out


def child_turns(rows: Any) -> dict[str, list[ChildTurn]]:
    """Each parent's child turns since its current piece of work began, from the run's ledger ``rows`` in
    ledger sequence (row 6a A): every ``spawn.report`` whose turn ran (``turn`` ``filed`` or ``failed``; a
    line written before the field reads from ``filed``), ``failed`` when it ended without a filed report;
    a parent's stop of a child (the :data:`UNIT_STOP` line of the child its call named) one failed turn
    under the child's current brief, or :data:`STOP_KEY` when it held none (row S1, Q4); a parent's
    ``unit.turn.start`` of a fresh turn (:func:`fresh_turn`) empties its list (main's ruling D1)."""
    out: dict[str, list[ChildTurn]] = {}
    for row in sorted(rows, key=lambda r: r.get("sequence") or 0):
        data = row.get("data") or {}
        if row.get("event") == "unit.turn.start" and isinstance(data, Mapping) and fresh_turn(data.get("action")):
            out.pop(str(row.get("actor")), None)
            continue
        if (row.get("event") == UNIT_STOP and isinstance(data, Mapping) and data.get("by")
                and data.get("instance") and data.get("instance") == data.get("child")):
            out.setdefault(str(data["by"]), []).append(
                ChildTurn(child=str(data["instance"]), key=str(data.get("key") or STOP_KEY), failed=True))
            continue
        if row.get("event") != "spawn.report" or not isinstance(data, Mapping) or not data.get("parent"):
            continue
        turn = data.get("turn") or (TURN_FILED if data.get("filed") else TURN_FAILED)
        if turn == TURN_NOT_RUN:
            continue
        out.setdefault(str(data["parent"]), []).append(
            ChildTurn(child=str(data.get("instance")), key=str(data.get("key")), failed=turn == TURN_FAILED))
    return out


def holder_text(instance: Instance) -> str:
    """Who holds an instance's name, as a refusal names it: a starting unit, a child and its parent, or
    a kind B group and its holder."""
    if instance.kind == "group":
        return f"it is the coding group {instance.instance} of {instance.parent}"
    what = instance.definition.name if instance.definition is not None else "unit"
    if instance.parent is None:
        return f"it is the starting unit {instance.instance} ({what})"
    return f"it is {instance.parent}'s child {instance.instance} ({what})"


def queues_named(rows: Any) -> list[str]:
    """Every toolkit the run's link lines name (``pipeline.link.open``), in first-seen order."""
    from auto_research.units.pipeline import LINK_OPEN

    seen: dict[str, None] = {}
    for row in rows:
        data = row.get("data") or {}
        if row.get("event") == LINK_OPEN and isinstance(data, Mapping) and data.get("toolkit"):
            seen.setdefault(str(data["toolkit"]), None)
    return list(seen)


def _segment(value: Any, what: str) -> None:
    if not isinstance(value, str) or not _SEGMENT.fullmatch(value):
        raise ValueError(f"{what} {value!r}: give one path segment (letters, digits, '_', '.', '-'; at most 128)")


__all__ = ["DEFAULT_AUTHOR_CAP", "DEFAULT_MAX_AGENTS", "DEFAULT_MAX_BRIEFS", "DEFAULT_MAX_DEPTH",
           "DEFAULT_RESTART_FAILURES", "DEFAULT_RESTART_WINDOW", "ChildTurn", "Instance", "Run", "SpawnRefused",
           "SAME_WORK_ACTIONS", "STOP_KEY", "TURN_FAILED", "TURN_FILED", "TURN_NOT_RUN", "UNIT_STOP",
           "check_restart_intensity", "child_turns", "fresh_turn", "holder_text", "ledger_parents", "open_stops",
           "queues_named", "restart_intensity", "spawned_instances", "stopped_instances", "stopped_set"]

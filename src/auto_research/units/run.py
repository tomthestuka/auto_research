"""The run's spawn registry (Phase 3 step 5; CLAUDE.md §9.3.5, §9.7; user rulings 2026-11-22).

:class:`Run` keeps the rules a unit instance is created under and nothing else: it starts no process,
writes no file and opens no ledger line. It holds the run-wide caps (``max_agents``: every instance the
run creates, starting units counted; ``max_depth``: generations, starting units at depth 0), the run's
scope (``units.reach.RunScope``) and one flat table of instances, each pointing at its parent. A caller
asks :meth:`Run.start` for a starting unit and :meth:`Run.spawn` for a child; each returns the
instance's record (:class:`Instance`) or raises :class:`SpawnRefused` naming the rule, and a refused
request leaves the table as it was. Wiring a recorded instance (its seat file, processes, channel seat,
``unit.spawn`` line) is the caller's, keyed by :attr:`Instance.instance`; a request repeating an
instance already recorded (the same parent and call, or the same starting instance) returns that
record, so a caller replaying the run's ``unit.spawn`` lines rebuilds the same table.

The rules of a spawn by ``parent`` of ``definition``:

* **grant**: the parent's definition holds a grant naming ``definition`` (no general-purpose child),
  and the child's own grant names only definitions the parent's names;
* **caps of the child's grant**: each at most what the parent holds (a grant lowers, never raises);
* **reach**: the child's reach lies within the run's scope, not within its parent's (ruling
  2026-11-22, superseding "monotone down the tree" for reach);
* **max_depth**: the child's generation at most the parent's depth cap;
* **max_agents**: the run's count after it at most the parent's count cap.

A unit's caps are the run's, lowered by its own grant and every ancestor's (a grant is refused above
what its parent holds, so each instance's record carries the lowest).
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

#: A call id or starting instance's name: one path segment (an instance's folder is
#: ``runs/<run>/<parent>/<call>``).
_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]{0,127}$")


class SpawnRefused(Exception):
    """A start or spawn the run refuses; :attr:`rule` names the rule (``grant``, ``reach``,
    ``max_agents``, ``max_depth``) and the message starts with it."""

    def __init__(self, rule: str, message: str) -> None:
        super().__init__(f"{rule}: {message}")
        self.rule = rule


@dataclass(frozen=True)
class Instance:
    """One unit instance of the run: its name (``<parent>/<call>`` for a child), its definition, its
    parent's instance and the call that spawned it (``None`` for a starting unit), its generation, and
    the caps the spawns it makes are held to."""

    instance: str
    definition: UnitDefinition
    parent: str | None
    call: str | None
    depth: int
    max_agents: int
    max_depth: int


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

    def __post_init__(self) -> None:
        _cap(self.max_agents, "max_agents", 1)
        _cap(self.max_depth, "max_depth", 0)

    @classmethod
    def from_config(cls, config: Mapping[str, Any] | None = None) -> "Run":
        """A run under ``config`` (``orchestration.yaml``, default the configured one): its
        ``max_agents`` and ``max_depth`` (defaults :data:`DEFAULT_MAX_AGENTS`, :data:`DEFAULT_MAX_DEPTH`)
        and its scope (``units.reach.run_scope``)."""
        from auto_research.env import _orch_config

        config = dict(config) if config is not None else _orch_config()
        return cls(max_agents=config.get("max_agents", DEFAULT_MAX_AGENTS),
                   max_depth=config.get("max_depth", DEFAULT_MAX_DEPTH), scope=run_scope(config))

    # -- the two requests ---------------------------------------------------------------------

    def start(self, definition: UnitDefinition, *, instance: str) -> Instance:
        """Record ``instance``, a starting unit of ``definition`` (depth 0, counted). Raises
        :class:`SpawnRefused` when its grant asks for more than the run's caps, its reach lies beyond
        the run's scope or the run's count is spent."""
        _segment(instance, "instance")
        held = self._held(instance, definition)
        if held is not None:
            return held
        self._grant_caps(definition, self.max_agents, self.max_depth, instance)
        self._reach(definition, instance)
        self._count(self.max_agents, instance)
        return self._record(definition, instance, parent=None, call=None, depth=0,
                            caps=(self.max_agents, self.max_depth))

    def spawn(self, parent: Instance | str, definition: UnitDefinition, *, call: str) -> Instance:
        """Record the child of ``parent`` (its record or name) that its call ``call`` spawns from
        ``definition``, as ``<parent>/<call>``. Raises :class:`SpawnRefused` naming the rule it
        breaks (module docstring), ``ValueError`` for a parent this run does not hold."""
        _segment(call, "call")
        held_parent = self.instances.get(parent if isinstance(parent, str) else parent.instance)
        if held_parent is None or (not isinstance(parent, str) and held_parent is not parent):
            raise ValueError(f"{parent if isinstance(parent, str) else parent.instance}: not an instance of this run")
        parent = held_parent
        name = f"{parent.instance}/{call}"
        held = self._held(name, definition)
        if held is not None:
            return held
        grant = parent.definition.grant
        if grant is None:
            raise SpawnRefused("grant", f"{parent.instance} ({parent.definition.name}) holds no grant, so it spawns "
                                        "no unit")
        if definition.name not in grant.children:
            raise SpawnRefused("grant", f"{parent.instance}'s grant names {', '.join(grant.children)}; "
                                        f"{definition.name} is not among them")
        if definition.grant is not None:
            beyond = [child for child in definition.grant.children if child not in grant.children]
            if beyond:
                raise SpawnRefused("grant", f"{definition.name}'s grant names {', '.join(beyond)}, which "
                                            f"{parent.instance}'s grant does not")
        self._grant_caps(definition, parent.max_agents, parent.max_depth, name)
        self._reach(definition, name)
        if parent.depth + 1 > parent.max_depth:
            raise SpawnRefused("max_depth", f"{name} would be generation {parent.depth + 1}, past the cap of "
                                            f"{parent.max_depth} {parent.instance} holds")
        self._count(parent.max_agents, name)
        return self._record(definition, name, parent=parent.instance, call=call, depth=parent.depth + 1,
                            caps=(parent.max_agents, parent.max_depth))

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
        instances restored, in order."""
        restored: list[Instance] = []
        for name, parent_name in spawned_instances(rows):
            if name in self.instances:
                continue
            parent = self.instances.get(parent_name)
            if parent is None:
                raise ValueError(f"{name}: its parent {parent_name} is not an instance of this run")
            if name not in definitions:
                raise ValueError(f"{name}: a spawned instance of this run whose definition was not given")
            restored.append(self._record(definitions[name], name, parent=parent.instance,
                                         call=name.rsplit("/", 1)[1], depth=parent.depth + 1,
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
        if len(self.instances) + 1 > cap:
            raise SpawnRefused("max_agents", f"{name} would be unit {len(self.instances) + 1} of the run, past "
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


def spawned_instances(rows: Any) -> list[tuple[str, str]]:
    """``(instance, parent)`` of every instance the run's spawn registry created, as its ledger rows
    hold them, in creation order: each opened child (``unit.spawn`` with a parent) and each child that
    failed while it was wired (``spawn.failed``, counted as the run counted it), each once."""
    seen: dict[str, str] = {}
    for row in rows:
        event, data = row.get("event"), row.get("data") or {}
        if event not in ("unit.spawn", "spawn.failed") or not isinstance(data, Mapping) or not data.get("parent"):
            continue
        name = str(data.get("instance") or row.get("actor") or "") if event == "spawn.failed" else str(row.get("actor") or "")
        if name and name not in seen:
            seen[name] = str(data["parent"])
    return list(seen.items())


def _segment(value: Any, what: str) -> None:
    if not isinstance(value, str) or not _SEGMENT.fullmatch(value):
        raise ValueError(f"{what} {value!r}: give one path segment (letters, digits, '_', '.', '-'; at most 128)")


__all__ = ["DEFAULT_MAX_AGENTS", "DEFAULT_MAX_DEPTH", "Instance", "Run", "SpawnRefused", "spawned_instances"]

"""MTA units (Phase 3): one unit, configured per instance by a definition (``config/units/<name>.yaml``).

Step 1 C1: the definitions and their loader. C2: the unit itself (``units.unit``), which the four
graph roles (``agents.roles``) subclass. Step 3 L1a: a unit's reach (``units.reach``), the places its
definition names resolved to folders per instance. Step 5 G1: the run's spawn registry (``units.run``:
grants, caps, the run's scope, the flat instance table); S1: the spawn registry at runtime
(``units.spawn``: the spawn tool's right, a child's seat, wiring, turn and report).
"""

from auto_research.schemas.unit import Grant, ReachSpec, UnitCaps, UnitDefinition
from auto_research.units.definitions import (
    DefinitionError,
    definition_json_schema,
    load_definition,
    load_definitions,
)
from auto_research.units.reach import Reach, RunScope, resolve_reach, run_scope
from auto_research.units.run import Instance, Run, SpawnRefused
from auto_research.units.spawn import SpawnRight, Spawner
from auto_research.units.unit import TurnEnd, TurnTask, Unit, UnitTurn

__all__ = [
    "DefinitionError",
    "Grant",
    "Instance",
    "Reach",
    "ReachSpec",
    "Run",
    "RunScope",
    "SpawnRefused",
    "SpawnRight",
    "Spawner",
    "TurnEnd",
    "TurnTask",
    "Unit",
    "UnitCaps",
    "UnitDefinition",
    "UnitTurn",
    "definition_json_schema",
    "load_definition",
    "load_definitions",
    "resolve_reach",
    "run_scope",
]

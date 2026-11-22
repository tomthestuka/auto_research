"""MTA units (Phase 3): one unit, configured per instance by a definition (``config/units/<name>.yaml``).

Step 1 C1: the definitions and their loader. C2: the unit itself (``units.unit``), which the four
graph roles (``agents.roles``) subclass.
"""

from auto_research.schemas.unit import UnitCaps, UnitDefinition
from auto_research.units.definitions import DefinitionError, definition_json_schema, load_definition, load_definitions
from auto_research.units.unit import TurnEnd, TurnTask, Unit, UnitTurn

__all__ = [
    "DefinitionError",
    "TurnEnd",
    "TurnTask",
    "Unit",
    "UnitCaps",
    "UnitDefinition",
    "UnitTurn",
    "definition_json_schema",
    "load_definition",
    "load_definitions",
]

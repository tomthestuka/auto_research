"""The unit (Phase 3 step 1, C2): ``auto_research.units.unit``.

The four graph roles are thin subclasses of one :class:`~auto_research.units.unit.Unit`, configured
by its definition (``config/units/<name>.yaml``). What is tested here through the module's own entry
points (the roles' turns run through the invariant drivers, which build every seat as
``run_research`` does):

- the import plan holds: each module that closes the cycle ``agents.roles`` ↔ ``units.unit`` ↔
  ``units.definitions`` imports cold in its own process;
- the roles are units, and the bare actors (the co-lead, the status monitor) are not;
- the definition is load-bearing: a turn whose source declares a tool the unit's definition does
  not grant is refused before any model call, and nothing of the turn reaches the ledger;
- a definition that does not load fails at launch: the preflight item ``unit_definitions`` refuses
  it, and so does each seat's wiring seam (``graph.runtime.attach_*``), before any turn.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys

import pytest

from auto_research.agents.roles import (
    AgentRole,
    AnalystColeadAgent,
    AnalystLeadAgent,
    AnalystWorkerAgent,
    LibrarianIOAgent,
    ReviewerAgent,
    StatusMonitorAgent,
)
from auto_research.units import Unit
from auto_research.units.seats import seed
from tests.invariants.drivers import open_run


@pytest.mark.parametrize("module", [
    "auto_research.units", "auto_research.units.unit", "auto_research.agents.roles",
    "auto_research.guard.report", "auto_research.graph.runtime",
])
def test_each_module_of_the_import_cycle_imports_cold(module):
    done = subprocess.run([sys.executable, "-c", f"import {module}"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_the_graph_roles_are_units_and_the_bare_actors_are_not():
    for role in (ReviewerAgent, LibrarianIOAgent, AnalystWorkerAgent, AnalystLeadAgent):
        assert issubclass(role, Unit) and role.definition_name == role.role
    for actor in (AnalystColeadAgent, StatusMonitorAgent):
        assert issubclass(actor, AgentRole) and not issubclass(actor, Unit)


#: Per seat, a tool set its source always declares, and a tool of that set.
_WITHHELD = {"reviewer": ("papers", "read_paper"), "librarian": ("literature", "search_literature"),
             "worker": ("read_file", "read_file"), "lead": ("list_dir", "list_dir")}


@pytest.mark.parametrize("role", sorted(_WITHHELD))
def test_a_tool_the_definition_does_not_grant_is_refused_before_any_model_call(tmp_path, role):
    withheld, tool = _WITHHELD[role]

    async def go():
        async with open_run(tmp_path) as run:
            seat = run.seats[role]
            definition = seat.definition
            # The seat's file, as the runtime writes it (§9.4): the next fresh turn runs on it.
            withheld_from = definition.model_copy(
                update={"tool_sets": tuple(s for s in definition.tool_sets if s != withheld)})
            seat.seat = seed(run.run_id, {seat.seat.instance: withheld_from})[seat.seat.instance]
            return await run.turn(role, [])

    result = asyncio.run(go())

    assert isinstance(result.error, RuntimeError), result.error
    assert "does not grant" in str(result.error) and tool in str(result.error)
    assert result.sent == [] and not result.unit_events("turn_start")


def _config_without(tmp_path, monkeypatch, *, drop: str | None = None, units: bool = True):
    """The repository's configuration copied to ``tmp_path``, ``units/`` left out (``units=False``)
    or one definition dropped, and this process pointed at it."""
    import shutil

    from auto_research.config_paths import CONFIG_DIR_ENV, repo_config_dir

    folder = tmp_path / "config"
    shutil.copytree(repo_config_dir(), folder, ignore=None if units else shutil.ignore_patterns("units"))
    if drop:
        (folder / "units" / f"{drop}.yaml").unlink()
    monkeypatch.setenv(CONFIG_DIR_ENV, str(folder))
    return folder


def test_the_preflight_refuses_a_configuration_whose_definitions_do_not_load(tmp_path, monkeypatch):
    from auto_research.preflight import build_default_preflight
    from auto_research.units import DefinitionError
    from auto_research.units.definitions import check_unit_definitions

    names = build_default_preflight().names()
    assert names.index("toolkit_contract") < names.index("unit_definitions")
    check_unit_definitions()  # the repository's configuration loads
    _config_without(tmp_path / "a", monkeypatch, units=False)
    with pytest.raises(DefinitionError, match="no unit definition"):
        check_unit_definitions()
    _config_without(tmp_path / "b", monkeypatch, drop="analyst_lead")
    with pytest.raises(DefinitionError, match="no definition for analyst_lead"):
        check_unit_definitions()


def _wire(role: str, seat, tmp_path):
    from auto_research.graph import runtime

    if role == "reviewer":
        runtime.attach_reviewer_runtime(seat, run_id="r", toolkit_root=tmp_path)
    elif role == "librarian":
        runtime.attach_librarian_runtime(seat, run_id="r")
    elif role == "lead":
        runtime.attach_lead_runtime(seat, run_id="r", toolkit_root=tmp_path)
    else:
        runtime.attach_worker_runtime([seat], run_id="r", registry=object(), toolkit_root=tmp_path,
                                      mcp_client=runtime.UnitProcesses())


_SEATS = {"reviewer": ReviewerAgent, "librarian": LibrarianIOAgent, "lead": AnalystLeadAgent,
          "worker": AnalystWorkerAgent}


@pytest.mark.parametrize("role", sorted(_SEATS))
def test_a_seat_whose_definition_does_not_load_fails_as_it_is_wired(tmp_path, monkeypatch, role):
    from auto_research.units import DefinitionError

    cls = _SEATS[role]
    seat = cls(model=object(), prompt="p")
    _config_without(tmp_path, monkeypatch, drop=cls.definition_name)
    with pytest.raises(DefinitionError, match=f"{cls.definition_name}.yaml"):
        _wire(role, seat, tmp_path)
    assert "_definition" not in seat.__dict__

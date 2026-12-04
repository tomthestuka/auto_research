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
  it, and so does each seat's wiring (``units.wiring.wire_unit``), before any turn;
- the unit is usable under any orchestrator (ruling 2026-11-22): nothing under ``units/``, ``guard/``
  or ``harness/`` imports the graph (its router, step 6a row S; Phase 3 step 5, W1).
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from auto_research.agents.roles import (
    AgentRole,
    AnalystAgent,
    AnalystAgent,
    LibrarianIOAgent,
    ReviewerAgent,
    StatusMonitorAgent,
)
from auto_research.units import Unit
from auto_research.units.colead import AnalystColeadAgent
from auto_research.units.seats import seed
from tests.invariants.drivers import open_run


@pytest.mark.parametrize("module", [
    "auto_research.units", "auto_research.units.unit", "auto_research.agents.roles",
    "auto_research.guard.report", "auto_research.graph.runtime", "auto_research.units.wiring",
    "auto_research.units.runtimes", "auto_research.units.pipeline",
])
def test_each_module_of_the_import_cycle_imports_cold(module):
    done = subprocess.run([sys.executable, "-c", f"import {module}"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


# ── wiring: a store the definition names is never silently absent (W1 review) ────────────────


class _NoKeys:
    """The run's key issuer (``store.keys.RunKeys``) that issues nothing for the unit."""

    async def issue(self, store, unit, role_class):
        return None


@pytest.mark.parametrize("keys", [None, _NoKeys()], ids=["no-key-issuer", "no-credential"])
def test_a_unit_whose_store_the_run_binds_is_refused_at_wiring_without_its_keys(keys, tmp_path, monkeypatch):
    """`wire_unit` refuses a unit whose definition names a store the run binds when the run holds no
    key issuer or issues it no credential, naming the instance and the store; a run binding no store
    wires it with none (no store, no keys)."""
    from types import SimpleNamespace

    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.units.wiring import RunContext, wire_unit
    from tests.seats import no_call_lead

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    lead = no_call_lead()
    assert dict(lead.definition.reach.stores) == {"db": "producer"}  # a plain analyst's (user ruling Q6)
    run = RunContext(run_id="w1-keys", keys=keys, stores=(SimpleNamespace(name="db"),))
    with pytest.raises(RuntimeError, match=r"analyst_lead: .*names store db in reach\.stores, which the run binds"):
        asyncio.run(wire_unit(lead, "analyst_lead", run))
    unbound = no_call_lead()
    asyncio.run(wire_unit(unbound, "analyst_lead", RunContext(run_id="w1-keys", keys=keys)))
    assert unbound.store_records is None  # no store bound, no keys, no view of its records


# ── import boundary: the unit is usable under any orchestrator (W1) ─────────────────────────

#: The packages that make up the unit (harness, membrane, unit), and the pipeline's packages none of
#: them may import, in any form (a static import, a relative one, a dynamic ``import_module``).
_UNIT_PACKAGES = ("units", "guard", "harness")
_PIPELINE = ("auto_research.graph",)


def _pipeline_imports(path, package: str) -> list[str]:
    """Every import of :data:`_PIPELINE` in ``path`` (a module of ``package``, dotted): ``import x``,
    ``from x import y``, ``from auto_research import graph``, a relative ``from ..graph import y``,
    and a string naming one passed to ``importlib.import_module`` or ``__import__``."""
    import ast

    def pipeline(name: str) -> bool:
        return any(name == p or name.startswith(p + ".") for p in _PIPELINE)

    found: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".")
                base = ".".join(parts[: len(parts) - (node.level - 1)] + ([node.module] if node.module else []))
            names = [base, *(f"{base}.{alias.name}" for alias in node.names)]
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in (
                "import_module", "__import__"):
            names = [arg.value for arg in node.args if isinstance(arg, ast.Constant) and isinstance(arg.value, str)]
        found += [f"{path.name}:{node.lineno}: {name}" for name in names if pipeline(name)]
    return found


def test_the_units_guard_and_harness_never_import_the_pipeline():
    from pathlib import Path

    import auto_research

    root = Path(auto_research.__file__).parent
    breaches: list[str] = []
    # The coding pipeline (kind B, row K4) is the unit's: its module is held to the same boundary.
    assert (root / "units" / "pipeline.py").is_file()
    for package in _UNIT_PACKAGES:
        files = sorted((root / package).rglob("*.py"))
        assert files, f"no modules found under {package}/"
        for path in files:
            dotted = ".".join(("auto_research", *path.relative_to(root).with_suffix("").parts))
            owner = dotted if path.name == "__init__.py" else dotted.rpartition(".")[0]
            breaches += _pipeline_imports(path, owner.removesuffix(".__init__"))
    assert breaches == []


def test_a_unit_wired_and_its_packages_imported_load_no_pipeline(tmp_path):
    """Decoupled at run time, not only in the source: a fresh process that imports the unit's
    packages (``units.wiring``, ``guard``, ``harness``) and wires a reviewer through ``wire_unit``
    (its definition, driver, opener and read-only tools), and a lead with its coding pipeline
    (``units.pipeline``, row K4), holds no ``auto_research.graph`` in ``sys.modules``."""
    import os

    from auto_research.env import RUNTIME_DIR_ENV

    script = (
        "import asyncio, sys\n"
        "import auto_research.units.wiring, auto_research.guard, auto_research.harness\n"
        "from auto_research.agents.roles import ReviewerAgent\n"
        "from auto_research.units.wiring import RunContext, wire_unit\n"
        "from tests.seats import NoCallModel\n"
        "reviewer = ReviewerAgent(model=NoCallModel())\n"
        "run = RunContext(run_id='w1-boundary')\n"
        "asyncio.run(wire_unit(reviewer, 'reviewer', run))\n"
        "assert reviewer.sandbox is not None and reviewer.opener is not None\n"
        "reviewer.opener.close()\n"
        "from auto_research.agents.roles import AnalystAgent\n"
        "from tests.seats import coordinator_definition\n"
        "lead = AnalystAgent(model=NoCallModel())\n"
        "lead.definition = coordinator_definition()\n"
        "asyncio.run(wire_unit(lead, 'analyst_lead', run))\n"
        "assert lead.pipeline is not None and lead.pipeline.extra_tools(True)\n"
        "lead.opener.close()\n"
        "print(sorted(m for m in sys.modules if m.split('.')[:2] == ['auto_research', 'graph']))\n"
    )
    env = {**os.environ, RUNTIME_DIR_ENV: str(tmp_path / "runtime")}
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=env,
                          cwd=Path(__file__).resolve().parents[1])
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().splitlines()[-1] == "[]", done.stdout


def test_the_pipeline_boundary_check_sees_every_way_in(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text(
        "import auto_research.graph.runtime\n"
        "from auto_research.graph import router\n"
        "from auto_research import graph\n"
        "from ...graph import runtime\n"
        "import importlib\n"
        "importlib.import_module('auto_research.graph.router')\n"
        "__import__('auto_research.graph')\n"
        "from auto_research import guard, models\n"
        "from auto_research.graphs import x\n"
    )
    found = [line.split(": ", 1)[1] for line in _pipeline_imports(bad, "auto_research.units.runtimes")]
    assert found == ["auto_research.graph.runtime", "auto_research.graph", "auto_research.graph.router",
                     "auto_research.graph", "auto_research.graph", "auto_research.graph.runtime",
                     "auto_research.graph.router", "auto_research.graph"]


def test_the_graph_roles_are_units_and_the_bare_actors_are_not():
    for role in (ReviewerAgent, LibrarianIOAgent, AnalystAgent):
        assert issubclass(role, Unit) and role.definition_name == role.role
    # The co-lead is a unit since row C1 (a pipeline's member); the status monitor stays a bare actor.
    assert issubclass(AnalystColeadAgent, Unit) and AnalystColeadAgent.definition_name == "colead"
    assert issubclass(StatusMonitorAgent, AgentRole) and not issubclass(StatusMonitorAgent, Unit)


#: Per seat, a tool set its source always declares, and a tool of that set.
_WITHHELD = {"reviewer": ("papers", "read_paper"), "librarian": ("literature", "search_literature"),
             "worker": ("read_file", "read_file"), "lead": ("read_file", "read_file")}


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
    _config_without(tmp_path / "b", monkeypatch, drop="analyst")
    with pytest.raises(DefinitionError, match="no definition for analyst"):
        check_unit_definitions()


_INSTANCES = {"reviewer": "reviewer", "librarian": "librarian_io", "lead": "analyst_lead",
              "worker": "analyst_worker_0"}


def _wire(role: str, seat, tmp_path):
    import asyncio

    from auto_research.units.wiring import RunContext, wire_unit

    asyncio.run(wire_unit(seat, _INSTANCES[role], RunContext(run_id="r")))


_SEATS = {"reviewer": ReviewerAgent, "librarian": LibrarianIOAgent, "lead": AnalystAgent,
          "worker": AnalystAgent}


@pytest.mark.parametrize("role", sorted(_SEATS))
def test_a_seat_whose_definition_does_not_load_fails_as_it_is_wired(tmp_path, monkeypatch, role):
    from auto_research.units import DefinitionError

    cls = _SEATS[role]
    seat = cls(model=object(), prompt="p")
    _config_without(tmp_path, monkeypatch, drop=cls.definition_name)
    with pytest.raises(DefinitionError, match=f"{cls.definition_name}.yaml"):
        _wire(role, seat, tmp_path)
    assert "_definition" not in seat.__dict__


def test_every_team_units_turn_source_holds_its_store_role():
    """Row E1 review F5: each team unit's turn source is built with the store role its definition's
    ``reach.stores`` names (``Unit.execution_source``), so a reader's call of a store-writing tool is
    refused before it runs: the reviewer and the librarian read, every analyst (the coordinator
    included, user ruling Q6) produces."""
    from auto_research.agents.roles import LibrarianIOAgent, ReviewerAgent
    from tests.doubles import FakeStorage, NoCallModel
    from tests.seats import give_backend, no_call_lead

    reviewer = give_backend(ReviewerAgent(model=NoCallModel(), prompt="p"))
    librarian = give_backend(LibrarianIOAgent(sources={}, storage=FakeStorage(), model=NoCallModel()))
    assert reviewer._review_source(None, None).store_roles == {"db": "reader"}
    assert librarian.execution_source().store_roles == {"db": "reader"}
    assert give_backend(no_call_lead()).execution_source().store_roles == {"db": "producer"}

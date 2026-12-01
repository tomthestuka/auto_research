"""A role's wiring has ONE definition, and a probe must use it rather than rebuild it.

**The defect this exists to prevent, measured 2026-09-08.** The seat probe's worker cell built an
`AnalystAgent` by hand and attached no sandbox and no registry. `analyze()` runs its inner
ReAct tool loop only when both are present and otherwise falls back to a plain structured call, so
that cell drove a worker that could not call a tool — and the failure it produced was
*unattributable*: a model that will not drive a loop and a model that was never given one look
identical from outside. The lead cell was wrong more quietly, building a read-only tool loop that
differed from production's by five arguments.

The 2026-08-06 lesson at a new address: a live test below the layer the defects live in measures
its own scaffolding. So one function wires every unit, `units.wiring.wire_unit` (it owns
`readonly_tools_for`, `unit_opener` and the execution backend); `run_research` reaches it through
`wire_seats`; and anything that drives a role outside a full run calls it too (Phase 3 step 5, W1:
the four role seams it replaced are gone).

These checks are static and free. They cannot prove a caller wired a role *correctly*, but they do
prove there is only one place that decides what correct is.
"""

from __future__ import annotations

from tests.seats import coordinator_definition

import ast
from pathlib import Path

import pytest
from tests.seats import no_call_lead

REPO = Path(__file__).resolve().parents[1]
RUNTIME = REPO / "src" / "auto_research" / "graph" / "runtime.py"
WIRING = REPO / "src" / "auto_research" / "units" / "wiring.py"
PROBE = REPO / "tests" / "test_live_seat_probe.py"

#: The constructors whose argument lists decide what a unit can do, and which therefore belong
#: behind a factory rather than being spelled out per caller.
WIRING_CALLS = ("ReadOnlyToolProvider", "PersistentSandbox")

#: The factories that own them, in `units.wiring`.
FACTORIES = ("readonly_tools_for", "_wire_execution")

#: The run path's wiring functions in `graph.runtime`: `run_research` reaches each through
#: `wire_seats` / `prepare_run_environments` (C3), and `tests/invariants/drivers.py` calls the same ones.
RUN_PATH_CALLS = ("wire_seats", "prepare_run_environments", "stamp_run_environments")

#: The role seams `units.wiring.wire_unit` replaced (W1); none may come back.
RETIRED_SEAMS = ("attach_reviewer_runtime", "attach_librarian_runtime", "attach_lead_runtime", "wire_lead",
                 "attach_worker_runtime", "worker_mcp_client")


class _Ended(Exception):
    """The reviewer's turn: the run under test ends there."""


@pytest.mark.slow
def test_run_research_wires_its_seats_through_the_run_path_functions(tmp_path, monkeypatch):
    """Driven, not read: a hermetic `run_research` (no preflight, an empty toolkit) calls each wiring
    function once and `wire_unit` once per seat, through spies that delegate to production, and the
    seats its graph runs are the ones `wire_seats` filled. The lead's read-only tools come from
    `readonly_tools_for` and the worker's backend from `_wire_execution`, never built beside them (the
    reviewer here is a duck-typed fake: identity and channel only)."""
    import asyncio

    from auto_research import run_research
    from auto_research.agents import AnalystAgent
    from auto_research.graph import runtime
    from auto_research.schemas import ResearchRequest
    from auto_research.units import wiring
    from tests.test_react_ceiling import _hermetic_run

    _hermetic_run(tmp_path, monkeypatch)
    calls: dict[str, int] = {}

    def spy(module, name):
        real = getattr(module, name)
        if asyncio.iscoroutinefunction(real):
            async def wrapped(*a, **k):
                calls[name] = calls.get(name, 0) + 1
                return await real(*a, **k)
        else:
            def wrapped(*a, **k):
                calls[name] = calls.get(name, 0) + 1
                return real(*a, **k)
        monkeypatch.setattr(module, name, wrapped)

    for name in (*RUN_PATH_CALLS, "wire_unit"):
        spy(runtime, name)
    for name in FACTORIES:
        spy(wiring, name)
    wired: dict = {}
    real_wire, real_router = runtime.wire_seats, runtime.Router

    async def wire(seats, **kwargs):
        wired["seats"] = await real_wire(seats, **kwargs)
        return wired["seats"]

    def router(**kwargs):
        wired["router"] = kwargs
        return real_router(**kwargs)

    monkeypatch.setattr(runtime, "wire_seats", wire)
    monkeypatch.setattr(runtime, "Router", router)

    class _Model:
        provider, model = "openai", "stand-in"

    class Reviewer:
        last_receipts: dict = {}

        async def route_turn(self, request, **_):
            wired["reviewed_by"] = self
            raise _Ended

    class Never:
        last_receipts: dict = {}

        async def run_brief(self, brief, **_):
            raise AssertionError("never briefed")

    async def no_start(self):  # the REPL is outside this test; its wiring is what is checked
        return None

    monkeypatch.setattr("auto_research.sandbox.persistent.PersistentSandbox.start", no_start)
    from tests.seats import stand_in, worker_topology

    stand_in(monkeypatch, reviewer=Reviewer(), librarian_io=Never(), analyst_lead=no_call_lead(),
             analyst_worker_0=AnalystAgent(model=_Model(), prompt="w"))
    with pytest.raises(_Ended):
        asyncio.run(asyncio.wait_for(run_research(
            ResearchRequest(question="q"), topology=worker_topology(1, keep_models=True),
            monitor_jsonl=tmp_path / "monitor.jsonl", report_formats=[],
        ), timeout=60))

    assert {name: calls.get(name, 0) for name in RUN_PATH_CALLS} == dict.fromkeys(RUN_PATH_CALLS, 1)
    assert calls.get("wire_unit", 0) == 4  # the reviewer, the librarian, the lead, the worker
    assert calls.get("readonly_tools_for", 0) == 1  # the lead's (the reviewer is a fake)
    assert calls.get("_wire_execution", 0) == 1  # the worker's
    seats, router = wired["seats"], wired["router"]
    # The router runs the seats wire_seats filled: its root the topology's root.
    assert wired["reviewed_by"] is seats.root is seats.units["reviewer"] is router["root"]


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _enclosing_functions(tree: ast.Module) -> dict[int, str]:
    """Line number -> the name of the innermost function that contains it."""
    owner: dict[int, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for line in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                owner[line] = node.name
    return owner


def _calls_to(tree: ast.Module, names: tuple[str, ...]) -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = (
            func.id
            if isinstance(func, ast.Name)
            else func.attr if isinstance(func, ast.Attribute) else None
        )
        if name in names:
            found.append((name, node.lineno))
    return found


def _defined(path: Path) -> set[str]:
    return {node.name for node in _tree(path).body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


def test_the_factories_exist_and_are_exported():
    defined = _defined(WIRING)
    for factory in (*FACTORIES, "wire_unit"):
        assert factory in defined, f"{factory} is not defined at module level in units/wiring.py"


@pytest.mark.parametrize("call,factory", list(zip(WIRING_CALLS, FACTORIES, strict=True)))
def test_the_wiring_is_constructed_only_inside_its_factory(call, factory):
    """One definition. A second construction is a second answer to the same question, and the two
    drift silently because both look right in isolation. The run path (`graph/runtime.py`) builds
    neither: it wires each seat through `wire_unit`."""
    tree = _tree(WIRING)
    owners = _enclosing_functions(tree)
    outside = [
        (name, line, owners.get(line, "<module>"))
        for name, line in _calls_to(tree, (call,))
        if owners.get(line) != factory
    ]
    assert not outside, (
        f"{call} is constructed outside {factory} in units/wiring.py: {outside}. Route it through the "
        f"factory so the run path and anything probing it wire the unit the same way."
    )
    assert not _calls_to(_tree(RUNTIME), (call,)), f"graph/runtime.py constructs {call} itself"


def test_the_seat_probe_does_not_hand_roll_a_role_loop():
    """The probe gates a paid batch, so its wiring may not be its own.

    Scoped to the probe rather than to every live test: six older live tests still construct a
    `ReadOnlyToolProvider` directly, and two of them back published measurements, so changing what
    they build would change what those numbers mean. They are recorded as a known gap rather than
    silently rewritten.
    """
    tree = _tree(PROBE)
    hand_rolled = _calls_to(tree, WIRING_CALLS)
    assert not hand_rolled, (
        f"the seat probe builds role wiring itself at {hand_rolled}; call the runtime factories"
    )


def test_the_seat_probe_uses_the_factories_it_should():
    """The probe's worker runs on production's run path (the team harness, `tests/live_team.py`:
    `wire_seats`, whose `wire_unit` builds the worker's backend through `_wire_execution`), never wired
    by hand (step 6a row LV2)."""
    tree = _tree(PROBE)
    assert {name for name, _ in _calls_to(tree, ("drive",))} == {"drive"}, "the seat probe never runs live_team.drive"
    assert not _calls_to(tree, ("wire_unit", "wire_seats", "attach_channel")), "the seat probe wires a seat itself"


def test_the_lead_and_reviewer_loops_differ_the_way_production_says():
    """The two read-only loops are not interchangeable, and the difference is the point.

    The lead investigates toolkit source and the stores' catalogs; the reviewer is the paper
    surface. A probe that gave the lead the reviewer's loop would measure a role the pipeline does
    not have, and nothing would fail. Both are offered the same login; only the lead declares it.
    """
    from auto_research.store.keys import Credentials
    from auto_research.units.definitions import definition_of
    from auto_research.units.wiring import readonly_tools_for

    login = {"db": Credentials(store="db", unit="analyst_lead", run="r", role_class="reader",
                               principal="ar_r_analyst_lead_0", access_key_id="k", secret_access_key="s",
                               pg_password="p")}
    lead = readonly_tools_for(coordinator_definition(), roots=[REPO], catalog=login)
    reviewer = readonly_tools_for(definition_of("reviewer"), roots=[REPO], catalog=login)
    lead_tools = {definition["name"] for definition in lead.tool_definitions()}
    reviewer_tools = {definition["name"] for definition in reviewer.tool_definitions()}

    assert lead_tools != reviewer_tools
    assert any("catalog" in name for name in lead_tools), "the lead lost the data catalog"
    assert not any("catalog" in name for name in reviewer_tools)
    # Headless, neither gets a human channel: a role must not be handed a tool nobody can answer.
    assert not any("human" in name or "debate" in name for name in lead_tools | reviewer_tools)


def test_a_definition_without_a_read_only_loop_is_refused_rather_than_given_a_default_one():
    from auto_research.units.definitions import definition_of
    from auto_research.units.wiring import readonly_tools_for

    for name in ("analyst_worker", "librarian_io"):  # an execution backend's reads; the literature set
        with pytest.raises(ValueError):
            readonly_tools_for(definition_of(name), roots=[REPO])


# ---------------------------------------------------------------- one wiring for every unit (W1)


def test_every_unit_has_one_wiring_and_no_role_seam_is_left():
    """`units.wiring.wire_unit` is every unit's one wiring (that `run_research` calls it once per seat
    is driven: `test_run_research_wires_its_seats_through_the_run_path_functions`). The role seams
    it replaced (the lead's had been spread across ~40 lines of `run_request`, so a live drill
    restated it by hand, 2026-09-08) are gone from the run path and from the units' package."""
    assert "wire_unit" in _defined(WIRING)
    for path in (RUNTIME, WIRING):
        left = _defined(path) & set(RETIRED_SEAMS)
        assert not left, f"{path.name} defines a role seam again: {sorted(left)}"


def test_the_stop_drill_wires_its_lead_through_the_seam():
    """The live drill must not restate the coordinator's wiring; it must ask for production's (the team
    harness, `tests/live_team.py`, step 6a row LV2)."""
    drill = Path(__file__).with_name("test_live_stop_mid_drive.py")
    tree = _tree(drill)
    assert {name for name, _ in _calls_to(tree, ("drive",))} == {"drive"}, "the drill never runs live_team.drive"
    called = {name for name, _ in _calls_to(tree, ("wire_unit", "readonly_tools_for", "wire_seats"))}
    assert not called, f"the drill hand-rolls the coordinator's wiring: {sorted(called)}"

    # The tell-tale of a hand-rolled equivalent is assigning the attributes the seam owns.
    source = drill.read_text(encoding="utf-8")
    for restated in ("lead.agent_key =", "lead.report_dir =", "lead.tools =", "lead.monitor ="):
        assert restated not in source, (
            f"the drill sets {restated.strip()} itself instead of letting the seam do it"
        )


#: The fields the role seams own: a live cell that sets one itself restates production's wiring.
_SEAM_OWNED = {"agent_key", "report_dir", "tools", "receipts", "receipt_source", "monitor",
               "run_control", "channel"}


def _restated_fields(tree: ast.AST) -> list[str]:
    """Every seam-owned field the code assigns (``x.f = …``, ``x.y.f = …``, ``x.f += …``,
    ``setattr(x, "f", …)``, ``x.__dict__.update(f=…)``), with its line."""
    found: list[str] = []
    for node in ast.walk(tree):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        for target in targets:  # the field assigned is the target's last attribute
            for sub in (target.elts if isinstance(target, (ast.Tuple, ast.List)) else [target]):
                if isinstance(sub, ast.Attribute) and sub.attr in _SEAM_OWNED:
                    found.append(f"{sub.attr} (line {node.lineno})")
        if isinstance(node, ast.Call):
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            if name == "setattr" and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) \
                    and node.args[1].value in _SEAM_OWNED:
                found.append(f"setattr {node.args[1].value} (line {node.lineno})")
            if name == "update" and isinstance(node.func, ast.Attribute) and \
                    getattr(node.func.value, "attr", "") == "__dict__":
                found += [f"__dict__ {k.arg} (line {node.lineno})" for k in node.keywords if k.arg in _SEAM_OWNED]
    return found


#: The live cells that run a team on production's run path (step 6a row LV): each drives it through
#: ``tests/live_team.py`` and restates no seam-owned field.
_TEAM_CELLS = ("test_live_blue_lead.py", "test_live_red_lead.py", "test_live_blue_reviewer.py",
               "test_live_red_reviewer.py", "test_live_blue_spawn.py", "test_live_blue_ask.py",
               # the coding pipeline's cells and the seat cells ported at row LV2
               "test_live_blue_pipeline_holder.py", "test_live_loader_authoring.py",
               "test_live_lead_providers.py", "test_live_stop_mid_drive.py", "test_live_red_coder_pressure.py",
               "test_live_seat_probe.py", "test_live_blue_provenance_html.py", "test_live_blue_ref_chain.py")


def test_the_team_harness_wires_through_wire_seats_and_briefs_through_rebrief():
    """The team harness (step 6a row LV) launches and wires a run as `run_research` does (`RunLaunch`,
    `launch_topology`, `check_seat_topology`, `wire_seats`, `end_run`) and turns a child seat through its
    parent's `rebrief` (the spawn registry's own entry), restating nothing the seams own."""
    tree = _tree(Path(__file__).with_name("live_team.py"))
    called = {name for name, _ in _calls_to(tree, ("RunLaunch", "launch_topology", "check_seat_topology",
                                                   "wire_seats", "end_run", "rebrief", "Router"))}
    assert called == {"RunLaunch", "launch_topology", "check_seat_topology", "wire_seats", "end_run", "rebrief",
                      "Router"}, f"the team harness misses a run-path function: {sorted(called)}"
    assert not _calls_to(tree, ("wire_unit", "attach_channel")), "the team harness wires a seat by hand"
    assert not _restated_fields(tree), f"the team harness sets seam-owned fields itself: {_restated_fields(tree)}"


@pytest.mark.parametrize("cell", _TEAM_CELLS)
def test_the_team_cells_drive_the_team_harness_and_restate_nothing(cell):
    tree = _tree(Path(__file__).with_name(cell))
    assert {name for name, _ in _calls_to(tree, ("drive",))} == {"drive"}, f"{cell} does not run live_team.drive"
    assert not _calls_to(tree, ("wire_unit", "wire_seats", "attach_channel")), f"{cell} wires seats itself"
    assert not _restated_fields(tree), f"{cell} sets seam-owned fields itself: {_restated_fields(tree)}"


def test_the_coder_wait_cells_drive_the_coordinator_through_the_team_harness():
    """Its coordinator cells run the team on production's run path (row LV2); its mechanism cells drive
    a real authoring session with a channel inbox standing in for the holder (`_LeadInbox`, the
    session's `lead=`), so it is not a team cell, but it wires no seat by hand."""
    tree = _tree(Path(__file__).with_name("test_live_coder_wait.py"))
    assert {name for name, _ in _calls_to(tree, ("drive",))} == {"drive"}, "the coordinator cells do not run live_team.drive"
    assert not _calls_to(tree, ("wire_unit", "wire_seats", "attach_channel")), "a coder-wait cell wires a seat itself"


@pytest.mark.parametrize("cell, builder, role", [
    ("test_live_blue_librarian_paths.py", "_drive", "wire_unit"),
])
def test_the_shape_matrices_wire_their_role_through_the_seams_and_restate_nothing(cell, builder, role):
    """User rule 2026-10-28: tests use only module endpoints, never a hand-rolled equivalent. The
    builder calls the seams, and nowhere in the file is a field the seams own assigned by hand."""
    tree = _tree(Path(__file__).with_name(cell))
    node = next(n for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == builder)
    called = {name for name, _ in _calls_to(node, (role, "attach_channel"))}
    assert called == {role, "attach_channel"}, f"{cell}:{builder} does not wire through {role} and attach_channel"
    restated = _restated_fields(tree)
    assert not restated, f"{cell} sets seam-owned fields itself: {restated}"


def test_the_restatement_guard_sees_the_evasions_a_review_found():
    """Review 2026-11-03: the substring guard passed setattr, no-space assignment, aliasing and
    __dict__.update. The AST guard must see every one."""
    for code in ('setattr(lead, "agent_key", "x")', 'lead.agent_key="x"', "l = lead\nl.tools = None",
                 'lead.__dict__.update(receipts=1)', "lead.tools.receipts = s", "lead.run_control += 1"):
        assert _restated_fields(ast.parse(code)), code
    assert not _restated_fields(ast.parse("lead.tools.execute = record\nlead.model = counting"))


def test_run_research_wires_the_librarian_only_through_its_seam():
    tree = _tree(RUNTIME)
    run = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_request")
    inline = [
        f"{sub.attr} (line {node.lineno})" for node in ast.walk(run) if isinstance(node, ast.Assign)
        for target in node.targets for sub in ast.walk(target)
        if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) and sub.value.id == "io_agent"
        and sub.attr in _SEAM_OWNED
    ]
    assert not inline, f"run_request sets the librarian's fields inline: {inline}"


def test_wire_unit_gives_the_librarian_identity_folder_stop_channel_and_the_runs_one_store(tmp_path, monkeypatch):
    import asyncio

    from auto_research.agents.roles import LibrarianIOAgent
    from auto_research.provenance import ReceiptStore
    from auto_research.run_control import RunControl
    from auto_research.units.wiring import RunContext, wire_unit
    from tests.seats import NoCallModel

    runs = _runs_in(tmp_path, monkeypatch)
    control = RunControl()
    agent = LibrarianIOAgent(sources={}, storage=None, model=NoCallModel())
    asyncio.run(wire_unit(agent, "librarian_io", RunContext(run_id="r1", run_control=control)))
    assert (agent.agent_key, agent.report_dir, agent.run_control) == ("librarian_io", runs / "r1" / "librarian_io", control)
    assert agent.receipts is ReceiptStore.for_run(runs / "r1")
    assert tmp_path in agent.receipts.root.parents  # nothing written outside this test's folder
    assert getattr(agent, "opener", None) is None  # its definition reaches nothing: no opener

    prewired = LibrarianIOAgent(sources={}, storage=None, model=NoCallModel())
    prewired.report_dir = tmp_path / "mine"
    asyncio.run(wire_unit(prewired, "librarian_io", RunContext(run_id="r1")))
    assert (prewired.agent_key, prewired.report_dir) == ("librarian_io", tmp_path / "mine")  # a pre-wired folder stays


def test_no_live_cell_builds_a_seat_without_its_call_settings():
    """A bare `SeatOverride(provider, model)` drops the seat's pinned settings: an Anthropic seat then
    runs without thinking at the API's 1024-token fallback, which cut every long report draft of the
    2026-11-03 shape re-run mid-argument. Live cells use `tests.seats.seat` (pinned settings) or pass
    `parameters=` explicitly."""
    bare = []
    for path in sorted(Path(__file__).parent.glob("test_live_*.py")):
        for node in ast.walk(_tree(path)):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "SeatOverride" \
                    and not any(k.arg == "parameters" for k in node.keywords):
                bare.append(f"{path.name}:{node.lineno}")
    assert not bare, f"seats built without their call settings: {bare}"


# ---------------------------------------------------------------- W9c (2026-11-09): the seams the seat cells lacked

#: The live cells that drove these seams by hand before W9c (a shell server, a reviewer key, an
#: admitted list); each now asks production for them.
_W9C_CELLS = ("test_live_blue_ref_chain.py", "test_live_blue_provenance_html.py", "test_live_blue_reviewer.py")


class _NoModel:
    """A seat's model; the seams under test never call it."""


def _runs_in(tmp_path, monkeypatch):
    """The run workspaces under this test's own runtime folder (the production layout: the ledger
    lands beside ``runs/``); returns the ``runs`` folder."""
    from auto_research import env as app_env

    monkeypatch.setenv(app_env.RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    monkeypatch.setattr(app_env, "agent_conda_dir", lambda: tmp_path / "conda")
    return tmp_path / "runtime" / "runs"


def test_the_workers_shell_is_built_only_through_its_seam():
    """An executing unit's shell server is built in one place, `_wire_execution`, and the run path
    builds none itself; the launch probe that lists a shell's tools (`shell_listing`, step 5 R2g)
    builds the one other, a unit's of none."""
    tree = _tree(WIRING)
    owners = _enclosing_functions(tree)
    outside = [(name, line, owners.get(line)) for name, line in _calls_to(tree, ("_builtin_server_config", "MCPToolClient"))
               if owners.get(line) not in ("_wire_execution", "shell_listing")]
    assert not outside, f"the shell server is built outside _wire_execution: {outside}"
    assert not _calls_to(_tree(RUNTIME), ("_builtin_server_config", "MCPToolClient"))


def test_wire_unit_builds_one_shell_per_executing_unit_over_its_reach(tmp_path, monkeypatch):
    """One shell server per executing unit (step 3, L1c): each over that unit's reach, its own folder
    the only one written, its unit's fresh /tmp; a seat that is no unit gets none. The argv only: the
    jail's binary is named and the client's start is a no-op (the process is outside this test)."""
    import asyncio
    import sys

    from auto_research import toolkit_contract
    from auto_research.agents.roles import AnalystAgent
    from auto_research.sandbox import jail
    from auto_research.sandbox.envs import Environment
    from auto_research.sandbox.mcp_client import MCPToolClient
    from auto_research.sandbox.workspace import agent_dir, run_dir
    from auto_research.units.wiring import RunContext, SandboxSettings, unit_tmp, wire_unit
    from tests.fixtures.toolkit import commit_root

    _runs_in(tmp_path, monkeypatch)
    monkeypatch.setattr(jail, "bwrap_path", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(MCPToolClient, "start", lambda self: asyncio.sleep(0))
    monkeypatch.setattr(MCPToolClient, "list_kinds", lambda self: [])
    ini = tmp_path / "activate.sh"
    ini.write_text("export A=1\n")
    toolkit = tmp_path / "toolkit"
    toolkit.mkdir()
    commit_root(toolkit)
    orch = {"toolkits": [{"name": "research_toolkit", "root": str(toolkit), "template_package": "x_utils",
                          "authoring_branch": "ai", "default_env": "analysis"}], "disabled_tools": []}
    toolkit_contract.bind(orch)  # unbound after the test (tests/conftest.py)
    settings = SandboxSettings(environment=Environment(name="host", prefix=Path(sys.prefix), activate=ini),
                               probe="probe-command")
    seats = [AnalystAgent(model=_NoModel(), prompt="p"), object(),
             AnalystAgent(model=_NoModel(), prompt="p")]
    stale = unit_tmp("r1", "analyst_worker_0") / "stale"
    stale.write_text("x")
    run = RunContext(run_id="r1", orch=orch, sandbox_settings=settings)

    async def wire():
        for i, seat in enumerate(seats):
            await wire_unit(seat, f"analyst_worker_{i}", run)

    asyncio.run(wire())
    processes = run.processes
    assert sorted(processes.shells) == ["analyst_worker_0", "analyst_worker_2"]
    assert not stale.exists(), "a unit's /tmp is made fresh as the unit starts"
    seen_homes: list[str] = []
    for key, peer in (("analyst_worker_0", "analyst_worker_2"), ("analyst_worker_2", "analyst_worker_0")):
        [server] = processes.shell(key)._servers
        argv = [server["command"], *server["args"]]
        binds = {(argv[i + 1], argv[i + 2]) for i, token in enumerate(argv) if token == "--bind"}
        assert server["name"] == "builtin" and server["cwd"] == str(run_dir("r1"))
        assert server["env"]["AR_ENV_PROBE"] == "probe-command"
        assert Path(server["command"]).name == "bwrap"  # each unit's shell runs inside the jail
        own = str(agent_dir("r1", key).resolve())
        assert (own, own) in binds and agent_dir("r1", key).is_dir()
        assert not any(src == str(agent_dir("r1", peer).resolve()) for src, _ in binds)
        assert (str(unit_tmp("r1", key).resolve()), "/tmp") in binds
        assert "private_tmp" not in server  # the unit's /tmp is removed by its starter, not by the shell
        homes = [src for src, dst in binds if dst == jail.JAIL_HOME_AT]
        assert len(homes) == 1
        seen_homes.append(homes[0])
    assert len(set(seen_homes)) == 2, "two units' shells share a home"
    assert not agent_dir("r1", "analyst_worker_1").exists()
    assert set(processes.tmps) == {unit_tmp("r1", "analyst_worker_0"), unit_tmp("r1", "analyst_worker_2")}


def test_wire_unit_gives_the_reviewer_key_stop_channel_and_productions_web_tools(tmp_path, monkeypatch):
    import asyncio

    from auto_research.agents.roles import ReviewerAgent
    from auto_research.provenance import ReceiptStore
    from auto_research.retrieval import SqliteRetrievalBackend
    from auto_research.run_control import RunControl
    from auto_research.sources import WebSource
    from auto_research.units.wiring import RunContext, wire_unit

    runs = _runs_in(tmp_path, monkeypatch)
    control = RunControl()
    reviewer = ReviewerAgent(model=_NoModel(), prompt="p")
    asyncio.run(wire_unit(reviewer, "reviewer", RunContext(run_id="r1", run_control=control)))
    assert (reviewer.agent_key, reviewer.run_control) == ("reviewer", control)
    assert reviewer.report_dir == runs / "r1" / "reviewer"
    assert reviewer.receipts is ReceiptStore.for_run(runs / "r1")
    assert (reviewer.tools.receipts, reviewer.tools.receipt_source) == (reviewer.receipts, "rev")
    # A context that names neither still gets production's knowledge base and web source.
    assert isinstance(reviewer.tools.retrieval, SqliteRetrievalBackend)
    assert isinstance(reviewer.tools.web_source, WebSource)
    assert reviewer.opener is not None and reviewer.tools.opener is reviewer.opener

    mine, web = SqliteRetrievalBackend(), WebSource()
    other = ReviewerAgent(model=_NoModel(), prompt="p")
    asyncio.run(wire_unit(other, "reviewer", RunContext(run_id="r1", retrieval=mine, web_source=web)))
    assert other.tools.retrieval is mine and other.tools.web_source is web


def test_run_research_keys_the_reviewer_only_through_its_seam():
    tree = _tree(RUNTIME)
    run = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_research")
    inline = [
        f"{sub.attr} (line {node.lineno})" for node in ast.walk(run) if isinstance(node, ast.Assign)
        for target in node.targets for sub in ast.walk(target)
        if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) and sub.value.id == "reviewer"
        and sub.attr in _SEAM_OWNED
    ]
    assert not inline, f"run_research sets the reviewer's fields inline: {inline}"


def test_a_reviewer_turn_keeps_the_scope_it_admitted(tmp_path, monkeypatch):
    """`ReviewerAgent.route_turn` derives what it admits once and keeps it as `admitted_receipts`: the
    request's receipt, the human's files, and what its children's reports cite (admitted as each is
    shown, ``Unit.admit_received``; step 6a row S). Kept even when the turn's model call fails, since the
    scope is set before the loop; a check outside the turn reads it and mints nothing."""
    import asyncio

    from auto_research.agents.roles import ModelCallFailed, ReviewerAgent
    from auto_research.models.types import ModelHandle, RoleModelConfig
    from auto_research.units.wiring import RunContext, wire_unit
    from auto_research.schemas import AnalystReport, FigureRef, ResearchRequest
    from tests.test_provider_containment import _BrokenAdapter

    _runs_in(tmp_path, monkeypatch)
    reviewer = ReviewerAgent(model=ModelHandle(
        role="reviewer", config=RoleModelConfig(name="fake", provider="anthropic", model="fake-rev"),
        provider=_BrokenAdapter(ValueError("offline"))), prompt="p")
    asyncio.run(wire_unit(reviewer, "reviewer", RunContext(run_id="r1")))
    store = reviewer.receipts
    result = store.mint(source="analyst_lead", kind="result", produced_by="research_toolkit.t.fit", data="PD = 4.0")
    png = tmp_path / "plot.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\nfigure")
    figure = store.mint(source="analyst_lead", kind="figure", produced_by="research_toolkit.t.plot", path=png,
                        caption="PD", mime_type="image/png")
    request = ResearchRequest(question="What is the polarization degree?")
    reviewer.admit_received([result.handle, figure.handle])  # a child's delivered report cites them

    with pytest.raises(ModelCallFailed):
        asyncio.run(reviewer.route_turn(request, files=("input:h9",)))
    (minted,) = [r for r in store.receipts(source="input") if r.produced_by == "research_request"]
    assert reviewer.admitted_receipts == [minted.handle, "input:h9", result.handle, figure.handle]


def test_reviewer_route_turn_builds_its_scope_once():
    """One definition: `ReviewerAgent.route_turn` derives the request's receipt once and widens its scope
    by its children's citations through the unit's one mechanism (`Unit.citable`)."""
    roles = REPO / "src" / "auto_research" / "agents" / "roles.py"
    tree = _tree(roles)
    turn = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "route_turn"
                and any(isinstance(p, ast.ClassDef) and p.name == "ReviewerAgent" and n in p.body
                        for p in ast.walk(tree)))
    assert len(_calls_to(turn, ("_request_receipt",))) == 1  # the request's receipt is derived once
    assert len(_calls_to(turn, ("citable",))) == 1


def _hand_built_admitted(tree: ast.AST) -> list[int]:
    """Lines where an admitted scope is built from a literal list rather than read from the agent:
    an `admitted=` keyword, or an assignment to `admitted` / `[...]["admitted"]`, whose value is a
    list (or comprehension) or names no `admitted_receipts`."""
    def names_the_kept_list(value: ast.AST) -> bool:
        return any(isinstance(n, ast.Attribute) and n.attr == "admitted_receipts" for n in ast.walk(value)) or \
            any(isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant) and n.slice.value == "admitted"
                for n in ast.walk(value))

    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "admitted" and not names_the_kept_list(node.value):
            found.append(node.value.lineno)
        if isinstance(node, ast.Assign):
            for target in node.targets:
                for sub in (target.elts if isinstance(target, (ast.Tuple, ast.List)) else [target]):
                    named = (isinstance(sub, ast.Name) and sub.id == "admitted") or (
                        isinstance(sub, ast.Subscript) and isinstance(sub.slice, ast.Constant)
                        and sub.slice.value == "admitted")
                    if named and not names_the_kept_list(node.value):
                        found.append(node.lineno)
    return found


def test_the_hand_built_admitted_guard_sees_a_literal_list():
    assert _hand_built_admitted(ast.parse('out["admitted"] = [a, b]'))
    assert _hand_built_admitted(ast.parse('ScopedLookup(s, admitted=[*x, y.handle])'))
    assert _hand_built_admitted(ast.parse('admitted = reviewer_admitted_receipts("input:h1")'))
    assert not _hand_built_admitted(ast.parse('out["admitted"], out["receipts"] = reviewer.admitted_receipts, s'))
    assert not _hand_built_admitted(ast.parse('ScopedLookup(s, admitted=out["admitted"])'))


@pytest.mark.parametrize("cell", _W9C_CELLS)
def test_the_w9c_cells_build_no_shell_key_or_admitted_list_by_hand(cell):
    tree = _tree(Path(__file__).with_name(cell))
    assert not _calls_to(tree, ("_builtin_server_config", "MCPToolClient")), f"{cell} builds a shell server itself"
    keyed = [field for field in _restated_fields(tree) if field.startswith("agent_key")]
    assert not keyed, f"{cell} keys a seat itself: {keyed}"
    # Every reviewer runs its configured seat (no model passed), as `run_research` builds it.
    explicit = [line for name, line in _calls_to(tree, ("ReviewerAgent",))
                for node in ast.walk(tree) if isinstance(node, ast.Call) and node.lineno == line
                and any(k.arg == "model" for k in node.keywords)]
    assert not explicit, f"{cell} seats a reviewer by hand at {explicit}"
    assert not _hand_built_admitted(tree), f"{cell} builds an admitted scope by hand at {_hand_built_admitted(tree)}"
    if cell == "test_live_blue_reviewer.py":
        # Its check is the team harness's (step 6a row LV): it reads the scope the turn kept.
        source = Path(__file__).with_name(cell).read_text(encoding="utf-8")
        assert "live_team.reviewer_check" in source, "the reviewer cell does not run the reviewer's own check"
        harness = Path(__file__).with_name("live_team.py").read_text(encoding="utf-8")
        assert ".admitted_receipts" in harness, "the reviewer check does not read the scope the turn kept"


def test_the_launch_stamps_the_runs_default_environment_through_its_seam(tmp_path, monkeypatch):
    """`stamp_run_environments` is the run path's own stamping (env plan B1): the run's store takes the
    orchestrator's fingerprint, and that state's lock is written beside the others."""
    from auto_research import env as app_env
    from auto_research.graph import runtime
    from auto_research.provenance import ReceiptStore

    runs = _runs_in(tmp_path, monkeypatch)
    monkeypatch.setattr(app_env, "env_lock_dir", lambda: tmp_path / "locks")
    fingerprint = runtime.stamp_run_environments("r1")
    assert len(fingerprint) == 64 and ReceiptStore.for_run(runs / "r1").default_env == fingerprint
    assert any((tmp_path / "locks").iterdir())

    tree = _tree(RUNTIME)
    owners = _enclosing_functions(tree)
    outside = [line for _, line in _calls_to(tree, ("fingerprint_and_lock",))
               if owners.get(line) != "stamp_run_environments"]
    assert not outside, f"runtime.py fingerprints an environment outside its seam: {outside}"


def test_each_run_binds_the_contract_of_the_configuration_it_was_launched_with(tmp_path, monkeypatch):
    """A run reads its configuration once and binds its toolkit contract before its preflight; a
    second run in the same process with a changed configuration sees that configuration's contract
    whole, in its preflight and in the readers of the default environment (chosen over refusing:
    every other setting is read per run too)."""
    import asyncio

    from auto_research import config_paths, toolkit_contract
    from auto_research.env import default_definition
    from auto_research.graph import runtime

    seen = []

    class _Stop(Exception):
        pass

    async def preflight(*, human_handler=None, monitor=None):
        seen.append((toolkit_contract.toolkit().root, default_definition().purpose))
        raise _Stop  # the run ends at its preflight: what was bound is all this test asks

    def config(name: str) -> dict:
        root = tmp_path / name
        (root / "envs" / "analysis").mkdir(parents=True)
        (root / "envs" / "analysis" / "env.yaml").write_text(f"purpose: {name}'s\nbase: host\n")
        return {"toolkits": [{"name": "research_toolkit", "root": str(root), "template_package": "demo_utils",
                              "authoring_branch": "ai", "default_env": "analysis"}]}

    monkeypatch.setattr(runtime, "run_preflight", preflight)
    for name in ("first", "second"):
        monkeypatch.setattr(config_paths, "load_orchestration_config", lambda *a, name=name, **k: config(name))
        with pytest.raises(_Stop):
            asyncio.run(runtime.run_research("q", human_channel="none", monitor_jsonl=tmp_path / f"{name}.jsonl"))
    assert seen == [(tmp_path / "first", "first's"), (tmp_path / "second", "second's")]
    assert toolkit_contract.toolkit().root == tmp_path / "second"


def test_a_run_started_while_another_holds_the_contract_cannot_change_it(tmp_path, monkeypatch):
    """A second in-process run whose configuration declares another contract is refused while the
    first still runs (its readers would see the contract change under them); one with the same
    contract shares it; once the first has finished, a changed configuration binds."""
    import asyncio

    from auto_research import config_paths, toolkit_contract
    from auto_research.graph import runtime

    class _Stop(Exception):
        pass

    def config(name: str) -> dict:
        return {"toolkits": [{"name": "research_toolkit", "root": str(tmp_path / name), "template_package": "demo_utils",
                              "authoring_branch": "ai", "default_env": "analysis"}]}

    configs: list[dict] = []
    nested: list[object] = []

    async def preflight(*, human_handler=None, monitor=None):
        if not nested:  # the first run, at its preflight: start others in this process meanwhile
            for name in ("second", "first"):
                configs.append(config(name))
                try:
                    await runtime.run_research("q", human_channel="none", monitor_jsonl=tmp_path / f"n{len(nested)}.jsonl")
                except (RuntimeError, _Stop) as exc:
                    nested.append(exc)
            assert toolkit_contract.toolkit().root == tmp_path / "first"  # unchanged under the first run
        raise _Stop

    monkeypatch.setattr(runtime, "run_preflight", preflight)
    monkeypatch.setattr(config_paths, "load_orchestration_config", lambda *a, **k: configs.pop(0))
    configs.append(config("first"))
    with pytest.raises(_Stop):
        asyncio.run(runtime.run_research("q", human_channel="none", monitor_jsonl=tmp_path / "first.jsonl"))
    refused, shared = nested
    assert isinstance(refused, RuntimeError) and "another toolkit contract" in str(refused)
    assert isinstance(shared, _Stop)  # the same contract: it reached its own preflight
    configs.append(config("third"))  # every run has finished: a changed configuration binds
    with pytest.raises(_Stop):
        asyncio.run(runtime.run_research("q", human_channel="none", monitor_jsonl=tmp_path / "third.jsonl"))
    assert toolkit_contract.toolkit().root == tmp_path / "third" and not runtime._CONTRACT_RUNS

"""The run's spawn registry (Phase 3 step 5, row G1): ``units.Run`` over the shipped definitions and configuration.

The frozen clauses (grants, reach within the run, caps) are ``tests/invariants/test_reach.py``; here the
production pieces around them: the caps and scope a run reads from its configuration, the shipped grants
(any unit may spawn any unit), instance names and the flat table, a repeated request, and a grant's caps
binding its descendants. Quick tier: no process is started.
"""

from __future__ import annotations

import shutil

import pytest
import yaml

from auto_research import toolkit_contract
from auto_research.config_paths import CONFIG_DIR_ENV, repo_config_dir
from auto_research.units import Grant, Run, RunScope, SpawnRefused, load_definitions, run_scope
from auto_research.units.reach import PLACES, WRITE_PLACES
from auto_research.units.run import DEFAULT_MAX_AGENTS, DEFAULT_MAX_DEPTH

NAMES = ("analyst_lead", "analyst_worker", "librarian_io", "reviewer")


@pytest.fixture
def configured(tmp_path, monkeypatch):
    """``configured(**orch) -> config dir``: this process configured with one toolkit defining the
    environments ``analysis`` and ``xspec``, one human environment (``astropy``) and ``orch`` on top; the
    repository's definitions and ``models.yaml``."""
    from auto_research.env import RUNTIME_DIR_ENV
    from tests.fixtures.toolkit import BRANCH, ENV_ID, PKG_NAME, TOOLKIT_NAME, copy_repo_config, repo_report_jobs

    root = tmp_path / "tk"
    (root / PKG_NAME).mkdir(parents=True)
    for env in ("analysis", "xspec"):
        (root / "envs" / env).mkdir(parents=True)
        (root / "envs" / env / "env.yaml").write_text("purpose: test\n")
    config = copy_repo_config(tmp_path / "config")
    shutil.copy(repo_config_dir() / "model_capabilities.yaml", config / "model_capabilities.yaml")

    def write(**orch):
        (config / "orchestration.yaml").write_text(yaml.safe_dump({
            "toolkits": [{"name": TOOLKIT_NAME, "root": str(root), "package_glob": "*_utils",
                          "template_package": PKG_NAME, "authoring_branch": BRANCH, "default_env": ENV_ID}],
            "human_envs": {"astropy": str(tmp_path / "astropy")}, "report_jobs": repo_report_jobs(), **orch,
        }))
        monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
        monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "rt"))
        toolkit_contract.reset()
        return config

    yield write
    toolkit_contract.reset()


def test_the_runs_caps_and_scope_come_from_its_configuration(configured):
    configured(max_agents=7, max_depth=2)
    run = Run.from_config()
    assert (run.max_agents, run.max_depth) == (7, 2)
    # Every place, own written; the toolkit's environments as the catalogue names them, and the human's.
    assert run.scope == RunScope(read=frozenset(PLACES) - WRITE_PLACES, write=WRITE_PLACES, network=True,
                                 environments=frozenset({"ar-analysis", "ar-xspec", "astropy"}))
    assert run_scope() == run.scope
    configured()
    run = Run.from_config()
    assert (run.max_agents, run.max_depth) == (DEFAULT_MAX_AGENTS, DEFAULT_MAX_DEPTH) == (20, 5)


def test_the_shipped_configuration_holds_the_ruled_caps():
    for name in ("orchestration.yaml", "orchestration.yaml.example"):
        orch = yaml.safe_load((repo_config_dir() / name).read_text(encoding="utf-8"))
        assert (orch["max_agents"], orch["max_depth"]) == (20, 5), name


@pytest.mark.parametrize("key, value", [("max_agents", 0), ("max_agents", "20"), ("max_agents", True),
                                        ("max_depth", -1), ("max_depth", 2.5)])
def test_a_cap_that_is_not_a_count_is_refused_naming_its_key(key, value):
    caps = {"max_agents": 20, "max_depth": 5, key: value}
    with pytest.raises(ValueError, match=key):
        Run(**caps, scope=_scope())


def _scope(**over) -> RunScope:
    """The scope of a run whose places are every place and whose environments are none but the ones named."""
    base = {"read": frozenset(PLACES) - WRITE_PLACES, "write": WRITE_PLACES, "network": True,
            "environments": frozenset({"ar-analysis"})}
    return RunScope(**{**base, **over})


def test_every_shipped_definition_starts_and_spawns_each_of_the_four_up_to_the_count():
    # Ruling 2026-11-22: any unit may spawn any unit; every shipped definition grants all four.
    definitions = load_definitions()
    # The overseer (opt-in, started by the launch, never spawned) holds no grant.
    assert {name: d.grant.spawn if d.grant is not None else None for name, d in definitions.items()} == {
        **{name: NAMES for name in NAMES}, "overseer": None}
    run = Run(max_agents=20, max_depth=5, scope=_scope())
    tops = [run.start(definitions[name], instance=name) for name in NAMES]
    # Each child holds the grant its parent sets (CLAUDE.md §9.7 Grants): here every definition to spawn, no toolkit.
    children = [run.spawn(top, definitions[child].model_copy(update={"grant": Grant(spawn=tuple(NAMES))}),
                          call=f"c{i}", name=f"{top.instance}_c{i}")
                for top in tops for i, child in enumerate(NAMES)]
    assert len(run.instances) == 20  # four starting units and sixteen children: the cap
    first = children[0]
    assert (first.instance, first.parent, first.call, first.depth) == ("analyst_lead_c0", "analyst_lead", "c0", 1)
    assert all(run.instances[c.instance] is c and run.instances[c.parent].depth == 0 for c in children)
    # The table is flat: a grandchild points at its parent by name, and the count is the run's.
    with pytest.raises(SpawnRefused, match="^max_agents: g0 would be unit 21"):
        run.spawn(first, definitions["reviewer"], call="g0")
    assert len(run.instances) == 20


def test_a_repeated_call_returns_its_instance_and_a_refused_one_records_nothing():
    definitions = load_definitions()
    run = Run(max_agents=3, max_depth=1, scope=_scope())
    lead = run.start(definitions["analyst_lead"], instance="analyst_lead")
    assert run.start(definitions["analyst_lead"], instance="analyst_lead") is lead
    worker = run.spawn(lead, definitions["analyst_worker"], call="toolu_01")
    # The same parent and call (a replayed unit.spawn line) is the same instance, counted once.
    assert run.spawn("analyst_lead", definitions["analyst_worker"], call="toolu_01") is worker
    assert list(run.instances) == ["analyst_lead", "toolu_01"]  # no name given: the call (direct callers)
    # A name another instance holds is refused (row 6a N), naming its holder.
    with pytest.raises(SpawnRefused, match="^name: toolu_01 is taken: it is analyst_lead's child toolu_01"):
        run.spawn(lead, definitions["analyst_worker"], call="toolu_05", name="toolu_01")
    # A refusal leaves the table as it was; the parent's next spawn is judged on the same count.
    with pytest.raises(SpawnRefused, match="^max_depth"):
        run.spawn(worker, definitions["reviewer"], call="toolu_02")
    assert list(run.instances) == ["analyst_lead", "toolu_01"]
    assert run.spawn(lead, definitions["reviewer"], call="toolu_03").depth == 1
    # Another definition under a recorded name is the caller's error, as are a call that is not one
    # path segment and a parent this run does not hold.
    with pytest.raises(ValueError, match="already an instance"):
        run.spawn(lead, definitions["librarian_io"], call="toolu_01")
    for call in ("a/b", "..", "", ".hidden"):
        with pytest.raises(ValueError, match="one path segment"):
            run.spawn(lead, definitions["reviewer"], call=call)
    other = Run(max_agents=3, max_depth=1, scope=_scope())
    stranger = other.start(definitions["analyst_lead"], instance="analyst_lead")
    with pytest.raises(ValueError, match="not an instance of this run"):
        run.spawn(stranger, definitions["reviewer"], call="toolu_04")


def test_a_grants_caps_bind_every_descendant_and_a_starting_grant_is_held_to_the_runs():
    definitions = load_definitions()
    lead = definitions["analyst_lead"]
    capped = lead.model_copy(update={"grant": Grant(spawn=lead.grant.spawn, max_depth=1, max_agents=3)})
    run = Run(max_agents=20, max_depth=5, scope=_scope())
    top = run.start(capped, instance="analyst_lead")
    assert (top.max_agents, top.max_depth) == (3, 1)
    child = run.spawn(top, definitions["analyst_worker"], call="c1")
    assert (child.max_agents, child.max_depth) == (3, 1)  # inherited: its own grant names no cap
    with pytest.raises(SpawnRefused, match="^max_depth"):  # generation 2, past the lead's 1 though the run holds 5
        run.spawn(child, definitions["reviewer"], call="c2")
    run.spawn(top, definitions["reviewer"], call="c3")
    with pytest.raises(SpawnRefused, match="^max_agents"):  # unit 4, past the lead's 3 though the run holds 20
        run.spawn(top, definitions["reviewer"], call="c4")
    greedy = lead.model_copy(update={"grant": Grant(spawn=lead.grant.spawn, max_agents=21)})
    with pytest.raises(SpawnRefused, match="^max_agents: analyst_lead_2's grant asks max_agents 21"):
        Run(max_agents=20, max_depth=5, scope=_scope()).start(greedy, instance="analyst_lead_2")


def test_a_starting_unit_beyond_the_runs_scope_is_refused():
    definitions = load_definitions()
    worker = definitions["analyst_worker"]
    run = Run(max_agents=20, max_depth=5, scope=_scope(network=False))
    with pytest.raises(SpawnRefused, match=r"^reach: analyst_worker_0 \(analyst_worker\): reach.network"):
        run.start(worker, instance="analyst_worker_0")
    assert run.instances == {}
    # environments: all asks for the run's own; a named one must be the run's.
    named = worker.model_copy(update={"reach": worker.reach.model_copy(update={"environments": ("ar-xspec",)})})
    run = Run(max_agents=20, max_depth=5, scope=_scope())
    assert run.start(worker, instance="analyst_worker_0").depth == 0
    with pytest.raises(SpawnRefused, match="reach.environments: 'ar-xspec' is not an environment of the run"):
        run.start(named, instance="analyst_worker_1")


@pytest.mark.parametrize("edit, says", [
    ({"grant": {"spawn": ["analyst_worker", "analyst_wroker"]}},
     "analyst_lead: grant.spawn: no definition 'analyst_wroker' in this folder"),
    ({"reach": {"read": ["runs"], "write": ["own"], "stores": {}, "network": True, "environments": ["analysis"]}},
     "analyst_worker: reach.environments: 'analysis' is not an environment of the run (ar-analysis, ar-xspec, astropy)"),
])
def test_the_launch_refuses_a_grant_or_environment_name_that_names_nothing(configured, edit, says):
    from auto_research.units.definitions import DefinitionError, check_unit_definitions

    config = configured()
    check_unit_definitions()  # the shipped definitions pass on this configuration
    (name,) = [n for n, needle in (("analyst_lead", "grant"), ("analyst_worker", "reach")) if needle in edit]
    path = config / "units" / f"{name}.yaml"
    path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text(encoding="utf-8")), **edit}), encoding="utf-8")
    with pytest.raises(DefinitionError) as refused:
        check_unit_definitions()
    assert says in str(refused.value)

"""A unit's reach (Phase 3 step 3, L1a): the places its definition names, resolved per instance.

Behaviour parity, against fixed paths of a pinned configuration (``pinned``): the reviewer and the lead
read this run's workspace, the papers and the toolkit (the retired ``readonly_roots_for``), the worker
reads every run's workspace, the analysis software and its toolkit and writes its own folder (the
retired ``agent_fs_allow`` minus the host ``/tmp``, and its REPL's working folder), the librarian
reaches no folder. Store roles: the lead reads, each worker produces, as the retired ``roles: {producer:
[analyst_worker_*]}`` made them for the units ``run_research`` issues keys to (the lead and the
workers). The loader's refusals and the launch check ``reach_excludes_repo`` are driven through
``load_definitions`` and the preflight's registered item.
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest
import yaml

from auto_research.config_paths import CONFIG_DIR_ENV, repo_config_dir
from auto_research.units import DefinitionError, Reach, load_definitions, resolve_reach
from auto_research.units.definitions import load_definition
from auto_research.units.reach import repo_root

RUN = "run-reach"


@pytest.fixture
def pinned(tmp_path, monkeypatch):
    """A configuration with every folder a place resolves from pinned under ``tmp_path``: the runtime
    dir, the papers, one toolkit and two software folders; returns ``tmp_path``. The repository's
    unit definitions and ``models.yaml``."""
    from tests.fixtures.reach import own_runtime_dir
    from tests.fixtures.toolkit import BRANCH, ENV_ID, PKG_NAME, TOOLKIT_NAME, copy_repo_config

    (tmp_path / "tk" / PKG_NAME).mkdir(parents=True)
    config = copy_repo_config(tmp_path / "config")
    shutil.copy(repo_config_dir() / "model_capabilities.yaml", config / "model_capabilities.yaml")
    (config / "orchestration.yaml").write_text(yaml.safe_dump({
        "toolkits": [{"name": TOOLKIT_NAME, "root": str(tmp_path / "tk"), "package_glob": "*_utils",
                      "template_package": PKG_NAME, "authoring_branch": BRANCH, "default_env": ENV_ID}],
        "papers_dir": str(tmp_path / "papers"),
        "agent_fs_readonly": [str(tmp_path / "sw1"), str(tmp_path / "sw2")],
    }))
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
    own_runtime_dir(monkeypatch, tmp_path / "rt")
    return tmp_path


# -- parity with today's wiring, on fixed paths --------------------------------------------------


def test_each_definition_resolves_to_todays_folders(pinned):
    t = pinned
    runs = t / "rt" / "runs"
    # Row E1: every team unit executes, writes its own folder and holds a store role.
    expected = {
        "reviewer": Reach(read=(runs / RUN, t / "papers", t / "tk", t / "sw1", t / "sw2"),
                          write=(runs / RUN / "reviewer",), stores=(("db", "reader"),)),
        "librarian_io": Reach(read=(t / "sw1", t / "sw2", t / "tk"), write=(runs / RUN / "librarian_io",),
                              stores=(("db", "reader"),)),
        # The host /tmp, in the retired agent_fs_allow, is no place: every jailed process has a private one.
        "analyst": Reach(read=(runs, t / "sw1", t / "sw2", t / "papers", t / "tk"),
                         write=(runs / RUN / "analyst_worker_0",), stores=(("db", "producer"),)),
        # The overseer (opt-in per run) reaches nothing: its view arrives in each review's task.
        "overseer": Reach(read=(), write=(), environments=()),
        # The co-lead (row C1): its submission is bound only during a review turn, so none here.
        "colead": Reach(read=(t / "sw1", t / "sw2"), write=(runs / RUN / "analyst_lead_l1_colead",), network=False),
    }
    instance = {"reviewer": "reviewer", "librarian_io": "librarian_io", "analyst": "analyst_worker_0",
                "overseer": "overseer", "colead": "analyst_lead_l1_colead"}
    definitions = load_definitions()
    assert {name: resolve_reach(d, run_id=RUN, instance=instance[name]) for name, d in definitions.items()} == expected
    # The default topology's coordinating analyst (its seat edits, step 6a row S) reads as every analyst
    # does (user ruling Q6, 2026-12-04: a plain analyst, producer keys included).
    from tests.seats import coordinator_definition

    assert resolve_reach(coordinator_definition(), run_id=RUN, instance="analyst_lead") == Reach(
        read=(runs, t / "sw1", t / "sw2", t / "papers", t / "tk"), write=(runs / RUN / "analyst_lead",),
        stores=(("db", "producer"),))


def test_each_worker_writes_its_own_folder_and_reads_its_toolkit_once(pinned):
    worker = load_definitions()["analyst"]
    second = resolve_reach(worker, run_id=RUN, instance="analyst_worker_1")
    assert second.write == (pinned / "rt" / "runs" / RUN / "analyst_worker_1",)
    assert second.read.count(pinned / "tk") == 1


def test_the_definitions_place_names_are_todays():
    definitions = load_definitions()
    from tests.seats import coordinator_definition

    definitions = {**definitions, "coordinator": coordinator_definition()}
    assert {n: (d.reach.read, d.reach.write, dict(d.reach.stores)) for n, d in definitions.items()} == {
        "reviewer": (("run", "papers", "toolkits", "software"), ("own",), {"db": "reader"}),
        "coordinator": (("runs", "software", "papers", "toolkits"), ("own",), {"db": "producer"}),
        "librarian_io": (("software",), ("own",), {"db": "reader"}),
        "analyst": (("runs", "software", "papers", "toolkits"), ("own",), {"db": "producer"}),
        "overseer": ((), (), {}),
        "colead": (("submission", "software"), ("own",), {}),
    }
    # Step 5: every unit keeps the network; every team unit keeps every environment its catalogue lists.
    assert {n: (d.reach.network, d.reach.environments) for n, d in definitions.items()} == {
        "reviewer": (True, "all"), "coordinator": (True, "all"), "librarian_io": (True, "all"),
        "analyst": (True, "all"), "overseer": (True, ()), "colead": (False, "all"),
    }


def test_a_definition_and_its_reach_are_hashable():
    definitions = load_definitions()
    assert len({*definitions.values()}) == len(definitions)
    assert hash(resolve_reach(definitions["librarian_io"], run_id=RUN, instance="librarian_io"))


# -- the loader's refusals ----------------------------------------------------------------------


def _units(tmp_path: Path) -> Path:
    folder = tmp_path / "units"
    shutil.copytree(repo_config_dir() / "units", folder)
    return folder


def _r(**fields):
    """A reach mapping: the network on and no environment unless ``fields`` says otherwise."""
    return {"network": True, "environments": [], **fields}


REFUSALS = [
    ("reviewer", _r(read=["run", "attic"], write=[], stores={}), "reach.read: unknown place 'attic'"),
    ("reviewer", _r(read=["run"], write=["run"], stores={}), "reach.write: 'run' is read-only"),
    ("reviewer", _r(read=["own"], write=[], stores={}), "reach.read: 'own' is a folder the unit writes"),
    ("reviewer", _r(read=["run", "run"], write=[], stores={}), "reach.read: run named more than once"),
    ("analyst", _r(read=[], write=[], stores={"archive": "reader"}), "reach.stores: unknown name 'archive'"),
    ("analyst", _r(read=[], write=[], stores={"db": "owner"}), "Input should be 'reader' or 'producer'"),
    ("analyst", _r(read=[], write=[], stores={"db": "reader", "other": "reader"}), "at most 1 item"),
    ("analyst", _r(read=["runs"], write=["own"], stores={}, spawn=True), "Extra inputs are not permitted"),
    ("librarian_io", {"read": [], "write": [], "network": True, "environments": []}, "reach.stores: Field required"),
    ("librarian_io", None, "reach: Field required"),
    # Step 5: the network and the environments are required fields of the reach.
    ("librarian_io", {"read": [], "write": [], "stores": {}, "environments": []}, "reach.network: Field required"),
    ("librarian_io", {"read": [], "write": [], "stores": {}, "network": True}, "reach.environments: Field required"),
    ("analyst", _r(read=["runs"], write=["own"], stores={}, network="yes"), "valid boolean"),
    ("analyst", _r(read=["runs"], write=["own"], stores={}, environments="every"), "reach.environments"),
    ("analyst", _r(read=["runs"], write=["own"], stores={}, environments=["all"]), "write environments: all (no list)"),
    # An environment runs a REPL and a shell: a unit without execution (the overseer) names none.
    ("overseer", _r(read=[], write=[], stores={}, environments=["ar-analysis"]),
     "reach.environments are named, so execution must be true"),
    # The jail holds the REPL and shell only: a tool set or a store reaching the network outside it is refused.
    ("reviewer", _r(read=["run"], write=[], stores={}, network=False), "reach.network: false, so name no tool set"),
    ("analyst", _r(read=["runs"], write=["own"], stores={"db": "producer"}, network=False, environments="all"),
     "reach.network: false, so name no store"),
]


@pytest.mark.parametrize("name, reach, says", REFUSALS, ids=[f"{i:02d}-{r[0]}" for i, r in enumerate(REFUSALS)])
def test_a_reach_that_does_not_resolve_is_refused_naming_the_file_and_field(tmp_path, name, reach, says):
    folder = _units(tmp_path)
    path = folder / f"{name}.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if reach is None:
        del data["reach"]
    else:
        data["reach"] = reach
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(DefinitionError) as refused:
        load_definitions(folder)
    message = str(refused.value)
    assert message.startswith(f"{path}: ") and says in message, message
    # The same file, loaded alone by path, is refused alike (a seat's own file is read this way).
    with pytest.raises(DefinitionError, match="reach"):
        load_definition(path)


def test_a_store_is_checked_only_against_declared_stores(tmp_path, monkeypatch):
    # A configuration with no `stores:` issues no keys (units.wiring.issue_unit_keys), so a
    # definition's store name is then checked by nothing; the accepted counterpart of the refusal above.
    config = tmp_path / "config"
    config.mkdir()
    for name in ("models.yaml", "model_capabilities.yaml"):
        shutil.copy(repo_config_dir() / name, config / name)
    shutil.copytree(repo_config_dir() / "units", config / "units")
    repo = yaml.safe_load((repo_config_dir() / "orchestration.yaml").read_text(encoding="utf-8"))
    (config / "orchestration.yaml").write_text(yaml.safe_dump({k: v for k, v in repo.items() if k != "stores"}))
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
    assert dict(load_definitions()["analyst"].reach.stores) == {"db": "producer"}


# -- issue_unit_keys reads the role from the definition ------------------------------------------


from auto_research.units.wiring import issue_unit_keys  # noqa: E402


class _Keys:
    """The run's key issuer (``store.keys.RunKeys``) without servers: records what it is asked."""

    def __init__(self):
        self.asked: list[tuple[str, str, str]] = []

    async def issue(self, store, unit, role_class):
        from types import SimpleNamespace

        self.asked.append((store.name, unit, role_class))
        return SimpleNamespace(store=store.name, role_class=role_class, principal=f"p-{unit}", access_key_id="k")


def _bound(stores_block):
    from auto_research.graph import runtime

    repo = yaml.safe_load((repo_config_dir() / "orchestration.yaml").read_text(encoding="utf-8"))
    config = {**repo, "stores": stores_block} if stores_block is not None else {
        k: v for k, v in repo.items() if k != "stores"}
    runtime.bind_run_stores(config, RUN)
    return runtime, repo


def test_each_unit_gets_the_role_its_definition_names_and_a_unit_naming_none_gets_no_keys():
    from tests.seats import coordinator_definition

    definitions = load_definitions()
    runtime, _ = _bound(None)
    try:
        assert asyncio.run(issue_unit_keys(_Keys(), {"analyst_lead": coordinator_definition()}, None,
                                           stores=runtime.bound_stores())) == {}
    finally:
        runtime.release_run_stores(RUN)
    repo = yaml.safe_load((repo_config_dir() / "orchestration.yaml").read_text(encoding="utf-8"))
    runtime, _ = _bound(repo["stores"])
    keys = _Keys()
    try:
        issued = asyncio.run(issue_unit_keys(keys, {
            "analyst_worker_0": definitions["analyst"], "analyst_lead": coordinator_definition(),
            "reviewer": definitions["reviewer"], "librarian_io": definitions["librarian_io"],
        }, None, stores=runtime.bound_stores()))
    finally:
        runtime.release_run_stores(RUN)
    # Row E1: every team unit holds a store role (the coordinator a producer, user ruling Q6).
    assert keys.asked == [("db", "analyst_worker_0", "producer"), ("db", "analyst_lead", "producer"),
                          ("db", "reviewer", "reader"), ("db", "librarian_io", "reader")]
    assert set(issued) == {"analyst_worker_0", "analyst_lead", "reviewer", "librarian_io"}


def test_a_store_the_run_does_not_bind_is_refused_naming_the_unit():
    # The definition loaded before the run bound other stores (a launch refuses it at unit_definitions).
    worker = load_definitions()["analyst"]
    repo = yaml.safe_load((repo_config_dir() / "orchestration.yaml").read_text(encoding="utf-8"))
    other = [{**repo["stores"][0], "name": "other"}]
    runtime, _ = _bound(other)
    try:
        with pytest.raises(RuntimeError, match=r"include no store 'db', which analyst_worker_0's definition"):
            asyncio.run(issue_unit_keys(_Keys(), {"analyst_worker_0": worker}, None, stores=runtime.bound_stores()))
    finally:
        runtime.release_run_stores(RUN)


# -- the launch check: no reach holds this repository --------------------------------------------


def _check() -> str | None:
    """The production preflight item ``reach_excludes_repo``, run as the launch runs it."""
    from auto_research.preflight import Preflight, PreflightError, build_default_preflight

    checks = Preflight()
    checks.register("reach_excludes_repo", dict(build_default_preflight()._checks)["reach_excludes_repo"])
    try:
        asyncio.run(checks.run_checklist())
    except PreflightError as exc:
        return str(exc)
    return None


def _config_with(tmp_path, monkeypatch, **over) -> None:
    from auto_research.env import RUNTIME_DIR_ENV

    config = tmp_path / "config"
    config.mkdir()
    for name in ("models.yaml", "model_capabilities.yaml"):
        shutil.copy(repo_config_dir() / name, config / name)
    shutil.copytree(repo_config_dir() / "units", config / "units")
    repo = yaml.safe_load((repo_config_dir() / "orchestration.yaml").read_text(encoding="utf-8"))
    (config / "orchestration.yaml").write_text(yaml.safe_dump({**repo, **over}))
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
    monkeypatch.delenv(RUNTIME_DIR_ENV, raising=False)


def test_the_launch_check_passes_on_the_default_config():
    assert _check() is None


@pytest.mark.parametrize("key, where, says", [
    ("papers_dir", lambda repo: repo / "papers", "lies inside this repository"),
    ("runtime_dir", lambda repo: repo / "runtime", "lies inside this repository"),
    ("agent_fs_readonly", lambda repo: [str(repo.parent)], "holds this repository"),
    ("agent_fs_readonly", lambda repo: [str(repo / "src")], "place software: "),
])
def test_a_reach_holding_or_inside_this_repository_fails_the_launch(tmp_path, monkeypatch, key, where, says):
    value = where(repo_root())
    _config_with(tmp_path, monkeypatch, **{key: value if isinstance(value, list) else str(value)})
    message = _check()
    assert message is not None and "reach_excludes_repo" in message and says in message, message


def test_the_installers_allow_list_binds_nothing_so_it_fails_nothing(tmp_path, monkeypatch):
    # `agent_fs_allow` retired at step 3 (L1d): the frozen installer still writes it, nothing reads it.
    _config_with(tmp_path, monkeypatch, agent_fs_allow=[str(repo_root().parent), "/"])
    assert _check() is None


# -- step 5: a child's folder, the network and the environments, enforced outside the model --------


def test_a_childs_own_folder_is_its_instance_folder_under_its_parents(pinned):
    # An instance spawned by analyst_lead's call c1 is ``analyst_lead/c1`` (units.Run); its own place is its folder.
    child = resolve_reach(load_definitions()["analyst"], run_id=RUN, instance="analyst_lead/c1")
    assert child.write == (pinned / "rt" / "runs" / RUN / "analyst_lead" / "c1",)


def test_a_reach_without_network_jails_the_repl_and_shell_without_it_and_an_agent_keeps_its_own(tmp_path, monkeypatch):
    from auto_research.sandbox import jail

    monkeypatch.setattr(jail, "bwrap_path", lambda: "/usr/bin/bwrap")
    for kind in ("repl", "shell"):
        sealed = jail.unit_policy(kind=kind, read=(), tmp=tmp_path / "t", home=tmp_path / kind, network=False)
        assert not sealed.network and "--unshare-net" in jail.jail_argv(sealed)
        assert "--unshare-net" not in jail.jail_argv(jail.unit_policy(kind=kind, read=(), tmp=tmp_path / "t",
                                                                       home=tmp_path / kind))
    # An agent process talks to its model API; an opener never has the network.
    with pytest.raises(ValueError, match="model API"):
        jail.unit_policy(kind="agent", read=(), tmp=tmp_path / "t", home=tmp_path / "a", network=False)
    opener = jail.unit_policy(kind="opener", read=(), tmp=tmp_path / "t", home=None, network=True)
    assert not opener.network


def _repl(tmp_path, reach, catalogue):
    """A REPL (not started) whose default environment is ``ar-analysis`` and whose catalogue is ``catalogue``."""
    from auto_research.sandbox.envs import Environment
    from auto_research.sandbox.persistent import PersistentSandbox

    def environment(name):
        return Environment(name=name, prefix=tmp_path / name, owner="human")

    return PersistentSandbox(tmp_path / "tk", tmp_path / "w", environment=environment("ar-analysis"),
                             environments=lambda: [environment(name) for name in catalogue], reach=reach)


def test_list_env_and_use_env_offer_and_accept_only_the_reachs_environments(tmp_path):
    from auto_research.agents.react import _available_environments, execute_list_env, execute_use_env

    catalogue = ("ar-analysis", "ar-xspec", "astropy")
    limited = _repl(tmp_path, Reach(read=(), write=(tmp_path / "w",), environments=("astropy",)), catalogue)
    # Its own (default) environment always, then the catalogue's the reach names.
    assert [env.name for env in _available_environments(limited)] == ["ar-analysis", "astropy"]
    refused = execute_use_env(limited, {"env": "ar-xspec"})
    assert refused.is_error and "available: ar-analysis, astropy" in refused.text and limited.shell_environment is None
    assert execute_list_env(limited, {"env": "ar-xspec"}).is_error
    assert not execute_use_env(limited, {"env": "astropy"}).is_error and limited.shell_environment == "astropy"
    # An empty list: its default one only. "all" (every shipped executing definition): the whole catalogue.
    alone = _repl(tmp_path, Reach(read=(), write=(tmp_path / "w",), environments=()), catalogue)
    assert [env.name for env in _available_environments(alone)] == ["ar-analysis"]
    every = _repl(tmp_path, Reach(read=(), write=(tmp_path / "w",)), catalogue)
    assert [env.name for env in _available_environments(every)] == list(catalogue)


@pytest.mark.slow
def test_a_repl_whose_reach_has_no_network_runs_without_it(tmp_path):
    """The REPL jailed from ``reach.network``: without it, its tools see the loopback interface alone."""
    import sys

    from auto_research.sandbox import jail
    from auto_research.sandbox.envs import Environment
    from auto_research.sandbox.persistent import PersistentSandbox
    from tests.fixtures.toolkit import commit_root

    if not jail.jail_available()[0]:
        pytest.skip("the OS jail is required and bwrap cannot run here")
    (tmp_path / "toolkit").mkdir()
    (tmp_path / "toolkit" / "nettool.py").write_text(
        "import socket\ndef interfaces():\n    return sorted(name for _, name in socket.if_nameindex())\n")
    init = tmp_path / "init.sh"
    init.write_text("export READY=1\n")
    environment = Environment(name="here", prefix=Path(sys.prefix), activate=init)
    root = commit_root(tmp_path / "toolkit")

    def interfaces(network: bool) -> str:
        work = tmp_path / f"w-{network}"
        sandbox = PersistentSandbox(root, work, environment=environment,
                                    reach=Reach(read=(), write=(work,), network=network))

        async def go():
            try:
                return await sandbox.call_tool("nettool", "interfaces", {})
            finally:
                await sandbox.shutdown()

        result = asyncio.run(go())
        assert result["exit_code"] == 0, result
        return result["stdout"]

    assert interfaces(False) == "['lo']"
    assert interfaces(True) != "['lo']"  # the host's interfaces, as before step 5


def test_the_shell_jail_binds_only_the_environments_the_reach_names(tmp_path, monkeypatch):
    """Step 5 (G1): the environments limit holds in the jail, not only at the tools. A reach naming
    some environments gets the shell (and an SDK agent process, the same ``environment_binds``) only
    those catalogue entries bound; ``all`` keeps the pipeline's whole build folders, so one built
    later in the run is visible."""
    import sys

    from auto_research.env import agent_conda_dir
    from tests.fixtures.reach import own_runtime_dir
    from auto_research.sandbox import jail
    from auto_research.sandbox.envs import Environment
    from auto_research.units.wiring import _builtin_server_config

    own_runtime_dir(monkeypatch, tmp_path / "rt")
    monkeypatch.setattr(jail, "bwrap_path", lambda: "/usr/bin/bwrap")
    init = tmp_path / "init.sh"
    init.write_text("export READY=1\n")
    own = Environment(name="here", prefix=Path(sys.prefix), activate=init)
    others = {name: Environment(name=name, prefix=agent_conda_dir() / "envs" / name, owner="pipeline")
              for name in ("ar-xspec", "ar-other")}
    for env in others.values():
        env.prefix.mkdir(parents=True)

    def bound(environments) -> set[str]:
        work = tmp_path / f"w-{environments}"
        reach = Reach(read=(), write=(work,), environments=environments)
        config = _builtin_server_config(own, tmp_path / "tk", cwd=tmp_path / "run", reach=reach,
                                        tmp=tmp_path / f"t-{environments}", catalogue=lambda: list(others.values()))
        args = config["args"]
        return {args[i + 1] for i, token in enumerate(args) if token == "--ro-bind"}

    limited = bound(("ar-xspec",))
    assert str(others["ar-xspec"].prefix.resolve()) in limited
    assert not {str(others["ar-other"].prefix.resolve()), str((agent_conda_dir() / "envs").resolve())} & limited
    every = bound("all")
    assert str((agent_conda_dir() / "envs").resolve()) in every


def test_a_tested_environment_outside_the_reach_is_named_as_such(tmp_path):
    """Step 5 (G1): routing a toolkit call to its tested environment when the reach names another
    answers that the environment lies outside the unit's reach (never that it was not built)."""
    from types import SimpleNamespace

    from auto_research.agents.react import SandboxToolProvider

    catalogue = ("ar-analysis", "ar-xspec", "astropy")
    sandbox = _repl(tmp_path, Reach(read=(), write=(tmp_path / "w",), environments=("astropy",)), catalogue)
    registry = SimpleNamespace(tool_env=lambda kind: "xspec")
    provider = SandboxToolProvider(registry, sandbox, cwd=tmp_path)
    _, refused, _ = asyncio.run(provider._route_environment("research_toolkit.x_utils.fit", {}, {}))
    assert refused.startswith("Environment ar-xspec lies outside your reach") and "not been built" not in refused
    # A reach naming every environment: a tested one the catalogue lacks is answered as not built.
    registry.tool_env = lambda kind: "missing"
    every = _repl(tmp_path, Reach(read=(), write=(tmp_path / "w",)), catalogue)
    _, unbuilt, _ = asyncio.run(SandboxToolProvider(registry, every, cwd=tmp_path)._route_environment(
        "research_toolkit.x_utils.fit", {}, {}))
    assert "has not been built" in unbuilt

"""``graph.runtime.RunLaunch``: the run's launch step and its end, one seam for ``run_research`` and
for cells that drive roles outside the graph (``tests/live_store.run_stores``)."""

from __future__ import annotations

import asyncio
import types

import pytest

from auto_research.graph import runtime
from auto_research.run_control import RunControl
from auto_research.store import keys
from tests.test_store_servers import SECRETS, _no_dotenv, make_store  # noqa: F401 - fixtures

needs_servers = pytest.mark.skipif(
    not all(__import__("shutil").which(tool) for tool in ("versitygw", "initdb", "pg_ctl")),
    reason="versitygw and Postgres are not installed here")

RUN = "run-launch"


async def _pins_not_under_test(*_args, **_kwargs):
    """The launch's data set pinning (``runtime.bind_run_data_sets``) reads the configured store's catalog
    with its admin login, as ``start_run_stores`` does: a test that stubs the store launch step stubs it
    too, so a deterministic test on the repository's configuration needs no store secret (module
    data_sets: the configured toolkit declares data sets since 2026-12-15)."""


def _declare_store(make_store, tmp_path):
    """A throwaway store declared beside the fixture toolkit (the reconciler judges products against
    the declared toolkits), its buckets made, as the migration makes the real one's."""
    from tests.fixtures import toolkit as fixture

    root = fixture.build_toolkit(tmp_path / "toolkit", env_base="astropy")
    declared = {"name": fixture.TOOLKIT_NAME, "root": str(root), "package_glob": "*_utils",
                "template_package": fixture.PKG_NAME, "authoring_branch": fixture.BRANCH,
                "default_env": fixture.ENV_ID}
    made = make_store(extra_config={"toolkits": [declared]})
    from auto_research.store import launch

    launch.start(made)
    s3 = made.admin_client("s3")
    for bucket in made.buckets:
        s3.create_bucket(Bucket=bucket)
        s3.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
    return made


@needs_servers
def test_a_launch_binds_starts_holds_and_ends(make_store, monkeypatch, tmp_path):
    """Entered: the contract and the stores are bound to the run, the
    store is reconciled under the run's reconciler login, and ``hold`` gives the stop channel the
    keys. Left: every key revoked, contract and stores released."""
    from auto_research import run_lock
    from auto_research.monitor import RunMonitor

    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "runtime"))
    _declare_store(make_store, tmp_path)
    monitor = RunMonitor(jsonl_path=tmp_path / "ledger" / "monitor.jsonl")
    control = RunControl()
    seen: dict = {}

    async def go():
        async with runtime.RunLaunch(RUN, monitor) as launch:
            launch.hold(control)
            seen["held"] = [(c.unit, c.role_class) for c in launch.keys.held()]
            seen["stores_bound"] = RUN in runtime._STORE_RUNS
            seen["contract_bound"] = RUN in runtime._CONTRACT_RUNS
            seen["credentials"] = control.credentials is launch.keys
            seen["keys"] = launch.keys
            seen["locked"] = run_lock.held(RUN)  # review L-1: a launch outside run_research holds the run's lock

    asyncio.run(go())
    assert seen["locked"] and run_lock.gone(RUN)  # released at the end: a later sweep reads it ended
    assert seen["held"] == [(runtime.RECONCILER_UNIT, "reconciler")]
    assert seen["stores_bound"] and seen["contract_bound"] and seen["credentials"]
    assert not seen["keys"].pending()
    assert RUN not in runtime._STORE_RUNS and RUN not in runtime._CONTRACT_RUNS


def test_a_failed_start_ends_the_launch_at_once(monkeypatch, tmp_path):
    """A start that raises (a store not ready) revokes what was issued and releases the contract and
    the stores before the error leaves the block; the block's body never runs."""
    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "runtime"))
    revoked: list[str] = []

    async def failing_start(run_id, held, monitor):
        assert RUN in runtime._STORE_RUNS  # bound before the store is started
        raise RuntimeError("store db is not ready: store_servers: no answer")

    async def revoke_all(self):
        revoked.append(self.run)

    monkeypatch.setattr(runtime, "start_run_stores", failing_start)
    monkeypatch.setattr(keys.RunKeys, "revoke_all", revoke_all)
    body: list[bool] = []

    async def go():
        async with runtime.RunLaunch(RUN, None):
            body.append(True)

    with pytest.raises(RuntimeError, match="not ready"):
        asyncio.run(go())
    assert body == [] and revoked == [RUN]
    assert RUN not in runtime._STORE_RUNS and RUN not in runtime._CONTRACT_RUNS


def test_run_research_takes_its_launch_through_the_seam(monkeypatch, tmp_path):
    """``run_research`` starts its launch with ``RunLaunch.start`` and, when the preflight refuses,
    ends it (keys revoked, contract and stores released) before the refusal leaves the run."""
    from auto_research import preflight

    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "runtime"))
    calls: list[str] = []
    bound: list[bool] = []

    async def started(run_id, held, monitor):  # the store servers are not under test here
        bound.append(RUN in runtime._STORE_RUNS and RUN in runtime._CONTRACT_RUNS)

    class Recorded(runtime.RunLaunch):
        async def start(self):
            calls.append("start")
            return await super().start()

        async def end(self):
            calls.append("end")
            await super().end()

    monkeypatch.setattr(runtime, "bind_run_data_sets", _pins_not_under_test)
    monkeypatch.setattr(runtime, "start_run_stores", started)

    async def refuse(**_):
        calls.append("preflight")
        raise preflight.PreflightError("refused for the test")

    monkeypatch.setattr(runtime, "RunLaunch", Recorded)
    monkeypatch.setattr(runtime, "run_preflight", refuse)
    with pytest.raises(preflight.PreflightError, match="refused for the test"):
        asyncio.run(runtime.run_research("a question", run_id=RUN, human_channel="none"))
    assert calls == ["start", "preflight", "end"]
    assert bound == [True], "the launch did not bind the run's contract and stores before starting its stores"
    assert RUN not in runtime._STORE_RUNS and RUN not in runtime._CONTRACT_RUNS


def test_a_launch_whose_store_does_not_answer_its_data_set_pins_records_store_launch_error(make_store, monkeypatch,
                                                                                         tmp_path):
    """Review L8: a fresh launch pins its toolkits' data sets from the store's catalog; a store that does
    not answer (here declared, its servers never started: the catalog connection's own signal, after
    ``store_catalog_retry_s``) is recorded ``store.launch.error`` and raised, and the launch ends."""
    import json

    from auto_research.monitor import RunMonitor
    from auto_research.store.records import StoreUnreachable
    from tests.fixtures import toolkit as fixture
    from tests.test_store_servers import set_settings
    from tests.test_toolkit_contract import _declare_data_sets

    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "runtime"))
    root = fixture.build_toolkit(tmp_path / "toolkit", env_base="astropy")
    _declare_data_sets(root, "demo_rows")
    make_store(extra_config={"toolkits": [{
        "name": fixture.TOOLKIT_NAME, "root": str(root), "package_glob": "*_utils",
        "template_package": fixture.PKG_NAME, "authoring_branch": fixture.BRANCH, "default_env": fixture.ENV_ID}]})
    set_settings(store_catalog_retry_s=0.5, store_connect_timeout_s=0.5)

    async def started(run_id, held, monitor):  # the store's start is not under test: it never answers
        return None

    monkeypatch.setattr(runtime, "start_run_stores", started)
    ledger = tmp_path / "ledger" / "monitor.jsonl"

    async def go():
        async with runtime.RunLaunch(RUN, RunMonitor(jsonl_path=ledger)):
            pass

    with pytest.raises(StoreUnreachable):
        asyncio.run(go())
    events = [json.loads(line) for line in ledger.read_text().splitlines()]
    (error,) = [e for e in events if e["event"] == "store.launch.error"]
    assert error["level"] == 1 and "data sets could not be pinned" in error["summary"], error
    assert RUN not in runtime._CONTRACT_RUNS and RUN not in runtime._STORE_RUNS


def test_the_live_cells_take_their_launch_through_the_seam():
    """``tests/live_store.run_stores`` calls ``RunLaunch`` and restates none of its steps (user rule
    2026-10-28: tests use module endpoints, never a hand-rolled equivalent)."""
    import ast
    from pathlib import Path

    tree = ast.parse((Path(__file__).with_name("live_store.py")).read_text(encoding="utf-8"))
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_stores")
    called = {c.func.id if isinstance(c.func, ast.Name) else getattr(c.func, "attr", "")
              for c in ast.walk(node) if isinstance(c, ast.Call)}
    assert "RunLaunch" in called
    restated = called & {"load_orchestration_config", "bind_run_contract", "bind_run_stores",
                         "start_run_stores", "revoke_all", "release_run_contract", "release_run_stores"}
    assert not restated, f"run_stores restates the launch: {sorted(restated)}"


@needs_servers
def test_a_store_that_cannot_serve_is_store_not_ready_and_a_reconciler_fault_is_itself(make_store, monkeypatch,
                                                                                       tmp_path):
    """``start_run_stores`` raises ``StoreNotReady`` only for servers that do not answer (the
    preflight's ``store_servers`` words). A running store without its buckets is a plain
    ``RuntimeError`` (``store_buckets``), and so is a fault of the launch step's own code (the
    reconciler), which comes through as itself; neither is ever a store refusal. (Which of
    ``launch.start`` or ``store_servers`` names the gateway is pinned in ``test_store_servers``.)"""
    import yaml

    from auto_research.config_paths import orchestration_yaml
    from auto_research.monitor import RunMonitor
    from auto_research.store import launch, reconcile
    from tests.fixtures import toolkit as fixture

    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "runtime"))
    root = fixture.build_toolkit(tmp_path / "toolkit", env_base="astropy")
    declared = {"name": fixture.TOOLKIT_NAME, "root": str(root), "package_glob": "*_utils",
                "template_package": fixture.PKG_NAME, "authoring_branch": fixture.BRANCH,
                "default_env": fixture.ENV_ID}
    made = make_store(extra_config={"toolkits": [declared]})
    orch = yaml.safe_load(orchestration_yaml().read_text())
    monitor = RunMonitor(jsonl_path=tmp_path / "ledger" / "monitor.jsonl")
    held = keys.RunKeys(RUN)
    runtime.bind_run_stores(orch, RUN)
    try:
        with pytest.raises(RuntimeError, match="store db is not ready: store_buckets") as raised:
            asyncio.run(runtime.start_run_stores(RUN, held, monitor))
        assert not isinstance(raised.value, runtime.StoreNotReady)
        import os
        import signal

        from tests.test_store_servers import set_settings

        # The S3 gateway not serving (stopped: its port accepts, nothing answers); launch.start waits
        # store_ready_timeout_s for a running set to serve: 1 s here, not the full 30 s.
        gateway = launch.status(made)["pids"]["gateway"]
        set_settings(store_ready_timeout_s=1, store_connect_timeout_s=0.5)
        os.kill(gateway, signal.SIGSTOP)
        try:
            with pytest.raises(runtime.StoreNotReady, match="S3 gateway"):  # launch.start or store_servers
                asyncio.run(runtime.start_run_stores(RUN, held, monitor))
        finally:
            os.kill(gateway, signal.SIGCONT)
        s3 = made.admin_client("s3")
        for bucket in made.buckets:
            s3.create_bucket(Bucket=bucket)
            s3.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})

        async def broken(*args, **kwargs):
            raise TypeError("a reconciler fault")

        monkeypatch.setattr(reconcile, "reconcile", broken)
        with pytest.raises(TypeError, match="a reconciler fault") as raised:
            asyncio.run(runtime.start_run_stores(RUN, held, monitor))
        assert not isinstance(raised.value, runtime.StoreNotReady)
    finally:
        asyncio.run(held.revoke_all())
        runtime.release_run_stores(RUN)
        launch.stop(made)


def _must_not_skip(fn, *args):
    """``fn(*args)``, with a skip it raises turned into a failure: a skip escaping a ``pytest.raises``
    would read as a skipped test, hiding the property it breaks."""
    try:
        return fn(*args)
    except pytest.skip.Exception as exc:
        pytest.fail(f"skipped where the cell must fail or run: {exc}")


def test_the_live_cells_skip_on_a_store_that_is_not_ready_and_fail_on_anything_else(monkeypatch, tmp_path):
    """``tests/live_store`` (main's rulings): a store absent from this host (admin variables unset,
    its root missing) and servers that do not start or answer (``StoreNotReady``) skip the cell with
    the store's own message before the body runs. A configuration defect (``health.config_defects``,
    checked first, even for an absent store; a block that does not parse), any other failure of the
    launch, and any failure of the body fail it."""
    from types import SimpleNamespace

    from auto_research.store import config as store_config
    from auto_research.store import health
    from tests import live_store

    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "runtime"))
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    body: list[bool] = []

    async def cell(fail_in_body=False):
        async with live_store.run_stores(RUN, None):
            body.append(True)
            if fail_in_body:
                raise runtime.StoreNotReady("raised by the body, not by the launch")

    def unset():
        raise RuntimeError("set AR_DB_S3_KEY_ID in .env (the store's admin secrets)")

    absent = SimpleNamespace(name="db", admin_env=SimpleNamespace(values=unset))
    present = SimpleNamespace(name="db", admin_env=SimpleNamespace(values=lambda: {}))
    real_stores = store_config.stores

    def declared(*stores):  # what the store checks read; a run still binds the configuration's
        return lambda config=None: list(stores) if config is None else real_stores(config)

    def declare(*stores):  # store.config's reader and the one health imported
        monkeypatch.setattr(store_config, "stores", declared(*stores))
        monkeypatch.setattr(health, "stores", declared(*stores))

    # Absent: skipped, with the store's own words.
    declare(absent)
    with pytest.raises(pytest.skip.Exception, match="absent from this host.*AR_DB_S3_KEY_ID"):
        asyncio.run(cell())
    with pytest.raises(pytest.skip.Exception, match="absent from this host"):
        live_store.require_store()
    missing = store_config.LocalStore(
        name="db", kind="local", root=tmp_path / "no_root", state_dir=tmp_path / "no_state",
        socket_dir=tmp_path / "s", ports={"s3": 18970, "iam": 18976, "catalog": 18932}, buckets=["ixpe"],
        admin_env={"s3_access_key": "T_S3_KEY", "s3_secret_key": "T_S3_SECRET", "catalog_password": "T_PG_PASSWORD"})
    declare(missing)
    with pytest.raises(pytest.skip.Exception, match="root .*no_root does not exist"):
        live_store.require_store()

    # A defect fails, even when the store is absent too: the real check, no default store declared.
    other = SimpleNamespace(name="elsewhere", admin_env=SimpleNamespace(values=unset))
    declare(other)
    with pytest.raises(pytest.fail.Exception, match="defective.*no store is named 'db'"):
        _must_not_skip(asyncio.run, cell())
    with pytest.raises(pytest.fail.Exception, match="defective.*no store is named 'db'"):
        _must_not_skip(live_store.require_store)

    def unparsable(config=None):
        raise ValueError("stores: entry 1 lacks 'kind'")

    monkeypatch.setattr(store_config, "stores", unparsable)
    monkeypatch.setattr(health, "stores", unparsable)
    with pytest.raises(ValueError, match="lacks 'kind'"):
        _must_not_skip(live_store.require_store)

    # Present and well-formed from here on; store_config itself is not under test below.
    declare(present)
    monkeypatch.setattr(health, "check_store_config", lambda: None)

    async def not_ready(run_id, held, monitor):
        raise runtime.StoreNotReady("store db is not ready: store_servers: not answering: gateway")

    monkeypatch.setattr(runtime, "bind_run_data_sets", _pins_not_under_test)
    monkeypatch.setattr(runtime, "start_run_stores", not_ready)
    with pytest.raises(pytest.skip.Exception, match="launch step.*store_servers: not answering"):
        asyncio.run(cell())
    with pytest.raises(pytest.skip.Exception, match="launch step.*store_servers: not answering"):
        live_store.require_store()
    assert body == []

    async def faulty(run_id, held, monitor):  # a running store whose catalog has another schema
        raise RuntimeError("store db is not ready: store_catalog: schema version 3, this code reads 4")

    monkeypatch.setattr(runtime, "start_run_stores", faulty)
    with pytest.raises(RuntimeError, match="store_catalog"):
        _must_not_skip(asyncio.run, cell())
    with pytest.raises(RuntimeError, match="store_catalog"):
        _must_not_skip(live_store.require_store)

    async def ready(run_id, held, monitor):
        return None

    monkeypatch.setattr(runtime, "start_run_stores", ready)
    with pytest.raises(runtime.StoreNotReady, match="raised by the body"):
        _must_not_skip(asyncio.run, cell(fail_in_body=True))
    assert body == [True]
    _must_not_skip(live_store.require_store)  # ready: no skip
    assert RUN not in runtime._STORE_RUNS and RUN not in runtime._CONTRACT_RUNS


def test_wire_unit_issues_the_leads_login_and_gives_it_productions_tools(monkeypatch, tmp_path):
    """``units.wiring.wire_unit`` issues the lead's own login into the run's keys (its definition's
    ``reach.stores``, against the run's bound stores), with which it reads the store's records, and wires
    its execution backend, whose turn source holds production's web source (row E1: every team unit
    executes; that ``run_research`` wires its lead through it is driven in
    ``tests/test_role_wiring_seams.py``)."""

    from auto_research.sources import WebSource
    from auto_research.units import wiring

    class _Login:
        store = "db"

        def env(self) -> dict:  # the keys its REPL's environment holds
            return {}

    issued: list[tuple] = []

    async def issue(keys, units, monitor, *, stores):
        issued.append((keys, tuple(units), tuple(d.name for d in units.values()), stores))
        return {next(iter(units)): _Login()}

    monkeypatch.setattr(wiring, "issue_unit_keys", issue)
    view = types.SimpleNamespace(current_version=lambda *record: "v1")  # its view of the store's records (RC0)
    monkeypatch.setattr(wiring, "run_reconciler", lambda keys, store: None)
    monkeypatch.setattr(wiring, "store_records", lambda login, reconciler: view if isinstance(login, _Login) else None)
    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "runtime"))

    from auto_research.agents.roles import AnalystAgent

    class _NoModel:  # never called: wiring makes no model call
        provider = "anthropic"
        model = "stand-in"

    from tests.seats import coordinator_definition

    lead, held, bound = AnalystAgent(model=_NoModel()), object(), ("the run's stores",)
    lead.definition = coordinator_definition()  # the default topology's coordinating seat (its edits)
    run = wiring.RunContext(run_id="r1", keys=held, stores=bound)
    asyncio.run(wiring.wire_unit(lead, "analyst_lead", run))
    assert issued == [(held, ("analyst_lead",), ("analyst",), bound)]
    assert lead.agent_key == "analyst_lead"
    assert lead.store_records is view
    source = lead.execution_source()
    assert isinstance(source.web_source, WebSource) and source.store_records is view
    assert dict(source.store_roles) == {"db": "producer"}  # a coordinating analyst is a plain analyst (Q6)
    assert not {"list_dir", "catalog_query"} & {d["name"] for d in source.tool_definitions()}


#: Live modules that build an `AnalystAgent` for something other than a lead's turn, with why:
#: they drive `_react` itself over a tool provider of their own, or only read the built prompt.
_LEAD_SHELLS = {
    "test_live_read_file.py": "drives the lead's `_react` paging over a recording read provider",
    "test_live_blue_channel.py": "the quick channel's ping matrix: every seat on one channel with ping tools",
    "test_live_red_coder_pressure.py:test_the_pressure_reaches_the_lead_and_the_coder_only":
        "reads the built prompt; no model is called",
    # Step 6a row S: one analyst class, so a working analyst driven over a provider of its own is no lead.
    "test_live_injection_race.py:_worker": "a working analyst's `_react` over the deferred registry surface",
    "test_live_session_compaction.py:test_live_one_seat_two_turns_compactions_lose_no_figure":
        "a working analyst's two turns over a recording provider",
}
_SEAM_FIELDS = {"agent_key", "report_dir", "tools", "receipts", "receipt_source", "monitor", "run_control"}


def test_every_live_lead_is_wired_by_wire_unit():
    """Main's ruling (S13a): a live cell that drives a real analyst lead gets exactly run_research's
    lead wiring, through `units.wiring.wire_unit`, and restates none of it (no `readonly_tools_for` or
    `issue_unit_keys` of its own, no seam-owned field set on the lead). Since step 6a row LV2 the
    coordinator cells run on the team harness (`tests/live_team.py`, guarded by
    `test_role_wiring_seams.py` `_TEAM_CELLS`) and build no analyst here, so fewer cells do."""
    import ast
    from pathlib import Path

    problems: list[str] = []
    seen = 0
    for path in sorted(Path(__file__).parent.glob("test_live_*.py")):
        if path.name in _LEAD_SHELLS:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in tree.body:
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or \
                    f"{path.name}:{fn.name}" in _LEAD_SHELLS:
                continue
            calls = {c.func.id if isinstance(c.func, ast.Name) else getattr(c.func, "attr", "")
                     for c in ast.walk(fn) if isinstance(c, ast.Call)}
            if "AnalystAgent" not in calls:
                continue
            seen += 1
            where = f"{path.name}:{fn.name}"
            if "wire_unit" not in calls:
                problems.append(f"{where} builds a lead and never calls wire_unit")
            problems += [f"{where} calls {name}" for name in
                         sorted(calls & {"readonly_tools_for", "issue_unit_keys"})]
            for node in ast.walk(fn):
                targets = node.targets if isinstance(node, ast.Assign) else \
                    [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign)) else []
                problems += [f"{where} sets lead.{t.attr} (line {node.lineno})" for t in targets
                             if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name)
                             and t.value.id == "lead" and t.attr in _SEAM_FIELDS]
    assert seen >= 4, f"the guard found only {seen} analyst builders: it no longer reads the live cells"
    assert not problems, problems


def test_the_preflight_reads_each_seat_of_the_launchs_topology_beside_the_templates(monkeypatch, tmp_path):
    """Main's ruling (row 6a S): the launch checks reading grants run over the topology's seats, their
    edits included. ``run_research`` on the configured default topology holds its seats for the preflight
    (``units.definitions.launch_seats``): the coordinator's coding pipeline grant, a seat edit no template
    holds, is what the checks read, on the member its seat names."""
    from auto_research import preflight
    from auto_research.units.definitions import launch_definitions, load_definitions

    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "runtime"))

    async def started(run_id, held, monitor):  # the store servers are not under test here
        return None

    monkeypatch.setattr(runtime, "bind_run_data_sets", _pins_not_under_test)
    monkeypatch.setattr(runtime, "start_run_stores", started)
    read: list[dict] = []

    async def refuse(**_):
        read.append(launch_definitions())
        raise preflight.PreflightError("refused for the test")

    monkeypatch.setattr(runtime, "run_preflight", refuse)
    with pytest.raises(preflight.PreflightError, match="refused for the test"):
        asyncio.run(runtime.run_research("a question", run_id=RUN, human_channel="none"))
    (definitions,) = read
    assert not [d for d in load_definitions().values() if d.author_toolkit], "no template holds the grant"
    lead = definitions["seat analyst_lead"]
    assert lead.author_toolkit == "research_toolkit" and lead.model == "analyst/claude_opus_5"
    assert {"seat reviewer", "seat librarian_io", "analyst", "reviewer"} <= set(definitions)
    assert "seat analyst_lead" not in launch_definitions(), "held for the preflight only"


def test_the_decorrelation_check_refuses_the_default_topologys_coordinator_on_its_co_leads_vendor(
        monkeypatch, tmp_path):
    """The default topology's coordinator holds the coding pipeline as a seat edit: over the templates
    alone the decorrelation check would pass vacuously; over the launch's seats it refuses a co-lead of
    the coordinator's own vendor (co-lead != holder, CLAUDE.md §9.7 Kind B)."""
    import yaml

    from auto_research.config_paths import CONFIG_DIR_ENV, repo_config_dir
    from auto_research.graph.runtime import launch_topology
    from auto_research.sandbox.review import PipelineVendorRefused, check_author_reviewer_decorrelation
    from auto_research.schemas.topology import default_topology
    from auto_research.schemas.unit import UnitDefinition
    from auto_research.units.definitions import definition_of, launch_seats
    from tests.fixtures.toolkit import copy_repo_config

    config = copy_repo_config(tmp_path / "config")
    (config / "orchestration.yaml").write_bytes((repo_config_dir() / "orchestration.yaml").read_bytes())
    models = yaml.safe_load((config / "models.yaml").read_text(encoding="utf-8"))
    holder = next(m for m in models["roles"]["analyst"]["members"])  # the coordinator's (its role's first)
    models["roles"]["analyst_colead"]["members"] = [{**holder, "name": "same_vendor"}]
    (config / "models.yaml").write_text(yaml.safe_dump(models, sort_keys=False), encoding="utf-8")
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))

    seats = {seat.name: UnitDefinition.model_validate({**definition_of(seat.definition).model_dump(mode="json"),
                                                       **seat.edits})
             for seat in launch_topology(default_topology()).seats}
    check_author_reviewer_decorrelation()  # the templates alone: no grant, nothing refused
    with launch_seats(seats), pytest.raises(PipelineVendorRefused, match="analyst_lead"):
        check_author_reviewer_decorrelation()

"""Row T1 (module unit_repl, user ruling 2026-12-04 2; Q2, Q3, Q4, Q8, Q11): a unit may hold several
toolkits. The definition names them (``toolkits``), the run's contract holds each one's root; the first
named is the unit's default (its shell, default REPL and SDK process start in its ``default_env``).
Inside a unit, one REPL per (toolkit, environment), each on its own pinned view, with its own
``AR_TOOLKIT_COMMIT``; a tool runs in its owner toolkit's REPL, a package naming no environment in its
own toolkit's ``default_env``; each receipt stamps its toolkit and commit. A landing moves only its
toolkit's view. ``reach_excludes_other_toolkits`` retires (reading another toolkit is navigation);
``LEDGER_FORMAT`` 7 (``unit.turn.start`` ``toolkits``, ``unit.toolkit.view`` per toolkit).

Built on the two-toolkit scaffold of ``tests/test_toolkits_per_unit.py`` (one scaffold)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import shutil
from pathlib import Path

import pytest

from auto_research import toolkit_contract
from tests.fixtures import toolkit as fixture
from tests.test_toolkits_per_unit import (  # noqa: F401 - fixtures and the scaffold
    A_CONTRACT,
    B_CONTRACT,
    BETA,
    BETA_ENV,
    BETA_PKG,
    WORKER_B,
    _check,
    _entry,
    _need_jail,
    build_mini,
    configure,
    two_toolkits,
)

STAMP_PKG = "stamp_utils"

_STAMP_LIB = '''\
"""What the process a tool runs in was started with (standard library only)."""
import os
import sys


def stamp(path):
    """The toolkit commit and the environment this tool's process holds."""
    return {"stdout": f"STAMP:{os.environ.get('AR_TOOLKIT_COMMIT')}:{sys.prefix}:END"}
'''


def add_stamp_package(root: Path) -> str:
    """A second package in the toolkit at ``root`` that names no environment (its ``tool_config.yaml``
    names none), whose one tool prints the commit and prefix of its process; committed. Its HEAD."""
    pkg = root / STAMP_PKG
    for sub in ("lib", "skills"):
        (pkg / sub).mkdir(parents=True)
        (pkg / sub / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__init__.py").write_text(f"from {STAMP_PKG}.skills import TOOL_MANIFEST\n", encoding="utf-8")
    (pkg / "lib" / "words.py").write_text(_STAMP_LIB, encoding="utf-8")
    (pkg / "skills" / "__init__.py").write_text(
        "TOOL_MANIFEST: dict = {\n" + _entry(BETA, STAMP_PKG, "stamp", "stamp") + "}\n", encoding="utf-8")
    (pkg / "tool_config.yaml").write_text("{}\n", encoding="utf-8")
    (pkg / "README.md").write_text(f"# {STAMP_PKG}\n\nStamps its process.\n", encoding="utf-8")
    fixture.git(root, "add", "-A")
    fixture.git(root, "commit", "-qm", "stamp package")
    return fixture.git(root, "rev-parse", "HEAD").strip()


@pytest.fixture
def one_unit_two_toolkits(tmp_path, configure):
    """``(a, b)``: both toolkits declared, ``analyst_worker_b`` naming research_toolkit first (its
    default), then beta_toolkit; beta holds a package naming no environment."""
    a = fixture.build_toolkit(tmp_path / "toolkit_a", env_base=fixture_env_base())
    b = build_mini(tmp_path / "toolkit_b")
    add_stamp_package(b)
    configure(A_CONTRACT(a), B_CONTRACT(b), worker_b=[fixture.TOOLKIT_NAME, BETA])
    return a, b


def fixture_env_base() -> str:
    from tests.test_toolkits_per_unit import ANALYSIS_PREFIX

    return ANALYSIS_PREFIX.name


# ── the launch and the contract ──────────────────────────────────────────────


def test_the_launch_accepts_a_unit_naming_two_toolkits(one_unit_two_toolkits):
    _check("toolkit_grants")()


def test_a_units_toolkits_are_its_named_contracts_the_first_its_default(one_unit_two_toolkits):
    from auto_research.units.definitions import definition_of

    contracts = toolkit_contract.unit_toolkits(definition_of(WORKER_B))
    assert [c.name for c in contracts] == [fixture.TOOLKIT_NAME, BETA]


def test_a_named_toolkit_that_is_not_a_checkout_still_refuses_the_launch(tmp_path, configure):
    """Guard: lifting "exactly one" keeps every refusal of a name that is not a toolkit."""
    a = fixture.build_toolkit(tmp_path / "a", env_base=fixture_env_base())
    b = build_mini(tmp_path / "b")
    shutil.rmtree(b / ".git")
    configure(A_CONTRACT(a), B_CONTRACT(b), worker_b=[fixture.TOOLKIT_NAME, BETA])
    with pytest.raises(RuntimeError, match=rf"toolkit {BETA} \({re.escape(str(b))}\) is not a git checkout"):
        _check("toolkit_grants")()


def test_reading_another_toolkit_is_no_longer_refused_at_launch():
    from auto_research.preflight import build_default_preflight
    from auto_research.units import reach

    assert "reach_excludes_other_toolkits" not in dict(build_default_preflight()._checks)
    assert not hasattr(reach, "check_reach_excludes_other_toolkits")


def test_the_ledger_format_is_7():
    from auto_research.monitor.events import LEDGER_FORMAT

    assert LEDGER_FORMAT == 7


# ── the registry pins each toolkit's view ────────────────────────────────────


def test_a_registry_pins_each_toolkits_view_and_moves_only_the_one_that_changed(one_unit_two_toolkits, tmp_path, monkeypatch):
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.provenance.capture import toolkit_commit
    from auto_research.sandbox.registry import ToolkitRegistry

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    a, b = one_unit_two_toolkits
    registry = ToolkitRegistry([toolkit_contract.toolkit_named(fixture.TOOLKIT_NAME), toolkit_contract.toolkit_named(BETA)])
    heads = {fixture.TOOLKIT_NAME: toolkit_commit(a), BETA: toolkit_commit(b)}
    assert sorted(registry.pin(heads, owner="t1-test")) == sorted(heads)
    assert registry.pin(heads, owner="t1-test") == []
    (b / BETA_PKG / "README.md").write_text("# moved\n", encoding="utf-8")
    fixture.git(b, "commit", "-qam", "moved")
    assert registry.pin({**heads, BETA: toolkit_commit(b)}, owner="t1-test") == [BETA]
    assert f"{BETA}.{STAMP_PKG}.stamp" in registry.list_tools()
    assert any(t.startswith(f"{fixture.TOOLKIT_NAME}.") for t in registry.list_tools())


# ── one unit runs both (slow: jailed REPLs) ──────────────────────────────────


class _Caller:
    """The unit's model (outside the code under test): calls each tool named by its suffix in turn,
    keeps what each result said, files a report citing the first and ends the turn."""

    def __init__(self, calls: list[tuple[str, dict]]):
        from types import SimpleNamespace

        self.config = SimpleNamespace(model="scripted")
        self.calls, self.offered, self.seen, self._turn = calls, [], [], 0

    async def call(self, messages, *, tools=None, **_kwargs):
        from auto_research.models import ModelResponse, ToolCall

        transcript = str(messages)
        self.seen.append(transcript)
        if self._turn == 0:
            self.offered = [t["name"] for t in tools or ()]
        self._turn += 1
        if self._turn <= len(self.calls):
            suffix, arguments = self.calls[self._turn - 1]
            name = next(n for n in self.offered if n.endswith(suffix))
            return ModelResponse(content="", stop="tool_use",
                                 tool_calls=[ToolCall(id=f"c{self._turn}", name=name, arguments=arguments)])
        if self._turn == len(self.calls) + 1:
            first = re.findall(r"\[receipt ([\w.-]+:r\d+)", transcript)[-1]  # the last call's: a toolkit result
            return ModelResponse(content="", stop="tool_use", tool_calls=[ToolCall(
                id=f"c{self._turn}", name="write_report", arguments={"content": (
                    "# summary\nBoth toolkits ran.\n# status\nsucceeded\n"
                    f"# findings\n- The count is in the tool's result {{{{{first}}}}}.\n")})])
        return ModelResponse(content="", stop="tool_use", tool_calls=[
            ToolCall(id=f"c{self._turn}", name="turn_end", arguments={"summary": "reported"})])


@pytest.mark.slow
def test_one_unit_runs_a_tool_of_each_toolkit_in_its_own_repl(one_unit_two_toolkits, tmp_path, monkeypatch):
    """One analyst naming research_toolkit then beta_toolkit, wired by production's ``wire_seats``: it
    is offered both toolkits' tools; each result is evidence stamped with its own toolkit and commit;
    beta's package naming no environment runs in beta's default environment, in a process holding
    beta's commit; the unit's own REPL and shell start in research_toolkit's default; ``list_env``
    lists both toolkits' environments; the turn start records each toolkit's commit; a landing on
    beta moves beta's view alone."""
    from auto_research.agents.roles import AnalystAgent, LibrarianIOAgent, ReviewerAgent
    from auto_research.config_paths import load_orchestration_config
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.graph.runtime import RunSeats, prepare_run_environments, wire_seats
    from auto_research.monitor import RunMonitor
    from auto_research.provenance import ReceiptStore
    from auto_research.provenance.capture import toolkit_commit
    from auto_research.provenance.store import is_evidence
    from auto_research.run_control import RunControl
    from auto_research.sandbox.workspace import run_dir
    from auto_research.storage import Storage
    from auto_research.units.pipeline import CHAIN_NOTICE
    from tests.doubles import NoCallModel
    from tests.seats import no_call_lead, stand_in, worker_topology

    _need_jail()
    a, b = one_unit_two_toolkits
    head_a, head_b = toolkit_commit(a), toolkit_commit(b)
    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    run_id = "t1-two-toolkits"
    inputs = run_dir(run_id) / "inputs"
    inputs.mkdir(parents=True)
    product, text = inputs / "product.csv", inputs / "notes.txt"
    product.write_text("obsid,low_counts,high_counts,pa_deg,pa_err_deg\ns1,400.0,900.0,20.0,2.0\n"
                       "s2,500.0,700.0,26.0,3.0\n", encoding="utf-8")
    text.write_text("one two three four five\n", encoding="utf-8")
    model = _Caller([("_count_rows", {"csv_path": str(product), "label": "kept",
                                      "min_counts": {"value": 1250, "reason": "the brighter row only"}}),
                     ("_count_words", {"path": str(text)}),
                     ("_stamp", {"path": str(text)})])

    async def go():
        orch = load_orchestration_config()
        monitor = RunMonitor(chatter=10, jsonl_path=tmp_path / "monitor.jsonl", run_id=run_id)
        settings, error = await prepare_run_environments(run_id, orch, monitor)
        assert error is None, error
        worker = AnalystAgent(model=model, monitor=monitor)
        stand_in(monkeypatch, reviewer=ReviewerAgent(model=NoCallModel(), monitor=monitor),
                 librarian_io=LibrarianIOAgent(model=NoCallModel(), storage=Storage(), monitor=monitor),
                 analyst_lead=no_call_lead(), analyst_worker_0=worker)
        topology = worker_topology(1, keep_models=True)
        topology = topology.model_copy(update={"seats": tuple(
            s.model_copy(update={"edits": {**s.edits, "toolkits": [fixture.TOOLKIT_NAME, BETA]}})
            if s.name == "analyst_worker_0" else s for s in topology.seats)})
        seats, closing = RunSeats(), contextlib.AsyncExitStack()
        async with closing:
            await wire_seats(seats, topology=topology, run_id=run_id, orch=orch, keys=None, monitor=monitor,
                             run_control=RunControl(ledger=monitor), sandbox_settings=settings, closing=closing)
            unit = seats.units["analyst_worker_0"]
            listed = {e.name: e for e in unit.sandbox.environments()}
            report = await unit.run_brief("Count the files.", sender="analyst_lead")
            default_env = unit.sandbox.environment.name
            # A landing on beta: its notice, then the unit's next fresh turn takes it.
            (b / BETA_PKG / "README.md").write_text("# moved\n", encoding="utf-8")
            fixture.git(b, "commit", "-qam", "moved")
            await monitor.record("analyst", CHAIN_NOTICE, level=4, summary="notice", actor="analyst_lead",
                                 data={"toolkit": BETA, "holder": "analyst_lead", "text": "landed on beta"})
            told = await unit.take_toolkit()
        return report, listed, default_env, told

    report, listed, default_env, told = asyncio.run(go())
    assert report.status == "succeeded", report
    assert any(n.startswith("research_toolkit_") for n in model.offered)
    assert any(n.startswith("beta_toolkit_") for n in model.offered)
    # list_env: both toolkits' environments; the unit's own REPL and shell in the first toolkit's default.
    assert {f"ar-{fixture.ENV_ID}", f"ar-{BETA_ENV}"} <= set(listed), sorted(listed)
    assert default_env == f"ar-{fixture.ENV_ID}"
    # Each result: evidence under its own toolkit and commit.
    store = ReceiptStore.for_run(run_dir(run_id))
    results = [r for r in store.receipts(source="analyst_worker_0") if r.kind == "result"]
    by_toolkit = {}
    for receipt in results:
        by_toolkit.setdefault(receipt.toolkit, []).append(receipt)
        assert is_evidence(receipt), receipt
    assert sorted(by_toolkit) == [BETA, fixture.TOOLKIT_NAME], by_toolkit
    assert {r.toolkit_commit for r in by_toolkit[fixture.TOOLKIT_NAME]} == {head_a}
    assert {r.toolkit_commit for r in by_toolkit[BETA]} == {head_b}
    # Beta's package naming no environment ran in beta's default, in a process holding beta's commit.
    stamp = re.search(r"STAMP:([^:]*):([^:]*):END", "".join(model.seen))
    assert stamp, "the stamp tool's result never reached the model"
    assert stamp.group(1) == head_b
    assert Path(stamp.group(2)).resolve() == Path(listed[f"ar-{BETA_ENV}"].prefix).resolve()
    # The turn start records each toolkit's commit; the landing moved beta's view alone.
    ledger = [json.loads(line) for line in (tmp_path / "monitor.jsonl").read_text().splitlines()]
    starts = [e for e in ledger if e["event"] == "unit.turn.start" and e["actor"] == "analyst_worker_0"]
    assert starts and starts[0]["data"]["toolkits"] == {fixture.TOOLKIT_NAME: head_a, BETA: head_b}
    moved = [e["data"]["toolkit"] for e in ledger if e["event"] == "unit.toolkit.view"
             and e["actor"] == "analyst_worker_0"]
    assert moved == [BETA], moved
    assert told == ["landed on beta"]


# ── row O1-fix (main's rulings on T1's and E1's reviews, 2026-12-04) ─────────

GAMMA, GAMMA_PKG, GAMMA_ENV = "gamma_toolkit", "gamma_utils", "gamma"


def test_the_toolkits_a_unit_reaches_are_its_own_its_childrens_and_its_spawnables(tmp_path, configure):
    """E1-F4 (modified): the set ``pipeline_target_problem`` reads, as one function: the toolkits the unit
    runs (no runner named), then those a child or a definition its grant may spawn runs (named by who
    runs them); a declared toolkit no reachable unit runs is left out."""
    from auto_research.units.definitions import definition_of, toolkits_reached

    a = fixture.build_toolkit(tmp_path / "a", env_base=fixture_env_base())
    b = build_mini(tmp_path / "b")
    c = build_mini(tmp_path / "c", toolkit=GAMMA, package=GAMMA_PKG, env=GAMMA_ENV)
    configure(A_CONTRACT(a), B_CONTRACT(b), {**B_CONTRACT(c), "name": GAMMA, "template_package": GAMMA_PKG,
                                            "default_env": GAMMA_ENV})
    holder = definition_of("analyst").model_copy(update={"grant": definition_of("analyst").grant.model_copy(
        update={"spawn": (WORKER_B,)})})
    assert toolkits_reached(holder) == {fixture.TOOLKIT_NAME: (), BETA: (WORKER_B,)}
    assert toolkits_reached(holder.model_copy(update={"grant": None}), children=[definition_of(WORKER_B)]) == {
        fixture.TOOLKIT_NAME: (), BETA: (WORKER_B,)}


@pytest.mark.slow
def test_a_units_environments_tools_and_shell_across_its_toolkits(one_unit_two_toolkits, tmp_path, monkeypatch):
    """T1-F4, F9 and D5, through production's wiring with ``reach.environments: []``: ``list_env`` lists
    each named toolkit's default environment, marked ``default_of`` its toolkit; ``use_env`` moves the
    shell into beta's; the shell imports the default toolkit's packages and not beta's."""
    from auto_research.agents.roles import AnalystAgent, LibrarianIOAgent, ReviewerAgent
    from auto_research.config_paths import load_orchestration_config
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.graph.runtime import RunSeats, prepare_run_environments, wire_seats
    from auto_research.monitor import RunMonitor
    from auto_research.run_control import RunControl
    from auto_research.storage import Storage
    from tests.doubles import NoCallModel
    from tests.seats import no_call_lead, stand_in, worker_topology

    _need_jail()
    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    probe = ("python -c \"import importlib.util as u, sys; print('PROBE', u.find_spec('{a}') is not None, "
             "u.find_spec('{b}') is not None, sys.prefix, 'END')\"").format(a=fixture.PKG_NAME, b=BETA_PKG)
    model = _Caller([("list_env", {}), ("_bash_exec", {"command": probe}), ("use_env", {"name": f"ar-{BETA_ENV}"}),
                     ("_bash_exec", {"command": probe}), ("_count_words", {"path": "/dev/null"})])

    async def go():
        orch = load_orchestration_config()
        monitor = RunMonitor(chatter=10, jsonl_path=tmp_path / "monitor.jsonl", run_id="o1fix-envs")
        settings, error = await prepare_run_environments("o1fix-envs", orch, monitor)
        assert error is None, error
        stand_in(monkeypatch, reviewer=ReviewerAgent(model=NoCallModel(), monitor=monitor),
                 librarian_io=LibrarianIOAgent(model=NoCallModel(), storage=Storage(), monitor=monitor),
                 analyst_lead=no_call_lead(), analyst_worker_0=AnalystAgent(model=model, monitor=monitor))
        topology = worker_topology(1, keep_models=True)
        reach = {"read": ["runs", "software", "papers", "toolkits"], "write": ["own"], "stores": {},
                 "network": True, "environments": []}
        topology = topology.model_copy(update={"seats": tuple(
            s.model_copy(update={"edits": {**s.edits, "toolkits": [fixture.TOOLKIT_NAME, BETA], "reach": reach}})
            if s.name == "analyst_worker_0" else s for s in topology.seats)})
        seats, closing = RunSeats(), contextlib.AsyncExitStack()
        async with closing:
            await wire_seats(seats, topology=topology, run_id="o1fix-envs", orch=orch, keys=None, monitor=monitor,
                             run_control=RunControl(ledger=monitor), sandbox_settings=settings, closing=closing)
            unit = seats.units["analyst_worker_0"]
            prefixes = {e.name: str(Path(e.prefix).resolve()) for e in unit.sandbox.environments()}
            await unit.run_brief("List and probe.", sender="analyst_lead")
        return prefixes

    prefixes = asyncio.run(go())
    seen = "".join(model.seen)
    for toolkit, env in ((fixture.TOOLKIT_NAME, fixture.ENV_ID), (BETA, BETA_ENV)):
        assert f"ar-{env}" in prefixes, sorted(prefixes)
        assert re.search(rf"default_of\W+{toolkit}", seen), f"list_env does not mark ar-{env} as {toolkit}'s default"
    probes = re.findall(r"PROBE (True|False) (True|False) (\S+) END", seen)
    assert len(probes) >= 2, probes
    (own_a, own_b, first_prefix), (_, _, second_prefix) = probes[0], probes[-1]
    assert (own_a, own_b) == ("True", "False"), probes[0]
    assert Path(first_prefix).resolve() == Path(prefixes[f"ar-{fixture.ENV_ID}"])
    assert Path(second_prefix).resolve() == Path(prefixes[f"ar-{BETA_ENV}"])


def test_toolkits_reached_names_children_by_instance_once_each_and_never_relabels_its_own(tmp_path, configure):
    """``toolkits_reached`` (E1-F4): children given as a mapping are named by instance; a toolkit the unit
    runs keeps no runner though a child runs it too; one a child and a spawnable definition both run names
    the child, then the definition, each once."""
    from auto_research.schemas.unit import Grant
    from auto_research.units.definitions import definition_of, toolkits_reached

    a = fixture.build_toolkit(tmp_path / "a", env_base=fixture_env_base())
    b = build_mini(tmp_path / "b")
    configure(A_CONTRACT(a), B_CONTRACT(b))
    holder = definition_of("analyst").model_copy(update={"grant": Grant(spawn=(WORKER_B,))})
    on_a, on_b = definition_of("analyst"), definition_of(WORKER_B)
    assert toolkits_reached(holder, children={"k1": on_a, "k2": on_b, "k3": on_b}) == {
        fixture.TOOLKIT_NAME: (), BETA: ("k2", "k3", WORKER_B)}


def test_a_coordinators_catalogue_lists_every_toolkit_it_reaches_naming_who_runs_it(tmp_path, monkeypatch,
                                                                                    configure):
    """E1-F4 (main's ruling): an analyst's turn catalogue lists its own toolkit's tools, then each toolkit
    only a definition its grant may spawn, or a child of it, runs, labelled with who runs it (so it briefs
    them on exact tools); a declared toolkit no unit it reaches runs is left out."""
    from types import SimpleNamespace

    from auto_research.agents.roles import AnalystAgent
    from auto_research.sandbox.registry import ToolkitRegistry
    from auto_research.schemas.unit import Grant
    from auto_research.units.definitions import definition_of
    from auto_research.units.seats import add_seat
    from auto_research.units.spawn import Child, SpawnRight
    from tests.test_pipeline_target import _spawner

    a = fixture.build_toolkit(tmp_path / "a", env_base=fixture_env_base())
    b = build_mini(tmp_path / "b")
    c = build_mini(tmp_path / "c", toolkit=GAMMA, package=GAMMA_PKG, env=GAMMA_ENV)
    configure(A_CONTRACT(a), B_CONTRACT(b), {**B_CONTRACT(c), "name": GAMMA, "template_package": GAMMA_PKG,
                                            "default_env": GAMMA_ENV})
    spawner = _spawner(tmp_path, monkeypatch)
    lead = definition_of("analyst").model_copy(update={"grant": Grant(spawn=(WORKER_B, "analyst"))})
    spawner.run.spawn("reviewer", lead, call="c1", name="lead")
    coordinator = AnalystAgent.__new__(AnalystAgent)
    coordinator.__dict__.update(
        agent_key="lead", role="analyst", _definition=lead,
        registry=ToolkitRegistry([toolkit_contract.toolkit_named(fixture.TOOLKIT_NAME)]),
        spawn_right=SpawnRight(spawner, "lead", lead.grant))

    def blocks(text: str) -> dict[str, str]:
        return dict(re.findall(r"^Available tools in (\w+)(.*):$", text, flags=re.M))

    shown = coordinator._catalogue()
    assert blocks(shown) == {fixture.TOOLKIT_NAME: "", BETA: f", run by the definitions {WORKER_B} your grant may "
                                                            "spawn (spawn one to call these)"}, shown
    assert f"  {BETA}.{BETA_PKG}.count_words: " in shown and GAMMA not in shown
    # A child whose seat runs gamma: gamma's tools join, named by the child's instance; one that failed
    # counts for nothing.
    gk = definition_of("analyst").model_copy(update={"toolkits": (GAMMA,), "grant": Grant()})
    spawner.run.spawn("lead", gk, call="c2", name="gk")
    spawner.children["gk"] = Child(instance="gk", parent="lead", definition="analyst", source="gk",
                                   unit=SimpleNamespace(seat=add_seat("pt", "gk", gk)), status="failed")
    assert GAMMA not in coordinator._catalogue()
    spawner.children["gk"].status = "filed"
    shown = coordinator._catalogue()
    assert set(blocks(shown)) == {fixture.TOOLKIT_NAME, BETA, GAMMA}, shown
    assert blocks(shown)[GAMMA] == ", run by your children gk (brief one to call these)", shown
    assert f"  {GAMMA}.{GAMMA_PKG}.count_words: " in shown


class _CallsBeta:
    """The unit's model (outside the code under test): every call asks for beta's word count."""

    def __init__(self, path: str):
        from types import SimpleNamespace

        self.config = SimpleNamespace(model="scripted")
        self.path, self.seen, self.n = path, [], 0

    async def call(self, messages, *, tools=None, **_kwargs):
        from auto_research.models import ModelResponse, ToolCall

        self.seen.append(str(messages))
        self.n += 1
        name = next(t["name"] for t in tools or () if t["name"].endswith(f"{BETA_PKG}_count_words"))
        return ModelResponse(content="", stop="tool_use",
                             tool_calls=[ToolCall(id=f"c{self.n}", name=name, arguments={"path": self.path})])


def _two_turns_on_a_broken_beta(one_unit_two_toolkits, tmp_path, monkeypatch, damage, restore):
    """Two brief turns of a unit (wired by ``wire_seats``) whose model asks for beta's tool at each
    turn, ``damage(b, unit)`` done once the unit is wired and ``restore(b)`` after each turn:
    ``(failures, model, starts, ledger)``."""
    from auto_research.agents.roles import AnalystAgent, LibrarianIOAgent, ReviewerAgent
    from auto_research.config_paths import load_orchestration_config
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.graph.runtime import RunSeats, prepare_run_environments, wire_seats
    from auto_research.monitor import RunMonitor
    from auto_research.run_control import RunControl
    from auto_research.sandbox.persistent import PersistentSandbox
    from auto_research.storage import Storage
    from tests.doubles import NoCallModel
    from tests.seats import no_call_lead, stand_in, worker_topology

    _need_jail()
    _a, b = one_unit_two_toolkits
    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    text = tmp_path / "notes.txt"
    text.write_text("one two\n", encoding="utf-8")
    model = _CallsBeta(str(text))
    starts: list[str | None] = []
    real_start = PersistentSandbox.start

    async def counted(self):
        starts.append(self.toolkit)
        return await real_start(self)

    monkeypatch.setattr(PersistentSandbox, "start", counted)

    async def go():
        orch = load_orchestration_config()
        monitor = RunMonitor(chatter=10, jsonl_path=tmp_path / "monitor.jsonl", run_id="o1fix-start")
        settings, error = await prepare_run_environments("o1fix-start", orch, monitor)
        assert error is None, error
        stand_in(monkeypatch, reviewer=ReviewerAgent(model=NoCallModel(), monitor=monitor),
                 librarian_io=LibrarianIOAgent(model=NoCallModel(), storage=Storage(), monitor=monitor),
                 analyst_lead=no_call_lead(), analyst_worker_0=AnalystAgent(model=model, monitor=monitor))
        topology = worker_topology(1, keep_models=True)
        topology = topology.model_copy(update={"seats": tuple(
            s.model_copy(update={"edits": {**s.edits, "toolkits": [fixture.TOOLKIT_NAME, BETA]}})
            if s.name == "analyst_worker_0" else s for s in topology.seats)})
        seats, closing = RunSeats(), contextlib.AsyncExitStack()
        failures = []
        async with closing:
            await wire_seats(seats, topology=topology, run_id="o1fix-start", orch=orch, keys=None, monitor=monitor,
                             run_control=RunControl(ledger=monitor), sandbox_settings=settings, closing=closing)
            unit = seats.units["analyst_worker_0"]
            damage(b, unit)
            for _ in range(2):
                try:
                    await unit.run_brief("Count the words.", sender="analyst_lead")
                except Exception as exc:  # noqa: BLE001 — the turn's failure is the assertion
                    failures.append(exc)
                restore(b)
            calls = model.n
        return failures, calls

    failures, calls = asyncio.run(go())
    ledger = [json.loads(line) for line in (tmp_path / "monitor.jsonl").read_text().splitlines()]
    return failures, model, starts, ledger


def _assert_kept_start_failure(failures, model, starts, ledger):
    # One model call per turn (the turn-boundary compaction's fork reads the second turn's history first).
    turns = [seen for seen in model.seen if "Write the compaction record now" not in seen]
    assert len(failures) == 2 and len(turns) == 2, (failures, model.n)
    assert all("the beta_toolkit REPL could not start" in str(f) for f in failures), failures
    assert starts.count(BETA) == 1, starts  # its start is never tried again
    assert not any("could not start" in seen for seen in model.seen), "the model read the start failure"
    ends = [e["data"] for e in ledger if e["event"] == "unit.turn.end" and e["actor"] == "analyst_worker_0"]
    assert len(ends) == 2 and all(end["outcome"] != "filed" and "could not start" in json.dumps(end) for end in ends)


@pytest.mark.slow
def test_a_second_toolkits_repl_that_cannot_start_ends_the_turn_as_its_recorded_failure_for_good(
        one_unit_two_toolkits, tmp_path, monkeypatch):
    """T1-F5 (main's ruling): a second toolkit's REPL that cannot start at its first call (here: beta's
    checkout lost its git record, so the commit its REPL would import does not read) ends the turn as its
    recorded failure, as the default REPL's start failure does at the first turn; the model never reads
    it as a tool error; the unit keeps that failure, so a later turn's call fails the same way without
    starting it again, even once the checkout reads."""
    def damage(b, unit):
        (b / ".git").rename(b / "git.away")  # beta's commit no longer reads

    def restore(b):
        (b / "git.away").exists() and (b / "git.away").rename(b / ".git")  # it reads again

    _assert_kept_start_failure(*_two_turns_on_a_broken_beta(
        one_unit_two_toolkits, tmp_path, monkeypatch, damage, restore))


@pytest.mark.slow
def test_a_repl_that_launches_but_dies_at_boot_is_the_turns_recorded_failure_for_good(
        one_unit_two_toolkits, tmp_path, monkeypatch):
    """O1-fix2 F1 (main's ruling): the REPL's process starts but dies before it is ready (here: beta's
    environment activation, sourced inside the jail, fails) is a start failure as one that never launched
    is: the turn's recorded failure, never an ``is_error`` the model retries, kept for the unit."""
    def damage(b, unit):
        env = unit.sandbox.other_toolkits[BETA].environment
        env.activate.chmod(0o644)  # a build keeps its activation read-only
        env.activate.write_text("exit 3\n", encoding="utf-8")  # the activation the jail sources

    _assert_kept_start_failure(*_two_turns_on_a_broken_beta(
        one_unit_two_toolkits, tmp_path, monkeypatch, damage, lambda b: None))

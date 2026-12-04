"""Several toolkits in one run, each unit its own (Phase 3 step 3, row L1g-a; CLAUDE.md §9.5).

The run's toolkit contract declares two fixture toolkits side by side: ``research_toolkit``
(``tests/fixtures/toolkit.py``) and a second one built here, ``beta_toolkit``, with a package and an
environment of its own. A test configuration holds a second worker definition, ``analyst_worker_b``,
naming ``beta_toolkit``. Quick tests pin the contract's refusals and a registry over two toolkits; the
slow test wires two workers through production ``wire_seats`` and checks each runs its own toolkit:
its tool list, its jail, its receipts, and the reload a commit into its toolkit triggers.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import sys
from pathlib import Path

import pytest
import yaml

from auto_research import toolkit_contract
from auto_research.config_paths import CONFIG_DIR_ENV
from tests.fixtures import toolkit as fixture

ANALYSIS_PREFIX = Path(sys.prefix)
BETA = "beta_toolkit"
BETA_PKG = "beta_utils"
BETA_ENV = "beta"
WORKER_B = "analyst_worker_b"

_LIB = '''\
"""Word counts over a text file (standard library only)."""


def count_words(path):
    """How many whitespace-separated words ``path`` holds."""
    with open(path, encoding="utf-8") as handle:
        return {"stdout": f"words: {len(handle.read().split())}"}


def count_lines(path):
    """How many lines ``path`` holds."""
    with open(path, encoding="utf-8") as handle:
        return {"stdout": f"lines: {len(handle.read().splitlines())}"}
'''


def _entry(toolkit: str, package: str, tool: str, fn: str = "count_words") -> str:
    return f'''    "{toolkit}.{package}.{tool}": {{
        "module": "{package}.lib.words",
        "fn": "{fn}",
        "description": "Count the words of a text file.",
        "args_schema": {{
            "type": "object",
            "properties": {{
                "path": {{"kind": "path", "type": "string", "description": "The text file."}},
            }},
            "required": ["path"],
        }},
        "returns": {{"$stdout": "measured"}},
    }},
'''


def build_mini(dest: Path, *, toolkit: str = BETA, package: str = BETA_PKG, env: str = BETA_ENV,
               tool: str = "count_words") -> Path:
    """A toolkit meeting the contract at ``dest`` (one package, one environment layered on the
    configured analysis environment), committed clean on the fixture's authoring branch."""
    root = fixture.init_repo(dest, f"# {toolkit}\n\nWord counts. Each package's README.md is its briefing.\n",
                             branch=fixture.BRANCH)
    pkg = root / package
    for sub in ("lib", "skills"):
        (pkg / sub).mkdir(parents=True)
        (pkg / sub / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__init__.py").write_text(f"from {package}.skills import TOOL_MANIFEST\n", encoding="utf-8")
    (pkg / "lib" / "words.py").write_text(_LIB, encoding="utf-8")
    (pkg / "skills" / "__init__.py").write_text(
        "TOOL_MANIFEST: dict = {\n" + _entry(toolkit, package, tool) + "}\n", encoding="utf-8")
    (pkg / "tool_config.yaml").write_text(f"env: {env}\n", encoding="utf-8")
    (pkg / "README.md").write_text(f"# {package}\n\nCounts words (`lib/words.py`).\n", encoding="utf-8")
    (root / "envs" / env).mkdir(parents=True)
    (root / "envs" / env / "env.yaml").write_text(fixture.ENV_YAML % {"base": ANALYSIS_PREFIX.name},
                                                  encoding="utf-8")
    (root / "envs" / env / "activate.sh").write_text(fixture.ENV_ACTIVATE, encoding="utf-8")
    fixture.git(root, "add", "-A")
    fixture.git(root, "commit", "-qm", "mini toolkit")
    return root


def _contract(name: str, root: Path, package: str, env: str) -> dict:
    return {"name": name, "root": str(root), "package_glob": "*_utils", "template_package": package,
            "authoring_branch": fixture.BRANCH, "default_env": env}


A_CONTRACT = lambda root: _contract(fixture.TOOLKIT_NAME, root, fixture.PKG_NAME, fixture.ENV_ID)  # noqa: E731
B_CONTRACT = lambda root: _contract(BETA, root, BETA_PKG, BETA_ENV)  # noqa: E731


@pytest.fixture
def configure(tmp_path, monkeypatch):
    """``configure(*contracts, worker_b=[toolkits]) -> config dir``: this process configured to run on
    ``contracts`` (``toolkits:`` entries), with the second worker definition naming ``worker_b``."""

    def run_on(*contracts: dict, worker_b: list[str] | None = None) -> Path:
        config = fixture.write_config(tmp_path / "config", Path(contracts[0]["root"]),
                                      analysis_prefix=ANALYSIS_PREFIX, toolkits=list(contracts))
        worker = yaml.safe_load((config / "units" / "analyst.yaml").read_text(encoding="utf-8"))
        (config / "units" / f"{WORKER_B}.yaml").write_text(yaml.safe_dump(
            {**worker, "name": WORKER_B, "toolkits": worker_b or [BETA]}), encoding="utf-8")
        monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
        toolkit_contract.reset()
        return config

    yield run_on
    toolkit_contract.reset()


@pytest.fixture
def two_toolkits(tmp_path, configure):
    """``(research_toolkit root, beta_toolkit root)``, both declared, the second worker on beta."""
    a = fixture.build_toolkit(tmp_path / "toolkit_a", env_base=ANALYSIS_PREFIX.name)
    b = build_mini(tmp_path / "toolkit_b")
    configure(A_CONTRACT(a), B_CONTRACT(b))
    return a, b


def _check(name: str):
    """The launch check production registers as ``name``."""
    from auto_research.preflight import build_default_preflight

    return dict(build_default_preflight()._checks)[name]


# ── the contract ─────────────────────────────────────────────────────────────


def test_the_contract_declares_two_toolkits_and_names_each(two_toolkits):
    a, b = two_toolkits
    assert [c.name for c in toolkit_contract.toolkits()] == [fixture.TOOLKIT_NAME, BETA]
    assert toolkit_contract.toolkit().name == fixture.TOOLKIT_NAME  # the coding pipeline's: the first
    assert toolkit_contract.toolkit_named(BETA).root == b
    with pytest.raises(ValueError, match=r"toolkit 'gamma' is not declared .*research_toolkit, beta_toolkit"):
        toolkit_contract.toolkit_named("gamma")
    for name in ("toolkit_contract", "toolkit_manifests", "toolkit_grants", "toolkit_branch_clean",
                 "toolkit_git_identity"):
        _check(name)()  # two toolkits side by side pass every launch check


def test_the_contract_refuses_a_name_twice_a_shared_root_nested_roots_and_none(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    cases = {
        "declares the name 'research_toolkit' more than once": [A_CONTRACT(a), A_CONTRACT(b)],
        f"research_toolkit and {BETA} share the root": [A_CONTRACT(a), B_CONTRACT(a)],
        "nest": [A_CONTRACT(a), B_CONTRACT(a / "inner")],
        "one or more toolkits": [],
    }
    for why, block in cases.items():
        with pytest.raises(ValueError, match=re.escape(why)):
            toolkit_contract.toolkits({"toolkits": block})


def test_the_launch_refuses_a_package_or_an_environment_in_two_toolkits(tmp_path, configure):
    a = fixture.build_toolkit(tmp_path / "a", env_base=ANALYSIS_PREFIX.name)
    twin = fixture.build_toolkit(tmp_path / "twin", env_base=ANALYSIS_PREFIX.name, toolkit=BETA)
    configure(A_CONTRACT(a), _contract(BETA, twin, fixture.PKG_NAME, fixture.ENV_ID))
    with pytest.raises(RuntimeError) as refused:
        _check("toolkit_contract")()
    for folder in (fixture.PKG_NAME, fixture.OTHER_PKG, f"envs/{fixture.ENV_ID}"):
        assert f"{folder} is in research_toolkit and {BETA}" in str(refused.value)


def test_the_launch_refuses_two_tools_reaching_a_model_under_one_name(tmp_path, configure):
    # `x_y.z_utils.t` and `x.y_z_utils.t` both reach a provider as `x_y_z_utils_t`.
    one = build_mini(tmp_path / "one", toolkit="x_y", package="z_utils", env="one", tool="t")
    two = build_mini(tmp_path / "two", toolkit="x", package="y_z_utils", env="two", tool="t")
    configure(_contract("x_y", one, "z_utils", "one"), _contract("x", two, "y_z_utils", "two"), worker_b=["x"])
    with pytest.raises(RuntimeError, match=r"x_y_z_utils_t \(x_y\.z_utils\.t, x\.y_z_utils\.t\)"):
        _check("toolkit_manifests")()


def test_the_launch_refuses_a_toolkit_tool_without_returns_as_its_own_preflight_item(tmp_path, configure):
    from auto_research.preflight import build_default_preflight

    names = build_default_preflight().names()
    assert names.index("toolkit_returns") < names.index("toolkit_manifests")
    b = build_mini(tmp_path / "b")
    manifest = b / BETA_PKG / "skills" / "__init__.py"
    manifest.write_text(manifest.read_text().replace('        "returns": {"$stdout": "measured"},\n', ""))
    configure(_contract(BETA, b, BETA_PKG, BETA_ENV), worker_b=[BETA])
    with pytest.raises(RuntimeError) as refused:
        _check("toolkit_returns")()
    text = str(refused.value)
    assert f"{BETA}.{BETA_PKG}.count_words: it declares no returns" in text and str(b) in text
    manifest.write_text(manifest.read_text().replace(
        '"description": "Count the words of a text file.",',
        '"description": "Count the words of a text file.", "returns": {"$stdout": "measured"},'))
    _check("toolkit_returns")()


def test_an_executing_unit_names_one_or_more_toolkits_at_launch(tmp_path, configure):
    """Row T1 (user ruling 2026-12-04 2): a unit naming two toolkits passes ``toolkit_grants``; an
    executing unit naming none is refused there (its REPL and shell run on its default toolkit)."""
    import yaml as _yaml

    a = fixture.build_toolkit(tmp_path / "a", env_base=ANALYSIS_PREFIX.name)
    b = build_mini(tmp_path / "b")
    config = configure(A_CONTRACT(a), B_CONTRACT(b), worker_b=[fixture.TOOLKIT_NAME, BETA])
    _check("toolkit_grants")()
    worker = _yaml.safe_load((config / "units" / f"{WORKER_B}.yaml").read_text(encoding="utf-8"))
    (config / "units" / f"{WORKER_B}.yaml").write_text(_yaml.safe_dump({**worker, "toolkits": []}), encoding="utf-8")
    with pytest.raises(RuntimeError, match=rf"unit {WORKER_B} runs its tools in its toolkits' processes; name "
                                           r"at least one toolkit under toolkits"):
        _check("toolkit_grants")()
    # A toolkit named twice (one REPL per toolkit; review T1 F1): refused, naming it.
    (config / "units" / f"{WORKER_B}.yaml").write_text(
        _yaml.safe_dump({**worker, "toolkits": [BETA, fixture.TOOLKIT_NAME, BETA]}), encoding="utf-8")
    with pytest.raises(RuntimeError, match=rf"unit {WORKER_B} names {BETA} more than once under toolkits"):
        _check("toolkit_grants")()


def test_a_toolkit_off_its_authoring_branch_refuses_the_launch_whichever_it_is(two_toolkits):
    a, b = two_toolkits
    (b / BETA_PKG / "lib" / "words.py").write_text(_LIB + "# an edit\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match=rf"The toolkit \({re.escape(str(b))}\) has uncommitted changes"):
        _check("toolkit_branch_clean")()


# ── the registry ─────────────────────────────────────────────────────────────


def test_a_registry_serves_the_tools_of_the_toolkits_it_is_given(two_toolkits):
    from auto_research.sandbox.registry import ToolkitRegistry

    a, b = two_toolkits
    beta_tool = f"{BETA}.{BETA_PKG}.count_words"
    run = ToolkitRegistry(toolkit_contract.toolkits())
    assert beta_tool in run.list_tools() and f"{fixture.TOOLKIT_NAME}.{fixture.PKG_NAME}.{fixture.TOOL_NAME}" in run.list_tools()
    assert run.root_of(beta_tool) == b and run.root_of(f"{fixture.TOOLKIT_NAME}.{fixture.PKG_NAME}.{fixture.TOOL_NAME}") == a
    assert run.tool_env(beta_tool) == BETA_ENV
    catalogue = run.tool_catalogue()
    assert f"Available tools in {fixture.TOOLKIT_NAME}:" in catalogue and f"Available tools in {BETA}:" in catalogue
    beta = ToolkitRegistry(toolkit_contract.toolkit_named(BETA))
    assert beta.list_tools() == [beta_tool] and beta.root_of("mcp.builtin.bash_exec") == b


def test_a_worker_is_granted_only_its_own_toolkits_tools(two_toolkits):
    """``Unit.granted_tools`` grants a registry's tools only of the toolkits the definition names:
    a worker handed another toolkit's registry is refused before any model call (``check_granted``)."""
    from types import SimpleNamespace

    from auto_research.agents.roles import AnalystAgent
    from auto_research.sandbox.registry import ToolkitRegistry
    from auto_research.units.definitions import definition_of
    from tests.doubles import NoCallModel

    worker = AnalystAgent(model=NoCallModel())
    worker.definition = definition_of(WORKER_B)
    own = ToolkitRegistry(toolkit_contract.toolkit_named(BETA))
    other = ToolkitRegistry(toolkit_contract.toolkit_named(fixture.TOOLKIT_NAME))
    assert "beta_toolkit_beta_utils_count_words" in worker.granted_tools(SimpleNamespace(registry=own))
    assert not any(name.startswith("research_toolkit_")
                   for name in worker.granted_tools(SimpleNamespace(registry=other)))


def test_an_executing_units_reach_holding_another_toolkit_is_refused_at_launch(tmp_path, configure):
    a = fixture.build_toolkit(tmp_path / "kits" / "a", env_base=ANALYSIS_PREFIX.name)
    b = build_mini(tmp_path / "kits" / "b")
    config = configure(A_CONTRACT(a), B_CONTRACT(b))
    orchestration = yaml.safe_load((config / "orchestration.yaml").read_text(encoding="utf-8"))
    orchestration["agent_fs_readonly"] = [*orchestration["agent_fs_readonly"], str(tmp_path / "kits")]
    (config / "orchestration.yaml").write_text(yaml.safe_dump(orchestration), encoding="utf-8")
    with pytest.raises(ValueError) as refused:
        _check("reach_excludes_other_toolkits")()
    assert f"analyst: {tmp_path / 'kits'} holds toolkit {BETA}'s checkout" in str(refused.value)
    assert f"{WORKER_B}: {tmp_path / 'kits'} holds toolkit research_toolkit's checkout" in str(refused.value)


def test_the_ci_pipeline_refuses_a_package_another_toolkit_holds(two_toolkits):
    """The structural job refuses a change adding a package (or an environment) under a name another
    declared toolkit holds, as the launch would refuse the next run."""
    from auto_research.sandbox.gate import check_structural
    from tests.test_gate import _spec

    a, _ = two_toolkits
    (a / BETA_PKG / "lib").mkdir(parents=True)
    (a / BETA_PKG / "__init__.py").write_text("", encoding="utf-8")
    spec = _spec(target_domain=BETA_PKG, disposition="new_package")
    [apart] = [c for c in check_structural(a, spec, {}, all_changes=[f"{BETA_PKG}/__init__.py"],
                                           target=toolkit_contract.toolkit_named(fixture.TOOLKIT_NAME))
               if c.name == "structural.toolkits_apart"]
    assert not apart.passed and f"{BETA_PKG} is in research_toolkit and {BETA}" in apart.detail


# ── two workers through production's wiring ─────────────────────────────────


class _Worker:
    """A worker's model (outside the code under test): it records the tool names it was offered,
    calls its toolkit tool (``suffix``) on ``arguments``, files a report citing that result and ends
    the turn."""

    def __init__(self, suffix: str, arguments: dict):
        from types import SimpleNamespace

        self.config = SimpleNamespace(model="scripted")
        self.suffix, self.arguments, self.offered, self.descriptions, self._turn = suffix, arguments, [], {}, 0
        self.opening = ""

    async def call(self, messages, *, tools=None, **_kwargs):
        from auto_research.models import ModelResponse, ToolCall

        self._turn += 1
        transcript = str(messages)
        if self._turn == 1:
            self.opening = transcript
            self.offered = [t["name"] for t in tools or ()]
            self.descriptions = {t["name"]: t.get("description", "") for t in tools or ()}
            name = next(n for n in self.offered if n.endswith(self.suffix))
            return ModelResponse(content="", stop="tool_use",
                                 tool_calls=[ToolCall(id="c1", name=name, arguments=self.arguments)])
        if self._turn == 2:
            first = re.search(r"\[receipt ([\w.-]+:r\d+)", transcript).group(1)
            return ModelResponse(content="", stop="tool_use", tool_calls=[ToolCall(
                id=f"c{self._turn}", name="write_report", arguments={"content": (
                    "# summary\nThe file is counted.\n# status\nsucceeded\n"
                    f"# findings\n- The count is in the tool's result {{{{{first}}}}}.\n")})])
        return ModelResponse(content="", stop="tool_use", tool_calls=[
            ToolCall(id=f"c{self._turn}", name="turn_end", arguments={"summary": "reported"})])


def _need_jail() -> None:
    from auto_research.sandbox.jail import jail_available

    ok, why = jail_available()
    if not ok:
        pytest.skip(f"several-toolkits checkpoint NOT run: it needs the bwrap jail ({why})")


@pytest.mark.slow
def test_two_workers_on_two_toolkits_each_run_their_own(two_toolkits, tmp_path, monkeypatch):
    """Two workers wired by production's ``wire_seats``, one per toolkit: each is offered its own
    toolkit's tools only, reads and runs only its own checkout (B's jail does not hold A's), mints its
    results as evidence under its own toolkit and commit, and a commit into B reloads B's registry and
    restarts B's REPL, leaving A's as they were."""
    from auto_research.agents.roles import AnalystAgent, AnalystAgent, LibrarianIOAgent, ReviewerAgent
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.config_paths import load_orchestration_config
    from auto_research.graph.runtime import (
        RunSeats, prepare_run_environments, wire_seats,
    )
    from auto_research.monitor import RunMonitor
    from auto_research.provenance import ReceiptStore
    from auto_research.provenance.store import is_evidence
    from auto_research.run_control import RunControl
    from auto_research.sandbox.workspace import run_dir
    from auto_research.schemas import AnalysisTask
    from auto_research.storage import Storage
    from tests.seats import no_call_lead, stand_in, worker_topology
    from tests.doubles import NoCallModel

    _need_jail()
    a, b = two_toolkits
    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    run_id = "l1ga-two-toolkits"
    inputs = run_dir(run_id) / "inputs"
    inputs.mkdir(parents=True)
    product, text = inputs / "product.csv", inputs / "notes.txt"
    product.write_text("obsid,low_counts,high_counts,pa_deg,pa_err_deg\ns1,400.0,900.0,20.0,2.0\n"
                       "s2,500.0,700.0,26.0,3.0\n", encoding="utf-8")
    text.write_text("one two three four five\n", encoding="utf-8")
    models = [_Worker("_count_rows", {"csv_path": str(product), "label": "kept",
                                      "min_counts": {"value": 1250, "reason": "the brighter row only"}}),
              _Worker("_count_words", {"path": str(text)})]

    async def go():
        orch = load_orchestration_config()
        monitor = RunMonitor(chatter=10, jsonl_path=tmp_path / "monitor.jsonl", run_id=run_id)
        settings, error = await prepare_run_environments(run_id, orch, monitor)
        assert error is None, error
        workers = [AnalystAgent(model=model, monitor=monitor) for i, model in enumerate(models)]
        stand_in(monkeypatch, reviewer=ReviewerAgent(model=NoCallModel(), monitor=monitor),
                 librarian_io=LibrarianIOAgent(model=NoCallModel(), storage=Storage(), monitor=monitor),
                 analyst_lead=no_call_lead(), analyst_worker_0=workers[0], analyst_worker_1=workers[1])
        topology = worker_topology(2, keep_models=True)
        # The launch's route to a seat on another toolkit: its own seat file, edited.
        topology = topology.model_copy(update={"seats": tuple(
            s.model_copy(update={"edits": {**s.edits, "toolkits": [BETA]}}) if s.name == "analyst_worker_1" else s
            for s in topology.seats)})
        seats, closing = RunSeats(), contextlib.AsyncExitStack()
        async with closing:
            await wire_seats(
                seats, topology=topology, run_id=run_id, orch=orch, keys=None, monitor=monitor,
                run_control=RunControl(ledger=monitor),
                sandbox_settings=settings, closing=closing,
            )
            worker_a, worker_b = (seats.units[f"analyst_worker_{i}"] for i in range(2))
            # Each worker's registry, REPL and shell are its own toolkit's.
            assert {t.split(".")[0] for t in worker_a.registry.list_tools() if not t.startswith("mcp.")} == {
                fixture.TOOLKIT_NAME}
            assert [t for t in worker_b.registry.list_tools() if not t.startswith("mcp.")] == [
                f"{BETA}.{BETA_PKG}.count_words"]
            assert worker_a.registry is not worker_b.registry
            # Each lists its own toolkit's environments (list_env, use_env), not the other's.
            listed_a = {e.name for e in worker_a.sandbox.environments()}
            listed_b = {e.name for e in worker_b.sandbox.environments()}
            assert f"ar-{fixture.ENV_ID}" in listed_a and f"ar-{BETA_ENV}" not in listed_a, listed_a
            assert f"ar-{BETA_ENV}" in listed_b and f"ar-{fixture.ENV_ID}" not in listed_b, listed_b
            assert worker_b.sandbox.environment.name == f"ar-{BETA_ENV}"
            # B's jail holds its own checkout and not A's: its opener (read_file) and its shell.
            readme_a, readme_b = a / "README.md", b / "README.md"
            worker_b.opener.open(readme_b).file.close()
            worker_a.opener.open(readme_a).file.close()
            with pytest.raises(OSError):
                worker_b.opener.open(readme_a)
            shell_b = await worker_b.sandbox.call_mcp_tool("mcp.builtin.bash_exec", {"command": f"cat {readme_a}"})
            shell_a = await worker_a.sandbox.call_mcp_tool("mcp.builtin.bash_exec", {"command": f"cat {readme_a}"})
            assert shell_b["exit_code"] != 0 and shell_a["exit_code"] == 0, (shell_b, shell_a)
            # The brief a parent hands each; each worker adds its own toolkit's catalogue.
            reports = [await worker.run_brief("Count the file.", sender="analyst_lead") for worker in (worker_a, worker_b)]
            # A commit into B: B's registry and REPL reload, A's stay.
            booted_a, pid_a = worker_a.sandbox.booted_commit, worker_a.sandbox._proc.pid
            manifest = b / BETA_PKG / "skills" / "__init__.py"
            kindless = _entry(BETA, BETA_PKG, "count_bad").replace('"kind": "path", ', "")
            manifest.write_text("TOOL_MANIFEST: dict = {\n" + _entry(BETA, BETA_PKG, "count_words")
                                + _entry(BETA, BETA_PKG, "count_lines", "count_lines") + kindless + "}\n",
                                encoding="utf-8")
            fixture.git(b, "commit", "-qam", "count_lines")
            # The chain's notice, as a holder's closed chain posts it (row K7), for B's toolkit only.
            from auto_research.units.pipeline import CHAIN_NOTICE

            await monitor.record("analyst", CHAIN_NOTICE, level=4, summary="notice", actor="analyst_lead",
                                 data={"toolkit": BETA, "holder": "analyst_lead", "text": "landed on beta"})
            # Each worker's next fresh turn takes it (row K7): its view moves to its own toolkit's head.
            told = [await worker.take_toolkit() for worker in (worker_a, worker_b)]
            seats.registry.refresh()  # the run's catalogue, as the lead's next cycle reads it
            reloaded = (worker_a.registry.list_tools(), worker_b.registry.list_tools(), seats.registry.list_tools(),
                        worker_a.sandbox.booted_commit, worker_b.sandbox.booted_commit,
                        worker_a.sandbox._proc.pid == pid_a)
        return reports, booted_a, reloaded, told

    reports, booted_a, (tools_a, tools_b, tools_run, after_a, after_b, same_repl_a), told = asyncio.run(go())
    # The notice reaches the worker that sees beta only; beta's new commit leaves a tool unserved, said loudly.
    assert told == [[], ["landed on beta"]]
    ledger = [json.loads(line) for line in (tmp_path / "monitor.jsonl").read_text().splitlines()]
    (loud,) = [e for e in ledger if e["event"] == "analyst.toolkit.load_error"]
    assert loud["actor"] == "analyst_worker_1" and loud["level"] == 2
    assert any("count_bad" in problem for problem in loud["data"]["manifest_errors"]), loud
    assert [r.status for r in reports] == ["succeeded", "succeeded"], reports
    # Each model was offered its own toolkit's tools, and told where its own toolkit lives.
    offered_a, offered_b = models[0].offered, models[1].offered
    assert any(n.startswith("research_toolkit_") for n in offered_a) and not any(n.startswith("beta_toolkit_") for n in offered_a)
    assert "beta_toolkit_beta_utils_count_words" in offered_b and not any(n.startswith("research_toolkit_") for n in offered_b)
    assert str(b.resolve()) in models[1].descriptions["read_file"] and str(a.resolve()) not in models[1].descriptions["read_file"]
    # Each worker's task names its own toolkit's tools only.
    assert f"Available tools in {BETA}:" in models[1].opening and "Available tools in research_toolkit:" not in models[1].opening
    assert "Available tools in research_toolkit:" in models[0].opening and f"Available tools in {BETA}:" not in models[0].opening
    # Each result is evidence under its own toolkit, at its own commit and root.
    store = ReceiptStore.for_run(run_dir(run_id))
    for source, name, root in (("analyst_worker_0", fixture.TOOLKIT_NAME, a), ("analyst_worker_1", BETA, b)):
        [minted] = [r for r in store.receipts(source=source) if r.kind == "result"]
        assert minted.produced_by.startswith(f"{name}.") and minted.toolkit == name, minted
        assert minted.toolkit_root == root.resolve() and is_evidence(minted)
        assert minted.toolkit_commit == (booted_a if name == fixture.TOOLKIT_NAME else
                                         fixture.git(b, "rev-parse", "HEAD~1").strip())
    # The commit into B moved B's view (registry and REPL) at its fresh turn and the run's catalogue, and
    # left A's registry and REPL as they were.
    assert f"{BETA}.{BETA_PKG}.count_lines" in tools_b and f"{BETA}.{BETA_PKG}.count_lines" in tools_run
    assert not any(t.startswith(f"{BETA}.") for t in tools_a)
    assert after_b == fixture.git(b, "rev-parse", "HEAD").strip() and after_a == booted_a and same_repl_a


# ── the stores a toolkit says it is used on (preflight `toolkit_stores`) ─────


def test_toolkit_stores_passes_fixture_toolkits_and_the_real_toolkit(two_toolkits, monkeypatch):
    _check("toolkit_stores")()  # fixture: lists [db]; mini: no stores, no store tool
    real = Path(__file__).resolve().parents[2] / "research_toolkit"
    if not (real / "storelib" / "tool_config.yaml").exists():
        pytest.skip("the real toolkit is not beside this repository")
    from auto_research.config_paths import CONFIG_DIR_ENV as _env

    monkeypatch.delenv(_env, raising=False)
    toolkit_contract.reset()
    try:
        _check("toolkit_stores")()  # the repository's own configuration, run on the real toolkit
    finally:
        toolkit_contract.reset()


def test_toolkit_stores_refuses_a_run_store_the_toolkit_does_not_name(tmp_path, configure):
    a = fixture.build_toolkit(tmp_path / "a", env_base=ANALYSIS_PREFIX.name)
    (a / "storelib" / "tool_config.yaml").write_text("stores: [other]\n", encoding="utf-8")
    fixture.git(a, "add", "-A")
    fixture.git(a, "commit", "-qm", "another store")
    b = build_mini(tmp_path / "b")
    configure(A_CONTRACT(a), B_CONTRACT(b))
    with pytest.raises(RuntimeError) as refused:
        _check("toolkit_stores")()
    text = str(refused.value)
    assert "toolkit research_toolkit" in text and "'db'" in text and "['other']" in text
    assert "unit analyst " in text and WORKER_B not in text


def test_toolkit_stores_refuses_a_store_tool_in_a_toolkit_that_names_no_store(tmp_path, configure):
    a = fixture.build_toolkit(tmp_path / "a", env_base=ANALYSIS_PREFIX.name)
    b = build_mini(tmp_path / "b")
    manifest = b / BETA_PKG / "skills" / "__init__.py"
    manifest.write_text(manifest.read_text().replace('"description":', '"reads": ["db"], "description":', 1))
    fixture.git(b, "add", "-A")
    fixture.git(b, "commit", "-qm", "a store reader")
    configure(A_CONTRACT(a), B_CONTRACT(b))
    with pytest.raises(RuntimeError, match=rf"unit {WORKER_B} holds keys to the store 'db', but toolkit {BETA} "):
        _check("toolkit_stores")()


def test_toolkit_stores_runs_before_any_store_server_starts():
    from auto_research.preflight import build_default_preflight

    names = build_default_preflight().names()
    assert names.index("toolkit_stores") < names.index("store_servers")

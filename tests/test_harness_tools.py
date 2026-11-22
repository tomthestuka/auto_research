"""The harness's tool registry (Phase 3 step 1, A1): `Tool`, `ToolSet`, the live provider adapter,
and the harness's import boundary. No LLM; the providers are the production classes, built through
the functions the run path calls."""

import ast
import asyncio
import dataclasses
import json
import sys
from pathlib import Path

import pytest

import auto_research.harness as harness_pkg
from auto_research.agents import react
from auto_research.agents.react import MonitorToolProvider, ReadOnlyToolProvider, SandboxToolProvider
from auto_research.harness import Tool, ToolOutcome, ToolSet
from auto_research.harness import tools as harness_tools


def _run(coro):
    return asyncio.run(coro)


async def _echo(arguments):
    return ToolOutcome(text=json.dumps(dict(arguments), sort_keys=True))


def _tool(name, schema=None, **flags):
    return Tool(name=name, description=f"{name} tool", execute=_echo,
                input_schema=schema if schema is not None else {"type": "object", "properties": {}},
                **flags)


class _NoModel:
    """A seat's model: never called by these tests (the network lies outside the code under test)."""

    async def call(self, *args, **kwargs):
        raise AssertionError("no model call is expected")


def _lead_seat(tmp_path, monkeypatch):
    """A real lead seat on the run's quick channel, wired as `run_research` wires it."""
    from auto_research.agents.roles import AnalystLeadAgent
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.graph.runtime import attach_channel
    from auto_research.run_control import RunControl

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    seat = AnalystLeadAgent(model=_NoModel())
    seat.agent_key = "analyst_lead"
    attach_channel([seat], run_id="harness-a1", run_control=RunControl())
    return seat


def _lead_provider(tmp_path):
    from auto_research.graph.runtime import readonly_tools_for

    root = tmp_path / "ro"
    root.mkdir(exist_ok=True)
    return readonly_tools_for("analyst_lead", roots=[root])


class _InProcessMcp:
    """The builtin MCP server's tools, listed in this process instead of over its stdio transport
    (the transport and the jailed subprocess lie outside the code under test)."""

    def __init__(self):
        from auto_research.sandbox import builtin_server

        self._tools = {f"mcp.builtin.{t.name}": t for t in _run(builtin_server.mcp.list_tools())}

    def list_kinds(self):
        return list(self._tools)

    def describe(self, kind):
        return self._tools[kind].description or kind

    def schema(self, kind):
        return self._tools[kind].inputSchema


@pytest.fixture
def worker_provider(tmp_path, monkeypatch):
    """A worker's `SandboxToolProvider` over a real `ToolkitRegistry` on the fixture toolkit (as the
    invariant drivers build it), with tool search on in its configuration and the builtin server's
    real MCP schemas; the sandbox process is the only stand-in."""
    from auto_research import toolkit_contract
    from auto_research.config_paths import CONFIG_DIR_ENV
    from auto_research.sandbox.registry import ToolkitRegistry
    from tests.fixtures import toolkit as fixture
    from tests.test_sandbox import _FakeSandbox

    prefix = Path(sys.prefix)
    root = fixture.build_toolkit(tmp_path / "toolkit", env_base=prefix.name)
    config = fixture.write_config(tmp_path / "config", root, analysis_prefix=prefix,
                                  allow=(tmp_path,), tool_search_enabled=True)
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
    toolkit_contract.reset()
    registry = ToolkitRegistry(root)
    registry.load()
    registry.load_mcp(_InProcessMcp())
    assert registry.list_tools() and registry.import_errors == {} and registry.manifest_errors == []
    sandbox = _FakeSandbox(mcp_fn=lambda kind, args: {"exit_code": 0, "stdout": args["command"], "stderr": ""})
    (tmp_path / "w0").mkdir()
    yield SandboxToolProvider(registry, sandbox, cwd=tmp_path / "w0"), sandbox, registry
    toolkit_contract.reset()


# ── ToolOutcome moved, still the same class everywhere ──────────────────────────


def test_tool_outcome_is_one_class_reexported_by_react():
    assert react.ToolOutcome is ToolOutcome is harness_tools.ToolOutcome
    assert ToolOutcome.__module__ == "auto_research.harness.tools"
    out = ToolOutcome(text="t")
    assert (out.is_error, out.figures, out.documents, out.result, out.call_context,
            out.receipt_call_id) == (False, [], [], None, None, None)


# ── Tool ────────────────────────────────────────────────────────────────────────


def test_definition_is_the_neutral_dict_with_extra_keys(tmp_path):
    provider = ReadOnlyToolProvider(roots=[tmp_path], editable_file=tmp_path / "report.tex")
    [real] = [d for d in provider.tool_definitions() if d["name"] == "file_edit"]
    assert real.get("strict") is True
    tool = Tool(name=real["name"], description=real["description"], input_schema=real["input_schema"],
                execute=_echo, extra={"strict": True})
    assert tool.definition() == real
    assert _tool("bare").definition() == {"name": "bare", "description": "bare tool",
                                          "input_schema": {"type": "object", "properties": {}}}


def test_undeclared_arguments_on_real_schemas(tmp_path):
    defs = {d["name"]: d for d in ReadOnlyToolProvider(roots=[tmp_path]).tool_definitions()}
    read = _tool("read_file", defs["read_file"]["input_schema"])
    assert read.undeclared_arguments({"path": "/x", "offset": 3}) == []
    assert read.undeclared_arguments({"path": "/x", "zeta": 1, "alpha": 2}) == ["alpha", "zeta"]
    # A strict schema (additionalProperties false) is closed too.
    strict = ReadOnlyToolProvider(roots=[tmp_path], editable_file=tmp_path / "r.tex").tool_definitions()
    [file_edit] = [d for d in strict if d["name"] == "file_edit"]
    assert file_edit["input_schema"]["additionalProperties"] is False
    assert _tool("file_edit", file_edit["input_schema"]).undeclared_arguments({"bogus": 1}) == ["bogus"]
    # No arguments declared: every argument is undeclared.
    assert _tool("none").undeclared_arguments({"x": 1}) == ["x"]


def test_undeclared_arguments_on_a_real_toolkit_tool_and_the_builtin_shell(worker_provider):
    """A toolkit tool's schema as the registry hands it to a provider (kinds out, `env` declared),
    and the builtin server's `bash_exec` (no `additionalProperties`: closed)."""
    from tests.fixtures import toolkit as fixture

    provider, _, registry = worker_provider
    tools = ToolSet.from_provider(provider)
    kind = f"{fixture.TOOLKIT_NAME}.{fixture.PKG_NAME}.{fixture.TOOL_NAME}"
    [toolkit_tool] = [t for t in tools if registry.kind_for_function(t.name) == kind]
    declared = set(toolkit_tool.input_schema["properties"])
    assert "env" in declared
    assert toolkit_tool.undeclared_arguments({name: 1 for name in declared}) == []
    assert toolkit_tool.undeclared_arguments({"env": "x", "not_an_argument": 2}) == ["not_an_argument"]
    [shell] = [t for t in tools if registry.kind_for_function(t.name) == "mcp.builtin.bash_exec"]
    assert "additionalProperties" not in shell.input_schema
    assert shell.undeclared_arguments({"command": "ls", "cwd": "/w"}) == []
    assert shell.undeclared_arguments({"command": "ls", "sudo": True}) == ["sudo"]


@pytest.mark.parametrize("schema", [
    {"type": "object"},                                         # no properties object
    {"anyOf": [{"type": "object", "properties": {"a": {}}}]},   # a top-level composition
    {"oneOf": [{"type": "object", "properties": {"a": {}}}]},
    {"$ref": "#/$defs/args", "$defs": {"args": {"type": "object", "properties": {"a": {}}}}},
])
def test_a_schema_without_top_level_properties_declares_no_argument(schema):
    assert _tool("closed", schema).undeclared_arguments({"a": 1, "b": 2}) == ["a", "b"]
    assert _tool("closed", schema).undeclared_arguments({}) == []


@pytest.mark.parametrize("schema", [
    {"type": "object", "properties": {"a": {}}, "additionalProperties": True},
    {"type": "object", "properties": {"a": {}}, "additionalProperties": {"type": "string"}},
    {"type": "object", "additionalProperties": {}},
])
def test_additional_properties_true_or_a_schema_declares_every_name(schema):
    assert _tool("open", schema).undeclared_arguments({"a": 1, "b": 2}) == []


def test_pattern_properties_declare_the_names_they_match():
    schema = {"type": "object", "properties": {"a": {}}, "patternProperties": {"^x_": {}, "[": {}}}
    tool = _tool("patterned", schema)
    assert tool.undeclared_arguments({"a": 1, "x_one": 2, "y_x_": 3, "b": 4}) == ["b", "y_x_"]
    # Unanchored, as JSON Schema reads a pattern; an uncompilable pattern matches nothing.
    assert _tool("p", {"patternProperties": {"band": {}}}).undeclared_arguments({"low_band_2": 1}) == []


def test_tool_is_frozen_and_equal_only_to_itself():
    tool = _tool("t")
    with pytest.raises(dataclasses.FrozenInstanceError):
        tool.name = "u"
    assert tool == tool and _tool("t") != _tool("t")
    assert len({tool, _tool("t")}) == 2  # hashable by identity
    assert not hasattr(tool, "timeout_s")


# ── ToolSet ─────────────────────────────────────────────────────────────────────


def test_toolset_is_ordered_name_unique_with_flag_views():
    tools = ToolSet([_tool("a"), _tool("wait", free=True), _tool("turn_end", free=True, terminal=True)])
    assert tools.names() == ["a", "wait", "turn_end"]
    assert [d["name"] for d in tools.definitions()] == tools.names()
    assert tools.free_names() == {"wait", "turn_end"} and tools.terminal_names() == {"turn_end"}
    assert "a" in tools and "b" not in tools and tools.get("b") is None
    assert tools.get("wait").free and [t.name for t in tools] == tools.names()
    with pytest.raises(ValueError, match="duplicate tool name: a"):
        ToolSet([_tool("a"), _tool("a")])


def test_compose_keeps_order_and_refuses_a_duplicate():
    left, right = ToolSet([_tool("a")]), ToolSet([_tool("b"), _tool("c", read_only=True)])
    assert ToolSet.compose(left, right).names() == ["a", "b", "c"]
    assert ToolSet.compose(right, left, ToolSet()).names() == ["b", "c", "a"]
    with pytest.raises(ValueError, match="duplicate tool name: b"):
        ToolSet.compose(left, right, ToolSet([_tool("b")]))
    assert not hasattr(ToolSet, "__add__")


def test_executor_runs_through_the_set():
    out = _run(ToolSet([_tool("echo")]).get("echo").execute({"k": 1}))
    assert out.text == '{"k": 1}'


def test_a_snapshot_is_one_reading_that_a_later_provider_change_leaves_alone(tmp_path):
    provider = _lead_provider(tmp_path)
    live = ToolSet.compose(ToolSet.from_provider(provider, free=("late",)), ToolSet([_tool("own")]))
    snap = live.snapshot()
    sent = snap.definitions()
    names = snap.names()

    async def late(arguments):
        return ToolOutcome(text="late")

    provider.extra_tools.append(({"name": "late", "description": "", "input_schema": {
        "type": "object", "properties": {}}}, late))
    assert "late" in live and live.free_names() == {"late"}
    assert snap.names() == names and snap.definitions() == sent and "late" not in snap
    assert snap.free_names() == frozenset()
    # The snapshot hands out the very Tool objects of its reading, every time.
    assert snap.get("read_file") is snap.get("read_file")
    assert live.get("read_file") is not live.get("read_file")


# ── from_provider: a live view over a production ToolProvider ──────────────────


def test_from_provider_definitions_equal_the_providers_own(tmp_path, monkeypatch, worker_provider):
    from tests.test_librarian import _provider as librarian

    sandbox_provider, _, _ = worker_provider
    _lead_seat(tmp_path, monkeypatch)  # the lead's runtime dir, as a run sets it
    providers = {
        "read_only": ReadOnlyToolProvider(roots=[tmp_path], editable_file=tmp_path / "r.tex",
                                          turn_end_validator=lambda: []),
        "lead": _lead_provider(tmp_path),
        "sandbox": sandbox_provider,
        "monitor": MonitorToolProvider(tmp_path / "monitor.jsonl"),
        "librarian": librarian(tmp_path / "lib"),
    }
    for label, provider in providers.items():
        expected = provider.tool_definitions()
        got = ToolSet.from_provider(provider).definitions()
        assert got == expected, label
        assert [list(d) for d in got] == [list(d) for d in expected], f"{label}: key order"
    sandbox_defs = ToolSet.from_provider(sandbox_provider).definitions()
    deferred = {d["name"] for d in sandbox_defs if d.get("defer_loading")}
    assert deferred and "read_file" not in deferred  # toolkit and MCP tools deferred, harness tools resident
    read_only = {d["name"]: d for d in ToolSet.from_provider(providers["read_only"]).definitions()}
    assert read_only["file_edit"]["strict"] is True
    # turn_end is the guard's report tool set (B1), composed beside the provider through the same
    # adapter: its passthrough key holds too.
    from auto_research.guard.report import compose

    assert {d["name"]: d for d in compose(providers["read_only"]).definitions()}["turn_end"]["strict"] is True


def test_from_provider_rereads_the_provider_on_every_view(tmp_path):
    provider = ReadOnlyToolProvider(roots=[tmp_path], include_text_search=False)
    tools = ToolSet.from_provider(provider, free=("late",), terminal=("late",))
    composed = ToolSet.compose(tools, ToolSet([_tool("own")]))
    assert "late" not in tools and tools.free_names() == frozenset()

    async def late(arguments):
        return ToolOutcome(text=f"late {arguments.get('x')}")

    provider.extra_tools.append(({"name": "late", "description": "added", "input_schema": {
        "type": "object", "properties": {"x": {"type": "string"}}}}, late))
    assert "late" in tools and tools.names()[-1] == "late"
    assert composed.names()[-2:] == ["late", "own"]
    assert tools.free_names() == tools.terminal_names() == {"late"}
    assert _run(tools.get("late").execute({"x": "y"})).text == "late y"
    provider.include_text_search = True
    assert {"text_search", "open_paper"} <= set(tools.names())
    # A live part that comes to collide with a static one is refused at read time.
    provider.extra_tools.append(({"name": "own", "description": "", "input_schema": {}}, late))
    with pytest.raises(ValueError, match="duplicate tool name: own"):
        composed.names()


def test_from_provider_execute_delegates_to_the_provider(tmp_path):
    (tmp_path / "notes.txt").write_text("alpha\nbeta\n")
    (tmp_path / "CLAUDE.md").write_text("governance")
    provider = ReadOnlyToolProvider(roots=[tmp_path])
    tool = ToolSet.from_provider(provider, read_only=("read_file", "list_dir")).get("read_file")
    assert tool.read_only and not tool.free and not tool.terminal
    via_set = _run(tool.execute({"path": str(tmp_path / "notes.txt")}))
    direct = _run(provider.execute("read_file", {"path": str(tmp_path / "notes.txt")}))
    assert not via_set.is_error and via_set.text == direct.text and "beta" in via_set.text
    assert _run(tool.execute({"path": str(tmp_path / "CLAUDE.md")})).is_error  # the provider's own guard


def test_live_reads_its_definitions_on_every_view_and_routes_each_call():
    """A3: ``ToolSet.live`` is the public live part the guards compose (``from_provider`` is it
    over a provider): definitions read per view, key order kept, flags by name, one router."""
    declared = [{"name": "a", "description": "A", "input_schema": {"type": "object", "properties": {}},
                 "strict": True}]
    routed = []

    async def route(name, arguments):
        routed.append((name, dict(arguments)))
        return ToolOutcome(text=f"{name} ran")

    tools = ToolSet.live(lambda: declared, route, free=("b",), terminal=("b",), read_only=("a",))
    assert tools.definitions() == declared and list(tools.definitions()[0]) == list(declared[0])
    assert tools.get("a").read_only and tools.free_names() == frozenset()
    declared.append({"name": "b", "description": "B"})
    snapshot = tools.snapshot()
    assert tools.names() == ["a", "b"] and tools.terminal_names() == tools.free_names() == {"b"}
    assert snapshot.get("b").input_schema == {"type": "object", "properties": {}}
    assert _run(snapshot.get("b").execute({"x": 1})).text == "b ran" and routed == [("b", {"x": 1})]


def test_from_provider_executes_a_shell_call_through_the_worker_provider(worker_provider):
    provider, sandbox, _ = worker_provider
    tools = ToolSet.from_provider(provider)
    shell = next(t for t in tools if t.name.endswith("bash_exec"))
    out = _run(shell.execute({"command": "echo hi"}))
    assert not out.is_error and "echo hi" in out.text
    [(kind, args)] = sandbox.mcp_calls
    assert kind.endswith("bash_exec") and args["command"] == "echo hi"
    assert args["cwd"] == str(provider.cwd)  # the provider completed the call, as in production


def test_the_channel_tool_set_composes_beside_a_provider_tool_set(tmp_path, monkeypatch):
    """The quick channel (``guard.channel``) is a tool set of its own beside the lead's provider set,
    composed as ``_react_loop`` composes it (``roles.seat_channel``), its free tools flagged."""
    from auto_research.agents.roles import seat_channel

    seat = _lead_seat(tmp_path, monkeypatch)
    provider = _lead_provider(tmp_path)
    base = ToolSet.from_provider(provider)
    tools = seat_channel(seat, provider).tool_set(base, provider=provider)
    assert tools.names()[:len(base.names())] == base.names()
    assert tools.names()[len(base.names()):] == ["message", "list_peers", "view_receipt", "wait_for_reply"]
    assert tools.free_names() == {"wait_for_reply", "list_peers"}
    out = _run(tools.get("list_peers").execute({}))
    assert not out.is_error and out.text.startswith("You can message:")


# ── import boundary ─────────────────────────────────────────────────────────────

#: What the harness's own source may import from this repository (plan §3; ruling 2026-11-18 adds
#: `env` and `config_paths` for the loop's caps). Everything else, including provenance/, agents/,
#: sandbox/, graph/ and the future guard/ and units/, is outside it; so is any third-party package.
_ALLOWED = {"harness", "models", "monitor", "schemas", "env", "config_paths"}
_HARNESS = "auto_research.harness"


def _module_name(path: Path, root: Path) -> str:
    rel = path.relative_to(root).with_suffix("")
    parts = [p for p in rel.parts if p != "__init__"]
    return ".".join([_HARNESS, *parts])


def _boundary_breaches(path: Path, root: Path) -> list[str]:
    """Every import in ``path`` (a module under ``root``, the harness folder) outside the boundary,
    plus every dynamic import (``importlib.import_module``, ``__import__``)."""
    module = _module_name(path, root)
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    found: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                if node.level - 1 >= len(base):
                    found.append(f"relative import beyond the top package (level {node.level})")
                    continue
                base = base[: len(base) - (node.level - 1)]
                stem = ".".join(base + ([node.module] if node.module else []))
            else:
                stem = node.module or ""
            names = [f"{stem}.{a.name}" if stem == "auto_research" or not node.module else stem
                     for a in node.names]
        elif isinstance(node, (ast.Name, ast.Attribute)):
            ident = node.id if isinstance(node, ast.Name) else node.attr
            if ident in ("import_module", "__import__"):
                found.append(f"dynamic import ({ident})")
        for name in names:
            top = name.split(".")[0]
            if top == "auto_research":
                parts = name.split(".")
                if len(parts) < 2 or parts[1] not in _ALLOWED:
                    found.append(name)
            elif top not in sys.stdlib_module_names:
                found.append(name)
    return found


def test_harness_imports_stay_inside_its_boundary():
    root = Path(harness_pkg.__file__).parent
    files = sorted(root.rglob("*.py"))
    assert files, "no harness modules found"
    breaches = [f"{path.relative_to(root)}: {b}" for path in files for b in _boundary_breaches(path, root)]
    assert breaches == []


def test_the_boundary_check_sees_every_way_out(tmp_path):
    root = tmp_path / "harness"
    (root / "sub").mkdir(parents=True)
    bad = root / "sub" / "bad.py"
    bad.write_text(
        "import auto_research\n"
        "from auto_research.provenance import x\n"
        "import auto_research.agents.react\n"
        "from auto_research import guard, models\n"
        "from ... import units\n"
        "from .... import beyond\n"
        "from .. import tools\n"
        "from ..tools import Tool\n"
        "import pydantic\n"
        "import importlib\n"
        "importlib.import_module('auto_research.graph')\n"
        "__import__('auto_research.sandbox')\n"
        "from auto_research.env import tool_search_config\n"
        "from auto_research.config_paths import repo_config_dir\n"
        "import json, re\n"
    )
    assert _boundary_breaches(bad, root) == [
        "auto_research",
        "auto_research.provenance",
        "auto_research.agents.react",
        "auto_research.guard",
        "auto_research.units",
        "relative import beyond the top package (level 4)",
        "pydantic",
        "dynamic import (import_module)",
        "dynamic import (__import__)",
    ]

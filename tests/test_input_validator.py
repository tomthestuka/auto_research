"""The input validator's tool-input job: argument kinds, defaults, files and
chosen values behind their call's handle (user rulings 2026-11-03; no LLM).

Drives the production entry points — ``ToolkitRegistry``, ``check_toolkit_manifests``,
``SandboxToolProvider.execute``, ``check_structural``, the report document
parser, ``check_bindings`` and ``render_html``'s value popover; only the sandbox's tool process is
a fake.
"""

import asyncio
import json
import sys
import textwrap
from pathlib import Path

import pytest

import auto_research.agents.react as react
from auto_research.agents.react import SandboxToolProvider
from auto_research.provenance import ReceiptStore
from auto_research.provenance.refs import argument_source, argument_value, call_arguments
from auto_research.sandbox.registry import ToolkitRegistry, check_toolkit_manifests, provider_schema
from tests.doubles import FakeRegistry
from tests.doubles import FakeSandbox
from tests.fixtures.toolkit import RECORDED_COMMIT
from tests.fixtures.reach import close_openers, opener_for

FIT = "research_toolkit.tk.fit"
REDUCE = "research_toolkit.tk.reduce"
SCHEMA = {
    "properties": {
        "bins": {"kind": "data", "type": "array"},
        "cl": {"kind": "parameter", "type": "number", "default": 0.68},
        "grid": {"kind": "parameter", "type": "array", "items": {"type": "number"}},
        "infile": {"kind": "path", "type": "string"},
        "label": {"kind": "setting", "type": "string"},
        "outdir": {"kind": "output", "shape": "folder", "type": "string"},  # where the reducer writes
    },
    "required": ["grid"],
}


@pytest.fixture(autouse=True)
def _pinned():
    """Each provider's reads, input hashing and products go through a real opener reading the test's
    folder (``tests.fixtures.reach.opener_for``), closed after the test."""
    yield
    close_openers()


def _tool(tmp_path):
    def run(module, fn, args):
        if "grid" not in args:  # the reducer: writes a file, declares it, and returns its numbers
            out = Path(args["outdir"]) / "spec.pha"
            out.write_text("PHA 1 2 3\n")
            payload = {"bins": [{"q": 0.0215103980}], "file": str(out)}
            return {"exit_code": 0, "stdout": json.dumps(payload), **payload,
                    "products": [{"path": str(out), "caption": "spectrum"}]}
        payload = {"received": args}
        return {"exit_code": 0, "stdout": json.dumps(payload, default=str), **payload}
    return run


def _provider(tmp_path, store, *, source="analyst_worker_0", schema=SCHEMA, refused=False):
    registry = FakeRegistry(known={FIT, REDUCE}, mcp=set(), schema=schema, refused=refused)
    return SandboxToolProvider(registry, FakeSandbox(tool_fn=_tool(tmp_path), commit=RECORDED_COMMIT), cwd=tmp_path / source,
                               receipts=store, receipt_source=source, opener=opener_for(tmp_path))


def _run(tools, kind, args):
    return asyncio.run(tools.execute(kind, args))


# -- the registry --------------------------------------------------------------------------------


def _toolkit(root: Path, properties: dict, required=(), **entry) -> Path:
    pkg = root / "demo_utils"
    (pkg / "skills").mkdir(parents=True)
    manifest = {"research_toolkit.demo_utils.fit": {
        "module": "demo_utils.lib", "fn": "fit", "description": "Fit a demo model.",
        "args_schema": {"type": "object", "properties": properties, "required": list(required)},
        "returns": {"$stdout": "measured"}, **entry}}
    (pkg / "skills" / "__init__.py").write_text(f"TOOL_MANIFEST = {manifest!r}\n")
    (pkg / "__init__.py").write_text("from demo_utils.skills import TOOL_MANIFEST\n")
    return root


@pytest.fixture
def _fresh_demo_modules():
    yield
    for name in [m for m in sys.modules if m.split(".")[0] == "demo_utils"]:
        del sys.modules[name]


def test_the_real_toolkit_declares_every_kind_and_every_return():
    from auto_research.sandbox.registry import check_toolkit_returns

    check_toolkit_returns()  # preflight's toolkit_returns on the configured research_toolkit
    check_toolkit_manifests()  # the configured research_toolkit: raises on any undeclared kind


@pytest.mark.parametrize("prop, required, said", [
    ({"x": {"type": "number"}}, (), "argument x declares no kind"),
    ({"x": {"kind": "number"}}, (), "declares kind 'number'"),
    ({"x": {"kind": "parameter"}}, (), "optional parameter x declares no default"),
    ({"x": {"kind": "output"}}, (), "output argument x declares no shape (one of folder, file, prefix)"),
    ({"x": {"kind": "output", "shape": "dir"}}, (), "output argument x declares no shape"),
    ({"x": {"kind": "output", "shape": "folder", "default": "out"}}, (), "output folder x declares a default"),
    ({"x": {"kind": "output", "shape": "file", "default": ".."}}, (), "declares a default that names no file"),
    ({"x": {"kind": "output", "shape": "prefix", "default": 3}}, (), "declares a default that names no file"),
])
def test_launch_refuses_a_manifest_the_validator_cannot_check(tmp_path, prop, required, said, _fresh_demo_modules):
    root = _toolkit(tmp_path / "tk", prop, required)
    registry = ToolkitRegistry(root)
    registry.load()
    assert any(said in e for e in registry.manifest_errors), registry.manifest_errors
    with pytest.raises(RuntimeError, match="input validator cannot check"):
        check_toolkit_manifests(root)


@pytest.mark.parametrize("prop, entry, said", [
    # Step 0b: a tool names records, never a store's location (the runtime's old fill-ins).
    ({"location": {"kind": "store"}}, {}, "argument location names a store's location"),
    ({"x": {"kind": "store"}}, {}, "argument x names a store's location"),
    ({"x": {"kind": "record", "default": {"store": "db", "bucket": "ixpe", "key": "k"}}}, {}, "record argument x declares a default"),
    ({}, {"writes": "db", "algorithm_version": "1"}, "writes is \"db\"; list the names of the stores"),
    ({}, {"writes": [], "algorithm_version": "1"}, "writes is []"),
    ({}, {"writes": ["db", "db"], "algorithm_version": "1"}, "each once"),
    ({}, {"writes": ["db", " "], "algorithm_version": "1"}, "list the names of the stores"),
    ({}, {"writes": ["db"]}, "declares writes and no algorithm_version"),
    ({}, {"algorithm_version": 2}, "algorithm_version is 2; write it as text"),
    ({}, {"writes": ["db"], "algorithm_version": " "}, "write it as text"),
])
def test_launch_refuses_a_store_location_and_an_unversioned_writer(tmp_path, prop, entry, said, _fresh_demo_modules):
    root = _toolkit(tmp_path / "tk", prop, (), **entry)
    registry = ToolkitRegistry(root)
    registry.load()
    assert any(said in e for e in registry.manifest_errors), registry.manifest_errors
    if "location" in said:  # the refusal names the replacement
        assert any("declare it as kind record" in e for e in registry.manifest_errors)
    with pytest.raises(RuntimeError, match="input validator cannot check"):
        check_toolkit_manifests(root)


def test_a_record_reader_and_a_versioned_writer_load_and_say_how_a_record_arrives(tmp_path, _fresh_demo_modules):
    root = _toolkit(tmp_path / "tk", {"events": {"kind": "record", "type": "object", "description": "Events."}},
                    ["events"], writes=["db"], algorithm_version="2")
    check_toolkit_manifests(root)
    registry = ToolkitRegistry(root)
    tool = "research_toolkit.demo_utils.fit"
    assert registry.writes(tool) == ["db"] and registry.algorithm_version(tool) == "2"
    [definition] = registry.tool_definitions()
    events = definition["input_schema"]["properties"]["events"]
    assert set(events) == {"description"}  # one record or a list of them: no type, no runtime key
    assert events["description"].startswith('Events. Pass {"store": "<store name>", "bucket": "<bucket>", "key": "<object key>"}')
    plain = ToolkitRegistry(_toolkit(tmp_path / "tk2", {"x": {"kind": "setting"}}))
    assert plain.writes(tool) == [] and plain.algorithm_version(tool) is None


def test_the_provider_schema_says_the_runtime_places_each_output(tmp_path, _fresh_demo_modules):
    """B1: an output argument reaches the model with no runtime key, never required, its
    description naming where the runtime puts it."""
    outputs = {"out_dir": {"kind": "output", "shape": "folder", "type": "string"},
               "outfile": {"kind": "output", "shape": "file", "type": "string", "description": "Grouped PHA."},
               "stem": {"kind": "output", "shape": "prefix", "type": "string", "default": "x"}}
    root = _toolkit(tmp_path / "tk", {**outputs, "label": {"kind": "setting", "type": "string"}},
                    ["outfile", "label"])
    [definition] = ToolkitRegistry(root).tool_definitions()
    schema = definition["input_schema"]
    props = schema["properties"]
    assert all({"kind", "shape", "default"}.isdisjoint(props[name]) for name in outputs)
    assert schema["required"] == ["label"]
    assert provider_schema({"properties": outputs, "required": ("outfile",)})["required"] == []
    assert props["out_dir"]["description"] == "The runtime gives this call its own folder here; leave it out."
    assert props["outfile"]["description"].startswith("Grouped PHA. A file name: the runtime places it in this call's own folder")
    assert props["stem"]["description"].endswith('keeping the name alone (leave it out for "x").')
    assert props["outfile"]["description"].endswith("(leave it out for the argument's name).")
    assert all(props[name]["type"] == "string" for name in outputs)


def test_a_declared_output_wins_over_the_legacy_figure_name(tmp_path):
    """`save_path` declared as an output keeps the model's file name; one declared as a path keeps
    the figure rule (FIGURE_PATH_ARGS: a `.png`). Both land in the call's own folder (B2)."""
    store = ReceiptStore(tmp_path / "receipts")
    for kind, expected in (
        ({"kind": "output", "shape": "file"}, lambda r: tmp_path / "w" / "products" / "fn" / r.call_id / "pd.pdf"),
        ({"kind": "path"}, lambda r: tmp_path / "w" / "products" / "fn" / r.call_id / "pd.png"),
    ):
        registry = FakeRegistry(known={FIT}, mcp=set(), schema={"properties": {"save_path": kind}})
        tools = SandboxToolProvider(registry, FakeSandbox(commit=RECORDED_COMMIT), cwd=tmp_path / "w", receipts=store,
                                    receipt_source="analyst_worker_0", opener=opener_for(tmp_path))
        out = _run(tools, FIT, {"save_path": "/tmp/pd.pdf"})
        assert not out.is_error, out.text
        result = store.receipts(source="analyst_worker_0", kind="result")[-1]
        assert tools.sandbox.tool_calls[-1][2]["save_path"] == str(expected(result))


@pytest.mark.parametrize("plant", ["a file", "a link out", "a link loop"])
def test_a_products_folder_that_cannot_be_made_is_an_error_result_and_makes_nothing_outside(tmp_path, plant):
    """Review of B1: the unit's shell writes its working folder; what it leaves at `products` turns
    the call into an error result the model reads, never a dead turn or a folder made elsewhere."""
    work, outside = tmp_path / "w", tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    if plant == "a file":
        (work / "products").write_text("x")
    elif plant == "a link out":
        (work / "products").symlink_to(outside)
    else:
        (work / "products").symlink_to(work / "products")
    registry = FakeRegistry(known={FIT}, mcp=set(), schema={"properties": {"o": {"kind": "output", "shape": "folder"}}})
    tools = SandboxToolProvider(registry, FakeSandbox(commit=RECORDED_COMMIT), cwd=work)
    out = _run(tools, FIT, {})
    assert out.is_error and "products folder could not be made" in out.text, out.text
    assert tools.sandbox.tool_calls == [] and list(outside.iterdir()) == []


def test_an_output_with_no_working_folder_to_place_it_in_is_never_run(tmp_path):
    registry = FakeRegistry(known={FIT}, mcp=set(), schema={"properties": {"o": {"kind": "output", "shape": "folder"}}})
    tools = SandboxToolProvider(registry, FakeSandbox(commit=RECORDED_COMMIT), cwd=None)
    out = _run(tools, FIT, {})
    assert out.is_error and "folder the runtime places" in out.text and tools.sandbox.tool_calls == []


def test_a_required_parameter_needs_no_default(tmp_path, _fresh_demo_modules):
    check_toolkit_manifests(_toolkit(tmp_path / "tk", {"x": {"kind": "parameter"}}, ["x"]))


def test_the_provider_schema_states_each_kind_and_carries_no_runtime_key(tmp_path, _fresh_demo_modules):
    root = _toolkit(tmp_path / "tk", SCHEMA["properties"], SCHEMA["required"])
    registry = ToolkitRegistry(root)
    [definition] = registry.tool_definitions()
    props = definition["input_schema"]["properties"]
    assert all("kind" not in p and "default" not in p for p in props.values())
    assert "type" not in props["bins"] and '{"$ref": "<handle>#/<key>"}' in props["bins"]["description"]
    assert props["cl"]["properties"]["value"] == {"type": "number"}
    assert "leave it out for the default, 0.68" in props["cl"]["description"]
    assert "leave it out" not in props["grid"]["description"]
    assert "type" not in props["infile"] and "a file a tool of yours returned" in props["infile"]["description"]
    assert props["label"] == {"type": "string"}
    assert '"reason": "<why this value>"' in definition["description"]
    assert provider_schema(None) == {"type": "object", "properties": {}}
    # A default on any kind is said, never dropped silently.
    other = provider_schema({"properties": {"mode": {"kind": "setting", "type": "string", "default": "fast"}}})
    assert other["properties"]["mode"] == {"type": "string", "description": 'Default: "fast".'}


@pytest.mark.parametrize("schema, said", [
    ({"properties": ["x"]}, "args_schema.properties is a list"),
    ("not a schema", "args_schema is a str"),
])
def test_a_malformed_manifest_is_a_problem_never_a_crash(tmp_path, schema, said, _fresh_demo_modules):
    from auto_research.provenance.inputs import manifest_problems

    assert any(said in p for p in manifest_problems("t", schema))
    pkg = tmp_path / "tk" / "demo_utils"
    (pkg / "skills").mkdir(parents=True)
    manifest = {"research_toolkit.demo_utils.fit": {"module": "m", "fn": "f", "description": "d",
                                                     "args_schema": schema}}
    (pkg / "skills" / "__init__.py").write_text(f"TOOL_MANIFEST = {manifest!r}\n")
    (pkg / "__init__.py").write_text("from demo_utils.skills import TOOL_MANIFEST\n")
    registry = ToolkitRegistry(tmp_path / "tk")
    registry.load()  # records, never raises
    assert any(said in e for e in registry.manifest_errors)


def test_a_disabled_tool_never_blocks_launch(tmp_path, monkeypatch, _fresh_demo_modules):
    import auto_research.graph.runtime as runtime
    from auto_research import config_paths, toolkit_contract

    root = _toolkit(tmp_path / "tk", {"x": {"type": "number"}})
    orch = {"toolkits": [{"name": "research_toolkit", "root": str(root), "template_package": "demo_utils",
                          "authoring_branch": "ai", "default_env": "analysis"}],
            "disabled_tools": ["research_toolkit.demo_utils.fit"]}
    toolkit_contract.bind(orch)  # the launch checks the demo toolkit (unbound after the test)
    monkeypatch.setattr(config_paths, "load_orchestration_config", lambda path=None: orch)
    check_toolkit_manifests()
    orch["disabled_tools"] = []
    with pytest.raises(RuntimeError, match="argument x declares no kind"):
        check_toolkit_manifests()


# -- the call path -------------------------------------------------------------------------------


def test_each_kind_arrives_its_way_and_the_tool_receives_plain_values(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    tools = _provider(tmp_path, store)
    _run(tools, REDUCE, {"label": "soft"})  # analyst_worker_0:r1 and its file d1
    out = _run(tools, FIT, {"bins": {"$ref": "analyst_worker_0:r1#/bins"},
                            "grid": {"value": [2.0, 4.0, 8.0], "reason": "the brief's three bands"},
                            "infile": {"$ref": "analyst_worker_0:d1"}, "label": "soft"})
    assert not out.is_error, out.text
    received = tools.sandbox.tool_calls[-1][2]
    assert received.pop("outdir").startswith(str(tmp_path / "analyst_worker_0" / "products" / "fn"))
    assert received == {"bins": [{"q": 0.0215103980}], "grid": [2.0, 4.0, 8.0], "cl": 0.68,
                        "infile": str(store.get("analyst_worker_0:d1").path), "label": "soft"}
    fit = store.get("analyst_worker_0:r2")
    assert fit.parents == ["analyst_worker_0:r1", "analyst_worker_0:d1"]
    # The call's record keeps the reason, the references and the default the runtime passed.
    recorded = call_arguments(store, fit.handle)
    assert recorded["grid"] == {"value": [2.0, 4.0, 8.0], "reason": "the brief's three bands"}
    assert recorded["cl"] == 0.68 and recorded["bins"] == {"$ref": "analyst_worker_0:r1#/bins"}


def test_a_call_breaking_a_kind_never_runs_and_says_what_to_write(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    tools = _provider(tmp_path, store)
    _run(tools, REDUCE, {})
    for args, said in (
        ({"bins": [{"q": 0.0215103980}], "grid": {"value": [2.0], "reason": "r"}}, "argument bins is a tool's output"),
        ({"grid": [2.0, 4.0]}, '{"value": <the value>, "reason": "<why this value>"}'),
        ({"grid": {"value": [2.0], "reason": ""}}, "argument grid is a parameter"),
        ({"grid": {"value": {"$ref": "analyst_worker_0:r1#/bins"}, "reason": "r"}}, "argument grid is a parameter"),
        ({"cl": 0.9, "grid": {"value": [2.0], "reason": "r"}}, "argument cl is a parameter"),
        ({"cl": None, "grid": {"value": [2.0], "reason": "r"}}, "argument cl is a parameter"),  # null is no default
        ({"norm": 0.379, "grid": {"value": [2.0], "reason": "r"}}, "argument norm is not one this tool takes"),
        ({"label": {"value": "soft", "reason": "r"}, "grid": {"value": [2.0], "reason": "r"}},
         "argument label is a setting, which takes no reason"),
    ):
        out = _run(tools, FIT, args)
        assert out.is_error and said in out.text, (args, out.text)
    assert len(tools.sandbox.tool_calls) == 1


def test_a_tool_whose_manifest_declares_no_kinds_cannot_run(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    tools = _provider(tmp_path, store, schema={"properties": {"grid": {"type": "array"}}}, refused=True)
    out = _run(tools, FIT, {"grid": [2.0]})
    assert out.is_error and "argument grid declares no kind" in out.text and "tool_request" in out.text
    assert tools.sandbox.tool_calls == []


def test_a_file_passes_as_its_path_only_while_it_matches_and_only_its_writers(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    tools = _provider(tmp_path, store)
    _run(tools, REDUCE, {})  # d1: spec.pha
    peer = _provider(tmp_path, store, source="analyst_worker_1")
    out = _run(peer, FIT, {"infile": {"$ref": "analyst_worker_0:d1"}, "grid": {"value": [2.0], "reason": "r"}})
    assert out.is_error and "a file analyst_worker_0's tool wrote" in out.text and "reproduce" in out.text
    out = _run(tools, FIT, {"infile": {"$ref": "analyst_worker_0:d1#/x"}, "grid": {"value": [2.0], "reason": "r"}})
    assert out.is_error and "passes as its path" in out.text
    spec = store.get("analyst_worker_0:d1").path
    Path(spec).write_text("PHA rewritten by a later call\n")
    out = _run(tools, FIT, {"infile": {"$ref": "analyst_worker_0:d1"}, "grid": {"value": [2.0], "reason": "r"}})
    assert out.is_error and "no longer matches its receipt" in out.text
    # A typed path runs (ruling 4: paths stay typeable).
    out = _run(tools, FIT, {"infile": str(spec), "grid": {"value": [2.0], "reason": "r"}})
    assert not out.is_error, out.text


def test_a_chosen_value_lives_behind_its_calls_handle(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    tools = _provider(tmp_path, store)
    _run(tools, FIT, {"grid": {"value": [2.0, 8.0], "reason": "the full IXPE band"}})
    assert argument_value(store, "analyst_worker_0:r1", "/$args/grid/1") == 8.0
    assert argument_source(store, "analyst_worker_0:r1", "/$args/grid") == "chosen by analyst_worker_0: the full IXPE band"
    # A later call of the same unit passes its own choice on by reference: one source of truth.
    out = _run(tools, FIT, {"grid": {"$ref": "analyst_worker_0:r1#/$args/grid"}})
    assert not out.is_error and tools.sandbox.tool_calls[-1][2]["grid"] == [2.0, 8.0]
    out = _run(tools, FIT, {"grid": {"$ref": "analyst_worker_0:r1#/$args/nope"}})
    assert out.is_error and "took no argument 'nope'" in out.text and "grid" in out.text


# -- the report side -----------------------------------------------------------------------------


def test_a_report_writes_a_chosen_value_as_its_calls_argument(tmp_path):
    from auto_research.provenance import check_bindings
    from auto_research.provenance.bindings import render_values

    store = ReceiptStore(tmp_path / "receipts")
    tools = _provider(tmp_path, store)
    _run(tools, FIT, {"grid": {"value": [2.0, 8.0], "reason": "the full band"},
                      "cl": {"value": 0.99, "reason": "the brief's 99% limit"}})
    text = "The scan used a {{analyst_worker_0:r1#/$args/cl}} confidence level."
    result = check_bindings(text, store, own_source="analyst_worker_0")
    assert not result.problems, result.problems
    assert render_values(text, store) == ("The scan used a ⟦choice 0.990 analyst_worker_0:r1#/$args/cl⟧ "
                                          "confidence level.")
    whole = check_bindings("Bands {{analyst_worker_0:r1#/$args/grid}}.", store, own_source="analyst_worker_0")
    assert any("not one value" in p for p in whole.problems)


# -- the gate ------------------------------------------------------------------------------------


def test_the_gate_fails_a_tool_whose_argument_declares_no_kind(tmp_path):
    from tests.test_gate import _make_repo, _spec, collect_targets
    from auto_research.sandbox.gate import check_structural

    repo = _make_repo(tmp_path)
    pkg = repo / "demo_utils"
    for sub in ("lib", "skills"):
        (pkg / sub).mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "lib" / "demo_help.py").write_text("def my_tool(x):\n    return {'x': x}\n")
    (pkg / "lib" / "test_demo.py").write_text("def test_my_tool():\n    assert True\n")

    def manifest(prop):
        (pkg / "skills" / "__init__.py").write_text(textwrap.dedent(f'''\
            TOOL_MANIFEST = {{"research_toolkit.demo_utils.my_tool": {{
                "module": "demo_utils.lib.demo_help", "fn": "my_tool", "description": "d",
                "args_schema": {{"properties": {{"x": {prop!r}}}}}}}}}
            '''))
        return {c.name: c for c in check_structural(repo, _spec(), collect_targets(repo))}["structural.argument_kinds"]

    missing = manifest({"type": "number"})
    assert not missing.passed and "argument x declares no kind" in missing.detail
    assert manifest({"kind": "parameter", "default": 1.0}).passed
    assert manifest({"kind": "record"}).passed

    # Step 0b: a writing tool declares its algorithm version, and a store location is refused.
    (pkg / "skills" / "__init__.py").write_text(textwrap.dedent('''\
        TOOL_MANIFEST = {"research_toolkit.demo_utils.my_tool": {
            "module": "demo_utils.lib.demo_help", "fn": "my_tool", "description": "d", "writes": ["db"],
            "args_schema": {"properties": {"location": {"kind": "store"}}}}}
        '''))
    check = {c.name: c for c in check_structural(repo, _spec(), collect_targets(repo))}["structural.argument_kinds"]
    assert not check.passed
    assert "declares writes and no algorithm_version" in check.detail
    assert "argument location names a store's location" in check.detail and "kind record" in check.detail


def test_data_takes_only_what_a_tool_returned_and_args_reach_only_chosen_or_passed_values(tmp_path):
    """Review 2026-11-03: a call's typed setting reached data arguments by reference; it carries no
    tool output and is refused when passed into another call, and a brief is never a source. A
    report's ``{{h#/$args/<name>}}`` names what call h was given, any argument (user ruling 4,
    2026-11-23): it resolves, and the same setting passed on as a ``$ref`` stays refused."""
    from auto_research.provenance import check_bindings
    store = ReceiptStore(tmp_path / "receipts")
    brief = store.mint_input("Fit at q = 0.5.")
    tools = _provider(tmp_path, store)
    _run(tools, FIT, {"grid": {"value": [2.0], "reason": "the band"}, "label": "[0.37959418926306543]"})
    grid = {"grid": {"value": [2.0], "reason": "r"}}
    out = _run(tools, FIT, {"bins": {"$ref": "analyst_worker_0:r1#/$args/grid"}, **grid})
    assert out.is_error and "argument bins is a tool's output" in out.text
    out = _run(tools, FIT, {"bins": {"$ref": f"{brief.handle}#"}, **grid})
    assert out.is_error and "comes from the tool that produces it" in out.text  # a brief is never a source
    out = _run(tools, FIT, {"grid": {"$ref": "analyst_worker_0:r1#/$args/label"}})
    assert out.is_error and "typed with no reason and no reference" in out.text
    out = _run(tools, FIT, {"grid": {"$ref": "analyst_worker_0:r1#/$args/cl"}})  # the default passed
    assert out.is_error and "typed with no reason and no reference" in out.text
    given = check_bindings("Value {{analyst_worker_0:r1#/$args/label}}.", store, own_source="analyst_worker_0")
    assert not given.problems, given.problems


def test_a_file_referenced_twice_is_read_once_while_it_stays_as_it_was(tmp_path, monkeypatch):
    import auto_research.provenance.store as store_module

    store = ReceiptStore(tmp_path / "receipts")
    tools = _provider(tmp_path, store)
    _run(tools, REDUCE, {})
    reads = []
    real = store_module.sha256_file
    monkeypatch.setattr(store_module, "sha256_file", lambda path: reads.append(path) or real(path))
    def call():
        out = _run(tools, FIT, {"infile": {"$ref": "analyst_worker_0:d1"}, "grid": {"value": [2.0], "reason": "r"}})
        assert not out.is_error, out.text
        return [p for p in reads if Path(p) == Path(store.get("analyst_worker_0:d1").path)]

    first = len(call())
    call(), call()
    assert len(call()) == first  # later references read nothing more while the file stays as it was


def test_a_tools_echo_of_a_chosen_value_is_accepted_and_read_as_a_choice(tmp_path):
    """Value boxes (rulings 2026-11-28; replacing the echo refusal of 2026-11-03): a returned value
    equal to what the call was given is cited like any returned value and shown as a choice, as its
    ``{{h#/$args/<name>}}`` is; a number typed beside a citation is text."""
    from auto_research.provenance import check_bindings
    from auto_research.provenance.bindings import render_values

    store = ReceiptStore(tmp_path / "receipts")
    tools = _provider(tmp_path, store)  # FIT echoes what it received under "received"
    _run(tools, FIT, {"grid": {"value": [2.0, 8.0], "reason": "the band"},
                      "cl": {"value": 0.9973, "reason": "3 sigma"}})
    for text in ("At {{analyst_worker_0:r1#/received/cl}} confidence.", "At {{analyst_worker_0:r1#/$args/cl}} confidence.",
                 "At 0.9973 confidence {{analyst_worker_0:r1}}."):
        assert not check_bindings(text, store, own_source="analyst_worker_0").problems, text
    assert render_values("At {{analyst_worker_0:r1#/received/cl}} confidence.", store) == (
        "At ⟦choice 0.997 analyst_worker_0:r1#/received/cl⟧ confidence.")


# -- what a tool returns: its manifest's roles (value boxes, row 3) --------------------------------


#: Every shape a ``returns`` mapping may take (CLAUDE.md §9.5 "return roles"), on a tool with an output.
_ALL_ROLES = {
    "$stdout": "measured", "$products": "log", "/fit_stat": "measured", "/free": "measured",
    "/*/store": "constant", "/*/bucket": {"role": "echo", "of": "label"},
    "/grid": {"role": "echo", "of": ["grid", "cl"]}, "/a~1b/~0c": "constant",
}


@pytest.mark.parametrize("returns", [_ALL_ROLES, "navigation",
                                     # equal depth, no value both can name: no conflict
                                     {"/*/store": "constant", "/*/bucket": "measured"},
                                     # a literal and a wildcard of different depths: the deeper one wins
                                     {"/*": "measured", "/fit/kT": "constant"},
                                     # equal depth and overlapping, but one role: no conflict
                                     {"/*": "measured", "/fit": "measured"},
                                     # one echo, its arguments listed in another order: one role
                                     {"/*": {"role": "echo", "of": ["grid", "cl"]}, "/fit": {"role": "echo", "of": ["cl", "grid"]}}])
def test_launch_accepts_each_shape_of_returns_and_the_registry_keeps_it_as_written(tmp_path, returns, _fresh_demo_modules):
    # A listing writes no products: its tool takes no output argument.
    props = {k: v for k, v in SCHEMA["properties"].items() if returns != "navigation" or k != "outdir"}
    root = _toolkit(tmp_path / "tk", props, ("grid",), returns=returns)
    registry = ToolkitRegistry(root)
    registry.load()
    assert registry.manifest_errors == []
    assert registry.returns("research_toolkit.demo_utils.fit") == returns
    check_toolkit_manifests(root)


@pytest.mark.parametrize("entry, said", [
    ({"returns": {}}, "returns is {}; declare a mapping"),
    ({"returns": ["/x"]}, "returns is [\"/x\"]; declare a mapping"),
    ({"returns": "listing"}, "returns is \"listing\"; declare a mapping"),
    ({"returns": {"fit_stat": "measured"}}, 'returns "fit_stat" is not a JSON pointer'),
    ({"returns": {"": "measured"}}, 'returns "" is not a JSON pointer'),
    ({"returns": {"/": "measured"}}, 'returns "/" is not a JSON pointer'),
    ({"returns": {"/a//b": "measured"}}, "is not a JSON pointer"),
    ({"returns": {"/a~2": "measured"}}, "is not a JSON pointer"),
    ({"returns": {"$stdout": "constant"}}, 'returns "$stdout" is "constant"; a text output is "measured" or "log"'),
    ({"returns": {"$stderr": "log"}}, 'returns "$stderr" is not a JSON pointer'),
    ({"returns": {"/x": "log"}}, 'returns "/x" is "log"; a returned value is "measured", "constant"'),
    ({"returns": {"/x": "echo"}}, 'returns "/x" is "echo"; a returned value is'),
    ({"returns": {"/x": {"role": "echo"}}}, "an echo is written"),
    ({"returns": {"/x": {"role": "measured", "of": "cl"}}}, "an echo is written"),
    ({"returns": {"/x": {"role": "echo", "of": []}}}, "name one argument, or a list of distinct arguments"),
    ({"returns": {"/x": {"role": "echo", "of": ["cl", "cl"]}}}, "a list of distinct arguments"),
    ({"returns": {"/x": {"role": "echo", "of": "nope"}}}, "is an echo of nope, which this tool does not take"),
    ({"returns": "navigation", "writes": ["db"], "algorithm_version": "1"}, "returns is \"navigation\" and the tool declares writes"),
    ({"returns": "navigation", "outdir_only": True}, "returns is \"navigation\" and the tool has an output argument"),
    ({"returns": {"/*": "measured", "/fit": "constant"}}, "returns /* and /fit can name one value with different roles (measured, constant)"),
    ({"returns": {"/*/kT": "measured", "/fit/*": {"role": "echo", "of": "cl"}}}, "returns /*/kT and /fit/* can name one value"),
    ({"returns": {"/*": {"role": "echo", "of": ["grid", "cl"]}, "/fit": {"role": "echo", "of": ["grid", "label"]}}},
     "(echo:grid,cl, echo:grid,label)"),
])
def test_launch_refuses_a_returns_that_cannot_be_recorded(tmp_path, entry, said, _fresh_demo_modules):
    entry = dict(entry)
    # Every case but one runs on a tool without an output argument (SCHEMA's reducer folder set aside).
    with_output = entry.pop("outdir_only", False)
    props = {k: v for k, v in SCHEMA["properties"].items() if with_output or k != "outdir"}
    root = _toolkit(tmp_path / "tk", props, ("grid",), **entry)
    registry = ToolkitRegistry(root)
    registry.load()
    assert any(said in e for e in registry.manifest_errors), registry.manifest_errors
    with pytest.raises(RuntimeError, match="input validator cannot check"):
        check_toolkit_manifests(root)


def test_returns_names_products_only_for_a_tool_with_an_output(tmp_path, _fresh_demo_modules):
    root = _toolkit(tmp_path / "tk", {"cl": {"kind": "parameter", "default": 0.68}}, (),
                    returns={"$stdout": "measured", "$products": "measured"})
    registry = ToolkitRegistry(root)
    registry.load()
    assert any("no output argument" in e and "$products" in e for e in registry.manifest_errors)


def test_a_call_through_the_registry_records_the_manifests_roles_and_defaults(tmp_path, _fresh_demo_modules):
    """The production path from a manifest to a receipt: the registry reads ``returns`` and a
    setting's ``default`` from the toolkit's manifest, the worker's provider hands both to the guard,
    and the call's receipts record the roles and the defaulted names; the setting's default reaches
    the tool and the call's record. A manifest whose ``returns`` cannot be recorded is listed for the
    launch and refused at the call."""
    props = {**SCHEMA["properties"], "mode": {"kind": "setting", "type": "string", "default": "fast"}}
    returns = {"$stdout": "measured", "/received": {"role": "echo", "of": ["grid", "cl", "mode", "label"]}}
    root = _toolkit(tmp_path / "tk", props, ("grid",), returns=returns)
    registry = ToolkitRegistry(root)
    store = ReceiptStore(tmp_path / "receipts")
    tools = SandboxToolProvider(registry, FakeSandbox(tool_fn=_tool(tmp_path), commit=RECORDED_COMMIT),
                                cwd=tmp_path / "analyst_worker_0", receipts=store, receipt_source="analyst_worker_0",
                                opener=opener_for(tmp_path))
    out = _run(tools, "research_toolkit.demo_utils.fit", {"grid": {"value": [2.0], "reason": "r"}, "label": "soft"})
    assert not out.is_error, out.text
    received = tools.sandbox.tool_calls[-1][2]
    assert received["mode"] == "fast" and received["cl"] == 0.68
    receipt = store.get("analyst_worker_0:r1")
    assert receipt.returns == {"$stdout": "measured", "/received": "echo:grid,cl,mode,label"}
    assert receipt.defaulted == ["cl", "mode"]
    assert call_arguments(store, receipt.handle)["mode"] == "fast"
    assert "[roles: $stdout measured · /received echo of grid, cl, mode, label]" in out.text

    # The same tool with a returns the static check refuses: listed for the launch, refused at the call.
    for name in [m for m in sys.modules if m.split(".")[0] == "demo_utils"]:
        del sys.modules[name]
    broken = _toolkit(tmp_path / "tk2", props, ("grid",), returns={"$stdout": "constant"})
    registry = ToolkitRegistry(broken)
    registry.load()
    assert registry.manifest_errors
    tools = SandboxToolProvider(registry, FakeSandbox(tool_fn=_tool(tmp_path), commit=RECORDED_COMMIT),
                                cwd=tmp_path / "analyst_worker_1", receipts=store, receipt_source="analyst_worker_1",
                                opener=opener_for(tmp_path))
    out = _run(tools, "research_toolkit.demo_utils.fit", {"grid": {"value": [2.0], "reason": "r"}})
    assert out.is_error and "This tool cannot run" in out.text and "a text output is" in out.text
    assert tools.sandbox.tool_calls == [] and store.receipts(source="analyst_worker_1") == []


def test_a_setting_default_is_filled_and_recorded_like_a_parameters(tmp_path):
    """``declared_defaults`` covers settings: a setting's manifest default is what the runtime passes
    when the model leaves the setting out; a setting without one is left to the tool; an output's
    default (a file name) is not an argument default."""
    from auto_research.provenance.inputs import declared_defaults

    schema = {"properties": {"cl": {"kind": "parameter", "default": 0.68}, "mode": {"kind": "setting", "default": "fast"},
                             "label": {"kind": "setting"}, "log": {"kind": "output", "shape": "file", "default": "fit.log"},
                             "p": {"kind": "path", "default": "x"}}}
    assert declared_defaults(schema) == {"cl": 0.68, "mode": "fast"}

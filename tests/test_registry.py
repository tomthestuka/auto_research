"""Deterministic tests for ToolkitRegistry dynamic discovery + reload (step 7).

Builds throwaway ``*_utils`` packages on disk under a temp toolkit_root, so no science
stack or research_toolkit checkout is needed.
"""

import sys
import textwrap

import pytest

from auto_research.sandbox.registry import ToolkitRegistry, _discover_manifest_packages


def _write_pkg(root, name, tools: dict[str, str], returns: str | None = '"navigation"'):
    """Create ``<root>/<name>/`` with a skills TOOL_MANIFEST exposing ``tools`` (tool→desc)."""
    pkg = root / name
    (pkg / "lib").mkdir(parents=True, exist_ok=True)
    (pkg / "skills").mkdir(parents=True, exist_ok=True)
    (pkg / "lib" / "__init__.py").write_text("")
    (pkg / "lib" / "help.py").write_text("def do(**kw):\n    return kw\n")
    entries = ",\n".join(
        f'    "{tk}": {{"module": "{name}.lib.help", "fn": "do", '
        f'"description": "{desc}", "args_schema": {{"type": "object", "properties": {{}}}}'
        + ("" if returns is None else f', "returns": {returns}') + "}"
        for tk, desc in tools.items()
    )
    (pkg / "skills" / "__init__.py").write_text(
        "TOOL_MANIFEST = {\n" + entries + "\n}\n"
    )
    (pkg / "__init__.py").write_text(
        textwrap.dedent(f"from {name}.skills import TOOL_MANIFEST\n")
    )
    return pkg


def _write_tool_config(root, name, body: str):
    """Write ``<root>/<name>/tool_config.yaml`` with raw YAML ``body``."""
    (root / name / "tool_config.yaml").write_text(textwrap.dedent(body))


@pytest.fixture
def cleanup_modules():
    before = set(sys.modules)
    yield
    for mod in set(sys.modules) - before:
        if mod.split(".")[0].endswith("_utils"):
            sys.modules.pop(mod, None)


def test_discovers_star_utils_packages(tmp_path):
    _write_pkg(tmp_path, "alpha_utils", {"research_toolkit.alpha_utils.t1": "first"})
    (tmp_path / "not_a_pkg_utils").mkdir()  # no __init__.py → ignored
    (tmp_path / "plain_dir").mkdir()
    assert _discover_manifest_packages(tmp_path) == ["alpha_utils"]


def test_load_indexes_manifest_tools(tmp_path, cleanup_modules):
    _write_pkg(tmp_path, "alpha_utils", {"research_toolkit.alpha_utils.t1": "first tool"})
    reg = ToolkitRegistry(tmp_path)
    reg.load()
    assert "research_toolkit.alpha_utils.t1" in reg.list_tools()


def test_manifest_description_wins_over_function_docstring(tmp_path, cleanup_modules):
    """The manifest entry IS the agent-facing interface (§9.2): ``skills/TOOL_MANIFEST`` is
    the ai-half and ``lib/`` docstrings are the human-half, so a ``lib/`` docstring never
    replaces the authored description. Until 2026-07-27 the registry overrode the manifest
    with ``fn.__doc__`` whenever the module imported, which silently discarded the coder's
    (and the co-lead's reviewed) description for any import-clean tool.
    """
    _write_pkg(tmp_path, "docs_utils", {"research_toolkit.docs_utils.t1": "the authored brief"})
    # Give the backing lib function a docstring — the human-half documentation.
    (tmp_path / "docs_utils" / "lib" / "help.py").write_text(
        'def do(**kw):\n    """Long human-half docstring for a person reading lib/."""\n'
        "    return kw\n"
    )
    reg = ToolkitRegistry(tmp_path)
    reg.load()
    assert reg.spec("research_toolkit.docs_utils.t1")["description"] == "the authored brief"
    # ...and it reaches the model-facing definitions too (names are sanitized there).
    # Every toolkit tool's description ends with how to pass another tool's output on (`$ref`).
    from auto_research.sandbox.registry import REF_NOTE

    descriptions = [d["description"] for d in reg.tool_definitions()]
    assert "the authored brief" + REF_NOTE in descriptions


def test_reload_picks_up_modified_manifest(tmp_path, cleanup_modules):
    _write_pkg(tmp_path, "beta_utils", {"research_toolkit.beta_utils.t1": "first"})
    reg = ToolkitRegistry(tmp_path)
    reg.load()
    assert set(reg.list_tools()) == {"research_toolkit.beta_utils.t1"}

    # Extend the manifest (extend_existing) and reload.
    _write_pkg(tmp_path, "beta_utils", {"research_toolkit.beta_utils.t1": "first", "research_toolkit.beta_utils.t2": "second"})
    reg.reload()
    assert set(reg.list_tools()) == {"research_toolkit.beta_utils.t1", "research_toolkit.beta_utils.t2"}


def test_reload_discovers_new_package(tmp_path, cleanup_modules):
    _write_pkg(tmp_path, "gamma_utils", {"research_toolkit.gamma_utils.t1": "g1"})
    reg = ToolkitRegistry(tmp_path)
    reg.load()
    assert set(reg.list_tools()) == {"research_toolkit.gamma_utils.t1"}

    # A brand-new package (new_package disposition, e.g. heasarc_utils) appears on reload.
    _write_pkg(tmp_path, "delta_utils", {"research_toolkit.delta_utils.t1": "d1"})
    reg.reload()
    assert set(reg.list_tools()) == {"research_toolkit.gamma_utils.t1", "research_toolkit.delta_utils.t1"}


def test_call_timeout_ceiling_defaults_to_global(tmp_path, cleanup_modules):
    from auto_research.env import sandbox_call_timeout_default

    default = sandbox_call_timeout_default()  # from config/orchestration.yaml (ships 300)
    assert default == 300
    _write_pkg(tmp_path, "alpha_utils", {"research_toolkit.alpha_utils.t1": "first"})  # no tool_config.yaml
    reg = ToolkitRegistry(tmp_path)
    reg.load()
    assert reg.call_timeout_ceiling("research_toolkit.alpha_utils.t1") == default
    assert reg.call_timeout_ceiling("mcp.builtin.bash_exec") == default  # unknown/MCP → default
    assert reg.call_timeout_ceiling("nope") == default


def test_tool_config_sets_per_tool_ceiling(tmp_path, cleanup_modules):
    _write_pkg(tmp_path, "zeta_utils", {"research_toolkit.zeta_utils.acquire": "dl", "research_toolkit.zeta_utils.peek": "p"})
    _write_tool_config(
        tmp_path,
        "zeta_utils",
        """
        call_timeout_s:
          acquire: 1800
        default_call_timeout_s: 120
        """,
    )
    reg = ToolkitRegistry(tmp_path)
    reg.load()
    assert reg.call_timeout_ceiling("research_toolkit.zeta_utils.acquire") == 1800   # explicit
    assert reg.call_timeout_ceiling("research_toolkit.zeta_utils.peek") == 120        # package default
    # large values are honored as-is (no hard clamp — trusted infra)
    _write_tool_config(tmp_path, "zeta_utils", "call_timeout_s:\n  acquire: 21600\n")
    reg.reload()
    assert reg.call_timeout_ceiling("research_toolkit.zeta_utils.acquire") == 21600   # honored, not clamped


def test_reload_preserves_mcp_and_disabled(tmp_path, cleanup_modules):
    _write_pkg(tmp_path, "eps_utils", {"research_toolkit.eps_utils.t1": "keep", "research_toolkit.eps_utils.t2": "drop"})
    reg = ToolkitRegistry(tmp_path, disabled_tools=["research_toolkit.eps_utils.t2"])

    class FakeMCP:
        def list_kinds(self):
            return ["mcp.builtin.bash_exec"]

        def describe(self, kind):
            return "run bash"

        def schema(self, kind):
            return {"type": "object", "properties": {}}

    reg.load_mcp(FakeMCP())
    reg.load()
    assert reg.is_mcp("mcp.builtin.bash_exec")
    assert "research_toolkit.eps_utils.t2" not in reg.list_tools()  # disabled filtered

    reg.reload()
    assert reg.is_mcp("mcp.builtin.bash_exec")  # MCP index preserved across reload
    assert "research_toolkit.eps_utils.t2" not in reg.list_tools()  # disabled still filtered
    assert "research_toolkit.eps_utils.t1" in reg.list_tools()


def test_a_package_names_the_environment_its_tools_run_in(tmp_path, cleanup_modules):
    """B3b: `env:` in tool_config.yaml routes the package's tools; every toolkit tool declares the
    caller's `env` choice, and a routed tool's description names its tested environment."""
    _write_pkg(tmp_path, "stack_utils", {"research_toolkit.stack_utils.fit": "fits"})
    _write_pkg(tmp_path, "plain_utils", {"research_toolkit.plain_utils.look": "looks"})
    _write_tool_config(tmp_path, "stack_utils", "env: sherpa\n")
    reg = ToolkitRegistry(tmp_path)
    assert reg.tool_env("research_toolkit.stack_utils.fit") == "sherpa"
    assert reg.tool_env("research_toolkit.plain_utils.look") is None
    defs = {d["name"]: d for d in reg.tool_definitions()}
    from auto_research.sandbox.registry import REF_NOTE

    assert defs["research_toolkit_stack_utils_fit"]["description"] == "fits\n\nRuns in its tested environment ar-sherpa." + REF_NOTE
    assert defs["research_toolkit_plain_utils_look"]["description"] == "looks" + REF_NOTE
    assert "env" in defs["research_toolkit_plain_utils_look"]["input_schema"]["properties"]
    _write_tool_config(tmp_path, "stack_utils", "default_call_timeout_s: 60\n")
    reg.reload()
    assert reg.tool_env("research_toolkit.stack_utils.fit") is None


def test_a_package_without_a_manifest_literal_is_recorded_and_refused_at_launch(tmp_path, cleanup_modules):
    from auto_research.sandbox.registry import check_toolkit_manifests

    _write_pkg(tmp_path, "alpha_utils", {"research_toolkit.alpha_utils.t1": "first"})
    computed = _write_pkg(tmp_path, "beta_utils", {"research_toolkit.beta_utils.t1": "second"})
    (computed / "skills" / "__init__.py").write_text("TOOL_MANIFEST = dict(build())\n")  # not data
    empty = tmp_path / "gamma_utils"
    empty.mkdir()
    (empty / "__init__.py").write_text("")

    reg = ToolkitRegistry(tmp_path)
    reg.load()
    assert "research_toolkit.alpha_utils.t1" in reg.list_tools()
    assert set(reg.import_errors) == {"beta_utils", "gamma_utils"}
    assert "dict literal" in reg.import_errors["beta_utils"]
    assert "cannot be read" in reg.import_errors["gamma_utils"]
    with pytest.raises(RuntimeError, match=r"beta_utils \(beta_utils/skills/__init__.py holds no.*gamma_utils"):
        check_toolkit_manifests(tmp_path)


def test_the_registry_runs_no_toolkit_code(tmp_path, cleanup_modules):
    """Unjailed is not accepted (D25): the manifest is read as data, so a package whose import
    would run code is indexed without that code running in the orchestrator."""
    pkg = _write_pkg(tmp_path, "loud_utils", {"research_toolkit.loud_utils.t1": "first"})
    marker = tmp_path / "ran"
    for source in (pkg / "__init__.py", pkg / "skills" / "__init__.py"):
        source.write_text(f"open({str(marker)!r}, 'w').close()\n" + source.read_text())
    reg = ToolkitRegistry(tmp_path)
    reg.load()
    reg.reload()
    assert reg.list_tools() == ["research_toolkit.loud_utils.t1"]
    assert not marker.exists() and "loud_utils" not in sys.modules


def test_a_toolkit_whose_packages_all_load_passes_the_launch_check(tmp_path, cleanup_modules):
    from auto_research.sandbox.registry import check_toolkit_manifests

    _write_pkg(tmp_path, "delta_utils", {"research_toolkit.delta_utils.t1": "first"})
    check_toolkit_manifests(tmp_path)


def test_the_launch_refuses_a_tool_without_returns_and_names_what_to_declare(tmp_path, cleanup_modules):
    from auto_research.sandbox.registry import check_toolkit_manifests, check_toolkit_returns

    _write_pkg(tmp_path, "delta_utils", {"research_toolkit.delta_utils.t1": "first"}, returns=None)
    for launch_check in (check_toolkit_manifests, check_toolkit_returns):
        with pytest.raises(RuntimeError) as refused:
            launch_check(tmp_path)
        text = str(refused.value)
        assert "research_toolkit.delta_utils.t1: it declares no returns" in text
        assert str(tmp_path) in text and '"navigation"' in text and "$stdout" in text


def test_the_launch_refuses_a_malformed_returns_with_the_shared_rule(tmp_path, cleanup_modules):
    from auto_research.provenance.inputs import returns_problems
    from auto_research.sandbox.registry import check_toolkit_returns

    _write_pkg(tmp_path, "delta_utils", {"research_toolkit.delta_utils.t1": "first"}, returns='{"/n": "guess"}')
    [problem] = returns_problems("research_toolkit.delta_utils.t1", {"/n": "guess"})
    with pytest.raises(RuntimeError) as refused:
        check_toolkit_returns(tmp_path)
    assert problem in str(refused.value)


def test_a_manifest_changed_after_its_literal_is_not_read_as_that_literal(tmp_path, cleanup_modules):
    """The data read is the manifest the package exposes: a later assignment or mutation of
    `TOOL_MANIFEST` (the gate's `structural.manifest_literal` rule) leaves the package with no tools."""
    from auto_research.sandbox.registry import manifest_literal

    literal = "TOOL_MANIFEST = {'a': {'module': 'm', 'fn': 'f'}}\n"
    assert manifest_literal(literal) == {"a": {"module": "m", "fn": "f"}}
    for later in ("TOOL_MANIFEST['b'] = {}\n", "TOOL_MANIFEST.update(b={})\n", "TOOL_MANIFEST = {}\n",
                  "from .extra import TOOL_MANIFEST\n"):
        assert manifest_literal(literal + later) is None, later
    pkg = _write_pkg(tmp_path, "late_utils", {"research_toolkit.late_utils.t1": "first"})
    with (pkg / "skills" / "__init__.py").open("a") as handle:
        handle.write("TOOL_MANIFEST['research_toolkit.late_utils.t2'] = {}\n")
    reg = ToolkitRegistry(tmp_path)
    reg.load()
    assert reg.list_tools() == [] and "late_utils" in reg.import_errors


def test_returns_reads_the_manifests_roles_as_written_and_none_when_undeclared(tmp_path, cleanup_modules):
    """``ToolkitRegistry.returns``: a tool's manifest ``returns`` as written (a mapping of roles, or
    ``"navigation"``), ``None`` for a tool that declares none; the shape check is the launch's."""
    _write_pkg(tmp_path, "alpha_utils", {"research_toolkit.alpha_utils.t1": "plain",
                                         "research_toolkit.alpha_utils.t2": "listing"}, returns=None)
    manifest = tmp_path / "alpha_utils" / "skills" / "__init__.py"
    manifest.write_text(manifest.read_text().replace(
        '"description": "listing",', '"description": "listing", "returns": "navigation",').replace(
        '"description": "plain",', '"description": "plain", "returns": {"$stdout": "log", "/n": "measured"},'))
    reg = ToolkitRegistry(tmp_path)
    reg.load()
    assert reg.manifest_errors == []
    assert reg.returns("research_toolkit.alpha_utils.t1") == {"$stdout": "log", "/n": "measured"}
    assert reg.returns("research_toolkit.alpha_utils.t2") == "navigation"
    _write_pkg(tmp_path, "beta_utils", {"research_toolkit.beta_utils.t3": "none"}, returns=None)
    reg.reload()
    assert reg.returns("research_toolkit.beta_utils.t3") is None

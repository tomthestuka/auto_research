"""Row D1 (module unit_repl, user ruling 2026-12-04 3): what a shell does is the shell's. ``list_dir`` (the
in-process tool set and the shell server's copy) and ``catalog_query`` with its SQL are dropped from every
team unit: a unit lists folders with ``ls`` in its shell and finds stored data through the toolkit's
``data_catalog``. Since row C1 the co-lead is a unit with a shell, so the read-only provider declares no
``list_dir`` either. Receipts an earlier run minted under the dropped names still read as navigation."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest
import yaml

from auto_research.units import DefinitionError, load_definitions
from tests.test_read_file_paging import worker  # noqa: F401 - the worker's real provider and opener
from tests.test_unit_definitions import _copy_units

DROPPED_SETS = ("list_dir", "catalog")
DROPPED_TOOLS = ("list_dir", "catalog_query", "mcp_builtin_list_dir")
PROMPTS = Path(__file__).resolve().parents[1] / "prompts"


@pytest.mark.parametrize("dropped", DROPPED_SETS)
def test_a_definition_naming_a_dropped_tool_set_is_refused_at_load(tmp_path, dropped):
    folder = _copy_units(tmp_path)
    path = folder / "analyst.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["tool_sets"] = [*data["tool_sets"], dropped]
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(DefinitionError) as refused:
        load_definitions(folder)
    assert f"tool_sets: unknown name '{dropped}'" in str(refused.value), refused.value


def test_the_tool_sets_are_the_four_left_and_retire_and_execution_brings_the_shell_and_environments():
    from auto_research.sandbox.registry import ToolkitRegistry
    from auto_research.units.definitions import EXECUTION_TOOLS, TOOL_SETS
    from auto_research.units.runtimes import BASIC_SETS

    # The four left after row D1, and module retire's ``retire`` (store_space, retire_product).
    assert set(TOOL_SETS) == {"read_file", "web", "papers", "literature", "retire"}
    assert EXECUTION_TOOLS == (ToolkitRegistry._function_name("mcp.builtin.bash_exec"), "list_env", "use_env")
    assert "list_dir" not in BASIC_SETS


def test_the_shell_server_serves_bash_exec_alone():
    from auto_research.sandbox import builtin_server

    assert [tool.name for tool in asyncio.run(builtin_server.mcp.list_tools())] == ["bash_exec"]


def test_no_seat_of_the_configured_team_names_a_dropped_tool_set():
    from auto_research.graph.runtime import configured_topology

    definitions = load_definitions()
    seats = configured_topology().seats
    assert seats
    for seat in seats:
        tool_sets = (seat.edits or {}).get("tool_sets", definitions[seat.definition].tool_sets)
        assert not set(tool_sets) & set(DROPPED_SETS), (seat.name, tool_sets)


def test_the_catalog_query_module_is_gone():
    assert importlib.util.find_spec("auto_research.store.query") is None


def test_no_prompt_or_runtime_note_names_a_dropped_tool():
    named = {path.name: [tool for tool in DROPPED_TOOLS if tool in path.read_text(encoding="utf-8")]
             for path in sorted(PROMPTS.glob("*.md")) if path.name != "DOCS.md"}  # DOCS.md is build-time
    assert {name: tools for name, tools in named.items() if tools} == {}


def test_a_units_read_of_a_folder_sends_it_to_its_shell(worker):  # noqa: F811 - the fixture
    provider, allowed, _ = worker
    out = asyncio.run(provider.execute("read_file", {"path": str(allowed / "w0")}))
    assert out.is_error and "is a folder; list it in your shell (ls)" in out.text, out.text


def test_the_read_only_provider_lists_no_folder_since_c1(tmp_path):
    """Row C1 (replacing D1's interim guard, finding 1): the co-lead lists folders in its own shell, so
    the read-only provider declares no ``list_dir``, refuses it as no such tool, and sends a folder's
    read to the shell."""
    from auto_research.agents.react import ReadOnlyToolProvider
    from auto_research.sandbox.opener import Opener

    (tmp_path / "tree").mkdir()
    opener = Opener.for_unit(read=(tmp_path / "tree",), tmp=None, label="opener-test")
    try:
        provider = ReadOnlyToolProvider(roots=[tmp_path / "tree"], opener=opener)
        assert "list_dir" not in {d["name"] for d in provider.tool_definitions()}
        out = asyncio.run(provider.execute("read_file", {"path": str(tmp_path / "tree")}))
        listed = asyncio.run(provider.execute("list_dir", {"path": str(tmp_path / "tree")}))
    finally:
        opener.close()
    assert out.is_error and "list it in your shell (ls)" in out.text, out.text
    assert listed.is_error, listed.text


def test_receipts_under_the_dropped_names_still_read_as_navigation():
    """Guard: an earlier run's receipts keep their meaning (``provenance.store.NOT_EVIDENCE_NAMES``)."""
    from auto_research.provenance.store import NOT_EVIDENCE_NAMES

    assert {"list_dir", "mcp.builtin.list_dir", "catalog_query"} <= set(NOT_EVIDENCE_NAMES)

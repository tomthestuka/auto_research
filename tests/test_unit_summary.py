"""Each unit definition's one-line ``summary`` (user ruling 2026-11-30): required by the definition
model, and the one source of what a unit is for, read by the ``spawn`` tool's description, ``list_peers``,
the overseer's team view, ``/help``'s roster and the definitions' JSON Schema. Quick: each reader through
its production entry point."""

from __future__ import annotations

import asyncio

import pytest


def test_every_template_states_what_it_is_for_in_one_line():
    from pydantic import ValidationError

    from auto_research.schemas.unit import UnitDefinition
    from auto_research.units.definitions import definition_json_schema, load_definitions

    definitions = load_definitions()
    assert set(definitions) == {"reviewer", "librarian_io", "analyst_lead", "analyst_worker", "overseer"}
    assert all(d.summary.strip() and "\n" not in d.summary for d in definitions.values())
    data = definitions["reviewer"].model_dump(mode="json")
    for summary in (None, "", "two\nlines"):
        with pytest.raises(ValidationError, match="summary"):
            UnitDefinition.model_validate({**data, "summary": summary} if summary is not None else
                                          {k: v for k, v in data.items() if k != "summary"})
    schema = definition_json_schema()
    assert "summary" in schema["required"] and schema["properties"]["summary"]["description"]


def test_the_spawn_tool_names_each_definition_with_its_summary():
    from auto_research.agents.react import spawn_tool_def
    from auto_research.units.definitions import definition_of

    names = ("analyst_worker", "librarian_io")
    described = spawn_tool_def(names)["input_schema"]["properties"]["definition"]["description"]
    assert described == "What the child is: " + "; ".join(
        f"{name}: {definition_of(name).summary.rstrip('.')}" for name in names) + "."


def test_list_peers_names_each_unit_by_its_summary(tmp_path, monkeypatch):
    from auto_research.agents.roles import AnalystLeadAgent, ReviewerAgent, seat_channel
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.run_control import RunControl
    from auto_research.units.definitions import definition_of
    from auto_research.units.wiring import attach_channel
    from tests.seats import NoCallModel
    from tests.test_harness_tools import _lead_provider

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    lead, reviewer = AnalystLeadAgent(model=NoCallModel()), ReviewerAgent(model=NoCallModel())
    lead.agent_key, reviewer.agent_key = "analyst_lead", "reviewer"
    attach_channel([lead, reviewer], run_id="summary-run", run_control=RunControl())
    provider = _lead_provider(tmp_path)
    from auto_research.harness.tools import ToolSet

    tools = seat_channel(lead, provider).tool_set(ToolSet.from_provider(provider), provider=provider)
    out = asyncio.run(tools.get("list_peers").execute({}))
    assert f"- reviewer — {definition_of('reviewer').summary.rstrip('.')} (" in out.text


def test_help_shows_each_seat_with_its_summary(tmp_path, monkeypatch):
    from auto_research.graph.runtime import command_context
    from auto_research.hitl.commands import dispatch_command
    from auto_research.run_control import RunControl
    from auto_research.units.definitions import definition_of
    from tests.test_seats import _units

    units = _units(1)
    context = command_context(RunControl(), reviewer=units["reviewer"], io_agent=units["librarian_io"],
                              lead=units["analyst_lead"], workers=[units["analyst_worker_0"]], monitor=None,
                              run_id="summary-run")
    out = asyncio.run(dispatch_command("/help", context))
    for key, name in (("reviewer", "reviewer"), ("librarian_io", "librarian_io"), ("analyst_lead", "analyst_lead"),
                      ("analyst_worker_0", "analyst_worker")):
        line = next(line for line in out.splitlines() if f"`{key}`" in line)
        assert line.endswith(f"— {definition_of(name).summary}"), line

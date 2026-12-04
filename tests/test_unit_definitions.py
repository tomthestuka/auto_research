"""The unit definitions (Phase 3 step 1, C1): ``config/units/<name>.yaml`` through ``auto_research.units``.

Each definition must hold exactly today's values. The tests read those values from production: the
role classes the graph builds; real turns of each seat through the invariant drivers
(``tests/invariants/drivers.py``, every seat built as ``run_research`` builds it), which show the
report jobs ``turn_end`` runs (the class of the definition's report kind, ``orchestration.yaml``
``report_jobs``) and the cap key the budget reads; the read-only tool loop production
gives the lead (``units.wiring.readonly_tools_for``); and the tools each seat offers its model,
recorded from the drivers by ``tests/test_guard_exit.py`` in ``tests/fixtures/report_tool_definitions.json``
(that test fails when production offers anything else).
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sys
from pathlib import Path

import jsonschema
import pytest
import yaml

from auto_research.agents.prompts import PROMPT_FILENAMES
from auto_research.agents.librarian_tools import LIBRARIAN_SOURCE
from auto_research.agents.react import CHANNEL_TOOLS
from auto_research.agents.reviewer_tools import REVIEWER_SOURCE
from auto_research.agents.report_edit import ANALYST_BLOCKS, LIBRARIAN_BLOCKS, REVIEWER_BLOCKS
from auto_research.agents.roles import AnalystAgent, AnalystAgent, LibrarianIOAgent, ReviewerAgent
from auto_research.config_paths import CONFIG_DIR_ENV, repo_config_dir
from auto_research.guard.report import REPORT_TOOLS
from auto_research.schemas import AnalystReport, ReviewerReport, UnitDefinition
from auto_research.schemas.artifacts import HANDLE_PATTERN
from auto_research.schemas.literature import LiteratureReport
from auto_research.toolkit_contract import toolkits
from auto_research.units import DefinitionError, definition_json_schema, load_definitions
from auto_research.units.definitions import (
    CAP_KEYS,
    CODING_PIPELINE_TOOLS,
    EXECUTION_TOOLS,
    REPORTS,
    TOOL_SETS,
    UNIT_PROMPTS,
    units_dir,
)
from tests.invariants.drivers import open_run

NAMES = ("reviewer", "librarian_io", "analyst")

#: The class the graph builds for each definition (``graph.runtime.run_research``).
ROLE_CLASS = {
    "reviewer": ReviewerAgent,
    "librarian_io": LibrarianIOAgent,
    "analyst": AnalystAgent,
}

#: Each definition's seat in the recorded tool names (the drivers' role names).
FIXTURE_SEAT = {"reviewer": "reviewer", "librarian_io": "librarian", "analyst": "worker"}

FIXTURE = Path(__file__).parent / "fixtures" / "report_tool_definitions.json"



@pytest.fixture(scope="module")
def definitions():
    return load_definitions()


@pytest.fixture(scope="module")
def offered():
    """Each seat's offered tool names, as production offers them (see the module docstring)."""
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


# -- loading -----------------------------------------------------------------------------------


def test_the_four_definitions_load_on_the_default_config(definitions):
    # The team definitions, the overseer's (opt-in per run, units.overseer) and the co-lead's (row C1).
    assert set(definitions) == {*NAMES, "overseer", "colead"}
    assert all(isinstance(d, UnitDefinition) for d in definitions.values())


def test_the_definitions_are_read_from_the_configured_directory(tmp_path, monkeypatch):
    # The reviewer names its toolkit (row E1), so its configuration declares one.
    for name in ("models.yaml", "model_capabilities.yaml", "orchestration.yaml"):
        shutil.copy(repo_config_dir() / name, tmp_path / name)
    (tmp_path / "units").mkdir()
    shutil.copy(repo_config_dir() / "units" / "reviewer.yaml", tmp_path / "units" / "reviewer.yaml")
    monkeypatch.setenv(CONFIG_DIR_ENV, str(tmp_path))
    assert units_dir() == tmp_path / "units"
    assert set(load_definitions()) == {"reviewer"}


def test_a_folder_without_definitions_is_refused(tmp_path):
    with pytest.raises(DefinitionError, match="no unit definition"):
        load_definitions(tmp_path)


def _copy_units(tmp_path: Path) -> Path:
    folder = tmp_path / "units"
    shutil.copytree(repo_config_dir() / "units", folder)
    return folder


def _set(data: dict, dotted: str, value) -> None:
    *path, last = dotted.split(".")
    for key in path:
        data = data[key]
    if value is _DROP:
        del data[last]
    else:
        data[last] = value


_DROP = object()

#: (file, field, value, what the refusal says): one edit of today's definition per refusal.
REFUSALS = [
    ("analyst", "validators", ["analyst_report_problems"], "Extra inputs are not permitted"),
    ("reviewer", "tool_sets", ["read_file", "shell"], "unknown name 'shell'"),
    ("librarian_io", "report", "LibrarianReport", "unknown name 'LibrarianReport'"),
    ("reviewer", "prompt", "coder.md", "unknown name 'coder.md'"),
    ("analyst", "model", "no_such_role", "unknown name 'no_such_role'"),
    ("analyst", "toolkits", ["other_toolkit"], "unknown name 'other_toolkit'"),
    ("reviewer", "caps.react_loop", "react_loop_absolute_cap", "unknown name 'react_loop_absolute_cap'"),
    ("reviewer", "name", "reviewer2", "differs from the file's stem"),
    ("reviewer", "reach.network", "no", "valid boolean"),
    ("analyst", "grant", _DROP, "Field required"),
    ("analyst", "grant.spawn", ["Analyst-Worker"], "should match pattern"),
    ("analyst", "grant.author_tools", ["no_such_toolkit"], "grant.author_tools: unknown name 'no_such_toolkit'"),
    ("librarian_io", "grant.author_tools", ["research_toolkit"], "'literature_report' holds no briefs"),
    ("analyst", "grant.children", ["analyst"], "Extra inputs are not permitted"),
    ("analyst", "coding_pipeline", "research_toolkit", "Extra inputs are not permitted"),
    ("reviewer", "grant.max_agents", 0, "greater than or equal to 1"),
    ("reviewer", "grant.max_depth", "5", "valid integer"),
    ("analyst", "spawn", ["analyst"], "Extra inputs are not permitted"),
    ("analyst", "environments", ["analysis"], "Extra inputs are not permitted"),
    ("librarian_io", "caps", _DROP, "Field required"),
    ("reviewer", "source", "rev:d1", "should match pattern"),
    ("analyst", "execution", _DROP, "Field required"),
    ("analyst", "execution", "yes", "valid boolean"),
    ("overseer", "toolkits", ["research_toolkit"], "execution must be true"),
    ("reviewer", "tool_sets", ["read_file", "web", "papers", "literature"], "more than once"),
]


#: Stable ids (step 4a): a value's repr may hold an address (``_DROP``), and xdist workers must collect the same ids.
REFUSAL_IDS = [f"{i:02d}-{name}-{field}" for i, (name, field, _, _) in enumerate(REFUSALS)]


@pytest.mark.parametrize("name, field, value, says", REFUSALS, ids=REFUSAL_IDS)
def test_each_refusal_names_the_file_and_the_field(tmp_path, name, field, value, says):
    folder = _copy_units(tmp_path)
    path = folder / f"{name}.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    _set(data, field, value)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(DefinitionError) as refused:
        load_definitions(folder)
    message = str(refused.value)
    assert message.startswith(f"{path}: "), message
    assert field in message and says in message, message


@pytest.mark.parametrize("name", ["reviewer", "librarian_io", "analyst"])
def test_a_team_definition_turned_to_no_execution_is_refused_even_when_its_schema_allows_it(tmp_path, name):
    """Row E1 (user ruling 2026-12-04 1): every team unit executes. A definition the schema alone accepts
    without execution (no toolkit, no environment, no store) is refused at load naming ``execution``;
    only the run's own units (``RUN_ONLY_DEFINITIONS``, the overseer) run no process."""
    folder = _copy_units(tmp_path)
    path = folder / f"{name}.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data.update(execution=False, toolkits=[])
    data["reach"].update(environments=[], stores={})
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(DefinitionError) as refused:
        load_definitions(folder)
    message = str(refused.value)
    assert message.startswith(f"{path}: ") and "execution: false, and every unit of the team executes" in message, message


def test_a_file_that_is_not_a_mapping_is_refused(tmp_path):
    folder = _copy_units(tmp_path)
    (folder / "reviewer.yaml").write_text("- reviewer\n", encoding="utf-8")
    with pytest.raises(DefinitionError, match=r"reviewer\.yaml: a definition is a mapping"):
        load_definitions(folder)


# -- today's values, read from production -------------------------------------------------------


@pytest.mark.parametrize("name", NAMES)
def test_the_model_role_and_prompt_are_the_role_classes(definitions, name):
    # A role resolves its members with `resolve(self.role)` and its prompt with `load_prompt(self.role)`.
    role = ROLE_CLASS[name].role
    assert definitions[name].model == role
    assert definitions[name].prompt == PROMPT_FILENAMES[role]
    assert UNIT_PROMPTS[definitions[name].prompt] == role


#: The report document's blocks for each report class (``agents.report_edit``).
BLOCKS = {AnalystReport: ANALYST_BLOCKS, ReviewerReport: REVIEWER_BLOCKS, LiteratureReport: LIBRARIAN_BLOCKS}

#: A block line of the report document as ``write_report``'s description lays it out.
_BLOCK_LINE = re.compile(r"^# (\w+) \u2014 (.*)$", re.M)


@pytest.mark.parametrize("name", NAMES)
def test_the_report_kind_is_the_document_each_seat_offers(definitions, offered, name):
    # The fixture's write_report description lays out the document production offers this seat.
    kind = REPORTS[definitions[name].report]
    (write,) = [d for d in offered[FIXTURE_SEAT[name]]["report_tools"] if d["name"] == "write_report"]
    lines = dict(_BLOCK_LINE.findall(write["description"]))
    by_name = {block.name: block for block in BLOCKS[kind.model]}
    fields = {by_name[block].field for block in lines}
    # An analyst report always has its figures block; blocks follow the document's order.
    assert fields == set(kind.fields) | ({"cited_figures"} if kind.model is AnalystReport else set())
    assert list(lines) == [b.name for b in BLOCKS[kind.model] if b.field in fields]
    status = lines.get("status", "")
    offered_status = tuple(status.split("one word: ", 1)[1].split(" or ")) if status else ()
    assert offered_status == kind.status_values


def _record_jobs(monkeypatch, calls: list[str]) -> None:
    """Every ``turn_end`` of a unit records the report class whose jobs judge its result report
    (``agents.report_jobs.turn_problems``, which ``Unit.validate`` calls)."""
    from auto_research.agents import report_jobs

    real = report_jobs.turn_problems

    def recording(result_class, turn):
        calls.append(result_class)
        return real(result_class, turn)

    monkeypatch.setattr(report_jobs, "turn_problems", recording)


def _spend(run, role):
    """One call that costs the seat's budget (the librarian's reads in its filing script spend it)."""
    return run.harness_call(role, "read_file").step()


_GRACE = 4  # enough for a librarian whose two reads fall inside the window


def _filing_turn(tmp_path, role: str, caps: dict):
    """One seat's turn under ``caps``: two budget calls (the librarian's reads), then a valid filing."""
    async def go():
        async with open_run(tmp_path, config={**caps, "react_loop_absolute_cap": 600,
                                              "react_grace_rounds": _GRACE}) as run:
            prelude = [] if role == "librarian" else [_spend(run, role), _spend(run, role)]
            return await run.turn(role, [*prelude, *run.file_script(role)]), run.unit(role)
    return asyncio.run(go())


@pytest.mark.parametrize("name", NAMES)
def test_turn_end_runs_its_report_class_jobs_and_the_budget_reads_the_cap_key(definitions, name, tmp_path, monkeypatch):
    from auto_research.agents.report_jobs import class_jobs

    definition, role = definitions[name], FIXTURE_SEAT[name]
    own = definition.caps.react_loop
    (other,) = set(CAP_KEYS) - {own}
    calls: list[str] = []
    _record_jobs(monkeypatch, calls)
    # The definition's key at 1: the second budget call opens the grace window; filing in it is accepted.
    result, instance = _filing_turn(tmp_path / "own", role, {own: 1, other: 100})
    assert result.error is None and result.filed, (result.error, [(r.name, r.text) for r in result.tool_results])
    assert len(result.grace_opened()) == 1
    # The result report is judged by its report kind's class jobs, as configured (row RC0).
    assert calls and set(calls) == {definition.report} and class_jobs(definition.report)
    # The receipt source: the first result naming a handle (the first budget call's; the librarian's
    # first read) names the one production minted for it, under the definition's source or, absent,
    # under the instance's name (the seat's agent_key).
    first = next(r.text for r in result.tool_results if re.search(HANDLE_PATTERN, r.text))
    minted = {h.split(":")[0] for h in re.findall(HANDLE_PATTERN, first)}
    assert minted == {definition.source or instance}, (minted, first[:300])
    # The other key at 1 bounds nothing here.
    result, _ = _filing_turn(tmp_path / "other", role, {own: 100, other: 1})
    assert result.error is None and result.filed and not result.grace_opened()


def test_the_sources_are_the_ones_production_mints_under(definitions):
    assert definitions["reviewer"].source == REVIEWER_SOURCE
    assert definitions["librarian_io"].source == LIBRARIAN_SOURCE
    assert definitions["analyst"].source is None


@pytest.mark.parametrize("name", NAMES)
def test_the_tool_sets_execution_toolkits_and_pipeline_are_what_each_seat_offers(definitions, offered, name):
    definition = definitions[name]
    seat = FIXTURE_SEAT[name]
    names = offered[seat]["names"]
    own = set(names) - REPORT_TOOLS - CHANNEL_TOOLS
    # Step 5: a grant declares the channel's spawn tool, and only a grant.
    assert ("spawn" in own) == (definition.grant is not None)
    # Row RC2: every unit of a run may ask another a job (no grant: no two roles differ).
    assert "ask" in own
    own -= {"spawn", "regrant", "rebrief", "stop", "ask"}  # regrant (row K6b), rebrief (row 6a N), stop come with spawn
    toolkit_tools = {n for n in own if any(n.startswith(f"{t.name}_") for t in toolkits())}
    assert bool(toolkit_tools) == bool(definition.toolkits)
    assert all(any(n.startswith(f"{t}_") for t in definition.toolkits) for n in toolkit_tools)
    own -= toolkit_tools
    assert (set(EXECUTION_TOOLS) <= own) == definition.execution
    own -= set(EXECUTION_TOOLS)
    declared = {tool for s in definition.tool_sets for tool in TOOL_SETS[s]}
    assert own == declared
    with_pipeline = set(offered.get(f"{seat}_pipeline", {}).get("names", ())) - set(offered[seat]["names"])
    assert (with_pipeline == set(CODING_PIPELINE_TOOLS)) == (definition.author_toolkit is not None)
    assert not set(CODING_PIPELINE_TOOLS) & set(names)


# -- the JSON Schema ---------------------------------------------------------------------------


def test_the_json_schema_round_trips(definitions):
    schema = definition_json_schema()
    assert json.loads(json.dumps(schema)) == schema
    jsonschema.Draft202012Validator.check_schema(schema)
    for name, definition in definitions.items():
        dumped = definition.model_dump(mode="json")
        jsonschema.validate(dumped, schema)
        assert UnitDefinition.model_validate(dumped) == definition
        on_disk = yaml.safe_load((units_dir() / f"{name}.yaml").read_text(encoding="utf-8"))
        assert UnitDefinition.model_validate(on_disk) == definition
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate({**dumped, "reach": {}}, schema)
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate({k: v for k, v in dumped.items() if k != "caps"}, schema)

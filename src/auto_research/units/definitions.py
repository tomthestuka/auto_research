"""Unit definitions: load ``config/units/<name>.yaml`` and resolve every name it holds.

A definition (:class:`auto_research.schemas.unit.UnitDefinition`) names its choices; the registries
below say what each name means in today's code. Each registry entry imports today's object from
where it lives, so a definition holds no copy of production logic. Nothing builds a unit from a
definition yet (Phase 3 step 1, C2 switches the roles over).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_args

import yaml
from pydantic import ValidationError

from auto_research.agents.librarian_tools import (
    SEARCH_LITERATURE_TOOL,
    TEXT_SEARCH_TOOL,
    LibrarianToolProvider,
)
from auto_research.agents.paper_tools import READ_PAPER_TOOL
from auto_research.agents.prompts import PROMPT_FILENAMES, UNIT_ROLES, prompts_dir
from auto_research.agents.react import (
    AUTHOR_CHAIN_TOOL,
    CATALOG_QUERY_TOOL,
    LEAD_REPORT_FIELDS,
    LEAD_STATUS_VALUES,
    LIST_ENV_TOOL,
    READ_FILE_TOOL,
    RESPOND_TO_REVIEW_TOOL,
    SUBMIT_TOOL,
    USE_ENV_TOOL,
    WEB_FETCH_TOOL,
    WEB_SEARCH_TOOL,
    WORKER_REPORT_FIELDS,
    WORKER_STATUS_VALUES,
    lead_turn_problems,
    turn_brief_problems,
    worker_report_problems,
)
from auto_research.agents.report_edit import LIBRARIAN_BLOCKS
from auto_research.agents.reviewer_tools import (
    REVIEWER_REPORT_FIELDS,
    REVIEWER_STATUS_VALUES,
    reviewer_scope,
    reviewer_turn_problems,
)
from auto_research.config_paths import config_dir, orchestration_yaml
from auto_research.sandbox.registry import ToolkitRegistry
from auto_research.schemas import AnalystReport, ReviewerReport
from auto_research.schemas.literature import LiteratureReport
from auto_research.schemas.unit import UnitDefinition
from auto_research.units.reach import PLACES, reach_problems

# -- registries: what each name in a definition means today -------------------------------------


@dataclass(frozen=True)
class ReportKind:
    """A report a unit files: its class, its ``prose_fields`` and its ``status`` values, as the role
    hands them to its report workspace today, and the briefs it writes beside it (``briefs``: ids of
    ``agents.react.BRIEF_TYPES``, one per kind of outgoing edge, CLAUDE.md §9.8).

    The edit tools build their blocks from these (``react.report_blocks``): an analyst report also
    gets its ``figures`` block, and blocks follow the report document's order, not this tuple's. The
    analyst worker and lead file one class, ``AnalystReport``, and these fields keep them apart
    (CLAUDE.md §7), so a report kind is the class and that surface together.
    """

    model: type
    fields: tuple[str, ...]
    status_values: tuple[str, ...]
    briefs: tuple[str, ...] = ()


REPORTS: Mapping[str, ReportKind] = {
    "reviewer_report": ReportKind(ReviewerReport, REVIEWER_REPORT_FIELDS, REVIEWER_STATUS_VALUES,
                                  ("follow_up",)),
    "literature_report": ReportKind(
        LiteratureReport,
        tuple(block.field for block in LIBRARIAN_BLOCKS),
        get_args(LiteratureReport.model_fields["status"].annotation),
    ),
    "worker_report": ReportKind(AnalystReport, WORKER_REPORT_FIELDS, WORKER_STATUS_VALUES, ("tool_request",)),
    "lead_report": ReportKind(AnalystReport, LEAD_REPORT_FIELDS, LEAD_STATUS_VALUES, ("what_to_probe",)),
}

@dataclass(frozen=True)
class Validator:
    """A validator a definition names: the function (where it lives, its own signature) and the
    call that runs it on a turn (``call(turn) -> problems``, ``turn`` a ``units.unit.UnitTurn``).

    Each call reads its function through this module's names at call time, so the function is the
    one bound here when the turn ends."""

    function: Callable[..., list[str]]
    call: Callable[[Any], list[str]]


def _reviewer_call(turn: Any) -> list[str]:
    return reviewer_turn_problems(
        turn.report.written_report, lookup=turn.lookup, scope=reviewer_scope(turn.lookup),
        budgets=dict(turn.budgets or {}), render=turn.render, briefs=turn.report.briefs,
    )


def _librarian_call(turn: Any) -> list[str]:
    return turn.report.turn_problems()  # the librarian's report is its provider's (its own editor)


def _worker_call(turn: Any) -> list[str]:
    return worker_report_problems(turn.report)


def _lead_call(turn: Any) -> list[str]:
    return lead_turn_problems(turn.cycle, turn.report)


def _briefs_call(turn: Any) -> list[str]:
    return turn_brief_problems(turn.report)


#: The validators ``turn_end`` runs, by name, each with the one call shape a unit uses
#: (``units.unit.Unit.validate``); the librarian's is a method of its tool provider.
VALIDATORS: Mapping[str, Validator] = {
    "reviewer_turn_problems": Validator(reviewer_turn_problems, _reviewer_call),
    "librarian_turn_problems": Validator(LibrarianToolProvider.turn_problems, _librarian_call),
    "worker_report_problems": Validator(worker_report_problems, _worker_call),
    "lead_turn_problems": Validator(lead_turn_problems, _lead_call),
    "turn_brief_problems": Validator(turn_brief_problems, _briefs_call),
}

#: The harness tool sets, by name, each the tool names it declares. A set holds tools of one
#: implementation, run in-process: the librarian's ``read_paper``, ``web_fetch`` and ``text_search``
#: are its own provider's, so they form ``literature``, apart from ``papers`` and ``web``; a unit
#: with an execution backend lists its folders through the backend's ``list_dir`` (below), so
#: ``read_file`` and ``list_dir`` are separate sets.
TOOL_SETS: Mapping[str, tuple[str, ...]] = {
    "read_file": (READ_FILE_TOOL,),
    "list_dir": ("list_dir",),
    "web": (WEB_SEARCH_TOOL, WEB_FETCH_TOOL),
    "papers": (TEXT_SEARCH_TOOL, READ_PAPER_TOOL),
    "literature": (SEARCH_LITERATURE_TOOL, READ_PAPER_TOOL, WEB_FETCH_TOOL, TEXT_SEARCH_TOOL),
    "catalog": (CATALOG_QUERY_TOOL,),
}

#: The tool sets whose tools reach the network from the orchestrator's process, which no jail holds:
#: a definition whose reach has no network names none of them.
NETWORK_TOOL_SETS: frozenset[str] = frozenset({"web", "literature"})

#: The tools ``execution: true`` brings, by the names the model is offered: the builtin shell
#: server's ``bash_exec`` and ``list_dir`` (served jailed, as ``mcp.builtin.<tool>``), and the
#: environment tools of the unit's REPL.
EXECUTION_TOOLS: tuple[str, ...] = (
    ToolkitRegistry._function_name("mcp.builtin.bash_exec"),
    ToolkitRegistry._function_name("mcp.builtin.list_dir"),
    LIST_ENV_TOOL,
    USE_ENV_TOOL,
)

#: The tools a ``coding_pipeline: <toolkit>`` grant brings (``wait_for_reply`` is the channel's).
CODING_PIPELINE_TOOLS: tuple[str, ...] = (AUTHOR_CHAIN_TOOL, SUBMIT_TOOL, RESPOND_TO_REVIEW_TOOL)

def _cap_reader(name: str) -> Callable[[], int]:
    """The cap reader ``agents.roles.<name>``, looked up at each call (a test that replaces it is
    read; ``agents.roles`` imports the unit, so it is not imported here at load)."""

    def read() -> int:
        from auto_research.agents import roles

        return getattr(roles, name)()

    read.__name__ = read.__qualname__ = name
    return read


#: The cap keys a definition may name, each with the reader production calls for it. The value stays
#: in ``orchestration.yaml`` (one source); the definition names its key (the reference is the
#: definition's form, C2).
CAP_KEYS: Mapping[str, Callable[[], int]] = {
    "react_loop_cap": _cap_reader("_react_loop_cap"),
    "librarian_react_loop_cap": _cap_reader("_librarian_react_loop_cap"),
}

#: A unit prompt file, by name, to its prompt role (``agents.prompts``).
UNIT_PROMPTS: Mapping[str, str] = {PROMPT_FILENAMES[role]: role for role in sorted(UNIT_ROLES)}


# -- loading ----------------------------------------------------------------------------------


class DefinitionError(ValueError):
    """A definition file that does not load; the message names the file and each failing field."""


def units_dir() -> Path:
    """The folder of unit definitions this process reads: ``units/`` in the configuration directory
    (``config_paths``, ``AUTO_RESEARCH_CONFIG_DIR``)."""
    return config_dir() / "units"


def _model_roles() -> frozenset[str]:
    from auto_research.models.registry import load_registry

    return frozenset(load_registry().config.roles)


def _toolkit_names() -> frozenset[str]:
    """The declared toolkits' names, from the process's bound toolkit contract
    (``toolkit_contract.toolkits()``: the run's, bound at its launch; outside a run, bound from the
    configured ``orchestration.yaml`` on first use), the one source every other reader takes."""
    from auto_research.toolkit_contract import toolkits

    try:
        return frozenset(contract.name for contract in toolkits())
    except ValueError as exc:
        raise DefinitionError(f"{orchestration_yaml()}: cannot read the declared toolkits ({exc})") from exc


def _store_names() -> frozenset[str] | None:
    """The declared stores' names (``store.config.stores()``, the process's bound block), or ``None``
    when the configuration declares none: a run without stores issues no keys, so a definition's
    store is then checked by nothing (``units.wiring.issue_unit_keys``)."""
    from auto_research.store.config import stores

    try:
        return frozenset(declared.name for declared in stores())
    except ValueError:
        return None


def _name_problems(definition: UnitDefinition, path: Path, toolkit_names: Callable[[], frozenset[str]]) -> list[str]:
    """Every name in a definition file that does not resolve, each as ``field: why``: its ``name``
    is the file's stem, then :func:`resolve_problems`."""
    problems: list[str] = []
    if definition.name != path.stem:
        problems.append(f"name: {definition.name!r} differs from the file's stem {path.stem!r}")
    return problems + resolve_problems(definition, toolkit_names)


def resolve_problems(definition: UnitDefinition, toolkit_names: Callable[[], frozenset[str]] | None = None) -> list[str]:
    """Every name in ``definition`` that does not resolve, each as ``field: why`` (a seat's file,
    ``units.seats``, is checked by this alone: its stem is the instance's name). ``toolkit_names``
    defaults to the bound contract's (:func:`_toolkit_names`)."""
    toolkit_names = toolkit_names or _toolkit_names
    problems: list[str] = []

    def unknown(field: str, name: str, known: Any) -> None:
        problems.append(f"{field}: unknown name {name!r} (known: {', '.join(sorted(known))})")

    roles = _model_roles()
    if definition.model not in roles:
        unknown("model", definition.model, roles)
    if definition.prompt not in UNIT_PROMPTS:
        unknown("prompt", definition.prompt, UNIT_PROMPTS)
    elif not (prompts_dir() / definition.prompt).is_file():
        problems.append(f"prompt: {prompts_dir() / definition.prompt} is not a file")
    if definition.report not in REPORTS:
        unknown("report", definition.report, REPORTS)
    for name in definition.validators:
        if name not in VALIDATORS:
            unknown("validators", name, VALIDATORS)
    for name in definition.tool_sets:
        if name not in TOOL_SETS:
            unknown("tool_sets", name, TOOL_SETS)
    if definition.caps.react_loop not in CAP_KEYS:
        unknown("caps.react_loop", definition.caps.react_loop, CAP_KEYS)
    if definition.toolkits:
        declared = toolkit_names()
        for name in definition.toolkits:
            if name not in declared:
                unknown("toolkits", name, declared)
    if definition.coding_pipeline is not None and definition.coding_pipeline not in toolkit_names():
        # Kind B's target (ruling 2026-11-22): the toolkit its pipeline authors into, a declared one.
        unknown("coding_pipeline", definition.coding_pipeline, toolkit_names())
    problems += reach_problems(definition.reach)
    if definition.reach.stores:
        declared_stores = _store_names()
        for name, _role in definition.reach.stores:
            if declared_stores is not None and name not in declared_stores:
                unknown("reach.stores", name, declared_stores)
        # A store's keys reach only what uses them: the unit's REPLs (execution) and the lead's catalog
        # query (units.wiring.issue_unit_keys feeds those two); a store named for anything else would
        # be issued to nothing, so it is refused rather than ignored.
        if not definition.execution and "catalog" not in definition.tool_sets:
            problems.append("reach.stores: a store's keys are used only by an execution backend "
                            "(execution: true) or the catalog tool set; this definition has neither")
    if not definition.reach.network:
        # The jail holds the REPL and shell; the network a tool set or a store reaches stays outside it.
        fetching = sorted(set(definition.tool_sets) & NETWORK_TOOL_SETS)
        if fetching:
            problems.append(f"reach.network: false, so name no tool set that reaches the network "
                            f"({', '.join(fetching)}), or set network: true")
        if definition.execution and definition.reach.stores:
            problems.append("reach.network: false, so name no store (the REPL reaches its store over the "
                            "network), or set network: true")
    tools = [tool for name in definition.tool_sets for tool in TOOL_SETS.get(name, ())]
    tools += list(EXECUTION_TOOLS) if definition.execution else []
    tools += list(CODING_PIPELINE_TOOLS) if definition.coding_pipeline else []
    twice = sorted({tool for tool in tools if tools.count(tool) > 1})
    if twice:
        problems.append(f"tool_sets: the sets declare {', '.join(twice)} more than once")
    return problems


def _load(path: Path, toolkit_names: Callable[[], frozenset[str]]) -> UnitDefinition:
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise DefinitionError(f"{path}: cannot read the definition ({exc})") from exc
    if not isinstance(data, dict):
        raise DefinitionError(f"{path}: a definition is a mapping of fields, found {type(data).__name__}")
    try:
        definition = UnitDefinition.model_validate(data)
    except ValidationError as exc:
        lines = [f"{'.'.join(str(p) for p in e['loc']) or '(definition)'}: {e['msg']}" for e in exc.errors()]
        raise DefinitionError(f"{path}: " + "; ".join(lines)) from exc
    problems = _name_problems(definition, path, toolkit_names)
    if problems:
        raise DefinitionError(f"{path}: " + "; ".join(problems))
    return definition


def load_definition(path: Path) -> UnitDefinition:
    """Load and resolve one definition file; raise :class:`DefinitionError` naming the file and fields."""
    return _load(path, _toolkit_names)


def definition_of(name: str) -> UnitDefinition:
    """The definition ``name`` this process reads (``units_dir()/<name>.yaml``), loaded and resolved."""
    return load_definition(units_dir() / f"{name}.yaml")


def load_definitions(directory: Path | None = None) -> dict[str, UnitDefinition]:
    """Every definition in ``directory`` (default :func:`units_dir`), by name, each loaded and resolved."""
    directory = Path(directory) if directory is not None else units_dir()
    paths = sorted(directory.glob("*.yaml"))
    if not paths:
        raise DefinitionError(f"{directory}: no unit definition (*.yaml) found")
    names: list[frozenset[str]] = []

    def toolkit_names() -> frozenset[str]:  # the configuration is read once, when a definition names a toolkit
        if not names:
            names.append(_toolkit_names())
        return names[0]

    definitions = [_load(path, toolkit_names) for path in paths]
    return {definition.name: definition for definition in definitions}


def check_unit_definitions() -> None:
    """Launch preflight ``unit_definitions``: every definition in the configuration's ``units/`` loads
    and resolves (:func:`load_definitions`), and each graph role the run builds has one, so a missing
    folder, a misnamed toolkit or a role without a definition fails at launch, before any seat spends;
    likewise a grant naming a definition the folder lacks and an environment the run does not define."""
    from auto_research.agents.roles import (
        AnalystLeadAgent,
        AnalystWorkerAgent,
        LibrarianIOAgent,
        ReviewerAgent,
    )

    definitions = load_definitions()
    roles = (ReviewerAgent, LibrarianIOAgent, AnalystWorkerAgent, AnalystLeadAgent)
    missing = sorted(role.definition_name for role in roles if role.definition_name not in definitions)
    if missing:
        raise DefinitionError(
            f"{units_dir()}: no definition for {', '.join(missing)}; write units/<name>.yaml for each"
        )
    # Each role files its report through its own workspace or editor: a definition naming a report
    # of another class would fail at the role's first turn, so it fails here.
    problems = [problem for role in roles if (problem := role.report_problem(definitions[role.definition_name]))]
    # Step 5: a grant names definitions of this folder, and a named environment is one of the run's
    # (``units.reach.run_scope``), so a misspelt name fails here instead of narrowing the unit silently.
    from auto_research.units.reach import run_scope

    scope = run_scope().environments
    for name, definition in sorted(definitions.items()):
        if definition.grant is not None:
            problems += [f"{name}: grant.children: no definition {child!r} in this folder"
                         for child in definition.grant.children if child not in definitions]
        if definition.reach.environments != "all":
            problems += [f"{name}: reach.environments: {env!r} is not an environment of the run "
                         f"({', '.join(sorted(scope)) or 'none'})"
                         for env in definition.reach.environments if env not in scope]
    if problems:
        raise DefinitionError(f"{units_dir()}: " + "; ".join(problems))


def definition_json_schema() -> dict[str, Any]:
    """The definition model's JSON Schema (the agent map's forms, step 6b)."""
    return UnitDefinition.model_json_schema()


__all__ = [
    "CAP_KEYS",
    "CODING_PIPELINE_TOOLS",
    "DefinitionError",
    "EXECUTION_TOOLS",
    "NETWORK_TOOL_SETS",
    "PLACES",
    "REPORTS",
    "ReportKind",
    "TOOL_SETS",
    "UNIT_PROMPTS",
    "VALIDATORS",
    "Validator",
    "check_unit_definitions",
    "definition_json_schema",
    "definition_of",
    "load_definition",
    "load_definitions",
    "resolve_problems",
    "units_dir",
]

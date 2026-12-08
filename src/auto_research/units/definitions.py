"""Unit definitions: load ``config/units/<name>.yaml`` and resolve every name it holds.

A definition (:class:`auto_research.schemas.unit.UnitDefinition`) names its choices; the registries
below say what each name means in today's code. Each registry entry imports today's object from
where it lives, so a definition holds no copy of production logic. Nothing builds a unit from a
definition yet (Phase 3 step 1, C2 switches the roles over).
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_args

import yaml
from pydantic import ValidationError

from auto_research.agents.librarian_tools import (
    SEARCH_LITERATURE_TOOL,
    TEXT_SEARCH_TOOL,
)
from auto_research.agents.paper_tools import READ_PAPER_TOOL
from auto_research.agents.prompts import PROMPT_FILENAMES, UNIT_PROMPT_ROLES, prompts_dir
from auto_research.agents.react import (
    ANALYST_REPORT_FIELDS,
    ANALYST_STATUS_VALUES,
    AUTHOR_CHAIN_TOOL,
    LIST_ENV_TOOL,
    OVERSEER_FIELDS,
    READ_FILE_TOOL,
    RESPOND_TO_REVIEW_TOOL,
    SUBMIT_TOOL,
    USE_ENV_TOOL,
    VERDICT_FIELDS,
    WEB_FETCH_TOOL,
    WEB_SEARCH_TOOL,
)
from auto_research.agents.report_edit import LIBRARIAN_BLOCKS
from auto_research.agents.retire_tools import RETIRE_PRODUCT_TOOL, STORE_SPACE_TOOL
from auto_research.agents.reviewer_tools import (
    REVIEWER_REPORT_FIELDS,
    REVIEWER_STATUS_VALUES,
)
from auto_research.config_paths import config_dir, load_yaml, orchestration_yaml
from auto_research.sandbox.registry import ToolkitRegistry
from auto_research.schemas import AnalystReport, OverseerVerdict, ReviewerReport, ToolReviewVerdict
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
    gets its ``figures`` block, and blocks follow the report document's order, not this tuple's. A
    report kind is the class and that surface together (one ``analyst_report`` since step 6a row S).
    """

    model: type
    fields: tuple[str, ...]
    status_values: tuple[str, ...]
    briefs: tuple[str, ...] = ()
    #: Whether the report is written on a report workspace that holds the turn's briefs (judged at
    #: ``turn_end``, locked and minted with the report): what a coding pipeline grant needs, since its
    #: tool briefs ``spec<n>`` are briefs of the holder's turn (row K6). The librarian's report is its
    #: provider's own editor, which holds none.
    brief_workspace: bool = True


REPORTS: Mapping[str, ReportKind] = {
    "reviewer_report": ReportKind(ReviewerReport, REVIEWER_REPORT_FIELDS, REVIEWER_STATUS_VALUES),
    "literature_report": ReportKind(
        LiteratureReport,
        tuple(block.field for block in LIBRARIAN_BLOCKS),
        get_args(LiteratureReport.model_fields["status"].annotation),
        brief_workspace=False,
    ),
    # An analyst's tool_request is offered only to a unit holding no coding pipeline (``Unit.report_briefs``).
    "analyst_report": ReportKind(AnalystReport, ANALYST_REPORT_FIELDS, ANALYST_STATUS_VALUES, ("tool_request",)),
    # The overseer's verdict on a hand-out (``units.overseer``): no status, no brief.
    "overseer_verdict": ReportKind(OverseerVerdict, OVERSEER_FIELDS, (), brief_workspace=False),
    # The co-lead's verdict on a coding link's submission (``units.colead``): no status, no brief.
    "verdict": ReportKind(ToolReviewVerdict, VERDICT_FIELDS, (), brief_workspace=False),
}

#: The harness tool sets, by name, each the tool names it declares. A set holds tools of one
#: implementation, run in-process: the librarian's ``read_paper``, ``web_fetch`` and ``text_search``
#: are its own provider's, so they form ``literature``, apart from ``papers`` and ``web``. A unit lists
#: folders in its shell (``ls``) and finds stored data through its toolkit's ``data_catalog`` tool, so
#: no set lists folders or queries a store's catalog (row D1, user ruling 2026-12-04). ``retire``
#: (``agents.retire_tools``, module retire) shows a store's space and retires a product no unfinished
#: run needs; it needs a store in the definition's ``reach.stores``.
TOOL_SETS: Mapping[str, tuple[str, ...]] = {
    "read_file": (READ_FILE_TOOL,),
    "web": (WEB_SEARCH_TOOL, WEB_FETCH_TOOL),
    "papers": (TEXT_SEARCH_TOOL, READ_PAPER_TOOL),
    "literature": (SEARCH_LITERATURE_TOOL, READ_PAPER_TOOL, WEB_FETCH_TOOL, TEXT_SEARCH_TOOL),
    "retire": (STORE_SPACE_TOOL, RETIRE_PRODUCT_TOOL),
}

#: The tool sets whose tools reach the network from the orchestrator's process, which no jail holds:
#: a definition whose reach has no network names none of them.
NETWORK_TOOL_SETS: frozenset[str] = frozenset({"web", "literature"})

#: The tools ``execution: true`` brings, by the names the model is offered: the builtin shell
#: server's ``bash_exec`` (served jailed, as ``mcp.builtin.bash_exec``), and the environment tools of
#: the unit's REPL.
EXECUTION_TOOLS: tuple[str, ...] = (
    ToolkitRegistry._function_name("mcp.builtin.bash_exec"),
    LIST_ENV_TOOL,
    USE_ENV_TOOL,
)

#: The tools a ``grant.author_tools: [<toolkit>]`` grant brings (``wait_for_reply`` is the channel's).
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

#: The definitions the runtime alone starts, never a child: the overseer (one seat per run,
#: ``units.overseer``) and the co-lead (one per coding link, ``units.colead``); no grant may name one.
RUN_ONLY_DEFINITIONS: frozenset[str] = frozenset({"overseer", "colead"})

#: A unit prompt file, by name, to its prompt role (``agents.prompts``).
UNIT_PROMPTS: Mapping[str, str] = {PROMPT_FILENAMES[role]: role for role in sorted(UNIT_PROMPT_ROLES)}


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

    from auto_research.models.registry import load_registry, model_role

    roles = _model_roles()
    if model_role(definition.model) not in roles:
        unknown("model", definition.model, roles)
    elif (model_problem := load_registry().problem(definition.model)) is not None:
        problems.append(f"model: {model_problem}")  # a role's member it does not hold (row 6a M)
    if definition.prompt not in UNIT_PROMPTS:
        unknown("prompt", definition.prompt, UNIT_PROMPTS)
    elif not (prompts_dir() / definition.prompt).is_file():
        problems.append(f"prompt: {prompts_dir() / definition.prompt} is not a file")
    if definition.report not in REPORTS:
        unknown("report", definition.report, REPORTS)
    for name in definition.tool_sets:
        if name not in TOOL_SETS:
            unknown("tool_sets", name, TOOL_SETS)
    if not definition.execution and definition.name not in RUN_ONLY_DEFINITIONS:
        # Every team unit runs its toolkit's tools in its own REPL and shell (user ruling 2026-12-04 1).
        problems.append("execution: false, and every unit of the team executes; set execution: true and "
                        "name its toolkit in toolkits (only the run's own units, "
                        f"{', '.join(sorted(RUN_ONLY_DEFINITIONS))}, run no process)")
    if definition.caps.react_loop not in CAP_KEYS:
        unknown("caps.react_loop", definition.caps.react_loop, CAP_KEYS)
    if definition.toolkits:
        declared = toolkit_names()
        for name in definition.toolkits:
            if name not in declared:
                unknown("toolkits", name, declared)
    spawned = definition.grant.spawn if definition.grant is not None else ()
    for name in sorted(set(spawned) & RUN_ONLY_DEFINITIONS):
        problems.append(f"grant.spawn: {name} is the run's own unit, started by the launch; a unit spawns "
                        "the team's definitions only")
    authored = definition.grant.author_tools if definition.grant is not None else ()
    for name in authored:
        # Kind B's target (ruling 2026-11-22): the toolkit its pipeline authors into, a declared one.
        if name not in toolkit_names():
            unknown("grant.author_tools", name, toolkit_names())
    if (problem := pipeline_grant_problem(definition)) is not None:
        problems.append(problem)
    problems += reach_problems(definition.reach)
    if "retire" in definition.tool_sets and not definition.reach.stores:
        problems.append("tool_sets: retire needs a store in reach.stores (the store whose products it retires)")
    if definition.reach.stores:
        declared_stores = _store_names()
        for name, _role in definition.reach.stores:
            if declared_stores is not None and name not in declared_stores:
                unknown("reach.stores", name, declared_stores)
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
    tools += list(CODING_PIPELINE_TOOLS) if definition.author_toolkit else []
    twice = sorted({tool for tool in tools if tools.count(tool) > 1})
    if twice:
        problems.append(f"tool_sets: the sets declare {', '.join(twice)} more than once")
    return problems


def pipeline_grant_problem(definition: UnitDefinition) -> str | None:
    """Why ``definition`` cannot hold its ``grant.author_tools``, or ``None`` (row K6, CLAUDE.md §9.7 Grants): at
    most one toolkit (one holder drives one target today), and a report kind written on a brief
    workspace (:attr:`ReportKind.brief_workspace`), where the tool briefs ``author_chain`` files are
    judged at ``turn_end``, locked and minted."""
    authored = definition.grant.author_tools if definition.grant is not None else ()
    if len(authored) > 1:
        return (f"grant.author_tools: {', '.join(authored)} name {len(authored)} toolkits, and a unit's coding "
                "pipeline authors into one; name the one it authors into")
    kind = REPORTS.get(definition.report)
    if not authored or kind is None or kind.brief_workspace:
        return None
    return (f"grant.author_tools: the report {definition.report!r} holds no briefs, and a coding pipeline's "
            "tool briefs are briefs of its holder's turn; grant it to a unit whose report files briefs")


def toolkits_reached(definition: UnitDefinition, *, children: Any = (),
                     templates: Mapping[str, UnitDefinition] | None = None) -> dict[str, tuple[str, ...]]:
    """The toolkits a unit of ``definition`` reaches, each valued by who runs it (main's ruling on row E1's
    F4, 2026-12-04): first those the unit runs itself (``toolkits``, in order, valued ``()``), then those
    a child of it runs (``children``: its children's definitions as their seats hold them, edits
    included, each named by its ``name``; or a mapping of instance name to definition, each named by
    its instance) and those a definition its grant may spawn runs (that definition's template,
    ``templates``, default :func:`load_definitions`: a spawn instantiates the template, changing only its
    grant and model, so a child's toolkits are its template's), each valued by the names of the
    children and definitions that run it, in that order. A declared toolkit no reachable unit runs is
    left out: no unit the holder reaches could call its tools. What :func:`pipeline_target_problem`
    reads, and the toolkits whose tools an analyst's turn lists (``AnalystAgent._catalogue``)."""
    reached: dict[str, list[str]] = {name: [] for name in definition.toolkits}
    own = set(reached)
    pairs = (list(children.items()) if isinstance(children, Mapping)
             else [(child.name, child) for child in children])
    spawnable = list(definition.grant.spawn) if definition.grant is not None else []
    if spawnable:
        if templates is None:
            templates = load_definitions()
        pairs += [(name, templates[name]) for name in spawnable if name in templates]
    for runner, held in pairs:
        for toolkit in held.toolkits:
            if toolkit not in own and runner not in reached.setdefault(toolkit, []):
                reached[toolkit].append(runner)
    return {toolkit: tuple(runners) for toolkit, runners in reached.items()}


def pipeline_target_problem(definition: UnitDefinition, *, children: Any = (),
                            templates: Mapping[str, UnitDefinition] | None = None) -> str | None:
    """Why ``definition``'s coding pipeline target serves no unit, or ``None`` (CLAUDE.md §9.5, restored at
    step 6a row D2): a tool it commits is called only by units running its toolkit, so the target is a
    toolkit the holder reaches (:func:`toolkits_reached`: one it runs itself, one a child of it runs, or
    one a definition its grant may spawn runs; ``children`` and ``templates`` as there). The refusal says
    what the holder, the definitions its grant may spawn and its children run, and which definitions run
    the target, so the unit setting the grant can choose."""
    target = definition.author_toolkit
    if target is None:
        return None
    children = list(children.values()) if isinstance(children, Mapping) else list(children)
    # The holder and its children first, so the templates are read only when they leave the target out.
    if target in toolkits_reached(definition, children=children, templates=templates or {}):
        return None
    if templates is None:
        templates = load_definitions()
    if target in toolkits_reached(definition, children=children, templates=templates):
        return None

    def runs(toolkits: Any) -> str:
        return ", ".join(sorted(set(toolkits))) or "no toolkit"

    spawned = [name for name in (definition.grant.spawn if definition.grant is not None else ()) if name in templates]
    seen = [f"the unit holding the grant runs {runs(definition.toolkits)}",
            f"the definitions its grant may spawn ({', '.join(spawned) or 'none'}) run "
            f"{runs(t for name in spawned for t in templates[name].toolkits)}"]
    if children:
        seen.append(f"its children run {runs(t for child in children for t in child.toolkits)}")
    runners = sorted(name for name, d in templates.items() if target in d.toolkits and name not in RUN_ONLY_DEFINITIONS)
    instead = (f"add to its grant.spawn a definition that runs {target} ({', '.join(runners)})" if runners else
               f"no definition of this run runs {target}, so name a toolkit one of them runs")
    return (f"grant.author_tools: no unit could call a tool committed to {target}: {'; '.join(seen)}; "
            f"{instead}")


def _load(path: Path, toolkit_names: Callable[[], frozenset[str]]) -> UnitDefinition:
    path = Path(path)
    try:
        data = load_yaml(path.read_text(encoding="utf-8"))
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


#: The starting seats of the launch whose preflight runs (instance -> definition, its edits applied):
#: set by :func:`launch_seats` around the run's preflight, read by :func:`launch_definitions`.
_LAUNCH_SEATS: ContextVar[Mapping[str, UnitDefinition] | None] = ContextVar("launch_seats", default=None)


@contextlib.contextmanager
def launch_seats(seats: Mapping[str, UnitDefinition] | None) -> Iterator[None]:
    """Hold ``seats`` (a launch's starting seats, instance -> definition as its seat file holds it) for
    the launch checks run inside (``graph.runtime.run_research``, around its preflight)."""
    token = _LAUNCH_SEATS.set(dict(seats) if seats else None)
    try:
        yield
    finally:
        _LAUNCH_SEATS.reset(token)


def launch_definitions() -> dict[str, UnitDefinition]:
    """The definitions a launch check reading grants, toolkits or stores runs over (main's ruling, step
    6a row S): every definition of the configuration (each a template a spawn instantiates) by name,
    and, inside :func:`launch_seats`, each starting seat of the launch with its edits applied, labelled
    ``seat <instance>`` (a coordinating seat's grant is a seat edit, so a check over the templates alone
    would never see it)."""
    definitions = dict(load_definitions())
    seats = _LAUNCH_SEATS.get()
    definitions.update({f"seat {instance}": definition for instance, definition in (seats or {}).items()})
    return definitions


def check_unit_definitions() -> None:
    """Launch preflight ``unit_definitions``: every report class's jobs resolve
    (``agents.report_jobs.check_report_jobs``); every definition in the configuration's ``units/`` loads
    and resolves (:func:`load_definitions`), and each graph role the run builds has one, so a missing
    folder, a misnamed toolkit or a role without a definition fails at launch, before any seat spends;
    likewise a grant naming a definition the folder lacks and an environment the run does not define, in
    every template and every starting seat of the launch (:func:`launch_definitions`)."""
    from auto_research.agents.roles import AnalystAgent, LibrarianIOAgent, ReviewerAgent

    from auto_research.agents.report_jobs import check_report_jobs

    # Every report class's jobs (orchestration.yaml ``report_jobs``, row RC0) resolve, so a report a
    # definition files is judged by the jobs its class is configured with from the first turn.
    check_report_jobs()
    definitions = load_definitions()
    roles = (ReviewerAgent, LibrarianIOAgent, AnalystAgent)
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
    for name, definition in sorted(launch_definitions().items()):
        if definition.grant is not None:
            problems += [f"{name}: grant.spawn: no definition {child!r} in this folder"
                         for child in definition.grant.spawn if child not in definitions]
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
    "RUN_ONLY_DEFINITIONS",
    "TOOL_SETS",
    "UNIT_PROMPTS",
    "check_unit_definitions",
    "definition_json_schema",
    "definition_of",
    "launch_definitions",
    "launch_seats",
    "load_definition",
    "load_definitions",
    "pipeline_grant_problem",
    "pipeline_target_problem",
    "resolve_problems",
    "units_dir",
]

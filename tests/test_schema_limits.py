"""Every structured output the code sends stays inside each provider's documented schema limits
(``models.schema_limits``; user rulings 2026-11-30: this quick-tier test alone, no launch check).

Two halves:

- **BUILD**: what production sends, built through production. Each seat of a run wired as production
  wires it (``tests.invariants.drivers``), its coding pipeline grant given to each seat that can hold
  it in turn and its template's spawn grant kept (``author_chain``, ``spawn``, ``regrant``), files a
  turn; its requests, and the compaction fork's (``agents.compaction.fork_call``: the record, and a
  holder's link record), are taken as the provider adapter received them (whole tool definitions and
  the output schema class) and counted as each adapter sends them. Then the worst case of any
  topology a launch or a spawn could give: every strict tool any seat declared, together in one
  request, beside the largest output schema. A Claude session's fork (``claude_agent_sdk``) and a
  Codex one send the same fork schemas, counted as the Claude one sends them.
- **GUARD**: an AST scan of ``src/auto_research`` for every site that marks a tool strict or hands a
  provider an output schema. Each site found is listed in :data:`SITES` with what covers it, so a new
  one (a new strict tool, a new structured output) fails here, naming its file and line, until BUILD
  covers it; a listed site that is gone fails too.

BUILD starts each run's jailed processes (about 20 s), and sits in the quick tier by the user's
ruling (2026-11-30): this test is the only check of the limits, so it runs on every change. The
live probe (``test_live_schema_limits.py``) sends a granted worker's tools to Anthropic once.
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from auto_research.models.schema_limits import (
    SCHEMA_LIMITS,
    counts,
    request_problems,
    wire_problems,
)

SRC = Path(__file__).resolve().parents[1] / "src" / "auto_research"

# ── BUILD ──────────────────────────────────────────────────────────────────────────────────


def _parsed(schema: Any) -> Any:
    from auto_research.models.types import ModelResponse

    return ModelResponse(stop="end_turn", parsed={name: ([] if "list" in str(field.annotation) else "None")
                                                  for name, field in schema.model_fields.items()})


async def _forks(run: Any, role: str, sent: Any, holder: bool) -> None:
    """The compaction fork's requests of ``role``'s seat over its sent conversation, through production
    (``fork_call``): the record and, for a holder, a link's record."""
    from auto_research.agents.compaction import CompactionSections, LinkSummary, fork_call

    seat, model = run.seats[role], run.models[role]
    model.load([_parsed(CompactionSections)])
    await fork_call(seat, sent.messages, sent.definitions, None)
    if holder:
        run.aux["compactor"].load(["the link's record"])
        await fork_call(seat, sent.messages, sent.definitions, None, schema=LinkSummary)


async def _run_requests(tmp_path: Path, holder: str | None) -> list[Any]:
    """Every request a run sends from its seats' first turns and their forks: with no ``holder``,
    every seat's (the templates' grants); else the seat of role ``holder``, holding the coding
    pipeline grant (the lead's run also turns the worker that asks it for a tool, as production does)."""
    from tests.invariants.drivers import NEW_TOOL, ROLES, open_run

    opts = {"pipeline": True, "holder": holder} if holder else {}
    async with open_run(tmp_path, **opts) as run:
        roles = ROLES if holder is None else ("worker", "lead") if holder == "lead" else (holder,)
        turns: dict[str, Any] = {}
        for role in roles:
            if role == "lead":
                turns[role] = await run.turn(role, run.file_script(role), handed=[turns["worker"]])
            elif role == "worker" and holder == "lead":
                turns[role] = await run.turn(role, run.file_script(role, tool_request=NEW_TOOL))
            else:
                turns[role] = await run.turn(role, run.file_script(role))
            assert turns[role].filed, (role, turns[role].error)
        sent: list[Any] = []
        for role in roles:
            await _forks(run, role, run.models[role].sent[0], holder=role == holder)
            sent += run.models[role].sent
        sent += run.aux["compactor"].sent if holder else []
        return sent


_REQUESTS: list[Any] = []


@pytest.fixture
def requests(tmp_path_factory) -> list[Any]:
    """The requests of three runs: every seat on its template, then the lead and the worker each holding
    the coding pipeline grant. ``author_chain_tool_def`` takes no argument, so every holder declares the
    one definition these two send (the reviewer holding it runs through ``run_research`` in
    ``test_pipeline_holder.py``; the librarian's report files no briefs, so it holds none)."""
    # Built once per session, inside the first test that asks (function scope, so the suite's autouse
    # fixtures, the runtime dir among them, hold while the runs build).
    if not _REQUESTS:
        built: list[Any] = []
        for holder in (None, "lead", "worker"):
            built += asyncio.run(_run_requests(tmp_path_factory.mktemp(holder or "templates"), holder))
        _REQUESTS[:] = built  # all three runs or none: a failed build leaves nothing half-filled
    return _REQUESTS


def _strict(definitions: list[dict]) -> list[dict]:
    return [d for d in definitions if d.get("strict")]


def test_every_request_a_seat_sends_is_within_each_providers_limits(requests):
    assert requests
    for sent in requests:
        for provider in SCHEMA_LIMITS:
            assert request_problems(provider, sent.definitions, sent.schema) == [], (
                provider, sent.tools, getattr(sent.schema, "__name__", None))


def _output_schemas(requests: list[Any]) -> list[Any]:
    schemas = {s.schema for s in requests if s.schema is not None}
    return sorted(schemas, key=lambda s: s.__name__)


def test_the_worst_case_of_any_topology_is_within_each_providers_limits(requests):
    """Every strict tool any seat declared, all in one request, beside each output schema sent."""
    seen: dict[str, dict] = {}
    for sent in requests:
        for definition in _strict(sent.definitions):
            seen.setdefault(json.dumps(definition, sort_keys=True), definition)
    worst = list(seen.values())
    assert {d["name"] for d in worst} >= {"turn_end", "author_chain"}
    schemas = _output_schemas(requests)
    assert {s.__name__ for s in schemas} == {"CompactionSections", "LinkSummary"}
    for provider in SCHEMA_LIMITS:
        for schema in (None, *schemas):
            assert request_problems(provider, worst, schema) == [], (provider, getattr(schema, "__name__", None))


def test_a_claude_session_fork_sends_its_schema_within_anthropics_limits(requests):
    from auto_research.units.runtimes.claude_agent_sdk import fork_output_format

    for schema in _output_schemas(requests):
        assert wire_problems("anthropic", [], [fork_output_format(schema)["schema"]]) == [], schema.__name__


def test_each_seat_declares_the_grant_dependent_tools(requests):
    """The holders' requests carry ``author_chain`` (strict) and the templates' ``spawn`` and ``regrant``."""
    names = {name for sent in requests for name in sent.tools}
    assert {"author_chain", "spawn", "regrant", "turn_end"} <= names, sorted(names)


def test_the_count_reproduces_anthropics_own_refusal_of_the_two_field_chain():
    """LV6 (2026-11-30): Anthropic refused the chain filed as ``first_link`` + ``additional_links[]``,
    counting "26 parameters with type arrays or anyOf" against 16; the same link object built by
    production, laid out that way, counts 26 here and is refused."""
    from auto_research.agents.react import _strictify, _tool_spec_schema, author_chain_tool_def, turn_end_tool_def

    current = author_chain_tool_def()
    old = {**current, "input_schema": _strictify({"type": "object", "properties": {
        "first_link": _tool_spec_schema(),
        "additional_links": {"type": "array", "items": _tool_spec_schema()},
        **{k: v for k, v in current["input_schema"]["properties"].items() if k != "links"},
    }})}
    assert counts("anthropic", [old, turn_end_tool_def()])["parameters with union types"] == 26
    assert "26 parameters with union types (anthropic accepts at most 16 per request" in \
        " ".join(request_problems("anthropic", [old]))
    assert counts("anthropic", [current, turn_end_tool_def()])["parameters with union types"] == 14


def test_a_union_behind_a_ref_counts_where_it_is_used():
    """A property that is a ``$ref`` counts as its target: a nullable definition used twice is two
    union-typed parameters, and its own properties count at each use."""
    nullable = {"anyOf": [{"type": "object", "properties": {"x": {"type": ["string", "null"]}},
                           "required": ["x"], "additionalProperties": False}, {"type": "null"}]}
    schema = {"type": "object", "$defs": {"N": nullable},
              "properties": {"a": {"$ref": "#/$defs/N"}, "b": {"$ref": "#/$defs/N"}},
              "required": ["a", "b"], "additionalProperties": False}
    assert SCHEMA_LIMITS["anthropic"][2].count([schema], []) == 4  # a, b, a.x, b.x


# ── GUARD ──────────────────────────────────────────────────────────────────────────────────

#: Dict keys and keyword arguments that mark a tool strict or carry an output schema to a provider
#: (Anthropic ``output_format`` / ``output_config``, Codex ``outputSchema``, Gemini ``response_schema``
#: / ``response_json_schema``). A schema handed on inside ``**kwargs`` is not seen (a residual).
_KEYS = frozenset({"strict", "outputSchema", "output_format", "output_config", "response_schema",
                   "response_json_schema"})
_KEYWORDS = _KEYS | {"schema"}
#: Calls that build an output schema for a provider.
_BUILDERS = frozenset({"_strict_json_schema_format", "to_json_output_format"})

#: Every site found (``<path under src/auto_research>::<function>::<kind>``) -> what covers it.
SITES: dict[str, str] = {
    "agents/react.py::turn_end_tool_def::key:strict": "BUILD: turn_end in every seat's requests",
    "agents/react.py::author_chain_tool_def::key:strict": "BUILD: author_chain in each holder's requests",
    "agents/compaction.py::fork_call::kw:schema": "BUILD: the fork's record (CompactionSections, its default)",
    "agents/compaction.py::open_link_record::kw:schema": "BUILD: LinkSummary, a holder's link record",
    "agents/compaction.py::link_narrative::kw:schema": "BUILD: LinkSummary, a holder's link record",
    "agents/react.py::SandboxToolProvider.tool_entry::kw:schema":
        "no provider schema: a toolkit tool's argument schema for our input validator",
    "models/types.py::ModelHandle.call::kw:schema": "passes on its caller's schema (the sites above)",
    "models/providers/anthropic.py::AnthropicProvider.call::key:output_config":
        "passes on its caller's schema as output_format(schema); counted as sent by output_schema",
    "models/providers/anthropic.py::output_format::call:to_json_output_format":
        "the Anthropic wire form the limits count (schema_limits.WIRE, through output_schema)",
    "models/providers/anthropic.py::tool_entry::subscript:strict":
        "passes on a tool's strict flag; counted as sent by tool_entry",
    "models/providers/_responses.py::ResponsesProvider.call::call:_strict_json_schema_format":
        "passes on its caller's schema (text.format); no Responses vendor's limits are encoded",
    "models/providers/_responses.py::ResponsesProvider.call::key:strict":
        "passes on a tool's strict flag (BUILD's strict tools); no Responses vendor's limits are encoded",
    "models/providers/_responses.py::_strict_json_schema_format::key:strict": "the text.format builder above",
    "models/providers/google.py::GoogleProvider.call::subscript:response_schema":
        "passes on its caller's schema (Gemini); no Google limits are encoded",
    "schemas/unit.py::ReachSpec::kw:strict": "no provider schema: a Pydantic field's strict validation",
    "schemas/unit.py::UnitDefinition::kw:strict": "no provider schema: a Pydantic field's strict validation",
    "schemas/unit.py::Grant::kw:strict": "no provider schema: a Pydantic field's strict validation",
    "schemas/topology.py::SeatSpec::kw:strict": "no provider schema: a Pydantic field's strict validation",
    "schemas/topology.py::TopologyCaps::kw:strict": "no provider schema: a Pydantic field's strict validation",
    "sandbox/jail.py::_resolver_bind::kw:strict": "no provider schema: Path.resolve(strict=True)",
    "units/runtime.py::session_context.fork::call:fork": "BUILD: the fork's record (CompactionSections)",
    "units/runtimes/claude_agent_sdk.py::ClaudeAgentRuntime.fork::kw:output_format":
        "BUILD: its caller's schema through fork_output_format, counted against Anthropic's limits",
    "units/runtimes/openai_codex.py::CodexRuntime.fork::key:outputSchema":
        "passes on its caller's schema (BUILD's fork schemas); no OpenAI limits are encoded",
    "units/runtimes/openai_codex.py::CodexRuntime.fork::call:_strict_json_schema_format":
        "the outputSchema above",
}


def structured_sites(root: Path) -> list[tuple[str, int]]:
    """Every site under ``root`` (a package folder) that marks a tool strict or hands a provider an
    output schema, as ``(<path>::<function>::<kind>, line)``: a dict key or subscript assignment
    ``strict`` (a value other than a literal ``False``), ``outputSchema`` or ``output_format``; a
    keyword of those names or ``schema`` (other than a literal ``None``/``False``); a ``setdefault`` of
    one; a call of an output schema builder; a runtime's ``fork(instruction, schema)``."""
    found: list[tuple[str, int]] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        stack: list[str] = []

        def add(kind: str, line: int) -> None:
            found.append((f"{rel}::{'.'.join(stack)}::{kind}", line))

        def unset(value: ast.AST) -> bool:
            return isinstance(value, ast.Constant) and value.value in (False, None)

        class Visitor(ast.NodeVisitor):
            def visit_FunctionDef(self, node: Any) -> None:
                stack.append(node.name)
                self.generic_visit(node)
                stack.pop()

            visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef

            def visit_Dict(self, node: ast.Dict) -> None:
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and key.value in _KEYS and not unset(value):
                        add(f"key:{key.value}", node.lineno)
                self.generic_visit(node)

            def visit_Assign(self, node: ast.Assign) -> None:
                for target in node.targets:
                    if (isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant)
                            and target.slice.value in _KEYS and not unset(node.value)):
                        add(f"subscript:{target.slice.value}", node.lineno)
                self.generic_visit(node)

            def visit_Call(self, node: ast.Call) -> None:
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name in _BUILDERS:
                    add(f"call:{name}", node.lineno)
                if (name == "setdefault" and node.args and isinstance(node.args[0], ast.Constant)
                        and node.args[0].value in _KEYS):
                    add(f"setdefault:{node.args[0].value}", node.lineno)
                if name == "fork" and isinstance(func, ast.Attribute) and len(node.args) == 2:
                    add("call:fork", node.lineno)
                for keyword in node.keywords:
                    if keyword.arg in _KEYWORDS and not unset(keyword.value):
                        add(f"kw:{keyword.arg}", node.lineno)
                self.generic_visit(node)

        Visitor().visit(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
    return found


def _uncovered(root: Path) -> tuple[list[str], list[str]]:
    found = structured_sites(root)
    unlisted = [f"{root.name}/{site.split('::')[0]}:{line} ({site})" for site, line in found if site not in SITES]
    gone = sorted(set(SITES) - {site for site, _ in found})
    return unlisted, gone


def test_every_strict_tool_and_output_schema_site_is_covered():
    unlisted, gone = _uncovered(SRC)
    assert not unlisted, "sites BUILD does not cover; cover each, then list it in SITES: " + "; ".join(unlisted)
    assert not gone, f"listed sites no longer in the source; remove them from SITES: {gone}"


def test_every_strict_tool_builder_is_in_builds_requests(requests):
    """A ``*_tool_def`` site that marks a tool strict builds a tool BUILD saw a seat declare."""
    import inspect

    from auto_research.agents import react

    sent = {name for s in requests for name in (d["name"] for d in _strict(s.definitions))}
    builders = [site.split("::")[1] for site, _line in structured_sites(SRC)
                if site.split("::")[2] == "key:strict" and site.split("::")[1].endswith("_tool_def")]
    assert builders
    for function in builders:
        builder = getattr(react, function)
        # A strict builder taking no argument declares one definition whatever the seat: so the worst
        # case built from the seats' requests is every strict tool any topology can declare.
        assert not inspect.signature(builder).parameters, function
        assert builder()["name"] in sent, function


def test_the_scan_finds_a_new_strict_tool_and_a_new_output_schema(tmp_path):
    """The guard's own check: a strict tool or an output schema planted in a copy of the source is
    reported, with its file and line."""
    import shutil

    root = tmp_path / "auto_research"
    shutil.copytree(SRC, root, ignore=shutil.ignore_patterns("__pycache__", "*.md"))
    (root / "agents" / "planted.py").write_text(
        "def planted_tool_def():\n    return {'name': 'p', 'strict': True}\n\n\n"
        "async def ask(model, Out):\n    return await model.call([], schema=Out)\n\n\n"
        "def flagged(tool):\n    tool.setdefault('strict', True)\n    return dict(tool, strict=True)\n\n\n"
        "def configured(params, Out):\n    params['response_schema'] = Out\n"
        "    return dict(output_config={'format': Out})\n", encoding="utf-8")
    unlisted, gone = _uncovered(root)
    at = "auto_research/agents/planted.py"
    assert unlisted == [f"{at}:2 (agents/planted.py::planted_tool_def::key:strict)",
                        f"{at}:6 (agents/planted.py::ask::kw:schema)",
                        f"{at}:10 (agents/planted.py::flagged::setdefault:strict)",
                        f"{at}:11 (agents/planted.py::flagged::kw:strict)",
                        f"{at}:15 (agents/planted.py::configured::subscript:response_schema)",
                        f"{at}:16 (agents/planted.py::configured::kw:output_config)"]
    assert gone == []

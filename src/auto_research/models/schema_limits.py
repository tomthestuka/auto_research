"""The documented limits on the schemas one request asks a provider to compile (strict tools and JSON
output schemas), and their counts over the schemas as each adapter sends them.

A provider compiles a strict tool's input schema, and a structured output's schema, into a grammar,
and documents limits on how complex the schemas of one request may be. A request over a limit is
refused with a 400 at its first call (a live worker's first call, LV6 2026-11-30: "26 parameters with
type arrays or anyOf ... limit: 16"), so the quick tier checks every request the code can send against them (user ruling 2026-11-30:
the test alone, no launch check): ``tests/test_schema_limits.py`` builds each seat's requests through
production's wiring, and the worst case of any topology, and scans the source for every site that
marks a tool strict or hands a provider an output schema.

One table, :data:`SCHEMA_LIMITS`, provider -> its documented limits; a provider's row is added only
from its own documentation, cited on the row. The schemas counted are the ones the adapter sends
(``request_schemas``, :data:`WIRE`), never a re-derivation.

**Anthropic** (https://platform.claude.com/docs/en/build-with-claude/structured-outputs, "Schema
complexity limits", "Explicit limits", read 2026-11-30): "The following limits apply to all requests
with ``output_config.format`` or ``strict: true``": strict tools per request 20 ("Non-strict tools
don't count toward this limit"); optional parameters 24 ("Total optional parameters across all strict
tool schemas and JSON output schemas. Each parameter not listed in ``required`` counts toward this
limit"); parameters with union types 16 ("Total parameters that use ``anyOf`` or type arrays (for
example, ``"type": ["string", "null"]``) across all strict schemas"); "These limits apply to the
combined total across all strict schemas in a single request". A parameter is counted at every depth
(an object's properties, an array's item object's properties, a ``$ref``'s target at its use): the
documentation says "parameters" without a depth, and this reading reproduces the API's own count of
the refused request exactly (26 = the link object's 12 union fields twice, plus 2). The same page
names further internal limits on the compiled grammar ("Schema is too complex for compilation") and a
180 s compilation timeout; neither has a documented count, so no launch check can see them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

ANTHROPIC_LIMITS_DOC = (
    "https://platform.claude.com/docs/en/build-with-claude/structured-outputs#schema-complexity-limits"
)


def parameters(schema: Any, *, defs: Mapping[str, Any] | None = None,
               _seen: tuple[str, ...] = ()) -> Iterator[tuple[str, dict, bool]]:
    """Every parameter of ``schema`` at any depth, as ``(path, its schema, required)``: each property of
    every object, the objects an array's ``items`` and an ``anyOf`` branch hold included, a ``$ref``
    (``#/$defs/<name>`` or ``#/definitions/<name>``) followed at its use (a property that is a
    ``$ref`` is shown as its target, so a union behind it counts)."""
    if not isinstance(schema, Mapping):
        return
    defs = defs if defs is not None else {**(schema.get("definitions") or {}), **(schema.get("$defs") or {})}
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.rsplit("/", 1)[-1] in defs:
        name = ref.rsplit("/", 1)[-1]
        if name not in _seen:  # a recursive schema is refused by the provider anyway
            yield from parameters(defs[name], defs=defs, _seen=(*_seen, name))
        return
    properties = schema.get("properties")
    if isinstance(properties, Mapping):
        required = set(schema.get("required") or ())
        for name, sub in properties.items():
            if isinstance(sub, Mapping):
                target = sub.get("$ref")
                shown = defs.get(target.rsplit("/", 1)[-1]) if isinstance(target, str) else None
                yield name, dict(shown if isinstance(shown, Mapping) else sub), name in required
                for path, inner, need in parameters(sub, defs=defs, _seen=_seen):
                    yield f"{name}.{path}", inner, need
    items = schema.get("items")
    if isinstance(items, Mapping):
        for path, inner, need in parameters(items, defs=defs, _seen=_seen):
            yield f"[].{path}", inner, need
    for key in ("anyOf", "allOf"):
        for branch in schema.get(key) or ():
            yield from parameters(branch, defs=defs, _seen=_seen)


def is_union(schema: Mapping[str, Any]) -> bool:
    """A parameter "that use[s] ``anyOf`` or type arrays" (Anthropic's wording)."""
    return isinstance(schema.get("type"), list) or "anyOf" in schema


@dataclass(frozen=True)
class SchemaLimit:
    """One documented limit: at most ``cap`` of what ``count`` counts over one request's strict tool
    input schemas and JSON output schemas, as the adapter sends them."""

    what: str
    cap: int
    count: Callable[[Sequence[Mapping[str, Any]], Sequence[Mapping[str, Any]]], int]
    source: str


def _all(tools: Sequence[Mapping[str, Any]], outputs: Sequence[Mapping[str, Any]]) -> Iterator[tuple[str, dict, bool]]:
    for schema in (*tools, *outputs):
        yield from parameters(schema)


#: provider -> its documented limits on one request's schemas (see the module docstring for each source).
SCHEMA_LIMITS: dict[str, tuple[SchemaLimit, ...]] = {
    "anthropic": (
        SchemaLimit("strict tools", 20, lambda tools, outputs: len(tools), ANTHROPIC_LIMITS_DOC),
        SchemaLimit("optional parameters", 24,
                    lambda tools, outputs: sum(not need for _, _, need in _all(tools, outputs)),
                    ANTHROPIC_LIMITS_DOC),
        SchemaLimit("parameters with union types", 16,
                    lambda tools, outputs: sum(is_union(s) for _, s, _ in _all(tools, outputs)),
                    ANTHROPIC_LIMITS_DOC),
    ),
}


def _anthropic_wire(tools: Sequence[Mapping[str, Any]] | None, schema: Any) -> tuple[list[dict], list[dict]]:
    from auto_research.models.providers.anthropic import request_schemas

    return request_schemas(tools, schema)


#: provider -> how its adapter sends one request's schemas: ``(tools, output schema class)`` ->
#: ``(strict tool input schemas, JSON output schemas)``, each as sent.
WIRE: dict[str, Callable[[Sequence[Mapping[str, Any]] | None, Any], tuple[list[dict], list[dict]]]] = {
    "anthropic": _anthropic_wire,
}


def counts(provider: str, tools: Sequence[Mapping[str, Any]] | None, schema: Any = None) -> dict[str, int]:
    """Each of ``provider``'s limits counted over one request declaring ``tools`` (our tool
    definitions) with ``schema`` (a Pydantic class) as its structured output; ``{}`` for a provider
    documenting none."""
    if provider not in SCHEMA_LIMITS:
        return {}
    strict, outputs = WIRE[provider](tools, schema)
    return {limit.what: limit.count(strict, outputs) for limit in SCHEMA_LIMITS[provider]}


def wire_problems(provider: str, tools: Sequence[Mapping[str, Any]], outputs: Sequence[Mapping[str, Any]]) -> list[str]:
    """What one request's schemas as sent (``tools``: its strict tools' input schemas; ``outputs``: its
    JSON output schemas) exceed of ``provider``'s documented limits, each as "<n> <what> (<provider>
    accepts at most <cap> per request, <source>)"; ``[]`` when within them or for a provider
    documenting none."""
    problems = []
    for limit in SCHEMA_LIMITS.get(provider, ()):
        n = limit.count(tools, outputs)
        if n > limit.cap:
            problems.append(f"{n} {limit.what} ({provider} accepts at most {limit.cap} per request, {limit.source})")
    return problems


def request_problems(provider: str, tools: Sequence[Mapping[str, Any]] | None, schema: Any = None) -> list[str]:
    """:func:`wire_problems` of one request declaring ``tools`` (our tool definitions) with ``schema``
    (a Pydantic class) as its structured output, as ``provider``'s adapter sends them (:data:`WIRE`)."""
    if provider not in SCHEMA_LIMITS:
        return []
    return wire_problems(provider, *WIRE[provider](tools, schema))


__all__ = ["ANTHROPIC_LIMITS_DOC", "SCHEMA_LIMITS", "SchemaLimit", "WIRE", "counts", "is_union",
           "parameters", "request_problems", "wire_problems"]

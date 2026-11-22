"""The harness's tool registry: one ``Tool`` record per tool, and ``ToolSet``, an ordered,
name-unique collection of them.

The harness is guard-free: a tool here is a name, a schema, an executor and three loop flags.
It knows nothing of receipts, citation or reports; whatever a guard adds travels as opaque data
(``ToolOutcome.call_context``, ``ToolOutcome.receipt_call_id``) or as a wrapped executor.

``ToolSet.live`` reads a part as definitions plus one router (``execute(name, args)``) on every
view; ``ToolSet.from_provider`` is that over a pre-harness ``ToolProvider`` (``tool_definitions()``
+ ``execute(name, args)``), so the roles migrate onto the harness one at a time.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from auto_research.schemas import DocumentRef, FigureRef, ToolResult

#: The definition keys a ``Tool`` holds as fields; every other key of a definition is ``extra``.
_CORE_KEYS = ("name", "description", "input_schema")


@dataclass
class ToolOutcome:
    """Result of one tool execution, as fed back into the ReAct conversation.

    ``text`` is what the model sees next turn; ``result`` is the full record (for
    memory/figure propagation) when the provider produces one. ``documents`` are
    attachments (e.g. a PDF opened via ``open_paper``) that the loop accumulates and
    re-attaches to subsequent model calls so the model can read them multimodally.
    """

    text: str
    is_error: bool = False
    figures: list[FigureRef] = field(default_factory=list)
    documents: list[DocumentRef] = field(default_factory=list)
    result: ToolResult | None = None
    #: What the runtime decided for the call beyond the model's arguments (``resolve_call_args``);
    #: recorded on the ``tool_result`` ledger line. ``None`` for a tool outside the worker's
    #: provider, ``{}`` for a worker's call the runtime completes with nothing.
    call_context: dict[str, Any] | None = None
    #: The runtime's ``call_id`` on the receipts this call minted; recorded on the ``tool_result``
    #: ledger line, so a receipt joins its call by identity (``provenance.calls.calls_by_receipt``).
    receipt_call_id: str | None = None


#: A tool's executor: the model's arguments in, one outcome out.
Executor = Callable[[Mapping[str, Any]], Awaitable[ToolOutcome]]


@dataclass(frozen=True, eq=False)
class Tool:
    """One tool as the harness sees it.

    ``read_only``: the call may run concurrently with the other ``read_only`` calls of its batch
    (MCP ``readOnlyHint``, the concurrency flag Claude Code and Codex honour). ``free``: the call
    consumes no loop budget. ``terminal``: the call can end the loop. ``extra`` holds provider
    passthrough keys of the definition (``strict``, ``defer_loading``), returned unchanged by
    :meth:`definition`. Two tools are equal only when they are the same object.
    """

    name: str
    description: str
    input_schema: dict
    execute: Executor
    read_only: bool = False
    free: bool = False
    terminal: bool = False
    extra: Mapping[str, Any] = field(default_factory=dict)
    #: The key order of the definition this tool was read from (``from_provider``), so
    #: ``definition()`` returns it key for key: ``roles._record_turn`` hashes the declared
    #: definitions in insertion order (``history.dumps``) into the ledger's ``tools_sha256``, so a
    #: reordered key would read as a changed tool set. Empty for a tool built directly.
    _key_order: tuple[str, ...] = field(default=(), repr=False)

    def definition(self) -> dict:
        """The provider-neutral definition the model layer takes: ``{name, description,
        input_schema, **extra}`` (a new top-level dict; the schema itself is shared)."""
        out = {"name": self.name, "description": self.description,
               "input_schema": self.input_schema, **self.extra}
        if self._key_order:
            out = {key: out[key] for key in sorted(out, key=_rank(self._key_order))}
        return out

    def undeclared_arguments(self, args: Mapping[str, Any]) -> list[str]:
        """The argument names ``input_schema`` does not declare, sorted.

        A schema declares the names in its top-level ``properties`` (none when it has no
        ``properties`` object, as with a bare ``{"type": "object"}`` or a top-level
        ``anyOf``/``oneOf``/``$ref``) and every name matching one of its ``patternProperties``.
        It declares every name when ``additionalProperties`` is ``true`` or a schema; an absent
        ``additionalProperties`` reads as ``false``.
        """
        additional = self.input_schema.get("additionalProperties", False)
        if additional is True or isinstance(additional, Mapping):
            return []
        properties = self.input_schema.get("properties")
        declared = properties if isinstance(properties, Mapping) else {}
        patterns = self.input_schema.get("patternProperties")
        patterns = list(patterns) if isinstance(patterns, Mapping) else []
        return sorted(name for name in args
                      if name not in declared and not any(_matches(p, name) for p in patterns))


def _matches(pattern: str, name: str) -> bool:
    """Whether ``name`` matches a ``patternProperties`` pattern (unanchored, as JSON Schema reads
    it); a pattern Python cannot compile matches nothing."""
    try:
        return re.search(pattern, name) is not None
    except (re.error, TypeError):
        return False


def _rank(order: tuple[str, ...]) -> Callable[[str], int]:
    """A sort key placing the keys of ``order`` first, in that order (stable for the rest)."""
    index = {key: i for i, key in enumerate(order)}
    return lambda key: index.get(key, len(order))


class ToolProvider(Protocol):
    """The pre-harness tool surface (structurally ``agents.react.ToolProvider``)."""

    def tool_definitions(self) -> list[dict]: ...

    async def execute(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome: ...


def _unique(tools: Iterable[Tool]) -> tuple[Tool, ...]:
    out: tuple[Tool, ...] = tuple(tools)
    seen: set[str] = set()
    for tool in out:
        if tool.name in seen:
            raise ValueError(f"duplicate tool name: {tool.name}")
        seen.add(tool.name)
    return out


class ToolSet:
    """An ordered, name-unique collection of ``Tool``s.

    A set is a sequence of parts, each a function returning tools; a static part returns the same
    tools every time, a provider part (:meth:`from_provider`) re-reads its provider. Every view
    reads the parts afresh, so a composed set follows its live parts, and name uniqueness is
    checked at construction and again on every read. :meth:`snapshot` fixes one reading: the loop
    takes one snapshot per model call, so the definitions a turn sends and the tools its calls
    dispatch to are the same objects even when a live provider changes mid-batch.
    """

    def __init__(self, tools: Iterable[Tool] = ()) -> None:
        fixed = _unique(tools)
        self._parts: tuple[Callable[[], tuple[Tool, ...]], ...] = (lambda: fixed,)

    @classmethod
    def _of_parts(cls, parts: Iterable[Callable[[], tuple[Tool, ...]]]) -> ToolSet:
        out = cls.__new__(cls)
        out._parts = tuple(parts)
        out._tools()
        return out

    def _tools(self) -> tuple[Tool, ...]:
        return _unique(tool for part in self._parts for tool in part())

    @classmethod
    def compose(cls, *sets: ToolSet) -> ToolSet:
        """One set holding every tool of ``sets``, in order; a name in two sets is a ``ValueError``."""
        return cls._of_parts(part for s in sets for part in s._parts)

    def snapshot(self) -> ToolSet:
        """A static set of the tools every part holds now (one read of each part)."""
        return ToolSet(self._tools())

    @classmethod
    def from_provider(
        cls,
        provider: ToolProvider,
        *,
        free: Iterable[str] = (),
        terminal: Iterable[str] = (),
        read_only: Iterable[str] = (),
    ) -> ToolSet:
        """A live view of ``provider`` (:meth:`live` over ``provider.tool_definitions`` and
        ``provider.execute``, each looked up on the provider when it is called)."""
        async def execute(name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
            return await provider.execute(name, arguments)

        return cls.live(lambda: provider.tool_definitions(), execute,
                        free=free, terminal=terminal, read_only=read_only)

    @classmethod
    def live(
        cls,
        definitions: Callable[[], Iterable[Mapping[str, Any]]],
        execute: Callable[[str, Mapping[str, Any]], Awaitable[ToolOutcome]],
        *,
        free: Iterable[str] = (),
        terminal: Iterable[str] = (),
        read_only: Iterable[str] = (),
    ) -> ToolSet:
        """A live part: every view calls ``definitions()`` and builds one tool per definition, and
        each tool's executor calls ``execute(name, args)``. A definition's keys beyond name,
        description and schema become ``extra``, so ``definition()`` equals the dict key for key
        when the dict carries all three; a definition without ``input_schema`` gets the adapters'
        own default, ``{"type": "object", "properties": {}}`` (no arguments), which ``definition()``
        then includes. The flag arguments name the tools that carry each flag."""
        flags = {"free": frozenset(free), "terminal": frozenset(terminal),
                 "read_only": frozenset(read_only)}

        def executor(name: str) -> Executor:
            async def run(arguments: Mapping[str, Any]) -> ToolOutcome:
                return await execute(name, arguments)
            return run

        def read() -> tuple[Tool, ...]:
            tools = []
            for d in definitions():
                name = d["name"]
                tools.append(Tool(
                    name=name,
                    description=d.get("description", ""),
                    # The adapters' own default for a definition without a schema: no arguments.
                    input_schema=d.get("input_schema", {"type": "object", "properties": {}}),
                    execute=executor(name),
                    extra={k: v for k, v in d.items() if k not in _CORE_KEYS},
                    _key_order=tuple(d),
                    **{flag: name in names for flag, names in flags.items()},
                ))
            return tuple(tools)

        return cls._of_parts([read])

    def definitions(self) -> list[dict]:
        """Every tool's ``definition()``, in order."""
        return [tool.definition() for tool in self._tools()]

    def get(self, name: str) -> Tool | None:
        """The tool named ``name``, or ``None`` when the set declares none."""
        return next((tool for tool in self._tools() if tool.name == name), None)

    def names(self) -> list[str]:
        """The declared tool names, in order."""
        return [tool.name for tool in self._tools()]

    def free_names(self) -> frozenset[str]:
        """The names of the declared tools that consume no loop budget."""
        return frozenset(tool.name for tool in self._tools() if tool.free)

    def terminal_names(self) -> frozenset[str]:
        """The names of the declared tools that can end the loop."""
        return frozenset(tool.name for tool in self._tools() if tool.terminal)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name in self.names()

    def __iter__(self) -> Iterator[Tool]:
        return iter(self._tools())

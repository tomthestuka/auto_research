"""Static guard: no role composes a structured answer over its loop's trajectory (§2b).

Every role files its answer inside its loop through ``turn_end``. The composes this file first
guarded (a compose had to declare the SAME tools its loop used: the 2026-07-29 "Tool reference
not found" and 2026-08-05 orphaned-reasoning run-killers, and the 2026-08-06 wrong-name sites) are
all gone; the last, the co-lead's verdict, went with RC3 (2026-11-23). The file now pins that none
comes back, that the lead's cycle composes nothing, that one tool set is offered across a lead's
turn, and that no conversation carries two schemas.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path


ROLES = Path(__file__).resolve().parents[1] / "src" / "auto_research" / "agents" / "roles.py"


def _kwarg_source(call: ast.Call, name: str) -> str | None:
    for kw in call.keywords:
        if kw.arg == name:
            return ast.unparse(kw.value)
    return None


def _compose_sites() -> list[tuple[str, int, str | None, str | None]]:
    """(method, lineno, tools= on the compose, tools= on the nearest preceding _react)."""
    tree = ast.parse(ROLES.read_text(encoding="utf-8"), str(ROLES))
    out: list[tuple[str, int, str | None, str | None]] = []
    for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        react_tools: str | None = None
        # SOURCE order, not walk order. `ast.walk` is breadth-first, so a `_react` nested one
        # level deeper than its compose (inside a `try:`, say) is visited AFTER it and the
        # pairing silently reads `None` — which is what this guard reports as a missing loop.
        # "Nearest preceding" is what the docstring promises, so sort by position and mean it.
        calls = sorted(
            (n for n in ast.walk(fn) if isinstance(n, ast.Call)),
            key=lambda n: (n.lineno, n.col_offset),
        )
        for node in calls:
            attr = getattr(node.func, "attr", None)
            if attr == "_react":
                react_tools = _kwarg_source(node, "tools")
            elif attr == "_call_over_messages":
                out.append((fn.name, node.lineno, _kwarg_source(node, "tools"), react_tools))
    return out


COMPOSES = _compose_sites()


def test_no_role_composes_over_its_loop() -> None:
    """No role composes a structured answer over its loop's trajectory: every role files its
    answer inside its loop through ``turn_end`` (§2b). The last compose, the co-lead's verdict, was
    removed by RC3 (2026-11-23) after it turned a rejection its loop had reached into an approval
    (polevo-20261105 seq 2765 → 2768). A compose brought back would also have to declare its loop's
    tools (the 2026-07-29 and 2026-08-05 run-killers this file first guarded)."""
    from auto_research.agents.roles import AgentRole

    assert COMPOSES == [], f"a role composes over its loop again: {COMPOSES}"
    assert not hasattr(AgentRole, "_call_over_messages")


def test_the_leads_cycle_declares_one_tool_set_across_its_coding_link(tmp_path) -> None:
    """The lead's turn opens a coding link, steers it to a commit and files, and every model call
    of that turn is offered one declared tool set (one ``tools_json`` in the ledger), grown only by
    the tool each commit adds to the holder's registry (row K7; the holder executes, row E1). A second
    provider built mid-turn would change the set between calls — a replayed trajectory could then
    name a tool the request no longer declares, the "Tool reference 'x' not found in available
    tools" run-killer (2026-07-29). One source per turn, swapped internally (the live
    ``authoring_session``), keeps the declarations constant; ``ReadOnlyToolProvider.tool_definitions``
    gates the authoring tools on ``cycle.authoring_enabled`` rather than on that session for exactly
    this reason. Driven through the production pipeline (``tests/invariants/drivers.run_chain``)."""
    import asyncio

    from tests.invariants.drivers import run_chain

    chain = asyncio.run(run_chain(tmp_path))

    assert chain.lead.filed and chain.lead.commits(), chain.lead.error
    # The lead's own model calls (the co-lead's review loop records its own, under its own actor).
    turns = chain.lead.unit_events(".model_turn")
    offered: list[list[str]] = []  # each distinct declared set's names, in the order first offered
    for event in turns:
        for part in event["data"].values():
            if isinstance(part, dict) and part.get("tools_json"):
                names = [d["name"] for d in json.loads(part["tools_json"])]
                if names not in offered:
                    offered.append(names)
    assert len(turns) > 2 and offered, len(turns)
    # The one change allowed (row E1: the holder executes): its registry reloads at its commit (row K7),
    # so the set grows by the committed tool and never loses a tool.
    for before, after in zip(offered, offered[1:]):
        added = [name for name in after if name not in before]
        assert set(before) <= set(after) and added, (before, after)
        assert all(name.startswith("research_toolkit_") for name in added), added
    assert len(offered) <= 1 + len(chain.lead.commits()), offered


def test_the_leads_cycle_has_no_compose() -> None:
    """The cycle files a form instead of composing, so it declares no output schema at all."""
    tree = ast.parse(ROLES.read_text(encoding="utf-8"), str(ROLES))
    offenders = [
        f"{fn.name}():{node.lineno}"
        for fn in ast.walk(tree)
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
        and fn.name in {"run_cycle", "_author_chain", "_drive_one_link"}
        for node in ast.walk(fn)
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", None) in ("_call_over_messages", "_call")
    ]
    assert not offenders, (
        "the lead's cycle composed a structured answer; its answer is the filed form, and a "
        "conversation carrying no schema is what makes the re-entries safe: " + ", ".join(offenders)
    )


def test_one_conversation_carries_exactly_one_schema() -> None:
    """No trajectory is replayed under a schema different from the one it was built for.

    Joining a history gathered while emitting schema A onto a request that asks for schema B is
    a shape we never send today — every role method builds a FRESH seed (`[system, payload]`)
    per action, and its tool-less fallback uses the same schema as its compose. Worth pinning:
    the adapters' strict-schema conversion and the provider-side parse are validated per schema,
    and a refactor that let two schemas share one conversation would be sending an untested
    shape without anything failing locally.
    """
    tree = ast.parse(ROLES.read_text(encoding="utf-8"), str(ROLES))
    offenders = []
    for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        schemas = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", None) in (
                "_call_over_messages",
                "_call",
            ):
                if len(node.args) > 1:
                    schemas.add(ast.unparse(node.args[1]))
        if len(schemas) > 1:
            offenders.append(f"{fn.name}() emits {sorted(schemas)}")
    assert not offenders, (
        "a role method emits more than one schema; if these share a conversation, a trajectory "
        "built under one schema is being replayed under another:\n" + "\n".join(offenders)
    )

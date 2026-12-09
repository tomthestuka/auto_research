"""The schemas the live schema matrix sends are the ones production sends as structured output (main's ruling
2026-12-08, module live_close), read from production's code: every ``schema=<Name>`` passed to a call, every
``schema: ... = <Name>`` default, and every ``.fork(<instruction>, <module>.<Name>)`` of an agent runtime."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "auto_research"


def _name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def sent_schemas() -> set[str]:
    """The structured-output schemas production names at its call sites (class names)."""
    found: set[str] = set()
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "schema" and (name := _name(kw.value)) and name[:1].isupper():
                        found.add(name)
                if _name(node.func) == "fork" and len(node.args) == 2 and (name := _name(node.args[1])):
                    if name[:1].isupper():
                        found.add(name)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = node.args
                for arg, default in zip(args.kwonlyargs, args.kw_defaults):
                    if arg.arg == "schema" and default is not None and (name := _name(default)):
                        if name[:1].isupper():
                            found.add(name)
    return found


def test_the_schema_matrix_sends_what_production_sends():
    from tests.test_live_schema_matrix import SCHEMAS

    assert sent_schemas() == {name for name, _ in SCHEMAS}, sent_schemas()

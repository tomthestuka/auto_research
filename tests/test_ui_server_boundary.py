"""The UI server stays outside the runtime (step 6b, row S0; CLAUDE.md §9.10 row 6b): read as ASTs,
nothing imported. Every ``auto_research`` module ``ui/`` imports is ``auto_research.schemas`` (or under
it) or ``auto_research.run_access`` (contract B); no module of the runtime imports ``ui``. And the
committed ``ui/server/openapi.json``, which the web generates its TypeScript from, is the app's own
(main's ruling 2026-12-07): regenerate it with ``python -m ui.server --openapi``."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
UI = REPO / "ui"
RUNTIME = REPO / "src" / "auto_research"
#: The runtime modules the UI may import (contract B and the schemas).
ALLOWED = ("auto_research.schemas", "auto_research.run_access")


def _imports(path: Path) -> list[tuple[int, str]]:
    """Every absolute module ``path`` imports, with its line: ``from auto_research import x`` counts as
    ``auto_research.x``; a literal ``import_module``/``__import__`` counts too."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path))):
        if isinstance(node, ast.Import):
            found += [(node.lineno, alias.name) for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module == "auto_research":
                found += [(node.lineno, f"auto_research.{alias.name}") for alias in node.names]
            else:
                found.append((node.lineno, node.module))
        elif (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant)
              and isinstance(node.args[0].value, str)
              and getattr(node.func, "attr", getattr(node.func, "id", "")) in ("import_module", "__import__")):
            found.append((node.lineno, node.args[0].value))
    return sorted(found)


def _runtime_outside_allowed(name: str) -> bool:
    return (name == "auto_research" or name.startswith("auto_research.")) and not any(
        name == a or name.startswith(a + ".") for a in ALLOWED)


def ui_import_problems(root: Path = UI) -> list[str]:
    """Each import under ``root`` reaching a runtime module outside :data:`ALLOWED`."""
    return [f"{path.relative_to(root.parent)}:{line}: imports {name}"
            for path in sorted(root.rglob("*.py")) for line, name in _imports(path)
            if _runtime_outside_allowed(name)]


def runtime_import_problems(root: Path = RUNTIME) -> list[str]:
    """Each runtime import of ``ui``."""
    return [f"{path.relative_to(root.parent)}:{line}: imports {name}"
            for path in sorted(root.rglob("*.py")) for line, name in _imports(path)
            if name == "ui" or name.startswith("ui.")]


@pytest.mark.xfail(strict=True, reason="row S0: ui/server not built (no module imports run_access yet)")
def test_the_ui_imports_only_the_schemas_and_run_access():
    assert (UI / "server" / "app.py").is_file(), "the app exists to be checked"
    assert ui_import_problems() == []


def test_the_checks_catch_a_forbidden_import(tmp_path):
    """Guard: each check fails on a forbidden import and passes the allowed ones."""
    ui, runtime = tmp_path / "ui", tmp_path / "auto_research"
    ui.mkdir(), runtime.mkdir()
    (ui / "bad.py").write_text("import auto_research.monitor\nfrom auto_research.hitl import router\n"
                               "import importlib\nimportlib.import_module('auto_research.graph')\n"
                               "from auto_research import monitor\nimport auto_research\n", encoding="utf-8")
    (ui / "good.py").write_text("from auto_research.schemas import Topology\nimport auto_research.run_access\n"
                                "from auto_research.schemas.topology import SeatSpec\nimport fastapi\n"
                                "from auto_research import schemas, run_access\n", encoding="utf-8")
    found = ui_import_problems(ui)
    assert [p.split(": ")[0] for p in found] == [f"ui/bad.py:{n}" for n in (1, 2, 4, 5, 6)], found
    (runtime / "leak.py").write_text("from ui.server import models\n", encoding="utf-8")
    assert runtime_import_problems(runtime) == ["auto_research/leak.py:1: imports ui.server"]


def test_the_runtime_never_imports_the_ui():
    assert runtime_import_problems() == []


@pytest.mark.xfail(strict=True, reason="row S0: ui/server/openapi.json not generated")
def test_the_committed_openapi_is_the_apps_own():
    from ui.server.__main__ import openapi_document

    committed = json.loads((UI / "server" / "openapi.json").read_text(encoding="utf-8"))
    assert committed == openapi_document(), "stale: run `python -m ui.server --openapi`"
    schemas = committed["components"]["schemas"]
    assert {"StreamEvent", "UnitUpdate", "ConversationEntry", "BoxSegment", "Problem"} <= set(schemas)

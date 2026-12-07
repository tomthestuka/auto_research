"""Tests depend on production code, and production code only (user ruling 2026-11-30: "tests need to
depend on formal codes, and formal codes only").

Every Python file under ``tests/`` is read as an AST (nothing is imported) and held to two rules:

1. **It never changes ``sys.path``**: no call of a list method on ``sys.path``, no assignment or
   deletion of it or an item of it, no ``setattr``/``monkeypatch.setattr`` of ``sys.path``, no
   ``monkeypatch.syspath_prepend``, no ``site.addsitedir``. Code that must import a module a test
   wrote runs in a fresh interpreter beside it (``tests/fresh_interpreter.py``).
2. **Every module it imports is formal code**: the standard library, an installed distribution,
   ``auto_research``, the repository's tracked first-party packages ``tests``, ``benchmarks`` and ``ui``
   (the agent map's UI server, outside the runtime; main's ruling 2026-12-07, step 6b), or a
   toolkit package as the toolkit contract names one (``ToolkitContract.package_glob``, its documented
   entry; a module inside a toolkit package is reached through that package). A top-level folder or
   file of this repository other than ``tests``, ``benchmarks`` and ``ui`` (``scripts/``, a ``tmp_*`` scratch
   file, ``lib/``) is never importable from a test, whatever an installed distribution calls itself.
   A literal ``importlib.import_module("…")`` or ``__import__("…")`` is held to the same rule; a
   relative import stays inside ``tests``.

A text a test hands to a child process (``python -c "…"``) is that child's code, not the test's, and
is not read."""
from __future__ import annotations

import ast
import fnmatch
import importlib.metadata
import sys
from functools import cache
from pathlib import Path

import pytest

from auto_research.toolkit_contract import ToolkitContract

REPO = Path(__file__).resolve().parents[1]
TESTS = REPO / "tests"

#: The repository's tracked first-party packages a test may import (``auto_research`` is installed).
FIRST_PARTY = frozenset({"tests", "benchmarks", "ui"})
#: List methods that change a list in place.
_MUTATORS = frozenset({"append", "extend", "insert", "remove", "pop", "clear", "reverse", "sort",
                       "__setitem__", "__delitem__", "__iadd__"})


@cache
def _distributions() -> frozenset[str]:
    return frozenset(importlib.metadata.packages_distributions())


@cache
def _repo_entries() -> frozenset[str]:
    """Top-level names a module at the repository root could be imported by (pytest puts the root on
    the path, since ``tests`` is a package)."""
    return frozenset(p.stem if p.suffix == ".py" else p.name for p in REPO.iterdir()
                     if p.is_dir() or p.suffix == ".py")


def _toolkit_glob() -> str:
    return ToolkitContract.model_fields["package_glob"].default


def module_problem(name: str) -> str | None:
    """Why importing the absolute module ``name`` is not formal code, or ``None``."""
    top = name.split(".")[0]
    if top in FIRST_PARTY:
        return None
    if top in _repo_entries():
        return f"{name!r} is the repository's {top!r}, which is not production code"
    if top in sys.stdlib_module_names or top == "__future__" or top in _distributions():
        return None
    if fnmatch.fnmatchcase(top, _toolkit_glob()):
        return None
    return f"{name!r} is neither the standard library, an installed distribution, auto_research, tests, " \
           f"benchmarks, ui nor a toolkit package"


def _literal_module(node: ast.expr) -> str | None:
    """The module a literal (or an f-string's leading literal part) names."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr) and node.values and isinstance(node.values[0], ast.Constant):
        head = str(node.values[0].value)
        return head.rstrip(".") or None
    return None


def problems(source: str, where: str = "<source>") -> list[str]:
    """Every rule the code in ``source`` breaks, each ``<where>:<line>: <what>``."""
    tree = ast.parse(source, where)
    sys_names, path_names, site_names, addsitedir_names = {"sys"}, set(), {"site"}, set()
    for node in ast.walk(tree):  # the names this file binds to sys, sys.path, site, site.addsitedir
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sys":
                    sys_names.add(alias.asname or "sys")
                elif alias.name == "site":
                    site_names.add(alias.asname or "site")
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in ("sys", "site"):
            for alias in node.names:
                if node.module == "sys" and alias.name == "path":
                    path_names.add(alias.asname or "path")
                if node.module == "site" and alias.name == "addsitedir":
                    addsitedir_names.add(alias.asname or "addsitedir")

    def is_sys(node: ast.AST) -> bool:
        return isinstance(node, ast.Name) and node.id in sys_names

    def is_path(node: ast.AST) -> bool:
        return (isinstance(node, ast.Attribute) and node.attr == "path" and is_sys(node.value)) or (
            isinstance(node, ast.Name) and node.id in path_names)

    def is_path_target(node: ast.AST) -> bool:
        return is_path(node) or (isinstance(node, ast.Subscript) and is_path(node.value))

    found: list[str] = []

    def add(node: ast.AST, what: str) -> None:
        found.append(f"{where}:{getattr(node, 'lineno', '?')}: {what}")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if (why := module_problem(alias.name)):
                    add(node, f"imports {why}")
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if (why := module_problem(node.module)):
                add(node, f"imports {why}")
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Delete)):
            targets = node.targets if isinstance(node, (ast.Assign, ast.Delete)) else [node.target]
            if any(is_path_target(t) for t in targets):
                add(node, "changes sys.path")
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            if isinstance(func, ast.Attribute) and func.attr in _MUTATORS and is_path(func.value):
                add(node, f"changes sys.path ({func.attr})")
            elif name == "syspath_prepend":
                add(node, "changes sys.path (syspath_prepend)")
            elif (isinstance(func, ast.Attribute) and func.attr == "addsitedir"
                  and isinstance(func.value, ast.Name) and func.value.id in site_names) or (
                    isinstance(func, ast.Name) and func.id in addsitedir_names):
                add(node, "changes sys.path (site.addsitedir)")
            elif name in ("setattr", "delattr") and node.args and (
                    (is_sys(node.args[0]) and len(node.args) > 1 and isinstance(node.args[1], ast.Constant)
                     and node.args[1].value == "path")
                    or (isinstance(node.args[0], ast.Constant) and node.args[0].value == "sys.path")):
                add(node, f"changes sys.path ({name})")
            elif name in ("import_module", "__import__") and node.args:
                module = _literal_module(node.args[0])
                if module and (why := module_problem(module)):
                    add(node, f"imports {why}")
    return found


def _test_files() -> list[Path]:
    return sorted(p for p in TESTS.rglob("*.py") if "__pycache__" not in p.parts)


def test_no_test_file_changes_sys_path_or_imports_anything_but_formal_code():
    found = [line for path in _test_files()
             for line in problems(path.read_text(encoding="utf-8"), str(path.relative_to(REPO)))]
    assert found == [], "tests depend on production code only:\n" + "\n".join(found)


@pytest.mark.parametrize("source", [
    "import sys\nsys.path.insert(0, 'x')",
    "import sys\nsys.path.append('x')",
    "import sys as s\ns.path.extend(['x'])",
    "from sys import path\npath.insert(0, 'x')",
    "from sys import path as p\np += ['x']",
    "import sys\nsys.path = ['x']",
    "import sys\nsys.path[:] = ['x']",
    "import sys\nsys.path += ['x']",
    "import sys\ndel sys.path[0]",
    "def t(monkeypatch):\n    monkeypatch.syspath_prepend('x')",
    "import sys\ndef t(monkeypatch):\n    monkeypatch.setattr(sys, 'path', ['x'])",
    "def t(monkeypatch):\n    monkeypatch.setattr('sys.path', ['x'])",
    "import site\nsite.addsitedir('x')",
    "from site import addsitedir\naddsitedir('x')",
    "import compaction_replay",
    "from scripts import run_monitor",
    "import scripts.run_monitor",
    "from tmp_scripts.compaction_replay import Point",
    "import importlib\nimportlib.import_module('scripts.run_monitor')",
    "__import__('compaction_replay')",
    "import importlib\nimportlib.import_module(f'scripts.{name}')",
])
def test_each_way_out_of_production_code_is_named(source):
    """The rule cannot pass silently: each planted form is found."""
    assert problems(source) != []


@pytest.mark.parametrize("source", [
    "import json, os\nfrom pathlib import Path",
    "import pytest\nimport yaml\nfrom pydantic import BaseModel",
    "from auto_research.units import Run\nimport auto_research.graph.runtime",
    "from tests.fixtures.reach import own_folder\nfrom . import conftest",
    "from benchmarks.gate_bench import corpus",
    "import xspec_utils\nfrom xspec_utils.skills import session",
    "import sys\nprint(sys.path)\nentries = list(sys.path)",
    "import importlib\nimportlib.import_module(f'tests.{stem}')\nimportlib.import_module(spec['module'])",
    "import subprocess, sys\nsubprocess.run([sys.executable, '-c', 'import sys; sys.path.insert(0, \"x\")'])",
])
def test_formal_code_and_reads_of_sys_path_pass(source):
    assert problems(source) == []

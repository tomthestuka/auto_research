"""Run code in a fresh Python interpreter, as a person runs a notebook cell, so a test never changes
its own process's import path (``tests/test_suite_imports.py`` refuses that).

``run_blocks(blocks, cwd=...)`` writes a small driver into ``cwd`` and starts this interpreter on it:
``cwd`` is then the first entry of the child's import path (a module a test wrote there imports), each
block runs in its own namespace in that one process, in order, and the value each block left in ``out``
comes back JSON-decoded. A block that raises fails the call with a ``RuntimeError`` carrying the child's
stderr, so a test matches the error text as it would for an in-process ``exec``."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

_DRIVER = """\
import json, sys
blocks = json.loads(open(sys.argv[1], encoding="utf-8").read())
outs = []
for code in blocks:
    scope = {}
    exec(code, scope)
    outs.append(scope.get("out"))
open(sys.argv[2], "w", encoding="utf-8").write(json.dumps(outs, default=str))
"""


def run_blocks(blocks: list[str], *, cwd: Path, env: dict[str, str] | None = None,
               timeout: float = 120) -> list:
    """Each block's ``out``, in order, from one fresh interpreter whose import path starts at ``cwd``;
    ``env`` adds to this process's environment for the child."""
    cwd = Path(cwd)
    driver, given, taken = (cwd / "_fresh_interpreter_driver.py", cwd / "_fresh_interpreter_blocks.json",
                            cwd / "_fresh_interpreter_outs.json")
    driver.write_text(_DRIVER, encoding="utf-8")
    given.write_text(json.dumps(blocks), encoding="utf-8")
    taken.unlink(missing_ok=True)
    done = subprocess.run([sys.executable, str(driver), str(given), str(taken)], cwd=cwd,
                          env={**os.environ, **(env or {})}, capture_output=True, text=True,
                          timeout=timeout)
    if done.returncode != 0:
        raise RuntimeError(done.stderr)
    return json.loads(taken.read_text(encoding="utf-8"))

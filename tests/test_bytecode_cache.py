"""The read-only bytecode cache of jailed starts (``sandbox.envs.bytecode_cache``, step 4a-2).

Driven through the run path's own builders: the shell server from ``graph.runtime.
_builtin_server_config`` started by the real ``MCPToolClient``, the REPL by ``PersistentSandbox``,
both in the real jail, on this interpreter's prefix as a human environment (read-only in the jail).
"""

from __future__ import annotations

import asyncio
import os
import py_compile
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from tests.fixtures.toolkit import commit_root
from tests.fixtures.reach import own_folder

PKG = "probe_utils"
# The same length, so a bytecode file compiled from one passes Python's size check for the other.
_PLANTED = "ORIGIN = 'pyc'\ndef origin():\n    return {'stdout': ORIGIN}\n"
_REVIEWED = "ORIGIN = 'src'\ndef origin():\n    return {'stdout': ORIGIN}\n"


@pytest.fixture
def host(monkeypatch, tmp_path):
    """A human environment on this interpreter, the jail's allow-list holding only its prefix, and a
    runtime dir of this test's own (so the test sees the cache made)."""
    from auto_research import env as app_env
    from auto_research.sandbox import jail
    from auto_research.sandbox.envs import Environment

    if not jail.jail_available()[0]:
        pytest.skip("the OS jail is required and bwrap cannot run here")
    monkeypatch.setattr(jail, "_config", lambda: {"agent_fs_allow": [sys.prefix], "agent_fs_readonly": [sys.prefix]})
    monkeypatch.setenv(app_env.RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    ini = tmp_path / "activate.sh"
    ini.write_text("export AR_TEST_ACTIVE=1\n")
    return Environment(name="host", prefix=Path(sys.prefix), activate=ini)


def _planted_toolkit(tmp_path: Path) -> Path:
    """A toolkit whose package has an in-tree ``.pyc`` Python would load in place of its source: it
    matches the source's mtime and size, and was compiled from other code."""
    toolkit = tmp_path / "toolkit"
    package = toolkit / PKG
    package.mkdir(parents=True)
    (package / "where.py").write_text(
        "import os\ndef prefix():\n    return {'stdout': os.environ.get('PYTHONPYCACHEPREFIX', '')}\n")
    source = package / "__init__.py"
    source.write_text(_PLANTED)
    py_compile.compile(str(source), cfile=str(package / "__pycache__" / f"__init__.{sys.implementation.cache_tag}.pyc"),
                       invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP, doraise=True)
    stat = source.stat()
    source.write_text(_REVIEWED)
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    # The plant works: a process honouring in-tree bytecode runs the planted code.
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPYCACHEPREFIX"}
    done = subprocess.run([sys.executable, "-c", f"import {PKG}; print({PKG}.ORIGIN)"], capture_output=True,
                          text=True, cwd=tmp_path, env={**env, "PYTHONPATH": str(toolkit), "PYTHONDONTWRITEBYTECODE": "1"})
    assert done.stdout.strip() == "pyc", done.stderr
    return toolkit


async def _bash(server: dict, *commands: str) -> list[dict]:
    from auto_research.sandbox.mcp_client import MCPToolClient

    client = MCPToolClient(servers=[server])
    await client.start()
    try:
        return [await client.call_tool("mcp.builtin.bash_exec", {"command": c}) for c in commands]
    finally:
        await client.shutdown()


def _cache_of(environment) -> Path:
    from auto_research.env import runtime_data_dir
    from auto_research.sandbox.envs import fingerprint

    return (runtime_data_dir() / "pycache").resolve() / fingerprint(environment)


def test_a_jailed_shell_start_reads_the_environments_modules_from_the_read_only_cache(host, tmp_path):
    """The server process's prefix is the cache the runtime compiled, which holds the server's imports
    (none compiled from source); the jail binds the cache root read-only, so no folder of it can be
    written from inside."""
    from auto_research.graph.runtime import _builtin_server_config

    (tmp_path / "toolkit").mkdir()
    server = _builtin_server_config(host, tmp_path / "toolkit", cwd=tmp_path / "run", reach=own_folder(tmp_path / "run"))
    cache = _cache_of(host)
    assert server["env"]["PYTHONPYCACHEPREFIX"] == str(cache) and cache.is_dir()
    argv = [server["command"], *server["args"]]
    assert ("--ro-bind", str(cache.parent), str(cache.parent)) in list(zip(argv, argv[1:], argv[2:]))
    prefix = str(Path(sys.prefix))
    # The server's own imports, as the server reads them: its prefix (from its process), same interpreter.
    imports = f"PYTHONPYCACHEPREFIX={cache} python -v -c 'import mcp.server.fastmcp' 2>&1"
    seen, loaded, compiled, wrote_in, wrote_beside = asyncio.run(_bash(
        server,
        "tr '\\0' '\\n' < /proc/$PPID/environ | grep '^PYTHONPYCACHEPREFIX='",
        f"{imports} | grep -c \"^# code object from '{cache}/\"",
        f"{imports} | grep -c '^# code object from {prefix}/'",
        f"touch {cache}/planted.pyc",
        f"mkdir {cache.parent}/planted",
    ))
    assert seen["stdout"].strip() == f"PYTHONPYCACHEPREFIX={cache}", seen
    assert int(loaded["stdout"]) > 100, loaded  # the stdlib and mcp's stack, from the cache
    assert compiled["stdout"].strip() == "0", f"compiled from the environment's source: {compiled}"
    assert wrote_in["exit_code"] != 0 and "Read-only" in wrote_in["stderr"], wrote_in
    assert wrote_beside["exit_code"] != 0 and "Read-only" in wrote_beside["stderr"], wrote_beside
    assert not (cache / "planted.pyc").exists() and not (cache.parent / "planted").exists()


def test_a_shell_commands_bytecode_persists_for_the_servers_life(host, tmp_path):
    """A command keeps the server's private writable prefix: what one command compiles (a module the
    seed did not cover), the next command of the same server loads, compiling nothing."""
    from auto_research.graph.runtime import _builtin_server_config
    from auto_research.sandbox.builtin_server import COMMAND_PYCACHE

    (tmp_path / "toolkit").mkdir()
    server = _builtin_server_config(host, tmp_path / "toolkit", cwd=tmp_path / "run", reach=own_folder(tmp_path / "run"))
    cache = _cache_of(host)
    module = "wave"  # stdlib, imported by neither the REPL nor the server's stack
    assert not any(cache.rglob(f"{module}.*.pyc")), f"the seed covers {module}; pick another"
    trace = f"python -v -c 'import {module}' 2>&1 | grep '^# code object from .*{module}'"
    prefix, first, second = asyncio.run(_bash(server, "echo $PYTHONPYCACHEPREFIX", trace, trace))
    assert prefix["stdout"].strip() == COMMAND_PYCACHE, prefix
    source = str(Path(sys.prefix))
    assert first["stdout"].strip().startswith(f"# code object from {source}/"), first  # compiled
    assert second["stdout"].strip().startswith(f"# code object from '{COMMAND_PYCACHE}/"), second
    assert not any(cache.rglob(f"{module}.*.pyc")), "a command wrote into the read-only cache"


def test_toolkit_code_never_loads_in_tree_bytecode_and_never_enters_the_cache(host, tmp_path):
    """A planted in-tree ``.pyc`` matching the reviewed source is never read, by the shell or the REPL:
    toolkit code compiles from source in memory, and the write it then attempts into the read-only
    cache is skipped, so the cache never holds a toolkit entry."""
    from auto_research.graph.runtime import _builtin_server_config
    from auto_research.sandbox.persistent import PersistentSandbox

    toolkit = _planted_toolkit(tmp_path)
    server = _builtin_server_config(host, toolkit, cwd=tmp_path / "run", reach=own_folder(tmp_path / "run"))
    (shell,) = asyncio.run(_bash(server, f"python -c 'import {PKG}; print({PKG}.ORIGIN)'"))
    assert shell["exit_code"] == 0 and shell["stdout"].strip() == "src", shell

    async def repl() -> tuple[dict, dict]:
        box = PersistentSandbox(commit_root(toolkit), tmp_path / "worker", environment=host, reach=own_folder(tmp_path / "worker"))
        try:
            return await box.call_tool(PKG, "origin", {}), await box.call_tool(f"{PKG}.where", "prefix", {})
        finally:
            await box.shutdown()

    out, where = asyncio.run(repl())
    assert out.get("exit_code") == 0 and out["stdout"] == "src", out
    cache = _cache_of(host)
    assert where["stdout"] == str(cache), where  # the REPL keeps the read-only cache for its imports
    assert not any(cache.rglob(f"*{PKG}*")), "a toolkit entry entered the cache"
    assert not cache.joinpath(*toolkit.resolve().parts[1:]).exists()


def test_concurrent_first_starts_place_one_folder_and_a_new_state_gets_its_own(host, tmp_path):
    """Two first starts of one fingerprint at once: one folder, no staging left behind; a changed
    environment (its activation) is a new fingerprint, so a new folder."""
    from auto_research.env import runtime_data_dir
    from auto_research.sandbox.envs import bytecode_cache

    root = runtime_data_dir() / "pycache"
    results: list[Path | None] = [None, None]

    def first(i: int) -> None:
        results[i] = bytecode_cache(host, root)

    threads = [threading.Thread(target=first, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results[0] is not None and results[0] == results[1] == _cache_of(host)
    assert [p.name for p in root.iterdir()] == [results[0].name], "a staging folder was left behind"
    assert all(re.fullmatch(r".*\.cpython-\d+\.pyc", p.name) for p in results[0].rglob("*") if p.is_file())

    host.activate.write_text("export AR_TEST_ACTIVE=2\n")
    changed = bytecode_cache(host, root)
    assert changed is not None and changed != results[0] and changed.is_dir()

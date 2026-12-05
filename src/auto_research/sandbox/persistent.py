"""Persistent REPL subprocess sandbox for one analyst worker."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import os
import signal
import sys
import textwrap
import time
from collections.abc import Mapping
from pathlib import Path

from typing import Any

from auto_research.sandbox.runner import (
    STORE_ENV_VARIABLE,
    builtin_function_source,
    keyed_env,
    private_folders,
    write_store_env,
)


def _descendant_pids(pid: int) -> list[int]:
    """Every descendant of ``pid``, breadth-first (nearest child first).

    Reads ``/proc/<pid>/task/*/children``, the kernel's own child list — no dependency, and it
    sees a child regardless of which thread spawned it. Returns an empty list wherever ``/proc``
    is unavailable or a pid has already exited, so a caller can always kill what it found and
    treat the rest as gone.
    """
    found: list[int] = []
    queue = [pid]
    while queue:
        current = queue.pop(0)
        for task in Path(f"/proc/{current}/task").glob("*/children"):
            try:
                kids = [int(p) for p in task.read_text().split()]
            except (OSError, ValueError):
                continue
            for kid in kids:
                if kid not in found:
                    found.append(kid)
                    queue.append(kid)
    return found

def repl_payload(result):
    """The protocol payload for one tool return: a dict as-is, anything else as its ``stdout``.

    Defined once, as real code, and spliced into both the REPL below and the gate's return-check
    recorder (``gate._RETURNS_RECORDER``), so the gate transmits a return exactly as the REPL does.
    Stdlib-only for that reason: it runs in the analysis interpreter.
    """
    if isinstance(result, dict):
        payload = dict(result)
    else:
        payload = {"stdout": str(result)}
    payload.setdefault("exit_code", 0)
    return payload


# REPL script executed inside the persistent subprocess.
#
# Protocol integrity: tools (XSPEC, ixpeobssim) write large amounts of console
# output to stdout/stderr — including C-level writes that bypass sys.stdout.
# That output must never reach the JSON-line protocol stream, or one noisy call
# corrupts the parser and kills the sandbox.  We therefore (1) keep a private
# copy of the original stdout fd for protocol responses only, and (2) redirect
# fd 1/2 to a capture file at the OS level for the duration of each tool call.
# First statement: `python -c` puts the working folder first on sys.path, so a package written into
# the workdir would shadow the toolkit one and its results be stamped as toolkit evidence. Removed
# here rather than with `-P`, which only Python 3.11+ accepts (a 3.9 pipeline environment's REPL
# died at launch on it, B5 live cell 2026-10-07); `sys` is built in, so nothing can shadow it.
#: Prepended to a ``python -c`` program in place of ``-P`` (shared with the shell server).
SAFE_PATH_PRELUDE = "import sys as _sys\n_sys.path[:] = [_p for _p in _sys.path if _p not in ('', '.')]\n"
_REPL_SCRIPT = SAFE_PATH_PRELUDE + \
    inspect.getsource(repl_payload) + "\n" + builtin_function_source("private_folders") + textwrap.dedent("""
    import sys, os, json, importlib, traceback, tempfile

    def _coerce(v):
        \"\"\"Back-compat guard for argument values.

        Native function calling delivers correctly-typed arguments, so values
        pass through untouched. Only a string that is clearly a JSON container
        ('{' or '[') is parsed — a legacy/edge path. Scalar strings are left as
        strings so a value like '123', 'true', or a title is never mis-coerced.
        \"\"\"
        if not isinstance(v, str):
            return v
        s = v.strip()
        if s[:1] in ('{', '['):
            try:
                return json.loads(s)
            except (json.JSONDecodeError, ValueError):
                return v
        return v

    #: The stamp the runtime gives this REPL's receipts: only the runtime's value stands (an
    #: activation or the boot file never supplies it), and an unknown one is absent.
    _STAMP_NAMES = ("AR_TOOLKIT_COMMIT", "AR_ENV_FINGERPRINT")

    def _load_store_env():
        \"\"\"The unit's store credentials and stamp, from the file AR_STORE_ENV names in this REPL's
        own home (written by ``PersistentSandbox.start``), into this process's environment, then
        the file removed: they reach the tools this REPL runs, and nothing else. Absent: none.\"\"\"
        for _name in _STAMP_NAMES:
            os.environ.pop(_name, None)
        _path = os.environ.pop("AR_STORE_ENV", "")
        if not _path:
            return {}
        try:
            with open(_path, "r", encoding="utf-8") as _f:
                _values = json.load(_f)
            os.environ.update(_values)
            return _values
        finally:
            try:
                os.unlink(_path)
            except OSError:
                pass

    _loaded = _load_store_env()

    def _run_boot():
        \"\"\"Exec the environment's boot file (``boot.py``) at subprocess boot (best-effort).

        Path comes from AR_BOOT_PY (the environment's boot file); empty/absent ⇒ bare REPL.
        A failure is swallowed so a missing optional model never kills the REPL — the
        environment's definition owns what its session setup does.\"\"\"
        _init = os.environ.get("AR_BOOT_PY", "").strip()
        if not _init:
            return
        try:
            with open(_init, "r") as _f:
                _src = _f.read()
            exec(compile(_src, _init, "exec"), {"__name__": "__boot__"})
        except Exception:
            pass

    # The boot file's own output (an XSPEC banner flushed at C level) goes to stderr: fd 1 is the
    # protocol stream once the loop starts.
    _s1 = os.dup(1)
    os.dup2(2, 1)
    try:
        _run_boot()
    finally:
        try:
            sys.stdout.flush()
        except Exception:
            pass
        os.dup2(_s1, 1)
        os.close(_s1)
        for _name in _STAMP_NAMES:  # the runtime's stamp again, whatever the boot file set
            if _name in _loaded:
                os.environ[_name] = _loaded[_name]
            else:
                os.environ.pop(_name, None)

    # Private duplicate of the real stdout — used ONLY for JSON protocol lines.
    _proto = os.fdopen(os.dup(1), "w")
    # Booted: the one line `PersistentSandbox.start` waits for (a REPL that dies before it never ran).
    _proto.write(json.dumps({"ready": True}) + "\\n")
    _proto.flush()

    while True:
        line = sys.stdin.readline()
        if not line:
            break
        try:
            cmd = json.loads(line)
        except Exception:
            break
        if cmd.get("action") == "shutdown":
            break
        # Redirect fd 1/2 to a capture file so tool/C-level console output
        # cannot pollute the protocol stream.
        _cap = tempfile.TemporaryFile(mode="w+")
        _s1, _s2 = os.dup(1), os.dup(2)
        os.dup2(_cap.fileno(), 1)
        os.dup2(_cap.fileno(), 2)
        # This call's own, empty private folders (G4): no call inherits another's learned values;
        # the REPL's own come back after it.
        _made, _before = [], {}
        try:
            _env, _made = private_folders(os.environ)
            _before = {_k: os.environ.get(_k) for _k in _env if os.environ.get(_k) != _env[_k]}
            os.environ.update(_env)
            mod = importlib.import_module(cmd["module"])
            fn = getattr(mod, cmd["fn"])
            args = {k: _coerce(v) for k, v in cmd.get("args", {}).items()}
            result = fn(**args)
            payload = repl_payload(result)
        except Exception:
            payload = {
                "exit_code": 1,
                "stderr": traceback.format_exc(),
                "stdout": "",
            }
        finally:
            os.environ.update(_before)
            import shutil
            for _folder in _made:
                shutil.rmtree(_folder, ignore_errors=True)
            try:
                sys.stdout.flush()
                sys.stderr.flush()
            except Exception:
                pass
            os.dup2(_s1, 1)
            os.dup2(_s2, 2)
            os.close(_s1)
            os.close(_s2)
            try:
                _cap.seek(0)
                _console = _cap.read()
            except Exception:
                _console = ""
            _cap.close()
        # Attach a truncated tail of captured console output for diagnosis.
        if _console:
            payload.setdefault("console_tail", _console[-8000:])
        # A return that is not JSON fails its own call like any tool error; unguarded, the
        # exception ended this loop and took the worker's sandbox with it (2026-09-25).
        try:
            _line = json.dumps(payload)
        except Exception as _exc:
            _line = json.dumps({
                "exit_code": 1,
                "stdout": "",
                "stderr": (f"the tool returned a value that is not JSON ({type(_exc).__name__}: "
                           f"{_exc}). Return plain JSON types: float()/int() for numpy scalars, "
                           ".tolist() for arrays, str() for paths."),
            })
        _proto.write(_line + "\\n")
        _proto.flush()
""").strip()


#: Largest tool return (one JSON line) the REPL protocol reads, in bytes.
_PROTOCOL_LINE_LIMIT = 256 * 1024 * 1024


class _EnvironmentRestartFailed(Exception):
    """A restart the environment check started failed; returned as the call's error."""


class ReplStartFailed(RuntimeError):
    """A unit's toolkit REPL that never ran could not start (main's ruling on row T1's F5, 2026-12-04):
    raised out of the turn, never an ``is_error`` the model retries, so it is the turn's recorded
    failure (the default toolkit's at the unit's first turn, ``Unit._start_processes``; another
    toolkit's at its first call, a fault of the call's executor, ``HarnessFault``); kept for the unit,
    as a shell that failed to start is (:meth:`PersistentSandbox.start_for_unit`)."""


class PersistentSandbox:
    """Persistent REPL subprocess of one unit, on one toolkit.

    XSPEC session state (loaded spectra, fitted models, plots) survives across
    all debate rounds and rework cycles within one research run.  The subprocess
    is started once via ``start()`` and torn down via ``shutdown()``.

    If the subprocess exits unexpectedly or times out, ``call_tool()`` returns
    the non-zero result for that call and starts a fresh REPL for subsequent
    calls. The replacement process has a clean XSPEC session.

    A unit naming several toolkits (row T1, module unit_repl) holds one REPL per (toolkit,
    environment): this one runs its default toolkit (``toolkit``) in its default environment, its pool
    that toolkit in the other environments a call is routed to, and ``other_toolkits`` holds the REPL
    of each other toolkit it names (a ``PersistentSandbox`` on that toolkit's checkout, in its default
    environment, with a pool of its own), started at that toolkit's first call. Each imports its own
    toolkit only, at its own pinned commit, and hands its tools that commit (``AR_TOOLKIT_COMMIT``).
    """

    def __init__(
        self,
        toolkit_root: Path | str,
        workdir: Path | str,
        *,
        environment: Any,
        default_timeout_s: int = 300,
        mcp_client: Any | None = None,
        environments: Any | None = None,
        label: str = "repl",
        store_env: dict[str, str] | None = None,
        reach: Any,
        tmp: Path | str | None = None,
        view_owner: str | None = None,
        toolkit: str | None = None,
        other_toolkits: Mapping[str, "PersistentSandbox"] | None = None,
    ) -> None:
        self._toolkit_root = Path(toolkit_root)
        #: The name of the toolkit this REPL runs (``None``: one unnamed toolkit, a caller outside a unit).
        self.toolkit = toolkit
        #: The REPL of each other toolkit its unit names, by name (row T1): a call of that toolkit's tool
        #: runs there (``call_tool(toolkit=)``); each is started at its first call and closed with this one.
        self.other_toolkits: dict[str, PersistentSandbox] = dict(other_toolkits or {})
        #: The toolkit commit this REPL reads (row K7, the pinned view): taken from the checkout's HEAD
        #: at its first start, kept across every restart (a failure, a timeout, an environment change)
        #: and moved only by :meth:`move_to` (a fresh turn of its unit, or its own commit landing).
        self.pinned_commit: str | None = None
        #: Who holds the views this REPL reads (``sandbox.toolkit_view``): the run's id, else this process.
        self._view_owner = view_owner
        #: The unit's reach (``units.Reach``: ``read``, ``write``; required, so no caller gets a jail it
        #: did not name), the roots this REPL's jail binds besides its toolkit and environment.
        self._reach = reach
        #: The unit's private ``/tmp``, shared with its shell and its other REPLs and made fresh by
        #: whoever starts the unit (``units.wiring.unit_tmp``); absent, this REPL's own, fresh at each
        #: start and removed at its shutdown.
        self._unit_tmp = Path(tmp) if tmp is not None else None
        #: The unit's store credentials (``store.keys.Credentials.env``): handed to each REPL start
        #: through a file in its private /tmp, to its pool REPLs too; never logged or shown.
        self._store_env = dict(store_env or {})
        self._workdir = Path(workdir)
        #: The software environment this REPL runs in; its fingerprint stamps every receipt.
        self.environment = environment
        #: ``() -> list[Environment]``: what this worker may list and point its shell at, and route a
        #: toolkit call to: the catalogue's environments its reach allows (``Reach.environments``, step 5;
        #: its own environment is always its own).
        self.environments = environments if environments is None or reach.environments == "all" else (
            lambda: [env for env in environments() if reach.allows_environment(env.name)])
        #: The name of the environment this worker's shell (``bash_exec``) runs in when it chose
        #: another with ``use_env``; ``None`` is its own. Kept here, so the choice lasts across rounds.
        self.shell_environment: str | None = None
        self._default_timeout_s = default_timeout_s
        self._proc: asyncio.subprocess.Process | None = None
        self._alive = False
        #: Whether a start of this REPL ever succeeded, and why its unit's start of it failed before it
        #: ever ran (:meth:`start_for_unit`; kept, raised again at every later start for the unit).
        self._ran = False
        self.start_failure: str | None = None
        self.mcp_client = mcp_client
        self._label = label
        #: One REPL per other environment a toolkit call is routed to (env plan B3b), started at
        #: its first call, in the same folder, toolkit and jail policy as this one.
        self._pool: dict[str, PersistentSandbox] = {}
        #: The environment the last ``call_tool`` ran in (this REPL's, or a pool REPL's).
        self.call_environment = self.environment

    def repl_of(self, toolkit: str | None) -> "PersistentSandbox":
        """The REPL running ``toolkit`` (``None`` or this one's name: this one). Raises ``KeyError`` for
        a toolkit its unit does not name."""
        if toolkit is None or toolkit == self.toolkit:
            return self
        return self.other_toolkits[toolkit]

    @property
    def pinned_commits(self) -> dict[str, str | None]:
        """The commit each toolkit's REPL reads, by toolkit name (its default's first)."""
        return {name: repl.pinned_commit for name, repl in ((self.toolkit, self), *self.other_toolkits.items())
                if name is not None}

    @property
    def reach(self) -> Any:
        """The unit's reach this REPL runs over (``units.Reach``)."""
        return self._reach

    @property
    def is_alive(self) -> bool:
        """True while the subprocess is running."""
        if self._proc is None:
            return False
        if self._proc.returncode is not None:
            self._alive = False
        return self._alive

    @property
    def holds_session(self) -> bool:
        """Whether this REPL or a REPL of its pool is running, so a move of its commit clears session
        state (``move_to``: it restarts, its pool closes)."""
        return self.is_alive or any(child.is_alive for child in self._pool.values())

    async def start(self) -> None:
        """Spawn the REPL subprocess.  Idempotent if already running."""
        if self.is_alive:
            return
        self._workdir.mkdir(parents=True, exist_ok=True)
        # Fingerprinted before the activation is sourced: a change in between then costs one
        # spurious restart at the next call, never an undetected one. The lock flag is cleared
        # first, so a start that fails midway never leaves an earlier boot's True behind.
        self.booted_lock_written = False
        self.booted_fingerprint = await asyncio.to_thread(self._current_fingerprint)
        python_exec = str(self.environment.python)
        activation = self.environment.activate
        # Coder-written files: a pipeline environment's activation or boot copy (under the agent
        # conda dir). They run only in the jail, bound as files; the launcher sources a coder-written
        # activation (and a pipeline environment with none) inside it.
        owned: tuple[Path, ...] = ()
        if self.environment.owner == "pipeline":
            from auto_research.env import agent_conda_dir

            agent_dir = agent_conda_dir().resolve()
            owned = tuple(f for f in (activation, self.environment.boot)
                          if f is not None and f.resolve().is_relative_to(agent_dir))
        pipeline = self.environment.owner == "pipeline" and (activation is None or activation in owned)
        if pipeline:
            # A pipeline environment's activation is coder-written: sourced inside the jail by the
            # shared launcher (envs.in_environment), never here (env plan B3b).
            env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp")}
        else:
            if self.environment.activate is None:
                raise ValueError(f"{self.environment.name} has no activation script: a human "
                                 "environment runs here only with one (no fallback to this process's)")
            # A derived environment with no activation of its own runs its human base's, as the
            # analysis REPL does.
            import dataclasses

            base_env = dataclasses.replace(self.environment, owner="human").activation_env()
            existing = base_env.get("PYTHONPATH", "")
            pythonpath = str(self._toolkit_root) + (":" + existing if existing else "")
            env = {**base_env, "PYTHONPATH": pythonpath}
        if self.environment.boot is not None:
            env["AR_BOOT_PY"] = str(self.environment.boot)
        # The OS jail (unconditional, D25): the REPL is where toolkit tools and ``bash_exec`` run.
        # Network as the unit's reach says (on for every shipped definition: acquisition tools download
        # observations). The toolkit is read-only and
        # /tmp private (``jail.unit_policy``, F20 review 2026-10-06).
        from auto_research.sandbox import jail
        from auto_research.sandbox.jail import private_tmp

        env["PYTHONNOUSERSITE"] = "1"  # the jail home persists; a user site there would run at boot
        # The working folder is kept off sys.path by the script's first statement (any Python version;
        # the REPL's own child processes keep their normal path rules).
        if self._unit_tmp is not None:
            # The unit's /tmp: made fresh when the unit started, never at a REPL's (re)start, since
            # its shell and its other REPLs share it.
            self._unit_tmp.mkdir(parents=True, exist_ok=True)
            self._private_tmp = self._unit_tmp
        else:
            # Its own, fresh at every start (incl. a restart after a timeout): nothing the agent left
            # in its /tmp survives into the next launch's mounts.
            import shutil

            shutil.rmtree(private_tmp(self._label, self._workdir), ignore_errors=True)
            self._private_tmp = private_tmp(self._label, self._workdir)
        # This REPL's own home, outside every agent-writable folder (a planted symlink there became a
        # writable bind of its target), checked like the private /tmp. Never shared: the store keys
        # pass through it (below), and its bytecode fallback lives there.
        home = private_tmp(f"{self._label}-home", self._workdir)
        command = [python_exec, "-c", _REPL_SCRIPT]
        readonly: tuple[str, ...] = (
            (str(self.environment.prefix), *(str(f) for f in owned)) if self.environment.owner == "pipeline"
            else tuple(str(f) for f in (self.environment.prefix, activation, self.environment.boot) if f is not None))
        # The environment's own modules, compiled once per fingerprint by the runtime
        # (`envs.bytecode_cache`); the whole cache root read-only.
        from auto_research.env import runtime_data_dir
        from auto_research.sandbox.envs import bytecode_cache

        cache = await asyncio.to_thread(bytecode_cache, self.environment, runtime_data_dir() / "pycache")
        if cache:
            readonly += (str(cache.parent),)
        if pipeline:
            import shlex

            from auto_research.sandbox.envs import in_environment

            script = in_environment(self.environment, f'{shlex.quote(python_exec)} "$@"', self._toolkit_root,
                                    pass_args=True, keep=("AR_BOOT_PY", "PYTHONPYCACHEPREFIX", STORE_ENV_VARIABLE),
                                    quiet=True)
            command = ["/bin/bash", "--noprofile", "--norc", "-c", script, "_", *command[1:]]
        # The commit this start imports the toolkit at (row K7): the pinned one, else the checkout's HEAD
        # now, which it pins. Its receipts stamp it (``call_commit``), and the jail binds that commit's
        # view at the checkout's path, so a landing that moves the checkout changes nothing under it.
        from auto_research.provenance.capture import toolkit_commit
        from auto_research.sandbox.toolkit_view import toolkit_view

        commit = self.pinned_commit or await asyncio.to_thread(toolkit_commit, self._toolkit_root)
        if commit is None:
            # A receipt names the code its tool ran (CLAUDE.md §9.3.3): a REPL whose toolkit commit
            # does not read starts nothing, and its calls fail as a failed start does.
            raise RuntimeError(f"the toolkit's commit at {self._toolkit_root} does not read (git rev-parse "
                               "HEAD), so this REPL's tool calls could name no commit")
        view = await asyncio.to_thread(toolkit_view, self._toolkit_root, commit, owner=self._view_owner)
        self.pinned_commit = self.booted_commit = commit
        # The unit's reach (step 3): what it reads and writes.
        policy = jail.unit_policy(
            kind="repl", read=tuple(map(str, self._reach.read)), write=tuple(map(str, self._reach.write)),
            toolkits=(str(self._toolkit_root),),
            tmp=self._private_tmp, extra_ro=readonly, label=self._label, home=home, network=self._reach.network,
            views={str(self._toolkit_root): view},
        )
        # Its own folder for each declared private variable (F23), in the jail's private /tmp.
        from auto_research.env import private_variables

        # A pipeline environment's launcher puts the kept part back after the activation (alone).
        env, _ = private_folders(env, private_variables(), at="/tmp", create=self._private_tmp, alone=pipeline)
        # Bytecode from the read-only cache, which holds only the environment's own files: the
        # toolkit's `__pycache__` (git-ignored, so never judged) is never read — a planted `.pyc`
        # matching its source cannot replace reviewed code — and toolkit code compiles in memory (a
        # write the read-only folder refuses is skipped by Python). Without a cache, this REPL's
        # private /tmp, as before.
        # Without a cache, its home: never the unit's /tmp, where its shell's commands write.
        env["PYTHONPYCACHEPREFIX"] = str(cache) if cache else f"{jail.JAIL_HOME_AT}/ar-pycache"
        # The environment state this REPL booted on (taken above): a call after it changes
        # restarts it first (env plan B2a); its receipts stamp it only once its lock is on disk.
        self.booted_lock_written = await asyncio.to_thread(self._lock_booted)
        # The unit's store credentials, with the commit this start runs at and the state its receipts
        # stamp (a store write carries both): a file in this REPL's own home, never a
        # command line (the REPL reads and removes it at boot). Every start takes them afresh, so a
        # restart after a commit hands the new commit on.
        # Without keys, the stamp alone (row T1: each REPL hands its tools its own toolkit's commit).
        stamp = self.booted_fingerprint if self.booted_lock_written else None
        keyed = keyed_env(self._store_env, commit=self.booted_commit, fingerprint=stamp)
        if keyed:
            # In this REPL's own home, never the unit's /tmp: its shell and its opener read that one.
            secrets_file = write_store_env(keyed, home)
            env[STORE_ENV_VARIABLE] = f"{jail.JAIL_HOME_AT}/{secrets_file.name}"
        argv, env = jail.command(policy, command, env=env)
        self._proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            cwd=str(self._workdir),
            # One tool return is one protocol line; asyncio's default 64 KB line limit failed every
            # larger return (B5 live cell 2026-10-07: "Separator is found, but chunk is longer than
            # limit").
            limit=_PROTOCOL_LINE_LIMIT,
        )
        try:
            ready = await asyncio.wait_for(self._proc.stdout.readline(), timeout=self._default_timeout_s)
        except asyncio.TimeoutError:
            ready = b""
            said = f"it did not print its ready line within {self._default_timeout_s}s"
        except BaseException:  # a cancelled start leaves no half-booted process
            await asyncio.shield(self._kill_current())
            raise
        else:
            said = ""
        if ready:
            try:
                if json.loads(ready.decode()) != {"ready": True}:
                    raise ValueError
            except ValueError:  # anything else first on stdout is not the REPL's ready line
                said, ready = f"its first output was not the ready line: {ready[:200]!r}", b""
        if not ready:
            said = said or await self._stderr_tail()
            await self._kill_current()
            raise RuntimeError("the REPL's process died before it was ready" + (f": {said}" if said else ""))
        self._alive = self._ran = True  # "has run": only a REPL that printed its ready line

    async def start_for_unit(self) -> None:
        """Start this REPL as its unit's toolkit REPL (row T1: the default toolkit's at the unit's first
        turn, another toolkit's at its first call). A start that fails before this REPL ever ran raises
        :class:`ReplStartFailed`, and the unit keeps that failure: every later call raises it again and
        starts nothing (main's ruling on row T1's F5, 2026-12-04, as a shell that failed to start stays
        failed, CLAUDE.md §9.7). One that ran and died is started again (a failure raises as
        :meth:`start` does); a running one is left as it is."""
        if self.start_failure is not None:
            raise ReplStartFailed(self.start_failure)
        if self.is_alive:
            return
        try:
            await self.start()
        except Exception as exc:  # noqa: BLE001 — every start failure of a REPL that never ran is the unit's
            if self._ran:
                raise
            name = f"the {self.toolkit} REPL" if self.toolkit else "the REPL"
            self.start_failure = f"{name} could not start ({type(exc).__name__}: {exc})"
            raise ReplStartFailed(self.start_failure) from exc

    def _current_fingerprint(self) -> str | None:
        """The environment's fingerprint now, or ``None`` when it cannot be known (unreadable, or
        its activation failed): an unknown state never triggers a restart."""
        try:
            from auto_research.sandbox.envs import _state

            digest, parts = _state(self.environment)
        except Exception:  # noqa: BLE001 — an unreadable env disables the check, never the call
            return None
        return None if "error" in parts.get("activation", {}) else digest

    def _lock_booted(self) -> bool:
        """Write the lock for the state this REPL booted on; True when it is on disk."""
        if self.booted_fingerprint is None:
            return False
        try:
            from auto_research.env import env_lock_dir
            from auto_research.sandbox.envs import fingerprint_and_lock

            return fingerprint_and_lock(self.environment, env_lock_dir()) == self.booted_fingerprint
        except Exception:  # noqa: BLE001 — unstamped receipts, never a REPL that cannot start
            return False

    def take_notice(self) -> str | None:
        """The runtime's notice for the call just made (a restart), handed over once."""
        notice, self._notice = getattr(self, "_notice", None), None
        return notice

    async def _restart_if_environment_changed(self) -> str | None:
        """Restart first when the environment changed since boot; return what the model is told.

        A restart clears whatever the REPL session held (a loaded dataset, a fit), so the call that
        triggered it says so; a restart that fails comes back as that call's error, never as an
        exception out of the tool loop (contained failure).
        """
        if not self.is_alive:
            return None
        booted = getattr(self, "booted_fingerprint", None)
        current = await asyncio.to_thread(self._current_fingerprint)
        if booted is None or current is None or current == booted:
            return None
        try:
            await self._restart_own()
        except Exception as exc:  # noqa: BLE001
            raise _EnvironmentRestartFailed(str(exc)) from exc
        return (f"[environment changed (env:{booted[:12]} -> env:{current[:12]}): the REPL was restarted "
                "and its session state cleared; reload what this step needs]")

    async def restart(self) -> None:
        """Kill any current subprocess and spawn a fresh REPL; the pool's REPLs go and start again at
        their next call (a commit reloads what every one of them imports)."""
        await self._close_pool()
        await self._kill_current()
        await self.start()

    async def move_to(self, commit: str) -> bool:
        """Pin this REPL's toolkit at ``commit`` (row K7): a running REPL restarts on it (the pool's REPLs
        go and start again at their next call, on it too); one not started takes it at its start; the
        other toolkits' REPLs are untouched (move one with ``repl_of(name).move_to``). Returns whether
        the pin moved (an unchanged one restarts nothing)."""
        if commit == self.pinned_commit:
            return False
        self.pinned_commit = commit
        if self.is_alive:
            await self.restart()
        else:
            await self._close_pool()
        return True

    async def _restart_own(self) -> None:
        """This REPL alone, fresh (a failure or an environment change): the pool's sessions stay."""
        await self._kill_current()
        await self.start()

    async def _close_pool(self) -> None:
        pool, self._pool = self._pool, {}
        for child in pool.values():
            await child.shutdown()

    async def _kill_current(self) -> None:
        """Terminate the current subprocess **and its descendants**, if any.

        Killing the REPL alone leaves whatever it shelled out still running — an XSPEC fit, a
        multi-GB HEASARC download — and those children keep writing into the store or the call's folder after the
        caller believes the sandbox is gone. They are killed first (deepest last, so a parent
        cannot spawn more while we work) and then the REPL itself.

        Descendants are collected by walking ``/proc``, deliberately not by ``killpg``: the REPL
        is spawned without ``start_new_session``, so it shares the *backend's* process group and
        a group kill would take the run down with it. That shared group is also what lets an
        external ``kill -9 -<pgid>`` reach the sandboxes when our own cleanup never runs (the §12
        hard-kill fallback), which is why it stays that way.
        """
        proc = self._proc
        if proc is None:
            self._alive = False
            return
        try:
            if proc.returncode is None:
                for child in reversed(_descendant_pids(proc.pid)):
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.kill(child, signal.SIGKILL)
                proc.kill()
                await asyncio.wait_for(proc.wait(), timeout=5)
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._alive = False

    async def abort(self) -> bool:
        """Cancel whatever this sandbox is running right now; return True if it was busy.

        The on-demand form of the timeout path, and deliberately nothing more: killing the REPL
        child ends the in-flight ``readline`` with EOF, so ``call_tool`` returns its ordinary
        non-zero "sandbox subprocess exited unexpectedly" result and the caller gets a real
        result for the call it made — which is what keeps a tool_use/tool_result transcript
        valid. The next ``call_tool`` spawns a fresh REPL at entry, so nothing inherits a dead
        one. This is how a human ``/stop`` stops a 25-minute download instead of waiting it out
        (live 2026-07-29: a hand-killed REPL produced exactly this result, then the loop honored
        the stop).
        """

        was_alive = self.is_alive or any(child.is_alive for child in self._pool.values())
        for child in list(self._pool.values()):
            await child._kill_current()
        await self._kill_current()
        for other in list(self.other_toolkits.values()):
            was_alive = await other.abort() or was_alive
        return was_alive

    async def kill_now(self) -> None:
        """Kill the REPL and its descendants immediately — the human-interrupt path.

        Distinct from :meth:`shutdown`, which first writes a shutdown line and waits up to 5 s for
        a clean exit. An interrupt has no time for a handshake and no interest in one: the point
        is that nothing in the run can still write to disk when the next step (the toolkit-branch
        reset) runs.
        """
        for child in list(self._pool.values()):
            await child._kill_current()
        await self._kill_current()
        for other in list(self.other_toolkits.values()):
            await other.kill_now()

    async def _restart_for_failure(self) -> str:
        """Restart after a tool-call failure; return a suffix on restart failure."""
        try:
            await self._restart_own()
        except Exception as exc:  # noqa: BLE001
            return f"; sandbox restart failed: {exc}"
        return ""

    async def call_tool(
        self,
        module: str,
        fn: str,
        args: dict,
        *,
        timeout_s: int | None = None,
        environment: Any | None = None,
        toolkit: str | None = None,
    ) -> dict:
        """Send one tool call to the persistent subprocess and return the result dict.

        Returns a dict with at minimum ``exit_code``, ``stdout``, and ``stderr``.
        On timeout or subprocess death ``exit_code`` is non-zero and the sandbox
        attempts to spawn a replacement subprocess for subsequent calls.

        ``environment`` (env plan B3b): another environment to run the call in — the tool package's
        tested one, or the caller's choice — on its own REPL from the pool; ``call_environment``,
        ``call_stamp``, ``call_commit`` and the notice then name that REPL's. ``toolkit`` (row T1): the
        toolkit whose tool this is, run in that toolkit's REPL (``other_toolkits``; ``environment``
        ``None`` is that toolkit's default); ``None`` or this one's name: this REPL's.
        """
        if toolkit is not None and toolkit != self.toolkit:
            other = self.other_toolkits.get(toolkit)
            if other is None:
                self.call_environment, self.call_stamp, self.call_commit = self.environment, None, None
                return {"exit_code": 1, "stdout": "",
                        "stderr": f"toolkit {toolkit} is not one this unit runs ({self.toolkit})"}
            in_default = environment is None or environment.name == other.environment.name
            if in_default and (not other._ran or other.start_failure is not None):
                # Its first start, as the default's at the unit's first turn: a failure is the turn's
                # (ReplStartFailed raised out of the call), kept for the unit (T1-F5). A call routed to
                # another environment runs in that toolkit's pool alone and starts nothing else.
                await other.start_for_unit()
            result = await other.call_tool(module, fn, args, timeout_s=timeout_s, environment=environment)
            self._notice = other.take_notice()
            self.call_environment, self.call_stamp, self.call_commit = (
                other.call_environment, other.call_stamp, other.call_commit)
            return result
        if environment is not None and environment.name != self.environment.name:
            child = self._pool.get(environment.name)
            if child is not None and child.environment != environment:  # rebuilt: a fresh record
                await child.shutdown()
                child = None
            if child is None:
                child = PersistentSandbox(
                    self._toolkit_root, self._workdir, environment=environment,
                    default_timeout_s=self._default_timeout_s,
                    label=f"{self._label}-{environment.name}", store_env=self._store_env,
                    reach=self._reach, tmp=self._unit_tmp, view_owner=self._view_owner,
                )
                self._pool[environment.name] = child
            # The pool reads the toolkit at this REPL's commit, never a later HEAD (row K7).
            if self.pinned_commit is None:
                from auto_research.provenance.capture import toolkit_commit

                self.pinned_commit = await asyncio.to_thread(toolkit_commit, self._toolkit_root)
            child.pinned_commit = self.pinned_commit
            self.call_environment = child.environment
            result = await child.call_tool(module, fn, args, timeout_s=timeout_s)
            self._notice = child.take_notice()
            self.call_stamp = child.call_stamp
            self.call_commit = child.call_commit
            return result
        self.call_environment = self.environment
        self.call_stamp = None
        self.call_commit = None
        if not self.is_alive:
            # Started before the stamp is taken: a first call (a pool REPL's, or after a restart)
            # names the state it runs in like every other.
            try:
                await self.start()
            except Exception as exc:  # noqa: BLE001
                return {"exit_code": 1, "stderr": f"sandbox start failed: {exc}", "stdout": ""}
        try:
            notice = await self._restart_if_environment_changed()
        except _EnvironmentRestartFailed as exc:
            return {"exit_code": 1, "stdout": "",
                    "stderr": f"the environment changed and the REPL could not restart in it: {exc}"}
        # Out of band, never in the result dict: a tool's own return is not where runtime text
        # comes from (a tool returning a key of that name must not write into the header).
        self._notice = notice
        # The state this call runs in, fixed before it runs: a timeout or crash restarts the REPL
        # inside `_call`, and the receipt must still name the state the call actually ran in.
        self.call_stamp = self.booted_fingerprint if getattr(self, "booted_lock_written", False) else None
        self.call_commit = getattr(self, "booted_commit", None)
        return await self._call(module, fn, args, timeout_s=timeout_s)

    async def _call(self, module: str, fn: str, args: dict, *, timeout_s: int | None) -> dict:
        if not self.is_alive:
            try:
                await self.start()
            except Exception as exc:  # noqa: BLE001
                return {"exit_code": 1, "stderr": f"sandbox restart failed: {exc}", "stdout": ""}
        timed = timeout_s if timeout_s is not None else self._default_timeout_s
        cmd = json.dumps({"module": module, "fn": fn, "args": args}) + "\n"
        assert self._proc is not None
        try:
            self._proc.stdin.write(cmd.encode())
            await self._proc.stdin.drain()
            line = await asyncio.wait_for(
                self._proc.stdout.readline(),
                timeout=timed,
            )
            if not line:
                said = await self._stderr_tail()
                restart_error = await self._restart_for_failure()
                return {
                    "exit_code": 1,
                    "stderr": "sandbox subprocess exited unexpectedly" + (f": {said}" if said else "") + restart_error,
                    "stdout": "",
                }
            return json.loads(line.decode())
        except asyncio.CancelledError:
            # The call was abandoned (its turn cancelled: a parent's stop of a subtree cancels the answer turn
            # of a unit outside it, which lives on). The REPL may still write this call's result line, which
            # the next call would read as its own: it is killed, and the next call starts a fresh REPL.
            await asyncio.shield(self._kill_current())
            raise
        except asyncio.TimeoutError:
            restart_error = await self._restart_for_failure()
            return {"exit_code": 124, "stderr": f"Timed out after {timed}s{restart_error}", "stdout": ""}
        except Exception as exc:  # noqa: BLE001
            restart_error = await self._restart_for_failure()
            return {"exit_code": 1, "stderr": str(exc) + restart_error, "stdout": ""}

    async def _stderr_tail(self, limit: int = 1200) -> str:
        """What a REPL that ended wrote to stderr (an activation that did not finish says so there)."""
        proc = self._proc
        if proc is None or proc.stderr is None:
            return ""
        data = b""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 2
        try:
            while (left := deadline - loop.time()) > 0:
                chunk = await asyncio.wait_for(proc.stderr.read(64 * 1024), timeout=left)
                if not chunk:
                    break
                data = (data + chunk)[-64 * 1024:]  # the newest: the cause comes last
        except Exception:  # noqa: BLE001 — the tail is a courtesy; the call's error stands without it
            pass
        return data.decode("utf-8", "replace").strip()[-limit:]

    async def call_mcp_tool(
        self,
        kind: str,
        args: dict,
        *,
        timeout_s: int | None = None,
    ) -> dict:
        """Forward a tool call to the attached MCPToolClient.

        Returns an error dict if no MCP client is configured.
        """
        if self.mcp_client is None:
            return {"exit_code": 127, "stderr": "no MCP client configured", "stdout": ""}
        return await self.mcp_client.call_tool(kind, args)

    async def shutdown(self) -> None:
        """Gracefully stop the subprocess (its pool's and the other toolkits' REPLs too); kill if it
        does not exit within 5 s."""
        await self._close_pool()
        for other in list(self.other_toolkits.values()):
            await other.shutdown()
        if self._proc is None:
            return
        try:
            if self._proc.returncode is None:
                self._proc.stdin.write(
                    (json.dumps({"action": "shutdown"}) + "\n").encode()
                )
                await self._proc.stdin.drain()
                await asyncio.wait_for(self._proc.wait(), timeout=5)
        except Exception:  # noqa: BLE001
            pass
        finally:
            if self._proc.returncode is None:
                self._proc.kill()
                await self._proc.communicate()
            self._alive = False
            tmp = getattr(self, "_private_tmp", None)
            if tmp is not None and self._unit_tmp is None:  # the unit's /tmp is its starter's to remove
                import shutil

                shutil.rmtree(tmp, ignore_errors=True)  # the REPL's private /tmp dies with it

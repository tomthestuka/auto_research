"""A unit instance's wiring, for any orchestrator (Phase 3 step 5, row W1; ruling 2026-11-22).

An MTA unit is any agent harness inside the MTA membrane, usable under any orchestrator. This module
sets one unit instance up from its definition (its seat's file once the run wrote it) and what its
run gives every unit (:class:`RunContext`): :func:`wire_unit`. Everything it decides comes from the
definition's fields (``execution``, ``tool_sets``, ``reach``, ``toolkits``), never from a role's
name, so a starting seat and a spawned instance of any definition are wired the same way. The
pipeline's run path (``graph.runtime.wire_seats``) is one client of it.

What a unit needs and the pipeline does not own lives here too: its processes
(:class:`UnitProcesses`: its shell, its opener, its ``/tmp``; :func:`unit_tmp`, :func:`unit_reach`,
:func:`unit_opener`), its store keys (:func:`issue_unit_keys`), its definition and seat file
(:func:`bind_definition`, :func:`run_on_seat`) and the quick channel (:func:`channel_router`, :func:`join_channel`, :func:`attach_channel`).

Imports: nothing of ``auto_research.graph`` (an import-boundary test
pins it); the heavier modules are imported where they are used.
"""

from __future__ import annotations

import asyncio
import functools
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from auto_research.sandbox.workspace import agent_dir, create_run_workspace, run_dir

#: The runtime's own reconciler login to a store (``graph.runtime.start_run_stores`` issues it).
RECONCILER_UNIT = "reconciler"

def environment_binds(reach: Any, environment: Any, catalogue: Any) -> list[Path]:
    """The folders of the environments other than ``environment`` (the process's own) that a unit's
    shell or agent process binds read-only, so its shell may switch to one (``use_env``): for a reach
    naming every environment (``all``), the pipeline's whole build folders, made if missing and bound
    even when empty, so one built later in the run is visible too; for a reach naming some (step 5,
    G1), each of those ``catalogue`` (``() -> list[Environment]``) lists at the start (its prefix,
    activation and boot file), so no other one's activation can be sourced."""
    from auto_research.env import agent_conda_dir

    if reach.environments == "all":
        built = [agent_conda_dir() / "envs", agent_conda_dir() / "activation"]
        for folder in built:
            folder.mkdir(parents=True, exist_ok=True)
        return built
    return [Path(f) for other in (catalogue() if catalogue is not None else ())
            if other.name != environment.name and reach.allows_environment(other.name)
            for f in (other.prefix, other.activate, other.boot) if f is not None]


def _builtin_server_config(
    environment: Any,
    toolkit_root: Path,
    cwd: Path | None = None,
    probe: str | None = None,
    *,
    reach: Any,
    tmp: Path | None = None,
    catalogue: Any = None,
    extra_ro: Sequence[str] = (),
    extra_env: Mapping[str, str] | None = None,
) -> dict:
    """Build the default builtin-MCP-server config dict: one unit's shell (step 3, L1c).

    ``reach`` (``units.Reach``, required: no caller gets a jail it did not name) is what the shell
    reads and writes; :func:`wire_unit` passes the executing unit's own, so a shell
    writes its own folder only: it cannot write a peer's, nor rename or replace a folder another
    process binds (a worker folder swapped for a symlink would be bound writable by the next REPL
    start). Its home is its unit's own (keyed by the reach's first written folder, else ``cwd``).
    ``tmp``: the unit's private ``/tmp`` (:func:`unit_tmp`), shared with its REPLs and left for its
    starter to remove; default, the server's own, removed with it.

    ``toolkit_root`` is the unit's default toolkit, the one on the shell's ``PYTHONPATH``; the other
    toolkits it names are in its reach (``units.resolve_reach``), so bound read-only as they stand (row
    T1: navigation; their tools run in their own REPLs).

    The server runs in ``environment`` (the toolkit's default one, ``env.analysis_environment``),
    started as the REPL is: a pipeline environment through the shared launcher
    (``envs.in_environment``: a clean start, its activation sourced inside the jail, its ``bin``
    first on ``PATH`` so a bare ``python`` in ``bash_exec`` is the environment's, the toolkit on
    ``PYTHONPATH``); a human environment from its activation script sourced clean
    (``_source_ini_env``: no credential, conda activation or launching-shell state rides along).
    ``probe`` (the environment's ``env.yaml`` probe) supplies the probe example in ``bash_exec``'s
    description, so no domain string lives in this source. ``extra_ro`` and ``extra_env``: folders
    bound read-only and variables set for this server alone (a co-lead's throwaway CI store: its socket
    folder and its variables, ``units.colead``).

    **The server runs inside the OS jail** (unconditional, D25), with the reach its unit's REPL
    gets (F20). Its source is passed
    with ``-c``, as the REPL's is, so the jail never needs to mount this repository to run it. Its
    bytecode prefix is the environment's read-only cache (``envs.bytecode_cache``, made at the
    first start of the environment's fingerprint), so a start compiles none of its imports.
    """
    import shlex

    from auto_research.sandbox.builtin_server import __file__ as _bs_file
    from auto_research.sandbox.envs import in_environment
    from auto_research.sandbox import jail
    from auto_research.sandbox.jail import jail_home, private_tmp
    from auto_research.env import private_variables
    from auto_research.sandbox.runner import _source_ini_env, private_folders

    builtin_source = Path(_bs_file).read_text(encoding="utf-8")
    python = str(environment.python)
    # -P: no cwd on sys.path, so a module planted in the run folder cannot hijack the server.
    # (3.11+ only; the analysis interpreter is 3.13. The REPL uses SAFE_PATH_PRELUDE instead.)
    command = [python, "-P", "-c", builtin_source]
    pipeline = environment.owner == "pipeline"
    if pipeline:
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp")}
        script = in_environment(environment, f'{shlex.quote(python)} "$@"', toolkit_root, pass_args=True,
                                keep=("AR_ENV_PROBE", "PYTHONPYCACHEPREFIX", *(extra_env or {})), quiet=True)
        command = ["/bin/bash", "--noprofile", "--norc", "-c", script, "_", *command[1:]]
    else:
        if environment.activate is None:
            raise ValueError(f"{environment.name} has no activation script: a human environment runs "
                             "the shell only with one (no fallback to this process's)")
        base_env = _source_ini_env(str(environment.activate))
        existing = base_env.get("PYTHONPATH", "")
        pythonpath = str(toolkit_root) + os.pathsep + str(toolkit_root.parent)
        if existing:
            pythonpath += os.pathsep + existing
        env = {**base_env, "PYTHONPATH": pythonpath}
        env["PATH"] = str(environment.prefix / "bin") + os.pathsep + env.get("PATH", "")
    if probe:
        env["AR_ENV_PROBE"] = probe
    env.update(extra_env or {})

    # A user site-packages under the (persistent) jail home would run code at the next start.
    env["PYTHONNOUSERSITE"] = "1"

    # The unit's policy, as for its REPL: its reach with the toolkit read-only, its private /tmp, the
    # `authoring/` folder of a writable working folder read-only — a resume trusts the base ref
    # recorded there — and network on.
    scratch = Path(cwd) if cwd is not None else jail_home("shell")
    authoring = scratch / "authoring"
    authoring.mkdir(parents=True, exist_ok=True)  # an overlay binds only an existing directory
    writable = [Path(d) for d in reach.write]
    for folder in writable:
        folder.mkdir(parents=True, exist_ok=True)
    own_tmp = tmp is None
    tmp = private_tmp("shell", scratch) if own_tmp else Path(tmp)
    # The other environments `use_env` may point the shell at, read-only. A reach naming every
    # environment (`all`) gets the pipeline's whole build folders, bound even when empty, so one built
    # later in the run is visible too; a reach naming some (step 5, G1) gets only those of
    # `catalogue` (``() -> list[Environment]``, the unit's toolkit's) as they stand at the start, so the
    # shell cannot source another's activation.
    built = environment_binds(reach, environment, catalogue)
    # The environment's prefix, activation and boot file, read-only (a built prefix and the
    # runtime's activation copies lie under the folders above already).
    own = tuple(str(f) for f in (environment.prefix, environment.activate, environment.boot) if f is not None)
    # The environment's own modules, compiled once per fingerprint by the runtime
    # (`envs.bytecode_cache`); the whole cache root read-only, so no folder of it is writable here.
    from auto_research.env import runtime_data_dir
    from auto_research.sandbox.envs import bytecode_cache

    cache = bytecode_cache(environment, runtime_data_dir() / "pycache")
    mine = tuple(str(folder) for folder in writable)
    policy = jail.unit_policy(
        kind="shell", read=tuple(map(str, reach.read)), write=mine, toolkits=(str(toolkit_root),),
        extra_ro=(str(authoring), *(str(folder) for folder in built), *own,
                  *((str(cache.parent),) if cache else ()), *map(str, extra_ro)),
        # Its unit's own home, outside every agent-writable folder (keyed by the unit's folder).
        tmp=tmp, home=private_tmp("shell-home", writable[0] if writable else scratch), label="shell",
        network=reach.network,  # the unit's reach (G1): off where its definition says so
    )
    # Its own folder for each declared private variable (F23), in the jail's private /tmp. In a
    # pipeline environment the launcher puts the kept part back after the activation.
    env, _ = private_folders(env, private_variables(), at="/tmp", create=tmp, alone=pipeline)
    # In-tree `__pycache__` is never read (git ignores it, so nothing judges it): bytecode comes from
    # the read-only cache, which holds only the environment's own files, so toolkit and worktree code
    # compiles in memory (a write the read-only folder refuses is skipped by Python). Without a cache,
    # its own home: never the unit's /tmp, which its REPLs' tools write.
    env["PYTHONPYCACHEPREFIX"] = str(cache) if cache else f"{jail.JAIL_HOME_AT}/ar-pycache"
    argv, env = jail.command(policy, command, env=env)

    return {
        "name": "builtin",
        "command": argv[0],
        "args": argv[1:],
        # Removed by `MCPToolClient.shutdown`, so the server's own private /tmp dies with it (a
        # unit's is its starter's, `UnitProcesses`).
        **({"private_tmp": str(tmp)} if own_tmp else {}),
        "env": env,
        # Pin the server process cwd under the runtime data dir so nothing it does
        # relative to its own cwd can touch either repo (per-call bash_exec still
        # gets its own injected worker cwd; this is the by-construction backstop).
        **({"cwd": str(cwd)} if cwd is not None else {}),
    }



def unit_tmp(run_id: str, instance: str, *, fresh: bool = False) -> Path:
    """The private ``/tmp`` of executing unit ``instance`` of run ``run_id`` (step 3, L1c): one per
    unit, on local disk (``jail.private_tmp``), shared read-write by its REPLs and its shell and
    read-only by its opener; removed by its :class:`UnitProcesses`. ``fresh``: emptied first, as the
    unit starts (never at a REPL's restart)."""
    import shutil

    from auto_research.sandbox.jail import private_tmp

    own = agent_dir(run_id, instance)
    if fresh:
        shutil.rmtree(private_tmp("unit", own), ignore_errors=True)
    return private_tmp("unit", own)


def unit_reach(unit: Any, *, run_id: str, instance: str) -> Any | None:
    """``unit``'s resolved reach for this run (``units.resolve_reach``), the folders the runtime owns
    made first (``units.make_runtime_roots``: a jail binds only a folder that exists when its process
    starts); ``None`` for a seat that is no unit (a duck-typed fake)."""
    from auto_research.units import resolve_reach
    from auto_research.units.reach import make_runtime_roots
    from auto_research.units.unit import Unit

    if not isinstance(unit, Unit):
        return None
    make_runtime_roots(unit.definition, run_id=run_id, instance=instance)
    return resolve_reach(unit.definition, run_id=run_id, instance=instance)


def unit_opener(unit: Any, *, run_id: str, instance: str, tmp: Path | None) -> Any | None:
    """``unit``'s opener (``sandbox.opener.Opener``, unstarted) over its reach, with ``tmp`` (its
    unit's ``/tmp``, :func:`unit_tmp`) or, for a unit with no process writing one (``None``), an empty
    one of its own; set on the unit as ``unit.opener`` unless one is set. ``None`` (nothing set) for a
    unit that reads nothing (the librarian) or a seat that is no unit. It reads only the reach: a path
    the unit's REPL or shell mounts beyond it (an environment's prefix, the bytecode cache) is absent
    to it."""
    from auto_research.sandbox.opener import Opener

    if getattr(unit, "opener", None) is not None:
        return unit.opener
    reach = unit_reach(unit, run_id=run_id, instance=instance)
    if reach is None or not (reach.read or reach.write):
        return None
    opener = Opener.for_unit(read=reach.read, write=reach.write, tmp=tmp, label=f"opener-{instance}")
    unit.opener = opener
    return opener


def _give_opener(unit: Any, opener: Any | None) -> None:
    """Hand ``unit``'s read tools (``unit.tools``, pre-wired ones included) its opener, unless they
    hold one."""
    tools = getattr(unit, "tools", None)
    if opener is not None and tools is not None and getattr(tools, "opener", None) is None:
        try:
            tools.opener = opener
        except (AttributeError, TypeError):  # a duck-typed fake that does not take the field
            pass


class ShellListing:
    """The tools a unit's shell server declares (``list_kinds``/``describe``/``schema``, what
    ``ToolkitRegistry.load_mcp`` reads), as a started server listed them (:func:`shell_listing`)."""

    def __init__(self, client: Any) -> None:
        kinds = client.list_kinds()
        self._descriptions = {kind: client.describe(kind) for kind in kinds}
        self._schemas = {kind: client.schema(kind) for kind in kinds}

    def list_kinds(self) -> list[str]:
        return list(self._descriptions)

    def describe(self, kind: str) -> str:
        return self._descriptions.get(kind, kind)

    def schema(self, kind: str) -> dict:
        return self._schemas.get(kind, {"type": "object", "properties": {}})


#: Each toolkit's shell listing, by (toolkit, interpreter, probe): taken by the launch probe
#: (:func:`check_shell_servers`), read by the wiring (:func:`shell_listing`).
_LISTINGS: dict[tuple[str, str, str], ShellListing] = {}


async def shell_listing(settings: "SandboxSettings", contract: Any, *, fresh: bool = False) -> ShellListing:
    """The tools the shell server of a unit on ``contract`` declares, in ``settings``' environment
    (step 5 R2g, main's ruling 2026-11-23: the real server's listing, never a reconstruction): the
    server started once, jailed as a launch probe (``jail.configured_roots``' read roots, a probe
    folder of its own under the runtime data dir, no network), listed and closed; kept for the
    process by (toolkit, interpreter, probe), so a unit's wiring starts no process. ``fresh``: start
    it again (the launch's check). A server that does not start and list its tools within
    ``shell_start_timeout_s`` (``env.runtime_timeouts``) raises."""
    from auto_research.env import runtime_data_dir, runtime_timeouts
    from auto_research.sandbox.jail import configured_roots
    from auto_research.sandbox.mcp_client import MCPToolClient
    from auto_research.units.reach import Reach

    key = (contract.name, str(settings.environment.python), settings.probe or "")
    if not fresh and key in _LISTINGS:
        return _LISTINGS[key]
    folder = runtime_data_dir() / "probes" / "shell"
    folder.mkdir(parents=True, exist_ok=True)
    read, _write = configured_roots()
    reach = Reach(read=tuple(Path(r) for r in read), write=(folder,), network=False, environments=())
    client = MCPToolClient(servers=[_builtin_server_config(settings.environment, contract.root, cwd=folder,
                                                           probe=settings.probe, reach=reach)])
    try:
        async with asyncio.timeout(runtime_timeouts().shell_start_s):
            await client.start()
        listing = ShellListing(client)
    finally:
        await client.shutdown()
    _LISTINGS[key] = listing
    return listing


async def check_shell_servers() -> None:
    """Preflight (an environment check, step 5 R2g): each declared toolkit's shell server starts in
    its default environment, inside the jail, and lists its tools (:func:`shell_listing`, fresh), so
    an environment a unit's shell cannot start in fails the launch, not a unit's first turn; the
    listing is the one the run's units declare."""
    from auto_research.toolkit_contract import toolkits

    for contract in toolkits():
        settings = SandboxSettings.from_config(None, contract)
        try:
            await shell_listing(settings, contract, fresh=True)
        except Exception as exc:  # noqa: BLE001 — named for the launch
            raise RuntimeError(f"the shell server of {contract.name} did not start in "
                               f"{settings.environment.name}: {exc!r}") from exc


class _Shell:
    """A unit's shell server as its REPL holds it (``PersistentSandbox.mcp_client``): the client,
    built and started by :meth:`UnitProcesses.start` at the unit's first shell-server call (row TT,
    main's ruling: lazy start at first use); every other attribute is the client's once it is built."""

    def __init__(self, processes: "UnitProcesses", instance: str, make: Any) -> None:
        self._processes, self._instance, self._make = processes, instance, make
        self._client: Any = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    async def call_tool(self, kind: str, arguments: dict, **kwargs: Any) -> dict:
        await self._processes.start(self._instance)
        return await self._client.call_tool(kind, arguments, **kwargs)


class UnitProcesses:
    """The run's per-unit processes (step 3, L1c): one shell server per executing unit, its own jail
    over that unit's reach, every unit's driver and opener, and each executing unit's ``/tmp``.
    :func:`wire_unit` adds each unit's (:meth:`add_shell`, :meth:`adopt`); nothing starts then (step
    5 R2g, user ruling Q7: one lazy start for every unit): a shell is built and starts at its unit's
    first shell-server call (:meth:`start`; row TT, main's ruling), an opener at its first read. The run's teardowns close what started
    (:meth:`shutdown`); a parent's stop closes one unit's, its REPL included (:meth:`close`, row S3).

    ``list_kinds``/``describe``/``schema``: the tools the shells declare (each runs the same server),
    as the launch probe listed them (:func:`shell_listing`), for ``ToolkitRegistry.load_mcp``."""

    def __init__(self) -> None:
        self.shells: dict[str, Any] = {}
        self.openers: list[Any] = []
        self.tmps: list[Path] = []
        #: Each seat's driver (``Unit.driver``, step 3 DR3): a runtime session it keeps is a unit
        #: process, closed first (a leaf: the agent itself).
        self.drivers: list[Any] = []
        self._listings: list[ShellListing] = []
        #: Set by :meth:`shutdown`: a start after it raises, never a shell nobody would close.
        self.closed = False
        #: Each started shell's host task, its start and its stop, in start order.
        self._hosts: dict[str, tuple[asyncio.Task, asyncio.Future, asyncio.Event]] = {}
        #: What each unit holds, by instance (:meth:`adopt`): its REPL, driver, opener and ``/tmp``,
        #: what :meth:`close` closes for that unit alone.
        self._owned: dict[str, dict[str, Any]] = {}
        #: The units :meth:`close` closed: a start of their shell raises.
        self._closed: set[str] = set()

    def shell(self, instance: str) -> Any | None:
        return self.shells.get(instance)

    def adopt(self, instance: str, seat: Any, tmp: Path | None = None) -> None:
        """Close the driver and opener ``seat`` (unit ``instance``) holds, and ``tmp`` (an executing
        unit's ``/tmp``), with the rest; its REPL (``seat.sandbox``, which the run closes with its
        sandboxes) is held for :meth:`close` alone."""
        owned = self._owned.setdefault(instance, {})
        opener = getattr(seat, "opener", None)
        if opener is not None:
            owned["opener"] = opener
            if opener not in self.openers:
                self.openers.append(opener)
        driver = getattr(seat, "__dict__", {}).get("_driver")
        if driver is not None:
            owned["driver"] = driver
            if driver not in self.drivers:
                self.drivers.append(driver)
        repl = getattr(seat, "sandbox", None)
        if repl is not None:
            owned["repl"] = repl
        if tmp is not None:
            owned["tmp"] = tmp
            if tmp not in self.tmps:
                self.tmps.append(tmp)

    def add_shell(self, instance: str, make: Any, tmp: Path, listing: ShellListing) -> Any:
        """Hold ``make`` (``() -> sandbox.mcp_client.MCPToolClient``, called at the start, unstarted),
        the shell of executing unit ``instance``, whose ``/tmp`` is ``tmp`` and whose tools ``listing``
        lists; returns the handle its REPL calls through (:class:`_Shell`). It is built and starts at
        :meth:`start`."""
        handle = self.shells[instance] = _Shell(self, instance, make)
        self.tmps += [tmp] if tmp not in self.tmps else []
        self._listings.append(listing)
        return handle

    async def start(self, instance: str) -> None:
        """Start ``instance``'s shell (none: nothing), once; a second caller awaits the first start.
        The server runs in a host task of its own, which closes it at :meth:`shutdown` (an MCP
        client's cancel scope is left by the task that entered it, and a unit's first turn may run in
        any task). A start that failed raises again: a unit whose shell did not start stays without
        one (an agent's crash is not salvaged, user ruling 2026-11-23; its parent may spawn another).
        A start after :meth:`shutdown` raises (``RuntimeError``)."""
        handle = self.shells.get(instance)
        if handle is None:
            return
        host = self._hosts.get(instance)
        if host is None:
            if self.closed or instance in self._closed:
                when = "with the run" if self.closed else "at its stop"
                raise RuntimeError(f"{instance}'s processes were closed {when}; its shell does not start again")
            ready: asyncio.Future = asyncio.get_running_loop().create_future()
            ready.add_done_callback(lambda f: f.cancelled() or f.exception())
            stop = asyncio.Event()
            task = asyncio.create_task(_host_shell(handle, ready, stop), name=f"shell {instance}")
            host = self._hosts[instance] = (task, ready, stop)
        await asyncio.shield(host[1])

    def started(self, instance: str) -> bool:
        """Whether ``instance``'s shell was started (its host task exists)."""
        return instance in self._hosts

    def _first(self) -> Any:
        return self._listings[0]

    def list_kinds(self) -> list[str]:
        return self._first().list_kinds() if self._listings else []

    def describe(self, kind: str) -> str:
        return self._first().describe(kind)

    def schema(self, kind: str) -> dict:
        return self._first().schema(kind)

    async def close(self, instance: str) -> None:
        """Unit ``instance``'s processes alone, as :meth:`shutdown` closes the run's (row S3: a parent's
        stop of a starting seat, whose processes the run holds): its driver first (its runtime sessions,
        the agent itself, so nothing of it calls a tool while the rest closes), then its REPL and the
        REPLs of its pool, its shell (closed by its host task; one still starting is cut), its opener,
        its ``/tmp``; its shell refuses to start again. Every step runs whatever the one before did; the
        first error (a cancel before any other) is raised at the end. Each of its processes is closed
        once: its driver, opener and ``/tmp`` leave the run's lists before anything is awaited, so a
        :meth:`shutdown` starting later finds none of them; when a shutdown is already under way it holds
        them (and the started shells), so this closes the REPL alone, which the run closes with its
        sandboxes. The others' processes are untouched; idempotent."""
        import shutil

        self._closed.add(instance)
        owned = self._owned.pop(instance, {})
        host = self._hosts.pop(instance, None)
        repl = owned.get("repl")
        if self.closed:  # a shutdown under way: every list it iterates is its own
            owned = {"repl": repl} if repl is not None else {}
            host = None
        driver, opener, tmp = owned.get("driver"), owned.get("opener"), owned.get("tmp")
        # Out of the run's lists at once, with nothing awaited, so no later shutdown closes them again.
        self.drivers = [d for d in self.drivers if d is not driver]
        self.openers = [o for o in self.openers if o is not opener]
        self.tmps = [t for t in self.tmps if t != tmp]
        errors: list[BaseException] = []
        for held, step in ((driver, "close"), (repl, "shutdown")):
            if held is None:
                continue
            try:
                await getattr(held, step)()
            except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 — raised after the rest
                errors.append(exc)
        try:
            if host is not None:
                task, ready, stop = host
                stop.set()
                if not ready.done():  # a start still under way (a hung server): cut, closed in its task
                    task.cancel()
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError as exc:
                    if not task.cancelled():  # an outer cancel, not the hung start this close cut
                        errors.append(exc)
                except Exception as exc:  # noqa: BLE001 — raised after the rest
                    errors.append(exc)
        finally:
            try:
                if opener is not None:  # synchronous: a cancel cannot cut it short
                    try:
                        opener.close()
                    except Exception as exc:  # noqa: BLE001 — raised after the rest
                        errors.append(exc)
            finally:
                if tmp is not None:
                    shutil.rmtree(tmp, ignore_errors=True)
        if errors:
            raise next((e for e in errors if isinstance(e, asyncio.CancelledError)), errors[0])

    async def shutdown(self) -> None:
        """Every seat's driver (its runtime sessions, the agents themselves), then every started
        shell, newest first (each closed by its host task), then every opener, then each ``/tmp``.
        Every step runs whatever the one before did: a driver or shell that fails or a cancel (a
        stop's bounded step, an outer cancel) still closes the other shells, every opener and every
        ``/tmp``; the first such error (a cancel before any other) is raised at the end."""
        import shutil

        self.closed = True
        hosts, self._hosts = list(self._hosts.values()), {}
        errors: list[BaseException] = []
        for driver in self.drivers:
            try:
                await driver.close()
            except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 — raised after the rest
                errors.append(exc)
        try:
            for task, ready, stop in hosts:
                stop.set()
                if not ready.done():  # a start still under way (a hung server): cut, closed in its task
                    task.cancel()
            for task, _ready, _stop in reversed(hosts):
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError as exc:
                    if not task.cancelled():  # an outer cancel, not the hung start this shutdown cut
                        errors.append(exc)
                except Exception as exc:  # noqa: BLE001 — raised after the rest
                    errors.append(exc)
        finally:
            try:
                for opener in self.openers:  # synchronous: a cancel cannot cut it short
                    try:
                        opener.close()
                    except Exception as exc:  # noqa: BLE001 — raised after the rest
                        errors.append(exc)
            finally:
                for tmp in self.tmps:
                    shutil.rmtree(tmp, ignore_errors=True)
        if errors:
            raise next((e for e in errors if isinstance(e, asyncio.CancelledError)), errors[0])


async def _host_shell(handle: "_Shell", ready: asyncio.Future, stop: asyncio.Event) -> None:
    """A shell server's life in its own task: its client built (``handle``'s ``make``, in a thread: the
    command's build sources an activation and may seed a bytecode cache) and started (``ready`` answers
    the start), then held until ``stop`` (or a cancel), then closed here; a start that fails is closed
    too (a half-started one); a build that fails, or a start past ``shell_start_timeout_s``, fails, as
    the unit's recorded failure."""
    from auto_research.env import runtime_timeouts

    client = None
    try:
        try:
            client = handle._client = await asyncio.to_thread(handle._make)
            async with asyncio.timeout(runtime_timeouts().shell_start_s):
                await client.start()
        except Exception as exc:  # the unit's failure at its first turn (its caller raises it)
            ready.set_exception(exc)
            return
        except BaseException:
            if not ready.done():
                ready.set_exception(RuntimeError("the shell's start was cancelled"))
            raise
        ready.set_result(None)
        await stop.wait()
    finally:
        if client is not None:
            await client.shutdown()


@dataclass(frozen=True)
class SandboxSettings:
    """Where a worker's REPL and shell come from: its toolkit's default environment.

    One definition per toolkit, because it is resolved from the toolkit contract rather than chosen:
    a caller outside a full run gets the same environment, catalogue and probe the run path gets.
    """

    environment: Any
    """The toolkit's default environment as one object (``auto_research.env.analysis_environment``)."""
    catalogue: Any = None
    """``() -> list[Environment]``: every environment a unit may list and use (``env_catalogue``);
    called when asked, so an environment the pipeline builds mid-run appears."""
    probe: str | None = None
    """The default environment's ``env.yaml`` probe: the example in ``bash_exec``'s description."""

    @classmethod
    def from_config(cls, orch: dict[str, Any] | None = None, contract: Any = None) -> "SandboxSettings":
        """The settings of ``contract``'s units (a ``ToolkitContract``), default the first declared
        toolkit's (what ``prepare_run_environments`` returns)."""
        from functools import partial

        from auto_research.env import analysis_environment, default_definition, env_catalogue

        from auto_research import config_paths

        settings = orch if orch is not None else config_paths.load_orchestration_config()
        return cls(
            environment=analysis_environment(settings, contract),
            catalogue=partial(env_catalogue, settings, contract),
            probe=default_definition(contract).probe or None,
        )


async def issue_unit_keys(
    keys: Any, units: Mapping[str, Any], monitor: Any, *, stores: Sequence[Any],
) -> dict[str, Any]:
    """Each unit's keys to the store its definition names, with the role it names there
    (``reach.stores``), issued into ``keys`` (the run's ``store.keys.RunKeys``): ``units`` maps each
    instance name to its ``UnitDefinition``, ``stores`` are the run's bound stores
    (``store.config`` entries; the run path's ``graph.runtime.bound_stores()``); returns
    ``{instance: Credentials}`` (:func:`wire_unit` hands them to the unit's REPLs and its view of the
    store's records, :func:`store_records`), without the units whose definition names no store. Recorded per unit
    (``store.credentials.issue``: role, principal, key id; never a secret). Empty when the run binds
    no store; raises when it binds stores without the one a definition names (never a silent
    absence: the unit would run without its store)."""
    bound = {s.name: s for s in stores}
    if not bound:
        return {}
    out: dict[str, Any] = {}
    for unit, definition in units.items():
        for name, role in definition.reach.stores:
            store = bound.get(name)
            if store is None:
                raise RuntimeError(f"the run's stores ({', '.join(bound)}) include no store {name!r}, which "
                                   f"{unit}'s definition ({definition.name}) names in reach.stores")
            credentials = await keys.issue(store, unit, role)
            if monitor is not None:
                await monitor.record(
                    "store", "store.credentials.issue", level=3,
                    summary=f"{unit} holds {credentials.role_class} keys to store {store.name}",
                    data={"store": store.name, "unit": unit, "role": credentials.role_class,
                          "principal": credentials.principal, "access_key_id": credentials.access_key_id})
            out[unit] = credentials
    return out


def store_records(credentials: Any, reconciler: Any | None = None) -> Any:
    """The unit's view of the store's records (``store.records.StoreRecords``, S5) for its tool
    calls: its keys named by principal and run, its writable area the store's buckets when it is a
    producer, none when a reader; ``reconciler``: the runtime's own reconciler login to that store
    (:func:`run_reconciler`), through which the view reads the catalog and stamps flags; a producer's
    own login gives up, at each call's close, the claims the call left held."""
    from auto_research.store.records import StoreRecords, writable_area

    producer = credentials if credentials.role_class == "producer" else None
    writable = writable_area([credentials.store]) if producer is not None else ()
    return StoreRecords(agent=credentials.principal, run=credentials.run, writable=writable,
                        reconciler=reconciler, producer=producer)


def run_reconciler(keys: Any, store: str) -> Any | None:
    """The runtime's reconciler login to ``store`` that ``graph.runtime.start_run_stores`` issued into
    ``keys`` (a ``store.keys.RunKeys``), or None."""
    return next((c for c in keys.held() if c.unit == RECONCILER_UNIT and c.store == store), None)


# ── the definition and the seat's file ─────────────────────────────────────────────────────


def bind_definition(unit: Any) -> None:
    """Load ``unit``'s definition now (``units.unit.Unit.definition``: its seat's file once its
    run wrote one) and build its driver (``Unit.driver``, step 3 DR3: its member's runtime), so a
    definition that does not load or a runtime the unit cannot run on fails as the unit is wired,
    never at its first turn. A duck-typed fake that is no unit is left alone."""
    from auto_research.units.unit import Unit

    if isinstance(unit, Unit):
        unit.definition  # noqa: B018 — loading it is the point; a DefinitionError raises here
        unit.driver  # noqa: B018 — likewise: a runtime with no adapter raises here


def run_on_seat(unit: Any, seat: Any) -> None:
    """``unit`` runs from its seat's file (``units.seats.Seat``, CLAUDE.md §9.4): the seat and its
    definition set on it, and, when the file names another model or prompt than the definition the
    unit was built on, that model (``models.resolve``: a role's first member, §6, or the member a
    ``<role>/<member>`` names, row 6a M) and that prompt file; its prompt is rebuilt
    too when its runtime or the tools its runtime note names change (another member's ``harness:``,
    other tool sets, a coding pipeline granted or withdrawn: its guidance, row K4; ``spawn`` granted or
    withdrawn: its channel text, ``units.spawn.channel_tools``)."""
    from auto_research.models import resolve
    from auto_research.units.runtime import runtime_name
    from auto_research.units.spawn import channel_tools

    built = unit.definition
    before = (built.prompt, runtime_name(unit), built.tool_sets, built.execution, built.author_toolkit,
              channel_tools(built))
    unit.seat, unit.definition = seat, seat.definition
    if seat.definition.model != built.model:
        unit.model = resolve(seat.definition.model).handles[0]
    # The prompt follows its file, its runtime note the runtime and the tools the unit holds, and its
    # channel text the channel tools its grant gives.
    if (seat.definition.prompt, runtime_name(unit), seat.definition.tool_sets,
            seat.definition.execution, seat.definition.author_toolkit, channel_tools(seat.definition)) != before:
        unit.prompt = unit._default_prompt()


# ── the quick channel ──────────────────────────────────────────────────


def channel_router(
    *,
    run_id: str,
    run_control: Any,
    human_handler: Any = None,
    monitor: Any = None,
    orch: Mapping[str, Any] | None = None,
) -> Any:
    """The run's quick channel (E12, ``hitl.router.SeatRouter``): its stop channel, the human when
    ``human_handler`` is wired, the run's receipt store, and the seat-to-seat mirror as ``orch``
    (default the configured ``orchestration.yaml``) says (``channel_mirror``)."""
    from auto_research import config_paths
    from auto_research.hitl.router import SeatRouter
    from auto_research.provenance import ReceiptStore

    settings = orch if orch is not None else config_paths.load_orchestration_config()
    return SeatRouter(
        run_control, human_handler, monitor=monitor,
        mirror=bool(settings.get("channel_mirror", True)),
        store=ReceiptStore.for_run(run_dir(run_id)),
    )


def join_channel(seat: Any, router: Any, run_control: Any) -> None:
    """Put ``seat`` on ``router`` under its ``agent_key`` (its address), with the run's stop channel
    when it holds none; a seat without a key is skipped. Only units join: the co-lead and the status
    monitor never do, so no seat can reach them."""
    key = getattr(seat, "agent_key", None)
    if not key:
        return
    try:
        seat.channel = router
        if getattr(seat, "run_control", None) is None:
            seat.run_control = run_control
        router.register(key, seat)
    except Exception:  # noqa: BLE001 — duck-typed fakes may not accept it
        pass


def attach_channel(
    seats: Sequence[Any],
    *,
    run_id: str,
    run_control: Any,
    human_handler: Any = None,
    monitor: Any = None,
) -> Any:
    """Put ``seats`` on one new quick channel (:func:`channel_router`, :func:`join_channel`) and
    return its ``SeatRouter``: every seat passed can text every other and, when ``human_handler``
    is wired, the human."""
    router = channel_router(run_id=run_id, run_control=run_control, human_handler=human_handler,
                            monitor=monitor)
    for seat in seats:
        join_channel(seat, router, run_control)
    return router


# ── one unit instance, wired ───────────────────────────────────────────────────────────────


@dataclass
class RunContext:
    """What one run gives every unit instance it wires (:func:`wire_unit`), from any orchestrator.

    ``processes`` collects the units' processes (closed by the caller, leaf to root); ``keys`` (a
    ``store.keys.RunKeys``) issues each unit's store logins against ``stores``, the run's bound
    stores; ``orch`` is the run's configuration (default the configured ``orchestration.yaml``);
    ``sandbox_settings`` the first declared toolkit's prepared settings
    (``graph.runtime.prepare_run_environments``), another toolkit's built from ``orch``;
    ``retrieval`` and ``web_source`` the units' paper knowledge base and web source (default
    ``SqliteRetrievalBackend()`` and ``WebSource()``, built by the tools that read them); ``router``
    the quick channel each unit joins.
    ``registries`` (one per executing unit, by instance: each reads its toolkit at the commit its
    unit's REPL pins, row K7) and ``sandboxes`` (each executing unit's REPL, which the caller starts
    and closes) are filled as units are wired.
    ``run_table`` is the run's instance table (``units.run.Run``): a holder's coding pipeline draws
    from its toolkit's queue there and records its groups in it (row K5); ``None`` leaves each
    holder its own pool."""

    run_id: str
    monitor: Any = None
    run_control: Any = None
    processes: UnitProcesses = field(default_factory=UnitProcesses)
    keys: Any = None
    stores: Sequence[Any] = ()
    orch: Mapping[str, Any] | None = None
    sandbox_settings: SandboxSettings | None = None
    retrieval: Any = None
    web_source: Any = None
    router: Any = None
    registries: dict[str, Any] = field(default_factory=dict)
    sandboxes: list[Any] = field(default_factory=list)
    run_table: Any = None
    _settings: dict[str, SandboxSettings] = field(default_factory=dict, repr=False)

    def config(self) -> Mapping[str, Any]:
        """The run's configuration: ``orch``, else the configured ``orchestration.yaml``."""
        from auto_research import config_paths

        return self.orch if self.orch is not None else config_paths.load_orchestration_config()

    def settings_for(self, contract: Any) -> SandboxSettings:
        """Where a unit's REPLs of ``contract`` (a ``ToolkitContract``) run by default, and its shell when
        that toolkit is the unit's default (row T1): the prepared ``sandbox_settings`` for the first
        declared toolkit, another's from the configuration, built once per toolkit."""
        from auto_research.toolkit_contract import toolkit

        if contract.name not in self._settings:
            given = self.sandbox_settings if contract.name == toolkit().name else None
            self._settings[contract.name] = given or SandboxSettings.from_config(dict(self.config()), contract)
        return self._settings[contract.name]


def _attach_monitor(target: Any, monitor: Any) -> None:
    if monitor is not None and hasattr(target, "monitor") and getattr(target, "monitor", None) is None:
        try:
            target.monitor = monitor
        except Exception:  # noqa: BLE001 — duck-typed fakes may not accept it
            pass


def _identify(unit: Any, instance: str, run: RunContext) -> None:
    """``unit``'s identity in its run, best-effort for a duck-typed fake: its key (``instance``, its
    address and ledger actor), its work folder and the run's ONE receipt store (each kept when set),
    the run's stop channel and its monitor (kept when set)."""
    from auto_research.provenance import ReceiptStore

    fields = (("agent_key", instance, False), ("report_dir", agent_dir(run.run_id, instance), True),
              ("receipts", ReceiptStore.for_run(run_dir(run.run_id)), True), ("run_control", run.run_control, False))
    for name, value, kept in fields:
        if value is None or (kept and getattr(unit, name, None) is not None):
            continue
        try:
            setattr(unit, name, value)
        except Exception:  # noqa: BLE001 — duck-typed fakes may not accept it
            pass
    _attach_monitor(unit, run.monitor)


def _union_catalogue(catalogues: Sequence[Any]) -> Any:
    """``() -> list[Environment]``: every environment the ``catalogues`` (each ``SandboxSettings.catalogue``,
    one per toolkit a unit runs) list, each name once, the first toolkit's first (row T1: ``list_env``
    lists the union of a unit's toolkits' environments; its reach filters it)."""
    def listed() -> list[Any]:
        seen: dict[str, Any] = {}
        for catalogue in catalogues:
            for environment in (catalogue() if catalogue is not None else ()):
                seen.setdefault(environment.name, environment)
        return list(seen.values())

    return listed


async def _wire_execution(unit: Any, instance: str, run: RunContext, held: Any | None) -> Path:
    """An executing unit's backend (``execution: true``), wired and not started (step 5 R2g: it
    starts at the unit's first turn, ``Unit._react``): its ``/tmp`` made fresh (:func:`unit_tmp`);
    its shell server (the builtin one, jailed over its reach, in its default toolkit's default
    environment, the run folder its working directory, every toolkit it names bound read-only through
    its reach, the default alone on its ``PYTHONPATH``) held in ``run.processes``; its registry over the toolkits it
    names (``toolkit_contract.unit_toolkits``, loaded with the shell's tools as the launch probe listed
    them, :func:`shell_listing`); its REPLs (row T1: one ``PersistentSandbox`` per toolkit it names,
    the default's holding the others', each on its toolkit's checkout in that toolkit's default
    environment, over its reach and ``/tmp``, its store keys in their environment only; the others
    start at their toolkit's first call), its view of the store's records and its aborter on the run's
    stop channel. ``list_env`` lists the union of its toolkits' environments (:func:`_union_catalogue`).
    Its registry is its own (row K7): it reads each toolkit at the commit that toolkit's REPL pins,
    moved at the unit's fresh turns (``Unit.take_toolkit``), so a peer's landing declares nothing new
    under a running turn. Returns its ``/tmp``."""
    from auto_research.sandbox.mcp_client import MCPToolClient
    from auto_research.sandbox.persistent import PersistentSandbox
    from auto_research.sandbox.registry import ToolkitRegistry
    from auto_research.toolkit_contract import unit_toolkits

    run_id = run.run_id
    contracts = unit_toolkits(unit.definition)
    contract, settings = contracts[0], run.settings_for(contracts[0])
    catalogue = (settings.catalogue if len(contracts) == 1
                 else _union_catalogue([run.settings_for(c).catalogue for c in contracts]))
    reach = unit_reach(unit, run_id=run_id, instance=instance)
    tmp = unit_tmp(run_id, instance, fresh=True)
    listing = await shell_listing(settings, contract)
    # Its shell's command is built at the shell's start, never here (row TT): building it sources the
    # environment's activation and seeds its bytecode cache, each a process.
    shell = run.processes.add_shell(instance, lambda: MCPToolClient(servers=[_builtin_server_config(
        settings.environment, contract.root, cwd=run_dir(run_id), probe=settings.probe, reach=reach, tmp=tmp,
        catalogue=catalogue)]), tmp, listing)
    registry = run.registries[instance] = ToolkitRegistry(
        contracts, disabled_tools=run.config().get("disabled_tools") or [])
    registry.load_mcp(listing)  # its default toolkit's shell's tools
    store_env = held.env() if held is not None else None
    others = {other.name: PersistentSandbox(
        toolkit_root=other.root, workdir=unit.report_dir, environment=run.settings_for(other).environment,
        environments=catalogue, store_env=store_env, reach=reach, tmp=tmp, view_owner=run_id,
        label=f"repl-{other.name}", toolkit=other.name,
    ) for other in contracts[1:]}
    sandbox = PersistentSandbox(
        toolkit_root=contract.root,
        workdir=unit.report_dir,
        mcp_client=shell,
        environment=settings.environment,
        environments=catalogue,
        store_env=store_env,
        reach=reach,
        tmp=tmp,
        view_owner=run_id,
        toolkit=contract.name,
        other_toolkits=others,
    )
    unit.sandbox, unit.registry = sandbox, registry
    unit.store_records = (store_records(held, run_reconciler(run.keys, held.store))
                          if held is not None else None)
    run.sandboxes.append(sandbox)
    if run.run_control is not None:
        run.run_control.register_aborter(instance, sandbox.abort)
    return tmp


def retirers(run: RunContext) -> list[str]:
    """The run's live instances whose definition holds the ``retire`` tool set: the units a space refusal
    names (module retire, RT4), each one a text reaches. ``run.run_table`` (the instance
    table; none without one) names the holders; the run's quick channel (``run.router``) says which live:
    a unit on it that no parent's stop ended (review F6: one stopped, or never on the channel because its
    wiring failed, would refuse the text the refusal asks for). Without a channel the table alone."""
    table = run.run_table
    if table is None:
        return []
    router = run.router
    live = None if router is None else {name for name in router.directory(None) if router.stopped_by(name) is None}
    return [name for name, held in table.instances.items()
            if held.definition is not None and "retire" in held.definition.tool_sets
            and (live is None or name in live)]


def _wire_retire(unit: Any, instance: str, run: RunContext) -> None:
    """Module retire: an executing unit's space check on its storing calls (``unit.space``: the run's store
    by name through ``store.retire.space_refusal``, naming :func:`retirers`, or telling a unit that holds
    the set to call ``store_space`` itself, review F6), and, for a definition holding
    the ``retire`` tool set, its retire context (``unit.retire_context``: its run and instance, the run's
    stores its reach names, the runtime's reconciler login to each, the run's monitor)."""
    from auto_research.agents.retire_tools import RetireContext

    def bound(name: str) -> Any | None:
        return next((store for store in run.stores if store.name == name), None)

    definition = unit.definition
    holds = "retire" in definition.tool_sets
    if definition.execution:
        def space(name: str) -> str | None:
            from auto_research.store.retire import space_refusal

            store = bound(name)
            return (space_refusal(store, retirers(run), own=holds) if store is not None
                    else None)

        unit.space = space
    if holds:
        held = {name: bound(name) for name, _role in definition.reach.stores}
        unit.retire_context = RetireContext(
            run_id=run.run_id, instance=instance,
            stores={name: store for name, store in held.items() if store is not None},
            reconciler=lambda name: run_reconciler(run.keys, name) if run.keys is not None else None,
            monitor=run.monitor)


async def wire_unit(unit: Any, instance: str, run: RunContext) -> None:
    """Wire ``unit`` as instance ``instance`` of ``run`` (a starting seat's name, or the name a spawned
    one's parent gave it), from its definition's fields alone, so any definition is wired the same way:

    1. its definition and driver loaded (:func:`bind_definition`; its seat's file when set);
    2. its identity (:func:`_identify`): key, work folder (made), the run's receipt store, stop
       channel, monitor;
    3. its store logins (``reach.stores``, :func:`issue_unit_keys`) when the run binds stores
       (``run.stores``); refused (``RuntimeError`` naming the instance and the store) when the run
       holds no ``keys`` or issues it none, so no unit runs without the store its definition names;
    4. with ``execution``: its shell, registry and REPL (:func:`_wire_execution`), none started:
       every process of a unit starts at its first turn (``Unit._react``; user ruling Q7); its storing
       calls' space check and, holding the ``retire`` tool set, its retire context (:func:`_wire_retire`,
       module retire);
    5. its opener over its reach (:func:`unit_opener`; its ``/tmp`` when it executes);
    6. its paper knowledge base and web source (``run.retrieval``, ``run.web_source``), which its turns'
       tools read (every team unit executes, user ruling 2026-12-04; the overseer runs no tool);
    7. its driver, opener and ``/tmp`` closed with ``run.processes`` (:meth:`UnitProcesses.adopt`;
       one unit's alone, its REPL included, by :meth:`UnitProcesses.close`);
    8. on the quick channel (:func:`join_channel`) when the run has one;
    9. with ``grant.author_tools``: its coding pipeline (``units.pipeline.Pipeline``, kind B, row K4),
       whose tools, ``coder`` address and exit rule its turns hold, drawing on its target toolkit's
       queue in ``run.run_table`` (row K5); ``None`` without the grant.

    Opening the instance on the ledger (``unit.spawn``) is the caller's, once it is wired. A
    duck-typed fake that is no unit gets its identity and the channel only."""
    from auto_research.units.unit import Unit

    if not isinstance(unit, Unit):
        _identify(unit, instance, run)
        if run.router is not None:
            join_channel(unit, run.router, run.run_control)
        return
    bind_definition(unit)
    _identify(unit, instance, run)
    create_run_workspace(run.run_id, [instance])
    definition = unit.definition
    from auto_research.units.pipeline import Pipeline

    table = run.run_table
    unit.pipeline = (Pipeline(unit, queue=table.queue(definition.author_toolkit) if table is not None else None,
                              run=table, worktree_base=run_dir(run.run_id) / "authoring")
                     if definition.author_toolkit else None)
    held = None
    if definition.reach.stores and run.stores:
        if run.keys is not None:  # raises when the run binds stores without the one the definition names
            held = (await issue_unit_keys(run.keys, {instance: definition}, run.monitor, stores=run.stores)).get(instance)
        if held is None:  # never a unit wired silently without the store its definition names
            names = ", ".join(name for name, _role in definition.reach.stores)
            why = "the run holds no key issuer" if run.keys is None else "the run issued it no keys"
            raise RuntimeError(f"{instance}: its definition ({definition.name}) names store {names} in "
                               f"reach.stores, which the run binds, but {why}")
    tmp = await _wire_execution(unit, instance, run, held) if definition.execution else None
    _wire_retire(unit, instance, run)
    opener = unit_opener(unit, run_id=run.run_id, instance=instance, tmp=tmp)
    # Its paper knowledge base and web source, read by its role's tools each turn (``Unit.execution_source``).
    unit.retrieval, unit.web_source = run.retrieval, run.web_source
    _give_opener(unit, opener)
    run.processes.adopt(instance, unit, tmp)
    if run.router is not None:
        join_channel(unit, run.router, run.run_control)

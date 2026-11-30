"""OS-level filesystem jail for every runtime process that can touch a disk (CLAUDE.md §12).

A path rule decides only the paths it can see: a shell command's implicit reads are invisible to a
command-string scan, and the Codex author harness grants full-disk **read** access by design —
measured 2026-08-19, a DeepSeek coder read this repo's own ``coder/codex_sdk.py``,
``sandbox/DOCS.md``, the test harnessing it and ``~/.codex/config.toml`` without being asked to.
This module closes that: what a process may reach is enforced by the kernel instead of by a hook,
and since step 3 every read the runtime makes for a unit is answered inside that unit's jail too
(``sandbox.opener``); no path rule is left.

The mechanism is ``bwrap`` (bubblewrap) unprivileged, which on Linux composes user namespaces
with Landlock. Nothing here needs root. What a jailed process sees is exactly:

* its roots, read-only and writable: a unit's reach (``units.reach``), or for a process outside
  any unit the places that resolve without one (:func:`configured_roots`);
* the system directories a dynamically-linked program needs (``/usr``, ``/etc`` and the usual
  top-level symlinks), read-only;
* a private ``/proc``, ``/dev`` and ``$HOME``.

Everything else — this repository, the governance files, another user's data, the rest of the
home directory — is simply not in the mount namespace, so a read fails as *absent* rather than
being refused by a rule someone can talk their way around.

Two policies are per-process rather than global, because the right answer differs:

* **Network.** The author harnesses talk to a model API and the analyst REPL downloads
  observations, so both keep it. The gate's Layer-B test run does not: a mergeability verdict
  that can reach the network is a verdict that depends on something other than the data on disk
  (§9.4), so that one is sealed.
* **Credentials.** The Claude author authenticates from ``~/.claude/.credentials.json``, which a
  jailed home hides. That single file is bound read-only rather than exposing the home directory,
  so the subscription path keeps working and every cost figure measured so far stays comparable.

The jail is unconditional (ruling D25, 2026-11-09): every process a unit starts runs inside it.
Availability is a machine fact, so it is a launch check rather than an assumption: see
:func:`check_os_jail_available`, which refuses the launch on a host that cannot run it.

**One launcher** (Phase 3 step 3, L1b): every process started for a unit or for the coding pipeline
goes through :func:`command` (an argv and the child's *whole* environment, never merged with this
process's) or :func:`launcher` (a script for an SDK that takes a binary path, keeping only the
variables it names). A unit's processes take :func:`unit_policy`; the author harness, the CI test
run and the environment builds keep their policies in code (:func:`coder_policy`,
``gate._jailed_pytest``, ``env_build.build_policy``). The runtime's own subprocesses (git, the
store servers) are not a unit's and stay outside.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Literal


# Read-only system paths any dynamically-linked program needs. Kept minimal on purpose: this is
# the part of the filesystem a jailed process sees that is not in the project's allow-list.
_SYSTEM_RO = ("/usr", "/etc")
# Top-level compatibility symlinks on a merged-/usr distribution.
_SYSTEM_SYMLINKS = (("usr/bin", "/bin"), ("usr/sbin", "/sbin"),
                    ("usr/lib", "/lib"), ("usr/lib64", "/lib64"))


@dataclass(frozen=True)
class JailPolicy:
    """What one jailed process may see and reach.

    Built by :func:`unit_policy` for a unit's processes, and in code for the author harness
    (:func:`coder_policy`), the CI test run and the environment builds; a caller adds what its own
    process needs — the coder's credential file, a per-attempt scratch directory.
    """

    ro: tuple[str, ...] = ()
    rw: tuple[str, ...] = ()
    network: bool = True
    home: str | None = None
    label: str = ""
    ro_files: tuple[str, ...] = field(default=())
    """Individual files bound read-only, for a secret that must not bring its directory with it."""
    ro_files_at: tuple[tuple[str, str], ...] = field(default=())
    """``(source, destination)`` read-only file binds, for a file the jailed process must find at a
    *different* path than it occupies outside. The case that needs it: the Claude CLI's credential
    lives in the real home, and the jail hands the process a fresh home, so binding the file at its
    own path puts it somewhere the process will never look. Carrying one file to the address the
    process actually reads keeps the narrow exposure and makes the subscription path work."""
    home_at: str | None = None
    """Where ``home`` appears inside the jail, when not at its own path. Analysis and gate
    processes mount theirs at a fixed path outside ``/tmp``: their homes live under the host temp
    root, which inside the jail is the process's own writable ``/tmp``, so a mount destination
    there could be redirected by a symlink planted in an earlier session (F22 review)."""
    masked: tuple[str, ...] = field(default=())
    """Paths covered by an empty read-only tmpfs, on top of every bind: what a process must not see
    even though an allow-listed root contains it (the gate's tests and the real worktree)."""
    tmp: str | None = None
    """A private directory bound at ``/tmp``, in place of the host's. The host temp root holds
    other processes' scratch — another session's working copy of this repository, an author
    home's credential file, IDE sockets (measured 2026-10-06, F20 review) — so a process that
    only needs *a* ``/tmp`` gets its own, on disk rather than in RAM."""
    tmp_readonly: bool = False
    """``tmp`` bound read-only (a unit's opener reads its unit's ``/tmp`` and writes nothing)."""
    views: tuple[tuple[str, str], ...] = field(default=())
    """``(checkout, view)`` pairs: a read-only root (a toolkit checkout in ``ro``) bound from another
    folder, its pinned view (``sandbox.toolkit_view``, row K7), at the checkout's own path, so the
    process reads the toolkit at one commit whatever the checkout moves to."""


def _config() -> dict:
    from auto_research.config_paths import load_orchestration_config

    try:
        return load_orchestration_config() or {}
    except Exception:  # noqa: BLE001 — an unreadable config means "not configured"
        return {}


@lru_cache(maxsize=1)
def bwrap_path() -> str | None:
    """The ``bwrap`` binary, or ``None`` when it is absent."""
    return shutil.which("bwrap")


def jail_available() -> tuple[bool, str]:
    """Whether this host can run the jail, and why not when it cannot.

    Checked by *running* a trivial jailed command rather than by inspecting kernel flags: user
    namespaces can be present and administratively denied, and a policy that refuses the clone is
    indistinguishable from a missing feature until something tries.
    """
    binary = bwrap_path()
    if not binary:
        return False, "bwrap is not installed (conda-forge: bubblewrap)"
    try:
        # The same system binds a real jail gets: without the library symlinks a dynamically
        # linked binary fails with ENOENT on its ELF interpreter, which reads as "bwrap is
        # broken" when in fact the probe was under-specified.
        argv = [binary, "--unshare-user", "--unshare-pid", "--ro-bind", "/usr", "/usr"]
        for target, link in _SYSTEM_SYMLINKS:
            argv += ["--symlink", target, link]
        probe = subprocess.run(
            [*argv, "/bin/true"], capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"bwrap could not run: {exc}"
    if probe.returncode != 0:
        detail = (probe.stderr or probe.stdout or "").strip().splitlines()
        return False, f"bwrap failed: {detail[-1] if detail else f'exit {probe.returncode}'}"
    return True, "ok"


def _symlink_pairs(paths: list[str]) -> list[tuple[str, str]]:
    """``(target, link)`` pairs that make each configured path spelling work inside the jail.

    Roots are bound at their *resolved* location, but every tool argument, test fixture and
    observation path is written the **configured** way, which here goes through two symlinks
    (``/data`` → ``/nfsdata1``, and a home whose ``.conda`` is itself a link). So each configured
    path that resolves elsewhere gets one symlink at exactly that path.

    Recreating the symlinked *ancestors* instead does not work, and the failure is not obvious:
    bwrap creates a mount point's parents itself, so once ``/grad`` exists in the jail as a
    symlink, creating ``/grad/fzhou/.conda`` beneath it fails with "Can't mkdir parents" — every
    Layer-B suite died there before running a single test (2026-08-19). Linking only the leaf keeps
    every parent a plain directory.
    """
    pairs: dict[str, str] = {}
    for raw in paths:
        path = Path(raw)
        resolved = path.resolve()
        if resolved != path:
            pairs[str(path)] = str(resolved)
    # Outermost only. Once ``/opt/heasoft/heasoft-6.34`` is a symlink in the jail, creating another
    # at ``…/x86_64-…`` beneath it fails the same way ancestor links did — and it is unnecessary,
    # since the inner path is already reachable through the outer link.
    outermost = {
        link: target
        for link, target in pairs.items()
        if not any(other != link and Path(link).is_relative_to(Path(other)) for other in pairs)
    }
    return [(target, link) for link, target in sorted(outermost.items())]


def configured_roots(*, own: Iterable[str] = (), toolkit: Path | str | None = None
                     ) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The roots a jail outside any unit binds (the coder, the gate's software, the launch probes), as
    ``(read, write)``, from the places that resolve without a unit (step 3, L1d; ``units.reach``): the
    analysis software (``agent_fs_readonly``, the ``software`` place) read; the toolkit checkouts and
    the runs folder written, unless demoted. A written root is demoted to read when it lies inside
    ``toolkit`` (only the pipeline's worktree writes toolkit code, CLAUDE.md §2) or contains one of
    ``own``: a process writes only its own folder inside a shared root (the runs root holds every
    worker's folder, every past run and the authoring files a resume trusts; F20 reviews,
    2026-10-06). The host ``/tmp`` is never one (a jailed process gets its own)."""
    from auto_research.env import runtime_data_dir
    from auto_research.toolkit_contract import toolkits

    config = _config()
    software = [str(Path(str(entry)).expanduser()) for entry in (config.get("agent_fs_readonly") or [])]
    checkouts = [str(contract.root) for contract in toolkits(config)] if config.get("toolkits") else []
    allow = [*checkouts, str(runtime_data_dir() / "runs"), *software]
    readonly = set(software)
    host_tmp = Path("/tmp").resolve()
    kit = Path(toolkit).resolve() if toolkit is not None else None
    mine = [Path(entry).resolve() for entry in own]

    def demoted(entry: str) -> bool:
        root = Path(entry).resolve()
        return (kit is not None and root.is_relative_to(kit)) or any(
            folder != root and folder.is_relative_to(root) for folder in mine)

    kept = [entry for entry in allow if Path(entry).resolve() != host_tmp]
    read = tuple(e for e in kept if e in readonly) + tuple(e for e in kept if e not in readonly and demoted(e))
    write = tuple(e for e in kept if e not in readonly and not demoted(e))
    return read, write


#: The process kinds a unit starts: its opener (in-process reads, step 3 L1c), its REPL (one per
#: environment), its shell server, and an SDK agent runtime (AC/AO).
UnitKind = Literal["opener", "repl", "shell", "agent"]


def unit_policy(
    *, kind: UnitKind, read: Iterable[str], write: Iterable[str] = (), toolkits: Iterable[str] = (),
    tmp: Path | str, home: Path | str | None, extra_ro: Iterable[str] = (), extra_rw: Iterable[str] = (),
    label: str = "", network: bool = True, views: Mapping[str, str | Path] | None = None,
) -> JailPolicy:
    """The jail for one process a unit starts: ``read`` and ``write`` are the unit's reach, ``toolkits``
    the checkouts it declares, ``extra_ro``/``extra_rw`` what this process needs beyond its reach (an
    environment's prefix, activation and bytecode cache; an agent's settings home).

    The rules every unit process gets, whatever its reach (F20 reviews, 2026-10-06):

    * **a toolkit is read-only**, bound on top of whatever writable root contains it (binds go
      outermost first). A writable toolkit lets a command edit a tool's source and then call that
      tool, whose result counts as evidence: the gated pipeline bypassed (CLAUDE.md §2). The caller
      keeps ``write`` out of a toolkit (``configured_roots`` demotes a configured root inside one);
      a folder named in ``write`` inside a toolkit is bound writable on top, as before;
    * **a writable root that is a symlink is refused**, the home included: the folder belongs to an
      agent, which can replace it with a link to the toolkit, and bwrap would bind the link's target
      writable;
    * **the host ``/tmp`` is replaced** by ``tmp`` (``JailPolicy.tmp``); a ``read`` entry naming the
      host ``/tmp`` is dropped;
    * ``home`` is the process's own, seen at :data:`JAIL_HOME_AT`: a home holds state later runs would
      inherit (an ``Xspec.init``, a user ``site-packages``);
    * the network is ``network``: the unit's ``reach.network`` for its REPL and shell (on by default:
      acquisition tools download; off, ``--unshare-net``, step 5); always on for an **agent** process
      (it talks to its model API), always off for the **opener**, which reads only: every bind
      read-only (``tmp`` too), no network, no home;
    * ``views`` maps a toolkit checkout to its pinned view (row K7): the view is bound read-only at the
      checkout's path (``JailPolicy.views``); a checkout it does not name is bound as itself.
    """
    write, extra_rw, toolkits = tuple(map(str, write)), tuple(map(str, extra_rw)), tuple(map(str, toolkits))
    if (kind == "opener") != (home is None):
        raise ValueError("an opener runs with no home" if home is not None else f"a {kind} process needs a home")
    if kind == "agent" and not network:
        raise ValueError("an agent process keeps the network: it talks to its model API")
    homes = (str(home),) if home is not None else ()
    for entry in (*write, *extra_rw, *homes):
        if Path(entry).is_symlink():
            raise RuntimeError(f"refusing a writable jail root that is a symlink: {entry}")
    host_tmp = Path("/tmp").resolve()
    ro = tuple(dict.fromkeys(e for e in (*map(str, read), *toolkits, *map(str, extra_ro))
                             if Path(e).resolve() != host_tmp))
    rw = tuple(dict.fromkeys((*write, *extra_rw)))
    if kind == "opener":
        return JailPolicy(ro=tuple(dict.fromkeys((*ro, *rw))), network=False, label=label or kind,
                          tmp=str(tmp), tmp_readonly=True)
    Path(home).mkdir(parents=True, exist_ok=True)
    pinned = tuple((str(checkout), str(view)) for checkout, view in (views or {}).items())
    return JailPolicy(ro=ro, rw=(*rw, *homes), network=network, home=str(home), label=label or kind,
                      tmp=str(tmp), home_at=JAIL_HOME_AT, views=pinned)


#: Where an analysis or gate process sees its home: outside /tmp, on bwrap's own root.
JAIL_HOME_AT = "/home/ar"


def private_tmp(label: str, workspace: Path | str) -> Path:
    """A private ``/tmp`` for one jailed process: on **local** disk, mode 0700.

    Local rather than under the runtime data dir, because that is NFS here, where a
    ``TemporaryDirectory`` whose files are still open fails its cleanup with ``ENOTEMPTY``
    (silly-rename; measured 2026-10-06) — and reductions hold FITS memmaps open. Mode 0700 so
    other users of the host cannot read it. One per process kind (``label``) and workspace.

    The host temp root is shared with every local user and the name is predictable, so an
    existing directory is accepted only if it is ours: a real directory (not a symlink), owned by
    this uid, with no group/other permission bits. Anything else raises rather than handing the
    jail a ``/tmp`` someone else controls.
    """
    import hashlib
    import tempfile

    root = _owned_private_dir(Path(tempfile.gettempdir()) / "auto_research-jail-tmp")
    digest = hashlib.sha256(str(Path(workspace).resolve()).encode()).hexdigest()[:12]
    return _owned_private_dir(root / f"{label or 'default'}-{digest}")


def _owned_private_dir(path: Path) -> Path:
    """``path`` created mode 0700 if absent, and verified to be ours and private if present."""
    import stat

    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise RuntimeError(f"private tmp {path} is not a plain directory; refusing to use it")
    if info.st_uid != os.getuid():
        raise RuntimeError(f"private tmp {path} is owned by uid {info.st_uid}; refusing to use it")
    if info.st_mode & 0o077:
        raise RuntimeError(f"private tmp {path} is readable by others; refusing to use it")
    return path


def _resolver_bind() -> list[str]:
    """The name-resolver file, read-only, when ``/etc/resolv.conf`` points outside the system binds.

    On WSL2 it is a link to ``/mnt/wsl/resolv.conf``, which ``--ro-bind /etc /etc`` carries as a
    dangling link: a networked jailed process could reach no host by name, and the Claude CLI hung on
    ECONNREFUSED (spike P1, 2026-11-22). The same holds for systemd-resolved's ``/run/...`` file.
    """
    try:
        target = Path("/etc/resolv.conf").resolve(strict=True)
    except OSError:
        return []
    if not target.is_file() or any(target.is_relative_to(root) for root in _SYSTEM_RO):
        return []
    return ["--ro-bind", str(target), str(target)]


def _view_mount_points(views: Mapping[str, str], entries: Iterable[str]) -> None:
    """Every entry bound inside a viewed checkout (a work folder, a file a process needs) needs its
    mount point inside the view, which is bound read-only: one the commit does not hold is made there,
    an empty folder or file the live entry is bound over (row K7). Production binds nothing inside a
    toolkit checkout but its environment files, which the commit holds; a test's work folder may
    lie inside one."""
    for entry in entries:
        resolved = Path(entry).resolve()
        for checkout, view in views.items():
            if resolved == Path(checkout) or not resolved.is_relative_to(checkout):
                continue
            point = Path(view) / resolved.relative_to(checkout)
            if os.path.lexists(point) or not resolved.exists():
                continue
            if resolved.is_dir():
                point.mkdir(parents=True, exist_ok=True)
            else:
                point.parent.mkdir(parents=True, exist_ok=True)
                point.touch()


def jail_argv(policy: JailPolicy) -> list[str]:
    """The ``bwrap`` prefix for one process. Raises when ``bwrap`` is absent: nothing runs unjailed
    (the launch check :func:`check_os_jail_available` refuses such a host before any process starts).
    """
    binary = bwrap_path()
    if not binary:
        raise RuntimeError("the OS jail needs bwrap, which is not installed here (conda-forge: bubblewrap)")

    # ``--die-with-parent`` matters for the interrupt path: the jailed process is pid 1 of its own
    # namespace, so when the runtime kills what it spawned, everything inside goes with it rather
    # than surviving as an orphan that can still write to the toolkit (§9.9's whole point).
    # ``--new-session`` (setsid) detaches the jailed process from the caller's terminal: without it
    # a TIOCSTI ioctl on /dev/tty pushes keystrokes into the parent shell (legacy_tiocsti=1 here;
    # reproduced 2026-10-06). bwrap itself stays in the caller's process group, so a group kill
    # still reaches it and ``--die-with-parent`` takes the jailed process with it.
    argv = [binary, "--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
            "--die-with-parent", "--new-session"]
    if not policy.network:
        argv += ["--unshare-net"]
    for entry in _SYSTEM_RO:
        if Path(entry).exists():
            argv += ["--ro-bind", entry, entry]
    for target, link in _SYSTEM_SYMLINKS:
        argv += ["--symlink", target, link]
    if policy.network:
        argv += _resolver_bind()

    # Before the roots: a root nested under /tmp (a test's scratch) still lands on top of it. Bound
    # writable even when read-only, so bwrap can make such a root's mount point; remounted read-only
    # after every bind (below).
    if policy.tmp:
        argv += ["--bind", str(Path(policy.tmp).resolve()), "/tmp"]

    # Outermost first, so a nested entry with a different mode still takes effect: a later bind
    # lands on top of an earlier one, which is how a read-only subtree inside a writable root (or
    # the reverse) stays meaningful rather than being silently shadowed by declaration order.
    roots = [(entry, "--ro-bind") for entry in policy.ro]
    roots += [(entry, "--bind") for entry in policy.rw]
    # A pinned toolkit view is bound in its checkout's place, at the checkout's depth (row K7).
    views = {str(Path(checkout).resolve()): str(Path(view).resolve()) for checkout, view in policy.views}
    _view_mount_points(views, [*policy.ro, *policy.rw, *policy.ro_files, *policy.masked])
    for entry, mode in sorted(roots, key=lambda pair: len(Path(pair[0]).resolve().parts)):
        resolved = str(Path(entry).resolve())
        source = views.get(resolved, resolved) if mode == "--ro-bind" else resolved
        if source != resolved and not Path(source).is_dir():
            # Never the checkout's moving tree in a pinned view's place, never an unbound checkout.
            raise RuntimeError(f"the pinned view of {resolved} is missing ({source}); the process starts "
                               "on its pinned commit only")
        if Path(source).exists():
            argv += [mode, source, resolved]
    for entry in policy.ro_files:
        resolved = str(Path(entry).resolve())
        if Path(resolved).is_file():
            argv += ["--ro-bind", resolved, resolved]

    for target, link in _symlink_pairs([*policy.ro, *policy.rw]):
        argv += ["--symlink", target, link]

    for entry in policy.masked:
        resolved = str(Path(entry).resolve())
        if Path(resolved).exists():
            argv += ["--tmpfs", resolved, "--remount-ro", resolved]

    if policy.home:
        home = str(Path(policy.home).resolve())
        inside = policy.home_at or home
        argv += ["--bind", home, inside, "--setenv", "HOME", inside]

    # After the home bind on purpose: a later bind lands on top of an earlier one, and every
    # re-addressed file is destined *inside* the home, so emitting these first would let the home
    # bind hide them.
    for source, destination in policy.ro_files_at:
        resolved = str(Path(source).resolve())
        if Path(resolved).is_file():
            argv += ["--ro-bind", resolved, str(destination)]

    if policy.tmp and policy.tmp_readonly:
        argv += ["--remount-ro", "/tmp"]
    argv += ["--proc", "/proc", "--dev", "/dev"]
    return argv


def command(policy: JailPolicy, argv: list[str], *, env: Mapping[str, str]) -> tuple[list[str], dict[str, str]]:
    """``argv`` inside the jail (:func:`jail_argv`; raises when ``bwrap`` is absent), and ``env`` as
    the child's **whole** environment: the caller starts the process with exactly this mapping, never
    merged with this process's (which holds every model key and the store admin's). A store admin
    secret (``store.config.admin_env_names``) in ``env`` is refused: no process acting for a model
    holds one. A child started by ``subprocess`` gets exactly ``env``; the MCP stdio client (the shell
    server) adds its own default variables where ``env`` lacks them (``LOGNAME``, ``SHELL``, ``TERM``,
    ``USER``; no secret)."""
    from auto_research.store.config import admin_env_names

    child = {str(name): str(value) for name, value in env.items()}
    held = sorted(set(child) & admin_env_names())
    if held:
        raise ValueError(f"a jailed process is never handed a store admin secret: {', '.join(held)}")
    return [*jail_argv(policy), "--", *argv], child


def check_os_jail_available() -> None:
    """Launch check: this host runs the jail. Every process a unit starts runs inside it (ruling
    D25), so a host that cannot run it refuses the launch, with the reason."""
    ok, reason = jail_available()
    if not ok:
        raise RuntimeError(
            f"this host cannot run the OS jail ({reason}); every runtime process runs inside it, "
            "so the launch is refused. Install bubblewrap and allow unprivileged user namespaces."
        )


_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def launcher(path: Path, binary: str, policy: JailPolicy, *, pass_env: tuple[str, ...] | None) -> Path:
    """Write a script that execs ``binary`` inside the jail, passing its arguments on, with only the
    variables named in ``pass_env`` kept from whatever environment it is started with.

    The author harnesses (and an SDK unit's runtime) take a path to their own binary
    (``ClaudeAgentOptions.cli_path``, ``CodexConfig.codex_bin``) and build their own arguments and
    environment after that: the Claude SDK starts its CLI from this process's whole ``os.environ``.
    Wrapping the *binary* keeps us out of the command line (whatever a vendor passes next release
    still lands inside the jail), and filtering in the script keeps the environment ours: the file
    names variables only, never a value, and no value reaches an argv (``/proc/<pid>/cmdline`` is
    readable by every local user). The script runs this interpreter isolated (``-IS``) and hands
    ``bwrap`` exactly the kept variables (``os.execve``). A store admin secret is always dropped, and
    naming one in ``pass_env`` is refused. ``pass_env=None`` keeps every other variable; production
    callers pass a pass-list (``sandbox.agent_env.agent_env_names``, L1e).

    **The binary's directory is bound read-only into the jail here**, because a wrapper that execs a
    path the mount namespace does not contain fails with ``execvp: No such file or directory`` —
    which is what happened to all 40 trials of the first jailed sweep (2026-08-20). Both harnesses
    ship their CLI *inside the orchestration environment's* ``site-packages``, a tree no reach names.
    The **parent directory** is bound rather than the single file, since a bundled CLI normally needs
    its siblings (a runtime, a wasm blob, a licence file); the working tree holding the governance
    files and the gate's own source stays absent, so §4 is unaffected.
    """
    from auto_research.store.config import admin_env_names

    admin = admin_env_names()
    if pass_env is not None:
        bad = sorted(name for name in pass_env if not _ENV_NAME.fullmatch(name))
        if bad:
            raise ValueError(f"not variable names: {bad}")
        held = sorted(set(pass_env) & admin)
        if held:
            raise ValueError(f"a jailed process is never handed a store admin secret: {', '.join(held)}")
    # Resolved on both sides, and they must match: the bind is of the resolved directory, so a
    # launcher that execs the *unresolved* path asks for something the namespace does not contain.
    # On a host reaching the environment through a symlink the two differed and the Claude author
    # still failed `execvp` after its directory was bound (2026-08-20).
    resolved = str(Path(binary).resolve())
    folder = str(Path(resolved).parent)
    # Every other field carried over, the mask included (a field added later is never dropped).
    policy = replace(policy, ro=policy.ro if folder in policy.ro else (*policy.ro, folder))
    argv = [*jail_argv(policy), "--", resolved]
    keep = None if pass_env is None else sorted({name.encode() for name in pass_env})
    body = (
        f"#!{sys.executable} -IS\n"
        "import os, shlex, sys\n"
        f"keep = {keep!r}\n"
        f"drop = {sorted(name.encode() for name in admin)!r}\n"
        f"argv = shlex.split({shlex.join(argv)!r})\n"
        "env = {k: v for k, v in os.environb.items() if (keep is None or k in keep) and k not in drop}\n"
        "os.execve(argv[0], argv + sys.argv[1:], env)\n"
    )
    # Not through a symlink: the launcher's folder can be writable to the author it launches, which
    # could plant one there and have this write (and chmod 755) land on a host file of its choice.
    # Written to a fresh temp name (O_EXCL) and renamed into place: a planted FIFO or symlink at
    # `path` is replaced rather than opened, so it can neither block nor redirect this write.
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o755)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(body)
        os.fchmod(handle.fileno(), 0o755)
    os.replace(tmp_path, path)
    return path


def binary_reachable_in_jail(binary: str, *, label: str) -> tuple[bool, str]:
    """Whether ``binary`` is executable **inside** the jail, and why not when it is not.

    Proven by testing the path inside the namespace rather than by running the vendor CLI: a
    ``--version`` may authenticate, reach the network, or write a config directory, none of which
    this needs to know. What failed on 2026-08-20 was the mount, so the mount is what is checked.
    """
    ok, reason = jail_available()
    if not ok:
        return False, reason
    resolved = Path(binary).resolve()
    if not resolved.is_file():
        return False, f"{binary} does not exist outside the jail either"
    policy = coder_policy(label=label)
    policy = JailPolicy(
        ro=(*policy.ro, str(resolved.parent)), rw=policy.rw, network=policy.network,
        home=policy.home, label=policy.label, ro_files=policy.ro_files,
    )
    argv, env = command(policy, ["/bin/sh", "-c", f"test -x {shlex.quote(str(resolved))}"],
                        env={"PATH": "/usr/bin:/bin"})
    try:
        probe = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"the jail could not start to check it: {exc}"
    if probe.returncode != 0:
        detail = (probe.stderr or "").strip().splitlines()
        return False, detail[-1] if detail else f"not executable inside the jail (exit {probe.returncode})"
    return True, ""


def harness_binary(harness: str) -> str | None:
    """The CLI an author harness execs, or ``None`` when it cannot be resolved.

    Each SDK is asked for its own binary rather than probed on ``PATH``: both ship a bundled one
    that ``which`` cannot see.
    """
    if harness == "openai-codex":
        from auto_research.sandbox.coder.codex_bin import resolve_codex_bin

        try:
            return resolve_codex_bin()
        except Exception:  # noqa: BLE001 — a missing binary is the harness check's to report
            return None
    if harness == "claude-agent-sdk":
        try:
            from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

            return SubprocessCLITransport._find_cli(
                SubprocessCLITransport.__new__(SubprocessCLITransport)
            )
        except Exception:  # noqa: BLE001
            return None
    return None


def check_os_jail_harness() -> None:
    """Launch check: the configured author harness's CLI is reachable inside the jail.

    The analysis probe (``runner.check_analysis_probe``) runs the stack inside the jail, which is why it passed while every
    author died: it never execs a *harness* binary. Both harnesses ship their CLI inside the
    orchestration environment, a tree the allow-list does not name, so this is the one check that
    would have caught the first jailed sweep's failure at launch rather than in forty trials.
    """
    from auto_research.sandbox.coder.harness import coder_member

    try:
        member = coder_member()
    except Exception:  # noqa: BLE001 — the harness preflight owns a malformed coder role
        return
    harness = member.harness
    if not harness:
        return
    binary = harness_binary(harness)
    if binary is None:
        return  # the harness support check owns an unresolvable binary
    ok, why = binary_reachable_in_jail(binary, label=harness)
    if not ok:
        raise ValueError(
            f"the {harness} author's CLI ({binary}) is not usable inside the OS jail: {why}. "
            "Its wrapper execs that path inside the mount namespace, so an unbound one fails as "
            "`execvp: No such file or directory` in every authoring attempt. `jail.launcher` "
            "binds the binary's own directory; if that is not enough, add what it needs to "
            "`agent_fs_readonly`."
        )


def jail_home(label: str) -> Path:
    """A writable HOME for one jailed process, under the runtime data dir.

    A jailed process cannot see the real home, and plenty of software insists on one: matplotlib
    writes a font cache, pytest and pip want ``.cache``, git wants ``.config``. Giving each kind of
    process its own keeps that noise inside the runtime dir where the rest of a run's scratch lives.
    """
    from auto_research.env import runtime_data_dir

    home = runtime_data_dir() / "jail-home" / (label or "default")
    home.mkdir(parents=True, exist_ok=True)
    return home


def coder_home(label: str) -> Path:
    """A writable HOME for one author harness, on **local** disk.

    Deliberately not under the runtime data dir like :func:`jail_home`: both harness CLIs keep
    their state in a SQLite database, and this cluster's runtime directory is an NFS mount, where
    SQLite cannot take the locks it needs. Every Codex author failed with "failed to initialize
    sqlite state runtime" until this moved to local disk (2026-08-20). The directory is bound
    writable by the policy itself, so it does not depend on the allow-list naming the temp root.
    """
    import tempfile

    home = Path(tempfile.gettempdir()) / "auto_research-coder-home" / (label or "default")
    home.mkdir(parents=True, exist_ok=True)
    return home


def codex_settings_home(label: str) -> Path:
    """A fresh, writable settings directory for a jailed Codex author.

    The CLI keeps its login state and history in the directory ``CODEX_HOME`` names, which outside
    the jail is the operator's own. Inside the jail that path is not bound, so the CLI refuses to
    start — and binding the real one would be both writable-when-it-must-not-be and an exposure of
    exactly the config file a coder on this harness once read unprompted. A fresh directory of its
    own avoids all three: it is inside the jail, writable, and carries nothing of the operator's.
    """
    home = coder_home(label).resolve() / ".codex"
    home.mkdir(parents=True, exist_ok=True)
    return home


def _worktree_git_dirs(roots: Iterable[str]) -> tuple[str, ...]:
    """For each root that is a linked git worktree (its ``.git`` a ``gitdir:`` pointer file): that git
    dir and the repository's common dir it names (``commondir``), resolved."""
    found: list[str] = []
    for entry in roots:
        pointer = Path(entry) / ".git"
        try:
            if not pointer.is_file():
                continue
            text = pointer.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if not text.startswith("gitdir:"):
            continue
        gitdir = Path(text[len("gitdir:"):].strip())
        gitdir = (pointer.parent / gitdir).resolve() if not gitdir.is_absolute() else gitdir.resolve()
        found.append(str(gitdir))
        try:
            common = (gitdir / "commondir").read_text(encoding="utf-8").strip()
            found.append(str((gitdir / common).resolve()))
        except OSError:
            pass
    return tuple(dict.fromkeys(found))


def coder_policy(*, label: str, extra_rw: tuple[str, ...] = (), readonly: tuple[str, ...] = ()) -> JailPolicy:
    """The jail for an author harness: the allow-list, its own home, and its credential file.

    The Claude harness authenticates from ``~/.claude/.credentials.json``, which a jailed home
    hides. Binding that one file read-only keeps the subscription path working without exposing the
    home directory it lives in — every other harness secret arrives through the environment.

    **The file is carried to the address the CLI will actually read**, not to its own path. The jail
    replaces ``HOME``, so a bind at the real path leaves the credential somewhere the process never
    looks: that is why every Claude author died on the first jailed sweep (2026-08-20). Its parent
    is created inside the real settings home first, so the CLI's own writes to that directory land
    in a writable place rather than on a mount point's synthesised parent.

    **An author writes to two places only: its working tree and its own settings home.** Everything
    else on the allow-list is read-only for this policy, which is what makes it safe for the Codex
    harness to stand its own sandbox down inside the jail (see ``codex_sdk._start_thread``): the
    surrendered ``workspace-write`` mode confined writes to the working tree, and so does this, but
    the kernel enforces it and the reads are confined too. The observation database in particular is
    read-only here, so no author can write a data file into the place a fabricated result would have
    to live.

    The temp root is dropped from the read set rather than demoted, because trial working trees live
    under it: leaving it readable would let one author read another's solution, which would quietly
    invalidate a repeated-trial measurement rather than break anything visibly.
    """
    overlays = tuple(readonly)
    import tempfile

    read, write = configured_roots()
    # Resolved, because the home is *bound* at its resolved path: on a host that reaches the
    # runtime directory through a symlink, a destination built from the unresolved path lands
    # outside the bound home and the file is invisible again.
    home = coder_home(label).resolve()
    credential = Path.home() / ".claude" / ".credentials.json"
    mapped: tuple[tuple[str, str], ...] = ()
    if credential.is_file():
        destination = home / ".claude" / ".credentials.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        mapped = ((str(credential), str(destination)),)

    writable = tuple(dict.fromkeys((*extra_rw, str(home))))
    temp_root = str(Path(tempfile.gettempdir()).resolve())
    readonly = tuple(
        entry for entry in dict.fromkeys((*read, *write))
        if entry not in writable and str(Path(entry).resolve()) != temp_root
    )
    # ``.git`` is read-only inside every writable root, which is what makes the coder's git ban
    # (§9.9) enforced by the kernel rather than by a command-string rule. Reads keep working
    # (`status`, `diff`, `log`, `show` all succeed) while `add`, `commit`, `checkout` and every
    # other spelling — a pipe, a subshell, `python -c subprocess` — fail with
    # "Unable to create '.git/index.lock': Read-only file system". `jail_argv` sorts binds
    # outermost-first, so this lands on top of the writable root rather than under it. On a
    # *linked* worktree ``.git`` is a pointer file, bound read-only here, and the gitdir it names
    # lives under a repository the coder's writable set does not contain, so that shape is closed
    # too. The runtime's own git is untouched: `approve_edit`, the gate-entry reset and
    # `collect_all_changes` run in the parent process, outside the jail.
    readonly = (*readonly, *(str(Path(entry) / ".git") for entry in writable))
    # A session's worktree (row K2): its ``.git`` is a pointer to ``<toolkit>/.git/worktrees/<name>``,
    # whose index, HEAD and the repository's objects and refs (``commondir``) are bound read-only
    # by name, so `git status`/`diff` read them inside the jail and every write fails, wherever the
    # toolkit lies.
    readonly = (*readonly, *_worktree_git_dirs(writable))
    # Read-only overlays inside a writable root (the attempt's candidate environments: the coder
    # runs them, the runtime alone builds them).
    for entry in overlays:
        Path(entry).mkdir(parents=True, exist_ok=True)
    readonly = (*readonly, *overlays)
    return JailPolicy(
        ro=readonly,
        rw=writable,
        network=True,
        home=str(home),
        label=label,
        ro_files_at=mapped,
    )

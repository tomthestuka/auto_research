"""A unit's reach (Phase 3 step 3, L1a): the places its definition names, resolved to folders per instance.

A definition holds place NAMES (``schemas.unit.ReachSpec``), so it stays one data file on any machine;
:func:`resolve_reach` turns them into this instance's folders from the configuration (the run's
workspace, the papers folder, the toolkit contract, ``agent_fs_readonly``). The jail binds what the
resolved :class:`Reach` lists (``sandbox.jail``, step 3); this module decides nothing about mounts.

Every unit also reads the checkouts of the toolkits it declares (``definition.toolkits``) without
naming a place, and holds a private ``/tmp`` and home of its own (made by whoever starts its
processes). The repository holding this code is in no unit's reach: :func:`check_reach_excludes_repo`
refuses a configuration that would put it there, at launch.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ReachContext:
    """What a place resolves against: the run and the unit instance."""

    run_id: str
    instance: str


def _run(context: ReachContext) -> tuple[Path, ...]:
    from auto_research.sandbox.workspace import run_dir

    return (run_dir(context.run_id),)


def _runs(context: ReachContext) -> tuple[Path, ...]:
    from auto_research.sandbox.workspace import run_dir

    return (run_dir(context.run_id).parent,)


def _papers(context: ReachContext) -> tuple[Path, ...]:
    from auto_research.env import papers_dir

    return (papers_dir(),)


def _toolkits(context: ReachContext) -> tuple[Path, ...]:
    from auto_research.toolkit_contract import toolkits

    return tuple(contract.root for contract in toolkits())


def _software(context: ReachContext) -> tuple[Path, ...]:
    from auto_research.env import _orch_config

    return tuple(Path(str(entry)).expanduser() for entry in (_orch_config().get("agent_fs_readonly") or []))


def _own(context: ReachContext) -> tuple[Path, ...]:
    from auto_research.sandbox.workspace import agent_dir

    return (agent_dir(context.run_id, context.instance),)


#: The places a definition may name, each with the folders it resolves to for one instance.
PLACES: Mapping[str, Callable[[ReachContext], tuple[Path, ...]]] = {
    "run": _run,          # this run's workspace
    "runs": _runs,        # every run's workspace (the runtime dir stays readable, ruling 2026-09-03)
    "papers": _papers,    # the downloaded papers
    "toolkits": _toolkits,  # every toolkit checkout of the run: its source, read, never run
    "software": _software,  # the analysis software (orchestration.yaml agent_fs_readonly)
    "own": _own,          # the instance's own folder in the run's workspace
}

#: The places a definition may name under ``write``: its own folder only.
WRITE_PLACES: frozenset[str] = frozenset({"own"})


def reach_problems(spec: Any) -> list[str]:
    """Every place in ``spec`` (a ``ReachSpec``) that does not resolve or is not allowed where it
    stands, each as ``reach.<field>: why``."""
    problems: list[str] = []
    for where, names in (("read", spec.read), ("write", spec.write)):
        for name in names:
            if name not in PLACES:
                problems.append(f"reach.{where}: unknown place {name!r} (known: {', '.join(sorted(PLACES))})")
        twice = sorted({name for name in names if names.count(name) > 1})
        if twice:
            problems.append(f"reach.{where}: {', '.join(twice)} named more than once")
    for name in spec.write:
        if name in PLACES and name not in WRITE_PLACES:
            problems.append(f"reach.write: {name!r} is read-only; a unit writes only its own folder (own)")
    for name in spec.read:
        if name in WRITE_PLACES:
            problems.append(f"reach.read: {name!r} is a folder the unit writes; name it under write")
    return problems


@dataclass(frozen=True)
class Reach:
    """One instance's reach: the folders it reads and writes (as configured, not resolved through
    links: the jail binds each at its resolved location and recreates the spelling) and the store
    role it holds in each store it names, as ``(store, role)`` pairs (hashable, like the definition)."""

    read: tuple[Path, ...]
    write: tuple[Path, ...]
    stores: tuple[tuple[str, str], ...] = ()


def resolve_reach(definition: Any, *, run_id: str, instance: str) -> Reach:
    """``definition``'s reach for ``instance`` of run ``run_id``: its places' folders, then its own
    toolkits' checkouts (read), each folder once, in order."""
    from auto_research.toolkit_contract import toolkits

    spec = definition.reach
    context = ReachContext(run_id=run_id, instance=instance)
    read = [path for name in spec.read for path in PLACES[name](context)]
    declared = set(definition.toolkits)
    if declared:
        read += [contract.root for contract in toolkits() if contract.name in declared]
    write = [path for name in spec.write for path in PLACES[name](context)]
    return Reach(read=tuple(dict.fromkeys(read)), write=tuple(dict.fromkeys(write)), stores=tuple(spec.stores))


def repo_root() -> Path:
    """The repository holding this code (``auto_research``): in no unit's reach."""
    from auto_research.config_paths import repo_config_dir

    return repo_config_dir().parent.resolve()


def _jail_roots() -> list[tuple[str, Path]]:
    """The folders the jails bind from the configuration until each unit's reach replaces them (step 3,
    L1c: ``sandbox.jail.configured_roots``): ``agent_fs_allow`` and ``agent_fs_readonly``, without the
    host ``/tmp``, which every jailed process replaces with a private one."""
    from auto_research.env import _orch_config

    config = _orch_config()
    host_tmp = Path("/tmp").resolve()
    return [(key, Path(str(entry)).expanduser()) for key in ("agent_fs_allow", "agent_fs_readonly")
            for entry in (config.get(key) or []) if Path(str(entry)).expanduser().resolve() != host_tmp]


def check_reach_excludes_repo() -> None:
    """Launch preflight ``reach_excludes_repo``: no folder a unit's processes may be given equals,
    contains or lies inside this repository, so its code and governance files (CLAUDE.md §2, §4) are
    absent from every unit's jail by construction. Checked: every definition's reach, resolved for a
    stand-in run (``preflight``; a run's folders all lie in the runs folder, which the check covers
    whenever a definition names it), and the configured roots the jails bind until the reach replaces
    them (:func:`_jail_roots`)."""
    from auto_research.units.definitions import load_definitions

    repo = repo_root()
    named: list[tuple[str, Path]] = []
    for name, definition in sorted(load_definitions().items()):
        reach = resolve_reach(definition, run_id="preflight", instance=name)
        named += [(name, path) for path in dict.fromkeys((*reach.read, *reach.write))]
    named += _jail_roots()
    problems: list[str] = []
    for owner, path in named:
        folder = path.resolve()
        if folder == repo:
            problems.append(f"{owner}: {path} is this repository ({repo})")
        elif repo.is_relative_to(folder):
            problems.append(f"{owner}: {path} holds this repository ({repo})")
        elif folder.is_relative_to(repo):
            problems.append(f"{owner}: {path} lies inside this repository ({repo})")
    if problems:
        raise ValueError("a unit's reach would include the orchestration repository: " + "; ".join(problems)
                         + ". Move the runtime dir, the papers folder, the toolkit or the agent_fs_allow / "
                         "agent_fs_readonly entry outside it.")


__all__ = [
    "PLACES",
    "WRITE_PLACES",
    "Reach",
    "ReachContext",
    "check_reach_excludes_repo",
    "reach_problems",
    "repo_root",
    "resolve_reach",
]

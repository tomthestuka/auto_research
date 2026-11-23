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

#: The places whose folders the runtime owns, made before a unit's processes start
#: (:func:`make_runtime_roots`): a jail binds a root only if it exists when the process starts, so one
#: made later would stay invisible to that process. ``toolkits`` and ``software`` are not the
#: runtime's: each must exist at launch (the preflight checks the toolkits).
RUNTIME_PLACES: frozenset[str] = frozenset({"run", "runs", "papers", "own"})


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
    links: the jail binds each at its resolved location and recreates the spelling), the store
    role it holds in each store it names, as ``(store, role)`` pairs (hashable, like the definition),
    whether its REPL and shell reach the network (``sandbox.jail.unit_policy``), and the environments
    it may use besides its default one (``"all"``: every one its catalogue lists;
    ``sandbox.persistent.PersistentSandbox``). The defaults are what a unit held before step 5."""

    read: tuple[Path, ...]
    write: tuple[Path, ...]
    stores: tuple[tuple[str, str], ...] = ()
    network: bool = True
    environments: tuple[str, ...] | str = "all"

    def allows_environment(self, name: str) -> bool:
        """Whether the unit may use the environment ``name`` (its default one is always its own)."""
        return self.environments == "all" or name in self.environments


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
    return Reach(read=tuple(dict.fromkeys(read)), write=tuple(dict.fromkeys(write)), stores=tuple(spec.stores),
                 network=spec.network, environments=spec.environments)


@dataclass(frozen=True)
class RunScope:
    """The run's global scope (CLAUDE.md §9.3.5, user ruling 2026-11-22): what any unit of the run,
    starting or spawned, may name in its reach, whatever its parent holds. Places by name (each
    resolved per instance, so a child's ``own`` is its own folder), the environments by name as the
    catalogue lists them, and whether the run allows the network."""

    read: frozenset[str]
    write: frozenset[str]
    network: bool
    environments: frozenset[str]


def run_scope(config: Mapping[str, Any] | None = None) -> RunScope:
    """The run's scope from its configuration: every place (each resolves to what the run configures:
    its workspace, the papers folder, the toolkit checkouts, ``agent_fs_readonly``), the environments
    its declared toolkits define (``ar-<name>`` for each ``envs/<name>/``) and the human environments
    (``human_envs``), and the network (nothing configures it off for a run today). ``config``: the
    toolkits and human environments are read from it; default the process's bound contract and the
    configured ``orchestration.yaml``. Today every place and the network are always in scope (no
    configuration narrows them), so a reach can lie beyond the run only by its environments."""
    from auto_research.env import _orch_config, human_environments
    from auto_research.toolkit_contract import environment_names, toolkits

    declared = toolkits(dict(config)) if config is not None else toolkits()
    config = dict(config) if config is not None else _orch_config()
    environments = {f"ar-{name}" for contract in declared for name in environment_names(contract)}
    return RunScope(read=frozenset(PLACES) - WRITE_PLACES, write=WRITE_PLACES, network=True,
                    environments=frozenset(environments | set(human_environments(config))))


def reach_beyond(spec: Any, scope: RunScope) -> list[str]:
    """Every part of ``spec`` (a ``ReachSpec``) beyond the run's ``scope``, each as ``reach.<field>: why``;
    ``environments: all`` asks for the run's own, so lies within it."""
    problems = [f"reach.{where}: {name!r} is beyond the run's scope ({', '.join(sorted(allowed)) or 'none'})"
                for where, names, allowed in (("read", spec.read, scope.read), ("write", spec.write, scope.write))
                for name in names if name not in allowed]
    if spec.network and not scope.network:
        problems.append("reach.network: the run allows no network")
    if spec.environments != "all":
        problems += [f"reach.environments: {name!r} is not an environment of the run "
                     f"({', '.join(sorted(scope.environments)) or 'none'})"
                     for name in spec.environments if name not in scope.environments]
    return problems


def make_runtime_roots(definition: Any, *, run_id: str, instance: str) -> None:
    """Make every folder of ``definition``'s reach the runtime owns (:data:`RUNTIME_PLACES`) for
    ``instance`` of run ``run_id``, so each is bound when the unit's processes start."""
    context = ReachContext(run_id=run_id, instance=instance)
    for name in (*definition.reach.read, *definition.reach.write):
        if name in RUNTIME_PLACES:
            for path in PLACES[name](context):
                path.mkdir(parents=True, exist_ok=True)


def repo_root() -> Path:
    """The repository holding this code (``auto_research``): in no unit's reach."""
    from auto_research.config_paths import repo_config_dir

    return repo_config_dir().parent.resolve()


#: The places whose folders do not depend on the run or the instance (``runs`` holds every ``run``
#: and ``own``): what a jail outside any unit binds (``sandbox.jail.configured_roots``).
STANDING_PLACES: tuple[str, ...] = ("runs", "papers", "toolkits", "software")


def standing_roots(places: tuple[str, ...] = STANDING_PLACES) -> list[tuple[str, Path]]:
    """Every folder a place of ``places`` (default all of :data:`STANDING_PLACES`: the runs folder,
    the papers, the toolkit checkouts, the analysis software) may resolve to for any run and
    instance, as ``(place, folder)``."""
    context = ReachContext(run_id="-", instance="-")
    return [(name, path) for name in places for path in PLACES[name](context)]


def check_reach_excludes_repo(definitions: Mapping[str, Any] | None = None) -> None:
    """Launch preflight ``reach_excludes_repo``: no folder a unit's processes may be given equals,
    contains or lies inside this repository, so its code and governance files (CLAUDE.md §2, §4) are
    absent from every unit's jail by construction. Checked: every definition's reach, resolved for a
    stand-in run (``preflight``; a run's folders all lie in the runs folder, which the check covers
    whenever a definition names it), and every folder a place may resolve to (:func:`standing_roots`,
    which a jail outside any unit binds). ``definitions``: by name or instance (a run's seats,
    ``units.seats.seat_definitions``), default every definition in the configuration."""
    from auto_research.units.definitions import load_definitions

    repo = repo_root()
    named: list[tuple[str, Path]] = []
    for name, definition in sorted((load_definitions() if definitions is None else definitions).items()):
        reach = resolve_reach(definition, run_id="preflight", instance=name)
        named += [(name, path) for path in dict.fromkeys((*reach.read, *reach.write))]
    named += [(f"place {name}", path) for name, path in standing_roots()]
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
                         + ". Move the runtime dir, the papers folder, the toolkit or the agent_fs_readonly "
                         "entry outside it.")


def check_reach_excludes_other_toolkits(definitions: Mapping[str, Any] | None = None) -> None:
    """Launch preflight ``reach_excludes_other_toolkits``: no folder an executing unit reads equals or
    holds a declared toolkit's checkout the unit does not name (a ``software`` entry over a toolkit's
    parent would hand a worker another toolkit's code and its own tools' sources). Checked on every
    definition's reach, resolved for a stand-in run as :func:`check_reach_excludes_repo` does. The
    ``runs`` place holds the coding pipeline's authoring worktrees (``<run>/authoring``), a residual.
    ``definitions``: as :func:`check_reach_excludes_repo`'s."""
    from auto_research.toolkit_contract import toolkits
    from auto_research.units.definitions import load_definitions

    problems: list[str] = []
    for name, definition in sorted((load_definitions() if definitions is None else definitions).items()):
        if not definition.execution:
            continue
        reach = resolve_reach(definition, run_id="preflight", instance=name)
        for contract in toolkits():
            if contract.name in definition.toolkits:
                continue
            checkout = contract.root.resolve()
            problems += [f"{name}: {path} {'is' if path.resolve() == checkout else 'holds'} toolkit "
                         f"{contract.name}'s checkout ({checkout})" for path in reach.read
                         if checkout.is_relative_to(path.resolve())]
    if problems:
        raise ValueError("an executing unit's reach would include a toolkit it does not name: " + "; ".join(problems)
                         + ". Move that toolkit, or the agent_fs_readonly entry, so neither holds the other.")


__all__ = [
    "PLACES",
    "RUNTIME_PLACES",
    "STANDING_PLACES",
    "WRITE_PLACES",
    "Reach",
    "ReachContext",
    "RunScope",
    "check_reach_excludes_other_toolkits",
    "check_reach_excludes_repo",
    "make_runtime_roots",
    "reach_beyond",
    "reach_problems",
    "repo_root",
    "resolve_reach",
    "run_scope",
    "standing_roots",
]

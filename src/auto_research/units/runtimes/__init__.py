"""The agent runtimes a unit may run on besides ``auto_research`` (Phase 3 step 3, rows AC and AO).

Each module is one runtime's adapter onto ``harness.runtime.Runtime``, registered by package name in
``units.runtime.RUNTIMES``: ``claude_agent_sdk`` (claude-agent-sdk), ``openai_codex`` (openai-codex).
What they share sits here:

- :data:`BASIC_TOOLS`: our tool names a runtime's own basic tools replace (ruling R6: read, edit,
  web and shell are the runtime's, used as they are; their calls are logs);
- :func:`agent_jail`: the jail of the runtime's process for one unit instance, over the unit's reach
  (CLAUDE.md §9.2's reach wall): what it reads and writes, its unit's ``/tmp``, a home of its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from auto_research.units.definitions import EXECUTION_TOOLS, TOOL_SETS

#: Our tools a runtime's basic tools replace (R6): ``read_file`` and ``list_dir`` (its read and
#: shell), ``web_search`` and ``web_fetch`` (its web), the shell server's ``bash_exec`` and
#: ``list_dir`` (its shell). The door serves none of them to a runtime that has its own.
BASIC_TOOLS: frozenset[str] = frozenset(
    {*TOOL_SETS["read_file"], *TOOL_SETS["list_dir"], *TOOL_SETS["web"], *EXECUTION_TOOLS[:2]})

#: The tool sets a runtime's basic tools replace (R6), by the names a definition gives them; the
#: execution's shell and listing besides. A tool another set also holds stays ours there (the
#: librarian's ``literature`` keeps its ``web_fetch``).
BASIC_SETS: tuple[str, ...] = ("read_file", "list_dir", "web")


def basic_tools(definition: Any) -> frozenset[str]:
    """Our tools ``definition``'s unit holds that a runtime's own replace (its door omits them): the
    tools of its basic sets (:data:`BASIC_SETS`), and the shell server's ``bash_exec`` and
    ``list_dir`` when it executes; never a tool by its bare name."""
    names = {tool for name in definition.tool_sets if name in BASIC_SETS for tool in TOOL_SETS[name]}
    return frozenset(names | (set(EXECUTION_TOOLS[:2]) if definition.execution else set()))


def note_tools(definition: Any) -> frozenset[str]:
    """What a unit's runtime note is rendered for (``agents.prompts.render_note``): its basic tools
    (:func:`basic_tools`), ``use_env`` when it executes, and ``read_paper`` when a set of its holds it
    (a runtime may hand a paper over its own way)."""
    held = {tool for name in definition.tool_sets for tool in TOOL_SETS.get(name, ())}
    return (basic_tools(definition) | (frozenset({"use_env"}) if definition.execution else frozenset())
            | (frozenset({"read_paper"}) & held))


@dataclass(frozen=True)
class AgentJail:
    """The runtime process's jail (``sandbox.jail.JailPolicy``), its home on the host (bound at
    ``policy.home_at`` inside) and the working folder it starts in (a path inside the jail)."""

    policy: Any
    home: Path
    cwd: str


def agent_jail(unit: Any, *, label: str) -> AgentJail:
    """The jail of the runtime process of ``unit`` (``jail.unit_policy(kind="agent")``): the unit's
    reach read (its writable folders and its toolkits included) and its ``write`` places writable
    (``units.wiring.unit_reach``, which makes the runtime-owned folders first), its unit's ``/tmp``
    (``units.wiring.unit_tmp``, shared with its REPL and shell), a home of its own kept in the run
    folder (:func:`session_home`; an SDK keeps its transcript and state there), network on (the
    model API). The working folder is the unit's own folder when it writes one, else its home. The run is the unit's monitor's, the instance its ``agent_key``."""
    from auto_research.units.wiring import unit_reach, unit_tmp
    from auto_research.sandbox import jail
    from auto_research.sandbox.workspace import agent_dir
    from auto_research.toolkit_contract import toolkits

    run_id = getattr(getattr(unit, "monitor", None), "run_id", None)
    instance = getattr(unit, "agent_key", None) or unit.role
    if not run_id:
        raise RuntimeError(f"{instance}: a unit's runtime process runs inside a run (its monitor names none)")
    reach = unit_reach(unit, run_id=run_id, instance=instance)
    if reach is None:
        raise RuntimeError(f"{instance}: only a unit has a reach to jail its runtime in")
    declared = set(unit.definition.toolkits)
    roots = tuple(str(c.root) for c in toolkits() if c.name in declared) if declared else ()
    home = session_home(run_id, instance)
    policy = jail.unit_policy(
        kind="agent", read=(*map(str, reach.read), *map(str, reach.write)), write=tuple(map(str, reach.write)),
        toolkits=roots, tmp=unit_tmp(run_id, instance), home=home, label=f"{label}-{instance}",
    )
    cwd = str(reach.write[0]) if reach.write else (policy.home_at or str(home))
    return AgentJail(policy=policy, home=home, cwd=cwd)


def prune_home(home: Path, keep: Any) -> None:
    """Empty ``home`` of everything but what ``keep(home, relative path) -> bool`` keeps (a kept folder
    whole), before a session's process starts there: what an earlier process of the unit wrote in
    its home (a runtime's settings, hooks, instructions, memories) never reaches the next one, which
    starts as on a fresh home; only the session records a resume reads stay (step 5 R2e). A folder
    left empty goes; a link is removed, never followed."""
    def visit(folder: Path) -> None:
        for entry in list(folder.iterdir()):
            if keep(home, entry.relative_to(home)):
                continue
            if entry.is_dir() and not entry.is_symlink():
                visit(entry)
                if not any(entry.iterdir()):
                    entry.rmdir()
            else:
                entry.unlink()

    if home.is_dir() and not home.is_symlink():
        visit(home)


#: The run folder's sub-folder holding the SDK sessions' homes (step 5 R2e, ruling 2026-11-23: the run
#: folder). Its name starts with a dot, which no instance's path segment may (``units.run``), so it
#: lies in no unit's own folder, the only place a unit writes.
SESSIONS_FOLDER = ".sessions"


def session_home(run_id: str, instance: str) -> Path:
    """The home of ``instance``'s SDK sessions (``<run folder>/.sessions/<instance>``, mode 0700):
    every session of the instance runs in it, and it is kept when a session closes, so a run that
    stopped resumes the session from what it left there (Claude's transcript, Codex's rollout and
    state). Inside the run folder, so the reach of a unit reading ``run`` or ``runs`` shows it
    read-only (ruling 2026-11-23); in no unit's write place."""
    from auto_research.sandbox.workspace import run_dir

    home = run_dir(run_id) / SESSIONS_FOLDER / instance
    home.mkdir(parents=True, exist_ok=True)
    home.chmod(0o700)
    return home


def agent_launcher(unit: Any, member: Any, binary: str, policy: Any, folder: Path,
                   env: dict[str, str], *, name: str = "agent-jailed",
                   credential: Any = None) -> tuple[Path, dict[str, str]]:
    """The launcher of ``unit``'s SDK process (``sandbox.jail.launcher``, written in ``folder``, a
    runtime-owned folder outside the jail) and the environment the SDK hands it (``env`` and what
    the unit's environment adds), keeping the member's pass-list (``agent_env.agent_env_names``) for
    ``credential`` (``models.logins.Credential``; under a login the key variable is not kept, row AUTH).

    Ruling (a), 2026-11-22: an executing unit's SDK process starts in the unit's default environment,
    the ``Environment`` its REPL and ``bash_exec`` shell run in (``unit.sandbox``), so the runtime's
    own shell runs there too: the environment's folders bound read-only, as for the shell; a
    pipeline environment's activation sourced inside the jail before the binary starts
    (``envs.in_environment``, the shell's launcher: a clean start keeping the pass-list, the
    environment's ``bin`` first on ``PATH``, the toolkit on ``PYTHONPATH``); a human environment's
    activation sourced clean here and handed over with the toolkit on ``PYTHONPATH``. A unit that
    does not execute starts the binary as it is."""
    import dataclasses
    import os
    import shlex

    from auto_research.sandbox import jail
    from auto_research.sandbox.agent_env import agent_env_names

    env = dict(env)
    sandbox = getattr(unit, "sandbox", None) if unit.definition.execution else None
    environment = getattr(sandbox, "environment", None)
    if environment is None:
        keep = agent_env_names(member, sets=env, credential=credential)
        return jail.launcher(folder / name, binary, policy, pass_env=keep), env
    from auto_research.units.wiring import environment_binds

    root = Path(sandbox._toolkit_root)
    # The other environments its shell may switch to: those its reach names (``environment_binds``;
    # the sandbox's catalogue is already limited to them).
    built = environment_binds(sandbox.reach, environment, sandbox.environments)
    resolved = str(Path(binary).resolve())
    ro = (*(str(f) for f in (environment.prefix, environment.activate, environment.boot) if f is not None),
          *map(str, built), str(Path(resolved).parent))
    policy = dataclasses.replace(policy, ro=tuple(dict.fromkeys((*policy.ro, *ro))))
    if environment.owner != "pipeline":
        base = dataclasses.replace(environment, owner="human").activation_env()
        existing = base.get("PYTHONPATH", "")
        env.update(base)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(root), str(root.parent), existing]))
        keep = agent_env_names(member, sets=env, credential=credential)
        return jail.launcher(folder / name, binary, policy, pass_env=keep), env
    from auto_research.sandbox.envs import in_environment

    keep = agent_env_names(member, sets=env, credential=credential)
    script = in_environment(environment, f'exec {shlex.quote(resolved)} "$@"', root, pass_args=True,
                            keep=tuple(k for k in keep if k not in ("PATH", "HOME")), quiet=True)
    wrapper = folder / f"{name}-in-env"
    tmp = wrapper.with_name(f".{wrapper.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o755)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("#!/bin/bash\n" + script + "\n")
        os.fchmod(handle.fileno(), 0o755)
    os.replace(tmp, wrapper)
    return jail.launcher(folder / name, str(wrapper), policy, pass_env=keep), env


__all__ = ["AgentJail", "BASIC_SETS", "BASIC_TOOLS", "SESSIONS_FOLDER", "agent_jail", "agent_launcher", "basic_tools",
           "note_tools", "prune_home", "session_home"]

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
    (``graph.runtime.unit_reach``, which makes the runtime-owned folders first), its unit's ``/tmp``
    (``graph.runtime.unit_tmp``, shared with its REPL and shell), a home of its own on local disk
    (an SDK keeps a SQLite state there), network on (the model API). The working folder is the
    unit's own folder when it writes one, else its home. The run is the unit's monitor's, the
    instance its ``agent_key``."""
    from auto_research.graph.runtime import unit_reach, unit_tmp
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
    home = jail.private_tmp("agent-home", agent_dir(run_id, instance))
    policy = jail.unit_policy(
        kind="agent", read=(*map(str, reach.read), *map(str, reach.write)), write=tuple(map(str, reach.write)),
        toolkits=roots, tmp=unit_tmp(run_id, instance), home=home, label=f"{label}-{instance}",
    )
    cwd = str(reach.write[0]) if reach.write else (policy.home_at or str(home))
    return AgentJail(policy=policy, home=home, cwd=cwd)


def agent_launcher(unit: Any, member: Any, binary: str, policy: Any, folder: Path,
                   env: dict[str, str], *, name: str = "agent-jailed") -> tuple[Path, dict[str, str]]:
    """The launcher of ``unit``'s SDK process (``sandbox.jail.launcher``, written in ``folder``, a
    runtime-owned folder outside the jail) and the environment the SDK hands it (``env`` and what
    the unit's environment adds), keeping the member's pass-list (``agent_env.agent_env_names``).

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
        return jail.launcher(folder / name, binary, policy, pass_env=agent_env_names(member, sets=env)), env
    from auto_research.env import agent_conda_dir

    root = Path(sandbox._toolkit_root)
    built = [agent_conda_dir() / "envs", agent_conda_dir() / "activation"]
    for built_folder in built:
        built_folder.mkdir(parents=True, exist_ok=True)
    resolved = str(Path(binary).resolve())
    ro = (*(str(f) for f in (environment.prefix, environment.activate, environment.boot) if f is not None),
          *map(str, built), str(Path(resolved).parent))
    policy = dataclasses.replace(policy, ro=tuple(dict.fromkeys((*policy.ro, *ro))))
    if environment.owner != "pipeline":
        base = dataclasses.replace(environment, owner="human").activation_env()
        existing = base.get("PYTHONPATH", "")
        env.update(base)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(root), str(root.parent), existing]))
        return jail.launcher(folder / name, binary, policy, pass_env=agent_env_names(member, sets=env)), env
    from auto_research.sandbox.envs import in_environment

    keep = agent_env_names(member, sets=env)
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


__all__ = ["AgentJail", "BASIC_SETS", "BASIC_TOOLS", "agent_jail", "agent_launcher", "basic_tools", "note_tools"]

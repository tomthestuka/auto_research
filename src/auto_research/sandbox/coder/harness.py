"""Which author harness may drive which vendor, and whether this machine can run it.

The ``coder`` role names both a model and the harness that drives it (CLAUDE.md §6/§9.3). A
harness speaks exactly one wire dialect, so not every pairing exists: the Claude Agent SDK talks
the Anthropic ``/v1/messages`` dialect, the Codex app-server talks the OpenAI Responses API, and a
vendor is reachable by a harness only if it publishes an endpoint in that dialect. The legal pairs
are therefore a table, with each row's endpoint taken from that vendor's own documentation, and
both checks below run at launch before any model is constructed.

Verified against vendor documentation on 2026-08-19:

* DeepSeek, Responses — ``https://api.deepseek.com/``
  (api-docs.deepseek.com/guides/responses_api and its Codex integration page, which specifies
  ``wire_api = "responses"``; stateless, so no ``previous_response_id``).
* Z.AI GLM, Responses — ``https://api.z.ai/api/v1`` (docs.z.ai/devpack/tool/codex, which states
  Codex requires a dedicated Responses endpoint).
* Alibaba Model Studio (Qwen), Responses — ``https://dashscope-intl.aliyuncs.com/compatible-mode/v1``
  (the Singapore pay-as-you-go host of ``.../model-studio/base-url``). **Confirmed correct
  2026-08-24** after being doubted: the key class is what decides the host, and only a
  pay-as-you-go key belongs here. The Coding Plan lives at
  ``coding-intl.dashscope.aliyuncs.com/v1``, where ``/responses`` **404s** — that plan serves Chat
  Completions only, so it can drive neither this harness nor the chat adapter, which generalises
  the ``sk-sp-`` trap below to its ``sk-mr-`` keys.

Two absences are structural: Anthropic publishes no Responses endpoint, and OpenAI no
Anthropic-dialect one.

Not every present row is proven: :data:`UNVERIFIED_PAIRINGS` marks the ones this project has
never run against the real service, and ``check_coder_harness_supported`` warns at launch when the
configured coder is one of them.

**Three further pairs are documented by their vendors but deliberately absent here** (2026-08-19):
DeepSeek, Z.AI and Alibaba Model Studio each publish an **Anthropic-dialect** endpoint intended for
Claude Code (``/anthropic``, ``/api/anthropic``, ``/apps/anthropic``), so ``claude-agent-sdk`` could in
principle drive those models. The backend does not wire it: ``claude-agent-sdk`` sets no
``ANTHROPIC_BASE_URL``/``ANTHROPIC_AUTH_TOKEN`` and no ``ANTHROPIC_DEFAULT_*_MODEL`` mapping, so a
member naming one of those pairs would silently author on Claude instead. The table lists only what
the code can do; add the row together with the wiring, never before it.
"""

from __future__ import annotations


import os
from typing import Any

from auto_research.models.types import RoleModelConfig


# (provider, harness) -> the endpoint that vendor documents for that harness, or None when the
# harness is native to it and needs no override. A pair absent from this table does not exist.
HARNESS_ENDPOINTS: dict[tuple[str, str], str | None] = {
    ("anthropic", "claude-agent-sdk"): None,
    ("openai", "openai-codex"): None,
    ("deepseek", "openai-codex"): "https://api.deepseek.com/",
    ("zai", "openai-codex"): "https://api.z.ai/api/v1",
    # NOT LIVE TESTED — see UNVERIFIED_PAIRINGS below.
    ("dashscope", "openai-codex"): "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
}

# Pairings the vendor documents and this project has **never exercised live**. Configuring one is
# allowed — the endpoint and the wire dialect are right — but nothing here has been proven against
# the real service, so the launch says so rather than implying coverage it does not have.
#
# ``("dashscope", "openai-codex")``: every attempt returned HTTP 400 ``AccessDenied.Unpurchased``
# ("Access to app denied. Please make sure you are eligible for using the app") on 2026-08-19,
# across three models and all three documented hosts. The key was recognised by the
# pay-as-you-go host (the CN and token-plan hosts answered ``InvalidApiKey``), so the wiring was
# right and the account was not entitled: QwenCloud gates pay-as-you-go on a *complete* billing
# profile (payment method **plus** name, address and phone verification), not on buying credits.
# Two traps for whoever finishes this: the Coding Plan issues ``sk-sp-…`` keys on an endpoint that
# speaks Chat Completions only, which current Codex versions refuse; and the Token Plan uses both
# a different key and a different host, so its ``base_url`` differs from the row above.
UNVERIFIED_PAIRINGS: dict[tuple[str, str], str] = {
    ("dashscope", "openai-codex"): (
        "never exercised live: as of 2026-08-19 the account was not entitled "
        "(HTTP 400 AccessDenied.Unpurchased on every model and host). The wiring is the endpoint "
        "Alibaba Model Studio documents for Codex, but nothing has run through it"
    ),
}

HARNESS_DIALECT: dict[str, str] = {
    "claude-agent-sdk": "the Anthropic /v1/messages dialect",
    "openai-codex": "the OpenAI Responses API",
}

#: The coding pipelines a ``coder`` member's ``harness:`` selects (design K §4.1, row K9): runtime
#: package → ``"module:class"`` of an implementation of ``backend.CodingPipeline``, imported on use, so
#: the contract module imports none of them. A pipeline is added by one row here, with its contract
#: suite green (``tests/test_pipeline_contract.py``); launch refuses one that does not conform
#: (:func:`check_pipeline_conformance`).
PIPELINES: dict[str, str] = {
    "claude-agent-sdk": "auto_research.sandbox.coder.claude_sdk:ClaudeSdkBackend",
    "openai-codex": "auto_research.sandbox.coder.codex_sdk:CodexBackend",
}


def pipeline_class(runtime: str) -> type:
    """The implementation :data:`PIPELINES` registers as ``runtime``, imported; raises ``ValueError``
    naming the registered ones when there is none."""
    import importlib

    target = PIPELINES.get(runtime)
    if target is None:
        raise ValueError(f"no coding pipeline is registered as {runtime!r} (registered: "
                         f"{', '.join(sorted(PIPELINES))})")
    module, _, attribute = target.partition(":")
    return getattr(importlib.import_module(module), attribute)


def coder_member() -> RoleModelConfig:
    """The single configured ``coder`` member.

    One harness drives one model, so the role carries exactly one member; a second would be
    silently ignored by everything that reads ``handles[0]``.
    """
    from auto_research.models import resolve

    handles = resolve("coder").handles
    if len(handles) != 1:
        raise ValueError(
            f"the coder role has {len(handles)} members; it takes exactly one, because one "
            "author harness drives one model. Keep the member you want in "
            "`config/models.yaml: roles.coder.members` and remove the rest."
        )
    return handles[0].config


def check_unit_runtimes(definitions: Any = None) -> list[str]:
    """Each unit's members may name only a registered unit runtime it can run on (`units.runtime.RUNTIMES`,
    rows AC, AO; step 3 DR3), paired with a provider that runtime speaks: a unit granted the coding
    pipeline (the pipeline's own rule, :func:`pipeline_runtime_problem`), and every role that is not
    a unit (the co-lead, the status monitor), runs on our own loop. ``definitions``: by name or instance (a run's seats, ``units.seats.seat_definitions``: their
    own ``model`` roles), default every definition in the configuration and every starting seat of the
    launch (``units.definitions.launch_definitions``; then a role no definition uses is checked as no unit). Raises ``ValueError`` naming the member and the role. Returns the
    cautions on pairings never exercised live (:data:`UNVERIFIED_PAIRINGS`), for the launch to warn."""
    from auto_research.models import load_registry, split_model
    from auto_research.units.runtime import OWN_RUNTIME

    roles = load_registry().config.roles
    templates = definitions is None
    cautions: list[str] = []
    users: dict[str, list[Any]] | None = None
    for role, group in roles.items():
        if role == "coder":
            continue
        for other in group.members:
            if other.runtime == OWN_RUNTIME:
                continue
            if users is None:  # read only when a member names another runtime
                if templates:  # each template and each starting seat of the launch (its edits applied)
                    from auto_research.units.definitions import launch_definitions

                    definitions = launch_definitions()
                users = {}
                for definition in definitions.values():
                    users.setdefault(split_model(definition.model)[0], []).append(definition)
            # The definitions running this member: those naming its role, or it as `<role>/<member>`.
            running = [d for d in users.get(role, ()) if split_model(d.model)[1] in (None, other.name)]
            if not running:
                if not templates or users.get(role):
                    continue  # no seat runs on this member
                raise ValueError(
                    f"the member {other.name!r} of role {role!r} names the runtime "
                    f"{other.runtime!r}; {role} is no unit and runs on `{OWN_RUNTIME}`. "
                    "Remove `harness:` from it in `config/models.yaml`.")
            for definition in running:
                if definition.author_toolkit:
                    raise ValueError(pipeline_runtime_problem(definition) or "")
            problem = member_runtime_problem(role, other)
            if problem is not None:
                raise ValueError(problem)
            unverified = UNVERIFIED_PAIRINGS.get((other.provider, other.runtime))
            if unverified:
                cautions.append(f"the member {other.name!r} of role {role!r} pairs "
                                f"{other.provider}+{other.runtime}, which is {unverified}")
    return cautions


def member_runtime_problem(role: str, member: RoleModelConfig) -> str | None:
    """Why a unit cannot run on ``member`` (of ``role``) through the runtime it names, or ``None``: the
    runtime is our own loop, or a registered unit runtime (``units.runtime.RUNTIMES``) paired with a
    provider it speaks, naming the endpoint a non-native pair needs and holding the key variable it
    names. Checked at launch (:func:`check_unit_runtimes`) and at spawn (``units.spawn``, row 6a M)."""
    from auto_research.units.runtime import OWN_RUNTIME, RUNTIMES

    if member.runtime == OWN_RUNTIME:
        return None
    fix = "Remove `harness:` from it in `config/models.yaml`."
    if member.runtime not in RUNTIMES:
        return (f"the member {member.name!r} of role {role!r} names the runtime "
                f"{member.runtime!r}, which no unit runtime serves yet (registered: "
                f"{', '.join(sorted(RUNTIMES)) or 'none'}). {fix}")
    if (member.provider, member.runtime) not in HARNESS_ENDPOINTS:
        return (f"the member {member.name!r} of role {role!r} pairs {member.provider} with "
                f"{member.runtime}, which does not exist: {member.runtime} speaks "
                f"{HARNESS_DIALECT.get(member.runtime, 'one wire dialect')}. {fix}")
    documented = HARNESS_ENDPOINTS[(member.provider, member.runtime)]
    if documented is not None and not member.base_url:
        return (f"the member {member.name!r} of role {role!r} pairs {member.provider} with "
                f"{member.runtime}, which needs an explicit endpoint. Add `base_url: {documented}` "
                f"(the endpoint {member.provider} documents for {member.runtime}) to it in "
                "`config/models.yaml`.")
    if member.key_env and not os.environ.get(member.key_env):
        return (f"the member {member.name!r} of role {role!r} authenticates from ${member.key_env}, "
                f"which is unset. Add {member.key_env} to `.env` (and to `.env.example`).")
    return None


def pipeline_runtime_problem(definition: Any) -> str | None:
    """Why a unit of ``definition`` cannot hold its coding pipeline grant on its model role's members,
    or ``None``: the pipeline's own rule (row K6; row K10 lifts it, CLAUDE.md §9.10) that its holder runs on our loop
    (``auto_research``), since the chain cuts each closed link out of the holder's message list, which
    an SDK session does not expose (row K10 lifts it). Checked at launch (:func:`check_unit_runtimes`)
    and at spawn (``units.spawn``)."""
    from auto_research.models import resolve
    from auto_research.units.runtime import OWN_RUNTIME

    if not getattr(definition, "author_toolkit", None):
        return None
    try:
        group = resolve(definition.model)  # a role's members, or the one member a seat or spawn named
    except KeyError:
        return None  # an unknown model is the definition check's to name
    for member in (handle.config for handle in group.handles):
        if member.runtime != OWN_RUNTIME:
            return (f"the member {member.name!r} of role {group.role!r} names the runtime "
                    f"{member.runtime!r}; a unit holding the coding pipeline ({definition.name}) runs on "
                    f"`{OWN_RUNTIME}`, the runtime whose loop the pipeline's link cut edits. Remove "
                    "`harness:` from it in `config/models.yaml`.")
    return None


def coder_pairing_problem(member: RoleModelConfig) -> str | None:
    """Why the ``coder`` member ``member`` cannot drive its pipeline, or ``None``: it names an SDK
    runtime, its (provider, runtime) pair exists, a non-native pair names its endpoint, and the key
    variable it names is set."""
    harness = member.runtime
    if harness == "auto_research":
        legal = ", ".join(sorted({h for _, h in HARNESS_ENDPOINTS}))
        return (f"the coder member {member.name!r} names no SDK runtime. Add `harness: <{legal}>` to "
                "it in `config/models.yaml`: the runtime is what drives the author process, and it is "
                "not inferable from the model id.")
    key = (member.provider, harness)
    if key not in HARNESS_ENDPOINTS:
        supported = ", ".join(f"{provider}+{name}" for provider, name in sorted(HARNESS_ENDPOINTS))
        return (f"the coder pairing {member.provider}+{harness} does not exist: {harness} speaks "
                f"{HARNESS_DIALECT.get(harness, 'one wire dialect')} and {member.provider} publishes "
                f"no endpoint in it. Supported pairings: {supported}.")
    documented = HARNESS_ENDPOINTS[key]
    if documented is not None and not member.base_url:
        return (f"the coder member {member.name!r} pairs {member.provider} with {harness}, which "
                f"needs an explicit endpoint. Add `base_url: {documented}` (the endpoint "
                f"{member.provider} documents for {harness}) to it in `config/models.yaml`.")
    if member.key_env and not os.environ.get(member.key_env):
        return (f"the coder member {member.name!r} authenticates from ${member.key_env}, which is "
                f"unset. Add {member.key_env} to `.env` (and to `.env.example` as a documented "
                "requirement) before authoring with this member.")
    return None


def _descendants() -> dict[int, str]:
    """This process's living descendants, ``{pid: command line}``, read from ``/proc`` (a zombie
    counts as gone: it runs nothing)."""
    from pathlib import Path

    parent: dict[int, int] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
            state, ppid = stat[stat.rindex(")") + 2:].split()[:2]
        except (OSError, ValueError):
            continue  # gone meanwhile
        if state not in ("Z", "X"):
            parent[int(entry.name)] = int(ppid)
    found: dict[int, str] = {}
    frontier = [os.getpid()]
    while frontier:
        pid = frontier.pop()
        for child, ppid in parent.items():
            if ppid == pid and child not in found:
                try:
                    command = (Path("/proc") / str(child) / "cmdline").read_bytes()
                except OSError:
                    command = b""
                found[child] = command.replace(b"\0", b" ").decode(errors="replace").strip()
                frontier.append(child)
    return found


async def _probe_problems(implementation: type, member: RoleModelConfig, runtime: str) -> list[str]:
    """Item 4 of ``pipeline_conformance``: ``probe`` reports a name (the runtime it is registered
    as) and a version, and leaves none of the processes it started running (any found is ended)."""
    import asyncio
    import signal
    import tempfile
    from pathlib import Path

    from auto_research.sandbox.coder.backend import PipelineProbe

    before = set(_descendants())
    problems: list[str] = []
    # The leftovers are found and ended inside the home's lifetime: one still writing there would
    # otherwise turn the home's removal into the reported fault and outlive the check.
    with tempfile.TemporaryDirectory(prefix="pipeline-probe-", ignore_cleanup_errors=True) as home:
        try:
            report = await asyncio.wait_for(implementation.probe(member, Path(home)), timeout=120)
        except Exception as exc:  # noqa: BLE001 — a failed probe is the finding
            problems.append(f"its probe failed: {type(exc).__name__}: {exc}")
        else:
            if not isinstance(report, PipelineProbe) or not str(report.version).strip():
                problems.append(f"its probe reported {report!r}, not a PipelineProbe with a version")
            elif report.name != runtime:
                problems.append(f"its probe reports the program {report.name!r}; it is registered "
                                f"as {runtime!r}")
        left: dict[int, str] = {}
        for _ in range(20):  # a process on its way out gets a second to finish
            left = {pid: cmd for pid, cmd in _descendants().items() if pid not in before}
            if not left:
                break
            await asyncio.sleep(0.05)
        for pid in left:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    if left:
        problems.append("its probe left running: " + "; ".join(f"pid {pid} ({cmd or '?'})"
                                                              for pid, cmd in sorted(left.items())))
    return problems


async def check_pipeline_conformance() -> None:
    """Launch preflight ``pipeline_conformance`` (design K §9, row K9), for every coding pipeline a
    seat or template can select (the runtime each ``coder`` member names): (1) it subclasses the
    contract's ``CodingPipeline`` and implements every endpoint with the contract's signature, (2) it
    declares the host services it uses, each one the host offers (``backend.conformance_problems``),
    (3) the member's (provider, runtime) pairing is legal and its key variable set
    (:func:`coder_pairing_problem`), (4) its ``probe`` starts the program in its jail with no model
    call, reports name and version, and leaves nothing running. Raises ``ValueError`` naming each
    member, implementation and problem."""
    from auto_research.models import load_registry
    from auto_research.sandbox.coder.backend import conformance_problems

    group = load_registry().config.roles.get("coder")
    problems: list[str] = []
    for member in (group.members if group is not None else ()):
        found: list[str] = []
        pairing = coder_pairing_problem(member)
        if pairing:
            found.append(pairing)
        target = PIPELINES.get(member.runtime)
        if target is None:
            if not pairing:
                found.append(f"no coding pipeline is registered as {member.runtime!r}")
        else:
            try:
                implementation = pipeline_class(member.runtime)
            except Exception as exc:  # noqa: BLE001 — an unimportable implementation is the finding
                found.append(f"{target} does not import: {type(exc).__name__}: {exc}")
            else:
                shape = conformance_problems(implementation)
                found += shape
                if not shape:
                    found += await _probe_problems(implementation, member, member.runtime)
        problems += [f"coder member {member.name!r} ({target or member.runtime}): {p}" for p in found]
    if problems:
        raise ValueError("; ".join(problems))


def check_coder_harness_supported() -> None:
    """Launch-time preflight: the coder's (provider, harness) pair exists and is configured, and every
    unit's members name a runtime it can run on (:func:`check_unit_runtimes`).

    A pure config check, so a run authoring with an impossible pairing (or with an endpoint or
    API-key variable missing) fails at launch instead of when the author process is spawned.
    """
    cautions = check_unit_runtimes()

    member = coder_member()
    problem = coder_pairing_problem(member)
    if problem:
        raise ValueError(problem)

    # Configured correctly, but never proven against the real service. The launch continues and
    # says so, so a first-time failure reads against a known gap instead of looking like a defect
    # in the authoring flow.
    unverified = UNVERIFIED_PAIRINGS.get((member.provider, member.runtime))
    if unverified:
        cautions.append(f"the coder pairing {member.provider}+{member.runtime} is {unverified}. Authoring "
                        "on it is a first run, not a repeat of a tested path")
    if cautions:
        from auto_research.preflight import PreflightWarning

        raise PreflightWarning("; ".join(cautions) + ".")


def check_coder_harness_available() -> None:
    """Launch-time preflight: the configured harness can actually be launched here.

    Both harnesses drive a CLI subprocess, so a missing binary or an uninstalled SDK is a
    launch-time fact. Discovering it mid-run costs an authoring attempt; discovering it in a
    batch of trials costs one dead session per trial.
    """
    member = coder_member()
    if member.harness == "claude-agent-sdk":
        # Ask the SDK where its own CLI is rather than probing PATH: recent versions ship a
        # bundled binary that `which` cannot see, so a PATH probe rejects a working setup.
        try:
            from claude_agent_sdk._internal.transport.subprocess_cli import (
                SubprocessCLITransport,
            )

            SubprocessCLITransport._find_cli(
                SubprocessCLITransport.__new__(SubprocessCLITransport)
            )
        except Exception as exc:  # noqa: BLE001 — the SDK's own message names the fix
            raise ValueError(f"Claude Agent SDK CLI unavailable: {exc}") from exc
        return

    if member.harness == "openai-codex":
        try:
            import openai_codex  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            raise ValueError(
                "the Codex author harness needs the `openai-codex` SDK: "
                f"{exc}. It is pinned in environment.yml's pip section; run "
                "`conda env update -n auto_research -f environment.yml`."
            ) from exc
        from auto_research.sandbox.coder.codex_bin import resolve_codex_bin

        resolve_codex_bin()  # raises with the fix when the binary is absent

"""The Claude Agent SDK author harness (CLAUDE.md §9.3).

This is the harness Phase 2 was built on: the SDK spawns the `claude` CLI as a subprocess whose
cwd is the toolkit checkout being edited, seeded with `prompts/coder.md` and the brief, holding
its own filesystem gate and the two escalation tools.

Everything here is specific to that SDK. It is one instance of the coding-pipeline contract
(:class:`~auto_research.sandbox.coder.backend.CodingPipeline`); the flow itself is defined over the
working tree, not over this process.

Three wires are worth naming because they are the ones a second harness has to reproduce:

* **Jail** — the SDK's CLI runs inside the OS jail (:func:`_jail_launcher`, ``jail.coder_policy``):
  the allow-list is all it sees, its working tree and its own home all it writes, the member's
  pass-list of variables all it keeps (``agent_env.agent_env_names``), and ``.git`` is
  read-only, so the git ban is the kernel's (§9.9).
* **Escalation** — an in-process SDK MCP server, so the coder's ``message`` tool runs against
  the live lead object and the real HITL connector rather than a copy.
* **Cost** — the SDK reports a session-cumulative dollar figure, so spend enters the run's meter
  as a per-turn delta keyed by session.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Awaitable, Callable

from auto_research.sandbox.coder.backend import (
    CodingPipeline,
    PipelineLaunch,
    PipelineProbe,
    PipelineServices,
    bring_up,
    settle_bring_up,
    run_version,
)
from auto_research.sandbox.coder.events import cap_text, emit, link_of


def _make_escalation_server(
    ask_lead: Callable[..., Awaitable[str]], ask_human: Callable[..., Awaitable[str]],
    env_tools: Any | None = None, *, ci_run: Callable[[], Awaitable[str]] | None = None,
):
    """Build the in-process MCP server exposing the coder's ``message`` tool (§9.7, E12) and, with
    ``env_tools`` (a :class:`~auto_research.sandbox.coder.env_tools.CandidateEnvs`), its environment
    tools (env plan B3c-3); with ``ci_run``, its ``run_ci`` tool."""
    from claude_agent_sdk import create_sdk_mcp_server, tool

    from auto_research.sandbox.coder.escalation_server import MESSAGE_DESCRIPTION, route_message

    _msg_schema = {
        "type": "object",
        "properties": {
            "to": {"type": "string", "enum": ["lead", "human"], "description": "Who receives it."},
            "text": {
                "type": "string",
                "description": "Your text, in Markdown — the ask first, then any needed facts.",
            },
        },
        "required": ["to", "text"],
    }

    @tool("message", MESSAGE_DESCRIPTION, _msg_schema)
    async def _message(args: dict[str, Any]) -> dict[str, Any]:
        answer = await route_message(ask_lead, ask_human, str(args.get("to")), args["text"])
        return {"content": [{"type": "text", "text": answer}]}

    tools = [_message]
    if env_tools is not None:
        from auto_research.sandbox.coder.env_tools import (
            ENV_ACTIVATE_DESCRIPTION, ENV_PIN_DESCRIPTION, ENV_SOLVE_DESCRIPTION,
        )

        def _schema(list_key: str | None, list_description: str = "") -> dict[str, Any]:
            properties: dict[str, Any] = {"env_id": {"type": "string", "description": "The folder name under envs/."}}
            if list_key:
                properties[list_key] = {"type": "array", "items": {"type": "string"}, "description": list_description}
            return {"type": "object", "properties": properties, "required": ["env_id", *([list_key] if list_key else [])]}

        @tool("env_solve", ENV_SOLVE_DESCRIPTION, _schema("specs", "conda-forge package specs."))
        async def _env_solve(args: dict[str, Any]) -> dict[str, Any]:
            text = await env_tools.solve(str(args.get("env_id") or ""), list(args.get("specs") or []))
            return {"content": [{"type": "text", "text": text}]}

        @tool("env_pin_wheels", ENV_PIN_DESCRIPTION, _schema("requirements", "Exact `name==version` requirements."))
        async def _env_pin(args: dict[str, Any]) -> dict[str, Any]:
            text = await env_tools.pin(str(args.get("env_id") or ""), list(args.get("requirements") or []))
            return {"content": [{"type": "text", "text": text}]}

        activate_schema = {"type": "object", "properties": {"env_id": {
            "type": "string", "description": "The folder name under envs/; empty to return to the analysis environment."}}}

        @tool("cand_env_activate", ENV_ACTIVATE_DESCRIPTION, activate_schema)
        async def _env_activate(args: dict[str, Any]) -> dict[str, Any]:
            text = await env_tools.activate(str(args.get("env_id") or "") or None)
            return {"content": [{"type": "text", "text": text}]}

        tools += [_env_solve, _env_pin, _env_activate]
    if ci_run is not None:
        from auto_research.sandbox.coder.escalation_server import CI_RUN_DESCRIPTION

        @tool("run_ci", CI_RUN_DESCRIPTION, {"type": "object", "properties": {}})
        async def _run_ci(_args: dict[str, Any]) -> dict[str, Any]:
            return {"content": [{"type": "text", "text": await ci_run()}]}

        tools.append(_run_ci)
    return create_sdk_mcp_server("escalation", tools=tools)


def jail_label(worktree_base: Path) -> str:
    """The settings-home label of the Claude author whose artifacts dir is ``worktree_base``: its own,
    since concurrent authors must not share a settings directory (the CLI writes session state into
    it and the credential is carried in per home). Derived from the **full** path, because several
    concurrent trials use the same directory *name* — a name-derived label collided across all of
    them and they raced on one state database."""
    import hashlib

    return f"claude_sdk-{hashlib.sha1(str(Path(worktree_base).resolve()).encode()).hexdigest()[:10]}"


def _jail_launcher(worktree_base: Path, worktree: Path | None = None, readonly: tuple[str, ...] = (), *,
                  pass_env: tuple[str, ...]) -> str:
    """A wrapper that runs the SDK's own CLI inside the OS jail, keeping only the variables named in
    ``pass_env`` (``agent_env.agent_env_names``): every other ``.env`` key is unset before ``bwrap``.

    The SDK accepts a path to the binary (``cli_path``) and builds its own arguments after that, so
    wrapping the *binary* keeps us out of its command line: whatever it decides to pass next
    release still lands inside the jail. The real CLI is resolved by asking the SDK, since recent
    versions ship a bundled one that ``PATH`` cannot see.
    """
    from auto_research.sandbox import jail
    from auto_research.sandbox.jail import coder_policy, harness_binary

    real = harness_binary("claude-agent-sdk")
    if real is None:
        raise RuntimeError("the Claude Agent SDK's CLI cannot be found, so its author cannot start in the jail")
    # BOTH the artifacts directory and the **working tree**. The worktree is where the author
    # reads and writes; binding only ``worktree_base`` left the author's own clone outside its
    # jail, so it silently read the *live* toolkit checkout instead and could write nowhere
    # (measured 2026-08-21: 10 and 16 "File does not exist" tool results in the first two trials,
    # with the CLI reporting its cwd as the settings home). This was latent while the allow-list
    # made the temp root writable for the author; tightening the policy to two writable places
    # removed that accidental coverage and exposed it. The Codex launcher always passed its
    # worktree, which is why only this harness was affected.
    writable = [str(worktree_base)] + ([str(worktree)] if worktree is not None else [])
    # ``readonly``: the attempt's candidate environments — the coder runs them, the runtime alone
    # builds them.
    policy = coder_policy(label=jail_label(worktree_base), extra_rw=tuple(writable), readonly=readonly)
    launcher = Path(worktree_base)
    launcher.mkdir(parents=True, exist_ok=True)
    return str(jail.launcher(launcher / "claude-jailed", str(real), policy, pass_env=pass_env))


def _build_options(*, worktree: Path, member: Any, system_prompt: str, escalation_server, max_turns: int, worktree_base: Path, env: dict[str, str] | None = None, jail_readonly: tuple[str, ...] = (), credential: Any = None):
    """The author's SDK options. ``credential`` (``models.logins.resolve_credential``, row AUTH): on
    the user's login the CLI gets ``CLAUDE_CODE_OAUTH_TOKEN`` and no key variable (Claude Code ranks
    ``ANTHROPIC_API_KEY`` above the token: code.claude.com/docs/en/authentication, "Authentication
    precedence"); on a key, the live key as before."""
    from claude_agent_sdk import ClaudeAgentOptions

    from auto_research.models.logins import resolve_credential

    credential = credential if credential is not None else resolve_credential(member)

    kwargs: dict[str, Any] = dict(
        cwd=str(worktree),
        model=member.model,
        system_prompt=system_prompt,
        setting_sources=[],  # SDK-only: ignore any filesystem .claude/settings
        permission_mode="acceptEdits",
        mcp_servers={"escalation": escalation_server},
        allowed_tools=[
            "Read", "Write", "Edit", "MultiEdit", "Bash", "Glob", "Grep",
            "WebSearch", "WebFetch",
            "mcp__escalation__message",
            "mcp__escalation__env_solve", "mcp__escalation__env_pin_wheels",
            "mcp__escalation__cand_env_activate", "mcp__escalation__run_ci",
        ],
        # The coder never commits (§9.9): staging/commit is the runtime's job (``approve_edit`` only,
        # after gate-pass ∧ review-pass). The jail binds ``.git`` read-only (``jail.coder_policy``),
        # so the kernel refuses every write spelling; reads (`git diff`, `git status`) keep working.
        max_turns=max_turns,
    )
    if credential.login:
        env = {**(env or {}), **dict(credential.env)}
    else:
        env = _with_live_anthropic_key(env, member.key_env)
    if env:  # the sourced activation (analyst conda + HEASoft), the rotated key or the login
        kwargs["env"] = env
    # The OS jail (unconditional, D25): the kernel confines every read and write of the author. The
    # SDK starts its CLI from this process's whole environment overlaid with ``env``; the launcher
    # keeps the member's pass-list and the variables set here, nothing else (store secrets included).
    from auto_research.sandbox.agent_env import agent_env_names

    kwargs["cli_path"] = _jail_launcher(worktree_base, worktree, jail_readonly,
                                        pass_env=agent_env_names(member, env or (), credential=credential))
    return ClaudeAgentOptions(**kwargs)


def _with_live_anthropic_key(env: dict[str, str] | None, key_env: str | None = None) -> dict[str, str] | None:
    """Stamp the member's live Anthropic key onto the coder's env as ``ANTHROPIC_API_KEY``, the one
    variable the CLI reads, when it differs from the parent's.

    ``key_env`` is the member's own variable (``RoleModelConfig.key_env``); absent, the standard
    ``ANTHROPIC_API_KEY``, read through the key pool (``models.keys.resolve_key``), so a rotated or
    fallback key is the one stamped. A member's own variable is read as it is and copied over.

    The coder is the Claude Agent SDK — a **separate process** that authenticates from its
    own environment, so a key rotation inside this process (see
    ``auto_research.models.keys``) does not reach it. A session started after a rotation
    would otherwise launch on the throttled or exhausted key.

    Untouched in the common case: while the live key still equals ``ANTHROPIC_API_KEY``
    there is nothing to override, so ``None`` stays ``None`` and the CLI reads the parent's
    ``ANTHROPIC_API_KEY`` (kept by name, ``agent_env.agent_env_names``). Otherwise the live key,
    a fallback included, is copied into ``ANTHROPIC_API_KEY`` of a dict holding ``env`` and that
    key only, never a copy of this process's environment: the dict's names join the launcher's
    pass-list. A session already in flight keeps the key it launched with — the SDK owns that
    subprocess's environment for its lifetime.
    """

    import os

    from auto_research.models.keys import ANTHROPIC, env_var_names, resolve_key

    live, _ = resolve_key(ANTHROPIC, key_env or env_var_names(ANTHROPIC)[0])
    if not live or live == os.environ.get("ANTHROPIC_API_KEY"):
        return env
    merged = dict(env) if env else {}
    merged["ANTHROPIC_API_KEY"] = live
    return merged


def _default_sdk_client_factory(options):
    from claude_agent_sdk import ClaudeSDKClient

    return ClaudeSDKClient(options=options)


async def _record_coder_cost(result_message: Any, coder_model: str, billed: str = "api",
                             link: dict[str, Any] | None = None) -> float | None:
    """Feed one coder turn's spend to the run's cost meter; return the turn's delta in USD.

    ``ResultMessage.total_cost_usd`` is **session-cumulative** (verified against real runs: it grows
    monotonically across a session's turns), so the meter converts it to a per-turn delta keyed by
    ``session_id``. Returns ``None`` when the SDK reported no cost or no meter is installed.
    """

    from auto_research.observability import current_cost_meter

    cumulative = getattr(result_message, "total_cost_usd", None)
    meter = current_cost_meter()
    if cumulative is None or meter is None:
        return None
    try:
        return await meter.record_session_total(
            role="coder",
            member="claude_sdk",
            provider="anthropic",
            model=coder_model or "claude_sdk",
            session_id=str(getattr(result_message, "session_id", "") or "coder"),
            cumulative_usd=float(cumulative),
            billed=billed,
            link=link,
        )
    except Exception:  # noqa: BLE001 — cost accounting never breaks an authoring turn
        return None


async def _drive_author(
    client: Any, message: str, *, monitor: Any | None = None, coder_model: str = "", billed: str = "api"
) -> str:
    """Send one turn to the warm author session and drain its response (L0 runs inside).

    When a ``monitor`` is wired, each streamed block is mirrored to the run's JSONL so the
    otherwise-opaque SDK author session is legible: tool calls (file edits, bash, ask_*),
    tool results, narration, and the per-turn end summary. Logging never breaks the drain.

    The turn-end result also carries the SDK session's **cumulative** dollar cost, which is fed to
    the run's cost meter as a delta — the coder is a separate process making its own API calls, so
    this is the only path by which its spend (historically the largest unaccounted line) reaches
    the run's cost record.
    """
    from claude_agent_sdk import (
        AssistantMessage,
        RateLimitEvent,
        ResultMessage,
        TextBlock,
        ToolResultBlock,
        ToolUseBlock,
        UserMessage,
    )

    await client.query(message)
    chunks: list[str] = []
    # The login's signals (row AUTH, main's ruling R8): a refusal blocks the login, so the next coder
    # session resolves the key; this turn is not failed over.
    signals: dict[str, Any] = {"error": None, "rejected": False, "resets_at": None}
    async for msg in client.receive_response():
        if isinstance(msg, RateLimitEvent):
            info = msg.rate_limit_info
            if info.status == "rejected":
                signals.update(rejected=True, resets_at=info.resets_at)
            continue
        if isinstance(msg, AssistantMessage) and getattr(msg, "error", None):
            signals["error"] = str(msg.error)
        if isinstance(msg, AssistantMessage):
            for block in getattr(msg, "content", []) or []:
                if isinstance(block, TextBlock):
                    chunks.append(block.text)
                    if block.text.strip():
                        await emit(monitor, "coder.text", level=8,
                                    summary=cap_text(block.text.strip(), 80),
                                    data={"text": block.text})
                elif isinstance(block, ToolUseBlock):
                    await emit(
                        monitor, "coder.tool_use", level=7,
                        summary=f"coder → {block.name}",
                        data={"id": block.id, "tool": block.name,
                              "input": json.dumps(block.input, default=str, sort_keys=True)},
                    )
        elif isinstance(msg, UserMessage):
            for block in getattr(msg, "content", []) or []:
                if isinstance(block, ToolResultBlock):
                    text = block.content if isinstance(block.content, str) else json.dumps(
                        block.content, default=str
                    )
                    await emit(
                        monitor, "coder.tool_result", level=7,
                        summary=f"coder tool result{' (error)' if block.is_error else ''}",
                        data={"tool_use_id": block.tool_use_id, "is_error": bool(block.is_error),
                              "text": text},
                    )
        elif isinstance(msg, ResultMessage):
            turn_usd = await _record_coder_cost(msg, coder_model, billed, link_of(monitor))
            if billed == "subscription" and getattr(msg, "is_error", False):
                from auto_research.models.logins import refuse_login
                from auto_research.units.runtimes.claude_agent_sdk import login_refusal

                refused = login_refusal(getattr(msg, "api_error_status", None), signals["error"],
                                        signals["rejected"])
                if refused is not None:
                    refuse_login("anthropic", reason=refused,
                                 resets_at=signals["resets_at"] if refused == "usage_limit" else None)
            await emit(
                monitor, "coder.turn_end", level=5,
                summary=f"coder turn ended ({msg.num_turns} turns)",
                data={"num_turns": msg.num_turns, "stop_reason": getattr(msg, "stop_reason", None),
                      "cost_usd": getattr(msg, "total_cost_usd", None),
                      "cost_usd_turn": turn_usd,
                      "is_error": bool(getattr(msg, "is_error", False))},
            )
            if getattr(msg, "is_error", False):
                # A failed turn must not read as a reply. The CLI's billing or session-limit text
                # arrives as an ordinary text block, so without this marker the lead steers a dead
                # session as if it were working (the Codex backend marks the same case).
                error = cap_text(str(getattr(msg, "result", None) or getattr(msg, "subtype", "")
                                     or "unknown error"), 600)
                chunks.append(f"[harness error] the anthropic turn failed: {error}")
    return "\n".join(chunks)


class ClaudeSdkBackend(CodingPipeline):
    """The Claude Agent SDK instance of :class:`~auto_research.sandbox.coder.backend.CodingPipeline`,
    over one SDK client.

    The client is injected rather than built here, which keeps the flow's existing
    ``sdk_client_factory`` seam intact (``PipelineLaunch.client_factory``): a test can hand in a
    fake with the SDK's four methods and exercise the whole authoring loop without a subprocess.
    """

    harness = "claude_sdk"
    #: Every host service: the ``message`` tool (to the lead or the human), ``run_ci`` and the
    #: environment tools, all served by its in-process MCP server.
    services = frozenset({"message", "ask_human", "run_ci", "env_tools"})

    def __init__(self, client: Any, *, monitor: Any | None = None, coder_model: str = "",
                 credential: Any = None) -> None:
        self._client = client
        self._monitor = monitor
        self._coder_model = coder_model
        #: What the CLI signs in with (``models.logins.Credential``, row AUTH; named on
        #: ``coder.session_start``), or ``None`` for a client built elsewhere.
        self.credential = credential
        self._in_turn = False

    @classmethod
    def build(cls, launch: PipelineLaunch, services: PipelineServices) -> CodingPipeline:
        """The SDK options over ``launch.tree`` (the jailed CLI, the escalation server carrying
        ``services``, the author environment in its jail home) and a client from
        ``launch.client_factory`` (the real ``ClaudeSDKClient`` when none is given)."""
        from auto_research.models.logins import resolve_credential
        from auto_research.sandbox.jail import coder_home

        env_tools = services.env_tools
        credential = resolve_credential(launch.member)
        options = _build_options(
            worktree=launch.tree, member=launch.member, system_prompt=launch.system_prompt,
            escalation_server=_make_escalation_server(services.message, services.ask_human, env_tools,
                                                      ci_run=services.run_ci),
            max_turns=launch.max_turns,
            # author's Bash == analyst/gate code-execution env, read for its own jail home; its
            # private folders in its artifacts dir
            env=launch.author_env(home=coder_home(jail_label(launch.home)).resolve(),
                                  private_at=launch.private_at),
            worktree_base=launch.home,    # where the jail launcher is written
            # the attempt's candidate environments: the coder runs them, the runtime alone builds them
            jail_readonly=(str(env_tools.cand_dir),) if env_tools is not None else (),
            credential=credential,
        )
        factory = launch.client_factory or _default_sdk_client_factory
        return cls(factory(options), monitor=launch.monitor, coder_model=launch.member.model, credential=credential)

    async def start(self, brief: str) -> str:
        """The CLI brought up by the client's ``connect`` (shielded, so a stop during it waits for
        it), then the first turn on ``brief``."""
        await bring_up(self, self._client.connect(), program="Claude Code CLI")
        return await self.send(brief)

    async def send(self, message: str) -> str:
        self._in_turn = True
        try:
            return await _drive_author(
                self._client, message, monitor=self._monitor, coder_model=self._coder_model,
                billed=getattr(self.credential, "billed", None) or "api",
            )
        finally:
            self._in_turn = False

    async def steer(self, message: str) -> bool:
        """Say something to the author mid-turn; False when no turn is in flight.

        The SDK publishes no `turn_steer`, but its streaming client does not need one: `query()`
        returns immediately and the message joins the response already being drained by
        `receive_response()`. That is the same shape Codex names explicitly, hand-rolled on the
        primitive this SDK does give us.

        Guarded on a turn actually running, because off a live turn `query()` would open a *new*
        one behind the drive loop's back — two conversations interleaved on one warm session,
        which is the state `start_drive` exists to prevent.
        """
        if not self._in_turn:
            return False
        try:
            await self._client.query(message)
        except Exception as exc:  # noqa: BLE001 — a lost race is a normal outcome, not a fault
            await emit(
                self._monitor, "coder.steer.refused", level=4,
                summary="the coder turn ended before the steer landed",
                data={"error": str(exc), "harness": self.harness},
            )
            return False
        await emit(
            self._monitor, "coder.steer", level=5,
            summary=f"steered the coder mid-turn: {cap_text(message, 60)}",
            data={"text": message, "harness": self.harness},
        )
        return True

    async def interrupt(self) -> None:
        """The SDK's own interrupt of the turn in flight (``ClaudeSDKClient.interrupt``, a control
        request to the CLI, "only works with streaming mode", which this client is: claude_agent_sdk
        ``client.py``, and the Agent SDK's Python reference, ``ClaudeSDKClient.interrupt()``): the CLI
        ends the turn and makes no further model request in it. Nothing off a turn: ``query()`` is
        all a turn needs, and off one there is nothing to end."""
        if self._in_turn:
            await self._client.interrupt()

    async def stop(self) -> None:
        """The CLI subprocess goes with the client; the escalation server is in-process. A start
        still in flight finishes first, so the CLI it started is closed too."""
        await settle_bring_up(self)
        await self._client.disconnect()

    @classmethod
    async def probe(cls, member: Any, home: Path) -> PipelineProbe:
        """The SDK's CLI, through the jail launcher a session uses, asked its version."""
        import os

        from auto_research.sandbox.agent_env import agent_env_names

        launcher = _jail_launcher(Path(home), None, (), pass_env=agent_env_names(member))
        version = await run_version([launcher, "--version"],
                                    env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
        return PipelineProbe(name="claude-agent-sdk", version=version)

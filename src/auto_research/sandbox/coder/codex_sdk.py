"""The Codex author harness (CLAUDE.md §9.3, §6 provider-swappable author).

The Codex SDK talks JSON-RPC to a ``codex app-server`` subprocess. This backend maps that
harness onto the coding-pipeline contract the authoring flow drives
(:class:`~auto_research.sandbox.coder.backend.CodingPipeline`), and onto the same
``coder.*`` ledger events, so a run authored by Codex reads like a run authored by the Claude
Agent SDK and the two are comparable in one campaign.

Where the two harnesses genuinely differ, and how each difference is handled here:

* **Jail.** The app-server runs inside the OS jail (:meth:`CodexBackend._jail_launcher`,
  ``jail.coder_policy``): the allow-list is all it reads, its working tree and its own settings home
  all it writes, the member's pass-list of variables all it keeps (``agent_env.agent_env_names``).
  Codex's own sandbox is bubblewrap too and cannot nest inside ours, so it stands
  down (``danger-full-access``, approvals ``never``) and the jail is the one wall.
* **Escalation approvals.** The app-server routes an MCP tool call to the client as an
  elicitation; our own escalation server's tools are accepted, any other server's declined.
* **Git.** ``.git`` is read-only inside every writable root of the jail, so the coder cannot
  commit. The §9.9 backstops (gate-entry auto-revert, per-attempt base-ref reset) are unchanged.
* **Cost.** The thread is started with raw events, so each model response's end
  (``rawResponse/completed``) carries OpenAI's own usage object; each response is booked there,
  once, priced by litellm as every chat call is (``observability.costs``), never from the thread's
  usage report (a snapshot Codex also repeats).
* **Escalation.** The coder's ``message`` tool (to the lead or the human) is served over a Streamable-HTTP MCP endpoint
  running in this process, so their handlers still reach the live lead object and the real HITL
  connector. See :mod:`auto_research.sandbox.coder.escalation_server`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from auto_research.models.keys import env_var_names, resolve_key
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


# Item types whose completion is worth one ledger line, mapped to how they are summarised.
_TOOL_ITEM_TYPES = {"commandExecution", "fileChange", "mcpToolCall", "webSearch"}

# The notification methods that end a turn. Read in two places on purpose: the poller thread stops
# itself on one (so no thread outlives the turn it was started for) and `_record_notification`
# reports the same fact to the drive loop. One set, so the two can never disagree about what
# "the turn is over" means.
_TERMINAL_TURN_METHODS = frozenset({"turn/completed", "turn/failed", "turn/aborted"})


def _toml_literal(value: Any) -> str:
    """Render one config value the way the Codex CLI's ``--config`` parser reads it."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_literal(item) for item in value) + "]"
    return json.dumps(str(value))  # JSON string escaping matches TOML's basic strings


def _flatten_overrides(config: dict[str, Any], prefix: str = "") -> list[str]:
    """Flatten a config tree into the ``key.path=value`` vector the CLI takes.

    Codex reads MCP servers and provider blocks when the **process** starts, not per thread
    (measured 2026-08-19: an escalation server passed in ``thread_start(config=…)`` never
    connected and its tools were absent from the author's surface). So the whole config is
    handed to the client as ``--config`` overrides instead.
    """
    flat: list[str] = []
    for key, value in config.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.extend(_flatten_overrides(value, f"{path}."))
        else:
            flat.append(f"{path}={_toml_literal(value)}")
    return flat


def _thread_config() -> dict[str, Any]:
    """The config a coder session runs under: the harness's web search on. Reach is the jail's
    (``jail.coder_policy``), not a Codex sandbox setting."""
    return {"tools": {"web_search": True}}


def jail_label(worktree: Path) -> str:
    """The settings-home label of the Codex author working in ``worktree``, unique to it.

    Derived from the working tree's **full** path, not its name: every trial clones its toolkit
    into a directory called ``repo``, so a name-derived label collided across every concurrent
    author and they raced to initialise one state database (2026-08-20).
    """
    import hashlib

    return f"codex-{hashlib.sha1(str(Path(worktree).resolve()).encode()).hexdigest()[:10]}"


#: The key a Codex author launches with, and a log-safe name for its slot.
#:
#: Re-exported rather than defined here: the chat adapters need the identical resolution, and a
#: run must not authenticate two of its own actors from different keys. The rule and its history
#: live with the key pool (``models.keys.resolve_key``); this name is kept because the harness,
#: its launch probe and their tests all address it.
resolve_vendor_key = resolve_key


#: What Codex's app-server answers a ``turn/interrupt`` of a turn no longer running (its binary's strings,
#: codex_cli_bin 0.171; the protocol documentation names none).
_TURN_ALREADY_ENDED = ("no active turn", "turn not found")


class CodexBackend(CodingPipeline):
    """The Codex instance of :class:`~auto_research.sandbox.coder.backend.CodingPipeline`, over one
    Codex thread."""

    harness = "codex"
    #: Every host service: the ``message`` tool (to the lead or the human), ``run_ci`` and the
    #: environment tools, all served by its escalation endpoint.
    services = frozenset({"message", "ask_human", "run_ci", "env_tools"})

    @classmethod
    def build(cls, launch: PipelineLaunch, services: PipelineServices) -> CodingPipeline:
        """A backend over ``launch.tree`` whose escalation endpoint carries ``services``; the author
        environment is read for its own jail home, and its private folders are set by the backend,
        which knows that home (F23). It builds its own app-server client (``client_factory`` is its
        constructor's seam)."""
        from auto_research.sandbox.coder.escalation_server import EscalationServer
        from auto_research.sandbox.jail import coder_home

        env_tools = services.env_tools
        return cls(
            member=launch.member,
            worktree=launch.tree,
            system_prompt=launch.system_prompt,
            escalation=EscalationServer(services.message, services.ask_human, env_tools=env_tools,
                                        ci_run=services.run_ci),
            env=launch.author_env(home=coder_home(jail_label(launch.tree)).resolve()),
            jail_readonly=(str(env_tools.cand_dir),) if env_tools is not None else (),
            monitor=launch.monitor,
        )

    @classmethod
    async def probe(cls, member: Any, home: Path) -> PipelineProbe:
        """The app-server's binary (the configured one, else the SDK's), through the jail launcher a
        session uses, asked its version."""
        import os

        from auto_research.sandbox.agent_env import agent_env_names

        launcher = cls(member=member, worktree=Path(home), system_prompt="")._jail_launcher(
            None, pass_env=agent_env_names(member))
        version = await run_version([launcher, "--version"],
                                    env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
        return PipelineProbe(name="openai-codex", version=version)

    def __init__(
        self,
        *,
        member: Any,
        worktree: Path,
        system_prompt: str,
        escalation: Any | None = None,
        escalation_url: str | None = None,
        escalation_token_env: str | None = None,
        env: dict[str, str] | None = None,
        jail_readonly: tuple[str, ...] = (),
        monitor: Any | None = None,
        codex_bin: str | None = None,
        client_factory: Any | None = None,
    ) -> None:
        # The coder member (a RoleModelConfig) carries the model, the vendor, its endpoint and
        # its key variable, and is also what prices this harness's tokens (``record_call``).
        self._member = member
        self._worktree = Path(worktree)
        self._model = member.model
        self._provider = member.provider
        self._system_prompt = system_prompt
        # An EscalationServer, owned by this backend: started before the thread (Codex connects
        # to the MCP endpoint at thread start) and closed with it.
        self._escalation = escalation
        self._escalation_url = escalation_url
        self._escalation_token_env = escalation_token_env
        self._base_url = member.base_url
        # A member that names no variable authenticates from its provider's standard one. The
        # launch check has always derived it that way (`env.provider_key_aliases`), and this
        # class did not: `key_env` gates the child's environment overlay, the API-key login and
        # the `env_key` we hand Codex, so an absent field silently launched an author with no
        # credential at all while preflight passed on the very variable it could not see. Measured
        # 2026-09-12 — every Codex turn returned `401 Unauthorized: Authentication Fails
        # (governor)` against a key that answers `/responses` with 200 when sent by hand. The chat
        # path already reads this way (`_responses.py` falls back to its vendor's `key_env`), so
        # this makes the two agree rather than inventing a rule.
        self._key_env = member.key_env or env_var_names(member.provider)[0]
        #: What the app-server signs in with (``models.logins.Credential``, row AUTH): resolved here,
        #: so ``coder.session_start`` names it, and again at each start.
        from auto_research.models.logins import resolve_credential

        self.credential = resolve_credential(member)
        self._env = env
        # Folders the jailed author reads but never writes (its candidate environments, B3c-3).
        self._jail_readonly = tuple(jail_readonly)
        self._monitor = monitor
        self._codex_bin = codex_bin
        self._client_factory = client_factory
        #: The turn's model responses booked, and whether Codex reported any usage (``_drain_turn``).
        self._turn_usage = {"responses": 0, "reported": False}
        self._client: Any | None = None
        self._thread_id: str | None = None
        # The turn currently in flight, or None between turns. `turn_steer` is pinned to it, so
        # this is the one piece of per-turn state the lead's side needs to reach into a running
        # turn; kept here rather than as a local in `send` for exactly that reason.
        self._turn_id: str | None = None

    # ---------------------------------------------------------------- vendor key
    def _live_vendor_key(self) -> tuple[str, str]:
        """This author's launch key and its slot; see :func:`resolve_vendor_key`."""
        return resolve_vendor_key(self._provider, self._key_env)

    # ---------------------------------------------------------------- approvals

    ESCALATION_SERVER = "escalation"

    def approve(self, method: str, params: dict[str, Any] | None) -> dict[str, Any]:
        """Answer one request the app-server routes to the client.

        Two shapes arrive here, and they do not share a reply vocabulary:

        * a **patch** or **command** approval answers with ``{"decision": …}``; the approval policy
          is ``never`` (the jail is the wall), so one arriving is accepted.
        * an **MCP tool call** arrives as an *elicitation* (``mcpServer/elicitation/request``,
          ``_meta.codex_approval_kind = "mcp_tool_call"``) and takes the MCP spec's
          ``{"action": "accept" | "decline"}``. Answering it with a ``decision`` key reads as a
          rejection: the author sees "user rejected MCP tool call" and loses its escalation tools
          entirely (measured 2026-08-19 — `ask_lead` reached the model, was called, and never
          reached our handler).

        Our own escalation server is this process, so its tools are accepted; another server
        asking to run a tool is not something the runtime configured, so it is declined.
        """
        params = params or {}
        if method.endswith("elicitation/request"):
            server = str(params.get("serverName") or "")
            if server == self.ESCALATION_SERVER:
                return {"action": "accept", "content": {}}
            return {"action": "decline"}
        return {"decision": "accept"}

    # ---------------------------------------------------------------- lifecycle

    async def start(self, brief: str) -> str:
        """The escalation endpoint, the app-server and its thread brought up (shielded, so a stop
        during it waits for it), then the first turn on ``brief``."""
        await bring_up(self, self._bring_up(), program="Codex app-server")
        return await self.send(brief)

    async def _bring_up(self) -> None:
        import asyncio

        if self._escalation is not None:
            await self._escalation.start()
            self._escalation_url = self._escalation.url
            self._escalation_token_env = self._escalation.token_env
            # The author process reads the bearer token from its own environment, so it has to
            # be stamped on before the client is built.
            self._env = {**(self._env or {}), **self._escalation.env()}
        self._client = await asyncio.to_thread(self._build_client)
        self._thread_id = await asyncio.to_thread(self._start_thread)

    def _build_client(self) -> Any:
        from openai_codex.client import CodexClient, CodexConfig

        from auto_research.sandbox.coder.codex_bin import configured_codex_bin

        # The SDK merges this into the inherited environment rather than replacing it, so what is set
        # here is an overlay: the analyst science stack, the vendor key, the escalation token. Never a
        # copy of this process's environment: the launcher keeps the member's pass-list and these
        # names, nothing else (``agent_env.agent_env_names``; store secrets included).
        from auto_research.models.logins import resolve_credential, retire_codex_copy, seed_codex_home

        env = dict(self._env or {})
        credential = self.credential = resolve_credential(self._member)
        # The harness authenticates from the vendor key named on the coder member; the SDK
        # resolves it inside the child, so it has to be present in the child's environment. On the
        # user's ChatGPT login (row AUTH) no key goes: the login is a copy of its ``auth.json``.
        if self._key_env and not credential.login:
            value, slot = self._live_vendor_key()
            if value:
                if slot == "env":
                    # Nothing more authoritative than the environment for this vendor, so an
                    # inherited value is left alone.
                    env.setdefault(self._key_env, value)
                else:
                    # A pooled key is what the rest of the run is using, so it wins over whatever
                    # the inherited environment carries: the point is not to launch on a key the
                    # run has already rotated away from.
                    env[self._key_env] = value
        # The CLI's settings directory has to be one that exists *inside* the jail. It defaults to
        # the operator's own, which is not bound there, and the CLI refuses to start rather than
        # degrade — every Codex author died this way on the first jailed sweep.
        from auto_research.sandbox.jail import codex_settings_home

        settings = codex_settings_home(self._jail_label())
        env["CODEX_HOME"] = str(settings)
        # A copy an earlier session left (a crash; it may hold a refresh) goes back first (row AUTH).
        retire_codex_copy(settings)
        if credential.login:  # its own copy (learn.chatgpt.com/docs/auth/ci-cd-auth), retired at stop
            seed_codex_home(settings)
        # Its own folder for each declared private variable (F23), in its own home, which its jail
        # lets it write.
        from auto_research.env import private_variables
        from auto_research.sandbox.jail import coder_home
        from auto_research.sandbox.runner import private_folders

        env, _ = private_folders(env, private_variables(), at=coder_home(self._jail_label()))
        from auto_research.sandbox.agent_env import agent_env_names

        pass_env = agent_env_names(self._member, env, credential=credential)
        # (``preferred_auth_method`` is gone: Codex 0.171 ignores it.) A login keeps its credentials in
        # the copy and takes only a ChatGPT login; a key stays in memory (learn.chatgpt.com/docs/auth).
        auth = (['cli_auth_credentials_store="file"', 'forced_login_method="chatgpt"'] if credential.login
                else ["forced_login_method=api"])
        overrides = [*auth, *_flatten_overrides(self._config_payload())]
        codex_bin = self._codex_bin or configured_codex_bin()
        config = CodexConfig(
            # A wrapper that execs the binary inside the jail: the configured one (see
            # coder.codex_bin), else the version-matched one the SDK ships.
            codex_bin=self._jail_launcher(codex_bin, pass_env=pass_env),
            env=env,
            cwd=str(self._worktree),
            config_overrides=tuple(overrides),
        )
        factory = self._client_factory
        client = (
            factory(config, self.approve)
            if factory is not None
            else CodexClient(config=config, approval_handler=self.approve)
        )
        client.start()
        client.initialize()
        self._login(client, env)
        return client

    def _login(self, client: Any, env: dict[str, str]) -> None:
        """Authenticate with the vendor key, when one is configured (never on the login, row AUTH)."""
        if not self._key_env or getattr(self.credential, "login", False):
            return
        key = env.get(self._key_env) or self._live_vendor_key()[0]
        if not key:
            return
        from openai_codex.generated.v2_all import (
            ApiKeyLoginAccountParams,
            LoginAccountParams,
        )

        client.account_login_start(
            LoginAccountParams(root=ApiKeyLoginAccountParams(api_key=key, type="apiKey"))
        )

    def _start_thread(self) -> str:
        # One enforcement layer, not two. This harness's own sandbox **is** bubblewrap, so running
        # it inside our bubblewrap jail nests the same mechanism: Codex cannot spawn its
        # ``codex-linux-sandbox`` helper, every shell command it issues is rejected, and the author
        # reads nothing and writes nothing — which reaches the gate as an empty changeset and reads
        # like a weak model rather than like broken plumbing (measured 2026-08-20, the coder
        # diagnosed it itself and escalated).
        #
        # So this harness's own sandbox stands down and the jail is the wall. That is only safe because ``jail.coder_policy`` tightens the author's writable roots
        # to the working tree and its own settings home, which is **stricter** than the
        # ``workspace-write`` mode being given up: the observation database, the runtime directory
        # and the environments are all read-only, so an author cannot write data files anywhere.
        params: dict[str, Any] = {
            "cwd": str(self._worktree),
            "model": self._model,
            # ``never``: with the harness sandbox stood down, command approvals reached a handler
            # for the first time, and `python`, `pytest` and every compound shell command came back
            # rejected, so the author could not run the tests it had just written (measured
            # 2026-08-20 across three trials). The kernel jail makes anything outside the
            # allow-list *absent*, so the approval round-trip buys nothing.
            "approvalPolicy": "never",
            "approvalsReviewer": "user",
            "sandbox": "danger-full-access",
            # Layered on top of Codex's own instructions rather than replacing them
            # (``baseInstructions``): the harness's account of its tools is harness-specific and
            # worth keeping, while `prompts/coder.md` is policy. Both were live-checked to be
            # honoured (2026-08-19).
            "developerInstructions": self._system_prompt,
            "ephemeral": True,
            # Each model response's end, with its usage (``rawResponse/completed``): what is booked.
            "experimentalRawEvents": True,
        }
        if self._provider != "openai":
            params["modelProvider"] = self._provider
        started = self._client.thread_start(params)
        return started.thread.id

    def _config_payload(self) -> dict[str, Any]:
        config = _thread_config()
        if self._base_url:
            # A non-native vendor is reached by declaring its provider block; the endpoint and
            # the key variable both come from the coder member (see coder.harness).
            config["model_providers"] = {
                self._provider: {
                    "name": self._provider,
                    "base_url": self._base_url,
                    "wire_api": "responses",
                    **({"env_key": self._key_env} if self._key_env else {}),
                }
            }
            config["model_provider"] = self._provider
        if self._escalation_url:
            # Codex abandons an MCP call after 60 s by default (config reference,
            # `mcp_servers.<id>.tool_timeout_sec`); an environment build takes minutes and the
            # longest `run_ci` the configuration allows is a build, the data sets' prefetch and three
            # test runs.
            from auto_research.sandbox.gate import ci_run_limit_s

            server: dict[str, Any] = {"url": self._escalation_url,
                                      "tool_timeout_sec": ci_run_limit_s(self._worktree)}
            if self._escalation_token_env:
                server["bearer_token_env_var"] = self._escalation_token_env
            config["mcp_servers"] = {"escalation": server}
        # The member's own Codex settings, last so they win. This is how a model's requirements
        # reach the harness without being hardcoded here: `glm-5.3` refuses a turn outright unless
        # a reasoning effort is named ("This model always engages in thinking and cannot be
        # disabled; please use low, high, or max" — every turn failed with it, 2026-08-19), and
        # DeepSeek's own Codex page sets the same key.
        config.update(dict(getattr(self._member, "parameters", None) or {}))
        return config


    def _jail_launcher(self, codex_bin: str | None, *, pass_env: tuple[str, ...]) -> str:
        """A wrapper running the app-server inside the OS jail, keeping only the variables named in
        ``pass_env`` (``agent_env.agent_env_names``).

        This harness is the reason the jail exists: its reads are ungated by design, and a coder on
        it read this repository's own source unprompted (§13). The mount namespace makes a read
        outside the allow-list impossible.
        """
        from auto_research.sandbox import jail
        from auto_research.sandbox.jail import coder_home, coder_policy

        real = codex_bin
        if not real:
            from auto_research.sandbox.coder.codex_bin import resolve_codex_bin

            real = resolve_codex_bin()
        target = self._worktree if self._worktree.is_dir() else Path(".")
        # A label of this author's own, so concurrent authors do not share one settings directory:
        # a sweep runs several at once, and the CLI writes login state and history into it.
        label = self._jail_label()
        policy = coder_policy(label=label, extra_rw=(str(target),), readonly=self._jail_readonly)
        # The launcher lives in this author's own home, NOT in the working tree.
        #
        # Writing it into the tree left an untracked `.codex-jailed` behind after every session, so
        # the *next* tool in an authoring chain found a dirty branch, `check_toolkit_branch_clean`
        # raised, and the chain took the §9.6 honest terminal. A codex author under the jail could
        # therefore land exactly ONE tool. Measured 2026-09-01: a five-tool chain committed
        # `load_data` and died on link 2 with one untracked file in `git status`. Invisible until
        # then because `author_bench` authors a single tool per trial and never reaches link 2.
        #
        # The home is bound writable by the policy and is unique per author, so the launcher is
        # reachable inside the jail from there; `extra_rw` grants the working tree separately, so
        # nothing about the sandbox depends on the script sitting inside the repository. Keeping
        # runtime artifacts out of `research_toolkit` is also what §9.9 asks for: the only thing
        # the runtime puts in that repository is an `approve_edit` commit.
        return str(jail.launcher(coder_home(label) / ".codex-jailed", real, policy, pass_env=pass_env))

    def _jail_label(self) -> str:
        """A settings-home label unique to this author (:func:`jail_label`)."""
        return jail_label(self._worktree)

    async def stop(self) -> None:
        """The app-server client, then the escalation endpoint. The endpoint object is kept (its
        close is idempotent), so :meth:`reopen`'s ``start`` serves it again on a fresh port. A start
        still in flight finishes first, so the app-server it built is closed too."""
        import asyncio

        await settle_bring_up(self)
        client = self._client
        try:
            if client is not None:
                await asyncio.to_thread(client.close)
            # Dropped only once closed (C2c): a close that raised keeps the client, so the run's
            # teardown retries it rather than finding nothing to close.
            self._client = None
            self._thread_id = None
            if client is not None and getattr(self.credential, "login", False):
                # A login Codex refreshed in the session's copy goes back to the user's, and the copy
                # goes (row AUTH): no refresh token stays in the author's home.
                from auto_research.models.logins import retire_codex_copy
                from auto_research.sandbox.jail import codex_settings_home

                await asyncio.to_thread(retire_codex_copy, codex_settings_home(self._jail_label()))
        finally:
            if self._escalation is not None:
                await self._escalation.aclose()

    # ---------------------------------------------------------------- one turn

    async def send(self, message: str) -> str:
        """Send one instruction, stream its items to the ledger, and return the final answer.

        A ``/stop`` lands here as a cancellation, and two properties keep it from wedging the
        process (both measured 2026-09-12; see ``sandbox/DOCS.md``). The notification poll runs on
        a **daemon thread this method owns** rather than on the default executor, because a
        cancel cannot reach a thread blocked in ``queue.Queue.get()`` by any mechanism and the
        executor's non-daemon workers are joined at interpreter exit with no timeout
        (bpo-39812) — so a stranded poll used to hang shutdown forever. And the turn is left
        **registered** on the cancelled path: the vendor wakes blocked waiters by walking its own
        ``turn_id -> queue`` dict when the client closes, so deregistering first removes us from
        the very lookup that would have told us to stop.
        """
        import asyncio

        if self._client is None or self._thread_id is None:
            raise RuntimeError("CodexBackend.send called before start()")
        started = await asyncio.to_thread(self._client.turn_start, self._thread_id, message)
        turn_id = started.turn.id
        await asyncio.to_thread(self._client.register_turn_notifications, turn_id)
        self._turn_id = turn_id
        texts: list[str] = []
        cancelled = False
        try:
            await self._drain_turn(turn_id, texts)
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            self._turn_id = None
            if not cancelled:
                await asyncio.to_thread(self._client.unregister_turn_notifications, turn_id)
        return "\n".join(texts)

    async def interrupt(self) -> None:
        """The app-server's ``turn/interrupt`` of the turn in flight (``openai_codex`` 0.171
        ``Client.turn_interrupt(thread_id, turn_id)``; its turn handle's ``interrupt``: "Request
        interruption of this active turn", ``openai_codex/api.py``): Codex ends the turn and makes no
        further model request in it. Nothing when no turn is in flight; read before the first await
        (the caller starts this eagerly, so that read runs inside its call), so a cancel of the drive
        arriving next cannot clear it first."""
        import asyncio

        from openai_codex.errors import JsonRpcError

        client, thread_id, turn_id = self._client, self._thread_id, self._turn_id
        if client is None or thread_id is None or turn_id is None:
            return
        try:
            await asyncio.to_thread(client.turn_interrupt, thread_id, turn_id)
        except JsonRpcError as exc:
            # The turn ended before the request reached it: done. The docs name no error for it; these
            # are the app-server's own words (codex_cli_bin 0.171's binary), our choice to match.
            if not any(words in exc.message for words in _TURN_ALREADY_ENDED):
                raise

    async def steer(self, message: str) -> bool:
        """Append one message to the turn already running; False when there is none.

        `turn_steer` carries the turn id it expects, so a steer racing the end of a turn is
        refused by the server rather than landing in whatever comes next — the atomic-checkpoint
        rule the harness ecosystem converged on. A refusal is reported as "no turn in flight",
        which is what the caller needs to know: say it as a new turn instead.
        """
        import asyncio

        client, thread_id, turn_id = self._client, self._thread_id, self._turn_id
        if client is None or thread_id is None or turn_id is None:
            return False
        try:
            await asyncio.to_thread(client.turn_steer, thread_id, turn_id, message)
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

    async def _drain_turn(self, turn_id: str, texts: list[str]) -> None:
        """Record this turn's notifications, polling them on a daemon thread we own.

        The thread stops itself on a terminal notification, so nothing outlives a turn that ends
        normally. On a cancelled turn it stays blocked — which is safe precisely because it is
        daemonised: the interpreter abandons it at exit instead of joining it, and the client's
        own close-time wake reaches it anyway while ``send`` leaves the turn registered.
        """
        self._turn_usage = {"responses": 0, "reported": False}
        import asyncio
        import threading

        loop = asyncio.get_running_loop()
        notes: asyncio.Queue[Any] = asyncio.Queue()

        def _hand_over(value: Any) -> bool:
            """Pass one item to the awaiting task; False once the loop is gone.

            A cancelled turn leaves this thread blocked until the client's close-time wake
            arrives, by which point the loop it was serving may already be closed. That wake is
            the thread's exit signal, not an error, so a closed loop ends the poll quietly rather
            than printing a teardown traceback nobody can act on.
            """
            try:
                loop.call_soon_threadsafe(notes.put_nowait, value)
            except RuntimeError:
                return False
            return True

        def _poll() -> None:
            client = self._client
            while True:
                try:
                    note = client.next_turn_notification(turn_id)
                except BaseException as exc:  # noqa: BLE001 — re-raised in the awaiting task
                    _hand_over(exc)
                    return
                if not _hand_over(note):
                    return
                if getattr(note, "method", "") in _TERMINAL_TURN_METHODS:
                    return

        threading.Thread(
            target=_poll, name=f"codex-poll-{turn_id}", daemon=True,
        ).start()

        while True:
            note = await notes.get()
            if isinstance(note, BaseException):
                raise note
            if await self._record_notification(note, texts):
                return

    async def _record_notification(self, note: Any, texts: list[str]) -> bool:
        """Mirror one notification into the run ledger; return True on turn completion."""
        payload = getattr(note, "payload", None)
        method = getattr(note, "method", "")

        item = getattr(payload, "item", None)
        if item is not None:
            root = getattr(item, "root", item)
            kind = getattr(root, "type", "")
            if kind == "agentMessage":
                text = getattr(root, "text", "") or ""
                if text.strip():
                    texts.append(text)
                    await emit(
                        self._monitor, "coder.text", level=8,
                        summary=cap_text(text.strip(), 80), data={"text": text},
                    )
            elif kind in _TOOL_ITEM_TYPES:
                await self._record_tool_item(root, kind)

        if method == "rawResponse/completed":
            await self._record_usage(payload)
            self._turn_usage["responses"] += 1
        elif method == "thread/tokenUsage/updated":
            self._turn_usage["reported"] = True

        if method == "turn/completed":
            turn = getattr(payload, "turn", None)
            status = str(getattr(turn, "status", "") or "")
            raw_error = str(getattr(turn, "error", "") or "")
            error = cap_text(raw_error, 600) or None  # the lead's copy; the ledger keeps it whole
            failed = "fail" in status.lower() or "abort" in status.lower()
            await emit(
                self._monitor, "coder.turn_end", level=2 if failed else 5,
                summary=f"coder turn ended ({status or 'completed'})",
                data={"status": status, "error": raw_error or None, "harness": self.harness},
            )
            if self._turn_usage["reported"] and not self._turn_usage["responses"]:
                # Codex used tokens but sent no response's end: its raw events are gone (an
                # internal-only notification), so the turn's spend reached no ledger line.
                await emit(
                    self._monitor, "coder.usage_unbooked", level=2,
                    summary="coder turn's usage was reported but no response's end came: its spend is unbooked",
                    data={"harness": self.harness},
                )
            if failed and getattr(self.credential, "login", False):
                # A login the subscription refused (main's ruling R8): blocked, so the next session
                # resolves the key; this turn is not failed over (``models.logins``).
                from auto_research.models.logins import refuse_login
                from auto_research.units.runtimes.openai_codex import _login_refusal

                refused = _login_refusal(getattr(turn, "error", None))
                if refused is not None:
                    refuse_login(self._provider, reason=refused)
            if failed:
                # A failed turn must not read as an empty reply. The lead receives this text as
                # the coder's answer, and "" is indistinguishable from a no-op: the vendor's own
                # message is what makes an unprovisioned account or a bad model id legible
                # instead of looking like a silent author.
                texts.append(f"[harness error] the {self._provider} turn failed: {error}")
        return method in _TERMINAL_TURN_METHODS

    async def _record_tool_item(self, root: Any, kind: str) -> None:
        data: dict[str, Any] = {"id": getattr(root, "id", None), "tool": kind}
        summary = f"coder → {kind}"
        if kind == "commandExecution":
            command = str(getattr(root, "command", "") or "")
            data["input"] = command
            data["exit_code"] = getattr(root, "exit_code", None)
            output = getattr(root, "aggregated_output", None)
            if output:
                data["text"] = str(output)
            summary = f"coder → shell: {cap_text(command, 60)}"
        elif kind == "fileChange":
            paths = [getattr(c, "path", "") for c in getattr(root, "changes", []) or []]
            data["input"] = json.dumps(paths)
            summary = f"coder → edit {cap_text(', '.join(paths), 60)}"
        elif kind == "mcpToolCall":
            tool = getattr(root, "tool", "")
            data["tool"] = f"{getattr(root, 'server', '')}.{tool}"
            data["input"] = json.dumps(getattr(root, "arguments", None), default=str)
            summary = f"coder → {data['tool']}"
        elif kind == "webSearch":
            data["input"] = str(getattr(root, "query", "") or "")
            summary = f"coder → web_search: {cap_text(data['input'], 60)}"
        await emit(self._monitor, "coder.tool_use", level=7, summary=summary, data=data)

    async def _record_usage(self, payload: Any) -> Any:
        """Book one model response on the run's cost meter, from the usage its
        ``rawResponse/completed`` carries (``_responses.codex_response_usage``), priced by litellm
        from the coder member's model."""
        from auto_research.models.providers._responses import codex_response_usage
        from auto_research.observability import current_cost_meter

        meter = current_cost_meter()
        params = getattr(payload, "params", None)
        if not isinstance(params, dict):
            dumped = payload.model_dump(mode="json", by_alias=True) if hasattr(payload, "model_dump") else None
            params = dumped if isinstance(dumped, dict) else {}
        usage = codex_response_usage(params)
        if meter is None or usage is None:
            return None
        try:
            return await meter.record_call("coder", self._member, usage, link=link_of(self._monitor),
                                           billed=getattr(self.credential, "billed", None) or "api")
        except Exception:  # noqa: BLE001 — cost accounting never breaks an authoring turn
            return None

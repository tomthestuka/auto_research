"""The claude-agent-sdk unit runtime (Phase 3 step 3, row AC; CLAUDE.md §9.1, §9.2).

A unit whose model member names ``harness: claude-agent-sdk`` runs each session on the Claude Agent
SDK: the SDK's CLI is the agent (its own loop and model calls, Claude Code's basic tools), jailed over
the unit's reach (``units.runtimes.agent_jail``, through ``sandbox.jail.launcher``, keeping only the
member's pass-list of variables, ``sandbox.agent_env.agent_env_names``). Its prompt is the unit's
(``SessionSpec.system`` replaces the SDK's; the CLI puts one fixed line of its own before it). The
driver (``units.runtime.SessionDriver``, ``harness.driven.DrivenTurn``) reads it through the
``harness.runtime.Runtime`` contract:

- **our tools** reach the agent only through the unit's door, as the SDK's in-process MCP server
  (``guard.server.sdk_mcp_server`` over ``SessionSpec.door``; the model sees ``mcp__guard__<tool>``,
  mapped back to the door's names in each ``Request``). The CLI's ``PreToolUse`` hook, which it awaits
  before every call, holds the call until the ``Request`` that issued it has been read by the driver
  (the contract: a request's ``Request`` comes before any of its calls reaches the door), then hands
  the door the call's own id (:meth:`ClaudeAgentRuntime.call_ids`);
- **its own tools** (ruling R6) are Claude Code's, mapped from the unit's basic tools
  (:data:`NATIVE`; the door omits those, ``units.runtimes.BASIC_TOOLS``): ``Read``/``Grep`` for
  ``read_file``, ``WebSearch``/``WebFetch`` for the web tools, ``Bash`` for
  the shell. ``tools=[...]`` is the only list that limits them ([F12]); their calls and results are
  logs (``runtime_tool_call``/``runtime_tool_result``), minting nothing (R3);
- **requests**: the CLI streams each content block as its own message; with the partial stream
  events on, ``message_stop`` closes a request, which becomes one ``Request`` (text, calls, the stop
  read from ``message_delta``, usage);
- **texts**: the first message of an SDK turn is ``send``; a text during the turn is ``steer``, a
  user message the CLI attaches at its next tool-result boundary. With ``--replay-user-messages`` the
  CLI echoes each user message as it takes it into the conversation: a steer's echo is its
  ``TextSampled``. A steer the CLI had not taken when the SDK turn ended starts a CLI turn of its own
  after the result (measured, scratch AC/probe): such a **stray** turn is interrupted at once and its
  events are dropped (the text stays in the CLI's history, so ``keeps_unsampled``);
- **stops**: the CLI's ``Stop`` hook asks the driver's stop policy (``SessionSpec.on_stop``) once the
  last request has been read: a nudge blocks the stop and the same SDK turn goes on; the SDK turn's
  ``ResultMessage`` is ``Stopped`` (``interrupted`` after our own interrupt), a failed one ``Failed``
  (the provider's when the API answered with a status, else the runtime's own);
- **compaction** of the CLI is off (``DISABLE_COMPACT``; ruling R2); ours (row CX) forks the
  session for its sections (:meth:`ClaudeAgentRuntime.fork`: ``resume`` + ``fork_session``, the
  CLI's structured output) and restarts it on the record (:meth:`ClaudeAgentRuntime.reseed`: a new
  CLI process whose first message carries the history, as a new session's does);
- **cost**: each ``ResultMessage`` carries the CLI process's cumulative dollar figure (Claude Code
  prices every request itself, its side requests included), fed to the run's cost meter as a delta
  (``CostMeter.record_session_total``), marked billed to the subscription or the API by the
  credential the process runs on; a process that dies before its result has its streamed requests
  priced by litellm from their usage, one ``cost.call`` each;
- **size**: a request's size is Claude Code's own context figure (``get_context_usage``, a control
  request the CLI answers while a call is held, probe 2026-12-02: equal to the request's
  ``message_start`` prompt classes), asked when the driver reads the request
  (:meth:`ClaudeAgentRuntime.context_size`); ``message_start``'s prompt classes when it does not answer;
- **login** (row AUTH): an Anthropic member signs in with the user's login first
  (``models.logins.resolve_credential``: ``CLAUDE_CODE_OAUTH_TOKEN`` and no key variable), then its
  keys. A turn the subscription refuses (``ResultMessage.api_error_status`` 401/403/429,
  ``AssistantMessage.error`` ``authentication_failed``/``billing_error``/``rate_limit``, a
  ``RateLimitEvent`` ``rejected`` with its ``resets_at``) is ``Failed(LoginRefused)``; the driver's
  :meth:`ClaudeAgentRuntime.fail_over` then reopens the recorded session (R2e's ``resume``) in a new
  CLI process on the key.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import json
import re
import shutil
import uuid
from collections import defaultdict, deque
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from auto_research.monitor.events import CURRENT_INSTANCE
from auto_research.harness.runtime import Failed, Request, Stopped, TextSampled, ToolResult
from auto_research.models.registry import model_role
from auto_research.models.providers.anthropic import _anthropic_usage
from auto_research.models.types import (
    ModelMessage,
    ModelResponse,
    ModelUsage,
    ToolCall,
    ToolResultMessage,
    stop_from_anthropic,
)

#: The door's MCP server name; the model sees each of its tools as ``mcp__guard__<tool>``.
SERVER = "guard"
PREFIX = f"mcp__{SERVER}__"

#: Claude Code's own tools for each of our basic tools a unit holds (ruling R6): the agent gets these
#: for the ones its door omits (``units.runtimes.BASIC_TOOLS``), and no other built-in tool.
NATIVE: Mapping[str, tuple[str, ...]] = {
    "read_file": ("Read", "Grep"),
    "web_search": ("WebSearch",),
    "web_fetch": ("WebFetch",),
    "mcp_builtin_bash_exec": ("Bash",),
}

#: The CLI's switches every session gets: its own compaction off (R2); its non-essential traffic
#: (telemetry, update checks) off; its non-streaming fallback off (a request is framed by its stream
#: events); its cap on an MCP result's size lifted (the door's own media and volume limits bound it).
SWITCHES = {"DISABLE_COMPACT": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK": "1", "MAX_MCP_OUTPUT_TOKENS": "1000000"}

#: The door's tool that attaches a paper (a PDF): on this runtime the paper goes to the unit's ``/tmp``
#: as the file and the CLI's ``Read`` pages through it (``_PaperDoor``), never as the local parse.
PAPER_TOOL = "read_paper"

def transcripts(home: Path, relative: Path) -> bool:
    """What a session's kept home keeps from one CLI process to the next (step 5 R2e,
    ``units.runtimes.prune_home``): each session's transcript, ``.claude/projects/<cwd>/<id>.jsonl``,
    and that session's own folder beside it (``<id>/``), which ``resume`` reads; nothing else (no
    project ``memory/``, settings, hooks or plugins)."""
    parts = relative.parts
    if parts[:2] != (".claude", "projects") or len(parts) != 4:
        return False
    return parts[3].endswith(".jsonl") or (home.joinpath(*parts[:3]) / f"{parts[3]}.jsonl").is_file()


#: The CLI reader's buffer when the member's provider documents no request size (bytes, doubled).
MIN_BUFFER_BYTES = 64 * 1024 * 1024

#: What a call is answered with once its turn is ending or over (our interrupt, an accepted
#: ``turn_end``, a stray turn): denied before it runs, never handed to the door.
TURN_OVER = "This turn has ended; the next message starts the next one."

#: What the CLI is told when a turn ends after a door call returned (our interrupt, deferred).
STOP_REASON = "The turn has ended."


#: ``AssistantMessage.error`` values that are the login's (``claude_agent_sdk.types.AssistantMessageError``),
#: and the refusal each is (``models.logins``): a refused token, a subscription out of its allowance.
LOGIN_ERRORS: Mapping[str, str] = {"authentication_failed": "unauthorized", "billing_error": "usage_limit",
                                   "rate_limit": "usage_limit"}
#: ``ResultMessage.api_error_status`` values that are the login's, and the refusal each is.
LOGIN_STATUSES: Mapping[int, str] = {401: "unauthorized", 403: "unauthorized", 429: "usage_limit"}


def login_refusal(status: int | None, error: str | None, rejected: bool) -> str | None:
    """The refusal (``unauthorized``, ``usage_limit``) a failed CLI turn on the login stands for, read
    from the CLI's own signals: the API's status (``ResultMessage.api_error_status``), the assistant
    message's ``error``, a ``RateLimitEvent`` that rejected the request; ``None`` for any other
    failure. Shared by the unit runtime and the Claude coder (row AUTH)."""
    if status in LOGIN_STATUSES:
        return LOGIN_STATUSES[status]
    if error in LOGIN_ERRORS:
        return LOGIN_ERRORS[error]
    return "usage_limit" if rejected else None


class ClaudeTurnError(RuntimeError):
    """An SDK turn the CLI ended as an error. ``status_code`` is the API's status when the provider
    answered with the error (``ResultMessage.api_error_status``), else ``None``."""

    def __init__(self, text: str, status_code: int | None = None) -> None:
        super().__init__(text)
        self.status_code = status_code


class _PaperDoor:
    """The session's door as the CLI's MCP server serves it: every call goes through the door as it
    is (its lines, its receipts, the driver's shadow transcript); a result that attaches a paper (a
    document: ``read_paper``'s PDF) reaches the CLI as that PDF copied into the unit's own ``/tmp``,
    with its path and a note that ``Read`` pages through it, never as the local parse with its crops
    (which over MCP outgrew the CLI's reader, LV2: a 1 MB result). Our loop and Codex keep the parse."""

    def __init__(self, runtime: ClaudeAgentRuntime) -> None:
        self.runtime = runtime

    def __call__(self) -> _PaperDoor:
        return self

    @property
    def tools(self) -> Any:
        return self.runtime.spec.door.tools

    @property
    def omit(self) -> frozenset[str]:
        return self.runtime.spec.door.omit

    def list_tools(self) -> list[dict]:
        return self.runtime.spec.door.list_tools()

    async def call(self, name: str, arguments: Mapping[str, Any], call_id: str | None = None) -> tuple[str, Any]:
        used, outcome = await self.runtime.spec.door.call(name, arguments, call_id)
        if outcome.documents:
            outcome = await asyncio.to_thread(self.runtime._native_papers, outcome, name == PAPER_TOOL)
        return used, outcome


def fork_output_format(schema: type) -> dict:
    """The structured output a fork of a Claude session asks for (:meth:`ClaudeAgentRuntime.fork`):
    ``schema``'s JSON schema as the CLI's ``output_format`` (counted against Anthropic's documented
    schema limits by ``tests/test_schema_limits.py``)."""
    return {"type": "json_schema", "schema": schema.model_json_schema()}


class ClaudeAgentRuntime:
    """One unit session on the Claude Agent SDK (module docstring). ``transport``: the SDK client's
    transport in place of the CLI process (``ClaudeSDKClient(transport=...)``), for a test that fakes
    the CLI's side of its stream protocol, or a factory ``(options) -> transport`` called for each
    CLI process (the session's, a reseed's, a fork's); ``None`` in production."""

    name = "claude-agent-sdk"
    stop_hook = True
    #: A paper (a door result's document) reaches the agent as the PDF itself (``_PaperDoor``).
    native_documents = True
    #: A steer the CLI echoed is sampled (``TextSampled``); one it never echoed by our turn's result
    #: is handed back in full (it may never reach the CLI's history, or only in a stray turn).
    keeps_unsampled = False

    def __init__(self, unit: Any, *, transport: Any = None) -> None:
        from auto_research.units.runtimes import BASIC_TOOLS, basic_tools

        self.unit = unit
        self.transport = transport
        #: Our tools the door does not serve: the runtime's own replace them (R6), by the unit's tool
        #: sets (``units.runtimes.basic_tools``).
        definition = getattr(unit, "definition", None)
        self.omit = basic_tools(definition) if definition is not None else BASIC_TOOLS
        self.requests = 0
        self.spec: Any = None
        #: The CLI's session id (its ``init`` message), naming its transcript.
        self.session_id: str | None = None
        self._client: Any = None
        self._reader: asyncio.Task | None = None
        self._events: asyncio.Queue = asyncio.Queue()
        self._getters = 0
        self._tick = asyncio.Event()
        self._closing = False
        #: User messages sent and not yet echoed, in order: ``(steer token or None for a send, the
        #: text its echo carries, what was sent)``.
        self._sent: deque[tuple[str | None, str, Any]] = deque()
        #: Openings a stray turn took in (sent again once it ended, so each opens a turn of ours).
        self._resend: list[tuple[str, Any]] = []
        self._tokens = itertools.count(1)
        self._turns = 0  # SDK turns sent
        #: An SDK turn of ours is running (sent, its result not yet read); our interrupt was issued.
        self._in_turn = False
        self._interrupted = False
        #: The CLI turn running: "ours", "stray", or None before its first echo decides.
        self._owner: str | None = None
        self._stray_stop: asyncio.Future | None = None
        self._open: dict[str, Any] | None = None  # the request being gathered
        self._streaming = False  # between a request's message_start and message_stop
        #: Steers our turn's result found never echoed: a stray turn's echo of one says it is a stray.
        self._unechoed: list[str] = []
        #: Door calls the PreToolUse hook let through and whose PostToolUse has not come.
        self._flight: set[str] = set()
        self._door_ids: set[str] = set()  # every call id handed to the door
        #: Requests streamed since the process's last result, priced if none reports them.
        self._unbooked: list[ModelUsage] = []
        #: The id of the last request this process streamed, and of the last one a booking covered
        #: (a result's cumulative cost, or the unfinished requests booked at a close): what the
        #: session's close line records, so a resume books only past it (step 5 R2e).
        self._streamed: str | None = None
        self.booked_through: str | None = None
        self._tmp: Path | None = None
        self._answered: set[str] = set()  # the CLI's own calls whose result the driver was given
        self._ours: dict[str, str] = {}  # call id → the door's name, for our tools' calls
        self._fallback: asyncio.TimerHandle | None = None
        #: The runtime's own tools as the model is offered them (``harness.driven`` records them).
        self.definitions: list[dict] = []
        self._emitted: set[str] = set()  # call ids of the requests emitted
        self._native: dict[str, str] = {}  # call id → name, for the runtime's own calls
        self._last: ModelResponse | None = None
        self._ids: defaultdict[tuple[str, str], deque[str]] = defaultdict(deque)
        self._waiters: defaultdict[tuple[str, str], deque[asyncio.Future]] = defaultdict(deque)
        self._home: Any = None
        self._launch: Any = None  # the launcher's folder, outside the jail
        self._cost_key = f"{getattr(unit, 'agent_key', None) or unit.role}/{uuid.uuid4().hex[:8]}"
        #: What the CLI process authenticates with (``models.logins.Credential``, row AUTH); the
        #: driver's ``session.open`` line names it.
        self.credential: Any = None
        self._env: dict[str, str] = {}  # the CLI's environment but the credential's variables
        self._launcher_args: tuple[Any, ...] = ()
        #: The login-scoped signals of the SDK turn in flight: ``AssistantMessage.error``, and the
        #: reset of a ``RateLimitEvent`` that rejected it.
        self._login_error: str | None = None
        self._limit_resets: float | None = None
        self._limit_rejected = False
        self._booking_billed: str | None = None  # a resume's booking of a dead process (row AUTH)

    # -- the contract --

    @property
    def home(self) -> Path | None:
        """The session's home on the host (``units.runtimes.session_home``), kept at close."""
        return self._home

    async def start(self, spec: Any) -> None:
        await self._begin(spec, None)

    async def context_size(self) -> int | None:
        """Claude Code's own size of the session's latest request (``get_context_usage``'s
        ``totalTokens``: that request's input, cache reads and cache writes), or ``None`` when the
        CLI does not answer within ``env.runtime_context_usage_timeout_s`` (the request's
        ``message_start`` is read then, ``ModelResponse.prompt_tokens``)."""
        from auto_research.env import runtime_context_usage_timeout_s

        client = self._client
        if client is None:
            return None
        try:
            usage = await asyncio.wait_for(client.get_context_usage(), runtime_context_usage_timeout_s())
            total = int(usage.get("totalTokens") or 0)
        except Exception:  # noqa: BLE001 — no figure: the request's own reading stands
            return None
        return total or None

    async def resume(self, spec: Any, session: Mapping[str, Any]) -> None:
        """Reopen a session an earlier process recorded (``Runtime.resume``; step 5 R2e, probe P12):
        a CLI process on the same options with ``resume=<id>``, in the same home and working
        folder. With ``unfinished``, the requests the dead process streamed past its last booking
        (``booked_through``: its close's, or an earlier resume's) are booked from the transcript
        first. With ``tail`` (a turn the run stopped in), the transcript is first made to hold the
        conversation the ledger holds (:func:`_rewrite_tail`: cut after the ledger's last request,
        its calls answered as the ledger answers them, the texts shown after them), so neither a
        request the ledger never recorded nor the CLI's own interrupted answer reaches the model.
        Its transcript missing or not holding that request, or a CLI that refuses it, is
        :class:`SessionNotResumable`."""
        from auto_research.harness.runtime import SessionNotResumable
        from auto_research.units.runtimes import session_home

        session_id = str(session.get("session_id") or "")
        unit = self.unit
        home = session_home(unit.monitor.run_id, unit.agent_key or unit.role)
        found = sorted((home / ".claude" / "projects").glob(f"*/{session_id}.jsonl")) if session_id else []
        if not found:
            raise SessionNotResumable(f"its transcript ({session_id}.jsonl) is not in its home {home}")
        data: dict[str, Any] = {"session_id": session_id, "reason": "resume"}
        self.booked_through = session.get("booked_through")
        if session.get("unfinished"):
            # Billed as the dead process was (its ``session.open``'s ``billed``, row AUTH).
            self._booking_billed = session.get("billed")
            try:
                data.update(await self._book_transcript(found[-1], session.get("booked_through")))
            finally:
                self._booking_billed = None
        if session.get("tail") is not None:
            data["rewritten"] = await asyncio.to_thread(
                _rewrite_tail, found[-1], session["tail"], dict(session.get("answers") or {}))
        await self._begin(spec, data)

    async def _begin(self, spec: Any, resumed: dict[str, Any] | None) -> None:
        """:meth:`start` (``resumed`` ``None``: a session id of our own, recorded before the CLI
        starts) or :meth:`resume` (``resumed``: the recorded session, reopened)."""
        from claude_agent_sdk import ClaudeAgentOptions, HookMatcher

        from auto_research.agents.roles import _image_viewers
        from auto_research.env import runtime_timeouts
        from auto_research.guard.server import sdk_mcp_server
        from auto_research.models.providers import media_capability, media_limits
        from auto_research.sandbox import jail
        from auto_research.models.logins import resolve_credential
        from auto_research.sandbox.workspace import agent_dir
        from auto_research.units.runtimes import agent_jail, prune_home

        self.spec = spec
        unit = self.unit
        member = unit.model.config
        parameters = dict(member.parameters)
        thinking = parameters.pop("thinking", None)
        if parameters:
            raise ValueError(f"{member.name}: {self.name} passes only `thinking` to its CLI; the "
                             f"member also sets {sorted(parameters)}")
        # The output cap our own adapter sends for this member (Anthropic's `MAX_TOKENS`), so a
        # unit's model writes the same length on either runtime.
        from auto_research.models.providers import output_limit

        max_tokens = output_limit(member)
        place = agent_jail(unit, label="claude")
        self._home = place.home
        prune_home(place.home, transcripts)  # a fresh home but for the sessions' transcripts
        self._tmp = Path(place.policy.tmp)  # the unit's /tmp on the host (papers go there, read natively)
        # The CLI process starts in a host folder: the unit's own when it writes one (bound at its
        # own path), else a stable folder outside the jail (which then starts it in `/`), never the
        # home, which a reach reading the run folder shows read-only. The same path in every process,
        # so a resumed session finds its transcript (the CLI files it under its working folder).
        cwd = place.cwd if place.cwd != place.policy.home_at else str(
            jail.private_tmp("agent-cwd", agent_dir(unit.monitor.run_id, unit.agent_key or unit.role)))
        launch = self._launch = jail.private_tmp(
            "agent-launch", agent_dir(unit.monitor.run_id, unit.agent_key or unit.role))
        env = dict(SWITCHES)
        if max_tokens is not None:
            env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(max_tokens)
        if member.base_url:
            env["ANTHROPIC_BASE_URL"] = member.base_url
        binary = jail.harness_binary(self.name)
        if binary is None:
            raise RuntimeError(f"the {self.name} CLI cannot be found, so the unit's session cannot start")
        # The CLI's shell commands start without the model key (parity with Codex, re-review item 7):
        # through a prefix that unsets it (the CLI's own scrub switch needs socat and turns
        # bypassPermissions off: measured, logs/dev/ac/probe_scrub.log, probe_shell_prefix.log).
        # A unit whose reach has no network (step 5, G1) runs each command in a network namespace of
        # its own, while the CLI keeps the model API.
        definition = getattr(unit, "definition", None)
        network = definition is None or definition.reach.network
        env["CLAUDE_CODE_SHELL_PREFIX"] = str(_shell_prefix(launch, member, network=network))
        policy = dataclasses.replace(place.policy, ro=(*place.policy.ro, str(launch)))
        self._env, self._launcher_args = env, (unit, member, binary, policy, launch)
        launcher, env = self._launcher(resolve_credential(member))
        names = spec.door.tools.names()
        tools = list(dict.fromkeys(t for name in names if name in self.omit for t in NATIVE.get(name, ())))
        if PAPER_TOOL in names and "Read" not in tools:  # a paper is read natively, from the unit's /tmp
            tools.append("Read")
        self.definitions = [{"name": tool, "description": f"Claude Code's own {tool} tool.",
                             "input_schema": {"type": "object"}} for tool in tools]
        # How long the CLI waits for one of our hooks: a hook waits for the driver to read the request
        # it belongs to, and the stop hook for the driver's stop policy (``claude_hook_timeout_s``).
        hook = dict(timeout=runtime_timeouts().claude_hook_s)
        limits = media_limits(member)
        options = ClaudeAgentOptions(
            cwd=cwd, model=member.model, system_prompt=spec.system, setting_sources=[],
            tools=tools, permission_mode="bypassPermissions",
            mcp_servers={SERVER: sdk_mcp_server(
                _PaperDoor(self), capability=media_capability(member), limits=limits,
                viewers=_image_viewers(unit).get("viewers", ()), name=SERVER)},
            hooks={"PreToolUse": [HookMatcher(hooks=[self._pre_tool], **hook)],
                   "PostToolUse": [HookMatcher(hooks=[self._post_tool], **hook)],
                   "PostToolUseFailure": [HookMatcher(hooks=[self._post_tool], **hook)],
                   "Stop": [HookMatcher(hooks=[self._stop], **hook)]},
            include_partial_messages=True, extra_args={"replay-user-messages": None},
            thinking=thinking, env=env, cli_path=str(launcher),
            # A message the CLI streams may carry a door result as large as the door's own media and
            # volume limits allow (an image-rich `view_receipt`): its reader's buffer holds twice that.
            max_buffer_size=2 * ((limits.max_request_bytes if limits else 0) or MIN_BUFFER_BYTES),
        )
        if resumed is None:
            # Our own session id (P12: honoured, the transcript named by it), on the ledger before
            # the CLI starts (``SessionSpec.on_session``), so a run that stops can reopen it.
            self.session_id = str(uuid.uuid4())
            self._options = dataclasses.replace(options, session_id=self.session_id)
            await spec.on_session({"session_id": self.session_id, "reason": spec.reason})
            await self._connect()
            return
        from auto_research.harness.runtime import SessionNotResumable

        self.session_id = resumed["session_id"]
        # ``resume`` alone: the SDK refuses ``session_id`` beside it without ``fork_session``; a later
        # process of this session (a reseed) takes an id of its own again.
        self._options = options
        try:
            await self._connect(resume=self.session_id)
        except Exception as exc:  # noqa: BLE001 — the CLI would not take the session up
            client, self._client = self._client, None
            if client is not None:
                await asyncio.gather(client.disconnect(), return_exceptions=True)
            raise SessionNotResumable(f"the {self.name} CLI did not resume it: {exc!r}") from exc
        await spec.on_session(resumed)

    async def send(self, message: ModelMessage) -> None:
        history = self.spec.history if self._turns == 0 else ()
        text = "\n\n".join(filter(None, [_history_text(history), message.content]))
        figures = [*(f for m in history if isinstance(m, ModelMessage) for f in m.figures), *message.figures]
        documents = [*(d for m in history if isinstance(m, ModelMessage) for d in m.documents),
                     *message.documents]
        self._turns += 1
        self._login_error, self._limit_resets, self._limit_rejected = None, None, False
        self._ids.clear()  # ids a call of an earlier SDK turn never took
        self._in_turn, self._interrupted = True, False
        if figures or documents:
            blocks = await self._blocks(text, figures, documents)
            await self._query(None, blocks[0]["text"], blocks)
        else:
            await self._query(None, text, text)

    async def _query(self, token: str | None, text: str, content: str | list[dict]) -> None:
        """Send one user message (``text`` is what its echo carries), queued for its echo first."""
        self._sent.append((token, text, content))
        if isinstance(content, str):
            await self._client.query(content)
            return

        async def one():
            yield {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}

        await self._client.query(one())

    async def steer(self, text: str, *, figures: Sequence[Any] = ()) -> str | None:
        if self._client is None or not self._in_turn or self._interrupted:
            return None
        token = f"steer{next(self._tokens)}"
        if figures:  # a child's report's figures, as the API's image blocks after the text (as send)
            blocks = await self._blocks(text, figures, ())
            await self._query(token, blocks[0]["text"], blocks)
        else:
            await self._query(token, text, text)
        return token

    async def interrupt(self) -> None:
        """Stop our SDK turn. With a door call in flight (the accepted ``turn_end`` among them), the
        stop waits for that call to return: its ``PostToolUse`` hook ends the turn there, so the CLI
        records the call's result (an interrupt would record it as rejected, measured:
        ``logs/dev/ac/probe_fix2_{a,b}.log``); past half the driver's own wait for the interrupt's
        ``Stopped`` (``runtime_interrupt_timeout_s``; both counted from this call, so a stop during a
        long door call ends with the CLI interrupted) the CLI is interrupted, the call's result then
        recorded as rejected. From now on every hook answers at once and every call is denied."""
        from auto_research.env import runtime_timeouts

        if self._client is None or not self._in_turn or self._interrupted:
            return
        self._interrupted = True
        self._poke()
        if self._flight:
            turn = self._turns
            self._fallback = asyncio.get_running_loop().call_later(
                runtime_timeouts().interrupt_s / 2, lambda: _observe(asyncio.ensure_future(self._interrupt_cli(turn))))
            return
        await self._interrupt_cli(self._turns)

    async def _interrupt_cli(self, turn: int) -> None:
        if self._client is None or not self._in_turn or self._turns != turn:
            return
        try:
            await self._client.interrupt()
        except Exception:  # noqa: BLE001 — a turn that already ended: its result still arrives
            pass

    async def next_event(self) -> Any:
        self._getters += 1
        self._poke()
        try:
            return await self._events.get()
        finally:
            self._getters -= 1

    async def fork(self, instruction: str, schema: type) -> dict | None:
        """A CLI process of its own resuming a copy of this session (``resume`` + ``fork_session``:
        the session itself is untouched), with no tool but the CLI's structured-output one
        (``tools=[]``, no MCP server, no hook) and ``schema`` as its ``output_format``; the answer
        is the result's ``structured_output`` (spike P1, item 6), ``None`` when the result holds
        none (so it is asked once more). The provider's error, a broken stream or no result within
        ``runtime_fork_timeout_s`` raises. Its cost is its own process's."""
        from claude_agent_sdk import ClaudeSDKClient, ResultMessage

        from auto_research.env import runtime_timeouts

        if self.session_id is None:
            raise RuntimeError(f"the {self.name} session holds no conversation to fork")
        options = dataclasses.replace(
            self._options, resume=self.session_id, session_id=None, fork_session=True, tools=[], mcp_servers={},
            hooks=None, include_partial_messages=False, extra_args={},
            output_format=fork_output_format(schema))
        client = ClaudeSDKClient(options=options, transport=self._transport_for(options))
        try:
            async with asyncio.timeout(runtime_timeouts().fork_s):
                await client.connect()
                await client.query(instruction)
                async for message in client.receive_response():
                    if not isinstance(message, ResultMessage):
                        continue
                    await self._cost(message, key=f"{self._cost_key}/fork-{uuid.uuid4().hex[:8]}")
                    status = getattr(message, "api_error_status", None)
                    if status:  # the provider's answer: a failure, not a missing answer
                        raise ClaudeTurnError(f"the {self.name} fork failed ({message.subtype})", status)
                    answer = getattr(message, "structured_output", None)
                    return answer if isinstance(answer, dict) else None
                raise RuntimeError(f"the {self.name} fork's stream ended before its result")
        finally:
            await client.disconnect()

    def _launcher(self, credential: Any) -> tuple[Any, dict[str, str]]:
        """The CLI's launcher and environment for ``credential`` (row AUTH): its variables (the token,
        or the live key) over the session's environment, the pass-list keeping that credential's
        names only (``agent_env.agent_env_names``), so a process on the login holds no key."""
        from auto_research.units.runtimes import agent_launcher

        unit, member, binary, policy, launch = self._launcher_args
        self.credential = credential
        env = {**self._env, **dict(credential.env)}
        return agent_launcher(unit, member, binary, policy, launch, env, name="claude-jailed", credential=credential)

    async def fail_over(self, cause: Any) -> str | None:
        """The login was refused (``Runtime.fail_over``, row AUTH, main's rule 9): blocked
        (``models.logins.refuse_login``), the ended process closed (what it streamed booked), and the
        recorded session reopened (R2e's ``resume``) in a new CLI process on the next credential, its
        ``session.open`` line ``reason: "failover"``. ``None`` when no key is left (nothing changed)."""
        from auto_research.models.logins import refuse_login, resolve_credential

        member = self.unit.model.config
        refuse_login(member.provider, reason=cause.reason, resets_at=cause.resets_at)
        credential = resolve_credential(member)
        if credential.login or not credential.env or self.session_id is None:
            return None
        self._closing = True
        self._poke()
        reader, self._reader = self._reader, None
        client, self._client = self._client, None
        await _stopped(reader)
        await self._book_unfinished()
        try:
            if client is not None:
                await client.disconnect()
        finally:
            if reader is not None:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
        while not self._events.empty():  # the ended process's, never read by a turn
            self._events.get_nowait()
        self._closing = False
        self._in_turn = self._interrupted = False
        self._owner, self._open, self._last, self._resend = None, None, None, []
        self._sent.clear()
        if self._fallback is not None:
            self._fallback.cancel()
        self._fallback, self._streaming, self._unechoed, self._flight = None, False, [], set()
        self._cost_key = f"{getattr(self.unit, 'agent_key', None) or self.unit.role}/{uuid.uuid4().hex[:8]}"
        launcher, env = self._launcher(credential)
        self._options = dataclasses.replace(self._options, env=env, cli_path=str(launcher))
        try:
            await self._connect(resume=self.session_id)
        except Exception as exc:  # noqa: BLE001 — the CLI would not take the session up (R2e)
            from auto_research.harness.runtime import SessionNotResumable

            client, self._client = self._client, None
            if client is not None:
                await asyncio.gather(client.disconnect(), return_exceptions=True)
            raise SessionNotResumable(f"the {self.name} CLI did not resume it on the key: {exc!r}") from exc
        report = getattr(self.spec, "on_session", None)
        if report is not None:
            await report({"session_id": self.session_id, "reason": "failover",
                          "booked_through": self.booked_through})
        return credential.label

    async def reseed(self, history: list, *, reason: str = "compaction") -> None:
        """A new CLI process on the session's options (a fresh conversation, the old process
        ended); ``history`` goes before the next ``send`` as a new session's history does. Its cost
        is a new process's (a cumulative figure of its own). ``reason`` names it on ``session.open``
        (``compaction``; ``failover`` when a refused login's session could not be reopened)."""
        self._closing = True
        self._poke()
        reader, self._reader = self._reader, None
        client, self._client = self._client, None
        await _stopped(reader)  # the ended process books what no result reported (review UP+LV2, 5)
        await self._book_unfinished()
        try:
            if client is not None:
                await client.disconnect()
        finally:
            if reader is not None:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
        while not self._events.empty():  # the ended process's, never read by a turn
            self._events.get_nowait()
        self.spec = dataclasses.replace(self.spec, history=tuple(history))
        self._turns, self._closing = 0, False
        self._in_turn = self._interrupted = False
        self._owner, self._open, self._last, self._resend = None, None, None, []
        self._sent.clear()
        if self._fallback is not None:  # AC review fixes' turn state (row AC)
            self._fallback.cancel()
        self._fallback, self._streaming, self._unechoed, self._flight = None, False, [], set()
        self._cost_key = f"{getattr(self.unit, 'agent_key', None) or self.unit.role}/{uuid.uuid4().hex[:8]}"
        # A new session of its own id, recorded before its CLI starts (as :meth:`start`'s).
        self.session_id = str(uuid.uuid4())
        self._options = dataclasses.replace(self._options, session_id=self.session_id)
        report = getattr(self.spec, "on_session", None)  # a spec with no driver records nothing
        if report is not None:
            await report({"session_id": self.session_id, "reason": reason})
        await self._connect()

    async def _connect(self, resume: str | None = None) -> None:
        """A CLI process on the session's options (``resume``: reopening that recorded session
        instead of starting one), its stream read from then on."""
        from claude_agent_sdk import ClaudeSDKClient

        options = self._options if resume is None else dataclasses.replace(
            self._options, resume=resume, session_id=None)
        self._client = ClaudeSDKClient(options=options, transport=self._transport_for(options))
        await self._client.connect()
        self._reader = asyncio.ensure_future(self._read())

    def _transport_for(self, options: Any) -> Any:
        """The transport of a CLI process on ``options``: ``None`` (the CLI itself) in production;
        a test's transport, or a test's factory of one per process."""
        return self.transport(options) if callable(self.transport) else self.transport

    async def close(self) -> None:
        self._closing = True
        self._poke()
        reader, self._reader = self._reader, None
        client, self._client = self._client, None
        # The reader stops first (no result read after this), then a process ended mid-turn books
        # what it streamed, which no result reported (review UP+LV2, 5).
        await _stopped(reader)
        await self._book_unfinished()
        try:
            if client is not None:
                await client.disconnect()
        finally:
            if reader is not None:
                reader.cancel()
            # The launcher's folder goes; the home stays (step 5 R2e: a later process may resume
            # the session from its transcript there).
            if self._launch is not None:
                shutil.rmtree(self._launch, ignore_errors=True)

    # -- the door's call ids (``guard.server.Door.call_ids``) --

    def call_ids(self, name: str, arguments: Mapping[str, Any]) -> Any:
        """The CLI's own id of a door call, fed by its ``PreToolUse`` hook before the call (identical
        calls in the order of their hooks); an awaitable while the hook has not fed it yet."""
        key = (name, _canonical(arguments))
        if self._ids[key]:
            return self._ids[key].popleft(), None
        future = asyncio.get_running_loop().create_future()
        self._waiters[key].append(future)
        return future

    def _feed(self, name: str, arguments: Mapping[str, Any], call_id: str) -> None:
        key = (name, _canonical(arguments))
        waiters = self._waiters[key]
        while waiters:
            future = waiters.popleft()
            if not future.done():
                future.set_result((call_id, None))
                return
        self._ids[key].append(call_id)

    # -- the CLI's hooks --

    async def _pre_tool(self, data: dict, tool_use_id: str | None, _context: Any) -> dict:
        """Every call waits until the driver has read the request that issued it; a call of a turn
        that is ending or over (or a stray's) is denied, our own and the CLI's alike, and no door
        sees it. A door call's id then goes to the door's resolver."""
        self._decide_owner()
        if self._owner != "stray":
            await self._until(lambda: self._released() or (tool_use_id in self._emitted and self._settled()))
        if self._owner == "stray" or self._released():
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                           "permissionDecisionReason": TURN_OVER}}
        name = str(data.get("tool_name") or "")
        if tool_use_id and name.startswith(PREFIX):
            self._flight.add(tool_use_id)
            self._door_ids.add(tool_use_id)
            self._feed(name[len(PREFIX):], data.get("tool_input") or {}, tool_use_id)
        return {}

    async def _post_tool(self, data: dict, tool_use_id: str | None, _context: Any) -> dict:
        """A call returned (its result recorded by the CLI, which streams it only once this hook
        answered: measured, ``logs/dev/ac/probe_fix2_b.log``). A result of the CLI's own tool goes to
        the driver from here, and the hook holds it until the driver has read it and run its caps
        check (``SessionSpec.checked``), so no request follows a spent window. After our interrupt the
        turn ends here, with no further request (``continue: false``)."""
        call_id = tool_use_id or ""
        self._flight.discard(call_id)
        name = self._native.get(call_id)
        if name is not None and self._owner == "ours" and call_id not in self._answered:
            self._answered.add(call_id)
            failed = data.get("hook_event_name") == "PostToolUseFailure"
            response = data.get("tool_response")
            self._emit(ToolResult(call_id=call_id, name=name, is_error=failed,
                                  text=str(data.get("error") or "") if failed else _response_text(response),
                                  figures=() if failed else self._read_pages(response),
                                  documents=() if failed else self._read_documents(response)))
            checked = getattr(self.spec, "checked", None)
            if checked is not None and not self._released():
                await checked(call_id)
        if self._interrupted and self._owner == "ours":
            return {"continue_": False, "stopReason": STOP_REASON}
        return {}

    async def _stop(self, data: dict, _tool_use_id: str | None, _context: Any) -> dict:
        self._decide_owner()
        if self._owner == "stray":
            return {}
        await self._until(lambda: self._released() or (self._open is None and self._settled()))
        if self._released():
            return {}
        last = self._last
        nudge = await self.spec.on_stop(last.stop if last else "end_turn", last.content if last else "")
        return {"decision": "block", "reason": nudge} if nudge else {}

    def _released(self) -> bool:
        """The SDK turn is ending or over: a hook waits for nothing more."""
        return self._closing or not self._in_turn or self._interrupted

    def _settled(self) -> bool:
        """The driver has read every event and waits for the next."""
        return self._events.empty() and self._getters > 0

    def _poke(self) -> None:
        tick, self._tick = self._tick, asyncio.Event()
        tick.set()

    async def _until(self, ready: Callable[[], bool]) -> None:
        while True:
            tick = self._tick
            if ready():
                return
            await tick.wait()

    def _emit(self, event: Any) -> None:
        if isinstance(event, Request):
            self.requests += 1
            self._emitted.update(call.id for call in event.response.tool_calls)
        self._events.put_nowait(event)
        self._poke()

    # -- the CLI's stream --

    async def _read(self) -> None:
        try:
            async for message in self._client.receive_messages():
                await self._on(message)
            cause: Exception = RuntimeError(f"the {self.name} CLI's message stream ended")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — the runtime's own failure, told to the driver
            cause = exc
        if not self._closing:
            await self._book_unfinished()
            self._emit(Failed(cause))

    async def _on(self, message: Any) -> None:
        from claude_agent_sdk import (
            AssistantMessage,
            RateLimitEvent,
            ResultMessage,
            StreamEvent,
            SystemMessage,
            TextBlock,
            ToolResultBlock,
            UserMessage,
        )

        if isinstance(message, RateLimitEvent):
            info = message.rate_limit_info
            if info.status == "rejected":  # the subscription refused the request (its usage limit)
                self._limit_rejected = True
                self._limit_resets = float(info.resets_at) if info.resets_at is not None else None
            return
        if isinstance(message, AssistantMessage) and message.error:
            self._login_error = str(message.error)
        if isinstance(message, SystemMessage):
            if message.subtype == "init":
                self.session_id = message.data.get("session_id") or self.session_id
                self._open = None  # a CLI turn starts; its first echo says whose (never reset here:
                # the CLI may echo its opening before its init)
        elif isinstance(message, StreamEvent):
            if message.parent_tool_use_id is None:
                self._stream(message.event)
        elif isinstance(message, AssistantMessage):
            if message.parent_tool_use_id is None:
                self._block(message)
        elif isinstance(message, UserMessage):
            if isinstance(message.content, str):
                self._echo(message.content)
                return
            results = [b for b in message.content if isinstance(b, ToolResultBlock)]
            if not results:
                self._echo("\n\n".join(b.text for b in message.content if isinstance(b, TextBlock)))
            for block in results:
                # The CLI's own tools' results, and the CLI's answer to a call of ours no door saw
                # (an unknown name, a denied call): each answers its call in the driver's transcript.
                if block.tool_use_id in self._answered:
                    continue  # given to the driver by its PostToolUse hook
                name = self._native.get(block.tool_use_id)
                if name is None and block.tool_use_id not in self._door_ids:
                    name = self._ours.get(block.tool_use_id)
                if name is not None and self._owner == "ours":
                    self._emit(ToolResult(call_id=block.tool_use_id, name=name, text=_text(block.content),
                                          is_error=bool(block.is_error)))
        elif isinstance(message, ResultMessage):
            await self._result(message)

    def _echo(self, text: str) -> None:
        """A user message the CLI took into its conversation: the oldest sent text it equals (and
        any sent before it, which it never echoed) leaves the queue. The first text a CLI turn takes
        says whose it is: an opening we sent, ours (its steers are then sampled); a steer, a stray
        (a steer the CLI took after our turn's result). An opening a stray took in is sent again."""
        if text in self._unechoed:  # a steer handed back at our result, taken only now
            self._unechoed.remove(text)
            if self._owner is None:
                self._stray()
            return
        for index, (_, sent, _) in enumerate(self._sent):
            if sent == text:
                break
        else:
            return  # the CLI's own text (a stop hook's feedback, an interrupt's note)
        for _ in range(index + 1):
            token, sent, content = self._sent.popleft()
            if token is None and self._owner == "stray":
                self._resend.append((sent, content))
            elif token is None:
                self._owner = "ours"
            elif self._owner == "ours":
                self._emit(TextSampled(token))
            elif self._owner is None:
                self._stray()

    def _decide_owner(self) -> None:
        """Whose CLI turn this is, at its first steer, request, hook or result when no echo said:
        ours when our opening is the oldest text the CLI has not taken (the CLI takes its inputs in
        order); else a stray, interrupted at once, its events dropped."""
        if self._owner is not None or self._client is None:
            return
        if self._in_turn and self._sent and self._sent[0][0] is None:
            self._sent.popleft()
            self._owner = "ours"
            return
        self._stray()

    def _stray(self) -> None:
        self._owner = "stray"
        if self._client is not None:
            self._stray_stop = _observe(asyncio.ensure_future(self._client.interrupt()))

    def _stream(self, event: Mapping[str, Any]) -> None:
        kind = event.get("type")
        if kind == "message_start":
            # A request's own login signals only (row AUTH): an earlier request's never classify it.
            self._login_error, self._limit_resets, self._limit_rejected = None, None, False
            message = event.get("message") or {}
            self._open = _request(message.get("id"), message.get("usage"))
            self._streamed = message.get("id") or self._streamed
            self._streaming = True
        elif kind == "message_delta" and self._open is not None:
            self._open["stop"] = (event.get("delta") or {}).get("stop_reason") or self._open["stop"]
            self._open["usage"] = {**(self._open["usage"] or {}), **(event.get("usage") or {})}
        elif kind == "message_stop":
            self._streaming = False
            self._finish()

    def _finish(self) -> None:
        """The request gathered is complete: one ``Request`` when the turn is ours."""
        if self._open is None:
            return
        self._decide_owner()
        opened, self._open = self._open, None
        self._unbooked.append(_anthropic_usage(opened["usage"] or {}))  # booked only if no result reports it
        if self._owner == "ours":
            self._emit(Request(self._response(opened)))

    def _block(self, message: Any) -> None:
        from claude_agent_sdk import TextBlock, ThinkingBlock, ToolUseBlock

        if self._open is None or (message.message_id and self._open["id"] not in (None, message.message_id)):
            self._open = _request(message.message_id, message.usage)
            self._streamed = message.message_id or self._streamed
        for block in message.content:
            if isinstance(block, TextBlock):
                self._open["text"].append(block.text)
            elif isinstance(block, ThinkingBlock):
                self._open["parts"].append({"type": "thinking", "thinking": block.thinking,
                                            "signature": block.signature})
            elif isinstance(block, ToolUseBlock):
                self._open["calls"].append(block)
        if message.stop_reason and not self._streaming:  # a whole response with no stream events
            self._open["stop"] = message.stop_reason
            self._finish()

    def _response(self, opened: Mapping[str, Any]) -> ModelResponse:
        calls = []
        for block in opened["calls"]:
            ours = block.name.startswith(PREFIX)
            name = block.name[len(PREFIX):] if ours else block.name
            (self._ours if ours else self._native)[block.id] = name
            calls.append(ToolCall(id=block.id, name=name, arguments=dict(block.input or {})))
        response = ModelResponse(
            content="".join(opened["text"]), tool_calls=calls, provider_parts=opened["parts"],
            stop=stop_from_anthropic(SimpleNamespace(stop_reason=opened["stop"])),
            usage=_anthropic_usage(opened["usage"] or {}), prompt_tokens=opened["size"],
        )
        self._last = response
        return response

    async def _result(self, message: Any) -> None:
        await self._cost(message)
        self._unbooked = []  # the result's cumulative cost covers them
        self.booked_through = self._streamed or self.booked_through
        self._decide_owner()
        owner, self._owner, self._open, self._streaming = self._owner, None, None, False
        if owner == "stray":
            resend, self._resend = self._resend, []
            if resend and (self._interrupted or self._closing):
                # Our turn the stray took in was stopped meanwhile: it ends here, never sent again.
                self._end_turn()
                self._emit(Stopped(stop="unknown", interrupted=True))
                return
            for text, content in resend:
                await self._query(None, text, content)
            return
        interrupted = self._interrupted
        self._end_turn()
        last = self._last
        if interrupted and (message.subtype == "error_during_execution" or not message.is_error):
            # Interrupted, or ended by our PostToolUse hook after the door call returned.
            self._emit(Stopped(stop=last.stop if last else "unknown", interrupted=True))
        elif message.is_error:
            status = getattr(message, "api_error_status", None)
            text = "; ".join(getattr(message, "errors", None) or []) or str(message.result or message.subtype)
            provider = self.unit.model.config.provider
            refused = self._login_refusal(status)
            if refused is not None:
                self._emit(Failed(_login_refused(f"the {self.name} turn failed on the login: {text}",
                                                 provider, refused, status, self._limit_resets),
                                  provider=provider))
            else:
                self._emit(Failed(ClaudeTurnError(f"the {self.name} turn failed: {text}", status),
                                  provider=provider if status else None))
        else:
            self._emit(Stopped(stop=last.stop if last else "unknown", content=last.content if last else ""))

    def _login_refusal(self, status: int | None) -> str | None:
        """The refusal a failed turn on the login stands for (:func:`login_refusal`); ``None`` off the
        login."""
        if self.credential is None or not self.credential.login:
            return None
        return login_refusal(status, self._login_error, self._limit_rejected)

    def _end_turn(self) -> None:
        """Our SDK turn is over: its deferred interrupt dropped, its never-echoed steers moved out of
        the queue (handed back in full: ``keeps_unsampled`` is false)."""
        self._in_turn = self._interrupted = False
        if self._fallback is not None:
            self._fallback.cancel()
            self._fallback = None
        self._flight.clear()
        self._unechoed += [text for token, text, _ in self._sent if token is not None]
        self._sent = deque(item for item in self._sent if item[0] is None)
        self._poke()

    def _native_papers(self, outcome: Any, paper: bool = True) -> Any:
        """``outcome`` with each attached document copied into the unit's ``/tmp`` and named there by
        its path, in place of the document itself: a paper ``read_paper`` opened under
        ``/tmp/papers/``, any other document (a human's PDF a text or a receipt carries) under
        ``/tmp/documents/``, each with its own wording."""
        folder = "papers" if paper else "documents"
        target = self._tmp / folder
        target.mkdir(parents=True, exist_ok=True)
        notes = []
        for document in outcome.documents:
            label = re.match(r"^\[([^\]]+)\]", document.title)
            stem = label.group(1) if label else (Path(document.path).stem if not paper else document.sha256[:12])
            name = re.sub(r"[^A-Za-z0-9_.-]", "_", stem) + Path(document.path).suffix.lower()
            shutil.copyfile(document.path, target / name)
            what = "The paper is the PDF" if paper else "The attached document is the file"
            notes.append(f"{what} at /tmp/{folder}/{name}: read it with Read, which pages through a PDF "
                         "(its pages argument takes a range such as 1-5).")
        return dataclasses.replace(outcome, text="\n\n".join([outcome.text, *notes]), documents=[])

    def _read_documents(self, response: Any) -> list:
        """A PDF the CLI's ``Read`` sent the model, as a document of the driver's transcript (its
        file on the host: the unit's ``/tmp`` mapped back), so our media-pressure and size triggers
        count it where it is sent (review UP+LV2, 3b); none for any other result."""
        from auto_research.schemas.figures import document_from_file

        file = response.get("file") if isinstance(response, Mapping) and response.get("type") == "pdf" else None
        path = str((file or {}).get("filePath") or "")
        if not path:
            return []
        host = (self._tmp / Path(path).relative_to("/tmp")) if path.startswith("/tmp/") and self._tmp else Path(path)
        try:
            return [document_from_file(host, title=Path(path).name)]
        except (OSError, ValueError):
            return []

    def _read_pages(self, response: Any) -> list:
        """The page images a paged ``Read`` of a PDF rendered and sent the model (``type: "parts"``:
        ``count`` pages under ``outputDir`` in the CLI's home), as figures of the driver's transcript
        (the jail's home mapped back to the session's home on the host), so media pressure counts them
        (review UP+LV2, 3b); none for any other result. The ledger line records the result by size."""
        from datetime import UTC, datetime

        from auto_research.provenance import sha256_file
        from auto_research.sandbox.jail import JAIL_HOME_AT
        from auto_research.schemas import FigureRef

        file = response.get("file") if isinstance(response, Mapping) and response.get("type") == "parts" else None
        folder = str((file or {}).get("outputDir") or "")
        if not folder or self._home is None:
            return []
        inside = Path(folder)
        host = (Path(self._home) / inside.relative_to(JAIL_HOME_AT)) if inside.is_relative_to(JAIL_HOME_AT) else inside
        pages = sorted(p for p in host.glob("*") if p.suffix.lower() in _PAGE_MIMES)
        source = str(file.get("filePath") or "")
        now = datetime.now(UTC)
        return [FigureRef(path=page, caption=f"{Path(source).name or 'a PDF'}: {page.name}",
                          # The basic read the CLI's ``Read`` stands for (R6): a harness producer, navigation.
                          mime_type=_PAGE_MIMES[page.suffix.lower()], produced_by="read_file",
                          created_at=now, sha256=sha256_file(page)) for page in pages]

    async def _book_unfinished(self) -> None:
        """A CLI process that ends before its turn's result reports no cost: the requests it streamed
        since its last result (and one cut short) are priced from their usage and booked."""
        usages, self._unbooked = self._unbooked, []
        if self._open is not None and self._open.get("usage"):
            usages.append(_anthropic_usage(self._open["usage"]))
            self._open["usage"] = {}  # booked once
        if not usages:
            return
        self.booked_through = self._streamed or self.booked_through
        from auto_research.observability import current_cost_meter

        meter = current_cost_meter()
        if meter is None:
            return
        role = model_role(getattr(getattr(self.unit, "definition", None), "model", None) or self.unit.role)
        token = self._booking_instance()
        try:
            for usage in usages:  # one row per request, each priced from its own usage object
                await meter.record_call(role, self.unit.model.config, usage, billed=self._billed())
        except Exception:  # noqa: BLE001 — cost accounting never breaks a turn
            pass
        finally:
            CURRENT_INSTANCE.reset(token)

    def _booking_instance(self) -> Any:
        """Name this unit as the instance whose spend is booked now (``cost.call``'s ``instance``):
        a booking at the process's close, or from its reader, runs outside any turn of the unit."""
        return CURRENT_INSTANCE.set(getattr(self.unit, "agent_key", None) or self.unit.role)

    async def _book_transcript(self, transcript: Path, through: str | None) -> dict[str, Any]:
        """Book the requests a dead CLI process streamed past its last booking, from the session's
        transcript (P12: no result reported them): each request once (its message id, the usage
        its last entry carries), after ``through`` (the last request an earlier resume of this
        session booked; all of them when ``None``). Returns what the resume line records:
        ``booked`` (requests) and ``booked_through`` (the last one's id)."""
        usages: dict[str, ModelUsage] = {}
        text = await asyncio.to_thread(transcript.read_text, encoding="utf-8", errors="replace")
        for raw in text.splitlines():
            try:
                row = json.loads(raw)
            except ValueError:
                continue  # a torn last line of the killed process
            message = row.get("message") if isinstance(row, dict) and row.get("type") == "assistant" else None
            if not isinstance(message, dict) or message.get("model") == "<synthetic>" \
                    or not message.get("id") or not message.get("usage"):
                continue
            usages[str(message["id"])] = _anthropic_usage(message["usage"])  # the latest entry of the request
        ids = list(usages)
        if through is not None:
            if through not in usages:
                return {"booked": 0, "booked_through": through}  # nothing provably unbooked
            ids = ids[ids.index(through) + 1:]
        if not ids:
            return {"booked": 0, "booked_through": through}
        self._unbooked = [usages[i] for i in ids]
        await self._book_unfinished()
        self.booked_through = ids[-1]
        return {"booked": len(ids), "booked_through": ids[-1]}

    async def _cost(self, message: Any, key: str | None = None) -> None:
        """The SDK turn's spend into the run's meter: the CLI reports its process's cumulative cost
        (``key``: the process it counts, the session's by default)."""
        from auto_research.observability import current_cost_meter

        meter, total = current_cost_meter(), getattr(message, "total_cost_usd", None)
        if meter is None or total is None:
            return
        member = self.unit.model.config
        token = self._booking_instance()
        try:
            await meter.record_session_total(
                role=model_role(getattr(getattr(self.unit, "definition", None), "model", None) or self.unit.role),
                member=member.name, provider=member.provider, model=member.model,
                session_id=key or self._cost_key, cumulative_usd=float(total), billed=self._billed())
        except Exception:  # noqa: BLE001 — cost accounting never breaks a turn
            pass
        finally:
            CURRENT_INSTANCE.reset(token)

    def _billed(self) -> str:
        """Who pays for this process's requests: the subscription on the login, else the API; a
        dead process's requests booked at a resume, as its ``session.open`` recorded."""
        recorded = getattr(self, "_booking_billed", None)
        return recorded or getattr(getattr(self, "credential", None), "billed", None) or "api"

    async def _blocks(self, text: str, figures: Sequence[Any], documents: Sequence[Any]) -> list[dict]:
        """A user message with media as the API's content blocks, each medium through the model-input
        sanitiser and the adapters' media checks (``guard.server.mcp_content``)."""
        from auto_research.agents.roles import _image_viewers
        from auto_research.guard.server import mcp_content
        from auto_research.harness.tools import ToolOutcome
        from auto_research.models.providers import media_capability, media_limits

        member = self.unit.model.config
        content = await mcp_content(ToolOutcome(text=text, figures=list(figures), documents=list(documents)),
                                    media_capability(member), media_limits(member),
                                    _image_viewers(self.unit).get("viewers", ()))
        blocks: list[dict] = []
        for part in content:
            if part.type == "text":
                blocks.append({"type": "text", "text": part.text})
            else:
                blocks.append({"type": "image", "source": {"type": "base64", "media_type": part.mimeType,
                                                           "data": part.data}})
        return blocks


#: The key variables a shell command of the CLI never sees (with the member's own ``key_env``): the
#: login token too (row AUTH), which the CLI itself reads.
KEY_VARIABLES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")


#: Runs a command in a user and network namespace of its own, the caller's uid kept, the mounts
#: shared: no interface but loopback, and no way back into the CLI's network namespace (``setns``
#: needs a capability in the namespace's owner, which the command lacks; measured,
#: ``tests/test_unit_runtime_claude.py``).
NO_NETWORK = ("/usr/bin/unshare", "--user", "--map-current-user", "--net", "--")


def _rewrite_tail(transcript: Path, tail: Mapping[str, Any], answers: Mapping[str, str]) -> int:
    """Make a dead session's transcript end as the ledger's turn does (step 5 R2e): kept through the
    entries of the ledger's last request (the assistant entries holding its calls, and that
    request's later blocks), everything after dropped (a request the ledger never recorded, the
    texts and results after the cut); then each of its calls answered in call order (the CLI's own
    result entry when the call returned and the ledger's answer is no interrupted one, else an
    entry of ours with the ledger's text, shaped as the CLI writes one), then the texts the ledger
    showed after the batch. Written whole (a temporary file replacing it). Returns the entries
    written. :class:`SessionNotResumable` when the transcript does not hold every call."""
    from datetime import UTC, datetime

    from auto_research.harness.runtime import SessionNotResumable

    lines = transcript.read_text(encoding="utf-8", errors="replace").splitlines()
    rows: list[dict | None] = []
    for raw in lines:
        try:
            row = json.loads(raw)
        except ValueError:
            row = None  # a torn last line of the killed process
        rows.append(row if isinstance(row, dict) else None)
    calls = [str(c) for c in tail.get("calls") or ()]
    holder: dict[str, dict] = {}
    message_id, cut = None, -1
    for index, row in enumerate(rows):
        message = (row or {}).get("message") if (row or {}).get("type") == "assistant" else None
        if not isinstance(message, dict):
            continue
        for block in message.get("content") or ():
            if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("id") in calls:
                holder[str(block["id"])], message_id, cut = row, message.get("id"), index
    if not calls or set(holder) != set(calls):
        raise SessionNotResumable("its transcript does not hold the ledger's last request")
    while cut + 1 < len(rows) and (rows[cut + 1] or {}).get("type") == "assistant" \
            and ((rows[cut + 1] or {}).get("message") or {}).get("id") == message_id:
        cut += 1  # the request's later blocks
    returned: dict[str, str] = {}  # call id → the CLI's own result entry after the cut
    for raw, row in zip(lines[cut + 1:], rows[cut + 1:]):
        content = ((row or {}).get("message") or {}).get("content") if (row or {}).get("type") == "user" else None
        for block in content if isinstance(content, list) else ():
            if isinstance(block, dict) and block.get("type") == "tool_result" and block.get("tool_use_id") in calls:
                returned[str(block["tool_use_id"])] = raw
    last = holder[calls[-1]]
    shape = {k: last.get(k) for k in ("isSidechain", "userType", "entrypoint", "cwd", "sessionId", "version",
                                      "gitBranch") if k in last}
    now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    results = tail.get("results") or {}
    written, parent = [], last.get("uuid")
    for call in calls:
        if call in returned and call not in answers:
            written.append(returned[call])
            parent = json.loads(returned[call]).get("uuid") or parent
            continue
        answer = results.get(call) or {}
        text = str(answers.get(call, answer.get("text", "")))
        entry = {"parentUuid": holder[call].get("uuid"), **shape, "type": "user", "uuid": str(uuid.uuid4()),
                 "message": {"role": "user", "content": [{"type": "tool_result", "content": text,
                                                         "is_error": bool(answer.get("is_error", True)),
                                                         "tool_use_id": call}]},
                 "timestamp": now, "toolUseResult": text, "sourceToolAssistantUUID": holder[call].get("uuid")}
        written.append(json.dumps(entry))
        parent = entry["uuid"]
    for text in tail.get("texts") or ():
        entry = {"parentUuid": parent, **shape, "type": "user", "uuid": str(uuid.uuid4()),
                 "message": {"role": "user", "content": str(text)}, "timestamp": now}
        written.append(json.dumps(entry))
        parent = entry["uuid"]
    temporary = transcript.with_name(f".{transcript.name}.rewrite")
    temporary.write_text("\n".join([*lines[: cut + 1], *written]) + "\n", encoding="utf-8")
    temporary.replace(transcript)
    return len(written)


def _login_refused(text: str, provider: str, reason: str, status: int | None, resets_at: float | None) -> Any:
    from auto_research.harness.runtime import LoginRefused

    return LoginRefused(text, provider=provider, reason=reason, status=status,
                        resets_at=resets_at if reason == "usage_limit" else None)


def _shell_prefix(folder: Any, member: Any, *, network: bool = True) -> Any:
    """The CLI's ``CLAUDE_CODE_SHELL_PREFIX`` (it runs ``<prefix> '<command line>'`` for each shell
    command): a script in the runtime-owned ``folder`` (bound read-only in the jail) that unsets the
    model's key variables, then runs the command line in ``bash``; without ``network`` (the unit's
    reach), inside :data:`NO_NETWORK`."""
    import os
    import shlex

    if not network and not Path(NO_NETWORK[0]).is_file():
        raise RuntimeError(f"{NO_NETWORK[0]} is not on this host, so a unit without network cannot "
                           "run the CLI's shell; install util-linux")
    names = sorted({*KEY_VARIABLES, *([member.key_env] if member.key_env else [])})
    run = " ".join(NO_NETWORK) + " " if not network else ""
    path = folder / "shell-prefix"
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o755)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(f'#!/bin/sh\nunset {" ".join(shlex.quote(n) for n in names)}\nexec {run}/bin/bash -c "$1"\n')
        os.fchmod(handle.fileno(), 0o755)
    os.replace(tmp, path)
    return path


async def _stopped(reader: asyncio.Task | None) -> None:
    """``reader`` cancelled and ended (a cancel of the caller passes)."""
    if reader is None or reader.done():
        return
    reader.cancel()
    await asyncio.gather(reader, return_exceptions=True)


def _observe(task: asyncio.Future) -> asyncio.Future:
    """``task`` with its outcome read when it ends (an interrupt nobody awaits)."""
    task.add_done_callback(lambda done: done.cancelled() or done.exception())
    return task


def _request(message_id: str | None, usage: Mapping[str, Any] | None) -> dict[str, Any]:
    """A request being gathered; its ``size`` is its first usage's prompt classes (``message_start``'s:
    the request as sent), what the compaction reads when the CLI gives no figure of its own."""
    first = dict(usage or {})
    size = sum(int(first.get(key) or 0) for key in (
        "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")) or None
    return {"id": message_id, "text": [], "parts": [], "calls": [], "stop": None, "usage": first, "size": size}


def _response_text(response: Any) -> str:
    """A tool's response as its PostToolUse hook carries it, as text: a string as it is; a shell's
    ``stdout`` and ``stderr``; content blocks' text; anything else as JSON."""
    if isinstance(response, str) or response is None or isinstance(response, list):
        return _text(response)
    if isinstance(response, Mapping) and ("stdout" in response or "stderr" in response):
        return "\n".join(filter(None, [str(response.get("stdout") or ""), str(response.get("stderr") or "")]))
    return json.dumps(_without_payloads(response), default=str)


#: The keys under which a tool response carries a file's bytes (a PDF or image ``Read`` returns).
_PAYLOAD_KEYS = frozenset({"base64", "data"})


def _without_payloads(value: Any) -> Any:
    """``value`` with each file payload (a long string under :data:`_PAYLOAD_KEYS`) replaced by its
    size, so a ledger line records what was read, not megabytes of base64 (LV2: 3.5 MB lines)."""
    if isinstance(value, Mapping):
        return {key: (f"[{len(item)} characters of base64 data]"
                      if key in _PAYLOAD_KEYS and isinstance(item, str) and len(item) > 1000
                      else _without_payloads(item)) for key, item in value.items()}
    if isinstance(value, list):
        return [_without_payloads(item) for item in value]
    return value


#: The page images a paged ``Read`` renders (the CLI runs ``pdftoppm -jpeg``), by suffix.
_PAGE_MIMES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}


def _canonical(arguments: Mapping[str, Any]) -> str:
    return json.dumps(dict(arguments), sort_keys=True, default=str)


def _text(content: Any) -> str:
    """A tool result's content as text (the CLI gives a string or a list of content blocks)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    return "\n".join(str(part.get("text", "")) if isinstance(part, Mapping) else str(part)
                     for part in content if not isinstance(part, Mapping) or part.get("type") == "text")


def _history_text(messages: Sequence[Any]) -> str:
    """The conversation a new session starts after, as text before its first message: the earlier
    turn's record and the task's preamble (a fresh CLI session holds no conversation of ours)."""
    lines: list[str] = []
    for message in messages:
        if isinstance(message, ModelMessage):
            lines.append(message.content)
        elif isinstance(message, ModelResponse):
            if message.content:
                lines.append(f"[your earlier answer] {message.content}")
            lines += [f"[your earlier call] {call.name} {_canonical(call.arguments)}"
                      for call in message.tool_calls]
        elif isinstance(message, ToolResultMessage):
            lines += [f"[its result: {part.name}] {part.content}" for part in message.results]
    return "\n\n".join(lines)


#: What the CLI's ``Read`` runs to page through a PDF, and the host package that ships it (user
#: ruling 2026-11-23: the host's, which every agent jail mounts read-only through ``/usr``).
PDF_PAGER = "pdftoppm"
PDF_PAGER_PACKAGE = "poppler-utils"


def _pager_in_jail() -> bool:
    """Whether ``pdftoppm`` resolves inside an agent jail as the jailed CLI resolves it: the jail's
    system mounts (``jail.unit_policy(kind="agent")``, as every unit's CLI gets) and the ``PATH`` its
    launcher keeps (this process's)."""
    import os
    import subprocess
    import tempfile

    from auto_research.sandbox import jail

    with tempfile.TemporaryDirectory(prefix="ar-pager-check-") as folder:
        tmp, home = Path(folder) / "tmp", Path(folder) / "home"
        tmp.mkdir(mode=0o700)
        policy = jail.unit_policy(kind="agent", read=(), tmp=tmp, home=home, label="pager-check")
        argv, env = jail.command(policy, ["/bin/sh", "-c", f"command -v {PDF_PAGER}"],
                                 env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
        done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
    return done.returncode == 0 and bool(done.stdout.strip())


def check_pdf_pager() -> None:
    """Launch check ``pdf_pager``: a unit on claude-agent-sdk that holds ``read_paper`` reads each
    paper with the CLI's ``Read``, which pages through a PDF with ``pdftoppm``; without it in the
    unit's jail every page range fails and the whole PDF goes to the model (LV2: a librarian over
    its budget). Refused, naming the package, when such a unit may run on a member naming this runtime
    (a member of its model role, or any member a spawn may choose, ``units.spawn.choosable_members``: a
    parent picks a child's model at spawn, row 6a M) and the jail finds no ``pdftoppm``."""
    from auto_research.models import load_registry
    from auto_research.units.definitions import TOOL_SETS, launch_definitions
    from auto_research.units.spawn import choosable_members

    registry = load_registry()
    chosen = any(member.runtime == ClaudeAgentRuntime.name for _name, member in choosable_members())
    readers = sorted(
        label for label, definition in launch_definitions().items()  # each template and each starting seat
        if PAPER_TOOL in {tool for name in definition.tool_sets for tool in TOOL_SETS.get(name, ())}
        and registry.problem(definition.model) is None
        and (chosen or any(handle.config.runtime == ClaudeAgentRuntime.name
                           for handle in registry.resolve(definition.model).handles))
    )
    if not readers or _pager_in_jail():
        return
    raise RuntimeError(
        f"{', '.join(readers)} read papers on {ClaudeAgentRuntime.name}, whose Read pages through a PDF "
        f"with {PDF_PAGER}, and the agent jail finds none: install {PDF_PAGER_PACKAGE} on this host "
        "(the jail mounts its /usr)")


__all__ = ["PDF_PAGER", "PDF_PAGER_PACKAGE", "check_pdf_pager", "ClaudeAgentRuntime", "ClaudeTurnError", "NATIVE", "PREFIX", "SERVER"]

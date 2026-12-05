"""The openai-codex unit runtime (Phase 3 step 3, row AO; CLAUDE.md §9.1, §9.2).

A unit whose model member names ``harness: openai-codex`` runs its turns on the Codex app-server
(``openai_codex.CodexClient``, JSON-RPC over stdio), through the driver (``units.runtime.
SessionDriver``, ``harness.driven.DrivenTurn``): :class:`CodexRuntime` is one session, one Codex
thread, mapped onto ``harness.runtime.Runtime``.

- **The process** runs inside the unit's jail (``units.runtimes.agent_jail``: its reach, its
  ``/tmp``, a home of its own), started by ``units.runtimes.agent_launcher`` keeping only the
  member's pass-list (``sandbox.agent_env.agent_env_names``) and, for an executing unit, in the unit's
  default environment (ruling (a): its shell runs where the unit's REPL does). The jail is the wall
  for files; Codex's own sandbox only takes the network from the shell's commands (a permission
  profile writing everywhere with network off, enforced by its seccomp filter alone, no nested
  sandbox; LV2 ruling 4), approvals ``never`` (an escalation a command asks is refused).
- **The prompt** (``SessionSpec.system``: ``conventions.md`` + the role's) replaces Codex's
  (``baseInstructions``); the conversation before the opening message is injected as Responses
  items (``thread/inject_items``).
- **Tools** (ruling R6): Codex keeps its shell as it ships it (unified exec, ruling S2:
  ``exec_command``, a command still running past its wait going on as a background session, and
  ``write_stdin`` to such a session) and the hosted web search; every call is a log and counted
  (``Request`` calls named by item type, ``commandExecution`` and ``write_stdin``), its result the
  output Codex recorded for the model (``function_call_output``), and a background command's end a
  result of its own (``<call id>:completed``, the whole output and exit code); background commands
  are ended at an interrupt, a reseed and the close (``thread/backgroundTerminals/clean``). Its edit (``apply_patch``; no unit holds an edit tool),
  ``request_user_input``, the sleep and clock tools and the rest are off (:data:`CONFIG`,
  :data:`CATALOG_FIELDS`); the three MCP resource tools (``list_mcp_resources``,
  ``list_mcp_resource_templates``, ``read_mcp_resource``) no setting removes, so their calls are logs
  as well (``codex.<tool>``). The model catalog entry of the member's model is rewritten
  (:func:`catalog`) for direct tools and no tool-search hop. Our tools are
  the door (``guard.server.DoorHttpServer``, Streamable-HTTP MCP behind a bearer token), minus
  :data:`units.runtimes.BASIC_TOOLS`. The agent's shell sees neither the door's token nor the model
  key (``shell_environment_policy``), and the key is held in memory only, never in a file there.
- **One response, one ``Request``**: Codex 0.148+ lets every request hold several calls (no setting
  turns parallel calls off but Responses Lite, which only Codex's bundled OpenAI models use and
  which the catalog rewrite turns off for direct tools), and a call's item may start before or after its response ends. The
  thread is opened with raw events on: the response's output items (``rawResponseItem/completed``:
  its text and calls) and its end (``rawResponse/completed``, with its usage, sent before its calls
  drain) frame one ``Request`` holding every call. A door call is held until the driver has read the
  ``Request`` holding it (:class:`_Gate`), then runs under the call's own id (the item id is the
  model's call id); a runtime call's result that completes first waits for that ``Request``.
- **Steers**: Codex records a steer as a ``userMessage`` item just before the request that reads it;
  one recorded with no request after it (the turn ended first) is never sampled but stays in the
  thread (E13, spike P3); one taken but not yet recorded when the turn is interrupted is dropped
  (``keeps_unsampled`` tells the driver which). A ``TextSampled`` is emitted at the first sign of
  the request after the steer's item.
- **Stops**: Codex has no client stop hook (its hooks are trusted command hooks), so the driver's
  stop policy continues a turn by a new Codex turn on the same thread (``stop_hook=False``). An
  interrupt ends the turn ``interrupted``; the shell commands it leaves running are cleaned
  (``thread/backgroundTerminals/clean``).
- **Context**: Codex's own compaction is deferred as late as it goes (:data:`CONFIG`, about 90% of
  the window, :attr:`CodexRuntime.compacts_at`); ours (§9.12, row CX) fires below it in Codex's own
  order (LV2 ruling 2: the held results handed back and recorded, :meth:`CodexRuntime.settle`, then
  the interrupt), forks the thread for its sections (:meth:`CodexRuntime.fork`) and restarts the session on a new thread
  (:meth:`CodexRuntime.reseed`, the same seeding path as a new session's history).
- **Cost and size**: each response is booked once, at its ``rawResponse/completed``, priced by litellm
  over OpenAI's own usage object Codex carries there (``usageMetadata.metadata``); a fork's thread
  carries no raw events, so a fork's responses are booked from the thread's usage report. The
  request's size is that response's whole input, counted once (``ModelResponse.prompt_tokens``).
  Each booking is marked billed to the subscription or the API by the credential the app-server
  runs on.
- **Login** (row AUTH): an OpenAI member signs in with the user's ChatGPT login first
  (``models.logins.resolve_credential``): a copy of the login's ``auth.json`` in the session's
  ``CODEX_HOME`` (``cli_auth_credentials_store="file"``, ``forced_login_method="chatgpt"``), written
  back at close when Codex refreshed it; else its key, in memory only. A turn the subscription refuses
  (``codexErrorInfo`` ``unauthorized``/``usageLimitExceeded``) is ``Failed(LoginRefused)``, and
  :meth:`CodexRuntime.fail_over` closes the app-server and goes on in a new one on the key, on a new
  thread carrying the old rollout's items (R2e's resume path; main's ruling (B): Codex 0.171 refuses
  ``account/login/start apiKey`` under ``forced_login_method="chatgpt"``, "API key login is disabled.
  Use ChatGPT login instead.", and without it would write the key into ``auth.json``).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import math
import re
import shutil
import subprocess
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from auto_research.harness.runtime import Failed, Request, Stopped, TextSampled, ToolResult
from auto_research.harness.tools import ToolOutcome
from auto_research.models.types import ModelMessage, ModelResponse, ModelUsage, ToolCall
from auto_research.models.providers._responses import codex_breakdown_usage, codex_response_usage

#: The door's MCP server name (the model sees the namespace ``mcp__guard`` with each tool's bare name).
SERVER = "guard"

#: The permission profile every unit session's commands run under (:data:`CONFIG`).
PERMISSION_PROFILE = "unit"

#: Codex settings every unit session runs under (process ``--config`` overrides; an unknown key is
#: ignored silently, so ``tests/test_unit_runtime_codex.py`` reads each one's effect off the request
#: body, the shell's environment and the session's home). Off: goals, sub-agents, image generation,
#: image viewing (an image reaches the model only through the door's sanitiser), the shell snapshot (it replays
#: the process's environment past ``shell_environment_policy``), plugins and apps (a marketplace
#: synced over the network at start), the plan tool, ``request_user_input``, bundled skills, the
#: environment-context message; the API key kept in memory (``cli_auth_credentials_store``), no
#: ``auth.json``. Off since Codex 0.171 (each on by default there): the sleep tool, a steer pre-empting
#: the response in flight (``instant_interrupt``: a steer is read at the next request, E13), and a turn
#: kept alive until a lost connection recovers (``unbounded_connection_retries``: the turn fails, the
#: unit's recorded failure). On: unified exec as shipped (ruling S2); the hosted web search only for a
#: unit holding the ``web`` tool set with network in its reach (:func:`_web_search`; ``disabled`` here). Codex's own compaction waits for its window-derived threshold (spike P2.5: it cannot
#: be switched off).
CONFIG: dict[str, Any] = {
    # (``preferred_auth_method`` is gone: Codex 0.171 ignores it, "`preferred_auth_method` is ignored".)
    "forced_login_method": "api",
    "cli_auth_credentials_store": "ephemeral",
    "features": {"goals": False, "multi_agent": False, "image_generation": False, "view_image": False,
                 "shell_snapshot": False, "plugins": False, "apps": False, "sleep_tool": False,
                 "instant_interrupt": False, "unbounded_connection_retries": False},
    "tools": {"update_plan": {"enabled": False}, "experimental_request_user_input": {"enabled": False}},
    "skills": {"bundled": {"enabled": False}},
    "include_environment_context": False,
    "web_search": "disabled",
    "model_auto_compact_token_limit": 10**12,
    # The shell's commands run without network (LV2 ruling 4): a permission profile writing
    # everywhere (the unit's jail bounds that) with network off, which Codex enforces with its seccomp
    # filter alone, no nested sandbox (codex-rs ``linux-sandbox/src/linux_run_main.rs``: full disk
    # write and no managed proxy apply the filter in-process). The app-server's own traffic (the
    # model, the door, the hosted web search) is not a command's and is untouched.
    "default_permissions": PERMISSION_PROFILE,
    "permissions": {PERMISSION_PROFILE: {"filesystem": {":root": "write"}, "network": {"enabled": False}}},
}

#: The catalog fields rewritten for a unit (spike P2.2): direct tools instead of code mode, the MCP
#: tools in the request instead of behind a tool-search hop, no ``apply_patch``, and no catalog-driven
#: experimental tool (Codex 0.171's newer models list ``clock``, ``request_user_input_async``,
#: ``send_message_to_user_async``, which add the clock, sleep and asynchronous-message tools).
#: Codex 0.148+ dropped ``supports_parallel_tool_calls``: parallel calls are always on.
CATALOG_FIELDS: dict[str, Any] = {
    "tool_mode": None, "use_responses_lite": False, "multi_agent_version": None,
    "supports_search_tool": False, "apply_patch_tool_type": None, "experimental_supported_tools": [],
}

def rollouts(home: Path, relative: Path) -> bool:
    """What a session's kept home keeps from one app-server to the next (step 5 R2e,
    ``units.runtimes.prune_home``): the threads' rollouts (``.codex/sessions/**/rollout-*.jsonl``),
    which a resume reads; the rest (a ``config.toml``, ``AGENTS.md``, hooks, rules, memories and
    Codex's own state) is removed at each start, as on a fresh home."""
    return relative.parts[:2] == (".codex", "sessions") and len(relative.parts) > 2 \
        and relative.name.startswith("rollout-") and relative.name.endswith(".jsonl")

#: Codex item types of calls its process runs itself (a request with one is emitted when it
#: starts; an ``mcpToolCall`` of the server ``codex`` is one of its MCP resource tools); a hosted
#: ``webSearch`` runs at the provider, inside the streaming request.
_CLIENT_CALLS = frozenset({"mcpToolCall", "commandExecution", "fileChange", "dynamicToolCall"})
_CALLS = _CLIENT_CALLS | {"webSearch"}

#: The answer to Codex's ``request_user_input`` (off by :data:`CONFIG`; answered should a model's
#: defaults bring it back): this unit reaches people through its channel.
USER_INPUT_ANSWER = "Send this question with the message tool, to=\"human\"; its reply comes to you there."

#: Codex's own tools a unit keeps (R6; :data:`CONFIG`), under the names their calls are logged by.
NATIVE_DEFINITIONS: tuple[dict, ...] = tuple(
    {"name": name, "description": description, "input_schema": {"type": "object", "properties": {}}}
    for name, description in (
        ("commandExecution", "Codex's shell (exec_command): runs a command in the unit's jail, in the "
                             "background past its wait."),
        ("write_stdin", "Codex's shell input: writes to a background command and reads its output."),
        ("webSearch", "Codex's hosted web search."),
        ("codex.list_mcp_resources", "Codex's MCP resource listing."),
        ("codex.list_mcp_resource_templates", "Codex's MCP resource template listing."),
        ("codex.read_mcp_resource", "Codex's MCP resource reader."),
    ))

#: The ledger kind (``<role>.session.<kind>``) of a request framed at its call.
LATE_EVENT = "request_framed_at_call"

#: The ledger kind (``<role>.session.<kind>``) of a settle that gave up waiting.
SETTLE_EVENT = "outputs_not_recorded"

#: The ledger kind (``<role>.session.<kind>``) of an interrupt's shells that were not ended.
UNCLEAN_EVENT = "terminals_not_cleaned"

#: The notification ending one model response (``experimentalRawEvents``), sent before the
#: response's calls drain; ``thread/tokenUsage/updated`` comes only after they ran.
RESPONSE_DONE = "rawResponse/completed"
#: One output item of that response, sent as it completes (before ``RESPONSE_DONE``).
RESPONSE_ITEM = "rawResponseItem/completed"

#: A shell call's output when the command goes on running in the background (unified exec).
BACKGROUND = re.compile(r"Process running with session ID \d+")

#: The ``ToolResult`` id suffix of a background command's completion (its call's own result is
#: the output the model read when the command went to the background).
COMPLETED_SUFFIX = ":completed"

#: A held door call whose request the driver never read (the Codex turn ended first).
NOT_RUN = "{name} was not run: the turn ended before it."

#: A call the compaction fork makes (it writes the record and calls nothing).
NOT_RUN_IN_FORK = "{name} was not run: answer with the record alone."

#: Codex compacts on its own at about this share of the window it reports (spike P2.5: a 16,000-token
#: catalog window, reported as 15,200, compacted after a request of 17,775 tokens and not after one of
#: 13,673); our forced line sits below it (``units.runtime.session_context``).
OWN_COMPACTION_SHARE = 0.9

#: Codex error kinds → the HTTP status they stand for (``CodexErrorInfo``); a variant carrying
#: ``httpStatusCode`` gives its own.
_STATUS = {"unauthorized": 401, "usageLimitExceeded": 429, "badRequest": 400,
           "contextWindowExceeded": 400, "serverOverloaded": 503, "internalServerError": 500}


class CodexTurnFailed(RuntimeError):
    """A Codex turn that ended ``failed``: its error message, and the HTTP status it stands for
    (``status_code``, read by ``harness.loop.provider_status``), when one is known."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def turn_failure(error: Any) -> tuple[CodexTurnFailed, bool]:
    """A failed turn's ``TurnError`` as an exception, and whether the model provider answered with
    it: a status known (from the error kind, its ``httpStatusCode``, or an ``unexpected status NNN``
    in its message; Codex forwards none for a 400) or the provider's own error body as the message
    (``{"error": ...}``). Anything else is a failure of the runtime itself."""
    message = str(getattr(error, "message", None) or error or "the Codex turn failed")
    info = getattr(getattr(error, "codex_error_info", None), "root", None)
    kind = getattr(info, "value", None)
    status = _STATUS.get(kind) if isinstance(kind, str) else None
    if status is None and info is not None and not isinstance(kind, str):
        dumped = info.model_dump(mode="json", by_alias=True) if hasattr(info, "model_dump") else {}
        for value in (dumped.values() if isinstance(dumped, dict) else ()):
            if isinstance(value, dict) and isinstance(value.get("httpStatusCode"), int):
                status = value["httpStatusCode"]
    if status is None:
        found = re.search(r"\bstatus (\d{3})\b", message)
        status = int(found.group(1)) if found else None
    try:
        body = json.loads(message)
    except ValueError:
        body = None
    provider = status is not None or (isinstance(body, dict) and isinstance(body.get("error"), dict))
    return CodexTurnFailed(message, status), provider


def catalog(launcher: Path, env: dict[str, str], model: str, out: Path) -> Path | None:
    """A model catalog holding ``model``'s bundled entry with :data:`CATALOG_FIELDS`, written to
    ``out`` (``model_catalog_json``); ``None`` when Codex bundles no entry for ``model`` (a model of
    another vendor's endpoint, which Codex serves direct tools already). Read through ``launcher``
    (the session's jail): ``codex debug models --bundled``."""
    listing = subprocess.run([str(launcher), "debug", "models", "--bundled"], env=env,
                             capture_output=True, text=True, timeout=60, check=True)
    entry = next((m for m in json.loads(listing.stdout)["models"] if m.get("slug") == model), None)
    if entry is None:
        return None
    out.write_text(json.dumps({"models": [{**entry, **CATALOG_FIELDS}]}), encoding="utf-8")
    return out


def door_timeout_s(unit: Any) -> int:
    """Codex's MCP tool timeout for the door (``tool_timeout_sec``): above the longest door call the
    configuration allows (guard/DOCS.md): the unit's longest toolkit call ceiling, the sandbox's
    default, the longest ``wait_for_reply``; plus ``door_media_margin_s`` (``env.runtime_timeouts``)
    for the door's result step beyond the call (``guard.server.mcp_content``: a paper's first parse,
    about 40 s, and the wait behind the process-wide parse lock)."""
    from auto_research.env import coder_wait_limits_s, runtime_timeouts, sandbox_call_timeout_default

    longest = max(sandbox_call_timeout_default(), coder_wait_limits_s()[2])
    registry = getattr(unit, "registry", None) or getattr(getattr(unit, "tools", None), "registry", None)
    if registry is not None:
        for definition in registry.tool_definitions():
            kind = registry.kind_for_function(definition["name"])
            longest = max(longest, registry.call_timeout_ceiling(kind))
    return longest + math.ceil(runtime_timeouts().door_media_margin_s)


def _overrides(config: dict[str, Any]) -> list[str]:
    from auto_research.sandbox.coder.codex_sdk import _flatten_overrides

    return _flatten_overrides(config)


def _canonical(arguments: Any) -> str:
    return json.dumps(arguments or {}, sort_keys=True, default=str)


def history_items(messages: list) -> list[dict[str, Any]]:
    """The conversation before a session's opening message as Responses items: user and assistant
    texts (a tool round, which a session's seed holds only as a record, as the text it shows). Its
    figures and documents go with the opening message (:func:`_media`)."""
    items: list[dict[str, Any]] = []
    for message in messages:
        role = getattr(message, "role", "user")
        if isinstance(message, (ModelMessage, ModelResponse)):
            text = message.content
        else:  # a ToolResultMessage
            text = "\n\n".join(f"[{p.name}] {p.content}" for p in getattr(message, "results", ()))
            role = "user"
        if not text:
            continue
        kind = "output_text" if role == "assistant" else "input_text"
        items.append({"type": "message", "role": "assistant" if role == "assistant" else "user",
                      "content": [{"type": kind, "text": text}]})
    return items


def _media(messages: Any) -> tuple[list[Any], list[Any]]:
    """The figures and documents the earlier conversation carries (user messages and tool results),
    each document once: they go with the opening message (:meth:`CodexRuntime.send`)."""
    figures: list[Any] = []
    documents: list[Any] = []
    for message in messages or ():
        parts = getattr(message, "results", None) or [message]
        for part in parts:
            figures.extend(getattr(part, "figures", None) or ())
            for doc in getattr(part, "documents", None) or ():
                if all(d.sha256 != doc.sha256 for d in documents):
                    documents.append(doc)
    return figures, documents


@dataclass
class _Draft:
    """The model response in progress (its texts and calls, from its response items) and the
    results of runtime calls whose ``Request`` is not out yet."""

    texts: list[str] = field(default_factory=list)
    calls: list[ToolCall] = field(default_factory=list)
    results: list[ToolResult] = field(default_factory=list)

    def empty(self) -> bool:
        return not (self.texts or self.calls)


class _Gate:
    """The door as the session's MCP server sees it (what ``guard.server.mcp_server`` reads at each
    request): the open turn's tools minus the runtime's own, and a call that waits for its
    ``item/started`` and for the driver to have read its ``Request``, then runs through the
    session's door under the call's id."""

    def __init__(self, runtime: CodexRuntime) -> None:
        self.runtime = runtime

    @property
    def tools(self) -> Any:
        return self.runtime.spec.door.tools

    @property
    def omit(self) -> frozenset[str]:
        # The turn's door already omits the unit's basic tools (``SessionDriver``: the runtime's
        # ``omit`` intersected with ``units.runtimes.basic_tools``), so the librarian keeps its own
        # literature ``web_fetch``.
        return frozenset(self.runtime.spec.door.omit)

    async def call(self, name: str, arguments: dict[str, Any], call_id: str | None = None) -> tuple[str, ToolOutcome]:
        if self.runtime._forking:  # a compaction fork's call: it runs nothing (row CX)
            return call_id or "", ToolOutcome(text=NOT_RUN_IN_FORK.format(name=name), is_error=True)
        held = await self.runtime._claim(name, arguments)
        if held is None:
            return call_id or "", ToolOutcome(text=NOT_RUN.format(name=name), is_error=True)
        return await self.runtime.spec.door.call(name, arguments, held)


class CodexRuntime:
    """One Codex session of ``unit`` (module docstring)."""

    name = "openai-codex"
    stop_hook = False
    #: No hook runs before Codex starts a call: the door holds the accepted ``turn_end``'s result
    #: until the interrupt is sent (``units.runtime.SessionDoor.call``).
    pre_tool_hook = False

    def __init__(self, unit: Any) -> None:
        from auto_research.units.runtimes import BASIC_TOOLS, basic_tools

        self.unit = unit
        self.member = unit.model.config
        definition = getattr(unit, "definition", None)
        self.omit: frozenset[str] = basic_tools(definition) if definition is not None else BASIC_TOOLS
        #: Codex's own tools, as its calls are logged (the ledger's record of what the agent held): its
        #: hosted web search only when the unit gets it (:func:`_web_search`).
        self.definitions: tuple[dict, ...] = tuple(
            d for d in NATIVE_DEFINITIONS if d["name"] != "webSearch" or _web_search(definition))
        self.requests = 0
        self.spec: Any = None
        self._client: Any = None
        self._server: Any = None
        self._thread: str | None = None
        self._turn: str | None = None  # the Codex turn in flight
        self._events: asyncio.Queue = asyncio.Queue()
        self._put = 0  # events put on the stream
        self._returned = 0  # events the driver has read
        self._reading = 0  # driver reads in progress
        self._cond: asyncio.Condition | None = None
        self._draft = _Draft()
        self._text = ""  # the turn's last agent text
        self._steers: list[list[Any]] = []  # [token, text, answered] sent, not yet recorded by Codex
        self._unanswered: list[list[Any]] = []  # steers still unanswered when their turn ended
        self._recorded: list[str] = []  # tokens recorded, awaiting a request
        self._tokens = 0
        #: The door's MCP calls Codex started: [name, arguments, item id, claimed, Request index, turn].
        self._started: list[list[Any]] = []
        #: Call id → the index of the ``Request`` holding it (the Codex turn's, emitted).
        self._index: dict[str, int] = {}
        self._native: dict[str, str] = {}  # call id → logged name, for the runtime's own calls
        self._outputs: set[str] = set()  # call ids whose output Codex recorded for the model
        self._background: set[str] = set()  # shell calls still running as background sessions
        self._expects_output: set[str] = set()  # call ids Codex records a call output for
        self._late: set[asyncio.Task] = set()  # :meth:`_frame_late` timers
        self._serial = 0  # the Codex turn in flight, counted per session
        self._media: tuple[Any, Any] = ((), ())  # the earlier conversation's figures and documents
        self._ended = False  # the Codex turn in flight is over (or none ran)
        self._dropped = False  # a Codex turn of this session ended with a steer it never recorded
        self._closed = False
        self._forking = False  # a compaction fork's turn is running (row CX)
        #: Compactions Codex made on its own (``contextCompaction`` items); ours follows each.
        self.own_compactions = 0
        self._window: int | None = None  # the context window Codex last reported
        self._pump: asyncio.Task | None = None
        self._home: Path | None = None  # the session's home (its CODEX_HOME inside), kept at close
        #: The thread's responses whose usage Codex reported and the meter booked (step 5 R2e): what
        #: the session's close line records, so a resume books only the rollout's later responses.
        self.booked_through = 0
        self._launch: Path | None = None  # the launcher's folder, outside the jail
        #: What the app-server signs in with (``models.logins.Credential``, row AUTH); the driver's
        #: ``session.open`` line names it.
        self.credential: Any = None
        #: The reset (epoch seconds) of a usage limit Codex reported for the turn in flight.
        self._limit_resets: float | None = None
        #: Each thread's cumulative usage as its latest ``thread/tokenUsage/updated`` reported it
        #: (``_counts``): what a fork of it starts from (:meth:`fork`).
        self._totals: dict[str, dict[str, int]] = {}

    @property
    def keeps_unsampled(self) -> bool:
        """Whether the steers no request read stay in the thread (read by the driver once the turn
        ended). One Codex recorded (its ``userMessage`` item) stays: the E13 case, spike P3. One it
        took but never recorded when its turn was interrupted is dropped (measured 2026-11-22), so once
        a turn of this session dropped one, none is claimed kept: the driver hands each back in full
        (a text already in the thread may then reach the model twice, never not at all)."""
        return not self._dropped

    # -- the contract --

    @property
    def home(self) -> Path | None:
        """The session's home on the host (``units.runtimes.session_home``; its ``CODEX_HOME`` is
        ``.codex`` inside), kept at close."""
        return self._home

    @property
    def session_id(self) -> str | None:
        """The session's Codex thread id (its rollout's name)."""
        return self._thread

    async def start(self, spec: Any) -> None:
        from auto_research.env import runtime_timeouts

        await self._begin(spec)
        await asyncio.wait_for(self._seed_thread(spec.history, spec.reason), runtime_timeouts().codex_start_s)

    async def resume(self, spec: Any, session: Mapping[str, Any]) -> None:
        """Reopen a thread an earlier process recorded (``Runtime.resume``; step 5 R2e, probe P12) as a
        NEW thread of a new app-server over the same home, its conversation the old thread's: every
        Responses item the old rollout recorded (messages, reasoning, calls and their outputs; Codex's
        own developer message left to the new thread, which writes its own), injected with
        ``thread/inject_items``. With ``tail`` (a turn the run stopped in) they are first made the
        conversation the ledger holds (:func:`_ledger_tail`: cut after the ledger's last request, every
        call of it answered as the ledger answers it, the texts shown after it); else each call the
        rollout shows without its output takes the door's interrupted answer. Not ``thread/resume``: Codex 0.171 takes ``experimentalRawEvents``
        only on ``thread/start``, and a resumed thread without them loses the request framing (ruling,
        main 2026-11-23). The old thread is left as it ended. With ``unfinished``, the responses never
        booked are booked from the rollout (past ``booked_through``, the count its close booked; a
        dead process booked each response as it ended). A missing rollout or items Codex refuses is :class:`SessionNotResumable`."""
        await self._reopen(spec, session, "resume")

    async def _reopen(self, spec: Any, session: Mapping[str, Any], reason: str) -> None:
        """:meth:`resume`, its ``session.open`` line under ``reason`` (``resume``, ``failover``)."""
        from auto_research.env import runtime_timeouts
        from auto_research.harness.runtime import SessionNotResumable
        from auto_research.units.runtimes import session_home

        thread = str(session.get("session_id") or "")
        unit = self.unit
        home = session_home(unit.monitor.run_id, unit.agent_key or unit.role)
        found = sorted((home / ".codex" / "sessions").rglob(f"rollout-*{thread}.jsonl")) if thread else []
        if not found:
            raise SessionNotResumable(f"its rollout ({thread}) is not in its home {home}")
        dangling, unbooked = await asyncio.to_thread(
            _rollout_state, found[-1], session.get("booked_through"))
        items = await asyncio.to_thread(_rollout_items, found[-1])
        answers = dict(session.get("answers") or {})
        if session.get("tail") is not None:
            # A turn the run stopped in: the conversation the ledger holds, no more (``_ledger_tail``).
            items, injected = _ledger_tail(items, session["tail"], answers)
        else:
            injected = [call for call in dangling if call in answers]
            items += [{"type": "function_call_output", "call_id": call, "output": answers[call]}
                      for call in injected]
        await self._begin(spec)
        try:
            self._thread = (await asyncio.wait_for(asyncio.to_thread(
                self._client.thread_start, self._params), runtime_timeouts().codex_start_s)).thread.id
            await asyncio.to_thread(self._client._request_raw, "thread/inject_items",
                                    {"threadId": self._thread, "items": items})
        except Exception as exc:  # noqa: BLE001 — Codex would not take the conversation up
            await self.close()
            self._thread = None
            raise SessionNotResumable(f"Codex did not take thread {thread}'s items: {exc}") from exc
        booked = unbooked if session.get("unfinished") else []
        for usage in booked:  # billed as the dead process was (its ``session.open``, row AUTH)
            await self._book(usage, billed=session.get("billed"))
        self.booked_through = 0  # the new thread's usage reports, none yet
        await spec.on_session({"session_id": self._thread, "reason": reason, "resumed_from": thread,
                               "items": len(items), "injected": injected, "booked": len(booked)})

    async def _begin(self, spec: Any) -> None:
        """The session's process, before its thread: the door's server, the jail and launcher, the
        app-server signed in, and the thread parameters (:meth:`start`, :meth:`resume`)."""
        from auto_research.env import runtime_timeouts
        from auto_research.guard.server import DoorHttpServer
        from auto_research.models.logins import resolve_credential, seed_codex_home
        from auto_research.sandbox import jail
        from auto_research.units.runtimes import agent_jail, agent_launcher, prune_home

        self.spec = spec
        self._closed = False  # a resume refused closed it; the session then starts anew
        self._cond = asyncio.Condition()
        member, unit = self.member, self.unit
        self._gate = _Gate(self)
        self._server = DoorHttpServer(lambda: self._gate, capability=_capability(member),
                                      limits=_limits(member), viewers=_viewers(unit), name=SERVER)
        await self._server.start()
        cell = agent_jail(unit, label="codex")
        from auto_research.models.logins import retire_codex_copy

        # A copy a dead process left (it may hold a refresh) goes back first (row AUTH).
        await asyncio.to_thread(retire_codex_copy, cell.home / ".codex")
        prune_home(cell.home, rollouts)  # a fresh home but for the threads' rollouts
        inside = cell.policy.home_at or str(cell.home)
        credential = self.credential = resolve_credential(member)
        env = {"CODEX_HOME": f"{inside}/.codex", **self._server.env(), **dict(credential.env)}
        (cell.home / ".codex").mkdir(parents=True, exist_ok=True)
        if credential.login:  # the session's own copy of the login (prune_home removed the last one's)
            seed_codex_home(cell.home / ".codex")
        from auto_research.sandbox.coder.codex_bin import resolve_codex_bin

        # The launcher sits outside the jail (the home is the agent's to write) and goes at close;
        # the home stays (step 5 R2e: a later process may resume the thread from its rollout).
        from auto_research.sandbox.workspace import agent_dir

        self._home = cell.home
        self._launch = jail.private_tmp("agent-launch", agent_dir(unit.monitor.run_id, unit.agent_key or unit.role))
        # Ruling (a): an executing unit's app-server, and so its shell, runs in the unit's default
        # environment (its REPL's and shell's), as the claude-agent-sdk runtime's CLI does.
        launcher, env = agent_launcher(unit, member, resolve_codex_bin(), cell.policy, self._launch, env,
                                       name="codex-jailed", credential=credential)
        config = _config(member, url=self._server.url, token_env=self._server.token_env,
                         timeout_s=door_timeout_s(unit), web=_web_search(getattr(unit, "definition", None)),
                         credential=credential)
        found = await asyncio.to_thread(catalog, launcher, env, member.model, cell.home / "catalog.json")
        if found is not None:
            config["model_catalog_json"] = f"{inside}/catalog.json"
        # Bounded: a start that hangs fails the session's start (the unit's recorded fault); the
        # client is already ours to close (``_connect`` sets it first), which ends the waiting thread.
        await asyncio.wait_for(asyncio.to_thread(self._connect, launcher, env, cell, config),
                               runtime_timeouts().codex_start_s)
        # No ``sandbox`` mode: the session's ``default_permissions`` profile (:data:`CONFIG`) holds
        # (a mode would replace it); approvals ``never``, so an escalation a command asks is refused.
        params: dict[str, Any] = {
            "cwd": cell.cwd, "model": member.model, "approvalPolicy": "never",
            "baseInstructions": spec.system or None,
            # Non-ephemeral: a fork and a thread read (row CX) need the thread's rollout.
            "ephemeral": False,
            # ``rawResponse/completed`` at each model response's end, before its calls drain: the
            # frame of one request (Codex 0.148+ always lets a request hold several calls).
            "experimentalRawEvents": True,
        }
        if member.provider != "openai":
            params["modelProvider"] = member.provider
        self._params = params

    async def _seed_thread(self, history: Any, reason: str) -> None:
        """A new thread of the session's process on the unit's prompt (:meth:`start`'s parameters),
        ``history`` injected before the next ``send`` as Responses items (``thread/inject_items``):
        a new session's history, or a reseed's. Its id goes on the ledger at once
        (``SessionSpec.on_session``, ``reason``), so a run that stops can resume it."""
        self._thread = (await asyncio.to_thread(self._client.thread_start, self._params)).thread.id
        self.booked_through = 0
        report = getattr(self.spec, "on_session", None)  # a spec with no driver records nothing
        if report is not None:
            await report({"session_id": self._thread, "reason": reason})
        # Its media go with the next opening message, through the sanitiser (§9.3.9; row AO).
        self._media = _media(history)
        items = history_items(list(history))
        if items:
            await asyncio.to_thread(self._client._request_raw, "thread/inject_items",
                                    {"threadId": self._thread, "items": items})

    def _connect(self, launcher: Path, env: dict[str, str], cell: Any, config: dict[str, Any]) -> Any:
        from openai_codex.client import CodexClient, CodexConfig

        client = CodexClient(config=CodexConfig(codex_bin=str(launcher), env=env, cwd=str(cell.home),
                                                config_overrides=tuple(_overrides(config))),
                             approval_handler=_approve)
        self._client = client  # closable from here on (a start that times out is closed by close())
        try:
            client.start()
            client.initialize()
            key = env.get(_key_env(self.member))
            if key:
                from openai_codex.generated.v2_all import ApiKeyLoginAccountParams, LoginAccountParams

                client.account_login_start(
                    LoginAccountParams(root=ApiKeyLoginAccountParams(api_key=key, type="apiKey")))
        except BaseException:
            client.close()
            self._client = None
            raise
        return client

    def _account_reset(self) -> float | None:
        """The reset (epoch seconds) of a rate-limit window at its limit, from the app-server's
        notifications no turn owns (``account/rateLimits/updated``: Codex reads the backend's
        rate-limit headers; the failed turn's ``TurnError`` names the reset only as a local clock
        time in its message). Read when a turn on the login failed: the SDK's one reader thread
        routes each message in the order the app-server wrote it, so the notification preceding the
        failure is queued before the turn's completion reached us; drained without blocking (the
        SDK's ``next_notification`` blocks), the latest reset kept."""
        import queue

        pending = getattr(getattr(self._client, "_router", None), "_global_notifications", None)
        while pending is not None:
            try:
                note = pending.get_nowait()
            except queue.Empty:
                break
            if getattr(note, "method", "") == "account/rateLimits/updated":
                self._limit_resets = _limit_reset(getattr(note, "payload", None)) or self._limit_resets
        return self._limit_resets

    async def send(self, message: ModelMessage) -> None:
        from auto_research.guard.server import mcp_content

        figures, documents = self._media
        self._media = ((), ())
        content = await mcp_content(
            ToolOutcome(text=message.content, figures=[*figures, *message.figures],
                        documents=[*documents, *(getattr(message, "documents", ()) or ())]),
            _capability(self.member), _limits(self.member), _viewers(self.unit))
        items = [{"type": "text", "text": c.text} if c.type == "text"
                 else {"type": "image", "url": f"data:{c.mimeType};base64,{c.data}"} for c in content]
        started = await asyncio.to_thread(self._client.turn_start, self._thread, items)
        self._serial += 1
        self._turn, self._ended, self._text = started.turn.id, False, ""
        self._limit_resets = None
        self._draft, self._recorded, self._index = _Draft(), [], {}
        self._pump = asyncio.ensure_future(self._run_pump(started.turn.id))

    async def steer(self, text: str, *, figures: Sequence[Any] = ()) -> str | None:
        turn = self._turn
        if turn is None or self._ended:
            return None
        self._tokens += 1
        token = f"steer{self._tokens}"
        sent: Any = text
        if figures:
            # A child's report's figures, as image items after the text (as send builds a turn's
            # input, each through the sanitiser and the adapters' media checks).
            from auto_research.guard.server import mcp_content

            content = await mcp_content(ToolOutcome(text=text, figures=list(figures)),
                                        _capability(self.member), _limits(self.member), _viewers(self.unit))
            sent = [{"type": "text", "text": c.text} if c.type == "text"
                    else {"type": "image", "url": f"data:{c.mimeType};base64,{c.data}"} for c in content]
        # Listed before it is sent: Codex may record it before the answer to the steer reaches us. Matched
        # by the text Codex records (``_user_message``: its parts' texts joined, an image part's empty).
        recorded = "\n".join(str(i.get("text", "")) for i in sent) if isinstance(sent, list) else text
        entry = [token, recorded, False]  # token, text, answered
        self._steers.append(entry)
        try:
            await asyncio.to_thread(self._client.turn_steer, self._thread, turn, sent)
        except Exception:  # noqa: BLE001 — "no active turn to steer": the turn ended first
            for pending in (self._steers, self._unanswered):
                if entry in pending:
                    pending.remove(entry)
            return None
        entry[2] = True
        if entry in self._unanswered:  # taken, and the turn's end was mapped before the answer
            self._unanswered.remove(entry)
            self._dropped = True
        return token

    async def interrupt(self) -> None:
        turn = self._turn
        if turn is None or self._ended:
            return
        try:
            await asyncio.to_thread(self._client.turn_interrupt, self._thread, turn)
        except Exception:  # noqa: BLE001 — the turn ended first; its completion is on the stream
            pass

    async def next_event(self) -> Any:
        cond = self._cond
        self._reading += 1
        if cond is not None:
            async with cond:
                cond.notify_all()
        try:
            event = await self._events.get()
        finally:
            self._reading -= 1
        self._returned += 1
        return event

    @property
    def compacts_at(self) -> int | None:
        """Where Codex compacts on its own (spike P2.5: it cannot be switched off, only deferred to
        about 90% of its window): :data:`OWN_COMPACTION_SHARE` of the window it last reported
        (``modelContextWindow``), ``None`` before its first report."""
        return int(self._window * OWN_COMPACTION_SHARE) if self._window else None

    async def fork(self, instruction: str, schema: type) -> dict | None:
        """An ephemeral fork of the idle thread (``thread/fork``: the thread itself is untouched) and
        one turn on it carrying ``instruction`` with ``schema`` as its strict ``outputSchema``; the
        answer is its last agent message, parsed (spike P2.6). The fork runs no tool of ours: the door
        answers its calls "not run" (``_Gate``, :data:`NOT_RUN_IN_FORK`) and the turn goes on. A
        call of Codex's own (its shell) ends the fork turn at once (its commands cleaned) as no
        answer, as does an answer that does not parse: ``None``, so it is asked once more. A failed
        turn, or none ending within ``runtime_fork_timeout_s``, raises."""
        from auto_research.env import runtime_timeouts
        from auto_research.models.providers._responses import _strict_json_schema_format

        # ``excludeTurns``: the answer leaves out the turns (the fork still holds them); Codex 0.171
        # refuses an ephemeral fork of a paginated thread without it.
        forked = await asyncio.to_thread(self._client.thread_fork, self._thread,
                                         {"ephemeral": True, "excludeTurns": True})
        thread = forked.thread.id
        # A fork carries its thread's cumulative usage over (Codex seeds it from the rollout's last
        # report; probe 2026-12-02), so its responses are what its own reports add to it.
        total = dict(self._totals.get(self._thread) or _counts(None))
        self._forking = True
        started = None
        text, native, ended = "", None, None
        try:
            async with asyncio.timeout(runtime_timeouts().fork_s):
                started = await asyncio.to_thread(
                    self._client.turn_start, thread, [{"type": "text", "text": instruction}],
                    {"outputSchema": _strict_json_schema_format(schema)["schema"]})
                async for note in _notes(self._client, started.turn.id):
                    method, payload = getattr(note, "method", ""), getattr(note, "payload", None)
                    root = getattr(getattr(payload, "item", None), "root", getattr(payload, "item", None))
                    kind = getattr(root, "type", "")
                    kind = getattr(kind, "value", kind)
                    if method == "item/started" and kind in _CLIENT_CALLS and kind != "mcpToolCall" \
                            and native is None:
                        native = kind
                        await asyncio.to_thread(self._client.turn_interrupt, thread, started.turn.id)
                    elif method == "item/completed" and kind == "agentMessage":
                        text = getattr(root, "text", "") or text
                    elif method == "thread/tokenUsage/updated":
                        # A fork's thread sends no raw events (Codex 0.171 takes them only on
                        # ``thread/start``; probe 2026-12-02): its responses are booked as the change
                        # in the thread's cumulative usage, which a repeated report (a usage-limit
                        # error) leaves as it was and an overflow resets (Codex's
                        # ``TokenUsageInfo::fill_to_context_window``), booking nothing either way.
                        added, total = _total_change(total, getattr(payload, "token_usage", None))
                        await self._book(added)
                    elif method == "turn/completed":
                        ended = getattr(payload, "turn", None)
        except TimeoutError:
            if started is not None:
                await asyncio.to_thread(_quietly, self._client.turn_interrupt, thread, started.turn.id)
            raise
        finally:
            self._forking = False
        if native is not None:
            await asyncio.to_thread(_quietly, self._client._request_raw,
                                    "thread/backgroundTerminals/clean", {"threadId": thread})
            return None
        status = getattr(getattr(ended, "status", None), "value", getattr(ended, "status", None))
        if str(status or "") == "failed":
            raise turn_failure(getattr(ended, "error", None))[0]
        try:
            answer = json.loads(text)
        except ValueError:
            return None
        return answer if isinstance(answer, dict) else None

    async def settle(self, call_ids: list[str]) -> None:
        """Before a compaction interrupts the turn (``harness.driven``; LV2 ruling 2, Codex's own
        order): wait until Codex has recorded each call's output (``function_call_output``, which
        it writes once the door handed the result back; an interrupt first would record a held call
        as aborted, and the fork would read that). Bounded by ``codex_settle_timeout_s``, the wait
        given up recorded (the interrupt then follows as before)."""
        from auto_research.env import runtime_timeouts

        assert self._cond is not None
        # Only calls Codex records an output for (its function calls, the door's included); a
        # hosted web search records none.
        wanted = set(call_ids) & self._expects_output

        def done() -> bool:
            return wanted <= self._outputs or self._ended or self._closed

        try:
            async with asyncio.timeout(runtime_timeouts().codex_settle_s):
                async with self._cond:
                    await self._cond.wait_for(done)
        except TimeoutError:
            await self._note(SETTLE_EVENT, "the call outputs Codex had not recorded before the "
                             "compaction's interrupt", {"missing": sorted(wanted - self._outputs)})

    async def fail_over(self, cause: Any) -> str | None:
        """The login was refused (``Runtime.fail_over``, row AUTH; main's ruling (B)): blocked
        (``models.logins.refuse_login``), the app-server closed (a refreshed login written back),
        and the session going on in a new app-server on the next credential (the key, in memory),
        on a new thread carrying the old thread's items (R2e's resume path), its ``session.open``
        line ``reason: "failover"``. ``None`` when no key is left (nothing changed)."""
        from auto_research.models.logins import refuse_login, resolve_credential

        refuse_login(self.member.provider, reason=cause.reason, resets_at=cause.resets_at)
        credential = resolve_credential(self.member)
        if credential.login or not credential.env or self._thread is None:
            return None
        thread, spec = self._thread, self.spec
        await self.close()
        self._turn, self._ended = None, True
        self._started.clear()
        await self._reopen(dataclasses.replace(spec, history=()), {"session_id": thread}, "failover")
        return self.credential.label

    async def reseed(self, history: list, *, reason: str = "compaction") -> None:
        """A new thread of the same process (:meth:`_seed_thread`): ``history`` before the next
        ``send``, the old thread left as it ended. A turn of the old thread still running (one that
        did not stop for the compaction in time) is interrupted and no longer read. ``reason`` names
        it on ``session.open``; a session whose process is gone (a refused login's that could not be
        reopened, ``reason: "failover"``, row AUTH) starts a new app-server first."""
        if self._client is None:
            await self._begin(self.spec)
            await self._seed_thread(history, reason)
            return
        pump, self._pump = self._pump, None
        if pump is not None and not pump.done():
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
            if self._turn is not None:
                await asyncio.to_thread(_quietly, self._client.turn_interrupt, self._thread, self._turn)
            self._ended, self._turn = True, None
        # The old thread's background commands (a turn's own, or ones left running past an earlier
        # turn) are ended: the new thread never reads them (spike P2.7).
        await asyncio.to_thread(_quietly, self._client._request_raw,
                                "thread/backgroundTerminals/clean", {"threadId": self._thread})
        self._background.clear()
        while not self._events.empty():  # the old thread's, never read by a turn
            self._events.get_nowait()
            self._returned += 1
        self._started.clear()  # calls of the old thread no door call will claim
        await self._seed_thread(history, reason)

    async def close(self) -> None:
        from auto_research.env import runtime_timeouts

        self._closed = True
        for task in list(self._late):
            task.cancel()
        await self._changed()
        pump, self._pump = self._pump, None
        if pump is not None and not pump.done():
            pump.cancel()
        try:
            client = self._client
            if client is not None:
                if self._thread is not None:  # background commands first, then the process
                    try:
                        await asyncio.wait_for(asyncio.to_thread(
                            _quietly, client._request_raw, "thread/backgroundTerminals/clean",
                            {"threadId": self._thread}), runtime_timeouts().codex_clean_s)
                    except TimeoutError:
                        pass  # the process's close ends them (its jail's pid 1 dies with it)
                await asyncio.to_thread(client.close)  # the jail's pid 1 dies with its parent
                self._client = None  # dropped once closed: a close cut short is retried
        finally:
            try:
                server, self._server = self._server, None
                if server is not None:
                    await server.aclose()
            finally:
                if self._launch is not None:
                    shutil.rmtree(self._launch, ignore_errors=True)
                if getattr(self.credential, "login", False) and self._home is not None:
                    # A login Codex refreshed in the session's copy goes back to the user's, and the copy
                    # goes (row AUTH): no refresh token stays in the run folder, which other units read.
                    from auto_research.models.logins import retire_codex_copy

                    await asyncio.to_thread(retire_codex_copy, self._home / ".codex")

    # -- the door's calls --

    def _consumed(self, index: int) -> bool:
        """The driver has read event ``index`` and come back for the next one."""
        return self._returned > index + 1 or (self._returned == index + 1 and self._reading > 0)

    async def _claim(self, name: str, arguments: dict[str, Any]) -> str | None:
        """The id of the started MCP call this door call is (its ``item/started`` in the Codex turn
        in flight; identical calls in order), once the driver has read the ``Request`` holding it;
        ``None`` when that turn ended or the session closed first."""
        assert self._cond is not None
        key, turn = _canonical(arguments), self._serial

        def over() -> bool:
            return self._closed or self._ended or self._serial != turn

        async with self._cond:
            while True:
                entry = next((e for e in self._started
                              if not e[3] and e[5] == turn and e[0] == name and e[1] == key), None)
                if entry is not None:
                    entry[3] = True
                    break
                if over():
                    return None
                await self._cond.wait()

            def read() -> bool:  # its Request is out and the driver has read it
                index = self._index.get(entry[2])
                return index is not None and self._consumed(index)

            await self._cond.wait_for(lambda: read() or over())
            return entry[2] if read() else None

    async def _changed(self) -> None:
        if self._cond is not None:
            async with self._cond:
                self._cond.notify_all()

    # -- the event pump --

    def _emit(self, event: Any) -> int:
        self._events.put_nowait(event)
        self._put += 1
        return self._put - 1

    def _sampled(self) -> None:
        """A model request has begun: the steers Codex recorded before it are read by it."""
        for token in self._recorded:
            self._emit(TextSampled(token))
        self._recorded = []

    def _request(self, usage: ModelUsage | None = None) -> None:
        """Emit the draft's ``Request`` and the results waiting for it; the next request starts a
        new draft. Its door calls may run once the driver has read it (:meth:`_claim`)."""
        draft = self._draft
        # Its size (``prompt_size``) is the response's whole input as OpenAI counts it: the one
        # mapping splits it into fresh, read and written tokens with nothing counted twice.
        response = ModelResponse(content="\n\n".join(draft.texts), tool_calls=list(draft.calls),
                                 stop="tool_use" if draft.calls else "end_turn",
                                 usage=usage or ModelUsage())
        index = self._emit(Request(response))
        self.requests += 1
        self._index.update((call.id, index) for call in draft.calls)
        out = [r for r in draft.results if r.call_id.removesuffix(COMPLETED_SUFFIX) in self._index]
        self._draft = _Draft(results=[r for r in draft.results if r not in out])
        for result in out:
            self._emit(result)

    async def _run_pump(self, turn: str) -> None:
        try:
            async for note in _notes(self._client, turn):
                if await self._on_note(note):
                    return
            raise RuntimeError("the Codex turn's notifications ended before its completion")
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001 — the runtime's own failure, told to the driver
            self._ended = True
            self._emit(Failed(exc if isinstance(exc, Exception) else RuntimeError(repr(exc))))
            await self._changed()

    async def _on_note(self, note: Any) -> bool:
        """Map one notification; ``True`` at the turn's completion."""
        method = getattr(note, "method", "")
        payload = getattr(note, "payload", None)
        item = getattr(payload, "item", None)
        root = getattr(item, "root", item)
        kind = getattr(root, "type", "")
        kind = getattr(kind, "value", kind)
        if method == "item/started" and kind in _CALLS:
            await self._call_started(root, kind)
        elif method == "item/started" and kind in ("reasoning", "agentMessage"):
            self._sampled()
        elif method == "item/completed" and kind == "userMessage":
            self._user_message(root)
        elif method == "item/completed" and kind == "contextCompaction":
            self.own_compactions += 1  # the driver records it and runs ours next (row CX)
        elif method == "item/completed" and kind == "agentMessage":
            self._sampled()
            text = getattr(root, "text", "") or ""
            if text.strip():
                self._text = text
        elif method == RESPONSE_ITEM:
            self._response_item(_params(payload).get("item"))
            await self._changed()  # a call's output recorded: :meth:`settle` may be waiting
        elif method == "item/completed" and kind == "webSearch":
            self._runtime_result(root, kind)  # hosted: no call output is recorded for it
        elif method == "item/completed" and kind == "commandExecution" \
                and str(getattr(root, "id", "")) in self._background:
            self._background_done(root)
        elif method == RESPONSE_DONE:
            # One model response ended (its calls may still run): its ``Request``, with every call
            # it holds and its own usage, booked here, once per response (the thread's usage
            # report is a snapshot Codex also sends after a compaction, an overflow and a
            # usage-limit error, so it books nothing).
            self._sampled()
            usage = codex_response_usage(_params(payload))
            self._request(usage)
            await self._book(usage)
            self.booked_through += 1  # one per response, in the rollout's order
            await self._changed()
        elif method == "thread/tokenUsage/updated":
            self._sampled()
            usage = getattr(payload, "token_usage", None)
            self._window = getattr(usage, "model_context_window", None) or self._window
            if self._thread is not None and getattr(usage, "total", None) is not None:
                self._totals[self._thread] = _counts(usage.total)
        elif method == "turn/completed":
            await self._completed(getattr(payload, "turn", None))
            return True
        return False

    async def _call_started(self, root: Any, kind: str) -> None:
        self._sampled()
        call_id = str(getattr(root, "id", ""))
        arguments: Any = {}
        if kind == "mcpToolCall":
            name, arguments = str(getattr(root, "tool", "")), getattr(root, "arguments", None) or {}
            if str(getattr(root, "server", "")) != SERVER:
                name = f"{getattr(root, 'server', '')}.{name}"
        elif kind == "commandExecution":
            name, arguments = kind, {"command": str(getattr(root, "command", "") or "")}
        elif kind == "fileChange":
            name = kind
            arguments = {"paths": [str(getattr(c, "path", "")) for c in getattr(root, "changes", None) or ()]}
        elif kind == "webSearch":
            name, arguments = kind, {"query": str(getattr(root, "query", "") or "")}
        else:
            name = str(getattr(root, "tool", "") or kind)
            arguments = getattr(root, "arguments", None) or {}
        arguments = arguments if isinstance(arguments, dict) else {"arguments": arguments}
        if kind == "mcpToolCall" and str(getattr(root, "server", "")) == SERVER:
            # It runs once its response's Request is out and read (:meth:`_claim`).
            self._started.append([name, _canonical(arguments), call_id, False, None, self._serial])
            if call_id not in self._index:
                self._late.add(asyncio.ensure_future(self._frame_late(call_id, self._serial)))
            await self._changed()

    async def _frame_late(self, call_id: str, serial: int) -> None:
        """A door call whose item started with no end of its response within
        ``codex_response_grace_s`` (a provider stream that dropped after the call: Codex sends no
        ``rawResponse/completed`` for that attempt and runs the call before it retries): the draft
        is emitted as its ``Request`` (no usage), so the call runs and is counted rather than
        waiting out the door's timeout; recorded."""
        from auto_research.env import runtime_timeouts

        grace = runtime_timeouts().codex_response_grace_s
        try:
            await asyncio.sleep(grace)
            if self._closed or self._ended or self._serial != serial or call_id in self._index:
                return
            if all(call.id != call_id for call in self._draft.calls):
                entry = next((e for e in self._started if e[2] == call_id), None)
                if entry is None:
                    return
                self._draft.calls.append(ToolCall(id=call_id, name=entry[0], arguments=json.loads(entry[1])))
            self._request()
            await self._changed()
            await self._note(LATE_EVENT, f"a call's response did not end within {grace:g} s; "
                             "its request is framed at the call", {"call": call_id})
        finally:
            self._late.discard(asyncio.current_task())

    def _response_item(self, item: Any) -> None:
        """One output item of the model response in progress (``rawResponseItem/completed``): its
        text and calls, under the names their items are logged by, go into the response's
        ``Request`` (the items of a call may start only after the response ended)."""
        if not isinstance(item, dict):
            return
        kind = item.get("type")
        if kind == "message" and item.get("role") == "assistant":
            self._sampled()
            text = "".join(str(c.get("text") or "") for c in item.get("content") or ()
                           if isinstance(c, dict) and c.get("type") == "output_text")
            if text.strip():
                self._draft.texts.append(text)
        elif kind in ("function_call", "custom_tool_call", "web_search_call"):
            self._sampled()
            call = _raw_call(item)
            self._draft.calls.append(call)
            if kind != "web_search_call":  # a hosted search records no call output
                self._expects_output.add(call.id)
            if item.get("namespace") != f"mcp__{SERVER}":
                self._native[call.id] = call.name
        elif kind in ("function_call_output", "custom_tool_call_output"):
            self._output(str(item.get("call_id") or ""), item.get("output"))

    def _output(self, call_id: str, output: Any) -> None:
        """A call's output as Codex recorded it for the model (``function_call_output``): for the
        runtime's own calls (its shell, ``write_stdin``, its resource tools) the ``ToolResult``, the
        text the model reads. A shell command still running past its wait is a background session:
        its completion comes later (:meth:`_background_done`)."""
        self._outputs.add(call_id)
        name = self._native.get(call_id)
        if name is None:
            return  # a door call's output (the door gave the driver its result)
        text = _output_text(output)
        if name == "commandExecution" and BACKGROUND.search(text):
            self._background.add(call_id)
        self._result(ToolResult(call_id=call_id, name=name, text=text))

    def _background_done(self, root: Any) -> None:
        """A background command ended (its ``commandExecution`` item completed after its call's
        output): a runtime result of its own, ``<call id>:completed``, carrying the whole output and
        the exit code (what ``write_stdin`` may not all have shown the model)."""
        call_id = str(getattr(root, "id", ""))
        self._background.discard(call_id)
        text = str(getattr(root, "aggregated_output", None) or "")
        exit_code = getattr(root, "exit_code", None)
        text = f"{text}\n[exit code {exit_code}]" if exit_code is not None else text
        status = getattr(root, "status", None)
        status = str(getattr(status, "value", status) or "")
        self._result(ToolResult(call_id=f"{call_id}{COMPLETED_SUFFIX}", name="commandExecution",
                                text=text, is_error=status in ("failed", "declined")))

    def _user_message(self, root: Any) -> None:
        """A steer Codex recorded into the thread (matched by its text, in order)."""
        text = "\n".join(str(getattr(getattr(c, "root", c), "text", "") or "")
                         for c in getattr(root, "content", None) or ())
        for position, (token, steered, _) in enumerate(self._steers):
            if steered == text:
                self._recorded.append(token)
                del self._steers[position]
                return

    def _runtime_result(self, root: Any, kind: str) -> None:
        status = getattr(root, "status", None)
        status = str(getattr(status, "value", status) or "")
        if kind == "commandExecution":
            text = str(getattr(root, "aggregated_output", None) or "")
            exit_code = getattr(root, "exit_code", None)
            text = f"{text}\n[exit code {exit_code}]" if exit_code is not None else text
        elif kind == "fileChange":
            text = f"{status}: " + ", ".join(str(getattr(c, "path", "")) for c in getattr(root, "changes", None) or ())
        elif kind == "mcpToolCall":  # Codex's own MCP resource tools
            result, error = getattr(root, "result", None), getattr(root, "error", None)
            text = json.dumps(result.model_dump(mode="json") if hasattr(result, "model_dump") else result,
                              default=str) if result is not None else str(getattr(error, "message", error) or status)
        else:
            action = getattr(root, "action", None)
            text = json.dumps(action.model_dump(mode="json") if hasattr(action, "model_dump") else action,
                              default=str) if action is not None else status
        name = f"{getattr(root, 'server', '')}.{getattr(root, 'tool', '')}" if kind == "mcpToolCall" else kind
        self._result(ToolResult(call_id=str(getattr(root, "id", "")), name=name, text=text,
                                is_error=status in ("failed", "declined")))

    def _result(self, result: ToolResult) -> None:
        """A runtime call's result: out at once when its ``Request`` is, else held for it."""
        base = result.call_id.removesuffix(COMPLETED_SUFFIX)
        if base in self._index:
            self._emit(result)
        else:
            self._draft.results.append(result)  # its request is still streaming

    async def _completed(self, turn: Any) -> None:
        status = getattr(turn, "status", None)
        status = str(getattr(status, "value", status) or "")
        if not self._draft.empty() or self._draft.results:
            self._request()
        self._dropped = self._dropped or any(answered for _, _, answered in self._steers)
        self._unanswered = [entry for entry in self._steers if not entry[2]]
        self._recorded, self._steers = [], []
        self._ended, self._turn = True, None
        # The turn's started calls are no later turn's (a call never sent is no later twin's).
        self._started.clear()
        await self._changed()
        if status == "interrupted":
            # The shell commands an interrupt leaves running are this session's to end (spike P2.7);
            # a clean that fails is recorded and the turn still stops (a filed turn stays filed).
            try:
                await asyncio.to_thread(self._client._request_raw, "thread/backgroundTerminals/clean",
                                        {"threadId": self._thread})
            except Exception as exc:  # noqa: BLE001 — recorded; the session's close ends its processes
                await self._note_unclean(exc)
            self._emit(Stopped(interrupted=True, content=self._text))
        elif status == "failed":
            error = getattr(turn, "error", None)
            refused = _login_refusal(error) if getattr(self.credential, "login", False) else None
            cause, provider = turn_failure(error)
            if refused is not None:
                from auto_research.harness.runtime import LoginRefused

                resets = self._account_reset() if refused == "usage_limit" else None
                self._emit(Failed(LoginRefused(
                    f"the Codex turn failed on the login: {cause}", provider=self.member.provider, reason=refused,
                    status=cause.status_code, resets_at=resets), provider=self.member.provider))
            else:
                self._emit(Failed(cause, provider=self.member.provider if provider else None))
        else:
            self._emit(Stopped(stop="end_turn", content=self._text))

    async def _note_unclean(self, exc: BaseException) -> None:
        """Record that the shells an interrupt left running could not be ended now (the session's
        close ends them with its process)."""
        await self._note(UNCLEAN_EVENT, "the shells its interrupted turn left running were not ended "
                         "now; the session's close ends them", {"error": repr(exc)[:500]})

    async def _note(self, kind: str, summary: str, data: dict[str, Any]) -> None:
        """One ``<role>.session.<kind>`` ledger line (never failing the turn)."""
        record = getattr(self.unit, "_record", None)
        if record is None:
            return
        try:
            await record(f"{self.unit.role}.session.{kind}", level=4,
                         summary=f"{self.unit.agent_key or self.unit.role}: {summary}", data=data)
        except Exception:  # noqa: BLE001 — a record that fails never fails the turn
            pass

    async def _book(self, usage: ModelUsage | None, *, billed: str | None = None) -> None:
        """Book one response's usage, billed as ``billed`` says (a dead process's, at a resume), else
        by the credential the app-server runs on."""
        from auto_research.observability import current_cost_meter

        meter = current_cost_meter()
        if meter is None or usage is None:
            return
        try:
            await meter.record_call(self.unit.model.role, self.member, usage,
                                    billed=billed or getattr(self.credential, "billed", None) or "api")
        except Exception:  # noqa: BLE001 — cost accounting never breaks a turn
            pass


async def _notes(client: Any, turn: str):
    """The turn's notifications, read on a daemon thread of its own (a cancel cannot reach a thread
    blocked on the SDK's queue; ``sandbox/DOCS.md``, the coder's poll)."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    def hand(value: Any) -> bool:
        try:
            loop.call_soon_threadsafe(queue.put_nowait, value)
        except RuntimeError:  # the loop is gone: the session was torn down
            return False
        return True

    def poll() -> None:
        while True:
            try:
                note = client.next_turn_notification(turn)
            except BaseException as exc:  # noqa: BLE001 — re-raised in the pump
                hand(exc)
                return
            if not hand(note) or getattr(note, "method", "") == "turn/completed":
                return

    threading.Thread(target=poll, name=f"codex-unit-{turn}", daemon=True).start()
    while True:
        note = await queue.get()
        if isinstance(note, BaseException):
            raise note
        yield note
        if getattr(note, "method", "") == "turn/completed":
            client.unregister_turn_notifications(turn)
            return


def _quietly(call: Any, *args: Any) -> None:
    """``call(*args)``, its failure ignored (a best-effort clean-up of a compaction fork)."""
    try:
        call(*args)
    except Exception:  # noqa: BLE001 — the fork's outcome stands whatever the clean-up does
        pass


def _approve(method: str, params: dict[str, Any] | None) -> dict[str, Any]:
    """Answer a request the app-server routes to the client (on its reader thread, at once): the
    door's tool calls accepted, any other server's declined; ``request_user_input`` pointed at the
    channel; a command or patch approval accepted (the jail is the wall)."""
    params = params or {}
    if method.endswith("elicitation/request"):
        return {"action": "accept", "content": {}} if params.get("serverName") == SERVER else {"action": "decline"}
    if method == "item/tool/requestUserInput":
        return {"answers": {str(q.get("id")): {"answers": [USER_INPUT_ANSWER]}
                            for q in params.get("questions") or () if isinstance(q, dict)}}
    return {"decision": "accept"}


def _key_env(member: Any) -> str:
    from auto_research.models.keys import env_var_names

    return member.key_env or env_var_names(member.provider)[0]


def _web_search(definition: Any) -> bool:
    """Whether a unit of ``definition`` gets Codex's hosted web search: it holds the ``web`` tool set
    (the search stands for its ``web_search``) and its reach has network (step 5, G1)."""
    return definition is not None and "web" in definition.tool_sets and definition.reach.network


def _config(member: Any, *, url: str, token_env: str, timeout_s: int, web: bool,
            credential: Any = None) -> dict[str, Any]:
    """:data:`CONFIG`, the door's server, the member's endpoint and reasoning effort, the hosted web
    search when ``web`` (:func:`_web_search`), and the shell's environment without the door's token
    and the model key (the app-server itself reads both). Under a login (``credential``, row AUTH)
    the credentials live in the session's ``auth.json`` copy and only a ChatGPT login is taken
    (learn.chatgpt.com/docs/auth: ``cli_auth_credentials_store``, ``forced_login_method``)."""
    config = json.loads(json.dumps(CONFIG))
    if getattr(credential, "login", False):
        config.update(cli_auth_credentials_store="file", forced_login_method="chatgpt")
    config["web_search"] = "live" if web else "disabled"
    config["mcp_servers"] = {SERVER: {"url": url, "bearer_token_env_var": token_env,
                                      "tool_timeout_sec": timeout_s}}
    config["shell_environment_policy"] = {"exclude": [token_env, _key_env(member)]}
    if member.base_url:
        if member.provider == "openai":  # a built-in provider: its endpoint, not a provider block
            config["openai_base_url"] = member.base_url
        else:
            config["model_providers"] = {member.provider: {
                "name": member.provider, "base_url": member.base_url, "wire_api": "responses",
                "env_key": _key_env(member)}}
            config["model_provider"] = member.provider
    effort = ((member.parameters or {}).get("reasoning") or {}).get("effort")
    if effort:
        config["model_reasoning_effort"] = effort
    return config


#: ``codexErrorInfo`` kinds that are the login's (``CodexErrorInfo``), and the refusal each is.
LOGIN_ERRORS: Mapping[str, str] = {"unauthorized": "unauthorized", "usageLimitExceeded": "usage_limit"}


def _login_refusal(error: Any) -> str | None:
    """The refusal (``unauthorized``, ``usage_limit``) a failed turn's ``TurnError`` stands for, read
    from its ``codexErrorInfo``; ``None`` for any other failure."""
    info = getattr(getattr(error, "codex_error_info", None), "root", None)
    kind = getattr(info, "value", None)
    return LOGIN_ERRORS.get(kind) if isinstance(kind, str) else None


def _limit_reset(payload: Any) -> float | None:
    """The latest reset (epoch seconds) of a rate-limit window at its limit in an
    ``account/rateLimits/updated`` notification, else ``None``."""
    limits = getattr(payload, "rate_limits", None)
    resets = [float(w.resets_at) for w in (getattr(limits, "primary", None), getattr(limits, "secondary", None))
              if w is not None and w.resets_at is not None and (w.used_percent or 0) >= 100]
    return max(resets) if resets else None


#: The fields of Codex's ``TokenUsageBreakdown`` a booking reads (``_counts``).
_BREAKDOWN_FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens",
                     "reasoning_output_tokens")


def _counts(breakdown: Any) -> dict[str, int]:
    """A ``TokenUsageBreakdown``'s counts by field (zeros for ``None``)."""
    return {name: int(getattr(breakdown, name, 0) or 0) for name in _BREAKDOWN_FIELDS}


def _total_change(previous: dict[str, int], token_usage: Any) -> tuple[ModelUsage | None, dict[str, int]]:
    """What a thread's usage report adds to ``previous`` (its cumulative counts before it), as a
    usage to book, and the new counts. A report whose total did not grow (a usage-limit error repeats
    it) or shrank (an overflow fills the window and zeroes its counts) adds nothing."""
    now = _counts(getattr(token_usage, "total", None))
    added = {name: now[name] - previous.get(name, 0) for name in _BREAKDOWN_FIELDS}
    if any(value < 0 for value in added.values()) or not any(added.values()):
        return None, now
    return codex_breakdown_usage(added), now


def _rollout_state(rollout: Path, booked: int | None = None) -> tuple[list[str], list[ModelUsage]]:
    """What a thread's rollout shows of its dead process (step 5 R2e): the calls with no output
    recorded (in order), and the usage of the responses never booked: those past the first
    ``booked`` when its close recorded how many it booked, else none (each response is booked at
    its ``rawResponse/completed``, when Codex records its usage in the rollout too). A torn last
    line is skipped."""

    open_calls: dict[str, None] = {}
    responses: list[Any] = []
    for raw in rollout.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        payload = row.get("payload") if isinstance(row, dict) else None
        if not isinstance(payload, dict):
            continue
        kind = payload.get("type")
        if row.get("type") == "response_item" and kind in ("function_call", "custom_tool_call"):
            open_calls[str(payload.get("call_id"))] = None
        elif row.get("type") == "response_item" and kind in ("function_call_output", "custom_tool_call_output"):
            open_calls.pop(str(payload.get("call_id")), None)
        elif row.get("type") == "token_usage_record" and isinstance(payload.get("usage"), dict):
            responses.append(payload["usage"])
    unbooked = [codex_breakdown_usage(usage) for usage in responses[booked:]] if booked is not None else []
    return list(open_calls), [u for u in unbooked if u is not None]


#: The Responses item types a rollout records that make up the conversation a resume carries over.
_CONVERSATION_ITEMS = ("message", "reasoning", "function_call", "function_call_output", "custom_tool_call",
                       "custom_tool_call_output", "web_search_call")


def _rollout_items(rollout: Path) -> list[dict[str, Any]]:
    """The conversation a thread's rollout recorded, as the Responses items it holds, in order (a
    resume carries it into a new thread, :meth:`CodexRuntime.resume`): Codex's own developer
    messages left out (the new thread writes its own); a torn last line skipped."""
    items: list[dict[str, Any]] = []
    for raw in rollout.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        payload = row.get("payload") if isinstance(row, dict) and row.get("type") == "response_item" else None
        if not isinstance(payload, dict) or payload.get("type") not in _CONVERSATION_ITEMS:
            continue
        if payload.get("type") == "message" and payload.get("role") in ("developer", "system"):
            continue
        items.append(payload)
    return items


def _ledger_tail(items: list[dict[str, Any]], tail: Mapping[str, Any],
                 answers: Mapping[str, str]) -> tuple[list[dict[str, Any]], list[str]]:
    """The old thread's items as the ledger's turn ends (step 5 R2e): kept through the last call item
    of the ledger's last request, everything after dropped (a response the ledger never recorded,
    texts and outputs after it); then each of its calls answered in call order (Codex's own output
    when the call returned and the ledger's answer is no interrupted one, else the ledger's text),
    then the texts the ledger showed after the batch. Returns the items and the calls answered with
    the ledger's text. :class:`SessionNotResumable` when the rollout does not hold every call."""
    from auto_research.harness.runtime import SessionNotResumable

    calls = [str(c) for c in tail.get("calls") or ()]
    found = {i: str(item.get("call_id")) for i, item in enumerate(items)
             if item.get("type") in ("function_call", "custom_tool_call") and str(item.get("call_id")) in calls}
    if not calls or set(found.values()) != set(calls):
        raise SessionNotResumable("its rollout does not hold the ledger's last request")
    cut = max(found)
    outputs = {str(item.get("call_id")): item for item in items[cut + 1:]
               if item.get("type") in ("function_call_output", "custom_tool_call_output")}
    kept = [item for item in items[: cut + 1]
            if not (item.get("type") in ("function_call_output", "custom_tool_call_output")
                    and str(item.get("call_id")) in calls)]
    results = tail.get("results") or {}
    ours: list[str] = []
    for call in calls:
        if call in outputs and call not in answers:
            kept.append(outputs[call])
            continue
        kept.append({"type": "function_call_output", "call_id": call,
                     "output": str(answers.get(call, (results.get(call) or {}).get("text", "")))})
        ours.append(call)
    kept += [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": str(text)}]}
             for text in tail.get("texts") or ()]
    return kept, ours


def _output_text(output: Any) -> str:
    """A call output's text (a string, or content items: their text, an image as a note)."""
    if isinstance(output, str):
        return output
    if isinstance(output, dict):
        output = output.get("content") or output.get("body") or [output]
    parts = []
    for item in output or ():
        if isinstance(item, dict):
            parts.append(str(item.get("text")) if item.get("text") is not None else f"[{item.get('type')}]")
        else:
            parts.append(str(item))
    return "\n".join(parts)


def _params(payload: Any) -> dict[str, Any]:
    """A notification's parameters as JSON (a raw-event notification the SDK may not type)."""
    params = getattr(payload, "params", None)
    if isinstance(params, dict):
        return params
    dumped = payload.model_dump(mode="json", by_alias=True) if hasattr(payload, "model_dump") else {}
    return dumped if isinstance(dumped, dict) else {}


#: Codex's own MCP resource tools (its server ``codex``), logged as ``codex.<tool>``.
RESOURCE_TOOLS = frozenset({"list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource"})


def _raw_call(item: dict[str, Any]) -> ToolCall:
    """A model call as its response item carries it, under the name its Codex item is logged by:
    the door's tools by their bare name, Codex's shell as ``commandExecution``, its MCP resource tools
    as ``codex.<tool>``, its hosted web search as ``webSearch``."""
    kind, name = item.get("type"), str(item.get("name") or "")
    call_id = str(item.get("call_id") or item.get("id") or "")
    if kind == "web_search_call":
        action = item.get("action") if isinstance(item.get("action"), dict) else {}
        return ToolCall(id=call_id, name="webSearch", arguments={"query": str(action.get("query") or "")})
    if kind == "custom_tool_call":
        return ToolCall(id=call_id, name=name, arguments={"input": item.get("input")})
    try:
        arguments = json.loads(item.get("arguments") or "{}")
    except ValueError:
        arguments = {"arguments": item.get("arguments")}
    arguments = arguments if isinstance(arguments, dict) else {"arguments": arguments}
    namespace = item.get("namespace")
    if namespace == f"mcp__{SERVER}":
        return ToolCall(id=call_id, name=name, arguments=arguments)
    if name == "exec_command":
        rest = {k: v for k, v in arguments.items() if k != "cmd"}
        return ToolCall(id=call_id, name="commandExecution",
                        arguments={"command": str(arguments.get("cmd") or ""), **rest})
    if name in RESOURCE_TOOLS:
        return ToolCall(id=call_id, name=f"codex.{name}", arguments=arguments)
    return ToolCall(id=call_id, name=f"{namespace}.{name}" if namespace else name, arguments=arguments)


def _capability(member: Any) -> Any:
    from auto_research.models.providers import media_capability

    return media_capability(member)


def _limits(member: Any) -> Any:
    from auto_research.models.providers import media_limits

    return media_limits(member)


def _viewers(unit: Any) -> tuple[str, ...]:
    from auto_research.agents.roles import _image_viewers

    return tuple(_image_viewers(unit).get("viewers", ()))


__all__ = ["CATALOG_FIELDS", "CONFIG", "NOT_RUN_IN_FORK", "OWN_COMPACTION_SHARE", "CodexRuntime",
           "CodexTurnFailed", "SERVER", "catalog",
           "door_timeout_s", "history_items", "turn_failure"]

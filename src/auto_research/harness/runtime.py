"""The runtime contract: another agent runtime a unit's turn runs on (Phase 3 step 3, DR1).

Our own loop (``harness.loop.run_loop``) calls the model itself. An agent SDK (claude-agent-sdk,
openai-codex) runs its own loop and model calls; the unit's lifecycle stays outside it, in the
driver (``harness.driven.DrivenTurn``), which reads the runtime through this contract:

- ``send`` starts an SDK turn with a user message; ``steer`` adds a text to the SDK turn in flight;
  ``interrupt`` stops it;
- ``next_event`` reads the session's one event stream (cancel-safe: a cancelled read loses no
  event), mapped by the adapter onto :data:`RuntimeEvent`. A request's ``Request`` event comes
  before any of its calls reaches the door, and ``requests`` counts the ``Request`` events emitted
  so far (the driver reads it at an acceptance to fix the request that held it); a ``TextSampled``
  comes before the ``Request`` that read it. The door's results never come on the stream (the door
  hands them to the driver itself); ``ToolResult`` is the runtime's own tools' only. An interrupt
  with no SDK turn running emits nothing;
- ``stop_hook`` says whether the runtime can block a stop inside its turn (it then asks the
  driver's ``stop_decision`` there); ``keeps_unsampled`` whether a steer no model request read stays
  in the runtime's history (Codex: yes, spike P3).

Session-level calls (``start``, ``fork``, ``reseed``, ``close``) are part of the contract for the
unit's driver (``units.runtime``, DR3) and for context compaction (row CX: the record is built from
the driver's shadow transcript, the sections from :meth:`Runtime.fork`). A runtime that compacts on
its own past some prompt size names it in ``compacts_at`` (tokens; absent or ``None``: never), so
our forced trigger fires below it. A runtime that records a call's result only once it was handed
back, and records an interrupted call as aborted (Codex), has ``settle(call_ids)``: before a
compaction interrupts it, the driver hands back the request's held results and awaits it (bounded),
so the fork reads the real results (LV2 ruling 2); a request the runtime starts meanwhile counts for
nothing.

Guard-free like the rest of the harness: the unit's tool boundary (the door, ``guard.server``) is
the runtime's to call, never this package's. The SDK's own tool calls are logs (ruling R3): the
driver records them under :data:`RUNTIME_TOOL_CALL_EVENT` / :data:`RUNTIME_TOOL_RESULT_EVENT`,
never as ``tool_call`` / ``tool_result``, and they mint nothing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, Union

from auto_research.models.types import ModelMessage, ModelResponse, StopClass

#: Ledger kinds (``<role>.<action>.<kind>``, level 7) of a call to one of the runtime's own tools
#: (read, edit, web, shell; ruling R3) and of its result: logs, never receipts. Data:
#: ``iteration``, ``tool``, ``tool_call_id``, ``args`` (JSON) / ``is_error``, ``chars``, ``text``.
RUNTIME_TOOL_CALL_EVENT = "runtime_tool_call"
RUNTIME_TOOL_RESULT_EVENT = "runtime_tool_result"


@dataclass(frozen=True)
class Request:
    """One model request the runtime made, as a neutral turn: its text, every tool call it issued
    (the door's under the door's tool names, the runtime's own under theirs), its stop and usage."""

    response: ModelResponse


@dataclass(frozen=True)
class ToolResult:
    """The result of a call of one of the runtime's own tools (read, edit, web, shell), as the
    runtime holds it. The door's results never come here (the door hands them to the driver)."""

    call_id: str
    name: str
    text: str
    is_error: bool = False
    figures: Sequence[Any] = field(default_factory=tuple)
    documents: Sequence[Any] = field(default_factory=tuple)


@dataclass(frozen=True)
class TextSampled:
    """The steer ``token`` names is read by the runtime's next :class:`Request`."""

    token: str


@dataclass(frozen=True)
class Stopped:
    """The SDK turn ended: ``stop`` is its last request's stop class; ``interrupted`` when it ended
    on :meth:`Runtime.interrupt` (Claude ``error_during_execution``, Codex ``interrupted``), which
    is a stop, never a failure."""

    stop: StopClass = "end_turn"
    content: str = ""
    interrupted: bool = False


@dataclass(frozen=True)
class Failed:
    """The runtime could not go on. ``provider`` names the vendor when the model provider answered
    with the error (a ``ModelCallFailed``, account-wide by its status); ``None`` for a failure of
    the runtime itself (its process died, its stream broke: the unit's ``HarnessFault``)."""

    cause: BaseException
    provider: str | None = None


RuntimeEvent = Union[Request, ToolResult, TextSampled, Stopped, Failed]


class LoginRefused(RuntimeError):
    """The vendor refused the runtime's login (row AUTH, main's rule 9): the user's subscription
    answered a request with a login-scoped refusal, read from the runtime's own signals. ``reason``
    is ``unauthorized`` (401/403: the login is refused for the process) or ``usage_limit`` (429, the
    subscription's limit: refused until ``resets_at``, epoch seconds, when the runtime says);
    ``status`` the HTTP status it stands for (``status_code``, read by ``harness.loop.provider_status``,
    so a refusal no key relieves is today's account-wide failure)."""

    def __init__(self, message: str, *, provider: str, reason: str, status: int | None = None,
                 resets_at: float | None = None) -> None:
        super().__init__(message)
        self.provider = provider
        self.reason = reason
        self.status = status
        self.resets_at = resets_at

    @property
    def status_code(self) -> int | None:
        return self.status


class SessionNotResumable(RuntimeError):
    """A session an earlier process recorded cannot be reopened (its home or transcript is gone, the
    runtime refused it, another process still holds it): the driver starts a new session seeded
    from the ledger instead (step 5 R2e), recorded with this reason."""


class Runtime(Protocol):
    """An agent runtime one unit's session runs on (package names: ``claude-agent-sdk``,
    ``openai-codex``; the oracle's ``scripted``)."""

    name: str
    stop_hook: bool
    keeps_unsampled: bool
    #: ``Request`` events emitted so far in this session, counted as each is emitted.
    requests: int

    async def start(self, spec: Any) -> None:
        """Bring the session up (the unit's prompt, model member, door, jail; ``units.runtime``)."""

    async def send(self, message: ModelMessage) -> None:
        """Start an SDK turn with ``message``; its events follow on :meth:`next_event`."""

    async def steer(self, text: str, *, figures: Sequence[Any] = ()) -> str | None:
        """Add ``text`` (and the ``figures`` it shows, as images) to the SDK turn in flight; a token
        for :class:`TextSampled`, or ``None`` when no SDK turn is in flight (nothing was sent)."""

    async def interrupt(self) -> None:
        """Stop the SDK turn in flight, leaving the results it already holds or is receiving in
        its history; the :class:`Stopped` event it causes still arrives. With no SDK turn running
        it does nothing and emits nothing."""

    async def next_event(self) -> RuntimeEvent:
        """The session's next event; a cancelled call loses no event."""

    async def fork(self, instruction: str, schema: type) -> dict | None:
        """A structured answer (``schema``, a Pydantic model) from a fork of the idle session: the
        session's own model over its conversation as it stands plus ``instruction``, running no
        tool; the session itself is left unchanged (row CX: the compaction's sections). ``None``
        when the fork gave no structured answer (it is asked once more); a provider or transport
        failure, or no answer within ``runtime_fork_timeout_s`` (``env.runtime_timeouts``),
        raises (the record is then written by code alone, row CX)."""

    async def reseed(self, history: list) -> None:
        """Restart the idle session on a fresh conversation: ``history`` (neutral messages, no
        system message: the session keeps its prompt) goes before the next :meth:`send`, as a new
        session's ``SessionSpec.history`` does. ``requests`` keeps counting (row CX)."""

    async def close(self) -> None:
        """Take the session down, its process tree with it; idempotent. The session's home is kept
        (step 5 R2e: a later process may reopen it)."""

    # Optional (U1, user ruling 2026-12-02): a runtime without it is read by its requests' sizes.
    async def context_size(self) -> int | None:
        """The size in tokens of the session's latest request as the runtime itself computes it for
        its own compaction, asked when the driver reads that request (its calls still held); ``None``
        when the runtime does not answer."""

    # Optional (step 5 R2e): a runtime without it is reseeded from the ledger instead.
    async def resume(self, spec: Any, session: Mapping[str, Any]) -> None:
        """Reopen the session an earlier process recorded instead of starting one (:meth:`start`'s
        place): ``session`` is its recorded ``session.open`` data (``session_id``, ``home``) plus
        ``answers`` (call id → the door's interrupted answer, for a call the session may still show
        without its result) and ``unfinished`` (its SDK turn was running when that process died: what
        it streamed since its last booking is booked now, read from the session's own record);
        ``spec.history`` is empty (the session holds its conversation). Raises
        :class:`SessionNotResumable` when it cannot."""

    # Optional (row AUTH): a runtime without it ends a refused login's turn as today.
    async def fail_over(self, cause: LoginRefused) -> str | None:
        """After a :class:`Failed` carrying ``cause``: the login is refused (``models.logins.
        refuse_login``), the session goes on on the next credential (the same conversation, the SDK
        turn ended), and its label is returned (``primary``, ``fallback1``); ``None`` when no key is
        left, the session left as it was."""


__all__ = [
    "RUNTIME_TOOL_CALL_EVENT", "RUNTIME_TOOL_RESULT_EVENT", "Failed", "LoginRefused", "Request", "Runtime",
    "RuntimeEvent", "SessionNotResumable", "Stopped", "TextSampled", "ToolResult",
]

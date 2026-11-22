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

Session-level calls (``start``, ``transcript``, ``fork``, ``reseed``, ``close``) are part of the
contract for the unit's driver (``units.runtime``, DR3) and for context compaction (row CX).

Guard-free like the rest of the harness: the unit's tool boundary (the door, ``guard.server``) is
the runtime's to call, never this package's. The SDK's own tool calls are logs (ruling R3): the
driver records them under :data:`RUNTIME_TOOL_CALL_EVENT` / :data:`RUNTIME_TOOL_RESULT_EVENT`,
never as ``tool_call`` / ``tool_result``, and they mint nothing.
"""

from __future__ import annotations

from collections.abc import Sequence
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

    async def steer(self, text: str) -> str | None:
        """Add ``text`` to the SDK turn in flight; a token for :class:`TextSampled`, or ``None``
        when no SDK turn is in flight (nothing was sent)."""

    async def interrupt(self) -> None:
        """Stop the SDK turn in flight, leaving the results it already holds or is receiving in
        its history; the :class:`Stopped` event it causes still arrives. With no SDK turn running
        it does nothing and emits nothing."""

    async def next_event(self) -> RuntimeEvent:
        """The session's next event; a cancelled call loses no event."""

    async def transcript(self) -> list:
        """The session's conversation in neutral messages (row CX)."""

    async def fork(self, instruction: str, schema: dict) -> dict:
        """A structured answer from a fork of the session (row CX)."""

    async def reseed(self, messages: list) -> None:
        """Restart the session seeded with ``messages`` (row CX)."""

    async def close(self) -> None:
        """Take the session down, its process tree with it; idempotent."""


__all__ = [
    "RUNTIME_TOOL_CALL_EVENT", "RUNTIME_TOOL_RESULT_EVENT", "Failed", "Request", "Runtime",
    "RuntimeEvent", "Stopped", "TextSampled", "ToolResult",
]

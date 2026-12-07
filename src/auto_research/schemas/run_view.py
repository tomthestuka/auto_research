"""What the UI reads of a run (step 6b, contract B): JSON-ready models ``auto_research.run_access`` returns.

Every model is built by ``run_access`` from production's own records (the run's ledger, its receipt store,
the configuration); none holds a value of its own. A text is a list of :data:`Segment`: plain text, and each
cited value in the box the runtime decided (``provenance.bindings.text_segments``, the decision a model's
text is printed from too: ``bindings.print_segments``).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(extra="forbid", frozen=True)

#: The four boxes a cited value is drawn in (``provenance.boxes``).
BoxKind = Literal["evidence", "choice", "fixed", "paper"]
#: Where a run stands, as :func:`auto_research.run_access.run_summary` reads it.
RunState = Literal["running", "finished", "stopped", "failed", "died", "absent"]


class PlainSegment(BaseModel):
    """Text as it reads, a ⟦ or ⟧ a writer typed printed as a bracket."""

    model_config = _FROZEN

    type: Literal["plain"] = "plain"
    text: str


class BoxSegment(BaseModel):
    """One cited value in its box: drawn for an agent as ``⟦<kind> <shown> <handle>[ <locator>]⟧``."""

    model_config = _FROZEN

    type: Literal["box"] = "box"
    kind: BoxKind
    shown: str = Field(description="The value as shown (3 significant digits), or a quote in its quote marks.")
    handle: str = Field(description="The receipt cited, with its JSON pointer for a value (h#/k).")
    locator: str | None = Field(default=None, description="A paper value's place (Table 2), else null.")


Segment = Annotated[PlainSegment | BoxSegment, Field(discriminator="type")]


class RunSummary(BaseModel):
    """One run: its question, where it stands, who attends it, what it spent and the report versions it published."""

    model_config = _FROZEN

    id: str
    question: str | None = None
    started: str | None = None
    state: RunState
    attended: bool | None = None
    channel: str | None = None
    cost_usd: float | None = None
    error: str | None = None
    resumable: bool = False
    reports: list[int] = Field(default_factory=list)


class OpenQuestion(BaseModel):
    """A question to the human: a seat's (``question``) or a published report's (``report``), and whether it is open."""

    model_config = _FROZEN

    query_id: str
    asked_by: str
    text: list[Segment]
    asked_at: str | None = None
    kind: Literal["question", "report"]
    open: bool


class SessionEntry(BaseModel):
    """One item of a unit's conversation: a message (its text as segments), a tool call or a tool result."""

    model_config = _FROZEN

    kind: Literal["system", "user", "assistant", "tool_call", "tool_result"]
    segments: list[Segment] = Field(default_factory=list)
    name: str | None = None
    call_id: str | None = None
    arguments: dict[str, Any] | None = None
    is_error: bool = False


class SessionTurn(BaseModel):
    """One turn of a unit, rebuilt from the ledger (``agents.history.turns_for``)."""

    model_config = _FROZEN

    id: str
    event: str
    task_receipt: str | None = None
    entries: list[SessionEntry] = Field(default_factory=list)


class SessionView(BaseModel):
    """A unit's whole recorded conversation in a run, turn by turn, and what its model calls cost."""

    model_config = _FROZEN

    run_id: str
    instance: str
    cost_usd: float = 0.0
    turns: list[SessionTurn] = Field(default_factory=list)


class Channel(BaseModel):
    """A human channel a detached run may be launched with, and why it cannot run here when it cannot."""

    model_config = _FROZEN

    name: str
    available: bool
    why: str | None = None


class Problem(BaseModel):
    """One problem the launch check found: where (a JSON pointer into {request, topology, channel}) and what."""

    model_config = _FROZEN

    path: str
    message: str


__all__ = [
    "BoxKind", "BoxSegment", "Channel", "OpenQuestion", "PlainSegment", "Problem", "RunState", "RunSummary",
    "Segment", "SessionEntry", "SessionTurn", "SessionView",
]

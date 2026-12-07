"""Contract C's shapes (``tmp_plan_master_6b.md`` §5 C, main's rulings 2026-12-07): what the UI server
sends and takes, besides the run views ``auto_research.run_access`` returns (their models live in
``auto_research.schemas``, ruling 2). The web's TypeScript is generated from the app's OpenAPI
(``ui/server/openapi.json``), which these models feed.

The event stream (``GET /api/runs/{id}/events``) sends :class:`StreamEvent`\\ s: the SSE ``event`` field
is the update's ``type``, ``id`` its ``seq`` (the ledger sequence of the row that produced it), ``data``
the JSON of ``data``."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

#: A run's state (contract B ``run_summary``): ``died`` is a run whose process is gone with no end line.
RunState = Literal["running", "finished", "stopped", "failed", "died"]
#: A unit's box colour (contract C): grey, blue pulse, amber, green, red, dark grey.
UnitStatus = Literal["not_started", "working", "waiting", "filed", "failed", "stopped"]
#: What kind of node a unit is in the tree (ruling 7): a team unit, the run's overseer (its own top node),
#: a coding link's co-lead (under its holder).
UnitKind = Literal["unit", "overseer", "colead"]
#: A value box (CLAUDE.md §7, value boxes).
BoxKind = Literal["evidence", "choice", "fixed", "paper"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TextSegment(_Model):
    """Written text, shown as written."""

    kind: Literal["text"] = "text"
    text: str


class BoxSegment(_Model):
    """A cited value in the box the runtime draws for it, decided by production's citation parser and
    box code (``provenance``, through ``run_access``), never re-parsed here."""

    kind: Literal["box"] = "box"
    box: BoxKind
    shown: str = Field(description="The value as the box shows it.")
    handle: str = Field(description="The receipt handle (with its pointer) the value is read from.")


Segment = Annotated[TextSegment | BoxSegment, Field(discriminator="kind")]


class RunUpdate(_Model):
    """The run's state and accumulated spend."""

    state: RunState
    cost_usd: float


class UnitUpdate(_Model):
    """One unit instance's box in the run's tree."""

    instance: str
    parent: str | None = Field(description="The instance it reports to; None for a top node.")
    definition: str
    kind: UnitKind
    model: str | None = Field(default=None, description="Its model member, as its spawn or seat recorded it.")
    status: UnitStatus
    cost_usd: float = Field(description="The spend booked to its turns (`cost.call` by instance).")
    stopped_by: str | None = Field(default=None, description="The parent whose stop ended it; None otherwise.")
    can_steer: bool = Field(description="A steer to it can be sent now: the run runs and it is a team unit "
                                        "not stopped.")


ConversationKind = Literal["question", "report", "reply", "notice"]
ReplySource = Literal["ui", "telegram", "cli"]


class ConversationEntry(_Model):
    """One entry of the run's conversation with the human. ``seq`` is stable: the ledger sequence of
    the line it was read from, so a refolded stream yields the same entries."""

    seq: int
    kind: ConversationKind
    at: str = Field(description="When the line was written (the ledger's time, ISO 8601).")
    sender: str | None = Field(default=None, description="The asking or reporting instance; `human` for a reply.")
    text: list[Segment]
    query_id: str | None = Field(default=None, description="A question's or report's query id (answer it by "
                                                           "this id); a reply's: the query it answers.")
    open: bool | None = Field(default=None, description="A question or report: still awaiting the human's reply.")
    source: ReplySource | None = Field(default=None, description="A reply: the front-end it came from.")
    version: int | None = Field(default=None, description="A report: its version (its files under "
                                                          "`/api/runs/{id}/reports/{version}/`).")


class Activity(_Model):
    """Something happened in a unit's session: a session panel showing it refetches."""

    instance: str
    seq: int


class StreamEvent(_Model):
    """One server-sent event: ``type`` is the SSE event name, ``seq`` its id."""

    type: Literal["run", "unit", "conversation", "activity"]
    seq: int
    data: RunUpdate | UnitUpdate | ConversationEntry | Activity


class Problem(_Model):
    """One refusal: ``path`` is a JSON pointer into what was sent (``""`` for the whole)."""

    path: str
    message: str


class Problems(_Model):
    """A request refused for what it holds (HTTP 422)."""

    problems: list[Problem]


# ── talk (contract A behind them) ────────────────────────────────────────────────────────────


class AnswerBody(_Model):
    query_id: str
    text: str


class SteerBody(_Model):
    to: str = Field(description="The unit instance to steer.")
    text: str


class StatusBody(_Model):
    question: str = ""


class TalkReply(_Model):
    """The run's answer to a talk call (contract A)."""

    ok: bool
    text: str


# ── launch, check, resume ────────────────────────────────────────────────────────────────────


class CheckBody(_Model):
    """What the design view would launch. ``request`` and ``topology`` are taken as sent and checked by
    the runtime (each problem's path a pointer into this body), so their shapes are documented by
    ``GET /api/design/schemas``."""

    request: dict[str, Any] = Field(description="A ResearchRequest: question, context, constraints.")
    topology: dict[str, Any] = Field(description="A Topology (GET /api/design/schemas).")
    channel: str | None = Field(default=None, description="The human channel (GET /api/design/channels); "
                                                          "None: the browser only.")


class LaunchBody(CheckBody):
    run_id: str | None = Field(default=None, description="An id to launch under; None: production's id for "
                                                         "this request and topology.")
    new_id: bool = Field(default=False, description="Launch as a new run under an id production mints.")


class Launched(_Model):
    run_id: str


class Duplicate(_Model):
    """HTTP 409 on launch: the same run already exists."""

    duplicate: Literal["running", "finished"]
    run_id: str


class Refused(_Model):
    """HTTP 409 on a talk or resume call the run refused, with its reason."""

    reason: str

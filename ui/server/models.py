"""Contract C's shapes (``tmp_plan_master_6b.md`` §5 C, main's rulings 2026-12-07): what the UI server
sends and takes, besides the run views ``auto_research.run_access`` returns (their models live in
``auto_research.schemas``, ruling 2). The web's TypeScript is generated from the app's OpenAPI
(``ui/server/openapi.json``), which these models feed.

The event stream (``GET /api/runs/{id}/events``) sends :class:`StreamEvent`\\ s: the SSE ``event`` field
is the update's ``type``, ``id`` its ``seq`` (the ledger sequence of the row that produced it), ``data``
the JSON of ``data``."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel

from auto_research.schemas import UnitDefinition

# A text as segments, a run's state and a refusal's problem are contract B's (``schemas.run_view``,
# main's ruling 2): one model each, the same in the run views and the stream.
from auto_research.schemas.run_view import BoxSegment, PlainSegment, Problem, RunState, Segment
# What the list and a session extend (row SV of ui_attention): the runtime's models stay as run_access returns them.
from auto_research.schemas.run_view import RunSummary, SessionEntry

__all__ = ["Activity", "AnnounceBody", "AnswerBody", "BoxSegment", "CheckBody", "Command", "ConversationEntry", "DesignSchemas",
           "Duplicate", "LaunchBody", "LaunchCheck", "LaunchUpdate", "Launched", "LinkActivity", "LinkEntry", "LinkSubmission",
           "LinkUpdate", "Models", "PlainSegment", "Problem", "Problems", "Refused",
           "RunListItem", "RunMark", "RunState", "RunUpdate", "Segment", "StatusBody", "SteerBody", "StopStep", "StopUpdate",
           "StreamError", "StreamEvent", "TalkReply", "Templates", "UnitKind", "UnitSession", "UnitSessionEntry",
           "UnitSessionTurn", "UnitStatus", "UnitSteer", "UnitUpdate"]

#: A unit's box colour (contract C): grey, blue pulse, amber, green, red, dark grey.
UnitStatus = Literal["not_started", "working", "waiting", "filed", "failed", "stopped"]
#: What kind of node a unit is in the tree (ruling 7): a team unit, the run's overseer (its own top node),
#: a coding link's co-lead (under its holder).
UnitKind = Literal["unit", "overseer", "colead"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RunUpdate(_Model):
    """The run's state and accumulated spend."""

    state: RunState
    cost_usd: float


class UnitSteer(_Model):
    """One message the human sent a unit, as its ledger lines record it (row H5 of ui_harness): a steer to it,
    or its copy of an announcement to the whole team (module announce). ``inbox.put`` (``from`` human, ``kind``
    steer or announcement) queues it; ``inbox.shown`` naming its id delivers it; ``inbox.cleared`` naming it ends
    it undelivered; a ``requeued`` put queues it again."""

    msg_id: str = Field(description="The inbox id its `inbox.put` recorded.")
    text: str = Field(description="The text the human sent, as recorded.")
    sent_at: str | None = Field(description="When it was sent: the ledger time (ISO 8601) of its first `inbox.put`.")
    state: Literal["queued", "delivered", "not_delivered"] = Field(description="`queued`: waiting for the unit's next step; `delivered`: a turn was shown "
                                          "it (`inbox.shown`); `not_delivered`: cleared unread (`inbox.cleared`).")
    state_at: str | None = Field(description="The ledger time of the line that set a state other than queued; None "
                                             "while queued.")
    turn: str | None = Field(description="The turn whose `inbox.shown` delivered it; None otherwise.")
    reason: str | None = Field(description="The `inbox.cleared` reason it was not delivered; None otherwise.")
    kind: Literal["steer", "announcement"] = Field(default="steer", description="`steer`: sent to this unit "
                                                   "alone; `announcement`: this unit's copy of the human's words to "
                                                   "the whole team.")


class UnitUpdate(_Model):
    """One unit instance's box in the run's tree."""

    instance: str
    parent: str | None = Field(description="The instance it reports to; None for a top node.")
    definition: str
    kind: UnitKind
    model: str | None = Field(default=None, description="Its model member, as its spawn or seat recorded it.")
    provider: str | None = Field(default=None, description="The provider of its latest booked call (`cost.call` "
                                                           "by instance, its coder's calls excluded); None before "
                                                           "any.")
    model_id: str | None = Field(default=None, description="The model id its latest turn start named "
                                                           "(`unit.turn.start`), else its latest booked call's; "
                                                           "None before either.")
    runtime: str | None = Field(default=None, description="The agent runtime (its harness) its latest "
                                                          "`session.open`, turn start or `unit.spawn` recorded; "
                                                          "None: not recorded (never inferred).")
    status: UnitStatus
    cost_usd: float = Field(description="The spend booked to its turns (`cost.call` by instance).")
    stopped_by: str | None = Field(default=None, description="The parent whose stop ended it; None otherwise.")
    can_steer: bool = Field(description="A steer to it can be sent now: the run runs and it is a team unit "
                                        "not stopped.")
    link: str | None = Field(default=None, description="A co-lead: the id of the coding link it reviews "
                                                       "(`LinkUpdate.id`); None for any other unit. Its `parent` "
                                                       "is its holder, as production records it.")
    since: str | None = Field(default=None, description="When the status shown began: the ledger time (ISO 8601) "
                                                        "of the row that set it; a status shown only because the "
                                                        "run reads dead keeps the time of the last row that set "
                                                        "one.")
    steers: list[UnitSteer] = Field(default_factory=list, description="The steers the human sent it, in the order "
                                                                      "first sent, each with where it stands.")


LaunchState = Literal["starting", "checking", "refused", "started"]
CheckResult = Literal["passed", "warning", "failed", "not_run"]


class LaunchCheck(_Model):
    """One launch check as the preflight checklist recorded it (`preflight.<name>`)."""

    name: str
    result: CheckResult = Field(description="`passed`; `warning` (passed, unproven: its note the warning); `failed` "
                                            "(its note the error); `not_run` (skipped after an earlier failure).")
    note: str | None = Field(default=None, description="What the check recorded: a passing check's note, a "
                                                       "warning, a failure's error, the reason one did not run.")


class LaunchUpdate(_Model):
    """The run's launch before it started, folded from the ledger lines before `run.start` (row L2 of
    ui_launch_nav): sent as each check lands, `started` once at `run.start`; the snapshot holds it only while
    the run has not started."""

    state: LaunchState = Field(description="`starting` (no check yet: the store's start comes first), `checking`, "
                                           "`refused` (the launch's `run.end` refused or failed it), `started`.")
    checks: list[LaunchCheck]
    passed: int | None = Field(default=None, description="Checks passed (warnings included), once the checklist "
                                                         "summed them.")
    total: int | None = Field(default=None, description="Checks registered, with `passed`.")
    error: str | None = Field(default=None, description="A refused launch's error.")


#: Where a coding link stands (row K1 of ui_launch_nav): its coder writes (`coding`), a CI run or the gate runs
#: (`checking`), the co-lead reviews what the gate passed (`reviewing`), landed (`committed`), ended with no commit
#: (`closed`), ended by a stop (`stopped`), its coding program never started (`failed`).
LinkStatus = Literal["coding", "checking", "reviewing", "committed", "closed", "stopped", "failed"]
GateVerdict = Literal["passed", "rejected"]
ReviewVerdict = Literal["approved", "rejected"]


class LinkSubmission(_Model):
    """One submission of a coding link: the CI pipeline's verdict (`gate.result`) and, for a submission the gate
    passed, the co-lead's (`review.result`)."""

    n: int = Field(description="Its place among the link's submissions, from 1.")
    gate: GateVerdict | None = Field(description="None while the gate runs.")
    failing: list[str] = Field(description="A rejected gate's failing checks.")
    review: ReviewVerdict | None = Field(description="None until the co-lead judged it (never, for a gate "
                                                     "rejection).")
    issues: list[str] = Field(description="A rejected review's issues.")
    unjudged: str | None = Field(default=None, description=(
        "Why a submission still waiting for a verdict (its gate's, or the co-lead's after a gate that passed) "
        "will never get one, from the ledger: the `reason` of the `analyst.tool.link_record` line that ended "
        "the link uncommitted (`the link ended (status <s>), no reason recorded` when it has none), `stopped by "
        "<by>` from `pipeline.chain.stopped`, or `the review ended without a verdict` once the next submission "
        "starts. None for a decided "
        "submission (a gate rejection, a co-lead verdict) and for one that may still be judged."))


class LinkUpdate(_Model):
    """One coding link of a holder's coding pipeline (row K1 of ui_launch_nav): its coder, its CI, its co-lead
    and its submissions, folded from the lines the pipeline records with the link's `group` and `brief_id`."""

    id: str = Field(description="`<group>#<brief_id>`.")
    holder: str = Field(description="The unit whose pipeline opened it (the `pipeline.link.open` line's actor).")
    number: int = Field(description="The link's number among its holder's links in the run: the count of the "
                                    "holder's `pipeline.link.open` lines up to its own, across the holder's turns "
                                    "(unique per holder, the number its co-lead's instance carries). Not the "
                                    "`link` its coder lines are tagged with, which restarts in each turn.")
    tool: str | None = Field(description="The tool its brief names (`coder.session_start`).")
    toolkit: str | None = Field(description="The toolkit it authors into.")
    coder: str | None = Field(description="The model member of its coder (`pipeline.link.open`).")
    runtime: str | None = Field(default=None, description="The coder's harness (the pipeline it runs on): the "
                                                          "`runtime` of the link's latest `coder.session_start`; "
                                                          "None: not recorded (never inferred).")
    colead: str = Field(description="The instance of its co-lead unit (`UnitUpdate.instance`; the unit itself "
                                    "opens with the link).")
    call: str | None = Field(default=None, description="The holder's `author_chain` call that filed the link's brief "
                                                       "(its call id: the `call` of `pipeline.chain.filing`); None "
                                                       "when no filing names the link's group.")
    brief_index: int | None = Field(default=None, description="The brief's index in that call's `links`: its id's "
                                                              "number less the number the call's first brief took "
                                                              "(`first` of `pipeline.chain.filing`).")
    last_seq: int | None = Field(default=None, description="The ledger sequence of the link's latest coder line "
                                                           "(`coder.text`, `coder.tool_use`, `coder.tool_result`); "
                                                           "None before any. A change tells the web there is "
                                                           "activity to fetch (`?after=`).")
    status: LinkStatus
    submissions: list[LinkSubmission]
    commit: str | None = Field(description="The commit's sha (the `commit` line), else None.")
    cost_usd: float | None = Field(description="The spend of its coder's calls (`cost.call` with role `coder` "
                                               "naming the link's `group` and `link`); None when no booked "
                                               "call names the link.")


class LinkEntry(_Model):
    """One thing a link's coder did (row K2 of ui_launch_nav): a text it wrote, or a tool it used with the result
    the ledger holds for it. `seq` is the ledger sequence of the `coder.text` or `coder.tool_use` line."""

    seq: int
    at: str = Field(description="When the line was written (the ledger's time, ISO 8601).")
    kind: Literal["text", "tool"]
    text: str | None = Field(default=None, description="A `text` entry: what the coder wrote.")
    tool: str | None = Field(default=None, description="A `tool` entry: the tool's name as the coder's runtime "
                                                       "reports it.")
    input: str | None = Field(default=None, description="A `tool` entry: what it was called with (JSON or the "
                                                        "command, as recorded).")
    result: str | None = Field(default=None, description="A `tool` entry: its result's text, when recorded "
                                                         "(`coder.tool_result`, or the call's own output).")
    is_error: bool | None = Field(default=None, description="A `tool` entry: whether its result is an error, "
                                                            "when recorded.")


class LinkBrief(_Model):
    """A coding link's brief as its holder filed it (`GET /api/runs/{id}/links/{link}/brief`): the item at
    `index` of the `links` of the holder's `author_chain` call `call`, read from that call's `tool_call` row on
    the ledger, so a compaction of the holder's session does not hide it."""

    link: str = Field(description="The link's id, `<group>#<brief_id>`.")
    call: str | None = Field(description="The `author_chain` call that filed the brief (`LinkUpdate.call`); None "
                                         "when no filing names the link's group.")
    index: int | None = Field(description="The brief's index in that call's `links` (`LinkUpdate.brief_index`).")
    brief: dict[str, Any] | None = Field(description="That item of the call's `links`, as the holder wrote it; "
                                                     "None when no call row of the holder holds it.")


class LinkActivity(_Model):
    """A coding link's coder activity, in ledger order (`GET /api/runs/{id}/links/{link}/activity`)."""

    link: str
    entries: list[LinkEntry]


ConversationKind = Literal["question", "report", "reply", "notice", "run"]
ReplySource = Literal["ui", "telegram", "cli"]
#: A run's own line in the conversation (row SV): its first start, each resume, its deciding end; `refused` marks
#: the notice a refused resume leaves (its text the run's own words).
RunMark = Literal["started", "resumed", "finished", "stopped", "failed", "refused"]
#: A human's command (``hitl.commands``; ``/`` alone is ``help``).
Command = Literal["status", "steer", "announce", "stop", "help"]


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
    run: RunMark | None = Field(default=None, description="A `run` entry: what the run's line records (its first "
                                                         "start, a resume, the status its deciding end names); "
                                                         "a refused resume's notice: `refused`.")
    command: Command | None = Field(default=None, description="A notice of the human's command or of the run's "
                                                              "reply to it: the command.")
    to: str | None = Field(default=None, description="A steer's notice (the command and its reply): the unit it "
                                                     "went to.")


class Activity(_Model):
    """Something happened in a unit's session: a session panel showing it refetches."""

    instance: str
    seq: int


class StreamError(_Model):
    """The stream's last event when the run's view cannot be read (main's ruling 5): why, shown to the
    person; sent with a long ``retry``, then the stream closes."""

    reason: str


class StreamEvent(_Model):
    """One server-sent event: ``type`` is the SSE event name, ``seq`` its id. ``end`` (its data the run's
    final ``RunUpdate``) closes the stream of a run that does not run; ``error`` (a :class:`StreamError`)
    closes a stream whose view could not be read. The browser closes its ``EventSource`` on either."""

    type: Literal["run", "launch", "unit", "link", "stop", "conversation", "activity", "end", "error"]
    seq: int
    data: RunUpdate | LaunchUpdate | UnitUpdate | LinkUpdate | StopUpdate | ConversationEntry | Activity | StreamError


class StopStep(_Model):
    """One step of a stop (row S1 of ui_launch_nav), at the ledger time of the row that recorded it."""

    kind: Literal["requested", "accepted", "unit_ended", "link_closed", "notice", "ended"] = Field(
        description="`requested`: the person's /stop (`hitl.command`); `accepted`: the run took it "
                    "(`hitl.command.reply`); `unit_ended`: a unit's end (`unit.end`, in ledger order, leaf to "
                    "root); `link_closed`: a holder's coding pipeline closed (`pipeline.chain.stopped`); `notice`: "
                    "the run's notice to the human, the landing checklist (`hitl.notice`); `ended`: the run ended "
                    "(`run.end`; its `text` the end's error): stopped, or, when a failure or a finish met the stop, "
                    "as that status says.")
    at: str = Field(description="The row's `created_at`.")
    text: str | None = Field(description="What the step says: the unit's end reason, the run's reply or notice, "
                                         "a closed pipeline's summary.")
    unit: str | None = Field(description="The unit instance a `unit_ended` step ended, the holder of a "
                                         "`link_closed` step.")
    source: str | None = Field(description="Where the /stop came from (`ui`, `telegram`, `cli`) on a `requested` "
                                           "step.")


class StopUpdate(_Model):
    """A run's stop, step by step (row S1 of ui_launch_nav, user report 7): one entity per run, folded from the
    /stop command to the run's end. It never changes the run's own state (`RunUpdate.state` reads `running` until
    the run's `run.end`). A `run.resume` ends it: the snapshot holds no stop, and the stream sends one last update
    with state `cleared` and no steps, so a browser drops what it held."""

    state: Literal["requested", "stopping", "stopped", "ended", "cleared"] = Field(
        description="`requested`: sent, the run has not answered; `stopping`: the run accepted it and is closing "
                    "(production accepts every /stop: one sent to a run already stopping or ending on a failure is "
                    "answered so too); `stopped`: the run ended stopped; `ended`: the run ended another way (a "
                    "failure or a finish the stop met; the last step's `text` is the end's error); `cleared`: a "
                    "resume ended the stop (the stream only).")
    steps: list[StopStep]


class RunListItem(RunSummary):
    """One run of ``GET /api/runs``: its summary (``run_access.run_summary``) and what awaits the human."""

    waiting: int = Field(default=0, description="The questions and reports awaiting the human's reply "
                                                "(``run_access.open_questions``, the launch ping excluded), "
                                                "counted only while the run's process holds its lock; 0 "
                                                "otherwise.")
    launching: bool = Field(default=False, description="The run's process holds its lock and its ledger holds no "
                                                       "`run.start` yet: its launch is still checking (a run "
                                                       "with no ledger yet reads running and launching).")


class UnitSessionEntry(SessionEntry):
    """One item of a unit's conversation (``run_access.session``'s), with what the agent map shows of it."""

    brief: list[Segment] | None = Field(default=None, description="A `user` entry that is a task: the brief in "
                                                                   "it, as its receiver read it.")
    title: str | None = Field(default=None, description="A toolkit tool's call or result: the tool's own name "
                                                        "(the last part of its manifest key, as its receipt "
                                                        "records it); None for any other entry, and for a call "
                                                        "whose result minted no toolkit receipt.")


class UnitSessionTurn(_Model):
    """One turn of a unit (``run_access.session``'s ``SessionTurn``)."""

    id: str
    event: str
    task_receipt: str | None = None
    entries: list[UnitSessionEntry] = Field(default_factory=list)


class UnitSession(_Model):
    """A unit's whole recorded conversation (``run_access.session``'s ``SessionView``), each entry a
    :class:`UnitSessionEntry`."""

    run_id: str
    instance: str
    cost_usd: float = 0.0
    turns: list[UnitSessionTurn] = Field(default_factory=list)


class Problems(_Model):
    """A request refused for what it holds (HTTP 422)."""

    problems: list[Problem]


# ── talk (contract A behind them) ────────────────────────────────────────────────────────────


class AnswerBody(_Model):
    query_id: str
    text: str


class AnnounceBody(_Model):
    text: str = Field(description="The human's words to every live agent of the team.")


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
    """HTTP 409 on launch: the same run already exists. ``run_state`` is what the run reads as when it does
    not run (stopped, died, failed, finished; ``None`` while it runs), so the browser can offer to resume or
    view it (main's ruling 8)."""

    duplicate: Literal["running", "finished"]
    run_id: str
    run_state: RunState | None = None


class Refused(_Model):
    """A refusal of ours, with its reason: 404 for a run that does not exist (every route), 409 for a resume
    the run refused. A talk call the run itself answers passes the run's ``{ok, text}`` (``TalkReply``)."""

    reason: str


# ── design (row E1 of ui_e2e: names for the runtime's own shapes, never copies) ─────────────────


class Templates(RootModel[dict[str, UnitDefinition]]):
    """Each definition a seat may instantiate, by name (``run_access.templates``)."""


class Models(RootModel[dict[str, list[str]]]):
    """Each model role and its members' names, in order (``run_access.models``)."""


class DesignSchemas(RootModel[dict[str, dict[str, Any]]]):
    """The JSON Schemas of a topology, a seat and a unit definition, by model name (``run_access.schemas``)."""

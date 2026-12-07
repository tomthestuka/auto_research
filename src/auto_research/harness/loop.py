"""The harness's agent loop: one model call per iteration, every tool call dispatched through a
``ToolSet``, budgets and grace windows, silent turns, fault containment (Phase 3 step 1, A2).

Guard-free. The loop knows tools, calls, budgets and the conversation; it knows nothing of
receipts, citation, reports or ``turn_end``'s validator. Whatever a unit adds to a turn reaches the
loop through five hook points, composed in order (a :class:`Hook` with no-op defaults):

- ``before_turn(ctx)`` — the top of each iteration, after the cap checks;
- ``inject(ctx, boundary=...)`` — texts the loop drains (``boundary=True`` at the top of each
  iteration, ``False`` after each tool call); queued items reach the model only at a legal
  boundary, and the ones never shown are handed back (``requeue``) when the turn ends;
- ``after_model(ctx, response)`` — each response, before its calls are dispatched;
- ``wrap_tool(ctx, run, proceed)`` — middleware around every call (the first hook is outermost);
- ``on_stop(ctx, response)`` — a turn with no tool call: a text blocks the end, ``None`` allows it;

plus ``on_end(ctx, end)`` for every end of the loop, which may add facts to the end's ledger record.

Harness-native rules: a call to a name the iteration's tool snapshot does not declare is answered
"no such tool found" and runs nothing; an argument a declared tool's schema does not take is
refused before the call runs; garbled arguments are answered; an exception escaping a tool (our own
code) ends the turn as the unit's recorded :class:`HarnessFault`; a model call that raises ends it
as :class:`ModelCallFailed`; a cap with a terminal tool to reach opens a grace window and then raises
:class:`ReactBudgetExhausted`; a loop with terminal tools that ends without an accepted terminal
call records its unfiled end (``no_report``).

Ledger lines go through the host (:class:`LoopHost`), which names them ``<role>.<action>.<kind>``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from auto_research.harness.tools import Tool, ToolOutcome, ToolSet
from auto_research.models.types import (
    CUT_OFF_ARGUMENTS,
    REFUSED_TURN_ARGUMENTS,
    ModelMessage,
    ModelResponse,
    ToolCall,
    ToolResultMessage,
    ToolResultPart,
)

#: How many consecutive silent turns one loop nudges through before it ends, when no hook blocks
#: the end. Small on purpose: a continuation is for a model that stopped by accident.
SILENT_TURN_CAP = 2

#: The words of the answer to a call naming no declared tool (ruling 2026-11-18).
NO_SUCH_TOOL = "no such tool found"
#: The words of the refusal of an argument a tool's schema does not take (the same words the
#: toolkit's own input validator writes, ``provenance.inputs``).
UNDECLARED_ARGUMENT = "is not one this tool takes"

#: Ledger event names (``<role>.<action>.<name>``) the loop records. A turn that ended unfiled is
#: recorded as an honest failure by one of ``UNFILED_EVENTS``; a model turn by ``TOOL_CALL_EVENT``
#: (each call it made) or ``SILENT_TURN_EVENT`` (a turn with none, ``data.stop`` its stop reason).
NO_REPORT_EVENT = "no_report"
GRACE_EXHAUSTED_EVENT = "grace_exhausted"
MODEL_CALL_FAILED_EVENT = "model_call_failed"
HARNESS_FAULT_EVENT = "harness_fault"
UNFILED_EVENTS = (NO_REPORT_EVENT, GRACE_EXHAUSTED_EVENT, MODEL_CALL_FAILED_EVENT, HARNESS_FAULT_EVENT)
TOOL_CALL_EVENT = "tool_call"
SILENT_TURN_EVENT = "silent_turn"


# ── failures ────────────────────────────────────────────────────────────────────────────────


class ReactBudgetExhausted(RuntimeError):
    """A role used its whole budget AND its grace window without filing a terminal form.

    Fatal by design (CLAUDE.md §2b): exhausting a cap is not an exit. The alternative — returning
    an unfiled result — is indistinguishable in the ledger from a role that was never asked to
    run, and it is how a completed 14-quantity reproduction was discarded on 2026-09-15.
    """


def safe_repr(value: object) -> str:
    """``repr(value)``, or a placeholder naming its type when that ``repr`` itself raises: a
    failure is recorded and raised whatever its exception's ``__repr__`` does."""
    try:
        return repr(value)
    except Exception:  # noqa: BLE001 — the placeholder is the answer to any failing repr
        return f"<{type(value).__name__} object; its repr raised>"


def safe_str(value: object) -> str:
    """``str(value)``, or a placeholder naming its type when that ``str`` itself raises: the text
    a parent is told of a failure is written whatever the cause's ``__str__`` does."""
    try:
        return str(value)
    except Exception:  # noqa: BLE001 — the placeholder is the answer to any failing str
        return f"<{type(value).__name__} object; its str raised>"


def provider_status(exc: BaseException) -> int | None:
    """The HTTP status a provider error carries: ``status_code`` (Anthropic/OpenAI) or ``code``
    (google-genai), else ``None``."""
    for name in ("status_code", "code"):
        value = getattr(exc, name, None)
        if isinstance(value, int):
            return value
    return None


class UnitTurnFailed(RuntimeError):
    """A unit's turn ended as its recorded failure, with nothing filed on its behalf (§9.3.8).

    The shared base of :class:`ModelCallFailed` and :class:`HarnessFault`: the event naming the
    failure is in the ledger when this is raised. A caller with peers to carry on with contains it
    (the analyst debate drops that worker's report for the round); a caller with none lets it end
    the pass or the run. ``agent`` is the unit's key, ``action`` its loop, ``cause`` the exception
    that ended the turn, ``status_code`` the HTTP status it carries (``None`` for anything that is
    no provider answer), ``provider`` the failing seat's vendor (its error vocabulary).
    """

    def __init__(
        self, message: str, *, agent: str, action: str, cause: BaseException, provider: str = ""
    ) -> None:
        self.agent = agent
        self.action = action
        self.cause = cause
        self.provider = provider
        self.status_code = provider_status(cause)
        super().__init__(message)

    @property
    def account_wide(self) -> bool:
        """A failure of the account rather than of this turn; it ends the run (ruling (c), A4b)."""
        return False


class ModelCallFailed(UnitTurnFailed):
    """A unit's turn ended because its model call raised (D1; every exception since A4, 2026-11-04).

    Raised by the loop when ``model.call`` raises anything — a provider error retry does not fix
    (a 400 such as "prompt is too long", a 401, a transient condition whose retry budget is spent)
    or an exception raised before the provider (building the request). The event
    ``<role>.<action>.model_call_failed`` is already in the ledger when this is raised.
    """

    def __init__(
        self, *, agent: str, action: str, cause: BaseException, provider: str = ""
    ) -> None:
        super().__init__(
            f"{agent}.{action}: a failed model call ended the turn: {safe_repr(cause)}",
            agent=agent, action=action, cause=cause, provider=provider,
        )

    @property
    def account_wide(self) -> bool:
        """An auth refusal, or every key spent — read in the vocabulary of the seat that failed
        (``provider``). It ends the run (ruling (c), A4b), wherever it is raised. A refused login
        (``harness.runtime.LoginRefused``) reaches here only when no key relieved it, whatever its
        reason or status: a subscription is a shared account (main's ruling R6, row AUTH)."""
        if self.status_code in (401, 403):
            return True
        from auto_research.harness.runtime import LoginRefused

        if isinstance(self.cause, LoginRefused):
            return True
        from auto_research.models.retry import is_exhausted_key_error

        return bool(self.provider) and is_exhausted_key_error(self.cause, self.provider)


class RunIncident(RuntimeError):
    """A fault that hits every agent of the run, not the agent whose turn met it (user ruling
    2026-11-23, two failure scopes): a shared service that did not answer once its own retries were
    spent. Raised by our code; the turn it ends is the run's incident (``HarnessFault.account_wide``),
    so the run stops and a shell resume restarts it."""


class HarnessFault(UnitTurnFailed):
    """A unit's turn ended because an exception escaped a tool's executor: a fault of our own code
    (a toolkit's exception is already an ``is_error`` result of its sandbox), §9.3.8 (ruling
    2026-11-18: "a harness failure kills the agent, with a message to its parent agent").

    The model is never shown it. The event ``<role>.<action>.harness_fault`` is in the ledger when
    this is raised; ``tool`` names the call whose execution raised.
    """

    #: Who was told of the fault before it was raised (the unit's parent, set by the host's hook),
    #: or ``None``.
    told: str | None = None
    #: Whose record holds a notice of the fault: ``told``'s recipient, or the human when the notice was only
    #: recorded for the UI (a channel that posts nothing: told nobody); so a later reader sends no second
    #: notice (one record per fault, module ui_runtime row T4).
    noticed: str | None = None

    def __init__(self, *, agent: str, action: str, cause: BaseException, tool: str = "") -> None:
        self.tool = tool
        super().__init__(
            f"{agent}.{action}: a fault in the runtime's own code ended the turn "
            f"(running {tool or 'the loop'}): {safe_repr(cause)}",
            agent=agent, action=action, cause=cause,
        )
        self.status_code = None  # no provider answered: our own code raised
        #: A :class:`RunIncident` raised it (set again from the record when the fault is rebuilt).
        self.incident = isinstance(cause, RunIncident)

    @property
    def account_wide(self) -> bool:
        """A fault of the run rather than of this unit (:class:`RunIncident`): it stops the run, as an
        account-wide model failure does."""
        return self.incident


# ── the hook surface ────────────────────────────────────────────────────────────────────────


@dataclass
class Injection:
    """One text the loop shows the model as a user turn at the next legal boundary.

    ``item`` is the source's own record of it (an inbox entry), opaque to the loop; ``source`` is
    the hook it was drained from (set by the loop), which is told when it is shown (``delivered``)
    or handed it back when the turn ends before showing it (``requeue``); ``summary`` is the
    source's own words for the ledger line that records it shown.
    """

    kind: str
    text: str
    item: Any = None
    source: Hook | None = None
    #: The ledger line's summary when shown (default: "<label> was told: <text>").
    summary: str | None = None
    #: Handed back although shown: a runtime keeps it in its conversation, unanswered (E13; set by
    #: ``harness.driven``). Its source points to it rather than repeating it.
    in_conversation: bool = False
    #: Shown to the model already (set by ``harness.driven`` when the runtime took it): a source
    #: handed it back notes it once.
    shown: bool = False
    #: The figures its user message carries (``FigureRef``: a child's report's, step 6a row S).
    figures: list = field(default_factory=list)


def _user_part(host: Any, item: Injection) -> dict[str, Any]:
    """The ledger part of an injected user message, its figures with it when it carries any (the
    turn's rebuild attaches them where it was shown)."""
    return host.part("user", figures=list(item.figures)) if item.figures else host.part("user")


@dataclass
class ToolRun:
    """One tool call as the wrap chain sees it.

    ``tool`` is the snapshot's tool of that name, ``None`` for a name the snapshot does not
    declare; ``arguments`` is what the tool receives (a hook may rewrite it before ``proceed``).
    A hook adds what the loop carries without reading: ``receipt`` rides the result part
    (``ToolResultPart.receipt``), ``ledger`` joins the ``tool_result`` line's data, ``history``
    joins that line's history part.
    """

    call: ToolCall
    tool: Tool | None
    arguments: dict[str, Any]
    receipt: str | None = None
    ledger: dict[str, Any] = field(default_factory=dict)
    history: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LoopEnd:
    """How the loop ended: ``filed`` (an accepted terminal call), ``unfiled`` (a loop with terminal
    tools that stopped without one), ``done`` (a loop with no terminal tool that stopped or spent
    its cap), ``exhausted`` (a cap and its grace window spent; :class:`ReactBudgetExhausted`
    follows) or ``failed`` (``error`` is the :class:`UnitTurnFailed` that follows)."""

    kind: Literal["filed", "unfiled", "done", "exhausted", "failed"]
    error: BaseException | None = None


Proceed = Callable[[ToolRun], Awaitable[ToolOutcome]]


class Hook:
    """A unit's additions to the loop. Every method is a no-op by default; the loop calls each
    hook's method in list order (``wrap_tool``: the first hook is the outermost layer)."""

    async def before_turn(self, ctx: LoopContext) -> None:
        return None

    async def inject(self, ctx: LoopContext, *, boundary: bool) -> Sequence[Injection]:
        """Texts to show the model: drained at the top of each iteration (``boundary``) and after
        each tool call; queued, and shown at the next boundary the conversation allows."""
        return ()

    def delivered(self, ctx: LoopContext, items: Sequence[Injection]) -> None:
        """``items`` (drained from this hook) were shown to the model."""
        return None

    def requeue(self, ctx: LoopContext, items: Sequence[Injection]) -> int:
        """The turn ends with ``items`` (drained from this hook) never shown: put back what should
        reach a later turn; return how many were put back."""
        return 0

    async def after_model(self, ctx: LoopContext, response: ModelResponse) -> None:
        return None

    async def wrap_tool(self, ctx: LoopContext, run: ToolRun, proceed: Proceed) -> ToolOutcome:
        return await proceed(run)

    async def on_stop(self, ctx: LoopContext, response: ModelResponse) -> str | None:
        return None

    async def on_end(self, ctx: LoopContext, end: LoopEnd) -> Mapping[str, Any] | None:
        """The loop ends (before its end is recorded); a mapping returned joins the end's record."""
        return None


class LoopHost(Protocol):
    """Where the loop's ledger lines go and what names them (the unit that runs the loop)."""

    #: Names the actor in summaries (the role).
    label: str
    #: The unit's key, carried by its failures.
    agent: str

    async def record(
        self, kind: str, *, level: int, summary: str, data: Mapping[str, Any] | None = None
    ) -> None:
        """Ledger the event ``<role>.<action>.<kind>``."""

    def part(self, kind: str, **extra: Any) -> dict[str, Any]:
        """The data entry marking an event as one part of this turn's history; ``figures`` and
        ``documents`` arrive as reference lists."""

    async def model_turn(
        self, response: ModelResponse, iteration: int, *, in_history: bool,
        definitions: list[dict],
    ) -> None:
        """Ledger one returned model turn whole, with the tool set it was offered."""


@dataclass
class LoopContext:
    """What every hook sees of the running loop."""

    action: str
    turn_id: str
    messages: list
    session: dict[str, Any]
    host: LoopHost
    #: The tool snapshot of the current model call (its declarations and its dispatch).
    tools: ToolSet
    iteration: int = 0
    budget_used: int = 0
    in_grace: bool = False
    #: ``(name, arguments)`` of the terminal call a tool accepted this turn, or ``None``.
    terminal_call: tuple[str, dict] | None = None
    _held: Callable[[list], bool] = field(default=lambda messages: False, repr=False)
    _queue: list[Injection] = field(default_factory=list, repr=False)

    def held(self) -> bool:
        """Whether the last provider turn left a server tool unresolved, where nothing but its
        results may follow (injections wait, the conversation is not cut)."""
        return self._held(self.messages)

    def queue(self, kind: str, text: str) -> None:
        """Queue a text for the model at the next legal boundary (never handed back)."""
        self._queue.append(Injection(kind, text))


@dataclass(frozen=True)
class Notices:
    """What the model is told when a grace window opens and on each result inside it.
    ``{grace}``, ``{remaining}`` and ``{finish}`` (the terminal tools' names) are filled in."""

    grace_opened: str = (
        "You have run out of rounds. Finish within {grace} rounds: end your turn with {finish}, "
        "reporting what you actually have, including what is incomplete."
    )
    grace_remaining: str = "\n\n[{remaining} grace round(s) left — end your turn with {finish}.]"


@dataclass
class LoopResult:
    """``messages``: the whole trajectory; ``figures`` / ``documents``: what tools attached (each
    document once); ``terminal_call``: the accepted terminal call, or ``None``."""

    messages: list
    figures: list
    documents: list
    terminal_call: tuple[str, dict] | None


# ── harness rules on a turn ─────────────────────────────────────────────────────────────────


def last_turn_has_unresolved_server_tool(messages: list) -> bool:
    """Is the most recent provider-authored turn mid-server-tool? (A2)

    Scans backwards for the last :class:`ModelResponse` and reads the flag its adapter normalised.
    ``False`` when no provider turn exists yet and for any turn an adapter did not capture.
    """
    for message in reversed(messages):
        if isinstance(message, ModelResponse):
            return bool(getattr(message, "has_unresolved_server_tool", False))
    return False


def continuation_for(response: Any, terminal: frozenset[str]) -> str | None:
    """What to say to a turn that carried no tool calls, or ``None`` to end the loop (F5b).

    Keyed on the normalised stop class, so each case gets the reply its vendor documents:

    - ``end_turn`` (and ``unknown``, judged identically) with (almost) nothing generated is the
      documented empty response. It is nudged, because the model did not mean to stop; a turn
      carrying a real answer is a genuine finish and ends the loop.
    - ``truncated`` ran out of output budget mid-answer, so it is told to finish more compactly.
    - ``paused`` is a server-tool loop at its iteration limit ("send the assistant content back").
    - ``malformed`` is the vendor rejecting its own tool call; re-issuing it is the fix.
    - ``refusal`` and ``transient`` are **not** nudged: a refusal needs a different member and a
      transient needs the retry layer, and repeating the request achieves neither.

    With no terminal tool the absence of tool calls IS the loop's completion signal: ``None``.
    """
    if not terminal:
        return None
    stop = getattr(response, "stop", "unknown")
    if stop in {"refusal", "transient"}:
        return None
    finish = f"Call `{sorted(terminal)[0]}` when your work is complete."
    if stop == "truncated":
        return (
            "Your previous turn was cut off before it finished (the output budget ran out). "
            f"Continue from where it stopped, more compactly. {finish}"
        )
    if stop == "malformed":
        return (
            "Your previous turn contained a tool call the provider could not parse. Re-issue it "
            f"with arguments matching the tool's schema. {finish}"
        )
    if stop == "paused":
        return f"Continue from where you paused. {finish}"
    # `end_turn` and `unknown` are judged on the turn itself: no tool call and nothing produced
    # looks accidental; a turn carrying a real answer answered, whether or not the vendor said so.
    if len((response.content or "").strip()) > 40:
        return None
    return (
        "Your previous turn was empty — no tool call and no answer. Proceed with the next step "
        f"using your best judgement. {finish}"
    )


def _groups(runs: Sequence[ToolRun]) -> Iterator[list[ToolRun]]:
    """The batch in dispatch groups: each maximal run of consecutive ``read_only`` tools is one
    group (run concurrently); every other call is a group of its own (Claude Code's rule). A
    terminal tool always runs alone, in order, so no call of its batch runs beside or after it
    unseen by the hooks that answer calls after an accepted terminal."""
    group: list[ToolRun] = []
    for run in runs:
        if run.tool is not None and run.tool.read_only and not run.tool.terminal:
            group.append(run)
            continue
        if group:
            yield group
            group = []
        yield [run]
    if group:
        yield group


def harness_answer(run: ToolRun) -> ToolOutcome | None:
    """The harness's own answer to a call it never runs, or ``None`` for a call the tool runs: a
    name the snapshot does not declare, garbled JSON arguments, an argument the schema does not
    declare (in that order). A hook that answers a call by name defers to this answer first."""
    call = run.call
    if run.tool is None:
        return ToolOutcome(
            text=f"{call.name}: {NO_SUCH_TOOL}. Call one of the tools declared to you in this turn.",
            is_error=True,
        )
    if call.arguments_error == CUT_OFF_ARGUMENTS:
        # Cut at the output limit (row CAP): the same call again would be cut again (review 5).
        return ToolOutcome(
            text=(
                f"{call.name} was not run: the output budget ran out before its arguments were "
                "complete; re-issue it shorter, or split the work across several calls."
            ),
            is_error=True,
        )
    if call.arguments_error == REFUSED_TURN_ARGUMENTS:
        # A refusal runs no call of its response (review R1).
        return ToolOutcome(
            text=(
                f"{call.name} was not run: {REFUSED_TURN_ARGUMENTS}. Re-issue the calls the work "
                "still needs in your next response."
            ),
            is_error=True,
        )
    if call.arguments_error:
        # A garbled call is answered, never run on what arrived ([I4]).
        return ToolOutcome(
            text=(
                f"{call.name} was not run: its arguments were incomplete or not valid JSON "
                f"({call.arguments_error}). Re-issue the call with complete, valid JSON "
                "arguments."
            ),
            is_error=True,
        )
    undeclared = run.tool.undeclared_arguments(run.arguments)
    if undeclared:
        properties = run.tool.input_schema.get("properties")
        listed = ", ".join(sorted(properties)) if isinstance(properties, Mapping) else ""
        return ToolOutcome(
            text=(
                f"{call.name} was not run: "
                + "; ".join(f"argument {name} {UNDECLARED_ARGUMENT}" for name in undeclared)
                + f". Its arguments: {listed or 'none'}. Re-issue the call with those arguments."
            ),
            is_error=True,
        )
    return None


async def _execute(run: ToolRun) -> ToolOutcome:
    """The innermost layer of the wrap chain: the harness's own answers, then the tool."""
    answer = harness_answer(run)
    if answer is not None:
        return answer
    assert run.tool is not None
    return await run.tool.execute(run.arguments)


class _ToolRaised(Exception):
    """Carries an exception that escaped one call's wrap chain to the loop's fault handling."""

    def __init__(self, run: ToolRun, cause: BaseException) -> None:
        super().__init__(safe_repr(cause))
        self.run = run
        self.cause = cause


class _EndFault(Exception):
    """Carries the first exception raised while ending the loop (a hook's ``requeue`` or
    ``on_end``; every other hook still ran), with what the end did all the same: ``requeued``
    texts handed back, ``extra`` facts the other hooks added."""

    def __init__(self, cause: Exception, *, requeued: int = 0,
                 extra: Mapping[str, Any] | None = None) -> None:
        super().__init__(safe_repr(cause))
        self.cause = cause
        self.requeued = requeued
        self.extra = dict(extra or {})


def _note_ledger_error(failure: BaseException, error: BaseException) -> None:
    """Attach to a failure already decided the exception raised while recording or ending it,
    as a note on the failure (``__notes__``), which is raised unchanged."""
    failure.add_note(f"recording or ending this failure then raised: {safe_repr(error)}")


def _cancelled() -> bool:
    """Whether the running task itself is being cancelled: only then is a ``CancelledError`` a
    cancel (one raised for anything else is a fault of the code that raised it)."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


def _severity(item: BaseException) -> int:
    """How a concurrent group's failures rank (lowest wins): a cancel of this task or another
    ``BaseException``, a spent budget, an account-wide model failure, then any other failure (a
    stray ``CancelledError`` arrives wrapped as a tool fault)."""
    if isinstance(item, asyncio.CancelledError) and not _cancelled():
        return 3
    if not isinstance(item, Exception):
        return 0
    if isinstance(item, ReactBudgetExhausted):
        return 1
    if isinstance(item, ModelCallFailed) and item.account_wide:
        return 2
    return 3


# ── the loop ────────────────────────────────────────────────────────────────────────────────


async def run_loop(
    *,
    model: Any,
    messages: list,
    tools: ToolSet,
    host: LoopHost,
    action: str,
    turn_id: str,
    cap: int,
    absolute_cap: int | None = None,
    grace_rounds: int = 0,
    hooks: Sequence[Hook] = (),
    session: dict[str, Any] | None = None,
    notices: Notices = Notices(),
    held: Callable[[list], bool] = last_turn_has_unresolved_server_tool,
    call_options: Callable[[], Mapping[str, Any]] | None = None,
    counters: TurnCounters | None = None,
    gate: Any = None,
) -> LoopResult:
    """Run one turn's loop over ``messages`` (appended to in place) until it ends.

    Each iteration takes one snapshot of ``tools``: its definitions are what the model is offered
    and its tools serve that response's calls. ``cap`` bounds the iterations that call at least
    one tool not flagged ``free``; ``absolute_cap`` (default ``cap``) bounds every model turn.
    Neither is an exit for a loop whose tools include a terminal one: each opens a grace window of
    ``grace_rounds`` (at the ceiling counted in model turns), whose end raises
    :class:`ReactBudgetExhausted`. A terminal tool's accepted call (no ``is_error``) ends the loop
    after its whole batch is appended. ``held`` is the injection hold rule; ``call_options()``
    returns extra keyword arguments for each model call. ``counters`` continues a turn a run
    resumed mid-turn (step 5 R2d): its iteration, spent budget and grace window as the ledger
    recorded them (:func:`replay_counters`), so a crash grants no budget. ``gate`` (any object with
    an awaitable ``hold()``; a unit's ``guard.stop.StopGate``) is awaited at the top of each iteration
    (before the caps check and the hooks, whose compaction may fork on the model) and immediately
    before each model call: it returns at once, or holds so that no request is sent (row TT: after the
    run's stop nothing new starts). The harness reads nothing else of it.
    """
    loop = _Loop(model=model, messages=messages, tools=tools, host=host, action=action,
                 turn_id=turn_id, cap=cap, absolute_cap=absolute_cap, grace_rounds=grace_rounds,
                 hooks=list(hooks), session=session if session is not None else {},
                 notices=notices, held=held, call_options=call_options, gate=gate)
    if counters is not None:
        counters.apply(loop.ctx, loop.budget)
    return await loop.run()


@dataclass
class Budget:
    """A turn's caps and grace window (§2b, ruling D4), as numbers: ``cap`` as given, ``budget_cap``
    (at least 1) bounding the iterations that spend, ``ceiling`` bounding every model turn and
    leaving room for the grace window, ``grace_total`` (0 for a turn with no terminal tool: its caps
    stay ends), and the window's own counters. The turn's spent budget, iteration and ``in_grace``
    live on its :class:`LoopContext`, where the hooks read them. Shared by the loop and the driven
    turn (``harness.driven``, step 3 DR1)."""

    cap: int
    budget_cap: int
    ceiling: int
    grace_total: int
    #: Spending iterations run inside the budget's grace window.
    grace_used: int = 0
    #: The iteration at which the ceiling's grace window closes, once the ceiling is reached.
    ceiling_grace_end: int | None = None

    @classmethod
    def of(cls, cap: int, absolute_cap: int | None, grace_rounds: int, *, terminal: bool) -> Budget:
        budget_cap = max(1, cap)
        ceiling = max(budget_cap, absolute_cap) if absolute_cap is not None else budget_cap
        # Grace (§2b): a loop with no terminal tool has no exit to force, so its caps stay ends.
        grace_total = grace_rounds if terminal else 0
        # The ceiling leaves room for the grace window: a window a bound can retract is none
        # (the live adversarial cell of 2026-09-15 found it cut short, silently).
        if grace_total:
            ceiling = max(ceiling, budget_cap + grace_total + 1)
        return cls(cap=cap, budget_cap=budget_cap, ceiling=ceiling, grace_total=grace_total)

    def spend(self, ctx: LoopContext, consumed: bool) -> None:
        """An iteration that called a tool not flagged ``free`` spends one round: of the grace
        window inside it, else of the budget."""
        if consumed:
            if ctx.in_grace:
                self.grace_used += 1
            else:
                ctx.budget_used += 1

    def remaining(self, ctx: LoopContext) -> int:
        """Grace rounds left after the current one, for whichever window closes first: the
        budget's (spent calls) or the ceiling's (model turns)."""
        left = ([self.grace_total - self.grace_used - 1]
                if ctx.budget_used >= self.budget_cap else [])
        if self.ceiling_grace_end is not None:
            left.append(self.ceiling_grace_end - ctx.iteration - 1)
        return max(0, min(left)) if left else 0


@dataclass(frozen=True)
class TurnCounters:
    """A turn's counters as its record left them (step 5 R2d: a run that died mid-turn resumes the
    turn with them, so a crash grants no budget): the model turns taken (``iteration``), the budget
    spent, whether a grace window is open, the grace rounds spent in it, and where the ceiling's
    window closes."""

    iteration: int = 0
    budget_used: int = 0
    in_grace: bool = False
    grace_used: int = 0
    ceiling_grace_end: int | None = None

    def apply(self, ctx: LoopContext, budget: Budget) -> None:
        ctx.iteration, ctx.budget_used, ctx.in_grace = self.iteration, self.budget_used, self.in_grace
        budget.grace_used, budget.ceiling_grace_end = self.grace_used, self.ceiling_grace_end


#: One step of a turn's record, oldest first, as :func:`replay_counters` reads it: a model turn
#: the loop appended (``("model", call names)``; a turn with no call: ``()``), or a grace window
#: opened at the top of an iteration (``("grace", "budget" | "ceiling", iteration)``).
CounterStep = tuple


def replay_counters(steps: Sequence[CounterStep], *, free: frozenset[str] | set[str],
                    grace_rounds: int) -> TurnCounters:
    """The counters the loop held after ``steps`` (its own rules, :class:`Budget`): each model turn
    it appended is one iteration; one whose calls are not all ``free`` spends a round, of the grace
    window once one is open, else of the budget; a window opened at the ceiling closes
    ``grace_rounds`` model turns after the iteration that opened it. The batch of the last model
    turn counts as run: the resume answers its open calls before the loop goes on."""
    iteration = budget_used = grace_used = 0
    in_grace, ceiling_end = False, None
    for step in steps:
        if step[0] == "grace":
            in_grace = True
            if step[1] == "ceiling" and ceiling_end is None:
                ceiling_end = int(step[2]) + grace_rounds
            continue
        names = step[1]
        if names and any(name not in free for name in names):
            if in_grace:
                grace_used += 1
            else:
                budget_used += 1
        iteration += 1
    return TurnCounters(iteration, budget_used, in_grace, grace_used, ceiling_end)


class TurnRun:
    """One unit turn's record and ending, whatever runs it (step 3 DR1): the hooks, the context,
    the budget (:class:`Budget`), the texts queued and handed back, every end and failure recorded
    and routed (§9.3.8). :class:`_Loop` runs a turn on our own model calls (``run_loop``);
    ``harness.driven.DrivenTurn`` runs one on another agent runtime's events. A subclass supplies
    :meth:`_run`; :meth:`_decided` is told when the turn's end is decided (a failure, a spent
    budget) before anything is recorded."""

    def __init__(self, *, messages, tools, host, action, turn_id, cap, absolute_cap,
                 grace_rounds, hooks, session, notices, held) -> None:
        self.tools = tools
        self.host = host
        self.action = action
        self.hooks: list[Hook] = hooks
        self.notices = notices
        snapshot = tools.snapshot()
        self.ctx = LoopContext(action=action, turn_id=turn_id, messages=messages,
                               session=session, host=host, tools=snapshot, _held=held)
        # Fixed for the turn, like the declared set: whether there is a terminal tool to reach.
        self.terminal: frozenset[str] = snapshot.terminal_names()
        self.finish = ", ".join(sorted(self.terminal))
        self.budget = Budget.of(cap, absolute_cap, grace_rounds, terminal=bool(self.terminal))
        self.figures: list = []
        self.documents: list = []
        self._seen_docs: set[str] = set()
        #: The failure this loop decided and raises after recording it: it passes the fault routing
        #: untouched, and a later fault (a ledger refusing a record) joins it, never replaces it.
        self._recorded: BaseException | None = None
        #: Whether an end of this loop has run (``_end``), and the texts it handed back.
        self._ended = False
        self._end_requeued = 0
        #: Whether the unfiled end was already put to the ledger (recorded at most once).
        self._unfiled_tried = False

    # -- small helpers --

    def _decided(self, reason: str) -> None:
        """The turn's end is decided (``exhausted``, ``failed``): told before anything is recorded.
        A no-op for the loop, which issues no call while it records; a driven turn closes its
        tool boundary here, so no call runs while the end is recorded."""
        return None

    async def _record(self, kind: str, level: int, summary: str, data: Mapping[str, Any]) -> None:
        await self.host.record(kind, level=level, summary=summary, data=data)

    async def _drain(self, *, boundary: bool) -> None:
        for hook in self.hooks:
            for item in await hook.inject(self.ctx, boundary=boundary):
                item.source = hook
                self.ctx._queue.append(item)

    def _delivered(self, shown: Sequence[Injection]) -> Exception | None:
        """Tell each hook which of its texts were shown, each in its own try; the first exception
        is returned for the caller to raise after all of them ran."""
        first = None
        for hook in self.hooks:
            mine = [item for item in shown if item.source is hook]
            if not mine:
                continue
            try:
                hook.delivered(self.ctx, mine)
            except Exception as exc:  # noqa: BLE001 — raised after every hook ran
                first = first or exc
        return first

    def _requeue(self) -> tuple[int, Exception | None]:
        """Hand every queued item never shown back to its source; the queue empties. Each hook's
        ``requeue`` runs in its own try, so one failing hands nobody else's texts to the void;
        returns the count put back and the first exception."""
        pending, self.ctx._queue[:] = list(self.ctx._queue), []
        count, first = 0, None
        for hook in self.hooks:
            mine = [item for item in pending if item.source is hook]
            if not mine:
                continue
            try:
                count += hook.requeue(self.ctx, mine)
            except Exception as exc:  # noqa: BLE001 — raised after every hook ran (`_end`)
                first = first or exc
        return count, first

    async def _end(self, kind: str, error: BaseException | None = None, *,
                   requeue: bool = True) -> tuple[int, dict[str, Any]]:
        """Hand unshown texts back and run every hook's ``on_end``, each hook in its own try (the
        parent's notice runs last). The first exception is raised after all of them: a
        ``ModelCallFailed`` or ``ReactBudgetExhausted`` as itself (as a tool's passes), any other as
        an :class:`_EndFault` carrying what the end did (never a second end)."""
        self._ended = True
        requeued, first = self._requeue() if requeue else (0, None)
        self._end_requeued += requeued
        extra: dict[str, Any] = {}
        end = LoopEnd(kind, error)  # type: ignore[arg-type]
        for hook in self.hooks:
            try:
                added = await hook.on_end(self.ctx, end)
            except Exception as exc:  # noqa: BLE001 — raised after every hook ran
                first = first or exc
                continue
            if added:
                extra.update(added)
        if isinstance(first, (ModelCallFailed, ReactBudgetExhausted)):
            raise first
        if first is not None:
            raise _EndFault(first, requeued=requeued, extra=extra) from first
        return requeued, extra

    async def _end_quiet(self, kind: str, error: BaseException | None = None, *,
                         requeue: bool = True) -> tuple[int, dict[str, Any]]:
        """:meth:`_end` on a path already ending in a failure: a fault while ending joins that
        failure's record (``end_error``) instead of replacing it. A ``ModelCallFailed`` or
        ``ReactBudgetExhausted`` raised while ending escapes as itself."""
        try:
            return await self._end(kind, error, requeue=requeue)
        except _EndFault as fault:
            return fault.requeued, {**fault.extra, "end_error": safe_repr(fault.cause),
                                    "end_error_type": type(fault.cause).__name__}

    async def _ledger(self, failure: BaseException, kind: str, level: int, summary: str,
                      data: Mapping[str, Any]) -> None:
        """Record one line of a failure's end; a ledger that refuses it is noted on the failure."""
        try:
            await self._record(kind, level, summary, data)
        except Exception as exc:  # noqa: BLE001 — the failure is raised whatever the ledger does
            _note_ledger_error(failure, exc)

    async def _unfiled_once(self, failure: BaseException, requeued: int,
                            extra: Mapping[str, Any]) -> None:
        """On a failure path: the unfiled end of a loop with terminal tools, put to the ledger at
        most once and in its own try (a refusal is noted on ``failure``)."""
        if not self.terminal or self._unfiled_tried:
            return
        try:
            await self._unfiled(requeued, extra)
        except Exception as exc:  # noqa: BLE001 — the failure is raised whatever the ledger does
            _note_ledger_error(failure, exc)

    async def _fault(self, cause: BaseException, *, tool: str = "", call_id: str = "",
                     after: _EndFault | None = None) -> None:
        """End the turn as the unit's :class:`HarnessFault` (§9.3.8): unshown texts handed back,
        every hook's ``on_end`` (the parent told), ``harness_fault`` and ``no_report`` recorded,
        each in its own try, then raised from ``cause``.

        After an end already ran: when ending itself raised (``after``, from a ``filed``,
        ``unfiled`` or ``done`` end), the ``failed`` end still runs, so the parent is told, but
        hands nothing back twice; when a record after a completed end failed, nothing ends again.
        A turn whose terminal call was accepted before the fault says so
        (``accepted_then_faulted``): its report goes with the failed turn."""
        self._decided("failed")
        fault = HarnessFault(agent=self.host.agent, action=self.action, cause=cause, tool=tool)
        self._recorded = fault
        if not self._ended:
            requeued, extra = await self._end_quiet("failed", fault)
        elif after is not None:
            _, extra = await self._end_quiet("failed", fault, requeue=False)
            requeued, extra = after.requeued, {**after.extra, **extra}
        else:
            requeued, extra = self._end_requeued, {}
        ctx = self.ctx
        accepted = ctx.terminal_call is not None
        await self._ledger(
            fault, HARNESS_FAULT_EVENT, 1,
            f"{self.host.agent}'s turn ended on a fault in the runtime's own code "
            f"({type(cause).__name__}, {'running ' + tool if tool else 'in the loop'}), "
            + ("its accepted report discarded with the turn" if accepted else "nothing filed"),
            {"error": safe_repr(cause), "error_type": type(cause).__name__, "tool": tool,
             "tool_call_id": call_id, "iteration": ctx.iteration,
             "budget_used": ctx.budget_used, "filed": False, "accepted_then_faulted": accepted,
             "requeued_texts": requeued, **extra},
        )
        await self._unfiled_once(fault, requeued, extra)
        raise fault from cause

    async def _passed(self, failure: BaseException) -> None:
        """Another loop's recorded failure passes through this one as itself (a nested
        ``ModelCallFailed`` or ``ReactBudgetExhausted``): this turn's end is still run and its
        unfiled end recorded; a ledger refusing that record is noted on the failure, which is
        raised whatever happens here."""
        self._decided("failed")
        self._recorded = failure
        requeued, extra = await self._end_quiet("failed", failure, requeue=not self._ended)
        await self._unfiled_once(failure, requeued, extra)

    async def _model_call_failed(self, exc: Exception, provider: str) -> None:
        """Contained failure (§9.3.8; D1, A4): the model call raised, so THIS unit's turn ends,
        recorded, with nothing filed on its behalf; queued texts never shown go back to their
        source. Raises :class:`ModelCallFailed` from ``exc``."""
        self._decided("failed")
        ctx = self.ctx
        failure = ModelCallFailed(agent=self.host.agent, action=self.action, cause=exc,
                                  provider=provider)
        self._recorded = failure
        requeued, extra = await self._end_quiet("failed", failure)
        await self._ledger(
            failure, MODEL_CALL_FAILED_EVENT, 1,
            f"{self.host.agent}'s turn ended on a failed model call "
            f"({type(exc).__name__}), nothing filed",
            {"error": safe_repr(exc), "error_type": type(exc).__name__,
             "status_code": provider_status(exc), "iteration": ctx.iteration,
             "budget_used": ctx.budget_used, "filed": False,
             "requeued_texts": requeued, **extra},
        )
        await self._unfiled_once(failure, requeued, extra)
        raise failure from exc

    async def _unfiled(self, requeued: int, extra: Mapping[str, Any]) -> None:
        """Record that a loop with terminal tools ended without an accepted terminal call (§2b)."""
        self._unfiled_tried = True
        ctx = self.ctx
        await self._record(
            NO_REPORT_EVENT, 3,
            f"{self.host.label} ended its {self.action} loop without an accepted {self.finish} "
            "call; recorded as failed",
            {"iterations": len(ctx.messages), "iteration": ctx.iteration,
             "budget_used": ctx.budget_used, "requeued_texts": requeued, **extra},
        )

    async def _exhausted(self, summary: str, data: Mapping[str, Any], message: str) -> None:
        self._decided("exhausted")
        failure = self._recorded = ReactBudgetExhausted(message)
        _, extra = await self._end_quiet("exhausted", requeue=False)
        await self._ledger(failure, GRACE_EXHAUSTED_EVENT, 1, summary, {**data, **extra})
        await self._unfiled_once(failure, 0, extra)
        raise failure

    async def _caps(self) -> bool:
        """The caps at the top of an iteration (§2b, ruling D4): the absolute ceiling, then the
        budget, each opening its grace window (recorded, the notice queued) for a turn with a
        terminal tool, whose end raises :class:`ReactBudgetExhausted`. Returns ``True`` when a turn
        with no terminal tool reached a cap: a legitimate end."""
        ctx, budget = self.ctx, self.budget
        label, action = self.host.label, self.action
        # The absolute ceiling is a cap like the budget (ruling D4, 2026-10-18): a loop that must
        # file gets the same grace window there, counted in model turns, and then fails loudly.
        if ctx.iteration >= budget.ceiling:
            if not self.terminal:
                return True  # no terminal tool to reach: the ceiling is a legitimate end
            if budget.ceiling_grace_end is None:
                budget.ceiling_grace_end = ctx.iteration + budget.grace_total
                # Inside the budget's window already: it was told, and the countdown on each
                # result now counts down whichever window closes first.
                announce = not ctx.in_grace
                ctx.in_grace = True
                await self._record(
                    "grace_opened", 3,
                    f"{label} reached its absolute ceiling; {budget.grace_total} grace "
                    "round(s) to file",
                    {"cap": budget.budget_cap, "absolute_cap": budget.ceiling,
                     "grace": budget.grace_total, "iteration": ctx.iteration, "at": "ceiling"},
                )
                if announce:
                    ctx.queue("grace", self.notices.grace_opened.format(
                        grace=budget.grace_total, finish=self.finish))
            if ctx.iteration >= budget.ceiling_grace_end:
                await self._exhausted(
                    f"{label} did not file within its grace window — fatal",
                    {"cap": budget.budget_cap, "absolute_cap": budget.ceiling,
                     "grace": budget.grace_total, "iteration": ctx.iteration, "at": "ceiling"},
                    f"{label}.{action}: reached its absolute ceiling ({budget.ceiling} model "
                    f"turns) and used all {budget.grace_total} grace rounds without filing a "
                    "terminal form. Exhausting a cap is not an exit (CLAUDE.md §2b); nothing "
                    "is composed on a role's behalf.",
                )
        if ctx.budget_used >= budget.budget_cap and not ctx.in_grace:
            if not self.terminal:
                return True  # no terminal tool to reach: the budget is a legitimate end
            if budget.grace_total <= 0:
                # Grace configured to 0 on a loop that must file: the cap is still not an exit.
                await self._exhausted(
                    f"{label} spent its budget with no grace window — fatal",
                    {"cap": budget.budget_cap, "grace": 0, "iteration": ctx.iteration,
                     "at": "budget"},
                    f"{label}.{action}: used its full budget ({budget.budget_cap}) without "
                    "filing a terminal form, and no grace rounds are configured. Exhausting "
                    "a cap is not an exit (CLAUDE.md §2b); nothing is composed on a role's "
                    "behalf.",
                )
            ctx.in_grace = True
            await self._record(
                "grace_opened", 3,
                f"{label} ran out of budget; {budget.grace_total} grace round(s) to file",
                {"cap": budget.budget_cap, "grace": budget.grace_total,
                 "iteration": ctx.iteration},
            )
            ctx.queue("grace", self.notices.grace_opened.format(
                grace=budget.grace_total, finish=self.finish))
        if ctx.in_grace and budget.grace_used >= budget.grace_total:
            await self._exhausted(
                f"{label} did not file within its grace window — fatal",
                {"cap": budget.budget_cap, "grace": budget.grace_total,
                 "iteration": ctx.iteration},
                f"{label}.{action}: used its full budget ({budget.budget_cap}) and all "
                f"{budget.grace_total} grace rounds without filing a terminal form. Exhausting "
                "a cap is not an exit (CLAUDE.md §2b); nothing is composed on a role's behalf.",
            )
        return False

    def _grace_suffix(self) -> str:
        """The countdown each tool result carries inside a grace window (a user turn after results
        is the position a provider forbids after an unresolved server tool), else ``""``."""
        if not self.ctx.in_grace:
            return ""
        return self.notices.grace_remaining.format(
            remaining=self.budget.remaining(self.ctx), finish=self.finish)

    async def _filed(self) -> None:
        """The accepted terminal call (``ctx.terminal_call``) ends the turn: every hook's end,
        then the ``filed`` record."""
        ctx = self.ctx
        requeued, extra = await self._end("filed")
        await self._record(
            "filed", 3,
            f"{self.host.label} filed {ctx.terminal_call[0]} — {self.action} loop complete",
            {"form": ctx.terminal_call[0], "iteration": ctx.iteration,
             "budget_used": ctx.budget_used, "requeued_texts": requeued, **extra},
        )

    async def _finish(self) -> LoopResult:
        """The turn's result; a turn that stopped with nothing accepted ends ``unfiled`` (with
        terminal tools: recorded, §2b) or ``done``."""
        ctx = self.ctx
        if ctx.terminal_call is None:
            requeued, extra = await self._end("unfiled" if self.terminal else "done")
            if self.terminal:
                await self._unfiled(requeued, extra)
        return LoopResult(ctx.messages, self.figures, self.documents, ctx.terminal_call)

    # -- the turn --

    async def run(self) -> LoopResult:
        """The turn, with every exception routed (§9.3.8): this loop's own recorded failure passes,
        and any exception after it was decided is noted on it and never replaces it; a cancel or
        other ``BaseException`` passes untouched; another loop's ``ModelCallFailed`` or
        ``ReactBudgetExhausted`` passes as itself after this turn's end is run; any other
        exception — a tool's, a hook's, the host's, the loop's own — becomes this unit's
        :class:`HarnessFault`."""
        try:
            return await self._run()
        except Exception as exc:
            recorded = self._recorded
            if exc is recorded:
                raise
            if recorded is not None:
                # The decided failure stands: the late exception is its note and its context, and
                # it is raised from its own cause when nothing set one yet.
                _note_ledger_error(recorded, exc)
                own = getattr(recorded, "cause", None)
                if recorded.__cause__ is None and own is not None:
                    raise recorded from own
                raise recorded
            if isinstance(exc, (ModelCallFailed, ReactBudgetExhausted)):
                await self._passed(exc)
                raise
            if isinstance(exc, _ToolRaised):
                await self._fault(exc.cause, tool=exc.run.call.name, call_id=exc.run.call.id)
            if isinstance(exc, _EndFault):
                await self._fault(exc.cause, after=exc)
            await self._fault(exc)
            raise  # unreachable: `_fault` raises

    async def _run(self) -> LoopResult:
        raise NotImplementedError


class _Loop(TurnRun):
    """A turn on our own model calls: one model call per iteration, its calls dispatched through
    the iteration's tool snapshot and the hooks' wrap chain."""

    def __init__(self, *, model, messages, tools, host, action, turn_id, cap, absolute_cap,
                 grace_rounds, hooks, session, notices, held, call_options, gate=None) -> None:
        super().__init__(messages=messages, tools=tools, host=host, action=action,
                         turn_id=turn_id, cap=cap, absolute_cap=absolute_cap,
                         grace_rounds=grace_rounds, hooks=hooks, session=session,
                         notices=notices, held=held)
        self.model = model
        self.call_options = call_options
        self.gate = gate

    async def _run(self) -> LoopResult:
        ctx = self.ctx
        silent_turns = 0
        label, action = self.host.label, self.action
        while True:
            if self.gate is not None:  # before the caps and the hooks: a compaction fork is a request too
                await self.gate.hold()
            if await self._caps():
                break
            for hook in self.hooks:
                await hook.before_turn(ctx)
            await self._drain(boundary=True)
            # ONE place where queued texts enter the conversation, and only at a legal boundary:
            # after a turn that left a provider-executed tool call unresolved, the next message
            # "must contain nothing except the `tool_result` blocks" (Anthropic), so everything
            # queued is HELD for one iteration (the 400 that killed run 8c75990e at $42.11).
            if ctx._queue and not ctx.held():
                # One at a time: a text is shown once its ledger line is written (the history the
                # next turn is rebuilt from), and only then leaves the queue. A record that fails
                # leaves it and every later text queued, handed back when the turn ends. A cancel
                # here (a stop) ends the turn before any end runs, so the texts still queued are
                # dropped with it, as every queued text is at a teardown.
                shown: list[Injection] = []
                try:
                    while ctx._queue:
                        item = ctx._queue[0]
                        await self._record(
                            item.kind, 3, item.summary or f"{label} was told: {item.text[:60]}",
                            {"message": item.text, **_user_part(self.host, item)},
                        )
                        ctx._queue.pop(0)
                        ctx.messages.append(ModelMessage(role="user", content=item.text,
                                                         figures=list(item.figures)))
                        shown.append(item)
                except BaseException as exc:
                    error = self._delivered(shown)
                    if error is not None:  # the record's own exception stays the one raised
                        exc.add_note(f"a hook's delivered then raised: {safe_repr(error)}")
                    raise
                error = self._delivered(shown)
                if error is not None:
                    raise error
            elif ctx._queue:
                await self._record(
                    "injection_held", 4,
                    f"{label} held {len(ctx._queue)} injected turn(s) — the previous turn has an "
                    "unresolved server-tool call",
                    {"held": len(ctx._queue), "kinds": sorted({i.kind for i in ctx._queue})},
                )
            # One snapshot per model call: what the model is offered is what serves its calls.
            # Taken outside the containment below: a fault in our own schema code is no model call.
            snapshot = ctx.tools = self.tools.snapshot()
            definitions = snapshot.definitions()
            options = dict(self.call_options()) if self.call_options is not None else {}
            if self.gate is not None:  # nothing awaited between the gate and the request
                await self.gate.hold()
            try:
                response = await self.model.call(
                    ctx.messages, tools=definitions, tool_choice="auto", images=(), documents=(),
                    cache_prefix=True, **options,
                )
            except Exception as exc:
                # Contained failure (§9.3.8; D1, A4): any exception the model call raises ends
                # THIS unit's turn, recorded, with nothing filed on its behalf. A cancel is a
                # `BaseException` and passes. Queued texts never shown go back to their source.
                await self._model_call_failed(
                    exc, getattr(getattr(self.model, "config", None), "provider", "") or "")
            for hook in self.hooks:
                await hook.after_model(ctx, response)
            if not response.tool_calls:
                # A turn with no tool calls is never read as "the model is done" by itself (F5b):
                # its stop class decides what is said next; only a terminal call ends a loop that
                # has one, unless no hook blocks the end and the harness has nothing to say.
                nudge = continuation_for(response, self.terminal)
                blocked = False
                for hook in self.hooks:
                    block = await hook.on_stop(ctx, response)
                    if block is not None:
                        blocked = True
                        nudge = nudge if nudge is not None else block
                        break
                await self._record(
                    SILENT_TURN_EVENT, 4,
                    f"{label} returned no tool calls (stop={response.stop}); "
                    + ("continuing" if nudge else "ending the loop"),
                    {"stop": response.stop, "output_tokens": response.usage.output_tokens,
                     "content_chars": len(response.content or ""), "iteration": ctx.iteration,
                     "continued": bool(nudge)},
                )
                # A blocked end is bounded by the absolute ceiling, never by the silent-turn cap.
                ends_loop = nudge is None or (silent_turns >= SILENT_TURN_CAP and not blocked)
                await self.host.model_turn(response, ctx.iteration, in_history=not ends_loop,
                                           definitions=definitions)
                if ends_loop:
                    break
                silent_turns += 1
                # The whole turn is replayed, then the nudge as its own NEW user message.
                ctx.messages.append(response)
                if response.has_unresolved_server_tool:
                    # `paused` mid-server-tool: the documented continuation is the turn sent back
                    # as-is; a user message after it would strand the call. Say nothing.
                    await self._record(
                        "paused_resend", 4,
                        f"{label} paused mid-server-tool; re-sending the turn as-is with no "
                        "continuation message",
                        {"stop": response.stop, "iteration": ctx.iteration},
                    )
                    ctx.iteration += 1
                    continue
                # A silent turn IS a model call, so it advances the ceiling: with a blocked end
                # the ceiling is the only bound left.
                ctx.iteration += 1
                ctx.messages.append(ModelMessage(role="user", content=nudge))
                await self._record(
                    "nudge", 4, f"{label} was told to continue: {nudge[:60]}",
                    {"message": nudge, **self.host.part("user")},
                )
                continue
            silent_turns = 0
            # The turn we replay IS the turn we received (`ModelResponse` is the neutral turn).
            ctx.messages.append(response)
            await self.host.model_turn(response, ctx.iteration, in_history=True,
                                       definitions=definitions)
            parts = await self._dispatch(response, snapshot)
            grace_suffix = self._grace_suffix()
            if ctx.in_grace:
                # The countdown rides the tool results, for whichever window closes first.
                parts = [part.model_copy(update={"content": part.content + grace_suffix})
                         for part in parts]
            ctx.messages.append(ToolResultMessage(results=parts))
            # An iteration consumes budget unless EVERY tool it called is free.
            free = snapshot.free_names()
            consumed = any(call.name not in free for call in response.tool_calls)
            self.budget.spend(ctx, consumed)
            ctx.iteration += 1
            await self._record(
                "tools", 7,
                f"{label} ran {len(parts)} tool(s) (iteration {ctx.iteration})",
                {"iteration": ctx.iteration, "cap": self.budget.cap, "budget_used": ctx.budget_used,
                 "budget_free": not consumed,
                 "calls": [{"name": p.name, "is_error": p.is_error, "chars": len(p.content)}
                           for p in parts],
                 **self.host.part("results_end", suffix=grace_suffix)},
            )
            # Acted on after the whole batch is appended and accounted for, so every `tool_use`
            # keeps its `tool_result`.
            if ctx.terminal_call is not None:
                await self._filed()
                break
        return await self._finish()

    # -- one batch --

    def _chain(self) -> Proceed:
        proceed: Proceed = _execute
        for hook in reversed(self.hooks):
            proceed = self._layer(hook, proceed)
        return proceed

    def _layer(self, hook: Hook, inner: Proceed) -> Proceed:
        async def layer(run: ToolRun) -> ToolOutcome:
            return await hook.wrap_tool(self.ctx, run, inner)
        return layer

    async def _guarded(self, chain: Proceed, run: ToolRun) -> ToolOutcome:
        try:
            return await chain(run)
        except (ModelCallFailed, ReactBudgetExhausted):
            # Another unit's model failure inside a tool (the co-lead's, inside the lead's review)
            # or a budget passes as itself: account-wide detection reads its type. Any other
            # exception — a nested unit's HarnessFault included — becomes THIS unit's
            # HarnessFault, the cause chain kept (`run`).
            raise
        except asyncio.CancelledError as exc:
            # A cancel of this task passes; a CancelledError the tool raised while nobody cancels
            # this task (a cancelled future it awaited) is the tool's fault (ruling 2026-11-19).
            if _cancelled():
                raise
            raise _ToolRaised(run, exc) from exc
        except Exception as exc:
            raise _ToolRaised(run, exc) from exc

    async def _dispatch(self, response: ModelResponse, snapshot: ToolSet) -> list[ToolResultPart]:
        ctx, label = self.ctx, self.host.label
        chain = self._chain()
        runs = [ToolRun(call=call, tool=snapshot.get(call.name), arguments=dict(call.arguments))
                for call in response.tool_calls]
        parts: list[ToolResultPart] = []
        for group in _groups(runs):
            for run in group:
                # Written BEFORE the call runs, so a call that hangs still leaves a record of
                # exactly what was issued; its output is the paired `tool_result` line.
                await self._record(
                    TOOL_CALL_EVENT, 7, f"{label} calling {run.call.name}",
                    {"iteration": ctx.iteration + 1, "tool": run.call.name,
                     "tool_call_id": run.call.id,
                     "args": json.dumps(dict(run.call.arguments), default=str, sort_keys=True)},
                )
            if len(group) == 1:
                outcomes = [await self._guarded(chain, group[0])]
            else:
                gathered = await asyncio.gather(
                    *(self._guarded(chain, run) for run in group), return_exceptions=True)
                failed = [item for item in gathered if isinstance(item, BaseException)]
                if failed:  # the gravest, then the first in call order
                    raise min(failed, key=_severity)
                outcomes = list(gathered)
            for run, outcome in zip(group, outcomes):
                parts.append(await self._settle(run, outcome, parts))
        return parts

    async def _settle(self, run: ToolRun, outcome: ToolOutcome,
                      earlier: list[ToolResultPart]) -> ToolResultPart:
        """One call's result into the batch: its part, its ledger line, the terminal check, and
        the texts that arrived while it ran."""
        ctx, call = self.ctx, run.call
        # A document nests in the result that opened it (R2), unless the conversation already
        # carries it (a segment boundary drops the earlier ones, so a reopened paper comes back).
        carried = {
            d.sha256 for m in ctx.messages if isinstance(m, ToolResultMessage)
            for p in m.results for d in p.documents
        } | {d.sha256 for p in earlier for d in p.documents}
        nested = [d for d in outcome.documents if d.sha256 not in carried]
        part = ToolResultPart(
            tool_call_id=call.id, name=call.name, content=outcome.text,
            is_error=outcome.is_error, receipt=run.receipt,
            # Figures ride the turn, so the adapter renders them inline in history.
            figures=outcome.figures, documents=nested,
        )
        self.figures.extend(outcome.figures)
        for doc in outcome.documents:
            if doc.sha256 not in self._seen_docs:
                self._seen_docs.add(doc.sha256)
                self.documents.append(doc)
        await self._record(
            "tool_result", 7,
            f"{self.host.label} tool {call.name} {'failed' if outcome.is_error else 'returned'}",
            {"iteration": ctx.iteration + 1, "tool": call.name, "tool_call_id": call.id,
             "is_error": outcome.is_error, "chars": len(outcome.text),
             "figure_count": len(outcome.figures), "text": outcome.text, **run.ledger,
             **self.host.part("tool_result", figures=outcome.figures, documents=nested,
                              **run.history)},
        )
        # A terminal form, accepted by its tool, is this loop's answer; acted on after the batch.
        if run.tool is not None and run.tool.terminal and not outcome.is_error:
            ctx.terminal_call = (call.name, dict(call.arguments))
        await self._drain(boundary=False)
        return part

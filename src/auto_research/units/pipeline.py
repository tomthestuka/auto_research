"""Kind B, the coding pipeline a unit is granted (Phase 3 step 6, row K4; CLAUDE.md §9.7 "Kind B").

A unit whose definition names ``grant.author_tools: [<toolkit>]`` holds one :class:`Pipeline`, built by
``units.wiring.wire_unit`` (and, for a unit built outside the run's wiring, at first use). It owns
what the lead's cycle and its chain driver held until row K4, for any holder:

- **the chain** (:class:`Chain`, one per turn of the holder): the turn's briefs (a tool brief
  ``spec<n>`` per link ``author_chain`` filed, beside the turn's other briefs: the holder's report
  workspace shares the chain's dict), the links still to open, and the **groups** open on it;
- **groups**: each open link is a kind B group (:class:`Group`), an instance of the run named
  ``<holder>/<call>`` (the call that opened it; ``.<k>`` for the k-th group one call opens) with its
  own coding session, channel address (its name; ``coder`` while it is the only one open) and link
  record; the chain opens every link whose dependencies have closed at once, one group each (row K5),
  so independent links run in parallel and land one at a time through the merge queue;
- **the toolkit's queue** (:class:`ToolkitQueue`, row K5): one credit pool per toolkit per run,
  shared by every holder on it (``units.run.Run.queue``); a link opening spends one credit;
- **the tool set** (:meth:`Pipeline.extra_tools`): ``author_chain``, ``submit_for_review``,
  ``respond_to_review`` and ``wait_for_reply`` on the coder, added to whatever source the unit's turn
  builds; the commit receipt minted by ``guard.receipts.guard_commit`` under the unit's store;
- **the** ``coder`` **address** (:meth:`Pipeline.coder_link`, the channel's ``CoderLink``);
- **the exit rule** (:meth:`Pipeline.exit_problems`): ``turn_end`` is refused while any group is
  open, whatever the holder's report class (``Unit.validate``).

Every session lifecycle and every git operation stays in code (§9.9): the model asks for the next
link, it never builds one. Nothing here imports the graph (the unit is usable under
any orchestrator, pinned by ``tests/test_unit.py``).
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from auto_research.agents.react import (
    AUTHOR_CHAIN_TOOL,
    RESPOND_TO_REVIEW_TOOL,
    SUBMIT_TOOL,
    WAIT_FOR_REPLY_TOOL,
    BriefReport,
    ToolOutcome,
    author_chain_tool_def,
    dependency_states,
    execute_author_chain,
    execute_respond_to_review,
    execute_submit,
    execute_wait_coder,
    mint_brief,
    respond_to_review_tool_def,
    submit_tool_def,
    wait_for_reply_tool_def,
)
from auto_research.agents.react import _close_unstarted, _coder_clock, _fmt_s, _read_coder_news, _wait_timeout
from auto_research.guard.receipts import guard_commit
from auto_research.models import ModelMessage, ToolResultMessage
from auto_research.schemas import AuthoringDecision, MergeFlowResult

#: The tools a holder's turn declares while its pipeline is enabled, in declaration order.
PIPELINE_TOOLS: tuple[str, ...] = (WAIT_FOR_REPLY_TOOL, SUBMIT_TOOL, RESPOND_TO_REVIEW_TOOL, AUTHOR_CHAIN_TOOL)

#: The calls that drive the chain: each may open or close a link.
CHAIN_DRIVING_TOOLS = frozenset({AUTHOR_CHAIN_TOOL, SUBMIT_TOOL, RESPOND_TO_REVIEW_TOOL})

#: The exit rule's text (refused at ``turn_end`` while any group of the holder is open).
OPEN_GROUP = (
    "A coding session is still open. If the coder is still working, call wait_for_reply (a "
    "blocking wait that returns when the coder stops); then finish the session with "
    "submit_for_review, or let its budget run out, before ending your turn."
)

#: The ledger lines of a toolkit's credit pool (row K5): a link opened (one credit spent), and a
#: credit given back (a link whose coding program failed to start). Each names its toolkit.
LINK_OPEN = "pipeline.link.open"
LINK_REFUND = "pipeline.link.refund"

#: The ledger line of a chain that closed having landed at least one tool (row K7; ruling 5,
#: 2026-11-28): ``{toolkit, holder, chain, succeeded, text}``. Every other unit that sees the toolkit
#: reads ``text`` at its next fresh turn (``units.unit.Unit.landing_notices``); a text, minting nothing.
CHAIN_NOTICE = "pipeline.chain.notice"

#: The ledger line of a holder's pipeline its parent stopped (row S4): ``{holder, by, groups, unopened,
#: committed}``: the groups closed (each with its ``analyst.tool.authored`` and ``unit.end``), the briefs
#: filed and never opened, the commits a cut landing had put on the branch.
CHAIN_STOPPED = "pipeline.chain.stopped"


def chain_notice_text(holder: str, chain: Sequence[str], succeeded: Sequence[str]) -> str:
    """The ruled notice (user ruling 5, 2026-11-28), word for word: ``<seat_id>`` the holder's instance,
    ``<chain>`` the chain's tool names in filing order, ``<succeeded_chain>`` those that landed."""
    return (f"{holder} has proposed addition of the toolkit: {', '.join(chain)}, of which "
            f"{', '.join(succeeded)} were added and available now.")

#: The reason a link's coding program failed to start (an infrastructure fault): it spends no credit
#: (ruling 2026-11-28, as a conflict round spends none).
START_FAILED = "start_failed"

#: The argument naming which open coding session a drive tool acts on (row K5).
CODER_ARG = "coder"

#: The ledger lines of a coding link the run stopped in (row K8): the session's counters after each
#: submit and rebuttal (a resume reads the submissions spent from here, never from the link folder),
#: and what a resume did with the link (``outcome``: ``adopted``, ``landed``, ``reopened``,
#: ``failed``).
COUNTS_EVENT = "pipeline.link.counts"
REOPEN_EVENT = "pipeline.link.reopen"
#: Written before each ``author_chain`` call runs (review K8-5): the call and the number its first
#: brief would take (``spec<first>``), so a resume files the briefs again under the ids they were filed at.
FILING_EVENT = "pipeline.chain.filing"
#: The session counters a reopened link carries over.
COUNTERS = ("submits_used", "debates_used")

#: How a drive tool's call the run stopped in is answered when its holder had coding links open.
INTERRUPTED_DRIVE = ("{tool} was interrupted when the run stopped at {time}. The coding links open then "
                     "are restored at the restart, and a notice follows with each one's state.")


def _run_ending(run_control: Any) -> bool:
    """Whether a human stop or a channel failure is ending the run (D8: leave its cleanup to it)."""
    return run_control is not None and (
        bool(getattr(run_control, "stop_requested", False))
        or getattr(run_control, "fatal", None) is not None
    )


def pipeline_target(unit: Any) -> Any:
    """The toolkit ``unit``'s coding pipeline authors into (kind B's target): its definition's grant,
    ``grant.author_tools: [<toolkit>]``, as a ``ToolkitContract``; None when it holds none (row K1: the
    target travels with the session, never through a process-wide binding)."""
    from auto_research.toolkit_contract import toolkit_named

    name = getattr(getattr(unit, "definition", None), "author_toolkit", None)
    return toolkit_named(name) if name else None


# ── the toolkit's queue: one credit pool per toolkit per run (row K5) ────────────────────────


@dataclass(eq=False)
class ToolkitQueue:
    """One toolkit's queue for the run (row K5; CLAUDE.md §9.7 Kind B), kept by ``units.run.Run.queue``
    and shared by every holder whose grant targets the toolkit: ``cap`` author credits
    (``tool_author_cap``, per toolkit per run, never refilled), ``spent`` of them, the coding sessions
    open on it (by group instance) and its landing lock (:attr:`lock_path`, ``sandbox.merge_queue``'s
    flock, shared by every run on the data dir).

    A credit is spent when a link opens (the holder's ``pipeline.link.open`` line, naming the
    toolkit); a link whose coding program failed to start gives it back (``pipeline.link.refund``);
    a landing conflict and a crash reopen spend none. :meth:`replay` rebuilds ``spent`` from the run's
    ledger, so a resumed run re-spends nothing."""

    toolkit: str
    cap: int
    spent: int = 0
    #: The coding sessions open on the toolkit, by group instance.
    sessions: dict[str, Any] = field(default_factory=dict)
    #: The links whose coding program did not start, by coder member (its model): a second one for
    #: a member is a run incident (ruling C3, follow-ups review), counted from the refund lines.
    start_failures: dict[str, int] = field(default_factory=dict)

    def left(self) -> int:
        """The credits left for the run."""
        return max(0, self.cap - self.spent)

    def take(self) -> bool:
        """Spend one credit if one is left (synchronous, so two holders' tasks never both take the
        last one); returns whether it was spent."""
        if self.left() <= 0:
            return False
        self.spent += 1
        return True

    def refund(self) -> None:
        """Give back one credit spent on a link that never ran its coding program."""
        self.spent = max(0, self.spent - 1)

    def note_start_failure(self, member: str) -> int:
        """Count one link of ``member`` whose coding program did not start; the count so far."""
        self.start_failures[member] = self.start_failures.get(member, 0) + 1
        return self.start_failures[member]

    @property
    def lock_path(self) -> Any:
        """The toolkit's landing lock file (``sandbox.merge_queue.lock_path``)."""
        from auto_research.sandbox.merge_queue import lock_path

        return lock_path(self.toolkit)

    def replay(self, rows: Any) -> None:
        """``spent`` as the run's ledger rows hold it: every link opened on this toolkit, less every
        credit given back."""
        spent, failures = 0, {}
        for row in rows:
            data = row.get("data") or {}
            if not isinstance(data, Mapping) or data.get("toolkit") != self.toolkit:
                continue
            if row.get("event") == LINK_OPEN:
                spent += 1
            elif row.get("event") == LINK_REFUND:
                spent -= 1
                if data.get("reason") == START_FAILED and data.get("member"):
                    failures[data["member"]] = failures.get(data["member"], 0) + 1
        self.spent = max(0, spent)
        self.start_failures = failures


def default_queue(toolkit: str) -> ToolkitQueue:
    """The queue of a holder built outside a run's wiring (no ``units.run.Run``): its own pool of the
    configured ``tool_author_cap``."""
    from auto_research.env import _orch_config
    from auto_research.units.run import DEFAULT_AUTHOR_CAP

    return ToolkitQueue(toolkit=toolkit, cap=int(_orch_config().get("tool_author_cap", DEFAULT_AUTHOR_CAP)))


# ── the chain's records, read back from the ledger (step 5 R2d) ─────────────────────────────


def recorded_chain(rows: Sequence[Mapping[str, Any]], actor: str,
                   turn: str) -> tuple[int, list[MergeFlowResult], str | None]:
    """What the holder's turn ``turn`` did with its coding chain, from the run's ledger rows between
    its ``unit.turn.start`` and its ``unit.turn.end`` (or the ledger's end): how many links it
    opened (each spent one author credit; a link's rows carry its number, ``LinkTagged``, and a link
    that never opened still recorded its result), each closed link's result
    (``analyst.tool.authored``, in order), and the rationale of its last accepted ``author_chain``
    (``None`` when it filed none)."""
    start = end = None
    for row in rows:
        data = row.get("data") or {}
        if row.get("actor") == actor and data.get("turn") == turn:
            if row.get("event") == "unit.turn.start" and start is None:
                start = int(row.get("sequence") or 0)
            elif row.get("event") == "unit.turn.end":
                end = int(row.get("sequence") or 0)
    links: set[int] = set()
    authored: list[MergeFlowResult] = []
    calls: dict[str, str] = {}
    rationale: str | None = None
    for row in rows:
        sequence = int(row.get("sequence") or 0)
        if start is None or sequence <= start or (end is not None and sequence > end):
            continue
        data, event = row.get("data") or {}, str(row.get("event") or "")
        if row.get("actor") == actor:
            if event == "analyst.tool.authored":
                authored.append(MergeFlowResult.model_validate(data["result"]))
            elif event.endswith(".tool_call") and data.get("tool") == AUTHOR_CHAIN_TOOL:
                calls[str(data.get("tool_call_id"))] = str(data.get("args") or "{}")
            elif (event.endswith(".tool_result") and data.get("tool") == AUTHOR_CHAIN_TOOL
                  and not data.get("is_error")):
                arguments = json.loads(calls.get(str(data.get("tool_call_id")), "{}"))
                rationale = str(arguments.get("rationale") or "").strip()
        link = data.get("link")
        if "brief_id" in data and isinstance(link, int) and not isinstance(link, bool) and link > 0:
            links.add(link)
    return max([len(authored), *links]), authored, rationale


def recorded_links(rows: Sequence[Mapping[str, Any]], actor: str, turn: str) -> tuple[list[str], list[str]]:
    """The briefs whose links the holder's turn ``turn`` opened (its ``pipeline.link.open`` lines, in
    order) and those whose links closed (its ``analyst.tool.authored`` lines naming a brief, in
    order), from the run's ledger rows between its ``unit.turn.start`` and its ``unit.turn.end``.
    Parallel links (row K5) open and close out of filing order; these name each by its brief."""
    start = end = None
    for row in rows:
        data = row.get("data") or {}
        if row.get("actor") == actor and data.get("turn") == turn:
            if row.get("event") == "unit.turn.start" and start is None:
                start = int(row.get("sequence") or 0)
            elif row.get("event") == "unit.turn.end":
                end = int(row.get("sequence") or 0)
    opened: list[str] = []
    closed: list[str] = []
    for row in rows:
        sequence = int(row.get("sequence") or 0)
        if start is None or sequence <= start or (end is not None and sequence > end) or row.get("actor") != actor:
            continue
        data = row.get("data") or {}
        if row.get("event") == LINK_OPEN and data.get("brief_id"):
            opened.append(str(data["brief_id"]))
        elif row.get("event") == "analyst.tool.authored" and data.get("brief_id"):
            closed.append(str(data["brief_id"]))
    return opened, closed


def _window(rows: Sequence[Mapping[str, Any]], actor: str, turn: str) -> tuple[int | None, int | None]:
    """The sequences of the holder's turn ``turn``'s start and end lines (``None`` when absent)."""
    start = end = None
    for row in rows:
        data = row.get("data") or {}
        if row.get("actor") == actor and data.get("turn") == turn:
            if row.get("event") == "unit.turn.start" and start is None:
                start = int(row.get("sequence") or 0)
            elif row.get("event") == "unit.turn.end":
                end = int(row.get("sequence") or 0)
    return start, end


def stopped_links(rows: Sequence[Mapping[str, Any]], actor: str, turn: str) -> list[dict[str, Any]]:
    """The links the holder's turn ``turn`` opened that never closed (row K8): each its
    ``pipeline.link.open`` line's data with that line's ``sequence``, in the order they opened; a link
    closes with its ``analyst.tool.authored`` line naming its brief."""
    start, end = _window(rows, actor, turn)
    if start is None:
        return []
    opened: dict[str, dict[str, Any]] = {}
    for row in rows:
        sequence = int(row.get("sequence") or 0)
        if sequence <= start or (end is not None and sequence > end) or row.get("actor") != actor:
            continue
        data = row.get("data") or {}
        if row.get("event") == LINK_OPEN and data.get("brief_id") and data.get("group"):
            opened[str(data["group"])] = {**data, "sequence": sequence}
        elif row.get("event") == "analyst.tool.authored" and data.get("brief_id"):
            for name in [n for n, d in opened.items() if d["brief_id"] == data["brief_id"]]:
                del opened[name]
    return list(opened.values())


def open_links(rows: Sequence[Mapping[str, Any]], holder: str) -> list[dict[str, Any]]:
    """Every link ``holder`` opened, in any of its turns, that never closed (row S5): each its
    ``pipeline.link.open`` line's data with that line's ``sequence``, in the order they opened; a link
    closes with an ``analyst.tool.authored`` line naming its group (whoever wrote it)."""
    opened: dict[str, dict[str, Any]] = {}
    for row in sorted(rows, key=lambda r: int(r.get("sequence") or 0)):
        data = row.get("data") or {}
        if not isinstance(data, Mapping) or not data.get("group"):
            continue
        if row.get("event") == LINK_OPEN and row.get("actor") == holder:
            opened[str(data["group"])] = {**data, "sequence": int(row.get("sequence") or 0)}
        elif row.get("event") == "analyst.tool.authored":
            opened.pop(str(data["group"]), None)
    return list(opened.values())


def filed_chains(rows: Sequence[Mapping[str, Any]], actor: str, turn: str) -> list[dict[str, Any]]:
    """The arguments of every ``author_chain`` the holder's turn ``turn`` filed, in order (row K8): a
    call answered without an error, or one the run stopped in after its links began to open (a
    ``pipeline.link.open`` line follows its call): filing comes before any link opens."""
    return [arguments for arguments, _first in filed_chain_calls(rows, actor, turn)]


def filed_chain_calls(rows: Sequence[Mapping[str, Any]], actor: str,
                      turn: str) -> list[tuple[dict[str, Any], int | None]]:
    """:func:`filed_chains` with the number each call's first brief took (its :data:`FILING_EVENT`
    line), ``None`` for a call recorded without one."""
    start, end = _window(rows, actor, turn)
    if start is None:
        return []
    firsts: dict[str, int] = {}
    calls: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    filed: set[str] = set()
    last: str | None = None
    for row in rows:
        sequence = int(row.get("sequence") or 0)
        if sequence <= start or (end is not None and sequence > end) or row.get("actor") != actor:
            continue
        data, event = row.get("data") or {}, str(row.get("event") or "")
        if event == FILING_EVENT and data.get("call") is not None:
            firsts[str(data["call"])] = int(data.get("first") or 1)
        elif event.endswith(".tool_call"):
            last = None
            if data.get("tool") == AUTHOR_CHAIN_TOOL:
                call = str(data.get("tool_call_id"))
                try:
                    calls[call] = json.loads(str(data.get("args") or "{}"))
                except ValueError:
                    continue
                order.append(call)
                last = call
        elif event.endswith(".tool_result") and data.get("tool") == AUTHOR_CHAIN_TOOL and not data.get("is_error"):
            filed.add(str(data.get("tool_call_id")))
        elif event == LINK_OPEN and last is not None:
            filed.add(last)
    return [(calls[c], firsts.get(c)) for c in order if c in filed]


def _recorded_results(rows: Sequence[Mapping[str, Any]], actor: str,
                      turn: str) -> tuple[dict[str, MergeFlowResult], set[str]]:
    """The holder's turn ``turn``'s closed links' results by brief id (its ``analyst.tool.authored``
    lines naming a brief), and the briefs a chain notice already covered (row K7's ``announce``: every
    brief closed before the turn's last ``pipeline.chain.notice`` line), so a restored chain announces
    only what it did not."""
    start, end = _window(rows, actor, turn)
    results: dict[str, MergeFlowResult] = {}
    closed_at: dict[str, int] = {}
    noticed = 0
    if start is None:
        return results, set()
    for row in rows:
        sequence = int(row.get("sequence") or 0)
        if sequence <= start or (end is not None and sequence > end) or row.get("actor") != actor:
            continue
        data = row.get("data") or {}
        if row.get("event") == "analyst.tool.authored" and data.get("brief_id") and data.get("result"):
            results[str(data["brief_id"])] = MergeFlowResult.model_validate(data["result"])
            closed_at[str(data["brief_id"])] = sequence
        elif row.get("event") == CHAIN_NOTICE:
            noticed = sequence
    return results, {bid for bid, at in closed_at.items() if at < noticed}


def _turn_ended(rows: Sequence[Mapping[str, Any]], actor: str, turn: str) -> bool:
    """Whether the holder's turn ``turn`` ended (its end line, or its accepted ``turn_end``)."""
    start, end = _window(rows, actor, turn)
    if end is not None:
        return True
    return any(row.get("actor") == actor and str(row.get("event") or "").endswith("turn.accepted")
               and (row.get("data") or {}).get("turn") == turn for row in rows)


def _landing_state(own: Sequence[Mapping[str, Any]]) -> tuple[str, str | None, Mapping[str, Any] | None]:
    """Where a link's landing stood when the run stopped, from its own ledger lines ``own`` in order:
    ``("intent", sha, queued)`` when its last landing line is an intent (or the landing after it),
    ``("queued", None, queued)`` when the change entered the queue and nothing followed, else
    ``("open", None, None)`` (never queued, or given back to its coder). ``queued``: the last queue
    line's data before that point."""
    from auto_research.sandbox.merge_queue import INTENT_EVENT, LAND_EVENT, QUEUE_EVENT

    state, sha, queued = "open", None, None
    for row in own:
        event, data = row.get("event"), row.get("data") or {}
        if event == QUEUE_EVENT:
            state, sha, queued = "queued", None, data
        elif event in (INTENT_EVENT, LAND_EVENT) and data.get("sha"):
            state, sha = "intent", str(data["sha"])
        elif event in ("pipeline.land.returned", "pipeline.land.failed"):
            state, sha, queued = "open", None, None
    return state, sha, queued


def _commit_minted(scope: Any, sha: str) -> bool:
    """Whether the run's receipt store already holds a ``commit`` receipt naming ``sha`` (minted before
    the run stopped)."""
    for receipt in scope.store.receipts(kind="commit"):
        try:
            if json.loads(Path(receipt.path).read_text(encoding="utf-8")).get("commit_sha") == sha:
                return True
        except (OSError, ValueError, AttributeError):
            continue
    return False


def _interrupted_drive(call: Any, rows: Sequence[Mapping[str, Any]]) -> str | None:
    """A drive tool's call the run stopped in, when its holder had coding links open then: they are
    restored at the restart (row K8), so the answer says a notice follows; else the plain answer."""
    if not stopped_links(rows, call.instance, call.turn):
        return None
    return INTERRUPTED_DRIVE.format(tool=call.tool, time=call.stopped_at)


def _register_interrupted_answers() -> None:
    from auto_research.guard.server import answer_interrupted

    for tool in (AUTHOR_CHAIN_TOOL, SUBMIT_TOOL, RESPOND_TO_REVIEW_TOOL, WAIT_FOR_REPLY_TOOL):
        answer_interrupted(tool, _interrupted_drive)


# ── the conversation edits a closed link makes ───────────────────────────────────────────────


def unanswered_call_ids(messages: list) -> list[str]:
    """Ids of tool calls in ``messages`` that no turn answers.

    Every vendor enforces the same thing in its own vocabulary: a call replayed without its
    result is a malformed request, not a stale detail. This is that rule written as a query, so
    a conversation edit can be checked where it happens instead of being discovered as a 400 on
    the next model call.

    A trailing assistant turn whose results the loop has not appended yet reports here too, and
    legitimately so — the caller knows which turn that is; this function only states the fact.
    """
    answered = {
        part.tool_call_id
        for message in messages
        if isinstance(message, ToolResultMessage)
        for part in message.results
    }
    return [
        call.id
        for message in messages
        for call in (getattr(message, "tool_calls", None) or ())
        if call.id and call.id not in answered
    ]


def compact_coding_span(messages: list, mark: int, summary: str) -> list:
    """Close a finished link's coding span as a segment bound (human ruling B14 (c)).

    A coding session is opened by a tool call — ``author_chain`` for the first link, the
    ``submit_for_review`` or ``respond_to_review`` that closed the previous one thereafter — and
    ``mark`` is where that
    call's result lands. Applied at a complete tool round (the batch that closed the link has its
    results), the cut keeps everything before ``mark`` word for word, rewrites the opening answer
    to the link's outcome, and removes the rest — the coder transcript and the closing turn::

        [previous … opening CALL] [its ANSWER] [the link …, the CALL that closed it, its results]
                kept, unchanged      REWRITTEN                    removed (the ledger keeps it)

    So the prefix the holder's earlier thinking was produced under is unchanged, the link's
    transcript leaves from the end, and the outcome is appended in its place — valid under
    preserved thinking's prefix check, unlike a cut that kept the closing turn after a rewritten
    answer. The opening call keeps its answer; only chain-driving parts are rewritten, so a turn
    that batched ``author_chain`` with a file read keeps the read's result.

    After a compaction that ran with the link open (user ruling 2026-11-20), ``mark`` is the
    compaction record: the cut keeps the record and replaces everything after it with the outcome,
    as one user message (the record already holds the link up to the compaction).

    Returns ``messages`` unchanged when there is nothing to cut — no answer has landed yet, or the
    message at ``mark`` is neither a chain-driving tool's result nor a compaction record.
    """
    from auto_research.harness.context import is_compaction_message

    if mark <= 0 or mark >= len(messages):
        return messages
    answer = messages[mark]
    if is_compaction_message(answer):
        from auto_research.agents.compaction import LINK_OUTCOME_HEAD

        return messages[:mark + 1] + [ModelMessage(role="user", content=f"{LINK_OUTCOME_HEAD}\n{summary}")]
    if not isinstance(answer, ToolResultMessage):
        return messages
    if not any(part.name in CHAIN_DRIVING_TOOLS for part in answer.results):
        return messages
    rebuilt = ToolResultMessage(
        results=[
            part.model_copy(update={"content": summary})
            if part.name in CHAIN_DRIVING_TOOLS
            else part
            for part in answer.results
        ]
    )
    return messages[:mark] + [rebuilt]


def authoring_result(session: Any, spec: Any) -> MergeFlowResult:
    """The terminal ``MergeFlowResult`` for one authoring attempt, read off its session.

    A recorded ``last_commit_sha`` is the only success, and it is set by ``approve_edit`` inside
    ``submit_for_review`` or a persuaded ``respond_to_review``, on gate-pass ∧ review-pass — so
    this reads a fact, never a claim
    (§9.9: commit ⇔ gate ∧ review, and code issues the git).
    """
    spec_id = getattr(session.tool_spec, "id", None) or spec.proposed_tool_name
    if session.last_commit_sha is not None:
        return MergeFlowResult(
            tool_spec_id=spec_id, status="committed", branch=session.branch,
            commit_sha=session.last_commit_sha, gate_report=session.last_gate,
            review=session.last_review, reason="gate-pass and co-lead review-pass",
        )
    if getattr(session, "start_failed", None) is not None:
        # The coding program never came up: an infrastructure fault, recorded as its own cause.
        return MergeFlowResult(
            tool_spec_id=spec_id, status="failed", branch=session.branch, cause="start_failed",
            reason=f"the coding program did not start (an infrastructure fault): {session.start_failed}",
        )
    if session.last_review is not None and not session.last_review.approved:
        reason = f"co-lead review unresolved: {session.last_review.rationale}"
    elif session.last_gate is not None and not session.last_gate.passed:
        reason = f"gate unresolved: {session.last_gate.reason}"
    else:
        reason = "lead concluded authoring without a mergeable tool"
    return MergeFlowResult(
        tool_spec_id=spec_id, status="failed", branch=session.branch,
        gate_report=session.last_gate, review=session.last_review, reason=reason,
    )


def chain_decision(chain: Chain, attempted: Sequence[str]) -> AuthoringDecision | None:
    """The turn's authoring decision: every brief filed, the attempted links first in the order
    they opened (aligned with ``outcome.authored``; each locked at its link's end, so it is the
    version the attempt was given), then those never opened (C3)."""
    if chain.brief is None or not chain.specs:
        return chain.brief
    order = [*attempted, *(bid for bid in chain.specs if bid not in attempted)]
    return AuthoringDecision(
        should_author=True, tool_specs=[chain.briefs[bid].value for bid in order],
        rationale=chain.brief.rationale,
    )


# ── a group and the chain ────────────────────────────────────────────────────────────────────


@dataclass(eq=False)
class Group:
    """One kind B group: an open link's coding session (§9 ruling: "a holder spawns type B groups,
    each responsible for a link"). ``name`` is its instance, ``<holder>/<call>`` (the call that
    opened it); ``number`` the link's number in the holder's turn; ``brief`` the link's brief report,
    bound to the session by id; ``mark`` where the call that opened the link is answered in the
    holder's conversation, ``link_from`` the first message of the link's own conversation (after that
    answer, or after the compaction record a mid-link compaction left; user ruling 2026-11-20).
    Its address on the channel is its name, and ``coder`` while it is the only group open (row K5)."""

    name: str
    number: int
    session: Any
    spec: Any
    brief: Any = None
    mark: int = 0
    link_from: int = 0
    #: A link a resume reopened (row K8): its credit was spent when it first opened, so a coding
    #: program that fails to start now gives none back.
    reopened: bool = False


class Chain:
    """One turn's coding chain of a holder: the turn's briefs, its links still to open, its open
    groups, and the driving of each link, advancing on a tool result (A7).

    The holder's loop never ends to move between links. Filing a chain opens, at once, one group per
    link whose ``depends_on`` links have all closed (:meth:`open_ready`, row K5), each spending one
    credit from the toolkit's pool (:attr:`pool`) while credits remain. When a link finishes —
    committed, or its CI budget spent — the closing tool calls :meth:`advance` with its session
    (through ``advance_chain``, wired by :meth:`Pipeline.begin`), which closes that group and opens
    every link it unblocked, returning the sentence the holder reads next. The coding transcripts of
    closed links are dropped once no group is open (the cut needs a contiguous span). A chain built
    without a turn (``advance_chain`` ``None``) only files briefs.

    ``authoring_enabled`` decides whether the pipeline's tools are declared for the turn (declared
    for the whole turn, never with a live session: a declared set that shrinks mid-conversation is
    the "Tool reference not found" run-killer, 2026-07-29). ``brief`` is whatever ``author_chain``
    last wrote (an ``AuthoringDecision``). ``briefs`` holds the turn's briefs by id in filing order (a
    tool brief per link, ``spec<n>``, :attr:`specs`; the holder's report workspace shares this dict,
    so ``edit_report`` reaches them by id); ``queue`` the ids of links still to open, oldest first;
    ``brief_viewable`` and ``records`` what a brief's check before a submission reads.

    ``drive_authoring`` (benchmarks) is untouched and still owns its own single session — it backs
    the paper's published authoring measurements, so its path stays byte-identical.
    """

    #: Set by a close whose coder member's program did not start for the second time in the run;
    #: :meth:`advance` raises it as the run's incident (ruling C3).
    _repeated_start_failure: str | None = None

    def __init__(
        self,
        *,
        lead: Any,
        provider: Any = None,
        outcome: Any = None,
        messages: list | None = None,
        toolkit_root: Any = None,
        worktree_base: Any = None,
        direct_branch: str | None = None,
        colead: Any | None = None,
        human_handler: Any | None = None,
        coder: Any | None = None,
        allow_correlated_review: bool = False,
        authoring_enabled: bool = True,
        pool: ToolkitQueue | None = None,
        run: Any = None,
    ) -> None:
        # What the turn's tools read (moved from the lead's cycle, row K4).
        self.authoring_enabled = authoring_enabled
        self.brief: AuthoringDecision | None = None
        self.advance_chain: Any | None = None
        self.briefs: dict[str, BriefReport] = {}
        self.queue: list[str] = []
        self.brief_viewable: Any = None
        self.records: Any = None
        # The holder (`lead`: every holder is the lead until row K6) and how its links are built.
        self.lead = lead
        self.provider = provider
        self.outcome = outcome
        self.messages = messages if messages is not None else []
        self.toolkit_root = toolkit_root
        self.worktree_base = worktree_base
        self.direct_branch = direct_branch
        self.colead = colead
        self.human_handler = human_handler
        self.coder = coder
        self.allow_correlated_review = allow_correlated_review
        #: The toolkit's credit pool (row K5): every holder on the toolkit draws from it.
        self.pool = pool
        #: The run's instance table (``units.run.Run``), where each group is recorded; ``None`` for a
        #: holder built outside a run's wiring.
        self.run = run
        # The ids of the briefs whose links were opened, in order (C3: a session is bound to its
        # brief by id).
        self.attempted: list[str] = []
        #: The ids of the briefs whose links closed, in the order they closed (aligned with
        #: ``outcome.authored``).
        self.closed: list[str] = []
        self._per_call: dict[str, int] = {}  # groups each call opened (their names' ``.<k>``)
        #: The open groups, by instance name.
        self.groups: dict[str, Group] = {}
        self.patches: dict[str, Any] = {}  # brief id -> (its link's saved patch, reset failed)
        self.turn_id: str | None = None  # the holder turn whose conversation this chain edits
        # (mark, summary, tool, status) per link closed since the last boundary, in order.
        self.pending_cuts: list[tuple] = []
        # Set when a link was refused because the toolkit tree is dirty (C2d): every later link
        # would be refused the same way, so none is opened and no further credit is spent.
        self.blocked: str | None = None
        #: Every closed link's record of this turn, one per link (B5b), stacked in the cut's answer.
        self.link_records: list[str] = []
        #: The pipeline's layout the holder's ``author_chain`` chose (CLAUDE.md §9.7 Kind B, row K6): a
        #: ``sandbox.review.PipelinePair`` (coder and co-lead members) passing the three vendor rules
        #: against the holder; ``None`` until a chain is filed (a link then opens on the default pair).
        self.layout: Any = None
        #: The briefs a chain notice already covered (row K7): the next notice names only later ones.
        self.announced: set[str] = set()
        #: Each closed link's result by its brief's id (row K7; ``announce`` reads it).
        self.result_of: dict[str, Any] = {}
        #: Whether the holder's view moved to the landing of the link closing now (``_reload_holder``).
        self._holder_moved = False
        #: The links whose close (:meth:`_close_current`) is under way, by group: their group has left
        #: :attr:`groups` and their session is not closed yet (a stop arriving then closes it again, row S4).
        self._closing: dict[str, tuple[Group, Any]] = {}
        #: Each commit a link of this turn landed, its session by SHA: a stop mints any whose ``commit``
        #: receipt the cancelled call never minted (row S4).
        self._committed: dict[str, Any] = {}
        #: Each open link's co-lead (``units.colead.LinkReviews``, row C1), by group.
        self._coleads: dict[str, Any] = {}

    # ── the pipeline's layout (row K6) ──────────────────────────────────────────────────────────

    def choose_layout(self, coder: str | None = None, colead: str | None = None) -> str | None:
        """Choose the pipeline's coder and co-lead members for the links this chain opens (CLAUDE.md
        §9.7 Kind B; ruling Q3: the holder names them, default the first pair that passes): the pair is
        checked by vendor against the holder's own model member (coder ≠ holder, co-lead ≠ holder,
        coder ≠ co-lead, ``sandbox.review.select_pipeline_pair``). Returns ``None`` once chosen, else
        the refusal naming the pairs that pass (nothing opens). A chain built with an injected author
        or co-lead (a benchmark's, a correlated measurement's) keeps them: they are not configured
        members to choose among."""
        from auto_research.sandbox.review import PipelineVendorRefused, select_pipeline_pair

        if self.coder is not None or self.colead is not None or self.allow_correlated_review:
            return None
        provider = getattr(getattr(getattr(self.lead, "model", None), "config", None), "provider", None)
        try:
            self.layout = select_pipeline_pair(str(provider), coder=coder, colead=colead, holder=self._holder())
        except PipelineVendorRefused as exc:
            return str(exc)
        return None

    # ── what the turn reads ──────────────────────────────────────────────────────────────────

    @property
    def specs(self) -> dict[str, BriefReport]:
        """The chain's tool briefs (``spec<n>``), in filing order: what its links author."""
        return {bid: b for bid, b in self.briefs.items() if b.type.receipted}

    @property
    def session_open(self) -> bool:
        """Whether any group is open (a link's coding session runs)."""
        return bool(self.groups)

    @property
    def group(self) -> Group | None:
        """The earliest-opened group still open, or ``None`` (the only one, when one is open)."""
        return next(iter(self.groups.values()), None)

    def credits_left(self) -> int:
        """The author credits left on the toolkit's pool (none without a pool)."""
        return self.pool.left() if self.pool is not None else 0

    @property
    def session(self) -> Any:
        """The open group's coding session, or ``None``."""
        group = self.group
        return group.session if group is not None else None

    # ── advancing ───────────────────────────────────────────────────────────────────────────

    def group_of(self, session: Any) -> Group | None:
        """The open group whose coding session ``session`` is, or ``None``."""
        return next((g for g in self.groups.values() if g.session is session), None)

    async def advance(self, session: Any = None) -> str:
        """Close the link ``session`` ran (default the earliest open), open every link that unblocks;
        return what to tell the holder."""
        group = self.group_of(session) if session is not None else self.group
        # A tool landed: a holder that runs the target reloads now, inside the call (row K7), so it
        # calls the new tool in this turn; before the link's close, whose record says whether it did.
        self._holder_moved = False
        landed = group is not None and getattr(group.session, "last_commit_sha", None) is not None
        reloaded = await self._reload_holder() if landed else ""
        # A session no longer open (a stop's close took it) closes nothing: never another link.
        closed = await self._close_current(group) if group is not None else ""
        repeated, self._repeated_start_failure = self._repeated_start_failure, None
        if repeated is not None:
            # A coder member whose program failed to start twice would fail every link: the run
            # stops as an incident (ruling C3) before another link opens.
            from auto_research.agents.react import CodingProgramDoesNotStart

            raise CodingProgramDoesNotStart(repeated)
        opened = await self.open_ready()
        if not self.groups and not self.queue:
            await self.announce()
        return "\n\n".join(part for part in (closed, reloaded, opened) if part)

    # ── after a landing (row K7) ─────────────────────────────────────────────────────────────

    def _target_name(self) -> str | None:
        if self.pool is not None:
            return self.pool.toolkit
        return getattr(getattr(self.lead, "definition", None), "author_toolkit", None)

    def runs_target(self) -> bool:
        """Whether the holder runs the toolkit its chain lands into (its definition names it under
        ``toolkits``): its own registry and REPL then reload at each landing."""
        definition = getattr(self.lead, "definition", None)
        target = self._target_name()
        return bool(target) and target in tuple(getattr(definition, "toolkits", ()) or ())

    async def _reload_holder(self) -> str:
        """A holder that runs the target moves its view to the landed head (``Unit.move_toolkit``): its
        registry declares the new tool and its REPL restarts on it. The sentence the holder reads, or
        "" for a holder that runs no toolkit there."""
        if not self.runs_target() or not hasattr(self.lead, "move_toolkit"):
            return ""
        target = self._target_name()
        # The REPL that moves is the target's (row T1: one per toolkit the holder runs); it restarts only
        # when it was running, and the holder's other REPLs keep their variables (T1-F7).
        repl_of = getattr(getattr(self.lead, "sandbox", None), "repl_of", None)
        try:
            moving = repl_of(target) if repl_of is not None else None
        except KeyError:
            moving = None
        alive = bool(getattr(moving, "holds_session", False))
        failed = getattr(moving, "start_failure", None)
        try:
            head = await self.lead.move_toolkit(why="commit", toolkit=target)
        except Exception as exc:  # noqa: BLE001 — the landing stands; the holder is told what did not move
            return (f"Your view of {target} could not move to the landed commit "
                    f"({type(exc).__name__}: {exc}); the tool becomes callable at your next turn.")
        if head is None:
            return ""
        self._holder_moved = True
        if failed:  # its REPL never started (T1-F5): the tool runs in a unit whose REPL on it does
            return (f"Your toolkit {target} now reads at {head[:10]}: the tool is declared to you. Your "
                    f"{target} REPL could not start ({failed}); brief a unit running {target} to call it.")
        repl = (f"Your {target} REPL restarted on it, so its earlier variables are gone." if alive else
                f"Your {target} REPL starts on it at its first call.")
        return (f"Your toolkit {target} now reads at {head[:10]}: the tool is declared to "
                f"you and callable in this turn. {repl}")

    async def announce(self) -> None:
        """The chain closed (nothing open, nothing queued): when it landed at least one tool, every
        other unit that sees the toolkit is told at its next fresh turn (ruling 5, 2026-11-28), through
        one ``pipeline.chain.notice`` line naming the briefs filed since the last notice."""
        fresh = [bid for bid in self.specs if bid not in self.announced]
        if not fresh or self.outcome is None:
            return
        self.announced.update(fresh)
        succeeded = [bid for bid in fresh if getattr(self.result_of.get(bid), "status", None) == "committed"]
        target = self._target_name()
        if not succeeded or not target:
            return
        names = [self.specs[bid].value.proposed_tool_name for bid in fresh]
        landed = [self.specs[bid].value.proposed_tool_name for bid in succeeded]
        holder = self._holder()
        text = chain_notice_text(holder, names, landed)
        await self.lead._record(CHAIN_NOTICE, level=4, summary=text,
                                data={"toolkit": target, "holder": holder, "chain": names,
                                      "succeeded": landed, "text": text})

    def state_lines(self) -> list[str]:
        """One line per brief of the turn, written by code from the chain's own state (C4)."""
        results = dict(zip(self.closed, self.outcome.authored))
        running = {id(g.brief) for g in self.groups.values() if g.brief is not None}
        lines = []
        for brief_id, brief in self.specs.items():
            if id(brief) in running:
                state = "its coding session is running"
            elif brief_id in results:
                result = results[brief_id]
                if result.status == "committed":
                    state = f"committed {(result.commit_sha or '')[:10]}"
                else:
                    state = f"ended uncommitted ({(result.reason or 'no commit').rstrip('.')[:200]})"
                patch, failed_reset = self.patches.get(brief_id) or (None, False)
                if failed_reset:
                    state += ("; clearing its uncommitted work from the toolkit failed, so the tree "
                              "may still hold it" + (f"; saved as a patch at {patch}" if patch else ""))
                elif patch:
                    state += f"; work left uncommitted was saved as a patch at {patch}"
            elif brief_id in self.attempted:
                # Opened, never closed by the chain: the run ended with it (a stop), and the
                # link is restored at the resume (row K8).
                state = "its coding session ended with the run; it is restored at the resume"
            elif brief.stranded:
                state = "never attempted: no link can open it"
            elif brief_id in self.queue:
                state = f"queued, {self.queue.index(brief_id) + 1} of {len(self.queue)}"
            else:
                state = "filed"
            from auto_research.agents.react import _LOCKED_BY

            lock = (f"; locked ({_LOCKED_BY.get(brief.locked_by, brief.locked_by)})"
                    if brief.locked_by else "")
            lock += f", receipt {brief.receipt}" if brief.receipt else ""
            lines.append(f"- brief {brief_id} ({brief.value.proposed_tool_name}): {state}; "
                         f"version {brief.sha256[:8]}{lock}")
        return lines

    def state_text(self) -> str:
        """The chain as the runtime holds it (C4), restated after every cut."""
        lines = self.state_lines() or ["- no brief filed yet this turn"]
        return ("Your coding chain this turn, as the runtime holds it:\n" + "\n".join(lines)
                + f"\nAuthor credits left: {self.credits_left()}.")

    def _strand_queue(self) -> None:
        """The queued briefs no link can open any more (ruling C3c): each is kept, locked at
        turn_end as what was never attempted, and its validator blocks nothing."""
        for brief_id in self.queue:
            self.briefs[brief_id].stranded = True

    def _mint_brief(self, brief: Any) -> None:
        mint_brief(brief, getattr(self.provider, "receipts", None),
                   getattr(self.provider, "receipt_source", None))

    def _ready(self, brief_id: str) -> bool:
        """Whether a queued link may open: every earlier link its ``depends_on`` names has closed
        (committed or not; its state reaches the coder as a fact, ruling 6)."""
        waiting = set(self.queue) | {g.brief.id for g in self.groups.values() if g.brief is not None}
        dependencies = getattr(self.briefs[brief_id].value, "depends_on", None) or []
        return not any(getattr(d, "link", None) is not None and d.link in waiting for d in dependencies)

    async def open_ready(self) -> str:
        """Open every queued link that is ready (:meth:`_ready`), in filing order, one group and one
        credit each while the toolkit's pool has credits (row K5); return what to tell the holder."""
        if self.blocked is not None:
            self._strand_queue()
            return self.blocked
        if not self.queue:
            if self.groups:
                return self._open_groups_text()
            return (
                "The chain is finished — every link you briefed has been attempted. Write your "
                "report with edit_report and call turn_end. You may also brief a new chain with "
                "author_chain if the analysis still needs a capability and credits remain "
                f"({self.credits_left()} left)."
            )
        texts: list[str] = []
        opened: list[tuple[int, int, Group]] = []
        others = bool(self.groups)
        while self.blocked is None:
            ready = [b for b in self.queue if self._ready(b)]
            if not ready:
                break
            brief_id = ready[0]
            name = self._group_name()
            if not await self._spend(name, brief_id):
                self._strand_queue()
                texts.append(
                    "No author credits remain, so no further link can be opened. Write your report "
                    "with edit_report — say what capability is still missing — and call turn_end. An "
                    "honest stop is a correct outcome with no quality penalty (§9.6)."
                )
                break
            self.queue.remove(brief_id)
            brief = self.briefs[brief_id]
            self.attempted.append(brief_id)
            position, total = len(self.attempted), len(self.attempted) + len(self.queue)
            failed = await self._try_open(name, brief, position, total)
            if failed is not None:
                texts.append(failed)
                continue
            opened.append((position, total, self.groups[name]))
        if opened:
            texts.append(self._opened_text(opened, others=others))
        elif self.queue and not any(self.briefs[b].stranded for b in self.queue):
            texts.append(f"Brief(s) {', '.join(self.queue)} open once the links they depend on have "
                         "ended. " + self._open_groups_text())
        return "\n\n".join(texts)

    def _opened_text(self, opened: list[tuple[int, int, Group]], *, others: bool) -> str:
        """What the holder reads once links opened: the one-link text when one group runs, else each
        group with its address."""
        guidance = (
            "The coder has your brief and is working on it now — "
            "you keep your turn, and it will take minutes rather than seconds. Spend them on "
            "the library it is extending, the next link, or your report, and when you have "
            "nothing else to do for this link call wait_for_reply: it returns the moment the coder "
            "stops or asks you something, and says how long it has been working. Messages you "
            "send the coder while it works are queued for its next turn. "
            "submit_for_review waits for the coder to stop before the CI pipeline runs. If it cannot be "
            "made mergeable, let "
            "its submissions run out and the next link opens automatically — an honest failure "
            "is correct."
        )
        if len(opened) == 1 and not others:
            position, total, group = opened[0]
            return (f"Coding session {position} of {total} is open on "
                    f"'{group.spec.proposed_tool_name}' (brief {group.brief.id}). " + guidance)
        lines = [f"Coding session {position} of {total} is open on '{group.spec.proposed_tool_name}' "
                 f"(brief {group.brief.id}), address {group.name}." for position, total, group in opened]
        return " ".join(lines) + " " + guidance + " " + self._open_groups_text()

    def _open_groups_text(self) -> str:
        """How to address the open groups: by name, each its own coder."""
        if not self.groups:
            return ""
        if len(self.groups) == 1:
            group = next(iter(self.groups.values()))
            return (f"One coding session is open: {group.name} "
                    f"({group.spec.proposed_tool_name}); its address is coder.")
        names = ", ".join(f"{g.name} ({g.spec.proposed_tool_name})" for g in self.groups.values())
        return (f"{len(self.groups)} coding sessions are open, each with its own coder: {names}. "
                "Address each by its name: message to it, and give it as coder to submit_for_review, "
                "respond_to_review and wait_for_reply (wait_for_reply without it returns when any "
                "of them has news). They land one at a time, each when it passes.")

    async def _spend(self, name: str, brief_id: str) -> bool:
        """Take one credit from the toolkit's pool for the link ``name`` opens, and record it."""
        if self.pool is None or not self.pool.take():
            return False
        self.outcome.author_budget = self.pool.left()
        await self.lead._record(
            LINK_OPEN, level=5, summary=f"Coding link {name} opened on {self.pool.toolkit}",
            data={"toolkit": self.pool.toolkit, "group": name, "brief_id": brief_id,
                  "credits_left": self.pool.left(), **self._layout_names()},
        )
        return True

    def _layout_names(self) -> dict[str, str | None]:
        """The coder and co-lead members the chain's links open with (CLAUDE.md §9.7 Kind B; main's ruling B5,
        recorded on each ``pipeline.link.open`` so a reopened link can read them): the chosen layout's,
        else the default pair's (``None`` for a chain given an injected author or co-lead)."""
        if self.layout is None:
            self.choose_layout()
        layout = self.layout
        return {"coder": layout.coder.name if layout is not None else None,
                "colead": layout.colead.config.name if layout is not None else None}

    async def _refund(self, name: str, reason: str, member: str | None = None) -> bool:
        """Give the link ``name``'s credit back (its coding program never started), and record it,
        with the coder ``member`` whose program it was when known; whether a credit went back."""
        if self.pool is None:
            return False
        self.pool.refund()
        self.outcome.author_budget = self.pool.left()
        await self.lead._record(
            LINK_REFUND, level=5, summary=f"Coding link {name}'s credit given back: {reason}",
            data={"toolkit": self.pool.toolkit, "group": name, "reason": reason,
                  "credits_left": self.pool.left(), **({"member": member} if member else {})},
        )
        return True

    async def _try_open(self, name: str, brief: Any, position: int, total: int) -> str | None:
        """Open the link of ``brief`` as the group ``name``; ``None`` when it opened, else what the
        holder reads about the failed open (recorded as a failed link)."""
        spec = brief.value
        started = [True]  # False once the session was built and its start (connect) raised
        try:
            await self._open(spec, brief, name, started)
        except Exception as exc:  # noqa: BLE001 — an unopenable link is a result, not a crash
            await self._end_colead(name, "its link did not open")
            # A dirty authoring branch is the known case (ToolkitBranchUnclean); anything else
            # that stops a session from opening is treated the same way, because an F6-class
            # crash here would kill a run that still has a report to write.
            await self.lead._record(
                "analyst.tool.branch_unclean", level=2,
                summary=f"Could not open a coding session ({spec.proposed_tool_name})",
                data={"error": repr(exc)},
            )
            result = MergeFlowResult(
                tool_spec_id=getattr(spec, "id", None) or spec.proposed_tool_name,
                status="failed",
                reason=f"the coding session could not be opened: {exc}",
            )
            # An attempt that never opened ended too: its brief locks as given (C3 ruling).
            brief.lock("link_end")
            self._mint_brief(brief)
            self.outcome.authored.append(result)
            self.closed.append(brief.id)
            await self.lead._record(
                "analyst.tool.authored", level=5,
                summary=f"Tool authoring failed: {spec.proposed_tool_name}",
                data={"result": result.model_dump(mode="json"), "brief_id": brief.id, "group": name},
            )
            # Its coding program never started (an infrastructure fault): no credit is spent.
            credit = "used one author credit"
            if not started[0]:
                await self._refund(name, START_FAILED)
                credit = "used no author credit"
            # The holder is told which link and why, in the result that closed the previous one
            # (C2c); before, it read only what came next, as if the link had been attempted.
            from auto_research.sandbox.merge_flow import ToolkitBranchUnclean

            if isinstance(exc, ToolkitBranchUnclean):
                # One fixed sentence (C2d): the refusal's own text is written for a human (paths,
                # git commands), and it is in the ledger above.
                self.blocked = (
                    "The chain stops here: the toolkit tree still holds uncommitted changes, so "
                    "no further link can be opened. Write your report with edit_report — say "
                    "which capabilities are still missing — and call turn_end."
                )
                self._strand_queue()
                return (
                    f"Coding session {position} of {total} on '{spec.proposed_tool_name}' "
                    "could not be opened: the toolkit tree still holds uncommitted changes. It is "
                    f"recorded as a failed link and {credit}.\n\n" + self.blocked
                )
            return (
                f"Coding session {position} of {total} on '{spec.proposed_tool_name}' "
                f"could not be opened ({type(exc).__name__}: {exc}); it is recorded as a failed "
                f"link and {credit}."
            )
        return None

    async def _build_session(self, spec: Any) -> Any:
        """Construct this link's authoring session.

        **This is the seam a test replaces**, and its altitude is the point. Everything else in
        `_open` — the mark, the group, the background seed — is free bookkeeping that a test must
        exercise rather than stand in for; only building, connecting and driving a real coder costs
        money. A double installed one layer up (over `_open` itself) removes the very bookkeeping
        under test, which is how a mark recorded one message too early reached production with a
        green suite.
        """
        from auto_research.sandbox.merge_flow import build_authoring_session

        from auto_research.sandbox.merge_queue import link_name

        # The session's worktree and branch are named after its group (row K5), so two open groups
        # never share a tree, whatever their tools are called.
        building = getattr(self, "_building", None)
        if self.layout is None and self.choose_layout() is not None:
            # A link opened without author_chain choosing (a test's direct advance): the default pair,
            # or the refusal as the link's failure to open.
            raise RuntimeError(self.choose_layout())
        layout = self.layout
        reviews = None
        from auto_research.units.unit import Unit

        if (building and layout is not None and self.colead is None and not self.allow_correlated_review
                and isinstance(self.lead, Unit)):
            # The link's co-lead, a unit of its own under the holder (row C1): every review of the link
            # is one keyed turn of it.
            reviews = self._coleads[building] = await self._open_colead(building, layout)
        return build_authoring_session(
            spec,
            target=pipeline_target(self.lead),  # the holder's grant: the toolkit this link authors into
            link=link_name(building) if building else None,
            lead=self.lead,
            toolkit_root=self.toolkit_root,
            worktree_base=self.worktree_base,
            colead=self.colead,
            human_handler=self.human_handler,
            coder=self.coder if layout is None else layout.coder,
            allow_correlated_review=self.allow_correlated_review,
            direct_branch=self.direct_branch,
            monitor=self.lead.monitor,
            colead_member=None if layout is None else layout.colead.config.name,
            **({"run_review": reviews} if reviews is not None else {}),
            **({"reopen": self._reopening} if getattr(self, "_reopening", None) is not None else {}),
        )

    async def _open_colead(self, group: str, layout: Any) -> Any:
        """The co-lead of the link ``group`` opens (``units.colead.open_link_colead``): the holder's n-th
        link of the run (its ``pipeline.link.open`` lines up to this group's; without a ledger, its member
        units on the run's table), on the layout's co-lead member; read back at a reopen."""
        from auto_research.agents.history import HistoryError
        from auto_research.units.colead import COLEAD, open_link_colead

        holder = self._holder()
        try:
            opened = [str((r.get("data") or {}).get("group")) for r in self.lead._ledger_rows()
                      if r.get("event") == LINK_OPEN and r.get("actor") == holder]
            number = len(opened) - opened[::-1].index(group) if group in opened else len(opened) + 1
        except HistoryError:
            held = self.run.instances.values() if self.run is not None else ()
            number = 1 + sum(1 for i in held if i.parent == holder and i.kind == "member"
                             and getattr(i.definition, "name", None) == COLEAD)
        run_id = getattr(self.lead.monitor, "run_id", None) or Path(self.worktree_base).parent.name
        reviews = await open_link_colead(
            holder=self.lead, number=number, member=layout.colead.config.name, target=pipeline_target(self.lead),
            table=self.run, call=group[len(holder) + 1:].replace("/", "_"), run_id=run_id,
            author_provider=layout.coder.provider, reopen=getattr(self, "_reopening", None) is not None)
        return reviews

    async def _end_colead(self, group: str, reason: str) -> None:
        """The link ``group``'s co-lead ends with its link (``unit.end``)."""
        reviews = self._coleads.pop(group, None)
        if reviews is not None:
            await reviews.close(reason)

    def _holder(self) -> str:
        return getattr(self.lead, "agent_key", None) or getattr(self.lead, "role", None) or "holder"

    def _group_name(self) -> str:
        """``<holder>/<call>``: the holder's instance and the call that opens the group (the door's
        call id; ``link<n>`` for a call the door does not run, a test's direct advance), ``.<k>`` for
        the k-th group one call opens."""
        return f"{self._holder()}/{self._group_segment()}"

    def _group_segment(self) -> str:
        """The group's own segment of its name (one path segment: ``<call>`` or ``<call>.<k>``)."""
        from auto_research.guard.turn import CALL
        from auto_research.sandbox.merge_queue import link_name

        call = link_name(CALL.get() or f"link{len(self.attempted) + 1}")
        k = self._per_call[call] = self._per_call.get(call, 0) + 1
        return call + (f".{k}" if k > 1 else "")

    async def _open(self, spec: Any, brief: Any = None, name: str | None = None,
                    started: list[bool] | None = None, *, reopen: Any = None, drive: bool = True,
                    number: int | None = None, mark: int | None = None) -> Any:
        """Open the link of ``brief`` as the group ``name``; returns its session. ``reopen`` (row K8,
        ``merge_flow.Reopen``): a link a resume reopens, its tree at its recorded base with its last
        submission; ``number`` and ``mark`` then its recorded number and where its opening call is
        answered; ``drive``: hand the coder its task now (a link landing again first does not)."""
        name = name or self._group_name()
        if self.run is not None:
            # The group is an instance of the run (§9 ruling), one generation below its holder (the
            # holder's own name may hold "/": a spawned holder).
            self.run.open_group(self._holder(), name[len(self._holder()) + 1:])
        self._building, self._reopening = name, reopen
        try:
            session = await self._build_session(spec)
        finally:
            self._building = self._reopening = None
        number = number if number is not None else len(self.attempted)
        # The link's number and brief id ride every row the session records (B5c).
        tags = getattr(session, "link_tags", None)
        if isinstance(tags, dict):
            tags.update(link=number, brief_id=getattr(brief, "id", None), group=name)
        control = self.lead.run_control
        if brief is not None:
            # Bound by id (C3): the session reads the brief's current version from here on.
            session.brief, brief.bound = brief, True
            # The earlier links it builds on, as they stand, for the coder and the co-lead (ruling 6).
            session.dependencies = lambda: dependency_states(brief, self.briefs)
            reviews = self._coleads.get(name)
            if reviews is not None:  # its CI store is seeded with the brief's validation records, as it stands
                reviews.validation = lambda: getattr(brief.value, "validation_data", None) or ()
        try:
            await session.connect()
        except Exception:
            if started is not None:
                # `connect` raised before the link opened (since the K9 follow-up it only records:
                # a program that does not start closes its open link as start_failed instead).
                started[0] = False  # no credit spent (K5)
            # Built but never published, so nothing else would close it (C2d): its coder and any
            # restored submission in the tree go with it, then the refusal is the caller's.
            if brief is not None:
                brief.bound = False  # no session reads it: the link never opened
            try:
                await session.aclose()
            except Exception as close_exc:  # noqa: BLE001 — the connect error is the one raised
                await self.lead._record(
                    "analyst.tool.close_failed", level=2,
                    summary=f"Closing an unconnected coding session failed ({spec.proposed_tool_name})",
                    data={"error": repr(close_exc)},
                )
                if control is not None:
                    control.unclosed_sessions.append(session)  # the run's teardown retries it
            raise
        except BaseException:
            # A cancel (a /stop): the bounded teardown closes it, leaf to root (D8).
            if brief is not None:
                brief.bound = False
            if control is not None:
                control.unclosed_sessions.append(session)
            raise
        if control is not None:
            control.authoring_sessions[name] = session
        # A stop requested while it connected found it unregistered: halted here, its coder told nothing.
        ending = _run_ending(control)
        if ending and hasattr(session, "halt"):
            session.halt(control)
        if self.pool is not None:
            self.pool.sessions[name] = session
        # Where this link's OPENING CALL will be answered. The loop appends the assistant
        # turn, runs the tools (we are inside one of them now), then appends one results turn —
        # so `len(messages)` is the index that results turn takes. `compact_coding_span`
        # rewrites the answer there rather than cutting from it, which is what keeps the
        # opening call paired; a cut starting here orphaned it and 400'd the next call.
        mark = len(self.messages) if mark is None else mark
        group = Group(name=name, number=number, session=session, spec=spec,
                      brief=brief, mark=mark, link_from=mark + 1)
        self.groups[group.name] = group
        # A message for the holder (a human steer, the coder's question) wakes a pending
        # `wait_for_reply` at once, rather than at its timeout; the steer itself is still delivered
        # by the loop's own drain (A2 hold rule).
        control, key = self.lead.run_control, getattr(self.lead, "agent_key", None)
        if control is not None and key and hasattr(session, "watch_steers"):
            session.watch_steers(control.steer_event(key))
        # The brief goes to the coder in the BACKGROUND, so filing `author_chain` returns at once
        # and the holder keeps its turn (measured 2026-09-12: a blocking seed held the lead still
        # for 263 s). A session predating B (a benchmark's, a test double's) has no `start_drive`;
        # it keeps the blocking call, as `execute_coder_message` does for the same reason.
        if not drive or ending:
            return session
        if hasattr(session, "start_drive"):
            session.start_drive(session.initial_message)
        else:
            await session.drive(session.initial_message)
        return session

    def _release(self, group: Group, session: Any) -> None:
        """The group's session leaves the run's and the toolkit's open sessions."""
        control = self.lead.run_control
        if control is not None and control.authoring_sessions.get(group.name) is session:
            del control.authoring_sessions[group.name]
        if self.pool is not None and self.pool.sessions.get(group.name) is session:
            del self.pool.sessions[group.name]

    async def _close_current(self, group: Group | None = None) -> str:
        """Record the finished link's result, compact its coding span, release its group
        (``group``, default the earliest open).

        Returns "" or, when the session's close raised, the sentence telling the holder so (C2b):
        the tool call that closed the link still returns, so a commit it landed keeps its receipt.
        """
        group = group if group is not None else self.group
        if group is None or self.groups.get(group.name) is not group:
            return ""
        del self.groups[group.name]
        session, spec, brief = group.session, group.spec, group.brief
        brief_id = brief.id if brief is not None else None
        if brief is not None:
            # Its consumption ended (C3 ruling): an uncommitted link's brief locks here and keeps
            # what the failed attempt was given; a committed one locked at its commit.
            brief.bound = False
            brief.lock("link_end")
            self._mint_brief(brief)
        result = authoring_result(session, spec)
        self.outcome.authored.append(result)
        if brief_id is not None:
            self.closed.append(brief_id)
            self.result_of[brief_id] = result
        if result.status == "committed":
            self.outcome.committed += 1
            self._committed[str(result.commit_sha)] = session
        self._closing[group.name] = (group, session)
        fact = ""
        if (getattr(session, "start_failed", None) is not None or getattr(result, "cause", None) == START_FAILED
                or result.reason == START_FAILED):
            # Its coding program never started (an infrastructure fault): its credit goes back, and
            # the link is stated in one sentence of facts, no narrative, the opening answer kept (C2).
            member = getattr(session, "_coder_model", "") or None
            refunded = False if group.reopened else await self._refund(group.name, START_FAILED, member)
            cause = getattr(session, "start_failed", None) or result.reason
            fact = (f"The coding program for '{spec.proposed_tool_name}' did not start ({cause}); coding link "
                    f"{group.name} is closed as start_failed"
                    + (", its author credit refunded" if refunded else "") + " and no review submission used.")
            await self._record_link(group, result, fact)
            if self.pool is not None and member and self.pool.note_start_failure(member) >= 2:
                self._repeated_start_failure = (
                    f"the coding program of coder {member} did not start twice in this run ({cause}); every "
                    "coding link would fail the same way")
        else:
            # Both arms compact: the summary carries what the next brief is written against; the raw
            # transcript stays in the run ledger for a human.
            summary = await self._outcome_for(group, result)
            # The cut waits for a complete tool round (B14 (c)): this runs inside the tool call that
            # closed the link, whose result the loop has not appended yet. The loop applies it at its
            # next boundary (`apply_cut`, via the holder's `_segment_cut`), or `close()` does.
            self.pending_cuts.append((group.mark, summary, spec.proposed_tool_name, result.status))
        if not self.groups:
            # The cut removes a contiguous tail of the conversation, so it waits until no other
            # group's link runs inside that tail (row K5).
            self.lead._segment_cut = self.apply_cut
        await self.lead._record(
            "analyst.tool.authored", level=5,
            summary=f"Tool authoring {result.status}: {spec.proposed_tool_name}",
            data={"result": result.model_dump(mode="json"), "brief_id": brief_id, "group": group.name},
        )
        await self._end_colead(group.name, "its link closed")
        try:
            await session.aclose()
        except Exception as exc:  # noqa: BLE001 — a session that will not close is a result, not a crash
            if brief_id is not None:
                self.patches[brief_id] = (getattr(session, "reset_patch", None),
                                          bool(getattr(session, "reset_failed", False)))
            # The handle moves to the run's unclosed sessions (C2c): the run's teardown closes it
            # again, leaf to root (D8), and the next link's `_open` cannot overwrite it.
            control = self.lead.run_control
            self._release(group, session)
            self._closing.pop(group.name, None)
            if control is not None:
                control.unclosed_sessions.append(session)
            try:
                dirty = session.pending_changes()
            except Exception:  # noqa: BLE001 — an unreadable tree is reported as possibly dirty
                dirty = True
            await self.lead._record(
                "analyst.tool.close_failed", level=2,
                summary=f"Closing the coding session failed ({spec.proposed_tool_name})",
                data={"error": repr(exc), "tree_dirty": dirty},
            )
            return (
                (f"{fact} " if fact else "")
                + f"Closing the coding session for {spec.proposed_tool_name} failed "
                f"({type(exc).__name__}: {exc}); "
                + ("the toolkit tree may still hold its uncommitted changes." if dirty
                   else "the toolkit tree is clean.")
            )
        if brief_id is not None:
            self.patches[brief_id] = (getattr(session, "reset_patch", None),
                                      bool(getattr(session, "reset_failed", False)))
        # Released only once it closed (D8): a /stop landing mid-close leaves the handle, and the
        # stop's cleanup closes it again, resetting the branch.
        self._release(group, session)
        self._closing.pop(group.name, None)
        return fact

    async def _outcome_for(self, group: Group, result: Any) -> str:
        """What the opening call answers with once its link is decided: the facts alone — outcome,
        commit identifier, submissions spent, credits left — read off the session and the result and
        written here, in Python, because this text is the holder's only view of the link and its
        next brief is written against it (user ruling 2026-12-02: a closed link is its code facts,
        no fork writes a summary of it)."""
        session, spec = group.session, group.spec
        name = spec.proposed_tool_name
        await self._record_link(group, result)
        used, cap = self._submissions_spent(session)
        spent = f" Review submissions used: {used} of {cap}." if cap else ""
        credits = f" Author credits left: {self.credits_left()}."
        if result.status == "committed":
            sha = (result.commit_sha or "")[:10]
            # A holder that runs the target reloaded at the landing (row K7); the units that see the
            # toolkit take it at their next fresh turn.
            callable_ = ("becomes callable once the workers rerun" if not self.runs_target()
                         else "is callable in your own turn" if self._holder_moved
                         else "becomes callable at your next turn")
            return (
                f"You dispatched {name}. COMMITTED {sha} — the CI pipeline passed and the "
                "independent reviewer approved, so the tool is on the authoring branch and "
                f"{callable_}.{spent}{credits}"
            ).replace("  ", " ")
        reason = (result.reason or "no mergeable tool was produced").rstrip(".")
        return (
            f"You dispatched {name}. NOT MERGEABLE: {reason}.{spent}{credits} With "
            "demonstrated failure modes in mind, you may choose to either proceed without this "
            "tool, or re-investigate, re-plan and retry with caution."
        ).replace("  ", " ")

    @staticmethod
    def _submissions_spent(session: Any) -> tuple[int, int]:
        """Submissions used and the cap, read off the session this link ran on."""
        return (
            int(getattr(session, "submits_used", 0) or 0),
            int(getattr(session, "submit_cap", 0) or 0),
        )

    async def _record_link(self, group: Group, result: Any, fact: str = "", status: str | None = None) -> None:
        """The closed link's record (B5c), written by code: its group, number and brief, the outcome,
        the commit, the submissions, the CI pipeline's last result with its failing checks and the
        co-lead's last verdict with its issues, and ``fact``, a sentence code wrote for a link closed
        outside a review (a program that never started, a landing adopted at a resume). ``status``: the
        record's status when it is not the result's (``stopped``, row S4). A compaction restates it."""
        session, spec = group.session, group.spec
        tags = dict(getattr(session, "link_tags", None) or {})
        gate, review = getattr(session, "last_gate", None), getattr(session, "last_review", None)
        used, cap = self._submissions_spent(session)

        def plain(value: Any) -> Any:
            try:
                return value.model_dump(mode="json") if hasattr(value, "model_dump") else value
            except Exception:  # noqa: BLE001 — a report that will not dump is named by its type
                return repr(value)

        await self.lead._record(
            "analyst.tool.link_record", level=5,
            summary=f"Coding link {tags.get('link', '?')} closed: {spec.proposed_tool_name} {status or result.status}",
            data={"link": tags.get("link", group.number), "group": group.name,
                  "brief_id": tags.get("brief_id"), "tool": spec.proposed_tool_name,
                  "status": status or result.status, "reason": getattr(result, "reason", None),
                  "cause": getattr(result, "cause", None),
                  "commit_sha": getattr(result, "commit_sha", None),
                  "submissions_used": used, "submission_cap": cap,
                  "author_credits_left": self.credits_left(),
                  "gate": plain(gate), "review": plain(review), **({"fact": fact} if fact else {})},
        )

    def rebase(self, index: int) -> None:
        """A compaction ran with a link open (user ruling 2026-11-20): the conversation is now the
        system prompt, the task and the compaction record at ``index``, which holds the link so far
        (where it stood, written by a fork of its own conversation). The cut that closes the link
        keeps the record and replaces what follows it with the link's outcome; the link's own
        conversation now starts after the record."""
        for group in self.groups.values():
            group.mark, group.link_from = index, index + 1

    async def apply_cut(self, messages: list) -> None:
        """Apply the pending link cut at a complete tool round (B14 (c)), and record it.

        The outcome the holder reads is the link's summary followed by what the closing call
        answered (the next link opening, or the chain's end), since that answer leaves with the
        rest of the link. A link opened by the same closing call starts at the rewritten answer.
        """
        pending, self.pending_cuts = self.pending_cuts, []
        if getattr(self.lead, "_segment_cut", None) == self.apply_cut:
            self.lead._segment_cut = None
        if not pending:
            return
        # Several links closed since the last cut (one batch, or parallel groups, row K5): the
        # earliest link's opening answer is the bound. The answer every later cut rewrites carries
        # every link closed this turn, one record each, so an earlier link's record never leaves
        # with a later cut (B5b: the overwrite defect).
        mark = min(p[0] for p in pending)
        self.link_records.extend(p[1] for p in pending)
        summary = "\n\n".join(self.link_records)
        tool = ", ".join(p[2] for p in pending)
        status = ", ".join(p[3] for p in pending)
        closing = [
            part.content
            for message in messages[mark + 1:] if isinstance(message, ToolResultMessage)
            for part in message.results if part.name in CHAIN_DRIVING_TOOLS
        ]
        # Code restates what the cut removes and a summary may lose (C4): the human's words in the
        # span, word for word, and the chain as it stands. The summariser never writes these.
        from auto_research.agents.compaction import human_exchange_text, restated as restate

        # The whole exchange, not the span's share: a later link's cut rewrites this same answer,
        # so a ruling restated only once would leave with it.
        spoken = list(getattr(self.lead, "human_exchange", ()) or ())
        blocks = ([human_exchange_text(spoken)] if spoken else []) + [self.state_text()]
        outcome = (summary + (f"\n\n{closing[-1]}" if closing else "")
                   + "\n\n" + restate("\n\n".join(blocks)))
        dropped = len(messages) - mark - 1
        messages[:] = compact_coding_span(messages, mark, outcome)
        for group in self.groups.values():
            group.mark = mark  # the next link's opening answer is the one just rewritten
            group.link_from = len(messages)
        await self.lead._record(
            "analyst.tool.compacted", level=6,
            summary=f"Coding span compacted: {tool}",
            data={
                "tool": tool,
                "status": status,
                "turns_dropped": dropped,
                "outcome": outcome,
                # The same edit, as a history part: a rebuild replays `compact_coding_span`.
                **(self.lead._history_part(
                    "rewrite", turn=self.turn_id, op="coding_span", mark=mark, summary=outcome,
                ) if self.turn_id else {}),
            },
        )

    # ── a turn the run stopped in, restored at a resume (row K8) ─────────────────────────────

    async def restore(self, rows: Sequence[Mapping[str, Any]], actor: str, turn: str) -> None:
        """Take back what the holder's turn ``turn`` did with its chain before the run stopped, from the
        run's ledger ``rows`` (no credit regained, no closed link lost): the links opened, oldest
        first, are its first briefs in filing order; the results of the closed ones and the decision
        its last chain filed come back (their credits are the toolkit pool's, replayed from the run's
        link lines, row K5). A turn that ended stops there.

        A turn the run stopped in goes on (ruling 7; main's K8 rulings): every link it opened that
        never closed is restored, at no new credit (:meth:`_restore_link`): **adopted** when its
        landing's intent line names a commit the authoring branch holds; **landed again** when it
        waited in the merge queue (its tree restored, the CI pipeline run again, the co-lead's
        recorded verdict carried for the identical changeset only); else **reopened** from its last
        submission with its coder started again on that tree. The briefs filed and never opened wait
        again, and every ready one opens. The holder is told in one notice."""
        _opened, authored, rationale = recorded_chain(rows, actor, turn)
        ended = _turn_ended(rows, actor, turn)
        if not ended:
            # The briefs live only in the turn's memory until a link ends or the turn files: filed
            # again from the ledger for the turn that goes on (an ended turn's are its drafts').
            self._refile(rows, actor, turn)
            filed = filed_chains(rows, actor, turn)
            if filed:
                rationale = str(filed[-1].get("rationale") or "").strip()
        opened_ids, closed_ids = recorded_links(rows, actor, turn)
        self.turn_id = self.turn_id or turn
        self.attempted = [b for b in opened_ids if b in self.specs]
        self.queue[:] = [b for b in self.queue if b not in self.attempted]
        self.outcome.authored = list(authored)
        self.outcome.committed = sum(r.status == "committed" for r in authored)
        self.outcome.author_budget = self.credits_left()
        self.closed = [b for b in closed_ids if b in self.specs]
        self.result_of, self.announced = _recorded_results(rows, actor, turn)
        if rationale is not None and self.specs:
            self.brief = AuthoringDecision(should_author=True, rationale=rationale,
                                           tool_specs=[b.value for b in self.specs.values()])
        if ended:
            return
        if rationale is not None:
            # Filed, never opened (the run stopped before their links could): they wait again; a brief
            # no link could open (stranded) stays as it was told (review K8-11).
            self.queue[:] = [b for b in self.specs if b not in self.attempted
                             and self.briefs[b].locked_by is None and not self.briefs[b].stranded]
        resumes = sum(1 for r in rows if r.get("event") == "run.resume")
        texts = [await self._restore_link(rows, actor, data)
                 for data in stopped_links(rows, actor, turn) if data["brief_id"] not in self.closed]
        if self.queue and self.advance_chain is not None:
            # The members the holder named for its chain (main's K8 ruling 7; ruling Q3), not the last
            # restored link's: the links still to open open with them.
            filed = filed_chains(rows, actor, turn)
            if filed and not (self.coder is not None or self.colead is not None or self.allow_correlated_review):
                self.layout = None
                if self.choose_layout(filed[-1].get("coder_member") or None,
                                      filed[-1].get("colead_member") or None) is not None:
                    self.layout = None  # refused now: the default pair, checked when a link opens
            texts.append(await self.open_ready())
        if not self.groups and not self.queue:
            # The chain the crash cut closed at the restart: the ruled notice reaches the peers (main's
            # R3 ruling: a chain cut by a crash announces through its restore).
            await self.announce()
        texts = [t for t in texts if t]
        control, key = getattr(self.lead, "run_control", None), getattr(self.lead, "agent_key", None)
        if texts and control is not None and key:
            control.add_steer(key, "\n\n".join(["The run restarted. Your coding links, as the runtime restored "
                                                 "them:", *texts]),
                              sender="runtime", kind="notice", msg_id=f"pipeline.restore/{turn}/{resumes}")

    def _refile(self, rows: Sequence[Mapping[str, Any]], actor: str, turn: str) -> None:
        """The tool briefs the turn's ``author_chain`` calls filed (:func:`filed_chains`), filed again
        as each call filed them, ``spec<n>`` in order (``agents.react.execute_author_chain``'s own
        normalisation, so each reads back the version it was filed at); a brief the turn's drafts
        already restored (a later edit of it) is kept as restored."""
        from auto_research.agents.react import _as_brief_value, _unwritten_nulls
        from auto_research.schemas import ToolSpec

        n = 0
        for arguments, numbered in filed_chain_calls(rows, actor, turn):
            if numbered is not None:
                n = numbered - 1  # the ids the call filed under (its filing line), whatever came before
            links = arguments.get("links")
            for item in (list(links) if isinstance(links, list) else []):
                n += 1
                brief_id = f"spec{n}"
                if brief_id in self.briefs:
                    continue
                value, lost = _as_brief_value(ToolSpec.model_validate(_unwritten_nulls(item)))
                if value is None or lost:
                    raise RuntimeError(f"brief {brief_id} as filed does not read back: {lost}")
                self.briefs[brief_id] = BriefReport(id=brief_id, value=value)

    async def _restore_link(self, rows: Sequence[Mapping[str, Any]], actor: str, opened: Mapping[str, Any]) -> str:
        """Restore the link ``opened`` (its ``pipeline.link.open`` line's data, with its ``sequence``) as
        :meth:`restore` says; returns what the holder is told of it."""
        from auto_research.sandbox import merge_queue
        from auto_research.sandbox.merge_flow import Reopen, _read_persisted_base_ref

        name, brief_id = str(opened["group"]), str(opened["brief_id"])
        target = pipeline_target(self.lead)
        brief = self.briefs.get(brief_id)
        if brief is None:
            # Its brief cannot be filed again from the ledger: said, never dropped (review K8-5).
            return await self._unknown_brief(name, brief_id, target.name)
        spec = brief.value
        tool = spec.proposed_tool_name
        # The link's own lines: its group, from its open line on (a group name can recur, review K8-6).
        opened_at = int(opened.get("sequence") or 0)
        own = [r for r in rows if isinstance(r.get("data"), Mapping) and r["data"].get("group") == name
               and int(r.get("sequence") or 0) >= opened_at]
        state, sha, queued = _landing_state(own)
        counts = next((r["data"] for r in reversed(own) if r.get("event") == COUNTS_EVENT), {})
        base = (_read_persisted_base_ref(Path(self.worktree_base).parent, target.name, merge_queue.link_name(name))
                if self.worktree_base is not None else None)
        if base is None:  # no recorded base: the tip (its last submission then applies only if the tip held still)
            base = merge_queue.branch_tip(Path(target.root), target.authoring_branch)
        number = self.attempted.index(brief_id) + 1
        mark = self._opening_mark(rows, actor, int(opened.get("sequence") or 0))
        if state == "intent" and not merge_queue.on_branch(Path(target.root), target.authoring_branch, sha):
            state = "queued" if queued is not None else "open"
        if state != "intent" and self.worktree_base is not None:
            # A landing whose intent line was lost (flushed, never fsynced): its commit carries this run's
            # and this link's trailers (main's K8 ruling 12).
            # Searched only past the base the link's first session opened on (its ``coder.session_start``
            # line), else its first submission's: an earlier link of the same name landed before it.
            first = next((str(r["data"]["base"]) for r in own
                          if str(r.get("event") or "").endswith(("coder.session_start", "authoring.snapshot.saved"))
                          and r["data"].get("base")), None)
            found = merge_queue.landed_by_trailers(
                Path(target.root), target.authoring_branch, run=merge_queue.run_of(Path(self.worktree_base)),
                link=merge_queue.link_name(name), since=first) if first is not None else None
            if found is not None:
                state, sha = "intent", found
        outcome, text, session = "reopened", "", None
        pruned = self._left_patch(rows, name, opened_at)
        adopted = (f"Coding link {name} ('{tool}', brief {brief_id}) had landed {sha[:10]} on {target.name} "
                   f"when the run stopped; the restart recorded it, so '{tool}' is committed.") if sha else ""
        try:
            if state == "intent":
                # The commit on the authoring branch is the fact (main's K8 ruling 4): no layout check, and a
                # fault from here on still records it committed.
                try:
                    session = await self._open(spec, brief, name, reopen=Reopen(base_ref=sha), drive=False,
                                               number=number, mark=mark)
                    self._carry_counts(name, session, counts)
                    await session.adopt(sha)
                    text = await self._close_restored(name, adopted, sha)
                except Exception as exc:  # noqa: BLE001 — the commit stands; the fault is a note
                    if getattr(exc, "account_wide", False):
                        raise
                    text = await self._adopt_on_record(name, brief, sha, counts, queued,
                                                       f"{adopted} Recording it hit a fault ({type(exc).__name__}: "
                                                       f"{exc}); its environments were not built by this restart.")
                outcome = "adopted"
            else:
                self._restore_layout(opened)
                reopen = self._reopen_of(own, spec, base, link_dir=merge_queue.link_folder(
                    Path(self.worktree_base), target.name, merge_queue.link_name(name)) if self.worktree_base else None,
                    pruned=pruned)
                session = await self._open(spec, brief, name, reopen=reopen, drive=state != "queued",
                                           number=number, mark=mark)
                self._carry_counts(name, session, counts)
                if state == "queued":
                    landed, why = await self._land_again(session, queued)
                    if landed is not None:
                        outcome, text = "landed", await self._close_restored(
                            name, f"Coding link {name} ('{tool}', brief {brief_id}) had passed the CI pipeline "
                                  "and the co-lead's review and waited to land when the run stopped; at the "
                                  f"restart it landed as {landed[:10]}, so '{tool}' is committed.", landed)
                    else:
                        text = (f"Coding link {name} ('{tool}', brief {brief_id}) waited to land when the run "
                                f"stopped; at the restart it did not land: {why} The link is open again, "
                                f"{self._open_state(session)} Its address is {name}.")
                else:
                    text = (f"Coding link {name} ('{tool}', brief {brief_id}) is open again, "
                            f"{self._open_state(session)} Its address is {name}.")
                if pruned:
                    text += f" The work its coder did after its last submission is saved as a patch at {pruned}."
        except Exception as exc:  # noqa: BLE001 — a link that cannot be restored is a failed link, not a dead run
            from auto_research.agents.react import CodingProgramDoesNotStart

            if getattr(exc, "account_wide", False) or isinstance(exc, CodingProgramDoesNotStart):
                raise  # what hits every agent is a run incident, never one link's failure (review K8-1)
            if state == "intent":
                # The commit is on the authoring branch: a landed commit is never recorded failed (main's
                # ruling on re-review 3); what its record could not write is said.
                outcome = "adopted"
                if brief.id not in self.closed:
                    result = MergeFlowResult(tool_spec_id=getattr(spec, "id", None) or tool, status="committed",
                                             branch=target.authoring_branch, commit_sha=sha,
                                             reason="adopted at the restart")
                    self.outcome.authored.append(result)
                    self.outcome.committed += 1
                    self.closed.append(brief.id)
                    self.result_of[brief.id] = result
                text = text or f"{adopted} Recording it hit a fault ({type(exc).__name__}: {exc})."
            else:
                outcome = "failed"
                text = await self._fail_restored(name, brief, f"{type(exc).__name__}: {exc}")
        # The counters the session holds once opened: a landing at the restart may have charged a
        # submission (``_land_again``).
        held = counts if session is None else {c: getattr(session, c, 0) for c in COUNTERS}
        await self.lead._record(REOPEN_EVENT, level=3, summary=f"Coding link {name} restored: {outcome}",
                                data={"group": name, "brief_id": brief_id, "toolkit": target.name,
                                      "outcome": outcome, "sha": sha if outcome == "adopted" else None,
                                      **{c: int(held.get(c, 0) or 0) for c in COUNTERS}})
        return text

    def _carry_counts(self, name: str, session: Any, counts: Mapping[str, Any]) -> None:
        """A restored link's group marked reopened and its session given the counters its last counts
        line holds (the submissions spent come from the ledger, never from the link folder)."""
        group = self.groups.get(name)
        if group is not None:
            group.reopened = True
        for counter in COUNTERS:
            setattr(session, counter, int(counts.get(counter, 0) or 0))

    async def _adopt_on_record(self, name: str, brief: Any, sha: str, counts: Mapping[str, Any],
                               queued: Mapping[str, Any] | None, fact: str) -> str:
        """A landed commit whose session could not be rebuilt at the restart (main's K8 ruling 4): recorded
        committed from the ledger and git facts alone (its group closed if it opened, its brief locked by
        the commit, its result and link record written, its commit receipt minted once)."""
        from types import SimpleNamespace

        from auto_research.guard.receipts import mint_commit

        group = self.groups.pop(name, None)
        if group is not None:
            await self._close_session(group)
        if brief.id in self.closed:
            # Its close already ran before the fault (main's ruling on re-review 3): recorded once.
            return fact
        spec = brief.value
        brief.bound = False
        if brief.locked_by is None:
            brief.lock("commit")
        self._mint_brief(brief)
        target = pipeline_target(self.lead)
        # The version the co-lead reviewed (the link's last queue line) and the configured cap (main's
        # ruling on re-review 5).
        from auto_research.sandbox.merge_flow import _cap

        record = SimpleNamespace(tool_spec=spec, last_commit_sha=sha, branch=target.authoring_branch, brief=brief,
                                 reviewed_spec_sha=(queued or {}).get("brief_sha256") or brief.sha256,
                                 submits_used=int(counts.get("submits_used", 0) or 0),
                                 submit_cap=_cap("tool_author_submit_cap", 5),
                                 link_tags={"brief_id": brief.id, "group": name},
                                 last_gate=None, last_review=None, start_failed=None)
        result = MergeFlowResult(tool_spec_id=getattr(spec, "id", None) or spec.proposed_tool_name, status="committed",
                                 branch=target.authoring_branch, commit_sha=sha, reason="adopted at the restart")
        self.outcome.authored.append(result)
        self.outcome.committed += 1
        self.closed.append(brief.id)
        self.result_of[brief.id] = result
        reloaded = await self._reload_holder()
        text = fact + (f" {reloaded}" if reloaded else "")
        scope = self.provider.scope() if self.provider is not None and hasattr(self.provider, "scope") else None
        if scope is not None and not _commit_minted(scope, sha):
            text = mint_commit(scope, record, None, ToolOutcome(text=text)).text
        await self._record_link(Group(name=name, number=self.attempted.index(brief.id) + 1 if brief.id in self.attempted
                                      else 0, session=record, spec=spec, brief=brief), result, fact)
        await self.lead._record(
            "analyst.tool.authored", level=5, summary=f"Tool authoring committed: {spec.proposed_tool_name}",
            data={"result": result.model_dump(mode="json"), "brief_id": brief.id, "group": name, "restored": True},
        )
        return text

    async def _unknown_brief(self, name: str, brief_id: str, toolkit: str) -> str:
        """A link the run stopped in whose brief the ledger cannot give back: recorded as a failed link
        (its credit stays spent) and named to the holder."""
        result = MergeFlowResult(tool_spec_id=brief_id, status="failed",
                                 reason="the link could not be restored at the restart: its brief is not on the record")
        self.outcome.authored.append(result)
        self.closed.append(brief_id)
        self.result_of[brief_id] = result
        await self.lead._record("analyst.tool.authored", level=5, summary=f"Tool authoring failed: brief {brief_id}",
                                data={"result": result.model_dump(mode="json"), "brief_id": brief_id, "group": name,
                                      "restored": True})
        await self.lead._record(REOPEN_EVENT, level=3, summary=f"Coding link {name} restored: failed",
                                data={"group": name, "brief_id": brief_id, "toolkit": toolkit, "outcome": "failed",
                                      "sha": None, **{c: 0 for c in COUNTERS}})
        return (f"Coding link {name} (brief {brief_id}) could not be restored at the restart: its brief is not on "
                "the record. It is recorded as a failed link.")

    def _open_state(self, session: Any) -> str:
        """How a link reopened at a resume stands, for the holder: its tree, its submissions, its coder."""
        entry = getattr(session, "restored_submission", None) or {}
        if entry.get("unapplied"):
            tree = (f"its tree at its base; its last submission ({entry.get('index')}) no longer applies there "
                    f"and is saved at {entry['unapplied']} for its coder")
        elif entry:
            tree = f"its tree holding its last submission ({entry.get('index')})"
        else:
            tree = "its tree at its base (it had no submission)"
        used, cap = self._submissions_spent(session)
        working = ("its coder starts again on that tree" if getattr(session, "drive_status", "") == "working"
                   else "its coder idle until you message it")
        return (f"with {tree}, {working}, no new author credit spent; review submissions used: {used} of "
                f"{cap}.")

    @staticmethod
    def _left_patch(rows: Sequence[Mapping[str, Any]], name: str, opened_at: int) -> str | None:
        """The newest patch saved of the link's tree since it opened (main's K8 ruling 13; re-review 2):
        the launch's prune of a crashed run's tree (``pipeline.session.pruned`` naming the link's
        branch) or a stop's cleanup (the link's own ``coder.tree_reset``), or ``None``."""
        from auto_research.sandbox.merge_queue import link_name

        suffix = "/" + link_name(name)
        for row in reversed(rows):
            if int(row.get("sequence") or 0) < opened_at:
                break
            data = row.get("data") or {}
            if not isinstance(data, Mapping) or not data.get("patch"):
                continue
            if row.get("event") == "pipeline.session.pruned" and str(data.get("branch") or "").endswith(suffix):
                return str(data["patch"])
            if str(row.get("event") or "").endswith("coder.tree_reset") and data.get("group") == name:
                return str(data["patch"])
        return None

    @staticmethod
    def _reopen_of(own: Sequence[Mapping[str, Any]], spec: Any, base: str, *, link_dir: Any,
                   pruned: str | None = None) -> Any:
        """The ``merge_flow.Reopen`` of a link from its ledger lines ``own``: its recorded base, the
        snapshot its last ``authoring.snapshot.saved`` line names in its link folder, and what its last
        CI pipeline and co-lead verdict after that said (the ledger's, never ``state.json``'s)."""
        from auto_research.sandbox.merge_flow import Reopen, _submissions_dir

        saved = next((r for r in reversed(own) if r.get("event", "").endswith("authoring.snapshot.saved")), None)
        patch, entry = None, None
        if saved is not None and link_dir is not None:
            index = int(saved["data"].get("index") or 0)
            # The tree reopens at the base the snapshot was taken at (main's ruling on re-review 1): a
            # base the coder's refresh (row K7) or a landing moved since is rebased by them again.
            base = str(saved["data"].get("base") or base)
            patch = Path(_submissions_dir(Path(link_dir), spec.proposed_tool_name)) / f"submit_{index:02d}.patch"
            after = [r for r in own if int(r.get("sequence") or 0) > int(saved.get("sequence") or 0)]
            gate = next((r["data"] for r in reversed(after) if r.get("event", "").endswith("gate.result")), None)
            review = next((r["data"] for r in reversed(after) if r.get("event", "").endswith("review.result")), None)
            entry = {"index": index, "gate_passed": None if gate is None else bool(gate.get("passed")),
                     "review_approved": None if review is None else bool(review.get("approved")),
                     "review_issues": list((review or {}).get("issues") or [])}
            if not patch.is_file():
                patch, entry = None, None
        if pruned:
            entry = {**(entry or {"index": None}), "pruned": pruned}
        return Reopen(base_ref=base, patch=patch, entry=entry)

    def _restore_layout(self, opened: Mapping[str, Any]) -> None:
        """The coder and co-lead members the link opened with (its ``pipeline.link.open`` line; main's
        K8 ruling), checked again by vendor; a chain given an injected author or co-lead keeps them."""
        if self.coder is not None or self.colead is not None or self.allow_correlated_review:
            return
        refused = self.choose_layout(opened.get("coder") or None, opened.get("colead") or None)
        if refused is not None:
            raise RuntimeError(refused)

    def _opening_mark(self, rows: Sequence[Mapping[str, Any]], actor: str, sequence: int) -> int:
        """Where the call that opened a link (the holder's last chain-driving call before the link's
        open line at ``sequence``) is answered in the rebuilt conversation; when a compaction ran with
        the link open (its answer gone), the last compaction record, as the live re-anchor does
        (:meth:`rebase`); else 0, where no cut applies (``compact_coding_span``)."""
        call = None
        for row in rows:
            if int(row.get("sequence") or 0) >= sequence:
                break
            data = row.get("data") or {}
            if (row.get("actor") == actor and str(row.get("event") or "").endswith(".tool_call")
                    and data.get("tool") in CHAIN_DRIVING_TOOLS):
                call = data.get("tool_call_id")
        from auto_research.harness.context import is_compaction_message

        for index, message in enumerate(self.messages):
            if isinstance(message, ToolResultMessage) and any(p.tool_call_id == call for p in message.results):
                return index
        return max((i for i, m in enumerate(self.messages) if is_compaction_message(m)), default=0)

    async def _land_again(self, session: Any, queued: Mapping[str, Any]) -> tuple[str | None, str]:
        """Land a link that waited in the merge queue when the run stopped (``queued``: its queue line's
        data): the CI pipeline runs again on its restored tree (``gate_stage``: a passing infrastructure
        failure is run again in place); the co-lead's recorded verdict is carried
        only when that tree's changeset is the one it approved (its manifest hash and brief version);
        then the landing goes through the queue as any landing does. ``(sha, "")`` once landed, else
        ``(None, why)``, the link left open."""
        from auto_research.sandbox.merge_queue import LandingReturned, manifest_sha256
        from auto_research.schemas import ToolReviewVerdict

        verdict = queued.get("verdict")
        if not isinstance(verdict, Mapping) or not verdict.get("approved"):
            return None, "its queue line holds no approving verdict."
        gate = await session.gate_stage()  # a passing infrastructure failure is run again in place
        if not gate.passed and gate.infrastructure:
            from auto_research.sandbox.merge_flow import infrastructure_cause

            return None, ("the CI pipeline could not judge its restored tree ("
                          f"{infrastructure_cause(gate) or gate.reason or 'its infrastructure'}"
                          + ("; likely to recur until a human acts" if gate.infrastructure == "recurring"
                             else ", on every attempt")
                          + "), a cause outside the change; nothing landed and this submission is not "
                          "counted; submit it for review again.")
        if not gate.passed:
            return None, f"the CI pipeline does not pass on its restored tree ({gate.reason or 'see its jobs'})."
        if manifest_sha256(gate.manifest) != queued.get("manifest_sha256"):
            return None, "its restored tree is not the changeset the co-lead approved; submit it for review again."
        brief = getattr(session, "brief", None)
        if brief is not None and queued.get("brief_sha256") and brief.sha256 != queued["brief_sha256"]:
            return None, "its brief is not the version the co-lead reviewed; submit it for review again."
        review = ToolReviewVerdict.model_validate(verdict)
        session.last_review = review
        session._reviewed_manifest = gate.manifest
        session.reviewed_patch_id = queued.get("patch_id")
        session.reviewed_by = queued.get("member")
        session.reviewed_spec_sha = queued.get("brief_sha256") or (brief.sha256 if brief is not None else None)
        # The submission the run stopped in is charged now that it lands (a landing given back refunds it,
        # ``AuthoringSession._returned``, except a spent or recurring gate or review stage, which counts it),
        # so its refund never undercounts (review K8-3).
        charged = session.submits_used = int(getattr(session, "submits_used", 0) or 0) + 1
        try:
            sha = await session.commit(review.commit_summary.strip() or session.tool_spec.proposed_tool_name)
        except LandingReturned as exc:
            if session.submits_used == charged:  # a counted give-back: the charge stands for the next resume
                await record_counts(session)
            return None, f"{exc}."
        except (RuntimeError, OSError) as exc:
            if getattr(exc, "account_wide", False):
                raise
            session.submits_used -= 1  # nothing landed and nothing gave it back: not charged
            return None, f"the landing failed ({exc}); submit it for review again."
        return sha, ""

    async def _close_restored(self, name: str, fact: str, sha: str) -> str:
        """Close the restored group ``name`` whose commit ``sha`` stands (adopted or landed again at the
        restart): its result and record written by code alone (no fork of the holder's conversation:
        the facts are the whole of it), its commit receipt minted once (``guard.receipts.mint_commit``),
        its session closed. Returns what the holder is told, the receipt first."""
        from auto_research.guard.receipts import mint_commit

        group = self.groups[name]
        session, spec, brief = group.session, group.spec, group.brief
        if brief is not None:
            brief.bound = False
            if brief.locked_by is None:
                brief.lock("commit")
            self._mint_brief(brief)
        result = authoring_result(session, spec)
        self.outcome.authored.append(result)
        self.outcome.committed += 1
        if brief is not None:
            self.closed.append(brief.id)
            self.result_of[brief.id] = result
        # A holder that runs the target reads the landed tool in this turn (row K7's reload).
        reloaded = await self._reload_holder()
        text = fact + (getattr(session, "env_note", "") or "") + (f" {reloaded}" if reloaded else "")
        scope = self.provider.scope() if self.provider is not None and hasattr(self.provider, "scope") else None
        if scope is not None and not _commit_minted(scope, sha):
            text = mint_commit(scope, session, None, ToolOutcome(text=text)).text
        await self._record_link(group, result, fact)
        await self.lead._record(
            "analyst.tool.authored", level=5, summary=f"Tool authoring committed: {spec.proposed_tool_name}",
            data={"result": result.model_dump(mode="json"), "brief_id": getattr(brief, "id", None),
                  "group": name, "restored": True},
        )
        del self.groups[name]
        await self._close_session(group)
        return text

    async def _close_session(self, group: Group) -> None:
        """Close a restored group's session and release it; a close that raises is recorded and handed
        to the run's teardown (``unclosed_sessions``), as :meth:`_close_current` does."""
        session = group.session
        try:
            await session.aclose()
        except Exception as exc:  # noqa: BLE001 — a session that will not close is a result, not a crash
            control = self.lead.run_control
            if control is not None:
                control.unclosed_sessions.append(session)
            await self.lead._record("analyst.tool.close_failed", level=2,
                                    summary=f"Closing the coding session {group.name} failed",
                                    data={"error": repr(exc), "group": group.name})
        # A close a cancel cut stays registered (D8): the run's teardown closes it again.
        await self._end_colead(group.name, "its link closed")
        self._release(group, session)

    async def _fail_restored(self, name: str, brief: Any, why: str) -> str:
        """A link the restart could not restore: closed as a failed link (its credit stays spent), what
        the holder is told."""
        group = self.groups.pop(name, None)
        if group is not None:
            await self._close_session(group)
        await self._end_colead(name, "its link closed")  # one opened before the restore failed (review C1 F6)
        spec = brief.value
        brief.bound = False
        if brief.locked_by is None:
            brief.lock("link_end")
        self._mint_brief(brief)
        result = MergeFlowResult(tool_spec_id=getattr(spec, "id", None) or spec.proposed_tool_name,
                                 status="failed", reason=f"the link could not be restored at the restart: {why}")
        self.outcome.authored.append(result)
        self.closed.append(brief.id)
        self.result_of[brief.id] = result
        await self.lead._record(
            "analyst.tool.authored", level=5, summary=f"Tool authoring failed: {spec.proposed_tool_name}",
            data={"result": result.model_dump(mode="json"), "brief_id": brief.id, "group": name, "restored": True},
        )
        return (f"Coding link {name} ('{spec.proposed_tool_name}', brief {brief.id}) could not be restored at the "
                f"restart ({why}); it is recorded as a failed link.")

    # ── a holder its parent stopped: its pipeline stops as one node (row S4) ──────────────────

    async def _close_stopped(self, by: str) -> None:
        """The holder was stopped by ``by`` (``units.spawn.Spawner.stop``; plan tmp_plan_subtree_stop.md
        §2.5): its pipeline stops as one node, no model called. Each open link closes, oldest first,
        reconciled by the authoring branch (:meth:`_landed`): one whose commit is on the branch (its
        landing cut by the stop, which the merge queue waits for, or landed before its close ran) closes
        committed, its ``commit`` receipt minted once (:meth:`_close_landed`); one whose coding program
        never started closes ``start_failed``, its credit given back (:meth:`_close_current`); every other
        closes ``stopped``, its coder disconnected, its tree reset with its work saved as a patch, its
        credit spent (:meth:`_close_unlanded`). Each group's ``unit.end`` "stopped by <by>" follows its close
        (its ``unit.stop`` came at the stop's mark). The links filed and never opened close unopened
        (stranded). :data:`CHAIN_STOPPED` records it; a landed tool is announced as any chain's is."""
        # A link whose close the stop cut (its group already gone, its session not closed): closed again.
        for name, (group, _session) in list(self._closing.items()):
            await self._close_session(group)
            self._closing.pop(name, None)
        closed: list[str] = []
        raised: BaseException | None = None
        for group in list(self.groups.values()):
            try:
                await self._end_colead(group.name, f"stopped by {by}")  # its co-lead first: leaf to root
                if getattr(group.session, "start_failed", None) is not None:
                    # Its coding program never started: closed start_failed, its credit given back, as
                    # every start failure is (main's ruling; the credit rule covers programs that ran).
                    await self._close_current(group)
                elif (sha := self._landed(group)) is not None:
                    await self._close_landed(group, sha, by)
                else:
                    await self._close_unlanded(group, by)
            except Exception as exc:  # noqa: BLE001 — one link's fault never leaves the others open
                if getattr(exc, "account_wide", False) and raised is None:
                    raised = exc
                await self.lead._record("analyst.tool.close_failed", level=2,
                                        summary=f"Closing the stopped coding link {group.name} failed",
                                        data={"error": repr(exc), "group": group.name})
            finally:
                self.groups.pop(group.name, None)
                await self._end_group(group.name, by)
            closed.append(group.name)
        # Every commit of the turn holds its receipt, minted once: a stop can cut the call that would
        # have minted it (``guard.receipts.guard_commit`` after ``submit_for_review`` returns).
        from auto_research.guard.receipts import mint_commit

        scope = self.provider.scope() if self.provider is not None and hasattr(self.provider, "scope") else None
        for sha, session in self._committed.items():
            if scope is not None and not _commit_minted(scope, sha):
                mint_commit(scope, session, None, ToolOutcome(text=""))
        unopened = list(self.queue)
        self._strand_queue()
        self.queue.clear()
        await self.lead._record(
            CHAIN_STOPPED, level=3, summary=f"{self._holder()}'s coding pipeline stopped by {by}",
            data={"holder": self._holder(), "by": by, "groups": closed, "unopened": unopened,
                  "committed": [self.result_of[b].commit_sha for b in self.closed
                                if getattr(self.result_of.get(b), "status", None) == "committed"]})
        await self.announce()
        if raised is not None:
            raise raised

    def _landed(self, group: Group) -> str | None:
        """The commit of ``group``'s link on the authoring branch, or ``None``: the session's own (it
        landed, its close not yet run), else the one its landing's intent line names (row K8's reading,
        :func:`_landing_state`) when the branch holds it."""
        from auto_research.sandbox.merge_queue import on_branch

        sha = getattr(group.session, "last_commit_sha", None)
        if sha is not None:
            return str(sha)
        if self.toolkit_root is None or self.direct_branch is None:
            return None
        try:
            rows = self.lead._ledger_rows()
        except Exception:  # noqa: BLE001 — no ledger to read: no landing is on record
            return None
        opened = max((int(r.get("sequence") or 0) for r in rows if r.get("event") == LINK_OPEN
                      and (r.get("data") or {}).get("group") == group.name), default=None)
        if opened is None:
            return None
        own = [r for r in rows if isinstance(r.get("data"), Mapping) and r["data"].get("group") == group.name
               and int(r.get("sequence") or 0) >= opened]
        state, sha, _queued = _landing_state(own)
        if state == "intent" and sha and on_branch(Path(self.toolkit_root), self.direct_branch, sha):
            return sha
        return None

    async def _close_landed(self, group: Group, sha: str, by: str) -> None:
        """Close ``group``, whose commit ``sha`` is on the authoring branch, committed: the commit tail its
        landing did not finish (``AuthoringSession.adopt``: base, brief lock, environments), its result and
        record, its ``commit`` receipt minted once, its session closed. The holder's view is not moved."""
        session, spec, brief = group.session, group.spec, group.brief
        tool = spec.proposed_tool_name
        fact = (f"Coding link {group.name} ('{tool}', brief {getattr(brief, 'id', '?')}) had landed {sha[:10]} on "
                f"{self._target_name()} when {by} stopped {self._holder()}; it is recorded committed.")
        if getattr(session, "last_commit_sha", None) is None:
            try:
                await session.adopt(sha)
            except Exception as exc:  # noqa: BLE001 — the commit stands; the fault is a note
                if getattr(exc, "account_wide", False):
                    raise
                fact += f" Recording it hit a fault ({type(exc).__name__}: {exc}); its environments were not built."
        if brief is not None:
            brief.bound = False
            if brief.locked_by is None:
                brief.lock("commit")
            self._mint_brief(brief)
        result = (authoring_result(session, spec) if getattr(session, "last_commit_sha", None) == sha else
                  MergeFlowResult(tool_spec_id=getattr(spec, "id", None) or tool, status="committed",
                                  branch=self.direct_branch, commit_sha=sha, reason=f"landed before {by}'s stop"))
        self._closed_result(group, result)
        if getattr(session, "last_commit_sha", None) == sha:
            self._committed[sha] = session  # its receipt minted with the turn's others (_close_stopped)
        else:
            from types import SimpleNamespace

            from auto_research.guard.receipts import mint_commit

            # The commit tail never set the session's SHA: the receipt from the facts, as at a resume.
            record = SimpleNamespace(tool_spec=spec, last_commit_sha=sha, branch=self.direct_branch, brief=brief,
                                     reviewed_spec_sha=getattr(session, "reviewed_spec_sha", None),
                                     submits_used=getattr(session, "submits_used", None),
                                     submit_cap=getattr(session, "submit_cap", None))
            scope = self.provider.scope() if self.provider is not None and hasattr(self.provider, "scope") else None
            if scope is not None and not _commit_minted(scope, sha):
                mint_commit(scope, record, None, ToolOutcome(text=fact))
        await self._record_link(group, result, fact)
        await self._authored(group, result, by)
        await self._close_session(group)

    async def _close_unlanded(self, group: Group, by: str) -> None:
        """Close ``group``'s link ``stopped``, uncommitted: its brief locked, its result and record
        (status ``stopped``), its session closed (coder disconnected, tree reset, its work saved as a
        patch); its credit stays spent (Q6)."""
        session, spec, brief = group.session, group.spec, group.brief
        tool = spec.proposed_tool_name
        if brief is not None:
            brief.bound = False
            brief.lock("link_end")
            self._mint_brief(brief)
        result = MergeFlowResult(tool_spec_id=getattr(getattr(session, "tool_spec", None), "id", None) or tool,
                                 status="failed", branch=getattr(session, "branch", None),
                                 gate_report=getattr(session, "last_gate", None),
                                 review=getattr(session, "last_review", None),
                                 reason=f"stopped by {by} before it committed")
        self._closed_result(group, result)
        fact = (f"Coding link {group.name} ('{tool}', brief {getattr(brief, 'id', '?')}) closed uncommitted: {by} "
                f"stopped {self._holder()}; its author credit stays spent.")
        await self._record_link(group, result, fact, status="stopped")
        await self._authored(group, result, by)
        await self._close_session(group)
        if brief is not None:
            self.patches[brief.id] = (getattr(session, "reset_patch", None),
                                      bool(getattr(session, "reset_failed", False)))

    def _closed_result(self, group: Group, result: Any) -> None:
        """``result`` is ``group``'s link's: on the turn's outcome and under its brief."""
        self.outcome.authored.append(result)
        self.outcome.committed += result.status == "committed"
        if group.brief is not None:
            self.closed.append(group.brief.id)
            self.result_of[group.brief.id] = result

    async def _authored(self, group: Group, result: Any, by: str) -> None:
        """The stopped link's close line (``analyst.tool.authored`` naming its brief: a resume reads the
        link closed, :func:`stopped_links`), naming the stop."""
        await self.lead._record(
            "analyst.tool.authored", level=5,
            summary=f"Tool authoring {result.status}: {group.spec.proposed_tool_name}",
            data={"result": result.model_dump(mode="json"), "brief_id": getattr(group.brief, "id", None),
                  "group": group.name, "stopped": by})

    async def _end_group(self, name: str, by: str) -> None:
        """The group's ``unit.end`` "stopped by <by>" (its holder's comes after it: leaf to root)."""
        await self._end_colead(name, f"stopped by {by}")  # its co-lead first: leaf to root
        monitor = getattr(self.lead, "monitor", None)
        if monitor is not None:
            reason = f"stopped by {by}"
            await monitor.record("run", "unit.end", level=3, actor=name, summary=f"{name} ended: {reason}",
                                 data={"instance": name, "reason": reason})

    async def close(self) -> None:
        """Release whatever is still open when the turn ends, however it ended.

        A link closed in the loop's last batch is not cut: the turn is over (a filed batch must
        stay as the validator accepted it), and the next turn's opening transcript bounds it.

        A holder its parent stopped (``stopped_by``, row S4) stops its pipeline as one node
        (:meth:`_close_stopped`). When the run is being stopped (or a channel failure ends it), an open
        group is left to the stop's cleanup (ruling D8): it resets the branch after the sandboxes are
        killed, in order, and no model is called on the way out (the link's summary would call one).
        """
        stopped = getattr(self.lead, "stopped_by", None)
        if stopped is not None and (self.groups or self.queue or self._closing or self._committed):
            # In a task of its own, shielded: a second cancel (the run's /stop, the run's end reaching a
            # close that outlived the stop's wait) leaves no link, receipt or session half closed.
            work = asyncio.ensure_future(self._close_stopped(stopped))
            try:
                await asyncio.shield(work)
            finally:
                self.pending_cuts = []
                if getattr(self.lead, "_segment_cut", None) == self.apply_cut:
                    self.lead._segment_cut = None
            return
        if self.groups and _run_ending(self.lead.run_control):
            # Each open link's record says it ended with the run (B5c), so a resume never reads it
            # as open; no model is called on the way out.
            for group in list(self.groups.values()):
                tags = dict(getattr(group.session, "link_tags", None) or {})
                used, cap = self._submissions_spent(group.session)
                await self.lead._record(
                    "analyst.tool.link_record", level=5,
                    summary=f"Coding link {tags.get('link', '?')} ended with the run: "
                            f"{getattr(group.spec, 'proposed_tool_name', '?')}",
                    data={"link": tags.get("link", group.number), "group": group.name,
                          "brief_id": tags.get("brief_id"),
                          "tool": getattr(group.spec, "proposed_tool_name", None), "status": "stopped",
                          "reason": "the run was stopped while the link was open; its work is saved "
                                    "and the link is restored at the resume",
                          "submissions_used": used, "submission_cap": cap},
                )
                if group.brief is not None:
                    group.brief.bound = False
            self.groups.clear()
            self.pending_cuts = []
            return
        while self.groups:
            await self._close_current(self.group)
        # The turn closes its chain: a landing it holds is told to the units that see the toolkit.
        await self.announce()
        self.pending_cuts = []
        if getattr(self.lead, "_segment_cut", None) == self.apply_cut:
            self.lead._segment_cut = None


@dataclass
class TurnChainOutcome:
    """What a chain did in a turn :meth:`Pipeline.open_turn` held (row K6): the links it closed, in
    order, how many committed, and the toolkit's credits left."""

    authored: list = field(default_factory=list)
    committed: int = 0
    author_budget: int = 0


# ── the pipeline object on the unit ──────────────────────────────────────────────────────────


class Pipeline:
    """Kind B for one holder instance (rows K4, K5): built by ``units.wiring.wire_unit`` for a unit
    whose definition names ``grant.author_tools``. ``chain`` is the holder's turn's :class:`Chain`
    while one runs (:meth:`begin`, :meth:`end`), else ``None``; its open groups are the pipeline's.
    Its target is the definition's grant, read at each link (:func:`pipeline_target`); ``queue`` the
    target's :class:`ToolkitQueue` (the run's, shared by every holder on it; one of its own for a
    holder built outside a run's wiring); ``run`` the run's instance table (``units.run.Run``), where
    each group is recorded, or ``None``."""

    def __init__(self, unit: Any, *, queue: ToolkitQueue | None = None, run: Any = None,
                 worktree_base: Any = None) -> None:
        self.unit = unit
        self.chain: Chain | None = None
        self.run = run
        self._queue = queue
        #: Where the holder's coding sessions keep their worktrees: the run's ``authoring/`` folder
        #: (``units.wiring.wire_unit``), read by a turn the pipeline opens itself (:meth:`open_turn`).
        self.worktree_base = worktree_base

    @property
    def target(self) -> Any:
        return pipeline_target(self.unit)

    @property
    def queue(self) -> ToolkitQueue:
        """The target toolkit's queue (its credit pool, open sessions and landing lock)."""
        if self._queue is None:
            self._queue = default_queue(str(getattr(self.unit.definition, "author_toolkit", "") or ""))
        return self._queue

    @queue.setter
    def queue(self, value: ToolkitQueue) -> None:
        self._queue = value

    @property
    def groups(self) -> dict[str, Group]:
        """The open groups, by instance name."""
        return self.chain.groups if self.chain is not None else {}

    def declared(self) -> bool:
        """Whether the pipeline's tools (and the ``coder`` address) are declared this turn."""
        return self.chain is not None and self.chain.authoring_enabled

    def session(self) -> Any:
        """The earliest-opened group's coding session (the only one, when one is open), or ``None``."""
        return self.chain.session if self.chain is not None else None

    def sessions(self) -> dict[str, Any]:
        """Every open group's coding session, by its address (the group's name)."""
        return {name: group.session for name, group in self.groups.items()}

    def pick(self, address: str | None) -> tuple[Any, str | None]:
        """The open session ``address`` names (a group's name, or ``coder`` / none while one group is
        open), as ``(session, None)``; else ``(None, why)``."""
        sessions = self.sessions()
        if address and address != "coder":
            if address in sessions:
                return sessions[address], None
            return None, (f"No open coding session is named {address}. Open now: "
                          + (", ".join(sessions) or "none") + ".")
        if len(sessions) > 1:
            return None, ("Several coding sessions are open; name the one you mean as coder: "
                          + ", ".join(sessions) + ".")
        if not sessions:
            return None, self.no_session_text()
        return next(iter(sessions.values())), None

    def begin(self, *, enabled: bool, **chain: Any) -> Chain:
        """Open the turn's chain (``chain``: :class:`Chain`'s fields): it advances on a tool result,
        drawing credits from the toolkit's queue."""
        opened = Chain(lead=self.unit, authoring_enabled=enabled, pool=self.queue, run=self.run, **chain)
        opened.advance_chain = opened.advance
        self.chain = opened
        return opened

    def end(self) -> None:
        """The turn is over: its chain is released (closed by the caller first)."""
        self.chain = None

    def open_turn(self, source: Any, report: Any, messages: list) -> Chain:
        """Hold the pipeline for a turn of any holder (row K6; CLAUDE.md §9.7 Kind B: every turn of a holder
        declares the pipeline's tools for the whole turn) that its role did not open itself (the
        lead's cycle opens its own, with the debate's links): a chain begun on ``messages`` (the
        turn's own list, so a closed link's cut edits the live conversation), its links built from
        the target alone (its checkout, its authoring branch, the run's ``authoring/`` folder,
        :attr:`worktree_base`) and the holder's human channel; the pipeline's tools added to
        ``source`` (whose ``pipeline`` the channel's ``coder`` address reads); the chain's briefs the
        ``report`` workspace's (a tool brief is a brief of the turn: judged, locked and minted with
        it). Returns the chain; :meth:`close_turn` ends it."""
        from auto_research.agents.react import _brief_viewable

        target = self.target
        chain = self.begin(
            enabled=True, provider=source, outcome=TurnChainOutcome(author_budget=self.queue.left()),
            messages=messages, toolkit_root=target.root, worktree_base=self.worktree_base,
            direct_branch=target.authoring_branch,
            human_handler=getattr(self.unit, "human_handler", None))
        chain.records = getattr(self.unit, "store_records", None)
        declared = getattr(source, "pipeline", None) is self or bool(
            {d.get("name") for d in source.tool_definitions()} & set(PIPELINE_TOOLS))
        if not declared:
            # Declared once: a kept turn's source (or one built with them) already holds them.
            source.extra_tools = [*getattr(source, "extra_tools", ()), *self.extra_tools(True)]
            source.pipeline = self
        briefs = getattr(report, "briefs", None)
        if isinstance(briefs, dict):
            chain.briefs = briefs
            chain.brief_viewable = _brief_viewable(report)
        return chain

    async def close_turn(self) -> None:
        """The turn :meth:`open_turn` held is over, however it ended: every group still open closes
        (``Chain.close``), then the chain is released."""
        try:
            if self.chain is not None:
                await self.chain.close()
        finally:
            self.end()

    @staticmethod
    async def close_stopped(rows: Sequence[Mapping[str, Any]], by: str, *, holder: str, monitor: Any,
                            run_id: str, source: str | None = None) -> list[str]:
        """A stopped holder's links the run's ledger ``rows`` show open (:func:`open_links`), closed at a
        resume as a live stop closes them (row S5; :meth:`Chain._close_stopped`), from the ledger and git
        alone: the holder is never wired again (main's ruling Q2), so no coder starts and no line names
        the holder as its actor (each is ``by``'s, completing its stop). The run's launch already reset
        each dead link's tree and saved its work as a patch (``pipeline.session.pruned``). Each link is
        reconciled by its landing (K8's reading, :func:`_landing_state`; else its commit's trailers):
        **committed** when the authoring branch holds its commit (its ``commit`` receipt minted once under
        ``source``, the holder's receipt source; its environments built from its diff as K8's adoption builds
        them, ``sandbox.merge_flow.build_commit_environments``); else **stopped**,
        uncommitted, its credit spent. Each writes its link record (``analyst.tool.link_record``) and
        close line (``analyst.tool.authored``, naming ``stopped``), then the group's ``unit.end``
        "stopped by <by>" (before its holder's: leaf to root); a landed tool is announced
        (:data:`CHAIN_NOTICE`). Returns the groups closed."""
        from types import SimpleNamespace

        from auto_research.guard.receipts import mint_commit
        from auto_research.monitor.events import read_rows
        from auto_research.provenance import ReceiptStore
        from auto_research.sandbox import merge_queue
        from auto_research.sandbox.merge_flow import build_commit_environments
        from auto_research.sandbox.workspace import run_dir
        from auto_research.toolkit_contract import toolkit_named

        async def record(event: str, actor: str, summary: str, data: Mapping[str, Any]) -> None:
            if monitor is not None:
                await monitor.record("run", event, level=5 if event != "unit.end" else 3, actor=actor,
                                     summary=summary, data=dict(data))

        # The launch's prune of the dead links' trees (``pipeline.session.pruned``) came after ``rows``
        # were read: their patches are read from the ledger as it is now.
        path = getattr(monitor, "jsonl_path", None)
        now = list(read_rows(path)) if path is not None and Path(path).exists() else list(rows)
        closed: list[str] = []
        landed: list[str] = []
        for opened in open_links(rows, holder):
            name, toolkit = str(opened["group"]), str(opened.get("toolkit") or "")
            at = int(opened.get("sequence") or 0)
            own = [r for r in rows if isinstance(r.get("data"), Mapping) and r["data"].get("group") == name
                   and int(r.get("sequence") or 0) >= at]
            tool = next((str(r["data"]["tool"]) for r in own if r["data"].get("tool") and str(r.get("event") or "")
                         .endswith(("coder.session_start", "analyst.tool.link_record"))),
                        str(opened.get("brief_id") or name))
            used = next((int(r["data"].get("submits_used") or 0) for r in reversed(own)
                         if r.get("event") == COUNTS_EVENT), 0)
            sha = None
            try:
                target = toolkit_named(toolkit)
                state, found, _queued = _landing_state(own)
                root, branch = Path(target.root), target.authoring_branch
                if state == "intent" and found and merge_queue.on_branch(root, branch, found):
                    sha = found
                else:
                    first = next((str(r["data"]["base"]) for r in own if str(r.get("event") or "").endswith(
                        ("coder.session_start", "authoring.snapshot.saved")) and r["data"].get("base")), None)
                    if first is not None:
                        sha = merge_queue.landed_by_trailers(root, branch, run=run_id,
                                                             link=merge_queue.link_name(name), since=first)
            except Exception:  # noqa: BLE001 — no toolkit or branch to read: no landing is on record
                target, sha = None, None
            patch = Chain._left_patch(now, name, at)
            if sha is not None:
                status, reason = "committed", f"landed before {by}'s stop"
                fact = (f"Coding link {name} ('{tool}', brief {opened.get('brief_id')}) had landed {sha[:10]} on "
                        f"{toolkit} when {by} stopped {holder}; recorded committed at the restart.")
                # Its environments built from its diff, as K8's adoption builds them (AuthoringSession.adopt).
                try:
                    manifest = await asyncio.to_thread(merge_queue.commit_manifest, Path(target.root), sha)
                    fact += await build_commit_environments(Path(target.root), manifest, target, monitor=monitor,
                                                            commit_sha=sha)
                except Exception as exc:  # noqa: BLE001 — the commit stands; the fault is a note
                    fact += f" Its environments were not built ({type(exc).__name__}: {exc})."
                result = MergeFlowResult(tool_spec_id=tool, status="committed",
                                         branch=getattr(target, "authoring_branch", None), commit_sha=sha,
                                         reason=reason)
                store = ReceiptStore.for_run(run_dir(run_id))
                scope = SimpleNamespace(store=store, source=source or holder, minting=True)
                if not _commit_minted(scope, sha):
                    mint_commit(scope, SimpleNamespace(
                        tool_spec=SimpleNamespace(proposed_tool_name=tool), last_commit_sha=sha,
                        branch=result.branch, brief=None, submits_used=used, submit_cap=None),
                        None, ToolOutcome(text=fact))
                landed.append(tool)
            else:
                status, reason = "stopped", f"stopped by {by}"
                fact = (f"Coding link {name} ('{tool}', brief {opened.get('brief_id')}) closed uncommitted: {by} "
                        f"stopped {holder}; its author credit stays spent"
                        + (f"; its work is saved as a patch at {patch}." if patch else "."))
                result = MergeFlowResult(tool_spec_id=tool, status="failed", reason=f"{reason} before it committed")
            await record("analyst.tool.link_record", by, f"Coding link {name} closed: {tool} {status}",
                         {"link": opened.get("link"), "group": name, "brief_id": opened.get("brief_id"),
                          "tool": tool, "status": status, "reason": reason, "commit_sha": sha,
                          "submissions_used": used, "holder": holder, "fact": fact, "resumed": True})
            await record("analyst.tool.authored", by, f"Tool authoring {result.status}: {tool}",
                         {"result": result.model_dump(mode="json"), "brief_id": opened.get("brief_id"),
                          "group": name, "stopped": by, "holder": holder, "resumed": True})
            # Its co-lead (row C1) ends first, as a live stop ends it: leaf to root.
            segment = name[len(holder) + 1:].replace("/", "_")
            for colead in [str(r.get("actor")) for r in rows if r.get("event") == "unit.spawn"
                           and (r.get("data") or {}).get("definition") == "colead"
                           and (r.get("data") or {}).get("parent") == holder
                           and (r.get("data") or {}).get("call") == segment]:
                closer = getattr(monitor, "close_instance", None)
                if closer is not None:
                    await closer(colead, reason=f"stopped by {by}")
            await record("unit.end", name, f"{name} ended: stopped by {by}",
                         {"instance": name, "reason": f"stopped by {by}"})
            closed.append(name)
        if landed:
            text = chain_notice_text(holder, landed, landed)
            await record(CHAIN_NOTICE, by, text, {"toolkit": str(opened.get("toolkit") or ""), "holder": holder,
                                                  "chain": landed, "succeeded": landed, "text": text})
        return closed

    def no_session_text(self) -> str:
        """Why a drive tool has nothing to drive."""
        if self.declared():
            return (
                "No coding session is open. File author_chain first: it opens the session on the "
                "chain's first link, and the drive tools act on whichever link is open."
            )
        return "authoring is not enabled for this run."

    def exit_problems(self) -> list[str]:
        """The exit rule: ``turn_end`` is refused while any group is open (walking away from a
        running coder leaves the tree mid-edit and the outcome unrecorded)."""
        return [OPEN_GROUP] if self.groups else []

    def coder_link(self) -> Any:
        """The coders as the channel reaches them: each open group's session by its address (and
        ``coder`` while one is open), declared for the whole turn the pipeline is enabled in."""
        from auto_research.guard.channel import CoderLink

        return CoderLink(session=self.session, declared=self.declared, no_session_text=self.no_session_text,
                         sessions=self.sessions)

    def extra_tools(self, enabled: bool) -> list[Any]:
        """The pipeline's tools for a turn (``agents.react.ExtraTool``: definition, executor), or
        none when ``enabled`` is false. Each executor reads the turn's chain at call time and acts on
        the open session its ``coder`` argument names (:meth:`pick`)."""
        if not enabled:
            return []

        def scope() -> Any:
            provider = getattr(self.chain, "provider", None)
            return provider.scope() if provider is not None else None

        from auto_research.units.spawn import channel_tools

        tools = session_tools(self.session, chain=lambda: self.chain, scope=scope,
                              no_session=self.no_session_text, author_chain=True, pick=self.pick,
                              sessions=self.sessions,
                              spawn="spawn" in channel_tools(getattr(self.unit, "definition", None)))

        def withdrawable(definition: dict, run: Any) -> tuple[dict, Any]:
            if definition.get("name") != AUTHOR_CHAIN_TOOL:
                return definition, run

            async def author(arguments: Mapping[str, Any]) -> ToolOutcome:
                # A regrant that withdrew the grant refuses new chains at once; open groups go on
                # (row K6b, main's ruling: work started under the old grant keeps running).
                by = getattr(self.unit, "withdrawn", {}).get(AUTHOR_CHAIN_TOOL)
                if by is not None:
                    return ToolOutcome(text=f"author_chain was withdrawn by {by}; ask {by} if you need a tool "
                                            "authored", is_error=True)
                if self.chain is not None:
                    # The ids this call files under, before any link opens (a resume files them again
                    # under the same ids, row K8).
                    from auto_research.guard.turn import CALL

                    await self.unit._record(FILING_EVENT, level=6, summary="author_chain filing",
                                            data={"call": CALL.get(), "first": len(self.chain.specs) + 1})
                return await run(arguments)
            return definition, author

        return [withdrawable(definition, run) for definition, run in tools]


def _coder_property() -> dict:
    return {CODER_ARG: {
        "type": "string",
        "description": ("The coding session this acts on, by the address its opening gave. Needed only "
                        "while several sessions are open; with one open, leave it out."),
    }}


def _with_coder(definition: dict) -> dict:
    """``definition`` with the optional ``coder`` argument (row K5: several groups may be open)."""
    schema = dict(definition["input_schema"])
    schema["properties"] = {**schema.get("properties", {}), **_coder_property()}
    return {**definition, "input_schema": schema}


async def execute_wait_coders(sessions: Mapping[str, Any], arguments: Mapping[str, Any],
                              chain: Any = None) -> ToolOutcome:
    """``wait_for_reply`` while several coding sessions are open and none is named: park until the
    first of the coders that is working or has news has something (or a message reaches the holder),
    then report every open session's news, each under its address. A session whose coding program
    did not start has its link closed as ``start_failed`` through ``chain`` (``react._close_unstarted``)."""
    live = {name: s for name, s in sessions.items() if hasattr(s, "wait_for_event")}
    if len(live) == 1:
        return await execute_wait_coder(next(iter(live.values())), arguments, chain)
    candidates = {name: s for name, s in live.items()
                  if getattr(s, "drive_status", None) == "working"
                  or getattr(s, "has_unread_result", lambda: False)()}
    timeout, note = _wait_timeout(arguments)
    started = time.monotonic()
    reasons: set[str] = set()
    if candidates:
        waits = {asyncio.ensure_future(s.wait_for_event(timeout)): name for name, s in candidates.items()}
        try:
            done, _ = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in waits:
                task.cancel()
        reasons = {task.result() for task in done if not task.cancelled() and task.exception() is None}
    waited = time.monotonic() - started
    blocks: list[str] = []
    failed = False
    for name, session in live.items():
        closed = await _close_unstarted(session, chain)
        if closed is not None:  # its program never started: its link closes as start_failed
            blocks.append(f"[{name}]\n\n{closed.text}")
            continue
        parts, broke, _ = _read_coder_news(session)
        failed = failed or broke
        blocks.append(f"[{name}] {_coder_clock(session)}" + ("\n\n" + "\n\n".join(parts) if parts else ""))
    if "steer" in reasons:
        blocks.append("A message for you has arrived (a coder's question, the human, or another member); "
                      "it is delivered right after this result.")
    elif not candidates:
        blocks.append("No coder is working and none has anything unread. Give one work with message to its "
                      "address, inspect its tree with read_file, or submit_for_review naming it as coder.")
    elif reasons <= {"timeout"}:
        blocks.append(f"No news in {_fmt_s(timeout)}: the coders are still working. Carry on with other "
                      "work, or call wait_for_reply again.")
    header = f"[waited {_fmt_s(waited)} of {_fmt_s(timeout)}{note}; {len(live)} coding sessions open]"
    return ToolOutcome(text=header + "\n\n" + "\n\n".join(blocks), is_error=failed)


def session_tools(session: Any, *, chain: Any = lambda: None, scope: Any = lambda: None,
                  no_session: Any = lambda: "authoring is not enabled for this role.",
                  author_chain: bool = False, pick: Any = None, sessions: Any = None,
                  spawn: bool = True) -> list[Any]:
    """The coding pipeline's drive tools over ``session()`` (the open link's session, or ``None``):
    ``wait_for_reply``, ``submit_for_review``, ``respond_to_review`` and, with ``author_chain``,
    ``author_chain`` over ``chain()``. Each submit and rebuttal mints its commit through
    ``guard.receipts.guard_commit`` under ``scope()``. With ``pick`` (a pipeline's, row K5) each drive
    tool takes an optional ``coder`` argument and acts on the session ``pick(address)`` names
    (``sessions()``: every open one, which a wait naming none waits on). ``drive_authoring``'s fixed
    session reads the same tools with no chain and no ``coder`` argument."""

    def unopened(text: str | None = None) -> ToolOutcome:
        return ToolOutcome(text=text or no_session(), is_error=True)

    def chosen(arguments: Mapping[str, Any]) -> tuple[Any, str | None]:
        if pick is None:
            return session(), None
        address = arguments.get(CODER_ARG)
        return pick(str(address) if address else None)

    async def wait(arguments: Mapping[str, Any]) -> ToolOutcome:
        if pick is not None and not arguments.get(CODER_ARG) and sessions is not None and len(sessions()) > 1:
            return await execute_wait_coders(sessions(), arguments, chain())
        live, why = chosen(arguments)
        return unopened(why) if live is None else await execute_wait_coder(live, arguments, chain())

    async def committed(arguments: Mapping[str, Any], run: Any) -> ToolOutcome:
        live, why = chosen(arguments)
        if live is None:
            return unopened(why)
        outcome = await guard_commit(scope(), live, lambda: run(live))
        await record_counts(live)
        return outcome

    async def submit(arguments: Mapping[str, Any]) -> ToolOutcome:
        return await committed(arguments, lambda live: execute_submit(live, chain()))

    async def respond(arguments: Mapping[str, Any]) -> ToolOutcome:
        return await committed(arguments, lambda live: execute_respond_to_review(live, arguments, chain()))

    async def author(arguments: Mapping[str, Any]) -> ToolOutcome:
        held = chain()
        if held is None:  # the turn that held the chain is over (a kept turn a text resumed)
            return unopened()
        return await execute_author_chain(held, arguments)

    drive = (lambda d: _with_coder(d)) if pick is not None else (lambda d: d)
    tools: list[Any] = [(drive(wait_for_reply_tool_def(spawn=spawn)), wait), (drive(submit_tool_def()), submit),
                        (drive(respond_to_review_tool_def()), respond)]
    if author_chain:
        tools.append((author_chain_tool_def(), author))
    return tools


async def record_counts(session: Any) -> None:
    """The session's counters on the ledger (:data:`COUNTS_EVENT`, row K8), after a submit or a
    rebuttal returned: what a resume reads the submissions spent from. A call the run stopped in
    records none, so it is not charged (main's ruling Q1: the crash is not the coder's fault)."""
    monitor = getattr(session, "_monitor", None)
    if monitor is None:
        return
    from auto_research.sandbox.coder.events import emit

    counts = {name: int(getattr(session, name, 0) or 0) for name in COUNTERS}
    await emit(monitor, COUNTS_EVENT, level=6,
               summary=f"submissions used {counts['submits_used']} of {getattr(session, 'submit_cap', '?')}",
               data=counts)


def coder_link_for(tools: Any) -> Any:
    """The ``coder`` address a turn's source ``tools`` holds: its pipeline's (``tools.pipeline``), or,
    for a source driving one fixed session (``drive_authoring``), that session's; else a link with no
    session that declares nothing."""
    from auto_research.guard.channel import CoderLink

    pipeline = getattr(tools, "pipeline", None)
    if pipeline is not None:
        return pipeline.coder_link()
    fixed = getattr(tools, "authoring_session", None)
    return CoderLink(session=lambda: fixed, declared=lambda: fixed is not None,
                     no_session_text=lambda: "authoring is not enabled for this role.")


__all__ = [
    "CHAIN_DRIVING_TOOLS", "CHAIN_STOPPED", "CODER_ARG", "COUNTERS", "COUNTS_EVENT", "Chain", "Group", "INTERRUPTED_DRIVE",
    "LINK_OPEN", "LINK_REFUND", "REOPEN_EVENT",
    "FILING_EVENT", "OPEN_GROUP", "PIPELINE_TOOLS", "Pipeline", "START_FAILED", "ToolkitQueue", "TurnChainOutcome", "authoring_result", "recorded_links",
    "chain_decision", "coder_link_for", "compact_coding_span", "default_queue", "execute_wait_coders",
    "filed_chain_calls", "filed_chains", "open_links", "pipeline_target", "recorded_chain", "session_tools", "stopped_links",
    "unanswered_call_ids",
]


_register_interrupted_answers()

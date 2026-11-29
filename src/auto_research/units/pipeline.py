"""Kind B, the coding pipeline a unit is granted (Phase 3 step 6, row K4; CLAUDE.md §9.7 "Kind B").

A unit whose definition names ``coding_pipeline: <toolkit>`` holds one :class:`Pipeline`, built by
``units.wiring.wire_unit`` (and, for a unit built outside the run's wiring, at first use). It owns
what the lead's cycle and its chain driver held until row K4, for any holder:

- **the chain** (:class:`Chain`, one per turn of the holder): the turn's briefs (a tool brief
  ``spec<n>`` per link ``author_chain`` filed, beside the turn's other briefs: the holder's report
  workspace shares the chain's dict), the links still to open, and the **groups** open on it;
- **groups**: each open link is a kind B group (:class:`Group`), an instance named
  ``<holder>/<call>`` (the call that opened it) with its own coding session, ``coder`` address and
  link record; the chain holds them as a set, and opens one at a time (row K5 opens every independent
  link of a chain at once, after the merge queue);
- **the tool set** (:meth:`Pipeline.extra_tools`): ``author_chain``, ``submit_for_review``,
  ``respond_to_review`` and ``wait_for_reply`` on the coder, added to whatever source the unit's turn
  builds; the commit receipt minted by ``guard.receipts.guard_commit`` under the unit's store;
- **the** ``coder`` **address** (:meth:`Pipeline.coder_link`, the channel's ``CoderLink``);
- **the exit rule** (:meth:`Pipeline.exit_problems`): ``turn_end`` is refused while any group is
  open, whatever the holder's report class (``Unit.validate``).

Every session lifecycle and every git operation stays in code (§9.9): the model asks for the next
link, it never builds one. Nothing here imports the graph or the consensus (the unit is usable under
any orchestrator, pinned by ``tests/test_unit.py``).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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
from auto_research.guard.receipts import guard_commit
from auto_research.models import ModelMessage, ModelResponse, ToolResultMessage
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

#: Why a coding link the run stopped in ended (step 5 R2d; ruling 2026-11-23: reset to its base,
#: patch saved, closed as interrupted, until row K8).
INTERRUPTED_LINK = ("the run stopped while its coding session ran; its work was reset to its base "
                    "at the restart, its patch saved")


def _run_ending(run_control: Any) -> bool:
    """Whether a human stop or a channel failure is ending the run (D8: leave its cleanup to it)."""
    return run_control is not None and (
        bool(getattr(run_control, "stop_requested", False))
        or getattr(run_control, "fatal", None) is not None
    )


def pipeline_target(unit: Any) -> Any:
    """The toolkit ``unit``'s coding pipeline authors into (kind B's target): its definition's grant,
    ``coding_pipeline: <toolkit>``, as a ``ToolkitContract``; None when it holds none (row K1: the
    target travels with the session, never through a process-wide binding)."""
    from auto_research.toolkit_contract import toolkit_named

    name = getattr(getattr(unit, "definition", None), "coding_pipeline", None)
    return toolkit_named(name) if name else None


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
    Its address on the channel is ``coder`` (one group open at a time, row K4)."""

    name: str
    number: int
    session: Any
    spec: Any
    brief: Any = None
    mark: int = 0
    link_from: int = 0

    address = "coder"


class Chain:
    """One turn's coding chain of a holder: the turn's briefs, its links still to open, its open
    groups, and the driving of each link, advancing on a tool result (A7).

    The holder's loop never ends to move between links. When a link finishes — committed, or its CI
    budget spent — the closing tool calls :meth:`advance` (through ``advance_chain``, wired by
    :meth:`Pipeline.begin`), which closes that group, drops its coding transcript, and opens the
    next link's group, returning the sentence the holder reads next. A chain built without a turn
    (``advance_chain`` ``None``) only files briefs.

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
        # The ids of the briefs whose links were opened, in order (C3: a session is bound to its
        # brief by id).
        self.attempted: list[str] = []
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
        """The group opened last and still open, or ``None`` (one at a time, row K4)."""
        return next(reversed(self.groups.values()), None) if self.groups else None

    @property
    def session(self) -> Any:
        """The open group's coding session, or ``None``."""
        group = self.group
        return group.session if group is not None else None

    # ── advancing ───────────────────────────────────────────────────────────────────────────

    async def advance(self) -> str:
        """Close the current link and open the next; return what to tell the holder."""
        closed = await self._close_current()
        opened = await self._open_next()
        return f"{closed}\n\n{opened}" if closed else opened

    def state_lines(self) -> list[str]:
        """One line per brief of the turn, written by code from the chain's own state (C4)."""
        results = dict(zip(self.attempted, self.outcome.authored))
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
                # stop's cleanup resets its work.
                state = "its coding session ended with the run; the stop's cleanup resets its work"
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
                + f"\nAuthor credits left: {self.outcome.author_budget}.")

    def _strand_queue(self) -> None:
        """The queued briefs no link can open any more (ruling C3c): each is kept, locked at
        turn_end as what was never attempted, and its validator blocks nothing."""
        for brief_id in self.queue:
            self.briefs[brief_id].stranded = True

    def _mint_brief(self, brief: Any) -> None:
        mint_brief(brief, getattr(self.provider, "receipts", None),
                   getattr(self.provider, "receipt_source", None))

    async def _open_next(self) -> str:
        """Open the next unfinished link, if any; return what to tell the holder."""
        if self.blocked is not None:
            self._strand_queue()
            return self.blocked
        if not self.queue:
            return (
                "The chain is finished — every link you briefed has been attempted. Write your "
                "report with edit_report and call turn_end. You may also brief a new chain with "
                "author_chain if the analysis still needs a capability and credits remain "
                f"({self.outcome.author_budget} left)."
            )
        if self.outcome.author_budget <= 0:
            self._strand_queue()
            return (
                "No author credits remain, so no further link can be opened. Write your report "
                "with edit_report — say what capability is still missing — and call turn_end. An "
                "honest stop is a correct outcome with no quality penalty (§9.6)."
            )
        brief_id = self.queue.pop(0)
        brief = self.briefs[brief_id]
        spec = brief.value
        self.attempted.append(brief_id)
        position, total = len(self.attempted), len(self.attempted) + len(self.queue)
        self.outcome.author_budget -= 1
        try:
            await self._open(spec, brief)
        except Exception as exc:  # noqa: BLE001 — an unopenable link is a result, not a crash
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
            await self.lead._record(
                "analyst.tool.authored", level=5,
                summary=f"Tool authoring failed: {spec.proposed_tool_name}",
                data={"result": result.model_dump(mode="json")},
            )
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
                    "recorded as a failed link and used one author credit.\n\n" + self.blocked
                )
            return (
                f"Coding session {position} of {total} on '{spec.proposed_tool_name}' "
                f"could not be opened ({type(exc).__name__}: {exc}); it is recorded as a failed "
                "link and used one author credit.\n\n" + await self._open_next()
            )
        return (
            f"Coding session {position} of {total} is open on "
            f"'{spec.proposed_tool_name}' (brief {brief_id}). The coder has your brief and is "
            "working on it now — "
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

        return build_authoring_session(
            spec,
            target=pipeline_target(self.lead),  # the holder's grant: the toolkit this link authors into
            lead=self.lead,
            toolkit_root=self.toolkit_root,
            worktree_base=self.worktree_base,
            colead=self.colead,
            human_handler=self.human_handler,
            coder=self.coder,
            allow_correlated_review=self.allow_correlated_review,
            direct_branch=self.direct_branch,
            monitor=self.lead.monitor,
        )

    def _group_name(self, number: int) -> str:
        """``<holder>/<call>``: the holder's instance and the call that opens the group (the door's
        call id; ``link<n>`` for a call the door does not run, a test's direct advance)."""
        from auto_research.guard.turn import CALL

        holder = getattr(self.lead, "agent_key", None) or getattr(self.lead, "role", None) or "holder"
        return f"{holder}/{CALL.get() or f'link{number}'}"

    async def _open(self, spec: Any, brief: Any = None) -> None:
        session = await self._build_session(spec)
        number = len(self.attempted)
        # The link's number and brief id ride every row the session records (B5c).
        tags = getattr(session, "link_tags", None)
        if isinstance(tags, dict):
            tags.update(link=number, brief_id=getattr(brief, "id", None))
        control = self.lead.run_control
        if brief is not None:
            # Bound by id (C3): the session reads the brief's current version from here on.
            session.brief, brief.bound = brief, True
            # The earlier links it builds on, as they stand, for the coder and the co-lead (ruling 6).
            session.dependencies = lambda: dependency_states(brief, self.briefs)
        try:
            await session.connect()
        except Exception:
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
        if self.lead.run_control is not None:
            self.lead.run_control.authoring_session = session
        # Where this link's OPENING CALL will be answered. The loop appends the assistant
        # turn, runs the tools (we are inside one of them now), then appends one results turn —
        # so `len(messages)` is the index that results turn takes. `compact_coding_span`
        # rewrites the answer there rather than cutting from it, which is what keeps the
        # opening call paired; a cut starting here orphaned it and 400'd the next call.
        mark = len(self.messages)
        group = Group(name=self._group_name(number), number=number, session=session, spec=spec,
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
        if hasattr(session, "start_drive"):
            session.start_drive(session.initial_message)
        else:
            await session.drive(session.initial_message)

    async def _close_current(self) -> str:
        """Record the finished link's result, compact its coding span, release its group.

        Returns "" or, when the session's close raised, the sentence telling the holder so (C2b):
        the tool call that closed the link still returns, so a commit it landed keeps its receipt.
        """
        group = self.group
        if group is None:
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
        if result.status == "committed":
            self.outcome.committed += 1
        # Both arms compact: the summary carries what the next brief is written against; the raw
        # transcript stays in the run ledger for a human.
        span = self.messages[group.mark + 1:]
        summary = await self._outcome_for(group, result, span)
        # The cut waits for a complete tool round (B14 (c)): this runs inside the tool call that
        # closed the link, whose result the loop has not appended yet. The loop applies it at its
        # next boundary (`apply_cut`, via the holder's `_segment_cut`), or `close()` does.
        self.pending_cuts.append((group.mark, summary, spec.proposed_tool_name, result.status))
        self.lead._segment_cut = self.apply_cut
        await self.lead._record(
            "analyst.tool.authored", level=5,
            summary=f"Tool authoring {result.status}: {spec.proposed_tool_name}",
            data={"result": result.model_dump(mode="json")},
        )
        try:
            await session.aclose()
        except Exception as exc:  # noqa: BLE001 — a session that will not close is a result, not a crash
            if brief_id is not None:
                self.patches[brief_id] = (getattr(session, "reset_patch", None),
                                          bool(getattr(session, "reset_failed", False)))
            # The handle moves to the run's unclosed sessions (C2c): the run's teardown closes it
            # again, leaf to root (D8), and the next link's `_open` cannot overwrite it.
            control = self.lead.run_control
            if control is not None:
                if control.authoring_session is session:
                    control.authoring_session = None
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
                f"Closing the coding session for {spec.proposed_tool_name} failed "
                f"({type(exc).__name__}: {exc}); "
                + ("the toolkit tree may still hold its uncommitted changes." if dirty
                   else "the toolkit tree is clean.")
            )
        if brief_id is not None:
            self.patches[brief_id] = (getattr(session, "reset_patch", None),
                                      bool(getattr(session, "reset_failed", False)))
        # Released only once it closed (D8): a /stop landing mid-close leaves the handle, and the
        # stop's cleanup closes it again, resetting the branch.
        if (
            self.lead.run_control is not None
            and self.lead.run_control.authoring_session is session
        ):
            self.lead.run_control.authoring_session = None
        return ""

    async def _outcome_for(self, group: Group, result: Any, span: list) -> str:
        """What the opening call answers with once its link is decided.

        Two halves, and the split is the whole safety argument. The **facts** — outcome, commit
        identifier, submissions spent, credits left — are read off the session and the result
        and written here, in Python, because this text is the holder's only view of the link and
        its next brief is written against it. The **narrative** is the holder's own fork over the
        coding span, which can therefore be thin or wrong without putting a false commit or a false
        verdict in front of the holder.
        """
        session, spec = group.session, group.spec
        name = spec.proposed_tool_name
        narrative = await self._narrative_for(span)
        await self._record_link(group, result, narrative)
        used, cap = self._submissions_spent(session)
        spent = f" Review submissions used: {used} of {cap}." if cap else ""
        credits = f" Author credits left: {self.outcome.author_budget}."
        if result.status == "committed":
            sha = (result.commit_sha or "")[:10]
            return (
                f"You dispatched {name}. {narrative} COMMITTED {sha} — the CI pipeline passed and the "
                "independent reviewer approved, so the tool is on the authoring branch and "
                f"becomes callable once the workers rerun.{spent}{credits}"
            ).replace("  ", " ")
        reason = (result.reason or "no mergeable tool was produced").rstrip(".")
        return (
            f"You dispatched {name}. {narrative} NOT MERGEABLE: {reason}.{spent}{credits} With "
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

    async def _record_link(self, group: Group, result: Any, narrative: str) -> None:
        """The closed link's record (B5c), written by code beside the holder's own summary: its
        group, number and brief, the outcome, the commit, the submissions, the CI pipeline's last
        result with its failing checks and the co-lead's last verdict with its issues. A compaction
        restates it."""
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
            summary=f"Coding link {tags.get('link', '?')} closed: {spec.proposed_tool_name} {result.status}",
            data={"link": tags.get("link", group.number), "group": group.name,
                  "brief_id": tags.get("brief_id"), "tool": spec.proposed_tool_name,
                  "status": result.status, "reason": getattr(result, "reason", None),
                  "cause": getattr(result, "cause", None),
                  "commit_sha": getattr(result, "commit_sha", None),
                  "submissions_used": used, "submission_cap": cap,
                  "author_credits_left": self.outcome.author_budget,
                  "gate": plain(gate), "review": plain(review), "summary": narrative},
        )

    async def _narrative_for(self, span: list) -> str:
        """One paragraph on the coding span, from the holder's own fork (B5b): its model over its
        live conversation, every call of the turn that closed the link answered by a placeholder
        (its result lands after this record), the tools its last call declared refused, the
        summary through structured output and checked like a compaction's; "" if none can be had.

        A narrative that fails leaves the facts standing alone rather than leaving the opening call
        unanswered — an empty narrative costs the holder detail, an absent answer costs the run.
        """
        if not any(isinstance(m, ModelResponse) for m in span):
            return ""
        from auto_research.agents.compaction import link_narrative
        from auto_research.models import ToolResultPart

        messages = list(self.messages)
        last = messages[-1] if messages else None
        if isinstance(last, ModelResponse) and last.tool_calls:
            messages.append(ToolResultMessage(results=[
                ToolResultPart(tool_call_id=call.id, name=call.name,
                               content="[This call closed the coding link; its result follows "
                                       "after the link's record.]")
                for call in last.tool_calls
            ]))
        definitions = getattr(self.lead, "_last_definitions", None)
        if definitions is None:
            definitions = self.provider.tool_definitions()
        try:
            return await link_narrative(self.lead, messages, definitions)
        except Exception as exc:  # noqa: BLE001 — a thin record beats a dead run
            await self.lead._record(
                "analyst.tool.compactor_failed", level=3,
                summary="The coding link's record failed; reporting the facts alone",
                data={"error": repr(exc)},
            )
            return ""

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
        # Two links closed in one batch (rare): the first link's opening answer is the bound. The
        # answer every later cut rewrites carries every link closed this turn, one record each, so
        # an earlier link's record never leaves with a later cut (B5b: the overwrite defect).
        mark = pending[0][0]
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

    async def close(self) -> None:
        """Release whatever is still open when the turn ends, however it ended.

        A link closed in the loop's last batch is not cut: the turn is over (a filed batch must
        stay as the validator accepted it), and the next turn's opening transcript bounds it.

        When the run is being stopped (or a channel failure ends it), an open group is left to the
        stop's cleanup (ruling D8): it resets the branch after the sandboxes are killed, in
        order, and no model is called on the way out (the link's summary would call one).
        """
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
                          "reason": "the run was stopped while the link was open; the stop's cleanup "
                                    "resets its work",
                          "submissions_used": used, "submission_cap": cap},
                )
                if group.brief is not None:
                    group.brief.bound = False
            self.groups.clear()
            self.pending_cuts = []
            return
        while self.groups:
            await self._close_current()
        self.pending_cuts = []
        if getattr(self.lead, "_segment_cut", None) == self.apply_cut:
            self.lead._segment_cut = None


# ── the pipeline object on the unit ──────────────────────────────────────────────────────────


class Pipeline:
    """Kind B for one holder instance (row K4): built by ``units.wiring.wire_unit`` for a unit
    whose definition names ``coding_pipeline``. ``chain`` is the holder's turn's :class:`Chain`
    while one runs (:meth:`begin`, :meth:`end`), else ``None``; its open groups are the pipeline's.
    Its target is the definition's grant, read at each link (:func:`pipeline_target`)."""

    def __init__(self, unit: Any) -> None:
        self.unit = unit
        self.chain: Chain | None = None

    @property
    def target(self) -> Any:
        return pipeline_target(self.unit)

    @property
    def groups(self) -> dict[str, Group]:
        """The open groups, by instance name."""
        return self.chain.groups if self.chain is not None else {}

    def declared(self) -> bool:
        """Whether the pipeline's tools (and the ``coder`` address) are declared this turn."""
        return self.chain is not None and self.chain.authoring_enabled

    def session(self) -> Any:
        """The open group's coding session, or ``None``."""
        return self.chain.session if self.chain is not None else None

    def begin(self, *, enabled: bool, **chain: Any) -> Chain:
        """Open the turn's chain (``chain``: :class:`Chain`'s fields): it advances on a tool result."""
        opened = Chain(lead=self.unit, authoring_enabled=enabled, **chain)
        opened.advance_chain = opened.advance
        self.chain = opened
        return opened

    def end(self) -> None:
        """The turn is over: its chain is released (closed by the caller first)."""
        self.chain = None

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
        """The ``coder`` address as the channel reaches it: the open group's session, declared for
        the whole turn the pipeline is enabled in."""
        from auto_research.guard.channel import CoderLink

        return CoderLink(session=self.session, declared=self.declared, no_session_text=self.no_session_text)

    def extra_tools(self, enabled: bool) -> list[Any]:
        """The pipeline's tools for a turn (``agents.react.ExtraTool``: definition, executor), or
        none when ``enabled`` is false. Each executor reads the turn's chain at call time."""
        if not enabled:
            return []

        def scope() -> Any:
            provider = getattr(self.chain, "provider", None)
            return provider.scope() if provider is not None else None

        return session_tools(self.session, chain=lambda: self.chain, scope=scope,
                             no_session=self.no_session_text, author_chain=True)


def session_tools(session: Any, *, chain: Any = lambda: None, scope: Any = lambda: None,
                  no_session: Any = lambda: "authoring is not enabled for this role.",
                  author_chain: bool = False) -> list[Any]:
    """The coding pipeline's drive tools over ``session()`` (the open link's session, or ``None``):
    ``wait_for_reply``, ``submit_for_review``, ``respond_to_review`` and, with ``author_chain``,
    ``author_chain`` over ``chain()``. Each submit and rebuttal mints its commit through
    ``guard.receipts.guard_commit`` under ``scope()``. ``drive_authoring``'s fixed session reads the
    same tools with no chain."""

    def unopened() -> ToolOutcome:
        return ToolOutcome(text=no_session(), is_error=True)

    async def wait(arguments: Mapping[str, Any]) -> ToolOutcome:
        live = session()
        return unopened() if live is None else await execute_wait_coder(live, arguments, chain())

    async def committed(run: Any) -> ToolOutcome:
        live = session()
        if live is None:
            return unopened()
        return await guard_commit(scope(), live, lambda: run(live))

    async def submit(arguments: Mapping[str, Any]) -> ToolOutcome:
        return await committed(lambda live: execute_submit(live, chain()))

    async def respond(arguments: Mapping[str, Any]) -> ToolOutcome:
        return await committed(lambda live: execute_respond_to_review(live, arguments, chain()))

    async def author(arguments: Mapping[str, Any]) -> ToolOutcome:
        held = chain()
        if held is None:  # the turn that held the chain is over (a kept turn a text resumed)
            return unopened()
        return await execute_author_chain(held, arguments)

    tools: list[Any] = [(wait_for_reply_tool_def(), wait), (submit_tool_def(), submit),
                        (respond_to_review_tool_def(), respond)]
    if author_chain:
        tools.append((author_chain_tool_def(), author))
    return tools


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
    "CHAIN_DRIVING_TOOLS", "Chain", "Group", "INTERRUPTED_LINK", "OPEN_GROUP", "PIPELINE_TOOLS", "Pipeline",
    "authoring_result", "chain_decision", "coder_link_for", "compact_coding_span", "pipeline_target",
    "recorded_chain", "session_tools", "unanswered_call_ids",
]

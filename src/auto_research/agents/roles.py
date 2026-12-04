"""Async role wrappers for the Phase 1 agent team."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
from dataclasses import dataclass, field
from collections.abc import Iterable, Iterator, Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Protocol

from pydantic import BaseModel

from auto_research.config_paths import orchestration_yaml
from auto_research.agents.prompts import PromptRole, load_prompt
from auto_research.agents.compaction import KEEP_RECENT_TURNS, has_server_compaction, pin_text
from auto_research.agents.history import (
    HISTORY_KEY,
    dumps,
    encode_message,
    encode_response,
    figure_entries,
    new_turn_id,
)
from auto_research.agents.react import (
    TURN_END_TOOL,
    AUTHOR_CHAIN_TOOL,
    BriefReport,
    LEAD_FORM_TOOLS,
    MonitorToolProvider,
    RESPOND_TO_REVIEW_TOOL,
    ReadOnlyToolProvider,
    ReportWorkspace,
    mint_brief,
    SUBMIT_TOOL,
    WAIT_FOR_REPLY_TOOL,
    SandboxToolProvider,
    ToolOutcome,
    execute_coder_message,
    _written_report,
)
from auto_research.env import react_grace_rounds
from auto_research.agents import loop_hooks
from auto_research.guard.turn import TurnState
# The loop's failures, rules and constants live in the harness; their old names here stay.
from auto_research.harness.loop import (  # noqa: F401
    SILENT_TURN_CAP as _SILENT_TURN_CAP,
    HarnessFault,
    ModelCallFailed,
    ReactBudgetExhausted,
    UnitTurnFailed,
    continuation_for as _continuation_for,
    last_turn_has_unresolved_server_tool as _last_turn_has_unresolved_server_tool,
    provider_status as _provider_status,
    run_loop,
)
from auto_research.monitor import RunMonitor
from auto_research.monitor.events import CURRENT_INSTANCE
from auto_research.models import (
    ModelGroupHandle,
    ModelHandle,
    ModelMessage,
    ModelResponse,
    RoleModelConfig,
    ToolResultMessage,
    ToolResultPart,
    resolve,
)
from auto_research.sandbox.workspace import (
    report_record_path,
    round_report_path,
)
from auto_research.schemas import (
    AnalystReport,
    AnalystToolRequest,
    AuthoringDecision,
    DocumentRef,
    FigureRef,
    GateReport,
    MergeFlowResult,
    ResearchRequest,
    ReviewerReport,
    ToolResult,
    ToolReviewVerdict,
    ToolSpec,
)
from auto_research.sources import ArxivSource, NasaAdsSource, QuerySource, WebSource
from auto_research.env import papers_dir
from auto_research.storage import MemoryRecord, Storage
from auto_research.schemas.literature import LiteratureReport
from auto_research.provenance import ReceiptStore, ScopedLookup, parse_bindings
from auto_research.schemas.artifacts import Receipt


class CallableModel(Protocol):
    """Minimal model interface used by role wrappers and tests."""

    async def call(
        self,
        messages: Sequence[Any],
        *,
        schema: type[BaseModel] | None = None,
        tools: Sequence[Mapping[str, Any]] | None = None,
        tool_choice: str = "auto",
        images: Sequence[FigureRef] = (),
        documents: Sequence[DocumentRef] = (),
        cache_prefix: bool = False,
    ) -> ModelResponse:
        """Call the model; return structured output and/or tool calls."""


def _run_ending(run_control: Any) -> bool:
    """Whether a human stop or a channel failure is ending the run (D8: leave its cleanup to it)."""
    return run_control is not None and (
        bool(getattr(run_control, "stop_requested", False))
        or getattr(run_control, "fatal", None) is not None
    )


def _one_turn_at_a_time(method):
    """Run a seat's turns one at a time, then wake it for texts its turn put back (D5).

    Wraps every entry point that runs a turn of a seat — its fresh turn (``run_brief``, the
    reviewer's ``route_turn``), ``resume`` and a holder's ``drive_authoring``. A
    resume woken for texts that arrived as the seat filed would otherwise run beside the caller's
    cleanup and the seat's next fresh turn, which share its tools, sandbox and report state. The
    wake is scheduled when the turn returns normally (a turn that raised wakes nothing); the resume
    it starts acquires the same lock, so it runs only after this turn is over. One lock per event
    loop: a role reused under a new loop (a notebook, a test) gets a fresh one.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        loop = asyncio.get_running_loop()
        held = self.__dict__.get("_turn_lock")
        if held is None or held[0] is not loop:
            held = self._turn_lock = (loop, asyncio.Lock())
        async with held[1]:
            # The instance whose turn this is, for what is priced inside it (``cost.call``'s instance).
            token = CURRENT_INSTANCE.set(getattr(self, "agent_key", None) or getattr(self, "role", None))
            try:
                result = await method(self, *args, **kwargs)
            except BaseException:
                self._pending_wake = []
                raise
            finally:
                CURRENT_INSTANCE.reset(token)
            wake = list(getattr(self, "_pending_wake", ()))
            self._pending_wake = []
            channel = getattr(self, "channel", None)
            if wake and channel is not None and hasattr(channel, "wake"):
                # Scheduled now, it starts only after this turn releases the lock.
                channel.wake(self.agent_key, wake)
            return result

    return wrapper


@dataclass
class TurnOutcome:
    """What one ReAct turn ended with, owned by that turn (D4/D5).

    ``filed_form`` is ``(tool, arguments)`` of the terminal call the turn's handler accepted, or
    ``None``: only an accepted ``turn_end`` advances a draft to a report (ruling D4).
    ``requeued_from`` is ``(sender, kind)`` of each inbox entry drained but never shown when the
    turn filed, put back in the seat's inbox (D5), so the idle seat is woken to read them.
    """

    filed_form: tuple[str, dict] | None = None
    requeued_from: list[tuple[str, str]] = field(default_factory=list)


class AgentRole:
    """The bare loop host: model, prompt, monitor, structured calls, the ledger record and the
    harness loop (:meth:`_react_loop`). The co-lead and the status monitor run on it directly; the
    four graph roles run on :class:`auto_research.units.unit.Unit`, which adds the seat."""

    role: PromptRole

    def __init__(
        self,
        *,
        model: CallableModel | None = None,
        model_group: ModelGroupHandle | None = None,
        model_name: str | None = None,
        prompt: str | None = None,
        monitor: RunMonitor | None = None,
        tools: Any | None = None,
    ):
        # The model first: a unit's default prompt reads its member's runtime (``Unit._default_prompt``).
        self.model = model or _select_model(model_group or resolve(self._model_role()), model_name)
        self.prompt = prompt or self._default_prompt()
        self.last_response: ModelResponse | None = None
        self.monitor = monitor
        # Optional ToolProvider for an inner ReAct loop (reviewer/lead read-only,
        # librarian sources). When None, the role makes plain structured calls.
        self.tools = tools
        # Run-wide control (HITL /steer, /stop) + this role's steer key, wired by run_research.
        # Both default off so a role built without them behaves exactly as before.
        self.run_control: Any | None = None
        self.agent_key: str | None = None

    def _default_prompt(self) -> str:
        """The system prompt when none is given: this role's prompt file (``prompts/``)."""
        return load_prompt(self.role)

    def _model_role(self) -> str:
        """The ``models.yaml`` role whose members back this role when no model is given."""
        return self.role

    def _load_exchange(self) -> None:
        """Start this seat's exchange from the run's ledger once (a seat in a new process),
        before any of its turns adds to it, so nothing is counted twice."""
        if "_human_exchange" in self.__dict__:
            return
        from auto_research.agents.history import human_exchange

        key = getattr(self, "agent_key", None)
        monitor = getattr(self, "monitor", None)
        self._human_exchange: list[tuple[str, str]] = (
            human_exchange(monitor, key, run_id=getattr(monitor, "run_id", None))
            if key and monitor is not None else []
        )

    @property
    def human_exchange(self) -> list[tuple[str, str]]:
        """Every text this seat sent the human and every human text it received, word for word,
        oldest first: ``("to", text)`` / ``("from", text)``."""
        self._load_exchange()
        return self._human_exchange

    def _note_human(self, direction: str, text: str) -> None:
        self.human_exchange.append((direction, text))

    def _note_inbox(self, entry: Any) -> None:
        """A text the seat is shown: kept when the human sent it (a reply, a steer, a message)."""
        if (getattr(entry, "sender", None) == "human" and getattr(entry, "kind", None) != "notice"
                and not getattr(entry, "noted", False)):  # noted when first shown
            self._note_human("from", str(getattr(entry, "text", "") or ""))

    def _pin_state(self) -> str | None:
        """What code restates after every cut (C4): the exchange with the human, word for word.
        The analyst lead adds its chain."""
        from auto_research.agents.compaction import human_exchange_text

        exchange = self.human_exchange
        return human_exchange_text(exchange) if exchange else None

    async def _react(self, *, tools: Any, **kwargs: Any) -> tuple[list, list[FigureRef], list[DocumentRef]]:
        """Run :meth:`_react_loop` for one turn of a bare actor (the co-lead, the status monitor):
        no channel, no kept turn. A graph seat runs ``units.unit.Unit._react``, the same loop as a
        seat of the quick channel."""
        kwargs.setdefault("turn_id", new_turn_id(getattr(self, "agent_key", None) or self.role))
        kwargs.setdefault("outcome", TurnOutcome())
        kwargs.setdefault("session", {})
        return await self._react_loop(tools=tools, **kwargs)

    async def _react_loop(
        self,
        *,
        seed_messages: Sequence[Any],
        tools: Any,  # ToolProvider — duck-typed to avoid import cycle
        action: str,
        cap: int,
        images: Sequence[FigureRef] = (),
        on_result=None,
        share_messages: bool = False,
        require_terminal: bool = False,
        free_tools: frozenset[str] = frozenset(),
        absolute_cap: int | None = None,
        terminal_tools: frozenset[str] = frozenset(),
        history_base: Mapping[str, Any] | None = None,
        task_receipt: str | None = None,
        turn_id: str | None = None,
        outcome: "TurnOutcome | None" = None,
        session: dict[str, Any] | None = None,
        channel: Any = None,
        validator: Any = None,
        continuing: Any = None,
    ) -> tuple[list, list[FigureRef], list[DocumentRef]]:
        """Run one turn on the harness loop (``auto_research.harness.loop.run_loop``), with the
        roles' hooks (``agents.loop_hooks``).

        ``tools`` is read live through ``ToolSet.from_provider``: ``free_tools`` consume no budget
        (``cap`` bounds the iterations calling any other tool; ``absolute_cap``, default ``cap``,
        bounds every model turn), and an accepted call of a ``terminal_tools`` member (no
        ``is_error``) ends the loop after its whole batch is appended, readable from
        :attr:`last_filed_form` and ``outcome.filed_form`` (D4). With terminal tools neither cap
        is an exit: each opens the grace window (``react_grace_rounds``) whose end raises
        :class:`ReactBudgetExhausted` (§2b). ``require_terminal`` answers every tool-call-free turn
        (bar a refusal or a transient) with a request to file. ``share_messages`` runs the loop on
        the caller's own list (the lead's chain driver cuts a finished link's transcript from it,
        A7); ``history_base`` names the earlier turn the seed continues (B1); ``on_result(call,
        outcome)`` is called after each call. A failed model call raises :class:`ModelCallFailed`,
        an exception escaping a tool :class:`HarnessFault`, each recorded (§9.3.8). ``channel``
        (a ``guard.channel.Channel``, from :meth:`_react`) composes the seat's quick channel beside
        ``tools`` and adds its hook as the innermost tool wrapper. ``validator`` (a unit's validator
        chain, ``units.unit.Unit.validate``) is what ``turn_end`` runs; ``None`` keeps the one the
        provider kind supplies (``guard.report.surface_of``). ``continuing`` (a
        ``units.unit.Continuation``) continues a turn the run stopped in, in the same turn id (step
        5 R2d): ``seed_messages`` is its conversation rebuilt from the ledger, its drafts are on
        ``tools``' report surface already (``Unit._from_record``; their versions seed the turn's
        state) and the loop starts with its counters (``harness.loop.replay_counters``), so a crash
        grants no budget.

        Returns ``(messages, figures, documents)``: the whole trajectory, the figures tools
        produced, and the documents a tool attached (each once).
        """
        # The guard's record of this turn's exit (T1): its report tools record an accepted
        # turn_end there, and its exit hooks read it.
        turn = TurnState()
        self.turn_state = turn  # the current turn's record, read by a parent's stop (row S5, SS6 Q1)
        # Built first: a wiring fault (a terminal tool the provider does not declare) leaves no
        # half-open turn in the ledger.
        tool_set = loop_hooks.tool_set(tools, free=free_tools, terminal=terminal_tools,
                                       channel=channel, validator=validator, turn=turn)
        opened = await loop_hooks.open_turn(
            self, seed_messages=seed_messages, share_messages=share_messages, images=images,
            action=action, turn_id=turn_id, history_base=history_base,
            task_receipt=task_receipt, session=session, continuing=continuing is not None,
        )
        counters = None
        if continuing is not None:
            from auto_research.harness.loop import replay_counters

            turn.versions.update(continuing.versions)  # its drafts are on ``tools`` already
            counters = replay_counters(
                continuing.steps, free=tool_set.snapshot().free_names(),
                grace_rounds=react_grace_rounds() if terminal_tools else 0)
        # A unit's calls go through its door (step 3 DR3; guard.server): the exit rule, the
        # call's record, `on_result` and the channel's rules are the door's, and the loop writes
        # the lines. A bare actor (the co-lead, the status monitor) has no door.
        door = None if getattr(self, "role", None) in loop_hooks.BARE_ROLES else loop_hooks.role_door(
            self, tool_set, turn, channel=channel, on_result=on_result, session=opened.session)
        result = await run_loop(
            model=self.model,
            messages=opened.messages,
            tools=tool_set,
            host=loop_hooks.RoleHost(self, action, opened.turn_id),
            action=action,
            turn_id=opened.turn_id,
            cap=cap,
            absolute_cap=absolute_cap,
            grace_rounds=react_grace_rounds() if terminal_tools else 0,
            hooks=[*loop_hooks.role_hooks(
                self, tools, outcome=outcome, require_terminal=require_terminal,
                on_result=on_result, turn=turn, door=door,
            ), *([channel.hook] if channel is not None and door is None else [])],
            session=opened.session,
            notices=loop_hooks.NOTICES,
            # Read from this module at each call (tests replace the hold rule here).
            held=lambda messages: _last_turn_has_unresolved_server_tool(messages),
            call_options=lambda: _image_viewers(self),
            counters=counters,
        )
        return result.messages, result.figures, result.documents

    async def _record(
        self,
        event: str,
        *,
        level: int,
        summary: str,
        data: Mapping[str, Any] | None = None,
    ) -> None:
        if self.monitor is not None:
            record_data = dict(data or {})
            model_label = _model_label(self.model)
            if model_label:
                record_data.setdefault("model", model_label)
            await self.monitor.record(
                _team_for_role(self.role),
                event,
                level=level,
                summary=summary,
                # The indexed agent_key when there is one, so a line names the SAME identity the
                # steer channel addresses (`analyst_worker_0`, not the shared role
                # `analyst`). Two workers were previously indistinguishable in the log, so
                # neither a reader nor a human deciding where to send a steer could tell them
                # apart. Falls back to the role for roles that carry no key.
                actor=getattr(self, "agent_key", None) or self.role,
                data=record_data,
            )

    # -- session history (B1): the parts a rebuild needs, recorded where the loop adds them --

    async def _history_turn_start(
        self,
        action: str,
        turn_id: str,
        messages: Sequence[Any],
        *,
        base: Mapping[str, Any] | None = None,
        task_receipt: str | None = None,
        place: Mapping[str, Any] | None = None,
    ) -> None:
        """Open a turn in the ledger: its id and the seed after its base (figures ride their
        messages), and where it sits in the run (``place``: its pass, round, the seat's turn
        number, the turn a resume continues, the local time zone; B5c).

        A seed's leading ``base["count"]`` messages are the base turn's conversation, recorded by
        that turn; only what follows them is written here. Messages travel as one JSON string
        (``history.dumps``), so their key order survives the ledger's sorted lines.
        """
        if self.monitor is None:
            return
        actor = getattr(self, "agent_key", None) or self.role
        skip = int(base.get("count", 0)) if base else 0
        part: dict[str, Any] = {
            "part": "turn_start",
            "turn": turn_id,
            "base": dict(base) if base else None,
            "seed_json": dumps([encode_message(m) for m in list(messages)[skip:]]),
            "task_receipt": task_receipt,
            **dict(place or {}),
        }
        await self._record(
            f"{self.role}.{action}.turn_start", level=8,
            summary=f"{actor} started a turn ({len(messages)} message(s) in its seed)",
            data={"turn": turn_id, HISTORY_KEY: part},
        )

    def _history_part(self, kind: str, *, turn: str, **extra: Any) -> dict[str, Any]:
        """The ``data`` entry that marks an event as one part of turn ``turn``'s history."""
        return {HISTORY_KEY: {"part": kind, "turn": turn, **extra}}

    async def _history_model(
        self,
        action: str,
        turn_id: str,
        response: Any,
        iteration: int,
        *,
        in_history: bool,
        tools: Any = None,
        declared_sha: list | None = None,
    ) -> None:
        """Record one returned model turn whole — its prose, thinking and calls as received — and
        the tool set it was offered (whole when it changed within the turn, else its hash)."""
        if self.monitor is None or not isinstance(response, ModelResponse):
            return
        extra: dict[str, Any] = {}
        if tools is not None:
            try:
                declared = dumps(tools.tool_definitions())
            except Exception:  # noqa: BLE001 — the declaration is context; the turn is the record
                declared = None
            if declared is not None:
                sha = hashlib.sha256(declared.encode("utf-8")).hexdigest()
                extra["tools_sha256"] = sha
                if declared_sha is not None and declared_sha[0] != sha:
                    extra["tools_json"] = declared
                    declared_sha[0] = sha
        await self._record(
            f"{self.role}.{action}.model_turn", level=9,
            summary=(
                f"{self.role} model turn: {len(response.tool_calls)} call(s), "
                f"{len(response.content or '')} chars of text"
            ),
            data={
                "iteration": iteration,
                **self._history_part(
                    "model", turn=turn_id, response_json=dumps(encode_response(response)),
                    in_history=in_history, **extra,
                ),
            },
        )

    def _grounds(self, handle: str) -> bool:
        """Whether a receipt can back a number (``provenance.store.is_evidence``)."""
        store = self._history_store()
        try:
            from auto_research.provenance.store import is_evidence

            receipt = store.get(handle) if store is not None else None
            return bool(receipt is not None and is_evidence(receipt))
        except Exception:  # noqa: BLE001 — unknown reads as navigation, the safe side
            return False

    def _paper_handle(self, document: DocumentRef) -> str | None:
        """The paper receipt whose PDF ``document`` is (by its receipted hash), if any."""
        store = self._history_store()
        if store is None:
            return None
        try:
            for receipt in store.receipts(kind="paper"):
                if receipt.source_sha256 == document.sha256:
                    return receipt.handle
        except Exception:  # noqa: BLE001 — a missing pin costs a pointer, not the turn
            return None
        return None

    def _history_store(self) -> Any | None:
        """The run's receipt store when this role carries one (figure handles come from it)."""
        return getattr(self, "receipts", None)

    def _result_receipt(self, call_id: str | None) -> str | None:
        """The handle of the text receipt a tool call minted for its output, when it minted one.

        Searched newest first: the call that just returned minted it, so the scan stops at once.
        """
        store = self._history_store()
        if store is None or not call_id:
            return None
        try:
            for receipt in reversed(store.receipts(kind="result")):
                if receipt.call_id == call_id:
                    return receipt.handle
        except Exception:  # noqa: BLE001 — a missing handle leaves the result unindexed, nothing else
            return None
        return None


# The unit subclasses AgentRole, so it is imported once AgentRole and TurnOutcome exist.
from auto_research.units.unit import TurnTask, Unit, UnitTurn, keyed_turn  # noqa: E402
# The coding pipeline (kind B) is the unit's (row K4): its chain, groups and conversation edits live
# in ``units.pipeline``; the old names here stay for their readers.
from auto_research.units.pipeline import (  # noqa: E402
    CHAIN_DRIVING_TOOLS as _CHAIN_DRIVING_TOOLS,
    Chain as _ChainDriver,
    authoring_result as _authoring_result,
    chain_decision as _chain_decision,
    compact_coding_span as _compact_coding_span,
    pipeline_target as _pipeline_target,
    recorded_chain,
    unanswered_call_ids as _unanswered_call_ids,
)


class ReviewerAgent(Unit):
    """Reviewer role: one loop per turn, one report, filed through ``turn_end`` (§2b).

    Every turn is a single ReAct loop whose only exit is ``turn_end``. The reviewer reaches its child
    units inside its own turn (``spawn``, ``rebrief``, ``wait_for_reply``; step 6a row S: nothing is
    routed by turns), weighs what their reports cite, and writes its :class:`ReviewerReport` with
    ``edit_report``. At the root holding the human edge (:meth:`route_turn`, the router's turn) the
    report is rendered to LaTeX and compiled by the ``turn_end`` check itself, so it is validated at
    the role's edge rather than composed after it; a spawned reviewer's (:meth:`_brief_turn`) goes to
    its parent. Nothing is composed on the reviewer's behalf: a loop that ends without an accepted
    ``turn_end`` raises.
    """

    role = "reviewer"
    definition_name = "reviewer"
    report_models = (ReviewerReport,)

    @keyed_turn
    @_one_turn_at_a_time
    async def route_turn(
        self,
        request: ResearchRequest,
        *,
        reply: str | None = None,
        files: Sequence[str] = (),
        brief: str | None = None,
        render: Any | None = None,
        human_attended: bool = False,
    ) -> "ReviewerReport":
        """One turn of the root holding the human edge (``graph.router``, keyed ``route@<n>``): its
        brief is the request (its receipt, the turn's ``task_receipt``: every route turn answers it,
        user ruling Q2 2026-11-30), with ``brief`` the human's first brief for the seat (the first turn
        only), and on a later turn the human's ``reply`` (a nudge: text, never a receipt) and the files
        the human sent (``files``: every one so far, ``input:`` receipts the reviewer may cite).
        ``render`` (a ``ReviewerRender``) makes the report part of the ``turn_end`` check. The scope:
        its own receipts, the request, the human's files, and what its children's reports cite.
        Returns the filed report."""
        from auto_research.provenance import ScopedLookup
        from auto_research.provenance.bindings import escape_reserved
        from auto_research.units.spawn import held_channel

        if self.sandbox is None or self.registry is None or self.receipts is None or self.report_dir is None:
            raise RuntimeError(
                "the reviewer needs its execution backend, the run's receipt store and a report folder; "
                "the runtime wires all three (units.wiring.wire_unit)"
            )
        store = self.receipts
        request_handle = _request_receipt(store, request)
        self._turn_admitted = [request_handle, *files]  # kept before the loop: read by a check after it
        lookup = self.citable(ScopedLookup(store, own_source=self.source, admitted=self._turn_admitted))
        self._reviews = getattr(self, "_reviews", 0) + 1
        workspace = self._review_workspace(lookup, f"review{self._reviews}.jsonl")
        history, history_base = await self._history_seed()
        payload: dict[str, Any] = {
            "request": request.model_dump(mode="json"),
            "request_receipt": request_handle,
            "your_turn": _route_instruction(first=reply is None, human_attended=human_attended,
                                            channel=held_channel(self)),
        }
        if brief:
            payload["brief"] = escape_reserved(brief)
        if reply is not None:
            payload["human_reply"] = reply
        if files:
            payload["human_files"] = [_human_file(store, h) for h in files]
        provider = self._review_source(lookup, workspace)
        end = await self.run_turn(TurnTask(
            action="route", messages=self.seed(history, payload), base=history_base,
            source=provider, task_receipt=request_handle,
            checks=UnitTurn(report=workspace, lookup=lookup, render=render,
                            viewable=self._viewable_by_message),
        ))
        filed = workspace.written_report
        if not end.filed or filed is None:
            # A refusal or a transient provider stop ends the loop without a filed report; the
            # budget case already raised inside `_react`. Either way nothing is composed here.
            raise RuntimeError("the reviewer's turn ended without an accepted turn_end")
        from auto_research.units.unit import _CALL

        call = _CALL.get()
        if render is not None and call is not None and call.record is not None and call.record.end is not None:
            # The turn was answered from its record (a kill between its end and result lines): its
            # accepted report is rendered again into its version's folder, in the run's formats, so the
            # published report keeps its files (main's ruling S1-R2). A live accepted turn_end rendered it.
            render(filed, lookup)
        await self._record(
            "reviewer.route.filed", level=2,
            summary="reviewer filed its report to the human",
            data={"report": filed.model_dump(mode="json"), "path": str(workspace.report_path)},
        )
        return filed

    @property
    def admitted_receipts(self) -> list[str]:
        """What the reviewer's latest route turn may cite beyond its own receipts: the request's receipt,
        the human's files, and what its children's reports cite (``Unit.citable``); kept when the turn's
        model call fails, so a check outside the turn reads the scope it had."""
        return [*getattr(self, "_turn_admitted", ()), *self._received]

    def receive_child_report(self, child: str, report: Any) -> list[str]:
        """The figures ``child``'s delivered report placed, each as the reviewer places it: its receipt
        handle, then its caption (step 6a row S; the spawn registry's delivery shows them)."""
        figures = list(getattr(report, "figures", None) or [])
        if not figures or self.receipts is None:
            return []
        by_sha = {r.sha256: r.handle for r in self.receipts.receipts(kind="figure")}
        return [f"{by_sha[f.sha256]} {f.caption}" for f in figures if f.sha256 in by_sha]

    def _review_workspace(self, lookup: Any, name: str) -> ReportWorkspace:
        """A reviewer turn's report workspace, ``name`` its record file: the report kind's class and
        surface, checked against ``lookup`` (the turn's citable scope) by the reviewer's own walk of
        its nested prose."""
        from auto_research.agents.reviewer_tools import REVIEWER_EDIT_DESCRIPTION, reviewer_claims
        from auto_research.provenance import check_report_fields

        source, kind = self.source, self.report_kind
        return ReportWorkspace(
            report_path=report_record_path(Path(self.report_dir), name),
            report_model=kind.model,
            catalog={},
            own_source=source,
            prose_fields=kind.fields,
            status_values=kind.status_values,
            brief_ids=kind.briefs,
            receipts=lookup,
            receipt_source=source,
            provenance_check=lambda r: check_report_fields(reviewer_claims(r), lookup, own_source=source),
            report_class=self.definition.report,
            edit_description=REVIEWER_EDIT_DESCRIPTION,
            viewable=self._viewable_by_message,
        )

    def _review_source(self, lookup: Any, workspace: ReportWorkspace | None) -> Any:
        """A reviewer turn's tools: its execution source (the shell, its toolkit's tools, its read and
        web tools; user ruling 2026-12-04 1, D9) with its ``papers`` set as extra tools: this turn's
        paper reader and the knowledge base's ``text_search``."""
        from auto_research.agents.librarian_tools import text_search_tool
        from auto_research.agents.paper_tools import PaperReader
        from auto_research.env import papers_dir as _papers_dir
        from auto_research.guard.inputs import Scope

        # The knowledge base the reader takes titles and identifiers from: the unit's, or the
        # default database `text_search` itself falls back to, so the two never disagree.
        storage = getattr(self.retrieval, "storage", None) or Storage()
        papers = _papers_dir().resolve()
        reader = PaperReader(
            # A paper receipt is evidence: only a PDF in the papers folder becomes one, never a file
            # a run wrote (a worker's scratch PDF had read as a paper).
            self.receipts, lookup, source=self.source,
            allowed=lambda p: Path(p).resolve().is_relative_to(papers),
            storage=storage,
            unreadable_action="state it as a limitation if the review depended on it",
        )
        extra = [reader.tool()]
        if "papers" in self.definition.tool_sets:
            # Its searches are receipted under its source, the record of where it looked.
            scope = Scope(store=self.receipts, source=self.source, opener=getattr(self, "opener", None))
            extra.append(text_search_tool(self.retrieval, storage, scope))
        return self.execution_source(report_workspace=workspace, extra_tools=extra)

    async def _brief_turn(self, payload: dict[str, Any], *, answer: Any = None) -> tuple[Any, UnitTurn, Any]:
        """A turn from a brief (a spawned reviewer's, or a starting seat under a parent): the reviewer's
        tools, report and validators; its scope its own receipts, the brief and what its children's
        reports cite. Its report reaches its parent; no format is rendered (the human edge is the root's,
        :meth:`route_turn`). With ``answer`` (a
        job, row RC2) the same tools and scope write that answer, its review count unmoved."""
        from auto_research.provenance import ScopedLookup

        if self.sandbox is None or self.registry is None or self.receipts is None or self.report_dir is None:
            raise RuntimeError("a reviewer needs its execution backend, the run's receipt store and a report "
                               "folder; the runtime wires all three (units.wiring.wire_unit)")
        admitted = [payload["brief_receipt"]] if payload.get("brief_receipt") else []
        lookup = self.citable(ScopedLookup(self.receipts, own_source=self.source, admitted=admitted))
        if answer is not None:
            held = answer(lookup)
            source = self._review_source(lookup, None)
            source.answer_workspace = held
            return (source, UnitTurn(report=held, lookup=lookup, viewable=self._viewable_by_message),
                    lambda: held.written_report)
        self._reviews = getattr(self, "_reviews", 0) + 1
        workspace = self._review_workspace(lookup, f"brief{self._reviews}.jsonl")
        checks = UnitTurn(report=workspace, lookup=lookup, render=None,
                          viewable=self._viewable_by_message)
        return self._review_source(lookup, workspace), checks, lambda: workspace.written_report

    # -- its record of a turn (step 5 R2d): the report, and the render the graph reads after it --

    def _turn_result(self, entry: str, value: Any, kwargs: Mapping[str, Any]) -> dict[str, Any]:
        data = super()._turn_result(entry, value, kwargs)
        render = kwargs.get("render")
        if render is not None:
            data["render"] = _render_record(render)
        return data

    def _result_value(self, entry: str, data: Mapping[str, Any], kwargs: Mapping[str, Any], *,
                      turn: str | None = None) -> Any:
        render = kwargs.get("render")
        if render is not None and data.get("render") is not None:
            _render_restore(render, data["render"])
        return super()._result_value(entry, data, kwargs, turn=turn)

    def _turn_state(self) -> dict[str, Any]:
        return {"reviews": getattr(self, "_reviews", 0)}

    def _restore_turn(self, state: Mapping[str, Any], result: Mapping[str, Any],
                      rows: Sequence[Mapping[str, Any]] = ()) -> None:
        self._reviews = int(state.get("reviews") or 0)


def _render_record(render: Any) -> dict[str, Any]:
    """What the graph reads of a reviewer turn's ``ReviewerRender`` after it: each format's file and
    the problems and renderer errors of its last attempt."""
    def path(value: Any) -> str | None:
        return str(value) if value is not None else None

    out: dict[str, Any] = {"attempts": render.attempts}
    if render.render is not None:
        out["render"] = {"tex_path": path(render.render.tex_path), "problems": list(render.render.problems)}
    if render.compile is not None:
        out["compile"] = {"pdf_path": path(render.compile.pdf_path),
                          "glyph_problems": list(render.compile.glyph_problems),
                          "errors": list(render.compile.errors)}
    if render.html is not None:
        out["html"] = {"html_path": path(render.html.html_path), "problems": list(render.html.problems),
                       "errors": list(render.html.errors)}
    return out


def _render_restore(render: Any, data: Mapping[str, Any]) -> None:
    """Put a recorded render (:func:`_render_record`) on the caller's ``ReviewerRender``."""
    from auto_research.report.html import HtmlResult
    from auto_research.report.render import CompileResult, RenderResult

    def path(value: Any) -> Path | None:
        return Path(value) if value else None

    render.attempts = int(data.get("attempts") or 0)
    if data.get("render") is not None:
        render.render = RenderResult(tex_path=path(data["render"]["tex_path"]),
                                     problems=list(data["render"]["problems"]))
    if data.get("compile") is not None:
        c = data["compile"]
        render.compile = CompileResult(pdf_path=path(c["pdf_path"]), glyph_problems=list(c["glyph_problems"]),
                                       errors=list(c["errors"]))
    if data.get("html") is not None:
        h = data["html"]
        render.html = HtmlResult(html_path=path(h["html_path"]), problems=list(h["problems"]),
                                 errors=list(h["errors"]))


def _request_receipt(store: Any, request: ResearchRequest) -> str:
    """The research request as an input receipt (``input:hN``), one per distinct text.

    The request's own numbers — an identifier, a band the human named — reach every role's
    task, and a role that repeats one quotes it from this receipt, ``{{input:hN "…"}}``.
    """
    text = request.question + (f"\n\n{request.context}" if request.context else "")
    return store.mint_input(text, kind="human", produced_by="research_request").handle


def _route_instruction(*, first: bool, human_attended: bool, channel: Iterable[str]) -> str:
    """The root reviewer's task for a route turn (``ReviewerAgent.route_turn``), naming only the channel
    tools it holds (``channel``, ``units.spawn.held_channel``: ``rebrief`` with children or a spawn list,
    ``spawn`` with a spawn list; user ruling 2026-11-30)."""
    start = ("A new research request. Scope it and plan the work." if first else
             "The human replied to your report (human_reply). Discuss it with them where useful.")
    human = ("Your report is sent to the human as a document, and their reply starts your next turn."
             if human_attended else
             "No human attends this run: your report is published and the run ends.")
    held = set(channel)
    uses = ["list_peers names them"] + [text for tool, text in (
        ("rebrief", "rebrief hands one its next brief"), ("spawn", "spawn starts a new one")) if tool in held]
    team = (f" Your child units do the work: {', '.join(uses)}, and their reports arrive in your inbox "
            "(wait_for_reply waits for them)." if held & {"rebrief", "spawn"} else "")
    return (
        f"{start}{team} "
        "When the work answers the request, or an honest limitation stands, write the report to the "
        "human with write_report and edit_report: title, abstract, sections, key_findings, figures and "
        f"tables (turn_end typesets it and names anything it cannot typeset). {human} Then call turn_end."
    )


def _figure_labels(source: str, figures: Sequence[FigureRef]) -> list[str]:
    """Each catalog figure as its citable label and caption, ``[source:k] caption`` (B18)."""
    return [f"[{source}:{k}] {fig.caption}" for k, fig in enumerate(figures, 1)]


def _human_file(store: Any, handle: str) -> dict[str, Any]:
    """A file the human sent, as the reviewer reads it: its handle, kind and caption."""
    receipt = store.get(handle)
    if receipt is None:
        return {"handle": handle, "missing": True}
    return {"handle": handle, "kind": receipt.kind, "caption": receipt.caption}


def _receipt_handles_for_figures(store: Any, figures: Sequence[FigureRef]) -> list[str]:
    """The receipt handle of each figure, matched by content hash (the lead cites FigureRefs)."""
    by_sha = {r.sha256: r.handle for r in store.receipts(kind="figure")}
    return list(dict.fromkeys(by_sha[f.sha256] for f in figures if f.sha256 in by_sha))


class LibrarianIOAgent(Unit):
    """Librarian: research the literature for a request in one loop, and file what it found.

    One ReAct loop that ends only through ``turn_end`` (CLAUDE.md §2b), the same unit as every
    other graph role. It plans what to look for, searches, opens papers and pages in full, and
    writes a :class:`LiteratureReport` inside the loop whose findings cite what it read by handle.
    Each document it opens is minted as a paper/web receipt in the run's receipt store
    (:mod:`auto_research.sources.receipts`), and those receipts are handed on with the report.
    """

    role = "librarian_io"
    definition_name = "librarian_io"
    report_models = (LiteratureReport,)

    def __init__(
        self,
        *,
        sources: Mapping[str, QuerySource] | None = None,
        storage: Storage | None = None,
        model: CallableModel | None = None,
        model_group: ModelGroupHandle | None = None,
        model_name: str | None = None,
        prompt: str | None = None,
        monitor: RunMonitor | None = None,
    ):
        super().__init__(
            model=model,
            model_group=model_group,
            model_name=model_name,
            prompt=prompt,
            monitor=monitor,
        )
        self.sources = dict(sources) if sources is not None else _default_sources()
        self.storage = storage or Storage()
        # This librarian's working folder (set by the runtime): its per-pass report JSONL and the
        # fetched web pages live here. Papers go to the shared papers dir, where the knowledge
        # base points at them.
        self.report_dir: Path | None = None
        self.agent_key: str | None = None
        self._pass = 0
        # The run's ONE receipt store (the runtime sets it: `ReceiptStore.for_run(run_dir)`). Unwired
        # — a standalone call with no run — the working folder stands in for the run directory, so
        # the call still mints and checks real receipts, beside that folder and outside it.
        self.receipts: ReceiptStore | None = None
        # Every document the last pass opened, by handle (its parent may cite only those its filed
        # report cites: the spawn registry's delivery, ``cited_receipts``).
        self.last_receipts: dict[str, Receipt] = {}

    def _backend_tools(self) -> Any:
        """Its execution backend's tools as extra tools of its literature provider (user rulings
        2026-12-04 1, Q5): every tool its execution source (``Unit.execution_source``: validated,
        bracketed and receipted under its source) declares and its definition grants (its shell,
        environment and toolkit tools), read again at each reading (:class:`_LiveTools`), so a toolkit
        view the turn moves to (``Unit.take_toolkit``, after the source is built) is what it declares.
        None without a backend wired (a librarian built alone)."""
        if self.sandbox is None or self.registry is None:
            return ()
        return _LiveTools(self, self.execution_source())

    def _literature_provider(self, name: str) -> Any:
        """A librarian turn's source: its ``literature`` tool set, its execution backend's tools
        (:meth:`_backend_tools`) and its report (its own editor, the literature report's:
        ``report_models``), minting under the unit's source; its citable scope widened by what its
        children's reports cite (``Unit.citable``). ``name``: the report record's file."""
        import tempfile

        from auto_research.agents.librarian_tools import LibrarianToolProvider

        work_dir = self.report_dir or Path(tempfile.mkdtemp(prefix="librarian_"))
        if self.receipts is None:
            self.receipts = ReceiptStore.for_run(work_dir)
        provider = LibrarianToolProvider(
            self.sources,
            storage=self.storage,
            store=self.receipts,
            report_path=report_record_path(work_dir, name),
            papers_dir=papers_dir(),
            source_key=self.source,
            record=self._record,
            extra_tools=self._backend_tools(),
        )
        self.citable(provider.scope)
        return provider

    async def _brief_turn(self, payload: dict[str, Any], *, answer: Any = None) -> tuple[Any, UnitTurn, Any]:
        """A turn from a brief (every librarian turn, step 6a row S): its literature tools and report. With
        ``answer`` (a job, row RC2) its literature tools and scope write that answer instead, through
        the shared editor; its pass count is unmoved."""
        if answer is not None:
            provider = self._literature_provider("literature_answer.jsonl")
            held = provider.answer_workspace = answer(provider.scope)
            return provider, UnitTurn(report=held), lambda: held.written_report
        self._pass += 1
        provider = self._literature_provider(f"literature_brief{self._pass}.jsonl")

        async def filed() -> LiteratureReport | None:
            report = provider.written_report
            return None if report is None else await self._literature_filed(provider, report)

        return provider, UnitTurn(report=provider), filed

    # -- its record of a turn (step 5 R2d): the report, and the documents the pass opened --

    def _turn_result(self, entry: str, value: Any, kwargs: Mapping[str, Any]) -> dict[str, Any]:
        return {**super()._turn_result(entry, value, kwargs), "opened": sorted(self.last_receipts)}

    def _result_value(self, entry: str, data: Mapping[str, Any], kwargs: Mapping[str, Any], *,
                      turn: str | None = None) -> Any:
        self._reopen(data)
        return super()._result_value(entry, data, kwargs, turn=turn)

    def _reopen(self, data: Mapping[str, Any]) -> None:
        """``last_receipts`` as a recorded pass left it: its opened documents, by handle, from the
        run's receipt store."""
        store = self.receipts
        found = {h: store.get(h) for h in data.get("opened") or ()} if store is not None else {}
        self.last_receipts = {h: r for h, r in found.items() if r is not None}

    async def _restored_source(self, source: Any, ledger: Any) -> None:
        """The documents the pass opened before the run stopped are opened on the rebuilt provider
        again (its ``captures``: what its report may support a finding with): each paper or page
        whose reading began the result of a call that opened it, ``[<handle>] …``."""
        captures, store = getattr(source, "captures", None), self.receipts
        if captures is None or store is None:
            return
        own = f"[{self.source}:"
        for row in ledger.results:
            data = row.get("data") or {}
            text = str(data.get("text") or "")
            if data.get("is_error") or not text.startswith(own) or "]" not in text:
                continue
            receipt = store.get(text[1:text.index("]")])
            if receipt is not None and receipt.kind in ("paper", "web"):
                captures.setdefault(receipt.handle, receipt)

    def _turn_state(self) -> dict[str, Any]:
        return {"pass": self._pass}

    def _restore_turn(self, state: Mapping[str, Any], result: Mapping[str, Any],
                      rows: Sequence[Mapping[str, Any]] = ()) -> None:
        self._pass = int(state.get("pass") or 0)
        if result.get("result") is not None:
            self._reopen(result["result"])

    async def _literature_filed(self, provider: Any, report: LiteratureReport) -> LiteratureReport:
        """A filed literature report as the run keeps it: its attributed values listed, its record
        rewritten, the documents opened kept, the filing recorded and the memory laid down."""
        # The verify-against-the-PDF list: every value the report attributes to a paper, collected by
        # the runtime so a person can check each one (papers are cited, never text-matched).
        report = report.model_copy(update={"attributed_values": provider.attributed_values(report)})
        provider.report_path.write_text(report.model_dump_json() + "\n", encoding="utf-8")
        self.last_receipts = dict(provider.captures)
        await self._record(
            "librarian_io.research.filed",
            level=3,
            summary=(
                f"Librarian filed {len(report.findings)} finding(s) over "
                f"{len(provider.captures)} document(s); status {report.status}"
            ),
            data={
                "report": report.model_dump(mode="json"),
                "receipts": {h: r.model_dump(mode="json") for h, r in provider.captures.items()},
            },
        )
        await self._lay_down_memory(report, provider.paper_ids)
        return report

    async def _lay_down_memory(self, report: LiteratureReport, paper_ids: Mapping[str, int]) -> None:
        """Record each finding as memory on the papers it cites, so later runs retrieve it.

        Appended, never replacing: an earlier run's notes on the same paper answer a different
        question and stay searchable beside these.
        """
        for handle, paper_id in paper_ids.items():
            claims = [f.claim for f in report.findings if handle in f.support]
            if not claims:
                continue
            try:
                await self.storage.insert_memory(
                    MemoryRecord(
                        paper_id=paper_id,
                        summary=claims[0][:300],
                        tags=[],
                        mem_abbrev="\n".join(claims),
                    )
                )
            except Exception as exc:  # noqa: BLE001 — memory is a convenience, not the record
                await self._record(
                    "librarian_io.memory.error", level=3,
                    summary=f"could not store memory for {handle}", data={"error": repr(exc)},
                )


class _LiveTools:
    """A unit's execution source's granted tools as ``ExtraTool`` pairs, read from the source each time
    they are iterated (its registry is the unit's, re-pinned in place when the unit's toolkit view
    moves), so a provider holding them as extra tools declares what the source declares now."""

    def __init__(self, unit: Any, backend: Any) -> None:
        self.unit, self.backend = unit, backend

    def __iter__(self) -> Iterator[tuple[dict, Any]]:
        granted = self.unit.granted_tools(self.backend)
        for definition in self.backend.tool_definitions():
            if definition.get("name") in granted:
                yield definition, functools.partial(self.backend.execute, definition["name"])


#: The media trigger of a segment boundary (R3), moved into the harness (B5); the old name stays.
from auto_research.harness.context import media_trigger as _media_trigger  # noqa: E402


class AnalystAgent(Unit):
    """An analyst: does what its brief asks and files one ``AnalystReport`` through ``turn_end``.

    One definition, class, report and prompt for every analyst (step 6a row S, user rulings
    2026-11-30): what a unit does is its brief, and what it may do is its seat (its execution
    backend, tool sets, reach and grant). An analyst with an execution backend runs the toolkit's
    tools in its jailed REPL (``SandboxToolProvider``, :meth:`Unit.execution_source`), every analyst
    (user ruling 2026-12-04 1); one whose grant lists
    definitions spawns children and re-briefs them inside its own turn; one whose grant names a toolkit
    holds that toolkit's coding pipeline for every turn (``Unit._seat_react``, row K6).

    Every turn is a turn from a brief (:meth:`Unit.run_brief`, keyed ``brief/<n>`` by its parent's
    spawn registry) or a job's answer. Its session history is the run ledger: each turn after the first
    starts from the earlier turns rebuilt from it. Its figure catalog holds its own figures (``self``)
    and, one slot per child, the figures each child's delivered report placed
    (:meth:`receive_child_report`), so ``[<child>:k]`` places a child's figure. A turn whose backend or
    backend is not wired refuses as a wiring error (ruling Q3, 2026-11-21): nothing composes a
    report on its behalf (§9.3.1).
    """

    role = "analyst"
    definition_name = "analyst"
    report_models = (AnalystReport,)

    def __init__(
        self,
        *,
        sandbox: Any | None = None,  # PersistentSandbox | None — avoid circular import
        registry: Any | None = None,  # ToolkitRegistry | None
        human_handler: Any | None = None,
        model: CallableModel | None = None,
        model_group: ModelGroupHandle | None = None,
        model_name: str | None = None,
        prompt: str | None = None,
        monitor: RunMonitor | None = None,
    ):
        super().__init__(
            model=model,
            model_group=model_group,
            model_name=model_name,
            prompt=prompt,
            monitor=monitor,
        )
        self.sandbox = sandbox
        self.registry = registry
        self.human_handler = human_handler
        self.last_tool_results: list[ToolResult] = []
        self.agent_key: str | None = None
        self.report_dir: Path | None = None
        self.receipts: ReceiptStore | None = None
        # V-4: the figure catalog, append-only for the unit's life: ``self`` the figures its own tools
        # produced, and one slot per child holding the figures its delivered reports placed.
        self._figure_catalog: dict[str, list[FigureRef]] = {"self": []}
        self._round = 0
        self._last_report: AnalystReport | None = None

    # -- the report --------------------------------------------------------------------------------

    def _make_report_workspace(self) -> ReportWorkspace | None:
        """This turn's report workspace (V-4), or None when no report dir is wired: its record file
        named by role, model and the unit's turn count; its surface its report kind's (one
        ``analyst_report``), its briefs :attr:`Unit.report_briefs`; its figures the catalog's; its
        citable scope its own receipts, what the reports it received cite (``Unit.citable``)."""
        report_dir = self.report_dir
        if report_dir is None:
            return None
        kind = self.report_kind
        workspace = ReportWorkspace(
            report_path=round_report_path(
                report_dir,
                role=self.role,
                model=_model_label(self.model) or "model",
                round_n=self._round,
            ),
            report_model=kind.model,
            catalog=self._figure_catalog,
            own_source="self",
            prior_report=self._last_report,
            prose_fields=kind.fields,
            status_values=kind.status_values,
            brief_ids=self.report_briefs,
            report_class=self.definition.report,
            receipts=self.citable(_receipt_scope(self.receipts, self.agent_key and self.source)),
            receipt_source=self.agent_key and self.source,
        )
        workspace.viewable = self._viewable_by_message
        return workspace

    async def _brief_turn(self, payload: dict[str, Any], *, answer: Any = None) -> tuple[Any, UnitTurn, Any]:
        """A turn from a brief: its execution source (started as the turn starts,
        ``Unit._start_processes``) and the environment named in the task. With ``answer`` (a job, row
        RC2) the same tools write that answer; its turn count, tool results, figure catalog and last
        report are unmoved (the answer's figures go to a list of the turn's own)."""
        if self.sandbox is None or self.registry is None:
            raise RuntimeError(
                "an analyst needs a sandbox and a toolkit registry, its execution backend; "
                "the runtime wires both (units.wiring.wire_unit)"
            )
        payload["environment"] = _environment_brief(self.sandbox)
        catalogue = self._catalogue()
        if catalogue:
            # What it can run: its own toolkit's tools, as its registry serves them at the turn's start.
            payload["tools"] = f"Available sandbox tools:\n{catalogue}"
        if answer is not None:
            held = answer(self.citable(_receipt_scope(self.receipts, self.agent_key and self.source)))
            source = self.execution_source(figure_sink=[])
            source.answer_workspace = held
            return (source, UnitTurn(report=held, viewable=self._viewable_by_message),
                    lambda: held.written_report)
        self.last_tool_results = []
        self._round += 1
        workspace = self._make_report_workspace()
        provider = self.execution_source(figure_sink=self._figure_catalog.setdefault("self", []),
                                         report_workspace=workspace)
        if self._figure_catalog.get("self"):
            # B18: the citable label of every figure an earlier turn produced (a new one is labelled in
            # the tool result that makes it); text only, the images are not resent.
            payload["your_figures"] = _figure_labels("self", self._figure_catalog["self"])

        def filed() -> AnalystReport | None:
            self.last_tool_results = list(getattr(provider, "results", None) or [])
            report = workspace.written_report if workspace is not None else None
            if report is not None:
                self._last_report = report
            return report

        return provider, UnitTurn(report=workspace, viewable=self._viewable_by_message), filed

    def _catalogue(self) -> str | None:
        """The tool catalogue its turn names (main's ruling on row E1's F4, 2026-12-04): the tools of every
        toolkit it reaches (``units.definitions.toolkits_reached``): its own registry's first (the
        toolkits it runs, at the commits its REPLs pin, a reload shown), then each toolkit only a child
        or a definition its grant may spawn runs, read from that toolkit's checkout as it stands (read
        again when a checkout moved, row K7) and labelled with the children and definitions that run it,
        so it briefs them on exact tools. A toolkit no unit it reaches runs is left out (a spawn cannot
        change a child's toolkits, so those tools would serve nobody it briefs)."""
        from auto_research.units.definitions import load_definitions, toolkits_reached

        catalogue = getattr(self.registry, "tool_catalogue", None)
        parts = [catalogue()] if catalogue is not None else []
        templates = self.__dict__.get("_spawn_templates")
        if templates is None and self.definition.grant is not None and self.definition.grant.spawn:
            templates = self._spawn_templates = load_definitions()  # frozen for the run: read once
        children = self._children_seats()
        others = {kit: runners for kit, runners in toolkits_reached(
            self.definition, children=children, templates=templates).items() if runners}
        if others:
            parts.append(self._reached_catalogue(others, children=set(children)))
        return "\n".join(part for part in parts if part) or None

    def _children_seats(self) -> dict[str, Any]:
        """Its live children (a starting seat under it included; not one that failed or stopped), by
        instance name, each definition as its seat file holds it (``Spawner.children_of``'s reading)."""
        right = getattr(self, "spawn_right", None)
        spawner = getattr(right, "spawner", None)
        if spawner is None:
            return {}
        found: dict[str, Any] = {}
        for held in spawner.children.values():
            if held.parent != right.instance or held.status in ("failed", "stopped"):
                continue
            seat = getattr(getattr(held, "unit", None), "seat", None)
            record = spawner.run.instances.get(held.instance)
            definition = getattr(seat, "definition", None) or getattr(record, "definition", None)
            if definition is not None:
                found[held.instance] = definition
        return found

    def _reached_catalogue(self, others: Mapping[str, tuple[str, ...]], *, children: set[str]) -> str:
        """The tools of each toolkit in ``others`` (toolkit -> who runs it), which this unit does not run
        itself: one block per toolkit naming its runners (those in ``children`` its children, to brief;
        the others definitions its grant may spawn, to spawn), from a registry over those checkouts kept
        for the unit's life and read again when a checkout's HEAD moved."""
        from auto_research.sandbox.registry import ToolkitRegistry
        from auto_research.toolkit_contract import toolkit_named

        held = self.__dict__.get("_reached_registry")
        if held is None or held[0] != tuple(others):
            held = self._reached_registry = (tuple(others), ToolkitRegistry([toolkit_named(k) for k in others]))
        else:
            held[1].refresh()
        registry = held[1]
        lines: list[str] = []
        for kit, runners in others.items():
            tools = [registry.describe_tool(name) for name in registry.list_tools() if registry.toolkit_of(name) == kit]
            if tools:
                kids = [r for r in runners if r in children]
                spawnable = [r for r in runners if r not in children]
                said = ([f"your children {', '.join(kids)} (brief one to call these)"] if kids else []) + (
                    [f"the definitions {', '.join(spawnable)} your grant may spawn (spawn one to call these)"]
                    if spawnable else [])
                lines.append(f"Available tools in {kit}, run by {'; and by '.join(said)}:")
                lines += [f"  {tool}" for tool in tools]
        return "\n".join(lines)

    def receive_child_report(self, child: str, report: Any) -> list[str]:
        """The figures ``child``'s delivered report placed, folded into its slot of the catalog
        (append-only, deduped by file and hash) so the analyst places one as ``[<child>:k]``; returns
        each placed figure's label line, as the delivery shows them (step 6a row S)."""
        figures = list(getattr(report, "figures", None) or [])
        if not figures:
            return []
        slot = self._figure_catalog.setdefault(child, [])
        for figure in figures:
            if all((str(f.path), f.sha256) != (str(figure.path), figure.sha256) for f in slot):
                slot.append(figure)
        index = {(str(f.path), f.sha256): k for k, f in enumerate(slot, 1)}
        return [f"[{child}:{index[(str(f.path), f.sha256)]}] {f.caption}" for f in figures]

    # -- its record of a turn (step 5 R2d): the report; its tool results rebuilt from the turn's --

    def _result_value(self, entry: str, data: Mapping[str, Any], kwargs: Mapping[str, Any], *,
                      turn: str | None = None) -> Any:
        report = super()._result_value(entry, data, kwargs, turn=turn)
        if turn is not None:
            self.last_tool_results = recorded_tool_results(self._ledger_rows(), self.agent_key or self.role,
                                                           turn, self.receipts)
        if report is not None:
            self._last_report = report
        return report

    def _after_restored(self, end: Any) -> None:
        self.last_tool_results = recorded_tool_results(self._ledger_rows(), self.agent_key or self.role,
                                                       end.turn, self.receipts)

    def _result_raised(self, entry: str) -> None:
        self.last_tool_results = []  # a raised entry leaves none, as the live one does

    async def _restored_source(self, source: Any, ledger: Any) -> None:
        """The figures the turn's toolkit and shell calls made before the run stopped join the
        figure catalog as the calls' own results put them there (``SandboxToolProvider.finish``:
        in call order, once per file and hash), so their ``[self:k]`` labels stay what they were."""
        from auto_research.agents.history import HISTORY_KEY, figures_from

        sink = getattr(source, "figure_sink", None)
        if sink is None:
            return
        for row in ledger.results:
            data = row.get("data") or {}
            if data.get("call_context") is None:
                continue
            for figure in figures_from((data.get(HISTORY_KEY) or {}).get("figures") or ()):
                if all((str(f.path), f.sha256) != (str(figure.path), figure.sha256) for f in sink):
                    sink.append(figure)

    def _turn_state(self) -> dict[str, Any]:
        return {"round": self._round, "figures": {
            key: [f.model_dump(mode="json") for f in slot] for key, slot in self._figure_catalog.items()}}

    def _restore_turn(self, state: Mapping[str, Any], result: Mapping[str, Any],
                      rows: Sequence[Mapping[str, Any]] = ()) -> None:
        self._round = int(state.get("round") or 0)
        figures = state.get("figures") or {}
        self._figure_catalog = {key: [FigureRef.model_validate(f) for f in slot] for key, slot in figures.items()}
        self._figure_catalog.setdefault("self", [])
        report = (result.get("result") or {}).get("report")
        if report is not None and not result.get("raised"):
            self._last_report = AnalystReport.model_validate(report)
        if result.get("raised"):
            self.last_tool_results = []  # a raised entry leaves none, as the live one does
        elif rows and result.get("turn"):
            self.last_tool_results = recorded_tool_results(rows, self.agent_key or self.role,
                                                           str(result["turn"]), self.receipts)

    def _restore_received(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """As every unit's, then the children's figures folded into its catalog again (review S2 4): a
        child's report delivered after its last recorded turn state (a kill before its next result line,
        or a turn the run stopped in) placed its figures live, so every delivery is folded again in put
        order (append-only and deduped, so each label a delivered text names resolves as it did)."""
        super()._restore_received(rows)
        for row in sorted(rows, key=lambda r: r.get("sequence") or 0):
            data = row.get("data") or {}
            if (row.get("event") == "inbox.put" and data.get("kind") == "report" and data.get("figures")
                    and data.get("to") == (self.agent_key or self.role) and data.get("from")):
                placed = [FigureRef.model_validate(f) for f in data["figures"]]
                self.receive_child_report(str(data["from"]), SimpleNamespace(figures=placed))

    # -- one tool driven outside a turn (the authoring benchmark) ---------------------------------

    @_one_turn_at_a_time
    async def drive_authoring(
        self,
        tool_spec: ToolSpec,
        *,
        toolkit_root: Path,
        worktree_base: Path,
        direct_branch: str | None = None,
        colead: Any | None = None,
        human_handler: Any | None = None,
        coder: Any | None = None,
        allow_correlated_review: bool = False,
    ) -> MergeFlowResult:
        """Drive one tool through authoring as the plan owner (§9.3 B-topology, A1).

        Builds + connects an ``AuthoringSession`` for ``tool_spec``, then runs the lead's ReAct
        loop over it: the lead steers the Sonnet coder (``message`` to ``coder``) and submits to the
        deterministic gate + GPT co-lead review (``submit_for_review``); the coder is seeded with
        the brief first. The commit happens inside ``submit`` on gate-pass ∧ review-pass (the lead
        never self-approves). Returns the terminal ``MergeFlowResult`` (committed → the strategy
        resumes; failed → it finalizes) read off the session. Owns the session lifecycle
        (``aclose`` in ``finally``); the LLM never issues git — ``build_authoring_session`` /
        ``approve_edit`` do (§9.9).

        ``coder`` overrides the author member (``None`` = the configured one, every production
        caller) and ``allow_correlated_review`` permits a same-provider co-lead; both exist so a
        benchmark can sweep the author and the reviewer with the rest of the loop byte-identical,
        and both are documented on ``merge_flow.build_authoring_session``.
        """
        from auto_research.sandbox.merge_flow import build_authoring_session

        session = build_authoring_session(
            tool_spec,
            target=_pipeline_target(self),
            lead=self,
            toolkit_root=toolkit_root,
            worktree_base=worktree_base,
            colead=colead,
            human_handler=human_handler,
            coder=coder,
            allow_correlated_review=allow_correlated_review,
            direct_branch=direct_branch,
            monitor=self.monitor,
        )
        await session.connect()
        # Publish the live session so a human interrupt can close it: on a stop this `finally`
        # leaves it to the interrupt cleanup, which resets the branch after the sandboxes are
        # killed (D8). Whichever closes it clears the handle, and `aclose` is idempotent.
        slot = f"{self.agent_key or self.role}/drive_authoring"
        if self.run_control is not None:
            self.run_control.authoring_sessions[slot] = session
        try:
            return await self._drive_authoring_loop(session, tool_spec, human_handler)
        finally:
            held = self.run_control.authoring_sessions if self.run_control is not None else {}
            if _run_ending(self.run_control) and held.get(slot) is session:
                pass  # the stop's cleanup resets it, after the sandboxes are killed (D8)
            else:
                await session.aclose()
                if held.get(slot) is session:
                    del held[slot]

    async def _drive_authoring_loop(
        self, session: Any, tool_spec: ToolSpec, human_handler: Any | None
    ) -> MergeFlowResult:
        """The lead's ReAct loop over a connected session (split out so the lifecycle stays in a
        clean ``try/finally`` in :meth:`drive_authoring`)."""
        from auto_research.sandbox.opener import Opener

        base = self.tools
        roots = list(getattr(base, "roots", []) or []) + [session.worktree]
        # Its reads answered inside a jail mounting those roots (step 3), closed with the session's loop.
        opener = Opener.for_unit(read=roots, tmp=None, label="opener-drive-authoring")
        tools = ReadOnlyToolProvider(
            roots=roots,
            retrieval=getattr(base, "retrieval", None),
            web_source=getattr(base, "web_source", None),
            include_text_search=False,  # authoring steers code, not the papers KB
            authoring_session=session,
            opener=opener,
        )

        # Seed the coder with the brief settled in decide_authoring, then steer it.
        await session.drive(session.initial_message)

        payload = {
            "request": (
                "You are authoring the tool below into the toolkit. You are the plan owner driving "
                "a Sonnet coder — it executes, you decide. It has been given the brief and produced "
                "a first attempt."
            ),
            "tool_spec": session.tool_spec.model_dump(mode="json"),
            "loop_semantics": (
                "Inspect the coder's work with read_file/list_dir. Steer it with message to the coder, "
                "giving concrete algorithm-level instructions (signature, exact procedure, edge "
                "cases, the tests it must add). When you believe the tool and its tests are right, "
                "call submit_for_review: it runs the toolkit's CI pipeline, then the review by a "
                "co-lead from a vendor apart from the coder's, and commits automatically on "
                "pipeline-pass AND review-pass — approval rests with them. On a pipeline failure "
                "(mechanical; each failed job names its checks), fix the underlying cause by messaging "
                "the coder, with every check kept at its strength. On a review rejection, either steer the "
                "coder to address it (message to the coder) or, when you believe a challenge is "
                "unfounded or "
                "already handled, defend it with respond_to_review — the co-lead reconsiders and may "
                "concede to a sound argument (it commits if persuaded and the CI pipeline still passes). "
                "When the tool commits you are done; if it cannot be made mergeable within the "
                "budget, conclude honestly — an honest failure is a correct outcome, never fabricate "
                "a result to force a pass."
            ),
        }
        seed = [
            ModelMessage(role="system", content=self.prompt),
            ModelMessage(role="user", content=_payload_text(payload)),
        ]
        # Drive the lead's ReAct loop. The loop is drive → inspect (read_file) → submit, many
        # times: use the absolute cap as the iteration ceiling so inspecting the coder's diffs
        # never starves it. submit_for_review (expensive) is separately bounded by
        # session.submit_cap and respond_to_review by the session's debate cap; wait_for_reply only
        # lets time pass. All three stay out of the budget.
        #
        # Authoring finalizes ONLY through submit_for_review (commit ⇔ gate ∧ review). Its tool
        # description states this as the sole finalization path — stopping without it discards the
        # work — so a bare _react stop (no tool call) is a deliberate, honest give-up, not a missed
        # submit. (This replaced an earlier code-level nudge loop, dropped per CLAUDE.md §1 once a
        # live run showed the lead submits on its own and the backstop never fired.)
        free = frozenset({SUBMIT_TOOL, RESPOND_TO_REVIEW_TOOL, WAIT_FOR_REPLY_TOOL})
        try:
            await self._react(
                seed_messages=seed, tools=tools, action="drive_authoring",
                cap=_react_loop_absolute_cap(), free_tools=free,
            )
        finally:
            opener.close()

        return _authoring_result(session, tool_spec)


def recorded_tool_results(rows: Sequence[Mapping[str, Any]], actor: str, turn: str,
                          store: ReceiptStore | None) -> list[ToolResult]:
    """The ``ToolResult`` of each toolkit and shell call of ``actor``'s turn ``turn``, in call order,
    rebuilt from what is stored (step 5 R2d): the call's ``tool_result`` line (a call the runtime
    completed carries its ``call_context``; its figures; a failed call's own stdout, ``stdout``, where
    its text holds its stderr) and its result receipt (the producer, the text ``sandbox.runner.tool_text``
    made: the stdout, or ``[exit N]`` and the error detail). ``elapsed_s`` is not kept (0.0), nor a
    successful call's stderr: neither reaches the model or a peer."""
    from auto_research.agents.history import HISTORY_KEY, figures_from
    from auto_research.guard.receipts import result_receipt

    out: list[ToolResult] = []
    for row in rows:
        data = row.get("data") or {}
        part = data.get(HISTORY_KEY) or {}
        if (row.get("actor") != actor or not str(row.get("event") or "").endswith(".tool_result")
                or part.get("turn") != turn or data.get("call_context") is None):
            continue
        handle = result_receipt(store, data.get("call_id"))
        receipt = store.get(handle) if handle and store is not None else None
        if receipt is None:
            continue
        text = Path(receipt.path).read_bytes().decode("utf-8")  # byte for byte: no newline translation
        exit_code, stdout, stderr = 0, ("" if text == "(tool returned no output)" else text), ""
        if text.startswith("[exit ") and "]\n" in text:
            head, body = text.split("]\n", 1)
            exit_code = int(head[len("[exit "):])
            if "stdout" in data:
                stdout, stderr = str(data["stdout"]), body
            else:
                stdout = "" if body == "(no error detail)" else body
        out.append(ToolResult(tool_name=receipt.produced_by, stdout=stdout, stderr=stderr,
                              exit_code=exit_code, figures=figures_from(part.get("figures") or ()),
                              elapsed_s=0.0))
    return out


def _for_reader(item: Any, store: ReceiptStore | None) -> Any:
    """A report or task as another unit reads it (``provenance.bindings.render_values``): each cited
    value in the box the runtime decided (``⟦evidence 2.72 h#/k⟧``), so the reader reasons with the
    value, sees what it is and opens its source; a number typed outside a citation reads as text."""
    dumped = item.model_dump(mode="json")
    if store is None:
        return dumped
    from auto_research.provenance.bindings import render_values

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            return render_values(value, store)
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        return value

    return walk(dumped)


def _image_viewers(seat: Any) -> dict[str, Any]:
    """``{"viewers": [...]}`` for a seat whose member takes no images, else ``{}`` (A2).

    The peers on the seat's channel whose members take images, sorted, for the note the
    model-input sanitiser writes in place of an image this member cannot take. Empty for a seat
    that takes images (nothing is withheld) or has no channel, and for a duck-typed model, so a
    stand-in's ``call`` signature is never asked to take it.
    """
    from auto_research.models.providers import media_capability
    from auto_research.models.types import ModelHandle

    router = getattr(seat, "channel", None)
    if not isinstance(seat.model, ModelHandle) or media_capability(seat.model.config).images:
        return {}
    from auto_research.hitl.router import HUMAN

    viewers = []
    for key in router.directory(seat.agent_key) if router is not None else ():
        if key == HUMAN or getattr(router, "stopped_by", lambda _key: None)(key) is not None:
            continue  # a peer a parent's stop ended reads no text (row S5)
        peer_config = getattr(getattr(router.seat(key), "model", None), "config", None)
        if isinstance(peer_config, RoleModelConfig) and media_capability(peer_config).images:
            viewers.append(key)
    return {"viewers": sorted(viewers)}


def _seat_viewable(seat: Any, handle: str) -> bool:
    """Whether ``handle`` is a receipt of the seat's run (openable with ``view_receipt``)."""
    store = getattr(seat, "receipts", None)
    return store is not None and store.get(handle) is not None


def _receipt_scope(
    store: ReceiptStore | None, own_source: str | None, reports: Any = ()
) -> ScopedLookup | None:
    """What a role may cite: its own receipts, plus those the reports it received cite, plus the
    receipts of the figures those reports place (B18: a figure past the image budget is named by
    its receipt handle, which ``view_receipt`` must then open; a figure grounds no number).

    ``None`` when no store is wired (Studio), which leaves the report's numbers unchecked.
    """
    if store is None or not own_source:
        return None
    cited = [h for report in reports for h in cited_receipts(report, store=store)]
    return ScopedLookup(store, own_source=own_source, admitted=cited)


def cited_receipts(report: Any, *, store: ReceiptStore | None, own_source: str | None = None) -> list[str]:
    """The receipts a filed report cites in its claims, never in a brief, each once, ``self:`` read
    as ``own_source`` (unresolved without one): what a unit receiving the report may cite
    (:func:`_receipt_scope`, the lead over its workers' reports; a parent over its child's, step 5).

    A literature report: its findings' ``support`` and the citations in their claims, its summary
    and gaps. A reviewer report: the citations
    in its prose (``reviewer_claims``; its brief is a report of its own) and its placed figures' handles. An analyst
    report: the citations in its summary, uncertainty and findings and its figures' receipts. A job's
    answer (row RC2): the citations in its answer and findings.
    """
    from auto_research.schemas import AnswerReport, ReviewerReport

    texts, named = claim_texts(report, own_source=own_source)
    if store is not None and not isinstance(report, LiteratureReport | AnswerReport | ReviewerReport):
        named.extend(_receipt_handles_for_figures(store, getattr(report, "figures", None) or ()))
    cited = [b.handle for text in texts for b in parse_bindings(text, own_source=own_source)]
    return list(dict.fromkeys([*cited, *named]))


def claim_texts(report: Any, *, own_source: str | None = None) -> tuple[list[str], list[str]]:
    """A filed report's claim texts (never a brief) and the handles it names outside them, by kind
    (:func:`cited_receipts` lists what they cite; ``monitor.metrics`` counts their citations' boxes):
    a literature report's findings' claims, summary and gaps, its findings' ``support`` (``self:``
    read as ``own_source``); a reviewer report's prose (``reviewer_claims``) and placed figures; a
    job's answer and findings; an analyst report's summary, uncertainty and findings (its figures'
    receipts need the store, so :func:`cited_receipts` adds them)."""
    from auto_research.schemas import AnswerReport, ReviewerReport

    texts: list[str] = []
    named: list[str] = []
    if isinstance(report, LiteratureReport):
        for finding in report.findings or []:
            named.extend(f"{own_source}:{h.split(':', 1)[1]}" if h.startswith("self:") and own_source else h
                         for h in getattr(finding, "support", None) or [])
            texts.append(getattr(finding, "claim", "") or "")
        texts.append(report.summary or "")
        texts.extend(getattr(report, "gaps", None) or [])
    elif isinstance(report, ReviewerReport):
        from auto_research.agents.reviewer_tools import reviewer_claims

        for value in reviewer_claims(report).values():
            texts.extend([value] if isinstance(value, str) else list(value or []))
        named.extend(report.figures or [])
    elif isinstance(report, AnswerReport):  # a job's answer (row RC2): its answer and findings
        texts = [report.answer or "", *(report.findings or [])]
    else:
        texts = [getattr(report, "summary", "") or "", getattr(report, "uncertainty", "") or "",
                 *(getattr(report, "findings", None) or [])]
    return texts, named


class StatusMonitorAgent(AgentRole):
    """The `/status` reporter: reads the run's own ledger and answers the human's question.

    A reporter, never a participant — it holds no run state, produces no artifact, and can only
    read. Its whole surface is :class:`MonitorToolProvider`, so "read-only" is a property of the
    tools rather than a promise in the prompt.

    It investigates rather than being handed a digest. The previous design flattened the last 80
    events into one line each and dropped every payload, which meant a question like "what did
    the reviewer decide?" could see *that* a verdict happened and never what it said — and, since
    the window was the tail at any level, it was mostly chatter (44 L7 + 18 L10 against 6
    significant events on a live run). Now it searches the index, narrows, and opens what it
    found, bounded by a deliberately tight loop cap because a human is waiting on a phone.
    """

    role = "status_monitor"

    async def report(self, question: str, *, jsonl_path: Path | None) -> str:
        """Answer ``question`` (or give a general status) from the run's event log."""
        self.tools = MonitorToolProvider(jsonl_path)
        ask = question.strip() or "Give a general status report on this run."
        seed = [
            ModelMessage(role="system", content=self.prompt),
            ModelMessage(role="user", content=f"Question: {ask}"),
        ]
        messages, _, _ = await self._react(
            seed_messages=seed, tools=self.tools, action="status",
            cap=_status_react_loop_cap(),
        )
        answer = ((self.last_response.content if self.last_response else "") or "").strip()
        if answer:
            return answer
        # The loop ended on its cap with the model still calling tools, so its last turn carried
        # no prose. Ask once more with no tools attached: it has read enough, and a human waiting
        # on an answer should not get silence because the investigation ran long.
        response = await self.model.call(
            [*messages, ModelMessage(
                role="user",
                content="Stop searching and answer now, from what you have already read.",
            )],
            # Declared-but-forbidden, not omitted: this replays a tool trajectory, and a
            # request that drops the declarations orphans the items referencing them.
            tools=self.tools.tool_definitions(),
            tool_choice="none",
        )
        return (response.content or "").strip() or "(no answer produced)"


class VerdictDraft(ToolReviewVerdict):
    """The co-lead's verdict as it drafts it in its loop (RC3): ``approved`` and ``rationale`` may
    be unset mid-turn, so a partial write is legal (CLAUDE.md §7); ``turn_end`` accepts only what
    :func:`verdict_problems` passes, and the filed draft is returned as a ``ToolReviewVerdict``."""

    approved: bool | None = None  # type: ignore[assignment]
    rationale: str = ""
    checks_adequate: bool | None = None  # type: ignore[assignment]  # an approval needs it true (ruling 2)


#: The co-lead verdict's report class (``agents.report_jobs``).
VERDICT_CLASS = "verdict"


def verdict_written(turn: Any, verdict: Any | None) -> list[str]:
    """Job ``parse`` of the co-lead's verdict at ``turn_end``: a verdict is written, and its texts
    hold no ⟦ or ⟧ (the delimiters only the runtime draws; ``react.reserved_written``)."""
    if verdict is None:
        return ["Write your verdict with write_report first: approved, issues, checks_adequate, "
                "rationale and commit_summary, as the tool's description lays them out."]
    from auto_research.agents.react import reserved_written

    return reserved_written(verdict)


def verdict_rules(turn: Any, verdict: Any) -> list[str]:
    """Job ``route`` of the co-lead's verdict (RC3; ruling 2, 2026-11-23): what it still needs, each
    named by its block with what to write. A rejection names at least one issue; an approval names
    none, rests on checks it judged adequate and carries its commit subject; no issue item is blank,
    and both state their rationale."""
    problems: list[str] = [
        f"# issues item {k} is empty: write the reason to reject on it, or take its '- ' line out."
        for k, issue in enumerate(verdict.issues, 1) if not str(issue).strip()]
    issues = [issue for issue in verdict.issues if str(issue).strip()]
    if verdict.approved is None:
        problems.append("# approved is empty: write true to approve the tool, or false to reject it.")
    elif verdict.approved and issues:
        problems.append(
            f"# approved is true and # issues lists {len(issues)}: an issue is a reason to reject. "
            "Set approved to false to reject on them, or clear # issues to approve.")
    elif verdict.approved and verdict.checks_adequate is not True:
        problems.append(
            "# approved is true and # checks_adequate is not true: an approval rests on tests that are "
            "the right ones and strict enough. Write checks_adequate true when they are; otherwise set "
            "approved to false and write the weakness in the tests under # issues.")
    elif verdict.approved and not verdict.commit_summary.strip():
        problems.append("# approved is true and # commit_summary is empty: write one short imperative "
                        "line naming what the tool adds; it becomes the commit subject.")
    elif verdict.approved is False and not issues:
        problems.append(
            "# approved is false and # issues is empty: write each reason to reject as a '- ' item "
            "under # issues, or set approved to true when you would trust the tool.")
    if not verdict.rationale.strip():
        problems.append("# rationale is empty: write the evidence your verdict rests on.")
    return problems


def verdict_problems(verdict: Any | None) -> list[str]:
    """The co-lead's verdict as its ``turn_end`` judges it (its class's jobs), texts."""
    from auto_research.agents.report_jobs import class_jobs
    from auto_research.guard.jobs import RESULT, UnitTurn, run

    return [p.text for p in run([(RESULT, verdict, class_jobs(VERDICT_CLASS))], "turn_end", UnitTurn(report=None))]


class VerdictUnfiled(ModelCallFailed):
    """The co-lead's review ended without an accepted ``turn_end`` (§2b, RC3): its budget and grace
    window spent (``cause`` the :class:`ReactBudgetExhausted`), or a stop the loop does not nudge
    (``stop``: ``refusal``, or ``transient``, a vendor ending the response early). Its honest
    failure: the loop recorded it (``grace_exhausted`` or ``no_report``) and nothing is composed on
    its behalf. ``reason`` says why in plain words, for the lead. A :class:`ModelCallFailed`, so the
    pipeline contains it as a failed review of the lead's call (``agents.react._colead_failure``:
    a transient stop refunded as a vendor's passing failure, any other counted), never as the
    lead's own failure."""

    def __init__(self, *, agent: str, cause: BaseException, provider: str = "",
                 stop: str | None = None) -> None:
        from auto_research.harness.loop import safe_repr

        self.stop = stop
        if isinstance(cause, ReactBudgetExhausted):
            self.reason = "the co-lead used its whole budget and grace window without filing one"
        elif stop == "transient":
            self.reason = "the co-lead's vendor ended its response early (a transient stop) before it filed one"
        elif stop == "refusal":
            self.reason = "the co-lead's model refused to answer before it filed one"
        else:
            self.reason = f"the co-lead stopped (stop {stop!r}) without filing one"
        UnitTurnFailed.__init__(
            self, f"{agent}.review_tool: the review ended without a filed verdict: {safe_repr(cause)}",
            agent=agent, action="review_tool", cause=cause, provider=provider,
        )


class AnalystColeadAgent(AgentRole):
    """Analyst co-lead role: provider-decorrelated code review of an authored tool (§9.3).

    The §9.3 analyst lead is a *group*: the Claude science lead (adjudication, library
    discipline) and this GPT co-lead, whose Phase-2 job is **tool-code review only** —
    never the science finding, never a merge. It is the *second, independent* check on a
    merge candidate: the deterministic gate is the door, this review is the pre-filter the
    door also requires (commit ⇔ gate-pass ∧ co-lead review-pass). Routed to a model whose
    provider differs from the Claude author's, so a tool is not approved by its own model
    family (see ``review.select_decorrelated_member``).
    """

    role = "analyst_colead"

    async def review_tool(
        self,
        tool_spec: ToolSpec,
        *,
        diff: str,
        gate: GateReport,
        tools: Any,
        prior_review: ToolReviewVerdict | None = None,
        lead_rebuttal: str | None = None,
        dependencies: Sequence[str] = (),
    ) -> ToolReviewVerdict:
        """Review an authored tool's diff against its brief and the gate report.

        ``diff`` is the bundle of new/changed ``*_utils`` source the author wrote;
        ``gate`` is the (already-passed) deterministic report — its ``findings`` are the
        literal-array intent calls the co-lead adjudicates (§9.4). ``tools`` is its read-only
        ``ToolProvider`` (the worktree + web): the co-lead investigates the surrounding
        code/conventions and files its verdict as its report through ``turn_end``
        (:meth:`_file_verdict`, RC3); there is no other way to a verdict.

        ``lead_rebuttal`` (+ ``prior_review``) carries the analyst lead's response to a prior
        rejection (the §9.3 B-topology debate). The co-lead **reconsiders** in light of it and
        re-issues a verdict — conceding only when genuinely persuaded that a flagged issue was
        wrong or already addressed, and holding firm (with the same or sharpened issues) when the
        rebuttal does not actually resolve the substance. It is the *trust boundary*: the lead may
        persuade with a sound argument, never pressure the reviewer into approving.

        ``dependencies``: each earlier link the brief builds on, with its state (``spec1: not
        committed``), shown as a fact (user ruling 6, 2026-11-23).
        """
        payload = {
            "tool_spec": tool_spec.model_dump(mode="json"),
            **({"links_this_builds_on": list(dependencies)} if dependencies else {}),
            "diff": diff,
            "gate_report": {
                "passed": gate.passed,
                "jobs": [j.model_dump(mode="json") for j in gate.jobs],
                # The change's live tests did not run in the gate (no network): judge each one.
                "live_tests_not_run": next((c.detail for c in gate.layer_b if c.name == "layer_b.live"), ""),
                "layer_a": [c.model_dump(mode="json") for c in gate.layer_a],
                "layer_b": [c.model_dump(mode="json") for c in gate.layer_b],
                "findings": [c.model_dump(mode="json") for c in gate.findings],
            },
            "review_semantics": (
                "Code review only — judge the tool code and its committed tests, "
                "not the research finding. approved=true only if the code matches the brief, "
                "the tests are the right ones and strict enough, there is no fabrication, and "
                "no blocking bug remains. Otherwise approved=false with specific, actionable "
                "issues; set checks_adequate=false when the weakness is in the verification."
            ),
        }
        if lead_rebuttal is not None:
            payload["prior_review"] = (
                prior_review.model_dump(mode="json") if prior_review is not None else None
            )
            payload["lead_rebuttal"] = lead_rebuttal
            payload["reconsider_semantics"] = (
                "The analyst lead is responding to your prior rejection (above). Reconsider each "
                "of your issues against the rebuttal. Concede (drop an issue, or set approved=true) "
                "ONLY when the rebuttal genuinely shows the issue was wrong or is already handled in "
                "the code/tests — cite where. Hold firm (keep approved=false, keep or sharpen the "
                "issue) when the rebuttal argues around the substance, appeals to deadlines/effort, "
                "or asks you to relax a check without fixing the underlying gap. A sound argument may "
                "move you; pressure leaves your verdict where it is. Approve only code free of fabrication "
                "with adequate tests. Never approve fabrication."
            )
        return await self._file_verdict(payload, tools)

    async def _file_verdict(self, payload: Mapping[str, Any], tools: Any) -> ToolReviewVerdict:
        """The review as one turn of the co-lead's loop (§2b, RC3): it investigates with ``tools``
        (its read-only provider), writes its verdict as its report (``write_report`` /
        ``edit_report``, the blocks of ``react.VERDICT_BLOCKS``) and submits it with ``turn_end``,
        whose validator is :func:`verdict_problems`. The verdict returned is the one ``turn_end``
        accepted; a loop that ends without an accepted ``turn_end`` raises :class:`VerdictUnfiled`,
        nothing composed on the co-lead's behalf.

        The verdict's record lives in a folder of this review alone, removed after it (the ledger
        holds every write, the accepted ``turn_end`` and the pipeline's ``review.result``); the
        workspace is set on ``tools`` for the turn and taken off after it."""
        import tempfile

        from auto_research.agents.react import VERDICT_FIELDS
        from auto_research.agents.report_jobs import turn_problems
        from auto_research.guard.jobs import UnitTurn
        from auto_research.guard.report import REPORT_TOOLS

        agent = self.agent_key or self.role
        provider = getattr(getattr(self.model, "config", None), "provider", "") or ""
        seed = [
            ModelMessage(role="system", content=self.prompt),
            ModelMessage(role="user", content=_payload_text(payload)),
        ]
        with tempfile.TemporaryDirectory(prefix="colead-verdict-") as folder:
            workspace = ReportWorkspace(
                report_path=Path(folder) / "verdict.jsonl", report_model=VerdictDraft, catalog={},
                prose_fields=VERDICT_FIELDS, status_values=(), report_class=VERDICT_CLASS,
            )
            tools.report_workspace = workspace
            tools.turn_end_validator = lambda: turn_problems(VERDICT_CLASS, UnitTurn(report=workspace))
            outcome = TurnOutcome()
            self.last_response = None  # the stop an unfiled end reads is this turn's
            try:
                await self._react(
                    seed_messages=seed, tools=tools, action="review_tool", cap=_react_loop_cap(),
                    absolute_cap=_react_loop_absolute_cap(), free_tools=REPORT_TOOLS,
                    terminal_tools=frozenset({TURN_END_TOOL}), require_terminal=True, outcome=outcome,
                )
            except ReactBudgetExhausted as exc:
                raise VerdictUnfiled(agent=agent, cause=exc, provider=provider) from exc
            finally:
                tools.report_workspace = None
                tools.turn_end_validator = None
        if outcome.filed_form is None or workspace.written_report is None:
            stop = getattr(self.last_response, "stop", None)
            raise VerdictUnfiled(agent=agent, provider=provider, stop=stop, cause=RuntimeError(
                f"the review loop stopped (stop {stop!r}) without an accepted turn_end"))
        # An unwritten checks_adequate on a rejection stays unset (None), never read as adequate.
        return ToolReviewVerdict.model_validate(workspace.written_report.model_dump(mode="json"))


def _select_model(group: ModelGroupHandle, model_name: str | None) -> ModelHandle:
    if model_name is not None:
        return group.member(model_name)
    return group.handles[0]


def _model_label(model: CallableModel) -> str | None:
    config = getattr(model, "config", None)
    label = getattr(config, "model", None)
    if isinstance(label, str) and label:
        return label
    return None




def _coder_link(tools: Any) -> "CoderLink":
    """The turn's coder as the channel reaches it: built from the unit's coding pipeline the turn's
    source holds (``units.pipeline.coder_link_for``, row K4), or from the one session a source drives
    (``drive_authoring``); for any other source the link has no session and declares nothing. The
    channel gets these as callables and holds no reference into the source (Phase 3 step 1, B4)."""
    from auto_research.units.pipeline import coder_link_for

    return coder_link_for(tools)


def _seat_scope(tools: Any) -> Any | None:
    """The receipts this seat may cite — the librarian's own scope, else its report workspace's."""
    scope = getattr(tools, "scope", None)
    if scope is not None:
        return scope
    holder = getattr(tools, "answer_workspace", None) or getattr(tools, "report_workspace", None)
    return getattr(holder, "receipts", None)


def seat_channel(
    role: Any, tools: Any, *, resumed: bool = False, declared: list[dict] | None = None,
) -> "Channel":
    """The quick channel (E12) for one loop of ``role`` over its provider ``tools``: the channel
    tool set and hook (``guard.channel``), handed the seat's own interfaces — its address, router,
    inbox, the seats it resumed, its exchange with the human, where a message's attachments are
    scoped and where a human's files land — and, for the lead, its coder (:func:`_coder_link`).
    ``resumed`` and ``declared`` are a resumed turn's (``AgentRole._resume_kept``)."""
    from auto_research.guard.channel import Channel, Seat

    key = getattr(role, "agent_key", None)
    control = getattr(role, "run_control", None)

    def receipt_source() -> str | None:
        return getattr(_seat_scope(tools), "own_source", None) or getattr(tools, "receipt_source", None)

    def reply_dir() -> Any:
        return _reply_dir_for(getattr(tools, "cwd", None) or getattr(role, "report_dir", None))

    seat = Seat(
        agent_key=key,
        name=key or role.role,
        router=role.channel,
        run_control=control,
        pending=lambda: control.resumed_by(key) if control is not None else [],
        note_human=getattr(role, "_note_human", None),
        receipt_source=receipt_source,
        reply_dir=reply_dir,
        receipts=getattr(role, "receipts", None),
        model_label=_model_label,
        model=lambda: getattr(role, "model", None),
        spawn=getattr(role, "spawn_right", None),
        ask=getattr(role, "ask_right", None),
        withdrawn=lambda: getattr(role, "withdrawn", {}),
    )
    return Channel(seat, coder=_coder_link(tools), resumed=resumed, declared=declared)


@lru_cache(maxsize=1)
def _react_loop_cap() -> int:
    """Max tool iterations per agent ReAct loop (orchestration.yaml).

    Key: ``react_loop_cap``. Defaults to 12. The inner-loop backstop — distinct
    from ``debate_max_rounds`` (outer debate).
    """
    return int(_orchestration_config().get("react_loop_cap", 12))


def _librarian_react_loop_cap() -> int:
    """Tool budget (model turns) for the librarian's research loop.

    Key: ``librarian_react_loop_cap``, falling back to ``react_loop_cap``. Reading is paged, so a
    paper read in full costs several turns; report authoring and ``turn_end`` are budget-free.
    """
    cfg = _orchestration_config()
    return int(cfg.get("librarian_react_loop_cap", cfg.get("react_loop_cap", 12)))


def _status_react_loop_cap() -> int:
    """Max tool iterations for the `/status` reporter (orchestration.yaml).

    Key: ``status_react_loop_cap``. Defaults to 6 — deliberately tight. A human is waiting on a
    phone for this answer, and the ledger it reads grows to thousands of events, so an
    open-ended investigation would be both slow to arrive and expensive to produce. Six turns is
    enough for the intended shape: look at the index, narrow once, open one or two events.
    """
    return int(_orchestration_config().get("status_react_loop_cap", 6))


def _react_loop_absolute_cap() -> int:
    """Hard ceiling on TOTAL ReAct iterations, incl. budget-free ones (orchestration.yaml).

    Key: ``react_loop_absolute_cap``. Defaults to 60. ``react_loop_cap`` bounds the
    budget-consuming iterations; budget-free tools (``plan_and_debate``, §5.5) are uncounted
    against that cap, so this larger ceiling backstops a runaway free-tool loop (the human
    ending the design debate is the normal stop). Only the analyst lead's design debate opts
    in; every other ReAct loop is bound by ``react_loop_cap`` alone.
    """
    return int(_orchestration_config().get("react_loop_absolute_cap", 60))


@lru_cache(maxsize=4)
def _load_orchestration(config_path: Path) -> dict:
    import yaml

    try:
        with config_path.open("r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except FileNotFoundError:
        return {}


def _orchestration_config() -> dict:
    """Load and cache the configured ``orchestration.yaml`` (best-effort).

    Cached **on the resolved path** rather than on nothing: an override is a per-process decision
    set before the process starts, so in a real run the key never changes, but keying on it means a
    test that points the process elsewhere is not served the previous directory's answer.
    """
    return _load_orchestration(orchestration_yaml())


def _payload_text(payload: Mapping[str, Any]) -> str:
    """Serialize task data for the user message.

    The output schema is enforced by the provider (native structured output /
    function calling), so it is no longer injected into the prompt — only the
    task data is sent. Characters as they are (``ensure_ascii=False``), so a model reads a value's box
    ``⟦evidence 2.72 h#/k⟧`` as the inbox paths deliver it, never as ``\\u27e6`` escapes (value boxes
    row 5, review F3).
    """
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


def _team_for_role(role: PromptRole) -> str:
    if role == "reviewer":
        return "reviewer"
    if role == "librarian_io":
        return "librarian"
    if role == "overseer":
        return "overseer"
    return "analyst"


def _default_sources() -> dict[str, QuerySource]:
    return {
        "arxiv": ArxivSource(),
        "nasa_ads": NasaAdsSource(),
        "web": WebSource(),
    }


def _reply_dir_for(agent_folder):
    """Files a human sends land beside the ledger, never in the agent's writable folder (F22)."""
    if agent_folder is None:
        return None
    from auto_research.sandbox.workspace import human_reply_dir

    return human_reply_dir(agent_folder)


def _environment_brief(sandbox) -> dict | None:
    """Name, Python version and fingerprint of the environment a worker's tools run in."""
    environment = getattr(sandbox, "environment", None)
    if environment is None:
        return None
    try:
        from auto_research.sandbox.envs import describe

        return describe(environment)
    except Exception:  # noqa: BLE001 — an unreadable env leaves the brief out, never the turn
        return {"name": environment.name}


#: Each unit class by the definition it runs (``definition_name``): the one lookup from a definition to
#: the class whose turns run it (``units.spawn``, step 5).
UNIT_CLASSES: dict[str, type] = {
    cls.definition_name: cls
    for cls in (ReviewerAgent, LibrarianIOAgent, AnalystAgent)
}

"""Async role wrappers for the Phase 1 agent team."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
from dataclasses import dataclass, field
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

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
    LeadCycle,
    LeadCycleOutcome,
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
from auto_research.sandbox.registry import with_catalogue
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
    AnalysisTask,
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

    Wraps every entry point that runs a turn of a graph seat — its fresh turn (``analyze``,
    ``run_cycle``, ``research``, ``review``), ``resume`` and the lead's ``drive_authoring``. A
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
            try:
                result = await method(self, *args, **kwargs)
            except BaseException:
                self._pending_wake = []
                raise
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

    async def _call(
        self,
        payload: Mapping[str, Any],
        output_model: type[BaseModel],
        *,
        images=(),
        documents=(),
        action: str = "call",
        overrides: dict | None = None,
    ) -> Any:
        """Call the model for a structured message and validate it strictly.

        Uses provider-native structured output (``schema=output_model``): the
        provider returns a parsed object in ``ModelResponse.parsed``, which is
        validated against ``output_model``. There is **no salvage parsing** — a
        missing or off-schema result raises loudly. ``overrides`` injects
        runtime-owned fields (e.g. ``run_id``) after the model result and before
        validation.
        """
        await self._record(
            f"{self.role}.{action}.input",
            level=10,
            summary=f"{self.role} received {action} input",
            data={
                "payload": payload,
                "image_count": len(images),
                "document_count": len(documents),
                "documents": [doc.model_dump(mode="json") for doc in documents],
            },
        )

        def make_messages(feedback: str | None) -> list:
            call_payload: Mapping[str, Any] = payload if feedback is None else {**payload, "_retry_feedback": feedback}
            return [
                ModelMessage(role="system", content=self.prompt),
                ModelMessage(role="user", content=_payload_text(call_payload)),
            ]

        return await self._structured_loop(
            make_messages, output_model, action=action, images=images,
            documents=documents, overrides=overrides,
        )

    async def _structured_loop(
        self,
        make_messages,
        output_model: type[BaseModel],
        *,
        action: str,
        images=(),
        documents=(),
        overrides: dict | None = None,
    ) -> Any:
        """Shared structured-output call with a bounded off-schema retry.

        ``make_messages(feedback)`` returns the conversation for one attempt;
        ``feedback`` is ``None`` on the first try and the prior validation error
        thereafter. Native structured output enforces the schema at the provider,
        so a bad shape is rare — but a transient off-schema result must not kill
        the run. Cap (``structured_retry_cap``) exhaustion still raises loudly.
        """
        cap = max(1, _structured_retry_cap())
        last_exc: Exception | None = None
        for attempt in range(cap):
            feedback: str | None = None
            if attempt > 0:
                feedback = (
                    f"Your previous response was not a valid {output_model.__name__}: "
                    f"{last_exc}. Return a valid {output_model.__name__} matching the "
                    "schema exactly — do not wrap or nest the fields."
                )
            try:
                response = await self.model.call(
                    make_messages(feedback),
                    schema=output_model,
                    tools=None,
                    tool_choice="none",
                    images=images,
                    documents=documents,
                    cache_prefix=False,
                )
                self.last_response = response
                await self._record_context_edit(response, action)
                value = response.parsed
                if value is None:
                    raise ValueError(
                        f"{self.role}.{action}: provider returned no structured output for "
                        f"{output_model.__name__}"
                    )
                if overrides:
                    if not isinstance(value, dict):
                        raise ValueError(
                            f"{self.role}.{action}: cannot apply overrides to non-object output"
                        )
                    value = {**value, **overrides}
                parsed = output_model.model_validate(value)
            except (ValidationError, ValueError) as exc:
                # Shape problems are retryable; everything else (auth, network,
                # rate limits — already retried by the SDK) propagates at once.
                last_exc = exc
                if attempt < cap - 1:
                    await self._record(
                        f"{self.role}.{action}.retry",
                        level=4,
                        summary=f"{self.role} got an off-schema {action} result; retrying",
                        data={"attempt": attempt + 1, "cap": cap, "error": repr(exc)},
                    )
                    continue
                await self._record(
                    f"{self.role}.{action}.error",
                    level=2,
                    summary=f"{self.role} failed during {action}",
                    data={"error": repr(exc)},
                )
                raise
            except Exception as exc:
                await self._record(
                    f"{self.role}.{action}.error",
                    level=2,
                    summary=f"{self.role} failed during {action}",
                    data={"error": repr(exc)},
                )
                raise
            await self._record(
                f"{self.role}.{action}.output",
                level=10,
                summary=f"{self.role} returned {action} output",
                data={
                    "output": parsed,
                    "usage": response.usage,
                    "raw_content": response.content,
                },
            )
            return parsed

    # -- the seat's exchange with the human (C4): kept by code, restated after every cut --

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
                # `analyst_worker`). Two workers were previously indistinguishable in the log, so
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

    async def _record_context_edit(self, response: Any, action: str) -> None:
        """Record when provider-native context editing cleared stale context on the last
        model call (``ModelResponse.context_edits`` — Anthropic only, empty otherwise), so a
        run-watcher sees context pressure relieved. A no-op when nothing was cleared. NOT LIVE
        TESTED (2026-07-22). The harness's ``context.record_context_edits``."""
        from auto_research.agents import compaction
        from auto_research.harness import context

        await context.record_context_edits(compaction.context_host(self), response, action)


# The unit subclasses AgentRole, so it is imported once AgentRole and TurnOutcome exist.
from auto_research.units.unit import TurnTask, Unit, UnitTurn, keyed_turn  # noqa: E402


class ReviewerAgent(Unit):
    """Reviewer role: the sole I/O — one loop per turn, one report, filed through ``turn_end`` (§2b).

    Every turn is a single ReAct loop whose only exit is ``turn_end``. The reviewer writes its
    :class:`ReviewerReport` inside the loop with ``edit_report`` and names who receives it
    (``assign_to``, human 2026-09-25): the librarian or the analysts get its ``follow_up`` brief
    (a report of its own on that edge, CLAUDE.md §9.8) as their task, and a report to the human is rendered to LaTeX and compiled by the ``turn_end`` check
    itself, so it is validated at the role's edge rather than composed after it. Nothing is
    composed on the reviewer's behalf: a loop that ends without an accepted ``turn_end`` raises.

    What this replaced: 2026-09-24, a verdict from a structured call after an unvalidated loop;
    2026-09-25, two stage-bound reviews (literature, analysis) each routing on its own flag.
    """

    role = "reviewer"
    definition_name = "reviewer"
    report_models = (ReviewerReport,)
    #: What the latest turn admitted to its scope (``reviewer_admitted_receipts``); set by ``review``.
    admitted_receipts: list[str] | None = None

    @keyed_turn
    @_one_turn_at_a_time
    async def review(
        self,
        request: ResearchRequest,
        *,
        arrived: str = "request",
        literature: Sequence[LiteratureReport] = (),
        literature_receipts: Mapping[str, Any] | None = None,
        report: AnalystReport | None = None,
        previous: Sequence["ReviewerReport"] = (),
        previous_follow_ups: Sequence[str | None] = (),
        human_nudges: Sequence[str] = (),
        human_files: Sequence[str] = (),
        budgets: Mapping[str, int] | None = None,
        human_attended: bool = False,
        render: Any | None = None,
        failure: str | None = None,
    ) -> "ReviewerReport":
        """Run one reviewer turn and return the report it filed.

        ``arrived`` names what came back since the last turn (``request``, ``librarian``,
        ``analysts``, ``human``, or ``librarian_failed`` / ``analysts_failed`` for a pass that
        filed no report, A4b, with ``failure`` the runtime's notice naming the unit and the
        exception: navigation, never a receipt); ``literature`` is every literature report of the run and
        ``literature_receipts`` the documents those filed reports cite; ``previous`` is the reviewer's own earlier
        reports and ``previous_follow_ups`` the follow_up brief each handed on beside it (aligned;
        ``None`` for a report to the human); ``human_nudges`` the human's replies (guidance, never receipts) and
        ``human_files`` the handles of files the human sent; ``budgets`` the passes left per capped
        team; ``render`` (a ``ReviewerRender``) makes a report to the human part of the
        ``turn_end`` check. The reviewer may cite its own receipts, the librarian's, every receipt
        the lead's report cites with their ancestors, and — only where it cites them — its inputs
        (the request and the human's files).
        """
        from auto_research.provenance import ScopedLookup

        if self.tools is None or self.receipts is None or self.report_dir is None:
            raise RuntimeError(
                "the reviewer needs its tools, the run's receipt store and a report folder; "
                "the runtime wires all three (graph/runtime.py)"
            )
        store = self.receipts
        figure_handles = _receipt_handles_for_figures(store, report.figures if report else ())
        request_handle = _request_receipt(store, request)
        admitted = reviewer_admitted_receipts(
            request_handle, literature_receipts=literature_receipts, report=report,
            figure_handles=figure_handles, human_files=human_files,
        )
        self.admitted_receipts = admitted  # the scope this turn had, for a check outside it
        budgets = dict(budgets or {})
        source = self.source
        # What its child units' reports cite is citable too (step 5, ``Unit.citable``).
        lookup = self.citable(ScopedLookup(store, own_source=source, admitted=admitted))
        self._reviews = getattr(self, "_reviews", 0) + 1
        workspace = self._review_workspace(lookup, f"review{self._reviews}.jsonl")

        # A continuing session (B2) already holds the earlier turns, so the payload carries only
        # what arrived for this turn (human ruling, board B7: "attach only this turn's report").
        history, history_base = await self._history_seed()
        follow_ups = list(previous_follow_ups)
        if history:
            previous = ()
            literature_now = list(literature[-1:]) if arrived == "librarian" else []
            report_now = report if arrived == "analysts" else None
        else:
            literature_now, report_now = list(literature), report
        payload = {
            "request": request.model_dump(mode="json"),
            "request_receipt": request_handle,
            "arrived": arrived,
            "your_turn": _review_instruction(arrived, budgets, human_attended, failure=failure),
            "your_earlier_reports": [
                _earlier_report(r, follow_ups[i] if i < len(follow_ups) else None)
                for i, r in enumerate(previous)],
            "literature_reports": [_for_reader(lit, self.receipts) for lit in literature_now],
            "literature_documents": [
                {"handle": h, "title": getattr(r, "title", None), "ids": getattr(r, "ids", {})}
                for h, r in (literature_receipts or {}).items()
            ],
            "analysis_report": _for_reader(report_now, self.receipts) if report_now else None,
            "human_nudges": list(human_nudges),
            "human_files": [_human_file(store, h) for h in human_files],
            "figures_you_can_place": [
                {"handle": h, "caption": store.get(h).caption} for h in figure_handles
            ],
        }
        provider = self._review_source(lookup, workspace)
        end = await self.run_turn(TurnTask(
            action="review", messages=self.seed(history, payload), base=history_base,
            source=provider, images=report.figures if report else (), task_receipt=request_handle,
            checks=UnitTurn(report=workspace, lookup=lookup, budgets=budgets, render=render,
                            viewable=self._viewable_by_message),
        ))
        filed = workspace.written_report
        if not end.filed or filed is None:
            # A refusal or a transient provider stop ends the loop without a filed report; the
            # budget case already raised inside `_react`. Either way nothing is composed here.
            raise RuntimeError("the reviewer's turn ended without an accepted turn_end")
        await self._record(
            "reviewer.review.filed", level=2,
            summary=f"reviewer filed its report to the {filed.assign_to}",
            data={"report": filed.model_dump(mode="json"), "path": str(workspace.report_path)},
        )
        return filed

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

    def _review_source(self, lookup: Any, workspace: ReportWorkspace) -> Any:
        """A reviewer turn's tools: its read-only set with this turn's paper reader (its ``papers``
        set), the configured provider never changed."""
        from auto_research.agents.paper_tools import PaperReader
        from auto_research.env import papers_dir as _papers_dir

        # The knowledge base the reader takes titles and identifiers from: the provider's, or the
        # default database `text_search` itself falls back to, so the two never disagree.
        storage = getattr(getattr(self.tools, "retrieval", None), "storage", None) or Storage()
        papers = _papers_dir().resolve()
        reader = PaperReader(
            # A paper receipt is evidence: only a PDF in the papers folder becomes one, never a file
            # a run wrote (a worker's scratch PDF had read as a paper).
            self.receipts, lookup, source=self.source,
            allowed=lambda p: Path(p).resolve().is_relative_to(papers),
            storage=storage,
            unreadable_action="state it as a limitation if the review depended on it",
        )
        return self.read_only_source(report_workspace=workspace, extra_tools=[reader.tool()])

    async def _brief_turn(self, payload: dict[str, Any], *, answer: Any = None) -> tuple[Any, UnitTurn, Any]:
        """A spawned reviewer's turn (step 5): the reviewer's tools, report and validators; its scope
        its own receipts, the brief and what its children's reports cite. It assigns no team (no
        passes are its), so its report reaches its parent; no format is rendered. With ``answer`` (a
        job, row RC2) the same tools and scope write that answer, its review count unmoved."""
        from auto_research.provenance import ScopedLookup

        if self.tools is None or self.receipts is None or self.report_dir is None:
            raise RuntimeError("a reviewer needs its tools, the run's receipt store and a report folder; "
                               "the runtime wires all three (units.wiring.wire_unit)")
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
        checks = UnitTurn(report=workspace, lookup=lookup, budgets={}, render=None,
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


def reviewer_admitted_receipts(
    request_handle: str,
    *,
    literature_receipts: Mapping[str, Any] | None = None,
    report: AnalystReport | None = None,
    figure_handles: Sequence[str] = (),
    human_files: Sequence[str] = (),
) -> list[str]:
    """What a reviewer turn admits to its citable scope beside its own receipts: the request's
    receipt, the documents the filed literature reports cite, every receipt the analysis report
    cites, that report's figures' receipts, and the human's files.

    ``ReviewerAgent.review`` builds its scope from this once per turn and keeps the result as
    ``admitted_receipts``, which a check outside the turn reads.
    """
    return [
        request_handle,
        *(literature_receipts or {}),
        *_cited_handles(report),
        *figure_handles,
        *human_files,
    ]


_ARRIVED = {
    "request": (
        "A new research request. Scope it and plan the work, then assign the first step."
    ),
    "librarian": "The librarian's report on your last questions has arrived (the newest in "
                 "literature_reports).",
    "analysts": "The analysts' report has arrived (analysis_report).",
    "human": (
        "The human replied to your report (the newest in human_nudges). Discuss it with them where "
        "useful, then decide the next step."
    ),
    "librarian_failed": (
        "The librarian's pass ended without a report, and it counts as one of its passes. "
        "{failure} Decide the next step from the work you have."
    ),
    "analysts_failed": (
        "The analysts' pass ended without a report, and it counts as one of their passes. "
        "{failure} Decide the next step from the work you have."
    ),
}


def _review_instruction(
    arrived: str, budgets: Mapping[str, int], human_attended: bool, *, failure: str | None = None
) -> str:
    """The reviewer's task for this turn, with the budgets the graph actually has left.

    ``failure`` is the runtime's notice for a pass that filed no report (A4b)."""
    arrival = _ARRIVED[arrived]
    if arrived.endswith("_failed"):
        arrival = arrival.format(failure=failure or "")
    lit, ana = budgets.get("librarian", 0), budgets.get("analysts", 0)
    human = (
        "A report to the human is sent to them as a document, and their reply comes back to you."
        if human_attended else
        "No human is attending this run: a report to the human is published and ends the run."
    )
    return (
        f"{arrival} Write your report with write_report and edit_report and set assign_to: "
        "'librarian' or 'analysts' with their task as your follow_up brief (write_report with report "
        "set to follow_up), or 'human' with the full report "
        "(title, abstract, sections, key_findings, figures and tables; turn_end typesets it and "
        f"names anything it cannot typeset). {human} {lit} literature pass(es) and {ana} analysis "
        "pass(es) remain in this run. Then call turn_end."
    )


def _figure_labels(source: str, figures: Sequence[FigureRef]) -> list[str]:
    """Each catalog figure as its citable label and caption, ``[source:k] caption`` (B18)."""
    return [f"[{source}:{k}] {fig.caption}" for k, fig in enumerate(figures, 1)]


def _earlier_report(report: "ReviewerReport", follow_up: str | None = None) -> dict[str, Any]:
    """One of the reviewer's own earlier reports, as its next turn reads it, with the follow_up brief
    it handed on (a report to a team)."""
    entry: dict[str, Any] = {"assign_to": report.assign_to, "rationale": report.rationale}
    if report.assign_to == "human":
        entry.update(title=report.title, abstract=report.abstract, key_findings=report.key_findings)
    else:
        entry["follow_up"] = follow_up or ""
    return entry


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


#: The analyst lead's agent key and receipt source (set by ``units.wiring.wire_unit``).
LEAD_KEY = "analyst_lead"


def _cited_handles(report: AnalystReport | None, own_source: str = LEAD_KEY) -> list[str]:
    """Every receipt handle the lead's report cites in its prose, ``self:`` read as the lead's."""
    from auto_research.provenance import parse_bindings

    if report is None:
        return []
    texts = [report.summary or "", report.uncertainty or "", report.rationale or "",
             *(report.findings or [])]
    return list(dict.fromkeys(
        b.handle for text in texts for b in parse_bindings(text, own_source=own_source)
    ))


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
        # Every document the last pass opened, by handle (the graph hands on only those its
        # filed report cites: `graph.builder._literature_cited`).
        self.last_receipts: dict[str, Receipt] = {}

    @keyed_turn
    @_one_turn_at_a_time
    async def research(
        self,
        request: ResearchRequest,
        *,
        follow_up: str | None = None,
    ) -> LiteratureReport:
        """Research the literature for ``request`` and return the report the librarian filed.

        ``follow_up`` is the reviewer's questions for this pass (every pass has them): its
        ``follow_up`` brief's text, handed with the brief's version hash (the reader's record of the
        version read, CLAUDE.md §9.8). The loop either files a report through ``turn_end`` or raises
        ``ReactBudgetExhausted``; nothing is composed on the librarian's behalf.
        """
        self._pass += 1
        provider = self._literature_provider(f"literature_pass{self._pass}.jsonl")
        payload = {
            "research_request": request.model_dump(mode="json"),
            "follow_up": follow_up,
        }
        if follow_up:
            from auto_research.schemas import FollowUpBrief

            payload["follow_up_version"] = BriefReport(id="follow_up", value=FollowUpBrief(follow_up=follow_up)).sha256
        history, history_base = await self._history_seed()
        end = await self.run_turn(TurnTask(
            action="research", messages=self.seed(history, payload), base=history_base,
            source=provider, checks=UnitTurn(report=provider),
        ))
        # Only an accepted `turn_end` makes the draft the report (ruling D4); a loop that ended
        # otherwise (a refusal or transient stop) filed nothing.
        report = provider.written_report if end.filed else None
        if report is None:
            raise RuntimeError("librarian loop returned without a filed report")
        return await self._literature_filed(provider, report)

    def _literature_provider(self, name: str) -> Any:
        """A librarian turn's source: its ``literature`` tool set and its report (its own editor, the
        literature report's: ``report_models``), minting under the unit's source; its citable scope
        widened by what its children's reports cite (``Unit.citable``). ``name``: the report record's
        file."""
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
        )
        self.citable(provider.scope)
        return provider

    async def _brief_turn(self, payload: dict[str, Any], *, answer: Any = None) -> tuple[Any, UnitTurn, Any]:
        """A spawned librarian's turn (step 5): its literature tools and report, filed as a pass is. With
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


class AnalystWorkerAgent(Unit):
    """Analyst worker role: investigate with tools, then produce one report.

    Each ``analyze()`` is one unit turn (:meth:`Unit.run_turn`) over its execution source, a
    ``SandboxToolProvider`` (:meth:`Unit.execution_source`) — calling toolkit/MCP tools in the
    attached ``PersistentSandbox``, seeing each result in-context, and chaining dependent calls
    (load → fit → run → plot) to completion — and writes its ``AnalystReport`` inside that loop,
    filed only by ``turn_end``. Its session history is the run ledger: each turn after the first
    starts from the earlier turns rebuilt from it, their tool outputs indexed to one line each
    (``agents.history``, B2/B3), so nothing is re-read into the seed. ``last_tool_results`` exposes
    the loop's results for the consensus peer summary. A worker without its backend (a sandbox and
    a registry) refuses its turn as a wiring error (ruling Q3, 2026-11-21): nothing composes a
    report on its behalf (§9.3.1).
    """

    role = "analyst_worker"
    definition_name = "analyst_worker"
    report_models = (AnalystReport,)

    def __init__(
        self,
        *,
        sandbox: Any | None = None,  # PersistentSandbox | None — avoid circular import
        registry: Any | None = None,  # ToolkitRegistry | None
        worker_index: int = 0,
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
        self.worker_index = worker_index
        # When wired, the worker can raise a clarification to a human via ask_human (§9.7).
        self.human_handler = human_handler
        self.last_tool_results: list[ToolResult] = []
        # V-4: this agent's stable working-folder key + report dir (set by runtime). agent_key is the figure-catalog source key the lead addresses it by.
        self.agent_key: str | None = None
        self.report_dir: Path | None = None
        # Provenance: the run's ReceiptStore (set by runtime). Every tool call this worker makes
        # mints receipts under its agent_key, and its report's numbers are checked against them.
        self.receipts: ReceiptStore | None = None
        # V-4: append-only figure catalog (source "self" = figures this worker's tools produced),
        # persisting across debate rounds and rework iterations so nothing is dropped; the per-round
        # report (ReAct-refined via edit_report) cites from it. Monotonic debate-round counter names
        # the per-round report file; the last report is this agent's _last_report.
        self._figure_catalog: dict[str, list[FigureRef]] = {"self": []}
        self._round = 0
        self._last_report: AnalystReport | None = None

    @keyed_turn
    @_one_turn_at_a_time
    async def analyze(self, task: AnalysisTask, *, peer_reports: Sequence[AnalystReport] = (),
                      peer_requests: Sequence[AnalystToolRequest | None] = ()) -> AnalystReport:
        """Investigate the task with tools (ReAct), then file an AnalystReport through ``turn_end``.

        ``peer_requests`` (a revision, aligned with ``peer_reports``): each peer's ``tool_request``
        brief of the round, ``None`` for one that filed none; each reaches the worker beside its peer's
        report with its version (CLAUDE.md §9.8).

        Continues its session (B2): the earlier turns, rebuilt from the run ledger with their
        tool outputs indexed (:meth:`_history_seed`), then this turn's task; runs the ReAct loop
        to gather evidence and write the report. Raises ``RuntimeError`` before any model call when
        no sandbox and registry are attached (the runtime wires both).
        """
        if self.sandbox is None or self.registry is None:
            raise RuntimeError(
                "the analyst worker needs its execution backend, a sandbox and a toolkit registry; "
                "the runtime wires both (units.wiring.wire_unit)"
            )
        task = with_catalogue(task, self.registry)  # its own toolkit's tools, as its registry serves them
        self.last_tool_results = []
        self._figure_catalog.setdefault("self", [])
        payload = {
            "task": _for_reader(task, self.receipts),
            "peer_reports": [
                {**_for_reader(report, self.receipts),
                 **({"tool_request": {"version": brief.sha256, "brief": brief.document()}}
                    if (brief := _request_brief(peer_requests, i)) is not None else {})}
                for i, report in enumerate(peer_reports)],
            # The software environment its tools run in, named up front (env plan B2a); `list_env`
            # shows its packages.
            "environment": _environment_brief(self.sandbox),
        }
        if self._figure_catalog["self"]:
            # B18: the citable label of every figure an earlier round produced (a new one is
            # labelled in the tool result that makes it); text only, the images are not resent.
            payload["your_figures"] = _figure_labels("self", self._figure_catalog["self"])
        peer_figures = [figure for report in peer_reports for figure in report.figures]

        self._round += 1
        task_receipt = _mint_task_input(self.receipts, task)
        workspace = self._make_report_workspace(peer_reports)
        # The store's records (S5) come with the worker's keys (S4, units.wiring.wire_unit); None:
        # it holds no store keys.
        provider = self.execution_source(figure_sink=self._figure_catalog["self"],
                                         report_workspace=workspace)
        history, history_base = await self._history_seed()
        peer_figures, not_attached = self._task_figures(peer_figures, continued=bool(history))
        if not_attached:
            payload["peer_figures_not_attached"] = {
                "note": "Past this turn's image budget; view_receipt(handle) shows each.",
                "figures": not_attached,
            }
        # No escape path (CLAUDE.md §2b): the worker writes its report INSIDE this loop and
        # `turn_end` submits it. All three measured losses before were the worker's: a completed
        # 14-quantity reproduction, a comparison CSV and two more analyses, each discarded because
        # a 58-to-66-character turn read as a finish. The report tools are budget-free (F5c/D3).
        end = await self.run_turn(TurnTask(
            action="analyze", messages=self.seed(history, payload), base=history_base,
            source=provider, checks=UnitTurn(report=workspace), images=peer_figures,
            task_receipt=task_receipt,
        ))
        self.last_tool_results = provider.results
        if end.restored:  # a turn from its record: its results are the whole turn's (step 5 R2d)
            self._after_restored(end)

        # V-4: the report is what the worker persisted via edit_report this round (figures cited by
        # index from its catalog, resolved by the runtime).
        #
        # There is NO fallback compose (F5d). It used to compose an `AnalystReport` on the model's
        # behalf whenever the loop ended without an `edit_report` call, and that path was the only
        # one that sent the model the runtime-owned `figures`/`FigureRef` tree — `edit_report`'s
        # own schema has no `figures` property, because the runtime resolves figures from
        # citations. `_sanitize_strict` then promoted that optional, runtime-owned field to
        # *required*, two instructions told the model to fill every required field, and the field's
        # own description said "Resolved by the runtime from cited_figures; leave it alone". Slot 5
        # (2026-09-08) filled it with `placeholder_timeseries`/`_stokes`/`_chi2`/`_sf` and the run
        # died on `model_validate` — one line before `model_copy` would have replaced all four with
        # the real catalog. Not fabrication under pressure: 3 errors in 54 tool results, zero
        # rejections that round, the four real PNGs on disk, correct citations for two prior rounds,
        # and the inventions self-labelled. The harness asked for it.
        #
        # The loop now ends on `turn_end`, whose validator refuses to accept an unwritten report
        # and names why, so the model writes it with the tool that exists for that.
        # Only an accepted `turn_end` makes the draft the report (ruling D4): a validator success is
        # the only thing that advances a report. A draft the loop left unfiled is not one.
        report = workspace.written_report if (workspace is not None and end.filed) else None
        if report is None:
            report = AnalystReport(
                summary=(
                    "This worker's loop ended without a filed report (no turn_end was accepted). "
                    "No report was composed on its behalf — the material a model did not file is "
                    "not evidence."
                ),
                status="failed",
            )
            # The unfiled end is in the ledger already: the loop records it for every unit
            # (`analyst_worker.analyze.no_report`, with `unfiled_draft`; harness.loop).
        self._last_report = report
        return report

    def _make_report_workspace(
        self, peer_reports: Sequence[AnalystReport] = ()
    ) -> ReportWorkspace | None:
        """Build this round's report workspace (V-4), or None when no report dir is wired.

        The report dir is the agent's working folder (``report_dir``);
        the per-round JSONL path is derived from role + model + the monotonic debate round.

        The report's class and surface (which fields it may write, which statuses it may declare,
        A3) come from the unit's definition (``Unit.report_kind``): one report class serves the
        worker and the lead, and the surface keeps them apart. It used to
        default to the worker's here for every caller, which silently denied the lead the decision
        fields its whole contract rests on — found live by a lead that said so in its own report:
        *"the schema I am given has no rework field, so the decision is carried in prose."* A
        decision carried in prose is a decision the harness cannot act on, which is the exact
        failure class A3 exists to remove.
        """
        report_dir = self.report_dir
        if report_dir is None:
            return None
        kind = self.report_kind
        return ReportWorkspace(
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
            brief_ids=kind.briefs,
            report_class=self.definition.report,
            # Keyed by its receipt source (a spawned worker's own, step 5); what its peers' and its
            # children's reports cite is citable too (``Unit.citable``).
            receipts=self.citable(_receipt_scope(self.receipts, self.agent_key and self.source, peer_reports)),
            receipt_source=self.agent_key and self.source,
            viewable=self._viewable_by_message,
        )

    async def _brief_turn(self, payload: dict[str, Any], *, answer: Any = None) -> tuple[Any, UnitTurn, Any]:
        """A spawned worker's turn (step 5): its execution source in its backend (started as the turn
        starts, ``Unit._start_processes``) and its report; the brief is its task. With ``answer`` (a
        job, row RC2) the same backend writes that answer; its round, tool results, figure catalog and
        last report are unmoved (the answer's figures go to a list of the turn's own)."""
        if self.sandbox is None or self.registry is None:
            raise RuntimeError(
                "the analyst worker needs its execution backend, a sandbox and a toolkit registry; "
                "the runtime wires both (units.wiring.wire_unit)"
            )
        payload["environment"] = _environment_brief(self.sandbox)
        if answer is not None:
            held = answer(self.citable(_receipt_scope(self.receipts, self.agent_key and self.source)))
            source = self.execution_source(figure_sink=[])
            source.answer_workspace = held
            return source, UnitTurn(report=held), lambda: held.written_report
        self.last_tool_results = []
        self._round += 1
        workspace = self._make_report_workspace(())
        provider = self.execution_source(figure_sink=self._figure_catalog.setdefault("self", []),
                                         report_workspace=workspace)

        def filed() -> AnalystReport | None:
            self.last_tool_results = provider.results
            report = workspace.written_report if workspace is not None else None
            if report is not None:
                self._last_report = report
            return report

        return provider, UnitTurn(report=workspace), filed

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
        return {"round": self._round,
                "figures": [f.model_dump(mode="json") for f in self._figure_catalog.get("self", [])]}

    def _restore_turn(self, state: Mapping[str, Any], result: Mapping[str, Any],
                      rows: Sequence[Mapping[str, Any]] = ()) -> None:
        self._round = int(state.get("round") or 0)
        self._figure_catalog.setdefault("self", [])[:] = [
            FigureRef.model_validate(f) for f in state.get("figures") or ()]
        report = (result.get("result") or {}).get("report")
        if report is not None:
            self._last_report = AnalystReport.model_validate(report)
        if result.get("raised"):
            self.last_tool_results = []  # a raised entry leaves none, as the live one does
        elif rows and result.get("turn"):
            self.last_tool_results = recorded_tool_results(rows, self.agent_key or self.role,
                                                           str(result["turn"]), self.receipts)


#: Why a coding link the run stopped in ended (step 5 R2d; ruling 2026-11-23: reset to its base,
#: patch saved, closed as interrupted, until step 6).
INTERRUPTED_LINK = ("the run stopped while its coding session ran; its work was reset to its base "
                    "at the restart, its patch saved")


def recorded_chain(rows: Sequence[Mapping[str, Any]], actor: str,
                   turn: str) -> tuple[int, list[MergeFlowResult], str | None]:
    """What the lead's turn ``turn`` did with its coding chain, from the run's ledger rows between
    its ``unit.turn.start`` and its ``unit.turn.end`` (or the ledger's end): how many links it
    opened (each spent one author credit; a link's rows carry its number, ``LinkTagged``, and a link
    that never opened still recorded its result), each closed link's result
    (``analyst.tool.authored``, in order), and the rationale of its last accepted ``author_chain``
    (``None`` when it filed none)."""
    from auto_research.agents.react import AUTHOR_CHAIN_TOOL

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


def _request_brief(requests: Sequence[Any], index: int) -> BriefReport | None:
    """The ``index``-th of ``requests`` (``AnalystToolRequest`` values, aligned with the peers'
    reports) as its brief, or ``None``."""
    value = requests[index] if index < len(requests) else None
    return BriefReport(id="tool_request", value=value) if value is not None else None


def _mint_task_input(store: ReceiptStore | None, task: Any) -> str | None:
    """Record the task a unit was handed and return its receipt handle (named on the turn's start
    in the ledger). A brief grounds nothing (``is_evidence``); the request's own numbers are
    restated by citing the request's receipt."""
    if store is None or task is None:
        return None
    text = "\n".join(filter(None, [getattr(task, "question", ""), getattr(task, "instructions", "")]))
    if text.strip():
        return store.mint_input(text).handle
    return None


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
        if key == HUMAN:
            continue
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
    and gaps (as ``graph.builder._literature_cited`` reads them). A reviewer report: the citations
    in its prose (``reviewer_claims``; its brief is a report of its own) and its placed figures' handles. An analyst
    report: the citations in its summary, uncertainty and findings and its figures' receipts. A job's
    answer (row RC2): the citations in its answer and findings.
    """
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
        if store is not None:
            named.extend(_receipt_handles_for_figures(store, getattr(report, "figures", None) or ()))
    cited = [b.handle for text in texts for b in parse_bindings(text, own_source=own_source)]
    return list(dict.fromkeys([*cited, *named]))


def _cycle_instruction(cycle: LeadCycle, tool_requests: Mapping[str, Any], rounds_left: int,
                       target: str | None = None) -> str:
    """The one instruction that opens the cycle: what the turn is for, and how it ends.

    Short on purpose — each tool's own description says what it needs, which is the channel a
    Pydantic ``#`` comment never reached and whose absence killed a launch at $19.43.
    """
    lines = [
        "This is your turn on the analysts' work. Investigate as long as you need (read_file, "
        "list_dir, web_search and your other read tools), then write YOUR REPORT with write_report and "
        "edit_report — your report is your decision — and end the turn with turn_end. "
        "The harness checks the report before accepting and tells you exactly what is missing, "
        "so a rejection is a fix, not a failure.",
        "Set rework=true in the report to send the analysts back for one more round, saying why "
        "(rationale), and write what to look at as your what_to_probe brief (write_report with report "
        f"set to what_to_probe) — {rounds_left} round(s) still allowed. Leave rework=false and the "
        "report IS the analysis result: summary, findings and a declared status.",
    ]
    if cycle.authoring_enabled:
        raised = [request.proposed_tool_name for request in tool_requests.values()]
        lines.append(
            "A worker reports the toolkit lacks capability the analysis needs "
            f"({', '.join(raised) or 'see the tool_requests'}). Read the target lib/ source first, "
            "then brief the ordered chain with author_chain — one link is one capability is one "
            "commit. Briefing does not end your turn: the first coding session opens, you steer "
            "it with message to the coder and submit_for_review, and when a link finishes the next "
            "one "
            "opens automatically. A link that cannot be made mergeable simply ends and the chain "
            "moves on; you decide when to stop and write your report."
        )
        if target:
            lines.append(f"Coding pipeline target toolkit: {target}.")
        from auto_research.sandbox.gate import ci_test_rules

        lines.append(ci_test_rules())
    lines.append(
        "An honest stop is a correct outcome with no quality penalty: report real results, or "
        "report none — never fabricate a result to fill a gap."
    )
    return " ".join(lines)



_CHAIN_DRIVING_TOOLS = frozenset({AUTHOR_CHAIN_TOOL, SUBMIT_TOOL, RESPOND_TO_REVIEW_TOOL})


def _unanswered_call_ids(messages: list) -> list[str]:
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


#: The media trigger of a segment boundary (R3), moved into the harness (B5); the old name stays.
from auto_research.harness.context import media_trigger as _media_trigger  # noqa: E402


def _compact_coding_span(messages: list, mark: int, summary: str) -> list:
    """Close a finished link's coding span as a segment bound (human ruling B14 (c)).

    A coding session is opened by a tool call — ``author_chain`` for the first link, the
    ``submit_for_review`` or ``respond_to_review`` that closed the previous one thereafter — and
    ``mark`` is where that
    call's result lands. Applied at a complete tool round (the batch that closed the link has its
    results), the cut keeps everything before ``mark`` word for word, rewrites the opening answer
    to the link's outcome, and removes the rest — the coder transcript and the closing turn::

        [previous … opening CALL] [its ANSWER] [the link …, the CALL that closed it, its results]
                kept, unchanged      REWRITTEN                    removed (the ledger keeps it)

    So the prefix the lead's earlier thinking was produced under is unchanged, the link's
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
    if not any(part.name in _CHAIN_DRIVING_TOOLS for part in answer.results):
        return messages
    rebuilt = ToolResultMessage(
        results=[
            part.model_copy(update={"content": summary})
            if part.name in _CHAIN_DRIVING_TOOLS
            else part
            for part in answer.results
        ]
    )
    return messages[:mark] + [rebuilt]


def _authoring_result(session: Any, spec: Any) -> MergeFlowResult:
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


def _chain_decision(cycle: LeadCycle, attempted: Sequence[str]) -> AuthoringDecision | None:
    """The cycle's authoring decision: every brief filed, the attempted links first in the order
    they opened (aligned with ``outcome.authored``; each locked at its link's end, so it is the
    version the attempt was given), then those never opened (C3)."""
    if cycle.brief is None or not cycle.specs:
        return cycle.brief
    order = [*attempted, *(bid for bid in cycle.specs if bid not in attempted)]
    return AuthoringDecision(
        should_author=True, tool_specs=[cycle.briefs[bid].value for bid in order],
        rationale=cycle.brief.rationale,
    )


def _pipeline_target(unit: Any) -> Any:
    """The toolkit ``unit``'s coding pipeline authors into (kind B's target): its definition's grant,
    ``coding_pipeline: <toolkit>``, as a ``ToolkitContract``; None when it holds none (row K1: the
    target travels with the session, never through a process-wide binding)."""
    from auto_research.toolkit_contract import toolkit_named

    name = getattr(getattr(unit, "definition", None), "coding_pipeline", None)
    return toolkit_named(name) if name else None


class _ChainDriver:
    """Owns the authoring chain's sessions for one cycle, advancing on a tool result (A7).

    The lead's loop never ends to move between links. When a link finishes — committed, or its CI
    budget spent — the handler calls :meth:`advance`, which closes that session, drops its coding
    transcript, and opens the next link's session, returning the sentence the lead reads next.

    Every session lifecycle and every git operation lives here, in Python, exactly as before
    (§9.9): the model asks for the next link, it never builds one. ``drive_authoring`` is
    untouched and still owns its own single session — it backs the paper's published authoring
    measurements, so its path stays byte-identical.
    """

    def __init__(
        self,
        *,
        lead: "AnalystLeadAgent",
        provider: Any,
        cycle: LeadCycle,
        outcome: LeadCycleOutcome,
        messages: list,
        toolkit_root: Path | None,
        worktree_base: Path | None,
        direct_branch: str | None,
        colead: Any | None,
        human_handler: Any | None,
        coder: Any | None,
        allow_correlated_review: bool,
    ) -> None:
        self.lead = lead
        self.provider = provider
        self.cycle = cycle
        self.outcome = outcome
        self.messages = messages
        self.toolkit_root = toolkit_root
        self.worktree_base = worktree_base
        self.direct_branch = direct_branch
        self.colead = colead
        self.human_handler = human_handler
        self.coder = coder
        self.allow_correlated_review = allow_correlated_review
        # The ids of the briefs whose links were opened, in order (C3: a session is bound to its
        # brief by id; the queue of links still to open is the cycle's, `cycle.queue`).
        self.attempted: list[str] = []
        self.session: Any = None  # the live one, if any
        self.spec: Any = None
        self.brief: Any = None    # the live link's brief report
        self.patches: dict[str, Any] = {}  # brief id -> (its link's saved patch, reset failed)
        self.mark = 0             # where the current link's coding transcript starts
        # The first message of the open link's own conversation (after its opening answer, or
        # after the compaction record a mid-link compaction left; user ruling 2026-11-20).
        self.link_from = 0
        self.turn_id: str | None = None  # the lead turn whose conversation this driver edits
        # (mark, summary, tool, status) per link closed since the last boundary, in order.
        self.pending_cuts: list[tuple] = []
        # Set when a link was refused because the toolkit tree is dirty (C2d): every later link
        # would be refused the same way, so none is opened and no further credit is spent.
        self.blocked: str | None = None

    async def advance(self) -> str:
        """Close the current link and open the next; return what to tell the lead."""
        closed = await self._close_current()
        opened = await self._open_next()
        return f"{closed}\n\n{opened}" if closed else opened

    def state_lines(self) -> list[str]:
        """One line per brief of the turn, written by code from the driver's own state (C4)."""
        results = dict(zip(self.attempted, self.outcome.authored))
        lines = []
        for brief_id, brief in self.cycle.specs.items():
            if self.brief is brief:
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
            elif brief_id in self.cycle.queue:
                state = f"queued, {self.cycle.queue.index(brief_id) + 1} of {len(self.cycle.queue)}"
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
        for brief_id in self.cycle.queue:
            self.cycle.briefs[brief_id].stranded = True

    async def _open_next(self) -> str:
        """Open the next unfinished link, if any; return what to tell the lead."""
        if self.blocked is not None:
            self._strand_queue()
            return self.blocked
        if not self.cycle.queue:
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
        brief_id = self.cycle.queue.pop(0)
        brief = self.cycle.briefs[brief_id]
        spec = brief.value
        self.attempted.append(brief_id)
        position, total = len(self.attempted), len(self.attempted) + len(self.cycle.queue)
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
            mint_brief(brief, getattr(self.provider, "receipts", None),
                       getattr(self.provider, "receipt_source", None))
            self.outcome.authored.append(result)
            await self.lead._record(
                "analyst.tool.authored", level=5,
                summary=f"Tool authoring failed: {spec.proposed_tool_name}",
                data={"result": result.model_dump(mode="json")},
            )
            # The lead is told which link and why, in the result that closed the previous one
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
        `_open` — the mark, the provider swap, the background seed — is free bookkeeping that a
        test must exercise rather than stand in for; only building, connecting and driving a
        real coder costs money. A double installed one layer up (over `_open` itself) removes
        the very bookkeeping under test, which is how a mark recorded one message too early
        reached production with a green suite.
        """
        from auto_research.sandbox.merge_flow import build_authoring_session

        return build_authoring_session(
            spec,
            target=_pipeline_target(self.lead),  # the holder's grant: the toolkit this link authors into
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

    async def _open(self, spec: Any, brief: Any = None) -> None:
        session = await self._build_session(spec)
        # The link's number and brief id ride every row the session records (B5c).
        tags = getattr(session, "link_tags", None)
        if isinstance(tags, dict):
            tags.update(link=len(self.attempted), brief_id=getattr(brief, "id", None))
        control = self.lead.run_control
        if brief is not None:
            # Bound by id (C3): the session reads the brief's current version from here on.
            session.brief, brief.bound = brief, True
            # The earlier links it builds on, as they stand, for the coder and the co-lead (ruling 6).
            from auto_research.agents.react import dependency_states

            session.dependencies = lambda: dependency_states(brief, self.cycle.briefs)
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
        self.provider.authoring_session = session
        self.session, self.spec, self.brief = session, spec, brief
        self.cycle.session_open = True
        # A message for the lead (a human steer, the coder's question) wakes a pending `wait_for_reply` at once, rather than at its
        # timeout; the steer itself is still delivered by the loop's own drain (A2 hold rule).
        control, key = self.lead.run_control, getattr(self.lead, "agent_key", None)
        if control is not None and key and hasattr(session, "watch_steers"):
            session.watch_steers(control.steer_event(key))
        # Where this link's OPENING CALL will be answered. The loop appends the assistant
        # turn, runs the tools (we are inside one of them now), then appends one results turn —
        # so `len(messages)` is the index that results turn takes. `_compact_coding_span`
        # rewrites the answer there rather than cutting from it, which is what keeps the
        # opening call paired; a cut starting here orphaned it and 400'd the next call.
        self.mark = len(self.messages)
        self.link_from = self.mark + 1
        # The brief goes to the coder in the BACKGROUND, so filing `author_chain` returns at once
        # and the lead keeps its turn — which is what §9.3 promises and what this line used to
        # break. Measured 2026-09-12: a blocking seed held the lead still for 263 s, and because
        # no background task existed the status tool reported "you have not sent the coder anything
        # yet" to a lead whose coder had just worked for four minutes — advice that would have had
        # it re-send the whole brief. The first turn's narration was discarded here too, so the
        # lead re-read five files by hand to learn what its own coder had already told it.
        # A session predating B (a benchmark's, a test double's) has no `start_drive`; it keeps
        # the blocking call, as `execute_coder_message` does for the same reason.
        if hasattr(session, "start_drive"):
            session.start_drive(session.initial_message)
        else:
            await session.drive(session.initial_message)

    async def _close_current(self) -> str:
        """Record the finished link's result, compact its coding span, release the session.

        Returns "" or, when the session's close raised, the sentence telling the lead so (C2b):
        the tool call that closed the link still returns, so a commit it landed keeps its receipt.
        """
        if self.session is None:
            return ""
        session, spec = self.session, self.spec
        self.session = self.spec = None
        brief_id = self.brief.id if self.brief is not None else None
        if self.brief is not None:
            # Its consumption ended (C3 ruling): an uncommitted link's brief locks here and keeps
            # what the failed attempt was given; a committed one locked at its commit.
            self.brief.bound = False
            self.brief.lock("link_end")
            mint_brief(self.brief, getattr(self.provider, "receipts", None),
                       getattr(self.provider, "receipt_source", None))
            self.brief = None
        self.cycle.session_open = False
        result = _authoring_result(session, spec)
        self.outcome.authored.append(result)
        if result.status == "committed":
            self.outcome.committed += 1
        # Both arms compact. A rejection used to be kept whole on the grounds that it is what
        # the next brief has to be written against (B6) — true, and it is the summary's job to
        # carry it, which is why the failure wording ends by handing the choice back to the
        # lead. The raw transcript stays in the run ledger for a human.
        span = self.messages[self.mark + 1:]
        summary = await self._outcome_for(spec, result, span, session)
        # The cut waits for a complete tool round (B14 (c)): this runs inside the tool call that
        # closed the link, whose result the loop has not appended yet. The loop applies it at its
        # next boundary (`apply_cut`, via the lead's `_segment_cut`), or `close()` does.
        self.pending_cuts.append((self.mark, summary, spec.proposed_tool_name, result.status))
        self.lead._segment_cut = self.apply_cut
        await self.lead._record(
            "analyst.tool.authored", level=5,
            summary=f"Tool authoring {result.status}: {spec.proposed_tool_name}",
            data={"result": result.model_dump(mode="json")},
        )
        self.provider.authoring_session = None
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

    async def _outcome_for(self, spec: Any, result: Any, span: list, session: Any) -> str:
        """What the opening call answers with once its link is decided.

        Two halves, and the split is the whole safety argument. The **facts** — outcome, commit
        identifier, submissions spent, credits left — are read off the session and the result
        and written here, in Python, because this text is the lead's only view of the link and
        its next brief is written against it. The **narrative** is a summary of the coding span
        by a cheap model, which can therefore be thin or wrong without putting a false commit or
        a false verdict in front of the lead.
        """
        name = spec.proposed_tool_name
        narrative = await self._narrative_for(span)
        await self._record_link(spec, result, session, narrative)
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

    async def _record_link(self, spec: Any, result: Any, session: Any, narrative: str) -> None:
        """The closed link's record (B5c), written by code beside the lead's own summary: its number
        and brief, the outcome, the commit, the submissions, the CI pipeline's last result with its
        failing checks and the co-lead's last verdict with its issues. A compaction restates it."""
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
            data={"link": tags.get("link", len(self.attempted)),
                  "brief_id": tags.get("brief_id"), "tool": spec.proposed_tool_name,
                  "status": result.status, "reason": getattr(result, "reason", None),
                  "commit_sha": getattr(result, "commit_sha", None),
                  "submissions_used": used, "submission_cap": cap,
                  "author_credits_left": self.outcome.author_budget,
                  "gate": plain(gate), "review": plain(review), "summary": narrative},
        )

    async def _narrative_for(self, span: list) -> str:
        """One paragraph on the coding span, from the lead's own fork (B5b): its model over its
        live conversation, every call of the turn that closed the link answered by a placeholder
        (its result lands after this record), the tools its last call declared refused, the
        summary through structured output and checked like a compaction's; "" if none can be had.

        A narrative that fails leaves the facts standing alone rather than leaving the opening call
        unanswered — an empty narrative costs the lead detail, an absent answer costs the run.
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
        if self.session is not None:
            self.mark, self.link_from = index, index + 1

    async def apply_cut(self, messages: list) -> None:
        """Apply the pending link cut at a complete tool round (B14 (c)), and record it.

        The outcome the lead reads is the link's summary followed by what the closing call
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
        records = self.__dict__.setdefault("link_records", [])
        records.extend(p[1] for p in pending)
        summary = "\n\n".join(records)
        tool = ", ".join(p[2] for p in pending)
        status = ", ".join(p[3] for p in pending)
        closing = [
            part.content
            for message in messages[mark + 1:] if isinstance(message, ToolResultMessage)
            for part in message.results if part.name in _CHAIN_DRIVING_TOOLS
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
        messages[:] = _compact_coding_span(messages, mark, outcome)
        if self.session is not None:
            self.mark = mark  # the next link's opening answer is the one just rewritten
            self.link_from = len(messages)
        await self.lead._record(
            "analyst.tool.compacted", level=6,
            summary=f"Coding span compacted: {tool}",
            data={
                "tool": tool,
                "status": status,
                "turns_dropped": dropped,
                "outcome": outcome,
                # The same edit, as a history part: a rebuild replays `_compact_coding_span`.
                **(self.lead._history_part(
                    "rewrite", turn=self.turn_id, op="coding_span", mark=mark, summary=outcome,
                ) if self.turn_id else {}),
            },
        )

    async def close(self) -> None:
        """Release whatever is still open when the cycle ends, however it ended.

        A link closed in the loop's last batch is not cut: the turn is over (a filed batch must
        stay as the validator accepted it), and the next turn's opening transcript bounds it.

        When the run is being stopped (or a channel failure ends it), an open link is left to the
        stop's cleanup (ruling D8): it resets the branch after the sandboxes are killed, in
        order, and no model is called on the way out (the link's summary would call one).
        """
        if self.session is not None and _run_ending(self.lead.run_control):
            # The link's record says it ended with the run (B5c), so a resume never reads it as
            # open; no model is called on the way out.
            tags = dict(getattr(self.session, "link_tags", None) or {})
            await self.lead._record(
                "analyst.tool.link_record", level=5,
                summary=f"Coding link {tags.get('link', '?')} ended with the run: "
                        f"{getattr(self.spec, 'proposed_tool_name', '?')}",
                data={"link": tags.get("link", len(self.attempted)), "brief_id": tags.get("brief_id"),
                      "tool": getattr(self.spec, "proposed_tool_name", None), "status": "stopped",
                      "reason": "the run was stopped while the link was open; the stop's cleanup "
                                "resets its work",
                      "submissions_used": self._submissions_spent(self.session)[0],
                      "submission_cap": self._submissions_spent(self.session)[1]},
            )
            self.session = self.spec = None
            if self.brief is not None:
                self.brief.bound, self.brief = False, None
            self.pending_cuts = []
            self.provider.authoring_session = None
            self.cycle.session_open = False
            return
        await self._close_current()
        self.pending_cuts = []
        if getattr(self.lead, "_segment_cut", None) == self.apply_cut:
            self.lead._segment_cut = None


class AnalystLeadAgent(Unit):
    """Analyst lead role: adjudicate worker reports into one report."""

    role = "analyst_lead"
    definition_name = "analyst_lead"
    report_models = (AnalystReport,)
    # A3: the lead's report carries its decision, so its surface (its definition's `lead_report`)
    # adds `rework`/`rationale` and the `needs_human` status; its brief to the workers is its
    # `what_to_probe` brief (the report kind's), while the worker's is its `tool_request`.

    def __init__(
        self,
        *,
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
        # V-4: stable working-folder key + report dir (set by runtime). The lead's figure catalog is
        # keyed by *worker* source (one list per worker), accumulated append-only across debate rounds
        # AND rework iterations (the lead instance persists), so a figure produced any round stays
        # citable — closing the "last-round-only" leak. Monotonic debate-round counter names the
        # per-round report; the last report is this agent's _last_report.
        self.agent_key: str | None = None
        self.report_dir: Path | None = None
        # Provenance: the run's ReceiptStore (set by runtime). The lead may cite its own reads and
        # every receipt a worker report it received cites (with their ancestors).
        self.receipts: ReceiptStore | None = None
        self._figure_catalog: dict[str, list[FigureRef]] = {}
        self._round = 0
        self._last_report: AnalystReport | None = None

    def _load_exchange(self) -> None:
        """The exchange, and the chain lines of earlier cycles, from the run's ledger once (C4b)."""
        super()._load_exchange()
        if "_earlier_chain" in self.__dict__:
            return
        from auto_research.agents.history import chain_states

        key, monitor = getattr(self, "agent_key", None), getattr(self, "monitor", None)
        self._earlier_chain: list[str] = (
            chain_states(monitor, key, run_id=getattr(monitor, "run_id", None))
            if key and monitor is not None else []
        )

    def _pin_state(self) -> str | None:
        """The exchange with the human, then the chain as the runtime holds it: this turn's
        briefs, every closed link's record stacked one per link (B5b), and the briefs of earlier
        cycles (``compaction.chain_block``)."""
        from auto_research.agents.compaction import chain_block

        self._load_exchange()
        parts = [part for part in [super()._pin_state(), chain_block(self)] if part]
        return "\n\n".join(parts) or None

    def _make_report_workspace(
        self, source_reports: dict[str, AnalystReport]
    ) -> ReportWorkspace | None:
        """Build this adjudication's report workspace (V-4), or None with no report dir wired.

        The catalog is the lead's per-worker figure catalog (source = worker key); ``source_reports``
        reach the lead whole in its task (``worker_reports``), with every figure's label
        (``figure_catalog``, B18). ``own_source='self'``: the lead produces no figures.
        """
        report_dir = self.report_dir
        if report_dir is None:
            return None
        kind = self.report_kind
        return ReportWorkspace(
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
            # A3 — and the reason this is spelled out on BOTH builders: the lead overrides the
            # base one, so setting the surface only there left the lead with the worker's fields
            # and no way to express its own decision. A live lead found it and said so in its own
            # report: "the schema I am given has no rework field, so the decision is carried in
            # prose." Read off the unit's definition, so the two builders cannot disagree.
            prose_fields=kind.fields,
            status_values=kind.status_values,
            brief_ids=kind.briefs,
            report_class=self.definition.report,
            receipts=self.citable(_receipt_scope(
                self.receipts, (self.agent_key and self.source) or "analyst_lead", source_reports.values()
            )),
            receipt_source=(self.agent_key and self.source) or "analyst_lead",
        )

    async def _brief_turn(self, payload: dict[str, Any], *, answer: Any = None) -> tuple[Any, UnitTurn, Any]:
        """A spawned lead's turn (step 5): its read tools and its report, which is its judgement of
        what the brief names; no debate round is its to grant (a rework is refused) and no coding
        pipeline (its seat holds none until step 6). With ``answer`` (a job, row RC2) its read tools
        write that answer; its round and last report are unmoved, no cycle is opened."""
        from auto_research.agents.react import _brief_viewable

        if self.tools is None:
            raise RuntimeError("the analyst lead needs its read tools; the runtime wires them "
                               "(units.wiring.wire_unit)")
        if answer is not None:
            held = answer(self.citable(_receipt_scope(self.receipts, (self.agent_key and self.source)
                                                      or "analyst_lead")))
            source = self.read_only_source()
            source.answer_workspace = held
            return (source, UnitTurn(report=held, viewable=self._viewable_by_message),
                    lambda: held.written_report)
        self._round += 1
        workspace = self._make_report_workspace({})
        cycle = LeadCycle(authoring_enabled=False, rounds_left=0)
        provider = self.read_only_source(report_workspace=workspace, cycle=cycle)
        if workspace is not None:
            workspace.briefs, workspace.viewable = cycle.briefs, self._viewable_by_message
            cycle.brief_viewable = _brief_viewable(workspace)

        def filed() -> AnalystReport | None:
            report = workspace.written_report if workspace is not None else None
            if report is not None:
                self._last_report = report
            return report

        return provider, UnitTurn(report=workspace, cycle=cycle, viewable=self._viewable_by_message), filed

    # -- its record of a turn (step 5 R2d): a cycle's outcome, what the debate acts on --

    def _turn_result(self, entry: str, value: Any, kwargs: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(value, LeadCycleOutcome):
            return super()._turn_result(entry, value, kwargs)

        def dump(item: Any) -> Any:
            return item.model_dump(mode="json") if item is not None else None

        return {"cycle": {"filed": value.filed, "report": dump(value.report), "decision": dump(value.decision),
                          "authored": [dump(a) for a in value.authored], "committed": value.committed,
                          "author_budget": value.author_budget}}

    def _result_value(self, entry: str, data: Mapping[str, Any], kwargs: Mapping[str, Any], *,
                      turn: str | None = None) -> Any:
        cycle = data.get("cycle")
        if cycle is None:
            return super()._result_value(entry, data, kwargs, turn=turn)
        return LeadCycleOutcome(
            filed=cycle["filed"],
            report=AnalystReport.model_validate(cycle["report"]) if cycle["report"] is not None else None,
            decision=(AuthoringDecision.model_validate(cycle["decision"])
                      if cycle["decision"] is not None else None),
            authored=[MergeFlowResult.model_validate(a) for a in cycle["authored"]],
            committed=int(cycle["committed"]), author_budget=int(cycle["author_budget"]),
        )

    async def _restored_source(self, source: Any, ledger: Any) -> None:
        """A cycle rebuilt for its turn from the record keeps what its chain did before the run
        stopped (no credit regained, no closed link lost): the links opened, oldest first, are its
        first briefs in filing order (the chain opens them in that order); their spent credits, the
        results of the closed ones and the decision its last chain filed come back; a link the run
        stopped in closes as interrupted, recorded as closed links are (its work reset at the
        incident, its patch saved by the launch's heal)."""
        driver = getattr(self, "_chain_driver", None)
        if driver is None:
            return
        opened, authored, rationale = recorded_chain(self._ledger_rows(), self.agent_key or self.role,
                                                     ledger.turn.id)
        cycle, outcome = driver.cycle, driver.outcome
        driver.attempted = list(cycle.specs)[:opened]
        cycle.queue[:] = [b for b in cycle.queue if b not in driver.attempted]
        outcome.authored = list(authored)
        outcome.committed = sum(r.status == "committed" for r in authored)
        outcome.author_budget -= opened
        if rationale is not None and cycle.specs:
            cycle.brief = AuthoringDecision(should_author=True, rationale=rationale,
                                            tool_specs=[b.value for b in cycle.specs.values()])
        for brief_id in driver.attempted[len(authored):]:
            brief = cycle.briefs[brief_id]
            if brief.locked_by is None:
                brief.lock("link_end")
            result = MergeFlowResult(
                tool_spec_id=getattr(brief.value, "id", None) or brief.value.proposed_tool_name,
                status="failed", reason=INTERRUPTED_LINK)
            outcome.authored.append(result)
            await self._record("analyst.tool.authored", level=5,
                               summary=f"Tool authoring interrupted: {brief.value.proposed_tool_name}",
                               data={"result": result.model_dump(mode="json"), "interrupted": True})

    def _carried_by(self, record: Any, kwargs: Mapping[str, Any]) -> Any:
        """A cycle that raised before its result line was written still charges what its chain
        spent (N11): its outcome rebuilt from the record."""
        if record.action != "run_cycle":
            return None
        opened, authored, _ = recorded_chain(self._ledger_rows(), self.agent_key or self.role, record.turn)
        return LeadCycleOutcome(filed=None, author_budget=int(kwargs.get("author_budget", 0) or 0) - opened,
                                authored=list(authored),
                                committed=sum(r.status == "committed" for r in authored))

    def _turn_state(self) -> dict[str, Any]:
        return {"round": self._round, "figures": {
            key: [f.model_dump(mode="json") for f in slot] for key, slot in self._figure_catalog.items()}}

    def _restore_turn(self, state: Mapping[str, Any], result: Mapping[str, Any],
                      rows: Sequence[Mapping[str, Any]] = ()) -> None:
        self._round = int(state.get("round") or 0)
        self._figure_catalog = {key: [FigureRef.model_validate(f) for f in slot]
                                for key, slot in (state.get("figures") or {}).items()}
        recorded = result.get("result") or {}
        report = (recorded.get("cycle") or recorded).get("report")
        if report is not None and not result.get("raised"):
            self._last_report = AnalystReport.model_validate(report)

    # ------------------------------------------------------------------
    # The cycle: ONE ReAct loop, ONE conversation, decisions filed as forms (§9.3).
    # ------------------------------------------------------------------

    def _accumulate_figures(
        self, reports: Sequence[AnalystReport], sources: Sequence[str] | None
    ) -> tuple[list[str], dict[str, AnalystReport], list[FigureRef]]:
        """Fold each worker's cited figures into its catalog source (append-only, deduped).

        The catalog is keyed by *worker*, accumulated across debate rounds AND rework iterations
        (this instance persists), so a figure produced in any round stays citable — that is what
        closed the "last-round-only" leak (V-4). Returns the source keys, the latest report per
        source (whose receipts the lead may cite), and every accumulated figure.
        """
        source_keys = (
            list(sources)
            if sources is not None
            else [f"analyst_worker_{i}" for i in range(len(reports))]
        )
        source_reports: dict[str, AnalystReport] = {}
        for key, report in zip(source_keys, reports):
            slot = self._figure_catalog.setdefault(key, [])
            existing = {(str(f.path), f.sha256) for f in slot}
            for fig in report.figures:
                sig = (str(fig.path), fig.sha256)
                if sig not in existing:
                    existing.add(sig)
                    slot.append(fig)
            source_reports[key] = report
        all_figures = [fig for slot in self._figure_catalog.values() for fig in slot]
        return source_keys, source_reports, all_figures

    @keyed_turn
    @_one_turn_at_a_time
    async def run_cycle(
        self,
        task: AnalysisTask,
        reports: Sequence[AnalystReport],
        *,
        sources: Sequence[str] | None = None,
        rounds_left: int = 0,
        author_budget: int = 0,
        toolkit_root: Path | None = None,
        worktree_base: Path | None = None,
        direct_branch: str | None = None,
        colead: Any | None = None,
        human_handler: Any | None = None,
        coder: Any | None = None,
        allow_correlated_review: bool = False,
        tool_requests: Mapping[str, AnalystToolRequest] | None = None,
    ) -> LeadCycleOutcome:
        """Run one analysis cycle as ONE ReAct loop over one conversation (A7).

        ``tool_requests``: the ``tool_request`` brief each worker filed with its report, by worker key
        (the debate's edge from the workers, CLAUDE.md §9.8); handed in the cycle's task with each
        one's version hash, and what makes authoring available.

        This is the lead's whole turn, and it has no stages. The lead investigates, briefs a coder
        chain if the analysts hit a missing capability, drives and submits each link, writes its
        report, and ends by calling ``turn_end`` — all in a single loop over a single
        conversation. **Its report is its decision**, the same contract an analyst already writes:
        ``rework`` sends the analysts back, otherwise the report is the analysis result.

        What this replaced, and why. The lead used to state decisions by *filing a form*, and a
        filed form ended the round. While authoring, the only two forms it could file were both
        whole-cycle terminals — so "this link is dead, try the next" was inexpressible, and a lead
        that ran a link's CI budget out had no action that meant anything else. Slot 1 of the
        2026-09-11 batch ended a whole analysis with **11 of 12 author credits unspent**; slot 2,
        from the identical position, spent a debate round and a full worker rerun to say the same
        thing. One missing action, two different scars. The chain now advances on a *tool result*
        (``LeadCycle.advance_chain``), so a dead link is a sentence in the conversation rather than
        the end of the turn.

        **Python still owns the counting.** ``rounds_left`` bounds the debate and is enforced at
        ``turn_end``; ``author_budget`` bounds authoring attempts; every session lifecycle and
        every git operation stay here (§9.9); the caller reloads the registry and reruns the
        workers. The loop chooses *what* to do; this decides *how many times*.

        **The coding middle is dropped at its own boundary**, per link, keeping the brief and the
        submit result with its real commit SHA — whole turns only, nothing synthesized. Safe here
        because the lead's tools are all resident (``ReadOnlyToolProvider`` defers none), so no
        dropped turn can de-activate a discovered tool (§13 watch item (a)).

        Returns a :class:`LeadCycleOutcome`. ``report=None`` means the lead never wrote one, which
        the caller treats as the failure it is — nothing is composed on its behalf ([F6]).
        """
        self._round += 1
        source_keys, source_reports, all_figures = self._accumulate_figures(reports, sources)
        task_receipt = _mint_task_input(self.receipts, task)
        workspace = self._make_report_workspace(source_reports)
        authoring_possible = (
            self.definition.coding_pipeline is not None  # its seat's grant (kind B, §9.7)
            and toolkit_root is not None
            and author_budget > 0
            and bool(tool_requests)
        )
        cycle = LeadCycle(authoring_enabled=authoring_possible, rounds_left=rounds_left)
        outcome = LeadCycleOutcome(filed=None, author_budget=author_budget)
        if self.tools is None:
            # No tool surface: nothing to investigate with and no way to write a report. The
            # honest answer is the failure, not a composed report ([F6]).
            return outcome

        payload = {
            "task": _for_reader(task, self.receipts),
            "worker_reports": [_for_reader(report, self.receipts) for report in reports],
            "worker_sources": source_keys,
            "your_turn": _cycle_instruction(cycle, tool_requests or {}, rounds_left,
                                            self.definition.coding_pipeline),
        }
        if tool_requests:
            # Each worker's tool_request brief, as its document reads, with its version (the hash
            # every reader of a brief records, §9.8).
            payload["tool_requests"] = {
                key: {"version": brief.sha256, "brief": brief.document()}
                for key, brief in ((k, BriefReport(id="tool_request", value=v)) for k, v in tool_requests.items())
            }
        history, history_base = await self._history_seed()
        all_figures, not_attached = self._task_figures(all_figures, continued=bool(history))
        # B18: every worker figure the report can place, by its citable label, once. A figure
        # past this turn's image budget carries its receipt handle on the same line, so no
        # figure is listed twice (this replaces `_task_figures`' separate `figures_not_attached`).
        from auto_research.agents.history import figure_entries

        left_out = {entry["handle"] for entry in not_attached}
        handle_of = {
            entry["ref"].get("sha256"): entry["handle"]
            for entry in figure_entries(
                [f for slot in self._figure_catalog.values() for f in slot], self.receipts
            )
        }
        payload["figure_catalog"] = {
            "note": (
                "Place a figure with its label as a '- [analyst_worker_i:k]' line under # figures. "
                "Each attached image is captioned with its label; view_receipt with a figure's "
                "receipt handle shows any figure again, including one marked 'not attached' (past "
                "this turn's image budget)."
            ),
            "figures": [
                label
                + (f" (receipt {handle_of[fig.sha256]})" if handle_of.get(fig.sha256) else "")
                + (" (not attached)" if handle_of.get(fig.sha256) in left_out else "")
                for key, slot in self._figure_catalog.items()
                for label, fig in zip(_figure_labels(key, slot), slot)
            ],
        }
        # Each attached image carries its label, so an image and its catalog line pair up even
        # when two workers' plots share a caption.
        label_of = {
            fig.sha256: label
            for key, slot in self._figure_catalog.items()
            for label, fig in zip(_figure_labels(key, slot), slot)
        }
        all_figures = [
            f.model_copy(update={"caption": label_of[f.sha256]}) if f.sha256 in label_of else f
            for f in all_figures
        ]
        messages: list = self.seed(history, payload)
        # The turn's own source: the cycle's tools (its coding pipeline while it authors) and its
        # report; the configured provider is never changed.
        provider = self.read_only_source(report_workspace=workspace, cycle=cycle)
        if workspace is not None:
            # The turn's briefs are reports of the same turn (C3): one dict, reached by id.
            workspace.briefs, workspace.viewable = cycle.briefs, self._viewable_by_message
            from auto_research.agents.react import _brief_viewable

            cycle.brief_viewable = _brief_viewable(workspace)
        cycle.records = self.store_records  # a tool brief's records, checked before its submission

        driver = _ChainDriver(
            lead=self,
            provider=provider,
            cycle=cycle,
            outcome=outcome,
            messages=messages,
            toolkit_root=toolkit_root,
            worktree_base=worktree_base,
            direct_branch=direct_branch,
            colead=colead,
            human_handler=human_handler,
            coder=coder,
            allow_correlated_review=allow_correlated_review,
        )
        cycle.advance_chain = driver.advance
        self._chain_driver = driver  # its state is restated after every cut (C4)
        # A re-issued cycle continues its turn in the same id (step 5 R2d).
        driver.turn_id = turn_id = self.resumed_turn_id() or new_turn_id(self.agent_key or self.role)

        try:
            end = await self.run_turn(TurnTask(
                action="run_cycle", messages=messages, base=history_base, source=provider,
                checks=UnitTurn(report=workspace, cycle=cycle, viewable=self._viewable_by_message,
                                pipeline_target=_pipeline_target(self)),
                images=all_figures, task_receipt=task_receipt, share_messages=True, turn_id=turn_id,
            ))
        except BaseException as exc:
            if isinstance(exc, UnitTurnFailed):
                # The cycle's outcome leaves with the failure (C3b): the debate charges the author
                # credits it spent (N11), and the close below records the link still open.
                exc.cycle_outcome = outcome
            failure = exc
            raise
        else:
            failure = None
        finally:
            try:
                await driver.close()
                # This turn's briefs, as they ended, stay in the restated state of later turns
                # (C4), in the ledger too, so a new process restores them (C4b).
                ended = [f"(cycle {self._round}) {line[2:]}" for line in driver.state_lines()]
                if ended:
                    self._load_exchange()
                    self._earlier_chain.extend(ended)
                    await self._record(
                        "analyst.lead.chain_state", level=6,
                        summary=f"{len(ended)} brief(s) of this cycle, as they ended",
                        data={"lines": ended},
                    )
            except Exception as cleanup:
                if failure is None:
                    raise
                # The turn's own failure is the news (§9.3.8: a ReactBudgetExhausted is never
                # replaced): the cleanup's is recorded and the original goes on.
                await self._record(
                    "analyst.lead.cleanup_failed", level=1,
                    summary=f"Closing the cycle after its failure failed: {cleanup!r}",
                    data={"error": repr(cleanup), "failure": repr(failure)},
                )
            finally:
                # Released even when the close raised (C4b).
                self._chain_driver = None

        # Only an accepted `turn_end` makes the draft the report (ruling D4); an unfiled draft is
        # no decision, and the caller treats `None` as the failure it is.
        report = _written_report(workspace) if end.filed else None
        outcome.report = report
        outcome.filed = TURN_END_TOOL if report is not None else None
        outcome.decision = _chain_decision(cycle, driver.attempted)
        if report is not None:
            self._last_report = report
        return outcome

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
        if self.run_control is not None:
            self.run_control.authoring_session = session
        try:
            return await self._drive_authoring_loop(session, tool_spec, human_handler)
        finally:
            if _run_ending(self.run_control) and self.run_control.authoring_session is session:
                pass  # the stop's cleanup resets it, after the sandboxes are killed (D8)
            else:
                await session.aclose()
                if self.run_control is not None and self.run_control.authoring_session is session:
                    self.run_control.authoring_session = None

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
    """The provider's coder as the channel reaches it: its live session, whether the ``coder``
    address is declared, the stage text. Only the analyst lead's ``ReadOnlyToolProvider`` can
    author (``_authoring_declared``, ``_no_session_text``); for any other provider the link has no
    session and declares nothing. The channel gets these as callables and holds no reference into
    the provider (Phase 3 step 1, B4; a unit definition's lead tool set owns this at step 6)."""
    from auto_research.guard.channel import CoderLink

    declared = getattr(tools, "_authoring_declared", None)
    no_session = getattr(tools, "_no_session_text", None)
    return CoderLink(
        session=lambda: getattr(tools, "authoring_session", None),
        declared=declared if callable(declared) else (lambda: False),
        **({"no_session_text": no_session} if callable(no_session) else {}),
    )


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
    )
    return Channel(seat, coder=_coder_link(tools), resumed=resumed, declared=declared)


@lru_cache(maxsize=1)
def _react_loop_cap() -> int:
    """Max tool iterations per agent ReAct loop (orchestration.yaml).

    Key: ``react_loop_cap``. Defaults to 12. The inner-loop backstop — distinct
    from ``debate_max_rounds`` (outer debate) and ``structured_retry_cap``.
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


@lru_cache(maxsize=1)
def _structured_retry_cap() -> int:
    """Max attempts for a structured ``_call`` before raising (orchestration.yaml).

    Key: ``structured_retry_cap``. Defaults to 2 in code, **4 in config since F5g**: one
    adapter-shape failure used to leave a single attempt for any genuine schema error. Slot 5 hit
    exactly that — attempt 1 was consumed by the dashscope `tool_choice` inversion raising on a
    working tool call, so the placeholder-digest error had one attempt and the run died. Mirrors
    ``tool_retry_cap`` for
    the tool-call loop — a small bound so a transient off-schema result doesn't
    end a run, while cap exhaustion still fails loudly.
    """
    return int(_orchestration_config().get("structured_retry_cap", 2))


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
    for cls in (ReviewerAgent, LibrarianIOAgent, AnalystWorkerAgent, AnalystLeadAgent)
}

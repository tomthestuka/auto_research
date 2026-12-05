"""The roles' additions to the harness loop, as hook implementations (Phase 3 step 1, A2).

Every rule here sat in the body of ``AgentRole._react_loop`` before A2 and keeps its behaviour; the
group-B items of step 1 move each into ``auto_research.guard`` or ``harness/context.py``:

- :class:`ContextTurn`, :class:`Segments` — the harness's context hooks (``harness.context``, B5)
  bound to the role: its view of each response (``last_response``) and the lead's coding-span cut
  (B14);
- ``Inbox``, ``CoderEvent`` — moved to ``auto_research.guard.channel`` (B4), re-exported here;
- ``SameBatchRefusal``, ``TerminalRequired``, ``TERMINAL_REQUIRED_NUDGE`` — moved to
  ``auto_research.guard.exit`` (B1), re-exported here;
- :class:`Receipts` — :class:`ReceiptLedger` on the role's store: the result receipt the
  tool-boundary guard (``guard.receipts``, B23) minted, on the call's result part and ledger line
  with its context and call id, and the produced and paper pins (B7, R2);
- :class:`OnResult` — the caller's ``on_result(call, outcome)``;
- :class:`RoleEnd` — the role's own state at the end: the filing record (``guard.exit.Filing``,
  B1), and the kept turn dropped after a failure;
- ``ParentNotice`` — moved to ``auto_research.guard.channel`` (B4), re-exported here.

:class:`RoleHost` names the loop's ledger lines ``<role>.<action>.<kind>`` and builds their
history parts (``agents.history``). The co-lead and the status monitor run the same list: each hook
is a no-op where its role has nothing for it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from auto_research.agents.compaction import context_host
from auto_research.agents.history import document_entries, figure_entries, new_turn_id
from auto_research.agents.react import ToolOutcome
from auto_research.harness.loop import (
    Hook,
    LoopContext,
    LoopEnd,
    Notices,
    Proceed,
    ToolRun,
)
from auto_research.harness import context
from auto_research.harness.tools import ToolSet
# Moved to the channel guard (B4); re-exported here for `role_hooks` and earlier callers.
from auto_research.guard.channel import (  # noqa: F401
    CoderEvent,
    Inbox,
    ParentNotice,
    coder_event,
)
from auto_research.models import ModelMessage, ModelResponse

# Moved to the exit guard (B1); re-exported here for `role_hooks` and earlier callers.
from auto_research.guard.exit import (  # noqa: E402, F401
    TERMINAL_REQUIRED_NUDGE,
    Filing,
    SameBatchRefusal,
    TerminalRequired,
)
from auto_research.guard.turn import TurnState  # noqa: E402

#: The grace notices every role reads: said once at budget exhaustion, then appended to every
#: tool result inside the window, so the countdown is unmissable.
NOTICES = Notices(
    grace_opened=(
        "You have run out of rounds. Summarise your work within {grace} rounds, using edit_report "
        "and then turn_end. Report what you actually have, including what is incomplete — an "
        "honest partial is a correct outcome. Work that is not filed this way is not recorded at "
        "all."
    ),
    grace_remaining="\n\n[{remaining} grace round(s) left — file with edit_report then turn_end.]",
)

#: Roles that are not units: they hold no seat, no door and no receipts, and run the bare loop
#: (:func:`role_hooks`). The status monitor answers in prose. The co-lead is a unit since row C1: its
#: calls go through its door (``units.colead``).
BARE_ROLES = frozenset({"status_monitor"})


# ── the turn's opening and its host ──────────────────────────────────────────────────────────


@dataclass
class OpenTurn:
    messages: list
    turn_id: str
    session: dict[str, Any]


async def open_turn(
    role: Any, *, seed_messages: Sequence[Any], share_messages: bool, images: Sequence[Any],
    action: str, turn_id: str | None, history_base: Mapping[str, Any] | None,
    task_receipt: str | None, session: dict[str, Any] | None, continuing: bool = False,
) -> OpenTurn:
    """The turn as the loop starts it: its conversation, its id, its session, opened in the ledger.
    ``continuing``: a turn the run stopped in, resumed in the same turn id (step 5 R2d): its
    conversation is the ledger's rebuild and its ``turn_start`` is on the ledger already."""
    # Before anything this turn records, so a ledger start never counts this turn's texts (C4).
    role._load_exchange()
    # Normally a copy: a caller's seed is its own. `share_messages` hands the loop the caller's
    # actual list, which lets the lead's chain driver drop a finished link's coding transcript
    # from the LIVE trajectory (A7).
    messages: list = seed_messages if share_messages else list(seed_messages)
    turn_id = turn_id or new_turn_id(getattr(role, "agent_key", None) or role.role)
    # The turn's task is its seed's last user message, fixed before a figures note can follow it
    # (B5b: a compaction keeps the task word for word, so it must find the task, not the note).
    seed_task = next((i for i in range(len(messages) - 1, -1, -1)
                      if isinstance(messages[i], ModelMessage) and messages[i].role == "user"), None)
    if session is not None and seed_task is not None:
        session.setdefault("task_index", seed_task)
    if images:
        # The turn's first-call figures sit in its task message, so every call of the turn sends
        # them at the same place: within a turn a conversation only grows at its end (B6).
        last = messages[-1] if messages else None
        if isinstance(last, ModelMessage) and last.role == "user":
            messages[-1] = last.model_copy(update={"figures": [*last.figures, *images]})
        else:
            messages.append(ModelMessage(
                role="user", content="The figures that come with this turn's task:",
                figures=list(images),
            ))
    if not continuing:
        await role._history_turn_start(
            action, turn_id, messages, base=history_base, task_receipt=task_receipt,
            place=turn_place(role, action, history_base),
        )
    # What a long turn's compaction needs (B6/B7): where its task is, the receipts its tools
    # produced, the last prompt size, and the calls since the last segment boundary. A resume
    # continues its kept turn's session (its task is NOT the last text it got).
    if session is None and seed_task is not None:
        session = {"task_index": seed_task}
    session = context.open_session(messages, session)  # task_index, prompt_tokens, since, sent_len
    session.setdefault("produced", [])
    session.setdefault("task_receipt", task_receipt)
    if history_base and history_base.get("compaction") and "compactions" not in session:
        # The seed is a turn-boundary compaction (B5b): this turn's first call writes its cache,
        # recorded as that compaction's cost.
        session["compactions"] = int(history_base["compaction"])
        session["cache_pending"] = int(history_base["compaction"])
    # Which terminal form this loop filed; `None` after the loop means it never filed one.
    role.last_filed_form = None
    return OpenTurn(messages, turn_id, session)


def turn_place(role: Any, action: str, history_base: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Where the turn opening now sits in the run (B5c), recorded on its turn start: the pass of
    its team and the debate round (read off the graph's rows in the ledger so far), the seat's own
    turn number, the turn a resume continues (which keeps that turn's place), the local time zone.
    ``None`` without a ledger to read."""
    from auto_research.agents.history import local_zone, turn_places

    monitor = getattr(role, "monitor", None)
    if monitor is None:
        return None
    actor = getattr(role, "agent_key", None) or role.role
    try:
        places, now = turn_places(monitor, actor, run_id=getattr(monitor, "run_id", None))
    except Exception:  # noqa: BLE001 — a ledger that does not read costs the tag, not the turn
        return None
    place: dict[str, Any] = dict(now)
    if action == "resume":
        kept = getattr(role, "_kept_turn", None) or {}
        through = (history_base or {}).get("through") or kept.get("turn_id")
        earlier = places.get(through) if through else None
        place = {k: earlier.get(k) for k in ("pass", "round", "seat_turn")} if earlier else {
            **now, "seat_turn": max(1, now["seat_turn"] - 1)}
        place["resume_of"] = through
    else:
        place["resume_of"] = None
    return {**place, **local_zone()}


def tool_set(provider: Any, *, free: frozenset[str], terminal: frozenset[str],
             channel: Any = None, validator: Any = None, turn: TurnState | None = None) -> ToolSet:
    """The provider as the loop's tool set, with its unit's report tool set composed in
    (``guard.report.compose``, B1; ``validator`` the unit's validator chain, C2) and, given a
    ``channel`` (``guard.channel.Channel``), the seat's quick channel beside it (B4; a resumed
    turn's set is the kept definitions). ``turn`` (``guard.turn.TurnState``) is the loop's turn,
    where an accepted ``turn_end`` is recorded, the same state :func:`role_hooks` gives the exit
    hooks. A terminal name the final set does not declare is a wiring fault of our own code, raised
    before any model call; a free name may be absent."""
    from auto_research.guard.report import compose

    tools = compose(provider, free=free, terminal=terminal, validator=validator, turn=turn)
    if channel is not None:
        tools = channel.tool_set(tools, provider=provider, free=free, terminal=terminal, turn=turn)
    missing = sorted(set(terminal) - set(tools.snapshot().names()))
    if missing:
        raise RuntimeError(
            f"the loop's terminal tool(s) {', '.join(missing)} are not declared by its provider"
        )
    return tools


class _Declared:
    """The definitions a model call was offered, read as a provider's (``_history_model``)."""

    def __init__(self, definitions: list[dict]) -> None:
        self._definitions = definitions

    def tool_definitions(self) -> list[dict]:
        return self._definitions


class RoleHost:
    """The loop's host for a role: ledger lines through ``AgentRole._record``, history parts
    through ``agents.history`` (figure handles from the role's receipt store)."""

    def __init__(self, role: Any, action: str, turn_id: str) -> None:
        self.role = role
        self.action = action
        self.turn_id = turn_id
        self.label = role.role
        self.agent = role.agent_key or role.role
        self._declared_sha: list[str | None] = [None]  # the tool set last recorded in this turn

    async def record(self, kind: str, *, level: int, summary: str,
                     data: Mapping[str, Any] | None = None) -> None:
        await self.role._record(f"{self.role.role}.{self.action}.{kind}", level=level,
                                summary=summary, data=data)

    def part(self, kind: str, **extra: Any) -> dict[str, Any]:
        if "figures" in extra:
            extra["figures"] = figure_entries(
                extra["figures"], self.role._history_store(),
                prefer=getattr(self.role, "agent_key", None),
            )
        if "documents" in extra:
            extra["documents"] = document_entries(extra["documents"])
        return self.role._history_part(kind, turn=self.turn_id, **extra)

    async def model_turn(self, response: ModelResponse, iteration: int, *, in_history: bool,
                         definitions: list[dict]) -> None:
        await self.role._history_model(
            self.action, self.turn_id, response, iteration, in_history=in_history,
            tools=_Declared(definitions), declared_sha=self._declared_sha,
        )


# ── the hooks ───────────────────────────────────────────────────────────────────────────────


# The context hooks are the harness's (`harness.context`, B5, B5b); these bind them to a role
# through `compaction.context_host`, which supplies the fork over the role's own model, what it
# restates (C4) and holds (C3), and its receipts.


class ContextTurn(context.ContextBookkeeping):
    """The role's view of each response (``last_response``), then the harness's context
    bookkeeping: provider context edits, the thinking strip, the session counters, the cache tokens
    of the call after a compaction."""

    def __init__(self, role: Any) -> None:
        super().__init__(context_host(role))
        self.role = role

    async def after_model(self, ctx: LoopContext, response: ModelResponse) -> None:
        self.role.last_response = response
        # The tools this call was offered: a fork outside the loop (the lead's link record)
        # declares the same ones, so its prefix is the cached one.
        self.role._last_definitions = ctx.tools.definitions()
        await super().after_model(ctx, response)


class Segments(context.ContextCompaction):
    """B14 (c): a coding link closed in the last tool round is cut now that its results are in
    (the holder's pending ``_segment_cut``, taken once). B5b: the harness's compaction, its facts read
    through ``provider``; while the provider drives a coding session (``guard.channel.coding_session``:
    its pipeline's open group) only a forced or a media-pressure compaction runs, and the holder's
    chain re-anchors on its record."""

    def __init__(self, role: Any, provider: Any) -> None:
        from auto_research.guard.channel import coding_session

        super().__init__(
            context_host(role, provider),
            cut=lambda: _take_segment_cut(role),
            busy=lambda: coding_session(provider) is not None,
            rebase=lambda messages, index: _rebase_chain(role, messages, index),
        )
        self.role = role
        self.provider = provider


def _rebase_chain(role: Any, messages: list, index: int) -> None:
    """A compaction ran while a coding link is open (user ruling 2026-11-20): the holder's chain
    (its coding pipeline's, ``units.pipeline.Chain``) re-anchors each open group's mark on the
    compaction record at ``index`` (the cut that closes the link keeps the record and replaces what
    follows it), and the link's conversation now starts after the record."""
    chain = getattr(getattr(role, "pipeline", None), "chain", None)
    if chain is not None and getattr(chain, "messages", None) is messages:
        chain.rebase(index)


def _take_segment_cut(role: Any) -> Any:
    """The role's pending coding-span cut, taken (cleared on the role), or ``None``."""
    segment_cut = getattr(role, "_segment_cut", None)
    if segment_cut is not None:
        role._segment_cut = None
    return segment_cut


# Moved to the tool-boundary guard (step 3 TS: the door writes the same record); re-exported here.
from auto_research.guard.receipts import (  # noqa: E402, F401
    call_record,
    grounds,
    paper_handle,
    result_receipt,
)


class ReceiptLedger(Hook):
    """``wrap_tool``: the call's record (``guard.receipts.call_record``, the B23 ledger sink): the
    text receipt the call minted for its output rides its result part and its ledger line; it and
    each paper the call opened are pinned for compaction (the session's ``produced``) with what each
    can ground; the call's context and the call id on its receipts go on its ledger line
    (``run.ledger``). ``store()`` is the unit's receipt store, read at each call. The tool server's
    door (``guard.server.Door``) writes the same record for a call it serves."""

    def __init__(self, store: Any) -> None:
        self.store = store

    async def wrap_tool(self, ctx: LoopContext, run: ToolRun, proceed: Proceed) -> ToolOutcome:
        outcome = await proceed(run)
        produced = ctx.session.setdefault("produced", [])
        record = call_record(self.store(), run.call.name, outcome, produced)
        produced.extend(record.pins)
        run.receipt = record.receipt
        run.history["result_receipt"] = record.receipt
        run.ledger.update(record.ledger)
        return outcome


class Receipts(ReceiptLedger):
    """:class:`ReceiptLedger` bound to the role's receipt store."""

    def __init__(self, role: Any) -> None:
        super().__init__(lambda: role._history_store())
        self.role = role


class OnResult(Hook):
    """The caller's ``on_result(call, outcome)`` (monitor/memory), after each call."""

    def __init__(self, on_result: Any) -> None:
        self.on_result = on_result

    async def wrap_tool(self, ctx: LoopContext, run: ToolRun, proceed: Proceed) -> ToolOutcome:
        outcome = await proceed(run)
        if self.on_result is not None:
            await self.on_result(run.call, outcome)
        return outcome


class RoleEnd(Filing):
    """The role's state at the loop's end: the filing record (``guard.exit.Filing``: the filed
    form its turn's ``guard.turn.TurnState`` accepted, whether an unfiled end left a draft, and on a
    failed end whether the guard had accepted), and after a failure, a kept turn a text could resume
    is dropped (E12)."""

    async def on_end(self, ctx: LoopContext, end: LoopEnd) -> Mapping[str, Any] | None:
        role = self.role
        if end.kind == "failed":
            # A text should reach the seat's next turn, never resume a stale conversation (E12).
            # A fresh turn's failure leaves the kept turn from an earlier round stale; a resume's
            # failure spoils the turn it resumed (the identity check keeps any other kept turn).
            # An answer to a job that failed leaves it as it was (row RC2).
            kept = getattr(role, "_kept_turn", None)
            if ctx.action == "job":
                pass
            elif ctx.action != "resume" or (kept is not None and kept.get("messages") is ctx.messages):
                role._kept_turn = None
        return await super().on_end(ctx, end)


def role_door(role: Any, tools: ToolSet, turn: TurnState, *, session: dict[str, Any],
              channel: Any = None, on_result: Any = None, ledger: Any = None,
              link_tags: Any = None, on_fault: Any = None) -> Any:
    """The unit turn's tool server (``guard.server.Door``, step 3 TS/DR3): the composed ``tools``
    behind the guard of ``turn``, the call's record into the role's receipt store, the seat's
    ``channel`` rules, the caller's ``on_result`` (outermost). ``ledger`` (a :class:`RoleHost`) is
    given only when the door writes the calls' lines itself (a runtime driven over its events);
    the ``auto_research`` loop writes its own (:func:`role_hooks` places ``DoorHook``). With a
    ``ledger``, the lead's link tags ride the door's lines: ``link_tags`` is the provider whose
    ``CoderEvent`` tags them (in the loop it sits outside the door)."""
    from auto_research.guard.server import Door

    wraps = [CoderEvent(link_tags)] if ledger is not None and link_tags is not None else []
    return Door(tools, turn, store=lambda: role._history_store(), channel=channel,
                wraps=[*wraps, OnResult(on_result)], ledger=ledger, session=session,
                on_fault=on_fault, gate=getattr(role, "stop_gate", None))


def role_hooks(
    role: Any, provider: Any, *, outcome: Any, require_terminal: bool, on_result: Any, turn: TurnState,
    door: Any = None,
) -> list[Hook]:
    """The hook list a role's loop runs, in order. A role in :data:`BARE_ROLES` (the co-lead, the
    status monitor) gets the context hooks — its view of each response and the segment boundary —
    and the caller's ``on_result``: no inbox (it holds no seat), no coder, no receipts; with
    ``require_terminal`` (the co-lead filing its verdict, RC3) the exit hooks too (the same-batch
    refusal, the terminal nudge, the filing record). ``turn`` (``guard.turn.TurnState``) is the loop's
    turn, the one its report tools record into (:func:`tool_set`): the exit hooks read it. A unit's
    calls are answered by its ``door`` (:func:`role_door`, through ``guard.server.DoorHook``, step 3
    DR3): the same-batch refusal, the call's record, the caller's ``on_result`` and the channel's
    rules are the door's; the loop writes the calls' lines."""
    if getattr(role, "role", None) in BARE_ROLES:
        if not require_terminal:
            return [ContextTurn(role), Segments(role, provider), OnResult(on_result)]
        # A bare actor that files its answer (the co-lead's verdict, RC3) leaves through turn_end
        # alone, under the exit rules every unit's turn holds (§2b).
        return [ContextTurn(role), Segments(role, provider), SameBatchRefusal(turn),
                OnResult(on_result), TerminalRequired(turn), Filing(role, provider, outcome, turn)]
    from auto_research.guard.server import DoorHook

    if door is None:
        raise RuntimeError("a unit's loop runs its calls through its door (loop_hooks.role_door)")
    inbox = Inbox(role, outcome)
    hooks: list[Hook] = [
        ContextTurn(role),
        Segments(role, provider),
        inbox,
        CoderEvent(provider),
        DoorHook(door),
    ]
    if require_terminal:
        hooks.append(TerminalRequired(turn))
    hooks += [RoleEnd(role, provider, outcome, turn), ParentNotice(role, turn)]
    return hooks


__all__ = [
    "BARE_ROLES", "NOTICES", "TERMINAL_REQUIRED_NUDGE", "RoleHost", "coder_event", "open_turn",
    "role_door", "role_hooks", "tool_set",
]

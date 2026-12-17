"""The quick channel (E12) as a guard: a seat's channel tools and its channel hooks (Phase 3 step 1, B4).

Composed beside the seat's own tool set, never wrapped around its provider:

- :class:`Channel` — the channel tool set (``message``, ``list_peers``, ``view_receipt``,
  ``wait_for_reply``) as harness ``Tool``s, read live; in a **resumed** turn the whole declared set
  is the one the finished turn ended with (a declared set never shrinks mid-conversation);
- :class:`ChannelGuard` — a ``wrap_tool`` hook acting by tool name: ``turn_end`` is held while a
  seat this one resumed is still in its turn, a resumed turn's ``turn_end`` is answered without
  running, the tools that would re-file (:data:`RESUME_CLOSED`) are answered without running in a
  resumed turn, and a ``wait_for_reply`` with no working coder is the channel's wait;
- :class:`Inbox`, :class:`CoderEvent` — what reaches the seat at a boundary (inject hooks);
- :class:`ParentNotice` — a harness fault is told to the unit's parent (§9.3.8).

The channel reaches the seat and its coder only through the narrow interfaces handed in at
construction (:class:`Seat`, :class:`CoderLink`), never through a role's or a provider's private
state. This module imports ``auto_research.agents`` only inside functions: ``agents.loop_hooks``
re-exports the hooks from here, so a top-level import would close a cycle.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from auto_research.harness.loop import (
    HarnessFault,
    harness_answer,
    Hook,
    Injection,
    LoopContext,
    LoopEnd,
    Proceed,
    ToolRun,
    safe_str,
)
from auto_research.guard.turn import TurnState
from auto_research.harness.tools import ToolOutcome, ToolSet

MESSAGE = "message"
LIST_PEERS = "list_peers"
VIEW_RECEIPT = "view_receipt"
WAIT_FOR_REPLY = "wait_for_reply"
TURN_END = "turn_end"
#: Start a child unit (step 5): declared beside the channel's tools to a seat holding a spawn right
#: (``Seat.spawn``, the run's ``units.spawn.SpawnRight``), run by :class:`ChannelGuard`, which reads
#: the call's id (recorded on the child's ``unit.spawn``; the child is the name its parent gave it).
SPAWN = "spawn"
#: Change a child's grant (row K6b): declared with ``spawn``, run by :class:`ChannelGuard`.
REGRANT_TOOL = "regrant"
#: Hand a child its next brief (row 6a N): declared with ``spawn``, run by :class:`ChannelGuard`.
REBRIEF_TOOL = "rebrief"
#: End a child and its subtree (row S2 of the subtree stop): declared with ``rebrief``, run by
#: :class:`ChannelGuard` with the call's id (``units.spawn.Spawner.stop``).
STOP_TOOL = "stop"
#: Ask another unit of the run a job (row RC2): declared beside the channel's tools to a seat holding
#: an ask right (``Seat.ask``, the run's ``units.spawn.AskRight``: every unit of a run), run by
#: :class:`ChannelGuard` with the call's id (a job is ``<asker>/<call id>``).
ASK = "ask"
#: The channel's own tools (``agents.react.CHANNEL_TOOLS``).
CHANNEL_NAMES = frozenset({MESSAGE, LIST_PEERS, VIEW_RECEIPT, WAIT_FOR_REPLY})
#: The channel tools that consume no loop budget.
FREE_NAMES = frozenset({WAIT_FOR_REPLY, LIST_PEERS})
#: Tools a resumed turn answers without running: the report is filed and final, and the cycle a
#: lead's authoring tools belonged to has ended. The names of ``edit_report``, ``write_report``,
#: ``author_chain``, ``submit_for_review`` and ``respond_to_review``
#: (``tests/test_guard_channel.py`` pins them to ``agents.react``'s constants).
RESUME_CLOSED = frozenset({
    "edit_report", "write_report", "author_chain", "submit_for_review", "respond_to_review",
})

#: ``author_chain``'s answer in a resumed turn (row K6, main's ruling B1): where authoring happens.
RESUMED_AUTHORING = ("author_chain runs in a fresh turn: a job sent to you with ask, or your next task, "
                     "opens one; reply with what you need.")

Call = Callable[[str, Mapping[str, Any]], Awaitable[ToolOutcome]]


@dataclass(frozen=True)
class Seat:
    """What the channel needs from the seat it serves, handed in by the seat.

    ``agent_key`` is the seat's channel address (``None`` for a seat built without one) and
    ``name`` the sender label (the address, else the role). ``router`` is the run's
    ``SeatRouter``, ``run_control`` the seat's inbox. ``pending()`` names the seats this one
    resumed that are still in their turn; ``note_human(direction, text)`` keeps a text to the human
    in the seat's exchange (C4); ``receipt_source()`` and ``reply_dir()`` are read at each send
    (where a message's attachments are scoped, where a human's files land); ``receipts`` is the
    store ``view_receipt`` opens when the router has none; ``model_label`` labels a model, and
    ``model()`` is the seat's model, read at each send.
    """

    agent_key: str | None
    name: str
    router: Any
    run_control: Any = None
    pending: Callable[[], list[str]] = lambda: []
    note_human: Callable[[str, str], None] | None = None
    receipt_source: Callable[[], str | None] = lambda: None
    reply_dir: Callable[[], Any] = lambda: None
    receipts: Any = None
    model_label: Callable[[Any], str | None] = lambda model: None
    model: Callable[[], Any] = lambda: None
    #: The seat's right to spawn (``units.spawn.SpawnRight``: ``children``, ``spawn``, ``table``,
    #: ``working``), or ``None``: no ``spawn`` is declared.
    spawn: Any = None
    #: The seat's right to ask a job (``units.spawn.AskRight``: ``ask``, ``peers``, ``waiting``,
    #: ``table``), or ``None``: no ``ask`` is declared.
    ask: Any = None
    #: The tools the seat's parent withdrew by a regrant, each by that parent (row K6b,
    #: ``units.unit.Unit.withdrawn``): a kept turn still declaring one answers it "withdrawn by <parent>".
    withdrawn: Callable[[], Mapping[str, str]] = lambda: {}


@dataclass(frozen=True)
class CoderLink:
    """A holder's coder as the channel reaches it, built from its coding pipeline
    (``units.pipeline.Pipeline.coder_link``, row K4).

    ``session()`` is the open group's coding session (``None`` between links; the earliest open when
    several are); ``declared()`` whether the ``coder`` address is declared (for the whole turn the
    pipeline is enabled in, never with the live session: a declared set that shrinks mid-conversation
    is the 2026-07-29 run-killer); ``no_session_text()`` why a text has no session to reach;
    ``sessions()`` every open group's session by its address (row K5: a text to a group's name reaches
    its coder, ``coder`` only while one group is open).
    """

    session: Callable[[], Any]
    declared: Callable[[], bool]
    no_session_text: Callable[[], str] = lambda: "No coding session is open."
    sessions: Callable[[], Mapping[str, Any]] = lambda: {}


class Channel:
    """One loop's quick channel for a seat: its tool set (:meth:`tool_set`) and its hook
    (:attr:`hook`). ``resumed`` marks a turn resumed by a text after the seat filed; ``declared``
    is the definition list the finished turn ended with, which a resumed turn declares exactly."""

    def __init__(
        self, seat: Seat, *, coder: CoderLink | None = None, resumed: bool = False,
        declared: list[dict] | None = None,
    ) -> None:
        self.seat = seat
        self.coder = coder
        self.resumed = resumed
        self.declared = declared
        self.hook = ChannelGuard(self)
        #: The guard's record of the loop's turn (``guard.turn.TurnState``), given with the tool set:
        #: a resumed turn's ``turn_end`` is accepted here (:class:`ChannelGuard`).
        self.turn: TurnState | None = None
        self._fallback: Call | None = None
        self._composed: ToolSet | None = None

    # ── the tool set ─────────────────────────────────────────────────────────────────────────

    def tool_set(
        self, base: ToolSet, *, provider: Any, free: frozenset[str] = frozenset(),
        terminal: frozenset[str] = frozenset(), turn: TurnState | None = None,
    ) -> ToolSet:
        """The seat's tool set with the channel beside ``base`` (the seat's own tools).

        A fresh turn: ``base`` then ``message``, ``list_peers``, ``view_receipt`` and, when
        ``base`` does not already declare one, ``wait_for_reply`` (each read live). A resumed
        turn: exactly :attr:`declared`, in its order, the channel's names run by the channel and
        every other name by ``base``'s tool of that name, else by ``provider.execute`` (a tool the
        provider no longer declares is still answered, as the finished turn declared it);
        ``free`` and ``terminal`` name the flagged tools there. ``turn`` (``guard.turn.TurnState``)
        is the loop's turn, where :class:`ChannelGuard` records a resumed turn's accepted
        ``turn_end``."""
        self.turn = turn
        self._fallback = provider.execute
        if self.declared is None:
            own = ToolSet.live(lambda: self._definitions(base), self._run, free=FREE_NAMES)
            composed = ToolSet.compose(base, own)
        else:
            declared = list(self.declared)

            async def route(name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
                if name in CHANNEL_NAMES:
                    return await self._run(name, arguments)
                tool = base.get(name)
                if tool is not None:
                    return await tool.execute(arguments)
                return await provider.execute(name, arguments)

            composed = ToolSet.live(lambda: list(declared), route, free=free | FREE_NAMES,
                                    terminal=terminal)
        self._composed = composed
        return composed

    def definitions(self) -> list[dict]:
        """The definitions the seat's composed set declares now (kept with a filed turn)."""
        if self._composed is None:
            raise RuntimeError("the channel's tool set was never composed")
        return self._composed.definitions()

    def _coder_declared(self) -> bool:
        return self.coder is not None and (self.coder.session() is not None or self.coder.declared())

    def _directory(self) -> list[str]:
        directory = self.seat.router.directory(self.seat.agent_key)
        return directory + (["coder"] if self._coder_declared() else [])

    def _definitions(self, base: ToolSet) -> list[dict]:
        from auto_research.agents.react import (
            list_peers_tool_def,
            message_tool_def,
            view_receipt_tool_def,
            wait_for_reply_tool_def,
        )

        spawn = self.seat.spawn is not None  # a description names child units only for a seat that spawns
        defs = [message_tool_def(self._directory()), list_peers_tool_def(spawn=spawn), view_receipt_tool_def()]
        if WAIT_FOR_REPLY not in base:
            defs.append(wait_for_reply_tool_def(spawn=spawn))
        if self.seat.spawn is not None:
            defs.extend(self.seat.spawn.tool_defs())  # spawn, regrant, rebrief, stop
        if self.seat.ask is not None:
            from auto_research.agents.react import ask_tool_def

            defs.append(ask_tool_def(self.seat.ask.peers(self._directory())))
        return defs

    def _coder_working(self) -> bool:
        session = self.coder.session() if self.coder is not None else None
        return not self.resumed and session is not None and hasattr(session, "wait_for_event")

    async def _run(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        if name == MESSAGE:
            return await self.message(arguments)
        if name == LIST_PEERS:
            return await self.list_peers(arguments)
        if name == VIEW_RECEIPT:
            return await self.view_receipt(arguments)
        if name in (SPAWN, ASK, REGRANT_TOOL, REBRIEF_TOOL, STOP_TOOL):  # every call passes ChannelGuard, with its call id
            return ToolOutcome(text=f"{name} was not run: it runs only as a call of your turn.", is_error=True)
        if self._coder_working() and self._fallback is not None:
            return await self._fallback(name, arguments)  # the coder is working: its wait
        return await self.wait_for_reply(arguments)

    # ── the channel's tools ─────────────────────────────────────────────────────────────────

    async def message(self, arguments: Mapping[str, Any]) -> ToolOutcome:
        """A text to a peer, the human, or (the lead) its coder."""
        seat = self.seat
        to = str(arguments.get("to") or "")
        if to == "coder" or (self.coder is not None and to in self.coder.sessions()):
            return await self._to_coder(arguments)
        text = str(arguments.get("text") or "")
        reply, is_error = await seat.router.send(
            seat.name, to, text,
            handles=[str(h) for h in (arguments.get("attachments") or [])],
            receipt_source=seat.receipt_source(),
            reply_dir=seat.reply_dir(),
            kind=str(arguments.get("kind") or "clarify_science"),
            model=seat.model_label(seat.model()) or "",
        )
        if not is_error and to == "human" and seat.note_human is not None:
            seat.note_human("to", text)
        return ToolOutcome(text=reply, is_error=is_error)

    async def _to_coder(self, arguments: Mapping[str, Any]) -> ToolOutcome:
        """The lead's text to its coder: the session's one send path, labelled with the sender."""
        from auto_research.agents.react import execute_coder_message

        if self.resumed or not self._coder_declared():
            return ToolOutcome(
                text="The coder is reachable only from your own authoring turn.", is_error=True
            )
        assert self.coder is not None
        open_ = self.coder.sessions()
        to = str(arguments.get("to") or "")
        named = str(arguments.get("coder") or "") if to == "coder" else to
        if named and named != "coder":
            session = open_.get(named)
            if session is None:
                return ToolOutcome(text=(f"No open coding session is named {named}. Open now: "
                                         + (", ".join(open_) or "none") + "."), is_error=True)
            to = named
        elif len(open_) > 1:
            return ToolOutcome(text=("Several coding sessions are open, each with its own coder; name "
                                     "the one the text is for as coder: " + ", ".join(open_) + "."),
                               is_error=True)
        else:
            session = self.coder.session()
        if session is None:
            return ToolOutcome(text=self.coder.no_session_text(), is_error=True)
        text = str(arguments.get("text") or "")
        outcome = await execute_coder_message(
            session, f"[Message from {self.seat.name}] {text}" if text.strip() else "",
            mid_turn=bool(arguments.get("mid_turn")),
        )
        await self.seat.router.record_message(
            self.seat.name, to, text, route="coder", is_error=outcome.is_error
        )
        return outcome

    async def list_peers(self, arguments: Mapping[str, Any]) -> ToolOutcome:
        """The directory with each peer's role, model and state, and the lead's coder in its own
        authoring turn (a resumed turn reaches no coder, so its listing names none)."""
        from auto_research.agents.react import execute_list_peers

        listed = execute_list_peers(self.seat.router, self.seat.agent_key, self.seat.model_label)
        if self.seat.spawn is not None:
            # The children table, kept by the run's spawn registry outside the conversation.
            listed = ToolOutcome(text=listed.text + "\n\n" + self.seat.spawn.table())
        if self.seat.ask is not None and self.seat.ask.open():
            listed = ToolOutcome(text=listed.text + "\n\n" + self.seat.ask.table())
        if self.resumed or not self._coder_declared():
            return listed
        assert self.coder is not None
        open_ = self.coder.sessions()
        if len(open_) > 1:
            return ToolOutcome(text=listed.text + "".join(
                f"\n- {name} — a coding agent writing the tool "
                f"{getattr(getattr(s, 'tool_spec', None), 'proposed_tool_name', '?')}; its session is "
                f"{getattr(s, 'drive_status', None) or 'open'}." for name, s in open_.items()))
        status = getattr(self.coder.session(), "drive_status", None)
        state = f"its session is {status}" if status else "no coding session is open yet"
        return ToolOutcome(text=listed.text + (
            f"\n- coder — the coding agent writing the tool you briefed; {state}."
        ))

    async def view_receipt(self, arguments: Mapping[str, Any]) -> ToolOutcome:
        """Open any receipt of the run (view is global)."""
        from auto_research.agents.react import execute_view_receipt

        router = self.seat.router
        store = router.store if router.store is not None else self.seat.receipts
        return await execute_view_receipt(store, arguments)

    async def wait_for_reply(self, arguments: Mapping[str, Any]) -> ToolOutcome:
        """Park until a text reaches the seat (the channel's wait, for a seat with no working coder)."""
        from auto_research.agents.react import execute_wait_for_reply

        seat = self.seat
        return await execute_wait_for_reply(
            seat.run_control, seat.agent_key, arguments,
            outstanding=lambda: seat.router.outstanding(seat.agent_key)
            + (list(seat.spawn.working()) if seat.spawn is not None else [])
            + (list(seat.ask.waiting()) if seat.ask is not None else []),
            spawn=seat.spawn is not None,
        )

    async def spawn(self, arguments: Mapping[str, Any], call_id: str) -> ToolOutcome:
        """Start a child unit of the seat's grant on a brief (step 5), holding the grant the seat sets
        for it within its own (CLAUDE.md §9.7 Grants; omitted: nothing): answered at once with its address, or
        with the run's refusal as an error."""
        definition = str(arguments.get("definition") or "")
        brief = str(arguments.get("brief") or "")
        model = arguments.get("model")
        return await self.seat.spawn.spawn(definition, str(arguments.get("name") or ""), brief, call=call_id,
                                           grant=arguments.get("grant"),
                                           model=None if model is None else str(model))

    async def ask(self, arguments: Mapping[str, Any], call_id: str) -> ToolOutcome:
        """Ask another unit of the run a job (row RC2): answered at once with the job's id, or with
        why it was not sent as an error."""
        return await self.seat.ask.ask(str(arguments.get("to") or ""), str(arguments.get("brief") or ""),
                                       call=call_id, peers=self._directory())


class ChannelGuard(Hook):
    """The channel's rules on the seat's other tools, by name, whoever declares them (the
    provider, the report tool set). A call the harness itself answers (an undeclared tool, garbled
    or undeclared arguments) passes to it untouched, so the harness's answer comes first, as it did
    when these rules sat inside the provider."""

    def __init__(self, channel: Channel) -> None:
        self.channel = channel

    async def wrap_tool(self, ctx: LoopContext, run: ToolRun, proceed: Proceed) -> ToolOutcome:
        if harness_answer(run) is not None:
            return await proceed(run)
        channel, name = self.channel, run.call.name
        by = channel.seat.withdrawn().get(name) if name in (SPAWN, REGRANT_TOOL, REBRIEF_TOOL, STOP_TOOL) else None
        if by is not None and channel.seat.spawn is None:
            # A kept turn still declares what a regrant withdrew (its declarations never shrink).
            return ToolOutcome(text=f"{name} was withdrawn by {by}; ask {by} if you need it", is_error=True)
        if name == SPAWN and channel.seat.spawn is not None:
            return await channel.spawn(run.arguments, run.call.id)
        if name == ASK and channel.seat.ask is not None:
            return await channel.ask(run.arguments, run.call.id)
        if name == REGRANT_TOOL and channel.seat.spawn is not None:
            return await channel.seat.spawn.regrant(str(run.arguments.get("child") or ""),
                                                    run.arguments.get("grant"))
        if name == REBRIEF_TOOL and channel.seat.spawn is not None:
            return await channel.seat.spawn.rebrief(str(run.arguments.get("child") or ""),
                                                    str(run.arguments.get("brief") or ""), call=run.call.id)
        if name == STOP_TOOL and channel.seat.spawn is not None:
            return await channel.seat.spawn.stop(str(run.arguments.get("child") or ""), call=run.call.id,
                                                 confirm=str(run.arguments.get("confirm")).lower() == "true")
        if name == WAIT_FOR_REPLY and not channel._coder_working():
            return await channel.wait_for_reply(run.arguments)
        if name == TURN_END:
            pending = channel.seat.pending()
            if pending:
                return ToolOutcome(
                    text=(
                        f"turn_end was not accepted yet: {', '.join(pending)} is still working on "
                        "your message. Call wait_for_reply, then turn_end once it has ended."
                    ),
                    is_error=True,
                )
            if channel.resumed:
                # Accepted here, the report filed earlier standing: recorded in the turn's state,
                # which the exit rules read (guard.exit).
                if channel.turn is not None:
                    channel.turn.accept(name, run.arguments)
                return ToolOutcome(text="Turn ended. Your filed report stands as filed.")
        if channel.resumed and name == "author_chain":
            # A message is for conversation, a job is for work (main's ruling B1, row K6): a resumed
            # turn's turn_end runs no checks, so a holder authors in a fresh turn.
            return ToolOutcome(text=RESUMED_AUTHORING, is_error=True)
        if channel.resumed and name in RESUME_CLOSED:
            return ToolOutcome(
                text=(
                    f"{name} is closed in this turn: your report is filed and final, and this turn "
                    "is for reading and answering messages. Answer with message, then call "
                    "turn_end."
                ),
                is_error=True,
            )
        return await proceed(run)


# ── what reaches the seat at a boundary ───────────────────────────────────────────────────────


def spawned_parent(seat: Any) -> str | None:
    """Where ``seat``'s own failures go when it has a parent unit: its parent (its pointer, set by the
    run's spawn registry for every unit under the root, a starting seat's included: step 6a row S);
    ``None`` for the root. The one rule of a failure's scope (user ruling 2026-11-23): a unit's crash or
    exhausted turn is its recorded failure told to its parent; the root's follows the run's rules (an
    exhausted resumed turn ends the run, D6)."""
    parent = getattr(seat, "parent_instance", None)
    return parent if isinstance(parent, str) and parent else None


def _parent_of(seat: Any) -> str | None:
    """The key of the unit ``seat`` reports to: its parent (its pointer, :func:`spawned_parent`), or the
    human for the root (step 6a row S: one parent rule, the topology's tree)."""
    from auto_research.hitl.router import HUMAN

    return spawned_parent(seat) or HUMAN


def coding_sessions(tools: Any) -> dict[str, Any]:
    """Every coding session a turn's source ``tools`` drives now, by address: its coding pipeline's
    open groups' (row K5), else the one fixed session it drives as ``coder``, else none."""
    pipeline = getattr(tools, "pipeline", None)
    if pipeline is not None:
        return dict(pipeline.sessions())
    fixed = getattr(tools, "authoring_session", None)
    return {"coder": fixed} if fixed is not None else {}


def coding_session(tools: Any) -> Any:
    """The coding session a turn's source ``tools`` drives now: its coding pipeline's open group's
    (``tools.pipeline``, row K4), else the one fixed session it drives (``drive_authoring``), else
    ``None``."""
    pipeline = getattr(tools, "pipeline", None)
    if pipeline is not None:
        return pipeline.session()
    return getattr(tools, "authoring_session", None)


def coder_event(tools: Any) -> str | None:
    """A one-line notice that the background coder stopped, or ``None`` while it works (B4).

    Read from the provider's live session rather than pushed by it, because the loop is the only
    place that knows when a turn boundary is safe. The narration itself is left for
    ``wait_for_reply`` (which returns it at once when it is unread) — a notice is a nudge to look,
    not the looking. A lead parked in ``wait_for_reply`` consumes the narration itself, so this
    fires only for a lead busy elsewhere.
    """
    session = next((s for s in coding_sessions(tools).values()
                    if getattr(s, "drive_status", None) == "stopped" and s.has_unread_result()), None)
    if session is None:
        return None  # none stopped with news (already reported, or still working)
    name = getattr(getattr(session, "tool_spec", None), "proposed_tool_name", "the tool")
    sessions = coding_sessions(tools)
    # Several coders open (row K5): the notice names the one that stopped by its address.
    where = next((f" (address {a})" for a, s in sessions.items() if s is session), "") if len(sessions) > 1 else ""
    if session.drive_failed:
        return (
            f"[coder] the session on '{name}'{where} FAILED and is not usable. Call wait_for_reply for "
            "the fault, then write your report and say what happened."
        )
    return (
        f"[coder] the coder working on '{name}'{where} has stopped. Call wait_for_reply to read what "
        "it did (it returns at once), then inspect the tree or submit_for_review."
    )


#: The ledger summary of a human text a seat is shown, by inbox kind (the loop's default otherwise).
_HUMAN_SUMMARY = {"steer": "{label} received a human steer", "announcement": "{label} received a human announcement"}


class Inbox(Hook):
    """Every text the seat receives — a human steer or reply, another seat's message, the coder's
    question, a runtime notice — arrives through its inbox (E12), drained at each boundary and
    after each call (a text never waits behind a whole batch, 2026-07-29). A text shown is kept in
    the exchange when the human sent it (C4); one never shown goes back to the inbox as it arrived
    when the turn ends (D1, D5), and a turn that filed wakes the seat for it. Each text shown is
    recorded on the ledger (``RunControl.shown``), so a resumed run's pending inbox is put − shown."""

    def __init__(self, role: Any, outcome: Any) -> None:
        self.role = role
        self.outcome = outcome
        self._requeued: list[tuple[str, str]] = []

    async def inject(self, ctx: LoopContext, *, boundary: bool) -> Sequence[Injection]:
        control = self.role.run_control
        if control is None:
            return ()
        label, attached = self.role.role, []
        return [self._injection(entry, label, attached) for entry in control.drain_inbox(self.role.agent_key)]

    def _injection(self, entry: Any, label: str, attached: list) -> Injection:
        """``entry`` as the model is shown it: its text, and the figures it shows (a child's report's)
        attached as images, each once per session within the image budget (``Unit.attach_figures``,
        R7); a figure left out is named by its receipt handle under the text."""
        text, figures = entry.render(), []
        attach = getattr(self.role, "attach_figures", None)
        if entry.figures and attach is not None:
            figures, named = attach(entry.figures, also=attached)
            attached.extend(f.sha256 for f in figures)
            if named:
                text += ("\n\nFigures past this turn's image budget, not attached; view_receipt(handle) "
                         "shows each:\n" + "\n".join(f"- {f['handle']} {f.get('caption') or ''}".rstrip()
                                                      for f in named))
        return Injection(entry.kind, text, item=entry, figures=figures,
                         summary=_HUMAN_SUMMARY.get(entry.kind, "").format(label=label) or None)

    def delivered(self, ctx: LoopContext, items: Sequence[Injection]) -> None:
        # Recorded shown first (``inbox.shown``, step 5 R2c), after the conversation's part: a fault
        # noting a text leaves it shown, as the conversation holds it.
        control = self.role.run_control
        if control is not None:
            control.shown(self.role.agent_key, [item.item for item in items], turn=ctx.turn_id)
        carry = getattr(self.role, "carry_figures", None)
        for item in items:
            self.role._note_inbox(item.item)
            if item.figures and carry is not None:
                carry(item.figures)  # carried once shown (review S2 3)

    def requeue(self, ctx: LoopContext, items: Sequence[Injection]) -> int:
        for item in items:
            if item.in_conversation:
                # Shown, unanswered, kept in the runtime's conversation (E13): its next delivery
                # points to it (``InboxEntry.render``).
                item.item.in_conversation = True
            if item.shown or item.in_conversation:
                # Shown already: the seat's exchange with the human holds it (C4), noted once.
                item.item.noted = True
        # The drained objects themselves go back (``RunControl.requeue``), in arrival order, so a
        # later turn renders each once; ``(sender, kind)`` per entry decides whether the idle seat is
        # woken (``SeatRouter.wake``).
        control, key = self.role.run_control, self.role.agent_key
        entries = [item.item for item in items]
        if control is None or not key:
            self._requeued = []
            return 0
        control.requeue(key, entries)
        self._requeued = [(entry.sender, entry.kind) for entry in entries]
        return len(self._requeued)

    async def on_end(self, ctx: LoopContext, end: LoopEnd) -> None:
        if end.kind == "filed" and self.outcome is not None:
            self.outcome.requeued_from = list(self._requeued)


class CoderEvent(Hook):
    """B4: the coder runs beside the loop, so when it stops the lead is told at the next boundary,
    through the same queue and hold rule as a steer. A resumed turn reaches no coder, so it is told
    nothing (ruling 2026-11-19)."""

    def __init__(self, provider: Any) -> None:
        self.provider = provider

    async def inject(self, ctx: LoopContext, *, boundary: bool) -> Sequence[Injection]:
        note = coder_event(self.provider) if boundary and ctx.action != "resume" else None
        return [Injection("coder_event", note)] if note is not None else ()

    async def wrap_tool(self, ctx: LoopContext, run: ToolRun, proceed: Proceed) -> ToolOutcome:
        """B5c: the lead's call that drives its coding link — the chain's calls, a text to the
        coder, a wait while a link is open — names that link on its ``tool_result`` line (its
        number and brief id): the link open before the call, else the one the call opened."""
        name, args = run.call.name, run.call.arguments or {}
        address = args.get("coder") or (args.get("to") if name == MESSAGE else None)
        before = link_tags(self.provider, address)
        outcome = await proceed(run)
        driving = (name in LINK_CALLS
                   or (name == MESSAGE and (args.get("to") == "coder"
                                            or args.get("to") in coding_sessions(self.provider)))
                   or (name == WAIT_FOR_REPLY and before))
        tags = (before or link_tags(self.provider, address)) if driving else None
        if tags:
            run.ledger.update(tags)
        return outcome


#: The lead's calls that drive its coding chain (B5c: named with their link on the ledger).
LINK_CALLS = frozenset({"author_chain", "submit_for_review", "respond_to_review"})


def link_tags(provider: Any, address: Any = None) -> dict[str, Any]:
    """The open coding link's tags (``link``, ``brief_id``): the one ``address`` names (a group's
    name), else the earliest open; ``{}`` with no link open."""
    named = coding_sessions(provider).get(address) if isinstance(address, str) else None
    session = named if named is not None else coding_session(provider)
    tags = getattr(session, "link_tags", None) if session is not None else None
    return {k: v for k, v in tags.items() if v is not None} if isinstance(tags, dict) else {}


class ParentNotice(Hook):
    """A harness fault kills the unit with a message to its parent (§9.3.8, ruling 2026-11-18):
    the parent seat's inbox gets a notice from the unit; a reviewer's parent, the human, gets it
    on the human channel. A resumed turn's notice says the report the unit filed earlier stands.

    Whether the turn's ``turn_end`` was accepted is read from the guard's ``turn``
    (``guard.turn.TurnState``, step 3 DR2), so a fault raised on the way out of an accepted call
    and a turn run by the driver (no loop sets ``ctx.terminal_call`` there) say so; without a
    ``turn`` (a bare caller) the loop's ``ctx.terminal_call`` is read."""

    def __init__(self, role: Any, turn: Any = None) -> None:
        self.role = role
        self.turn = turn

    async def on_end(self, ctx: LoopContext, end: LoopEnd) -> Mapping[str, Any] | None:
        fault = end.error
        if end.kind != "failed" or not isinstance(fault, HarnessFault):
            return None
        parent = _parent_of(self.role)
        if parent is None or ctx.action == "job" or (
                spawned_parent(self.role) is not None and ctx.action != "resume"):
            # None, a spawned unit's fresh turn (its spawner tells its parent once, its report), or a
            # turn answering a job (the run's registry tells the unit that asked, row RC2).
            return None
        unit = fault.agent
        cause = (f"({type(fault.cause).__name__} while running {fault.tool or 'the loop'}: "
                 f"{safe_str(fault.cause)[:300]})")
        if ctx.action == "resume":
            text = (
                f"{unit}'s resumed turn ended on a fault in the runtime's own code {cause}. "
                f"The report {unit} filed in its earlier turn stands as filed; this resumed turn "
                "added nothing to it."
            )
        elif (accepted := (self.turn.accepted if self.turn is not None
                            else ctx.terminal_call)) is not None:
            # Its turn_end was accepted, then the fault ended the turn: the report goes with the
            # failed turn (the caller discards it, as it discards every failed turn's work).
            text = (
                f"{unit}'s turn ended on a fault in the runtime's own code {cause} after its "
                f"{accepted[0]} had been accepted. The report is discarded with the "
                f"failed turn; weigh {unit}'s work as missing."
            )
        else:
            text = (
                f"{unit}'s turn ended on a fault in the runtime's own code {cause}. "
                f"{unit} filed nothing this turn; weigh its work as missing."
            )
        told, noticed = await _notice(self.role, parent, unit, text)
        fault.told = parent if told else None
        fault.noticed = parent if noticed else None  # on the record: later readers send no second notice (row T4)
        return {"parent": parent, "parent_told": told}


async def _notice(role: Any, parent: str, unit: str, text: str) -> tuple[bool, bool]:
    """Send ``text`` to ``parent``: ``(told, noticed)``. ``told``: a person or a seat reads it (a channel posted
    it, or the parent's inbox took it); ``noticed``: the notice is on the record, told or not (a human edge
    whose channel posts nothing records it for the UI: noticed, nobody told; ruling 5, row T4)."""
    from auto_research.hitl.router import HUMAN

    if parent == HUMAN:
        router = getattr(role, "channel", None)
        handler = getattr(router, "human_handler", None)
        notify = getattr(handler, "notify", None)
        if notify is None:
            return False, False
        try:
            result = notify(text)
            if hasattr(result, "__await__"):
                await result
        except Exception:  # noqa: BLE001 — the fault is the news; a failed notice is recorded as untold
            return False, False
        from auto_research.hitl.edge import channel_notify

        return channel_notify(handler) is not None, True  # a line only the UI shows tells nobody (ruling 5)
    # A notice reaches a seat on the run's channel only (as `SeatRouter._resume` checks), so
    # `parent_told` is true only when the parent's inbox is one a turn of it reads.
    router = getattr(role, "channel", None)
    control = getattr(role, "run_control", None)
    if router is None or control is None or parent not in router.directory(unit):
        return False, False
    control.add_steer(parent, text, sender=unit, kind="notice")
    return True, True


def _interrupted_spawn(call: Any, rows: Sequence[Mapping[str, Any]]) -> str | None:
    """A ``spawn`` the run stopped during (ruling Q8, 2026-11-23), answered with what was done, read
    from the ledger (``guard.server.answer_interrupted``): the child its call opened (the last
    ``unit.spawn`` of this parent naming the call's segment, ``units.spawn.call_segment``, recorded
    after the call started), or none."""
    from auto_research.units.spawn import call_segment

    segment = call_segment(call.call_id)
    opened = [(row.get("data") or {}).get("instance") for row in rows
              if row.get("event") == "unit.spawn" and (row.get("data") or {}).get("parent") == call.instance
              and str((row.get("data") or {}).get("call") or "") == segment
              and (call.sequence is None or (row.get("sequence") or 0) > call.sequence)]
    if opened:
        return (f"spawn was interrupted when the run stopped at {call.stopped_at}; child {opened[-1]} is "
                "up and working on your brief.")
    return (f"spawn was interrupted when the run stopped at {call.stopped_at}; no child was created. "
            "Call spawn again if you still need it.")


def _interrupted_regrant(call: Any, rows: Sequence[Mapping[str, Any]]) -> str | None:
    """A ``regrant`` the run stopped during (row K6b, as ruling Q8 for ``spawn``), answered with what was
    done, read from the ledger: the ``unit.regrant`` of the call's child by this parent recorded after
    the call started, or none."""
    from auto_research.schemas.unit import Grant
    from auto_research.units.spawn import _grant_text

    child = str((call.arguments or {}).get("child") or "")
    done = [row for row in rows if row.get("event") == "unit.regrant"
            and (row.get("data") or {}).get("parent") == call.instance
            and (row.get("data") or {}).get("instance") == child
            and (call.sequence is None or (row.get("sequence") or 0) > call.sequence)]
    if done:
        grant = Grant.model_validate(done[-1]["data"].get("grant") or {})
        return (f"regrant was interrupted when the run stopped at {call.stopped_at}; {child}'s grant was "
                f"changed to {_grant_text(grant)}; it applies from its next turn's start.")
    return (f"regrant was interrupted when the run stopped at {call.stopped_at}; {child}'s grant was not "
            "changed. Call regrant again if you still need it.")


def _interrupted_rebrief(call: Any, rows: Sequence[Mapping[str, Any]]) -> str | None:
    """A ``rebrief`` the run stopped during (row 6a N, as ruling Q8 for ``spawn``), answered with what was
    done, read from the ledger: the ``spawn.task`` its call recorded for the child (this parent, the
    call's segment, after the call started), or none."""
    from auto_research.units.spawn import call_segment

    segment = call_segment(call.call_id)
    child = str((call.arguments or {}).get("child") or "")
    handed = [row.get("data") or {} for row in rows
              if row.get("event") == "spawn.task" and (row.get("data") or {}).get("parent") == call.instance
              and str((row.get("data") or {}).get("call") or "") == segment
              and (call.sequence is None or (row.get("sequence") or 0) > call.sequence)]
    if handed:
        return (f"rebrief was interrupted when the run stopped at {call.stopped_at}; {handed[-1].get('instance')} "
                f"took your brief {handed[-1].get('key')}, and its report arrives in your inbox.")
    return (f"rebrief was interrupted when the run stopped at {call.stopped_at}; {child or 'the child'} was not "
            "handed the brief. Call rebrief again if you still need it.")


def _interrupted_stop(call: Any, rows: Sequence[Mapping[str, Any]]) -> str | None:
    """A ``stop`` the run stopped during (row S2, as ruling Q8 for ``spawn``), answered with what was done,
    read from the ledger lines its call recorded (this parent, the call's segment, after the call started):
    the subtree's ``unit.stop`` lines (stopped; its cleanup finished by ``stop.end``, else at the restart),
    a ``stop.warned`` (nothing stopped, the work listed), a ``stop.refused`` (its refusal), or none."""
    from auto_research.units.run import UNIT_STOP
    from auto_research.units.spawn import STOP_END, STOP_REFUSED, STOP_WARNED, call_segment

    segment = call_segment(call.call_id)
    child = str((call.arguments or {}).get("child") or "")

    def mine(event: str, who: str) -> list[Mapping[str, Any]]:
        return [row.get("data") or {} for row in rows if row.get("event") == event
                and (row.get("data") or {}).get(who) == call.instance
                and str((row.get("data") or {}).get("call") or "") == segment
                and (call.sequence is None or (row.get("sequence") or 0) > call.sequence)]

    head = f"stop was interrupted when the run stopped at {call.stopped_at}; "
    stopped = mine(UNIT_STOP, "by")
    if stopped:
        named = str(stopped[-1].get("child") or child)
        units = ", ".join(str(d.get("instance")) for d in stopped)
        ended = mine(STOP_END, "parent")
        failed = [f"{step[0]} ({step[2]})" if len(step) > 2 and step[2] else str(step[0])
                  for step in (ended[-1].get("steps") or [] if ended else []) if len(step) > 1 and not step[1]]
        # A ``stop.end`` the resume wrote (``Spawner.complete_stops``, ``resumed``, row S5): finished there.
        cleanup = ("its cleanup finished at the restart" if not ended or ended[-1].get("resumed")
                   else "its cleanup finished before the run stopped" + (
                       f", these steps undone: {'; '.join(failed)}" if failed else ""))
        return (head + f"{named} and its subtree ({units}) were stopped, and {cleanup}. What they reported to "
                "you stays citable; list_peers shows your children now.")
    warned = mine(STOP_WARNED, "parent")
    if warned:
        listed = ";\n".join(f"- {line}" for line in warned[-1].get("open") or ())
        return (head + f"nothing was stopped: {child}'s subtree held open work:\n{listed}.\nTo stop it, call "
                f"stop(child=\"{child}\") to read its work as it stands now, then stop(child=\"{child}\", "
                "confirm=true).")
    refused = mine(STOP_REFUSED, "parent")
    if refused:
        return head + f"it was refused: {refused[-1].get('error')}"  # the error names its rule
    return head + f"{child or 'the child'} was not stopped. Call stop again if you still need it."


def _interrupted_ask(call: Any, rows: Sequence[Mapping[str, Any]]) -> str | None:
    """An ``ask`` the run stopped during (row RC2, as ruling Q8 for ``spawn``), answered with what was
    done, read from the ledger: the job its call sent (the last ``job.task`` of this asker naming the
    call's segment, ``units.spawn.call_segment``, or that segment made unique with ``-<n>``), or none."""
    from auto_research.units.spawn import call_segment

    segment = call_segment(call.call_id)

    def names_call(value: Any) -> bool:
        value = str(value or "")
        return value == segment or (value.startswith(f"{segment}-") and value[len(segment) + 1:].isdigit())

    sent = [row.get("data") or {} for row in rows
            if row.get("event") == "job.task" and (row.get("data") or {}).get("from") == call.instance
            and names_call((row.get("data") or {}).get("call"))]
    if sent:
        return (f"ask was interrupted when the run stopped at {call.stopped_at}; job {sent[-1].get('job')} was "
                f"sent to {sent[-1].get('to')}, and its answer arrives in your inbox.")
    return (f"ask was interrupted when the run stopped at {call.stopped_at}; no job was sent. Call ask "
            "again if you still need it.")


def _register_interrupted_answer() -> None:
    from auto_research.guard.server import answer_interrupted

    answer_interrupted(SPAWN, _interrupted_spawn)
    answer_interrupted(ASK, _interrupted_ask)
    answer_interrupted(REGRANT_TOOL, _interrupted_regrant)
    answer_interrupted(REBRIEF_TOOL, _interrupted_rebrief)
    answer_interrupted(STOP_TOOL, _interrupted_stop)


_register_interrupted_answer()


__all__ = [
    "ASK", "CHANNEL_NAMES", "SPAWN", "Channel", "ChannelGuard", "CoderEvent", "CoderLink", "FREE_NAMES", "Inbox",
    "ParentNotice", "REBRIEF_TOOL", "REGRANT_TOOL", "RESUMED_AUTHORING", "RESUME_CLOSED", "STOP_TOOL", "Seat", "coder_event", "coding_session",
]

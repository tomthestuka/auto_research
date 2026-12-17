"""Run-wide control shared by the graph, the agents, and the HITL command channel (§12).

One object, built at run setup and threaded everywhere. The HITL slash-commands
(`/steer`, `/stop` over Telegram/Slack — see :mod:`auto_research.hitl.commands`) **write** to it.

**Steer is cooperative; stop is not.** A steer is queued and delivered at the target role's next
ReAct turn — it is a message, and a message can wait. A **stop is an interrupt**: it is what
Ctrl-C would be if the run had a terminal to press it in, so it cancels the run task outright
(:meth:`RunControl.interrupt`) rather than asking the pipeline to wind itself down. The
cooperative wind-down this module used to drive was removed 2026-07-31: it did not stop a run,
it only stopped it *using tools* — every role still made its terminal write-up call and the
pipeline walked every remaining stage (measured: ~14 further model calls, several replaying a
100k-token trajectory), and worse, truncating the workers' evidence made the lead judge the
debate unconverged and order fresh revision rounds. Stopping manufactured work.

Everything runs in a single event loop (the connector callbacks are asyncio tasks in the same
loop as the graph, executed during the graph's ``await`` points — which is *why* commands are
processed "anytime"), so no locks are needed.

This is a leaf module (stdlib only) so agents, graph, and hitl can all import it without cycles.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4


async def _fire(aborter: "Callable[[], Awaitable[bool]]") -> int:
    """Run one aborter, reporting whether it cancelled live work. Never raises: a stop must not
    be defeated by the failure of the thing it is trying to stop."""
    try:
        return 1 if await aborter() else 0
    except Exception:  # noqa: BLE001
        return 0


# The answer a blocked HITL wait returns when `/stop` fires, so a role awaiting `ask_human` wakes
# instead of sitting on a future the cancellation would have to tear down underneath it.
STOP_SENTINEL = "[run stopped by human]"


class UserInterruptionError(RuntimeError):
    """A human stopped the run: `/stop`, or SIGINT/SIGTERM on a process we own.

    Raised by ``run_research`` in place of the ``CancelledError`` that carried the interrupt, so a
    notebook cell reads "a human stopped this" rather than a bare cancellation an ipykernel may
    swallow. It is **not** an analysis outcome: there is no report, and none was composed — the
    run was cut off, and its record is whatever it had already written to disk (named in
    ``artifacts`` so the raising side does not have to go looking).

    ``resume=True`` continues from the last completed graph node, so an interruption is a pause
    rather than a loss (the interrupted node re-runs from its start).
    """

    def __init__(
        self,
        reason: str = "",
        *,
        by: str = "human",
        where: str = "",
        artifacts: dict[str, str] | None = None,
    ) -> None:
        self.reason = reason
        self.by = by
        self.where = where
        self.artifacts = dict(artifacts or {})
        detail = f" while {where}" if where else ""
        because = f": {reason}" if reason else ""
        listed = "".join(f"\n  {k}: {v}" for k, v in self.artifacts.items())
        super().__init__(
            f"run interrupted by {by}{detail}{because}. No report was composed. "
            f"Resume with resume=True to continue from the last completed node."
            f"{listed}"
        )


#: The inbox kind of the human's announcement to the whole team (user ruling 2026-12-17,
#: ``hitl.commands.announce_command``): one put per live unit, delivered and woken like a steer.
ANNOUNCEMENT = "announcement"

#: Inbox kinds a seat is resumed to read (D5): a seat's message, the human's reply, a human steer or
#: announcement,
#: a child unit's filed report or recorded failure (``report``, step 5, put only by the runtime's spawn
#: registry, ``units.spawn``), the answer to a job the seat asked (``answer``, row RC2, put only by the
#: same registry), an alert (``alert``: a runtime notice that wakes, row 6a A: a child refused a spawn or
#: re-brief by its restart intensity, put only by the same registry). A notice waits for the seat's next
#: turn; a coder's text belongs to the authoring turn.
WAKING_KINDS = frozenset({"message", "reply", "steer", ANNOUNCEMENT, "report", "answer", "alert"})

#: The inbox's ledger events (step 5 R2c; design R1 §1, the channel's row), team ``channel``, actor
#: the recipient: every text put in an inbox (``{to, msg_id, from, kind, text, handles, noted}``, with
#: ``segments`` for a text the runtime drew boxes in (``InboxEntry.segments``),
#: ``requeued`` when a text shown is handed back unread), every batch shown to its seat
#: (``{to, msg_ids, turn}``, written once the conversation's ``user`` part is recorded) and every
#: batch cleared unshown (``{to, msg_ids, reason}``). A seat's pending inbox is put − shown − cleared
#: (:func:`inbox_state`).
INBOX_PUT = "inbox.put"
INBOX_SHOWN = "inbox.shown"
INBOX_CLEARED = "inbox.cleared"


class InboxEntry:
    """One text waiting for a seat: who sent it, what it says, and the receipt handles it names.

    The same queue carries a human ``/steer``, a human's reply to a seat's ``message``, and a text
    from another seat (E12). A text is informal: it is never a receipt, and the handles it names
    are listed for the recipient to open, never admitted to its citable scope.
    """

    __slots__ = ("sender", "text", "handles", "kind", "in_conversation", "noted", "conversation", "msg_id",
                 "figures", "segments")

    def __init__(
        self, sender: str, text: str, handles: tuple[str, ...] = (), kind: str = "message",
        in_conversation: bool = False, noted: bool = False, msg_id: str | None = None,
        figures: tuple[Any, ...] = (), segments: tuple[Mapping[str, Any], ...] = (),
    ) -> None:
        self.sender = sender
        self.text = text
        # The text as recorded segments where the runtime drew boxes in it (a child's report, a job's
        # answer: ``agents.roles._reader_segments``), printing back to ``text``; recorded with the put
        # for the run's view (step 6b, main's ruling 1). Empty for a text with none drawn.
        self.segments = tuple(segments)
        self.handles = tuple(handles)
        # The figures the text shows (``FigureRef``: a child's report's placed figures, step 6a row S),
        # attached as images where it is shown, within the seat's image budget (``guard.channel.Inbox``).
        self.figures = tuple(figures)
        # Shown already, kept unanswered in the seat's conversation by an agent runtime (E13,
        # ``harness.driven``): its next delivery points to it rather than repeating it.
        self.in_conversation = in_conversation
        # Shown to the seat already, so its exchange with the human holds it (C4): not noted again.
        self.noted = noted or in_conversation
        # The agent runtime session holding it (an opaque id its driver stamps): the pointer holds
        # only there; the driver makes it a full text again when that session closes.
        self.conversation: str | None = None
        # "steer" (a human /steer), "announcement" (the human's word to the whole team, one put per
        # unit), "reply" (the human answering a seat's message), "message"
        # (a seat's text), "notice" (the runtime: a resumed seat ended its turn, a reply timed out),
        # "report" (a child unit's filed report or recorded failure; its handles are the receipts the
        # report cites, which its parent may cite once shown it), "brief" (a brief a child unit filed
        # with its report, CLAUDE.md §9.8: its document; it grounds nothing), "answer" (the answer to a
        # job the seat asked, or why none came, row RC2; its handles are the receipts the answer cites,
        # which the asker may cite once shown it), "alert" (the runtime: a notice that wakes the seat,
        # rendered as a notice, row 6a A).
        self.kind = kind
        # The put's id on the ledger (``inbox.put``): deterministic where the runtime re-issues the
        # put (``report/<child>/<key>``, ``unanswered/<query id>``), else minted at the put; a put
        # whose id the run recorded is dropped (``RunControl.add_steer``).
        self.msg_id = msg_id

    def render(self) -> str:
        """The user turn the recipient reads: who sent it, the text, where an answer goes, and the
        receipts the text names (any seat may open any receipt, so the list grants nothing). A text
        someone wrote (a message, a reply, a steer, an announcement, a brief) prints each ⟦ or ⟧ as [ or ], so only the
        runtime draws a value's box (main's call F2, 2026-11-28); a child's report and an answer
        carry the boxes the runtime drew (``bindings.print_segments`` of their segments)."""
        if self.kind not in ("report", "answer", "notice", "alert"):
            from auto_research.provenance.bindings import escape_reserved

            return self._render(escape_reserved(self.text))
        return self._render(self.text)

    def _render(self, text: str) -> str:
        named = (
            "\n\nReceipts this text names (open each with view_receipt): " + ", ".join(self.handles)
            if self.handles else ""
        )
        if self.in_conversation:
            sender = "the human" if self.sender == "human" else self.sender
            return (
                f"[Unanswered] The text from {sender} that reached you as your last turn ended is "
                "above in this conversation. Read it there and act on it now."
            )
        if self.kind in ("notice", "alert"):
            return f"[Notice] {text}{named}"
        if self.kind == "brief":
            return (
                f"[Brief from {self.sender}] {text}\n\n(A brief prescribes and supports no claim; "
                f"act on it with your own tools, and message(to=\"{self.sender}\") to ask about it.)"
            )
        if self.kind == "answer":
            job = (self.msg_id or "").removeprefix("answer/")
            cited = (
                "\n\nThe receipts this answer cites are now in your citable scope: cite them as it does, "
                "and open each with view_receipt: " + ", ".join(self.handles)
                if self.handles else ""
            )
            return (
                f"[Answer from {self.sender} to your job {job}] {text}{cited}\n\n"
                f"(message(to=\"{self.sender}\") reaches it with a follow-up question.)"
            )
        if self.kind == "report":
            cited = (
                "\n\nThe receipts this report cites are now in your citable scope: cite them as it does, "
                "and open each with view_receipt: " + ", ".join(self.handles)
                if self.handles else ""
            )
            return (
                f"[Report from {self.sender}] {text}{cited}\n\n(message(to=\"{self.sender}\") "
                "resumes it to answer a question.)"
            )
        if self.sender == "coder":
            return (
                f"[Message from the coder] {text}{named}\n\nAnswer it with message(to=\"coder\") "
                "— that reaches the coder inside the turn it is still running, so it does not have to "
                "stop and wait."
            )
        if self.kind == "steer":
            return (
                f"[Human steer] {text}{named}\n\n(From the human: act on it in your work, and "
                'answer with message(to="human") when it asks you a question.)'
            )
        if self.kind == ANNOUNCEMENT:
            return (
                f"[Announcement from the human to the whole team] {text}{named}\n\n(From the human to "
                "every agent of the team at once: act on what concerns your own work.)"
            )
        head = "[Reply from the human]" if self.kind == "reply" else f"[Message from {self.sender}]"
        return (
            f"{head} {text}{named}\n\n"
            f"(Answer the sender with message(to=\"{self.sender}\") when an answer helps; a text is "
            "direction, so rest every claim in your report on receipts.)"
        )


class RunControl:
    """Mutable run-wide flags: a human stop request and per-seat inboxes."""

    def __init__(self, *, ledger: Any | None = None) -> None:
        self.stop_requested: bool = False
        self.stop_reason: str = ""
        self.stopped_by: str = ""
        # Set alongside ``stop_requested`` so a blocked HITL wait (``wait_reply_or_stop``) wakes at
        # once. Constructed without a running loop is fine on Python ≥3.10 (Event binds lazily).
        self.stop_event: asyncio.Event = asyncio.Event()
        self._steer: dict[str, list[InboxEntry]] = {}
        # E12: seats whose loop is running right now, and the background tasks that resumed a
        # dormant seat, keyed by the seat that sent the message (so its turn_end can wait for them).
        self._live: set[str] = set()
        self._resumed: dict[str, dict[str, asyncio.Task]] = {}
        # sender → seats it texted while they worked, owing it a reply until they text it back or
        # end that turn (``owed_by``; kept in this process only: a resumed run starts with none).
        self._owed: dict[str, dict[str, None]] = {}  # in the order texted
        self._background: set[asyncio.Task] = set()
        self._background_seats: dict[asyncio.Task, str] = {}
        # agent_key → set while that role has an undelivered steer, so a role parked in a
        # blocking wait (the lead's `wait_coder`) wakes the moment one arrives rather than at its
        # next timeout. Cleared by `drain_steer`, which is where the steer is actually delivered.
        self._steer_events: dict[str, asyncio.Event] = {}
        # agent_key → how to cancel that role's in-flight tool call (its sandbox's `abort`).
        self._aborters: dict[str, Callable[[], Awaitable[bool]]] = {}
        # The task running the pipeline, and the live authoring session (if any) — both set by
        # the runtime so an interrupt can cancel the one and reset the other's branch.
        self._run_task: asyncio.Task | None = None
        # A failure that must end the run although it arose in a channel task nobody awaits —
        # a resumed seat's `ReactBudgetExhausted` (ruling D6). Set by `fail`; `run_research`
        # raises it.
        self.fatal: BaseException | None = None
        self._cancel_sent = False  # the run task's stop/failure cancel goes out once
        # The coding sessions open now, by kind B group instance (``<holder>/<call>``, row K5): a
        # stop's cleanup and the run's teardown close each after the units' processes, leaf to root.
        self.authoring_sessions: dict[str, Any] = {}
        # Coding sessions whose close raised (a coder disconnect that failed, C2c): the run's
        # teardown closes each again, leaf to root (D8), so no coder process outlives the run.
        self.unclosed_sessions: list[Any] = []
        # The store keys the run issued (``store.keys.RunKeys``, S4): revoked by the run's teardown
        # and a stop's cleanup once nothing holding them runs (leaf to root, D8); a dead unit's
        # alone through ``credentials.revoke(unit)``.
        self.credentials: Any | None = None
        # What must end before the run task is cancelled at a stop or a channel failure (user ruling
        # 2026-11-23: the run comes down leaf to root, turns included): the spawn registry's close,
        # which ends every child unit before the starting units' turns. Run in order, each bounded by
        # its own owner, its fault never defeating the stop (``add_stop_step``).
        self._stop_steps: list[Callable[[], Awaitable[Any]]] = []
        self._stopping: asyncio.Task | None = None
        # The inbox on the ledger (R2c): the run's monitor (``ledger=``, ``bind_ledger``), every id
        # put in this run and not cleared (this process's and a resumed run's restored ones: a put
        # naming one is dropped), the entries this process drained, by id (the objects a turn may
        # hand back, :meth:`requeue`), and the ids recorded shown (a hand-back of one is put again).
        self._ledger: Any | None = None
        self._known: set[str] = set()
        self._drained: dict[str, InboxEntry] = {}
        self._shown: set[str] = set()
        if ledger is not None:
            self.bind_ledger(ledger)

    # ── stop ──────────────────────────────────────────────────────────────────
    def request_stop(self, reason: str = "", by: str = "human") -> None:
        """Record that a stop was requested (idempotent) and wake anything blocked on it.

        Sets the flag only. It is the flag that tells ``run_research``'s handler the incoming
        ``CancelledError`` is *ours* — an outer cancel (a kernel shutdown, a caller's timeout)
        arrives without it and is re-raised untouched rather than mislabelled as a human stop.

        Every open coding session is halted here, before any await (``AuthoringSession.halt``): from the
        stop request its coder starts nothing (§9.3.1); its close stays with the stop's cleanup.
        """
        self.stop_requested = True
        self.stop_reason = reason or self.stop_reason
        self.stopped_by = by or self.stopped_by
        self.stop_event.set()
        self._halt_sessions()

    def _halt_sessions(self) -> None:
        """Halt every open coding session (synchronous, idempotent, never raising: ``halt``)."""
        for session in list(self.authoring_sessions.values()):
            session.halt(self)

    def register_run_task(self, task: asyncio.Task | None) -> None:
        """Record the task running the pipeline, so :meth:`interrupt` can cancel it."""
        self._run_task = task

    def interrupt(self, reason: str = "", by: str = "human") -> bool:
        """Stop the run now: flag it, then cancel the run task. Returns whether a task was cancelled.

        The cancellation is **scheduled**, not immediate (``call_soon``), for one reason: the
        caller is usually a HITL command handler that still has to send its acknowledgement, and
        cancelling synchronously would race the interrupt's own cleanup — which closes the
        connector — against that reply. Yielding one loop turn lets the reply get in flight first.

        Idempotent: a second interrupt on an already-cancelling task is a no-op. A run that a
        channel failure is already ending (``fatal``, D6) ends with that failure; the stop is not
        recorded over it.
        """
        if self.fatal is not None or self.stop_requested:
            # Already ending: a second /stop must not cancel the cleanup the first one started.
            return False
        self.request_stop(reason, by=by)
        task = self._run_task
        if task is None or task.done():
            return False
        self._schedule_cancel()
        return True

    def add_stop_step(self, step: "Callable[[], Awaitable[Any]]") -> None:
        """Register ``step``, awaited before the run task is cancelled at a stop or a channel failure
        (the spawn registry's close: the children end before the starting units' turns)."""
        self._stop_steps.append(step)

    def _schedule_cancel(self) -> None:
        """Cancel the run task once the stop steps ran (none: on the next loop turn, as before)."""
        loop = asyncio.get_running_loop()
        if not self._stop_steps:
            loop.call_soon(self._cancel_run)
            return
        if self._stopping is None:
            self._stopping = loop.create_task(self._stop_then_cancel())

    async def _stop_then_cancel(self) -> None:
        await asyncio.sleep(0)  # the command's acknowledgement goes out first
        try:
            for step in list(self._stop_steps):
                try:
                    await step()
                except Exception:  # noqa: BLE001 — a stop is not defeated by what it stops
                    pass
        finally:
            self._cancel_run()

    def _cancel_run(self) -> None:
        """Cancel the run task as registered *now*: one that already finished its graph has
        unregistered itself, and the stop's (or failure's) cancel is sent once."""
        task = self._run_task
        if task is not None and not task.done() and not self._cancel_sent:
            self._cancel_sent = True
            task.cancel()

    @property
    def stopping(self) -> asyncio.Task | None:
        """The task running the stop steps of a stop or a failure (``interrupt``, ``fail``), which cancels
        the run task when they end; ``None`` before any (or with no stop steps registered: the cancel then
        goes out on the next loop turn). Read-only."""
        return self._stopping

    @property
    def running(self) -> bool:
        """Whether a run task is registered and still running (a /stop has something to stop)."""
        return self._run_task is not None and not self._run_task.done()

    def fail(self, exc: BaseException) -> bool:
        """End the run with ``exc``, raised from a background task (ruling D6).

        A channel task's exception reaches no one unless awaited, so it is recorded here (the
        first one wins) and the run task is cancelled the way an interrupt is; ``run_research``
        sees ``fatal`` and raises it instead of treating the cancel as a stop. Only the first
        failure counts, and none after a human stop. Returns whether a run task was cancelled.
        """
        if self.fatal is not None or self.stop_requested:
            # The run is already ending: by an earlier failure, or by a human stop that came
            # first (the stop wins; this failure is in the ledger).
            return False
        self.fatal = exc
        self._halt_sessions()  # the run is ending: its coders start nothing more, as at a stop
        task = self._run_task
        if task is None or task.done():
            return False
        self._schedule_cancel()
        return True

    # ── steer ─────────────────────────────────────────────────────────────────
    def add_steer(
        self,
        agent_key: str,
        message: str,
        *,
        sender: str = "human",
        kind: str = "steer",
        handles: tuple[str, ...] = (),
        in_conversation: bool = False,
        noted: bool = False,
        msg_id: str | None = None,
        figures: tuple[Any, ...] = (),
        segments: tuple[Mapping[str, Any], ...] = (),
    ) -> bool:
        """Queue a text for ``agent_key``'s inbox (delivered at its next ReAct boundary), recorded
        ``inbox.put`` on the bound ledger; returns whether it was queued.
        ``figures``: the figures the text shows (``FigureRef``), recorded with the put;
        ``segments``: the text as the segments the runtime printed it from (boxes drawn), recorded with
        the put (``bindings.print_segments`` gives ``message`` back);
        ``in_conversation``: a text put back that the seat's runtime already holds (E13);
        ``noted``: a text put back that the seat was shown already (its exchange holds it);
        ``msg_id``: the put's deterministic id, when the runtime re-issues it (R1); else one is
        minted.

        **Dedupe by id** (R1 §0): a put whose id the run recorded and did not clear (this process,
        or the ledger a resumed run restored, :meth:`restore_inbox`) is dropped, so a re-issued put
        reaches the seat once; an id names one delivery (``report/<child>/<key>/<n>``), so a new
        delivery has a new id. A turn hands back what it drained through :meth:`requeue`, never here.

        With the defaults this is a human ``/steer``. The seat router (E12) posts a seat's
        ``message``, a human reply and runtime notices through the same call, so every text a seat
        receives reaches it at the one drain that knows when an injected turn is legal.

        An announcement (``/steer all``, the UI's dock box, a plain Telegram message) is expanded to
        per-key adds of kind ``announcement`` by the command handler (which knows the roster), so there
        is no shared "all" bucket to race — each role owns its own inbox.
        """
        entry = InboxEntry(sender, message, handles=handles, kind=kind,
                           in_conversation=in_conversation, noted=noted, msg_id=msg_id or uuid4().hex,
                           figures=figures, segments=segments)
        if entry.msg_id in self._known:
            return False
        self._journal(INBOX_PUT, agent_key, _put_data(agent_key, entry))
        self._known.add(entry.msg_id)
        self._owed.get(agent_key, {}).pop(sender, None)  # a text back settles what it owed
        self._steer.setdefault(agent_key, []).append(entry)
        self.steer_event(agent_key).set()
        return True

    def requeue(self, agent_key: str, entries: Iterable[InboxEntry]) -> int:
        """Put back ``entries``, the very objects a turn drained from ``agent_key``'s inbox and never
        showed, or showed and handed back unread (E13; ``Inbox.requeue``), in order, with the flags
        the turn set on them. One never recorded shown is still pending on the ledger (no line); one
        recorded shown is put again, ``requeued``. An entry this process did not drain is refused
        (``ValueError``): a hand-back is never a new put. Returns how many were queued."""
        entries = list(entries)
        for entry in entries:
            if entry.msg_id is None or self._drained.get(entry.msg_id) is not entry:
                raise ValueError(f"{entry.msg_id!r} was not drained from {agent_key}'s inbox in this "
                                 "process: only a drained entry is handed back")
        for entry in entries:
            del self._drained[entry.msg_id]
            entry.conversation = None  # a pointer is stamped again by the session that keeps it
            if entry.msg_id in self._shown:
                self._shown.discard(entry.msg_id)
                self._journal(INBOX_PUT, agent_key, _put_data(agent_key, entry, requeued=True))
            self._steer.setdefault(agent_key, []).append(entry)
        if entries:
            self.steer_event(agent_key).set()
        return len(entries)

    # ── the inbox on the ledger (step 5 R2c) ──────────────────────────────────
    @property
    def ledger(self) -> Any | None:
        """The monitor the inbox is recorded on (``None``: none bound)."""
        return self._ledger

    def bind_ledger(self, monitor: Any) -> None:
        """Record the inbox on ``monitor``'s ledger from here on (``RunMonitor.record_now``, written
        in step with the put). The run binds it where it builds its run control (``run_research``);
        a monitor without ``record_now`` is refused (``TypeError``), and so is a second, different
        one (``ValueError``)."""
        if not callable(getattr(monitor, "record_now", None)):
            raise TypeError(f"{type(monitor).__name__} cannot record the inbox: it has no record_now")
        if self._ledger is not None and self._ledger is not monitor:
            raise ValueError("this run control already records its inbox on another ledger")
        self._ledger = monitor

    def _journal(self, event: str, agent_key: str, data: dict[str, Any]) -> None:
        if self._ledger is None:
            return
        ids = data.get("msg_ids") or [data.get("msg_id")]
        self._ledger.record_now(
            "channel", event, level=5 if event == INBOX_PUT else 6, actor=agent_key, data=data,
            summary=f"{agent_key} {event.split('.', 1)[1]}: {', '.join(str(i) for i in ids)}",
        )

    def shown(self, agent_key: str | None, entries: Iterable[InboxEntry], *, turn: str | None) -> None:
        """Record ``entries`` (drained from ``agent_key``'s inbox) shown to it in ``turn``
        (``inbox.shown``), called once the conversation's ``user`` part is recorded: a crash between
        the two shows a text twice at the resume, never loses one."""
        ids = [entry.msg_id for entry in entries if entry.msg_id]
        if not agent_key or not ids:
            return
        self._journal(INBOX_SHOWN, agent_key, {"to": agent_key, "msg_ids": ids, "turn": turn})
        self._shown.update(ids)

    def clear_inbox(self, agent_key: str | None, *, reason: str) -> list[InboxEntry]:
        """Pop every entry waiting for ``agent_key`` unshown, recorded ``inbox.cleared`` with
        ``reason`` (a human's ``/steer`` clear, a seat whose resumed turn ended the run). A cleared id
        is forgotten: put again, it is a new put with its own line."""
        entries = self.drain_inbox(agent_key)
        if entries and agent_key:
            self._journal(INBOX_CLEARED, agent_key, {
                "to": agent_key, "msg_ids": [e.msg_id for e in entries], "reason": reason})
            for entry in entries:
                self._drained.pop(entry.msg_id or "", None)
                self._known.discard(entry.msg_id or "")
        return entries

    def clear_inboxes(self, *, reason: str) -> int:
        """Clear every inbox still pending, each recorded ``inbox.cleared`` with ``reason``
        (:meth:`clear_inbox`): a finished run's end, which no resume follows (``graph.runtime.end_units``).
        Returns how many entries were cleared."""
        return sum(len(self.clear_inbox(key, reason=reason)) for key in list(self._steer))

    def restore_inbox(self, state: "InboxState") -> int:
        """Put a resumed run's pending inboxes back (:func:`inbox_state`), unrecorded (they are on
        the ledger), and learn every id the run recorded, so a re-issued put is dropped. Called once,
        before any unit runs (the resume sequence, R1 §2 step 7). Returns how many entries were
        queued."""
        self._known.update(state.known)
        count = 0
        for agent_key, entries in state.pending.items():
            if entries:
                self._steer.setdefault(agent_key, []).extend(entries)
                self.steer_event(agent_key).set()
                count += len(entries)
        return count

    def steer_event(self, agent_key: str) -> asyncio.Event:
        """The event set while ``agent_key`` has a steer waiting — what a blocking wait watches.

        The wait only *wakes* on it; the steer itself still reaches the role through
        :meth:`drain_steer` at the loop's next safe boundary, so waking adds no injection site.
        """
        return self._steer_events.setdefault(agent_key, asyncio.Event())

    # ── cancelling work in flight ─────────────────────────────────────────────
    def register_aborter(self, agent_key: str, aborter: "Callable[[], Awaitable[bool]]") -> None:
        """Register how to cancel ``agent_key``'s in-flight work (its sandbox's ``abort``).

        Steer and stop are polled at safe points, which a role deep inside a long tool call does
        not reach — so a human's stop could be hours away behind a batch of downloads. An aborter
        is the escape hatch: it ends the current call *honestly* (the caller still gets a result),
        rather than trying to inject anything into work already running.
        """
        self._aborters[agent_key] = aborter

    async def abort(self, agent_key: str) -> int:
        """Cancel one role's in-flight work; return how many aborters reported it was busy."""
        aborter = self._aborters.get(agent_key)
        return await _fire(aborter) if aborter is not None else 0

    async def abort_all(self) -> int:
        """Cancel every registered role's in-flight work; return how many were busy."""
        busy = 0
        for aborter in list(self._aborters.values()):
            busy += await _fire(aborter)
        return busy

    def drain_inbox(self, agent_key: str | None) -> list[InboxEntry]:
        """Pop and return every entry waiting for ``agent_key`` (empty if none/unkeyed)."""
        if not agent_key:
            return []
        msgs = self._steer.get(agent_key)
        event = self._steer_events.get(agent_key)
        if event is not None:
            event.clear()
        if not msgs:
            return []
        self._steer[agent_key] = []
        self._drained.update((entry.msg_id, entry) for entry in msgs if entry.msg_id)
        return list(msgs)

    def drain_steer(self, agent_key: str | None) -> list[str]:
        """Clear the pending entries for ``agent_key`` and return their texts (``/steer``'s clear)."""
        return [entry.text for entry in self.clear_inbox(agent_key, reason="the human cleared it")]

    def peek_inbox(self, agent_key: str | None) -> list[InboxEntry]:
        """The entries waiting for ``agent_key``, left in place (D5: whether to resume a seat)."""
        return list(self._steer.get(agent_key or "", ()))

    def has_inbox(self, agent_key: str | None) -> bool:
        """Whether ``agent_key`` has an undelivered entry."""
        return bool(agent_key) and bool(self._steer.get(agent_key))

    # ── seats (E12) ───────────────────────────────────────────────────────────
    def set_live(self, agent_key: str | None, live: bool) -> None:
        """Record whether ``agent_key``'s loop is running (set by the loop itself)."""
        if not agent_key:
            return
        if live:
            self._live.add(agent_key)
        else:
            self._live.discard(agent_key)
            self._owed.pop(agent_key, None)  # its own waits end with its turn
            for seats in self._owed.values():  # a turn's end settles what it owed
                seats.pop(agent_key, None)

    def is_live(self, agent_key: str) -> bool:
        return agent_key in self._live

    def register_resumed(self, sender: str, seat: str, task: asyncio.Task) -> None:
        """Record that ``sender``'s message resumed ``seat`` in ``task``; forgotten when it ends."""
        tasks = self._resumed.setdefault(sender, {})
        tasks[seat] = task

        def _forget(done: asyncio.Task) -> None:
            if tasks.get(seat) is done:
                del tasks[seat]

        task.add_done_callback(_forget)

    def resumed_by(self, sender: str | None) -> list[str]:
        """The seats ``sender`` resumed that are still in their turn."""
        if not sender:
            return []
        return [seat for seat, task in self._resumed.get(sender, {}).items() if not task.done()]

    def note_owed(self, sender: str, seat: str) -> None:
        """Record that ``sender`` texted ``seat`` while it worked: ``seat`` owes it a reply until
        it texts ``sender`` back or either one's turn ends (``set_live(…, False)``)."""
        self._owed.setdefault(sender, {})[seat] = None

    def owed_by(self, sender: str | None) -> list[str]:
        """The seats ``sender`` texted while they worked that have neither texted it back nor
        ended that turn."""
        return list(self._owed.get(sender or "", {}))

    def register_background(self, task: asyncio.Task, *, seat: str | None = None) -> None:
        """Record a channel task that no turn waits on (a human reply being awaited), so an
        interrupt cancels it; forgotten when it ends. ``seat``: the seat a resume in the background
        runs (:meth:`resumes_of`)."""
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        if seat:
            self._background_seats[task] = seat
            task.add_done_callback(lambda done: self._background_seats.pop(done, None))

    def resumes_of(self, seat: str) -> list[asyncio.Task]:
        """The tasks resuming ``seat`` now, a sender waiting on it or in the background (a parent's
        stop of its subtree cancels them, ``units.spawn.Spawner.stop``)."""
        held = [group[seat] for group in self._resumed.values() if seat in group and not group[seat].done()]
        held += [task for task, name in self._background_seats.items() if name == seat and not task.done()]
        return list(dict.fromkeys(held))

    async def cancel_resumed(self, timeout: float | None = None) -> int:
        """Cancel and await every channel task — resumed seats and awaited human replies — for
        the interrupt cleanup; return how many were running.

        ``timeout`` bounds the wait (D8): tasks still running past it raise ``TimeoutError`` naming
        how many, so a seat stuck in its own cleanup is reported rather than waited on forever.
        A cancel of the caller itself is never swallowed.
        """
        tasks = [t for group in self._resumed.values() for t in group.values() if not t.done()]
        tasks += [t for t in self._background if not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=timeout)
            for task in done:
                if not task.cancelled():
                    task.exception()  # read: a stop is not defeated by what it stops
            if pending:
                raise TimeoutError(f"{len(pending)} channel task(s) still running")
        return len(tasks)


def _put_data(agent_key: str, entry: InboxEntry, *, requeued: bool = False) -> dict[str, Any]:
    data = {"to": agent_key, "msg_id": entry.msg_id, "from": entry.sender, "kind": entry.kind,
            "text": entry.text, "handles": list(entry.handles), "noted": entry.noted}
    if entry.figures:
        data["figures"] = [f.model_dump(mode="json") for f in entry.figures]
    if entry.segments:
        data["segments"] = [dict(s) for s in entry.segments]
    return {**data, "requeued": True} if requeued else data


# ── the inbox's replay at a resume (step 5 R2c; design R1 §1, the channel's row) ────────────────


@dataclass(frozen=True)
class InboxState:
    """The run's inboxes as its ledger holds them: each seat's pending entries (put, neither shown
    nor cleared), in the order they became pending, and every id the run put and did not clear
    (``known``)."""

    pending: dict[str, list[InboxEntry]] = field(default_factory=dict)
    known: frozenset[str] = frozenset()


def inbox_state(rows: Iterable[Mapping[str, Any]]) -> InboxState:
    """Every seat's pending inbox from the run's ledger rows (``monitor.events.read_rows``): the
    entries whose last ``inbox.put`` no later ``inbox.shown`` or ``inbox.cleared`` names, each as
    put (sender, kind, text, handles, ``noted``, id, figures). A text handed back as a pointer into a
    runtime's conversation (E13) comes back whole: the session holding it may be gone. Reads only;
    the resume sequence queues them (:meth:`RunControl.restore_inbox`)."""
    puts: dict[str, Mapping[str, Any]] = {}
    known: set[str] = set()
    for row in rows:
        event, data = row.get("event"), row.get("data") or {}
        if not isinstance(data, Mapping):
            continue
        if event == INBOX_PUT and data.get("msg_id") and data.get("to"):
            msg_id = str(data["msg_id"])
            known.add(msg_id)
            puts[msg_id] = data  # pending again after it was shown: ordered where it was put again
        elif event in (INBOX_SHOWN, INBOX_CLEARED):
            for msg_id in data.get("msg_ids") or ():
                puts.pop(str(msg_id), None)
                if event == INBOX_CLEARED:
                    known.discard(str(msg_id))  # cleared: a later put of it is a new one
    from auto_research.schemas import FigureRef

    pending: dict[str, list[InboxEntry]] = {}
    for msg_id, data in puts.items():
        pending.setdefault(str(data["to"]), []).append(InboxEntry(
            str(data.get("from") or ""), str(data.get("text") or ""),
            handles=tuple(str(h) for h in data.get("handles") or ()), kind=str(data.get("kind") or "message"),
            noted=bool(data.get("noted")), msg_id=msg_id,
            figures=tuple(FigureRef.model_validate(f) for f in data.get("figures") or ()),
            segments=tuple(data.get("segments") or ())))
    return InboxState(pending, frozenset(known))


__all__ = [
    "INBOX_CLEARED", "INBOX_PUT", "INBOX_SHOWN", "InboxEntry", "InboxState", "RunControl", "STOP_SENTINEL",
    "UserInterruptionError", "WAKING_KINDS", "ANNOUNCEMENT", "inbox_state",
]

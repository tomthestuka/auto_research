"""The quick channel between any two seats, the human one endpoint (E12).

One ``message(to, text, attachments)`` tool on every graph seat routes through :class:`SeatRouter`,
and the call **never blocks**: it returns at once, and whatever comes back — the human's reply, the
other seat's answer, a notice that a resumed seat ended its turn — arrives later in the sender's
inbox (``RunControl``), read at its next loop boundary or by ``wait_for_reply``.

::

    message(to=X) ─▶ SeatRouter ─┬─ human  → background: resolve_human(HumanQuery) → sender's inbox
                                 ├─ X live → X's inbox
                                 ├─ X kept → X's inbox + resume X's normal loop in the background
                                 ├─ X unrun→ X's inbox (read when its turn starts)
                                 └─ mirror → human_handler.notify(text)   (seat-to-seat texts only)

LLM↔LLM reuses the human transport: the inbox that carries a human ``/steer`` carries a seat's text,
and the human's reply travels the same :class:`~auto_research.hitl.base.HumanHandler` every role
already used. **Texts are informal**: nothing here mints a receipt for a text, and a handle a text
names or attaches is listed for the recipient, never admitted to its citable scope — every claim a
seat makes rests on its own evidence. Any seat may open any receipt of the run (user ruling
2026-10-27), so the list says what to open; it grants nothing. The files a human sends are the one exception: they are minted as
the sender's own receipts by ``hitl.attachments.mint_reply_attachments``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from auto_research.hitl.base import HumanHandler, HumanInputRequired, resolve_human
from auto_research.run_control import WAKING_KINDS

#: The human's address on the channel.
HUMAN = "human"
#: The asker of the launch's channel ping (``hitl.resolve.make_human_channel_check``): its question is on the
#: ledger as a seat's is, but it is no unit (no inbox, no message counter reads it).
PREFLIGHT = "preflight"


def question_line(query: Any, *, attachments: Iterable[str] = ()) -> dict[str, Any]:
    """The data of the ``channel.message`` line that puts ``query`` (a ``HumanQuery``) to the human: one shape
    for a seat's question and the launch ping, which the UI's fold and :func:`open_queries` read."""
    return {"from": query.asked_by, "to": HUMAN, "route": "human", "kind": query.kind, "query_id": query.id,
            "text": query.message, "attachments": list(attachments)}


def reply_line(query_id: str, response: Any, *, files: Iterable[str] = ()) -> dict[str, Any]:
    """The data of the ``channel.reply`` line that closes question ``query_id`` with the human's ``response``
    (a ``HumanResponse``), naming where it came from (``source``)."""
    return {"query_id": query_id, "answer": response.answer or "", "files": list(files),
            "notes": list(getattr(response, "notes", ()) or ()), "source": getattr(response, "source", None)}

#: What a seat must offer the router to be resumed: its key, whether a finished turn was kept,
#: and the coroutine that runs that turn's loop again.
Seat = Any


@dataclass(frozen=True)
class StoppedSeat:
    """The address of an instance a parent's stop ended, held by a resumed run that never wired it again
    (:meth:`SeatRouter.register_stopped`, row S5): its name, who stopped it, its definition (``role``) and
    its member's model handle (``model``, read from its seat file), as ``list_peers`` names a peer. It runs
    nothing and keeps no turn."""

    agent_key: str
    stopped_by: str
    role: str = ""
    model: Any = None


class SeatRouter:
    """Routes one seat's text to another, and the human's replies back.

    ``seats`` are registered by the runtime (the graph roles: reviewer, librarian, lead, workers).
    The co-lead and the status monitor are never registered, so no seat can address them and they
    receive nothing; the coder is reached only by its lead, through the lead's own
    ``message(to="coder")`` (``guard.channel.Channel``).
    """

    def __init__(
        self,
        run_control: Any,
        human_handler: HumanHandler | None = None,
        *,
        monitor: Any | None = None,
        mirror: bool = True,
        store: Any | None = None,
    ) -> None:
        self.run_control = run_control
        self.human_handler = human_handler
        self.monitor = monitor
        # The inbox is recorded on the run's ledger (``inbox.*``, step 5 R2c), bound where the run
        # control is built: a channel over a ledger whose run control records nothing is refused.
        if (callable(getattr(monitor, "record_now", None)) and hasattr(run_control, "ledger")
                and run_control.ledger is None):
            raise ValueError("the run control records no inbox on this channel's ledger: build it "
                             "with RunControl(ledger=<the run's monitor>)")
        self.mirror = mirror
        # The run's ReceiptStore: where the human's files are minted, and what view_receipt reads.
        self.store = store
        self._seats: dict[str, Seat] = {}
        # seat → questions to the human still awaiting an answer.
        self._open_human: dict[str, int] = {}
        # Seats a resume was started for and whose loop is not live yet (D5 review): a text in
        # that window lands in the inbox the starting resume reads, never starts a second one.
        self._resuming: set[str] = set()

    # ── the directory ────────────────────────────────────────────────────────
    def register(self, key: str, seat: Seat) -> None:
        self._seats[key] = seat

    def register_stopped(self, key: str, by: str, *, role: str = "", model: Any = None) -> None:
        """Keep the address of ``key``, an instance a parent's stop (``by``) ended and a resumed run never
        wired again (row S5, main's ruling Q2): it stays in the directory, its state reads "stopped by
        <by>" and a text to it is refused naming who stopped it (:meth:`send`); :meth:`restart`,
        :meth:`wake` and a resume pass it by. ``role`` and ``model`` (its member's handle, from its seat
        file) are what ``list_peers`` names. A live seat already registered under ``key`` is kept."""
        if key not in self._seats:
            self._seats[key] = StoppedSeat(agent_key=key, stopped_by=by, role=role, model=model)

    @property
    def attended(self) -> bool:
        return self.human_handler is not None

    def directory(self, sender: str | None) -> list[str]:
        """Who ``sender`` may address: every registered seat but itself, then the human."""
        seats = [key for key in self._seats if key != sender]
        return seats + ([HUMAN] if self.attended else [])

    def seat(self, key: str) -> Seat:
        return self._seats[key]

    def stopped_by(self, key: str | None) -> str | None:
        """The parent whose stop ended ``key`` (``units.spawn.Spawner.stop`` marks the unit
        ``stopped_by``), or ``None``: a stopped seat stays in the directory (its address declared, its
        state read), and the channel reaches it no more."""
        by = getattr(self._seats.get(key or ""), "stopped_by", None)
        return by if isinstance(by, str) and by else None

    def _reachable(self, sender: str | None) -> list[str]:
        """Who a text from ``sender`` reaches: the directory but the seats a stop ended."""
        return [key for key in self.directory(sender) if self.stopped_by(key) is None]

    def _busy(self, key: str) -> bool:
        """Whether ``key``'s loop runs now, a resume of it is starting, or (a resumed run, R2h) it is
        in a turn the run stopped in that its caller has yet to re-issue: a text reaches it there,
        never a resume of an earlier kept turn."""
        if self.run_control.is_live(key) or key in self._resuming:
            return True
        unfinished = getattr(self._seats.get(key), "unfinished_turn", lambda: None)()
        return unfinished is not None and not unfinished.resume

    def state(self, key: str) -> str:
        """What ``key`` is doing now, as a seat choosing whom to text needs to know it."""
        by = self.stopped_by(key)
        if by is not None:
            return f"stopped by {by}"
        if self._busy(key):
            return "working now, reads a text at its next step"
        if getattr(self._seats.get(key), "has_kept_turn", lambda: False)():
            return "finished its turn, a text resumes it"
        return "not started, reads a text when its turn begins"

    def outstanding(self, key: str | None) -> list[str]:
        """What ``key`` could still hear back from: the human, seats it resumed, and seats it texted
        while they worked that have neither texted it back nor ended that turn."""
        pending = ["the human"] if self._open_human.get(key or "", 0) > 0 else []
        seats = [*self.run_control.resumed_by(key), *self.run_control.owed_by(key)]
        return pending + list(dict.fromkeys(seats))

    # ── sending ──────────────────────────────────────────────────────────────
    async def send(
        self,
        sender: str,
        to: str,
        text: str,
        *,
        handles: Iterable[str] = (),
        receipt_source: str | None = None,
        reply_dir: Path | None = None,
        kind: str = "clarify_science",
        model: str = "",
    ) -> tuple[str, bool]:
        """Deliver ``text`` from ``sender`` to ``to``; return ``(tool text, is_error)`` at once."""
        text = (text or "").strip()
        if not text:
            return "message was not sent: write the text you want delivered.", True
        handles = [h.strip() for h in handles if h and h.strip()]
        stopped = self.stopped_by(sender)
        if stopped is not None:
            # A stopped unit's work was cancelled at its stop's mark; a call still in flight sends nothing.
            return f"message was not sent: you were stopped by {stopped}.", True
        if to == HUMAN:
            if not self.attended:
                return (
                    "message was not sent: no human is attending this run. "
                    f"Seats you can reach: {', '.join(self._reachable(sender)) or 'none'}.",
                    True,
                )
            return await self._to_human(
                sender, text, handles=handles, receipt_source=receipt_source,
                reply_dir=reply_dir, kind=kind, model=model,
            )
        if to == sender or to not in self._seats:
            return (
                f"message was not sent: '{to}' is not a seat you can reach. "
                f"Seats you can reach: {', '.join(self._reachable(sender)) or 'none'}.",
                True,
            )
        stopped = self.stopped_by(to)
        if stopped is not None:
            return (
                f"message was not sent: {to} was stopped by {'you' if stopped == sender else stopped}. "
                f"Seats you can reach: {', '.join(self._reachable(sender)) or 'none'}.",
                True,
            )
        return await self._to_seat(sender, to, text, handles=handles)

    async def _to_seat(
        self, sender: str, to: str, text: str, *, handles: list[str]
    ) -> tuple[str, bool]:
        shown, problems = self._named(handles, text)
        answering = sender in self.run_control.owed_by(to)  # an answer owes its answerer nothing
        self.run_control.add_steer(to, text, sender=sender, kind="message", handles=tuple(shown))
        seat = self._seats[to]
        if self._busy(to):
            if not answering:
                self.run_control.note_owed(sender, to)
            route, reply = "live", (
                f"Delivered to {to}, which is working now and reads it at its next step."
            )
        elif getattr(seat, "has_kept_turn", lambda: False)():
            route = "resumed"
            self._start_resume(to, seat, sender=sender, waiting=[sender], notify=[sender])
            reply = (
                f"Delivered to {to}, which had finished its turn and has been resumed to read it. "
                "Its answer, if it sends one, arrives as a message; call wait_for_reply when you "
                "have nothing else to do."
            )
        else:
            route, reply = "queued", (
                f"Delivered to {to}, which has not started its turn yet and reads it when it does."
            )
        await self._record(
            "channel.message", level=4, actor=sender,
            summary=f"{sender} → {to} ({route}): {_cap(text, 80)}",
            data={"from": sender, "to": to, "route": route, "text": text,
                  "handles": shown},
        )
        await self._mirror(f"💬 {sender} → {to}\n\n{text}")
        return reply + "".join(f"\n{p}" for p in problems), False

    def _named(self, attached: list[str], text: str) -> tuple[list[str], list[str]]:
        """The receipts a text attaches or names, in order, listed for its recipient; a sentence
        per attached handle that is not in this run (a handle-shaped word in prose is no claim)."""
        from auto_research.provenance.refs import handles_named

        named = list(dict.fromkeys([*attached, *handles_named(text)]))
        if self.store is None:  # a router with no store (a test seat): nothing to check against
            return named, []
        shown = [h for h in named if self.store.get(h) is not None]
        problems = [f"{h} is not a receipt of this run, so it was not listed; copy the handle exactly."
                    for h in dict.fromkeys(attached) if self.store.get(h) is None]
        return shown, problems

    async def _to_human(
        self,
        sender: str,
        text: str,
        *,
        handles: list[str],
        receipt_source: str | None,
        reply_dir: Path | None,
        kind: str,
        model: str,
    ) -> tuple[str, bool]:
        from auto_research.schemas import HumanQuery

        attachments, problems = [], []
        if handles:
            from auto_research.hitl.attachments import resolve_attachments

            from auto_research.provenance.store import RunView

            if self.store is None:
                problems = [f"{h} was not attached: this run keeps no receipts." for h in handles]
            else:
                attachments, problems = resolve_attachments(RunView(self.store), handles)
        query = HumanQuery(
            kind=kind if kind in ("clarify_science", "clarify_code", "blocked") else "clarify_science",
            message=text, asked_by=sender, model=model, attachments=attachments,
            reply_dir=reply_dir,
        )

        async def deliver(reply: str, reply_handles: tuple[str, ...], entry_kind: str) -> None:
            await self.deliver_reply(sender, reply, handles=reply_handles, kind=entry_kind,
                                     msg_id=f"{ANSWER_PREFIX}{query.id}")

        self.ask_human(query, deliver=deliver, receipt_source=receipt_source)
        self._open_human[sender] = self._open_human.get(sender, 0) + 1
        await self._record(
            "channel.message", level=3, actor=sender,
            summary=f"{sender} → human: {query.headline}",
            data=question_line(query, attachments=[a.handle for a in attachments]),
        )
        sent = (
            "Sent to the human. Their reply arrives as a message; keep working, or call "
            "wait_for_reply when you need it before going on."
        )
        return sent + "".join(f"\n{p}" for p in problems), False

    async def deliver_reply(
        self, key: str, text: str, *, handles: tuple[str, ...] = (), kind: str = "reply",
        msg_id: str | None = None,
    ) -> None:
        """Hand the human's answer to ``key``'s query to its inbox (``kind="reply"``, or ``"notice"``
        when none came): one query fewer open for ``key``, and a seat that filed while the human
        was answering is resumed, reply-only, to read it. ``msg_id``: the put's id
        (``answer/<query id>`` for a query's answer, which closes the query on the ledger)."""
        self._open_human[key] = max(0, self._open_human.get(key, 0) - 1)
        self.run_control.add_steer(key, text, sender=HUMAN, kind=kind, handles=handles, msg_id=msg_id)
        seat = self._seats.get(key)
        if (
            kind == "reply"
            and seat is not None
            and not self._busy(key)
            and getattr(seat, "has_kept_turn", lambda: False)()
        ):
            # The seat filed while the human was answering: the reply resumes it, reply-only.
            self._start_resume(key, seat, sender=HUMAN, waiting=[], notify=[])

    def ask_human(
        self,
        query: Any,
        *,
        deliver: Callable[[str, tuple[str, ...], str], Awaitable[None]],
        receipt_source: str | None = None,
    ) -> None:
        """Await the human's answer to ``query`` in the background and hand it to ``deliver``.

        ``deliver(text, file_handles, kind)`` receives ``kind="reply"`` for an answer and
        ``kind="notice"`` when none came (timeout, channel fault). Raises
        :class:`HumanInputRequired` at once when no human is attending, so a caller that must
        classify an unattended run (the coder's MCP tool) still can.
        """
        if self.human_handler is None:
            raise HumanInputRequired(query.headline)
        task = asyncio.create_task(self._await_human(query, deliver, receipt_source))
        self.run_control.register_background(task)

    async def _await_human(
        self,
        query: Any,
        deliver: Callable[[str, tuple[str, ...], str], Awaitable[None]],
        receipt_source: str | None,
    ) -> None:
        try:
            response = await resolve_human(self.human_handler, query)
        except asyncio.CancelledError:
            raise
        # Each outcome reaches the asker's inbox before the line that closes the query (step 5 R2c):
        # the put (``answer/<query id>``) closes it on the ledger too, so a crash between leaves the
        # answer pending, and a crash before it leaves the query open (told at the resume).
        except TimeoutError:
            await deliver(
                "The human did not reply within the response window. Carry on with what you "
                "have and say plainly what stayed open.", (), "notice",
            )
            await self._record(
                "channel.reply.timeout", level=3, actor=query.asked_by,
                summary=f"no human reply to {query.asked_by} within the response window",
                data={"query_id": query.id},
            )
            return
        except Exception as exc:  # noqa: BLE001 — a broken channel is a fault the sender hears
            await deliver(f"The human channel failed: {exc}. No answer arrived.", (), "notice")
            await self._record(
                "channel.reply.error", level=2, actor=query.asked_by,
                summary=f"the human channel failed for {query.asked_by}: {exc!r}",
                data={"query_id": query.id, "error": repr(exc)},
            )
            return
        minted: list[str] = []
        if response.attachments and self.store is not None and receipt_source:
            from auto_research.hitl.attachments import mint_reply_attachments

            # The human's TEXT is a nudge and never a receipt; the files are the sender's own.
            receipts = mint_reply_attachments(
                self.store, source=receipt_source, response=response, parent=None
            )
            minted = [r.handle for r in receipts]
        parts = [response.answer or "(the human sent no text)"]
        if minted:
            parts.append("Files the human sent (your receipts; see them with view_receipt): "
                         + ", ".join(minted))
        parts.extend(f"({note})" for note in getattr(response, "notes", ()) or ())
        await deliver("\n\n".join(parts), tuple(minted), "reply")
        await self._record(
            "channel.reply", level=3, actor=query.asked_by,
            summary=f"human → {query.asked_by}: {_cap(response.answer or '', 80)}",
            data=reply_line(query.id, response, files=minted),
        )

    # ── resuming a dormant seat ──────────────────────────────────────────────
    def wake(self, key: str, entries: Iterable[tuple[str, str]]) -> None:
        """Resume ``key`` to read texts put back in its inbox when its turn filed (D5).

        ``entries`` are ``(sender, kind)`` of the texts that arrived during the batch that held an
        accepted ``turn_end``: drained, never shown, re-queued by the loop. A seat's message, the
        human's reply or a steer wakes the now-idle seat the way a text to an idle seat does
        (``_resume_waiting``); a notice, or a coder's text (it belongs to the authoring turn),
        waits for the seat's next turn. A seat whose resume is still ending is re-checked when it
        ends, so nothing waits in an inbox nobody reads.
        """
        if any(self._wakes(sender, kind) for sender, kind in entries):
            self._resume_waiting(key)

    def restart(self, key: str) -> None:
        """At a resumed run's start (step 5 R2h; R1 §2 step 8), once the inboxes are restored: a seat
        whose resume of its kept turn the run stopped in (``unfinished_turn``) goes on with it, in the
        background; a seat stopped in another turn is left to the caller that re-issues it; any other
        is resumed when its inbox holds a text that wakes it and it has a kept turn
        (:meth:`_resume_waiting`), as a text reaching an idle seat does. The seats whose texts the
        stopped resume was shown wait for it again and hear how it ended, as they did before."""
        seat = self._seats.get(key)
        if seat is None or self._busy(key) or self.stopped_by(key) is not None:
            return  # live, stopped in a turn its caller re-issues (``_busy``), or ended by a parent's stop
        unfinished = getattr(seat, "unfinished_turn", lambda: None)()
        if unfinished is None:
            self._resume_waiting(key)
        else:  # a resume of its kept turn
            seats = [s for s in unfinished.senders if s in self._seats and s != key]
            self._start_resume(key, seat, sender=seats[0] if seats else HUMAN, waiting=seats, notify=seats)

    def _wakes(self, sender: str, kind: str) -> bool:
        return kind in WAKING_KINDS and (sender == HUMAN or sender in self._seats)

    def _resume_waiting(self, key: str) -> None:
        """Start one resume of an idle ``key`` whose inbox holds a text that wakes it.

        One resume reads them all. A sending seat still in its own turn waits for it like any
        sender (``register_resumed``); one that has finished only gets the end notice, so two idle
        seats never wait on each other (board D7). A no-op when the seat is busy (its loop, or a
        starting resume, reads the inbox), has no kept turn, or holds nothing that wakes it.
        """
        seat = self._seats.get(key)
        waiting = [e for e in self.run_control.peek_inbox(key) if self._wakes(e.sender, e.kind)]
        if (
            seat is None
            or not waiting
            or self.stopped_by(key) is not None
            or self._busy(key)
            or not getattr(seat, "has_kept_turn", lambda: False)()
        ):
            return
        named = list(dict.fromkeys(e.sender for e in waiting))
        seats = [s for s in named if s in self._seats and s != key]
        label = seats[0] if seats else HUMAN
        self._start_resume(
            key, seat, sender=label,
            waiting=[s for s in seats if self.run_control.is_live(s)], notify=seats,
        )

    def _start_resume(
        self, key: str, seat: Seat, *, sender: str, waiting: list[str], notify: list[str]
    ) -> None:
        """Start one resume of ``key``: marked busy at once, so a text arriving before its loop
        is live joins the inbox it reads. Each seat in ``waiting`` waits for it in its own
        ``turn_end``; with none it runs in the background. ``notify`` hears how it ended."""
        self._resuming.add(key)
        task = asyncio.create_task(self._resume(sender, key, seat, notify=notify))

        def ended(t: asyncio.Task) -> None:
            if t.cancelled():
                if self.stopped_by(key) is not None:
                    # Cancelled by a parent's stop, maybe before its first step (whose ``finally`` then
                    # never ran): no resume of the seat follows, so its busy mark goes with it.
                    self._resuming.discard(key)
                    self._tell_stopped(key, notify)
            else:
                # A resume that fails the run re-raises (D6); its exception reached the run through
                # `RunControl.fail`, so it is read here rather than left for the loop to warn about.
                t.exception()

        task.add_done_callback(ended)
        for waiter in waiting:
            self.run_control.register_resumed(waiter, key, task)
        if not waiting:
            self.run_control.register_background(task, seat=key)

    async def _resume(
        self, sender: str, key: str, seat: Seat, *, notify: Iterable[str] | None = None
    ) -> None:
        failure: BaseException | None = None
        # A resume of a filed answer to a job (row RC2): its exhaustion is that job's failure (ruling Q1,
        # 2026-11-24), told to the sender in the ruled words, never the run's end.
        answering = bool(getattr(seat, "kept_answer", lambda: False)())
        try:
            await self._record(
                "channel.resume", level=3, actor=key,
                summary=f"{key} resumed to read a message from {sender}",
                data={"seat": key, "from": sender},
            )
            try:
                await seat.resume()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — the resumed turn's failure is the sender's news
                from auto_research.agents.roles import ReactBudgetExhausted
                from auto_research.guard.channel import spawned_parent

                exhausted = isinstance(exc, ReactBudgetExhausted)
                if exhausted and getattr(seat, "_kept_turn", None) is not None:
                    seat._kept_turn = None  # an exhausted turn is never resumed again
                if exhausted and spawned_parent(seat) is None and not answering:
                    # Ruling D6: a resumed turn that runs out of its caps ends the run, as a fresh
                    # turn's does (§2b, §9.3.8). Nothing is kept for the seat; the run task is
                    # cancelled with this as its failure, and the task fails with it too.
                    await self._record(
                        "channel.resume.exhausted", level=1, actor=key,
                        summary=f"{key}'s resumed turn exhausted its caps — the run ends",
                        data={"seat": key, "from": sender, "error": repr(exc)},
                    )
                    self.run_control.clear_inbox(key, reason="its resumed turn exhausted its caps")
                    if getattr(seat, "_kept_turn", None) is not None:
                        seat._kept_turn = None  # an exhausted turn is never resumed again
                    self.run_control.fail(exc)
                    raise
                await self._record(
                    "channel.resume.error", level=1, actor=key,
                    summary=f"{key}'s resumed turn failed: {exc!r}",
                    data={"seat": key, "from": sender, "error": repr(exc)},
                )
                outcome = f"{key}'s resumed turn failed ({type(exc).__name__}: {exc})."
                if exhausted and answering:
                    from auto_research.units.spawn import out_of_turns

                    outcome = out_of_turns(key, self._seats.get(sender))
                failure = exc
            else:
                await self._record(
                    "channel.resume.end", level=3, actor=key,
                    summary=f"{key} ended its resumed turn", data={"seat": key, "from": sender},
                )
                outcome = f"{key} ended its resumed turn."
        finally:
            self._resuming.discard(key)
        from auto_research.harness.loop import HarnessFault

        recipients = list(notify if notify is not None else [sender])
        from auto_research.agents.roles import ReactBudgetExhausted
        from auto_research.guard.channel import _parent_of, spawned_parent

        if (isinstance(failure, HarnessFault) and failure.noticed is None) or (
                isinstance(failure, ReactBudgetExhausted) and spawned_parent(seat) is not None):
            # A harness fault the seat's own notice told nobody of reaches its parent too (§9.3.8); a
            # spawned unit's exhausted turn is its own failure, told to its parent (ruling 2026-11-23).
            parent = _parent_of(seat)
            if parent is not None and parent not in recipients:
                recipients.append(parent)
        for recipient in recipients:
            # A harness fault whose notice to this recipient is already on the record (told, or recorded for
            # the UI) gets no second one (one record per fault, row T4).
            if isinstance(failure, HarnessFault) and failure.noticed == recipient:
                continue
            if recipient in self._seats:
                self.run_control.add_steer(recipient, outcome, sender=key, kind="notice")
            elif recipient == HUMAN and isinstance(failure, HarnessFault):
                if await self._notify_human(outcome):
                    from auto_research.hitl.edge import channel_notify

                    failure.noticed = HUMAN
                    if failure.told is None and channel_notify(self.human_handler) is not None:
                        failure.told = HUMAN  # a channel posted it: the human was told
        # A text that reached the seat as this resume filed, or after its loop ended, is read now.
        self._resume_waiting(key)

    def _tell_stopped(self, key: str, recipients: Iterable[str]) -> None:
        """A resume of ``key`` cancelled by a parent's stop of it (``units.spawn.Spawner.stop``): each seat
        it was resumed for hears how it ended, once, as it would of a resume that ended (a cancel by the
        run's own stop tells nobody: the run is ending). Read when the cancelled task is done
        (:meth:`_start_resume`), so a resume cancelled before its first step tells them too."""
        by = self.stopped_by(key)
        if by is None:
            return
        for recipient in dict.fromkeys(recipients):
            if recipient == key or recipient not in self._seats or self.stopped_by(recipient) is not None:
                continue  # a seat the same stop ended reads nothing more
            self.run_control.add_steer(
                recipient, f"{key}'s resumed turn ended: {'you' if recipient == by else by} stopped it.",
                sender=key, kind="notice",
            )

    async def record_message(
        self, sender: str, to: str, text: str, *, route: str, is_error: bool = False
    ) -> None:
        """Ledger a text the router did not route itself (the lead's to its coder)."""
        await self._record(
            "channel.message", level=4, actor=sender,
            summary=f"{sender} → {to} ({route}): {_cap(text, 80)}",
            data={"from": sender, "to": to, "route": route, "text": text,
                  "is_error": is_error},
        )

    # ── a resumed run's open questions (step 5 R2c) ──────────────────────────
    async def tell_unanswered(self, queries: Iterable["OpenQuery"]) -> list[str]:
        """Tell each asker that its question to the human went unanswered because the run stopped
        (:func:`open_queries`): a notice in its inbox (id ``unanswered/<query id>``, so a second
        resume tells it once), then ``channel.reply.unanswered``, which closes the query on the
        ledger. Nothing is posted to the human again: a reply sent while the run was down reached
        nothing (ruling 2026-11-23). A launch ping (asked by :data:`PREFLIGHT`, no unit) is left to the
        resume's own ping, which closes it before asking (``hitl.resolve.make_human_channel_check``; the
        rows read here predate that close). Returns the askers told."""
        told: list[str] = []
        for query in queries:
            if query.asked_by == PREFLIGHT:  # the launch ping is no unit: the resume's own ping closes it
                continue
            text = (
                f"Your question to the human, sent at {query.asked_at}, was not answered: the run "
                f"stopped before a reply came. Your question was: \"{_cap(query.text, 300)}\". Ask "
                'again with message(to="human") if you still need the answer.'
            )
            if self.run_control.add_steer(query.asked_by, text, sender="runtime", kind="notice",
                                          msg_id=f"unanswered/{query.query_id}"):
                told.append(query.asked_by)
            await self._record(
                "channel.reply.unanswered", level=3, actor=query.asked_by,
                summary=f"{query.asked_by} told its question went unanswered when the run stopped",
                data={"query_id": query.query_id},
            )
        return told

    # ── plumbing ─────────────────────────────────────────────────────────────
    async def _notify_human(self, text: str) -> bool:
        """A notice to the human on the connector (``notify``); whether it is on the record (posted, or
        recorded for the UI). A connector without one, or one that raises, is recorded
        (``channel.notice.error``), never the resume's failure. A human edge whose channel posts nothing
        records the notice for the UI (its ``hitl.notice`` line, the one record; ruling 5, row T4): nobody is
        told, and no error is recorded."""
        notify = getattr(self.human_handler, "notify", None)
        try:
            if notify is None:
                raise RuntimeError("the connector cannot post a notice")
            result = notify(text)
            if asyncio.iscoroutine(result):
                await result
        except Exception as exc:  # noqa: BLE001 — the fault is the news; a failed notice is recorded
            await self._record(
                "channel.notice.error", level=2, actor=HUMAN,
                summary=f"a notice to the human was not delivered: {exc!r}",
                data={"text": text, "error": repr(exc)},
            )
            return False
        return True

    async def _mirror(self, text: str) -> None:
        """A seat-to-seat text mirrored to the human's channel, straight to the channel's ``notify``: no
        ``hitl.notice`` line (the UI shows ``channel.message``; ruling 5)."""
        from auto_research.hitl.edge import channel_notify

        notify = channel_notify(self.human_handler) if self.mirror else None
        if notify is None:
            return

        async def _post() -> None:
            try:
                result = notify(text)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as exc:  # noqa: BLE001 — a mirror is a courtesy, never a failure
                await self._record(
                    "channel.mirror.error", level=4, actor=HUMAN,
                    summary=f"mirror post failed: {exc!r}", data={"error": repr(exc)},
                )

        self.run_control.register_background(asyncio.create_task(_post()))

    async def _record(
        self, event: str, *, level: int, actor: str, summary: str, data: dict | None = None
    ) -> None:
        if self.monitor is None:
            return
        try:
            await self.monitor.record(
                "channel", event, level=level, summary=summary, actor=actor, data=data or {}
            )
        except Exception:  # noqa: BLE001 — the ledger never breaks the channel
            pass


def _cap(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


# ── open human questions at a resume (step 5 R2c; design R1 §1, the channel's row) ──────────────

#: The lines that close a question to the human: its reply, its timeout, its channel's fault, and
#: the notice a resumed run gave its asker (:meth:`SeatRouter.tell_unanswered`); an ``inbox.put`` of
#: id ``answer/<query id>`` (the answer or notice in the asker's inbox, put before those lines) too.
QUERY_CLOSED = frozenset({"channel.reply", "channel.reply.timeout", "channel.reply.error",
                          "channel.reply.unanswered"})
#: The inbox id prefix of a query's answer (``answer/<query id>``).
ANSWER_PREFIX = "answer/"


@dataclass(frozen=True)
class OpenQuery:
    """A seat's question to the human the run's ledger holds no answer for: the run stopped while
    the human was being asked. ``asked_at``: when it was sent (the ledger's time, UTC)."""

    query_id: str
    asked_by: str
    text: str
    asked_at: str


def open_queries(rows: Iterable[Mapping[str, Any]]) -> list[OpenQuery]:
    """The seats' questions to the human (``channel.message`` to ``human``) no closing line
    (:data:`QUERY_CLOSED`) answers, in the order they were sent, from the run's ledger rows
    (``monitor.events.read_rows``). A coder's question (``coder.ask_human``) is not one: its coding
    session is reset at an incident. Reads only; the resume sequence tells each asker
    (:meth:`SeatRouter.tell_unanswered`)."""
    asked: dict[str, OpenQuery] = {}
    for row in rows:
        event, data = row.get("event"), row.get("data") or {}
        if not isinstance(data, Mapping):
            continue
        if event == "inbox.put" and str(data.get("msg_id") or "").startswith(ANSWER_PREFIX):
            asked.pop(str(data["msg_id"])[len(ANSWER_PREFIX):], None)
            continue
        if not data.get("query_id"):
            continue
        query_id = str(data["query_id"])
        if event == "channel.message" and data.get("to") == HUMAN:
            asked[query_id] = OpenQuery(query_id, str(data.get("from") or row.get("actor") or ""),
                                        str(data.get("text") or ""), _utc(row.get("created_at")))
        elif event in QUERY_CLOSED:
            asked.pop(query_id, None)
    return list(asked.values())


def _utc(value: Any) -> str:
    from datetime import UTC, datetime

    try:
        return datetime.fromisoformat(str(value)).astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    except ValueError:
        return "an unrecorded time"


__all__ = ["ANSWER_PREFIX", "HUMAN", "OpenQuery", "PREFLIGHT", "QUERY_CLOSED", "SeatRouter", "StoppedSeat", "open_queries", "question_line", "reply_line"]

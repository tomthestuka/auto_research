"""The run view folded from a run's ledger rows (step 6b, rows S1, S1c, S1d; contract C).

:class:`RunView` is the UI's only ledger logic: rows in (dicts as ``monitor.events.read_rows`` yields
them), view updates out (:class:`~ui.server.models.StreamEvent`), the same for a live run read in
batches and for a replay. It imports nothing from ``auto_research``: the event names and data keys it
reads are production's ledger lines (``monitor/DOCS.md``), named here once.

What it keeps per row: the unit tree (``unit.spawn`` opens an instance; its status from the turn,
``wait_for_reply``, stop and end lines, and a dead run's working or waiting units read stopped; its
spend from ``cost.call``), the run (its state from its ``run.end`` lines as ``run_access.run_summary``
reads them, its spend from the row's ``cost_usd_total``) and the conversation with the human (questions and
their closers, reports, replies, notices). After each row every entity the row touched is rebuilt and
sent only if it changed, stamped with that row's sequence, so any cut of the rows folds to the same
snapshot."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from ui.server.models import (
    Activity,
    ConversationEntry,
    LaunchCheck,
    LaunchUpdate,
    LinkActivity,
    LinkBrief,
    LinkEntry,
    LinkSubmission,
    LinkUpdate,
    RunUpdate,
    Segment,
    StopStep,
    StopUpdate,
    StreamEvent,
    PlainSegment,
    UnitSteer,
    UnitUpdate,
)

#: The human's address on the channel (``hitl.router.HUMAN``).
HUMAN = "human"
#: The inbox id prefix of a question's answer, which closes it (``hitl.router.ANSWER_PREFIX``).
ANSWER_PREFIX = "answer/"
#: Lines that close a question to the human (``hitl.router.QUERY_CLOSED``).
QUESTION_CLOSERS = frozenset({"channel.reply", "channel.reply.timeout", "channel.reply.error",
                              "channel.reply.unanswered"})
#: The line a run's process writes last, ``{status, error?}`` (``monitor.events.RUN_END``, step 6b row L).
RUN_END = "run.end"
#: The ``run.end`` statuses that decide the run's state (``monitor.events.END_STATUSES`` but ``refused``:
#: an attempt refused before it ran leaves the run as its last other end says).
END_STATES = frozenset({"finished", "stopped", "failed"})
#: The line a run's launch records first (``graph.router.RUN_START``): a run every end of which was
#: refused reads as its process does (``running`` or ``died``) once it had started, ``failed`` (refused at
#: launch) otherwise.
RUN_START = "run.start"
#: The line a resume records once it restored the run (``graph.router``); its own ``run.start`` repeats the launch.
RUN_RESUME = "run.resume"
#: The line a refused resume records (``graph.runtime``); its summary is the run's own words, "Resume refused: why".
RUN_RESUME_REFUSED = "run.resume.refused"
#: The lines that end the human's hold on a sent report without a reply to discuss (``graph.router``).
REPORT_NOTICES = frozenset({"run.human.timeout", "run.human.unattended"})
#: ``unit.end`` reasons the fold reads (``graph.runtime``).
RUN_STOPPED, RUN_FAILED = "the run was stopped", "the run failed"
#: ``unit.end`` reasons of a run that ended around its units: a turn still open (no turn end, a cancel
#: writes none) reads stopped by nobody (main's round-2 ruling 4).
RUN_ENDED = frozenset({"the run ended", "the run's setup failed"})
#: The role the coding pipeline books its coder's calls under, on the holder's instance (``cost.call``'s
#: ``data.role``): they belong to the link, not to the holder's model.
CODER_ROLE = "coder"
#: The coding pipeline's lines a link is folded from (``units.pipeline``, ``sandbox.merge_flow``); each carries the
#: link's ``group`` and ``brief_id`` (the session's tagging monitor), the session's also its ``link`` number.
LINK_OPEN, LINK_REOPEN, LINK_CLOSED, CHAIN_STOPPED = ("pipeline.link.open", "pipeline.link.reopen",
                                                      "analyst.tool.link_record", "pipeline.chain.stopped")
#: The tool whose call files a holder's coding links, ``{links: [brief, ...]}`` (``units.pipeline``).
AUTHOR_CHAIN = "author_chain"
#: A unit's model call of a tool, ``<role>.<phase>.tool_call`` with ``{tool, tool_call_id, args}`` (``args`` its
#: arguments as a JSON string; ``harness.loop.TOOL_CALL_EVENT``).
TOOL_CALL_SUFFIX = ".tool_call"
#: The line a holder writes before each ``author_chain`` call runs, ``{call, first}``: the call's id and the number its
#: first brief takes (``units.pipeline.FILING_EVENT``).
FILING_EVENT = "pipeline.chain.filing"
#: A brief's id, ``spec<n>``: ``n`` its place in the holder's turn (``units.pipeline.Chain``).
BRIEF_ID = re.compile(r"spec(\d+)")
#: What a call id is made of in a group's name (``sandbox.merge_queue.link_name``: anything else becomes ``_``).
_NOT_NAME = re.compile(r"[^A-Za-z0-9._-]")
#: The coder's own lines of a link: each moves the link's ``last_seq``.
CODER_LINES = frozenset({"coder.text", "coder.tool_use", "coder.tool_result"})
#: Why a submission past the gate was never judged once the next one starts with no co-lead verdict for it.
UNREVIEWED = "the review ended without a verdict"
#: Link statuses no later line but a reopen changes (the link ended).
LINK_ENDED = frozenset({"committed", "closed", "stopped", "failed"})


def colead_of(holder: str, number: int) -> str:
    """The co-lead instance of ``holder``'s ``number``-th coding link of the run (``units.colead.colead_instance``)."""
    return f"{holder}_l{number}_colead"


def _segment(call: str) -> str:
    """A call id as the one path segment of the group it opens (``sandbox.merge_queue.link_name``)."""
    return _NOT_NAME.sub("_", str(call)).strip("._")[:120] or "link"


#: The tool whose call holds a unit waiting.
WAIT_TOOL = "wait_for_reply"
#: The front-ends a reply or command names (contract A).
SOURCES = frozenset({"ui", "telegram", "cli"})
#: Definitions shown as their own kind of node (ruling 7); every other is a team unit.
KINDS = {"overseer": "overseer", "colead": "colead"}
#: The commands a ``hitl.command`` line names (``hitl.commands.dispatch_command``; a bare ``/`` is ``help``).
COMMANDS = frozenset({"status", "steer", "announce", "stop", "help"})
STEER = "steer"
#: The human's words to the whole team (``hitl.commands.announce_command``): one human line in the thread; the
#: run's accepted reply is that line's outcome, read per unit among its steers (:data:`HUMAN_PUTS`), no line of its
#: own; a refused one (``accepted`` false) stands under it as the run's notice.
ANNOUNCE = "announce"
#: The inbox kinds a human put keeps among a unit's steers: a steer, and its copy of an announcement.
HUMAN_PUTS = frozenset({STEER, "announcement"})  # run_control.ANNOUNCEMENT
#: The line the run's notice to the human is recorded as (``hitl.edge``): the stop's landing checklist is one.
HITL_NOTICE = "hitl.notice"
#: A unit's inbox lines (``run_control.INBOX_PUT``, ``INBOX_SHOWN``, ``INBOX_CLEARED``): a put queues a text, a
#: shown line delivers it in a turn, a cleared line ends it undelivered.
INBOX_PUT, INBOX_SHOWN, INBOX_CLEARED = "inbox.put", "inbox.shown", "inbox.cleared"
#: A stop's states while the run still closes (the rest are final: the run ended, or a resume).
STOP_ACTIVE = frozenset({"requested", "stopping"})

_RUN = ("run", "")
_LAUNCH = ("launch", "")
_STOP = ("stop", "")
#: A launch check's line is ``preflight.<name>`` (``preflight.Preflight.run_checklist``); the checklist's tally is
#: ``preflight.summary``, ``{passed, total}``.
PREFLIGHT_PREFIX, PREFLIGHT_SUMMARY = "preflight.", "preflight.summary"
#: The ``run.end`` statuses that end a launch before its start (``monitor.events.END_STATUSES``).
LAUNCH_ENDED = frozenset({"refused", "failed"})


class RunView:
    """One run's view, folded from its ledger rows.

    ``segments`` turns a written text into its segments (production's citation parser and box code,
    ``run_access.segments``); it is called once per text, when the entry holding it is made or given
    new text. ``alive``: whether the run's process holds its lock. The run's state is
    ``run_access.run_summary``'s, read from the rows: a ledger whose last row is a ``run.end`` reads as its
    last ``run.end`` not ``refused`` (``failed`` with none, before any ``run.start``); any other reads
    ``running`` while ``alive``, else ``died`` (a resume's rows, ``run.resume`` among them, read running
    again). One difference, by design: a ledger whose last row is a ``run.end`` reads as its ends say
    whenever a process holds the lock (the one that wrote it, before its exit, or a resume that has not yet
    written), where ``run_summary`` reads ``running``."""

    def __init__(self, *, segments: Callable[[str], list[Segment]], alive: bool = True) -> None:
        self._segments = segments
        self._alive = alive
        self._decided: str | None = None  # the last deciding run.end's state
        self._closed = False  # whether the last row read is a run.end
        self._launched = False  # whether a run.start was read
        self._links: dict[str, dict[str, Any]] = {}  # link id -> its fields, in the order they opened
        self._coleads: dict[str, str] = {}  # a co-lead's instance -> its link's id
        self._opened: dict[str, int] = {}  # a holder -> the pipeline.link.open lines it wrote (its links' numbers)
        self._filings: dict[str, list[tuple[str, str, int]]] = {}  # a holder -> its filings: (segment, call, first)
        self._link_spend: dict[tuple[str, int], float] = {}  # (group, link number) -> its coder's booked spend
        self._launch: dict[str, Any] | None = None  # the launch before run.start (None before any row)
        self._stop: dict[str, Any] | None = None  # the person's stop: {state, steps}; None before one, after a resume
        self._cost = 0.0
        self._units: dict[str, dict[str, Any]] = {}  # in the order they opened
        self._spend: dict[str, float] = {}
        self._human_hold: str | None = None  # the root while the human holds its report
        self._entries: dict[int, dict[str, Any]] = {}  # entry seq -> its fields
        self._questions: dict[str, int] = {}  # query id -> entry seq
        self._reports: dict[int, int] = {}  # version -> entry seq
        self._shown: dict[tuple[str, Any], tuple[Any, int]] = {_RUN: (self._run(), 0)}
        self._at: str | None = None  # the ledger time of the last row applied
        self._since: dict[str, tuple[str, str | None]] = {}  # instance -> (status its rows give, when it began)
        self._steer_to: str | None = None  # the unit the last steer went to (its reply's line names none)
        self._steers: dict[str, dict[str, dict[str, Any]]] = {}  # instance -> msg id -> the human's steer, as put
        #: The sequence of the last row applied (0 before any).
        self.seq = 0

    # ── the API ──────────────────────────────────────────────────────────────────────────────

    def apply(self, rows: Iterable[Mapping[str, Any]]) -> list[StreamEvent]:
        """Fold one batch of rows; return the updates it made, in sequence order, then one
        ``activity`` per unit that wrote a row in it. A row at or below :attr:`seq` was applied
        already and is skipped."""
        events: list[StreamEvent] = []
        wrote: dict[str, int] = {}
        for row in rows:
            seq = row.get("sequence")
            if type(seq) is not int or seq <= self.seq:
                continue
            self.seq = seq
            self._at = str(row.get("created_at") or "") or None
            phase = self._phase()
            touched = self._fold(row)
            if self._phase() != phase:
                touched += [_RUN, *self._following_the_run()]
            events += self._send(touched, seq)
            actor = row.get("actor")
            if isinstance(actor, str):
                wrote[actor] = seq
        events += [StreamEvent(type="activity", seq=seq, data=Activity(instance=name, seq=seq))
                   for name, seq in wrote.items() if name in self._units]
        events.sort(key=lambda event: event.seq)
        return events

    def set_alive(self, alive: bool) -> list[StreamEvent]:
        """Whether the run's process is alive; the updates it made, at :attr:`seq`: the run, and when
        whether it runs or reads dead changed, every unit (``can_steer``, a dead run's working units
        ``stopped``) and every open question and report."""
        phase = self._phase()
        self._alive = alive
        touched = [_RUN]
        if self._phase() != phase:
            touched += self._following_the_run()
        return self._send(touched, self.seq)

    def snapshot(self) -> list[StreamEvent]:
        """The whole view: the run, the launch while the run has not started, every unit (parents before their
        children, siblings in the order they opened), every conversation entry in ledger order; each at the row it
        last changed on."""
        keys = [_RUN, *([_LAUNCH] if self._launch is not None and not self._launched else []),
                *(("unit", name) for name in self._tree()),
                *(("link", key) for key in self._links),
                *([_STOP] if self._stop is not None else []),
                *(("conversation", seq) for seq in sorted(self._entries))]
        return [StreamEvent(type=key[0], seq=self._shown[key][1], data=self._shown[key][0]) for key in keys]

    # ── folding one row ──────────────────────────────────────────────────────────────────────

    def _fold(self, row: Mapping[str, Any]) -> list[tuple[str, Any]]:
        """Fold ``row`` into the state; return the keys of what it may have changed."""
        event = str(row.get("event") or "")
        data = row.get("data") if isinstance(row.get("data"), Mapping) else {}
        actor = row.get("actor") if isinstance(row.get("actor"), str) else None
        touched: list[tuple[str, Any]] = []
        self._closed = event == RUN_END  # every other row reopens it: a resume's, or a refused attempt's
        if not self._launched:
            touched.append(_LAUNCH)
            self._launch_row(event, data)
        touched += self._link_row(event, data, actor)
        touched += self._stop_row(event, data, row)
        touched += self._steer_row(event, data)
        if event == RUN_START:
            if not self._launched:  # the run's first start; a resume's run.start repeats it and reads as none
                touched.append(self._entry(row, "run", sender="run", run="started", text=[]))
            self._launched = True
        total = row.get("cost_usd_total")
        if isinstance(total, (int, float)) and not isinstance(total, bool):
            self._cost = float(total)
            touched.append(_RUN)
        named = str(data.get("instance") or actor or "")
        unit = self._units.get(named)

        if event == "unit.spawn" and named:
            self._open(named, data, row)
            touched.append(("unit", named))
        elif event == "spawn.failed" and named:
            if unit is None and data.get("definition"):  # wired, then failed before it opened
                unit = self._open(named, data, row)
            if unit is not None:
                self._settle(unit, "failed")
                touched.append(("unit", named))
        elif event in ("unit.turn.start", "unit.turn.end") and actor in self._units:
            unit = self._units[actor]
            if event == "unit.turn.start":
                unit["turn_model"] = _text(data.get("model")) or unit["turn_model"]
                unit["runtime"] = _text(data.get("runtime")) or unit["runtime"]
            outcome = "working" if event == "unit.turn.start" else (
                "filed" if data.get("outcome") == "filed" else "failed")
            self._settle(unit, outcome)
            touched.append(("unit", actor))
        elif event.endswith((".tool_call", ".tool_result")) and data.get("tool") == WAIT_TOOL \
                and actor in self._units:
            self._units[actor]["waiting"] = event.endswith(".tool_call")
            touched.append(("unit", actor))
        elif event == "unit.stop" and unit is not None:
            unit.update(status="stopped", stopped_by=data.get("by"), final=True, waiting=False)
            touched.append(("unit", named))
        elif event == "unit.end" and unit is not None:
            shown = self._held(named)
            reason = data.get("reason")
            if reason == RUN_STOPPED and shown not in ("filed", "failed", "stopped"):
                unit.update(status="stopped", stopped_by=None, resumes=unit["status"])
            elif reason == RUN_FAILED and shown in ("working", "waiting"):
                unit.update(status="failed", resumes=unit["status"])
            elif reason in RUN_ENDED and shown in ("working", "waiting"):
                unit.update(status="stopped", stopped_by=None, resumes=unit["status"])
            unit["waiting"] = False
            if self._human_hold == named:
                self._human_hold = None
            touched.append(("unit", named))
        elif event == "session.open" and actor in self._units:
            self._units[actor]["runtime"] = _text(data.get("runtime")) or self._units[actor]["runtime"]
            touched.append(("unit", actor))
        elif event == "cost.call" and isinstance(data.get("instance"), str):
            booked = self._units.get(data["instance"])
            if booked is not None and data.get("role") != CODER_ROLE:  # a coder's calls are its link's
                booked["provider"] = _text(data.get("provider")) or booked["provider"]
                booked["booked_model"] = _text(data.get("model")) or booked["booked_model"]
            spent = data.get("total_cost_usd")
            if isinstance(spent, (int, float)) and not isinstance(spent, bool):
                self._spend[data["instance"]] = self._spend.get(data["instance"], 0.0) + float(spent)
            touched.append(("unit", data["instance"]))
        elif event == RUN_END:
            status = data.get("status")
            if status != "refused":  # run_access reads a missing status as failed; production writes no other
                self._decided = status if isinstance(status, str) and status in END_STATES else "failed"
                touched.append(self._entry(row, "run", sender="run", run=self._decided, text=[]))
            touched.append(_RUN)
        else:
            touched += self._converse(event, data, actor, row)
        return [key for key in touched if key[0] != "unit" or key[1] in self._units]

    def _steer_row(self, event: str, data: Mapping[str, Any]) -> list[tuple[str, Any]]:
        """Fold an inbox line into the human's steers to the unit it names (``to``); return the unit's key.
        A put from the human of kind steer or announcement (:data:`HUMAN_PUTS`) opens one queued, its kind
        kept (a put of an id it holds, a ``requeued`` one, queues it again); a shown line delivers the ids it
        names in its ``turn``; a cleared line ends them not delivered with its ``reason``. Every other text an
        inbox takes is not the human's and is not kept."""
        to = data.get("to")
        if event not in (INBOX_PUT, INBOX_SHOWN, INBOX_CLEARED) or not isinstance(to, str):
            return []
        steers = self._steers.setdefault(to, {})
        if event == INBOX_PUT:
            msg_id = _text(data.get("msg_id"))
            if msg_id is None or data.get("from") != HUMAN or data.get("kind") not in HUMAN_PUTS:
                return []
            steer = steers.setdefault(msg_id, {"msg_id": msg_id, "text": str(data.get("text") or ""),
                                               "sent_at": self._at, "kind": data["kind"]})
            steer.update(state="queued", state_at=None, turn=None, reason=None)
            return [("unit", to)]
        named = [steers[i] for i in data.get("msg_ids") or () if isinstance(i, str) and i in steers]
        for steer in named:
            if event == INBOX_SHOWN:
                steer.update(state="delivered", state_at=self._at, turn=_text(data.get("turn")))
            else:
                steer.update(state="not_delivered", state_at=self._at, reason=_text(data.get("reason")))
        return [("unit", to)] if named else []

    def _link_row(self, event: str, data: Mapping[str, Any], actor: str | None) -> list[tuple[str, Any]]:
        """Fold a coding pipeline line into its link; return the keys it changed. A link is identified by the
        ``group`` and ``brief_id`` every line of its session carries."""
        if event == RUN_RESUME:  # the gates a restart runs on a link that waited to land come before its restore line
            for link in self._links.values():
                link["restoring"] = True
            return []
        if event == "cost.call":
            group, number = data.get("group"), data.get("link")
            spent = data.get("total_cost_usd")
            if data.get("role") != CODER_ROLE or not isinstance(group, str) or type(number) is not int \
                    or not isinstance(spent, (int, float)) or isinstance(spent, bool):
                return []
            self._link_spend[(group, number)] = self._link_spend.get((group, number), 0.0) + float(spent)
            return [("link", key) for key, link in self._links.items()
                    if (link["group"], link["tag"]) == (group, number)]
        if event == CHAIN_STOPPED:
            groups = data.get("groups") if isinstance(data.get("groups"), list) else []
            stopped = [key for key, link in self._links.items()
                       if link["group"] in groups and link["status"] not in LINK_ENDED]
            for key in stopped:
                self._links[key]["status"] = "stopped"
                _unjudged(self._links[key]["submissions"], f"stopped by {_text(data.get('by')) or 'nobody'}")
            return [("link", key) for key in stopped]
        if event == FILING_EVENT and actor and data.get("call") is not None:
            call = str(data["call"])
            self._filings.setdefault(actor, []).append((_segment(call), call, _count(data.get("first")) or 1))
            return []
        group, brief = data.get("group"), data.get("brief_id")
        if not isinstance(group, str) or not isinstance(brief, str):
            return []
        key = f"{group}#{brief}"
        if event == LINK_OPEN:
            holder = _text(data.get("holder")) or actor or ""
            self._opened[actor or ""] = number = self._opened.get(actor or "", 0) + 1
            call, index = self._filed_by(actor or holder, group, brief)
            self._links[key] = {"group": group, "holder": holder, "number": number, "tag": None, "tool": None,
                                "toolkit": _text(data.get("toolkit")), "coder": _text(data.get("coder")),
                                "runtime": None, "status": "coding", "submissions": [], "commit": None, "call": call,
                                "brief_index": index, "last_seq": None, "restoring": False}
            self._coleads[colead_of(holder, number)] = key
            return [("link", key), ("unit", colead_of(holder, number))]
        link = self._links.get(key)
        if link is None:
            return []
        touched: list[tuple[str, Any]] = [("link", key)]
        status, submissions = link["status"], link["submissions"]
        open_now = status not in LINK_ENDED
        if event in CODER_LINES:
            link["last_seq"] = self.seq
        elif event == "coder.session_start":
            link["tag"] = data["link"] if type(data.get("link")) is int else link["tag"]
            link["tool"] = _text(data.get("tool")) or link["tool"]
            link["runtime"] = _text(data.get("runtime")) or link["runtime"]
            if status != "committed":  # a link a stop ended is restored by a new session of the same link
                link["status"] = "coding"
        elif event == LINK_REOPEN:
            link["restoring"] = False
            outcome = data.get("outcome")
            if outcome == "adopted":
                link.update(status="committed", commit=_text(data.get("sha")) or link["commit"])
            elif outcome == "failed" and status != "committed":
                link["status"] = "closed"
            elif status != "committed":
                link["status"] = "coding"
        elif event == "coder.ci.start" and open_now:
            link["status"] = "checking"
        elif event == "coder.ci.result" and status == "checking":
            link["status"] = "coding"
        elif event in ("gate.start", "gate.result") and link["restoring"] and submissions \
                and submissions[-1]["review"] == "approved":
            # a restart's gate on the tree that waited to land judges the submission the co-lead approved again
            if event == "gate.start":
                link["status"] = "checking" if open_now else status
            else:
                passed = data.get("passed") is True
                submissions[-1].update(gate="passed" if passed else "rejected", failing=[] if passed else
                                       [str(c) for c in data.get("failing_checks") or () if c])
                if open_now:
                    link["status"] = "reviewing" if passed else "coding"
        elif event == "gate.start" and open_now:
            link["status"] = "checking"
            _next_submission(submissions)
        elif event == "gate.result":
            _next_submission(submissions)
            passed = data.get("passed") is True
            failing = [str(c) for c in data.get("failing_checks") or () if c]
            reason = str(data.get("reason") or "").strip().splitlines()
            submissions[-1].update(gate="passed" if passed else "rejected",
                                   failing=[] if passed else failing or reason[:1])
            if open_now:
                link["status"] = "reviewing" if passed else "coding"
        elif event == "review.result":
            if not submissions or submissions[-1]["review"] is not None or submissions[-1]["gate"] != "passed":
                submissions.append(_submission(len(submissions) + 1))
            approved = data.get("approved") is True
            submissions[-1].update(review="approved" if approved else "rejected", unjudged=None,
                                   issues=[] if approved else [str(i) for i in data.get("issues") or () if i])
            if open_now:
                link["status"] = "reviewing" if approved else "coding"
        elif event == "commit":
            link.update(status="committed", commit=_text(data.get("commit_sha")) or link["commit"])
        elif event == "coder.start_failed" and open_now:
            link["status"] = "failed"
            cause = _text(data.get("error")) or "no cause recorded"
            _unjudged(submissions, f"the coding program did not start: {cause}")
        elif event == LINK_CLOSED:
            if data.get("status") == "committed":
                link.update(status="committed", commit=link["commit"] or _text(data.get("commit_sha")))
                return touched
            if open_now:
                link["status"] = "stopped" if data.get("status") == "stopped" else "closed"
            ended = _text(data.get("status")) or "closed"
            _unjudged(submissions, _text(data.get("reason")) or f"the link ended {ended}")
        else:
            return []
        return touched

    def _filed_by(self, holder: str, group: str, brief: str) -> tuple[str | None, int | None]:
        """The ``author_chain`` call that filed the brief of the link ``group`` opens, and the brief's index in its
        ``links``: the holder's latest filing whose call names the group (its segment, ``.<k>`` for the k-th group a
        call opens), and the brief's number less the one the call's first brief took."""
        segment = group[len(holder) + 1:] if group.startswith(f"{holder}/") else ""
        for named, call, first in reversed(self._filings.get(holder, [])):
            rest = segment[len(named):]
            if segment.startswith(named) and (not rest or (rest[0] == "." and rest[1:].isdigit())):
                number = BRIEF_ID.fullmatch(brief)
                return call, int(number[1]) - first if number and int(number[1]) >= first else None
        return None, None

    def _stop_row(self, event: str, data: Mapping[str, Any], row: Mapping[str, Any]) -> list[tuple[str, Any]]:
        """Fold a row into the person's stop; return the keys it changed. A /stop sent while one is still
        closing adds nothing (production accepts it as already stopping, no news). The rows a stop reads (units
        ending, a pipeline closed, the run's notice) count only while it closes; the run's end closes it, whatever
        status ended the run (a failure or a finish the stop met), but an end a resume attempt refused."""
        stop = self._stop
        active = stop is not None and stop["state"] in STOP_ACTIVE
        step: dict[str, Any] = {"kind": None, "at": str(row.get("created_at") or ""), "text": None, "unit": None,
                                "source": None}
        if event == "hitl.command" and _command(data) == "stop":
            if active:
                return []
            self._stop = {"state": "requested", "steps": [{**step, "kind": "requested", "source": _source(data)}]}
            return [_STOP]
        if event == RUN_RESUME:
            self._stop = None
            return [_STOP] if stop is not None else []
        if stop is None:
            return []
        if event == "hitl.command.reply" and _command(data) == "stop" and stop["state"] == "requested":
            stop.update(state="stopping", steps=[*stop["steps"], {**step, "kind": "accepted",
                                                                   "text": _text(data.get("reply"))}])
        elif event == "unit.end" and active:
            stop["steps"] = [*stop["steps"], {**step, "kind": "unit_ended", "unit": _text(data.get("instance")),
                                               "text": _text(data.get("reason"))}]
        elif event == CHAIN_STOPPED and active:
            stop["steps"] = [*stop["steps"], {**step, "kind": "link_closed", "unit": _text(data.get("holder")),
                                               "text": _text(row.get("summary"))}]
        elif event == HITL_NOTICE and active:
            stop["steps"] = [*stop["steps"], {**step, "kind": "notice", "text": _text(data.get("text"))}]
        elif event == RUN_END and active and data.get("status") != "refused":
            stop.update(state="stopped" if data.get("status") == "stopped" else "ended",
                        steps=[*stop["steps"], {**step, "kind": "ended", "text": _text(data.get("error"))}])
        else:
            return []
        return [_STOP]

    def _launch_row(self, event: str, data: Mapping[str, Any]) -> None:
        """Fold a row read before the run's first ``run.start`` into the launch: any row after a refused end is a
        launch again (fresh checks), a check or the tally lands, an end that refused or failed it closes it, and
        the start marks it started."""
        launch = self._launch
        if launch is None or (launch["state"] == "refused" and event != RUN_END):
            launch = self._launch = {"state": "starting", "checks": [], "passed": None, "total": None,
                                     "error": None}
        if event == RUN_START:
            launch["state"] = "started"
        elif event == PREFLIGHT_SUMMARY:
            launch.update(state="checking", passed=_count(data.get("passed")), total=_count(data.get("total")))
        elif event.startswith(PREFLIGHT_PREFIX):
            launch["state"] = "checking"
            launch["checks"] = [*launch["checks"], _check(event[len(PREFLIGHT_PREFIX):], data)]
        elif event == RUN_END and data.get("status") in LAUNCH_ENDED:
            launch.update(state="refused", error=_text(data.get("error")))

    def _converse(self, event: str, data: Mapping[str, Any], actor: str | None,
                  row: Mapping[str, Any]) -> list[tuple[str, Any]]:
        """Fold a conversation line; return the keys it changed."""
        seq, query_id = row["sequence"], data.get("query_id")
        query_id = str(query_id) if query_id else None
        if event == "channel.message" and data.get("to") == HUMAN:
            if query_id in self._questions:
                return []
            if query_id:
                self._questions[query_id] = seq
            return [self._entry(row, "question", sender=data.get("from") or actor, query_id=query_id,
                                open=True if query_id else None, text=self._said(data.get("text")))]
        if event in QUESTION_CLOSERS or (event == "inbox.put"
                                         and str(data.get("msg_id") or "").startswith(ANSWER_PREFIX)):
            if event == "inbox.put":
                query_id = str(data["msg_id"])[len(ANSWER_PREFIX):]
            touched = []
            if query_id in self._questions:
                self._entries[self._questions[query_id]]["open"] = False
                touched.append(("conversation", self._questions[query_id]))
            if event == "channel.reply":
                touched.append(self._entry(row, "reply", sender=HUMAN, query_id=query_id,
                                           source=_source(data), text=self._said(data.get("answer"))))
            elif event in QUESTION_CLOSERS:
                touched.append(self._entry(row, "notice", sender="run", query_id=query_id,
                                           text=_plain(row.get("summary"))))
            return touched
        version = data.get("version")
        if event == "run.report" and type(version) is int:
            if version in self._reports:
                return []
            self._reports[version] = seq
            return [self._entry(row, "report", version=version, open=False, text=[])]
        if event == "run.human.sent" and type(version) is int:
            query = data.get("query") if isinstance(data.get("query"), Mapping) else {}
            sender = query.get("asked_by") or actor
            touched = [("unit", name) for name in (self._human_hold, sender) if name]
            self._human_hold = sender
            fields = dict(sender=sender, query_id=str(query["id"]) if query.get("id") else None, open=True,
                          text=self._said(query.get("message")))
            if version in self._reports:
                self._entries[self._reports[version]].update(fields)
                return [*touched, ("conversation", self._reports[version])]
            self._reports[version] = seq
            return [*touched, self._entry(row, "report", version=version, **fields)]
        if event in ("run.human.reply", "run.human.done", *REPORT_NOTICES):
            touched = [("unit", self._human_hold)] if self._human_hold else []
            self._human_hold = None
            report = self._entries.get(self._reports.get(version)) if type(version) is int else None
            if report is not None:
                report["open"] = False
                touched.append(("conversation", self._reports[version]))
            answered = report.get("query_id") if report is not None else None
            if event in REPORT_NOTICES:
                touched.append(self._entry(row, "notice", sender="run", query_id=answered,
                                           text=_plain(row.get("summary"))))
            else:
                answer = data.get("answer") if event == "run.human.reply" else "done"
                touched.append(self._entry(row, "reply", sender=HUMAN, query_id=answered, source=_source(data),
                                           text=self._said(answer)))
            return touched
        if event == RUN_RESUME:
            return [self._entry(row, "run", sender="run", run="resumed", text=[])]
        if event == RUN_RESUME_REFUSED:
            return [self._entry(row, "notice", sender="run", run="refused", text=_plain(row.get("summary")))]
        if event == "hitl.command":
            command = _command(data)
            to = data.get("to") if command == STEER and isinstance(data.get("to"), str) else None
            if command == STEER:
                self._steer_to = to
            return [self._entry(row, "notice", sender=HUMAN, source=_source(data), command=command, to=to,
                                text=self._said(data.get("text")))]
        # an announcement's accepted reply is its human line's outcome, read per unit; a refusal stands in the thread
        if event == "hitl.command.reply" and data.get("reply") and (
                _command(data) != ANNOUNCE or data.get("accepted") is False):
            command = _command(data)
            return [self._entry(row, "notice", sender="run", command=command,
                                to=self._steer_to if command == STEER else None, text=self._said(data.get("reply")))]
        return []

    # ── state helpers ────────────────────────────────────────────────────────────────────────

    def _open(self, name: str, data: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
        """Open ``name``. A resumed run opens it again: its spend stands, and a status the run's stop or
        failure set returns to what it was (a turn the run stopped in goes on with no new turn line)."""
        definition = str(data.get("definition") or "")
        unit = self._units.setdefault(name, {"status": "not_started", "stopped_by": None, "final": False,
                                             "waiting": False, "model": None, "resumes": None,
                                             "provider": None, "booked_model": None, "turn_model": None,
                                             "runtime": None})
        if unit["resumes"] is not None and not unit["final"]:
            unit.update(status=unit["resumes"], stopped_by=None)
        unit["resumes"] = None
        unit.update(definition=definition, kind=KINDS.get(definition, "unit"),
                    parent=None if definition == "overseer" else data.get("parent"),
                    model=data.get("model") or unit["model"],
                    runtime=_text(data.get("runtime")) or unit["runtime"])
        return unit

    @staticmethod
    def _settle(unit: dict[str, Any], status: str) -> None:
        """A turn began or ended: ``status``, unless a parent's stop ended the unit."""
        if not unit["final"]:
            unit.update(status=status, stopped_by=None, waiting=False, resumes=None)

    def _held(self, name: str) -> str:
        """The status ``name``'s rows give."""
        unit = self._units[name]
        if unit["status"] != "stopped" and (unit["waiting"] or self._human_hold == name):
            return "waiting"
        return unit["status"]

    def _status(self, name: str) -> str:
        """The status shown: the rows' own, but a unit working or waiting in a run that reads dead (no
        ``run.end`` last, its process gone: a kill writes no ``unit.end``) reads ``stopped`` until the process
        lives again (main's round-3 ruling 3)."""
        held = self._held(name)
        return "stopped" if held in ("working", "waiting") and self._dead() else held

    def _ended(self) -> str | None:
        """The state the ledger's end leaves (``run_access._state``): ``None`` when the last row read is no
        ``run.end``, or every end was refused after the run started."""
        if not self._closed:
            return None
        return self._decided or (None if self._launched else "failed")

    def _run(self) -> RunUpdate:
        return RunUpdate(state=self._ended() or ("running" if self._alive else "died"), cost_usd=self._cost)

    def _running(self) -> bool:
        return self._ended() is None and self._alive

    def _dead(self) -> bool:
        return self._ended() is None and not self._alive

    def _phase(self) -> tuple[bool, bool]:
        """What every unit and open entry reads from the run: whether it runs, whether it reads dead."""
        return self._running(), self._dead()

    def _following_the_run(self) -> list[tuple[str, Any]]:
        """What reads whether the run runs or reads dead: every unit (``can_steer``; ``status``, round-3
        ruling 3), every question or report held open (``open``, main's round-2 ruling 6)."""
        return [*(("unit", name) for name in self._units),
                *(("conversation", seq) for seq, entry in self._entries.items() if entry.get("open"))]

    def _entry(self, row: Mapping[str, Any], kind: str, **fields: Any) -> tuple[str, int]:
        self._entries[row["sequence"]] = {"kind": kind, "at": str(row.get("created_at") or ""), **fields}
        return ("conversation", row["sequence"])

    def _said(self, text: Any) -> list[Segment]:
        return list(self._segments(str(text))) if text else []

    # ── sending ──────────────────────────────────────────────────────────────────────────────

    def _model(self, key: tuple[str, Any]) -> Any:
        kind, name = key
        if kind == "run":
            return self._run()
        if kind == "launch":
            return LaunchUpdate(**self._launch)  # type: ignore[arg-type]
        if kind == "stop":
            stop = self._stop
            return (StopUpdate(state="cleared", steps=[]) if stop is None else
                    StopUpdate(state=stop["state"], steps=[StopStep(**step) for step in stop["steps"]]))
        if kind == "conversation":
            entry = self._entries[name]
            if entry.get("open"):  # open only while the run runs: nothing awaits a reply otherwise
                entry = {**entry, "open": self._running()}
            return ConversationEntry(seq=name, **entry)
        if kind == "link":
            link = self._links[name]
            return LinkUpdate(
                id=name, holder=link["holder"], number=link["number"], tool=link["tool"], toolkit=link["toolkit"],
                coder=link["coder"], runtime=link["runtime"], colead=colead_of(link["holder"], link["number"]), call=link["call"],
                brief_index=link["brief_index"], status=link["status"],
                submissions=[LinkSubmission(**sub) for sub in link["submissions"]], commit=link["commit"],
                cost_usd=self._link_spend.get((link["group"], link["tag"])), last_seq=link["last_seq"])
        unit, status, held = self._units[name], self._status(name), self._held(name)
        since = self._since.get(name)
        if since is None or since[0] != held:  # the rows' status changed at this row; liveness alone changes no time
            since = self._since[name] = (held, self._at)
        return UnitUpdate(instance=name, parent=unit["parent"], definition=unit["definition"], kind=unit["kind"],
                          model=unit["model"], provider=unit["provider"],
                          model_id=unit["turn_model"] or unit["booked_model"], runtime=unit["runtime"],
                          status=status, cost_usd=self._spend.get(name, 0.0),
                          stopped_by=unit["stopped_by"], link=self._coleads.get(name), since=since[1],
                          can_steer=self._running() and unit["kind"] == "unit" and status != "stopped",
                          steers=[UnitSteer(**steer) for steer in self._steers.get(name, {}).values()])

    def _send(self, touched: list[tuple[str, Any]], seq: int) -> list[StreamEvent]:
        """Rebuild each touched entity; send and keep those that changed, at ``seq``."""
        sent = []
        for key in dict.fromkeys(touched):
            model = self._model(key)
            if key not in self._shown or self._shown[key][0] != model:
                self._shown[key] = (model, seq)
                sent.append(StreamEvent(type=key[0], seq=seq, data=model))
        return sent

    def _tree(self) -> list[str]:
        """Every unit, parents before children, siblings (and top nodes) in the order they opened."""
        children: dict[str | None, list[str]] = {}
        for name, unit in self._units.items():
            parent = unit["parent"] if unit["parent"] in self._units and unit["parent"] != name else None
            children.setdefault(parent, []).append(name)
        order: list[str] = []
        stack = list(reversed(children.get(None, [])))
        while stack:
            name = stack.pop()
            if name not in order:
                order.append(name)
                stack += reversed(children.get(name, []))
        return order + [name for name in self._units if name not in order]  # a parent cycle, still shown


def link_activity(rows: Iterable[Mapping[str, Any]], link: str, after: int | None = None) -> LinkActivity | None:
    """The coder activity of link ``link`` (``<group>#<brief_id>``) read from ``rows``: its ``coder.text`` and
    ``coder.tool_use`` lines in ledger order, each ``coder.tool_result`` attached to the tool use its ``tool_use_id``
    names (the use's ``id``) while one of the session is still waiting for a result; a result with no such use, or
    a ledger written without ids, takes the oldest use still without an id and without a result in its session
    (the Claude runtime writes a tool's result as a line of its own; the Codex runtime's tool use holds its own
    output). A session that starts again (``coder.session_start``, a
    ``pipeline.link.reopen``) answers no use of the one before: a tool the stop cut stays without a result.
    With ``after``, only the entries written or completed after that sequence (a result is the news of its use).
    ``None`` when the ledger has no such link."""
    group, _, brief = link.rpartition("#")
    opened, entries, changed, waiting, ids = False, [], [], [], {}
    for row in rows:
        event, data = row.get("event"), row.get("data") if isinstance(row.get("data"), Mapping) else {}
        if not isinstance(data, Mapping) or data.get("group") != group or data.get("brief_id") != brief:
            continue
        seq, at = row.get("sequence"), str(row.get("created_at") or "")
        if event == LINK_OPEN:
            opened = True
        elif event in (LINK_REOPEN, "coder.session_start"):
            waiting.clear()
        elif event == "coder.text" and type(seq) is int:
            entries.append(LinkEntry(seq=seq, at=at, kind="text", text=_text(data.get("text"))))
            changed.append(seq)
        elif event == "coder.tool_use" and type(seq) is int:
            entries.append(LinkEntry(seq=seq, at=at, kind="tool", tool=_text(data.get("tool")),
                                     input=_text(data.get("input")), result=_text(data.get("text"))))
            changed.append(seq)
            waiting.append(len(entries) - 1)
            if _text(data.get("id")):
                ids[len(entries) - 1] = data["id"]
        elif event == "coder.tool_result" and waiting:
            named = [i for i in waiting if _text(data.get("tool_use_id")) and ids.get(i) == data["tool_use_id"]]
            plain = [i for i in waiting if i not in ids]
            if not (named or plain):
                continue
            used = (named or plain)[0]
            waiting.remove(used)
            entries[used] = entries[used].model_copy(update={"result": _text(data.get("text")),
                                                             "is_error": bool(data.get("is_error"))})
            changed[used] = seq if type(seq) is int else changed[used]
    if after is not None:
        entries = [entry for entry, last in zip(entries, changed) if last > after]
    return LinkActivity(link=link, entries=entries) if opened and group else None


def link_brief(rows: Iterable[Mapping[str, Any]], link: str) -> LinkBrief | None:
    """The brief of link ``link`` (``<group>#<brief_id>``) read from ``rows``: the call and the index the fold
    computes for it (:meth:`RunView._filed_by`), and the item at that index of the ``links`` its holder's
    ``author_chain`` call row with that call id holds (its ``args`` parsed). ``None`` when the ledger has no such
    link; a link no filing names, or whose call row is not on the ledger, answers no brief."""
    rows = list(rows)
    view = RunView(segments=lambda text: [], alive=False)
    view.apply(rows)
    opened = view._links.get(link)
    if opened is None:
        return None
    call, index, brief = opened["call"], opened["brief_index"], None
    for row in rows if call is not None and index is not None else ():
        data = row.get("data") if isinstance(row.get("data"), Mapping) else {}
        if not str(row.get("event") or "").endswith(TOOL_CALL_SUFFIX) or row.get("actor") != opened["holder"] \
                or data.get("tool") != AUTHOR_CHAIN or data.get("tool_call_id") != call:
            continue
        try:
            args = json.loads(data.get("args") or "")
        except (TypeError, ValueError):
            continue
        links = args.get("links") if isinstance(args, Mapping) else None
        if isinstance(links, list) and 0 <= index < len(links) and isinstance(links[index], Mapping):
            brief = dict(links[index])
    return LinkBrief(link=link, call=call, index=index, brief=brief)


def _submission(n: int) -> dict[str, Any]:
    return {"n": n, "gate": None, "failing": [], "review": None, "issues": [], "unjudged": None}


def _undecided(submission: Mapping[str, Any]) -> bool:
    """Whether a submission still waits for a verdict: its gate's, or the co-lead's after a gate that passed (a
    gate rejection is decided: no review runs for it)."""
    return submission["gate"] is None or (submission["gate"] == "passed" and submission["review"] is None)


def _unjudged(submissions: list[dict[str, Any]], reason: str) -> None:
    """The link ended: its last submission, when it still waits for a verdict and names no reason yet, will never
    be judged, for ``reason``."""
    if submissions and _undecided(submissions[-1]) and submissions[-1]["unjudged"] is None:
        submissions[-1]["unjudged"] = reason


def _next_submission(submissions: list[dict[str, Any]]) -> None:
    """A gate starts or answers: a new submission when the last one has its gate verdict (a review that ended
    without a verdict then names it), else the last one runs again (a gate the stop cut is not charged), its
    reason cleared."""
    if submissions and submissions[-1]["gate"] is None:
        submissions[-1]["unjudged"] = None
        return
    if submissions and submissions[-1]["gate"] == "passed" and submissions[-1]["review"] is None:
        _unjudged(submissions, UNREVIEWED)
    submissions.append(_submission(len(submissions) + 1))


def _count(value: Any) -> int | None:
    return value if type(value) is int else None


def _check(name: str, data: Mapping[str, Any]) -> LaunchCheck:
    """A ``preflight.<name>`` line as a check: ``ok`` False failed (its ``error``), None not run (its ``note``),
    True passed (its ``note``), or a warning (its ``warning``) when it carries one."""
    name = _text(data.get("check")) or name
    ok = data.get("ok")
    if ok is False:
        return LaunchCheck(name=name, result="failed", note=_text(data.get("error")))
    if ok is None:
        return LaunchCheck(name=name, result="not_run", note=_text(data.get("note")))
    if data.get("warning"):
        return LaunchCheck(name=name, result="warning", note=_text(data["warning"]))
    return LaunchCheck(name=name, result="passed", note=_text(data.get("note")))


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _source(data: Mapping[str, Any]) -> str | None:
    return data.get("source") if data.get("source") in SOURCES else None


def _command(data: Mapping[str, Any]) -> str | None:
    """The command a ``hitl.command`` or ``hitl.command.reply`` line names (``""`` is ``/help``'s); None for
    one this fold does not know."""
    command = data.get("command")
    command = "help" if command == "" else command
    return command if command in COMMANDS else None


def _plain(text: Any) -> list[Segment]:
    """The runtime's own words (a notice line's summary): no citation to read."""
    return [PlainSegment(text=str(text))] if text else []


__all__ = ["RunView"]

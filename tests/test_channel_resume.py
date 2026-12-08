"""The channel's own replay at a resume (Phase 3 step 5, row R2c; design R1 §1, the channel's row).

The run's ledger is its checkpoint (CLAUDE.md §9.7 Resume). The channel owns two things a resumed run
needs, each replayed from the ledger rows alone:

- **the inbox**: every text put in a seat's inbox is an ``inbox.put`` line, every batch shown to its
  seat an ``inbox.shown`` line written after the conversation's part; a seat's pending inbox is
  put − shown (− cleared), restored unrecorded; a put whose id the run recorded is dropped, so a
  re-issued put reaches its seat once;
- **open questions to the human**: a seat's question unanswered when the run stopped. A message sent
  while the run is down reaches nothing and a resumed run drops the connector's held updates (ruling
  2026-11-23), so the asker is told, by a notice in its inbox, that its question went unanswered;
  nothing is posted to the human again.

The turns are production's (``tests.invariants.drivers``: the seats as ``run_research`` wires them,
their models scripted); a resumed process is a fresh ``RunControl`` and ``SeatRouter`` over the same
ledger; a crash is the ledger cut where a kill would leave it.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from auto_research.hitl.router import SeatRouter, open_queries
from auto_research.monitor import RunMonitor
from auto_research.monitor.events import read_rows
from auto_research.run_control import (
    INBOX_CLEARED,
    INBOX_PUT,
    INBOX_SHOWN,
    InboxEntry,
    RunControl,
    inbox_state,
)
from tests.invariants.drivers import CLAIM, open_run, report_content, report_tools
from tests.doubles import ScriptedHuman


@pytest.fixture(autouse=True)
def _no_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


def _file(role: str = "worker") -> list[Any]:
    write, _, end = report_tools(role)
    return [(write, {"content": report_content(role, claim=CLAIM)}), (end, {"summary": "filed"})]


def _rows(ledger: Path) -> list[dict]:
    return list(read_rows(ledger))


def _process(ledger: Path) -> tuple[RunControl, SeatRouter]:
    """A resumed process's channel: a fresh run control and router over the run's ledger."""
    monitor = RunMonitor(chatter=1, jsonl_path=ledger)
    control = RunControl(ledger=monitor)
    return control, SeatRouter(control, monitor=monitor)


# ── the inbox ─────────────────────────────────────────────────────────────────────────────────


def test_every_text_is_put_on_the_ledger_and_shown_after_its_part_and_the_pending_inbox_is_the_rest(tmp_path):
    """A human reply resumes the filed worker, which is shown it; a worker's text to the lead, whose
    turn never started, waits. The ledger holds both puts, one shown line naming the reply's id and
    the worker's turn, written after the conversation's part that shows it; the replay leaves the
    lead's text pending, and a fresh process restores exactly that inbox, unrecorded."""
    reply, note = "Use the 2-8 keV band.", "The worker has a question for you about the band."

    async def scenario() -> tuple[list[dict], Any]:
        async with open_run(tmp_path) as run:
            assert (await run.turn("worker", _file())).filed
            resumed = await run.resume("worker", [("turn_end", {"summary": "read it"})], text=reply)
            assert resumed.error is None
            await run.router.send(run.unit("worker"), run.unit("lead"), note)
            return _rows(run.ledger), run

    rows, run = asyncio.run(scenario())
    worker, lead = run.unit("worker"), run.unit("lead")
    puts = [r for r in rows if r["event"] == INBOX_PUT]
    by_text = {r["data"]["text"]: r for r in puts}
    assert by_text[reply]["data"]["to"] == worker and by_text[reply]["data"]["kind"] == "reply"
    assert by_text[note]["data"]["to"] == lead and by_text[note]["data"]["from"] == worker
    shown = [r for r in rows if r["event"] == INBOX_SHOWN and r["actor"] == worker]
    assert [r["data"]["msg_ids"] for r in shown] == [[by_text[reply]["data"]["msg_id"]]]
    part = next(r for r in rows if r.get("actor") == worker and reply in str(r["data"].get("message", "")))
    assert part["sequence"] < shown[0]["sequence"]
    assert shown[0]["data"]["turn"] == part["data"]["history"]["turn"]

    state = inbox_state(rows)
    # The lead holds the worker's filed report too (its parent, step 6a row S: the spawn registry's
    # delivery), then the text.
    pending = state.pending.get(lead, [])
    assert [(e.sender, e.kind) for e in pending] == [(worker, "report"), (worker, "message")]
    assert pending[-1].text == note
    assert not state.pending.get(worker)

    ledger = Path(run.ledger)
    lines = ledger.read_text(encoding="utf-8").count("\n")
    control, _ = _process(ledger)
    assert control.restore_inbox(state) == 2
    assert [e.text for e in control.peek_inbox(lead)][-1] == note
    assert ledger.read_text(encoding="utf-8").count("\n") == lines  # restored, not put again


def test_a_crash_between_a_texts_part_and_its_shown_line_shows_it_again_never_loses_it(tmp_path):
    """The ledger cut after the conversation's part and before ``inbox.shown``: the text is pending
    at the resume, so the resumed seat reads it twice rather than never."""
    reply = "Please also report the photon count."

    async def scenario() -> tuple[list[dict], str]:
        async with open_run(tmp_path) as run:
            assert (await run.turn("worker", _file())).filed
            await run.resume("worker", [("turn_end", {"summary": "noted"})], text=reply)
            return _rows(run.ledger), run.unit("worker")

    rows, worker = asyncio.run(scenario())
    cut = next(i for i, r in enumerate(rows) if r["event"] == INBOX_SHOWN and r["actor"] == worker)
    assert not inbox_state(rows).pending.get(worker)
    assert [e.text for e in inbox_state(rows[:cut]).pending[worker]] == [reply]


def test_a_put_whose_id_the_run_recorded_is_dropped_and_a_fresh_one_is_recorded(tmp_path):
    """Dedupe by id across processes: a re-issued put (a child's report keyed
    ``report/<child>/<key>``) reaches its seat once, whether its first put is still pending or was
    shown before the crash; a put of a new id is queued and recorded."""
    ledger = tmp_path / "monitor.jsonl"
    control, _ = _process(ledger)
    assert control.add_steer("lead", "report one", sender="lead/c1", kind="report", msg_id="report/lead/c1/brief")
    assert control.add_steer("lead", "report two", sender="lead/c2", kind="report", msg_id="report/lead/c2/brief")
    shown = control.drain_inbox("lead")[:1]
    control.shown("lead", shown, turn="t1")  # the first shown; the second drained, never shown (a kill)

    resumed, _ = _process(ledger)
    state = inbox_state(_rows(ledger))
    assert [e.msg_id for e in state.pending["lead"]] == ["report/lead/c2/brief"]
    resumed.restore_inbox(state)
    assert not resumed.add_steer("lead", "report one", sender="lead/c1", kind="report", msg_id="report/lead/c1/brief")
    assert not resumed.add_steer("lead", "report two", sender="lead/c2", kind="report", msg_id="report/lead/c2/brief")
    assert resumed.add_steer("lead", "a question", sender="analyst_worker_0")
    assert [e.text for e in resumed.peek_inbox("lead")] == ["report two", "a question"]
    puts = [r["data"]["text"] for r in _rows(ledger) if r["event"] == INBOX_PUT]
    assert puts == ["report one", "report two", "a question"]


def test_a_text_handed_back_unshown_stays_pending_and_one_shown_then_handed_back_is_put_again(tmp_path):
    """A turn hands back the entries it drained (``Inbox.requeue`` → ``RunControl.requeue``): a text
    never shown is still pending on the ledger (no second put); a text shown and then handed back
    unread (E13) is put again, ``requeued``, so the replay holds it pending. A cleared text is not
    pending, and its id put again is a new put with its own line; an entry this process did not
    drain is refused as a hand-back."""
    ledger = tmp_path / "monitor.jsonl"
    control, _ = _process(ledger)
    control.add_steer("worker", "unshown", sender="human")
    control.add_steer("worker", "shown then handed back", sender="human")
    unshown, back = control.drain_inbox("worker")
    control.shown("worker", [back], turn="t1")
    back.noted = True  # as `Inbox.requeue` marks a shown text
    assert control.requeue("worker", [unshown, back]) == 2  # the turn's end hands both back
    rows = _rows(ledger)
    puts = [r["data"] for r in rows if r["event"] == INBOX_PUT]
    assert [(p["text"], p.get("requeued", False)) for p in puts] == [
        ("unshown", False), ("shown then handed back", False), ("shown then handed back", True)]
    assert [e.text for e in inbox_state(rows).pending["worker"]] == ["unshown", "shown then handed back"]
    assert inbox_state(rows).pending["worker"][1].noted

    # Pending again where it was put again: after a text still pending since it arrived.
    control.add_steer("lead", "first", sender="human")
    control.add_steer("lead", "second", sender="human")
    first, second = control.drain_inbox("lead")
    control.shown("lead", [first], turn="t2")
    control.requeue("lead", [first, second])
    assert [e.text for e in inbox_state(_rows(ledger)).pending["lead"]] == ["second", "first"]
    control.drain_inbox("lead")

    control.add_steer("lead", "cleared", sender="human")
    cleared_id = control.peek_inbox("lead")[0].msg_id
    control.clear_inbox("lead", reason="the human cleared it")
    rows = _rows(ledger)
    assert [r["data"]["reason"] for r in rows if r["event"] == INBOX_CLEARED] == ["the human cleared it"]
    assert [e.text for e in inbox_state(rows).pending["lead"]] == ["second", "first"]  # drained, unshown
    assert cleared_id not in inbox_state(rows).known
    assert control.add_steer("lead", "cleared, sent again", sender="human", msg_id=cleared_id)
    assert [r["data"]["text"] for r in _rows(ledger) if r["event"] == INBOX_PUT][-1] == "cleared, sent again"
    with pytest.raises(ValueError, match="not drained"):
        control.requeue("lead", control.peek_inbox("lead"))
    drained = control.drain_inbox("lead")[0]
    with pytest.raises(ValueError, match="not drained"):  # the same id, another entry: no hand-back
        control.requeue("lead", [InboxEntry(drained.sender, drained.text, msg_id=drained.msg_id)])


# ── open questions to the human ───────────────────────────────────────────────────────────────


class _Away(ScriptedHuman):
    """The human, asked and not answering before the run stops."""

    async def __call__(self, query: Any) -> Any:
        self.queries.append(query)
        self.received.append(("query", query))
        await asyncio.Event().wait()


def test_a_question_open_when_the_run_stopped_is_told_to_its_asker_once_and_never_posted_again(tmp_path):
    """The worker asks the human, files, and the run stops before a reply. The replay finds the one
    open question; the asker is told by a notice in its inbox, which its next turn reads; the
    question closes on the ledger (``channel.reply.unanswered``) and nothing reaches the human again.
    A later resume, restoring the inbox, finds no open question and puts no second notice."""
    question = "Which energy band should the ratio use?"
    human = _Away()

    async def scenario() -> tuple[Any, list[dict]]:
        async with open_run(tmp_path, human=human) as run:
            worker = run.unit("worker")
            write, _, end = report_tools("worker")
            filed = await run.turn("worker", [
                ("message", {"to": "human", "text": question}),
                (write, {"content": report_content("worker", claim=CLAIM)}), (end, {"summary": "filed"})])
            assert filed.filed
            queries = open_queries(_rows(run.ledger))
            assert [(q.asked_by, q.text) for q in queries] == [(worker, question)]
            # The resume sequence tells each asker (here on the run's own channel).
            assert await run.router.tell_unanswered(queries) == [worker]
            notice = run.inbox_of("worker")
            assert len(notice) == 1 and notice[0].kind == "notice" and question in notice[0].text
            assert "was not answered" in notice[0].text and 'message(to="human")' in notice[0].text
            later = await run.turn("worker", _file())
            assert later.filed and question in later.sent[0].text()
            return run, _rows(run.ledger)

    run, rows = asyncio.run(scenario())
    assert len(human.queries) == 1  # asked once; nothing posted again
    assert open_queries(rows) == []
    assert [r["data"]["query_id"] for r in rows if r["event"] == "channel.reply.unanswered"] == [
        human.queries[0].id]

    control, router = _process(Path(run.ledger))
    control.restore_inbox(inbox_state(rows))
    stale = open_queries(rows[:next(i for i, r in enumerate(rows) if r["event"] == "channel.reply.unanswered")])
    assert asyncio.run(router.tell_unanswered(stale)) == []  # its notice's id is recorded: dropped
    assert control.peek_inbox(run.unit("worker")) == []


def test_an_answered_timed_out_or_failed_question_is_not_open():
    """Each closing line closes its question; only the unanswered one is open."""
    def asked(qid: str) -> dict:
        return {"event": "channel.message", "actor": "w", "created_at": "2026-11-23T10:00:00+00:00",
                "data": {"from": "w", "to": "human", "query_id": qid, "text": qid}}

    rows = [asked("q1"), asked("q2"), asked("q3"), asked("q4"),
            {"event": "channel.reply", "data": {"query_id": "q1"}},
            {"event": "channel.reply.timeout", "data": {"query_id": "q2"}},
            {"event": "channel.reply.error", "data": {"query_id": "q3"}},
            {"event": "channel.message", "data": {"from": "w", "to": "lead", "text": "x"}}]
    assert [(q.query_id, q.asked_at) for q in open_queries(rows)] == [("q4", "2026-11-23 10:00:00 UTC")]


def test_a_resumed_run_drops_the_connectors_held_updates_as_a_fresh_one_does():
    """Ruling 2026-11-23: a message sent while the run is down reaches nothing; the Telegram
    connector starts polling with held updates dropped, whatever the run."""
    from auto_research.hitl.telegram import TelegramHandler

    polled: list[dict] = []

    async def noop(*_a: Any, **_k: Any) -> None:
        return None

    async def start_polling(**kwargs: Any) -> None:
        polled.append(kwargs)

    app = SimpleNamespace(initialize=noop, start=noop, stop=noop, shutdown=noop, add_handler=lambda _h: None,
                          updater=SimpleNamespace(start_polling=start_polling, stop=noop),
                          bot=SimpleNamespace(set_my_commands=noop))
    handler = TelegramHandler(app=app, chat_id="555")
    asyncio.run(handler.start())
    assert polled == [{"drop_pending_updates": True}]


def test_inbox_lines_are_json_rows_every_reader_parses():
    """The inbox lines go through the monitor's one writer (``record_now``): numbered, stamped,
    read back by ``read_rows`` like every other line."""
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        ledger = Path(folder) / "monitor.jsonl"
        control, _ = _process(ledger)
        control.add_steer("worker", "hello", sender="human")
        line = json.loads(ledger.read_text(encoding="utf-8").splitlines()[-1])
        assert line["event"] == INBOX_PUT and line["team"] == "channel" and line["actor"] == "worker"
        assert isinstance(line["sequence"], int) and line["data"]["text"] == "hello"


def test_an_answer_put_before_its_closing_line_closes_the_query_and_one_lost_before_it_leaves_it_open(tmp_path):
    """The human's answer is put in the asker's inbox (``answer/<query id>``) before ``channel.reply``
    closes the query: cut between the two, the answer is pending and the query closed by its put, so
    the asker is not told it went unanswered; cut before the put, the query is open (told at the
    resume) and nothing is pending. A timeout's notice follows the same order."""
    ledger = tmp_path / "monitor.jsonl"
    monitor = RunMonitor(chatter=1, jsonl_path=ledger)
    control = RunControl(ledger=monitor)
    answers = iter(["Use the 2-8 keV band."])

    async def human(query: Any) -> str:
        try:
            return next(answers)
        except StopIteration:
            raise TimeoutError from None

    router = SeatRouter(control, human_handler=human, monitor=monitor)
    router.register("w", SimpleNamespace(has_kept_turn=lambda: False))

    async def ask() -> None:
        for text in ("Which band?", "Which binning?"):
            assert not (await router.send("w", "human", text))[1]
            await asyncio.wait_for(asyncio.gather(*list(control._background), return_exceptions=True), 5)

    asyncio.run(ask())
    rows = _rows(ledger)
    for closing in ("channel.reply", "channel.reply.timeout"):
        close = next(i for i, r in enumerate(rows) if r["event"] == closing)
        put = next(i for i, r in enumerate(rows) if r["event"] == INBOX_PUT
                   and r["data"]["msg_id"] == f"answer/{rows[close]['data']['query_id']}")
        assert put < close
        between = rows[:close]
        assert rows[close]["data"]["query_id"] not in {q.query_id for q in open_queries(between)}
        before = rows[:put]
        assert rows[close]["data"]["query_id"] in {q.query_id for q in open_queries(before)}
    assert [e.kind for e in inbox_state(rows).pending["w"]] == ["reply", "notice"]
    assert open_queries(rows) == []


def test_a_channel_over_a_ledger_refuses_a_run_control_that_records_nothing(tmp_path):
    """Production binds the run's ledger where it builds the run control; a channel built over a
    ledger with an unbound run control is refused at once, never a run whose inbox goes unrecorded."""
    monitor = RunMonitor(chatter=1, jsonl_path=tmp_path / "monitor.jsonl")
    with pytest.raises(ValueError, match="ledger"):
        SeatRouter(RunControl(), monitor=monitor)
    with pytest.raises(TypeError, match="record_now"):
        RunControl(ledger=SimpleNamespace(record=None))
    with pytest.raises(ValueError, match="another ledger"):
        RunControl(ledger=monitor).bind_ledger(RunMonitor(chatter=1, jsonl_path=tmp_path / "other.jsonl"))


def test_a_launch_ping_a_killed_launch_left_open_is_told_to_no_unit_at_the_resume(tmp_path):
    """Review 2 of row LV6b-P, #1: a launch ping (asked by ``preflight``, no unit) open on the rows a resume
    read is skipped by ``tell_unanswered``: the resume's own ping closes it (after those rows were read), so
    the router puts no notice into an inbox nobody reads and writes no second closing line."""
    from auto_research.hitl.router import PREFLIGHT, question_line
    from auto_research.schemas import HumanQuery

    ledger = tmp_path / "monitor.jsonl"
    ping = HumanQuery(kind="blocked", asked_by=PREFLIGHT, message="Reply to confirm.")

    async def killed() -> None:
        monitor = RunMonitor(chatter=1, jsonl_path=ledger)
        await monitor.record("channel", "channel.message", level=3, actor=PREFLIGHT, summary="the ping",
                             data=question_line(ping))

    asyncio.run(killed())
    rows = _rows(ledger)
    assert [q.asked_by for q in open_queries(rows)] == [PREFLIGHT]
    control, router = _process(ledger)
    assert asyncio.run(router.tell_unanswered(open_queries(rows))) == []
    assert control.peek_inbox(PREFLIGHT) == []
    assert [r["event"] for r in _rows(ledger)] == [r["event"] for r in rows], "the router wrote nothing"

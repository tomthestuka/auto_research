"""Module announce (the user's ruling 2026-12-17: "make them all announce. replies in each agent's window, and if
not replying to anything, make it all-announce and let them figure out").

```
human words
 ├─ reply to a question (in the asker's panel, or Telegram reply-to) ─► that agent: answers its question
 ├─ steer typed in an agent's panel                                  ─► that agent (unchanged)
 └─ anything else (the dock box, a plain Telegram message)           ─► announcement to every live team agent
```

An announcement reaches every live unit of the team (the root, the librarian, the analysts, spawned ones, and the
overseer), never a coding link's coder or co-lead; it is delivered like a steer (at each agent's next step), one
``inbox.put`` of kind ``announcement`` per recipient, the recipients sharing one announcement id
(``announce/<id>/<instance>``), recorded under one ``hitl.command`` line (``command: announce``). Driven through
production's entry points: the Telegram connector's ``on_message`` with the run's command context
(``graph.runtime.command_context``, as ``run_research`` attaches it), the UI socket's ``POST /announce``, and
``hitl.commands.announce_command``; the Telegram network is the one thing faked (``tests.doubles.FakeTelegramApp``).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from auto_research.hitl.commands import CommandContext
from auto_research.run_control import RunControl
from auto_research.schemas import HumanQuery
from tests.doubles import FakeTelegramApp

ROSTER = [("analyst", "analyst_lead", "m", "coordinates"), ("analyst", "a1", "m", "works"),
          ("reviewer", "reviewer", "m", "reviews")]


def _update(text: str, *, reply_to: int | None = None, caption: str | None = None, document: bool = False):
    """A human's Telegram message in the run's chat (``chat_id`` 555), as python-telegram-bot hands it over."""
    msg = SimpleNamespace(
        text=None if document else text, caption=caption, message_id=9000 + len(text),
        chat=SimpleNamespace(id="555"), from_user=SimpleNamespace(is_bot=False), media_group_id=None,
        photo=None, document=SimpleNamespace(file_id="f1", file_name="notes.txt", file_size=10) if document else None,
        reply_to_message=SimpleNamespace(message_id=reply_to) if reply_to is not None else None,
    )
    return SimpleNamespace(effective_message=msg, effective_chat=SimpleNamespace(id="555"), message=msg)


def _context(control: RunControl, *, stopped=None, overseer=None, monitor=None) -> CommandContext:
    told = {"overseer": overseer} if overseer is not None else {}  # the field this module adds
    return CommandContext(run_control=control, roster=lambda: list(ROSTER), monitor=monitor, run_id="r1",
                          stopped_by=lambda key: (stopped or {}).get(key), **told)


def _kinds(control: RunControl) -> dict[str, list[tuple[str, str]]]:
    """Each roster unit's pending inbox as ``(kind, text)``."""
    return {key: [(e.kind, e.text) for e in control.peek_inbox(key)] for _, key, _, _ in ROSTER}


async def _settled(handler) -> None:
    """Let the connector's tasks (a command's, a notice's) finish."""
    for _ in range(200):
        pending = [t for t in (*handler._tasks, *handler._command_tasks) if not t.done()]
        if not pending:
            return
        await asyncio.wait(pending, timeout=0.05)
    raise AssertionError("the connector's tasks did not finish")


async def _open_question(handler, asked_by: str = "a1"):
    """A question to the human, posted and open; returns its task and its message id."""
    before = set(handler._pending)
    task = asyncio.create_task(handler(HumanQuery(message="Which band should the fit use?", asked_by=asked_by)))
    for _ in range(200):
        new = set(handler._pending) - before
        if new:
            return task, min(new)
        await asyncio.sleep(0)
    raise AssertionError("the question was never posted")


# ── the run's team, end to end ─────────────────────────────────────────────────────────────


def test_a_plain_telegram_message_with_nothing_open_reaches_every_team_agent_and_no_coding_link_member(tmp_path):
    """The run as production wires it, a coding link's co-lead open on the ledger: a plain Telegram message with no
    question open is one announcement, put in the inbox of every live team unit and the overseer, all under one
    id, and in no inbox of the co-lead or the coder; the human reads that it was announced."""
    from auto_research.graph.runtime import command_context
    from auto_research.hitl.telegram import TelegramHandler
    from auto_research.units.colead import open_link_colead
    from auto_research.units.pipeline import pipeline_target
    from tests.invariants.drivers import open_run

    async def go():
        async with open_run(tmp_path, pipeline=True, workers=2) as run:
            lead = run.spawner.units["analyst_lead"]
            colead = await open_link_colead(holder=lead, number=1, member="openai_stand_in",
                                            target=pipeline_target(lead), table=run.spawner.run, call="c1",
                                            run_id=lead.monitor.run_id)
            ctx = command_context(run.control, units=lambda: dict(run.spawner.units), monitor=run.monitor,
                                  run_id=run.run_id, spawner=lambda: run.spawner)
            app = FakeTelegramApp()
            handler = TelegramHandler(app=app, chat_id="555")
            handler.attach_commands(ctx)
            handler.on_message(_update("Use the 2-8 keV band from here on."))
            await _settled(handler)
            team = set(run.spawner.units) | {run.spawner.overseer.unit.agent_key}
            return run.ledger_events(), team, getattr(colead, "agent_key", None) or str(colead), app.bot.sent

    rows, team, colead, sent = asyncio.run(go())
    puts = [r for r in rows if r.get("event") == "inbox.put" and (r.get("data") or {}).get("kind") == "announcement"]
    reached = {r["actor"] for r in puts}
    assert reached == team, f"reached {sorted(reached)}, the team is {sorted(team)}"
    assert not any("colead" in name or name == "coder" for name in reached), reached
    assert colead not in reached
    assert {r["data"]["text"] for r in puts} == {"Use the 2-8 keV band from here on."}
    ids = {r["data"]["msg_id"].rsplit("/", 1)[0] for r in puts}
    assert len(ids) == 1 and next(iter(ids)).startswith("announce/"), ids
    (command,) = [r["data"] for r in rows if r.get("event") == "hitl.command"]
    assert command["command"] == "announce" and command["source"] == "telegram"
    assert sorted(command["to"]) == sorted(team) and f"announce/{command['announcement']}" in ids
    assert any("announce" in m["text"].lower() for m in sent), sent


# ── Telegram: only an explicit reply answers ───────────────────────────────────────────────


def test_a_plain_telegram_message_with_one_question_open_is_announced_and_leaves_the_question_open():
    from auto_research.hitl.telegram import TelegramHandler

    async def go():
        control = RunControl()
        handler = TelegramHandler(app=FakeTelegramApp(), chat_id="555")
        handler.attach_commands(_context(control))
        task, _ = await _open_question(handler)
        handler.on_message(_update("Also report the ratio."))
        await _settled(handler)
        done, _ = await asyncio.wait({task}, timeout=0.5)  # an answer would end the question's call
        still_open = not done
        task.cancel()
        return still_open, _kinds(control)

    still_open, inboxes = asyncio.run(go())
    assert still_open, "a plain message answered the open question"
    assert all(inbox == [("announcement", "Also report the ratio.")] for inbox in inboxes.values()), inboxes


def test_a_plain_telegram_message_with_two_questions_open_is_announced():
    from auto_research.hitl.telegram import TelegramHandler

    async def go():
        control = RunControl()
        handler = TelegramHandler(app=FakeTelegramApp(), chat_id="555")
        handler.attach_commands(_context(control))
        first, _ = await _open_question(handler, "a1")
        second, _ = await _open_question(handler, "reviewer")
        handler.on_message(_update("Keep going."))
        await _settled(handler)
        done, _ = await asyncio.wait({first, second}, timeout=0.5, return_when=asyncio.FIRST_COMPLETED)
        answered = bool(done)
        first.cancel()
        second.cancel()
        return answered, _kinds(control)

    answered, inboxes = asyncio.run(go())
    assert not answered
    assert all(inbox == [("announcement", "Keep going.")] for inbox in inboxes.values()), inboxes


def test_a_telegram_reply_to_a_question_answers_it_and_announces_nothing():
    """Guard: a reply-to answers the question it replies to, today and after the change; no announcement."""
    from auto_research.hitl.telegram import TelegramHandler

    async def go():
        control = RunControl()
        handler = TelegramHandler(app=FakeTelegramApp(), chat_id="555")
        handler.attach_commands(_context(control))
        first, first_id = await _open_question(handler, "a1")
        second, _ = await _open_question(handler, "reviewer")
        handler.on_message(_update("2-8 keV", reply_to=first_id))
        await _settled(handler)
        answer = (await asyncio.wait_for(first, 5)).answer
        second.cancel()
        return answer, second.done(), _kinds(control)

    answer, _, inboxes = asyncio.run(go())
    assert answer == "2-8 keV"
    assert all(inbox == [] for inbox in inboxes.values()), inboxes


@pytest.mark.xfail(strict=True, reason="announce row B: a reply-to a closed question is announced to the team today")
def test_a_telegram_reply_to_an_answered_question_reaches_its_asker_as_a_steer():
    """Main's ruling (b), 2026-12-17: a reply-to a question already closed (here answered by an earlier reply) goes
    to the agent that asked it as a steer, and the bot says so; no other agent is told."""
    from auto_research.hitl.telegram import TelegramHandler

    async def go():
        control = RunControl()
        app = FakeTelegramApp()
        handler = TelegramHandler(app=app, chat_id="555")
        handler.attach_commands(_context(control))
        task, question_id = await _open_question(handler, "a1")
        handler.on_message(_update("2-8 keV", reply_to=question_id))
        await asyncio.wait_for(task, 5)
        handler.on_message(_update("and report the ratio too", reply_to=question_id))
        await _settled(handler)
        return _kinds(control), app.bot.sent

    inboxes, sent = asyncio.run(go())
    assert inboxes["a1"] == [("steer", "and report the ratio too")], inboxes
    assert inboxes["analyst_lead"] == inboxes["reviewer"] == [], inboxes
    told = sent[-1]["text"]
    assert "a1" in told and "steer" in told.lower() and "announce" not in told.lower(), sent


@pytest.mark.xfail(strict=True, reason="announce row B: a reply-to a timed-out question is announced to the team today")
def test_a_telegram_reply_to_a_timed_out_question_reaches_its_asker_as_a_steer():
    from auto_research.hitl.telegram import TelegramHandler

    async def go():
        control = RunControl()
        app = FakeTelegramApp()
        handler = TelegramHandler(app=app, chat_id="555", timeout_s=0.05)
        handler.attach_commands(_context(control))
        task, question_id = await _open_question(handler, "reviewer")
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(task, 5)
        handler.on_message(_update("use the newer response file", reply_to=question_id))
        await _settled(handler)
        return _kinds(control)

    inboxes = asyncio.run(go())
    assert inboxes["reviewer"] == [("steer", "use the newer response file")], inboxes
    assert inboxes["a1"] == inboxes["analyst_lead"] == [], inboxes


def test_a_plain_telegram_message_before_the_run_takes_messages_is_told_not_dropped():
    """No command context yet (the run is starting): the human is told the words reached nobody."""
    from auto_research.hitl.telegram import TelegramHandler

    async def go():
        app = FakeTelegramApp()
        handler = TelegramHandler(app=app, chat_id="555")
        handler.on_message(_update("Hello?"))
        await _settled(handler)
        return app.bot.sent

    sent = asyncio.run(go())
    assert len(sent) == 1 and "nobody" in sent[0]["text"].lower(), sent


def test_a_plain_message_while_a_question_is_open_before_the_run_takes_messages_says_reply():
    """The launch ping is asked before the run wires its commands: a plain message then answers nothing and is
    announced to nobody; the human is told the words reached nobody and that a reply to the question answers it."""
    from auto_research.hitl.telegram import TelegramHandler

    async def go():
        app = FakeTelegramApp()
        handler = TelegramHandler(app=app, chat_id="555")
        task, _ = await _open_question(handler, "preflight")
        before = len(app.bot.sent)
        handler.on_message(_update("ok"))
        await _settled(handler)
        done, _ = await asyncio.wait({task}, timeout=0.3)
        task.cancel()
        return not done, app.bot.sent[before:]

    still_open, sent = asyncio.run(go())
    assert still_open, "a plain message answered the open question"
    (notice,) = [m["text"] for m in sent]
    assert "nobody" in notice.lower() and "Reply" in notice, notice


def test_an_edit_to_an_announced_message_is_told_it_is_not_passed_on():
    from auto_research.hitl.telegram import TelegramHandler

    async def go():
        control = RunControl()
        app = FakeTelegramApp()
        handler = TelegramHandler(app=app, chat_id="555")
        handler.attach_commands(_context(control))
        update = _update("Use the 2-8 keV band.")
        handler.on_message(update)
        await _settled(handler)
        before = len(app.bot.sent)
        await handler.handle_edit(SimpleNamespace(edited_message=update.message, effective_chat=update.effective_chat))
        return app.bot.sent[before:], _kinds(control)

    sent, inboxes = asyncio.run(go())
    assert [m["text"] for m in sent] == ["<i>Edits are not passed on; send a new message.</i>"], sent
    assert all(inbox == [("announcement", "Use the 2-8 keV band.")] for inbox in inboxes.values()), inboxes


def test_an_announcement_that_fails_in_the_connector_is_logged(caplog):
    """An announcement whose reply cannot be posted (Telegram refusing the send) is logged by its task, never
    silent; the team has it."""
    import logging

    from auto_research.hitl.telegram import TelegramHandler

    async def refused(**kwargs):
        raise RuntimeError("telegram is down")

    control = RunControl()

    async def go():
        app = FakeTelegramApp()
        app.bot.send_message = refused
        handler = TelegramHandler(app=app, chat_id="555")
        handler.attach_commands(_context(control))
        handler.on_message(_update("Keep going."))
        for _ in range(200):
            if not handler._tasks:
                return
            await asyncio.sleep(0)

    with caplog.at_level(logging.WARNING, logger="auto_research.hitl.telegram"):
        asyncio.run(go())
    assert any("Telegram message not passed on" in r.getMessage() for r in caplog.records), caplog.records
    assert all(inbox == [("announcement", "Keep going.")] for inbox in _kinds(control).values())


def test_a_file_sent_without_a_reply_announces_its_caption_and_says_files_go_with_a_reply():
    """Files are an answer's (they become receipts of the asker's reply): sent without a reply-to, the caption is
    announced and the human is told the files reach an agent only as a reply to its question."""
    from auto_research.hitl.telegram import TelegramHandler

    async def go():
        control = RunControl()
        app = FakeTelegramApp()
        handler = TelegramHandler(app=app, chat_id="555")
        handler.attach_commands(_context(control))
        await handler.handle_media(_update("", caption="See the attached notes.", document=True))
        await _settled(handler)
        return _kinds(control), app.bot.sent

    inboxes, sent = asyncio.run(go())
    assert all(inbox == [("announcement", "See the attached notes.")] for inbox in inboxes.values()), inboxes
    assert any("reply" in m["text"].lower() and "file" in m["text"].lower() for m in sent), sent


# ── the announcement itself ────────────────────────────────────────────────────────────────


def test_an_announcement_skips_a_unit_a_parents_stop_ended_and_reaches_the_overseer():
    from auto_research.hitl.commands import announce_command

    async def go():
        control = RunControl()
        reply = await announce_command(_context(control, stopped={"a1": "analyst_lead"}, overseer=lambda: "overseer"),
                                       "Wrap up by noon.", source="ui")
        return reply, _kinds(control), [(e.kind, e.text) for e in control.peek_inbox("overseer")]

    reply, inboxes, overseer = asyncio.run(go())
    assert reply.accepted
    assert inboxes["a1"] == []
    assert inboxes["analyst_lead"] == inboxes["reviewer"] == [("announcement", "Wrap up by noon.")]
    assert overseer == [("announcement", "Wrap up by noon.")]


def test_a_unit_stopped_while_the_announcement_is_recorded_gets_no_put():
    """A parent's stop can land while the ``hitl.command`` line is written: each put reads the stop again, and the
    reply and the reply line's ``to`` name only the units put."""
    from auto_research.hitl.commands import announce_command
    from auto_research.monitor import RunMonitor

    reads: dict[str, int] = {}

    def stopped_by(key):  # a1 is live when the recipients are chosen, stopped by the time it is put
        reads[key] = reads.get(key, 0) + 1
        return "analyst_lead" if key == "a1" and reads[key] > 1 else None

    async def go():
        control, monitor = RunControl(), RunMonitor(chatter=10)
        ctx = CommandContext(run_control=control, roster=lambda: list(ROSTER), monitor=monitor, stopped_by=stopped_by)
        reply = await announce_command(ctx, "Wrap up.", source="ui")
        return reply, _kinds(control), [e.data for e in monitor.events if e.event == "hitl.command.reply"]

    reply, inboxes, (line,) = asyncio.run(go())
    assert reply.accepted and inboxes["a1"] == [] and "a1" not in reply
    assert line["to"] == ["analyst_lead", "reviewer"]


def test_an_empty_announcement_is_refused_and_puts_nothing():
    from auto_research.hitl.commands import announce_command

    async def go():
        control = RunControl()
        reply = await announce_command(_context(control), "   ", source="ui")
        return reply, _kinds(control)

    reply, inboxes = asyncio.run(go())
    assert not reply.accepted
    assert all(inbox == [] for inbox in inboxes.values())


def test_steer_all_is_the_announcement():
    """One path: ``/steer all <text>`` is the announcement (the same recipients, kind and ledger lines)."""
    from auto_research.hitl.commands import dispatch_command

    async def go():
        control = RunControl()
        reply = await dispatch_command("/steer all Wrap up.", _context(control))
        return reply, _kinds(control)

    reply, inboxes = asyncio.run(go())
    assert reply.accepted
    assert all(inbox == [("announcement", "Wrap up.")] for inbox in inboxes.values()), inboxes


def test_an_announcement_reads_as_the_humans_word_to_the_team_and_wakes_like_a_steer(tmp_path):
    """The agent reads it as the human's word to the whole team; it wakes a seat as a steer does (a kind that
    resumes a filed seat, and the event a ``wait_for_reply`` watches); a seat in a new process keeps it in its
    exchange with the human; a value box typed in it is printed as plain brackets, as in a steer."""
    from auto_research.agents.history import human_exchange
    from auto_research.agents.react import ReadOnlyToolProvider
    from auto_research.agents.roles import AnalystAgent
    from auto_research.models import ModelMessage, ModelResponse, ToolCall
    from auto_research.monitor import RunMonitor
    from auto_research.run_control import WAKING_KINDS

    control = RunControl()
    control.add_steer("a1", "Use ⟦2-8⟧ keV.", kind="announcement")
    (entry,) = control.peek_inbox("a1")
    shown = entry.render()
    assert shown.startswith("[Announcement from the human to the whole team] Use [2-8] keV."), shown
    assert "announcement" in WAKING_KINDS and control.steer_event("a1").is_set()

    class Model:  # the provider, the one thing faked: it ends the turn at once
        async def call(self, messages, **kwargs):
            return ModelResponse(tool_calls=[ToolCall(id="t1", name="turn_end", arguments={})])

    # The seat's own loop shows it (its inbox drained at the first step) and writes the ledger's record of it.
    monitor = RunMonitor(chatter=10, jsonl_path=tmp_path / "monitor.jsonl")
    seat = AnalystAgent(model=Model(), prompt="w", monitor=monitor)
    seat.agent_key, seat.run_control = "a1", control
    asyncio.run(seat._react_loop(
        seed_messages=[ModelMessage(role="user", content="TASK")],
        tools=ReadOnlyToolProvider(roots=[tmp_path], include_text_search=False, include_open_paper=False,
                                   turn_end_validator=lambda: []),
        action="analyze", cap=3, terminal_tools=frozenset({"turn_end"})))
    assert control.peek_inbox("a1") == []
    assert human_exchange(monitor.jsonl_path, "a1") == [("from", "Use [2-8] keV.")]


# ── the UI socket ──────────────────────────────────────────────────────────────────────────


@pytest.fixture
def runtime(monkeypatch):
    """A short runtime dir: a Unix socket's path is at most 107 bytes."""
    import shutil
    import tempfile

    root = tempfile.mkdtemp(prefix="aru", dir="/tmp")
    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", root)
    yield root
    shutil.rmtree(root, ignore_errors=True)


def test_the_socket_announces_through_the_one_announce_path(runtime):
    import httpx

    from auto_research import run_access
    from auto_research.hitl.ui import RunSocket
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import read_rows

    async def go():
        monitor = RunMonitor(run_id="r1", jsonl_path=run_access.ledger_path("r1"), chatter=10)
        control = RunControl(ledger=monitor)
        sock = RunSocket("r1", monitor=monitor)
        await sock.start()
        try:
            sock.attach_commands(_context(control, monitor=monitor))
            async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=str(run_access.socket_path("r1"))),
                                         base_url="http://run", timeout=30) as client:
                took = await client.post("/announce", json={"text": "Wrap up by noon."})
                empty = await client.post("/announce", json={"text": " "})
        finally:
            await sock.aclose()
        return took, empty, _kinds(control), list(read_rows(monitor.jsonl_path))

    took, empty, inboxes, rows = asyncio.run(go())
    assert took.status_code == 200 and took.json()["ok"], took.text
    assert empty.status_code == 409, empty.text
    assert all(inbox == [("announcement", "Wrap up by noon.")] for inbox in inboxes.values()), inboxes
    commands = [r["data"] for r in rows if r.get("event") == "hitl.command"]
    assert [(c["command"], c["source"]) for c in commands] == [("announce", "ui"), ("announce", "ui")]


# ── the run view ───────────────────────────────────────────────────────────────────────────


def test_the_run_view_shows_an_announcement_in_the_thread_and_queued_on_each_agent(tmp_path):
    """The thread holds the human's announcement (a human line, command ``announce``, the words); each agent's
    panel lists it among the words the human sent it, kind ``announcement``, queued until its next step shows it."""
    from auto_research.hitl.commands import announce_command
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import read_rows
    from tests.test_ui_server_launch_nav import _fold

    path = tmp_path / "monitor.jsonl"

    async def go():
        monitor = RunMonitor(chatter=1, jsonl_path=path)
        for _, name, _, _ in ROSTER:
            await monitor.open_instance(name, definition="analyst")
        control = RunControl(ledger=monitor)
        await announce_command(_context(control, monitor=monitor), "Use the 2-8 keV band.", source="telegram")
        (entry,) = control.drain_inbox("a1")
        control.shown("a1", [entry], turn="a1#2")

    asyncio.run(go())
    view, _ = _fold(list(read_rows(path)))
    events = view.snapshot()
    units = {e.data.instance: e.data for e in events if e.type == "unit"}
    assert [(s.kind, s.text, s.state) for s in units["reviewer"].steers] == [
        ("announcement", "Use the 2-8 keV band.", "queued")]
    assert [(s.kind, s.state, s.turn) for s in units["a1"].steers] == [("announcement", "delivered", "a1#2")]
    said = [e.data for e in events if e.type == "conversation" and e.data.command == "announce"]
    assert len(said) == 1 and said[0].sender == "human" and said[0].source == "telegram", said


def test_a_refused_announcement_shows_the_runs_refusal_under_the_humans_words(tmp_path):
    """Review F4 (module announce): with every roster unit stopped by its parent and no overseer, the
    announcement is refused; the thread keeps the human's line and, under it, the run's refusal (a notice
    from the run, command ``announce``), so the words never read as told to anyone. Each unit got no copy."""
    from auto_research.hitl.commands import announce_command
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import read_rows
    from ui.server.fold import RunView
    from ui.server.models import PlainSegment

    path = tmp_path / "monitor.jsonl"

    async def go():
        monitor = RunMonitor(chatter=1, jsonl_path=path)
        for _, name, _, _ in ROSTER:
            await monitor.open_instance(name, definition="analyst")
        control = RunControl(ledger=monitor)
        stopped = {key: "analyst_lead" for _, key, _, _ in ROSTER}
        reply = await announce_command(_context(control, stopped=stopped, monitor=monitor), "Wrap up.", source="ui")
        assert not reply.accepted

    asyncio.run(go())
    view = RunView(segments=lambda text: [PlainSegment(text=text)], alive=True)
    for row in read_rows(path):
        view.apply([row])
    events = view.snapshot()
    said = [(e.data.sender, e.data.command, "".join(s.text for s in e.data.text)) for e in events
            if e.type == "conversation" and e.data.command == "announce"]
    assert [(sender, command) for sender, command, _ in said] == [("human", "announce"), ("run", "announce")], said
    assert said[0][2] == "Wrap up." and "stopped by its parent" in said[1][2], said
    assert all(not e.data.steers for e in events if e.type == "unit")


# ── the terminal: one question at a time ───────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="announce row A5: every question open on the terminal shares one stdin read today")
def test_the_terminal_shows_and_answers_one_question_at_a_time_in_order(monkeypatch):
    """Main's ruling (d), 2026-12-17: two questions open at once on the terminal are shown one at a time, in the
    order asked; a typed line answers only the question shown, and the next is shown once it is answered."""
    import builtins
    import threading

    from auto_research.hitl import cli

    lines = ["first", "second"]
    typed = threading.Semaphore(0)  # the human types one line per release
    shown: list[tuple[str, int]] = []  # (question, lines typed when it was shown)
    count = {"typed": 0}

    def _input(*_a, **_k):
        typed.acquire(timeout=10)
        count["typed"] += 1
        return lines[count["typed"] - 1]

    monkeypatch.setattr(builtins, "input", _input)
    monkeypatch.setattr(cli, "_line_read", None)  # no read another test left waiting
    monkeypatch.setattr(cli, "_render", lambda query: shown.append((query.message, count["typed"])))

    async def go():
        one = asyncio.create_task(cli.cli_stdin_handler(HumanQuery(message="Q1", asked_by="a1")))
        await asyncio.sleep(0.05)
        two = asyncio.create_task(cli.cli_stdin_handler(HumanQuery(message="Q2", asked_by="reviewer")))
        await asyncio.sleep(0.05)
        typed.release()
        first = await asyncio.wait_for(one, 5)
        await asyncio.sleep(0.05)
        typed.release()
        second = await asyncio.wait_for(two, 5)
        return first.answer, second.answer

    assert asyncio.run(go()) == ("first", "second")
    assert shown == [("Q1", 0), ("Q2", 1)], shown


def test_a_terminal_question_answered_from_the_ui_hands_the_terminal_to_the_next(monkeypatch):
    """The UI answers the question the terminal shows (production's edge cancels the terminal's call): the next
    question is shown at once, and the line the human then types answers it (the read the first question left
    waiting serves it, the documented residual)."""
    import builtins
    import threading

    from auto_research.hitl import cli
    from auto_research.hitl.edge import HumanEdge

    typed = threading.Semaphore(0)
    shown: list[str] = []

    def _input(*_a, **_k):
        typed.acquire(timeout=10)
        return "typed"

    monkeypatch.setattr(builtins, "input", _input)
    monkeypatch.setattr(cli, "_line_read", None)
    monkeypatch.setattr(cli, "_render", lambda query: shown.append(query.message))

    async def go():
        edge = HumanEdge(cli.cli_stdin_handler)
        q1, q2 = HumanQuery(message="Q1", asked_by="a1"), HumanQuery(message="Q2", asked_by="reviewer")
        one = asyncio.create_task(edge(q1))
        await asyncio.sleep(0.05)
        two = asyncio.create_task(edge(q2))
        await asyncio.sleep(0.05)
        waiting = list(shown)
        assert edge.answer(q1.id, "from the UI") == (True, "")
        first = await asyncio.wait_for(one, 5)
        await asyncio.sleep(0.05)
        handed = list(shown)
        typed.release()
        second = await asyncio.wait_for(two, 5)
        return waiting, handed, first, second

    waiting, handed, first, second = asyncio.run(go())
    assert waiting == ["Q1"] and handed == ["Q1", "Q2"], (waiting, handed)
    assert (first.answer, first.source) == ("from the UI", "ui")
    assert (second.answer, second.source) == ("typed", "cli")


def test_a_late_reply_to_a_question_no_roster_unit_asked_is_refused_and_the_human_told():
    """A late reply-to the launch ping (asked by no unit of the roster) is refused by the one steer path, its refusal
    posted as is; nothing reaches any agent."""
    from auto_research.hitl.telegram import TelegramHandler

    async def go():
        control = RunControl()
        app = FakeTelegramApp()
        handler = TelegramHandler(app=app, chat_id="555")
        handler.attach_commands(_context(control))
        task, question_id = await _open_question(handler, "preflight")
        handler.on_message(_update("ok", reply_to=question_id))
        await asyncio.wait_for(task, 5)
        before = len(app.bot.sent)
        handler.on_message(_update("still there?", reply_to=question_id))
        await _settled(handler)
        return _kinds(control), app.bot.sent[before:]

    inboxes, sent = asyncio.run(go())
    assert all(inbox == [] for inbox in inboxes.values()), inboxes
    (told,) = [m["text"] for m in sent]
    assert "No unit named" in told and "preflight" in told, told

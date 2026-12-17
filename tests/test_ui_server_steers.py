"""Module ui_harness row H5 (``tmp_plan_module_ui_harness.md``; the user's report of 2026-12-17: a steer sent from an
agent's panel looked dropped once they switched panels, so they sent it twice): the run view keeps each steer the
human sent an agent, from the ledger, with where it stands.

```
steer box ─POST /steer─► hitl.command{steer,to,text} ─► inbox.put{from:human,kind:steer,msg_id} = queued
   ─► the agent's next step: inbox.shown{msg_ids,to,turn} = delivered     (inbox.cleared{msg_ids,reason} = not delivered)
```

The ledger is written by production's channel: a ``RunControl`` bound to a ``RunMonitor`` (``add_steer`` with the
defaults ``hitl.commands.steer_unit`` queues a steer with; ``drain_inbox`` and ``shown`` as a turn delivers it;
``requeue`` as a turn hands a shown text back unread; ``clear_inbox`` as a stop clears it), the agent opened by
``RunMonitor.open_instance``; folded by production's fold (``ui.server.fold.RunView``). Quick."""

from __future__ import annotations

import asyncio
from pathlib import Path


def _channel(path: Path, *agents: str):
    """A run's channel over the ledger ``path``, with ``agents`` opened on it."""
    from auto_research.monitor import RunMonitor
    from auto_research.run_control import RunControl

    path.parent.mkdir(parents=True, exist_ok=True)
    monitor = RunMonitor(chatter=1, jsonl_path=path)

    async def open_all() -> None:
        for name in agents:
            await monitor.open_instance(name, definition="analyst")

    asyncio.run(open_all())
    return RunControl(ledger=monitor)


def _steers(path: Path) -> dict[str, list]:
    from auto_research.monitor.events import read_rows
    from tests.test_ui_server_launch_nav import _fold

    view, _ = _fold(list(read_rows(path)))
    return {e.data.instance: [(s.text, s.state, s.turn, s.reason) for s in e.data.steers]
            for e in view.snapshot() if e.type == "unit"}


def test_h5_a_steer_waits_queued_until_the_agents_next_step_shows_it(tmp_path):
    """Two steers to the lead while it is inside one long call: both read queued, in the order sent, each with
    the time it was sent; once its next step shows the first, that one reads delivered in that turn."""
    path = tmp_path / "monitor.jsonl"
    control = _channel(path, "lead")
    control.add_steer("lead", "Use the 2-8 keV band.")
    control.add_steer("lead", "Report the ratio too.")
    assert _steers(path)["lead"] == [("Use the 2-8 keV band.", "queued", None, None),
                                     ("Report the ratio too.", "queued", None, None)]
    first, second = control.drain_inbox("lead")
    control.shown("lead", [first], turn="lead#3")
    control.requeue("lead", [second])  # the turn ends having read only the first
    assert _steers(path)["lead"] == [("Use the 2-8 keV band.", "delivered", "lead#3", None),
                                     ("Report the ratio too.", "queued", None, None)]

    from auto_research.monitor.events import read_rows
    from tests.test_ui_server_launch_nav import _fold

    view, _ = _fold(list(read_rows(path)))
    (lead,) = [e.data for e in view.snapshot() if e.type == "unit" and e.data.instance == "lead"]
    assert all(s.sent_at for s in lead.steers) and lead.steers[0].state_at, lead.steers


def test_h5_a_steer_shown_then_handed_back_unread_is_queued_again(tmp_path):
    path = tmp_path / "monitor.jsonl"
    control = _channel(path, "lead")
    control.add_steer("lead", "Check the background.")
    (entry,) = control.drain_inbox("lead")
    control.shown("lead", [entry], turn="lead#2")
    entry.noted = True  # as `Inbox.requeue` marks a shown text
    control.requeue("lead", [entry])
    assert _steers(path)["lead"] == [("Check the background.", "queued", None, None)]


def test_h5_a_cleared_steer_reads_not_delivered_with_why(tmp_path):
    path = tmp_path / "monitor.jsonl"
    control = _channel(path, "lead")
    control.add_steer("lead", "Stop fitting.")
    control.clear_inbox("lead", reason="the run was stopped")
    assert _steers(path)["lead"] == [("Stop fitting.", "not_delivered", None, "the run was stopped")]


def test_h5_only_the_humans_steers_are_listed_each_under_the_agent_it_was_sent_to(tmp_path):
    """A child's report, a peer's message and the human's reply to a question reach the same inbox; they are
    not steers the human sent and are not listed. A steer to the worker is listed under the worker only."""
    path = tmp_path / "monitor.jsonl"
    control = _channel(path, "lead", "worker")
    control.add_steer("lead", "a report", sender="lead/c1", kind="report", msg_id="report/lead/c1/brief")
    control.add_steer("lead", "a peer's note", sender="worker", kind="message")
    control.add_steer("lead", "the human's answer", sender="human", kind="reply")
    control.add_steer("worker", "Use the 2-8 keV band.")
    assert _steers(path) == {"lead": [], "worker": [("Use the 2-8 keV band.", "queued", None, None)]}


def test_h5_a_steer_put_before_its_agent_opens_is_attached_when_the_agent_opens(tmp_path):
    """The fold keeps a steer outside its units: a steer put to an agent whose ``unit.spawn`` line has not come
    (a re-opened seat, a put racing the open) reads queued on the agent from the line that opens it."""
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import read_rows
    from auto_research.run_control import RunControl
    from tests.test_ui_server_launch_nav import _fold

    path = tmp_path / "monitor.jsonl"
    monitor = RunMonitor(chatter=1, jsonl_path=path)
    control = RunControl(ledger=monitor)
    control.add_steer("lead", "Use the 2-8 keV band.")
    view, _ = _fold(list(read_rows(path)))
    assert not [e for e in view.snapshot() if e.type == "unit"]

    asyncio.run(monitor.open_instance("lead", definition="analyst"))
    assert _steers(path)["lead"] == [("Use the 2-8 keV band.", "queued", None, None)]


def test_h5_a_parents_stop_clears_the_stopped_agents_steer_not_delivered_with_the_stops_reason(tmp_path):
    """Through production's stop (``Spawner.stop`` of the oracle's run, called as the ``stop`` tool calls it): the
    human's steer waiting in the librarian's inbox is cleared by the stop with its reason, and the fold reads it
    not delivered, with that reason."""
    from tests.invariants.drivers import open_run
    from tests.test_subtree_stop import LIBRARIAN, _filed, _rows, _run
    from tests.test_ui_server_launch_nav import _fold

    async def go():
        async with open_run(tmp_path, workers=1) as run:
            async def stop(sent):
                run.control.add_steer(LIBRARIAN, "Check the background.")
                await run.spawner.stop("reviewer", LIBRARIAN, call="s1")
                return _filed()[0]

            turn = await run.turn("reviewer", [stop, _filed()[1]])
            return turn, _rows(run)

    turn, rows = _run(go())
    assert turn.filed, turn.error
    (cleared,) = [r["data"] for r in rows if r["event"] == "inbox.cleared" and r["data"].get("to") == LIBRARIAN
                  and r["data"].get("msg_ids")]
    assert cleared["reason"] == "stopped by reviewer", cleared
    view, _ = _fold(rows)
    (librarian,) = [e.data for e in view.snapshot() if e.type == "unit" and e.data.instance == LIBRARIAN]
    assert [(s.text, s.state, s.reason) for s in librarian.steers] == [
        ("Check the background.", "not_delivered", cleared["reason"])], librarian.steers

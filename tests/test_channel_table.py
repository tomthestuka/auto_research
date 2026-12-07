"""Row T1 (module ui_runtime, step 6b tail; main's rulings 2, 3, 5, 7, 8 of 2026-12-07 and ui_server's (2), (b)).

One table of human channels in ``hitl.resolve`` (name → handler, the variables it reads, whether a detached run
may use it), read by ``build_human_handler``, the CLI's ``--human`` choices, ``run_access`` and the check entry; a
reply's ``source`` is the table's channel name; ``.env`` is loaded before the run builds its handler ([F31]); a
notice the edge only recorded is not a notice the human was told; a failing channel leaves the UI answering.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from auto_research.monitor import RunMonitor
from auto_research.monitor.events import read_rows
from auto_research.schemas import HumanQuery

SRC = Path(__file__).resolve().parents[1] / "src"


def test_one_table_names_every_channel_and_every_reader_reads_it():
    from auto_research import run_access
    from auto_research.cli.main import build_parser
    from auto_research.hitl import resolve

    table = resolve.CHANNELS
    assert {"ui", "none", "cli", "telegram", "slack", "whatsapp"} <= set(table)
    assert table["cli"].detached is False and table["ui"].detached is True
    assert "TELEGRAM_BOT_TOKEN" in table["telegram"].env_vars
    choices = next(a for a in build_parser()._actions if "--human" in a.option_strings).choices
    assert set(choices) == set(table) | {"auto"}
    assert {c.name for c in run_access.channels()} == set(table)
    # The connector's own constructor reads the table's variables: one list of key names.
    from auto_research.hitl.telegram import TelegramHandler

    assert TelegramHandler.ENV_VARS is table["telegram"].env_vars


def test_a_reply_s_source_is_the_channel_s_name_never_a_class():
    from auto_research.hitl import resolve
    from auto_research.hitl.edge import HumanEdge
    from tests.doubles import ScriptedHuman

    edge = HumanEdge(ScriptedHuman(["fine"]))
    response = asyncio.run(edge(HumanQuery(kind="blocked", message="m", asked_by="a")))
    assert response.source in resolve.CHANNELS  # a stand-in channel is named by the connector it stands in for
    assert response.source == "telegram"


def test_a_record_only_notice_does_not_say_the_human_was_told(tmp_path):
    """Ruling 5: on a channel that posts nothing (CLI, a UI-only run) a harness fault's notice is a ledger line,
    and the run records the human untold; the mirror of seat texts writes no hitl.notice."""
    from auto_research.graph.runtime import _tell_human_of_fault
    from auto_research.harness.loop import HarnessFault
    from auto_research.hitl.edge import HumanEdge

    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "m.jsonl", chatter=10)
    fault = HarnessFault(agent="reviewer", action="review", cause=RuntimeError("x"))
    assert asyncio.run(_tell_human_of_fault(fault, HumanEdge(None, monitor=monitor))) is False


def test_a_failing_channel_leaves_the_ui_answering_and_says_so(tmp_path):
    """Ruling 7: the channel's error is recorded, the UI shows a notice, and the UI's answer still arrives."""
    from auto_research.hitl.edge import HumanEdge

    class Broken:
        async def __call__(self, query):
            raise ConnectionError("telegram unreachable")

    monitor = RunMonitor(run_id="r2", jsonl_path=tmp_path / "m.jsonl", chatter=10)
    edge = HumanEdge(Broken(), monitor=monitor)

    async def go():
        query = HumanQuery(kind="blocked", message="m", asked_by="a")
        waiting = asyncio.create_task(edge(query))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if query.id in edge.open_ids():
                break
        await asyncio.sleep(0.05)
        assert not waiting.done()
        assert edge.answer(query.id, "from the UI")[0]
        return await waiting

    response = asyncio.run(go())
    assert response.answer == "from the UI" and response.source == "ui"
    notices = [r["data"]["text"] for r in read_rows(monitor.jsonl_path) if r["event"] == "hitl.notice"]
    assert any("telegram unreachable" in n and "answer here" in n for n in notices)


def test_the_check_refuses_auto_unknown_and_unavailable_channels_at_channel(tmp_path, monkeypatch):
    from auto_research import run_access

    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "rt"))
    # Set but empty in the process: the launch reads it unset, whatever the machine's ``.env`` holds (the
    # ``--check`` subprocess reads the repository's own ``.env``; review T1 #2).
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    topology = run_access.default_topology()
    for channel in ("auto", "carrier_pigeon", "cli"):
        found = run_access.check({"question": "q"}, topology, channel)
        assert [p.path for p in found] == ["/channel"], channel
    unset = run_access.check({"question": "q"}, topology, "telegram")
    assert [p.path for p in unset] == ["/channel"] and "TELEGRAM_BOT_TOKEN" in unset[0].message
    assert run_access.check({"question": "q"}, topology, "ui") == []
    with pytest.raises(ValueError, match="TELEGRAM_BOT_TOKEN"):  # the launch refuses by the same rule
        run_access.launch({"question": "q"}, topology, channel="telegram")


def test_the_run_loads_dot_env_before_it_builds_its_human_channel(tmp_path):
    """[F31]: a channel configured only in ``.env`` starts; the CLI's handler is built after the file is read."""
    code = (
        "import os, sys, pathlib, auto_research.env as env\n"
        "env._ENV_FILE = pathlib.Path(sys.argv[1])\n"
        "from auto_research.graph import runtime\n"
        "seen = {}\n"
        "def spy(handler, channel):\n"
        "    seen['token'] = os.environ.get('AR_T1_PROBE')\n"
        "    raise SystemExit(0)\n"
        "runtime.resolve_handler = spy\n"
        "import asyncio\n"
        "try:\n"
        "    asyncio.run(runtime.run_research('q', human_channel='none', run_id='t1'))\n"
        "except SystemExit:\n"
        "    pass\n"
        "print(seen.get('token'))\n"
    )
    env_file = tmp_path / ".env"
    env_file.write_text("AR_T1_PROBE=present\n")
    done = subprocess.run([sys.executable, "-c", code, str(env_file)], capture_output=True, text=True, timeout=300,
                          env={**{k: v for k, v in os.environ.items() if k != "AR_T1_PROBE"},
                               "PYTHONPATH": str(SRC),
                               "AUTO_RESEARCH_RUNTIME_DIR": str(tmp_path / "rt")})
    assert done.stdout.strip().splitlines()[-1] == "present", done.stderr[-2000:]


def test_the_oracle_s_human_passes_the_edge(tmp_path):
    """Ruling 6: the oracle's drivers wire the person at the channel as ``run_research`` does, inside the edge."""
    from auto_research.hitl.edge import HumanEdge
    from tests.invariants import drivers

    run = drivers.Run(tmp_path, human=["ok"])
    assert isinstance(run.human_handler, HumanEdge) and run.human_handler.inner is run.human


class _Posting:
    """A channel that posts notices (its ``notify``), as a chat connector does."""

    def __init__(self) -> None:
        self.posted: list[str] = []

    async def __call__(self, query):
        raise AssertionError("no question is asked here")

    async def notify(self, text: str) -> None:
        self.posted.append(text)


def _notices(monitor) -> list[str]:
    return [r["data"]["text"] for r in read_rows(monitor.jsonl_path) if r["event"] == "hitl.notice"]


def test_every_told_reader_counts_only_a_channel_s_post(tmp_path):
    """Ruling 5, each reader of "was the human told": a parent's fault notice (``guard.channel._notice``),
    the restart alert (``Spawner``), a resumed seat's notice (``SeatRouter``) and the stop checklist read
    told only through a channel that posts; a UI-only edge records the line for the UI and reads untold."""
    from auto_research.graph.runtime import _interrupt_cleanup
    from auto_research.guard import channel as guard_channel
    from auto_research.hitl.edge import HumanEdge
    from auto_research.hitl.router import HUMAN, SeatRouter
    from auto_research.run_control import RunControl
    from auto_research.units.run import ChildTurn, SpawnRefused
    from auto_research.units.spawn import RESTART, Spawner

    def edges(name):
        monitor = RunMonitor(run_id=name, jsonl_path=tmp_path / f"{name}.jsonl", chatter=10)
        posting = _Posting()
        return HumanEdge(None, monitor=monitor), HumanEdge(posting, monitor=monitor), posting, monitor

    # guard.channel._notice: a fault notice to the human parent.
    ui_only, chat, posting, monitor = edges("tell")
    for edge, told in ((ui_only, False), (chat, True)):
        role = SimpleNamespace(channel=SimpleNamespace(human_handler=edge), run_control=None)
        assert asyncio.run(guard_channel._notice(role, HUMAN, "reviewer", "fault"))[0] is told
    assert posting.posted == ["fault"] and _notices(monitor) == ["fault", "fault"]

    # The restart alert to the human (the refusal line's ``delivered``).
    def alert(edge):
        failed = [ChildTurn(child="alpha", key="brief/1", failed=True)]
        refused = SpawnRefused(RESTART, "3 of 5")
        refused.failed = failed
        spawner = SimpleNamespace(_above=lambda parent: HUMAN, _alerted=set(), run=SimpleNamespace(restart_window=5),
                                  context=SimpleNamespace(router=SimpleNamespace(human_handler=edge)))
        return asyncio.run(Spawner._alert(spawner, "reviewer", "spawn", refused))

    ui_only, chat, posting, monitor = edges("alert")
    assert alert(ui_only)["delivered"] is False and alert(chat)["delivered"] is True
    assert len(posting.posted) == 1 and len(_notices(monitor)) == 2

    # A resumed seat's notice to the human (SeatRouter): posted on a chat; on a UI-only edge its hitl.notice line
    # alone, no error recorded (row T4, main's ruling 3: one record per fault).
    ui_only, chat, posting, monitor = edges("seat")
    for edge in (ui_only, chat):
        router = SeatRouter(RunControl(ledger=monitor), human_handler=edge, monitor=monitor)
        asyncio.run(router._notify_human("resumed"))
    errors = [r for r in read_rows(monitor.jsonl_path) if r["event"] == "channel.notice.error"]
    assert errors == [] and posting.posted == ["resumed"] and _notices(monitor) == ["resumed", "resumed"]

    # The stop checklist: "sent" through a channel that posts; on a UI-only edge recorded for the UI only.
    for name, posts in (("stop_ui", False), ("stop_chat", True)):
        ui_only, chat, posting, monitor = edges(name)
        edge = chat if posts else ui_only
        control = RunControl(ledger=monitor)
        control.interrupt("test", by="human")

        async def stop():
            await _interrupt_cleanup(control, sandboxes=[], mcp_client=None, human_handler=edge, monitor=monitor)

        asyncio.run(stop())
        steps = {r["data"]["step"] for r in read_rows(monitor.jsonl_path) if r["event"] == "run.interrupt.step"}
        assert ("stop_checklist" in steps) is posts and ("stop_checklist_recorded" in steps) is not posts, name
        assert bool(posting.posted) is posts and _notices(monitor), name  # recorded for the UI either way


def test_the_mirror_posts_to_the_channel_and_writes_no_notice(tmp_path):
    """Ruling 5: a seat-to-seat text reaches the channel's ``notify`` straight; the ledger holds no
    ``hitl.notice`` for it (the UI shows ``channel.message``)."""
    from auto_research.hitl.edge import HumanEdge
    from auto_research.hitl.router import SeatRouter
    from auto_research.run_control import RunControl

    monitor = RunMonitor(run_id="m", jsonl_path=tmp_path / "m.jsonl", chatter=10)
    posting = _Posting()

    async def go():
        router = SeatRouter(RunControl(ledger=monitor), human_handler=HumanEdge(posting, monitor=monitor),
                            monitor=monitor)
        router.register("a", SimpleNamespace(has_kept_turn=lambda: False))
        router.register("b", SimpleNamespace(has_kept_turn=lambda: False))
        await router.send("a", "b", "which band?")
        for _ in range(100):
            if posting.posted:
                break
            await asyncio.sleep(0.01)

    asyncio.run(go())
    assert len(posting.posted) == 1 and "which band?" in posting.posted[0]
    assert _notices(monitor) == []


def test_after_a_failing_channel_the_ui_waits_only_for_the_rest_of_the_window(tmp_path, monkeypatch):
    """Ruling 7: the window runs from the question; when the UI does not answer, the channel's own error is
    raised at the window's end (not a fresh window after the failure)."""
    import time

    from auto_research.hitl import resolve
    from auto_research.hitl.edge import HumanEdge

    monkeypatch.setattr(resolve, "response_timeout_s", lambda: 0.6)

    class Late:
        async def __call__(self, query):
            await asyncio.sleep(0.4)
            raise ConnectionError("telegram unreachable")

    edge = HumanEdge(Late())
    started = time.monotonic()
    with pytest.raises(ConnectionError, match="telegram unreachable"):
        asyncio.run(edge(HumanQuery(kind="blocked", message="m", asked_by="a")))
    elapsed = time.monotonic() - started
    assert 0.55 <= elapsed < 0.9, elapsed


def test_the_launch_ping_names_a_failed_channel_s_error(tmp_path):
    """Review T1 #1: a launch ping whose channel failed (and the UI did not answer) names the channel's error,
    not a silent channel."""
    from auto_research.hitl.edge import HumanEdge
    from auto_research.hitl.resolve import make_human_channel_check

    class Broken:
        async def __call__(self, query):
            raise ConnectionError("Chat not found")

    check = make_human_channel_check(HumanEdge(Broken()), timeout_s=0.3)
    with pytest.raises(RuntimeError, match="ping failed: Chat not found"):
        asyncio.run(check())


def _hitl_lines(monitor) -> list[tuple[str, dict]]:
    return [(r["event"], r["data"]) for r in read_rows(monitor.jsonl_path)
            if r["event"].startswith(("hitl.", "channel.notice"))]


def test_a_restart_alert_on_a_channel_that_posts_nothing_is_recorded_once(tmp_path):
    """Row T4 (main's ruling 3, one record per fault): the restart alert a parent's refusals raise again for the
    same failed turn is one ``hitl.notice`` on a UI-only run, as it is one post on a chat; the refusal line
    says it was recorded, never that its notice failed."""
    from auto_research.hitl.edge import HumanEdge
    from auto_research.hitl.router import HUMAN
    from auto_research.units.run import ChildTurn, SpawnRefused
    from auto_research.units.spawn import RESTART, Spawner

    for name, posts in (("ui", False), ("chat", True)):
        monitor = RunMonitor(run_id=name, jsonl_path=tmp_path / f"{name}.jsonl", chatter=10)
        posting = _Posting()
        edge = HumanEdge(posting if posts else None, monitor=monitor)
        spawner = SimpleNamespace(_above=lambda parent: HUMAN, _alerted=set(), run=SimpleNamespace(restart_window=5),
                                  context=SimpleNamespace(router=SimpleNamespace(human_handler=edge)))
        refused = SpawnRefused(RESTART, "3 of 5")
        refused.failed = [ChildTurn(child="alpha", key="brief/1", failed=True)]
        first = asyncio.run(Spawner._alert(spawner, "reviewer", "spawn", refused))
        again = asyncio.run(Spawner._alert(spawner, "reviewer", "spawn", refused))
        assert first["delivered"] is posts and "notice_error" not in first, name
        if posts:
            assert again["delivered"] == "earlier", name
        else:
            assert first["recorded"] is True and again["delivered"] is False and again["recorded"] == "earlier"
            assert "notice_error" not in again
        assert [event for event, _ in _hitl_lines(monitor)] == ["hitl.notice"], name
        assert len(posting.posted) == int(posts), name


def test_a_terminal_that_fails_is_one_notice_line_naming_its_error(tmp_path, monkeypatch):
    """Row T4 (ruling 3): the channel's failure is recorded once, as the notice the UI shows (naming the channel
    and its error), not as an error line beside a notice line."""
    from auto_research.hitl import resolve
    from auto_research.hitl.edge import HumanEdge

    monkeypatch.setattr(resolve, "response_timeout_s", lambda: 5)

    async def terminal(query):
        raise EOFError("stdin closed")

    monitor = RunMonitor(run_id="t", jsonl_path=tmp_path / "t.jsonl", chatter=10)
    edge = HumanEdge(terminal, monitor=monitor)

    async def go():
        query = HumanQuery(kind="blocked", message="m", asked_by="a")
        waiting = asyncio.create_task(edge(query))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if _hitl_lines(monitor):
                break
        assert edge.answer(query.id, "from the UI")[0]
        return await waiting

    assert asyncio.run(go()).answer == "from the UI"
    ((event, data),) = _hitl_lines(monitor)
    assert event == "hitl.notice" and "stdin closed" in data["text"] and "EOFError" in data["error"]


def test_a_resumed_run_reads_a_restart_alert_recorded_for_the_ui_as_raised(tmp_path):
    """Row T4 (review T4 #3): a resume rebuilds the alerts already raised from the refusal lines, a ``recorded``
    one (a channel that posts nothing) included, so the resumed run writes no second ``hitl.notice`` for it; a
    failed notice (``notice_error``) is raised again."""
    from auto_research.units.spawn import RESTART, alerted_notices

    def line(notice, **data):
        return {"event": "spawn.refused", "data": {"rule": RESTART, "notice": notice, "told": "human", **data}}

    rows = [line("restart/a/x/brief/1", delivered=False, recorded=True),
            line("restart/a/y/brief/1", delivered=False, recorded="earlier"),
            line("restart/a/z/brief/1", delivered=True),
            line("restart/a/w/brief/1", delivered=False, notice_error="RuntimeError('down')")]
    assert alerted_notices(rows) == {"restart/a/x/brief/1", "restart/a/y/brief/1", "restart/a/z/brief/1"}

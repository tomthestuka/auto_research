"""Row H (module ui_runtime, step 6b): the human edge on two front-ends (user ruling 2026-12-07, round 3).

Every human question of a run passes ``hitl.base.resolve_human`` to one ``hitl.edge.HumanEdge``: it waits on the
run's channel (Telegram, CLI, … or none for ``--human ui``) and on an answer from the UI at once; the first answer
wins, the other wait is cancelled, a UI answer is echoed to the channel. ``HumanResponse.source`` names where the
answer came from, and the reply lines carry it. The person at the channel is the one thing faked
(``tests.doubles.ScriptedHuman``, or a person who never answers, below).
"""

from __future__ import annotations

import asyncio
import time

import pytest

from auto_research.monitor import RunMonitor
from auto_research.monitor.events import read_rows
from auto_research.run_control import STOP_SENTINEL, RunControl
from auto_research.schemas import HumanQuery
from tests.doubles import ScriptedHuman


class _SilentPerson:
    """A channel whose person never answers (a Telegram chat nobody reads): its wait is cancelled when the UI
    answers first. ``notices`` are what the channel posted; ``cancelled`` whether its wait was cut."""

    def __init__(self) -> None:
        self.notices: list[str] = []
        self.cancelled = False

    async def notify(self, text: str) -> None:
        self.notices.append(text)

    async def __call__(self, query):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            self.cancelled = True
            raise


def _query(text: str = "which band?") -> HumanQuery:
    return HumanQuery(kind="clarify_science", message=text, asked_by="analyst_a")


async def _until_open(edge, query_id: str) -> None:
    for _ in range(200):
        if query_id in edge.open_ids():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"{query_id} never opened")


def test_a_ui_only_run_waits_for_the_ui_s_answer():
    from auto_research.hitl.resolve import build_human_handler

    edge = build_human_handler("ui")
    assert edge.channel_name == "ui"

    async def go():
        query = _query()
        waiting = asyncio.create_task(edge(query))
        await _until_open(edge, query.id)
        assert edge.answer(query.id, "the 2-8 keV band") == (True, "")
        response = await waiting
        assert (response.answer, response.source, response.query_id) == ("the 2-8 keV band", "ui", query.id)
        accepted, reason = edge.answer(query.id, "again")
        assert not accepted and "not open" in reason
        assert edge.open_ids() == []

    asyncio.run(go())


def test_the_channel_answering_first_closes_the_ui_s_question():
    from auto_research.hitl.edge import HumanEdge

    person = ScriptedHuman(["from my phone"])
    edge = HumanEdge(person)

    async def go():
        query = _query()
        response = await edge(query)
        assert response.answer == "from my phone" and response.source not in (None, "ui")
        assert edge.answer(query.id, "late")[0] is False

    asyncio.run(go())


def test_the_ui_answering_first_cancels_the_channel_s_wait_and_echoes_there():
    from auto_research.hitl.edge import HumanEdge

    person = _SilentPerson()
    edge = HumanEdge(person)

    async def go():
        query = _query()
        waiting = asyncio.create_task(edge(query))
        await _until_open(edge, query.id)
        assert edge.answer(query.id, "use 2-8 keV")[0]
        response = await waiting
        assert response.source == "ui" and response.answer == "use 2-8 keV"
        await asyncio.sleep(0)
        assert person.cancelled
        assert any("use 2-8 keV" in notice for notice in person.notices)

    asyncio.run(go())


def test_a_ui_only_question_times_out_in_the_response_window(monkeypatch):
    from auto_research.hitl import resolve
    from auto_research.hitl.edge import HumanEdge

    monkeypatch.setattr(resolve, "response_timeout_s", lambda: 0.3)
    edge = HumanEdge(None)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        asyncio.run(edge(_query()))
    assert time.monotonic() - started < 5


def test_a_stop_unblocks_a_ui_only_question():
    from auto_research.hitl.edge import HumanEdge

    control = RunControl()
    edge = HumanEdge(None, run_control=control)

    async def go():
        query = _query()
        waiting = asyncio.create_task(edge(query))
        await _until_open(edge, query.id)
        control.interrupt("human /stop")
        response = await asyncio.wait_for(waiting, 5)
        assert response.answer == STOP_SENTINEL

    asyncio.run(go())


def test_a_notice_is_on_the_ledger_and_reaches_the_channel(tmp_path):
    from auto_research.hitl.edge import HumanEdge

    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "monitor.jsonl", chatter=10)
    person = ScriptedHuman([])
    edge = HumanEdge(person, monitor=monitor)
    asyncio.run(edge.notify("the run stopped: checklist"))
    assert person.notices == ["the run stopped: checklist"]
    notices = [row["data"] for row in read_rows(monitor.jsonl_path) if row["event"] == "hitl.notice"]
    assert notices == [{"text": "the run stopped: checklist"}]


def test_the_edge_offers_exactly_what_its_channel_offers():
    from auto_research.hitl.edge import HumanEdge

    assert not hasattr(HumanEdge(_SilentPerson()), "attach_commands")
    assert hasattr(HumanEdge(_SilentPerson()), "notify")  # its own: the ledger line, then the channel's

    class Commanding(_SilentPerson):
        def attach_commands(self, ctx):
            self.ctx = ctx

    inner = Commanding()
    HumanEdge(inner).attach_commands("ctx")
    assert inner.ctx == "ctx"


def test_every_attended_run_s_handler_is_an_edge_recording_its_channel_as_before():
    """``resolve_handler`` wraps every channel; ``run.start`` records the channel as it did (a resume of a run
    launched before row H reads the same name), ``ui`` for a UI-only run."""
    from auto_research.graph.runtime import _channel_name
    from auto_research.hitl.edge import HumanEdge
    from auto_research.hitl.resolve import resolve_handler

    person = ScriptedHuman([])
    edge = resolve_handler(person, None)
    assert isinstance(edge, HumanEdge) and resolve_handler(edge, None) is edge
    assert _channel_name(edge) == "ScriptedHuman"
    assert _channel_name(resolve_handler(None, "ui")) == "ui"
    assert resolve_handler(None, "none") is None


def test_the_cli_and_the_detached_client_take_the_ui_channel():
    from auto_research.cli.main import build_parser

    assert build_parser().parse_args(["q", "--human", "ui"]).human == "ui"


def test_a_seat_s_question_answered_from_the_ui_is_recorded_with_its_source(tmp_path):
    from auto_research.hitl.edge import HumanEdge
    from auto_research.hitl.router import SeatRouter

    monitor = RunMonitor(run_id="r2", jsonl_path=tmp_path / "monitor.jsonl", chatter=10)
    control = RunControl(ledger=monitor)
    edge = HumanEdge(None, monitor=monitor, run_control=control)
    router = SeatRouter(control, human_handler=edge, monitor=monitor)
    got: list[str] = []

    async def deliver(text, handles, kind):
        got.append(text)

    async def go():
        query = _query()
        router.ask_human(query, deliver=deliver)
        await _until_open(edge, query.id)
        edge.answer(query.id, "yes")
        for _ in range(200):
            if got:
                break
            await asyncio.sleep(0.01)

    asyncio.run(go())
    replies = [row["data"] for row in read_rows(monitor.jsonl_path) if row["event"] == "channel.reply"]
    assert got and replies and replies[0]["source"] == "ui"


def test_a_blank_ui_answer_is_refused_and_the_question_stays_open():
    from auto_research.hitl.edge import HumanEdge

    edge = HumanEdge(None)

    async def go():
        query = _query()
        waiting = asyncio.create_task(edge(query))
        await _until_open(edge, query.id)
        accepted, reason = edge.answer(query.id, "  \n")
        assert not accepted and "empty" in reason and edge.open_ids() == [query.id]
        assert edge.answer(query.id, "2-8 keV")[0]
        assert (await waiting).answer == "2-8 keV"

    asyncio.run(go())


def test_a_slow_channel_echo_does_not_hold_the_ui_s_answer():
    from auto_research.hitl.edge import HumanEdge

    class _SlowPost(_SilentPerson):
        async def notify(self, text: str) -> None:
            await asyncio.sleep(3600)

    edge = HumanEdge(_SlowPost())

    async def go():
        query = _query()
        waiting = asyncio.create_task(edge(query))
        await _until_open(edge, query.id)
        edge.answer(query.id, "use 2-8 keV")
        response = await asyncio.wait_for(waiting, 2)
        assert response.answer == "use 2-8 keV" and response.source == "ui"

    asyncio.run(go())


def test_a_channel_answer_arriving_with_the_ui_s_is_kept_on_the_ledger(tmp_path):
    """The channel's call has finished, the edge has not yet read it, and the UI answers: the UI's answer
    (which it was told was taken) wins, and the channel's words are recorded, never dropped unseen."""
    from auto_research.hitl.edge import HumanEdge
    from auto_research.schemas import HumanResponse

    class _Quick(_SilentPerson):
        def __call__(self, query):  # answers at once, so its call ends one loop step after it starts
            return HumanResponse(query_id=query.id, answer="from my phone", source="telegram")

    monitor = RunMonitor(run_id="r3", jsonl_path=tmp_path / "monitor.jsonl", chatter=10)
    person = _Quick()
    edge = HumanEdge(person, monitor=monitor)

    async def go():
        query = _query()
        waiting = asyncio.create_task(edge(query))
        await asyncio.sleep(0)  # the edge opens the question and starts the channel's call
        await asyncio.sleep(0)  # the channel's call ends; the edge has not resumed
        assert edge.answer(query.id, "from the UI")[0]
        response = await waiting
        await asyncio.sleep(0.05)
        return query.id, response

    query_id, response = asyncio.run(go())
    assert (response.answer, response.source) == ("from the UI", "ui")
    dropped = [row["data"] for row in read_rows(monitor.jsonl_path) if row["event"] == "hitl.answer_dropped"]
    assert dropped == [{"query_id": query_id, "source": "telegram", "text": "from my phone"}]
    assert any("was not taken" in notice for notice in person.notices)

"""A unit's harness fault is told to its parent once (§9.3.8, Phase 3 step 1 A2 review): the unit's
own notice (``agents.loop_hooks.ParentNotice``, which sets ``HarnessFault.told``) stands, and the
channel's resume notice skips a fault already told to its recipient, and names the cause otherwise
(the debate's and the graph's notices went with step 6a row S: a child's failure reaches its parent
through the spawn registry's delivery, ``tests/test_spawn.py``). Driven through
``SeatRouter._resume``; the units are stand-ins whose turns raise the failure under test. Each
harness fault comes from a real ``run_loop`` turn whose tool raises, with the production
``ParentNotice`` hook deciding ``told`` (A3): told when the parent's inbox is on the unit's channel.
"""

from __future__ import annotations

import asyncio

import pytest

from types import SimpleNamespace

from auto_research.guard.channel import ParentNotice
from auto_research.harness.loop import HarnessFault, Hook, ModelCallFailed, run_loop
from auto_research.harness.tools import Tool, ToolOutcome, ToolSet
from auto_research.hitl.router import SeatRouter
from auto_research.models.types import ModelMessage, ModelResponse, ToolCall
from auto_research.run_control import RunControl

LEAD = "analyst_lead"


class _Host:
    label = "unit"

    def __init__(self, agent):
        self.agent = agent

    async def record(self, kind, *, level, summary, data=None):
        return None

    def part(self, kind, **extra):
        return {}

    async def model_turn(self, response, iteration, *, in_history, definitions):
        return None


class _Model:
    def __init__(self, name: str = "web_fetch"):
        self.name = name

    async def call(self, messages, **kwargs):
        return ModelResponse(stop="tool_use", tool_calls=[ToolCall(id="c1", name=self.name, arguments={})])


def _fault(agent: str, *, parent: str | None = None, control: RunControl | None = None,
           action: str = "resume", cause: BaseException | None = None,
           accepted: bool = False, human=None) -> HarnessFault:
    """The HarnessFault a real loop turn of ``agent`` raises when its tool faults (``cause``,
    default an ``OSError``), with the production ``ParentNotice``: a spawned unit (``parent``, its
    pointer, step 6a row S) whose resumed turn (``action``) faulted is told to its parent on the unit's
    channel (``control``; a fresh turn's failure its spawner delivers); the root (``human`` attending)
    tells the human. ``accepted``: the turn's ``turn_end`` is accepted first and the fault comes after
    it (the text drain after the call raises)."""
    role = "librarian_io" if agent.startswith("librarian") else "analyst"
    router = None
    if parent is not None:
        control = control or RunControl()
        router = SeatRouter(control)
        router.register(parent, _Seat(None))
    elif human is not None:
        control = control or RunControl()
        router = SeatRouter(control, human, mirror=False)
    unit = SimpleNamespace(role=role, channel=router, run_control=control, parent_instance=parent)

    async def broken(args):
        raise cause if cause is not None else OSError("disk full")

    async def accept(args):
        return ToolOutcome(text="Turn ended.")

    schema = {"type": "object", "properties": {}}
    tools = ToolSet([Tool(name="web_fetch", description="", input_schema=schema, execute=broken),
                     Tool(name="turn_end", description="", input_schema=schema, execute=accept, terminal=True)])

    class DrainFault(Hook):
        async def inject(self, ctx, *, boundary):
            if accepted and not boundary:
                raise RuntimeError("inbox broke")
            return ()

    async def go():
        try:
            await run_loop(model=_Model("turn_end" if accepted else "web_fetch"),
                           messages=[ModelMessage(role="user", content="t")], tools=tools,
                           host=_Host(agent), action=action, turn_id="t", cap=3,
                           hooks=[DrainFault(), ParentNotice(unit)])
        except HarnessFault as fault:
            return fault
        raise AssertionError("the turn did not fault")

    return asyncio.run(go())


class _Lead:
    def __init__(self):
        self.run_control, self.agent_key = RunControl(), LEAD


class _Seat:
    def __init__(self, exc):
        self.exc, self._kept_turn = exc, None

    async def resume(self):
        raise self.exc

    def has_kept_turn(self):
        return False


def test_a_resumed_turns_harness_fault_is_not_noticed_twice():
    def resume(exc):
        control = RunControl()
        router = SeatRouter(control)
        router.register(LEAD, _Seat(None))
        router.register("analyst_worker_0", _Seat(exc))
        asyncio.run(router._resume(LEAD, "analyst_worker_0", router.seat("analyst_worker_0"), notify=[LEAD]))
        return [e.text for e in control.peek_inbox(LEAD)]

    assert resume(_fault("analyst_worker_0", parent=LEAD)) == []
    (notice,) = resume(_fault("analyst_worker_0"))
    assert "resumed turn failed (HarnessFault" in notice


# ── R-A3 review fixes ────────────────────────────────────────────────────────────────────────


class _UglyStr(Exception):
    def __str__(self):
        raise RuntimeError("str broke")


def test_a_cause_whose_str_raises_still_reaches_the_parent():
    lead = _Lead()
    fault = _fault("analyst_worker_0", parent=LEAD, control=lead.run_control, cause=_UglyStr())
    (notice,) = [e.text for e in lead.run_control.peek_inbox(LEAD)]
    assert fault.told == LEAD and "its str raised" in notice


def test_a_fault_after_an_accepted_turn_end_tells_the_human_the_report_is_discarded():
    """The root's fresh turn (its parent the human, step 6a row S) faults after its turn_end was accepted."""
    human = _Notify()
    fault = _fault("reviewer", action="route", accepted=True, human=human)
    (notice,) = human.sent
    assert fault.told == "human"
    assert "after its turn_end had been accepted" in notice and "discarded with the failed turn" in notice


class _RoleSeat(_Seat):
    def __init__(self, exc, role, parent=None):
        super().__init__(exc)
        self.role, self.parent_instance = role, parent


class _Notify:
    def __init__(self):
        self.sent = []

    def notify(self, text):
        self.sent.append(text)


def test_a_resumed_turns_untold_fault_reaches_its_parent_as_well():
    """R-A3 #2: the end notice goes to the resume's recipients and, for a fault nobody was told of,
    to the unit's parent; a fault already told to the parent gets it no second notice."""
    def resume(exc):
        control = RunControl()
        router = SeatRouter(control)
        for key in (LEAD, "reviewer"):
            router.register(key, _Seat(None))
        router.register("analyst_worker_0", _RoleSeat(exc, "analyst", parent=LEAD))
        asyncio.run(router._resume("reviewer", "analyst_worker_0", router.seat("analyst_worker_0"),
                                   notify=["reviewer"]))
        return {key: [e.text for e in control.peek_inbox(key)] for key in (LEAD, "reviewer")}

    untold = resume(_fault("analyst_worker_0"))
    assert len(untold[LEAD]) == 1 and len(untold["reviewer"]) == 1
    told = resume(_fault("analyst_worker_0", parent=LEAD))
    assert told[LEAD] == [] and len(told["reviewer"]) == 1


def test_a_resumed_reviewers_untold_fault_reaches_the_human():
    control, human = RunControl(), _Notify()
    router = SeatRouter(control, human, mirror=False)
    router.register(LEAD, _Seat(None))
    fault = HarnessFault(agent="reviewer", action="resume", cause=OSError("disk full"), tool="read_file")
    router.register("reviewer", _RoleSeat(fault, "reviewer"))
    asyncio.run(router._resume(LEAD, "reviewer", router.seat("reviewer"), notify=[LEAD]))
    assert len(human.sent) == 1 and "reviewer's resumed turn failed" in human.sent[0]
    assert fault.told == "human" and fault.noticed == "human"  # a channel posted it (review T4 #4)


def test_the_run_failure_tells_the_human_of_an_untold_reviewer_fault_once():
    from auto_research.graph.runtime import _tell_human_of_fault

    human = _Notify()
    fault = HarnessFault(agent="reviewer", action="review", cause=_UglyStr(), tool="read_file")
    assert asyncio.run(_tell_human_of_fault(fault, human)) is True
    assert fault.told == "human" and "reviewer's turn ended on a fault" in human.sent[0]
    assert "its str raised" in human.sent[0]
    assert asyncio.run(_tell_human_of_fault(fault, human)) is None and len(human.sent) == 1
    assert asyncio.run(_tell_human_of_fault(ValueError("x"), human)) is None
    assert asyncio.run(_tell_human_of_fault(
        HarnessFault(agent="reviewer", action="review", cause=OSError("x")), None)) is False





# ── One record per fault (module ui_runtime row T4, main's ruling 3, review T1 #5 and #6) ──────────────────


def _person_who_posts_nothing(query):
    """The terminal's handler shape: a function answering questions, with no ``notify`` (it posts no notice)."""
    raise AssertionError("no question is asked here")


def _edges(tmp_path):
    """The two channels that post nothing, each inside the run's human edge with the run's monitor: a UI-only
    run's edge (no channel) and the terminal's."""
    from auto_research.hitl.edge import HumanEdge
    from auto_research.monitor import RunMonitor

    tmp_path.mkdir(parents=True, exist_ok=True)
    for name, inner in (("ui", None), ("terminal", _person_who_posts_nothing)):
        monitor = RunMonitor(run_id=name, jsonl_path=tmp_path / f"{name}.jsonl", chatter=10)
        yield name, HumanEdge(inner, monitor=monitor), monitor


def _human_lines(monitor) -> list[str]:
    from auto_research.monitor.events import read_rows

    return [row["event"] for row in read_rows(monitor.jsonl_path)
            if row["event"].startswith(("hitl.", "channel.notice"))]


@pytest.mark.parametrize("action,sender", [("route", None), ("resume", LEAD), ("resume", "human")])
def test_a_root_fault_on_a_channel_that_posts_nothing_is_one_notice_line_and_the_human_untold(tmp_path, action,
                                                                                               sender):
    """The root's harness fault reaches the human through the unit's own notice (``ParentNotice``), the router's
    resume outcome (a turn a peer's or the human's text resumed) and the run's end (``_tell_human_of_fault``); on
    a channel that posts nothing the ledger holds its one ``hitl.notice``, no ``channel.notice.error``, and the
    run records the human untold."""
    from auto_research.graph.runtime import _tell_human_of_fault

    for name, edge, monitor in _edges(tmp_path / f"{action}-{sender}"):
        fault = _fault("reviewer", action=action, human=edge)
        assert fault.told is None, name
        if action == "resume":
            control = RunControl(ledger=monitor)
            router = SeatRouter(control, edge, mirror=False, monitor=monitor)
            router.register(LEAD, _Seat(None))
            router.register("reviewer", _RoleSeat(fault, "reviewer"))
            asyncio.run(router._resume(sender, "reviewer", router.seat("reviewer"), notify=[sender]))
        assert asyncio.run(_tell_human_of_fault(fault, edge)) is False, name
        assert _human_lines(monitor) == ["hitl.notice"], name


def test_a_fault_a_channel_posted_still_tells_the_human_once(tmp_path):
    """The other half: a channel that posts tells the human once, and the run's end reads it told."""
    from auto_research.graph.runtime import _tell_human_of_fault
    from auto_research.hitl.edge import HumanEdge
    from auto_research.monitor import RunMonitor

    class Posting:
        def __init__(self):
            self.sent = []

        async def notify(self, text):
            self.sent.append(text)

    monitor = RunMonitor(run_id="chat", jsonl_path=tmp_path / "chat.jsonl", chatter=10)
    posting = Posting()
    edge = HumanEdge(posting, monitor=monitor)
    fault = _fault("reviewer", action="route", human=edge)
    assert fault.told == "human" and len(posting.sent) == 1
    assert asyncio.run(_tell_human_of_fault(fault, edge)) is None and len(posting.sent) == 1
    assert _human_lines(monitor) == ["hitl.notice"]

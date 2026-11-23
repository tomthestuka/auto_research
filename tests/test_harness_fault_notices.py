"""A unit's harness fault is told to its parent once (§9.3.8, Phase 3 step 1 A2 review): the unit's
own notice (``agents.loop_hooks.ParentNotice``, which sets ``HarnessFault.told``) stands, and the
debate's notice to the lead, the graph's failed-pass notice to the reviewer and the channel's
resume notice each skip a fault already told to their recipient, and name the cause otherwise.
Driven through ``DebateToConverge.run``, ``graph.builder._failed_pass`` and
``SeatRouter._resume``; the units are stand-ins whose turns raise the failure under test. Each
harness fault comes from a real ``run_loop`` turn whose tool raises, with the production
``ParentNotice`` hook deciding ``told`` (A3): told when the parent's inbox is on the unit's channel.
"""

from __future__ import annotations

import asyncio

import pytest

from types import SimpleNamespace

from auto_research.agents.react import LeadCycleOutcome
from auto_research.consensus.strategy import DebateToConverge
from auto_research.graph.builder import _failed_pass
from auto_research.guard.channel import ParentNotice
from auto_research.harness.loop import HarnessFault, Hook, ModelCallFailed, run_loop
from auto_research.harness.tools import Tool, ToolOutcome, ToolSet
from auto_research.hitl.router import SeatRouter
from auto_research.models.types import ModelMessage, ModelResponse, ToolCall
from auto_research.run_control import RunControl
from auto_research.schemas import AnalysisTask, AnalystReport
from tests.seats import no_call_lead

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
           action: str = "analyze", cause: BaseException | None = None,
           accepted: bool = False) -> HarnessFault:
    """The HarnessFault a real loop turn of ``agent`` raises when its tool faults (``cause``,
    default an ``OSError``), with the production ``ParentNotice``: told when ``parent`` sits on the
    unit's channel (``control``). ``accepted``: the turn's ``turn_end`` is accepted first and the
    fault comes after it (the text drain after the call raises)."""
    role = "librarian_io" if agent.startswith("librarian") else "analyst_worker"
    router = None
    if parent is not None:
        control = control or RunControl()
        router = SeatRouter(control)
        router.register(parent, _Seat(None))
    unit = SimpleNamespace(role=role, channel=router, run_control=control)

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


class _Worker:
    def __init__(self, key: str, outcome):
        self.agent_key, self.outcome, self.last_tool_results = key, outcome, []

    async def analyze(self, task, peer_reports=(), key=None):
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


class _Lead:
    def __init__(self):
        self.run_control, self.agent_key, self.seen = RunControl(), LEAD, []

    async def run_cycle(self, task, reports, **kwargs):
        self.seen = self.run_control.peek_inbox(LEAD)
        return LeadCycleOutcome(filed="turn_end", report=AnalystReport(summary="ok", status="succeeded"))


def test_the_debate_tells_the_lead_only_of_failures_the_unit_did_not_tell():
    workers = [
        _Worker("analyst_worker_0", _fault("analyst_worker_0", parent=LEAD)),
        _Worker("analyst_worker_1", _fault("analyst_worker_1")),
        _Worker("analyst_worker_2", ModelCallFailed(agent="analyst_worker_2", action="analyze",
                                                    cause=ValueError("bad request"))),
        _Worker("analyst_worker_3", AnalystReport(summary="filed", status="succeeded")),
    ]
    lead = _Lead()
    asyncio.run(DebateToConverge(max_rounds=1).run(workers, lead, AnalysisTask(question="q")))

    (notice,) = [e.text for e in lead.seen]
    assert "analyst_worker_0" not in notice  # its own notice told the lead already
    assert "analyst_worker_1 (a fault in the runtime's own code ended its turn)" in notice
    assert "analyst_worker_2 (a failed model call ended its turn)" in notice
    assert "come from: analyst_worker_3" in notice


def test_the_debate_sends_no_notice_when_every_failure_was_told():
    workers = [_Worker("analyst_worker_0", _fault("analyst_worker_0", parent=LEAD)),
               _Worker("analyst_worker_1", AnalystReport(summary="filed", status="succeeded"))]
    lead = _Lead()
    asyncio.run(DebateToConverge(max_rounds=1).run(workers, lead, AnalysisTask(question="q")))
    assert lead.seen == []


def test_the_lead_hears_of_a_workers_harness_fault_exactly_once():
    """§9.3.8 at the debate edge: the unit's own notice reaches the lead's inbox and the debate
    adds none for that worker."""
    lead = _Lead()
    workers = [_Worker("analyst_worker_0", _fault("analyst_worker_0", parent=LEAD, control=lead.run_control)),
               _Worker("analyst_worker_1", AnalystReport(summary="filed", status="succeeded"))]
    asyncio.run(DebateToConverge(max_rounds=1).run(workers, lead, AnalysisTask(question="q")))
    about = [e for e in lead.seen if "analyst_worker_0" in e.text]
    assert len(about) == 1 and about[0].sender == "analyst_worker_0" and about[0].kind == "notice"


class _SpentChainLead(_Lead):
    """Briefs a chain that commits nothing and spends the last credit, then files."""

    def __init__(self):
        super().__init__()
        self.cycles = 0

    async def run_cycle(self, task, reports, **kwargs):
        self.cycles += 1
        self.seen = self.run_control.peek_inbox(LEAD)
        if self.cycles == 1:
            return LeadCycleOutcome(filed="turn_end", decision=SimpleNamespace(tool_specs=[]),
                                    committed=0, author_budget=0)
        return LeadCycleOutcome(filed="turn_end", report=AnalystReport(summary="ok", status="succeeded"))


def test_a_spent_chain_that_reruns_no_worker_tells_the_lead_nothing_twice():
    """A3 (R-A2b #6): credits spent with nothing committed keep the worker round; its missing
    workers were told once."""
    workers = [_Worker("analyst_worker_0", ModelCallFailed(agent="analyst_worker_0", action="analyze",
                                                           cause=ValueError("bad request"))),
               _Worker("analyst_worker_1", AnalystReport(summary="filed", status="succeeded"))]
    lead = _SpentChainLead()
    asyncio.run(DebateToConverge(max_rounds=1).run(workers, lead, AnalysisTask(question="q")))
    assert lead.cycles == 2
    (notice,) = [e.text for e in lead.seen if e.sender == "runtime"]
    assert "analyst_worker_0 filed no report" in notice


def test_a_failed_pass_tells_the_reviewer_unless_the_unit_already_did():
    async def go(exc):
        return await _failed_pass(None, exc, team="librarian", counter="lit_iterations", passes=0,
                                  recipient="reviewer")

    told = asyncio.run(go(_fault("librarian_io", parent="reviewer")))
    assert told["pass_failure"] is None and told["arrived"] == "librarian_failed"
    assert told["lit_iterations"] == 1  # the pass still counts

    untold = asyncio.run(go(_fault("librarian_io")))
    assert untold["pass_failure"].startswith(
        "librarian_io's turn hit a fault in the runtime's own code (running web_fetch), which raised OSError")
    model = asyncio.run(go(ModelCallFailed(agent="librarian_io", action="research", cause=ValueError("x"))))
    assert model["pass_failure"].startswith("librarian_io's model call raised ValueError")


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


def test_a_cause_whose_str_raises_still_reaches_the_parent_and_the_reviewer():
    lead = _Lead()
    fault = _fault("analyst_worker_0", parent=LEAD, control=lead.run_control, cause=_UglyStr())
    (notice,) = [e.text for e in lead.run_control.peek_inbox(LEAD)]
    assert fault.told == LEAD and "its str raised" in notice

    untold = asyncio.run(_failed_pass(None, _fault("librarian_io", cause=_UglyStr()), team="librarian",
                                      counter="lit_iterations", passes=0, recipient="reviewer"))
    assert "its str raised" in untold["pass_failure"]


def test_a_fault_after_an_accepted_turn_end_tells_the_parent_the_report_is_discarded():
    lead = _Lead()
    fault = _fault("analyst_worker_0", parent=LEAD, control=lead.run_control, accepted=True)
    (notice,) = [e.text for e in lead.run_control.peek_inbox(LEAD)]
    assert fault.told == LEAD
    assert "after its turn_end had been accepted" in notice and "discarded with the failed turn" in notice


class _RoleSeat(_Seat):
    def __init__(self, exc, role):
        super().__init__(exc)
        self.role = role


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
        router.register("analyst_worker_0", _RoleSeat(exc, "analyst_worker"))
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



@pytest.mark.parametrize("unit_notice_fails", [False, True])
def test_a_reviewers_harness_fault_reaches_the_human_once_through_the_run(tmp_path, monkeypatch,
                                                                          unit_notice_fails):
    """R-A3 #2 through ``run_research``: the reviewer's fault ends the run, and the human (its
    parent) hears of it exactly once: from the unit's own notice, or, when that notice did not
    get through, from the run's failure path."""
    from auto_research import run_research
    from auto_research.agents.react import ReadOnlyToolProvider
    from auto_research.agents.roles import ReviewerAgent
    from auto_research.models.types import ModelHandle, RoleModelConfig
    from auto_research.schemas import ResearchRequest
    from tests.test_react_ceiling import _hermetic_run, _ledger

    _hermetic_run(tmp_path, monkeypatch)

    async def broken(self, name, arguments):  # the fault source: a tool executor of our own code
        raise OSError("disk full")

    monkeypatch.setattr(ReadOnlyToolProvider, "execute", broken)

    class Adapter:
        async def call(self, messages, config, **kwargs):
            return ModelResponse(stop="tool_use", tool_calls=[
                ToolCall(id="c1", name="read_file", arguments={"path": str(tmp_path)})])

    reviewer = ReviewerAgent(
        model=ModelHandle(role="reviewer", provider=Adapter(),
                          config=RoleModelConfig(name="fake", provider="anthropic", model="fake-rev")),
        prompt="p",
    )

    class Never:
        last_receipts: dict = {}

        async def research(self, request, *, follow_up=None, key=None):
            raise AssertionError("never routed to")

        async def run(self, workers, lead, task, *, step=None, credits=None):
            raise AssertionError("never routed to")

    class Human(_Notify):
        def notify(self, text):
            if unit_notice_fails and not self.sent and "fault" in text and not getattr(self, "failed", False):
                self.failed = True
                raise ConnectionError("the connector dropped the unit's notice")
            super().notify(text)

    human = Human()
    with pytest.raises(HarnessFault) as caught:
        asyncio.run(asyncio.wait_for(run_research(
            ResearchRequest(question="q"), reviewer=reviewer, io_agent=Never(), retrieval=None,
            workers=[], lead=no_call_lead(), consensus=Never(), max_iterations=1, chatter=10,
            monitor_jsonl=tmp_path / "monitor.jsonl", report_formats=[], human_handler=human,
        ), timeout=30))
    assert caught.value.agent == "reviewer" and caught.value.told == "human"
    about = [t for t in human.sent if "fault in the runtime's own code" in t]
    assert len(about) == 1
    (error,) = [e for e in _ledger(tmp_path) if e["event"] == "run.error"]
    assert "HarnessFault" in error["data"]["error"]

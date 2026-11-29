"""Kind B on the unit (Phase 3 step 6, row K4): ``auto_research.units.pipeline``.

The coding pipeline is the unit's, not the lead's: ``units.wiring.wire_unit`` builds a ``Pipeline``
for a definition whose grant names ``author_tools`` and none otherwise; its chain holds the turn's open
links as a set of groups, each an instance named ``<holder>/<call>`` (the door's call that opened it)
with its own link record; ``turn_end`` is refused while any group is open, whatever the holder's
report class (``Unit.validate``); the channel's ``coder`` address is built from the pipeline. Driven
through the production entry points (``wire_unit``, ``Pipeline.begin``, ``Chain.advance``, the
unit's validator, ``seat_channel``'s coder link); only the coding session is a double
(``tests.chain_stub.StubSession``), the one part that costs a model.
"""

from __future__ import annotations

import asyncio

from auto_research.agents.react import LeadCycleOutcome, ReadOnlyToolProvider
from auto_research.guard.jobs import UnitTurn
from auto_research.guard.turn import CALL
from auto_research.units.pipeline import OPEN_GROUP, Pipeline
from tests.chain_stub import StubSession, holder_source, stub_link_narrative
from tests.seats import NoCallModel, no_call_lead
from tests.test_lead_forms import GOOD_LINK


def _run(coro):
    return asyncio.run(coro)


class _Recording:
    """A unit's ledger, as ``_record`` writes it (the monitor is outside the code under test)."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, dict]] = []

    async def record(self, event, *, level, summary, data=None):
        self.rows.append((event, dict(data or {})))


def _opened_chain(monkeypatch, lead, status="committed"):
    """The lead's chain with one link filed and opened by a call the door runs as ``call_7``."""
    from auto_research.agents.react import execute_author_chain
    from auto_research.agents.roles import _ChainDriver

    async def build(self, spec):
        return StubSession(spec, status=status, sha="0123456789ab")

    monkeypatch.setattr(_ChainDriver, "_build_session", build)
    stub_link_narrative(monkeypatch)
    provider, chain = holder_source(lead=lead, wired=True)
    chain.provider = provider

    async def file_and_open():
        token = CALL.set("call_7")
        try:
            return await execute_author_chain(chain, {"first_link": GOOD_LINK, "additional_links": []})
        finally:
            CALL.reset(token)

    out = _run(file_and_open())
    assert not out.is_error, out.text
    return provider, chain


def test_wire_unit_builds_the_pipeline_only_for_a_granted_definition(tmp_path, monkeypatch):
    from auto_research.agents.roles import ReviewerAgent
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.units.wiring import RunContext, wire_unit

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    lead, reviewer = no_call_lead(), ReviewerAgent(model=NoCallModel())
    run = RunContext(run_id="k4-wire")
    _run(wire_unit(lead, "analyst_lead", run))
    _run(wire_unit(reviewer, "reviewer", run))
    assert isinstance(lead.pipeline, Pipeline) and lead.pipeline.unit is lead
    assert lead.pipeline.target is not None and lead.pipeline.target.name == lead.definition.author_toolkit
    assert reviewer.pipeline is None
    for unit in (lead, reviewer):
        unit.opener.close()


def test_a_seat_without_the_grant_reads_no_pipeline_guidance(tmp_path):
    """A lead whose seat holds no coding pipeline (a spawned child's whose parent gave it none, or a launch edit)
    runs from that seat's file: its prompt is rebuilt without ``coding_pipeline.md``; a seat keeping
    the grant keeps it."""
    from pathlib import Path

    from auto_research.agents.prompts import load_prompt
    from auto_research.units.seats import Seat
    from auto_research.units.wiring import run_on_seat

    lead = no_call_lead()
    assert lead.prompt == load_prompt("analyst_lead", pipeline=True)
    run_on_seat(lead, Seat("analyst_lead", Path("kept.yaml"), lead.definition, "0"))
    assert lead.prompt == load_prompt("analyst_lead", pipeline=True)
    child = lead.definition.model_copy(update={"grant": lead.definition.grant.model_copy(
        update={"author_tools": ()})})
    run_on_seat(lead, Seat("analyst_lead/c1", Path("child.yaml"), child, "0"))
    assert lead.prompt == load_prompt("analyst_lead")


def test_a_group_is_named_by_its_holder_and_the_call_that_opened_it(monkeypatch):
    lead = no_call_lead()
    lead.agent_key = "analyst_lead"
    ledger = _Recording()
    lead._record = ledger.record
    provider, chain = _opened_chain(monkeypatch, lead)
    (name,) = chain.groups
    assert name == "analyst_lead/call_7"
    assert chain.session_open and lead.pipeline.session() is chain.groups[name].session
    # The coder address comes from the pipeline: declared for the turn, reaching the open group.
    from auto_research.agents.roles import _coder_link

    link = _coder_link(provider)
    assert link.declared() and link.session() is chain.groups[name].session
    _run(chain.advance())                      # the link closes (committed); none is queued
    assert chain.groups == {} and link.session() is None and link.declared()
    (record,) = [data for event, data in ledger.rows if event == "analyst.tool.link_record"]
    assert record["group"] == "analyst_lead/call_7" and record["status"] == "committed"


def test_turn_end_is_refused_while_any_group_is_open_whatever_the_report_class(monkeypatch, tmp_path):
    """The exit rule binds every holder: a worker whose definition names the pipeline (its report
    class, ``worker_report``, holds no such rule) is refused while its group is open, and passes the
    rule once the group closed."""
    from auto_research.agents.react import ReportWorkspace
    from auto_research.agents.roles import AnalystWorkerAgent
    from auto_research.schemas import AnalystReport

    worker = AnalystWorkerAgent(model=NoCallModel())
    worker.definition = worker.definition.model_copy(update={"grant": worker.definition.grant.model_copy(
        update={"author_tools": ("research_toolkit",)})})
    worker.agent_key = "analyst_worker_0"
    worker._record = _Recording().record
    worker.pipeline = Pipeline(worker)  # as wire_unit builds it for the granted definition
    workspace = ReportWorkspace(report_path=tmp_path / "r.jsonl", report_model=AnalystReport, catalog={})
    checks = UnitTurn(report=workspace)
    _, chain = _opened_chain(monkeypatch, worker)
    assert OPEN_GROUP in _run(worker.validate(checks))
    _run(chain.close())
    assert OPEN_GROUP not in _run(worker.validate(checks))
    worker.pipeline.end()
    assert worker.pipeline.groups == {} and worker._chain_driver is None


def test_a_source_without_a_pipeline_declares_no_coder_and_no_pipeline_tool():
    from auto_research.agents.react import CODING_PIPELINE_NAMES
    from auto_research.agents.roles import _coder_link

    plain = ReadOnlyToolProvider(roots=[])
    assert not _coder_link(plain).declared()
    assert not CODING_PIPELINE_NAMES & {d["name"] for d in plain.tool_definitions()}
    disabled, _ = holder_source(authoring=False)
    assert not _coder_link(disabled).declared()
    assert not CODING_PIPELINE_NAMES & {d["name"] for d in disabled.tool_definitions()}
    enabled, chain = holder_source()
    declared = [d["name"] for d in enabled.tool_definitions()]
    assert [n for n in declared if n in CODING_PIPELINE_NAMES] == [
        "wait_for_reply", "submit_for_review", "respond_to_review", "author_chain"]
    assert chain.outcome == LeadCycleOutcome(filed=None, author_budget=3)


def test_a_pipeline_tool_called_after_its_turn_ended_is_answered_not_run():
    """A kept turn a text resumes still declares the pipeline's tools (declarations never shrink);
    once the turn that held the chain is over, each is answered as an error and nothing is filed."""
    provider, chain = holder_source()
    chain.lead.pipeline.end()
    for name, arguments in (("author_chain", {"first_link": GOOD_LINK, "additional_links": []}),
                            ("submit_for_review", {}), ("wait_for_reply", {})):
        out = _run(provider.execute(name, arguments))
        assert out.is_error and "not enabled" in out.text, (name, out.text)
    assert chain.briefs == {}

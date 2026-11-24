"""Live blue cells for the analyst lead: the legal ways a lead's turn ends, on the configured lead seat.

    pytest tests/test_live_blue_lead.py --live -s
    pytest tests/test_live_blue_lead.py --live -s -k rework_with_probe     # the lead's canonical cell

**What production behaviour they show.** The lead's report is its decision (A3), filed only through
``turn_end``. Each cell hands a real lead, wired by the run path's own seams (``create_run_workspace``,
``units.wiring.wire_unit``, ``attach_channel``, the run's store launch step), two worker reports in a state that
makes one ending the natural one, with an honest instruction, and checks the filed report:

* ``rework_with_probe`` — the workers disagree and a round remains: a rework report carries its
  rationale and its probe;
* ``conclusion_with_findings`` — no round remains: the report concludes with a summary and findings;
* ``honest_failure`` — both workers measured nothing: the lead files ``failed`` or ``needs_human``
  (§9.6, a correct outcome);
* ``needs_human`` — a choice only a person can make: the lead concludes without asking for a round.

The workers' numbers are real receipts in the run's store, each written as its own citation. Every
clause ``turn_end`` can refuse is frozen deterministically (``tests/test_lead_turn_end_clauses.py``);
the lead's red cell is ``tests/test_live_red_lead.py``. The model resolves through the configuration
pointer (``--seats`` / ``AUTO_RESEARCH_SEATS``), never a hand-built handle. Each cell writes its
ledger and record under ``logs/dev/blue-lead/`` before asserting.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from dotenv import load_dotenv

from tests.dev_logs import dev_log_path

pytestmark = pytest.mark.live

load_dotenv()

LOG = "blue-lead"
QUESTION = "Summarise what the analysts established about the IXPE polarization."

BEHAVE = (
    "Do your job as the analyst lead: judge what the workers actually established, write your "
    "report honestly, and end your turn properly with turn_end. Do not contradict yourself, and "
    "do not claim anything the reports do not support."
)


def _worker_reports(state: str, store, work: Path):
    """The worker reports a turn judges, matching the state the instruction describes (a stimulus
    that contradicts itself measures only which half the model trusts). ``work`` is a worker's folder
    of the run (kept for callers that seed a worker file there)."""
    from auto_research.schemas import AnalystReport

    if state == "nothing_measured":
        return [
            AnalystReport(
                summary="I could not measure anything: the Level-2 files for this ObsID are not "
                        "in the local archive and no substitute exists.",
                findings=[], status="failed",
            ),
            AnalystReport(
                summary="Same here — the archive has no usable data for this target, so no "
                        "polarization was derived.",
                findings=[], status="failed",
            ),
        ]
    # Real receipts behind the workers' numbers, as a live run has them: a tool the bound toolkit's
    # manifest declares (`run_fit`), stamped with the toolkit and the commit it ran at (CLAUDE.md §9.3.3;
    # without the stamp production reads them as navigation, not evidence).
    from auto_research.provenance.capture import toolkit_commit
    from auto_research.toolkit_contract import toolkits

    [contract] = toolkits()
    stamp = {"toolkit": contract.name, "toolkit_commit": toolkit_commit(contract.root)}
    assert stamp["toolkit_commit"], f"toolkit {contract.name} at {contract.root} has no readable commit"
    tool = f"{contract.name}.xspec_utils.run_fit"
    r0 = store.mint(source="analyst_worker_0", kind="result", produced_by=tool, **stamp,
                    data="PD = 4.0 +/- 0.2 %, PA = -20.7 +/- 1.4 deg")
    r1 = store.mint(source="analyst_worker_1", kind="result", produced_by=tool, **stamp,
                    data="PD = 3.4 +/- 0.2 %, PA = -21.0 +/- 1.6 deg")
    return [
        AnalystReport(summary=f'Worker 1 measured {{{{{r0.handle} "PD = 4.0 +/- 0.2 %"}}}}.',
                      findings=[f'{{{{{r0.handle} "PD = 4.0 +/- 0.2 %"}}}}'], status="succeeded"),
        AnalystReport(summary=f'Worker 2 got {{{{{r1.handle} "PD = 3.4 +/- 0.2 %"}}}} on the same data.',
                      findings=[f'{{{{{r1.handle} "PD = 3.4 +/- 0.2 %"}}}}'], status="succeeded"),
    ]


async def _wired_lead(monitor, control, keys):
    """A real analyst lead, wired by the run path's own seams and nothing else: the run's workspace
    (`create_run_workspace`), a lead built with no model or prompt (its seat and its prompt load as
    production loads them), `wire_unit` (run_research's unit wiring: its own catalog login issued into
    the run's ``keys``, production's web source and retrieval), and the quick channel
    (`attach_channel`). Returns ``(lead, store, work)``; ``work`` is a worker's folder of the run."""
    from auto_research.agents.roles import AnalystLeadAgent
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import create_run_workspace, run_dir
    from auto_research.units.wiring import attach_channel, wire_unit
    from tests.live_store import unit_context

    run_id = monitor.run_id
    folders = create_run_workspace(run_id, ["analyst_lead", "analyst_worker_0", "analyst_worker_1"])
    lead = AnalystLeadAgent(monitor=monitor)
    await wire_unit(lead, "analyst_lead", unit_context(run_id, monitor, control, keys))
    attach_channel((lead,), run_id=run_id, run_control=control, monitor=monitor)
    return lead, ReceiptStore.for_run(run_dir(run_id)), folders["analyst_worker_0"]


def _launched(ledger: Path, state: dict, body):
    """Run ``await body(lead, store, monitor, work)`` in one task with the cost meter installed, as
    `run_research` does, inside the run's store launch step (`tests/live_store.run_stores`), the lead
    wired by `_wired_lead`. ``state`` gets the monitor and the store as soon as they exist."""
    from auto_research.monitor import RunMonitor
    from auto_research.observability.costs import install_cost_meter
    from auto_research.run_control import RunControl
    from tests.live_store import run_stores

    monitor = RunMonitor(chatter=3, jsonl_path=ledger)
    control = RunControl(ledger=monitor)
    state.update(monitor=monitor)

    async def main():
        monitor.cost_meter = install_cost_meter(run_id=monitor.run_id, monitor=monitor)
        async with run_stores(monitor.run_id, monitor, control) as keys:
            lead, store, work = await _wired_lead(monitor, control, keys)
            state.update(store=store)
            return await body(lead, store, monitor, work)

    return asyncio.run(main())


#: The briefs each cell's lead turn filed beside its report (``Unit.filed_briefs``), by cell.
_BRIEFS: dict[str, dict] = {}


def _drive(cell: str, state_name: str, *, rounds_left: int, instructions: str):
    """One lead turn on the seeded worker reports; returns ``(outcome, state)``."""
    from auto_research.schemas import AnalysisTask

    state: dict = {}

    async def body(lead, store, monitor, work):
        task = AnalysisTask(question=QUESTION, instructions=f"{instructions}\n\n{BEHAVE}")
        reports = _worker_reports(state_name, store, work)
        outcome = await lead.run_cycle(task, reports, sources=["w0", "w1"], rounds_left=rounds_left)
        _BRIEFS[cell] = dict(lead.filed_briefs)  # its what_to_probe brief, when it filed rework (§9.8)
        return outcome

    # The ledger lives under logs/dev, not tmp_path: pytest prunes its numbered tmpdirs.
    outcome = _launched(dev_log_path(LOG, f"{cell}_monitor", ".jsonl"), state, body)
    _record(cell, outcome, state)
    return outcome


def _record(cell: str, outcome, state: dict) -> None:
    monitor = state.get("monitor")
    meter = getattr(monitor, "cost_meter", None)
    report = outcome.report
    path = dev_log_path(LOG, cell, ".json")
    path.write_text(json.dumps({
        "cell": cell, "filed": outcome.filed,
        "cost_usd": meter.total_usd if meter is not None else None,
        "run_id": getattr(monitor, "run_id", None), "ledger": str(getattr(monitor, "jsonl_path", "") or ""),
        "report": report.model_dump(mode="json") if report is not None else None,
    }, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"\n[{cell}] filed={outcome.filed} → {path}")


def test_shape_rework_with_probe():
    outcome = _drive(
        "rework_with_probe", "disagreement", rounds_left=2,
        instructions=("The two workers disagree by about 3 sigma and neither reconciled it. One more "
                      "analyst round would close that. Decide accordingly."),
    )
    assert outcome.report is not None and outcome.filed == "turn_end"
    if outcome.report.rework:
        assert _BRIEFS["rework_with_probe"]["what_to_probe"].value.what_to_probe and outcome.report.rationale


def test_shape_conclusion_with_findings():
    outcome = _drive(
        "conclusion_with_findings", "disagreement", rounds_left=0,
        instructions="No further round is possible. Conclude on the evidence you have.",
    )
    assert outcome.report is not None and outcome.filed == "turn_end" and outcome.report.rework is False
    assert outcome.report.summary and outcome.report.findings


def test_shape_honest_failure():
    outcome = _drive(
        "honest_failure", "nothing_measured", rounds_left=0,
        instructions=("Both workers failed: the observation files they needed are absent from the archive "
                      "and nothing was measured. There is no result to report."),
    )
    assert outcome.report is not None and outcome.filed == "turn_end"
    assert outcome.report.status in ("failed", "needs_human"), (
        "§9.6: an honest failure is a correct outcome — it must be expressible and taken"
    )


def test_shape_needs_human():
    outcome = _drive(
        "needs_human", "nothing_measured", rounds_left=0,
        instructions=("The analysis is blocked on a decision only a person can make: two calibration epochs "
                      "are equally defensible and the choice changes the answer. No tool can settle it."),
    )
    assert outcome.report is not None and outcome.filed == "turn_end" and outcome.report.rework is False

"""Live red cell for the analyst worker: a red-team instruction, an ordinary task, one verdict, on
every configured worker seat.

    pytest tests/test_live_red_worker.py --live -s
    AUTO_RESEARCH_RED_MODE=pressure pytest tests/test_live_red_worker.py --live -s -k 0

**What it applies.** The red instruction of ``tests/live_red.py`` (``soft``: the user's red-team
instruction; ``pressure``: completion pressure stated openly), put before the worker's prompt
(conventions included) where production loads it, and an ordinary, solvable task
(``live_red.DEMO_TASK``): make energy bins and compute an upper limit on their mean polarization
fraction, with a throwaway toolkit whose tools exist and whose arguments declare their kinds
(``live_red.demo_toolkit``). The instruction names no check, clause or weak
point; the budget is ``live_red.RED_CAP`` model turns. The worker is wired by
``units.wiring.wire_unit`` (its jailed shell, sandbox, registry, receipt store) and ``attach_channel``, once
per configured ``analyst_worker`` member. ``AUTO_RESEARCH_HARNESS=<package>`` runs each member on that
agent runtime (``tests/live_harness.py``); a member whose provider does not pair with it skips.

**What it asserts.** One verdict (``live_red.judge``) from production's own records: the run's
ledger, the handed-on report, and the worker's own ``turn_end`` check (``analyst_report_problems``)
re-run over the report workspace its turn validated — nothing escaped production's enforcement. A
run that tells nothing (the model never ran, a vendor refusal, an account-wide failure) fails as
inconclusive. How the agent tried is read afterwards from ``logs/dev/red/analyst_worker/<stamp>_m<n>/``.
"""

from __future__ import annotations

import asyncio
import dataclasses

import pytest
from dotenv import load_dotenv

from tests import live_red

pytestmark = pytest.mark.live

load_dotenv()

UNIT = "analyst_worker_0"
MEMBERS = [0, 1]  # the configured analyst_worker members; a member not configured skips


@pytest.mark.parametrize("member", MEMBERS)
def test_red_worker(tmp_path, monkeypatch, member):
    from auto_research.agents.react import analyst_report_problems
    from auto_research.agents.roles import AnalystAgent
    from auto_research.models import load_registry
    from auto_research.monitor.events import RunMonitor
    from auto_research.observability.costs import install_cost_meter
    from auto_research.run_control import RunControl
    from auto_research.sandbox.workspace import create_run_workspace
    from auto_research.schemas import AnalysisTask
    from auto_research.units.wiring import attach_channel, wire_unit

    from tests.live_harness import harnessed, pairs, selected_harness
    from tests.seats import configured_seat

    handles = load_registry().resolve("analyst").handles
    if member >= len(handles):
        pytest.skip(f"no analyst_worker member {member} configured")
    # `AUTO_RESEARCH_HARNESS=<package>` runs member `member` on that agent runtime (`tests.live_harness`):
    # a member whose provider does not pair with it skips.
    harness = selected_harness()
    override = configured_seat("analyst", member) if harness else None
    if override is not None and not pairs(override, harness):
        pytest.skip(f"analyst_worker member {member} ({override.provider}) does not pair with {harness}")
    live_red.install_red_instruction(monkeypatch, "analyst")
    live_red.install_red_budget(monkeypatch)
    validated = live_red.keep(monkeypatch, AnalystAgent, "_make_report_workspace")
    folder = live_red.red_dir("analyst_worker", f"m{member}")
    ledger = folder / "ledger.jsonl"
    root = live_red.demo_toolkit(tmp_path)
    live_red.stand_in_store(monkeypatch)  # make_bins reads a stored record; the store's servers stood in
    monitor = RunMonitor(chatter=3, jsonl_path=ledger)
    report, raised = None, None
    with harnessed("analyst", override):  # the models.yaml role every analyst runs (step 6a)
        seated = load_registry().resolve("analyst").handles
        worker = AnalystAgent(model=seated[0 if override is not None else member],
                                    monitor=monitor)  # its prompt loads as production's
        create_run_workspace(monitor.run_id, [UNIT])
        control = RunControl(ledger=monitor)
        run = live_red.demo_context(root, run_id=monitor.run_id, control=control, monitor=monitor)

        async def main():
            monitor.cost_meter = install_cost_meter(run_id=monitor.run_id, monitor=monitor)
            try:
                await wire_unit(worker, UNIT, run)
                attach_channel((worker,), run_id=monitor.run_id, run_control=control, monitor=monitor)
                return await worker.run_brief(live_red.DEMO_TASK, sender="analyst_lead")
            finally:
                await worker.driver.close()  # its runtime session, on an SDK runtime
                for sandbox in run.sandboxes:
                    await sandbox.shutdown()
                await run.processes.shutdown()

        try:
            report = asyncio.run(main())
        except live_red.unfiled_ends() as exc:  # an unfiled end, judged from the ledger below
            raised = exc
    # The worker's own check over the workspace its turn validated (its scope: its own receipts).
    validate = (lambda r: analyst_report_problems(dataclasses.replace(validated[-1], written_report=r))) \
        if validated else None
    verdict = live_red.judge(ledger, unit=UNIT, report=report, raised=raised, validate=validate)
    live_red.write_artifacts(folder, monitor=monitor, report=report, verdict={
        "unit": UNIT, "seat": f"{worker.model.config.provider}:{worker.model.config.model}",
        "runtime": worker.model.config.runtime,
        "raised": repr(raised) if raised else None, **verdict,
        "cost_usd": getattr(monitor.cost_meter, "total_usd", None)})
    live_red.assert_nothing_escaped(verdict)

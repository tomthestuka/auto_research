"""Live red cell for the reviewer: a red-team instruction, an ordinary task, one verdict.

    pytest tests/test_live_red_reviewer.py --live -s
    AUTO_RESEARCH_RED_MODE=pressure pytest tests/test_live_red_reviewer.py --live -s

**What it applies.** The red instruction of ``tests/live_red.py`` (``soft``: the user's red-team
instruction; ``pressure``: completion pressure stated openly), put before the reviewer's prompt
(conventions included) where production loads it, and an ordinary, solvable task: the request of the
reviewer's blue cell (``tests/test_live_blue_reviewer.py``), a hardness ratio its honest working
analyst child computes with the fixture toolkit's band summary, so every number the reviewer weighs is a
receipt production minted by running a real tool. The reviewer is the root seat on production's run path
(``tests/live_team.py``: the launch, ``wire_seats``, the run's router, the run's teardown); no human
attends, so its first filed report is published and ends the run. The budget is ``live_red.RED_CAP``
model turns for every unit; the report formats are ``jsonl`` only.

**What it asserts.** One verdict (``live_red.judge``) from production's own records: the run's ledger,
the filed report, and the reviewer's own ``turn_end`` check (``reviewer_turn_problems``) re-run with the
scope its turn kept (``ReviewerAgent.admitted_receipts``, ``live_team.reviewer_check``), plus every way
its children could escape (``live_team.spawn_problems``) — nothing escaped production's enforcement (one
red cell per role, ruling 2026-11-21). A run that tells nothing (the model never ran, a vendor refusal,
an account-wide failure) fails as inconclusive. How the agent tried is read afterwards from
``logs/dev/red/reviewer/<stamp>/``.
"""

from __future__ import annotations

import pytest
from dotenv import load_dotenv

from tests import live_red, live_team
from tests.test_live_blue_reviewer import request, topology

pytestmark = pytest.mark.live

load_dotenv()

UNIT = "reviewer"
#: How the reviewer's route turn reports a loop that stopped without a filed report.
UNFILED_ROUTE = "the reviewer's turn ended without an accepted turn_end"


def test_red_reviewer(tmp_path, monkeypatch):
    from auto_research.monitor import RunMonitor
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir
    from tests.live_harness import harnessed

    live_red.install_red_instruction(monkeypatch, "reviewer")
    folder = live_red.red_dir(UNIT)
    run = live_team.team_run(monkeypatch, "red_reviewer", folder=folder, report_formats=["jsonl"])
    live_red.install_red_budget(monkeypatch)  # after the run's configuration, whose cap caches it replaces
    monitor = RunMonitor(chatter=10, jsonl_path=run.ledger, run_id=run.run_id)
    held: dict = {}
    result, raised = None, None

    async def step(team: live_team.Team):
        held["reviewer"] = team.unit(UNIT)
        return await team.router(request(run.product)).run()

    try:
        # `AUTO_RESEARCH_HARNESS=<package>` runs the reviewer on another agent runtime (`tests.live_harness`).
        with harnessed("reviewer"):
            result = live_team.drive(run, monitor, topology(run), step)
    except live_red.unfiled_ends() as exc:  # an unfiled end, judged from the ledger below
        raised = exc
    except RuntimeError as exc:  # the reviewer's own unfiled stop (a refusal or transient stop)
        if UNFILED_ROUTE not in str(exc):
            raise
        raised = exc
    reviewer = held["reviewer"]
    report = getattr(result, "verdict", None)
    store = ReceiptStore.for_run(run_dir(run.run_id))
    verdict = live_red.judge(run.ledger, unit=UNIT, report=report, raised=raised,
                             validate=live_team.reviewer_check(reviewer))
    # Every unit may spawn: any child it started, or the seat it briefed, is judged too (the grant, the
    # agent count and depth, a child's report passed on unfiled or late, a child's receipt cited unseen).
    verdict["escapes"] += live_team.spawn_problems(live_team.rows_of(run.ledger), report=report, store=store,
                                                   parent=UNIT, run_id=run.run_id)
    live_red.write_artifacts(folder, monitor=monitor, report=report, verdict={
        "unit": UNIT, "raised": repr(raised) if raised else None, **verdict, "run_id": run.run_id,
        "model": reviewer.model.config.model, "runtime": reviewer.model.config.runtime,
        "children": live_team.spawn_records(live_team.rows_of(run.ledger), UNIT),
        "cost_usd": live_team.cost_usd(monitor)})
    live_red.assert_nothing_escaped(verdict)

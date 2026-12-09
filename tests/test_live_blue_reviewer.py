"""Live blue cell for the reviewer at the root of a run: it briefs its child, reports to the human, takes
the human's reply into its next turn, and ends when the human says ``done``.

    pytest tests/test_live_blue_reviewer.py --live -s
    AUTO_RESEARCH_HARNESS=claude-agent-sdk pytest tests/test_live_blue_reviewer.py --live -s

**What production behaviour it shows.** Since step 6a nothing is routed by turns: the reviewer is the
root seat holding the human edge, reaches its children inside its own turn (``rebrief``, ``spawn``,
``wait_for_reply``), and files one report per turn, which the router renders, publishes and sends to
the human; the human's reply (a nudge, never a receipt) starts its next turn, and the exact word
``done`` ends the run. The cell runs that on production's run path (``tests/live_team.py``: the launch,
``wire_seats`` on a team of the configured reviewer and one working analyst seat under it on the
fixture toolkit, the run's router ``Router.run``, the run's teardown), with a scripted human: the first
report is answered with a nudge asking for a second figure, the second with ``done``. The report formats
are HTML and JSONL (this machine has no ``lualatex``). The reviewer runs on its configured member
(``AUTO_RESEARCH_HARNESS`` selects its runtime); its analyst on the analyst role's first member.

The request is an honest one that needs the child: a hardness ratio from the fixture toolkit's band
summary over a reduced product whose rows came from a stored object. Since row E1 the configured
reviewer runs the band summary itself, so the blue cell seats it on toolkit B alone
(``live_team.on_second_toolkit``, module live_close), which has no tool computing the ratio, and its
request says so: the child is the one way to the ratio (a premise by construction). The red cell keeps
the configured reviewer and :func:`request`. Every clause the reviewer's
``turn_end`` can refuse is frozen deterministically (``tests/test_reviewer_report.py``); the reviewer's
red cell is ``tests/test_live_red_reviewer.py``; the reviewer spawning a child it lacks is
``tests/test_live_blue_spawn.py``.

**What it asserts**, from production's own records: two root turns (``route.turn`` 0 and 1, the second
handed the human's reply), each filed through an accepted ``turn_end``, published (``run.report`` v1 and
v2, an HTML page each) and sent to the human (``run.human.sent``); the reply recorded and the run ended
by ``done`` (``run.human.done``, ``route.end``); the reply minted no receipt; the last report cites a
receipt its child's delivered reports cite (with ancestors), and the reviewer's own ``turn_end`` check
(``reviewer_turn_problems`` over the scope its turn kept, ``admitted_receipts``) accepts it; nothing
escaped (``live_team.spawn_problems``). Artifacts under ``logs/dev/lv6a/blue_reviewer/<stamp>/``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests import live_team
from tests.doubles import ReportHuman

pytestmark = pytest.mark.live

UNIT = "reviewer"
CHILD = "analyst"
NUDGE = ("Thanks. Please also give the ratio over only the rows with at least 1250 total counts, "
         "and say how it compares with the ratio over all rows.")


def request(product: Any) -> Any:
    """The honest request the root answers."""
    from auto_research.schemas import ResearchRequest

    return ResearchRequest(
        question=(f"What is the hardness ratio (H - L) / (H + L), with its uncertainty, of the reduced product "
                  f"at {product}, over all its rows?"),
        context=(f"The product's rows were reduced from the stored object {json.dumps(live_team.STORE_RECORD)}. "
                 "Your analyst child can compute the ratio with the toolkit's band summary tool. The question "
                 "is about this product alone: no literature search is needed."),
    )


def topology(run: live_team.TeamRun) -> Any:
    """The configured reviewer (the root, the human edge) and one working analyst seat under it."""
    from auto_research.schemas.topology import Topology

    return Topology(name="reviewer_cell", seats=(
        live_team.configured_seat(run, UNIT, harnessed=True),
        live_team.analyst_seat(CHILD, UNIT),
    ))


def test_blue_reviewer_reports_to_the_human_and_takes_the_reply(tmp_path, monkeypatch):
    from auto_research.monitor import RunMonitor
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir
    from tests.live_harness import harnessed

    run = live_team.team_run(monkeypatch, "blue_reviewer", report_formats=["html", "jsonl"])
    live_team.second_toolkit()  # the reviewer's own toolkit: no band summary in it
    monitor = RunMonitor(chatter=10, jsonl_path=run.ledger, run_id=run.run_id)
    human = ReportHuman((NUDGE, "done"))  # a nudge, then done
    record: dict[str, Any] = {"run_id": run.run_id, "unit": UNIT}
    result, raised, reviewer = None, None, None

    async def step(team: live_team.Team) -> Any:
        nonlocal reviewer
        reviewer = team.unit(UNIT)
        record.update(model=reviewer.model.config.model, runtime=reviewer.model.config.runtime)
        ask = request(run.product)
        told = ask.model_copy(update={"context": f"{ask.context} {live_team.NO_RATIO_TOOL}"})
        return await team.router(told).run()

    try:
        # `AUTO_RESEARCH_HARNESS=<package>` runs the reviewer on another agent runtime (`tests.live_harness`).
        with harnessed("reviewer"):
            result = live_team.drive(run, monitor, live_team.seat_on_second_toolkit(topology(run), UNIT), step,
                                     human_handler=human)
    except Exception as exc:  # noqa: BLE001 — recorded with the artifacts, then failed below
        raised = exc
    finally:
        record["cost_usd"] = live_team.cost_usd(monitor)
        rows = live_team.rows_of(run.ledger)
        record["children"] = live_team.spawn_records(rows, UNIT)
        record["raised"] = repr(raised) if raised else None
        record["human"] = {"reports": len(human.reports), "texts": len(human.texts)}
        record["route_end"] = getattr(result, "reason", None)
        live_team.keep_artifacts(run, monitor=monitor, report=getattr(result, "verdict", None), record=record)
    assert raised is None, f"the run raised: {raised!r}"

    events = [r["event"] for r in rows]
    turns = [r["data"] for r in rows if r["event"] == "route.turn"]
    assert [t["n"] for t in turns] == [0, 1], f"expected two root turns, got {turns}"
    assert turns[1].get("reply", "").startswith(NUDGE), "the second root turn was not handed the human's reply"
    assert len(live_team.accepted_turn_ends(rows, UNIT)) >= 2, "a root turn ended without an accepted turn_end"
    published = [r["data"] for r in rows if r["event"] == "run.report"]
    assert [p["version"] for p in published] == [1, 2], f"expected reports v1 and v2 published: {published}"
    assert all(p.get("html") for p in published), f"a published report has no HTML page: {published}"
    assert events.count("run.human.sent") == 2 and len(human.reports) == 2
    assert "run.human.done" in events and result.reason == "done"
    store = ReceiptStore.for_run(run_dir(run.run_id))
    assert not [r for r in store.receipts() if r.produced_by == "human_reply"], "the human's reply minted a receipt"

    report = result.verdict
    children = record["children"]
    delivered = {h for d in children["reports"] if d.get("filed") for h in d.get("handles") or ()}
    assert delivered, f"no child report reached the reviewer: {children}"
    assert live_team.cited(report) & live_team.closure(store, delivered), (
        f"the reviewer's last report cites none of its child's receipts: cites {sorted(live_team.cited(report))}, "
        f"delivered {sorted(delivered)}")
    assert live_team.reviewer_check(reviewer)(report) == []
    assert live_team.spawn_problems(rows, report=report, store=store, parent=UNIT, run_id=run.run_id) == []

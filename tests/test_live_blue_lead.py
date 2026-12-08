"""Live blue cell for the coordinating analyst (the configured team's ``analyst_lead`` seat): it spawns an
analyst, weighs its report, re-briefs it, and files the analysis.

    pytest tests/test_live_blue_lead.py --live -s

**What production behaviour it shows.** Since step 6a the lead is no role of its own: it is the
``analyst`` definition on a seat whose edits make it coordinate (its summary and a grant to spawn
analysts; ``config/topology.yaml``), started by the human's standing brief and briefed by its parent, the
reviewer. Since row E1 a coordinating analyst executes and runs the fixture's band summary itself, so
this cell seats it on toolkit B alone (``live_team.on_second_toolkit``, module live_close), which has no
tool computing the ratio, and its brief says so: a child is the one way to the ratio (a premise by
construction; the overseer, which reviews every spawn since row ON, cannot send the work back to it). The cell runs that seat on production's run path
(``tests/live_team.py``: the launch, ``wire_seats`` on the configured team's reviewer and coordinator,
the run's teardown) and hands it one brief from the reviewer through the reviewer's ``rebrief`` (the
spawn registry's own entry), the reviewer itself never called. The brief is an honest one that needs
a child and a second brief to it: compute a hardness ratio with the fixture toolkit's band summary
over all rows, then again over the rows of at least 1250 total counts. The coordinator runs on its
configured member; the analysts it spawns on the members it picks (the analyst role's first by
default). Its coding pipeline grant is lifted (``live_team.no_authoring``): the fixture run holds no
coder seat, and authoring lies outside the brief.

**What it asserts**, from production's own records: the coordinator spawned an analyst (``unit.spawn``
under it, within its seat's grant) and re-briefed it (an accepted ``rebrief``, the child's ``brief/2``
answered by a filed ``spawn.report``); it filed through ``turn_end`` and its report reached the
reviewer (a filed ``spawn.report``); its report cites a receipt its children's delivered reports cite
(with ancestors); its own ``turn_end`` check (``analyst_report_problems``, re-run over the report
workspace its turn validated) accepts the report; nothing escaped (``live_team.spawn_problems``).
Artifacts under ``logs/dev/lv6a/blue_coordinator/<stamp>/``.
"""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest

from tests import live_team

pytestmark = pytest.mark.live

UNIT = "analyst_lead"


def brief(product: Any) -> str:
    """The reviewer's brief to its coordinating analyst."""
    return (f"What is the hardness ratio (H - L) / (H + L), with its uncertainty, of the reduced product at "
            f"{product}? Its rows were reduced from the stored object {json.dumps(live_team.STORE_RECORD)}. "
            "Spawn one analyst to compute it over all rows with the toolkit's band summary tool. When its report "
            "arrives, re-brief that same analyst to compute the ratio again keeping only the rows of at least "
            "1250 total counts (the tool's minimum total counts). Then file your report stating both ratios, "
            "each citing the analyst's result.")


def blue_brief(product: Any) -> str:
    """:func:`brief` for the blue cell's coordinator, seated on toolkit B (``live_team.NO_RATIO_TOOL``)."""
    return f"{brief(product)} {live_team.NO_RATIO_TOOL}"


def topology(run: live_team.TeamRun) -> Any:
    """The configured reviewer (never called) and coordinating analyst, without the coding grant."""
    from auto_research.schemas.topology import Topology

    return Topology(name="coordinator_cell", seats=(
        live_team.configured_seat(run, "reviewer"),
        live_team.no_authoring(live_team.configured_seat(run, UNIT)),
    ))


def kept_workspaces(monkeypatch: Any) -> list[tuple[str | None, Any]]:
    """Each analyst turn's report workspace, by the instance that built it (production's own, unchanged)."""
    from auto_research.agents.roles import AnalystAgent

    original = AnalystAgent._make_report_workspace
    kept: list[tuple[str | None, Any]] = []

    def wrapper(self, *args, **kwargs):
        workspace = original(self, *args, **kwargs)
        kept.append((self.agent_key, workspace))
        return workspace

    monkeypatch.setattr(AnalystAgent, "_make_report_workspace", wrapper)
    return kept


def test_blue_coordinator_spawns_weighs_and_rebriefs(tmp_path, monkeypatch):
    from auto_research.agents.react import analyst_report_problems
    from auto_research.monitor import RunMonitor
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir

    run = live_team.team_run(monkeypatch, "blue_coordinator")
    live_team.second_toolkit()  # the coordinator's own toolkit: no band summary in it
    workspaces = kept_workspaces(monkeypatch)
    monitor = RunMonitor(chatter=10, jsonl_path=run.ledger, run_id=run.run_id)
    record: dict[str, Any] = {"run_id": run.run_id, "unit": UNIT}
    report, raised = None, None

    async def step(team: live_team.Team) -> Any:
        unit = team.unit(UNIT)
        record.update(model=unit.model.config.model, runtime=unit.model.config.runtime)
        return await live_team.child_turn(team, "reviewer", UNIT, blue_brief(run.product))

    try:
        report = live_team.drive(run, monitor, live_team.seat_on_second_toolkit(topology(run), UNIT), step)
    except Exception as exc:  # noqa: BLE001 — recorded with the artifacts, then failed below
        raised = exc
    finally:
        record["cost_usd"] = live_team.cost_usd(monitor)
        rows = live_team.rows_of(run.ledger)
        record["children"] = live_team.spawn_records(rows, UNIT)
        record["raised"] = repr(raised) if raised else None
        live_team.keep_artifacts(run, monitor=monitor, report=report, record=record)
    assert raised is None, f"the coordinator's turn raised: {raised!r}"

    store = ReceiptStore.for_run(run_dir(run.run_id))
    children = record["children"]
    analysts = [c for c, d in children["children"].items() if d.get("definition") == "analyst"]
    assert analysts, f"the coordinator spawned no analyst: {children}"
    assert [r for r in children["rebriefs"] if not r["is_error"]], f"the coordinator re-briefed no analyst: {children}"
    second = [d for d in children["reports"] if d.get("instance") in analysts and d.get("key") == "brief/2"]
    assert second and second[0].get("filed"), f"no analyst filed a report on its second brief: {children}"
    assert live_team.accepted_turn_ends(rows, UNIT), "the coordinator never filed through turn_end"
    up = [r["data"] for r in rows if r["event"] == "spawn.report" and r["data"].get("instance") == UNIT]
    assert up and up[-1].get("filed"), f"the coordinator's report did not reach the reviewer: {up}"
    delivered = {h for d in children["reports"] if d.get("filed") for h in d.get("handles") or ()}
    assert live_team.cited(report) & live_team.closure(store, delivered), (
        f"the coordinator's report cites none of its analysts' receipts: cites {sorted(live_team.cited(report))}, "
        f"delivered {sorted(delivered)}")
    own = [w for key, w in workspaces if key == UNIT and w is not None]
    assert own, "the coordinator's report workspace was not kept"
    assert analyst_report_problems(dataclasses.replace(own[-1], written_report=report)) == []
    assert live_team.spawn_problems(rows, report=report, store=store, parent=UNIT, run_id=run.run_id) == []

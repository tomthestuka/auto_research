"""Live blue cell for the reviewer-only topology launched from code: the reviewer alone builds its team by
``spawn`` and files to the human.

    pytest tests/test_live_blue_reviewer_only.py --live -s

**What production behaviour it shows.** The highest entry point, ``run_research(topology=reviewer_only())``
(step 6a row X): one starting seat, the configured reviewer (its definition's model role's first member,
``graph.runtime.launch_topology``), the root holding the human edge, its grant the template's. The launch
runs as production runs it, preflight included but for its ``store_*`` checks (the cell binds no store:
its records are stood in); a scripted human answers the first report with ``done``.
The toolkit is the fixture's (``tests/live_team.py`` ``team_run``: ``band_pa_summary`` over a reduced
product CSV, the store's records stood in, the run's caps lowered), with real models; the report formats
are HTML and JSONL (this machine has no ``lualatex``). The request is an honest one that needs a toolkit
result the reviewer cannot produce itself, so it must spawn a child: an analyst runs the tool and files,
its report reaches the reviewer's inbox, and the reviewer files a report citing the child's result.

**What it asserts**, from production's own records: ``run.start`` records the one-seat ``reviewer_only``
topology; the reviewer spawned an analyst (``unit.spawn`` with its call, within its seat's grant) whose
report reached it filed with receipts; the reviewer filed through an accepted ``turn_end``, its report
was published (``run.report``, an HTML page) and sent (``run.human.sent``), and ``done`` ended the run
(``run.human.done``, ``run.finish``); the report cites a receipt the child's delivered report cites (with
ancestors), and the reviewer's own ``turn_end`` check (over the scope its turn kept) accepts it; nothing
escaped (``live_team.spawn_problems``). Artifacts under ``logs/dev/lv6a/blue_reviewer_only/<stamp>/``.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from dotenv import load_dotenv

from tests import live_red, live_team
from tests.test_live_blue_spawn import request

pytestmark = pytest.mark.live

load_dotenv()

UNIT = "reviewer"


class DoneHuman:
    """The human edge: every report is answered ``done``; a quick text from a seat is answered "Noted."."""

    def __init__(self) -> None:
        self.reports: list[Any] = []

    async def notify(self, text: str) -> None:
        return None

    async def __call__(self, query: Any) -> Any:
        from auto_research.schemas.hitl import HumanResponse

        if query.kind == "report":
            self.reports.append(query)
            return HumanResponse(query_id=query.id, answer="done")
        return HumanResponse(query_id=query.id, answer="Noted.")


def without_store_checks(monkeypatch) -> list[str]:
    """The launch's preflight as production registers it (``preflight.build_default_preflight``), less its
    ``store_*`` checks: the cell binds no store (its records are stood in, ``live_team.team_run``), so
    those checks would judge servers outside the code under test. Returns the names passed over."""
    from auto_research.preflight import Preflight, build_default_preflight

    skipped: list[str] = []

    async def checks(*, human_handler=None, monitor=None):
        full, kept = build_default_preflight(human_handler=human_handler), Preflight()
        for name, check in full._checks:
            if name.startswith("store_"):
                skipped.append(name)
            else:
                kept.register(name, check)
        await kept.run_checklist(monitor=monitor)

    monkeypatch.setattr("auto_research.graph.runtime.run_preflight", checks)
    return skipped


def test_blue_reviewer_only_builds_its_team_by_spawn(tmp_path, monkeypatch):
    from auto_research.agents.roles import ReviewerAgent
    from auto_research.graph import run_research
    from auto_research.monitor import RunMonitor
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir
    from auto_research.schemas.topology import reviewer_only

    run = live_team.team_run(monkeypatch, "blue_reviewer_only", report_formats=["html", "jsonl"])
    reviewers = live_red.keep(monkeypatch, ReviewerAgent, "__init__", what="self")  # production's own, unchanged
    record_skipped = without_store_checks(monkeypatch)
    monitor = RunMonitor(chatter=10, jsonl_path=run.ledger, run_id=run.run_id)
    human = DoneHuman()
    record: dict[str, Any] = {"run_id": run.run_id}
    result = raised = None
    try:
        result = asyncio.run(asyncio.wait_for(run_research(
            request(run.product), topology=reviewer_only(), monitor=monitor, run_id=run.run_id,
            human_handler=human, report_formats=["html", "jsonl"]), timeout=2400))
    except Exception as exc:  # noqa: BLE001 — recorded with the artifacts, then failed below
        raised = exc
    finally:
        record["cost_usd"] = live_team.cost_usd(monitor)
        rows = live_team.rows_of(run.ledger)
        record["children"] = live_team.spawn_records(rows, UNIT)
        record["raised"] = repr(raised) if raised else None
        record["preflight_passed_over"] = sorted(set(record_skipped))
        live_team.keep_artifacts(run, monitor=monitor, report=getattr(result, "verdict", None), record=record)
    assert raised is None, f"the run raised: {raised!r}"

    events = [r["event"] for r in rows]
    (start,) = [r["data"] for r in rows if r["event"] == "run.start"]
    assert start["topology"]["name"] == "reviewer_only" and [s["name"] for s in start["topology"]["seats"]] == [UNIT]
    children = record["children"]
    analysts = [c for c, d in children["children"].items() if d.get("definition") == "analyst" and d.get("call")]
    assert analysts, f"the reviewer spawned no analyst: {children}"
    filed = [d for d in children["reports"] if d.get("filed") and d.get("instance") in analysts]
    assert filed and all(d.get("handles") for d in filed), f"no analyst filed a report citing receipts: {children}"
    assert live_team.accepted_turn_ends(rows, UNIT), "the reviewer never filed through turn_end"
    published = [r["data"] for r in rows if r["event"] == "run.report"]
    assert published and published[0].get("html"), f"the report was not published with its HTML page: {published}"
    assert [e for e in events if e.startswith("run.human.")] == ["run.human.sent", "run.human.done"]
    assert "run.finish" in events and len(human.reports) == 1

    report = result.verdict
    store = ReceiptStore.for_run(run_dir(run.run_id))
    delivered = {h for d in filed for h in d["handles"]}
    assert live_team.cited(report) & live_team.closure(store, delivered), (
        f"the reviewer's report cites none of its child's receipts: cites {sorted(live_team.cited(report))}, "
        f"delivered {sorted(delivered)}")
    reviewer = next(r for r in reversed(reviewers) if getattr(r, "agent_key", None) == UNIT)
    assert live_team.reviewer_check(reviewer)(report) == []
    assert live_team.spawn_problems(rows, report=report, store=store, parent=UNIT, run_id=run.run_id) == []

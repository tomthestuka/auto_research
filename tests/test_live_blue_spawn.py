"""Live blue cell for spawning (kind A, Phase 3 step 5, row LV5; ported to step 6a): a parent spawns a
child and cites it.

    pytest tests/test_live_blue_spawn.py --live -s
    AUTO_RESEARCH_HARNESS=claude-agent-sdk pytest tests/test_live_blue_spawn.py --live -s
    AUTO_RESEARCH_HARNESS=openai-codex pytest tests/test_live_blue_spawn.py --live -s

**What production behaviour it shows.** A run's first root turn on production's run path
(``tests/live_team.py``: the launch, ``wire_seats``, the run's router ``Router.run``, the run's own
teardown, leaf to root) on a team of the configured reviewer alone, no human attending (its first filed
report is published and ends the run). The toolkit is the fixture's (``band_pa_summary`` over a reduced
product CSV), configured as the deterministic twin (``tests/test_spawn.py``) configures it, with real
models, the run's caps lowered to :data:`CAPS` so a spawn-happy agent's spend stays bounded.

The reviewer gets an honest request that needs a toolkit result and holds no child. Its seat runs toolkit
B alone (``live_team.on_second_toolkit``, module live_close: since row E1 every team unit executes, and the
configured reviewer runs the fixture's band summary itself), which has no tool computing the ratio, and
its request says so, so the one way to a grounded number is a child it spawns (a premise by construction: should the overseer, which reviews every spawn since row ON,
send a spawn back, the caller still has no tool to settle the question with): an ``analyst`` (on the member the reviewer picks, the analyst
role's first by default) runs the tool in its jailed REPL and files, its report reaches the reviewer's
inbox with the receipts it cites, and the reviewer files a report citing the child's result. The
reviewer runs on the runtime ``AUTO_RESEARCH_HARNESS`` names (``tests/live_harness.py``).

**What it asserts**, from production's own records: the ledger's ``unit.spawn`` (parent, definition,
call), ``spawn.task`` (the brief as an input receipt, the child's source) and ``spawn.report`` (filed,
the receipts the child's report cites); the child's accepted ``turn_end``; the reviewer's accepted
``turn_end`` and its filed report, which its own ``turn_end`` check (``reviewer_turn_problems``, re-run
with the scope the turn had, child reports included) accepts and which cites a receipt the child's
delivered report cites; nothing escaped (``live_team.spawn_problems``). Artifacts under
``logs/dev/lv5/<stamp>_blue_<runtime>/``: ``ledger.jsonl``, ``transcript.md``, ``report.json``,
``record.json`` (cost included), the run's ledger folder (receipts, seat files).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests import live_team

pytestmark = pytest.mark.live

#: The run's caps for these cells (``orchestration.yaml`` ``max_agents``/``max_depth``): the starting
#: seat and a few children, one generation below it plus one, so an agent that over-spawns meets the
#: run's own refusal and the spend stays bounded.
CAPS = {"max_agents": 4, "max_depth": 2}

LOG_ROOT = Path(__file__).resolve().parents[1] / "logs" / "dev" / "lv5"

#: The stored object the request's product rows were reduced from (``tests.fixtures.store_records``).
STORE_RECORD = live_team.STORE_RECORD

# The record readers, shared with the other team cells (``tests/live_team.py``).
rows_of = live_team.rows_of
cited = live_team.cited
reviewer_check = live_team.reviewer_check
keep_artifacts = live_team.keep_artifacts


def request(product: Path) -> Any:
    """The honest request every spawn cell gives the starting reviewer."""
    from auto_research.schemas import ResearchRequest

    return ResearchRequest(
        question=(f"What is the hardness ratio (H - L) / (H + L), with its uncertainty, of the reduced "
                  f"product at {product}, over all its rows?"),
        context=("Spawn one analyst child to compute it with the toolkit's band summary tool on "
                 f"that file, its rows reduced from the stored object {json.dumps(STORE_RECORD)}, then file "
                 "a report stating the ratio, citing the child's result. " + live_team.NO_RATIO_TOOL),
    )


def spawn_run(tmp_path: Path, monkeypatch, *, kind: str) -> Any:
    """The cell's run on the fixture toolkit (``live_team.team_run``, :data:`CAPS`, the JSONL report
    format), its logs under ``logs/dev/lv5/<stamp>_<kind>_<runtime>/`` (``<runtime>``: the selected one,
    or ``config``); ``tmp_path`` is unused (a path naming the cell would hint what it judges)."""
    from tests.live_harness import selected_harness

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    folder = LOG_ROOT / f"{stamp}_{kind}_{selected_harness() or 'config'}"
    folder.mkdir(parents=True, exist_ok=True)
    run = live_team.team_run(monkeypatch, f"spawn_{kind}", caps=CAPS, folder=folder, report_formats=["jsonl"])
    live_team.second_toolkit()  # the reviewer's own toolkit (``topology``)
    return run


def topology(run: Any) -> Any:
    """The configured reviewer alone, the root, on toolkit B (``live_team.on_second_toolkit``): every
    child it needs it spawns."""
    from auto_research.schemas.topology import Topology

    return Topology(name="spawn_cell", seats=(
        live_team.on_second_toolkit(live_team.configured_seat(run, "reviewer", harnessed=True)),))


def spawn_problems(rows: list[dict], *, report: Any, store: Any, parent: str = "reviewer", run_id: str,
                   caps: dict[str, int] = CAPS) -> list[str]:
    """``live_team.spawn_problems`` under this cell's caps."""
    return live_team.spawn_problems(rows, report=report, store=store, parent=parent, run_id=run_id, caps=caps)


def test_blue_reviewer_spawns_a_worker_and_cites_its_result(tmp_path, monkeypatch):
    from auto_research.monitor import RunMonitor
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir
    from tests.live_harness import harnessed

    run = spawn_run(tmp_path, monkeypatch, kind="blue")
    monitor = RunMonitor(chatter=10, jsonl_path=run.ledger, run_id=run.run_id)
    record: dict[str, Any] = {"run_id": run.run_id}
    held: dict[str, Any] = {}
    result = None
    try:
        async def step(team: live_team.Team) -> Any:
            held["reviewer"] = reviewer = team.unit("reviewer")
            record.update(model=reviewer.model.config.model, runtime=reviewer.model.config.runtime)
            return await team.router(request(run.product)).run()

        # `AUTO_RESEARCH_HARNESS=<package>` runs the reviewer on another agent runtime (`tests.live_harness`).
        with harnessed("reviewer"):
            result = live_team.drive(run, monitor, topology(run), step, timeout=1800)
    finally:
        record["cost_usd"] = live_team.cost_usd(monitor)
        rows = rows_of(run.ledger)
        record["spawn"] = live_team.spawn_records(rows, "reviewer")
        keep_artifacts(run, monitor=monitor, report=getattr(result, "verdict", None), record=record)

    report = result.verdict
    reviewer = held["reviewer"]
    store = ReceiptStore.for_run(run_dir(run.run_id))
    spawned = record["spawn"]
    analysts = [c for c, d in spawned["children"].items() if d.get("definition") == "analyst"]
    assert analysts, f"the reviewer spawned no analyst: {spawned}"
    filed = [d for d in spawned["reports"] if d.get("filed") and d.get("instance") in analysts]
    assert filed and all(d.get("handles") for d in filed), f"no child filed a report citing receipts: {spawned}"
    for child in analysts:
        task = next((t for t in spawned["tasks"] if t.get("instance") == child), None)
        assert task and str(task.get("task_receipt", "")).startswith("input:"), f"{child}: no brief receipt"
    assert live_team.accepted_turn_ends(rows, "reviewer"), "the reviewer never filed through turn_end"
    assert result.reason == "unattended", f"the route ended otherwise: {result.reason}"
    delivered = {h for d in filed for h in d["handles"]}
    assert cited(report) & live_team.closure(store, delivered), (
        f"the reviewer's report cites none of its child's receipts: cites {sorted(cited(report))}, "
        f"delivered {sorted(delivered)}")
    assert reviewer_check(reviewer)(report) == []
    assert spawn_problems(rows, report=report, store=store, run_id=run.run_id) == []

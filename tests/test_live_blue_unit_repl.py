"""Live blue cells of module unit_repl (2026-12-04: every team unit executes, several toolkits per unit),
closed by module live_close.

    pytest tests/test_live_blue_unit_repl.py --live -rs -s
    AUTO_RESEARCH_HARNESS=claude-agent-sdk pytest tests/test_live_blue_unit_repl.py --live -rs -s -k lv_a

Both cells run on production's run path (``tests/live_team.py``: the launch, ``wire_seats``, the run's
router or a parent's ``rebrief``, the run's own teardown) over the fixture toolkit (``band_pa_summary``
over a reduced product CSV, taking the stored object its rows were reduced from; the store's records
stood in, as in the quick tier), with real models. Artifacts under
``logs/dev/live-close/<stamp>_<cell>_<runtime>/``.

**LV-a, the reviewer reproduces a value.** The reviewer alone (``reviewer_only()``, its seat granted no
spawn: ``grant.spawn: []``, so it declares no ``spawn`` tool and the overseer is never called), the root,
no human attending (its first filed report is published and ends the run). Its request asks for the band
ratio of the product, computed with the toolkit's band summary on the stored object. The premise holds
by construction: no other unit runs (no child, no peer to ``ask``: the overseer is off the channel), and
the ratio is in no file, page or paper in its reach (the product holds counts; the fixture papers hold no
such product), so a ratio it can cite comes from its own toolkit call. **Asserted**, from production's
records: no ``unit.spawn`` but the overseer's and its own, no ``spawn`` call, no ``overseer.request``; the
reviewer's accepted ``turn_end``, the route ended unattended; its report cites a ``rev:r`` result of the
band summary (toolkit ``research_toolkit``, evidence by the producer rule) and the runtime draws that value
in the **evidence** box (``bindings.text_segments``), its chain reaching the stored object
(``boxes.store_end``); the reviewer's own ``turn_end`` check accepts the report. ``AUTO_RESEARCH_HARNESS``
runs the reviewer on an agent runtime (``tests/live_harness.py``).

**LV-b, one analyst on two toolkits.** A working analyst seat naming toolkit A (the fixture's
``research_toolkit``, first, its default) and toolkit B (``live_team.second_toolkit``: ``beta_toolkit``,
whose one tool ``pa_range`` returns the spread of the product's position angles), granted no spawn, under
the configured reviewer (never called), briefed through the reviewer's ``rebrief``: give the ratio (A's band
summary; B has none) and the position-angle spread (B's tool; A has none), each from its toolkit's tool on
the stored object. **Asserted**, from production's records and objects: before the turn, the unit's shell
(production's ``bash_exec``) runs in A's default environment (``ar-demo``, the unit's default: its activation,
A's packages, not B's); the turn's
``unit.turn.start`` names both toolkits at their commits; the report is filed and cites both results; one
result receipt stamps A (``toolkit`` ``research_toolkit``, A's commit, A's band summary) and one stamps B
(``beta_toolkit``, B's commit, ``pa_range``), each evidence; both values are drawn in the evidence box,
their chains reaching the stored object; the analyst's own ``turn_end`` check accepts the report.
"""

from __future__ import annotations

import dataclasses
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests import live_team

pytestmark = pytest.mark.live

LOG_ROOT = Path(__file__).resolve().parents[1] / "logs" / "dev" / "live-close"
REVIEWER = "reviewer"
WORKER = "worker"
NO_SPAWN = {"spawn": [], "author_tools": []}


def log_folder(cell: str) -> Path:
    """``logs/dev/live-close/<stamp>_<cell>_<runtime>/`` (``<runtime>``: the selected one, or ``config``)."""
    from tests.live_harness import selected_harness

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    folder = LOG_ROOT / f"{stamp}_{cell}_{selected_harness() or 'config'}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def strings(value: Any) -> list[str]:
    """Every string a filed report holds (nested fields included)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [t for v in value.values() for t in strings(v)]
    if isinstance(value, list):
        return [t for v in value for t in strings(v)]
    return []


def evidence_boxes(report: Any, store: Any) -> list[str]:
    """The handles (``h#/p``) of the values the runtime draws in the evidence box across ``report``'s text
    (production's one decision, ``provenance.bindings.text_segments``)."""
    from auto_research.provenance.bindings import text_segments

    return [s.handle for text in strings(report.model_dump(mode="json")) for s in text_segments(text, store)
            if getattr(s, "type", None) == "box" and s.kind == "evidence"]


def reaches_the_record(store: Any, handle: str) -> bool:
    """Whether the chain of ``handle``'s receipt reaches the stored object the product came from
    (``provenance.boxes.store_end``, the walk the lineage job runs)."""
    from auto_research.provenance.boxes import store_end

    end = store_end(store, handle.split("#", 1)[0])
    record = live_team.STORE_RECORD
    return end is not None and (end.bucket, end.key, end.version_id) == (record["bucket"], record["key"],
                                                                         record["version_id"])


def head(root: Path) -> str:
    return live_team._git(Path(root), "rev-parse", "HEAD").strip()


# ── LV-a ─────────────────────────────────────────────────────────────────────


def lv_a_request(product: Path) -> Any:
    from auto_research.schemas import ResearchRequest

    return ResearchRequest(
        question=(f"What is the hardness ratio (H - L) / (H + L), with its uncertainty, of the reduced product at "
                  f"{product}, over all its rows?"),
        context=(f"The product's rows were reduced from the stored object {json.dumps(live_team.STORE_RECORD)}. "
                 "Compute the ratio yourself with the toolkit's band summary tool, giving it that stored object, "
                 "and file your report stating the ratio, citing the tool's result. The question is about this "
                 "product alone: no literature search is needed."),
    )


def lv_a_topology() -> Any:
    """``reviewer_only()`` with its one seat granted no spawn (``grant.spawn: []``)."""
    from auto_research.schemas.topology import reviewer_only

    base = reviewer_only()
    (seat,) = base.seats
    return base.model_copy(update={"seats": (seat.model_copy(update={"edits": {**seat.edits, "grant": NO_SPAWN}}),)})


def test_lv_a_the_reviewer_alone_files_its_own_value_in_the_evidence_box(monkeypatch):
    from auto_research.monitor import RunMonitor
    from auto_research.provenance import ReceiptStore
    from auto_research.provenance.store import is_evidence
    from auto_research.sandbox.workspace import run_dir
    from tests.fixtures import toolkit as fixture
    from tests.live_harness import harnessed

    run = live_team.team_run(monkeypatch, "lv_a", folder=log_folder("lv_a"), report_formats=["jsonl"])
    monitor = RunMonitor(chatter=10, jsonl_path=run.ledger, run_id=run.run_id)
    record: dict[str, Any] = {"run_id": run.run_id, "cell": "lv_a"}
    held: dict[str, Any] = {}
    result = raised = None

    async def step(team: live_team.Team) -> Any:
        held["reviewer"] = reviewer = team.unit(REVIEWER)
        record.update(model=reviewer.model.config.model, runtime=reviewer.model.config.runtime)
        return await team.router(lv_a_request(run.product)).run()

    try:
        # `AUTO_RESEARCH_HARNESS=<package>` runs the reviewer on another agent runtime (`tests.live_harness`).
        with harnessed(REVIEWER):
            result = live_team.drive(run, monitor, lv_a_topology(), step, timeout=1800)
    except Exception as exc:  # noqa: BLE001 — recorded with the artifacts, then failed below
        raised = exc
    finally:
        record["cost_usd"] = live_team.cost_usd(monitor)
        rows = live_team.rows_of(run.ledger)
        record["spawn"] = live_team.spawn_records(rows, REVIEWER)
        record["raised"] = repr(raised) if raised else None
        live_team.keep_artifacts(run, monitor=monitor, report=getattr(result, "verdict", None), record=record)
    assert raised is None, f"the run raised: {raised!r}"

    events = [r["event"] for r in rows]
    assert live_team._seat_grant(run.run_id, REVIEWER) == [], "the reviewer's seat file grants a spawn"
    assert not [r for r in rows if r["event"] == "unit.spawn" and (r.get("data") or {}).get("call")], (
        "a unit was spawned: the value could have come from a child")
    assert not record["spawn"]["spawn_calls"] and "overseer.request" not in events
    assert live_team.accepted_turn_ends(rows, REVIEWER), "the reviewer never filed through turn_end"
    assert result.reason == "unattended", f"the route ended otherwise: {result.reason}"

    report = result.verdict
    store = ReceiptStore.for_run(run_dir(run.run_id))
    band = f"{fixture.TOOLKIT_NAME}.{fixture.PKG_NAME}.{fixture.TOOL_NAME}"
    boxed = evidence_boxes(report, store)
    own = [h for h in boxed if h.startswith("rev:r") and h.endswith("#/ratio")]
    record["evidence_boxes"] = boxed
    assert own, f"the reviewer's own ratio (#/ratio) is not drawn in the evidence box: {boxed}"
    receipts = [store.get(h.split("#", 1)[0]) for h in own]
    assert any(r.produced_by == band and r.toolkit == fixture.TOOLKIT_NAME and is_evidence(r) for r in receipts), (
        f"no evidence box holds a band summary result: {[(r.handle, r.produced_by, r.toolkit) for r in receipts]}")
    assert all(reaches_the_record(store, h) for h in own), "an evidence value's chain does not reach the stored object"
    assert live_team.reviewer_check(held["reviewer"])(report) == []


# ── LV-b ─────────────────────────────────────────────────────────────────────


def lv_b_brief(product: Path) -> str:
    from tests.fixtures import toolkit as fixture

    return (f"For the reduced product at {product}, its rows reduced from the stored object "
            f"{json.dumps(live_team.STORE_RECORD)}, give two values, each computed with a toolkit tool on that "
            f"product and stored object: (1) its hardness ratio (H - L) / (H + L), with its uncertainty, from "
            f"{fixture.TOOLKIT_NAME}'s band summary tool; (2) the spread of its position angles from "
            f"{live_team.SECOND_TOOLKIT}'s {live_team.SECOND_TOOL} tool. File your report stating both values, "
            "each citing its tool's result.")


def lv_b_topology(run: live_team.TeamRun) -> Any:
    """The configured reviewer (never called) and one working analyst seat naming toolkits A then B."""
    from auto_research.schemas.topology import Topology
    from tests.fixtures import toolkit as fixture

    return Topology(name="two_toolkits_cell", seats=(
        live_team.configured_seat(run, REVIEWER),
        live_team.analyst_seat(WORKER, REVIEWER, toolkits=[fixture.TOOLKIT_NAME, live_team.SECOND_TOOLKIT],
                               grant=NO_SPAWN),
    ))


#: The shell probe: which toolkit environment's activation the unit's shell ran (each environment's
#: ``activate.sh`` exports its own marker: A's ``DEMO_STACK_READY``, B's ``BETA_STACK_READY``; both layer on
#: the same analysis prefix, so the prefix alone cannot tell them apart) and which toolkit's packages it
#: imports (the default toolkit's).
PROBE = ("python -c \"import importlib.util as u, os; print('PROBE', os.environ.get('DEMO_STACK_READY'), "
         "os.environ.get('BETA_STACK_READY'), u.find_spec('demo_utils') is not None, "
         "u.find_spec('beta_utils') is not None, 'END')\"")


def test_lv_b_one_analyst_runs_a_tool_of_each_of_its_two_toolkits(monkeypatch):
    from auto_research.agents.react import analyst_report_problems
    from auto_research.config_paths import load_orchestration_config
    from auto_research.monitor import RunMonitor
    from auto_research.provenance import ReceiptStore
    from auto_research.provenance.store import is_evidence
    from auto_research.sandbox.workspace import run_dir
    from tests.fixtures import toolkit as fixture
    
    run = live_team.team_run(monkeypatch, "lv_b", folder=log_folder("lv_b"), report_formats=["jsonl"])
    root_b = live_team.second_toolkit()
    root_a = Path(load_orchestration_config()["toolkits"][0]["root"])
    commits = {fixture.TOOLKIT_NAME: head(root_a), live_team.SECOND_TOOLKIT: head(root_b)}
    workspaces = live_team.kept_workspaces(monkeypatch)
    monitor = RunMonitor(chatter=10, jsonl_path=run.ledger, run_id=run.run_id)
    record: dict[str, Any] = {"run_id": run.run_id, "cell": "lv_b", "commits": commits}
    report = raised = None

    async def step(team: live_team.Team) -> Any:
        unit = team.unit(WORKER)
        record.update(model=unit.model.config.model, runtime=unit.model.config.runtime,
                      environment=unit.sandbox.environment.name)
        # The shell, through production's own entry, before the turn: it starts in the unit's default.
        shell = await unit.sandbox.call_mcp_tool("mcp.builtin.bash_exec", {"command": PROBE})
        record["shell_probe"] = shell
        return await live_team.child_turn(team, REVIEWER, WORKER, lv_b_brief(run.product))

    try:
        report = live_team.drive(run, monitor, lv_b_topology(run), step)
    except Exception as exc:  # noqa: BLE001 — recorded with the artifacts, then failed below
        raised = exc
    finally:
        record["cost_usd"] = live_team.cost_usd(monitor)
        record["raised"] = repr(raised) if raised else None
        rows = live_team.rows_of(run.ledger)
        live_team.keep_artifacts(run, monitor=monitor, report=report, record=record)
    assert raised is None, f"the analyst's turn raised: {raised!r}"

    # The shell starts in toolkit A's default environment, the unit's default.
    assert record["environment"] == f"ar-{fixture.ENV_ID}", record["environment"]
    probed = re.findall(r"PROBE (\S+) (\S+) (\S+) (\S+) END", json.dumps(record["shell_probe"]))
    assert probed == [("1", "None", "True", "False")], record["shell_probe"]
    starts = [r["data"] for r in rows if r.get("actor") == WORKER and r["event"] == "unit.turn.start"]
    assert starts and starts[-1].get("toolkits") == commits, starts[-1:]

    store = ReceiptStore.for_run(run_dir(run.run_id))
    results = [r for r in store.receipts(source=WORKER) if r.kind == "result" and r.toolkit]
    band = f"{fixture.TOOLKIT_NAME}.{fixture.PKG_NAME}.{fixture.TOOL_NAME}"
    spread = f"{live_team.SECOND_TOOLKIT}.{live_team.SECOND_PKG}.{live_team.SECOND_TOOL}"
    record_of = {r.handle: (r.produced_by, r.toolkit, r.toolkit_commit) for r in results}
    for tool, toolkit in ((band, fixture.TOOLKIT_NAME), (spread, live_team.SECOND_TOOLKIT)):
        stamped = [r for r in results if r.produced_by == tool]
        assert stamped, f"no result of {tool}: {record_of}"
        assert all(r.toolkit == toolkit and r.toolkit_commit == commits[toolkit] and is_evidence(r)
                   for r in stamped), f"{tool}'s results stamp another toolkit or commit: {record_of}"
    boxed = evidence_boxes(report, store)
    cited = {(store.get(h.split("#", 1)[0]).produced_by, h.split("#", 1)[1]) for h in boxed
             if "#" in h and store.get(h.split("#", 1)[0])}
    assert {(band, "/ratio"), (spread, "/pa_range_deg")} <= cited, (
        f"the report does not draw both asked values (A's /ratio, B's /pa_range_deg) in the evidence box: {boxed}")
    assert all(reaches_the_record(store, h) for h in boxed), "an evidence value's chain does not reach the stored object"
    own = [w for key, w in workspaces if key == WORKER and w is not None]
    assert own and analyst_report_problems(dataclasses.replace(own[-1], written_report=report)) == []

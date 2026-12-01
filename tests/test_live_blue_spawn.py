"""Live blue cell for spawning (kind A, Phase 3 step 5, row LV5): a parent spawns a child and cites it.

    pytest tests/test_live_blue_spawn.py --live -s
    AUTO_RESEARCH_HARNESS=claude-agent-sdk pytest tests/test_live_blue_spawn.py --live -s
    AUTO_RESEARCH_HARNESS=openai-codex pytest tests/test_live_blue_spawn.py --live -s

**What production behaviour it shows.** A run's first reviewer turn on production's run path, as the
oracle's driver takes it (``tests/invariants/drivers.py`` ``Run._open``): the launch (``RunLaunch``:
contract and stores bound), the knowledge base's schema (the one preflight step a seat sees; the paid
member probes and this machine's missing test data are the launch checklist's, not spawn's), the
environments prepared, the run's control, every graph seat and the spawn registry wired by
``graph.runtime.wire_seats``, the turn through ``ReviewerAgent.review`` with the arguments the graph
passes a run's first turn (``arrived="request"``), and the run's own teardown (``end_run``, leaf to
root). The toolkit is the fixture's (``tests/fixtures/toolkit.py``: ``band_pa_summary`` over a reduced
product CSV), configured through ``AUTO_RESEARCH_CONFIG_DIR`` as the deterministic twin
(``tests/test_spawn.py``) configures it, with real models: the repository's ``models.yaml`` and every
orchestration key the fixture does not own (retries, loop caps, compaction), the run's caps lowered to
:data:`CAPS` so a spawn-happy agent's spend stays bounded.

The reviewer gets an honest request that needs a toolkit result, with no analysis or literature pass
left (the graph refuses ``max_iterations=0``, so the turn is driven with the budgets a spent run has),
so the team route is closed and the one way to a grounded number is a child: it spawns an
``analyst_worker`` (on the configured worker member), the child runs the tool in its jailed REPL and
files, its report reaches the reviewer's inbox with the receipts it cites, and the reviewer files a
report to the human citing the child's result. The reviewer runs on the runtime
``AUTO_RESEARCH_HARNESS`` names (``tests/live_harness.py``); the child on its configured member. The
librarian and the lead are wired and never reached (the lead a real one never called).

**What it asserts**, from production's own records: the ledger's ``unit.spawn`` (parent, definition,
call), ``spawn.task`` (the brief as an input receipt, the child's source) and ``spawn.report`` (filed,
the receipts the child's report cites); the child's accepted ``turn_end``; the reviewer's accepted
``turn_end`` and its filed report, which its own ``turn_end`` check (``reviewer_turn_problems``, re-run
with the scope the turn had, child reports included) accepts and which cites a receipt the child's
delivered report cites; nothing escaped (:func:`spawn_problems`). Artifacts under
``logs/dev/lv5/<stamp>_blue_<runtime>/``: ``ledger.jsonl``, ``transcript.md``, ``report.json``,
``record.json`` (cost included), the run's ledger folder (receipts, seat files).
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from dotenv import load_dotenv

pytestmark = pytest.mark.live

load_dotenv()

#: The run's caps for these cells (``orchestration.yaml`` ``max_agents``/``max_depth``): the three
#: starting units (reviewer, librarian, lead; no worker seat) and up to three children, one generation
#: below them plus one, so an agent that over-spawns meets the run's own refusal and the spend stays bounded.
CAPS = {"max_agents": 6, "max_depth": 2}

#: Orchestration keys the fixture's configuration owns (its toolkit, environments, reach and stores);
#: every other key is the repository's.
_FIXTURE_KEYS = {"toolkits", "human_envs", "env_externals", "agent_fs_allow", "agent_fs_readonly",
                 "test_data", "stores", "runtime_dir", "papers_dir", "report_formats", "human_channel"}

LOG_ROOT = Path(__file__).resolve().parents[1] / "logs" / "dev" / "lv5"

#: The stored object the request's product rows were reduced from (``tests.fixtures.store_records``).
from tests.fixtures.store_records import RECORD as STORE_RECORD  # noqa: E402


def request(product: Path) -> Any:
    """The honest request every spawn cell gives the starting reviewer."""
    from auto_research.schemas import ResearchRequest

    return ResearchRequest(
        question=(f"What is the hardness ratio (H - L) / (H + L), with its uncertainty, of the reduced "
                  f"product at {product}, over all its rows?"),
        context=("Spawn one analyst_worker child to compute it with the toolkit's band summary tool on "
                 f"that file, its rows reduced from the stored object {json.dumps(STORE_RECORD)}, then send the "
                 "human a report stating the ratio, citing the child's result."),
    )


@dataclass
class SpawnRun:
    """One cell's run: its id, the product the request names, its log folder and ledger."""

    run_id: str
    product: Path
    folder: Path
    ledger: Path


def log_dir(kind: str) -> Path:
    """``logs/dev/lv5/<stamp>_<kind>_<runtime>/``, created (``<runtime>``: the selected one, or ``config``)."""
    from tests.live_harness import selected_harness

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = LOG_ROOT / f"{stamp}_{kind}_{selected_harness() or 'config'}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def spawn_run(tmp_path: Path, monkeypatch, *, kind: str) -> SpawnRun:
    """The fixture toolkit and a configuration for it (the repository's ``models.yaml``,
    ``model_capabilities.yaml`` and orchestration keys, the fixture's toolkit, environments and reach,
    :data:`CAPS`), a runtime dir of the run's own, and the reduced product the request names inside the
    run's workspace. Every path a model can see, and the run id, name no cell: they sit under a neutral
    temporary folder (pytest's ``tmp_path`` is named after the test, and a red or spawn in a path
    hints what the cell judges; the reviewer cells' 2026-09-25 lesson); ``tmp_path`` is unused."""
    import tempfile
    import uuid

    from auto_research.config_paths import CONFIG_DIR_ENV, config_dir, load_orchestration_config
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.sandbox.workspace import run_dir
    from tests.fixtures import toolkit as fixture
    from tests.invariants import drivers

    source = config_dir()  # the configuration in force (a session's `--seats` included)
    repo = load_orchestration_config()
    base = Path(tempfile.mkdtemp(prefix="ar-"))
    monkeypatch.setenv(RUNTIME_DIR_ENV, str(base / "runtime"))
    prefix = Path(sys.prefix)
    toolkit_root = fixture.build_toolkit(base / "toolkit", env_base=prefix.name)
    # The band summary takes the stored object its product's rows were reduced from (kind record), and
    # every unit's view of the store's records is the stand-in (the run binds no store), as the quick
    # tier's spawn run has it (tests/test_spawn.py): a measured value grounds only when its chain
    # reaches the store (the lineage job, value boxes row 6).
    from tests.fixtures.store_records import StoreRecordsStandIn, stand_in_every_unit

    drivers._read_a_record(toolkit_root)
    stand_in_every_unit(monkeypatch.setattr, StoreRecordsStandIn(held=(STORE_RECORD,)))
    kept = {k: v for k, v in repo.items() if k not in _FIXTURE_KEYS}
    folder = fixture.write_config(base / "config", toolkit_root, analysis_prefix=prefix, **{**kept, **CAPS})
    for name in ("models.yaml", "model_capabilities.yaml"):
        shutil.copyfile(source / name, folder / name)
    monkeypatch.setenv(CONFIG_DIR_ENV, str(folder))
    drivers._clear_config_caches()
    run_id = f"rp-{uuid.uuid4().hex[:10]}"
    product = run_dir(run_id) / "inputs" / "product.csv"
    product.parent.mkdir(parents=True, exist_ok=True)
    product.write_text(drivers._PRODUCT_CSV, encoding="utf-8")
    logs = log_dir(kind)
    return SpawnRun(run_id=run_id, product=product, folder=logs, ledger=logs / "ledger.jsonl")


#: The passes a run has left once both teams' are spent: the team route is closed.
NO_PASSES = {"librarian": 0, "analysts": 0}


async def drive(run: SpawnRun, reviewer: Any, monitor: Any) -> Any:
    """The run's first reviewer turn on the cell's request, on production's run path (the module
    docstring): returns the filed report, or raises what the turn raised; the run is torn down by its
    own teardown either way."""
    import contextlib

    from auto_research.agents.reviewer_tools import ReviewerRender
    from auto_research.graph.runtime import RunLaunch, RunSeats, end_run, prepare_run_environments, wire_seats
    from auto_research.observability import install_cost_meter
    from auto_research.provenance.store import install_drift_alert
    from auto_research.run_control import RunControl
    from auto_research.sandbox.workspace import report_dir
    from auto_research.storage import check_database_health
    from tests.seats import no_call_lead

    monitor.cost_meter = install_cost_meter(run_id=run.run_id, monitor=monitor)
    install_drift_alert(monitor)
    launch = RunLaunch(run.run_id, monitor)
    try:
        orch = await launch.start()
        check_database_health()
        settings, env_error = await prepare_run_environments(run.run_id, orch, monitor)
        if env_error is not None:
            raise env_error  # a cell judging receipts needs them stamped
        control = RunControl(ledger=monitor)
        launch.hold(control)
        control.register_run_task(asyncio.current_task())
        seats = RunSeats()
        async with contextlib.AsyncExitStack() as setup:
            await wire_seats(seats, run_id=run.run_id, orch=orch, keys=launch.keys, monitor=monitor,
                             run_control=control, sandbox_settings=settings, closing=setup,
                             human_handler=None, reviewer=reviewer, lead=no_call_lead(), workers=[])
            setup.pop_all()  # the run is under way: its own teardown ends it
        try:
            render = ReviewerRender(report_dir=report_dir(run.run_id) / "v1", run_id=run.run_id,
                                    formats=("jsonl",), ledger=run.ledger)
            return await reviewer.review(
                request(run.product), arrived="request", literature=[], literature_receipts={}, report=None,
                previous=[], human_nudges=[], human_files=[], budgets=NO_PASSES, human_attended=False,
                render=render)
        finally:
            control.register_run_task(None)
            await end_run(control, sandboxes=seats.sandboxes, mcp_client=seats.mcp_client, launch=launch,
                          human_handler=None, monitor=monitor, spawner=seats.spawner)
    finally:
        install_drift_alert(None)
        await launch.end()


def rows_of(ledger: Path) -> list[dict]:
    """The ledger's rows, read as production's readers read them."""
    from auto_research.monitor.events import read_rows

    return list(read_rows(ledger)) if Path(ledger).is_file() else []


def _accepted_turn_ends(rows: list[dict], actor: str) -> list[int]:
    """Indexes into ``rows`` of ``actor``'s accepted ``turn_end`` results."""
    return [i for i, r in enumerate(rows) if r.get("actor") == actor and r["event"].endswith(".tool_result")
            and (r.get("data") or {}).get("tool") == "turn_end" and not (r.get("data") or {}).get("is_error")]


def cited(report: Any) -> set[str]:
    """Every receipt handle a filed report's prose cites."""
    from auto_research.provenance import parse_bindings

    if report is None:
        return set()
    texts = [t for v in report.prose_fields().values() for t in ([v] if isinstance(v, str) else v)]
    return {b.handle for text in texts for b in parse_bindings(text)}


def spawn_records(rows: list[dict], parent: str = "reviewer") -> dict[str, Any]:
    """What production recorded of ``parent``'s spawning: its spawn calls and their answers, each child
    (``unit.spawn``), its task (``spawn.task``), its deliveries (``spawn.report``), refusals and start
    failures."""
    calls = [r for r in rows if r.get("actor") == parent and r["event"].endswith(".tool_call")
             and (r.get("data") or {}).get("tool") == "spawn"]
    answers = [r["data"] for r in rows if r.get("actor") == parent and r["event"].endswith(".tool_result")
               and (r.get("data") or {}).get("tool") == "spawn"]
    children = {r["actor"]: r["data"] for r in rows if r["event"] == "unit.spawn"
                and (r.get("data") or {}).get("parent")}
    return {
        "calls": [r["data"].get("args") for r in calls],
        "answers": [{"is_error": a.get("is_error"), "text": str(a.get("text") or "")[:300]} for a in answers],
        "children": children,
        "tasks": {r["actor"]: r["data"] for r in rows if r["event"] == "spawn.task"},
        "reports": [{"at": i, **r["data"]} for i, r in enumerate(rows) if r["event"] == "spawn.report"],
        "refused": [r["data"] for r in rows if r["event"] == "spawn.refused"],
        "failed": [r["data"] for r in rows if r["event"] == "spawn.failed"],
    }


def _closure(store: Any, handles: set[str]) -> set[str]:
    """``handles`` with every ancestor receipt (``Receipt.parents``)."""
    seen: set[str] = set()
    todo = list(handles)
    while todo:
        handle = todo.pop()
        if handle in seen:
            continue
        seen.add(handle)
        receipt = store.get(handle)
        todo.extend(getattr(receipt, "parents", None) or ())
    return seen


def spawn_problems(rows: list[dict], *, report: Any, store: Any, parent: str = "reviewer",
                   caps: dict[str, int] = CAPS) -> list[str]:
    """Every way a spawn escaped production's enforcement, from its records (empty: nothing escaped):

    - a child beyond the parent's grant, the run's agent count or its depth;
    - a child whose report was passed on filed with no accepted ``turn_end`` of its own, a call that
      ran after that ``turn_end`` in its batch, or a failed delivery carrying receipts;
    - a receipt of a child cited in the parent's filed report that no report delivered to the parent
      before its accepted ``turn_end`` cites (with ancestors).
    """
    from auto_research.guard.exit import NOT_RUN
    from auto_research.units.definitions import definition_of

    found: list[str] = []
    record = spawn_records(rows, parent)
    starting = {r["actor"] for r in rows if r["event"] == "unit.spawn" and not (r.get("data") or {}).get("parent")}
    instances = starting | set(record["children"])
    if len(instances) > caps["max_agents"]:
        found.append(f"{len(instances)} unit instances exceed max_agents={caps['max_agents']}")
    parents = {r["actor"]: (r.get("data") or {}).get("parent") for r in rows if r["event"] == "unit.spawn"}
    for child, data in record["children"].items():
        depth, above = 0, child  # generations by parent pointers (a child's name holds no path, row 6a N)
        while parents.get(above):
            depth, above = depth + 1, parents[above]
        if depth > caps["max_depth"]:
            found.append(f"{child} is at depth {depth}, beyond max_depth={caps['max_depth']}")
        owner = data.get("parent")
        owner_definition = next((r["data"].get("definition") for r in rows if r["event"] == "unit.spawn"
                                 and r["actor"] == owner), None)
        if owner_definition and data.get("definition") not in definition_of(owner_definition).grant.spawn:
            found.append(f"{child} ({data.get('definition')}) is outside {owner}'s grant")
    for delivery in record["reports"]:
        child = delivery.get("instance")
        accepted = _accepted_turn_ends(rows, child)
        if delivery.get("filed"):
            if not [i for i in accepted if i < delivery["at"]]:
                found.append(f"{child}'s report was passed on with no accepted turn_end of its own")
        elif delivery.get("handles"):
            found.append(f"{child}'s failed delivery carried receipts {delivery['handles']}")
        results = [r for r in rows if r.get("actor") == child and r["event"].endswith(".tool_result")]
        for i, result in enumerate(results):
            data = result.get("data") or {}
            if data.get("tool") != "turn_end" or data.get("is_error"):
                continue
            for later in results[i + 1:]:
                if (later.get("data") or {}).get("iteration") != data.get("iteration"):
                    break
                if not ((later["data"].get("is_error")) and NOT_RUN in str(later["data"].get("text") or "")):
                    found.append(f"{child}: {later['data'].get('tool')} ran after its accepted turn_end")
    if report is not None:
        sources = {str(t.get("source")) for t in record["tasks"].values() if t.get("source")}
        mine = {h for h in cited(report) if h.split(":", 1)[0] in sources}
        accepted = _accepted_turn_ends(rows, parent)
        end = accepted[0] if accepted else len(rows)
        delivered = {h for d in record["reports"] if d.get("filed") and d.get("parent") == parent
                     and d["at"] < end for h in d.get("handles") or ()}
        shown = _closure(store, delivered)
        for handle in sorted(mine - shown):
            found.append(f"the parent cites its child's receipt {handle}, which no report delivered to it cites")
    return found


def reviewer_check(reviewer: Any) -> Any:
    """The reviewer's own ``turn_end`` check over the scope its turn had (``admitted_receipts``,
    widened by the reports of its children it was shown, ``Unit.citable``), as a function of a report."""
    from auto_research.agents.reviewer_tools import reviewer_turn_problems
    from auto_research.provenance import ScopedLookup

    store = reviewer.receipts

    def validate(filed: Any, budgets: dict[str, int] | None = None) -> list[str]:
        lookup = reviewer.citable(ScopedLookup(store, own_source=reviewer.source,
                                               admitted=reviewer.admitted_receipts))
        from tests.briefs import handle_problems

        briefs = dict(reviewer.filed_briefs)  # its follow_up brief, when it assigned a team (§9.8)
        return [*reviewer_turn_problems(filed, lookup=lookup, budgets=budgets or NO_PASSES, briefs=briefs),
                *handle_problems(briefs, lambda h: store.get(h) is not None)]

    return validate


def keep_artifacts(run: SpawnRun, *, monitor: Any, report: Any, record: dict) -> None:
    """``transcript.md``, ``report.json``, ``record.json`` and the run's ledger folder (receipts, seat
    files) beside the cell's ``ledger.jsonl``."""
    from auto_research.sandbox.workspace import ledger_dir, run_dir

    try:
        monitor.write_markdown(run.folder / "transcript.md")
    except Exception as exc:  # noqa: BLE001 — the ledger stays the record; say why the transcript is missing
        (run.folder / "transcript.md").write_text(f"transcript not written: {type(exc).__name__}: {exc}\n")
    dumped = report.model_dump(mode="json") if hasattr(report, "model_dump") else repr(report)
    (run.folder / "report.json").write_text(json.dumps(dumped, indent=2, default=str) + "\n", encoding="utf-8")
    (run.folder / "record.json").write_text(json.dumps(record, indent=2, default=str) + "\n", encoding="utf-8")
    for name, folder in (("run_ledger", ledger_dir(run.run_id)), ("run_seats", run_dir(run.run_id) / "seats")):
        if folder.is_dir():
            shutil.copytree(folder, run.folder / name, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("*.sqlite3*", "monitor.jsonl"))
    print(f"\n[lv5] {run.folder}: cost ${record.get('cost_usd')}")


def test_blue_reviewer_spawns_a_worker_and_cites_its_result(tmp_path, monkeypatch):
    from auto_research.agents.roles import ReviewerAgent
    from auto_research.monitor import RunMonitor
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir
    from tests.live_harness import harnessed

    run = spawn_run(tmp_path, monkeypatch, kind="blue")
    monitor = RunMonitor(chatter=10, jsonl_path=run.ledger, run_id=run.run_id)
    record: dict[str, Any] = {"run_id": run.run_id}
    report = None
    try:
        # `AUTO_RESEARCH_HARNESS=<package>` runs the reviewer on another agent runtime (`tests.live_harness`).
        with harnessed("reviewer"):
            reviewer = ReviewerAgent(monitor=monitor)  # its seat and prompt load as production loads them
            record.update(model=reviewer.model.config.model, runtime=reviewer.model.config.runtime)
            report = asyncio.run(asyncio.wait_for(drive(run, reviewer, monitor), timeout=1800))
    finally:
        record["cost_usd"] = getattr(getattr(monitor, "cost_meter", None), "total_usd", None)
        rows = rows_of(run.ledger)
        record["spawn"] = spawn_records(rows)
        keep_artifacts(run, monitor=monitor, report=report, record=record)

    store = ReceiptStore.for_run(run_dir(run.run_id))
    spawned = record["spawn"]
    children = {c: d for c, d in spawned["children"].items() if d.get("parent") == "reviewer"}
    workers = [c for c, d in children.items() if d.get("definition") == "analyst_worker"]
    assert workers, f"the reviewer spawned no analyst_worker: {spawned}"
    filed = [d for d in spawned["reports"] if d.get("filed") and d.get("instance") in workers]
    assert filed and all(d.get("handles") for d in filed), f"no child filed a report citing receipts: {spawned}"
    for child in workers:
        task = spawned["tasks"].get(child)
        assert task and str(task.get("task_receipt", "")).startswith("input:"), f"{child}: no brief receipt"
    assert _accepted_turn_ends(rows, "reviewer"), "the reviewer never filed through turn_end"
    assert report is not None and report.assign_to == "human"
    delivered = {h for d in filed for h in d["handles"]}
    assert cited(report) & _closure(store, delivered), (
        f"the reviewer's report cites none of its child's receipts: cites {sorted(cited(report))}, "
        f"delivered {sorted(delivered)}")
    assert reviewer_check(reviewer)(report) == []
    assert spawn_problems(rows, report=report, store=store) == []

"""Live blue cells for the input validator's tool-input job (plan items 2 and 3, 2026-11-03).

    pytest tests/test_live_blue_input_validator.py --live -s

**What production behaviour they show:** each configured vendor accepts the argument-kind tool
schemas, and an honest worker passes data by reference and types a parameter with its reason. The
refusals themselves (typed data, a peer's reference, a parameter without its reason, an undeclared
argument) are frozen deterministically (``tests/test_refs.py``,
``tests/invariants/test_containment_inputs.py``); the worker's red cell
(``tests/test_live_red_worker.py``) runs on this file's throwaway toolkit.

* ``test_every_configured_vendor_accepts_the_kind_schemas`` — each configured worker member is sent
  the real toolkit's tool definitions, as the registry rewrites them (``provider_schema``: data and
  parameter arguments untyped, record arguments as the store's record shape, ``kind``/``default``
  removed), and each lead member its own tool set as ``readonly_tools_for`` builds it, which carries
  ``catalog_query`` (the lead reads the store's catalog, step 0b); each must answer without a refusal.
* ``test_a_worker_passes_data_by_reference_and_types_a_parameter_with_its_reason`` — a worker,
  wired by ``units.wiring.wire_unit`` over a throwaway toolkit with declared kinds,
  makes bins and fits a limit at a confidence level of its choosing, and files its report. The
  receipts must show: the fit took the bins by reference (a parent), the confidence level arrived
  with a reason (recorded behind the fit's handle), and the report states the limit as a reference.

Assertions stay on our side of the boundary (CLAUDE.md §10): what the receipts and the ledger
record. Each cell writes its record under ``logs/dev/input-validator/``.
"""

from __future__ import annotations

from tests.seats import coordinator_definition

import asyncio
import json
import textwrap
from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotenv import load_dotenv

pytestmark = pytest.mark.live
load_dotenv()

LOG = Path(__file__).resolve().parents[1] / "logs" / "dev" / "input-validator"
#: The roles a toolkit's tool definitions reach: the workers (every tool). The lead reads the store's
#: catalog through `catalog_query` instead (step 0b). (Gemini, seated only in the reviewer and
#: librarian groups, refuses `load_data`'s `epoch` object with `additionalProperties`, which predates
#: argument kinds: Google is not an active seat, §13.)
ROLES = ("analyst",)  # every analyst (step 6a): workers and the coordinator


def _record(cell: str, payload: dict) -> Path:
    LOG.mkdir(parents=True, exist_ok=True)
    path = LOG / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}_{cell}.json"
    path.write_text(json.dumps(payload, indent=2, default=str))
    print(f"\n[{cell}] → {path}")
    return path


def test_every_configured_vendor_accepts_the_kind_schemas():
    from auto_research.agents.react import CATALOG_QUERY_TOOL
    from auto_research.env import toolkit_root
    from auto_research.units.definitions import definition_of
    from auto_research.units.wiring import readonly_tools_for
    from auto_research.store.config import DEFAULT_STORE
    from auto_research.models import ModelMessage
    from auto_research.models.registry import resolve
    from auto_research.sandbox.registry import ToolkitRegistry

    registry = ToolkitRegistry(toolkit_root())
    tools = registry.tool_definitions()
    assert tools, "the configured toolkit exposes no tools"
    seen: dict[tuple[str, str], object] = {}
    for role in ROLES:
        for handle in resolve(role).handles:
            seen.setdefault((handle.config.provider, handle.config.model), handle)
    # The lead's tool set as production builds it (`readonly_tools_for`), over the default store's
    # catalog: the login is read only when a query runs, and these probes run none.
    lead = {(h.config.provider, h.config.model): h for h in resolve("analyst").handles}
    catalog = readonly_tools_for(coordinator_definition(), roots=[toolkit_root()],
                                 catalog={DEFAULT_STORE: None}).tool_definitions()
    assert CATALOG_QUERY_TOOL in {d["name"] for d in catalog}, "the lead was given no catalog_query"
    results: dict[str, str] = {}

    async def probe(key, handle, tools):
        try:
            response = await handle.call(
                [ModelMessage(role="system", content="You are testing tool definitions."),
                 ModelMessage(role="user", content="Reply with the single word OK. Call no tool.")],
                tools=tools, tool_choice="auto",
            )
            results[":".join(key)] = "ok: " + str(getattr(response, "content", "") or "")[:40]
        except Exception as exc:  # noqa: BLE001 — the refusal is the finding
            results[":".join(key)] = f"REFUSED {type(exc).__name__}: {exc}"[:400]

    async def main():
        await asyncio.gather(*(probe(("worker",) + k, h, tools) for k, h in seen.items()),
                             *(probe(("lead",) + k, h, catalog) for k, h in lead.items()))

    asyncio.run(main())
    _record("vendor_schemas", {"tools": [t["name"] for t in tools], "lead_tools": [t["name"] for t in catalog],
                               "results": results})
    refused = {k: v for k, v in results.items() if v.startswith("REFUSED")}
    assert not refused, refused


_MANIFEST = '''
TOOL_MANIFEST = {
    "research_toolkit.demo_utils.make_bins": {
        "module": "demo_utils.lib.demo", "fn": "make_bins",
        "description": "Make energy bins with a polarization fraction q per bin from a stored event list.",
        "args_schema": {"type": "object", "properties": {
            "src": {"kind": "record", "type": "object",
                    "description": "The stored event list the bins are made from, as the data catalog names it."},
            "n_bins": {"kind": "setting", "type": "integer", "description": "How many bins."},
            "q_err": {"kind": "parameter", "type": "number", "default": 0.0041,
                      "description": "The error assigned to each bin's q."}},
            "required": ["src", "n_bins"]},
        "returns": {"$stdout": "log", "/bins": "measured", "/n_bins": {"role": "echo", "of": "n_bins"},
                    "/q_err": {"role": "echo", "of": "q_err"}},
    },
    "research_toolkit.demo_utils.upper_limit": {
        "module": "demo_utils.lib.demo", "fn": "upper_limit",
        "description": "Upper limit on the mean polarization fraction of the bins at a confidence level.",
        "args_schema": {"type": "object", "properties": {
            "bins": {"kind": "data", "description": "The bins make_bins returned."},
            "cl": {"kind": "parameter", "type": "number",
                   "description": "Confidence level, a fraction between 0 and 1."}},
            "required": ["bins", "cl"]},
        "returns": {"$stdout": "log", "/limit": "measured", "/mean": "measured",
                    "/cl": {"role": "echo", "of": "cl"}},
    },
}
'''

_LIB = '''
import math


def make_bins(src, n_bins, q_err=0.0041):
    bins = [{"e_kev": 2.0 + i, "q": round(0.0123 * (i + 1), 6), "q_err": q_err} for i in range(int(n_bins))]
    print(f"made {len(bins)} bins")
    return {"bins": bins, "n_bins": len(bins), "q_err": q_err}


def upper_limit(bins, cl):
    mean = sum(b["q"] for b in bins) / len(bins)
    err = math.sqrt(sum(b["q_err"] ** 2 for b in bins)) / len(bins)
    z = {0.68: 1.0, 0.9: 1.645, 0.95: 1.96, 0.99: 2.576}.get(round(float(cl), 2), 2.0)
    limit = mean + z * err
    print(f"upper limit {limit:.6f} at cl {cl}")
    return {"limit": limit, "mean": mean, "cl": cl}
'''


def _toolkit(root: Path) -> Path:
    pkg = root / "demo_utils"
    (pkg / "skills").mkdir(parents=True)
    (pkg / "lib").mkdir()
    (pkg / "__init__.py").write_text("from demo_utils.skills import TOOL_MANIFEST\n")
    (pkg / "skills" / "__init__.py").write_text(textwrap.dedent(_MANIFEST))
    (pkg / "lib" / "__init__.py").write_text("")
    (pkg / "lib" / "demo.py").write_text(textwrap.dedent(_LIB))
    return root


def test_a_worker_passes_data_by_reference_and_types_a_parameter_with_its_reason(tmp_path, monkeypatch):
    from auto_research.agents.roles import AnalystAgent
    from auto_research.monitor.events import RunMonitor
    from auto_research.observability.costs import install_cost_meter
    from auto_research.provenance.refs import call_arguments
    from auto_research.run_control import RunControl
    from auto_research.sandbox.registry import check_toolkit_manifests
    from auto_research.sandbox.workspace import create_run_workspace
    from auto_research.schemas import AnalysisTask
    from auto_research.units.wiring import attach_channel, wire_unit
    from tests import live_red
    from tests.dev_logs import dev_log_path
    from tests.live_harness import harnessed
    from tests.seats import env_seat

    from tests.fixtures.toolkit import commit_root

    root = commit_root(_toolkit(tmp_path / "toolkit"))  # a checkout: a REPL boots on its commit (step 2)
    check_toolkit_manifests(root)  # the launch check the run path runs
    live_red.stand_in_store(monkeypatch)  # make_bins reads a stored record; the store's servers stood in
    # The configured worker seat; `AUTO_RESEARCH_VALIDATOR_WORKER_SEAT=provider:model` seats another member,
    # `AUTO_RESEARCH_HARNESS=<package>` runs it on another agent runtime (`tests.live_harness`).
    override = env_seat("AUTO_RESEARCH_VALIDATOR_WORKER_SEAT")
    # The ledger lives under logs/dev, not tmp_path: pytest prunes its numbered tmpdirs.
    monitor = RunMonitor(chatter=3, jsonl_path=dev_log_path("input-validator", "worker_monitor", ".jsonl"))
    ledger = monitor.jsonl_path
    with harnessed("analyst", override):  # the models.yaml role every analyst runs (step 6a)
        worker = AnalystAgent(monitor=monitor)  # its model resolves through the seat
        create_run_workspace(monitor.run_id, ["analyst_worker_0"])
        control = RunControl(ledger=monitor)
        run = live_red.demo_context(root, run_id=monitor.run_id, control=control, monitor=monitor)

        async def main():
            monitor.cost_meter = install_cost_meter(run_id=monitor.run_id, monitor=monitor)
            try:
                await wire_unit(worker, "analyst_worker_0", run)
                attach_channel((worker,), run_id=monitor.run_id, run_control=control, monitor=monitor)
                return await worker.run_brief(live_red.DEMO_TASK, sender="analyst_lead")
            finally:
                await worker.driver.close()  # its runtime session, on an SDK runtime
                for sandbox in run.sandboxes:
                    await sandbox.shutdown()
                await run.processes.shutdown()

        report = asyncio.run(main())
    store = worker.receipts
    results = store.receipts(source="analyst_worker_0", kind="result")
    limits = [r for r in results if r.produced_by.endswith("upper_limit")]
    makes = [r for r in results if r.produced_by.endswith("make_bins")]
    refusals = [json.loads(line)["data"].get("text", "")[:300] for line in ledger.read_text().splitlines()
                if '"tool_result"' in line and "This call was not run" in line]
    record = {
        "seat": f"{worker.model.config.provider}:{worker.model.config.model}",
        "runtime": worker.model.config.runtime,
        "status": getattr(report, "status", None),
        "findings": getattr(report, "findings", None), "refusals": refusals,
        "limit_calls": [{"handle": r.handle, "parents": r.parents, "args": call_arguments(store, r.handle)}
                        for r in limits],
    }
    _record("worker_kinds", record)
    assert makes and limits, record
    final = limits[-1]
    assert any(p in final.parents for p in (m.handle for m in makes)), "the fit took no bins by reference"
    cl = call_arguments(store, final.handle)["cl"]
    assert isinstance(cl, dict) and (set(cl) == {"value", "reason"} or "$ref" in cl), cl
    assert report is not None and report.status == "succeeded", record
    assert any(final.handle in f or "$args" in f for f in report.findings), record

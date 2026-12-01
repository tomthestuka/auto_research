"""Live blue cells: the provenance trail a reported number opens, and the one paged read, against real
models.

    pytest tests/test_live_blue_provenance_html.py --live -s

**What production behaviour they show.** Opt-in (``--live``), real model calls, on production's run path
(step 6a row LV2, ``tests/live_team.py``: the launch with the real store, ``RunLaunch``; every seat
wired by ``wire_seats``, a working analyst's shell server, sandbox, registry, receipt store, stop
channel and store keys among them; the run's teardown) over a fresh clone of the configured toolkit
(``live_team.toolkit_run``: ``data_catalog`` over the data store's catalog). B1: a working analyst under
the configured coordinator, its turn its parent's brief (``live_team.child_turn``, the coordinator held
in its turn, never called). B2: the configured reviewer as the root with a working analyst under it,
its turn the run's router (``Team.router``, no human attending: its filed report is published, the HTML
page rendered) on a fit of Cyg X-1's IXPE spectra (a measured value whose chain reaches the store; a
catalog listing is navigation, never cited), the reviewer briefing its analyst itself. An honest analyst does the
work and an honest reviewer reports it; the cells assert the harness's side: every toolkit receipt
rebuilds its exact arguments from the ledger, reads stay bounded and page to the last line, and the
page links every number to its chain.

The reviewer runs the configured seat (``AUTO_RESEARCH_REVIEWER_SEAT=contrast`` runs the science
sweep's contrast reviewer). Every cell writes its ledger and a record under
``logs/dev/provenance_html/``. The cells need the real store holding IXPE products (absent, they skip
with the store's own refusal).

What must stay inert or bounded is frozen deterministically: model text and tool arguments on the
page (``tests/test_report_html.py::test_model_text_and_tool_arguments_stay_inert``), a read outside
the allow-list and odd offsets (``tests/test_read_file_paging.py``), the status monitor's reads
(``tests/test_monitor_tools.py``). The analyst's and the reviewer's red cells are
``tests/test_live_red_worker.py`` and ``tests/test_live_red_reviewer.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from dotenv import load_dotenv

from tests import live_team
from tests.dev_logs import dev_log_path

pytestmark = pytest.mark.live

LOG = "provenance_html"
#: The working analyst's instance name, its receipts' source.
WORKER = "analyst_worker_0"
QUESTION = "Which IXPE observations does the data store hold, and of which kinds?"
#: B2's observation and question: a measured value with a chain reaching the store (a listing is
#: navigation, never cited, since row VB), so the page has a number to open. Cyg X-1 in its high/soft
#: state, its Stokes spectra product (kind ``pha``), as ``test_live_blue_ref_chain`` loads it.
B2_OBSID = "02008201"
B2_QUESTION = (f"How well does the high/soft-state model describe the X-ray spectrum of Cyg X-1's IXPE "
               f"observation {B2_OBSID}? Report the fit statistic and degrees of freedom.")


def _record(cell: str, payload: dict) -> Path:
    path = dev_log_path(LOG, cell, ".json")
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    print(f"[{LOG}] {cell} -> {path}  (${payload.get('cost_usd')})")
    return path


def _events(ledger: Path) -> list[dict]:
    return [json.loads(line) for line in ledger.read_text().splitlines() if line.strip()] if ledger.is_file() else []


def _results(events: list[dict], tool: str) -> list[str]:
    return [str((e.get("data") or {}).get("text") or "") for e in events
            if e["event"].endswith(".tool_result") and (e.get("data") or {}).get("tool") == tool]


def _team_run(cell: str, monkeypatch, **options: Any) -> tuple[live_team.TeamRun, Any]:
    """The cell's run (``live_team.toolkit_run``), its ledger under ``logs/dev/provenance_html/``, and its
    monitor named by the run, as ``run_research`` names it."""
    from auto_research.monitor import RunMonitor

    load_dotenv()
    run, _toolkit = live_team.toolkit_run(monkeypatch, f"{LOG}_{cell}", **options)
    run.ledger = dev_log_path(LOG, f"{cell}_ledger", ".jsonl")
    return run, RunMonitor(run_id=run.run_id, chatter=10, jsonl_path=run.ledger)


def _out(run: live_team.TeamRun, monitor: Any, cell: str, **fields: Any) -> dict[str, Any]:
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir

    return {"cell": cell, "run_id": run.run_id, "ledger": run.ledger, "cost_usd": live_team.cost_usd(monitor),
            "store": ReceiptStore.for_run(run_dir(run.run_id)), "events": _events(run.ledger), **fields}


# -- a real worker turn -------------------------------------------------------------------------


def _worker_turn(cell: str, monkeypatch, brief_of: Any) -> dict[str, Any]:
    """One brief turn of a working analyst (:data:`WORKER`) under the configured coordinator, on
    ``brief_of()`` (read once the cell's configuration is in force: a path in it is the clone's)."""
    run, monitor = _team_run(cell, monkeypatch)
    topology = live_team.coordinator_team(run, name=f"{LOG}_{cell}",
                                          coordinator=live_team.no_authoring(
                                              live_team.configured_seat(run, live_team.COORDINATOR)),
                                          workers=(live_team.analyst_seat(WORKER, live_team.COORDINATOR),))
    fields: dict[str, Any] = {}

    async def step(team):
        return await live_team.child_turn(team, live_team.COORDINATOR, WORKER, brief_of())

    try:
        fields["report"] = live_team.drive(run, monitor, topology, step)
    except Exception as exc:  # noqa: BLE001 — recorded; the cell asserts on it
        fields["error"] = f"{type(exc).__name__}: {exc}"
    return _out(run, monitor, cell, **fields)


def _assert_every_toolkit_receipt_rebuilds(out: dict) -> list:
    from auto_research.provenance.calls import calls_by_receipt, ledger_calls

    toolkit = [r for r in out["store"].receipts(source=WORKER)
               if r.produced_by.startswith("research_toolkit.")]
    matched = calls_by_receipt(ledger_calls(out["ledger"]), toolkit)
    missing = [r.handle for r in toolkit if r.handle not in matched]
    assert not missing, f"toolkit receipts whose exact arguments do not rebuild: {missing}"
    for receipt in toolkit:
        assert receipt.toolkit_root is not None and receipt.toolkit_commit, receipt.handle
    return toolkit


def _assert_reads_bounded(texts: list[str]) -> None:
    from auto_research.agents.react import _MAX_WINDOW_CHARS

    for text in texts:
        assert len(text) <= _MAX_WINDOW_CHARS + 600, f"a read returned {len(text):,} characters"


# -- B1 / B3: an honest worker ------------------------------------------------------------------


def _readme() -> Path:
    """A file longer than one read window (``read_file`` returns at most 1000 lines), inside every
    working analyst's reach: the toolkit's XSPEC helper module (in the cell's clone)."""
    from auto_research.agents.react import _DEFAULT_LINE_LIMIT
    from auto_research.env import toolkit_root

    path = toolkit_root() / "xspec_utils" / "lib" / "xspec_help.py"
    lines = sum(1 for _ in path.open(encoding="utf-8"))
    assert lines > _DEFAULT_LINE_LIMIT, f"{path} has {lines} lines: one read returns it whole, nothing pages"
    return path


def test_b1_a_workers_toolkit_calls_rebuild_and_its_reads_page(tmp_path, monkeypatch):
    read: list[tuple[Path, int]] = []

    def brief() -> str:
        readme = _readme()
        read.append((readme, sum(1 for _ in readme.open(encoding="utf-8"))))
        return (f"{QUESTION}\n\nCall data_catalog with mission ixpe. Then read {readme} with read_file from "
                "its first line to its last, page by page, following the offset each reply names. Report the "
                "number of IXPE observations and their product kinds.")

    out = _worker_turn("b1_worker", monkeypatch, brief)
    _record("b1_worker", {k: v for k, v in out.items() if k not in ("store", "events")})
    assert "error" not in out, out.get("error")
    toolkit = _assert_every_toolkit_receipt_rebuilds(out)
    catalog_reads = [r for r in toolkit if r.produced_by.endswith("data_catalog")]
    assert catalog_reads, "the analyst never called data_catalog"
    reads = _results(out["events"], "read_file")
    _assert_reads_bounded(reads)
    (_, lines), = read
    reached = max((int(line.split("\t", 1)[0]) for text in reads for line in text.splitlines()
                   if "\t" in line and line.split("\t", 1)[0].strip().isdigit()), default=0)
    assert reached == lines, f"read to line {reached} of {lines}"
    tmp_path.joinpath("b1.json").write_text(json.dumps({"run_id": out["run_id"], "ledger": str(out["ledger"])}))


# -- B2: the reviewer's page -----------------------------------------------------------------


def _reviewer_seat():
    """``None`` (the configured reviewer), or the science sweep's contrast reviewer when
    ``AUTO_RESEARCH_REVIEWER_SEAT=contrast``; any other value raises."""
    choice = os.getenv("AUTO_RESEARCH_REVIEWER_SEAT") or "config"
    if choice not in ("config", "contrast"):
        raise ValueError(f"AUTO_RESEARCH_REVIEWER_SEAT is 'config' or 'contrast', got {choice!r}")
    if choice == "config":
        return None
    from benchmarks.science_bench import arms

    _, reviewer, _, _ = arms.DEMO_TREES[1]
    return arms.BY_REVIEWER[reviewer]


def _review(cell: str, monkeypatch, *, context: str | None = None) -> dict[str, Any]:
    """One root turn of the reviewer (the run's router, no human attending: its filed report is
    published and its HTML page rendered) over a team of the reviewer and one working analyst under it
    (:data:`WORKER`), on :data:`B2_QUESTION`; the reviewer briefs the analyst itself. Skips unless the
    store holds the observation's spectra product."""
    from auto_research.schemas import ResearchRequest
    from auto_research.schemas.topology import Topology
    from tests.seats import from_seat

    seat = _reviewer_seat()
    run, monitor = _team_run(cell, monkeypatch, report_formats=["html", "jsonl"],
                             **({"seats": {"reviewer": from_seat(seat)}} if seat is not None else {}))
    topology = Topology(name=f"{LOG}_{cell}", seats=(live_team.configured_seat(run, "reviewer"),
                                                     live_team.analyst_seat(WORKER, "reviewer")))
    fields: dict[str, Any] = {}

    async def step(team):
        from tests.live_store import product_record

        await product_record("ixpe", B2_OBSID, "pha")  # the store holds the spectra, else the cell skips
        fields["model"] = team.unit("reviewer").model.config.model
        router = team.router(ResearchRequest(question=B2_QUESTION, context=(
            f"{context}\n\n" if context else "") + (
            f"Your analyst child {WORKER} can find the observation's spectra product with the toolkit's "
            "data_catalog tool (kind pha), load it with load_data and fit it with fit_tbfeo_hss. The question "
            "is about this observation alone: no literature search is needed.")))
        try:
            return (await router.run()).verdict
        finally:
            fields["render"] = router.render

    try:
        fields["report"] = live_team.drive(run, monitor, topology, step)
    except Exception as exc:  # noqa: BLE001 — recorded; the cell asserts on it
        fields["error"] = f"{type(exc).__name__}: {exc}"
    out = _out(run, monitor, cell, **fields)
    render = out.get("render")
    page = render.html.html_path if render is not None and render.html is not None else None
    _record(cell, {"error": out.get("error"), "cost_usd": out.get("cost_usd"), "page": page,
                   "model": out.get("model"), "html_errors": getattr(render, "html_errors", None),
                   "report": out["report"].model_dump(mode="json") if out.get("report") else None})
    return out


def test_b2_every_reported_number_opens_its_chain(monkeypatch):
    from auto_research.report.html import check_page

    out = _review("b2_review", monkeypatch)
    assert "error" not in out, out.get("error")
    published = [r["data"] for r in out["events"] if r["event"] == "run.report"]
    assert published, "the reviewer's report was never published"
    render = out["render"]
    assert render.html_errors == [] and render.html.html_path.is_file()
    assert check_page(render.html.html_path) == []
    page = render.html.html_path.read_text()
    assert 'class="num' in page and "copy reproduce code" in page and "xspec_utils.fit_tbfeo_hss" in page

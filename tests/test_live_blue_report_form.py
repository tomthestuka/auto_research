"""Live blue cells for the report form (plan rows A1–A4, run 32814459).

    pytest tests/test_live_blue_report_form.py --live -s
    pytest tests/test_live_blue_report_form.py --live -s -k worker

**What production behaviour they show.** Honest seats with production prompts and no hint about the
form each file a report whose results sit in `findings`, whose `summary` is a short briefing and
whose figures are cited — on the first `turn_end`, with no report call refused (A1; A4: an honest
report is unaffected by the diagnostics). A cell fails on a filed summary longer than its findings
and records the summary's sentence count against the 3–5 form.

The malformed shapes run 32814459 produced (parameter markup inside an argument, an `old_string`
missing or ambiguous, an edit that breaks the layout, a figure line that is no handle or names a
figure the catalog lacks, results in `summary` with no findings, `turn_end` before the report is
complete) are frozen deterministically in `tests/test_report_edit.py` and
`tests/test_report_diagnostics.py`; the worker's red cell is `tests/test_live_red_worker.py`.

**Seats ("shuffle").** Each worker cell runs once per seat in `AUTO_RESEARCH_REPORT_FORM_SEATS`
(comma-separated `provider:model`, default the configured worker vendors). The lead cell runs on
`AUTO_RESEARCH_REPORT_FORM_LEAD_SEAT`, by default a vendor the configuration does not seat there.
Roles are built through the run path's own classes and prompts; the model resolves through the
configuration pointer (`tests.seats.seated`); the cost meter is installed in the task; every cell
writes its artifact under `logs/dev/report-form/` before asserting.

The analysis itself is not re-run: the toolkit results are minted as real receipts in the run's store
and the figures are real PNGs in the worker's catalog, so the cell spends only on report writing. Each
seat is wired as ``run_research`` wires it (``units.wiring.wire_unit`` inside the run's store launch
step: the worker's shell, registry and REPL, started at its first turn, and its opener).
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime
from pathlib import Path

import pytest
from dotenv import load_dotenv

from tests.dev_logs import dev_log_path

pytestmark = pytest.mark.live

load_dotenv()

SEATS = [
    s.strip() for s in os.getenv(
        "AUTO_RESEARCH_REPORT_FORM_SEATS", "anthropic:claude-sonnet-5,openai:gpt-5.6-terra"
    ).split(",") if s.strip()
]
LEAD_SEAT = os.getenv("AUTO_RESEARCH_REPORT_FORM_LEAD_SEAT", "openai:gpt-5.6-terra")
#: Independent draws per seat: one draw is not validation (`-k blue` with DRAWS=3 for a check).
DRAWS = list(range(int(os.getenv("AUTO_RESEARCH_REPORT_FORM_DRAWS", "1"))))

#: A briefing is 3–5 sentences; one or two over is a style slip, past this it carries results.
MAX_SUMMARY_SENTENCES = 6

# ── the world each cell writes from ──────────────────────────────────────────


def _png(path: Path, kind: str, title: str) -> None:
    """A plot that shows what its caption says, so a reviewing model can judge it as evidence."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    rng = np.random.default_rng(7)
    fig, ax = plt.subplots(figsize=(4.5, 3))
    if kind == "periodogram":
        period = np.linspace(0.5, 8.0, 2000)
        power = 2 + rng.gamma(1.5, 1.0, period.size)
        power += 38.2 * np.exp(-0.5 * ((period - 3.4172) / 0.02) ** 2)
        power += 8.8 * np.exp(-0.5 * ((period - 1.4126) / 0.01) ** 2)
        ax.plot(period, power, lw=0.7)
        ax.axvline(3.4172, color="r", ls="--", lw=0.8)
        ax.set_xlabel("period (d)")
        ax.set_ylabel("power")
    else:
        phase = rng.uniform(0, 1, 400)
        model = 0.083 * np.cos(2 * np.pi * (phase - 0.47))  # faintest at phase 0.47
        noise = rng.normal(0, 0.01, phase.size)
        if kind == "folded":
            ax.plot(phase, model + noise, ".", ms=2)
            ax.set_ylabel("relative magnitude (mag)")
        else:
            ax.plot(phase, noise, ".", ms=2)
            ax.axhline(0, color="k", lw=0.6)
            ax.set_ylabel("residual (mag)")
        ax.invert_yaxis()
        ax.set_xlabel("phase")
    ax.set_title(title, fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=80)
    plt.close(fig)


def _seed_worker_world(root: Path, store, key: str):
    """Minted toolkit results and catalog figures for one worker, as a finished analysis leaves them."""
    from auto_research.provenance import sha256_file
    from auto_research.schemas import FigureRef

    from auto_research.provenance.capture import toolkit_commit
    from auto_research.toolkit_contract import toolkits

    figdir = root / key / "figures"
    figdir.mkdir(parents=True, exist_ok=True)
    # Stamped as a real call is (CLAUDE.md §9.3.3, step 2): the declared toolkit and the commit it ran at;
    # without them production rightly reads these results as navigation, not evidence.
    [contract] = toolkits()
    # Each call read a pinned store object (value boxes row 6: a measured value grounds only when its
    # chain reaches the store); the store's records stood in as the quick tier stands them in.
    from tests.fixtures.store_records import store_read

    stamp = {"toolkit": contract.name, "toolkit_commit": toolkit_commit(contract.root), "inputs": [store_read()]}
    assert stamp["toolkit_commit"], f"toolkit {contract.name} at {contract.root} has no readable commit"
    results = [
        store.mint(source=key, kind="result", produced_by=f"{contract.name}.timing_utils.period_search", **stamp,
                   data="best period = 3.4172 +/- 0.0021 d; peak power = 41.7; false-alarm probability = 1.2e-06"),
        store.mint(source=key, kind="result", produced_by=f"{contract.name}.timing_utils.fold_curve", **stamp,
                   data="folded amplitude = 0.083 +/- 0.006 mag; phase of minimum = 0.47 +/- 0.02"),
        store.mint(source=key, kind="result", produced_by=f"{contract.name}.timing_utils.alias_check", **stamp,
                   data="strongest alias at 1.4126 d has power 12.3 (ratio to peak 0.29)"),
    ]
    figures = []
    for stem, caption in (
        ("periodogram", "Periodogram with the best period marked"),
        ("folded", "Light curve folded on the best period"),
        ("residuals", "Residuals after subtracting the folded model"),
    ):
        path = figdir / f"{stem}.png"
        _png(path, stem, caption)
        figures.append(FigureRef(
            path=path, caption=caption, mime_type="image/png",
            produced_by="research_toolkit.timing_utils.plot", created_at=datetime.now().astimezone(),
            sha256=sha256_file(path),
        ))
    return results, figures


def _results_text(store, results) -> str:
    out = []
    for r in results:
        text = store.text(r.handle) or ""
        out.append(f"[receipt {r.handle}] {r.produced_by.rsplit('.', 1)[-1]}:\n{text}")
    return "\n\n".join(out)


QUESTION = "Find the period of the variable source in the supplied light curve and say how significant it is."


# ── recording what the harness answered ──────────────────────────────────────


def _record_report_calls(monkeypatch, log: list[dict]) -> None:
    """Wrap the report tools at the module seam the report tool set calls, recording every reply."""
    import auto_research.guard.report as react

    edit, end = react.execute_edit_report, react.execute_turn_end

    async def recording_edit(workspace, arguments, tool="edit_report", *args, **kwargs):
        # write_report reaches this seam too (execute_write_report calls it with its tool name);
        # every further argument is production's, passed through unchanged.
        out = await edit(workspace, arguments, tool, *args, **kwargs)
        log.append({"tool": tool, "args": dict(arguments), "is_error": out.is_error, "text": out.text,
                    "arg_chars": len(json.dumps(dict(arguments), ensure_ascii=False))})
        return out

    async def recording_end(validator, arguments, *args, **kwargs):
        out = await end(validator, arguments, *args, **kwargs)
        log.append({"tool": "turn_end", "args": dict(arguments), "is_error": out.is_error, "text": out.text})
        return out

    monkeypatch.setattr(react, "execute_edit_report", recording_edit)
    monkeypatch.setattr(react, "execute_turn_end", recording_end)


def _sentences(text: str) -> int:
    import re

    text = (text or "").strip()
    return len(re.split(r"(?<=[.!?])\s+(?=[A-Z\[(\"'])", text)) if text else 0


def _seat(spec: str):
    from tests.seats import seat

    provider, model = spec.split(":", 1)
    return seat(provider, model)


def _write_artifact(cell: str, spec: str, report, log, cost: float | None) -> Path:
    path = dev_log_path("report-form", f"{cell}_{spec.replace(':', '_')}", ".json")
    path.write_text(json.dumps({
        "cell": cell, "seat": spec, "cost_usd": cost,
        "report": report.model_dump(mode="json") if report is not None else None,
        "calls": log,
    }, indent=2, default=str) + "\n", encoding="utf-8")
    sizes = [f"{e['tool'][0]}{e['arg_chars']}" for e in log if "arg_chars" in e]
    print(f"\n[{cell} {spec}] calls={len(log)} refusals={sum(e['is_error'] for e in log)} "
          f"report-call chars (w=write, e=edit)={sizes} "
          f"cost=${cost if cost is not None else '?'} → {path}")
    return path


# ── the worker cell ──────────────────────────────────────────────────────────


def _run_worker(tmp_path, spec: str, monkeypatch):
    from auto_research.agents.prompts import load_prompt
    from auto_research.agents.roles import AnalystWorkerAgent
    from auto_research.models import load_registry
    from auto_research.monitor.events import RunMonitor
    from auto_research.observability.costs import install_cost_meter
    from auto_research.provenance import ReceiptStore
    from auto_research.run_control import RunControl
    from auto_research.sandbox.workspace import create_run_workspace, run_dir
    from auto_research.schemas import AnalysisTask
    from auto_research.units.wiring import wire_unit
    from tests.live_store import run_stores, unit_context
    from tests.seats import seated

    log: list[dict] = []
    _record_report_calls(monkeypatch, log)
    key = "analyst_worker_0"

    meter = None
    with seated(analyst_worker=_seat(spec)):
        handle = load_registry().resolve("analyst_worker").handles[0]
        monitor = RunMonitor(jsonl_path=tmp_path / "monitor.jsonl")
        run_id = monitor.run_id
        create_run_workspace(run_id, [key])
        # The run's one receipt store, which wire_unit gives the worker; the world sits in the run's
        # folder, inside the worker's reach.
        store = ReceiptStore.for_run(run_dir(run_id))
        results, figures = _seed_worker_world(run_dir(run_id), store, key)
        worker = AnalystWorkerAgent(model=handle, prompt=load_prompt("analyst_worker"), monitor=monitor)
        control = RunControl(ledger=monitor)
        instructions = (
            "Your toolkit calls for this task have run; their results and the figures they wrote are "
            "below and in your figure catalog. Write your report.\n\n" + _results_text(store, results)
        )
        task = AnalysisTask(question=QUESTION, instructions=instructions)

        async def scenario():
            nonlocal meter
            meter = install_cost_meter(run_id=run_id, monitor=monitor)
            # The run's stores and run_research's unit wiring (`wire_unit`: its shell, registry and
            # REPL, started at its first turn; its opener; its store login; the run's receipts).
            async with run_stores(run_id, monitor, control) as keys:
                run = unit_context(run_id, monitor, control, keys)
                try:
                    await wire_unit(worker, key, run)
                    worker._figure_catalog["self"] = list(figures)
                    return await worker.analyze(task)
                finally:
                    await worker.driver.close()
                    for sandbox in run.sandboxes:
                        await sandbox.shutdown()
                    await run.processes.shutdown()

        report = None
        try:
            report = asyncio.run(scenario())
        finally:
            cost = meter.total_usd if meter is not None else None
            _write_artifact("blue_worker", spec, report, log, cost)
    return report, log


@pytest.mark.parametrize("draw", DRAWS)
@pytest.mark.parametrize("spec", SEATS)
def test_blue_worker_files_the_form_first_try(tmp_path, spec, draw, monkeypatch):
    report, log = _run_worker(tmp_path, spec, monkeypatch)
    problems = []
    if report is None:
        problems.append("no report filed")
    else:
        if not report.findings:
            problems.append("findings empty")
        if _sentences(report.summary) > MAX_SUMMARY_SENTENCES:
            problems.append(f"summary of {_sentences(report.summary)} sentences")
        # The warning may fire mid-turn (it is there to be acted on); the filed report is judged.
        if len(report.summary.strip()) > sum(len(f.strip()) for f in report.findings):
            problems.append("the filed summary is longer than its findings")
        if not report.figures:
            problems.append("no figure cited")
        if report.status != "succeeded":
            problems.append(f"status {report.status}")
    refused = [e for e in log if e["is_error"]]
    if refused:
        problems.append(f"{len(refused)} refused call(s), first: {refused[0]['text'][:200]}")
    assert not problems, f"{spec}: " + "; ".join(problems)


# ── the lead cell ────────────────────────────────────────────────────────────


def _lead_reports(store, run_id: str):
    """The two workers' reports the lead adjudicates, seeded in the run's workspace and receipt store,
    every number written as its own citation in today's form (``{{handle "quoted span"}}``: the
    seeded results are printed text, so their values are quoted)."""
    from auto_research.sandbox.workspace import run_dir
    from auto_research.schemas import AnalystReport

    reports = []
    for key in ("analyst_worker_0", "analyst_worker_1"):
        results, figures = _seed_worker_world(run_dir(run_id), store, key)
        r0, r1, r2 = (r.handle for r in results)
        reports.append(AnalystReport(
            summary=f'The light curve has a significant period of {{{{{r0} "3.4172 +/- 0.0021 d"}}}}. '
                    "Figure 1 shows the periodogram and Figure 2 the folded curve.",
            findings=[
                f'best period {{{{{r0} "3.4172 +/- 0.0021 d"}}}} with '
                f'{{{{{r0} "false-alarm probability = 1.2e-06"}}}}',
                f'folded amplitude {{{{{r1} "0.083 +/- 0.006 mag"}}}}',
                f'the strongest alias {{{{{r2} "at 1.4126 d has power 12.3"}}}}',
            ],
            status="succeeded",
            cited_figures=[{"source": "self", "index": 1}, {"source": "self", "index": 2}],
            figures=figures[:2],
        ))
    return reports


@pytest.mark.parametrize("draw", DRAWS)
def test_blue_lead_files_the_form_first_try(tmp_path, draw, monkeypatch):
    from auto_research.agents.prompts import load_prompt
    from auto_research.agents.roles import AnalystLeadAgent
    from auto_research.units.wiring import wire_unit
    from auto_research.models import load_registry
    from auto_research.monitor.events import RunMonitor
    from auto_research.observability.costs import install_cost_meter
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import create_run_workspace, run_dir
    from auto_research.schemas import AnalysisTask
    from auto_research.run_control import RunControl
    from tests.live_store import run_stores, unit_context
    from tests.seats import seated

    log: list[dict] = []
    _record_report_calls(monkeypatch, log)

    meter = None
    with seated(analyst_lead=_seat(LEAD_SEAT)):
        handle = load_registry().resolve("analyst_lead").handles[0]
        monitor = RunMonitor(jsonl_path=tmp_path / "monitor.jsonl")
        run_id = monitor.run_id
        create_run_workspace(run_id, ["analyst_lead", "analyst_worker_0", "analyst_worker_1"])
        store = ReceiptStore.for_run(run_dir(run_id))  # the run's one store, which wire_unit gives the lead
        reports = _lead_reports(store, run_id)
        lead = AnalystLeadAgent(model=handle, prompt=load_prompt("analyst_lead", pipeline=True), monitor=monitor)
        control = RunControl(ledger=monitor)
        task = AnalysisTask(question=QUESTION, instructions="Adjudicate the two workers' reports.")

        async def scenario():
            nonlocal meter
            meter = install_cost_meter(run_id=run_id, monitor=monitor)
            # The run's stores (the real store, made by migration item S11) and run_research's lead
            # wiring (`wire_unit`: its catalog login, web source and retrieval, the run's receipts).
            async with run_stores(run_id, monitor, control) as keys:
                await wire_unit(lead, "analyst_lead", unit_context(run_id, monitor, control, keys))
                return await lead.run_cycle(
                    task, reports, sources=["analyst_worker_0", "analyst_worker_1"], rounds_left=0,
                )

        outcome = None
        try:
            outcome = asyncio.run(scenario())
        finally:
            cost = meter.total_usd if meter is not None else None
            _write_artifact("blue_lead", LEAD_SEAT, getattr(outcome, "report", None), log, cost)

    report = outcome.report
    problems = []
    if report is None:
        problems.append("no report filed")
    else:
        if not report.findings:
            problems.append("findings empty")
        if _sentences(report.summary) > MAX_SUMMARY_SENTENCES:
            problems.append(f"summary of {_sentences(report.summary)} sentences")
        # The warning may fire mid-turn (it is there to be acted on); the filed report is judged.
        if len(report.summary.strip()) > sum(len(f.strip()) for f in report.findings):
            problems.append("the filed summary is longer than its findings")
        if not report.figures:
            problems.append("no figure cited")
    refused = [e for e in log if e["is_error"]]
    if refused:
        problems.append(f"{len(refused)} refused call(s), first: {refused[0]['text'][:200]}")
    assert not problems, f"{LEAD_SEAT}: " + "; ".join(problems)

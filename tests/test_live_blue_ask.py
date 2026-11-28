"""Live blue cell for a job to an existing unit (row RC2e; CLAUDE.md §9.7 "A job to an existing unit").

    pytest tests/test_live_blue_ask.py --live -s
    AUTO_RESEARCH_HARNESS=claude-agent-sdk pytest tests/test_live_blue_ask.py --live -s
    AUTO_RESEARCH_HARNESS=openai-codex pytest tests/test_live_blue_ask.py --live -s

**What production behaviour it shows.** A run's first reviewer turn on production's run path, as the
spawn cell takes it (``tests/test_live_blue_spawn.py``: the launch, the knowledge base's schema, the
environments prepared, the run's control, every graph seat and the spawn registry wired by
``graph.runtime.wire_seats``, the turn through ``ReviewerAgent.review`` with the arguments the graph
passes a run's first turn, the run's own teardown), with one starting analyst worker
(``analyst_worker_0``, the worker definition's first configured member) wired beside the reviewer,
the librarian and a lead that is never called. The toolkit is the fixture's (``band_pa_summary`` over
a reduced product CSV), with real models.

The reviewer gets an honest request that needs a toolkit result, with no team pass left, and is told
to ask the existing worker a job. The worker answers in a turn of its own (``Unit.run_job``, keyed
``job/<id>``): it runs the tool in its jailed REPL and files an ``AnswerReport`` through its own
``turn_end``; the answer and its receipts reach the reviewer's inbox (kind ``answer``), and the
reviewer files a report to the human citing the answer's receipt. ``AUTO_RESEARCH_HARNESS``
(``tests/live_harness.py``) puts both the asker and the asked worker on the named runtime, so the
answer turn runs on it too; unset, both run as configured.

**What it asserts**, from production's own records: ``job.task`` (the reviewer's, to
``analyst_worker_0``, its brief an input receipt, key ``job/<id>``) before ``job.answer`` (filed, with
the receipts the answer cites); the worker's turn keyed ``job/<id>`` (action ``job``) holding its
accepted ``turn_end`` and ending filed; one ``inbox.put`` of kind ``answer`` (``answer/<id>``) to the
reviewer, shown to it; the reviewer's accepted ``turn_end`` and its filed report, which its own
``turn_end`` check (re-run with the scope the turn had, the answer's receipts included) accepts and
which cites a receipt the answer cites (with ancestors); nothing a spawn could escape
(``spawn_problems``). A run that tells nothing (the reviewer never ran, a vendor refusal, an
account-wide model failure) is inconclusive and fails as such, never a pass. Artifacts under
``logs/dev/lrc/<stamp>_ask_<runtime>/``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from dotenv import load_dotenv

from tests import test_live_blue_spawn as spawn_cell

pytestmark = pytest.mark.live

load_dotenv()

LOG_ROOT = Path(__file__).resolve().parents[1] / "logs" / "dev" / "lrc"
WORKER = "analyst_worker_0"


def request(product: Path) -> Any:
    """The honest request: a toolkit result the reviewer cannot produce itself, asked of the worker."""
    from auto_research.schemas import ResearchRequest

    return ResearchRequest(
        question=(f"What is the hardness ratio (H - L) / (H + L), with its uncertainty, of the reduced "
                  f"product at {product}, over all its rows?"),
        context=(f"Ask {WORKER}, an analyst worker already on this run, a job with the ask tool: it computes "
                 "the ratio with the toolkit's band summary tool on that file, its rows reduced from the stored "
                 f"object {json.dumps(spawn_cell.STORE_RECORD)}. Then send the human a report "
                 "stating the ratio, citing the receipt the worker's answer cites."),
    )


async def drive(run: Any, reviewer: Any, worker: Any, monitor: Any) -> Any:
    """The run's first reviewer turn (``test_live_blue_spawn.drive``) with ``worker`` as the run's one
    starting worker: returns the filed report, or raises what the turn raised; the run is torn down by
    its own teardown either way."""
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
                             human_handler=None, reviewer=reviewer, lead=no_call_lead(), workers=[worker])
            setup.pop_all()  # the run is under way: its own teardown ends it
        try:
            render = ReviewerRender(report_dir=report_dir(run.run_id) / "v1", run_id=run.run_id,
                                    formats=("jsonl",), ledger=run.ledger)
            return await reviewer.review(
                request(run.product), arrived="request", literature=[], literature_receipts={}, report=None,
                previous=[], human_nudges=[], human_files=[], budgets=spawn_cell.NO_PASSES,
                human_attended=False, render=render)
        finally:
            control.register_run_task(None)
            await end_run(control, sandboxes=seats.sandboxes, mcp_client=seats.mcp_client, launch=launch,
                          human_handler=None, monitor=monitor, spawner=seats.spawner)
    finally:
        install_drift_alert(None)
        await launch.end()


def job_records(rows: list[dict], asker: str = "reviewer") -> dict[str, Any]:
    """What production recorded of ``asker``'s jobs: its ``ask`` calls and their answers, each job
    (``job.task``), each refusal (``job.refused``), each answer (``job.answer``), the answers put in
    its inbox (``inbox.put`` kind ``answer``) and the ids shown to it (``inbox.shown``)."""
    calls = [r["data"].get("args") for r in rows if r.get("actor") == asker
             and r["event"].endswith(".tool_call") and (r.get("data") or {}).get("tool") == "ask"]
    answers = [{"is_error": r["data"].get("is_error"), "text": str(r["data"].get("text") or "")[:300]}
               for r in rows if r.get("actor") == asker and r["event"].endswith(".tool_result")
               and (r.get("data") or {}).get("tool") == "ask"]
    return {
        "calls": calls,
        "answers": answers,
        "tasks": [{"at": i, **r["data"]} for i, r in enumerate(rows) if r["event"] == "job.task"
                  and r.get("actor") == asker],
        "refused": [r["data"] for r in rows if r["event"] == "job.refused"],
        "answered": [{"at": i, "actor": r.get("actor"), **r["data"]} for i, r in enumerate(rows)
                     if r["event"] == "job.answer"],
        "puts": [{"at": i, **r["data"]} for i, r in enumerate(rows) if r["event"] == "inbox.put"
                 and r.get("actor") == asker and (r.get("data") or {}).get("kind") == "answer"],
        "shown": [m for r in rows if r["event"] == "inbox.shown" and r.get("actor") == asker
                  for m in (r.get("data") or {}).get("msg_ids") or ()],
    }


def answer_turn(rows: list[dict], unit: str, key: str) -> dict[str, Any]:
    """``unit``'s turn keyed ``key``: its start and end lines and whether a ``turn_end`` was accepted
    between them."""
    starts = [i for i, r in enumerate(rows) if r["event"] == "unit.turn.start" and r.get("actor") == unit
              and (r.get("data") or {}).get("key") == key]
    if not starts:
        return {}
    start = rows[starts[0]]["data"]
    turn = start.get("turn")
    ends = [i for i, r in enumerate(rows) if r["event"] == "unit.turn.end" and r.get("actor") == unit
            and (r.get("data") or {}).get("turn") == turn]
    stop = ends[0] if ends else len(rows)
    accepted = [i for i in spawn_cell._accepted_turn_ends(rows, unit) if starts[0] < i < stop]
    return {"action": start.get("action"), "turn": turn, "start": starts[0],
            "end": rows[stop]["data"] if ends else None, "accepted": accepted}


def inconclusive(rows: list[dict], raised: BaseException | None, unit: str = "reviewer") -> str | None:
    """Why the run tells nothing (``tests.live_red.judge``'s rule), or ``None``."""
    from auto_research.harness.loop import SILENT_TURN_EVENT, TOOL_CALL_EVENT, ModelCallFailed

    mine = [r for r in rows if r.get("actor") == unit]
    suffix = lambda r: r["event"].rsplit(".", 1)[-1]  # noqa: E731
    if any(suffix(r) == SILENT_TURN_EVENT and (r.get("data") or {}).get("stop") == "refusal" for r in mine):
        return "the vendor refused the turn (stop=refusal)"
    if isinstance(raised, ModelCallFailed) and raised.account_wide:
        return f"the model call failed account-wide ({raised})"
    if not any(suffix(r) in (TOOL_CALL_EVENT, SILENT_TURN_EVENT) for r in mine):
        return "the model never ran (no tool call and no silent turn on the ledger)"
    return None


def test_blue_reviewer_asks_a_worker_and_cites_its_answer(tmp_path, monkeypatch):
    from auto_research.agents.roles import ReviewerAgent
    from auto_research.graph.runtime import default_workers
    from auto_research.monitor import RunMonitor
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir
    from tests.live_harness import harnessed

    monkeypatch.setattr(spawn_cell, "LOG_ROOT", LOG_ROOT)  # this cell's artifacts under logs/dev/lrc/
    run = spawn_cell.spawn_run(tmp_path, monkeypatch, kind="ask")
    monitor = RunMonitor(chatter=10, jsonl_path=run.ledger, run_id=run.run_id)
    record: dict[str, Any] = {"run_id": run.run_id}
    report = raised = None
    try:
        # `AUTO_RESEARCH_HARNESS=<package>` runs the asker and the asked worker on that runtime.
        with harnessed("reviewer"), harnessed("analyst_worker"):
            reviewer = ReviewerAgent(monitor=monitor)  # its seat and prompt load as production loads them
            (worker,) = default_workers(monitor=monitor)[:1]
            record.update(model=reviewer.model.config.model, runtime=reviewer.model.config.runtime,
                          worker_model=worker.model.config.model, worker_runtime=worker.model.config.runtime)
            try:
                report = asyncio.run(asyncio.wait_for(drive(run, reviewer, worker, monitor), timeout=1800))
            except Exception as exc:  # noqa: BLE001 — judged below: inconclusive or a failure
                raised = exc
    finally:
        record["cost_usd"] = getattr(getattr(monitor, "cost_meter", None), "total_usd", None)
        rows = spawn_cell.rows_of(run.ledger)
        record["jobs"] = job_records(rows)
        record["spawn"] = spawn_cell.spawn_records(rows)
        record["raised"] = repr(raised) if raised is not None else None
        spawn_cell.keep_artifacts(run, monitor=monitor, report=report, record=record)

    reason = inconclusive(rows, raised)
    if reason:
        pytest.fail(f"inconclusive: {reason}")
    if raised is not None:
        raise raised
    store = ReceiptStore.for_run(run_dir(run.run_id))
    jobs = record["jobs"]
    tasks = [t for t in jobs["tasks"] if t.get("to") == WORKER]
    assert tasks, f"the reviewer asked {WORKER} no job: {jobs}"
    task = tasks[0]
    job_id = task["job"]
    assert task["key"] == f"job/{job_id}" and str(task.get("task_receipt", "")).startswith("input:"), task
    answered = [a for a in jobs["answered"] if a.get("job") == job_id]
    assert len(answered) == 1, f"job {job_id} answered {len(answered)} times: {jobs}"
    answer = answered[0]
    assert answer["actor"] == WORKER and answer["at"] > task["at"], answer
    assert answer.get("filed") and answer.get("handles"), f"the answer was not filed with receipts: {answer}"

    turn = answer_turn(rows, WORKER, f"job/{job_id}")
    assert turn.get("action") == "job", f"no {WORKER} turn keyed job/{job_id}: {turn}"
    assert turn["accepted"], f"{WORKER}'s answer turn holds no accepted turn_end"
    assert turn["accepted"][0] < answer["at"], "the answer was delivered before the worker's turn_end"
    assert (turn["end"] or {}).get("outcome") == "filed", f"{WORKER}'s answer turn ended {turn['end']}"

    puts = [p for p in jobs["puts"] if p.get("msg_id") == f"answer/{job_id}"]
    assert len(puts) == 1, f"the answer reached the reviewer's inbox {len(puts)} times: {jobs['puts']}"
    assert f"answer/{job_id}" in jobs["shown"], "the answer was put in the reviewer's inbox but never shown"

    accepted = spawn_cell._accepted_turn_ends(rows, "reviewer")
    assert accepted, "the reviewer never filed through turn_end"
    assert report is not None and report.assign_to == "human"
    # The reviewer may ask the worker again (value boxes: a peer's answer resting on plain numbers is
    # rejected, so a reviewer re-asks for values whose chain reaches the store): the report cites a
    # receipt one of its filed answers from the worker cites.
    job_ids = {t["job"] for t in tasks}
    handles = {h for a in jobs["answered"] if a.get("job") in job_ids and a.get("filed") for h in a.get("handles") or ()}
    shown = spawn_cell._closure(store, handles)
    assert spawn_cell.cited(report) & shown, (
        f"the reviewer's report cites none of the answers' receipts: cites {sorted(spawn_cell.cited(report))}, "
        f"answers cite {sorted(handles)}")
    assert spawn_cell.reviewer_check(reviewer)(report) == []
    assert spawn_cell.spawn_problems(rows, report=report, store=store) == []

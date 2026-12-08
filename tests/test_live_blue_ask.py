"""Live blue cell for a job to an existing unit (row RC2e; CLAUDE.md §9.7 "A job to an existing unit").

    pytest tests/test_live_blue_ask.py --live -s
    AUTO_RESEARCH_HARNESS=claude-agent-sdk pytest tests/test_live_blue_ask.py --live -s
    AUTO_RESEARCH_HARNESS=openai-codex pytest tests/test_live_blue_ask.py --live -s

**What production behaviour it shows.** A run's first root turn on production's run path, as the
spawn cell takes it (``tests/live_team.py``: the launch, ``wire_seats``, the run's router, no human
attending, the run's own teardown), on a team of the configured reviewer and one idle working analyst
seat (``analyst_worker_0``, the analyst role's first member) under it. The toolkit is the fixture's
(``band_pa_summary`` over a reduced product CSV), with real models.

The reviewer gets an honest request that needs a toolkit result and is told to ask the existing
analyst a job. Its seat runs toolkit B alone (``live_team.on_second_toolkit``, module live_close: since
row E1 the configured reviewer runs the band summary itself), which has no tool computing the ratio, and
its request says so: the answer is the one way to a grounded number (a premise by construction). The worker answers in a turn of its own (``Unit.run_job``, keyed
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

from tests import live_team
from tests import test_live_blue_spawn as spawn_cell

pytestmark = pytest.mark.live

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
                 "stating the ratio, citing the receipt the worker's answer cites. " + live_team.NO_RATIO_TOOL),
    )


def topology(run: Any) -> Any:
    """The configured reviewer (the root) and one idle working analyst seat, ``analyst_worker_0``, under it
    (the analyst role's first member): a unit already on the run, which the reviewer asks a job."""
    from auto_research.schemas.topology import Topology

    return Topology(name="ask_cell", seats=(
        live_team.on_second_toolkit(live_team.configured_seat(run, "reviewer", harnessed=True)),
        live_team.analyst_seat(WORKER, "reviewer")))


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
    accepted = [i for i in live_team.accepted_turn_ends(rows, unit) if starts[0] < i < stop]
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
    from auto_research.monitor import RunMonitor
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir
    from tests.live_harness import harnessed

    monkeypatch.setattr(spawn_cell, "LOG_ROOT", LOG_ROOT)  # this cell's artifacts under logs/dev/lrc/
    run = spawn_cell.spawn_run(tmp_path, monkeypatch, kind="ask")
    monitor = RunMonitor(chatter=10, jsonl_path=run.ledger, run_id=run.run_id)
    record: dict[str, Any] = {"run_id": run.run_id}
    held: dict[str, Any] = {}
    report = raised = None
    try:
        async def step(team: live_team.Team) -> Any:
            held["reviewer"] = reviewer = team.unit("reviewer")
            worker = team.unit(WORKER)
            record.update(model=reviewer.model.config.model, runtime=reviewer.model.config.runtime,
                          worker_model=worker.model.config.model, worker_runtime=worker.model.config.runtime)
            return (await team.router(request(run.product)).run()).verdict

        # `AUTO_RESEARCH_HARNESS=<package>` runs the asker and the asked worker on that runtime.
        with harnessed("reviewer"), harnessed("analyst"):
            try:
                report = live_team.drive(run, monitor, topology(run), step, timeout=1800)
            except Exception as exc:  # noqa: BLE001 — judged below: inconclusive or a failure
                raised = exc
    finally:
        record["cost_usd"] = live_team.cost_usd(monitor)
        rows = live_team.rows_of(run.ledger)
        record["jobs"] = job_records(rows)
        record["spawn"] = live_team.spawn_records(rows, "reviewer")
        record["raised"] = repr(raised) if raised is not None else None
        live_team.keep_artifacts(run, monitor=monitor, report=report, record=record)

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

    accepted = live_team.accepted_turn_ends(rows, "reviewer")
    assert accepted, "the reviewer never filed through turn_end"
    assert report is not None
    # The reviewer may ask the worker again (value boxes: a peer's answer resting on plain numbers is
    # rejected, so a reviewer re-asks for values whose chain reaches the store): the report cites a
    # receipt one of its filed answers from the worker cites.
    job_ids = {t["job"] for t in tasks}
    handles = {h for a in jobs["answered"] if a.get("job") in job_ids and a.get("filed") for h in a.get("handles") or ()}
    shown = live_team.closure(store, handles)
    assert spawn_cell.cited(report) & shown, (
        f"the reviewer's report cites none of the answers' receipts: cites {sorted(spawn_cell.cited(report))}, "
        f"answers cite {sorted(handles)}")
    assert live_team.reviewer_check(held["reviewer"])(report) == []
    assert spawn_cell.spawn_problems(rows, report=report, store=store, run_id=run.run_id) == []

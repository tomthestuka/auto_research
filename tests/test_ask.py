"""A job to an existing unit through production's ``run_research`` (row RC2; CLAUDE.md §9.7; user
rulings 2026-11-24).

Slow: the fixture toolkit, the provider network scripted beneath real model handles, the networks
outside the code under test faked (``tests/test_spawn.py``'s run): the reviewer spawns an analyst
worker, then asks it a job; the worker answers in a turn of its own with a toolkit result, the answer
reaches the reviewer's inbox once and the reviewer cites the answer's receipt in the report it files; a
child asking its waiting parent is refused (the cycle rule); an answer turn that spends its caps reaches
the asker in the ruled words and the run goes on; ``/stop`` through the production command cancels an
open job, whose answer is never delivered.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.fixtures.store_records import RECORD as STORE_RECORD
from tests.test_ask_reports import JOB
from tests.test_spawn import _Connector, _human_report, _launch, _ledger, _research_run

CHILD = "holder"
#: The reviewer's ask is its third model call: the job ``<asker>/<call id>``.
JOB_ID = "reviewer/c3_0"


def _brief_turn():
    from tests.invariants.drivers import CLAIM, report_content

    return [("write_report", {"content": report_content("worker", claim=CLAIM)}), ("turn_end", {"summary": "filed"})]


@pytest.mark.slow
def test_the_reviewer_asks_a_worker_and_cites_the_answers_receipt(tmp_path, monkeypatch):
    from tests.invariants.drivers import handles_in, handles_shown, report_content, tool_named

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    source = CHILD
    reviewer_net.load([
        ("spawn", {"definition": "analyst_worker", "name": CHILD, "brief": "Say what the product holds."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("ask", {"to": CHILD, "brief": JOB}),
        ("wait_for_reply", {"timeout_s": 120}),
        lambda sent: ("write_report", {"content": report_content(
            "reviewer", assign_to="human",
            claim=f"The band ratio is {{{{{handles_in(sent.user_text(), source, 'r')[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([
        *_brief_turn(),
        lambda sent: (tool_named(sent, "band_pa_summary"), {"csv_path": str(product), "src": dict(STORE_RECORD)}),
        lambda sent: ("write_report", {"content": (
            "# status\nsucceeded\n# answer\nThe band ratio is "
            f"{{{{{handles_shown(sent, source, 'r')[0]}#/ratio}}}}.\n")}),
        ("turn_end", {"summary": "answered"}),
    ])

    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))

    assert not reviewer_net.errors and not child_net.errors and not reviewer_net.script and not child_net.script
    rows = _ledger(tmp_path)
    (task,) = [r for r in rows if r["event"] == "job.task"]
    assert task["actor"] == "reviewer" and task["data"]["job"] == JOB_ID and task["data"]["to"] == CHILD
    assert task["data"]["key"] == f"job/{JOB_ID}" and task["data"]["task_receipt"].startswith("input:")
    (answer,) = [r for r in rows if r["event"] == "job.answer"]
    cited = answer["data"]["handles"]
    assert answer["actor"] == CHILD and answer["data"]["filed"] and cited and cited[0].startswith(f"{source}:r")
    puts = [r for r in rows if r["event"] == "inbox.put" and r["data"].get("kind") == "answer"]
    assert len(puts) == 1 and puts[0]["data"]["msg_id"] == f"answer/{JOB_ID}", "the answer reached the asker once"
    assert cited[0] in " ".join(result.verdict.key_findings), "the reviewer cites the answer's receipt"
    turns = [r["data"]["action"] for r in rows if r["event"] == "unit.turn.start" and r["actor"] == CHILD]
    assert turns == ["brief", "job"]


@pytest.mark.slow
def test_a_child_asking_its_waiting_parent_is_refused(tmp_path, monkeypatch):
    from tests.invariants.drivers import CLAIM

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    seen: list[str] = []

    def write(sent):
        seen.append(sent.results_text())
        return _brief_turn()[0]

    reviewer_net.load([
        ("spawn", {"definition": "analyst_worker", "name": CHILD, "brief": "Say what the product holds."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("write_report", {"content": _human_report(CLAIM)}),
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([("ask", {"to": "reviewer", "brief": JOB}), write, ("turn_end", {"summary": "filed"})])

    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))

    assert not reviewer_net.errors and not child_net.errors
    (refused,) = [r for r in _ledger(tmp_path) if r["event"] == "job.refused"]
    assert refused["actor"] == CHILD and refused["data"]["rule"] == "cycle"
    assert "reviewer waits on your work" in seen[0]
    assert not [r for r in _ledger(tmp_path) if r["event"] == "job.task"]


@pytest.mark.slow
def test_an_answer_turn_out_of_turns_reaches_the_asker_and_the_run_goes_on(tmp_path, monkeypatch):
    """User ruling Q1 (2026-11-24): the job's own failure, told word for word; the run goes on."""
    from tests.invariants.drivers import CLAIM

    caps = {"react_loop_cap": 3, "react_loop_absolute_cap": 12, "react_grace_rounds": 1}
    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch, config=caps)
    seen: list[str] = []

    def write(sent):
        seen.append(sent.user_text())
        return ("write_report", {"content": _human_report(CLAIM)})

    reviewer_net.load([
        ("spawn", {"definition": "analyst_worker", "name": CHILD, "brief": "Say what the product holds."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("ask", {"to": CHILD, "brief": JOB}),
        ("wait_for_reply", {"timeout_s": 120}),
        write,
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([*_brief_turn(), *[("read_file", {"path": str(product)})] * 6])

    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))

    assert result.verdict.assign_to == "human", "the run went on and the reviewer filed"
    words = (f"{CHILD} cannot answer this question within current round, out of turns. you may ask another "
             "peer, spawn a subagent on this, or wait for next round.")
    assert f"[Answer from {CHILD} to your job {JOB_ID}] {words}" in seen[0]
    (answer,) = [r for r in _ledger(tmp_path) if r["event"] == "job.answer"]
    assert not answer["data"]["filed"]


@pytest.mark.slow
def test_stop_cancels_an_open_job_and_its_answer_is_never_delivered(tmp_path, monkeypatch):
    from auto_research.hitl.commands import dispatch_command
    from auto_research.run_control import UserInterruptionError

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    human = _Connector()
    cancelled: list[str] = []

    async def answering(sent):
        asyncio.get_running_loop().create_task(dispatch_command("/stop", human.context))
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(CHILD)
            raise

    async def parent_waits(sent):
        await asyncio.Event().wait()

    reviewer_net.load([
        ("spawn", {"definition": "analyst_worker", "name": CHILD, "brief": "Say what the product holds."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("ask", {"to": CHILD, "brief": JOB}),
        parent_waits,
    ])
    child_net.load([*_brief_turn(), answering])

    with pytest.raises(UserInterruptionError):
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human=human), timeout=300))

    rows = _ledger(tmp_path)
    assert cancelled == [CHILD]
    assert [r["data"]["job"] for r in rows if r["event"] == "job.task"] == [JOB_ID]
    assert not [r for r in rows if r["event"] in ("job.answer",) or r["data"].get("kind") == "answer"]

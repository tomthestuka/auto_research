"""A job one unit asks another, and its answer (row RC2; CLAUDE.md §9.7, §9.8; user rulings 2026-11-24).

Quick, through production's entry points on a run wired as production wires it (the oracle's
``open_run``: ``wire_seats``, the run's spawn registry, real model handles over scripted provider
networks): the ``job`` and ``answer`` report classes (``orchestration.yaml`` ``report_jobs``); the job's
brief judged at the ask (``Spawner.ask``); the asked unit's answer turn (``Unit.run_job``), its result
report, counters and kept turn untouched; a busy unit answering after its turn; an answer turn that
spends its caps told to the asker in the ruled words; who may be asked, and the cycle rule.
"""

from __future__ import annotations

import asyncio
import re

import pytest

from auto_research.agents.report_jobs import ReportJobsError, class_jobs, resolve_classes
from tests.fixtures.toolkit import repo_report_jobs
from tests.invariants.drivers import OWN_LEG, SESSION_LEG, STORE_RECORD, handles_shown, open_run, tool_named

#: A job brief, as the ``ask`` tool's description lays it out.
JOB = "# question\nWhat band ratio does the product give?\n# wanted\nThe ratio, a number with its receipt.\n"
#: An answer that states nothing a number grounds.
ANSWER = "# status\nsucceeded\n# answer\nThe product holds two band rows.\n"


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=240))


def _ask(run, requester, to, brief=JOB, call="c9_0"):
    peers = run.router.directory(requester)
    return run.spawner.ask(requester, to, brief, call=call, peers=peers)


async def _answered(run, job_id):
    job = run.spawner.jobs[job_id]
    await asyncio.wait_for(asyncio.shield(job.task), timeout=120)
    return job


def _lines(run, event):
    return [r for r in run._ledger_events() if r["event"] == event]


# ── the classes are configuration ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("missing", ["job", "answer"])
def test_a_configuration_missing_the_job_or_answer_class_is_refused(missing):
    jobs = repo_report_jobs()
    with pytest.raises(ReportJobsError, match=f"report_jobs.{missing}: list the class's job names"):
        resolve_classes({"report_jobs": {k: v for k, v in jobs.items() if k != missing}})
    with pytest.raises(ReportJobsError, match="answer: the class always holds answer_rules"):
        resolve_classes({"report_jobs": {**jobs, "answer": ["report_written", "citations_resolve",
                                                           "citations_evidence"]}})
    assert [j.name for j in class_jobs("answer")] == ["parse", "resolve", "evidence", "evidence", "route"]
    assert [j.name for j in class_jobs("job")] == ["parse", "resolve", "resolve"]


# ── the job's brief, judged at the ask ─────────────────────────────────────────────────────────


def test_a_bad_job_brief_is_refused_at_the_ask_naming_its_block_and_line(tmp_path):
    async def go():
        async with open_run(tmp_path) as run:
            reviewer, lead = run.unit("reviewer"), run.unit("lead")
            bad_line = await _ask(run, reviewer, lead, JOB + "# start_from\n{\"store\": \"db\"}\n")
            empty = await _ask(run, reviewer, lead, "# question\nWhy?\n", call="c9_1")
            unknown = await _ask(run, reviewer, lead, JOB + "# start_from\n{\"handle\": \"nobody:r9\"}\n",
                                 call="c9_2")
            return bad_line, empty, unknown, _lines(run, "job.refused"), _lines(run, "job.task")

    bad_line, empty, unknown, refused, sent = _run(go())
    assert bad_line.is_error and "job · parse:" in bad_line.text and "# start_from line 1:" in bad_line.text
    assert empty.is_error and "# wanted is empty" in empty.text
    assert unknown.is_error and "job · resolve:" in unknown.text and "nobody:r9" in unknown.text
    assert [r["data"]["rule"] for r in refused] == ["brief"] * 3 and not sent, "nothing was sent"


def test_who_may_be_asked_and_an_ask_closing_a_cycle_of_waits_is_refused(tmp_path):
    """The wait graph counts an edge while its waiter is in a turn (review RC2 1): the reviewer, in its
    turn with the lead's answer open, cannot be asked back by the lead; once its turn ended (ruling Q2:
    its job stays open), it can, and it answers in a turn of its own."""
    from tests.invariants.drivers import QUESTION

    async def go():
        async with open_run(tmp_path) as run:
            reviewer, lead = run.unit("reviewer"), run.unit("lead")
            refusals = {to: await _ask(run, reviewer, to, call=f"c{k}") for k, to in
                        enumerate((reviewer, "human", "coder", "nobody"))}

            async def never(sent):
                await asyncio.Event().wait()

            release, back = asyncio.Event(), {}

            async def ask_back(sent):  # the reviewer is in its turn, its job to the lead open
                back["in_turn"] = await _ask(run, lead, reviewer, call="c8")
                await release.wait()
                return "write_report", {"content": "# assign_to\nhuman\n# accepted\ntrue\n# rationale\nr\n"
                                                   "# title\nt\n# abstract\na\n# sections\n## R\nr\n"
                                                   "# key_findings\n- r\n"}

            run.models["lead"].load([never])  # the lead's answer turn never returns
            turn = asyncio.create_task(run.turn("reviewer", [("ask", {"to": lead, "brief": JOB}), ask_back,
                                                             ("turn_end", {"summary": "filed"})]))
            while "in_turn" not in back:
                await asyncio.sleep(0.05)
            release.set()
            filed = await turn
            run.models["reviewer"].load([("write_report", {"content": ANSWER}), ("turn_end", {"summary": "answered"})])
            back["after"] = await _ask(run, lead, reviewer, call="c8")
            answered = await _answered(run, f"{lead}/c8")
            await run.spawner.close()  # /stop's first step: the open job is cancelled, nothing answered
            return refusals, filed, back, answered, run.spawner.jobs, run._ledger_events()

    refusals, filed, back, answered, jobs, rows = _run(go())
    assert all(r.is_error for r in refusals.values())
    assert "answer it yourself" in refusals[next(iter(refusals))].text
    assert 'message(to="human")' in refusals["human"].text and 'message(to="coder")' in refusals["coder"].text
    assert "not a unit you can ask" in refusals["nobody"].text
    (asked,) = [r for r in rows if r["event"] == "job.task" and r["actor"] == "reviewer"]
    assert back["in_turn"].is_error and "reviewer waits on your work" in back["in_turn"].text
    assert filed.filed and not back["after"].is_error and answered.status == "answered"
    assert jobs[asked["data"]["job"]].status == "stopped"


def test_an_ask_back_to_a_unit_waiting_on_its_message_resume_is_refused(tmp_path):
    """Review RC2 2: a unit whose message resumed another waits for that resume (its ``turn_end`` is held);
    the resumed unit asking it a job would close a cycle, and is refused."""
    async def go():
        async with open_run(tmp_path) as run:
            reviewer, lead = run.unit("reviewer"), run.unit("lead")
            assert (await run.turn("lead", run.file_script("lead"))).filed
            run.models["lead"].load([("ask", {"to": reviewer, "brief": JOB}), ("turn_end", {"summary": "read"})])
            filed = await run.turn("reviewer", [("message", {"to": lead, "text": "Which ratio did you settle on?"}),
                                                ("wait_for_reply", {"timeout_s": 60}),
                                                *run.file_script("reviewer")])
            return filed, run._ledger_events()

    filed, rows = _run(go())
    (refused,) = [r for r in rows if r["event"] == "job.refused"]
    assert refused["actor"] == "analyst_lead" and refused["data"]["rule"] == "cycle"
    assert filed.filed and not [r for r in rows if r["event"] == "job.task"]


# ── the answer turn ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("leg", [OWN_LEG, SESSION_LEG])
@pytest.mark.parametrize("role", ["reviewer", "librarian", "worker", "lead"])
def test_each_role_answers_a_job_in_a_turn_of_its_own_its_report_and_counters_untouched(role, leg, tmp_path):
    """On our own loop and on an agent runtime (the session leg: ``ask`` and the answer pass the door
    as every call does; the lead runs on our loop on both legs until step 6)."""
    async def go():
        async with open_run(tmp_path, leg=leg) as run:
            filed = await run.turn(role, run.file_script(role))
            seat = run._seat(role)
            before = {k: seat.__dict__.get(k) for k in ("_round", "_reviews", "_pass", "_last_report")}
            briefs, kept = dict(seat.filed_briefs), seat._kept_turn
            asker = "lead" if role == "reviewer" else "reviewer"
            run.models[role].load([("write_report", {"content": ANSWER}), ("turn_end", {"summary": "answered"})])
            asked = await _ask(run, run.unit(asker), run.unit(role))
            job = await _answered(run, f"{run.unit(asker)}/c9_0")
            after = {k: seat.__dict__.get(k) for k in before}
            return (filed, before, after, briefs, dict(seat.filed_briefs), kept, seat._kept_turn, asked, job,
                    run.control.peek_inbox(run.unit(asker)), run._ledger_events(),
                    len(getattr(seat.driver, "_sessions", {})))

    filed, before, after, briefs, briefs_after, kept, kept_after, asked, job, inbox, rows, sessions = _run(go())
    assert filed.filed and not asked.is_error and job.status == "answered"
    assert after == before and briefs_after == briefs, "the answer moves no counter, report or brief"
    assert kept_after is not kept and kept_after["turn_id"] != kept["turn_id"], "the filed answer is kept"
    (answer,) = [e for e in inbox if e.kind == "answer"]
    assert answer.msg_id == f"answer/{job.id}" and "status succeeded:" in answer.text
    # Stamped with the job it answers (row 6a N, user ruling 10): the job's receipt and version.
    assert f"filed its answer to job {job.id} (receipt {job.task_receipt}, version {job.sha256[:12]})" in answer.text
    (line,) = [r["data"] for r in rows if r["event"] == "job.answer"]
    assert line["answers"] == {"receipt": job.task_receipt, "sha256": job.sha256}
    assert answer.render().startswith(f"[Answer from {job.receiver} to your job {job.id}]")
    starts = [r for r in rows if r["event"] == "unit.turn.start" and r["data"].get("key") == job.key]
    assert len(starts) == 1 and starts[0]["data"]["action"] == "job"
    (line,) = [r for r in rows if r["event"] == "job.answer"]
    assert line["data"]["filed"] and line["actor"] == job.receiver
    if leg == SESSION_LEG and role != "lead":
        assert sessions == 1, "the earlier kept turn's session ended once the answer was kept (review RC2 9)"


def test_a_number_typed_in_an_answer_is_text(tmp_path):
    """Value boxes (user ruling 2026-11-28): a number typed outside a citation is text, so the answer
    files at its first turn_end."""
    async def go():
        async with open_run(tmp_path) as run:
            lead = run._seat("lead")
            run.models["lead"].load([
                ("write_report", {"content": "# status\nsucceeded\n# answer\nThe band ratio is 2.5.\n"}),
                ("turn_end", {"summary": "answered"}),
            ])
            report = await lead.run_job(JOB, sender=run.unit("reviewer"), job="reviewer/c1", key="job/reviewer/c1")
            return report, run.models["lead"].sent

    report, sent = _run(go())
    assert type(report).__name__ == "AnswerReport" and report.status == "succeeded"
    assert report.answer.strip() == "The band ratio is 2.5." and len(sent) == 2


def test_a_worker_answers_with_a_toolkit_result_and_the_asker_may_cite_it(tmp_path):
    """The answer wakes the asker's kept turn (ruling Q2: it ended its turn with the job open); shown the
    answer there, the asker may cite what it cites."""
    async def go():
        async with open_run(tmp_path) as run:
            source = run.source("worker")
            assert (await run.turn("reviewer", run.file_script("reviewer"))).filed
            reviewer = run._seat("reviewer")
            run.models["reviewer"].load([("turn_end", {"summary": "read"})])
            run.models["worker"].load([
                lambda sent: (tool_named(sent, "band_pa_summary"), {"csv_path": str(run.product), "src": dict(STORE_RECORD)}),
                lambda sent: ("write_report", {"content": (
                    "# status\nsucceeded\n# answer\nThe band ratio is "
                    f"{{{{{handles_shown(sent, source, 'r')[0]}#/ratio}}}}.\n")}),
                ("turn_end", {"summary": "answered"}),
            ])
            await _ask(run, run.unit("reviewer"), run.unit("worker"))
            job = await _answered(run, "reviewer/c9_0")
            for _ in range(600):  # the reviewer's kept turn, woken by the answer, reads it and ends
                if any(r["event"] == "channel.resume.end" and r["actor"] == "reviewer" for r in run._ledger_events()):
                    break
                await asyncio.sleep(0.1)
            shown = run.models["reviewer"].sent[-1].user_text()
            return job, list(reviewer._received), source, shown

    job, received, source, shown = _run(go())
    (handle,) = {h for h in received if h.startswith(f"{source}:r")}
    assert job.status == "answered" and handle in received
    assert f"[Answer from {job.receiver} to your job {job.id}]" in shown and "now in your citable scope" in shown


def test_a_busy_unit_answers_after_its_turn(tmp_path):
    """The seat's turn lock orders the turns: a job asked of a unit in a turn (its graph turn, the lead's
    cycle; then a first job's answer turn) starts once that turn ended, never beside it."""
    from tests.invariants.drivers import CLAIM, QUESTION, report_content

    async def go():
        async with open_run(tmp_path) as run:
            release, answering = asyncio.Event(), asyncio.Event()

            async def hold(sent):
                await release.wait()
                return "write_report", {"content": report_content("lead", claim=CLAIM)}

            async def hold_answer(sent):
                await answering.wait()
                return "write_report", {"content": ANSWER}

            run.models["lead"].load([hold, ("turn_end", {"summary": "filed"}), hold_answer,
                                     ("turn_end", {"summary": "answered"}),
                                     ("write_report", {"content": ANSWER}), ("turn_end", {"summary": "answered"})])
            cycle = asyncio.create_task(run._entry("lead", QUESTION, [], seat=0, nudges=(), human_files=())())
            await asyncio.sleep(0.5)
            await _ask(run, run.unit("reviewer"), run.unit("lead"))
            await asyncio.sleep(0.5)
            during_cycle = _job_starts(run)
            release.set()
            await cycle
            await asyncio.sleep(0.5)
            await _ask(run, run.unit("worker"), run.unit("lead"))
            await asyncio.sleep(0.5)
            during_answer = _job_starts(run)
            answering.set()
            first = await _answered(run, "reviewer/c9_0")
            second = await _answered(run, f"{run.unit('worker')}/c9_0")
            return during_cycle, during_answer, first, second, run._ledger_events()

    during_cycle, during_answer, first, second, rows = _run(go())
    assert not during_cycle, "the job waits for the lead's cycle"
    assert len(during_answer) == 1 and during_answer[0]["data"]["key"] == first.key, "and for the first answer"
    assert first.status == second.status == "answered"
    turns = [(r["event"], r["data"].get("action")) for r in rows
             if r["event"] in ("unit.turn.start", "unit.turn.end") and r["actor"] == "analyst_lead"]
    assert turns == [("unit.turn.start", "run_cycle"), ("unit.turn.end", "run_cycle"),
                     ("unit.turn.start", "job"), ("unit.turn.end", "job"),
                     ("unit.turn.start", "job"), ("unit.turn.end", "job")], turns


def _job_starts(run):
    return [r for r in run._ledger_events() if r["event"] == "unit.turn.start" and r["data"].get("action") == "job"]


def test_a_failed_answer_that_is_not_exhaustion_reaches_the_asker_as_a_failure(tmp_path):
    async def go():
        async with open_run(tmp_path) as run:
            run.models["lead"].load([RuntimeError("the provider dropped the connection")])
            await _ask(run, run.unit("reviewer"), run.unit("lead"))
            job = await _answered(run, "reviewer/c9_0")
            inbox = [e for e in run.control.peek_inbox(run.unit("reviewer")) if e.kind == "answer"]
            return job, inbox, run.control.fatal, run._ledger_events()

    job, inbox, fatal, rows = _run(go())
    assert job.status == "failed" and fatal is None
    (entry,) = inbox
    assert entry.text.startswith(f"analyst_lead ended without an answer to job {job.id} (receipt ")
    assert "(ModelCallFailed:" in entry.text
    assert "Weigh its answer as missing" in entry.text
    (line,) = [r for r in rows if r["event"] == "job.answer"]
    assert not line["data"]["filed"] and "ModelCallFailed" in line["data"]["error"]


def test_the_lead_answers_citing_a_workers_report_it_received(tmp_path):
    """Review RC2 5 (CLAUDE.md §7: view is global, citing is scoped): an answer turn's scope is the unit's,
    its own receipts and the inputs plus what the reports it received cite."""
    import re

    from tests.invariants.drivers import CLAIM

    async def run_it():
        async with open_run(tmp_path) as run:
            source = run.source("worker")
            ratio = lambda sent: f"The band ratio is {{{{{handles_shown(sent, source, 'r')[0]}#/ratio}}}}."
            worker = await run.turn("worker", [
                lambda sent: (tool_named(sent, "band_pa_summary"), {"csv_path": str(run.product), "src": dict(STORE_RECORD)}),
                *run.file_script("worker", claim=ratio)])
            assert (await run.turn("lead", run.file_script("lead", claim=CLAIM), handed=[worker])).filed
            (handle,) = set(re.findall(r"\{\{([^#}]+)#", " ".join(worker.report.findings)))
            run.models["lead"].load([
                ("write_report", {"content": f"# status\nsucceeded\n# answer\nThe workers' ratio is {{{{{handle}#/ratio}}}}.\n"}),
                ("turn_end", {"summary": "answered"})])
            await _ask(run, run.unit("reviewer"), run.unit("lead"))
            return await _answered(run, "reviewer/c9_0"), handle, run.models["lead"].sent

    job, handle, sent = _run(run_it())
    assert job.status == "answered", sent[-1].results_text()[-1500:]
    assert "answer · " not in sent[-1].results_text()


@pytest.mark.parametrize("leg, role", [(OWN_LEG, "lead"), (SESSION_LEG, "worker")])
def test_an_answer_turn_out_of_turns_is_the_jobs_failure_told_in_the_ruled_words(leg, role, tmp_path):
    """User ruling Q1 (2026-11-24): the job's own failure, the run goes on, the kept turn stands (on an
    agent runtime, its session too: the answer's own session closes, the kept one stays open)."""
    caps = {"react_loop_cap": 1, "react_loop_absolute_cap": 6, "react_grace_rounds": 1}

    async def go():
        async with open_run(tmp_path, config=caps, leg=leg) as run:
            filed = await run.turn(role, run.file_script(role))
            seat = run._seat(role)
            kept = seat._kept_turn
            sessions = set(getattr(seat.driver, "_sessions", {}))
            run.models[role].load([("read_file", {"path": str(run.product)})] * 6)
            await _ask(run, run.unit("reviewer"), run.unit(role))
            job = await _answered(run, "reviewer/c9_0")
            inbox = [e for e in run.control.peek_inbox(run.unit("reviewer")) if e.kind == "answer"]
            return (filed, kept, seat._kept_turn, job, inbox, run.control.fatal, run._ledger_events(), sessions,
                    set(getattr(seat.driver, "_sessions", {})), run.unit(role))

    filed, kept, kept_after, job, inbox, fatal, rows, sessions, sessions_after, unit = _run(go())
    assert filed.filed and job.status == "failed" and fatal is None, "the run goes on"
    assert kept_after is kept, "a failed answer leaves the kept turn as it was"
    assert sessions_after == sessions, "the kept turn's session is open as it was"
    (entry,) = inbox
    assert entry.text == (f"{unit} cannot answer this question within current round, out of turns. you may "
                          "ask another peer, spawn a subagent on this, or wait for next round.")
    (line,) = [r for r in rows if r["event"] == "job.answer"]
    assert not line["data"]["filed"] and "ReactBudgetExhausted" in line["data"]["error"]
    end = [r for r in rows if r["event"] == "unit.turn.end" and r["data"].get("action") == "job"]
    assert end and end[-1]["data"]["outcome"] == "exhausted"
    assert re.search(r"job reviewer/c9_0", entry.render())


def test_a_filed_answer_restored_from_the_ledger_is_the_kept_turn_a_text_resumes(tmp_path):
    """A resumed run (R2d) rebuilds the kept turn from the unit's lines: a filed answer is that turn,
    its source the answer's own workspace (the answer restored, locked); a text resumes it."""
    async def go():
        async with open_run(tmp_path) as run:
            lead = run._seat("lead")
            run.models["lead"].load([("write_report", {"content": ANSWER}), ("turn_end", {"summary": "answered"})])
            await _ask(run, run.unit("reviewer"), run.unit("lead"))
            await _answered(run, "reviewer/c9_0")
            lead.restore(run._ledger_events())  # the kept turn as the ledger leaves it: built at first use
            pending = dict(lead._kept_turn)
            resumed = await run.resume("lead", [("edit_report", {"old_string": "two", "new_string": "three"}),
                                                ("turn_end", {"summary": "read"})], sender="reviewer")
            source = lead._kept_turn["tools"]
            return pending, resumed, source

    pending, resumed, source = _run(go())
    assert "pending" in pending
    held = source.answer_workspace
    assert held.locked and held.written_report.answer == "The product holds two band rows."
    seen = [(r.name, r.is_error) for r in resumed.tool_results]
    assert seen == [("edit_report", True), ("turn_end", False)], "the answer stands as filed"


def test_a_follow_up_that_exhausts_a_kept_answer_is_the_jobs_failure_and_the_run_goes_on(tmp_path):
    """Review RC2 6 (ruling Q1's blast radius): a text resuming a starting unit's filed answer, whose
    resumed turn spends its caps, is that job's failure told to the sender in the ruled words; the run
    goes on (no D6 end)."""
    caps = {"react_loop_cap": 1, "react_loop_absolute_cap": 6, "react_grace_rounds": 1}

    async def go():
        async with open_run(tmp_path, config=caps) as run:
            run.models["lead"].load([("write_report", {"content": ANSWER}), ("turn_end", {"summary": "answered"})])
            await _ask(run, run.unit("reviewer"), run.unit("lead"))
            await _answered(run, "reviewer/c9_0")
            resumed = await run.resume("lead", [("read_file", {"path": str(run.product)})] * 2,
                                       sender="reviewer", text="Which rows did you read?")
            rows = run._ledger_events()
            notices = [r["data"]["text"] for r in rows if r["event"] == "inbox.put" and r["actor"] == "reviewer"
                       and r["data"].get("kind") == "notice"]
            return resumed, notices, run.control.fatal, run._seat("lead")._kept_turn, rows

    resumed, notices, fatal, kept, rows = _run(go())
    assert fatal is None and not [r for r in rows if r["event"] == "channel.resume.exhausted"]
    assert "ReactBudgetExhausted" in str(resumed.error) and kept is None
    assert ("analyst_lead cannot answer this question within current round, out of turns. you may ask another "
            "peer, spawn a subagent on this, or wait for next round.") in notices

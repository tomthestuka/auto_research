"""A unit's turns by key and its mid-turn resume (Phase 3 step 5, row R2d; design R1 §0, §1 driver and
harness rows, §3; CLAUDE.md §9.7 Resume).

The run's ledger is its checkpoint. A unit records each turn between ``unit.turn.start`` and
``unit.turn.end``, and each turn entry's result as ``unit.turn.result``; a caller that lost its
place re-issues the entry with the same key and the unit answers from its own record: a filed key
returns its result with no model call, a failed one raises its recorded failure, an unfinished one
goes on in the same turn id with the call in flight answered as interrupted and its counters
rebuilt, so a crash grants no budget. A unit restored from the ledger keeps its filed turn, so a
text resumes it as before the crash.

The seats are production's (``tests.invariants.drivers``: as ``run_research`` wires them, their model
scripted at the network boundary). "A new process" is the unit's in-memory state cleared to what a
fresh object holds, then :meth:`Unit.restore` over the ledger rows; a crash is the ledger cut where
a process kill leaves it.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tests.invariants.drivers import CLAIM, QUESTION, open_run, report_content, report_tools


@pytest.fixture(autouse=True)
def _no_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


def _task() -> str:
    """The brief a parent hands its analyst (step 6a row S: every turn answers a brief)."""
    return QUESTION


def _rows(path: Path) -> list[dict]:
    from auto_research.monitor.events import read_rows

    return list(read_rows(path))


def _fresh_process(unit: Any, rows: list[dict]) -> None:
    """The unit as a new process holds it: its in-memory turn state cleared to a fresh object's,
    then restored from the ledger rows (production's :meth:`Unit.restore`)."""
    unit.turns.clear()
    unit._turn_keys.clear()
    unit._running_keys.clear()
    unit._kept_turn = None
    unit._round = 0
    unit._figure_catalog = {"self": []}
    unit._last_report = None
    unit.last_tool_results = []
    unit.restore(rows)


def _cut(run: Any, tmp_path: Path, index: int) -> Path:
    """The run's ledger as a kill right after row ``index`` leaves it, as a file of its own."""
    lines = run.ledger.read_text(encoding="utf-8").splitlines(keepends=True)
    path = tmp_path / "cut.jsonl"
    path.write_text("".join(lines[: index + 1]), encoding="utf-8")
    return path


def _onto(unit: Any, run: Any, path: Path) -> None:
    """The unit's ledger is ``path`` from now on (a resumed run's monitor over the cut file)."""
    from auto_research.monitor.events import RunMonitor

    unit.monitor = RunMonitor(run_id=run.run_id, jsonl_path=path)


def _of(rows: list[dict], unit: str, event: str) -> list[dict]:
    return [r for r in rows if r.get("actor") == unit and r["event"] == event]


def _batch_script(run: Any) -> list[Any]:
    """A toolkit call, the report written, then a batch of two calls, then file."""
    write, _, end = report_tools("worker")
    return [
        *run.evidence_steps("worker"),
        (write, {"content": report_content("worker", claim=CLAIM)}),
        [("web_search", {"query": "band ratios"}), ("list_env", {})],
        (end, {"summary": "filed"}),
    ]


# ── a turn killed mid-batch goes on in its own turn id ─────────────────────────────────────────


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_turn_killed_mid_batch_resumes_in_its_own_turn_with_the_call_answered_and_files(tmp_path):
    async def scenario() -> None:
        from auto_research.guard.server import INTERRUPTED_TEXT

        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            name = worker.agent_key
            model.load(_batch_script(run))
            filed = await worker.run_brief(_task(), sender="analyst_lead", key="analysis@1/r1/w0")
            results, figures = list(worker.last_tool_results), list(worker._figure_catalog["self"])
            assert results
            rows = _rows(run.ledger)
            turn = _of(rows, name, "unit.turn.start")[0]["data"]["turn"]
            # The kill: right after the batch's first call started (its `tool_call` line).
            index = next(i for i, r in enumerate(rows) if r.get("actor") == name
                         and r["event"].endswith(".tool_call") and r["data"]["tool"] == "web_search")
            cut = _cut(run, tmp_path, index)
            _onto(worker, run, cut)
            _fresh_process(worker, _rows(cut))
            assert worker.turn_of_key("analysis@1/r1/w0").end is None  # unfinished

            _, _, end = report_tools("worker")
            model.load([(end, {"summary": "filed"})])
            again = await worker.run_brief(_task(), sender="analyst_lead", key="analysis@1/r1/w0")

            after = _rows(cut)[index + 1:]
            assert again.model_dump(exclude={"figures"}) == filed.model_dump(exclude={"figures"})
            # The same turn: no second start; its end and result name it, filed.
            assert not _of(after, name, "unit.turn.start")
            [ended] = _of(after, name, "unit.turn.end")
            assert ended["data"]["turn"] == turn and ended["data"]["outcome"] == "filed"
            assert ended["data"]["key"] == "analysis@1/r1/w0"
            [result] = _of(after, name, "unit.turn.result")
            assert (result["data"]["key"], result["data"]["outcome"]) == ("analysis@1/r1/w0", "filed")
            assert result["data"]["admitted"] == _of(rows, name, "unit.turn.result")[0]["data"]["admitted"]
            assert not any(r["data"].get("history", {}).get("part") == "turn_start" for r in after
                           if r.get("actor") == name)
            # The call in flight answered as interrupted, the one not started as not started; then
            # the batch closed and the restart said, before the model's next call.
            answered = [r for r in after if r.get("actor") == name and r["event"].endswith(".tool_result")]
            assert [(r["data"]["tool"], r["data"].get("interrupted")) for r in answered[:2]] == [
                ("web_search", True), ("list_env", True)]
            assert answered[0]["data"]["text"].startswith(
                INTERRUPTED_TEXT.split("{time}")[0].format(tool="web_search"))
            sent = model.sent[-1]
            assert "was interrupted when the run stopped" in sent.results_text()
            assert "The run restarted at" in sent.user_text()
            # A crash grants no budget: the batch the run stopped in was spent.
            filing = [r for r in after if r.get("actor") == name and r["event"].endswith(".filed")]
            before = [r for r in rows if r.get("actor") == name and r["event"].endswith(".filed")]
            assert filing[0]["data"]["budget_used"] == before[0]["data"]["budget_used"]
            assert filing[0]["data"]["iteration"] == before[0]["data"]["iteration"]
            # What the debate reads of the turn is the whole turn's, the calls before the crash too.
            assert worker.last_tool_results == [r.model_copy(update={"elapsed_s": 0.0}) for r in results]
            assert worker._figure_catalog["self"] == figures

    asyncio.run(scenario())


# ── a filed key returns its result without a model call ────────────────────────────────────────


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_filed_key_returns_its_result_and_tool_results_without_a_model_call(tmp_path):
    async def scenario() -> None:
        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            # A toolkit call, and a shell call that fails with both streams: its text holds its
            # stderr, so its stdout is the one part the tool_result line keeps.
            shell = ("mcp_builtin_bash_exec", {"command": "echo partial; echo boom >&2; exit 3"})
            model.load([*run.evidence_steps("worker"), shell, *run.file_script("worker")])
            filed = await worker.run_brief(_task(), sender="analyst_lead", key="k")
            results = list(worker.last_tool_results)
            assert [r.exit_code for r in results] == [0, 3] and model.script == []
            assert results[1].stdout.strip() == "partial" and "boom" in results[1].stderr
            calls = len(model.sent)

            same = await worker.run_brief(_task(), sender="analyst_lead", key="k")  # this process
            assert same.model_dump() == filed.model_dump() and len(model.sent) == calls

            _fresh_process(worker, _rows(run.ledger))  # a new process
            assert worker.last_tool_results == [r.model_copy(update={"elapsed_s": 0.0}) for r in results]
            worker.last_tool_results = []
            again = await worker.run_brief(_task(), sender="analyst_lead", key="k")
            assert again.model_dump() == filed.model_dump() and len(model.sent) == calls
            assert worker.last_tool_results == [r.model_copy(update={"elapsed_s": 0.0}) for r in results]
            assert worker._round == 1 and worker._last_report.model_dump() == filed.model_dump()
            # Answered from the record: no turn line was written for it.
            assert len(_of(_rows(run.ledger), worker.agent_key, "unit.turn.start")) == 1

    asyncio.run(scenario())


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_failed_key_raises_its_recorded_failure_again_without_a_model_call(tmp_path):
    async def scenario() -> None:
        from auto_research.harness.loop import ModelCallFailed

        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            model.load([RuntimeError("the provider refused the request")])
            with pytest.raises(ModelCallFailed) as first:
                await worker.run_brief(_task(), sender="analyst_lead", key="k")
            calls = len(model.sent)
            [end] = _of(_rows(run.ledger), worker.agent_key, "unit.turn.end")
            assert end["data"]["outcome"] == "failed" and end["data"]["error_type"] == "ModelCallFailed"
            _fresh_process(worker, _rows(run.ledger))
            with pytest.raises(ModelCallFailed) as again:
                await worker.run_brief(_task(), sender="analyst_lead", key="k")
            assert str(again.value) == str(first.value) and not again.value.account_wide
            assert len(model.sent) == calls

    asyncio.run(scenario())


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_second_caller_of_a_running_key_awaits_the_same_turn(tmp_path):
    async def scenario() -> None:
        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            model.load(run.file_script("worker"))
            one, two = await asyncio.gather(worker.run_brief(_task(), sender="analyst_lead", key="k"),
                                            worker.run_brief(_task(), sender="analyst_lead", key="k"))
            assert one is two
            assert len(_of(_rows(run.ledger), worker.agent_key, "unit.turn.start")) == 1

    asyncio.run(scenario())


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_call_without_a_key_runs_as_before_and_records_its_turn(tmp_path):
    async def scenario() -> None:
        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            model.load(run.file_script("worker"))
            await worker.run_brief(_task(), sender="analyst_lead")
            rows = _rows(run.ledger)
            name = worker.agent_key
            [start], [end], [result] = (_of(rows, name, e) for e in
                                        ("unit.turn.start", "unit.turn.end", "unit.turn.result"))
            assert start["data"]["key"] is None and start["data"]["action"] == "brief"
            assert end["data"]["turn"] == start["data"]["turn"] == result["data"]["turn"]
            assert (end["data"]["outcome"], result["data"]["outcome"]) == ("filed", "filed")
            # Every unit line names its turn's id in its history: start before the history's own.
            order = [r["event"] for r in rows if r.get("actor") == name]
            assert order.index("unit.turn.start") < order.index("analyst.brief.turn_start")

    asyncio.run(scenario())


# ── the kept turn from the record ──────────────────────────────────────────────────────────────


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_restored_filed_unit_answers_its_parents_text_on_its_kept_turn(tmp_path):
    """The worker filed; the run died; a new process restores it from the ledger. The lead's text
    then resumes its kept turn as before the crash: the conversation it continues is its filed
    turn's, rebuilt from the ledger, and its report stays the one it filed (locked)."""
    async def scenario() -> None:
        async with open_run(tmp_path) as run:
            worker = run.seats["worker"]
            filed = await run.turn("worker", run.file_script("worker"))
            assert filed.filed
            name = run.unit("worker")
            turn = _of(_rows(run.ledger), name, "unit.turn.start")[0]["data"]["turn"]
            _fresh_process(worker, _rows(run.ledger))
            assert worker.has_kept_turn() and worker._kept_turn == {"pending": turn, "turn_id": turn}

            _, edit, end = report_tools("worker")
            resumed = await run.resume("worker", [
                ("message", {"to": run.unit("lead"), "text": "The ratios are in my filed report."}),
                (edit, {"old_string": "band ratios", "new_string": "BAND RATIOS"}),
                (end, {"summary": "answered"}),
            ], sender="lead")
            assert resumed.error is None, resumed.error
            sent = resumed.sent[0]
            assert QUESTION in sent.user_text() and "Please read this and answer." in sent.user_text()
            starts = [e for e in resumed.events if e.get("actor") == name and e["event"] == "unit.turn.start"]
            assert starts[0]["data"]["action"] == "resume"
            base = next(e for e in resumed.events if e.get("actor") == name
                        and e["event"].endswith(".resume.turn_start"))["data"]["history"]["base"]
            assert base["through"] == turn
            # The filed report is locked: the edit was refused and the report stands as filed.
            assert [r.is_error for r in resumed.results_named(edit)] == [True]
            assert resumed.report.model_dump() == filed.report.model_dump()

    asyncio.run(scenario())


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_unit_whose_last_fresh_turn_failed_keeps_no_turn_after_a_restore(tmp_path):
    async def scenario() -> None:
        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            assert (await run.turn("worker", run.file_script("worker"))).filed
            model.load([RuntimeError("the provider refused the request")])
            with pytest.raises(Exception):
                await worker.run_brief(_task(), sender="analyst_lead")
            _fresh_process(worker, _rows(run.ledger))
            assert not worker.has_kept_turn()

    asyncio.run(scenario())


# ── the counters, from the record alone ───────────────────────────────────────────────────────


def test_the_counters_replay_the_loops_own_rules():
    from auto_research.harness.loop import TurnCounters, replay_counters

    steps = [("model", ("read_file",)), ("model", ("edit_report",)), ("model", ()),
             ("grace", "budget", 3), ("model", ("read_file", "edit_report")), ("model", ("read_file",)),
             ("grace", "ceiling", 5), ("model", ("turn_end",))]
    got = replay_counters(steps, free={"edit_report", "turn_end"}, grace_rounds=2)
    assert got == TurnCounters(iteration=6, budget_used=1, in_grace=True, grace_used=2,
                               ceiling_grace_end=7)
    assert replay_counters([], free=set(), grace_rounds=2) == TurnCounters()


def test_a_recorded_failure_keeps_its_class_and_words():
    from auto_research.harness.loop import HarnessFault, ModelCallFailed, ReactBudgetExhausted
    from auto_research.units.unit import RecordedFailure, failure_data, recorded_failure

    cases = [
        ModelCallFailed(agent="w", action="analyze", cause=ValueError("bad"), provider="openai"),
        HarnessFault(agent="w", action="analyze", cause=KeyError("x"), tool="list_env"),
        ReactBudgetExhausted("spent"),
        RuntimeError("the reviewer's turn ended without an accepted turn_end"),
    ]
    for exc in cases:
        data = json.loads(json.dumps(failure_data(exc)))
        again = recorded_failure(data)
        assert str(again) == str(exc)
        assert isinstance(again, type(exc) if not type(exc) is RuntimeError else RecordedFailure)
    fault = recorded_failure(failure_data(cases[1]))
    assert fault.tool == "list_env" and fault.agent == "w"


class _Unauthorized(Exception):
    """A provider's 401: an account-wide failure (a run incident, not the agent's)."""

    status_code = 401


@pytest.mark.slow  # a driver run: a jailed shell server
def test_an_account_wide_failure_is_an_incident_and_the_keyed_turn_goes_on(tmp_path):
    """Ruling 2026-11-23 (two failure scopes): a failure hitting every agent (the account's key)
    stops the run; a resume restarts the turn it hit rather than raising it as the agent's."""
    async def scenario() -> None:
        from auto_research.harness.loop import ModelCallFailed

        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            write, _, end = report_tools("worker")
            model.load([(write, {"content": report_content("worker", claim=CLAIM)}), _Unauthorized("401")])
            with pytest.raises(ModelCallFailed) as failed:
                await worker.run_brief(_task(), sender="analyst_lead", key="k")
            assert failed.value.account_wide
            turn = worker.turn_of_key("k").turn
            _fresh_process(worker, _rows(run.ledger))
            model.load([(end, {"summary": "filed"})])
            report = await worker.run_brief(_task(), sender="analyst_lead", key="k")
            assert report.status != "failed"
            ends = _of(_rows(run.ledger), worker.agent_key, "unit.turn.end")
            assert [e["data"]["turn"] for e in ends] == [turn, turn]
            assert [e["data"]["key"] for e in ends] == ["k", "k"]
            assert ends[-1]["data"]["outcome"] == "filed"
            results = _of(_rows(run.ledger), worker.agent_key, "unit.turn.result")
            assert [(r["data"]["key"], r["data"]["outcome"]) for r in results] == [("k", "failed"), ("k", "filed")]
            assert results[-1]["data"]["admitted"] is not None

    asyncio.run(scenario())


@pytest.mark.parametrize("ending", ["failed", "filed"])
@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_turn_ended_before_its_result_was_recorded_is_answered_from_its_end(ending, tmp_path):
    """The kill fell between the turn's end and the entry's result line: a failure is raised again;
    a filed turn is answered from its record (its report restored), with no model call."""
    async def scenario() -> None:
        from auto_research.harness.loop import ModelCallFailed

        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            model.load([RuntimeError("the provider refused the request")] if ending == "failed"
                       else run.file_script("worker"))
            try:
                filed = await worker.run_brief(_task(), sender="analyst_lead", key="k")
            except ModelCallFailed:
                filed = None
            rows = _rows(run.ledger)
            index = next(i for i, r in enumerate(rows) if r["event"] == "unit.turn.end")
            cut = _cut(run, tmp_path, index)
            _onto(worker, run, cut)
            _fresh_process(worker, _rows(cut))
            calls = len(model.sent)
            if ending == "failed":
                with pytest.raises(ModelCallFailed):
                    await worker.run_brief(_task(), sender="analyst_lead", key="k")
            else:
                again = await worker.run_brief(_task(), sender="analyst_lead", key="k")
                assert again.model_dump(exclude={"figures"}) == filed.model_dump(exclude={"figures"})
                assert _of(_rows(cut), worker.agent_key, "unit.turn.result")[0]["data"]["outcome"] == "filed"
            assert len(model.sent) == calls

    asyncio.run(scenario())


@pytest.mark.parametrize("role", ["reviewer", "librarian", "lead"])
@pytest.mark.slow  # a driver run: a jailed shell server
def test_each_roles_result_is_rebuilt_from_its_record_as_its_caller_reads_it(role, tmp_path):
    """What a caller reads after a turn comes from the entry's record: the librarian's opened documents,
    the coordinating analyst's report and turn count, the reviewer's report (and its render, on the
    caller's ``ReviewerRender``), in a new process."""
    async def scenario() -> None:
        from auto_research.agents.reviewer_tools import ReviewerRender

        async with open_run(tmp_path) as run:
            handed = [await run.turn("worker", run.file_script("worker"))] if role == "lead" else []
            turn = await run.turn(role, run.file_script(role), handed=handed)
            assert turn.filed, turn.error
            unit = run.seats[role]
            opened = sorted(getattr(unit, "last_receipts", {}) or {})
            [row] = _of(_rows(run.ledger), turn.unit, "unit.turn.result")
            unit.turns.clear()
            unit._turn_keys.clear()
            if role == "librarian":
                unit.last_receipts = {}
            unit.restore(_rows(run.ledger))
            kwargs: dict[str, Any] = {}
            if role == "reviewer":
                kwargs["render"] = ReviewerRender(report_dir=tmp_path / "v", run_id=run.run_id)
            value = unit._from_result(row["data"], kwargs)
            assert value.model_dump() == turn.returned.model_dump()
            if role == "lead":
                assert unit._round == 1
            if role == "librarian":
                assert opened and sorted(unit.last_receipts) == opened and unit._pass == 1
            if role == "reviewer":
                assert kwargs["render"].attempts == row["data"]["result"].get("render", {}).get("attempts", 0)

    asyncio.run(scenario())


def test_a_reviewer_render_round_trips_through_its_record(tmp_path):
    from auto_research.agents.reviewer_tools import ReviewerRender
    from auto_research.agents.roles import _render_record, _render_restore
    from auto_research.report.html import HtmlResult
    from auto_research.report.render import CompileResult, RenderResult

    done = ReviewerRender(report_dir=tmp_path, run_id="r", formats=("tex", "html"), attempts=2,
                          render=RenderResult(tex_path=tmp_path / "report.tex", problems=[]),
                          compile=CompileResult(pdf_path=None, errors=["lualatex not found"]),
                          html=HtmlResult(html_path=tmp_path / "report.html", errors=[]))
    fresh = ReviewerRender(report_dir=tmp_path, run_id="r", formats=("tex", "html"))
    _render_restore(fresh, json.loads(json.dumps(_render_record(done))))
    assert fresh.render.tex_path == done.render.tex_path and fresh.compile.pdf_path is None
    assert fresh.renderer_errors == done.renderer_errors and fresh.html.html_path == done.html.html_path
    assert fresh.attempts == 2


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_librarian_killed_mid_turn_files_a_finding_on_the_paper_it_opened_before(tmp_path):
    """Its report may support a finding only with a document this pass opened: the papers opened
    before the run stopped count, read back from the turn's own results."""
    async def scenario() -> None:
        from auto_research.schemas import ResearchRequest

        async with open_run(tmp_path) as run:
            librarian, model = run.seats["librarian"], run._model("librarian")
            name = run.unit("librarian")
            script = run.file_script("librarian")
            model.load(script)
            filed = await librarian.run_brief(QUESTION, sender="reviewer", key="lit@1")
            rows = _rows(run.ledger)
            index = next(i for i, r in enumerate(rows) if r.get("actor") == name
                         and r["event"].endswith(".tool_call") and r["data"]["tool"] == "write_report")
            cut = _cut(run, tmp_path, index)
            _onto(librarian, run, cut)
            librarian.turns.clear()
            librarian._turn_keys.clear()
            librarian._pass = 0
            librarian.restore(_rows(cut))
            model.load(script[-2:])  # the report again, then turn_end
            again = await librarian.run_brief(QUESTION, sender="reviewer", key="lit@1")
            assert [f.support for f in again.findings] == [f.support for f in filed.findings]
            assert [f.support for f in again.findings][0]
            [end] = _of(_rows(cut)[index + 1:], name, "unit.turn.end")
            assert end["data"]["outcome"] == "filed"

    asyncio.run(scenario())


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_turn_killed_before_its_history_opened_starts_afresh_under_its_key(tmp_path):
    async def scenario() -> None:
        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            model.load(run.file_script("worker"))
            await worker.run_brief(_task(), sender="analyst_lead", key="k")
            rows = _rows(run.ledger)
            index = next(i for i, r in enumerate(rows) if r["event"] == "unit.turn.start")
            cut = _cut(run, tmp_path, index)
            _onto(worker, run, cut)
            _fresh_process(worker, _rows(cut))
            model.load(run.file_script("worker"))
            report = await worker.run_brief(_task(), sender="analyst_lead", key="k")
            assert report.status != "failed"
            starts = _of(_rows(cut), worker.agent_key, "unit.turn.start")
            assert [s["data"]["key"] for s in starts] == ["k", "k"]
            assert worker.turn_of_key("k").turn == starts[-1]["data"]["turn"] != starts[0]["data"]["turn"]

    asyncio.run(scenario())


# ── review round (main, 2026-11-23) ───────────────────────────────────────────────────────────


def _fresh_role(unit: Any, rows: list[dict]) -> None:
    """Any role as a new process holds it: its turn state cleared, then restored."""
    unit.turns.clear()
    unit._turn_keys.clear()
    unit._kept_turn = None
    for name, value in (("_round", 0), ("_reviews", 0), ("_pass", 0), ("_last_report", None)):
        if name in unit.__dict__:
            setattr(unit, name, value)
    if "_figure_catalog" in unit.__dict__:
        unit._figure_catalog = {}
    unit.restore(rows)


@pytest.mark.slow  # a driver run: a jailed shell server
@pytest.mark.parametrize("role", ["lead", "reviewer"])
def test_a_restored_kept_turn_whose_report_a_fresh_check_would_refuse_files_again(role, tmp_path):
    """A filed coordinator and a filed reviewer, restored in a new process: a resumed turn's ``turn_end``
    is the channel's (the filed report stands, never checked again), so each answers and ends (review
    finding (1); step 6a row S: no rework or route report is left to refuse)."""
    async def scenario() -> None:
        async with open_run(tmp_path) as run:
            write, _, end = report_tools(role)
            if role == "lead":
                worker = await run.turn("worker", run.file_script("worker"))
                filed = await run.turn("lead", run.file_script("lead"), handed=[worker])
                sender = "worker"
            else:
                filed = await run.turn("reviewer", run.file_script("reviewer"))
                sender = "lead"
            assert filed.filed, filed.error
            unit = run.seats[role]
            _fresh_role(unit, _rows(run.ledger))
            assert unit.has_kept_turn()
            resumed = await run.resume(role, [(end, {"summary": "answered"})], sender=sender)
            assert resumed.error is None, resumed.error
            assert [r.is_error for r in resumed.results_named(end)] == [False]

    asyncio.run(scenario())


@pytest.mark.slow  # a driver run: a jailed shell server
def test_rebuilt_tool_results_survive_a_kept_resume_and_a_raised_turn_leaves_none(tmp_path):
    async def scenario() -> None:
        from auto_research.harness.loop import ModelCallFailed

        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            model.load([*run.evidence_steps("worker"), *run.file_script("worker")])
            await worker.run_brief(_task(), sender="analyst_lead", key="ok")
            live = [r.model_copy(update={"elapsed_s": 0.0}) for r in worker.last_tool_results]
            assert live
            _fresh_role(worker, _rows(run.ledger))
            assert worker.last_tool_results == live
            # A restored kept turn, built at its first resume, leaves them as they were.
            await run.resume("worker", [("turn_end", {"summary": "answered"})], sender="lead")
            assert worker.last_tool_results == live

            model.load([*run.evidence_steps("worker"), RuntimeError("the provider refused the request")])
            with pytest.raises(ModelCallFailed):
                await worker.run_brief(_task(), sender="analyst_lead", key="fails")
            assert worker.last_tool_results == []
            _fresh_role(worker, _rows(run.ledger))
            assert worker.last_tool_results == []
            worker.last_tool_results = list(live)
            with pytest.raises(ModelCallFailed):
                await worker.run_brief(_task(), sender="analyst_lead", key="fails")
            assert worker.last_tool_results == []

    asyncio.run(scenario())


@pytest.mark.slow  # a driver run: a jailed shell server
def test_an_unfinished_turn_on_a_runtime_that_cannot_resume_is_left_untouched(tmp_path):
    async def scenario() -> None:
        from auto_research.units.runtime import TurnNotResumable

        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            model.load(_batch_script(run))
            await worker.run_brief(_task(), sender="analyst_lead", key="k")
            rows = _rows(run.ledger)
            index = next(i for i, r in enumerate(rows) if r.get("actor") == worker.agent_key
                         and r["event"].endswith(".tool_call") and r["data"]["tool"] == "web_search")
            cut = _cut(run, tmp_path, index)
            _onto(worker, run, cut)
            _fresh_process(worker, _rows(cut))
            worker.driver.resumes = False  # a session runtime before R2e
            before = cut.read_bytes()
            with pytest.raises(TurnNotResumable):
                await worker.run_brief(_task(), sender="analyst_lead", key="k")
            assert cut.read_bytes() == before  # nothing answered, no end, no result

    asyncio.run(scenario())


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_key_re_issued_with_other_arguments_is_a_recorded_divergence(tmp_path):
    async def scenario() -> None:
        from auto_research.units.unit import KeyDiverged

        async with open_run(tmp_path) as run:
            worker, model = run.seats["worker"], run._model("worker")
            model.load(run.file_script("worker"))
            await worker.run_brief(_task(), sender="analyst_lead", key="k")
            with pytest.raises(KeyDiverged):
                await worker.run_brief("Another question.", sender="analyst_lead", key="k")
            [line] = _of(_rows(run.ledger), worker.agent_key, "unit.turn.diverged")
            assert line["data"]["key"] == "k" and line["data"]["recorded"] != line["data"]["given"]
            assert (await worker.run_brief(_task(), sender="analyst_lead", key="k")).status != "failed"  # the same call still answers

    asyncio.run(scenario())


@pytest.mark.slow  # a coding link through the gate to its commit
@pytest.mark.parametrize("cut_at", ["submit", "submit_rewound", "end"])
def test_a_lead_cycle_from_its_record_keeps_its_spent_credits_and_closed_links(cut_at, tmp_path):
    """Row K8 (main's rulings). ``submit``: killed with its link in flight while the toolkit holds the
    link's landed commit (its landing's lines lost, flush without fsync): the cycle goes on, the commit
    is adopted by its trailers (committed once, no new credit, no coder turn). ``submit_rewound``: the
    toolkit as a kill at that line leaves it (nothing landed): the link reopens at no credit, its coder
    writes again and it lands. ``end``: killed between its end and its result line, the cycle answered
    from its record keeps its commit and charges its credit (N11)."""
    async def scenario() -> None:
        from auto_research.sandbox.merge_flow import _base_ref_path
        from auto_research.sandbox.merge_queue import link_name
        from tests.fixtures import toolkit as fixture
        from tests.invariants.drivers import NEW_TOOL, brief_step, coder_edit, review_script, submit_step

        async with open_run(tmp_path, pipeline=True, config={"tool_author_submit_cap": 1}) as run:
            lead, model = run.seats["lead"], run._model("lead")
            calls: list[tuple] = []
            chains: list[Any] = []
            entry = lead.run_brief
            open_turn = lead.pipeline.open_turn

            async def keyed(*args: Any, **kwargs: Any) -> Any:  # the holder's brief turn, under one key
                kwargs["key"] = "cycle@1"
                calls.append((args, kwargs))
                return await entry(*args, **kwargs)

            def kept(*args: Any, **kwargs: Any) -> Any:  # each turn's chain (Pipeline.open_turn)
                chains.append(open_turn(*args, **kwargs))
                return chains[-1]

            lead.run_brief = keyed
            lead.pipeline.open_turn = kept
            worker = await run.turn("worker", run.file_script("worker", tool_request=NEW_TOOL))
            turn = await run.turn("lead", [brief_step(), submit_step(), *run.file_script("lead")],
                                  handed=[worker], coder=[coder_edit()], colead=review_script(True),
                                  compactor=["The coder added the tool and its test."])
            assert turn.filed, turn.error
            live = chains[-1].outcome
            left = lead.pipeline.queue.left()
            assert live.committed == 1 and chains[-1].specs, turn.error
            name, rows = lead.agent_key, _rows(run.ledger)
            if cut_at == "end":
                index = next(i for i, r in enumerate(rows) if r.get("actor") == name
                             and r["event"] == "unit.turn.end")
            else:
                index = next(i for i, r in enumerate(rows) if r.get("actor") == name
                             and r["event"].endswith(".tool_call") and r["data"]["tool"] == "submit_for_review")
            (opened,) = [r for r in rows if r["event"] == "pipeline.link.open"]
            base = next(r["data"]["base"] for r in rows if r["event"] == "coder.session_start")
            if cut_at == "submit_rewound":
                # The toolkit and the link's recorded base as a kill at that line leaves them: nothing landed.
                fixture.git(run.toolkit_root, "reset", "-q", "--hard", base)
                from auto_research.sandbox.workspace import run_dir

                authoring = run_dir(run.run_id) / "authoring"
                _base_ref_path(authoring, opened["data"]["toolkit"], link_name(opened["data"]["group"])).write_text(
                    base, encoding="utf-8")
                run._load_aux(coder=[coder_edit()], colead=review_script(True),
                              compactor=["The coder wrote the tool again and it landed."])
            briefs_before = len(run.coder.briefs)
            cut = _cut(run, tmp_path, index)
            _onto(lead, run, cut)
            _fresh_role(lead, _rows(cut))
            args, kwargs = calls[0]
            model.load({"submit": run.file_script("lead"), "end": [],
                        "submit_rewound": [submit_step(), *run.file_script("lead")]}[cut_at])
            chains.clear()
            again_report = await entry(*args, **kwargs)
            later = _rows(cut)[index + 1:]
            assert not [r for r in later if r["event"] == "pipeline.link.open"]
            assert lead.pipeline.queue.left() == left  # its credit stays spent, none spent again
            if cut_at == "end":
                # Answered from its record: no turn ran again, its report as filed.
                assert not chains and again_report.model_dump() == turn.returned.model_dump()
                return
            again = chains[-1].outcome
            assert chains[-1].specs and len(again.authored) == 1
            assert again.committed == 1 and again.authored[0].status == "committed"
            outcomes = [r["data"]["outcome"] for r in later if r["event"] == "pipeline.link.reopen"]
            if cut_at == "submit":
                assert outcomes == ["adopted"] and len(run.coder.briefs) == briefs_before  # no coder turn
                assert again.authored[0].commit_sha == live.authored[0].commit_sha
            else:
                assert outcomes == ["reopened"] and len(run.coder.briefs) > briefs_before
                assert again.authored[0].commit_sha != live.authored[0].commit_sha

    asyncio.run(scenario())


def test_a_rebuilt_tool_result_is_its_stored_bytes(tmp_path):
    """The stored text is read byte for byte (no newline translation): a ``\\r\\n`` stdout, and a
    failed call whose text is its stderr with its own stdout on its line."""
    from auto_research.agents.roles import recorded_tool_results
    from auto_research.provenance import ReceiptStore
    from auto_research.schemas import ToolResult

    store = ReceiptStore(tmp_path / "receipts")
    store.mint(source="w", kind="result", produced_by="kit.pkg.tool", data="a\r\nb\r\n", call_id="c1")
    store.mint(source="w", kind="result", produced_by="kit.pkg.tool", data="[exit 2]\nboom\r\n",
               call_id="c2", failed=True)
    rows = [
        {"actor": "w", "event": "analyst.brief.tool_result",
         "data": {"call_context": {}, "call_id": "c1", "history": {"part": "tool_result", "turn": "t"}}},
        {"actor": "w", "event": "analyst.brief.tool_result",
         "data": {"call_context": {}, "call_id": "c2", "stdout": "partial\r\n",
                  "history": {"part": "tool_result", "turn": "t"}}},
        {"actor": "w", "event": "analyst.brief.tool_result",  # a read: no ToolResult
         "data": {"call_context": None, "call_id": "c1", "history": {"part": "tool_result", "turn": "t"}}},
    ]
    assert recorded_tool_results(rows, "w", "t", store) == [
        ToolResult(tool_name="kit.pkg.tool", stdout="a\r\nb\r\n", stderr="", exit_code=0, elapsed_s=0.0),
        ToolResult(tool_name="kit.pkg.tool", stdout="partial\r\n", stderr="boom\r\n", exit_code=2,
                   elapsed_s=0.0),
    ]


@pytest.mark.slow  # a driver run: a jailed shell server
def test_a_route_turn_ended_before_its_result_publishes_its_files_again(tmp_path):
    """Main's ruling S1-R2: a kill between the root's route turn's end and its result line answers the
    re-issued key from its end, without a model call; its accepted report is rendered again into the
    version's folder in the run's formats (here the page), so the published report keeps its files."""
    async def scenario() -> None:
        from auto_research.agents.reviewer_tools import ReviewerRender
        from auto_research.graph.router import route_key
        from auto_research.schemas import ResearchRequest
        from tests.invariants.drivers import QUESTION

        async with open_run(tmp_path) as run:
            reviewer, model = run.seats["reviewer"], run._model("reviewer")
            model.load(run.file_script("reviewer"))

            def render(folder: str) -> ReviewerRender:
                return ReviewerRender(report_dir=tmp_path / folder, run_id=run.run_id, formats=("html",),
                                      ledger=run.ledger)

            request, live = ResearchRequest(question=QUESTION), render("v1")
            filed = await reviewer.route_turn(request, render=live, key=route_key(0))
            assert live.attempts and live.html.html_path is not None
            rows = _rows(run.ledger)
            index = next(i for i, r in enumerate(rows) if r["event"] == "unit.turn.end" and r["actor"] == "reviewer")
            cut = _cut(run, tmp_path, index)
            _onto(reviewer, run, cut)
            _fresh_process(reviewer, _rows(cut))
            calls, again = len(model.sent), render("v1_again")
            report = await reviewer.route_turn(request, render=again, key=route_key(0))
            assert len(model.sent) == calls and report.model_dump() == filed.model_dump()
            assert again.attempts == 1 and again.html.html_path is not None and again.html.html_path.is_file()

    asyncio.run(scenario())

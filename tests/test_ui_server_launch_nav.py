"""Module ui_launch_nav, server rows (``tmp_plan_module_ui_launch_nav.md``): what model a unit runs (M1), a
launching run that reads running before its first ledger line (L1), and the launch's checks on the run's stream
(L2). Ledgers are written by production's monitor, cost meter and preflight checklist (``RunMonitor``,
``CostMeter`` through ``tests/ui_server_runs.book_calls``, ``Preflight.run_checklist``) into the test's runtime
folder; a run's process is production's lock held by a process of its own (``ui_server_runs.run_process``).
Quick, but the L1 stream test, which serves the app on a real port (slow)."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from tests.test_ui_server_security import _client, _signed_in
from tests.ui_server_runs import book_calls, run_process

RID = "launch-nav-run"


def _ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_id: str = RID) -> Path:
    from auto_research import run_access
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    return run_access.ledger_path(run_id)


def _write(path: Path, lines: list[tuple[str, str | None, dict[str, Any]]]) -> list[dict]:
    """Append ``(event, actor, data)`` lines through production's monitor (it continues the ledger's numbering);
    the ledger's rows."""
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import read_rows

    async def write() -> None:
        monitor = RunMonitor(run_id=path.parent.name, jsonl_path=path)
        for event, actor, data in lines:
            await monitor.record("run", event, level=3, summary=event, actor=actor, data=data)

    path.parent.mkdir(parents=True, exist_ok=True)
    asyncio.run(write())
    return list(read_rows(path))


def _checklist(path: Path, checks: list[tuple[str, Any]]) -> list[dict]:
    """Run production's preflight checklist over ``checks`` (``(name, check)``) with a monitor on ``path``; the
    ledger's rows (a failed checklist raises ``PreflightError``, caught: its lines are what the test reads)."""
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import read_rows
    from auto_research.preflight import Preflight, PreflightError

    preflight = Preflight()
    for name, check in checks:
        preflight.register(name, check)

    async def run() -> None:
        try:
            await preflight.run_checklist(monitor=RunMonitor(run_id=path.parent.name, jsonl_path=path))
        except PreflightError:
            pass

    path.parent.mkdir(parents=True, exist_ok=True)
    asyncio.run(run())
    return list(read_rows(path))


def _fold(rows, alive: bool = True):
    """Production's fold of ``rows``, one row at a time: ``(view, every event it sent)``."""
    from ui.server.fold import RunView

    view = RunView(segments=lambda text: [], alive=alive)
    sent = []
    for row in rows:
        sent += view.apply([row])
    return view, sent


def _launches(events) -> list[Any]:
    return [e.data for e in events if e.type == "launch"]


def _warn():
    from auto_research.preflight import PreflightWarning

    raise PreflightWarning("24 folders left by the CI pipeline")


def _fail():
    raise RuntimeError("the human-response channel did not reply within 60s")


def _ping():
    return None


_ping.not_run_after_failure = "not sent"  # type: ignore[attr-defined]  # production's mark on the launch ping

#: Five checks, one of each outcome production records: passed, passed with a note, a warning, failed, not run.
CHECKS = [("config_keys", lambda: None), ("human_envs", lambda: "not applicable: no environment named"),
          ("store_ci_leftovers", _warn), ("toolkit_ci", _fail), ("human_channel", _ping)]


# ── M1: what model a unit runs, as the run recorded it ──────────────────────────────────────────────

def test_m1_a_units_provider_and_model_id_are_what_its_booked_calls_name(tmp_path, monkeypatch):
    """The cost meter books each call with the member's provider and model id (``cost.call``, by instance):
    the unit's box carries both; its ``model`` stays the member its spawn recorded."""
    path = _ledger(tmp_path, monkeypatch)
    rows = book_calls(path, (("worker", 1000),), opened=(
        ("boss", {"definition": "reviewer"}),
        ("worker", {"definition": "analyst", "parent": "boss", "call": "c1", "model": "analyst/sonnet"}),))
    (booked,) = [r["data"] for r in rows if r["event"] == "cost.call"]
    assert (booked["provider"], booked["model"]) == ("anthropic", "claude-sonnet-4-5"), "premise"
    view, _ = _fold(rows)
    unit = next(e.data for e in view.snapshot() if e.type == "unit" and e.data.instance == "worker")
    assert (unit.provider, unit.model_id, unit.model) == ("anthropic", "claude-sonnet-4-5", "analyst/sonnet")


def test_m1_a_holders_model_skips_the_calls_its_coders_book_under_its_name(tmp_path, monkeypatch):
    """The coding pipeline books its coder's calls under the holder's instance with role ``coder`` (the step-7
    ledger: deepseek-flash under analyst_lead): the holder's box names its own member's provider and model,
    not its coder's, whichever came last."""
    from auto_research.models.types import ModelUsage, RoleModelConfig
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import CURRENT_INSTANCE, read_rows
    from auto_research.observability.costs import CostMeter

    path = _ledger(tmp_path, monkeypatch)
    book_calls(path, (("lead", 1000),), opened=(("lead", {"definition": "analyst", "parent": None, "call": None}),))

    async def coder_call() -> None:
        monitor = RunMonitor(run_id=path.parent.name, jsonl_path=path)
        meter = CostMeter(run_id=path.parent.name, monitor=monitor)
        meter.seed_from_ledger(path)
        monitor.cost_meter = meter
        token = CURRENT_INSTANCE.set("lead")
        try:
            await meter.record_call("coder", RoleModelConfig(name="flash", provider="deepseek",
                                                             model="deepseek-chat"),
                                    ModelUsage(input_tokens=100, output_tokens=10))
        finally:
            CURRENT_INSTANCE.reset(token)

    asyncio.run(coder_call())
    rows = list(read_rows(path))
    assert [(r["data"]["instance"], r["data"]["role"]) for r in rows if r["event"] == "cost.call"] == [
        ("lead", "analyst"), ("lead", "coder")], "premise: production books the coder under its holder"
    view, _ = _fold(rows)
    (unit,) = [e.data for e in view.snapshot() if e.type == "unit"]
    assert (unit.provider, unit.model_id) == ("anthropic", "claude-sonnet-4-5")


def test_m1_the_model_id_reads_from_the_turn_start_and_the_runtime_only_where_recorded(tmp_path, monkeypatch):
    """Before any call is booked, the turn's start names its model id; the runtime is read from an SDK
    session's ``session.open`` or the turn start's ``runtime`` (row R1) and is None where neither names it
    (main's ruling 6b: never inferred)."""
    path = _ledger(tmp_path, monkeypatch)
    rows = _write(path, [
        ("unit.spawn", "a", {"instance": "a", "definition": "analyst", "parent": None, "call": None}),
        ("unit.spawn", "b", {"instance": "b", "definition": "analyst", "parent": None, "call": None}),
        ("unit.spawn", "c", {"instance": "c", "definition": "analyst", "parent": None, "call": None}),
        ("unit.turn.start", "a", {"turn": "a#1", "key": None, "action": "brief", "model": "claude-opus-5"}),
        ("unit.turn.start", "b", {"turn": "b#1", "key": None, "action": "brief", "model": "gpt-5.6-sol"}),
        ("session.open", "b", {"turn": "b#1", "runtime": "openai-codex", "session_id": "s1"}),
        ("unit.turn.start", "c", {"turn": "c#1", "key": None, "action": "brief", "model": "claude-sonnet-5",
                                  "runtime": "auto_research"}),
    ])
    view, _ = _fold(rows)
    units = {e.data.instance: e.data for e in view.snapshot() if e.type == "unit"}
    assert {name: (u.model_id, u.runtime, u.provider) for name, u in units.items()} == {
        "a": ("claude-opus-5", None, None),
        "b": ("gpt-5.6-sol", "openai-codex", None),
        "c": ("claude-sonnet-5", "auto_research", None),
    }


# ── L1: a launching run reads running, never absent ─────────────────────────────────────────────────

def test_l1_a_run_holding_its_lock_before_its_first_line_reads_running_and_launching(tmp_path, monkeypatch):
    """Production's launcher returns once the backend holds the run's lock, before the backend's first ledger
    line (the step-7 launch: lock at 21:01:15.8, first line at 17.2): the run reads running and launching, not
    404; with no lock held it is still absent (404)."""
    path = _ledger(tmp_path, monkeypatch)
    app = _signed_in(_client())
    assert app.get(f"/api/runs/{RID}").status_code == 404, "guard: no lock, no ledger: absent"
    with run_process(RID):
        assert not path.is_file(), "premise: the lock alone"
        answer = app.get(f"/api/runs/{RID}")
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert (body["id"], body["state"], body["launching"]) == (RID, "running", True)


def test_l1_launching_holds_until_the_runs_start_while_its_process_lives(tmp_path, monkeypatch):
    """With the checks written and no ``run.start``: launching, in ``GET /api/runs/{id}`` and the list; once
    ``run.start`` is written, not; a run whose process is gone is not launching (it ended or died)."""
    path = _ledger(tmp_path, monkeypatch)
    app = _signed_in(_client())
    with run_process(RID):
        _checklist(path, CHECKS[:2])
        listed = {r["id"]: r for r in app.get("/api/runs").json()}
        assert app.get(f"/api/runs/{RID}").json()["launching"] is True and listed[RID]["launching"] is True
        _write(path, [("run.start", None, {"request": {"question": "q?"}, "ledger_format": 7})])
        listed = {r["id"]: r for r in app.get("/api/runs").json()}
        assert app.get(f"/api/runs/{RID}").json()["launching"] is False and listed[RID]["launching"] is False
    assert app.get(f"/api/runs/{RID}").json()["launching"] is False


@pytest.mark.slow
def test_l1_the_stream_waits_for_the_ledger_while_the_runs_lock_is_held(tmp_path, monkeypatch):
    """A stream opened while the backend holds the lock and has written nothing waits past ``LEDGER_WAIT_S``
    (the store's start may take longer) and then follows; it opens within ``REACH_S`` of the first line."""
    from tests.test_ui_server_stream import REACH_S, _app, _Events
    from tests.ui_server_runs import served
    from ui.server import stream

    path = _ledger(tmp_path, monkeypatch)
    monkeypatch.setattr(stream, "LEDGER_WAIT_S", 0.5)
    with run_process(RID), served(_app) as base:
        events = _Events.__new__(_Events)
        opened = threading.Thread(target=_Events.__init__, args=(events, base), kwargs={"run": RID}, daemon=True)
        opened.start()
        time.sleep(1.5)  # three times the bound a run nobody holds gets
        written = time.monotonic()
        _checklist(path, CHECKS[:1])
        opened.join(REACH_S)
        try:
            assert events.response.status_code == 200
            events.wait_for(lambda got: bool(got), REACH_S)
            assert time.monotonic() - written < REACH_S
        finally:
            events.close()


# ── L2: the launch's checks on the stream ───────────────────────────────────────────────────────────

def test_l2_the_checks_stream_in_one_by_one_with_their_results_then_the_refusal(tmp_path, monkeypatch):
    """Each ``preflight.<check>`` line sends the launch with that check added (passed, passed with its note, a
    warning, failed with its error, not run with its note), the summary its counts, and the refused end the
    launch's error: state ``checking`` until the refusal."""
    path = _ledger(tmp_path, monkeypatch)
    rows = _checklist(path, CHECKS)
    rows = _write(path, [("run.end", None, {"status": "refused", "error": "Launch preflight failed: toolkit_ci"})])
    _, sent = _fold(rows)
    launches = _launches(sent)
    assert [len(l.checks) for l in launches] == [1, 2, 3, 4, 5, 5, 5]
    assert [l.state for l in launches] == ["checking"] * 6 + ["refused"]
    last = launches[-1]
    assert [(c.name, c.result) for c in last.checks] == [
        ("config_keys", "passed"), ("human_envs", "passed"), ("store_ci_leftovers", "warning"),
        ("toolkit_ci", "failed"), ("human_channel", "not_run")]
    notes = [c.note for c in last.checks]
    assert notes[0] is None and notes[1] == "not applicable: no environment named"
    assert "24 folders" in notes[2] and "did not reply within 60s" in notes[3] and notes[4].startswith("not sent")
    assert (last.passed, last.total) == (3, 5)
    assert last.error == "Launch preflight failed: toolkit_ci"
    assert [l.passed for l in launches[:5]] == [None] * 5, "counts only once the checklist summed them"


def test_l2_the_start_sends_started_once_and_only_a_run_not_started_has_a_launch_in_its_snapshot(tmp_path,
                                                                                                    monkeypatch):
    """A snapshot before ``run.start`` holds the launch (``checking``); ``run.start`` sends ``started`` once; a
    snapshot after it holds none, and a resume's checks after it send none."""
    path = _ledger(tmp_path, monkeypatch)
    rows = _checklist(path, CHECKS[:2])
    view, _ = _fold(rows)
    (before,) = _launches(view.snapshot())
    assert before.state == "checking" and len(before.checks) == 2
    rows = _write(path, [("run.start", None, {"request": {"question": "q?"}, "ledger_format": 7}),
                         ("run.end", None, {"status": "stopped"})])
    rows = _checklist(path, CHECKS[:1])  # a resume's own preflight, after the run's start
    view, sent = _fold(rows)
    assert [l.state for l in _launches(sent)] == ["checking", "checking", "checking", "started"]
    assert _launches(view.snapshot()) == []


def test_l2_a_launch_again_after_a_refused_one_starts_its_checks_afresh(tmp_path, monkeypatch):
    """A refused launch's ledger holds its checks and its refused end; a launch again under the same id writes
    its own checks after it: the list restarts there, state ``checking`` again, no error."""
    path = _ledger(tmp_path, monkeypatch)
    _checklist(path, CHECKS)
    _write(path, [("run.end", None, {"status": "refused", "error": "refused"})])
    rows = _checklist(path, CHECKS[:2])
    view, _ = _fold(rows)
    (launch,) = _launches(view.snapshot())
    assert launch.state == "checking" and [c.name for c in launch.checks] == ["config_keys", "human_envs"]
    assert launch.error is None and (launch.passed, launch.total) == (2, 2), "the new attempt's own tally"


def test_l2_a_launch_with_no_check_yet_is_starting(tmp_path, monkeypatch):
    """The store's start comes first (``store.launch``, ``store.reconcile``): the snapshot holds the launch,
    ``starting``, no checks."""
    path = _ledger(tmp_path, monkeypatch)
    rows = _write(path, [("store.launch", None, {"store": "db"}), ("store.reconcile", None, {"store": "db"})])
    view, _ = _fold(rows)
    (launch,) = _launches(view.snapshot())
    assert launch.state == "starting" and launch.checks == []


def test_l2_guard_a_launch_line_names_productions_ledger_events():
    """Guard: the run lines the launch view reads are production's (``graph.router.RUN_START``,
    ``monitor.events.RUN_END``), pinned with the fold's other copies (``test_ui_server_fold``)."""
    from auto_research.graph.router import RUN_START
    from auto_research.monitor.events import RUN_END
    from ui.server import fold

    assert (fold.RUN_START, fold.RUN_END) == (RUN_START, RUN_END)


# ── S1: a stop on the stream, step by step (user report 7; main's rulings 2026-12-16) ────────────────

def _stops(events) -> list[Any]:
    return [e.data for e in events if e.type == "stop"]


def _commands(path: Path, *texts: str, failing: bool = False) -> list[dict]:
    """The person's commands as production records them: each text through ``hitl.commands.dispatch_command`` on the
    UI socket's source, over a run in flight (a task to stop); with ``failing``, a run a channel failure is already
    ending (``RunControl.fail``). The ledger's rows."""
    import contextlib

    from auto_research.hitl.commands import CommandContext, dispatch_command
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import read_rows
    from auto_research.run_control import RunControl

    async def send() -> None:
        control = RunControl()
        task = asyncio.create_task(asyncio.sleep(60))
        control.register_run_task(task)
        if failing:
            control.fail(RuntimeError("the channel failed"))
        ctx = CommandContext(run_control=control, roster=lambda: [],
                             monitor=RunMonitor(run_id=path.parent.name, jsonl_path=path))
        for text in texts:
            await dispatch_command(text, ctx, source="ui")
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    path.parent.mkdir(parents=True, exist_ok=True)
    asyncio.run(send())
    return list(read_rows(path))


#: The lines of a run a stop closes that production's command dispatcher does not write: the units, the landing
#: checklist, the run's end.
UNITS = [("unit.spawn", "root", {"instance": "root", "definition": "reviewer", "parent": None, "call": None}),
         ("unit.spawn", "w", {"instance": "w", "definition": "analyst", "parent": "root", "call": "c1"}),
         ("run.start", None, {"request": {"question": "q?"}, "ledger_format": 7})]
UNIT_ENDS = [("unit.end", "w", {"instance": "w", "reason": "the run was stopped"}),
             ("unit.end", "root", {"instance": "root", "reason": "the run was stopped"}),
             ("hitl.notice", "human", {"text": "/stop landed; cleanup:\nchild units closed leaf to root ✓"})]
STOPPED = ("run.end", None, {"status": "stopped", "error": "run interrupted by human: human /stop."})


def test_s1_a_stop_streams_requested_accepted_each_unit_ended_the_checklist_and_its_end(tmp_path, monkeypatch):
    """From the person's /stop on: one ``stop`` entity whose steps are the request (its source), the run's
    acceptance, each unit's end in the order the run ended them, the landing checklist and the run's end, each
    at its ledger time; its state ``requested`` → ``stopping`` → ``stopped``. The run's own state stays
    production's (main's call 1): running until ``run.end``."""
    path = _ledger(tmp_path, monkeypatch)
    _write(path, UNITS)
    _commands(path, "/stop")
    _write(path, [*UNIT_ENDS])
    before_end = _fold(_write(path, []))[0]
    rows = _write(path, [STOPPED])
    view, sent = _fold(rows)
    stops = _stops(sent)
    assert [s.state for s in stops] == ["requested", "stopping", "stopping", "stopping", "stopping", "stopped"]
    last = stops[-1]
    assert [step.kind for step in last.steps] == ["requested", "accepted", "unit_ended", "unit_ended", "notice", "ended"]
    assert [step.unit for step in last.steps if step.kind == "unit_ended"] == ["w", "root"]
    assert last.steps[0].source == "ui" and all(step.at for step in last.steps)
    assert "/stop received" in last.steps[1].text and "leaf to root" in last.steps[4].text
    (run,) = [e.data for e in view.snapshot() if e.type == "run"]
    assert run.state == "stopped"
    assert [e.data.state for e in before_end.snapshot() if e.type == "run"] == ["running"]


def test_s1_a_stop_the_run_is_already_ending_on_reads_stopping_and_closes_with_the_runs_end(tmp_path, monkeypatch):
    """Production accepts every /stop: one sent to a run a failure is already ending is answered "already ending"
    as accepted, and the run ends ``failed``, never ``stopped``. The stop closes with that end (state ``ended``, a
    last ``ended`` step carrying its error), as does one the run finishes under; a ``refused`` end of a resume
    attempt is not the run's end and closes nothing."""
    for status, state in (("failed", "ended"), ("finished", "ended"), ("stopped", "stopped"), ("refused", "stopping")):
        path = _ledger(tmp_path / status, monkeypatch)
        _write(path, UNITS)
        rows = _commands(path, "/stop", failing=True)
        assert "already ending on a failure" in [r for r in rows if r["event"] == "hitl.command.reply"][-1]["data"]["reply"]
        view, _ = _fold(rows)
        assert [(s.state, [step.kind for step in s.steps]) for s in _stops(view.snapshot())] == [
            ("stopping", ["requested", "accepted"])]
        view, sent = _fold(_write(path, [("run.end", None, {"status": status, "error": "the channel failed"})]))
        (stop,) = _stops(view.snapshot())
        assert stop.state == state
        assert [s.kind for s in stop.steps] == ["requested", "accepted", *(["ended"] if state != "stopping" else [])]
        if state != "stopping":
            assert stop.steps[-1].text == "the channel failed"


def test_s1_a_second_stop_while_closing_adds_nothing_a_pipeline_closing_is_a_step_and_a_resume_sends_the_clearing(
        tmp_path, monkeypatch):
    """A /stop sent while one closes (the run answers "already stopping") leaves the stop as it was; a holder's
    pipeline closing is a ``link_closed`` step naming the holder; a notice before any stop is no step; the resume
    sends one ``cleared`` update and the snapshot holds no stop."""
    path = _ledger(tmp_path, monkeypatch)
    _write(path, [*UNITS, ("hitl.notice", "human", {"text": "no stop yet"})])
    _commands(path, "/stop", "/stop")
    rows = _write(path, [("pipeline.chain.stopped", "w", {"holder": "w", "by": "human", "groups": ["g"],
                                                          "unopened": [], "committed": []})])
    view, sent = _fold(rows)
    (stop,) = _stops(view.snapshot())
    assert stop.state == "stopping" and [s.kind for s in stop.steps] == ["requested", "accepted", "link_closed"]
    assert stop.steps[2].unit == "w"
    assert [s.state for s in _stops(sent)] == ["requested", "stopping", "stopping"]
    before = len(sent)
    resumed = _write(path, [("run.resume", None, {})])
    sent += view.apply(resumed)
    cleared = _stops(sent[before:])
    assert [(s.state, s.steps) for s in cleared] == [("cleared", [])] and _stops(view.snapshot()) == []


def test_s1_units_ending_and_notices_after_the_stop_ended_are_no_steps(tmp_path, monkeypatch):
    """The steps are what happens while the run closes: once the run's end closed the stop, a unit ending later or
    a notice to the human adds nothing; a /stop after a resume starts a stop again."""
    path = _ledger(tmp_path, monkeypatch)
    _write(path, UNITS)
    _commands(path, "/stop")
    rows = _write(path, [STOPPED, *UNIT_ENDS])
    (stop,) = _stops(_fold(rows)[0].snapshot())
    assert stop.state == "stopped" and [s.kind for s in stop.steps] == ["requested", "accepted", "ended"]
    rows = _write(path, [("run.resume", None, {})])
    rows = _commands(path, "/stop")
    (stop,) = _stops(_fold(rows)[0].snapshot())
    assert stop.state == "stopping" and [s.kind for s in stop.steps] == ["requested", "accepted"]

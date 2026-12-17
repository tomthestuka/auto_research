"""The run view folded from a run's ledger (step 6b, row S1; ``tmp_plan_module_ui_server.md``; contract C).

``ui.server.fold.RunView`` is the UI's only ledger logic: rows in, view updates out (``StreamEvent``s),
the same for a live run and a replay. The ledgers are production's own (main's ruling 10): slow,
``run_research`` on the fixture toolkit with the provider network scripted (``tests/test_spawn.py``'s
scaffold), each scenario one run; quick, production's monitor and cost meter writing priced calls. The fold is checked against production's readers where one exists (the run's
counters, ``monitor.metrics.run_metrics``, for spend).

Rules the fold keeps (main's rulings 2026-12-07): a unit's status is ``not_started`` (opened, no turn),
``working`` (a turn open), ``waiting`` (in a ``wait_for_reply`` call; the root while the human holds its
report), ``filed`` (its last turn filed), ``failed`` (its last turn ended any other way, or its spawn
failed), ``stopped`` (a parent's ``unit.stop``, ``stopped_by`` that parent; a run stop's ``unit.end``,
``stopped_by`` None); the overseer is its own top node, a co-lead under its holder; ``can_steer`` holds for
a team unit not stopped while the run runs; every update's ``seq`` is the ledger sequence of its row; a
batch sends one ``activity`` per instance that wrote in it."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_spawn import _launch, _ledger, _research_run
from tests.ui_server_runs import RUN_ID, human_run as _human_run, priced_ledger, spawn_run as _spawn_run



def _no_text(text: str):
    raise AssertionError(f"this scenario holds no conversation, yet the fold read a text: {text!r}")


def _view(segments=_no_text, alive=True):
    from ui.server.fold import RunView

    return RunView(segments=segments, alive=alive)


def _segments(run_id: str):
    """Production's text-to-segments over the run's receipt store (``run_access``), as the stream binds it."""
    from auto_research import run_access

    lookup = run_access.receipts(run_id)
    return lambda text: run_access.segments(text, lookup)


def _units(events) -> dict[str, Any]:
    """The last unit update per instance."""
    return {e.data.instance: e.data for e in events if e.type == "unit"}


def _folded(rows, segments=_no_text, alive=True):
    view = _view(segments, alive)
    view.apply(rows)
    return view, view.snapshot()


@pytest.mark.slow
def test_the_tree_holds_every_instance_under_its_parent_with_its_status(tmp_path, monkeypatch):
    _view()  # not built: fail before the run
    rows = _spawn_run(tmp_path, monkeypatch)
    _, snapshot = _folded(rows)
    units = _units(snapshot)
    opened = {r["actor"]: r["data"] for r in rows if r["event"] == "unit.spawn"}
    assert set(units) == set(opened), "every instance the ledger opened, and only those"
    for name, unit in units.items():
        assert unit.definition == opened[name]["definition"]
    worker, reviewer, overseer = units["band_worker"], units["reviewer"], units["overseer"]
    assert (worker.parent, worker.kind, worker.model) == ("reviewer", "unit", "analyst/openai_stand_in")
    assert (reviewer.parent, overseer.parent, overseer.kind) == (None, None, "overseer")
    assert worker.status == reviewer.status == "filed"
    assert units["analyst_lead"].status == "not_started", "never briefed"
    assert units["analyst_lead"].parent == opened["analyst_lead"].get("parent")
    order = [e.data.instance for e in snapshot if e.type == "unit"]
    assert all(order.index(u.parent) < order.index(u.instance) for u in units.values() if u.parent), \
        "a parent comes before its children"
    (run,) = [e.data for e in snapshot if e.type == "run"]
    assert run.state == "finished" and not any(u.can_steer for u in units.values())


def _priced_ledger(tmp_path: Path) -> list[dict]:
    return priced_ledger(tmp_path / "monitor.jsonl")


def test_spend_per_unit_and_run_is_what_the_meter_booked(tmp_path):
    """Quick, on a ledger production's monitor and meter wrote with real prices: each unit's spend is
    what ``run_metrics`` counts for its instance, the run's what the meter's total stamped last."""
    from auto_research.monitor.metrics import run_metrics

    rows = _priced_ledger(tmp_path)
    units = _units(_folded(rows)[1])
    counted = run_metrics(rows)["instances"]
    assert counted["worker"]["cost_usd"] > counted["reviewer"]["cost_usd"] > 0, "the calls were priced"
    for name in ("reviewer", "worker", "overseer"):
        assert units[name].cost_usd == pytest.approx(counted[name]["cost_usd"]), name
    view = _view()
    view.apply(rows)
    (run,) = [e.data for e in view.snapshot() if e.type == "run"]
    assert run.cost_usd == pytest.approx(rows[-1]["cost_usd_total"]) and run.cost_usd > 0


@pytest.mark.slow
def test_a_prefix_shows_the_run_as_it_stood(tmp_path, monkeypatch):
    """Folded up to the reviewer's ``wait_for_reply`` call: the reviewer waits, its child works and can
    be steered; a ledger cut there whose process is gone reads ``died``."""
    _view()
    rows = _spawn_run(tmp_path, monkeypatch)
    wait = next(i for i, r in enumerate(rows) if r["event"].endswith(".tool_call")
                and r["actor"] == "reviewer" and r["data"].get("tool") == "wait_for_reply")
    started = next(i for i, r in enumerate(rows) if r["event"] == "unit.turn.start" and r["actor"] == "band_worker")
    cut = max(wait, started)
    ended = next(i for i, r in enumerate(rows) if r["event"] == "unit.turn.end" and r["actor"] == "band_worker")
    assert ended > cut, "premise: the worker still works at the cut"
    view, snapshot = _folded(rows[: cut + 1])
    units = _units(snapshot)
    assert units["reviewer"].status == "waiting" and units["band_worker"].status == "working"
    assert units["band_worker"].can_steer and not units["overseer"].can_steer
    (run,) = [e.data for e in snapshot if e.type == "run"]
    assert run.state == "running"
    (died,) = [e.data for e in view.set_alive(False) if e.type == "run"]
    assert died.state == "died"
    assert not any(u.can_steer for u in _units(view.snapshot()).values()), "nothing to steer in a dead run"


@pytest.mark.slow
def test_any_cut_of_the_rows_folds_to_the_same_view_and_every_seq_is_its_rows(tmp_path, monkeypatch):
    _view()
    rows = _spawn_run(tmp_path, monkeypatch)
    sequences = {r["sequence"] for r in rows}
    _, whole = _folded(rows)
    for size in (1, 7, 100):
        view = _view()
        seen = []
        for start in range(0, len(rows), size):
            seen += view.apply(rows[start: start + size])
        assert view.snapshot() == whole, size
        assert [e.seq for e in seen] == sorted(e.seq for e in seen) and {e.seq for e in seen} <= sequences
        assert view.seq == rows[-1]["sequence"]


@pytest.mark.slow
def test_a_batch_sends_one_activity_per_unit_that_wrote_in_it(tmp_path, monkeypatch):
    _view()
    rows = _spawn_run(tmp_path, monkeypatch)
    turn = [r for r in rows if r["actor"] == "band_worker"]
    batch = rows[rows.index(turn[0]): rows.index(turn[-1]) + 1]
    events = _view().apply(batch)
    activity = [e.data for e in events if e.type == "activity" and e.data.instance == "band_worker"]
    assert len(activity) == 1 and activity[0].seq == turn[-1]["sequence"]


@pytest.mark.slow
def test_a_childs_failure_and_a_parents_stop_show_on_its_box(tmp_path, monkeypatch):
    """The reviewer spawns two children: one whose model call fails (its recorded failure), one that
    files and is then stopped by the reviewer (``stop``); the reviewer files."""
    from tests.invariants.drivers import CLAIM, report_content
    from tests.invariants.test_drivers import _bad_request

    _view()
    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    reviewer_net.load([
        ("spawn", {"definition": "reviewer", "name": "broken", "brief": "Review the band ratio study."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("spawn", {"definition": "reviewer", "name": "done_one", "brief": "Review the band ratio study."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("stop", {"child": "done_one"}),
        ("write_report", {"content": report_content("reviewer", claim=CLAIM)}),
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([_bad_request(),
                    ("write_report", {"content": report_content("reviewer", claim=CLAIM)}),
                    ("turn_end", {"summary": "filed"})])
    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))
    rows = _ledger(tmp_path)
    assert [r for r in rows if r["event"] == "unit.stop"], "the stop ran"
    units = _units(_folded(rows)[1])
    assert units["broken"].status == "failed" and units["broken"].stopped_by is None
    assert (units["done_one"].status, units["done_one"].stopped_by) == ("stopped", "reviewer")
    assert units["reviewer"].status == "filed"


@pytest.mark.slow
def test_the_humans_conversation_holds_the_question_the_report_and_the_replies(tmp_path, monkeypatch):
    rows = _human_run(tmp_path, monkeypatch)
    segments = _segments(RUN_ID)
    asked = next(r for r in rows if r["event"] == "channel.message" and r["data"].get("to") == "human")
    sent = next(r for r in rows if r["event"] == "run.human.sent")
    query_id = asked["data"]["query_id"]
    entries = {e.data.seq: e.data for e in _folded(rows, segments)[1] if e.type == "conversation"}
    question = entries[asked["sequence"]]
    assert (question.kind, question.sender, question.query_id, question.open) == ("question", "reviewer", query_id, False)
    assert "".join(s.text for s in question.text if s.type == "plain") == asked["data"]["text"]
    replies = [e for e in entries.values() if e.kind == "reply"]
    assert [(r.query_id, r.sender) for r in replies][0] == (query_id, "human")
    report = next(e for e in entries.values() if e.kind == "report")
    assert report.query_id == sent["data"]["query"]["id"] and report.open is False and report.sender == "reviewer"
    assert [e.seq for e in entries.values()] == sorted(entries), "entries keep their ledger order"
    # Cut before the human answered the report: it is open, and its asker waits on the human.
    cut = rows[: rows.index(sent) + 1]
    view, snapshot = _folded(cut, segments)
    assert next(e.data for e in snapshot if e.type == "conversation" and e.data.kind == "report").open is True
    assert _units(snapshot)["reviewer"].status == "waiting"


@pytest.mark.slow
def test_a_question_reads_open_until_its_reply_and_the_reply_names_its_front_end(tmp_path, monkeypatch):
    rows = _human_run(tmp_path, monkeypatch)
    segments = _segments(RUN_ID)
    asked = next(r for r in rows if r["event"] == "channel.message" and r["data"].get("to") == "human")
    answered = next(r for r in rows if r["event"] == "channel.reply")
    view = _view(segments)
    view.apply(rows[: rows.index(asked) + 1])
    (question,) = [e.data for e in view.snapshot() if e.type == "conversation" and e.data.kind == "question"]
    assert question.open is True
    closing = view.apply(rows[rows.index(asked) + 1: rows.index(answered) + 1])
    updated = [e.data for e in closing if e.type == "conversation" and e.data.seq == asked["sequence"]]
    assert updated and updated[-1].open is False, "the question's own entry is sent again, closed"
    reply = next(e.data for e in closing if e.type == "conversation" and e.data.kind == "reply")
    assert reply.source in ("ui", "telegram", "cli") and json.dumps(reply.model_dump())


@pytest.mark.slow
def test_a_unit_still_working_when_the_run_ends_reads_stopped(tmp_path, monkeypatch):
    """The reviewer spawns a worker and files once the worker's model call runs, without waiting for it;
    the unattended run ends while that call still runs (a cancelled turn writes no turn end): the worker reads ``stopped``, by nobody."""
    from tests.invariants.drivers import CLAIM, report_content

    reviewer_net, child_net, _product, run_id = _research_run(tmp_path, monkeypatch)
    calling = asyncio.Event()

    async def write(sent):  # the reviewer files only once the worker's model call runs (the premise)
        await calling.wait()
        return ("write_report", {"content": report_content("reviewer", claim=CLAIM)})

    reviewer_net.load([
        ("spawn", {"definition": "analyst", "name": "slow_worker", "brief": "Tabulate the band ratios."}),
        write,
        ("turn_end", {"summary": "filed"}),
    ])

    async def hold(sent):
        calling.set()
        await asyncio.Event().wait()

    child_net.load([hold])
    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))
    rows = _ledger(tmp_path)
    (end,) = [r["data"] for r in rows if r["event"] == "unit.end" and r["actor"] == "slow_worker"]
    assert end["reason"] == "the run ended" and not [
        r for r in rows if r["event"] == "unit.turn.end" and r["actor"] == "slow_worker"], "premise"
    worker = _units(_folded(rows)[1])["slow_worker"]
    assert (worker.status, worker.stopped_by) == ("stopped", None)
    # The stream folds a run not running with its process gone (review S1d0c F1): the same units.
    assert _units(_folded(rows, alive=False)[1]) == _units(_folded(rows)[1])


@pytest.mark.slow
def test_a_report_reads_open_only_while_the_run_runs(tmp_path, monkeypatch):
    """Cut after the report was sent to the human: open while the process lives; once it is gone (no end
    line), the entry is re-sent closed, and back open if the process lives again (a resume)."""
    rows = _human_run(tmp_path, monkeypatch)
    sent = next(r for r in rows if r["event"] == "run.human.sent")
    view = _view(_segments(RUN_ID))
    view.apply(rows[: rows.index(sent) + 1])
    report = lambda events: [e.data for e in events if e.type == "conversation" and e.data.kind == "report"]
    assert report(view.snapshot())[-1].open is True
    closed = report(view.set_alive(False))
    assert closed and closed[-1].open is False and report(view.snapshot())[-1].open is False
    assert report(view.set_alive(True))[-1].open is True


@pytest.mark.slow
def test_a_dead_runs_working_units_read_stopped_until_it_lives_again(tmp_path, monkeypatch):
    """A run whose process was killed writes no ``unit.end``: while it reads dead, a unit working or waiting
    reads ``stopped`` by nobody; alive again (a resume), it reads as its rows left it."""
    rows = _spawn_run(tmp_path, monkeypatch)
    wait = next(i for i, r in enumerate(rows) if r["event"].endswith(".tool_call")
                and r["actor"] == "reviewer" and r["data"].get("tool") == "wait_for_reply")
    started = next(i for i, r in enumerate(rows) if r["event"] == "unit.turn.start" and r["actor"] == "band_worker")
    view = _view()
    view.apply(rows[: max(wait, started) + 1])
    before = _units(view.snapshot())
    dead = _units(view.set_alive(False))
    assert (dead["band_worker"].status, dead["band_worker"].stopped_by) == ("stopped", None)
    # Only a unit working or waiting reads stopped (review S1d0c F2).
    others = {name: unit.status for name, unit in before.items() if unit.status not in ("working", "waiting")}
    assert others, "premise: a unit neither working nor waiting at the cut"
    assert {name: _units(view.snapshot())[name].status for name in others} == others
    assert dead["reviewer"].status == "stopped" and _units(view.snapshot())["band_worker"].status == "stopped"
    alive = _units(view.set_alive(True))
    assert alive["band_worker"].status == "working" and alive["reviewer"].status == "waiting"


@pytest.mark.slow
def test_once_the_run_has_an_end_row_liveness_changes_no_unit(tmp_path, monkeypatch):
    """Guard (row S1d, added after its code): a view built for a process found gone reads the working
    worker stopped (dead) until the run's end row arrives, which ends "dead"; the view then reads as one
    built alive, so the end row re-sends the worker (a cut whose units wrote no end line)."""
    rows = _spawn_run(tmp_path, monkeypatch)
    started = next(i for i, r in enumerate(rows) if r["event"] == "unit.turn.start" and r["actor"] == "band_worker")
    end = next(r for r in rows if r["event"] == "run.end")
    from ui.server.fold import RunView

    views = {alive: RunView(segments=_no_text, alive=alive) for alive in (True, False)}
    for view in views.values():
        view.apply(rows[: started + 1])
    assert _units(views[False].snapshot())["band_worker"].status == "stopped", "premise: dead reads stopped"
    for view in views.values():
        view.apply([end])
    assert _units(views[False].snapshot()) == _units(views[True].snapshot())
    assert _units(views[False].snapshot())["band_worker"].status == "working"


@pytest.mark.slow
def test_the_runs_end_row_resends_the_report_it_leaves_unanswered_closed(tmp_path, monkeypatch):
    """Guard (S0b1c review F3: a mutation passed every test): the ledger cut after the report was sent, then
    the run's own end row (as when the run stopped before the human answered): the report's entry is sent
    again in that batch, closed."""
    rows = _human_run(tmp_path, monkeypatch)
    sent = next(r for r in rows if r["event"] == "run.human.sent")
    end = next(r for r in rows if r["event"] == "run.end")
    view = _view(_segments(RUN_ID))
    view.apply(rows[: rows.index(sent) + 1])
    closing = [e.data for e in view.apply([end]) if e.type == "conversation" and e.data.kind == "report"]
    assert closing and closing[-1].open is False and closing[-1].seq == sent["sequence"]


@pytest.mark.slow
def test_the_run_end_line_decides_the_state_and_a_refused_attempt_changes_nothing(tmp_path, monkeypatch):
    """A finished run's last line is ``run.end {status: finished}``; a resume of it is refused and writes
    ``run.end {status: refused}``, which leaves the run as its last other end says (``run_access.run_summary``
    reads it so too); the ledger cut before its ``run.end`` is a run whose process holds it (running) or that
    died, whatever earlier lines (``run.finish``) it holds."""
    from auto_research import run_access
    from auto_research.graph.runtime import ResumeRefused
    from auto_research.monitor.events import read_rows
    from tests.ui_server_runs import _ledger_options

    rows = _spawn_run(tmp_path, monkeypatch)
    assert rows[-1]["event"] == "run.end" and rows[-1]["data"]["status"] == "finished", "premise"
    with pytest.raises(ResumeRefused):
        asyncio.run(_launch(None, RUN_ID, tmp_path, resume=True, **_ledger_options()))
    rows = list(read_rows(run_access.ledger_path(RUN_ID)))
    assert [r["data"]["status"] for r in rows if r["event"] == "run.end"] == ["finished", "refused"], "premise"
    view, snapshot = _folded(rows)
    view.set_alive(False)
    (run,) = [e.data for e in view.snapshot() if e.type == "run"]
    assert run.state == "finished" == run_access.run_summary(RUN_ID).state
    end = max(i for i, r in enumerate(rows) if r["event"] == "run.end" and r["data"]["status"] == "finished")
    cut = rows[:end]
    assert any(r["event"] == "run.finish" for r in cut), "premise: the cut keeps the run's finish line"
    view = _view()
    view.apply(cut)
    assert [e.data.state for e in view.snapshot() if e.type == "run"] == ["running"]
    assert [e.data.state for e in view.set_alive(False) if e.type == "run"] == ["died"]


@pytest.mark.slow
def test_a_refused_resume_reads_in_the_thread_as_the_runs_own_notice(tmp_path, monkeypatch):
    """A resume production refuses writes ``run.resume.refused``; the thread shows it as a ``run`` notice marked
    ``refused`` (the web ends its "Resuming…" wait on that mark, never on the words), the run's own summary as
    its text, and none for a run that was never refused."""
    from auto_research import run_access
    from auto_research.graph.runtime import ResumeRefused
    from auto_research.monitor.events import read_rows
    from tests.ui_server_runs import _ledger_options

    rows = _spawn_run(tmp_path, monkeypatch)
    assert not [e for e in _folded(rows)[1] if e.type == "conversation" and e.data.run == "refused"], "premise"
    with pytest.raises(ResumeRefused):
        asyncio.run(_launch(None, RUN_ID, tmp_path, resume=True, **_ledger_options()))
    rows = list(read_rows(run_access.ledger_path(RUN_ID)))
    (refused,) = [r for r in rows if r["event"] == "run.resume.refused"]
    notices = [e.data for e in _folded(rows)[1] if e.type == "conversation" and e.data.kind == "notice"]
    (notice,) = [n for n in notices if n.run == "refused"]
    assert (notice.seq, notice.sender, notice.command) == (refused["sequence"], "run", None)
    assert "".join(s.text for s in notice.text) == refused["summary"] and "Resume refused" in refused["summary"]


#: Ledgers by their run lines (``("end", status)`` a ``run.end``; a ``status`` None writes none): a finished
#: run; a refused resume of it; a stopped run resumed and still going, or ending again; a resume refused
#: after its own preflight rows; a resume that died wiring, before its ``run.resume``; a launch refused before
#: ``run.start``; a started run whose later attempts were all refused; an end with no status; a run killed
#: after the lines that decided its state before row L, before its ``run.end``.
END_LEDGERS = {
    "finished": ["run.start", "unit.spawn", ("end", "finished")],
    "refused_resume": ["run.start", ("end", "finished"), "preflight.check", ("end", "refused")],
    "resumed": ["run.start", ("end", "stopped"), "unit.spawn", "run.resume", "unit.turn.start"],
    "resumed_and_failed": ["run.start", ("end", "stopped"), "run.resume", ("end", "failed")],
    "died_wiring_a_resume": ["run.start", ("end", "stopped"), "unit.spawn"],
    "refused_at_launch": ["preflight.check", ("end", "refused")],
    "started_then_refused": ["run.start", "unit.spawn", ("end", "refused"), ("end", "refused")],
    "no_status": ["run.start", ("end", None)],
    "killed_before_its_end": ["run.start", "run.interrupted", "run.error", "run.finish"],
}


@pytest.mark.parametrize("name", sorted(END_LEDGERS))
def test_every_cut_of_a_ledger_reads_the_state_run_summary_reads(name, tmp_path, monkeypatch):
    """Guard (row S1b, added after its code): every prefix of each ledger, folded row by row by one view
    built not alive, reads the state ``run_access.run_summary`` reads from that prefix with no process
    holding the lock; built alive, it reads ``running`` wherever that state is ``died``, else the same."""
    from auto_research import run_access
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    ledger = run_access.ledger_path(RUN_ID)
    ledger.parent.mkdir(parents=True)
    rows = []
    for seq, line in enumerate(END_LEDGERS[name], start=1):
        event, data = (line, {}) if isinstance(line, str) else (
            "run.end", {} if line[1] is None else {"status": line[1]})
        rows.append({"sequence": seq, "event": event, "team": "run", "actor": "run", "data": data,
                     "created_at": f"2026-12-07T00:00:{seq:02d}Z"})
    views = {alive: _view(alive=alive) for alive in (True, False)}
    for cut in range(1, len(rows) + 1):
        ledger.write_text("".join(json.dumps(r) + "\n" for r in rows[:cut]), encoding="utf-8")
        summary = run_access.run_summary(RUN_ID).state
        for view in views.values():
            view.apply(rows[cut - 1: cut])
        states = {alive: [e.data.state for e in view.snapshot() if e.type == "run"] for alive, view in views.items()}
        assert states[False] == [summary], (cut, rows[cut - 1]["event"])
        assert states[True] == ["running" if summary == "died" else summary], cut


def test_the_folds_run_line_names_are_productions():
    """Guard (row S1b review F5): the fold imports nothing from the runtime, so its copies of the run's line
    names and deciding statuses are pinned here to production's."""
    from auto_research.graph.router import RUN_START
    from auto_research.monitor.events import END_STATUSES, RUN_END
    from ui.server import fold

    assert (fold.RUN_END, fold.RUN_START) == (RUN_END, RUN_START)
    assert fold.END_STATES == set(END_STATUSES) - {"refused"}
    assert fold.LAUNCH_ENDED == {"refused", "failed"} <= set(END_STATUSES)


def test_the_folds_copies_of_the_pipelines_and_the_channels_names_are_productions():
    """Guard (review F6): every line name, role and command name the fold copies from production is pinned to
    production's constant, or to what production's own code writes where it names none."""
    from auto_research.hitl.commands import _known_commands
    from auto_research.hitl.router import ANSWER_PREFIX, HUMAN, QUERY_CLOSED
    from auto_research.run_control import ANNOUNCEMENT
    from auto_research.units.pipeline import CHAIN_STOPPED, FILING_EVENT, LINK_OPEN, REOPEN_EVENT
    from ui.server import fold

    assert (fold.LINK_OPEN, fold.LINK_REOPEN, fold.CHAIN_STOPPED, fold.FILING_EVENT) == (
        LINK_OPEN, REOPEN_EVENT, CHAIN_STOPPED, FILING_EVENT)
    assert (fold.HUMAN, fold.ANSWER_PREFIX, fold.QUESTION_CLOSERS) == (HUMAN, ANSWER_PREFIX, QUERY_CLOSED)
    # the typed commands, and the announcement every front-end records (module announce: no typed command)
    assert fold.COMMANDS == {name.lstrip("/").split()[0] for name, _ in _known_commands()} | {fold.ANNOUNCE}
    assert fold.HUMAN_PUTS == {"steer", ANNOUNCEMENT}


def test_the_folds_preflight_and_coder_names_are_what_productions_code_writes(tmp_path, monkeypatch):
    """Guard (review F6): production's checklist writes ``preflight.<check>`` and ``preflight.summary``; the coder
    runtimes book their calls under ``coder``, the model registry's role of that name, which the fold excludes from
    a unit's model."""
    from tests.test_ui_server_launch_nav import _checklist, _ledger
    from ui.server import fold

    rows = _checklist(_ledger(tmp_path, monkeypatch), [("config_keys", lambda: None)])
    events = [row["event"] for row in rows]
    assert events == [f"{fold.PREFLIGHT_PREFIX}config_keys", fold.PREFLIGHT_SUMMARY]
    from auto_research.models import load_registry

    assert fold.CODER_ROLE in load_registry().config.roles


def test_rows_the_fold_does_not_know_change_nothing():
    """Guard: a row of an event the fold does not read, or with no data, sends no update but moves ``seq``."""
    view = _view()
    view.apply([{"sequence": 2, "event": "run.start", "team": "run", "data": {}}])  # before it, any row is the launch's
    assert view.apply([{"sequence": 3, "event": "store.reconcile", "team": "run", "data": {"x": 1}},
                       {"sequence": 4, "event": "unit.turn.start", "team": "run"}]) == []
    assert view.seq == 4

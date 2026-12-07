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

#: A test reading a reply's front-end, which the ledger names once contract A's socket records it.
NEEDS_A = pytest.mark.xfail(strict=True, reason="row S1, after contract A records a reply's source (ui_runtime rows U/H)")


def _no_text(text: str):
    raise AssertionError(f"this scenario holds no conversation, yet the fold read a text: {text!r}")


def _view(segments=_no_text):
    from ui.server.fold import RunView

    return RunView(segments=segments)


def _segments(run_id: str):
    """Production's text-to-segments over the run's receipt store (``run_access``), as the stream binds it."""
    from auto_research import run_access

    lookup = run_access.receipts(run_id)
    return lambda text: run_access.segments(text, lookup)


def _units(events) -> dict[str, Any]:
    """The last unit update per instance."""
    return {e.data.instance: e.data for e in events if e.type == "unit"}


def _folded(rows, segments=_no_text):
    view = _view(segments)
    view.apply(rows)
    return view, view.snapshot()


def _spawn_run(tmp_path, monkeypatch) -> list[dict]:
    """The reviewer spawns ``band_worker``, waits, and files; the worker runs a toolkit tool and files.
    The worker's first call waits until the reviewer has asked for ``wait_for_reply``, so a cut at the
    reviewer's wait finds the worker still working (by construction)."""
    from tests.invariants.drivers import handles_in, handles_shown, report_content, tool_named
    from tests.fixtures.store_records import RECORD as STORE_RECORD

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    brief = f"Run the band position-angle summary on {product} and report the band ratio it returns."
    waiting = asyncio.Event()

    def wait(sent):
        waiting.set()
        return ("wait_for_reply", {"timeout_s": 120})

    async def run_tool(sent):
        await waiting.wait()
        return (tool_named(sent, "band_pa_summary"), {"csv_path": str(product), "src": dict(STORE_RECORD)})

    reviewer_net.load([
        ("spawn", {"definition": "analyst", "name": "band_worker", "brief": brief}),
        wait,
        lambda sent: ("write_report", {"content": report_content(
            "reviewer", claim=f"The band ratio is {{{{{handles_in(sent.user_text(), 'band_worker', 'r')[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([
        run_tool,
        lambda sent: ("write_report", {"content": report_content(
            "worker", claim=f"The band ratio is {{{{{handles_shown(sent, 'band_worker', 'r')[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))
    return _ledger(tmp_path)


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
    """A ledger production's monitor and cost meter write: three instances opened (a root, its child,
    the overseer), priced calls booked to each under its turn's instance (``CURRENT_INSTANCE``), as a
    run's provider calls are. The scripted runs above price nothing (their models are stand-ins)."""
    from auto_research.models.types import ModelUsage, RoleModelConfig
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import CURRENT_INSTANCE, read_rows
    from auto_research.observability.costs import CostMeter

    async def write() -> None:
        monitor = RunMonitor(run_id="priced", jsonl_path=tmp_path / "monitor.jsonl")
        meter = CostMeter(run_id="priced", monitor=monitor)
        monitor.cost_meter = meter
        await monitor.open_instance("reviewer", definition="reviewer")
        await monitor.open_instance("worker", definition="analyst", parent="reviewer", call="c1",
                                    model="analyst/sonnet")
        await monitor.open_instance("overseer", definition="overseer")
        config = RoleModelConfig(name="sonnet", provider="anthropic", model="claude-sonnet-4-5")
        for instance, tokens in (("reviewer", 1000), ("worker", 3000), ("overseer", 500), ("worker", 7000)):
            token = CURRENT_INSTANCE.set(instance)
            try:
                await meter.record_call("analyst", config, ModelUsage(input_tokens=tokens, output_tokens=tokens // 10))
            finally:
                CURRENT_INSTANCE.reset(token)

    asyncio.run(write())
    return list(read_rows(tmp_path / "monitor.jsonl"))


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


def _human_run(tmp_path, monkeypatch) -> list[dict]:
    """The reviewer asks the human a question and waits for the reply; it files; the router sends its
    report; the human ends the run."""
    from tests.doubles import ScriptedHuman
    from tests.invariants.drivers import CLAIM, report_content

    reviewer_net, _child_net, _product, run_id = _research_run(tmp_path, monkeypatch)
    reviewer_net.load([
        ("message", {"to": "human", "text": "Which energy band should the ratio use?"}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("write_report", {"content": report_content("reviewer", claim=CLAIM)}),
        ("turn_end", {"summary": "filed"}),
    ])
    human = ScriptedHuman(["Use the 2-8 keV band.", "done"])
    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human=human), timeout=300))
    assert not human.errors
    return _ledger(tmp_path)


@pytest.mark.slow
def test_the_humans_conversation_holds_the_question_the_report_and_the_replies(tmp_path, monkeypatch):
    rows = _human_run(tmp_path, monkeypatch)
    segments = _segments("spawn-run")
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
@NEEDS_A
def test_a_question_reads_open_until_its_reply_and_the_reply_names_its_front_end(tmp_path, monkeypatch):
    rows = _human_run(tmp_path, monkeypatch)
    segments = _segments("spawn-run")
    asked = next(r for r in rows if r["event"] == "channel.message" and r["data"].get("to") == "human")
    answered = next(r for r in rows if r["event"] == "channel.reply")
    view = _view(segments)
    view.apply(rows[: rows.index(asked) + 1])
    (question,) = [e.data for e in view.snapshot() if e.type == "conversation"]
    assert question.open is True
    closing = view.apply(rows[rows.index(asked) + 1: rows.index(answered) + 1])
    updated = [e.data for e in closing if e.type == "conversation" and e.data.seq == asked["sequence"]]
    assert updated and updated[-1].open is False, "the question's own entry is sent again, closed"
    reply = next(e.data for e in closing if e.type == "conversation" and e.data.kind == "reply")
    assert reply.source in ("ui", "telegram", "cli") and json.dumps(reply.model_dump())


@pytest.mark.slow
@pytest.mark.xfail(strict=True, reason="row S1c: a unit working when the run ended reads stopped (main's ruling 4)")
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


@pytest.mark.slow
@pytest.mark.xfail(strict=True, reason="row S1c: a question reads open only while the run runs (main's ruling 6)")
def test_a_report_reads_open_only_while_the_run_runs(tmp_path, monkeypatch):
    """Cut after the report was sent to the human: open while the process lives; once it is gone (no end
    line), the entry is re-sent closed, and back open if the process lives again (a resume)."""
    rows = _human_run(tmp_path, monkeypatch)
    sent = next(r for r in rows if r["event"] == "run.human.sent")
    view = _view(_segments("spawn-run"))
    view.apply(rows[: rows.index(sent) + 1])
    report = lambda events: [e.data for e in events if e.type == "conversation" and e.data.kind == "report"]
    assert report(view.snapshot())[-1].open is True
    closed = report(view.set_alive(False))
    assert closed and closed[-1].open is False and report(view.snapshot())[-1].open is False
    assert report(view.set_alive(True))[-1].open is True


def test_rows_the_fold_does_not_know_change_nothing():
    """Guard: a row of an event the fold does not read, or with no data, sends no update but moves ``seq``."""
    view = _view()
    assert view.apply([{"sequence": 3, "event": "store.reconcile", "team": "run", "data": {"x": 1}},
                       {"sequence": 4, "event": "unit.turn.start", "team": "run"}]) == []
    assert view.seq == 4

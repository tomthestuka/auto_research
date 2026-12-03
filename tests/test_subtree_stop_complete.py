"""A stop completed at a resume, its pieces (row S5 of the subtree-stop plan; main's rulings Q2-Q4).

Quick, on production's functions over a ledger as a killed run left it: a coding group is in its holder's
subtree by the ledger alone (``units.run.stopped_set``); a stopped, unwired instance keeps its address on the
channel and nothing reaches it (``SeatRouter.register_stopped``); a stopped holder's open links close from the
ledger and git alone, a landed one committed with its ``commit`` receipt minted once, another ``stopped`` with
the patch the launch saved, each group ended, no line written as the holder, nothing done twice
(``units.pipeline.Pipeline.close_stopped``, on the fixture toolkit as a real git checkout).
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from tests.fixtures import toolkit as fixture

LEAD, HOLDER = "analyst_lead", "worker"


def _row(seq, event, actor, **data):
    return {"event": event, "actor": actor, "sequence": seq, "data": data}


def test_a_holders_coding_group_is_in_its_open_stops_subtree():
    """An open stop of a holder covers the coding groups its links opened (their parent pointer is the
    holder's ``pipeline.link.open``), with no instance table."""
    from auto_research.units.run import stopped_set

    rows = [_row(1, "unit.spawn", HOLDER, instance=HOLDER, parent=LEAD, call="c1"),
            _row(2, "pipeline.link.open", HOLDER, group=f"{HOLDER}/c2", brief_id="spec1", toolkit="t"),
            _row(3, "pipeline.link.open", "peer", group="peer/c3", brief_id="spec1", toolkit="t"),
            _row(4, "unit.stop", f"{HOLDER}/c2", instance=f"{HOLDER}/c2", by=LEAD, child=HOLDER, call="s1")]
    assert set(stopped_set(rows)) == {HOLDER, f"{HOLDER}/c2"}


def test_a_stopped_unwired_instance_keeps_its_address_and_nothing_reaches_it():
    """``register_stopped``: the name stays in the directory, its state names who stopped it, a text to it
    is refused naming them, a restart starts nothing; a live seat already registered is kept."""
    from auto_research.hitl.router import SeatRouter
    from auto_research.run_control import RunControl

    async def go():
        control = RunControl()
        router = SeatRouter(control)
        live = type("Seat", (), {"agent_key": "peer", "stopped_by": None})()
        router.register("peer", live)
        router.register_stopped(HOLDER, LEAD, role="analyst")
        router.register_stopped("peer", LEAD)
        router.restart(HOLDER)
        sent = await router.send("peer", HOLDER, "Are you done?")
        return router, sent, control

    router, (text, error), control = asyncio.run(go())
    assert HOLDER in router.directory("peer") and router.seat("peer").stopped_by is None
    assert router.state(HOLDER) == f"stopped by {LEAD}"
    assert error and f"{HOLDER} was stopped by {LEAD}" in text
    assert not control.peek_inbox(HOLDER)


def test_a_resumed_registry_wires_no_stopped_instance_and_keeps_its_table_entry():
    """``Spawner.restore`` over a ledger where the reviewer's stop of its starting seat ``analyst_lead`` (and
    the child under it) is open: neither is wired (no unit, no life task, nothing admitted), both are in the
    table and marked stopped by the reviewer, the parent keeps them as children, the channel keeps their
    addresses; a job the stopped child asked is never re-issued."""
    from types import SimpleNamespace

    from auto_research.hitl.router import SeatRouter
    from auto_research.run_control import RunControl
    from auto_research.units.definitions import definition_of
    from auto_research.units.run import Run
    from auto_research.units.seats import add_seat
    from auto_research.units.spawn import Spawner

    run_id = "s5-restore"
    for name in (LEAD, HOLDER):
        add_seat(run_id, name, definition_of("analyst"))

    async def go():
        control = RunControl()
        router = SeatRouter(control)
        spawner = Spawner(Run.from_config(), SimpleNamespace(run_id=run_id, monitor=None, run_control=control,
                                                             router=router))
        spawner.run.start(definition_of("reviewer"), instance="reviewer")
        rows = [_row(1, "unit.spawn", "reviewer", instance="reviewer", parent=None, call=None),
                _row(2, "unit.spawn", LEAD, instance=LEAD, parent="reviewer", call=None),
                _row(3, "unit.spawn", HOLDER, instance=HOLDER, parent=LEAD, call="c1"),
                _row(4, "spawn.task", HOLDER, instance=HOLDER, key="brief/1", n=1, source=HOLDER,
                     task_receipt="lead:i1", parent=LEAD),
                _row(5, "job.task", HOLDER, job=f"{HOLDER}/c2", **{"from": HOLDER}, to="librarian_io"),
                _row(6, "unit.stop", HOLDER, instance=HOLDER, by="reviewer", child=LEAD, call="s1")]
        await spawner.restore(rows)
        await spawner.resume_children()
        return spawner, router

    spawner, router = asyncio.run(asyncio.wait_for(go(), timeout=60))
    for name in (LEAD, HOLDER):
        child = spawner.children[name]
        assert (child.status, child.stopped_by, child.unit, child.task) == ("stopped", "reviewer", None, None)
        assert name in spawner.run.instances and name not in spawner.units
        assert spawner.stopped_by(name) == "reviewer" and router.state(name) == "stopped by reviewer"
    assert spawner.run.instances[HOLDER].parent == LEAD and spawner.children[LEAD].parent == "reviewer"
    (job,) = spawner.jobs.values()
    assert (job.status, job.task) == ("stopped", None)


def test_the_answer_turn_a_kill_left_open_ends_at_the_resume_and_frees_its_unit(tmp_path):
    """Q3 after a kill: the librarian, restored from a ledger where its answer turn to a stopped unit's job
    started and never ended, reads that turn as the one the run stopped in; once the stop's completion ends
    it on the ledger (``unit.turn.end`` outcome ``stopped``), the turn is no longer its unfinished one, so a
    later job does not wait for it; a second end is never written."""
    from auto_research.agents.roles import UNIT_CLASSES
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import read_rows
    from auto_research.units.spawn import Job, Spawner

    path = tmp_path / "monitor.jsonl"
    librarian = UNIT_CLASSES["librarian_io"](monitor=RunMonitor(jsonl_path=path, run_id="r"))
    librarian.agent_key = "librarian_io"
    job = Job(id=f"{HOLDER}/c2", requester=HOLDER, receiver="librarian_io", status="stopped")
    librarian.restore([_row(1, "unit.turn.start", "librarian_io", key=job.key, turn="librarian_io#1", action="job")])
    assert librarian.unfinished_turn() is not None
    spawner = Spawner.__new__(Spawner)
    spawner.units = {"librarian_io": librarian}

    async def go():
        first = await spawner._end_answer_turn(job, LEAD)
        await asyncio.wait_for(librarian.after_unfinished(), timeout=5)
        return first, await spawner._end_answer_turn(job, LEAD)

    assert asyncio.run(go()) == (True, False)
    ends = [r["data"] for r in read_rows(path) if r["event"] == "unit.turn.end"]
    assert [(e["key"], e["outcome"], e["by"]) for e in ends] == [(job.key, "stopped", LEAD)]
    assert librarian.unfinished_turn() is None


def test_a_stopped_holders_open_links_close_from_the_ledger_and_git_once(tmp_path, monkeypatch):
    """Two links of a stopped holder open on the ledger: one whose landing's intent names a commit the
    authoring branch holds closes committed, its ``commit`` receipt minted once; the other closes
    ``stopped`` naming the patch the launch saved. Each group ends ``stopped by`` its stopper; no line names
    the holder as its actor; run again over the ledger it wrote, it closes nothing."""
    from auto_research import toolkit_contract
    from auto_research.config_paths import CONFIG_DIR_ENV
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import read_rows
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir
    from auto_research.units.pipeline import Pipeline

    root = fixture.build_toolkit(tmp_path / "toolkit", env_base=Path(sys.prefix).name)
    config = fixture.write_config(tmp_path / "config", root, analysis_prefix=Path(sys.prefix))
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
    toolkit_contract.reset()
    try:
        base = fixture.git(root, "rev-parse", "HEAD").strip()
        (root / "landed.txt").write_text("landed\n", encoding="utf-8")
        fixture.git(root, "add", "landed.txt")
        fixture.git(root, "commit", "-q", "-m", "landed")
        sha = fixture.git(root, "rev-parse", "HEAD").strip()
        landed, cut = f"{HOLDER}/c1", f"{HOLDER}/c2"
        kit = fixture.TOOLKIT_NAME
        path = tmp_path / "monitor.jsonl"
        rows = [_row(1, "pipeline.link.open", HOLDER, group=landed, brief_id="spec1", toolkit=kit),
                _row(2, "pipeline.link.open", HOLDER, group=cut, brief_id="spec2", toolkit=kit),
                _row(3, "coder.session_start", "coder", group=landed, tool="band_totals", base=base),
                _row(4, "coder.session_start", "coder", group=cut, tool="band_peaks", base=base),
                _row(5, "pipeline.land.intent", "coder", group=landed, sha=sha),
                _row(6, "unit.stop", landed, instance=landed, by=LEAD, child=HOLDER, call="s1"),
                _row(7, "unit.stop", cut, instance=cut, by=LEAD, child=HOLDER, call="s1"),
                _row(8, "unit.stop", HOLDER, instance=HOLDER, by=LEAD, child=HOLDER, call="s1"),
                _row(9, "pipeline.session.pruned", None, branch="ar/r/worker_c2", patch="/saved/worker_c2.patch")]
        path.write_text("".join(json.dumps({**r, "run_id": "r"}) + "\n" for r in rows), encoding="utf-8")

        async def close(read):
            monitor = RunMonitor(jsonl_path=path, run_id="r")
            return await Pipeline.close_stopped(read, LEAD, holder=HOLDER, monitor=monitor, run_id="r",
                                                source=HOLDER)

        closed = asyncio.run(close(rows[:8]))  # the rows the resume read, before the launch's prune
        written = [r for r in read_rows(path) if r["sequence"] > 9]
        assert closed == [landed, cut]
        records = {r["data"]["group"]: r["data"] for r in written if r["event"] == "analyst.tool.link_record"}
        assert (records[landed]["status"], records[landed]["commit_sha"]) == ("committed", sha)
        assert (records[cut]["status"], records[cut]["reason"]) == ("stopped", f"stopped by {LEAD}")
        assert "/saved/worker_c2.patch" in records[cut]["fact"]
        assert [(r["actor"], r["data"]["reason"]) for r in written if r["event"] == "unit.end"] == [
            (landed, f"stopped by {LEAD}"), (cut, f"stopped by {LEAD}")]
        assert not [r for r in written if r["actor"] == HOLDER]
        commits = ReceiptStore.for_run(run_dir("r")).receipts(kind="commit")
        assert [json.loads(Path(c.path).read_text(encoding="utf-8"))["commit_sha"] for c in commits] == [sha]
        # Idempotent over the ledger it wrote: nothing is closed or minted again.
        assert asyncio.run(close(list(read_rows(path)))) == []
        assert len(ReceiptStore.for_run(run_dir("r")).receipts(kind="commit")) == 1
    finally:
        toolkit_contract.reset()

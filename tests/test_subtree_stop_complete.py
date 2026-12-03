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

    from auto_research.models import resolve

    run_id = "s5-restore"
    analyst = definition_of("analyst")
    # The coordinator's seat file names another member than the template's first: its model is the file's.
    other = resolve(analyst.model).handles[-1].config
    models = {LEAD: other.model, HOLDER: resolve(analyst.model).handles[0].config.model}
    assert models[LEAD] != models[HOLDER]
    add_seat(run_id, LEAD, analyst.model_copy(update={"model": f"{analyst.model}/{other.name}"}))
    add_seat(run_id, HOLDER, analyst)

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
    # ``list_peers`` names each one's model from its seat file, never "unknown model".
    from auto_research.agents.react import execute_list_peers
    from auto_research.agents.roles import _model_label

    peers = execute_list_peers(router, "reviewer", _model_label).text
    for name in (LEAD, HOLDER):
        (line,) = [ln for ln in peers.splitlines() if ln.startswith(f"- {name} ")]
        assert f"({models[name]}); stopped by reviewer." in line, line
    # The human's roster (/help) names both stopped, with their seat files' models; /steer refuses each.
    from auto_research.graph.runtime import command_context
    from auto_research.hitl.commands import dispatch_command

    control = router.run_control
    context = command_context(control, units=lambda: dict(spawner.units), monitor=None, run_id=run_id,
                              spawner=lambda: spawner)
    rows = {key: (model, summary) for _team, key, model, summary in context.roster()}
    assert {name: rows[name] for name in (LEAD, HOLDER)} == {
        name: (models[name], "stopped by reviewer") for name in (LEAD, HOLDER)}, rows
    ids = {key: i for i, (_team, key, _m, _s) in enumerate(context.roster(), start=1)}
    reply = asyncio.run(dispatch_command(f"/steer {ids[LEAD]} Report what you have.", context))
    assert "was stopped by reviewer" in str(reply) and not control.peek_inbox(LEAD), reply
    reply = asyncio.run(dispatch_command("/steer all Report what you have.", context))
    assert "Every role was stopped by its parent" in str(reply), reply
    assert not control.peek_inbox(LEAD) and not control.peek_inbox(HOLDER), reply
    (job,) = spawner.jobs.values()
    assert (job.status, job.task) == ("stopped", None)


def test_the_answer_turn_a_kill_left_open_ends_at_the_resume_and_frees_its_unit(tmp_path):
    """Q3 after a kill, or after a live stop whose wait for the turn ran past its bound: the librarian,
    restored from a ledger where its answer turn to a job a stop closed (``job.stopped``, the stop itself
    ended) started and never ended, reads that turn as the one the run stopped in; the resume's completion
    ends it on the ledger (``unit.turn.end`` outcome ``stopped``), so it is no longer its unfinished one and
    a later job does not wait for it; a second resume writes no second end."""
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
    spawner.units, spawner.jobs, spawner.stopped = {"librarian_io": librarian}, {job.id: job}, {}
    ledger = [_row(2, "job.stopped", HOLDER, job=job.id, by=LEAD),
              _row(3, "unit.stop", HOLDER, instance=HOLDER, by=LEAD, child=HOLDER, call="s1"),
              _row(4, "stop.end", LEAD, parent=LEAD, instance=HOLDER, call="s1", steps=[])]

    async def go():
        first = await spawner.complete_stops(ledger)
        await asyncio.wait_for(librarian.after_unfinished(), timeout=5)
        return first, await spawner.complete_stops(ledger)

    assert asyncio.run(go()) == ([], [])
    ends = [r["data"] for r in read_rows(path) if r["event"] == "unit.turn.end"]
    assert [(e["key"], e["outcome"], e["by"]) for e in ends] == [(job.key, "stopped", LEAD)]
    assert librarian.unfinished_turn() is None


def test_completing_a_stop_answers_each_job_once_and_wakes_nobody_before_the_start(monkeypatch):
    """An open stop of ``analyst_lead`` (by the reviewer) completed at a resume: a job the reviewer asked of
    the stopped worker is answered failed once, into the reviewer's inbox, with nobody woken before the run's
    start; a job ``peer`` asked of the worker, which an earlier stop of ``peer`` already closed
    (``job.stopped``), is not answered again; a second completion writes nothing."""
    from types import SimpleNamespace

    from auto_research.hitl.router import SeatRouter
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import read_rows
    from auto_research.run_control import RunControl
    from auto_research.sandbox.workspace import resolve_record
    from auto_research.units.definitions import definition_of
    from auto_research.units.run import Run
    from auto_research.units.seats import add_seat
    from auto_research.units.spawn import Spawner

    run_id = "s5-jobs"
    for name in (LEAD, HOLDER, "peer"):
        add_seat(run_id, name, definition_of("analyst"))
    path = resolve_record(run_id, "monitor.jsonl")
    rows = [_row(1, "unit.spawn", "reviewer", instance="reviewer", parent=None, call=None),
            _row(2, "unit.spawn", LEAD, instance=LEAD, parent="reviewer", call=None),
            _row(3, "unit.spawn", HOLDER, instance=HOLDER, parent=LEAD, call="c1"),
            _row(4, "unit.spawn", "peer", instance="peer", parent="reviewer", call="c2"),
            _row(5, "job.task", "reviewer", job="reviewer/c3", **{"from": "reviewer"}, to=HOLDER),
            _row(6, "job.task", "peer", job="peer/c4", **{"from": "peer"}, to=HOLDER),
            _row(7, "unit.stop", "peer", instance="peer", by="reviewer", child="peer", call="s0"),
            _row(8, "job.stopped", "peer", job="peer/c4", by="reviewer"),
            _row(9, "unit.end", "peer", instance="peer", reason="stopped by reviewer"),
            _row(10, "stop.end", "reviewer", parent="reviewer", instance="peer", call="s0", steps=[]),
            _row(11, "unit.stop", HOLDER, instance=HOLDER, by="reviewer", child=LEAD, call="s1")]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps({**r, "run_id": run_id}) + "\n" for r in rows), encoding="utf-8")
    woken: list[str] = []
    monkeypatch.setattr(SeatRouter, "wake", lambda self, key, entries: woken.append(key))

    async def go():
        monitor = RunMonitor(jsonl_path=path, run_id=run_id)
        control = RunControl(ledger=monitor)
        router = SeatRouter(control, monitor=monitor)
        spawner = Spawner(Run.from_config(), SimpleNamespace(run_id=run_id, monitor=monitor, run_control=control,
                                                             router=router))
        spawner.run.start(definition_of("reviewer"), instance="reviewer")
        await spawner.restore(rows)
        first = await spawner.complete_stops(list(read_rows(path)))
        second = await spawner.complete_stops(list(read_rows(path)))
        return first, second, control

    first, second, control = asyncio.run(asyncio.wait_for(go(), timeout=60))
    assert (first, second) == ([LEAD], [])
    written = [r for r in read_rows(path) if r["sequence"] > 11]
    answers = [r["data"] for r in written if r["event"] == "job.answer"]
    assert [(a["job"], a["filed"], a["stopped"]) for a in answers] == [("reviewer/c3", False, "reviewer")]
    assert [e.msg_id for e in control.peek_inbox("reviewer")] == ["answer/reviewer/c3"]
    assert not woken
    assert [r["event"] for r in written].count("stop.end") == 1


def test_a_stopped_holders_open_links_close_from_the_ledger_and_git_once(tmp_path, monkeypatch):
    """Two links of a stopped holder open on the ledger: one whose landing's intent names a commit the
    authoring branch holds closes committed, its ``commit`` receipt minted once, the environments its diff
    concerns handled as K8's adoption handles them (here a deleted definition dropped); the other closes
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
        # The landed commit deletes an environment's definition, whose build the catalogue holds: its
        # environments step (K8's, ``merge_flow.build_commit_environments``) drops it from the catalogue.
        from auto_research.env import agent_conda_dir

        fixture.git(root, "rm", "-q", "envs/demo/env.yaml")
        fixture.git(root, "commit", "-q", "-m", "landed")
        built = agent_conda_dir() / "built" / "ar-demo.json"
        built.parent.mkdir(parents=True, exist_ok=True)
        built.write_text("{}", encoding="utf-8")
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
        forgot = [r["data"] for r in written if r["event"].endswith("env.forget")]
        assert [(d["env"], d["commit_sha"]) for d in forgot] == [("demo", sha)] and not built.exists(), forgot
    finally:
        toolkit_contract.reset()


def test_a_job_inside_the_subtree_writes_no_turn_end_after_its_receivers_end(tmp_path):
    """Q3 holds only for a receiver outside the subtree: the coordinator asked its own worker (inside the
    subtree, idle after filing its brief) a job, and the worker was in its answer turn when the reviewer
    stopped the coordinator. The job is closed (``job.stopped``) and the worker ends ``stopped by`` the
    reviewer; nothing of the worker, no ``unit.turn.end`` either, follows its ``unit.end``."""
    from tests.invariants.drivers import open_run
    from tests.test_subtree_stop import JOB, WORKER0, _filed, _hang, _rows, _run, _until

    async def go():
        async with open_run(tmp_path) as run:
            spawner = run.spawner
            lead, worker = run.models["lead"], run.models["worker"]

            async def ask(sent):
                await _until(lambda: spawner.children[WORKER0].status == "filed", what="the worker's report")
                return ("ask", {"to": WORKER0, "brief": JOB})

            lead.load([("rebrief", {"child": WORKER0, "brief": "Count the rows of the product."}), ask, _hang])
            worker.load([*_filed("worker"), _hang])

            async def stop(sent):
                await _until(lambda: len(worker.sent) == 3 and len(lead.sent) == 3, what="the worker's answer turn")
                await spawner.stop("reviewer", LEAD, call="s1")
                await spawner.stop("reviewer", LEAD, call="s2", confirm=True)
                return _filed()[0]

            turn = await run.turn("reviewer", [("rebrief", {"child": LEAD, "brief": "Tabulate the ratios."}),
                                               stop, _filed()[1]])
            return turn, _rows(run)

    turn, rows = _run(go())
    assert turn.filed, turn.error
    assert [r["data"]["by"] for r in rows if r["event"] == "job.stopped"] == ["reviewer"]
    (end,) = [r["sequence"] for r in rows if r["event"] == "unit.end" and r["actor"] == WORKER0]
    assert not [r["event"] for r in rows if r["actor"] == WORKER0 and r["sequence"] > end]


def test_a_stopped_peer_is_never_named_as_one_that_can_view_an_image():
    """A text-only seat's note names the peers that can view an image it cannot take (``_image_viewers``):
    never one a parent's stop ended, wired (stopped live) or not (a resumed run's ``register_stopped``)."""
    from types import SimpleNamespace

    from auto_research.agents.roles import _image_viewers
    from auto_research.hitl.router import SeatRouter
    from auto_research.run_control import RunControl
    from tests.test_model_inputs import _handle

    router = SeatRouter(RunControl())
    live = {"analyst_worker_0": (_handle("zai", "glm-5.2"), None),
            "reviewer": (_handle("anthropic", "claude-fable-5"), None),
            LEAD: (_handle("openai", "gpt-5.6-sol"), "reviewer")}
    for key, (handle, by) in live.items():
        router.register(key, SimpleNamespace(model=handle, agent_key=key, channel=router, stopped_by=by))
    router.register_stopped(HOLDER, LEAD, role="analyst", model=_handle("anthropic", "claude-fable-5"))
    assert _image_viewers(router.seat("analyst_worker_0")) == {"viewers": ["reviewer"]}

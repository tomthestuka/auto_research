"""A stopped holder's coding pipeline, stopped as one node (row S4 of the subtree-stop plan; user rulings
2026-12-02/03; ``units.pipeline.Chain.close``'s stop arm, ``units.spawn.Spawner.stop``).

Quick, on a holder's chain over the fixture toolkit (``tests/test_pipeline_restore``'s harness: a real
session, the scripted author process): a link's open, from its ``pipeline.link.open`` line through its
group's registration, never yields to the event loop, so no stop can cancel a link half opened.

Slow, through production's run (the oracle's ``open_run``: ``wire_seats``, the run's spawn registry, the
worker seat granted the coding pipeline, the fixture toolkit as a real git checkout, the real coding
session in its own worktree, the real CI pipeline in its jail, the real merge queue and commit receipt).
The faked: the coder's SDK client (the drivers' scripted author process, which edits the tree so a link
has work to save), the co-lead's and every seat's provider network. The coordinator re-briefs the worker,
whose turn files a chain of two independent links, and stops the worker from inside its own turn, as the
``stop`` tool calls it (row S2):

1. two links open, their coders idle: both close ``stopped`` (record, close line, the group's
   ``unit.stop`` at the mark and its ``unit.end`` before its holder's), each coder disconnected and its
   tree reset with the work saved as a patch, the credits spent, the branch untouched;
2. a link cut in its landing's fast-forward: the merge queue waits for git, so the branch holds the
   commit, and the link closes committed with its ``commit`` receipt minted once;
3. a link waiting in the merge queue for the toolkit's lock: it lands nothing and closes ``stopped``.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest

from tests.test_pipeline_restore import run  # noqa: F401 — the holder's chain harness
from tests.test_toolkits_per_unit import configure, two_toolkits  # noqa: F401 — its configured toolkit

slow = pytest.mark.slow

LEAD, WORKER = "analyst_lead", "analyst_worker_0"
OTHER_TOOL = "band_peaks"
QUEUED_TOOL = "band_widths"
#: What the holder may still write after its ``unit.stop``: its pipeline's close (the stop arm's own
#: lines, its coders' disconnects and tree resets), its end and the stop's cleanup.
CLOSING = ("analyst.tool.link_record", "analyst.tool.authored", "pipeline.chain.", "unit.end",
           "inbox.cleared", "spawn.close_timeout", "spawn.close_error", "coder.", "pipeline.session",
           "authoring.", "commit", "pipeline.land", "analyst.lead.chain_state", "pipeline.link.refund")


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=600))


async def _until(predicate, *, what: str, timeout: float = 300.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not predicate():
        if loop.time() > end:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.02)


async def _hang(sent):
    await asyncio.Event().wait()


def _two_links(*, queued: bool = False) -> tuple[str, dict]:
    """Two independent links (``spec1``, ``spec2``); ``queued``: a third (``spec3``) that opens once
    ``spec1`` has ended."""
    from tests.invariants.drivers import brief_step

    name, first = brief_step()
    _, second = brief_step(OTHER_TOOL)
    links = first["links"] + second["links"]
    if queued:
        _, third = brief_step(QUEUED_TOOL)
        links.append({**third["links"][0], "depends_on": [{"link": "spec1"}]})
    return name, {"links": links, "rationale": "The analysts need these tools."}


def _groups(run) -> list[str]:
    return [r["data"]["group"] for r in run._ledger_events() if r["event"] == "pipeline.link.open"]


def _pipeline(run):
    return run.spawner.units[WORKER].__dict__["_pipeline"]


def _coders_idle(run) -> bool:
    groups = _pipeline(run).groups
    return len(groups) == 2 and all(g.session._drive_task is not None and g.session._drive_task.done()
                                    for g in groups.values())


def _tip(run) -> str:
    from tests.fixtures.toolkit import git

    return git(run.toolkit_root, "rev-parse", "HEAD").strip()


async def _stop_worker(run, seen: dict) -> None:
    """The coordinator's stop of its worker, warned (open coding work) then confirmed."""
    seen["sessions"] = {name: g.session for name, g in _pipeline(run).groups.items()}
    seen["warned"] = await run.spawner.stop(LEAD, WORKER, call="s1")
    seen["stopped"] = await run.spawner.stop(LEAD, WORKER, call="s2", confirm=True)


def _go(tmp_path, *, worker_after_open, lead_stop, review: bool = True, queued: bool = False, coders: int = 2):
    """The run: the coordinator re-briefs the worker (two links, then ``worker_after_open``'s steps) and
    stops it with ``lead_stop``; returns ``(run, seen, rows, tip before)``."""
    from tests.invariants.drivers import coder_edit, open_run, review_script

    seen: dict = {}

    async def go():
        config = {"compaction_cold_min_tokens": 10_000_000}
        async with open_run(tmp_path, pipeline=True, holder="worker", config=config) as run:
            seen["before"] = _tip(run)
            run._load_aux(coder=[coder_edit() for _ in range(coders)], colead=review_script(True) if review else None)
            run.models["worker"].load([_two_links(queued=queued), *worker_after_open(run)])

            async def stop(sent):
                await lead_stop(run, seen)
                first = run.file_script("lead")[0]
                return first(sent) if callable(first) else first

            turn = await run.turn("lead", [("rebrief", {"child": WORKER, "brief": "Add the band tools."}),
                                           stop, *run.file_script("lead")[1:]])
            seen["turn"] = turn
            seen["after"] = _tip(run)
            return run, run._ledger_events()

    run, rows = _run(go())
    return run, seen, rows


def _line(rows, event, **data):
    return [r for r in rows if r["event"] == event and all(r["data"].get(k) == v for k, v in data.items())]


def _check_stopped_link(rows, group: str, session) -> None:
    """``group``'s link closed ``stopped`` by the lead's stop: its record, its close line, its coder
    disconnected, its tree reset with its work saved as a patch, its worktree gone."""
    (record,) = _line(rows, "analyst.tool.link_record", group=group)
    assert record["data"]["status"] == "stopped", record["data"]
    assert record["data"]["reason"] == f"stopped by {LEAD} before it committed"
    assert f"{LEAD} stopped {WORKER}; its author credit stays spent." in record["data"]["fact"]
    (authored,) = _line(rows, "analyst.tool.authored", group=group)
    assert authored["data"]["stopped"] == LEAD and authored["data"]["result"]["status"] == "failed"
    assert session._closed, "its coder disconnected and the session closed"
    resets = [r for r in rows if r["event"].endswith("coder.tree_reset") and r["data"].get("group") == group]
    assert resets and resets[-1]["data"].get("patch") and Path(resets[-1]["data"]["patch"]).is_file(), resets
    assert not Path(session.worktree).exists(), "the link's worktree is removed"


def _check_one_node(rows, groups: list[str]) -> None:
    """The groups stop and end as one node with their holder: each group's ``unit.stop`` (its link named)
    before the holder's, each group's ``unit.end`` "stopped by" after its link closed and before the
    holder's; nothing of the holder after its ``unit.stop`` but its pipeline's close and its cleanup."""
    stops = [r for r in rows if r["event"] == "unit.stop"]
    assert [r["actor"] for r in stops][-1] == WORKER and {r["actor"] for r in stops} == {WORKER, *groups}
    for r in stops[:-1]:
        assert r["data"]["by"] == LEAD and r["data"]["child"] == WORKER
        assert r["data"]["open"][0].startswith("its coding link on '"), r["data"]
    ends = [r for r in rows if r["event"] == "unit.end" and r["data"]["reason"] == f"stopped by {LEAD}"]
    # Each link's co-lead (row C1, a member of the holder) ends with its link, before the group's end.
    coleads = {r["data"]["call"]: r["actor"] for r in rows
               if r["event"] == "unit.spawn" and r["data"].get("definition") == "colead"}
    assert sorted(coleads) == sorted(g.split("/", 1)[1].replace("/", "_") for g in groups), coleads
    assert [r["actor"] for r in ends][-1] == WORKER
    assert {r["actor"] for r in ends} == {WORKER, *groups, *coleads.values()}
    for group in groups:
        colead = coleads[group.split("/", 1)[1].replace("/", "_")]
        assert ([r["sequence"] for r in ends if r["actor"] == colead][0]
                < [r["sequence"] for r in ends if r["actor"] == group][0]), (colead, group)
    for group in groups:
        (end,) = [r for r in ends if r["actor"] == group]
        (authored,) = _line(rows, "analyst.tool.authored", group=group)
        assert authored["sequence"] < end["sequence"]
    stopped_at = stops[-1]["sequence"]
    after = [r["event"] for r in rows if r.get("actor") == WORKER and r["sequence"] > stopped_at]
    assert all(any(c in e for c in CLOSING) for e in after), [e for e in after if not any(c in e for c in CLOSING)]


@slow
def test_a_stopped_holders_open_links_close_stopped_their_work_saved_and_their_credits_spent(tmp_path):
    async def stop(run, seen):
        await _until(lambda: _coders_idle(run), what="both coders' first turns")
        await _until(lambda: len(run.models["worker"].sent) == 2, what="the worker's turn going on")
        await _stop_worker(run, seen)

    run, seen, rows = _go(tmp_path, worker_after_open=lambda run: [_hang], lead_stop=stop, review=False,
                          queued=True)
    assert seen["turn"].filed, seen["turn"].error
    groups = _groups(run)
    assert len(groups) == 2
    warned = seen["warned"].text
    assert all(f"- {WORKER}: its coding session {g} is open" in warned for g in groups), warned
    assert seen["stopped"].text.startswith(f"Stopped {WORKER} and its subtree"), seen["stopped"].text
    for group in groups:
        _check_stopped_link(rows, group, seen["sessions"][group])
    _check_one_node(rows, groups)
    # Its credits stay spent; nothing landed; the chain's stop is on record.
    assert not [r for r in rows if r["event"] == "pipeline.link.refund"]
    assert seen["after"] == seen["before"]
    (chain,) = [r["data"] for r in rows if r["event"] == "pipeline.chain.stopped"]
    assert {k: chain[k] for k in ("holder", "by", "groups", "unopened", "committed")} == {
        "holder": WORKER, "by": LEAD, "groups": groups, "unopened": ["spec3"], "committed": []}
    # The link filed and never opened closes unopened: nothing opens it after the stop.
    chain_state = _pipeline(run).chain
    assert chain_state is None or not chain_state.queue
    (state,) = [r["data"]["lines"] for r in rows if r["event"] == "analyst.lead.chain_state"]
    assert any(line.startswith("(turn 1) brief spec3 (band_widths): never attempted") for line in state), state
    assert not run.receipts.receipts(kind="commit")
    assert not _pipeline(run).groups and not run.control.authoring_sessions


@slow
def test_a_link_cut_in_its_landings_fast_forward_closes_committed_with_its_receipt_minted_once(
        tmp_path, monkeypatch):
    from auto_research.sandbox import merge_queue

    entered = threading.Event()
    real = merge_queue.fast_forward

    def slow_fast_forward(root, sha):
        entered.set()
        time.sleep(2.0)  # git still moving the branch when the stop's cancel arrives
        real(root, sha)

    monkeypatch.setattr(merge_queue, "fast_forward", slow_fast_forward)

    def submit(run):
        async def first_link(sent):
            await _until(lambda: _coders_idle(run), what="both coders' first turns")
            return ("submit_for_review", {"coder": _groups(run)[0]})
        return [first_link, _hang]

    async def stop(run, seen):
        await _until(entered.is_set, what="the landing's fast-forward")
        await _stop_worker(run, seen)

    run, seen, rows = _go(tmp_path, worker_after_open=submit, lead_stop=stop)
    assert seen["turn"].filed, seen["turn"].error
    landed, other = _groups(run)
    (intent,) = _line(rows, "pipeline.land.intent")
    sha = intent["data"]["sha"]
    assert seen["after"] == sha != seen["before"], "the commit the landing made is the branch's tip"
    (moved,) = _line(rows, "pipeline.land", sha=sha)
    (record,) = _line(rows, "analyst.tool.link_record", group=landed)
    assert record["data"]["status"] == "committed" and record["data"]["commit_sha"] == sha
    assert moved["sequence"] < record["sequence"], "the branch settled before the link's reconcile"
    assert f"had landed {sha[:10]}" in record["data"]["fact"]
    (authored,) = _line(rows, "analyst.tool.authored", group=landed)
    assert authored["data"]["result"]["status"] == "committed" and authored["data"]["stopped"] == LEAD
    commits = run.receipts.receipts(kind="commit")
    assert len(commits) == 1 and commits[0].source == run.source("worker")
    import json

    assert json.loads(Path(commits[0].path).read_text(encoding="utf-8"))["commit_sha"] == sha
    _check_stopped_link(rows, other, seen["sessions"][other])
    _check_one_node(rows, [landed, other])
    (chain,) = [r["data"] for r in rows if r["event"] == "pipeline.chain.stopped"]
    assert chain["committed"] == [sha]
    from tests.invariants.drivers import NEW_TOOL

    assert [r["data"]["succeeded"] for r in rows if r["event"] == "pipeline.chain.notice"] == [[NEW_TOOL]]


@slow
def test_a_link_waiting_in_the_merge_queue_lands_nothing_and_closes_stopped(tmp_path):
    from auto_research.sandbox import merge_queue
    from tests.fixtures.toolkit import TOOLKIT_NAME

    held: dict = {}

    def submit(run):
        async def first_link(sent):
            await _until(lambda: _coders_idle(run), what="both coders' first turns")
            # Another landing holds the toolkit's lock: this one waits in the queue.
            held["lock"] = merge_queue.toolkit_lock(TOOLKIT_NAME)
            await held["lock"].__aenter__()
            return ("submit_for_review", {"coder": _groups(run)[0]})
        return [first_link, _hang]

    async def stop(run, seen):
        await _until(lambda: bool(_line(run._ledger_events(), "pipeline.land.queue")), what="the queued landing")
        try:
            await _stop_worker(run, seen)
        finally:
            await held["lock"].__aexit__(None, None, None)

    run, seen, rows = _go(tmp_path, worker_after_open=submit, lead_stop=stop)
    assert seen["turn"].filed, seen["turn"].error
    groups = _groups(run)
    assert not _line(rows, "pipeline.land.intent") and seen["after"] == seen["before"]
    for group in groups:
        _check_stopped_link(rows, group, seen["sessions"][group])
    _check_one_node(rows, groups)
    assert not run.receipts.receipts(kind="commit")


@slow
def test_a_link_whose_landing_git_refuses_under_the_cancel_lands_nothing_and_closes_stopped(tmp_path, monkeypatch):
    """The fast-forward the cancel arrived during fails (the root holds an untracked file the commit adds,
    so git refuses): the merge queue undoes the session's commit and writes no ``pipeline.land``; the
    intent line names a commit the branch does not hold, so the link closes ``stopped``."""
    from auto_research.sandbox import merge_queue

    entered = threading.Event()
    real = merge_queue.fast_forward

    def refused_fast_forward(root, sha):
        entered.set()
        time.sleep(1.0)
        blocker = Path(root) / "demo_utils" / "lib" / "demo_totals.py"
        blocker.write_text("# a human's untracked file\n")
        try:
            real(root, sha)
        finally:
            blocker.unlink()

    monkeypatch.setattr(merge_queue, "fast_forward", refused_fast_forward)

    def submit(run):
        async def first_link(sent):
            await _until(lambda: _coders_idle(run), what="both coders' first turns")
            return ("submit_for_review", {"coder": _groups(run)[0]})
        return [first_link, _hang]

    async def stop(run, seen):
        await _until(entered.is_set, what="the landing's fast-forward")
        await _stop_worker(run, seen)

    run, seen, rows = _go(tmp_path, worker_after_open=submit, lead_stop=stop)
    assert seen["turn"].filed, seen["turn"].error
    groups = _groups(run)
    assert _line(rows, "pipeline.land.intent") and not _line(rows, "pipeline.land")
    assert seen["after"] == seen["before"]
    for group in groups:
        _check_stopped_link(rows, group, seen["sessions"][group])
    _check_one_node(rows, groups)
    assert not run.receipts.receipts(kind="commit")


@slow
def test_a_stop_cutting_a_committed_links_close_still_mints_its_receipt_once(tmp_path, monkeypatch):
    """The first link landed and its close is disconnecting its coder (the scripted author process is
    slow to disconnect) when the stop arrives: the call that would have minted its ``commit`` receipt
    never returns, so the stop mints it, once, and closes the session again; the other link closes
    ``stopped``. Its group's link had closed, so it gets no ``unit.stop``."""
    from tests.doubles import ScriptedCoderClient

    entered = asyncio.Event()

    async def slow_disconnect(self):
        if not entered.is_set():
            entered.set()
            await asyncio.sleep(3.0)

    monkeypatch.setattr(ScriptedCoderClient, "disconnect", slow_disconnect)

    def submit(run):
        async def first_link(sent):
            await _until(lambda: _coders_idle(run), what="both coders' first turns")
            return ("submit_for_review", {"coder": _groups(run)[0]})
        return [first_link, _hang]

    async def stop(run, seen):
        await _until(entered.is_set, what="the committed link's close")
        seen["closing"] = dict(_pipeline(run).chain._closing)
        await _stop_worker(run, seen)
        # Read at the stop's return, before the run's own teardown closes whatever is left.
        (name, (_group, session)), = seen["closing"].items()
        seen["closed_by_stop"] = (session._closed, name in run.control.authoring_sessions)

    run, seen, rows = _go(tmp_path, worker_after_open=submit, lead_stop=stop)
    assert seen["turn"].filed, seen["turn"].error
    landed, other = _groups(run)
    assert list(seen["closing"]) == [landed], "the stop arrived inside the committed link's close"
    (moved,) = _line(rows, "pipeline.land")
    sha = moved["data"]["sha"]
    assert seen["after"] == sha
    commits = run.receipts.receipts(kind="commit")
    assert len(commits) == 1 and commits[0].source == run.source("worker")
    import json

    assert json.loads(Path(commits[0].path).read_text(encoding="utf-8"))["commit_sha"] == sha
    assert seen["closed_by_stop"] == (True, False), "the stop closed the cut close's session again"
    _check_stopped_link(rows, other, seen["sessions"][other])
    assert [r["actor"] for r in rows if r["event"] == "unit.stop"] == [other, WORKER]


@slow
def test_a_commit_minted_before_the_stop_is_not_minted_again(tmp_path):
    """The first link landed and its receipt was minted by its own call; the holder then works on: the
    stop closes the other link ``stopped`` and mints nothing more."""
    def submit(run):
        async def first_link(sent):
            await _until(lambda: _coders_idle(run), what="both coders' first turns")
            return ("submit_for_review", {"coder": _groups(run)[0]})
        return [first_link, _hang]

    async def stop(run, seen):
        await _until(lambda: len(run.models["worker"].sent) == 3, what="the worker after its commit")
        seen["minted"] = len(run.receipts.receipts(kind="commit"))
        await _stop_worker(run, seen)

    run, seen, rows = _go(tmp_path, worker_after_open=submit, lead_stop=stop)
    assert seen["turn"].filed, seen["turn"].error
    landed, other = _groups(run)
    assert seen["minted"] == 1 and len(run.receipts.receipts(kind="commit")) == 1
    _check_stopped_link(rows, other, seen["sessions"][other])
    (chain,) = [r["data"] for r in rows if r["event"] == "pipeline.chain.stopped"]
    assert chain["groups"] == [other]


@slow
def test_a_link_whose_program_never_started_closes_start_failed_with_its_credit_given_back(tmp_path, monkeypatch):
    """The second link's coding program failed to start (the scripted author process refuses to connect)
    and the holder had not waited on it yet when its parent stopped it: that link closes ``start_failed``
    with its credit given back, as every start failure does (main's ruling); the other closes ``stopped``,
    its credit spent."""
    from tests.doubles import ScriptedCoderClient

    real_connect = ScriptedCoderClient.connect

    async def connect(self):
        if self.worktree.parent.name.endswith(".2"):
            raise RuntimeError("the coder CLI exited at launch")
        return await real_connect(self)

    monkeypatch.setattr(ScriptedCoderClient, "connect", connect)

    async def stop(run, seen):
        await _until(lambda: _coders_idle(run), what="both coders' first turns")
        await _until(lambda: len(run.models["worker"].sent) == 2, what="the worker's turn going on")
        await _stop_worker(run, seen)

    run, seen, rows = _go(tmp_path, worker_after_open=lambda run: [_hang], lead_stop=stop, review=False,
                          coders=1)
    assert seen["turn"].filed, seen["turn"].error
    ran, unstarted = _groups(run)
    _check_stopped_link(rows, ran, seen["sessions"][ran])
    (record,) = _line(rows, "analyst.tool.link_record", group=unstarted)
    assert record["data"]["status"] == "failed" and record["data"]["cause"] == "start_failed", record["data"]
    assert "its author credit refunded" in record["data"]["fact"]
    (refund,) = _line(rows, "pipeline.link.refund", group=unstarted)
    assert refund["data"]["reason"] == "start_failed"
    assert not _line(rows, "pipeline.link.refund", group=ran)
    _check_one_node(rows, [ran, unstarted])


def test_a_links_open_never_yields_between_its_line_and_its_groups_registration(run):
    """The property a stop's reconcile rests on (main's ruling, row S4): from a link's
    ``pipeline.link.open`` line to its group in the chain's open groups nothing awaited yields to the event
    loop, so no cancel lands on a link half opened. A probe task running at every yield sees no link
    opened on the ledger and not yet a group."""
    from auto_research.monitor.events import read_rows
    from tests.invariants.drivers import coder_edit

    run.coder.load([coder_edit()])
    chain = run.chain()
    torn: list = []

    async def go():
        done = asyncio.Event()

        async def probe():
            while not done.is_set():
                # The ledger, not the monitor's chatter-filtered memory: the open line is level 5.
                opened = {r["data"].get("group") for r in read_rows(run.ledger, needles=("pipeline.link.open",))
                          if r["event"] == "pipeline.link.open"}
                if opened - set(chain.groups):
                    torn.append(sorted(opened - set(chain.groups)))
                await asyncio.sleep(0)

        watcher = asyncio.create_task(probe())
        await asyncio.sleep(0)
        session = await run.file_and_open(chain, "t1", "c1")
        done.set()
        await watcher
        return session

    session = asyncio.run(go())
    run.sessions.append(session)
    assert list(chain.groups) == [f"{run.holder.agent_key}/c1"]
    assert torn == [], f"a link stood opened on the ledger and not yet a group at a yield: {torn}"

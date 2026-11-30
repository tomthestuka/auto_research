"""A parent changes a child's grant (Phase 3 step 6, row K6b; CLAUDE.md §9.7 Grants; rulings 2026-11-29).

Quick: the seat file's new version (``units.seats.regrant_seat``: the grant only, the old bytes kept,
the record's hash moved), the run's table (``units.run.Run.regrant``: a child only, within the
parent's grant), the withdrawn tools (``units.spawn.withdrawn_names``) and the tool's definition.

Slow: production's ``run_research`` on the fixture toolkit (``tests/test_pipeline_holder``'s run: the
author process and the co-lead's network scripted, the real CI pipeline, review hook, merge queue and
commit receipt): the reviewer spawns a worker granted its toolkit, the worker opens a link, the reviewer
withdraws the grant while the link is open; the link still lands with its commit receipt, a new
``author_chain`` is refused "withdrawn by reviewer", the child's seat file holds the new grant and the
child was told.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
import yaml

from tests.test_pipeline_holder import _launch_holder, _pipeline_research, _rows


# ── quick ──────────────────────────────────────────────────────────────────────────────────────


def _seeded(tmp_path, monkeypatch):
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.units.definitions import definition_of
    from auto_research.units.seats import add_seat

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    worker = definition_of("analyst_worker")
    return worker, add_seat("rg", "reviewer/c1", worker)


def test_a_regrant_writes_a_new_version_of_the_grant_only(tmp_path, monkeypatch):
    from auto_research.schemas.unit import Grant
    from auto_research.units.seats import SeatError, read_seats, regrant_seat

    worker, seat = _seeded(tmp_path, monkeypatch)
    old = seat.path.read_bytes()
    regranted = regrant_seat("rg", "reviewer/c1", worker.model_copy(update={"grant": Grant(spawn=("reviewer",))}))
    assert regranted.sha256 != seat.sha256 and regranted.definition.grant.spawn == ("reviewer",)
    assert (seat.path.parent / ".versions" / "c1.1.yaml").read_bytes() == old  # the old version kept
    assert read_seats("rg", ["reviewer/c1"])["reviewer/c1"].sha256 == regranted.sha256  # the record moved
    with pytest.raises(SeatError, match="a regrant changes the grant only, not execution, toolkits"):
        regrant_seat("rg", "reviewer/c1", worker.model_copy(update={"execution": False, "toolkits": ()}))


def test_only_a_parent_regrants_its_child_within_its_own_grant():
    from auto_research.schemas.unit import Grant
    from auto_research.units import Run, RunScope, SpawnRefused
    from auto_research.units.definitions import definition_of

    run = Run(max_agents=20, max_depth=5, scope=RunScope(
        read=frozenset({"run", "papers", "toolkits", "runs", "software"}), write=frozenset({"own"}), network=True,
        environments=frozenset({"ar-analysis"})))
    parent = definition_of("reviewer").model_copy(update={"grant": Grant(spawn=("analyst_worker",))})
    run.start(parent, instance="reviewer")
    child = definition_of("analyst_worker").model_copy(update={"grant": Grant()})
    run.spawn("reviewer", child, call="c1")
    within = child.model_copy(update={"grant": Grant(spawn=("analyst_worker",))})
    assert run.regrant("reviewer", "reviewer/c1", within).definition.grant.spawn == ("analyst_worker",)
    before = run.instances["reviewer/c1"]
    with pytest.raises(SpawnRefused, match="grant.spawn names reviewer, which reviewer's grant does not"):
        run.regrant("reviewer", "reviewer/c1", child.model_copy(update={"grant": Grant(spawn=("reviewer",))}))
    with pytest.raises(SpawnRefused, match="is not a child unit of reviewer/c1"):
        run.regrant("reviewer/c1", "reviewer", within)
    assert run.instances["reviewer/c1"] is before


def test_the_tools_a_narrowed_grant_withdraws():
    from auto_research.schemas.unit import Grant
    from auto_research.units.spawn import withdrawn_names

    full = Grant(spawn=("reviewer",), author_tools=("research_toolkit",))
    assert withdrawn_names(full, Grant()) == ["spawn", "regrant", "author_chain"]
    assert withdrawn_names(full, Grant(spawn=("analyst_worker",))) == ["author_chain"]
    assert withdrawn_names(Grant(), full) == []


def test_the_regrant_tool_offers_a_grant_from_the_parents_own():
    from auto_research.agents.react import regrant_tool_def

    definition = regrant_tool_def(["analyst_worker"], ("research_toolkit",))
    grant = definition["input_schema"]["properties"]["grant"]["properties"]
    assert grant["spawn"]["items"]["enum"] == ["analyst_worker"]
    assert grant["author_tools"]["items"]["enum"] == ["research_toolkit"]
    assert definition["input_schema"]["required"] == ["child", "grant"]


# ── slow: a grant withdrawn while the child's link is open ───────────────────────────────────────


@pytest.mark.slow
def test_a_grant_withdrawn_while_a_link_is_open_applies_at_the_childs_next_turn(tmp_path, monkeypatch):
    """Main's rulings B1, B2: the reviewer withdraws its worker child's author_tools while the child's link
    is open. Nothing changes in that turn: the link lands with its commit receipt and a later
    ``author_chain`` of the same turn still runs (answered on its merits); the child's next turn (a job
    the reviewer asks) no longer declares ``author_chain``. The child's seat file holds the new grant and
    the child was told by a notice, which did not wake it."""
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir
    from tests.fixtures.toolkit import TOOLKIT_NAME, git
    from tests.invariants import drivers
    from tests.invariants.drivers import NEW_TOOL, brief_step, coder_edit, report_content, review_script, submit_step

    # The child's earlier turn is compacted by code alone before its job (no fork call to script).
    run_id, colead_net, child_net, coder, root = _pipeline_research(
        tmp_path, monkeypatch, config={"compaction_cold_min_tokens": 10_000_000})
    head = git(root, "rev-parse", "HEAD").strip()
    reviewer_net, compactor = drivers.ScriptedProvider(), drivers.ScriptedProvider()
    child_net.link_records = compactor
    compactor.load(["The coder added the tool and its test."])
    coded = asyncio.Event()
    edit = coder_edit()

    def edit_then_tell(message, worktree):
        try:
            return edit(message, worktree)
        finally:
            coded.set()

    coder.load([edit_then_tell])
    colead_net.load(review_script(True))
    link_open, regranted = asyncio.Event(), asyncio.Event()
    seen: dict = {}

    async def submit_once_regranted(sent):
        link_open.set()
        await regranted.wait()
        # The coder's turn has ended before the submission (its edit made, its answer drained), so the
        # submit's wait for it never meets the regrant's notice first (row K7: each coder turn starts
        # with a read of the authoring tip, which moved this race).
        await coded.wait()
        await asyncio.sleep(0.5)
        return submit_step()

    def job_turn(sent):
        seen["job_tools"] = list(sent.tools)
        return "author_chain", brief_step()[1]

    child_net.load([
        brief_step(), submit_once_regranted,
        ("author_chain", {}),  # the same turn: run on its merits, never "withdrawn"
        lambda sent: seen.setdefault("same_turn", sent.results_text()) and
        ("write_report", {"content": report_content("worker", claim="The band-totals tool was added.")}),
        ("turn_end", {"summary": "filed"}),
        job_turn,
        lambda sent: seen.setdefault("next_turn", sent.results_text()) and
        ("write_report", {"content": "# status\nsucceeded\n# answer\nThe tool is on the authoring branch.\n"}),
        ("turn_end", {"summary": "answered"}),
    ])

    async def regrant_when_open(sent):
        await link_open.wait()
        seen["child"] = re.search(r"reviewer/[A-Za-z0-9_]+", sent.results_text()).group(0)
        return "regrant", {"child": seen["child"], "grant": {}}

    def wait_after(sent):
        seen["regrant"] = sent.results_text()
        regranted.set()
        return "wait_for_reply", {"timeout_s": 240}

    reviewer_net.load([
        ("spawn", {"definition": "analyst_worker", "brief": f"Add the tool {NEW_TOOL} to the toolkit.",
                   "grant": {"author_tools": [TOOLKIT_NAME]}}),
        regrant_when_open, wait_after,
        lambda sent: ("ask", {"to": seen["child"], "brief": "# question\nIs the tool committed?\n# wanted\n"
                                                           "Yes or no, with where it is.\n"}),
        ("wait_for_reply", {"timeout_s": 240}),
        ("write_report", {"content": report_content("reviewer", assign_to="human",
                                                    claim="A child added a band-totals tool.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    seats = {"analyst_lead": {"grant": {"spawn": ["analyst_worker"], "author_tools": []}},
             "reviewer": {"grant": {"spawn": ["analyst_worker"], "author_tools": [TOOLKIT_NAME]}}}

    asyncio.run(asyncio.wait_for(_launch_holder(reviewer_net, run_id, tmp_path, seats), timeout=400))

    assert not reviewer_net.errors and not child_net.errors and not colead_net.errors and not coder.errors
    assert not child_net.script and not coder.script and not colead_net.script
    child = seen["child"]
    assert f"{child}'s grant is now spawn [], author_tools []" in seen["regrant"]
    # The open link landed: one commit on the authoring branch, its receipt under the child's source.
    log = git(root, "log", "--format=%H %s", f"{head}..HEAD").strip().splitlines()
    assert len(log) == 1 and log[0].endswith(f"Add {NEW_TOOL}")
    rows = _rows(tmp_path)
    source = next(r["data"]["source"] for r in rows if r["event"] == "spawn.task" and r["actor"] == child)
    commits = ReceiptStore.for_run(run_dir(run_id)).receipts(kind="commit")
    assert len(commits) == 1 and commits[0].source == source
    # The same turn ran its later author_chain on its merits; the next turn declares none.
    assert "File at least one link" in seen["same_turn"] and "withdrawn" not in seen["same_turn"]
    assert "author_chain" not in seen["job_tools"] and "no such tool found" in seen["next_turn"]
    (line,) = [r for r in rows if r["event"] == "unit.regrant"]
    assert line["actor"] == child and line["data"]["withdrawn"] == ["author_chain"]
    seat = next(r for r in rows if r["event"] == "unit.seat" and r["actor"] == child)
    assert yaml.safe_load(Path(seat["data"]["path"]).read_text(encoding="utf-8"))["grant"]["author_tools"] == []
    told = [r for r in rows if r["event"] == "inbox.put" and r["data"].get("to") == child
            and r["data"].get("kind") == "notice"]
    assert told and "reviewer changed your grant: spawn [], author_tools []" in told[0]["data"]["text"]
    # The notice woke nothing: the child's turns are its brief and the job, no resume.
    actions = [r["data"].get("action") for r in rows if r["event"] == "unit.turn.start" and r["actor"] == child]
    assert actions == ["brief", "job"], actions


@pytest.mark.slow
def test_a_widened_grant_is_declared_in_the_childs_next_turn_a_text_resumes(tmp_path, monkeypatch):
    """CLAUDE.md §9.7 Grants: a widened grant applies at the child's next turn start, a kept turn a text resumes
    included: its declared set grows by ``spawn`` (and ``regrant``); the turn the child was in before
    declared neither."""
    from tests.invariants.drivers import report_content
    from tests.test_spawn import _launch, _research_run

    reviewer_net, child_net, _product, run_id = _research_run(tmp_path, monkeypatch)
    offered: list[list[str]] = []
    seen: dict = {}

    def child_files(sent):
        offered.append(list(sent.tools))
        return "write_report", {"content": report_content("worker", claim="The product holds two rows.")}

    def child_resumed(sent):
        offered.append(list(sent.tools))
        return "turn_end", {"summary": "read"}

    child_net.load([child_files, ("turn_end", {"summary": "filed"}), child_resumed])

    def regrant(sent):
        seen["child"] = re.search(r"reviewer/[A-Za-z0-9_]+", sent.results_text()).group(0)
        return "regrant", {"child": seen["child"], "grant": {"spawn": ["librarian_io"]}}

    reviewer_net.load([
        ("spawn", {"definition": "analyst_worker", "brief": "Say what the product holds."}),
        ("wait_for_reply", {"timeout_s": 240}),
        regrant,
        lambda sent: ("message", {"to": seen["child"], "text": "You may now spawn a librarian."}),
        ("wait_for_reply", {"timeout_s": 240}),
        ("write_report", {"content": report_content("reviewer", assign_to="human", claim="The child was regranted.")}),
        ("turn_end", {"summary": "filed"}),
    ])

    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))

    assert not reviewer_net.errors and not child_net.errors and not child_net.script
    before, after = offered[0], offered[-1]
    assert "spawn" not in before and "regrant" not in before
    assert "spawn" in after and "regrant" in after


@pytest.mark.slow
def test_a_narrowed_grant_stays_declared_in_a_kept_turn_and_is_refused_by_its_parents_name(tmp_path, monkeypatch):
    """Review K6b A1, A2: a child granted ``spawn`` files; its parent withdraws it (twice: each regrant is
    told, the same grant given again too); woken by a text, the child's kept turn still declares
    ``spawn`` (declarations never shrink) and a call of it is answered "withdrawn by reviewer"."""
    from tests.invariants.drivers import report_content
    from tests.test_spawn import _launch, _ledger, _research_run

    reviewer_net, child_net, _product, run_id = _research_run(tmp_path, monkeypatch)
    seen: dict = {}

    def child_resumed(sent):
        seen["tools"] = list(sent.tools)
        return "spawn", {"definition": "librarian_io", "brief": "Find one paper."}

    def child_reads(sent):
        seen["refusal"] = sent.results_text()
        return "turn_end", {"summary": "read"}

    child_net.load([("write_report", {"content": report_content("worker", claim="The product holds two rows.")}),
                    ("turn_end", {"summary": "filed"}), child_resumed, child_reads])

    def regrant(sent):
        seen["child"] = re.search(r"reviewer/[A-Za-z0-9_]+", sent.results_text()).group(0)
        return "regrant", {"child": seen["child"], "grant": {}}

    reviewer_net.load([
        ("spawn", {"definition": "analyst_worker", "brief": "Say what the product holds.",
                   "grant": {"spawn": ["librarian_io"]}}),
        ("wait_for_reply", {"timeout_s": 240}),
        regrant,
        lambda sent: ("regrant", {"child": seen["child"], "grant": {"spawn": ["librarian_io"]}}),
        lambda sent: ("regrant", {"child": seen["child"], "grant": {}}),
        lambda sent: ("message", {"to": seen["child"], "text": "Please find one paper."}),
        ("wait_for_reply", {"timeout_s": 240}),
        ("write_report", {"content": report_content("reviewer", assign_to="human", claim="The child was told.")}),
        ("turn_end", {"summary": "filed"}),
    ])

    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))

    assert not reviewer_net.errors and not child_net.errors and not child_net.script
    assert "spawn" in seen["tools"]
    assert "spawn was withdrawn by reviewer" in seen["refusal"]
    notices = [r for r in _ledger(tmp_path) if r["event"] == "inbox.put" and r["data"].get("to") == seen["child"]
               and r["data"].get("kind") == "notice"]
    assert [n["data"]["text"].split(":")[1].strip().split(".")[0] for n in notices] == [
        "spawn [], author_tools []", "spawn [librarian_io], author_tools []", "spawn [], author_tools []"]


# ── quick: the refusals, through the spawn registry's own entry ──────────────────────────────────


def _registry(tmp_path, monkeypatch, parent_grant, child_definition="analyst_worker", child_grant=None):
    """A spawn registry with ``reviewer`` (granted ``parent_grant``) and its child ``reviewer/c1`` of
    ``child_definition`` (holding ``child_grant``, default none), its seat file written as a spawn writes
    it; the child unit stands in for the wired one (its seat and withdrawn tools are what a regrant reads)."""
    from types import SimpleNamespace

    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.schemas.unit import Grant
    from auto_research.units import Run, RunScope
    from auto_research.units.definitions import definition_of
    from auto_research.units.seats import add_seat
    from auto_research.units.spawn import Child, Spawner

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    run = Run(max_agents=20, max_depth=5, scope=RunScope(
        read=frozenset({"run", "papers", "toolkits", "runs", "software"}), write=frozenset({"own"}), network=True,
        environments=frozenset({"ar-analysis"})))
    parent = definition_of("reviewer").model_copy(update={"grant": parent_grant})
    run.start(parent, instance="reviewer")
    child = definition_of(child_definition).model_copy(update={"grant": child_grant or Grant()})
    run.spawn("reviewer", child, call="c1")
    seat = add_seat("rg", "reviewer/c1", child)
    spawner = Spawner(run, context=SimpleNamespace(run_id="rg", run_control=None, monitor=None))
    unit = SimpleNamespace(seat=seat, definition=child, withdrawn={})
    spawner.units = {"reviewer": SimpleNamespace(withdrawn={}), "reviewer/c1": unit}
    spawner.children["reviewer/c1"] = Child(instance="reviewer/c1", parent="reviewer", definition=child.name,
                                            source="rev-1", unit=unit, status="filed")
    return spawner, seat


@pytest.mark.parametrize(("case", "says"), [
    pytest.param("not-a-child", "reviewer/c9 is not a child unit of reviewer", id="not-a-child"),
    pytest.param("itself", "reviewer/c1 is not a child unit of reviewer/c1", id="a-child-regranting-itself"),
    pytest.param("ended", "reviewer/c1 has ended (failed)", id="ended"),
    pytest.param("beyond", "grant.spawn names reviewer, which reviewer's grant does not", id="beyond-the-parents"),
    pytest.param("cannot-work", "'literature_report' holds no briefs", id="cannot-work"),
    pytest.param("withdrawn", "regrant was withdrawn by analyst_lead", id="withdrawn-from-the-parent"),
])
def test_a_regrant_is_refused_and_changes_nothing(case, says, tmp_path, monkeypatch):
    from auto_research.schemas.unit import Grant

    parent_grant = Grant(spawn=("analyst_worker", "librarian_io"), author_tools=("research_toolkit",))
    definition = "librarian_io" if case == "cannot-work" else "analyst_worker"
    spawner, seat = _registry(tmp_path, monkeypatch, parent_grant, definition)
    parent, child, grant = "reviewer", "reviewer/c1", {"spawn": ["librarian_io"]}
    if case == "not-a-child":
        child = "reviewer/c9"
    elif case == "itself":
        parent = "reviewer/c1"
    elif case == "ended":
        spawner.children["reviewer/c1"].status = "failed"
    elif case == "beyond":
        grant = {"spawn": ["reviewer"]}
    elif case == "cannot-work":
        grant = {"author_tools": ["research_toolkit"]}
    elif case == "withdrawn":
        spawner.units["reviewer"].withdrawn["regrant"] = "analyst_lead"
    before = dict(spawner.run.instances)
    outcome = asyncio.run(spawner.regrant(parent, child, grant))
    assert outcome.is_error and outcome.text.startswith("regrant was refused: grant: ") and says in outcome.text
    assert spawner.run.instances == before and seat.path.read_bytes() == seat.path.read_bytes()
    assert not (seat.path.parent / ".versions").exists()
    assert not hasattr(spawner.children["reviewer/c1"].unit, "_apply_regrant")


def test_an_accepted_regrant_waits_for_the_childs_turn_start(tmp_path, monkeypatch):
    """Main's ruling B1: the table, the definition and the withdrawn tools change at the child's next
    turn start (``Unit._take_regrant``), never at the regrant."""
    from auto_research.schemas.unit import Grant

    spawner, seat = _registry(tmp_path, monkeypatch, Grant(spawn=("analyst_worker", "librarian_io")),
                              child_grant=Grant(spawn=("librarian_io",)))
    from auto_research.sandbox.workspace import ledger_dir, run_dir

    def files() -> dict:
        return {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in tmp_path.rglob("*") if p.is_file()}

    before = spawner.run.instances["reviewer/c1"]
    on_disk = files()
    outcome = asyncio.run(spawner.regrant("reviewer", "reviewer/c1", {}))
    unit = spawner.children["reviewer/c1"].unit
    assert not outcome.is_error and spawner.run.instances["reviewer/c1"] is before and unit.withdrawn == {}
    assert unit._regrant_seat.definition.grant == Grant()
    # A regrant writes what a spawn writes: the seat file's versions under the run folder and the run's
    # seat record beside the ledger, nothing else (main's approval of the oracle's _NON_WRITERS entry).
    written = [p for p, stamp in files().items() if on_disk.get(p) != stamp]
    allowed = (run_dir("rg").resolve(), ledger_dir("rg").resolve())
    assert written and all(any(p.resolve().is_relative_to(root) for root in allowed) for p in written), written


def test_an_interrupted_regrant_is_answered_with_what_was_done():
    import auto_research.guard.channel  # noqa: F401 — registers regrant's answer at import
    from auto_research.guard.server import OpenCall, interrupted_outcome

    call = OpenCall(instance="reviewer", turn="reviewer#1", action="review", tool="regrant", call_id="c2_0",
                    arguments={"child": "reviewer/c1_0", "grant": {}}, started=True, sequence=9,
                    iteration=1, stopped_at="2026-11-29 10:00:00 UTC")
    done = [{"event": "unit.regrant", "seq": 10, "actor": "reviewer/c1_0",
             "data": {"instance": "reviewer/c1_0", "parent": "reviewer", "grant": {"spawn": [], "author_tools": []}}}]
    assert interrupted_outcome(call, done).text == (
        "regrant was interrupted when the run stopped at 2026-11-29 10:00:00 UTC; reviewer/c1_0's grant was "
        "changed to spawn [], author_tools []; it applies from its next turn's start.")
    earlier = [{**done[0], "seq": 3}]
    assert interrupted_outcome(call, earlier).text == (
        "regrant was interrupted when the run stopped at 2026-11-29 10:00:00 UTC; reviewer/c1_0's grant was "
        "not changed. Call regrant again if you still need it.")


# ── slow: a regrant survives a stop and a resume ───────────────────────────────────────────────


@pytest.mark.slow
def test_a_regranted_child_resumes_with_its_latest_grant_and_its_withdrawn_tools(tmp_path, monkeypatch):
    """R5: a resume reads the child's latest seat file and replays its withdrawn tools from the
    ``unit.regrant`` lines: woken after the resume, the child's kept turn answers its ``spawn``
    "withdrawn by reviewer"."""
    from auto_research.hitl.commands import dispatch_command
    from auto_research.run_control import UserInterruptionError
    from tests.invariants.drivers import CLAIM, report_content
    from tests.test_orch_resume import _Connector
    from tests.test_spawn import _human_report, _ledger, _research_run
    from tests.test_spawn_resume import _fresh_nets, _launch

    reviewer_net, child_net, _product, run_id = _research_run(tmp_path, monkeypatch)
    human = _Connector()
    seen: dict = {}

    async def stop_and_hold(sent):
        await dispatch_command("/stop", human.context)
        await asyncio.Event().wait()

    def regrant(sent):
        seen["child"] = re.search(r"reviewer/[A-Za-z0-9_]+", sent.results_text()).group(0)
        return "regrant", {"child": seen["child"], "grant": {}}

    reviewer_net.load([
        ("spawn", {"definition": "analyst_worker", "brief": "Say what the product holds.",
                   "grant": {"spawn": ["librarian_io"]}}),
        ("wait_for_reply", {"timeout_s": 120}),
        regrant, stop_and_hold,
    ])
    child_net.load([("write_report", {"content": report_content("worker", claim="The product holds two rows.")}),
                    ("turn_end", {"summary": "filed"})])
    with pytest.raises(UserInterruptionError):
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human, resume=False), timeout=300))
    assert not reviewer_net.errors and not child_net.errors

    reviewer_net, child_net = _fresh_nets(monkeypatch)
    human = _Connector()
    child = seen["child"]

    def child_resumed(sent):
        seen["tools"] = list(sent.tools)
        return "spawn", {"definition": "librarian_io", "brief": "Find one paper."}

    def child_reads(sent):
        seen["refusal"] = sent.results_text()
        return "turn_end", {"summary": "read"}

    child_net.load([child_resumed, child_reads])
    reviewer_net.load([
        ("message", {"to": child, "text": "Please find one paper."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("write_report", {"content": _human_report(CLAIM)}),
        ("turn_end", {"summary": "filed"}),
    ])
    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human, resume=True), timeout=300))

    assert not reviewer_net.errors and not child_net.errors and not child_net.script
    assert "spawn" in seen["tools"] and "spawn was withdrawn by reviewer" in seen["refusal"]
    seat = next(r for r in _ledger(tmp_path) if r["event"] == "unit.seat" and r["actor"] == child)
    assert yaml.safe_load(Path(seat["data"]["path"]).read_text(encoding="utf-8"))["grant"]["spawn"] == []

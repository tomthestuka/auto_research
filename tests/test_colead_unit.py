"""Row C1 (module unit_repl; user correction and main's rulings, 2026-12-04): the co-lead is a regular MTA unit that
serves as a pipeline member, never a node of the topology. A run-only template (`colead`), its door, its driver, the
jail and its verdict through its own `turn_end`; one instance per coding link (`<holder>_l<n>_colead`, its seat file
written at the link's open, the holder its parent), each submission's review a keyed turn `review/<k>` whose reach
place `submission` is that submission's worktree, read-only. It executes (REPL and shell, no network, its own CI
store), declares no toolkit tool (its calls would stamp an uncommitted tree: everything it runs is navigation),
counts in no cap and is listed by no `list_peers`. `ReadOnlyToolProvider` loses `list_dir` altogether. The E1 rule
"an executing unit names at least one toolkit" is keyed on the reach: unless its reach reads `submission`."""

from __future__ import annotations

import asyncio

import pytest
import yaml

from auto_research.units import DefinitionError, load_definitions
from tests.test_unit_definitions import _copy_units

C1 = pytest.mark.xfail(strict=True, reason="row C1 (module unit_repl): the co-lead is not a unit yet")


@C1
def test_the_colead_is_a_run_only_executing_template_reading_the_submission():
    from auto_research.units.definitions import RUN_ONLY_DEFINITIONS

    colead = load_definitions()["colead"]
    assert "colead" in RUN_ONLY_DEFINITIONS
    assert colead.model == "analyst_colead" and colead.execution and list(colead.toolkits) == []
    assert "submission" in colead.reach.read and dict(colead.reach.stores) == {} and colead.reach.network is False
    assert colead.grant is None


@C1
def test_an_executing_unit_without_a_toolkit_loads_only_when_its_reach_reads_the_submission(tmp_path):
    """The E1 rule keyed on the reach, never the role (main's ruling)."""
    folder = _copy_units(tmp_path)
    path = folder / "analyst.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data.update(toolkits=[])
    data["reach"].update(read=["submission"], stores={})
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    load_definitions(folder)  # loads: its code is the submission's, run as navigation
    data["reach"]["read"] = ["runs"]
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(DefinitionError, match="toolkits"):
        load_definitions(folder)


@C1
def test_the_read_only_provider_lists_no_folder(tmp_path):
    import inspect

    from auto_research.agents.react import ReadOnlyToolProvider

    assert "list_dir" not in inspect.signature(ReadOnlyToolProvider).parameters
    provider = ReadOnlyToolProvider(roots=[tmp_path])
    assert "list_dir" not in {d["name"] for d in provider.tool_definitions()}


@C1
def test_a_links_review_is_a_keyed_turn_of_the_links_colead_unit_under_its_holder(tmp_path):
    """Through the oracle's production wiring: the link's co-lead is an instance whose parent is the holder, opened
    at the link's open; each review a keyed `review/<k>` turn whose reach binds the submission's worktree; it is in
    no cap's count and in no `list_peers`."""
    from tests.invariants.drivers import run_chain

    chain = asyncio.run(run_chain(tmp_path, passing=True, approved=True))
    rows = chain.run.ledger_events()
    spawned = [r["data"] for r in rows if r.get("event") == "unit.spawn"
               and str(r.get("data", {}).get("definition")) == "colead"]
    assert len(spawned) == 1, spawned
    instance = spawned[0]["instance"]
    assert spawned[0]["parent"] == "analyst_lead", spawned  # the holder (the drivers' lead seat)
    starts = [r["data"] for r in rows if r.get("event") == "unit.turn.start" and r.get("actor") == instance]
    assert starts and all(str(s.get("key", "")).startswith("review/") for s in starts), starts
    assert all(s.get("reach", {}).get("submission") for s in starts), starts
    ends = [r["data"] for r in rows if r.get("event") == "unit.turn.end" and r.get("actor") == instance]
    assert ends and ends[-1].get("outcome") == "filed", ends
    peers = [r for r in rows if r.get("event") == "channel.list_peers"]
    assert all(instance not in str(r.get("data")) for r in peers)


# ── tests added with the code (row C1) ─────────────────────────────────────────────────────────

LEAD = "analyst_lead"


def test_the_colead_counts_in_no_cap_and_a_resume_never_restores_it_as_a_child():
    """Main's ruling (3): a link's co-lead is a member of its holder on the instance table, counted in no
    cap, and its ``unit.spawn`` line is never read back as a spawned child's (``spawned_instances``)."""
    from auto_research.units.reach import run_scope
    from auto_research.units.run import Run, SpawnRefused, spawned_instances

    definitions = load_definitions()
    run = Run(max_agents=2, max_depth=5, scope=run_scope())
    run.start(definitions["analyst"], instance=LEAD)
    member = run.open_member(LEAD, f"{LEAD}_l1_colead", definitions["colead"], call="c1")
    assert member.kind == "member" and member.parent == LEAD and member.depth == 1
    assert run.subtree(LEAD) == [f"{LEAD}_l1_colead", LEAD] and run.teardown_order()[0] == f"{LEAD}_l1_colead"
    run.start(definitions["reviewer"], instance="reviewer")  # the second unit: the co-lead took no place
    with pytest.raises(SpawnRefused, match="max_agents"):
        run.start(definitions["librarian_io"], instance="librarian_io")
    rows = [{"event": "unit.spawn", "actor": f"{LEAD}_l1_colead",
             "data": {"instance": f"{LEAD}_l1_colead", "definition": "colead", "parent": LEAD, "call": "c1"}}]
    assert spawned_instances(rows) == []


@pytest.mark.slow
def test_the_holders_list_peers_names_no_colead_while_its_link_is_open(tmp_path):
    """Main's ruling (3): with the link open (its co-lead opened on the ledger), the holder's ``list_peers``
    names no co-lead."""
    from tests.invariants.drivers import NEW_TOOL, brief_step, coder_edit, open_run, review_script, submit_step

    async def go():
        async with open_run(tmp_path, pipeline=True, config={"tool_author_submit_cap": 1}) as run:
            worker = await run.turn("worker", run.file_script("worker", tool_request=NEW_TOOL))
            lead = await run.turn("lead", [brief_step(), ("list_peers", {}), submit_step(),
                                           *run.file_script("lead")],
                                  handed=[worker], coder=[coder_edit()], colead=review_script(True))
            return lead, run.ledger_events()

    lead, rows = asyncio.run(go())
    spawn = [r for r in rows if r.get("event") == "unit.spawn" and (r.get("data") or {}).get("definition") == "colead"]
    (peers,) = lead.results_named("list_peers")
    (opened,) = [r["actor"] for r in spawn]
    listed_at = next(r["sequence"] for r in rows if str(r.get("event", "")).endswith("tool_result")
                     and (r.get("data") or {}).get("tool") == "list_peers")
    assert spawn[0]["sequence"] < listed_at, "the co-lead was open when the holder listed its peers"
    assert opened not in peers.text and "colead" not in peers.text, peers.text


def _gate():
    from auto_research.schemas import GateReport
    from tests.test_review import _PASSING_JOBS

    return GateReport(passed=True, jobs=_PASSING_JOBS)


async def _until(predicate, what: str, timeout: float = 120.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not predicate():
        assert loop.time() < end, f"timed out waiting for {what}"
        await asyncio.sleep(0.02)


async def _open_colead(run, *, reopen: bool = False, number: int = 1):
    from auto_research.units.colead import open_link_colead
    from auto_research.units.pipeline import pipeline_target

    lead = run.spawner.units[LEAD]
    return await open_link_colead(holder=lead, number=number, member="openai_stand_in", target=pipeline_target(lead),
                                  table=run.spawner.run, call="c1", run_id=lead.monitor.run_id, reopen=reopen)


@pytest.mark.slow
def test_a_review_the_run_stopped_in_is_closed_interrupted_and_the_next_runs_under_a_new_key(tmp_path):
    """Main's ruling (4): a review in flight is never continued. The link's reopen at a resume reads the
    co-lead back from its seat file, closes the review turn the run stopped in ``interrupted``, and the
    submission's review runs again as a fresh keyed turn under a new key."""
    from tests.invariants.drivers import open_run, review_script
    from tests.test_review import _spec

    async def hang(_sent):
        await asyncio.Event().wait()

    async def go():
        async with open_run(tmp_path, pipeline=True) as run:
            reviews = await _open_colead(run)
            run._load_aux(colead=[hang])
            task = asyncio.ensure_future(reviews(run.toolkit_root, _spec(), _gate()))
            await _until(lambda: reviews.unit.turn_of_key("review/1") is not None, "the review's start")
            task.cancel()  # the run dies mid-review: its turn has a start and no end
            with pytest.raises(asyncio.CancelledError):
                await task
            reopened = await _open_colead(run, reopen=True)
            run._load_aux(colead=review_script(True))
            verdict = await reopened(run.toolkit_root, _spec(), _gate())
            # Review C1 F4: a link reopened whose co-lead seat was never written (a kill before it, a run
            # from before row C1) gets it written now.
            unwritten = await _open_colead(run, reopen=True, number=2)
            assert unwritten.unit.seat is not None and unwritten.unit.seat.path.is_file()
            return verdict, reviews.instance, run.ledger_events()

    verdict, instance, rows = asyncio.run(go())
    assert verdict.approved
    own = [r for r in rows if r.get("actor") == instance and str(r.get("event", "")).startswith("unit.turn.")]
    first = [r["data"] for r in own if r["data"].get("key") == "review/1"]
    assert [r["outcome"] for r in first if "outcome" in r] == ["interrupted"], first
    second = [(r["event"], r["data"].get("outcome")) for r in own if r["data"].get("key") == "review/2"]
    assert ("unit.turn.start", None) in second and ("unit.turn.end", "filed") in second, second
    assert len([r for r in rows if r.get("event") == "unit.spawn" and r.get("actor") == instance]) == 1


@pytest.mark.slow
def test_the_coleads_shell_reaches_no_network_and_no_store_and_its_turn_leaves_nothing_behind(tmp_path, monkeypatch):
    """The co-lead's shell runs over the submitted tree without network (a host port it cannot reach) and
    with no store keys of the run; a tree holding a store tool gets a throwaway CI store, whose variables
    reach the shell. At the turn's end the CI store, the shell's home and the unit's ``/tmp`` are gone."""
    import socket
    import tempfile
    import time
    from pathlib import Path

    import hashlib
    import shutil
    from auto_research.sandbox.workspace import agent_dir
    from auto_research.store import ci
    from auto_research.store.config import RemoteStore
    from tests.invariants.drivers import open_run, verdict_document
    from tests.test_gate_store import MIRROR
    from tests.test_review import _spec

    parent = Path(tempfile.mkdtemp(prefix="ar-ci-colead-", dir="/var/tmp"))
    monkeypatch.setattr(ci, "PARENT_ROOT", parent)
    # The tree is judged to hold a store tool (the fixture toolkit holds none), so its review gets a CI store.
    monkeypatch.setattr(ci, "store_tools", lambda root, target=None: ci.StoreTools(
        packages=frozenset({"demo_utils"}), writes={}, entries={}))
    monkeypatch.setattr(ci, "mirror_of", lambda config: RemoteStore(**MIRROR))
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    probe = ("python -c \"import socket\ntry:\n socket.create_connection(('127.0.0.1', %d), 2); print('REACH' + 'ED')\n"
             "except OSError as e: print('UNREACHED', e)\"; echo KEYS=$(env | grep -c '^AWS_ACCESS_KEY_ID=') ; "
             "echo ENDPOINT=$AWS_ENDPOINT_URL_S3; ls $AR_CI_PLUGINS") % port
    document = verdict_document(True, rationale="ran it", commit_summary="Add it")
    script = [[("mcp_builtin_bash_exec", {"command": probe})],
              [("write_report", {"content": document}), ("turn_end", {"summary": "approved"})]]

    async def go():
        async with open_run(tmp_path, pipeline=True) as run:
            reviews = await _open_colead(run)
            run._load_aux(colead=script)
            start = time.monotonic()
            verdict = await reviews(run.toolkit_root, _spec(), _gate())
            return verdict, reviews, run.ledger_events(), time.monotonic() - start

    try:
        verdict, reviews, rows, took = asyncio.run(go())
    finally:
        listener.close()
        leftovers = ci.sweep_leftovers()  # a store left running is ended here, and named below
    assert verdict.approved
    (output,) = [r["data"]["text"] for r in rows if r.get("actor") == reviews.instance
                 and str(r.get("event", "")).endswith(".tool_result")
                 and r["data"].get("tool") == "mcp_builtin_bash_exec"]
    assert "UNREACHED" in output and "REACHED" not in output.replace("UNREACHED", ""), output
    # The run's store keys never reach it; the CI store's variables and its relay plugin do.
    assert "KEYS=1" in output and "ENDPOINT=http://127.0.0.1:" in output and "ar_store.py" in output, output
    (start,) = [r["data"] for r in rows if r.get("actor") == reviews.instance and r.get("event") == "unit.turn.start"]
    assert start["reach"]["submission"] and start["reach"]["base"], start
    own = agent_dir(reviews.run_id, reviews.instance)
    for label in ("shell-home", "unit"):  # the shell's home and the unit's /tmp (``jail.private_tmp``), not made here
        digest = hashlib.sha256(str(Path(own).resolve()).encode()).hexdigest()[:12]
        assert not (Path(tempfile.gettempdir()) / "auto_research-jail-tmp" / f"{label}-{digest}").exists(), label
    assert leftovers == [] and not list(ci.ci_parent().iterdir()), leftovers  # the turn's CI store went with it
    shutil.rmtree(parent, ignore_errors=True)
    print(f"review with a CI store and one shell call: {took:.1f} s")


@pytest.mark.slow
def test_a_ci_store_that_does_not_start_is_the_reviews_failure_outside_the_change(tmp_path, monkeypatch):
    """Review C1 F1: a CI store (or shell) that does not start is a tool fault of the co-lead's (§9.3.8): each
    shell call of its turn is answered with it as an error, the start tried once, and the co-lead still files
    its verdict, so the holder's turn never ends on it; nothing of the turn is left."""
    import tempfile
    from pathlib import Path

    from auto_research.store import ci
    from auto_research.store.config import RemoteStore
    from tests.invariants.drivers import open_run, verdict_document
    from tests.test_gate_store import MIRROR
    from tests.test_review import _spec

    parent = Path(tempfile.mkdtemp(prefix="ar-ci-colead-", dir="/var/tmp"))
    monkeypatch.setattr(ci, "PARENT_ROOT", parent)
    monkeypatch.setattr(ci, "store_tools", lambda root, target=None: ci.StoreTools(
        packages=frozenset({"demo_utils"}), writes={}, entries={}))
    monkeypatch.setattr(ci, "mirror_of", lambda config: RemoteStore(**MIRROR))
    starts = []
    document = verdict_document(False, issues=["Its tests could not be run."], rationale="Its tests could not be run.")

    def refuse(self):
        starts.append(self)
        raise RuntimeError("the throwaway store did not start")

    monkeypatch.setattr(ci.CIStore, "start", refuse)
    call = ("mcp_builtin_bash_exec", {"command": "ls"})

    async def go():
        async with open_run(tmp_path, pipeline=True) as run:
            reviews = await _open_colead(run)
            run._load_aux(colead=[[call, call], [("write_report", {"content": document}),
                                                 ("turn_end", {"summary": "rejected"})]])
            verdict = await reviews(run.toolkit_root, _spec(), _gate())
            return verdict, reviews, run.ledger_events()

    verdict, reviews, rows = asyncio.run(go())
    assert verdict.approved is False and verdict.issues == ["Its tests could not be run."]
    assert len(starts) == 1, "a failed start is tried once per turn"
    shell = [r["data"]["text"] for r in rows if r.get("actor") == reviews.instance
             and r["event"].endswith(".tool_result") and r["data"].get("tool") == "mcp_builtin_bash_exec"]
    assert len(shell) == 2 and all("your shell did not start" in text for text in shell), shell
    assert reviews.unit.binding is None and reviews.unit.opener is None
    import shutil

    shutil.rmtree(parent, ignore_errors=True)

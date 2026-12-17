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



def test_the_colead_is_a_run_only_executing_template_reading_the_submission():
    from auto_research.units.definitions import RUN_ONLY_DEFINITIONS

    colead = load_definitions()["colead"]
    assert "colead" in RUN_ONLY_DEFINITIONS
    assert colead.model == "analyst_colead" and colead.execution and list(colead.toolkits) == []
    assert "submission" in colead.reach.read and dict(colead.reach.stores) == {} and colead.reach.network is False
    assert colead.grant is None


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


def test_the_read_only_provider_lists_no_folder(tmp_path):
    import inspect

    from auto_research.agents.react import ReadOnlyToolProvider

    assert "list_dir" not in inspect.signature(ReadOnlyToolProvider).parameters
    provider = ReadOnlyToolProvider(roots=[tmp_path])
    assert "list_dir" not in {d["name"] for d in provider.tool_definitions()}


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
def test_a_ci_store_that_does_not_start_is_the_review_turns_infrastructure_failure(tmp_path, monkeypatch):
    """Main's ruling (C1-fix 2, as for a REPL that cannot start): a CI store (or shell) that does not start ends
    the co-lead's review turn as its recorded failure, classified infrastructure, a passing failure the review
    stage restarts with a fresh turn (``sandbox.review.review_failure``), and no model is asked to retry a dead
    backend; the start is tried once and nothing of the turn is left."""
    import tempfile
    from pathlib import Path

    from auto_research.sandbox.review import review_failure
    from auto_research.agents.roles import VerdictUnfiled
    from auto_research.store import ci
    from auto_research.store.config import RemoteStore
    from tests.invariants.drivers import open_run
    from tests.test_gate_store import MIRROR
    from tests.test_review import _spec

    parent = Path(tempfile.mkdtemp(prefix="ar-ci-colead-", dir="/var/tmp"))
    monkeypatch.setattr(ci, "PARENT_ROOT", parent)
    monkeypatch.setattr(ci, "store_tools", lambda root, target=None: ci.StoreTools(
        packages=frozenset({"demo_utils"}), writes={}, entries={}))
    monkeypatch.setattr(ci, "mirror_of", lambda config: RemoteStore(**MIRROR))
    starts = []

    def refuse(self):
        starts.append(self)
        raise RuntimeError("the throwaway store did not start")

    monkeypatch.setattr(ci.CIStore, "start", refuse)
    call = ("mcp_builtin_bash_exec", {"command": "ls"})

    async def go():
        async with open_run(tmp_path, pipeline=True) as run:
            reviews = await _open_colead(run)
            run._load_aux(colead=[[call, call]])
            with pytest.raises(VerdictUnfiled) as raised:
                await reviews(run.toolkit_root, _spec(), _gate())
            return raised.value, reviews, run.ledger_events()

    failure, reviews, rows = asyncio.run(go())
    assert failure.stop == "infrastructure" and "did not start" in failure.reason, failure.reason
    classified = review_failure(failure)
    assert classified is not None and classified.passing and classified.unfiled, classified
    assert "did not start" in classified.what, classified.what
    assert len(starts) == 1, "a failed start is tried once per turn"
    (end,) = [r["data"] for r in rows if r.get("actor") == reviews.instance and r["event"] == "unit.turn.end"]
    assert end["outcome"] != "filed", end  # the review turn's recorded failure
    shell = [r["data"]["text"] for r in rows if r.get("actor") == reviews.instance
             and r["event"].endswith(".tool_result") and r["data"].get("tool") == "mcp_builtin_bash_exec"]
    assert not any("your shell did not start" in text for text in shell), shell  # no per-call error answer
    assert reviews.unit.binding is None and reviews.unit.opener is None
    import shutil

    shutil.rmtree(parent, ignore_errors=True)


# ── module colead_shell (S7 incident 2026-12-16; main's rulings the same day) ────────────────────────────


def _shell_texts(rows, instance: str) -> list[str]:
    return [r["data"]["text"] for r in rows if r.get("actor") == instance
            and str(r.get("event", "")).endswith(".tool_result") and r["data"].get("tool") == "mcp_builtin_bash_exec"]


def _one_shell_call(command: str) -> list:
    from tests.invariants.drivers import verdict_document

    document = verdict_document(True, rationale="ran it", commit_summary="Add it")
    return [[("mcp_builtin_bash_exec", {"command": command})],
            [("write_report", {"content": document}), ("turn_end", {"summary": "approved"})]]


def _bare_environment(run):
    """A pipeline environment ``ar-bare`` as the catalogue lists a built one (its build record, ``jailed``,
    and its prefix under the runtime's conda folder): a venv of this interpreter without its packages, so
    it holds no ``mcp``, as ``ar-archive`` and ``ar-xspec`` hold none; the run's own toolkit gains an untracked
    package ``bare_utils`` naming it (``tool_config.yaml`` ``env: bare``), the change a review judges."""
    import json
    import subprocess
    import sys

    from auto_research.env import agent_conda_dir

    conda = agent_conda_dir()
    prefix = conda / "envs" / "ar-bare"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(prefix)], check=True, timeout=120)
    (conda / "built").mkdir(parents=True, exist_ok=True)
    (conda / "built" / "ar-bare.json").write_text(json.dumps(
        {"name": "ar-bare", "jailed": True, "activate": None, "boot": None, "externals": []}), encoding="utf-8")
    package = run.toolkit_root / "bare_utils"
    package.mkdir()
    (package / "__init__.py").write_text('MARK = "submitted"\n', encoding="utf-8")
    (package / "tool_config.yaml").write_text("env: bare\n", encoding="utf-8")
    return prefix


@pytest.mark.slow
def test_a_review_over_a_package_naming_an_environment_without_mcp_runs_its_commands_there(tmp_path):
    """Row CS1 (S7 2026-12-16: every review of links 1 and 3 failed ``ShellStartFailed``, ``No module named
    'mcp'``): the co-lead's shell server starts in the toolkit's default environment, which carries the
    server's own packages, and each of its commands runs in the changed package's environment (the shell's
    ``use_env`` state), with the submitted tree on its Python path; the review's close records no fault."""
    from tests.invariants.drivers import open_run
    from tests.test_review import _spec

    probe = ("python -c \"import importlib.util, sys, bare_utils; print('PREFIX=' + sys.prefix); "
             "print('MCP=' + str(importlib.util.find_spec('mcp') is not None)); print('TREE=' + bare_utils.MARK)\"")

    async def go():
        async with open_run(tmp_path, pipeline=True) as run:
            prefix = _bare_environment(run)
            reviews = await _open_colead(run)
            run._load_aux(colead=_one_shell_call(probe))
            verdict = await reviews(run.toolkit_root, _spec(), _gate())
            return verdict, reviews.instance, run.ledger_events(), prefix, run.aux["colead"].sent[0].messages[0]

    verdict, instance, rows, prefix, system = asyncio.run(go())
    assert verdict.approved
    (output,) = _shell_texts(rows, instance)
    assert f"PREFIX={prefix}" in output and "MCP=False" in output and "TREE=submitted" in output, output
    # Review F5: where the shell's commands run, and why, is on the ledger and in the turn's instructions.
    (chosen,) = [r["data"] for r in rows if r.get("actor") == instance and r.get("event") == "colead.shell_env"]
    assert chosen == {"env": "ar-bare", "reason": "package environment"}, chosen
    assert system.role == "system" and "ar-bare" in system.content, system.content
    assert not [r for r in rows if r.get("event") == "colead.cleanup_failed"], "the review's close recorded a fault"


def test_a_review_over_a_package_naming_an_unbuilt_environment_says_its_shell_runs_in_the_default(tmp_path):
    """Review F5 (main's ruling): a changed package naming an environment the run's catalogue does not list (a
    change to ``envs/<name>/`` is built only in the CI pipeline) leaves the review's shell in the toolkit's default
    environment, and says so: ``colead.shell_env`` names the default and the reason, and the review turn's
    instructions name both in one line beside the submitted tree; the minted task names neither."""
    from tests.invariants.drivers import open_run, verdict_document
    from tests.test_review import _spec

    document = verdict_document(True, rationale="read it", commit_summary="Add it")

    async def go():
        async with open_run(tmp_path, pipeline=True) as run:
            package = run.toolkit_root / "ghost_utils"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "tool_config.yaml").write_text("env: ghost\n", encoding="utf-8")
            reviews = await _open_colead(run)
            run._load_aux(colead=[[("write_report", {"content": document}), ("turn_end", {"summary": "approved"})]])
            verdict = await reviews(run.toolkit_root, _spec(), _gate())
            default = reviews._settings.environment.name
            # A package naming the toolkit's default environment runs in its package's environment, the default.
            from auto_research.units.colead import _package_environment

            (package / "tool_config.yaml").write_text(f"env: {reviews.target.default_env}\n", encoding="utf-8")
            own = _package_environment(run.toolkit_root, reviews.target, reviews._settings)
            assert (own[0].name, own[1]) == (default, "package environment (the toolkit's default)"), own
            return verdict, reviews.instance, run.ledger_events(), run.aux["colead"].sent[0].messages, default

    verdict, instance, rows, messages, default = asyncio.run(go())
    assert verdict.approved
    reason = "default: ar-ghost is not built in this run (a change to envs/ runs only in the CI pipeline)"
    (chosen,) = [r["data"] for r in rows if r.get("actor") == instance and r.get("event") == "colead.shell_env"]
    assert chosen == {"env": default, "reason": reason}, chosen
    system, task = messages[0].content, messages[1].content
    (line,) = [text for text in system.splitlines() if reason in text]
    assert default in line, line
    assert "ar-ghost" not in task and reason not in task, "the minted task names the shell's environment"


@pytest.mark.slow
def test_a_reviews_shell_closes_in_the_task_that_started_it_and_leaves_no_process(tmp_path):
    """Row CS2 (S7 2026-12-16: ``colead.cleanup_failed``, "Attempted to exit cancel scope in a different task",
    after every review): the review's shell is started and closed in one host task, as every unit's shell is
    (``units.wiring._host_shell``), so its close raises nothing, records no fault, and no process it started
    outlives the review."""
    import psutil

    from tests.invariants.drivers import open_run
    from tests.test_review import _spec

    me = psutil.Process()
    before = {p.pid for p in me.children(recursive=True)}

    async def go():
        async with open_run(tmp_path, pipeline=True) as run:
            reviews = await _open_colead(run)
            run._load_aux(colead=_one_shell_call("echo HELLO-$((40 + 2))"))
            verdict = await reviews(run.toolkit_root, _spec(), _gate())
            left = [p for p in me.children(recursive=True) if p.pid not in before]
            alive = [p for p in left if p.is_running() and p.status() != psutil.STATUS_ZOMBIE]
            return verdict, reviews.instance, run.ledger_events(), [(p.pid, p.cmdline()[:3]) for p in alive]

    verdict, instance, rows, alive = asyncio.run(go())
    assert verdict.approved
    (output,) = _shell_texts(rows, instance)
    assert "HELLO-42" in output, output
    faults = [r["data"] for r in rows if r.get("event") == "colead.cleanup_failed"]
    assert not faults, faults
    assert alive == [], f"processes the review started outlive it: {alive}"


@pytest.mark.slow
def test_a_review_stopped_while_its_ci_store_starts_leaves_no_store_running(tmp_path, monkeypatch):
    """Review fix F3 (module colead_shell): a review stopped (its task cancelled) while its CI store is still
    starting in the host's thread waits for that start to return, then stops the store: once the start is
    released, no server of that store is alive, its folders are gone and no plugin file was written."""
    import hashlib
    import shutil
    import tempfile
    import threading
    from pathlib import Path

    import psutil

    from auto_research.sandbox.workspace import agent_dir
    from auto_research.store import ci
    from auto_research.store.config import RemoteStore
    from tests.invariants.drivers import open_run
    from tests.test_gate_store import MIRROR
    from tests.test_review import _spec

    parent = Path(tempfile.mkdtemp(prefix="ar-ci-colead-", dir="/var/tmp"))
    monkeypatch.setattr(ci, "PARENT_ROOT", parent)
    monkeypatch.setattr(ci, "store_tools", lambda root, target=None: ci.StoreTools(
        packages=frozenset({"demo_utils"}), writes={}, entries={}))
    monkeypatch.setattr(ci, "mirror_of", lambda config: RemoteStore(**MIRROR))
    entered, release, returned, stores = threading.Event(), threading.Event(), threading.Event(), []
    start = ci.CIStore.start

    def held(self):  # a slow store launch: production's start, entered only once the test releases it
        stores.append(self)
        entered.set()
        release.wait(120)
        try:
            return start(self)
        finally:
            returned.set()

    monkeypatch.setattr(ci.CIStore, "start", held)

    async def go():
        async with open_run(tmp_path, pipeline=True) as run:
            reviews = await _open_colead(run)
            run._load_aux(colead=_one_shell_call("ls $AR_CI_PLUGINS"))
            review = asyncio.create_task(reviews(run.toolkit_root, _spec(), _gate()))
            await _until(entered.is_set, "the CI store's start")
            review.cancel()  # the review stopped while its store starts
            await asyncio.sleep(0.5)
            release.set()
            await asyncio.gather(review, return_exceptions=True)
            await asyncio.to_thread(returned.wait, 120)
            await asyncio.sleep(0.5)  # what a close that did not wait would leave runs on here
            return reviews

    try:
        reviews = asyncio.run(go())
        (store,) = stores
        alive = [pid for pid in store._pids if psutil.pid_exists(pid)
                 and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE]
        folders = sorted(p.name for p in ci.ci_parent().iterdir())
        own = agent_dir(reviews.run_id, reviews.instance)
        digest = hashlib.sha256(str(Path(own).resolve()).encode()).hexdigest()[:12]
        unit_tmp = Path(tempfile.gettempdir()) / "auto_research-jail-tmp" / f"unit-{digest}"
        assert alive == [], f"the review's store servers outlive it: {alive}"
        assert folders == [], f"the review's store folders outlive it: {folders}"
        assert not unit_tmp.exists(), "the review's /tmp (its plugin folder) was made again after its close"
    finally:
        release.set()
        for leaked in stores:
            leaked.stop()
        ci.sweep_leftovers()
        shutil.rmtree(parent, ignore_errors=True)


# ── row C1-fix (main's rulings): a stop completed at a resume leaves the co-lead to its link's close ──────


def _row(seq, event, actor, **data):
    row = {"event": event, "actor": actor, "sequence": seq, "data": data}
    if event == "unit.spawn":  # the identity the monitor stamps on an instance's lines, as production writes it
        row["unit"] = {"instance": data["instance"], "definition": data.get("definition") or actor,
                       "parent": data.get("parent"), "call": data.get("call")}
    return row


COLEAD_OF_HOLDER = "worker_l1_colead"


def _stopped_holder_rows():
    """A run killed inside the reviewer-less stop of ``worker`` by the lead: its link and its co-lead open, the
    group marked, the holder not yet."""
    return [_row(1, "unit.spawn", "reviewer", instance="reviewer", parent=None, call=None),
            _row(2, "unit.spawn", LEAD, instance=LEAD, parent="reviewer", call=None),
            _row(3, "unit.spawn", "worker", instance="worker", definition="analyst", parent=LEAD, call="c1"),
            _row(4, "pipeline.link.open", "worker", group="worker/c2", brief_id="spec1", toolkit="absent"),
            _row(5, "unit.spawn", COLEAD_OF_HOLDER, instance=COLEAD_OF_HOLDER, definition="colead",
                 parent="worker", call="c2"),
            _row(6, "unit.stop", "worker/c2", instance="worker/c2", by=LEAD, child="worker", call="s1")]


def test_a_resumes_stopped_set_holds_no_pipeline_member():
    """Main's ruling (C1-fix 1, review F5): ``stopped_set`` and ``ledger_parents`` read no co-lead as a unit of
    the stopped subtree: its link's close ends it, as live."""
    from auto_research.units.run import ledger_parents, stopped_set

    rows = _stopped_holder_rows()
    assert COLEAD_OF_HOLDER not in ledger_parents(rows)
    assert set(stopped_set(rows)) == {"worker", "worker/c2"}


def test_a_stop_completed_at_a_resume_ends_the_colead_with_its_link_and_marks_it_never():
    """Main's ruling (C1-fix 1, review F5): completing a stop writes no ``unit.stop`` for a co-lead and does not
    order it among the units; the holder's link closes (``Pipeline.close_stopped``) and its co-lead ends
    "stopped by" the stopper before its group, as a live stop ends it."""
    import json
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

    run_id = "c1fix-f5"
    for name in (LEAD, "worker"):
        add_seat(run_id, name, definition_of("analyst"))
    path = resolve_record(run_id, "monitor.jsonl")
    rows = _stopped_holder_rows()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps({**r, "run_id": run_id}) + "\n" for r in rows), encoding="utf-8")

    async def go():
        monitor = RunMonitor(jsonl_path=path, run_id=run_id)
        control = RunControl(ledger=monitor)
        spawner = Spawner(Run.from_config(), SimpleNamespace(run_id=run_id, monitor=monitor, run_control=control,
                                                             router=SeatRouter(control, monitor=monitor)))
        spawner.run.start(definition_of("reviewer"), instance="reviewer")
        spawner.run.start(definition_of("analyst"), instance=LEAD, parent="reviewer")
        await spawner.restore(rows)
        return await spawner.complete_stops(list(read_rows(path)))

    assert asyncio.run(asyncio.wait_for(go(), timeout=60)) == ["worker"]
    written = [r for r in read_rows(path) if r["sequence"] > 6]
    assert not [r for r in written if r["event"] == "unit.stop" and r["actor"] == COLEAD_OF_HOLDER]
    ends = [r["actor"] for r in written if r["event"] == "unit.end"]
    assert ends == [COLEAD_OF_HOLDER, "worker/c2", "worker"], ends
    assert all(r["data"]["reason"] == f"stopped by {LEAD}" for r in written if r["event"] == "unit.end")
    (end,) = [r["data"] for r in written if r["event"] == "stop.end"]
    assert COLEAD_OF_HOLDER not in json.dumps(end["steps"]), end["steps"]

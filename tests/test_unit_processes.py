"""Each unit's processes (Phase 3 step 3, L1c), wired by production's seams: one shell server per
executing unit over that unit's reach, one opener per reading unit, one private ``/tmp`` per unit
shared by its REPLs and its shell, read-only to its opener, made fresh when the unit starts.

Built through ``units.wiring.wire_unit`` (``wire_seats`` calls it per seat) on a toolkit contract bound
to a committed checkout, on real ``bwrap``: the jail's answer is what is under test."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from auto_research.sandbox import jail


class _NoModel:
    """A seat's model; nothing here calls it."""


@pytest.fixture
def host(monkeypatch, tmp_path):
    """A human environment on this interpreter (it carries ``mcp``, which the shell server imports)."""
    from auto_research import env as app_env
    from auto_research.sandbox import runner
    from auto_research.sandbox.envs import Environment

    if not jail.jail_available()[0]:
        pytest.skip("the OS jail is required and bwrap cannot run here")
    monkeypatch.setattr(app_env, "agent_conda_dir", lambda: tmp_path / "conda")
    monkeypatch.setattr(runner, "_ini_env_cache", {})
    ini = tmp_path / "activate.sh"
    ini.write_text("export AR_TEST_ACTIVE=1\n")
    return Environment(name="host", prefix=Path(sys.prefix), activate=ini)


def _workers(count: int):
    from auto_research.agents.roles import AnalystAgent

    return [AnalystAgent(model=_NoModel(), prompt="p") for i in range(count)]


async def _wired(host, tmp_path, run_id: str):
    """Two workers wired as the run path wires them (``units.wiring.wire_unit``: each one's shell and
    /tmp, REPL and opener), on a toolkit contract bound to a committed checkout whose default
    environment is ``host``. Called inside the task that shuts the processes down (each shell holds
    a cancel scope of the task that started it)."""
    from auto_research import toolkit_contract
    from auto_research.units.wiring import RunContext, SandboxSettings, wire_unit

    from tests.fixtures.toolkit import commit_root

    toolkit = tmp_path / "toolkit"
    if not toolkit.exists():  # a package whose tool writes the unit's /tmp, committed (a REPL boots on a commit)
        (toolkit / "tmpprobe").mkdir(parents=True)
        (toolkit / "tmpprobe" / "__init__.py").write_text(
            "def write(text):\n"
            "    with open('/tmp/from_the_repl.txt', 'w') as handle:\n"
            "        handle.write(text)\n"
            "    return {'stdout': 'ok'}\n")
        commit_root(toolkit)
    orch = {"toolkits": [{"name": "research_toolkit", "root": str(toolkit), "template_package": "x_utils",
                          "authoring_branch": "ai", "default_env": "analysis"}], "disabled_tools": []}
    toolkit_contract.bind(orch)  # unbound after the test (tests/conftest.py)
    workers = _workers(2)
    run = RunContext(run_id=run_id, orch=orch, sandbox_settings=SandboxSettings(environment=host))
    for i, worker in enumerate(workers):
        await wire_unit(worker, f"analyst_worker_{i}", run)
    return workers, run.sandboxes, run.processes


async def _bash(sandbox, command: str) -> dict:
    return await sandbox.call_mcp_tool("mcp.builtin.bash_exec", {"command": command})


@pytest.mark.slow
def test_a_workers_shell_writes_its_own_folder_and_not_its_peers(host, tmp_path):
    """One shell server per worker: worker 0's shell writes its folder, reads worker 1's (its reach
    reads every run's workspace), and cannot write or replace it (one shared server could)."""
    from auto_research.sandbox.workspace import agent_dir

    run_id = "l1c-shells"
    own, peer = agent_dir(run_id, "analyst_worker_0"), agent_dir(run_id, "analyst_worker_1")

    async def go():
        workers, sandboxes, processes = await _wired(host, tmp_path, run_id)
        try:
            (peer / "notes.txt").write_text("peer's\n")
            return processes, [await _bash(sandboxes[0], command) for command in (
                f"touch {own}/mine && echo ok", f"cat {peer}/notes.txt", f"touch {peer}/planted",
                f"mv {peer} {own}/moved")]
        finally:
            await processes.shutdown()

    processes, (mine, read, planted, moved) = asyncio.run(go())
    assert mine["exit_code"] == 0 and (own / "mine").exists(), mine
    assert read["exit_code"] == 0 and read["stdout"] == "peer's\n", read
    assert planted["exit_code"] != 0 and not (peer / "planted").exists(), planted
    assert moved["exit_code"] != 0 and peer.is_dir(), moved
    assert processes.shell("analyst_worker_0") is not processes.shell("analyst_worker_1")


@pytest.mark.slow
def test_a_units_tmp_is_shared_by_its_shell_and_opener_its_own_and_fresh_at_its_start(host, tmp_path):
    """[F29], the opener half: a file the shell wrote to /tmp is the one ``/tmp/...`` opens for that
    unit; the peer's /tmp is another; what an earlier start left is gone; the run's end removes it.
    (That a call's input then names ``/tmp/...`` comes with L1d, which hashes inputs through the
    opener.)"""
    from auto_research.units.wiring import unit_tmp

    run_id = "l1c-tmp"
    stale = unit_tmp(run_id, "analyst_worker_0") / "left-by-an-earlier-start"
    stale.write_text("old\n")
    tmps = [unit_tmp(run_id, f"analyst_worker_{i}") for i in range(2)]
    workers = []

    async def go():
        wired, sandboxes, processes = await _wired(host, tmp_path, run_id)
        workers.extend(wired)
        try:
            assert not stale.exists(), "the unit's /tmp was not made fresh at its start"
            wrote = await _bash(sandboxes[0], "echo from-the-shell > /tmp/f29.txt && echo ok")
            with workers[0].opener.open("/tmp/f29.txt") as handle:
                seen = handle.read()
            with pytest.raises(FileNotFoundError):
                workers[1].opener.open("/tmp/f29.txt")
            return wrote, seen
        finally:
            await processes.shutdown()

    wrote, seen = asyncio.run(go())
    assert wrote["exit_code"] == 0, wrote
    assert seen == b"from-the-shell\n"
    assert not any(tmp.exists() for tmp in tmps), "the run's end left a unit's /tmp behind"
    assert not any(worker.opener.is_alive for worker in workers)


@pytest.mark.slow
def test_a_units_repl_and_shell_share_its_tmp_and_a_restart_keeps_it(host, tmp_path):
    """The REPL writes the unit's /tmp, the shell reads it; a REPL restart (a failure, an environment
    change, a commit) leaves it as it was: only the unit's start makes it fresh."""
    run_id = "l1c-repl"

    async def go():
        workers, sandboxes, processes = await _wired(host, tmp_path, run_id)
        try:
            wrote = await sandboxes[0].call_tool("tmpprobe", "write", {"text": "from the repl"})
            seen = await _bash(sandboxes[0], "cat /tmp/from_the_repl.txt")
            await sandboxes[0].restart()
            after = await _bash(sandboxes[0], "cat /tmp/from_the_repl.txt")
            peer = await _bash(sandboxes[1], "cat /tmp/from_the_repl.txt")
            return wrote, seen, after, peer
        finally:
            for sandbox in sandboxes:
                await sandbox.shutdown()
            await processes.shutdown()

    wrote, seen, after, peer = asyncio.run(go())
    assert wrote["exit_code"] == 0, wrote
    assert seen["stdout"] == "from the repl" and after["stdout"] == "from the repl", (seen, after)
    assert peer["exit_code"] != 0, "a peer's shell sees this unit's /tmp"


def _children() -> set[int]:
    import psutil

    return {p.pid for p in psutil.Process().children(recursive=True)}


#: How long a process a teardown ended may take to leave the process table. A jail is two bwraps: the
#: teardown waits for the outer, which can be gone while the inner (pid 1 of the jail's namespace, and
#: after a kill its command too) is still in its kernel exit, reparented, its command line already gone.
#: Measured gone 0.2 to 54 ms after the teardown under load (2026-12-17, two other pytests at -n 2
#: beside it; 7 of 30 runs caught one); a process nothing ended never leaves within the test, so the
#: bound only decides how long a failure takes.
_EXIT_GRACE_S = 5.0

#: How long the run's own tasks may take to finish closing once a cancel cut the teardown short: the
#: shell the cancel cut goes on closing in its task, bounded by the mcp client's wait for its exit and
#: then its terminate step (2 s each, ``mcp.client.stdio``); a shell the teardown never stopped waits
#: forever, so the bound only decides how long a failure takes.
_CLOSE_BOUND_S = 10.0


def _outliving(pids: set[int]) -> dict[int, str]:
    """Each of ``pids`` still running (a zombie has ended) once ``_EXIT_GRACE_S`` has passed, with its
    status; returns as soon as none is."""
    import time

    import psutil

    def running() -> dict[int, str]:
        out = {}
        for pid in pids:
            try:
                status = psutil.Process(pid).status()
            except psutil.NoSuchProcess:
                continue
            if status != psutil.STATUS_ZOMBIE:
                out[pid] = status
        return out

    deadline = time.monotonic() + _EXIT_GRACE_S
    while (alive := running()) and time.monotonic() < deadline:
        time.sleep(0.01)
    return alive


@pytest.mark.slow
def test_a_cancelled_teardown_still_ends_every_shell_and_opener_and_removes_every_tmp(host, tmp_path):
    """A stop's bounded step (or an outer cancel) that cuts ``UnitProcesses.shutdown`` short still
    closes every shell and every opener and removes each unit's /tmp, each handed to the processes by
    ``wire_unit``."""
    from auto_research.units.wiring import unit_tmp

    before = _children()
    run_id = "l1c-cancel"
    tmps = [unit_tmp(run_id, f"analyst_worker_{i}") for i in range(2)]
    workers = []

    async def go():
        wired, sandboxes, processes = await _wired(host, tmp_path, run_id)
        workers.extend(wired)
        assert {id(w.opener) for w in workers} <= {id(o) for o in processes.openers}
        assert set(tmps) <= set(processes.tmps)
        for worker in workers:  # every unit started: its opener and its shell (each lazy, R2g)
            worker.opener.start()
            await processes.start(worker.agent_key)
        assert all(processes.started(w.agent_key) for w in workers)
        started = _children() - before
        assert started and all(w.opener.is_alive for w in workers)
        with pytest.raises((TimeoutError, asyncio.CancelledError)):
            await asyncio.wait_for(processes.shutdown(), timeout=0.01)
        # The processes are read here, inside the loop, once the run's own tasks have finished, none of
        # them cancelled: what ended them is the teardown, never asyncio.run's cancel of the tasks it left.
        if others := asyncio.all_tasks() - {asyncio.current_task()}:
            await asyncio.wait(others, timeout=_CLOSE_BOUND_S)
        return _outliving(started)

    alive = asyncio.run(go())
    assert not alive, f"processes outlived the cancelled teardown: {alive}"
    assert not any(w.opener.is_alive for w in workers)
    assert not any(tmp.exists() for tmp in tmps), "a unit's /tmp outlived the cancelled teardown"


def test_the_reviewers_reach_roots_are_made_before_its_opener_and_its_tmp_is_its_own(tmp_path, monkeypatch):
    """A reach root the runtime owns and that does not exist yet (a fresh papers folder) is made as the
    unit is wired, so its opener binds it; the reviewer executes (row E1), so its opener reads the unit's
    own /tmp, made fresh at its wiring, rather than one of its own."""
    from auto_research import env as app_env
    from auto_research.agents.roles import ReviewerAgent
    from auto_research.units.wiring import RunContext, wire_unit
    from tests.doubles import NoCallModel

    papers = tmp_path / "papers-not-yet"
    monkeypatch.setattr(app_env, "papers_dir", lambda: papers)
    reviewer = ReviewerAgent(model=NoCallModel())
    asyncio.run(wire_unit(reviewer, "reviewer", RunContext(run_id="l1c-roots")))
    assert papers.is_dir(), "the papers folder was not made before the reviewer's opener"
    assert str(papers.resolve()) in reviewer.opener.roots
    from auto_research.units.wiring import unit_tmp

    assert not reviewer.opener.owns_tmp and Path(reviewer.opener.policy.tmp) == unit_tmp("l1c-roots", "reviewer")
    reviewer.opener.close()


def test_the_shells_bytecode_prefix_lies_in_its_own_home():
    """``bash_exec``'s writable bytecode prefix is the shell's home, never the unit's shared /tmp, which
    its REPLs' tools write too."""
    from auto_research.sandbox.builtin_server import COMMAND_PYCACHE

    assert COMMAND_PYCACHE.startswith(jail.JAIL_HOME_AT + "/")

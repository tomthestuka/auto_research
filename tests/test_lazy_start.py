"""One lazy start for every unit (Phase 3 step 5, row R2g; user ruling Q7, 2026-11-23).

A unit's REPL starts at its first turn, starting units included; its shell server at its first
shell-server call (row TT, main's ruling: lazy start at first use, as another toolkit's REPL); an agent
runtime's process in its driver; an opener at its first read; the wiring starts none. The tools a
shell declares come from the launch probe (``units.wiring.shell_listing``: the real server started
once in the toolkit's default environment, listed, closed), which is also preflight's
``shell_server`` environment check.

Quick: ``UnitProcesses`` through its entry points over a stand-in client (the MCP stdio server lies
outside the code under test): nothing starts at ``add_shell``, a start runs once for every caller,
the shell is started and closed in one host task, a failed start raises again, a shutdown closes only
what started.

Slow: production's ``run_research`` (the spawn tests' scripted run, ``tests/test_spawn.py``): a worker
seat nothing reaches starts no shell or REPL during a whole run, a spawned worker's REPL starts at its
first turn and its shell at its first shell call, a unit whose turns call no shell starts none, a
``/stop`` before any worker turn closes no process of a worker, and a shell that cannot start is the
child's recorded failure, told to its parent.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tests.fixtures.store_records import RECORD as STORE_RECORD


# ── quick: UnitProcesses ──────────────────────────────────────────────────────────────────────


class _Client:
    """A stand-in for ``MCPToolClient``: records which task started and closed it."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.starts: list[asyncio.Task] = []
        self.closes: list[asyncio.Task] = []

    async def start(self) -> None:
        self.starts.append(asyncio.current_task())
        await asyncio.sleep(0.01)
        if self.fail:
            raise OSError("the server did not start")

    async def shutdown(self) -> None:
        self.closes.append(asyncio.current_task())

    async def call_tool(self, kind, arguments, **kwargs):
        return {"exit_code": 0, "stdout": "ran", "stderr": ""}


class _Listing:
    def list_kinds(self):
        return ["mcp.builtin.bash_exec"]

    def describe(self, kind):
        return "run a command"

    def schema(self, kind):
        return {"type": "object", "properties": {}}


def test_a_shell_starts_once_at_its_start_in_a_host_task_and_closes_there(tmp_path):
    from auto_research.units.wiring import UnitProcesses

    async def scenario():
        processes = UnitProcesses()
        client, idle = _Client(), _Client()
        processes.add_shell("w0", lambda: client, tmp_path / "t0", _Listing())
        processes.add_shell("w1", lambda: idle, tmp_path / "t1", _Listing())
        assert not client.starts and processes.list_kinds() == ["mcp.builtin.bash_exec"]
        assert not processes.started("w0")
        await asyncio.gather(processes.start("w0"), processes.start("w0"), processes.start("w0"))
        await processes.start("w0")
        assert len(client.starts) == 1 and processes.started("w0") and not processes.started("w1")
        assert client.starts[0] is not asyncio.current_task(), "started in a host task of its own"
        await processes.shutdown()
        return client, idle

    client, idle = asyncio.run(scenario())
    assert client.closes == client.starts, "closed by the task that started it"
    assert not idle.starts and not idle.closes, "a shell that never started is not closed"


def test_a_shell_reached_outside_a_turn_starts_at_its_first_call(tmp_path):
    from auto_research.units.wiring import UnitProcesses

    async def scenario():
        processes = UnitProcesses()
        client = _Client()
        handle = processes.add_shell("w0", lambda: client, tmp_path / "t0", _Listing())
        result = await handle.call_tool("mcp.builtin.bash_exec", {"command": "ls"})
        await processes.shutdown()
        return client, result

    client, result = asyncio.run(scenario())
    assert result["stdout"] == "ran" and len(client.starts) == 1 and len(client.closes) == 1


def test_a_failed_start_raises_for_every_caller_and_the_half_started_shell_is_closed(tmp_path):
    from auto_research.units.wiring import UnitProcesses

    async def scenario():
        processes = UnitProcesses()
        client = _Client(fail=True)
        processes.add_shell("w0", lambda: client, tmp_path / "t0", _Listing())
        raised = []
        for _ in range(2):
            with pytest.raises(OSError) as info:
                await processes.start("w0")
            raised.append(str(info.value))
        await processes.shutdown()  # the start's failure is the unit's, never the teardown's
        return client, raised

    client, raised = asyncio.run(scenario())
    assert raised == ["the server did not start"] * 2 and len(client.starts) == 1
    assert client.closes == client.starts


class _HungClient(_Client):
    """A server whose start never answers (a hung ``session.initialize``)."""

    async def start(self) -> None:
        self.starts.append(asyncio.current_task())
        await asyncio.Event().wait()


def test_no_shell_starts_after_the_teardown(tmp_path):
    """R2g review: a start after ``shutdown`` (a turn racing the run's end) raises, as the turn's
    recorded end, and leaves no shell nobody would close."""
    from auto_research.units.wiring import UnitProcesses

    async def scenario():
        processes = UnitProcesses()
        client = _Client()
        processes.add_shell("w0", lambda: client, tmp_path / "t0", _Listing())
        await processes.shutdown()
        with pytest.raises(RuntimeError, match="closed with the run"):
            await processes.start("w0")
        return client

    client = asyncio.run(scenario())
    assert not client.starts and not client.closes


def test_a_hung_start_is_cut_by_the_teardown_and_closed_in_its_own_task(tmp_path):
    from auto_research.units.wiring import UnitProcesses

    async def scenario():
        processes = UnitProcesses()
        client = _HungClient()
        processes.add_shell("w0", lambda: client, tmp_path / "t0", _Listing())
        starting = asyncio.ensure_future(processes.start("w0"))
        await asyncio.sleep(0.05)
        await asyncio.wait_for(processes.shutdown(), timeout=5)  # neither hangs nor raises
        with pytest.raises(RuntimeError, match="cancelled"):
            await starting
        return client

    client = asyncio.run(scenario())
    assert client.closes == client.starts and len(client.starts) == 1


def test_a_start_past_its_bound_is_the_units_failure(tmp_path, monkeypatch):
    from auto_research import env
    from auto_research.units import wiring

    waits = env.runtime_timeouts()._replace(shell_start_s=0.05)
    monkeypatch.setattr(env, "runtime_timeouts", lambda: waits)

    async def scenario():
        processes = wiring.UnitProcesses()
        client = _HungClient()
        processes.add_shell("w0", lambda: client, tmp_path / "t0", _Listing())
        with pytest.raises(TimeoutError):
            await processes.start("w0")
        with pytest.raises(TimeoutError):  # permanent for the unit: not started again
            await processes.start("w0")
        await processes.shutdown()
        return client

    client = asyncio.run(scenario())
    assert len(client.starts) == 1 and client.closes == client.starts


# ── slow: production's run_research ───────────────────────────────────────────────────────────


def _watch(monkeypatch, run_id: str) -> list[tuple[str, str, bool]]:
    """Record every shell server started or closed (``("start" | "close", the server's argv and cwd,
    whether it had started)``) and every REPL started or closed (``("repl start" | "repl close",
    its work folder, whether a process was up)``), around production's own methods."""
    from auto_research.sandbox.mcp_client import MCPToolClient
    from auto_research.sandbox.persistent import PersistentSandbox

    seen: list[tuple[str, str, bool]] = []
    start, close = MCPToolClient.start, MCPToolClient.shutdown
    repl_start, repl_close = PersistentSandbox.start, PersistentSandbox.shutdown

    def where(client) -> str:
        server = client._servers[0]
        return " ".join([server["command"], *server.get("args", []), str(server.get("cwd"))])

    async def started(self):
        seen.append(("start", where(self), True))
        return await start(self)

    async def closed(self):
        seen.append(("close", where(self), bool(self._sessions)))
        return await close(self)

    async def repl_started(self):
        seen.append(("repl start", str(self._workdir), True))
        return await repl_start(self)

    async def repl_closed(self):
        seen.append(("repl close", str(self._workdir), self._proc is not None))
        return await repl_close(self)

    monkeypatch.setattr(MCPToolClient, "start", started)
    monkeypatch.setattr(MCPToolClient, "shutdown", closed)
    monkeypatch.setattr(PersistentSandbox, "start", repl_started)
    monkeypatch.setattr(PersistentSandbox, "shutdown", repl_closed)
    return seen


def _unit_events(seen, unit_dir: Path) -> list[tuple[str, bool]]:
    """What happened to the processes of the unit whose folder is ``unit_dir``: ``(kind, up)``."""
    return [(kind, up) for kind, where, up in seen if (where == str(unit_dir) if kind.startswith("repl")
                                                       else f" {unit_dir} " in f" {where} ")]


def _launch(reviewer_net, run_id, tmp_path, *, workers: int, human=None):
    """Production's ``run_research`` on the default topology with ``workers`` working analyst seats
    nobody briefs (``tests.test_spawn._launch``)."""
    from tests.test_spawn import _launch as launch

    return launch(reviewer_net, run_id, tmp_path, human=human, workers=workers)


@pytest.mark.slow
def test_a_unit_nothing_reaches_starts_no_process_and_a_spawned_one_starts_at_its_first_turn(tmp_path, monkeypatch):
    from auto_research.sandbox.workspace import agent_dir
    from tests.invariants.drivers import handles_in, handles_shown, report_content, tool_named
    from tests.test_spawn import _ledger, _research_run

    from auto_research.units import wiring

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    monkeypatch.setattr(wiring, "_LISTINGS", {})  # this run's launch probe runs (the process keeps listings)
    seen = _watch(monkeypatch, run_id)
    child = source = "band_worker"
    ledger_at_start: list[list[str]] = []
    requests_at_start: list[int] = []
    from auto_research.sandbox.mcp_client import MCPToolClient

    recorded_start = MCPToolClient.start

    async def start_reads_the_ledger(self):
        if str(agent_dir(run_id, child)) in " ".join(self._servers[0].get("args", [])):
            ledger_at_start.append([f"{r['actor']} {r['event']}" for r in _ledger(tmp_path)])
            requests_at_start.append(len(child_net.sent))
        return await recorded_start(self)

    monkeypatch.setattr(MCPToolClient, "start", start_reads_the_ledger)
    reviewer_net.load([
        ("spawn", {"definition": "analyst", "name": child, "brief": f"Run the band summary on {product}."}),
        ("wait_for_reply", {"timeout_s": 120}),
        lambda sent: ("write_report", {"content": report_content(
            "reviewer", claim=f"The band ratio is {{{{{handles_in(sent.user_text(), source, 'r')[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([
        lambda sent: (tool_named(sent, "band_pa_summary"), {"csv_path": str(product), "src": dict(STORE_RECORD)}),
        lambda sent: (tool_named(sent, "bash_exec"), {"command": "true"}),
        lambda sent: ("write_report", {"content": report_content(
            "worker", claim=f"The band ratio is {{{{{handles_shown(sent, source, 'r')[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])

    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, workers=1),
                                          timeout=300))

    assert result.verdict.title and not reviewer_net.errors and not child_net.errors
    # The worker seat nothing reached: no shell and no REPL process, the whole run.
    idle = _unit_events(seen, agent_dir(run_id, "analyst_worker_0"))
    assert not [kind for kind, _ in idle if kind in ("start", "repl start")], seen
    assert not [kind for kind, up in idle if up], "nothing of the idle worker's was up to close"
    # The spawned worker: its REPL started at its turn's start, its shell at its first shell call (after
    # its toolkit call had run), once each.
    mine = [kind for kind, _ in _unit_events(seen, agent_dir(run_id, child))]
    assert mine.count("start") == 1 and mine.count("repl start") == 1, mine
    assert mine.index("repl start") < mine.index("start"), mine
    (at_start,) = ledger_at_start
    assert f"{child} unit.turn.start" in at_start and f"{child} unit.spawn" in at_start
    assert requests_at_start == [2], requests_at_start  # its shell call was its second request
    # The reviewer, whose turns called no shell, started none (row TT): its REPL alone.
    theirs = [kind for kind, _ in _unit_events(seen, agent_dir(run_id, "reviewer"))]
    assert "start" not in theirs and theirs.count("repl start") == 1, theirs
    # The tools its shell declared came from the launch probe: one server started in its own folder.
    probes = [where for kind, where, _ in seen if kind == "start" and where.endswith("probes/shell")]
    assert probes, seen


@pytest.mark.slow
def test_a_stop_before_any_worker_turn_closes_no_process_of_a_worker(tmp_path, monkeypatch):
    from auto_research.hitl.commands import dispatch_command
    from auto_research.run_control import UserInterruptionError
    from auto_research.sandbox.workspace import agent_dir
    from tests.test_spawn import _ledger, _research_run
    from tests.doubles import CommandsConnector

    reviewer_net, _child_net, _product, run_id = _research_run(tmp_path, monkeypatch)
    seen = _watch(monkeypatch, run_id)
    human = CommandsConnector()

    async def stop(sent):
        await dispatch_command("/stop", human.context)
        await asyncio.Event().wait()

    reviewer_net.load([stop])
    with pytest.raises(UserInterruptionError):
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, workers=1, human=human),
                                     timeout=300))
    events = _unit_events(seen, agent_dir(run_id, "analyst_worker_0"))
    assert not [kind for kind, _ in events if kind in ("start", "close", "repl start")], seen
    assert not [kind for kind, up in events if up], "no process of the worker was up to close"
    ends = [r["actor"] for r in _ledger(tmp_path) if r["event"] == "unit.end"]
    assert "analyst_worker_0" in ends and "reviewer" in ends


@pytest.mark.slow
def test_a_shell_that_cannot_start_is_the_childs_recorded_failure_told_to_its_parent(tmp_path, monkeypatch):
    from auto_research.sandbox.mcp_client import MCPToolClient
    from auto_research.sandbox.workspace import agent_dir
    from tests.invariants.drivers import CLAIM, tool_named
    from tests.test_spawn import _human_report, _ledger, _research_run

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    child = "band_worker"
    real = MCPToolClient.start

    async def refuse_the_childs(self):
        if str(agent_dir(run_id, child)) in " ".join(self._servers[0].get("args", [])):
            raise OSError("the jail could not start the shell")
        return await real(self)

    monkeypatch.setattr(MCPToolClient, "start", refuse_the_childs)
    seen: list[str] = []

    def write(sent):
        seen.append(sent.user_text())
        return ("write_report", {"content": _human_report(CLAIM)})

    reviewer_net.load([
        ("spawn", {"definition": "analyst", "name": child, "brief": f"Run the band summary on {product}."}),
        ("wait_for_reply", {"timeout_s": 120}),
        write,
        ("turn_end", {"summary": "filed"}),
    ])
    # Its first shell call starts the shell (row TT), whose failure ends the turn: no later request.
    child_net.load([lambda sent: (tool_named(sent, "bash_exec"), {"command": "true"}),
                    ("turn_end", {"summary": "never reached"})])
    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, workers=0), timeout=300))

    assert result.verdict.title and len(child_net.sent) == 1, "the shell call was the child's last request"
    rows = _ledger(tmp_path)
    (end,) = [r["data"] for r in rows if r["actor"] == child and r["event"] == "unit.turn.end"]
    assert end["outcome"] != "filed" and "jail could not start the shell" in json.dumps(end)
    (report,) = [r["data"] for r in rows if r["event"] == "spawn.report"]
    assert not report["filed"] and "jail could not start the shell" in report["error"]
    assert f"[Report from {child}]" in seen[0] and "ended without a report" in seen[0]


@pytest.mark.slow
def test_wiring_starts_no_process_and_the_shells_command_is_built_at_its_start(tmp_path, monkeypatch):
    """Row TT (main's ruling): a unit's wiring starts no process, as R2g claims; its shell's command,
    whose build sources the environment's activation and seeds the bytecode cache of a new environment
    state (each a process), is built at the shell's start. The launch probe's listing is taken first, as
    the launch takes it; the cache is then emptied, as for an environment rebuilt mid-run before a child
    is spawned. Every process this interpreter starts is watched through ``subprocess.Popen`` (asyncio's
    subprocesses, the MCP client's included, are started through it). The MCP client's own start is the
    stand-in (the server process lies outside the code under test)."""
    import shutil
    import subprocess
    import sys

    from auto_research import env as app_env, toolkit_contract
    from auto_research.agents.roles import AnalystAgent
    from auto_research.sandbox.envs import Environment
    from auto_research.sandbox.mcp_client import MCPToolClient
    from auto_research.units import wiring
    from auto_research.units.wiring import RunContext, SandboxSettings, shell_listing, wire_unit
    from tests.fixtures.toolkit import commit_root

    if not Path("/usr/bin/bwrap").exists():
        pytest.skip("needs bwrap (the bytecode seed runs jailed)")
    monkeypatch.setenv(app_env.RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    monkeypatch.setattr(app_env, "agent_conda_dir", lambda: tmp_path / "conda")
    monkeypatch.setattr(MCPToolClient, "start", lambda self: asyncio.sleep(0))
    monkeypatch.setattr(MCPToolClient, "list_kinds", lambda self: [])
    monkeypatch.setattr(wiring, "_LISTINGS", {})  # this test's launch probe runs (the process keeps listings)
    ini = tmp_path / "activate.sh"
    ini.write_text("export A=1\n")
    toolkit = tmp_path / "toolkit"
    toolkit.mkdir()
    commit_root(toolkit)
    orch = {"toolkits": [{"name": "research_toolkit", "root": str(toolkit), "template_package": "x_utils",
                          "authoring_branch": "ai", "default_env": "analysis"}], "disabled_tools": []}
    toolkit_contract.bind(orch)  # unbound after the test (tests/conftest.py)
    settings = SandboxSettings(environment=Environment(name="host", prefix=Path(sys.prefix), activate=ini))
    run = RunContext(run_id="r1", orch=orch, sandbox_settings=settings)
    unit = AnalystAgent(model=object(), prompt="p")
    started: list[str] = []
    real = subprocess.Popen.__init__

    def watched(self, args, *a, **k):
        started.append(" ".join(map(str, args)) if isinstance(args, (list, tuple)) else str(args))
        return real(self, args, *a, **k)

    async def scenario():
        await shell_listing(settings, toolkit_contract.toolkit(orch))  # the launch probe's, taken first
        shutil.rmtree(app_env.runtime_data_dir() / "pycache")  # a new environment state: no cache yet
        monkeypatch.setattr(subprocess.Popen, "__init__", watched)
        await wire_unit(unit, "analyst_worker_0", run)
        at_wiring = list(started)
        await run.processes.start("analyst_worker_0")
        await run.processes.shutdown()
        return at_wiring

    at_wiring = asyncio.run(scenario())
    assert at_wiring == [], f"the wiring started processes: {[argv[:200] for argv in at_wiring]}"
    assert any("bwrap" in argv for argv in started), "the shell's start seeded the cache"
    assert any((app_env.runtime_data_dir() / "pycache").iterdir())

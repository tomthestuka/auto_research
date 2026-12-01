"""One lazy start for every unit (Phase 3 step 5, row R2g; user ruling Q7, 2026-11-23).

A unit's processes (its shell server, its REPL; an agent runtime's process in its driver; an opener at
its first read) start at its first turn, starting units included; the wiring starts none. The tools a
shell declares come from the launch probe (``units.wiring.shell_listing``: the real server started
once in the toolkit's default environment, listed, closed), which is also preflight's
``shell_server`` environment check.

Quick: ``UnitProcesses`` through its entry points over a stand-in client (the MCP stdio server lies
outside the code under test): nothing starts at ``add_shell``, a start runs once for every caller,
the shell is started and closed in one host task, a failed start raises again, a shutdown closes only
what started.

Slow: production's ``run_research`` (the spawn tests' scripted run, ``tests/test_spawn.py``): a worker
seat nothing reaches starts no shell or REPL during a whole run, a spawned worker's shell and REPL start
at its first turn, a ``/stop`` before any worker turn closes no process of a worker, and a shell that
cannot start is the child's recorded failure, told to its parent.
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
        processes.add_shell("w0", client, tmp_path / "t0", _Listing())
        processes.add_shell("w1", idle, tmp_path / "t1", _Listing())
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
        handle = processes.add_shell("w0", client, tmp_path / "t0", _Listing())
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
        processes.add_shell("w0", client, tmp_path / "t0", _Listing())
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
        processes.add_shell("w0", client, tmp_path / "t0", _Listing())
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
        processes.add_shell("w0", client, tmp_path / "t0", _Listing())
        starting = asyncio.ensure_future(processes.start("w0"))
        await asyncio.sleep(0.05)
        await asyncio.wait_for(processes.shutdown(), timeout=5)  # neither hangs nor raises
        with pytest.raises(RuntimeError, match="cancelled"):
            await starting
        return client

    client = asyncio.run(scenario())
    assert client.closes == client.starts and len(client.starts) == 1


def test_a_start_past_its_bound_is_the_units_failure(tmp_path, monkeypatch):
    from auto_research.units import wiring

    monkeypatch.setattr(wiring, "SHELL_START_TIMEOUT_S", 0.05)

    async def scenario():
        processes = wiring.UnitProcesses()
        client = _HungClient()
        processes.add_shell("w0", client, tmp_path / "t0", _Listing())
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


def _launch(reviewer_net, run_id, tmp_path, *, workers, human=None):
    from auto_research import run_research
    from auto_research.agents.roles import ReviewerAgent
    from auto_research.models.types import ModelHandle, RoleModelConfig
    from auto_research.schemas import ResearchRequest
    from tests.invariants.drivers import QUESTION
    from tests.seats import no_call_lead
    from tests.test_spawn import _NeverRouted

    reviewer = ReviewerAgent(model=ModelHandle(
        role="reviewer", provider=reviewer_net,
        config=RoleModelConfig(name="fake", provider="anthropic", model="fake")))
    never = _NeverRouted()
    return run_research(
        ResearchRequest(question=QUESTION), reviewer=reviewer, io_agent=never, retrieval=None,
        workers=workers, lead=no_call_lead(), consensus=never, max_iterations=1, chatter=10, run_id=run_id,
        monitor_jsonl=tmp_path / "monitor.jsonl", report_formats=[], human_handler=human,
    )


def _idle_worker():
    from auto_research.agents.roles import AnalystWorkerAgent
    from tests.seats import NoCallModel

    return AnalystWorkerAgent(model=NoCallModel(), worker_index=0)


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
    from auto_research.sandbox.mcp_client import MCPToolClient

    recorded_start = MCPToolClient.start

    async def start_reads_the_ledger(self):
        if str(agent_dir(run_id, child)) in " ".join(self._servers[0].get("args", [])):
            ledger_at_start.append([f"{r['actor']} {r['event']}" for r in _ledger(tmp_path)])
        return await recorded_start(self)

    monkeypatch.setattr(MCPToolClient, "start", start_reads_the_ledger)
    reviewer_net.load([
        ("spawn", {"definition": "analyst_worker", "name": child, "brief": f"Run the band summary on {product}."}),
        ("wait_for_reply", {"timeout_s": 120}),
        lambda sent: ("write_report", {"content": report_content(
            "reviewer", assign_to="human",
            claim=f"The band ratio is {{{{{handles_in(sent.user_text(), source, 'r')[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([
        lambda sent: (tool_named(sent, "band_pa_summary"), {"csv_path": str(product), "src": dict(STORE_RECORD)}),
        lambda sent: ("write_report", {"content": report_content(
            "worker", claim=f"The band ratio is {{{{{handles_shown(sent, source, 'r')[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])

    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, workers=[_idle_worker()]),
                                          timeout=300))

    assert result.verdict.assign_to == "human" and not reviewer_net.errors and not child_net.errors
    # The worker seat nothing reached: no shell and no REPL process, the whole run.
    idle = _unit_events(seen, agent_dir(run_id, "analyst_worker_0"))
    assert not [kind for kind, _ in idle if kind in ("start", "repl start")], seen
    assert not [kind for kind, up in idle if up], "nothing of the idle worker's was up to close"
    # The spawned worker: its shell and REPL started, once each, after its turn had started.
    mine = [kind for kind, _ in _unit_events(seen, agent_dir(run_id, child))]
    assert mine.count("start") == 1 and mine.count("repl start") == 1, mine
    (at_start,) = ledger_at_start
    assert f"{child} unit.turn.start" in at_start and f"{child} unit.spawn" in at_start
    # The tools its shell declared came from the launch probe: one server started in its own folder.
    probes = [where for kind, where, _ in seen if kind == "start" and where.endswith("probes/shell")]
    assert probes, seen


@pytest.mark.slow
def test_a_stop_before_any_worker_turn_closes_no_process_of_a_worker(tmp_path, monkeypatch):
    from auto_research.hitl.commands import dispatch_command
    from auto_research.run_control import UserInterruptionError
    from auto_research.sandbox.workspace import agent_dir
    from tests.test_spawn import _Connector, _ledger, _research_run

    reviewer_net, _child_net, _product, run_id = _research_run(tmp_path, monkeypatch)
    seen = _watch(monkeypatch, run_id)
    human = _Connector()

    async def stop(sent):
        await dispatch_command("/stop", human.context)
        await asyncio.Event().wait()

    reviewer_net.load([stop])
    with pytest.raises(UserInterruptionError):
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, workers=[_idle_worker()], human=human),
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
    from tests.invariants.drivers import CLAIM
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
        ("spawn", {"definition": "analyst_worker", "name": child, "brief": f"Run the band summary on {product}."}),
        ("wait_for_reply", {"timeout_s": 120}),
        write,
        ("turn_end", {"summary": "filed"}),
    ])
    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, workers=[]), timeout=300))

    assert result.verdict.assign_to == "human" and not child_net.sent, "the child made no model call"
    rows = _ledger(tmp_path)
    (end,) = [r["data"] for r in rows if r["actor"] == child and r["event"] == "unit.turn.end"]
    assert end["outcome"] != "filed" and "jail could not start the shell" in json.dumps(end)
    (report,) = [r["data"] for r in rows if r["event"] == "spawn.report"]
    assert not report["filed"] and "jail could not start the shell" in report["error"]
    assert f"[Report from {child}]" in seen[0] and "ended without a report" in seen[0]

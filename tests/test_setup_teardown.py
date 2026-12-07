"""D1d/D1e — a `run_research` setup step that fails, after the preflight, closes what the setup
had opened, leaf to root: the worker sandboxes, the tools server, then the
human-channel connector (the signal handlers and run-task registration first). A failure after
`run.start` is the run's `run.error`; a stop mid-setup takes a stop's path; a close that raises is
recorded and never replaces the run's own outcome.

Runs the real `run_research` on the hermetic wiring the stop tests use (`tests.test_react_ceiling`);
each resource's own close is wrapped to record its order and then runs. No model is called.

Step 5 R2g (user ruling Q7): the setup starts no unit process (a unit's REPL and shell start at its
first turn), so a setup closes its REPL objects (a no-op for one never started) and no shell; the one
server the setup starts is the launch probe that lists a shell's tools (`units.wiring.shell_listing`,
run at the wiring here since the preflight is left out), which closes itself: its close is the first
`mcp` in each order below.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.test_react_ceiling import _hermetic_run, _ledger
from tests.seats import no_call_lead, stand_in, worker_topology


class _Connector:
    def __init__(self, order):
        self.order = order

    async def __call__(self, query):
        raise AssertionError("never asked")

    async def aclose(self):
        self.order.append("connector")

    async def notify(self, text):
        self.order.append("checklist")
        self.checklist = text


class _Model:
    provider = "openai"
    model = "stand-in"


def _spy_teardown(monkeypatch, order):
    """Record each resource's close, then run it."""
    from auto_research.graph import runtime
    from auto_research.sandbox.mcp_client import MCPToolClient
    from auto_research.sandbox.persistent import PersistentSandbox

    real_mcp_shutdown = MCPToolClient.shutdown
    real_sandbox_shutdown = PersistentSandbox.shutdown
    real_signals = runtime._install_interrupt_signals

    async def mcp_shutdown(self):
        order.append("mcp")
        await real_mcp_shutdown(self)

    async def sandbox_shutdown(self):
        order.append("sandbox")
        await real_sandbox_shutdown(self)

    def signals(run_control):
        restore = real_signals(run_control)

        def recorded():
            order.append("signals")
            restore()

        return recorded

    monkeypatch.setattr(MCPToolClient, "shutdown", mcp_shutdown)
    monkeypatch.setattr(PersistentSandbox, "shutdown", sandbox_shutdown)
    monkeypatch.setattr(runtime, "_install_interrupt_signals", signals)
    # Each run's launch probe runs (the process keeps its listing otherwise, `units.wiring.shell_listing`).
    from auto_research.units import wiring

    monkeypatch.setattr(wiring, "_LISTINGS", {})


def _worker():
    from auto_research.agents import AnalystAgent

    return AnalystAgent(model=_Model(), prompt="w")


def _assert_each_unit_ends_last(events: list[dict], units: set[str]) -> None:
    """Each of ``units`` opened once on the ledger (``unit.spawn``) and ended once (``unit.end``), and
    its end is its last event: nothing it did follows it (CLAUDE.md §9.7). ``units`` names every real
    unit the run was given (the lead is one: ``tests.seats.no_call_lead``)."""
    opened = {e["actor"] for e in events if e["event"] == "unit.spawn"}
    assert opened == units, opened
    for unit in units:
        mine = [e["event"] for e in events if e.get("actor") == unit]
        assert mine.count("unit.spawn") == 1 and mine.count("unit.end") == 1, (unit, mine)
        assert mine[-1] == "unit.end", (unit, mine)


def _run(tmp_path, order, worker=None, **options):
    from auto_research import run_research
    from auto_research.schemas import ResearchRequest

    class Never:
        last_receipts: dict = {}

        async def route_turn(self, request, **_):
            raise RuntimeError("the reviewer was reached")

    worker = worker or _worker()
    with pytest.MonkeyPatch.context() as patch:
        stand_in(patch, reviewer=Never(), librarian_io=Never(), analyst_lead=no_call_lead(), analyst_worker_0=worker)
        return asyncio.run(asyncio.wait_for(run_research(
            ResearchRequest(question="q"), topology=worker_topology(1), retrieval=None, chatter=10,
            monitor_jsonl=tmp_path / "monitor.jsonl", report_formats=[],
            human_handler=_Connector(order), install_signal_handlers=True, **options,
        ), timeout=60))


def test_a_failed_graph_build_closes_every_resource_leaf_to_root(tmp_path, monkeypatch):
    from auto_research.sandbox.persistent import PersistentSandbox

    _hermetic_run(tmp_path, monkeypatch)
    order: list[str] = []
    _spy_teardown(monkeypatch, order)

    async def started(self):  # the REPL is outside this test; its close is what is checked
        order.append("sandbox.start")

    def broken_build(**_):
        raise RuntimeError("the graph did not build")

    monkeypatch.setattr(PersistentSandbox, "start", started)
    monkeypatch.setattr("auto_research.graph.runtime.Router", broken_build)
    with pytest.raises(RuntimeError, match="did not build"):
        _run(tmp_path, order)
    assert order == ["mcp", "signals", "sandbox", "sandbox", "connector"]  # the coordinator's REPL and the worker's
    names = [e["event"] for e in _ledger(tmp_path)]
    # After `run.start`, the setup's failure is the run's (D1e), recorded before the closes.
    assert "run.start" in names and names[-4:] == ["run.error", "run.summary", "run.metrics", "run.end"]
    (error,) = [e for e in _ledger(tmp_path) if e["event"] == "run.error"]
    assert "the graph did not build" in error["data"]["error"]
    _assert_each_unit_ends_last(_ledger(tmp_path), {"analyst_worker_0", "analyst_lead", "overseer"})
    assert names.index("unit.end") < names.index("run.error")


def test_the_setup_starts_no_repl_so_one_that_cannot_start_fails_nothing_at_the_launch(tmp_path, monkeypatch):
    """Step 5 R2g: a REPL starts at its unit's first turn, never in the setup; the run reaches its
    graph (here a reviewer that raises) with the worker's REPL never started."""
    from auto_research.sandbox.persistent import PersistentSandbox

    _hermetic_run(tmp_path, monkeypatch)
    order: list[str] = []
    _spy_teardown(monkeypatch, order)

    async def refused(self):
        order.append("sandbox.start")
        raise RuntimeError("the REPL did not boot")

    monkeypatch.setattr(PersistentSandbox, "start", refused)
    with pytest.raises(RuntimeError, match="the reviewer was reached"):
        _run(tmp_path, order)
    assert order == ["mcp", "signals", "sandbox", "sandbox", "connector"]  # the coordinator's REPL and the worker's


def test_a_tools_server_that_fails_to_start_is_closed(tmp_path, monkeypatch):
    from auto_research.sandbox.mcp_client import MCPToolClient

    _hermetic_run(tmp_path, monkeypatch)
    order: list[str] = []
    _spy_teardown(monkeypatch, order)

    async def refused(self):
        raise RuntimeError("the tools server did not start")

    monkeypatch.setattr(MCPToolClient, "start", refused)
    with pytest.raises(RuntimeError, match="did not start"):
        _run(tmp_path, order)
    # The launch probe's server (the one the setup starts) is closed by the probe, half-started.
    assert order == ["mcp", "signals", "connector"]
    # Before `run.start` the run never began: nothing claims it did (no ledger line at all here).
    names = [e["event"] for e in _ledger(tmp_path)] if (tmp_path / "monitor.jsonl").exists() else []
    assert "run.start" not in names and "run.error" not in names


def test_a_finished_setup_hands_its_resources_to_the_runs_own_teardown(tmp_path, monkeypatch):
    """The success path is unchanged: the graph's failure is torn down once, by the run's own
    `finally` (the channel tasks, sandboxes, coding sessions, tools server, connector)."""
    from auto_research.sandbox.persistent import PersistentSandbox

    _hermetic_run(tmp_path, monkeypatch)
    order: list[str] = []
    _spy_teardown(monkeypatch, order)

    async def started(self):
        order.append("sandbox.start")

    monkeypatch.setattr(PersistentSandbox, "start", started)
    with pytest.raises(RuntimeError, match="the reviewer was reached"):
        _run(tmp_path, order)
    assert order == ["mcp", "signals", "sandbox", "sandbox", "connector"]  # the coordinator's REPL and the worker's
    # The run's error path: the unit ends once, before the run's closing record.
    events = _ledger(tmp_path)
    _assert_each_unit_ends_last(events, {"analyst_worker_0", "analyst_lead", "overseer"})
    names = [e["event"] for e in events]
    assert names.index("unit.end") < names.index("run.error") and names[-3:] == ["run.summary", "run.metrics", "run.end"]


def test_a_stop_during_the_setups_closes_keeps_the_setups_error(tmp_path, monkeypatch):
    """A /stop arriving while the setup closes what it opened neither cuts a close short nor
    replaces the setup's error with a bare cancel: the run task is unregistered first (D8)."""
    from auto_research.sandbox.persistent import PersistentSandbox

    _hermetic_run(tmp_path, monkeypatch)
    order: list[str] = []
    _spy_teardown(monkeypatch, order)
    worker = _worker()
    spied_shutdown = PersistentSandbox.shutdown

    async def started(self):
        order.append("sandbox.start")

    async def stopped_while_closing(self):
        worker.run_control.interrupt("stop during the closes", by="human")
        await asyncio.sleep(0.2)  # a cancel sent now would land here
        order.append("sandbox.closed")
        await spied_shutdown(self)

    def broken_build(**_):
        raise RuntimeError("the graph did not build")

    monkeypatch.setattr(PersistentSandbox, "start", started)
    monkeypatch.setattr(PersistentSandbox, "shutdown", stopped_while_closing)
    monkeypatch.setattr("auto_research.graph.runtime.Router", broken_build)
    with pytest.raises(RuntimeError, match="did not build"):
        _run(tmp_path, order, worker)
    # The coordinator's REPL and the worker's, each closed whole.
    assert order == ["mcp", "signals", "sandbox.closed", "sandbox", "sandbox.closed", "sandbox", "connector"]


def test_a_stop_mid_setup_takes_a_stops_path(tmp_path, monkeypatch):
    """D1e ruling (3): a /stop landing mid-setup (here as the units open on the ledger, the setup's last
    awaited step since no process starts in it, step 5 R2g) is a stop like one during the graph:
    the cleanup runs leaf to root, `run.interrupted` and `run.summary` are recorded, the landing
    checklist reaches the human, the connector closes last, and the caller gets
    `UserInterruptionError`."""
    from auto_research.run_control import UserInterruptionError
    from auto_research.sandbox.persistent import PersistentSandbox

    _hermetic_run(tmp_path, monkeypatch)
    order: list[str] = []
    _spy_teardown(monkeypatch, order)
    worker = _worker()
    real_kill = PersistentSandbox.kill_now

    from auto_research.graph import runtime

    real_open = runtime.open_unit_instances

    async def stopped_while_opening(seats, monitor):
        await real_open(seats, monitor)
        worker.run_control.interrupt("stop mid-setup", by="human")
        await asyncio.sleep(5)  # the stop's cancel lands here

    async def killed(self):
        order.append("sandbox.kill")
        await real_kill(self)

    monkeypatch.setattr(runtime, "open_unit_instances", stopped_while_opening)
    monkeypatch.setattr(PersistentSandbox, "kill_now", killed)
    with pytest.raises(UserInterruptionError, match="stop mid-setup") as caught:
        _run(tmp_path, order, worker)
    assert caught.value.by == "human" and caught.value.artifacts["run_dir"]
    # The signal handlers last, as for a stop during the graph: a second signal is a no-op.
    assert order == ["mcp", "sandbox.kill", "sandbox.kill", "checklist", "connector", "signals"]  # two REPLs
    names = [e["event"] for e in _ledger(tmp_path)]
    assert "run.interrupted" in names and "run.summary" in names and "run.error" not in names
    # The stop's cleanup ends the unit after its seats are interrupted, before the run's record; the stop
    # lands as the starting seats open, before the overseer's seat is opened (row ON), so it never opens.
    _assert_each_unit_ends_last(_ledger(tmp_path), {"analyst_worker_0", "analyst_lead"})
    assert max(i for i, n in enumerate(names) if n == "unit.end") < names.index("run.interrupted")
    ends = [e for e in _ledger(tmp_path) if e["event"] == "unit.end"]
    assert len(ends) == 2 and {end["data"]["reason"] for end in ends} == {"the run was stopped"}


def test_a_close_that_raises_is_recorded_and_the_setups_error_stands(tmp_path, monkeypatch):
    """D1e ruling (defect 2), setup path: every later close still runs (a REPL's close that raises; no
    shell is open at the setup's end, step 5 R2g)."""
    from auto_research.sandbox.persistent import PersistentSandbox

    _hermetic_run(tmp_path, monkeypatch)
    order: list[str] = []
    _spy_teardown(monkeypatch, order)

    async def sandbox_raises(self):
        order.append("sandbox")
        raise RuntimeError("the sandbox close broke")

    def broken_build(**_):
        raise RuntimeError("the graph did not build")

    monkeypatch.setattr(PersistentSandbox, "shutdown", sandbox_raises)
    monkeypatch.setattr("auto_research.graph.runtime.Router", broken_build)
    with pytest.raises(RuntimeError, match="did not build"):
        _run(tmp_path, order)
    assert order == ["mcp", "signals", "sandbox", "sandbox", "connector"]  # the coordinator's REPL and the worker's
    teardowns = [e for e in _ledger(tmp_path) if e["event"] == "run.teardown.sandbox_error"]
    assert len(teardowns) == 2 and all("close broke" in e["data"]["error"] for e in teardowns)


def test_a_close_that_raises_at_the_runs_end_leaves_its_error_standing(tmp_path, monkeypatch):
    """D1e ruling (defect 2), the run's own `finally`: a sandbox that fails to close is recorded;
    the run's error stands and the connector still closes."""
    from auto_research.sandbox.persistent import PersistentSandbox

    _hermetic_run(tmp_path, monkeypatch)
    order: list[str] = []
    _spy_teardown(monkeypatch, order)

    async def started(self):
        order.append("sandbox.start")

    async def sandbox_raises(self):
        order.append("sandbox")
        raise RuntimeError("the sandbox close broke")

    monkeypatch.setattr(PersistentSandbox, "start", started)
    monkeypatch.setattr(PersistentSandbox, "shutdown", sandbox_raises)
    with pytest.raises(RuntimeError, match="the reviewer was reached"):
        _run(tmp_path, order)
    assert order == ["mcp", "signals", "sandbox", "sandbox", "connector"]  # the coordinator's REPL and the worker's
    names = [e["event"] for e in _ledger(tmp_path)]
    assert "run.teardown.sandbox_error" in names


def test_a_ledger_that_cannot_record_the_setups_error_still_closes_everything(tmp_path, monkeypatch):
    """Review finding: `run.error` failing to write neither skips the closes nor replaces the error."""
    from auto_research.monitor import RunMonitor
    from auto_research.sandbox.persistent import PersistentSandbox

    _hermetic_run(tmp_path, monkeypatch)
    order: list[str] = []
    _spy_teardown(monkeypatch, order)
    real_record = RunMonitor.record

    async def record(self, team, event, *args, **kwargs):
        if event == "run.error":
            raise OSError("ledger write failed")
        return await real_record(self, team, event, *args, **kwargs)

    async def started(self):
        order.append("sandbox.start")

    def broken_build(**_):
        raise RuntimeError("the graph did not build")

    monkeypatch.setattr(RunMonitor, "record", record)
    monkeypatch.setattr(PersistentSandbox, "start", started)
    monkeypatch.setattr("auto_research.graph.runtime.Router", broken_build)
    with pytest.raises(RuntimeError, match="did not build"):
        _run(tmp_path, order)
    assert order == ["mcp", "signals", "sandbox", "sandbox", "connector"]  # the coordinator's REPL and the worker's

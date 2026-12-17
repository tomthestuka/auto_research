"""Ruling D8: `/stop` cleans the tree leaf to root, in the run task, and says what it did.

Driven through the real `run_research` with its real MCP client (the builtin shell server, a
subprocess) and the real Telegram connector over a fake bot: the human's `/stop` goes through
`handle_command`, the landing checklist through `notify`, and the connector is closed last.
"""

from __future__ import annotations

from tests.seats import coordinator_definition

import asyncio
import json

import psutil
import pytest

from auto_research.run_control import UserInterruptionError
from tests.test_hitl import _tg_update
from tests.doubles import FakeTelegramApp
from tests.test_react_ceiling import _hermetic_run
from tests.seats import no_call_lead


def _children() -> set[int]:
    return {p.pid for p in psutil.Process().children(recursive=True)}


def _alive(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _matching(command: str) -> list[int]:
    found = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        cmd = " ".join(proc.info.get("cmdline") or [])
        if command in cmd and "bash_exec" not in cmd and "pytest" not in cmd:
            found.append(proc.info["pid"])
    return [pid for pid in found if _alive(pid)]


class _Librarian:
    last_receipts: dict = {}

    async def run_brief(self, brief, **_):
        raise AssertionError("never briefed")


def _launch(monkeypatch, *, reviewer, lead=None, workers=(), **options):
    """``run_research`` on the default topology with ``workers`` working seats (step 6a row S), its
    reviewer, librarian and coordinator stood in (``tests.seats.stand_in``): ``reviewer`` the root,
    the librarian never briefed, ``lead`` (default a coordinator on a model never called)."""
    from auto_research import run_research
    from auto_research.schemas import ResearchRequest
    from tests.seats import stand_in, worker_topology

    stand_in(monkeypatch, reviewer=reviewer, librarian_io=_Librarian(), analyst_lead=lead or no_call_lead(),
             **{f"analyst_worker_{i}": unit for i, unit in enumerate(workers)})
    return run_research(ResearchRequest(question="q"), topology=worker_topology(len(workers), keep_models=True),
                        retrieval=None, chatter=10, report_formats=[], **options)


def _stop_run(tmp_path, monkeypatch, *, stops: int = 1, shell_command: str | None = None, worker: bool = False):
    from auto_research import run_research
    from auto_research.hitl.telegram import TelegramHandler
    from auto_research.schemas import ResearchRequest

    _hermetic_run(tmp_path, monkeypatch)
    handler = TelegramHandler(app=FakeTelegramApp(), chat_id="555")
    seen: dict = {"before": _children()}
    from auto_research.sandbox.mcp_client import MCPToolClient

    started = MCPToolClient.start

    async def _start(self):  # the run's own client (a worker's shell), kept so the test can call it
        seen["client"] = self
        await started(self)

    monkeypatch.setattr(MCPToolClient, "start", _start)

    class Reviewer:
        async def route_turn(self, request, **_):
            # Units start their processes at first use (step 5 R2g, row TT): started here as the units'
            # own seams start them (the lead's opener at its first read, a worker's shell at its first
            # shell call).
            lead.opener.start()
            for unit in workers:
                await unit.sandbox.call_mcp_tool("mcp.builtin.bash_exec", {"command": "true"})
            # What the run started: its units' processes (each worker's shell, each unit's opener:
            # the lead's, with no worker) and anything under them.
            seen["servers"] = sorted(_children() - seen["before"])
            if shell_command is not None:
                # A shell command in flight when the stop lands (the jail is off in this config).
                asyncio.ensure_future(seen["client"].call_tool(
                    "mcp.builtin.bash_exec", {"command": shell_command, "timeout_s": 120}))
                for _ in range(200):
                    if _matching(shell_command):
                        break
                    await asyncio.sleep(0.05)
                seen["command"] = _matching(shell_command)
            for _ in range(stops):
                await handler._on_command(_tg_update("/stop"))
                await asyncio.sleep(0)
            await asyncio.sleep(30)  # the stop ends the run long before this
            raise AssertionError("the stop never landed")

    # A shell runs per executing unit (step 3): a real worker on a model never called, when one is asked.
    from auto_research.agents.roles import AnalystAgent
    from tests.doubles import NoCallModel

    workers = [AnalystAgent(model=NoCallModel())] if worker else []
    lead = no_call_lead()

    async def _main():
        try:
            await _launch(monkeypatch, reviewer=Reviewer(), lead=lead, workers=workers,
                          monitor_jsonl=tmp_path / "monitor.jsonl", human_handler=handler)
        finally:
            seen["cancelling"] = asyncio.current_task().cancelling()

    with pytest.raises(UserInterruptionError) as caught:
        asyncio.run(asyncio.wait_for(_main(), timeout=30))
    events = [json.loads(line) for line in (tmp_path / "monitor.jsonl").read_text().splitlines()]
    return caught.value, events, handler, seen


def test_stop_tears_down_leaf_to_root_in_the_run_task(tmp_path, monkeypatch):
    err, events, handler, seen = _stop_run(tmp_path, monkeypatch)

    # The caller gets the interruption with its artifacts, nothing left cancelling.
    assert err.artifacts["ledger"].endswith("monitor.jsonl") and err.artifacts["run_dir"]
    assert seen["cancelling"] == 0
    # The units' processes the run started are gone.
    assert seen["servers"], "the run started no unit process to check"
    assert not [pid for pid in seen["servers"] if _alive(pid)]

    # Every step recorded, leaf to root; skipped ones with their reason; the channel last.
    steps = [(e["event"], e["data"].get("step")) for e in events
             if e["event"].startswith("run.interrupt.step")]
    assert steps == [
        ("run.interrupt.step", "close_child_units"),  # step 5: the spawned units first, leaf to root
        ("run.interrupt.step", "cancel_resumed_seats"),
        ("run.interrupt.step", "kill_sandbox_0"),  # the coordinator's REPL (every team unit executes, row E1)
        ("run.interrupt.step_skipped", "authoring_reset"),
        ("run.interrupt.step", "mcp_shutdown"),
        ("run.interrupt.step_skipped", "revoke_store_keys"),
        ("run.interrupt.step", "stop_checklist"),
        ("run.interrupt.step", "hitl_shutdown"),
    ]
    names = [e["event"] for e in events]
    assert names.index("run.interrupted") < names.index("run.summary")
    # The connector's close is the stop's last step; the ledger's last line is the run's end (row L).
    assert names[-2] == "run.interrupt.step" and events[-2]["data"]["step"] == "hitl_shutdown"
    assert names[-1] == "run.end" and events[-1]["data"]["status"] == "stopped"

    # The human saw the ack at once, then the checklist, in teardown order.
    texts = [m["text"] for m in handler.app.bot.sent]
    assert any("/stop received, cleaning up" in t for t in texts)
    checklist = next(t for t in texts if "/stop landed" in t)
    order = ["child units closed leaf to root ✓", "agents interrupted and closed ✓",
             "sandbox 0 killed ✓",
             "authoring branch reset – skipped (no tool was being authored)",
             "MCP closed ✓", "store keys revoked – skipped (this run holds no store keys)",
             "cleanup complete"]
    positions = [checklist.index(item) for item in order]
    assert positions == sorted(positions)
    assert "✗" not in checklist  # a justified skip is not a failure


def test_a_second_stop_does_not_cancel_the_cleanup(tmp_path, monkeypatch):
    err, events, _, seen = _stop_run(tmp_path, monkeypatch, stops=2)
    assert isinstance(err, UserInterruptionError) and seen["cancelling"] == 0
    assert not [e for e in events if e["event"] == "run.interrupt.step_error"]


def test_a_shell_command_in_flight_dies_with_the_stop(tmp_path, monkeypatch):
    """`bash_exec` runs each command in its own session, outside the server's process group; the
    server kills them as it goes, so a command the stop interrupted does not outlive the run."""
    _, _, _, seen = _stop_run(tmp_path, monkeypatch, shell_command="sleep 47.25", worker=True)
    assert seen["command"], "the shell command never started"
    assert not _matching("sleep 47.25")


class _Sandbox:
    def __init__(self, order, *, hang: float = 0.0):
        self.order, self.hang = order, hang

    async def kill_now(self):
        self.order.append("sandbox")
        await asyncio.sleep(self.hang)


class _Session:
    """An authoring session whose close resets the branch and saves a patch, as `aclose` does."""

    def __init__(self, order, monitor, *, fails: bool = False, unsaved: bool = False,
                 drops: bool = False, stalls: bool = False):
        self.order, self.monitor, self.fails, self.unsaved = order, monitor, fails, unsaved
        self.drops, self.stalls = drops, stalls

    async def aclose(self):
        self.order.append("reset")
        if self.drops or self.stalls:
            # What `aclose` records when the disconnect raises: the error first (it is held),
            # then the reset, then the held error is raised. A stalled close never gets that far.
            error = RuntimeError("gone")
            await self.monitor.record("coder", "coder.disconnect.error", level=3,
                                      summary="coder disconnect failed: RuntimeError: gone",
                                      data={"error": repr(error)})
            if self.stalls:
                await asyncio.sleep(30)
            await self.monitor.record("coder", "coder.tree_reset", level=4, summary="reset",
                                      data={"patch": "/runs/x/tool_author_failed_t1.patch"})
            raise error
        if self.unsaved:  # the event `_reset_direct_tree` writes when only the patch save failed
            await self.monitor.record("coder", "coder.tree_reset", level=3,
                                      summary="reset; saving its patch failed",
                                      data={"patch": None, "save_error": "OSError('disk full')"})
        elif self.fails:
            await self.monitor.record("coder", "coder.tree_reset.error", level=3,
                                      summary="working-tree reset failed: git lock", data={})
        else:
            await self.monitor.record("coder", "coder.tree_reset", level=4, summary="reset",
                                      data={"patch": "/runs/x/tool_author_failed_t1.patch"})


class _Client:
    def __init__(self, order):
        self.order = order

    async def shutdown(self):
        self.order.append("mcp")


class _Handler:
    def __init__(self, order):
        self.order, self.sent = order, []

    async def notify(self, text):
        self.order.append("checklist")
        self.sent.append(text)

    async def aclose(self):
        self.order.append("connector")


def _cleanup(tmp_path, *, session_fails=False, sandbox_hang=0.0, cancel_after=None, unclosed=0,
             unsaved=False, drops=False, stalls=False):
    from auto_research.graph.runtime import _interrupt_cleanup
    from auto_research.monitor import RunMonitor
    from auto_research.run_control import RunControl

    monitor = RunMonitor(jsonl_path=tmp_path / "ledger.jsonl")
    order: list[str] = []
    control = RunControl()
    control.request_stop("human /stop")
    control.authoring_sessions["analyst_lead/call_1"] = _Session(order, monitor, fails=session_fails, unsaved=unsaved,
                                                                   drops=drops, stalls=stalls)
    control.unclosed_sessions = [_Session(order, monitor) for _ in range(unclosed)]
    handler = _Handler(order)

    async def _main():
        task = asyncio.ensure_future(_interrupt_cleanup(
            control, sandboxes=[_Sandbox(order, hang=sandbox_hang)], mcp_client=_Client(order),
            human_handler=handler, monitor=monitor,
        ))
        if cancel_after is not None:
            await asyncio.sleep(cancel_after)
            task.cancel()
        try:
            await task
            return None
        except asyncio.CancelledError as exc:
            return exc

    cancelled = asyncio.run(_main())
    return order, handler.sent, monitor, cancelled


def test_the_teardown_runs_leaf_to_root_and_reports_each_step(tmp_path):
    order, sent, _, _ = _cleanup(tmp_path)
    assert order == ["sandbox", "reset", "mcp", "checklist", "connector"]
    (checklist,) = sent
    assert "sandbox 0 killed ✓" in checklist
    assert "authoring branch reset ✓ (patch saved: `/runs/x/tool_author_failed_t1.patch`)" in checklist
    assert checklist.rstrip().endswith("cleanup complete")


def test_a_reset_that_failed_quietly_is_reported_as_failed(tmp_path):
    _, sent, _, _ = _cleanup(tmp_path, session_fails=True)
    (checklist,) = sent
    assert "authoring branch reset ✗ (working-tree reset failed: git lock)" in checklist
    assert checklist.rstrip().endswith("cleanup finished with failures")


def test_a_child_whose_close_timed_out_makes_the_child_units_step_a_failure(tmp_path, monkeypatch):
    """Row ST4: the checklist's "child units closed leaf to root" is ✓ only when every child closed. A child
    whose close outlasted ``child_close_timeout_s`` (its ``spawn.close_timeout`` recorded by the stop's own
    close, and again awaited by the cleanup's) makes the step ✗ naming it; a child that closed stays out."""
    from types import SimpleNamespace

    from auto_research import env
    from auto_research.graph.runtime import _interrupt_cleanup
    from auto_research.monitor import RunMonitor
    from auto_research.run_control import RunControl
    from auto_research.units.spawn import Child, Spawner
    from tests.test_subtree_stop import _registry

    timeouts = env.runtime_timeouts()
    monkeypatch.setattr(env, "runtime_timeouts", lambda: timeouts._replace(child_close_s=0.2))
    monitor = RunMonitor(jsonl_path=tmp_path / "ledger.jsonl")
    control = RunControl()
    control.request_stop("human /stop")
    handler = _Handler([])

    async def life(slow: bool):  # an idle child's run task; a slow one's close outlasts the bound
        try:
            await asyncio.Event().wait()
        finally:
            if slow:
                await asyncio.sleep(0.6)

    async def _main():
        spawner = Spawner(_registry(), context=SimpleNamespace(run_id=None, run_control=None, monitor=monitor,
                                                               router=None))
        for name, slow in (("kid", True), ("quick", False)):
            child = spawner.children[name] = Child(instance=name, parent="lead", definition="reviewer",
                                                   source=name, status="idle")
            child.task = asyncio.create_task(life(slow))
        await asyncio.sleep(0)
        await spawner.close()  # the stop's own step: kid's close outlasts the bound
        await _interrupt_cleanup(control, sandboxes=[], mcp_client=None, human_handler=handler, monitor=monitor,
                                 spawner=spawner)

    asyncio.run(_main())
    (checklist,) = handler.sent
    assert "child units closed leaf to root ✗ (kid: still closing after 0.2 s)" in checklist, checklist
    assert "quick" not in checklist and checklist.rstrip().endswith("cleanup finished with failures"), checklist


def test_a_child_whose_close_ends_within_the_second_close_leaves_the_child_units_step_a_success(tmp_path,
                                                                                                monkeypatch):
    """Row ST4 (F6): the stop's own close times out on a slow child (its ``spawn.close_timeout`` stays the record),
    the cleanup's close awaits it and sees it finish: nothing is left closing, the step is ✓."""
    from types import SimpleNamespace

    from auto_research import env
    from auto_research.graph.runtime import _interrupt_cleanup
    from auto_research.monitor import RunMonitor
    from auto_research.run_control import RunControl
    from auto_research.units.spawn import Child, Spawner
    from tests.test_subtree_stop import _registry

    timeouts = env.runtime_timeouts()
    monkeypatch.setattr(env, "runtime_timeouts", lambda: timeouts._replace(child_close_s=0.2))
    monitor = RunMonitor(jsonl_path=tmp_path / "ledger.jsonl")
    control = RunControl()
    control.request_stop("human /stop")
    handler = _Handler([])

    async def life():
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.3)  # past the first close's bound, within the second's

    async def _main():
        spawner = Spawner(_registry(), context=SimpleNamespace(run_id=None, run_control=None, monitor=monitor,
                                                               router=None))
        child = spawner.children["kid"] = Child(instance="kid", parent="lead", definition="reviewer",
                                                source="kid", status="idle")
        child.task = asyncio.create_task(life())
        await asyncio.sleep(0)
        await spawner.close()
        await _interrupt_cleanup(control, sandboxes=[], mcp_client=None, human_handler=handler, monitor=monitor,
                                 spawner=spawner)

    asyncio.run(_main())
    (checklist,) = handler.sent
    assert "child units closed leaf to root ✓" in checklist and "✗" not in checklist, checklist
    events = [json.loads(line)["event"] for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert events.count("spawn.close_timeout") == 1, events


def test_a_run_whose_children_all_closed_keeps_the_child_units_step_a_success(tmp_path):
    from types import SimpleNamespace

    from auto_research.graph.runtime import _interrupt_cleanup
    from auto_research.monitor import RunMonitor
    from auto_research.run_control import RunControl
    from auto_research.units.spawn import Child, Spawner
    from tests.test_subtree_stop import _registry

    monitor = RunMonitor(jsonl_path=tmp_path / "ledger.jsonl")
    control = RunControl()
    control.request_stop("human /stop")
    handler = _Handler([])

    async def _main():
        spawner = Spawner(_registry(), context=SimpleNamespace(run_id=None, run_control=None, monitor=monitor,
                                                               router=None))
        child = spawner.children["kid"] = Child(instance="kid", parent="lead", definition="reviewer",
                                                source="kid", status="idle")
        child.task = asyncio.create_task(asyncio.Event().wait())
        await asyncio.sleep(0)
        await _interrupt_cleanup(control, sandboxes=[], mcp_client=None, human_handler=handler, monitor=monitor,
                                 spawner=spawner)

    asyncio.run(_main())
    (checklist,) = handler.sent
    assert "child units closed leaf to root ✓" in checklist and "✗" not in checklist, checklist


def test_an_outer_cancel_mid_cleanup_lets_every_step_run_then_ends_cancelled(tmp_path):
    order, sent, _, cancelled = _cleanup(tmp_path, sandbox_hang=2.0, cancel_after=0.2)
    assert order == ["sandbox", "reset", "mcp", "checklist", "connector"]
    assert "sandbox 0 killed ✗ (interrupted by an outer cancel" in sent[0]
    assert isinstance(cancelled, asyncio.CancelledError)


def test_channel_tasks_that_will_not_end_time_out_instead_of_hanging():
    from auto_research.run_control import RunControl

    async def _main():
        control = RunControl()

        async def stubborn():
            try:
                await asyncio.sleep(60)
            finally:
                await asyncio.shield(asyncio.sleep(3))  # its own cleanup outlasts the bound

        task = asyncio.create_task(stubborn())
        control.register_background(task)
        await asyncio.sleep(0)
        loop = asyncio.get_running_loop()
        start = loop.time()
        with pytest.raises(TimeoutError, match="1 channel task"):
            await control.cancel_resumed(timeout=0.3)
        return loop.time() - start

    assert asyncio.run(_main()) < 1.0


def test_an_open_authoring_link_is_left_to_the_stop_cleanup():
    """On a stop the lead's own unwinding leaves the link alone: no summary (a model call), no
    early reset; the cleanup resets it after the sandboxes are killed."""
    from auto_research.agents.roles import _ChainDriver
    from auto_research.run_control import RunControl

    closed: list[str] = []

    class Session:
        def halt(self, _control):  # the stop's halt (``AuthoringSession.halt``): its close stays with the cleanup
            closed.append("halt")

        async def aclose(self):
            closed.append("aclose")

    control = RunControl()
    session = Session()
    control.authoring_sessions["analyst_lead/call_1"] = session
    control.request_stop("human /stop")
    recorded: list[tuple[str, dict]] = []

    class Lead:
        run_control, _segment_cut = control, None

        async def _record(self, event, *, level, summary, data=None):
            recorded.append((event, dict(data or {})))

    from auto_research.units.pipeline import Group

    driver = _ChainDriver(lead=Lead())
    group = Group(name="analyst_lead/call_1", number=1, session=session, spec=object())
    driver.groups[group.name] = group
    asyncio.run(driver.close())
    assert closed == ["halt"] and control.authoring_sessions["analyst_lead/call_1"] is session and driver.session is None
    # The link's record says it ended with the run (B5c), so a resume never reads it as open.
    assert [(e, d["status"], d["group"]) for e, d in recorded] == [
        ("analyst.tool.link_record", "stopped", "analyst_lead/call_1")]
    # Nothing on the lead's chain still points at the session the cleanup will close.
    assert driver.groups == {} and driver.session_open is False


def test_a_command_still_running_is_listed_as_cancelled_by_the_stop(tmp_path, monkeypatch):
    """A `/status` still investigating when the channel closes is cancelled with it — and the
    checklist says so rather than leaving the human waiting on it."""
    from auto_research.hitl.telegram import TelegramHandler

    from auto_research import run_research
    from auto_research.schemas import ResearchRequest

    _hermetic_run(tmp_path, monkeypatch)
    handler = TelegramHandler(app=FakeTelegramApp(), chat_id="555")

    class Reviewer:
        async def route_turn(self, request, **_):
            ctx = handler._cmd_ctx

            async def slow(question):
                await asyncio.sleep(60)
                return "never"

            ctx.status_answer = slow
            await handler._on_command(_tg_update("/status"))
            await asyncio.sleep(0.05)
            await handler._on_command(_tg_update("/stop"))
            await asyncio.sleep(30)

    with pytest.raises(UserInterruptionError):
        asyncio.run(asyncio.wait_for(_launch(
            monkeypatch, reviewer=Reviewer(), monitor_jsonl=tmp_path / "monitor.jsonl", human_handler=handler,
        ), timeout=30))
    checklist = next(m["text"] for m in handler.app.bot.sent if "/stop landed" in m["text"])
    assert "/status answer – cancelled by /stop" in checklist


# ── C2c: a coding session whose close raised is closed at the run's end ──────


def test_the_stop_cleanup_closes_the_unclosed_sessions_after_the_live_one(tmp_path):
    """Sessions whose close raised earlier are closed in the toolkit step, after the sandboxes
    and before the tools server (leaf to root), each its own reported step."""
    order, sent, _, _ = _cleanup(tmp_path, unclosed=2)
    assert order == ["sandbox", "reset", "reset", "reset", "mcp", "checklist", "connector"]
    assert "unclosed coding session 0 closed" in sent[0]
    assert "unclosed coding session 1 closed" in sent[0]


def _group_table():
    """A run's table with a holder, a child it spawned, and a kind B group under each (row K5)."""
    from auto_research.units import Run, RunScope, load_definitions
    from auto_research.units.reach import PLACES, WRITE_PLACES

    table = Run(max_agents=20, max_depth=5, scope=RunScope(
        read=frozenset(PLACES) - WRITE_PLACES, write=WRITE_PLACES, network=True, environments=frozenset()))
    lead = coordinator_definition()
    table.start(lead, instance="analyst_lead")
    table.open_group("analyst_lead", "call_1")
    table.spawn("analyst_lead", lead, call="call_2", name="judge")
    table.open_group("judge", "call_3")
    return table


def test_a_stop_closes_every_open_session_leaf_to_root_after_the_units_processes(tmp_path):
    """Row K5: every coding session open at the stop closes in the toolkit step, after the units and
    their REPLs and before the tools server, deepest group first (the run's one order,
    ``teardown_order``), each its own reported step; the run's open sessions are emptied once."""
    from auto_research.graph.runtime import _interrupt_cleanup
    from auto_research.monitor import RunMonitor
    from auto_research.run_control import RunControl

    table = _group_table()
    monitor = RunMonitor(jsonl_path=tmp_path / "ledger.jsonl")
    order: list[str] = []

    class Named(_Session):
        def __init__(self, name):
            super().__init__(order, monitor)
            self.name = name

        async def aclose(self):
            await super().aclose()
            order[-1] = f"reset {self.name}"

    class Spawner:
        teardown_order = staticmethod(table.teardown_order)

        async def close(self):
            order.append("units")

        def close_problems(self):
            return []

    control = RunControl()
    control.request_stop("human /stop")
    # Opened shallow first; the stop closes the deeper group first.
    control.authoring_sessions = {"analyst_lead/call_1": Named("lead group"),
                                  "judge/call_3": Named("child group")}
    handler = _Handler(order)
    asyncio.run(_interrupt_cleanup(control, sandboxes=[_Sandbox(order)], mcp_client=_Client(order),
                                   human_handler=handler, monitor=monitor, spawner=Spawner()))
    assert order == ["units", "sandbox", "reset child group", "reset lead group", "mcp", "checklist",
                     "connector"]
    assert control.authoring_sessions == {}
    (checklist,) = handler.sent
    assert "authoring branch reset (judge/call_3) ✓" in checklist
    assert "authoring branch reset (analyst_lead/call_1) ✓" in checklist


def test_a_finished_run_closes_the_sessions_left_open(tmp_path, monkeypatch):
    """Through `run_research`, ending normally: a session whose close raised, and one still
    published, are closed by the run's own teardown; one whose close raises again is recorded
    and the teardown goes on."""
    from auto_research import run_research
    from auto_research.schemas import ResearchRequest, ReviewerReport
    from tests.test_react_ceiling import _hermetic_run

    _hermetic_run(tmp_path, monkeypatch)
    closed: list[str] = []

    class Session:
        def __init__(self, name, fails=False):
            self.name, self.fails = name, fails

        async def aclose(self):
            closed.append(self.name)
            if self.fails:
                raise RuntimeError("the author process is gone")

    class Reviewer:
        async def route_turn(self, request, **_):
            self.run_control.unclosed_sessions += [Session("left"), Session("stuck", fails=True)]
            self.run_control.authoring_sessions["analyst_lead/call_1"] = Session("published")
            return ReviewerReport(rationale="r", title="T", abstract="A")

    asyncio.run(asyncio.wait_for(_launch(
        monkeypatch, reviewer=Reviewer(), monitor_jsonl=tmp_path / "monitor.jsonl",
    ), timeout=30))
    assert closed == ["published", "left", "stuck"]
    rows = [json.loads(line) for line in (tmp_path / "monitor.jsonl").read_text().splitlines()]
    (error,) = [r for r in rows if r["event"] == "run.teardown.session_error"]
    assert "the author process is gone" in error["data"]["error"]


def test_a_reset_whose_patch_was_not_saved_is_reported_as_a_reset(tmp_path):
    """C2c: the tree was reset and only its patch is missing; the checklist says both, and the
    step is not marked failed."""
    order, sent, _, _ = _cleanup(tmp_path, unsaved=True)
    assert "authoring branch reset" in sent[0] and "reset; saving its patch failed" in sent[0]
    assert "cleanup complete" in sent[0]


def test_a_disconnect_that_fails_after_the_reset_is_its_own_fact(tmp_path):
    """C2d: the branch was reset (patch kept on the checklist) and the coder's disconnect failed;
    the checklist says both, as two lines."""
    order, sent, _, _ = _cleanup(tmp_path, drops=True)
    assert ("authoring branch reset ✓ (patch saved: `/runs/x/tool_author_failed_t1.patch`) → "
            "coder disconnected ✗ (coder disconnect failed: RuntimeError: gone)") in sent[0]
    assert sent[0].endswith("cleanup finished with failures")


def test_a_close_that_times_out_after_a_failed_disconnect_keeps_its_failure(tmp_path, monkeypatch):
    """The close stalls after recording the disconnect error, before any reset: the reset line
    keeps the step's own failure (the bound), never a reset that did not run."""
    monkeypatch.setattr("auto_research.graph.runtime._INTERRUPT_RESET_TIMEOUT_S", 0.2)
    order, sent, _, _ = _cleanup(tmp_path, stalls=True)
    assert "authoring branch reset ✗ (" in sent[0] and "nothing to reset" not in sent[0]
    assert "coder disconnected ✗ (coder disconnect failed: RuntimeError: gone)" in sent[0]


def test_a_cancel_during_connect_leaves_the_session_to_the_bounded_teardown():
    """A /stop lands while a link's coder connects: `_open` hands the session to the run's
    unclosed sessions without awaiting its close, so the bounded cleanup closes it (C2d)."""
    from auto_research.agents.roles import _ChainDriver
    from auto_research.run_control import RunControl

    control = RunControl()

    class Session:
        closes = 0

        async def connect(self):
            await asyncio.sleep(30)

        async def aclose(self):
            Session.closes += 1

    session = Session()
    driver = _ChainDriver(lead=type("Lead", (), {"run_control": control})())

    async def build(spec):
        return session

    driver._build_session = build

    async def main():
        task = asyncio.create_task(driver._open(object()))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert control.unclosed_sessions == [session] and Session.closes == 0

def _outer_cancel_run(tmp_path, monkeypatch, caller):
    """`run_research` with a real reviewer whose model call hangs (only the model's network is
    faked) and the connector stand-in of `test_connector_close`. ``caller(run, calling)`` drives it:
    ``run()`` is the coroutine, ``calling`` is set once the reviewer's turn is in its model call."""
    from auto_research import run_research
    from auto_research.agents.roles import ReviewerAgent
    from auto_research.models.types import ModelHandle, RoleModelConfig
    from auto_research.schemas import ResearchRequest
    from tests.doubles import ClosingConnector
    from tests.test_react_ceiling import _hermetic_run

    _hermetic_run(tmp_path, monkeypatch)
    seen: dict = {"before": _children()}

    class _HangingAdapter:  # the model's network: a call that never answers
        def __init__(self):
            self.calling = asyncio.Event()

        async def call(self, messages, config, **kwargs):
            reviewer.opener.start()  # a process its turn started (R2g: none starts before a turn)
            seen["servers"] = sorted(_children() - seen["before"])
            self.calling.set()
            await asyncio.sleep(60)
            raise AssertionError("the outer cancel never landed")

    adapter = _HangingAdapter()
    reviewer = ReviewerAgent(
        model=ModelHandle(role="reviewer", provider=adapter,
                          config=RoleModelConfig(name="fake", provider="anthropic", model="fake-rev")),
        prompt="p",
    )

    connector = ClosingConnector()

    def run():
        return _launch(monkeypatch, reviewer=reviewer, monitor_jsonl=tmp_path / "monitor.jsonl",
                       human_handler=connector)

    outcome = asyncio.run(caller(run, adapter.calling, seen))
    # The whole teardown ran: the connector closed, the units' processes (the openers) gone, no close failed.
    assert connector.closed == 1
    assert seen["servers"], "the run started no unit process to check"
    assert not [pid for pid in seen["servers"] if _alive(pid)]
    events = [json.loads(line) for line in (tmp_path / "monitor.jsonl").read_text().splitlines()]
    assert not [e for e in events if e["event"].startswith("run.teardown.")]
    return outcome, seen


def test_an_outer_cancel_mid_turn_runs_the_whole_teardown_then_ends_cancelled(tmp_path, monkeypatch):
    """A cancel that is not a `/stop` (a kernel shutdown, a caller's cancel) lands while the real
    reviewer's model call runs. The run's teardown runs whole with that cancel spent (the MCP
    client's anyio cancel scope re-raises a pending cancel at its exit, anyio 4.16), the run ends
    with the CancelledError, and the caller's own cleanup can still await."""

    async def caller(run, calling, seen):
        async def _run():
            try:
                await run()
            except asyncio.CancelledError:
                seen["cancelling"] = asyncio.current_task().cancelling()
                await asyncio.sleep(0)  # the caller's own cleanup: not cancelled a second time
                seen["cleanup_awaited"] = True
                raise

        task = asyncio.ensure_future(_run())
        await asyncio.wait_for(calling.wait(), timeout=20)
        task.cancel()  # not a /stop: nothing asked the run to stop
        await asyncio.wait_for(asyncio.wait([task]), timeout=30)
        return task

    task, seen = _outer_cancel_run(tmp_path, monkeypatch, caller)
    with pytest.raises(asyncio.CancelledError):
        task.result()
    assert seen["cancelling"] == 0  # spent, as a stop's is; the one CancelledError carries it
    assert seen.get("cleanup_awaited") is True
    # The reviewer and the lead units each opened once and ended once, the end its last event (§9.7).
    from tests.test_setup_teardown import _assert_each_unit_ends_last

    events = [json.loads(line) for line in (tmp_path / "monitor.jsonl").read_text().splitlines()]
    _assert_each_unit_ends_last(events, {"reviewer", "analyst_lead", "overseer"})


def test_a_callers_timeout_around_the_run_still_raises_timeout_error(tmp_path, monkeypatch):
    """The outer cancel is a caller's `asyncio.timeout` expiring mid-turn: the teardown runs whole
    and the caller gets its `TimeoutError`, not a bare cancel."""

    async def caller(run, calling, seen):
        async def _expire(scope):
            await calling.wait()
            scope.reschedule(asyncio.get_running_loop().time())

        try:
            async with asyncio.timeout(30) as scope:
                expire = asyncio.ensure_future(_expire(scope))
                await run()
        except TimeoutError as exc:
            await expire
            return exc
        raise AssertionError("the run returned instead of timing out")

    outcome, _ = _outer_cancel_run(tmp_path, monkeypatch, caller)
    assert isinstance(outcome, TimeoutError)

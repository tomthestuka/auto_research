"""Finished runs the UI server's tests read (step 6b, ``tmp_plan_module_ui_server.md``; main's ruling 10:
production-written ledgers): ``run_research`` on the fixture toolkit with the provider network scripted
(``tests/test_spawn.py``'s scaffold), its ledger where production keeps it (``run_access.ledger_path``), so
``auto_research.run_access`` reads the run as it reads any. Each returns the ledger's rows."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from tests.test_spawn import _launch, _research_run

#: The id the scaffold runs under.
RUN_ID = "spawn-run"


def _rows() -> list[dict]:
    from auto_research import run_access
    from auto_research.monitor.events import read_rows

    return list(read_rows(run_access.ledger_path(RUN_ID)))


def _ledger_options() -> dict:
    from auto_research import run_access

    return {"monitor_jsonl": run_access.ledger_path(RUN_ID)}


def spawn_run(tmp_path, monkeypatch, *, formats: Sequence[str] = (), config: dict | None = None) -> list[dict]:
    """The reviewer spawns ``band_worker``, waits, and files; the worker runs a toolkit tool and files.
    The worker's first call waits until the reviewer has asked for ``wait_for_reply``, so a cut at the
    reviewer's wait finds the worker still working (by construction). ``formats``: the report's published
    formats (none by default; ``["html"]`` publishes ``report.html``); ``config``: ``orchestration.yaml``
    settings for the run's configuration."""
    from tests.invariants.drivers import handles_in, handles_shown, report_content, tool_named
    from tests.fixtures.store_records import RECORD as STORE_RECORD

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch, config=config)
    brief = f"Run the band position-angle summary on {product} and report the band ratio it returns."
    waiting = asyncio.Event()

    def wait(sent):
        waiting.set()
        return ("wait_for_reply", {"timeout_s": 120})

    async def run_tool(sent):
        await waiting.wait()
        return (tool_named(sent, "band_pa_summary"), {"csv_path": str(product), "src": dict(STORE_RECORD)})

    reviewer_net.load([
        ("spawn", {"definition": "analyst", "name": "band_worker", "brief": brief}),
        wait,
        lambda sent: ("write_report", {"content": report_content(
            "reviewer", claim=f"The band ratio is {{{{{handles_in(sent.user_text(), 'band_worker', 'r')[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([
        run_tool,
        lambda sent: ("write_report", {"content": report_content(
            "worker", claim=f"The band ratio is {{{{{handles_shown(sent, 'band_worker', 'r')[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, report_formats=list(formats),
                                         **_ledger_options()), timeout=300))
    return _rows()


def human_run(tmp_path, monkeypatch) -> list[dict]:
    """The reviewer asks the human a question and waits for the reply; it files; the router sends its
    report; the human ends the run."""
    from tests.doubles import ScriptedHuman
    from tests.invariants.drivers import CLAIM, report_content

    reviewer_net, _child_net, _product, run_id = _research_run(tmp_path, monkeypatch)
    reviewer_net.load([
        ("message", {"to": "human", "text": "Which energy band should the ratio use?"}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("write_report", {"content": report_content("reviewer", claim=CLAIM)}),
        ("turn_end", {"summary": "filed"}),
    ])
    human = ScriptedHuman(["Use the 2-8 keV band.", "done"])
    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human=human, **_ledger_options()),
                                 timeout=300))
    assert not human.errors
    return _rows()


#: The model the priced ledgers book their calls at (litellm prices it).
PRICED = {"name": "sonnet", "provider": "anthropic", "model": "claude-sonnet-4-5"}


def book_calls(path: Path, calls: Sequence[tuple[str, int]], *, opened: Sequence[tuple[str, dict]] = ()) -> list[dict]:
    """Write to the ledger at ``path`` as a run's process does, through production's monitor and cost meter
    (a monitor over an existing ledger appends and continues its numbering; the meter seeded from it):
    each ``opened`` instance (``unit.spawn``, its keyword arguments), then one priced call per
    ``(instance, input tokens)`` booked under that instance's turn (``CURRENT_INSTANCE``). Returns the
    ledger's rows."""
    from auto_research.models.types import ModelUsage, RoleModelConfig
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import CURRENT_INSTANCE, read_rows
    from auto_research.observability.costs import CostMeter

    async def write() -> None:
        monitor = RunMonitor(run_id=path.parent.name, jsonl_path=path)
        meter = CostMeter(run_id=path.parent.name, monitor=monitor)
        if path.is_file():
            meter.seed_from_ledger(path)
        monitor.cost_meter = meter
        for name, spec in opened:
            await monitor.open_instance(name, **spec)
        config = RoleModelConfig(**PRICED)
        for instance, tokens in calls:
            token = CURRENT_INSTANCE.set(instance)
            try:
                await meter.record_call("analyst", config, ModelUsage(input_tokens=tokens, output_tokens=tokens // 10))
            finally:
                CURRENT_INSTANCE.reset(token)

    path.parent.mkdir(parents=True, exist_ok=True)
    asyncio.run(write())
    return list(read_rows(path))


def priced_ledger(path: Path) -> list[dict]:
    """A ledger with three instances (a root, its child, the overseer) and priced calls booked to each."""
    return book_calls(path, (("reviewer", 1000), ("worker", 3000), ("overseer", 500), ("worker", 7000)), opened=(
        ("reviewer", {"definition": "reviewer"}),
        ("worker", {"definition": "analyst", "parent": "reviewer", "call": "c1", "model": "analyst/sonnet"}),
        ("overseer", {"definition": "overseer"})))


@contextmanager
def served(build: Callable[[int], Any]) -> Iterator[str]:
    """The app ``build(port)`` makes, served by uvicorn on a free loopback port in a thread, as
    ``python -m ui.server`` serves it; yields its base URL. Shut down on exit."""
    import uvicorn

    from tests.ports import free_ports

    (port,) = free_ports(1)
    server = uvicorn.Server(uvicorn.Config(build(port), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "the server started"
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=20)


@contextmanager
def run_process(run_id: str) -> Iterator[Any]:
    """A process that holds ``run_id``'s run lock as a run's process does (production's
    ``run_lock.hold``), so ``run_access.is_running`` reads it as running; yields the process (``kill()`` it
    to end the run's process as a crash does: the kernel releases the lock). Killed on exit."""
    import subprocess
    import sys

    process = subprocess.Popen([sys.executable, "-c",
                                "import time; from auto_research.run_lock import hold\n"
                                f"with hold({run_id!r}):\n    print('ready', flush=True); time.sleep(600)"],
                               stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == "ready", "the run's process holds its lock"
        yield process
    finally:
        process.kill()
        process.wait()


class _SocketRun:
    """The run side of a talk test (``socket_run``): production's question router, human edge and UI socket
    on a loop of their own in a thread."""

    def __init__(self, run_id: str) -> None:
        import asyncio

        self.run_id = run_id
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.got: list[str] = []

    def call(self, coroutine: Any, timeout: float = 20.0) -> Any:
        import asyncio

        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(timeout)

    def ask(self, query: Any) -> Any:
        """Put ``query`` to the human through the router, as a seat's ``message(to="human")`` does; returns it
        once the edge holds it open."""
        import asyncio

        async def deliver(text, handles, kind):
            self.got.append(text)

        async def put() -> None:
            self.router.ask_human(query, deliver=deliver)
            for _ in range(500):
                if query.id in self.edge.open_ids():
                    return
                await asyncio.sleep(0.01)
            raise AssertionError("the edge holds the question open")

        self.call(put())
        return query

    def delivered(self, *, within: float) -> list[str]:
        """The texts delivered to the asker, once at least one arrived (or ``within`` seconds passed)."""
        deadline = time.monotonic() + within
        while not self.got and time.monotonic() < deadline:
            time.sleep(0.02)
        return [text for text in self.got]


@contextmanager
def socket_run(run_id: str, *, commands: bool = False) -> Iterator[_SocketRun]:
    """A run's talking side as production wires it for a UI-only run (``tests/test_ui_answer.py``): its
    ledger (``RunMonitor`` at ``run_access.ledger_path``), run control, human edge with no channel, the
    question router over it, and its UI socket (``hitl.ui.RunSocket``) serving at ``run_access.socket_path``.
    ``commands``: the run's command context attached as ``wire_seats`` attaches it
    (``graph.runtime.command_context``, an empty roster); else the run is still starting. Closed on exit."""
    from auto_research import run_access
    from auto_research.hitl.edge import HumanEdge
    from auto_research.hitl.router import SeatRouter
    from auto_research.hitl.ui import RunSocket
    from auto_research.monitor import RunMonitor
    from auto_research.run_control import RunControl

    run = _SocketRun(run_id)
    run.thread.start()

    async def build() -> None:
        run.monitor = RunMonitor(run_id=run_id, jsonl_path=run_access.ledger_path(run_id), chatter=10)
        run.control = RunControl(ledger=run.monitor)
        run.edge = HumanEdge(None, monitor=run.monitor, run_control=run.control)
        run.router = SeatRouter(run.control, human_handler=run.edge, monitor=run.monitor)
        run.socket = RunSocket(run_id, monitor=run.monitor, edge=run.edge)
        if commands:
            from auto_research.graph.runtime import command_context

            run.socket.attach_commands(command_context(run.control, units=lambda: {}, monitor=run.monitor,
                                                      run_id=run_id))
        await run.socket.start()

    try:
        run.call(build())
        yield run
    finally:
        if getattr(run, "socket", None) is not None:
            run.call(run.socket.aclose())
        run.loop.call_soon_threadsafe(run.loop.stop)
        run.thread.join(10)

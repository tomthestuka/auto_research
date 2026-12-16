"""A parent's stop closes the stopped units' processes, and only theirs (row S3 of the subtree-stop plan;
``units.wiring.UnitProcesses.close``, wired as ``Spawner.seat_closer`` by ``graph.runtime.wire_seats``).

Slow: a run wired as production wires it (the oracle's ``open_run``: ``wire_seats``, the run's spawn
registry, real jailed REPLs and shell servers on the fixture toolkit, only the providers' network scripted),
with three working analyst seats under the coordinator. Working seat 0 (a starting seat, whose processes
the run holds) opens its reader, spawns a child (whose processes are its own) and both run a jailed
``sleep`` in their shells; working seat 1 has run a command and filed. The coordinator stops seat 0 and its
subtree (warned, then confirmed). Read from the OS and the ledger:

Quick, on the pieces: a unit's close and the run's shutdown overlapping close each process once, in either
order; a close that will not finish is bounded by the stop (``spawn.close_timeout``, the checklist ✗).

0. ``UnitProcesses.close`` itself, on two working analysts wired as the run wires them, every process
   started: one unit's REPL, shell server, opener and ``/tmp`` closed, its shell refusing to start again,
   the other's untouched;
1. every process of the stopped units (each one whose jail binds the unit's ``/tmp``, and every process
   under it: REPL, shell server, the ``sleep``, opener) is gone, their ``/tmp`` removed, a stopped seat's
   shell never starts again, and the stop's checklist says their processes closed; the peer's processes
   all live and its shell still answers;
2. on the session leg (production's ``SessionDriver`` over the oracle's scripted runtime), the stopped seat's
   kept session is closed by its stop (``session.closed``) and the peer's stays open, the stopped seat's
   driver and ``/tmp`` out of the run's lists;
3. with a throwaway store (versitygw and Postgres), the stopped units' store keys are revoked, judged by
   the store's catalog and its S3 server, and the peer's are kept.
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import psutil
import pytest

from tests.test_store_servers import SECRETS, _no_dotenv, make_store  # noqa: F401 - fixtures
from tests.test_subtree_stop import _after_stop, _filed, _hang, _until
from tests.test_unit_processes import _bash, _wired, host  # noqa: F401 - fixture

LEAD, WORKER0, WORKER1 = "analyst_lead", "analyst_worker_0", "analyst_worker_1"
KID = "sleeper"
BASH = "mcp_builtin_bash_exec"
#: The jailed commands each stopped unit runs when its parent stops it, told apart by their length.
SLEEPS = {WORKER0: "sleep 611", KID: "sleep 612"}

needs_bwrap = pytest.mark.skipif(not shutil.which("bwrap"), reason="the OS jail (bwrap) is not installed here")
needs_store = pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("versitygw", "initdb", "pg_ctl")),
    reason="versitygw and Postgres are not installed here")


def _alive(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _cmdline(proc: psutil.Process) -> str:
    try:
        return " ".join(proc.cmdline())
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return ""


def _processes_of(tmp: Path) -> set[int]:
    """Every live process of one unit, read from the OS: each process of this test whose command line
    binds the unit's ``/tmp`` (its REPL's, its shell server's and its opener's jails), and every process
    under it (what each runs: the REPL, the server, a command and its children)."""
    found: set[int] = set()
    for proc in psutil.Process().children(recursive=True):
        if str(tmp) not in _cmdline(proc):
            continue
        found.add(proc.pid)
        try:
            found |= {child.pid for child in proc.children(recursive=True)}
        except psutil.NoSuchProcess:
            continue
    return {pid for pid in found if _alive(pid)}


async def _survivors(pids: set[int], *, settle: float = 10.0) -> set[int]:
    """Which of ``pids`` still live once the kernel had up to ``settle`` seconds to finish them: a jail's
    processes end after its first process (the kernel ends a PID namespace with it), so one may still
    be exiting (seen in state D) when the close returns."""
    loop = asyncio.get_running_loop()
    end = loop.time() + settle
    while any(_alive(pid) for pid in pids) and loop.time() < end:
        await asyncio.sleep(0.05)
    return {pid for pid in pids if _alive(pid)}


def _running(command: str, within: set[int]) -> bool:
    """Whether ``command`` runs as one of the processes ``within`` (by itself or under ``sh -c``)."""
    for pid in within:
        try:
            if _alive(pid) and _cmdline(psutil.Process(pid)).endswith(command):
                return True
        except psutil.NoSuchProcess:
            continue
    return False


def _s3_code(credentials) -> str:
    """What the store's S3 server answers ``credentials`` asking for a bucket's versions: its error code,
    or ``allowed``."""
    import boto3
    from botocore.config import Config
    from botocore.exceptions import ClientError

    client = boto3.client("s3", endpoint_url=credentials.s3_endpoint, region_name=credentials.region,
                          aws_access_key_id=credentials.access_key_id,
                          aws_secret_access_key=credentials.secret_access_key,
                          config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 1}))
    try:
        client.list_object_versions(Bucket="ixpe", MaxKeys=1)
    except ClientError as exc:
        return exc.response["Error"]["Code"]
    return "allowed"


async def _scenario(tmp_path: Path, store=None) -> dict:
    """The run above; returns what the test reads. With ``store`` (a started throwaway store), each of
    the three units holds its own store keys in the run's ``RunKeys`` (``RunControl.credentials``), as
    ``wire_unit`` issues a unit's keys (``issue_unit_keys``) where the run binds a store."""
    from auto_research.store import keys
    from auto_research.units.wiring import unit_tmp
    from tests.invariants.drivers import open_run

    seen: dict = {}
    async with open_run(tmp_path, workers=3) as run:
        spawner, control = run.spawner, run.control
        tmps = {name: unit_tmp(run.run_id, name) for name in (WORKER0, KID, WORKER1)}
        lead, worker0, worker1, kid = (run.models["lead"], run.models["worker"], run.peer_models[0],
                                       run.peer_models[1])
        worker0.load([("read_file", {"path": "/tmp/nothing-here.txt"}),  # its reader started (its opener)
                      ("spawn", {"definition": "analyst", "name": KID, "brief": "Keep the shell busy for a while.",
                                 "model": "analyst/worker_2"}),
                      (BASH, {"command": SLEEPS[WORKER0], "timeout_s": 900})])
        kid.load([(BASH, {"command": SLEEPS[KID], "timeout_s": 900})])
        worker1.load([(BASH, {"command": "echo alive"}), *_filed("worker")])

        async def stop(sent):
            def busy() -> bool:
                held = spawner.children.get(WORKER1)
                return (held is not None and held.status == "filed"
                        and all(_running(SLEEPS[n], _processes_of(tmps[n])) for n in SLEEPS))

            await _until(busy, what="both sleeps in their jails and working seat 1 filed", timeout=180)
            seen["before"] = {name: _processes_of(tmp) for name, tmp in tmps.items()}
            if store is not None:
                seen["issued"] = {name: await control.credentials.issue(store, name, "producer")
                                  for name in (WORKER0, KID, WORKER1)}
            seen["warned"] = await spawner.stop(LEAD, WORKER0, call="s1")
            seen["stopped"] = await spawner.stop(LEAD, WORKER0, call="s2", confirm=True)
            seen["after"] = {name: await _survivors(pids) if name != WORKER1 else {p for p in pids if _alive(p)}
                             for name, pids in seen["before"].items()}
            seen["tmps"] = {name: tmp.exists() for name, tmp in tmps.items()}
            seen["openers"] = {name: getattr(getattr(spawner.units.get(name), "opener", None), "is_alive", None)
                               for name in (WORKER0, KID)}
            seen["peer_shell"] = await run.units[WORKER1].sandbox.call_mcp_tool(
                "mcp.builtin.bash_exec", {"command": "echo still here"})
            try:
                await run.units[WORKER0].sandbox.call_mcp_tool("mcp.builtin.bash_exec", {"command": "true"})
            except RuntimeError as exc:
                seen["restart"] = str(exc)
            if store is not None:
                live = (await keys.live_runs(store)).get(run.run_id, [])
                seen["live"] = {name: keys.principal(run.run_id, name) in live for name in (WORKER0, KID, WORKER1)}
                seen["s3"] = {name: await asyncio.to_thread(_s3_code, held) for name, held in seen["issued"].items()}
            seen["done"] = True
            await _hang(sent)

        lead.load([("rebrief", {"child": WORKER0, "brief": "Keep the shell busy for a while."}),
                   ("rebrief", {"child": WORKER1, "brief": "Say whether the shell answers."}), stop])

        async def wait_then_file(sent):
            await _until(lambda: seen.get("done"), what="the coordinator's stop", timeout=300)
            return _filed()[0]

        turn = await run.turn("reviewer", [("rebrief", {"child": LEAD, "brief": "Tabulate the ratios."}),
                                           wait_then_file, _filed()[1]])
        seen["turn"] = turn
        seen["rows"] = run.ledger_events()
    return seen


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=420))


# ── quick: the pieces ─────────────────────────────────────────────────────────────────────────


class _Slow:
    """A unit's driver or REPL whose close takes a moment (what lies outside the code under test: a runtime
    session, a REPL process), counting its closes."""

    def __init__(self) -> None:
        self.closes = 0

    async def close(self) -> None:
        self.closes += 1
        await asyncio.sleep(0.05)

    shutdown = close


class _Opener:
    def __init__(self) -> None:
        self.closes = 0

    def close(self) -> None:
        self.closes += 1


@pytest.mark.parametrize("first", ["close", "shutdown"])
def test_a_units_close_and_the_runs_shutdown_overlapping_close_each_process_once(tmp_path, first):
    """A parent's stop closing one seat while the run ends (``/stop``, the run's end): whichever starts
    first, each driver and opener is closed once and each ``/tmp`` removed; the closed seat's REPL is
    closed by its close (the run closes the others' with its sandboxes)."""
    from types import SimpleNamespace

    from auto_research.units.wiring import UnitProcesses

    async def go():
        processes, seats = UnitProcesses(), {}
        for name in ("a", "b"):
            seat = SimpleNamespace(opener=_Opener(), sandbox=_Slow(), _driver=_Slow())
            (tmp_path / name).mkdir()
            processes.adopt(name, seat, tmp_path / name)
            seats[name] = seat
        calls = [processes.close("a"), processes.shutdown()]
        if first == "shutdown":
            calls.reverse()
        started = asyncio.ensure_future(calls[0])
        await asyncio.sleep(0)  # the first is under way, awaiting its first close
        await asyncio.gather(started, calls[1])
        return seats

    seats = asyncio.run(go())
    closes = {name: (s._driver.closes, s.opener.closes, s.sandbox.closes) for name, s in seats.items()}
    assert closes == {"a": (1, 1, 1), "b": (1, 1, 0)}, closes
    assert not (tmp_path / "a").exists() and not (tmp_path / "b").exists()


def test_a_seats_close_that_will_not_finish_is_bounded_by_the_stop(monkeypatch):
    """A starting seat's close runs each step whatever the one before did, a cancel included, so the stop
    bounds it by waiting, never by cancelling: past ``child_close_timeout_s`` the stop goes on, records
    ``spawn.close_timeout`` and says on its checklist that the processes are still closing."""
    from types import SimpleNamespace

    from auto_research import env
    from auto_research.units.spawn import Child, Spawner
    from tests.test_subtree_stop import _registry

    timeouts = env.runtime_timeouts()
    monkeypatch.setattr(env, "runtime_timeouts", lambda: timeouts._replace(child_close_s=0.5))
    rows: list = []

    class Monitor:
        async def record(self, team, event, *, level, actor, summary, data):
            rows.append({"event": event, "actor": actor, "data": data})

        def record_now(self, team, event, *, level, actor, summary, data):
            rows.append({"event": event, "actor": actor, "data": data})

    async def go():
        release = asyncio.Event()

        async def close_on(instance):  # its first step hangs; it runs the rest after a cancel too
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                pass
            await release.wait()

        spawner = Spawner(_registry(), context=SimpleNamespace(run_id=None, run_control=None, monitor=Monitor(),
                                                               router=None))
        spawner.children["helper"] = Child(instance="helper", parent="lead", definition="reviewer",
                                           source="helper", status="idle")
        spawner.seat_closer = close_on
        outcome = await asyncio.wait_for(spawner.stop("lead", "helper", call="c1"), timeout=10)
        release.set()
        await asyncio.sleep(0.01)
        return outcome

    outcome = asyncio.run(go())
    assert outcome.text.startswith("Stopped helper"), outcome.text
    (end,) = [r["data"] for r in rows if r["event"] == "stop.end"]
    steps = {what: (done, detail) for what, done, detail in end["steps"]}
    assert steps["processes closed"] == (False, "helper: still closing after 0 s"), steps
    assert [r["data"] for r in rows if r["event"] == "spawn.close_timeout"] == [
        {"instance": "helper", "what": "processes"}]


@pytest.mark.xfail(strict=True, reason="row ST4: a second Spawner.close cancels a child whose close is still under "
                                       "way, cutting its processes' close (spawn.close_error CancelledError)")
def test_a_second_run_close_waits_for_a_childs_close_under_way_and_never_cancels_it_again(monkeypatch):
    """Row ST4 (S7 2026-12-16: ``spawn.close_timeout`` then ``spawn.close_error CancelledError()`` for an idle
    child at the run's stop): the run's stop closes the spawn registry twice (the stop's own step, then the
    cleanup's first step, ``graph.runtime``). A child whose close outlasts ``child_close_timeout_s`` is
    recorded once as a timeout; the second close cancels it no more, so its processes' close (the REPL's
    shutdown, here a slow one) runs to its end and no ``spawn.close_error`` is recorded."""
    from types import SimpleNamespace

    from auto_research import env
    from auto_research.units.spawn import Child, Spawner
    from tests.test_subtree_stop import _registry

    timeouts = env.runtime_timeouts()
    monkeypatch.setattr(env, "runtime_timeouts", lambda: timeouts._replace(child_close_s=0.2))
    rows: list = []
    closed: list = []

    class Monitor:
        async def record(self, team, event, *, level, actor, summary, data):
            rows.append({"event": event, "actor": actor, "data": data})

        def record_now(self, team, event, *, level, actor, summary, data):
            rows.append({"event": event, "actor": actor, "data": data})

    class SlowRepl:  # a REPL whose process takes a second to exit
        async def shutdown(self):
            await asyncio.sleep(1.0)
            closed.append("repl")

    class Processes:
        async def shutdown(self):
            closed.append("processes")

    async def go():
        spawner = Spawner(_registry(), context=SimpleNamespace(run_id=None, run_control=None, monitor=Monitor(),
                                                               router=None))
        child = spawner.children["kid"] = Child(instance="kid", parent="lead", definition="reviewer",
                                                source="kid", status="idle")
        context = SimpleNamespace(sandboxes=[SlowRepl()], processes=Processes())

        async def life():  # an idle child's run task: it closes what it started when cancelled (``_life``)
            try:
                await asyncio.Event().wait()
            finally:
                await spawner._close_processes(child, context)

        child.task = asyncio.create_task(life())
        await asyncio.sleep(0)
        await spawner.close()  # the stop's own step: the close outlasts its bound
        await spawner.close()  # the cleanup's first step
        await asyncio.wait({child.task}, timeout=5)

    asyncio.run(go())
    assert [r["data"] for r in rows if r["event"] == "spawn.close_error"] == [], rows
    assert [r["actor"] for r in rows if r["event"] == "spawn.close_timeout"] == ["kid"], rows
    assert closed == ["repl", "processes"], closed


@pytest.mark.slow
@needs_bwrap
def test_closing_one_unit_closes_its_repl_shell_opener_and_tmp_and_leaves_the_others(host, tmp_path):
    from auto_research.units.wiring import unit_tmp

    run_id = "s3-close"
    names = ("analyst_worker_0", "analyst_worker_1")
    tmps = {name: unit_tmp(run_id, name) for name in names}

    async def go():
        workers, sandboxes, processes = await _wired(host, tmp_path, run_id)
        try:
            for worker in workers:  # every process of each unit started (each lazy, R2g)
                worker.opener.start()
                await processes.start(worker.agent_key)
                await worker.sandbox.start()
            before = {name: _processes_of(tmp) for name, tmp in tmps.items()}
            await processes.close(names[0])
            after = {name: await _survivors(pids) if name == names[0] else {p for p in pids if _alive(p)}
                     for name, pids in before.items()}
            alive = {w.agent_key: (w.sandbox.is_alive, w.opener.is_alive, processes.started(w.agent_key))
                     for w in workers}
            left = {name: tmp.exists() for name, tmp in tmps.items()}
            peer = await _bash(sandboxes[1], "echo ok")
            with pytest.raises(RuntimeError, match="closed at its stop; its shell does not start again"):
                await processes.start(names[0])
            await processes.close(names[0])  # a second close finds nothing left
            lists = ([w.driver in processes.drivers for w in workers],
                     [tmps[n] in processes.tmps for n in names])
            return before, after, alive, left, peer, [w.opener for w in workers], processes.openers, lists
        finally:
            for sandbox in sandboxes:
                await sandbox.shutdown()
            await processes.shutdown()

    before, after, alive, left, peer, openers, held, lists = asyncio.run(go())
    assert len(before[names[0]]) >= 3, before  # its REPL's, its shell's and its opener's jails at least
    assert not after[names[0]], f"processes outlived the unit's close: {sorted(after[names[0]])}"
    assert alive == {names[0]: (False, False, False), names[1]: (True, True, True)}, alive
    assert left == {names[0]: False, names[1]: True}
    assert after[names[1]] == before[names[1]] and peer["exit_code"] == 0 and peer["stdout"].strip() == "ok"
    assert held == [openers[1]], "the closed unit's opener is still the run's to close"
    assert lists == ([False, True], [False, True]), "the closed unit's driver or /tmp is still the run's to close"


@pytest.mark.slow
@needs_bwrap
def test_a_stop_closes_every_process_of_the_stopped_units_and_none_of_the_peers(tmp_path):
    seen = _run(_scenario(tmp_path))

    assert seen["turn"].filed, seen["turn"].error
    before, after = seen["before"], seen["after"]
    for name in (WORKER0, KID):
        # Its REPL's and its shell's jails at least, the sleep under the shell.
        assert len(before[name]) >= 3, (name, before[name])
        assert not after[name], f"{name}'s processes outlived its stop: {sorted(after[name])}"
        assert not seen["tmps"][name], f"{name}'s /tmp outlived its stop"
    assert seen["openers"][WORKER0] is False, "the stopped seat's opener outlived its stop"
    # The peer's REPL and shell live on, its shell answering.
    assert before[WORKER1] and after[WORKER1] == before[WORKER1] and seen["tmps"][WORKER1]
    assert seen["peer_shell"]["exit_code"] == 0 and seen["peer_shell"]["stdout"].strip() == "still here"
    assert seen["restart"] == f"{WORKER0}'s processes were closed at its stop; its shell does not start again"

    assert seen["warned"].text.startswith(f"{WORKER0}'s subtree holds open work:"), seen["warned"].text
    assert seen["stopped"].text.startswith(f"Stopped {WORKER0} and its subtree ({KID}, {WORKER0}), leaf to root:")
    rows = seen["rows"]
    (end,) = [r["data"] for r in rows if r["event"] == "stop.end"]
    steps = {what: (done, detail) for what, done, detail in end["steps"]}
    assert steps["processes closed"] == (True, f"{KID}, {WORKER0}"), steps
    assert steps["turns ended"][0] and steps["tool calls aborted"][0], steps
    assert not [r for r in rows if r["event"] in ("spawn.close_error", "spawn.close_timeout")]
    ends = [r["actor"] for r in rows if r["event"] == "unit.end" and r["data"]["reason"] == f"stopped by {LEAD}"]
    assert ends == [KID, WORKER0]
    assert _after_stop(rows, {KID, WORKER0}) == []


@pytest.mark.slow
@needs_bwrap
def test_a_stopped_seats_runtime_session_closes_with_it_and_the_peers_stays_open(tmp_path):
    """On the session leg each working seat files and keeps its session (a filed turn is kept for a
    resume, ``SessionDriver``); the coordinator stops seat 0: its kept session's runtime is closed by the
    stop, seat 1's stays open, and seat 0's driver and ``/tmp`` are out of the run's lists."""
    from auto_research.units.wiring import unit_tmp
    from tests.invariants.drivers import SESSION_LEG, open_run

    seen: dict = {}

    async def go():
        async with open_run(tmp_path, workers=2, leg=SESSION_LEG) as run:
            spawner = run.spawner
            processes = spawner.seat_closer.__self__  # the run's UnitProcesses (wire_seats)
            lead, worker0, worker1 = run.models["lead"], run.models["worker"], run.peer_models[0]
            worker0.load(_filed("worker"))
            worker1.load(_filed("worker"))

            async def stop(sent):
                await _until(lambda: all(spawner.children[n].status == "filed" for n in (WORKER0, WORKER1)),
                             what="both working seats filed", timeout=120)
                drivers = [run.units[n].driver for n in (WORKER0, WORKER1)]
                # Each seat's kept session: the runtime its driver holds open for a resume.
                sessions = [[held[1] for held in d._sessions.values()] for d in drivers]
                seen["kept"] = [[rt.closed for rt in held] for held in sessions]
                tmps = [unit_tmp(run.run_id, n) for n in (WORKER0, WORKER1)]
                seen["before"] = ([d in processes.drivers for d in drivers], [t in processes.tmps for t in tmps])
                seen["stopped"] = await spawner.stop(LEAD, WORKER0, call="s1")
                seen["after"] = ([d in processes.drivers for d in drivers], [t in processes.tmps for t in tmps])
                seen["closed"] = [[rt.closed for rt in held] for held in sessions]
                seen["done"] = True
                await _hang(sent)

            lead.load([("rebrief", {"child": WORKER0, "brief": "Say whether the product holds rows."}),
                       ("rebrief", {"child": WORKER1, "brief": "Say whether the product holds columns."}), stop])

            async def wait_then_file(sent):
                await _until(lambda: seen.get("done"), what="the coordinator's stop", timeout=300)
                return _filed()[0]

            seen["turn"] = await run.turn("reviewer", [("rebrief", {"child": LEAD, "brief": "Tabulate the ratios."}),
                                                       wait_then_file, _filed()[1]])

    _run(go())
    assert seen["turn"].filed, seen["turn"].error
    assert seen["stopped"].text.startswith(f"Stopped {WORKER0}"), seen["stopped"].text
    assert seen["before"] == ([True, True], [True, True]) and seen["after"] == ([False, True], [False, True])
    assert seen["kept"] == [[False], [False]], "each filed seat keeps one open session"
    assert seen["closed"] == [[True], [False]], "the stop closes the stopped seat's session and only its"


@pytest.mark.slow
@needs_bwrap
@needs_store
def test_a_stop_revokes_the_stopped_units_store_keys_and_keeps_the_peers(tmp_path, make_store):
    from tests.test_store_keys import _started

    store = _started(make_store())
    seen = _run(_scenario(tmp_path, store=store))

    assert seen["turn"].filed, seen["turn"].error
    # Judged by the store: its catalog holds no live key of a stopped unit, the peer's still live; its S3
    # server refuses a stopped unit's key as unknown and still knows the peer's.
    assert seen["live"] == {WORKER0: False, KID: False, WORKER1: True}, seen["live"]
    assert seen["s3"][WORKER0] == seen["s3"][KID] == "InvalidAccessKeyId", seen["s3"]
    assert seen["s3"][WORKER1] != "InvalidAccessKeyId", seen["s3"]
    (end,) = [r["data"] for r in seen["rows"] if r["event"] == "stop.end"]
    steps = {what: (done, detail) for what, done, detail in end["steps"]}
    assert steps["store keys revoked"] == (True, f"{KID}, {WORKER0}"), steps

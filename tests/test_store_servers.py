"""A local store's servers (``store.launch``) and the stores' launch preflight items (``store.health``),
on throwaway stores in temporary folders on local disk: real versitygw (+ IAM) and Postgres."""

from __future__ import annotations

from tests.seats import coordinator_definition

import asyncio
import json
import os
import shutil
import signal
import socket
import tempfile
import threading
import time
from pathlib import Path

import pytest
import yaml

from auto_research.config_paths import CONFIG_DIR_ENV
from auto_research.preflight import Preflight, PreflightError, build_default_preflight
from auto_research.store import config as store_config
from auto_research.store import launch

pytestmark = pytest.mark.skipif(
    not all(shutil.which(b) for b in ("versitygw", "initdb", "pg_ctl")),
    reason="versitygw and Postgres (initdb, pg_ctl) are not installed in this environment")

SECRETS = {"T_S3_KEY": "testadmin", "T_S3_SECRET": "testsecret0123456789", "T_PG_PASSWORD": "pg secret"}
ADMIN = {"s3_access_key": "T_S3_KEY", "s3_secret_key": "T_S3_SECRET", "catalog_password": "T_PG_PASSWORD"}
#: Sockets need a short local folder outside the temp root (``launch`` refuses one inside it).
SOCKETS_PARENT = "/dev/shm"

L1 = pytest.mark.xfail(strict=True, reason="store-liveness row L1")
C1 = pytest.mark.xfail(strict=True, reason="store-liveness row C1")


def set_settings(**keys) -> None:
    """Write ``keys`` (the store-liveness settings: ``store_ready_timeout_s``, ``store_connect_timeout_s``,
    ``store_catalog_retry_s``, ``store_s3_attempts``) into the ``orchestration.yaml`` this process reads;
    production reads them at each use."""
    from auto_research.config_paths import orchestration_yaml

    path = orchestration_yaml()
    path.write_text(yaml.safe_dump({**(yaml.safe_load(path.read_text()) or {}), **keys}))


@pytest.fixture(autouse=True)
def _no_dotenv(tmp_path, monkeypatch):
    """The admin variables come from the test's environment; the project's ``.env`` is never loaded."""
    monkeypatch.setattr("auto_research.env._ENV_FILE", tmp_path / "absent.env")


from tests.ports import free_ports as _free_ports  # noqa: E402 — collision-free across xdist workers


@pytest.fixture
def make_store(tmp_path, monkeypatch):
    """``make_store(**fields) -> LocalStore``: a store under ``tmp_path`` on free ports, declared in an
    ``orchestration.yaml`` this process reads (``AUTO_RESEARCH_CONFIG_DIR``), beside the repository's
    other configuration (``copy_repo_config``: the unit definitions and ``models.yaml`` a run's wiring
    reads); every store made is stopped afterwards."""
    from tests.fixtures.toolkit import copy_repo_config

    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    made, sockets_made = [], []
    config = copy_repo_config(tmp_path / "config")
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
    store_config.reset()

    def make(extra_config: dict | None = None, **fields):
        s3, iam, catalog = _free_ports(3)
        sockets = fields.get("socket_dir")
        if not sockets:  # made here: removed at teardown, also when the store is refused or never started
            sockets = tempfile.mkdtemp(prefix="ars-", dir=SOCKETS_PARENT)
            sockets_made.append(sockets)
        (tmp_path / "root").mkdir(exist_ok=True)
        entry = {"name": "db", "kind": "local", "root": str(tmp_path / "root"), "state_dir": str(tmp_path / "state"),
                 "socket_dir": str(sockets), "ports": {"s3": s3, "iam": iam, "catalog": catalog},
                 "buckets": ["ixpe", "nicer"], "admin_env": ADMIN, **fields}
        (config / "orchestration.yaml").write_text(yaml.safe_dump(
            {"stores": [entry], **(extra_config or {})}))
        store_config.reset()
        store = store_config.store()
        made.append(store)
        return store

    yield make
    try:
        for store in reversed(made):
            launch.stop(store)
    finally:
        for folder in {*sockets_made, *(str(store.socket_dir) for store in made)}:
            shutil.rmtree(folder, ignore_errors=True)
        store_config.reset()


def _check(name: str) -> str | None:
    """Run the production preflight item ``name`` as the launch does; its failure message, or None."""
    checks = Preflight()
    checks.register(name, dict(build_default_preflight()._checks)[name])
    try:
        asyncio.run(checks.run_checklist())
    except PreflightError as exc:
        return str(exc)
    return None


def _store_names() -> list[str]:
    return [n for n in build_default_preflight().names() if n.startswith("store_")]


# ── launch ────────────────────────────────────────────────────────────────────


def test_start_serves_and_a_second_start_is_the_same_servers(make_store):
    store = make_store()
    record = launch.start(store)
    assert launch.down(store) == []
    assert launch.status(store) == record
    assert store.admin_client("s3").list_buckets()["Buckets"] == []
    pg_version = store.state_dir / "postgres" / "PG_VERSION"
    stamp = pg_version.stat().st_mtime_ns

    assert launch.start(store) == record, "a second start started other servers"
    assert launch.stop(store) is True
    assert launch.status(store) is None and len(launch.down(store)) == 3
    assert launch.stop(store) is False

    again = launch.start(store)
    assert again["pids"] != record["pids"] and launch.down(store) == []
    assert pg_version.stat().st_mtime_ns == stamp, "the catalog cluster was initialised twice"
    import psycopg

    with psycopg.connect(store.admin_dsn()) as conn:
        assert conn.execute("SELECT current_database()").fetchone()[0] == "db"


def test_a_second_server_set_on_the_same_state_dir_is_refused(make_store):
    store = make_store()
    record = launch.start(store)
    other_ports = dict(zip(("s3", "iam", "catalog"), _free_ports(3)))
    other = store.model_copy(update={"ports": store.ports.model_copy(update=other_ports)})
    with pytest.raises(RuntimeError, match="in use by servers started with other settings"):
        launch.start(other)
    assert launch.down(store) == [] and launch.down(other) != []

    # A set on another host: the lock is held (over NFS) by no process of this host. This test process
    # stands in for the remote holder (``holders`` never counts the calling process).
    launch.stop(store)
    import fcntl

    path = store.state_dir / "servers.json"
    path.write_text(json.dumps({**record, "host": "elsewhere.example"}))
    with open(store.state_dir / "server.lock", "a+") as remote:
        fcntl.flock(remote, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match="in use by servers on host elsewhere.example"):
            launch.start(store)
        with pytest.raises(RuntimeError, match="run on host elsewhere.example; stop them there"):
            launch.stop(store)
    assert launch.start(store)["host"] == socket.gethostname()


def test_ports_in_use_are_refused_and_nothing_is_left_running(make_store):
    store = make_store()
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", store.ports.s3))
        busy.listen()
        with pytest.raises(RuntimeError, match=f"port\\(s\\) s3 {store.ports.s3} already answer"):
            launch.start(store)
    assert launch.status(store) is None


def _wait_for(predicate, seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, "the condition did not come true"
        time.sleep(0.05)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1][0] != "Z"


@L1
def test_liveness_is_each_servers_own_answer(make_store):
    """Each server is asked directly (its health endpoint, PQping): not running before a start, serving
    after it; ``down`` names the servers not serving with their outcome."""
    store = make_store()
    set_settings(store_connect_timeout_s=1)
    assert launch.liveness(store) == {"iam": launch.NOT_RUNNING, "gateway": launch.NOT_RUNNING,
                                      "postgres": launch.NOT_RUNNING}
    assert [d.split(" (")[0] for d in launch.down(store)] == ["IAM service", "S3 gateway", "Postgres"]
    launch.start(store)
    assert launch.liveness(store) == {"iam": launch.SERVING, "gateway": launch.SERVING, "postgres": launch.SERVING}
    assert launch.down(store) == []


@L1
def test_a_new_iam_service_answers_200_on_its_health_path(make_store):
    """Ruling Q3 (a): new starts pass ``--health /health`` to the IAM service too."""
    import urllib.request

    store = make_store()
    launch.start(store)
    with urllib.request.urlopen(store.iam_endpoint + launch.HEALTH_PATH, timeout=5) as response:
        assert response.status == 200


@L1
def test_a_set_with_a_server_down_is_started_afresh(make_store):
    """A server not running (nothing on its port) at the deadline: the set lost it, so a launch stops the
    set and starts it afresh."""
    store = make_store()
    record = launch.start(store)
    set_settings(store_ready_timeout_s=2, store_connect_timeout_s=1)
    os.kill(record["pids"]["gateway"], signal.SIGTERM)
    _wait_for(lambda: launch.liveness(store)["gateway"] == launch.NOT_RUNNING)
    assert any(d.startswith("S3 gateway") and d.endswith(launch.NOT_RUNNING) for d in launch.down(store))
    fresh = launch.start(store)
    assert launch.down(store) == [] and fresh["pids"]["gateway"] != record["pids"]["gateway"]


def test_a_socket_dir_others_can_enter_is_refused(make_store):
    store = make_store()
    store.socket_dir.chmod(0o755)
    with pytest.raises(RuntimeError, match="must be yours alone"):
        launch.start(store)


def test_a_missing_root_is_refused(make_store, tmp_path):
    store = make_store(root=str(tmp_path / "absent"))
    with pytest.raises(RuntimeError, match="root .*absent is not a folder"):
        launch.start(store)


def test_a_folder_refusing_user_xattrs_is_refused(make_store, monkeypatch):
    """A file system without ``user.`` xattrs (NFS exports such as the runtime data dir's) cannot hold
    the gateway's metadata. The OS call is the fake: no local file system here refuses one."""
    import errno

    store = make_store()
    real = os.setxattr

    def refuse_in_state(path, *args, **kwargs):
        if Path(path).is_relative_to(store.state_dir):
            raise OSError(errno.EOPNOTSUPP, "Operation not supported", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "setxattr", refuse_in_state)
    with pytest.raises(RuntimeError, match="state_dir .* refuses user xattrs .*Operation not supported"):
        launch.start(store)
    assert launch.status(store) is None


def test_a_socket_dir_in_the_temp_root_is_refused(make_store):
    sockets = tempfile.mkdtemp(prefix="ars-", dir=tempfile.gettempdir())
    try:
        store = make_store(socket_dir=sockets)
        with pytest.raises(RuntimeError, match="lies in the temp root"):
            launch.start(store)
    finally:
        shutil.rmtree(sockets, ignore_errors=True)


def test_a_set_left_without_its_record_is_found_and_stopped(make_store):
    """A start killed between spawning its servers and writing their record leaves processes holding
    the lock: the next start finds them by the lock they hold and starts afresh; stop ends them."""
    store = make_store()
    first = launch.start(store)
    (store.state_dir / "servers.json").unlink()
    assert set(first["pids"].values()) <= set(launch.holders(store))
    fresh = launch.start(store)
    assert not set(first["pids"].values()) & set(launch.holders(store))
    assert launch.down(store) == [] and fresh["pids"] != first["pids"]
    (store.state_dir / "servers.json").unlink()
    assert launch.stop(store) is True and launch.holders(store) == [] and launch.status(store) is None


@L1
def test_a_busy_set_is_waited_for_and_never_restarted(make_store):
    """A gateway alive but not serving (SIGSTOPped: the kernel still accepts its connections) is
    waited for ``store_ready_timeout_s``, then the launch refuses, naming it, and stops nothing."""
    store = make_store()
    record = launch.start(store)
    set_settings(store_ready_timeout_s=1, store_connect_timeout_s=0.5)
    os.kill(record["pids"]["gateway"], signal.SIGSTOP)
    try:
        assert launch.liveness(store)["gateway"] == launch.NOT_SERVING
        with pytest.raises(RuntimeError, match=f"its servers run but do not serve: S3 gateway .*{launch.NOT_SERVING}"):
            launch.start(store)
        assert all(_alive(pid) for pid in record["pids"].values()), "a busy server was stopped"
        assert launch.status(store) == record
    finally:
        os.kill(record["pids"]["gateway"], signal.SIGCONT)
    assert launch.start(store) == record


@L1
def test_a_postgres_shutting_down_is_alive_not_serving_and_never_stopped_by_a_launch(make_store):
    """Postgres in smart shutdown, held by an open session, rejects new connections (PQping REJECT):
    the launch refuses naming it and stops nothing; once the session closes and Postgres exits, it is
    not running and the next launch starts the set afresh."""
    import subprocess

    import psycopg

    store = make_store()
    record = launch.start(store)
    set_settings(store_ready_timeout_s=1, store_connect_timeout_s=1)
    session = psycopg.connect(store.admin_dsn())
    try:
        subprocess.run([launch._binary("pg_ctl"), "-D", str(store.state_dir / "postgres"), "-m", "smart",
                        "-W", "stop"], check=True, capture_output=True)
        _wait_for(lambda: launch.liveness(store)["postgres"] == launch.NOT_SERVING)
        with pytest.raises(RuntimeError, match=f"its servers run but do not serve: Postgres .*{launch.NOT_SERVING}"):
            launch.start(store)
        assert _alive(record["pids"]["iam"]) and _alive(record["pids"]["gateway"]), "a launch stopped the set"
        assert launch.status(store) == record
    finally:
        session.close()
    _wait_for(lambda: launch.liveness(store)["postgres"] == launch.NOT_RUNNING, 30)
    set_settings(store_ready_timeout_s=10)
    fresh = launch.start(store)
    assert fresh["started_at"] != record["started_at"] and launch.down(store) == []


@L1
def test_a_set_whose_process_table_scan_misses_a_server_is_still_shared(make_store, monkeypatch):
    """The defect, deterministically: a ``/proc`` scan that misses a server (a file descriptor closed
    mid-scan, the kernel's race) never decides liveness, so a launch shares the healthy set and stops
    nothing."""
    store = make_store()
    record = launch.start(store)
    real = launch.holders

    def no_stop(s):
        pytest.fail("a launch stopped a healthy set")

    with monkeypatch.context() as scan:  # undone before the fixture's teardown stops the servers
        scan.setattr(launch, "holders", lambda s: [p for p in real(s) if p != record["pids"]["gateway"]])
        scan.setattr(launch, "_stop_holders", no_stop)
        assert launch.start(store) == record


@L1
def test_the_record_is_written_before_any_server_starts(make_store, monkeypatch):
    """D2: the record (host, settings, no pids yet) is written before the first server is spawned, and
    completed with the pids once the set is confirmed its own."""
    store = make_store()
    seen = []
    real = launch._spawn

    def spawn(argv, log, env, lock):
        seen.append(launch._read_record(store))
        return real(argv, log, env, lock)

    monkeypatch.setattr(launch, "_spawn", spawn)
    record = launch.start(store)
    first = seen[0]
    assert first is not None, "no record before the first server started"
    assert first["host"] == socket.gethostname() and first["settings"] == record["settings"]
    assert first["pids"] == {}
    assert set(record["pids"]) == {"iam", "gateway", "postgres"} and all(record["pids"].values())


@L1
def test_a_held_set_whose_record_has_no_pids_is_started_afresh(make_store):
    """A start that died after writing its record and before completing it: its servers are stopped
    and the set started afresh."""
    store = make_store()
    record = launch.start(store)
    (store.state_dir / "servers.json").write_text(json.dumps({**record, "pids": {}}))
    fresh = launch.start(store)
    assert fresh["pids"] and fresh["pids"] != record["pids"] and launch.down(store) == []
    assert not any(_alive(pid) for pid in record["pids"].values())


@L1
def test_a_stop_ends_postgres_whatever_the_process_scan_finds(make_store, monkeypatch):
    """D3: ``pg_ctl stop`` runs whenever ``postmaster.pid`` exists (pg_ctl checks its own pid file), so a
    scan that missed the postmaster stops it all the same."""
    store = make_store()
    launch.start(store)
    set_settings(store_ready_timeout_s=3, store_connect_timeout_s=1)
    postmaster = int((store.state_dir / "postgres" / "postmaster.pid").read_text().split()[0])
    real = launch.holders
    with monkeypatch.context() as scan:  # undone before the fixture's teardown stops the servers
        scan.setattr(launch, "holders", lambda s: [p for p in real(s) if p != postmaster])
        assert launch.stop(store) is True
    assert launch.liveness(store)["postgres"] == launch.NOT_RUNNING and not _alive(postmaster)


@L1
def test_a_stale_pid_file_naming_a_live_process_is_never_signalled_and_set_aside_at_start(make_store):
    """Main's ruling on review finding 1 (2026-12-03): after an unclean shutdown ``postmaster.pid`` can
    name a live process of this user's that is not Postgres (pg_ctl signals whatever pid the file names).
    A Postgres not running by its own answer (its socket refuses or is absent) is never signalled, by a
    stop or by a start; the next start renames the file aside (never deleted, its pid logged) and
    Postgres starts. The postmaster is SIGKILLed (its pid file stays) and the file then names a sleep this
    test owns."""
    import subprocess

    store = make_store()
    record = launch.start(store)
    data = store.state_dir / "postgres"
    postmaster = record["pids"]["postgres"]
    os.kill(postmaster, signal.SIGKILL)
    _wait_for(lambda: launch.liveness(store)["postgres"] == launch.NOT_RUNNING, 30)
    bystander = subprocess.Popen(["sleep", "300"])
    try:
        lines = (data / "postmaster.pid").read_text().split("\n")
        (data / "postmaster.pid").write_text("\n".join([str(bystander.pid), *lines[1:]]))
        assert launch.stop(store) is True  # the gateway and IAM still hold server.lock
        assert _alive(bystander.pid), "a stop signalled the pid a stale postmaster.pid named"
        assert (data / "postmaster.pid").exists()
        fresh = launch.start(store)
        assert _alive(bystander.pid), "a start signalled the pid a stale postmaster.pid named"
        assert launch.down(store) == [] and fresh["pids"]["postgres"] not in (postmaster, bystander.pid)
        aside = list(data.glob("postmaster.pid.stale-*"))
        assert len(aside) == 1 and aside[0].read_text().split("\n", 1)[0] == str(bystander.pid)
        log = (store.state_dir / "logs" / "postgres.log").read_text()
        assert f"named pid {bystander.pid}" in log and aside[0].name in log
    finally:
        bystander.kill()
        bystander.wait()


@L1
def test_the_status_command_names_each_servers_liveness(make_store):
    from auto_research.store.__main__ import _status

    store = make_store()
    launch.start(store)
    lines = _status(store)
    for server in ("iam", "gateway", "postgres"):
        assert f"  {server}: {launch.SERVING}" in lines, lines


#: File descriptors a launcher holds open before it starts: a server inherits ``server.lock`` at the
#: launcher's descriptor number, so behind them a server's own churning sockets sort first in its fd
#: table (probe P1, 2026-12-03: the condition under which a ``/proc`` scan missed a live server).
DUMMY_FDS = 300
#: Rounds of 8 concurrent launchers in the race test.
ROUNDS = 8


def _launch_at(barrier, queue) -> None:
    """One launcher process (spawned: it reads the store from the configuration the test wrote, its
    environment inherited): open :data:`DUMMY_FDS` descriptors, wait for the others (``barrier``, when
    given), then start."""
    store_config.reset()
    store = store_config.store()
    dummies = [open(os.devnull) for _ in range(DUMMY_FDS)]
    if barrier is not None:
        barrier.wait()
    try:
        queue.put(("ok", launch.start(store)))
    except BaseException as exc:  # noqa: BLE001 - reported to the test
        queue.put(("error", repr(exc)))
    finally:
        for dummy in dummies:
            dummy.close()


def test_concurrent_launches_share_one_set_and_stop_nothing(make_store):
    """The race (reproduced 2026-12-03 with 8 against the live store): the set is started by a
    launcher holding :data:`DUMMY_FDS` descriptors, so its servers hold ``server.lock`` at a high
    descriptor number; then 8 such launchers start it at one instant, :data:`ROUNDS` times, while 8
    threads open and close catalog connections and health requests (the gateway's sockets churn
    below the lock, where a ``/proc`` scan read them first and dropped the whole process, probe P1;
    the 758b550 scan failed it in 7 of 8 runs, 2026-12-03). Every launch returns the
    running set's record, no connection saw a shutdown, and every server serves after. Unmarked: a
    regression guard beside the deterministic form
    (``test_a_set_whose_process_table_scan_misses_a_server_is_still_shared``)."""
    import multiprocessing
    import urllib.request

    import psycopg

    store = make_store()
    context = multiprocessing.get_context("spawn")
    queue = context.Queue()
    first = context.Process(target=_launch_at, args=(None, queue))
    first.start()
    outcome, record = queue.get(timeout=300)
    first.join(30)
    assert outcome == "ok", record
    stop, seen = threading.Event(), []

    def hammer(k: int) -> None:
        while not stop.is_set():
            try:
                if k % 2:
                    psycopg.connect(store.admin_dsn(), connect_timeout=5).close()
                else:
                    urllib.request.urlopen(store.s3_endpoint + launch.HEALTH_PATH, timeout=5).close()
            except Exception as exc:  # noqa: BLE001 - every failure is the finding
                seen.append(repr(exc))

    threads = [threading.Thread(target=hammer, args=(k,), daemon=True) for k in range(8)]
    for thread in threads:
        thread.start()
    results, procs = [], []
    try:
        for _ in range(ROUNDS):
            barrier = context.Barrier(8)
            round_procs = [context.Process(target=_launch_at, args=(barrier, queue)) for _ in range(8)]
            procs += round_procs
            for proc in round_procs:
                proc.start()
            results += [queue.get(timeout=300) for _ in round_procs]
    finally:
        stop.set()
        for thread in threads:
            thread.join(10)
        for proc in procs:
            proc.join(30)
    assert [r for r in results if r[0] != "ok"] == []
    assert all((r[1]["pids"], r[1]["started_at"]) == (record["pids"], record["started_at"]) for r in results)
    assert seen == [], seen[:5]
    assert launch.down(store) == []


# ── catalog connections (row C1) ──────────────────────────────────────────────────────────────


@C1
def test_a_catalog_that_refuses_the_password_is_raised_at_once_never_retried(make_store):
    """PQping says OK (the server answered): a refusal, raised as itself at once, never an outage."""
    import psycopg

    from auto_research.store import catalog
    from auto_research.store.records import StoreUnreachable

    store = make_store()
    launch.start(store)
    set_settings(store_catalog_retry_s=30)
    started = time.monotonic()
    with pytest.raises(psycopg.OperationalError, match="password authentication failed") as raised:
        catalog.connect(store.admin_dsn() + " password=wrong")
    assert not isinstance(raised.value, StoreUnreachable) and time.monotonic() - started < 3


@C1
def test_a_catalog_that_stalls_for_a_moment_is_ridden_out(make_store):
    """A postmaster stopped for 2.8 s (connections accepted, no answer: a restart or a recovery) is
    waited out within ``store_catalog_retry_s``; the connection then serves. The stall outlasts one
    connection's wait (psycopg waits at least 2 s), so only a retry rides it out, and it ends while a
    ping after the timed-out attempt would be waiting (such a ping would read the resumed server as a
    refusal). The waker is another process, so nothing in this one can delay it."""
    import subprocess

    from auto_research.store import catalog

    store = make_store()
    launch.start(store)
    set_settings(store_catalog_retry_s=15, store_connect_timeout_s=0.5)
    postmaster = int((store.state_dir / "postgres" / "postmaster.pid").read_text().split()[0])
    os.kill(postmaster, signal.SIGSTOP)
    waker = subprocess.Popen(["sh", "-c", f"sleep 2.8; kill -CONT {postmaster}"])
    try:
        with catalog.connect(store.admin_dsn(), autocommit=True) as conn:
            assert conn.execute("SELECT 1").fetchone() == (1,)
    finally:
        waker.wait()
        os.kill(postmaster, signal.SIGCONT)


@C1
def test_a_stopped_catalog_is_unreachable_after_its_budget(make_store):
    import subprocess

    from auto_research.store import catalog
    from auto_research.store.records import StoreUnreachable

    store = make_store()
    launch.start(store)
    set_settings(store_catalog_retry_s=2, store_connect_timeout_s=0.5)
    subprocess.run([launch._binary("pg_ctl"), "-D", str(store.state_dir / "postgres"), "-m", "fast", "-w", "stop"],
                   check=True, capture_output=True)
    started = time.monotonic()
    with pytest.raises(StoreUnreachable):
        catalog.connect(store.admin_dsn())
    assert 2 * 0.9 <= time.monotonic() - started < 2 + 3


def test_a_postgres_that_misses_its_stop_bound_leaves_no_other_server_running(make_store, monkeypatch):
    store = make_store()
    launch.start(store)
    real = launch._stop_postgres

    def misses_bound(s):
        raise RuntimeError(f"store {s.name}: Postgres did not stop: timed out")

    monkeypatch.setattr(launch, "_stop_postgres", misses_bound)
    with pytest.raises(RuntimeError, match="Postgres did not stop"):
        launch.stop(store)
    monkeypatch.setattr(launch, "_stop_postgres", real)
    def gateways():
        return [pid for pid in launch.holders(store) if "versitygw" in Path(f"/proc/{pid}/cmdline").read_text()]

    deadline = time.monotonic() + 5
    while gateways() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert gateways() == [], "the gateway and IAM service were left running"
    assert launch.stop(store) is True and launch.holders(store) == []


def test_no_secret_reaches_a_command_line_and_postgres_holds_no_s3_key(make_store):
    store = make_store()
    launch.start(store)
    for pid in launch.holders(store):
        argv = Path(f"/proc/{pid}/cmdline").read_bytes()
        environ = Path(f"/proc/{pid}/environ").read_bytes()
        for secret in SECRETS.values():
            assert secret.encode() not in argv, (pid, argv)
        if b"versitygw" not in argv:
            assert SECRETS["T_S3_SECRET"].encode() not in environ, f"the S3 root key reached {argv[:60]!r}"
        assert b"OPENAI_API_KEY" not in environ and b"T_PG_PASSWORD" not in environ
    assert not list(store.state_dir.glob(".pw*")), "a password file was left in state_dir"


def test_each_catalog_is_a_copy_of_one_template_with_its_own_password(make_store, monkeypatch, tmp_path):
    """``initdb`` runs once, for a template outside every store that is never started; each store's
    cluster is a copy holding that store's own admin password, independent of the others; another
    Postgres version makes another template; a store made from it passes the store preflight items."""
    import subprocess

    import psycopg

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("T_PG_PASSWORD_B", "another pg secret")
    real_run, initdbs, version = subprocess.run, [], {}

    def counted(argv, *args, **kwargs):
        if Path(argv[0]).name == "initdb" and "--version" in argv and version:
            return subprocess.CompletedProcess(argv, 0, stdout=version["text"], stderr="")
        if Path(argv[0]).name == "initdb" and "--sync-only" not in argv and "--version" not in argv:
            initdbs.append(argv)
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(launch.subprocess, "run", counted)

    def other(name: str, password_var: str):
        (tmp_path / f"root_{name}").mkdir()
        return make_store(root=str(tmp_path / f"root_{name}"), state_dir=str(tmp_path / f"state_{name}"),
                          admin_env={**ADMIN, "catalog_password": password_var})

    a, b = make_store(), other("b", "T_PG_PASSWORD_B")
    launch.start(a)
    launch.start(b)
    assert len(initdbs) == 1, initdbs
    (template,) = launch.template_root().iterdir()  # no half-made folder left beside it
    assert (template / "PG_VERSION").exists() and not (template / "postmaster.pid").exists()

    with psycopg.connect(a.admin_dsn(), autocommit=True) as conn:
        conn.execute("CREATE TABLE only_in_a (x int)")
    with psycopg.connect(b.admin_dsn()) as conn:
        assert conn.execute("SELECT to_regclass('only_in_a')").fetchone() == (None,)
    for store, foreign in ((a, "another pg secret"), (b, SECRETS["T_PG_PASSWORD"])):
        with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
            psycopg.connect(store.admin_dsn(), password=foreign).close()

    version["text"] = "initdb (PostgreSQL) 99.0\n"  # a Postgres upgrade
    c = other("c", "T_PG_PASSWORD")
    launch.start(c)
    assert len(initdbs) == 2 and len(list(launch.template_root().iterdir())) == 2
    _make_healthy(c)
    checks = Preflight()
    for name, check in build_default_preflight()._checks:
        if name.startswith("store_"):
            checks.register(name, check)
    asyncio.run(checks.run_checklist())


# ── preflight ─────────────────────────────────────────────────────────────────


def _make_healthy(store) -> None:
    s3 = store.admin_client("s3")
    for bucket in store.buckets:
        s3.create_bucket(Bucket=bucket)
        s3.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})


def test_the_store_items_are_registered_in_order():
    assert _store_names() == ["store_config", "store_servers", "store_admin", "store_buckets", "store_catalog",
                              "store_integrity", "store_ci_leftovers"]


def test_the_preflight_items_pass_on_a_healthy_store(make_store):
    store = make_store()
    # The run's launch step starts a local store (ruling B); the preflight item only checks.
    assert "[store_servers] store db: not answering" in _check("store_servers")
    assert len(launch.down(store)) == 3, "store_servers started a store"
    launch.start(store)
    assert _check("store_servers") is None
    _make_healthy(store)
    checks = Preflight()
    for name, check in build_default_preflight()._checks:
        if name.startswith("store_"):
            checks.register(name, check)
    asyncio.run(checks.run_checklist())


def test_each_preflight_item_refuses_with_a_precise_message(make_store, monkeypatch, tmp_path):
    store = make_store()
    launch.start(store)
    s3 = store.admin_client("s3")
    s3.create_bucket(Bucket="ixpe")
    s3.put_bucket_versioning(Bucket="ixpe", VersioningConfiguration={"Status": "Enabled"})
    s3.create_bucket(Bucket="nicer")

    assert "[store_buckets] store db: bucket nicer versioning is never enabled; enable it" in _check("store_buckets")
    s3.put_bucket_versioning(Bucket="nicer", VersioningConfiguration={"Status": "Suspended"})
    assert "bucket nicer versioning is Suspended" in _check("store_buckets")
    s3.delete_bucket(Bucket="nicer")
    assert "bucket nicer is missing" in _check("store_buckets")

    # start installed the schema (S2's apply_schema); a catalog without it is refused.
    import psycopg

    with psycopg.connect(store.admin_dsn(), autocommit=True) as conn:
        conn.execute("DROP SCHEMA catalog CASCADE")
    assert "no catalog schema in this database" in _check("store_catalog")
    monkeypatch.setenv("T_PG_PASSWORD", "wrong")
    assert "the catalog refuses the admin role" in _check("store_catalog")
    monkeypatch.setenv("T_S3_SECRET", "wrong0123456789")
    assert "[store_admin] store db: the S3 endpoint refuses the admin key (T_S3_KEY)" in _check("store_admin")

    monkeypatch.delenv("T_S3_SECRET")
    assert "set T_S3_SECRET in .env" in _check("store_config")
    monkeypatch.setenv("T_S3_SECRET", SECRETS["T_S3_SECRET"])

    # A jail mount reaching the store's folders: the checks read the configuration file.
    mounted = make_store(extra_config={"agent_fs_readonly": [str(tmp_path)]},
                         socket_dir=str(store.socket_dir), ports=store.ports.model_dump())
    message = _check("store_config")
    assert f"root {mounted.root} meets the jail mount(s) {tmp_path}" in message
    assert "state_dir" in message and "socket_dir" not in message
    assert "not started, store_config refuses it" in _check("store_servers")

    make_store(extra_config={"agent_fs_readonly": [str(store.socket_dir)]}, socket_dir=str(store.socket_dir),
               ports=store.ports.model_dump())
    assert f"socket_dir {store.socket_dir} meets the jail mount(s)" in _check("store_config")

    make_store(root=str(tmp_path / "absent"))
    assert "[store_servers] store db: not answering" in _check("store_servers")


def test_a_remote_store_that_does_not_answer_is_refused(tmp_path, monkeypatch):
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    (tmp_path / "config").mkdir()
    port = _free_ports(1)[0]
    (tmp_path / "config" / "orchestration.yaml").write_text(yaml.safe_dump({"stores": [{
        "name": "db", "kind": "remote", "endpoint": f"http://127.0.0.1:{port}", "buckets": ["ixpe"],
        "catalog_dsn": f"host=127.0.0.1 port={port} dbname=db user=u", "admin_env": ADMIN}],
        "store_catalog_retry_s": 1, "store_connect_timeout_s": 1}))
    monkeypatch.setenv(CONFIG_DIR_ENV, str(tmp_path / "config"))
    store_config.reset()
    try:
        assert f"the S3 endpoint http://127.0.0.1:{port} does not answer" in _check("store_servers")
        assert "the catalog does not answer" in _check("store_catalog")
    finally:
        store_config.reset()


def test_a_configuration_without_the_default_store_is_refused_never_silently_storeless(make_store, tmp_path):
    """S9 follow-up (ruling 6): units' keys and the lead's catalog query bind to the default store
    (``DEFAULT_STORE``), so a ``stores:`` block naming none is refused by ``store_config`` with the
    names it declares, and a run that bound it anyway issues no unit a key silently."""
    from auto_research.graph import runtime
    from auto_research.store.keys import RunKeys
    from auto_research.units.wiring import issue_unit_keys
    from auto_research.units.definitions import DefinitionError, definition_of

    # The lead's definition names the toolkit its coding pipeline authors into, which resolves against
    # the toolkit contract: a configuration declares one (the launch refuses one without it).
    make_store({"toolkits": [{"name": "research_toolkit", "root": str(tmp_path / "toolkit"),
                              "template_package": "x_utils", "authoring_branch": "ai", "default_env": "analysis"}]})
    lead = coordinator_definition()  # names the default store (reach.stores), loaded before the rename
    path = tmp_path / "config" / "orchestration.yaml"
    config = yaml.safe_load(path.read_text())
    config["stores"][0]["name"] = "other"
    path.write_text(yaml.safe_dump(config))
    store_config.reset()
    assert "no store is named 'db', the default store" in _check("store_config")
    assert "(declared: other)" in _check("store_config")
    runtime.bind_run_stores(config, "run-nodefault")
    try:
        with pytest.raises(RuntimeError, match="include no store 'db', which analyst_lead's definition"):
            asyncio.run(issue_unit_keys(RunKeys("run-nodefault"), {"analyst_lead": lead}, None,
                                        stores=runtime.bound_stores()))
        # The launch refuses the same configuration earlier, at the definitions (unit_definitions).
        with pytest.raises(DefinitionError, match=r"reach\.stores: unknown name 'db' \(known: other\)"):
            coordinator_definition()
    finally:
        runtime.release_run_stores("run-nodefault")



def test_a_start_whose_port_another_server_took_is_refused_and_leaves_that_server_alone(make_store, tmp_path,
                                                                                       monkeypatch):
    """S7 follow-up (main's ruling D): a port chosen free and bound by another process before this
    store's server binds it answers the health check with that process's server; `start` sees its own
    server exit on the taken port, stops what it started and raises, and the other store keeps serving."""
    first = make_store()
    launch.start(first)
    (tmp_path / "root2").mkdir()
    second = make_store(root=str(tmp_path / "root2"), state_dir=str(tmp_path / "state2"),
                        ports={"s3": first.ports.s3, **dict(zip(("iam", "catalog"), _free_ports(2)))})
    checks = {"n": 0}
    real_open = launch._port_open

    def taken_after_the_check(port):  # the S3 port, checked first, looks free; another server holds it
        checks["n"] += 1
        return False if checks["n"] == 1 else real_open(port)

    monkeypatch.setattr(launch, "_port_open", taken_after_the_check)
    with pytest.raises(RuntimeError, match="the S3 gateway exited as it started"):
        launch.start(second)
    assert launch.holders(second) == [], "the refused start left a server running"
    assert launch.down(first) == [], "the refused start harmed the store that held the port"



def test_a_store_whose_ports_answer_with_another_stores_servers_is_refused(make_store, tmp_path, monkeypatch):
    """`_confirm_own`'s second guard: servers on the store's ports that refuse its root key (another
    store's, whose own key differs) fail the start, naming the ports."""
    first = make_store()
    launch.start(first)
    monkeypatch.setenv("T_OTHER_KEY", "otheradmin")
    monkeypatch.setenv("T_OTHER_SECRET", "othersecret0123456789")
    (tmp_path / "root2").mkdir()
    other = make_store(root=str(tmp_path / "root2"), state_dir=str(tmp_path / "state2"),
                       ports=first.ports.model_dump(),
                       admin_env={**ADMIN, "s3_access_key": "T_OTHER_KEY", "s3_secret_key": "T_OTHER_SECRET"})
    with pytest.raises(RuntimeError, match="did not accept its root key"):
        launch._confirm_own(other, {})
    launch._confirm_own(first, {})  # its own servers pass

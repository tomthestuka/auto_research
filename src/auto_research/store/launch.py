"""Start and stop a local store's servers: versitygw's IAM service, its S3 gateway, and Postgres.

```
state_dir/                      socket_dir/ (short, local, no jail mounts it)
  iam/        IAM users, keys     iam.sock          IAM private endpoint (gateway -> IAM)
  versions/   older versions      .s.PGSQL.<port>   Postgres
  postgres/   the catalog cluster
  logs/       access.log, iam.log, gateway.log, postgres.log
  server.lock held by every server process for its life: one server set per state_dir
  launch.lock serialises start, stop and status
  servers.json host, settings and start time of the set, written before its first server
               starts; its pids added once the set is confirmed its own
```
All three listen on 127.0.0.1 only. The servers outlive the process that started them (their own
session), so concurrent runs share them: ``start`` is idempotent, ``stop`` is explicit. Whether a
server is alive is asked of the server itself (:func:`liveness`: the health endpoints, Postgres's
PQping), never read from a process table; the processes holding ``server.lock`` (:func:`holders`)
are only what a stop signals. A second start against a state_dir whose servers run with other
settings, or on another host, is refused. A remote store has nothing to start.
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import http.client
import json
import math
import os
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, suppress
from pathlib import Path

from auto_research.env import runtime_timeouts
from auto_research.store.config import LocalStore, RemoteStore

#: The gateway's and the IAM service's health path (GET returns 200 when it serves).
HEALTH_PATH = "/health"
#: What :func:`liveness` says of a server: it answers; it accepts connections and does not answer
#: (stopped, busy, starting, shutting down); nothing listens where it should.
SERVING = "serving"
NOT_SERVING = "alive, not serving"
NOT_RUNNING = "not running"
#: How every catalog cluster is made (part of the template's key, :func:`_template`).
_INITDB_OPTIONS = ("--auth=scram-sha-256", "-E", "UTF8", "--no-locale", "--no-instructions")

_RECORD = "servers.json"
_LOCK = "server.lock"


def _binary(name: str) -> str:
    """The executable ``name`` from PATH, else beside this interpreter (the conda environment)."""
    found = shutil.which(name) or shutil.which(name, path=str(Path(sys.executable).parent))
    if not found:
        raise RuntimeError(f"{name} is not installed; install it into this conda environment (conda-forge)")
    return found


def _settings(store: LocalStore) -> dict:
    """What a running set must share with a store to be that store's: a changed admin key id or a
    changed folder, port or database means another set."""
    return {"root": str(store.root), "socket_dir": str(store.socket_dir), "ports": store.ports.model_dump(),
            "database": store.catalog.database, "admin_user": store.catalog.admin_user,
            "admin_key_id": store.admin_s3()[0]}


def _read_record(store: LocalStore) -> dict | None:
    """The set's record, or None when there is none. Any other failure to read it raises: "no record"
    stops a held set, so an unreadable one must never pass for absent (it is written atomically)."""
    path = store.state_dir / _RECORD
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"store {store.name}: its record {path} cannot be read ({exc}); a set's record is "
                           "written whole, so repair or remove the file by hand") from exc


def _write_record(store: LocalStore, record: dict) -> None:
    path = store.state_dir / _RECORD
    temporary = path.with_name(f".{_RECORD}.{os.getpid()}")
    temporary.write_text(json.dumps(record, indent=1))
    os.replace(temporary, path)


@contextmanager
def _locked(store: LocalStore):
    with open(store.state_dir / "launch.lock", "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _try_server_lock(store: LocalStore):
    """The server lock's open file, locked, or None when a server process holds it."""
    handle = open(store.state_dir / _LOCK, "a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
            return None
        raise
    return handle


def holders(store: LocalStore) -> list[int]:
    """The pids of this user's processes on this host holding the store's ``server.lock`` open: its
    server processes (each inherited the lock), whatever the record says. What a stop signals, never
    whether a server is alive (:func:`liveness`); each file descriptor is read on its own, so one closed
    mid-scan drops that descriptor, never its process."""
    target = str((store.state_dir / _LOCK).resolve())
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            fds = list((entry / "fd").iterdir())
        except OSError:  # the process exited
            continue
        for fd in fds:
            try:
                if os.readlink(fd) == target:
                    found.append(int(entry.name))
                    break
            except OSError:  # this descriptor closed mid-scan; the process's others still count
                continue
    return sorted(found)


def _postgres_pid_of(pid_file: Path) -> int | None:
    try:
        return int(pid_file.read_text().split("\n", 1)[0])
    except (OSError, ValueError):
        return None


def _postgres_pid(store: LocalStore) -> int | None:
    return _postgres_pid_of(store.state_dir / "postgres" / "postmaster.pid")


def _port_open(port: int) -> bool:
    """Whether something accepts connections on 127.0.0.1:``port``: the busy-ports refusal of a fresh
    start, never a liveness test."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _connect_s() -> float:
    return runtime_timeouts().store_connect_s


def _http_probe(port: int, timeout: float, *, any_status: bool) -> str:
    """``GET 127.0.0.1:<port>/health``, no proxy: serving on a 200, or on any HTTP status when
    ``any_status``; a refused connection is not running; anything else (accepted, then a timeout, a
    reset, a non-HTTP answer, another status) is alive, not serving."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request("GET", HEALTH_PATH)
        status = connection.getresponse().status
    except ConnectionRefusedError:
        return NOT_RUNNING
    except (OSError, http.client.HTTPException):
        return NOT_SERVING
    finally:
        connection.close()
    return SERVING if any_status or status == 200 else NOT_SERVING


def _postgres_probe(store: LocalStore, timeout: float) -> str:
    """PQping over the catalog's Unix socket, as the runtime connects (no password: PQping needs none).
    OK serving; REJECT (startup, shutdown, recovery) alive, not serving; NO_RESPONSE is not running only
    when the socket refuses a connection or is absent, else (accepted, no answer) alive, not serving;
    NO_ATTEMPT (a conninfo libpq cannot use) is our bug, raised."""
    from psycopg import pq
    from psycopg.conninfo import make_conninfo

    conninfo = make_conninfo(host=str(store.socket_dir), port=store.ports.catalog, dbname=store.catalog.database,
                             user=store.catalog.admin_user, connect_timeout=max(1, math.ceil(timeout)))
    answer = pq.PGconn.ping(conninfo.encode())
    if answer == pq.Ping.OK:
        return SERVING
    if answer == pq.Ping.REJECT:
        return NOT_SERVING
    if answer == pq.Ping.NO_ATTEMPT:
        raise ValueError(f"store {store.name}: libpq cannot use the catalog conninfo ({conninfo})")
    with socket.socket(socket.AF_UNIX) as probe:
        probe.settimeout(timeout)
        try:
            probe.connect(str(store.catalog_socket))
        except (ConnectionRefusedError, FileNotFoundError):
            return NOT_RUNNING
        except OSError:  # a full backlog or a timeout: something holds the socket
            return NOT_SERVING
    return NOT_SERVING


def _probes(store: LocalStore) -> dict:
    """Each server's own question, keyed as the record's pids: ``probe(timeout) -> outcome``."""
    return {"iam": lambda t: _http_probe(store.ports.iam, t, any_status=True),
            "gateway": lambda t: _http_probe(store.ports.s3, t, any_status=False),
            "postgres": lambda t: _postgres_probe(store, t)}


def liveness(store: LocalStore) -> dict[str, str]:
    """Each server's answer now, asked of the server itself: ``iam``, ``gateway``, ``postgres`` →
    :data:`SERVING`, :data:`NOT_SERVING` or :data:`NOT_RUNNING`. The IAM service serves when its port
    answers HTTP at all (one started without ``--health`` answers 404); the gateway with a 200 on its
    health path; Postgres when PQping says OK. Each probe is bounded by ``store_connect_timeout_s``."""
    timeout = _connect_s()
    return {name: probe(timeout) for name, probe in _probes(store).items()}


def _described(store: LocalStore, answer: dict[str, str]) -> list[str]:
    where = {"iam": f"IAM service ({store.iam_endpoint}{HEALTH_PATH})",
             "gateway": f"S3 gateway ({store.s3_endpoint}{HEALTH_PATH})",
             "postgres": f"Postgres ({store.catalog_socket})"}
    return [f"{where[name]}: {outcome}" for name, outcome in answer.items() if outcome != SERVING]


def down(store: LocalStore) -> list[str]:
    """The servers not serving now (:func:`liveness`), in the order IAM service, S3 gateway, Postgres,
    each ``"<server> (<where>): <outcome>"``."""
    return _described(store, liveness(store))


def _tail(path: Path, lines: int = 15) -> str:
    try:
        return "\n".join(path.read_text(errors="replace").splitlines()[-lines:])
    except OSError:
        return "(no log)"


def _refuses_user_xattrs(path: Path) -> OSError | None:
    """Set and remove a ``user.`` xattr on ``path`` (a folder's own inode, no file is made); the error
    when its file system refuses one. Listing proves nothing: NFS lists ``system.`` ones regardless. The
    name is this probe's own: concurrent launches probe the same folder before ``launch.lock``, and a
    shared name let one remove another's (ENODATA, read as a refusal)."""
    name = f"user.ar_probe.{os.getpid()}.{secrets.token_hex(4)}"
    try:
        os.setxattr(path, name, b"1")
        os.removexattr(path, name)
    except OSError as exc:
        return exc
    return None


def _mount_of(path: Path) -> tuple[str, str]:
    """``(file system type, super options)`` of the mount holding ``path`` (``/proc/self/mountinfo``)."""
    best, found = "", ("", "")
    resolved = str(path.resolve())
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        fields = line.split()
        point = fields[4].replace("\\040", " ")
        tail = fields[fields.index("-") + 1:]
        if (resolved == point or resolved.startswith(point.rstrip("/") + "/")) and len(point) >= len(best):
            best, found = point, (tail[0], tail[2] if len(tail) > 2 else "")
    return found


def _check_placement(store: LocalStore) -> None:
    """``root`` is a folder and ``state_dir`` (made here) another, each on a file system that takes
    user xattrs (versitygw keeps object and version metadata in them); on NFS, ``state_dir``'s locks
    reach the server (else two hosts could each run a set); ``socket_dir`` is ours alone, outside the
    temp root."""
    if not store.root.is_dir():
        raise RuntimeError(f"store {store.name}: root {store.root} is not a folder")
    if not store.state_dir.parent.is_dir():
        raise RuntimeError(f"store {store.name}: state_dir's parent {store.state_dir.parent} is not a folder")
    store.state_dir.mkdir(mode=0o700, exist_ok=True)
    for sub in ("versions", "iam", "logs"):
        (store.state_dir / sub).mkdir(mode=0o700, exist_ok=True)
    for field in ("root", "state_dir"):
        refused = _refuses_user_xattrs(getattr(store, field))
        if refused:
            raise RuntimeError(f"store {store.name}: {field} {getattr(store, field)}: its file system refuses "
                               f"user xattrs ({refused}); versitygw keeps its metadata in them, so place it on "
                               "one that takes them")
    kind, options = _mount_of(store.state_dir)
    local_locks = [o for o in options.split(",") if o in ("nolock", "local_lock=flock", "local_lock=all")]
    if kind.startswith("nfs") and local_locks:
        raise RuntimeError(f"store {store.name}: state_dir {store.state_dir} is on NFS mounted with "
                           f"{local_locks[0]}: its server lock stays on this host, so another host could start "
                           "a second set; mount it with local_lock=none or place state_dir elsewhere")
    temp_roots = {Path("/tmp").resolve(), Path(tempfile.gettempdir()).resolve()}
    if any(store.socket_dir.resolve().is_relative_to(t) for t in temp_roots):
        raise RuntimeError(f"store {store.name}: socket_dir {store.socket_dir} lies in the temp root, which a "
                           "jail may bind; choose a short folder on local disk outside it")
    store.socket_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = store.socket_dir.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError(f"store {store.name}: socket_dir {store.socket_dir} must be yours alone (mode 0700); "
                           f"it is uid {info.st_uid}, mode {oct(info.st_mode & 0o777)}")


def _env(store: LocalStore, *, root_key: bool) -> dict[str, str]:
    """A server's environment: PATH, HOME and a C locale, plus the root key for versitygw only;
    nothing else of this process's (its API keys stay here)."""
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "/"), "LC_ALL": "C"}
    if root_key:
        key, secret = store.admin_s3()
        env.update(ROOT_ACCESS_KEY_ID=key, ROOT_SECRET_ACCESS_KEY=secret)
    return env


def _spawn(argv: list[str], log: Path, env: dict, lock) -> subprocess.Popen:
    with open(log, "ab") as out:
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env,
                                start_new_session=True, pass_fds=(lock.fileno(),), cwd="/")


def _wait(store: LocalStore, what: str, ok, proc: subprocess.Popen | None, log: Path) -> None:
    ready_s = runtime_timeouts().store_ready_s
    deadline = time.monotonic() + ready_s
    while not ok():
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"store {store.name}: the {what} exited ({proc.returncode}); {log}:\n{_tail(log)}")
        if time.monotonic() > deadline:
            raise RuntimeError(f"store {store.name}: the {what} did not answer within {ready_s:g} s; "
                               f"{log}:\n{_tail(log)}")
        time.sleep(0.05)


def _pg_ctl_wait(seconds: float) -> str:
    """pg_ctl's ``-t``, in whole seconds."""
    return str(max(1, math.ceil(seconds)))


def template_root() -> Path:
    """Where the catalog cluster templates live: the user's cache (``$XDG_CACHE_HOME``, else
    ``~/.cache``), outside every store and every folder a jail binds."""
    return Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache").expanduser() / "auto_research" / "pg-template"


def _template(store: LocalStore, env: dict) -> Path:
    """A catalog cluster made by ``initdb`` once and never started: the copy source of every new
    store's cluster. Its folder is named by a hash of ``initdb --version``, the initdb binary, the
    options and the admin user, so a Postgres version change makes a new one (an old one stays until
    removed by hand). Its bootstrap password is random and discarded at once; each copy gets its own
    (:func:`_new_cluster`). Made in a hidden folder and renamed whole, so a template that exists is
    complete, and concurrent first starts each keep the one that landed."""
    initdb = _binary("initdb")
    version = subprocess.run([initdb, "--version"], env=env, capture_output=True, text=True, check=True).stdout
    key = hashlib.sha256(json.dumps([version.strip(), os.path.realpath(initdb), _INITDB_OPTIONS,
                                     store.catalog.admin_user]).encode()).hexdigest()[:16]
    parent = template_root()
    made = parent / key
    if (made / "PG_VERSION").exists():
        return made
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = parent.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError(f"store {store.name}: the catalog template folder {parent} must be yours alone "
                           f"(mode 0700); it is uid {info.st_uid}, mode {oct(info.st_mode & 0o777)}")
    work = Path(tempfile.mkdtemp(prefix=".new-", dir=parent))
    try:
        done = subprocess.run([initdb, "-D", str(work / "data"), "-U", store.catalog.admin_user,
                               "--pwfile=/dev/stdin", *_INITDB_OPTIONS], env=env, capture_output=True, text=True,
                              input=secrets.token_urlsafe(24) + "\n")
        if done.returncode:
            raise RuntimeError(f"store {store.name}: initdb of the catalog template failed: "
                               f"{done.stderr.strip()[-800:]}")
        try:
            os.rename(work / "data", made)
        except OSError:
            if not (made / "PG_VERSION").exists():  # not a concurrent start that landed first
                raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return made


def _new_cluster(store: LocalStore, data: Path, env: dict) -> None:
    """``data``, a copy of the template (:func:`_template`) with the store's own admin password: set
    in single-user mode (as initdb sets it), the statement on stdin, never on a command line or in a
    file; synced to disk, then renamed into place, so ``PG_VERSION`` marks a whole cluster."""
    from psycopg import sql

    password = store.admin_env.values()["catalog_password"]
    if "\n" in password or "\r" in password:
        raise RuntimeError(f"store {store.name}: the catalog password holds a line break; choose one line")
    work = data.with_name(".postgres-new")
    shutil.rmtree(work, ignore_errors=True)  # a copy a crash left half made
    shutil.copytree(_template(store, env), work, symlinks=True)
    statement = sql.SQL("ALTER ROLE {} PASSWORD {};\n").format(sql.Identifier(store.catalog.admin_user),
                                                               sql.Literal(password)).as_string(None)
    # exit_on_error: a refused statement ends the backend with a non-zero code (else it exits 0).
    done = subprocess.run([_binary("postgres"), "--single", "-c", "exit_on_error=on", "-D", str(work), "postgres"],
                          env=env,
                          capture_output=True, text=True, input=statement)
    if done.returncode:
        shutil.rmtree(work, ignore_errors=True)
        detail = done.stderr
        for secret in (sql.Literal(password).as_string(None), password):
            detail = detail.replace(secret, "…")
        raise RuntimeError(f"store {store.name}: setting the catalog password failed: {detail.strip()[-800:]}")
    done = subprocess.run([_binary("initdb"), "--sync-only", "--sync-method=syncfs", "-D", str(work)], env=env,
                          capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(f"store {store.name}: syncing {work} failed: {done.stderr.strip()[-800:]}")
    os.rename(work, data)
    fd = os.open(data.parent, os.O_RDONLY)
    try:
        os.fsync(fd)  # the rename itself
    finally:
        os.close(fd)


def _start_postgres(store: LocalStore, lock) -> None:
    data = store.state_dir / "postgres"
    log = store.state_dir / "logs" / "postgres.log"
    env = _env(store, root_key=False)
    if not (data / "PG_VERSION").exists():
        _new_cluster(store, data, env)
    _set_aside_stale_pid_file(store, data, log)
    options = f"-p {store.ports.catalog} -h 127.0.0.1 -k {shlex.quote(str(store.socket_dir))}"
    with open(log, "ab") as out:
        done = subprocess.run([_binary("pg_ctl"), "-D", str(data), "-l", str(log), "-w", "-t",
                               _pg_ctl_wait(runtime_timeouts().store_ready_s), "-o", options, "start"], env=env, stdout=out,
                              stderr=subprocess.STDOUT, start_new_session=True, pass_fds=(lock.fileno(),))
    if done.returncode:
        raise RuntimeError(f"store {store.name}: Postgres did not start (pg_ctl {done.returncode}); "
                           f"{log}:\n{_tail(log)}")
    _create_database(store)
    _apply_schema(store)


def _create_database(store: LocalStore) -> None:
    from psycopg import sql

    from auto_research.store import catalog

    with catalog.connect(store.admin_dsn(dbname="postgres"), autocommit=True) as conn:
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (store.catalog.database,)).fetchone():
            return
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(store.catalog.database)))


def _apply_schema(store: LocalStore, install: bool = True) -> None:
    """Install the catalog schema, upgrade an older one, or confirm it is at this code's version
    (``catalog.apply_schema``, idempotent, one transaction), as the admin superuser; ``install=False``
    (a set that already serves) never installs a missing catalog, which the readiness check reports.
    Run on a thread of its own: ``start`` may be called from inside an event loop (the preflight's)."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    from auto_research.store.catalog import apply_schema

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, apply_schema(store.admin_dsn(), install=install)).result()


def _set_aside_stale_pid_file(store: LocalStore, data: Path, log: Path) -> None:
    """A ``postmaster.pid`` left by a Postgres that is not running (:func:`liveness`: its socket refuses
    or is absent; an unclean host shutdown leaves one) is renamed aside to
    ``postmaster.pid.stale-<UTC stamp>``, never deleted, with a line in the Postgres log naming its pid:
    Postgres refuses to start over a pid file whose pid is alive, which after a reboot can be any
    process of this user's."""
    pid_file = data / "postmaster.pid"
    if not pid_file.exists() or _postgres_probe(store, _connect_s()) != NOT_RUNNING:
        return
    aside = pid_file.with_name(f"postmaster.pid.stale-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}")
    os.rename(pid_file, aside)
    with open(log, "a") as out:
        out.write(f"auto_research launch: {pid_file} named pid {_postgres_pid_of(aside)} while Postgres was not "
                  f"running (its socket {store.catalog_socket} refused); renamed to {aside.name}\n")


def _stop_postgres(store: LocalStore) -> None:
    """``pg_ctl stop`` whenever ``postmaster.pid`` exists and Postgres is alive by its own answer
    (:func:`liveness`: PQping OK or REJECT, or NO_RESPONSE while its socket accepts). The pid file of a
    Postgres not running is stale, and its pid is never signalled (pg_ctl signals whatever pid the file
    names). A refused stop that ``pg_ctl status`` reads as no server running (exit 3) is stopped."""
    data = store.state_dir / "postgres"
    if not (data / "postmaster.pid").exists() or _postgres_probe(store, _connect_s()) == NOT_RUNNING:
        return
    pg_ctl = _binary("pg_ctl")
    done = subprocess.run([pg_ctl, "-D", str(data), "-m", "fast", "-w", "-t",
                           _pg_ctl_wait(runtime_timeouts().store_stop_s), "stop"],
                          capture_output=True, text=True)
    if done.returncode and subprocess.run([pg_ctl, "-D", str(data), "status"], capture_output=True).returncode != 3:
        raise RuntimeError(f"store {store.name}: Postgres did not stop: {done.stderr.strip()[-500:]}")


def _released(store: LocalStore) -> bool:
    """Whether no process holds ``server.lock`` now (taken and let go at once)."""
    lock = _try_server_lock(store)
    if lock is None:
        return False
    lock.close()
    return True


def _stop_holders(store: LocalStore) -> None:
    """Stop every server process of the store on this host: Postgres through pg_ctl, the rest by
    SIGTERM; return once they are gone and ``server.lock`` is free; raise when one outlives
    ``store_stop_timeout_s``. The lock is waited for itself: an exiting process leaves ``/proc/<pid>/fd``
    (what :func:`holders` reads) before the kernel releases its lock, a window that widens under load."""
    postgres_failure: RuntimeError | None = None
    try:
        _stop_postgres(store)
    except RuntimeError as exc:  # the other servers still stop; the failure is raised after
        postgres_failure = exc
    pids = holders(store)
    for pid in pids:
        with suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)
    if postgres_failure is not None:
        raise postgres_failure
    deadline = time.monotonic() + runtime_timeouts().store_stop_s
    while set(pids) & set(holders(store)) or not _released(store):
        if time.monotonic() > deadline:
            remaining = sorted(set(pids) & set(holders(store)))
            raise RuntimeError(f"store {store.name}: server pid(s) {remaining} did not exit on SIGTERM" if remaining
                               else f"store {store.name}: {store.state_dir / _LOCK} stayed held after its server "
                                    f"pid(s) {pids} exited")
        time.sleep(0.05)
    store.iam_socket.unlink(missing_ok=True)
    (store.state_dir / _RECORD).unlink(missing_ok=True)


def _running(store: LocalStore) -> dict | None:
    """The held set's record once every server serves (asked of each, :func:`liveness`, for up to
    ``store_ready_timeout_s``). Raises for a set of another host or other settings, read from the
    record, and for one whose servers are alive and do not serve at the deadline (left untouched).
    Stops the set and returns None when it has no complete record (a start that died before finishing)
    or a server is not running at the deadline (the set lost it)."""
    record = _read_record(store)
    if record is not None and record.get("host") != socket.gethostname():
        raise RuntimeError(f"store {store.name}: {store.state_dir} is in use by servers on host "
                           f"{record.get('host', 'unknown')} (pids {record.get('pids') or '?'}); stop them there "
                           "before starting here")
    if record is not None and record.get("settings") != _settings(store):
        raise RuntimeError(f"store {store.name}: {store.state_dir} is in use by servers started with other "
                           f"settings ({record.get('settings')}); stop them (launch.stop) before starting with "
                           "these")
    if record is None or not record.get("pids"):
        _stop_holders(store)
        return None
    deadline = time.monotonic() + runtime_timeouts().store_ready_s
    while True:
        answer = liveness(store)
        if all(outcome == SERVING for outcome in answer.values()):
            return record
        if time.monotonic() > deadline:
            break
        time.sleep(0.2)
    if NOT_RUNNING in answer.values():
        _stop_holders(store)
        return None
    raise RuntimeError(f"store {store.name}: its servers run but do not serve: "
                       f"{', '.join(_described(store, answer))}; see {store.state_dir / 'logs'}")


def _confirm_own(store: LocalStore, servers: dict[str, subprocess.Popen]) -> None:
    """Raise unless the servers answering on the store's ports are the ones just started: a port free
    when chosen can be bound by another process first (seen under concurrent starts), whose server then
    answers the health check; it refuses this store's root key."""
    for what, proc in servers.items():
        if proc.poll() is not None:
            raise RuntimeError(f"store {store.name}: the {what} exited as it started ({proc.returncode}); its "
                               "port may have been taken")
    try:
        store.admin_client("s3").list_buckets()
        store.admin_client("iam").list_users()
    except Exception as exc:  # noqa: BLE001 - another server on the port, or none
        raise RuntimeError(f"store {store.name}: the servers on its ports {store.ports.s3}/{store.ports.iam} did not "
                           f"accept its root key or did not answer ({type(exc).__name__}: {exc}); another server "
                           "may hold a port: choose free ports in stores[].ports") from exc


def _start_local(store: LocalStore) -> dict:
    _check_placement(store)
    logs = store.state_dir / "logs"
    with _locked(store):
        lock = _try_server_lock(store)
        if lock is None:
            record = _running(store)
            if record is not None:
                _apply_schema(store, install=False)  # a running catalog at an older version is upgraded
                return record
            lock = _try_server_lock(store)
            if lock is None:
                raise RuntimeError(f"store {store.name}: a process still holds {store.state_dir / _LOCK} "
                                   f"after its servers stopped (pids {holders(store)})")
        with lock:
            busy = [f"{name} {port}" for name, port in store.ports.model_dump().items() if _port_open(port)]
            if busy:
                raise RuntimeError(f"store {store.name}: 127.0.0.1 port(s) {', '.join(busy)} already answer; "
                                   "another server holds them, so choose free ports in stores[].ports")
            env = _env(store, root_key=True)
            probes = _probes(store)
            record = {"host": socket.gethostname(), "settings": _settings(store), "started_at": time.time(),
                      "pids": {}}
            started: list[subprocess.Popen] = []
            try:
                _write_record(store, record)  # before any server: a start that dies is read from it
                store.iam_socket.unlink(missing_ok=True)
                iam = _spawn([_binary("versitygw"), "--port", f"127.0.0.1:{store.ports.iam}", "--health",
                              HEALTH_PATH, "iam", "--quiet", "--dir", str(store.state_dir / "iam"),
                              "--private-ports", str(store.iam_socket), "--private-socket-perm", "0600"],
                             logs / "iam.log", env, lock)
                started.append(iam)
                _wait(store, "IAM service",
                      lambda: store.iam_socket.exists() and probes["iam"](_connect_s()) == SERVING,
                      iam, logs / "iam.log")
                gateway = _spawn([_binary("versitygw"), "--port", f"127.0.0.1:{store.ports.s3}", "--quiet",
                                  "--health", HEALTH_PATH, "--access-log", str(store.access_log),
                                  "--iam-standalone-endpoint", str(store.iam_socket),
                                  "--iam-standalone-policy-cache-ttl", "0", "posix",
                                  "--versioning-dir", str(store.state_dir / "versions"), str(store.root)],
                                 logs / "gateway.log", env, lock)
                started.append(gateway)
                _wait(store, "S3 gateway", lambda: probes["gateway"](_connect_s()) == SERVING, gateway,
                      logs / "gateway.log")
                _start_postgres(store, lock)
                _confirm_own(store, {"IAM service": iam, "S3 gateway": gateway})
                record["pids"] = {"iam": iam.pid, "gateway": gateway.pid, "postgres": _postgres_pid(store)}
                _write_record(store, record)  # completed inside the try: a failed write is a failed start
            except BaseException:
                with suppress(Exception):
                    _stop_postgres(store)
                for proc in started:
                    proc.terminate()
                for proc in started:
                    try:
                        proc.wait(timeout=runtime_timeouts().store_stop_s)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                lock.close()  # ours: whether another process still holds it is the question below
                if _released(store):
                    (store.state_dir / _RECORD).unlink(missing_ok=True)  # a failed start leaves no record
                # else a server outlived the cleanup: its record (no pids) stays, so status and stop see the
                # set, and the next start stops it as a start that died (Q-L1-2)
                raise
            return record


def start(store: LocalStore | RemoteStore) -> dict | None:
    """Start a local store's servers, or return the running set's record when every server serves
    (:func:`liveness`; idempotent; a server alive and not serving is waited for
    ``store_ready_timeout_s``, then refused, never restarted). Decided under ``launch.lock``: a set left
    by a start that died (no complete record), or with a server not running at the deadline, is stopped
    and started afresh. Refuses a state_dir whose servers run on another host or with other settings
    (read from the record), and ports something else answers on. A remote store: nothing to start
    (None)."""
    if isinstance(store, RemoteStore):
        return None
    return _start_local(store)


def stop(store: LocalStore | RemoteStore) -> bool:
    """Stop a local store's servers on this host; whether any was running here. Refuses a set that
    runs on another host."""
    if isinstance(store, RemoteStore) or not store.state_dir.is_dir():
        return False
    with _locked(store):
        lock = _try_server_lock(store)
        if lock is not None:
            lock.close()
            (store.state_dir / _RECORD).unlink(missing_ok=True)
            return False
        record = _read_record(store)
        if record is not None and record.get("host") != socket.gethostname():
            raise RuntimeError(f"store {store.name}: its servers run on host {record.get('host', 'unknown')}; "
                               "stop them there")
        _stop_holders(store)
        return True


def status(store: LocalStore | RemoteStore) -> dict | None:
    """The running set's record while a server process holds the state_dir, else None."""
    if isinstance(store, RemoteStore) or not (store.state_dir / _LOCK).exists():
        return None
    with _locked(store):
        lock = _try_server_lock(store)
        if lock is not None:
            lock.close()
            return None
        return _read_record(store)

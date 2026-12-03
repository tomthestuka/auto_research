"""Store liveness and store failures on the wheels, quick tier: no store server runs here. What stands
in for a server is its network only: a stub HTTP endpoint on 127.0.0.1 (answering a fixed status,
counting requests), a socket that listens and never answers, or a port nothing listens on. One test per
kept behaviour and per wheel signal, each through a production entry point: ``store.launch.serving``,
``down`` and ``holders``, the store's S3 clients and ``records.unanswered``, the CI store's call socket,
``store.catalog.connect``/``aconnect``, ``catalog_query``, ``store.keys.Credentials.env``. The real
servers' tests are in ``test_store_servers.py``."""

from __future__ import annotations

import ast
import asyncio
import fcntl
import http.server
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
import yaml

from auto_research.config_paths import CONFIG_DIR_ENV
from auto_research.store import config as store_config

SECRETS = {"T_S3_KEY": "testadmin", "T_S3_SECRET": "testsecret0123456789", "T_PG_PASSWORD": "pg secret"}
ADMIN = {"s3_access_key": "T_S3_KEY", "s3_secret_key": "T_S3_SECRET", "catalog_password": "T_PG_PASSWORD"}



from tests.ports import free_ports  # noqa: E402 — collision-free across xdist workers


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """``settings(**keys)``: an ``orchestration.yaml`` this process reads (``AUTO_RESEARCH_CONFIG_DIR``)
    holding ``keys`` (the store-liveness settings, read at each use); the admin secrets in the
    environment, the project's ``.env`` never loaded."""
    monkeypatch.setattr("auto_research.env._ENV_FILE", tmp_path / "absent.env")
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
    store_config.reset()

    def write(**keys):
        (config / "orchestration.yaml").write_text(yaml.safe_dump(keys))

    write()
    yield write
    store_config.reset()


def _local_store(tmp_path, ports=None):
    """A local store on ``ports`` (fresh ones by default) that is never started: its servers' places are
    what a test puts there."""
    s3, iam, catalog = ports or free_ports(3)
    sockets = Path(tempfile.mkdtemp(prefix="arl-", dir="/dev/shm"))
    (tmp_path / "root").mkdir(exist_ok=True)
    return store_config.LocalStore.model_validate({
        "name": "db", "kind": "local", "root": str(tmp_path / "root"), "state_dir": str(tmp_path / "state"),
        "socket_dir": str(sockets), "ports": {"s3": s3, "iam": iam, "catalog": catalog},
        "buckets": ["data"], "admin_env": ADMIN})


def _remote_store(s3_port: int, catalog_port: int | None = None):
    """A remote store whose S3 endpoint is 127.0.0.1:``s3_port`` and catalog 127.0.0.1:``catalog_port``."""
    return store_config.RemoteStore.model_validate({
        "name": "db", "kind": "remote", "endpoint": f"http://127.0.0.1:{s3_port}", "buckets": ["data"],
        "catalog_dsn": f"host=127.0.0.1 port={catalog_port or free_ports(1)[0]} dbname=db user=u",
        "admin_env": ADMIN})


class _Stub:
    """An HTTP server on 127.0.0.1 standing in for an S3 or IAM server's network: every request is
    answered ``status`` with an S3 error body naming ``code``; ``requests`` counts them."""

    def __init__(self, status: int, code: str = "", port: int | None = None):
        stub = self
        self.status, self.code, self.requests = status, code, 0

        class Handler(http.server.BaseHTTPRequestHandler):
            def _answer(self):
                stub.requests += 1
                body = (f"<?xml version='1.0' encoding='UTF-8'?><Error><Code>{stub.code}</Code>"
                        f"<Message>stub</Message></Error>").encode() if stub.code else b""
                self.send_response(stub.status)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(body) if self.command != "HEAD" else 0))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            do_GET = do_HEAD = do_PUT = do_POST = do_DELETE = _answer

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", port or 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def stub():
    made = []

    def make(status: int, code: str = "", port: int | None = None) -> _Stub:
        made.append(_Stub(status, code, port))
        return made[-1]

    yield make
    for s in made:
        s.close()


@pytest.fixture
def silent():
    """``silent(port=None, path=None) -> socket``: a listener (TCP on 127.0.0.1:``port``, or a Unix
    socket at ``path``) whose connections the kernel accepts and nobody answers: a stopped server."""
    made = []

    def make(port: int | None = None, path: Path | None = None) -> socket.socket:
        if path is not None:
            sock = socket.socket(socket.AF_UNIX)
            sock.bind(str(path))
        else:
            sock = socket.socket()
            sock.bind(("127.0.0.1", port))
        sock.listen(16)
        made.append(sock)
        return sock

    yield make
    for sock in made:
        sock.close()


# ── row L1: liveness asked of each server ───────────────────────────────────────────────────────


def test_the_iam_service_serves_on_any_http_answer_and_the_gateway_only_on_a_200(settings, tmp_path, stub):
    """Ruling Q3 (a): the IAM service serves when its port answers HTTP at all (one started without
    ``--health`` answers 404); the gateway only with a 200 on its health path; nothing listening serves
    nothing. ``down`` names the servers not serving, in order."""
    from auto_research.store import launch

    settings(store_connect_timeout_s=0.5)
    s3, iam, catalog = free_ports(3)
    store = _local_store(tmp_path, (s3, iam, catalog))
    assert launch.serving(store) == {"iam": False, "gateway": False, "postgres": False}
    assert [d.split(" (")[0] for d in launch.down(store)] == ["IAM service", "S3 gateway", "Postgres"]
    stub(404, port=iam)
    gateway = stub(503, "SlowDown", port=s3)
    assert launch.serving(store) == {"iam": True, "gateway": False, "postgres": False}
    assert gateway.requests >= 1
    gateway.status = 200
    assert launch.serving(store)["gateway"] is True
    assert [d.split(" (")[0] for d in launch.down(store)] == ["Postgres"]



def test_the_holder_scan_keeps_a_process_whose_other_file_vanishes_mid_scan(settings, tmp_path, monkeypatch):
    """Ruling Q1 (a): the ``server.lock`` holder scan (used only to stop a set) reads each file
    descriptor on its own, so one closed between the listing and its read drops that descriptor, never
    the whole process. The kernel's race is the fake: the first descriptor read of the holder raises."""
    from auto_research.store import launch

    store = _local_store(tmp_path)
    store.state_dir.mkdir()
    lock = open(store.state_dir / "server.lock", "a+")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    twin = os.dup(lock.fileno())  # the holder holds the lock on two descriptors
    proc = subprocess.Popen(["sleep", "60"], pass_fds=(lock.fileno(), twin))
    os.close(twin)
    lock.close()
    try:
        real, raised = os.readlink, []

        def vanishing(path, *args, **kwargs):
            if str(path).startswith(f"/proc/{proc.pid}/fd/") and not raised:
                raised.append(path)
                raise FileNotFoundError(2, "No such file or directory", str(path))
            return real(path, *args, **kwargs)

        monkeypatch.setattr(os, "readlink", vanishing)
        assert proc.pid in launch.holders(store) and raised
    finally:
        proc.kill()
        proc.wait()


# ── row S1: S3 on botocore's standard mode; botocore's transport errors are no answer ─────────────


@pytest.fixture
def s3_settings(settings):
    """Two attempts in all (not botocore's default 3), so a count of 2 shows the setting is read."""
    settings(store_s3_attempts=2, store_connect_timeout_s=1, store_catalog_retry_s=0.5)


@pytest.fixture
def pinned_env(monkeypatch):
    """A host whose AWS configuration asks for other retries: explicit client configuration outranks it."""
    monkeypatch.setenv("AWS_RETRY_MODE", "legacy")
    monkeypatch.setenv("AWS_MAX_ATTEMPTS", "9")
    monkeypatch.setenv("AWS_CONFIG_FILE", "/nonexistent")


@pytest.mark.parametrize("half", ["s3", "failing", "catalog", "refused"])
def test_a_ci_store_marks_a_watched_call_its_store_did_not_answer(s3_settings, pinned_env, stub, half):
    """Row G1 (main's ruling 2026-12-03, S1 review F2): the throwaway store records a watched call
    whose opening read it did not answer (``StoreUnreachable``: no gateway, a gateway failing with a 5xx
    (review F1), or no catalog) as ``"unreachable": true``, so the gate can say the fault lies outside
    the change; a store that answered with a refusal (403, ``StoreRecordError``) is not marked."""
    import json

    from auto_research.store.ci import CIStore
    from auto_research.store.records import Area, StoreRecords

    store = _remote_store(free_ports(1)[0] if half == "s3" else stub(*{
        "failing": (503, "SlowDown"), "catalog": (200,), "refused": (403, "AccessDenied")}[half]).port)
    ci = CIStore(store)
    ci.records = StoreRecords(agent="ci_producer", run="ci-1", stores=[store], writable=[Area("db", "data")])
    path = Path(tempfile.mkdtemp(prefix="arl-", dir="/dev/shm")) / "calls.sock"

    async def watched_call() -> dict:
        listener = await asyncio.start_unix_server(ci._on_call, path=str(path))
        try:
            reader, writer = await asyncio.open_unix_connection(str(path))
            writer.write(b'{"call": "c1", "tool": "t.p.f"}\n')
            await writer.drain()
            answer = json.loads(await asyncio.wait_for(reader.readline(), 30) or b"{}")
            writer.close()
            return answer
        finally:
            listener.close()

    answer = asyncio.run(watched_call())
    assert answer.get("ok") is False and len(ci.calls) == 1, (answer, ci.calls)
    assert ci.calls[0].get("unreachable", False) is (half != "refused"), ci.calls
    assert ci.calls[0]["error"] == answer["error"]


READER = "research_toolkit.tk.read"
#: A record without its version (pinned before the call) and one naming it (checked before the call).
PINNED, NAMED = ({"store": "db", "bucket": "data", "key": "k/s/a.dat"},
                 {"store": "db", "bucket": "data", "key": "k/s/a.dat", "version_id": "v1"})


@pytest.fixture
def reader(tmp_path, monkeypatch):
    """``reader(store) -> (sandbox, provider)``: a unit's toolkit tools as the run path builds them
    (``SandboxToolProvider``), one tool reading a store ``record``, its pins and named versions read
    through the runtime's ``StoreRecords`` of ``store`` (its catalog half, ``retired``, holding no
    retirement: a Postgres this tier lacks); the tool itself is the fake (no toolkit runs)."""
    from auto_research.agents.react import SandboxToolProvider
    from auto_research.provenance import ReceiptStore
    from auto_research.store.records import StoreRecords
    from tests.doubles import FakeRegistry, FakeSandbox
    from tests.fixtures.reach import close_openers, opener_for
    from tests.fixtures.toolkit import RECORDED_COMMIT

    monkeypatch.setattr(StoreRecords, "retired", lambda self, *args, **kw: None)

    def make(store):
        view = StoreRecords(agent="analyst_worker_0", run="run-1", stores=[store])
        registry = FakeRegistry(known={READER}, mcp=set(),
                                schema={"properties": {"obs": {"kind": "record"}}, "required": ["obs"]})
        sandbox = FakeSandbox(commit=RECORDED_COMMIT)
        return sandbox, SandboxToolProvider(
            registry, sandbox, cwd=tmp_path / "analyst_worker_0", receipts=ReceiptStore(tmp_path / "receipts"),
            receipt_source="analyst_worker_0", record_versions=view.current_version, store_records=view,
            opener=opener_for(tmp_path))

    yield make
    close_openers()


@pytest.mark.parametrize("record", [PINNED, NAMED], ids=["pin", "named"])
def test_a_store_that_does_not_answer_a_record_read_before_a_call_is_a_run_incident(
        s3_settings, pinned_env, reader, record):
    """Main's ruling 2026-12-03 (D8): the reads before the call's bracket (a record's current version,
    a named version's existence) on a store nothing listens on are the store's outage once the client's
    attempts are spent, a run incident, and the call does not run (review F3)."""
    from auto_research.store.records import StoreUnreachable

    sandbox, tools = reader(_remote_store(free_ports(1)[0]))
    with pytest.raises(StoreUnreachable, match="did not (name|confirm) the records"):
        asyncio.run(tools.execute(READER, {"obs": record}))
    assert sandbox.tool_calls == []


def _admin(store):
    return store.admin_client("s3")


def _reconciler(store):
    from auto_research.store.reconcile import _client

    return _client(store)


def _ingest(store):
    from auto_research.store.ingest import client

    return client(store)


@pytest.mark.parametrize("make,attempts", [
    pytest.param(_admin, 2, id="admin"),
    pytest.param(_reconciler, 2, id="reconciler"),
    pytest.param(_ingest, 1, id="ingest"),  # one attempt by design: a retried completion loses its version id
])
def test_every_store_s3_client_names_its_retries_so_the_hosts_aws_configuration_cannot_change_them(
        s3_settings, pinned_env, stub, make, attempts):
    from botocore.exceptions import ClientError

    server = stub(503, "SlowDown")
    with pytest.raises(ClientError):
        make(_remote_store(server.port)).head_object(Bucket="data", Key="k")
    assert server.requests == attempts
    config = make(_remote_store(server.port)).meta.config
    assert config.retries.get("mode") == "standard"
    assert config.connect_timeout == 1  # store_connect_timeout_s, read at the client's construction


def _client_error(status: int, code: str):
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": code, "Message": "m"}, "ResponseMetadata": {"HTTPStatusCode": status}},
                       "HeadObject")


def _transport(name: str):
    from botocore import exceptions

    if name == "endpoint":
        return exceptions.EndpointConnectionError(endpoint_url="http://127.0.0.1:1")
    if name == "read_timeout":
        return exceptions.ReadTimeoutError(endpoint_url="http://127.0.0.1:1")
    if name == "streaming":
        return exceptions.ResponseStreamingError(error=OSError("reset"))
    if name == "connection_closed":
        return exceptions.ConnectionClosedError(endpoint_url="http://127.0.0.1:1")
    if name == "checksum":
        return exceptions.FlexibleChecksumError(error_msg="mismatch")
    raise AssertionError(name)


@pytest.mark.parametrize("exc,unanswered", [
    ("endpoint", True), ("read_timeout", True), ("connection_closed", True), ("streaming", True),
    ((503, "SlowDown"), True), ((500, "InternalError"), True), ((403, "AccessDenied"), False),
    ((404, "NoSuchKey"), False), ("checksum", False), ("value", False),
], ids=lambda v: v if isinstance(v, str) else (f"{v[0]}-{v[1]}" if isinstance(v, tuple) else str(v)))
def test_the_store_did_not_answer_when_its_transport_failed_or_it_answered_a_5xx(exc, unanswered):
    """User ruling 2026-12-03 (the wheels' own signals) and main's ruling on review F1 (HTTP draws the
    line): botocore's ``ConnectionError`` and ``HTTPClientError`` (refused, timed out, closed, a stream
    cut) are no answer; a ``ClientError`` with a 5xx status, once the attempts are spent, is the store
    failing; a 4xx is its answer; anything else (a checksum mismatch, our own error) is no outage."""
    from auto_research.store.records import unanswered as classify

    error = (_client_error(*exc) if isinstance(exc, tuple)
             else ValueError("ours") if exc == "value" else _transport(exc))
    assert classify(error) is unanswered


# ── row C1: catalog connections through one store function ─────────────────────────────────────


#: A Postgres that runs and admits no one yet (startup, shutdown, crash recovery): every connection's
#: startup packet is answered with SQLSTATE 57P03, which PQping reads as REJECT; an SSL or GSS request
#: first is declined. Run as its own process: psycopg's C libpq holds the GIL through a ping.
_STARTING_UP = r"""
import socket, struct, sys, threading
fields = b"SFATAL\0VFATAL\0C57P03\0Mthe database system is starting up\0\0"
reply = b"E" + struct.pack("!i", 4 + len(fields)) + fields

def serve(conn):
    with conn:
        while True:
            head = conn.recv(8, socket.MSG_WAITALL)
            if len(head) < 8:
                return
            size, code = struct.unpack("!ii", head)
            if code in (80877103, 80877104):  # SSLRequest, GSSENCRequest
                conn.sendall(b"N")
                continue
            conn.recv(size - 8, socket.MSG_WAITALL)
            conn.sendall(reply)
            return

server = socket.socket()
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(("127.0.0.1", int(sys.argv[1])))
server.listen(16)
while True:
    threading.Thread(target=serve, args=(server.accept()[0],), daemon=True).start()
"""


@pytest.mark.parametrize("server", ["absent", "starting_up"])
def test_a_catalog_that_does_not_answer_its_ping_is_retried_for_its_budget_then_unreachable(settings, server):
    """PQping NO_RESPONSE (nothing listens) and REJECT (the server runs and admits no connection yet:
    startup, shutdown, crash recovery) are no answer: retried within ``store_catalog_retry_s``, then
    ``StoreUnreachable``. PQping OK is a refusal raised at once (``test_store_servers``)."""
    from auto_research.store import catalog
    from auto_research.store.records import StoreUnreachable

    settings(store_catalog_retry_s=1.5, store_connect_timeout_s=0.5)
    port = free_ports(1)[0]
    fake = subprocess.Popen([sys.executable, "-c", _STARTING_UP, str(port)]) if server == "starting_up" else None
    try:
        deadline = time.monotonic() + 10
        while fake is not None:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                assert time.monotonic() < deadline and fake.poll() is None, "the fake did not listen"
                time.sleep(0.05)
        started = time.monotonic()
        with pytest.raises(StoreUnreachable, match="did not answer within 1.5 s"):
            catalog.connect(f"host=127.0.0.1 port={port} dbname=db user=u password=p")
        took = time.monotonic() - started
        # tenacity as shipped (main's ruling, review F6): it gives up at the first attempt ending past the
        # budget, never before it; past it by at most one backoff (wait_exponential_jitter's second, 2 s
        # + 1 s jitter, follows the last attempt ending inside 1.5 s) and one connect (1 s), + 0.5 s slack.
        assert 1.5 <= took < 1.5 + 3 + 1 + 0.5, f"gave up after {took:.2f} s, the budget is 1.5 s"
    finally:
        if fake is not None:
            fake.kill()
            fake.wait()


def test_a_catalog_that_never_answers_leaves_the_event_loop_running(settings, silent):
    """A connection that timed out is no answer by its type: no ping follows it (psycopg's C libpq holds
    the GIL through a ping's wait, which would freeze the event loop for the connect timeout)."""
    from auto_research.store import catalog
    from auto_research.store.records import StoreUnreachable

    settings(store_catalog_retry_s=3, store_connect_timeout_s=0.5)
    port = free_ports(1)[0]
    silent(port=port)
    gaps: list[float] = []

    async def go():
        done = asyncio.Event()

        async def beat():
            last = time.monotonic()
            while not done.is_set():
                await asyncio.sleep(0.05)
                gaps.append(time.monotonic() - last)
                last = time.monotonic()

        task = asyncio.create_task(beat())
        try:
            with pytest.raises(StoreUnreachable):
                await catalog.aconnect(f"host=127.0.0.1 port={port} dbname=db user=u password=p")
        finally:
            done.set()
            await task

    asyncio.run(go())
    assert len(gaps) > 20 and max(gaps) < 0.5, f"the event loop stalled {max(gaps):.2f} s"


def test_a_catalog_query_its_catalog_does_not_answer_is_a_run_incident(settings):
    """``catalog_query`` (``agents.react.execute_catalog_query``) on a catalog that does not answer within
    ``store_catalog_retry_s``: the store's outage, raised as ``StoreUnreachable`` (a run incident), never an
    error result telling the model to call again (main's ruling 2026-12-03)."""
    from auto_research.agents.react import execute_catalog_query
    from auto_research.store.keys import Credentials
    from auto_research.store.records import StoreUnreachable

    settings(store_catalog_retry_s=0.5, store_connect_timeout_s=0.5)
    login = Credentials(store="db", unit="analyst_worker_0", run="run-1", role_class="reader",
                        principal="ar_reader", access_key_id="k", secret_access_key="s", pg_password="p",
                        pg_port=free_ports(1)[0], pg_database="db")
    with pytest.raises(StoreUnreachable, match="did not answer"):
        asyncio.run(execute_catalog_query({"db": login}, {"view": "products"}))


_RAW_CONNECTS = {("psycopg", "connect"), ("AsyncConnection", "connect"), ("Connection", "connect")}


def test_every_catalog_connection_goes_through_the_stores_connect():
    """D7: no catalog connection of the store or the run's launch step is opened outside
    ``store.catalog.connect``/``aconnect`` (each sets the connect timeout and rides out a restart)."""
    import auto_research

    src = Path(auto_research.__file__).parent
    found = set()
    for path in [*sorted((src / "store").glob("*.py")), src / "graph" / "runtime.py"]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        allowed = [range(n.lineno, n.end_lineno + 1) for n in tree.body
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and path.name == "catalog.py"
                   and n.name in ("connect", "aconnect")]
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "connect" and isinstance(node.func.value, (ast.Name, ast.Attribute))
                    and ((node.func.value.id if isinstance(node.func.value, ast.Name)
                          else node.func.value.attr), "connect") in _RAW_CONNECTS
                    and not any(node.lineno in r for r in allowed)):
                found.add(f"{path.relative_to(src)}:{node.lineno}")
    assert sorted(found) == [], sorted(found)


# ── row T1: a tool process's libpq connect timeout ─────────────────────────────────────────────


def test_a_tool_process_reaches_the_catalog_with_the_stores_connect_timeout(settings):
    """libpq reads ``PGCONNECT_TIMEOUT``: a toolkit tool's catalog connection waits
    ``store_connect_timeout_s``, never for ever."""
    from auto_research.store.keys import Credentials
    import dataclasses

    settings(store_connect_timeout_s=7)
    fields = {f.name: "x" for f in dataclasses.fields(Credentials)}
    fields["pg_port"] = 5432
    credentials = Credentials(**fields)
    assert credentials.env()["PGCONNECT_TIMEOUT"] == "7"

"""Store liveness and store failures on the wheels: no store server runs here. What stands in for a
server is its network only: a stub HTTP endpoint on 127.0.0.1 (answering a fixed status, counting
requests), a socket that listens and never answers, or a port nothing listens on. One test per kept
behaviour and per wheel signal, each through a production entry point: ``store.launch.serving``,
``down`` and ``holders``, the store's S3 clients and ``records.unanswered``, the CI store's call socket,
``store.catalog.connect``/``aconnect``, ``catalog_query``, ``store.keys.Credentials.env``. Quick tier,
but for the two catalog tests that wait a budget or psycopg's connect (``SLOW_TESTS``). The real
servers' tests are in ``test_store_servers.py``."""

from __future__ import annotations

import ast
import asyncio
import fcntl
import http.server
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from auto_research.config_paths import CONFIG_DIR_ENV
from auto_research.store import config as store_config
from tests.ports import free_ports

SECRETS = {"T_S3_KEY": "testadmin", "T_S3_SECRET": "testsecret0123456789", "T_PG_PASSWORD": "pg secret"}
ADMIN = {"s3_access_key": "T_S3_KEY", "s3_secret_key": "T_S3_SECRET", "catalog_password": "T_PG_PASSWORD"}
#: A catalog budget shorter than any attempt: one connection attempt, no backoff (where the budget is
#: not under test).
NO_RETRY_S = 1e-9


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


@pytest.fixture
def shm():
    """``shm() -> Path``: a short folder under ``/dev/shm`` for Unix sockets (a test's ``tmp_path`` is
    too long for one), removed at teardown."""
    made: list[str] = []

    def make() -> Path:
        made.append(tempfile.mkdtemp(prefix="arl-", dir="/dev/shm"))
        return Path(made[-1])

    yield make
    for folder in made:
        shutil.rmtree(folder, ignore_errors=True)


def _local_store(tmp_path, socket_dir: Path, ports=None):
    """A local store on ``ports`` (fresh ones by default) that is never started: its servers' places are
    what a test puts there."""
    s3, iam, catalog = ports or free_ports(3)
    (tmp_path / "root").mkdir(exist_ok=True)
    return store_config.LocalStore.model_validate({
        "name": "db", "kind": "local", "root": str(tmp_path / "root"), "state_dir": str(tmp_path / "state"),
        "socket_dir": str(socket_dir), "ports": {"s3": s3, "iam": iam, "catalog": catalog},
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
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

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


# ── row L1: liveness asked of each server ───────────────────────────────────────────────────────


def test_the_iam_service_serves_on_any_http_answer_and_the_gateway_only_on_a_200(settings, tmp_path, stub, shm):
    """Ruling Q3 (a): the IAM service serves when its port answers HTTP at all (one started without
    ``--health`` answers 404); the gateway only with a 200 on its health path; nothing listening serves
    nothing. ``down`` names the servers not serving, in order."""
    from auto_research.store import launch

    settings(store_connect_timeout_s=0.5)
    s3, iam, catalog = free_ports(3)
    store = _local_store(tmp_path, shm(), (s3, iam, catalog))
    assert launch.serving(store) == {"iam": False, "gateway": False, "postgres": False}
    assert [d.split(" (")[0] for d in launch.down(store)] == ["IAM service", "S3 gateway", "Postgres"]
    stub(404, port=iam)
    gateway = stub(503, "SlowDown", port=s3)
    assert launch.serving(store) == {"iam": True, "gateway": False, "postgres": False}
    assert gateway.requests >= 1
    gateway.status = 200
    assert launch.serving(store)["gateway"] is True
    assert [d.split(" (")[0] for d in launch.down(store)] == ["Postgres"]


def test_the_holder_scan_keeps_a_process_whose_other_file_vanishes_mid_scan(settings, tmp_path, monkeypatch, shm):
    """Ruling Q1 (a): the ``server.lock`` holder scan (used only to stop a set) reads each file
    descriptor on its own, so one closed between the listing and its read drops that descriptor, never
    the whole process. The kernel's race is the fake: the first descriptor read of the holder raises."""
    from auto_research.store import launch

    store = _local_store(tmp_path, shm())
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
    """Two attempts in all (not botocore's default 3), so a count of 2 shows the setting is read; one
    catalog attempt."""
    settings(store_s3_attempts=2, store_connect_timeout_s=1, store_catalog_retry_s=NO_RETRY_S)


@pytest.fixture
def pinned_env(monkeypatch):
    """A host whose AWS configuration asks for other retries: explicit client configuration outranks it."""
    monkeypatch.setenv("AWS_RETRY_MODE", "legacy")
    monkeypatch.setenv("AWS_MAX_ATTEMPTS", "9")
    monkeypatch.setenv("AWS_CONFIG_FILE", "/nonexistent")


@pytest.mark.parametrize("half", ["s3", "failing", "catalog", "refused"])
def test_a_ci_store_marks_a_watched_call_its_store_did_not_answer(s3_settings, pinned_env, stub, shm, half):
    """Row G1 (main's ruling 2026-12-03, S1 review F2): the throwaway store records a watched call
    whose opening read it did not answer (``StoreUnreachable``: no gateway, a gateway failing with a 5xx
    (review F1), or no catalog) as ``"unreachable": true``, so the gate can say the fault lies outside
    the change; a store that answered with a refusal (403, ``StoreRecordError``) is not marked. The
    quick twin of ``test_gate_store``'s gate test: it drives the CI store's call socket handler
    (``CIStore._on_call``) directly, without a gate run."""
    import json

    from auto_research.store.ci import CIStore
    from auto_research.store.records import Area, StoreRecords

    store = _remote_store(free_ports(1)[0] if half == "s3" else stub(*{
        "failing": (503, "SlowDown"), "catalog": (200,), "refused": (403, "AccessDenied")}[half]).port)
    ci = CIStore(store)
    ci.records = StoreRecords(agent="ci_producer", run="ci-1", stores=[store], writable=[Area("db", "data")])
    path = shm() / "calls.sock"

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
    """``reader(store, catalog=False) -> (sandbox, provider)``: a unit's toolkit tools as the run path
    builds them (``SandboxToolProvider``), one tool reading a store ``record``, its pins and named
    versions read through the runtime's ``StoreRecords`` of ``store``. Its catalog half (``retired``)
    is stood in, holding no retirement, so the S3 half is reached in a tier with no Postgres, unless
    ``catalog``: then production's ``retired`` asks the store's catalog itself (the ``catalog`` case);
    the tool is the fake (no toolkit runs)."""
    from auto_research.agents.react import SandboxToolProvider
    from auto_research.provenance import ReceiptStore
    from auto_research.store.records import StoreRecords
    from tests.doubles import FakeRegistry, FakeSandbox
    from tests.fixtures.reach import close_openers, opener_for
    from tests.fixtures.toolkit import RECORDED_COMMIT

    def make(store, catalog=False):
        if not catalog:
            monkeypatch.setattr(StoreRecords, "retired", lambda self, *args, **kw: None)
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


@pytest.mark.parametrize("record,catalog,said", [
    (PINNED, False, "did not name the records"),
    (NAMED, False, "did not confirm the records"),
    (NAMED, True, "the catalog at .* did not answer"),  # a named version's retirement is asked first
], ids=["pin", "named", "catalog"])
def test_a_store_that_does_not_answer_a_record_read_before_a_call_is_a_run_incident(
        s3_settings, pinned_env, reader, record, catalog, said):
    """Main's ruling 2026-12-03 (D8): the reads before the call's bracket (a record's current version,
    a named version's existence, its catalog's retirement check) on a store nothing listens on are the
    store's outage once the client's attempts are spent, a run incident, and the call does not run
    (review F3)."""
    from auto_research.store.records import StoreUnreachable

    sandbox, tools = reader(_remote_store(free_ports(1)[0]), catalog=catalog)
    with pytest.raises(StoreUnreachable, match=said):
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
        s3_settings, pinned_env, make, attempts):
    """Each constructor's client, as botocore resolved its configuration over a host asking for legacy
    retries and 9 attempts: botocore's standard mode, ``store_s3_attempts`` (or ingest's one), and
    ``store_connect_timeout_s``, read at the client's construction."""
    config = make(_remote_store(free_ports(1)[0])).meta.config
    assert config.retries == {"mode": "standard", "total_max_attempts": attempts}
    assert config.connect_timeout == 1


def _error(name: str):
    from botocore import exceptions

    return {"transport": exceptions.EndpointConnectionError(endpoint_url="http://127.0.0.1:1"),
            "http_client": exceptions.ReadTimeoutError(endpoint_url="http://127.0.0.1:1"),
            "5xx": exceptions.ClientError({"Error": {"Code": "SlowDown"}, "ResponseMetadata": {"HTTPStatusCode": 503}},
                                          "HeadObject"),
            "4xx": exceptions.ClientError({"Error": {"Code": "AccessDenied"},
                                           "ResponseMetadata": {"HTTPStatusCode": 403}}, "HeadObject"),
            "checksum": exceptions.FlexibleChecksumError(error_msg="mismatch")}[name]


@pytest.mark.parametrize("name,unanswered", [
    ("transport", True), ("http_client", True), ("5xx", True), ("4xx", False), ("checksum", False)])
def test_the_store_did_not_answer_when_its_transport_failed_or_it_answered_a_5xx(name, unanswered):
    """User ruling 2026-12-03 (the wheels' own signals) and main's ruling on review F1 (HTTP draws the
    line): botocore's ``ConnectionError`` (refused) and ``HTTPClientError`` (timed out, closed, a stream
    cut) are no answer; a ``ClientError`` with a 5xx status, once the attempts are spent, is the store
    failing; a 4xx is its answer; anything else (a checksum mismatch) is no outage."""
    from auto_research.store.records import unanswered as classify

    assert classify(_error(name)) is unanswered


# ── row C1: catalog connections through one store function ─────────────────────────────────────


def _ping_answers(monkeypatch, answer=None) -> list[bytes]:
    """libpq's PQping as the catalog module reads it: ``answer`` (a ``pq.Ping``) when given, else the
    real ping; the conninfos asked, returned (psycopg's C ``PGconn`` takes no attribute)."""
    from psycopg import pq

    from auto_research.store import catalog

    asked: list[bytes] = []

    def ping(conninfo: bytes):
        asked.append(conninfo)
        return answer if answer is not None else pq.PGconn.ping(conninfo)

    monkeypatch.setattr(catalog, "pq", SimpleNamespace(PGconn=SimpleNamespace(ping=ping), Ping=pq.Ping))
    return asked


@pytest.mark.parametrize("server", ["absent", "starting_up"])
def test_a_catalog_that_does_not_answer_its_ping_is_retried_for_its_budget_then_unreachable(
        settings, monkeypatch, server):
    """PQping NO_RESPONSE (nothing listens) and REJECT (the server runs and admits no connection yet:
    startup, shutdown, crash recovery; the ping's answer is the fake) are no answer: retried within
    ``store_catalog_retry_s``, then ``StoreUnreachable``. PQping OK is a refusal raised at once
    (``test_store_servers``). Slow tier: it waits the budget."""
    from psycopg import pq

    from auto_research.store import catalog
    from auto_research.store.records import StoreUnreachable

    settings(store_catalog_retry_s=1.5, store_connect_timeout_s=0.5)
    asked = _ping_answers(monkeypatch, pq.Ping.REJECT if server == "starting_up" else None)
    started = time.monotonic()
    with pytest.raises(StoreUnreachable, match="did not answer within 1.5 s"):
        catalog.connect(f"host=127.0.0.1 port={free_ports(1)[0]} dbname=db user=u password=p")
    took = time.monotonic() - started
    # tenacity as shipped (main's ruling, review F6): it gives up at the first attempt ending past the
    # budget, never before it; past it by at most one backoff (wait_exponential_jitter's second, 2 s
    # + 1 s jitter, follows the last attempt ending inside 1.5 s) and one connect (1 s), + 0.5 s slack.
    assert 1.5 <= took < 1.5 + 3 + 1 + 0.5, f"gave up after {took:.2f} s, the budget is 1.5 s"
    assert len(asked) >= 2, "the connection was not retried"


def test_a_catalog_connection_that_times_out_is_no_answer_without_a_ping_within_its_connect_timeout(
        settings, monkeypatch):
    """A connection that timed out (a listener that never answers) is no answer by its type: no ping
    follows it (psycopg's C libpq holds the GIL through a ping's wait, and a ping after it could read a
    server that resumed as a refusal), and it ends within ``store_connect_timeout_s`` (libpq's whole
    seconds; psycopg waits at least 2 s), never psycopg's own 130 s default. Slow tier: it waits the
    connect."""
    from auto_research.store import catalog
    from auto_research.store.records import StoreUnreachable

    settings(store_catalog_retry_s=NO_RETRY_S, store_connect_timeout_s=0.5)
    asked = _ping_answers(monkeypatch)
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen(16)  # the kernel accepts, nobody answers: a stopped server
        started = time.monotonic()
        with pytest.raises(StoreUnreachable):
            asyncio.run(catalog.aconnect(f"host=127.0.0.1 port={silent.getsockname()[1]} dbname=db user=u"))
        took = time.monotonic() - started
    assert asked == [], "a ping followed a timed-out connection"
    assert took < 2 + 1.5, f"one connection waited {took:.2f} s, its connect timeout is 2 s"


def test_a_catalog_query_its_catalog_does_not_answer_is_a_run_incident(settings):
    """``catalog_query`` (``agents.react.execute_catalog_query``) on a catalog that does not answer within
    ``store_catalog_retry_s``: the store's outage, raised as ``StoreUnreachable`` (a run incident), never an
    error result telling the model to call again (main's ruling 2026-12-03); its words hold no password."""
    from auto_research.agents.react import execute_catalog_query
    from auto_research.store.keys import Credentials
    from auto_research.store.records import StoreUnreachable

    settings(store_catalog_retry_s=NO_RETRY_S, store_connect_timeout_s=0.5)
    login = Credentials(store="db", unit="analyst_worker_0", run="run-1", role_class="reader",
                        principal="ar_reader", access_key_id="k", secret_access_key="s",
                        pg_password="a-catalog-password", pg_port=free_ports(1)[0], pg_database="db")
    with pytest.raises(StoreUnreachable, match="did not answer") as raised:
        asyncio.run(execute_catalog_query({"db": login}, {"view": "products"}))
    assert login.pg_password not in str(raised.value)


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


@pytest.mark.parametrize("seconds,given", [(0.5, "1"), (2.5, "3")])
def test_a_tool_process_reaches_the_catalog_with_the_stores_connect_timeout(settings, seconds, given):
    """libpq reads ``PGCONNECT_TIMEOUT`` in whole seconds: a toolkit tool's catalog connection waits
    ``store_connect_timeout_s`` rounded up, at least 1, never for ever."""
    import dataclasses

    from auto_research.store.keys import Credentials

    settings(store_connect_timeout_s=seconds)
    fields = {f.name: "x" for f in dataclasses.fields(Credentials)}
    fields["pg_port"] = 5432
    assert Credentials(**fields).env()["PGCONNECT_TIMEOUT"] == given

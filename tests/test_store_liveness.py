"""Store liveness and store failures on the wheels (plan ``tmp_plan_store_health.md``), quick tier: no
store server runs here. What stands in for a server is its network only: a stub HTTP endpoint on
127.0.0.1 (answering a fixed status, counting requests), a socket that listens and never answers, or a
port nothing listens on. Every test drives a production entry point: ``store.launch.liveness`` and
``down`` and ``holders`` (row L1), the store's S3 clients, ``StoreRecords`` and ``agents.react.brief_records``
(row S1), ``store.catalog.connect``/``aconnect`` and ``StoreRecords.retired`` (row C1),
``store.keys.Credentials.env`` (row T1). The real servers' tests are in ``test_store_servers.py``."""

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
from types import SimpleNamespace

import pytest
import yaml

from auto_research.config_paths import CONFIG_DIR_ENV
from auto_research.store import config as store_config

SECRETS = {"T_S3_KEY": "testadmin", "T_S3_SECRET": "testsecret0123456789", "T_PG_PASSWORD": "pg secret"}
ADMIN = {"s3_access_key": "T_S3_KEY", "s3_secret_key": "T_S3_SECRET", "catalog_password": "T_PG_PASSWORD"}

L1 = pytest.mark.xfail(strict=True, reason="store-liveness row L1")
S1 = pytest.mark.xfail(strict=True, reason="store-liveness row S1")
C1 = pytest.mark.xfail(strict=True, reason="store-liveness row C1")
T1 = pytest.mark.xfail(strict=True, reason="store-liveness row T1")
G1 = pytest.mark.xfail(strict=True, reason="store-liveness row G1")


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


@L1
def test_a_store_with_nothing_on_its_ports_is_not_running(settings, tmp_path):
    from auto_research.store import launch

    settings(store_connect_timeout_s=0.5)
    store = _local_store(tmp_path)
    assert launch.liveness(store) == {"iam": launch.NOT_RUNNING, "gateway": launch.NOT_RUNNING,
                                      "postgres": launch.NOT_RUNNING}
    down = launch.down(store)
    assert [d.split(" (")[0] for d in down] == ["IAM service", "S3 gateway", "Postgres"]
    assert all(d.endswith(f": {launch.NOT_RUNNING}") for d in down), down


@L1
def test_any_http_answer_from_the_iam_port_is_serving_and_only_a_200_from_the_gateway(settings, tmp_path, stub):
    """Ruling Q3 (a): the IAM service serves when its port answers HTTP at all (the live store's IAM was
    started without ``--health`` and answers 404); the gateway serves only with a 200 on its health path."""
    from auto_research.store import launch

    settings(store_connect_timeout_s=0.5)
    s3, iam, catalog = free_ports(3)
    stub(404, port=iam)
    gateway = stub(503, "SlowDown", port=s3)
    store = _local_store(tmp_path, (s3, iam, catalog))
    answer = launch.liveness(store)
    assert answer["iam"] == launch.SERVING
    assert answer["gateway"] == launch.NOT_SERVING
    assert gateway.requests >= 1
    gateway.status = 200
    assert launch.liveness(store)["gateway"] == launch.SERVING
    assert [d.split(" (")[0] for d in launch.down(store)] == ["Postgres"]


@L1
def test_a_listener_that_accepts_and_never_answers_is_alive_not_serving(settings, tmp_path, silent):
    """A stopped or overloaded server still has its connections accepted by the kernel: alive, not
    serving, for every server (main's ruling 2026-12-03: Postgres is not running only when PQping
    says NO_RESPONSE and its socket refuses the connection). Each probe ends within the connect timeout."""
    from auto_research.store import launch

    settings(store_connect_timeout_s=0.5)
    s3, iam, catalog = free_ports(3)
    store = _local_store(tmp_path, (s3, iam, catalog))
    silent(port=iam)
    silent(port=s3)
    silent(path=store.catalog_socket)
    started = time.monotonic()
    assert launch.liveness(store) == {"iam": launch.NOT_SERVING, "gateway": launch.NOT_SERVING,
                                      "postgres": launch.NOT_SERVING}
    assert time.monotonic() - started < 3 * 0.5 + 2, "a probe outlived its connect timeout"
    assert all(d.endswith(f": {launch.NOT_SERVING}") for d in launch.down(store))


@L1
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


# ── row S1: S3 on botocore's standard mode, one classifier ─────────────────────────────────────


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


def _brief(record: dict) -> SimpleNamespace:
    """A brief naming ``record`` in its ``validation_data`` (what ``brief_records`` reads of it)."""
    return SimpleNamespace(value=SimpleNamespace(validation_data=[SimpleNamespace(**record)], start_from=None))


RECORD = {"store": "db", "bucket": "data", "key": "k/s/a.dat", "version_id": "v1"}


def _records(store, monkeypatch, **kwargs):
    """The runtime's view of ``store``'s records; its catalog half (``retired``, a Postgres this tier
    lacks) holds no retirement, so the S3 request is what the test sees."""
    from auto_research.store.records import StoreRecords

    monkeypatch.setattr(StoreRecords, "retired", lambda self, *args, **kw: None)
    return StoreRecords(agent="analyst_worker_0", run="run-1", stores=[store], **kwargs)


@S1
@pytest.mark.parametrize("status,code", [(503, "SlowDown"), (500, "InternalError"), (429, "TooManyRequests")])
def test_a_store_that_does_not_answer_the_record_check_is_tried_its_attempts_then_a_run_incident(
        s3_settings, pinned_env, stub, monkeypatch, status, code):
    from auto_research.agents.react import brief_records
    from auto_research.store.records import StoreUnreachable

    server = stub(status, code)
    view = _records(_remote_store(server.port), monkeypatch)
    with pytest.raises(StoreUnreachable):
        asyncio.run(brief_records(SimpleNamespace(records=view), _brief(RECORD)))
    assert server.requests == 2, f"{server.requests} requests; store_s3_attempts is 2"


def test_a_store_that_refuses_the_record_check_is_asked_once_and_its_refusal_stays_its_own(
        s3_settings, pinned_env, stub, monkeypatch):
    from botocore.exceptions import ClientError

    from auto_research.agents.react import brief_records
    from auto_research.harness.loop import RunIncident

    server = stub(403, "AccessDenied")
    view = _records(_remote_store(server.port), monkeypatch)
    with pytest.raises(ClientError) as raised:
        asyncio.run(brief_records(SimpleNamespace(records=view), _brief(RECORD)))
    assert not isinstance(raised.value, RunIncident) and server.requests == 1


def test_a_store_whose_port_refuses_the_record_check_is_a_run_incident(s3_settings, monkeypatch):
    from auto_research.agents.react import brief_records
    from auto_research.store.records import StoreUnreachable

    view = _records(_remote_store(free_ports(1)[0]), monkeypatch)
    with pytest.raises(StoreUnreachable):
        asyncio.run(brief_records(SimpleNamespace(records=view), _brief(RECORD)))


@S1
def test_a_store_that_does_not_answer_a_calls_opening_listing_is_a_run_incident(s3_settings, pinned_env, stub,
                                                                               monkeypatch):
    """D8 (main's ruling 2026-12-03): the call window's opening read is a run incident for S3 too, as
    for the catalog; the call never runs."""
    from auto_research.store.records import Area, StoreUnreachable

    server = stub(503, "SlowDown")
    view = _records(_remote_store(server.port), monkeypatch, writable=[Area("db", "data")])
    ran = []

    async def call():
        async with view.bracket():
            ran.append(True)

    with pytest.raises(StoreUnreachable):
        asyncio.run(call())
    assert ran == [] and server.requests == 2


def test_a_store_that_refuses_a_calls_opening_listing_refuses_the_call(s3_settings, pinned_env, stub, monkeypatch):
    from auto_research.harness.loop import RunIncident
    from auto_research.store.records import Area, StoreRecordError

    server = stub(403, "AccessDenied")
    view = _records(_remote_store(server.port), monkeypatch, writable=[Area("db", "data")])

    async def call():
        async with view.bracket():
            pass

    with pytest.raises(StoreRecordError) as raised:
        asyncio.run(call())
    assert not isinstance(raised.value, RunIncident) and server.requests == 1


@pytest.mark.parametrize("half", ["s3", "catalog"])
def test_a_ci_store_that_does_not_answer_a_watched_calls_opening_read_records_its_own_error(
        s3_settings, pinned_env, stub, half):
    """Main's ruling 2026-12-03 (D8 in the CI pipeline): the throwaway store's bracket socket answers a
    watched call whose opening read the store did not answer with that store's error, recorded for the
    call (``CIStore.calls``), never a dropped connection. ``s3``: the listing is answered 503;
    ``catalog``: the listing is answered and nothing listens on the catalog's port. What stands in for
    the test process is the bracket socket's one-line protocol (``sandbox.returns``' recorder)."""
    import json

    from auto_research.store.ci import CIStore
    from auto_research.store.records import Area, StoreRecords

    server = stub(503, "SlowDown") if half == "s3" else stub(200)
    store = _remote_store(server.port)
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
    said = "did not list bucket data" if half == "s3" else "catalog of store db did not answer"
    assert answer.get("ok") is False and said in answer.get("error", ""), answer
    assert [{k: c.get(k) for k in ("call", "tool", "error")} for c in ci.calls] == [
        {"call": "c1", "tool": "t.p.f", "error": answer["error"]}]


@pytest.mark.parametrize("half", [pytest.param("s3", marks=G1), pytest.param("catalog", marks=G1), "refused"])
def test_a_ci_store_marks_a_watched_call_its_store_did_not_answer(s3_settings, pinned_env, stub, half):
    """Row G1 (main's ruling 2026-12-03, S1 review F2): the throwaway store records a watched call
    whose opening read it did not answer (``StoreUnreachable``, S3 503 or no catalog) as
    ``"unreachable": true``, so the gate can say the fault lies outside the change; a store that
    answered with a refusal (403, ``StoreRecordError``) is not marked."""
    import json

    from auto_research.store.ci import CIStore
    from auto_research.store.records import Area, StoreRecords

    server = stub({"s3": 503, "catalog": 200, "refused": 403}[half],
                  {"s3": "SlowDown", "catalog": "", "refused": "AccessDenied"}[half])
    store = _remote_store(server.port)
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


READER = "research_toolkit.tk.read"


@pytest.fixture
def reader(tmp_path):
    """``reader(view) -> (sandbox, provider)``: a unit's toolkit tools as the run path builds them
    (``SandboxToolProvider``), one tool reading a store ``record``, its pins and named versions read
    through ``view`` (the runtime's ``StoreRecords``); the tool itself is the fake (no toolkit runs)."""
    from auto_research.agents.react import SandboxToolProvider
    from auto_research.provenance import ReceiptStore
    from tests.doubles import FakeRegistry, FakeSandbox
    from tests.fixtures.reach import close_openers, opener_for
    from tests.fixtures.toolkit import RECORDED_COMMIT

    def make(view):
        registry = FakeRegistry(known={READER}, mcp=set(),
                                schema={"properties": {"obs": {"kind": "record"}}, "required": ["obs"]})
        sandbox = FakeSandbox(commit=RECORDED_COMMIT)
        return sandbox, SandboxToolProvider(
            registry, sandbox, cwd=tmp_path / "analyst_worker_0", receipts=ReceiptStore(tmp_path / "receipts"),
            receipt_source="analyst_worker_0", record_versions=view.current_version, store_records=view,
            opener=opener_for(tmp_path))

    yield make
    close_openers()


#: A record without its version (pinned before the call) and one naming it (checked before the call).
PINNED, NAMED = ({"store": "db", "bucket": "data", "key": "k/s/a.dat"},
                 {"store": "db", "bucket": "data", "key": "k/s/a.dat", "version_id": "v1"})


@pytest.mark.parametrize("record", [PINNED, NAMED], ids=["pin", "named"])
def test_a_store_that_does_not_answer_a_record_read_before_a_call_is_a_run_incident(
        s3_settings, pinned_env, stub, reader, monkeypatch, record):
    """Main's ruling 2026-12-03 (review S1 F1): the reads before the bracket (a record's current
    version, a named version's existence) follow D8: a store that does not answer once the client's
    attempts are spent is a run incident, and the call does not run."""
    from auto_research.store.records import StoreUnreachable

    server = stub(503, "SlowDown")
    sandbox, tools = reader(_records(_remote_store(server.port), monkeypatch))
    with pytest.raises(StoreUnreachable, match="did not (name|confirm) the records"):
        asyncio.run(tools.execute(READER, {"obs": record}))
    assert server.requests == 2 and sandbox.tool_calls == []


@pytest.mark.parametrize("record,status", [(PINNED, 404), (NAMED, 200)], ids=["pin", "named"])
def test_a_catalog_that_does_not_answer_a_record_read_before_a_call_is_a_run_incident(
        s3_settings, pinned_env, stub, reader, record, status):
    """The catalog half of the same reads (``StoreRecords.retired``: a pin of an absent key asks why it
    is gone, a named version whether its product was retired): a catalog nothing listens for is the
    store's outage, whichever error the catalog's read raises for it."""
    from auto_research.store.records import StoreRecords, StoreUnreachable

    server = stub(status)
    view = StoreRecords(agent="analyst_worker_0", run="run-1", stores=[_remote_store(server.port)])
    sandbox, tools = reader(view)
    with pytest.raises(StoreUnreachable):
        asyncio.run(tools.execute(READER, {"obs": record}))
    assert sandbox.tool_calls == []


@pytest.mark.parametrize("record", [PINNED, NAMED], ids=["pin", "named"])
def test_a_store_that_refuses_a_record_read_before_a_call_refuses_the_call(
        s3_settings, pinned_env, stub, reader, monkeypatch, record):
    server = stub(403, "AccessDenied")
    sandbox, tools = reader(_records(_remote_store(server.port), monkeypatch))
    out = asyncio.run(tools.execute(READER, {"obs": record}))
    assert out.is_error and "state the store fault in your report" in out.text
    assert server.requests == 1 and sandbox.tool_calls == []


@pytest.mark.parametrize("record", [PINNED, NAMED], ids=["pin", "named"])
def test_a_store_silent_past_its_read_bound_before_a_call_is_a_run_incident(
        settings, pinned_env, silent, reader, monkeypatch, record):
    """A gateway that accepts and never answers: the read before the call outlasts
    ``store_confirm_timeout_s`` and is the store's outage (main's ruling, review S1 F1)."""
    from auto_research.store.records import StoreUnreachable

    settings(store_confirm_timeout_s=0.5, store_s3_attempts=1, store_connect_timeout_s=1)
    port = free_ports(1)[0]
    listener = silent(port)
    sandbox, tools = reader(_records(_remote_store(port), monkeypatch))

    async def call():
        try:
            return await tools.execute(READER, {"obs": record})
        finally:  # the client's read ends (reset) before asyncio.run waits for its thread
            listener.close()

    with pytest.raises(StoreUnreachable, match=r"within 0\.5 s"):
        asyncio.run(call())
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
    pytest.param(_admin, 2, marks=S1, id="admin"),
    pytest.param(_reconciler, 2, marks=S1, id="reconciler"),
    pytest.param(_ingest, 1, marks=S1, id="ingest"),  # one attempt by design: a retried completion loses its version id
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


@S1
@pytest.mark.parametrize("exc,unanswered", [
    *[((s, c), True) for s, c in ((500, "InternalError"), (502, "BadGateway"), (503, "SlowDown"),
                                  (504, "GatewayTimeout"), (503, "ServiceUnavailable"), (429, "TooManyRequests"),
                                  (400, "RequestTimeout"), (400, "RequestTimeoutException"), (400, "Throttling"),
                                  (400, "ThrottlingException"), (400, "RequestLimitExceeded"),
                                  (400, "BandwidthLimitExceeded"), (400, "PriorRequestNotComplete"))],
    *[((s, c), False) for s, c in ((403, "AccessDenied"), (404, "NoSuchKey"), (400, "InvalidArgument"),
                                   (412, "PreconditionFailed"), (405, "MethodNotAllowed"))],
    *[(name, True) for name in ("endpoint", "read_timeout", "streaming", "connection_closed")],
    ("checksum", False), ("value", False),
], ids=lambda v: v if isinstance(v, str) else (f"{v[0]}-{v[1]}" if isinstance(v, tuple) else str(v)))
def test_the_stores_classifier_reads_did_not_answer_as_botocores_standard_mode_retries(exc, unanswered):
    """D6, D9, D10: what standard mode retries (transient and throttling errors, a stream cut mid-body)
    is the store not answering once the attempts are spent; whatever else the store answered, and a
    checksum mismatch (bytes at rest differ), is its answer."""
    from auto_research.store.records import unanswered as classify

    error = (_client_error(*exc) if isinstance(exc, tuple)
             else ValueError("ours") if exc == "value" else _transport(exc))
    assert classify(error) is unanswered


# ── row C1: catalog connections through one store function ─────────────────────────────────────


@C1
def test_a_catalog_nothing_listens_for_is_retried_for_its_budget_then_unreachable(settings):
    from auto_research.store import catalog
    from auto_research.store.records import StoreUnreachable

    settings(store_catalog_retry_s=1.5, store_connect_timeout_s=0.5)
    dsn = f"host=127.0.0.1 port={free_ports(1)[0]} dbname=db user=u password=p"
    started = time.monotonic()
    with pytest.raises(StoreUnreachable):
        catalog.connect(dsn)
    took = time.monotonic() - started
    assert 1.5 * 0.9 <= took < 1.5 + 3, f"gave up after {took:.2f} s, the budget is 1.5 s"

    async def go():
        with pytest.raises(StoreUnreachable):
            await catalog.aconnect(dsn, autocommit=True)

    started = time.monotonic()
    asyncio.run(go())
    assert 1.5 * 0.9 <= time.monotonic() - started < 1.5 + 3


@C1
def test_a_catalog_that_never_answers_a_connection_waits_its_connect_timeout_not_for_ever(settings, silent):
    """libpq waits indefinitely without ``connect_timeout``: every catalog connection sets it."""
    from auto_research.store import catalog
    from auto_research.store.records import StoreUnreachable

    settings(store_catalog_retry_s=1.0, store_connect_timeout_s=0.5)
    port = free_ports(1)[0]
    silent(port=port)
    started = time.monotonic()
    with pytest.raises(StoreUnreachable):
        catalog.connect(f"host=127.0.0.1 port={port} dbname=db user=u password=p")
    assert time.monotonic() - started < 1.0 + 2 * 0.5 + 2


@C1
def test_a_conninfo_libpq_cannot_use_is_raised_at_once_never_an_outage(settings):
    """PQping's NO_ATTEMPT (bad parameters) is our bug: raised at once, never retried."""
    import psycopg

    from auto_research.store import catalog
    from auto_research.store.records import StoreUnreachable

    settings(store_catalog_retry_s=5, store_connect_timeout_s=0.5)
    started = time.monotonic()
    with pytest.raises(psycopg.Error) as raised:
        catalog.connect(f"host=127.0.0.1 port={free_ports(1)[0]} dbname=db user=u sslmode=bogus")
    assert not isinstance(raised.value, StoreUnreachable) and time.monotonic() - started < 2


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


@C1
def test_a_catalog_that_admits_no_one_yet_is_retried_for_its_budget_then_unreachable(settings):
    """PQping's REJECT (the server runs and admits no connection yet: startup, shutdown, crash recovery)
    is no answer: retried within ``store_catalog_retry_s``, then ``StoreUnreachable``."""
    from auto_research.store import catalog
    from auto_research.store.records import StoreUnreachable

    settings(store_catalog_retry_s=1.5, store_connect_timeout_s=0.5)
    port = free_ports(1)[0]
    fake = subprocess.Popen([sys.executable, "-c", _STARTING_UP, str(port)])
    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                assert time.monotonic() < deadline and fake.poll() is None, "the fake did not listen"
                time.sleep(0.05)
        started = time.monotonic()
        with pytest.raises(StoreUnreachable, match="starting up"):
            catalog.connect(f"host=127.0.0.1 port={port} dbname=db user=u password=p")
        took = time.monotonic() - started
        assert 1.5 * 0.9 <= took < 1.5 + 3, f"gave up after {took:.2f} s, the budget is 1.5 s"
    finally:
        fake.kill()
        fake.wait()


@C1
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


@C1
def test_a_catalog_that_does_not_answer_a_retirement_check_is_unreachable(settings, stub):
    """``StoreRecords.retired`` (a brief's record check, a pinned read) through ``catalog.connect``: a
    catalog that does not answer is the store's outage, a run incident, never a Python
    ``ConnectionError`` a classifier must read."""
    from auto_research.store.records import StoreRecords, StoreUnreachable

    settings(store_catalog_retry_s=0.5, store_connect_timeout_s=0.5)
    view = StoreRecords(agent="analyst_worker_0", run="run-1", stores=[_remote_store(stub(200).port)])
    with pytest.raises(StoreUnreachable):
        view.retired("db", "data", "k/s/a.dat", "v1")


class _Objects(http.server.BaseHTTPRequestHandler):
    """An S3 network that holds every key at one version: ``abc``, answered to HEAD and GET."""

    def _answer(self):
        body = b"abc"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Last-Modified", "Wed, 02 Dec 2026 00:00:00 GMT")
        self.send_header("x-amz-version-id", "v1")
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(body)

    do_GET = do_HEAD = _answer

    def log_message(self, *args):
        pass


@C1
def test_a_close_asks_a_catalog_that_did_not_answer_once_not_once_per_object_read(settings):
    """A call that read five objects closes while its catalog does not answer: the close spends the retry
    budget once (``StoreRecords._close_connect``), each read marked ``unverified``; the next call's opening
    read is where the outage is decided."""
    from auto_research.store.records import StoreRecords

    settings(store_catalog_retry_s=1.0, store_connect_timeout_s=0.5)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Objects)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        view = StoreRecords(agent="analyst_worker_0", run="run-1", stores=[_remote_store(server.server_address[1])])
        given = [{"store": "db", "bucket": "data", "key": f"k/s/{k}.dat", "version_id": "v1"} for k in range(5)]

        async def close():
            async with view.bracket(given=given) as io:
                started = time.monotonic()
            return io, time.monotonic() - started

        io, took = asyncio.run(close())
    finally:
        server.shutdown()
        server.server_close()
    assert len(io.reads) == 5 and "unverified" in io.flags, (io.reads, io.notes)
    assert sum("did not say what" in n for n in io.notes) == 5, io.notes
    assert 1.0 * 0.9 <= took < 1.0 + 2.5, f"the close took {took:.2f} s, the budget is 1 s"


@C1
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


@C1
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


@T1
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

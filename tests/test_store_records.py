"""Receipts from the store's own records (step 0b S5): a call's writes and pinned reads (no LLM).

A real throwaway store (versitygw + its IAM + Postgres, ``store.launch.start`` in temporary folders),
a real toolkit registry over a temporary toolkit, the real ``SandboxToolProvider`` and
``ReceiptStore``; only the tool process is a fake, and it reaches the store over S3 with the unit's
own key, as a toolkit tool does.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time

import boto3
import pytest
from botocore.config import Config

from auto_research import toolkit_contract
from auto_research.agents.react import SandboxToolProvider
from auto_research.provenance import ReceiptStore
from auto_research.sandbox.registry import ToolkitRegistry
from auto_research.store import catalog
from auto_research.store import config as store_config
from auto_research.store import launch
from auto_research.store.config import RemoteStore
from auto_research.store.records import StoreRecords, parse_access_line, writable_area
from tests.doubles import FakeSandbox
from tests.test_store_servers import _no_dotenv, make_store  # noqa: F401 — fixtures
from tests.fixtures.toolkit import RECORDED_COMMIT, commit_root
from tests.fixtures.reach import opener_for, own_runtime_dir
from tests.fixtures.runs import run_ledger

pytestmark = pytest.mark.skipif(
    not all(__import__("shutil").which(b) for b in ("versitygw", "initdb", "pg_ctl")),
    reason="versitygw and Postgres (initdb, pg_ctl) are not installed in this environment")

UNIT, RUN = "analyst_worker_0", "run-1"
MAKE, READ, SCRIBBLE, OPEN, ERASE, PRODUCE = (f"research_toolkit.demo_utils.{t}" for t in (
    "make", "read", "scribble", "open_path", "erase", "produce"))
RECORD = {"kind": "record"}
MANIFEST = {
    MAKE: {"module": "demo_utils.lib", "fn": "make", "description": "Make a product from a record.",
           "writes": ["db"], "algorithm_version": "1",
           "args_schema": {"type": "object", "required": ["src", "key"],
                           "properties": {"src": RECORD, "key": {"kind": "setting"},
                                          "plain": {"kind": "setting", "default": False}}}},
    READ: {"module": "demo_utils.lib", "fn": "read", "description": "Read records.",
           "args_schema": {"type": "object", "required": ["src"],
                           "properties": {"src": RECORD, "unpinned": {"kind": "setting", "default": False}}}},
    SCRIBBLE: {"module": "demo_utils.lib", "fn": "scribble", "description": "Write without declaring it.",
               "args_schema": {"type": "object", "required": ["key"], "properties": {"key": {"kind": "setting"}}}},
    ERASE: {"module": "demo_utils.lib", "fn": "erase", "description": "Remove a version.",
            "writes": ["db"], "algorithm_version": "1",
            "args_schema": {"type": "object", "required": ["key", "version"],
                            "properties": {"key": {"kind": "setting"}, "version": {"kind": "setting"}}}},
    PRODUCE: {"module": "demo_utils.lib", "fn": "produce", "description": "Claim, write and commit a product.",
              "writes": ["db"], "algorithm_version": "1",
              "args_schema": {"type": "object", "required": ["subject"],
                              "properties": {"src": RECORD, "aux": RECORD, "subject": {"kind": "setting"},
                                             "fail": {"kind": "setting", "default": False},
                                             "commit": {"kind": "setting", "default": True},
                                             "give_up": {"kind": "setting", "default": False},
                                             "retry_in_call": {"kind": "setting", "default": False},
                                             "abandon": {"kind": "setting", "default": False}}}},
    OPEN: {"module": "demo_utils.lib", "fn": "open_path", "description": "Open a file by path.",
           "args_schema": {"type": "object", "required": ["where"], "properties": {"where": {"kind": "path"}}}},
}


def _toolkit(root):
    pkg = root / "demo_utils"
    (pkg / "skills").mkdir(parents=True)
    (pkg / "skills" / "__init__.py").write_text(f"TOOL_MANIFEST = {MANIFEST!r}\n")
    (pkg / "__init__.py").write_text("from demo_utils.skills import TOOL_MANIFEST\n")
    return commit_root(root)  # a checkout: each call's receipts stamp its commit


def _client(store, key, secret):
    return boto3.client("s3", endpoint_url=store.s3_endpoint, region_name="us-east-1", aws_access_key_id=key,
                        aws_secret_access_key=secret, config=Config(s3={"addressing_style": "path"}))


def _issued(store, unit):
    """``unit``'s producer keys, issued as the run issues them (``store.keys.issue``, item S4)."""
    from auto_research.store import keys

    return asyncio.run(keys.issue(store, unit, "producer", RUN))


def _wide_key(store, principal):
    """A second key the catalog names for ``principal``, under a policy wider than any role's (every
    S3 action): the records must catch what a role's policy would refuse, should one ever allow it."""
    iam = store.admin_client("iam")
    name = f"{principal}_wide"
    iam.create_user(UserName=name)
    iam.put_user_policy(UserName=name, PolicyName="wide", PolicyDocument=json.dumps({
        "Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": ["s3:*"], "Resource": [
            f"arn:aws:s3:::{b}{s}" for b in store.buckets for s in ("", "/*")]}]}))
    key = iam.create_access_key(UserName=name)["AccessKey"]

    async def record():
        import psycopg

        async with await psycopg.AsyncConnection.connect(store.admin_dsn(), autocommit=True) as conn:
            await catalog.record_credential(conn, key_id=key["AccessKeyId"], agent=principal, run=RUN)

    asyncio.run(record())
    return _client(store, key["AccessKeyId"], key["SecretAccessKey"])


class World:
    """One store, one unit's provider over it, and the unit's and another unit's S3 clients."""

    def __init__(self, tmp_path, make_store, **store_fields):
        root = _toolkit(tmp_path / "tk")
        self.store = make_store(extra_config={"toolkits": [{
            "name": "research_toolkit", "root": str(root), "template_package": "demo_utils",
            "authoring_branch": "ai", "default_env": "analysis"}]}, **store_fields)
        toolkit_contract.bind({"toolkits": [{"name": "research_toolkit", "root": str(root),
                                             "template_package": "demo_utils", "authoring_branch": "ai",
                                             "default_env": "analysis"}]})
        launch.start(self.store)
        self.admin = self.store.admin_client("s3")
        for bucket in self.store.buckets:
            self.admin.create_bucket(Bucket=bucket)
            self.admin.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        from auto_research.units.wiring import store_records

        self.credentials = _issued(self.store, UNIT)
        self.mine = _client(self.store, self.credentials.access_key_id, self.credentials.secret_access_key)
        theirs = _issued(self.store, "analyst_worker_1")
        self.other = _client(self.store, theirs.access_key_id, theirs.secret_access_key)
        self.wide = None  # a wider key of this unit's, made by the tests that need one
        self.registry = ToolkitRegistry(root)
        self.receipts = ReceiptStore(tmp_path / "receipts")
        from auto_research.store import keys

        self.reconciler = asyncio.run(keys.issue(self.store, "reconciler", "reconciler", RUN))
        # as `wire_unit` builds it, with the runtime's reconciler login (`run_reconciler`)
        self.records = store_records(self.credentials, self.reconciler)
        self.during = None  # what another unit does while the call runs
        self.sandbox = FakeSandbox(tool_fn=self._tool)
        work = tmp_path / "work"
        work.mkdir(exist_ok=True)
        self.provider = SandboxToolProvider(self.registry, self.sandbox, cwd=work, receipts=self.receipts,
                                            receipt_source=UNIT, store_records=self.records,
                                            opener=opener_for(tmp_path))

    # -- the tool process (a fake: what a toolkit tool does over S3 with the unit's key) --------

    def _tool(self, module, fn, args):
        if self.during is not None:
            self.during()
        s3 = self.wide or self.mine
        if fn in ("make", "read"):
            records = args["src"] if isinstance(args["src"], list) else [args["src"]]
            for r in records:
                kwargs = {} if args.get("unpinned") else {"VersionId": r["version_id"]}
                try:
                    s3.get_object(Bucket=r["bucket"], Key=r["key"], **kwargs)["Body"].read()
                except Exception as exc:  # noqa: BLE001 — the tool fails as a process does: exit 1
                    return {"exit_code": 1, "stdout": "", "stderr": str(exc)}
        if fn == "make":
            condition = {} if args.get("plain") else {"IfNoneMatch": "*"}
            s3.put_object(Bucket="data", Key=args["key"], Body=b"product bytes", **condition)
        if fn == "scribble":
            s3.put_object(Bucket="data", Key=args["key"], Body=b"scribbled")
        if fn == "produce":
            return self._produce(args)
        if fn == "erase":
            if args["version"] == "*":  # a bulk delete
                s3.delete_objects(Bucket="data", Delete={"Objects": [{"Key": args["key"]}]})
            else:
                s3.delete_object(Bucket="data", Key=args["key"], VersionId=args["version"])
        return {"exit_code": 0, "stdout": "done"}

    def _produce(self, args):
        """What a toolkit tool does for a product (item S8's helper): claim the recipe with the unit's
        catalog login, write create-once under the recipe's key, commit."""
        import psycopg
        from psycopg.types.json import Jsonb

        inputs = [args["src"]] if args.get("src") else []
        recipe = {"kind": "k", "subject": args["subject"], "tool": PRODUCE, "algorithm_version": "1",
                  "settings": {}, "inputs": inputs}
        with psycopg.connect(self.credentials.dsn(), autocommit=True) as conn:
            claim = conn.execute("SELECT catalog.claim(%s)", (Jsonb(recipe),)).fetchone()[0]
            if args.get("abandon"):  # killed mid-download (a timeout): nothing stored, its own fail never runs
                return {"exit_code": 1, "stdout": "", "stderr": "killed: the call timed out"}
            if args.get("give_up"):  # gives its claim up before storing anything (the archive answered 404)
                conn.execute("SELECT catalog.fail(%s, %s)", (claim["recipe_hash"], "the archive answered 404"))
                return {"exit_code": 1, "stdout": "", "stderr": "the archive answered 404"}
            if args.get("retry_in_call"):  # gives its first claim up and retries in the same call
                conn.execute("SELECT catalog.fail(%s, %s)", (claim["recipe_hash"], "the archive answered 404"))
                claim = conn.execute("SELECT catalog.claim(%s)", (Jsonb(recipe),)).fetchone()[0]
            body = f"product of {args['subject']}".encode()
            folder = claim["recipe_hash"][:8] + (f".{claim['generation']}" if claim["generation"] > 1 else "")
            key = f"k/{args['subject']}/{folder}/out.dat"  # each production its own folder (storelib's layout)
            for r in inputs + ([args["aux"]] if args.get("aux") else []):  # `aux`: read, never a recipe input
                self.mine.get_object(Bucket=r["bucket"], Key=r["key"], VersionId=r["version_id"])["Body"].read()
            version = self.mine.put_object(Bucket="data", Key=key, Body=body, IfNoneMatch="*")["VersionId"]
            if args.get("commit") is False:  # dies before its commit: the claim stays, the bytes are stored
                return {"exit_code": 1, "stdout": key}
            conn.execute("SELECT catalog.commit(%s, %s, %s, %s)", (claim["recipe_hash"], Jsonb([{
                "store": "db", "bucket": "data", "key": key, "version_id": version, "sha256": sha(body),
                "size": len(body)}]), "0" * 40, "fp"))
        return {"exit_code": 1 if args.get("fail") or args.get("retry_in_call") else 0, "stdout": key}

    def later_run(self, tmp_path, name="later"):
        """A later run reading the same store: a fresh receipt store (no in-run writer to link)."""
        self.receipts = ReceiptStore(tmp_path / f"receipts-{name}")
        self.provider.receipts = self.receipts

    def call(self, kind, args):
        name = next(d["name"] for d in self.registry.tool_definitions() if self.registry.kind_for_function(d["name"]) == kind)
        out = asyncio.run(self.provider.execute(name, args))
        return out, (self.receipts.get(f"{UNIT}:r{len(self.receipts.receipts(kind='result'))}")
                     if out.receipt_call_id else None)

    def seed(self, key, body=b"seed bytes", bucket="data"):
        return self.admin.put_object(Bucket=bucket, Key=key, Body=body)["VersionId"]


@pytest.fixture
def world(tmp_path, make_store):
    made = World(tmp_path, make_store, buckets=["data", "synth"], synthetic_buckets=["synth"])
    yield made
    store_config.reset()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_a_calls_writes_and_pinned_reads_are_on_its_receipt_with_the_runtimes_hash(world):
    v0 = world.seed("k/s1/in.txt")
    out, receipt = world.call(MAKE, {"src": {"store": "db", "bucket": "data", "key": "k/s1/in.txt"},
                                     "key": "k/s1/h1/out.txt"})
    assert not out.is_error, out.text
    (written,) = receipt.writes
    assert (written.store, written.bucket, written.key, written.sha256, written.size) == (
        "db", "data", "k/s1/h1/out.txt", sha(b"product bytes"), len(b"product bytes"))
    assert written.declared and written.overwrote is None and not written.delete_marker
    (read,) = receipt.inputs
    assert read.basis == "object" and read.object.version_id == v0 and read.sha256 == sha(b"seed bytes")
    assert receipt.flags == []
    assert f"wrote db data/k/s1/h1/out.txt version {written.version_id}" in out.text
    # A later call reading that version names the call that wrote it as its parent.
    out, child = world.call(READ, {"src": {"store": "db", "bucket": "data", "key": "k/s1/h1/out.txt"}})
    assert child.inputs[0].receipt == receipt.handle and receipt.handle in child.parents


def test_an_overwrite_is_flagged_on_the_write(world):
    before = world.seed("k/s1/h1/out.txt", b"first")
    out, receipt = world.call(MAKE, {"src": {"store": "db", "bucket": "data", "key": "k/s1/h1/out.txt"},
                                     "key": "k/s1/h1/out.txt", "plain": True})
    (written,) = receipt.writes
    assert written.overwrote == before and written.sha256 == sha(b"product bytes")
    assert f"over version {before}" in out.text


def test_a_write_the_manifest_does_not_declare_is_flagged_and_propagates(world):
    out, receipt = world.call(SCRIBBLE, {"key": "k/s2/x.txt"})
    (written,) = receipt.writes
    assert not written.declared and "undeclared_write" in receipt.flags
    assert "does not name in writes" in out.text
    _out, child = world.call(READ, {"src": {"store": "db", "bucket": "data", "key": "k/s2/x.txt"}})
    assert "undeclared_write" in child.flags  # through its parent


def test_another_units_write_in_the_same_window_is_not_this_calls(world):
    world.during = lambda: world.other.put_object(Bucket="data", Key="k/s3/theirs.txt", Body=b"theirs")
    world.seed("k/s3/in.txt")
    _out, receipt = world.call(MAKE, {"src": {"store": "db", "bucket": "data", "key": "k/s3/in.txt"},
                                      "key": "k/s3/mine.txt"})
    assert [w.key for w in receipt.writes] == ["k/s3/mine.txt"] and receipt.flags == []


def test_a_removed_version_is_flagged(world):
    world.wide = _wide_key(world.store, world.credentials.principal)  # a role's policy denies it
    version = world.seed("k/s4/a.txt")
    out, receipt = world.call(ERASE, {"key": "k/s4/a.txt", "version": version})
    assert "undeclared_write" in receipt.flags and f"removed db data/k/s4/a.txt version {version}" in out.text


def test_a_path_into_a_store_folder_is_refused(world):
    out, receipt = world.call(OPEN, {"where": str(world.store.root / "data" / "k")})
    assert out.is_error and "inside the folders of the store db" in out.text and receipt is None
    assert world.sandbox.tool_calls == []


def test_a_version_the_store_does_not_hold_is_refused_before_the_call(world):
    world.seed("k/s5/in.txt")
    out, _ = world.call(READ, {"src": {"store": "db", "bucket": "data", "key": "k/s5/in.txt",
                                       "version_id": "01M73NH5GR487V5R0HX60BHKKN"}})
    assert out.is_error and "holds no readable version" in out.text and world.sandbox.tool_calls == []
    out, _ = world.call(READ, {"src": {"store": "db", "bucket": "data", "key": "k/s5/none.txt"}})
    assert out.is_error and "holds no object" in out.text and world.sandbox.tool_calls == []


def test_a_read_in_a_synthetic_bucket_marks_the_result(world):
    world.seed("k/s6/fixture.txt", bucket="synth")
    _out, receipt = world.call(READ, {"src": {"store": "db", "bucket": "synth", "key": "k/s6/fixture.txt"}})
    assert receipt.flags == ["synthetic"] and receipt.inputs[0].object.bucket == "synth"


def test_an_unpinned_read_leaves_the_result_unverified(world):
    world.wide = _wide_key(world.store, world.credentials.principal)  # a role's policy refuses it
    world.seed("k/s7/in.txt")
    out, receipt = world.call(READ, {"src": {"store": "db", "bucket": "data", "key": "k/s7/in.txt"},
                                     "unpinned": True})
    assert "unverified" in receipt.flags and "without a version the log names" in out.text


def test_bytes_changed_in_the_store_folder_leave_the_reader_unverified(world):
    world.seed("k/s8/in.txt")
    _out, made = world.call(MAKE, {"src": {"store": "db", "bucket": "data", "key": "k/s8/in.txt"},
                                   "key": "k/s8/out.txt"})
    (written,) = made.writes
    (world.store.root / "data" / "k" / "s8" / "out.txt").write_bytes(b"edited on disk")  # versitygw #2633
    out, child = world.call(READ, {"src": {"store": "db", "bucket": "data", "key": "k/s8/out.txt",
                                           "version_id": written.version_id}})
    assert "unverified" in child.flags and child.inputs == []  # the changed bytes fail the store's checksum
    assert "could not be hashed" in out.text


def test_a_read_whose_bytes_differ_from_what_its_writer_recorded_is_not_linked(tmp_path):
    """The runtime's own hash of a read disagrees with the hash its in-run writer recorded: no parent
    link, the reader marked unverified, a note naming both (``capture.receipt_call``)."""
    from auto_research.provenance.capture import receipt_call
    from auto_research.schemas.artifacts import InputFile, StoreObject

    store = ReceiptStore(tmp_path / "receipts")
    written = StoreObject(store="db", bucket="data", key="k/a.dat", version_id="V1", size=3, sha256="a" * 64)
    writer = store.mint(source=UNIT, kind="result", produced_by=MAKE, data="made", writes=[written])
    assert store.object_writer("db", "data", "k/a.dat", "V1").handle == writer.handle
    same = written.model_copy()
    linked = receipt_call(store, source=UNIT, produced_by=READ, args={}, text="read", failed=False,
                          reads=[InputFile(object=same, sha256=same.sha256, basis="object")], commit=RECORDED_COMMIT).result
    assert linked.parents == [writer.handle] and linked.flags == []
    changed = written.model_copy(update={"sha256": "b" * 64})
    out = receipt_call(store, source=UNIT, produced_by=READ, args={}, text="read", failed=False,
                       reads=[InputFile(object=changed, sha256=changed.sha256, basis="object")], commit=RECORDED_COMMIT)
    assert out.result.parents == [] and out.result.flags == ["unverified"]
    assert any("differs from what" in note and writer.handle in note for note in out.notes)


def test_a_bulk_delete_claims_no_other_units_write(world):
    world.seed("k/s11/old.txt")
    world.during = lambda: world.other.put_object(Bucket="data", Key="k/s11/theirs.txt", Body=b"theirs",
                                                  IfNoneMatch="*")
    _out, receipt = world.call(ERASE, {"key": "k/s11/old.txt", "version": "*"})
    assert all(w.key != "k/s11/theirs.txt" for w in receipt.writes)


def test_two_units_writing_one_key_in_one_window_leave_the_call_unverified(world):
    world.seed("k/s12/in.txt")
    world.during = lambda: world.other.put_object(Bucket="data", Key="k/s12/same.txt", Body=b"theirs")
    out, receipt = world.call(MAKE, {"src": {"store": "db", "bucket": "data", "key": "k/s12/in.txt"},
                                     "key": "k/s12/same.txt", "plain": True})
    assert receipt.writes == [] and "unverified" in receipt.flags and "written also by another key" in out.text


def test_a_log_line_this_reader_cannot_read_leaves_the_call_unverified(world):
    out, receipt = world.call(SCRIBBLE, {"key": "k/s13/a\nb.txt"})  # the key's newline splits its log line
    assert "unverified" in receipt.flags and "cannot read" in out.text


def test_a_store_without_a_read_record_takes_the_pinned_records_as_reads(world):
    v0 = world.seed("k/s9/in.txt")
    catalog = world.store  # the same catalog, reached as a remote store reaches its own (pins read it)
    remote = RemoteStore(name="db", kind="remote", endpoint=world.store.s3_endpoint, buckets=("data", "synth"),
                         catalog_dsn=f"host=127.0.0.1 port={catalog.ports.catalog} dbname={catalog.catalog.database} "
                                     f"user={catalog.catalog.admin_user}", admin_env=world.store.admin_env)
    world.provider.store_records = StoreRecords(agent=UNIT, run=RUN, writable=writable_area(["db"], [remote]),
                                                stores=[remote])
    world.provider.record_versions = world.provider.store_records.current_version
    _out, receipt = world.call(MAKE, {"src": {"store": "db", "bucket": "data", "key": "k/s9/in.txt"},
                                      "key": "k/s9/out.txt"})
    assert [i.object.version_id for i in receipt.inputs] == [v0]
    assert [w.key for w in receipt.writes] == ["k/s9/out.txt"]  # every listed change is the call's


# -- the access log, line by line (pure) -----------------------------------------------------------

_LINE = ("admin data [10/November/2026:15:23:54 -0600] 127.0.0.1 AKIAUNIT REQ1 s3_GetObject {key} {uri} "
         "200 - 0 0 0 0 - Boto3/1.43 ua/2.1 os/linux - HOST SigV4 - AuthHeader s3.us-east-1 - arn Yes")


def test_a_key_with_spaces_is_read_from_the_escaped_uri():
    line = parse_access_line(_LINE.format(key="a b/x.dat", uri="/data/a%20b/x.dat?versionId=V1"))
    assert (line.requester, line.bucket, line.key, line.version_id, line.status) == (
        "AKIAUNIT", "data", "a b/x.dat", "V1", 200)


def test_a_key_forging_another_uri_is_not_believed():
    forged = "x /data/other 200 - y"
    line = parse_access_line(_LINE.format(key=forged, uri="/data/x%20/data/other%20200%20-%20y?versionId=V2"))
    assert line.key == forged and line.version_id == "V2"


def test_a_bucket_request_has_no_key_and_a_header_is_no_request():
    line = parse_access_line(_LINE.format(key="-", uri="/data?delete"))
    assert line.key is None and line.parsed
    assert parse_access_line("log starts 2026-11-10 15:23:52 -0600 CST") is None


def test_an_object_input_renders_with_its_store_and_version():
    from auto_research.report.html import _store_step
    from auto_research.schemas.artifacts import InputFile, StoreObject

    obj = StoreObject(store="db", bucket="data", key="k/s/a.dat", version_id="V1", size=3, sha256="0" * 64)
    html = _store_step(InputFile(object=obj, sha256="0" * 64, basis="object"), full=True)
    assert "a.dat" in html and "data/k/s/a.dat" in html and "V1" in html


def test_no_obs_db_layout_rule_is_left_in_the_source():
    import auto_research

    src = os.path.dirname(auto_research.__file__)
    for folder in ("provenance", "store", "schemas"):
        for name in os.listdir(os.path.join(src, folder)):
            if name.endswith(".py"):
                text = open(os.path.join(src, folder, name), encoding="utf-8").read()
                for retired in ("catalog.json", "is_synthetic_path", "_catalog_entries", "hash_obsdb_entry"):
                    assert retired not in text, (name, retired)


def test_a_store_that_does_not_answer_before_the_call_is_a_run_incident(world):
    """D8 (main's ruling 2026-12-03): a stopped store refuses the connection, so the call window's
    opening listing is not answered once the client's attempts are spent: the store's outage, a run
    incident, and the call does not run. (A refusal the store answers stays the call's refusal:
    ``test_store_liveness.test_a_ci_store_marks_a_watched_call_its_store_did_not_answer[refused]``.)"""
    from auto_research.store.records import StoreUnreachable

    launch.stop(world.store)
    with pytest.raises(StoreUnreachable, match="did not list bucket"):
        world.call(SCRIBBLE, {"key": "k/s10/x.txt"})
    assert world.sandbox.tool_calls == []


def test_a_catalog_that_does_not_answer_before_the_call_is_a_run_incident(world, monkeypatch):
    """The call's window opens at the catalog's last event id: a catalog that still does not answer
    within ``store_catalog_retry_s`` (``store.catalog.connect``) is the store's outage, a run incident
    (row RC0's rule), and the call does not run. The catalog's address is the fake: a port nothing
    listens on."""
    from auto_research.harness.loop import RunIncident
    from auto_research.store import records as records_module
    from auto_research.store.records import StoreUnreachable
    from tests.test_store_servers import set_settings

    set_settings(store_catalog_retry_s=3, store_connect_timeout_s=1)
    real = records_module.StoreRecords._dsn

    def silent(self, store):
        return real(self, store).replace(f"port={world.store.ports.catalog}", "port=1")

    monkeypatch.setattr(records_module.StoreRecords, "_dsn", silent)
    started = time.monotonic()
    with pytest.raises(StoreUnreachable, match="catalog of store db did not answer"):
        world.call(SCRIBBLE, {"key": "k/s10b/x.txt"})
    assert issubclass(StoreUnreachable, RunIncident) and 3 * 0.9 <= time.monotonic() - started
    assert world.sandbox.tool_calls == []


def test_a_catalog_that_refuses_the_login_before_the_call_refuses_the_call(world, monkeypatch):
    """The call's window opens at the catalog's last event id: a catalog that answers with a refusal (a
    wrong password here; in a run an expired or revoked login) is the call's refusal (``StoreRecordError``,
    main's ruling 2026-12-03), at once, never retried and never a run incident; the call does not run."""
    from auto_research.store import records as records_module
    from tests.test_store_servers import set_settings

    set_settings(store_catalog_retry_s=30, store_connect_timeout_s=1)
    real = records_module.StoreRecords._dsn
    monkeypatch.setattr(records_module.StoreRecords, "_dsn", lambda self, store: real(self, store) + " password=wrong")
    started = time.monotonic()
    out, receipt = world.call(SCRIBBLE, {"key": "k/s10d/x.txt"})
    assert out.is_error and "refused the call's opening read" in out.text, out.text
    assert "state the store fault" in out.text, out.text
    assert time.monotonic() - started < 10 and receipt is None and world.sandbox.tool_calls == []


@pytest.mark.parametrize("ending", ["terminated", "timed_out"])
def test_a_catalog_statement_did_not_answer_only_when_psycopg_marks_its_connection_broken(world, ending):
    """User ruling 2026-12-03 (the wheels' own signals): a record check (``StoreRecords.retired``) whose
    statement ends with its connection broken (``terminated``: its backend ended, 57P01) is the store's
    outage, ``StoreUnreachable``; one the server ended itself with the connection intact (``timed_out``:
    the check's own ``statement_timeout``, 57014) is the server's answer, raised as psycopg's own error.
    The statement is held behind a lock another session takes on ``catalog.retired_object``, the table the
    check reads (coordinator's call C1: a retire moves its versions there)."""
    import psycopg

    from auto_research.store.records import StoreUnreachable
    from tests.test_store_servers import ended_while_it_waits_on

    with ended_while_it_waits_on(world.store, "catalog.retired_object", end=ending == "terminated"):
        with pytest.raises(StoreUnreachable if ending == "terminated" else psycopg.errors.QueryCanceled):
            world.records.retired("db", "data", "k/s10e/x.txt")


def test_a_catalog_whose_connection_breaks_at_the_calls_opening_read_is_a_run_incident(world):
    """Review F4 (a): the call window's opening read (``_last_events``) whose statement ends with its
    connection broken (its backend terminated while it waits on a lock another session holds on
    ``catalog.event``) is the store's outage, ``StoreUnreachable``, and the call does not run."""
    from auto_research.store.records import StoreUnreachable
    from tests.test_store_servers import ended_while_it_waits_on

    with ended_while_it_waits_on(world.store, "catalog.event"):
        with pytest.raises(StoreUnreachable, match="stopped answering"):
            world.call(SCRIBBLE, {"key": "k/s10f/x.txt"})
    assert world.sandbox.tool_calls == []


# -- flags across runs (the catalog's product_flag) -------------------------------------------------


def _flags_of(world, recipe_hash):
    async def read():
        import psycopg

        async with await psycopg.AsyncConnection.connect(world.store.admin_dsn(), autocommit=True) as conn:
            return await catalog.product_flags(conn, recipe_hash)

    return asyncio.run(read())


def _product_of(world, key):
    import psycopg

    with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:
        return conn.execute("SELECT recipe_hash FROM catalog.object WHERE key = %s", (key,)).fetchone()[0]


def test_a_flagged_calls_product_carries_its_flags_into_a_later_run(world, tmp_path):
    out, receipt = world.call(PRODUCE, {"subject": "s20", "fail": True})
    assert receipt.flags == ["failed"]
    key = receipt.writes[0].key
    stamped = _flags_of(world, _product_of(world, key))
    assert [(f["flag"], f["receipt"]) for f in stamped] == [("failed", f"{RUN}/{receipt.handle}")]
    assert stamped[0]["stamped_by"] == world.reconciler.principal  # the runtime's reconciler login
    clean_out, clean = world.call(PRODUCE, {"subject": "s21"})
    assert clean.flags == [] and _flags_of(world, _product_of(world, clean.writes[0].key)) == []

    world.later_run(tmp_path)
    out, reader = world.call(READ, {"src": {"store": "db", "bucket": "data", "key": key}})
    assert "failed" in reader.flags and reader.parents == []  # carried by the catalog, not a link
    assert "carries failed" in out.text


def test_an_ancestors_flag_reaches_a_reader_through_the_recipe(world, tmp_path):
    _out, first = world.call(PRODUCE, {"subject": "s22"})
    (made,) = first.writes
    _out, second = world.call(PRODUCE, {"subject": "s23", "src": {"store": "db", "bucket": "data", "key": made.key}})
    assert second.flags == []

    async def stamp():
        import psycopg

        async with await psycopg.AsyncConnection.connect(world.reconciler.dsn(), autocommit=True) as conn:
            return await catalog.stamp_flags(conn, _product_of(world, made.key), ["unverified"], "later/finding", 1)

    assert asyncio.run(stamp()) == 1
    world.later_run(tmp_path)
    _out, reader = world.call(READ, {"src": {"store": "db", "bucket": "data", "key": second.writes[0].key}})
    assert reader.flags == ["unverified"]


def test_only_the_reconciler_stamps_and_a_stamp_is_checked(world):
    import psycopg

    _out, receipt = world.call(PRODUCE, {"subject": "s24"})
    recipe_hash = _product_of(world, receipt.writes[0].key)
    with psycopg.connect(world.credentials.dsn(), autocommit=True) as conn:  # the unit's producer login
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT catalog.stamp_flags(%s, %s, %s, 1)", (recipe_hash, ["failed"], "r/x"))
    with psycopg.connect(world.reconciler.dsn(), autocommit=True) as conn:
        assert conn.execute("SELECT catalog.stamp_flags(%s, %s, %s, 1)", (recipe_hash, ["failed", "failed"], "r/x")
                            ).fetchone()[0] == 1
        assert conn.execute("SELECT catalog.stamp_flags(%s, %s, %s, 1)", (recipe_hash, ["failed"], "r/x")
                            ).fetchone()[0] == 0  # once per (product, flag, receipt)
        for flags, receipt, said in ((["fine"], "r/x", "flags are one or more"), ([], "r/x", "flags are one or more"),
                                     (["failed"], "", "name the receipt")):
            with pytest.raises(psycopg.errors.InvalidParameterValue, match=said):
                conn.execute("SELECT catalog.stamp_flags(%s, %s, %s, 1)", (recipe_hash, flags, receipt))
        with pytest.raises(psycopg.errors.InvalidParameterValue, match="no product"):
            conn.execute("SELECT catalog.stamp_flags(%s, %s, %s, 1)", ("0" * 64, ["failed"], "r/x"))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM catalog.product_flag")


def test_a_product_stored_but_never_committed_is_stamped_through_its_claim(world):
    """A tool that dies between its PUT and its commit: no object row records the write, but the
    unit's claim in the call's window names the product, so its generation is stamped; the call's end
    gives the claim up (G3), at the same generation, its stamp unchanged."""
    _out, receipt = world.call(PRODUCE, {"subject": "s25", "commit": False})
    assert "failed" in receipt.flags
    import psycopg

    with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:
        (recipe_hash, state, generation), = conn.execute(
            "SELECT recipe_hash, state, generation FROM catalog.product WHERE recipe->>'subject' = 's25'").fetchall()
    assert (state, generation) == ("failed", 1)
    assert [(f["flag"], f["generation"]) for f in _flags_of(world, recipe_hash)] == [("failed", 1)]


def test_a_calls_claim_is_found_by_its_event_id_whatever_its_recorded_time(world, monkeypatch):
    """The call's window in the catalog's event log is a range of event ids, never of clock times: a claim
    recorded as made before the call (a backward clock step, user ruling 2026-11-30) still names its
    product, so the flag of the call that stored it is stamped there."""
    import psycopg

    from auto_research.store import records as records_module

    original = records_module.StoreRecords._stamp

    def after_a_step_back(self, *args):
        with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:
            with conn.transaction():
                conn.execute("SET LOCAL session_replication_role = replica")  # the event log is append-only
                conn.execute("UPDATE catalog.event SET at = at - interval '1 hour'")
        return original(self, *args)

    monkeypatch.setattr(records_module.StoreRecords, "_stamp", after_a_step_back)
    _out, receipt = world.call(PRODUCE, {"subject": "s25b", "commit": False})
    assert "failed" in receipt.flags
    with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:
        (recipe_hash, state), = conn.execute(
            "SELECT recipe_hash, state FROM catalog.product WHERE recipe->>'subject' = 's25b'").fetchall()
    assert state == "failed" and [f["flag"] for f in _flags_of(world, recipe_hash)] == ["failed"]  # given up (G3)


def test_a_retried_claim_that_dies_before_its_commit_is_stamped_through_it(world):
    """Review (recency) F2: the window finds every claim kind, so a retry of a failed recipe that stores
    and dies before its commit carries its call's flag."""
    import psycopg
    from psycopg.types.json import Jsonb

    recipe = {"kind": "k", "subject": "s25c", "tool": PRODUCE, "algorithm_version": "1", "settings": {}, "inputs": []}
    with psycopg.connect(world.credentials.dsn(), autocommit=True) as conn:  # an earlier attempt gave up
        h = conn.execute("SELECT catalog.claim(%s)", (Jsonb(recipe),)).fetchone()[0]["recipe_hash"]
        conn.execute("SELECT catalog.fail(%s, %s)", (h, "an earlier attempt"))
    _out, receipt = world.call(PRODUCE, {"subject": "s25c", "commit": False})
    assert "failed" in receipt.flags
    with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM catalog.event WHERE recipe_hash = %s AND action = 'claim.retry'",
                            (h,)).fetchone()[0] == 1
    assert [(f["flag"], f["generation"]) for f in _flags_of(world, h)] == [("failed", 2)]
    assert _state_of(world, h) == "failed"  # the call's end gave its claim up (G3), at generation 2


@pytest.mark.parametrize("silent_at_close", [True, False], ids=["unclosed", "closed"])
def test_a_window_the_catalog_did_not_close_reaches_no_later_call(world, monkeypatch, silent_at_close):
    """Review (recency) F1: a stamp retried after the next call searches only its own window: up to the
    id read at its close, or, when the catalog was silent then, no events at all; so the next call's
    product never carries this call's flag. The catalog's silence at the close spends its retry budget
    (``store_catalog_retry_s``), which this test does not bound: set short through production's
    settings, as its neighbours do (row TT), and put back after."""
    import yaml

    from auto_research.config_paths import orchestration_yaml
    from auto_research.store import records as records_module
    from tests.test_store_servers import set_settings

    before = (yaml.safe_load(orchestration_yaml().read_text()) or {}).get("store_catalog_retry_s", 30)
    set_settings(store_catalog_retry_s=3)

    real_last, real_stamp = records_module.StoreRecords._last_events, records_module.StoreRecords._stamp
    real_dsn, seen = records_module.StoreRecords._dsn, {"closed": False, "stamps": 0}

    def silent_once_at_close(self, io=None):
        if io is None or seen["closed"] or not silent_at_close:
            return real_last(self, io)
        seen["closed"] = True
        monkeypatch.setattr(records_module.StoreRecords, "_dsn", lambda s, store: real_dsn(s, store).replace(
            f"port={world.store.ports.catalog}", "port=1"))
        try:
            return real_last(self, io)
        finally:
            monkeypatch.setattr(records_module.StoreRecords, "_dsn", real_dsn)

    def first_stamp_fails(self, *args):
        seen["stamps"] += 1
        if seen["stamps"] == 1:
            raise OSError("catalog away")
        return real_stamp(self, *args)

    monkeypatch.setattr(records_module.StoreRecords, "_last_events", silent_once_at_close)
    monkeypatch.setattr(records_module.StoreRecords, "_stamp", first_stamp_fails)
    try:
        out, first = world.call(PRODUCE, {"subject": f"s25d{silent_at_close}", "fail": True})
        assert ("unverified" in first.flags and "objects only" in out.text) is silent_at_close
        _out, second = world.call(PRODUCE, {"subject": f"s25e{silent_at_close}"})  # a clean call; the pending stamp lands here
        assert _flags_of(world, _product_of(world, second.writes[0].key)) == []
    finally:
        set_settings(store_catalog_retry_s=before)


def test_a_stamp_that_cannot_reach_the_catalog_is_retried_with_the_next_call(world, monkeypatch):
    from auto_research.store import records as records_module

    calls = []
    original = records_module.StoreRecords._stamp

    def flaky(self, *args):
        calls.append(args)
        if len(calls) == 1:
            raise OSError("catalog away")
        return original(self, *args)

    monkeypatch.setattr(records_module.StoreRecords, "_stamp", flaky)
    out, failed = world.call(PRODUCE, {"subject": "s26", "fail": True})
    assert "could not be stamped" in out.text and _flags_of(world, _product_of(world, failed.writes[0].key)) == []
    world.call(PRODUCE, {"subject": "s27"})  # an unflagged call: the pending stamp lands here
    assert [f["flag"] for f in _flags_of(world, _product_of(world, failed.writes[0].key))] == ["failed"]


def test_product_flags_are_append_only_even_for_the_owner(world):
    import psycopg

    _out, receipt = world.call(PRODUCE, {"subject": "s28", "fail": True})
    with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:  # the cluster's superuser
        for statement in ("UPDATE catalog.product_flag SET flag = 'failed'", "DELETE FROM catalog.product_flag",
                          "TRUNCATE catalog.product_flag"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege, match="append-only"):
                conn.execute(statement)


def test_the_human_clears_a_flag_and_readers_stop_carrying_it_and_the_runtime_cannot(world, tmp_path, capsys):
    import psycopg

    from auto_research.store.__main__ import main

    _out, made = world.call(PRODUCE, {"subject": "s29", "fail": True})
    key = made.writes[0].key
    recipe_hash = _product_of(world, key)
    secret = tmp_path / "human.pw"  # the human's own file; no .env or runtime process holds it
    secret.write_text("a human secret\n")
    secret.chmod(0o600)
    with pytest.raises(SystemExit, match="password authentication failed"):  # made without a password
        main(["clear-flag", "--store", "db", "--recipe", recipe_hash, "--flag", "failed", "--reason", "x",
              "--password-file", str(secret)])
    main(["human-password", "--store", "db", "--password-file", str(secret)])
    pw = ["--password-file", str(secret)]
    with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:  # the runtime's superuser admin
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="human's own login"):
            conn.execute("SELECT catalog.clear_flag(%s, 'failed', 'looks fine')", (recipe_hash,))
    with psycopg.connect(world.reconciler.dsn(), autocommit=True) as conn:  # the runtime's login
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT catalog.clear_flag(%s, 'failed', 'looks fine')", (recipe_hash,))
    with psycopg.connect(world.credentials.dsn(), autocommit=True) as conn:  # the unit's producer login
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT catalog.clear_flag(%s, 'failed', 'looks fine')", (recipe_hash,))
    with pytest.raises(SystemExit, match="carries no live flag unverified"):
        main(["clear-flag", "--store", "db", "--recipe", recipe_hash, "--flag", "unverified", "--reason", "x", *pw])
    with pytest.raises(SystemExit, match="no product"):
        main(["clear-flag", "--store", "db", "--recipe", "0" * 64, "--flag", "failed", "--reason", "x", *pw])
    with pytest.raises(SystemExit):
        main(["clear-flag", "--store", "db", "--recipe", recipe_hash, "--flag", "failed", "--reason", "  ", *pw])
    with psycopg.connect(world.reconciler.dsn(), autocommit=True) as conn:  # a second receipt's stamp
        conn.execute("SELECT catalog.stamp_flags(%s, %s, %s, 1)", (recipe_hash, ["failed"], "run-2/analyst_worker_1:r2"))
    capsys.readouterr()
    main(["clear-flag", "--store", "db", "--recipe", recipe_hash, "--flag", "failed",
          "--reason", "the tool exited 1 after a good commit", *pw])
    printed = capsys.readouterr().out
    assert f"{RUN}/{made.handle}, run-2/analyst_worker_1:r2" in printed and "products made from this one" in printed
    history = _flags_of(world, recipe_hash)
    assert [(f["action"], f["flag"]) for f in history] == [("stamp", "failed"), ("stamp", "failed"), ("cleared", "failed")]
    assert history[2]["stamped_by"] == "ar_human"  # who: the human's own login
    assert history[2]["reason"] == "the tool exited 1 after a good commit"
    world.later_run(tmp_path)
    _out, reader = world.call(READ, {"src": {"store": "db", "bucket": "data", "key": key}})
    assert reader.flags == []
    with psycopg.connect(world.reconciler.dsn(), autocommit=True) as conn:
        # A retry of a stamp already cleared adds nothing; a stamp from another receipt is live again.
        assert conn.execute("SELECT catalog.stamp_flags(%s, %s, %s, 1)",
                            (recipe_hash, ["failed"], f"{RUN}/{made.handle}")).fetchone()[0] == 0
        assert conn.execute("SELECT flag FROM catalog.live_flag WHERE recipe_hash = %s", (recipe_hash,)).fetchall() == []
        conn.execute("SELECT catalog.stamp_flags(%s, %s, %s, 1)", (recipe_hash, ["failed"], "run-3/analyst_worker_0:r1"))
        assert conn.execute("SELECT flag FROM catalog.live_flag WHERE recipe_hash = %s",
                            (recipe_hash,)).fetchall() == [("failed",)]


def test_carried_flags_are_not_stamped_and_a_clear_upstream_reaches_the_descendants(world, tmp_path):
    """Ruling 11-10: a call stamps on its products only the flags it earned itself; what it carried
    from an ancestor stays derived through ancestry, so clearing the ancestor clears its descendants."""
    from auto_research.store.__main__ import main

    _out, parent = world.call(PRODUCE, {"subject": "s30", "fail": True})
    parent_key = parent.writes[0].key
    world.later_run(tmp_path)
    _out, child = world.call(PRODUCE, {"subject": "s31", "src": {"store": "db", "bucket": "data", "key": parent_key}})
    assert "failed" in child.flags  # the receipt shows what it carried
    assert _flags_of(world, _product_of(world, child.writes[0].key)) == []  # but stamps nothing it carried
    _out, reader = world.call(READ, {"src": {"store": "db", "bucket": "data", "key": child.writes[0].key}})
    assert reader.flags == ["failed"]  # derived through the child's recipe input
    secret = tmp_path / "human.pw"
    secret.write_text("another secret\n")
    secret.chmod(0o600)
    main(["human-password", "--store", "db", "--password-file", str(secret)])
    main(["clear-flag", "--store", "db", "--recipe", _product_of(world, parent_key), "--flag", "failed",
          "--reason", "the parent's exit 1 came after a good commit", "--password-file", str(secret)])
    world.later_run(tmp_path, "after-clear")  # receipts already minted keep what they carried
    _out, again = world.call(READ, {"src": {"store": "db", "bucket": "data", "key": child.writes[0].key}})
    assert again.flags == []


def test_the_humans_pointer_override_runs_as_its_own_login(world, tmp_path):
    import psycopg

    from auto_research.store.__main__ import main

    _out, made = world.call(PRODUCE, {"subject": "s32"})
    recipe_hash = _product_of(world, made.writes[0].key)
    with psycopg.connect(world.reconciler.dsn(), autocommit=True) as conn:
        conn.execute("SELECT catalog.verify(%s)", (recipe_hash,))
    secret = tmp_path / "human.pw"
    secret.write_text("override secret\n")
    secret.chmod(0o600)
    main(["human-password", "--store", "db", "--password-file", str(secret)])
    main(["move-current", "--store", "db", "--bucket", "data", "--kind", "k", "--subject", "s32", "--recipe", recipe_hash,
          "--reason", "checked by hand", "--password-file", str(secret)])
    with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:
        moved_by, = conn.execute("SELECT moved_by FROM catalog.current WHERE bucket = 'data' AND kind = 'k' AND subject = 's32'").fetchone()
    assert moved_by == "ar_human"


def test_a_carried_flag_no_recipe_input_yields_is_stamped(world, tmp_path):
    """A read that is no recipe input (a calibration, a choice of settings) leaves no ancestry to derive
    its flag from, so the product is stamped with it."""
    _out, flagged = world.call(PRODUCE, {"subject": "s33", "fail": True})
    world.later_run(tmp_path)
    _out, child = world.call(PRODUCE, {"subject": "s34", "aux": {"store": "db", "bucket": "data",
                                                                  "key": flagged.writes[0].key}})
    stamped = _flags_of(world, _product_of(world, child.writes[0].key))
    assert [f["flag"] for f in stamped] == ["failed"]


def test_the_runtimes_superuser_cannot_act_as_the_human(world, tmp_path):
    import psycopg

    _out, made = world.call(PRODUCE, {"subject": "s35", "fail": True})
    recipe_hash = _product_of(world, made.writes[0].key)
    with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:
        conn.execute("SET SESSION AUTHORIZATION ar_human")  # an impersonation the superuser can make
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="not the human's own login"):
            conn.execute("SELECT catalog.clear_flag(%s, 'failed', 'x')", (recipe_hash,))


def test_the_human_password_file_is_the_humans_only_and_keeps_no_line_ending(world, tmp_path):
    from auto_research.store.__main__ import main

    secret = tmp_path / "human.pw"
    secret.write_text("windows secret\r\n")
    with pytest.raises(SystemExit, match="readable by others"):
        main(["human-password", "--store", "db", "--password-file", str(secret)])
    secret.chmod(0o600)
    main(["human-password", "--store", "db", "--password-file", str(secret)])
    import psycopg

    from auto_research.store.__main__ import _human_dsn

    with psycopg.connect(_human_dsn(world.store, "windows secret"), autocommit=True) as conn:
        assert conn.execute("SELECT session_user").fetchone()[0] == "ar_human"


def test_the_humans_login_is_made_again_on_an_existing_catalog_and_no_other_login_joins_owner(world):
    import psycopg

    from auto_research.store import catalog as catalog_module

    with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:
        conn.execute("DROP ROLE ar_human")
    asyncio.run(catalog_module.apply_schema(world.store.admin_dsn()))
    asyncio.run(catalog_module.check_schema(world.store.admin_dsn()))
    with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:
        conn.execute("CREATE ROLE sneaky LOGIN IN ROLE owner")
    try:
        with pytest.raises(catalog_module.CatalogError, match="login sneaky is in owner"):
            asyncio.run(catalog_module.check_schema(world.store.admin_dsn()))
    finally:
        with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:
            conn.execute("DROP ROLE sneaky")


# ---------------------------------------------------------------- the reviewer retires (module retire)

#: Who retires in these tests: the run's reviewer (``catalog.retire``'s ``unit``).
REVIEWER = "reviewer"


def _record(obj) -> dict:
    return {"store": obj.store, "bucket": obj.bucket, "key": obj.key, "version_id": obj.version_id}


def _unit_retire(world, recipe_hash: str, reason: str = "frees space"):
    """A unit's retire through the shared core (``store.retire.retire_product``), as the runtime's
    reconciler login acting for the reviewer."""
    import psycopg

    from auto_research.store import retire as store_retire

    async def go():
        async with await psycopg.AsyncConnection.connect(world.reconciler.dsn(), autocommit=True) as conn:
            return await store_retire.retire_product(world.store, recipe_hash, reason, conn=conn,
                                                     unit={"run": RUN, "instance": REVIEWER})
    return asyncio.run(go())


def _set_config(**values) -> None:
    """Change settings in the ``orchestration.yaml`` this process reads (read at each use)."""
    import yaml

    from auto_research.config_paths import CONFIG_DIR_ENV

    path = __import__("pathlib").Path(os.environ[CONFIG_DIR_ENV]) / "orchestration.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data.update(values)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def test_a_version_a_unit_retired_is_refused_naming_the_unit_and_made_again_by_the_same_tool(world):
    """User ruling Q1: a read of a version the reviewer retired is refused in the store's words, naming
    the unit and its run and saying the product can be made again; the tool that made it makes it again
    (a new production of the same recipe), which reads like any product."""
    from datetime import UTC, datetime

    from auto_research.store.records import RetiredText

    _out, made = world.call(PRODUCE, {"subject": "s40"})
    (obj,) = made.writes
    recipe_hash = _product_of(world, obj.key)
    done = _unit_retire(world, recipe_hash)
    assert done.recipe_hash == recipe_hash and not done.left
    today = datetime.now(UTC).date().isoformat()
    problem = world.records.version_problem("data", _record(obj))
    assert isinstance(problem, RetiredText)
    assert problem.startswith(f"argument data: db data/{obj.key} version {obj.version_id} was retired by "
                              f"{REVIEWER} of run {RUN} on {today}: frees space; make it again with the tool "
                              "that made it"), problem
    _out, again = world.call(PRODUCE, {"subject": "s40"})
    assert not again.flags
    (fresh,) = again.writes
    assert _product_of(world, fresh.key) == recipe_hash and fresh.version_id != obj.version_id
    assert world.records.version_problem("data", _record(fresh)) is None


def test_a_retired_ancestors_flag_still_reaches_a_reader_through_the_recipe(world, tmp_path):
    """A unit's retire moves the ancestor's rows out of ``catalog.object``; a reader of its descendant
    still carries the ancestor's live flag (the lineage reads the retired versions too)."""
    _out, first = world.call(PRODUCE, {"subject": "s41"})
    (made,) = first.writes
    _out, second = world.call(PRODUCE, {"subject": "s42", "src": _record(made)})

    async def stamp():
        import psycopg

        async with await psycopg.AsyncConnection.connect(world.reconciler.dsn(), autocommit=True) as conn:
            return await catalog.stamp_flags(conn, _product_of(world, made.key), ["unverified"], "later/finding", 1)

    ancestor = _product_of(world, made.key)
    assert asyncio.run(stamp()) == 1
    _unit_retire(world, ancestor)
    world.later_run(tmp_path)
    _out, reader = world.call(READ, {"src": _record(second.writes[0])})
    assert reader.flags == ["unverified"]


# -- a flag counts at the generation it was stamped at (module flag_generation) --------------------

def _subject_product(world, subject: str) -> str:
    import psycopg

    with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:
        return conn.execute("SELECT recipe_hash FROM catalog.product WHERE recipe->>'subject' = %s",
                            (subject,)).fetchone()[0]


def test_s7_two_failed_generations_leave_the_third_that_committed_clean(world, tmp_path):
    """Step 7 (2026-12-17): acquire gave up twice (the archive answered 404, nothing stored), each call
    stamped ``failed`` through its claim; a third generation committed. A later read of it, and of a
    product made from it, carries no flag; each failed generation keeps its own stamp."""
    for _ in range(2):
        _out, gave_up = world.call(PRODUCE, {"subject": "s7", "give_up": True})
        assert gave_up.flags == ["failed"] and gave_up.writes == []
    _out, made = world.call(PRODUCE, {"subject": "s7"})
    assert made.flags == []
    (obj,) = made.writes
    world.later_run(tmp_path)
    _out, reader = world.call(READ, {"src": _record(obj)})
    assert reader.flags == []
    _out, child = world.call(PRODUCE, {"subject": "s7-child", "src": _record(obj)})
    assert child.flags == []
    world.later_run(tmp_path, "after-child")
    _out, child_reader = world.call(READ, {"src": _record(child.writes[0])})
    assert child_reader.flags == []
    recipe_hash = _product_of(world, obj.key)
    assert [(f["action"], f["flag"], f["generation"]) for f in _flags_of(world, recipe_hash)] == [
        ("stamp", "failed", 1), ("stamp", "failed", 2)]


def test_an_orphan_adopted_at_its_failed_generation_still_carries_the_flag(world, tmp_path):
    """Guard (flag_generation): a production that stored its bytes and died before its commit is stamped
    ``failed`` through its claim, at that generation; the reconciler adopting the orphan records it at
    the same generation (``adopt_orphan`` checks it), so a read of the adopted bytes carries the flag.
    Generation 2 (review F2): the first production gave up outside any call, so nothing is stamped on
    generation 1 and an adopted row recorded at any other generation would read clean. The runtime dies
    at the call's close before it gives the claim up (G3), which leaves the claim to adoption."""
    import psycopg
    from psycopg.types.json import Jsonb

    recipe = {"kind": "k", "subject": "s7-orphan", "tool": PRODUCE, "algorithm_version": "1", "settings": {},
              "inputs": []}
    with psycopg.connect(world.credentials.dsn(), autocommit=True) as conn:  # an earlier attempt gave up
        h = conn.execute("SELECT catalog.claim(%s)", (Jsonb(recipe),)).fetchone()[0]["recipe_hash"]
        conn.execute("SELECT catalog.fail(%s, %s)", (h, "an earlier attempt"))
    with pytest.MonkeyPatch.context() as runtime_died:
        _release_fails_at_the_first_close(runtime_died, "the runtime died before the release")
        _out, died = world.call(PRODUCE, {"subject": "s7-orphan", "commit": False})
    assert "failed" in died.flags and _state_of(world, h) == "claimed"
    (obj,) = died.writes
    recipe_hash = _subject_product(world, "s7-orphan")
    with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:  # the lease runs out (the clock)
        owner = conn.execute("UPDATE catalog.product SET lease_until = clock_timestamp() - interval '1 second' "
                             "WHERE recipe_hash = %s RETURNING owner", (recipe_hash,)).fetchone()[0]
    body = b"product of s7-orphan"

    async def adopt():
        async with await psycopg.AsyncConnection.connect(world.reconciler.dsn(), autocommit=True) as conn:
            return await catalog.adopt_orphan(
                conn, recipe_hash, [{**_record(obj), "sha256": sha(body), "size": len(body)}],
                toolkit_commit="0" * 40, env_fingerprint="fp", producer=owner, reason="an orphan", generation=2)

    assert asyncio.run(adopt())["status"] == "committed"
    assert [(f["flag"], f["generation"]) for f in _flags_of(world, recipe_hash)] == [("failed", 2)]
    world.later_run(tmp_path)
    _out, reader = world.call(READ, {"src": _record(obj)})
    assert "failed" in reader.flags


def test_a_call_that_gives_up_and_retries_stamps_both_generations_it_made(world):
    """Review F2: one call's window holds two productions of one recipe (it gave the first up and
    retried); the call failed, so its flag is stamped on each generation it made."""
    _out, made = world.call(PRODUCE, {"subject": "s7-twice", "retry_in_call": True})
    assert "failed" in made.flags
    recipe_hash = _product_of(world, made.writes[0].key)
    assert [(f["flag"], f["generation"]) for f in _flags_of(world, recipe_hash)] == [("failed", 1), ("failed", 2)]


def _parent_made_again(world):
    """A parent committed by a call that then failed (``failed`` stamped at generation 1), a child made
    from that version, the parent retired by a unit and made again cleanly at generation 2."""
    _out, first = world.call(PRODUCE, {"subject": "s7-parent", "fail": True})
    (parent,) = first.writes
    _out, child = world.call(PRODUCE, {"subject": "s7-kid", "src": _record(parent)})
    _unit_retire(world, _product_of(world, parent.key))
    _out, again = world.call(PRODUCE, {"subject": "s7-parent"})
    assert again.flags == []
    return child.writes[0], again.writes[0]


def test_a_flagged_generations_descendant_keeps_the_flag_after_the_ancestor_is_made_again(world, tmp_path):
    """Guard (flag_generation): a child made from the parent's flagged generation carries that
    generation's flag through its recipe input, whatever generation the parent is at now."""
    child, _again = _parent_made_again(world)
    world.later_run(tmp_path)
    _out, reader = world.call(READ, {"src": _record(child)})
    assert "failed" in reader.flags


def test_a_product_made_again_after_a_flagged_generation_reads_clean(world, tmp_path):
    """The parent's new generation was made by a clean call: a read of it carries nothing of the
    flagged generation a unit retired."""
    _child, again = _parent_made_again(world)
    world.later_run(tmp_path)
    _out, reader = world.call(READ, {"src": _record(again)})
    assert reader.flags == []


def test_a_stamp_delayed_past_the_retry_lands_on_the_generation_that_failed(world, monkeypatch, tmp_path):
    """A failed call's stamp that cannot reach the catalog is retried after the next call; when that call
    is the retry that committed, the delayed stamp still names the generation that failed (the call's own
    window), so the retry's bytes read clean."""
    from auto_research.store import records as records_module

    original, calls = records_module.StoreRecords._stamp, []

    def flaky(self, *args):
        calls.append(args)
        if len(calls) == 1:
            raise OSError("catalog away")
        return original(self, *args)

    monkeypatch.setattr(records_module.StoreRecords, "_stamp", flaky)
    out, gave_up = world.call(PRODUCE, {"subject": "s7-late", "give_up": True})
    assert "could not be stamped" in out.text
    _out, made = world.call(PRODUCE, {"subject": "s7-late"})  # the retry commits; the pending stamp lands here
    (obj,) = made.writes
    world.later_run(tmp_path)
    _out, reader = world.call(READ, {"src": _record(obj)})
    assert reader.flags == []
    assert [(f["flag"], f["generation"]) for f in _flags_of(world, _product_of(world, obj.key))] == [("failed", 1)]



# -- a claim does not outlive the call that opened it (flag_generation G3) ------------------------

def _events_of(world, recipe_hash: str) -> list[tuple]:
    import psycopg

    with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:
        return [tuple(r) for r in conn.execute(
            "SELECT action, actor, detail->>'reason' FROM catalog.event WHERE recipe_hash = %s ORDER BY id",
            (recipe_hash,)).fetchall()]


def test_a_claim_left_live_by_a_killed_call_is_given_up_so_the_retry_reads_clean(world, tmp_path):
    """Step 7 by renewal (review F1): a call killed mid-download leaves its claim live (the helper's own
    fail never runs) and its ``failed`` stamped on that generation. Left live, the retry within the lease
    renews the same generation, so its clean commit reads ``failed``. The call's end gives the claim up
    as the unit's own login, so the retry is a new generation and reads clean."""
    _out, killed = world.call(PRODUCE, {"subject": "s7-renew", "abandon": True})
    assert killed.flags == ["failed"] and killed.writes == []
    _out, made = world.call(PRODUCE, {"subject": "s7-renew"})
    (obj,) = made.writes
    world.later_run(tmp_path)
    _out, reader = world.call(READ, {"src": _record(obj)})
    assert reader.flags == []
    recipe_hash = _product_of(world, obj.key)
    actions = _events_of(world, recipe_hash)
    assert ("fail", world.credentials.principal, "the call that claimed it ended without a commit") in actions
    assert [a for a, *_ in actions if a.startswith("claim")] == ["claim", "claim.retry"]
    assert [(f["flag"], f["generation"]) for f in _flags_of(world, recipe_hash)] == [("failed", 1)]


def test_a_call_that_committed_leaves_its_product_committed(world):
    """Guard (G3): only a claim still held is given up; a call that committed, and one that committed and
    then exited 1, leave their products committed with no fail event."""
    for subject, args in (("s7-kept", {}), ("s7-kept-exit", {"fail": True})):
        _out, made = world.call(PRODUCE, {"subject": subject, **args})
        recipe_hash = _product_of(world, made.writes[0].key)
        assert _state_of(world, recipe_hash) == "committed"
        assert "fail" not in [a for a, *_ in _events_of(world, recipe_hash)]


def _release_fails_at_the_first_close(patcher, why: str = "catalog away") -> None:
    """Production's ``StoreRecords._release``, except at the first call's close (its second run: the
    first is that call's open), where it raises once: the catalog away, or the runtime dead, then."""
    from auto_research.store import records as records_module

    original, runs = records_module.StoreRecords._release, []

    def fails_once(self):
        runs.append(1)
        if len(runs) == 2:
            raise OSError(why)
        return original(self)

    patcher.setattr(records_module.StoreRecords, "_release", fails_once)


def test_a_release_the_catalog_cannot_record_is_retried_after_the_next_call(world, monkeypatch):
    """A claim the catalog could not give up at the call's end is named in the call's text and given up
    by the unit's next call, never dropped."""
    _release_fails_at_the_first_close(monkeypatch)
    out, _killed = world.call(PRODUCE, {"subject": "s7-away", "abandon": True})
    assert "could not be given up" in out.text
    recipe_hash = _subject_product(world, "s7-away")
    assert _state_of(world, recipe_hash) == "claimed"
    world.call(PRODUCE, {"subject": "s7-away-next"})
    assert _state_of(world, recipe_hash) == "failed"


def test_a_retry_after_a_release_the_catalog_could_not_record_reads_clean(world, monkeypatch, tmp_path):
    """Review F1: the catalog is away at a killed call's close, and the unit's next call is the retry.
    The next call's open gives the claim up before the call runs, so the retry is a new generation
    (never a renewal of the failed one) and a later read of what it made is clean."""
    _release_fails_at_the_first_close(monkeypatch)
    out, killed = world.call(PRODUCE, {"subject": "s7-away-retry", "abandon": True})
    assert "could not be given up" in out.text and killed.flags == ["failed"]
    _out, made = world.call(PRODUCE, {"subject": "s7-away-retry"})
    (obj,) = made.writes
    recipe_hash = _product_of(world, obj.key)
    assert [a for a, *_ in _events_of(world, recipe_hash) if a.startswith("claim")] == ["claim", "claim.retry"]
    world.later_run(tmp_path)
    _out, reader = world.call(READ, {"src": _record(obj)})
    assert reader.flags == []


def test_another_units_live_claim_outlasts_this_units_call(world):
    """Review F4: the release gives up only the claims of the unit's own login; another unit's claim,
    live while this unit's call runs, is still ``claimed`` after the call closes."""
    theirs = _being_made(world, "s7-theirs")
    _out, made = world.call(PRODUCE, {"subject": "s7-mine"})
    assert made.writes and _state_of(world, theirs) == "claimed"
    assert "fail" not in [a for a, *_ in _events_of(world, theirs)]

# -- the tool set (RT3) ----------------------------------------------------------------------------


class _Reviewer:
    """The reviewer's provider with its ``retire`` tools (``agents.retire_tools``) over the world's store,
    acting through the runtime's reconciler login, its ledger lines on a run monitor."""

    def __init__(self, world, tmp_path, monkeypatch):
        from auto_research.agents.retire_tools import RetireContext, retire_tools
        from auto_research.guard.inputs import Scope
        from auto_research.monitor.events import RunMonitor

        self.runtime_dir = own_runtime_dir(monkeypatch, tmp_path / "runtime")
        self.ledger = tmp_path / "reviewer-ledger" / "monitor.jsonl"
        self.monitor = RunMonitor(run_id=RUN, jsonl_path=self.ledger)
        context = RetireContext(run_id=RUN, instance=REVIEWER, stores={"db": world.store},
                                reconciler=lambda store: world.reconciler, monitor=self.monitor)
        receipts = ReceiptStore(tmp_path / "reviewer-receipts")  # its own: the world counts the unit's results
        scope = Scope(store=receipts, source=REVIEWER, opener=None)
        work = tmp_path / "reviewer-work"
        work.mkdir(exist_ok=True)
        self.provider = SandboxToolProvider(world.registry, world.sandbox, cwd=work, receipts=receipts,
                                            receipt_source=REVIEWER, store_records=world.records,
                                            opener=opener_for(tmp_path), extra_tools=retire_tools(context, scope))

    def call(self, tool: str, args: dict):
        return asyncio.run(self.provider.execute(tool, args))

    def text(self, tool: str, args: dict) -> str:
        """What the tool answered, below the label of the receipt the call minted (``[receipt <handle>]``)."""
        out = self.call(tool, args)
        assert not out.is_error, out.text
        label, _, body = out.text.partition("\n")
        assert label.startswith(f"[receipt {REVIEWER}:"), out.text
        return body

    def lines(self, event: str) -> list[dict]:
        rows = [json.loads(line) for line in self.ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [row for row in rows if row.get("event") == event]


def _ingested(world, subject: str, body: bytes) -> str:
    """A product as the human's ingest records it (provenance ``human-ingest``, its tool no toolkit's)."""
    import psycopg
    from psycopg.types.json import Jsonb

    recipe = {"kind": "k", "subject": subject, "tool": "auto_research.store.ingest", "algorithm_version": "1",
              "settings": {}, "inputs": []}
    with psycopg.connect(world.credentials.dsn(), autocommit=True) as conn:
        claim = conn.execute("SELECT catalog.claim(%s)", (Jsonb(recipe),)).fetchone()[0]
        key = f"k/{subject}/{claim['recipe_hash'][:8]}/raw.dat"
        version = world.mine.put_object(Bucket="data", Key=key, Body=body, IfNoneMatch="*")["VersionId"]
        conn.execute("SELECT catalog.commit(%s, %s, 'human-ingest', 'human-ingest')", (claim["recipe_hash"], Jsonb([{
            "store": "db", "bucket": "data", "key": key, "version_id": version, "sha256": sha(body),
            "size": len(body)}])))
    return claim["recipe_hash"]


def _state_of(world, recipe_hash: str) -> str:
    import psycopg

    with psycopg.connect(world.store.admin_dsn(), autocommit=True) as conn:
        return conn.execute("SELECT state FROM catalog.product WHERE recipe_hash = %s", (recipe_hash,)).fetchone()[0]


def _being_made(world, subject: str, src: dict | None = None) -> str:
    """The recipe ``PRODUCE`` claims for ``subject``, claimed by another unit whose call is still running:
    a live claim between this unit's calls (its own would be given up at its next call's close, G3)."""
    import psycopg
    from psycopg.types.json import Jsonb

    recipe = {"kind": "k", "subject": subject, "tool": PRODUCE, "algorithm_version": "1", "settings": {},
              "inputs": [src] if src else []}
    with psycopg.connect(_issued(world.store, "analyst_worker_2").dsn(), autocommit=True) as conn:
        return conn.execute("SELECT catalog.claim(%s)", (Jsonb(recipe),)).fetchone()[0]["recipe_hash"]


def test_store_space_shows_free_space_and_each_product_largest_first_with_why_it_stays(world, tmp_path, monkeypatch):
    """User ruling (2026-11-30): the reviewer sees the free disk space and the products' sizes; each line
    says whether the product may be retired or why it stays (an unfinished run reads it, it cannot be
    made again, it is being made). ``store_space_lines`` folds the rest into a count."""
    import re

    reviewer = _Reviewer(world, tmp_path, monkeypatch)
    _out, free = world.call(PRODUCE, {"subject": "s60"})
    _out, used = world.call(PRODUCE, {"subject": "s61"})
    making = _being_made(world, "s62")
    ingested = _ingested(world, "s63", b"x" * 4096)
    run_ledger(reviewer.runtime_dir, "run-open", reads=[used.writes[0]])
    lines = reviewer.text("store_space", {"store": "db"}).splitlines()
    assert re.match(r"store db: [\d.]+ GiB free of [\d.]+ GiB on the disk holding its data; a storing call "
                    r"is refused under 10 GiB \(store_min_free_gib\)", lines[0]), lines[0]
    by_hash = {h: next(line for line in lines if line.startswith(h[:12])) for h in
               (_product_of(world, free.writes[0].key), _product_of(world, used.writes[0].key), ingested, making)}
    assert by_hash[_product_of(world, free.writes[0].key)].endswith("retirable")
    assert "kept: read by unfinished run run-open" in by_hash[_product_of(world, used.writes[0].key)]
    assert "kept: not re-producible" in by_hash[ingested]
    assert "kept: being made" in by_hash[making]
    assert lines.index(by_hash[ingested]) == 1  # the largest product first
    _set_config(store_space_lines=2)
    folded = reviewer.text("store_space", {"store": "db"}).splitlines()
    assert len(folded) == 4 and re.match(r"… 2 more products \(", folded[-1]), folded


def test_retire_product_retires_for_the_reviewer_records_it_and_the_tool_makes_it_again(world, tmp_path, monkeypatch):
    """User rulings Q1, Q6: the reviewer retires a product nobody unfinished reads (a finished run's
    evidence included); the catalog records the reviewer's instance and run, the runtime's reconciler
    login acting; its bytes go; the ledger has ``store.retire``; the same tool makes it again."""
    import psycopg

    reviewer = _Reviewer(world, tmp_path, monkeypatch)
    _out, made = world.call(PRODUCE, {"subject": "s70"})
    (obj,) = made.writes
    recipe_hash = _product_of(world, obj.key)
    run_ledger(reviewer.runtime_dir, "run-done", reads=[obj], end="finished")
    text = reviewer.text("retire_product", {"store": "db", "recipe": recipe_hash[:12], "reason": "frees 1 GiB"})
    assert text.startswith(f"retired {recipe_hash[:12]} (data/k/s70, ") and "frees 1 GiB" in text
    assert _state_of(world, recipe_hash) == "retired"
    assert not world.admin.list_object_versions(Bucket="data", Prefix=obj.key).get("Versions")

    async def told():
        async with await psycopg.AsyncConnection.connect(world.store.admin_dsn(), autocommit=True) as conn:
            return await catalog.retirement(conn, recipe_hash)
    retirement = asyncio.run(told())
    assert retirement["unit"] == {"run": RUN, "instance": REVIEWER}
    assert retirement["by"] == world.reconciler.principal and retirement["deleted_at"] is not None
    [line] = reviewer.lines("store.retire")
    assert line["actor"] == REVIEWER
    assert {k: line["data"][k] for k in ("instance", "run", "store", "recipe", "reason")} == {
        "instance": REVIEWER, "run": RUN, "store": "db", "recipe": recipe_hash, "reason": "frees 1 GiB"}
    _out, again = world.call(PRODUCE, {"subject": "s70"})
    assert _product_of(world, again.writes[0].key) == recipe_hash and _state_of(world, recipe_hash) == "committed"


def test_retire_product_refuses_by_rule_and_records_each_refusal(world, tmp_path, monkeypatch):
    """The rules, each refused with its fact and a ``store.retire.refused`` line, the product unchanged:
    a store outside the reviewer's reach, an unknown product, one being made, one ingested by the human,
    one whose recipe input is no longer held, one an unfinished run reads (running or resumable: a stopped
    run counts; a finished run, and a dead run of an older ledger format, do not), and one whose recipe
    descendant such a run reads; an already retired one."""
    reviewer = _Reviewer(world, tmp_path, monkeypatch)
    _out, read = world.call(PRODUCE, {"subject": "s80"})
    _out, ancestor = world.call(PRODUCE, {"subject": "s81"})
    _out, descendant = world.call(PRODUCE, {"subject": "s82", "src": _record(ancestor.writes[0])})
    _out, stopped = world.call(PRODUCE, {"subject": "s83"})
    _out, old = world.call(PRODUCE, {"subject": "s84"})
    _out, parent = world.call(PRODUCE, {"subject": "s85"})
    _out, child = world.call(PRODUCE, {"subject": "s86", "src": _record(parent.writes[0])})
    making = _being_made(world, "s87")
    ingested = _ingested(world, "s88", b"raw")
    run_ledger(reviewer.runtime_dir, "run-open", reads=[read.writes[0], descendant.writes[0]])
    run_ledger(reviewer.runtime_dir, "run-paused", reads=[stopped.writes[0]], end="stopped")
    run_ledger(reviewer.runtime_dir, "run-ancient", reads=[old.writes[0]], ledger_format=1)
    h = {name: _product_of(world, obj.writes[0].key) for name, obj in (
        ("read", read), ("ancestor", ancestor), ("stopped", stopped), ("old", old), ("parent", parent),
        ("child", child))}

    def refused(recipe: str, store: str = "db") -> str:
        out = reviewer.call("retire_product", {"store": store, "recipe": recipe, "reason": "frees space"})
        assert out.is_error, out.text
        return out.text

    assert "not one you may retire" in refused(h["read"], store="elsewhere")
    assert "no product" in refused("0" * 12)
    assert "is being made" in refused(making)
    assert "cannot be made again" in refused(ingested)
    assert "run-open" in refused(h["read"]) and "unfinished run" in refused(h["read"])
    assert "run-open" in refused(h["ancestor"])  # its descendant is read
    assert "run-paused" in refused(h["stopped"])
    assert not reviewer.call("retire_product", {"store": "db", "recipe": h["old"], "reason": "x"}).is_error
    assert not reviewer.call("retire_product", {"store": "db", "recipe": h["parent"], "reason": "x"}).is_error
    assert "cannot be made again" in refused(h["child"])  # its recipe input is gone
    assert "already retired" in refused(h["old"])
    for name in ("read", "ancestor", "stopped", "child"):
        assert _state_of(world, h[name]) in ("committed", "verified"), name
    assert _state_of(world, ingested) == "committed" and _state_of(world, making) == "claimed"
    rules = [line["data"]["rule"] for line in reviewer.lines("store.retire.refused")]
    assert rules == ["reach", "unknown", "claimed", "not_reproducible", "in_use", "in_use", "in_use", "in_use",
                     "not_reproducible", "retired"]


def _line_of(lines: list[str], recipe_hash: str) -> str:
    return next(line for line in lines if line.startswith(recipe_hash[:12]))


def test_a_product_the_reconciler_found_nondeterministic_is_kept_and_its_retire_refused(world, tmp_path, monkeypatch):
    """Review F3: a unit's retire would let ``claim`` make a nondeterministic recipe again, bypassing the
    human's decision; ``store_space`` shows it kept and ``retire_product`` refuses it (``not_reproducible``)."""
    import psycopg

    reviewer = _Reviewer(world, tmp_path, monkeypatch)
    _out, made = world.call(PRODUCE, {"subject": "s100"})
    h = _product_of(world, made.writes[0].key)
    with psycopg.connect(world.reconciler.dsn(), autocommit=True) as conn:
        conn.execute("SELECT catalog.verify(%s, 'nondeterministic', 'two outputs')", (h,))
    line = _line_of(reviewer.text("store_space", {"store": "db"}).splitlines(), h)
    assert line.endswith("kept: not re-producible (the reconciler found it nondeterministic; the human "
                         "decides)"), line
    out = reviewer.call("retire_product", {"store": "db", "recipe": h, "reason": "frees space"})
    assert out.is_error and "nondeterministic" in out.text, out.text
    assert _state_of(world, h) == "nondeterministic"
    assert [line["data"]["rule"] for line in reviewer.lines("store.retire.refused")] == ["not_reproducible"]


def test_a_product_a_live_claim_is_made_from_is_kept_and_its_retire_refused(world, tmp_path, monkeypatch):
    """Review F2(a): a product whose production is under way (a live claim, no receipt minted yet) reads
    its recipe inputs; each of them, and their recipe ancestors, is kept ("being made from it", naming the
    product being made) and refused (``in_use``)."""
    reviewer = _Reviewer(world, tmp_path, monkeypatch)
    _out, raw = world.call(PRODUCE, {"subject": "s110"})
    _out, reduced = world.call(PRODUCE, {"subject": "s111", "src": _record(raw.writes[0])})
    _out, free = world.call(PRODUCE, {"subject": "s113"})
    making = _being_made(world, "s112", _record(reduced.writes[0]))
    hashes = {name: _product_of(world, made.writes[0].key) for name, made in (
        ("raw", raw), ("reduced", reduced), ("free", free))}
    lines = reviewer.text("store_space", {"store": "db"}).splitlines()
    for name in ("raw", "reduced"):
        assert _line_of(lines, hashes[name]).endswith(f"kept: product {making[:12]} is being made from it"), lines
    assert _line_of(lines, hashes["free"]).endswith("retirable")
    out = reviewer.call("retire_product", {"store": "db", "recipe": hashes["raw"], "reason": "frees space"})
    assert out.is_error and f"product {making[:12]} is being made from it" in out.text, out.text
    assert _state_of(world, hashes["raw"]) == "committed"
    assert [line["data"]["rule"] for line in reviewer.lines("store.retire.refused")] == ["in_use"]


@pytest.mark.parametrize("race", ["retired", "claimed"])
def test_a_retire_raced_by_another_retire_or_a_claim_is_refused_by_its_rule(world, tmp_path, monkeypatch, race):
    """Review F4: between the core's read of the product and the catalog's retire, another reviewer retires
    it or its expired claim is taken again; the catalog's refusal is answered by its rule (the product read
    again) with its ``store.retire.refused`` line, never raised out of the tool (a fault ending the turn)."""
    import psycopg
    from psycopg.types.json import Jsonb

    from auto_research.store import reconcile

    reviewer = _Reviewer(world, tmp_path, monkeypatch)
    recipe = {"kind": "k", "subject": "s121", "tool": PRODUCE, "algorithm_version": "1", "settings": {},
              "inputs": []}
    if race == "retired":
        _out, made = world.call(PRODUCE, {"subject": "s120"})
        h = _product_of(world, made.writes[0].key)
    else:
        with psycopg.connect(world.credentials.dsn(), autocommit=True) as conn:
            h = conn.execute("SELECT catalog.claim(%s, '1 second'::interval)", (Jsonb(recipe),)).fetchone()[0][
                "recipe_hash"]
        time.sleep(1.2)  # its claim has expired: the tool's own checks let it through
    real, raced_once = reconcile._products, []

    async def raced(conn, hashes):
        rows = await real(conn, hashes)  # the core's read; the race lands before the catalog's retire
        if not raced_once:
            raced_once.append(True)
            if race == "retired":  # another reviewer instance retires it meanwhile
                async with await psycopg.AsyncConnection.connect(world.reconciler.dsn(), autocommit=True) as other:
                    await catalog.retire(other, h, "another reviewer's", None, None,
                                         unit={"run": RUN, "instance": "rev_2"})
            else:  # its producer claims it again: being made once more
                async with await psycopg.AsyncConnection.connect(world.credentials.dsn(), autocommit=True) as other:
                    await other.execute("SELECT catalog.claim(%s)", (Jsonb(recipe),))
        return rows

    monkeypatch.setattr(reconcile, "_products", raced)
    out = reviewer.call("retire_product", {"store": "db", "recipe": h, "reason": "frees space"})
    assert out.is_error, out.text
    assert ("already retired" if race == "retired" else "is being made") in out.text, out.text
    assert [line["data"]["rule"] for line in reviewer.lines("store.retire.refused")] == [race]


def test_an_unfinished_runs_unreadable_receipts_keep_every_product_and_are_named_once(world, tmp_path, monkeypatch):
    """Review F4: an unfinished run whose receipt record cannot be replayed (a damaged line before its end)
    may read any product, so every product counts as in use by it: ``store_space`` names it once and marks
    no product retirable, and ``retire_product`` refuses (``in_use``) naming it; neither fails."""
    reviewer = _Reviewer(world, tmp_path, monkeypatch)
    _out, first = world.call(PRODUCE, {"subject": "s130"})
    _out, second = world.call(PRODUCE, {"subject": "s131"})
    _out, free = world.call(PRODUCE, {"subject": "s132"})
    folder = run_ledger(reviewer.runtime_dir, "run-torn", reads=[first.writes[0], second.writes[0]])
    record = folder / "receipts" / "receipts.jsonl"
    head, rest = record.read_bytes().split(b"\n", 1)
    record.write_bytes(head + b"\n" + b'{"torn\n' + rest)  # a damaged line a whole line follows
    h = _product_of(world, free.writes[0].key)
    lines = reviewer.text("store_space", {"store": "db"}).splitlines()
    assert sum("run run-torn's receipts cannot be read" in line for line in lines) == 1, lines
    assert not any(line.endswith("retirable") for line in lines), lines
    assert "kept" in _line_of(lines, h)
    out = reviewer.call("retire_product", {"store": "db", "recipe": h, "reason": "frees space"})
    assert out.is_error and "run run-torn's receipts cannot be read" in out.text, out.text
    assert [line["data"]["rule"] for line in reviewer.lines("store.retire.refused")] == ["in_use"]
    assert _state_of(world, h) == "committed"


# -- the space floor (RT4) -------------------------------------------------------------------------


def test_a_storing_call_is_refused_under_the_space_floor_naming_the_retirers(world):
    """User ruling (2026-11-30; main's Q7): a toolkit call that writes a local store is refused when the
    store's disk has less free space than ``store_min_free_gib``, naming the units that may retire
    products (or the human's command when none may); a call that stores nothing runs; the floor is read at
    each call."""
    from auto_research.store import retire as store_retire

    retirers: list[str] = ["reviewer"]
    world.provider = SandboxToolProvider(
        world.registry, world.sandbox, cwd=world.provider.cwd, receipts=world.receipts, receipt_source=UNIT,
        store_records=world.records, opener=world.provider.opener,
        space=lambda name: store_retire.space_refusal(world.store, list(retirers)))
    key = world.seed("in/raw.dat")
    _set_config(store_min_free_gib=10 ** 9)
    out, _receipt = world.call(MAKE, {"src": {"store": "db", "bucket": "data", "key": "in/raw.dat",
                                              "version_id": key}, "key": "out/refused.dat"})
    assert out.is_error
    assert out.text.startswith("not run: store db has ") and "under the floor of 1000000000 GiB" in out.text
    assert "reviewer may retire products to free space: message it" in out.text
    assert not world.admin.list_object_versions(Bucket="data", Prefix="out/refused.dat").get("Versions")
    read, _ = world.call(READ, {"src": {"store": "db", "bucket": "data", "key": "in/raw.dat", "version_id": key}})
    assert not read.is_error, read.text
    retirers.clear()
    out, _ = world.call(MAKE, {"src": {"store": "db", "bucket": "data", "key": "in/raw.dat", "version_id": key},
                               "key": "out/refused.dat"})
    assert "no unit of this run may retire products; the human frees space with python -m auto_research.store retire" in out.text
    _set_config(store_min_free_gib=0.000001)
    out, _ = world.call(MAKE, {"src": {"store": "db", "bucket": "data", "key": "in/raw.dat", "version_id": key},
                               "key": "out/stored.dat"})
    assert not out.is_error, out.text


def test_a_space_refusal_names_only_live_retirers_and_tells_a_retirer_to_call_store_space(world):
    """Review F6: the units a space refusal names are the run's live holders of ``retire``: one its parent
    stopped (the channel refuses a text to it) and one never on the channel (its wiring failed) are not
    named; a unit that holds ``retire`` itself is told to call store_space, not to message itself."""
    from types import SimpleNamespace

    from auto_research.hitl.router import SeatRouter
    from auto_research.units import load_definitions
    from auto_research.units.run import Run
    from auto_research.units.wiring import RunContext, _wire_retire

    definitions = load_definitions()
    run = RunContext(run_id=RUN, stores=[world.store], run_table=Run.from_config(),
                     router=SeatRouter(None, mirror=False))
    units = {}
    for name, definition in (("reviewer", "reviewer"), ("rev_2", "reviewer"), ("rev_3", "reviewer"),
                             ("analyst_1", "analyst")):
        run.run_table.start(definitions[definition], instance=name)
        units[name] = SimpleNamespace(definition=definitions[definition], stopped_by=None, agent_key=name)
    for name in ("reviewer", "rev_2", "analyst_1"):  # rev_3 never joined the channel: its wiring failed
        run.router.register(name, units[name])
    units["rev_2"].stopped_by = "reviewer"  # its parent's stop marks the unit (units.spawn.Spawner.stop)
    for name in ("analyst_1", "reviewer"):
        _wire_retire(units[name], name, run)
    _set_config(store_min_free_gib=10 ** 9)
    told = units["analyst_1"].space("db")
    assert told.endswith(" reviewer may retire products to free space: message it."), told
    assert "rev_2" not in told and "rev_3" not in told
    own = units["reviewer"].space("db")
    assert own.endswith(" you may retire products to free space: call store_space, then retire_product."), own
    assert "message" not in own


def test_the_runs_retirements_are_read_from_the_catalog_each_under_its_unit(world):
    """User ruling Q5: the report lists every unit retire of the run (the catalog's ``retire`` events whose
    ``by`` names the run), in order, with its product, size and reason; another run's and the human's are
    not this run's."""
    from auto_research.store.retire import retirements

    _out, first = world.call(PRODUCE, {"subject": "s90"})
    _out, second = world.call(PRODUCE, {"subject": "s91"})
    one, two = (_product_of(world, made.writes[0].key) for made in (first, second))
    _unit_retire(world, one, "frees space")
    _unit_retire(world, two, "superseded")
    found = retirements(RUN)
    assert [(r.instance, r.recipe_hash, r.subject, r.reason, r.store) for r in found] == [
        (REVIEWER, one, "s90", "frees space", "db"), (REVIEWER, two, "s91", "superseded", "db")]
    assert found[0].size == first.writes[0].size and (found[0].bucket, found[0].kind) == ("data", "k")
    assert retirements("another-run") == []


def test_a_product_an_unfinished_runs_open_call_names_is_kept_with_its_recipe_ancestors(world, tmp_path, monkeypatch):
    """Main's ruling F2(b) (2026-12-08): a product is kept while a toolkit call of an unfinished run, still
    in flight on its ledger (the door's ``tool_call`` line, no ``tool_result``), names it: a pinned
    ``record`` keeps that version's product, a record naming no version keeps every product of its key,
    and each keeps its recipe ancestors; an answered call keeps nothing."""
    reviewer = _Reviewer(world, tmp_path, monkeypatch)
    _out, pinned = world.call(PRODUCE, {"subject": "s95"})
    _out, keyed = world.call(PRODUCE, {"subject": "s96"})
    _out, ancestor = world.call(PRODUCE, {"subject": "s97"})
    _out, descendant = world.call(PRODUCE, {"subject": "s98", "src": _record(ancestor.writes[0])})
    _out, answered = world.call(PRODUCE, {"subject": "s99"})
    unpinned = {k: v for k, v in _record(keyed.writes[0]).items() if k != "version_id"}
    run_ledger(reviewer.runtime_dir, "run-busy", calls=[
        (MAKE, {"src": _record(pinned.writes[0]), "key": "out/a.dat"}, False),
        (READ, {"src": [unpinned]}, False),
        (MAKE, {"src": _record(descendant.writes[0]), "key": "out/b.dat"}, False),
        (MAKE, {"src": _record(answered.writes[0]), "key": "out/c.dat"}, True)])
    h = {name: _product_of(world, made.writes[0].key) for name, made in (
        ("pinned", pinned), ("keyed", keyed), ("ancestor", ancestor), ("descendant", descendant),
        ("answered", answered))}
    lines = reviewer.text("store_space", {"store": "db"}).splitlines()
    for name in ("pinned", "keyed", "ancestor", "descendant"):
        line = next(line for line in lines if line.startswith(h[name][:12]))
        assert "kept: read by unfinished run run-busy" in line, (name, line)
    assert next(line for line in lines if line.startswith(h["answered"][:12])).endswith("retirable")
    for name in ("pinned", "keyed", "ancestor"):
        out = reviewer.call("retire_product", {"store": "db", "recipe": h[name], "reason": "frees space"})
        assert out.is_error and "run-busy" in out.text, (name, out.text)
    assert not reviewer.call("retire_product", {"store": "db", "recipe": h["answered"], "reason": "x"}).is_error


# -- the catalog's statement timeout is a setting (module small_defects, row 3) --------------------------------

#: The setting under test, set far below its default (10 s) so a test can tell the two apart by the elapsed time.
_STATEMENT_S = 1
#: The longest a statement held behind a lock may take to be cancelled under ``_STATEMENT_S``: the setting plus the
#: connection's own time, well under the 10 s the code used before the setting.
_STATEMENT_BOUND_S = 5


@pytest.mark.xfail(strict=True, reason="small_defects row 3: statement_timeout read from store_statement_timeout_s")
def test_a_record_checks_statement_is_cancelled_within_the_statement_timeout_setting(world):
    """``store_statement_timeout_s`` bounds a record check's statement (``StoreRecords.retired``): held behind a lock
    another session takes on ``catalog.retired_object``, the server cancels it (psycopg's ``QueryCanceled``, the
    connection intact) within the setting, not within a constant in the code."""
    import psycopg

    from tests.test_store_servers import ended_while_it_waits_on, set_settings

    set_settings(store_statement_timeout_s=_STATEMENT_S)
    started = time.monotonic()
    with ended_while_it_waits_on(world.store, "catalog.retired_object", end=False):
        with pytest.raises(psycopg.errors.QueryCanceled):
            world.records.retired("db", "data", "k/s50/x.txt")
    assert time.monotonic() - started < _STATEMENT_BOUND_S


@pytest.mark.xfail(strict=True, reason="small_defects row 3: statement_timeout read from store_statement_timeout_s")
@pytest.mark.parametrize("table", ["catalog.product", "catalog.event"], ids=["claims-released", "window-opened"])
def test_a_calls_opening_catalog_reads_are_cancelled_within_the_statement_timeout_setting(world, table):
    """A call's opening reads of the catalog (giving up the claims an ended call left, ``catalog.product``; the
    window's last event id, ``catalog.event``) each run under ``store_statement_timeout_s``: held behind a lock on
    the table they read, the call is refused (the server's cancel, an answer: the call's refusal, not a run
    incident) within the setting and its tool does not run."""
    from tests.test_store_servers import ended_while_it_waits_on, set_settings

    set_settings(store_statement_timeout_s=_STATEMENT_S)
    started = time.monotonic()
    with ended_while_it_waits_on(world.store, table, end=False):
        out, receipt = world.call(SCRIBBLE, {"key": "k/s51/x.txt"})
    assert time.monotonic() - started < _STATEMENT_BOUND_S
    assert out.is_error and "QueryCanceled" in out.text and receipt is None, out.text
    assert world.sandbox.tool_calls == []


@pytest.mark.xfail(strict=True, reason="small_defects row 3: statement_timeout read from store_statement_timeout_s")
def test_the_run_retirements_read_is_cancelled_within_the_statement_timeout_setting(world):
    """The report's read of a run's retirements (``store.retire.retirements``, the admin login) runs under
    ``store_statement_timeout_s``: held behind a lock on ``catalog.event``, cancelled within the setting."""
    import psycopg

    from auto_research.store.retire import retirements
    from tests.test_store_servers import ended_while_it_waits_on, set_settings

    set_settings(store_statement_timeout_s=_STATEMENT_S)
    started = time.monotonic()
    with ended_while_it_waits_on(world.store, "catalog.event", end=False):
        with pytest.raises(psycopg.errors.QueryCanceled):
            retirements(RUN)
    assert time.monotonic() - started < _STATEMENT_BOUND_S


@pytest.mark.xfail(strict=True, reason="small_defects row 3: store_statement_timeout_s a runtime wait")
def test_the_statement_timeout_setting_is_read_with_the_runtimes_waits():
    """Guard: ``store_statement_timeout_s`` is one of the runtime's waits (``env.runtime_timeouts``), its default the
    10 s the code used before it became a setting, documented in the example configuration."""
    from pathlib import Path

    from auto_research import env

    assert env.runtime_timeouts().store_statement_s == 10.0
    example = (Path(__file__).parents[1] / "config" / "orchestration.yaml.example").read_text(encoding="utf-8")
    assert "\nstore_statement_timeout_s: 10 " in example

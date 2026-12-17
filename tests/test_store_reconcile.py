"""The reconciler (``auto_research.store.reconcile``) on one throwaway store: real versitygw (+ IAM) and
Postgres started by ``store.launch.start`` in temporary folders, the catalog installed by the launch.

Producers are agent login roles issued through ``catalog.issue_role`` that claim, commit and fail through
the catalog's own SQL functions; their bytes go in with the admin S3 key (the per-agent keys are S4's).
Every test names its own subject, so the products of one test never meet another's in a promotion.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
import shutil
import socket
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from psycopg import errors
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from auto_research.config_paths import CONFIG_DIR_ENV
from auto_research.preflight import Preflight, PreflightError, build_default_preflight
from auto_research.store import catalog, launch, reconcile
from auto_research.store import config as store_config
from auto_research import toolkit_contract
from tests.fixtures import toolkit as fixture

pytestmark = pytest.mark.skipif(
    not all(shutil.which(b) for b in ("versitygw", "initdb", "pg_ctl", "git")),
    reason="versitygw, Postgres (initdb, pg_ctl) and git are needed")

SECRETS = {"T_S3_KEY": "testadmin", "T_S3_SECRET": "testsecret0123456789", "T_PG_PASSWORD": "pg secret"}
ADMIN = {"s3_access_key": "T_S3_KEY", "s3_secret_key": "T_S3_SECRET", "catalog_password": "T_PG_PASSWORD"}
#: A manifest key of the fixture toolkit (registered through the configuration's ``toolkits:`` block).
TOOL = f"{fixture.TOOLKIT_NAME}.{fixture.PKG_NAME}.{fixture.TOOL_NAME}"
BUCKET = "alpha"
SYNTHETIC = "gamma"
KIND = "table"
#: A claim lease that runs out within the test, and the wait that outlasts it (the catalog judges a
#: lease on the wall clock, ``clock_timestamp``; commit and fail do not check it).
SHORT_LEASE, LEASE_WAIT_S = "200 milliseconds", 0.3


from tests.ports import free_ports as _free_ports  # noqa: E402 — collision-free across xdist workers


@dataclass
class Env:
    store: store_config.LocalStore
    root: Path
    commit: str  # the fixture toolkit's authoring-branch HEAD
    off_branch: str  # a commit the toolkit's repository holds, unreachable from its authoring branch

    def s3(self):
        return self.store.admin_client("s3")

    def path(self, key: str) -> Path:
        """The file holding ``key``'s latest version in the gateway's root."""
        return self.store.root / BUCKET / key

    async def admin(self) -> psycopg.AsyncConnection:
        return await psycopg.AsyncConnection.connect(self.store.admin_dsn(), autocommit=True)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("reconcile")
    sockets = tempfile.mkdtemp(prefix="ars-", dir="/dev/shm")
    try:
        with pytest.MonkeyPatch.context() as mp:
            for name, value in SECRETS.items():
                mp.setenv(name, value)
            mp.setattr("auto_research.env._ENV_FILE", tmp / "absent.env")
            s3, iam, cat = _free_ports(3)
            (tmp / "root").mkdir()
            entry = {"name": "db", "kind": "local", "root": str(tmp / "root"), "state_dir": str(tmp / "state"),
                     "socket_dir": sockets, "ports": {"s3": s3, "iam": iam, "catalog": cat},
                     "buckets": [BUCKET, "beta", SYNTHETIC], "synthetic_buckets": [SYNTHETIC], "admin_env": ADMIN}
            toolkit_root = fixture.build_toolkit(tmp / "toolkit", env_base="astropy")
            config = fixture.write_config(tmp / "config", toolkit_root, analysis_prefix=tmp / "astropy",
                                          stores=[entry])
            mp.setenv(CONFIG_DIR_ENV, str(config))
            store_config.reset()
            toolkit_contract.reset()
            store = store_config.store()
            launch.start(store)
            try:
                client = store.admin_client("s3")
                for bucket in store.buckets:
                    client.create_bucket(Bucket=bucket)
                    client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
                head = fixture.git(toolkit_root, "rev-parse", "HEAD").strip()
                side = fixture.git(toolkit_root, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "side").strip()
                yield Env(store, tmp, head, side)
            finally:
                launch.stop(store)
                shutil.rmtree(sockets, ignore_errors=True)
                store_config.reset()
                toolkit_contract.reset()
    finally:  # also when the store never started
        shutil.rmtree(sockets, ignore_errors=True)


# ---------------------------------------------------------------- a producer, as the toolkit helper acts


class Producer:
    """An agent login in ``producer`` that claims, stores and commits through the real interfaces."""

    def __init__(self, env: Env, label: str = "w"):
        self.env, self.name, self.password = env, f"{label}_{uuid.uuid4().hex[:8]}", secrets.token_urlsafe(12)
        self.claims: dict[str, dict] = {}  # recipe hash -> catalog.claim's answer, with the recipe

    async def __aenter__(self) -> "Producer":
        async with await self.env.admin() as admin:
            await catalog.issue_role(admin, name=self.name, role_class="producer", run="t", password=self.password,
                                     valid_until=datetime.now(UTC) + timedelta(hours=1))
        self.conn = await psycopg.AsyncConnection.connect(
            make_conninfo(self.env.store.admin_dsn(), user=self.name, password=self.password), autocommit=True)
        return self

    async def __aexit__(self, *exc) -> None:
        await self.conn.close()

    async def claim(self, subject: str, *, tool: str = TOOL, n: int = 0, lease: str = "1 hour",
                    inputs: list[dict] = ()) -> str:
        recipe = {"kind": KIND, "subject": subject, "tool": tool, "algorithm_version": "1",
                  "settings": {"n": n}, "inputs": [{k: o[k] for k in ("store", "bucket", "key", "version_id")}
                                                   for o in inputs]}
        cur = await self.conn.execute("SELECT catalog.claim(%s, %s::interval)", (Jsonb(recipe), lease))
        answer = (await cur.fetchone())[0]
        assert answer["status"] == "claimed", answer
        self.claims[answer["recipe_hash"]] = {**answer, "recipe": recipe}
        return answer["recipe_hash"]

    def put(self, recipe_hash: str, data: bytes, *, name: str = "out.dat", meta: dict | None = None,
            multipart: bool = False, bucket: str = BUCKET) -> dict:
        """Store ``data`` create-once in the production's folder (``<kind>/<subject>/<short hash>[.<n>]/``,
        n the claim generation, omitted for 1) with the helper's metadata; the object row the producer
        would commit."""
        claim = self.claims[recipe_hash]
        folder = recipe_hash[:8] + (f".{claim['generation']}" if claim["generation"] > 1 else "")
        key = f"{KIND}/{claim['recipe']['subject']}/{folder}/{name}"
        sha = hashlib.sha256(data).hexdigest()
        metadata = {reconcile.META_RECIPE_HASH: recipe_hash, reconcile.META_SHA256: sha,
                    reconcile.META_PRODUCER: self.name, reconcile.META_TOOLKIT_COMMIT: self.env.commit,
                    reconcile.META_ENV_FINGERPRINT: "fp1"}
        metadata = {k: v for k, v in {**metadata, **(meta or {})}.items() if v is not None}
        s3 = self.env.s3()
        if multipart:
            up = s3.create_multipart_upload(Bucket=bucket, Key=key, Metadata=metadata, ChecksumAlgorithm="CRC32")
            part = s3.upload_part(Bucket=bucket, Key=key, UploadId=up["UploadId"], PartNumber=1, Body=data,
                                  ChecksumAlgorithm="CRC32")
            done = s3.complete_multipart_upload(
                Bucket=bucket, Key=key, UploadId=up["UploadId"], IfNoneMatch="*",
                MultipartUpload={"Parts": [{"PartNumber": 1, "ETag": part["ETag"],
                                            "ChecksumCRC32": part["ChecksumCRC32"]}]})
            version = done["VersionId"]
        else:
            version = s3.put_object(Bucket=bucket, Key=key, Body=data, IfNoneMatch="*", ChecksumAlgorithm="SHA256",
                                    Metadata=metadata)["VersionId"]
        return {"store": "db", "bucket": bucket, "key": key, "version_id": version, "sha256": sha, "size": len(data)}

    def finish(self, recipe_hash: str, objects: list[dict], *, generation: int | None = None,
               listed: list[dict] | None = None) -> dict:
        """Write the production's recipe file LAST, listing ``listed`` (default ``objects``); its row."""
        claim = self.claims[recipe_hash]
        body = reconcile.RecipeFile(
            recipe_hash=recipe_hash, generation=generation or claim["generation"], recipe=claim["recipe"],
            objects=[{k: o[k] for k in ("key", "version_id", "sha256", "size")} for o in listed or objects])
        return self.put(recipe_hash, body.model_dump_json().encode(), name=reconcile.RECIPE_FILE)

    async def commit(self, recipe_hash: str, objects: list[dict], *, toolkit_commit: str | None = None) -> None:
        await self.conn.execute("SELECT catalog.commit(%s, %s, %s, 'fp1')",
                                (recipe_hash, Jsonb(objects), toolkit_commit or self.env.commit))

    async def fail(self, recipe_hash: str, reason: str) -> None:
        await self.conn.execute("SELECT catalog.fail(%s, %s)", (recipe_hash, reason))

    async def product(self, subject: str, data: bytes, *, n: int = 0, tool: str = TOOL, bucket: str = BUCKET,
                      inputs: list[dict] = (), toolkit_commit: str | None = None) -> tuple[str, dict]:
        recipe_hash = await self.claim(subject, n=n, tool=tool, inputs=inputs)
        obj = self.put(recipe_hash, data, bucket=bucket)
        objects = [obj] if bucket != BUCKET else [obj, self.finish(recipe_hash, [obj])]
        await self.commit(recipe_hash, objects, toolkit_commit=toolkit_commit)
        return recipe_hash, obj


async def _human(env: Env) -> psycopg.AsyncConnection:
    """A session as the human's own login (``catalog.HUMAN_ROLE``), its password set through the admin."""
    from auto_research.store.__main__ import _human_dsn

    async with await env.admin() as admin:
        await catalog.set_human_password(admin, "human secret")
    return await psycopg.AsyncConnection.connect(_human_dsn(env.store, "human secret"), autocommit=True)


async def _state(env: Env, recipe_hash: str) -> dict:
    async with await env.admin() as conn:
        return await catalog.product(conn, recipe_hash)


async def _current(env: Env, subject: str) -> dict | None:
    async with await env.admin() as conn:
        return await catalog.current(conn, BUCKET, KIND, subject)


def _flags(report, recipe_hash=None, action=None):
    return [f for f in report.flags if (recipe_hash is None or f.recipe_hash == recipe_hash)
            and (action is None or f.action == action)]


def _subject() -> str:
    return f"subj-{uuid.uuid4().hex[:8]}"


def _later(path: Path, seconds: float = 10) -> None:
    """Move a file's mtime past the second its row was written (LastModified has 1 s precision)."""
    t = time.time() + seconds
    os.utime(path, (t, t))


# ---------------------------------------------------------------- verify


def test_a_committed_product_whose_bytes_match_is_verified_and_becomes_current(env):
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            h, _ = await w.product(subject, b"product bytes")
        report = await reconcile.reconcile(env.store, run="t-verify")
        assert h in report.verified and not _flags(report, h)
        assert (await _state(env, h))["state"] == "verified"
        assert (await _current(env, subject))["recipe_hash"] == h
        assert [p["recipe_hash"] for p in report.promoted if p["kind"] == KIND].count(h) == 1
    asyncio.run(go())


def test_a_recorded_sha256_the_bytes_do_not_have_fails_the_product(env):
    async def go():
        async with Producer(env) as w:
            h = await w.claim(_subject())
            obj = w.put(h, b"real bytes", meta={reconcile.META_SHA256: None})
            await w.commit(h, [{**obj, "sha256": "0" * 64}])
        report = await reconcile.reconcile(env.store, run="t-verify")
        assert "bytes hash to sha256" in report.failed[h]
        assert (await _state(env, h))["state"] == "failed"
        assert _flags(report, h, "mismatch")
    asyncio.run(go())


def test_the_stores_own_checksum_is_a_second_check(env):
    async def go():
        async with Producer(env) as w:
            h = await w.claim(_subject())
            obj = w.put(h, b"stored bytes", meta={reconcile.META_SHA256: None})
            row = {**obj, "sha256": hashlib.sha256(b"STORED BYTES").hexdigest()}
            await w.commit(h, [row])
        path = env.path(obj["key"])  # the bytes on disk become the row's; the store's checksum stays
        before = path.stat()
        path.write_bytes(b"STORED BYTES")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        report = await reconcile.reconcile(env.store, run="t-verify")
        assert "was stored with sha256" in report.failed[h]
    asyncio.run(go())


def test_metadata_naming_another_recipe_fails_the_product(env):
    async def go():
        async with Producer(env) as w:
            h = await w.claim(_subject())
            obj = w.put(h, b"bytes", meta={reconcile.META_RECIPE_HASH: "f" * 64})
            await w.commit(h, [obj])
        report = await reconcile.reconcile(env.store, run="t-verify")
        assert f"carries {reconcile.META_RECIPE_HASH} {'f' * 64}" in report.failed[h]
    asyncio.run(go())


@pytest.mark.parametrize("honest", [True, False])
def test_a_multipart_object_is_verified_by_the_runtimes_own_hash(env, honest):
    async def go():
        async with Producer(env) as w:
            h = await w.claim(_subject())
            obj = w.put(h, b"multipart body " * 50, multipart=True, meta={reconcile.META_SHA256: None})
            await w.commit(h, [obj if honest else {**obj, "sha256": "1" * 64}])
        head = env.s3().head_object(Bucket=BUCKET, Key=obj["key"], VersionId=obj["version_id"], ChecksumMode="ENABLED")
        assert head.get("ChecksumType") == "COMPOSITE"  # the store holds no full-object SHA-256
        report = await reconcile.reconcile(env.store, run="t-verify")
        if honest:
            assert h in report.verified
        else:
            assert "bytes hash to sha256" in report.failed[h] and _flags(report, h, "mismatch")
    asyncio.run(go())


def test_a_second_version_with_other_bytes_at_a_recorded_key_is_nondeterministic(env):
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            h, obj = await w.product(subject, b"first output")
            await reconcile.reconcile(env.store, run="t-verify")
            assert (await _current(env, subject))["recipe_hash"] == h
            # an unconditioned PUT over the create-once key, carrying the same recipe hash
            env.s3().put_object(Bucket=BUCKET, Key=obj["key"], Body=b"second output",
                                Metadata={reconcile.META_RECIPE_HASH: h})
        report = await reconcile.reconcile(env.store, run="t-verify")
        assert "with other bytes" in report.nondeterministic[h]
        assert (await _state(env, h))["state"] == "nondeterministic"
        assert (await _current(env, subject))["recipe_hash"] is None  # demoted, nothing verified to fall back to
    asyncio.run(go())


# ---------------------------------------------------------------- sweep


def test_a_complete_orphan_of_an_expired_claim_is_adopted_then_verified(env):
    async def go():
        async with Producer(env) as w:
            h = await w.claim(_subject(), lease=SHORT_LEASE)
            obj = w.put(h, b"orphaned output")
            done = w.finish(h, [obj])
            await asyncio.sleep(LEASE_WAIT_S)
        report = await reconcile.reconcile(env.store, run="t-sweep")
        assert h in report.adopted and h in report.verified
        assert h in [p["recipe_hash"] for p in report.promoted]  # an adopted product has its bucket
        async with await env.admin() as conn:
            assert (await catalog.product(conn, h))["bucket"] == BUCKET
            rows = await catalog.objects(conn, h)
        assert [(r["key"], r["version_id"], r["sha256"]) for r in rows] == [
            (o["key"], o["version_id"], o["sha256"]) for o in (obj, done)]
    asyncio.run(go())


@pytest.mark.parametrize("stopped", ["before its recipe file", "with a recipe file listing more",
                                     "and then failed it"])
def test_an_incomplete_or_failed_production_is_never_adopted(env, stopped):
    async def go():
        async with Producer(env) as w:
            h = await w.claim(_subject(), lease=SHORT_LEASE)
            obj = w.put(h, b"first of two outputs")
            if stopped == "with a recipe file listing more":
                ghost = {**obj, "key": obj["key"] + ".second", "version_id": "never-stored"}
                w.finish(h, [obj], listed=[obj, ghost])
            elif stopped == "and then failed it":
                w.finish(h, [obj])
                await w.fail(h, "the tool crashed after its uploads")
            await asyncio.sleep(LEASE_WAIT_S)
        report = await reconcile.reconcile(env.store, run="t-sweep")
        assert h not in report.adopted
        reasons = [f.detail["reason"] for f in _flags(report, h, "orphan")]
        expected = {"before its recipe file": "no recipe.json among its versions",
                    "with a recipe file listing more": "which is not among the unrecorded versions",
                    "and then failed it": "its product is failed (final)"}[stopped]
        assert reasons and all(expected in r for r in reasons), reasons
        assert (await _state(env, h))["state"] == ("failed" if stopped == "and then failed it" else "claimed")
    asyncio.run(go())


@pytest.mark.parametrize("second", ["commits", "abandons complete"])
def test_a_takeover_writes_its_own_folder_and_the_abandoned_one_stays_flagged(env, second):
    async def go():
        subject = _subject()
        async with Producer(env, "wa") as a, Producer(env, "wb") as b:
            h = await a.claim(subject, lease=SHORT_LEASE)
            first = a.put(h, b"first production")
            a.finish(h, [first])  # complete, but its lease ran out before the commit
            await asyncio.sleep(LEASE_WAIT_S)
            h2 = await b.claim(subject, lease=SHORT_LEASE if second == "abandons complete" else "1 hour")
            assert h2 == h and b.claims[h]["generation"] == 2
            mine = b.put(h, b"second production")  # its own folder: no create-once key meets a's
            assert mine["key"].split("/")[-2] == f"{h[:8]}.2" and first["key"].split("/")[-2] == h[:8]
            done = b.finish(h, [mine])
            if second == "commits":
                await b.commit(h, [mine, done])
            else:
                await asyncio.sleep(LEASE_WAIT_S)
        report = await reconcile.reconcile(env.store, run="t-takeover")
        assert h in report.verified and (h in report.adopted) == (second == "abandons complete")
        async with await env.admin() as conn:
            rows = await catalog.objects(conn, h)
        assert {r["version_id"] for r in rows} == {mine["version_id"], done["version_id"]}
        flagged = {f.detail["version_id"] for f in _flags(report, h, "orphan")}
        assert first["version_id"] in flagged  # the abandoned production stays, flagged
    asyncio.run(go())


def test_an_upload_under_a_live_claim_is_pending(env):
    async def go():
        async with Producer(env) as w:
            h = await w.claim(_subject())
            w.put(h, b"in flight")
            report = await reconcile.reconcile(env.store, run="t-sweep")
        assert h in report.pending and not _flags(report, h)
        assert (await _state(env, h))["state"] == "claimed"
    asyncio.run(go())


def test_orphans_whose_metadata_does_not_match_a_claim_are_flagged_once(env):
    async def go():
        async with Producer(env) as w:
            h = await w.claim(_subject(), lease=SHORT_LEASE)
            obj = w.put(h, b"someone else's", meta={reconcile.META_PRODUCER: "another_agent"})
            w.finish(h, [obj], )
            await asyncio.sleep(LEASE_WAIT_S)
        stray = env.s3().put_object(Bucket=BUCKET, Key=f"stray/{uuid.uuid4().hex}", Body=b"no metadata")
        first = await reconcile.reconcile(env.store, run="t-sweep")
        mine = [f for f in _flags(first, h, "orphan") if f.detail["version_id"] == obj["version_id"]]
        assert len(mine) == 1 and mine[0].logged
        assert "lists" in mine[0].detail["reason"] and "another producer" in mine[0].detail["reason"]
        (bare,) = [f for f in _flags(first, None, "orphan") if f.detail["version_id"] == stray["VersionId"]]
        assert "no recipe-hash metadata" in bare.detail["reason"] and bare.logged
        assert (await _state(env, h))["state"] == "claimed"
        second = await reconcile.reconcile(env.store, run="t-sweep")
        assert not any(f.logged for f in _flags(second, h, "orphan"))  # the event log holds each flag once
        async with await env.admin() as conn:
            cur = await conn.execute("SELECT count(*) FROM catalog.event WHERE action = 'flag.orphan' "
                                     "AND recipe_hash = %s", (h,))
            assert (await cur.fetchone())[0] == 2  # the output and its recipe file
    asyncio.run(go())


def test_a_recorded_object_gone_from_the_store_fails_its_product(env):
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            h, obj = await w.product(subject, b"will vanish")
        await reconcile.reconcile(env.store, run="t-sweep")
        env.s3().delete_object(Bucket=BUCKET, Key=obj["key"], VersionId=obj["version_id"])
        report = await reconcile.reconcile(env.store, run="t-sweep")
        assert "is not in the store" in report.failed[h]
        assert _flags(report, h, "missing")
        assert (await _current(env, subject))["recipe_hash"] is None
    asyncio.run(go())


async def _check_count(env: Env, obj: dict) -> int:
    async with await env.admin() as conn:
        cur = await conn.execute("SELECT count(*) FROM catalog.object_check WHERE bucket = %s AND key = %s "
                                 "AND version_id = %s", (obj["bucket"], obj["key"], obj["version_id"]))
        return (await cur.fetchone())[0]


def test_an_edit_before_the_first_verify_that_keeps_the_mtime_is_found_by_the_hash(env):
    async def go():
        async with Producer(env) as w:
            h, obj = await w.product(_subject(), b"as committed")
        path = env.path(obj["key"])
        before = path.stat()
        path.write_bytes(b"AS COMMITTED")  # same size, written back with its old mtime (cp -p)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        report = await reconcile.reconcile(env.store, run="t-edit")
        assert "bytes hash to sha256" in report.failed[h]
    asyncio.run(go())


def test_a_touched_object_is_hashed_once_and_then_known(env):
    async def go():
        async with Producer(env) as w:
            h, obj = await w.product(_subject(), b"touched later")
        await reconcile.reconcile(env.store, run="t-check")
        assert await _check_count(env, obj) == 1  # the first verify's hash
        await reconcile.reconcile(env.store, run="t-check")
        assert await _check_count(env, obj) == 1  # known: no hash
        _later(env.path(obj["key"]))
        report = await reconcile.reconcile(env.store, run="t-check")
        assert h not in report.failed and not _flags(report, h)
        assert await _check_count(env, obj) == 2  # hashed once more, same bytes
        assert _preflight_problems(env) == []
        await reconcile.reconcile(env.store, run="t-check")
        assert await _check_count(env, obj) == 2
        async with await env.admin() as conn:
            await conn.execute("SET ROLE owner")
            with pytest.raises(errors.InsufficientPrivilege, match="append-only"):
                await conn.execute("UPDATE catalog.object_check SET size = 0")
    asyncio.run(go())


def _preflight_problems(env: Env) -> list[str]:
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(1) as pool:  # the item runs in its own loop, as the launch does
        return pool.submit(asyncio.run, reconcile.integrity_problems(env.store)).result()


@pytest.mark.parametrize("edit", ["other size", "same size", "touched only"])
def test_an_edit_on_disk_outside_the_gateway_fails_the_product_and_current_moves_back(env, edit):
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            older, _ = await w.product(subject, b"older product", n=0)
            await reconcile.reconcile(env.store, run="t-edit")
            h, obj = await w.product(subject, b"newer product", n=1)
        await reconcile.reconcile(env.store, run="t-edit")
        assert (await _current(env, subject))["recipe_hash"] == h
        path = env.path(obj["key"])
        if edit == "other size":
            path.write_bytes(b"edited by hand")
        elif edit == "same size":
            path.write_bytes(b"NEWER PRODUCT")
        _later(path)
        version = env.s3().head_object(Bucket=BUCKET, Key=obj["key"], VersionId=obj["version_id"])
        assert version["VersionId"] == obj["version_id"]  # the gateway cannot tell (probe P9)
        report = await reconcile.reconcile(env.store, run="t-edit")
        if edit == "touched only":
            assert h not in report.failed and not _flags(report, h)
            assert (await _current(env, subject))["recipe_hash"] == h
            return
        expected = "bytes, recorded" if edit == "other size" else "changed after it was recorded"
        assert expected in report.failed[h] and _flags(report, h, "edited")
        assert (await _state(env, h))["state"] == "failed"
        assert (await _current(env, subject))["recipe_hash"] == older
    asyncio.run(go())


# ---------------------------------------------------------------- promote


def test_the_newest_qualifying_product_wins(env):
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            first, _ = await w.product(subject, b"one", n=0)
            second, _ = await w.product(subject, b"two", n=1)
            unregistered, _ = await w.product(subject, b"three", n=2, tool=f"{fixture.TOOLKIT_NAME}.x_utils.gone")
            broken = await w.claim(subject, n=3)
            obj = w.put(broken, b"four")
            await w.commit(broken, [{**obj, "size": 99}])
            unknown_commit, _ = await w.product(subject, b"five", n=4, toolkit_commit="0123abcd" * 5)
            off_branch, _ = await w.product(subject, b"five b", n=8, toolkit_commit=env.off_branch)
            synthetic, fake = await w.product(subject, b"six", n=5, bucket=SYNTHETIC)
            from_synthetic, child = await w.product(subject, b"seven", n=6, inputs=[fake])
            grandchild, _ = await w.product(subject, b"eight", n=7, inputs=[child])
        report = await reconcile.reconcile(env.store, run="t-promote")
        newer = {unregistered, unknown_commit, off_branch, synthetic, from_synthetic, grandchild}
        assert {first, second} | newer <= set(report.verified) and broken in report.failed
        assert _flags(report, broken, "mismatch")  # the producer's row, not an edit on disk
        assert (await _current(env, subject))["recipe_hash"] == second
        async with await env.admin() as conn:
            history = await catalog.current_history(conn, BUCKET, KIND, subject)
        assert [r["recipe_hash"] for r in history] == [second]
        assert "newest qualifying product" in history[0]["reason"]
    asyncio.run(go())


@pytest.mark.parametrize("flag", ["failed", "undeclared_write", "unverified"])
def test_a_product_whose_committing_call_was_flagged_never_becomes_current(env, flag):
    """The runtime stamps a call receipt's flags on the products the call committed
    (``catalog.stamp_flags``, item S5); a product carrying one is verified but never promoted."""
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            older, _ = await w.product(subject, b"one", n=0)
            newer, _ = await w.product(subject, b"two", n=1)
        async with await env.admin() as conn:
            assert await catalog.stamp_flags(conn, newer, [flag], "run/analyst_worker_0:r1", 1) == 1
        report = await reconcile.reconcile(env.store, run="t-flagged")
        assert {older, newer} <= set(report.verified)
        assert (await _current(env, subject))["recipe_hash"] == older
    asyncio.run(go())


def test_a_stamp_after_promotion_takes_the_pointer_back_and_the_runtime_never_moves_onto_it(env):
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            older, _ = await w.product(subject, b"one", n=0)
            newer, _ = await w.product(subject, b"two", n=1)
        await reconcile.reconcile(env.store, run="t-late-1")
        assert (await _current(env, subject))["recipe_hash"] == newer
        async with reconcile.reconciler_session(env.store, run="t-late-stamp") as conn:  # as the runtime stamps
            await catalog.stamp_flags(conn, newer, ["failed"], "run/analyst_worker_0:r9", 1)
        # The stamp took the pointer off it: no earlier qualifying product was ever current, so none.
        assert (await _current(env, subject))["recipe_hash"] is None
        await reconcile.reconcile(env.store, run="t-late-2")  # the next pass promotes the unflagged one
        assert (await _current(env, subject))["recipe_hash"] == older
        async with reconcile.reconciler_session(env.store, run="t-late-3") as conn:
            pointer = await catalog.current(conn, BUCKET, KIND, subject)
            with pytest.raises(psycopg.errors.InvalidParameterValue, match="carries flags"):
                await catalog.move_current(conn, BUCKET, KIND, subject, newer, pointer["seq"], "try")
        async with await env.admin() as conn:  # nor the runtime's superuser admin
            pointer = await catalog.current(conn, BUCKET, KIND, subject)
            with pytest.raises(psycopg.errors.InvalidParameterValue, match="only the human's own login"):
                await catalog.move_current(conn, BUCKET, KIND, subject, newer, pointer["seq"], "try")
            await catalog.set_human_password(conn, "human secret")
        from auto_research.store.__main__ import _human_dsn

        async with await psycopg.AsyncConnection.connect(_human_dsn(env.store, "human secret"), autocommit=True) as conn:
            pointer = await catalog.current(conn, BUCKET, KIND, subject)  # the human's own login may
            moved = await catalog.move_current(conn, BUCKET, KIND, subject, newer, pointer["seq"], "human override")
            assert moved["status"] == "moved" and moved["current"]["moved_by"] == "ar_human"
    asyncio.run(go())


def test_a_flag_the_human_cleared_no_longer_blocks_promotion(env):
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            older, _ = await w.product(subject, b"one", n=0)
            newer, _ = await w.product(subject, b"two", n=1)
        async with reconcile.reconciler_session(env.store, run="t-clear-stamp") as conn:
            await catalog.stamp_flags(conn, newer, ["failed"], "run/analyst_worker_0:r4", 1)
        await reconcile.reconcile(env.store, run="t-clear-1")
        assert (await _current(env, subject))["recipe_hash"] == older
        async with await env.admin() as conn:  # the human sets its own login's password
            await catalog.set_human_password(conn, "human secret")
        from auto_research.store.__main__ import _human_dsn

        async with await psycopg.AsyncConnection.connect(_human_dsn(env.store, "human secret"), autocommit=True) as conn:
            await catalog.clear_flag(conn, newer, "failed", "exit 1 after a good commit")
            assert await catalog.live_flags(conn, newer, 1) == set()
        await reconcile.reconcile(env.store, run="t-clear-2")
        assert (await _current(env, subject))["recipe_hash"] == newer
    asyncio.run(go())


def test_a_product_made_from_a_flagged_product_never_becomes_current(env):
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            plain, _ = await w.product(subject, b"one", n=0)
            parent, made = await w.product(_subject(), b"parent", n=1)
            child, _ = await w.product(subject, b"child", n=2, inputs=[made])
        async with await env.admin() as conn:
            await catalog.stamp_flags(conn, parent, ["unverified"], "run/analyst_worker_0:r3", 1)
        await reconcile.reconcile(env.store, run="t-ancestor")
        assert (await _current(env, subject))["recipe_hash"] == plain
    asyncio.run(go())



@pytest.mark.xfail(strict=True, reason="flag_generation G2: the qualifier reads the flags of the candidate's own "
                                       "generation and of each input's generation")
def test_a_product_whose_failed_generations_were_stamped_becomes_current_at_the_generation_that_committed(env):
    """Step 7: acquire gave up twice (generations 1 and 2, each stamped ``failed`` by the runtime), then a
    third generation committed; the reconciler verifies and promotes it. Each failed generation keeps its
    stamp."""
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            h = await w.claim(subject)
            for receipt, generation in (("run/acquire:r46", 1), ("run/acquire:r47", 2)):
                await w.fail(h, "the archive answered 404")
                async with reconcile.reconciler_session(env.store, run=f"t-s7-{generation}") as conn:
                    await catalog.stamp_flags(conn, h, ["failed"], receipt, generation)
                assert await w.claim(subject) == h
            obj = w.put(h, b"generation 3")
            await w.commit(h, [obj, w.finish(h, [obj])])
        report = await reconcile.reconcile(env.store, run="t-s7")
        assert h in report.verified
        assert (await _current(env, subject))["recipe_hash"] == h
        async with await env.admin() as conn:
            assert [await catalog.live_flags(conn, h, g) for g in (1, 2, 3)] == [{"failed"}, {"failed"}, set()]
    asyncio.run(go())


@pytest.mark.xfail(strict=True, reason="flag_generation G1: a stamp names its generation")
def test_a_product_made_from_a_flagged_generation_never_becomes_current_after_its_parent_is_made_again(env):
    """Guard (flag_generation; fails today only on the stamp's generation argument): the child's recipe input is the parent's flagged generation 1; the parent,
    retired by a unit and made again cleanly at generation 2, does not lend the child its clean flags."""
    from auto_research.store import retire as store_retire

    async def go():
        subject, parent_subject = _subject(), _subject()
        async with Producer(env) as w:
            plain, _ = await w.product(subject, b"one", n=0)
            parent, made = await w.product(parent_subject, b"parent", n=1)
            async with reconcile.reconciler_session(env.store, run="t-gen-parent") as conn:
                await catalog.stamp_flags(conn, parent, ["failed"], "run/analyst_worker_0:r5", 1)
            child, _ = await w.product(subject, b"child", n=2, inputs=[made])
            async with reconcile.reconciler_session(env.store, run="t-gen-retire") as conn:
                await store_retire.retire_product(env.store, parent, "frees space", conn=conn,
                                                  unit={"run": "t-gen-retire", "instance": "reviewer"})
            assert await w.claim(parent_subject, n=1) == parent  # made again: generation 2
            again = w.put(parent, b"parent again")
            await w.commit(parent, [again, w.finish(parent, [again])])
        await reconcile.reconcile(env.store, run="t-gen-ancestor")
        assert (await _current(env, subject))["recipe_hash"] == plain
    asyncio.run(go())

def test_two_buckets_sharing_a_subject_keep_their_own_pointers(env):
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            here, _ = await w.product(subject, b"in alpha", n=0)
            there, _ = await w.product(subject, b"in beta", n=1, bucket="beta")
        report = await reconcile.reconcile(env.store, run="t-buckets")
        moved = {(p["bucket"], p["recipe_hash"]) for p in report.promoted if p["subject"] == subject}
        assert moved == {(BUCKET, here), ("beta", there)}
        async with await env.admin() as conn:
            assert (await catalog.current(conn, BUCKET, KIND, subject))["recipe_hash"] == here
            assert (await catalog.current(conn, "beta", KIND, subject))["recipe_hash"] == there
    asyncio.run(go())


def test_the_registered_tools_default_to_the_declared_toolkits_manifests(env):
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            h, _ = await w.product(subject, b"default tools", n=0)
            await w.product(subject, b"unknown tool", n=1, tool=f"{fixture.TOOLKIT_NAME}.x_utils.gone")
        await reconcile.reconcile(env.store, run="t-promote")
        assert (await _current(env, subject))["recipe_hash"] == h
    asyncio.run(go())


def test_a_human_override_holds_until_a_newer_product_qualifies(env):
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            old, _ = await w.product(subject, b"old", n=0)
            new, _ = await w.product(subject, b"new", n=1)
            await reconcile.reconcile(env.store, run="t-promote")
            pointer = await _current(env, subject)
            assert pointer["recipe_hash"] == new
            async with await env.admin() as admin:  # the runtime's admin role: a runtime move, held by nothing
                await catalog.move_current(admin, BUCKET, KIND, subject, old, pointer["seq"], "admin")
            await reconcile.reconcile(env.store, run="t-promote")
            pointer = await _current(env, subject)
            assert pointer["recipe_hash"] == new
            async with await _human(env) as human:  # the human's own login rolls back
                moved = await catalog.move_current(human, BUCKET, KIND, subject, old, pointer["seq"], "roll back")
            assert moved["status"] == "moved" and moved["current"]["human_override"] is True
            report = await reconcile.reconcile(env.store, run="t-promote")
            assert not [p for p in report.promoted if p["kind"] == KIND and p["recipe_hash"] in (old, new)]
            assert (await _current(env, subject))["recipe_hash"] == old
            newest, _ = await w.product(subject, b"newest", n=2)
        await reconcile.reconcile(env.store, run="t-promote")
        assert (await _current(env, subject))["recipe_hash"] == newest
    asyncio.run(go())


def _interleave(monkeypatch, env, move):
    """After the reconciler reads a pointer, ``move(admin, pointer)`` moves it first (a real concurrent
    mover, so the reconciler's compare-and-swap meets a newer seq)."""
    real = catalog.current

    async def current_then_move(conn, bucket, kind, subject):
        pointer = await real(conn, bucket, kind, subject)
        if subject == env.contended:
            async with await env.admin() as admin:
                await move(admin, pointer)
        return pointer

    monkeypatch.setattr(catalog, "current", current_then_move)


def test_a_demotion_by_the_admin_fallback_does_not_block_re_promotion(env):
    """A stamp through the admin role (the runtime without a reconciler login) takes the pointer off its
    product; that move is the runtime's, so the next pass promotes the earlier product again."""
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            older, _ = await w.product(subject, b"older", n=0)
            newer, _ = await w.product(subject, b"newer", n=1)
        await reconcile.reconcile(env.store, run="t-fallback")
        assert (await _current(env, subject))["recipe_hash"] == newer
        async with await env.admin() as admin:
            await catalog.stamp_flags(admin, newer, ["failed"], "run/analyst_worker_0:r7", 1)
        pointer = await _current(env, subject)
        assert (pointer["recipe_hash"], pointer["moved_by"], pointer["human_override"]) == (
            None, env.store.catalog.admin_user, False)
        await reconcile.reconcile(env.store, run="t-fallback")
        assert (await _current(env, subject))["recipe_hash"] == older
    asyncio.run(go())


@pytest.mark.parametrize("who", ["the admin impersonating the human", "the human's own session"])
def test_a_demotion_is_never_a_human_override(env, who):
    """Only the human's own move_current is an override: a demotion (here a stamp) holds nothing,
    whoever's session ran it, and an impersonation records the login that authenticated."""
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            older, _ = await w.product(subject, b"older", n=0)
            newer, _ = await w.product(subject, b"newer", n=1)
        await reconcile.reconcile(env.store, run="t-demote")
        human = await _human(env)  # sets the human's password
        try:
            if who == "the human's own session":
                await catalog.stamp_flags(human, newer, ["failed"], "run/analyst_worker_0:r8", 1)
            else:
                async with await env.admin() as admin:
                    await admin.execute(f"SET SESSION AUTHORIZATION {catalog.HUMAN_ROLE}")
                    await catalog.stamp_flags(admin, newer, ["failed"], "run/analyst_worker_0:r8", 1)
        finally:
            await human.close()
        pointer = await _current(env, subject)
        assert pointer["recipe_hash"] is None and pointer["human_override"] is False
        if who != "the human's own session":
            assert pointer["moved_by"] == env.store.catalog.admin_user  # the login that authenticated
        await reconcile.reconcile(env.store, run="t-demote")
        assert (await _current(env, subject))["recipe_hash"] == older
    asyncio.run(go())


def test_a_compare_and_swap_mismatch_rereads_and_decides_again(env, monkeypatch):
    async def go():
        subject = env.contended = _subject()
        async with Producer(env) as w:
            old, _ = await w.product(subject, b"old", n=0)
            await reconcile.reconcile(env.store, run="t-cas")
            new, _ = await w.product(subject, b"new", n=1)
        moved_once = []

        async def human_moves_once(_admin, pointer):
            if not moved_once:  # the human re-points at the old product between read and swap
                async with await _human(env) as human:
                    moved_once.append(await catalog.move_current(human, BUCKET, KIND, subject, old, pointer["seq"],
                                                                 "human: keep the old one"))
        _interleave(monkeypatch, env, human_moves_once)
        report = await reconcile.reconcile(env.store, run="t-cas")
        monkeypatch.undo()
        assert moved_once[0]["status"] == "moved"
        assert new in report.verified and not [p for p in report.promoted if p["recipe_hash"] == new]
        assert (await _current(env, subject))["recipe_hash"] == old  # the re-read saw the human's move
        async with await env.admin() as conn:
            cur = await conn.execute("SELECT count(*) FROM catalog.event WHERE action = 'move_current.mismatch' "
                                     "AND recipe_hash = %s", (new,))
            assert (await cur.fetchone())[0] == 1
    asyncio.run(go())


def test_a_pointer_that_moves_under_every_attempt_is_flagged_not_chased(env, monkeypatch):
    async def go():
        subject = env.contended = _subject()
        async with Producer(env) as w:
            a, _ = await w.product(subject, b"a", n=0)
            b, _ = await w.product(subject, b"b", n=1)
            await reconcile.reconcile(env.store, run="t-cas")
            c, _ = await w.product(subject, b"c", n=2)
        other = reconcile._login_name("t-cas-other")

        async def rival_reconciler(admin, pointer):  # another reconciler login, moving between a and b
            target = a if pointer["recipe_hash"] != a else b
            async with await psycopg.AsyncConnection.connect(
                    make_conninfo(env.store.admin_dsn(), user=other, password="x"), autocommit=True) as rival:
                await catalog.move_current(rival, BUCKET, KIND, subject, target, pointer["seq"], "rival")
        async with await env.admin() as admin:
            await catalog.issue_role(admin, name=other, role_class="reconciler", run="t", password="x",
                                     valid_until=datetime.now(UTC) + timedelta(hours=1))
        try:
            _interleave(monkeypatch, env, rival_reconciler)
            report = await reconcile.reconcile(env.store, run="t-cas")
        finally:
            monkeypatch.undo()
            async with await env.admin() as admin:
                await catalog.end_role(admin, name=other)
        (flag,) = [f for f in _flags(report, None, "promotion_contended") if f.detail["subject"] == subject]
        assert str(reconcile.PROMOTE_ATTEMPTS) in flag.detail["reason"]
        assert (await _current(env, subject))["recipe_hash"] in (a, b)
    asyncio.run(go())


def test_a_pointer_never_moves_back_to_an_older_product(env):
    async def go():
        subject = _subject()
        rival = reconcile._login_name("t-forward-other")
        async with Producer(env) as w:
            older, _ = await w.product(subject, b"older", n=0)
            await reconcile.reconcile(env.store, run="t-forward")
            newer, _ = await w.product(subject, b"newer", n=1, tool=f"{fixture.TOOLKIT_NAME}.x_utils.gone")
        async with await env.admin() as admin:  # a run whose toolkit holds that tool made it current
            await catalog.issue_role(admin, name=rival, role_class="reconciler", run="t", password="x",
                                     valid_until=datetime.now(UTC) + timedelta(hours=1))
        try:
            async with await psycopg.AsyncConnection.connect(
                    make_conninfo(env.store.admin_dsn(), user=rival, password="x"), autocommit=True) as other:
                await reconcile.reconcile(env.store, run="t-forward-other", conn=other)  # verifies newer
                pointer = await catalog.current(other, BUCKET, KIND, subject)
                await catalog.move_current(other, BUCKET, KIND, subject, newer, pointer["seq"], "its own toolkit")
        finally:
            async with await env.admin() as admin:
                await catalog.end_role(admin, name=rival)
        report = await reconcile.reconcile(env.store, run="t-forward")
        assert not [p for p in report.promoted if p["kind"] == KIND and p["recipe_hash"] == older]
        assert (await _current(env, subject))["recipe_hash"] == newer
    asyncio.run(go())


def test_a_product_committed_during_the_pass_is_left_for_the_next_one(env, monkeypatch):
    async def go():
        subject = _subject()
        real, committed = reconcile._rows, []

        async def rows_then_commit(conn, name):
            rows = await real(conn, name)
            if not committed:  # after the listing, before the products are checked
                async with Producer(env) as w:
                    committed.append(await w.product(subject, b"late arrival"))
            return rows
        monkeypatch.setattr(reconcile, "_rows", rows_then_commit)
        report = await reconcile.reconcile(env.store, run="t-race")
        monkeypatch.undo()
        h, _ = committed[0]
        assert h not in report.failed and h not in report.verified and not _flags(report, h)
        assert (await _state(env, h))["state"] == "committed"
        assert h in (await reconcile.reconcile(env.store, run="t-race")).verified
    asyncio.run(go())


# ---------------------------------------------------------------- recency by sequence, never by clock
# (user ruling 2026-11-30: the host's wall clock steps backwards under load, seen 2.7 s on WSL2). The
# catalog's clock cannot be moved, so each test writes the recorded time out of order, as a step would.


async def _step_back(env: Env, *, product: str | None = None, objects_of: str | None = None,
                     seconds: int = 3600) -> None:
    """Record ``product``'s claim time, or ``objects_of``'s object rows' times, ``seconds`` earlier: what
    a backward clock step leaves (object rows are append-only, so the admin bypasses the trigger)."""
    async with await env.admin() as conn:
        if product is not None:
            await conn.execute("UPDATE catalog.product SET claimed_at = claimed_at - make_interval(secs => %s) "
                               "WHERE recipe_hash = %s", (seconds, product))
        if objects_of is not None:
            async with conn.transaction():
                await conn.execute("SET LOCAL session_replication_role = replica")
                await conn.execute("UPDATE catalog.object SET created_at = created_at - make_interval(secs => %s) "
                                   "WHERE recipe_hash = %s", (seconds, objects_of))


def test_the_newest_product_is_the_latest_claim_whatever_its_recorded_claim_time(env):
    """Promotion's "newest" and "forward only" follow the claim events' order: a product claimed later but
    recorded as claimed earlier (a backward step) is still the newer one, and a pointer still moves to it."""
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            older, _ = await w.product(subject, b"older", n=0)
            newer, _ = await w.product(subject, b"newer", n=1)
        await _step_back(env, product=newer)
        await reconcile.reconcile(env.store, run="t-seq-newest")
        assert (await _current(env, subject))["recipe_hash"] == newer
        async with Producer(env) as w:
            newest, _ = await w.product(subject, b"newest", n=2)
        await _step_back(env, product=newest, seconds=7200)  # recorded before the current product
        await reconcile.reconcile(env.store, run="t-seq-newest")
        assert (await _current(env, subject))["recipe_hash"] == newest
    asyncio.run(go())


def test_a_human_override_yields_to_a_product_claimed_after_it_whatever_its_recorded_claim_time(env):
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            old, _ = await w.product(subject, b"old", n=0)
            new, _ = await w.product(subject, b"new", n=1)
            await reconcile.reconcile(env.store, run="t-seq-override")
            pointer = await _current(env, subject)
            async with await _human(env) as human:
                moved = await catalog.move_current(human, BUCKET, KIND, subject, old, pointer["seq"], "keep old")
            assert moved["current"]["human_override"] is True
            await reconcile.reconcile(env.store, run="t-seq-override")
            assert (await _current(env, subject))["recipe_hash"] == old  # the override holds against `new`
            later, _ = await w.product(subject, b"claimed after the move", n=2)
        await _step_back(env, product=later)  # recorded as claimed before the human's move
        await reconcile.reconcile(env.store, run="t-seq-override")
        assert (await _current(env, subject))["recipe_hash"] == later
    asyncio.run(go())


def test_a_pointer_whose_move_no_event_records_stops_the_pass_naming_it(env):
    """Main's ruling: a human override whose recency cannot be read raises, naming the pointer, never a
    silent 0 that would drop the override."""
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            old, _ = await w.product(subject, b"old", n=0)
            await w.product(subject, b"new", n=1)
        await reconcile.reconcile(env.store, run="t-seq-lost")
        pointer = await _current(env, subject)
        async with await _human(env) as human:
            await catalog.move_current(human, BUCKET, KIND, subject, old, pointer["seq"], "keep old")
        async with await env.admin() as conn:  # a pointer row no move event records
            await conn.execute("UPDATE catalog.current SET seq = seq + 100 WHERE bucket = %s AND kind = %s "
                               "AND subject = %s", (BUCKET, KIND, subject))
        try:
            with pytest.raises(catalog.CatalogError, match=f"pointer of .{BUCKET}, {KIND}, {subject}. at seq"):
                await reconcile.reconcile(env.store, run="t-seq-lost")
        finally:  # the module's store is shared: later passes read every pointer
            async with await env.admin() as conn:
                await conn.execute("UPDATE catalog.current SET seq = seq - 100 WHERE bucket = %s AND kind = %s "
                                   "AND subject = %s", (BUCKET, KIND, subject))
        assert (await _current(env, subject))["recipe_hash"] == old
    asyncio.run(go())


def test_a_product_committed_during_the_pass_is_left_for_the_next_one_whatever_its_recorded_time(
        env, monkeypatch):
    """The pass's snapshot is an object id, not a time: a row committed after the listing began, recorded
    as written before it (a backward step), gets no verdict this pass, never a "missing" failure."""
    async def go():
        subject = _subject()
        real, committed = reconcile._rows, []

        async def rows_then_commit(conn, name):
            rows = await real(conn, name)
            if not committed:  # after the listing, before the products are checked
                async with Producer(env) as w:
                    committed.append(await w.product(subject, b"late arrival, early clock"))
                await _step_back(env, objects_of=committed[0][0])
            return rows
        monkeypatch.setattr(reconcile, "_rows", rows_then_commit)
        report = await reconcile.reconcile(env.store, run="t-seq-race")
        monkeypatch.undo()
        h, _ = committed[0]
        assert h not in report.failed and not _flags(report, h)
        assert (await _state(env, h))["state"] == "committed"
        assert h in (await reconcile.reconcile(env.store, run="t-seq-race")).verified
    asyncio.run(go())


def _toolkit_catalog_query() -> str:
    """The configured toolkit's ``data_catalog`` query (``catalog_utils/lib/catalog_read.py`` ``_QUERY``),
    read as data: the toolkit's CI store gives its tests no admin role to record a time out of order."""
    import ast

    from tests.test_toolkit_store import _toolkit_root

    source = (_toolkit_root() / "catalog_utils" / "lib" / "catalog_read.py").read_text(encoding="utf-8")
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and [t.id for t in node.targets if isinstance(t, ast.Name)] == ["_QUERY"]:
            return ast.literal_eval(node.value)
    raise AssertionError("catalog_read.py assigns no _QUERY literal")


def test_the_toolkits_data_catalog_lists_what_was_claimed_after_current_whatever_its_recorded_time(env):
    """The toolkit's listing follows the reconciler's recency (claim event ids): a product claimed after
    the current one but recorded as claimed before it is listed, newest first."""
    query = _toolkit_catalog_query()

    async def go():
        subject = _subject()
        async with Producer(env) as w:
            current, _ = await w.product(subject, b"current", n=0)
            await reconcile.reconcile(env.store, run="t-seq-toolkit")
            assert (await _current(env, subject))["recipe_hash"] == current
            later, _ = await w.product(subject, b"claimed later", n=1, tool=f"{fixture.TOOLKIT_NAME}.x_utils.gone")
        await _step_back(env, product=later)  # recorded before the current product's claim
        async with await env.admin() as conn:
            cur = await conn.execute(query, {"bucket": BUCKET, "kind": KIND, "subject": subject})
            listed = [row[4] for row in await cur.fetchall()]
        assert listed == [later, current]
    asyncio.run(go())


def test_two_extra_versions_give_one_nondeterministic_verdict(env):
    async def go():
        async with Producer(env) as w:
            h, obj = await w.product(_subject(), b"first output")
        for body in (b"second output", b"third output"):
            env.s3().put_object(Bucket=BUCKET, Key=obj["key"], Body=body, Metadata={reconcile.META_RECIPE_HASH: h})
        report = await reconcile.reconcile(env.store, run="t-nondet")
        assert h in report.nondeterministic and not _flags(report, h, "verdict_refused")
        assert (await _state(env, h))["state"] == "nondeterministic"
    asyncio.run(go())


def test_a_row_in_a_bucket_the_store_does_not_declare_gets_no_verdict(env):
    async def go():
        async with Producer(env) as w:
            h = await w.claim(_subject())
            await w.commit(h, [{"store": "db", "bucket": "zeta", "key": "k", "version_id": "v1",
                                "sha256": "2" * 64, "size": 1}])
        report = await reconcile.reconcile(env.store, run="t-bucket")
        assert h not in report.failed and h not in report.verified
        (flag,) = _flags(report, h, "unchecked")
        assert "zeta is not one the store declares" in flag.detail["reason"]
        assert (await _state(env, h))["state"] == "committed"
    asyncio.run(go())


def test_an_owner_restarting_after_expiry_is_a_new_generation_and_its_old_files_are_not_adopted(env):
    async def go():
        async with Producer(env) as w:
            subject = _subject()
            h = await w.claim(subject, lease=SHORT_LEASE)
            old = w.put(h, b"first attempt")
            w.finish(h, [old])  # complete, but not committed before the lease ran out
            await asyncio.sleep(LEASE_WAIT_S)
            await w.claim(subject, lease=SHORT_LEASE)  # the same owner starts over: generation 2
            assert w.claims[h]["generation"] == 2
            await asyncio.sleep(LEASE_WAIT_S)
        report = await reconcile.reconcile(env.store, run="t-restart")
        assert h not in report.adopted
        reasons = [f.detail["reason"] for f in _flags(report, h, "orphan")]
        assert reasons and all("was written by generation 1; the claim is at 2" in r for r in reasons), reasons
    asyncio.run(go())


@pytest.mark.parametrize("fault", ["a listed size the version does not have", "its own sha256 metadata wrong",
                                   "no toolkit-commit metadata"])
def test_a_recipe_file_that_does_not_vouch_for_its_production_adopts_nothing(env, fault):
    async def go():
        async with Producer(env) as w:
            h = await w.claim(_subject(), lease=SHORT_LEASE)
            obj = w.put(h, b"an output")
            if fault == "a listed size the version does not have":
                w.finish(h, [obj], listed=[{**obj, "size": obj["size"] + 1}])
            else:
                claim = w.claims[h]
                body = reconcile.RecipeFile(recipe_hash=h, generation=claim["generation"], recipe=claim["recipe"],
                                            objects=[{k: obj[k] for k in ("key", "version_id", "sha256", "size")}])
                meta = ({reconcile.META_SHA256: "3" * 64} if fault == "its own sha256 metadata wrong"
                        else {reconcile.META_TOOLKIT_COMMIT: None})
                w.put(h, body.model_dump_json().encode(), name=reconcile.RECIPE_FILE, meta=meta)
            await asyncio.sleep(LEASE_WAIT_S)
        report = await reconcile.reconcile(env.store, run="t-recipe")
        assert h not in report.adopted and _flags(report, h, "orphan")
        expected = {"a listed size the version does not have": "a size or sha256 the version does not carry",
                    "its own sha256 metadata wrong": "is not the sha256 of its bytes",
                    "no toolkit-commit metadata": "lacks toolkit-commit"}[fault]
        assert all(expected in f.detail["reason"] for f in _flags(report, h, "orphan"))
    asyncio.run(go())


def test_two_reconcilers_adopting_at_once_leave_no_refusal_behind(env):
    async def go():
        async with Producer(env) as w:
            h = await w.claim(_subject(), lease=SHORT_LEASE)
            obj = w.put(h, b"adopted once")
            w.finish(h, [obj])
            await asyncio.sleep(LEASE_WAIT_S)
        first, second = await asyncio.gather(reconcile.reconcile(env.store, run="t-twin-a"),
                                              reconcile.reconcile(env.store, run="t-twin-b"))
        assert (h in first.adopted) != (h in second.adopted)
        assert not _flags(first, h, "adopt_refused") and not _flags(second, h, "adopt_refused")
        assert (await _state(env, h))["state"] == "verified"
    asyncio.run(go())


def test_a_second_version_with_the_same_bytes_is_hashed_once(env):
    async def go():
        async with Producer(env) as w:
            h, obj = await w.product(_subject(), b"same bytes twice")
        again = env.s3().put_object(Bucket=BUCKET, Key=obj["key"], Body=b"same bytes twice",
                                    Metadata={reconcile.META_RECIPE_HASH: h})
        twin = {**obj, "version_id": again["VersionId"]}
        for _ in range(2):
            report = await reconcile.reconcile(env.store, run="t-twin")
            assert h not in report.nondeterministic
        assert await _check_count(env, twin) == 1
    asyncio.run(go())


def test_the_runtime_passes_the_reconcilers_own_least_privilege_keys(env):
    async def go():
        from auto_research.store import keys

        subject = _subject()
        async with Producer(env) as w:
            h = await w.claim(subject, lease=SHORT_LEASE)
            obj = w.put(h, b"adopted with reader keys")
            w.finish(h, [obj])
            await asyncio.sleep(LEASE_WAIT_S)
        credentials = await keys.issue(env.store, "reconciler", "reconciler", "t-keys")
        try:
            async with await psycopg.AsyncConnection.connect(credentials.dsn(), autocommit=True) as conn:
                report = await reconcile.reconcile(env.store, run="t-keys", conn=conn, s3=credentials)
            with pytest.raises(Exception, match="AccessDenied"):  # the keys write nothing
                reconcile._client(env.store, credentials).put_object(Bucket=BUCKET, Key="x", Body=b"x")
        finally:
            await keys.revoke(env.store, "reconciler", "t-keys")
        assert h in report.adopted and h in report.verified
        assert (await _current(env, subject))["recipe_hash"] == h
    asyncio.run(go())


# ---------------------------------------------------------------- login, flag function, preflight


def test_the_reconciler_login_is_ended_after_the_pass(env):
    async def go():
        await reconcile.reconcile(env.store, run="t-login")
        async with await env.admin() as conn:
            cur = await conn.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname = %s",
                                     (reconcile._login_name("t-login"),))
            assert (await cur.fetchone())[0] is False
        await catalog.check_schema(env.store.admin_dsn())
    asyncio.run(go())


def test_only_the_reconciler_flags_and_a_flag_is_logged_once(env):
    async def go():
        async with reconcile.reconciler_session(env.store, run="t-flag") as conn:
            cur = await conn.execute("SELECT catalog.flag('orphan', NULL, %s)", (Jsonb({"key": "k1"}),))
            assert (await cur.fetchone())[0] is True
            cur = await conn.execute("SELECT catalog.flag('orphan', NULL, %s)", (Jsonb({"key": "k1"}),))
            assert (await cur.fetchone())[0] is False
            with pytest.raises(errors.InvalidParameterValue):
                await conn.execute("SELECT catalog.flag('Bad Action', NULL, '{}')")
        async with Producer(env) as w:
            with pytest.raises(errors.InsufficientPrivilege):
                await w.conn.execute("SELECT catalog.flag('orphan', NULL, '{}')")
    asyncio.run(go())


def _preflight_item() -> str | None:
    checks = Preflight()
    checks.register("store_integrity", dict(build_default_preflight()._checks)["store_integrity"])
    try:
        asyncio.run(checks.run_checklist())
    except PreflightError as exc:
        return str(exc)
    return None


def test_the_preflight_item_names_an_edited_object_until_a_pass_fails_its_product(env):
    async def setup():
        await reconcile.reconcile(env.store, run="t-preflight")
        async with Producer(env) as w:
            h, obj = await w.product(_subject(), b"checked at launch")
        await reconcile.reconcile(env.store, run="t-preflight")
        return h, obj
    h, obj = asyncio.run(setup())
    assert _preflight_item() is None
    env.path(obj["key"]).write_bytes(b"CHECKED AT LAUNCH")  # same size: found by mtime, then hash
    _later(env.path(obj["key"]))
    message = _preflight_item()
    assert f"product {h[:12]}" in message and "changed after it was recorded" in message
    assert asyncio.run(_state(env, h))["state"] == "verified"  # the item only checks
    asyncio.run(reconcile.reconcile(env.store, run="t-preflight"))
    assert _preflight_item() is None


# ---------------------------------------------------------------- the human retires a product


HUMAN_SECRET = "human secret"


def _human_file(env: Env, tmp_path: Path) -> list[str]:
    """The human's password file (its own, mode 600), the password set through the admin role."""
    async def set_password():
        async with await env.admin() as admin:
            await catalog.set_human_password(admin, HUMAN_SECRET)
    asyncio.run(set_password())
    secret = tmp_path / "human.pw"
    secret.write_text(HUMAN_SECRET + "\n")
    secret.chmod(0o600)
    return ["--password-file", str(secret)]


def _retire(*args: str) -> None:
    from auto_research.store.__main__ import main

    assert main(["retire", "--store", "db", *args]) == 0


def _versions(env: Env, key: str) -> list[str]:
    listed = env.s3().list_object_versions(Bucket=BUCKET, Prefix=key)
    return [v["VersionId"] for v in listed.get("Versions", []) if v["Key"] == key]


async def _events(env: Env, recipe_hash: str, action: str) -> list[dict]:
    async with await env.admin() as conn:
        cur = await conn.execute("SELECT actor, detail FROM catalog.event WHERE recipe_hash = %s AND action = %s "
                                 "ORDER BY id", (recipe_hash, action))
        return [{"actor": a, **d} for a, d in await cur.fetchall()]


def test_a_retired_current_product_hands_its_pointer_to_the_newest_qualifying_other_and_its_bytes_go(
        env, tmp_path, capsys):
    """The pointer moves by the reconciler's rule (newest qualifying: a flagged product is passed over),
    in one transaction with the retirement; every version of the product goes, an unrecorded one carrying
    its recipe hash too; a reconciler pass after it flags nothing about it and keeps the pointer."""
    pw = _human_file(env, tmp_path)

    async def setup():
        subject = _subject()
        async with Producer(env) as w:
            older, _ = await w.product(subject, b"older", n=0)
            flagged, _ = await w.product(subject, b"flagged", n=1)
            newest, obj = await w.product(subject, b"newest", n=2)
            stray = w.put(newest, b"a stray upload", name="stray.dat")  # no row records it
        await reconcile.reconcile(env.store, run="t-retire")
        async with reconcile.reconciler_session(env.store, run="t-retire") as conn:
            await catalog.stamp_flags(conn, flagged, ["failed"], "run/analyst_worker_0:r9", 1)
        assert (await _current(env, subject))["recipe_hash"] == newest
        return subject, older, newest, obj, stray
    subject, older, newest, obj, stray = asyncio.run(setup())
    async def recorded():
        async with await env.admin() as conn:
            return await catalog.objects(conn, newest)
    keys = [o["key"] for o in asyncio.run(recorded())] + [stray["key"]]
    assert all(_versions(env, k) for k in keys)
    capsys.readouterr()
    _retire("--recipe", newest, "--reason", "superseded; frees 3 GiB", *pw)
    printed = capsys.readouterr().out
    assert f"now points at {older[:12]}" in printed and "deleted 3 object version(s)" in printed

    async def check():
        assert (await _state(env, newest))[("state")] == "retired"
        pointer = await _current(env, subject)
        assert (pointer["recipe_hash"], pointer["moved_by"], pointer["human_override"]) == (older, "ar_human", False)
        async with await env.admin() as conn:
            last = (await catalog.current_history(conn, BUCKET, KIND, subject))[-1]
        assert (last["recipe_hash"], last["previous"], last["seq"]) == (older, newest, pointer["seq"])
        [retired] = await _events(env, newest, "retire")
        assert retired["actor"] == "ar_human" and retired["reason"] == "superseded; frees 3 GiB"
        assert {o["key"] for o in retired["objects"]} == set(keys) - {stray["key"]}
        [deleted] = await _events(env, newest, "retire.deleted")
        assert {d["key"] for d in deleted["deleted"]} == set(keys) and deleted["absent"] == []
        report = await reconcile.reconcile(env.store, run="t-retire-after")
        assert not _flags(report, newest) and newest not in report.failed
        assert (await _current(env, subject))["recipe_hash"] == older
    asyncio.run(check())
    assert not any(_versions(env, k) for k in keys)


def test_retiring_the_only_product_leaves_its_pointer_at_none_and_the_catalog_records_it_retired(env, tmp_path):
    pw = _human_file(env, tmp_path)

    async def setup():
        subject = _subject()
        async with Producer(env) as w:
            only, _ = await w.product(subject, b"only")
        await reconcile.reconcile(env.store, run="t-retire-only")
        return subject, only
    subject, only = asyncio.run(setup())
    _retire("--recipe", only, "--reason", "not needed", *pw)

    async def check():
        assert (await _current(env, subject))["recipe_hash"] is None
        await reconcile.reconcile(env.store, run="t-retire-only")  # nothing qualifies, nothing is flagged
        assert (await _current(env, subject))["recipe_hash"] is None
        retired = await _state(env, only)
        assert (retired["state"], retired["reason"]) == ("retired", "not needed")
    asyncio.run(check())


def test_an_abandoned_claim_is_retired_and_its_partial_bytes_freed(env, tmp_path):
    """Main's ruling Q4: an expired claim the reconciler cannot adopt (no recipe file) may be retired;
    its partial upload goes, and its owner's late commit is refused."""
    pw = _human_file(env, tmp_path)

    async def setup():
        w = await Producer(env).__aenter__()
        h = await w.claim(_subject(), lease=SHORT_LEASE)
        partial = w.put(h, b"half an upload")
        return w, h, partial
    w, h, partial = asyncio.run(setup())
    time.sleep(LEASE_WAIT_S)
    _retire("--recipe", h, "--reason", "abandoned production", *pw)
    assert not _versions(env, partial["key"])

    async def late():
        try:
            with pytest.raises(errors.InvalidParameterValue, match="is retired, not claimed"):
                await w.commit(h, [partial])
        finally:
            await w.__aexit__(None, None, None)
    asyncio.run(late())
    assert asyncio.run(_state(env, h))["state"] == "retired"


def test_retire_is_the_humans_own_act_with_a_reason_on_a_finished_product(env, tmp_path):
    """Refused: a blank reason, an unknown recipe, a product being made, an already retired one, and
    every login but the human's (the runtime's superuser admin, its reconciler, a producer)."""
    from auto_research.store.__main__ import main

    pw = _human_file(env, tmp_path)

    async def setup():
        async with Producer(env) as w:
            done, _ = await w.product(_subject(), b"finished")
            making = await w.claim(_subject())
        return done, making
    done, making = asyncio.run(setup())
    with pytest.raises(SystemExit) as blank:
        main(["retire", "--store", "db", "--recipe", done, "--reason", "   ", *pw])
    assert blank.value.code == 2  # the parser's refusal: nothing ran
    with pytest.raises(SystemExit, match="no product"):
        _retire("--recipe", "0" * 64, "--reason", "x", *pw)
    with pytest.raises(SystemExit, match="is being made"):
        _retire("--recipe", making, "--reason", "x", *pw)

    async def logins():
        async with await env.admin() as admin:  # the runtime's superuser, also impersonating the human
            with pytest.raises(errors.InsufficientPrivilege, match="human's own login"):
                await catalog.retire(admin, done, "x", None, None)
            await admin.execute("SET SESSION AUTHORIZATION ar_human")
            with pytest.raises(errors.InsufficientPrivilege, match="human's own login"):
                await catalog.retire(admin, done, "x", None, None)
        async with reconcile.reconciler_session(env.store, run="t-retire-who") as conn:
            with pytest.raises(errors.InsufficientPrivilege):
                await catalog.retire(conn, done, "x", None, None)
        async with Producer(env) as w:
            with pytest.raises(errors.InsufficientPrivilege):
                await catalog.retire(w.conn, done, "x", None, None)
        async with await _human(env) as human:
            with pytest.raises(errors.InvalidParameterValue, match="give the reason"):
                await catalog.retire(human, done, " ", None, None)
    asyncio.run(logins())
    assert asyncio.run(_state(env, done))["state"] == "committed"
    _retire("--recipe", done, "--reason", "x", *pw)
    with pytest.raises(SystemExit, match="retired by the human on .*nothing is left to do"):
        _retire("--recipe", done, "--reason", "again", *pw)

    async def sql_refuses_twice():
        async with await _human(env) as human:
            with pytest.raises(errors.InvalidParameterValue, match="already retired"):
                await catalog.retire(human, done, "again", None, None)
            with pytest.raises(errors.InvalidParameterValue, match="already recorded"):
                await catalog.retire_done(human, done, [], [])
    asyncio.run(sql_refuses_twice())


def test_a_retire_cut_short_leaves_nothing_flagged_or_readable_and_running_it_again_completes_it(
        env, tmp_path, monkeypatch, capsys):
    """A crash between the catalog's retirement and the end of the deletion: the product is retired with
    bytes left; the reconciler flags nothing about it (left or gone), every read of it is refused with
    the date and reason, its recipe is never claimed again, and retire run again deletes the rest."""
    from auto_research.provenance.inputs import RetiredRecord
    from auto_research.store.records import RetiredText, StoreRecords

    pw = _human_file(env, tmp_path)

    async def setup():
        subject = _subject()
        async with Producer(env) as w:
            h, obj = await w.product(subject, b"big data")
            stray = w.put(h, b"an abandoned upload", name="stray.dat")  # no row records it
        await reconcile.reconcile(env.store, run="t-retire-cut")
        return subject, h, stray
    subject, h, stray = asyncio.run(setup())
    real = store_config.LocalStore.admin_client

    def failing_after_one(self, service="s3"):
        client = real(self, service)
        if service == "s3":
            done = []
            delete = client.delete_object

            def delete_once(**kwargs):
                if done:
                    raise _Killed("the runtime died mid-deletion")  # a kill: nothing in the runtime handles it
                done.append(kwargs)
                return delete(**kwargs)
            client.delete_object = delete_once
        return client

    monkeypatch.setattr(store_config.LocalStore, "admin_client", failing_after_one)
    with pytest.raises(_Killed, match="died mid-deletion"):
        _retire("--recipe", h, "--reason", "free space", *pw)
    monkeypatch.setattr(store_config.LocalStore, "admin_client", real)
    moved = asyncio.run(_retired(env, h))  # coordinator's call C1: a retire moves its rows to retired_object
    assert moved and asyncio.run(_objects(env, h)) == []
    left = [o for o in moved if _versions(env, o["key"])]
    gone = [o for o in moved if not _versions(env, o["key"])]
    assert len(left) == 1 and len(gone) == 1 and _versions(env, stray["key"])
    assert asyncio.run(_events(env, h, "retire.deleted")) == []

    def logged():
        return [asyncio.run(_events(env, h, f"flag.{action}")) for action in ("missing", "orphan", "edited")]
    before = logged()  # the stray was flagged as an orphan while its product was committed
    report = asyncio.run(reconcile.reconcile(env.store, run="t-retire-cut"))
    assert not _flags(report, h) and asyncio.run(_state(env, h))["state"] == "retired"
    assert logged() == before

    records = StoreRecords(agent="nobody", run="t-retire-cut", stores=[env.store])
    today = datetime.now(UTC).date().isoformat()
    for o in left + gone:  # the version still stored and the one deleted are both refused
        record = {k: o[k] for k in ("store", "bucket", "key", "version_id")}
        problem = records.version_problem("data", record)
        assert isinstance(problem, RetiredText)
        assert problem.startswith(f"argument data: db {BUCKET}/{o['key']} version {o['version_id']} was retired "
                                  f"by the human on {today}: free space")
    with pytest.raises(RetiredRecord, match=f"was retired by the human on {today}: free space"):
        records.current_version("db", BUCKET, left[0]["key"])  # its latest version is still stored
    with pytest.raises(RetiredRecord, match="was retired by the human"):
        records.current_version("db", BUCKET, gone[0]["key"])  # no version left at the key
    other = {"store": "db", "bucket": BUCKET, "key": "nothing/here", "version_id": "v0"}
    assert records.version_problem("data", other).startswith("argument data: store 'db' holds no readable")

    async def claim_again():
        async with Producer(env) as w:
            recipe = {"kind": KIND, "subject": subject, "tool": TOOL, "algorithm_version": "1",
                      "settings": {"n": 0}, "inputs": []}
            cur = await w.conn.execute("SELECT catalog.claim(%s)", (Jsonb(recipe),))
            return (await cur.fetchone())[0]
    answer = asyncio.run(claim_again())
    assert (answer["status"], answer["recipe_hash"], answer["reason"]) == ("retired", h, "free space")

    capsys.readouterr()
    _retire("--recipe", h, "--reason", "ignored on completion", *pw)
    printed = capsys.readouterr().out
    assert "completing the deletion" in printed and "deleted 2 object version(s); 1 recorded" in printed
    assert not any(_versions(env, o["key"]) for o in [*left, *gone, stray])
    [deleted] = asyncio.run(_events(env, h, "retire.deleted"))
    assert [d["key"] for d in deleted["deleted"]] == [left[0]["key"], stray["key"]]
    assert [d["key"] for d in deleted["absent"]] == [gone[0]["key"]]
    assert not _flags(asyncio.run(reconcile.reconcile(env.store, run="t-retire-cut")), h)


def test_the_catalog_moves_a_retired_pointer_only_onto_a_verified_unflagged_other_product_at_its_seq(env):
    """``catalog.retire`` itself, whatever its caller chose: a flagged replacement, the product itself, or
    a pointer that moved since it was read (a mismatch) change nothing."""
    async def go():
        subject = _subject()
        async with Producer(env) as w:
            flagged, _ = await w.product(subject, b"flagged", n=0)
            newer, _ = await w.product(subject, b"newer", n=1)
        await reconcile.reconcile(env.store, run="t-retire-sql")
        async with reconcile.reconciler_session(env.store, run="t-retire-sql") as conn:
            await catalog.stamp_flags(conn, flagged, ["unverified"], "run/analyst_worker_0:r2", 1)
        pointer = await _current(env, subject)
        assert pointer["recipe_hash"] == newer
        async with await _human(env) as human:
            for replacement in (flagged, newer):
                with pytest.raises(errors.InvalidParameterValue, match="not a verified, unflagged other product"):
                    await catalog.retire(human, newer, "x", replacement, pointer["seq"])
            moved = await catalog.retire(human, newer, "x", None, pointer["seq"] - 1)
            assert moved["status"] == "mismatch" and moved["current"]["seq"] == pointer["seq"]
        assert (await _state(env, newer))["state"] == "verified"
        assert await _current(env, subject) == pointer
    asyncio.run(go())


def test_a_failed_product_that_recorded_nothing_has_its_stored_bytes_freed(env, tmp_path):
    """Review finding 1: a producer that failed after its upload recorded no object; its bytes, carrying
    its recipe hash, are found in the store's buckets and deleted."""
    pw = _human_file(env, tmp_path)

    async def setup():
        async with Producer(env) as w:
            h = await w.claim(_subject())
            left = w.put(h, b"uploaded before the fail")
            await w.fail(h, "the tool raised after its upload")
        return h, left
    h, left = asyncio.run(setup())
    assert asyncio.run(_objects(env, h)) == [] and _versions(env, left["key"])
    _retire("--recipe", h, "--reason", "free a failed upload", *pw)
    assert not _versions(env, left["key"])
    [deleted] = asyncio.run(_events(env, h, "retire.deleted"))
    assert [d["key"] for d in deleted["deleted"]] == [left["key"]]


def test_a_version_whose_metadata_does_not_read_leaves_the_deletion_unrecorded_until_it_reads(
        env, tmp_path, monkeypatch, capsys):
    """Review finding 2: an unrecorded version the store does not answer for may be the product's, so
    the deletion is named as not done and stays unrecorded; run again once it reads, it completes."""
    pw = _human_file(env, tmp_path)

    async def setup():
        async with Producer(env) as w:
            h, obj = await w.product(_subject(), b"kept")
            stray = w.put(h, b"its own stray", name="stray.dat")
        return h, obj, stray
    h, obj, stray = asyncio.run(setup())
    real = reconcile._head

    def unreadable(s3, bucket, key, version_id):
        if key == stray["key"]:
            raise RuntimeError("the gateway did not answer")
        return real(s3, bucket, key, version_id)

    monkeypatch.setattr(reconcile, "_head", unreadable)
    with pytest.raises(SystemExit, match=f"not done: {BUCKET}/{stray['key']} version .*could not be read") as out:
        _retire("--recipe", h, "--reason", "free it", *pw)
    assert "run retire again" in str(out.value)
    assert asyncio.run(_events(env, h, "retire.deleted")) == [] and _versions(env, stray["key"])
    assert not _versions(env, obj["key"])
    monkeypatch.setattr(reconcile, "_head", real)
    capsys.readouterr()
    _retire("--recipe", h, "--reason", "free it", *pw)
    assert not _versions(env, stray["key"]) and len(asyncio.run(_events(env, h, "retire.deleted"))) == 1


def test_a_replacement_flagged_after_it_was_chosen_is_chosen_again(env, tmp_path, monkeypatch):
    """Review finding 8: the catalog refuses a replacement that stopped qualifying; the CLI decides again
    by the reconciler's rule instead of giving up."""
    pw = _human_file(env, tmp_path)

    async def setup():
        subject = _subject()
        async with Producer(env) as w:
            older, _ = await w.product(subject, b"older", n=0)
            middle, _ = await w.product(subject, b"middle", n=1)
            newest, _ = await w.product(subject, b"newest", n=2)
        await reconcile.reconcile(env.store, run="t-retire-again")
        return subject, older, middle, newest
    subject, older, middle, newest = asyncio.run(setup())
    real = reconcile._newest_qualifying
    chosen = []

    async def flagged_after_choice(conn, group, qualifier, pointer, exclude=None):
        best = await real(conn, group, qualifier, pointer, exclude=exclude)
        chosen.append(best["recipe_hash"])
        if len(chosen) == 1:  # another session stamps it between the choice and the retire
            async with reconcile.reconciler_session(env.store, run="t-retire-again") as rc:
                await catalog.stamp_flags(rc, best["recipe_hash"], ["unverified"], "run/analyst_worker_0:r5", 1)
        return best

    monkeypatch.setattr(reconcile, "_newest_qualifying", flagged_after_choice)
    _retire("--recipe", newest, "--reason", "superseded", *pw)
    assert chosen == [middle, older]
    assert asyncio.run(_current(env, subject))["recipe_hash"] == older


class _Killed(BaseException):
    """The process ending mid-step (as SIGKILL would): no ``except Exception`` in the runtime sees it."""


async def _objects(env: Env, recipe_hash: str) -> list[dict]:
    async with await env.admin() as conn:
        return await catalog.objects(conn, recipe_hash)


async def _retired(env: Env, recipe_hash: str) -> list[dict]:
    async with await env.admin() as conn:
        return await catalog.retired_objects(conn, recipe_hash)


def test_starting_a_running_store_brings_its_catalog_to_this_codes_schema(env, monkeypatch):
    """``launch.start`` on a set that already serves (every run's launch step) applies the schema, so a
    catalog at an older version is upgraded without a restart (the upgrade itself:
    ``test_store_catalog``)."""
    applied = []
    real = catalog.apply_schema

    async def spy(dsn, **options):
        applied.append((dsn, options))
        await real(dsn, **options)

    monkeypatch.setattr(catalog, "apply_schema", spy)
    assert launch.start(env.store) is not None
    # upgrade only: a catalog gone from a serving store is reported, never installed afresh (test_store_keys)
    assert applied == [(env.store.admin_dsn(), {"install": False})]


# ---------------------------------------------------------------- a unit retires a product (module retire, RT2)

UNIT_RETIRE = {"run": "t-unit-retire", "instance": "reviewer"}


def test_a_units_retire_through_the_shared_core_frees_its_bytes_and_records_it_done(env):
    """User ruling Q6: the runtime's reconciler login retires for a unit through the same core as the
    human's command (``store.retire.retire_product``): the pointer moves off it, every version goes (an
    unrecorded one carrying its recipe hash too), its deletion is recorded, and ``Retired`` says so."""
    from auto_research.store import retire as store_retire

    async def go():
        subject = _subject()
        async with Producer(env) as w:
            h, _obj = await w.product(subject, b"unit bytes")
            stray = w.put(h, b"an abandoned upload", name="stray.dat")
        await reconcile.reconcile(env.store, run="t-unit-retire")
        assert (await _current(env, subject))["recipe_hash"] == h
        recorded = await _objects(env, h)
        async with reconcile.reconciler_session(env.store, run="t-unit-retire") as conn:
            done = await store_retire.retire_product(env.store, h, "frees space", conn=conn, unit=UNIT_RETIRE)
        assert (done.recipe_hash, done.unit, done.reason, done.left, done.completed) == (
            h, UNIT_RETIRE, "frees space", [], False)
        assert (done.bucket, done.kind, done.subject) == (BUCKET, KIND, subject)
        assert done.size == sum(o["size"] for o in recorded)
        assert {d["key"] for d in done.deleted} == {o["key"] for o in recorded} | {stray["key"]}
        assert (await _current(env, subject))["recipe_hash"] is None
        async with await env.admin() as admin:
            told = await catalog.retirement(admin, h)
            assert await catalog.objects(admin, h) == []
        assert (told["unit"], told["by"]) == (UNIT_RETIRE, reconcile._login_name("t-unit-retire"))
        assert told["deleted_at"] is not None
        return [o["key"] for o in recorded] + [stray["key"]]
    keys = asyncio.run(go())
    assert not any(_versions(env, k) for k in keys)


def test_a_unit_retire_cut_short_flags_nothing_and_the_runs_launch_completes_it(env, tmp_path, monkeypatch):
    """A delete the store refuses leaves the retire's deletion unrecorded (``Retired.left`` names it); the
    reconciler flags nothing about the product meanwhile; the next run's launch step
    (``graph.runtime.start_run_stores``) completes it and records ``store.retire.completed``."""
    from botocore.exceptions import ClientError

    from auto_research.graph import runtime
    from auto_research.monitor.events import RunMonitor
    from auto_research.store import retire as store_retire
    from auto_research.store.keys import RunKeys, principal

    real = store_config.LocalStore.admin_client

    def refusing_after_one(self, service="s3"):
        client = real(self, service)
        if service == "s3":
            done = []
            delete = client.delete_object

            def delete_once(**kwargs):
                if done:
                    raise ClientError({"Error": {"Code": "InternalError", "Message": "disk busy"}}, "DeleteObject")
                done.append(kwargs)
                return delete(**kwargs)
            client.delete_object = delete_once
        return client

    async def setup():
        async with Producer(env) as w:
            h, _obj = await w.product(_subject(), b"bytes to free")
        await reconcile.reconcile(env.store, run="t-unit-cut")
        return h, await _objects(env, h)
    h, recorded = asyncio.run(setup())
    monkeypatch.setattr(store_config.LocalStore, "admin_client", refusing_after_one)

    async def cut():
        async with reconcile.reconciler_session(env.store, run="t-unit-cut") as conn:
            return await store_retire.retire_product(env.store, h, "frees space", conn=conn, unit=UNIT_RETIRE)
    done = asyncio.run(cut())
    monkeypatch.setattr(store_config.LocalStore, "admin_client", real)
    assert len(done.deleted) == 1 and len(done.left) == 1 and "disk busy" in done.left[0]
    assert asyncio.run(_events(env, h, "retire.deleted")) == []
    assert not _flags(asyncio.run(reconcile.reconcile(env.store, run="t-unit-cut")), h)

    from tests.fixtures.reach import own_runtime_dir

    own_runtime_dir(monkeypatch, tmp_path / "runtime")
    ledger = tmp_path / "launch" / "monitor.jsonl"
    keys = RunKeys("t-unit-cut-launch")
    from auto_research.config_paths import load_orchestration_config

    runtime.bind_run_stores(load_orchestration_config(), "t-unit-cut-launch")
    try:
        asyncio.run(runtime.start_run_stores("t-unit-cut-launch", keys, RunMonitor(jsonl_path=ledger)))
    finally:
        asyncio.run(keys.revoke_all())
        runtime.release_run_stores("t-unit-cut-launch")
    import json

    rows = [json.loads(line) for line in ledger.read_text().splitlines() if line.strip()]
    [completed] = [row for row in rows if row.get("event") == "store.retire.completed"]
    assert (completed["data"]["recipe"], completed["data"]["unit"], completed["data"]["left"]) == (h, UNIT_RETIRE, [])
    [deleted] = asyncio.run(_events(env, h, "retire.deleted"))
    assert deleted["actor"] == principal("t-unit-cut-launch", "reconciler")  # the run's own reconciler login
    assert not any(_versions(env, o["key"]) for o in recorded)


def test_a_recipe_a_unit_retired_is_made_again_and_the_reconciler_verifies_and_promotes_it(env):
    """User ruling Q1: the same tool makes a unit-retired recipe again (a new generation, its own
    folder); the reconciler verifies it with no finding (the retired versions are no orphans and no
    second versions) and points "current" at it again; ``catalog.object`` holds one recipe file for it,
    as the toolkit's catalog tool reads it."""
    from auto_research.store import retire as store_retire

    async def go():
        subject = _subject()
        async with Producer(env) as w:
            h, _obj = await w.product(subject, b"made once")
        await reconcile.reconcile(env.store, run="t-unit-again")
        async with reconcile.reconciler_session(env.store, run="t-unit-again") as conn:
            await store_retire.retire_product(env.store, h, "frees space", conn=conn, unit=UNIT_RETIRE)
        async with Producer(env) as w:
            again = await w.claim(subject)
            assert again == h and w.claims[h]["generation"] == 2
            obj = w.put(h, b"made twice")
            await w.commit(h, [obj, w.finish(h, [obj])])
        report = await reconcile.reconcile(env.store, run="t-unit-again")
        assert h in report.verified and not _flags(report, h)
        assert (await _current(env, subject))["recipe_hash"] == h
        async with await env.admin() as admin:
            cur = await admin.execute("SELECT count(*) FROM catalog.object WHERE recipe_hash = %s "
                                      "AND key ~ '^[^/]+/[^/]+/[^/]+/recipe\\.json$'", (h,))
            assert (await cur.fetchone())[0] == 1
    asyncio.run(go())


def test_a_version_a_cut_short_unit_retire_left_is_no_finding_once_its_product_is_made_again(env, monkeypatch):
    """API row RT2: a listed version ``retired_object`` records is never an orphan, a second version or a
    nondeterministic finding, also once its product is made again (the product is no longer ``retired``,
    so ``_flag`` no longer passes over it): a unit's retire cut short leaves one version, the recipe is
    claimed again and committed, and a reconciler pass verifies it with no finding."""
    from botocore.exceptions import ClientError

    from auto_research.store import retire as store_retire

    real = store_config.LocalStore.admin_client

    def refusing(self, service="s3"):
        client = real(self, service)
        if service == "s3":
            def refuse(**kwargs):
                raise ClientError({"Error": {"Code": "InternalError", "Message": "disk busy"}}, "DeleteObject")
            client.delete_object = refuse
        return client

    async def setup():
        subject = _subject()
        async with Producer(env) as w:
            h, obj = await w.product(subject, b"left behind")
        await reconcile.reconcile(env.store, run="t-unit-left")
        return subject, h, obj
    subject, h, obj = asyncio.run(setup())
    monkeypatch.setattr(store_config.LocalStore, "admin_client", refusing)

    async def cut():
        async with reconcile.reconciler_session(env.store, run="t-unit-left") as conn:
            return await store_retire.retire_product(env.store, h, "frees space", conn=conn, unit=UNIT_RETIRE)
    done = asyncio.run(cut())
    monkeypatch.setattr(store_config.LocalStore, "admin_client", real)
    assert done.left and _versions(env, obj["key"])

    async def again():
        # review F1: a recipe is made again only once its retire's deletion is recorded; recorded here with
        # the cut-short retire's version still stored, the case this guard pins
        async with reconcile.reconciler_session(env.store, run="t-unit-left") as conn:
            await catalog.retire_done(conn, h, [], [], unit=UNIT_RETIRE)
        async with Producer(env) as w:
            assert await w.claim(subject) == h
            made = w.put(h, b"made again")
            await w.commit(h, [made, w.finish(h, [made])])
        return await reconcile.reconcile(env.store, run="t-unit-left")
    report = asyncio.run(again())
    assert h in report.verified and not _flags(report, h), report.flags
    assert _versions(env, obj["key"])  # the cut-short retire's version is still stored, recorded as retired


@pytest.mark.parametrize("silent", ["listing", "delete"])
def test_a_unit_retire_the_store_does_not_answer_is_a_run_incident(env, monkeypatch, silent):
    """Review F4: a store that does not answer the retire's version listing, or one of its deletes, once
    botocore's retries are spent (``records.unanswered``), is ``records.StoreUnreachable`` (a run
    incident), never a raw botocore error ending the reviewer's turn as a fault; the catalog keeps the
    retire with its deletion unrecorded, for the next launch to complete."""
    from botocore.exceptions import ClientError, EndpointConnectionError

    from auto_research.store import retire as store_retire
    from auto_research.store.records import StoreUnreachable

    real = store_config.LocalStore.admin_client

    def silent_store(self, service="s3"):
        client = real(self, service)
        if service == "s3" and silent == "listing":
            def no_answer(*_args, **_kwargs):
                raise EndpointConnectionError(endpoint_url=self.s3_endpoint)
            client.get_paginator = no_answer
        elif service == "s3":
            def failing(**_kwargs):
                raise ClientError({"Error": {"Code": "ServiceUnavailable", "Message": "down"},
                                   "ResponseMetadata": {"HTTPStatusCode": 503}}, "DeleteObject")
            client.delete_object = failing
        return client

    async def setup():
        async with Producer(env) as w:
            h, _obj = await w.product(_subject(), b"bytes nobody can delete now")
        await reconcile.reconcile(env.store, run="t-unit-silent")
        return h
    h = asyncio.run(setup())
    monkeypatch.setattr(store_config.LocalStore, "admin_client", silent_store)

    async def go():
        async with reconcile.reconciler_session(env.store, run="t-unit-silent") as conn:
            await store_retire.retire_product(env.store, h, "frees space", conn=conn, unit=UNIT_RETIRE)
    with pytest.raises(StoreUnreachable, match="did not answer"):
        asyncio.run(go())
    monkeypatch.setattr(store_config.LocalStore, "admin_client", real)
    assert asyncio.run(_state(env, h))["state"] == "retired"
    assert asyncio.run(_events(env, h, "retire.deleted")) == []

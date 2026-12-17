"""The store catalog (``auto_research.store.catalog`` + ``catalog.sql``) on a throwaway Postgres.

One server per module (initdb + pg_ctl in a temp folder, unix socket only, trust auth), one fresh
database per test with the schema installed through :func:`catalog.apply_schema`. Agents are login
roles issued through :func:`catalog.issue_role`, so every call below runs as the agent it names and
the SQL functions see that agent as ``session_user``.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from psycopg import errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from auto_research.store import catalog


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    """A Postgres cluster in a temp folder; yields its socket folder."""
    root = tmp_path_factory.mktemp("pg")
    data, log = root / "data", root / "log"
    subprocess.run([shutil.which("initdb"), "-D", str(data), "-U", "postgres", "--auth=trust", "--no-sync",
                    "-E", "UTF8", "--locale=C"], check=True, capture_output=True)
    subprocess.run([shutil.which("pg_ctl"), "-D", str(data), "-l", str(log), "-w",
                    "-o", f"-k {root} -c listen_addresses='' -F", "start"], check=True, capture_output=True)
    yield str(root)
    subprocess.run([shutil.which("pg_ctl"), "-D", str(data), "-m", "immediate", "-w", "stop"], capture_output=True)


class Db:
    """One test database: ``dsn(user)`` connects as ``user``; ``agent(cls)`` issues a fresh agent role."""

    def __init__(self, socket: str, name: str):
        self.socket, self.name, self.tag = socket, name, name[1:9]
        self.issued: set[str] = set()

    def dsn(self, user: str = "postgres") -> str:
        return f"host={self.socket} user={user} dbname={self.name}"

    async def connect(self, user: str = "postgres") -> psycopg.AsyncConnection:
        return await psycopg.AsyncConnection.connect(self.dsn(user), autocommit=True)

    async def agent(self, role_class: str, label: str) -> psycopg.AsyncConnection:
        name = f"{label}_{self.tag}"
        self.issued.add(name)
        async with await self.connect() as admin:
            await catalog.issue_role(admin, name=name, role_class=role_class, run="run1", password="pw",
                                     valid_until=datetime.now(UTC) + timedelta(hours=1))
        return await self.connect(name)


@pytest.fixture
def db(server):
    name = "t" + uuid.uuid4().hex
    with psycopg.connect(f"host={server} user=postgres dbname=postgres", autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    d = Db(server, name)
    asyncio.run(catalog.apply_schema(d.dsn()))
    yield d

    async def end_all():  # the cluster serves one catalog at a time: no login outlives its test
        async with await d.connect() as admin:
            for role in d.issued:
                await catalog.end_role(admin, name=role)
    asyncio.run(end_all())


def recipe(subject: str = "01002901", **settings) -> dict:
    return {"kind": "ixpe.pcube", "subject": subject, "tool": "xspec_utils.pcube", "algorithm_version": "2",
            "settings": settings or {"emin": 2.0, "emax": 8.0},
            "inputs": [{"store": "db", "bucket": "ixpe", "key": "data/obs/01/01002901/evt2.fits", "version_id": "v1"}]}


def objects(h: str, n: int = 1) -> list[dict]:
    return [{"store": "db", "bucket": "ixpe", "key": f"products/pcube/{h}/out{i}.fits", "version_id": f"v{i}",
             "sha256": f"{i:064x}", "size": 100 + i} for i in range(n)]


async def call(conn: psycopg.AsyncConnection, query: str, *params):
    cur = await conn.execute(query, params)
    return (await cur.fetchone())[0]


async def claim(conn, r: dict, lease: str = "1 hour") -> dict:
    return await call(conn, "SELECT catalog.claim(%s, %s::interval)", Jsonb(r), lease)


async def commit(conn, h: str, objs: list[dict], toolkit: str = "abc123", env: str = "fp1") -> dict:
    return await call(conn, "SELECT catalog.commit(%s, %s, %s, %s)", h, Jsonb(objs), toolkit, env)


async def actions(db: Db) -> list[str]:
    async with await db.connect() as admin:
        cur = await admin.execute("SELECT action FROM catalog.event ORDER BY id")
        return [row[0] for row in await cur.fetchall()]


async def committed_product(db: Db, producer: psycopg.AsyncConnection, r: dict | None = None) -> str:
    h = (await claim(producer, r or recipe()))["recipe_hash"]
    await commit(producer, h, objects(h))
    return h


# ---------------------------------------------------------------- schema


def test_schema_is_installed_once_and_checked(server):
    name = "t" + uuid.uuid4().hex
    with psycopg.connect(f"host={server} user=postgres dbname=postgres", autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    d = Db(server, name)

    async def body():
        with pytest.raises(catalog.CatalogError, match="no catalog schema"):
            await catalog.check_schema(d.dsn())
        await catalog.apply_schema(d.dsn())
        await catalog.apply_schema(d.dsn())  # already at this version: nothing to do
        await catalog.check_schema(d.dsn())
        async with await d.connect() as admin:
            await admin.execute("INSERT INTO catalog.schema_version (version) VALUES (%s)", (catalog.SCHEMA_VERSION + 1,))
        with pytest.raises(catalog.CatalogError, match="version"):
            await catalog.check_schema(d.dsn())
        with pytest.raises(catalog.CatalogError, match="no upgrade"):
            await catalog.apply_schema(d.dsn())
    asyncio.run(body())


#: The catalog as schema version 1 shipped it (the live stores' catalogs until their upgrade).
CATALOG_V1 = Path(__file__).parent / "fixtures" / "catalog_v1.sql"


async def _definitions(d: Db) -> dict:
    """Every catalog function's definition and owner, and the product table's constraints."""
    async with await d.connect() as admin:
        cur = await admin.execute(
            "SELECT p.proname, pg_get_functiondef(p.oid), pg_get_userbyid(p.proowner), p.proacl::text "
            "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'catalog' ORDER BY 1")
        functions = {row[0]: row[1:] for row in await cur.fetchall()}
        cur = await admin.execute("SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                                  "WHERE conrelid = 'catalog.product'::regclass ORDER BY 1")
        return {"functions": functions, "constraints": await cur.fetchall()}


def test_a_version_1_catalog_is_upgraded_in_place_to_what_a_fresh_install_holds(server, db):
    """Schema 2 (a retired product): a catalog installed as version 1, holding a product, is refused by
    the preflight check until ``apply_schema`` upgrades it in one transaction; then its functions,
    their owners and grants, and the product's constraints equal a fresh install's, and its rows stay."""
    name = "t" + uuid.uuid4().hex
    with psycopg.connect(f"host={server} user=postgres dbname=postgres", autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    old = Db(server, name)

    async def body():
        await catalog.apply_schema(old.dsn(), install=False)  # a serving store's start installs nothing
        with pytest.raises(catalog.CatalogError, match="no catalog schema"):
            await catalog.check_schema(old.dsn())
        async with await old.connect() as admin:
            async with admin.transaction():
                await admin.execute(CATALOG_V1.read_text())
                await admin.execute("INSERT INTO catalog.schema_version (version) VALUES (1)")
        producer = await old.agent("producer", "w")
        h = await committed_product(old, producer)
        await producer.close()
        with pytest.raises(catalog.CatalogError, match="version 1; .* start the store .* to upgrade it"):
            await catalog.check_schema(old.dsn())
        await catalog.apply_schema(old.dsn())
        await catalog.apply_schema(old.dsn())  # at version 2 now: nothing to do
        await catalog.check_schema(old.dsn())
        assert await _definitions(old) == await _definitions(db)
        async with await old.connect() as admin:
            assert (await catalog.product(admin, h))["state"] == "committed"
            cur = await admin.execute("SELECT version FROM catalog.schema_version ORDER BY version")
            assert [row[0] for row in await cur.fetchall()] == list(range(1, catalog.SCHEMA_VERSION + 1))
    asyncio.run(body())

    async def end_all():
        async with await old.connect() as admin:
            for role in old.issued:
                await catalog.end_role(admin, name=role)
    asyncio.run(end_all())


def test_tables_and_functions_are_owned_by_owner(db):
    async def body():
        async with await db.connect() as admin:
            cur = await admin.execute("SELECT DISTINCT tableowner FROM pg_tables WHERE schemaname = 'catalog'")
            assert [r[0] for r in await cur.fetchall()] == ["owner"]
            cur = await admin.execute("SELECT DISTINCT pg_get_userbyid(proowner) FROM pg_proc "
                                      "WHERE pronamespace = 'catalog'::regnamespace")
            assert [r[0] for r in await cur.fetchall()] == ["owner"]
    asyncio.run(body())


# ---------------------------------------------------------------- claim


def test_claim_then_in_progress_then_reuse(db):
    async def body():
        a, b = await db.agent("producer", "wa"), await db.agent("producer", "wb")
        got = await claim(a, recipe())
        assert got["status"] == "claimed" and got["owner"] == f"wa_{db.tag}"
        h = got["recipe_hash"]
        assert h == await call(a, "SELECT catalog.recipe_hash(%s)", Jsonb(recipe()))
        busy = await claim(b, recipe())
        assert busy["status"] == "in_progress" and busy["owner"] == f"wa_{db.tag}"
        assert (await commit(a, h, objects(h, 2)))["status"] == "committed"
        reuse = await claim(b, recipe())
        assert reuse["status"] == "reuse" and reuse["state"] == "committed"
        assert [o["key"] for o in reuse["objects"]] == [o["key"] for o in objects(h, 2)]
        assert await actions(db) == ["credential.issue", "credential.issue", "claim", "claim.in_progress",
                                     "commit", "claim.reuse"]
        async with await db.connect() as admin:
            rows = await catalog.objects(admin, h)
            assert {r["created_by"] for r in rows} == {f"wa_{db.tag}"}
            p = await catalog.product(admin, h)
            assert (p["toolkit_commit"], p["env_fingerprint"], p["lease_until"]) == ("abc123", "fp1", None)
            assert p["recipe"] == recipe()
        await a.close(); await b.close()
    asyncio.run(body())


def test_claim_identity_is_the_recipe(db):
    async def body():
        a = await db.agent("producer", "wa")
        h1 = (await claim(a, recipe()))["recipe_hash"]
        reordered = dict(reversed(list(recipe().items())))
        assert (await claim(a, reordered))["recipe_hash"] == h1  # jsonb fixes key order and spacing
        assert (await claim(a, recipe(emin=3.0, emax=8.0)))["recipe_hash"] != h1
        assert (await claim(a, recipe(subject="01002902")))["recipe_hash"] != h1
        renewed = await claim(a, recipe(), "2 hours")
        assert renewed["status"] == "claimed" and renewed["recipe_hash"] == h1
        assert (await actions(db))[-1] == "claim.renew"
        await a.close()
    asyncio.run(body())


@pytest.mark.parametrize("bad", [
    {k: v for k, v in recipe().items() if k != "settings"},
    {**recipe(), "toolkit_commit": "abc"},
    {**recipe(), "tool": ""},
    {**recipe(), "tool": "  "},
    {**recipe(), "settings": [1, 2]},
    {**recipe(), "inputs": [{"store": "db", "bucket": "ixpe", "key": "k"}]},
    {**recipe(), "inputs": [{"store": "db", "bucket": "ixpe", "key": "k", "version_id": 3}]},
    {**recipe(), "inputs": [{"store": "db", "bucket": "ixpe", "key": "k", "version": "v1"}]},  # the retired name
])
def test_claim_refuses_a_malformed_recipe(db, bad):
    async def body():
        a = await db.agent("producer", "wa")
        with pytest.raises(errors.InvalidParameterValue, match="claim refused"):
            await claim(a, bad)
        await a.close()
    asyncio.run(body())


@pytest.mark.parametrize("lease", ["0 seconds", "-1 hour", "2 days"])
def test_claim_refuses_a_lease_out_of_range(db, lease):
    async def body():
        a = await db.agent("producer", "wa")
        with pytest.raises(errors.InvalidParameterValue, match="lease"):
            await claim(a, recipe(), lease)
        await a.close()
    asyncio.run(body())


def test_claims_expire_by_lease(db):
    async def body():
        a, b = await db.agent("producer", "wa"), await db.agent("producer", "wb")
        first = await claim(a, recipe(), "200 milliseconds")
        h = first["recipe_hash"]
        assert first["generation"] == 1
        assert (await claim(a, recipe(), "200 milliseconds"))["generation"] == 1  # renewing a live lease keeps it
        busy = await claim(b, recipe())
        assert (busy["status"], busy["generation"]) == ("in_progress", 1)
        time.sleep(0.4)
        taken = await claim(b, recipe())
        assert taken["status"] == "claimed" and taken["owner"] == f"wb_{db.tag}"
        assert taken["generation"] == 2  # a takeover is a new production, written to its own folder
        assert (await actions(db))[-1] == "claim.takeover"
        with pytest.raises(errors.InsufficientPrivilege, match=f"held by wb_{db.tag}"):
            await commit(a, h, objects(h))
        assert (await commit(b, h, objects(h)))["status"] == "committed"
        await a.close(); await b.close()
    asyncio.run(body())


def test_a_racing_claim_waits_then_sees_in_progress(db):
    """B's claim lands while A's insert is uncommitted: B waits on the row, then reads A's claim."""
    async def body():
        a, b = await db.agent("producer", "wa"), await db.agent("producer", "wb")
        await a.set_autocommit(False)
        async with a.transaction():
            assert (await claim(a, recipe()))["status"] == "claimed"
            racing = asyncio.create_task(claim(b, recipe()))
            await asyncio.sleep(0.3)
            assert not racing.done()  # blocked on A's uncommitted row
        got = await racing
        assert got["status"] == "in_progress" and got["owner"] == f"wa_{db.tag}"
        await a.close(); await b.close()
    asyncio.run(body())


# ---------------------------------------------------------------- commit and fail


def test_commit_refusals(db):
    async def body():
        a, b = await db.agent("producer", "wa"), await db.agent("producer", "wb")
        unknown = "f" * 64
        with pytest.raises(errors.InvalidParameterValue, match="no claim"):
            await commit(a, unknown, objects(unknown))
        h = (await claim(a, recipe()))["recipe_hash"]
        with pytest.raises(errors.InsufficientPrivilege, match="held by"):
            await commit(b, h, objects(h))
        with pytest.raises(errors.InvalidParameterValue, match="toolkit commit"):
            await commit(a, h, objects(h), toolkit="")
        with pytest.raises(errors.InvalidParameterValue, match="non-empty list"):
            await commit(a, h, [])
        with pytest.raises(errors.InvalidParameterValue, match="64 hex"):
            await commit(a, h, [{**objects(h)[0], "sha256": "xyz"}])
        with pytest.raises(errors.InvalidParameterValue, match="64 hex"):
            await commit(a, h, [{**objects(h)[0], "extra": 1}])
        with pytest.raises(errors.InvalidParameterValue, match="size"):
            await commit(a, h, [{**objects(h)[0], "size": 1.5}])
        assert (await commit(a, h, objects(h)))["status"] == "committed"
        with pytest.raises(errors.InvalidParameterValue, match="is committed, not claimed"):
            await commit(a, h, objects(h))
        # a version already recorded by another product is refused, and the claim stays claimed
        h2 = (await claim(a, recipe(subject="x")))["recipe_hash"]
        with pytest.raises(errors.UniqueViolation, match="already recorded"):
            await commit(a, h2, objects(h))
        async with await db.connect() as admin:
            assert (await catalog.product(admin, h2))["state"] == "claimed"
        await a.close(); await b.close()
    asyncio.run(body())


def test_a_renewal_continues_the_production_and_a_restart_after_expiry_begins_one(db):
    async def body():
        a = await db.agent("producer", "wa")
        h = (await claim(a, recipe(subject="restart"), "300 milliseconds"))["recipe_hash"]
        async with await db.connect() as admin:
            started = (await catalog.product(admin, h))["claimed_at"]
            assert (await claim(a, recipe(subject="restart"), "300 milliseconds"))["generation"] == 1
            assert (await catalog.product(admin, h))["claimed_at"] == started  # a renewal keeps its start
            assert (await actions(db))[-1] == "claim.renew"
            time.sleep(0.4)
            again = await claim(a, recipe(subject="restart"))
            assert again["generation"] == 2 and (await actions(db))[-1] == "claim.restart"
            assert (await catalog.product(admin, h))["claimed_at"] > started
        await a.close()
    asyncio.run(body())


def test_fail_then_retry_and_nondeterministic(db):
    async def body():
        a, b = await db.agent("producer", "wa"), await db.agent("producer", "wb")
        h = (await claim(a, recipe()))["recipe_hash"]
        with pytest.raises(errors.InsufficientPrivilege, match="held by"):
            await call(b, "SELECT catalog.fail(%s, %s)", h, "no")
        with pytest.raises(errors.InvalidParameterValue, match="reason"):
            await call(a, "SELECT catalog.fail(%s, %s)", h, "")
        assert (await call(a, "SELECT catalog.fail(%s, %s)", h, "xspec crashed"))["status"] == "failed"
        with pytest.raises(errors.InvalidParameterValue, match="not claimed"):
            await call(a, "SELECT catalog.fail(%s, %s)", h, "again")
        retry = await claim(b, recipe())
        assert retry["status"] == "claimed" and retry["owner"] == f"wb_{db.tag}"
        assert retry["generation"] == 2
        assert (await actions(db))[-1] == "claim.retry"
        got = await call(b, "SELECT catalog.fail(%s, %s, true)", h, "412: the store holds other bytes")
        assert got["status"] == "nondeterministic"
        again = await claim(a, recipe())
        assert again == {"status": "nondeterministic", "recipe_hash": h, "reason": "412: the store holds other bytes"}
        await a.close(); await b.close()
    asyncio.run(body())


# ---------------------------------------------------------------- roles and direct writes


def test_each_class_calls_only_its_functions(db):
    async def body():
        r, p = await db.agent("reader", "lib"), await db.agent("producer", "wa")
        with pytest.raises(errors.InsufficientPrivilege):
            await claim(r, recipe())
        assert (await call(r, "SELECT count(*) FROM catalog.product")) == 0
        h = await committed_product(db, p)
        for query, params in [("SELECT catalog.verify(%s)", (h,)),
                              ("SELECT catalog.move_current(%s, %s, %s, %s, 0, 'x')", ("ixpe", "ixpe.pcube", "01002901", h)),
                              ("SELECT catalog.adopt_orphan(%s, '[]', 'c', 'e', 'p', 'r', 1)", (h,)),
                              ("SELECT catalog._log('x', NULL, '{}')", ())]:
            with pytest.raises(errors.InsufficientPrivilege):
                await call(p, query, *params)
        await r.close(); await p.close()
    asyncio.run(body())


@pytest.mark.parametrize("role_class", ["reader", "producer", "reconciler"])
def test_agents_cannot_write_tables_directly(db, role_class):
    async def body():
        async with await db.agent("producer", "wa") as p:
            h = await committed_product(db, p)
        conn = await db.agent(role_class, "x")
        statements = [
            ("UPDATE catalog.product SET state = 'verified' WHERE recipe_hash = %s", (h,)),
            ("DELETE FROM catalog.product WHERE recipe_hash = %s", (h,)),
            ("UPDATE catalog.object SET sha256 = %s", ("0" * 64,)),
            ("DELETE FROM catalog.object", ()),
            ("INSERT INTO catalog.current VALUES ('b', 'k', 's', %s, 1, 'me', now(), 'r')", (h,)),
            ("DELETE FROM catalog.event", ()),
            ("INSERT INTO catalog.credential (kind, key_id, agent, run) VALUES ('s3', 'K', 'a', 'r')", ()),
            ("CREATE TABLE catalog.mine (x int)", ()),
            ("CREATE TABLE public.mine (x int)", ()),
        ]
        for query, params in statements:
            with pytest.raises(errors.InsufficientPrivilege):
                await conn.execute(query, params)
        await conn.close()
    asyncio.run(body())


def test_append_only_tables_refuse_even_the_owner(db):
    async def body():
        async with await db.agent("producer", "wa") as p:
            await committed_product(db, p)
        async with await db.connect() as admin:
            await admin.execute("SET ROLE owner")
            for query in ["UPDATE catalog.object SET size = 0", "DELETE FROM catalog.object",
                          "TRUNCATE catalog.object CASCADE", "UPDATE catalog.event SET action = 'x'",
                          "DELETE FROM catalog.event", "TRUNCATE catalog.event", "TRUNCATE catalog.current_history",
                          "TRUNCATE catalog.object_check"]:
                with pytest.raises(errors.InsufficientPrivilege, match="append-only"):
                    await admin.execute(query)
    asyncio.run(body())


# ---------------------------------------------------------------- reconciler


def test_verify_paths(db):
    async def body():
        p = await db.agent("producer", "wa")
        async with await db.agent("reconciler", "rec") as r:
            h = (await claim(p, recipe()))["recipe_hash"]
            with pytest.raises(errors.InvalidParameterValue, match="not committed"):
                await catalog.verify(r, h)
            await commit(p, h, objects(h))
            with pytest.raises(errors.InvalidParameterValue, match="reason"):
                await catalog.verify(r, h, "failed")
            with pytest.raises(errors.InvalidParameterValue, match="outcome"):
                await catalog.verify(r, h, "fine")
            assert (await catalog.verify(r, h))["status"] == "verified"
            row = await catalog.product(r, h)
            assert row["state"] == "verified" and row["verified_at"] is not None
            assert (await catalog.verify(r, h, "failed", "sha256 differs on disk"))["status"] == "failed"
            row = await catalog.product(r, h)
            assert (row["state"], row["reason"]) == ("failed", "sha256 differs on disk")
            # its objects hold the recipe's keys: no retry, no adoption
            assert await claim(p, recipe()) == {"status": "failed", "recipe_hash": h, "reason": "sha256 differs on disk"}
            with pytest.raises(errors.InvalidParameterValue, match="only an expired claim adopts"):
                await catalog.adopt_orphan(r, h, objects(h, 2)[1:], toolkit_commit="c", env_fingerprint="e", generation=1,
                                           producer=f"wa_{db.tag}", reason="more")
        await p.close()
    asyncio.run(body())


def test_adopt_orphan(db):
    async def body():
        p = await db.agent("producer", "wa")
        me = f"wa_{db.tag}"

        async def adopt(h, producer=me, reason="object under the recipe key, no commit", objs=None, generation=1):
            return await catalog.adopt_orphan(r, h, objs or objects(h), toolkit_commit="c", env_fingerprint="e",
                                              generation=generation,
                                              producer=producer, reason=reason)
        async with await db.agent("reconciler", "rec") as r:
            with pytest.raises(errors.InvalidParameterValue, match="no product row"):
                await adopt("e" * 64)
            h = (await claim(p, recipe(), "300 milliseconds"))["recipe_hash"]  # the producer stops after its PUT
            with pytest.raises(errors.InvalidParameterValue, match="only an expired claim adopts"):
                await adopt(h)  # the claim is live: its holder may still commit
            time.sleep(0.4)
            with pytest.raises(errors.InvalidParameterValue, match="reason"):
                await adopt(h, reason="")
            with pytest.raises(errors.InvalidParameterValue, match=f"names {me}, not someone"):
                await adopt(h, producer="someone")
            with pytest.raises(errors.InvalidParameterValue, match="at generation 1, not 2"):
                await adopt(h, generation=2)
            assert (await adopt(h))["status"] == "committed"
            row = await catalog.product(r, h)
            assert (row["state"], row["owner"], row["toolkit_commit"]) == ("committed", me, "c")
            assert [o["created_by"] for o in await catalog.objects(r, h)] == [me]
            with pytest.raises(errors.InvalidParameterValue, match="only an expired claim adopts"):
                await adopt(h, objs=objects(h, 2)[1:])
            # a producer's own fail is final: nothing it stored is adopted over it
            h2 = (await claim(p, recipe(subject="x")))["recipe_hash"]
            await call(p, "SELECT catalog.fail(%s, %s)", h2, "crashed after the PUT")
            with pytest.raises(errors.InvalidParameterValue, match="only an expired claim adopts"):
                await adopt(h2)
        await p.close()
    asyncio.run(body())


def test_a_pointer_is_keyed_by_bucket_kind_and_subject(db):
    """Two buckets may use one subject string for different things: each keeps its own pointer, and a
    product's bucket is the one its objects lie in."""
    async def body():
        p = await db.agent("producer", "wa")
        async with await db.agent("reconciler", "rec") as r:
            here = await committed_product(db, p)
            h = (await claim(p, recipe(emin=5.0, emax=8.0)))["recipe_hash"]
            there = [{**o, "bucket": "nicer"} for o in objects(h)]
            await commit(p, h, there)
            assert ((await catalog.product(r, here))["bucket"], (await catalog.product(r, h))["bucket"]) == ("ixpe", "nicer")
            for x in (here, h):
                await catalog.verify(r, x)
            with pytest.raises(errors.InvalidParameterValue, match=r"is a product of \(nicer, ixpe.pcube, 01002901\)"):
                await catalog.move_current(r, "ixpe", "ixpe.pcube", "01002901", h, 0, "wrong bucket")
            assert (await catalog.move_current(r, "ixpe", "ixpe.pcube", "01002901", here, 0, "x"))["status"] == "moved"
            assert (await catalog.move_current(r, "nicer", "ixpe.pcube", "01002901", h, 0, "y"))["status"] == "moved"
            assert (await catalog.current(r, "ixpe", "ixpe.pcube", "01002901"))["recipe_hash"] == here
            assert (await catalog.current(r, "nicer", "ixpe.pcube", "01002901"))["recipe_hash"] == h
            # demoting one bucket's product leaves the other bucket's pointer alone
            await catalog.verify(r, h, "failed", "changed on disk")
            assert (await catalog.current(r, "nicer", "ixpe.pcube", "01002901"))["recipe_hash"] is None
            assert (await catalog.current(r, "ixpe", "ixpe.pcube", "01002901"))["recipe_hash"] == here
            assert [x["bucket"] for x in await catalog.current_history(r, "nicer", "ixpe.pcube", "01002901")] == ["nicer"] * 2
        # one bucket per product
        h3 = (await claim(p, recipe(emin=6.0, emax=8.0)))["recipe_hash"]
        mixed = objects(h3, 2)
        mixed[1]["bucket"] = "nicer"
        with pytest.raises(errors.InvalidParameterValue, match="lie in one bucket of one store; these name db/ixpe, db/nicer"):
            await commit(p, h3, mixed)
        await p.close()
    asyncio.run(body())


def test_move_current_compare_and_swap(db):
    async def body():
        p = await db.agent("producer", "wa")
        async with await db.agent("reconciler", "rec") as r:
            h1 = await committed_product(db, p)
            h2 = await committed_product(db, p, recipe(emin=3.0, emax=8.0))
            other = await committed_product(db, p, recipe(subject="01002902"))
            with pytest.raises(errors.InvalidParameterValue, match="only a verified"):
                await catalog.move_current(r, "ixpe", "ixpe.pcube", "01002901", h1, 0, "newest")
            for h in (h1, h2, other):
                await catalog.verify(r, h)
            with pytest.raises(errors.InvalidParameterValue, match="is a product of"):
                await catalog.move_current(r, "ixpe", "ixpe.pcube", "01002901", other, 0, "newest")
            with pytest.raises(errors.InvalidParameterValue, match="reason"):
                await catalog.move_current(r, "ixpe", "ixpe.pcube", "01002901", h1, 0, "")

            moved = await catalog.move_current(r, "ixpe", "ixpe.pcube", "01002901", h1, 0, "first verified")
            assert moved["status"] == "moved" and moved["current"]["seq"] == 1
            lost = await catalog.move_current(r, "ixpe", "ixpe.pcube", "01002901", h2, 0, "stale read")
            assert lost["status"] == "mismatch"
            assert (lost["current"]["recipe_hash"], lost["current"]["seq"]) == (h1, 1)
            moved = await catalog.move_current(r, "ixpe", "ixpe.pcube", "01002901", h2, 1, "newer verified")
            assert (moved["current"]["recipe_hash"], moved["current"]["seq"]) == (h2, 2)
            lost = await catalog.move_current(r, "ixpe", "ixpe.pcube", "01002901", h1, 1, "stale read")
            assert lost["status"] == "mismatch" and lost["current"]["seq"] == 2
            nothing = await catalog.move_current(r, "ixpe", "ixpe.pcube", "01002902", other, 4, "no pointer yet")
            assert nothing == {"status": "mismatch", "current": None}

            hist = await catalog.current_history(r, "ixpe", "ixpe.pcube", "01002901")
            assert [(x["seq"], x["recipe_hash"], x["previous"]) for x in hist] == [(1, h1, None), (2, h2, h1)]
            assert {x["moved_by"] for x in hist} == {f"rec_{db.tag}"}
            assert (await catalog.current(r, "ixpe", "ixpe.pcube", "01002901"))["recipe_hash"] == h2

        # the human (owner) rolls back with the same call
        async with await db.connect() as admin:
            back = await catalog.move_current(admin, "ixpe", "ixpe.pcube", "01002901", h1, 2, "roll back: h2 mis-binned")
            assert (back["status"], back["current"]["recipe_hash"], back["current"]["moved_by"]) == ("moved", h1, "postgres")
            with pytest.raises(errors.InsufficientPrivilege, match="append-only"):
                await admin.execute("DELETE FROM catalog.current_history")
        assert (await actions(db)).count("move_current.mismatch") == 3
        await p.close()
    asyncio.run(body())


@pytest.mark.parametrize("expected", [0, 1])
def test_a_racing_move_waits_then_gets_the_winner(db, expected):
    """B's move lands while A's is uncommitted, both reading the same seq: B waits, then loses to A."""
    async def body():
        p = await db.agent("producer", "wa")
        a, b = await db.agent("reconciler", "ra"), await db.agent("reconciler", "rb")
        h0, h1, h2 = [await committed_product(db, p, recipe(emin=float(i), emax=8.0)) for i in range(3)]
        for h in (h0, h1, h2):
            await catalog.verify(a, h)
        if expected:
            await catalog.move_current(a, "ixpe", "ixpe.pcube", "01002901", h0, 0, "first")
        await a.set_autocommit(False)
        async with a.transaction():
            assert (await catalog.move_current(a, "ixpe", "ixpe.pcube", "01002901", h1, expected, "a"))["status"] == "moved"
            racing = asyncio.create_task(catalog.move_current(b, "ixpe", "ixpe.pcube", "01002901", h2, expected, "b"))
            await asyncio.sleep(0.3)
            assert not racing.done()
        lost = await racing
        assert lost["status"] == "mismatch"
        assert (lost["current"]["recipe_hash"], lost["current"]["seq"]) == (h1, expected + 1)
        for c in (p, a, b):
            await c.close()
    asyncio.run(body())


def test_demoting_the_current_product_moves_the_pointer_back(db):
    async def body():
        p = await db.agent("producer", "wa")
        async with await db.agent("reconciler", "rec") as r:
            h1, h2, h3 = [await committed_product(db, p, recipe(emin=float(i), emax=8.0)) for i in range(3)]
            for h in (h1, h2, h3):
                await catalog.verify(r, h)
            await catalog.move_current(r, "ixpe", "ixpe.pcube", "01002901", h1, 0, "first")
            await catalog.move_current(r, "ixpe", "ixpe.pcube", "01002901", h2, 1, "newer")
            await catalog.verify(r, h2, "failed", "sha256 differs on disk")
            now = await catalog.current(r, "ixpe", "ixpe.pcube", "01002901")
            assert (now["recipe_hash"], now["seq"], now["moved_by"]) == (h1, 3, f"rec_{db.tag}")
            await catalog.verify(r, h1, "failed", "object missing")
            now = await catalog.current(r, "ixpe", "ixpe.pcube", "01002901")
            assert (now["recipe_hash"], now["seq"]) == (None, 4)
            hist = await catalog.current_history(r, "ixpe", "ixpe.pcube", "01002901")
            assert [(x["seq"], x["recipe_hash"], x["previous"]) for x in hist] == \
                [(1, h1, None), (2, h2, h1), (3, h1, h2), (4, None, h1)]
            moved = await catalog.move_current(r, "ixpe", "ixpe.pcube", "01002901", h3, 4, "only verified left")
            assert (moved["current"]["recipe_hash"], moved["current"]["seq"]) == (h3, 5)
        await p.close()
    asyncio.run(body())


def test_a_move_racing_a_demotion_is_refused(db):
    """verify demotes h while move_current(h) is in flight: the move waits, then refuses."""
    async def body():
        p = await db.agent("producer", "wa")
        a, b = await db.agent("reconciler", "ra"), await db.agent("reconciler", "rb")
        h = await committed_product(db, p)
        await catalog.verify(a, h)
        await a.set_autocommit(False)
        async with a.transaction():
            await catalog.verify(a, h, "failed", "object missing")
            racing = asyncio.create_task(catalog.move_current(b, "ixpe", "ixpe.pcube", "01002901", h, 0, "newest"))
            await asyncio.sleep(0.3)
            assert not racing.done()
        with pytest.raises(errors.InvalidParameterValue, match="only a verified"):
            await racing
        assert await catalog.current(b, "ixpe", "ixpe.pcube", "01002901") is None
        for c in (p, a, b):
            await c.close()
    asyncio.run(body())


# ---------------------------------------------------------------- credentials


def test_issue_and_end_roles(db):
    async def body():
        name = f"wa_{db.tag}"
        conn = await db.agent("producer", "wa")
        async with await db.connect() as admin:
            with pytest.raises(catalog.CatalogError, match="not issued by this catalog"):
                await catalog.issue_role(admin, name="postgres", role_class="reader", run="run1", password="x",
                                         valid_until=datetime.now(UTC) + timedelta(hours=1))
            with pytest.raises(catalog.CatalogError, match="role class"):
                await catalog.issue_role(admin, name="z", role_class="owner", run="run1", password="x",
                                         valid_until=datetime.now(UTC) + timedelta(hours=1))
            with pytest.raises(catalog.CatalogError, match="none of"):
                await catalog.issue_role(admin, name="reconciler", role_class="reader", run="run1", password="x",
                                         valid_until=datetime.now(UTC) + timedelta(hours=1))
            with pytest.raises(catalog.CatalogError, match="not issued by this catalog"):
                await catalog.end_role(admin, name="postgres")
            await conn.execute("ALTER ROLE CURRENT_USER SET statement_timeout = 0")  # the agent changes itself

            await catalog.end_role(admin, name=name)
            with pytest.raises(psycopg.OperationalError):
                await conn.execute("SELECT 1")  # its open session was terminated
            with pytest.raises(psycopg.OperationalError, match="not permitted to log in"):
                await db.connect(name)

            # the next run re-issues the same agent name, here in another class
            await catalog.issue_role(admin, name=name, role_class="reader", run="run2", password="y",
                                     valid_until=datetime.now(UTC) + timedelta(hours=1))
            async with await db.connect(name) as again:
                with pytest.raises(errors.InsufficientPrivilege):
                    await claim(again, recipe())
            cur = await admin.execute("SELECT run, revoked_at IS NULL FROM catalog.credential "
                                      "WHERE kind = 'postgres' AND key_id = %s ORDER BY id", (name,))
            assert await cur.fetchall() == [("run1", False), ("run2", True)]
            cur = await admin.execute("SELECT rolsuper, rolcreaterole, rolvaliduntil IS NOT NULL, rolconfig "
                                      "FROM pg_roles WHERE rolname = %s", (name,))
            assert await cur.fetchone() == (False, False, True, None)  # the agent's own settings are gone
            cur = await admin.execute("SELECT rolpassword FROM pg_authid WHERE rolname = %s", (name,))
            assert (await cur.fetchone())[0].startswith("SCRAM-SHA-256$")
    asyncio.run(body())


def test_s3_credentials_are_recorded_and_revoked(db):
    async def body():
        async with await db.connect() as admin:
            await catalog.record_credential(admin, key_id="AKIA1", agent="analyst_worker_0", run="run1")
            with pytest.raises(errors.UniqueViolation):
                await catalog.record_credential(admin, key_id="AKIA1", agent="lib", run="run1")
            await catalog.revoke_credential(admin, key_id="AKIA1")
            with pytest.raises(catalog.CatalogError, match="no live s3 credential"):
                await catalog.revoke_credential(admin, key_id="AKIA1")
        assert await actions(db) == ["credential.issue", "credential.revoke"]
    asyncio.run(body())


def test_check_schema_refuses_roles_outside_the_catalog(db):
    async def body():
        stray = f"stray_{db.tag}"
        async with await db.connect() as admin:
            await admin.execute(f"CREATE ROLE {stray} LOGIN IN ROLE producer")
            with pytest.raises(catalog.CatalogError, match=f"login {stray} holds producer without a live credential"):
                await catalog.check_schema(db.dsn())
            await admin.execute(f"DROP ROLE {stray}")
            await catalog.check_schema(db.dsn())
            await admin.execute("ALTER ROLE reader LOGIN")
            try:
                with pytest.raises(catalog.CatalogError, match="reader can log in"):
                    await catalog.check_schema(db.dsn())
            finally:
                await admin.execute("ALTER ROLE reader NOLOGIN")
    asyncio.run(body())


# ---------------------------------------------------------------- a unit's retire (module retire, row RT1)

#: Who a unit's retire names (``catalog.retire``'s ``unit``): the run and the unit instance.
UNIT = {"run": "run1", "instance": "reviewer"}


async def _retire_event(db: Db, h: str) -> dict:
    async with await db.connect() as admin:
        cur = await admin.execute("SELECT id, actor, detail FROM catalog.event WHERE action = 'retire' "
                                  "AND recipe_hash = %s ORDER BY id DESC LIMIT 1", (h,))
        event_id, actor, detail = await cur.fetchone()
        return {"id": event_id, "actor": actor, **detail}


async def _object_rows(db: Db, table: str, h: str) -> list[dict]:
    async with await db.connect() as admin:
        async with admin.cursor(row_factory=dict_row) as cur:
            await cur.execute(f"SELECT * FROM catalog.{table} WHERE recipe_hash = %s ORDER BY id", (h,))
            return await cur.fetchall()


def test_a_units_retire_runs_as_the_reconcilers_login_and_records_the_unit(db):
    """User ruling Q6 (2026-12-08): the runtime's reconciler login retires on a unit's behalf; the
    ``retire`` event's actor is that login and its detail names the unit (``by``); ``retirement`` reads
    both back."""
    async def body():
        async with await db.agent("producer", "wa") as p:
            h = await committed_product(db, p)
        rc = await db.agent("reconciler", "rc")
        done = await catalog.retire(rc, h, "frees 2 GiB", None, None, unit=UNIT)
        assert (done["status"], done["by"]) == ("retired", UNIT)
        event = await _retire_event(db, h)
        assert (event["actor"], event["by"], event["reason"]) == (f"rc_{db.tag}", UNIT, "frees 2 GiB")
        async with await db.connect() as admin:
            assert (await catalog.product(admin, h))["state"] == "retired"
            told = await catalog.retirement(admin, h)
        assert (told["by"], told["unit"], told["reason"], told["deleted_at"]) == (f"rc_{db.tag}", UNIT, "frees 2 GiB", None)
        await rc.close()
    asyncio.run(body())


@pytest.mark.parametrize("caller, unit, refusal", [
    ("producer", UNIT, errors.InsufficientPrivilege),
    ("reader", UNIT, errors.InsufficientPrivilege),
    ("admin", UNIT, errors.InsufficientPrivilege),  # the runtime's superuser is not its reconciler login
    ("human", UNIT, errors.InsufficientPrivilege),  # the human retires as itself, never for a unit
    ("reconciler", None, errors.InsufficientPrivilege),  # without a unit only the human retires
    ("reconciler", {"run": "run1"}, errors.InvalidParameterValue),
    ("reconciler", {"run": "", "instance": "reviewer"}, errors.InvalidParameterValue),
    ("reconciler", {**UNIT, "extra": "x"}, errors.InvalidParameterValue),
])
def test_only_the_reconciler_retires_for_a_unit_and_only_the_human_without_one(db, caller, unit, refusal):
    async def body():
        async with await db.agent("producer", "wa") as p:
            h = await committed_product(db, p)
        if caller == "admin":
            conn = await db.connect()
        elif caller == "human":
            conn = await db.connect(catalog.HUMAN_ROLE)
        else:
            conn = await db.agent(caller, "x")
        try:
            with pytest.raises(refusal):
                await catalog.retire(conn, h, "x", None, None, unit=unit)
        finally:
            await conn.close()
        async with await db.connect() as admin:
            assert (await catalog.product(admin, h))["state"] == "committed"
    asyncio.run(body())


@pytest.mark.parametrize("who", ["unit", "human"])
def test_a_retire_moves_the_products_versions_out_of_catalog_object(db, who):
    """User ruling Q1 and coordinator's call C1: every retire moves its product's object rows into
    ``catalog.retired_object`` under the ``retire`` event, so a reader of ``catalog.object`` (the
    toolkit's catalog, ``_objects``, the reconciler) sees only live versions; nothing is lost (the rows
    and the event name every version). Both tables stay append-only outside a retire."""
    async def body():
        async with await db.agent("producer", "wa") as p:
            h = (await claim(p, recipe()))["recipe_hash"]
            await commit(p, h, objects(h, 2))
        before = await _object_rows(db, "object", h)
        if who == "unit":
            async with await db.agent("reconciler", "rc") as rc:
                await catalog.retire(rc, h, "frees space", None, None, unit=UNIT)
        else:
            async with await db.connect(catalog.HUMAN_ROLE) as human:
                await catalog.retire(human, h, "frees space", None, None)
        event = await _retire_event(db, h)
        assert await _object_rows(db, "object", h) == []
        moved = await _object_rows(db, "retired_object", h)
        keep = ("store", "bucket", "key", "version_id", "sha256", "size", "recipe_hash", "created_by")
        assert [{k: r[k] for k in keep} for r in moved] == [{k: r[k] for k in keep} for r in before]
        assert {r["retire_event"] for r in moved} == {event["id"]}
        assert [o["version_id"] for o in event["objects"]] == [r["version_id"] for r in before]
        async with await db.connect() as admin:
            assert [r["version_id"] for r in await catalog.retired_objects(admin, h)] == [r["version_id"] for r in before]
            await admin.execute("SET ROLE owner")
            for query in ["DELETE FROM catalog.retired_object", "UPDATE catalog.retired_object SET size = 0",
                          "TRUNCATE catalog.retired_object", "DELETE FROM catalog.object"]:
                with pytest.raises(errors.InsufficientPrivilege, match="append-only"):
                    await admin.execute(query)
        async with await db.agent("reader", "lib") as reader:
            assert await call(reader, "SELECT count(*) FROM catalog.retired_object WHERE recipe_hash = %s", h) == 2
    asyncio.run(body())


def test_a_unit_may_not_retire_what_the_human_ingested(db):
    """Ruling Q4's second wall: a product the human ingested (provenance ``human-ingest``) cannot be made
    again, so the catalog refuses a unit's retire of it; the human's own retire of it stands."""
    async def body():
        async with await db.agent("producer", "wa") as p:
            h = (await claim(p, recipe(subject="ingested")))["recipe_hash"]
            await commit(p, h, objects(h), toolkit="human-ingest", env="human-ingest")
        async with await db.agent("reconciler", "rc") as rc:
            with pytest.raises(errors.InvalidParameterValue, match="ingested by the human"):
                await catalog.retire(rc, h, "frees space", None, None, unit=UNIT)
        async with await db.connect() as admin:
            assert (await catalog.product(admin, h))["state"] == "committed"
        async with await db.connect(catalog.HUMAN_ROLE) as human:
            assert (await catalog.retire(human, h, "the human's call", None, None))["status"] == "retired"
    asyncio.run(body())


def test_a_recipe_a_unit_retired_is_made_again_and_reused_with_only_its_new_versions(db):
    """User ruling Q1: after a unit's retire, ``claim`` starts a new production of the recipe (generation +
    1, event ``claim.reproduce``, a production-starting action for recency); once it commits, ``reuse``
    answers only the new versions."""
    async def body():
        async with await db.agent("producer", "wa") as p:
            h = await committed_product(db, p)
            async with await db.agent("reconciler", "rc") as rc:
                await catalog.retire(rc, h, "frees space", None, None, unit=UNIT)
                # review F1: the recipe is made again once the retire's deletion is recorded
                await catalog.retire_done(rc, h, [], [], unit=UNIT)
            again = await claim(p, recipe())
            assert (again["status"], again["recipe_hash"], again["generation"]) == ("claimed", h, 2)
            fresh = [{**o, "key": o["key"].replace("out", "again"), "version_id": "w" + o["version_id"]}
                     for o in objects(h)]
            assert (await commit(p, h, fresh))["status"] == "committed"
            reuse = await claim(p, recipe())
        assert reuse["status"] == "reuse"
        assert [(o["key"], o["version_id"]) for o in reuse["objects"]] == [(o["key"], o["version_id"]) for o in fresh]
        assert "claim.reproduce" in await actions(db)
        assert "claim.reproduce" in catalog.PRODUCTION_ACTIONS
        async with await db.connect() as admin:
            assert (await catalog.product(admin, h))["state"] == "committed"
            assert [r["version_id"] for r in await catalog.objects(admin, h)] == [o["version_id"] for o in fresh]
    asyncio.run(body())


def test_a_recipe_a_unit_retired_is_claimed_again_only_once_its_deletion_is_recorded(db):
    """Review F1: while a unit's retire has no ``retire.deleted`` after it (its deletion under way, or cut
    short until the next launch completes it), ``claim`` answers ``retired`` saying so, so no new
    production uploads bytes the deletion would then remove; once the deletion is recorded the recipe is
    made again (``claim.reproduce``)."""
    async def body():
        async with await db.agent("producer", "wa") as p:
            h = await committed_product(db, p)
            async with await db.agent("reconciler", "rc") as rc:
                await catalog.retire(rc, h, "frees space", None, None, unit=UNIT)
                waiting = await claim(p, recipe())
                assert (waiting["status"], waiting["recipe_hash"]) == ("retired", h)
                assert "frees space" in waiting["reason"] and "deletion" in waiting["reason"]
                assert "under way" in waiting["reason"] and "made again once" in waiting["reason"]
                async with await db.connect() as admin:
                    assert (await catalog.product(admin, h))["state"] == "retired"
                await catalog.retire_done(rc, h, [], [], unit=UNIT)
            again = await claim(p, recipe())
        assert (again["status"], again["generation"]) == ("claimed", 2)
        assert (await actions(db))[-1] == "claim.reproduce"
    asyncio.run(body())


def test_a_unit_may_not_retire_what_the_reconciler_found_nondeterministic(db):
    """Review F3: a recipe the reconciler judged nondeterministic waits for the human's decision; a unit's
    retire (which lets ``claim`` make it again) is refused, the human's own retire stands."""
    async def body():
        async with await db.agent("producer", "wa") as p:
            h = await committed_product(db, p)
        async with await db.agent("reconciler", "rc") as rc:
            await call(rc, "SELECT catalog.verify(%s, 'nondeterministic', 'two outputs')", h)
            with pytest.raises(errors.InvalidParameterValue, match="nondeterministic.*the human decides"):
                await catalog.retire(rc, h, "frees space", None, None, unit=UNIT)
        async with await db.connect() as admin:
            assert (await catalog.product(admin, h))["state"] == "nondeterministic"
        async with await db.connect(catalog.HUMAN_ROLE) as human:
            assert (await catalog.retire(human, h, "the human's call", None, None))["status"] == "retired"
    asyncio.run(body())


def test_a_recipe_the_human_retired_is_never_claimed_again(db):
    """Guard (user ruling Q1: the human's retire stays final): ``claim`` answers ``retired`` with its reason."""
    async def body():
        async with await db.agent("producer", "wa") as p:
            h = await committed_product(db, p)
            async with await db.connect(catalog.HUMAN_ROLE) as human:
                await catalog.retire(human, h, "bad data", None, None)
            answer = await claim(p, recipe())
        assert (answer["status"], answer["reason"]) == ("retired", "bad data")
    asyncio.run(body())


def test_retire_done_follows_the_latest_retire_and_its_callers_kind(db):
    """A unit's retire is recorded done by the reconciler's login for that unit, never by the human (and
    the human's never by the reconciler); "already recorded" reads the latest retire, so a product made
    again and retired again records its deletion again."""
    async def body():
        p = await db.agent("producer", "wa")
        rc = await db.agent("reconciler", "rc")
        human = await db.connect(catalog.HUMAN_ROLE)
        h = await committed_product(db, p)
        await catalog.retire(rc, h, "frees space", None, None, unit=UNIT)
        with pytest.raises(errors.InsufficientPrivilege):
            await catalog.retire_done(human, h, [], [])
        await catalog.retire_done(rc, h, [{"bucket": "ixpe", "key": "k", "version_id": "v0"}], [], unit=UNIT)
        with pytest.raises(errors.InvalidParameterValue, match="already recorded"):
            await catalog.retire_done(rc, h, [], [], unit=UNIT)
        await claim(p, recipe())
        await commit(p, h, [{**o, "key": o["key"] + ".2", "version_id": "w0"} for o in objects(h)])
        await catalog.retire(rc, h, "frees space again", None, None, unit=UNIT)
        async with await db.connect() as admin:
            assert (await catalog.retirement(admin, h))["deleted_at"] is None
            await catalog.retire_done(rc, h, [], [], unit=UNIT)
            told = await catalog.retirement(admin, h)
        assert told["deleted_at"] is not None and told["reason"] == "frees space again"
        h2 = await committed_product(db, p, recipe(subject="human"))
        await catalog.retire(human, h2, "the human's", None, None)
        with pytest.raises(errors.InsufficientPrivilege):
            await catalog.retire_done(rc, h2, [], [], unit=UNIT)
        await catalog.retire_done(human, h2, [], [])
        for conn in (p, rc, human):
            await conn.close()
    asyncio.run(body())


def test_a_version_2_catalog_upgrades_moving_its_retired_products_rows(server, db):
    """Coordinator's call C1: the v3 upgrade moves the rows of a product the human retired under v2 into
    ``retired_object``, under its ``retire`` event; the upgraded catalog equals a fresh install."""
    name = "t" + uuid.uuid4().hex
    with psycopg.connect(f"host={server} user=postgres dbname=postgres", autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    old = Db(server, name)

    async def body():
        async with await old.connect() as admin:
            async with admin.transaction():
                await admin.execute(CATALOG_V1.read_text())
                await admin.execute("INSERT INTO catalog.schema_version (version) VALUES (1)")
                await admin.execute(catalog.UPGRADES[2].read_text())
                await admin.execute("INSERT INTO catalog.schema_version (version) VALUES (2)")
        producer = await old.agent("producer", "w")
        h = await committed_product(old, producer)
        kept = await committed_product(old, producer, recipe(subject="kept"))
        await producer.close()
        async with await old.connect(catalog.HUMAN_ROLE) as human:
            await call(human, "SELECT catalog.retire(%s, %s, NULL, NULL)", h, "under v2")
        await catalog.apply_schema(old.dsn())
        await catalog.check_schema(old.dsn())
        assert await _definitions(old) == await _definitions(db)
        assert await _object_rows(old, "object", h) == []
        moved = await _object_rows(old, "retired_object", h)
        assert [r["version_id"] for r in moved] == [o["version_id"] for o in objects(h)]
        assert {r["retire_event"] for r in moved} == {(await _retire_event(old, h))["id"]}
        assert [r["version_id"] for r in await _object_rows(old, "object", kept)] == [o["version_id"] for o in objects(kept)]
    asyncio.run(body())

    async def end_all():
        async with await old.connect() as admin:
            for role in old.issued:
                await catalog.end_role(admin, name=role)
    asyncio.run(end_all())


# ---------------------------------------------------------------- flags by generation (module flag_generation)

async def fail(conn, h: str, reason: str = "the archive answered 404") -> dict:
    return await call(conn, "SELECT catalog.fail(%s, %s)", h, reason)


async def stamp(conn, h: str, flags: list[str], receipt: str, generation: int) -> int:
    return await catalog.stamp_flags(conn, h, flags, receipt, generation)


async def _live(d: Db, h: str) -> list[tuple]:
    async with await d.connect() as admin:
        cur = await admin.execute("SELECT generation, flag FROM catalog.live_flag WHERE recipe_hash = %s "
                                  "ORDER BY generation, flag", (h,))
        return [tuple(row) for row in await cur.fetchall()]


async def _s7(p, r, subject: str, *, verified: bool = True) -> str:
    """Step 7's product: two generations given up and stamped ``failed`` by the runtime (receipts r46,
    r47), a third committed (and verified by the reconciler)."""
    h = (await claim(p, recipe(subject=subject)))["recipe_hash"]
    await fail(p, h)
    assert await stamp(r, h, ["failed"], "run/acquire:r46", 1) == 1
    assert (await claim(p, recipe(subject=subject)))["generation"] == 2
    await fail(p, h)
    assert await stamp(r, h, ["failed"], "run/acquire:r47", 2) == 1
    assert (await claim(p, recipe(subject=subject)))["generation"] == 3
    await commit(p, h, objects(h, 2))
    if verified:
        await catalog.verify(r, h)
    return h


def test_a_stamp_names_a_generation_the_product_has_made(db):
    """A stamp records the production it is for: one the product has made (1 up to its generation), one row
    per (generation, flag, receipt); the form without a generation is gone."""
    async def body():
        p = await db.agent("producer", "wa")
        async with await db.agent("reconciler", "rec") as r:
            h = (await claim(p, recipe()))["recipe_hash"]
            await fail(p, h)
            await claim(p, recipe())  # the retry: generation 2
            assert await stamp(r, h, ["failed"], "run/a:r1", 1) == 1
            assert await stamp(r, h, ["failed"], "run/a:r1", 2) == 1  # the same receipt, another production
            assert await stamp(r, h, ["failed"], "run/a:r1", 2) == 0
            for generation in (0, 3, None):
                with pytest.raises(errors.InvalidParameterValue, match="generation"):
                    await stamp(r, h, ["failed"], "run/a:r2", generation)
            with pytest.raises(errors.UndefinedFunction):
                await call(r, "SELECT catalog.stamp_flags(%s, %s, %s)", h, ["failed"], "run/a:r3")
            assert [(f["flag"], f["generation"]) for f in await catalog.product_flags(r, h)] == [
                ("failed", 1), ("failed", 2)]
        await p.close()
    asyncio.run(body())


def test_object_rows_record_the_generation_that_committed_or_adopted_them_and_a_retire_keeps_it(db):
    async def body():
        p = await db.agent("producer", "wa")
        me = f"wa_{db.tag}"
        async with await db.agent("reconciler", "rec") as r:
            h = (await claim(p, recipe(subject="committed")))["recipe_hash"]
            await fail(p, h)
            await claim(p, recipe(subject="committed"))
            await commit(p, h, objects(h, 2))
            assert [o["generation"] for o in await _object_rows(db, "object", h)] == [2, 2]
            o = (await claim(p, recipe(subject="orphan")))["recipe_hash"]
            await fail(p, o)
            assert (await claim(p, recipe(subject="orphan"), "300 milliseconds"))["generation"] == 2
            time.sleep(0.4)
            await catalog.adopt_orphan(r, o, objects(o), toolkit_commit="c", env_fingerprint="e", producer=me,
                                       reason="stored, never committed", generation=2)
            assert [x["generation"] for x in await _object_rows(db, "object", o)] == [2]
        async with await db.connect(catalog.HUMAN_ROLE) as human:
            await catalog.retire(human, h, "frees space", None, None)
        assert [x["generation"] for x in await _object_rows(db, "retired_object", h)] == [2, 2]
        await p.close()
    asyncio.run(body())


def test_the_pointer_rules_read_the_flags_of_the_products_own_generation(db):
    """S7: flags stamped on generations 1 and 2 do not keep generation 3 from becoming current (the
    reconciler's move, a retire's replacement); a late stamp on an old generation leaves the pointer; a
    stamp on the product's own generation takes it off and refuses the reconciler's move."""
    async def body():
        p = await db.agent("producer", "wa")
        async with await db.agent("reconciler", "rec") as r:
            moved = await _s7(p, r, "moved")
            assert await _live(db, moved) == [(1, "failed"), (2, "failed")]
            done = await catalog.move_current(r, "ixpe", "ixpe.pcube", "moved", moved, 0, "newest qualifying")
            assert done["status"] == "moved"
            k = await committed_product(db, p, recipe(subject="retired", emin=1.0))  # another recipe of the group
            await catalog.verify(r, k)
            await catalog.move_current(r, "ixpe", "ixpe.pcube", "retired", k, 0, "newest qualifying")
            h = await _s7(p, r, "retired")
            async with await db.connect(catalog.HUMAN_ROLE) as human:
                done = await catalog.retire(human, k, "superseded", h, 1)
            assert done["status"] == "retired" and done["pointer"]["recipe_hash"] == h
            assert await stamp(r, h, ["failed"], "run/acquire:r46-late", 1) == 1  # an old production's stamp
            assert (await catalog.current(r, "ixpe", "ixpe.pcube", "retired"))["recipe_hash"] == h
            assert await stamp(r, h, ["failed"], "run/acquire:r48", 3) == 1  # its own production's
            pointer = await catalog.current(r, "ixpe", "ixpe.pcube", "retired")
            assert pointer["recipe_hash"] is None
            with pytest.raises(errors.InvalidParameterValue, match="carries flags"):
                await catalog.move_current(r, "ixpe", "ixpe.pcube", "retired", h, pointer["seq"], "try")
        await p.close()
    asyncio.run(body())


def test_a_clear_covers_the_flag_on_every_generation_up_to_now(db):
    """Main's ruling: the human's clear covers every stamp of that flag since the last clear, whatever
    production it names; a flag live only on an earlier generation is still the human's to clear."""
    async def body():
        p = await db.agent("producer", "wa")
        async with await db.agent("reconciler", "rec") as r:
            h = await _s7(p, r, "cleared", verified=False)
        async with await db.connect(catalog.HUMAN_ROLE) as human:
            done = await catalog.clear_flag(human, h, "failed", "flag from failed gens 1-2; gen 3 committed cleanly")
            assert done["receipts"] == ["run/acquire:r46", "run/acquire:r47"]
            assert await _live(db, h) == []
            with pytest.raises(errors.InvalidParameterValue, match="carries no live flag failed"):
                await catalog.clear_flag(human, h, "failed", "again")
        await p.close()
    asyncio.run(body())


async def _triggers(d: Db) -> list[tuple]:
    async with await d.connect() as admin:
        cur = await admin.execute("SELECT c.relname, t.tgname, t.tgenabled FROM pg_trigger t JOIN pg_class c "
                                  "ON c.oid = t.tgrelid WHERE c.relnamespace = 'catalog'::regnamespace "
                                  "AND NOT t.tgisinternal ORDER BY 1, 2")
        return [tuple(row) for row in await cur.fetchall()]


def test_a_version_3_catalog_upgrades_giving_each_flag_and_object_its_generation(server, db):
    """The v4 upgrade on step 7's history: each stamp gets the generation its product was at when it was
    stamped (r46 at 1, r47 at 2), each object the generation that committed it, each retired row the
    generation its retire took out; the human's clear stays; the append-only triggers are on again and the
    upgraded catalog equals a fresh install."""
    name = "t" + uuid.uuid4().hex
    with psycopg.connect(f"host={server} user=postgres dbname=postgres", autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    old = Db(server, name)

    async def v3_stamp(r, h, flags, receipt):  # the version-3 form the live stores' runtime called
        return await call(r, "SELECT catalog.stamp_flags(%s, %s, %s)", h, flags, receipt)

    async def body():
        async with await old.connect() as admin:
            async with admin.transaction():
                await admin.execute(CATALOG_V1.read_text())
                await admin.execute("INSERT INTO catalog.schema_version (version) VALUES (1)")
                for version in (2, 3):
                    await admin.execute(catalog.UPGRADES[version].read_text())
                    await admin.execute("INSERT INTO catalog.schema_version (version) VALUES (%s)", (version,))
        p = await old.agent("producer", "w")
        async with await old.agent("reconciler", "rec") as r:
            h = (await claim(p, recipe(subject="s7")))["recipe_hash"]
            await fail(p, h)
            await v3_stamp(r, h, ["failed"], "run/acquire:r46")
            await claim(p, recipe(subject="s7"))
            await fail(p, h)
            await v3_stamp(r, h, ["failed"], "run/acquire:r47")
            await claim(p, recipe(subject="s7"))
            await commit(p, h, objects(h, 2))
            t = await committed_product(old, p, recipe(subject="seeded"))
            await v3_stamp(r, t, ["synthetic"], "ci-seed")
            k = (await claim(p, recipe(subject="retired")))["recipe_hash"]
            await fail(p, k)
            await claim(p, recipe(subject="retired"))
            await commit(p, k, objects(k))
            twice = await committed_product(old, p, recipe(subject="twice"))  # retired, made again, retired
            await catalog.retire(r, twice, "frees space", None, None, unit=UNIT)
            await catalog.retire_done(r, twice, objects(twice), [], unit=UNIT)
            assert (await claim(p, recipe(subject="twice")))["generation"] == 2
            await commit(p, twice, [{**o, "version_id": "g2"} for o in objects(twice)])
            await catalog.retire(r, twice, "frees space again", None, None, unit=UNIT)
        async with await old.connect(catalog.HUMAN_ROLE) as human:
            await catalog.clear_flag(human, h, "failed", "flag from failed gens 1-2; gen 3 committed cleanly")
            await call(human, "SELECT catalog.retire(%s, %s, NULL, NULL)", k, "under v3")
        await p.close()
        await catalog.apply_schema(old.dsn())
        await catalog.check_schema(old.dsn())
        assert await _definitions(old) == await _definitions(db)
        assert await _triggers(old) == await _triggers(db)
        async with await old.connect() as admin:
            history = await catalog.product_flags(admin, h)
            assert [(f["action"], f["receipt"], f["generation"]) for f in history] == [
                ("stamp", "run/acquire:r46", 1), ("stamp", "run/acquire:r47", 2), ("cleared", None, None)]
            assert [(f["flag"], f["generation"]) for f in await catalog.product_flags(admin, t)] == [("synthetic", 1)]
            for statement in ("UPDATE catalog.product_flag SET generation = 3", "DELETE FROM catalog.object"):
                with pytest.raises(errors.InsufficientPrivilege, match="append-only"):
                    await admin.execute(statement)
        assert await _live(old, h) == [] and await _live(old, t) == [(1, "synthetic")]
        assert [o["generation"] for o in await _object_rows(old, "object", h)] == [3, 3]
        assert [o["generation"] for o in await _object_rows(old, "retired_object", k)] == [2]
        assert [(o["version_id"], o["generation"]) for o in await _object_rows(old, "retired_object", twice)] == [
            ("v0", 1), ("g2", 2)]
        async with await old.connect() as admin:
            cur = await admin.execute("SELECT version FROM catalog.schema_version ORDER BY version")
            assert [row[0] for row in await cur.fetchall()] == list(range(1, catalog.SCHEMA_VERSION + 1))
    asyncio.run(body())

    async def end_all():
        async with await old.connect() as admin:
            for role in old.issued:
                await catalog.end_role(admin, name=role)
    asyncio.run(end_all())


def test_generation_at_names_the_generation_each_claim_action_left(db):
    """Review F2: ``generation_at`` after each kind of claim (a first claim, a renewal, a restart by its owner
    after expiry, a takeover, a retry after a fail, a reproduction after a unit's retire) names the
    generation the claim answered."""
    async def body():
        a, b = await db.agent("producer", "wa"), await db.agent("producer", "wb")
        rd = await db.agent("reader", "rd")
        r = recipe(subject="actions")

        async def now(h):
            return await call(rd, "SELECT catalog.generation_at(%s, (SELECT max(id) FROM catalog.event))", h)

        first = await claim(a, r, "300 milliseconds")
        h = first["recipe_hash"]
        seen = [(first["generation"], await now(h))]
        seen.append(((await claim(a, r, "300 milliseconds"))["generation"], await now(h)))  # claim.renew
        time.sleep(0.4)
        seen.append(((await claim(a, r, "300 milliseconds"))["generation"], await now(h)))  # claim.restart
        time.sleep(0.4)
        seen.append(((await claim(b, r))["generation"], await now(h)))  # claim.takeover
        await fail(b, h)
        seen.append(((await claim(b, r))["generation"], await now(h)))  # claim.retry
        await commit(b, h, objects(h))
        async with await db.agent("reconciler", "rec") as rc:
            await catalog.retire(rc, h, "frees space", None, None, unit=UNIT)
            await catalog.retire_done(rc, h, objects(h), [], unit=UNIT)
        seen.append(((await claim(a, r))["generation"], await now(h)))  # claim.reproduce
        assert seen == [(1, 1), (1, 1), (2, 2), (3, 3), (4, 4), (5, 5)]
        assert [x for x in await actions(db) if x.startswith("claim")] == [
            "claim", "claim.renew", "claim.restart", "claim.takeover", "claim.retry", "claim.reproduce"]
        for conn in (a, b, rd):
            await conn.close()
    asyncio.run(body())


def test_a_version_3_upgrade_refuses_a_stamp_no_event_explains_and_stays_at_version_3(server):
    """Review F2: a stamp whose ``stamp_flags`` event is missing gets no guessed generation; the upgrade
    stops, its transaction leaves the catalog at version 3."""
    name = "t" + uuid.uuid4().hex
    with psycopg.connect(f"host={server} user=postgres dbname=postgres", autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    old = Db(server, name)

    async def body():
        async with await old.connect() as admin:
            async with admin.transaction():
                await admin.execute(CATALOG_V1.read_text())
                await admin.execute("INSERT INTO catalog.schema_version (version) VALUES (1)")
                for version in (2, 3):
                    await admin.execute(catalog.UPGRADES[version].read_text())
                    await admin.execute("INSERT INTO catalog.schema_version (version) VALUES (%s)", (version,))
        p = await old.agent("producer", "w")
        h = await committed_product(old, p)
        await p.close()
        async with await old.connect() as admin:  # a stamp row written without its event
            await admin.execute("INSERT INTO catalog.product_flag (recipe_hash, flag, receipt) "
                                "VALUES (%s, 'failed', 'run/ghost:r1')", (h,))
        with pytest.raises(errors.DataException, match="no event names the generation of product_flag"):
            await catalog.apply_schema(old.dsn())
        with pytest.raises(catalog.CatalogError, match="version 3"):
            await catalog.check_schema(old.dsn())
    asyncio.run(body())

    async def end_all():
        async with await old.connect() as admin:
            for role in old.issued:
                await catalog.end_role(admin, name=role)
    asyncio.run(end_all())

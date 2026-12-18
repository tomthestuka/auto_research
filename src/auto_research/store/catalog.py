"""The store catalog: Postgres schema, roles and the runtime's own calls.

Bytes and version ids live in S3; every mutable fact about them lives here (``catalog.sql``):
products named by recipe hash with their claim state, the objects each product wrote, the
"current" pointer per (bucket, kind, subject) with its append-only history, the credentials issued per
agent and run, and an append-only event log. Agents never write a table: a producer calls
``catalog.claim`` / ``catalog.commit`` / ``catalog.fail`` (SQL, from the toolkit's helper), the
runtime's reconciler calls ``verify`` / ``adopt_orphan`` / ``move_current`` (wrapped below); each is a
SECURITY DEFINER function owned by the human's ``owner`` role that names its caller by
``session_user``.

This module holds what the runtime does with the catalog: install the schema (:func:`apply_schema`),
check it at launch (:func:`check_schema`), issue and end each agent's login role
(:func:`issue_role`, :func:`end_role`), record S3 keys (:func:`record_credential`,
:func:`revoke_credential`), and the reconciler's calls and reads. Every function taking a
connection expects one in autocommit mode.
"""

from __future__ import annotations

import asyncio
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg import pq, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from tenacity import AsyncRetrying, Retrying, retry_if_exception_type, stop_after_delay, wait_exponential_jitter

#: The schema version this code reads and writes; :func:`check_schema` refuses any other.
SCHEMA_VERSION = 4
#: Version 1, then each later version's upgrade in order (``catalog_<n>.sql``): a fresh install runs
#: them all, an older catalog the upgrades past its version, in one transaction.
SCHEMA_SQL = Path(__file__).with_name("catalog.sql")
UPGRADES = {2: Path(__file__).with_name("catalog_2.sql"), 3: Path(__file__).with_name("catalog_3.sql"),
            4: Path(__file__).with_name("catalog_4.sql")}
#: The classes a login role may join. ``owner`` is the human's and is never issued.
ROLE_CLASSES = ("reader", "producer", "reconciler")
CATALOG_ROLES = ("owner", *ROLE_CLASSES)
_ROLE_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


#: The human's own login (coordinator ruling 11-10): a LOGIN role in ``owner``, never a superuser, made
#: without a password by the store's first start; the human sets its password (``set_human_password``,
#: ``python -m auto_research.store human-password``), which no ``.env`` and no runtime process holds.
#: ``clear_flag`` and human pointer overrides run as it.
HUMAN_ROLE = "ar_human"


class CatalogError(RuntimeError):
    """The catalog is missing, at another schema version, or a role request was refused."""


# -- connections ---------------------------------------------------------------------------------

#: psycopg's own arguments of a connection object; every other keyword is a libpq connection parameter.
_SESSION_ARGS = frozenset({"autocommit", "prepare_threshold", "context", "row_factory", "cursor_factory"})


class _NoAnswer(Exception):
    """A connection that failed while the server did not answer (the one failure retried)."""


def _attempt(conninfo: str, kwargs: dict[str, Any]) -> tuple[dict[str, Any], str, float]:
    """``(kwargs, target, budget)``: ``connect_timeout`` set unless given (``store_connect_timeout_s`` in
    whole seconds, libpq's unit), the conninfo libpq's ping asks, and ``store_catalog_retry_s``."""
    from auto_research.env import runtime_timeouts

    timeouts = runtime_timeouts()
    kwargs = {"connect_timeout": max(1, math.ceil(timeouts.store_connect_s)), **kwargs}
    target = make_conninfo(conninfo, **{k: v for k, v in kwargs.items() if k not in _SESSION_ARGS})
    return kwargs, target, timeouts.store_catalog_retry_s


def statement_options() -> str:
    """The libpq ``options`` of a catalog statement's bound: ``statement_timeout`` in milliseconds from
    ``store_statement_timeout_s``, read at the call; a statement the server cancels is its answer."""
    from auto_research.env import runtime_timeouts

    return f"-c statement_timeout={round(runtime_timeouts().store_statement_s * 1000)}"


def _classify(error: psycopg.OperationalError, target: str) -> _NoAnswer:
    """libpq's ping decides (PQping): ``NO_RESPONSE`` or ``REJECT`` (starting, stopping, recovering) did
    not answer; ``OK`` answered, so ``error`` is a refusal, raised; ``NO_ATTEMPT`` is our bug, raised.
    psycopg's ``ConnectionTimeout`` did not answer by its type (a ping after it could read a server that
    resumed as a refusal)."""
    if isinstance(error, psycopg.errors.ConnectionTimeout):
        return _NoAnswer()
    if pq.PGconn.ping(target.encode()) in (pq.Ping.NO_RESPONSE, pq.Ping.REJECT):
        return _NoAnswer()
    raise error


def _retry(budget: float) -> dict[str, Any]:
    return {"retry": retry_if_exception_type(_NoAnswer), "stop": stop_after_delay(budget),
            "wait": wait_exponential_jitter(), "reraise": True}


def _unreachable(target: str, budget: float) -> Exception:
    from auto_research.store.records import StoreUnreachable  # records imports this module's users

    params = conninfo_to_dict(target)
    where = " ".join(f"{k}={params[k]}" for k in ("host", "port", "dbname") if k in params)
    return StoreUnreachable(f"the catalog at {where} did not answer within {budget:g} s")


def connect(conninfo: str = "", **kwargs: Any) -> psycopg.Connection:
    """A catalog connection (``with catalog.connect(...) as conn``), ``kwargs`` to psycopg. Only its
    establishment is retried (tenacity, within ``store_catalog_retry_s``) while the server does not
    answer (:func:`_classify`), then :class:`~auto_research.store.records.StoreUnreachable`; a statement
    is never re-run."""
    kwargs, target, budget = _attempt(conninfo, kwargs)
    try:
        for attempt in Retrying(**_retry(budget)):
            with attempt:
                try:
                    return psycopg.Connection.connect(conninfo, **kwargs)
                except psycopg.OperationalError as exc:
                    raise _classify(exc, target) from exc
    except _NoAnswer as failed:
        raise _unreachable(target, budget) from failed.__cause__


async def aconnect(conninfo: str = "", **kwargs: Any) -> psycopg.AsyncConnection:
    """:func:`connect` for asyncio; the ping runs in a worker thread."""
    kwargs, target, budget = _attempt(conninfo, kwargs)
    try:
        async for attempt in AsyncRetrying(**_retry(budget)):
            with attempt:
                try:
                    return await psycopg.AsyncConnection.connect(conninfo, **kwargs)
                except psycopg.OperationalError as exc:
                    raise await asyncio.to_thread(_classify, exc, target) from exc
    except _NoAnswer as failed:
        raise _unreachable(target, budget) from failed.__cause__


async def apply_schema(dsn: str, *, install: bool = True) -> None:
    """Install the catalog in ``dsn``'s database, upgrade an older one, or confirm it is already at
    :data:`SCHEMA_VERSION`.

    ``dsn`` connects as a superuser (the cluster's bootstrap role): it creates the four roles if
    missing and the schema owned by ``owner``, in one transaction, then runs :func:`check_schema`'s
    role checks, so roles found in the cluster that can log in, or logins holding a class without a
    credential, refuse the install. One catalog per cluster: the roles are cluster-wide. A catalog at
    an older version gets each upgrade past it (:data:`UPGRADES`) in one transaction; a newer one is
    refused. ``install=False`` (a store that already serves) upgrades only: a database without the
    catalog is left as it is, for :func:`check_schema` to report.
    """
    async with await aconnect(dsn) as conn:
        async with conn.transaction():
            # two starts at once (concurrent launches) install or upgrade one after the other
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('auto_research.catalog.apply_schema'))")
            found = await _installed_version(conn)
            if found is None and not install:
                return
            if found is not None and found > SCHEMA_VERSION:
                raise CatalogError(f"catalog schema is version {found}; this code installs version "
                                   f"{SCHEMA_VERSION} and holds no upgrade from {found}")
            if found is None:
                await conn.execute(SCHEMA_SQL.read_text())
            for version, path in sorted(UPGRADES.items()):
                if found is None or found < version:
                    await conn.execute(path.read_text())
                    if found is not None:  # an upgrade records each version it passes
                        await conn.execute("INSERT INTO catalog.schema_version (version) VALUES (%s)", (version,))
            if found is None:
                await conn.execute("INSERT INTO catalog.schema_version (version) VALUES (%s)", (SCHEMA_VERSION,))
            cur = await conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (HUMAN_ROLE,))
            if await cur.fetchone() is None:  # no password: it logs in once the human sets one
                await conn.execute(sql.SQL("CREATE ROLE {} LOGIN INHERIT NOSUPERUSER NOCREATEROLE NOCREATEDB "
                                           "NOREPLICATION NOBYPASSRLS IN ROLE owner").format(sql.Identifier(HUMAN_ROLE)))
            if found is not None:
                return
            if problems := await _role_problems(conn):
                raise CatalogError("catalog roles: " + "; ".join(problems))


async def check_schema(dsn: str) -> None:
    """Preflight: the catalog at ``dsn`` is at :data:`SCHEMA_VERSION`, its four roles exist and cannot
    log in, and every login holding reader, producer or reconciler has a live credential from this
    catalog. Raises :class:`CatalogError` naming what is wrong.
    """
    async with await aconnect(dsn) as conn:
        found = await _installed_version(conn)
        if found is None:
            raise CatalogError("no catalog schema in this database; install it with "
                               "auto_research.store.catalog.apply_schema")
        if found != SCHEMA_VERSION:
            upgrade = (" start the store (python -m auto_research.store start --store <name>) to upgrade it"
                       if found < SCHEMA_VERSION else "")
            raise CatalogError(f"catalog schema is version {found}; this code reads version {SCHEMA_VERSION};"
                               + upgrade)
        if problems := await _role_problems(conn):
            raise CatalogError("catalog roles: " + "; ".join(problems))


async def _installed_version(conn: psycopg.AsyncConnection) -> int | None:
    cur = await conn.execute("SELECT to_regclass('catalog.schema_version') IS NOT NULL")
    if not (await cur.fetchone())[0]:
        return None
    cur = await conn.execute("SELECT max(version) FROM catalog.schema_version")
    return (await cur.fetchone())[0]


async def _role_problems(conn: psycopg.AsyncConnection) -> list[str]:
    cur = await conn.execute("SELECT rolname, rolcanlogin OR rolsuper FROM pg_roles WHERE rolname = ANY(%s)",
                             (list(CATALOG_ROLES),))
    roles = dict(await cur.fetchall())
    problems = [f"{r} is missing" for r in CATALOG_ROLES if r not in roles]
    problems += [f"{r} can log in or is a superuser; it is a NOLOGIN group role" for r, bad in roles.items() if bad]
    cur = await conn.execute(
        "SELECT m.rolname, g.rolname FROM pg_auth_members a JOIN pg_roles m ON m.oid = a.member "
        "JOIN pg_roles g ON g.oid = a.roleid WHERE g.rolname = ANY(%s) AND m.rolcanlogin AND NOT EXISTS "
        "(SELECT FROM catalog.credential c WHERE c.kind = 'postgres' AND c.key_id = m.rolname "
        "AND c.revoked_at IS NULL) ORDER BY 1, 2", (list(ROLE_CLASSES),))
    problems += [f"login {m} holds {g} without a live credential from this catalog" for m, g in await cur.fetchall()]
    cur = await conn.execute(
        "SELECT r.rolcanlogin AND NOT r.rolsuper AND r.rolinherit AND NOT r.rolcreaterole AND NOT r.rolcreatedb "
        "AND NOT r.rolreplication AND NOT r.rolbypassrls, "
        "EXISTS (SELECT FROM pg_auth_members a JOIN pg_roles g ON g.oid = a.roleid "
        "        WHERE a.member = r.oid AND g.rolname = 'owner'), "
        "EXISTS (SELECT FROM pg_auth_members a JOIN pg_roles g ON g.oid = a.roleid "
        "        WHERE a.member = r.oid AND g.rolname = ANY(%s)) "
        "FROM pg_roles r WHERE r.rolname = %s", (list(ROLE_CLASSES), HUMAN_ROLE))
    human = await cur.fetchone()
    if human is None:
        problems.append(f"the human's login {HUMAN_ROLE} is missing")
    elif not (human[0] and human[1]) or human[2]:
        problems.append(f"the human's login {HUMAN_ROLE} must be a LOGIN, INHERIT member of owner and of no "
                        "class, with no superuser, createrole, createdb, replication or bypassrls attribute")
    cur = await conn.execute(
        "SELECT r.rolname FROM pg_auth_members a JOIN pg_roles r ON r.oid = a.member JOIN pg_roles g ON g.oid = a.roleid "
        "WHERE g.rolname = 'owner' AND r.rolcanlogin AND r.rolname <> %s ORDER BY 1", (HUMAN_ROLE,))
    problems += [f"login {m} is in owner; the human acts as {HUMAN_ROLE} only" for (m,) in await cur.fetchall()]
    return problems


async def set_human_password(conn: psycopg.AsyncConnection, password: str) -> None:
    """Set the human's login password (a SCRAM verifier hashed here, never the password, reaches the
    server). ``conn``: a superuser connection, the human's own act through the CLI."""
    if not password:
        raise CatalogError("give a password")
    verifier = conn.pgconn.encrypt_password(password.encode(), HUMAN_ROLE.encode(), b"scram-sha-256").decode()
    await conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(HUMAN_ROLE), sql.Literal(verifier)))


# ---------------------------------------------------------------- credentials (the key adapter)


async def issue_role(conn: psycopg.AsyncConnection, *, name: str, role_class: str, run: str,
                     password: str, valid_until: datetime) -> None:
    """Give agent ``name`` a login role in ``role_class`` for ``run``, valid until ``valid_until``.

    ``conn`` is a superuser connection to the catalog's database. Agents hold ``reader`` or
    ``producer``; ``reconciler`` is the runtime's own login. A role this catalog issued before (an
    earlier run) is re-enabled with the new password, class and expiry, and its settings reset; a
    role it never issued is refused, so no human or system role is taken over. Records a
    ``postgres`` credential (revoking the role's earlier one, if still live).
    """
    if role_class not in ROLE_CLASSES:
        raise CatalogError(f"role class {role_class!r} is not one of {', '.join(ROLE_CLASSES)}")
    if not _ROLE_NAME.match(name) or name in CATALOG_ROLES or name.startswith("pg_"):
        raise CatalogError(f"agent role name {name!r} is lower-case letters, digits and _, "
                           f"and none of {', '.join(CATALOG_ROLES)}")
    if valid_until.tzinfo is None:
        raise CatalogError("valid_until carries a time zone")
    role = sql.Identifier(name)
    # hashed by libpq here, so the password never reaches the server (or its statement log) in clear
    secret = conn.pgconn.encrypt_password(password.encode(), name.encode(), b"scram-sha-256").decode()
    attrs = sql.SQL("LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT "
                    "PASSWORD {} VALID UNTIL {}").format(sql.Literal(secret), sql.Literal(valid_until.isoformat()))
    async with conn.transaction():
        cur = await conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,))
        exists = await cur.fetchone() is not None
        if exists and not await _issued(conn, name):
            raise CatalogError(f"role {name!r} exists and was not issued by this catalog; choose another name")
        if exists:
            await conn.execute(sql.SQL("ALTER ROLE {} ").format(role) + attrs)
            await conn.execute(sql.SQL("ALTER ROLE {} RESET ALL").format(role))
            for other in ROLE_CLASSES:  # an earlier run's class; revoking a non-member only warns
                if other != role_class:
                    await conn.execute(sql.SQL("REVOKE {} FROM {}").format(sql.Identifier(other), role))
        else:
            await conn.execute(sql.SQL("CREATE ROLE {} ").format(role) + attrs)
        await conn.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(role_class), role))
        await _revoke(conn, "postgres", name)
        await _record(conn, "postgres", name, name, run)


async def end_role(conn: psycopg.AsyncConnection, *, name: str) -> None:
    """End agent ``name``'s login: NOLOGIN and its credential revoked (committed first, so no new
    session can open), then its open sessions terminated; a session left open raises.

    ``conn`` is a superuser connection in autocommit mode.
    """
    if not conn.autocommit:
        raise CatalogError("end_role needs an autocommit connection, so NOLOGIN commits before the sessions end")
    async with conn.transaction():
        if not await _issued(conn, name):
            raise CatalogError(f"role {name!r} was not issued by this catalog")
        await conn.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(name)))
        await _revoke(conn, "postgres", name)
    await conn.execute("SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE usename = %s", (name,))
    cur = await conn.execute("SELECT count(*) FROM pg_stat_activity WHERE usename = %s", (name,))
    if left := (await cur.fetchone())[0]:
        raise CatalogError(f"role {name!r} is NOLOGIN but {left} of its sessions did not end")


async def record_credential(conn: psycopg.AsyncConnection, *, key_id: str, agent: str, run: str) -> None:
    """Record that ``agent`` holds S3 access key ``key_id`` for ``run`` (one live row per key)."""
    async with conn.transaction():
        await _record(conn, "s3", key_id, agent, run)


async def revoke_credential(conn: psycopg.AsyncConnection, *, key_id: str) -> None:
    """Mark S3 access key ``key_id`` revoked; a key with no live row is refused."""
    async with conn.transaction():
        if not await _revoke(conn, "s3", key_id):
            raise CatalogError(f"no live s3 credential {key_id!r}")


async def _issued(conn: psycopg.AsyncConnection, name: str) -> bool:
    cur = await conn.execute("SELECT 1 FROM catalog.credential WHERE kind = 'postgres' AND key_id = %s", (name,))
    return await cur.fetchone() is not None


async def _record(conn: psycopg.AsyncConnection, kind: str, key_id: str, agent: str, run: str) -> None:
    await conn.execute("INSERT INTO catalog.credential (kind, key_id, agent, run) VALUES (%s, %s, %s, %s)",
                       (kind, key_id, agent, run))
    await conn.execute("INSERT INTO catalog.event (action, detail) VALUES ('credential.issue', %s)",
                       (Jsonb({"kind": kind, "key_id": key_id, "agent": agent, "run": run}),))


async def _revoke(conn: psycopg.AsyncConnection, kind: str, key_id: str) -> bool:
    cur = await conn.execute("UPDATE catalog.credential SET revoked_at = now() "
                             "WHERE kind = %s AND key_id = %s AND revoked_at IS NULL", (kind, key_id))
    if cur.rowcount:
        await conn.execute("INSERT INTO catalog.event (action, detail) VALUES ('credential.revoke', %s)",
                           (Jsonb({"kind": kind, "key_id": key_id}),))
    return bool(cur.rowcount)


# ---------------------------------------------------------------- the reconciler's calls


async def verify(conn: psycopg.AsyncConnection, recipe_hash: str, outcome: str = "verified",
                 reason: str | None = None) -> dict[str, Any]:
    """``catalog.verify``: the verdict on a committed product (verified, failed, nondeterministic)."""
    return await _call(conn, "SELECT catalog.verify(%s, %s, %s)", (recipe_hash, outcome, reason))


async def adopt_orphan(conn: psycopg.AsyncConnection, recipe_hash: str, objects: list[dict[str, Any]], *,
                       toolkit_commit: str, env_fingerprint: str, producer: str, reason: str,
                       generation: int) -> dict[str, Any]:
    """``catalog.adopt_orphan``: commit objects a producer stored but never committed, refused unless
    the claim is still at ``generation`` (the production that stored them)."""
    return await _call(conn, "SELECT catalog.adopt_orphan(%s, %s, %s, %s, %s, %s, %s)",
                       (recipe_hash, Jsonb(objects), toolkit_commit, env_fingerprint, producer, reason, generation))


async def move_current(conn: psycopg.AsyncConnection, bucket: str, kind: str, subject: str, recipe_hash: str,
                       expected_seq: int, reason: str) -> dict[str, Any]:
    """``catalog.move_current``: point ``(bucket, kind, subject)`` at a verified product of that bucket;
    ``{"status": "moved" | "mismatch", "current": <pointer row> | None}``."""
    return await _call(conn, "SELECT catalog.move_current(%s, %s, %s, %s, %s, %s)",
                       (bucket, kind, subject, recipe_hash, expected_seq, reason))


async def stamp_flags(conn: psycopg.AsyncConnection, recipe_hash: str, flags: list[str], receipt: str,
                      generation: int) -> int:
    """``catalog.stamp_flags``: the flags of call receipt ``receipt`` on production ``generation`` of a
    product it claimed or committed; how many were new for (product, generation, receipt)."""
    return await _call(conn, "SELECT catalog.stamp_flags(%s, %s, %s, %s)",
                       (recipe_hash, list(flags), receipt, generation))


async def product_flags(conn: psycopg.AsyncConnection, recipe_hash: str) -> list[dict[str, Any]]:
    """Every row of product ``recipe_hash``'s flag history (stamps and clears), first to last."""
    return await _rows(conn, "SELECT * FROM catalog.product_flag WHERE recipe_hash = %s ORDER BY id", (recipe_hash,))


async def live_flags(conn: psycopg.AsyncConnection, recipe_hash: str, generation: int) -> set[str]:
    """The flags that count on production ``generation`` of product ``recipe_hash``: those stamped for it
    and not cleared since (``catalog.live_flag``)."""
    rows = await _rows(conn, "SELECT flag FROM catalog.live_flag WHERE recipe_hash = %s AND generation = %s",
                       (recipe_hash, generation))
    return {row["flag"] for row in rows}


async def clear_flag(conn: psycopg.AsyncConnection, recipe_hash: str, flag: str, reason: str) -> dict[str, Any]:
    """``catalog.clear_flag``: the human clears a live flag, with the reason (the owner's only);
    ``{"flag", "receipts"}``: the receipts whose stamps the clear covers."""
    return await _call(conn, "SELECT catalog.clear_flag(%s, %s, %s)", (recipe_hash, flag, reason))


async def retire(conn: psycopg.AsyncConnection, recipe_hash: str, reason: str, replacement: str | None,
                 expected_seq: int | None, unit: dict[str, str] | None = None) -> dict[str, Any]:
    """``catalog.retire``: retire a product, as the human's own login (``unit`` None) or as the runtime's
    reconciler login acting for ``unit`` (``{"run", "instance"}``); its object rows move into
    ``retired_object``. When it is current, its pointer moves to ``replacement`` (compared-and-swapped on
    ``expected_seq``). ``{"status": "retired" | "mismatch", ..., "by": unit}``."""
    return await _call(conn, "SELECT catalog.retire(%s, %s, %s, %s, %s)",
                       (recipe_hash, reason, replacement, expected_seq, None if unit is None else Jsonb(unit)))


async def retire_done(conn: psycopg.AsyncConnection, recipe_hash: str, deleted: list[dict[str, Any]],
                      absent: list[dict[str, Any]], unit: dict[str, str] | None = None) -> dict[str, Any]:
    """``catalog.retire_done``: records that a retired product's versions are deleted (``deleted``) or
    were already gone (``absent``); the caller is the kind its latest retire names (``unit`` None: the
    human's own login; else the runtime's reconciler login for that unit)."""
    return await _call(conn, "SELECT catalog.retire_done(%s, %s, %s, %s)",
                       (recipe_hash, Jsonb(deleted), Jsonb(absent), None if unit is None else Jsonb(unit)))


async def retirement(conn: psycopg.AsyncConnection, recipe_hash: str) -> dict[str, Any] | None:
    """How product ``recipe_hash`` was last retired: ``{at, by, unit, reason, objects, deleted_at}`` (``by``
    the login that acted, ``unit`` the unit it acted for or None for the human, ``deleted_at`` None until
    the deletion of its bytes after that retire is recorded), or None when it is not retired."""
    rows = await _rows(conn, """
        SELECT r.at, r.actor AS by, nullif(r.detail->'by', 'null'::jsonb) AS unit, r.detail->>'reason' AS reason,
               r.detail->'objects' AS objects,
               (SELECT d.at FROM catalog.event d WHERE d.action = 'retire.deleted' AND d.recipe_hash = r.recipe_hash
                 AND d.id > r.id ORDER BY d.id LIMIT 1) AS deleted_at
        FROM catalog.event r JOIN catalog.product p ON p.recipe_hash = r.recipe_hash AND p.state = 'retired'
        WHERE r.action = 'retire' AND r.recipe_hash = %s ORDER BY r.id DESC LIMIT 1""", (recipe_hash,))
    return rows[0] if rows else None


async def retired_objects(conn: psycopg.AsyncConnection, recipe_hash: str) -> list[dict[str, Any]]:
    """The ``retired_object`` rows product ``recipe_hash``'s latest retire moved, in the order recorded."""
    return await _rows(conn, """
        SELECT * FROM catalog.retired_object WHERE recipe_hash = %s AND retire_event =
          (SELECT max(e.id) FROM catalog.event e WHERE e.action = 'retire' AND e.recipe_hash = %s) ORDER BY id""",
                       (recipe_hash, recipe_hash))


#: The event actions that start a production of a recipe (a new claim, a retry after a fail, a takeover,
#: its owner restarting after expiry, a recipe a unit retired made again); a renew continues one
#: (``catalog.claim``).
PRODUCTION_ACTIONS = ("claim", "claim.retry", "claim.takeover", "claim.restart", "claim.reproduce")


def claim_seq_sql(alias: str = "p") -> str:
    """SQL for product ``alias``'s **recency**: the event id of its latest production-starting claim
    (:data:`PRODUCTION_ACTIONS`). Event ids come from one identity sequence, so they order claims as
    they happened whatever the wall clock did (it can step backwards under load); ``claimed_at`` stays
    a readable record only. Every "newest" in the catalog's readers compares this."""
    actions = ", ".join(f"'{a}'" for a in PRODUCTION_ACTIONS)
    return (f"(SELECT coalesce(max(e.id), 0) FROM catalog.event e WHERE e.recipe_hash = {alias}.recipe_hash "
            f"AND e.action IN ({actions}))")


async def move_seq(conn: psycopg.AsyncConnection, pointer: dict[str, Any]) -> int:
    """A pointer row's **recency**: the id of the ``move_current`` event that set it (every move logs one
    naming bucket, kind, subject and seq: ``move_current``, a demotion, a retirement). Comparable with
    :func:`claim_seq_sql` (one event sequence). Raises :class:`CatalogError` naming the pointer when no
    such event is found (main's ruling: never a silent 0, which would drop a human override)."""
    cur = await conn.execute(
        "SELECT max(e.id) FROM catalog.event e WHERE e.action = 'move_current' "
        "AND e.recipe_hash IS NOT DISTINCT FROM %s AND e.detail->>'bucket' = %s AND e.detail->>'kind' = %s "
        "AND e.detail->>'subject' = %s AND e.detail->'seq' = to_jsonb(%s::bigint)",
        (pointer["recipe_hash"], pointer["bucket"], pointer["kind"], pointer["subject"], pointer["seq"]))
    found = (await cur.fetchone())[0]
    if found is None:
        raise CatalogError(f"no move_current event records the pointer of ({pointer['bucket']}, {pointer['kind']}, "
                           f"{pointer['subject']}) at seq {pointer['seq']} (onto {pointer['recipe_hash']}); its "
                           "recency is unknown, so nothing is promoted past it")
    return found


async def claim_seq(conn: psycopg.AsyncConnection, recipe_hash: str) -> int:
    """Product ``recipe_hash``'s recency (:func:`claim_seq_sql`)."""
    cur = await conn.execute(f"SELECT {claim_seq_sql('p')} FROM catalog.product p WHERE p.recipe_hash = %s",
                             (recipe_hash,))
    row = await cur.fetchone()
    return row[0] if row else 0


async def _call(conn: psycopg.AsyncConnection, query: str, params: tuple) -> dict[str, Any]:
    async with conn.transaction():
        cur = await conn.execute(query, params)
        return (await cur.fetchone())[0]


# ---------------------------------------------------------------- reads


async def product(conn: psycopg.AsyncConnection, recipe_hash: str) -> dict[str, Any] | None:
    """The product row named ``recipe_hash``, or None."""
    rows = await _rows(conn, "SELECT * FROM catalog.product WHERE recipe_hash = %s", (recipe_hash,))
    return rows[0] if rows else None


async def objects(conn: psycopg.AsyncConnection, recipe_hash: str) -> list[dict[str, Any]]:
    """The objects a product wrote, in the order recorded."""
    return await _rows(conn, "SELECT * FROM catalog.object WHERE recipe_hash = %s ORDER BY id", (recipe_hash,))


async def current(conn: psycopg.AsyncConnection, bucket: str, kind: str, subject: str) -> dict[str, Any] | None:
    """The pointer row for ``(bucket, kind, subject)`` (its ``seq`` is the next move's ``expected_seq``;
    its ``recipe_hash`` is None after every product it pointed at was demoted), or None."""
    rows = await _rows(conn, "SELECT * FROM catalog.current WHERE bucket = %s AND kind = %s AND subject = %s",
                       (bucket, kind, subject))
    return rows[0] if rows else None


async def current_history(conn: psycopg.AsyncConnection, bucket: str, kind: str, subject: str) -> list[dict[str, Any]]:
    """Every move of ``(bucket, kind, subject)``'s pointer, first to last."""
    return await _rows(conn, "SELECT * FROM catalog.current_history WHERE bucket = %s AND kind = %s AND subject = %s "
                             "ORDER BY seq", (bucket, kind, subject))


async def _rows(conn: psycopg.AsyncConnection, query: str, params: tuple) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)
        return await cur.fetchall()

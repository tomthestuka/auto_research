"""Retiring a store product: the one core the human's command (``python -m auto_research.store retire``)
and a unit's retire (the runtime's reconciler login acting for ``{run, instance}``) share, and what a
unit reads before it retires (free space, which products are in use or cannot be made again).

A retire is three steps (:func:`retire_product`): ``catalog.retire`` records it (state ``retired``, its
object rows moved into ``catalog.retired_object``, its "current" pointer moved by the reconciler's rule),
the admin key deletes every version of it, and ``catalog.retire_done`` records the deletion. A retire
cut short (a delete the store refused, a crash) is completed by running it again; a unit's, by the next
run's launch (:func:`complete_unit_retires`, ``graph.runtime.start_run_stores``).
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC
from typing import Any

from psycopg import errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from auto_research.store import catalog, reconcile
from auto_research.store.config import LocalStore

#: Attempts at moving a retiring product's pointer before the pointer is called contended.
RETIRE_ATTEMPTS = 3
#: The provenance the human's ingest stamps (``store.ingest``): no tool makes such a product again.
HUMAN_INGEST = "human-ingest"


class RetireRefused(Exception):
    """A retire refused before anything changed: ``rule`` (``unknown``, ``claimed``, ``retired``,
    ``ingested``, ``nondeterministic``, ``contended``) and the text, which names the fact."""

    def __init__(self, rule: str, text: str) -> None:
        super().__init__(text)
        self.rule = rule


@dataclass
class Retired:
    """What :func:`retire_product` did. ``size``: the bytes the retire's versions held (their rows);
    ``pointer``: the pointer move (``catalog.retire``'s answer) or None; ``deleted``, ``absent``: the
    versions deleted and those already gone; ``left``: what could not be done (then the deletion stays
    unrecorded); ``completed``: an earlier retire's deletion was completed; ``unit``: the unit the retire
    was for, None for the human."""

    recipe_hash: str
    store: str
    bucket: str | None
    kind: str
    subject: str
    size: int
    reason: str
    previous_state: str | None
    pointer: dict[str, Any] | None
    deleted: list[dict[str, str]]
    absent: list[dict[str, str]]
    left: list[str]
    completed: bool
    unit: dict[str, str] | None


def _who(unit: Mapping[str, str] | None) -> str:
    return "the human" if unit is None else f"{unit['instance']} of run {unit['run']}"


async def retire_product(store: Any, recipe: str, reason: str, *, conn: Any,
                         unit: dict[str, str] | None = None) -> Retired:
    """Retire product ``recipe`` of ``store`` on ``conn`` (an autocommit connection: the human's own login
    when ``unit`` is None, else the runtime's reconciler login acting for ``unit``). The catalog records it
    with the pointer's replacement by the reconciler's rule (:func:`_retire_in_catalog`), every version of
    it is deleted with the admin key (:func:`_delete_retired`), then the deletion is recorded unless
    something is ``left``. A product already retired whose deletion is unrecorded is completed
    (``completed``, ``reason`` ignored); one whose deletion is recorded, or retired by the other kind of
    caller, raises :class:`RetireRefused` (``retired``), as do an unknown product (``unknown``), a live claim
    (``claimed``) and, for a unit, a product the human ingested (``ingested``) or the reconciler found
    nondeterministic (``nondeterministic``), also when the catalog's retire refuses it on a race (review F4).
    A store that does not answer the deletion's listing or a delete raises ``records.StoreUnreachable`` (a
    run incident; the retire stays recorded, its deletion unrecorded for a rerun)."""
    found = await reconcile._products(conn, [recipe])
    if not found:
        raise RetireRefused("unknown", f"store {store.name}: retire refused: no product {recipe}")
    product = found[0]
    if product["state"] == "retired":
        done = await catalog.retirement(conn, recipe)
        recorded = done["unit"] if done is not None else None
        when = done["at"].astimezone(UTC).date().isoformat() if done else "an unrecorded date"
        head = (f"store {store.name}: product {recipe[:12]} is already retired: retired by {_who(recorded)} on "
                f"{when} ({product['reason']})")
        if done is not None and done["deleted_at"] is not None:
            raise RetireRefused("retired", f"{head} and its bytes are deleted; nothing is left to do")
        if (recorded is None) != (unit is None):
            finisher = ("the human's python -m auto_research.store retire" if recorded is None
                        else "the next run's launch")
            raise RetireRefused("retired", f"{head}; {finisher} completes the deletion of its bytes")
        answer = {"previous_state": None, "pointer": None}
        reason, unit, completed = product["reason"], recorded, True
    else:
        if product["state"] == "claimed" and product["expired"] is False:
            raise RetireRefused("claimed", f"store {store.name}: retire refused: product {recipe} is being made "
                                           f"(claimed by {product['owner']} until {product['lease_until']}); retire "
                                           "it once it is committed, failed or its claim has expired")
        _unit_rules(store, product, unit)
        answer = await _retire_in_catalog(conn, store, product, reason, unit)
        completed = False
    moved = await catalog.retired_objects(conn, recipe)
    deleted, absent, left = await asyncio.to_thread(_delete_retired, store, recipe, moved,
                                                    await _recorded_rows(conn, store.name, recipe))
    if not left:
        await catalog.retire_done(conn, recipe, deleted, absent, unit=unit)
    return Retired(recipe_hash=recipe, store=store.name, bucket=product["bucket"], kind=product["kind"],
                   subject=product["subject"], size=sum(o["size"] for o in moved), reason=reason,
                   previous_state=answer["previous_state"], pointer=answer["pointer"], deleted=deleted,
                   absent=absent, left=left, completed=completed, unit=unit)


def _unit_rules(store: Any, product: dict, unit: dict[str, str] | None) -> None:
    """A unit's retire of a product the human ingested, or the reconciler found nondeterministic (review
    F3), refused: no tool makes the first again, and the human decides the second."""
    recipe = product["recipe_hash"]
    if unit is not None and product["toolkit_commit"] == HUMAN_INGEST:
        raise RetireRefused("ingested", f"store {store.name}: retire refused: product {recipe[:12]} was ingested "
                                        "by the human, so no tool makes it again; the human retires it")
    if unit is not None and product["state"] == "nondeterministic":
        raise RetireRefused("nondeterministic", f"store {store.name}: retire refused: the reconciler found product "
                                                f"{recipe[:12]} nondeterministic; the human decides what becomes of it")


async def _refusal_now(conn: Any, store: Any, recipe: str, unit: dict[str, str] | None,
                       exc: Exception) -> RetireRefused:
    """The rule a refusal of ``catalog.retire`` raced into (review F4: another retire, or a claim taken,
    between this retire's read and the catalog's), read from the product as it stands now; ``exc`` itself,
    re-raised, when the product's state names none (a fault of ours)."""
    found = await reconcile._products(conn, [recipe])
    product = found[0] if found else None
    if product is None:
        return RetireRefused("unknown", f"store {store.name}: retire refused: no product {recipe}")
    if product["state"] == "retired":
        return RetireRefused("retired", f"store {store.name}: retire refused: product {recipe[:12]} is already "
                                        f"retired, retired meanwhile ({product['reason']})")
    if product["state"] == "claimed" and product["expired"] is False:
        return RetireRefused("claimed", f"store {store.name}: retire refused: product {recipe} is being made "
                                        f"(claimed by {product['owner']} until {product['lease_until']}); retire it "
                                        "once it is committed, failed or its claim has expired")
    try:
        _unit_rules(store, product, unit)
    except RetireRefused as refused:
        return refused
    raise exc


async def _retire_in_catalog(conn: Any, store: Any, product: dict, reason: str,
                             unit: dict[str, str] | None) -> dict[str, Any]:
    """``catalog.retire`` with the pointer's replacement chosen by the reconciler's own rule (the newest
    qualifying other product of its (bucket, kind, subject), ``reconcile._newest_qualifying``), retried
    when the pointer moves meanwhile; the catalog's answer."""
    recipe = product["recipe_hash"]
    group = (product["bucket"], product["kind"], product["subject"])
    for _ in range(RETIRE_ATTEMPTS):
        pointer = await catalog.current(conn, *group) if product["bucket"] is not None else None
        replacement = None
        if pointer is not None and pointer["recipe_hash"] == recipe:
            best = await reconcile._newest_qualifying(conn, group, reconcile._Qualifier(conn, store), None,
                                                      exclude=recipe)
            replacement = best["recipe_hash"] if best else None
        try:
            done = await catalog.retire(conn, recipe, reason, replacement, pointer["seq"] if pointer else None,
                                        unit=unit)
        except errors.InvalidParameterValue as exc:
            if replacement is None or "unflagged other product" not in str(exc):
                raise await _refusal_now(conn, store, recipe, unit, exc) from None
            continue  # the replacement was demoted or flagged since it was chosen: decide again
        if done["status"] == "retired":
            return done
    raise RetireRefused("contended", f"store {store.name}: the pointer of ({', '.join(group)}) or its replacement "
                                     f"changed under each of {RETIRE_ATTEMPTS} attempts; run retire again")


async def _recorded_rows(conn: Any, store_name: str, recipe: str) -> list[dict[str, Any]]:
    """Every version of ``store_name`` a row records (``object``, and ``retired_object`` but this recipe's):
    what a retire's search by metadata passes over."""
    return await catalog._rows(conn, "SELECT bucket, key, version_id FROM catalog.object WHERE store = %s "
                                     "UNION ALL SELECT bucket, key, version_id FROM catalog.retired_object "
                                     "WHERE store = %s AND recipe_hash <> %s", (store_name, store_name, recipe))


#: What a retire the store stopped answering leaves (``records.StoreUnreachable``'s text).
_UNFINISHED = ("the retire stands, its deletion unrecorded until the retire is completed (a unit's at the next "
               "launch, the human's by running retire again)")


def _delete_retired(store: Any, recipe: str, objects: list[dict],
                    rows: list[dict]) -> tuple[list[dict], list[dict], list[str]]:
    """Delete, with the admin key, every version of retired product ``recipe`` the store still holds:
    each version its retire moved (``objects``), and each version no row records (``rows``), in any
    bucket the store declares, whose ``recipe-hash`` metadata names it (an abandoned production's, an
    earlier retire's left over, also of a product that recorded none). ``(deleted, absent, left)``: the
    versions deleted, the recorded ones already gone (a deletion cut short earlier), and what could not be
    done: an unrecorded version whose metadata could not be read (it may be this product's) or a delete
    the store refused, each named. A store that does not answer the listing or a delete
    (``records.unanswered``) raises ``records.StoreUnreachable`` (review F4)."""
    from auto_research.store.records import StoreUnreachable, unanswered

    s3 = store.admin_client("s3")
    try:
        listed = reconcile._list_versions(s3, store.buckets)
    except Exception as exc:
        if unanswered(exc):
            raise StoreUnreachable(f"store {store.name} did not answer the listing of its versions for the "
                                   f"retire of {recipe[:12]}; {_UNFINISHED}") from exc
        raise
    recorded = {(r["bucket"], r["key"], r["version_id"]) for r in rows}
    mine = [(o["bucket"], o["key"], o["version_id"]) for o in objects]
    left: list[str] = []
    for where in sorted(set(listed) - recorded - set(mine)):
        try:
            meta = reconcile._head(s3, *where).get("Metadata") or {}
        except Exception as exc:  # noqa: BLE001 - one unreadable version is named, the rest goes on
            left.append(f"{reconcile._name(where)}: its metadata could not be read ({exc})")
            continue
        if meta.get(reconcile.META_RECIPE_HASH) == recipe:
            mine.append(where)
    deleted, absent = [], []
    for bucket, key, version in mine:
        if (bucket, key, version) not in listed:
            absent.append({"bucket": bucket, "key": key, "version_id": version})
            continue
        try:
            s3.delete_object(Bucket=bucket, Key=key, VersionId=version)
        except Exception as exc:  # noqa: BLE001 - named; the deletion stays unrecorded for a rerun
            if unanswered(exc):
                raise StoreUnreachable(f"store {store.name} did not answer the delete of "
                                       f"{reconcile._name((bucket, key, version))} for the retire of {recipe[:12]}; "
                                       f"{_UNFINISHED}") from exc
            left.append(f"{reconcile._name((bucket, key, version))}: the store refused its delete ({exc})")
            continue
        deleted.append({"bucket": bucket, "key": key, "version_id": version})
    return deleted, absent, left


async def complete_unit_retires(store: Any, *, conn: Any) -> list[Retired]:
    """Complete every retire a unit made in ``store`` whose deletion is unrecorded (a retire cut short),
    on ``conn``, the runtime's reconciler login: the deletion, then ``retire_done`` for that unit."""
    rows = await catalog._rows(conn, """
        SELECT p.recipe_hash, r.unit FROM catalog.product p
         CROSS JOIN LATERAL (SELECT e.id, nullif(e.detail->'by', 'null'::jsonb) AS unit FROM catalog.event e
                              WHERE e.action = 'retire' AND e.recipe_hash = p.recipe_hash ORDER BY e.id DESC LIMIT 1) r
         WHERE p.state = 'retired' AND r.unit IS NOT NULL AND NOT EXISTS (
               SELECT FROM catalog.event d WHERE d.action = 'retire.deleted' AND d.recipe_hash = p.recipe_hash
                AND d.id > r.id)
         ORDER BY r.id""", ())
    return [await retire_product(store, row["recipe_hash"], "", conn=conn, unit=row["unit"]) for row in rows]


# ---------------------------------------------------------------- what a unit reads before it retires


@dataclass(frozen=True)
class RetireSettings:
    """``store_min_free_gib``: the free space under which a storing call is refused; ``store_space_lines``:
    the products ``store_space`` lists before folding the rest into a count."""

    min_free_gib: float = 10.0
    space_lines: int = 50


def retire_settings() -> RetireSettings:
    """The :class:`RetireSettings` of ``orchestration.yaml``, read at each call; a missing, malformed or
    non-positive value takes its default."""
    from auto_research.config_paths import load_yaml, orchestration_yaml

    try:
        with orchestration_yaml().open("r", encoding="utf-8") as stream:
            config = load_yaml(stream) or {}
    except FileNotFoundError:
        config = {}
    defaults = RetireSettings()
    values = {}
    for field, key in (("min_free_gib", "store_min_free_gib"), ("space_lines", "store_space_lines")):
        fallback, raw = getattr(defaults, field), config.get(key)
        try:
            value = fallback if raw is None or isinstance(raw, bool) else type(fallback)(raw)
        except (TypeError, ValueError):
            value = fallback
        values[field] = value if value > 0 else fallback
    return RetireSettings(**values)


def free_space(store: Any) -> tuple[int, int] | None:
    """``(free, total)`` bytes of the disk holding a local store's ``root`` (``shutil.disk_usage``, the
    kernel's statvfs: the space an unprivileged writer may use); None for a remote store."""
    if not isinstance(store, LocalStore):
        return None
    usage = shutil.disk_usage(store.root)
    return usage.free, usage.total


def space_refusal(store: Any, retirers: Sequence[str], *, own: bool = False) -> str | None:
    """Why a call that stores into ``store`` is not run: its disk's free space is under
    ``store_min_free_gib``, telling a caller that may retire products itself (``own``) to call
    ``store_space``, else naming the units that may (``retirers``) or, with none, the human's command.
    None for a remote store or enough space."""
    space = free_space(store)
    floor = retire_settings().min_free_gib
    if space is None or space[0] / 2**30 >= floor:
        return None
    head = (f"not run: store {store.name} has {space[0] / 2**30:.1f} GiB free on the disk holding its data, under "
            f"the floor of {floor:.10g} GiB (store_min_free_gib).")
    if own:
        return head + " you may retire products to free space: call store_space, then retire_product."
    if not retirers:
        return head + (" no unit of this run may retire products; the human frees space with python -m "
                       "auto_research.store retire.")
    return head + (f" {', '.join(retirers)} may retire products to free space: "
                   + ("message it." if len(retirers) == 1 else "message one of them."))


#: The versions recorded in a catalog, retired or not (``object`` ∪ ``retired_object``).
_RECORDED = ("(SELECT store, bucket, key, version_id, recipe_hash FROM catalog.object UNION ALL "
             "SELECT store, bucket, key, version_id, recipe_hash FROM catalog.retired_object)")


async def products_in_use(conn: Any, versions: Mapping[tuple[str, str, str, str | None], set[str]]) -> dict[str, set[str]]:
    """Recipe hash → the runs using it: every product recording one of the (store, bucket, key,
    version) ``versions`` (in ``object`` or ``retired_object``; version ``None``: any version of the key), each
    with the runs ``versions`` names, and, recursively, every product named by such a product's recipe inputs."""
    asked = [{"store": s, "bucket": b, "key": k, "version_id": v, "runs": sorted(runs)}
             for (s, b, k, v), runs in versions.items()]
    rows = await catalog._rows(conn, f"""
        WITH RECURSIVE used(recipe_hash, runs) AS (
          SELECT r.recipe_hash, a.v -> 'runs' FROM jsonb_array_elements(%s) a(v)
            JOIN {_RECORDED} r ON r.store = a.v->>'store' AND r.bucket = a.v->>'bucket' AND r.key = a.v->>'key'
             AND (a.v->>'version_id' IS NULL OR r.version_id = a.v->>'version_id')
          UNION
          SELECT r.recipe_hash, u.runs FROM used u JOIN catalog.product p ON p.recipe_hash = u.recipe_hash
            CROSS JOIN LATERAL jsonb_array_elements(coalesce(p.recipe->'inputs', '[]'::jsonb)) i
            JOIN {_RECORDED} r ON r.store = i->>'store' AND r.bucket = i->>'bucket' AND r.key = i->>'key'
             AND r.version_id = i->>'version_id')
        SELECT recipe_hash, runs FROM used""", (Jsonb(asked),))
    found: dict[str, set[str]] = {}
    for row in rows:
        found.setdefault(row["recipe_hash"], set()).update(row["runs"])
    return found


async def products_being_made_from(conn: Any) -> dict[str, set[str]]:
    """Recipe hash → the products being made from it (review F2(a)): for each product under a live claim
    (``state = 'claimed'`` and its lease not expired), its recipe inputs' products and, recursively, theirs
    (:func:`products_in_use` seeded with the claims' input versions), each with the claimed products' hashes."""
    rows = await catalog._rows(conn, "SELECT recipe_hash, recipe FROM catalog.product WHERE state = 'claimed' "
                                     "AND lease_until > clock_timestamp()", ())
    versions: dict[tuple[str, str, str, str], set[str]] = {}
    for row in rows:
        for item in (row["recipe"] or {}).get("inputs", []):
            where = (item.get("store"), item.get("bucket"), item.get("key"), item.get("version_id"))
            if all(isinstance(part, str) for part in where):
                versions.setdefault(where, set()).add(row["recipe_hash"])
    return await products_in_use(conn, versions) if versions else {}


async def reproducible_problem(conn: Any, product: dict, tools: Collection[str]) -> str | None:
    """Why ``product`` (a ``catalog.product`` row) cannot be made again: the human ingested it, the reconciler
    found it nondeterministic (the human decides it, review F3), its tool is no manifest tool of ``tools``
    (the run's declared toolkits), or a recipe input version is no longer in ``catalog.object``; None when
    it can."""
    if product.get("toolkit_commit") == HUMAN_INGEST:
        return "the human ingested it; no tool makes it"
    if product.get("state") == "nondeterministic":
        return "the reconciler found it nondeterministic; the human decides"
    recipe = product.get("recipe") or {}
    if recipe.get("tool") not in tools:
        return f"its tool {recipe.get('tool')} is no tool of this run's toolkits"
    for item in recipe.get("inputs", []):
        held = await catalog._rows(conn, "SELECT 1 FROM catalog.object WHERE store = %s AND bucket = %s AND key = %s "
                                         "AND version_id = %s",
                                   (item["store"], item["bucket"], item["key"], item["version_id"]))
        if not held:
            return (f"its input {item['store']} {item['bucket']}/{item['key']} version {item['version_id']} is "
                    "no longer held")
    return None


#: A run's unit retires, in event order (``run_retirements``, ``retirements``): the ``retire`` events whose
#: ``by`` names the run, with the product's place and the bytes of the versions each retired.
_RUN_RETIREMENTS = """
    SELECT e.detail->'by'->>'instance' AS instance, e.recipe_hash, p.bucket, p.kind, p.subject,
           (SELECT coalesce(sum((o->>'size')::bigint), 0) FROM jsonb_array_elements(e.detail->'objects') o)::bigint
             AS size, e.detail->>'reason' AS reason, e.at
      FROM catalog.event e JOIN catalog.product p USING (recipe_hash)
     WHERE e.action = 'retire' AND e.detail->'by'->>'run' = %s ORDER BY e.id"""


async def run_retirements(conn: Any, run_id: str) -> list[dict[str, Any]]:
    """Every retire a unit of run ``run_id`` made, in event order: ``{instance, recipe_hash, bucket, kind,
    subject, size, reason, at}`` (``size`` the bytes of the versions it retired)."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_RUN_RETIREMENTS, (run_id,))
        return await cur.fetchall()


def retirements(run_id: str) -> list[Any]:
    """Every retire a unit of run ``run_id`` made, in every configured store, as ``schemas.report.Retirement``
    (the report to the human lists them, row RT5), read with the store's admin login through
    ``catalog.connect`` (a statement timeout of 10 s); a catalog that does not answer raises
    ``records.StoreUnreachable`` (a run incident), a refusal it answered is raised as itself."""
    import psycopg

    from auto_research.schemas.report import Retirement
    from auto_research.store.config import stores
    from auto_research.store.records import StoreUnreachable

    found: list[Retirement] = []
    for store in stores():
        with catalog.connect(store.admin_dsn(), autocommit=True, options="-c statement_timeout=10000") as conn:
            try:
                with conn.cursor(row_factory=dict_row) as cur:
                    rows = cur.execute(_RUN_RETIREMENTS, (run_id,)).fetchall()
            except psycopg.OperationalError as exc:
                if conn.broken:  # psycopg's own signal: the server stopped answering
                    raise StoreUnreachable(f"the catalog of store {store.name} did not answer the run's "
                                           "retirements") from exc
                raise
        found += [Retirement(store=store.name, **row) for row in rows]
    return found


def size_text(n: int) -> str:
    """Bytes as one short figure (GiB, MiB, KiB or B), the one size printer of the retire tools and the report."""
    for unit, scale in (("GiB", 1 << 30), ("MiB", 1 << 20), ("KiB", 1 << 10)):
        if n >= scale:
            return f"{n / scale:.1f} {unit}"
    return f"{n} B"


__all__ = ["RETIRE_ATTEMPTS", "RetireRefused", "RetireSettings", "Retired", "complete_unit_retires",
           "free_space", "products_being_made_from", "products_in_use", "reproducible_problem", "retire_product", "retire_settings",
           "retirements", "run_retirements", "size_text", "space_refusal"]

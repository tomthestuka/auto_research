"""The ``retire`` tool set (module retire; user ruling 2026-11-30, main's rulings Q1–Q7): a unit sees a
store's free space and its products' sizes (``store_space``) and retires a product no unfinished run
needs, giving a reason (``retire_product``).

A retire acts through the runtime's own reconciler login on the unit's behalf (Q6): the catalog records
the unit's run and instance (``catalog.retire``'s ``unit``), the bytes are deleted with the store's admin
key (``store.retire.retire_product``), and the ledger records ``store.retire``. Every refusal names its
rule's fact and is recorded (``store.retire.refused``), the product unchanged. Each answer is minted as a
``result`` receipt under the unit's source: a record of where it looked, never evidence.

The rules, in order: ``reach`` (a store outside the unit's reach), ``unknown`` (no product, or an
ambiguous prefix), ``retired``, ``claimed`` (a live claim: being made), ``not_reproducible`` (its tool is
no manifest tool of the run's declared toolkits, a recipe input version is no longer held, Q4, or the
reconciler found it nondeterministic, review F3), ``in_use`` (an unfinished run reads or writes it, or a
product made from it, Q2, Q3; a product under a live claim is being made from it, review F2(a); an
unfinished run's receipts cannot be read, so it may read any product, review F4). A refusal the catalog
raises on a race is answered by its rule too; a store that does not answer is a run incident
(``records.StoreUnreachable``).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any

from auto_research.agents.react import ExtraTool, ToolOutcome

STORE_SPACE_TOOL = "store_space"
RETIRE_PRODUCT_TOOL = "retire_product"

#: The fewest hex characters of a recipe hash ``retire_product`` resolves (``store_space`` shows 12).
_PREFIX = 12
_HEX = frozenset("0123456789abcdef")


def _declared_tools() -> Collection[str]:
    """Every manifest key of every declared toolkit (``store.reconcile._registered_tools``)."""
    from auto_research.store.reconcile import _registered_tools

    return set(_registered_tools())


@dataclass
class RetireContext:
    """What a unit's ``retire`` tools act with: its run and instance (``catalog.retire``'s ``unit``), the
    stores of its reach (``reach.stores``, the run's bound ``store.config`` entries by name), the runtime's
    reconciler login to a store by name (``units.wiring.run_reconciler``; ``None``: none issued), the run's
    monitor (the ledger lines), and the manifest tools of the run's declared toolkits (default: read at
    each call, as the reconciler reads them)."""

    run_id: str
    instance: str
    stores: Mapping[str, Any]
    reconciler: Callable[[str], Any | None]
    monitor: Any = None
    tools: Callable[[], Collection[str]] = _declared_tools


# ── which runs are unfinished, and what they read ─────────────────────────────────────────────


def unfinished_runs() -> list[str]:
    """Every run under the runtime dir that is unfinished (main's ruling Q2): running (its run lock held),
    or started (``run.start``), not ended ``finished``, and resumable by this runtime
    (``graph.router.resume_refusal`` ``None``: its ledger format current)."""
    from auto_research import run_access
    from auto_research.graph.router import recorded_launch, resume_refusal

    out: list[str] = []
    for summary in run_access.runs():
        if summary.state == "running":
            out.append(summary.id)
        elif summary.state not in ("finished", "absent"):
            rows, _end = run_access.rows_from(summary.id, 0)
            if recorded_launch(rows) is not None and resume_refusal(rows, summary.id) is None:
                out.append(summary.id)
    return out


def _records(value: Any) -> list[Mapping[str, Any]]:
    """Every store record a call's arguments name (``{store, bucket, key[, version_id]}``, at any depth:
    a ``record`` argument is typed, never a reference, CLAUDE.md §7)."""
    if isinstance(value, Mapping):
        if all(isinstance(value.get(part), str) for part in ("store", "bucket", "key")):
            return [value]
        return [r for v in value.values() for r in _records(v)]
    if isinstance(value, list):
        return [r for v in value for r in _records(v)]
    return []


def open_call_records(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The store records named by a run's toolkit calls still in flight on its ledger ``rows`` (main's ruling
    F2(b)): each door ``tool_call`` line (``guard.server``, its arguments as written) with no ``tool_result``
    line of the same unit and call id; a record naming no version names its key."""
    from auto_research.harness.loop import TOOL_CALL_EVENT

    started: dict[tuple[str, str], str] = {}
    answered: set[tuple[str, str]] = set()
    for row in rows:
        event, data = str(row.get("event") or ""), row.get("data") or {}
        if not isinstance(data, Mapping):
            continue
        call = (str(row.get("actor")), str(data.get("tool_call_id")))
        if event.endswith("." + TOOL_CALL_EVENT):
            started[call] = str(data.get("args") or "{}")
        elif event.endswith(".tool_result"):
            answered.add(call)
    found: list[Mapping[str, Any]] = []
    for call, args in started.items():
        if call in answered:
            continue
        try:
            found += _records(json.loads(args))
        except ValueError:  # arguments the door could not write as JSON name no record it can read
            continue
    return found


def versions_in_use(store_name: str,
                    runs: Sequence[str]) -> tuple[dict[tuple[str, str, str, str | None], set[str]], list[str]]:
    """Each (store, bucket, key, version) of store ``store_name`` that a receipt of one of ``runs`` read
    (``inputs[].object``) or wrote (``writes[]``) (main's ruling Q3), or that one of its toolkit calls still
    in flight names (:func:`open_call_records`, ruling F2(b); version ``None``: every version of the key),
    with the runs that did; each run's receipts read-only (``run_access.receipts``). Second: the runs whose
    receipts cannot be read (a damaged record, an unreadable file; review F4), which may read any product."""
    from auto_research import run_access

    found: dict[tuple[str, str, str, str | None], set[str]] = {}
    unreadable: list[str] = []
    for run_id in runs:
        rows, _end = run_access.rows_from(run_id, 0)
        for record in open_call_records(rows):
            if record["store"] == store_name:
                version = record.get("version_id")
                found.setdefault((record["store"], record["bucket"], record["key"],
                                  version if isinstance(version, str) else None), set()).add(run_id)
        try:
            receipts = run_access.receipts(run_id).receipts()
        except (OSError, ValueError):  # a damaged record refuses its replay (``ReceiptStore._load``)
            unreadable.append(run_id)
            continue
        for receipt in receipts:
            objects = [i.object for i in receipt.inputs if i.object is not None] + list(receipt.writes)
            for obj in objects:
                if obj.store == store_name:
                    found.setdefault((obj.store, obj.bucket, obj.key, obj.version_id), set()).add(run_id)
    return found, unreadable


@dataclass(frozen=True)
class InUse:
    """What keeps a store's products: ``runs`` (recipe hash → the unfinished runs that read or write it,
    or a product made from it), ``making`` (recipe hash → the products under a live claim made from it,
    review F2(a)), ``unreadable`` (unfinished runs whose receipts cannot be read: every product counts as
    in use by them, review F4)."""

    runs: Mapping[str, set[str]]
    making: Mapping[str, set[str]]
    unreadable: Sequence[str]

    def facts(self, recipe_hash: str) -> list[str]:
        """Why an unfinished run or a production keeps ``recipe_hash``, one clause each (none: nothing does;
        :attr:`unreadable` keeps every product and is said once, by the caller)."""
        out = []
        if self.runs.get(recipe_hash):
            out.append(f"read by unfinished run {', '.join(sorted(self.runs[recipe_hash]))}")
        if self.making.get(recipe_hash):
            out.append(f"product {', '.join(h[:_PREFIX] for h in sorted(self.making[recipe_hash]))} is being "
                       "made from it")
        return out


def _unreadable_text(runs: Sequence[str]) -> str:
    return (f"run {', '.join(sorted(runs))}'s receipts cannot be read, so every product counts as in use by "
            + ("it" if len(runs) == 1 else "them"))


async def _in_use(conn: Any, store_name: str) -> InUse:
    """What keeps the store's products in use (:class:`InUse`; ``store.retire.products_in_use``,
    ``store.retire.products_being_made_from``)."""
    from auto_research.store.retire import products_being_made_from, products_in_use

    versions, unreadable = await asyncio.to_thread(lambda: versions_in_use(store_name, unfinished_runs()))
    return InUse(runs=await products_in_use(conn, versions), making=await products_being_made_from(conn),
                 unreadable=unreadable)


# ── the catalog's products ────────────────────────────────────────────────────────────────────

_PRODUCTS = """
SELECT p.*, coalesce(p.lease_until > clock_timestamp(), false) AS live_claim,
       coalesce((SELECT sum(o.size) FROM catalog.object o WHERE o.recipe_hash = p.recipe_hash), 0)::bigint AS size,
       EXISTS (SELECT FROM catalog.current c WHERE c.recipe_hash = p.recipe_hash) AS is_current
  FROM catalog.product p
"""


async def _rows(conn: Any, where: str, params: tuple) -> list[dict[str, Any]]:
    from psycopg.rows import dict_row

    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_PRODUCTS + where, params)
        return list(await cur.fetchall())


def _name(row: Mapping[str, Any]) -> str:
    return "/".join(str(part) for part in (row.get("bucket"), row["kind"], row["subject"]) if part)


def _size(n: int) -> str:
    from auto_research.store.retire import size_text

    return size_text(n)


def _being_made(row: Mapping[str, Any]) -> bool:
    return row["state"] == "claimed" and bool(row["live_claim"])


# ── store_space ───────────────────────────────────────────────────────────────────────────────


def _store_field(description: str) -> dict:
    return {"type": "string", "description": description}


def store_space_definition() -> dict:
    return {
        "name": STORE_SPACE_TOOL,
        "description": (
            "Show a store's free disk space and its products, largest first: each product's recipe hash "
            "(first 12 characters), bucket/kind/subject, state and size, and whether you may retire it "
            "or why it stays. Call it when a storing call was refused for space or space runs low."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"store": _store_field("The store's name, as your reach names it.")},
            "required": ["store"],
        },
    }


def _space_line(context: RetireContext, store_name: str) -> str:
    from auto_research.store.retire import free_space, retire_settings

    floor = retire_settings().min_free_gib
    space = free_space(context.stores[store_name])
    if space is None:
        return f"store {store_name}: free space not known (a remote store)"
    free, total = space
    return (f"store {store_name}: {free / (1 << 30):.1f} GiB free of {total / (1 << 30):.1f} GiB on the disk "
            f"holding its data; a storing call is refused under {floor:.10g} GiB (store_min_free_gib)")


async def run_store_space(context: RetireContext, arguments: Mapping[str, Any]) -> ToolOutcome:
    """``store_space``: the free-space line, then the products not retired, largest first, each retirable
    or why it stays, at most ``store_space_lines`` of them, the rest folded into a count."""
    from auto_research.store import catalog
    from auto_research.store.retire import reproducible_problem, retire_settings

    store_name = str(arguments.get("store") or "")
    login = context.reconciler(store_name) if store_name in context.stores else None
    if login is None:
        return ToolOutcome(text=_reach_text(context, store_name), is_error=True)
    lines = [_space_line(context, store_name)]
    tools = context.tools()
    async with await catalog.aconnect(login.dsn(), autocommit=True) as conn:
        rows = await _rows(conn, "WHERE p.state <> 'retired' ORDER BY size DESC, p.recipe_hash", ())
        in_use = await _in_use(conn, store_name)
        if in_use.unreadable:  # named once: it keeps every product
            lines.append(_unreadable_text(in_use.unreadable))
        shown = retire_settings().space_lines
        for row in rows[:shown]:
            if _being_made(row):
                why = "kept: being made"
            elif (problem := await reproducible_problem(conn, row, tools)) is not None:
                why = f"kept: not re-producible ({problem})"
            elif in_use.unreadable:
                why = "kept: an unfinished run's receipts cannot be read (above)"
            elif facts := in_use.facts(row["recipe_hash"]):
                why = "kept: " + "; ".join(facts)
            else:
                why = "retirable"
            current = " current" if row["is_current"] else ""
            lines.append(f"{row['recipe_hash'][:_PREFIX]} {_name(row)} {row['state']} {_size(row['size'])}"
                         f"{current} — {why}")
    folded = rows[shown:]
    if folded:
        lines.append(f"… {len(folded)} more products ({_size(sum(r['size'] for r in folded))})")
    return ToolOutcome(text="\n".join(lines))


# ── retire_product ────────────────────────────────────────────────────────────────────────────


def retire_product_definition() -> dict:
    return {
        "name": RETIRE_PRODUCT_TOOL,
        "description": (
            "Retire a store product to free space: its bytes are deleted, and the tool that made it makes "
            "it again when a later call needs it. Retire products store_space marks retirable, and give "
            "the reason. The report to the human lists every retirement of the run."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "store": _store_field("The store's name, as your reach names it."),
                "recipe": _store_field("The product's recipe hash, whole or its first 12 or more characters "
                                       "as store_space shows them."),
                "reason": _store_field("Why it is retired, one sentence (e.g. to free space for the next "
                                       "download)."),
            },
            "required": ["store", "recipe", "reason"],
        },
    }


class _Refused(Exception):
    def __init__(self, rule: str, text: str, recipe: str) -> None:
        super().__init__(text)
        self.rule, self.text, self.recipe = rule, text, recipe


def _reach_text(context: RetireContext, store_name: str) -> str:
    held = ", ".join(sorted(context.stores)) or "none"
    return f"store {store_name!r} is not one you may retire products in; your stores: {held}"


async def _find(conn: Any, recipe: str) -> dict[str, Any]:
    """The one product ``recipe`` names (a whole hash or a prefix of at least 12 hex characters)."""
    if len(recipe) < _PREFIX or not set(recipe) <= _HEX:
        raise _Refused("unknown", f"no product {recipe!r}: give its recipe hash, or its first {_PREFIX} or more "
                                  "characters as store_space shows them", recipe)
    rows = await _rows(conn, "WHERE p.recipe_hash LIKE %s ORDER BY p.recipe_hash LIMIT 2", (recipe + "%",))
    if not rows:
        raise _Refused("unknown", f"no product {recipe} in this store; store_space lists its products", recipe)
    if len(rows) > 1:
        raise _Refused("unknown", f"{recipe} names more than one product; give more of its recipe hash", recipe)
    return rows[0]


#: ``store.retire.RetireRefused``'s rule → this tool's (a refusal the catalog raised at the retire itself).
_STORE_RULES = {"unknown": "unknown", "claimed": "claimed", "retired": "retired", "ingested": "not_reproducible",
                "nondeterministic": "not_reproducible"}


async def _retire(context: RetireContext, arguments: Mapping[str, Any]) -> Any:
    """Check the rules in order and retire; returns ``store.retire.Retired``, raises :class:`_Refused`."""
    from auto_research.store import catalog
    from auto_research.store.retire import RetireRefused, reproducible_problem, retire_product

    store_name = str(arguments.get("store") or "")
    recipe = str(arguments.get("recipe") or "").strip().lower()
    reason = str(arguments.get("reason") or "").strip()
    login = context.reconciler(store_name) if store_name in context.stores else None
    if login is None:
        raise _Refused("reach", _reach_text(context, store_name), recipe)
    async with await catalog.aconnect(login.dsn(), autocommit=True) as conn:
        row = await _find(conn, recipe)
        full, short = row["recipe_hash"], row["recipe_hash"][:_PREFIX]
        if row["state"] == "retired":
            raise _Refused("retired", f"product {short} ({_name(row)}) is already retired", full)
        if _being_made(row):
            raise _Refused("claimed", f"product {short} ({_name(row)}) is being made (claimed until "
                                      f"{row['lease_until']:%Y-%m-%d %H:%M %Z}); retire another product", full)
        problem = await reproducible_problem(conn, row, context.tools())
        if problem is not None:
            raise _Refused("not_reproducible", f"product {short} ({_name(row)}) cannot be made again "
                                               f"({problem}); it stays", full)
        in_use = await _in_use(conn, store_name)
        needs = in_use.facts(full)
        if in_use.unreadable:
            needs.append(_unreadable_text(in_use.unreadable))
        if needs:
            raise _Refused("in_use", f"product {short} ({_name(row)}) stays, in use: " + "; ".join(needs)
                           + " (a use of a product made from it counts as its use)", full)
        try:
            return await retire_product(context.stores[store_name], full, reason, conn=conn,
                                        unit={"run": context.run_id, "instance": context.instance})
        except RetireRefused as exc:
            raise _Refused(_STORE_RULES.get(exc.rule, exc.rule), str(exc), full) from None


def _pointer_line(done: Any) -> str:
    pointer = done.pointer
    if not pointer:
        return "it was no current product"
    replacement = pointer.get("recipe_hash")
    where = f"{pointer.get('bucket')}/{pointer.get('kind')}/{pointer.get('subject')}"
    return (f"the current product of {where} is now {replacement[:_PREFIX]}" if replacement
            else f"{where} has no current product now")


async def run_retire_product(context: RetireContext, arguments: Mapping[str, Any]) -> ToolOutcome:
    """``retire_product``: the rules in order, then the retire; each outcome on the ledger."""
    store_name = str(arguments.get("store") or "")
    if not str(arguments.get("reason") or "").strip():
        return ToolOutcome(text="give the reason the product is retired", is_error=True)
    try:
        done = await _retire(context, arguments)
    except _Refused as refused:
        await _record(context, "store.retire.refused", f"{context.instance}'s retire refused ({refused.rule})",
                      {"instance": context.instance, "store": store_name, "recipe": refused.recipe,
                       "rule": refused.rule, "detail": refused.text})
        return ToolOutcome(text=refused.text, is_error=True)
    where = f"{done.bucket}/{done.kind}/{done.subject}"
    await _record(context, "store.retire", f"{context.instance} retired {done.recipe_hash[:_PREFIX]} ({where})", {
        "instance": context.instance, "run": context.run_id, "store": store_name, "recipe": done.recipe_hash,
        "bucket": done.bucket, "kind": done.kind, "subject": done.subject, "size": done.size,
        "reason": done.reason, "previous_state": done.previous_state, "pointer": done.pointer,
        "deleted": done.deleted, "absent": done.absent, "left": done.left, "completed": done.completed})
    lines = [f"retired {done.recipe_hash[:_PREFIX]} ({where}, {_size(done.size)}): {done.reason}",
             _pointer_line(done),
             f"deleted {len(done.deleted)} version(s)" + (f", {len(done.absent)} already gone" if done.absent else "")]
    if done.left:
        lines.append(f"{len(done.left)} version(s) not yet deleted; the next launch completes the deletion")
    lines.append("The report to the human lists this retirement; the tool that made it makes it again.")
    return ToolOutcome(text="\n".join(lines))


async def _record(context: RetireContext, event: str, summary: str, data: Mapping[str, Any]) -> None:
    if context.monitor is not None:
        await context.monitor.record("store", event, level=3, summary=summary, actor=context.instance,
                                     data=dict(data))


# ── the tool set ──────────────────────────────────────────────────────────────────────────────


def retire_tools(context: RetireContext, scope: Any) -> list[ExtraTool]:
    """``store_space`` and ``retire_product`` as extra tools of a unit's provider (the ``retire`` set),
    each outcome receipted under ``scope`` (``guard.inputs.Scope``) as the record of where it looked."""
    from auto_research.guard.receipts import Mint, guard_call

    async def space(arguments: Mapping[str, Any]) -> ToolOutcome:
        return await guard_call(STORE_SPACE_TOOL, arguments, scope, partial(run_store_space, context),
                                Mint("result"))

    async def retire(arguments: Mapping[str, Any]) -> ToolOutcome:
        return await guard_call(RETIRE_PRODUCT_TOOL, arguments, scope, partial(run_retire_product, context),
                                Mint("result"))

    return [(store_space_definition(), space), (retire_product_definition(), retire)]


__all__ = [
    "RETIRE_PRODUCT_TOOL",
    "STORE_SPACE_TOOL",
    "InUse",
    "RetireContext",
    "retire_tools",
    "unfinished_runs",
    "versions_in_use",
]

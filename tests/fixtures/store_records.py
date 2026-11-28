"""The data store's records as a unit sees them, standing in for the store's servers (quick tier).

A unit's toolkit calls run inside its view of the store's records (``store.records.StoreRecords``):
the view pins each ``record`` argument, checks a named version exists, and brackets the call, reading
the store's version listing and access log. Those servers (versitygw, Postgres) lie outside the code
under test, so the quick tier puts :class:`StoreRecordsStandIn` where production wires the view
(``Unit.store_records``, ``Scope.records``): its bracket records the versions a tool says it wrote
as written, and as read either what :attr:`StoreRecordsStandIn.read` names (a store whose access
log shows each GET: the local and CI stores) or, by default, each pinned record the call was handed
(a store with no read record: production's ``StoreRecords._record_reads`` records the call's pinned
records as its reads there). The jailed fixture tools of the invariant drivers cannot tell the
stand-in what they read, so the quick tier models the second kind of store. Everything else (the guard, the receipt, the lineage walk,
the report jobs) is production's. The slow tier drives the CI pipeline's real throwaway store
(``store.ci.throwaway``) instead (``tests/test_lineage_ci_store.py``).

:data:`RECORD` is the one pinned record a fixture data tool reads, so a value it returns is evidence
whose chain reaches the store (the lineage job, value boxes row 6).
"""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Iterable, Mapping
from typing import Any

#: The record a fixture data tool reads: one pinned object version in the store ``db``.
RECORD: dict[str, str] = {"store": "db", "bucket": "demo", "key": "rows/s1/product.csv", "version_id": "v1"}
#: The argument a fixture data tool takes it in.
RECORD_ARGUMENT = "src"
#: Its manifest entry (kind ``record``), as a toolkit declares it.
RECORD_SCHEMA: dict[str, Any] = {
    "kind": "record", "type": "object",
    "description": "The stored object the rows were reduced from, as the data catalog names it.",
}


def store_object(record: Mapping[str, str], *, delete: bool = False) -> Any:
    """The ``StoreObject`` the store's records name for ``record`` (its hash stands for the bytes)."""
    from auto_research.schemas.artifacts import StoreObject

    sha = hashlib.sha256(f"{record['bucket']}/{record['key']}@{record['version_id']}".encode()).hexdigest()
    return StoreObject(store=record["store"], bucket=record["bucket"], key=record["key"],
                       version_id=record["version_id"], size=10, sha256=sha, delete_marker=delete)


def store_read(record: Mapping[str, str] = RECORD) -> Any:
    """What a receipt records of a call that read ``record`` pinned (an ``InputFile`` of basis
    ``object``), as the stand-in's bracket records it: for a test that mints a receipt directly."""
    from auto_research.schemas.artifacts import InputFile

    obj = store_object(record)
    return InputFile(object=obj, sha256=obj.sha256, basis="object")


class StoreRecordsStandIn:
    """A unit's view of the stores' records (``store.records.StoreRecords``), its servers stood in:
    ``held`` the object versions the store holds (a version outside it is refused as production's
    ``version_problem`` refuses it); the bracket records as read :attr:`read` when a backend set it
    (what its tool GET, as an access log shows it), else each pinned record argument (``given``, a
    store with no read record), and :attr:`wrote` (set by a backend that writes) as written; both are
    cleared after each call. ``brackets`` keeps what each bracket was handed."""

    stores: dict = {}

    def __init__(self, held: Iterable[Mapping[str, str]] = (RECORD,)) -> None:
        self.held = [dict(record) for record in held]
        self.wrote: list[dict] = []
        self.read: list[dict] | None = None
        self.brackets: list[tuple[tuple[str, ...], list[dict]]] = []

    def _holds(self, record: Mapping[str, str]) -> dict | None:
        return next((r for r in self.held if all(r[k] == record.get(k) for k in ("store", "bucket", "key"))
                     and (record.get("version_id") in (None, r["version_id"]))), None)

    def current_version(self, store: str, bucket: str, key: str) -> str:
        """The version a record without one is pinned to; ``NoSuchRecord`` for an object the store does
        not hold, as production's view raises it."""
        from auto_research.provenance.inputs import NoSuchRecord

        found = self._holds({"store": store, "bucket": bucket, "key": key})
        if found is None:
            raise NoSuchRecord(f"{store} {bucket}/{key}")
        return found["version_id"]

    def version_problem(self, argument: str, record: Mapping[str, str]) -> str | None:
        if self._holds(record) is None:
            return (f"argument {argument}: store {record.get('store')!r} holds no version "
                    f"{record.get('version_id')!r} of {record.get('bucket')}/{record.get('key')}")
        return None

    def bracket(self, declared: Iterable[str], given: Iterable[Mapping[str, str]]):
        from auto_research.store.records import CallIO

        self.brackets.append((tuple(declared), [dict(g) for g in given]))
        handed = self.brackets[-1][1]

        @contextlib.asynccontextmanager
        async def window():
            io = CallIO()
            yield io
            io.reads.extend(store_read(record) for record in (handed if self.read is None else self.read))
            io.writes = [store_object(w, delete=bool(w.get("delete"))) for w in self.wrote]
            self.wrote, self.read = [], None

        return window()

    def stamp_flags(self, *args: Any, **kwargs: Any) -> list[str]:
        return []


def stand_in_every_unit(patch: Any, stand_in: "StoreRecordsStandIn") -> None:
    """For a run that binds no store (``run_research`` on the fixture configuration): every unit's view
    of the store's records is ``stand_in``, set where production sets a unit's view from its store keys
    (``units.wiring._wire_execution``; ``Unit.store_records`` for a unit that executes nothing).
    ``patch`` is ``monkeypatch.setattr`` (or ``setattr`` in a process of its own)."""
    from auto_research.units import wiring
    from auto_research.units.unit import Unit

    original = wiring._wire_execution

    async def wired(unit: Any, instance: str, run: Any, held: Any) -> Any:
        tmp = await original(unit, instance, run, held)
        if held is None:  # no store keys issued: the stand-in is the unit's view
            unit.store_records = stand_in
        return tmp

    patch(wiring, "_wire_execution", wired)
    patch(Unit, "store_records", stand_in)


__all__ = ["RECORD", "RECORD_ARGUMENT", "RECORD_SCHEMA", "StoreRecordsStandIn", "stand_in_every_unit", "store_object", "store_read"]

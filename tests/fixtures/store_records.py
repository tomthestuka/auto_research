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
from tests.doubles import StoreRecordsStandIn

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

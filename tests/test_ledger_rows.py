"""The one ledger row reader and the torn-line rule (CLAUDE.md §9.7 Resume; R1 §4).

A write cut by a kill leaves a partial last line, one cut by a lost OS buffer a NUL-filled tail.
Every ledger reader goes through ``read_rows``, which skips such a line; a reopened ledger records
each skipped line once (``run.resume.torn``); the receipt store cuts a torn last line off its record
(kept in ``receipts.torn``) and refuses a damaged line before its end.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from auto_research.monitor import RunMonitor, summarize_jsonl
from auto_research.monitor.events import TORN_EVENT, read_rows
from auto_research.provenance.calls import ledger_calls
from auto_research.provenance.store import ReceiptStore


def _ledger(path: Path, n: int, run_id: str = "r1") -> Path:
    async def write() -> None:
        monitor = RunMonitor(chatter=1, run_id=run_id, jsonl_path=path)
        for i in range(n):
            await monitor.record("run", "analyst.step", level=5, summary=f"step {i}", actor="a")

    asyncio.run(write())
    return path


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


TAILS = {
    "partial JSON": b'{"run_id": "r1", "sequence": 4, "summ',
    "NUL fill": b"\x00" * 300,
    "cut multibyte UTF-8": '{"run_id": "r1", "summary": "é'.encode("utf-8")[:-1],
}


@pytest.mark.parametrize("tail", TAILS.values(), ids=TAILS.keys())
def test_a_torn_tail_is_skipped_and_counted(tmp_path, tail):
    path = _ledger(tmp_path / "monitor.jsonl", 3)
    size = path.stat().st_size
    with path.open("ab") as handle:
        handle.write(tail)
    torn: list = []
    rows = list(read_rows(path, torn=torn))
    assert [r["sequence"] for r in rows] == [1, 2, 3]
    assert [(t.offset, t.size, t.after) for t in torn] == [(size, len(tail), 3)]
    # Every reader goes through it: the summary and the offline monitor read past the torn line.
    assert summarize_jsonl(path) is not None
    assert len(RunMonitor.from_jsonl(path).events) == 3


def test_the_call_reader_reads_the_calls_before_a_torn_tail(tmp_path):
    path = tmp_path / "monitor.jsonl"

    async def write() -> None:
        monitor = RunMonitor(chatter=1, run_id="r1", jsonl_path=path)
        await monitor.record("analyst", "analyst_worker.analyze.tool_call", level=7, summary="calling t",
                             actor="w", data={"tool": "t", "tool_call_id": "c1", "args": json.dumps({"x": 1})})
        await monitor.record("analyst", "analyst_worker.analyze.tool_result", level=7, summary="t done",
                             actor="w", data={"tool": "t", "tool_call_id": "c1", "call_id": "k1",
                                              "call_context": {}})

    asyncio.run(write())
    with path.open("ab") as handle:  # a torn line the call reader's filter parses
        handle.write(b'{"actor": "w", "event": "analyst_worker.analyze.tool_call", "data": {"to')
    (call,) = ledger_calls(path)
    assert (call.tool_call_id, call.call_id, call.ran_args) == ("c1", "k1", {"x": 1})


def test_a_reopened_ledger_continues_and_records_each_torn_line_once(tmp_path):
    path = _ledger(tmp_path / "monitor.jsonl", 2)
    offset = path.stat().st_size
    with path.open("ab") as handle:
        handle.write(TAILS["cut multibyte UTF-8"])

    async def reopen(summary: str) -> None:
        monitor = RunMonitor(chatter=1, run_id="r1", jsonl_path=path)
        await monitor.record("run", "run.resume", level=1, summary=summary)

    asyncio.run(reopen("first resume"))
    rows = _rows_skipping(path)
    assert [(r["sequence"], r["event"]) for r in rows] == [
        (1, "analyst.step"), (2, "analyst.step"), (3, TORN_EVENT), (4, "run.resume")]
    assert rows[2]["data"] == {"file": "monitor.jsonl",
                               "lines": [{"offset": offset, "bytes": len(TAILS["cut multibyte UTF-8"]),
                                          "after": 2}]}
    # The fragment is its own line now (a newline ended it), and a second resume records it no more.
    asyncio.run(reopen("second resume"))
    assert [r["event"] for r in _rows_skipping(path)][-2:] == ["run.resume", "run.resume"]
    # A new torn line, after the resumes, is recorded by the next reopening.
    with path.open("ab") as handle:
        handle.write(b"\x00" * 10)
    asyncio.run(reopen("third resume"))
    events = [r for r in _rows_skipping(path) if r["event"] == TORN_EVENT]
    assert len(events) == 2 and events[1]["data"]["lines"][0]["after"] == 5


def test_two_monitors_opening_one_torn_ledger_record_it_once(tmp_path):
    path = _ledger(tmp_path / "monitor.jsonl", 2)
    with path.open("ab") as handle:
        handle.write(b"\x00" * 40)

    async def both() -> None:
        resumed = RunMonitor(chatter=1, run_id="r1", jsonl_path=path)
        setup = RunMonitor(chatter=1, run_id="r1", jsonl_path=path)  # opened before either records
        await setup.record("run", "preflight.start", level=1, summary="setup")
        await resumed.record("run", "run.resume", level=1, summary="resumed")

    asyncio.run(both())
    assert [r["event"] for r in _rows_skipping(path)].count(TORN_EVENT) == 1


def test_a_reader_following_a_growing_ledger_takes_each_line_once_whole(tmp_path):
    from auto_research.graph.runtime import _ledger_mark, _ledger_since
    from auto_research.monitor.events import ledger_end

    path = _ledger(tmp_path / "monitor.jsonl", 1)
    monitor = RunMonitor(chatter=10, run_id="r1", jsonl_path=path)
    line = json.dumps({"run_id": "r1", "sequence": 2, "event": "analyst.step"}).encode() + b"\n"
    mark = _ledger_mark(monitor)
    with path.open("ab") as handle:  # a line written in two chunks: the first lands now
        handle.write(line[:20])
    torn: list = []
    assert list(read_rows(path, start=mark[0], end=ledger_end(path), torn=torn)) == [] and torn == []
    assert list(read_rows(path, start=mark[0], torn=torn)) == [] and len(torn) == 1  # unbounded: torn
    assert _ledger_since(monitor, mark) == []  # not in this window...
    assert _ledger_mark(monitor) == mark       # ...and a mark taken now does not pass it
    with path.open("ab") as handle:
        handle.write(line[20:])
    assert [r["sequence"] for r in _ledger_since(monitor, mark)] == [2]  # whole, in the next window
    assert [r["sequence"] for r in read_rows(path, start=mark[0], end=ledger_end(path))] == [2]


def _rows_skipping(path: Path) -> list[dict]:
    return list(read_rows(path))


def test_bounds_and_filters(tmp_path):
    path = _ledger(tmp_path / "monitor.jsonl", 4)
    lines = path.read_bytes().splitlines(keepends=True)
    start, end = len(lines[0]), len(lines[0]) + len(lines[1]) + len(lines[2])
    assert [r["sequence"] for r in read_rows(path, start=start, end=end)] == [2, 3]
    assert [r["sequence"] for r in read_rows(path, end=end - 1)] == [1, 2]  # a line crossing end is not read
    assert [r["sequence"] for r in read_rows(path, needles=('"step 1"', '"step 3"'))] == [2, 4]
    assert [r["sequence"] for r in read_rows(path, require=('"a"', '"step 2"'))] == [3]
    assert list(read_rows(tmp_path / "absent.jsonl")) == []


def _handles(store: ReceiptStore) -> set[str]:
    return {r.handle for r in store.receipts()}


def _mint(store: ReceiptStore, text: str):
    return store.mint(source="w", kind="result", produced_by="t", data=text)


def test_the_receipt_store_cuts_a_torn_last_line_and_keeps_it(tmp_path):
    root = tmp_path / "receipts"
    first = ReceiptStore(root)
    a, b = _mint(first, "one"), _mint(first, "two")
    fragment = b'{"handle": "w:r3", "kind": "res'
    with first.ledger.open("ab") as handle:
        handle.write(fragment)
    size = first.ledger.stat().st_size - len(fragment)

    again = ReceiptStore(root)
    assert [t.offset for t in again.torn] == [size] and _handles(again) == {a.handle, b.handle}
    assert (root / "receipts.torn").read_bytes() == fragment
    assert first.ledger.stat().st_size == size  # the record ends on its last whole receipt
    c = _mint(again, "three")
    assert c.handle == "w:r3"
    # The record replays whole after the cut, and nothing is torn any more.
    third = ReceiptStore(root)
    assert third.torn == [] and _handles(third) == {a.handle, b.handle, c.handle}


def test_the_receipt_store_cuts_a_nul_filled_tail(tmp_path):
    root = tmp_path / "receipts"
    store = ReceiptStore(root)
    a = _mint(store, "one")
    with store.ledger.open("ab") as handle:
        handle.write(b"\x00" * 64 + b"\n")
    again = ReceiptStore(root)
    assert len(again.torn) == 1 and _handles(again) == {a.handle}


def test_the_receipt_store_refuses_a_damaged_line_before_its_end(tmp_path):
    root = tmp_path / "receipts"
    store = ReceiptStore(root)
    _mint(store, "one")
    with store.ledger.open("ab") as handle:
        handle.write(b'{"handle": "w:r2", "ki\n')
    _mint(store, "two")
    with pytest.raises(ValueError, match="damaged line"):
        ReceiptStore(root)

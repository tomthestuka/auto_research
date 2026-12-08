"""A run's record under the runtime dir, written as production writes it (``RunMonitor``, ``ReceiptStore``),
for tests that read other runs' records (module retire: which runs are unfinished, what they read)."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

#: The ``produced_by`` of the receipts a recorded run holds (a toolkit tool's kind; any name reads alike).
TOOL = "research_toolkit.demo_utils.read"


def run_ledger(runtime_dir: Path, run_id: str, *, end: str | None = None, ledger_format: int | None = None,
               start: bool = True, reads: Iterable[Any] = (), writes: Iterable[Any] = (),
               calls: Iterable[tuple[str, dict, bool]] = ()) -> Path:
    """Run ``run_id``'s record folder under ``runtime_dir`` (``ledgers/<run_id>``): ``run.start`` with its
    ledger format (this runtime's unless given; none when ``start`` is false), one receipt per store
    object version (``schemas.artifacts.StoreObject``) it read or wrote, each of ``calls`` (a unit's
    toolkit call through its door: ``(tool, arguments, answered)``) as the door's ``tool_call`` line,
    followed by its ``tool_result`` line when answered, and ``run.end`` with ``end`` as its status when
    given (none: the run did not end). Returns the folder."""
    from auto_research.monitor.events import LEDGER_FORMAT, RunMonitor
    from auto_research.provenance import ReceiptStore
    from auto_research.schemas.artifacts import InputFile

    folder = runtime_dir / "ledgers" / run_id
    monitor = RunMonitor(run_id=run_id, jsonl_path=folder / "monitor.jsonl")
    if start:
        monitor.record_now("run", "run.start", level=1, summary="started",
                           data={"ledger_format": ledger_format or LEDGER_FORMAT})
    receipts = ReceiptStore(folder / "receipts")
    for obj in reads:
        receipts.mint(source="analyst", kind="result", produced_by=TOOL, data=b"read",
                      inputs=[InputFile(object=obj, sha256=obj.sha256, basis="object")])
    for obj in writes:
        receipts.mint(source="analyst", kind="result", produced_by=TOOL, data=b"wrote", writes=[obj])
    for n, (tool, arguments, answered) in enumerate(calls, 1):
        line = {"tool": tool, "tool_call_id": f"call_{n}"}
        monitor.record_now("analyst", "analyst.brief.tool_call", level=7, actor="analyst_1", summary=f"calling {tool}",
                           data={**line, "iteration": 1, "args": json.dumps(arguments, sort_keys=True)})
        if answered:
            monitor.record_now("analyst", "analyst.brief.tool_result", level=7, actor="analyst_1",
                               summary=f"{tool} returned", data={**line, "is_error": False, "text": "done"})
    if end is not None:
        monitor.record_now("run", "run.end", level=1, summary=end, data={"status": end})
    return folder

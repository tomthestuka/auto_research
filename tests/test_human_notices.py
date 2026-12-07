"""Row T4 (module ui_runtime, step 6b tail; main's rulings 1, 3, 5 of 2026-12-07, round on T1 and T2).

The launch ping tests the channel itself: a channel error fails it at once, the UI never standing in (1). A notice
to a channel that posts nothing is its ``hitl.notice`` line alone, one record per fault (3). One printer: what a
model reads and what the UI shows come from the same segments (5).
"""

from __future__ import annotations

import asyncio
import time

import pytest

from auto_research.monitor import RunMonitor
from auto_research.monitor.events import read_rows

pytestmark = pytest.mark.xfail(strict=True, reason="row T4: rulings 1, 3, 5 on T1 and T2")


class _Broken:
    """A channel that cannot reach its person (a Telegram outage)."""

    async def __call__(self, query):
        raise ConnectionError("telegram unreachable")


def test_the_launch_ping_fails_at_once_on_a_channel_error():
    from auto_research.hitl.edge import HumanEdge
    from auto_research.hitl.resolve import make_human_channel_check

    check = make_human_channel_check(HumanEdge(_Broken()), timeout_s=15)
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="telegram unreachable"):
        asyncio.run(check())
    assert time.monotonic() - started < 5


def test_a_notice_on_a_channel_that_posts_nothing_is_one_line(tmp_path):
    from auto_research.hitl.edge import HumanEdge
    from auto_research.hitl.router import SeatRouter
    from auto_research.run_control import RunControl

    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "m.jsonl", chatter=10)
    edge = HumanEdge(None, monitor=monitor)
    router = SeatRouter(RunControl(ledger=monitor), human_handler=edge, monitor=monitor)
    asyncio.run(router._notify_human("the run stopped"))
    lines = [(row["event"], row["data"]) for row in read_rows(monitor.jsonl_path) if row["event"].startswith(
        ("hitl.", "channel."))]
    assert lines == [("hitl.notice", {"text": "the run stopped"})]


def test_what_a_model_reads_is_printed_from_the_segments_the_ui_shows(tmp_path, monkeypatch):
    """One path: ``render_values`` prints the segments ``text_segments`` decides, so production, the oracle and
    the UI exercise the same code."""
    from auto_research.provenance import ReceiptStore, bindings
    from tests.fixtures.store_records import store_read
    from tests.fixtures.toolkit import RECORDED_COMMIT

    store = ReceiptStore(tmp_path / "receipts")
    fit = store.mint(source="analyst_worker_0", kind="result", produced_by="research_toolkit.demo_utils.fit",
                     toolkit_commit=RECORDED_COMMIT, data='{"kT": 1.2345}', inputs=[store_read()])
    calls: list[str] = []
    segments = bindings.text_segments

    def spy(prose, lookup, **kwargs):
        calls.append(prose)
        return segments(prose, lookup, **kwargs)

    monkeypatch.setattr(bindings, "text_segments", spy)
    prose = f"kT {{{{{fit.handle}#/kT}}}}"
    assert bindings.render_values(prose, store) == f"kT ⟦evidence 1.23 {fit.handle}#/kT⟧"
    assert calls == [prose]

"""D1c — `run_research` closes the human-channel connector at a run's normal end and on a failed
launch, last in its teardown (leaf to root), as a /stop's cleanup does.

Runs the real `run_research` on the hermetic wiring the stop tests use (`tests.test_react_ceiling`):
no model is called; the reviewer is a stand-in that reports to the human at once, and the
connector is a stand-in recording what reached it.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.test_react_ceiling import _hermetic_run
from tests.seats import no_call_lead


class _Connector:
    def __init__(self):
        self.closed = 0
        self.queries = []

    async def __call__(self, query):
        from auto_research.schemas import HumanResponse

        self.queries.append(query)
        return HumanResponse(query_id=query.id, answer="done")

    async def aclose(self):
        self.closed += 1


class _Never:
    last_receipts: dict = {}

    async def run_brief(self, brief, **_):
        raise AssertionError("never briefed")


def _launch(monkeypatch, tmp_path, connector, reviewer):
    """``run_research`` on the default topology (step 6a row S), the reviewer stood in by ``reviewer``,
    the librarian never briefed, the coordinator on a model never called."""
    from auto_research import run_research
    from auto_research.schemas import ResearchRequest
    from tests.seats import stand_in, worker_topology

    stand_in(monkeypatch, reviewer=reviewer, librarian_io=_Never(), analyst_lead=no_call_lead())
    return asyncio.run(asyncio.wait_for(run_research(
        ResearchRequest(question="q"), topology=worker_topology(0, keep_models=True), retrieval=None,
        chatter=10, monitor_jsonl=tmp_path / "monitor.jsonl", report_formats=[], human_handler=connector,
    ), timeout=30))


def _run(tmp_path, connector, monkeypatch):
    from auto_research.schemas import ReviewerReport
    from auto_research.schemas.review import ReviewerSection

    class Reviewer:
        async def route_turn(self, request, **_):
            return ReviewerReport(rationale="r", title="T", abstract="A",
                                  sections=[ReviewerSection(heading="H", body="B")],
                                  key_findings=["K"])

    return _launch(monkeypatch, tmp_path, connector, Reviewer())


def test_a_finished_run_closes_its_connector_once(tmp_path, monkeypatch):
    _hermetic_run(tmp_path, monkeypatch)
    connector = _Connector()
    _run(tmp_path, connector, monkeypatch)
    assert connector.queries and connector.closed == 1


def test_a_failed_launch_closes_its_connector(tmp_path, monkeypatch):
    _hermetic_run(tmp_path, monkeypatch)

    async def _refused(*, human_handler=None, monitor=None):
        raise RuntimeError("the human-response channel did not start")

    monkeypatch.setattr("auto_research.graph.runtime.run_preflight", _refused)
    connector = _Connector()
    with pytest.raises(RuntimeError, match="did not start"):
        _run(tmp_path, connector, monkeypatch)
    assert connector.closed == 1 and not connector.queries


def test_a_run_that_fails_still_closes_its_connector(tmp_path, monkeypatch):
    _hermetic_run(tmp_path, monkeypatch)

    class FailingReviewer:
        async def route_turn(self, request, **_):
            raise RuntimeError("the reviewer broke")

    connector = _Connector()
    with pytest.raises(RuntimeError, match="the reviewer broke"):
        _launch(monkeypatch, tmp_path, connector, FailingReviewer())
    assert connector.closed == 1


def test_a_connector_with_a_plain_close_is_closed(tmp_path, monkeypatch):
    _hermetic_run(tmp_path, monkeypatch)

    class _SyncClose(_Connector):
        aclose = None

        def close(self):
            self.closed += 1

    connector = _SyncClose()
    _run(tmp_path, connector, monkeypatch)
    assert connector.closed == 1

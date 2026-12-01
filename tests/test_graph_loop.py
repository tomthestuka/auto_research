"""The research loop's own properties (step 6a row L, ``graph.builder.ResearchGraph``): each node runs in
a task of its own on a copy of the context, as LangGraph ran it; with tracing on, the run is one LangSmith
span, each node a span under it, and a model call inside a node a span under the node's."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar

import pytest

from auto_research.schemas import ResearchRequest
from tests.test_graph import FakeIOAgent, FakeReviewer, _graph, _invoke

_SEEN: ContextVar[str | None] = ContextVar("test_graph_loop_seen", default=None)


class _SettingReviewer(FakeReviewer):
    """Records the context variable at each turn's start, then sets it."""

    def __init__(self, script):
        super().__init__(script)
        self.seen: list[str | None] = []

    async def review(self, request, **kwargs):
        self.seen.append(_SEEN.get())
        _SEEN.set(f"review {len(self.seen)}")
        return await super().review(request, **kwargs)


class _ReadingLibrarian(FakeIOAgent):
    def __init__(self):
        super().__init__()
        self.seen: list[str | None] = []

    async def research(self, request, **kwargs):
        self.seen.append(_SEEN.get())
        return await super().research(request, **kwargs)


def test_a_context_variable_a_node_sets_stays_its_own():
    reviewer, librarian = _SettingReviewer(("librarian", "human")), _ReadingLibrarian()
    _invoke(_graph(reviewer, io_agent=librarian), ResearchRequest(question="q"))
    assert reviewer.seen == [None, None] and librarian.seen == [None]
    assert _SEEN.get() is None


class _FakeClient:
    """A LangSmith client that records the runs it is sent (no network)."""

    def __init__(self):
        self.created: list[dict] = []

    def create_run(self, *args, **kwargs):
        self.created.append(kwargs)

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class _TracedReviewer(FakeReviewer):
    """Makes one traced model call per turn and records the span it ran under."""

    def __init__(self, script):
        super().__init__(script)
        self.spans: list[tuple[str, str | None, str | None]] = []

    async def review(self, request, **kwargs):
        from langsmith import get_current_run_tree

        from auto_research.models.types import ModelResponse, RoleModelConfig
        from auto_research.observability.tracing import traced_model_call

        async def call():
            run = get_current_run_tree()
            self.spans.append((run.name, str(run.parent_run_id), str(run.trace_id)))
            return ModelResponse()

        await traced_model_call(role="reviewer", config=RoleModelConfig(name="m", provider="anthropic", model="x"),
                                provider_call=call)
        return await super().review(request, **kwargs)


def test_with_tracing_on_each_model_call_sits_under_its_node_and_the_run(monkeypatch):
    from langsmith import tracing_context

    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    client, reviewer = _FakeClient(), _TracedReviewer(("librarian", "human"))
    with tracing_context(client=client, enabled=True):
        _invoke(_graph(reviewer, run_id="run-1"), ResearchRequest(question="q"))
    runs = {str(r["id"]): r for r in client.created}
    research = [r for r in runs.values() if r["name"] == "research"]
    assert len(research) == 1 and research[0]["extra"]["metadata"]["run_id"] == "run-1"
    root = str(research[0]["id"])
    nodes = [r["name"] for r in runs.values() if str(r.get("parent_run_id")) == root]
    assert nodes == ["review", "literature", "review", "finalize_run", "human"]
    assert len(reviewer.spans) == 2
    for name, parent, trace in reviewer.spans:
        assert name == "llm_call" and runs[parent]["name"] == "review" and trace == root


def test_with_tracing_off_no_span_is_opened(monkeypatch):
    import langsmith

    def opened(*args, **kwargs):
        raise AssertionError("a span was opened with tracing off")

    monkeypatch.delenv("LANGCHAIN_TRACING_V2", raising=False)
    monkeypatch.setattr(langsmith, "trace", opened)
    state = _invoke(_graph(FakeReviewer(("human",))), ResearchRequest(question="q"))
    assert len(state["verdicts"]) == 1


def test_an_accumulated_key_no_node_wrote_reads_empty_in_the_final_state():
    """As LangGraph returned it: every accumulated key starts empty, so a reader of the final state
    (``ResearchRun.final_state``) finds ``[]`` / ``{}`` for a team that never ran."""
    state = _invoke(_graph(FakeReviewer(("human",))), ResearchRequest(question="q"))
    assert state["literature"] == [] and state["literature_receipts"] == {}
    assert state["human_nudges"] == [] and state["human_thread"] == [] and len(state["verdicts"]) == 1


class _CancellingLibrarian(FakeIOAgent):
    async def research(self, request, **kwargs):
        raise asyncio.CancelledError()


def test_a_cancel_a_node_raises_itself_is_that_nodes_failure():
    """As LangGraph's ``NodeCancelledError``: an exception the run path records as the run's failure,
    never the silent end a cancel of the run is (CLAUDE.md §9.3.8)."""
    from auto_research.graph.builder import NodeCancelledError

    with pytest.raises(NodeCancelledError, match="'literature'"):
        _invoke(_graph(FakeReviewer(("librarian",)), io_agent=_CancellingLibrarian()), ResearchRequest(question="q"))


class _WaitingLibrarian(FakeIOAgent):
    def __init__(self):
        super().__init__()
        self.entered = asyncio.Event()

    async def research(self, request, **kwargs):
        self.entered.set()
        await asyncio.sleep(3600)


def test_a_cancel_of_the_run_reaches_the_running_node_and_stays_a_cancel():
    librarian = _WaitingLibrarian()
    graph = _graph(FakeReviewer(("librarian",)), io_agent=librarian)

    async def main():
        run = asyncio.create_task(graph.ainvoke({"request": ResearchRequest(question="q"), "arrived": "request"}))
        await librarian.entered.wait()
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run

    asyncio.run(main())

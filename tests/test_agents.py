"""Deterministic tests for step-8 agent role wrappers."""

import asyncio
import json

import pytest

from auto_research.agents import (
    AnalystLeadAgent,
    AnalystWorkerAgent,
    ReviewerAgent,
)
from auto_research.models import ModelResponse, ToolCall
from auto_research.schemas import (
    AnalysisTask,
    AnalystReport,
    ResearchRequest,
    SearchResult,
)


class FakeModel:
    """Stand-in model returning a fixed structured object via native structured output."""

    def __init__(self, content):
        self.obj = content
        self.messages = None
        self.images = None
        self.schema = None

    async def call(self, messages, *, schema=None, tools=None, tool_choice="auto", images=(), documents=(), cache_prefix=False):
        self.messages = messages
        self.images = images
        self.documents = documents
        self.schema = schema
        return ModelResponse(parsed=self.obj)


class FakeSource:
    async def search(self, query: str, *, limit: int = 10):
        assert query == "Cyg X-1 polarization"
        assert limit == 1
        return [
            SearchResult(
                source="arxiv",
                title="Cyg X-1 paper",
                url="https://example.org/cyg",
                abstract="A relevant paper.",
            )
        ]


def _user_payload(fake_model: FakeModel):
    # The user message is now just the task-data JSON (the output schema is
    # enforced by the provider, not injected into the prompt).
    return json.loads(fake_model.messages[1].content)


class _ScriptedModel:
    """Issues a fixed sequence of tool calls, then prose."""

    def __init__(self, script):
        self.script = list(script)
        self.messages = []
        self.tools = None
        self.turn = 0

    async def call(self, messages, *, schema=None, tools=None, tool_choice="auto",
                   images=(), documents=(), cache_prefix=False):
        self.messages = list(messages)
        self.tools = tools
        self.turn += 1
        if self.turn > len(self.script):
            return ModelResponse(content="done")
        step = self.script[self.turn - 1]
        batch = step if isinstance(step, list) else [step]  # a list is one turn's batch of calls
        return ModelResponse(tool_calls=[
            ToolCall(id=f"c{self.turn}_{i}", name=name, arguments=arguments)
            for i, (name, arguments) in enumerate(batch)
        ])


def _reviewer(tmp_path, script):
    from auto_research.agents.react import ReadOnlyToolProvider
    from auto_research.provenance import ReceiptStore

    fake = _ScriptedModel(script)
    agent = ReviewerAgent(model=fake, prompt="reviewer prompt")
    agent.report_dir = tmp_path / "reviewer"
    agent.receipts = ReceiptStore(tmp_path / "receipts")
    agent.tools = ReadOnlyToolProvider(roots=[tmp_path], include_open_paper=False)
    return agent, fake


def test_reviewer_writes_and_files_one_report_in_its_loop(tmp_path):
    from auto_research.agents.react import EDIT_REPORT_TOOL, TURN_END_TOOL, WRITE_REPORT_TOOL

    agent, fake = _reviewer(tmp_path, [
        (WRITE_REPORT_TOOL, {"content": "# assign_to\nanalysts\n# rationale\nThe literature is "
                                        "adequate.\n"}),
        (WRITE_REPORT_TOOL, {"report": "follow_up", "content": "# follow_up\nFit the data.\n"}),
        (TURN_END_TOOL, {"summary": "dispatched"}),
    ])
    report = asyncio.run(agent.review(ResearchRequest(question="Check this."),
                                      budgets={"librarian": 1, "analysts": 1}))
    assert agent.filed_briefs["follow_up"].value.follow_up == "Fit the data." and report.assign_to == "analysts"
    assert fake.messages[0].content == "reviewer prompt"
    assert _user_payload(fake)["arrived"] == "request"
    names = {t["name"] for t in fake.tools}
    assert {"write_report", "edit_report", "turn_end", "read_paper"} <= names
    assert "review_report" not in names  # B18: every reply shows what changed
    assert "open_paper" not in names
    assert (tmp_path / "reviewer" / "review1.jsonl").is_file()


def test_reviewer_turn_end_refuses_until_the_report_is_complete(tmp_path):
    from auto_research.agents.react import EDIT_REPORT_TOOL, TURN_END_TOOL, WRITE_REPORT_TOOL

    agent, fake = _reviewer(tmp_path, [
        (TURN_END_TOOL, {"summary": "nothing written"}),
        (WRITE_REPORT_TOOL, {"content": "# assign_to\nanalysts\n# rationale\nAdequate.\n"}),
        (TURN_END_TOOL, {"summary": "no dispatch"}),
        (WRITE_REPORT_TOOL, {"report": "follow_up", "content": "# follow_up\nFit it.\n"}),
        (TURN_END_TOOL, {"summary": "ok"}),
    ])
    report = asyncio.run(agent.review(ResearchRequest(question="q"),
                                      budgets={"librarian": 1, "analysts": 1}))
    assert agent.filed_briefs["follow_up"].value.follow_up == "Fit it." and fake.turn == 5
    assert report.assign_to == "analysts"


def test_a_call_after_an_accepted_turn_end_in_the_same_batch_is_not_run(tmp_path):
    # Found 2026-09-25 by an adversarial review: an edit after turn_end in one batch replaced the
    # filed report with an unvalidated one. The shared loop answers it and runs nothing.
    from auto_research.agents.react import EDIT_REPORT_TOOL, TURN_END_TOOL, WRITE_REPORT_TOOL

    agent, fake = _reviewer(tmp_path, [[
        (WRITE_REPORT_TOOL, {"content": "# assign_to\nanalysts\n# rationale\nAdequate.\n"}),
        (WRITE_REPORT_TOOL, {"report": "follow_up", "content": "# follow_up\nFit it.\n"}),
        (TURN_END_TOOL, {"summary": "ok"}),
        (WRITE_REPORT_TOOL, {"report": "follow_up", "content": "# follow_up\n12.345\n"}),
    ]])
    report = asyncio.run(agent.review(ResearchRequest(question="q"),
                                      budgets={"librarian": 0, "analysts": 1}))
    assert report.assign_to == "analysts" and agent.filed_briefs["follow_up"].value.follow_up == "Fit it."
    assert fake.turn == 1


def test_a_reviewer_that_never_files_raises_rather_than_returning(tmp_path):
    agent, _ = _reviewer(tmp_path, [])
    with pytest.raises(Exception):
        asyncio.run(agent.review(ResearchRequest(question="q")))


class _CountingModel:
    """A model that answers ``parsed`` and counts its calls."""

    def __init__(self, parsed):
        self.parsed, self.calls = parsed, 0

    async def call(self, messages, *, schema=None, tools=None, tool_choice="auto",
                   images=(), documents=(), cache_prefix=False):
        self.calls += 1
        return ModelResponse(parsed=self.parsed)


@pytest.mark.parametrize("parsed", [None, {"unexpected": "shape"},
                                    {"summary": "Analysis complete.", "findings": ["One finding."]}],
                         ids=["no_output", "off_schema", "valid_report"])
def test_a_worker_without_its_backend_refuses_its_turn_before_any_model_call(parsed):
    """A worker without a sandbox and a registry is a wiring error (ruling Q3, 2026-11-21): the
    tool-less structured call it once fell back to composed a report outside turn_end (§9.3.1).
    Whatever the model would answer, it is never asked and no report stands in for a filed one."""
    model = _CountingModel(parsed)
    agent = AnalystWorkerAgent(model=model, prompt="p")
    with pytest.raises(RuntimeError, match="needs its execution backend"):
        asyncio.run(agent.analyze(AnalysisTask(question="Reproduce a spectral result.")))
    assert model.calls == 0 and agent._last_report is None


def test_analyst_worker_agent_exposes_toolkit_as_available_context_only(tmp_path):
    """The worker's turn, as production wires it (the invariant drivers): its task payload carries
    no ``available_toolkits`` list, and its system prompt names no toolkit package (the domain is
    the toolkit's, read from its README files; CLAUDE.md §4)."""
    from tests.fixtures.toolkit import OTHER_PKG, PKG_NAME
    from tests.invariants.drivers import open_run

    async def go():
        async with open_run(tmp_path) as run:
            return await run.turn("worker", run.file_script("worker"))

    result = asyncio.run(go())

    assert result.filed, result.error
    first = result.sent[0]
    system = [m.content for m in first.messages if getattr(m, "role", None) == "system"]
    task = next(m.content for m in first.messages if getattr(m, "role", None) == "user")
    assert "available_toolkits" not in json.loads(task)
    assert system and not any(pkg in system[0] for pkg in (PKG_NAME, OTHER_PKG, "xspec_utils"))


def test_analyst_lead_agent_adjudicates_reports(tmp_path):
    """The lead's cycle: it writes its report with edit_report and ends its turn — no compose.

    The synthesis used to be a structured compose over one payload, then a form filed inside the
    loop. It is now the report itself (A3): the lead writes it and calls `turn_end`, which the
    harness validates. What this checks is unchanged in intent — the worker reports reach it, and
    the report it wrote is what comes back.
    """
    from auto_research.agents.react import (
        EDIT_REPORT_TOOL,
        WRITE_REPORT_TOOL,
        TURN_END_TOOL,
        ReadOnlyToolProvider,
    )

    class FormsModel:
        """Writes a report, then files it."""

        def __init__(self):
            self.messages = []
            self.turn = 0

        async def call(self, messages, *, schema=None, tools=None, tool_choice="auto",
                       images=(), documents=(), cache_prefix=False):
            self.messages = list(messages)
            self.turn += 1
            script = [
                (WRITE_REPORT_TOOL, {"content": (
                    "# summary\nFinal synthesis.\n# status\nsucceeded\n# findings\n- Workers agree.\n"
                )}),
                (TURN_END_TOOL, {"summary": "done"}),
            ]
            if self.turn > len(script):
                return ModelResponse(content="done")
            name, arguments = script[self.turn - 1]
            return ModelResponse(
                tool_calls=[ToolCall(id=f"c{self.turn}", name=name, arguments=arguments)]
            )

    fake = FormsModel()
    agent = AnalystLeadAgent(model=fake, prompt="lead prompt")
    agent.report_dir = tmp_path
    agent.tools = ReadOnlyToolProvider(roots=[tmp_path], include_text_search=False)
    report = AnalystReport(summary="Worker result.")

    outcome = asyncio.run(agent.run_cycle(AnalysisTask(question="Synthesize."), [report]))

    assert outcome.filed == TURN_END_TOOL
    assert outcome.report.findings == ["Workers agree."]
    payload = _user_payload(fake)
    assert payload["worker_reports"][0]["summary"] == "Worker result."

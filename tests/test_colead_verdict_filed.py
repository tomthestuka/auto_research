"""RC3: the co-lead files its verdict as its report through its own ``turn_end`` (§2b).

Before RC3 the co-lead reviewed in a tool loop and a second, structured "compose" call then asked
it for the verdict: in polevo-20261105 the loop's last text was a rejection with a concrete issue
(seq 2765) and the compose returned an approval with no issues (seq 2768), so commit ⇔ gate ∧
review held on a verdict the reviewer never reached. Now the verdict is written in the loop
(``write_report``/``edit_report``) and leaves only through ``turn_end``, whose validator is
``roles.verdict_problems``; a loop that ends unfiled is the co-lead's recorded failure.

Driven through production: the lead's coding link on the oracle's pipeline
(``tests.invariants.drivers.run_chain``, only the providers' network scripted) and the production
review hook (``sandbox.review.make_review_hook``) over a real ``AnalystColeadAgent`` whose model is
a script.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from auto_research.agents.roles import VerdictDraft, VerdictUnfiled, verdict_problems
from auto_research.units.colead import AnalystColeadAgent
from auto_research.harness.loop import ReactBudgetExhausted
from auto_research.models import ModelResponse
from auto_research.models.types import ToolCall
from auto_research.sandbox.review import make_review_hook
from auto_research.schemas import GateReport
from tests.invariants.drivers import STOP, run_chain, verdict_document
from tests.test_review import _PASSING_JOBS, _make_repo, _spec

ISSUE = "The empty-product branch returns zero counts and no test covers it."


def filing(verdict: Mapping[str, Any]) -> ModelResponse:
    """One model turn that writes ``verdict`` as the co-lead's report and files it with
    ``turn_end``: the shape every co-lead review now ends with."""
    document = verdict_document(
        bool(verdict["approved"]), issues=verdict.get("issues", ()),
        rationale=verdict.get("rationale", ""), commit_summary=verdict.get("commit_summary", ""),
        checks_adequate=verdict.get("checks_adequate", True),
    )
    return ModelResponse(stop="tool_use", tool_calls=[
        ToolCall(id="write", name="write_report", arguments={"content": document}),
        ToolCall(id="end", name="turn_end", arguments={"summary": "verdict filed"}),
    ])


class _Script:
    """The co-lead's model: each call answered by the next item, every conversation kept."""

    def __init__(self, items: Sequence[Any]) -> None:
        self.items = list(items)
        self.sent: list[list[Any]] = []

    async def call(self, messages, *, schema=None, tools=None, tool_choice="auto", images=(),
                   documents=(), cache_prefix=False):
        self.sent.append(list(messages))
        assert schema is None, "the co-lead's review asks for no structured output (RC3)"
        item = self.items.pop(0)
        if callable(item):
            item = item()
        return item


def _review(tmp_path, items: Sequence[Any]):
    model = _Script(items)
    hook = make_review_hook(AnalystColeadAgent(model=model, prompt="co-lead"),
                            author_provider="anthropic")
    verdict = asyncio.run(hook(_make_repo(tmp_path), _spec(), GateReport(passed=True, jobs=_PASSING_JOBS)))
    return verdict, model


def _results(model: _Script, call: int) -> list[str]:
    """The tool results the model read on its call ``call`` (1-based), from its last batch."""
    last = model.sent[call - 1][-1]
    return [str(part.content) for part in getattr(last, "results", None) or ()]


# ── the defect's shape, through the lead's pipeline ─────────────────────────────────────────


def test_a_rejection_the_loop_reached_is_the_verdict_the_pipeline_acts_on(tmp_path):
    """Seq 2765's shape: the co-lead's loop ends its investigation with a JSON rejection in prose.
    That text files nothing: the loop asks for the verdict through its report tools, the co-lead
    files the rejection, and the lead is told REJECTED with that issue; nothing is committed, and
    no compose call follows (the script would be overrun by one)."""
    prose = json.dumps({"approved": False, "issues": [ISSUE], "rationale": ISSUE})
    colead = [prose,
              ("write_report", {"content": verdict_document(False, issues=[ISSUE], rationale=ISSUE)}),
              ("turn_end", {"summary": "rejected"})]
    chain = asyncio.run(run_chain(tmp_path, approved=False, colead=colead))

    assert chain.lead.error is None, chain.lead.error
    assert chain.log == [] and chain.lead.commits() == [], "a rejection committed"
    (submitted, *_) = chain.lead.results_named("submit_for_review")
    assert "REVIEW REJECTED" in submitted.text and ISSUE in submitted.text, submitted.text
    calls = chain.run.colead_calls()
    assert len(calls) == 3
    assert "turn_end" in calls[1].user_text(), "the prose verdict was answered with a request to file"
    reviews = [e["data"] for e in chain.lead.events if e["event"] == "review.result"]
    assert reviews and reviews[0]["approved"] is False and reviews[0]["issues"] == [ISSUE]
    assert not [e for e in chain.lead.events if "composing review_tool" in str(e.get("summary", ""))]


def test_an_unfiled_review_is_the_coleads_recorded_failure(tmp_path):
    """A co-lead that stops without filing (a refusal stop) is its honest failure: the loop records
    it, nothing is composed, nothing is committed, and the lead's submission is answered with the
    failure and counted."""
    chain = asyncio.run(run_chain(tmp_path, approved=False, colead=[STOP]))

    assert chain.lead.error is None, chain.lead.error
    assert chain.log == [] and chain.lead.commits() == []
    (submitted, *_) = chain.lead.results_named("submit_for_review")
    assert submitted.is_error
    assert ("The co-lead review ended without a verdict: the co-lead's model refused to answer "
            "before it filed one. Nothing was committed; this call counts against your "
            "budget.") in submitted.text, submitted.text
    unfiled = [e for e in chain.lead.events
               if str(e.get("actor")).endswith("_colead") and e["event"].endswith(".no_report")]
    assert len(unfiled) == 1
    assert not [e for e in chain.lead.events if e["event"] == "review.result"]


# ── the verdict's validator, at turn_end ───────────────────────────────────────────────────


def test_a_refused_verdict_names_its_reason_and_the_corrected_one_is_filed(tmp_path):
    """A rejection with no issue is refused at turn_end with the reason; the co-lead fixes it and
    the verdict returned is the one turn_end accepted."""
    verdict, model = _review(tmp_path, [
        filing({"approved": False, "rationale": "Not trusted yet."}),
        filing({"approved": False, "issues": [ISSUE], "rationale": ISSUE, "checks_adequate": False}),
    ])

    refused = _results(model, 2)
    assert refused[0].startswith("Report written.")
    assert refused[1].startswith("Your turn cannot be ended yet:")
    assert "# approved is false and # issues is empty" in refused[1]
    assert verdict.model_dump() == {"approved": False, "rationale": ISSUE, "issues": [ISSUE],
                                    "checks_adequate": False, "commit_summary": ""}
    assert type(verdict).__name__ == "ToolReviewVerdict"


def test_a_rejection_that_leaves_checks_adequate_unset_files_it_unset(tmp_path):
    """Review RC0cd F7: the co-lead's unset judgement of the tests is recorded as unset, never as true."""
    document = "# approved\nfalse\n# issues\n- " + ISSUE + "\n# rationale\n" + ISSUE + "\n"
    verdict, _ = _review(tmp_path, [ModelResponse(stop="tool_use", tool_calls=[
        ToolCall(id="write", name="write_report", arguments={"content": document}),
        ToolCall(id="end", name="turn_end", arguments={"summary": "rejected"}),
    ])])
    assert verdict.approved is False and verdict.checks_adequate is None


def test_an_approval_files_its_commit_subject(tmp_path):
    verdict, _ = _review(tmp_path, [filing({"approved": True, "rationale": "Matches the brief.",
                                            "commit_summary": "Add band totals"})])
    assert verdict.approved is True and verdict.issues == [] and verdict.commit_summary == "Add band totals"


@pytest.mark.parametrize("fields, reason", [
    ({"rationale": "r"}, "# approved is empty"),
    ({"approved": True, "rationale": "r", "issues": ["x"], "commit_summary": "Add x"},
     "# approved is true and # issues lists 1"),
    ({"approved": True, "rationale": "r", "checks_adequate": True}, "# approved is true and # commit_summary is empty"),
    ({"approved": True, "rationale": "r", "commit_summary": "Add x"},
     "# approved is true and # checks_adequate is not true"),
    ({"approved": True, "rationale": "r", "commit_summary": "Add x", "checks_adequate": False},
     "# approved is true and # checks_adequate is not true"),
    ({"approved": False, "rationale": "r"}, "# approved is false and # issues is empty"),
    ({"approved": False, "rationale": "r", "issues": ["x", "  "]}, "# issues item 2 is empty"),
    ({"approved": False, "issues": ["x"]}, "# rationale is empty"),
], ids=["unset", "approval with issues", "approval without subject", "approval on checks unjudged",
        "approval on inadequate checks", "rejection without issue", "blank issue item", "no rationale"])
def test_each_verdict_rule_names_its_block(fields, reason):
    problems = verdict_problems(VerdictDraft(**fields))
    assert len(problems) == 1 and problems[0].startswith(reason), problems


def test_an_approval_with_issues_is_told_to_reject_or_clear_them():
    """An approval lists no issue: the refusal offers rejecting on them or clearing them (the prompt
    leaves suggestions out, so no note is invited; review RC5 nit 12)."""
    (problem,) = verdict_problems(VerdictDraft(approved=True, rationale="r", issues=["x"], commit_summary="Add x"))
    assert "Set approved to false to reject on them, or clear # issues to approve." in problem


def test_a_complete_verdict_has_no_problems():
    assert verdict_problems(VerdictDraft(approved=False, rationale="r", issues=["x"])) == []
    assert verdict_problems(VerdictDraft(approved=True, rationale="r", commit_summary="Add x",
                                         checks_adequate=True)) == []
    assert verdict_problems(None)[0].startswith("Write your verdict with write_report first")


def test_a_review_out_of_rounds_is_the_coleads_failure(tmp_path, monkeypatch):
    """Exhausting the budget and its grace window is no exit (§2b): the co-lead's failure, raised
    as ``VerdictUnfiled`` carrying the exhaustion, never a verdict."""
    monkeypatch.setattr("auto_research.agents.roles._react_loop_cap", lambda: 1)
    monkeypatch.setattr("auto_research.agents.roles._react_loop_absolute_cap", lambda: 2)
    monkeypatch.setattr("auto_research.agents.roles.react_grace_rounds", lambda: 1)
    reading = lambda: ModelResponse(stop="tool_use", tool_calls=[  # noqa: E731 - one script item
        ToolCall(id="ls", name="list_dir", arguments={"path": "."})])
    with pytest.raises(VerdictUnfiled) as raised:
        _review(tmp_path, [reading] * 8)
    assert isinstance(raised.value.cause, ReactBudgetExhausted)
    assert raised.value.action == "review_tool" and not raised.value.account_wide


def test_a_transient_stop_that_leaves_the_verdict_unfiled_is_refunded(tmp_path):
    """A vendor ending the co-lead's response early (stop ``transient``) is the vendor's passing
    failure, not the co-lead's: the lead is told so plainly and the submission is not counted
    (``tool_author_colead_refunds``), so its next submission is reviewed and commits."""
    from tests.invariants.drivers import review_script

    colead = [ModelResponse(content="", stop="transient"), *review_script(True)]
    chain = asyncio.run(run_chain(tmp_path, approved=True, submits=2, colead=colead))

    assert chain.lead.error is None, chain.lead.error
    first, second = chain.lead.results_named("submit_for_review")[:2]
    assert first.is_error and (
        "The co-lead review ended without a verdict: the co-lead's vendor ended its response early "
        "(a transient stop) before it filed one. Nothing was committed, and this call is not counted "
        "against your budget. Call submit_for_review again") in first.text, first.text
    assert "COMMITTED" in second.text, second.text
    assert len(chain.lead.commits()) == 1


def test_a_write_after_an_accepted_turn_end_in_the_same_batch_is_not_run(tmp_path):
    """§2b, an accepted ``turn_end`` is final for its batch: the closest shape to the archived flip
    (a rejection filed, then an approval written after it) leaves the rejection as the verdict."""
    approve = verdict_document(True, rationale="Fine.", commit_summary="Add x")
    verdict, model = _review(tmp_path, [ModelResponse(stop="tool_use", tool_calls=[
        ToolCall(id="w1", name="write_report",
                 arguments={"content": verdict_document(False, issues=[ISSUE], rationale=ISSUE)}),
        ToolCall(id="end", name="turn_end", arguments={"summary": "rejected"}),
        ToolCall(id="w2", name="write_report", arguments={"content": approve}),
    ])])
    assert verdict.approved is False and verdict.issues == [ISSUE]
    assert len(model.sent) == 1, "the batch ended the review"


def test_a_reconsidered_approval_is_filed_through_turn_end_and_commits(tmp_path, monkeypatch):
    """The persuasion round (``respond_to_review``): the co-lead's rebuttal review is a turn of its
    own, carrying its prior rejection and the lead's argument, and its approval is the verdict it
    filed through ``turn_end``; the lead's link then commits."""
    from tests.test_chain_advance import FINISH, REBUT, SUBMIT, _cycle, _link

    ONE = ("author_chain", {"links": [_link(0)], "rationale": "r"})

    payloads: list[dict] = []
    verdicts = [{"approved": False, "issues": [ISSUE], "rationale": ISSUE},
                {"approved": True, "rationale": "The second test covers it.", "commit_summary": "Add tool_0"}]

    class _Reconsidering:
        async def call(self, messages, *, schema=None, **_):
            assert schema is None
            payloads.append(json.loads(messages[1].content))
            return filing(verdicts.pop(0))

    hook = make_review_hook(AnalystColeadAgent(model=_Reconsidering(), prompt="co-lead"),
                            author_provider="anthropic")
    outcome, model, built, *_ = _cycle(tmp_path, monkeypatch, [[ONE], [SUBMIT], [REBUT], *FINISH],
                                       verdicts=[], review_hook=hook)

    assert [r.status for r in outcome.authored] == ["committed"]
    assert "prior_review" not in payloads[0]
    assert payloads[1]["prior_review"]["issues"] == [ISSUE]
    assert payloads[1]["lead_rebuttal"] == REBUT[1]["message"]
    assert built[0][1].debates_used == 1


"""C3b (from A4b): a failed lead cycle charges its author credits, and a co-lead that fails inside
``submit_for_review`` or ``respond_to_review`` is an error result of that tool.

Driven through the holder's real turn (``tests/test_chain_advance.py``'s wiring: the coordinating
analyst's ``Unit.run_brief``, its chain driver, ``AuthoringSession``) and, for the co-lead, the real
review hook (``sandbox.review.make_review_hook``) over a real ``AnalystColeadAgent`` whose model is
scripted: one model turn per review that files its verdict through the report tools and ``turn_end``
(RC3), or raises where the test needs it. The credits are the toolkit's pool (row K5).
"""

from __future__ import annotations

import asyncio

import pytest

from auto_research.agents.roles import ModelCallFailed
from auto_research.units.colead import AnalystColeadAgent
from auto_research.models.providers._streaming import AttemptTimeout
from auto_research.sandbox.review import make_review_hook
from tests.test_chain_advance import FINISH, REBUT, SUBMIT, _cycle, _link, _wire

ONE = ("author_chain", {"links": [_link(0)], "rationale": "r"})


class _VendorError(Exception):
    """A provider error as an SDK raises it: a status code and a message."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status


class _ColeadModel:
    """The co-lead's model: one turn per review that files the verdict (or a raise)."""

    def __init__(self, verdicts):
        self.verdicts = list(verdicts)  # True / False / an exception, one per review

    async def call(self, messages, *, schema=None, tools=None, tool_choice="auto", images=(),
                   documents=(), cache_prefix=False):
        from tests.test_colead_verdict_filed import filing

        verdict = self.verdicts.pop(0)
        if isinstance(verdict, BaseException):
            raise verdict
        return filing({
            "approved": verdict, "rationale": "ok" if verdict else "the edge case is untested",
            "issues": [] if verdict else ["edge case untested"],
            "commit_summary": "Add tool_0" if verdict else "",
        })


def _hook(verdicts):
    colead = AnalystColeadAgent(model=_ColeadModel(verdicts), prompt="co-lead")
    return make_review_hook(colead, author_provider="anthropic")


def _results(model, call):
    return model.seen[call][1]


def test_a_failing_colead_is_an_error_result_and_the_lead_submits_again(tmp_path, monkeypatch):
    overloaded = _VendorError(529, "overloaded_error: the vendor is busy")
    outcome, model, built, queries, reviews, repo, store = _cycle(
        tmp_path, monkeypatch, [[ONE], [SUBMIT], [SUBMIT], *FINISH], verdicts=[],
        review_hook=_hook([overloaded, True]),
    )
    (failed,) = _results(model, 2)
    assert ("The co-lead review did not run: its vendor did not answer (_VendorError: "
            "overloaded_error: the vendor is busy). Nothing was committed, and this call is not "
            "counted against your budget. Call submit_for_review again to have the work "
            "reviewed.") in failed
    assert outcome is not None and outcome.report is not None, "the lead's turn went on"
    assert [r.status for r in outcome.authored] == ["committed"]
    assert built[0][1].submits_used == 1, "the failed review was not counted"


def test_a_failing_colead_on_a_rebuttal_is_an_error_result(tmp_path, monkeypatch):
    outcome, model, built, queries, reviews, repo, store = _cycle(
        tmp_path, monkeypatch, [[ONE], [SUBMIT], [REBUT], [REBUT], *FINISH], verdicts=[],
        review_hook=_hook([False, _VendorError(500, "internal error"), True]),
    )
    (failed,) = _results(model, 3)
    assert "The co-lead review did not run: its vendor did not answer (_VendorError: internal error)" in failed
    assert "Call respond_to_review again" in failed
    assert [r.status for r in outcome.authored] == ["committed"]
    assert built[0][1].debates_used == 1, "the failed reconsideration was not counted"


def test_an_account_wide_colead_error_still_ends_the_run(tmp_path, monkeypatch):
    """Ruling (c): an auth refusal is the account's, not the review's; it leaves run_cycle."""
    with pytest.raises(ModelCallFailed) as raised:
        _cycle(tmp_path, monkeypatch, [[ONE], [SUBMIT], *FINISH], verdicts=[],
               review_hook=_hook([_VendorError(401, "invalid x-api-key")]))
    assert raised.value.action == "review_tool" and raised.value.account_wide


def test_a_failed_holder_turn_keeps_the_credit_it_spent(tmp_path, monkeypatch):
    """N11 (no refill), row K5: the holder's turn opens a link (one credit from the toolkit's pool) and
    its model call fails; the credit stays spent, so its next turn sees one fewer."""

    def fails(model):
        raise _VendorError(529, "overloaded")

    lead, model, built, queries, reviews, repo, store = _wire(
        tmp_path, monkeypatch, [[ONE], fails, *FINISH], verdicts=[True],
    )
    lead.pipeline.worktree_base = tmp_path / "wt"
    assert lead.pipeline.queue.left() == 3
    with pytest.raises(ModelCallFailed):
        asyncio.run(lead.run_brief("Build the tools the analysts asked for.", sender="reviewer"))
    assert lead.pipeline.queue.left() == 2, "the failed turn's credit stays spent and is never refilled"
    asyncio.run(lead.run_brief("Go on with what you have.", sender="reviewer"))  # a fresh brief
    assert lead.pipeline.queue.left() == 2


@pytest.mark.parametrize("failure, cause", [
    (_VendorError(400, "prompt is too long"), "_VendorError: prompt is too long"),
    (ValueError("the request could not be built"), "ValueError: the request could not be built"),
    (AttemptTimeout("the call ran past its 15-minute limit (model_attempt_timeout_s)"),
     "AttemptTimeout: the call ran past its 15-minute limit (model_attempt_timeout_s)"),
], ids=["vendor refusal", "a request the adapter refuses", "a call past its backstop"])
def test_a_colead_failure_likely_to_recur_is_counted(tmp_path, monkeypatch, failure, cause):
    """A refusal of the request or a model call that fails before the vendor is said as likely to
    recur and counts against the budget, so the link's own cap bounds the retries (review of C3b)."""
    outcome, model, built, queries, reviews, repo, store = _cycle(
        tmp_path, monkeypatch, [[ONE], [SUBMIT], [SUBMIT], *FINISH], verdicts=[],
        review_hook=_hook([failure, True]),
    )
    (failed,) = _results(model, 2)
    assert (f"The co-lead review did not run: its model call failed ({cause}), and the same request "
            "is likely to fail again. Nothing was committed; this call counts against your budget.") in failed
    assert built[0][1].submits_used == 2, "the failed review was counted"
    assert [r.status for r in outcome.authored] == ["committed"]


def test_a_fault_in_our_own_code_is_raised_as_itself(tmp_path, monkeypatch):
    """Only a model failure is contained: a TypeError from the runtime's own code (here the
    verdict's validator) ends the co-lead's turn as its harness fault and leaves the lead's turn as
    one too, never as 'call again' (review of C3b; §9.3.8, 2026-11-18)."""
    from auto_research.harness.loop import HarnessFault

    def broken(turn, verdict):
        raise TypeError("a bug of ours")

    monkeypatch.setattr("auto_research.agents.roles.verdict_rules", broken)
    with pytest.raises(HarnessFault) as raised:
        _cycle(tmp_path, monkeypatch, [[ONE], [SUBMIT], *FINISH], verdicts=[],
               review_hook=_hook([True]))
    colead = raised.value.cause
    assert isinstance(colead, HarnessFault) and colead.agent == "analyst_colead"
    assert isinstance(colead.cause, TypeError) and "a bug of ours" in str(colead.cause)



def test_outside_a_cycle_a_colead_failure_is_raised_as_before(tmp_path):
    """``drive_authoring``'s path (no cycle) backs published measurements, so it is unchanged:
    the co-lead's failure leaves ``submit_for_review`` (review of C3b)."""
    from auto_research.agents.react import execute_submit
    from auto_research.schemas import ToolSpec
    from tests.test_chain_advance import _session
    from tests.test_merge_flow import _git, _toolkit_repo
    from tests.doubles import FakeLead

    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    session = _session(ToolSpec.model_validate(_link(0)), lead=FakeLead(), repo=repo,
                       worktree_base=tmp_path / "wt", review=_hook([_VendorError(529, "busy")]),
                       queries={})

    async def scenario():
        await session.connect()
        await session.drive("write it")
        try:
            await execute_submit(session)
        finally:
            await session.aclose()

    with pytest.raises(ModelCallFailed):
        asyncio.run(scenario())


def test_passing_failures_are_refunded_three_times_per_session(tmp_path, monkeypatch):
    """Ruling C3c: the fourth passing co-lead failure on a link counts against its budget."""
    busy = [_VendorError(529, "busy") for _ in range(4)]
    outcome, model, built, queries, reviews, repo, store = _cycle(
        tmp_path, monkeypatch, [[ONE], [SUBMIT], [SUBMIT], [SUBMIT], [SUBMIT], [SUBMIT], *FINISH],
        verdicts=[], review_hook=_hook([*busy, True]),
    )
    assert "not counted against your budget" in _results(model, 4)[0]          # the third
    (fourth,) = _results(model, 5)
    assert ("its vendor did not answer (_VendorError: busy). After 3 such failures on this link were "
            "not counted, this call counts against your budget, as will each further one.") in fourth
    assert built[0][1].submits_used == 2 and built[0][1].colead_refunds == 3
    assert [r.status for r in outcome.authored] == ["committed"]


@pytest.mark.parametrize("fault, label", [
    ("correlated", "choosing the co-lead failed: ValueError: injected co-lead shares the author's provider"),
    ("resolve", "choosing the co-lead failed: KeyError"),
], ids=["shares the author's provider", "no co-lead role"])
def test_a_review_set_up_fault_is_raised_as_what_it_is(tmp_path, monkeypatch, fault, label):
    """Ruling C3c: a configuration fault in setting the review up ends the run, labelled as such,
    never as an unreadable changeset."""
    from types import SimpleNamespace

    from auto_research.sandbox.review import ReviewSetupError

    if fault == "correlated":
        model = _ColeadModel([True])
        model.config = SimpleNamespace(provider="anthropic", model="m")
        hook = make_review_hook(AnalystColeadAgent(model=model, prompt="p"),
                                author_provider="anthropic")
    else:  # resolve
        from auto_research import models

        real_resolve = models.resolve

        import sys

        def missing(role):
            # Missing where the review is set up (the chain chose its pair at the link's open, row K6).
            if sys._getframe(1).f_code.co_name == "set_up":
                raise KeyError(role)
            return real_resolve(role)

        monkeypatch.setattr("auto_research.models.resolve", missing)
        hook = make_review_hook(None, author_provider="anthropic")
    from auto_research.harness.loop import HarnessFault

    with pytest.raises(HarnessFault) as raised:
        _cycle(tmp_path, monkeypatch, [[ONE], [SUBMIT], *FINISH], verdicts=[], review_hook=hook)
    cause = raised.value.cause
    assert isinstance(cause, ReviewSetupError) and label in str(cause)
    assert "changeset" not in str(cause)



@pytest.mark.xfail(strict=True, reason="row CS3: COLEAD_REFUNDS and INFRA_REFUNDS are constants in agents/react.py, "
                                       "not orchestration.yaml settings")
def test_the_refunds_a_coding_link_grants_are_settings(tmp_path):
    """Row CS3 (main's ruling 2026-12-16): how many passing co-lead failures, and how many passing CI-pipeline
    infrastructure failures, a coding link refunds before they count are ``orchestration.yaml`` settings
    (``tool_author_colead_refunds``, ``tool_author_infra_refunds``), read at the call: set to 1, the first of
    each is refunded and the second counts, its text naming the setting's number."""
    from types import SimpleNamespace

    from auto_research.agents.react import _colead_failure, _gate_infrastructure_failure
    from auto_research.agents.roles import VerdictUnfiled
    from auto_research.schemas import GateReport
    from auto_research.schemas.merge import CheckResult
    from tests.invariants.drivers import open_run

    def cut() -> VerdictUnfiled:
        return VerdictUnfiled(agent="colead", provider="openai", stop="transient", cause=RuntimeError("cut"))

    gate = GateReport(passed=False, infrastructure="passing", layer_b=[CheckResult(
        name="infrastructure.ci_store", layer="B", passed=False, detail="the throwaway store did not start")])

    async def go():
        async with open_run(tmp_path, config={"tool_author_colead_refunds": 1, "tool_author_infra_refunds": 1}):
            session = SimpleNamespace(colead_refunds=0, infra_refunds=0, submits_used=2)
            reviews = [_colead_failure(cut(), "submit_for_review", chain=object(), session=session) for _ in range(2)]
            gates = [_gate_infrastructure_failure(gate, session) for _ in range(2)]
            return reviews, gates, session

    (first, second), (infra_first, infra_second), session = asyncio.run(go())
    assert first[1] is True and "not counted against your budget" in first[0].text, first[0].text
    assert second[1] is False and "After 1 such failures on this link were not counted" in second[0].text, second
    assert "not counted against your budget" in infra_first.text, infra_first.text
    assert "after 1 such failures on this link were not counted" in infra_second.text, infra_second.text
    assert session.colead_refunds == 1 and session.infra_refunds == 1 and session.submits_used == 1

"""Module small_defects, row 1 (user ruling 2026-12-17, "fix those little defects"; step 7's run 4985c8ca…): what a
coding link's panel reads after a stop. A submission whose verdict the link will never get says why, from the
ledger (``LinkSubmission.unjudged``), never "not judged yet"; a link's brief is read from the holder's own
``author_chain`` call row on the ledger (``GET /api/runs/{id}/links/{link}/brief``), so a compaction that replaced
the call in the holder's session view does not hide it. The ledgers are written through production's monitor with
the shapes and order step 7's ledger holds (seq 1846-1859: a gate passed, then the run's stop recorded the link
stopped before any review; seq 1988: the resume reopened it; seq 499-504: the holder's ``author_chain`` tool call,
its filing line, then the link's open). Quick: no jailed run."""

from __future__ import annotations

import json
from urllib.parse import quote

from tests.test_ui_server_links import BRIEF, GROUP, LINK, TAGS, _fold, _lines, _links, _open_lines
from tests.test_ui_server_security import _client, _signed_in

#: The reason step 7's ledger records on the link's line when the run's stop ends an open link (seq 1859).
RUN_STOP = ("the run was stopped while the link was open; its work is saved and the link is restored at the "
            "resume")


def _stopped(reason: str = RUN_STOP) -> tuple[str, str | None, dict]:
    """The holder's line for a link the run's stop ended (``analyst.tool.link_record``, status ``stopped``)."""
    return ("analyst.tool.link_record", "holder", {"group": GROUP, "brief_id": BRIEF, "link": 1, "tool": "t",
                                                   "status": "stopped", "reason": reason, "submission_cap": 5,
                                                   "submissions_used": 1})


def _reopened() -> list[tuple[str, str | None, dict]]:
    return [("run.resume", None, {}),
            ("pipeline.link.reopen", "holder", {"group": GROUP, "brief_id": BRIEF, "toolkit": "tk",
                                                "outcome": "reopened", "sha": None, "submits_used": 1})]


def _submissions(rows) -> list[tuple]:
    """Each submission as ``(gate, review, unjudged)``; a missing ``unjudged`` (the model before row 1) reads None."""
    (link,) = _links(_fold(rows))
    return [(s.gate, s.review, getattr(s, "unjudged", None)) for s in link.submissions]


def test_a_submission_the_runs_stop_left_unreviewed_says_the_stop_ended_it_and_the_next_is_judged(
        tmp_path, monkeypatch):
    """Step 7's link 2: its second submission passed the gate, then the run's stop ended the link before the co-lead
    judged it; the resume reopened the link and the next submission was judged. The stopped submission keeps no
    verdict and names the stop's reason, through the reopen and the later submissions; the judged one names none."""
    rows = _lines(tmp_path, monkeypatch, *_open_lines(),
                  ("gate.start", "coder", TAGS), ("gate.result", "coder", {**TAGS, "passed": True}),
                  _stopped(), *_reopened(),
                  ("gate.start", "coder", TAGS), ("gate.result", "coder", {**TAGS, "passed": True}),
                  ("review.result", "coder", {**TAGS, "approved": True}))
    assert _submissions(rows) == [("passed", None, RUN_STOP), ("passed", "approved", None)]


def test_a_gate_the_runs_stop_cut_says_the_stop_ended_it(tmp_path, monkeypatch):
    """The stop lands while the CI pipeline runs: no gate verdict will come for that submission (the stop cancels the
    gate, uncharged); it names the stop's reason instead of reading as still running."""
    rows = _lines(tmp_path, monkeypatch, *_open_lines(), ("gate.start", "coder", TAGS), _stopped())
    assert _submissions(rows) == [(None, None, RUN_STOP)]


def test_a_submission_a_parents_stop_left_unreviewed_names_who_stopped_it(tmp_path, monkeypatch):
    """A parent's stop of the holder closes its pipeline (``pipeline.chain.stopped``, ``by`` the parent) with a
    submission past the gate and no review: it names the stop."""
    rows = _lines(tmp_path, monkeypatch, *_open_lines(),
                  ("gate.start", "coder", TAGS), ("gate.result", "coder", {**TAGS, "passed": True}),
                  ("pipeline.chain.stopped", "holder", {"holder": "holder", "by": "parent", "groups": [GROUP],
                                                        "unopened": [], "committed": []}))
    assert _submissions(rows) == [("passed", None, "stopped by parent")]


def test_a_submission_whose_review_ended_without_a_verdict_says_so_when_the_next_starts(tmp_path, monkeypatch):
    """A review that ended without a verdict (step 7's link 3, seq 1546-1610: the co-lead's shell did not start;
    the next submission's gate started with no ``review.result``) will never be judged: once the next submission
    starts, it says the review ended without a verdict."""
    rows = _lines(tmp_path, monkeypatch, *_open_lines(),
                  ("gate.start", "coder", TAGS), ("gate.result", "coder", {**TAGS, "passed": True}),
                  ("gate.start", "coder", TAGS))
    assert _submissions(rows) == [("passed", None, "the review ended without a verdict"), (None, None, None)]


def test_a_submission_left_unreviewed_by_the_links_close_names_the_close(tmp_path, monkeypatch):
    """The link closes uncommitted with a submission past the gate and no review (its last review stage failed):
    the submission names the close's reason, as the link's line records it."""
    reason = "the co-lead review failed: its retries are spent"
    rows = _lines(tmp_path, monkeypatch, *_open_lines(),
                  ("gate.start", "coder", TAGS), ("gate.result", "coder", {**TAGS, "passed": True}),
                  ("analyst.tool.link_record", "holder", {"group": GROUP, "brief_id": BRIEF, "link": 1,
                                                          "status": "failed", "reason": reason}))
    assert _submissions(rows) == [("passed", None, reason)]


def test_a_decided_submission_names_no_reason_when_the_stop_comes(tmp_path, monkeypatch):
    """Guard: a submission the gate rejected (no review is ever run for it) and one the co-lead judged are decided:
    a stop after them leaves them as they were, ``unjudged`` empty; a link still open has no reason either."""
    rows = _lines(tmp_path, monkeypatch, *_open_lines(),
                  ("gate.start", "coder", TAGS), ("gate.result", "coder", {**TAGS, "passed": False,
                                                                           "failing_checks": ["[A] x"]}),
                  ("gate.start", "coder", TAGS), ("gate.result", "coder", {**TAGS, "passed": True}),
                  ("review.result", "coder", {**TAGS, "approved": False, "issues": ["y"]}))
    open_now = _submissions(rows)
    rows = _lines(tmp_path, monkeypatch, _stopped())
    assert open_now == [("rejected", None, None), ("passed", "rejected", None)]
    assert _submissions(rows) == open_now


def test_a_close_with_no_reason_recorded_says_so(tmp_path, monkeypatch):
    """Review F4 (main's ruling): a link's line that records no reason (``units.pipeline`` writes the merge flow's
    ``result.reason``, which can be None) names its status and that no reason was recorded."""
    rows = _lines(tmp_path, monkeypatch, *_open_lines(),
                  ("gate.start", "coder", TAGS), ("gate.result", "coder", {**TAGS, "passed": True}),
                  ("analyst.tool.link_record", "holder", {"group": GROUP, "brief_id": BRIEF, "link": 1,
                                                          "status": "failed", "reason": None}))
    assert _submissions(rows) == [("passed", None, "the link ended (status failed), no reason recorded")]


def test_a_coding_program_that_did_not_start_names_no_reason_of_its_own(tmp_path, monkeypatch):
    """Main's ruling on review F4: the coding program's start failure (``coder.start_failed``) gives a submission no
    reason; the link's own line, when it comes, does."""
    rows = _lines(tmp_path, monkeypatch, *_open_lines(),
                  ("gate.start", "coder", TAGS), ("gate.result", "coder", {**TAGS, "passed": True}),
                  ("coder.start_failed", "coder", {**TAGS, "error": "the binary is missing"}))
    assert _submissions(rows) == [("passed", None, None)]


# -- the link's brief, from the holder's own call row ---------------------------------------------------------

#: Two briefs filed by one ``author_chain`` call, as the holder's ``tool_call`` row records its arguments (a JSON
#: string, ``harness.loop``'s ``TOOL_CALL_EVENT``).
FILED = [{"proposed_tool_name": "cube", "science_context": "first brief", "expected_behavior": "makes a cube"},
         {"proposed_tool_name": "fit", "science_context": "second brief", "expected_behavior": "fits a line"}]
CALL = "toolu_01Tadbzb3"


def _filed_call(links: list[dict] = FILED) -> list[tuple[str, str | None, dict]]:
    """The holder's ``author_chain`` call (its tool-call row, then the filing line), as step 7's seq 499-500."""
    return [("unit.spawn", "holder", {"instance": "holder", "definition": "analyst", "parent": None, "call": None}),
            ("analyst.brief.tool_call", "holder", {"iteration": 3, "tool": "author_chain", "tool_call_id": CALL,
                                                   "args": json.dumps({"links": links, "rationale": "r"},
                                                                      sort_keys=True)}),
            ("pipeline.chain.filing", "holder", {"call": CALL, "first": 1})]


def _brief(link: str) -> tuple[int, dict]:
    from tests.test_ui_server_launch_nav import RID

    answer = _signed_in(_client()).get(f"/api/runs/{RID}/links/{quote(link, safe='')}/brief")
    return answer.status_code, answer.json()


def test_a_links_brief_is_read_from_the_holders_author_chain_call_row(tmp_path, monkeypatch):
    """Step 7's link 1: the holder's session view no longer holds its ``author_chain`` call (its turn was compacted),
    the ledger does. The route answers the item of that call's ``links`` the link's brief id names (the second link
    of the call is ``spec2``, index 1), the call and the index, from the ledger alone (no holder turn is written
    here, so no session holds the call)."""
    group = f"holder/{CALL}.2"
    _lines(tmp_path, monkeypatch, *_filed_call(),
           ("pipeline.link.open", "holder", {"group": group, "brief_id": "spec2", "toolkit": "tk", "coder": "m"}))
    status, body = _brief(f"{group}#spec2")
    assert status == 200, body
    assert (body["call"], body["index"], body["brief"]) == (CALL, 1, FILED[1])


def test_a_link_no_filing_names_has_no_brief_and_an_unknown_link_is_absent(tmp_path, monkeypatch):
    """A link whose group no filing names answers no call and no brief (the web says no filing names the link); a
    link the ledger does not hold is a 404, as its activity is."""
    _lines(tmp_path, monkeypatch, *_filed_call(),
           ("pipeline.link.open", "holder", {"group": "holder/call_z9", "brief_id": "spec1", "toolkit": "tk"}))
    status, body = _brief("holder/call_z9#spec1")
    assert status == 200 and (body["call"], body["index"], body["brief"]) == (None, None, None), body
    assert _brief(LINK)[0] == 404

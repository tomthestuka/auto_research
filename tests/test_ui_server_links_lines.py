"""Module ui_launch_nav, review fixes of the link rows (K1, K2, W7): what a coding link's entity and activity read from
the lines the pipeline records across turns, restarts and sessions. The ledgers are written through production's
monitor with the lines' shapes and order the pipeline writes them (``units.pipeline``, ``sandbox.merge_flow``); the
co-lead's numbering is checked against production's own function. Quick: no jailed run (``test_ui_server_links``
drives a whole chain)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import pytest

from tests.test_ui_server_links import BRIEF, GROUP, LINK, TAGS, _fold, _links, _lines, _open_lines
from tests.test_ui_server_security import _client, _signed_in

#: The second turn's link of the holder: the chain's briefs are numbered again from 1 in a new turn, the group
#: is named by the new turn's call.
GROUP2 = "holder/c9_0"
TAGS2 = {"group": GROUP2, "brief_id": BRIEF, "link": 1}


def _second_link() -> list[tuple[str, str | None, dict]]:
    return [("pipeline.link.open", "holder", {"group": GROUP2, "brief_id": BRIEF, "toolkit": "tk", "coder": "m"}),
            ("unit.spawn", "holder_l2_colead", {"instance": "holder_l2_colead", "definition": "colead",
                                                "parent": "holder", "call": None}),
            ("coder.session_start", "coder", {**TAGS2, "tool": "u"})]


# ── F1: a link's number and co-lead across the holder's turns ────────────────────────────────────────

def test_a_holders_links_of_two_turns_are_numbered_across_the_run_each_with_its_own_colead(tmp_path, monkeypatch):
    """A holder opens one link in each of two turns (each turn's coder session says ``link 1``): the person sees
    links 1 and 2, each nesting the co-lead production opened for it (``holder_l1_colead``, ``holder_l2_colead``); each link's spend
    is its own coder's calls (they name the turn's own ``link`` 1)."""
    rows = _lines(tmp_path, monkeypatch, *_open_lines(),
                  ("unit.spawn", "holder_l1_colead", {"instance": "holder_l1_colead", "definition": "colead",
                                                      "parent": "holder", "call": None}),
                  *_second_link(),
                  *[("cost.call", None, {"instance": "holder", "role": "coder", "total_cost_usd": cost, **tags})
                    for cost, tags in ((0.25, TAGS), (0.5, TAGS2))])
    snapshot = _fold(rows)
    links = _links(snapshot)
    assert [(link.number, link.colead) for link in links] == [(1, "holder_l1_colead"), (2, "holder_l2_colead")]
    assert [link.cost_usd for link in links] == [0.25, 0.5]  # a coder call names its turn's `link`, not the number shown
    nested = {e.data.instance: e.data.link for e in snapshot if e.type == "unit" and e.data.kind == "colead"}
    assert nested == {"holder_l1_colead": links[0].id, "holder_l2_colead": links[1].id}


def test_a_links_number_is_what_productions_colead_numbering_gives_its_group(tmp_path, monkeypatch):
    """The fold names a link's co-lead by the number production's ``Chain._open_colead`` computes from the
    ledger (the holder's ``pipeline.link.open`` lines, run-wide): the same for the groups written, and for a group
    whose line is not written yet; another holder's links are not counted."""
    from auto_research.monitor import RunMonitor
    from auto_research.units import pipeline as production
    from auto_research.units.unit import Unit
    from tests.test_ui_server_launch_nav import _ledger

    group3 = "holder/c11_0"
    rows = _lines(tmp_path, monkeypatch, *_open_lines(), *_second_link(),
                  ("pipeline.link.open", "other", {"group": "other/c1_0", "brief_id": BRIEF, "toolkit": "tk"}))
    ledger = _ledger(tmp_path, monkeypatch)
    asked: dict[str, int] = {}

    async def open_link_colead(*, number: int, **_: Any) -> object:
        asked["number"] = number
        return object()

    monkeypatch.setattr("auto_research.units.colead.open_link_colead", open_link_colead)
    monkeypatch.setattr(production, "pipeline_target", lambda lead: None)
    lead = SimpleNamespace(agent_key="holder", role="holder",
                           monitor=RunMonitor(run_id=ledger.parent.name, jsonl_path=ledger))
    lead._ledger_rows = lambda: Unit._ledger_rows(lead)
    pipeline = object.__new__(production.Chain)
    pipeline.lead, pipeline.run, pipeline.worktree_base = lead, None, tmp_path
    layout = SimpleNamespace(colead=SimpleNamespace(config=SimpleNamespace(name="m")),
                             coder=SimpleNamespace(provider="p"))

    def number_of(group: str) -> int:
        asyncio.run(pipeline._open_colead(group, layout))
        return asked["number"]

    produced = {group: number_of(group) for group in (GROUP, GROUP2, group3)}
    rows = _lines(tmp_path, monkeypatch, ("pipeline.link.open", "holder", {"group": group3, "brief_id": "spec2",
                                                                          "toolkit": "tk"}))
    ours = {link.id.split("#")[0]: link.number for link in _links(_fold(rows))}
    assert ours == {**produced, "other/c1_0": 1} and sorted(produced.values()) == [1, 2, 3]


# ── F3: a tool result joins a use of its own session ─────────────────────────────────────────────────

def _activity(tmp_path, monkeypatch, *lines: tuple[str, str | None, dict], after: int | None = None) -> list[dict]:
    from tests.test_ui_server_launch_nav import RID

    _lines(tmp_path, monkeypatch, *lines)
    query = "" if after is None else f"?after={after}"
    answer = _signed_in(_client()).get(f"/api/runs/{RID}/links/{quote(LINK, safe='')}/activity{query}")
    assert answer.status_code == 200, answer.text
    return answer.json()["entries"]


@pytest.mark.parametrize("restart", ["coder.session_start", "pipeline.link.reopen"], ids=["session", "reopen"])
def test_a_tool_use_left_unanswered_by_a_stop_takes_no_result_of_the_restored_session(restart, tmp_path, monkeypatch):
    """The coder's tool the stop cut writes no result; the restored session's first result is its own tool's, not
    the cut one's (the pairing is in order within a session)."""
    entries = _activity(
        tmp_path, monkeypatch, *_open_lines(),
        ("coder.tool_use", "coder", {**TAGS, "tool": "Bash", "input": "sleep 100"}),
        (restart, "coder", {**TAGS, "tool": "t", "toolkit": "tk", "outcome": "reopened"}),
        ("coder.tool_use", "coder", {**TAGS, "tool": "Read", "input": "a.py"}),
        ("coder.tool_result", "coder", {**TAGS, "text": "contents of a.py"}))
    assert [(e["tool"], e["result"]) for e in entries] == [("Bash", None), ("Read", "contents of a.py")]


def test_a_result_is_shown_against_the_call_its_id_names_though_an_earlier_call_stayed_unanswered(tmp_path, monkeypatch):
    """Row R3 (module ui_launch_nav): an interrupted call before an answered one, in one session; the result
    carries its call's id, so it is shown against that call and the first stays without one. A line pair
    without ids (a ledger written before) keeps the pairing in order."""
    entries = _activity(
        tmp_path, monkeypatch, *_open_lines(),
        ("coder.tool_use", "coder", {**TAGS, "id": "c1", "tool": "Bash", "input": "sleep 100"}),
        ("coder.tool_use", "coder", {**TAGS, "id": "c2", "tool": "Read", "input": "a.py"}),
        ("coder.tool_result", "coder", {**TAGS, "tool_use_id": "c2", "text": "contents of a.py"}),
        ("coder.tool_use", "coder", {**TAGS, "tool": "Grep", "input": "x"}),
        ("coder.tool_result", "coder", {**TAGS, "text": "found x"}))
    assert [(e["tool"], e["result"]) for e in entries] == [
        ("Bash", None), ("Read", "contents of a.py"), ("Grep", "found x")]


# ── F4: the landing again of a restored link is its approved submission ──────────────────────────────

def _approved_submission() -> list[tuple[str, str | None, dict]]:
    return [*_open_lines(), ("gate.start", "coder", TAGS),
            ("gate.result", "coder", {**TAGS, "passed": True}),
            ("review.result", "coder", {**TAGS, "approved": True})]


def _regate() -> list[tuple[str, str | None, dict]]:
    """What a restart of a link that waited in the merge queue writes (``Pipeline._land_again``): the CI pipeline
    runs again on the restored tree, the commit lands, then the restore's own line."""
    return [("run.resume", None, {}), ("gate.start", "coder", TAGS), ("gate.result", "coder", {**TAGS, "passed": True}),
            ("commit", "coder", {**TAGS, "commit_sha": "abc123"}),
            ("pipeline.link.reopen", "holder", {"group": GROUP, "brief_id": BRIEF, "toolkit": "tk",
                                                "outcome": "landed", "sha": None})]


def test_a_link_landing_again_after_a_restart_keeps_its_one_approved_submission(tmp_path, monkeypatch):
    """The gate that runs again on a restored link's tree is its submission's gate, not a second submission
    (it is judged at the restart, before the restore's line): one submission, gate passed, review approved, at
    every step of the stream."""
    rows = _lines(tmp_path, monkeypatch, *_approved_submission(), *_regate())
    from ui.server.fold import RunView

    view = RunView(segments=lambda text: [], alive=False)
    approved = [row["event"] for row in rows].index("review.result")
    seen = []
    for number, row in enumerate(rows):
        view.apply([row])
        if number >= approved:
            seen += [([(s.gate, s.review) for s in link.submissions], link.status) for link in _links(view.snapshot())]
    assert all(shown == [("passed", "approved")] for shown, _ in seen)
    assert seen[-1][1] == "committed" and len(seen) == len(rows) - approved


def test_a_gate_after_the_restore_line_is_a_new_submission_of_the_driven_coder(tmp_path, monkeypatch):
    """A link restored to go on (its coder driven again) opens its next submission at its next gate."""
    rows = _lines(tmp_path, monkeypatch, *_approved_submission(), ("run.resume", None, {}),
                  ("pipeline.link.reopen", "holder", {"group": GROUP, "brief_id": BRIEF, "toolkit": "tk",
                                                      "outcome": "reopened", "sha": None}),
                  ("gate.start", "coder", TAGS), ("gate.result", "coder", {**TAGS, "passed": False}))
    (link,) = _links(_fold(rows))
    assert [(s.gate, s.review) for s in link.submissions] == [("passed", "approved"), ("rejected", None)]


# ── F7, W7: what the web refetches by, and which brief is a link's ───────────────────────────────────

def test_a_links_last_seq_is_its_latest_coder_line_and_each_coder_line_updates_it(tmp_path, monkeypatch):
    """The web refetches a link's activity exactly when ``last_seq`` moved: every coder line of the link (a text, a
    tool use, a result) sends the link, and another link's line does not move it."""
    from ui.server.fold import RunView

    rows = _lines(tmp_path, monkeypatch, *_open_lines(),
                  ("coder.text", "coder", {**TAGS, "text": "plan"}),
                  ("coder.tool_use", "coder", {**TAGS, "tool": "Bash", "input": "ls"}),
                  ("coder.tool_result", "coder", {**TAGS, "text": "x"}),
                  ("coder.text", "coder", {**TAGS2, "text": "elsewhere"}))
    view = RunView(segments=lambda text: [], alive=False)
    sent = {row["sequence"]: [e.data for e in view.apply([row]) if e.type == "link"] for row in rows}
    coder = [row["sequence"] for row in rows if row["event"] in ("coder.text", "coder.tool_use", "coder.tool_result")
             and row["data"]["group"] == GROUP]
    assert [sent[seq][0].last_seq for seq in coder] == coder
    assert sent[rows[-1]["sequence"]] == [] and _links(view.snapshot())[0].last_seq == coder[-1]


def test_activity_after_a_sequence_returns_the_entries_written_or_completed_after_it(tmp_path, monkeypatch):
    """``?after=<seq>``: an entry written after it, and an earlier tool use whose result was written after it (its
    result is news); the others are not sent again."""
    lines = [*_open_lines(), ("coder.text", "coder", {**TAGS, "text": "plan"}),
             ("coder.tool_use", "coder", {**TAGS, "tool": "Bash", "input": "ls"}),
             ("coder.text", "coder", {**TAGS, "text": "waiting"}),
             ("coder.tool_result", "coder", {**TAGS, "text": "out"}),
             ("coder.tool_use", "coder", {**TAGS, "tool": "Read", "input": "a"})]
    everything = _activity(tmp_path, monkeypatch, *lines)
    assert [e["seq"] for e in everything] == sorted(e["seq"] for e in everything) and len(everything) == 4
    plan, bash, waiting, read = everything
    from tests.test_ui_server_launch_nav import RID

    def after(seq: int) -> list[str]:
        answer = _signed_in(_client()).get(f"/api/runs/{RID}/links/{quote(LINK, safe='')}/activity?after={seq}")
        return [e["tool"] or e["text"] for e in answer.json()["entries"]]

    assert after(0) == ["plan", "Bash", "waiting", "Read"]
    assert after(waiting["seq"]) == ["Bash", "Read"]  # Bash's result came after `waiting`
    assert after(read["seq"] - 1) == ["Read"]
    assert after(read["seq"]) == []


def _filed(call: str, first: int) -> tuple[str, str | None, dict]:
    return ("pipeline.chain.filing", "holder", {"call": call, "first": first})


def test_a_link_names_the_author_chain_call_that_filed_it_and_its_place_in_that_call(tmp_path, monkeypatch):
    """The holder's ``author_chain`` call id and the brief's index in its ``links`` list (the brief id's number
    less the number the call's first brief took, from the filing line): two calls of one turn, the second's briefs
    numbered on from the first's."""
    def opened(group: str, brief: str) -> tuple[str, str | None, dict]:
        return ("pipeline.link.open", "holder", {"group": group, "brief_id": brief, "toolkit": "tk"})

    rows = _lines(tmp_path, monkeypatch,
                  ("unit.spawn", "holder", {"instance": "holder", "definition": "analyst", "parent": None, "call": None}),
                  _filed("call_a1", 1), opened("holder/call_a1", "spec1"), opened("holder/call_a1.2", "spec2"),
                  _filed("toolu/B 2", 3), opened("holder/toolu_B_2", "spec3"),
                  opened("holder/call_z9", "spec1"))
    assert [(link.call, link.brief_index) for link in _links(_fold(rows))] == [
        ("call_a1", 0), ("call_a1", 1), ("toolu/B 2", 0), (None, None)]


def test_the_folds_copies_of_the_pipelines_names_are_productions():
    """Guard: the group's segment of a call id is production's ``merge_queue.link_name``; the filing line's name is
    the pipeline's."""
    from auto_research.sandbox.merge_queue import link_name
    from auto_research.units.pipeline import FILING_EVENT
    from ui.server import fold

    assert fold.FILING_EVENT == FILING_EVENT
    for call in ("call_a1", "toolu/B 2", "..x..", "", "é" * 3, "a" * 200):
        assert fold._segment(call) == link_name(call)

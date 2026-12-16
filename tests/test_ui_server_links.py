"""Module ui_launch_nav, rows K1 and K2 (``tmp_plan_module_ui_launch_nav.md``; user report 4, main's rulings
2026-12-16): a coding link is one entity of the run's view, under its holder, holding its coder, its CI and its
co-lead; the co-lead is nested under its link (production's parent pointer unchanged); a link's coder activity is
read by its own route. The ledgers are production's: one coding link of the freeze suite's lead driven to its end
(``tests.invariants.drivers.run_chain``: the real gate in the jail, the real review hook and commit; faked only
the author process and the co-lead's provider network). Slow: a jailed CI run per chain."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from tests.invariants import drivers as d
from tests.test_ui_server_security import _client, _signed_in

pytestmark = pytest.mark.slow


def _fold(rows):
    from ui.server.fold import RunView

    view = RunView(segments=lambda text: [], alive=False)
    view.apply(rows)
    return view.snapshot()


def _links(events) -> list[Any]:
    return [e.data for e in events if e.type == "link"]


def _chain(tmp_path, **options) -> tuple[Any, list[dict]]:
    chain = asyncio.run(d.run_chain(tmp_path, **options))
    return chain, chain.run.ledger_events()


def _opened(rows) -> dict:
    (opened,) = [r["data"] for r in rows if r["event"] == "pipeline.link.open"]
    return opened


@pytest.mark.xfail(strict=True, reason="row K1: a committed link is one link entity under its holder")
def test_k1_a_committed_link_is_one_link_under_its_holder_with_its_verdicts_and_commit(tmp_path):
    """The approved chain: one link, id ``<group>#<brief_id>``, under the lead, number 1, the tool its brief
    names, its coder's member, status committed, one submission (gate passed, review approved), the commit's
    sha; its spend not recorded (main's call 3, until row R2); the link's co-lead unit names the link."""
    chain, rows = _chain(tmp_path)
    opened = _opened(rows)
    (commit,) = chain.lead.commits()
    (holder,) = {r["actor"] for r in rows if r["event"] == "pipeline.link.open"}  # the lead's instance, not its role
    snapshot = _fold(rows)
    (link,) = _links(snapshot)
    assert link.id == f"{opened['group']}#{opened['brief_id']}"
    assert (link.holder, link.number, link.tool, link.coder) == (holder, 1, d.NEW_TOOL, opened["coder"])
    assert link.status == "committed" and link.commit == commit["commit_sha"]
    assert [(s.gate, s.review) for s in link.submissions] == [("passed", "approved")]
    assert link.cost_usd is None
    coleads = [e.data for e in snapshot if e.type == "unit" and e.data.kind == "colead"]
    assert coleads and all(u.link == link.id and u.parent == holder for u in coleads)


@pytest.mark.xfail(strict=True, reason="row K1: each submission's verdicts, a link closed uncommitted")
@pytest.mark.parametrize(("passing", "approved", "verdicts"), [
    pytest.param(False, None, [("rejected", None)], id="gate-fails"),
    pytest.param(True, False, [("passed", "rejected")], id="colead-rejects"),
])
def test_k1_a_link_closed_without_a_commit_shows_each_submissions_verdicts(passing, approved, verdicts, tmp_path):
    """One submission at a cap of one (the lead's second ``submit_for_review`` meets a closed link and the pipeline
    records no line for it): its gate verdict (a rejection naming its failing checks) and its co-lead verdict (none
    when the gate rejected; a rejection naming its issues); the link closed, no commit."""
    _, rows = _chain(tmp_path, passing=passing, approved=approved)
    (link,) = _links(_fold(rows))
    assert [(s.gate, s.review) for s in link.submissions] == verdicts
    assert link.status == "closed" and link.commit is None
    for submission in link.submissions:
        assert bool(submission.failing) == (submission.gate == "rejected")
        assert bool(submission.issues) == (submission.review == "rejected")


@pytest.mark.xfail(strict=True, reason="row K2: a link's coder activity by its own route")
def test_k2_a_links_activity_is_its_coders_lines_in_order_and_an_unknown_link_is_404(tmp_path, monkeypatch):
    """``GET /api/runs/{id}/links/{link}/activity``: the coder's own lines of that link (its texts and tool
    uses), in ledger order, each with its ledger sequence; another link's id, or none, is 404."""
    from urllib.parse import quote

    from auto_research.env import RUNTIME_DIR_ENV

    chain, rows = _chain(tmp_path)
    monkeypatch.setenv(RUNTIME_DIR_ENV, str(chain.run.ledger.parents[2]))  # the run's own runtime folder
    opened = _opened(rows)
    link = f"{opened['group']}#{opened['brief_id']}"
    mine = [r["sequence"] for r in rows if r["event"] in ("coder.text", "coder.tool_use")
            and (r.get("data") or {}).get("group") == opened["group"]]
    assert mine, "premise: the coder wrote lines for its link"
    app = _signed_in(_client())
    answer = app.get(f"/api/runs/{chain.run.run_id}/links/{quote(link, safe='')}/activity")
    assert answer.status_code == 200, answer.text
    seqs = [entry["seq"] for entry in answer.json()["entries"]]
    assert seqs == sorted(seqs) and set(seqs) <= set(mine) and seqs[0] == mine[0]
    unknown = app.get(f"/api/runs/{chain.run.run_id}/links/{quote(opened['group'] + '#spec9', safe='')}/activity")
    assert unknown.status_code == 404


@pytest.mark.xfail(strict=True, reason="row K1: the fold names a link's co-lead as production does")
def test_k1_the_coleads_name_is_productions():
    """The fold nests a co-lead under its link by production's instance name for it
    (``units.colead.colead_instance``)."""
    from auto_research.units.colead import colead_instance
    from ui.server import fold

    assert fold.colead_of("analyst_lead", 2) == colead_instance("analyst_lead", 2)


# ── what the fold reads beyond the chain's one approved link (written through production's monitor) ──

GROUP, BRIEF = "holder/c1_0", "spec1"
LINK = f"{GROUP}#{BRIEF}"
TAGS = {"group": GROUP, "brief_id": BRIEF, "link": 1}


def _lines(tmp_path, monkeypatch, *lines: tuple[str, str | None, dict]) -> list[dict]:
    from tests.test_ui_server_launch_nav import _ledger, _write

    return _write(_ledger(tmp_path, monkeypatch), list(lines))


def _open_lines(holder: str = "holder") -> list[tuple[str, str | None, dict]]:
    return [("unit.spawn", holder, {"instance": holder, "definition": "analyst", "parent": None, "call": None}),
            ("pipeline.link.open", holder, {"group": GROUP, "brief_id": BRIEF, "toolkit": "tk", "coder": "m"}),
            ("coder.session_start", "coder", {**TAGS, "tool": "t"})]


def test_k1_a_links_status_follows_the_lines_of_its_chain(tmp_path):
    """The approved chain's rows folded one at a time: the link is coding, checking while the gate runs,
    reviewing once the gate passed, committed at the commit; its co-lead unit names it once the link has its number."""
    from ui.server.fold import RunView

    _, rows = _chain(tmp_path)
    view = RunView(segments=lambda text: [], alive=False)
    seen, after = [], {}
    for row in rows:
        view.apply([row])
        status = [e.data.status for e in view.snapshot() if e.type == "link"]
        if status and (not seen or seen[-1] != status[0]):
            seen.append(status[0])
        if status:
            after[row["event"]] = status[0]
    assert seen == ["coding", "checking", "reviewing", "committed"]
    assert (after["gate.start"], after["gate.result"], after["review.result"]) == ("checking", "reviewing", "reviewing")



def test_k1_a_stopped_chain_stops_its_open_links_and_a_restored_session_reopens_one(tmp_path, monkeypatch):
    """``pipeline.chain.stopped`` names the groups it closed; the link's session started again at a resume is the
    same link (its number kept), coding again."""
    rows = _lines(tmp_path, monkeypatch, *_open_lines(), ("pipeline.chain.stopped", "holder",
                                                      {"holder": "holder", "by": "reviewer", "groups": [GROUP]}))
    (link,) = _links(_fold(rows))
    assert (link.status, link.number, link.colead) == ("stopped", 1, "holder_l1_colead")
    rows = _lines(tmp_path, monkeypatch, ("coder.session_start", "coder", {**TAGS, "tool": "t"}))
    (link,) = _links(_fold(rows))
    assert (link.status, link.number) == ("coding", 1)


def test_k1_a_coders_start_failure_is_a_failed_link_and_no_later_close_changes_it(tmp_path, monkeypatch):
    rows = _lines(tmp_path, monkeypatch, *_open_lines(), ("coder.start_failed", "coder", {**TAGS, "error": "no"}),
                  ("analyst.tool.link_record", "holder", {**TAGS, "status": "failed", "commit_sha": None}))
    (link,) = _links(_fold(rows))
    assert link.status == "failed" and link.commit is None


def test_k1_a_links_spend_is_the_coder_calls_naming_its_group_and_link(tmp_path, monkeypatch):
    """Row R2 books each coder call with its ``group`` and ``link``: the link sums its own; a call of another
    link, one of the holder's own role, or a call naming none (today's ledgers) is not its; no booked call: None."""
    def call(cost: float, **tags: object) -> tuple[str, None, dict]:
        return ("cost.call", None, {"instance": "holder", "role": "coder", "total_cost_usd": cost, **tags})

    rows = _lines(tmp_path, monkeypatch, *_open_lines(), call(0.5))
    assert _links(_fold(rows))[0].cost_usd is None
    rows = _lines(tmp_path, monkeypatch, call(0.25, group=GROUP, link=1), call(0.5, group=GROUP, link=1),
                  call(7.0, group="holder/c1_1", link=2),
                  ("cost.call", None, {"instance": "holder", "role": "analyst", "total_cost_usd": 9.0, **TAGS}))
    assert _links(_fold(rows))[0].cost_usd == pytest.approx(0.75)


def test_k2_a_tools_result_joins_its_use_in_the_order_the_runtime_wrote_them(tmp_path, monkeypatch):
    """The Claude runtime writes a tool's result as a line of its own after the use; the Codex runtime's use holds
    its output. Each result joins the oldest use still without one; another link's lines and the run's other
    lines are not the link's."""
    from urllib.parse import quote

    _lines(tmp_path, monkeypatch, *_open_lines(),
           ("coder.text", "coder", {**TAGS, "text": "plan"}),
           ("coder.tool_use", "coder", {**TAGS, "tool": "Read", "input": "{\"p\": 1}"}),
           ("coder.tool_use", "coder", {**TAGS, "tool": "Bash", "input": "ls"}),
           ("coder.tool_result", "coder", {**TAGS, "is_error": False, "text": "one"}),
           ("coder.tool_result", "coder", {**TAGS, "is_error": True, "text": "two"}),
           ("coder.tool_use", "coder", {**TAGS, "tool": "commandExecution", "input": "pwd", "text": "/w"}),
           ("coder.text", "coder", {"group": "holder/c1_1", "brief_id": "spec2", "link": 2, "text": "other"}))
    from auto_research import run_access

    run_id = next(iter(run_access.runs())).id
    answer = _signed_in(_client()).get(f"/api/runs/{run_id}/links/{quote(LINK, safe='')}/activity")
    assert answer.status_code == 200, answer.text
    assert [(e["kind"], e["tool"], e["input"], e["result"], e["is_error"], e["text"])
            for e in answer.json()["entries"]] == [
        ("text", None, None, None, None, "plan"), ("tool", "Read", '{"p": 1}', "one", False, None),
        ("tool", "Bash", "ls", "two", True, None), ("tool", "commandExecution", "pwd", "/w", None, None)]


def test_k1_two_links_are_two_entities_of_the_stream(tmp_path, monkeypatch):
    """The stream tells updates of one entity from another by ``_key`` (the re-send drops what it repeats): two
    links of one holder are two keys."""
    from ui.server import stream

    other = {"group": "holder/c1_1", "brief_id": "spec2", "link": 2}
    rows = _lines(tmp_path, monkeypatch, *_open_lines(), ("pipeline.link.open", "holder", {**other, "toolkit": "tk"}),
                  ("coder.session_start", "coder", {**other, "tool": "u"}))
    events = [e for e in _fold(rows) if e.type == "link"]
    assert len(events) == 2 and len({stream._key(e) for e in events}) == 2

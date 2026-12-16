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
    snapshot = _fold(rows)
    (link,) = _links(snapshot)
    assert link.id == f"{opened['group']}#{opened['brief_id']}"
    assert (link.holder, link.number, link.tool, link.coder) == ("lead", 1, d.NEW_TOOL, opened["coder"])
    assert link.status == "committed" and link.commit == commit["commit_sha"]
    assert [(s.gate, s.review) for s in link.submissions] == [("passed", "approved")]
    assert link.cost_usd is None
    coleads = [e.data for e in snapshot if e.type == "unit" and e.data.kind == "colead"]
    assert coleads and all(u.link == link.id and u.parent == "lead" for u in coleads)


@pytest.mark.xfail(strict=True, reason="row K1: each submission's verdicts, a link closed uncommitted")
@pytest.mark.parametrize(("passing", "approved", "verdicts"), [
    pytest.param(False, None, [("rejected", None), ("rejected", None)], id="gate-fails"),
    pytest.param(True, False, [("passed", "rejected"), ("passed", "rejected")], id="colead-rejects"),
])
def test_k1_a_link_closed_without_a_commit_shows_each_submissions_verdicts(passing, approved, verdicts, tmp_path):
    """Two submissions at a cap of one: each with its gate verdict (a rejection naming its failing checks) and its
    co-lead verdict (none when the gate rejected; a rejection naming its issues); the link closed, no commit."""
    _, rows = _chain(tmp_path, passing=passing, approved=approved)
    (link,) = _links(_fold(rows))
    assert [(s.gate, s.review) for s in link.submissions] == verdicts
    assert link.status == "closed" and link.commit is None
    for submission in link.submissions:
        assert bool(submission.failing) == (submission.gate == "rejected")
        assert bool(submission.issues) == (submission.review == "rejected")


@pytest.mark.xfail(strict=True, reason="row K2: a link's coder activity by its own route")
def test_k2_a_links_activity_is_its_coders_lines_in_order_and_an_unknown_link_is_404(tmp_path):
    """``GET /api/runs/{id}/links/{link}/activity``: the coder's own lines of that link (its texts and tool
    uses), in ledger order, each with its ledger sequence; another link's id, or none, is 404."""
    from urllib.parse import quote

    chain, rows = _chain(tmp_path)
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

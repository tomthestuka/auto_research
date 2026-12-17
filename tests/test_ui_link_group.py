"""Module small_defects row 2 in a real browser (user ruling 2026-12-17): step 7's map drew ten coding links under
``analyst_lead`` in one row, every node too small to read. A holder's links fold into one group node; with it folded
the map fits at 1440 and 1024 px wide with every node at least as wide as the compact node (``RUN_NODE_SIZE``,
196 px), so every label reads; a click on the group expands it into the links and a second click folds it back.
Production's UI app (``tests/ui_e2e.site(None)``) over a ledger production's monitor writes with the lines' shapes
step 7's ledger holds (``pipeline.link.open``, the co-lead's ``unit.spawn``, ``coder.session_start``, the holder's
``analyst.tool.link_record``); the run's process is production's lock held by a process of its own. Slow."""

from __future__ import annotations

import re

import pytest

from tests.test_ui_launch_nav import _off_thread
from tests.test_ui_server_launch_nav import _ledger, _write
from tests.ui_e2e import browser, site  # noqa: F401 (the fixture)
from tests.ui_server_runs import run_process

pytestmark = pytest.mark.slow

RID = "browser-link-group-run"
#: The run map's compact node width (``ui/web/src/map/layout.ts`` ``RUN_NODE_SIZE``), the width a label is drawn for.
COMPACT_NODE_PX = 196
#: Ten links, as step 7's analyst_lead held: nine committed, one closed.
LINKS = 10


def _ten_links(path) -> None:
    lines = [
        ("unit.spawn", "reviewer", {"instance": "reviewer", "definition": "reviewer", "parent": None, "call": None}),
        ("unit.spawn", "analyst_lead", {"instance": "analyst_lead", "definition": "analyst", "parent": "reviewer",
                                        "call": None}),
        ("unit.spawn", "a1", {"instance": "a1", "definition": "analyst", "parent": "analyst_lead", "call": "c0"}),
        ("run.start", None, {"request": {"question": "Is the angle rotating with energy?"}, "ledger_format": 7,
                             "human_attended": True, "human_channel": "ui"}),
    ]
    for n in range(1, LINKS + 1):
        group, tags = f"analyst_lead/toolu_{n:02d}", {"group": f"analyst_lead/toolu_{n:02d}", "brief_id": f"spec{n}"}
        lines += [
            ("pipeline.link.open", "analyst_lead", {**tags, "toolkit": "research_toolkit", "coder": "deepseek-flash"}),
            ("unit.spawn", f"analyst_lead_l{n}_colead", {"instance": f"analyst_lead_l{n}_colead", "definition": "colead",
                                                         "parent": "analyst_lead", "call": group}),
            ("coder.session_start", "coder", {**tags, "link": 1, "tool": f"tool_{n}"}),
            ("analyst.tool.link_record", "analyst_lead",
             {**tags, "link": 1, "tool": f"tool_{n}", "status": "committed" if n < LINKS else "failed",
              "commit_sha": f"{n:040d}" if n < LINKS else None,
              "reason": "gate-pass and co-lead review-pass" if n < LINKS else "submissions spent"}),
        ]
    _off_thread(_write, path, lines)


@pytest.mark.xfail(strict=True, reason="small_defects row 2: a holder's coding links fold into one group node")
@pytest.mark.parametrize("width,height", [(1440, 900), (1024, 768)])
def test_a_holders_ten_links_fold_into_one_group_and_every_node_reads(width, height, tmp_path, monkeypatch, browser):
    """Folded: one group node "10 coding links" saying "9 committed, 1 closed", no link node, and every node drawn at
    least as wide as the compact node. Expanded by a click: the ten links; folded back by a second click."""
    path = _ledger(tmp_path, monkeypatch, RID)
    _ten_links(path)
    with run_process(RID), site(None) as ui:
        page = ui.open(browser, f"/runs/{RID}")
        page.set_viewport_size({"width": width, "height": height})
        team = page.get_by_role("region", name="Team map")
        group = team.get_by_role("button", name=re.compile(r"^10 coding links"))
        group.wait_for()
        assert "9 committed, 1 closed" in group.inner_text()
        assert team.get_by_role("button", name=re.compile(r"^link \d+ ·")).count() == 0
        page.wait_for_timeout(400)  # the map's fit animates (React Flow's fitView duration)
        widths = page.evaluate("() => [...document.querySelectorAll('.react-flow__node')]"
                               ".map(n => [n.textContent.slice(0, 30), n.getBoundingClientRect().width])")
        assert widths and all(w >= COMPACT_NODE_PX - 0.5 for _, w in widths), widths
        group.click()
        team.get_by_role("button", name=re.compile(r"^link 10 · tool_10")).wait_for()
        assert team.get_by_role("button", name=re.compile(r"^link \d+ ·")).count() == LINKS
        team.get_by_role("button", name=re.compile(r"^10 coding links")).click()
        team.get_by_role("button", name=re.compile(r"^link 1 · tool_1\b")).wait_for(state="detached")

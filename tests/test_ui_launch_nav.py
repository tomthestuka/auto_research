"""Module ui_launch_nav in a real browser (``tmp_plan_module_ui_launch_nav.md``; the user's reports of 2026-12-16):
the way back from an agent's panel at 1024 and 1440 px (N1, N2), a wide notice kept inside the dock (N5), the
agent panel drawn above everything of the dock and resized by its handle (P1, report 6), and a launching run shown
from its first moment (L3). Production's UI app (``tests/ui_e2e.site(None)``: no backend, no store) over ledgers
production's monitor writes in the test's runtime folder; a run's process is production's lock held by a process
of its own (``ui_server_runs.run_process``). Playwright's Chromium (``tests/ui_e2e.browser``). Slow."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

import pytest

from tests.test_ui_server_launch_nav import CHECKS, _checklist, _ledger, _write
from tests.ui_e2e import browser, site  # noqa: F401 (the fixture)
from tests.ui_server_runs import run_process

pytestmark = pytest.mark.slow

RID = "browser-nav-run"
#: A /status reply as wide as the step-7 run's (a fixed-width table): wider than any dock.
WIDE_REPLY = "```\nRUN METRICS\n" + "  spawns     requested 0 · started 1 · not started 0 · filed 0 · failed 0 · open 1 " * 2 + "\n```"


#: The page's saved split layouts (localStorage keys holding ``auto_research.split.``; the library prefixes them), as one JSON text.
SPLITS = ("() => JSON.stringify(Object.keys(localStorage).filter(k => k.includes('auto_research.split.')).sort()"
          ".map(k => [k, localStorage.getItem(k)]))")


#: The work area has its width: an open panel folds the sidebar (a 200 ms width transition), which widens the split;
#: a pane's share is kept, so its pixel width is a person's only once the fold has finished.
SETTLED = ("() => document.querySelector('[data-slot=sidebar]')?.dataset.state === 'collapsed'"
           " && !document.getAnimations().some(a => a instanceof CSSTransition)")


def _off_thread(fn, *args):
    """``fn(*args)`` in a thread of its own: production's monitor runs its own event loop (``asyncio.run``), which the
    sync Playwright's loop on this thread forbids (``tests/ui_e2e._in_thread``'s reason)."""
    box: dict = {}

    def run() -> None:
        try:
            box["value"] = fn(*args)
        except BaseException as exc:  # noqa: BLE001 - handed to the caller
            box["error"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _running_team(path: Path) -> None:
    """A started run with a root and two working analysts, a short thread (its start divider near the dock's
    top) and a /status reply wider than the dock."""
    _off_thread(_write, path, [
        ("unit.spawn", "reviewer", {"instance": "reviewer", "definition": "reviewer", "parent": None, "call": None}),
        ("unit.spawn", "analyst_lead", {"instance": "analyst_lead", "definition": "analyst", "parent": "reviewer",
                                        "call": None}),
        ("unit.spawn", "a1", {"instance": "a1", "definition": "analyst", "parent": "analyst_lead", "call": "c1"}),
        ("run.start", None, {"request": {"question": "Is the line at 6.4 keV broadened?"}, "ledger_format": 7,
                             "human_attended": True, "human_channel": "ui"}),
        ("unit.turn.start", "a1", {"turn": "a1#1", "key": None, "action": "brief", "model": "claude-opus-5"}),
        ("hitl.command", "human", {"command": "status", "source": "ui", "text": "/status"}),
        ("hitl.command.reply", "human", {"command": "status", "accepted": True, "reply": WIDE_REPLY}),
    ])


def _open_agent(page, name: str = "a1") -> None:
    page.get_by_role("region", name="Team map").get_by_role("button", name=re.compile(rf"^{name}\b")).click()
    page.get_by_role("region", name=f"Session {name}").wait_for()


@pytest.mark.parametrize("width", [1024, 1440])
def test_n1_n2_the_way_back_is_named_and_the_empty_map_closes_the_panel(width, tmp_path, monkeypatch, browser):
    path = _ledger(tmp_path, monkeypatch, RID)
    _running_team(path)
    with run_process(RID), site(None) as ui:
        page = ui.open(browser, f"/runs/{RID}")
        page.set_viewport_size({"width": width, "height": 800})
        _open_agent(page)
        name = "Back to conversation" if width < 1280 else "Close session"
        control = page.get_by_role("region", name="Session a1").get_by_role("button", name=re.compile(rf"^{name}"))
        assert control.is_visible() and control.inner_text().strip() in ("Conversation", "Close")
        control.click()
        page.get_by_role("region", name="Conversation").wait_for()
        _open_agent(page)
        box = page.locator(".react-flow__pane").bounding_box()
        page.mouse.click(box["x"] + 20, box["y"] + box["height"] - 60)
        page.get_by_role("region", name="Session a1").wait_for(state="detached")


def test_n5_a_wide_status_reply_scrolls_inside_the_dock(tmp_path, monkeypatch, browser):
    path = _ledger(tmp_path, monkeypatch, RID)
    _running_team(path)
    with run_process(RID), site(None) as ui:
        page = ui.open(browser, f"/runs/{RID}")
        page.set_viewport_size({"width": 1440, "height": 900})
        dock = page.get_by_role("region", name="Conversation")
        block = dock.locator("pre").first
        block.wait_for()
        outer, inner = dock.bounding_box(), block.bounding_box()
        assert inner["x"] >= outer["x"] - 0.5 and inner["x"] + inner["width"] <= outer["x"] + outer["width"] + 0.5


@pytest.mark.parametrize("width", [1024, 1440])
def test_p1_every_point_of_the_agent_panel_is_the_panels_and_its_width_is_kept(width, tmp_path, monkeypatch,
                                                                                browser):
    """Report 6: no element of the dock (the run divider's time) is drawn over the panel; from xl the handle
    resizes it by keyboard and the width survives a reload."""
    path = _ledger(tmp_path, monkeypatch, RID)
    _running_team(path)
    with run_process(RID), site(None) as ui:
        page = ui.open(browser, f"/runs/{RID}")
        page.set_viewport_size({"width": width, "height": 800})
        _open_agent(page)
        covered = page.evaluate("""() => {
          const panel = document.querySelector('[aria-label="Session a1"]'); const b = panel.getBoundingClientRect()
          const out = []
          for (let x = b.left + 8; x < b.right - 8; x += 6) for (let y = b.top + 8; y < b.bottom - 8; y += 6) {
            const el = document.elementFromPoint(x, y); if (el && !panel.contains(el)) out.push((el.textContent || el.tagName).slice(0, 40)) }
          return out }""")
        assert covered == [], covered[:5]
        if width >= 1280:
            page.wait_for_function(SETTLED)
            handle = page.get_by_role("separator", name="Resize agent panel")
            before = page.get_by_role("region", name="Session a1").bounding_box()["width"]
            saved = page.evaluate(SPLITS)
            handle.focus()
            for _ in range(4):
                page.keyboard.press("ArrowLeft")
            after = page.get_by_role("region", name="Session a1").bounding_box()["width"]
            assert after > before + 10, (before, after)
            # the layout is saved once the moves settle (react-resizable-panels debounces its save): a person's reload
            # comes later than a script's, so wait for the save before reloading
            page.wait_for_function(f"() => ({SPLITS})() !== {json.dumps(saved)}")
            page.reload()
            page.get_by_role("region", name="Session a1").wait_for()
            page.wait_for_function(SETTLED)
            assert abs(page.get_by_role("region", name="Session a1").bounding_box()["width"] - after) < 2


def test_l3_a_run_launching_reads_launching_then_streams_its_checks(tmp_path, monkeypatch, browser):
    """The backend holds the lock and has written nothing (production's launcher returns here): the page shows
    the launch, never "no run"; the checks appear as production's checklist writes them."""
    path = _ledger(tmp_path, monkeypatch, RID)
    with run_process(RID), site(None) as ui:
        page = ui.open(browser, f"/runs/{RID}")
        launch = page.get_by_role("region", name="Launch")
        launch.wait_for(timeout=5000)
        assert "no run" not in page.content()
        _off_thread(_checklist, path, CHECKS)
        launch.get_by_role("listitem", name=re.compile("toolkit_ci")).wait_for(timeout=5000)
        assert "3 of 5 checks passed" in launch.inner_text()

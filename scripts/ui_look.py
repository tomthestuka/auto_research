"""Screenshots of the agent map's every main state, light and dark, 1440 and 1024 wide (module ui_attention, row L;
main's ruling 6: the r4 look script was lost in a scratch folder, so this one is tracked).

The UI is production's: the UI server (``ui.server.create_app``) over production's detached runs on the fixture
toolkit with scripted models, through the browser tests' scaffold (``tests/ui_e2e.py``: ``team``, ``site``), so
nothing is mocked but the models' answers. Two teams run one after the other: ``ui_watch`` (a worker working, its
session, a steer, the root's question, the report, the end) and ``ui_hold`` (a stop, then a resume).

Each step is tried on its own and a step that fails is noted in ``notes.md`` and skipped, so the script shoots an
older UI too (the "before" set: run it from a checkout of that UI, with that checkout first on ``PYTHONPATH``).

Usage, from the checkout whose UI to shoot (its ``ui/web/dist`` is served):

    PYTHONPATH=<checkout>/src:<checkout> python scripts/ui_look.py <label> [--out DIR]

Writes ``<out>/<width>/<NN-name>-<theme>.png`` and ``<out>/notes.md``; ``<out>`` defaults to
``logs/dev/ui-look/<label>-<UTC stamp>/`` of the checkout. Needs Playwright's Chromium (or ``$CHROMIUM``).

``--run RUN_ID`` shoots a run of the configured runtime instead (a finished one: the server only reads its record),
served by production's UI app alone (``site(None)``), in a ``--size`` window (default 1440x900) at scale 2, light
and dark: ``29-run-team`` with ``--team`` (the sidebar folded, no panel, the whole map fitted), ``30-run-<agent>``
with ``--agent``'s panel open and ``31-run-link<N>-<tab>`` with link ``--link``'s panel open at its tab ``--tab``
(default ``Review``); ``--below-header`` leaves the run's header, which shows its question, out of every shot. The
shots go under ``<out>/1440/`` whatever the size."""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

QUESTION = "Tabulate the band ratios of the reduced product and state what they show."
WIDTHS = {1440: 900, 1024: 768}
THEMES = ("light", "dark")
SET_THEME = ("t => { localStorage.setItem('auto_research.theme', t);"
             " document.documentElement.classList.toggle('dark', t === 'dark') }")


class Shooter:
    def __init__(self, out: Path) -> None:
        self.out = out
        self.notes: list[str] = []
        for width in WIDTHS:
            (out / str(width)).mkdir(parents=True, exist_ok=True)

    def shoot(self, page, name: str) -> None:
        """``name`` in both themes at both widths; the page left at 1440 in light."""
        for theme in THEMES:
            page.evaluate(SET_THEME, theme)
            for width, height in WIDTHS.items():
                page.set_viewport_size({"width": width, "height": height})
                page.wait_for_timeout(450)  # the map refits on a resize
                page.screenshot(path=str(self.out / str(width) / f"{name}-{theme}.png"))
        page.evaluate(SET_THEME, "light")
        page.set_viewport_size({"width": 1440, "height": 900})
        self.notes.append(f"- {name}: shot")

    def step(self, name: str, action) -> bool:
        """Run one step; a failure is noted, never fatal."""
        try:
            action()
            return True
        except Exception as exc:  # noqa: BLE001 - a step an older UI lacks
            self.notes.append(f"- {name}: skipped ({type(exc).__name__}: {str(exc).splitlines()[0][:160]})")
            traceback.print_exc(limit=1)
            return False


def _browser(playwright):
    pinned = Path(playwright.chromium.executable_path)
    named = os.environ.get("CHROMIUM")
    chosen = None if pinned.is_file() else named
    return playwright.chromium.launch(headless=True, executable_path=chosen)


def _node(page, name: str):
    return page.get_by_role("region", name="Team map").get_by_role("button", name=re.compile(rf"^{name}\b"))


def _palette(page) -> None:
    page.keyboard.press("Control+k")
    page.get_by_role("dialog", name="Commands").wait_for(timeout=5_000)


def watch_team(s: Shooter, browser, root: Path) -> None:
    """``ui_watch``: the design view, then one run from working to finished."""
    import pytest

    from tests.ui_e2e import site, team

    mp = pytest.MonkeyPatch()
    try:
        crew = team(root / "watch", mp, "ui_watch")
        with site(crew) as ui:
            fresh = browser.new_context(base_url=ui.url)
            signin = fresh.new_page()
            signin.goto("/")
            s.step("00-sign-in", lambda: (signin.wait_for_load_state("networkidle"), signin.wait_for_timeout(1_500),
                                          s.shoot(signin, "00-sign-in")))
            fresh.close()

            page = ui.open(browser, "/new")
            page.set_viewport_size({"width": 1440, "height": 900})
            s.step("01-new-run", lambda: (_node(page, "analyst_lead").wait_for(timeout=20_000),
                                          page.get_by_role("textbox", name="Question").fill(QUESTION),
                                          s.shoot(page, "01-new-run")))
            s.step("02-new-run-seat", lambda: (_node(page, "analyst_lead").click(),
                                               page.get_by_role("region", name="Seat analyst_lead").wait_for(),
                                               s.shoot(page, "02-new-run-seat")))
            s.step("03-new-run-seat-more", lambda: (page.get_by_role("button", name="More fields").click(timeout=5_000),
                                                    s.shoot(page, "03-new-run-seat-more")))
            s.step("04-new-run-palette", lambda: (page.get_by_role("button", name="Close seat").click(timeout=5_000),
                                                  _palette(page), s.shoot(page, "04-new-run-palette"),
                                                  page.keyboard.press("Escape")))

            run_id = crew.launch(QUESTION)
            page.goto(f"/runs/{run_id}")
            s.step("10-run-working", lambda: (
                _node(page, "ui_worker").wait_for(timeout=90_000),
                page.wait_for_function("() => !!document.querySelector('[data-status=working]')", timeout=60_000),
                s.shoot(page, "10-run-working")))
            session = page.get_by_role("region", name="Session ui_worker")
            s.step("11-inspector-activity", lambda: (_node(page, "ui_worker").click(), session.wait_for(),
                                                     page.wait_for_timeout(1_500), s.shoot(page, "11-inspector-activity")))
            s.step("12-inspector-tool", lambda: (session.locator("button[aria-expanded=false]").first.click(timeout=10_000),
                                                 s.shoot(page, "12-inspector-tool")))
            s.step("13-inspector-brief", lambda: (session.get_by_role("tab", name="Brief").click(timeout=5_000),
                                                  s.shoot(page, "13-inspector-brief")))
            s.step("14-inspector-details", lambda: (session.get_by_role("tab", name="Details").click(timeout=5_000),
                                                    s.shoot(page, "14-inspector-details"),
                                                    session.get_by_role("tab", name="Activity").click()))
            s.step("15-inspector-steered", lambda: (
                session.get_by_role("textbox", name="Steer ui_worker").fill("Use the 2-8 keV band for every ratio."),
                session.get_by_role("button", name="Steer ui_worker").click(),
                crew.wait_for(run_id, "hitl.command", text="steer"), page.wait_for_timeout(1_500),
                s.shoot(page, "15-inspector-steered")))
            talk = page.get_by_role("region", name="Conversation")

            def needs_you() -> None:
                close = page.get_by_role("button", name="Close session")
                if close.count():
                    close.click()
                talk.get_by_text(re.compile("Which energy band")).first.wait_for(timeout=90_000)
                page.wait_for_timeout(800)
                s.shoot(page, "16-needs-you")

            s.step("16-needs-you", needs_you)
            s.step("17-run-palette", lambda: (_palette(page), s.shoot(page, "17-run-palette"),
                                              page.keyboard.press("Escape")))

            def report_waiting() -> None:
                talk.get_by_role("textbox", name="Message").fill("Use 2-8 keV and report the ratio.")
                talk.get_by_role("button", name="Send").click()
                crew.wait_for(run_id, "run.human.sent", timeout=90)
                page.wait_for_timeout(2_000)
                s.shoot(page, "18-report-waiting")

            s.step("18-report-waiting", report_waiting)

            def finished() -> None:
                talk.get_by_role("textbox", name="Message").fill("done")
                talk.get_by_role("button", name="Send").click()
                crew.wait_for(run_id, "run.end", timeout=120)
                page.wait_for_timeout(2_500)
                s.shoot(page, "19-run-finished")
                page.get_by_role("button", name=re.compile(r"Report v\d")).click()
                s.shoot(page, "20-report-menu")
                page.keyboard.press("Escape")

            s.step("19-run-finished", finished)
    finally:
        mp.undo()


def hold_team(s: Shooter, browser, root: Path) -> None:
    """``ui_hold``: a working run stopped from the top bar, then resumed."""
    import pytest

    from tests.ui_e2e import site, team

    mp = pytest.MonkeyPatch()
    try:
        crew = team(root / "hold", mp, "ui_hold")
        run_id = crew.launch(QUESTION)
        with site(crew) as ui:
            page = ui.open(browser, f"/runs/{run_id}")
            page.set_viewport_size({"width": 1440, "height": 900})

            def stopped() -> None:
                _node(page, "reviewer").wait_for(timeout=90_000)
                page.get_by_role("button", name="Stop").first.click()
                page.get_by_role("alertdialog").get_by_role("button", name="Stop run").click()
                crew.wait_for(run_id, "run.end", timeout=120)
                page.wait_for_timeout(2_500)
                s.shoot(page, "21-run-stopped")

            if s.step("21-run-stopped", stopped):
                def resumed() -> None:
                    crew.leg(2)
                    page.get_by_role("button", name="Resume").click()
                    page.get_by_role("alertdialog").get_by_role("button", name="Resume").click()
                    crew.wait_for(run_id, "run.human.sent", timeout=120)
                    page.wait_for_timeout(2_500)
                    s.shoot(page, "22-run-resumed")

                s.step("22-run-resumed", resumed)
    finally:
        mp.undo()


def finished_run(s: Shooter, browser, run_id: str, agent: str | None, link: str | None, tab: str, *,
                 team: bool = False, size: tuple[int, int] = (1440, 900), below_header: bool = False) -> None:
    """A run of the configured runtime as production's UI serves it: the whole team (``team``: the sidebar folded,
    no panel, the map fitted to the window), an agent's panel, a link's panel at ``tab``; ``below_header`` leaves
    the run's header (its question) out of the shot."""
    from tests.ui_e2e import site

    with site(None) as ui:
        width, height = size
        context = browser.new_context(base_url=ui.url, viewport={"width": width, "height": height},
                                      device_scale_factor=2)
        page = context.new_page()
        page.goto(f"/auth?token={ui.token}")

        def shoot(name: str) -> None:
            page.evaluate("() => document.activeElement && document.activeElement.blur()")
            top = page.get_by_role("region", name="Team map").bounding_box()["y"] if below_header else 0
            clip = {"x": 0, "y": top, "width": width, "height": height - top}
            for theme in THEMES:
                page.evaluate(SET_THEME, theme)
                page.wait_for_timeout(450)
                page.screenshot(path=str(s.out / "1440" / f"{name}-{theme}.png"), clip=clip)
            page.evaluate(SET_THEME, "light")
            s.notes.append(f"- {name}: shot")

        def open_node(name: str) -> None:
            page.goto(f"/runs/{run_id}")
            node = _node(page, name)
            node.wait_for(timeout=30_000)
            node.evaluate("e => e.click()")  # a node outside the fitted view is clicked where it is
            page.wait_for_timeout(2_500)  # the map sets its view for the open panel

        if team:
            def whole_team() -> None:
                page.goto(f"/runs/{run_id}")
                _node(page, "reviewer").wait_for(timeout=30_000)
                page.get_by_role("button", name="Collapse sidebar").click(timeout=5_000)
                page.wait_for_timeout(2_500)  # the map refits to its wider pane
                shoot("29-run-team")

            s.step("29-run-team", whole_team)
        if agent:
            s.step(f"30-run-{agent}", lambda: (open_node(agent), shoot(f"30-run-{agent}")))
        if link:
            def link_panel() -> None:
                open_node(f"link {link}")
                panel = page.get_by_role("region", name=re.compile(rf"^Link {link}\b"))
                panel.get_by_role("tab", name=tab).click(timeout=5_000)
                page.wait_for_timeout(1_500)
                shoot(f"31-run-link{link}-{tab.lower()}")

            s.step(f"31-run-link{link}", link_panel)
        context.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("label")
    parser.add_argument("--out")
    parser.add_argument("--run", help="a run of the configured runtime to shoot instead of the scripted teams")
    parser.add_argument("--agent", help="with --run: the agent whose panel to open")
    parser.add_argument("--link", help="with --run: the coding link (its number) whose panel to open")
    parser.add_argument("--tab", default="Review", help="with --link: the link panel's tab (Brief, Coder, CI, Review, Commit)")
    parser.add_argument("--team", action="store_true", help="with --run: the whole team fitted in view, no panel")
    parser.add_argument("--size", default="1440x900", help="with --run: the window, WIDTHxHEIGHT (default 1440x900)")
    parser.add_argument("--below-header", action="store_true", help="with --run: leave the run's header out of the shots")
    args = parser.parse_args()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    checkout = Path(__file__).resolve().parents[1]
    out = Path(args.out) if args.out else checkout / "logs" / "dev" / "ui-look" / f"{args.label}-{stamp}"
    shooter = Shooter(out)
    from playwright.sync_api import sync_playwright

    import tests.ui_e2e as scaffold

    with tempfile.TemporaryDirectory(prefix="ui_look_") as tmp, sync_playwright() as playwright:
        browser = _browser(playwright)
        try:
            if args.run:
                size = tuple(int(n) for n in args.size.lower().split("x"))
                shooter.step("finished_run", lambda: finished_run(shooter, browser, args.run, args.agent, args.link,
                                                                  args.tab, team=args.team, size=size,
                                                                  below_header=args.below_header))
            else:
                for run in (watch_team, hold_team):
                    shooter.step(run.__name__, lambda run=run: run(shooter, browser, Path(tmp)))
        finally:
            browser.close()
    (out / "notes.md").write_text(
        f"# UI look: {args.label} ({stamp})\n\nServed bundle: `{scaffold.DIST}`.\n"
        f"Widths {', '.join(map(str, WIDTHS))}; themes {', '.join(THEMES)}.\n\n" + "\n".join(shooter.notes) + "\n",
        encoding="utf-8")
    print(out)
    time.sleep(0.1)
    sys.exit(0)


if __name__ == "__main__":
    main()

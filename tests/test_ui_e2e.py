"""The agent map's checkpoint (CLAUDE.md §9.10 row 6b), driven in a real browser (row E2 of module ui_e2e,
``tmp_plan_module_ui_e2e.md``): a run configured, launched, watched, steered, answered, stopped and resumed
from the browser; closing the browser or restarting the UI server leaves it running; spawned units under
their parents; reports in a new tab under their own CSP.

Slow. Every run is production's detached backend (``graph.detached``'s launcher, ``python -m
auto_research``'s CLI) on the fixture toolkit through ``tests/resume_backend.py``, which fakes only the
run's outside (the provider network answered from a scenario's script, the literature and web networks,
the paid and networked launch checks); the human channel is production's ``ui`` channel, so the browser is
the person. The UI server is production's app (``ui.server.create_app``) on loopback, in this process so
the launcher's spawn (the one stand-in: the backend's module name) holds for a Launch clicked in the page.
The browser is Playwright's Chromium (``tests/ui_e2e.py``), skipped, naming why, without it.

Accessible names are the web's own (``ui/web/DOCS.md``); a run link's name is its question, its state and
its cost, matched by pattern."""

from __future__ import annotations

import re

import pytest

from tests.ui_e2e import browser  # noqa: F401 (the fixture)

pytestmark = pytest.mark.slow

QUESTION = "Tabulate the band ratios of the reduced product and state what they show."


def _expect():
    from playwright.sync_api import expect

    return expect


def _node(page, instance: str):
    """The unit's box on the map (a button whose name starts with its instance)."""
    return page.get_by_role("region", name="Team map").get_by_role("button", name=re.compile(rf"^{instance}\b"))


def _edge(page, parent: str, child: str):
    """React Flow's edge from ``parent`` to ``child`` (``map/AgentMap.tsx``: id ``<from>-><to>:<kind>``)."""
    return page.locator(f'[data-testid="rf__edge-{parent}->{child}:solid"]')


def _run_link(page, state: str):
    """The sidebar's link to the run: its question, its state in words, its cost."""
    return page.get_by_role("navigation", name="Runs").get_by_role(
        "link", name=re.compile(rf"{re.escape(QUESTION[:40])}.*{state}.*\$\s?\d", re.S))


#: A run node's width at zoom 1 (``map/layout.ts`` ``RUN_NODE_SIZE``) and the zoom below which its words do not read.
RUN_NODE_WIDTH, READABLE_ZOOM = 196, 0.8


def _clear_of_the_panel(page, panel, width: int, *, whole: bool) -> None:
    """Every node of the map lies clear of the open ``panel``, drawn at least at the readable zoom, and the selected
    node inside the map's visible part; ``whole``: every node inside it, for a tree that fits there. The view beside
    a panel (ui/web DOCS "Room beside a panel"; ui_attention, main's ruling on ui_harness): the whole graph when it
    reads there, else the readable zoom with the selected node in the pane and the rest a pan away."""
    box = panel.bounding_box()
    canvas = page.locator(".react-flow").first.bounding_box()
    nodes = [n.bounding_box() for n in page.locator(".react-flow__node").all()]
    chosen = page.locator('.react-flow__node:has([aria-pressed="true"])').bounding_box()
    assert box and canvas and nodes and chosen, (box, canvas, nodes, chosen)

    def inside(node) -> bool:
        return (node["x"] >= canvas["x"] - 1 and node["x"] + node["width"] <= canvas["x"] + canvas["width"] + 1
                and node["y"] >= canvas["y"] - 1 and node["y"] + node["height"] <= canvas["y"] + canvas["height"] + 1)

    for node in nodes:
        # the part the map's pane shows (a node a pan away is cut at the pane's edge)
        left, top = max(node["x"], canvas["x"]), max(node["y"], canvas["y"])
        right = min(node["x"] + node["width"], canvas["x"] + canvas["width"])
        bottom = min(node["y"] + node["height"], canvas["y"] + canvas["height"])
        apart = (right <= left or bottom <= top or right <= box["x"] + 1 or left >= box["x"] + box["width"] - 1
                 or bottom <= box["y"] + 1 or top >= box["y"] + box["height"] - 1)
        assert apart and (inside(node) or not whole), (width, node, box, canvas)
        assert node["width"] >= READABLE_ZOOM * RUN_NODE_WIDTH - 1, (width, node["width"])
    assert inside(chosen), (width, chosen, canvas)


# ── configure, check, launch, duplicate ─────────────────────────────────────────────────────


def test_a_run_is_configured_checked_and_launched_from_the_design_view_and_a_duplicate_is_offered(
        tmp_path, monkeypatch, browser):
    """E2-1, E2-7: the default team loads; an edited seat field the launch check refuses is shown on its seat;
    fixed, Check finds no problem; Launch opens the run's page and the run starts with no launch ping (``ui`` alone);
    the same launch again opens the blocking
    duplicate popover, whose "Open it" goes to the running run."""
    from tests.ui_e2e import site, team

    expect = _expect()
    crew = team(tmp_path, monkeypatch, "ui_hold")
    with site(crew) as ui:
        page = ui.open(browser, "/new")
        page.get_by_role("textbox", name="Question").fill(QUESTION)
        expect(_node(page, "analyst_lead")).to_be_visible()
        _node(page, "analyst_lead").click()
        seat = page.get_by_role("region", name="Seat analyst_lead")
        crew.refuse_in_seat(seat)  # a field the launch check refuses (a toolkit the run's contract lacks)
        page.get_by_role("button", name="Check").click()
        problems = page.get_by_role("region", name="Problems")
        expect(problems.get_by_role("button")).not_to_have_count(0)
        expect(_node(page, "analyst_lead")).to_have_accessible_name(re.compile(r"\d+ problems?"))
        crew.restore_seat(page.get_by_role("region", name="Seat analyst_lead"))
        page.get_by_role("button", name="Check").click()
        expect(page.get_by_text("No problems found")).to_be_visible()
        page.get_by_role("button", name="Launch").click()
        page.wait_for_url(re.compile(r"/runs/[^/?]+"), timeout=120_000)
        run_id = re.search(r"/runs/([^/?]+)", page.url)[1]
        expect(_run_link(page, "running")).to_be_visible(timeout=60_000)
        assert crew.running(run_id), "the launched run holds its run lock"
        # Row LV6b-P (the user's ruling): on ``ui`` alone the launch has no remote channel to prove: production's
        # ``human_channel`` check runs and passes as not applicable, nothing asked; the run starts.
        checked = crew.wait_for(run_id, "preflight.human_channel")
        assert checked["data"].get("ok") is True and "not applicable" in str(checked["data"]), checked["data"]
        crew.wait_for(run_id, "run.start")
        assert not [r for r in crew.ledger(run_id) if r["event"] == "channel.message"], "no ping was put"

        page.get_by_role("navigation", name="Runs").get_by_role("link", name=re.compile("New run")).click()
        page.get_by_role("textbox", name="Question").fill(QUESTION)
        page.get_by_role("button", name="Launch").click()
        dialog = page.get_by_role("alertdialog")
        expect(dialog).to_be_visible(timeout=60_000)
        dialog.get_by_role("button", name="Open it").click()
        page.wait_for_url(re.compile(rf"/runs/{re.escape(run_id)}"))
        assert len(crew.run_ids()) == 1 and len(crew.pids) == 1, "the duplicate started nothing"


# ── watch, steer, answer ────────────────────────────────────────────────────────────────────


def test_a_run_is_watched_steered_and_answered_from_the_run_view(tmp_path, monkeypatch, browser):
    """E2-2, E2-3, E2-4, E2-10 on one run (``ui_watch``): the root spawns ``ui_worker``, which runs its tool and
    holds its next model call until it is steered (a ``/status`` asked meanwhile, answered by the status
    monitor); the root then asks the human and files once answered; the human ends the run."""
    from tests.ui_e2e import site, team

    expect = _expect()
    crew = team(tmp_path, monkeypatch, "ui_watch")
    run_id = crew.launch(QUESTION)
    with site(crew) as ui:
        page = ui.open(browser, f"/runs/{run_id}")

        # E2-10: the run link reads its question, state and cost.
        expect(_run_link(page, "running")).to_be_visible(timeout=60_000)

        # E2-2: a spawned unit appears under its parent; boxes take the run's status colours.
        expect(_node(page, "ui_worker")).to_be_visible(timeout=60_000)
        expect(_edge(page, "reviewer", "ui_worker")).to_have_count(1)
        expect(_node(page, "ui_worker")).to_have_attribute("data-status", "working", timeout=60_000)
        expect(_node(page, "reviewer")).to_have_attribute("data-status", re.compile("working|waiting"))

        # /status from the conversation while the run works: the status monitor's answer (read from the run's
        # log through its own tools) reaches the page; the command is recorded with its source.
        talk = page.get_by_role("region", name="Conversation")
        talk.get_by_role("textbox", name="Message").fill("/status Who is working?")
        talk.get_by_role("button", name="Send").click()
        expect(talk.get_by_text(re.compile(r"ui_worker was spawned")).first).to_be_visible(timeout=60_000)
        crew.wait_for(run_id, "hitl.command.reply", text="ui_worker was spawned")

        # E2-2: a unit's session opens and shows its turns.
        _node(page, "ui_worker").click()
        session = page.get_by_role("region", name="Session ui_worker")
        expect(session).to_be_visible()
        expect(session.get_by_role("button", name=re.compile("spawn|band_pa_summary|turn", re.I))).not_to_have_count(
            0, timeout=60_000)  # its turn's entries (the tool call once its activity refetched the session)
        # ui_attention (main's finding on the after-shots): with the inspector open, every node lies clear of it at a
        # readable zoom, the selected one inside the map, at 1440 and 1024 wide; at 1024 the panel stands in the
        # dock's place, the map keeps its width and the whole tree fits; at 1440 the map's pane beside the panel is
        # narrower than three agents side by side (the rest a pan away)
        for width, height, whole in ((1440, 900, False), (1024, 768, True)):
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(1_000)  # the map refits on a resize
            _clear_of_the_panel(page, session, width, whole=whole)
        page.set_viewport_size({"width": 1280, "height": 720})  # Playwright's default, the rest of the test's

        # E2-3: a steer reaches the unit's next model call, recorded with its source.
        steer = "Use the 2-8 keV band for every ratio."
        session.get_by_role("textbox", name="Steer ui_worker").fill(steer)
        session.get_by_role("button", name="Steer ui_worker").click()
        crew.wait_for(run_id, "hitl.command", text="steer")
        # ui_attention row I: the steer's reply shows under its box in the inspector, never in the thread
        expect(session.get_by_role("status")).to_contain_text(re.compile("queued|delivered", re.I), timeout=60_000)
        # the reply's ledger line, then time for the stream to carry it: only then can its absence from the thread
        # tell (review ui_attention.md finding 8)
        crew.wait_for(run_id, "hitl.command.reply", text="steer")
        page.wait_for_timeout(3_000)
        expect(page.get_by_role("region", name="Conversation")).not_to_contain_text(re.compile("queued", re.I))
        assert [(r["data"]["command"], r["data"].get("source")) for r in crew.ledger(run_id)
                if r["event"] == "hitl.command"] == [("status", "ui"), ("steer", "ui")]
        expect(_node(page, "ui_worker")).to_have_attribute("data-status", "filed", timeout=60_000)
        # read once the worker filed: the call after the steer was recorded is sent before it files
        assert any(steer in call["text"] for call in crew.calls_of("w0")), "the worker's next call held the steer"

        # E2-4: the root's question reaches the page; the answer reaches the root.
        # ui_attention row A: the dock holds the thread beside the inspector (no tab to go back to); the open
        # question stays in the thread marked "waiting for you" (ui_dock), the run's sidebar entry and the page's
        # title carry it
        conversation = page.get_by_role("region", name="Conversation")
        expect(conversation.get_by_text(re.compile("Which energy band"))).to_be_visible(timeout=60_000)
        expect(conversation.get_by_text("waiting for you")).to_be_visible()
        expect(page.get_by_role("navigation", name="Runs").get_by_role("link", name=re.compile("needs you"))).to_be_visible()
        expect(page).to_have_title(re.compile(r"^\(1\) auto_research$"))
        answer = "Use 2-8 keV and report the ratio."
        conversation.get_by_role("textbox", name="Message").fill(answer)
        conversation.get_by_role("button", name="Send").click()
        reply = crew.wait_for(run_id, "channel.reply")
        assert reply["data"].get("source") == "ui"
        crew.wait_for(run_id, "model_turn", actor="reviewer", text=answer)
        assert any(answer in call["text"] for call in crew.calls_of("rev")), "the root's next call held the answer"

        # The root files; its report reaches the page; "done" ends the run.
        expect(_node(page, "reviewer")).to_have_attribute("data-status", re.compile("filed|waiting"), timeout=60_000)
        expect(conversation.get_by_text(re.compile("band ratio", re.I)).first).to_be_visible(timeout=60_000)
        conversation.get_by_role("textbox", name="Message").fill("done")
        conversation.get_by_role("button", name="Send").click()
        expect(_run_link(page, "finished")).to_be_visible(timeout=120_000)



def test_the_run_map_reads_top_to_bottom_and_an_agents_details_name_its_harness(tmp_path, monkeypatch, browser):
    """Module ui_harness (``tmp_plan_module_ui_harness.md``) on the ``ui_watch`` run: the spawned ``ui_worker`` sits
    below the root that spawned it, as on the new-run map; with its panel open every node stays clear of it; its
    Details "Model" row ends with the harness its spawn line named (the scenario's units run on ``auto_research``),
    and no row is named "Runtime"."""
    from tests.ui_e2e import site, team

    expect = _expect()
    crew = team(tmp_path, monkeypatch, "ui_watch")
    run_id = crew.launch(QUESTION)
    with site(crew) as ui:
        page = ui.open(browser, f"/runs/{run_id}")
        expect(_node(page, "ui_worker")).to_be_visible(timeout=60_000)
        expect(_edge(page, "reviewer", "ui_worker")).to_have_count(1)
        page.wait_for_timeout(1_000)  # the map refits once the new node is placed
        root, child = _node(page, "reviewer").bounding_box(), _node(page, "ui_worker").bounding_box()
        assert root and child and child["y"] >= root["y"] + root["height"], (root, child)

        _node(page, "ui_worker").click()
        session = page.get_by_role("region", name="Session ui_worker")
        expect(session).to_be_visible()
        page.wait_for_timeout(1_000)  # the map refits as the panel opens and the sidebar folds
        _clear_of_the_panel(page, session, 1280, whole=False)
        session.get_by_role("tab", name="Details").click()
        model = session.locator("dt", has_text=re.compile(r"^Model$")).locator("xpath=following-sibling::dd[1]")
        expect(model).to_have_text(re.compile(r"\S · auto_research$"), timeout=60_000)
        expect(session.locator("dt", has_text=re.compile(r"^Runtime$"))).to_have_count(0)


def test_a_steer_stays_in_the_agents_activity_after_switching_panels_and_reloading(tmp_path, monkeypatch, browser):
    """Module ui_harness row H5 (the user's report of 2026-12-17: a steer looked dropped once they switched panels)
    on the ``ui_watch`` run: a steer sent from ``ui_worker``'s panel is listed in its Activity with its state; after
    opening the root's panel and coming back, and after reloading the page, it is still listed. Its state is queued
    or delivered by then (the worker's held call reads it at the run's pace, so which one is the run's); the queued
    state across a switch is pinned deterministically in ``ui/web/src/run/Steers.test.tsx``."""
    from tests.ui_e2e import site, team

    expect = _expect()
    crew = team(tmp_path, monkeypatch, "ui_watch")
    run_id = crew.launch(QUESTION)
    with site(crew) as ui:
        page = ui.open(browser, f"/runs/{run_id}")
        expect(_node(page, "ui_worker")).to_be_visible(timeout=60_000)
        _node(page, "ui_worker").click()
        session = page.get_by_role("region", name="Session ui_worker")
        steer = "Use the 2-8 keV band for every ratio."
        session.get_by_role("textbox", name="Steer ui_worker").fill(steer)
        session.get_by_role("button", name="Steer ui_worker").click()
        crew.wait_for(run_id, "inbox.put", text=steer)
        state = re.compile(r"Queued: delivered at the agent's next step|Delivered")
        expect(session.get_by_role("tabpanel").get_by_text(steer, exact=True)).to_be_visible(timeout=60_000)

        def its_item(session):
            """The steer's own list item in the region "Steers you sent" (other text in the panel is not it)."""
            return session.get_by_role("region", name="Steers you sent").get_by_role("listitem").filter(has_text=steer)

        _node(page, "reviewer").click()
        expect(page.get_by_role("region", name="Session reviewer")).to_be_visible()
        expect(page.get_by_text(steer, exact=True)).to_have_count(0)
        _node(page, "ui_worker").click()
        session = page.get_by_role("region", name="Session ui_worker")
        expect(its_item(session)).to_have_count(1, timeout=60_000)
        expect(its_item(session)).to_contain_text(state)

        page.reload()
        session = page.get_by_role("region", name="Session ui_worker")
        expect(its_item(session)).to_have_count(1, timeout=60_000)
        expect(its_item(session)).to_contain_text(state)

# ── stop, resume ────────────────────────────────────────────────────────────────────────────


def test_a_run_is_stopped_and_resumed_from_the_browser(tmp_path, monkeypatch, browser):
    """E2-5, E2-6 (``ui_hold``): leg 1's root holds its model call; Stop behind its popover stops the run and
    its units; Resume behind its popover runs leg 2, whose root files; "done" finishes it."""
    from tests.ui_e2e import site, team

    expect = _expect()
    crew = team(tmp_path, monkeypatch, "ui_hold")
    run_id = crew.launch(QUESTION)
    with site(crew) as ui:
        page = ui.open(browser, f"/runs/{run_id}")
        expect(_node(page, "reviewer")).to_have_attribute("data-status", "working", timeout=60_000)

        page.get_by_role("button", name="Stop").first.click()
        page.get_by_role("alertdialog").get_by_role("button", name="Stop run").click()
        expect(_run_link(page, "stopped")).to_be_visible(timeout=120_000)
        assert not crew.running(run_id), "the stopped run released its run lock"
        expect(_node(page, "reviewer")).to_have_attribute("data-status", "stopped")

        crew.leg(2)
        page.get_by_role("button", name="Resume").click()
        page.get_by_role("alertdialog").get_by_role("button", name="Resume").click()
        expect(_run_link(page, "running")).to_be_visible(timeout=120_000)
        conversation = page.get_by_role("region", name="Conversation")
        expect(conversation.get_by_role("textbox", name="Message")).to_be_enabled(timeout=120_000)
        crew.wait_for(run_id, "run.human.sent")
        # the page holds the report open before it answers it (the stream may trail the ledger): marked
        # "waiting for you" in the thread (ui_dock); the run's stop and resume are dividers in the thread (rows SV, A)
        expect(conversation.get_by_text("waiting for you")).to_be_visible(timeout=60_000)
        expect(conversation.get_by_role("separator", name=re.compile("Run stopped"))).to_be_visible()
        expect(conversation.get_by_role("separator", name=re.compile("Run resumed"))).to_be_visible()
        conversation.get_by_role("textbox", name="Message").fill("done")
        conversation.get_by_role("button", name="Send").click()
        expect(_run_link(page, "finished")).to_be_visible(timeout=120_000)
        # Row LV6b-R: the launch and the resume went through the UI server's path (``run_access``): ``ui``.
        rows = crew.ledger(run_id)
        assert [r["data"].get("requested_by") for r in rows if r["event"] == "run.start"] == ["ui", "ui"]
        assert [r["data"].get("requested_by") for r in rows if r["event"] == "run.resume"] == ["ui"]


def test_a_resume_of_a_run_recorded_in_an_older_shape_is_refused_with_why(tmp_path, monkeypatch):
    """Main's ruling F9 (E1 review): a stopped run whose recorded request today's ``ResearchRequest`` does not
    read is refused 409 with why ("recorded in an older shape"), never a raw 500; nothing starts."""
    from tests.ui_e2e import older_request_run, site, team

    crew = team(tmp_path, monkeypatch, "ui_hold")
    run_id = older_request_run(crew)
    with site(crew) as ui:
        answer = ui.post(f"/api/runs/{run_id}/resume")
    assert answer.status_code == 409 and "older shape" in answer.json()["reason"], answer.text
    assert not crew.running(run_id)


# ── the browser and the UI server come and go; the run does not ────────────────────────────


def test_closing_the_browser_and_restarting_the_ui_server_leave_the_run_running(tmp_path, monkeypatch, browser):
    """E2-8 (``ui_hold``): with the page closed and the UI server restarted (a new sign-in token), the run
    keeps its lock and goes on (released, its root spawns ``ui_worker``); a new page catches up."""
    from tests.ui_e2e import site, team

    expect = _expect()
    crew = team(tmp_path, monkeypatch, "ui_hold")
    run_id = crew.launch(QUESTION)
    with site(crew) as ui:
        page = ui.open(browser, f"/runs/{run_id}")
        expect(_node(page, "reviewer")).to_have_attribute("data-status", "working", timeout=60_000)
        page.context.close()
        ui.restart()
        assert crew.running(run_id), "the run outlived the page and the UI server"
        crew.release(run_id)  # the root goes on while nobody watches
        crew.wait_for(run_id, "unit.spawn", text="ui_worker")
        page = ui.open(browser, f"/runs/{run_id}")
        expect(_node(page, "ui_worker")).to_be_visible(timeout=60_000)
        expect(_edge(page, "reviewer", "ui_worker")).to_have_count(1)
        expect(_run_link(page, "running")).to_be_visible()


# ── reports ─────────────────────────────────────────────────────────────────────────────────


def test_a_report_opens_in_a_new_tab_with_its_boxes_popovers_and_figure_under_its_csp(tmp_path, monkeypatch, browser):
    """E2-9 (``ui_report``): the root's report cites the worker's toolkit value and shows its figure; Report
    opens ``report.html`` in a new tab, never framed; its value box is drawn, its popover opens, its figure
    loads, and the page logs no CSP violation (ui_server's ruling (b): the report's own CSP)."""
    from tests.ui_e2e import csp_violations, site, team

    expect = _expect()
    crew = team(tmp_path, monkeypatch, "ui_report")
    run_id = crew.launch(QUESTION)
    with site(crew) as ui:
        page = ui.open(browser, f"/runs/{run_id}")
        crew.wait_for(run_id, "run.report")
        # the header's "Report v<n>" menu (ui/web/DOCS.md), its latest version's report.html first
        menu = page.get_by_role("button", name=re.compile(r"Report v\d"))
        expect(menu).to_be_enabled(timeout=60_000)
        menu.click()
        with page.context.expect_page() as opened:
            page.get_by_role("menuitem", name=re.compile(r"report\.html")).first.click()
        report = opened.value
        violations = csp_violations(report)
        report.wait_for_load_state("load")
        assert re.search(rf"/api/runs/{re.escape(run_id)}/reports/\d+/report\.html$", report.url), report.url
        assert report.evaluate("window.opener") is None, "opened with noopener"
        box = report.locator("[data-box]").first
        expect(box).to_be_visible()
        box.click()
        expect(report.get_by_role("dialog").or_(report.locator("[popover]:popover-open"))).to_be_visible()
        figure = report.locator("img").first
        expect(figure).to_be_visible()
        assert report.evaluate("(img) => img.complete && img.naturalWidth > 0", figure.element_handle()), \
            "the figure loaded"
        assert violations == [], violations


def test_a_killed_launchs_ping_is_closed_when_the_run_is_relaunched_on_ui_alone(tmp_path, monkeypatch):
    """Main's ruling (review 2 #2): a launch killed while its channel ping waited left that question open on the
    ledger; the next launch of the run, here on ``ui`` alone (where no ping is sent), closes it
    ``channel.reply.unanswered`` at its start, before its preflight, so the page holds no question for ever."""

    from auto_research import run_access
    from auto_research.hitl.router import PREFLIGHT, open_queries, question_line
    from auto_research.monitor import RunMonitor
    from auto_research.schemas import HumanQuery, ResearchRequest
    from tests.ui_e2e import _in_thread, team

    crew = team(tmp_path, monkeypatch, "ui_hold")
    run_id = run_access.run_id_for(ResearchRequest(question=QUESTION), run_access.default_topology())
    path = run_access.ledger_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    ping = HumanQuery(kind="blocked", asked_by=PREFLIGHT, message="Reply to confirm this run's human-response "
                                                                   "channel is live.")

    async def killed_launch() -> None:  # what a launch killed during its channel ping leaves on the ledger
        monitor = RunMonitor(run_id=run_id, jsonl_path=path, chatter=10)
        await monitor.record("channel", "channel.message", level=3, actor=PREFLIGHT, summary="the launch ping",
                             data=question_line(ping))

    _in_thread(killed_launch())  # on its own loop: a module's open Playwright reads as a running loop here
    assert [q.query_id for q in open_queries(crew.ledger(run_id))] == [ping.id], "premise: the ping is open"
    try:
        assert crew.launch(QUESTION) == run_id
        crew.wait_for(run_id, "run.start")
        rows = crew.ledger(run_id)
        closed = [i for i, r in enumerate(rows) if r["event"] == "channel.reply.unanswered"
                  and r["data"].get("query_id") == ping.id]
        first_check = next(i for i, r in enumerate(rows) if r["event"].startswith("preflight."))
        assert len(closed) == 1 and closed[0] < first_check, (closed, first_check)
        assert open_queries(rows) == []
    finally:
        crew.stop_all()

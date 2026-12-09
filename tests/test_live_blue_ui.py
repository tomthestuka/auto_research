"""Live blue cell of the agent map (step 6b, row LV6b): one real run driven from the browser end to end.

Production throughout: the UI server (``ui.server.create_app``) on loopback, its built bundle in Playwright's
Chromium (``tests/ui_e2e.py``), the design view's Launch → ``run_access.launch`` → production's detached
backend (``python -m auto_research --human ui``) on the configured default team with real models, its
preflight, store and toolkit. Nothing is faked. The cell's one piece of configuration is its own config
folder (``AUTO_RESEARCH_CONFIG_DIR``): the configuration in force copied whole (the reviewer template without
its ``retire`` tool set: the run is on the real store, module live_close), with this machine's two
absent ``test_data`` folders (CLAUDE.md §13 "This machine": ``/data/fzhou``) pointed at an empty folder, so
the launch's ``toolkit_test_data`` check passes (only a coding chain's data tests read them).

The story, every step through the page: configure (the default team, the question), Check, Launch; watch the
units (starting seats under the root, a spawned analyst under its parent if one appears) and open
``analyst_lead``'s session; steer ``analyst_lead``; ``/status`` and its answer on the page; answer a question
the run asks, if one comes; Stop behind its confirmation; Resume behind its; watch the run go on; Stop again.

Spend: read from the ledger's ``cost_usd_total`` (the figure the page shows). Stop 1 at the first spawned
child working or at :data:`STOP1_USD`; stop 2 at a unit turn after the resume or at :data:`STOP2_USD`; any wait
ends at :data:`HARD_USD` and the run is stopped through the page wherever the story is. A detached watchdog
(:func:`watchdog`, its own process) stops the run through its socket at :data:`WATCHDOG_USD` if the cell has
not, and writes a heartbeat. The verdict is production's records (the ledger); a run with no model turn is
inconclusive. Logs: ``logs/dev/lv6b/<UTC>/`` (shots per step, the ledger copy, heartbeat, ``summary.md``).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.ui_e2e import browser  # noqa: F401 (the fixture)

pytestmark = [pytest.mark.live, pytest.mark.real_backend]

QUESTION = ("From the stored NICER spectrum of observation 6643010101, report the source's 0.5-10 keV count rate "
            "and compare it with one published value.")
STEER = "Keep it to one spectrum and one published value."
STATUS = "/status Who is working, and on what?"
ANSWER = "Use 0.5-10 keV."
STOP1_USD, STOP2_USD, HARD_USD, WATCHDOG_USD = 3.5, 6.5, 8.0, 8.5
#: The default team's starting seats under the root (config/topology.yaml).
SEATS = ("librarian_io", "analyst_lead")
ROOT = "reviewer"
LOG_ROOT = Path(__file__).resolve().parents[1] / "logs" / "dev" / "lv6b"
#: The two test_data folders this machine lacks (CLAUDE.md §13).
ABSENT_TEST_DATA = ("cygx1_ixpe", "cygx1_nustar")


#: The words a wait raises with (a ``RuntimeError``) once the spend reached :data:`HARD_USD`: the cell then
#: stops the run through the page wherever the story is.
OVER_BUDGET = "OVER BUDGET"


# ── the ledger ────────────────────────────────────────────────────────────────────────────────


#: Per run id, the ledger's last sequence before this cell's Launch: production's id for a request and team is
#: fixed, so an earlier attempt's lines may share the ledger; the cell reads only what its own launch wrote.
_LAUNCH_MARK: dict[str, int] = {}


def _all_rows(run_id: str) -> list[dict[str, Any]]:
    from auto_research import run_access
    from auto_research.monitor.events import read_rows

    path = run_access.ledger_path(run_id)
    return list(read_rows(path)) if path.is_file() else []


def _rows(run_id: str) -> list[dict[str, Any]]:
    """The run's ledger lines past this cell's launch mark (every line when none is set)."""
    mark = _LAUNCH_MARK.get(run_id, 0)
    return [r for r in _all_rows(run_id) if int(r.get("sequence") or 0) > mark]


def spend(rows: list[dict[str, Any]]) -> float:
    """The run's accumulated spend: the largest ``cost_usd_total`` any line carries (the page's figure)."""
    return max((float(r.get("cost_usd_total") or 0.0) for r in rows), default=0.0)


def _since(rows: list[dict[str, Any]], seq: int) -> list[dict[str, Any]]:
    return [r for r in rows if int(r.get("sequence") or 0) > seq]


def _last_seq(rows: list[dict[str, Any]]) -> int:
    return max((int(r.get("sequence") or 0) for r in rows), default=0)


def _events(rows: list[dict[str, Any]], event: str) -> list[dict[str, Any]]:
    return [r for r in rows if r.get("event") == event]


def _wait(run_id: str, found: Any, *, timeout: float, cap: float = HARD_USD) -> tuple[Any, list[dict]]:
    """Poll the ledger until ``found(rows)`` is truthy (returns it), the spend reaches ``cap`` (returns
    ``None``; a ``RuntimeError`` naming :data:`OVER_BUDGET` at :data:`HARD_USD`) or ``timeout`` seconds pass (returns ``None``)."""
    deadline = time.monotonic() + timeout
    while True:
        rows = _rows(run_id)
        hit = found(rows)
        if hit:
            return hit, rows
        if spend(rows) >= HARD_USD:
            raise RuntimeError(f"{OVER_BUDGET}: spend {spend(rows):.2f} reached {HARD_USD}")
        if spend(rows) >= cap or time.monotonic() > deadline:
            return None, rows
        time.sleep(3)


# ── the verdict (production's records) ───────────────────────────────────────────────────────


def _model_turns(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A unit's model call recorded (``<team>.<kind>.model_turn``): a resumed unit goes on in the turn it
    stopped in (CLAUDE.md §9.7), so a model turn, never a new ``unit.turn.start``, shows a resumed run at work."""
    return [r for r in rows if str(r.get("event", "")).endswith("model_turn")]


def ledger_verdict(rows: list[dict[str, Any]]) -> dict[str, bool]:
    """The cell's story read from a run's ledger alone (callable on a saved ``monitor.jsonl``): each step's
    claim, true when the ledger shows it. Steps 6-8 read the run's first two stops and the resume between."""
    def commands(part: list[dict], name: str) -> list[dict]:
        return [r["data"] for r in _events(part, "hitl.command") if (r.get("data") or {}).get("command") == name]

    def replies(part: list[dict], name: str) -> list[dict]:
        return [r["data"] for r in _events(part, "hitl.command.reply") if (r.get("data") or {}).get("command") == name]

    def stopped(part: list[dict]) -> bool:
        return (any(c.get("source") == "ui" for c in commands(part, "stop"))
                and any(r["data"].get("status") == "stopped" for r in _events(part, "run.end"))
                and any((r.get("data") or {}).get("reason") == "the run was stopped" for r in _events(part, "unit.end")))

    ends = [i for i, r in enumerate(rows) if r.get("event") == "run.end" and (r.get("data") or {}).get("status") == "stopped"]
    resumes = [i for i, r in enumerate(rows) if r.get("event") == "run.resume"]
    first = rows[:ends[0] + 1] if ends else rows
    channel = _events(rows, "preflight.human_channel")
    verdict = {
        "1 launched on ui alone, the ping not applicable": bool(_events(rows, "run.start")) and bool(channel)
        and "not applicable" in str(channel[0].get("data")),
        "2 a starting seat worked": any(r.get("actor") in SEATS for r in _events(first, "unit.turn.start")),
        "3 a steer from the UI accepted": any(c.get("source") == "ui" for c in commands(first, "steer"))
        and any(d.get("accepted") for d in replies(first, "steer")),
        "4 /status from the UI answered": any(c.get("source") == "ui" for c in commands(first, "status"))
        and any(d.get("accepted") for d in replies(first, "status")),
        "6 stop 1 from the UI": bool(ends) and stopped(first),
        "7 resumed and went on": bool(ends) and bool(resumes) and resumes[0] > ends[0]
        and bool(_model_turns(rows[resumes[0] + 1:])),
        "8 stop 2 from the UI": len(ends) > 1 and bool(resumes) and stopped(rows[resumes[0]:ends[1] + 1]),
    }
    return verdict


# ── the watchdog (its own process) ─────────────────────────────────────────────────────────────


def watchdog(run_id: str, log: str, cap: float = WATCHDOG_USD) -> None:
    """Every 10 s: a heartbeat line (spend, running, last event) in ``<log>/heartbeat.log``; at
     ``cap`` (default :data:`WATCHDOG_USD`) with the run running, ``/stop`` through its socket (once a minute at most). Ends when
    ``<log>/done`` exists, or after 4 h."""
    import asyncio

    from auto_research import run_access

    folder = Path(log)
    beat = folder / "heartbeat.log"
    stopped_at = 0.0
    end = time.monotonic() + 4 * 3600
    while time.monotonic() < end and not (folder / "done").exists():
        rows = _rows(run_id)
        running = run_access.is_running(run_id)
        last = rows[-1] if rows else {}
        cost = spend(rows)
        line = (f"{datetime.now(UTC):%H:%M:%S} spend={cost:.3f} running={running} "
                f"last={last.get('event')}/{last.get('actor')} seq={last.get('sequence')}")
        if running and cost >= cap and time.monotonic() - stopped_at > 60:
            stopped_at = time.monotonic()
            try:
                async def stop() -> None:
                    async with run_access.connect(run_id) as client:
                        await client.post("/stop", json={}, timeout=60)

                asyncio.run(stop())  # the watchdog's own process: no Playwright loop here
                line += " ALERT watchdog sent /stop"
            except Exception as exc:  # noqa: BLE001 - logged; tried again next minute
                line += f" ALERT watchdog /stop failed: {exc!r}"
        with beat.open("a", encoding="utf-8") as out:
            out.write(line + "\n")
        time.sleep(10)


def _start_watchdog(run_id: str, log: Path, cap: float = WATCHDOG_USD) -> subprocess.Popen:
    code = f"from tests.test_live_blue_ui import watchdog; watchdog({run_id!r}, {str(log)!r}, {cap!r})"
    return subprocess.Popen([sys.executable, "-c", code], start_new_session=True,
                            stdout=(log / "watchdog.out").open("w"), stderr=subprocess.STDOUT)


# ── the page ──────────────────────────────────────────────────────────────────────────────────


def _expect():
    from playwright.sync_api import expect

    return expect


def _node(page: Any, instance: str) -> Any:
    return page.get_by_role("region", name="Team map").get_by_role("button", name=re.compile(rf"^{instance}\b"))


def _edge(page: Any, parent: str, child: str) -> Any:
    return page.locator(f'[data-testid="rf__edge-{parent}->{child}:solid"]')


def _run_link(page: Any, run_id: str) -> Any:
    """The sidebar's link to run ``run_id``, found by its href: two runs may share a question (an earlier
    attempt of the same request), never an id."""
    return page.get_by_role("navigation", name="Runs").locator(f'a[href="/runs/{run_id}"]')


def _reads(state: str) -> Any:
    """A run link's accessible name in ``state``: its state in words and its cost."""
    return re.compile(rf"\b{state}\b.*\$\s?\d", re.S)


def _conversation(page: Any) -> Any:
    # ui_attention row A: the dock holds the thread beside an open inspector, never behind a tab
    return page.get_by_role("region", name="Conversation")


def _plain_phrase(text: str) -> str | None:
    """A run of plain words from the last line of ``text`` (markdown marks dropped), to find it on the page."""
    for line in reversed([l for l in text.splitlines() if l.strip()]):
        words = re.findall(r"[A-Za-z][A-Za-z']+", line)
        if len(words) >= 4:
            return " ".join(words[:4])
    return None


# ── the cell ──────────────────────────────────────────────────────────────────────────────────


def _cell_config(log: Path) -> Path:
    """The configuration in force copied whole; only the absent test_data folders changed, and the
    reviewer template without its ``retire`` tool set (``live_team.without_retire``: the run is on the real
    store)."""
    import yaml

    from auto_research.config_paths import config_dir

    folder = log / "config"
    shutil.copytree(config_dir(), folder, ignore=shutil.ignore_patterns(".env*"))  # the configuration in force
    empty = log / "empty_test_data"
    empty.mkdir()
    path = folder / "orchestration.yaml"
    settings = yaml.safe_load(path.read_text(encoding="utf-8"))
    for name in ABSENT_TEST_DATA:
        assert name in settings["test_data"], f"premise: test_data names {name}"
        settings["test_data"][name] = str(empty)
    path.write_text(yaml.safe_dump(settings, sort_keys=False), encoding="utf-8")
    from tests.live_team import without_retire

    return without_retire(folder)  # the real store: the reviewer retires no real product (main 2026-12-08)


def test_a_real_run_is_launched_watched_steered_stopped_and_resumed_from_the_browser(monkeypatch, browser):
    from auto_research import run_access
    from auto_research.config_paths import CONFIG_DIR_ENV
    from tests.ui_e2e import site

    expect = _expect()
    log = LOG_ROOT / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    log.mkdir(parents=True)
    monkeypatch.setenv(CONFIG_DIR_ENV, str(_cell_config(log)))
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    notes: list[str] = [f"# LV6b {log.name}", "", f"question: {QUESTION}", "",
                        "config: the repository's config/ with test_data "
                        f"{', '.join(ABSENT_TEST_DATA)} -> an empty folder (this machine lacks /data/fzhou; "
                        "CLAUDE.md §13)", ""]
    shot = iter(range(1, 100))
    run_id: str | None = None
    dog: subprocess.Popen | None = None
    failures: list[str] = []

    def snap(page: Any, name: str) -> None:
        page.screenshot(path=str(log / f"{next(shot):02d}-{name}.png"))

    def note(text: str) -> None:
        notes.append(f"- {text}")
        (log / "summary.md").write_text("\n".join(notes) + "\n", encoding="utf-8")

    def check(ok: bool, what: str) -> None:
        note(("PASS " if ok else "FAIL ") + what)
        if not ok:
            failures.append(what)

    def stop_through_page(page: Any, label: str) -> list[dict]:
        before = _last_seq(_rows(run_id))
        page.get_by_role("button", name="Stop").first.click()
        page.get_by_role("alertdialog").get_by_role("button", name="Stop run").click()
        snap(page, f"{label}-confirmed")
        ended, rows = _wait(run_id, lambda rows: [r for r in _events(_since(rows, before), "run.end")],
                            timeout=600, cap=1e9)
        check(bool(ended) and ended[-1]["data"].get("status") == "stopped",
              f"{label}: run.end stopped ({ended[-1]['data'] if ended else 'none'})")
        expect(_run_link(page, run_id)).to_have_accessible_name(_reads("stopped"), timeout=120_000)
        snap(page, f"{label}-stopped")
        after = _since(rows, before)
        commands = [(r["data"].get("command"), r["data"].get("source")) for r in _events(after, "hitl.command")]
        check(("stop", "ui") in commands, f"{label}: hitl.command stop source ui")
        ended_units = [r["data"] for r in _events(after, "unit.end")]
        check(any(d.get("reason") == "the run was stopped" for d in ended_units),
              f"{label}: unit.end 'the run was stopped' ({len(ended_units)} units ended)")
        note(f"{label}: spend {spend(rows):.2f}")
        return rows

    with site(None) as ui:
        try:
            # 1. configure, Check, Launch.
            page = ui.open(browser, "/new")
            page.set_viewport_size({"width": 1440, "height": 900})
            page.get_by_role("textbox", name="Question").fill(QUESTION)
            expect(_node(page, ROOT)).to_be_visible(timeout=60_000)
            snap(page, "new-run")
            page.get_by_role("button", name="Check").click()
            expect(page.get_by_text("No problems found")).to_be_visible(timeout=180_000)
            check(True, "1 configure: the default team checks clean")
            from auto_research.schemas import ResearchRequest

            expected = run_access.run_id_for(ResearchRequest(question=QUESTION), run_access.default_topology())
            _LAUNCH_MARK[expected] = _last_seq(_all_rows(expected))
            note(f"launch mark: {expected} seq {_LAUNCH_MARK[expected]} (an earlier attempt's lines before it)")
            page.get_by_role("button", name="Launch").click()
            # An earlier attempt that reached run.start holds production's id for this request and team: the
            # duplicate popover offers a new run (production's own path, new_id), which this cell takes.
            fresh = page.get_by_role("alertdialog").get_by_role("button", name="Launch as new run")
            try:
                fresh.wait_for(timeout=20_000)
                snap(page, "duplicate")
                fresh.click()
                note("the duplicate popover: launched as a new run")
            except Exception:  # noqa: BLE001 - no earlier run under this id: Launch went straight on
                pass
            page.wait_for_url(re.compile(r"/runs/[^/?]+"), timeout=300_000)
            run_id = re.search(r"/runs/([^/?]+)", page.url)[1]
            if run_id != expected:
                _LAUNCH_MARK[run_id] = 0
            note(f"run id {run_id}")
            dog = _start_watchdog(run_id, log)
            started, rows = _wait(run_id, lambda rows: _events(rows, "run.start") or [
                r for r in _events(rows, "run.end")], timeout=1800)
            snap(page, "launched")
            if not started or started[0]["event"] != "run.start":
                pytest.fail(f"inconclusive: the run did not start ({started[0]['data'] if started else 'timeout'})")
            check(True, "1 launch: run.start (preflight passed) on --human ui")

            # 2. watch: a starting seat works under the root; open analyst_lead's session.
            seat_turn, rows = _wait(run_id, lambda rows: [r for r in _events(rows, "unit.turn.start")
                                                           if r.get("actor") in SEATS], timeout=1800)
            if not [r for r in rows if r.get("event", "").endswith("model_turn")]:
                pytest.fail("inconclusive: no model turn")
            check(bool(seat_turn), f"2 a starting seat's turn ({seat_turn[0]['actor'] if seat_turn else 'none'})")
            for seat in SEATS:
                expect(_node(page, seat)).to_be_visible(timeout=60_000)
                expect(_edge(page, ROOT, seat)).to_have_count(1)
            check(True, "2 the starting seats drawn under the root")
            expect(_node(page, seat_turn[0]["actor"] if seat_turn else ROOT)).to_have_attribute(
                "data-status", re.compile("working|waiting|filed"), timeout=120_000)
            snap(page, "watch")
            _node(page, "analyst_lead").click()
            session = page.get_by_role("region", name="Session analyst_lead")
            expect(session).to_be_visible()
            snap(page, "session-analyst_lead")
            check(True, "2 analyst_lead's session opens")

            # 3. steer analyst_lead.
            before = _last_seq(_rows(run_id))
            session.get_by_role("textbox", name="Steer analyst_lead").fill(STEER)
            session.get_by_role("button", name="Steer analyst_lead").click()
            replied, rows = _wait(run_id, lambda rows: [r for r in _events(_since(rows, before), "hitl.command.reply")
                                                        if r["data"].get("command") == "steer"], timeout=120, cap=1e9)
            commands = [r["data"] for r in _events(_since(rows, before), "hitl.command")]
            check(any(c.get("command") == "steer" and c.get("source") == "ui" and c.get("to") == "analyst_lead"
                      for c in commands), "3 hitl.command steer to analyst_lead source ui")
            check(bool(replied) and replied[0]["data"].get("accepted") is True, "3 the steer accepted")
            put = [r for r in _events(_since(rows, before), "inbox.put")
                   if (r.get("data") or {}).get("kind") == "steer" and (r.get("data") or {}).get("to") == "analyst_lead"]
            check(bool(put), "3 inbox.put kind steer to analyst_lead")
            snap(page, "steered")

            # 4. /status and its answer on the page.
            talk = _conversation(page)
            before = _last_seq(_rows(run_id))
            talk.get_by_role("textbox", name="Message").fill(STATUS)
            talk.get_by_role("button", name="Send").click()
            answered, rows = _wait(run_id, lambda rows: [r for r in _events(_since(rows, before), "hitl.command.reply")
                                                         if r["data"].get("command") == "status"], timeout=600, cap=1e9)
            check(bool(answered) and answered[0]["data"].get("accepted") is True,
                  f"4 /status answered ({(answered[0]['data'].get('reply') or '')[:200]!r})" if answered else
                  "4 /status answered (none within 600 s)")
            phrase = _plain_phrase(answered[0]["data"].get("reply") or "") if answered else None
            if phrase:
                expect(talk.get_by_text(phrase).first).to_be_visible(timeout=60_000)
                check(True, f"4 the status answer on the page ('{phrase}')")
            commands = [(r["data"].get("command"), r["data"].get("source")) for r in _events(rows, "hitl.command")]
            check(("status", "ui") in commands, "4 hitl.command status source ui")
            snap(page, "status")

            # 5./6. watch to stop 1, answering a question the run asks.
            seat_names = {ROOT, *SEATS, "overseer"}

            def spawned_working(rows: list[dict]) -> list[dict]:
                spawned = {r["data"].get("instance") for r in _events(rows, "unit.spawn")
                           if (r.get("data") or {}).get("parent") and r["data"].get("instance") not in seat_names}
                return [r for r in _events(rows, "unit.turn.start") if r.get("actor") in spawned]

            answered_query = False
            deadline = time.monotonic() + 1800
            while time.monotonic() < deadline:
                hit, rows = _wait(run_id, spawned_working, timeout=30, cap=STOP1_USD)
                if hit or spend(rows) >= STOP1_USD:
                    break
                open_q = [q for q in run_access.open_questions(run_id) if q.open and q.kind == "question"]
                if open_q and not answered_query:
                    talk = _conversation(page)
                    talk.get_by_role("textbox", name="Message").fill(ANSWER)
                    talk.get_by_role("button", name="Send").click()
                    reply, rows = _wait(run_id, lambda rows: [r for r in _events(rows, "channel.reply")
                                                              if (r.get("data") or {}).get("source") == "ui"],
                                        timeout=120, cap=1e9)
                    check(bool(reply), "5 a question answered from the page (channel.reply source ui)")
                    answered_query = True
                    snap(page, "answered")
            if not answered_query:
                note("5 no question to the human before stop 1 (recorded, not failed)")
            rows = _rows(run_id)
            spawned = sorted({r["data"].get("instance"): r["data"].get("parent") for r in _events(rows, "unit.spawn")
                              if (r.get("data") or {}).get("parent")
                              and r["data"].get("instance") not in seat_names}.items())
            for child, parent in spawned:
                expect(_node(page, child)).to_be_visible(timeout=60_000)
                expect(_edge(page, parent, child)).to_have_count(1)
            note(f"2 spawned units under their parents: {spawned or 'none spawned (recorded, not failed)'}")
            shown = [r for r in _events(rows, "inbox.shown") if (r.get("data") or {}).get("to") == "analyst_lead"]
            note(f"3 analyst_lead read batches after the steer: {len(shown)} inbox.shown")
            snap(page, "before-stop-1")
            rows = stop_through_page(page, "6 stop 1")

            # 7. Resume, and watch it go on.
            before = _last_seq(rows)
            page.get_by_role("button", name="Resume").click()
            page.get_by_role("alertdialog").get_by_role("button", name="Resume").click()
            resumed, rows = _wait(run_id, lambda rows: _events(_since(rows, before), "run.resume") or [
                r for r in _events(_since(rows, before), "run.end")], timeout=1800)
            check(bool(resumed) and resumed[0]["event"] == "run.resume",
                  f"7 run.resume ({resumed[0]['event'] if resumed else 'none'})")
            expect(_run_link(page, run_id)).to_have_accessible_name(_reads("running"), timeout=120_000)
            snap(page, "resumed")
            mark = _last_seq(rows)
            went_on, rows = _wait(run_id, lambda rows: _model_turns(_since(rows, mark)),
                                  timeout=1800, cap=STOP2_USD)
            check(bool(went_on), f"7 the resumed run goes on ({went_on[0]['event']}/{went_on[0].get('actor')})"
                  if went_on else "7 the resumed run goes on (no turn)")
            snap(page, "going-on")

            # 8. Stop again.
            rows = stop_through_page(page, "8 stop 2")
        except RuntimeError as exc:
            if not str(exc).startswith(OVER_BUDGET):
                raise
            note(f"{exc}; stopping through the page")
            failures.append(str(exc))
            if run_id and run_access.is_running(run_id):
                stop_through_page(page, "cap stop")
        finally:
            if run_id and run_access.is_running(run_id):
                from tests.ui_e2e import _in_thread

                async def stop() -> None:
                    async with run_access.connect(run_id) as client:
                        await client.post("/stop", json={}, timeout=60)

                try:  # a loop of its own: the open sync Playwright holds this thread's loop
                    _in_thread(stop())
                except Exception as exc:  # noqa: BLE001 - a run still starting takes no command: SIGTERM below
                    note(f"finally: /stop through the socket failed ({exc!r})")
                deadline = time.monotonic() + 300
                while run_access.is_running(run_id) and time.monotonic() < deadline:
                    time.sleep(2)
                if run_access.is_running(run_id):  # still starting: its process ended as a person ends it
                    subprocess.run(["pkill", "-TERM", "-f", f"python -m auto_research .*--run-id {run_id}"], check=False)
                    deadline = time.monotonic() + 120
                    while run_access.is_running(run_id) and time.monotonic() < deadline:
                        time.sleep(2)
                note(f"finally: the run stopped (running now: {run_access.is_running(run_id)})")
            (log / "done").write_text("done\n")
            if run_id:
                rows = _rows(run_id)
                shutil.copy(run_access.ledger_path(run_id), log / "monitor.jsonl")
                note(f"spend total {spend(rows):.2f} USD; run state {run_access.run_summary(run_id).state}")
                for claim, shown in ledger_verdict(_all_rows(run_id)).items():
                    note(f"ledger verdict: {'PASS' if shown else 'FAIL'} {claim}")
                assert spend(rows) <= 10.0, f"spend {spend(rows):.2f} over the $10 cap"
            if dog is not None:
                dog.wait(timeout=60)
    assert not failures, failures


#: The stopped run a resume-only rerun takes up (main's ruling 2026-12-08: steps 1-6 stand from rerun 2, whose
#: run this is; this function plays steps 7-8 on it). Unset: the function is skipped.
RESUME_RUN_ENV = "AR_LV6B_RESUME_RUN"
#: Stop 2 at this ledger total of the resumed run, and the watchdog's stop (main's ruling for the resume-only rerun).
RESUME_STOP_USD, RESUME_WATCHDOG_USD = 7.0, 7.5


def test_a_stopped_real_run_is_resumed_and_stopped_again_from_the_browser(monkeypatch, browser):
    """Steps 7-8 on rerun 2's stopped run (``$AR_LV6B_RESUME_RUN``): open its page by href, Resume behind its
    confirmation, wait for a unit's turn after ``run.resume``, then Stop 2 through the page, at that turn or at
    :data:`RESUME_STOP_USD` of the run's ledger total, whichever first; the watchdog stops it at
    :data:`RESUME_WATCHDOG_USD`. The verdict is the ledger's."""
    from auto_research import run_access
    from auto_research.config_paths import CONFIG_DIR_ENV
    from tests.ui_e2e import site

    run_id = os.environ.get(RESUME_RUN_ENV)
    if not run_id:
        pytest.skip(f"a resume-only rerun names its stopped run in ${RESUME_RUN_ENV}")
    expect = _expect()
    log = LOG_ROOT / (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "_resume")
    log.mkdir(parents=True)
    monkeypatch.setenv(CONFIG_DIR_ENV, str(_cell_config(log)))
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    notes = [f"# LV6b resume-only {log.name}", "", f"run {run_id} (rerun 2's; its steps 1-6 stand)", ""]
    failures: list[str] = []
    shot = iter(range(1, 100))

    def note(text: str) -> None:
        notes.append(f"- {text}")
        (log / "summary.md").write_text("\n".join(notes) + "\n", encoding="utf-8")

    def check(ok: bool, what: str) -> None:
        note(("PASS " if ok else "FAIL ") + what)
        if not ok:
            failures.append(what)

    def snap(page: Any, name: str) -> None:
        page.screenshot(path=str(log / f"{next(shot):02d}-{name}.png"))

    assert run_access.run_summary(run_id).state == "stopped", "premise: the run is stopped"
    mark = _last_seq(_all_rows(run_id))
    start_total = spend(_all_rows(run_id))
    note(f"start: ledger seq {mark}, ledger total {start_total:.3f}")
    dog = _start_watchdog(run_id, log, RESUME_WATCHDOG_USD)
    with site(None) as ui:
        try:
            page = ui.open(browser, f"/runs/{run_id}")
            page.set_viewport_size({"width": 1440, "height": 900})
            expect(_run_link(page, run_id)).to_have_accessible_name(_reads("stopped"), timeout=60_000)
            snap(page, "stopped")
            # 7. Resume, and watch it go on.
            page.get_by_role("button", name="Resume").click()
            page.get_by_role("alertdialog").get_by_role("button", name="Resume").click()
            snap(page, "resume-confirmed")
            resumed, rows = _wait(run_id, lambda rows: _events(_since(rows, mark), "run.resume") or [
                r for r in _events(_since(rows, mark), "run.end")], timeout=1800, cap=1e9)
            check(bool(resumed) and resumed[0]["event"] == "run.resume",
                  f"7 run.resume ({resumed[0]['event'] if resumed else 'none'})")
            expect(_run_link(page, run_id)).to_have_accessible_name(_reads("running"), timeout=120_000)
            snap(page, "resumed")
            after = _last_seq(rows)
            went_on, rows = _wait(run_id, lambda rows: _model_turns(_since(rows, after)),
                                  timeout=1800, cap=RESUME_STOP_USD)
            check(bool(went_on), f"7 a model turn after run.resume ({went_on[0].get('actor')})" if went_on
                  else f"7 a model turn after run.resume (none; ledger total {spend(rows):.2f})")
            snap(page, "going-on")
            # 8. Stop again.
            before = _last_seq(_all_rows(run_id))
            page.get_by_role("button", name="Stop").first.click()
            page.get_by_role("alertdialog").get_by_role("button", name="Stop run").click()
            ended, rows = _wait(run_id, lambda rows: _events(_since(rows, before), "run.end"), timeout=600, cap=1e9)
            check(bool(ended) and ended[-1]["data"].get("status") == "stopped",
                  f"8 stop 2: run.end stopped ({ended[-1]['data'].get('status') if ended else 'none'})")
            expect(_run_link(page, run_id)).to_have_accessible_name(_reads("stopped"), timeout=120_000)
            snap(page, "stopped-again")
            tail = _since(rows, before)
            commands = [(r["data"].get("command"), r["data"].get("source")) for r in _events(tail, "hitl.command")]
            check(("stop", "ui") in commands, "8 hitl.command stop source ui")
            ended_units = [r["data"].get("reason") for r in _events(tail, "unit.end")]
            check("the run was stopped" in ended_units,
                  f"8 unit.end 'the run was stopped' ({len(ended_units)} units ended)")
            resume_cmds = [r for r in _events(_since(_all_rows(run_id), mark), "hitl.command")
                           if (r.get("data") or {}).get("command") == "resume"]
            note(f"7 a hitl.command resume line: {'present' if resume_cmds else 'none (a resume is a new backend; the ledger names no source for it)'}")
        except RuntimeError as exc:
            if not str(exc).startswith(OVER_BUDGET):
                raise
            note(f"{exc}; stopping through the page")
            failures.append(str(exc))
        finally:
            if run_access.is_running(run_id):
                from tests.ui_e2e import _in_thread

                async def stop() -> None:
                    async with run_access.connect(run_id) as client:
                        await client.post("/stop", json={}, timeout=60)

                try:
                    _in_thread(stop())
                except Exception as exc:  # noqa: BLE001 - a run still starting takes no command: SIGTERM below
                    note(f"finally: /stop through the socket failed ({exc!r})")
                deadline = time.monotonic() + 300
                while run_access.is_running(run_id) and time.monotonic() < deadline:
                    time.sleep(2)
                if run_access.is_running(run_id):
                    subprocess.run(["pkill", "-TERM", "-f", f"python -m auto_research .*--run-id {run_id}"], check=False)
                note(f"finally: the run stopped (running now: {run_access.is_running(run_id)})")
            (log / "done").write_text("done\n")
            shutil.copy(run_access.ledger_path(run_id), log / "monitor.jsonl")
            total = spend(_all_rows(run_id))
            note(f"ledger total {total:.3f} USD (this leg {total - start_total:.3f}); run state {run_access.run_summary(run_id).state}")
            for claim, shown in ledger_verdict(_all_rows(run_id)).items():
                note(f"ledger verdict: {'PASS' if shown else 'FAIL'} {claim}")
            dog.wait(timeout=60)
    assert spend(_all_rows(run_id)) <= 9.9, "the cap"
    assert not failures, failures

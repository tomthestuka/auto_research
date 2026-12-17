"""The browser scaffold of ``tests/test_ui_e2e.py`` (row E2 of module ui_e2e, ``tmp_plan_module_ui_e2e.md``):
Playwright's Chromium, the UI server on loopback in this process, and a team of scripted detached runs.

- ``browser`` (pytest fixture, module scope): Playwright's Chromium, headless: the build the installed
  ``playwright`` pins (``python -m playwright install chromium``), else the executable ``$CHROMIUM`` names
  (the mockup's variable), else the test is skipped naming why. Not session scope: while Playwright's sync
  API is open its event loop reads as running on the main thread, so another file's ``asyncio.run`` in the
  same worker would fail; pytest closes a module's fixtures before it runs another module's test.
- ``team(tmp_path, monkeypatch, scenario) -> Team``: production's detached runs on the fixture toolkit through
  ``tests/resume_backend.py``'s scenario ``scenario`` (one scaffold with ``tests/test_resume_e2e.py``:
  ``resume_backend.prepare``), the human channel production's ``ui`` (the backend keeps production's handler
  for a run attended on ``ui``: the browser is the person; on any other channel its scripted connector
  answers, and serves the legs of a scenario that name no human), report formats ``jsonl`` and ``html``, the
  human's window long enough for a person; every run it started is stopped (``/stop`` through its socket,
  else SIGTERM to its backend) and its lock released when its ``site`` closes; at the process's exit every
  backend it spawned that still lives gets SIGTERM (by pid, checked to be ours: a test that failed before its
  ``site`` leaves none behind).
- ``Team``: ``launch(question) -> run_id`` (``run_access.launch`` with the configured topology, channel
  ``ui``); ``leg(n)`` (the leg the next backend runs); ``release(run_id)`` (a scenario's held call goes on);
  ``running(run_id)``; ``run_ids()`` (every run under the runtime folder); ``ledger(run_id) -> rows``;
  ``wait_for(run_id, event, *, actor=None, text="", timeout=60) -> row`` (the first ledger row whose event
  ends with ``event``, of ``actor``, whose data holds ``text``); ``calls_of(member) -> [{"leg", "member", "n",
  "text", ...}]`` (what each scripted model call was sent); ``refuse_in_seat(seat)`` / ``restore_seat(seat)``
  (the open seat form's first author-tools toolkit set to one the run's contract lacks, which the launch
  check refuses, and back to the one it held); ``stop_all()``.
- ``site(team)`` (context manager) -> ``Site``: production's app (``ui.server.create_app``, the built bundle)
  served by uvicorn on a free loopback port in a thread; ``open(browser, path) -> Page`` (a new browser
  context signed in through the sign-in link, then at ``path``); ``restart()`` (the server shut down and
  started again on the same port with a new token, as a person restarting ``python -m ui.server``);
  ``post(path, json=None) -> httpx.Response`` (signed in, with our Origin). On exit: its browser contexts
  closed, the team's runs stopped (none for ``site(None)``: a live cell stops its own run), the server shut down.
- ``csp_violations(page) -> list[str]``: a live list of every CSP violation the page reported
  (``securitypolicyviolation`` events and "Refused to" console errors), from the page's first script on
  (every page of a ``Site.open`` context is watched from its creation).
- ``older_request_run(team) -> run_id``: a stopped run whose ``run.start`` recorded a request today's
  ``ResearchRequest`` does not read (written through production's monitor).
"""

from __future__ import annotations

import asyncio
import atexit
import json
import os
import secrets
import signal
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
#: The built web bundle the UI server serves.
DIST = REPO / "ui" / "web" / "dist"
#: The toolkit the refused seat edit names: the run's contract declares none of that name.
NO_TOOLKIT = "no_such_toolkit"
#: The UI team's settings over the scaffold's: report.html published; a person's window to answer.
UI_CONFIG = {"report_formats": ["jsonl", "html"], "human_response_timeout_s": 600}
#: How a violation is told by the init script every watched page runs (a console line Chromium's own
#: "Refused to …" lines join).
_VIOLATION = "securitypolicyviolation:"
_WATCH = ("document.addEventListener('securitypolicyviolation', (e) => console.error("
          f"'{_VIOLATION} ' + e.violatedDirective + ' ' + e.blockedURI), true)")

#: Every team of this process, stopped at its exit too (a backend never outlives the test session).
_TEAMS: list["Team"] = []


# Module scope, not session: an open sync Playwright makes asyncio.run fail in later files on the same worker.
@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    """Playwright's Chromium, headless: the pinned build, else ``$CHROMIUM``; skipped naming why."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        pytest.skip(f"the browser tests need the playwright package ({exc})")
    with sync_playwright() as playwright:
        pinned = Path(playwright.chromium.executable_path)
        named = os.environ.get("CHROMIUM")
        if pinned.is_file():
            chosen = None
        elif named and Path(named).is_file():
            chosen = named
        else:
            pytest.skip(f"no Chromium: the pinned build {pinned} is not installed (python -m playwright install "
                        "chromium) and $CHROMIUM names " + (f"{named}, not a file" if named else "nothing"))
        launched = playwright.chromium.launch(headless=True, executable_path=chosen)
        try:
            yield launched
        finally:
            launched.close()


def _in_thread(coroutine: Any) -> Any:
    """Run ``coroutine`` to its end on a loop of its own in a thread (Playwright's sync API owns this one's)."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = asyncio.run(coroutine)
        except BaseException as exc:  # noqa: BLE001 - handed to the caller
            box["error"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


class Team:
    """Production's detached runs of one scenario (``tests/resume_backend.py``), attended on ``ui``."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str) -> None:
        from tests.resume_backend import RELEASE_ENV, prepare

        self.monkeypatch, self.tmp_path = monkeypatch, tmp_path
        self.pids: list[int] = []
        self.toolkit_root = prepare(tmp_path, monkeypatch, config=UI_CONFIG, spawned=self.pids.append)
        self.config = tmp_path / "config"
        self.calls = tmp_path / "calls.jsonl"
        self.released = tmp_path / "release"
        self.released.mkdir()
        self._seat_toolkit = ""
        for name, value in (("AR_RESUME_SCENARIO", scenario), ("AR_RESUME_KILL", ""),
                            ("AR_RESUME_CALLS", str(self.calls)), (RELEASE_ENV, str(self.released))):
            monkeypatch.setenv(name, value)
        self.leg(1)
        _TEAMS.append(self)

    # -- runs ------------------------------------------------------------------------------------

    def leg(self, n: int) -> None:
        """The leg the next backend (a launch or a resume) runs."""
        self.monkeypatch.setenv("AR_RESUME_LEG", str(n))

    def launch(self, question: str) -> str:
        """``run_access.launch`` of ``question`` on the configured topology, attended on ``ui``."""
        from auto_research import run_access
        from auto_research.schemas import ResearchRequest

        return run_access.launch(ResearchRequest(question=question), run_access.default_topology(), channel="ui")

    def release(self, run_id: str) -> None:
        """A scenario's held call (``resume_backend.released``) goes on."""
        (self.released / run_id).touch()

    def running(self, run_id: str) -> bool:
        from auto_research import run_access

        return run_access.is_running(run_id)

    def run_ids(self) -> list[str]:
        from auto_research import run_access

        return [run.id for run in run_access.runs()]

    def ledger(self, run_id: str) -> list[dict[str, Any]]:
        from auto_research import run_access
        from auto_research.monitor.events import read_rows

        path = run_access.ledger_path(run_id)
        return list(read_rows(path)) if path.is_file() else []

    def wait_for(self, run_id: str, event: str, *, actor: str | None = None, text: str = "",
                 timeout: float = 60) -> dict[str, Any]:
        """The first ledger row whose event ends with ``event``, of ``actor`` (any when ``None``), whose data
        holds ``text``; fails after ``timeout`` seconds naming the ledger's last rows."""
        deadline = time.monotonic() + timeout
        while True:
            rows = self.ledger(run_id)
            for row in rows:
                if (row["event"].endswith(event) and actor in (None, row.get("actor"))
                        and text in json.dumps(row.get("data") or {}, default=str)):
                    return row
            if time.monotonic() > deadline:
                tail = [(r["event"], r.get("actor")) for r in rows[-12:]]
                raise AssertionError(f"{run_id}'s ledger held no {event!r} of {actor!r} with {text!r} within "
                                     f"{timeout:g} s; its last rows: {tail}")
            time.sleep(0.2)

    def calls_of(self, member: str) -> list[dict[str, Any]]:
        """What each scripted model call of ``member`` was sent, every leg, in order."""
        lines = self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []
        return [call for call in map(json.loads, lines) if call["member"] == member]

    def stop_all(self) -> None:
        """Stop every run still running under the runtime folder: ``/stop`` through its UI socket, then its
        lock awaited; a run whose socket does not take it (still starting) gets SIGTERM, as a person's."""
        from auto_research import run_access

        for run_id in self.run_ids():
            if not run_access.is_running(run_id):
                continue
            try:
                _in_thread(_socket_stop(run_id))
            except Exception:  # noqa: BLE001 - the backend is ended by signal below
                pass
            if not _gone(run_id, 60):
                for pid in self.pids:
                    _terminate(pid)
        for pid in self.pids:  # a backend not yet holding its lock; checked ours
            _terminate(pid)

    # -- the seat form ----------------------------------------------------------------------------

    def _toolkit_field(self, seat: Any) -> Any:
        return seat.get_by_role("textbox", name="Author tools", exact=True)

    def refuse_in_seat(self, seat: Any) -> None:
        """Set the open seat form's author tools (comma-separated, ui_attention row D) to one toolkit the run's
        contract lacks (the launch check refuses it: a pipeline target no toolkit of the run is)."""
        field = self._toolkit_field(seat)
        self._seat_toolkit = field.input_value()
        field.fill(NO_TOOLKIT)

    def restore_seat(self, seat: Any) -> None:
        """Put back the toolkit the seat form held before :meth:`refuse_in_seat`."""
        assert self._seat_toolkit, "refuse_in_seat came first"
        self._toolkit_field(seat).fill(self._seat_toolkit)


async def _socket_stop(run_id: str) -> None:
    from auto_research import run_access

    async with run_access.connect(run_id) as client:
        await client.post("/stop", json={}, timeout=30)


def _gone(run_id: str, timeout: float) -> bool:
    from auto_research import run_access

    deadline = time.monotonic() + timeout
    while run_access.is_running(run_id):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.2)
    return True


def _ours(pid: int) -> bool:
    """Whether ``pid`` is still one of this scaffold's backends (``-m tests.resume_backend``), not a process
    that took its number since."""
    try:
        return b"tests.resume_backend" in Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False


def _terminate(pid: int, timeout: float = 60) -> None:
    """SIGTERM ``pid`` (the CLI's own stop on a run's process) and wait for its exit; nothing if it is gone or
    no longer our backend."""
    if not _ours(pid):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.2)


@atexit.register
def _stop_every_team() -> None:
    """At the process's exit, every backend a team spawned and still alive gets SIGTERM, by its recorded pid
    alone: the test's runtime folder is no longer configured then (its monkeypatch undone), so nothing here
    reads a runtime folder, which would be the machine's own."""
    for team in _TEAMS:
        for pid in team.pids:
            _terminate(pid)


def team(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str) -> Team:
    return Team(tmp_path, monkeypatch, scenario)


class Site:
    """Production's UI app served on a loopback port in a thread, signed in for each page it opens."""

    def __init__(self, team: Team | None) -> None:
        from tests.ports import free_ports

        self.team = team
        (self.port,) = free_ports(1)
        self.url = f"http://127.0.0.1:{self.port}"
        self.contexts: list[Any] = []
        self._start()

    def _start(self) -> None:
        import uvicorn

        from ui.server import create_app

        assert (DIST / "index.html").is_file(), f"the web bundle is built ({DIST})"
        self.token = secrets.token_urlsafe(32)
        app = create_app(token=self.token, port=self.port, dist=DIST)
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning",
                                                    proxy_headers=False))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 20
        while not self.server.started:
            assert time.monotonic() < deadline and self.thread.is_alive(), "the UI server started"
            time.sleep(0.05)

    def _shutdown(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=40)
        assert not self.thread.is_alive(), "the UI server shut down"

    def restart(self) -> None:
        """Shut the server down and start it again on the same port with a new token."""
        self._shutdown()
        self._start()

    def open(self, browser: Any, path: str) -> Any:
        """A new browser context, signed in through the sign-in link, its page at ``path``."""
        context = browser.new_context(base_url=self.url)
        context.add_init_script(_WATCH)
        context.on("page", _watch)
        self.contexts.append(context)
        page = context.new_page()
        page.goto(f"/auth?token={self.token}")
        page.goto(path)
        return page

    def post(self, path: str, json: Any = None) -> Any:
        """``POST path`` signed in, with our Origin."""
        import httpx

        with httpx.Client(base_url=self.url, timeout=120) as client:
            client.get("/auth", params={"token": self.token})
            return client.post(path, json=json, headers={"Origin": self.url})

    def close(self) -> None:
        for context in self.contexts:
            try:
                context.close()
            except Exception:  # noqa: BLE001 - a context the test closed
                pass
        try:
            if self.team is not None:  # a live cell (no team) stops its own run
                self.team.stop_all()
        finally:
            self._shutdown()


@contextmanager
def site(team: Team | None) -> Iterator[Site]:
    served = Site(team)
    try:
        yield served
    finally:
        served.close()


#: The attribute each watched page keeps its violations on (``csp_violations`` hands out the live list).
_FOUND = "_ar_csp_violations"


def _watch(page: Any) -> None:
    found: list[str] = []
    setattr(page, _FOUND, found)

    def console(message: Any) -> None:
        text = message.text
        if message.type == "error" and (text.startswith(_VIOLATION) or "Refused to" in text):
            found.append(text)

    page.on("console", console)


def reply_to(page: Any, asker: str, words: str) -> None:
    """Answer ``asker``'s entry awaiting the human as the page does (module announce, the user's ruling
    2026-12-17): its latest Reply in the thread opens the asker's panel, whose box answers it."""
    page.get_by_role("region", name="Conversation").get_by_role("button", name=f"Reply to {asker}").last.click()
    session = page.get_by_role("region", name=f"Session {asker}")
    session.get_by_role("textbox", name=f"Answer {asker}").fill(words)
    session.get_by_role("button", name=f"Answer {asker}").click()


def csp_violations(page: Any) -> list[str]:
    """The live list of every CSP violation ``page`` reported (a page of a ``Site.open`` context is watched
    from its creation; any other from this call on)."""
    if not hasattr(page, _FOUND):
        _watch(page)
    return getattr(page, _FOUND)


def older_request_run(team: Team) -> str:
    """A stopped run whose ``run.start`` recorded a request today's ``ResearchRequest`` does not read (a
    field it no longer has, none it requires), written through production's monitor."""
    from auto_research import run_access
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import LEDGER_FORMAT, RUN_END

    run_id = "older-request"
    path = run_access.ledger_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)

    async def write() -> None:
        monitor = RunMonitor(run_id=run_id, jsonl_path=path)
        await monitor.record("run", "run.start", level=1, summary="Research run started", data={
            "run_id": run_id, "request": {"query": "Tabulate the band ratios."},
            "topology": run_access.default_topology(), "ledger_format": LEDGER_FORMAT,
            "human_attended": False, "human_channel": None})
        await monitor.record("run", RUN_END, level=1, summary="Research run stopped", data={"status": "stopped"})

    _in_thread(write())
    assert run_access.run_summary(run_id).state == "stopped"
    return run_id

"""The browser scaffold of ``tests/test_ui_e2e.py`` (row E2 of module ui_e2e, ``tmp_plan_module_ui_e2e.md``):
Playwright's Chromium, the UI server on loopback in this process, and a team of scripted detached runs.

API (the coordinator's; row E2 builds it):

- ``browser`` (pytest fixture, session scope): Playwright's Chromium, headless: the build the installed
  ``playwright`` pins (``python -m playwright install chromium``), else the executable ``$CHROMIUM`` names
  (the mockup's variable), else the test is skipped naming why.
- ``team(tmp_path, monkeypatch, scenario) -> Team``: production's detached runs on the fixture toolkit through
  ``tests/resume_backend.py``'s scenario ``scenario`` (one scaffold with ``tests/test_resume_e2e.py``: its setup
  moved to a helper both use), the human channel production's ``ui`` (the scenario scripts no human), report
  formats including ``html``; every run it started is stopped (``/stop`` through its socket) and its lock
  released at teardown.
- ``Team``: ``launch(question) -> run_id`` (``run_access.launch`` with the configured topology, channel ``ui``);
  ``leg(n)`` (the leg the next backend runs); ``release(run_id)`` (a scenario's held call goes on);
  ``running(run_id)``; ``run_ids()``; ``ledger(run_id) -> rows``; ``wait_for(run_id, event, *, actor=None,
  text="", timeout=60) -> row`` (the first ledger row whose event ends with ``event``, of ``actor``, whose data
  holds ``text``); ``calls_of(member) -> [{"leg", "member", "n", "text", ...}]`` (what each scripted model
  call was sent); ``refuse_in_seat(seat)`` / ``restore_seat(seat)`` (edit one field of an open seat form to a
  value the launch check refuses, and back).
- ``site(team)`` (context manager) -> ``Site``: production's app (``ui.server.create_app``, the built bundle)
  served by uvicorn on a free loopback port in a thread; ``open(browser, path) -> Page`` (a new browser
  context signed in through the printed sign-in link, then at ``path``); ``restart()`` (the server shut down
  and started again on the same port with a new token, as a person restarting ``python -m ui.server``);
  ``post(path, json=None) -> httpx.Response`` (signed in, with our Origin).
- ``csp_violations(page) -> list[str]``: a list filled with every CSP violation the page reports
  (``securitypolicyviolation`` events and "Refused to" console errors), from the call on.
- ``older_request_run(team) -> run_id``: a stopped run whose ``run.start`` recorded a request today's
  ``ResearchRequest`` does not read (written through production's monitor).
- ``late_backend(team, monkeypatch)``: the launcher's wait (``run_launch_wait_s``) shorter than the scripted
  backend's start, so the launch answers 500 while the backend goes on to hold its lock.
"""

from __future__ import annotations

from typing import Any

import pytest


@pytest.fixture(scope="session")
def browser() -> Any:
    return None  # row E2: the stub lets each test reach the scaffold it lacks


def team(tmp_path: Any, monkeypatch: Any, scenario: str) -> Any:
    raise NotImplementedError("row E2")


def site(team: Any) -> Any:
    raise NotImplementedError("row E2")


def csp_violations(page: Any) -> list[str]:
    raise NotImplementedError("row E2")


def older_request_run(team: Any) -> str:
    raise NotImplementedError("row E2")


def late_backend(team: Any, monkeypatch: Any) -> None:
    raise NotImplementedError("row E2")

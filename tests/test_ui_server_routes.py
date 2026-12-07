"""The UI server's read and act routes (step 6b, row S4; contract C; ``tmp_plan_module_ui_server.md``):
each a thin route over ``auto_research.run_access`` (contract B), its answer what ``run_access`` returns, a
typed refusal its HTTP status. Slow ones read a finished scripted run (``tests/ui_server_runs.py``); the
design routes read the configuration. Launch and resume run production's launcher to the point where it
starts the detached run process: that start is the one thing stood in (``graph.detached._spawn_orphaned``),
so a test records the command line that would have run; the id choice, the duplicate check, the launch
check, the topology file and the launcher's records are production's."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_ui_server_security import BASE, PORT, _client, _signed_in
from tests.ui_server_runs import RUN_ID, spawn_run


ORIGIN = {"origin": BASE}
#: A scripted run finishes inside the test's own process, which its process record names, so it reads as
#: running until the run holds a lock it releases at its end (ui_runtime row L).
NEEDS_L = pytest.mark.xfail(strict=True, reason="row S4, after ui_runtime row L (a finished in-process run reads "
                                                "running until then)")


def _app():
    return _signed_in(_client())


def _json(value: Any) -> Any:
    """``value`` (models, lists of them, plain data) as its JSON reads back."""
    return json.loads(json.dumps(value, default=lambda model: model.model_dump(mode="json")))


@pytest.fixture
def launches(monkeypatch):
    """Stand in for the detached run process's start: record each command line (its run id, human channel,
    and whether it resumes) and start in its place a process that holds the run's lock as a starting
    backend does (production's ``run_lock.hold``), which the launcher waits for; ended at teardown."""
    import subprocess
    import sys

    from auto_research.graph import detached

    calls: list[dict] = []
    started: list[subprocess.Popen] = []

    def spawn(argv, log_path, env=None):
        run_id = argv[argv.index("--run-id") + 1]
        calls.append({"argv": list(argv), "run_id": run_id,
                      "human_channel": argv[argv.index("--human") + 1], "resume": "--resume" in argv})
        started.append(subprocess.Popen([sys.executable, "-c", "import time; from auto_research.run_lock import hold\n"
                                         f"with hold({run_id!r}):\n    time.sleep(120)"]))
        return started[-1].pid

    monkeypatch.setattr(detached, "_spawn_orphaned", spawn)
    yield calls
    for process in started:
        process.kill()
        process.wait()


# ── quick: the design routes and refusals that need no run ────────────────────────────────────


@pytest.mark.parametrize("path,name", [("schemas", "schemas"), ("templates", "templates"), ("models", "models"),
                                       ("default-topology", "default_topology"), ("channels", "channels"),
                                       ("seat-schema", "seat_schema")])
def test_a_design_route_answers_what_run_access_returns(path, name):
    from auto_research import run_access

    answer = _app().get(f"/api/design/{path}")
    assert answer.status_code == 200 and answer.json() == _json(getattr(run_access, name)()), path


def test_an_absent_run_is_404_on_every_run_route(tmp_path, monkeypatch):
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    app = _app()
    for path in ("/api/runs/nobody", "/api/runs/nobody/units/reviewer/session", "/api/design/runs/nobody/topology",
                 "/api/runs/nobody/reports/1/report.html"):
        assert app.get(path).status_code == 404, path
    assert app.post("/api/runs/nobody/resume", headers=ORIGIN).status_code == 404
    assert app.get("/api/runs").json() == []


# ── slow: a finished run ─────────────────────────────────────────────────────────────────────


@pytest.mark.slow
def test_the_run_routes_answer_what_run_access_reads(tmp_path, monkeypatch):
    from auto_research import run_access

    spawn_run(tmp_path, monkeypatch)
    app = _app()
    assert app.get("/api/runs").json() == _json(run_access.runs())
    assert app.get(f"/api/runs/{RUN_ID}").json() == _json(run_access.run_summary(RUN_ID))
    session = app.get(f"/api/runs/{RUN_ID}/units/band_worker/session").json()
    assert session == _json(run_access.session(RUN_ID, "band_worker")) and session["turns"]
    assert app.get(f"/api/design/runs/{RUN_ID}/topology").json() == _json(run_access.run_topology(RUN_ID))


@pytest.mark.slow
@NEEDS_L
def test_a_finished_run_reads_finished(tmp_path, monkeypatch):
    spawn_run(tmp_path, monkeypatch)
    assert _app().get(f"/api/runs/{RUN_ID}").json()["state"] == "finished"


@pytest.mark.slow
def test_a_reports_files_are_served_and_nothing_beside_them(tmp_path, monkeypatch):
    from auto_research import run_access
    from ui.server.security import REPORT_CSP

    spawn_run(tmp_path, monkeypatch, formats=["html"])
    (published,) = run_access.reports(RUN_ID)
    html = Path(published["html"])
    app = _app()
    answer = app.get(f"/api/runs/{RUN_ID}/reports/{published['version']}/{html.name}")
    assert answer.status_code == 200 and answer.content == html.read_bytes()
    assert answer.headers["content-security-policy"] == REPORT_CSP
    (html.parent / "figures" / "fig.png").parent.mkdir(exist_ok=True)
    (html.parent / "figures" / "fig.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    assert app.get(f"/api/runs/{RUN_ID}/reports/{published['version']}/figures/fig.png").status_code == 200
    import os

    ledger = run_access.ledger_path(RUN_ID)
    up = os.path.relpath(ledger, html.parent).replace("/", "%2F")  # the ledger, reached from the report's folder
    for path in (f"{published['version']}/{up}", f"{published['version']}/missing.html",
                 f"{int(published['version']) + 1}/{html.name}"):
        assert app.get(f"/api/runs/{RUN_ID}/reports/{path}").status_code == 404, path


@pytest.mark.slow
@pytest.mark.xfail(strict=True, reason="row S4b, after ui_runtime rows C (the launch check), L (the run lock) "
                                        "and B2 (`LaunchDuplicate.run_state`, main's ruling 8)")
def test_a_launch_of_a_run_that_exists_is_a_duplicate(tmp_path, monkeypatch, launches):
    from auto_research import run_access

    spawn_run(tmp_path, monkeypatch)
    topology = run_access.run_topology(RUN_ID)
    request = run_access.run_summary(RUN_ID).question
    answer = _app().post("/api/runs", headers=ORIGIN, json={
        "request": {"question": request}, "topology": topology, "channel": "none", "run_id": RUN_ID})
    assert answer.status_code == 409 and answer.json() == {"duplicate": "finished", "run_id": RUN_ID,
                                                           "run_state": "finished"}, "ruling 8: what the run reads"
    assert not launches


@pytest.mark.slow
def test_a_launch_is_checked_then_started_under_the_id_production_chooses(tmp_path, monkeypatch, launches):
    from auto_research import run_access
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    request, topology = {"question": "What do the band ratios show?"}, run_access.default_topology()
    app = _app()
    answer = app.post("/api/runs", headers=ORIGIN, json={"request": request, "topology": topology, "channel": "ui"})
    assert answer.status_code == 201, answer.text
    rid = answer.json()["run_id"]
    from auto_research.schemas import ResearchRequest
    from auto_research.schemas.topology import Topology

    assert rid == run_access.run_id_for(ResearchRequest(**request), Topology.model_validate(topology))
    assert launches[0]["run_id"] == rid and launches[0]["human_channel"] == "ui"
    fresh = app.post("/api/runs", headers=ORIGIN, json={"request": request, "topology": topology,
                                                         "channel": "ui", "new_id": True})
    assert fresh.status_code == 201 and fresh.json()["run_id"] not in (rid, None)
    assert [call["run_id"] for call in launches] == [rid, fresh.json()["run_id"]]


@pytest.mark.slow
def test_a_launch_the_check_refuses_is_422_with_pointers_and_starts_nothing(tmp_path, monkeypatch, launches):
    from auto_research import run_access
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    topology = run_access.default_topology()
    topology["seats"] = [dict(seat, parent=None) for seat in topology["seats"]]  # every seat a root
    body = {"request": {"question": "What do the band ratios show?"}, "topology": topology, "channel": "ui"}
    checked = _app().post("/api/design/check", headers=ORIGIN, json=body)
    assert checked.status_code == 200 and checked.json(), "the check names the problem"
    assert all(p["path"].startswith("/topology") for p in checked.json())
    refused = _app().post("/api/runs", headers=ORIGIN, json=body)
    assert refused.status_code == 422 and refused.json() == {"problems": checked.json()}
    assert not launches


@pytest.mark.slow
@NEEDS_L
def test_a_resume_is_refused_with_productions_reason_or_relaunched(tmp_path, monkeypatch, launches):
    from auto_research import run_access

    rows = spawn_run(tmp_path, monkeypatch)
    app = _app()
    finished = app.post(f"/api/runs/{RUN_ID}/resume", headers=ORIGIN)
    assert finished.status_code == 409 and finished.json()["reason"], "a finished run is refused, with why"
    # The same ledger cut before its end: a run whose process is gone mid-run (died) resumes.
    ledger = run_access.ledger_path(RUN_ID)
    end = next(i for i, r in enumerate(rows) if r["event"] in ("run.finish", "run.end"))
    ledger.write_text("".join(json.dumps(r) + "\n" for r in rows[:end]), encoding="utf-8")
    assert run_access.run_summary(RUN_ID).resumable, "premise: production calls the cut run resumable"
    resumed = app.post(f"/api/runs/{RUN_ID}/resume", headers=ORIGIN)
    assert resumed.status_code == 202 and resumed.json() == {"run_id": RUN_ID}
    assert launches and launches[0]["run_id"] == RUN_ID and launches[0]["resume"] is True


@pytest.mark.slow
def test_a_launch_on_a_channel_that_cannot_run_here_is_422_and_starts_nothing(tmp_path, monkeypatch, launches):
    """Added after the code (row S4): a channel ``run_access.channels`` lists as unavailable here, or does
    not list, is a problem at ``/channel``, in the check and in the launch, which starts nothing."""
    from auto_research import run_access
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    app = _app()
    for channel in ("cli", "pigeon"):
        body = {"request": {"question": "What do the band ratios show?"}, "topology": run_access.default_topology(),
                "channel": channel}
        checked = app.post("/api/design/check", headers=ORIGIN, json=body)
        assert checked.status_code == 200 and [p["path"] for p in checked.json()] == ["/channel"], checked.text
        refused = app.post("/api/runs", headers=ORIGIN, json=body)
        assert refused.status_code == 422 and refused.json() == {"problems": checked.json()}
    assert not launches


@pytest.mark.slow
@pytest.mark.xfail(strict=True, reason="row S4b, after ui_runtime rows C and B2 (`run_access.launch` validates a "
                                        "run id, main's ruling 6)")
@pytest.mark.parametrize("run_id", ["..", "2026/12/07", "a b"])
def test_a_launch_under_an_id_that_names_no_run_folder_is_422_at_run_id(run_id, tmp_path, monkeypatch, launches):
    from auto_research import run_access
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    answer = _app().post("/api/runs", headers=ORIGIN, json={
        "request": {"question": "What do the band ratios show?"}, "topology": run_access.default_topology(),
        "channel": "ui", "run_id": run_id})
    assert answer.status_code == 422 and [p["path"] for p in answer.json()["problems"]] == ["/run_id"]
    assert not launches and not list((tmp_path / "runtime").rglob("backend.log"))

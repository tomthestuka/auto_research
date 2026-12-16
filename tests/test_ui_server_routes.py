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


def _app():
    return _signed_in(_client())


def _json(value: Any) -> Any:
    """``value`` (models, lists of them, plain data) as its JSON reads back."""
    return json.loads(json.dumps(value, default=lambda model: model.model_dump(mode="json")))


@pytest.fixture
def launches(monkeypatch):
    """Stand in for the detached run process's start: record each command line (its run id, human channel,
    and whether it resumes) and start in its place a process that holds the run's lock as a starting
    backend does (production's ``run_lock.hold``), held before the spawn returns (a resume reads liveness at
    once); ended at teardown."""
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
                                         f"with hold({run_id!r}):\n    print('held', flush=True); time.sleep(120)"],
                                        stdout=subprocess.PIPE, text=True))
        assert started[-1].stdout.readline().strip() == "held", "the stand-in backend holds the run's lock"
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
    # The list and a session extend run_access's answers (row SV of ui_attention): each list item is the run's
    # summary, ``waiting`` (0: this run's lock is not held) and ``launching`` (row L1 of ui_launch_nav: false, no
    # process); each session entry run_access's and ``brief``, ``title``, read in tests/test_ui_server_attention.py.
    idle = {"waiting": 0, "launching": False}
    assert app.get("/api/runs").json() == [{**summary, **idle} for summary in _json(run_access.runs())]
    assert app.get(f"/api/runs/{RUN_ID}").json() == {**_json(run_access.run_summary(RUN_ID)), **idle}
    session = app.get(f"/api/runs/{RUN_ID}/units/band_worker/session").json()
    expected = _json(run_access.session(RUN_ID, "band_worker"))
    added = {"brief", "title"}
    assert {**session, "turns": [{**turn, "entries": [{k: v for k, v in entry.items() if k not in added}
                                                      for entry in turn["entries"]]} for turn in session["turns"]]} \
        == expected and session["turns"]
    assert app.get(f"/api/design/runs/{RUN_ID}/topology").json() == _json(run_access.run_topology(RUN_ID))


@pytest.mark.slow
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
    # A version no run.report line published is no report, whatever its folder holds (S4b review F1).
    draft = run_access.report_folder(RUN_ID, int(published["version"]) + 1)
    draft.mkdir(parents=True, exist_ok=True)
    (draft / html.name).write_text("<p>a draft</p>", encoding="utf-8")
    import os

    ledger = run_access.ledger_path(RUN_ID)
    up = os.path.relpath(ledger, html.parent).replace("/", "%2F")  # the ledger, reached from the report's folder
    for path in (f"{published['version']}/{up}", f"{published['version']}/missing.html",
                 f"{int(published['version']) + 1}/{html.name}"):
        assert app.get(f"/api/runs/{RUN_ID}/reports/{path}").status_code == 404, path


@pytest.mark.slow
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
def test_a_resume_is_refused_with_productions_reason_or_relaunched(tmp_path, monkeypatch, launches):
    from auto_research import run_access

    # A resumed backend is taken as resumed at its ``run.start``, or once ``run_launch_wait_s`` passed
    # with it still alive (``run_access.resume``): the stand-in holds the lock and writes nothing.
    rows = spawn_run(tmp_path, monkeypatch, config={"run_launch_wait_s": 1})
    app = _app()
    finished = app.post(f"/api/runs/{RUN_ID}/resume", headers=ORIGIN)
    assert finished.status_code == 409 and finished.json()["reason"], "a finished run is refused, with why"
    # The same ledger cut before its end: a run whose process is gone mid-run (died) resumes.
    ledger = run_access.ledger_path(RUN_ID)
    end = next(i for i, r in enumerate(rows) if r["event"] in ("run.finish", "run.end"))
    ledger.write_text("".join(json.dumps(r) + "\n" for r in rows[:end]), encoding="utf-8")
    assert run_access.run_summary(RUN_ID).resumable, "premise: production calls the cut run resumable"
    resumed = app.post(f"/api/runs/{RUN_ID}/resume", headers=ORIGIN)
    assert resumed.status_code == 202 and resumed.json() == {"run_id": RUN_ID}, resumed.text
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


@pytest.fixture
def dying_launches(monkeypatch):
    """Stand in for a backend that dies at its start: the spawned process ends before it takes the run's lock."""
    import subprocess

    from auto_research.graph import detached

    def spawn(argv, log_path, env=None):
        ended = subprocess.Popen(["true"])
        ended.wait()
        return ended.pid

    monkeypatch.setattr(detached, "_spawn_orphaned", spawn)


@pytest.mark.slow
def test_a_launch_whose_backend_dies_at_its_start_is_500_with_why(tmp_path, monkeypatch, dying_launches):
    from auto_research import run_access
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    answer = _app().post("/api/runs", headers=ORIGIN, json={
        "request": {"question": "What do the band ratios show?"}, "topology": run_access.default_topology(),
        "channel": "ui", "new_id": True})
    assert answer.status_code == 500 and "died" in answer.json()["reason"], answer.text


@pytest.mark.slow
def test_a_request_that_does_not_read_is_422_at_its_path(tmp_path, monkeypatch, launches):
    """Guard: a request mapping that is no ``ResearchRequest`` is refused with a problem under ``/request``,
    whichever layer reads it first (the check, or the launch's own reading, ruled 422 too); nothing starts."""
    from auto_research import run_access
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    answer = _app().post("/api/runs", headers=ORIGIN, json={
        "request": {"question": ""}, "topology": run_access.default_topology(), "channel": "ui"})
    assert answer.status_code == 422, answer.text
    assert all(p["path"].startswith("/request") for p in answer.json()["problems"]) and answer.json()["problems"]
    assert not launches


@pytest.mark.slow
def test_a_resume_whose_backend_dies_at_its_start_is_500_with_why(tmp_path, monkeypatch, dying_launches):
    """Guard (S4b review F3): a resume whose backend ends before it takes the run's lock answers 500 with why."""
    import json as _json_module

    from auto_research import run_access

    rows = spawn_run(tmp_path, monkeypatch, config={"run_launch_wait_s": 1})
    end = next(i for i, r in enumerate(rows) if r["event"] in ("run.finish", "run.end"))
    run_access.ledger_path(RUN_ID).write_text("".join(_json_module.dumps(r) + "\n" for r in rows[:end]),
                                               encoding="utf-8")
    answer = _app().post(f"/api/runs/{RUN_ID}/resume", headers=ORIGIN)
    assert run_access.run_summary(RUN_ID).resumable, "premise: the cut run is resumable"
    assert answer.status_code == 500 and "died" in answer.json()["reason"], answer.text


# ── row E1 (ui_e2e): the design routes' types in the OpenAPI, one launch failure ─────────────────


def _answer_schema(document: dict, path: str) -> dict:
    return document["paths"][path]["get"]["responses"]["200"]["content"]["application/json"]["schema"]


def test_the_openapi_documents_what_each_design_route_answers():
    """The web's types are generated from the server's OpenAPI alone, so every shape a design route answers
    or a body takes is a named component there, each the runtime's own model (``auto_research.schemas``)."""
    from auto_research.schemas import ResearchRequest, SeatSpec, Topology, UnitDefinition
    from ui.server.__main__ import openapi_document

    document = openapi_document()
    schemas = document["components"]["schemas"]
    ref = "#/components/schemas/"
    assert {"Topology", "SeatSpec", "TopologyCaps", "ResearchRequest", "UnitDefinition", "Templates", "Models",
            "DesignSchemas", "TalkReply"} <= set(schemas)
    assert _answer_schema(document, "/api/design/default-topology") == {"$ref": ref + "Topology"}
    assert _answer_schema(document, "/api/design/runs/{run_id}/topology") == {"$ref": ref + "Topology"}
    for path, name in (("templates", "Templates"), ("models", "Models"), ("schemas", "DesignSchemas")):
        assert _answer_schema(document, f"/api/design/{path}") == {"$ref": ref + name}, path
    assert schemas["Templates"]["additionalProperties"] == {"$ref": ref + "UnitDefinition"}
    for model in (ResearchRequest, SeatSpec, Topology, UnitDefinition):  # the runtime's model, not a copy
        assert set(schemas[model.__name__]["properties"]) == set(model.model_json_schema()["properties"]), model


def test_a_recorded_topology_in_an_older_shape_is_409_with_why(tmp_path, monkeypatch):
    """Main's ruling Q2: a run whose ``run.start`` recorded a topology today's ``Topology`` does not read (a
    run from an older shape) answers 409 with why, never a 500 from the response's validation."""
    import asyncio

    from auto_research import run_access
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.monitor import RunMonitor

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    path = run_access.ledger_path("older-run")
    path.parent.mkdir(parents=True, exist_ok=True)
    older = {**run_access.default_topology(), "retired_field": True}

    async def write() -> None:
        await RunMonitor(run_id="older-run", jsonl_path=path).record(
            "run", "run.start", level=1, summary="Research run started",
            data={"run_id": "older-run", "request": {"question": "Q?"}, "topology": older})

    asyncio.run(write())
    answer = _app().get("/api/design/runs/older-run/topology")
    assert answer.status_code == 409, answer.text
    assert "older" in answer.json()["reason"]


def _failing_spawn(monkeypatch, error: BaseException) -> None:
    from auto_research.graph import detached

    def spawn(argv, log_path, env=None):
        raise error

    monkeypatch.setattr(detached, "_spawn_orphaned", spawn)


def _spawn_errors() -> list:
    import subprocess

    return [OSError(28, "No space left on device"),
            subprocess.CalledProcessError(1, ["python", "-c", "spawner"], stderr="the spawner failed"),
            subprocess.TimeoutExpired(["python", "-c", "spawner"], 60)]


@pytest.mark.parametrize("error,why", list(zip(_spawn_errors(), ["No space left on device", "the spawner failed",
                                                                 "60 s"])),
                         ids=["oserror", "calledprocesserror", "timeout"])
def test_a_launch_whose_start_fails_raises_launch_failed_with_why(tmp_path, monkeypatch, error, why):
    """Main's ruling (ui_server S4b review F2): every way the detached start fails is one typed
    ``run_access.LaunchFailed`` carrying why (the error's own words, the helper's stderr, the timeout's seconds;
    E1 review F1), for launch and for resume alike."""
    from auto_research import run_access
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    _failing_spawn(monkeypatch, error)
    with pytest.raises(run_access.LaunchFailed) as raised:
        run_access.launch({"question": "What do the band ratios show?"}, run_access.default_topology(), new_id=True)
    assert why in raised.value.reason and str(raised.value) == raised.value.reason


def test_a_launch_whose_backend_dies_raises_launch_failed(tmp_path, monkeypatch, dying_launches):
    """The backend that exits before it holds the run's lock (the launcher's ``RunDied``) is the same typed
    failure, its reason naming the death."""
    from auto_research import run_access
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    with pytest.raises(run_access.LaunchFailed) as raised:
        run_access.launch({"question": "What do the band ratios show?"}, run_access.default_topology(), new_id=True)
    assert "exited" in raised.value.reason


@pytest.mark.slow
@pytest.mark.parametrize("error,why", list(zip(_spawn_errors()[:2], ["No space left on device", "spawner"])),
                         ids=["oserror", "calledprocesserror"])
def test_a_launch_whose_start_fails_is_500_with_why(tmp_path, monkeypatch, error, why):
    """The route answers ``LaunchFailed`` as 500 with its reason, whatever failed underneath."""
    from auto_research import run_access
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    _failing_spawn(monkeypatch, error)
    answer = _app().post("/api/runs", headers=ORIGIN, json={
        "request": {"question": "What do the band ratios show?"}, "topology": run_access.default_topology(),
        "channel": "ui", "new_id": True})
    assert answer.status_code == 500 and why in answer.json()["reason"], answer.text


@pytest.mark.slow
def test_a_resume_whose_start_fails_is_500_with_why(tmp_path, monkeypatch):
    import json as _json_module

    from auto_research import run_access

    rows = spawn_run(tmp_path, monkeypatch, config={"run_launch_wait_s": 1})
    end = next(i for i, r in enumerate(rows) if r["event"] in ("run.finish", "run.end"))
    run_access.ledger_path(RUN_ID).write_text("".join(_json_module.dumps(r) + "\n" for r in rows[:end]),
                                               encoding="utf-8")
    assert run_access.run_summary(RUN_ID).resumable, "premise: the cut run is resumable"
    _failing_spawn(monkeypatch, OSError(28, "No space left on device"))
    answer = _app().post(f"/api/runs/{RUN_ID}/resume", headers=ORIGIN)
    assert answer.status_code == 500 and "No space left on device" in answer.json()["reason"], answer.text


@pytest.mark.slow
def test_a_run_started_from_python_records_that_python_asked(tmp_path, monkeypatch):
    """Row LV6b-R: ``run_research`` called from code (here a scripted run, ``tests/ui_server_runs.py``) records
    ``requested_by: python`` on ``run.start``."""
    rows = spawn_run(tmp_path, monkeypatch)
    assert [r["data"].get("requested_by") for r in rows if r["event"] == "run.start"] == ["python"]

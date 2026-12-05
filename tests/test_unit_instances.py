"""Instance identity on the ledger (CLAUDE.md §9.7, ruling 2026-11-18) and the definition's
``model``, ``prompt`` and ``report`` as what a unit runs on (Phase 3 step 1, C3).

Through the modules' own entry points: the ledger writer (``monitor.RunMonitor``), the production
seat wiring (``graph.runtime.wire_seats`` and ``end_run``, driven by the invariant drivers, which
build every seat as ``run_research`` does), and the graph seats built from a configuration folder
whose definition names other values.

Tiers: the ledger-writer and definition tests are quick; the run through the drivers starts the
workers' jailed shell server, so it is ``slow``.
"""

from __future__ import annotations

import asyncio
import json
import shutil

import pytest
import yaml

from auto_research.monitor import RunMonitor, instance_id
from tests.seats import no_call_lead


def _lines(path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


# ── the ledger writer ──────────────────────────────────────────────────────────────────────


def test_an_instance_id_is_its_name_and_a_spawned_one_names_its_spawning_call():
    """Row 6a N: a spawned instance is the name its parent gave it (one in the run, recorded with its call)."""
    assert instance_id("reviewer") == "reviewer"
    assert instance_id("band_worker", parent="analyst_lead", call="c3_0") == "band_worker"
    with pytest.raises(ValueError):
        instance_id("reviewer", call="c3_0")  # a unit with no parent has no spawning call
    # A starting seat under a parent (the human's spawn, step 6a row S) is its name, with no call.
    assert instance_id("librarian_io", parent="reviewer") == "librarian_io"


def test_every_event_of_an_open_instance_names_it_and_no_other_event_carries_one(tmp_path):
    ledger = tmp_path / "monitor.jsonl"
    monitor = RunMonitor(chatter=10, jsonl_path=ledger, run_id="r")

    async def go():
        await monitor.record("run", "run.start", level=1, summary="started")
        await monitor.open_instance("analyst_worker_0", definition="analyst")
        await monitor.open_instance("analyst_worker_0", definition="analyst")  # already open: nothing
        await monitor.record("analyst", "analyst.brief.turn_start", level=8, summary="s",
                             actor="analyst_worker_0")
        await monitor.record("run", "hitl.command", level=2, summary="s", actor="human")
        first = await monitor.close_instances(reason="the run ended")
        again = await monitor.close_instances(reason="the run ended")
        return first, again

    first, again = asyncio.run(go())

    lines = _lines(ledger)
    assert [e["event"] for e in lines] == ["run.start", "unit.spawn", "analyst.brief.turn_start",
                                           "hitl.command", "unit.end"]
    identity = {"instance": "analyst_worker_0", "definition": "analyst", "parent": None, "call": None}
    spawn, turn, unit_end = lines[1], lines[2], lines[4]
    assert spawn["unit"] == turn["unit"] == unit_end["unit"] == identity
    assert spawn["data"] == {"instance": "analyst_worker_0", "definition": "analyst",
                             "parent": None, "call": None}
    assert unit_end["data"] == {"instance": "analyst_worker_0", "reason": "the run ended"}
    # An event of no unit is written as it was before instance identity: no `unit` key.
    assert "unit" not in lines[0] and "unit" not in lines[3]
    assert first == ["analyst_worker_0"] and again == []
    # A monitor rebuilt from the ledger knows the instances it holds.
    replay = RunMonitor.from_jsonl(ledger)
    assert replay.events[2].unit is not None and replay.events[2].unit.instance == "analyst_worker_0"


def test_a_spawned_instance_names_its_parent_and_the_call(tmp_path):
    monitor = RunMonitor(chatter=10, jsonl_path=tmp_path / "monitor.jsonl", run_id="r")
    identity = asyncio.run(monitor.open_instance("band_worker", definition="analyst",
                                                 parent="analyst_lead", call="c7_1"))
    assert (identity.instance, identity.parent, identity.call) == ("band_worker", "analyst_lead", "c7_1")


# ── the run: production's wiring opens and ends every starting unit ───────────────────────


@pytest.mark.slow
def test_a_run_opens_each_starting_unit_names_it_on_every_event_and_ends_it(tmp_path):
    from tests.invariants.drivers import open_run

    async def go():
        async with open_run(tmp_path, workers=2) as run:
            await run.turn("worker", run.file_script("worker"))
            await run.turn("reviewer", run.file_script("reviewer"))
            return run.ledger

    ledger = asyncio.run(go())

    lines = _lines(ledger)
    # The starting seats are the human's spawns (step 6a row S): each names its parent, none a call; the
    # run's overseer, every run's seat (row ON), names none.
    definitions = {"reviewer": "reviewer", "librarian_io": "librarian_io", "analyst_lead": "analyst",
                   "analyst_worker_0": "analyst", "analyst_worker_1": "analyst", "overseer": "overseer"}
    parents = {"reviewer": None, "librarian_io": "reviewer", "analyst_lead": "reviewer",
               "analyst_worker_0": "analyst_lead", "analyst_worker_1": "analyst_lead", "overseer": None}
    spawned = {e["actor"]: e["unit"] for e in lines if e["event"] == "unit.spawn"}
    assert spawned == {key: {"instance": key, "definition": definition, "parent": parents[key], "call": None}
                       for key, definition in definitions.items()}
    # Every event a unit recorded after its spawn names its instance; the turns ran, so there are some.
    first = {key: next(i for i, e in enumerate(lines) if e["event"] == "unit.spawn" and e["actor"] == key)
             for key in definitions}
    theirs = [(i, e) for i, e in enumerate(lines) if e.get("actor") in definitions and i > first[e["actor"]]]
    assert {e["actor"] for _, e in theirs} >= {"analyst_worker_0", "reviewer"}
    assert all(e.get("unit") == spawned[e["actor"]] for _, e in theirs)
    # The run's teardown ends each, once, after its last event.
    ends = [e for e in lines if e["event"] == "unit.end"]
    assert sorted(e["actor"] for e in ends) == sorted(definitions)
    assert all(e["data"]["reason"] == "the run ended" for e in ends)


# ── a resumed run continues the instances its ledger holds ──────────────────────────────


def test_a_run_resumed_over_its_ledger_after_a_hard_kill_opens_no_instance_twice(tmp_path, monkeypatch):
    """A process killed mid-run wrote `unit.spawn` and no `unit.end`; `run_research(resume=True)`
    over the same ledger continues that instance (no second spawn), stamps its events, and ends it
    once."""
    from tests.test_setup_teardown import _run, _assert_each_unit_ends_last
    from tests.test_react_ceiling import _hermetic_run

    _hermetic_run(tmp_path, monkeypatch)
    ledger = tmp_path / "monitor.jsonl"
    killed = RunMonitor(chatter=10, jsonl_path=ledger, run_id="r")
    asyncio.run(killed.open_instance("analyst_worker_0", definition="analyst"))
    del killed  # the process died here: no `unit.end`

    with pytest.raises(RuntimeError, match="the reviewer was reached"):
        _run(tmp_path, [], resume=True, run_id="r")

    lines = _lines(ledger)
    assert [e["event"] for e in lines if e.get("actor") == "analyst_worker_0"].count("unit.spawn") == 1
    _assert_each_unit_ends_last(lines, {"analyst_worker_0", "analyst_lead", "overseer"})


# ── the definition is what the unit runs on ───────────────────────────────────────────────


class _Seated(Exception):
    """Raised by the spy once `wire_seats` returned: the run's setup stops there."""


def _seats_run_research_wires(tmp_path, monkeypatch, config) -> object:
    """The seats `run_research` wires (`wire_seats`, spied and delegated) on the configuration folder
    ``config``, its workers built from the configuration (none passed)."""
    from auto_research import run_research
    from auto_research.config_paths import CONFIG_DIR_ENV
    from auto_research.graph import runtime
    from auto_research.schemas import ResearchRequest
    from tests.test_react_ceiling import _hermetic_run

    _hermetic_run(tmp_path, monkeypatch)
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
    wired: dict = {}
    real = runtime.wire_seats

    async def spy(seats, **kwargs):
        wired["seats"] = await real(seats, **kwargs)
        raise _Seated

    monkeypatch.setattr(runtime, "wire_seats", spy)

    class Seat:
        last_receipts: dict = {}

    from tests.seats import stand_in, worker_topology

    stand_in(monkeypatch, reviewer=Seat(), librarian_io=Seat(), analyst_lead=no_call_lead())
    with pytest.raises(_Seated):
        asyncio.run(asyncio.wait_for(run_research(
            ResearchRequest(question="q"), topology=worker_topology(1), monitor_jsonl=tmp_path / "monitor.jsonl",
            report_formats=[],
        ), timeout=60))
    return wired["seats"]


@pytest.mark.slow
def test_a_seats_model_prompt_and_report_are_its_definitions(tmp_path, monkeypatch):
    """The working seats `run_research` builds, when their definition names another model role and
    prompt, run on those: that role's first member and that prompt, with the definition's report
    workspace (its class and surface)."""
    from auto_research.agents.prompts import load_prompt
    from auto_research.agents.react import ANALYST_REPORT_FIELDS, ANALYST_STATUS_VALUES
    from auto_research.agents.roles import _model_label
    from auto_research.config_paths import repo_config_dir
    from auto_research.models import resolve
    from auto_research.schemas import AnalystReport

    config = shutil.copytree(repo_config_dir(), tmp_path / "config")
    path = config / "units" / "analyst.yaml"
    definition = yaml.safe_load(path.read_text(encoding="utf-8"))
    definition.update(model="librarian_io", prompt="librarian_io.md", report="analyst_report")
    path.write_text(yaml.safe_dump(definition), encoding="utf-8")

    seats = _seats_run_research_wires(tmp_path, monkeypatch, config)

    members = [_model_label(h) for h in resolve("librarian_io").handles]
    workers = [unit for name, unit in seats.units.items() if name.startswith("analyst_worker")]
    assert workers and [_model_label(w.model) for w in workers] == members[:1] * len(workers)
    for worker in workers:
        assert worker.prompt == load_prompt("librarian_io") != load_prompt("analyst")
        workspace = worker._make_report_workspace()
        assert workspace.report_model is AnalystReport
        assert (workspace.prose_fields, workspace.status_values) == (ANALYST_REPORT_FIELDS, ANALYST_STATUS_VALUES)


@pytest.mark.parametrize("role,report", [("reviewer", "analyst_report"), ("librarian_io", "analyst_report")])
def test_a_definition_naming_a_report_its_role_does_not_file_fails_at_launch(tmp_path, monkeypatch, role, report):
    """The preflight's `unit_definitions` refuses it, and so does the seat when it takes the definition."""
    from auto_research.agents.roles import LibrarianIOAgent, ReviewerAgent
    from auto_research.config_paths import CONFIG_DIR_ENV, repo_config_dir
    from auto_research.units.definitions import DefinitionError, check_unit_definitions, definition_of

    config = shutil.copytree(repo_config_dir(), tmp_path / "config")
    path = config / "units" / f"{role}.yaml"
    definition = yaml.safe_load(path.read_text(encoding="utf-8"))
    definition["report"] = report
    path.write_text(yaml.safe_dump(definition), encoding="utf-8")
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))

    with pytest.raises(DefinitionError, match=f"its report '{report}' is not one the"):
        check_unit_definitions()
    seat = {"reviewer": ReviewerAgent, "librarian_io": LibrarianIOAgent}[role]
    with pytest.raises(DefinitionError, match="is not one the"):
        seat(model=object(), prompt="p").definition = definition_of(role)

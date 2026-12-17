"""Module ui_harness row H1 (``tmp_plan_module_ui_harness.md``): the agent harness an instance runs on is recorded
whenever it opens, so a run's view names it before, and without, any turn start.

Every ``unit.spawn`` (a starting seat at launch, a spawned child, a co-lead, each again at a resume) carries
``runtime``, the name ``units.runtime.runtime_name`` returns for the opened unit (the one ``driver_for`` wires
from); ``coder.session_start`` carries ``runtime``, the coding pipeline its member selected
(``coder.harness.PIPELINES``). Through production's entry points: the invariant drivers' run (``wire_seats`` and
``open_unit_instances`` as ``run_research`` calls them) on both legs, a coding link through the drivers'
``run_chain``, a spawn and a resume through ``run_research`` (``tests/test_spawn_model.py``'s scaffold), and an
authoring session built by ``build_authoring_session`` for each pipeline.

Quick, but the spawn-and-resume run (slow)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest


def _spawned(rows: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for row in rows:
        if row.get("event") == "unit.spawn":
            out.setdefault(str(row.get("actor")), []).append(row.get("data") or {})
    return out


@pytest.mark.parametrize("leg", ["auto_research", "scripted"])
def test_h1_each_starting_seats_spawn_line_names_the_harness_its_driver_runs(leg, tmp_path):
    """On the own-loop leg every team seat runs on ``auto_research``; on the session leg on ``scripted`` (the
    drivers' registered stand-in runtime). Each seat's ``unit.spawn`` names that runtime, so the value is the
    seat's own, not a constant. The overseer names its member's runtime too."""
    from auto_research.units.runtime import runtime_name
    from tests.invariants.drivers import open_run

    async def go():
        async with open_run(tmp_path, leg=leg) as run:
            seats = {key: runtime_name(unit) for key, unit in run.units.items()}
        return seats, run.ledger_events()

    seats, rows = asyncio.run(go())
    spawned = _spawned(rows)
    team = {key for key in spawned if key != "overseer"}
    assert team and {key: [d.get("runtime") for d in spawned[key]] for key in team} == {
        key: [leg] for key in team}, spawned
    assert all(seats.get(key, leg) == leg for key in team), seats
    assert [d.get("runtime") for d in spawned["overseer"]] and all(
        isinstance(d.get("runtime"), str) and d["runtime"] for d in spawned["overseer"]), spawned["overseer"]


def test_h1_a_coleads_spawn_line_names_its_harness_and_the_coders_session_start_its_pipeline(tmp_path):
    """One approved coding link through production's pipeline: the co-lead's ``unit.spawn`` names the runtime its
    member runs (``auto_research``), and the coder's ``coder.session_start`` names the pipeline its member selected
    (the drivers' coder member: ``claude-agent-sdk``)."""
    from tests.invariants.drivers import run_chain

    chain = asyncio.run(run_chain(tmp_path, passing=True, approved=True))
    rows = chain.run.ledger_events()
    coleads = [r["data"] for r in rows if r.get("event") == "unit.spawn"
               and (r.get("data") or {}).get("definition") == "colead"]
    assert [d.get("runtime") for d in coleads] == ["auto_research"], coleads
    starts = [r["data"] for r in rows if str(r.get("event", "")).endswith("coder.session_start")]
    assert starts and [d.get("runtime") for d in starts] == ["claude-agent-sdk"] * len(starts), starts


@pytest.mark.parametrize("runtime", ["claude-agent-sdk", "openai-codex"])
def test_h1_the_coders_session_start_names_the_pipeline_its_member_selected(runtime, tmp_path, monkeypatch):
    """An authoring session built as production builds it for a member on each pipeline: ``connect`` records
    ``coder.session_start`` naming that pipeline, the value ``pipeline_class`` selected the backend by."""
    from tests.doubles import RecordingMonitor
    from tests.test_coder_ci_run import _session

    monkeypatch.setenv("OPENAI_API_KEY", "not-a-real-key")
    monitor = RecordingMonitor()
    session, _ = _session(tmp_path, monkeypatch, monitor=monitor, harness=runtime)
    asyncio.run(session.connect())
    (start,) = monitor.of("coder.session_start")
    assert start["data"].get("runtime") == runtime, start["data"]


@pytest.mark.slow
def test_h1_a_spawned_child_and_every_reopen_at_a_resume_name_the_harness(tmp_path, monkeypatch):
    """A child spawned on a chosen member, the run stopped and resumed (``run_research``): the child's and the
    root's ``unit.spawn`` lines, the first and the resume's reopen, each name ``auto_research``, so a turn that
    goes on with no new turn start still has its harness on the ledger."""
    from auto_research.hitl.commands import dispatch_command
    from auto_research.run_control import UserInterruptionError
    from tests.doubles import DoneConnector as _Connector
    from tests.invariants.drivers import CLAIM, report_content
    from tests.test_spawn import _human_report
    from tests.test_spawn_model import CHILD, _ledger, _run_with_two_worker_members
    from tests.test_spawn_resume import _fresh_nets, _launch

    reviewer_net, child_net, _product, run_id, _seen = _run_with_two_worker_members(tmp_path, monkeypatch)
    human = _Connector()

    async def stop_and_hold(sent):
        await dispatch_command("/stop", human.context)
        await asyncio.Event().wait()

    reviewer_net.load([
        ("spawn", {"definition": "analyst", "name": CHILD, "brief": "Say what the product holds.",
                   "model": "analyst/terra"}),
        ("wait_for_reply", {"timeout_s": 120}),
        stop_and_hold,
    ])
    child_net.load([("write_report", {"content": report_content("worker", claim="The product holds two rows.")}),
                    ("turn_end", {"summary": "filed"})])
    with pytest.raises(UserInterruptionError):
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human, resume=False), timeout=300))

    reviewer_net, child_net = _fresh_nets(monkeypatch)
    human = _Connector()
    child_net.load([("turn_end", {"summary": "read"})])
    reviewer_net.load([
        ("message", {"to": CHILD, "text": "Please say it once more."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("write_report", {"content": _human_report(CLAIM)}),
        ("turn_end", {"summary": "filed"}),
    ])
    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human, resume=True), timeout=300))

    spawned = _spawned(_ledger(tmp_path))
    assert len(spawned[CHILD]) == 2 and len(spawned["reviewer"]) == 2, spawned
    assert [d.get("runtime") for d in spawned[CHILD] + spawned["reviewer"]] == ["auto_research"] * 4, spawned


@pytest.mark.slow
def test_h1_a_child_on_another_runtime_is_recorded_on_that_runtime(tmp_path, monkeypatch):
    """Review ui_harness F3: a child whose member names ``claude-agent-sdk`` (the runtime registered, as the
    invariant drivers register ``scripted``, to the scripted agent runtime) is spawned through ``spawn`` and
    run by its ``SessionDriver``; its ``unit.spawn`` names that runtime, where every other test of the
    record expects ``auto_research`` (``runtime_name``'s own fallback). The co-lead has no such test: launch
    refuses a co-lead member naming a runtime (``check_unit_runtimes``: it is no unit and runs on
    ``auto_research``), so its record can only ever be ``auto_research``."""
    from unittest import mock

    import yaml

    from auto_research.config_paths import CONFIG_DIR_ENV
    from auto_research.models import registry
    from auto_research.units import runtime as units_runtime
    from tests.invariants import drivers
    from tests.invariants.drivers import CLAIM, report_content
    from tests.seats import worker_topology
    from tests.test_spawn import _human_report, _launch, _overseer_network
    from tests.test_spawn_model import CHILD, _ledger, _run_with_two_worker_members

    reviewer_net, child_net, _product, run_id, _seen = _run_with_two_worker_members(tmp_path, monkeypatch)
    models_yaml = Path(os.environ[CONFIG_DIR_ENV]) / "models.yaml"
    config = yaml.safe_load(models_yaml.read_text(encoding="utf-8"))
    config["roles"]["analyst"]["members"].append(
        {"name": "sdk", "provider": "anthropic", "model": "fake", "harness": "claude-agent-sdk"})
    models_yaml.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    vendors = {"anthropic": child_net, "openai": child_net, "google": _overseer_network()}
    monkeypatch.setattr(registry, "provider_for", lambda vendor: vendors.get(vendor) or drivers._Unscripted(vendor))
    # The coordinator holds the coding pipeline, which runs on our own loop: it names its own member, so the
    # role's other member may name a runtime (``check_unit_runtimes``).
    topology = worker_topology(0, keep_models=True)
    topology = topology.model_copy(update={"seats": tuple(
        seat if seat.name != "analyst_lead" else seat.model_copy(
            update={"edits": {**seat.edits, "model": "analyst/openai_stand_in"}}) for seat in topology.seats)})
    reviewer_net.load([
        ("spawn", {"definition": "analyst", "name": CHILD, "brief": "Say what the product holds.",
                   "model": "analyst/sdk"}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("write_report", {"content": _human_report(CLAIM)}),
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([("write_report", {"content": report_content("worker", claim="The product holds two rows.")}),
                    ("turn_end", {"summary": "filed"})])
    sessions: list[str] = []
    session_runtime = drivers.session_runtime

    def recording_factory(unit):
        sessions.append(unit.agent_key)
        return session_runtime(unit)

    monkeypatch.setattr(drivers, "session_runtime", recording_factory)
    with mock.patch.dict(units_runtime.RUNTIMES, {"claude-agent-sdk": drivers.SESSION_FACTORY}):
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, topology=topology), timeout=300))

    assert not reviewer_net.errors and not child_net.errors
    assert not child_net.script, "the child's model was called"
    # Only ``driver_for``'s session branch asks the registered factory for a runtime: the child ran on the
    # scripted runtime registered for claude-agent-sdk, not on our own loop over the same provider.
    assert sessions == [CHILD], sessions
    spawned = _spawned(_ledger(tmp_path))
    assert [d.get("runtime") for d in spawned[CHILD]] == ["claude-agent-sdk"], spawned
    assert [d.get("runtime") for d in spawned["reviewer"]] == ["auto_research"], spawned

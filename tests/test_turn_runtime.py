"""Row R1 of module ui_launch_nav (``tmp_plan_module_ui_launch_nav.md``; main's ruling 6b, 2026-12-16): a unit's
turn start names the runtime its model member runs on (``unit.turn.start`` ``runtime``,
``units.runtime.runtime_name``, the name ``driver_for`` wires the unit's driver from), so a reader of the ledger
(the agent map) shows it from the record, never from today's configuration. An additive field: no
``LEDGER_FORMAT`` bump. Quick: the freeze suite's seats on both of its legs (``tests.invariants.drivers``: our own
loop, and the scripted agent runtime registered as a runtime and wired by production's ``driver_for``), one turn
through the role's entry point (``Run.turn``)."""

from __future__ import annotations

import asyncio

import pytest

from tests.invariants.drivers import OWN_LEG, SESSION_LEG, open_run


def _runtimes(tmp_path, leg: str) -> list:
    async def go():
        async with open_run(tmp_path, leg=leg) as run:
            return await run.turn("worker", run.file_script("worker"))

    turn = asyncio.run(asyncio.wait_for(go(), 60))
    assert turn.filed, turn.error
    return [e["data"].get("runtime") for e in turn.unit_events("unit.turn.start")]


@pytest.mark.xfail(strict=True, reason="row R1: the turn start names its runtime")
def test_r1_a_turn_on_our_own_loop_records_auto_research(tmp_path):
    assert _runtimes(tmp_path, OWN_LEG) == ["auto_research"]


@pytest.mark.xfail(strict=True, reason="row R1: the turn start names its runtime")
def test_r1_a_turn_on_an_agent_runtime_records_the_runtime_its_member_names(tmp_path):
    assert _runtimes(tmp_path, SESSION_LEG) == [SESSION_LEG]

"""D1 — the launch reconcile says what it builds and keeps saying it while the build runs.

Run polevo-20261104 was silent for 34 minutes while `ar-xspec` rebuilt. The launch step
(`graph.runtime._reconcile_environments`) runs the real `merge_flow.reconcile_environments` over a
real committed definition; only conda (the runner's subprocess) is faked, and made slow.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from tests.test_env_tools import _reconcile_setup
from tests.doubles import WholeEventMonitor as _Ledger



def test_a_long_build_records_its_start_and_a_heartbeat_until_it_ends(tmp_path, monkeypatch):
    """The build's window (`env.build.start` to `env.build`) is the unit judged: every heartbeat in it
    names the environment building, the last names ar-built, none follows the result. The thread reaches
    `on_start` only after the reconcile's checks (validate, definitions, build records, human
    environments), which can outlast one interval; a heartbeat before the start names no environment
    (`env: None`, production's answer when nothing has started), so how many come first is not judged."""
    from tests.test_env_build import _fake_conda

    from auto_research.graph import runtime
    from auto_research.sandbox import env_build

    toolkit, _folder, _ = _reconcile_setup(tmp_path, monkeypatch)
    fake = _fake_conda([])

    class _SlowConda(env_build.StoppableRunner):
        def __call__(self, argv, **kwargs):
            time.sleep(0.15)  # each conda step of the build, in the reconcile's thread
            return fake(argv, **kwargs)

    monkeypatch.setattr(env_build, "StoppableRunner", _SlowConda)
    monkeypatch.setattr("auto_research.sandbox.merge_flow.BUILD_HEARTBEAT_S", 0.05)
    mon = _Ledger()

    asyncio.run(runtime._reconcile_environments(toolkit, mon))

    names = [e["event"] for e in mon.events]
    [start] = mon.of("env.build.start")
    assert start["data"] == {"env": "built", "cause": "missing"}
    assert start["summary"] == "Building ar-built (missing)" and start["level"] == 2
    first, last = names.index("env.build.start"), names.index("env.build")
    before, within, after = (
        [e for e in mon.events[lo:hi] if e["event"] == "env.build.progress"]
        for lo, hi in ((0, first), (first, last), (last, len(names)))
    )
    assert len(within) >= 2, "the ledger hears from a running build at every interval"
    assert all(b["data"]["env"] == "built" for b in within)
    assert "ar-built" in within[-1]["summary"]
    assert not after, "no heartbeat follows the build's result"
    assert all(b["data"]["env"] is None for b in before), "before the start no environment is named"


def test_a_quick_reconcile_records_no_heartbeat(tmp_path, monkeypatch):
    """Nothing to build (the second launch): a reused prefix is not announced, and no heartbeat
    falls inside one interval."""
    from tests.test_env_build import _fake_conda

    from auto_research.graph import runtime
    from auto_research.sandbox import env_build
    from auto_research.sandbox.merge_flow import reconcile_environments

    toolkit, _folder, _ = _reconcile_setup(tmp_path, monkeypatch)
    fake = _fake_conda([])
    reconcile_environments(toolkit, runner=fake)  # built once already

    class _Conda(env_build.StoppableRunner):
        def __call__(self, argv, **kwargs):
            return fake(argv, **kwargs)

    monkeypatch.setattr(env_build, "StoppableRunner", _Conda)
    mon = _Ledger()
    asyncio.run(runtime._reconcile_environments(toolkit, mon))
    assert not mon.of("env.build.progress") and not mon.of("env.build.start")


def test_a_stop_during_a_build_stops_the_runner_and_ends_the_launch_step(tmp_path, monkeypatch):
    """Cancellation (a /stop) reaches the builds: the runner is stopped and the step re-raises."""
    import pytest

    from tests.test_env_build import _fake_conda

    from auto_research.graph import runtime
    from auto_research.sandbox import env_build

    toolkit, _folder, _ = _reconcile_setup(tmp_path, monkeypatch)
    fake = _fake_conda([])
    runners: list = []

    class _SlowConda(env_build.StoppableRunner):
        def __init__(self):
            super().__init__()
            runners.append(self)

        def __call__(self, argv, **kwargs):
            for _ in range(40):  # a long conda step that a stop ends
                if self.stopped:
                    raise RuntimeError("stopped")
                time.sleep(0.01)
            return fake(argv, **kwargs)

    monkeypatch.setattr(env_build, "StoppableRunner", _SlowConda)
    monkeypatch.setattr("auto_research.sandbox.merge_flow.BUILD_HEARTBEAT_S", 0.05)

    async def scenario():
        step = asyncio.create_task(runtime._reconcile_environments(toolkit, _Ledger()))
        await asyncio.sleep(0.12)
        step.cancel()
        with pytest.raises(asyncio.CancelledError):
            await step

    asyncio.run(scenario())
    assert runners and runners[0].stopped


def test_the_commit_time_build_records_its_start_and_a_heartbeat(tmp_path, monkeypatch):
    """D1b: the build after `approve_edit` (a direct-branch commit's environments) gets the same
    events as the launch reconcile. The real `AuthoringSession._build_environments` runs on a
    session holding only what it reads; conda is faked and slow."""
    from types import SimpleNamespace

    from auto_research.toolkit_contract import pipeline_toolkit

    from tests.test_env_build import _fake_conda

    from auto_research.sandbox import env_build
    from auto_research.sandbox.merge_flow import AuthoringSession

    toolkit, _folder, _ = _reconcile_setup(tmp_path, monkeypatch)
    fake = _fake_conda([])

    class _SlowConda(env_build.StoppableRunner):
        def __call__(self, argv, **kwargs):
            time.sleep(0.15)
            return fake(argv, **kwargs)

    monkeypatch.setattr(env_build, "StoppableRunner", _SlowConda)
    monkeypatch.setattr("auto_research.sandbox.merge_flow.BUILD_HEARTBEAT_S", 0.05)
    mon = _Ledger()
    session = SimpleNamespace(_direct_branch="ai", worktree=toolkit, _toolkit_root=toolkit, _monitor=mon,
                              last_commit_sha="c0ffee", target=pipeline_toolkit())

    note = asyncio.run(AuthoringSession._build_environments(session, {"envs/built/env.yaml": "added"}))

    assert "Environment built: ar-built." in note
    [start] = mon.of("env.build.start")
    assert start["data"] == {"commit_sha": "c0ffee", "env": "built", "cause": "missing"}
    assert len(mon.of("env.build.progress")) >= 2
    [built] = mon.of("env.build")
    assert built["data"]["fresh"] == "missing"


def test_no_heartbeat_names_a_build_before_its_start_is_recorded(tmp_path, monkeypatch):
    """A slow ledger on `env.build.start` (the record awaits before it lands) must not let a heartbeat
    name `ar-built` first: the start is recorded, then the state the heartbeat reads is set."""
    from tests.test_env_build import _fake_conda

    from auto_research.graph import runtime
    from auto_research.sandbox import env_build

    toolkit, _folder, _ = _reconcile_setup(tmp_path, monkeypatch)
    fake = _fake_conda([])

    class _SlowConda(env_build.StoppableRunner):
        def __call__(self, argv, **kwargs):
            time.sleep(0.15)
            return fake(argv, **kwargs)

    class _SlowStartLedger(_Ledger):
        async def record(self, team, event, **fields):
            if event == "env.build.start":
                await asyncio.sleep(0.3)  # several heartbeat intervals before the start lands
            await super().record(team, event, **fields)

    monkeypatch.setattr(env_build, "StoppableRunner", _SlowConda)
    monkeypatch.setattr("auto_research.sandbox.merge_flow.BUILD_HEARTBEAT_S", 0.05)
    mon = _SlowStartLedger()

    asyncio.run(runtime._reconcile_environments(toolkit, mon))

    names = [e["event"] for e in mon.events]
    first = names.index("env.build.start")
    before = [e for e in mon.events[:first] if e["event"] == "env.build.progress"]
    assert before, "the slow start record spans heartbeats (the condition this test needs)"
    assert all(b["data"]["env"] is None for b in before), [b["summary"] for b in before]


@pytest.mark.xfail(strict=True, reason="test_health R1: run_builds returns before the start records land")
def test_the_build_start_is_recorded_before_the_result_the_caller_records_next(tmp_path, monkeypatch):
    """A build that ends while the ledger is still recording `env.build.start` (a slow ledger, a fast
    build): `run_builds` waits for the start lines before it returns, so the caller's `env.build`
    follows them in the ledger and no start line is lost when the loop ends."""
    from tests.test_env_build import _fake_conda

    from auto_research.graph import runtime
    from auto_research.sandbox import env_build

    toolkit, _folder, _ = _reconcile_setup(tmp_path, monkeypatch)
    fake = _fake_conda([])

    class _Conda(env_build.StoppableRunner):
        def __call__(self, argv, **kwargs):
            return fake(argv, **kwargs)  # no delay: the build ends well inside the start's record

    class _SlowStartLedger(_Ledger):
        async def record(self, team, event, **fields):
            if event == "env.build.start":
                await asyncio.sleep(0.5)
            await super().record(team, event, **fields)

    monkeypatch.setattr(env_build, "StoppableRunner", _Conda)
    mon = _SlowStartLedger()

    asyncio.run(runtime._reconcile_environments(toolkit, mon))

    names = [e["event"] for e in mon.events]
    assert "env.build.start" in names and "env.build" in names, names
    assert names.index("env.build.start") < names.index("env.build"), names

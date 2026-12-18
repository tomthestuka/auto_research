"""The coder's ``run_ci`` escalation tool ([F33], [H13]): the CI pipeline's ``tests`` and
``regression`` jobs, on the coder's working tree, at no cost to the submissions.

Driven through production: the session comes from ``build_authoring_session``, and the tool is
called through the escalation server each harness is given (the Claude SDK's in-process server, the
Codex harness's Streamable-HTTP endpoint). The quick cells stand in for the gate's test jobs; the
slow cells run the real ones (``gate.run_tests_job``) and the real pipeline (``gate.run_gate``) on
the fixture toolkit, jailed, with its throwaway store: the coder's verdict equals the gate's on the
checks the test runs compute (a data test provided and absent; a flip between the two runs, a
skipped test, a live test), it reports on the tests when the structure fails, and a cancel kills a
running test.
"""

from __future__ import annotations

import asyncio
import pathlib
import time

import pytest

from auto_research.schemas import CheckResult, GateJob
from tests.test_toolkit_contract import brief_store, make_toolkit  # noqa: F401 — fixtures
from tests.doubles import EventRecorder as _Recorder


def _call_sdk_tool(server: dict, name: str) -> str:
    """Call ``name`` on a Claude SDK in-process MCP server, as the CLI does."""
    from mcp import types

    handler = server["instance"].request_handlers[types.CallToolRequest]
    result = asyncio.run(handler(types.CallToolRequest(
        method="tools/call", params=types.CallToolRequestParams(name=name, arguments={}))))
    return result.root.content[0].text


def _sdk_tool_names(server: dict) -> set[str]:
    from mcp import types

    listed = asyncio.run(server["instance"].request_handlers[types.ListToolsRequest](
        types.ListToolsRequest(method="tools/list")))
    return {tool.name for tool in listed.root.tools}



class _Client:
    async def disconnect(self):
        return None


def _session(tmp_path, monkeypatch, *, run_gate=None, toolkit=None, direct_branch=None, monitor=None,
             spec=None, harness="claude-agent-sdk"):
    """An authoring session built as production builds it; ``captured["options"]`` holds the Claude
    SDK options (its escalation server among them)."""
    from tests.test_merge_flow import _spec

    from auto_research.models.types import RoleModelConfig
    from auto_research.sandbox.merge_flow import build_authoring_session

    monkeypatch.setattr("auto_research.sandbox.review.make_review_hook", lambda **_k: (lambda *a, **k: None))
    captured: dict = {}

    def factory(options):
        captured["options"] = options
        return _Client()

    if toolkit is None:
        toolkit = tmp_path / "tk"
        (toolkit / ".git").mkdir(parents=True)
    provider = "anthropic" if harness == "claude-agent-sdk" else "openai"
    session = build_authoring_session(
        spec or _spec(), lead=object(), toolkit_root=toolkit, worktree_base=tmp_path / "wt",
        coder=RoleModelConfig(name="c", provider=provider, harness=harness, model="m"),
        sdk_client_factory=factory, run_gate=run_gate, direct_branch=direct_branch, monitor=monitor,
        worktree_factory=lambda _r, base, slug: _mk(pathlib.Path(base) / slug.replace("/", "_")),
    )
    return session, captured


def _mk(path: pathlib.Path) -> pathlib.Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def _run(passed: bool):
    from auto_research.sandbox.gate import CiTestRun

    if passed:
        return CiTestRun(True, [GateJob(name="tests", status="pass"), GateJob(name="regression", status="pass")], [
            CheckResult(name="layer_b.pytest", layer="B", passed=True),
            CheckResult(name="layer_b.data", layer="B", passed=True, detail="1 data tests ran")])
    return CiTestRun(False, [GateJob(name="tests", status="fail", reason="failed: layer_b.data"),
                             GateJob(name="regression", status="pass")], [
        CheckResult(name="layer_b.data", layer="B", passed=False, detail="t (data demo_rows) was skipped: unset")])


def _fake_tests_job(monkeypatch, outcome) -> dict:
    """Stand in for the gate's test jobs (the real ones run in the slow cells): ``outcome(n, runner)``
    gives the n-th run's result (it may await). Returns its calls and how many runs are under way."""
    state: dict = {"calls": [], "active": 0}

    async def run_tests_job(worktree, spec, *, runner=None, target=None):
        state["calls"].append((worktree, spec))
        state["active"] += 1
        try:
            result = outcome(len(state["calls"]), runner)
            return await result if asyncio.iscoroutine(result) else result
        finally:
            state["active"] -= 1

    monkeypatch.setattr("auto_research.sandbox.gate.run_tests_job", run_tests_job)
    return state


async def _no_submission_gate(*_a, **_k):
    raise AssertionError("run_ci ran the submission's whole pipeline")


async def _until_stopped(runner):
    """A run that lasts until its stop (minutes of pytest, in production)."""
    from auto_research.sandbox.gate import CiStopped

    while not runner.stopped:
        await asyncio.sleep(0.05)
    raise CiStopped("the run was stopped")


def _results(recorder) -> list[dict]:
    return [d for event, d in recorder.events if event == "coder.ci.result"]


# --------------------------------------------------------------------------- quick: the wiring


def test_both_escalation_servers_declare_run_ci_only_when_given():
    from auto_research.sandbox.coder.claude_sdk import _make_escalation_server
    from auto_research.sandbox.coder.escalation_server import EscalationServer

    async def handler(*_a, **_k):
        return ""

    async def ci_run() -> str:
        return "The CI pipeline passes on your working tree."

    assert _sdk_tool_names(_make_escalation_server(handler, handler)) == {"message"}
    server = _make_escalation_server(handler, handler, ci_run=ci_run)
    assert _sdk_tool_names(server) == {"message", "run_ci"}
    assert _call_sdk_tool(server, "run_ci") == "The CI pipeline passes on your working tree."
    assert EscalationServer(handler, handler)._ci_run is None


def test_the_http_escalation_server_serves_run_ci_behind_its_token():
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    from auto_research.sandbox.coder.escalation_server import EscalationServer

    async def handler(*_a, **_k):
        return ""

    async def ci_run() -> str:
        return "ran"

    async def run() -> None:
        server = EscalationServer(handler, handler, ci_run=ci_run)
        await server.start()
        try:
            client = httpx.AsyncClient(headers={"Authorization": f"Bearer {server.token}"}, timeout=30)
            async with client, streamable_http_client(server.url, http_client=client) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    assert {tool.name for tool in (await session.list_tools()).tools} == {"message", "run_ci"}
                    assert (await session.call_tool("run_ci", {})).content[0].text == "ran"
        finally:
            await server.aclose()

    asyncio.run(run())


def test_the_description_states_positive_actions():
    from tests.test_prompts import model_text_problems

    from auto_research.sandbox.coder.escalation_server import CI_RUN_DESCRIPTION

    assert model_text_problems(CI_RUN_DESCRIPTION) == []


def test_run_ci_runs_the_tests_job_on_the_bound_brief_and_spends_no_submission(tmp_path, monkeypatch):
    """Through the Claude author's escalation server: the gate's test jobs run on the working tree and
    the brief the session authors, never the submission's whole pipeline; no submission is spent, no
    gate verdict is kept, the ledger names each run, and the coder reads the verdict with every failed
    check, the honest exit and the no-fabrication line."""
    from auto_research.sandbox.merge_flow import _NO_FABRICATION_LINE

    state = _fake_tests_job(monkeypatch, lambda n, _r: _run(passed=n > 1))
    recorder = _Recorder()
    session, captured = _session(tmp_path, monkeypatch, run_gate=_no_submission_gate, monitor=recorder)
    options = captured["options"]
    assert "mcp__escalation__run_ci" in options.allowed_tools
    server = options.mcp_servers["escalation"]
    failing = _call_sdk_tool(server, "run_ci")
    assert state["calls"] == [(session.worktree, session.tool_spec)]
    assert failing.startswith("Your change's tests fail in the CI pipeline's test runs.")
    assert "layer_b.data failed: t (data demo_rows) was skipped" in failing and "tests fail" in failing
    assert "message the lead" in failing and failing.endswith(_NO_FABRICATION_LINE)
    passing = _call_sdk_tool(server, "run_ci")
    assert passing.startswith("Your change's tests pass") and "layer_b.data: 1 data tests ran" in passing
    assert passing.endswith(_NO_FABRICATION_LINE)
    assert session.submits_used == 0 and session.last_gate is None
    assert [(r["outcome"], r["passed"]) for r in _results(recorder)] == [("failed", False), ("passed", True)]
    assert _results(recorder)[0]["failing_checks"] == ["layer_b.data"]
    assert sum(event == "coder.ci.start" for event, _ in recorder.events) == 2
    asyncio.run(session.aclose())


def test_a_check_outside_the_change_is_marked_for_the_lead():
    from auto_research.sandbox.gate import CiTestRun
    from auto_research.sandbox.merge_flow import ci_run_text
    from tests.test_prompts import model_text_problems

    run = CiTestRun(False, [GateJob(name="tests", status="fail"), GateJob(name="regression", status="pass")], [
        CheckResult(name="infrastructure.store_start", layer="B", passed=False, detail="the store did not start"),
        CheckResult(name="layer_b.pytest", layer="B", passed=False, detail="1 failed")])
    text = ci_run_text(run)
    assert "infrastructure.store_start failed (outside your change: message the lead with it)" in text
    assert "layer_b.pytest failed: 1 failed" in text
    assert model_text_problems(text) == []


def test_a_run_that_raises_is_recorded_and_told_to_the_coder(tmp_path, monkeypatch):
    def broken(_n, _r):
        raise AttributeError("'list' object has no attribute 'get'")

    _fake_tests_job(monkeypatch, broken)
    recorder = _Recorder()
    session, captured = _session(tmp_path, monkeypatch, run_gate=_no_submission_gate, monitor=recorder)
    text = _call_sdk_tool(captured["options"].mcp_servers["escalation"], "run_ci")
    assert text.startswith("The CI pipeline's test runs could not finish: AttributeError") and "message the lead" in text.lower()
    assert [(r["outcome"], r["error"].split(":")[0]) for r in _results(recorder)] == [("error", "AttributeError")]
    asyncio.run(session.aclose())
    assert session._ci_running == 0


def test_a_cancel_mid_run_stops_it_records_it_and_the_close_waits_for_it(tmp_path, monkeypatch):
    """A caller cancelled mid-run (an MCP cancel, a /stop): its stop ends the run, the ledger records
    it stopped, and once the session's close returns no run is under way."""
    state = _fake_tests_job(monkeypatch, lambda _n, runner: _until_stopped(runner))
    recorder = _Recorder()
    session, _ = _session(tmp_path, monkeypatch, run_gate=_no_submission_gate, monitor=recorder)

    async def main() -> None:
        task = asyncio.create_task(session.run_ci())
        while state["active"] == 0:
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await session.aclose()
        assert state["active"] == 0 and session._ci_running == 0

    started = time.monotonic()
    asyncio.run(main())
    assert time.monotonic() - started < 10
    assert [r["outcome"] for r in _results(recorder)] == ["stopped"]


def test_a_cancelled_caller_waiting_on_the_lock_runs_nothing(tmp_path, monkeypatch):
    """Two calls, the second queued behind the first; both cancelled: the first run stops, the second
    never starts, each leaves its result row, and the close finds nothing under way."""
    state = _fake_tests_job(monkeypatch, lambda _n, runner: _until_stopped(runner))
    recorder = _Recorder()
    session, _ = _session(tmp_path, monkeypatch, run_gate=_no_submission_gate, monitor=recorder)

    async def main() -> None:
        first = asyncio.create_task(session.run_ci())
        while state["active"] == 0:
            await asyncio.sleep(0.02)
        second = asyncio.create_task(session.run_ci())
        await asyncio.sleep(0.3)
        first.cancel()
        second.cancel()
        for task in (first, second):
            with pytest.raises(asyncio.CancelledError):
                await task
        await session.aclose()
        assert state["active"] == 0 and session._ci_running == 0

    asyncio.run(main())
    assert len(state["calls"]) == 1
    assert [r["outcome"] for r in _results(recorder)] == ["stopped", "stopped"]


def test_a_run_after_the_close_runs_nothing(tmp_path, monkeypatch):
    state = _fake_tests_job(monkeypatch, lambda _n, _r: _run(passed=True))
    session, captured = _session(tmp_path, monkeypatch, run_gate=_no_submission_gate)
    asyncio.run(session.aclose())
    text = _call_sdk_tool(captured["options"].mcp_servers["escalation"], "run_ci")
    assert state["calls"] == [] and "stopped" in text


def test_the_codex_author_gets_run_ci_and_a_call_limit_covering_the_longest_run(tmp_path, monkeypatch):
    from auto_research.sandbox.gate import _gate_test_timeout, ci_run_limit_s

    _fake_tests_job(monkeypatch, lambda _n, _r: _run(passed=True))
    session, _ = _session(tmp_path, monkeypatch, run_gate=_no_submission_gate, harness="openai-codex")
    backend = session._backend
    escalation = backend._escalation
    assert escalation._ci_run is not None
    assert asyncio.run(escalation._ci_run()).startswith("Your change's tests pass")
    backend._escalation_url = "http://127.0.0.1:1/mcp"
    limit = backend._config_payload()["mcp_servers"]["escalation"]["tool_timeout_sec"]
    assert limit == ci_run_limit_s(session.worktree) > 3 * _gate_test_timeout(session.worktree, {})
    asyncio.run(session.aclose())


# --------------------------------------------------------------------------- slow: the real pipeline


def _fixture_session(tmp_path, monkeypatch, make_toolkit, brief_store, *, data_set: bool):
    """The fixture toolkit (a data set pinned or not), a session on its authoring branch as the
    runtime authors (direct branch), and the brief of the band-totals change."""
    from tests.fixtures import toolkit as fixture
    from tests.test_toolkit_contract import _need_jail

    from auto_research.schemas import ToolSpec, ValidationDataset

    from auto_research import toolkit_contract
    from tests.test_data_sets import pinned

    _need_jail()
    root = make_toolkit(stores=[brief_store["entry"]])
    # The launch's pin of the data set the change's data test names (its test reads no file of it).
    monkeypatch.setattr(toolkit_contract, "_PINS", None, raising=False)
    toolkit_contract.bind_data_pins({fixture.TOOLKIT_NAME: {"demo_rows": pinned(
        brief_store["store"], "demo_rows", "demo", "counts", "s1")}
        if data_set else {}})
    spec = ToolSpec(
        arguments=[{"name": "x", "kind": "parameter"}], returns=[{"key": "y"}],
        science_context="Total counts per band are the denominator of every band ratio.",
        expected_behavior="Sums each band over the rows of a product CSV and writes them as a table.",
        proposed_tool_name="band_totals", target_domain=fixture.PKG_NAME, disposition="extend_existing",
        validation_data=[ValidationDataset(**brief_store["record"])],
    )
    recorder = _Recorder()
    session, captured = _session(tmp_path, monkeypatch, toolkit=root, direct_branch=fixture.BRANCH,
                                 monitor=recorder, spec=spec)
    # The coder's tree is its session's own worktree (row K2), where its edits and the CI runs are.
    return session.worktree, spec, session, captured["options"].mcp_servers["escalation"], recorder


def _gate_side(gate) -> tuple[dict, list[str]]:
    """The gate's verdict on what its test runs computed: the tests and regression jobs, and every
    failing check those runs computed (return checks and environment builds included)."""
    from auto_research.sandbox.gate import TEST_JOBS, _computed_by_the_test_runs

    return ({j.name: j.status for j in gate.jobs if j.name in TEST_JOBS},
            sorted(c.name for c in (*gate.layer_a, *gate.layer_b)
                   if not c.passed and _computed_by_the_test_runs(c.name)))


@pytest.mark.slow
@pytest.mark.parametrize("provided", [True, False], ids=["data-set-provided", "data-set-absent"])
def test_the_coders_run_gives_the_gates_test_verdict_on_a_data_test(provided, make_toolkit, brief_store, tmp_path,
                                                                      monkeypatch):
    """[H13]: a data test runs in the coder's CI run exactly as in the gate: on the data set the
    pipeline provides it passes in both; with the set absent both fail it, naming the test and the
    set. A banned word the gate's scan fails is not the coder's run's to report. The working tree,
    HEAD and the submission count are left as they were."""
    from tests.fixtures import toolkit as fixture
    from tests.test_toolkit_contract import _DATA_TEST, _add_band_totals

    from auto_research.sandbox.gate import run_gate
    from auto_research.sandbox.merge_flow import _git_in

    root, spec, session, server, recorder = _fixture_session(tmp_path, monkeypatch, make_toolkit, brief_store,
                                                             data_set=provided)
    _add_band_totals(root, extra_test=_DATA_TEST)
    lib = root / fixture.PKG_NAME / "lib" / "demo_totals.py"
    lib.write_text(lib.read_text(encoding="utf-8") + "# TODO: tidy the band names\n", encoding="utf-8")
    head, status = _git_in(root, "rev-parse", "HEAD"), _git_in(root, "status", "--porcelain")

    text = _call_sdk_tool(server, "run_ci")
    coder = _results(recorder)[0]
    gate = asyncio.run(run_gate(root, spec))

    assert not gate.passed and any(c.name.startswith("no_fabrication") and not c.passed for c in gate.layer_a)
    jobs, failing = _gate_side(gate)
    assert (coder["jobs"], sorted(coder["failing_checks"])) == (jobs, failing), text
    assert coder["passed"] is provided and "no_fabrication" not in text, text
    assert "layer_b.returns" in text, text  # the return checks of the same runs are reported
    if provided:
        assert jobs == {"tests": "pass", "regression": "pass"}, jobs
        assert text.startswith("Your change's tests pass") and "layer_b.data: 1 data tests ran" in text, text
    else:
        assert failing == ["layer_b.data"], failing
        assert text.startswith("Your change's tests fail"), text
        assert "test_band_totals_on_the_named_data_set (data demo_rows) was skipped" in text, text
    assert (_git_in(root, "rev-parse", "HEAD"), _git_in(root, "status", "--porcelain")) == (head, status)
    assert session.submits_used == 0 and session.last_gate is None
    asyncio.run(session.aclose())


_UNSETTLED_TESTS = '''

def test_the_second_run_sees_the_first(tmp_path):
    import pathlib
    marker = pathlib.Path("/tmp/ar_ci_flip_marker")
    first = not marker.exists()
    marker.write_text("seen")
    assert first


@pytest.mark.skip(reason="not yet")
def test_skipped_here():
    assert True


@pytest.mark.live
def test_reaches_the_network():
    assert True
'''


@pytest.mark.slow
def test_a_flip_a_skip_and_a_live_test_read_the_same_in_the_coders_run_and_the_gate(make_toolkit, brief_store,
                                                                                    tmp_path, monkeypatch):
    """The checks only the test runs compute and the data cell leaves passing: an outcome that flips
    between the two runs (determinism), a skipped test (layer_b.skipped) and a live test listed for the
    co-lead (layer_b.live) read the same in the coder's run as in the gate's."""
    from tests.test_toolkit_contract import _add_band_totals

    from auto_research.sandbox.gate import run_gate

    root, spec, session, server, recorder = _fixture_session(tmp_path, monkeypatch, make_toolkit, brief_store,
                                                             data_set=False)
    _add_band_totals(root, extra_test=_UNSETTLED_TESTS)
    text = _call_sdk_tool(server, "run_ci")
    coder = _results(recorder)[0]
    gate = asyncio.run(run_gate(root, spec))
    jobs, failing = _gate_side(gate)
    assert (coder["jobs"], sorted(coder["failing_checks"])) == (jobs, failing), text
    assert {"determinism", "layer_b.skipped"} <= set(failing), failing
    assert "layer_b.live: 1 tests of the change are marked live" in text, text
    assert "test_skipped_here was skipped" in text and "test_the_second_run_sees_the_first" in text, text
    asyncio.run(session.aclose())


@pytest.mark.slow
def test_the_coders_run_reports_on_the_tests_when_the_structure_fails(make_toolkit, brief_store, tmp_path,
                                                                      monkeypatch):
    """A change whose manifest entry is missing fails the gate's structural job, and the gate's tests
    wait for it; the coder's run still runs the tests and reports on them, and names no structural check."""
    from tests.fixtures import toolkit as fixture
    from tests.test_toolkit_contract import _add_band_totals

    from auto_research.sandbox.gate import run_gate

    root, spec, session, server, recorder = _fixture_session(tmp_path, monkeypatch, make_toolkit, brief_store,
                                                             data_set=False)
    _add_band_totals(root)
    manifest = root / fixture.PKG_NAME / "skills" / "__init__.py"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace('.band_totals"', '.band_sums"'), encoding="utf-8")
    text = _call_sdk_tool(server, "run_ci")
    gate = asyncio.run(run_gate(root, spec))
    assert {j.name: j.status for j in gate.jobs}["tests"] == "skip"
    assert _results(recorder)[0]["jobs"]["tests"] == "pass", text
    assert "structural" not in text and text.startswith("Your change's tests pass"), text
    asyncio.run(session.aclose())


_SLEEPING_TEST = '''\
def test_waits_a_long_time():
    import time
    time.sleep(600)
'''


@pytest.mark.slow
def test_a_cancel_kills_the_running_tests_and_the_close_returns_promptly(make_toolkit, brief_store, tmp_path,
                                                                         monkeypatch):
    """The real run: a test that would run ten minutes is killed when the caller is cancelled; the
    result row says stopped, and the close returns with nothing under way."""
    import uuid

    from tests.fixtures import toolkit as fixture
    from tests.test_toolkit_contract import _add_band_totals

    root, spec, session, server, recorder = _fixture_session(tmp_path, monkeypatch, make_toolkit, brief_store,
                                                             data_set=False)
    _add_band_totals(root)
    probe = f"test_ci_cancel_{uuid.uuid4().hex[:12]}"  # this cell's own pytest process, by its file name
    (root / fixture.PKG_NAME / "tests" / f"{probe}.py").write_text(_SLEEPING_TEST, encoding="utf-8")

    def pytest_running() -> bool:
        import subprocess

        out = subprocess.run(["pgrep", "-f", probe], capture_output=True, text=True).stdout
        return bool(out.strip())

    async def main() -> float:
        task = asyncio.create_task(session.run_ci())
        deadline = time.monotonic() + 120
        while not pytest_running():
            assert time.monotonic() < deadline, "the tests never started"
            await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        started = time.monotonic()
        await session.aclose()
        return time.monotonic() - started

    closed_in = asyncio.run(main())
    assert closed_in < 30 and session._ci_running == 0
    assert [r["outcome"] for r in _results(recorder)] == ["stopped"]
    assert not pytest_running()


# --------------------------------------------------------------------------- the run's stop reaches the pipeline
# Module colead_shell, S7 2026-12-16: a gate's test runs blocked the run's event loop for minutes, so the human's
# /stop was served only between two pytest runs and the stop's cleanup only after the gate; then a coder whose
# session the teardown had not closed yet started a new CI run after the stop.

_NAPPING_TEST = '''\
def test_naps():
    import time
    time.sleep(%d)
'''


def _pytest_running(probe: str) -> bool:
    import subprocess

    return bool(subprocess.run(["pgrep", "-f", probe], capture_output=True, text=True).stdout.strip())


@pytest.mark.slow
def test_a_gate_test_run_leaves_the_event_loop_free_and_a_cancel_kills_it(make_toolkit, brief_store, tmp_path,
                                                                           monkeypatch):
    """Row ST1: while the CI pipeline runs a submission's tests (``AuthoringSession.run_gate_step``, the
    gate the lead's ``submit_for_review`` runs), the run's event loop keeps turning (every other unit, the
    UI socket and the human's commands are served there), and a cancel of the gate (the stop's cancel of
    the run task) kills its pytest and ends the gate within a bound."""
    import uuid

    from tests.fixtures import toolkit as fixture
    from tests.test_toolkit_contract import _add_band_totals

    root, spec, session, server, recorder = _fixture_session(tmp_path, monkeypatch, make_toolkit, brief_store,
                                                             data_set=False)
    _add_band_totals(root)
    probe = f"test_gate_nap_{uuid.uuid4().hex[:12]}"  # this cell's own pytest process, by its file name
    (root / fixture.PKG_NAME / "tests" / f"{probe}.py").write_text(_NAPPING_TEST % 25, encoding="utf-8")

    async def main() -> tuple[float, bool, float | None]:
        loop = asyncio.get_running_loop()
        gaps: list[float] = []

        async def tick() -> None:
            last = loop.time()
            while True:
                await asyncio.sleep(0.05)
                now = loop.time()
                gaps.append(now - last)
                last = now

        ticker = asyncio.create_task(tick())
        gate = asyncio.create_task(session.run_gate_step())
        deadline = time.monotonic() + 180
        seen = False
        while not gate.done() and time.monotonic() < deadline:
            if _pytest_running(probe):
                seen = True
                break
            await asyncio.sleep(0.2)
        cancelled_in = None
        if seen:
            await asyncio.sleep(3)  # the loop keeps turning while the test naps
            gate.cancel()
            started = time.monotonic()
            with pytest.raises(asyncio.CancelledError):
                await gate
            cancelled_in = time.monotonic() - started
        else:
            await gate
        ticker.cancel()
        await session.aclose()
        return max(gaps), seen, cancelled_in

    longest, seen, cancelled_in = asyncio.run(main())
    assert seen, "the gate's pytest was never seen running from the event loop"
    assert longest < 2.0, f"the event loop stood still {longest:.1f} s while the gate ran its tests"
    assert cancelled_in is not None and cancelled_in < 30, cancelled_in
    assert not _pytest_running(probe), "the gate's pytest outlived its cancel"


def test_a_stop_halts_every_open_coding_session_at_its_request(tmp_path, monkeypatch):
    """Row ST2 (§9.3.1: from a run's stop request nothing new starts): the human's ``/stop`` (production's
    command) halts every open coding session at once, before the stop's own steps end: a CI run under way
    stops, and a ``run_ci`` the coder calls after the stop runs nothing and is answered so, with no
    ``coder.ci.start``. The stop's steps are held on an event (``RunControl.add_stop_step`` standing in for
    a slow child close, as in ``tests/test_stop_gate.py``), so the window is open as long as the test holds
    it; every outcome is decided by an event, the bound below is a hang guard only."""
    from tests.invariants.drivers import open_run

    state = _fake_tests_job(monkeypatch, lambda _n, runner: _until_stopped(runner))
    recorder = _Recorder()
    session, _ = _session(tmp_path, monkeypatch, run_gate=_no_submission_gate, monitor=recorder)

    async def go():
        async with open_run(tmp_path / "run") as run:
            run.control.authoring_sessions["analyst_lead/link1"] = session
            release = asyncio.Event()

            async def held_step():
                await release.wait()

            run.control.add_stop_step(held_step)
            under_way = asyncio.create_task(session.run_ci())
            async with asyncio.timeout(60):
                while state["active"] == 0:
                    await asyncio.sleep(0.02)
            await run.command("/stop")
            try:
                async with asyncio.timeout(30):  # a hang guard: the stop's step is still held here
                    first = await under_way
                after = await session.run_ci()
                starts = sum(event == "coder.ci.start" for event, _ in recorder.events)
            finally:
                # Closed before the stop's held step is let go: the step's end cancels the run task,
                # which here is this test's own (production's teardown closes it after that cancel).
                run.control.authoring_sessions.pop("analyst_lead/link1", None)
                await session.aclose()
                release.set()
            return first, after, starts

    first, after, starts = asyncio.run(go())
    assert "stopped" in first, first
    assert after == "run_ci was not run: the run is stopping.", after
    assert starts == 1 and len(state["calls"]) == 1, (starts, state["calls"])


@pytest.mark.parametrize("runtime", ["claude-agent-sdk", "openai-codex"])
def test_a_stop_interrupts_the_coders_turn_in_flight_and_starts_no_other(runtime, tmp_path, monkeypatch):
    """§9.3.1 at the coder: the human's ``/stop`` interrupts the coding program's turn in flight at the
    request (``AuthoringSession.halt`` → ``CodingPipeline.interrupt``: the vendor's own interrupt, so the
    program makes no further model request in that turn), before the stop's steps end, and the coder is
    sent no other turn. The vendor program is the live cells' fake (``tests.doubles.fake_coder``), its turn
    held until it ends; the stop's step is held on an event, so the window stays open; every outcome is
    decided by an event, the bound below is a hang guard only."""
    from auto_research.models.types import RoleModelConfig
    from tests.doubles import fake_coder
    from tests.invariants.drivers import open_run
    from tests.test_merge_flow import _direct_session, _git, _toolkit_repo

    member = {"claude-agent-sdk": RoleModelConfig(name="c", provider="anthropic", model="claude-sonnet-5",
                                                  harness="claude-agent-sdk"),
              "openai-codex": RoleModelConfig(name="c", provider="openai", model="gpt-5.6-terra",
                                              harness="openai-codex")}[runtime]
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-real-key")
    program = fake_coder(monkeypatch)
    program.release.clear()  # the coder's turn runs until something ends it
    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    session = _direct_session(tmp_path, repo, coder=member, sdk_client_factory=None)

    async def go():
        async with open_run(tmp_path / "run") as run:
            run.control.authoring_sessions["analyst_lead/link1"] = session
            release = asyncio.Event()

            async def held_step():
                await release.wait()

            run.control.add_stop_step(held_step)
            try:
                async with asyncio.timeout(30):  # a hang guard
                    session.start_drive("Build the tool the brief names.")
                    while not program.reading.is_set():
                        await asyncio.sleep(0.01)
                    await run.command("/stop")
                    while "interrupted" not in program.log:
                        await asyncio.sleep(0.01)
                    while session.drive_status == "working":
                        await asyncio.sleep(0.01)
                sent, status = list(program.sent), session.drive_status
            finally:
                run.control.authoring_sessions.pop("analyst_lead/link1", None)
                await session.aclose()
                program.release.set()
                release.set()
            return sent, status

    sent, status = asyncio.run(go())
    assert len(sent) == 1 and "Build the tool" in sent[0], sent
    assert status != "working", status


@pytest.mark.parametrize("runtime", [
    pytest.param("claude-agent-sdk", id="claude-agent-sdk"),
    # A guard, passing on the old halt by design: the fake Codex turn's reads are threads, so the window
    # (the drive's wake-up queued ahead of the stop) does not open on it; only the turn in flight is asserted.
    pytest.param("openai-codex", id="openai-codex-guard-passes-on-old-halt"),
])
def test_a_stop_landing_while_the_coders_reply_wakes_the_drive_still_interrupts_its_turn(
        runtime, tmp_path, monkeypatch):
    """The window the loaded suite hit: the coder's program has just answered a step of its turn, so the
    drive's wake-up is queued on the loop, when the run's stop request reaches the session. The halt reads the turn
    in flight before the drive's cancel can end it on our side (``AuthoringSession.halt``), so the
    program is interrupted all the same. The loop is held past the fake's 5 ms read step, then yields
    twice, so the drive's wake-up is queued ahead of the stop; the bound is a hang guard.

    The window is asserted, so a timing shift cannot make the test pass vacuously on the old halt: at the
    moment the stop request is made the backend's turn is in flight and, on the Claude runtime, the
    drive task's awaited future is already done (its wake-up queued on the loop, its cancel not yet
    sent). The Codex case is a guard that passes on the old halt by design; it asserts the turn in flight only."""
    from auto_research.models.types import RoleModelConfig
    from tests.doubles import fake_coder
    from tests.invariants.drivers import open_run
    from tests.test_merge_flow import _direct_session, _git, _toolkit_repo

    member = {"claude-agent-sdk": RoleModelConfig(name="c", provider="anthropic", model="claude-sonnet-5",
                                                  harness="claude-agent-sdk"),
              "openai-codex": RoleModelConfig(name="c", provider="openai", model="gpt-5.6-terra",
                                              harness="openai-codex")}[runtime]
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-real-key")
    program = fake_coder(monkeypatch)
    program.release.clear()
    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")
    session = _direct_session(tmp_path, repo, coder=member, sdk_client_factory=None)

    async def go():
        async with open_run(tmp_path / "run") as run:
            run.control.authoring_sessions["analyst_lead/link1"] = session
            release = asyncio.Event()

            async def held_step():  # the stop's step is held, so the window stays open
                await release.wait()

            run.control.add_stop_step(held_step)
            try:
                session.start_drive("Build the tool the brief names.")
                async with asyncio.timeout(30):  # a hang guard
                    while not program.reading.is_set():
                        await asyncio.sleep(0.01)
                time.sleep(0.05)  # the fake's read step comes due while the loop is held
                await asyncio.sleep(0)  # the loop's next pass runs its due timer after this task's step,
                await asyncio.sleep(0)  # so on the pass after, the drive's wake-up is queued ahead of it
                # The window's precondition, read in the same step as the stop request below.
                backend, drive = session._backend, session._drive_task
                in_flight = (backend._in_turn if runtime == "claude-agent-sdk"
                             else backend._turn_id is not None)
                wake_queued = drive._fut_waiter is not None and drive._fut_waiter.done()
                # The stop request itself (``RunControl.request_stop``, which ``/stop`` reaches after
                # recording the command): the command's own awaits would let the queued wake-up run first.
                run.control.request_stop("human /stop", by="human")
                try:
                    async with asyncio.timeout(5):  # a hang guard
                        while "interrupted" not in program.log:
                            await asyncio.sleep(0.01)
                except TimeoutError:
                    pass
                return list(program.log), in_flight, wake_queued
            finally:
                run.control.authoring_sessions.pop("analyst_lead/link1", None)
                await session.aclose()
                program.release.set()
                release.set()

    log, in_flight, wake_queued = asyncio.run(go())
    assert in_flight, "the backend's turn was in flight when the halt ran"
    if runtime == "claude-agent-sdk":
        assert wake_queued, "the drive's wake-up was queued ahead of the stop"
    assert "interrupted" in log, log


def test_after_a_halt_the_coders_tools_that_start_work_run_nothing(tmp_path, monkeypatch):
    """A halted session (the run's stop, ``AuthoringSession.halt``) answers each escalation tool that
    starts work "not run: the run is stopping", through the server the coder calls, and runs none."""
    state = _fake_tests_job(monkeypatch, lambda _n, _r: _run(passed=True))
    session, captured = _session(tmp_path, monkeypatch, run_gate=_no_submission_gate)
    server = captured["options"].mcp_servers["escalation"]
    assert {"env_solve", "env_pin_wheels", "cand_env_activate", "run_ci"} <= _sdk_tool_names(server)

    from mcp import types

    arguments = {"env_solve": {"env_id": "demo", "specs": ["numpy"]},
                 "env_pin_wheels": {"env_id": "demo", "requirements": ["numpy==2.0.0"]},
                 "cand_env_activate": {"env_id": "demo"}, "run_ci": {}}
    handler = server["instance"].request_handlers[types.CallToolRequest]

    async def main() -> dict[str, str]:  # one loop, as a run's: the halt, the coder's calls, the close
        from auto_research.run_control import RunControl

        control = RunControl()
        session.halt(control)
        session.halt(control)  # idempotent
        texts = {}
        for name, args in arguments.items():
            result = await handler(types.CallToolRequest(
                method="tools/call", params=types.CallToolRequestParams(name=name, arguments=args)))
            texts[name] = result.root.content[0].text
        await session.aclose()
        return texts

    texts = asyncio.run(main())
    assert texts == {name: f"{name} was not run: the run is stopping." for name in texts}, texts
    assert state["calls"] == []


@pytest.mark.slow
def test_a_halt_ends_a_gate_under_way_and_records_no_verdict(make_toolkit, brief_store, tmp_path, monkeypatch):
    """A gate under way when the run's stop halts its session (``RunControl.request_stop`` →
    ``AuthoringSession.halt``): its pytest is killed and the gate ends within a bound, recording
    ``gate.stopped`` and no verdict (no ``gate.result`` after the halt), its report failing on
    ``last_gate``, the call ending cancelled as the stop's cancel ends it; the session's default gate is
    production's ``gate.run_gate``."""
    from auto_research.run_control import RunControl

    import uuid

    from tests.fixtures import toolkit as fixture
    from tests.test_toolkit_contract import _add_band_totals

    root, spec, session, server, recorder = _fixture_session(tmp_path, monkeypatch, make_toolkit, brief_store,
                                                             data_set=False)
    _add_band_totals(root)
    probe = f"test_gate_nap_{uuid.uuid4().hex[:12]}"
    (root / fixture.PKG_NAME / "tests" / f"{probe}.py").write_text(_NAPPING_TEST % 25, encoding="utf-8")

    async def main():
        gate = asyncio.create_task(session.run_gate_step())
        deadline = time.monotonic() + 180
        while not gate.done() and time.monotonic() < deadline and not _pytest_running(probe):
            await asyncio.sleep(0.2)
        seen = _pytest_running(probe)
        at = len(recorder.events)
        started = time.monotonic()
        control = RunControl()
        control.authoring_sessions["analyst_lead/link1"] = session
        control.request_stop("human /stop")
        await asyncio.wait({gate}, timeout=60)  # a hang guard
        took = time.monotonic() - started
        cancelled = gate.cancelled()
        await session.aclose()
        return seen, session.last_gate, recorder.events[at:], took, cancelled

    seen, report, after, took, cancelled = asyncio.run(main())
    assert cancelled, "the gate's call was answered instead of ending as the stop's cancel ends it"
    assert seen, "the gate's pytest was never seen running"
    assert not _pytest_running(probe), "the gate's pytest outlived the halt"
    assert took < 20, took
    assert not report.passed and "the run is stopping" in report.reason, report
    assert [e for e, _ in after if e == "gate.result"] == [], after
    assert [e for e, _ in after if e == "gate.stopped"] == ["gate.stopped"], after


def test_a_stop_during_a_links_connect_starts_no_drive_and_sends_the_coder_nothing(tmp_path, monkeypatch):
    """A /stop requested while a link's session connects (it is not yet among the run's open sessions,
    so the stop cannot halt it): the link registers it halted and hands the coder nothing; a later
    ``start_drive`` starts no task and the lead's ``message`` to the coder answers not run. The vendor
    program is the fake coder (``tests.doubles.fake_coder``); the connect is held on an event."""
    from auto_research.agents.react import execute_coder_message
    from auto_research.agents.roles import _ChainDriver
    from auto_research.run_control import RunControl
    from tests.doubles import fake_coder
    from tests.test_merge_flow import _direct_session, _git, _toolkit_repo

    program = fake_coder(monkeypatch)
    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")

    class HeldMonitor:
        def __init__(self) -> None:
            self.events: list[str] = []
            self.connecting = asyncio.Event()
            self.release = asyncio.Event()

        async def record(self, _team, event, **_kw):
            self.events.append(event)
            if event == "coder.session_start":
                self.connecting.set()
                await self.release.wait()

    control = RunControl()

    class Lead:
        run_control, agent_key = control, "analyst_lead"

        async def _record(self, *_a, **_k):
            return None

    async def main():
        monitor = HeldMonitor()
        session = _direct_session(tmp_path, repo, sdk_client_factory=None, monitor=monitor)
        driver = _ChainDriver(lead=Lead())

        async def build(_spec):
            return session

        driver._build_session = build
        opening = asyncio.create_task(driver._open(session.tool_spec))
        async with asyncio.timeout(30):  # a hang guard
            await monitor.connecting.wait()
            control.request_stop("human /stop")
            monitor.release.set()
            opened = await opening
        session.start_drive("Build it.")
        told = await execute_coder_message(session, "Build it.")
        status, task = session.drive_status, session._drive_task
        await session.aclose()
        return opened is session, list(control.authoring_sessions.values()) == [session], status, task, told

    is_session, registered, status, task, told = asyncio.run(main())
    assert is_session and registered
    assert task is None and status == "idle", (task, status)
    assert told.is_error and told.text == "message was not run: the run is stopping.", told
    assert program.sent == [] and program.starts == 0, (program.sent, program.starts)


def test_a_halt_while_run_ci_reads_the_brief_starts_no_run(tmp_path, monkeypatch):
    """The session halts while ``run_ci`` records its read of the brief (its one await before a run
    starts): the call answers not run and records neither ``coder.ci.start`` nor a result."""
    from auto_research.agents.react import BriefReport
    from auto_research.run_control import RunControl

    state = _fake_tests_job(monkeypatch, lambda _n, _r: _run(passed=True))
    holder: dict = {}

    class HaltingMonitor(_Recorder):  # the ledger: the stop lands while it records the read
        async def record(self, team, event, **kw):
            await super().record(team, event, **kw)
            if event == "coder.toolspec.read":
                holder["session"].halt(RunControl())

    recorder = HaltingMonitor()
    session, _ = _session(tmp_path, monkeypatch, run_gate=_no_submission_gate, monitor=recorder)
    holder["session"] = session
    session.brief = BriefReport(id="brief1", value=session.tool_spec)  # bound, as a link binds its brief

    async def main() -> str:
        text = await session.run_ci()
        await session.aclose()
        return text

    text = asyncio.run(main())
    assert text == "run_ci was not run: the run is stopping.", text
    assert [e for e, _ in recorder.events if e.startswith("coder.ci.")] == [] and state["calls"] == []


def test_a_stop_during_a_submits_gate_ends_the_leads_call_uncharged(tmp_path, monkeypatch):
    """§9.7 Resume ("a submission in flight is not charged") at the run's stop: the human's ``/stop``
    (production's command) lands while the lead's ``submit_for_review`` (production's drive tool,
    ``units.pipeline.session_tools``) has its gate under way. The halt stops the gate (``gate.stopped``,
    no ``gate.result``), and the lead's call ends as the stop's cancel ends it: it holds at the run's stop
    until the stop's steps end, then the run task's cancel lands. It is not answered (no "CI PIPELINE
    FAILED"), no ``pipeline.link.counts`` is written and the submission is not counted. The gate stands in
    for the CI pipeline's runs, which a halt stops (``CiStopped``); the stop's step is held on an event, as
    in ``tests/test_stop_gate.py``; the bounds below are hang guards only."""
    from auto_research.sandbox.gate import CiStopped
    from auto_research.units.pipeline import COUNTS_EVENT, session_tools
    from tests.invariants.drivers import open_run

    holder: dict = {}

    async def gate_until_stopped(_worktree, _spec):
        holder["gate"].set()
        while not holder["session"]._halted:
            await asyncio.sleep(0.01)
        raise CiStopped("the CI pipeline's runs were stopped")

    recorder = _Recorder()
    session, _ = _session(tmp_path, monkeypatch, run_gate=gate_until_stopped, monitor=recorder)
    holder["session"] = session
    submit = next(run for tool, run in session_tools(lambda: session) if tool["name"] == "submit_for_review")

    async def go():
        holder["gate"] = asyncio.Event()
        async with open_run(tmp_path / "run") as run:
            run.control.authoring_sessions["analyst_lead/link1"] = session
            release = asyncio.Event()

            async def held_step():
                await release.wait()

            run.control.add_stop_step(held_step)
            seen: dict = {}

            async def stop_at_the_gate():
                async with asyncio.timeout(30):
                    await holder["gate"].wait()
                    await run.command("/stop")
                    while not any(event == "gate.stopped" for event, _ in recorder.events):
                        await asyncio.sleep(0.01)
                    await asyncio.sleep(0.1)  # the call, still held at the stop while its step runs
                seen["held"] = "ended" not in holder  # the call still holds while the stop's step runs
                release.set()

            watcher = asyncio.ensure_future(stop_at_the_gate())
            answered = None
            try:
                answered = await submit({})
                holder["ended"] = True
                await asyncio.sleep(30)  # an answered call: the stop's cancel still lands in the run task
            except asyncio.CancelledError:
                holder["ended"] = True
            try:
                await watcher
            except asyncio.CancelledError:  # the stop's cancel, landing after a call that did not hold
                pass
            run.control.authoring_sessions.pop("analyst_lead/link1", None)
            await session.aclose()
            return answered, seen

    answered, seen = asyncio.run(go())
    events = [event for event, _ in recorder.events]
    assert answered is None, answered.text
    assert seen["held"], "the call ended before the stop's steps did"
    assert COUNTS_EVENT not in events, events
    assert session.submits_used == 0, session.submits_used
    assert "gate.stopped" in events and "gate.result" not in events, events

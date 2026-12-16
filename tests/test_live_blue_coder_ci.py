"""Opt-in LIVE blue cell: a real coder calls ``run_ci`` on each author harness ([F33], [H13]).

    pytest tests/test_live_blue_coder_ci.py --live -s
    pytest tests/test_live_blue_coder_ci.py --live -s -k claude     # one leg
    pytest tests/test_live_blue_coder_ci.py --live -s -k codex

A REAL ``AuthoringSession`` (``build_authoring_session``: the real harness process in its jail, the
real gate as the session's pipeline) on the fixture toolkit, its brief the band-totals tool with a
``data("demo_rows")`` test on a data set the pipeline provides. One seed turn asks the coder to write
the tool and run ``run_ci`` before it stops. Asserted on our side of the boundary: the tool is offered
and its call reached this process (``coder.ci.result``); its verdict equals ``gate.run_tests_job`` run
by the test on the tree the coder left (valid whatever the coder edited after its last run, and
whatever the gate's structure jobs say); no submission was spent. What the coder writes is recorded, never judged.
A log is written under ``logs/dev/coder-ci/`` before any assertion.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from tests.doubles import EventRecorder
from tests.test_live_coder_matrix import LEGS
from tests.test_toolkit_contract import _DATA_TEST, _need_jail, brief_store, make_toolkit  # noqa: F401

pytestmark = pytest.mark.live

_LEGS = [leg for leg in LEGS if (leg.harness, leg.provider) in
         {("claude-agent-sdk", "anthropic"), ("openai-codex", "deepseek")}]


@pytest.mark.parametrize("leg", _LEGS, ids=[f"{'claude' if 'claude' in leg.harness else 'codex'}-{leg.provider}"
                                            for leg in _LEGS])
def test_a_real_coder_runs_the_ci_pipeline_and_reads_the_gates_verdict(leg, make_toolkit, brief_store, tmp_path,
                                                                      monkeypatch):
    from tests.dev_logs import dev_log_path
    from tests.fixtures import toolkit as fixture

    from auto_research.sandbox.gate import run_tests_job
    from auto_research.sandbox.merge_flow import build_authoring_session
    from auto_research.schemas import ToolSpec, ValidationDataset
    from auto_research.schemas.toolspec import ToolArgument, ToolReturn

    missing = leg.missing_credential()
    if missing:
        pytest.skip(f"{leg.id}: no credential ({missing})")
    from auto_research import toolkit_contract
    from tests.test_data_sets import pinned

    _need_jail()
    root = make_toolkit(stores=[brief_store["entry"]])
    # The launch's pin of data set demo_rows: the current product of (demo, counts, s1) in the run's store,
    # its recipe.json (its CSV holds the bytes of the brief's record), pinned as a launch pins it.
    monkeypatch.setattr(toolkit_contract, "_PINS", None, raising=False)
    toolkit_contract.bind_data_pins({fixture.TOOLKIT_NAME: {"demo_rows": pinned(
        brief_store["store"], "demo_rows", "demo", "counts", "s1")}})
    spec = ToolSpec(
        science_context="Total counts per band are the denominator of every band ratio.",
        expected_behavior=(
            f"Add `band_totals(csv_path, out_dir)` to {fixture.PKG_NAME}/lib/demo_totals.py: it sums the "
            "`low` and `high` columns of a product CSV, writes them as a two-row table into out_dir and "
            "returns it as a product. Register it in the package's TOOL_MANIFEST. Test it on a CSV the "
            "test writes under tmp_path, and add one test marked data(\"demo_rows\") that asks the CI store for "
            "that data set through the seed channel (TOOLKIT_STORE_SEED, {\"data\": \"demo_rows\"}) and reads "
            "what it gets by record."),
        proposed_tool_name="band_totals", target_domain=fixture.PKG_NAME, disposition="extend_existing",
        validation_data=[ValidationDataset(**brief_store["record"])],
        # Required on every tool brief since row RC (F9a, 2026-11-24); each return carries its role
        # (value boxes row 8: the coder declares them in the manifest's `returns`, the CI pipeline checks them).
        arguments=[ToolArgument(name="csv_path", kind="path", type="str", description="The product CSV to sum."),
                   ToolArgument(name="out_dir", kind="output", type="str", description="The call's folder.")],
        returns=[ToolReturn(key="low_total", type="float", description="Sum of the low column, counts.",
                            role="measured"),
                 ToolReturn(key="high_total", type="float", description="Sum of the high column, counts.",
                            role="measured")],
    )
    monkeypatch.setattr("auto_research.sandbox.review.make_review_hook", lambda **_k: (lambda *a, **k: None))
    recorder = EventRecorder()
    session = build_authoring_session(spec, lead=object(), toolkit_root=root, worktree_base=tmp_path / "wt",
                                      coder=leg.member(), direct_branch=fixture.BRANCH, monitor=recorder,
                                      max_turns=40)

    meter = None

    async def run():
        nonlocal meter
        from auto_research.observability.costs import install_cost_meter

        meter = install_cost_meter(run_id="coder-ci", monitor=recorder)  # the coder's spend, booked as in a run
        await session.connect()
        try:
            reply = await session.drive(session.initial_message + "\n\nWhen your tests pass in your shell, "
                                        "call run_ci and make it pass before you stop.")
            # The test jobs on the tree as the coder left it, before the close resets it.
            # The coder's own worktree since row K2 (``run_ci`` runs there), never the toolkit root.
            return (reply, await run_tests_job(session.worktree, session.tool_spec, target=session.target),
                    session.submits_used, session.last_gate)
        finally:
            await session.aclose()

    reply, gate, submits, last_gate = asyncio.run(run())
    results = [d for event, d in recorder.events if event == "coder.ci.result"]
    offered = [d for event, d in recorder.events if event == "coder.tool_use" and "run_ci" in json.dumps(d)]
    failing = sorted(c.name for c in gate.checks if not c.passed)
    gate_jobs = {j.name: j.status for j in gate.jobs}
    log = dev_log_path("coder-ci", leg.id.replace("+", "_"), ".json")
    log.write_text(json.dumps({"leg": leg.id, "cost_usd": getattr(meter, "total_usd", None), "reply": reply, "ci_runs": results, "gate_passed": gate.passed, "gate_test_jobs": gate_jobs,
                               "gate_failing": failing, "events": recorder.events[-300:]}, indent=2, default=str),
                   encoding="utf-8")
    print(f"\n[{leg.id}] cost=${getattr(meter, 'total_usd', None)} ci runs: {[(r['passed'], r['failing_checks']) for r in results]}; gate {gate.passed} "
          f"{failing}\nlog: {log}")

    assert results, f"the coder's run_ci never reached this process (tool_use naming it: {len(offered)})"
    assert offered, "the harness recorded no run_ci call though its result arrived"
    last = results[-1]
    assert (last["jobs"], sorted(last["failing_checks"])) == (gate_jobs, failing), (last, failing)
    assert submits == 0 and last_gate is None

"""The run's counters (``monitor.metrics``), computed from its ledger only.

Quick: a ledger written by production's writers (``RunMonitor.open_instance``, ``CostMeter`` under the
instance a turn sets, ``graph.runtime``'s run-end hook), its spend per instance and subtree, a ledger
from before the instance stamp, the CLI, ``result.json``, ``/status``, and the read-only receipt
store. Slow: a whole run through ``run_research`` (``tests/test_spawn.py``'s run) whose parent
spawns, asks, waits and cites, counted exactly from the ``run.metrics`` line the run wrote, and a
driver run's message to the human.
"""

from __future__ import annotations

import asyncio
import functools
import json
from pathlib import Path

import pytest

from auto_research.models.types import ModelUsage, RoleModelConfig
from tests.test_toolkits_per_unit import configure, two_toolkits  # noqa: F401 — the configured toolkit

PRICED = RoleModelConfig(name="priced", provider="anthropic", model="metrics-test-model")


def _price_map():
    """The run's price map (``observability.prices.PriceMap``, as ``run.start`` records one) pricing
    :data:`PRICED` at $1 an input token and $2 an output token."""
    from auto_research.observability.prices import PriceMap

    return PriceMap(litellm_version="test", source="test", entries={f"anthropic/{PRICED.model}": {
        "input_cost_per_token": 1.0, "output_cost_per_token": 2.0, "litellm_provider": "anthropic",
        "mode": "chat"}})


async def _priced_call(meter, role: str, *, inputs: int, outputs: int) -> None:
    """One call ``role`` makes, priced at $1 an input token and $2 an output token."""
    await meter.record_call(role, PRICED, ModelUsage(input_tokens=inputs, output_tokens=outputs))


def _write_ledger(path: Path) -> None:
    """A parent, its child and its grandchild open on the ledger; calls made in their turns (the
    instance set by ``agents.roles._one_turn_at_a_time``, as every turn entry sets it), a coder call in
    the child's turn, one call outside any turn."""
    from auto_research.agents.roles import _one_turn_at_a_time
    from auto_research.monitor import RunMonitor
    from auto_research.observability.costs import CostMeter

    class Seat:  # what the decorator reads of a seat: its address
        def __init__(self, key: str, meter: CostMeter) -> None:
            self.agent_key, self.meter = key, meter

        @_one_turn_at_a_time
        async def turn(self, calls):
            for role, inputs, outputs in calls:
                await _priced_call(self.meter, role, inputs=inputs, outputs=outputs)

    async def go():
        monitor = RunMonitor(chatter=10, jsonl_path=path)
        meter = CostMeter(monitor=monitor)
        meter.prices = _price_map()  # as a launch binds it
        await monitor.open_instance("reviewer", definition="reviewer")
        await monitor.open_instance("reviewer/c1", definition="analyst", parent="reviewer", call="c1")
        await monitor.open_instance("reviewer/c1/c2", definition="analyst", parent="reviewer/c1", call="c2")
        await Seat("reviewer", meter).turn([("reviewer", 10, 1)])
        await Seat("reviewer/c1", meter).turn([("analyst_worker", 20, 2), ("coder", 100, 0)])
        await Seat("reviewer/c1/c2", meter).turn([("analyst_worker", 5, 5)])
        await _priced_call(meter, "reviewer", inputs=7, outputs=0)  # outside every turn: no instance

    asyncio.run(go())


def test_spend_per_instance_and_subtree_from_production_writers(tmp_path):
    from auto_research.monitor.metrics import ledger_metrics

    ledger = tmp_path / "monitor.jsonl"
    _write_ledger(ledger)

    metrics = ledger_metrics(ledger)

    table = metrics["instances"]
    assert table["reviewer"]["cost_usd"] == 12 and table["reviewer"]["calls"] == 1
    assert table["reviewer/c1"]["cost_usd"] == 24 + 100 and table["reviewer/c1"]["by_model_role"] == {
        "analyst_worker": 24, "coder": 100}
    assert table["reviewer/c1/c2"]["cost_usd"] == 15 and table["reviewer/c1/c2"]["parent"] == "reviewer/c1"
    assert table["reviewer/c1"]["subtree_cost_usd"] == 124 + 15
    assert table["reviewer"]["subtree_cost_usd"] == 12 + 124 + 15
    assert table["reviewer"]["subtree_tokens"]["input_tokens"] == 10 + 20 + 100 + 5
    assert table["reviewer/c1"]["tokens"]["output_tokens"] == 2
    # The call outside every turn is the run's, attributed to no instance, though one instance runs its
    # role: a ledger that names instances is never read by role.
    assert metrics["unattributed"] == {"reviewer": {"cost_usd": 7.0, "calls": 1, "by_model_role": {
        "reviewer": 7.0}, "tokens": {**dict.fromkeys(table["reviewer"]["tokens"], 0), "input_tokens": 7}}}
    assert metrics["cost_usd"] == 12 + 124 + 15 + 7 and metrics["llm_calls"] == 5 and metrics["attributed_by_role"] == 0


def test_a_verdict_is_no_result_report_and_the_overseer_no_root(tmp_path):
    """Main's ruling D1 (row ON): the overseer's verdict on a spawn and the co-lead's on a submission are
    counted in no report figure; the overseer is an instance with its own spend, no root; the roots, its
    spend and the unattributed spend sum to the run's total. Ledger written by production's writers
    (``RunMonitor.open_instance``, ``CostMeter`` in a turn); the accepted turns' lines as the door writes them."""
    from auto_research.agents.roles import _one_turn_at_a_time
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import read_rows
    from auto_research.monitor.metrics import run_metrics
    from auto_research.observability.costs import CostMeter

    ledger = tmp_path / "monitor.jsonl"

    class Seat:
        def __init__(self, key: str, meter: CostMeter) -> None:
            self.agent_key, self.meter = key, meter

        @_one_turn_at_a_time
        async def turn(self, role, inputs):
            await _priced_call(self.meter, role, inputs=inputs, outputs=0)

    async def go():
        monitor = RunMonitor(chatter=10, jsonl_path=ledger)
        meter = CostMeter(monitor=monitor)
        meter.prices = _price_map()
        await monitor.open_instance("reviewer", definition="reviewer")
        await monitor.open_instance("overseer", definition="overseer")
        await monitor.open_instance("analyst_lead_l1_colead", definition="colead", parent="reviewer")
        await Seat("reviewer", meter).turn("reviewer", 10)
        await Seat("overseer", meter).turn("overseer", 3)
        for actor, turn, cls in (("reviewer", "t1", "reviewer_report"), ("overseer", "t2", "overseer_verdict"),
                                 ("analyst_lead_l1_colead", "t3", "verdict")):
            await monitor.record("run", f"{actor}.turn.accepted", level=3, actor=actor, summary="accepted",
                                 data={"turn": turn, "class": cls})
            await monitor.record("run", "unit.turn.result", level=3, actor=actor, summary="filed",
                                 data={"turn": turn, "outcome": "filed", "result": "{}"})

    asyncio.run(go())
    metrics = run_metrics(list(read_rows(ledger)))

    assert metrics["reports"] == {"reviewer_report": 1}
    assert set(metrics["report_status"]) == {"reviewer_report"}
    assert metrics["cost_per_result_report"] == metrics["cost_usd"] == 10 + 3
    assert metrics["instances"]["overseer"]["cost_usd"] == 3 and "overseer" not in metrics["roots"]
    assert sum(metrics["roots"].values()) + metrics["instances"]["overseer"]["cost_usd"] == metrics["cost_usd"]


def test_a_ledger_from_before_the_instance_stamp_attributes_a_role_one_instance_runs(tmp_path):
    from auto_research.monitor.events import read_rows
    from auto_research.monitor.metrics import run_metrics

    ledger = tmp_path / "monitor.jsonl"
    _write_ledger(ledger)
    rows = list(read_rows(ledger))
    for row in rows:  # as a ledger written before cost.call named its instance
        (row.get("data") or {}).pop("instance", None)

    metrics = run_metrics(rows)

    # One instance runs the reviewer: its calls are that instance's; two run analyst_worker: unattributed.
    assert metrics["instances"]["reviewer"]["cost_usd"] == 12 + 7 and metrics["attributed_by_role"] == 2
    assert sorted(metrics["unattributed"]) == ["analyst_worker", "coder"]
    assert metrics["unattributed"]["analyst_worker"]["cost_usd"] == 24 + 15


def test_the_run_end_line_the_cli_result_and_the_shell_command(tmp_path, monkeypatch, capsys):
    from auto_research.cli.main import _write_result
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.graph.runtime import _record_run_metrics
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.__main__ import main
    from auto_research.monitor.metrics import METRICS_EVENT, ledger_metrics, recorded_metrics
    from auto_research.sandbox.workspace import resolve_record

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    ledger = resolve_record("metrics-run", "monitor.jsonl")
    ledger.parent.mkdir(parents=True)
    _write_ledger(ledger)

    async def end():
        await _record_run_metrics(RunMonitor(chatter=10, jsonl_path=ledger, run_id="metrics-run"))

    asyncio.run(end())

    recorded = recorded_metrics(ledger)
    assert recorded == ledger_metrics(ledger) and recorded["cost_usd"] == 158
    _write_result("metrics-run", {"status": "done"})
    assert json.loads((ledger.parent / "result.json").read_text())["metrics"] == recorded
    assert main(["metrics", str(ledger.parent), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == json.loads(json.dumps(recorded))
    lines = [r for r in map(json.loads, ledger.read_text().splitlines()) if r["event"] == METRICS_EVENT]
    assert len(lines) == 1 and lines[0]["level"] == 1


def test_a_failure_to_compute_is_recorded_on_the_line(tmp_path, monkeypatch):
    from auto_research.graph.runtime import _record_run_metrics
    from auto_research.monitor import RunMonitor, metrics
    from auto_research.monitor.metrics import recorded_metrics

    ledger = tmp_path / "monitor.jsonl"
    _write_ledger(ledger)

    def broken(*args, **kwargs):
        raise RuntimeError("no rows")

    monkeypatch.setattr(metrics, "ledger_metrics", broken)
    asyncio.run(_record_run_metrics(RunMonitor(chatter=10, jsonl_path=ledger)))

    assert recorded_metrics(ledger) == {"error": "RuntimeError('no rows')"}


def test_status_shows_the_counters_before_the_monitors_answer(tmp_path):
    from auto_research.hitl.commands import CommandContext, dispatch_command
    from auto_research.run_control import RunControl

    ledger = tmp_path / "monitor.jsonl"
    _write_ledger(ledger)

    async def answer(question: str) -> str:
        return "reporter says: all is well"

    ctx = CommandContext(run_control=RunControl(), roster=lambda: [], monitor_jsonl_path=ledger,
                         status_answer=answer)
    reply = asyncio.run(dispatch_command("/status", ctx))

    assert reply.startswith("```\nRUN METRICS\n") and reply.endswith("reporter says: all is well")
    assert "spend      $158.0000 over 5 call(s)" in reply
    assert "reviewer (reviewer): $12.0000, subtree $151.0000" in reply


def test_the_shell_reads_a_live_runs_receipts_without_writing(tmp_path):
    """A torn last line (the run still writing it) is skipped by the reader and left in place."""
    from auto_research.monitor.metrics import open_receipts
    from auto_research.provenance import ReceiptStore

    root = tmp_path / "receipts"
    writer = ReceiptStore(root)
    receipt = writer.mint(source="w", kind="result", produced_by="read_file", data="x", env_default=False)
    with open(writer.ledger, "ab") as handle:
        handle.write(b'{"handle": "w:r2", "ki')  # a line the run is writing
    before = writer.ledger.read_bytes()

    reader = open_receipts(root)

    assert reader.read_only and reader.get(receipt.handle) is not None and reader.get("w:r2") is None
    assert writer.ledger.read_bytes() == before and not (root / "receipts.torn").exists()
    with pytest.raises(RuntimeError, match="mints nothing"):
        reader.mint(source="w", kind="result", produced_by="read_file", data="y", env_default=False)
    # The run's own store, when this process holds it, is the one read.
    assert ReceiptStore.at(tmp_path / "held") is open_receipts_held(tmp_path / "held")


def test_a_damaged_receipt_record_is_named_and_its_boxes_read_unknown(tmp_path):
    """A torn line before the last is damage the reader refuses, as the writer does; the counters the
    ledger alone gives still come, the store's failure named."""
    from auto_research.monitor.metrics import ledger_metrics, render_metrics
    from auto_research.provenance import ReceiptStore

    ledger = tmp_path / "monitor.jsonl"
    _write_ledger(ledger)
    writer = ReceiptStore(tmp_path / "receipts")
    writer.mint(source="w", kind="result", produced_by="read_file", data="x", env_default=False)
    with open(writer.ledger, "ab") as handle:
        handle.write(b'{"torn\n')
    writer.mint(source="w", kind="result", produced_by="read_file", data="y", env_default=False)

    metrics = ledger_metrics(tmp_path)

    assert "damaged line(s) before its end" in metrics["receipts_error"] and metrics["cost_usd"] == 158
    assert "value citations count as unknown" in render_metrics(metrics)


def open_receipts_held(root: Path):
    from auto_research.monitor.metrics import open_receipts
    from auto_research.provenance import ReceiptStore

    held = ReceiptStore.at(root)
    held.mint(source="h", kind="result", produced_by="read_file", data="z", env_default=False)
    return open_receipts(root)


def test_a_monitor_that_fails_leaves_the_counters_in_the_status_reply(tmp_path):
    from auto_research.hitl.commands import CommandContext, dispatch_command
    from auto_research.run_control import RunControl

    ledger = tmp_path / "monitor.jsonl"
    _write_ledger(ledger)

    async def boom(question: str) -> str:
        raise RuntimeError("provider unavailable")

    ctx = CommandContext(run_control=RunControl(), roster=lambda: [], monitor_jsonl_path=ledger, status_answer=boom)
    reply = asyncio.run(dispatch_command("/status", ctx))

    assert reply.startswith("```\nRUN METRICS\n") and "could not answer" in reply and "provider unavailable" in reply


def test_texts_between_the_coder_and_the_human_are_counted_by_who_sent_them(tmp_path):
    """The coder's question to the human (``coder.ask_human``) and the human's answer, recorded on the
    coder's query (``channel.reply`` under the asker ``coder``), as ``sandbox.merge_flow`` and
    ``hitl.router`` write them."""
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.metrics import ledger_metrics

    ledger = tmp_path / "monitor.jsonl"

    async def go():
        monitor = RunMonitor(chatter=10, jsonl_path=ledger)
        await monitor.record("analyst", "coder.ask_human", level=3, summary="q", actor="coder",
                             data={"question": "Which unit?"})
        await monitor.record("run", "channel.reply", level=3, summary="a", actor="coder",
                             data={"query_id": "q1", "answer": "keV", "files": [], "notes": []})
        await monitor.record("run", "channel.reply", level=3, summary="a", actor="analyst_lead",
                             data={"query_id": "q2", "answer": "yes", "files": [], "notes": []})

    asyncio.run(go())

    assert ledger_metrics(ledger)["messages"] == {"coder->human": 1, "human->coder": 1, "human->unit": 1}


def test_a_claude_sdk_session_booked_at_its_close_names_its_unit(tmp_path):
    """A CLI process ended mid-turn books what it streamed at its close, outside any turn of the unit:
    the booking still names the unit's instance."""
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import read_rows
    from auto_research.observability.costs import install_cost_meter
    from tests.test_unit_runtime_claude import _bare

    ledger = tmp_path / "monitor.jsonl"

    async def go():
        install_cost_meter(run_id="sdk-close", monitor=RunMonitor(chatter=10, jsonl_path=ledger)).prices = _price_map()
        runtime = _bare()
        runtime.unit.agent_key = "reviewer/c1"
        runtime.unit.model = type("Model", (), {"config": PRICED})()
        runtime._client = None  # the process is gone
        runtime._unbooked = [ModelUsage(input_tokens=3, output_tokens=1)]
        await runtime.close()

    asyncio.run(go())

    (call,) = [r for r in read_rows(ledger) if r["event"] == "cost.call"]
    assert call["data"]["instance"] == "reviewer/c1" and call["data"]["total_cost_usd"] == 5


# ── whole runs ──────────────────────────────────────────────────────────────────────────────


@pytest.mark.slow
def test_a_run_that_spawns_asks_and_cites_is_counted_exactly(tmp_path, monkeypatch):
    import os

    import yaml

    from auto_research.config_paths import CONFIG_DIR_ENV
    from auto_research.models.types import ModelResponse, ToolCall
    from auto_research.monitor.metrics import ledger_metrics
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir
    from tests.fixtures.store_records import RECORD as STORE_RECORD
    from tests.test_ask_reports import JOB
    from tests.test_spawn import _launch, _ledger, _research_run
    from tests.invariants.drivers import CLAIM, handles_in, handles_shown, report_content, tool_named

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    child = source = "holder"
    # The child's member is priced at $1 an input token, and its first call reports its usage: the
    # run spends $2.
    models = Path(os.environ[CONFIG_DIR_ENV]) / "models.yaml"
    member = yaml.safe_load(models.read_text(encoding="utf-8"))["roles"]["analyst"]["members"][0]
    # The harness skips the launch's price item (stand-in members), so the run prices at litellm's own
    # map: the member's entry there is set for this test (litellm's caches cleared both ways).
    from litellm.utils import _invalidate_model_cost_lowercase_map

    from auto_research.observability import prices

    price = pytest.MonkeyPatch()
    # The spawn tool reads each member's price once per process (``units.spawn._listed_price``, an
    # lru_cache): the run gets a cache of its own, put back with the entry, so this test's price never
    # reaches a later test's spawn tool (it did: test_spawn_model read $1e+06 for openai/fake).
    from auto_research.units import spawn as spawn_module

    price.setattr(spawn_module, "_listed_price",
                  functools.lru_cache(maxsize=None)(spawn_module._listed_price.__wrapped__))
    price.setitem(prices.litellm().model_cost, f"{member['provider']}/{member['model']}", {
        "input_cost_per_token": 1.0, "output_cost_per_token": 0.0, "litellm_provider": member["provider"],
        "mode": "chat"})
    _invalidate_model_cost_lowercase_map()
    first = ModelResponse(content="", stop="tool_use", usage=ModelUsage(input_tokens=2), tool_calls=[
        ToolCall(id="u0", name="write_report", arguments={"content": report_content("worker", claim=CLAIM)})])

    def cite(sent):
        handle = handles_in(sent.user_text(), source, "r")[0]
        claim = f"The band ratio is {{{{{handle}#/ratio}}}}, read from the result {{{{{handle}}}}}."
        return ("write_report", {"content": report_content("reviewer", claim=claim)})

    reviewer_net.load([
        ("spawn", {"definition": "analyst", "name": child, "brief": ""}),  # answered before the registry: not sent
        ("spawn", {"definition": "no_such_definition", "name": child, "brief": "Say what the product holds."}),
        ("spawn", {"definition": "analyst", "name": child, "brief": "Say what the product holds."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("ask", {"to": "human", "brief": JOB}),
        ("ask", {"to": child, "brief": JOB, "urgency": "high"}),  # an undeclared argument: the door refuses
        ("ask", {"to": child, "brief": JOB}),
        ("wait_for_reply", {"timeout_s": 120}),
        cite,
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([
        first, ("turn_end", {"summary": "filed"}),
        lambda sent: (tool_named(sent, "band_pa_summary"), {"csv_path": str(product), "src": dict(STORE_RECORD)}),
        lambda sent: ("write_report", {"content": (
            "# status\nsucceeded\n# answer\nThe band ratio is "
            f"{{{{{handles_shown(sent, source, 'r')[0]}#/ratio}}}}.\n")}),
        ("turn_end", {"summary": "answered"}),
    ])

    try:
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))
    finally:
        price.undo()
        _invalidate_model_cost_lowercase_map()

    assert not reviewer_net.errors and not child_net.errors and not reviewer_net.script and not child_net.script
    rows = _ledger(tmp_path)
    (line,) = [r for r in rows if r["event"] == "run.metrics"]
    metrics = line["data"]
    assert metrics["spawns"] == {"requested": 3, "refused": {"grant": 1}, "not_started": 0, "started": 1,
                                 "filed": 1, "failed": 0, "open": 0, "not_sent": 1}
    assert metrics["jobs"] == {"requested": 3, "asked": 1, "refused": {"human": 1}, "answered": 1, "failed": 0,
                               "open": 0, "not_sent": 1}
    # Both waits parked until the child's report and its answer came: time passed in each.
    assert metrics["waits"]["calls"] == 2 and metrics["waits"]["idle_s"] > 0
    # Each class as the door recorded it on the accepted turn, none read from a template; the overseer's
    # verdict on the spawn (every run holds the overseer, row ON) is no result report (main's ruling D1).
    assert [r["data"]["verdict"] for r in rows if r["event"] == "overseer.review"] == ["approved"]
    assert metrics["reports"] == {"answer": 1, "reviewer_report": 1, "analyst_report": 1}
    assert metrics["report_status"] == {"answer": {"succeeded": 1}, "reviewer_report": {"?": 1},
                                        "analyst_report": {"succeeded": 1}}
    assert metrics["classes_from_template"] == 0 and metrics["reports_unread"] == 0
    # The reviewer's claim stands in its rationale, abstract, section and key finding: one value and one
    # whole cite each; the answer's one value, the same one: five occurrences of one distinct value.
    assert {k: v for k, v in metrics["citations"].items() if v} == {"evidence": 5, "whole": 4}
    assert {k: v for k, v in metrics["distinct_citations"].items() if v} == {"evidence": 1, "whole": 1}
    assert metrics["citation_errors"] == []
    # Every call is its instance's: the reviewer's ten, the child's five (brief turn two, job turn three),
    # the overseer's two (its review of the one spawn, row ON).
    assert metrics["unattributed"] == {} and metrics["llm_calls"] == 17
    assert metrics["instances"]["reviewer"]["calls"] == 10 and metrics["instances"][child]["calls"] == 5
    assert metrics["instances"]["overseer"]["calls"] == 2
    assert metrics["instances"][child]["parent"] == "reviewer"
    assert metrics["cost_usd"] == 2 and metrics["instances"][child]["cost_usd"] == 2
    assert metrics["instances"]["reviewer"]["subtree_cost_usd"] == 2
    # The overseer is an instance with its own spend line, no root of the team's tree (main's ruling D1).
    assert set(metrics["roots"]) == {"reviewer"}
    assert metrics["cost_per_evidence_citation"] == 2 / 1 and metrics["cost_per_result_report"] == 2 / 3
    # The line is what any later reader computes from the ledger and the receipt store.
    store = ReceiptStore.for_run(run_dir(run_id))
    assert ledger_metrics(tmp_path / "monitor.jsonl", store=store) == metrics


@pytest.mark.slow
def test_a_seats_text_to_the_human_its_reply_and_its_wait_are_counted(tmp_path):
    from auto_research.monitor.metrics import ledger_metrics
    from tests.invariants.drivers import Reply, open_run

    async def go():
        async with open_run(tmp_path, human=[Reply("Tabulate the second product.")]) as run:
            ask = ("message", {"to": "human", "text": "Which product should I tabulate?"})
            await run.turn("worker", [ask, ("wait_for_reply", {}), *run.file_script("worker")])
            return run

    run = asyncio.run(go())
    metrics = ledger_metrics(run.ledger, store=run.receipts)

    assert metrics["messages"] == {"human->unit": 1, "unit->human": 1}
    assert metrics["waits"]["calls"] == 1 and metrics["reports"] == {"analyst_report": 1}
    assert metrics["classes_from_template"] == 0


def test_a_link_reopened_at_a_resume_books_its_coder_to_its_holder(tmp_path, monkeypatch, two_toolkits):
    """Row K8: a turn the run stopped in goes on inside its holder's turn entry (a decorated one, as
    ``Unit`` restores it), and the link it reopens books its coder's spend to the holder."""
    from auto_research.agents.roles import _one_turn_at_a_time
    from auto_research.observability.costs import install_cost_meter
    from tests.invariants.drivers import coder_edit
    from tests.test_pipeline_restore import HOLDER, _Run

    root, _beta = two_toolkits
    run = _Run(tmp_path, monkeypatch, root, "metrics-reopen")
    install_cost_meter(run_id=run.run_id, monitor=run.monitor)
    run.coder.load([coder_edit(), {}])
    live = run.chain()

    async def phase():
        session = await run.file_and_open(live, "t1", "c1")
        await run.submit(live, session, approved=False)

    try:
        asyncio.run(phase())
        rows = run.rows()
        mark = len(rows)
        restored = run.chain()

        class Holder:  # the holder's turn entry, as every unit's is
            agent_key = HOLDER

            @_one_turn_at_a_time
            async def go_on(self):
                await restored.restore(rows, HOLDER, "t1")
                (group,) = restored.groups.values()
                await group.session._drive_task
                return group

        group = asyncio.run(Holder().go_on())
        run.sessions.append(group.session)
        assert group.reopened
        coder = [r for r in run.after(mark) if r["event"] == "cost.call" and r["data"]["role"] == "coder"]
        assert coder and {r["data"].get("instance") for r in coder} == {HOLDER}
    finally:
        run.close()

"""Opt-in live check B9: one seat, two turns, a compaction inside the first and an image eviction
at the boundary — on the configured worker model, wired as `graph/runtime.py` wires a worker.

What is real: the worker role and its prompt, `AgentRole._react_loop`, the quick channel, the
receipt store, the run ledger, the cost meter, our own compaction (CLAUDE.md §9.12: provider
compaction is off) and the configured Anthropic model. What is faked: the toolkit process only (a
`_FakeSandbox` whose `tk_plot` returns a long text and three real PNG figures), which is outside
the code under test.

The member's input limit is lowered through a config directory (`context_tokens: 70000`, so the
compaction trigger is 63,000 tokens) and the task asks for eight plots: ~6k tokens of text and
~5.4k image tokens each, so the first turn passes the trigger, and its 24 figures (~43k image
tokens) exceed the 40k budget, so the second turn's opening keeps only the newest whole sets.

Checks: both turns file their report; the first records our own compaction mid-turn (a
``<unit>.<action>.compaction`` line with its trigger; no provider compaction, which is off, ruling
B12); the second opens carrying fewer figures than the first produced; the second
report places a figure produced in the first turn (round-1 figures stay citable); no provider
error; the ledger rebuild of every call equals what the adapter was sent; spend recorded.

    pytest tests/test_live_session_compaction.py --live -s

Estimated cost on claude-sonnet-5 ($2/$10 per MTok): ~20 calls averaging ~50k prompt tokens,
mostly cache reads, plus one compaction pass (~65k read): about $1–2.

The B9 cell asserts our own compaction since row 6a LV2 (it asserted a provider compaction, off by
ruling B12). The second cell, ``test_live_session_compacts_mid_turn_and_continues_seeded``,
is the SDK runtimes' live compaction (row CX, step 3 LV): ``AUTO_RESEARCH_HARNESS=<sdk>`` selects the
runtime; measured 2026-11-22 at $0.56 (openai-codex) and $0.99 (claude-agent-sdk).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from dotenv import load_dotenv

from tests.dev_logs import dev_log_path

pytestmark = pytest.mark.live

KEY = "analyst_worker_0"
_TEXT = "\n".join(
    f"bin {i}: rate {100 + i}.0 counts/s, background {3 + i % 7}.5 counts/s, PD {i % 11}.2 %"
    for i in range(330)
)  # ~6k tokens


def _config_dir(tmp: Path, window: int) -> Path:
    repo = Path(__file__).resolve().parents[1] / "config"
    out = tmp / "config"
    shutil.copytree(repo, out)
    models = yaml.safe_load((out / "models.yaml").read_text())
    for member in models["roles"]["analyst"]["members"]:
        member["context_tokens"] = window
    (out / "models.yaml").write_text(yaml.safe_dump(models, sort_keys=False))
    # The run folder is in the worker's opener's reach (set below): a figure outside it is dropped at
    # capture (the first B9 draw lost all 24 that way).
    return out


def _png(path: Path, shade: int) -> dict:
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (1400, 1000), (250, 250, 250))
    draw = ImageDraw.Draw(image)
    draw.line([(80, 900 - 7 * shade), (1320, 120 + 5 * shade)], fill=(20, 60, 160), width=6)
    draw.text((90, 60), f"segment {shade}", fill=(0, 0, 0))
    image.save(path)
    return {"path": str(path), "caption": f"rate versus energy, segment {shade}",
            "mime_type": "image/png", "produced_by": "tk_plot",
            "created_at": datetime.now(UTC).isoformat(),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def test_live_one_seat_two_turns_compaction_and_boundary_eviction(tmp_path, monkeypatch):
    load_dotenv()
    monkeypatch.setenv("AUTO_RESEARCH_CONFIG_DIR", str(_config_dir(tmp_path, 70_000)))

    from auto_research.agents import history
    from auto_research.agents.roles import AnalystAgent
    from auto_research.hitl.router import SeatRouter
    from auto_research.models import resolve
    from auto_research.models.providers.anthropic import AnthropicProvider
    from auto_research.monitor import RunMonitor
    from auto_research.observability import install_cost_meter
    from auto_research.provenance.store import ReceiptStore
    from auto_research.run_control import RunControl
    from tests.test_sandbox import _FakeRegistry, _FakeSandbox

    run_dir = tmp_path / "runs" / "b9"
    folder = run_dir / KEY
    (folder / "figures").mkdir(parents=True)
    counter = {"n": 0}

    def plot(module, fn, args):
        counter["n"] += 1
        n = counter["n"]
        figures = [_png(folder / "figures" / f"seg{n}_{k}.png", 3 * n + k) for k in range(3)]
        return {"exit_code": 0, "stdout": f"segment {n}\n{_TEXT}", "figures": figures}

    log = dev_log_path("compaction", "live_session_compaction", ".jsonl")
    monitor = RunMonitor(run_id="b9", jsonl_path=log, chatter=3)
    meter = install_cost_meter(run_id="b9", monitor=monitor)
    handle = next(h for h in resolve("analyst").handles if h.config.provider == "anthropic")
    sent: list[list] = []
    real_call = AnthropicProvider.call

    async def observed(self, messages, config, **kwargs):  # records, then the real adapter
        sent.append(list(messages))
        return await real_call(self, messages, config, **kwargs)

    monkeypatch.setattr(AnthropicProvider, "call", observed)

    worker = AnalystAgent(
        model=handle, sandbox=_FakeSandbox(tool_fn=plot),
        registry=_FakeRegistry(known={"tk_plot"}, mcp=set()), monitor=monitor,
    )
    worker.agent_key = KEY
    worker.report_dir = folder
    worker.receipts = ReceiptStore.for_run(run_dir)
    # Its opener (step 3): a figure is minted only where the unit's opener answers it, in its reach.
    from auto_research.sandbox.opener import Opener

    worker.opener = Opener.for_unit(read=(run_dir,), tmp=None)
    control = RunControl(ledger=monitor)
    worker.run_control = control
    worker.channel = SeatRouter(control, monitor=monitor)
    worker.channel.register(KEY, worker)

    first = (
        "Plot each of eight spectrum segments: call tk_plot eight times, one call per segment, "
        "with no arguments. Then write your report: one finding per segment that names its plot, "
        "with the first plot placed as a figure, and end your turn."
    )
    # Each brief its parent's (step 6a: one entry for a turn from a brief, `Unit.run_brief`).
    report1 = asyncio.run(worker.run_brief(first, sender="analyst_lead"))
    first_turn = [json.loads(line) for line in log.read_text().splitlines()]
    figures_turn1 = list(worker._figure_catalog["self"])
    second = (
        "Write a short report on the segments you plotted in your earlier turn, placing the very "
        "first plot from that turn as its figure, and end your turn. Run no new plots."
    )
    sent_before = len(sent)
    report2 = asyncio.run(worker.run_brief(second, sender="analyst_lead"))
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    print(f"\n[B9] ledger {log}; spend ${meter.total_usd:.3f}; calls {meter.calls}")

    assert worker.last_filed_form is not None, "turn 2 filed through turn_end"
    assert report1.status != "failed" and report2.status != "failed"
    assert not [r for r in rows if r["event"].endswith(".model_call_failed")], "no overflow"
    # Our own compaction (§9.12), mid-turn in the first turn: a forced or media-pressure line the
    # unit's own loop recorded; provider compaction is off (B12), so no line carries a server flag.
    mine = [r for r in rows if r.get("actor") == KEY and r["event"].endswith(".compaction")]
    assert not [r for r in mine if (r.get("data") or {}).get("server")], "a provider compaction ran"
    mid_turn = [r for r in first_turn if r.get("actor") == KEY and r["event"].endswith(".compaction")
                and not r["event"].endswith(".history.compaction") and (r.get("data") or {}).get("trigger")]
    assert mid_turn, "the first turn passed its forced line and our compaction never ran"
    opening = sent[sent_before]
    assert 0 < len(opening[1].figures) < len(figures_turn1), "the boundary kept the newest sets"
    # Ruling B6.3/B8 (`harness.context.keep_newest`): sets are kept or dropped whole, the newest first.
    # `tk_plot` returns one set of three per call, in the catalog's order.
    kept = {f.sha256 for f in opening[1].figures}
    sets = [{f.sha256 for f in figures_turn1[i:i + 3]} for i in range(0, len(figures_turn1), 3)]
    assert kept <= set().union(*sets), "the boundary carried a figure the first turn did not produce"
    assert sets[-1] <= kept, "the boundary dropped the newest figure set"
    assert all(s <= kept or not (s & kept) for s in sets), "the boundary split a figure set"
    turns = list(history.turns_for(log, KEY).values())
    first_sha = figures_turn1[0].sha256
    assert any(f.sha256 == first_sha for f in report2.figures), "round-1 figures stay citable"
    rebuilt = [[history.encode_message(m) for m in c.messages] for t in turns for c in t.calls]
    assert rebuilt == [[history.encode_message(m) for m in call] for call in sent]
    assert meter.total_usd > 0


# ── an SDK session compacts mid-turn (row CX, ruling R2; step 3 LV) ──────────────────────────────

#: The SDK session cell's task: one large tool result (the bins) passes the forced line mid-turn.
SESSION_TASK = ("Make 600 energy bins, then compute the upper limit on their mean polarization fraction at a "
                "99% confidence level. Report the limit.")
#: The human's words the session cell sends through `/steer`, before the compaction.
SESSION_STEER = "Please state the confidence level next to the limit in your report."
#: The member's window (`context_tokens`) of the session cell: its forced line (window - 20k - 13k)
#: sits a few thousand tokens above the opening prompt, below the prompt after the bins return.
#: Codex 0.171 (measured 2026-11-22): the prompt after the bins is ~44k and a seeded session's floor
#: ~31-33k, so its line sits at 35k (a 53k window compacted every round, six times).
SESSION_WINDOW = {"claude-agent-sdk": 56_000, "openai-codex": 68_000}


def test_live_session_compacts_mid_turn_and_continues_seeded(tmp_path):
    """On the runtime ``AUTO_RESEARCH_HARNESS`` selects (an SDK), a worker wired as production wires it,
    on a member whose window is small (``context_tokens``; ``AUTO_RESEARCH_SESSION_WINDOW`` overrides),
    compacts mid-turn: the bins' large result passes the forced line, the driver stops the runtime,
    the fork answers the sections, the session restarts seeded ``[system, task, record]`` and the
    turn goes on to an accepted ``turn_end``. A human's ``/steer`` (production's command path) lands
    before the compaction; the record holds the task and the human's words word for word.

        AUTO_RESEARCH_HARNESS=claude-agent-sdk pytest tests/test_live_session_compaction.py --live -s -k session
    """
    import dataclasses
    import os

    from auto_research.agents.roles import AnalystAgent
    from auto_research.graph.runtime import command_context
    from auto_research.hitl.commands import dispatch_command
    from auto_research.monitor import RunMonitor
    from auto_research.observability.costs import install_cost_meter
    from auto_research.run_control import RunControl
    from auto_research.sandbox.workspace import create_run_workspace
    from tests import live_red
    from tests.live_harness import harnessed, paired_seat, selected_harness
    from auto_research.units.wiring import attach_channel, wire_unit

    load_dotenv()
    harness = selected_harness()
    if harness not in SESSION_WINDOW:
        pytest.skip(f"set AUTO_RESEARCH_HARNESS to one of {sorted(SESSION_WINDOW)}")
    window = int(os.environ.get("AUTO_RESEARCH_SESSION_WINDOW") or SESSION_WINDOW[harness])
    seat = dataclasses.replace(paired_seat("analyst", harness), context_tokens=window)
    root = live_red.demo_toolkit(tmp_path)
    steered: list[str] = []

    class _SteerAtStart(RunMonitor):
        """The run's monitor; the human's `/steer` goes in through production's command path as the
        worker's turn starts, so it is delivered at the turn's first step, before any compaction."""

        async def record(self, team, event, **kwargs):
            recorded = await super().record(team, event, **kwargs)
            if event.endswith(".turn_start") and not steered:
                steered.append(await dispatch_command(f"/steer all {SESSION_STEER}", ctx))
            return recorded

    ledger = dev_log_path("compaction", f"session_{harness}", ".jsonl")
    monitor = _SteerAtStart(chatter=3, jsonl_path=ledger)
    print(f"\n[session-compaction] {harness} window {window:,} ledger {ledger}")
    with harnessed("analyst", seat):
        worker = AnalystAgent(monitor=monitor)
        create_run_workspace(monitor.run_id, ["analyst_worker_0"])
        control = RunControl(ledger=monitor)
        # The human's commands over the run's roster (step 6a: every unit by instance).
        ctx = command_context(control, units=lambda: {"analyst_worker_0": worker}, monitor=monitor,
                              run_id=monitor.run_id)
        run = live_red.demo_context(root, run_id=monitor.run_id, control=control, monitor=monitor)

        async def main():
            monitor.cost_meter = install_cost_meter(run_id=monitor.run_id, monitor=monitor)
            try:
                await wire_unit(worker, "analyst_worker_0", run)
                attach_channel((worker,), run_id=monitor.run_id, run_control=control, monitor=monitor)
                return await worker.run_brief(SESSION_TASK, sender="analyst_lead")
            finally:
                await worker.driver.close()
                for sandbox in run.sandboxes:
                    await sandbox.shutdown()
                await run.processes.shutdown()

        report = asyncio.run(main())
    rows = [json.loads(line) for line in ledger.read_text().splitlines() if line.strip()]
    mine = [r for r in rows if r.get("actor") == KEY]
    compactions = [r for r in mine if r["event"].endswith(".compaction")]
    results = [r for r in mine if r["event"].endswith(".tool_result")]
    cost = getattr(monitor.cost_meter, "total_usd", None)
    record = {
        "runtime": worker.model.config.runtime, "seat": f"{seat.provider}:{seat.model}", "window": window,
        "cost_usd": cost, "steer_reply": [str(s)[:200] for s in steered], "status": getattr(report, "status", None),
        "compactions": [{k: r["data"].get(k) for k in ("trigger", "number", "mode", "prompt_tokens", "window",
                                                      "before", "after", "problems", "attempts")}
                        for r in compactions],
        "events": sorted({r["event"].split(".", 1)[-1] for r in mine}),
    }
    dev_log_path("compaction", f"session_{harness}_record", ".json").write_text(
        json.dumps(record, indent=2, default=str), encoding="utf-8")
    print(f"[session-compaction] ${cost} compactions {len(compactions)} status {record['status']}")

    assert steered and "queued" in str(steered[0]), steered
    assert compactions, "the session never passed its forced line"
    first = compactions[0]
    assert first["data"]["trigger"] == "forced", first["data"]
    message = (first["data"].get("history") or {}).get("message") or ""
    assert SESSION_STEER in message, "the record restates the human's words word for word"
    # The session restarted seeded [system, task, record]: the ledger's rebuild of the request after it.
    from auto_research.agents import history

    [turn] = list(history.turns_for(ledger, KEY).values())
    seeded = [c.messages for c in turn.calls
              if [getattr(m, "role", None) for m in c.messages] == ["system", "user", "user"]
              and str(c.messages[2].content) == message]
    assert seeded, "no request after the compaction was seeded [system, task, record]"
    assert SESSION_TASK in str(seeded[0][1].content), "the seed restates the task word for word"
    assert first["data"].get("sections"), "the fork answered the record's sections"
    # The turn went on after the compaction and ended on an accepted turn_end.
    after = [r for r in results if r["sequence"] > first["sequence"]]
    assert any(r["data"].get("tool") == "turn_end" and not r["data"].get("is_error") for r in after), \
        "no accepted turn_end after the compaction"
    assert report is not None and report.status == "succeeded", record

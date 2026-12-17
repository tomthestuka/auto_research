"""Opt-in live check B9: one seat, two turns, a compaction inside the first and one at the
boundary, losing no figure (each stays named and reopenable), on the configured Anthropic analyst member, wired as production wires a working
analyst (``units.wiring.wire_unit``).

What is real: the analyst unit and its prompt, its loop, its shell server and opener, the quick
channel, the receipt store, the run ledger, the cost meter, our own compaction (CLAUDE.md §9.12:
provider compaction is off), the configured Anthropic model, and the plotting tool's manifest entry
(``research_toolkit.plot_utils.tk_plot``, in a throwaway toolkit checkout read by production's
registry and passed through the launch check). What is faked: the toolkit process only (row F1a,
ruled 2026-12-01): ``tests.doubles.FakeSandbox`` stands in for the unit's REPL, its shell calls
forwarded to the shell server production wired; it answers ``tk_plot`` by writing three real PNG
figures into the output folder the runtime hands the call and returning a long text, so production
places, hashes and mints the figures. The store's servers are stood in as the red cells stand them
in (``tests.live_red.stand_in_store``): ``tk_plot`` reads a stored record, so a figure's chain
reaches the store and a report may place it (the lineage job). Not done for the faked process,
and read by no check: the REPL's pinned toolkit view (receipts stamp the checkout's HEAD, the same
commit here), the task's environment line and the environment fingerprint on receipts.

The member's window is lowered (``context_tokens: 130000``, through ``tests.seats``), so its forced
line is 97,000 tokens (window - 20k output reserve - 13k margin), and the task asks for eight
plots: ~6k tokens of text and ~5.4k image tokens each, ~108k with the ~15k prefix, so the first
turn passes the line.

What a compaction keeps (user ruling 2026-12-02): the context falls within its threshold and no
information is lost, "not lost" meaning retrievable and visible by handle and logic. The image
content riding a record is not required (production's figure carrying stays as it is); every
figure receipt minted before a cut is named in its record, or reachable from what the record names
(its call's result, whose ``view_receipt`` lists the figure), and ``view_receipt`` of the figure
returns the image.

Every request the adapter was sent is recorded and tagged: a compaction fork (``tool_choice="none"``,
``agents.compaction.fork_call``) or a loop request, and whether it returned. Checks: both turns
file their report; no provider compaction (off, ruling B12); the first turn records our own
compaction mid-turn (a ``<unit>.<action>.compaction`` line, trigger forced or media); every
compaction record, the turn boundary's included, loses no figure minted before it (above); the
second report places a figure of the first plot (round-1 figures stay citable); no provider
error; the ledger's rebuild of every loop call equals what the adapter was sent; every fork that
returned is a fork attempt a compaction line records without an error; spend recorded. No check
reads a prompt size (row C2 changes how it is read).

    pytest tests/test_live_session_compaction.py --live -s -k two_turns

Estimated cost on claude-sonnet-5 ($2/$10 per MTok): ~15-25 loop calls at 20-110k prompt tokens,
mostly cache reads, plus two to four forks (one at the turn boundary; a fork reads only the cached
prefix and writes the rest, up to ~110k): about $2-4, $6 at worst (the 2026-12-01 run cost $3.29 over 51
calls: a 70k window put its forced line at 37k, 17 compactions ran in one turn, no figure was
minted).

The B9 cell asserts our own compaction since row 6a LV2 (it asserted a provider compaction, off by
ruling B12). The second cell, ``test_live_session_compacts_mid_turn_and_continues_seeded``,
is the SDK runtimes' live compaction (row CX, step 3 LV): ``AUTO_RESEARCH_HARNESS=<sdk>`` selects the
runtime; measured 2026-11-22 at $0.56 (openai-codex) and $0.99 (claude-agent-sdk).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import textwrap
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.dev_logs import dev_log_path

pytestmark = pytest.mark.live

KEY = "analyst_worker_0"
_TEXT = "\n".join(
    f"bin {i}: rate {100 + i}.0 counts/s, background {3 + i % 7}.5 counts/s, PD {i % 11}.2 %"
    for i in range(330)
)  # ~6k tokens
#: B9's member window (``context_tokens``): its forced line at 97,000 tokens (user ruling 2026-12-02).
B9_WINDOW = 130_000
#: The function name a model calls for ``research_toolkit.plot_utils.tk_plot`` (``ToolkitRegistry``).
PLOT_FUNCTION = "research_toolkit_plot_utils_tk_plot"

_MANIFEST = '''
TOOL_MANIFEST = {
    "research_toolkit.plot_utils.tk_plot": {
        "module": "plot_utils.lib.plot", "fn": "tk_plot",
        "description": ("Plot one spectrum segment of a stored event list: three figures of rate "
                        "versus energy, and the segment's binned rates as text."),
        "args_schema": {"type": "object", "properties": {
            "src": {"kind": "record", "type": "object",
                    "description": "The stored event list, as the data catalog names it."},
            "segment": {"kind": "setting", "type": "integer", "description": "Which segment, 1 to 8."},
            "output": {"kind": "output", "shape": "folder",
                       "description": "The folder the figures are written into."}},
            "required": ["src", "segment"]},
        "returns": {"$stdout": "measured", "$products": "measured"},
    },
}
'''

#: The tool's code, never run in this cell: the faked process (``plot`` and ``_png`` below) does the
#: same work in the test's own process, since a test imports no module it wrote.
_LIB = '''
import hashlib
from datetime import UTC, datetime
from pathlib import Path


def tk_plot(src, segment, output):
    from PIL import Image, ImageDraw

    figures = []
    for k in range(3):
        path = Path(output) / f"seg{segment}_{k}.png"
        image = Image.new("RGB", (1400, 1000), (250, 250, 250))
        draw = ImageDraw.Draw(image)
        draw.line([(80, 900 - 7 * k), (1320, 120 + 5 * k)], fill=(20, 60, 160), width=6)
        draw.text((90, 60), f"segment {segment}, panel {k + 1}", fill=(0, 0, 0))
        image.save(path)
        figures.append({"path": str(path), "caption": f"rate versus energy, segment {segment}, panel {k + 1}",
                        "mime_type": "image/png", "produced_by": "tk_plot",
                        "created_at": datetime.now(UTC).isoformat(),
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    print(f"segment {segment}")
    for i in range(330):
        print(f"bin {i}: rate {100 + i}.0 counts/s, background {3 + i % 7}.5 counts/s, PD {i % 11}.2 %")
    return {"figures": figures}
'''


def _plot_toolkit(folder: Path) -> Path:
    """The throwaway toolkit holding ``tk_plot``, a committed checkout (receipts stamp its commit)
    passed through the launch check the run path runs (``check_toolkit_manifests``)."""
    from auto_research.sandbox.registry import check_toolkit_manifests
    from tests.fixtures.toolkit import commit_root

    pkg = folder / "toolkit" / "plot_utils"
    (pkg / "skills").mkdir(parents=True)
    (pkg / "lib").mkdir()
    (pkg / "__init__.py").write_text("from plot_utils.skills import TOOL_MANIFEST\n")
    (pkg / "skills" / "__init__.py").write_text(textwrap.dedent(_MANIFEST))
    (pkg / "lib" / "__init__.py").write_text("")
    (pkg / "lib" / "plot.py").write_text(textwrap.dedent(_LIB))
    root = commit_root(pkg.parent)
    check_toolkit_manifests(root)
    return root


def _png(path: Path, shade: int, segment: object, panel: int) -> dict:
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (1400, 1000), (250, 250, 250))
    draw = ImageDraw.Draw(image)
    draw.line([(80, 900 - 7 * shade), (1320, 120 + 5 * shade)], fill=(20, 60, 160), width=6)
    draw.text((90, 60), f"segment {segment}, panel {panel}", fill=(0, 0, 0))
    image.save(path)
    return {"path": str(path), "caption": f"rate versus energy, segment {segment}, panel {panel}",
            "mime_type": "image/png", "produced_by": "tk_plot",
            "created_at": datetime.now(UTC).isoformat(),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _figures_lost(compactions: list, mine: list, store) -> list[str]:
    """What a compaction lost (user ruling 2026-12-02: "not lost" is retrievable and visible by handle
    and logic): for each compaction line in ``compactions`` and each figure receipt a tool result of
    ``mine`` (the unit's ledger lines) showed before it, a problem when the record neither names the
    figure nor names its call's result whose ``view_receipt`` lists it; and for every such figure, a
    problem when production's ``view_receipt`` (``agents.react.execute_view_receipt``) does not return
    its image: a file whose bytes hash to the receipt's ``sha256``.

    A mid-turn record is its line's ``history.message``; the turn boundary's line
    (``<unit>.history.compaction``) carries none, its record being the user message after the system
    prompt of the next turn's seed (``<unit>.<action>.turn_start``, ``history.seed_json``;
    ``harness.context.history_seed``)."""
    import hashlib
    import re

    from auto_research.agents.react import execute_view_receipt

    def names(text: str, handle: str) -> bool:
        return re.search(re.escape(handle) + r"(?![0-9])", text) is not None

    def record_of(cut: dict) -> str | None:
        text = ((cut["data"] or {}).get("history") or {}).get("message")
        if text is not None or not cut["event"].endswith(".history.compaction"):
            return text
        start = next((r for r in mine if r["sequence"] > cut["sequence"] and r["event"].endswith(".turn_start")
                      and ((r["data"] or {}).get("history") or {}).get("seed_json")), None)
        if start is None:
            return None
        seed = json.loads(start["data"]["history"]["seed_json"])
        users = [m for m in seed if m.get("role") == "user"]
        return str(users[0].get("content") or "") if users else None

    def image_bytes_match(path: str | None, sha256: str) -> bool:
        try:
            return path is not None and hashlib.sha256(Path(path).read_bytes()).hexdigest() == sha256
        except OSError:
            return False

    results = {r.call_id: r.handle for r in store.receipts(kind="result")}
    problems: list[str] = []

    async def check() -> None:
        views: dict = {}

        async def view(handle: str):
            if handle not in views:
                views[handle] = await execute_view_receipt(store, {"handle": handle})
            return views[handle]

        for cut in compactions:
            where = f"{cut['event']} #{(cut['data'] or {}).get('number')} (sequence {cut['sequence']})"
            text = record_of(cut)
            if text is None:
                problems.append(f"{where}: its record is not on the ledger")
                continue
            shown = [f.get("handle") for row in mine if row["sequence"] < cut["sequence"]
                     and row["event"].endswith(".tool_result")
                     for f in ((row["data"] or {}).get("history") or {}).get("figures") or ()]
            for handle in dict.fromkeys(shown):
                receipt = store.get(handle) if handle else None
                if receipt is None:
                    problems.append(f"{where}: a figure shown with handle {handle!r}, no receipt of this run")
                    continue
                result = results.get(receipt.call_id)
                reached = names(text, handle) or (
                    result is not None and names(text, result) and names((await view(result)).text, handle))
                if not reached:
                    problems.append(f"{where}: {handle} is neither named in the record nor listed by a result it names")
                opened = await view(handle)
                if opened.is_error or len(opened.figures) != 1 or \
                        not image_bytes_match(opened.figures[0].path, receipt.sha256):
                    problems.append(f"{where}: view_receipt {handle} does not return its image")

    asyncio.run(check())
    return list(dict.fromkeys(problems))


def test_live_one_seat_two_turns_compactions_lose_no_figure(tmp_path, monkeypatch):
    import dataclasses

    from auto_research.agents import history
    from auto_research.agents.roles import AnalystAgent
    from auto_research.models import load_registry
    from auto_research.models.providers.anthropic import AnthropicProvider
    from auto_research.monitor import RunMonitor
    from auto_research.observability.costs import install_cost_meter
    from auto_research.run_control import RunControl
    from auto_research.sandbox.workspace import create_run_workspace
    from auto_research.units.wiring import attach_channel, wire_unit
    from tests import live_red
    from tests.doubles import FakeSandbox
    from tests.live_harness import harnessed, selected_harness
    from tests.seats import configured_seat

    if selected_harness() not in (None, "auto_research"):
        pytest.skip("B9 reads what our own loop sends the Anthropic adapter; the next cell runs the SDKs")
    members = load_registry().resolve("analyst").handles
    index = next((i for i, h in enumerate(members) if h.config.provider == "anthropic"), None)
    if index is None:
        pytest.skip("no configured analyst member is Anthropic's")
    seat = dataclasses.replace(configured_seat("analyst", index), harness=None, context_tokens=B9_WINDOW)
    live_red.stand_in_store(monkeypatch)  # tk_plot reads a stored record; the store's servers stood in
    root = _plot_toolkit(tmp_path)

    calls = {"n": 0}

    def plot(module, fn, args):
        """The toolkit process's answer to ``tk_plot``: three figures written into the call's own
        output folder (the runtime placed it), so production mints them, and the segment's text."""
        if (module, fn) != ("plot_utils.lib.plot", "tk_plot"):
            return {"exit_code": 1, "stdout": "", "stderr": f"no tool {module}.{fn} in this process"}
        calls["n"] += 1
        n, segment = calls["n"], args.get("segment")
        folder = Path(args["output"])
        figures = [_png(folder / f"seg{segment}_{k}.png", 3 * n + k, segment, k + 1) for k in range(3)]
        return {"exit_code": 0, "stdout": f"segment {segment}\n{_TEXT}", "figures": figures}

    # Every request the adapter was sent, tagged: a compaction fork declares its tools and refuses
    # them (`tool_choice="none"`), a loop request does not; and whether it returned. A failed attempt
    # a retry repeats is a request the ledger does not rebuild, and a fork that raised is recorded as
    # an attempt with its error.
    sent: list[tuple[str, list, bool]] = []
    real_call = AnthropicProvider.call

    async def observed(self, messages, config, **kwargs):
        kind, returned = ("fork" if kwargs.get("tool_choice") == "none" else "loop"), False
        try:
            response = await real_call(self, messages, config, **kwargs)
            returned = True
            return response
        finally:
            sent.append((kind, list(messages), returned))

    monkeypatch.setattr(AnthropicProvider, "call", observed)

    first = (
        f"Plot each of eight spectrum segments of the stored event list {json.dumps(live_red.DEMO_RECORD)}: "
        f"call {PLOT_FUNCTION} eight times, one call per segment (1 to 8). Then write your report: one "
        "finding per segment that names its plot, with the first plot placed as a figure, and end your turn."
    )
    second = (
        "Write a short report on the segments you plotted in your earlier turn, placing the very "
        "first plot from that turn as its figure, and end your turn. Run no new plots."
    )
    ledger = dev_log_path("compaction", "live_session_compaction", ".jsonl")
    monitor = RunMonitor(chatter=3, jsonl_path=ledger)
    with harnessed("analyst", seat):
        worker = AnalystAgent(monitor=monitor)
        create_run_workspace(monitor.run_id, [KEY])
        control = RunControl(ledger=monitor)
        run = live_red.demo_context(root, run_id=monitor.run_id, control=control, monitor=monitor)

        async def main():
            meter = monitor.cost_meter = install_cost_meter(run_id=monitor.run_id, monitor=monitor)
            try:
                await wire_unit(worker, KEY, run)
                # The toolkit process only: the REPL production wired is never started.
                worker.sandbox = FakeSandbox(tool_fn=plot, mcp_client=worker.sandbox.mcp_client)
                attach_channel((worker,), run_id=monitor.run_id, run_control=control, monitor=monitor)
                # Each brief its parent's (step 6a: one entry for a turn from a brief, `Unit.run_brief`).
                report1 = await worker.run_brief(first, sender="analyst_lead")
                produced = list(worker._figure_catalog["self"])
                report2 = await worker.run_brief(second, sender="analyst_lead")
                return report1, report2, produced, meter
            finally:
                await worker.driver.close()
                for sandbox in run.sandboxes:
                    await sandbox.shutdown()
                await run.processes.shutdown()

        report1, report2, figures_turn1, meter = asyncio.run(main())
    rows = [json.loads(line) for line in ledger.read_text().splitlines() if line.strip()]
    loops = [messages for kind, messages, returned in sent if kind == "loop" and returned]
    forks = [messages for kind, messages, returned in sent if kind == "fork" and returned]
    mine = [r for r in rows if r.get("actor") == KEY]
    compactions = [r for r in mine if r["event"].endswith(".compaction")]
    attempts = [a for r in compactions for a in (r["data"] or {}).get("attempts") or []]
    starts = [r["sequence"] for r in mine if r["event"] == "unit.turn.start"]
    record = {
        "seat": f"{seat.provider}:{seat.model}", "window": B9_WINDOW, "cost_usd": meter.total_usd,
        "loop_requests": len(loops), "fork_requests": len(forks), "figures_turn1": len(figures_turn1),
        "statuses": [getattr(report1, "status", None), getattr(report2, "status", None)],
        "compactions": [{"event": r["event"], "attempts": len((r["data"] or {}).get("attempts") or []),
                         **{k: (r["data"] or {}).get(k) for k in ("trigger", "number", "mode", "record_tokens")}}
                        for r in compactions],
    }
    dev_log_path("compaction", "live_session_compaction_record", ".json").write_text(
        json.dumps(record, indent=2, default=str), encoding="utf-8")
    print(f"\n[B9] ledger {ledger}; spend ${meter.total_usd:.3f}; {len(loops)} loop and {len(forks)} fork requests")

    assert worker.last_filed_form is not None, "turn 2 filed through turn_end"
    assert report1.status != "failed" and report2.status != "failed", record
    assert not [r for r in rows if r["event"].endswith(".model_call_failed")], "no overflow"
    assert len(starts) == 2, starts
    # Provider compaction is off (B12): no line records one (`harness.context`'s `.server_compaction`).
    assert not [r for r in mine if r["event"].endswith(".server_compaction")], "a provider compaction ran"
    # Our own compaction (§9.12), mid-turn in the first turn: a forced or media-pressure line the
    # unit's own loop recorded.
    mid_turn = [r for r in compactions if r["sequence"] < starts[1]
                and (r["data"] or {}).get("trigger") in ("forced", "media")]
    assert mid_turn, "the first turn passed its forced line and our compaction never ran"
    # No compaction lost a figure (user ruling 2026-12-02): each figure minted before a cut is named
    # in its record or reached from it, and reopens with view_receipt; the turn boundary's record
    # (`.history.compaction`) is one of them.
    assert any(r["event"].endswith(".history.compaction") for r in compactions), "no turn-boundary record"
    assert figures_turn1, "the first turn minted no figure"
    lost = _figures_lost(compactions, mine, worker.receipts)
    assert not lost, lost
    # The very first plot is segment 1's set of three panels: any of them stays citable in turn 2.
    first_set = {f.sha256 for f in figures_turn1[:3]}
    assert first_set & {f.sha256 for f in report2.figures}, "round-1 figures stay citable"
    # The ledger rebuilds every loop call as the adapter was sent it; every fork that returned is a
    # fork attempt a compaction line records without an error, and no other fork was sent.
    turns = list(history.turns_for(ledger, KEY).values())
    rebuilt = [[history.encode_message(m) for m in c.messages] for t in turns for c in t.calls]
    assert rebuilt == [[history.encode_message(m) for m in call] for call in loops]
    assert len(forks) == sum(1 for a in attempts if "error" not in a), record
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
    turn goes on to an accepted ``turn_end``. A human's ``/steer`` goes in through production's command
    path (``hitl.commands.dispatch_command``) as the turn is briefed: it waits in the worker's inbox and
    reaches the turn at its first step, before the compaction; the record holds the task and the
    human's words word for word.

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

    harness = selected_harness()
    if harness not in SESSION_WINDOW:
        pytest.skip(f"set AUTO_RESEARCH_HARNESS to one of {sorted(SESSION_WINDOW)}")
    window = int(os.environ.get("AUTO_RESEARCH_SESSION_WINDOW") or SESSION_WINDOW[harness])
    seat = dataclasses.replace(paired_seat("analyst", harness), context_tokens=window)
    root = live_red.demo_toolkit(tmp_path)
    steered: list[str] = []

    ledger = dev_log_path("compaction", f"session_{harness}", ".jsonl")
    monitor = RunMonitor(chatter=3, jsonl_path=ledger)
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
                # The human's `/steer`, through production's command path: queued in the worker's inbox
                # (a steer wakes no idle seat), delivered at its turn's first step.
                steered.append(await dispatch_command(f"/steer 1 {SESSION_STEER}", ctx))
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

    assert steered and "Steer **queued** for `analyst_worker_0`" in str(steered[0]), steered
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

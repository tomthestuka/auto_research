"""The compaction audit: a block-level account of every replay point, by the production rules.

For each point of the replay (``scripts/compaction_replay.py``: the three ledgers, every seat,
the points where a compaction happened or the trigger fires), the production compaction
(``harness.context.compact``) runs by code alone with its accounting seam switched on
(``trace=``, ``harness.context.Seams``): the compactor reports every block as it handles it (class,
tokens, fate, where it went) and every block of the record as it places it. This script only
switches the seam on and aggregates; it classifies nothing itself. The per-class reconciliation
``before = kept + transformed + dropped`` is the seam's own. For the points a fork
answered in the replay, the recorded answer is replayed as the fork's (no model call): its sections
enter the record as the production compaction places them.

It also writes, for chosen points, the slices a reader reads in full: each BEFORE context cut at
block boundaries (the readable classes whole; a tool output's body to its head; opaque thinking
named only), beside the AFTER record.

    python scripts/compaction_audit.py            # the table and the inventories
    python scripts/compaction_audit.py --slices   # also the reader slices

Outputs under ``logs/dev/compaction-audit-<date>/``: ``table.md``, ``inventories/<point>.json``,
``slices/<point>/``. No model is called.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import compaction_replay as cr  # noqa: E402
from auto_research.agents import compaction  # noqa: E402
from auto_research.harness import context  # noqa: E402
from auto_research.models import ModelMessage, ModelResponse, ToolResultMessage  # noqa: E402

OUT = ROOT / "logs" / "dev" / f"compaction-audit-{dt.date.today().isoformat()}"
REPLAY = sorted((ROOT / "logs" / "dev").glob("compaction-replay-2026-11-19*"))
#: A slice holds at most this many characters of the BEFORE context.
SLICE_CHARS = 120_000
#: A tool output's body in a slice: its head only (the receipt holds it; stubs carry it).
RESULT_HEAD = 400
DEFECT_POINTS = {"faraday-refs.analyst_lead.35d1fe33.c4", "polevo-20261.analyst_worker_0.ae4c5e1f.tb",
                 "polevo-20261.analyst_lead.643dbba3.c69",
                 # every seat covered: a reviewer, a librarian, the worker_1 boundary a fork passed
                 "polevo-20261.reviewer.8985d7c8.c18", "faraday-refs.librarian_io.80c7ff80.c1",
                 "polevo-20261.analyst_worker_1.088077f9.tb"}


def recorded_answers() -> dict[str, dict]:
    """Per point, the fork's last structured answer the replay recorded (attempt 3 first)."""
    out: dict[str, dict] = {}
    for folder in REPLAY:
        path = folder / "run.jsonl"
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r.get("phase") != "B" or "attempts" not in r:
                continue
            parsed = [a["parsed"] for a in r["attempts"] if a.get("parsed")]
            if parsed and (r["point"] not in out or folder.name.endswith("-19")):
                out[r["point"]] = {"parsed": parsed[-1], "accepted": r.get("mode") == "fork",
                                   "run": folder.name}
    return out


def answering(sections: dict):
    """A fork answered by a recorded answer, mapped onto today's schema (B5c): the standing
    sections as recorded, ``needed`` from ``keep_whole``, the trajectory marked as the new
    prompt's to write."""
    mapped = {"analysis": "", **{k: sections.get(k) or "None" for k in context.PROGRESS_SECTIONS},
              "trajectory": sections.get("trajectory") or cr.NEW_PROMPT,
              "needed": list(sections.get("needed") or sections.get("keep_whole") or ()),
              "paper_digests": list(sections.get("paper_digests") or ())}

    async def fork(messages, definitions, feedback, guide=""):
        return ModelResponse(stop="end_turn", parsed=mapped)
    return fork


def render_block(message: Any, cls_of: dict) -> str:
    """One message of a BEFORE context as a reader reads it (classes labelled)."""
    if isinstance(message, ModelMessage):
        return f"[{message.role} message]\n{message.content}"
    if isinstance(message, ModelResponse):
        lines = []
        if message.content:
            lines.append(f"[the unit's visible text (C2)]\n{message.content}")
        if any(isinstance(p, dict) and p.get("type") in ("thinking", "redacted_thinking", "reasoning")
               for p in message.provider_parts):
            lines.append("[thinking: opaque (signature / encrypted), not readable]")
        for c in message.tool_calls:
            lines.append(f"[the unit calls {c.name}]\n{json.dumps(c.arguments, ensure_ascii=False)}")
        return "\n".join(lines)
    if isinstance(message, ToolResultMessage):
        lines = []
        for p in message.results:
            body = p.content or ""
            head = body if len(body) <= RESULT_HEAD else (
                body[:RESULT_HEAD] + f"\n… [{len(body):,} characters in all; receipt {p.receipt}]")
            lines.append(f"[result of {p.name}{' (error)' if p.is_error else ''}]\n{head}")
        return "\n".join(lines)
    return ""


def after_for_reader(text: str) -> str:
    """The AFTER record as a reader reads it (B5c: no result is kept whole, so as written)."""
    return text


async def main(slices: bool) -> None:
    from auto_research import env
    from auto_research.observability.costs import context_window_for

    env.load_dotenv(env._ENV_FILE, override=False)
    (OUT / "inventories").mkdir(parents=True, exist_ok=True)
    answers = recorded_answers()
    agg_code = defaultdict(lambda: defaultdict(float))
    agg_fork = defaultdict(lambda: defaultdict(float))
    fork_rows: list[dict] = []
    chosen: list[tuple] = []
    for run in cr.RUNS:
        rows = cr.rows_of(cr.LEDGERS / run / "monitor.jsonl")
        models = cr.seat_models(rows)
        events: list[dict] = []
        roles = {a: cr.replay_role(run, a, m, rows, events) for a, m in models.items()}
        for point in cr.points_for(run, rows, lambda a: context_window_for(roles[a][1].config)):
            if point.actor not in roles:
                continue
            role, handle = roles[point.actor]
            window = context_window_for(handle.config)
            host = cr.replay_host(role, live=False, bill=[], point_id=point.id)
            events: list[dict] = []
            result = await cr.compact_point(point, role, host, trace=events.append)
            inv = result.inventory
            (OUT / "inventories" / f"{point.id}.code.json").write_text(json.dumps(
                {"point": point.id, "window": window, **inv, "trace": events}, default=str,
                indent=1), encoding="utf-8")
            for cls, row in inv["reconciliation"].items():
                for k, v in row.items():
                    agg_code[cls][k] += v
            if point.id in answers:
                fhost = replace(host, fork=answering(answers[point.id]["parsed"]))
                fevents: list[dict] = []
                fres = await cr.compact_point(point, role, fhost, trace=fevents.append)
                finv = fres.inventory
                (OUT / "inventories" / f"{point.id}.fork.json").write_text(json.dumps(
                    {"point": point.id, "window": window, "notes": fres.notes, **finv,
                     "trace": fevents}, default=str, indent=1), encoding="utf-8")
                for cls, row in finv["reconciliation"].items():
                    for k, v in row.items():
                        agg_fork[cls][k] += v
                sec = defaultdict(int)
                for e in fevents:
                    if e["side"] == "after" and e["origin"] == "the fork":
                        sec[e["label"]] += e["tokens"]
                fork_rows.append({"point": point.id, "accepted_then": answers[point.id]["accepted"],
                                  "window": window, "fork_sections": dict(sec), "notes": len(fres.notes),
                                  "after": finv["after"], "before": finv["before"]})
                if slices and (answers[point.id]["accepted"] or point.id in DEFECT_POINTS):
                    chosen.append((point, fres))
            elif slices and point.id in DEFECT_POINTS:
                chosen.append((point, result))
    write_table(agg_code, agg_fork, fork_rows)
    if slices:
        write_slices(chosen)


def write_table(agg_code, agg_fork, fork_rows) -> None:
    def table(agg, title):
        lines = [f"## {title}", "", "| class | before | kept | transformed | dropped | after |",
                 "|---|---|---|---|---|---|"]
        for cls in context.CLASSES:
            r = agg[cls]
            lines.append(f"| {cls.upper()} | {r['before']/1e6:.2f}M | {r['kept']/1e6:.2f}M | "
                         f"{r['transformed']/1e6:.2f}M | {r['dropped']/1e6:.2f}M | {r['after']/1e6:.2f}M |")
        total = {k: sum(agg[c][k] for c in context.CLASSES) for k in ("before", "after")}
        lines.append(f"| total | {total['before']/1e6:.2f}M | | | | {total['after']/1e6:.2f}M |")
        return lines

    lines = ["# Compaction audit — mechanical class table", "",
             "Every block reported by the compactor itself as it handled it (its accounting seam, "
             "`harness.context.Seams`, switched on by this script); tokens = characters / 3.5 (images and PDFs as the "
             "harness estimates them). Kept = verbatim, restated by code, carried; transformed = "
             "stubbed by code, summarised or read by the fork, a superseded draft; dropped = runtime "
             "texts, a no-fork C2, an output named only by its stub. Runtime = notices, nudges, the "
             "record's own headings.", ""]
    lines += table(agg_code, "All points, compacted by code alone")
    lines += [""] + table(agg_fork, "The points a fork answered in the replay, its recorded answer replayed")
    lines += ["", "## Fork sections per point (tokens; the recorded answer, marked in place)", "",
              "| point | accepted then | C3 progress | C2 reasoning | digests | notes | after total (share) |",
              "|---|---|---|---|---|---|---|"]
    for r in fork_rows:
        s = r["fork_sections"]
        c3 = sum(v for k, v in s.items() if k in ("Done", "Open", "Current work", "Next"))
        c2 = sum(v for k, v in s.items() if k in ("Why this path", "Tried and failed"))
        dig = sum(v for k, v in s.items() if "Paper digests" in k or k == "Paper digests")
        after = sum(r["after"].values())
        lines.append(f"| {r['point']} | {r['accepted_then']} | {c3:,} | {c2:,} | {dig:,} | {r['notes']} "
                     f"| {after:,} ({100 * after / r['window']:.1f}%) |")
    (OUT / "table.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_slices(chosen) -> None:
    for point, result in chosen:
        folder = OUT / "slices" / point.id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "after.txt").write_text(after_for_reader(result.text), encoding="utf-8")
        current, n = [], 0
        size = 0
        for i, message in enumerate(context._complete(point.messages)):
            block = f"=== block {i} ===\n" + render_block(message, {})
            if size + len(block) > SLICE_CHARS and current:
                n += 1
                (folder / f"before_{n:02d}.txt").write_text("\n\n".join(current), encoding="utf-8")
                current, size = [], 0
            while len(block) > SLICE_CHARS:  # one block larger than a slice: cut it
                n += 1
                (folder / f"before_{n:02d}.txt").write_text(block[:SLICE_CHARS], encoding="utf-8")
                block = f"=== block {i} (continued) ===\n" + block[SLICE_CHARS:]
            current.append(block)
            size += len(block)
        if current:
            n += 1
            (folder / f"before_{n:02d}.txt").write_text("\n\n".join(current), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--slices", action="store_true")
    asyncio.run(main(parser.parse_args().slices))

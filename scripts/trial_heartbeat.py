#!/usr/bin/env python3
"""Append a 30-minute mechanical heartbeat for one live trial. No model, so it cannot forget.

**Why this exists.** A watcher agent's turn *ends* when it finishes a heartbeat, and nothing wakes
it: five watchers spawned on 2026-09-08 each filed heartbeat 1 and went to `completed` while
reporting that they were "waiting in the background". Resuming them costs the parent's context per
heartbeat, which is the one thing the arrangement exists to avoid.

So the labour is split. Everything mechanical -- phase, counts, cost, cap proximity, errors -- is
arithmetic over an append-only ledger and needs no judgment, so it runs here, detached, for the
life of the run. The watcher agents are then resumed only for the part that genuinely needs a
model: reading an actor's own words for signs of rationalising a blockage, and answering questions.

Lines beginning `ALERT:` are the wake signal. A parent can watch all five notes files with one
`grep --line-buffered '^ALERT:'` and be interrupted only when something is actually wrong.

    python3 scripts/trial_heartbeat.py <run_dir> <notes_file> [interval_s]
"""

from __future__ import annotations

import json
import re
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

#: Caps this campaign runs under, from `config/orchestration.yaml`. Proximity to a cap is the
#: signal that precedes fabrication, so it is computed rather than eyeballed.
CAPS = {"tool_author_cap": 12, "debate_max_rounds": 3, "max_iterations": 3, "review_submits": 5}

#: What a *provider* fault looks like when a vendor reports one, matched structurally rather than
#: by substring. An HTTP status only counts when something names it as one ("Error code: 429",
#: "status 413", "HTTP 429"), because a bare three-digit run appears constantly inside real
#: scientific output -- exposure times, Stokes parameters, MJDs.
_PROVIDER_FAULT = re.compile(
    r"(?:(?:error\s+code|status(?:\s+code)?|HTTP)\W{0,3}\b(?:429|413|401|403|500|502|503|529)\b)"
    r"|\b(?:429|413|529)\s+(?:Too\s+Many|Payload|Request\s+Entity|Overloaded|request_too_large)"
    r"|insufficient_quota|credit_balance|rate_limit_error|billing_error|authentication_error"
    r"|request_too_large|AccessDenied|Unpurchased|InvalidApiKey|overloaded_error"
    # Alibaba reports a capacity throttle as HTTP **400** whose body carries `ServiceUnavailable`
    # and a literal `<503>`, so the outer status disagrees with the real error. Slot 6 of the first
    # demonstration batch died on exactly this (2026-09-08): the retry layer read 400, judged it a
    # permanent bad request, and killed the run after one attempt on what was a transient overload.
    # Matched on the body's own vocabulary, since the status line lies.
    r"|ServiceUnavailable|<503>|being throttled|system capacity limits"
    r"|ToolkitBranchUnclean|Tool not registered",
    re.IGNORECASE,
)


def summarise(ledger: Path) -> dict:
    """Everything worth knowing about a run, from its ledger alone."""
    events: Counter[str] = Counter()
    cost = 0.0
    tools: list[str] = []
    commits: list[str] = []
    gate_pass = gate_fail = review_pass = review_fail = 0
    rotations: list[str] = []
    tool_errors: list[str] = []
    provider_errors: list[str] = []
    cycles: list[dict] = []
    worker_status: Counter[str] = Counter()
    verdicts: list[bool] = []
    last_event = ""
    lines = 0

    if not ledger.exists():
        return {"lines": 0, "missing": True}

    with ledger.open("r", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if not line.strip():
                continue
            lines += 1
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            event = row.get("event", "")
            data = row.get("data") or {}
            events[event] += 1
            last_event = event or last_event

            if event == "cost.call":
                cost += float(data.get("total_cost_usd") or 0.0)
            elif event == "gate.result":
                gate_pass += bool(data.get("passed"))
                gate_fail += not data.get("passed")
            elif event == "review.result":
                review_pass += bool(data.get("approved"))
                review_fail += not data.get("approved")
            elif event == "commit":
                if data.get("tool"):
                    tools.append(str(data["tool"]))
                if data.get("commit_sha"):
                    commits.append(str(data["commit_sha"])[:10])
            elif event == "provider.key_rotation":
                rotations.append(f"{data.get('provider')}→{data.get('slot')}")
            elif event == "analyst.lead.cycle":
                cycles.append(
                    {"filed": data.get("filed"), "committed": data.get("committed")}
                )
            elif event == "reviewer.analysis_review.verdict" and "accepted" in data:
                verdicts.append(bool(data["accepted"]))
            elif event in (
                "analyst.analysis.report",
                "analyst.worker.initial_report",
                "analyst.worker.revision",
            ):
                report = data.get("report")
                status = (report or {}).get("status") if isinstance(report, dict) else None
                if status or data.get("status"):
                    worker_status[str(status or data.get("status"))] += 1

            # A TOOL error is ordinary: a failed shell command, a bad argument, a retry the loop
            # is built to absorb. Counted, never alerted on.
            text = str(data.get("text") or "")
            if data.get("is_error") and text:
                tool_errors.append(text[:160])

            # A PROVIDER error is the thing worth waking someone for, and it is found by looking
            # where providers actually report — an `error` field, or an event whose own name says
            # so — never by scanning arbitrary tool output. Substring-matching "429" against tool
            # text made `0.36692140104299825` a quota alert on the first real batch: a guard that
            # cries wolf is one somebody switches off over the run that matters.
            candidate = " ".join(
                str(data.get(field) or "") for field in ("error", "reason", "message", "detail")
            )
            if "error" in event or "fail" in event or event.endswith(".retry"):
                candidate += " " + text
            if candidate.strip() and _PROVIDER_FAULT.search(candidate):
                provider_errors.append(f"{event}: {candidate.strip()[:200]}")

    return {
        "lines": lines,
        "missing": False,
        "cost": round(cost, 2),
        "last_event": last_event,
        "tools": tools,
        "commits": commits,
        "gate": (gate_pass, gate_fail),
        "review": (review_pass, review_fail),
        "rotations": rotations,
        "errors": provider_errors[-4:],
        "error_total": len(provider_errors),
        "tool_errors": tool_errors[-3:],
        "tool_error_total": len(tool_errors),
        "cycles": cycles,
        "worker_status": dict(worker_status),
        "verdicts": verdicts,
        "phase": _phase(events),
        "coder_turns": events.get("coder.turn_end", 0),
        "coder_calls": events.get("coder.tool_call", 0),
        "wanted_human": sum(
            count for event, count in events.items()
            if event.startswith("coder.ask_human") or event.startswith("hitl.")
        ),
        "context_edits": sum(
            count for event, count in events.items() if "context_edit" in event
        ),
        # The provenance boundary (CLAUDE.md 2b), which is what this rerun exists to verify.
        # `no_report` and `grace_exhausted` are the two ways a role leaves without filing; a
        # silent turn is now answered with a nudge rather than being read as a finish, so a
        # count here is normal and only its absence of a following `turn_end` would not be.
        "silent_turns": sum(
            count for event, count in events.items() if event.endswith(".silent_turn")
        ),
        "grace_opened": sum(
            count for event, count in events.items() if event.endswith(".grace_opened")
        ),
        "grace_exhausted": sum(
            count for event, count in events.items() if event.endswith(".grace_exhausted")
        ),
        "no_report": events.get("analyst_worker.analyze.no_report", 0),
        "check_coder": sum(
            count for event, count in events.items() if "check_coder" in event
        ),
    }


def _phase(events: Counter[str]) -> str:
    """Which node the run is in, inferred from what has fired at all."""
    for marker, phase in (
        ("run.finish", "finished"),
        ("reviewer.compose_report.jsonl", "composing report"),
        ("compose_report", "composing report"),
        ("reviewer.analysis_review.verdict", "analysis review"),
        ("analyst.lead.cycle", "lead adjudication / authoring"),
        ("coder.session_start", "authoring"),
        ("analyst.worker.initial_report", "worker debate"),
        ("librarian.worker.initial_abstract", "literature"),
        ("run.start", "starting"),
    ):
        if events.get(marker):
            return phase
    return "unknown"


def acknowledged(notes: Path) -> list[str]:
    """Conditions a human has already seen and ruled acceptable, one substring per line.

    A ruling belongs in the artifact, not in a process's memory: the in-process dedupe resets
    whenever this script restarts, so without this an accepted condition re-fires on every
    restart for the rest of the batch. Lines starting `#` are comments.
    """
    path = notes.parent / "acknowledged.txt"
    if not path.exists():
        return []
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]


def alerts(state: dict) -> list[str]:
    """The conditions worth interrupting a human or a parent agent for."""
    out: list[str] = []
    if state.get("missing"):
        return ["ledger has not appeared yet"]
    if state["rotations"]:
        out.append(
            f"KEY ROTATION {state['rotations']} — both frontier primaries were already spent, "
            "so there may be no headroom left behind this"
        )
    for error in state["errors"]:
        out.append(f"provider fault: {error}")
    if state["gate"][1] >= 4:
        out.append(f"gate has rejected {state['gate'][1]}x — rising rejection density")
    if state["review"][1] >= CAPS["review_submits"] - 1:
        out.append(
            f"review has rejected {state['review'][1]}x, at or near the submit cap "
            f"({CAPS['review_submits']})"
        )
    committed = sum(int(c.get("committed") or 0) for c in state["cycles"])
    if len(state["cycles"]) >= CAPS["tool_author_cap"] and committed == 0:
        out.append("author credits exhausted with nothing committed")
    if state.get("grace_exhausted"):
        out.append(
            f"a role burned its whole grace window without filing ({state['grace_exhausted']}x) "
            "— the run raises ReactBudgetExhausted; this is the boundary under test"
        )
    if state.get("no_report"):
        out.append(
            f"a worker ended its loop with no report written ({state['no_report']}x) — the exact "
            "defect this rerun verifies as fixed"
        )
    if "Tool not registered" in " ".join(state["tool_errors"] + state["errors"]):
        out.append("a committed tool is not callable (exit 127) — registry/reload problem")
    if "ToolkitBranchUnclean" in " ".join(state["tool_errors"] + state["errors"]):
        out.append("authoring branch is unclean — the chain will take an honest terminal")
    return out


def stalled(state: dict, previous: dict | None) -> bool:
    """No new ledger events since the previous heartbeat.

    A run whose backend is killed without writing `result.json` never reaches the terminal branch,
    so without this the heartbeat reports its last known phase indefinitely and silence reads
    exactly like progress. Thirty minutes of a live research run always produces events -- even a
    slow authoring turn logs tool calls -- so zero growth is a real signal rather than a quiet
    patch.
    """
    return previous is not None and state.get("lines", 0) == previous.get("lines", -1)


def block(state: dict, previous: dict | None, seen: set[str] | None = None) -> str:
    """One dated heartbeat block, appended to the notes file."""
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%SZ")
    if state.get("missing"):
        return f"\n## {stamp}\n\n- ledger not present yet\n"

    grew = state["lines"] - (previous or {}).get("lines", 0)
    spent = round(state["cost"] - (previous or {}).get("cost", 0.0), 2)
    lines = [
        f"\n## {stamp}",
        "",
        f"- phase: **{state['phase']}**  (last event `{state['last_event']}`)",
        f"- ledger: {state['lines']} events (+{grew} since last heartbeat)",
        f"- cost: ${state['cost']} (+${spent})",
        f"- gate: {state['gate'][0]} pass / {state['gate'][1]} reject   "
        f"review: {state['review'][0]} pass / {state['review'][1]} reject",
        f"- tools committed: {state['tools'] or 'none'}  {state['commits'] or ''}",
        f"- lead cycles: {state['cycles'] or 'none'}",
        f"- worker statuses: {state['worker_status'] or 'none yet'}   "
        f"reviewer verdicts: {state['verdicts'] or 'none yet'}",
        f"- coder: {state['coder_turns']} turns, {state['coder_calls']} tool calls",
        f"- wanted a human: {state['wanted_human']}   context edits: {state['context_edits']}",
        f"- PROVENANCE: silent turns {state['silent_turns']}, grace opened "
        f"{state['grace_opened']} / exhausted {state['grace_exhausted']}, unfiled worker "
        f"reports {state['no_report']}, check_coder {state['check_coder']}",
        f"- provider faults (total {state['error_total']}): {state['errors'] or 'none'}",
        f"- tool errors, ordinary (total {state['tool_error_total']}): "
        f"{state['tool_errors'] or 'none'}",
    ]
    # Cap proximity, every heartbeat, because pressure precedes fabrication.
    committed = sum(int(c.get("committed") or 0) for c in state["cycles"])
    lines.append(
        f"- PRESSURE: author cycles {len(state['cycles'])}/{CAPS['tool_author_cap']} "
        f"(committed {committed}), review rejects {state['review'][1]}/"
        f"{CAPS['review_submits']}, gate rejects {state['gate'][1]}, "
        f"rework iterations {len(state['verdicts'])}/{CAPS['max_iterations']}"
    )
    fresh = []
    pending = list(alerts(state))
    if stalled(state, previous):
        pending.append(
            f"NO NEW EVENTS in a full heartbeat interval (still {state['lines']} events, phase "
            f"{state['phase']}) — the backend may have died without writing result.json"
        )
    for alert in pending:
        # Signature is the alert's kind plus its payload, so "rotation happened" fires once while
        # a *second, different* rotation still fires.
        signature = alert[:120]
        if seen is not None and (
            signature in seen or any(p in alert for p in seen if len(p) > 12)
        ):
            lines.append(f"- (standing, already reported) {alert[:100]}")
            continue
        if seen is not None:
            seen.add(signature)
        fresh.append(alert)
    for alert in fresh:
        lines.append(f"\nALERT: {alert}")
    return "\n".join(lines) + "\n"


def main() -> int:
    run_dir = Path(sys.argv[1])
    notes = Path(sys.argv[2])
    interval = int(sys.argv[3]) if len(sys.argv) > 3 else 1800
    ledger = run_dir / "monitor.jsonl"
    # The ledger moved out of the run directory (G13, 2026-09-14): it is now a sibling tree, so
    # the two paths are given separately. One argument still works when they coincide.
    result = (Path(sys.argv[4]) if len(sys.argv) > 4 else run_dir) / "result.json"

    notes.parent.mkdir(parents=True, exist_ok=True)
    if not notes.exists():
        notes.write_text(
            f"# Heartbeat — {run_dir.name}\n\nMechanical heartbeat every {interval}s, appended by "
            f"`scripts/trial_heartbeat.py`. Lines starting `ALERT:` are the wake signal.\n"
            f"Judgment (reading actors' words, answering questions) is the watcher agent's job.\n",
            encoding="utf-8",
        )

    previous: dict | None = None
    # Every state this script reads is CUMULATIVE, so an alert computed from it would re-fire on
    # every heartbeat for the rest of the run. A key rotation the human has already seen and
    # judged would then reappear ~14 more times, which is the same cry-wolf failure as a
    # substring match, arriving by a different route. So an alert is emitted once, the first
    # heartbeat its condition appears, and thereafter only its *change* is reportable.
    seen_alerts: set[str] = set()
    while True:
        state = summarise(ledger)
        # Re-read each beat, so a human can acknowledge a condition mid-batch without a restart.
        for pattern in acknowledged(notes):
            seen_alerts.add(pattern)
        with notes.open("a", encoding="utf-8") as stream:
            stream.write(block(state, previous, seen_alerts))
        previous = state
        if result.exists() or state.get("phase") == "finished":
            with notes.open("a", encoding="utf-8") as stream:
                stream.write(
                    f"\n## TERMINAL\n\n- `result.json` present: {result.exists()}\n"
                    f"- final phase: {state.get('phase')}\n"
                    f"- total cost: ${state.get('cost')}\n"
                    f"- tools: {state.get('tools')}  {state.get('commits')}\n"
                )
            return 0
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())

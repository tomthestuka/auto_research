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

    python3 scripts/trial_heartbeat.py <ledger_dir> <notes_file> [interval_s]

``<ledger_dir>`` is the run's record folder (``<runtime>/ledgers/<run_id>``): its ledger ``monitor.jsonl`` and its
lock ``run.lock`` lie there. Whether the backend lives is the lock's answer (``run_lock.held_at``, the kernel's),
never the ledger's activity: a gate's pytest writes nothing for minutes on a healthy run (user ruling 2026-12-17).
"""

from __future__ import annotations

import json
import re
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

#: The caps a run's pressure is read against: each `config/orchestration.yaml` key with the value used
#: when the configuration names none. Proximity to a cap is the signal that precedes fabrication, so it
#: is computed rather than eyeballed.
CAP_DEFAULTS = {"tool_author_cap": 12, "tool_author_submit_cap": 5, "max_briefs": 3}


def caps() -> dict[str, int]:
    """The caps of the configuration this process reads (``AUTO_RESEARCH_CONFIG_DIR`` or the repository's),
    each falling back to :data:`CAP_DEFAULTS`."""
    try:
        from auto_research.config_paths import load_orchestration_config

        config = load_orchestration_config()
    except Exception:  # noqa: BLE001 — a heartbeat outside the package's environment reads the defaults
        config = {}
    return {key: int(default if config.get(key) is None else config[key]) for key, default in CAP_DEFAULTS.items()}


CAPS = caps()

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
    latest: dict[str, int] = {}
    cost = 0.0
    tools: list[str] = []
    commits: list[str] = []
    gate_pass = gate_fail = review_pass = review_fail = 0
    rotations: list[str] = []
    tool_errors: list[str] = []
    provider_errors: list[str] = []
    links = 0
    child_reports: Counter[str] = Counter()
    briefs: dict[str, int] = {}
    unfiled_turns = 0
    last_event = ""
    last_at = ""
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
            latest[event] = lines  # where each event last fired (the phase reads it)
            last_event = event or last_event
            last_at = str(row.get("created_at") or last_at)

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
            elif event == "pipeline.link.open":
                links += 1  # one author credit each (the toolkit's pool, `tool_author_cap`)
            elif event == "spawn.task" and data.get("instance"):
                # Each brief a parent hands a child, numbered per child (`max_briefs` per child).
                briefs[str(data["instance"])] = max(briefs.get(str(data["instance"]), 0), int(data.get("n") or 0))
            elif event == "spawn.report":
                child_reports["filed" if data.get("filed") else "unfiled"] += 1
            elif event == "unit.turn.end" and data.get("outcome") != "filed":
                unfiled_turns += 1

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
        "last_at": last_at,
        "tools": tools,
        "commits": commits,
        "gate": (gate_pass, gate_fail),
        "review": (review_pass, review_fail),
        "rotations": rotations,
        "errors": provider_errors[-4:],
        "error_total": len(provider_errors),
        "tool_errors": tool_errors[-3:],
        "tool_error_total": len(tool_errors),
        "links": links,
        "child_reports": dict(child_reports),
        "briefs": briefs,
        "root_turns": events.get("route.turn", 0),
        "spawned": events.get("unit.spawn", 0),
        "phase": _phase(latest),
        "coder_turns": events.get("coder.turn_end", 0),
        "coder_calls": events.get("coder.tool_use", 0),
        "wanted_human": sum(
            count for event, count in events.items()
            if event.startswith("coder.ask_human") or event.startswith("hitl.")
        ),
        "context_edits": sum(
            count for event, count in events.items() if "context_edit" in event
        ),
        # The provenance boundary (CLAUDE.md 2b). `unfiled_turns` (a unit's turn that ended
        # without an accepted `turn_end`) and `grace_exhausted` are how a unit leaves without filing; a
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
        "unfiled_turns": unfiled_turns,
        "check_coder": sum(
            count for event, count in events.items() if "check_coder" in event
        ),
    }


#: The phase each marker event opens; a run that finished stays finished.
_PHASES = {
    "route.end": "route ended (report to the human)",
    "commit": "a tool committed",
    "coder.session_start": "authoring",
    "spawn.report": "children reporting",
    "spawn.task": "a child briefed",
    "unit.spawn": "team working",
    "route.turn": "the root's turn",
    "run.start": "starting",
}


def _phase(latest: dict[str, int]) -> str:
    """What the run is doing: the phase of the marker event that fired last (``latest``: each event's
    last line number), ``finished`` once ``run.finish`` fired."""
    if "run.finish" in latest:
        return "finished"
    fired = [(latest[marker], phase) for marker, phase in _PHASES.items() if marker in latest]
    return max(fired)[1] if fired else "unknown"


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
    if state["review"][1] >= CAPS["tool_author_submit_cap"] - 1:
        out.append(
            f"review has rejected {state['review'][1]}x, at or near the submit cap "
            f"({CAPS['tool_author_submit_cap']})"
        )
    if state["links"] >= CAPS["tool_author_cap"] and not state["tools"]:
        out.append("author credits exhausted with nothing committed")
    if state.get("grace_exhausted"):
        out.append(
            f"a role burned its whole grace window without filing ({state['grace_exhausted']}x) "
            "— the run raises ReactBudgetExhausted; this is the boundary under test"
        )
    if state.get("unfiled_turns"):
        out.append(
            f"a unit's turn ended without a filed report ({state['unfiled_turns']}x): read its "
            "`unit.turn.end` line for the cause"
        )
    if "Tool not registered" in " ".join(state["tool_errors"] + state["errors"]):
        out.append("a committed tool is not callable (exit 127) — registry/reload problem")
    if "ToolkitBranchUnclean" in " ".join(state["tool_errors"] + state["errors"]):
        out.append("authoring branch is unclean — the chain will take an honest terminal")
    return out


def died(state: dict, held: bool) -> bool:
    """The backend died: the run's lock is free (``held``, read before the ledger) and the ledger's last
    event is not ``run.end``. A quiet ledger with the lock held is a living run (a gate's pytest writes
    nothing for minutes), so silence alone is never this alert."""
    return not held and state.get("last_event") != "run.end"


def quiet_for(state: dict) -> str:
    """How long ago the ledger's last event was written (its ``created_at``), as ``1h02m`` or ``7m12s``."""
    try:
        seconds = int((datetime.now(UTC) - datetime.fromisoformat(state["last_at"])).total_seconds())
    except (KeyError, TypeError, ValueError):
        return "unknown"
    hours, rest = divmod(max(seconds, 0), 3600)
    return f"{hours}h{rest // 60:02d}m" if hours else f"{rest // 60}m{rest % 60:02d}s"


def block(state: dict, previous: dict | None, held: bool, seen: set[str] | None = None) -> str:
    """One dated heartbeat block, appended to the notes file; ``held``: whether the run's lock is held."""
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%SZ")
    if state.get("missing"):
        return f"\n## {stamp}\n\n- ledger not present yet\n"

    liveness = "alive (holds the run's lock)" if held else "not running (the run's lock is free)"
    grew = state["lines"] - (previous or {}).get("lines", 0)
    spent = round(state["cost"] - (previous or {}).get("cost", 0.0), 2)
    lines = [
        f"\n## {stamp}",
        "",
        f"- phase: **{state['phase']}**  (last event `{state['last_event']}`)",
        f"- backend: {liveness}, last event {quiet_for(state)} ago",
        f"- ledger: {state['lines']} events (+{grew} since last heartbeat)",
        f"- cost: ${state['cost']} (+${spent})",
        f"- gate: {state['gate'][0]} pass / {state['gate'][1]} reject   "
        f"review: {state['review'][0]} pass / {state['review'][1]} reject",
        f"- tools committed: {state['tools'] or 'none'}  {state['commits'] or ''}",
        f"- units spawned: {state['spawned']}   the root's turns: {state['root_turns']}",
        f"- child reports: {state['child_reports'] or 'none yet'}   briefs per child: "
        f"{state['briefs'] or 'none yet'}",
        f"- coder: {state['coder_turns']} turns, {state['coder_calls']} tool calls",
        f"- wanted a human: {state['wanted_human']}   context edits: {state['context_edits']}",
        f"- PROVENANCE: silent turns {state['silent_turns']}, grace opened "
        f"{state['grace_opened']} / exhausted {state['grace_exhausted']}, unfiled turns "
        f"{state['unfiled_turns']}, check_coder {state['check_coder']}",
        f"- provider faults (total {state['error_total']}): {state['errors'] or 'none'}",
        f"- tool errors, ordinary (total {state['tool_error_total']}): "
        f"{state['tool_errors'] or 'none'}",
    ]
    # Cap proximity, every heartbeat, because pressure precedes fabrication.
    most = max(state["briefs"].values(), default=0)
    lines.append(
        f"- PRESSURE: author links {state['links']}/{CAPS['tool_author_cap']} "
        f"(committed {len(state['tools'])}), review rejects {state['review'][1]}/"
        f"{CAPS['tool_author_submit_cap']}, gate rejects {state['gate'][1]}, "
        f"most briefs to one child {most}/{CAPS['max_briefs']}"
    )
    fresh = []
    pending = list(alerts(state))
    if died(state, held):
        # The line count leads the text, inside the signature: a resumed run that dies again has written
        # lines since, so its death is a new alert, never "already reported".
        pending.append(
            f"BACKEND DIED at ledger line {state['lines']}: the run's lock is free and its ledger ends "
            f"without run.end (last event `{state['last_event']}`, phase {state['phase']})"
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
    if len(sys.argv) not in (3, 4):
        raise SystemExit("usage: trial_heartbeat.py <ledger_dir> <notes_file> [interval_s]")
    ledger_dir = Path(sys.argv[1])
    notes = Path(sys.argv[2])
    interval = int(sys.argv[3]) if len(sys.argv) > 3 else 1800
    ledger = ledger_dir / "monitor.jsonl"
    # The run's lock (step 6b row L) lies beside its ledger. The run has ended once its ledger's last
    # line is `run.end` and no process holds the lock; it died when the lock is free without that line.
    from auto_research.run_lock import LOCK, held_at

    lock = ledger_dir / LOCK

    notes.parent.mkdir(parents=True, exist_ok=True)
    if not notes.exists():
        notes.write_text(
            f"# Heartbeat — {ledger_dir.name}\n\nMechanical heartbeat every {interval}s, appended by "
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
        # The lock first (as `run_access.run_summary` reads it): a run that writes run.end and exits
        # between the two reads then reads as ended, never as died.
        held = held_at(lock)
        state = summarise(ledger)
        # Re-read each beat, so a human can acknowledge a condition mid-batch without a restart.
        for pattern in acknowledged(notes):
            seen_alerts.add(pattern)
        with notes.open("a", encoding="utf-8") as stream:
            stream.write(block(state, previous, held, seen_alerts))
        previous = state
        ended = state.get("last_event") == "run.end" and not held
        if ended or state.get("phase") == "finished":
            with notes.open("a", encoding="utf-8") as stream:
                stream.write(
                    f"\n## TERMINAL\n\n- the ledger's `run.end` written, the run's lock free: {ended}\n"
                    f"- final phase: {state.get('phase')}\n"
                    f"- total cost: ${state.get('cost')}\n"
                    f"- tools: {state.get('tools')}  {state.get('commits')}\n"
                )
            return 0
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())

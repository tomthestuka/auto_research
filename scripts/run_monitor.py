#!/usr/bin/env python3
"""Live-run monitor for auto_research (a development tool, not part of the runtime).

Watches the monitor JSONL a live run writes and emits ONE line per significant
event (level <= LEVEL_MAX, plus any `human.query` as belt-and-suspenders) and a
heartbeat every HEARTBEAT seconds so silence never looks like progress. Stops on
`run.finish` / `run.error`.

Event levels in the JSONL: 1 = most important … 10 = chattiest. `<=4` is the
~16 significant events per run (run.start/finish/error, node starts, verdicts,
gate.result, review.result, commit, human.query).

Intended to be driven by the harness `Monitor` tool (persistent), e.g.:
    Monitor(command="python3 scripts/run_monitor.py", persistent=True,
            timeout_ms=3600000)

Usage: run_monitor.py [logdir] [level_max] [heartbeat_s] [--attach-newest] [--from-end]
  logdir           default: logs/dev  (searched recursively for *_monitor.jsonl)
  level_max        default: 4
  heartbeat_s      default: 1800 (30 min)
  --attach-newest  attach to the newest EXISTING log instead of waiting for a
                   brand-new one (default waits for a new run to start).
  --from-end       skip the existing history and report only what happens from
                   now on. Required when attaching to a RESUMED run: the ledger
                   is append-only, so a resumed run's file already holds every
                   event of the previous leg, and replaying those would both
                   bury the live ones and trip the harness's event-rate limiter.
"""
import os, sys, glob, json, time

args = [a for a in sys.argv[1:] if not a.startswith("--")]
flags = {a for a in sys.argv[1:] if a.startswith("--")}
BASE = os.path.abspath(args[0]) if len(args) > 0 else os.path.abspath("logs/dev")
LEVEL_MAX = int(args[1]) if len(args) > 1 else 4
HEARTBEAT = int(args[2]) if len(args) > 2 else 1800
ATTACH_NEWEST = "--attach-newest" in flags
FROM_END = "--from-end" in flags
# Match logs/dev's named files (`<name>_<ts>_monitor.jsonl`) AND a detached run's
# `<run_id>/monitor.jsonl` (run_research_nohup writes the live ledger there, under runtime_dir).
PATTERNS = [
    os.path.join(BASE, "**", "*_monitor.jsonl"),
    os.path.join(BASE, "**", "monitor.jsonl"),
]


def all_logs():
    out = set()
    for p in PATTERNS:
        out |= set(glob.glob(p, recursive=True))
    return out


if ATTACH_NEWEST:
    logs = all_logs()
    target = max(logs, key=os.path.getmtime) if logs else None
    if target is None:
        print(f"[monitor] no *_monitor.jsonl under {BASE}", flush=True)
        sys.exit(1)
    print(f"[monitor] attached to newest existing: {os.path.relpath(target, BASE)}", flush=True)
else:
    baseline = all_logs()
    print(f"[monitor] armed at {time.strftime('%H:%M:%S')}; {len(baseline)} existing logs; "
          f"waiting for the NEW run log under {BASE}", flush=True)
    target = None
    while target is None:
        new = all_logs() - baseline
        if new:
            target = max(new, key=os.path.getmtime)
        else:
            time.sleep(5)
    print(f"[monitor] attached to {os.path.relpath(target, BASE)}", flush=True)

last_hb = time.time()
last_seq, last_event = 0, ""
last_cost = None  # accumulated run spend, stamped on every event since 2026-07-29
with open(target) as f:
    if FROM_END:
        # Carry the prior leg's spend forward before skipping it: the run-scoped meter seeds
        # from this same ledger on resume, so its first live event continues the old total
        # rather than restarting at zero — and a heartbeat before that first event should
        # already say the real number.
        for line in f:
            try:
                prev = json.loads(line)
            except Exception:
                continue
            c = prev.get("cost_usd_total")
            if isinstance(c, (int, float)):
                last_cost = c
            last_seq = prev.get("sequence", last_seq)
            last_event = prev.get("event", last_event)
        spend = f" spend=${last_cost:,.2f}" if last_cost is not None else ""
        print(f"[monitor] skipped existing history; last seq={last_seq} "
              f"event={last_event}{spend} — reporting from here", flush=True)
    while True:
        line = f.readline()
        if line:
            try:
                e = json.loads(line)
            except Exception:
                continue
            lv = e.get("level")
            last_seq = e.get("sequence", last_seq)
            last_event = ev = e.get("event", last_event)
            d = e.get("data") or {}
            tool = d.get("tool") or ""
            # HITL raises: a lead plan_and_debate/ask_human is logged as an L7 *.tool_call
            # (tool=<hitl>), NOT an L2 human.query — catch those explicitly. Do NOT flag
            # `clarify_for_author.*` (lead→coder, internal — its read_file/list_dir loop spams);
            # coder.ask_lead is already L4 so it surfaces via the level threshold.
            hitl = ("human.query" in ev.lower()
                    or tool in ("plan_and_debate", "ask_human"))
            cost = e.get("cost_usd_total")
            if isinstance(cost, (int, float)):
                last_cost = cost
            if (lv is not None and lv <= LEVEL_MAX) or hitl:
                team = e.get("team", "")
                actor = e.get("actor") or "-"
                summ = (e.get("summary") or "").replace("\n", " ")[:160]
                extra = ""
                if hitl:
                    msg = d.get("args") or d.get("message") or ""
                    if isinstance(msg, (dict, list)):
                        msg = json.dumps(msg)
                    extra = "  <<HITL " + tool + ">> " + str(msg).replace("\n", " ")[:240]
                spend = f" ${last_cost:,.2f}" if last_cost is not None else ""
                print(f"[L{lv} seq{e.get('sequence')}{spend}] {ev} | {team}/{actor} | {summ}{extra}",
                      flush=True)
                # run.summary (L1) carries the whole derived digest — print it in full, then stop.
                if ev == "run.summary":
                    for k, v in sorted((e.get("data") or {}).items()):
                        print(f"    {k}: {v}", flush=True)
                if ev in ("run.finish", "run.error"):
                    print(f"[monitor] TERMINAL {ev} — stopping watch", flush=True)
                    break
        else:
            time.sleep(2)
        now = time.time()
        if now - last_hb >= HEARTBEAT:
            spend = f" spend=${last_cost:,.2f}" if last_cost is not None else ""
            print(f"[heartbeat {time.strftime('%H:%M:%S')}] alive; "
                  f"last seq={last_seq} event={last_event}{spend}", flush=True)
            last_hb = now

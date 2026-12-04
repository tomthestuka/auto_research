"""Memory per unit (module unit_repl, row M0): PSS of each process a unit starts, and a 20-unit projection.

    python scripts/measure_unit_memory.py --units N [--floor-gib 3] [--sdk claude,codex] [--out DIR]

N ``analyst`` seats (the template, ``reach.stores`` edited to ``{}``: no keys, no store) are seeded and
wired through production (``graph.runtime.wire_seat_files``, ``units.wiring.wire_unit``) on a throwaway
run under a copy of ``config/``; the configured runtime dir is used for its built environments (a fresh
one would need every environment built), and the run's folder, ledger and toolkit views are removed at
the end. Each unit's processes start as its first turn starts them (``Unit._start_processes``: shell
server, default REPL), its opener at a first read; then one ``ar-xspec`` pool REPL (unit 0's sandbox,
routed by ``PersistentSandbox.call_tool``, importing ``xspec_utils.skills``), one claude-agent-sdk CLI
(unit 0) and one openai-codex app-server (the last unit, its seat on an OpenAI member), each through its
adapter's ``start()``. No model request is sent; this checkout holds no ``.env``, so no key reaches them.

Signal: psutil ``memory_full_info()`` (pss, uss, rss) of every process of each jailed tree, grouped by
kind. Before each start, available memory under ``--floor-gib`` stops the starts. Teardown follows the
run's (agents, REPLs, shells and openers, views); a process left alive is reported, then terminated.
Writes ``measure.jsonl`` and ``summary.md`` under ``--out`` (default ``logs/dev/unit-memory/<stamp>``).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import psutil

REPO = Path(__file__).resolve().parents[1]
MIB = 1024 * 1024
KINDS = ("shell", "repl", "opener", "xspec_repl", "claude_cli", "codex_app_server", "orchestrator")
TARGET = 20


def tree(pid: int) -> list[psutil.Process]:
    try:
        root = psutil.Process(pid)
        return [root, *root.children(recursive=True)]
    except psutil.NoSuchProcess:
        return []


def mem(proc: psutil.Process) -> dict:
    try:
        info = proc.memory_full_info()
        return {"pss": info.pss, "uss": info.uss, "rss": info.rss, "name": proc.name()}
    except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
        return {"pss": None, "uss": None, "rss": None, "name": type(exc).__name__}


class Probe:
    """Attributes each new child tree of this process to the (kind, unit) whose start made it."""

    def __init__(self, floor: int) -> None:
        self.floor, self.roots, self.stopped = floor, {}, None
        self.seen = {p.pid for p in psutil.Process().children()}

    def room(self, step: str) -> bool:
        free = psutil.virtual_memory().available
        if free < self.floor and self.stopped is None:
            self.stopped = f"stopped at floor before {step}: {free / 2**30:.2f} GiB available"
        return self.stopped is None

    def take(self, unit: str, default: str, named: dict[int, str] | None = None) -> None:
        new = [p.pid for p in psutil.Process().children() if p.pid not in self.seen]
        self.seen.update(new)
        for pid in new:
            self.roots[pid] = ((named or {}).get(pid, default), unit)


async def main(args: argparse.Namespace) -> int:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = Path(args.out or REPO / "logs/dev/unit-memory" / stamp)
    out.mkdir(parents=True, exist_ok=True)
    sdks = [s for s in args.sdk.split(",") if s]
    if "codex" in sdks and args.units < 2:
        raise SystemExit("--sdk codex needs --units >= 2 (the codex seat is the last unit, on an OpenAI member)")
    config = Path(tempfile.mkdtemp(prefix="m0-config-")) / "config"
    shutil.copytree(REPO / "config", config)
    os.environ["AUTO_RESEARCH_CONFIG_DIR"] = str(config)

    from auto_research.agents.roles import UNIT_CLASSES
    from auto_research.graph.runtime import _seat_unit, wire_seat_files
    from auto_research.monitor import RunMonitor
    from auto_research.sandbox.toolkit_view import release_views
    from auto_research.sandbox.workspace import ledger_dir, run_dir
    from auto_research.schemas.topology import SeatSpec, Topology
    from auto_research.units.runtime import SessionDoor, SessionSpec, runtime_factory
    from auto_research.units.wiring import RunContext, wire_unit

    run_id = f"m0mem-{stamp}"
    probe = Probe(int(args.floor_gib * 2**30))
    pss = lambda: mem(psutil.Process())["pss"]  # noqa: E731
    orch = {"idle": pss()}  # this process's PSS at named points (one-time imports vs per-unit growth)
    monitor = RunMonitor(run_id=run_id, jsonl_path=ledger_dir(run_id) / "monitor.jsonl")
    import yaml

    reach = {**yaml.safe_load((config / "units/analyst.yaml").read_text())["reach"], "stores": {}}
    names = [f"m0_u{i}" for i in range(args.units)]
    seats = tuple(SeatSpec(name=n, definition="analyst", parent=None if i == 0 else names[0],
                           edits={"reach": reach, **({"model": "analyst/gpt_5_6"} if "codex" in sdks
                                                     and i == args.units - 1 else {})})
                  for i, n in enumerate(names))
    units = {n: _seat_unit(n, UNIT_CLASSES["analyst"], storage=None, monitor=monitor, human_handler=None)
             for n in names}
    run = RunContext(run_id=run_id, monitor=monitor)
    runtimes: list = []
    notes: list[str] = []
    try:
        await wire_seat_files(run_id, Topology(name="m0", seats=seats), units, monitor=monitor)
        for name, unit in units.items():  # wired and started one by one: per-unit growth of this process
            if not probe.room(f"{name} processes"):
                break
            await wire_unit(unit, name, run)
            probe.take("-", "wiring")  # launch probes (shell listing) exit; anything left is named here
            await unit._start_processes(None)  # production's first-turn start: shell, then REPL
            probe.take(name, "shell", {unit.sandbox._proc.pid: "repl"})
            await asyncio.to_thread(unit.opener.list, unit.report_dir)  # the opener starts at a first read
            probe.take(name, "opener")
            orch.setdefault("first", pss())
            orch["all"], orch["units"] = pss(), orch.get("units", 0) + 1
        first, last = units[names[0]], units[names[-1]]
        if probe.room("xspec pool REPL"):  # after a floor stop, nothing more starts
            xspec = next(e for e in first.sandbox.environments() if e.name == "ar-xspec")
            result = await first.sandbox.call_tool("importlib", "import_module", {"name": "xspec_utils.skills"},
                                                   environment=xspec)
            notes.append(f"xspec pool call exit {result.get('exit_code')}: {str(result.get('stderr'))[:200]}")
            probe.take(names[0], "xspec_repl")
        for sdk, unit, package, kind in (("claude", first, "claude-agent-sdk", "claude_cli"),
                                         ("codex", last, "openai-codex", "codex_app_server")):
            if sdk in sdks and probe.room(kind):
                before = pss()
                runtime = runtime_factory(package)(unit)
                runtimes.append(runtime)

                async def stop(*_):
                    return None
                await runtime.start(SessionSpec(unit=unit, system=unit.prompt, history=(), door=SessionDoor(),
                                                on_stop=stop))
                probe.take(unit.agent_key, kind)
                orch[kind] = pss() - before
        await asyncio.sleep(3)  # settle
        rows = [{"kind": "orchestrator", "unit": "-", "pid": os.getpid(), "root": os.getpid(),
                 **mem(psutil.Process())}]
        for root, (kind, unit) in probe.roots.items():
            rows += [{"kind": kind, "unit": unit, "pid": p.pid, "root": root, **mem(p)} for p in tree(root)]
    finally:
        for runtime in reversed(runtimes):  # leaf first: the agents, then REPLs, shells and openers
            try:
                await runtime.close()
            except Exception as exc:  # noqa: BLE001 — the rest still closes
                notes.append(f"runtime close: {exc!r}")
        for sandbox in reversed(run.sandboxes):
            await sandbox.shutdown()
        await run.processes.shutdown()
        release_views(run_id)
        await asyncio.sleep(2)
        left = [p for p in psutil.Process().children(recursive=True) if p.is_running()]
        if left:
            notes.append("left alive after close (terminated): " + ", ".join(f"{p.pid} {p.name()}" for p in left))
            for p in left:
                p.terminate()
        for folder in (run_dir(run_id), ledger_dir(run_id), config.parent):
            shutil.rmtree(folder, ignore_errors=True)
    report(out, rows, orch, probe.stopped, notes)
    return 0


def report(out: Path, rows: list[dict], orch: dict, stopped: str | None, notes: list[str]) -> None:
    n = orch.get("units", 0)
    with (out / "measure.jsonl").open("w") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")
    trees: dict[tuple, dict] = {}
    for r in rows:
        t = trees.setdefault((r["kind"], r["unit"], r["root"]), {"pss": 0, "uss": 0, "rss": 0, "procs": 0})
        t["procs"] += 1
        for k in ("pss", "uss", "rss"):
            t[k] += r[k] or 0
    per_kind = {k: [t for (kind, _, _), t in trees.items() if kind == k] for k in KINDS}
    mean = {k: sum(t["pss"] for t in v) / len(v) if v else 0.0 for k, v in per_kind.items()}
    umean = {k: sum(t["uss"] for t in v) / len(v) if v else 0.0 for k, v in per_kind.items()}
    total = psutil.virtual_memory().total
    lines = [f"# Memory per unit (M0), {n} analyst units", "",
             f"Total RAM {total / 2**30:.1f} GiB; budget 60% = {0.6 * total / 2**30:.1f} GiB. "
             + (stopped or "All starts ran (no floor stop)."), "",
             "| kind | trees | procs/tree | PSS mean MiB | PSS max MiB | USS mean MiB | RSS mean MiB |", "|---|---|---|---|---|---|---|"]
    for k in KINDS:
        v = per_kind[k]
        if v:
            lines.append(f"| {k} | {len(v)} | {v[0]['procs']} | {mean[k] / MIB:.1f} | {max(t['pss'] for t in v) / MIB:.1f}"
                         f" | {umean[k] / MIB:.1f} | {sum(t['rss'] for t in v) / len(v) / MIB:.1f} |")
    if not n:
        (out / "summary.md").write_text("\n".join([*lines, "", "No unit started.", *notes, ""]))
        return
    inc = max(orch["all"] - orch["first"], 0) / (n - 1) if n > 1 else 0.0
    sdk_added = ", ".join(f"{k} {orch[k] / MIB:.0f} MiB" for k in ("claude_cli", "codex_app_server") if k in orch)
    lines += ["", f"Orchestrator PSS: {orch['idle'] / MIB:.0f} MiB before wiring; {orch['first'] / MIB:.0f} MiB "
              f"with the first unit wired and started; {orch['all'] / MIB:.0f} MiB with all {n} "
              f"({inc / MIB:.1f} MiB per further unit); an SDK's start (its imports and one session) added "
              f"{sdk_added or 'nothing (none started)'}.", "", "| unit | trees | PSS total MiB |", "|---|---|---|"]
    for unit in sorted({u for (_, u, _) in trees if u != "-"}):
        mine = [t for (_, u, _), t in trees.items() if u == unit]
        lines.append(f"| {unit} | {len(mine)} | {sum(t['pss'] for t in mine) / MIB:.1f} |")
    loop, uloop = (sum(m[k] for k in ("shell", "repl", "opener")) for m in (mean, umean))
    base = orch["first"] + (TARGET - 1) * inc  # the orchestrator at 20 units, one-time imports once
    lines += ["", f"## {TARGET}-unit projection (mean PSS per kind; USS-based in brackets, a lower bound)", "",
              "| runtime | xspec pool per unit | GiB | % of RAM | within 60% |", "|---|---|---|---|---|"]
    for label, extra in (("our loop", "-"), ("claude-agent-sdk", "claude_cli"), ("openai-codex", "codex_app_server")):
        if extra != "-" and not per_kind[extra]:
            continue
        for pool in (False, True):
            kinds = [*([extra] if extra != "-" else []), *(["xspec_repl"] if pool else [])]
            sdk = orch.get(extra, 0)
            gib = (base + sdk + TARGET * (loop + sum(mean[k] for k in kinds))) / 2**30
            ugib = (base + sdk + TARGET * (uloop + sum(umean[k] for k in kinds))) / 2**30
            lines.append(f"| {label} | {'yes' if pool else 'no'} | {gib:.2f} [{ugib:.2f}] | {100 * gib * 2**30 / total:.0f}% "
                         f"| {'yes' if gib * 2**30 <= 0.6 * total else 'NO'} |")
    notes += [f"unattributed tree {r}: {k}" for (k, _, r) in trees if k not in KINDS]
    lines += ["", "Notes:", *[f"- {x}" for x in notes or ["none"]], ""]
    (out / "summary.md").write_text("\n".join(lines))
    print("\n".join(lines))
    print(f"written: {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--units", type=int, required=True)
    parser.add_argument("--floor-gib", type=float, default=3.0)
    parser.add_argument("--sdk", default="claude,codex", help="comma list of claude, codex; empty for none")
    parser.add_argument("--out", default=None)
    sys.exit(asyncio.run(main(parser.parse_args())))

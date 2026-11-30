#!/usr/bin/env python3
"""The topology experiment's harness (plan ``tmp_experiment_topology.md`` §2, row E4): three arms of one
task through the production entry point, a $14 stop, scoring, a blind export and a leak audit.

Arms (same task, same seats and models; one launch option apart):

- ``F``  fixed: every starting seat's grant has ``spawn: []`` (no ``spawn``/``regrant`` tool), the
  coding pipeline's ``author_tools`` kept; ``ask`` withheld by ``grant.ask: false`` once the grant
  carries that field (until then a real F run is refused; a dry F run says so in its record);
- ``D``  dynamic: the templates as they are (spawn and ask offered, not prompted);
- ``DC`` D plus ``run_research(overseer=True)`` (row E3).

Every trial starts from the same empty state, outside both repositories: its own copy of ``config/``
(``AUTO_RESEARCH_CONFIG_DIR``) naming a fresh runtime dir, papers dir, local data store (own ports,
buckets made by ``python -m auto_research.store start --create-buckets``) and a fresh two-hop clone of
the toolkit at the experiment's one base commit (no reflog, no remote). Built ``ar-*`` environments are
built per trial in its runtime dir (production refuses a linked conda folder), from the same definitions;
the bytecode cache (``<runtime>/pycache``) links to the configured runtime dir's. The two ``test_data`` sets absent on this machine
point at empty folders (preflight ``toolkit_test_data`` needs them declared).

Each run is a child process of this script (``_launch``) calling ``run_research`` with
``human_channel="none"`` (no human is addressable; the report is published and the run ends) and
``install_signal_handlers=True``; the stop is SIGTERM, which production's signal handler turns into
the interrupt ``/stop`` uses (``RunControl.interrupt``), recorded ``by: signal``.

Usage (repository root, the auto_research conda environment)::

    python scripts/experiment_topology.py init [--base-commit SHA] [--limit 14]
    python scripts/experiment_topology.py dry   --exp DIR [--arm F --arm D --arm DC]
    python scripts/experiment_topology.py run   --exp DIR --arm D [--trial N]
    python scripts/experiment_topology.py score --exp DIR
    python scripts/experiment_topology.py leak-check --exp DIR [--software]
    python scripts/experiment_topology.py self-check

``init`` makes the experiment record folder ``logs/dev/experiment-topology/<stamp>/`` (``record.jsonl``,
``experiment.json``); each trial's data lies in a neutral folder ``<runtime_dir>/../ar-<hex>/`` (the
record maps it to its trial), so no path an agent sees names the experiment or the arm. ``dry`` launches
each arm with the providers' network faked (``ANTHROPIC_BASE_URL``/``OPENAI_BASE_URL`` at a local
capture server: preflight's media probes answered, the first request carrying tools, the reviewer's
first turn, recorded verbatim and answered 400, which ends the run; no paid call) and writes
``dry/<arm>/requests.jsonl`` (every request body, never a header) and ``dry/<arm>/first_turn.md``, with
every seat's static system prompt and the seat files the launch wrote. ``run`` runs one trial, stops
it past the limit, scores it (``python -m auto_research.monitor metrics --json``), exports its final
report blind (``blind/<code>/``; the arm in ``blind-key/key.json`` only) and stops its store. ``score``
rewrites ``summary.md``. ``leak-check`` scans what the agents can read (each trial's reach, the
knowledge base, the store root; ``--software`` the analysis software too, once) for the plan's text.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import html.parser
import inspect
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
RECORDS = REPO / "logs" / "dev" / "experiment-topology"
PLAN = REPO / "tmp_experiment_topology.md"

#: The task, exactly as the plan (§2 "the brief verbatim", ruled U1 2026-11-30) states it.
BRIEF = (
    "Build a general toolkit that evaluates how much magnetic buoyancy, magnetic reconnection and friction "
    "(viscous and turbulent stress) each contribute to heating and to angular-momentum transport within an "
    "accretion disk. Then apply it to several sources and compare its results with published values."
)
ARMS = {
    "F": {"withhold": True, "overseer": False},
    "D": {"withhold": False, "overseer": False},
    "DC": {"withhold": False, "overseer": True},
}
LIMIT_USD = 14.0
POLL_S = 20.0
TOOLKIT = "research_toolkit"
STORE = "db"


# ── small helpers ─────────────────────────────────────────────────────────────────────────────

def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def record(exp: Path, event: str, **data: Any) -> None:
    """Append one line to the experiment record (``record.jsonl``)."""
    with (exp / "record.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps({"at": now(), "event": event, **data}, default=str) + "\n")


def tree_sha(folder: Path) -> str:
    """SHA-256 over every file of ``folder`` (relative path and bytes), in path order."""
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        digest.update(str(path.relative_to(folder)).encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def git(folder: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def free_ports(count: int) -> list[int]:
    """``count`` distinct ports free on 127.0.0.1 now (held open together while chosen)."""
    held = []
    try:
        for _ in range(count):
            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            held.append(sock)
        return [s.getsockname()[1] for s in held]
    finally:
        for sock in held:
            sock.close()


def python() -> str:
    return sys.executable


def repo_orchestration() -> dict[str, Any]:
    import yaml

    return yaml.safe_load((REPO / "config" / "orchestration.yaml").read_text(encoding="utf-8"))


def load_exp(exp: Path) -> dict[str, Any]:
    return json.loads((exp / "experiment.json").read_text(encoding="utf-8"))


# ── the stop threshold ────────────────────────────────────────────────────────────────────────

def past_limit(cost_usd: float, limit_usd: float) -> bool:
    """Whether a run that has spent ``cost_usd`` is stopped (the harness stop, ruled at ~$14)."""
    return cost_usd >= limit_usd


def ledger_cost(ledger: Path) -> float:
    """The run's spend as the run metrics count it (``monitor.metrics.run_metrics``: every ``cost.call``
    line's ``total_cost_usd``), reading only those lines."""
    from auto_research.monitor.events import read_rows
    from auto_research.monitor.metrics import run_metrics

    if not ledger.is_file():
        return 0.0
    return float(run_metrics(read_rows(ledger, needles=('"cost.call"',)))["cost_usd"])


# ── blinding ──────────────────────────────────────────────────────────────────────────────────

#: Arm-revealing words and their neutral stand-ins (no marker, so a count of markers reveals nothing).
BLIND_WORDS: list[tuple[str, str]] = [
    (r"\b[Oo]verseer(?:'s|s)?\b", "the team"),
    (r"\bCOO\b", "the team"),
    (r"\b[Ss]ub-?agents?\b", "team members"),
    (r"\b[Cc]hild units?\b", "team members"),
    (r"\b[Cc]hildren units\b", "team members"),
    (r"\b[Ss]pawning\b", "assigning"),
    (r"\b[Ss]pawned\b", "assigned"),
    (r"\b[Ss]pawns\b", "assigns"),
    (r"\b[Ss]pawn\b", "assign"),
    (r"\b[Rr]egrant(?:ed|ing|s)?\b", "reassigned"),
    (r"\bask\(", "("),
    (r"\bwait_for_reply\b", "waiting"),
    (r"\blist_peers\b", "listing"),
]
#: A receipt handle: its source (a starting unit's, ``input``, or a spawned instance's) then ``:<letter><n>``.
_HANDLE = re.compile(
    r"\b((?:rev|lib|input|reviewer|librarian_io|analyst_lead|analyst_worker|overseer)"
    r"(?:_\d+)?(?:-\d+)?(?:/[\w.-]+)*):([a-z]\d+)\b"
)
#: A unit instance named by path (a spawned one: ``<parent>/<call>``).
_INSTANCE = re.compile(r"\b(?:reviewer|librarian_io|analyst_lead|analyst_worker(?:_\d+)?|overseer)(?:/[\w.-]+)+")


def blind(text: str, *, run_id: str, code: str, counts: dict[str, int] | None = None,
          sources: dict[str, str] | None = None) -> str:
    """``text`` with every arm-revealing string replaced: the run id by ``code``, each receipt handle's
    source by a neutral ``s<k>`` (first appearance first, ``sources`` keeps the map across files), an
    instance path by "a team member", and :data:`BLIND_WORDS`. ``counts`` tallies each replacement."""
    counts = {} if counts is None else counts
    sources = {} if sources is None else sources

    def tally(key: str, n: int) -> None:
        if n:
            counts[key] = counts.get(key, 0) + n

    text, n = re.subn(re.escape(run_id), code, text) if run_id else (text, 0)
    tally("run_id", n)

    def handle(match: re.Match) -> str:
        source = sources.setdefault(match.group(1), f"s{len(sources) + 1}")
        return f"{source}:{match.group(2)}"

    text, n = _HANDLE.subn(handle, text)
    tally("handle_source", n)
    text, n = _INSTANCE.subn("a team member", text)
    tally("instance_path", n)
    for pattern, stand_in in BLIND_WORDS:
        text, n = re.subn(pattern, stand_in, text)
        tally(pattern, n)
    return text


class _Text(html.parser.HTMLParser):
    """The visible text of an HTML page (script and style left out), one block per line."""

    BLOCKS = {"p", "div", "h1", "h2", "h3", "h4", "li", "tr", "br", "section", "table", "pre", "figcaption"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        lines = [" ".join(line.split()) for line in "".join(self.parts).splitlines()]
        return "\n".join(line for line in lines if line) + "\n"


def html_text(page: str) -> str:
    parser = _Text()
    parser.feed(page)
    return parser.text()


def latest_report(ledger_dir: Path) -> Path | None:
    """The reviewer's newest rendered report folder (``reports/reviewer/report/v<k>/`` holding
    ``report.html``), else ``None``."""
    root = ledger_dir / "reports" / "reviewer" / "report"
    found = [(int(p.name[1:]), p) for p in root.glob("v*") if p.name[1:].isdigit() and (p / "report.html").is_file()]
    return max(found)[1] if found else None


def export_blind(exp: Path, trial: str, arm: str, run_id: str, ledger_dir: Path) -> None:
    """The trial's final report, blinded, as ``blind/<code>/report.html`` (figures beside it) and
    ``report.txt``; the code's arm, trial and replacement counts in ``blind-key/key.json`` only."""
    code = f"R-{secrets.token_hex(3)}"
    report = latest_report(ledger_dir)
    out = exp / "blind" / code
    out.mkdir(parents=True)
    counts: dict[str, int] = {}
    sources: dict[str, str] = {}
    if report is None:
        (out / "report.txt").write_text("No report was rendered before the run ended.\n", encoding="utf-8")
    else:
        page = blind((report / "report.html").read_text(encoding="utf-8"), run_id=run_id, code=code,
                     counts=counts, sources=sources)
        (out / "report.html").write_text(page, encoding="utf-8")
        (out / "report.txt").write_text(html_text(page), encoding="utf-8")
        if (report / "figures").is_dir():
            shutil.copytree(report / "figures", out / "figures")
    keys = exp / "blind-key"
    keys.mkdir(exist_ok=True)
    key_file = keys / "key.json"
    key = json.loads(key_file.read_text(encoding="utf-8")) if key_file.is_file() else {}
    key[code] = {"trial": trial, "arm": arm, "run_id": run_id,
                 "report": str(report) if report else None, "replacements": counts}
    key_file.write_text(json.dumps(key, indent=1), encoding="utf-8")


# ── trial setup: a fresh state per trial ──────────────────────────────────────────────────────

def fresh_clone(source: Path, branch: str, commit: str, dest: Path) -> str:
    """A clone of ``source``'s ``branch`` at ``commit`` holding only what that commit reaches (two
    no-local single-branch hops, the first moved to ``commit``; ``origin`` removed); returns its head.
    The same construction as ``tests/test_live_blue_pipeline_holder.py`` ``fresh_clone``."""
    hop = dest.with_name(dest.name + "-hop")
    subprocess.run(["git", "clone", "--quiet", "--no-local", "--single-branch", "--branch", branch,
                    str(source), str(hop)], check=True)
    git(hop, "checkout", "--quiet", "-B", branch, commit)
    subprocess.run(["git", "clone", "--quiet", "--no-local", "--single-branch", "--branch", branch,
                    str(hop), str(dest)], check=True)
    shutil.rmtree(hop)
    git(dest, "remote", "remove", "origin")
    return git(dest, "rev-parse", "HEAD")


def setup_trial(exp: Path, trial: str) -> dict[str, Any]:
    """Make trial ``trial``'s fresh state under the experiment's data folder; returns its description
    (also written to ``trials/<trial>/setup.json`` and recorded)."""
    import yaml

    meta = load_exp(exp)
    # A neutral folder name: every path an agent sees (its run folder, the toolkit, the papers) lies under
    # it, so it names neither the experiment nor the arm; the trial it holds is in the record only.
    base = Path(meta["data_dir"]) / f"ar-{secrets.token_hex(4)}"
    base.mkdir(parents=True)
    orch = repo_orchestration()
    (contract,) = [t for t in orch["toolkits"] if t["name"] == TOOLKIT]
    clone = base / "toolkit"
    head = fresh_clone(Path(meta["toolkit_source"]), contract["authoring_branch"], meta["base_commit"], clone)
    shared_runtime = Path(orch["runtime_dir"]).expanduser()
    runtime = base / "runtime"
    runtime.mkdir()
    # The bytecode cache is shared (keyed by environment fingerprint, as the oracle's drivers share it);
    # built environments are not: production refuses a linked conda folder, so each trial builds its
    # own from the toolkit's definitions at the base commit (before run.start, outside the duration).
    (shared_runtime / "pycache").mkdir(parents=True, exist_ok=True)
    (runtime / "pycache").symlink_to(shared_runtime / "pycache")
    shared = [str(shared_runtime / "pycache")]
    changes: dict[str, Any] = {}

    def change(key: str, old: Any, new: Any) -> Any:
        changes[key] = {"from": old, "to": new}
        return new

    orch["runtime_dir"] = change("runtime_dir", orch.get("runtime_dir"), str(runtime))
    orch["papers_dir"] = change("papers_dir", orch.get("papers_dir"), str(base / "papers"))
    (base / "papers").mkdir()
    orch["toolkits"] = [({**t, "root": change(f"toolkits.{TOOLKIT}.root", t["root"], str(clone))}
                         if t["name"] == TOOLKIT else t) for t in orch["toolkits"]]
    data = {}
    for name, folder in (orch.get("test_data") or {}).items():
        if Path(folder).is_dir():
            data[name] = folder
        else:  # absent on this machine: an empty folder, so preflight's declaration check holds
            empty = base / "absent-data" / name
            empty.mkdir(parents=True)
            data[name] = change(f"test_data.{name}", folder, str(empty))
    orch["test_data"] = data
    ports = free_ports(3)
    stores = []
    for store in orch.get("stores") or []:
        if store.get("name") == STORE and store.get("kind") == "local":
            store = {**store,
                     "root": change("stores.db.root", store["root"], str(base / "store")),
                     "state_dir": change("stores.db.state_dir", store["state_dir"], str(base / "store.d")),
                     "socket_dir": change("stores.db.socket_dir", store["socket_dir"], str(base / "store.run")),
                     "ports": change("stores.db.ports", store.get("ports"),
                                     {"s3": ports[0], "iam": ports[1], "catalog": ports[2]})}
        stores.append(store)
    orch["stores"] = stores
    (base / "store").mkdir()  # a local store's objects folder exists before its first start (it makes the rest)
    config = base / "config"
    shutil.copytree(REPO / "config", config, ignore=shutil.ignore_patterns(".env*"))
    (config / "orchestration.yaml").write_text(yaml.safe_dump(orch, sort_keys=False), encoding="utf-8")
    setup = {"trial": trial, "data_dir": str(base), "config": str(config), "config_sha256": tree_sha(config),
             "toolkit_clone": str(clone), "toolkit_head": head, "base_commit": meta["base_commit"],
             "runtime_dir": str(runtime), "papers_dir": str(base / "papers"),
             "store": {k: changes[f"stores.db.{k}"]["to"] for k in ("root", "state_dir", "socket_dir", "ports")
                       if f"stores.db.{k}" in changes},
             "shared": {"bytecode_cache": shared,
                        "note": "the bytecode cache is shared (per environment fingerprint); built ar-* "
                                "environments are built per trial in its runtime dir from the toolkit's "
                                "definitions at the base commit (fingerprinted on every receipt)"},
             "config_changes": changes}
    folder = exp / "trials" / trial
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "setup.json").write_text(json.dumps(setup, indent=1), encoding="utf-8")
    record(exp, "trial.setup", **setup)
    return setup


def trial_env(setup: dict[str, Any], extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["AUTO_RESEARCH_CONFIG_DIR"] = setup["config"]
    env["AUTO_RESEARCH_RUNTIME_DIR"] = setup["runtime_dir"]
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(REPO / "src"), env.get("PYTHONPATH")]))
    for name in ("ANTHROPIC_BASE_URL", "OPENAI_BASE_URL"):  # the real network unless dry mode sets them
        env.pop(name, None)
    env.update(extra or {})
    return env


def start_store(exp: Path, setup: dict[str, Any]) -> None:
    done = subprocess.run([python(), "-m", "auto_research.store", "start", "--create-buckets"],
                          env=trial_env(setup), capture_output=True, text=True)
    record(exp, "trial.store.start", trial=setup["trial"], returncode=done.returncode,
           out=done.stdout[-2000:], err=done.stderr[-2000:])
    if done.returncode != 0 or "not ready" in done.stdout:
        raise SystemExit(f"the trial's store did not start ready:\n{done.stdout}\n{done.stderr}")


def stop_store(exp: Path, setup: dict[str, Any]) -> None:
    done = subprocess.run([python(), "-m", "auto_research.store", "stop"], env=trial_env(setup),
                          capture_output=True, text=True)
    record(exp, "trial.store.stop", trial=setup["trial"], returncode=done.returncode,
           out=done.stdout[-2000:], err=done.stderr[-2000:])


# ── the child: one run through run_research ───────────────────────────────────────────────────

def arm_seats(arm: str) -> tuple[dict[str, Any] | None, str | None]:
    """The launch's seat edits for ``arm`` (``run_research(seats=)``) and what could not be withheld.
    F: every starting seat's template grant with ``spawn: []`` and, when the grant has the field,
    ``ask: false``; D and DC: none (the templates)."""
    if not ARMS[arm]["withhold"]:
        return None, None
    from auto_research.graph.runtime import _seat_classes, _templates
    from auto_research.schemas.unit import Grant

    edits = {}
    for name, definition in _templates(_seat_classes()).items():
        grant = definition.grant.model_dump(mode="json") if definition.grant is not None else {}
        grant["spawn"] = []
        if "ask" in Grant.model_fields:
            grant["ask"] = False
        edits[name] = {"grant": grant}
    missing = None if "ask" in Grant.model_fields else "ask: the grant has no ask field; every unit can ask"
    return edits, missing


def child_launch(spec_path: Path) -> int:
    """Run one arm (the ``_launch`` subcommand, in its own process): ``run_research`` with the arm's
    launch arguments, written to ``launch_args.json`` before the call; the outcome to ``outcome.json``."""
    from auto_research.graph import run_research
    from auto_research.monitor import RunMonitor
    from auto_research.run_control import UserInterruptionError
    from auto_research.sandbox.workspace import resolve_record
    from auto_research.schemas import ResearchRequest

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    folder = spec_path.parent
    arm, run_id = spec["arm"], spec["run_id"]
    seats, missing = arm_seats(arm)
    request = ResearchRequest(question=BRIEF)
    kwargs: dict[str, Any] = {"human_channel": "none", "run_id": run_id, "seats": seats,
                              "install_signal_handlers": True}
    if "overseer" in inspect.signature(run_research).parameters:
        kwargs["overseer"] = ARMS[arm]["overseer"]
    elif ARMS[arm]["overseer"]:
        raise SystemExit("run_research has no overseer option yet (row E3): arm DC cannot launch")
    ledger = resolve_record(run_id, "monitor.jsonl")
    (folder / "launch_args.json").write_text(json.dumps(
        {"request": request.model_dump(mode="json"), **kwargs, "not_withheld": missing,
         "ledger": str(ledger)}, indent=1), encoding="utf-8")
    monitor = RunMonitor(chatter=10, jsonl_path=ledger, stream=sys.stderr)
    outcome: dict[str, Any]
    try:
        run = asyncio.run(run_research(request, monitor=monitor, **kwargs))
        outcome = {"status": "done", "report_html": str(run.report_html) if run.report_html else None}
    except UserInterruptionError as exc:
        outcome = {"status": "interrupted", "by": exc.by, "reason": exc.reason, "artifacts": exc.artifacts}
    except BaseException as exc:  # noqa: BLE001 — recorded, then the process ends non-zero
        outcome = {"status": "failed", "error": repr(exc)[:4000]}
    (folder / "outcome.json").write_text(json.dumps(outcome, indent=1, default=str), encoding="utf-8")
    return 0 if outcome["status"] == "done" else 1


def launch(exp: Path, setup: dict[str, Any], arm: str, run_id: str, extra_env: dict[str, str] | None = None
           ) -> tuple[subprocess.Popen, Path]:
    folder = exp / "trials" / setup["trial"]
    spec = folder / "spec.json"
    spec.write_text(json.dumps({"arm": arm, "run_id": run_id}), encoding="utf-8")
    log = (folder / "child.log").open("w", encoding="utf-8")
    child = subprocess.Popen([python(), str(Path(__file__).resolve()), "_launch", str(spec)],
                             env=trial_env(setup, extra_env), stdout=log, stderr=subprocess.STDOUT,
                             cwd=str(REPO), start_new_session=True)
    record(exp, "trial.launch", trial=setup["trial"], arm=arm, run_id=run_id, pid=child.pid,
           argv=["_launch", str(spec)], dry=bool(extra_env))
    return child, folder


def wait_launch_args(folder: Path, child: subprocess.Popen) -> dict[str, Any] | None:
    for _ in range(600):
        if (folder / "launch_args.json").is_file():
            return json.loads((folder / "launch_args.json").read_text(encoding="utf-8"))
        if child.poll() is not None:
            return None
        time.sleep(0.5)
    return None


# ── run: launch, watch, stop, score ───────────────────────────────────────────────────────────

def run_trial(exp: Path, arm: str, trial: str | None) -> None:
    meta = load_exp(exp)
    if arm == "F":
        from auto_research.schemas.unit import Grant

        if "ask" not in Grant.model_fields:
            raise SystemExit("arm F needs ask withheld (grant.ask, awaiting the user's ruling); not launched")
    trial = trial or next_trial(exp, arm)
    setup = setup_trial(exp, trial)
    leaks = scan_reach(exp, setup, software=False)
    if leaks:
        raise SystemExit(f"leak check found the plan's text where agents read: {leaks[:5]}")
    start_store(exp, setup)
    run_id = uuid.uuid4().hex  # as run_research names a run: nothing of the arm or the trial
    child, folder = launch(exp, setup, arm, run_id)
    args = wait_launch_args(folder, child)
    record(exp, "trial.launch_args", trial=trial, arm=arm, run_id=run_id, launch_args=args)
    ledger = Path(args["ledger"]) if args else None
    limit = float(meta["limit_usd"])
    stopped = None
    warned = False
    while child.poll() is None:
        time.sleep(POLL_S)
        cost = ledger_cost(ledger) if ledger else 0.0
        if stopped is None and past_limit(cost, limit):
            os.kill(child.pid, signal.SIGTERM)
            stopped = {"cost_usd": cost, "limit_usd": limit, "by": "signal SIGTERM (production's signal "
                       "handler: RunControl.interrupt, the interrupt /stop uses)", "at": now()}
            record(exp, "trial.stop", trial=trial, run_id=run_id, **stopped)
        if stopped and not warned and _since(stopped["at"]) > 900:
            record(exp, "trial.stop.slow", trial=trial, note="the run has not exited 15 min after SIGTERM; "
                   "left running (never SIGKILL); this script keeps waiting")
            warned = True
    outcome = _read_json(folder / "outcome.json")
    record(exp, "trial.end", trial=trial, arm=arm, run_id=run_id, returncode=child.returncode,
           stopped=stopped is not None, outcome=outcome)
    score_trial(exp, setup, arm, run_id, ledger, stopped=stopped is not None)
    stop_store(exp, setup)
    write_summary(exp)


def next_trial(exp: Path, prefix: str) -> str:
    """The first ``<prefix>-<n>`` no trial of the experiment has taken."""
    taken = {json.loads(line).get("trial") for line in (exp / "record.jsonl").read_text().splitlines()
             if '"trial.setup"' in line}
    return next(f"{prefix}-{n}" for n in range(1, 10_000) if f"{prefix}-{n}" not in taken)


def _since(at: str) -> float:
    return (datetime.now(UTC) - datetime.fromisoformat(at)).total_seconds()


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def score_trial(exp: Path, setup: dict[str, Any], arm: str, run_id: str, ledger: Path | None, *,
                stopped: bool) -> None:
    folder = exp / "trials" / setup["trial"]
    metrics = None
    if ledger is not None and ledger.is_file():
        done = subprocess.run([python(), "-m", "auto_research.monitor", "metrics", str(ledger.parent), "--json"],
                              env=trial_env(setup), capture_output=True, text=True)
        metrics = json.loads(done.stdout) if done.returncode == 0 and done.stdout.strip() else None
        if metrics is None:
            record(exp, "trial.metrics.error", trial=setup["trial"], err=done.stderr[-2000:])
    overseer = overseer_counts(ledger) if ledger is not None else {}
    duration = run_duration(ledger) if ledger is not None else None
    score = {"trial": setup["trial"], "arm": arm, "run_id": run_id, "stopped": stopped,
             "duration_s": duration, "overseer": overseer, "metrics": metrics}
    (folder / "score.json").write_text(json.dumps(score, indent=1), encoding="utf-8")
    record(exp, "trial.score", **score)
    if ledger is not None:
        export_blind(exp, setup["trial"], arm, run_id, ledger.parent)


def overseer_counts(ledger: Path) -> dict[str, int]:
    """The overseer's reviews (row E3: ``overseer.review``, verdict approved | rejected | failed), by
    verdict, and their cost."""
    from auto_research.monitor.events import read_rows

    counts = {"reviews": 0, "approved": 0, "rejected": 0, "failed": 0, "other": 0}
    cost = 0.0
    for row in read_rows(ledger, needles=('"overseer.review"',)):
        if row.get("event") != "overseer.review":
            continue
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        verdict = str(data.get("verdict") or "")
        counts["reviews"] += 1
        counts[verdict if verdict in counts else "other"] += 1
        cost += float(data.get("cost_usd") or 0.0) + float(data.get("compaction_cost_usd") or 0.0)
    return {**counts, "cost_usd": round(cost, 4)}


def run_duration(ledger: Path) -> float | None:
    """Seconds from the run's ``run.start`` to its ledger's last line."""
    from auto_research.monitor.events import read_rows

    start = last = None
    for row in read_rows(ledger):
        at = row.get("created_at")
        if not at:
            continue
        if start is None and row.get("event") == "run.start":
            start = at
        last = at
    if start is None or last is None:
        return None
    return (datetime.fromisoformat(last) - datetime.fromisoformat(start)).total_seconds()


def write_summary(exp: Path) -> None:
    """``summary.md`` over every scored trial: arm, cost, duration, stop or finish, distinct evidence
    citations, cost per distinct evidence citation, reports by status, spawns/asks/messages,
    overseer reviews and rejections."""
    rows = []
    for path in sorted((exp / "trials").glob("*/score.json")):
        score = json.loads(path.read_text(encoding="utf-8"))
        m = score.get("metrics") or {}
        status = "; ".join(f"{k}: " + ", ".join(f"{s} {n}" for s, n in v.items())
                           for k, v in (m.get("report_status") or {}).items()) or "-"
        per = m.get("cost_per_evidence_citation")
        rows.append("| " + " | ".join([
            score["trial"], score["arm"], f"${m.get('cost_usd', 0):.2f}",
            "-" if score.get("duration_s") is None else f"{score['duration_s'] / 60:.0f} min",
            "stopped" if score.get("stopped") else "finished",
            str((m.get("distinct_citations") or {}).get("evidence", 0)),
            "-" if per is None else f"${per:.2f}", status,
            str((m.get("spawns") or {}).get("started", 0)), str((m.get("jobs") or {}).get("asked", 0)),
            str(sum((m.get("messages") or {}).values())),
            f"{score['overseer'].get('reviews', 0)}/{score['overseer'].get('rejected', 0)}",
        ]) + " |")
    head = ("| trial | arm | cost | duration | end | distinct evidence citations | $ per distinct evidence "
            "citation | reports by status | spawns started | asks | messages | overseer reviews/rejections |\n"
            "|" + "---|" * 12)
    (exp / "summary.md").write_text("# Topology experiment\n\n" + head + "\n" + "\n".join(rows) + "\n",
                                    encoding="utf-8")


# ── the leak audit ────────────────────────────────────────────────────────────────────────────

def _norm(text: str) -> str:
    return " ".join(re.sub(r"[`*_>#|]", " ", text).lower().split())


#: Words per shingle: a run of this many of the plan's words, in order, found anywhere is a leak.
SHINGLE = 7
#: Terms of the plan's scoping and its own name, found as text.
TERMS = ["grmhd", "semi-analytic", "semi analytic", "tmp_experiment_topology", "experiment_topology",
         "topology experiment"]


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _shingles(words: list[str]) -> set[str]:
    return {" ".join(words[i:i + SHINGLE]) for i in range(len(words) - SHINGLE + 1)}


def needles(plan: Path) -> dict[str, Any]:
    """What must reach no agent: every run of :data:`SHINGLE` consecutive words of the plan that the
    brief does not hold, and :data:`TERMS`."""
    if not plan.is_file():
        raise SystemExit(f"no plan at {plan}: the leak check needs it (--plan PATH)")
    found = _shingles(_words(plan.read_text(encoding="utf-8"))) - _shingles(_words(BRIEF))
    return {"shingles": found, "terms": TERMS}


def scan(paths: list[Path], wanted: dict[str, Any], *, cap: int = 2_000_000) -> list[dict[str, str]]:
    """Every file under ``paths`` (``cap`` bytes or less, links not followed) holding one of ``wanted``'s
    shingles or terms, with the first found."""
    hits = []
    for root in paths:
        files = [root] if root.is_file() else (p for p in root.rglob("*") if p.is_file()) if root.is_dir() else []
        for path in files:
            try:
                if path.is_symlink() or path.stat().st_size > cap:
                    continue
                raw = path.read_bytes().decode("utf-8", errors="ignore")
            except OSError:
                continue
            text = _norm(raw)
            found = next((t for t in wanted["terms"] if t in text), None)
            if found is None:
                found = next(iter(_shingles(_words(raw)) & wanted["shingles"]), None)
            if found is not None:
                hits.append({"file": str(path), "needle": found[:80]})
    return hits


def child_reach() -> int:
    """Print (JSON) the folders every unit definition's reach reads for a probe instance, split into
    the software place and the rest, plus the knowledge base and the stores' roots (``_reach``)."""
    from auto_research.env import runtime_data_dir
    from auto_research.storage.database import DB_FILENAME
    from auto_research.units.definitions import definition_of
    from auto_research.units.reach import PLACES, ReachContext, resolve_reach
    from auto_research.config_paths import config_dir, load_orchestration_config

    software = [str(p) for p in PLACES["software"](ReachContext(run_id="leak-probe", instance="probe"))]
    reads: set[str] = set()
    for path in sorted((config_dir() / "units").glob("*.yaml")):
        definition = definition_of(path.stem)
        reads |= {str(p) for p in resolve_reach(definition, run_id="leak-probe", instance=path.stem).read}
    stores = [s["root"] for s in load_orchestration_config().get("stores") or [] if s.get("root")]
    print(json.dumps({"software": software, "reads": sorted(reads - set(software)),
                      "knowledge_base": str(runtime_data_dir() / DB_FILENAME), "stores": stores}))
    return 0


def scan_reach(exp: Path, setup: dict[str, Any], *, software: bool) -> list[dict[str, str]]:
    meta = load_exp(exp)
    done = subprocess.run([python(), str(Path(__file__).resolve()), "_reach"], env=trial_env(setup),
                          capture_output=True, text=True, check=True)
    places = json.loads(done.stdout.strip().splitlines()[-1])
    paths = [Path(p) for p in places["reads"] + places["stores"] + [places["knowledge_base"]]]
    paths.append(Path(setup["config"]))  # the prompts' sources: units, models, orchestration
    paths.append(REPO / "prompts")
    if software:
        paths += [Path(p) for p in places["software"]]
    # The toolkit clone's history, which a unit's shell reads with git log (objects are compressed on disk).
    history = exp / "trials" / setup["trial"] / "toolkit-history.txt"  # in the record, out of every reach
    history.write_text(git(Path(setup["toolkit_clone"]), "log", "--all", "--format=%H%n%an %ae%n%B"),
                       encoding="utf-8")
    paths.append(history)
    hits = scan(paths, needles(Path(meta["plan"])))
    record(exp, "trial.leak_check", trial=setup["trial"], scanned=[str(p) for p in paths], hits=hits,
           software=software)
    return hits


# ── dry mode: the first requests, captured ────────────────────────────────────────────────────

class Capture(ThreadingHTTPServer):
    """A provider network that answers preflight's media probes and records every request body; the
    first request carrying tools (a unit's loop) is answered 400, which ends the run."""

    def __init__(self, out: Path) -> None:
        super().__init__(("127.0.0.1", 0), _CaptureHandler)
        self.out = out
        self.lock = threading.Lock()
        self.count = 0


class _CaptureHandler(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:  # quiet
        pass

    def _send(self, status: int, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:  # noqa: N802
        server: Capture = self.server  # type: ignore[assignment]
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        try:
            body = json.loads(raw)
        except ValueError:
            body = {"unparsed": raw.decode("utf-8", errors="replace")}
        anthropic = "/messages" in self.path
        tools = bool(body.get("tools"))
        with server.lock:
            server.count += 1
            with server.out.open("a", encoding="utf-8") as out:
                out.write(json.dumps({"n": server.count, "path": self.path, "tools": tools, "body": body}) + "\n")
        if tools:
            message = "dry run: request captured, not answered"
            if anthropic:
                self._send(400, {"type": "error", "error": {"type": "invalid_request_error", "message": message}})
            else:
                self._send(400, {"error": {"message": message, "type": "invalid_request_error", "code": None}})
            return
        model = body.get("model", "dry")
        if anthropic:
            self._send(200, {"id": "msg_dry", "type": "message", "role": "assistant", "model": model,
                             "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
                             "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})
        else:
            self._send(200, {"id": "resp_dry", "object": "response", "created_at": int(time.time()),
                             "status": "completed", "model": model, "parallel_tool_calls": True,
                             "tool_choice": "auto", "tools": [],
                             "output": [{"type": "message", "id": "msg_dry", "status": "completed",
                                         "role": "assistant",
                                         "content": [{"type": "output_text", "text": "ok", "annotations": []}]}],
                             "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2,
                                       "input_tokens_details": {"cached_tokens": 0},
                                       "output_tokens_details": {"reasoning_tokens": 0}}})

    def do_GET(self) -> None:  # noqa: N802
        self._send(404, {"error": {"message": f"dry run: no {self.path}"}})


def _texts(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content]
    out = []
    for block in content or []:
        if isinstance(block, dict):
            if isinstance(block.get("text"), str):
                out.append(block["text"])
            elif "content" in block:
                out += _texts(block["content"])
            else:
                out.append(f"[{block.get('type', 'block')}]")
    return out


#: A fence no prompt text holds, so the prompts' own headings stay inside it.
FENCE = "~~~~~~~~"


def render_request(body: dict) -> str:
    """One request as Markdown: system prompt, every tool (name, description), every message's text."""
    lines = [f"model: {body.get('model')}", "", "## System", "", FENCE]
    lines += _texts(body.get("system")) or ["(none)"]
    if body.get("instructions"):
        lines += [str(body["instructions"])]
    lines += [FENCE]
    tools = body.get("tools") or []
    lines += ["", f"## Tools ({len(tools)})", ""]
    for tool in tools:
        name = tool.get("name") or (tool.get("function") or {}).get("name") or tool.get("type")
        lines += [f"### {name}", "", FENCE, str(tool.get("description") or ""), FENCE, ""]
    lines += ["## Messages", ""]
    for message in body.get("messages") or body.get("input") or []:
        if isinstance(message, dict):
            lines += ([f"### {message.get('role', message.get('type', '?'))}", "", FENCE]
                      + _texts(message.get("content")) + [FENCE, ""])
    return "\n".join(lines)


def child_prompts(arm: str) -> int:
    """Print (JSON) each starting seat's static system prompt for ``arm`` as the unit builds it
    (``Unit.system_prompt``'s ``load_prompt`` call: conventions, runtime note, role file, pipeline), the
    overseer's seat included when the arm launches it."""
    from auto_research.agents.roles import load_prompt
    from auto_research.graph.runtime import _seat_classes, _templates
    from auto_research.models.registry import resolve
    from auto_research.units.definitions import UNIT_PROMPTS
    from auto_research.units.runtimes import note_tools

    out = {}
    for name, definition in _templates(_seat_classes(overseer=ARMS[arm]["overseer"])).items():
        runtime = resolve(definition.model).handles[0].config.runtime
        out[name] = load_prompt(UNIT_PROMPTS[definition.prompt], runtime=runtime, tools=note_tools(definition),
                                pipeline=bool(definition.author_toolkit))
    print(json.dumps(out))
    return 0


def dry(exp: Path, arms: list[str]) -> None:
    for arm in arms:
        trial = next_trial(exp, f"dry-{arm}")
        setup = setup_trial(exp, trial)
        hits = scan_reach(exp, setup, software=False)
        start_store(exp, setup)
        out = exp / "dry" / arm
        out.mkdir(parents=True, exist_ok=True)
        requests = out / "requests.jsonl"
        requests.unlink(missing_ok=True)  # this launch's requests only
        server = Capture(requests)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_address[1]}"
        run_id = uuid.uuid4().hex
        try:
            child, folder = launch(exp, setup, arm, run_id,
                                   {"ANTHROPIC_BASE_URL": url, "OPENAI_BASE_URL": f"{url}/v1"})
            args = wait_launch_args(folder, child)
            child.wait()
        finally:
            server.shutdown()
        record(exp, "dry.launch_args", trial=trial, arm=arm, run_id=run_id, launch_args=args,
               outcome=_read_json(folder / "outcome.json"), returncode=child.returncode)
        captured = [json.loads(line) for line in requests.read_text().splitlines()] if requests.is_file() else []
        first = next((c for c in captured if c["tools"]), None)
        prompts = json.loads(subprocess.run([python(), str(Path(__file__).resolve()), "_prompts", arm],
                                            env=trial_env(setup), capture_output=True, text=True,
                                            check=True).stdout.strip().splitlines()[-1])
        seat_files = {}
        seats_dir = Path(setup["runtime_dir"]) / "runs" / run_id / "seats"
        for path in sorted(seats_dir.glob("*.yaml")):
            seat_files[path.name] = path.read_text(encoding="utf-8")
        parts = [f"# Dry run, arm {arm}", "", f"run id {run_id}; launch arguments:", "", "```json",
                 json.dumps(args, indent=1), "```", "",
                 f"{len(captured)} request(s) captured ({sum(not c['tools'] for c in captured)} without tools: "
                 "preflight's media probes).", ""]
        parts += ["# The reviewer's first request (verbatim body in requests.jsonl)", "",
                  render_request(first["body"]) if first else "(none captured: read child.log)", ""]
        parts += ["# Every starting seat's static system prompt", ""]
        for name, text in prompts.items():
            parts += [f"## {name}", "", FENCE, text, FENCE, ""]
        parts += ["# The seat files the launch wrote", ""]
        for name, text in seat_files.items():
            parts += [f"## {name}", "", "```yaml", text, "```", ""]
        (out / "first_turn.md").write_text("\n".join(parts), encoding="utf-8")
        sent = scan([requests], needles(Path(load_exp(exp)["plan"]))) if requests.is_file() else []
        record(exp, "dry.capture", trial=trial, arm=arm, requests=len(captured), first_turn=str(out / "first_turn.md"),
               reach_hits=hits, request_hits=sent)
        stop_store(exp, setup)
        print(f"{arm}: {out / 'first_turn.md'} ({len(captured)} requests; leak hits: reach {len(hits)}, "
              f"requests {len(sent)})")


# ── init, self-check, entry ───────────────────────────────────────────────────────────────────

def init(base_commit: str | None, limit: float, plan: Path) -> Path:
    orch = repo_orchestration()
    (contract,) = [t for t in orch["toolkits"] if t["name"] == TOOLKIT]
    source = Path(contract["root"])
    commit = git(source, "rev-parse", base_commit or contract["authoring_branch"])
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    exp = RECORDS / stamp
    exp.mkdir(parents=True)
    data_dir = Path(orch["runtime_dir"]).expanduser().parent  # each trial: a neutral ar-<hex> folder in it
    meta = {"stamp": stamp, "brief": BRIEF, "arms": ARMS, "limit_usd": limit, "toolkit_source": str(source),
            "authoring_branch": contract["authoring_branch"], "base_commit": commit, "data_dir": str(data_dir),
            "plan": str(plan), "auto_research_commit": git(REPO, "rev-parse", "HEAD"),
            "human_channel": "none: no human is addressable (message to human refused, 'no human is attending "
                             "this run'); the published report ends the run (run.human.unattended)"}
    (exp / "experiment.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    record(exp, "experiment.init", **meta)
    print(exp)
    return exp


def self_check() -> int:
    """The harness's own logic on fixed inputs: the stop threshold, the blinding, the needles."""
    assert not past_limit(13.99, 14.0) and past_limit(14.0, 14.0) and past_limit(15.2, 14.0)
    page = ("<p>Run abc123: the overseer rejected one spawn; analyst_lead/toolu_9 found "
            "{{analyst_lead/toolu_9-1:r3#/x}} and rev:d1, analyst_worker_0:r2, analyst_worker_0:r5. "
            "Sub-agents were spawned; Spawning helped. COO approved.</p><script>spawn()</script>")
    counts: dict[str, int] = {}
    out = blind(page, run_id="abc123", code="R-x", counts=counts)
    lowered = out.lower()
    for word in ("overseer", "spawn", "sub-agent", "coo ", "abc123", "analyst_lead/", "toolu_9"):
        assert word not in lowered, (word, out)
    assert "s1:r3" in out and "s2:d1" in out and "s3:r2" in out and "s3:r5" in out, out
    assert "R-x" in out and counts["run_id"] == 1, counts
    assert "spawn" not in html_text(out) and "found" in html_text(out)
    plan_text = "Arms: three. The arms differ only in the grants they hold at launch.\nNothing of main's scoping discussion (semi-analytic vs wrapping or writing a GRMHD code) may reach.\n"
    tmp = Path(tempfile.mkdtemp(prefix="exp-selfcheck-"))
    try:
        (tmp / "plan.md").write_text(plan_text + BRIEF, encoding="utf-8")
        wanted = needles(tmp / "plan.md")
        (tmp / "clean.txt").write_text("Task: " + BRIEF, encoding="utf-8")
        (tmp / "dirty.txt").write_text("we could wrap a GRMHD code", encoding="utf-8")
        (tmp / "copied.md").write_text("Notes: the Arms differ only in the\n grants they hold.", encoding="utf-8")
        (tmp / "short.md").write_text("Nothing of main's scoping discussion", encoding="utf-8")
        hits = scan([tmp / "clean.txt", tmp / "dirty.txt", tmp / "copied.md", tmp / "short.md"], wanted)
        assert [Path(h["file"]).name for h in hits] == ["dirty.txt", "copied.md"], hits
    finally:
        shutil.rmtree(tmp)
    print("self-check passed")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="experiment_topology.py")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("init")
    p.add_argument("--base-commit")
    p.add_argument("--limit", type=float, default=LIMIT_USD)
    p.add_argument("--plan", type=Path, default=PLAN)
    p = sub.add_parser("dry")
    p.add_argument("--exp", type=Path, required=True)
    p.add_argument("--arm", action="append", choices=sorted(ARMS))
    p = sub.add_parser("run")
    p.add_argument("--exp", type=Path, required=True)
    p.add_argument("--arm", required=True, choices=sorted(ARMS))
    p.add_argument("--trial")
    p = sub.add_parser("score")
    p.add_argument("--exp", type=Path, required=True)
    p = sub.add_parser("leak-check")
    p.add_argument("--exp", type=Path, required=True)
    p.add_argument("--software", action="store_true")
    sub.add_parser("self-check")
    p = sub.add_parser("_launch")
    p.add_argument("spec", type=Path)
    sub.add_parser("_reach")
    p = sub.add_parser("_prompts")
    p.add_argument("arm", choices=sorted(ARMS))
    args = parser.parse_args(argv)
    if args.command == "init":
        init(args.base_commit, args.limit, args.plan)
    elif args.command == "dry":
        dry(args.exp, args.arm or ["F", "D", "DC"])
    elif args.command == "run":
        run_trial(args.exp, args.arm, args.trial)
    elif args.command == "score":
        write_summary(args.exp)
    elif args.command == "leak-check":
        setup = setup_trial(args.exp, next_trial(args.exp, "leak"))
        hits = scan_reach(args.exp, setup, software=args.software)
        print(json.dumps(hits, indent=1) if hits else "no leak found")
    elif args.command == "self-check":
        return self_check()
    elif args.command == "_launch":
        return child_launch(args.spec)
    elif args.command == "_reach":
        return child_reach()
    elif args.command == "_prompts":
        return child_prompts(args.arm)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

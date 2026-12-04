#!/usr/bin/env python3
"""The topology experiment's harness (plan ``tmp_experiment_topology.md`` §2, row E4): three arms of one
task through the production entry point, a $14 stop, scoring, a blind export and a leak audit.

Arms (same task, context line and stop; each arm one topology, ``run_research(topology=)``, step 6a row X;
user rulings 2026-11-30):

- ``F``  only the coordinator spawns analysts: the configured default topology (``config/topology.yaml``:
  the reviewer, the librarian and the coordinating analyst, each on its configured member), the reviewer's
  and the librarian's ``grant.spawn`` emptied by seat edits (the reviewer keeps ``rebrief`` and ``regrant``
  of its two seats: they follow having children, main's ruling row 6a X), the topology's ``max_depth`` 1 so
  the coordinator's analysts spawn nothing further; the coordinator holds the coding pipeline as configured;
- ``R``  the reviewer alone (``schemas.topology.reviewer_only``, on the configured reviewer's member),
  holding its template grant plus ``author_tools: [research_toolkit]`` as a seat edit, so it may hand the
  coding pipeline to a child it spawns (a child's grant lies within its parent's); everything else it
  decides; no seat brief beyond what every arm's launch gives;
- ``RC`` R plus ``run_research(overseer=True)`` (row E3).

``ask`` and ``message`` are offered in every arm (user ruling 2026-11-30: anywhere to anywhere).

Every trial starts from the same empty state, outside both repositories, in a neutral folder
``<runtime_dir>/../ar-<hex>/`` (the record maps it to its trial; no path an agent sees names the
experiment or the arm): its own copy of ``config/`` (``AUTO_RESEARCH_CONFIG_DIR``) naming a fresh runtime
dir (runs, knowledge base, built environments, bytecode cache: production refuses a linked conda folder),
papers dir, local data store (own ports, buckets made by ``python -m auto_research.store start
--create-buckets``) and a two-hop clone of the toolkit at the experiment's one base commit (no reflog, no
remote). The two ``test_data`` sets absent on this machine point at empty folders (preflight
``toolkit_test_data`` needs them declared). Every trial runs on the code, config and prompts ``init``
recorded (refused otherwise, unless ``--accept-drift REASON``).

Each run is a child process of this script (``_launch``) calling ``run_research`` with
``human_channel="none"`` (no human is addressable; the published report ends the run) and
``install_signal_handlers=True``. The stop lives in that process (:func:`watch_cost`): past the limit
it sends itself SIGTERM, which production's signal handler turns into the interrupt ``/stop`` uses
(``RunControl.interrupt``), recorded ``by: signal``; the harness ending sends it too.

Usage (repository root, the auto_research conda environment)::

    python scripts/experiment_topology.py init [--base-commit SHA] [--limit 14] [--plan PATH]
    python scripts/experiment_topology.py dry   --exp DIR [--arm F --arm R --arm RC]
    python scripts/experiment_topology.py run   --exp DIR --arm R [--trial NAME] [--accept-drift REASON]
    python scripts/experiment_topology.py invalidate --exp DIR --trial NAME --reason TEXT
    python scripts/experiment_topology.py score --exp DIR
    python scripts/experiment_topology.py blind --exp DIR
    python scripts/experiment_topology.py leak-check --exp DIR [--software]
    python scripts/experiment_topology.py self-check

``init`` makes the experiment record folder ``logs/dev/experiment-topology/<stamp>/`` (``record.jsonl``,
``experiment.json``: brief, base commit, limit, code state, variable names). ``dry`` launches each arm
with the providers' network faked (``ANTHROPIC_BASE_URL``/``OPENAI_BASE_URL`` at a local capture server:
preflight's media probes answered, the first request carrying tools, the reviewer's first turn, recorded
verbatim and answered 400, which ends the run; no paid call) and writes ``dry/<arm>/requests.jsonl``
(every request body, never a header) and ``dry/<arm>/first_turn.md`` (that request, every starting
seat's static system prompt, the seat files the launch wrote). ``run`` runs one trial and scores it
(``python -m auto_research.monitor metrics --json``, its outcome, duration and the overseer's reviews,
in ``trials/<trial>/score.json``), then stops its store. ``score`` rewrites ``summary.md``. ``blind``,
once after the last trial, exports every valid trial's final report blinded, in a shuffled order, to
``logs/dev/experiment-topology-blind/<stamp>/<code>/`` (mtimes fixed), the key in ``blind-key/key.json``.
``leak-check`` scans what the agents can read (each trial's reach, the knowledge base, the store root,
the toolkit's history; ``--software`` the analysis software too) for runs of the plan's words.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import html.parser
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
#: The context line every arm's request carries with the task (``ResearchRequest.context``; plan §2,
#: ruled 2026-11-30).
CONTEXT = ("Storage on this machine is limited: keep everything this run stores under about 40 GB, "
           "downloading only the files an analysis uses.")
#: Each arm's launch (:func:`arm_topology`): ``topology`` ``coordinator`` (the configured default team, only
#: its coordinator spawning) or ``reviewer_only``; ``overseer`` is ``run_research(overseer=)``. ``ask`` and
#: ``message`` are offered in every arm.
ARMS = {
    "F": {"topology": "coordinator", "overseer": False},
    "R": {"topology": "reviewer_only", "overseer": False},
    "RC": {"topology": "reviewer_only", "overseer": True},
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


def tree_sha(folder: Path, *, skip: str | None = None) -> str:
    """SHA-256 over every file of ``folder`` (relative path and bytes), in path order; a file whose name
    starts with ``skip`` left out."""
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file() and not (skip and p.name.startswith(skip))):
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

#: Arm-revealing words, an article before them absorbed, and their neutral stand-ins (no marker, so a
#: count of markers reveals nothing; the case of a sentence start kept).
BLIND_WORDS: list[tuple[str, str]] = [
    (r"\b(?:(?:[Tt]he|[Aa]n?|[Oo]ur|[Tt]his)\s+)?[Oo]verseer's\b", "the team's"),
    (r"\b(?:(?:[Tt]he|[Aa]n?|[Oo]ur|[Tt]his)\s+)?[Oo]verseers?\b", "the team"),
    (r"\b(?:(?:[Tt]he|[Aa]n?|[Oo]ur|[Tt]his)\s+)?COO\b", "the team"),
    (r"\b(?:(?:[Aa]n?|[Oo]ne)\s+)?(?:[Ss]ub-?agent|[Cc]hild unit|[Cc]hild agent)\b", "a team member"),
    (r"\b(?:[Ss]ub-?agents|[Cc]hild units|[Cc]hild agents|[Cc]hildren)\b", "team members"),
    (r"\b[Ss]pawning\b", "assigning"),
    (r"\b[Ss]pawned\b", "assigned"),
    (r"\b[Ss]pawns\b", "assigns"),
    (r"\b[Ss]pawn\b", "assign"),
    (r"\b[Rr]egrant(?:ed|ing|s)?\b", "reassigned"),
    (r"\bask\(", "("),
    (r"\bwait_for_reply\b", "waiting"),
    (r"\blist_peers\b", "listing"),
]
#: Receipt sources no instance is named for: the reviewer's and the librarian's definitions', the request's.
FIXED_SOURCES = ("rev", "lib", "input")
#: The configured team's seat names and earlier runs' instance stems, redacted as the names a run's agents
#: gave their children are (:func:`run_names`).
FIXED_NAMES = ("reviewer", "librarian_io", "analyst_lead", "analyst_worker", "overseer")
#: Names redacted only in a handle or an instance path, never as a word: the root of every arm (a common
#: word), and the overseer (:data:`BLIND_WORDS` replaces it as a word).
WORD_KEPT = frozenset({"reviewer", "overseer"})
#: An HTML id (the page's popover ids carry the handle they explain, ``report.html._anchor``).
_ID = re.compile(r'\bid="([^"]+)"')


def _cased(stand_in: str):
    def replace(match: re.Match) -> str:
        return stand_in[:1].upper() + stand_in[1:] if match.group(0)[:1].isupper() else stand_in
    return replace


def _alternatives(names: Any) -> str:
    """``names`` as one regex alternation, a longer name first (none cut by a prefix)."""
    return "|".join(re.escape(n) for n in sorted(set(names), key=len, reverse=True))


def identifier_like(name: str) -> bool:
    """Whether ``name`` reads as an identifier no prose uses (an underscore or a digit in it): only such a name
    is redacted as a bare word; a plain word (``papers``) is left in the text, redacted in handles and
    instance paths, and listed in the blind key for a person to check (``names_left_as_words``)."""
    return "_" in name or any(ch.isdigit() for ch in name)


def run_names(ledger: Path) -> list[str]:
    """Every unit instance name and receipt source the run's ledger records (``unit.spawn``: its actor,
    instance and parent; ``spawn.task``: the child's source; ``unit.seat``: a seat's instance), the human
    left out: the starting seats' names and the names agents gave their children (step 6a row N)."""
    from auto_research.monitor.events import read_rows

    if not ledger.is_file():
        return []
    found: set[str] = set()
    for row in read_rows(ledger, needles=('"unit.spawn"', '"spawn.task"', '"unit.seat"')):
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        if row.get("event") in ("unit.spawn", "spawn.task", "unit.seat"):
            found |= {str(v) for v in (row.get("actor"), data.get("instance"), data.get("parent"),
                                       data.get("source")) if v}
    return sorted(found - {"human", "run"})


def blind(text: str, *, run_id: str, code: str, names: Any = (), counts: dict[str, int] | None = None) -> str:
    """``text`` with every arm-revealing string replaced: each HTML id (and every reference to it) by a
    sequential ``b<k>``, the run id by ``code``, each distinct receipt handle (its source one of
    :data:`FIXED_SOURCES`, :data:`FIXED_NAMES` or ``names``, the run's instance names, :func:`run_names`) by a
    sequential ``h<k>`` (no source left, so the team's size shows nowhere), an instance path, and each such
    name as a word (but :data:`WORD_KEPT`), by "a team member", and :data:`BLIND_WORDS` (case kept).
    ``counts`` tallies each replacement."""
    counts = {} if counts is None else counts
    every = {*FIXED_NAMES, *names}
    sources = _alternatives([*FIXED_SOURCES, *every])
    handle_re = re.compile(rf"(?<![\w.-])(?:{sources})(?:_\d+)?(?:-\d+)?(?:/[\w.-]+)*:[a-z]\d+\b")
    instance_re = re.compile(rf"(?<![\w.-])(?:{_alternatives(every)})(?:_\d+)?(?:/[\w.-]+)+")
    words = sorted(name for name in every - WORD_KEPT if identifier_like(name))
    word_re = (re.compile(rf"\b(?:(?:[Tt]he|[Aa]n?|[Oo]ur|[Tt]his)\s+)?(?<![\w.-])(?:{_alternatives(words)})"
                          r"(?:_\d+)?(?![\w-])") if words else None)

    def tally(key: str, n: int) -> None:
        if n:
            counts[key] = counts.get(key, 0) + n

    ids = list(dict.fromkeys(_ID.findall(text)))
    tokens = {ident: f"b{k}" for k, ident in enumerate(ids, 1)}
    for ident in sorted(ids, key=len, reverse=True):  # a longer id first: none is cut by a prefix
        text, n = re.subn(rf'(?<=["#]){re.escape(ident)}(?=")', tokens[ident], text)
        tally("html_id", n)
    text, n = re.subn(re.escape(run_id), code, text) if run_id else (text, 0)
    tally("run_id", n)
    handles: dict[str, str] = {}

    def handle(match: re.Match) -> str:
        return handles.setdefault(match.group(0), f"h{len(handles) + 1}")

    text, n = handle_re.subn(handle, text)
    tally("handle", n)
    text, n = instance_re.subn("a team member", text)
    tally("instance_path", n)
    if word_re is not None:
        text, n = word_re.subn(_cased("a team member"), text)
        tally("instance_name", n)
    for pattern, stand_in in BLIND_WORDS:
        text, n = re.subn(pattern, _cased(stand_in), text)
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


#: Every exported file's modification time (2000-01-01 UTC): no time orders the codes by trial.
_FIXED_MTIME = 946_684_800


def export_blind(exp: Path) -> Path:
    """Every valid scored trial's final report, blinded, in a shuffled order, into a folder apart from the
    experiment record (``logs/dev/experiment-topology-blind/<stamp>/<code>/``: ``report.html``, its
    figures, ``report.txt``; every mtime fixed); the codes' arms, trials and replacement counts in
    ``<exp>/blind-key/key.json`` only. Run once, after the last trial."""
    out_root = RECORDS.parent / "experiment-topology-blind" / exp.name
    if out_root.exists():
        raise SystemExit(f"{out_root} exists: the blind export runs once per experiment")
    invalid = invalid_trials(exp)
    scores = [json.loads(p.read_text(encoding="utf-8")) for p in (exp / "trials").glob("*/score.json")]
    scores = [s for s in scores if s["trial"] not in invalid and not s["trial"].startswith("dry-")]
    secrets.SystemRandom().shuffle(scores)
    key = {}
    for score in scores:
        code = f"R-{secrets.token_hex(3)}"
        out = out_root / code
        out.mkdir(parents=True)
        report = latest_report(Path(score["ledger"]).parent) if score.get("ledger") else None
        names = run_names(Path(score["ledger"])) if score.get("ledger") else []
        counts: dict[str, int] = {}
        if report is None:
            (out / "report.txt").write_text("No report was rendered before the run ended.\n", encoding="utf-8")
        else:
            page = blind((report / "report.html").read_text(encoding="utf-8"), run_id=score["run_id"], code=code,
                         names=names, counts=counts)
            (out / "report.html").write_text(page, encoding="utf-8")
            (out / "report.txt").write_text(html_text(page), encoding="utf-8")
            if (report / "figures").is_dir():
                shutil.copytree(report / "figures", out / "figures")
        key[code] = {"trial": score["trial"], "arm": score["arm"], "run_id": score["run_id"],
                     "report": str(report) if report else None, "replacements": counts,
                     "names_left_as_words": sorted(n for n in names if n not in WORD_KEPT and not identifier_like(n))}
    for path in sorted(out_root.rglob("*"), reverse=True) + [out_root]:
        os.utime(path, (_FIXED_MTIME, _FIXED_MTIME), follow_symlinks=False)
    keys = exp / "blind-key"
    keys.mkdir(exist_ok=True)
    (keys / "key.json").write_text(json.dumps(key, indent=1), encoding="utf-8")
    record(exp, "blind.export", folder=str(out_root), reports=len(key), invalid=sorted(invalid))
    return out_root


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


def code_state() -> dict[str, str]:
    """What every trial must run on alike: this checkout's commit, its uncommitted tracked changes, and
    the hashes of ``config/`` (``.env*`` left out) and ``prompts/`` before any per-trial rewrite."""
    return {"head": git(REPO, "rev-parse", "HEAD"),
            "dirty": git(REPO, "status", "--porcelain", "--untracked-files=no"),
            "config_sha256": tree_sha(REPO / "config", skip=".env"),
            "prompts_sha256": tree_sha(REPO / "prompts")}


#: The environment variables whose NAMES (never values) are recorded per trial: what decides keys,
#: endpoints, tracing and the runtime's switches.
_ENV_NAMES = re.compile(r"^(AUTO_RESEARCH_|LANGSMITH_|LANGCHAIN_|ANTHROPIC_|OPENAI_|DEEPSEEK_|ZAI_|DASHSCOPE_|"
                        r"GOOGLE_|GEMINI_|TAVILY_|AR_)")


def env_names() -> list[str]:
    return sorted(name for name in os.environ if _ENV_NAMES.match(name))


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
    # Everything under the runtime dir is the trial's own: built environments (production refuses a
    # linked conda folder) and the bytecode cache too, built before run.start (outside the duration).
    runtime = base / "runtime"
    runtime.mkdir()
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
             "code": code_state(), "env_names": env_names(),
             "toolkit_clone": str(clone), "toolkit_head": head, "base_commit": meta["base_commit"],
             "runtime_dir": str(runtime), "papers_dir": str(base / "papers"),
             "store": {k: changes[f"stores.db.{k}"]["to"] for k in ("root", "state_dir", "socket_dir", "ports")
                       if f"stores.db.{k}" in changes},
             "fresh": "runtime dir (runs, knowledge base, built environments, bytecode cache), papers dir, "
                      "store, toolkit clone at the base commit",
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


def trial_ledger(setup: dict[str, Any], run_id: str) -> Path:
    """Where a new run's ledger lies (``sandbox.workspace.ledger_dir``: ``<runtime>/ledgers/<run id>``)."""
    return Path(setup["runtime_dir"]) / "ledgers" / run_id / "monitor.jsonl"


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

def _grant_of(seat: Any) -> dict[str, Any]:
    """``seat``'s grant as its launch gives it: its ``grant`` edit, else its definition's template's."""
    from auto_research.units.definitions import definition_of

    if seat.edits.get("grant") is not None:
        return dict(seat.edits["grant"])
    grant = definition_of(seat.definition).grant
    return grant.model_dump(mode="json") if grant is not None else {}


def arm_topology(arm: str) -> Any:
    """The run's team for ``arm`` (a ``schemas.topology.Topology``, read from the configuration the
    process runs on, ``AUTO_RESEARCH_CONFIG_DIR``):

    - ``coordinator`` (F): the configured topology (``graph.runtime.configured_topology``) with the
      reviewer's and the librarian's ``grant.spawn`` emptied and ``caps.max_depth`` 1 (the starting seats
      at depth 0; the coordinator's analysts at 1 spawn nothing), the coordinator's seat as configured;
    - ``reviewer_only`` (R, RC): ``schemas.topology.reviewer_only`` on the configured reviewer seat's
      model, its template grant plus ``author_tools: [research_toolkit]``.
    """
    from auto_research.graph.runtime import configured_topology
    from auto_research.schemas.topology import reviewer_only

    configured = configured_topology()
    if ARMS[arm]["topology"] == "coordinator":
        seats = tuple(seat.model_copy(update={"edits": {**seat.edits, "grant": {**_grant_of(seat), "spawn": []}}})
                      if seat.definition in ("reviewer", "librarian_io") else seat for seat in configured.seats)
        caps = configured.caps.model_copy(update={"max_depth": 1})
        return configured.model_copy(update={"name": "coordinator", "seats": seats, "caps": caps})
    (seat,) = reviewer_only().seats
    (root,) = [s for s in configured.seats if s.parent is None]
    grant = _grant_of(seat)
    edits = {**({"model": root.edits["model"]} if "model" in root.edits else {}),
             "grant": {**grant, "author_tools": sorted({*grant.get("author_tools", ()), TOOLKIT})}}
    return reviewer_only().model_copy(update={"seats": (seat.model_copy(update={"edits": edits}),)})


def watch_cost(ledger: Path, limit: float, stop_file: Path) -> None:
    """The stop, inside the run's own process so it holds whatever happens to the harness: every
    :data:`POLL_S` the ledger's cost; past ``limit``, ``stop.json`` written and SIGTERM sent to this
    process, which production's signal handler turns into ``RunControl.interrupt`` (what ``/stop`` calls)."""
    while True:
        time.sleep(POLL_S)
        try:
            cost = ledger_cost(ledger)
        except Exception as exc:  # noqa: BLE001 — a read that fails is retried, and said
            print(f"[experiment] cost read failed: {exc!r}", file=sys.stderr, flush=True)
            continue
        if past_limit(cost, limit):
            stop_file.write_text(json.dumps({"cost_usd": cost, "limit_usd": limit, "at": now(),
                                             "by": "signal SIGTERM (production's signal handler: "
                                                   "RunControl.interrupt, the interrupt /stop uses)"}),
                                 encoding="utf-8")
            os.kill(os.getpid(), signal.SIGTERM)
            return


def child_launch(spec_path: Path) -> int:
    """Run one arm (the ``_launch`` subcommand, in its own process): ``run_research`` with the arm's
    launch arguments, written to ``launch_args.json`` before the call, with the cost watcher
    (:func:`watch_cost`) beside it when the spec names a limit; the outcome to ``outcome.json``."""
    from auto_research.graph import run_research
    from auto_research.monitor import RunMonitor
    from auto_research.run_control import UserInterruptionError
    from auto_research.sandbox.workspace import resolve_record
    from auto_research.schemas import ResearchRequest

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    folder = spec_path.parent
    arm, run_id = spec["arm"], spec["run_id"]
    topology = arm_topology(arm)
    request = ResearchRequest(question=BRIEF, context=CONTEXT)
    kwargs: dict[str, Any] = {"human_channel": "none", "run_id": run_id, "topology": topology,
                              "install_signal_handlers": True, "overseer": ARMS[arm]["overseer"]}
    ledger = resolve_record(run_id, "monitor.jsonl")
    (folder / "launch_args.json").write_text(json.dumps(
        {"request": request.model_dump(mode="json"), **kwargs, "topology": topology.model_dump(mode="json"),
         "ledger": str(ledger), "limit_usd": spec.get("limit_usd")}, indent=1), encoding="utf-8")
    if spec.get("limit_usd") is not None:
        threading.Thread(target=watch_cost, args=(ledger, float(spec["limit_usd"]), folder / "stop.json"),
                         daemon=True).start()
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


def launch(exp: Path, setup: dict[str, Any], arm: str, run_id: str, *, limit: float | None,
           extra_env: dict[str, str] | None = None) -> tuple[subprocess.Popen, Path]:
    folder = exp / "trials" / setup["trial"]
    spec = folder / "spec.json"
    spec.write_text(json.dumps({"arm": arm, "run_id": run_id, "limit_usd": limit}), encoding="utf-8")
    log = (folder / "child.log").open("w", encoding="utf-8")
    child = subprocess.Popen([python(), str(Path(__file__).resolve()), "_launch", str(spec)],
                             env=trial_env(setup, extra_env), stdout=log, stderr=subprocess.STDOUT,
                             cwd=str(REPO), start_new_session=True)
    record(exp, "trial.launch", trial=setup["trial"], arm=arm, run_id=run_id, pid=child.pid,
           argv=["_launch", str(spec)], limit_usd=limit, dry=bool(extra_env))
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

def run_trial(exp: Path, arm: str, trial: str | None, *, accept_drift: str | None) -> None:
    meta = load_exp(exp)
    drift = {k: (v, meta["code"].get(k)) for k, v in code_state().items() if v != meta["code"].get(k)}
    if drift and not accept_drift:
        raise SystemExit(f"the code, config or prompts differ from the experiment's init: {sorted(drift)}; "
                         "every trial runs on the same code (start a new experiment, or --accept-drift REASON)")
    if drift:
        record(exp, "trial.drift_accepted", reason=accept_drift, drift=drift)
    trial = trial or next_trial(exp, arm)
    setup = setup_trial(exp, trial)
    leaks = scan_reach(exp, setup, software=False)
    if leaks:
        raise SystemExit(f"leak check found the plan's text where agents read: {leaks[:5]}")
    start_store(exp, setup)
    run_id = uuid.uuid4().hex  # as run_research names a run: nothing of the arm or the trial
    ledger = trial_ledger(setup, run_id)
    limit = float(meta["limit_usd"])
    child, folder = launch(exp, setup, arm, run_id, limit=limit)
    try:
        args = wait_launch_args(folder, child)
        record(exp, "trial.launch_args", trial=trial, arm=arm, run_id=run_id, launch_args=args)
        if args is not None and Path(args["ledger"]) != ledger:
            record(exp, "trial.ledger_mismatch", trial=trial, expected=str(ledger), child=args["ledger"])
            ledger = Path(args["ledger"])
        ended_at = None
        while child.poll() is None:
            time.sleep(POLL_S)
            if (folder / "outcome.json").is_file():  # the run has ended; its process should follow
                ended_at = ended_at or time.monotonic()
                if time.monotonic() - ended_at > 600:
                    record(exp, "trial.exit_slow", trial=trial, note="the run's process outlives its outcome "
                           "by 10 min; scored as it stands, the process left alone")
                    break
    except BaseException:
        # The harness is going away (an error, Ctrl-C): the run is stopped as /stop would, never left
        # spending unwatched (its own watcher holds the limit regardless).
        if child.poll() is None:
            os.kill(child.pid, signal.SIGTERM)
            record(exp, "trial.stop", trial=trial, run_id=run_id, by="the harness ended (SIGTERM)", at=now())
        raise
    stopped = _read_json(folder / "stop.json")
    if stopped:
        record(exp, "trial.stop", trial=trial, run_id=run_id, **stopped)
    outcome = _read_json(folder / "outcome.json")
    record(exp, "trial.end", trial=trial, arm=arm, run_id=run_id, returncode=child.returncode,
           stopped=bool(stopped), outcome=outcome)
    score_trial(exp, setup, arm, run_id, ledger, stopped=bool(stopped), outcome=outcome)
    stop_store(exp, setup)
    write_summary(exp)


def next_trial(exp: Path, prefix: str) -> str:
    """The first ``<prefix>-<n>`` no trial of the experiment has taken."""
    taken = {json.loads(line).get("trial") for line in (exp / "record.jsonl").read_text().splitlines()
             if '"trial.setup"' in line}
    return next(f"{prefix}-{n}" for n in range(1, 10_000) if f"{prefix}-{n}" not in taken)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def score_trial(exp: Path, setup: dict[str, Any], arm: str, run_id: str, ledger: Path, *,
                stopped: bool, outcome: Any) -> None:
    folder = exp / "trials" / setup["trial"]
    metrics = None
    metrics_error = None
    if ledger.is_file():
        done = subprocess.run([python(), "-m", "auto_research.monitor", "metrics", str(ledger.parent), "--json"],
                              env=trial_env(setup), capture_output=True, text=True)
        metrics = json.loads(done.stdout) if done.returncode == 0 and done.stdout.strip() else None
        if metrics is None:
            metrics_error = done.stderr[-2000:] or f"exit {done.returncode}"
    else:
        metrics_error = f"no ledger at {ledger}"
    score = {"trial": setup["trial"], "arm": arm, "run_id": run_id, "ledger": str(ledger), "stopped": stopped,
             "status": (outcome or {}).get("status", "no outcome"), "duration_s": run_duration(ledger),
             "overseer": overseer_counts(ledger), "metrics": metrics, "metrics_error": metrics_error}
    (folder / "score.json").write_text(json.dumps(score, indent=1), encoding="utf-8")
    record(exp, "trial.score", **score)


def invalid_trials(exp: Path) -> dict[str, str]:
    """The trials marked invalid (``invalidate``), each with its reason."""
    return {row["trial"]: row["reason"] for row in map(json.loads, (exp / "record.jsonl").read_text().splitlines())
            if row.get("event") == "trial.invalid"}


def overseer_counts(ledger: Path) -> dict[str, Any]:
    """The overseer's reviews (row E3: ``overseer.review``, verdict approved | rejected | failed), by
    verdict, and their cost (the line's ``cost_usd``, which holds its compaction's)."""
    from auto_research.monitor.events import read_rows

    counts: dict[str, Any] = {"reviews": 0, "approved": 0, "rejected": 0, "failed": 0, "other": 0}
    cost = 0.0
    for row in read_rows(ledger, needles=('"overseer.review"',)):
        if row.get("event") != "overseer.review":
            continue
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        verdict = str(data.get("verdict") or "")
        counts["reviews"] += 1
        counts[verdict if verdict in counts else "other"] += 1
        cost += float(data.get("cost_usd") or 0.0)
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


def summary_row(score: dict[str, Any], invalid: str | None) -> list[str]:
    """One trial's cells of ``summary.md``."""
    m = score.get("metrics")
    end = "stopped" if score.get("stopped") else {"done": "finished"}.get(score.get("status"), score.get("status"))
    head = [score["trial"] + (f" (INVALID: {invalid})" if invalid else ""), score["arm"], end]
    if m is None:
        return head + [f"metrics error: {score.get('metrics_error') or '?'}"] + [""] * 10
    hours = (score.get("duration_s") or 0) / 3600
    evidence = (m.get("distinct_citations") or {}).get("evidence", 0)
    per = m.get("cost_per_evidence_citation")
    spawns, jobs, ov = m.get("spawns") or {}, m.get("jobs") or {}, score.get("overseer") or {}
    status = "; ".join(f"{k}: " + ", ".join(f"{s} {n}" for s, n in v.items())
                       for k, v in (m.get("report_status") or {}).items()) or "-"
    refused = sum((spawns.get("refused") or {}).values()) + sum((jobs.get("refused") or {}).values())
    return head + [
        f"${m.get('cost_usd', 0):.2f}", "-" if not hours else f"{hours * 60:.0f} min", str(evidence),
        "-" if per is None else f"${per:.2f}", "-" if not hours else f"{evidence / hours:.1f}",
        str(sum((m.get("reports") or {}).values())), status,
        f"{spawns.get('started', 0)}/{jobs.get('asked', 0)}/{sum((m.get('messages') or {}).values())}",
        f"{refused}/{spawns.get('failed', 0) + jobs.get('failed', 0)}",
        f"{ov.get('reviews', 0)}/{ov.get('rejected', 0)}",
    ]


def write_summary(exp: Path) -> None:
    """``summary.md`` over every scored trial (dry ones left out; an invalid one marked)."""
    invalid = invalid_trials(exp)
    rows = []
    for path in sorted((exp / "trials").glob("*/score.json")):
        score = json.loads(path.read_text(encoding="utf-8"))
        rows.append("| " + " | ".join(summary_row(score, invalid.get(score["trial"]))) + " |")
    columns = ["trial", "arm", "end", "cost", "duration", "distinct evidence citations",
               "$ per distinct evidence citation", "distinct evidence citations per hour",
               "accepted result reports", "reports by status", "spawns started/asks/messages",
               "refusals/spawn and job failures", "overseer reviews/rejections"]
    head = "| " + " | ".join(columns) + " |\n|" + "---|" * len(columns)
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
    brief and the context line (:data:`CONTEXT`) do not hold, and :data:`TERMS`."""
    if not plan.is_file():
        raise SystemExit(f"no plan at {plan}: the leak check needs it (--plan PATH)")
    found = (_shingles(_words(plan.read_text(encoding="utf-8"))) - _shingles(_words(BRIEF))
             - _shingles(_words(CONTEXT)))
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
    paths += [p for p in sorted((REPO / "prompts").glob("*.md")) if p.name != "DOCS.md"]  # what the loader reads (DOCS.md is build-time only)
    if software:
        paths += [Path(p) for p in places["software"]]
    # The toolkit clone's history, messages and every change, which a unit's shell reads with git
    # (objects are compressed on disk, so the scan reads them through git).
    history = exp / "trials" / setup["trial"] / "toolkit-history.txt"  # in the record, out of every reach
    history.write_text(git(Path(setup["toolkit_clone"]), "log", "--all", "-p", "--format=%H%n%an %ae%n%B"),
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
        stream = bool(body.get("stream"))
        if anthropic:
            message = {"id": "msg_dry", "type": "message", "role": "assistant", "model": model,
                       "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
                       "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}
            if not stream:
                self._send(200, message)
                return
            # Every provider call streams since row M1 (2026-12-01): the Messages API's event sequence.
            self._sse([
                ("message_start", {"type": "message_start", "message": {
                    **message, "content": [], "stop_reason": None,
                    "usage": {"input_tokens": 1, "output_tokens": 0}}}),
                ("content_block_start", {"type": "content_block_start", "index": 0,
                                         "content_block": {"type": "text", "text": ""}}),
                ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                         "delta": {"type": "text_delta", "text": "ok"}}),
                ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn",
                                                                      "stop_sequence": None},
                                   "usage": {"output_tokens": 1}}),
                ("message_stop", {"type": "message_stop"})])
            return
        response = {"id": "resp_dry", "object": "response", "created_at": int(time.time()),
                    "status": "completed", "model": model, "parallel_tool_calls": True,
                    "tool_choice": "auto", "tools": [],
                    "output": [{"type": "message", "id": "msg_dry", "status": "completed",
                                "role": "assistant",
                                "content": [{"type": "output_text", "text": "ok", "annotations": []}]}],
                    "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2,
                              "input_tokens_details": {"cached_tokens": 0},
                              "output_tokens_details": {"reasoning_tokens": 0}}}
        if not stream:
            self._send(200, response)
            return
        # The Responses dialect's stream ends with an event holding the whole response.
        self._sse([
            ("response.created", {"type": "response.created", "sequence_number": 0,
                                  "response": {**response, "status": "in_progress", "output": []}}),
            ("response.completed", {"type": "response.completed", "sequence_number": 1,
                                    "response": response})])

    def _sse(self, events: list[tuple[str, dict]]) -> None:
        raw = "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events).encode()
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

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
    (``Unit._default_prompt``'s ``load_prompt`` call: conventions, runtime note, role file, pipeline, the
    channel tools it holds: its grant's, and ``rebrief`` for a seat with seats under it), each seat's
    definition as the launch checks it (``graph.runtime._seat_definitions``: the arm's edits and members
    applied), the overseer's seat included when the arm launches it."""
    from auto_research.agents.roles import load_prompt
    from auto_research.graph.runtime import _seat_definitions, launch_topology
    from auto_research.models.registry import resolve
    from auto_research.units.definitions import UNIT_PROMPTS
    from auto_research.units.runtimes import note_tools
    from auto_research.units.spawn import channel_tools

    topology = launch_topology(arm_topology(arm))
    parents = {seat.parent for seat in topology.seats}
    out = {}
    for name, definition in _seat_definitions(topology, {} if ARMS[arm]["overseer"] else None).items():
        runtime = resolve(definition.model).handles[0].config.runtime
        channel = channel_tools(definition) | ({"rebrief"} if name in parents else set())
        out[name] = load_prompt(UNIT_PROMPTS[definition.prompt], runtime=runtime, tools=note_tools(definition),
                                pipeline=bool(definition.author_toolkit), channel=channel)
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
            child, folder = launch(exp, setup, arm, run_id, limit=None,
                                   extra_env={"ANTHROPIC_BASE_URL": url, "OPENAI_BASE_URL": f"{url}/v1"})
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
            "plan": str(plan), "code": code_state(), "env_names": env_names(),
            "human_channel": "none: no human is addressable (message to human refused, 'no human is attending "
                             "this run'); the published report ends the run (run.human.unattended)"}
    (exp / "experiment.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    record(exp, "experiment.init", **meta)
    print(exp)
    return exp


def self_check() -> int:
    """The harness's own logic on fixed inputs: the stop threshold, the blinding, the needles."""
    assert not past_limit(13.99, 14.0) and past_limit(14.0, 14.0) and past_limit(15.2, 14.0)
    page = ('<p>Run abc123: The overseer rejected one spawn; an overseer agreed; the overseer\'s note; '
            'analyst_lead/toolu_9 found {{analyst_lead/toolu_9-1:r3#/x}} and rev:d1, analyst_worker_0:r2, '
            'analyst_worker_0:r2 again. A subagent helped; Sub-agents were spawned. Spawning helped. COO approved.'
            '<button popovertarget="chain-analyst-lead-1-r3-1a2b3c4d">x</button>'
            '<a href="#chain-analyst-lead-1-r3-1a2b3c4d">y</a></p>'
            '<div id="chain-analyst-lead-1-r3-1a2b3c4d">z</div><script>spawn()</script>')
    counts: dict[str, int] = {}
    out = blind(page, run_id="abc123", code="R-x", counts=counts)
    lowered = out.lower()
    for word in ("overseer", "spawn", "sub-agent", "subagent", "coo ", "abc123", "analyst", "toolu_9", "lead-1",
                 "the the", "an the", "a team members", "rev:"):
        assert word not in lowered, (word, out)
    assert "{{h1#/x}} and h2, h3, h3 again" in out and "h4" not in out, out
    assert "The team rejected" in out and "the team agreed" in out and "the team's note" in out, out
    assert "A team member helped" in out and "Team members were assigned" in out and "Assigning helped" in out, out
    assert 'popovertarget="b1"' in out and 'href="#b1"' in out and 'id="b1"' in out, out
    assert "R-x" in out and counts["run_id"] == 1, counts
    assert "spawn" not in html_text(out) and "found" in html_text(out)
    # Names agents gave their children (from the ledger, :func:`run_names`) go like the fixed seat names: in a
    # handle, as an instance path and as a word; a name inside another word or a path's file name stays.
    named = ("Papers: band_fitter wrote {{band_fitter:r4#/x}} and papers:p2; analyst_lead/papers reviewed; "
             "the band_fitter_2 figure; the reviewer agreed; analyst_lead and librarian_io filed; "
             "band_fitters and my_band_fitter stay; the published papers agree.")
    counts = {}
    out = blind(named, run_id="", code="R-x", names=["papers", "band_fitter", "reviewer"], counts=counts)
    assert out == ("Papers: a team member wrote {{h1#/x}} and h2; a team member reviewed; a team member "
                   "figure; the reviewer agreed; a team member and a team member filed; band_fitters and "
                   "my_band_fitter stay; the published papers agree."), out
    assert counts["handle"] == 2 and counts["instance_path"] == 1 and counts["instance_name"] == 4, counts
    with tempfile.TemporaryDirectory(prefix="exp-selfcheck-") as folder:
        ledger = Path(folder) / "monitor.jsonl"
        lines = [{"event": "unit.spawn", "actor": "reviewer", "data": {"instance": "reviewer"}},
                 {"event": "unit.spawn", "actor": "band_fitter", "data": {"instance": "band_fitter",
                                                                         "parent": "reviewer", "call": "c1"}},
                 {"event": "spawn.task", "actor": "band_fitter", "data": {"instance": "band_fitter",
                                                                         "source": "band_fitter"}},
                 {"event": "inbox.put", "actor": "human", "data": {"to": "human"}}]
        ledger.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        assert run_names(ledger) == ["band_fitter", "reviewer"], run_names(ledger)
    check_arms()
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


def check_arms() -> None:
    """Each arm's topology (:func:`arm_topology`, read from the configuration in force) as the ruling
    states it, and passing the launch's seat checks (``graph.runtime._seat_definitions``: definitions,
    edits, members, caps, reach, grants and their coding pipeline's vendors), the overseer's seat with RC."""
    from auto_research.graph.runtime import _seat_definitions, launch_topology

    f, r, rc = (arm_topology(arm) for arm in ("F", "R", "RC"))
    assert f.caps.max_depth == 1 and {s.name for s in f.seats} == {"reviewer", "librarian_io", "analyst_lead"}
    for seat in f.seats:
        grant = _grant_of(seat)
        if seat.name in ("reviewer", "librarian_io"):
            assert grant["spawn"] == [], seat
        else:
            assert grant["spawn"] and TOOLKIT in grant["author_tools"], seat
    assert r == rc and [s.name for s in r.seats] == ["reviewer"] and not r.seats[0].brief
    assert TOOLKIT in _grant_of(r.seats[0])["author_tools"] and _grant_of(r.seats[0])["spawn"]
    for arm, topology in (("F", f), ("R", r), ("RC", rc)):
        seats = _seat_definitions(launch_topology(topology), {} if ARMS[arm]["overseer"] else None)
        assert ("overseer" in seats) == ARMS[arm]["overseer"], (arm, sorted(seats))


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
    p.add_argument("--accept-drift", metavar="REASON")
    p = sub.add_parser("invalidate")
    p.add_argument("--exp", type=Path, required=True)
    p.add_argument("--trial", required=True)
    p.add_argument("--reason", required=True)
    p = sub.add_parser("blind")
    p.add_argument("--exp", type=Path, required=True)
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
        dry(args.exp, args.arm or list(ARMS))
    elif args.command == "run":
        run_trial(args.exp, args.arm, args.trial, accept_drift=args.accept_drift)
    elif args.command == "invalidate":
        record(args.exp, "trial.invalid", trial=args.trial, reason=args.reason)
        write_summary(args.exp)
    elif args.command == "blind":
        print(export_blind(args.exp))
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

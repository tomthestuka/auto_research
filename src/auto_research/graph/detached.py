"""Detached (nohup-style) research runs — survive a killed kernel, reconnect by re-running.

`run_research_nohup` spawns the real pipeline (`python -m auto_research`) as a **detached**
child in its own session, then tails its on-disk ledger and reconstructs a `ResearchRun`.
A killed kernel (e.g. logout) does not kill the detached child; re-running the same call
reconnects to the surviving/finished run via a **deterministic `run_id`** (`sha256` of the
request). `run_research` itself is unchanged — everything here is additive.

On-disk contract (step 6b row L: one liveness fact, one end marker), beside the run's workspace
`run_dir(run_id)`, in its record folder:
- `run.lock`     — held by the run's process for its whole life (`auto_research.run_lock`): liveness.
- `monitor.jsonl`— the run's ledger; its last line `run.end {status}` marks a run that ended, and
  `run.finish` carries the root's verdict, the final state and the report paths.
- `backend.log`  — the child's stdout/stderr.

Liveness is the kernel's lock, never log freshness — a long silent reduction must not be misjudged
dead. Output is always reconstructed from the ledger; a dead run raises `RunDied` with the partial,
never a silent relaunch. The launcher returns once its backend holds the run's lock (or raises
`RunDied` when the backend exits first), so no reader sees a launched run as absent.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from auto_research.monitor import MonitorEvent, RunMonitor, write_stream_event
from auto_research.monitor.events import RUN_END, ledger_end, read_rows
from auto_research.run_control import UserInterruptionError
from auto_research.sandbox.workspace import run_dir
from auto_research.schemas import ResearchRequest
from auto_research.schemas.report import ResearchReport
from auto_research.schemas.review import ReviewerReport
from auto_research.graph.runtime import ResearchRun

_DEFAULT_POLL_S = 5.0
_MONITOR_JSONL = "monitor.jsonl"
_BACKEND_LOG = "backend.log"


def _record(run_directory: Path, name: str) -> Path:
    """Where one of this run's RECORD files lives (`workspace.ledger_dir`, or the legacy path).

    `run_dir(run_id)` ends in the run id, so the directory names its own run and no extra
    argument has to be threaded through the module. Opening for append through the same
    resolver is deliberate: a run that started under the old layout keeps appending where its
    earlier lines already are.
    """
    from auto_research.sandbox.workspace import record_beside

    return record_beside(run_directory, name)
_RUN_ID_RE = re.compile(r"[A-Za-z0-9_-]+")


class RunDied(RuntimeError):
    """A detached run ended without a usable result — its process died mid-run, or the
    pipeline raised. Carries the ``run_id``, a ``reason``, the ``log_path``, and the
    reconstructed ``partial`` monitor markdown so the caller can see how far it got. Honest
    surfacing, never a silent relaunch (§9.6)."""

    def __init__(self, run_id: str, reason: str, *, log_path: Path | None = None, partial: str = ""):
        self.run_id = run_id
        self.reason = reason
        self.log_path = log_path
        self.partial = partial
        suffix = f" (log: {log_path})" if log_path else ""
        super().__init__(f"detached run {run_id} died: {reason}{suffix}")


def _normalize_request(request: ResearchRequest | str) -> ResearchRequest:
    return ResearchRequest(question=request) if isinstance(request, str) else request


def resolve_run_id(request: ResearchRequest | str, run_id: str = "auto", *, topology: Any = None) -> str:
    """``'auto'`` → ``sha256`` of the normalized request and the run's topology as the launch reads it
    (its canonical hash, ``graph.router.topology_sha256``; ``None``: the configuration's), so re-running
    the same call reconnects and another team starts its own run (main's ruling S1-8); any other string
    → a path-safe named run (validated — it becomes a directory name)."""
    if run_id == "auto":
        from auto_research.graph.router import topology_sha256
        from auto_research.graph.runtime import launch_topology

        key = _normalize_request(request).model_dump_json() + "\n" + topology_sha256(launch_topology(topology))
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
    return check_run_id(run_id)


def check_run_id(run_id: str) -> str:
    """``run_id`` when it is path-safe (``[A-Za-z0-9_-]+``: it becomes a directory name), else ``ValueError``
    naming the rule: the rule :func:`resolve_run_id` holds a named run to."""
    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        raise ValueError(f"run_id must be 'auto' or path-safe [A-Za-z0-9_-]+, got {run_id!r}")
    return run_id


def _proc_create_time(pid: int) -> int | None:
    """Linux ``/proc/<pid>/stat`` start-time (clock ticks since boot), or ``None`` if the
    process is gone **or a zombie**. A zombie is dead for every purpose here — a backend
    that died at preflight lingers as one until the spawning kernel reaps it, and it must
    not block ``overwrite=True`` or read as alive. Paired with the recorded value the
    start-time makes liveness PID-reuse-safe."""
    try:
        data = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    try:
        # comm (field 2) is parenthesized and may contain spaces/parens — split on the LAST
        # ')'. In the remainder rhs[0] is field 3 (state), so field 22 (starttime) is rhs[19].
        rhs = data.rsplit(")", 1)[1].split()
        if rhs[0] == "Z":
            return None
        return int(rhs[19])
    except (IndexError, ValueError):
        return None


def is_run_alive(run_directory: Path) -> bool:
    """True while the run's process holds its lock (``run_lock.held_at``; the kernel's answer, so a long,
    silent reduction stays alive and a killed process is dead at once)."""
    from auto_research import run_lock

    return run_lock.held_at(run_lock.lock_beside(run_directory))


def _ledger_rows(run_directory: Path) -> list[dict]:
    """The run's ledger rows up to its last complete line ([] without a ledger)."""
    jsonl = _record(run_directory, _MONITOR_JSONL)
    if not jsonl.is_file():
        return []
    return list(read_rows(jsonl, end=ledger_end(jsonl)))


def _ended(rows: list[dict]) -> bool:
    """Whether the ledger ends with the run's end marker (``monitor.events.RUN_END``, its last line)."""
    return bool(rows) and rows[-1].get("event") == RUN_END


def run_status(run_directory: Path) -> str:
    """One of ``'alive'`` (its process holds the run's lock), ``'done'`` (else its ledger ends with
    ``run.end``), ``'dead'`` (a ledger that does not), ``'absent'`` (no ledger).

    The lock is read first: a resumed run holds it before it writes, so a ledger still ending with its
    previous ``run.end`` reads alive, and a run that wrote its ``run.end`` reads done once its process
    is gone."""
    if is_run_alive(run_directory):
        return "alive"
    jsonl = _record(run_directory, _MONITOR_JSONL)
    if not jsonl.is_file():
        return "absent"
    return "done" if _ends_with_run_end(jsonl) else "dead"


#: How far back from the ledger's end a status read looks for its last line (a ``run.end`` line is short).
_TAIL_BYTES = 65536


def _ends_with_run_end(jsonl: Path) -> bool:
    """Whether the ledger's last complete line is ``run.end``, reading only its tail (a long ledger is
    polled every second): a line cut at the window's start is skipped, and a ``run.end`` line is far
    shorter than the window."""
    end = ledger_end(jsonl)
    return _ended(list(read_rows(jsonl, start=max(0, end - _TAIL_BYTES), end=end)))


def jsonable(value: Any) -> Any:
    """`json.dumps(default=...)` helper: Pydantic models → JSON dict, Paths → str."""
    from pydantic import BaseModel

    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Path):
        return str(value)
    return str(value)


def _partial(run_directory: Path) -> tuple[str, Path | None]:
    """Reconstruct the monitor markdown so far (for a RunDied), plus the backend log path.

    The end-of-run digest leads it: a run that was hard-killed never recorded a ``run.summary``
    event, so it is derived here from the JSONL — a died run still reports what it spent and how
    far it got, on the same block a finished run ends with."""
    jsonl = _record(run_directory, _MONITOR_JSONL)
    log = _record(run_directory, _BACKEND_LOG)
    log_path = log if log.exists() else None
    if jsonl.exists():
        try:
            from auto_research.monitor.summary import render_run_summary, summarize_jsonl

            digest = f"```\n{render_run_summary(summarize_jsonl(jsonl))}```\n\n"
            return digest + RunMonitor.from_jsonl(jsonl).render_markdown(grouped=True), log_path
        except Exception:  # noqa: BLE001 — a partial/corrupt ledger must not mask the death
            pass
    return "", log_path


def run_outcome(run_directory: Path) -> dict[str, Any] | None:
    """How the run ended, from its ledger alone: its deciding ``run.end`` (the last whose status is not
    ``refused``: a refused resume leaves the run as it was), as ``{status, error, ...}`` with the
    ``run.finish`` before it merged in (``verdict``, ``final_state``, the report paths) for a finished one;
    ``{status: "refused", error}`` when every end was refused (a launch refused before it ran); ``None``
    when the ledger records no end."""
    rows = _ledger_rows(run_directory)
    ends = [(index, row.get("data") or {}) for index, row in enumerate(rows) if row.get("event") == RUN_END]
    decided = [(index, end) for index, end in ends if end.get("status") != "refused"]
    if not decided:
        return {"status": "refused", "error": ends[-1][1].get("error")} if ends else None
    index, end = decided[-1]
    outcome: dict[str, Any] = {"status": end.get("status"), "error": end.get("error")}
    if end.get("status") == "stopped" and not outcome["error"]:
        outcome["error"] = next(((row.get("data") or {}).get("reason") for row in reversed(rows[:index])
                                 if row.get("event") == "run.interrupted"), None)
    if end.get("status") == "finished":
        finish = next((row.get("data") or {} for row in reversed(rows[:index]) if row.get("event") == "run.finish"),
                      {})
        outcome = {**finish, **outcome}
    return outcome


def reconstruct_run(request: ResearchRequest | str, run_directory: Path, run_id: str) -> ResearchRun:
    """Rebuild a `ResearchRun` from the run's ledger (:func:`run_outcome`). Raises `UserInterruptionError`
    for a stopped run, `RunDied` for a failed one or a launch refused before it ran."""
    outcome = run_outcome(run_directory) or {"status": "failed", "error": "the run recorded no end"}
    jsonl = _record(run_directory, _MONITOR_JSONL)
    if outcome["status"] == "stopped":
        # A human stop is not a death: the backend cleaned up and exited on purpose, so the
        # detached caller sees the same exception an in-process run raises rather than `RunDied`.
        raise UserInterruptionError(outcome.get("error") or "the run was interrupted",
                                    artifacts={"run_dir": str(run_directory), "ledger": str(jsonl)})
    if outcome["status"] != "finished" or not outcome.get("verdict"):
        partial, log = _partial(run_directory)
        reason = outcome.get("error") or "pipeline reported failure"
        if outcome["status"] == "refused":
            reason = f"the launch was refused: {reason}"
        raise RunDied(run_id, reason, log_path=log, partial=partial)
    finish = outcome
    monitor = RunMonitor.from_jsonl(jsonl)
    report_jsonl = finish.get("report_jsonl")
    research_report = None
    if report_jsonl and Path(report_jsonl).exists():
        research_report = ResearchReport.model_validate_json(
            Path(report_jsonl).read_text(encoding="utf-8")
        )
    return ResearchRun(
        request=_normalize_request(request),
        verdict=_root_report_model(jsonl).model_validate(finish["verdict"]),
        final_state=finish.get("final_state") or {},
        monitor=monitor,
        research_report=research_report,
        report_jsonl=Path(report_jsonl) if report_jsonl else None,
        report_latex=Path(finish["report_latex"]) if finish.get("report_latex") else None,
        report_pdf=Path(finish["report_pdf"]) if finish.get("report_pdf") else None,
        report_html=Path(finish["report_html"]) if finish.get("report_html") else None,
    )


def _root_report_model(ledger: Path) -> type:
    """The class of the report the run's root files (review S1 2): read from the topology its
    ``run.start`` recorded (the root seat's ``report`` edit, else its definition's); the reviewer's when
    the ledger names none (a run whose root is the default topology's reviewer)."""
    from auto_research.graph.router import recorded_launch
    from auto_research.monitor.events import read_rows
    from auto_research.units.definitions import REPORTS, definition_of

    try:
        launched = recorded_launch(read_rows(ledger)) if ledger.exists() else None
        seats = ((launched or {}).get("topology") or {}).get("seats") or ()
        root = next(seat for seat in seats if seat.get("parent") is None)
        kind = (root.get("edits") or {}).get("report") or definition_of(root["definition"]).report
        return REPORTS[kind].model
    except Exception:  # noqa: BLE001 — a ledger that does not name its root reads as the default's
        return ReviewerReport


def topology_file(run_directory: Path, topology: Any) -> Any:
    """The topology as the backend's ``--topology`` takes it: a topology given as data (a ``Topology`` or
    its mapping) written to a file of its own beside the run's records (review S1 10: the CLI reads a
    path), its path returned; a path or ``None`` returned as given."""
    if topology is None or isinstance(topology, (str, Path)):
        return topology
    import yaml

    data = topology.model_dump(mode="json") if hasattr(topology, "model_dump") else dict(topology)
    path = _record(run_directory, "topology.yaml")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


# Runs in a short-lived intermediary interpreter: spawn the backend in its own session,
# report its pid on stdout, exit. The intermediary's death orphans the backend at once.
_ORPHAN_SPAWNER = """\
import json, os, subprocess, sys
argv = json.loads(sys.argv[1])
env = json.loads(sys.argv[3]) if len(sys.argv) > 3 else None
with open(sys.argv[2], "a", encoding="utf-8") as log:
    proc = subprocess.Popen(
        argv, stdout=log, stderr=log, start_new_session=True,
        env=(dict(os.environ, **env) if env else None),
    )
print(proc.pid, flush=True)
"""
# Opened for APPEND, not write: a resumed run re-spawns the backend over the same `backend.log`,
# and truncating it erased the dead attempt's output — the traceback a `RunDied` points the human
# at, and the only record of why the run needed resuming. A genuine fresh start goes through
# `overwrite=True`, which removes the run dir first.


def _spawn_orphaned(
    argv: list[str], log_path: Path, env: dict[str, str] | None = None
) -> int:
    """Spawn ``argv`` detached **and orphaned** (double-fork) and return its pid.

    ``start_new_session`` alone shields the backend from signals and from the kernel
    dying, but leaves the parent→child ``/proc`` link intact — and a graceful
    VSCode/Jupyter teardown kills process TREES by walking exactly that link (observed
    2026-07-16: a logout killed a live detached run seconds before reconnect, while
    unrelated user processes survived). A short-lived intermediary starts the backend
    and exits immediately, reparenting it to init: no ancestry, nothing to walk.

    ``env`` **adds to** the caller's environment rather than replacing it, so a caller can
    hand the backend one variable — which is how a process is pointed at a configuration
    other than the repository's — without having to reconstruct a working environment for
    a science stack it does not know the shape of. The default is unchanged: inherit."""
    argv_json = json.dumps(argv)
    command = [sys.executable, "-c", _ORPHAN_SPAWNER, argv_json, str(log_path)]
    if env:
        command.append(json.dumps(env))
    helper = subprocess.run(
        command, capture_output=True, text=True, timeout=60, check=True,
    )
    return int(helper.stdout.strip())


def _backend_argv(
    request: ResearchRequest | str,
    run_id: str,
    *,
    chatter: int,
    report_formats: list[str] | None,
    human_channel: str | None,
    topology: str | None = None,
    resume: bool = False,
    requested_by: str = "python",
) -> list[str]:
    """The backend's command line: ``python -m auto_research`` for ``run_id`` (``--resume`` continues it
    from its ledger, on the request, caps and report formats the ledger recorded: a resume's argv names
    none of them). ``--requested-by`` always names who asked (``requested_by``: ``python`` for code, ``ui``
    for ``run_access``), so the backend records it on ``run.start`` and ``run.resume``."""
    req = _normalize_request(request)
    argv = [sys.executable, "-m", "auto_research"]
    if not resume:
        argv.append(req.question)
    argv += ["--run-id", run_id, "--chatter", str(chatter), "--human", human_channel or "none",
             "--requested-by", requested_by]
    if resume:
        argv += ["--resume"]
    else:
        if req.context:
            argv += ["--context", req.context]
        for constraint in (req.constraints or []):
            argv += ["--constraint", constraint]
        for fmt in (report_formats or []):
            argv += ["--report-format", fmt]
        if topology is not None:
            argv += ["--topology", str(topology)]
    return argv


#: How often the launcher reads whether its backend holds the run's lock, seconds.
_LAUNCH_POLL_S = 0.05


def _default_launcher(
    request: ResearchRequest | str,
    run_id: str,
    run_directory: Path,
    *,
    chatter: int,
    report_formats: list[str] | None,
    human_channel: str | None,
    topology: str | None = None,
    resume: bool = False,
    requested_by: str = "python",
) -> int:
    """Spawn the backend (:func:`_backend_argv`) detached and orphaned (``_spawn_orphaned``, so neither a
    killed kernel nor a logout's tree-walking cleanup reaches it) and return its pid once it holds the
    run's lock (``run_lock``), so a reader never sees a launched run as absent or dead. A backend that
    exits first raises `RunDied` naming its log at once; one that holds no lock within
    ``run_launch_wait_s`` (``orchestration.yaml``) raises `RunDied` too."""
    run_directory.mkdir(parents=True, exist_ok=True)
    argv = _backend_argv(request, run_id, chatter=chatter, report_formats=report_formats,
                         human_channel=human_channel, topology=topology, resume=resume,
                         requested_by=requested_by)
    backend_log = _record(run_directory, _BACKEND_LOG)
    pid = _spawn_orphaned(argv, backend_log)
    await_backend_lock(run_id, run_directory, pid, backend_log)
    return pid


def await_backend_lock(run_id: str, run_directory: Path, pid: int, log_path: Path | None) -> None:
    """Return once the run's lock is held (``run_lock.held_at``) after spawning backend ``pid``, or once it
    exited having held it (its ledger grew and ends with ``run.end``: a quick refusal); raise `RunDied`
    naming ``log_path`` at once when ``pid`` exits first without (its start time no longer reads), or when
    no lock is held within ``run_launch_wait_s`` (``orchestration.yaml``, ``env.RuntimeTimeouts``)."""
    import time

    from auto_research import run_lock
    from auto_research.env import runtime_timeouts

    created = _proc_create_time(pid)
    lock = run_lock.lock_beside(run_directory)
    jsonl = _record(run_directory, _MONITOR_JSONL)
    before = ledger_end(jsonl) if jsonl.is_file() else 0
    limit = runtime_timeouts().run_launch_wait_s
    deadline = time.monotonic() + limit
    while not run_lock.held_at(lock):
        if created is None or _proc_create_time(pid) != created:
            if (ledger_end(jsonl) if jsonl.is_file() else 0) > before and _ended(_ledger_rows(run_directory)):
                return  # it held the lock between two reads and already ended (a refused resume): its ledger says how
            raise RunDied(run_id, f"the backend (pid {pid}) exited before the launcher saw it hold the run's "
                                  "lock, and its ledger records no end", log_path=log_path)
        if time.monotonic() > deadline:
            raise RunDied(run_id, f"the backend (pid {pid}) held no run lock within {limit:g} s "
                                  "(orchestration.yaml run_launch_wait_s)", log_path=log_path)
        time.sleep(_LAUNCH_POLL_S)


# Sentinel so `stream` resolves to sys.stdout at CALL time — ipykernel rebinds sys.stdout per
# cell, so capturing it as a def-time default would write to the wrong (or a dead) cell.
_STREAM_DEFAULT = object()


def _drain_jsonl(path: Path, offset: int, chatter: int, stream: Any) -> int:
    """Render new complete JSONL lines since byte ``offset`` to ``stream``, chatter-filtered
    (``level <= chatter``, matching the live monitor), and return the advanced offset.

    The detached backend streams *every* event to ``monitor.jsonl`` regardless of chatter, so
    tailing that file reproduces the same live output the in-process monitor gave. A partial
    trailing line (no newline yet) is left unconsumed for the next drain."""
    end = ledger_end(path)
    if end <= offset:
        return offset  # nothing new, or only a partial line so far
    for row in read_rows(path, start=offset, end=end):
        try:
            event = MonitorEvent.model_validate(row)
        except Exception:  # noqa: BLE001 — skip a foreign line, never break the follow
            continue
        if event.level <= chatter:
            write_stream_event(stream, event)
    return end


async def run_research_nohup(
    request: ResearchRequest | str,
    *,
    chatter: int = 10,
    report_formats: str | list[str] | None = None,
    human_channel: str | None = None,
    topology: Any = None,
    run_id: str = "auto",
    overwrite: bool = False,
    resume: bool = False,
    poll_s: float = _DEFAULT_POLL_S,
    stream: Any = _STREAM_DEFAULT,
    _launcher: Callable[..., int] = _default_launcher,
) -> ResearchRun:
    """Run the pipeline in a detached backend that survives a killed kernel; reconnect by
    re-running the same call.

    ``run_id='auto'`` keys on the request and the topology as the launch reads it (re-run the same call,
    on the same configuration, to reconnect; :func:`resolve_run_id`); a named `run_id` forces a
    distinct run. ``overwrite=True`` erases an existing run and starts fresh — but **refuses
    if that run is still alive** (stop it first). ``human_channel='cli'`` is rejected (a
    detached child has no stdin). Returns a reconstructed `ResearchRun`; raises `RunDied`
    if the run's process died before its ledger recorded an end (``run.end``).

    ``resume=True`` recovers a *backend that died* (host reboot / OOM / kill): instead of
    raising `RunDied`, it re-launches the backend under ``--resume`` so it continues its
    ``run_id`` from its ledger, the run's checkpoint (§9.7). It also re-launches a run whose backend
    crashed (``run.end`` failed), or that a human stopped (``stopped``); a finished run is reconnected
    to, never re-launched. ``resume``
    and ``overwrite`` are mutually exclusive (overwrite wipes the ledger).

    While waiting, live progress is streamed to ``stream`` (default: the current cell's
    ``sys.stdout``; pass ``None`` to silence) by following the run's ``monitor.jsonl`` —
    chatter-filtered, identical to a non-detached live run. So detaching does not cost the
    live view. On reconnect the JSONL is replayed from the start, then followed.
    """
    if stream is _STREAM_DEFAULT:
        stream = sys.stdout
    if human_channel == "cli":
        raise ValueError(
            "run_research_nohup runs detached (no stdin), so human_channel='cli' cannot "
            "work — use 'ui'/'telegram'/'slack'/'none'."
        )
    if overwrite and resume:
        raise ValueError("overwrite=True and resume=True are mutually exclusive: overwrite "
                         "wipes the run dir (and its ledger), leaving nothing to resume.")
    formats = [report_formats] if isinstance(report_formats, str) else report_formats
    rid = resolve_run_id(request, run_id, topology=topology)
    rdir = run_dir(rid)

    if overwrite:
        if is_run_alive(rdir):
            raise RuntimeError(
                f"refusing to overwrite run {rid}: it is still running (it holds its run lock). Stop it "
                "first (/stop, or SIGTERM to its process) or use a different run_id."
            )
        shutil.rmtree(rdir, ignore_errors=True)
        # And its record beside the ledger (lock, monitor, log): an erased run that kept its old
        # record would read as that run, dead or done, instead of a fresh one.
        shutil.rmtree(rdir.parent.parent / "ledgers" / rdir.name, ignore_errors=True)

    jsonl = _record(rdir, _MONITOR_JSONL)  # beside the ledger, never the agent-writable run folder
    offset = 0

    def _pump() -> None:
        nonlocal offset
        if stream is not None:
            offset = _drain_jsonl(jsonl, offset, chatter, stream)

    relaunched: int | None = None  # the ledger's end when this call re-launched the run under --resume

    async def _relaunch_resume() -> None:
        """Re-launch a dead/failed backend under --resume to continue from its ledger;
        refuse if the run is somehow still alive."""
        nonlocal relaunched
        if is_run_alive(rdir):
            raise RuntimeError(f"refusing to resume run {rid}: it is still running (it holds its run lock).")
        relaunched = ledger_end(jsonl) if jsonl.is_file() else 0
        # Off the event loop: the launcher waits for its backend to hold the run's lock (a second or more).
        await asyncio.to_thread(_launcher, request, rid, rdir, chatter=chatter, report_formats=formats,
                                human_channel=human_channel, resume=True, requested_by="python")

    def _refused_resume() -> None:
        """A resume this call launched that its backend refused (its own ``run.end`` refused, the ledger's
        last line past the relaunch) is told to the caller as such, never as the run's earlier end."""
        if relaunched is None:
            return
        rows = list(read_rows(jsonl, start=relaunched, end=ledger_end(jsonl)))
        if rows and rows[-1].get("event") == RUN_END and (rows[-1].get("data") or {}).get("status") == "refused":
            partial, log = _partial(rdir)
            raise RunDied(rid, f"the resume was refused: {(rows[-1].get('data') or {}).get('error')}",
                          log_path=log, partial=partial)

    status = run_status(rdir)
    if status == "done":
        _pump()
        try:
            return reconstruct_run(request, rdir, rid)
        except (RunDied, UserInterruptionError):
            if not resume:
                raise
            # A crashed run (`run.end` failed) or a stopped one (`run.end` stopped, CLAUDE.md §9.7: a
            # `/stop`ped run is resumable) + resume → continue from its ledger.
            await _relaunch_resume()
    elif status == "dead":
        _pump()
        if not resume:
            partial, log = _partial(rdir)
            raise RunDied(rid, "process is gone and its ledger records no end",
                          log_path=log, partial=partial)
        await _relaunch_resume()
    elif status == "absent":
        topology = topology_file(rdir, topology)
        await asyncio.to_thread(_launcher, request, rid, rdir, chatter=chatter, report_formats=formats,
                                human_channel=human_channel, topology=topology, resume=resume,
                                requested_by="python")

    # Alive (a prior launch still running) or just launched → tail to a terminal state,
    # streaming new monitor events as they land. Follow faster than the status poll when
    # streaming, so progress feels live rather than arriving in `poll_s`-sized batches.
    tick = min(poll_s, 1.0) if stream is not None else poll_s
    while True:
        _pump()
        await asyncio.sleep(tick)
        status = run_status(rdir)
        if status == "done":
            _pump()
            _refused_resume()
            return reconstruct_run(request, rdir, rid)
        if status == "dead":
            _pump()
            partial, log = _partial(rdir)
            raise RunDied(rid, "process died mid-run before its ledger recorded an end",
                          log_path=log, partial=partial)


__all__ = ["run_research_nohup", "RunDied", "await_backend_lock", "check_run_id", "is_run_alive", "resolve_run_id",
           "run_outcome", "run_status", "topology_file"]

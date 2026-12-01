"""High-level entry point for the Phase 1 research-loop graph."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import uuid
from collections.abc import Mapping, Sequence
import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from auto_research import config_paths
from auto_research.preflight import PreflightError, run_preflight
from auto_research.hitl import HumanHandler, resolve_handler
from auto_research.agents import (
    AnalystLeadAgent,
    AnalystWorkerAgent,
    LibrarianIOAgent,
    ReviewerAgent,
)
from auto_research.consensus import ConsensusStrategy, DebateToConverge, LeadLike, WorkerLike
from auto_research.graph.builder import IOAgentLike, ReviewerLike, _record, build_graph, route
from auto_research.graph.position import (
    Position,
    Replay,
    launch_mismatch,
    recorded_launch,
    replay,
    resume_refusal,
)
from auto_research.graph.state import ResearchState
from auto_research.run_control import RunControl, UserInterruptionError
from auto_research.monitor import RunMonitor
from auto_research.monitor.events import LEDGER_FORMAT, TORN_EVENT, ledger_end, read_rows
from auto_research.models import resolve
from auto_research.observability import install_cost_meter
from auto_research.retrieval import RetrievalBackend, SqliteRetrievalBackend
from auto_research.sandbox.mcp_client import MCPToolClient
from auto_research.sandbox.persistent import PersistentSandbox
from auto_research.units.run import Run
from auto_research.units.spawn import Spawner
from auto_research.units.wiring import (
    RECONCILER_UNIT,
    RunContext,
    SandboxSettings,
    UnitProcesses,
    channel_router,
    run_on_seat,
    wire_unit,
)
from auto_research.sandbox.registry import ToolkitRegistry
from auto_research.toolkit_contract import toolkit, toolkit_named, toolkits
from auto_research.provenance import ReceiptStore
from auto_research.agents.roles import LEAD_KEY, _model_label
from auto_research.sandbox.workspace import (
    create_run_workspace,
    ledger_dir,
    run_dir,
)
from auto_research.schemas import ResearchRequest, ReviewerReport
from auto_research.storage import Storage


DEFAULT_WORKER_COUNT = 2


@dataclass(frozen=True)
class ResearchRun:
    """Result object returned by the monitored library entry."""

    request: ResearchRequest
    verdict: ReviewerReport
    final_state: dict[str, Any]
    monitor: RunMonitor
    research_report: Any = None  # ResearchReport | None — avoids circular import at class def
    report_jsonl: Path | None = None
    report_latex: Path | None = None
    report_pdf: Path | None = None
    report_html: Path | None = None

    def markdown(self) -> str:
        """Return the grouped monitor report."""

        return self.monitor.render_markdown(grouped=True)

    def summary(self) -> str:
        """Return the end-of-run summary block (cost, wall clock, tools authored, reports).

        Renders the ``run.summary`` event the run recorded, so a reconnected/replayed run reports
        exactly what the run itself computed; falls back to deriving it from the events at hand.
        """

        from auto_research.monitor.summary import (
            build_run_summary,
            render_run_summary,
            summary_from_events,
        )

        events = self.monitor.events
        stored = summary_from_events(events)
        return render_run_summary(stored if stored is not None else build_run_summary(events))


#: The runs of this process that hold the bound toolkit contract (``bind_run_contract``), by run id.
_CONTRACT_RUNS: set[str] = set()


def bind_run_contract(orch: dict[str, Any], run_id: str) -> None:
    """Bind the process to the toolkit contract of the configuration a run was launched with
    (``toolkit_contract.bind``), before its preflight, and hold it for ``run_id`` until
    :func:`release_run_contract`: every reader then takes the contract from ``toolkit()``, never
    from a later read of the file. A later run binds its own configuration's contract once no run of
    this process holds one; while one does, a run whose configuration declares another contract (or
    an invalid block) is refused, since the running one would see its contract change under it. With
    no run holding it, an invalid ``toolkits:`` block binds nothing: the preflight's contract check
    refuses it, recorded."""
    from auto_research import toolkit_contract

    try:
        declared = toolkit_contract.toolkits(orch)
    except ValueError as exc:
        if _CONTRACT_RUNS:
            raise RuntimeError(f"run {run_id}: the configuration's toolkit contract is invalid ({exc}) while "
                               f"run(s) {sorted(_CONTRACT_RUNS)} in this process run on the bound one") from exc
        toolkit_contract.reset()
        return
    if _CONTRACT_RUNS and declared != toolkit_contract.toolkits():
        raise RuntimeError(f"run {run_id}: the configuration declares another toolkit contract than run(s) "
                           f"{sorted(_CONTRACT_RUNS)} in this process run on; start it when they finish, "
                           "or in a process of its own")
    if _CONTRACT_RUNS and toolkit_contract.bound_ci() is not None:
        # The toolkits' CI declarations the running runs bound stay theirs (step 6 K3): this run shares
        # them, unless a toolkit's ci.yaml changed since, which it cannot run beside them.
        now = toolkit_contract.ci_record({c.name: toolkit_contract.read_ci(c) for c in declared})
        if now != toolkit_contract.ci_record(toolkit_contract.bound_ci()):
            raise RuntimeError(f"run {run_id}: a toolkit's ci.yaml changed since run(s) {sorted(_CONTRACT_RUNS)} "
                               "in this process were launched; start it when they finish, or in a process of its own")
        _CONTRACT_RUNS.add(run_id)
        return
    toolkit_contract.bind(orch)
    _CONTRACT_RUNS.add(run_id)


def release_run_contract(run_id: str) -> None:
    """``run_id`` no longer holds the bound contract (its run ended, however it ended)."""
    _CONTRACT_RUNS.discard(run_id)


#: The runs of this process that hold the bound stores (``bind_run_stores``), by run id.
_STORE_RUNS: set[str] = set()


def bind_run_stores(orch: dict[str, Any], run_id: str) -> None:
    """Bind the process to the ``stores:`` block of the configuration a run was launched with
    (``store.config.bind``) and hold it for ``run_id`` until :func:`release_run_stores`, as
    :func:`bind_run_contract` holds the toolkit contract: a run whose configuration declares other
    stores while another run holds them is refused. With none holding them, an absent or invalid
    block binds nothing; the preflight's ``store_config`` refuses it."""
    from auto_research.store import config as store_config

    try:
        declared = store_config.stores(orch)
    except ValueError as exc:
        if _STORE_RUNS:
            raise RuntimeError(f"run {run_id}: the configuration's stores are invalid ({exc}) while run(s) "
                               f"{sorted(_STORE_RUNS)} in this process run on the bound ones") from exc
        store_config.reset()
        return
    if _STORE_RUNS and declared != store_config.stores():
        raise RuntimeError(f"run {run_id}: the configuration declares other stores than run(s) "
                           f"{sorted(_STORE_RUNS)} in this process run on; start it when they finish, "
                           "or in a process of its own")
    store_config.bind(orch)
    _STORE_RUNS.add(run_id)


def _bound_toolkit_ci() -> dict[str, dict] | None:
    from auto_research import toolkit_contract

    return toolkit_contract.ci_record(toolkit_contract.bound_ci())


def _toolkit_ci_refusal(recorded: Any) -> str | None:
    """Why a resume cannot run on its toolkits' CI declarations (``toolkit_contract.ci_resume_problem``):
    read from the configuration's contract as it stands, before anything is bound; a contract that
    does not read is left to the preflight's ``toolkit_contract`` refusal."""
    from auto_research import toolkit_contract

    try:
        contracts = toolkit_contract.toolkits(config_paths.load_orchestration_config())
    except (OSError, ValueError):
        return None
    return toolkit_contract.ci_resume_problem(recorded, contracts)


def _bound_report_jobs() -> dict[str, list[str]] | None:
    from auto_research.agents import report_jobs

    return report_jobs.bound_classes()


def bind_run_report_jobs(classes: Any, run_id: str) -> None:
    """Bind each report class's jobs (``orchestration.yaml`` ``report_jobs``, row RC0) to the run and
    hold them for ``run_id`` until its launch is released (``agents.report_jobs.bind``), as the toolkit
    contract is held: a mid-run edit of the file changes no job. Lists that do not resolve bind nothing:
    the preflight's ``unit_definitions`` refuses them, recorded. A resume binds the lists its launch
    recorded instead (``run_research``)."""
    from auto_research.agents import report_jobs

    try:
        report_jobs.bind(classes, run_id)
    except report_jobs.ReportJobsError:
        pass


def release_run_stores(run_id: str) -> None:
    """``run_id`` no longer holds the bound stores (its run ended, however it ended)."""
    _STORE_RUNS.discard(run_id)


def bound_stores() -> list[Any]:
    """The stores a run of this process bound (:func:`bind_run_stores`); none when the run's
    configuration declares none or an invalid block (``store_config`` refuses that at the preflight),
    never a block read afresh from the file."""
    from auto_research.store.config import stores

    return list(stores()) if _STORE_RUNS else []


#: The run's process record in its ledger folder: host, pid and the pid's start time.
RUN_PROCESS_FILE = "runtime.json"


def record_run_process(run_id: str) -> None:
    """Record that this process runs ``run_id`` (``ledgers/<run>/runtime.json``: host, pid and the
    pid's start time, so a recycled pid never reads as the run). A resumed run overwrites it."""
    import socket

    from auto_research.graph.detached import _proc_create_time

    path = ledger_dir(run_id) / RUN_PROCESS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{RUN_PROCESS_FILE}.{os.getpid()}")
    temporary.write_text(json.dumps({"host": socket.gethostname(), "pid": os.getpid(),
                                     "create_time": _proc_create_time(os.getpid())}))
    os.replace(temporary, path)


def run_process_record(run_id: str) -> dict | None:
    """``run_id``'s process record (``{host, pid, create_time}``) in this runtime dir, or None when
    there is none or it does not read as one."""
    try:
        record = json.loads((ledger_dir(run_id) / RUN_PROCESS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def run_process_alive(run_id: str) -> bool | None:
    """Whether ``run_id``'s runtime process still runs: True or False only for a well-formed record of
    this host (a string host, an integer pid and an integer start time); None whenever it cannot be
    known here (no record, a malformed one, a run of another host), which nothing reads as dead."""
    import socket

    from auto_research.graph.detached import _proc_create_time

    record = run_process_record(run_id) or {}
    pid, created = record.get("pid"), record.get("create_time")
    if (record.get("host") != socket.gethostname() or type(pid) is not int or type(created) is not int
            or pid <= 0):
        return None
    return _proc_create_time(pid) == created


async def sweep_dead_runs(store: Any, run_id: str, monitor: Any) -> list[str]:
    """Revoke the keys every other run on this host holds in ``store`` whose runtime process is gone
    (coordinator ruling: a run is dead when its process is); runs of another host, or with no record
    here, are left alone. Recorded per run (``store.credentials.sweep``; a failed revoke at level 2,
    the run goes on: its own keys are not affected). Returns the runs revoked."""
    from auto_research.store import keys

    swept = []
    for run, principals in (await keys.live_runs(store)).items():
        if run == run_id or run_process_alive(run) is not False:
            continue
        try:
            for name in principals:
                # Again before each: a resume of the run (same principals) writes its record before it
                # issues anything, so it is seen here and its fresh keys stay.
                if run_process_alive(run) is not False:
                    break
                await keys.revoke_principal(store, name)
        except Exception as exc:  # noqa: BLE001 - recorded; the next launch tries again
            await _record(monitor, "store.credentials.sweep_error", level=2,
                          summary=f"Store {store.name}: the keys of dead run {run} were not all revoked: {exc}",
                          data={"store": store.name, "run": run, "error": repr(exc)})
            continue
        swept.append(run)
        await _record(monitor, "store.credentials.sweep", level=2,
                      summary=f"Store {store.name}: revoked the keys of dead run {run}",
                      data={"store": store.name, "run": run, "principals": principals})
    return swept


class StoreNotReady(RuntimeError):
    """A store's servers are not running here: they did not start (``store.launch.start`` refused)
    or do not answer (``store.health.ready_problems``' ``store_servers`` item). Raised by
    :func:`start_run_stores` with the store's own words; every other failure of the launch step (a
    refused admin key, a bucket or catalog schema the store lacks, a sweep, a key, the reconciler)
    is raised as itself."""


async def start_run_stores(run_id: str, keys: Any, monitor: Any) -> None:
    """The run's store launch step, before its preflight (coordinator ruling B): each local store
    ``store_config`` accepts is started (``store.launch.start``, idempotent: a running set is
    shared); every store must then be ready (``store.health.ready_problems``: servers, admin key,
    buckets, in the preflight's words); the keys of dead runs on this host are revoked
    (:func:`sweep_dead_runs`); and the store is reconciled (``store.reconcile.reconcile``) as the
    runtime's own reconciler login, issued here into ``keys`` (a ``store.keys.RunKeys``), its S3 key
    signing the pass (``s3=``), so on-disk edits are marked and "current" moved back before the
    preflight's checks. A store the configuration refuses is left to the preflight, which names why. A
    failure is recorded (``store.launch.error``) and raised; servers that do not start or answer are
    raised as :class:`StoreNotReady`."""
    import psycopg

    from auto_research.store import health, launch
    from auto_research.store.config import LocalStore
    from auto_research.store.reconcile import reconcile

    for store in bound_stores():
        try:
            if isinstance(store, LocalStore):
                if health.refusals(store):
                    continue
                try:
                    record = await asyncio.to_thread(launch.start, store)
                except RuntimeError as exc:
                    raise StoreNotReady(str(exc)) from exc
                await _record(monitor, "store.launch", level=2,
                              summary=f"Store {store.name} serves ({store.s3_endpoint})",
                              data={"store": store.name, "host": record.get("host"), "pids": record.get("pids")})
            problems = await asyncio.to_thread(health.ready_problems, store)
            if problems:
                not_ready = StoreNotReady if problems[0].startswith("store_servers:") else RuntimeError
                raise not_ready(f"store {store.name} is not ready: {'; '.join(problems)}")
            await sweep_dead_runs(store, run_id, monitor)
            credentials = await keys.issue(store, RECONCILER_UNIT, "reconciler")
            async with await psycopg.AsyncConnection.connect(credentials.dsn(), autocommit=True) as conn:
                report = await reconcile(store, run=run_id, conn=conn, s3=credentials)
            await _record(monitor, "store.reconcile", level=2, summary=f"Store {store.name} reconciled",
                          data={"store": store.name, "report": _plain(report)})
        except Exception as exc:
            await _record(monitor, "store.launch.error", level=1,
                          summary=f"Store {store.name}: the run's launch step failed: {exc}",
                          data={"store": store.name, "error": repr(exc)})
            raise


def _plain(value: Any) -> Any:
    """``value`` as JSON-ready data for the ledger (a pydantic model or dataclass dumped)."""
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    import dataclasses

    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return json.loads(json.dumps(dataclasses.asdict(value), default=str))
    return json.loads(json.dumps(value, default=str))


class RunLaunch:
    """The run's launch step and its end, one object (S13a, main's ruling 4): what a run binds and
    starts before its preflight, and what it gives back when it ends, for ``run_research`` and for
    anything that drives roles outside the graph (a live cell), so neither restates the order.

    ``start()`` records the run's process (:func:`record_run_process`), reads the configuration once,
    binds the toolkit contract and the stores to the run (:func:`bind_run_contract`,
    :func:`bind_run_stores`) and takes :func:`start_run_stores` with the run's keys (``keys``, a
    ``store.keys.RunKeys``); it returns the configuration. ``hold(control)`` hands the keys to the
    run's stop channel (``RunControl.credentials``), so a stop's cleanup revokes them in its order.
    ``revoke()`` revokes every key (recorded, ``run.teardown.credentials_error`` on a failure, never
    raised; idempotent); ``release()`` lets go of the contract and the stores; ``end()`` does both,
    revoke first. As an async context manager it starts on entry (a failed start ends at once) and
    ends on exit, however the block ends. A store that cannot serve raises :class:`StoreNotReady`
    from ``start``, so a caller tells it from any other failure of the start."""

    def __init__(self, run_id: str, monitor: Any) -> None:
        from auto_research.store.keys import RunKeys

        self.run_id, self.monitor = run_id, monitor
        self.keys = RunKeys(run_id)
        self.orch: dict[str, Any] | None = None

    async def start(self) -> dict[str, Any]:
        record_run_process(self.run_id)  # its keys are swept by a later launch once this process is gone
        self.orch = config_paths.load_orchestration_config()
        bind_run_contract(self.orch, self.run_id)
        bind_run_stores(self.orch, self.run_id)
        bind_run_report_jobs(self.orch.get("report_jobs"), self.run_id)
        await start_run_stores(self.run_id, self.keys, self.monitor)
        return self.orch

    def hold(self, control: Any) -> None:
        control.credentials = self.keys

    async def revoke(self) -> None:
        await _closed("credentials", self.keys.revoke_all, self.monitor)

    def release(self) -> None:
        release_run_contract(self.run_id)
        release_run_stores(self.run_id)
        from auto_research.agents import report_jobs

        report_jobs.release(self.run_id)

    async def end(self) -> None:
        try:
            await self.revoke()
        finally:
            self.release()

    async def __aenter__(self) -> "RunLaunch":
        try:
            await self.start()
        except BaseException:
            await self.end()
            raise
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.end()


def _seat_classes(*, reviewer: Any = None, io_agent: Any = None, lead: Any = None,
                  workers: Sequence[Any] | None = None, overseer: bool = False) -> dict[str, type]:
    """Each unit seat of the run by instance, as its role class: a seat passed in that is a unit, or one
    the run builds (``None``; workers: the first ``DEFAULT_WORKER_COUNT`` members of the worker
    definition's model role, as :func:`default_workers` builds them). A duck-typed fake is left out.
    ``overseer``: the run is launched with the overseer (``units.overseer``), a seat of its own."""
    from auto_research.units.definitions import definition_of
    from auto_research.units.overseer import OVERSEER, OverseerAgent
    from auto_research.units.unit import Unit

    if overseer:
        return {**_seat_classes(reviewer=reviewer, io_agent=io_agent, lead=lead, workers=workers),
                OVERSEER: OverseerAgent}

    if workers is None:
        count = len(resolve(definition_of(AnalystWorkerAgent.definition_name).model).handles[:DEFAULT_WORKER_COUNT])
        workers = [None] * count
    pairs = [("reviewer", reviewer, ReviewerAgent), ("librarian_io", io_agent, LibrarianIOAgent),
             (LEAD_KEY, lead, AnalystLeadAgent),
             *((f"analyst_worker_{i}", worker, AnalystWorkerAgent) for i, worker in enumerate(workers))]
    return {name: (type(seat) if seat is not None else cls) for name, seat, cls in pairs
            if seat is None or isinstance(seat, Unit)}


def _templates(classes: Mapping[str, type]) -> dict[str, Any]:
    """Each seat's template: its role's definition in ``config/units/``, never what a unit object held
    in an earlier run."""
    from auto_research.units.definitions import definition_of

    return {name: definition_of(cls.definition_name) for name, cls in classes.items()}


def _seat_members(templates: Mapping[str, Any], edits: Mapping[str, Mapping[str, Any]] | None,
                  units: Mapping[str, Any]) -> dict[str, Any]:
    """The model member (``RoleModelConfig``) each seat runs, as the seat will run it: a seat whose edits
    name another model, that model's first member (``units.wiring.run_on_seat``: a role's first, or the
    member a ``<role>/<member>`` names); else a unit passed in, its model's; else its role's member as the
    run builds it (worker seat ``i`` the ``i``-th, :func:`default_workers`; every other seat the first).
    Read by the seat checks (``units.seats.seat_definitions``): a seat holding a coding pipeline grant is
    checked against its member's vendor (row K6), every seat against the media its kind is sent (row 6a M)."""
    members: dict[str, Any] = {}
    for name, template in templates.items():
        model = ((edits or {}).get(name) or {}).get("model", template.model)
        config = getattr(getattr(units.get(name), "model", None), "config", None)
        if model == template.model and isinstance(getattr(config, "provider", None), str):
            members[name] = config  # the unit runs its own model while its seat keeps the role
            continue
        index = (int(name.rsplit("_", 1)[1]) if name.startswith("analyst_worker_") and model == template.model
                 else 0)
        try:
            handles = resolve(model).handles
        except Exception:  # noqa: BLE001 — an unknown model is the seat check's to name
            continue
        members[name] = handles[min(index, len(handles) - 1)].config
    return members


def _seat_vendors(templates: Mapping[str, Any], edits: Mapping[str, Mapping[str, Any]] | None,
                  units: Mapping[str, Any]) -> dict[str, str]:
    """The provider of each seat's member (:func:`_seat_members`)."""
    return {name: member.provider for name, member in _seat_members(templates, edits, units).items()}


def _refuse_overseer_edits(edits: Mapping[str, Mapping[str, Any]] | None) -> None:
    """The overseer's seat takes edits to its model and caps only (main's ruling C4; ``units.overseer``):
    ``units.seats.SeatError`` naming the fields otherwise."""
    from auto_research.units.overseer import seat_edit_problem
    from auto_research.units.seats import SeatError

    problem = seat_edit_problem(edits)
    if problem is not None:
        raise SeatError(problem)


async def check_seat_topology(
    run_id: str,
    edits: Mapping[str, Mapping[str, Any]] | None,
    *,
    resume: bool,
    monitor: Any,
    **seats: Any,
) -> None:
    """The launch's topology checked before the preflight's paid checks (``run_research``): a resume
    takes no edits; a resume whose seat files exist reads them against the run's seat record; else
    each seat's definition with its edits passes what its template passes
    (``units.seats.seat_definitions``). Nothing is written. ``seats``: ``reviewer``, ``io_agent``,
    ``lead``, ``workers`` as ``run_research`` holds them, and ``overseer`` (bool) when the run is launched
    with it. A refusal is recorded on the ledger
    (``unit.seat.refused``) and raised as ``units.seats.SeatError``."""
    from auto_research.units.seats import SeatError, read_seats, seat_definitions, seats_dir

    try:
        if resume and edits:
            raise SeatError(f"seats: run {run_id} is resumed, and a resume runs its seats as its launch "
                            "wrote them; start a new run to change a seat")
        classes = _seat_classes(**seats)
        _refuse_overseer_edits(edits)
        templates = _templates(classes)
        if resume and seats_dir(run_id).is_dir():
            read_seats(run_id, classes)
        else:  # seat_definitions runs the launch checks
            given = {"reviewer": seats.get("reviewer"), "librarian_io": seats.get("io_agent"),
                     LEAD_KEY: seats.get("lead"),
                     **{f"analyst_worker_{i}": w for i, w in enumerate(seats.get("workers") or [])}}
            seat_definitions(templates, edits, classes=classes,
                             members=_seat_members(templates, edits, given))
    except Exception as exc:
        if monitor is not None:
            await monitor.record("run", "unit.seat.refused", level=1, summary=f"Seats refused: {exc}",
                                 data={"error": str(exc)})
        raise


async def wire_seat_files(
    run_id: str,
    units: Mapping[str, Any],
    *,
    edits: Mapping[str, Mapping[str, Any]] | None = None,
    resume: bool = False,
    monitor: Any = None,
) -> dict[str, Any]:
    """Each unit seat of ``units`` (instance -> seat; a duck-typed fake that is no unit is left out)
    runs from its own file (CLAUDE.md §9.4, ``units.seats``): seeded from its role's template with its
    ``edits`` applied and checked as the template is (``seat_definitions``), or, on a ``resume`` whose
    seat files exist, read back against the run's seat record (a resume takes no edits; one whose
    launch wrote no seat files seeds them from the templates). Each file's hash is mirrored on the
    ledger (``unit.seat``); any seat may hold a coding pipeline grant, each checked as a template is
    (row K6); each seat then runs from its file (``units.wiring.run_on_seat``). Raises
    ``units.seats.SeatError`` naming the seat and the field; returns the seats by instance."""
    from auto_research.units.seats import (
        SEAT_EVENT,
        SeatError,
        read_seats,
        seat_definitions,
        seats_dir,
        seed,
    )
    from auto_research.units.unit import Unit

    if resume and edits:
        raise SeatError(f"seats: run {run_id} is resumed, and a resume runs its seats as its launch wrote "
                        "them; start a new run to change a seat")
    units = {name: unit for name, unit in units.items() if isinstance(unit, Unit)}
    templates = _templates({name: type(unit) for name, unit in units.items()})
    classes = {name: type(unit) for name, unit in units.items()}
    if resume and seats_dir(run_id).is_dir():
        seats, how = read_seats(run_id, units), "read"
    else:
        _refuse_overseer_edits(edits)
        definitions = seat_definitions(templates, edits, classes=classes,  # before any file
                                       members=_seat_members(templates, edits, units))
        seats, how = seed(run_id, definitions), "seeded"
    for name, seat in seats.items():
        run_on_seat(units[name], seat)
        if monitor is not None:
            await monitor.record(
                "run", SEAT_EVENT, level=3, actor=name,
                summary=f"{name}: seat file {how} ({seat.definition.name}, sha256 {seat.sha256[:12]})",
                data={"instance": name, "definition": seat.definition.name, "path": str(seat.path),
                      "sha256": seat.sha256, "how": how},
            )
    return seats


def _prune_dead_sessions(run_id: str) -> list[tuple[str, Any]]:
    """Row K2: every declared toolkit's coding sessions whose run is no longer running removed at
    launch (``merge_queue.prune_dead_sessions``; this run's own when it resumes: its process is new).
    ``[(toolkit, Pruned | error text)]``, recorded once the monitor exists."""
    from auto_research.sandbox.merge_queue import prune_dead_sessions

    def dead(run: str) -> bool:
        return run == run_id or run_process_alive(run) is False

    found: list[tuple[str, Any]] = []
    try:
        declared = toolkits()
    except Exception:  # noqa: BLE001 — the preflight refuses a contract that does not read
        return found
    for contract in declared:
        try:
            found += [(contract.name, entry) for entry in prune_dead_sessions(contract.root, dead)]
        except Exception as exc:  # noqa: BLE001 — recorded; the launch goes on
            found.append((contract.name, f"{type(exc).__name__}: {exc}"))
    return found


def _prune_dead_views(run_id: str) -> list[Any] | str:
    """Row K7: the pinned toolkit views (``sandbox.toolkit_view``) of runs no longer running released at
    launch, as :func:`_prune_dead_sessions` judges a run dead, and every view nobody holds deleted. The
    views removed, or the error text."""
    from auto_research.sandbox.toolkit_view import prune_views

    try:
        return prune_views(lambda run: run == run_id or run_process_alive(run) is False)
    except Exception as exc:  # noqa: BLE001 — recorded; the launch goes on
        return f"{type(exc).__name__}: {exc}"


def _resumed_pipelines(run_id: str) -> list[str]:
    """The toolkits a resumed run's coding pipelines author into (row K8): every grant's
    ``author_tools`` in every seat file the run wrote (its starting seats and its spawned children),
    each read against the run's seat record; the starting templates' when the launch wrote no seat
    files (the resume seeds them from those). Raises ``SeatError`` for a file that does not read: a
    changed file, or one written before row K6 (``grant.children``)."""
    import json

    from auto_research.units.definitions import definition_of
    from auto_research.units.seats import read_seats, record_path, seats_dir

    if not seats_dir(run_id).is_dir():
        definitions = [definition_of(cls.definition_name) for cls in (ReviewerAgent, LibrarianIOAgent,
                                                                      AnalystLeadAgent, AnalystWorkerAgent)]
    else:
        try:
            recorded = json.loads(record_path(run_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            recorded = None
        instances = sorted(recorded) if isinstance(recorded, dict) else [LEAD_KEY]  # read_seats names the record
        definitions = [seat.definition for seat in read_seats(run_id, instances).values()]
    named: dict[str, None] = {}
    for definition in definitions:
        for name in (definition.grant.author_tools if definition.grant is not None else ()):  # the overseer's: none
            named.setdefault(name, None)
    return list(named)


def _pipeline_refusal(run_id: str) -> str | None:
    """Why a resume cannot go on with its coding pipelines (row K8), before anything is written: a seat
    file that does not read (``_resumed_pipelines``), or a toolkit a seat authors into whose checkout
    holds changes nobody committed. Since row K2 the runtime moves a checkout only by the merge
    queue's fast-forward, so such a change is a person's edit: it stays for them, named, as the launch
    names it (``merge_flow.check_toolkit_branch_clean``)."""
    from auto_research.sandbox.merge_flow import ToolkitBranchUnclean, check_toolkit_branch_clean
    from auto_research.units.seats import SeatError

    try:
        targets = _resumed_pipelines(run_id)
    except SeatError as exc:
        return str(exc)
    for name in targets:
        try:
            contract = toolkit_named(name)
        except ValueError:
            continue  # the preflight refuses a grant naming no declared toolkit
        git_dir = Path(contract.root) / ".git"
        locks = [path for path in (git_dir / "index.lock", git_dir / "HEAD.lock",
                                   git_dir / "refs" / "heads" / f"{contract.authoring_branch}.lock") if path.exists()]
        if locks:
            # A landing cut inside its fast-forward leaves git's lock behind (main's K8 ruling 12).
            return (f"the toolkit {name} that a seat of this run authors into holds git lock file(s) "
                    f"{', '.join(str(p) for p in locks)}, left by a git command that did not finish (a landing "
                    "cut while it fast-forwarded the checkout). Once no git process runs there, remove the lock "
                    f"file(s), check `git -C {contract.root} status` and resume.")
        try:
            check_toolkit_branch_clean(contract.root, contract.authoring_branch)
        except ToolkitBranchUnclean as exc:
            return f"the toolkit {name} that a seat of this run authors into holds uncommitted changes. {exc}"
        except RuntimeError:
            continue  # a wrong branch: the preflight refuses it, named
    return None


def stamp_run_environments(run_id: str, *, analysis: Any = None) -> str:
    """Stamp the run's receipt store with the environment its in-process tools run in (the
    orchestrator's, ``host_environment``) and write that state's lock; with ``analysis`` (an
    ``Environment``), write its lock too, which the worker stamps on its receipts. Returns the
    store's default fingerprint. Raises when an environment cannot be read; ``run_research``
    records that as ``env.fingerprint.error`` and runs on with receipts unstamped.
    """
    from auto_research.env import env_lock_dir, host_environment
    from auto_research.sandbox.envs import fingerprint_and_lock

    store = ReceiptStore.for_run(run_dir(run_id))
    store.default_env = fingerprint_and_lock(host_environment(), env_lock_dir())
    if analysis is not None:
        fingerprint_and_lock(analysis, env_lock_dir())
    return store.default_env


def report_formats_for(orch: Mapping[str, Any], requested: str | list[str] | None = None) -> list[str]:
    """The run's report formats: ``requested`` when given, else the configuration's
    ``report_formats`` (default ``jsonl`` and ``tex``), validated."""
    return _normalize_report_formats(requested, orch.get("report_formats") or ["jsonl", "tex"])


async def prepare_run_environments(
    run_id: str, orch: Mapping[str, Any], monitor: Any,
) -> tuple[SandboxSettings, Exception | None]:
    """The run's environments before any unit runs: the pipeline's environments reconciled with
    their definitions (:func:`_reconcile_environments`), in every declared toolkit; the analysis
    environment the REPL and the shell run in (``SandboxSettings``, the first declared toolkit's);
    and the receipt store stamped with it
    (:func:`stamp_run_environments`), each other toolkit's analysis environment's lock written beside
    it. Returns the settings and the stamp's error, if any, which the caller records once the ledger
    is open (an unreadable environment leaves receipts unstamped, never the run dead)."""
    for contract in toolkits():
        await _reconcile_environments(contract.root, monitor)
    settings = SandboxSettings.from_config(dict(orch))
    try:
        # Every receipt names the environment it was produced in (env plan B1): the analysis
        # environment, the same object the REPL and the shell run in.
        stamp_run_environments(run_id, analysis=settings.environment)
        for contract in toolkits()[1:]:
            stamp_run_environments(run_id, analysis=SandboxSettings.from_config(dict(orch), contract).environment)
    except Exception as exc:  # noqa: BLE001 — receipts unstamped, never the run dead
        return settings, exc
    return settings, None


def default_consensus(
    orch: Mapping[str, Any],
    *,
    run_id: str,
    monitor: Any,
    registry: ToolkitRegistry,
    pipeline: str | None,
    human_handler: HumanHandler | None = None,
    run_control: RunControl | None = None,
) -> DebateToConverge:
    """The analysis pass production runs: the workers' debate and the lead's cycles, with the lead's
    coding pipeline on its target toolkit's authoring branch (Phase-2 step 7; ``pipeline``, the
    toolkit the lead seat's grant names: :attr:`RunSeats.pipeline`; None, no coding pipeline), its caps
    from ``orch`` (the author credits are each toolkit's pool on the run, ``units.run.Run.queue``)."""
    target = toolkit_named(pipeline) if pipeline is not None else None
    return DebateToConverge(
        max_rounds=int(orch.get("debate_max_rounds", 3)),
        monitor=monitor,
        registry=registry,
        tool_retry_cap=int(orch.get("tool_retry_cap", 3)),
        # Phase-2 step-7 authoring/resume: the lead authors missing capability into
        # the toolkit on its authoring branch, then workers rerun (§9.10).
        toolkit_root=target.root if target is not None else None,
        worktree_base=run_dir(run_id) / "authoring",
        direct_branch=target.authoring_branch if target is not None else None,
        human_handler=human_handler,
        run_control=run_control,
    )


def command_context(
    run_control: RunControl,
    *,
    reviewer: Any,
    io_agent: Any,
    lead: Any,
    workers: Sequence[Any],
    monitor: Any,
    run_id: str,
) -> Any:
    """The run-scoped context of the human's slash-commands (``hitl.commands.CommandContext``): the
    live roster (for ``/help`` and ``/steer`` targeting), the ledger (for ``/status``), a status
    model and the run's stop channel. ``status_monitor`` is a required role
    (``models/registry.py``), so it resolves or the run never launched."""
    from auto_research.hitl.commands import CommandContext, make_status_answer

    def summary(seat: Any, name: str) -> str:
        # What the seat is for: its definition's summary (its seat's file); a stand-in seat, its template's.
        from auto_research.agents.react import definition_summary

        if getattr(type(seat), "definition_name", None) is not None:
            return seat.definition.summary
        return definition_summary(name)

    def roster() -> list[tuple[str, str, str, str]]:
        entries = [
            ("reviewer", getattr(reviewer, "agent_key", None) or "reviewer",
             _model_label(reviewer.model) or "?", summary(reviewer, "reviewer")),
            ("analyst", getattr(lead, "agent_key", None) or "analyst_lead",
             _model_label(lead.model) or "?", summary(lead, "analyst_lead")),
        ]
        for i, w in enumerate(workers):
            entries.append(("analyst", getattr(w, "agent_key", None) or f"analyst_worker_{i}",
                            _model_label(w.model) or "?", summary(w, "analyst_worker")))
        entries.append(("librarian", getattr(io_agent, "agent_key", None) or "librarian_io",
                        _model_label(io_agent.model) or "?", summary(io_agent, "librarian_io")))
        return entries

    jsonl_path = getattr(monitor, "jsonl_path", None)
    return CommandContext(
        run_control=run_control,
        roster=roster,
        monitor_jsonl_path=jsonl_path,
        status_answer=make_status_answer(resolve("status_monitor").handles[0], jsonl_path, monitor=monitor),
        monitor=monitor,  # commands land in the ledger, like every other actor
        run_id=run_id,  # button payloads carry it, so another run's tap is refused
    )


def default_workers(*, monitor: Any = None, human_handler: HumanHandler | None = None) -> list[Any]:
    """The run's analyst workers when the caller names none: one per member of the model role the
    worker's unit definition names (``model``), the first ``DEFAULT_WORKER_COUNT`` of them, each
    holding that definition and ``human_handler``."""
    from auto_research.units.definitions import definition_of

    definition = definition_of(AnalystWorkerAgent.definition_name)
    workers = []
    for i, handle in enumerate(resolve(definition.model).handles[:DEFAULT_WORKER_COUNT]):
        worker = AnalystWorkerAgent(model=handle, monitor=monitor, worker_index=i, human_handler=human_handler)
        worker.definition = definition
        workers.append(worker)
    return workers


@dataclass
class RunSeats:
    """The run's graph seats and what serves them, filled in as :func:`wire_seats` wires them, so a
    stop that lands part-way finds what was already started (``mcp_client``, ``sandboxes``)."""

    reviewer: Any = None
    io_agent: Any = None
    lead: Any = None
    workers: list[Any] = field(default_factory=list)
    retrieval: Any = None
    registry: ToolkitRegistry | None = None
    #: The units' processes (:class:`UnitProcesses`: each worker's shell, each unit's opener); the
    #: name is the shell client's it replaced, which the run's teardowns close.
    mcp_client: "UnitProcesses | None" = None
    sandboxes: list[PersistentSandbox] = field(default_factory=list)
    router: Any = None
    #: The toolkit the lead seat's coding pipeline authors into (its grant, ``grant.author_tools``), which
    #: the debate's lead cycles take (:func:`default_consensus`), or None. Every other holder's chain
    #: reads its own grant (``units.pipeline.Pipeline``, row K6).
    pipeline: str | None = None
    #: The run's spawn registry (``units.spawn.Spawner``, step 5): every unit seat started in it, a
    #: granted one holding its spawn right.
    spawner: Any = None
    #: The run's overseer seat (``units.overseer.OverseerAgent``) when the run is launched with it, else
    #: None: no graph seat, off the channel; the spawn registry's gate holds it.
    overseer: Any = None

    @property
    def all(self) -> tuple[Any, ...]:
        """Every graph seat: the reviewer, the librarian, the lead, then the workers."""
        return (self.reviewer, self.io_agent, self.lead, *self.workers)


async def wire_seats(
    seats: RunSeats,
    *,
    run_id: str,
    orch: Mapping[str, Any],
    keys: Any,
    monitor: Any,
    run_control: RunControl,
    sandbox_settings: SandboxSettings,
    closing: contextlib.AsyncExitStack,
    human_handler: HumanHandler | None = None,
    reviewer: Any = None,
    io_agent: Any = None,
    lead: Any = None,
    workers: Sequence[Any] | None = None,
    retrieval: RetrievalBackend | None = None,
    seat_edits: Mapping[str, Mapping[str, Any]] | None = None,
    resume: bool = False,
    overseer: bool = False,
) -> RunSeats:
    """Wire the run's graph seats as ``run_research`` runs them, into ``seats``: one function for
    the run path and for anything driving the seats outside the graph (``tests/invariants``), so
    neither restates the order.

    A seat passed in is wired as it is; one left out is built from the configuration (the workers:
    the first ``DEFAULT_WORKER_COUNT`` members of ``analyst_worker``, each with ``human_handler``).
    In order: each seat's own file, seeded from its definition and ``seat_edits`` (on a ``resume``,
    read back), the seats holding a grant checked to name one toolkit (:func:`wire_seat_files`); the run's
    workspace folders; the run's context for its units (``units.wiring.RunContext``: its processes,
    store keys and bound stores, configuration, prepared environment settings, knowledge base, web
    source and quick channel); each seat wired by ``units.wiring.wire_unit`` in seat order (the
    reviewer, the librarian, the lead, the workers: identity, store logins, an executing unit's
    shell, registry and REPL, opener, read-only tools, the channel); the human's commands
    (:func:`command_context`) on a connector that takes them; the run's registry over every declared
    toolkit, loaded with the shells' tools; and each starting unit opened on the ledger
    (:func:`open_unit_instances`, §9.7).

    ``closing`` receives what the caller closes if a later setup step fails: the units' processes (a
    half-started shell too), each REPL, and the units' ends. Once the run is under way the caller lets
    go of it and ends the run with :func:`end_run` (or a stop's cleanup).
    """
    from auto_research.sources import WebSource

    storage = Storage()
    seats.reviewer = reviewer = reviewer or ReviewerAgent(monitor=monitor)
    seats.io_agent = io_agent = io_agent or LibrarianIOAgent(storage=storage, monitor=monitor)
    seats.retrieval = retrieval = retrieval or SqliteRetrievalBackend(storage)
    seats.lead = lead = lead or AnalystLeadAgent(monitor=monitor)
    if workers is None:
        workers = default_workers(monitor=monitor, human_handler=human_handler)
    else:
        # Caller-supplied workers still get the resolved raise-to-human channel.
        for worker in workers:
            if getattr(worker, "human_handler", None) is None:
                try:
                    worker.human_handler = human_handler
                except Exception:  # noqa: BLE001 — duck-typed fakes may not accept it
                    pass
    seats.workers = workers = list(workers)
    named = {"reviewer": reviewer, "librarian_io": io_agent, LEAD_KEY: lead,
             **{f"analyst_worker_{i}": worker for i, worker in enumerate(workers)}}
    # The overseer (opt-in, ``units.overseer``): a seat of its own beside the graph's, no graph seat.
    from auto_research.units.overseer import OVERSEER, Overseer, OverseerAgent

    seats.overseer = OverseerAgent(monitor=monitor) if overseer else None
    every = {**named, **({OVERSEER: seats.overseer} if overseer else {})}

    # Every seat runs from its own file (§9.4), before anything reads its definition below.
    await wire_seat_files(run_id, every, edits=seat_edits, resume=resume, monitor=monitor)
    seats.pipeline = lead.definition.author_toolkit if isinstance(lead, AnalystLeadAgent) else None

    # Per-agent workspace folders.
    create_run_workspace(run_id, list(every))

    # The units' processes (each executing unit's shell and /tmp, every unit's driver and opener),
    # closed if a later step fails, a half-started shell too; each REPL before them.
    seats.mcp_client = processes = UnitProcesses()
    closing.push_async_callback(_closed, "mcp", processes.shutdown, monitor)

    async def close_sandboxes() -> None:
        for sandbox in reversed(seats.sandboxes):
            await _closed("sandbox", sandbox.shutdown, monitor)

    closing.push_async_callback(close_sandboxes)
    # web_search is on for the reviewer and lead (and workers, wired at the provider) so any role
    # can confirm an authoritative-doc/science point against a primary source rather than guessing
    # (their prompts promise it). WebSource's Tavily client is lazy; TAVILY_API_KEY is a launch
    # preflight requirement, so construction never touches the key here.
    # The run's spawn registry's table (step 5) and its toolkits' queues (row K5: one credit pool per
    # toolkit, shared by every holder on it), made before any unit is wired.
    table = Run.from_config(orch)
    run = RunContext(
        run_id=run_id, monitor=monitor, run_control=run_control, processes=processes, keys=keys,
        stores=bound_stores(), orch=orch, sandbox_settings=sandbox_settings, retrieval=retrieval,
        web_source=WebSource(), sandboxes=seats.sandboxes, run_table=table,
        # The quick channel (E12): every graph seat on one router (the co-lead and status monitor never).
        router=channel_router(run_id=run_id, run_control=run_control, human_handler=human_handler,
                              monitor=monitor, orch=orch),
    )
    seats.router = run.router
    for name, seat in named.items():
        await wire_unit(seat, name, run)

    # HITL slash-commands (Telegram/Slack): a command-capable connector gets the run-scoped context.
    # No-op for connectors without attach_commands (cli/whatsapp, none).
    if hasattr(human_handler, "attach_commands"):
        context = command_context(run_control, reviewer=reviewer, io_agent=io_agent, lead=lead,
                                  workers=workers, monitor=monitor, run_id=run_id)
        try:
            human_handler.attach_commands(context)
        except Exception:  # noqa: BLE001 — commands are optional; never block the run
            pass

    # The run's registry over every declared toolkit (the analysis task's tool catalogue), with the
    # shells' tools; each executing unit holds its own toolkit's (``wire_unit``).
    seats.registry = registry = ToolkitRegistry(toolkits(), disabled_tools=orch.get("disabled_tools") or [])
    registry.load_mcp(processes)
    await open_unit_instances(seats.all, monitor)
    closing.push_async_callback(close_unit_instances, monitor, "the run's setup failed")
    # The run's spawn registry (step 5): its caps and scope from the configuration, each starting unit
    # recorded in it (counted; a granted one gets its spawn right, so its channel declares ``spawn``).
    seats.spawner = spawner = Spawner(table, run)
    for name, seat in named.items():
        spawner.start(name, seat)
    if seats.overseer is not None:
        # Off the quick channel (no unit messages or asks it) and counted in no cap: wired with no
        # router, opened on the ledger, held by the spawn registry as its gate.
        await wire_unit(seats.overseer, OVERSEER, dataclasses.replace(run, router=None))
        await open_unit_instances([seats.overseer], monitor)
        spawner.overseer = Overseer(seats.overseer, spawner)
    # A stop (or a channel failure) ends the children, deepest first, before the run task's cancel
    # ends the starting units' turns (user ruling 2026-11-23: leaf to root, turns included).
    run_control.add_stop_step(spawner.close)
    closing.push_async_callback(spawner.close)  # a setup failure after this point: none yet, closed first
    return seats


async def open_unit_instances(seats: Sequence[Any], monitor: Any) -> None:
    """Open each starting unit of the run on the ledger (``unit.spawn``, CLAUDE.md §9.7): depth 0,
    no parent and no spawning call, its instance named by its ``agent_key`` and its definition by
    its ``definition_name``. A seat without both (a duck-typed fake) is left out."""
    opener = getattr(monitor, "open_instance", None)
    if opener is None:
        return
    for seat in seats:
        key, definition = getattr(seat, "agent_key", None), getattr(seat, "definition_name", None)
        if key and isinstance(definition, str):
            await opener(key, definition=definition)


async def close_unit_instances(monitor: Any, reason: str, spawner: Any = None) -> None:
    """End every unit instance still open on the ledger (``unit.end`` with ``reason``), leaf to root
    (``spawner``: the run's spawn registry, whose ``teardown_order`` is the run's one order; without
    it, in the order they opened); recorded, never raised, and idempotent."""
    closer = getattr(monitor, "close_instances", None)
    if closer is None:
        return
    try:
        if spawner is not None:
            await closer(reason=reason, order=spawner.teardown_order())
        else:
            await closer(reason=reason)
    except Exception:  # noqa: BLE001 — the ledger's record of the ends never decides the run's
        pass


async def end_units(run_control: RunControl, monitor: Any, reason: str, spawner: Any = None) -> None:
    """The run's units end, leaf to root (user ruling 2026-11-23): the spawned units first, each with
    its processes, deepest first (``spawner.close``, the run's spawn registry; it shuts the spawn door);
    then the seats a text resumed are cancelled (bounded; a timeout is recorded), so nothing a unit
    does follows its ``unit.end``; then every instance still open ends on the ledger in the run's
    order (:func:`close_unit_instances`). A seat woken as the run ended (D5) would otherwise outlive
    it: its resume restarts a sandbox and spends after the run's end."""
    if spawner is not None:
        await spawner.close()
    try:
        await run_control.cancel_resumed(timeout=_INTERRUPT_STEP_TIMEOUT_S)
    except TimeoutError as exc:
        await monitor.record(
            "run", "run.teardown.timeout", level=2,
            summary=f"Channel tasks outlived the run's teardown: {exc}",
            data={"error": repr(exc)},
        )
    await close_unit_instances(monitor, reason, spawner)


def take_stop(task: asyncio.Task | None) -> bool:
    """The run task takes the cancel that delivered a stop (or a channel failure, D6) and spends any
    other counted with it, so its cleanup runs whole in this task (an anyio cancel scope it opened,
    the MCP client's, re-raises a cancel still counted at its exit, anyio #1214); returns whether an
    outer cancel came with it, which the cleanup honours at its end."""
    if task is not None:
        task.uncancel()
    return _spend_cancels(task)


def open_sessions(run_control: RunControl, spawner: Any = None) -> list[tuple[str, Any]]:
    """Every coding session still open on the run (``RunControl.authoring_sessions``, by kind B group),
    leaf to root (row K5): in the run's one order (``spawner.teardown_order``, deepest instance
    first), a session whose group the table does not hold after them in the order they opened."""
    held = dict(run_control.authoring_sessions)
    order = spawner.teardown_order() if spawner is not None else []
    rank = {name: i for i, name in enumerate(order)}
    names = sorted(held, key=lambda name: rank.get(name, len(rank)))
    return [(name, held[name]) for name in names]


async def end_run(
    run_control: RunControl,
    *,
    sandboxes: Sequence[PersistentSandbox],
    mcp_client: MCPToolClient | None,
    launch: "RunLaunch",
    human_handler: HumanHandler | None,
    monitor: Any,
    spawner: Any = None,
) -> None:
    """The run's own teardown when no stop's cleanup ran, leaf to root (D8): the spawned units with
    their processes, deepest first (``spawner``, :func:`end_units`), the seats a text resumed
    (bounded), the units' ends on the ledger, each REPL, the coding sessions still open or
    whose close raised (C2c), the units' processes (each shell server, then each opener and each
    unit's ``/tmp``, :class:`UnitProcesses`), the store keys, then the human channel."""
    await end_units(run_control, monitor, "the run ended", spawner)
    for sandbox in sandboxes:
        await _closed("sandbox", sandbox.shutdown, monitor)
    # The toolkit, after the units' processes and before the tools server (leaf to root, D8): every
    # coding session still open, deepest group first (row K5), then each whose close raised (C2c).
    leftover = [session for _name, session in open_sessions(run_control, spawner)]
    leftover += run_control.unclosed_sessions
    run_control.authoring_sessions, run_control.unclosed_sessions = {}, []
    for session in leftover:
        try:
            await asyncio.wait_for(session.aclose(), timeout=_INTERRUPT_RESET_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 — recorded; the teardown goes on
            await monitor.record(
                "run", "run.teardown.session_error", level=2,
                summary=f"A coding session did not close at the run's end: {exc!r}",
                data={"error": repr(exc)},
            )
    if mcp_client is not None:
        await _closed("mcp", mcp_client.shutdown, monitor)
    # The toolkit views the run's REPLs read (row K7): its marks dropped, each view nobody holds deleted.
    run_id = getattr(monitor, "run_id", None)
    if run_id:
        from auto_research.sandbox.toolkit_view import release_views

        try:
            await asyncio.to_thread(release_views, run_id)
        except Exception as exc:  # noqa: BLE001 — recorded; the teardown goes on
            await monitor.record("run", "toolkit.view.release_error", level=2,
                                 summary=f"Releasing the run's toolkit views failed: {exc!r}",
                                 data={"error": repr(exc)})
    # The store keys: every process holding them is gone (S4).
    await launch.revoke()
    # The channel last, as a stop's cleanup closes it (leaf to root, D8/D1c).
    await _close_connector(human_handler, monitor)


def _default_graph():
    """Build the compiled graph with all defaults from config.

    Synchronous; called at module import time by serve.py for LangGraph Studio.
    Reads config/orchestration.yaml and config/models.yaml. Requires API keys
    to be present in the environment (langgraph-cli loads .env before importing).
    Workers are constructed without sandboxes (Studio use — no persistent processes).
    """
    orch = config_paths.load_orchestration_config()
    max_iterations = int(orch.get("max_iterations", 3))
    debate_max_rounds = int(orch.get("debate_max_rounds", 3))
    tool_retry_cap = int(orch.get("tool_retry_cap", 3))
    toolkit_root = toolkit().root  # the process's bound toolkit contract, validated by the launch preflight
    disabled_tools: list[str] = orch.get("disabled_tools") or []

    storage = Storage()
    workers = default_workers()
    registry = ToolkitRegistry(toolkits(), disabled_tools=disabled_tools)

    return build_graph(
        reviewer=ReviewerAgent(),
        io_agent=LibrarianIOAgent(storage=storage),
        retrieval=SqliteRetrievalBackend(storage),
        workers=workers,
        lead=AnalystLeadAgent(),
        consensus=DebateToConverge(
            max_rounds=debate_max_rounds,
            registry=registry,
            tool_retry_cap=tool_retry_cap,
        ),
        max_iterations=max_iterations,
        registry=registry,
    )


async def run_request(
    request: ResearchRequest | str,
    *,
    reviewer: ReviewerLike | None = None,
    io_agent: IOAgentLike | None = None,
    retrieval: RetrievalBackend | None = None,
    workers: Sequence[WorkerLike] | None = None,
    lead: LeadLike | None = None,
    consensus: ConsensusStrategy | None = None,
    max_iterations: int | None = None,
    chatter: int = 10,
    monitor: RunMonitor | None = None,
    monitor_jsonl: str | Path | None = None,
    report_formats: str | list[str] | None = None,
) -> ReviewerReport:
    """Run the research-loop graph for one request and return the verdict."""

    run = await run_research(
        request,
        reviewer=reviewer,
        io_agent=io_agent,
        retrieval=retrieval,
        workers=workers,
        lead=lead,
        consensus=consensus,
        max_iterations=max_iterations,
        chatter=chatter,
        monitor=monitor,
        monitor_jsonl=monitor_jsonl,
        report_formats=report_formats,
    )
    return run.verdict


def _normalize_report_formats(
    value: str | list[str] | None,
    default: list[str],
) -> list[str]:
    """Normalize report_formats to a validated list (the configured default is validated too)."""
    _valid = {"jsonl", "tex", "html"}
    if value is None:
        value = list(default)
    if isinstance(value, str):
        value = [value]
    unknown = set(value) - _valid
    if unknown:
        raise ValueError(f"Unknown report_formats: {sorted(unknown)}. Valid: {sorted(_valid)}")
    return list(value)


#: Why the launch built an environment, as the ledger says it (D1b).
_BUILT_BECAUSE = {
    "missing": "it had no build record",
    "stale": "its build record named another definition",
    "unjailed": "its record says it was built outside the jail",
    "interrupted": "its prefix was gone",
}


async def _reconcile_environments(toolkit_root: Path, monitor: Any) -> None:
    """The pipeline's environments against their committed definitions, before any unit runs (env
    plan B3c-5): missing builds made, drift rebuilt visibly, changed externals reported — each a
    ledger event. A problem is recorded, never the end of the launch; a stop kills the builds.
    While it runs, each fresh build and a 5-minute heartbeat are recorded (D1/D1b,
    ``merge_flow.run_builds``): run polevo-20261104 was silent 34 min while `ar-xspec` rebuilt."""
    from auto_research.sandbox.env_build import StoppableRunner
    from auto_research.sandbox.merge_flow import (
        PREVIOUS_IN_USE, reconcile_environments, restored_summary, run_builds,
    )

    runner = StoppableRunner()

    async def record(event: str, **fields: Any) -> None:
        await monitor.record("run", event, **fields)

    try:
        results = await run_builds(
            lambda on_start: reconcile_environments(toolkit_root, runner=runner, on_start=on_start),
            record=record, runner=runner,
        )
    except Exception as exc:  # noqa: BLE001 — environments are reported, never the launch's end
        await monitor.record("run", "env.reconcile.error", level=2,
                             summary=f"environments not reconciled: {type(exc).__name__}: {exc}",
                             data={"error": repr(exc)})
        return
    summaries = {
        "built": lambda r: f"built {r.get('name')} ({_BUILT_BECAUSE.get(r.get('cause'), r.get('cause'))})",
        "restored": restored_summary,
        "drift": lambda r: (f"ar-{r['env']} drifted from its definition: kept as {Path(r['kept']).name}, "
                            + (f"restored kept build {r['restored']}" if r.get("restored")
                               else "rebuilt from the definition") if r.get("rebuilt") else
                            f"ar-{r['env']} drifted from its definition; the rebuild failed "
                            f"({r.get('error')}), so the drifted prefix stays in use"),
        "external_changed": lambda r: f"ar-{r['env']}: declared externals changed: {', '.join(r['externals'])}",
        "failed": lambda r: f"ar-{r['env']}: {r.get('error')}" + (PREVIOUS_IN_USE if r.get("previous_in_use") else ""),
    }
    for result in results:
        if result["status"] in summaries:
            event = {"built": "env.build", "restored": "env.restored", "drift": "env.drift",
                     "external_changed": "env.external_changed",
                     "failed": "env.build.error"}[result["status"]]
            await monitor.record("run", event, level=3 if result["status"] in ("built", "restored") else 2,
                                 summary=summaries[result["status"]](result), data=result)


async def run_research(
    request: ResearchRequest | str | None,
    *,
    reviewer: ReviewerLike | None = None,
    io_agent: IOAgentLike | None = None,
    retrieval: RetrievalBackend | None = None,
    workers: Sequence[WorkerLike] | None = None,
    lead: LeadLike | None = None,
    consensus: ConsensusStrategy | None = None,
    max_iterations: int | None = None,
    chatter: int = 10,
    monitor: RunMonitor | None = None,
    monitor_jsonl: str | Path | None = None,
    report_formats: str | list[str] | None = None,
    human_handler: HumanHandler | None = None,
    human_channel: str | None = None,
    run_id: str | None = None,
    resume: bool = False,
    install_signal_handlers: bool = False,
    seats: Mapping[str, Mapping[str, Any]] | None = None,
    overseer: bool = False,
) -> ResearchRun:
    """Run the graph and return the verdict, final state, and monitor.

    ``install_signal_handlers=True`` makes SIGINT/SIGTERM interrupt the run. Only a process we
    **own** may ask for this — the CLI and the detached backend do; a library caller must not,
    because seizing the host's signal handling is not a runtime's business (and off the main
    thread ``signal`` raises). A notebook gets the same capability through ``/stop``, which is
    what Ctrl-C would be if the run had a terminal.

    ``resume=True`` re-enters the run keyed by ``run_id`` from its ledger, the run's checkpoint
    (CLAUDE.md §9.7 Resume; LangGraph's checkpointer retired): the graph's state is folded back from
    its nodes' lines and the graph entered at the node the run stopped in, re-run under its own step,
    each unit answering the keyed turns it finished from its own record (``graph.position``). One
    sequence (step 5 R2h; R1 §2), each step one mechanism's replay over the ledger's rows read once:
    the refusals; the launch (heal, monitor, receipts, toolkits, seat files against their record,
    preflight); the graph seats wired; then :func:`_restore_run` (the spawn registry, every instance's
    turns, the graph's position, the inboxes and unanswered questions to the human), all dormant;
    ``run.resume``; :func:`_start_resumed` (children's turns, resumes the run stopped in, idle seats a
    text wakes); the graph. A ledger recorded before that format, a finished run, or a ledger holding
    what only a started run writes but no ``run.start`` is refused before the launch
    (:class:`ResumeRefused`); a stopped run resumes; a ledger where nothing ran starts fresh. A resume runs on the request,
    ``max_iterations`` and report formats its first ``run.start`` recorded: give ``request=None``
    and leave the others unset, or give the same values (a value that differs is refused, naming it).
    A stable ``run_id`` (e.g. the detached backend's deterministic id) is required for resume to
    find its ledger.

    ``max_iterations`` and ``debate_max_rounds`` are read from
    ``config/orchestration.yaml`` when not supplied explicitly.

    ``seats`` is the launch's topology (CLAUDE.md §9.4): per seat (``reviewer``, ``librarian_io``,
    ``analyst_lead``, ``analyst_worker_<n>``), the fields of its definition this run changes, e.g.
    ``{"analyst_worker_1": {"toolkits": ["other_toolkit"]}}``; a field's value replaces it whole. Each
    seat runs from its own file under ``runs/<run_id>/seats/`` (:func:`wire_seat_files`); an unknown
    seat or field, or a value that does not validate or resolve, is refused at launch, before any
    model call. A resume reads the files its launch wrote and takes no ``seats``.

    ``overseer=True`` launches the run with the overseer (``units.overseer``; off by default): a seat of
    its own (``seats`` may edit its model and caps as ``overseer``) that reviews every ``spawn`` before it
    goes. Off, the run has no such seat, gate or cost. A resume runs as its launch recorded
    (``run.start`` ``overseer``); asking for it on a run launched without it is refused.

    Missing agent dependencies are constructed from ``config/models.yaml``.
    Local retrieval uses ``SqliteRetrievalBackend`` by default (no LLM call).
    ``chatter`` follows the monitor's 1-10 verbosity scale; 10 records the full
    agent/tool/consensus narrative.

    A per-run workspace is created under
    ``<runtime_dir>/runs/{run_id}/`` (``runtime_dir`` from ``config/orchestration.yaml``) for each agent.  One
    ``PersistentSandbox`` is spawned per analyst worker; all sandboxes are torn
    down after the graph completes or raises.

    A human stop (``/stop``, or a signal when ``install_signal_handlers``) **cancels** this
    coroutine, runs the deterministic cleanup below, and raises
    :class:`~auto_research.run_control.UserInterruptionError`. No report is composed and no model
    is called on that path — see :func:`_interrupt_cleanup`.
    """

    # Resolve the human-in-the-loop channel (explicit handler → channel → auto-detect).
    human_handler = resolve_handler(human_handler, human_channel)

    if isinstance(request, str):
        request = ResearchRequest(question=request)

    # A caller (e.g. the detached `run_research_nohup` backend) may pin the run_id so its
    # workspace/report/JSONL land in a known, reconnectable dir; else auto-generate.
    run_id = run_id or uuid.uuid4().hex

    # A resume's first check (step 5 R2f): a ledger recorded before it became the run's checkpoint,
    # or a finished run, is refused before anything is healed, launched or wired.
    # A resume runs on what its launch recorded (its request, caps and formats); a value the caller
    # gives that differs is refused, naming it.
    # The resume sequence (step 5 R2h; R1 §2) reads the ledger's rows once, here: every mechanism's
    # replay below filters its own events out of them (torn lines are skipped, and recorded once by the
    # run's monitor when it reopens the ledger).
    refusal = None
    launched: dict[str, Any] | None = None
    rows: list[dict[str, Any]] = []
    if resume:
        ledger = monitor.jsonl_path if monitor is not None else monitor_jsonl
        rows = list(read_rows(ledger)) if ledger is not None else []
        # A run whose process still runs is not resumed beside it (R2h): every launch records its
        # process (`RunLaunch.start` → `record_run_process`), whatever started it (CLI, detached
        # backend, a notebook), so this sees each; this process's own earlier record is its own.
        # Refused before anything is written: the live run's ledger is its own.
        running = (run_process_record(run_id) or {}).get("pid")
        if run_process_alive(run_id) and running != os.getpid():
            raise ResumeRefused(f"Resume refused: run {run_id} is still running (pid {running}); stop "
                                "it, or wait for it to end, before resuming it")
        refusal = resume_refusal(rows, run_id)
        if refusal is None:
            launched = recorded_launch(rows)
            refusal = launch_mismatch(launched, request=request, max_iterations=max_iterations,
                                      report_formats=None if report_formats is None
                                      else _normalize_report_formats(report_formats, []))
            if launched is not None and refusal is None and launched.get("report_jobs") is not None:
                # The lists the run's reports are judged by (row RC0) must bind in this runtime (row RC2:
                # every class it files, the job and the answer included), before anything is written.
                from auto_research.agents.report_jobs import ReportJobsError, resolve_classes

                try:
                    resolve_classes({"report_jobs": launched["report_jobs"]})
                except ReportJobsError as exc:
                    refusal = (f"the run recorded report jobs this runtime cannot bind ({exc}); start it "
                               "again as a new run")
            if launched is not None and refusal is None:
                # The toolkits' own CI (step 6 K3): a resume runs on the ci.yaml its launch recorded.
                refusal = _toolkit_ci_refusal(launched.get("toolkit_ci"))
            if launched is not None and refusal is None:
                # Its seat files read, and the checkouts its seats author into hold no uncommitted edit
                # (row K8): refused before anything is written.
                refusal = _pipeline_refusal(run_id)
            if launched is not None and refusal is None and overseer and not launched.get("overseer"):
                refusal = ("the run was launched without the overseer, and a resume runs on what its launch "
                           "recorded; start a new run to launch with it")
            if launched is not None and refusal is None:
                overseer = bool(launched.get("overseer"))  # a resume runs as its launch recorded
                request = ResearchRequest.model_validate(launched["request"])
                max_iterations = launched.get("max_iterations", max_iterations)
                report_formats = launched.get("report_formats", report_formats)
            elif launched is None and request is None:
                refusal = f"run {run_id} recorded no launch to resume; give its request to start it"
    if request is None and refusal is None:
        raise ValueError("run_research needs a request (only a resume takes the one its ledger recorded)")
    pruned = _prune_dead_sessions(run_id) if refusal is None else []
    views_pruned = _prune_dead_views(run_id) if refusal is None else []

    # The monitor is built BEFORE the preflight so the launch checklist lands in the run
    # ledger ([J1]a): previously preflight ran first and printed only to stdout, so a detached
    # or notebook run — the primary mode — kept no record of why it refused to start, and a
    # preflight failure produced no run artifact at all.
    # The monitor carries the RUN's id, not a fresh uuid of its own: the ledger is the run's
    # record, so its `run_id` must name the run/workspace dir a reader can go look in (before
    # this, `RunMonitor` minted an unrelated uuid4 and nothing tied a log line to its run).
    run_monitor = monitor or RunMonitor(chatter=chatter, jsonl_path=monitor_jsonl, run_id=run_id)
    run_monitor.run_id = run_id  # a caller-supplied monitor (the CLI's) gets the same guarantee
    # Cost accounting: one meter per run, installed BEFORE any model client exists so every call
    # (ours and the coder's Agent-SDK sessions) accumulates in one place, and every monitor event
    # — the preflight checklist included — carries the running total. The monitor ledger is the
    # only cost record there is (§J1); nothing writes a separate cost log.
    cost_meter = install_cost_meter(run_id=run_id, monitor=run_monitor)
    # Receipted files read back changed (F26) are alerted on the run's own ledger.
    from auto_research.provenance.store import install_drift_alert

    install_drift_alert(run_monitor)
    if getattr(run_monitor, "cost_meter", None) is None:
        run_monitor.cost_meter = cost_meter
    if refusal is not None:
        await _refuse_resume(run_id, run_monitor, refusal, human_handler)
    for toolkit_name, entry in pruned:  # row K2: what the launch removed, or why it could not
        if isinstance(entry, str):
            await run_monitor.record("run", "pipeline.session.prune_error", level=2,
                                     summary=f"Launch: pruning the coding sessions of {toolkit_name} failed: {entry}",
                                     data={"toolkit": toolkit_name, "error": entry})
        else:
            await run_monitor.record("run", "pipeline.session.pruned", level=3,
                                     summary=f"Launch: removed {entry.branch} of {toolkit_name}, a run no longer running",
                                     data={"toolkit": toolkit_name, **entry._asdict()})
    if isinstance(views_pruned, str):  # row K7: the toolkit views no running run holds
        await run_monitor.record("run", "toolkit.view.prune_error", level=2,
                                 summary=f"Launch: pruning the toolkit views failed: {views_pruned}",
                                 data={"error": views_pruned})
    elif views_pruned:
        await run_monitor.record("run", "toolkit.view.pruned", level=5,
                                 summary=f"Launch: removed {len(views_pruned)} toolkit view(s) no running run holds",
                                 data={"views": [str(v) for v in views_pruned]})

    # Run the full launch checklist — which pings the channel — before any LLM (§9.8). The run reads
    # its configuration once, here, and binds its toolkit contract first, so the preflight, the
    # registry, the gate, the evidence predicate and the environments all read one contract.
    # The stores too (S4, ruling B): bound from the same configuration, each local one started and
    # reconciled before the preflight checks it; the run's store keys are held in `store_keys` from
    # here on and revoked whenever the run ends. One seam (`RunLaunch`) holds the step and its end,
    # so a cell driving roles outside the graph takes the same one.
    launch = RunLaunch(run_id, run_monitor)
    store_keys = launch.keys
    try:
        orch = await launch.start()
        if resume and launched is not None and launched.get("report_jobs") is not None:
            # A resume judges its reports by the jobs its launch recorded, whatever the file holds now.
            from auto_research.agents import report_jobs

            report_jobs.bind(launched["report_jobs"], run_id)
        if resume:
            await _record_torn_receipts(run_id, run_monitor)
            await _check_resumed_toolkits(run_id, run_monitor)
        # The topology (each seat's file, §9.4), before the preflight's paid checks: a refusal spends nothing.
        await check_seat_topology(run_id, seats, resume=resume, monitor=run_monitor, reviewer=reviewer,
                                  io_agent=io_agent, lead=lead, workers=workers, overseer=overseer)
        await run_preflight(human_handler=human_handler, monitor=run_monitor)
    except BaseException:
        await launch.end()
        # A failed launch closes the channel the ping opened (D1c): it is all that runs yet.
        await _close_connector(human_handler, run_monitor)
        raise

    # From here on, what the setup opens is closed leaf to root if a later setup step fails or a
    # stop lands mid-setup (D1d). Once the graph is built the run's own teardown (the `finally`
    # below) owns each of them, and the stack lets go.
    setup = contextlib.AsyncExitStack()
    setup.push_async_callback(_close_connector, human_handler, run_monitor)
    # The store keys after every process that holds them has closed (leaf to root), before the channel.
    setup.push_async_callback(launch.revoke)
    run_control: RunControl | None = None
    _restore_signals = None
    # The seats and what serves them, filled in as they are wired: a stop during the setup finds
    # the shells and the REPLs already started (D1e).
    wired = RunSeats()
    started = False  # `run.start` recorded: a failure from here on is the run's `run.error` (D1e)
    try:
        if max_iterations is None:
            max_iterations = int(orch.get("max_iterations", 3))
        tool_retry_cap = int(orch.get("tool_retry_cap", 3))
        sandbox_settings, env_error = await prepare_run_environments(run_id, orch, run_monitor)
        resolved_formats = report_formats_for(orch, report_formats)

        # Run-wide control (HITL /steer, /stop). Threaded onto every role + the consensus strategy;
        # the command channel writes to it. A steer is read cooperatively by the ReAct loops; a stop
        # cancels the task registered here, so it needs no cooperation from anything. Its inbox is
        # recorded on the run's ledger (step 5 R2c: the ledger is the run's checkpoint).
        run_control = RunControl(ledger=run_monitor)
        launch.hold(run_control)  # the keys, revoked by the stop's cleanup too (leaf to root)
        run_control.register_run_task(asyncio.current_task())
        cleaned = False  # set once a stop's (or a channel failure's) cleanup has torn the run down
        _restore_signals = _install_interrupt_signals(run_control) if install_signal_handlers else None

        # Every graph seat, wired as one function wires them for the run path and for the drivers
        # that run seats outside the graph; what it starts is closed by `setup` if a later step fails.
        await wire_seats(
            wired, run_id=run_id, orch=orch, keys=store_keys, monitor=run_monitor,
            run_control=run_control, sandbox_settings=sandbox_settings,
            closing=setup, human_handler=human_handler, reviewer=reviewer, io_agent=io_agent,
            lead=lead, workers=workers, retrieval=retrieval, seat_edits=seats, resume=resume,
            overseer=overseer,
        )
        reviewer, io_agent, lead, workers = wired.reviewer, wired.io_agent, wired.lead, wired.workers
        retrieval, registry = wired.retrieval, wired.registry
        if consensus is None:
            consensus = default_consensus(
                orch, run_id=run_id, monitor=run_monitor, registry=registry, pipeline=wired.pipeline,
                human_handler=human_handler, run_control=run_control,
            )

        await run_monitor.record(
            "run",
            "run.start",
            level=1,
            summary="Research run started",
            data={
                "run_id": run_id,
                "request": request,
                "max_iterations": max_iterations,
                "tool_retry_cap": tool_retry_cap,
                # Recorded so the end-of-run summary can point at them without rebuilding paths from
                # config — the digest stays derivable from the ledger alone, incl. on a replay.
                "run_dir": str(run_dir(run_id)),
                "monitor_jsonl": str(getattr(run_monitor, "jsonl_path", "") or ""),
                # The ledger is the run's checkpoint from this format on (a resume checks it).
                "ledger_format": LEDGER_FORMAT,
                # What a resume runs on (its request and max_iterations above, and these).
                "report_formats": resolved_formats,
                # Each report class's jobs, bound at the launch (row RC0); a resume binds these.
                "report_jobs": _bound_report_jobs(),
                # Each toolkit's own CI jobs (its ci.yaml at the launch commit, step 6 K3), with the
                # file's SHA-256; a resume whose toolkit's file changed is refused.
                "toolkit_ci": _bound_toolkit_ci(),
                # The run was launched with the overseer (recorded only then); a resume runs as recorded.
                **({"overseer": True} if overseer else {}),
            },
        )
        started = True
        if env_error is not None:
            await run_monitor.record(
                "run", "env.fingerprint.error", level=3,
                summary=f"Environment fingerprint unavailable: {env_error!r}", data={},
            )

        # Nothing is started here: every unit starts its processes at its first turn (step 5 R2g).

        # The ledger is the run's checkpoint (step 5 R2f): each node writes its position there; a
        # resume folds the state back from it and enters the graph where the run stopped.
        initial_state: dict[str, Any] = {
            "request": request,
            "report": None,
            "verdict": None,
            "verdicts": [],
            "arrived": "request",
            "human_rounds": 0,
            "lit_iterations": 0,
            "analysis_iterations": 0,
            "max_iterations": max_iterations,
        }
        start: Replay | None = None
        if resume:
            # Steps 3-7 of the resume sequence read and record; nothing runs a model before the start.
            start = await _restore_run(rows, wired, run_control, initial_state, max_iterations=max_iterations,
                                       report_formats=resolved_formats)
        graph = build_graph(
            reviewer=reviewer,
            io_agent=io_agent,
            retrieval=retrieval,
            workers=workers,
            lead=lead,
            consensus=consensus,
            max_iterations=max_iterations,
            registry=registry,
            monitor=run_monitor,
            run_id=run_id,
            receipts=ReceiptStore.for_run(run_dir(run_id)),
            report_formats=resolved_formats,
            human_handler=human_handler,
            position=Position(run_monitor, start=start),
        )
    except BaseException as exc:
        # The run ends here: it holds its contract and stores no longer (its keys are revoked below,
        # by the stop's cleanup or the setup's teardown).
        launch.release()
        # First, as the run's own teardown does (D8): a stop or a signal during the closes must
        # not cancel them and replace the setup's error with a bare cancel.
        if run_control is not None:
            run_control.register_run_task(None)
        if isinstance(exc, asyncio.CancelledError) and run_control is not None and run_control.stop_requested:
            # A stop during the setup takes a stop's path (D1e): the cleanup in this task, leaf to
            # root, recorded, its checklist sent, the connector closed last; the signal handlers
            # stay until it is done, as for a stop during the graph (a second signal is a no-op).
            outer_pending = take_stop(asyncio.current_task())
            try:
                await _interrupt_cleanup(
                    run_control, sandboxes=wired.sandboxes, mcp_client=wired.mcp_client,
                    human_handler=human_handler, monitor=run_monitor, outer_pending=outer_pending,
                    spawner=wired.spawner,
                )
            finally:
                if _restore_signals is not None:
                    _restore_signals()
            raise _user_interruption(run_control, run_id, run_monitor) from None
        if _restore_signals is not None:
            _restore_signals()
        try:
            if started and isinstance(exc, Exception):
                # Recorded as a failure inside the graph is (D1e), before the closes; a ledger
                # that cannot be written leaves the setup's error standing. The units end first (§9.7).
                await end_units(run_control, run_monitor, "the run's setup failed", wired.spawner)
                try:
                    await run_monitor.record("run", "run.error", level=1, summary="Research run failed",
                                             data={"error": repr(exc)})
                except Exception:  # noqa: BLE001
                    pass
                await _record_run_summary(run_monitor)
        finally:
            await setup.aclose()
        raise
    setup.pop_all()  # the run is under way: the `finally` below closes these from here on
    try:

        try:
            graph_input: dict[str, Any] = initial_state
            if start is not None:
                graph_input = {**start.state, "resume_at": start.resume_at}
                await run_monitor.record(
                    "run", "run.resume", level=1,
                    summary=(f"Resuming at {start.resume_at} (step {start.step})" if start.resume_at
                             else "Resume requested but no node ran — starting fresh"),
                    data={"run_id": run_id, "resume_at": start.resume_at, "step": start.step,
                          "in_flight": start.in_flight},
                )
                await _start_resumed(wired)
            final_state: dict[str, Any] = await graph.ainvoke(graph_input)
            # The graph is done: nothing may cancel this task from here on (a channel failure or
            # a stop arriving now is answered below or by the finished run, never by a cancel
            # landing in the teardown).
            run_control.register_run_task(None)
            if run_control.fatal is not None:
                # A channel task failed the run as its last node returned (D6).
                raise run_control.fatal
        except asyncio.CancelledError:
            fatal = run_control.fatal
            if fatal is not None and not run_control.stop_requested:
                # Ruling D6: a resumed seat's `ReactBudgetExhausted` cancelled the run task to
                # reach it. The interrupt's kill-and-repair runs (the authoring branch included),
                # recorded as the run's failure, and the run ends with it.
                outer_pending = take_stop(asyncio.current_task())
                # Awaited in this task, not shielded into another: the cancel that delivered the
                # failure is spent, `fail` and `interrupt` send no second one, and the MCP client
                # (an anyio cancel scope) must be closed by the task that opened it.
                # Set first: an outer cancel the cleanup re-raises must not run the teardown twice.
                cleaned = True
                await _interrupt_cleanup(
                    run_control,
                    sandboxes=wired.sandboxes,
                    mcp_client=wired.mcp_client,
                    human_handler=human_handler,
                    monitor=run_monitor,
                    fatal=fatal,
                    outer_pending=outer_pending,
                    spawner=wired.spawner,
                )
                raise fatal from None
            if not run_control.stop_requested:
                # Not ours: an outer cancel (kernel shutdown, a caller's timeout). The run ends with
                # it, after its whole teardown: an anyio cancel scope (the MCP client's) re-raises a
                # cancel still counted on this task at its exit (anyio #1214), so the count is spent,
                # as a stop's is, and this one CancelledError carries it out (a caller's
                # `asyncio.timeout` still reads it as its own).
                _spend_cancels(asyncio.current_task())
                raise
            # The cancellation was the delivery mechanism; it ends here.
            outer_pending = take_stop(asyncio.current_task())
            # A human stop (ruling D8: leaf to root). The cleanup runs in THIS task: the cancel
            # that delivered the stop is spent and `interrupt` sends no second one, and the MCP
            # client — an anyio cancel scope this task opened — can only be closed here. Shielding
            # it into another task failed that close and left the server running.
            cleaned = True  # first: an outer cancel the cleanup re-raises skips the `finally` teardown
            await _interrupt_cleanup(
                run_control,
                sandboxes=wired.sandboxes,
                mcp_client=wired.mcp_client,
                human_handler=human_handler,
                monitor=run_monitor,
                outer_pending=outer_pending,
                spawner=wired.spawner,
            )
            raise _user_interruption(run_control, run_id, run_monitor) from None
        except Exception as exc:
            # The run is ending with this error: a /stop or a channel failure now must not cancel
            # its teardown and replace the error with a bare cancel (D8).
            run_control.register_run_task(None)
            # A harness fault no notice told anyone of (the reviewer's: its parent is the human)
            # reaches the human before the run ends (§9.3.8).
            human_told = await _tell_human_of_fault(exc, human_handler)
            # The units end with the run (the resumed seats cancelled first), before its closing
            # record (§9.7).
            await end_units(run_control, run_monitor, "the run failed", wired.spawner)
            await run_monitor.record(
                "run",
                "run.error",
                level=1,
                summary="Research run failed",
                data={"error": repr(exc), **({"human_told": human_told} if human_told is not None else {})},
            )
            # A crashed run gets the same digest as a finished one — what it spent, how far it got,
            # what it authored. Guarded: a summary fault must never mask the real exception.
            await _record_run_summary(run_monitor)
            raise
        finally:
            run_control.register_run_task(None)
            if _restore_signals is not None:
                _restore_signals()
            if not cleaned:
                # A stop's cleanup already did all of this, bounded and recorded, and is not repeated.
                await end_run(
                    run_control, sandboxes=wired.sandboxes, mcp_client=wired.mcp_client,
                    launch=launch, human_handler=human_handler, monitor=run_monitor,
                    spawner=wired.spawner,
                )
    finally:
        # Whatever ended the run (an outer cancel in the teardown, a stop step that timed out): no key
        # it issued outlives it. Idempotent: nothing left, nothing done.
        await launch.end()
        await close_unit_instances(run_monitor, "the run ended", wired.spawner)  # idempotent: what is still open

    verdict = final_state["verdict"]
    await run_monitor.record(
        "run",
        "run.finish",
        level=1,
        summary="Research run finished",
        data={
            "run_id": run_id,
            "verdict": verdict,
            "lit_iterations": final_state.get("lit_iterations", 0),
            "analysis_iterations": final_state.get("analysis_iterations", 0),
            "human_rounds": final_state.get("human_rounds", 0),
            "cost_usd": cost_meter.total_usd,
        },
    )
    await _record_run_summary(run_monitor)
    return ResearchRun(
        request=request,
        verdict=verdict,
        final_state=final_state,
        monitor=run_monitor,
        research_report=final_state.get("research_report"),
        report_jsonl=final_state.get("report_jsonl"),
        report_latex=final_state.get("report_latex"),
        report_pdf=final_state.get("report_pdf"),
        report_html=final_state.get("report_html"),
    )


class ResumeRefused(PreflightError):
    """A refused resume (``graph.position.resume_refusal``, ``launch_mismatch``, a toolkit the run's
    receipts name that its contract no longer declares), raised before anything of the run is healed,
    wired or run: its earlier records stand (the CLI keeps a finished run's ``result.json``)."""


async def _record_torn_receipts(run_id: str, monitor: Any) -> None:
    """Record on the run's ledger the torn last line the receipt store's load cut off
    ``receipts.jsonl`` (``ReceiptStore.torn``; once: the line is gone from the record after)."""
    store = ReceiptStore.for_run(run_dir(run_id))
    torn, store.torn = store.torn, []
    if torn:
        await _record(monitor, TORN_EVENT, level=2,
                      summary=f"Resume: a torn last line of {store.ledger.name} was cut off (kept in receipts.torn)",
                      data={"file": store.ledger.name, "lines": [line.record() for line in torn]})


async def _check_resumed_toolkits(run_id: str, monitor: Any) -> None:
    """A resume's toolkit check (``toolkit_contract.check_resumed_toolkits``), before its preflight:
    a refusal is recorded on the run's ledger (``run.resume.refused``, level 1, as a failed preflight
    check is) and raised as the launch's ``PreflightError``, so a detached run's ledger says why."""
    from auto_research.toolkit_contract import check_resumed_toolkits

    try:
        check_resumed_toolkits(ReceiptStore.for_run(run_dir(run_id)).receipts())
    except RuntimeError as exc:
        await _record(monitor, "run.resume.refused", level=1, summary=f"Resume refused: {exc}",
                      data={"run_id": run_id, "error": str(exc)})
        raise ResumeRefused(f"Resume refused: {exc}") from exc


async def _refuse_resume(run_id: str, monitor: Any, refusal: str, human_handler: Any) -> None:
    """A refused resume (``graph.position.resume_refusal``: a ledger recorded before it became the
    run's checkpoint, or a finished run), before the launch: recorded on the run's ledger
    (``run.resume.refused``), the channel closed, raised as :class:`ResumeRefused`."""
    await _record(monitor, "run.resume.refused", level=1, summary=f"Resume refused: {refusal}",
                  data={"run_id": run_id, "error": refusal})
    await _close_connector(human_handler, monitor)
    raise ResumeRefused(f"Resume refused: {refusal}")


def _instances(seats: RunSeats) -> list[Any]:
    """Every unit instance of the run: the graph seats, then the spawned children restored."""
    children = getattr(seats.spawner, "children", None) or {}
    return [*seats.all, *(c.unit for c in children.values() if c.unit is not None)]


async def _restore_run(rows: Sequence[Mapping[str, Any]], seats: RunSeats, run_control: RunControl,
                       initial: Mapping[str, Any], *, max_iterations: int, report_formats: Sequence[str]) -> Replay:
    """Steps 3-7 of a resumed run (step 5 R2h; design R1 §2; CLAUDE.md §9.7 Resume), each one
    mechanism's replay over the ledger's ``rows``, in a fixed order, none calling another's; they read
    and record, and nothing runs a model:

    3-4. the spawn registry (``Spawner.restore``): its instance table and counts, each child wired again
         from its seat file, dormant (the graph seats were wired by ``wire_seats``);
    6.   every instance's driver (``Unit.restore``): its turns by key, its role state, its received
         citable scope and its kept turn; the door's replay (calls in flight answered as interrupted,
         drafts restored) runs where each turn the run stopped in goes on (``Unit._continuation``), so
         the conversation rebuilt there holds the answers; and the graph's position
         (``graph.position.replay``);
    7.   the channel: every pending inbox put back (``RunControl.restore_inbox``), before any child's
         re-issued report is put again (its id is then known and dropped), and each question to the
         human the run stopped during told to its asker (``SeatRouter.tell_unanswered``).

    Returns the graph's position; :func:`_start_resumed` is step 8."""
    from auto_research.hitl.router import open_queries
    from auto_research.run_control import inbox_state

    if seats.spawner is not None:
        await seats.spawner.restore(rows)
    for unit in _instances(seats):
        restore = getattr(unit, "restore", None)
        if callable(restore):
            restore(rows)
    position = replay(rows, initial=initial, state_type=ResearchState,
                      route=lambda node, state: route(node, state, max_iterations=max_iterations,
                                                      report_formats=report_formats))
    run_control.restore_inbox(inbox_state(rows))
    if seats.router is not None:
        await seats.router.tell_unanswered(open_queries(rows))
    return position


async def _start_resumed(seats: RunSeats) -> None:
    """Step 8 of a resumed run, once ``run.resume`` is recorded: each restored child's unfinished turn
    from its brief goes on (``Spawner.resume_children``), and every instance is restarted on the
    channel (``SeatRouter.restart``: a resume of its kept turn the run stopped in goes on; an idle seat
    holding a text that wakes it is resumed). The graph seats' turns go on as the graph re-enters the
    node the run stopped in (step 9)."""
    if seats.spawner is not None:
        await seats.spawner.resume_children()
    if seats.router is not None:
        for unit in _instances(seats):
            key = getattr(unit, "agent_key", None)
            if key:
                seats.router.restart(key)


# Per-step bounds on interrupt cleanup. Generous enough for a real kill or connector close, short
# enough that a wedged step (a git lock, a D-state child on NFS) never turns an interrupt into a
# hang — the failure the interrupt design exists to remove. The git reset gets more room because it
# is the one step whose omission costs something beyond this run (a dirty authoring branch).
_INTERRUPT_STEP_TIMEOUT_S = 10.0
_INTERRUPT_RESET_TIMEOUT_S = 30.0


def _install_interrupt_signals(run_control: RunControl):
    """Route SIGINT/SIGTERM to :meth:`RunControl.interrupt`; return a restore callable.

    Installed **only** when the caller owns the process (the CLI and the detached backend), never
    by a library caller. Uses the loop's signal API rather than ``signal.signal`` so the handler
    runs as a loop callback — a signal handler cannot await, and the interrupt needs the loop to
    schedule the cancellation. Degrades to a no-op wherever handlers cannot be installed (a
    non-main thread, or a platform without them) rather than refusing to run.
    """
    loop = asyncio.get_running_loop()
    installed: list[int] = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(
                sig, lambda s=sig: run_control.interrupt(f"signal {s.name}", by="signal")
            )
            installed.append(sig)
        except (NotImplementedError, RuntimeError, ValueError):  # non-main thread / unsupported
            continue

    def restore() -> None:
        for sig in installed:
            try:
                loop.remove_signal_handler(sig)
            except Exception:  # noqa: BLE001 — teardown must never mask a result
                pass

    return restore


async def _close_connector(human_handler: Any, monitor: Any) -> None:
    """Close the human-channel connector at a run's end or a failed launch (D1c); a close that
    raises is recorded, never the run's outcome. A handler with no close is left as it is."""
    closer = (getattr(human_handler, "aclose", None) or getattr(human_handler, "shutdown", None)
              or getattr(human_handler, "close", None))
    if closer is None:
        return
    try:
        closed = closer()
        if asyncio.iscoroutine(closed) or isinstance(closed, asyncio.Future):
            # Bounded as a stop's cleanup bounds it (a Telegram updater's stop can wait on one
            # last `getUpdates`).
            await asyncio.wait_for(closed, timeout=_INTERRUPT_STEP_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 — the run's own outcome stands
        try:
            await monitor.record("run", "run.teardown.connector_error", level=2,
                                 summary=f"The human-channel connector did not close: {exc!r}",
                                 data={"error": repr(exc)})
        except Exception:  # noqa: BLE001
            pass


async def _closed(what: str, close: Any, monitor: Any) -> None:
    """One teardown close (D1e): a close that raises is recorded as ``run.teardown.<what>_error``
    and never replaces the run's own outcome."""
    try:
        result = close()
        if asyncio.iscoroutine(result) or isinstance(result, asyncio.Future):
            await result
    except Exception as exc:  # noqa: BLE001 — the run's own outcome stands
        try:
            await monitor.record("run", f"run.teardown.{what}_error", level=2,
                                 summary=f"The run's {what} did not close: {exc!r}",
                                 data={"error": repr(exc)})
        except Exception:  # noqa: BLE001
            pass


def _user_interruption(run_control: RunControl, run_id: str, monitor: Any) -> UserInterruptionError:
    """What a stopped run raises to its caller: the reason, who stopped it, and its artifacts."""
    return UserInterruptionError(
        run_control.stop_reason,
        by=run_control.stopped_by or "human",
        artifacts={"run_dir": str(run_dir(run_id)), "ledger": str(monitor.jsonl_path or "")},
    )


async def _tell_human_of_fault(exc: BaseException, human_handler: Any) -> bool | None:
    """Tell the human of a harness fault that ends the run untold (``HarnessFault.told`` unset:
    the reviewer's, whose parent is the human, §9.3.8). ``None`` for any other error; else whether
    the connector's ``notify`` took the notice (a failed notice is recorded as untold)."""
    from auto_research.harness.loop import HarnessFault, safe_str

    if not isinstance(exc, HarnessFault) or exc.told is not None:
        return None
    notify = getattr(human_handler, "notify", None)
    if notify is None:
        return False
    text = (
        f"{exc.agent}'s turn ended on a fault in the runtime's own code "
        f"({type(exc.cause).__name__} while running {exc.tool or 'the loop'}: "
        f"{safe_str(exc.cause)[:300]}). The run ends here; nothing was filed for that turn."
    )
    try:
        result = notify(text)
        if hasattr(result, "__await__"):
            await result
    except Exception:  # noqa: BLE001 — the run's own error stands; the notice is recorded as untold
        return False
    exc.told = "human"
    return True


async def _interrupt_cleanup(
    run_control: RunControl,
    *,
    sandboxes: Sequence[PersistentSandbox],
    mcp_client: MCPToolClient | None,
    human_handler: HumanHandler | None,
    monitor: RunMonitor,
    fatal: BaseException | None = None,
    outer_pending: bool = False,
    spawner: Any = None,
) -> None:
    """Deterministic teardown for a human interrupt, leaf to root (ruling D8). **No model is
    called from here.** Runs in the run task, which opened the MCP client it closes.

    Order: the agents (resumed seats) → the spawned children, leaf to root (`Spawner.close`) → each sandbox → the authoring branch
    (coder disconnected, tree reset, patch saved) → the MCP client → the ledger's closing record
    and summary → the landing checklist to the human (``notify``) → the HITL connector, last, since
    it is the channel. Every step is bounded and recorded (``run.interrupt.step`` /
    ``step_error`` / ``step_timeout`` / ``step_skipped`` with its reason); none is skipped without
    one. The checklist lists them in this order, ✓ or ✗ with the reason.

    Also the teardown of a run a channel failure ends (``fatal``, ruling D6): the same kill and
    repair, recorded as ``run.error`` rather than ``run.interrupted``.

    Why this order: *nothing may be able to write to the toolkit when the toolkit is repaired.*
    Resetting the authoring branch while the coder subprocess or a gate pytest run is still alive
    just lets them dirty it again a moment later. The repair is ``AuthoringSession.aclose()``'s
    existing failure path, reached here because its own ``finally`` sits inside the cancelled
    scope.

    Every step is bounded and guarded: a wedged step (a git lock, a D-state child on NFS, a
    connector waiting on the network) logs and yields to the next, because an interrupt that hangs
    in teardown is the failure this design exists to remove. A branch left dirty by a timeout is
    caught by the next launch's clean-tree preflight and by the resume-time heal.
    """

    steps: list[tuple[str, bool, str]] = []  # (what, done, detail), in teardown order
    # An outer cancel (a caller's timeout, a kernel interrupt) arriving mid-cleanup is held until
    # every step has run, then honoured: the cleanup is not shielded (it must run in this task),
    # so without this one cancel would abort it part-way with nothing recorded.
    me = asyncio.current_task()
    entry = me.cancelling() if me is not None else 0
    # An outer cancel that arrived together with the stop's own (the caller set it pending before
    # this ran) is honoured at the end too.
    outer: list[int] = [1] if outer_pending else []

    async def _step(what: str, name: str, coro, timeout: float | None = None) -> bool:
        """Run one bounded step; record it, and its line for the checklist, whatever happens."""
        limit = timeout or _INTERRUPT_STEP_TIMEOUT_S
        try:
            await asyncio.wait_for(coro, timeout=limit)
        except asyncio.CancelledError:
            if me is not None and me.cancelling() > entry:
                me.uncancel()
                outer.append(1)
                reason = "interrupted by an outer cancel; the cleanup went on"
            else:
                reason = "the step was cancelled"
            await _record(monitor, "run.interrupt.step_error", level=2,
                          summary=f"Interrupt cleanup step '{name}' cancelled — continuing",
                          data={"step": name, "error": reason})
            steps.append((what, False, reason))
            return False
        except (TimeoutError, asyncio.TimeoutError) as exc:
            # The step's own bound says what was still running; the outer bound says only that.
            detail = str(exc) or f"timed out after {limit:.0f}s"
            await _record(monitor, "run.interrupt.step_timeout", level=2,
                          summary=f"Interrupt cleanup step '{name}' timed out — continuing",
                          data={"step": name, "timeout_s": limit, "detail": detail})
            steps.append((what, False, detail))
            return False
        except Exception as exc:  # noqa: BLE001 — one failed step never blocks the rest
            await _record(monitor, "run.interrupt.step_error", level=2,
                          summary=f"Interrupt cleanup step '{name}' failed — continuing",
                          data={"step": name, "error": repr(exc)})
            steps.append((what, False, f"{type(exc).__name__}: {exc}"[:200]))
            return False
        await _record(monitor, "run.interrupt.step", level=3,
                      summary=f"Interrupt cleanup step '{name}' done", data={"step": name})
        steps.append((what, True, ""))
        return True

    async def _skipped(what: str, name: str, reason: str) -> None:
        await _record(monitor, "run.interrupt.step_skipped", level=3,
                      summary=f"Interrupt cleanup step '{name}' skipped: {reason}",
                      data={"step": name, "reason": reason})
        steps.append((what, False, f"skipped: {reason}"))

    # Leaf to root (ruling D8): what runs inside the run first, then what it runs in, the channel
    # to the human last. Every step is attempted and bounded; a failed or skipped one is recorded
    # with its reason and the next one still runs.
    #
    # 1 — the agents. The spawned units, deepest first, each with its processes (the stop's own step
    # ran it before the run task's cancel; idempotent); seats resumed by a message run their own
    # loops beside the run task (E12); the run task's own turns already ended with the cancel that
    # delivered the stop.
    if spawner is not None:
        await _step("child units closed leaf to root", "close_child_units", spawner.close(),
                    timeout=_INTERRUPT_STEP_TIMEOUT_S + 1)
    await _step("agents interrupted and closed", "cancel_resumed_seats",
                run_control.cancel_resumed(timeout=_INTERRUPT_STEP_TIMEOUT_S),
                timeout=_INTERRUPT_STEP_TIMEOUT_S + 1)
    await close_unit_instances(monitor, "the run failed" if fatal is not None else "the run was stopped",
                               spawner)

    # 2 — every process that can still write: each sandbox REPL and its descendants.
    if sandboxes:
        for index, sandbox in enumerate(sandboxes):
            await _step(f"sandbox {index} killed", f"kill_sandbox_{index}", sandbox.kill_now())
    else:
        await _skipped("sandboxes killed", "kill_sandboxes", "this run started no sandbox")

    # 3 — the toolkit: every open coding session, leaf to root (row K5: each kind B group before its
    # holder's ancestors), disconnects its coder, then resets its tree to the attempt's base ref
    # (saving the discarded work as a patch). Nothing can write to it any more.
    held = open_sessions(run_control, spawner)
    run_control.authoring_sessions = {}  # idempotent: never reset twice
    for index, (name, session) in enumerate(held):
        label, key = (("authoring branch reset", "authoring_reset") if len(held) == 1
                      else (f"authoring branch reset ({name})", f"authoring_reset_{index}"))
        mark = _ledger_mark(monitor)
        raised: list[BaseException] = []

        async def _close() -> None:
            try:
                await session.aclose()
            except Exception as exc:
                raised.append(exc)
                raise

        closed = await _step(label, key, _close(), timeout=_INTERRUPT_RESET_TIMEOUT_S)
        new = _ledger_since(monitor, mark)
        # `aclose` raises a failed disconnect only after its reset ran (C2b), so the reset and the
        # disconnect are two facts on the checklist (C2d). The reset line is read from the ledger
        # only when the close ran through: it returned, or it raised that disconnect error itself
        # (a timeout or a cancel mid-close keeps the step's own failure).
        dropped = [e for e in new if e.get("event") == "coder.disconnect.error"]
        through = closed or bool(
            raised and dropped and repr(raised[-1]) == (dropped[-1].get("data") or {}).get("error")
        )
        if through:
            # `aclose` reports a failed reset as an event, never a raise: read what it recorded.
            failed = [e for e in new if e.get("event", "").endswith(".error")
                      and e.get("event", "").startswith("coder.") and e not in dropped]
            patches = [e["data"]["patch"] for e in new
                       if e.get("event") == "coder.tree_reset" and (e.get("data") or {}).get("patch")]
            unsaved = [e for e in new if e.get("event") == "coder.tree_reset"
                       and (e.get("data") or {}).get("save_error")]
            if failed:
                steps[-1] = (steps[-1][0], False, failed[-1].get("summary", "reset failed"))
            elif unsaved:  # the tree was reset; its patch could not be saved (C2c)
                steps[-1] = (steps[-1][0], True, "reset; saving its patch failed")
            elif patches:
                steps[-1] = (steps[-1][0], True, f"patch saved: `{patches[-1]}`")
            elif not any(e.get("event") == "coder.tree_reset" for e in new):
                steps[-1] = (steps[-1][0], True, "nothing to reset: no unbanked changes")
            else:
                steps[-1] = (steps[-1][0], True, "")
        if dropped:
            steps.append(("coder disconnected", False, dropped[-1].get("summary", "disconnect failed")))
    if not held:
        await _skipped("authoring branch reset", "authoring_reset", "no tool was being authored")
    # Sessions whose close raised earlier (C2c): closed again, each its own bounded step.
    leftover, run_control.unclosed_sessions = run_control.unclosed_sessions, []
    for index, left in enumerate(leftover):
        await _step(f"unclosed coding session {index} closed", f"close_unclosed_{index}",
                    left.aclose(), timeout=_INTERRUPT_RESET_TIMEOUT_S)

    # 4 — the tools server (the shell): closed by this task, which opened it.
    if mcp_client is not None:
        await _step("MCP closed", "mcp_shutdown", mcp_client.shutdown())
    else:  # a stop during the setup, before the tools server was made (D1e)
        await _skipped("MCP closed", "mcp_shutdown", "this run started no tools server")

    # 4b — the store keys the run issued (S4): nothing that holds them runs any more.
    credentials = getattr(run_control, "credentials", None)
    if credentials is not None and credentials.pending():
        # Each key is a few IAM calls and a login's sessions ended (up to 5 s): the reset's budget.
        await _step("store keys revoked", "revoke_store_keys", credentials.revoke_all(),
                    timeout=_INTERRUPT_RESET_TIMEOUT_S)
    else:
        await _skipped("store keys revoked", "revoke_store_keys", "this run holds no store keys")

    # 5 — the record, then the checklist to the human while the channel is still open.
    if fatal is not None:
        await _record(
            monitor, "run.error", level=1, summary="Research run failed",
            data={"error": repr(fatal), "from": "channel"},
        )
    else:
        await _record(
            monitor, "run.interrupted", level=1,
            summary=f"Run interrupted by {run_control.stopped_by or 'human'} — no report composed",
            data={"reason": run_control.stop_reason, "by": run_control.stopped_by},
        )
    await _record_run_summary(monitor)
    # Commands still running when the channel closes are cancelled with it: listed, not silent.
    in_flight = getattr(human_handler, "in_flight_commands", None)
    cancelled = list(in_flight()) if callable(in_flight) else []
    if cancelled:
        await _record(monitor, "run.interrupt.commands_cancelled", level=3,
                      summary=f"Commands cancelled by the stop: {', '.join(cancelled)}",
                      data={"commands": cancelled})
    notify = getattr(human_handler, "notify", None)
    if notify is not None:
        await _step("checklist sent", "stop_checklist",
                    notify(_stop_checklist(steps, fatal, cancelled)))
    elif human_handler is not None:
        await _skipped("checklist sent", "stop_checklist", "the connector cannot post a notice")

    # 6 — the channel itself, last: nothing after it can reach the human.
    closer = (getattr(human_handler, "aclose", None) or getattr(human_handler, "shutdown", None)
              or getattr(human_handler, "close", None))
    if closer is not None:
        await _step("HITL connector closed", "hitl_shutdown", closer())
    elif human_handler is not None:
        await _skipped("HITL connector closed", "hitl_shutdown", "the connector has no close")
    if outer or (me is not None and me.cancelling() > entry):
        while me is not None and me.cancelling() > entry:
            me.uncancel()  # one CancelledError carries it; the count returns to where it was
        raise asyncio.CancelledError("an outer cancel arrived during the stop's cleanup")


def _ledger_mark(monitor: RunMonitor) -> tuple[int, int]:
    """Where the ledger ends now: (the byte after its last complete line, in-memory event count).
    A line still being written is left to the window after the mark."""
    path = getattr(monitor, "jsonl_path", None)
    return (ledger_end(path) if path is not None else 0), len(getattr(monitor, "events", ()))


def _ledger_since(monitor: RunMonitor, mark: tuple[int, int]) -> list[dict]:
    """The events recorded after ``mark``: from the JSONL (every level; complete lines only), else
    from memory."""
    path = getattr(monitor, "jsonl_path", None)
    if path is not None and path.exists():
        return list(read_rows(path, start=mark[0], end=ledger_end(path)))
    return [e.model_dump(mode="json") for e in list(getattr(monitor, "events", ()))[mark[1]:]]


def _spend_cancels(task: asyncio.Task | None) -> bool:
    """Spend any cancel still counted on ``task`` after the stop's own was delivered — an outer
    cancel (a caller's timeout) that landed with it — and say whether there was one, so the
    cleanup runs whole and honours it at the end."""
    pending = False
    while task is not None and task.cancelling() > 0:
        task.uncancel()
        pending = True
    return pending


def _stop_checklist(
    steps: list[tuple[str, bool, str]], fatal: BaseException | None, cancelled: list[str] = (),
) -> str:
    """The landing message: every teardown step so far, in order — ✓, ✗ with the reason it failed,
    or – with the reason it was skipped — then the commands the stop cancelled."""

    def line(what: str, done: bool, detail: str) -> str:
        if detail.startswith("skipped: "):
            return f"{what} – skipped ({detail.removeprefix('skipped: ')})"
        return f"{what} {'✓' if done else '✗'}" + (f" ({detail})" if detail else "")

    by = "the failure" if fatal is not None else "/stop"
    parts = [line(*step) for step in steps] + [
        f"{command} answer – cancelled by {by}" for command in cancelled
    ]
    head = (
        f"The run failed ({type(fatal).__name__}: {fatal}); cleanup:"
        if fatal is not None else "/stop landed; cleanup:"
    )
    ok = all(done or detail.startswith("skipped") for _, done, detail in steps)
    tail = "cleanup complete" if ok else "cleanup finished with failures"
    return f"{head}\n" + " → ".join([*parts, tail])


async def _record_run_summary(monitor: RunMonitor) -> None:
    """Derive the end-of-run digest from the run's own event stream and record it as one
    ``run.summary`` event, so the stream/follower/notebook all end on the same block.

    Derived from the **JSONL** when there is one: ``cost.call`` events are level 10, so below
    chatter 10 the per-role cost breakdown exists only in the log. Fully guarded — a summary
    failure never changes a run's outcome (the [J2] rationale).
    """

    from auto_research.monitor.summary import build_run_summary, summarize_jsonl

    try:
        path = getattr(monitor, "jsonl_path", None)
        summary = summarize_jsonl(path) if path else build_run_summary(monitor.events)
        await monitor.record(
            "run",
            "run.summary",
            level=1,
            summary=(
                f"Run summary: {summary.get('status', 'unknown')}, "
                f"${float(summary.get('cost_usd', 0.0)):.4f}"
            ),
            data=summary,
        )
    except Exception:  # noqa: BLE001 — the digest is observability, never a run outcome
        pass
    await _record_run_metrics(monitor)


async def _record_run_metrics(monitor: RunMonitor) -> None:
    """Record the run's counters (``monitor.metrics.run_metrics`` over its ledger and receipt store)
    as one ``run.metrics`` line, after ``run.summary``; a ledger-less monitor records none. A failure
    to compute them is recorded on that line (``{"error": …}``), never a run outcome."""
    from auto_research.monitor.metrics import METRICS_EVENT, ledger_metrics, run_receipts

    path = getattr(monitor, "jsonl_path", None)
    if not path:
        return
    try:
        metrics = ledger_metrics(path, store=run_receipts(getattr(monitor, "run_id", None)))
        line = (f"Run metrics: {sum(metrics['reports'].values())} accepted report(s), "
                f"{metrics['citations']['evidence']} evidence citation(s), ${metrics['cost_usd']:.4f}")
    except Exception as exc:  # noqa: BLE001 — the counters are observability, never a run outcome
        metrics, line = {"error": repr(exc)}, f"Run metrics could not be computed: {exc!r}"
    try:
        await monitor.record("run", METRICS_EVENT, level=1, summary=line, data=metrics)
    except Exception:  # noqa: BLE001 — a ledger that cannot take the line ends the run as it was
        pass

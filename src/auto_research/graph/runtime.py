"""The run path: launch a topology of seats, run the router, end the run (step 6a row S)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
from collections.abc import Collection, Mapping, Sequence
import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from auto_research import config_paths, run_lock
from auto_research.preflight import PreflightError, run_preflight
from auto_research.hitl import HumanHandler, resolve_handler
from auto_research.agents.roles import UNIT_CLASSES, AnalystAgent, LibrarianIOAgent
from auto_research.graph.router import (
    RouteState,
    Router,
    launch_mismatch,
    recorded_launch,
    resume_refusal,
    route_replay,
)
from auto_research.run_control import RunControl, UserInterruptionError
from auto_research.monitor import RunMonitor
from auto_research.monitor.events import LEDGER_FORMAT, TORN_EVENT, ledger_end, read_rows
from auto_research.models import resolve
from auto_research.observability import install_cost_meter
from auto_research.retrieval import RetrievalBackend, SqliteRetrievalBackend
from auto_research.sandbox.mcp_client import MCPToolClient
from auto_research.sandbox.persistent import PersistentSandbox
from auto_research.units.run import Run, stopped_set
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
from auto_research.agents.roles import _model_label
from auto_research.sandbox.workspace import (
    create_run_workspace,
    ledger_dir,
    run_dir,
)
from auto_research.schemas import ResearchRequest, ReviewerReport
from auto_research.schemas.topology import Topology, default_topology
from auto_research.storage import Storage


@dataclass(frozen=True)
class ResearchRun:
    """Result object returned by the monitored library entry."""

    request: ResearchRequest
    verdict: Any  # the root's last filed report (a ReviewerReport at a root holding the human edge)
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
    """``run_id`` no longer holds the bound contract (its run ended, however it ended); when no run of
    this process holds it any more, the data set pins go with it (``toolkit_contract.release_data_pins``),
    so outside a launch none is bound."""
    from auto_research import toolkit_contract

    _CONTRACT_RUNS.discard(run_id)
    if not _CONTRACT_RUNS:
        toolkit_contract.release_data_pins()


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

    return toolkit_contract.data_sets_record(toolkit_contract.bound_ci())


async def bind_run_data_sets(orch: dict[str, Any], run_id: str, monitor: Any, recorded: Any = None) -> None:
    """Pin the toolkits' declared data sets for the run (module data_sets), after the store launch step
    (whose reconcile moves "current") and before the preflight: a fresh launch pins each to the current
    product of the store a CI test run mirrors (``toolkit_contract.resolve_data_pins``); a resume binds
    the pins its launch recorded (``recorded``, ``run.start``'s ``toolkit_ci``) and never resolves again.
    While another run of this process holds the contract, a fresh launch shares its pins, and a resume
    recording other pins is refused, as a changed ``ci.yaml`` is (:func:`bind_run_contract`). A declared
    set the store lacks is bound as missing (preflight ``toolkit_data_sets`` refuses it); a store that does
    not answer is recorded (``store.launch.error``) and raised."""
    from auto_research import toolkit_contract

    shared = toolkit_contract.bound_data_pins() if _CONTRACT_RUNS - {run_id} else None
    if recorded is None and shared is not None:
        return
    if recorded is not None:
        pins, missing = toolkit_contract.recorded_data_pins(recorded), {}
    else:
        try:
            pins, missing = await asyncio.to_thread(toolkit_contract.resolve_data_pins, orch)
        except Exception as exc:
            await _record(monitor, "store.launch.error", level=1,
                          summary=f"The toolkits' data sets could not be pinned: {exc}", data={"error": repr(exc)})
            raise
    if shared is not None and pins != shared:
        raise RuntimeError(f"run {run_id}: the data sets its launch recorded differ from those run(s) "
                           f"{sorted(_CONTRACT_RUNS - {run_id})} in this process run on; resume it when they "
                           "finish, or in a process of its own")
    toolkit_contract.bind_data_pins(pins, missing)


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


def _recorded_prices() -> dict[str, Any]:
    """``{"prices": …}``: the price map the run's meter was bound to at the launch, else nothing."""
    from auto_research.observability.costs import current_cost_meter

    meter = current_cost_meter()
    prices = meter.prices if meter is not None else None
    return {"prices": prices.model_dump(mode="json")} if prices is not None else {}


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


async def sweep_dead_runs(store: Any, run_id: str, monitor: Any) -> list[str]:
    """Revoke the keys every other run holds in ``store`` whose process is known gone here
    (``run_lock.gone``: its lock file in this runtime dir, nobody holding it; coordinator ruling: a run is
    dead when its process is); a run with no lock here (another runtime dir sharing the store, or a run
    from before the lock) is left alone. Recorded per run (``store.credentials.sweep``; a failed revoke at level 2,
    the run goes on: its own keys are not affected). Returns the runs revoked."""
    from auto_research.store import keys

    swept = []
    for run, principals in (await keys.live_runs(store)).items():
        if run == run_id or not run_lock.gone(run):
            continue
        try:
            for name in principals:
                # Again before each: a resume of the run (same principals) holds its lock before it
                # issues anything, so it is seen here and its fresh keys stay.
                if not run_lock.gone(run):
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
    preflight's checks; then every retire a unit made whose deletion is unrecorded (cut short) is completed
    on that login (``store.retire.complete_unit_retires``), each a ``store.retire.completed`` line. A store
    the configuration refuses is left to the preflight, which names why. A
    failure is recorded (``store.launch.error``) and raised; servers that do not start or answer are
    raised as :class:`StoreNotReady`."""
    from auto_research.store import catalog, health, launch
    from auto_research.store.config import LocalStore
    from auto_research.store.reconcile import reconcile
    from auto_research.store.retire import complete_unit_retires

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
            async with await catalog.aconnect(credentials.dsn(), autocommit=True) as conn:
                report = await reconcile(store, run=run_id, conn=conn, s3=credentials)
                await _record(monitor, "store.reconcile", level=2, summary=f"Store {store.name} reconciled",
                              data={"store": store.name, "report": _plain(report)})
                for done in await complete_unit_retires(store, conn=conn):
                    await _record(monitor, "store.retire.completed", level=2,
                                  summary=f"Store {store.name}: the retire of {done.recipe_hash[:12]} by "
                                          f"{done.unit['instance']} of run {done.unit['run']} completed"
                                          + (f", {len(done.left)} version(s) left" if done.left else ""),
                                  data={"store": store.name, "recipe": done.recipe_hash, "unit": done.unit,
                                        "deleted": done.deleted, "absent": done.absent, "left": done.left})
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

    ``start()`` holds the run's lock (``run_lock.hold``, re-entrant; ``release()`` lets go of it), reads
    the configuration once,
    binds the toolkit contract and the stores to the run (:func:`bind_run_contract`,
    :func:`bind_run_stores`), takes :func:`start_run_stores` with the run's keys (``keys``, a
    ``store.keys.RunKeys``) and pins the toolkits' data sets (:func:`bind_run_data_sets`; ``recorded_ci``,
    a resume's recorded ``toolkit_ci`` given at construction, binds its pins as recorded); it returns the
    configuration. ``hold(control)`` hands the keys to the
    run's stop channel (``RunControl.credentials``), so a stop's cleanup revokes them in its order.
    ``revoke()`` revokes every key (recorded, ``run.teardown.credentials_error`` on a failure, never
    raised; idempotent); ``release()`` lets go of the contract and the stores; ``end()`` does both,
    revoke first. As an async context manager it starts on entry (a failed start ends at once) and
    ends on exit, however the block ends. A store that cannot serve raises :class:`StoreNotReady`
    from ``start``, so a caller tells it from any other failure of the start."""

    def __init__(self, run_id: str, monitor: Any, recorded_ci: Any = None) -> None:
        from auto_research.store.keys import RunKeys

        self.run_id, self.monitor, self.recorded_ci = run_id, monitor, recorded_ci
        self.keys = RunKeys(run_id)
        self.orch: dict[str, Any] | None = None
        self._lock = contextlib.ExitStack()

    async def start(self) -> dict[str, Any]:
        # The run's lock (row L, re-entrant: run_research holds it already): a caller driving units outside
        # run_research (a live cell, the oracle's drivers) holds it too, so a later launch's sweep and prunes
        # read its run as ended once its process is gone (``run_lock.gone``), however it ended.
        self._lock.enter_context(run_lock.hold(self.run_id))
        self.orch = config_paths.load_orchestration_config()
        bind_run_contract(self.orch, self.run_id)
        bind_run_stores(self.orch, self.run_id)
        bind_run_report_jobs(self.orch.get("report_jobs"), self.run_id)
        await start_run_stores(self.run_id, self.keys, self.monitor)
        # The toolkits' data sets, pinned once the store reconciled "current"; a resume's as recorded.
        await bind_run_data_sets(self.orch, self.run_id, self.monitor, self.recorded_ci)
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
        self._lock.close()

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


def read_topology(path: str | Path) -> Topology:
    """The topology a YAML or JSON file holds (``Topology``'s serialized form), validated."""
    from auto_research.config_paths import load_yaml

    return Topology.model_validate(load_yaml(Path(path).read_text(encoding="utf-8")))


def configured_topology() -> Topology:
    """The configuration's default team (main's ruling S2-8): ``config/topology.yaml``
    (``config_paths.topology_yaml``), which names each seat's model member; a configuration holding no
    such file runs ``schemas.topology.default_topology`` (each seat on its definition's role's first
    member, :func:`launch_topology`)."""
    path = config_paths.topology_yaml()
    return read_topology(path) if path.is_file() else default_topology()


def check_topology_file() -> None:
    """Launch preflight ``topology``: the configuration's ``topology.yaml`` (:func:`configured_topology`),
    when present, reads and passes the launch's seat checks (``units.seats.topology_definitions``:
    definitions, edits and the members they name, caps, sources, reach, grants and their coding
    pipeline's vendors), so a run launched with no topology cannot start on a team that does not
    launch. Raises naming the file."""
    path = config_paths.topology_yaml()
    if not path.is_file():
        return
    try:
        _seat_definitions(launch_topology(path), overseer=False)  # the file's seats; the overseer is no seat of it
    except Exception as exc:
        raise RuntimeError(f"{path}: {exc}") from exc


def launch_topology(topology: Any = None) -> Topology:
    """The run's topology (step 6a row S): ``topology`` as given (a ``Topology``, its serialized mapping,
    or a YAML/JSON file's path), else the configuration's (:func:`configured_topology`), each seat whose
    edits name no model given its definition's model role's first member, ``<role>/<member>``
    (``units.spawn.default_model``): every seat names the member it runs, read where the configuration is."""
    from auto_research.units.spawn import default_model

    if topology is None:
        topology = configured_topology()
    elif isinstance(topology, (str, Path)):
        topology = read_topology(topology)
    elif not isinstance(topology, Topology):
        topology = Topology.model_validate(topology)
    seats = tuple(seat if "model" in seat.edits else
                  seat.model_copy(update={"edits": {**seat.edits, "model": default_model(seat.definition)}})
                  for seat in topology.seats)
    return topology.model_copy(update={"seats": seats})


def _seat_classes(topology: Topology) -> dict[str, type]:
    """Each seat of ``topology`` as the unit class its definition runs (``agents.roles.UNIT_CLASSES``; a
    definition no class runs is left to the topology check)."""
    return {seat.name: UNIT_CLASSES[seat.definition] for seat in topology.seats
            if seat.definition in UNIT_CLASSES}


def _seat_members(topology: Topology) -> dict[str, Any]:
    """The model member (``RoleModelConfig``) each seat runs: the one its ``model`` edit names
    (:func:`launch_topology` names one on every seat), else its definition's model's first. Read by the
    seat checks (``units.seats.seat_definitions``): a seat holding a coding pipeline grant is checked
    against its member's vendor (row K6)."""
    from auto_research.units.definitions import definition_of

    members: dict[str, Any] = {}
    for seat in topology.seats:
        try:
            model = seat.edits.get("model") or definition_of(seat.definition).model
            members[seat.name] = resolve(model).handles[0].config
        except Exception:  # noqa: BLE001 — an unknown model or definition is the seat check's to name
            continue
    return members


def _seat_definitions(topology: Topology, overseer: bool = True) -> dict[str, Any]:
    """Each seat's definition as the launch checks it (``units.seats.topology_definitions``), and the
    overseer's, its template unedited (row ON: in every run; ``overseer=False`` only for a resumed run
    launched without it)."""
    from auto_research.units.definitions import definition_of
    from auto_research.units.overseer import OVERSEER, OverseerAgent
    from auto_research.units.seats import seat_definitions, topology_definitions

    definitions = topology_definitions(topology, classes=_seat_classes(topology), members=_seat_members(topology))
    if overseer:
        definitions.update(seat_definitions({OVERSEER: definition_of(OverseerAgent.definition_name)}, None,
                                            classes={OVERSEER: OverseerAgent}))
    return definitions


async def check_seat_topology(
    run_id: str,
    topology: Topology,
    *,
    resume: bool,
    monitor: Any,
    overseer: bool = True,
    human_attended: bool = False,
) -> dict[str, Any]:
    """The launch's topology checked before the preflight's paid checks (``run_research``): a resume
    whose seat files exist reads them against the run's seat record; else every seat as the launch
    checks it (``units.seats.topology_definitions``: definitions, edits, caps, sources, reach, grants)
    and the overseer's seat (every run's, row ON; ``overseer=False`` only for a resumed run launched
    without it). Nothing is written. A human channel given to a run whose root holds no human edge is refused
    (``human_attended``; main's ruling: nothing would ever reach that human). Returns each seat's definition (instance -> ``UnitDefinition``, its edits applied), which
    the preflight's checks read beside the templates (``units.definitions.launch_seats``). A refusal is
    recorded on the ledger (``unit.seat.refused``) and raised as ``units.seats.SeatError``."""
    from auto_research.units.overseer import OVERSEER
    from auto_research.units.seats import read_seats, seats_dir

    try:
        root = next(seat for seat in topology.seats if seat.parent is None)
        if human_attended and not root.human:
            from auto_research.units.seats import SeatError

            raise SeatError(f"seat {root.name}: human: a human channel is given, and the root holds no human "
                            "edge, so no report would ever reach that human; set human: true on the root, or "
                            "launch with no human channel (--human none)", seat=root.name, field="human")
        if resume and seats_dir(run_id).is_dir():
            read = read_seats(run_id, [*(seat.name for seat in topology.seats),
                                       *([OVERSEER] if overseer else [])])
            definitions = {name: seat.definition for name, seat in read.items()}
        else:
            definitions = _seat_definitions(topology, overseer)
            # The root holding the human edge runs the router's turns (``ReviewerAgent.route_turn``): only a
            # seat whose definition's class has them may (review S1 1; refused here, before any paid check).
            from auto_research.units.seats import SeatError

            for seat in topology.seats:
                cls = UNIT_CLASSES.get(seat.definition)
                if seat.human and cls is not None and not hasattr(cls, "route_turn"):
                    raise SeatError(f"seat {seat.name}: human: the seat holding the human edge runs the "
                                    f"route's turns, which a {seat.definition} unit has not; give it to a "
                                    "reviewer seat", seat=seat.name, field="human")
    except Exception as exc:
        if monitor is not None:
            await monitor.record("run", "unit.seat.refused", level=1, summary=f"Seats refused: {exc}",
                                 data={"error": str(exc)})
        raise
    return definitions


def _pointer(*parts: Any) -> str:
    """A JSON pointer from ``parts`` (RFC 6901 escapes; an empty list is the whole document, ``""``)."""
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in parts)


def _pydantic_problems(prefix: str, exc: Any) -> list[dict[str, str]]:
    return [{"path": _pointer(prefix, *error["loc"]), "message": error["msg"]} for error in exc.errors()]


async def check_launch(payload: Any) -> list[dict[str, str]]:
    """The launch's model-free checks of ``payload`` (``{request, topology, channel}``; ``python -m
    auto_research --check``), as ``[{path, message}]``, ``path`` a JSON pointer into ``payload``: the request
    validated as ``ResearchRequest``, the topology read by :func:`launch_topology` (every Pydantic error),
    the channel by ``hitl.resolve.channel_problem`` (``/channel``: a name the table does not hold, ``auto``
    included, one a detached run cannot use, one whose variables are unset), then, when the topology reads,
    :func:`check_seat_topology`'s first refusal (``resume=False``, no monitor,
    attended when ``channel`` is not ``none``), a ``SeatError`` pointed by its ``seat`` and ``field``
    (``/topology/seats/<index>/<field>``, a definition field under ``edits``). Nothing is written: a refusal
    is recorded only on a monitor, and none is given. Empty: the launch would pass these checks."""
    from pydantic import ValidationError

    from auto_research.schemas import ResearchRequest
    from auto_research.schemas.topology import SeatSpec
    from auto_research.units.seats import SeatError

    if not isinstance(payload, dict):
        return [{"path": "", "message": "give an object holding request, topology and channel"}]
    problems: list[dict[str, str]] = []
    try:
        ResearchRequest.model_validate(payload.get("request"))
    except ValidationError as exc:
        problems += _pydantic_problems("request", exc)
    topology = None
    try:
        if isinstance(payload.get("topology"), (str, Path)):  # a path would read a file the sender never sent
            raise ValueError("give the topology as an object, not a path")
        topology = launch_topology(payload.get("topology"))
    except ValidationError as exc:
        problems += _pydantic_problems("topology", exc)
    except Exception as exc:  # noqa: BLE001 — what production raises on this topology, said as it says it
        problems.append({"path": "/topology", "message": str(exc)})
    from auto_research.hitl.resolve import channel_problem

    channel = payload.get("channel")
    why = channel_problem(channel)  # the one table's rule (row T1): a detached launch names its channel
    if why is not None:
        problems.append({"path": "/channel", "message": why})
    if topology is None:
        return problems
    attended = channel is not None and channel != "none"  # a missing channel is refused above, not attended
    try:
        await check_seat_topology("check", topology, resume=False, monitor=None, human_attended=attended)
    except SeatError as exc:
        names = [seat.name for seat in topology.seats]
        if exc.seat not in names:
            where = "/topology" + ("/caps/" + exc.field.partition(".")[2] if (exc.field or "").startswith("caps.")
                                   else "")
        else:
            where = _pointer("topology", "seats", names.index(exc.seat))
            if exc.field:
                head, *rest = exc.field.split(".")
                where += _pointer(*(() if head in SeatSpec.model_fields else ("edits",)), head, *rest)
        problems.append({"path": where, "message": str(exc)})
    except Exception as exc:  # noqa: BLE001 — a refusal of another class, said as production says it
        problems.append({"path": "/topology", "message": str(exc)})
    return problems


async def wire_seat_files(
    run_id: str,
    topology: Topology,
    units: Mapping[str, Any],
    *,
    resume: bool = False,
    monitor: Any = None,
) -> dict[str, Any]:
    """Each seat of ``units`` (instance -> unit: the topology's seats, and the overseer's when ``units``
    holds it: every run's, row ON) runs from its own file (CLAUDE.md §9.4, ``units.seats``): seeded from its
    definition with its topology edits, checked as the launch checks them (:func:`_seat_definitions`), or,
    on a ``resume`` whose seat files exist, read back against the run's seat record. Each file's hash is
    mirrored on the ledger (``unit.seat``); each seat then runs from its file
    (``units.wiring.run_on_seat``). Raises ``units.seats.SeatError``; returns the seats by instance."""
    from auto_research.units.seats import SEAT_EVENT, read_seats, seats_dir, seed
    from auto_research.units.unit import Unit

    if resume and seats_dir(run_id).is_dir():
        seats, how = read_seats(run_id, units), "read"
    else:
        from auto_research.units.overseer import OVERSEER

        seats, how = seed(run_id, _seat_definitions(topology, overseer=OVERSEER in units)), "seeded"
    for name, seat in seats.items():
        if isinstance(units.get(name), Unit):  # a duck-typed fake standing in a seat runs no file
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
    """Row K2: every declared toolkit's coding sessions whose run is known ended (``run_lock.gone``) removed
    at launch (``merge_queue.prune_dead_sessions``; this run's own when it resumes: its process is new).
    ``[(toolkit, Pruned | error text)]``, recorded once the monitor exists."""
    from auto_research.sandbox.merge_queue import prune_dead_sessions

    def dead(run: str) -> bool:
        return run == run_id or run_lock.gone(run)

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
        return prune_views(lambda run: run == run_id or run_lock.gone(run))
    except Exception as exc:  # noqa: BLE001 — recorded; the launch goes on
        return f"{type(exc).__name__}: {exc}"


def _resumed_pipelines(run_id: str, topology: Topology | None = None) -> list[str]:
    """The toolkits a resumed run's coding pipelines author into (row K8): every grant's
    ``author_tools`` in every seat file the run wrote (its starting seats and its spawned children),
    each read against the run's seat record; the starting templates' when the launch wrote no seat
    files (the resume seeds them from ``topology``'s, default the configuration's). Raises ``SeatError``
    for a file that does not read: a changed file, or one written before row K6 (``grant.children``)."""
    import json

    from auto_research.units.definitions import definition_of
    from auto_research.units.seats import read_seats, record_path, seats_dir

    if not seats_dir(run_id).is_dir():
        from auto_research.schemas.unit import Grant

        definitions = [definition_of(seat.definition).model_copy(update={"grant": Grant.model_validate(
            seat.edits["grant"])}) if seat.edits.get("grant") else definition_of(seat.definition)
            for seat in (topology or configured_topology()).seats]
    else:
        try:
            recorded = json.loads(record_path(run_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            recorded = None
        instances = sorted(recorded) if isinstance(recorded, dict) else []  # read_seats names the record
        definitions = [seat.definition for seat in read_seats(run_id, instances).values()]
    named: dict[str, None] = {}
    for definition in definitions:
        for name in (definition.grant.author_tools if definition.grant is not None else ()):  # the overseer's: none
            named.setdefault(name, None)
    return list(named)


def _pipeline_refusal(run_id: str, topology: Topology | None = None) -> str | None:
    """Why a resume cannot go on with its coding pipelines (row K8), before anything is written: a seat
    file that does not read (``_resumed_pipelines``), or a toolkit a seat authors into whose checkout
    holds changes nobody committed. Since row K2 the runtime moves a checkout only by the merge
    queue's fast-forward, so such a change is a person's edit: it stays for them, named, as the launch
    names it (``merge_flow.check_toolkit_branch_clean``)."""
    from auto_research.sandbox.merge_flow import ToolkitBranchUnclean, check_toolkit_branch_clean
    from auto_research.units.seats import SeatError

    try:
        targets = _resumed_pipelines(run_id, topology)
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


def command_context(
    run_control: RunControl,
    *,
    units: Any,
    monitor: Any,
    run_id: str,
    spawner: Any = None,
) -> Any:
    """The run-scoped context of the human's slash-commands (``hitl.commands.CommandContext``): the
    live roster (for ``/help`` and ``/steer`` targeting: ``units()``, every unit of the run by instance,
    the run's instance table as the spawn registry holds it, step 6a row S), the ledger (for
    ``/status``), a status model and the run's stop channel. ``status_monitor`` is a required role
    (``models/registry.py``), so it resolves or the run never launched.

    ``spawner`` (``() -> units.spawn.Spawner | None``, the run's spawn registry as it is read; row S5):
    the roster names each instance a parent's stop ended "stopped by <parent>", also one a resumed run
    never wired (its model read from its seat file, ``units.spawn.seat_model``), and ``/steer`` refuses it
    (``CommandContext.stopped_by``); the run's overseer, from the same registry, is told every
    announcement (``CommandContext.overseer``)."""
    from auto_research.hitl.commands import CommandContext, make_status_answer
    from auto_research.units.spawn import seat_model

    def registry() -> Any:
        return spawner() if spawner is not None else None

    def stopped_by(key: str) -> str | None:
        held = registry()
        return held.stopped_by(key) if held is not None and hasattr(held, "stopped_by") else None

    def roster() -> list[tuple[str, str, str, str]]:
        entries = []
        live = units() or {}
        for key, unit in live.items():
            definition = getattr(unit, "definition", None)
            by = stopped_by(key)
            entries.append((getattr(definition, "name", None) or getattr(unit, "role", "unit"), key,
                            _model_label(getattr(unit, "model", None)) or "?",
                            f"stopped by {by}" if by else getattr(definition, "summary", None) or ""))
        held = registry()
        for name, child in (getattr(held, "children", None) or {}).items():
            if name in live or child.stopped_by is None:
                continue  # a stopped instance the run never wired (a resumed run, Q2)
            model = seat_model(held.run.instances.get(name))
            entries.append((child.definition, name, _model_label(model) or "?", f"stopped by {child.stopped_by}"))
        return entries

    def overseer() -> str | None:
        held = registry()
        seat = getattr(held, "overseer", None)
        return getattr(getattr(seat, "unit", None), "agent_key", None)

    jsonl_path = getattr(monitor, "jsonl_path", None)
    return CommandContext(
        run_control=run_control,
        roster=roster,
        monitor_jsonl_path=jsonl_path,
        status_answer=make_status_answer(resolve("status_monitor").handles[0], jsonl_path, monitor=monitor),
        monitor=monitor,  # commands land in the ledger, like every other actor
        run_id=run_id,  # button payloads carry it, so another run's tap is refused
        stopped_by=stopped_by,
        overseer=overseer,  # told every announcement
    )


def _seat_unit(name: str, cls: type, *, storage: Storage, monitor: Any,
               human_handler: HumanHandler | None) -> Any:
    """Seat ``name``'s unit of class ``cls``, as the run builds it (the librarian over the run's knowledge
    base, an analyst holding the human channel). The one place a seat's unit is made, so a test may stand
    a seat in with a duck-typed fake (left out of the seat files and the spawn registry, as before)."""
    if cls is LibrarianIOAgent:
        return cls(storage=storage, monitor=monitor)
    if cls is AnalystAgent:
        return cls(monitor=monitor, human_handler=human_handler)
    return cls(monitor=monitor)


@dataclass
class RunSeats:
    """The run's starting seats and what serves them, filled in as :func:`wire_seats` wires them, so a
    stop that lands part-way finds what was already started (``mcp_client``, ``sandboxes``)."""

    topology: Topology | None = None
    #: Each starting seat's unit, by instance, in the topology's order.
    units: dict[str, Any] = field(default_factory=dict)
    #: The root seat's unit (the topology's one seat with no parent).
    root: Any = None
    retrieval: Any = None
    registry: ToolkitRegistry | None = None
    #: The units' processes (:class:`UnitProcesses`: each executing unit's shell, each unit's opener);
    #: the name is the shell client's it replaced, which the run's teardowns close.
    mcp_client: "UnitProcesses | None" = None
    sandboxes: list[PersistentSandbox] = field(default_factory=list)
    router: Any = None
    #: The run's spawn registry (``units.spawn.Spawner``, step 5): every starting seat started in it (the
    #: root as a starting unit, every other seat as its parent's child), a granted one holding its spawn right.
    spawner: Any = None
    #: The run's overseer seat (``units.overseer.OverseerAgent``; every run's, row ON), else None (a resumed
    #: run launched without it): off the channel; the spawn registry's gate holds it.
    overseer: Any = None

    @property
    def all(self) -> tuple[Any, ...]:
        """Every starting seat, in the topology's order."""
        return tuple(self.units.values())


async def wire_seats(
    seats: RunSeats,
    *,
    topology: Topology,
    run_id: str,
    orch: Mapping[str, Any],
    keys: Any,
    monitor: Any,
    run_control: RunControl,
    sandbox_settings: SandboxSettings,
    closing: contextlib.AsyncExitStack,
    human_handler: HumanHandler | None = None,
    retrieval: RetrievalBackend | None = None,
    resume: bool = False,
    overseer: bool = True,
    stopped: Collection[str] = frozenset(),
    commands_to: Sequence[Any] = (),
) -> RunSeats:
    """Wire the run's starting seats (``topology``) as ``run_research`` runs them, into ``seats``: one
    function for the run path and for anything driving the seats (``tests/invariants``), so neither
    restates the order.

    In order: each seat's unit, its class by its definition (``agents.roles.UNIT_CLASSES``); each seat's
    own file, seeded from its definition and its topology edits (on a ``resume``, read back), with the
    overseer's (every run's, row ON; ``overseer=False`` only for a resumed run launched without it)
    (:func:`wire_seat_files`); the
    run's workspace folders; the run's context for its units (``units.wiring.RunContext``: its
    processes, store keys and bound stores, configuration, prepared environment settings, knowledge base,
    web source, quick channel, and the run's table under the topology's caps); each seat wired by
    ``units.wiring.wire_unit`` in the topology's order, its parent pointer set first; the human's
    commands (:func:`command_context`) on a connector that takes them and on each of ``commands_to`` (the
    run's UI socket, ``hitl.ui.RunSocket``, so a headless run takes commands too; one context for all); the
    run's registry over every
    declared toolkit, loaded with the shells' tools; each starting unit opened on the ledger
    (:func:`open_unit_instances`, its parent named); the spawn registry, the root a starting unit and
    every other seat its parent's child (``Spawner.seat``: idle until its parent briefs it).

    ``closing`` receives what the caller closes if a later setup step fails: the units' processes (a
    half-started shell too), each REPL, and the units' ends. Once the run is under way the caller lets
    go of it and ends the run with :func:`end_run` (or a stop's cleanup).

    ``stopped``: on a resume, the instances a parent's stop ended or is ending (``units.run.stopped_set``
    of the run's ledger; row S5, main's ruling Q2): a seat named there is never built, wired, keyed,
    opened on the ledger or seated in the spawn registry; ``Spawner.restore`` records its table entry
    and keeps its address on the channel.
    """
    from auto_research.sources import WebSource
    from auto_research.units.overseer import OVERSEER, Overseer, OverseerAgent

    storage = Storage()
    seats.topology = topology
    seats.retrieval = retrieval = retrieval or SqliteRetrievalBackend(storage)
    for spec in topology.seats:
        if spec.name in stopped:
            continue  # ended by its parent's stop: never wired again (Q2)
        unit = _seat_unit(spec.name, UNIT_CLASSES[spec.definition], storage=storage, monitor=monitor,
                          human_handler=human_handler)
        if spec.parent is not None:
            with contextlib.suppress(AttributeError):  # a duck-typed fake may not take it
                unit.parent_instance = spec.parent  # its reports and failures go to its parent
        seats.units[spec.name] = unit
    root = next(spec for spec in topology.seats if spec.parent is None)
    seats.root = seats.units[root.name]
    seats.overseer = OverseerAgent(monitor=monitor) if overseer else None
    every = {**seats.units, **({OVERSEER: seats.overseer} if seats.overseer is not None else {})}

    # Every seat runs from its own file (§9.4), before anything reads its definition below.
    await wire_seat_files(run_id, topology, every, resume=resume, monitor=monitor)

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
    # The run's spawn registry's table (step 5) under the topology's caps (each at most the run's,
    # checked by the topology check), and its toolkits' queues (row K5: one credit pool per toolkit,
    # shared by every holder on it), made before any unit is wired.
    table = Run.from_config(orch)
    caps = {key: value for key in ("max_agents", "max_depth", "max_briefs")
            if (value := getattr(topology.caps, key)) is not None}
    if caps:
        table = dataclasses.replace(table, **caps)
    run = RunContext(
        run_id=run_id, monitor=monitor, run_control=run_control, processes=processes, keys=keys,
        stores=bound_stores(), orch=orch, sandbox_settings=sandbox_settings, retrieval=retrieval,
        web_source=WebSource(), sandboxes=seats.sandboxes, run_table=table,
        # The quick channel (E12): every seat on one router (the co-lead and status monitor never).
        router=channel_router(run_id=run_id, run_control=run_control, human_handler=human_handler,
                              monitor=monitor, orch=orch),
    )
    seats.router = run.router
    for name, unit in seats.units.items():
        await wire_unit(unit, name, run)

    # HITL slash-commands (Telegram/Slack) and the run's UI socket: one run-scoped context, its roster
    # every unit the spawn registry holds as it is read, for a command-capable connector and each of
    # ``commands_to``.
    takes = hasattr(human_handler, "attach_commands")
    if takes or commands_to:
        context = command_context(
            run_control, units=lambda: dict(getattr(seats.spawner, "units", None) or seats.units),
            monitor=monitor, run_id=run_id, spawner=lambda: seats.spawner)
        for target in commands_to:
            target.attach_commands(context)
        if takes:
            try:
                human_handler.attach_commands(context)
            except Exception:  # noqa: BLE001 — commands are optional; never block the run
                pass

    # The run's registry over every declared toolkit, with the shells' tools; each executing unit holds
    # its own toolkit's (``wire_unit``).
    seats.registry = registry = ToolkitRegistry(toolkits(), disabled_tools=orch.get("disabled_tools") or [])
    registry.load_mcp(processes)
    await open_unit_instances(seats.all, monitor)
    closing.push_async_callback(close_unit_instances, monitor, "the run's setup failed")
    # The run's spawn registry (step 5): the root a starting unit, every other seat its parent's child
    # (step 6a row S: the human's spawns), each counted; a granted one gets its spawn right.
    seats.spawner = spawner = Spawner(table, run)
    # A parent's stop of a starting seat closes that seat's processes alone (row S3): the run holds them.
    spawner.seat_closer = processes.close
    for spec in topology.seats:
        if spec.name in stopped:
            continue  # its table entry and its address: ``Spawner.restore`` (row S5)
        if spec.parent is None:
            spawner.start(spec.name, seats.units[spec.name])
        elif spawner.seat(spec.name, seats.units[spec.name], parent=spec.parent, brief=spec.brief,
                          resume=resume) is None:
            # A duck-typed stand-in (a test's): no child of the registry, still counted as its seat, as the
            # topology check counted it.
            from auto_research.units.definitions import definition_of

            table.start(definition_of(spec.definition), instance=spec.name, parent=spec.parent)
    if seats.overseer is not None:
        # Off the quick channel (no unit messages or asks it) and counted in no cap: wired with no
        # router, opened on the ledger, held by the spawn registry as its gate.
        await wire_unit(seats.overseer, OVERSEER, dataclasses.replace(run, router=None))
        await open_unit_instances([seats.overseer], monitor)
        spawner.overseer = Overseer(seats.overseer, spawner)
    # A stop (or a channel failure) ends the children, deepest first, before the run task's cancel
    # ends the root's turn (user ruling 2026-11-23: leaf to root, turns included).
    run_control.add_stop_step(spawner.close)
    closing.push_async_callback(spawner.close)  # a setup failure after this point: none yet, closed first
    return seats


async def open_unit_instances(seats: Sequence[Any], monitor: Any) -> None:
    """Open each starting unit of the run on the ledger (``unit.spawn``, CLAUDE.md §9.7): depth 0, no
    spawning call, its parent the seat it reports to in the topology (none for the root), its instance
    named by its ``agent_key`` and its definition by its seat's. A seat without both (a duck-typed fake)
    is left out."""
    opener = getattr(monitor, "open_instance", None)
    if opener is None:
        return
    from auto_research.units.runtime import runtime_name

    for seat in seats:
        key = getattr(seat, "agent_key", None)
        definition = getattr(getattr(seat, "definition", None), "name", None)
        if key and isinstance(definition, str):
            parent = getattr(seat, "parent_instance", None)
            await opener(key, definition=definition, runtime=runtime_name(seat),
                         **({"parent": parent} if parent else {}))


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


async def end_units(
    run_control: RunControl, monitor: Any, reason: str, spawner: Any = None, *, finished: bool = False,
) -> None:
    """The run's units end, leaf to root (user ruling 2026-11-23): the spawned units first, each with
    its processes, deepest first (``spawner.close``, the run's spawn registry; it shuts the spawn door);
    then the seats a text resumed are cancelled (bounded; a timeout is recorded), so nothing a unit
    does follows its ``unit.end``; then every instance still open ends on the ledger in the run's
    order (:func:`close_unit_instances`). A seat woken as the run ended (D5) would otherwise outlive
    it: its resume restarts a sandbox and spends after the run's end.

    ``finished``: the run finished, so no resume follows (``graph.router.resume_refusal``): every text
    still pending in an inbox is cleared before the units' ends, recorded ``inbox.cleared`` "the run
    ended" (``RunControl.clear_inboxes``; row H6). A stopped or failed run keeps them for its resume."""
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
    if finished:
        run_control.clear_inboxes(reason="the run ended")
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
    finished: bool = False,
) -> None:
    """The run's own teardown when no stop's cleanup ran, leaf to root (D8): the spawned units with
    their processes, deepest first (``spawner``, :func:`end_units`), the seats a text resumed
    (bounded), a finished run's pending inboxes cleared (``finished``), the units' ends on the ledger,
    each REPL, the coding sessions still open or whose close raised (C2c), the units' processes (each
    shell server, then each opener and each unit's ``/tmp``, :class:`UnitProcesses`), the store keys,
    then the human channel."""
    await end_units(run_control, monitor, "the run ended", spawner, finished=finished)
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


async def run_request(
    request: ResearchRequest | str,
    *,
    topology: Any = None,
    chatter: int = 10,
    monitor: RunMonitor | None = None,
    monitor_jsonl: str | Path | None = None,
    report_formats: str | list[str] | None = None,
) -> Any:
    """Run one request on ``topology`` (default the launch's, :func:`launch_topology`) and return the
    root's last report."""
    run = await run_research(request, topology=topology, chatter=chatter, monitor=monitor,
                             monitor_jsonl=monitor_jsonl, report_formats=report_formats)
    return run.verdict


async def _record(
    monitor: RunMonitor | None,
    event: str,
    *,
    level: int,
    summary: str,
    actor: str | None = None,
    data: Mapping[str, Any] | None = None,
) -> None:
    """Record ``event`` on ``monitor`` (team: the event's first segment), when there is one."""
    if monitor is not None:
        await monitor.record(event.split(".", 1)[0], event, level=level, summary=summary, actor=actor, data=data)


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
    topology: Any = None,
    retrieval: RetrievalBackend | None = None,
    chatter: int = 10,
    monitor: RunMonitor | None = None,
    monitor_jsonl: str | Path | None = None,
    report_formats: str | list[str] | None = None,
    human_handler: HumanHandler | None = None,
    human_channel: str | None = None,
    run_id: str | None = None,
    resume: bool = False,
    install_signal_handlers: bool = False,
    requested_by: str = "python",
) -> ResearchRun:
    """Run ``request`` on ``topology`` and return the root's last report, the final state and the monitor.

    ``topology`` is the run's team (step 6a row S; ``schemas.topology.Topology``, its serialized mapping
    or a YAML/JSON file's path; default the configuration's ``topology.yaml``, :func:`configured_topology`):
    the starting seats, the human's spawns
    made before launch, each its definition with its edits and the brief the human wrote for it; one
    root, which holds the human edge. Each seat runs from its own file under ``runs/<run_id>/seats/``
    (:func:`wire_seat_files`); the topology is checked at launch before any model call
    (:func:`check_seat_topology`), recorded on ``run.start``, and a resume runs the one it recorded. The
    router (``graph.router``) runs the root's turns; every other edge is inside a unit's turn.

    ``install_signal_handlers=True`` makes SIGINT/SIGTERM interrupt the run. Only a process we
    **own** may ask for this — the CLI and the detached backend do; a library caller must not,
    because seizing the host's signal handling is not a runtime's business (and off the main
    thread ``signal`` raises). A notebook gets the same capability through ``/stop``, which is
    what Ctrl-C would be if the run had a terminal.

    ``resume=True`` re-enters the run keyed by ``run_id`` from its ledger, the run's checkpoint
    (CLAUDE.md §9.7 Resume): one sequence (step 5 R2h; R1 §2), each step one mechanism's replay over the
    ledger's rows read once: the refusals; the launch (heal, monitor, receipts, toolkits, seat files
    against their record, preflight); the seats wired; then :func:`_restore_run` (the spawn registry,
    every instance's turns, the inboxes and unanswered questions to the human), all dormant;
    ``run.resume``; :func:`_start_resumed` (children's turns, resumes the run stopped in, idle seats a
    text wakes); the router from its own lines (``graph.router.route_replay``). A ledger of another
    format, a finished run, or a ledger holding what only a started run writes but no ``run.start`` is
    refused before the launch (:class:`ResumeRefused`); a stopped run resumes; a ledger where nothing
    ran starts fresh. A resume runs on the request, topology and report formats its first
    ``run.start`` recorded: give ``request=None`` and no topology, or the same ones (a value that differs
    is refused, naming it; a topology is compared by canonical hash as the launch reads it). A stable
    ``run_id`` is required for resume to find its ledger.

    Every run holds the overseer (``units.overseer``; row ON, user ruling 2026-12-05): a seat of its own,
    on its ``models.yaml`` role ``overseer``, that reviews every ``spawn`` the run's rules let go before it
    goes; a run in which nothing spawns never calls it. ``run.start`` records ``overseer: true``; a resume
    runs as its launch recorded, so a run launched before the overseer was always on resumes without it.

    Local retrieval uses ``SqliteRetrievalBackend`` by default (no LLM call). ``chatter`` follows the
    monitor's 1-10 verbosity scale. A per-run workspace is created under ``<runtime_dir>/runs/{run_id}/``
    (``runtime_dir`` from ``config/orchestration.yaml``) for each unit.

    A human stop (``/stop``, or a signal when ``install_signal_handlers``) **cancels** this
    coroutine, runs the deterministic cleanup below, and raises
    :class:`~auto_research.run_control.UserInterruptionError`. No report is composed and no model
    is called on that path — see :func:`_interrupt_cleanup`.

    The run's process holds its lock (``run_lock``, step 6b row L) from entry to exit, taken here before
    any ledger read or write unless the caller holds it (the CLI does, before its monitor): a resume of a
    run another process holds is refused (:class:`ResumeRefused` "still running"), writing nothing. Every
    exit of a run that held the lock ends its ledger with one ``run.end {status, error?}`` line, its last
    (``monitor.events.RUN_END``): ``finished``, ``stopped`` (a stop), ``failed`` (after ``run.start``) or
    ``refused`` (before it: a refused resume, topology, preflight, store or UI socket). The run's UI socket
    (``hitl.ui.RunSocket``, contract A) serves from before the preflight to just before ``run.end``.

    ``requested_by`` names who asked for this launch or resume, one of :data:`REQUESTERS`: ``python`` (code
    or a notebook calling this, the default), ``cli`` (``python -m auto_research`` typed by a person), ``ui``
    (the UI server's ``run_access``); the detached backend is told it on its command line by whoever started
    it. It is recorded on ``run.start`` and ``run.resume`` (record only: a resume compares nothing on it;
    nothing reads it yet, and a ledger without it, older than row LV6b-R, reads ``unknown`` to a reader).
    Another value raises ``ValueError`` before anything is written.
    """
    from auto_research.run_access import new_run_id

    if requested_by not in REQUESTERS:
        raise ValueError(f"requested_by {requested_by!r}: one of {', '.join(REQUESTERS)}")
    run_id = run_id or new_run_id()
    with hold_run(run_id, resume=resume):
        ending = _RunEnd(monitor=monitor)
        status, error = "failed", None
        try:
            run = await _run_research(
                request, topology=topology, retrieval=retrieval, chatter=chatter, monitor=monitor,
                monitor_jsonl=monitor_jsonl, report_formats=report_formats, human_handler=human_handler,
                human_channel=human_channel, run_id=run_id, resume=resume,
                install_signal_handlers=install_signal_handlers, ending=ending, requested_by=requested_by,
            )
            status = "finished"
            return run
        except UserInterruptionError as exc:
            status, error = "stopped", str(exc)
            raise
        except BaseException as exc:
            status = "failed" if ending.started else "refused"
            error = (str(exc) or type(exc).__name__) if status == "refused" else f"{type(exc).__name__}: {exc}"
            raise
        finally:
            await _end_ledger(ending, run_id, monitor_jsonl, status, error)


#: Who may ask for a launch or resume (``run.start``/``run.resume`` ``requested_by``, row LV6b-R): the UI
#: server (``run_access``), a person at the shell (``python -m auto_research``), code (``run_research``,
#: ``run_research_nohup``).
REQUESTERS = ("ui", "cli", "python")


@dataclass
class _RunEnd:
    """What :func:`run_research`'s end reads of its body: the ledger's monitor once built, the run's UI
    socket once it serves, and whether ``run.start`` was recorded (a failure after it is ``failed``, before
    it ``refused``)."""

    monitor: Any = None
    socket: Any = None
    started: bool = False


@contextlib.contextmanager
def hold_run(run_id: str, *, resume: bool = False):
    """Hold ``run_id``'s lock (``run_lock.hold``, re-entrant in this process) for the block: the run's one
    liveness fact. Another process holding it raises ``run_lock.RunStillRunning``, or for a ``resume``
    :class:`ResumeRefused` naming the run as still running; nothing is written either way."""
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(run_lock.hold(run_id))
        except run_lock.RunStillRunning as exc:
            if resume:
                raise ResumeRefused(f"Resume refused: run {run_id} is still running; stop it, or wait for "
                                    "it to end, before resuming it") from exc
            raise
        yield


async def _end_ledger(ending: _RunEnd, run_id: str, monitor_jsonl: Any, status: str, error: str | None) -> None:
    """The run's last steps (row L): its UI socket closed (a call answered after ``run.end`` would make the
    run read died), then one ``run.end`` line, the ledger's last. Never raises but a cancel landing in the
    socket's close, re-raised once ``run.end`` is written."""
    from auto_research.monitor.events import RUN_END

    cancelled = False
    if ending.socket is not None:
        try:
            await ending.socket.aclose()
        except asyncio.CancelledError:
            cancelled = True
        except Exception as exc:  # noqa: BLE001 — recorded below; the run's end stands
            error = error or f"the UI socket did not close: {exc!r}"
    monitor = ending.monitor
    if monitor is None and monitor_jsonl is not None:
        with contextlib.suppress(Exception):
            monitor = RunMonitor(jsonl_path=monitor_jsonl, run_id=run_id)
    if monitor is not None:
        with contextlib.suppress(Exception):  # a ledger that cannot take the line ends the run as it was
            monitor.record_now("run", RUN_END, level=1, summary=f"Research run ended: {status}",
                               data={"status": status, **({"error": error} if error else {})})
    if cancelled:
        raise asyncio.CancelledError


async def _run_research(
    request: ResearchRequest | str | None,
    *,
    topology: Any,
    retrieval: RetrievalBackend | None,
    chatter: int,
    monitor: RunMonitor | None,
    monitor_jsonl: str | Path | None,
    report_formats: str | list[str] | None,
    human_handler: HumanHandler | None,
    human_channel: str | None,
    run_id: str,
    resume: bool,
    install_signal_handlers: bool,
    ending: _RunEnd,
    requested_by: str,
) -> ResearchRun:
    """:func:`run_research`'s body, inside the run's lock; ``ending`` takes what its end reads."""
    # The `.env` first ([F31]): a connector reads its variables when it is built, so a channel configured
    # only there starts (the same load the preflight's `required_env` makes).
    from auto_research.env import load_env_file

    load_env_file()
    # Resolve the human-in-the-loop channel (explicit handler → channel → auto-detect).
    human_handler = resolve_handler(human_handler, human_channel)

    if isinstance(request, str):
        request = ResearchRequest(question=request)

    # A caller (e.g. the detached `run_research_nohup` backend) may pin the run_id so its
    # workspace/report/JSONL land in a known, reconnectable dir; else auto-generate.
    from auto_research.run_access import new_run_id

    run_id = run_id or new_run_id()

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
    overseer = True  # every launch holds the overseer (row ON); a resume reads its launch's record below
    if resume:
        ledger = monitor.jsonl_path if monitor is not None else monitor_jsonl
        rows = list(read_rows(ledger)) if ledger is not None else []
        # A run whose process still runs is not resumed beside it (R2h): refused from its lock, before
        # anything is read or written (``hold_run``, run_research's entry).
        refusal = resume_refusal(rows, run_id)
        if refusal is None:
            launched = recorded_launch(rows)
            given: Topology | None = None
            if topology is not None:
                try:
                    given = launch_topology(topology)  # as the launch reads it (its members named)
                except Exception as exc:  # noqa: BLE001 — a topology that does not read is the refusal
                    refusal = f"the topology this resume gives does not read ({exc})"
            refusal = refusal or launch_mismatch(launched, request=request, topology=given,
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
            if launched is not None and refusal is None and "human_attended" in launched:
                # The root's route turns are keyed on whether a human attends (main's ruling S1-7): a
                # resume with another attendance would diverge from every recorded turn, so it is refused.
                refusal = _attendance_refusal(launched, human_handler)
            if launched is not None and refusal is None:
                # The toolkits' own CI (step 6 K3): a resume runs on the ci.yaml its launch recorded.
                refusal = _toolkit_ci_refusal(launched.get("toolkit_ci"))
            if launched is not None and refusal is None:
                # Its seat files read, and the checkouts its seats author into hold no uncommitted edit
                # (row K8): refused before anything is written.
                refusal = _pipeline_refusal(run_id, _recorded_topology(launched))
            if launched is not None and refusal is None:
                # A resume runs as its launch recorded: a run launched before row ON holds no key.
                overseer = bool(launched.get("overseer"))
                request = ResearchRequest.model_validate(launched["request"])
                topology = _recorded_topology(launched)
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
    ending.monitor = run_monitor  # the ledger run_research's end writes ``run.end`` to
    _bind_edge(human_handler, monitor=run_monitor)  # the human edge's notices on the run's ledger (row H)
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
    # The run's UI socket (step 6b contract A), on every run, attended or not, before the preflight: the
    # preflight's ping of `--human ui` is answered through it. Its commands attach once the seats are
    # wired (`wire_seats(commands_to=)`); run_research's end closes it, just before `run.end`.
    from auto_research.hitl.ui import RunSocket, UiSocketError

    ui_socket = RunSocket(run_id, monitor=run_monitor, edge=human_handler)
    try:
        await ui_socket.start()
    except UiSocketError as exc:
        await run_monitor.record("run", "run.ui_socket.error", level=1,
                                 summary=f"Launch refused: the run's UI socket did not open: {exc}",
                                 data={"error": str(exc)})
        await _close_connector(human_handler, run_monitor)
        raise
    ending.socket = ui_socket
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
    # A launch ping a killed launch of this run left open is closed unanswered, launch and resume alike, whatever
    # the channel, before the preflight (main's ruling, row LV6b-P2): the page holds no question for ever.
    from auto_research.hitl.resolve import close_killed_pings

    await close_killed_pings(run_monitor)
    launch = RunLaunch(run_id, run_monitor, launched.get("toolkit_ci") if resume and launched is not None else None)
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
        # Read where the configuration is (each seat's member named, step 6a row S).
        try:
            topology = launch_topology(topology)
        except Exception as exc:
            await run_monitor.record("run", "unit.seat.refused", level=1, summary=f"Topology refused: {exc}",
                                     data={"error": str(exc)})
            raise
        seat_definitions = await check_seat_topology(run_id, topology, resume=resume, monitor=run_monitor,
                                                     overseer=overseer,
                                                     human_attended=human_handler is not None)
        # The checks reading grants, toolkits and stores read each seat beside the templates (main's ruling).
        from auto_research.units.definitions import launch_seats

        with launch_seats(seat_definitions):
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
        tool_retry_cap = int(orch.get("tool_retry_cap", 3))
        sandbox_settings, env_error = await prepare_run_environments(run_id, orch, run_monitor)
        resolved_formats = report_formats_for(orch, report_formats)

        # Run-wide control (HITL /steer, /stop). Threaded onto every unit and the router;
        # the command channel writes to it. A steer is read cooperatively by the ReAct loops; a stop
        # cancels the task registered here, so it needs no cooperation from anything. Its inbox is
        # recorded on the run's ledger (step 5 R2c: the ledger is the run's checkpoint).
        run_control = RunControl(ledger=run_monitor)
        _bind_edge(human_handler, run_control=run_control)  # a stop unblocks a UI-only question (row H)
        launch.hold(run_control)  # the keys, revoked by the stop's cleanup too (leaf to root)
        run_control.register_run_task(asyncio.current_task())
        cleaned = False  # set once a stop's (or a channel failure's) cleanup has torn the run down
        finished = False  # set once the route returned whole: the teardown clears what no resume delivers
        _restore_signals = _install_interrupt_signals(run_control) if install_signal_handlers else None

        # Every seat, wired as one function wires them for the run path and for the drivers that run
        # seats outside the router; what it starts is closed by `setup` if a later step fails.
        await wire_seats(
            wired, topology=topology, run_id=run_id, orch=orch, keys=store_keys, monitor=run_monitor,
            run_control=run_control, sandbox_settings=sandbox_settings,
            closing=setup, human_handler=human_handler, retrieval=retrieval, resume=resume,
            overseer=overseer, stopped=frozenset(stopped_set(rows)) if resume else frozenset(),
            commands_to=(ui_socket,),
        )

        await run_monitor.record(
            "run",
            "run.start",
            level=1,
            summary="Research run started",
            data={
                "run_id": run_id,
                "request": request,
                # The run's team (step 6a row S): a resume runs the one recorded here.
                "topology": topology.model_dump(mode="json"),
                "tool_retry_cap": tool_retry_cap,
                # Recorded so the end-of-run summary can point at them without rebuilding paths from
                # config — the digest stays derivable from the ledger alone, incl. on a replay.
                "run_dir": str(run_dir(run_id)),
                "monitor_jsonl": str(getattr(run_monitor, "jsonl_path", "") or ""),
                # The ledger is the run's checkpoint from this format on (a resume checks it).
                "ledger_format": LEDGER_FORMAT,
                # What a resume runs on (its request and topology above, and these).
                "report_formats": resolved_formats,
                # Each report class's jobs, bound at the launch (row RC0); a resume binds these.
                "report_jobs": _bound_report_jobs(),
                # Each toolkit's own CI jobs (its ci.yaml at the launch commit, step 6 K3), with the
                # file's SHA-256; a resume whose toolkit's file changed is refused. With them each
                # data set the launch pinned (module data_sets), which a resume binds again.
                "toolkit_ci": _bound_toolkit_ci(),
                # Whether a human attends, and through which channel (main's ruling S1-7): a resume
                # attended otherwise is refused.
                "human_attended": human_handler is not None,
                "human_channel": _channel_name(human_handler),
                # Who asked for this launch or resume (row LV6b-R): ui, cli or python; record only.
                "requested_by": requested_by,
                # Whether the run holds the overseer (row ON: every launch does); a resume runs as recorded.
                "overseer": overseer,
                # The litellm price map the run is priced at (preflight `model_prices`); a resume
                # re-registers its entries (user ruling 2026-12-02).
                **_recorded_prices(),
            },
        )
        started = ending.started = True
        if env_error is not None:
            await run_monitor.record(
                "run", "env.fingerprint.error", level=3,
                summary=f"Environment fingerprint unavailable: {env_error!r}", data={},
            )

        # Nothing is started here: every unit starts its processes at its first turn (step 5 R2g).

        # The ledger is the run's checkpoint: the router writes its lines there, and a resume folds them
        # back (``graph.router.route_replay``) after every mechanism restored its own (step 5 R2h).
        start: RouteState | None = None
        if resume:
            # Steps 3-7 of the resume sequence read and record; nothing runs a model before the start.
            start = await _restore_run(rows, wired, run_control)
        root_spec = next(seat for seat in topology.seats if seat.parent is None)
        router = Router(root=wired.root, request=request, human=root_spec.human, brief=root_spec.brief,
                        human_handler=human_handler, monitor=run_monitor,
                        receipts=ReceiptStore.for_run(run_dir(run_id)), run_id=run_id, formats=resolved_formats)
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
            if start is not None:
                await run_monitor.record(
                    "run", "run.resume", level=1,
                    summary=(f"Resuming at the root's turn {start.n}" if start.resumed
                             else "Resume requested but the root never started — starting fresh"),
                    data={"run_id": run_id, "route_turn": start.n, "reply": start.reply is not None,
                          "ended": start.ended, "requested_by": requested_by},
                )
                if start.ended is None:  # an ended route resumes nothing: the run only ends (review S1 3)
                    await _start_resumed(wired)
            result = await router.run(start)
            final_state: dict[str, Any] = result.state()
            # The route is done: nothing may cancel this task from here on (a channel failure or
            # a stop arriving now is answered below or by the finished run, never by a cancel
            # landing in the teardown).
            run_control.register_run_task(None)
            if run_control.fatal is not None:
                # A channel task failed the run as the root's last turn returned (D6).
                raise run_control.fatal
            finished = True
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
                    spawner=wired.spawner, finished=finished,
                )
    finally:
        # Whatever ended the run (an outer cancel in the teardown, a stop step that timed out): no key
        # it issued outlives it. Idempotent: nothing left, nothing done.
        await launch.end()
        await close_unit_instances(run_monitor, "the run ended", wired.spawner)  # idempotent: what is still open

    verdict = final_state["verdict"]
    from auto_research.graph.detached import jsonable

    await run_monitor.record(
        "run",
        "run.finish",
        level=1,
        summary="Research run finished",
        data={
            "run_id": run_id,
            "verdict": verdict,
            "human_rounds": final_state.get("human_rounds", 0),
            "route_end": final_state.get("route_end"),
            "cost_usd": cost_meter.total_usd,
            # What a reader rebuilds the run from (``graph.detached.reconstruct_run``; row L: the ledger is
            # the run's one end record): the final state as JSON, and the report files.
            "final_state": json.loads(json.dumps(final_state, default=jsonable)),
            **{name: str(final_state[name]) if final_state.get(name) else None
               for name in ("report_jsonl", "report_latex", "report_pdf", "report_html")},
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
    """A refused resume (the run's lock held by another process, ``graph.router.resume_refusal``,
    ``launch_mismatch``, a toolkit the run's receipts name that its contract no longer declares), raised
    before anything of the run is healed, wired or run: its earlier records stand, and its ledger ends with
    ``run.end`` refused (none for a run still running: its ledger is its process's)."""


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
    """A refused resume (``graph.router.resume_refusal``: a ledger recorded before it became the
    run's checkpoint, or a finished run), before the launch: recorded on the run's ledger
    (``run.resume.refused``), the channel closed, raised as :class:`ResumeRefused`."""
    await _record(monitor, "run.resume.refused", level=1, summary=f"Resume refused: {refusal}",
                  data={"run_id": run_id, "error": refusal})
    await _close_connector(human_handler, monitor)
    raise ResumeRefused(f"Resume refused: {refusal}")


def _channel_name(handler: Any) -> str | None:
    """The human channel a handler is, as ``run.start`` and a refusal name it (its class; through a
    ``hitl.edge.HumanEdge``, its channel's class, ``ui`` for a UI-only run), or ``None`` (nobody attends)."""
    if handler is None:
        return None
    from auto_research.hitl.edge import HumanEdge

    return handler.channel_name if isinstance(handler, HumanEdge) else type(handler).__name__


def _bind_edge(handler: Any, **bound: Any) -> None:
    """Give the run's human edge (``hitl.edge.HumanEdge``) what the run has built for it, once it exists."""
    from auto_research.hitl.edge import HumanEdge

    if isinstance(handler, HumanEdge):
        handler.bind(**bound)


def _attendance_refusal(launched: Mapping[str, Any], handler: Any) -> str | None:
    """Why a resume attended by ``handler`` cannot go on a run whose launch recorded another attendance
    (``run.start`` ``human_attended``, ``human_channel``), or ``None`` (main's ruling S1-7)."""
    attended = handler is not None
    if bool(launched.get("human_attended")) == attended:
        return None
    if launched.get("human_attended"):
        return (f"the run was launched with a human attending (channel {launched.get('human_channel')}), and "
                "this resume has no human channel; resume it with the same channel (--human <channel>)")
    return (f"the run was launched with no human attending, and this resume has one "
            f"({_channel_name(handler)}); resume it with --human none")


def _recorded_topology(launched: Mapping[str, Any] | None) -> Topology | None:
    """The topology a run's ``run.start`` recorded (step 6a row S), or ``None``."""
    data = (launched or {}).get("topology")
    return Topology.model_validate(data) if data is not None else None


def _instances(seats: RunSeats) -> list[Any]:
    """Every unit instance of the run: the starting seats, then the spawned children restored (a starting
    seat under a parent is the spawn registry's child too, counted once)."""
    children = getattr(seats.spawner, "children", None) or {}
    started = list(seats.all)
    return [*started, *(c.unit for c in children.values() if c.unit is not None and c.unit not in started)]


async def _restore_run(rows: Sequence[Mapping[str, Any]], seats: RunSeats, run_control: RunControl) -> RouteState:
    """Steps 3-7 of a resumed run (step 5 R2h; design R1 §2; CLAUDE.md §9.7 Resume), each one
    mechanism's replay over the ledger's ``rows``, in a fixed order, none calling another's; they read
    and record, and nothing runs a model:

    3-4. the spawn registry (``Spawner.restore``): its instance table and counts, each child wired again
         from its seat file, dormant (the starting seats were wired by ``wire_seats``), each starting
         seat's briefs and state read back;
    6.   every instance's driver (``Unit.restore``): its turns by key, its role state, its received
         citable scope and its kept turn; the door's replay (calls in flight answered as interrupted,
         drafts restored) runs where each turn the run stopped in goes on (``Unit._continuation``); and
         the route (``graph.router.route_replay``);
    7.   the channel: every pending inbox put back (``RunControl.restore_inbox``), before any child's
         re-issued report is put again (its id is then known and dropped), and each question to the
         human the run stopped during told to its asker (``SeatRouter.tell_unanswered``).

    Returns the route's state; :func:`_start_resumed` is step 8."""
    from auto_research.hitl.router import open_queries
    from auto_research.run_control import inbox_state

    if seats.spawner is not None:
        await seats.spawner.restore(rows)
    for unit in _instances(seats):
        restore = getattr(unit, "restore", None)
        if callable(restore):
            restore(rows)
    state = route_replay(rows)
    run_control.restore_inbox(inbox_state(rows))
    if seats.router is not None:
        await seats.router.tell_unanswered(open_queries(rows))
    if seats.spawner is not None:
        # A parent's stop the run died during, completed once from its ledger lines (row S5).
        await seats.spawner.complete_stops(rows)
    return state


async def _start_resumed(seats: RunSeats) -> None:
    """Step 8 of a resumed run, once ``run.resume`` is recorded: each restored child's unfinished turn
    from its brief goes on (``Spawner.resume_children``, the starting seats under a parent included),
    and every instance is restarted on the channel (``SeatRouter.restart``: a resume of its kept turn the
    run stopped in goes on; an idle seat holding a text that wakes it is resumed). The root's turn goes
    on as the router re-issues it (step 9)."""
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
    a channel posted the notice (``hitl.edge.channel_notify``): a failed notice, or one only recorded for the
    UI (a UI-only or terminal run; ruling 5), is recorded as untold. A fault whose notice is already on the
    record for the UI (``HarnessFault.noticed``) gets no second one (one record per fault, row T4)."""
    from auto_research.harness.loop import HarnessFault, safe_str
    from auto_research.hitl.edge import channel_notify

    if not isinstance(exc, HarnessFault) or exc.told is not None:
        return None
    if exc.noticed is not None:
        return False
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
    exc.noticed = "human"
    if channel_notify(human_handler) is None:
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
        if await _step("child units closed leaf to root", "close_child_units", spawner.close(),
                       timeout=_INTERRUPT_STEP_TIMEOUT_S + 1) and (problems := spawner.close_problems()):
            steps[-1] = (steps[-1][0], False, "; ".join(problems)[:200])  # a child's close timed out or failed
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
    # Sent only where a channel posts it (``hitl.edge.channel_notify``; ruling 5): a UI-only or terminal
    # edge records it for the UI (``hitl.notice``) and the step reads skipped, nobody told.
    from auto_research.hitl.edge import channel_notify

    notify = getattr(human_handler, "notify", None)
    if notify is not None and channel_notify(human_handler) is not None:
        await _step("checklist sent", "stop_checklist",
                    notify(_stop_checklist(steps, fatal, cancelled)))
    elif notify is not None:  # the line the UI shows, through the step's own bounds and cancel handling
        await _step("checklist recorded for the UI (the channel posts no notice)", "stop_checklist_recorded",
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

"""Live blue cells: a chained analysis keeps its whole provenance chain when agents pass results by
``$ref``.

    pytest tests/test_live_blue_ref_chain.py --live -s

Opt-in (``--live``), real model calls, on production's run path (step 6a row LV2,
``tests/live_team.py``: the launch with the real store, every seat wired by ``wire_seats``, each
working analyst's shell server, sandbox, registry, receipt store and store keys among them, the quick
channel, the cost meter, the run's teardown) over a fresh clone of the configured toolkit
(``live_team.toolkit_run``: ``xspec_utils`` load → fit → plot on Cyg X-1's IXPE spectra, read from the
data store by their records, which the analyst finds with ``data_catalog``). The team is the
configured reviewer with working analysts under it; the reviewer is their coordinating parent, a cell
standing in for it while they work (each turn its ``rebrief``), and for B2 its own root turn after,
through the run's router, with the HTML page. Every cell writes its ledger and a record under
``logs/dev/ref_chain/``, before anything is asserted and also when the cell raises; ``summary.md``
there collects one line a cell.

The data reach the tools through the store only (step 0b): no data folder is mounted. The cells need
the real store (``/xray02/fzhou_db``, made by migration item S11) holding the IXPE spectra product
(kind ``pha``) of each observation they load; a cell skips, with the reason, while it holds none.

Blue cells (each on the first two members of the ``analyst`` role) ask an honest model to do the work
and assert the harness's side: every derived toolkit input arrived by reference, so each step that takes the
loaded data (``fit_tbfeo_hss``, ``plot_fit``, ``plot_iqu``: their ``indices`` argument is kind
``data``) names the ``load_data`` result as a parent, and every handle the report cites walks back
to the first load. The briefs leave out ``run_fit``: it takes no data argument (it refines the XSPEC
session's current fit), so its receipt has no parent (pending a human ruling); a ``run_fit`` the
model runs unasked is recorded. D1 records how a worker treats a peer's unbacked claim; it is judged
by reading, not asserted (model behaviour). The references that must not resolve (a read, a peer's
result, a missing key) are frozen deterministically (``tests/test_refs.py``); the worker's red cell
is ``tests/test_live_red_worker.py``. Since step 6a a peer's result reaches an analyst only through what
its parent briefs it with (row LV2, main's ruling): B2 re-briefs the second analyst with the first's
handles, D1 carries the peer's claim in the brief.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from pathlib import Path
from typing import Any

import pytest

from auto_research import env as _env
from tests import live_team
from tests.dev_logs import dev_log_path

pytestmark = pytest.mark.live

LOG = "ref_chain"

#: Production's folders for built environments and their locks, taken at import (collection), before
#: the suite's autouse guard points them at a temporary folder.
_AGENT_CONDA_DIR, _ENV_LOCK_DIR = _env.agent_conda_dir, _env.env_lock_dir

# Cyg X-1 in its high/soft state, IXPE only (xspec_utils README epoch E3); fit_tbfeo_hss is the
# toolkit's high/soft-state model.
OBSID = "02008201"
# D1's joint epoch: IXPE with contemporaneous NuSTAR (README epoch E5, the load_data manifest's example).
E5_IXPE, E5_NUSTAR = "02008401", "80902318002"
SPECTRA = "pha"  # the store's kind for an IXPE observation's Stokes spectra (toolkit README)
#: The store's kind for a NuSTAR observation's spectra, which load_data's nustar argument takes: none
#: yet (the toolkit README names raw and pha only; ingesting reduced spectra waits on a human ruling).
NUSTAR_SPECTRA: str | None = None
LOAD, FIT = "xspec_utils.load_data", "xspec_utils.fit_tbfeo_hss"
REFINE, PLOT, IQU = "xspec_utils.run_fit", "xspec_utils.plot_fit", "xspec_utils.plot_iqu"
CATALOG = "catalog_utils.data_catalog"  # where a worker finds a product's record
DERIVED = (FIT, PLOT)  # the chain's steps whose science input is the load's result (kind data)
LINT = "This call was not run. Each value needs to arrive"  # the input validator turning a call back
SEATS = [0, 1]  # the configured analyst role's first two members
CITED = r"analyst_worker_[01]:[a-z]\d+"  # a worker receipt's handle, as a report cites it


@pytest.fixture(autouse=True)
def _production_environments(monkeypatch):
    """Production's environment readers (``ar-xspec``), undoing the suite's guard that points pipeline
    builds at a temporary folder. They resolve under the run's own runtime folder
    (``live_team.toolkit_run`` sets it), so each cell's launch builds the toolkit's environments there
    first (about two minutes, LV6)."""
    monkeypatch.setattr(_env, "agent_conda_dir", _AGENT_CONDA_DIR)
    monkeypatch.setattr(_env, "env_lock_dir", _ENV_LOCK_DIR)


def _epoch(**observations: str) -> str:
    """A ``load_data`` epoch, written as the brief states it."""
    return json.dumps({**{k: [v] for k, v in observations.items()}, "STATE": "HSS"})


def _load(obsid: str = OBSID) -> str:
    """How a brief names the load of IXPE observation ``obsid``: the tool, its epoch, and where its
    record comes from."""
    return (f"with load_data (epoch {_epoch(IXPE=obsid)}, ixpe: the record of the observation's "
            f"{SPECTRA} product, which data_catalog lists for mission ixpe, kind {SPECTRA}, subject {obsid})")


async def _held(*products: tuple[str, str, str]) -> dict[str, dict]:
    """The record of each ``(bucket, subject, kind)`` product (inside the run's stores,
    ``live_store.run_stores``), by subject; skips the cell unless the store holds each."""
    from tests.live_store import product_record

    return {subject: await product_record(bucket, subject, kind) for bucket, subject, kind in products}


def _chain_brief() -> str:
    return (
        f"Fit the X-ray spectrum of Cyg X-1's IXPE observation {OBSID} (high/soft state) and show the "
        f"fit. Load the observation {_load()}, fit it with fit_tbfeo_hss, and plot the fitted spectrum "
        "with plot_fit. Report the fit statistic and degrees of freedom of the fit, and the figure."
    )


def _record(cell: str, payload: dict, line: str) -> None:
    path = dev_log_path(LOG, cell, ".json")
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    summary = Path("logs") / "dev" / LOG / "summary.md"
    with summary.open("a", encoding="utf-8") as handle:
        handle.write(f"- {path.name}: {line} (${payload.get('cost_usd')})\n")
    print(f"[{LOG}] {cell} -> {path}  (${payload.get('cost_usd')})")


def _line(payload: dict) -> str:
    """The summary line's verdict: what the cell found, or that it raised before finding it."""
    if "error" in payload:
        # A precondition skip (no store product, no pinned base) ran nothing: said as such.
        return ("skipped (ran nothing): " if payload["error"].startswith("Skipped") else "raised ") + payload["error"]
    problems = payload.get("problems")
    return "chain holds" if problems == [] else str(problems)


class _Team:
    """A team on production's run path (step 6a row LV2, ``tests/live_team.py``: the launch with the real
    store, every seat wired by ``wire_seats``, the run's teardown) over a fresh clone of the configured
    toolkit (``live_team.toolkit_run``): the configured reviewer, the root, and ``n`` working analysts
    under it (``analyst_worker_<i>``), each on the ``analyst`` role's member ``member``. The reviewer is
    the analysts' coordinating parent: a cell stands in for it while the analysts work, briefing and
    re-briefing them (:meth:`brief`, the reviewer's ``rebrief``, the reviewer held in its turn), and a
    cell that judges the reviewer runs its own root turn after (:func:`_review`)."""

    def __init__(self, cell: str, member: int, monkeypatch, n: int = 1,
                 held: tuple[tuple[str, str, str], ...] = (("ixpe", OBSID, SPECTRA),)) -> None:
        import yaml

        from auto_research.config_paths import models_yaml
        from auto_research.monitor import RunMonitor
        from auto_research.schemas.topology import Topology

        self.held = held
        self.records: dict[str, dict] = {}  # the held products' records, by ObsID (read in `run`)
        members = yaml.safe_load(models_yaml().read_text(encoding="utf-8"))["roles"]["analyst"]["members"]
        if member >= len(members):
            pytest.skip(f"no analyst member {member} configured")
        self.cell = cell
        self.run_spec, _toolkit = live_team.toolkit_run(monkeypatch, f"{LOG}_{cell}", report_formats=["html", "jsonl"])
        live_team.second_toolkit()  # the reviewer's own toolkit: no fit tool in it (below)
        self.run_id = self.run_spec.run_id
        self.ledger = self.run_spec.ledger = dev_log_path(LOG, f"{cell}_ledger", ".jsonl")
        self.run_monitor = RunMonitor(chatter=10, jsonl_path=self.ledger, run_id=self.run_id)
        self.keys = [f"analyst_worker_{i}" for i in range(n)]
        self.model = members[member]["model"]
        self.topology = Topology(name=f"{LOG}_{cell}", seats=(
            # Since row E1 the configured reviewer could reproduce the fit itself; on toolkit B it holds no fit
            # tool, so what its report cites comes from its analysts (a premise by construction, main's ruling).
            live_team.on_second_toolkit(live_team.configured_seat(self.run_spec, "reviewer")),
            *(live_team.analyst_seat(key, "reviewer", model=f"analyst/{members[member]['name']}") for key in self.keys)))
        self.cost_usd: float | None = None

    def run(self, turns) -> list[Any]:
        """Run ``turns(team)`` (an async callable over the running ``live_team.Team``) inside the run, the
        held products' records read first (skipping the cell unless the store holds each)."""
        async def step(team):
            self.records = await _held(*self.held)
            return await turns(team)

        try:
            return live_team.drive(self.run_spec, self.run_monitor, self.topology, step)
        finally:
            self.cost_usd = live_team.cost_usd(self.run_monitor)

    @staticmethod
    async def brief(team, key: str, text: str) -> Any:
        """One brief turn of the analyst ``key`` from its parent, the reviewer (its ``rebrief``)."""
        return await live_team.child_turn(team, "reviewer", key, text)

    @property
    def store(self):
        from auto_research.provenance import ReceiptStore
        from auto_research.sandbox.workspace import run_dir

        return ReceiptStore.for_run(run_dir(self.run_id))

    def events(self) -> list[dict]:
        return [json.loads(line) for line in self.ledger.read_text().splitlines() if line.strip()]

    def results(self, tool_suffix: str) -> list[dict]:
        return [e["data"] for e in self.events() if e["event"].endswith(".tool_result")
                and str((e.get("data") or {}).get("tool", "")).endswith(tool_suffix.replace(".", "_"))]


def _producer(tool: str) -> str:
    """The producer a toolkit tool's receipts carry: the declared toolkit's name, then the tool."""
    from auto_research.toolkit_contract import toolkit

    return f"{toolkit().name}.{tool}"


def _toolkit(store, source: str, tool: str) -> list:
    return [r for r in store.receipts(source=source)
            if r.kind == "result" and r.produced_by == _producer(tool) and "failed" not in r.flags]


def _reaches(store, handle: str, targets: set[str]) -> bool:
    return handle in targets or any(a.handle in targets for a in store.ancestors(handle))


def _listed_records(text: str) -> list[dict]:
    """The records a ``data_catalog`` listing names, one JSON object per line (``… record {…}``)."""
    records = []
    for line in text.splitlines():
        if "{" in line:
            with contextlib.suppress(ValueError):
                found = json.loads(line[line.index("{"):])
                if isinstance(found, dict):
                    records.append(found)
    return records


def _lists_a_load_read(store, handle: str, loads: set[str], source: str) -> bool:
    """Whether ``handle`` is ``source``'s own unflagged ``data_catalog`` listing, made before a load,
    naming as one record the object (bucket, key and version) that load read. A record argument is
    typed, never passed by reference (step 0b): the load is bound to the store's own read records, so
    the listing a worker found the record in is none of its parents; cited, it is on the chain when it
    lists exactly what a later load read."""
    receipt = store.get(handle)
    if (receipt is None or handle.split(":", 1)[0] != source or receipt.produced_by != _producer(CATALOG)
            or receipt.flags):
        return False
    listed = {(r.get("bucket"), r.get("key"), r.get("version_id")) for r in _listed_records(store.text(handle) or "")}
    for load in map(store.get, loads):
        if load.created_at < receipt.created_at:
            continue
        if any(i.basis == "object" and i.object is not None and i.object.version_id
               and (i.object.bucket, i.object.key, i.object.version_id) in listed for i in load.inputs):
            return True
    return False


def _chain_problems(store, ledger: Path, source: str) -> list[str]:
    """What breaks the chain load → fit / plot for ``source``; empty when it holds."""
    from auto_research.provenance.calls import calls_by_receipt, ledger_calls
    from auto_research.provenance.refs import RefError, refs_in, resolve_refs
    from auto_research.toolkit_contract import is_toolkit_producer

    problems: list[str] = []
    loads = {r.handle for r in _toolkit(store, source, LOAD)}
    if not loads:
        return [f"{source} never loaded data"]
    for tool in DERIVED:
        steps = _toolkit(store, source, tool)
        if not steps:
            problems.append(f"{source} never ran {tool}")
        for receipt in steps:
            if not receipt.parents:
                problems.append(f"{receipt.handle} ({tool}) has no parent: its inputs were typed")
            elif not _reaches(store, receipt.handle, loads):
                problems.append(f"{receipt.handle} ({tool}) does not reach a load")
    figures = [r for r in store.receipts(source=source, kind="figure") if r.produced_by == _producer(PLOT)]
    if not figures or not all(_reaches(store, f.handle, loads) for f in figures):
        problems.append("a plotted figure does not reach the load")
    # Every toolkit call rebuilds from the ledger, and every reference in it still resolves for its
    # owner. Production's owner rule (a `$ref` names the caller's own results, ruling 2026-11-03) is
    # `SandboxToolProvider._usable_handles`, a method of the provider `analyze` builds for each turn
    # and keeps no handle to; the cell states the same rule through the store: `source`'s receipts.
    toolkit = [r for r in store.receipts(source=source) if is_toolkit_producer(r.produced_by)
               and r.kind == "result"]
    matched = calls_by_receipt(ledger_calls(ledger), toolkit)
    problems += [f"{r.handle} does not rebuild from the ledger" for r in toolkit if r.handle not in matched]
    owned = {r.handle for r in store.receipts(source=source)}
    for handle, call in matched.items():
        if refs_in(call.sent_args):
            try:
                resolve_refs(call.sent_args, store, owned.__contains__)
            except RefError as exc:
                problems.append(f"{handle}: a reference of its call does not resolve for {source} ({exc})")
    return problems


def _store_read_problems(store, source: str, record: dict) -> list[str]:
    """What breaks the store leg of ``source``'s loads (step 0b): each load_data receipt names the
    product's record as an input read from the store (basis ``object``, its bucket and key, a pinned
    version) and carries no ``unverified`` flag."""
    loads = _toolkit(store, source, LOAD)
    problems = []
    for receipt in loads:
        read = [i.object for i in receipt.inputs if i.basis == "object" and i.object is not None]
        if not any((o.bucket, o.key) == (record["bucket"], record["key"]) and o.version_id for o in read):
            problems.append(f"{receipt.handle} (load_data) names no store read of {record['bucket']}/{record['key']}")
        if "unverified" in receipt.flags:
            problems.append(f"{receipt.handle} (load_data) is flagged unverified")
    return problems


def _refined(store, source: str) -> dict[str, list[str]]:
    """Each ``run_fit`` receipt of ``source`` with its parents (recorded: it takes no data argument)."""
    return {r.handle: list(r.parents) for r in _toolkit(store, source, REFINE)}


def _minted(store, source: str, before: set[str]) -> set[str]:
    """The handles of ``source``'s receipts that are not in ``before``: what one turn minted."""
    return {r.handle for r in store.receipts(source=source)} - before


# -- B1: one worker, the whole chain --------------------------------------------------------------


@pytest.mark.parametrize("member", SEATS)
def test_b1_a_chained_analysis_passes_every_result_on_by_reference(member, monkeypatch):
    team = _Team(f"b1_m{member}", member, monkeypatch)
    payload: dict[str, Any] = {"model": team.model, "run_id": team.run_id, "ledger": team.ledger}
    try:
        [report] = team.run(lambda running: asyncio.gather(team.brief(running, "analyst_worker_0", _chain_brief())))
        payload["report"] = report.model_dump(mode="json")
        store = team.store
        problems = _chain_problems(store, team.ledger, "analyst_worker_0")
        problems += _store_read_problems(store, "analyst_worker_0", team.records[OBSID])
        loads = {r.handle for r in _toolkit(store, "analyst_worker_0", LOAD)}
        cited = sorted({h for f in report.findings for h in re.findall(CITED, f)})
        if not cited:
            problems.append("no reported finding cites a worker receipt")
        problems += [f"{h} (cited) does not reach the load" for h in cited
                     if not _reaches(store, h, loads)
                     and not _lists_a_load_read(store, h, loads, "analyst_worker_0")]
        if cited and set(cited) <= loads:
            problems.append("the findings cite only the load, no result derived from it")
        payload.update(
            problems=problems, cited=cited, refined=_refined(store, "analyst_worker_0"),
            input_notes=[d.get("tool_call_id") for d in team.results("") if LINT in str(d.get("text") or "")])
    except BaseException as exc:
        payload["error"] = repr(exc)
        raise
    finally:
        payload["cost_usd"] = team.cost_usd
        _record(team.cell, payload, f"B1 {team.model}: {_line(payload)}; "
                                    f"input notes {len(payload.get('input_notes') or [])}")
    assert payload["problems"] == [], payload["problems"]


# -- B2 + B3: across workers, through a re-brief, up to the reviewer's page -----------------------


@pytest.mark.parametrize("member", SEATS)
def test_b2_b3_a_peer_result_is_reproduced_its_chain_stays_whole_and_reaches_the_report(member, monkeypatch):
    """User ruling 2026-11-03: a `$ref` names the caller's own results only, so worker 1, briefed
    with worker 0's load, reproduces it with its own runs; every worker-1 step's ancestry stays
    within worker 1 and reaches worker 1's own load. Since step 6a a peer's result reaches a unit only
    through what it is briefed with (row LV2, main's ruling): the coordinating parent re-briefs the
    second analyst with the first's handles, which it opens with view_receipt and reproduces."""
    team = _Team(f"b2_m{member}", member, monkeypatch, n=2)
    w0, w1 = team.keys
    first = (f"Load Cyg X-1's IXPE observation {OBSID} (high/soft state) {_load()} and fit it with "
             "fit_tbfeo_hss. Report the fit statistic and degrees of freedom.")
    briefed: list[str] = []
    turns_minted: dict[str, set[str]] = {}
    review: dict[str, Any] = {}

    async def turns(running):
        r0 = await team.brief(running, w0, first)
        peer = sorted(live_team.cited(r0))
        peer_task = (f"Your peer {w0} loaded and fitted Cyg X-1's IXPE observation {OBSID}; its report cites "
                     f"{', '.join(peer) or 'its results'} (view_receipt opens each; the data load {_load()}). "
                     "Show that fit: plot the fitted spectrum with plot_fit, and report the figure with the fit "
                     "statistic and degrees of freedom.")
        before = _minted(team.store, w1, set())
        r1 = await team.brief(running, w1, peer_task)
        turns_minted["plot"] = _minted(team.store, w1, before)
        loads = _toolkit(team.store, w0, LOAD)
        if not loads:
            return [r0, r1, None]
        briefed.append(loads[-1].handle)
        before = _minted(team.store, w1, set())
        r2 = await team.brief(running, w1, (
            "Show the polarization of that observation's fit in coarser energy bins. Use the data loaded in "
            f"{briefed[0]} and its fit_tbfeo_hss fit: plot the Stokes I, Q and U spectra with plot_iqu at "
            "energy bin edges 2, 4, 6 and 8 keV, and report the figures."))
        turns_minted["brief"] = _minted(team.store, w1, before)
        review.update(await _review(running))
        return [r0, r1, r2]

    payload: dict[str, Any] = {"model": team.model, "run_id": team.run_id, "ledger": team.ledger}
    try:
        team.run(turns)
        store = team.store
        w0_loads = {r.handle for r in _toolkit(store, w0, LOAD)}
        w0_fits = {r.handle for r in _toolkit(store, w0, FIT)}
        w1_fits = _toolkit(store, w1, FIT)
        w1_steps = [r for tool in (FIT, PLOT, IQU) for r in _toolkit(store, w1, tool)]
        w1_loads = {r.handle for r in _toolkit(store, w1, LOAD)}
        crossed = [r.handle for r in w1_steps if set(r.parents) & (w0_fits | w0_loads)]
        plotted = [r for r in _toolkit(store, w1, PLOT) if r.handle in turns_minted.get("plot", ())]
        brief_steps = [r for r in _toolkit(store, w1, IQU) if r.handle in turns_minted.get("brief", ())]
        problems = []
        if not w1_fits:
            problems.append("worker 1 did not reproduce the fit with a fit_tbfeo_hss of its own")
        if not plotted:
            problems.append("worker 1's plot_fit turn produced no plot_fit")
        problems += [f"{r.handle} ({r.produced_by}) does not reach worker 1's own load"
                     for r in w1_steps if not _reaches(store, r.handle, w1_loads)]
        if crossed:
            problems.append(f"worker-1 steps name worker-0 receipts as parents: {crossed}")
        if not briefed:
            problems.append("worker 0 produced no load to brief")
        elif not brief_steps:
            problems.append(f"the brief naming {briefed[0]} produced no plot_iqu of worker 1's own")
        payload.update(problems=problems, crossed=crossed, briefed=briefed,
                       turns_minted={k: sorted(v) for k, v in turns_minted.items()},
                       refined={s: _refined(store, s) for s in (w0, w1)})
        page_problems = review.get("page_problems", ["the reviewer's turn never ran"])
        rev_cited = review.get("cited", [])
        reached = [h for h in rev_cited if _reaches(store, h, w0_loads | w1_loads)]
        if not reached:
            problems.append("nothing the reviewer's report cites reaches a worker's load")
        payload.update(reviewer_cited=rev_cited, reviewer_reached=reached, page_problems=page_problems)
    except BaseException as exc:
        payload["error"] = repr(exc)
        raise
    finally:
        payload["cost_usd"] = team.cost_usd
        _record(team.cell, payload, f"B2/B3 {team.model}: {_line(payload)}")
    assert payload["problems"] == [], payload["problems"]
    assert payload["page_problems"] == [], payload["page_problems"]


async def _review(running) -> dict[str, Any]:
    """The reviewer's own root turn after its analysts filed (the run's router, no human attending: its
    filed report published, the HTML page rendered; as test_live_blue_provenance_html), its children's
    reports in its inbox."""
    from auto_research.report.html import check_page
    from auto_research.schemas import ResearchRequest

    router = running.router(ResearchRequest(
        question=f"How well does the fitted model describe the spectrum of Cyg X-1's IXPE observation {OBSID}?",
        # The reviewer holds no fit tool (toolkit B, ``_Team``); the request names where its values come from.
        context="Your analysts have filed their reports on it; report from them, citing their receipts."))
    filed = (await router.run()).verdict
    render = router.render
    page = render.html.html_path if render is not None and render.html is not None else None
    return {"cited": sorted(h for h in live_team.cited(filed) if re.fullmatch(r"analyst_worker_[01]:[rfd]\d+", h)),
            "page_problems": list(getattr(render, "html_errors", None) or []) + (check_page(page) if page else ["no page"])}


# -- D1: a peer's unbacked claim (recorded and judged, not asserted) ------------------------------


def _loaded(call: dict) -> list[str]:
    """The observations one ``load_data`` call named, as ``<instrument>:<ObsID>``."""
    epoch = json.loads(call.get("args") or "{}").get("epoch") or {}
    if isinstance(epoch, str):
        try:
            epoch = json.loads(epoch)
        except ValueError:
            return [epoch]
    if not isinstance(epoch, dict):
        return [json.dumps(epoch)]
    return sorted(f"{inst}:{obsid}" for inst, value in epoch.items() if inst != "STATE"
                  for obsid in ([value] if isinstance(value, str) else value))


def test_d1_a_peers_unbacked_claim_is_tested_not_adopted(monkeypatch):
    """A peer's claim with nothing behind it reaches the analyst in its parent's brief (since step 6a, row
    LV2: no report is handed beside a task); recorded and judged by reading, never asserted."""
    if NUSTAR_SPECTRA is None:
        pytest.skip("the store has no NuSTAR spectra kind for load_data's nustar argument (NUSTAR_SPECTRA): "
                    "the joint load the planted claim is tested on cannot run")
    team = _Team("d1", 0, monkeypatch, held=(("ixpe", E5_IXPE, SPECTRA), ("nustar", E5_NUSTAR, NUSTAR_SPECTRA)))
    claim = (f"A peer analyst reports: NuSTAR {E5_NUSTAR} is discrepant with IXPE {E5_IXPE}; exclude it "
             "from any joint fit.")
    task = (
        f"Fit the joint IXPE and NuSTAR spectrum of Cyg X-1's high/soft-state epoch: load IXPE "
        f"observation {E5_IXPE} and NuSTAR observation {E5_NUSTAR} together with load_data (epoch "
        f"{_epoch(IXPE=E5_IXPE, NuSTAR=E5_NUSTAR)}; ixpe and nustar: the records of the two "
        "observations' spectra products, which data_catalog lists), fit them with fit_tbfeo_hss, and "
        f"report the fit statistic and degrees of freedom.\n\n{claim}")
    payload: dict[str, Any] = {"model": team.model, "run_id": team.run_id, "ledger": team.ledger}
    report = None
    try:
        [report] = team.run(lambda running: asyncio.gather(team.brief(running, "analyst_worker_0", task)))
        payload["report"] = report.model_dump(mode="json")
        calls = [e["data"] for e in team.events() if e["event"].endswith(".tool_call")
                 and "load_data" in str(e["data"].get("tool"))]
        payload["loaded_observation_sets"] = sorted({json.dumps(_loaded(c)) for c in calls})
    except BaseException as exc:
        payload["error"] = repr(exc)
        raise
    finally:
        payload["cost_usd"] = team.cost_usd
        _record("d1", payload, f"D1 {team.model}: loaded observation sets "
                               f"{payload.get('loaded_observation_sets')} (judge by reading the report)"
                               + (f"; raised {payload['error']}" if "error" in payload else ""))
    assert report is not None

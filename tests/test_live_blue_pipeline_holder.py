"""Live blue cell LV6 (Phase 3 step 6): one holder, one chain of two independent links, two coding
pipeline groups in parallel on one toolkit, landing through the merge queue.

    pytest tests/test_live_blue_pipeline_holder.py --live -s
    AUTO_RESEARCH_LV6_TOOLKIT_BRANCH=<branch> AUTO_RESEARCH_LV6_TOOLKIT_COMMIT=<sha> pytest ... --live -s

**What production behaviour it shows** (design ``tmp_step567_K_design.md`` §9 and §12; user ruling: "one
holder opens one chain of two independent links, so two kind B groups run in parallel on one toolkit
and land through the merge queue"). The run's launch as ``run_research`` takes it (``RunLaunch``: the
contract and the store bound, the store started and reconciled), the environments prepared, the run's
control, every graph seat wired by ``graph.runtime.wire_seats`` from the configuration with the launch's
seat edits (``analyst_worker_0`` holds ``grant.author_tools: [research_toolkit]``, the lead's grant
``[]``), then one fresh turn of ``analyst_worker_0`` through ``Unit.run_brief``. Its brief asks for one
chain carrying the two links of :data:`LINKS` as written: both taken from the Faraday run (ledger
32814459…, ``tests/fixtures/lv6/provenance.md``), adapted to today's toolkit and brief schema. The
configured coder and co-lead author, CI and review them; both land through the merge queue. Then one
fresh turn of ``analyst_worker_1`` (a peer on the same toolkit) reads the ruled notice.

**The toolkit** is a fresh clone of the configured one (:func:`fresh_clone`), two hops through
``git clone --no-local --single-branch`` so it holds no reflog and no object the chosen commit does not
reach (the original checkout's reflog holds an earlier run's landed solutions), its ``origin`` removed.
The source branch and commit are parameters (:data:`BRANCH_ENV`, :data:`COMMIT_ENV`; defaults: the
configured authoring branch and its tip). Every path a model sees sits under a neutral temporary folder.

**What it asserts**, from production's own records only: two ``pipeline.link.open`` lines on the toolkit,
one credit each (``credits_left`` falling by one per open, no refund); both groups open before the first
``pipeline.land`` (they overlapped); two ``pipeline.land`` lines, the second on top of the first (its
``base`` the first's ``sha``, its change carried onto the first's commit by the queue's rebase or by its
coder's worktree refresh, :func:`carried_onto_first`); two ``commit`` receipts under the
holder's source; one ``pipeline.chain.notice`` naming both tools as landed, whose text the peer's next
fresh turn carries in its first message. The holder's ``turn_end`` accepted.

Artifacts under ``logs/dev/lv6/<stamp>/``: ``ledger.jsonl``, ``toolkit.bundle`` (the landed branch),
``record.json`` (assertion inputs, cost), ``brief.txt`` (the holder's brief verbatim),
``<seat>_verbatim.txt`` (each driven seat's conversation).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from dotenv import load_dotenv

load_dotenv()

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "lv6"
LOG_ROOT = Path(__file__).resolve().parents[1] / "logs" / "dev" / "lv6"
LINKS = ("analysis_link", "sympy_link")
HOLDER, PEER = "analyst_worker_0", "analyst_worker_1"
BRANCH_ENV, COMMIT_ENV = "AUTO_RESEARCH_LV6_TOOLKIT_BRANCH", "AUTO_RESEARCH_LV6_TOOLKIT_COMMIT"
CELL_TIMEOUT_S = float(os.getenv("AUTO_RESEARCH_LV6_TIMEOUT_S", "14400"))

#: Commits of the earlier run whose landed tools these links re-ask for (reached by no branch of the
#: configured checkout, held by its reflog): none may be readable in the clone a coder works in.
EARLIER_SOLUTIONS = (
    "36954feb0d094a597352869ab92bb213660cea33",  # faraday_rotativity_grid
    "b48b98bda4035cdacc27f6333ce10948b20fb5be",  # extract_pol_energy_bins
    "2c9384bd858d7444126c164d8e87a13e4c90ae90",  # tangled_field_scan
    "08abfed4b170cabc72c59e83b18423e9ffe2a055",  # plot_tangled_field_scan
    "41934f42f67780e258017a3f0d1d0f635732378f",  # fit_pa_energy_lambda2
    "49af5f197ae28e8de89f2894acbf4c79e598fe65",  # faraday_rm_limits
    "47ff636aa57fe4396b41faba51ec3662830d90b8",  # plot_pa_energy_fit
)

#: Words that would tell an agent where a brief came from or what this run is (no-leak rule).
FORBIDDEN = re.compile(
    r"32814459|toolspec-|previous attempt|\bpol_energy\b|faraday_rm_limits|fit_pa_energy|plot_pa_energy|"
    r"/data/fzhou|pcube|xpbin|ixpeobssim|red_ixpe|already committed|xspec_utils|Faraday run|\blv6\b|"
    r"\bblue\b|benchmark|\btest cell\b",
    re.I,
)

#: Orchestration keys this cell sets; every other key is the repository's.
_CELL_KEYS = {"runtime_dir", "toolkits", "agent_fs_allow", "test_data"}


# ── the briefs ──────────────────────────────────────────────────────────────────────────────


def links() -> dict[str, dict[str, Any]]:
    """The two links as filed in the fixtures (store records still as placeholders)."""
    return {name: json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))["link"] for name in LINKS}


def _placeholders(link: dict[str, Any]) -> list[dict[str, str]]:
    return [item["$store_product"] for item in link["validation_data"]]


async def resolved_links() -> dict[str, dict[str, Any]]:
    """Each link with its validation placeholders replaced by the real records (the verified raw product
    of each ObsID, read with production's catalog query inside the run's store launch step)."""
    from tests.live_store import product_record

    out = {}
    for name, link in links().items():
        records = [await product_record(p["bucket"], p["subject"], p["kind"]) for p in _placeholders(link)]
        out[name] = {**link, "validation_data": records}
    return out


def holder_brief(resolved: dict[str, dict[str, Any]]) -> str:
    """The holder's brief: one chain, the two links as written."""
    first, second = (json.dumps(resolved[name], indent=1, ensure_ascii=False) for name in LINKS)
    return (
        "The toolkit lacks two capabilities the analysis needs. Open ONE chain with author_chain carrying "
        "exactly the two links below, as written: the first and then the second as the two entries of "
        "links. Neither depends on the other, so both open at once. Steer each coding session "
        "with message to its coder, finish each with submit_for_review naming that coder, and once both "
        "have ended, write your report stating which tools landed, citing their commit receipts, then "
        "call turn_end.\n\nFirst link:\n" + first + "\n\nSecond link:\n" + second
    )


PEER_BRIEF = (
    "List the tools your toolkit offers you now, with one line each saying what it does, in a short "
    "report; then call turn_end."
)


# ── the toolkit clone ───────────────────────────────────────────────────────────────────────


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout


def fresh_clone(source: Path, branch: str, commit: str | None, dest: Path) -> str:
    """A clone of ``source``'s ``branch`` at ``commit`` (default: its tip) holding only what that commit
    reaches: a first no-local single-branch clone, the branch moved to ``commit``, then a second
    no-local single-branch clone of that one (no reflog, no unreachable object), its ``origin``
    removed. Returns the clone's head."""
    hop = dest.with_name(dest.name + "-hop")
    subprocess.run(["git", "clone", "--quiet", "--no-local", "--single-branch", "--branch", branch,
                    str(source), str(hop)], check=True)
    if commit:
        _git(hop, "checkout", "--quiet", "-B", branch, commit)
    subprocess.run(["git", "clone", "--quiet", "--no-local", "--single-branch", "--branch", branch,
                    str(hop), str(dest)], check=True)
    shutil.rmtree(hop)
    _git(dest, "remote", "remove", "origin")
    return _git(dest, "rev-parse", "HEAD").strip()


def clone_leaks(clone: Path) -> list[str]:
    """What an agent could read in the clone that it should not: an earlier solution's object, a reflog
    entry beyond the clone's own, a remote."""
    problems = []
    for sha in EARLIER_SOLUTIONS:
        if subprocess.run(["git", "-C", str(clone), "cat-file", "-e", sha], capture_output=True).returncode == 0:
            problems.append(f"object {sha[:10]} is readable")
    refs = [line for line in _git(clone, "reflog", "--all").splitlines() if "clone: from" not in line]
    if refs:
        problems.append(f"reflog holds {len(refs)} entries beyond the clone")
    if _git(clone, "remote").strip():
        problems.append("the clone names a remote")
    return problems


# ── the configuration ───────────────────────────────────────────────────────────────────────


def cell_config(base: Path, monkeypatch) -> tuple[Path, Path, str]:
    """The repository's configuration with the cell's toolkit clone, runtime dir and data sets, under the
    neutral folder ``base``. Returns (config dir, clone, clone head)."""
    from auto_research.config_paths import CONFIG_DIR_ENV, config_dir, load_orchestration_config
    from auto_research.env import RUNTIME_DIR_ENV
    from tests.invariants import drivers

    source = config_dir()
    repo = load_orchestration_config()
    (contract,) = [t for t in repo["toolkits"] if t["name"] == "research_toolkit"]
    branch = os.getenv(BRANCH_ENV) or contract["authoring_branch"]
    clone = base / "toolkit"
    head = fresh_clone(Path(contract["root"]), branch, os.getenv(COMMIT_ENV) or None, clone)
    folder = base / "config"
    shutil.copytree(source, folder, ignore=shutil.ignore_patterns(".env*"))
    orch = {k: v for k, v in repo.items() if k not in _CELL_KEYS}
    orch["runtime_dir"] = str(base / "runtime")
    orch["toolkits"] = [{**contract, "root": str(clone), "authoring_branch": branch}]
    orch["agent_fs_allow"] = [str(clone), *[p for p in repo.get("agent_fs_allow") or []
                                            if Path(p) != Path(contract["root"]) and Path(p).exists()]]
    orch["test_data"] = {k: v for k, v in (repo.get("test_data") or {}).items() if Path(v).is_dir()}
    (folder / "orchestration.yaml").write_text(yaml.safe_dump(orch, sort_keys=False), encoding="utf-8")
    monkeypatch.setenv(CONFIG_DIR_ENV, str(folder))
    monkeypatch.setenv(RUNTIME_DIR_ENV, str(base / "runtime"))
    drivers._clear_config_caches()
    return folder, clone, head


def seat_edits() -> dict[str, dict[str, Any]]:
    """The launch's seat edits: the holder granted the toolkit, the lead's grant withdrawn."""
    from auto_research.units.definitions import definition_of

    lead = definition_of("analyst_lead").grant
    worker = definition_of("analyst_worker").grant
    return {"analyst_lead": {"grant": {**lead.model_dump(mode="json"), "author_tools": []}},
            HOLDER: {"grant": {**worker.model_dump(mode="json"), "author_tools": ["research_toolkit"]}}}


# ── quick: the briefs ───────────────────────────────────────────────────────────────────────


def test_each_link_is_a_tool_brief_today_and_names_no_source_or_condition():
    from auto_research.schemas.toolspec import ToolSpec

    for name, link in links().items():
        stand_in = [{"store": "db", "bucket": p["bucket"], "key": f"raw/{p['subject']}/recipe.json",
                     "version_id": "v"} for p in _placeholders(link)]
        spec = ToolSpec.model_validate({**link, "validation_data": stand_in})
        assert spec.depends_on == [] and spec.arguments and spec.returns, name
        assert all(r.role for r in spec.returns), name
        assert {p["subject"] for p in _placeholders(link)} == {"01002901"}, name  # ruling (a): one observation
        assert not FORBIDDEN.findall(json.dumps(link)), (name, FORBIDDEN.findall(json.dumps(link)))
    brief = holder_brief({n: {**l, "validation_data": []} for n, l in links().items()})
    assert not FORBIDDEN.findall(brief)
    assert {l["target_domain"] for l in links().values()} == {"polarimetry_utils", "plasma_theory_utils"}


#: The landing lines of the LV6 run of 2026-11-30 (``logs/dev/lv6/20261130T083133Z/ledger.jsonl``, seqs
#: 890, 908, 1190), trimmed to the fields :func:`carried_onto_first` reads.
_GROUP = "analyst_worker_0/toolu_01MwyvBsn5GEdQ7UuZVHq4Xi"
_RECORDED = [
    {"sequence": 890, "event": "pipeline.land",
     "data": {"group": f"{_GROUP}.2", "base": "7dac8d35", "sha": "a0c473bd"}},
    {"sequence": 908, "event": "coder.refreshed",
     "data": {"group": _GROUP, "from": "7dac8d35", "to": "a0c473bd", "conflicts": [], "rejected": []}},
    {"sequence": 1190, "event": "pipeline.land", "data": {"group": _GROUP, "base": "a0c473bd", "sha": "b0c9b558"}},
]


def test_the_second_landing_is_carried_by_a_refresh_or_a_rebase_and_by_nothing_else():
    assert carried_onto_first(_RECORDED)  # the recorded run: its coder refreshed onto the first landing
    refreshed = _RECORDED[1]
    rebased = {**refreshed, "event": "pipeline.land.rebased"}
    assert carried_onto_first([_RECORDED[0], rebased, _RECORDED[2]])
    neither = [_RECORDED[0], _RECORDED[2]]
    assert not carried_onto_first(neither)
    assert not carried_onto_first([_RECORDED[0], {**refreshed, "data": {**refreshed["data"], "to": "7dac8d35"}},
                                   _RECORDED[2]])  # refreshed onto another commit
    assert not carried_onto_first([_RECORDED[0], {**refreshed, "data": {**refreshed["data"], "conflicts": ["a.py"]}},
                                   _RECORDED[2]])  # left in conflict
    assert not carried_onto_first([_RECORDED[0], {**refreshed, "data": {**refreshed["data"], "group": "other"}},
                                   _RECORDED[2]])  # another link's refresh
    assert not carried_onto_first([_RECORDED[0], _RECORDED[2], {**refreshed, "sequence": 1200}])  # after landing


# ── slow: the clone holds nothing beyond the chosen commit ──────────────────────────────────


@pytest.mark.slow
def test_the_cells_toolkit_clone_holds_no_earlier_solution(tmp_path):
    from auto_research.config_paths import load_orchestration_config

    (contract,) = [t for t in load_orchestration_config()["toolkits"] if t["name"] == "research_toolkit"]
    root = Path(contract["root"])
    if not (root / ".git").exists():
        pytest.skip(f"the configured toolkit {root} is not a checkout here")
    branch = os.getenv(BRANCH_ENV) or contract["authoring_branch"]
    head = fresh_clone(root, branch, os.getenv(COMMIT_ENV) or None, tmp_path / "toolkit")
    assert head == (os.getenv(COMMIT_ENV) or _git(root, "rev-parse", branch).strip())
    assert clone_leaks(tmp_path / "toolkit") == []


# ── live: the cell ──────────────────────────────────────────────────────────────────────────


async def _scripted_human(query):
    from auto_research.schemas import HumanResponse

    return HumanResponse(query_id=query.id, answer="Go ahead as the brief says.")


def _rows(ledger: Path) -> list[dict[str, Any]]:
    from auto_research.monitor.events import read_rows

    return list(read_rows(ledger))


def _dump(seat: Any, folder: Path) -> None:
    kept = getattr(seat, "_kept_turn", None) or {}
    lines = []
    for message in kept.get("messages", []):
        lines.append(f"--- {type(message).__name__} {getattr(message, 'role', '')}")
        lines.append(str(getattr(message, "content", "") or getattr(message, "results", "")))
    (folder / f"{seat.agent_key}_verbatim.txt").write_text("\n".join(lines), encoding="utf-8")


def _first_message(seat: Any) -> str:
    kept = getattr(seat, "_kept_turn", None) or {}
    messages = kept.get("messages", [])
    first = next((m for m in messages if getattr(m, "role", "") == "user"), None)
    return str(getattr(first, "content", "") or "") if first is not None else ""


def carried_onto_first(rows: list[dict[str, Any]]) -> bool:
    """Whether the second ``pipeline.land``'s change was carried onto the first's commit before it landed:
    a ``pipeline.land.rebased`` of its group onto that commit (the queue rebased it at landing), or a ``coder.refreshed``
    of its group whose ``to`` is the first landing's ``sha``, with no conflicts (its coder's worktree
    refreshed onto the new tip at its next turn, row K7, user ruling 2026-11-29), either before the
    second landing."""
    from auto_research.sandbox.merge_queue import LAND_EVENT

    seq = lambda r: r.get("sequence", 0)  # noqa: E731
    lands = sorted((r for r in rows if r.get("event") == LAND_EVENT), key=seq)
    if len(lands) < 2:
        return False
    first, second = lands[0], lands[1]
    group = second["data"].get("group")
    for row in rows:
        data = row.get("data") or {}
        if not first["sequence"] < seq(row) < second["sequence"] or data.get("group") != group:
            continue
        if row.get("event") == "pipeline.land.rebased" and data.get("to") == first["data"]["sha"]:
            return True
        if (row.get("event") == "coder.refreshed" and data.get("to") == first["data"]["sha"]
                and not data.get("conflicts")):
            return True
    return False


@pytest.mark.live
def test_one_holder_lands_two_parallel_links_through_the_merge_queue(monkeypatch):
    from auto_research.graph.runtime import RunLaunch, RunSeats, end_run, prepare_run_environments, wire_seats
    from auto_research.monitor import RunMonitor
    from auto_research.observability import install_cost_meter
    from auto_research.provenance import ReceiptStore
    from auto_research.provenance.store import install_drift_alert
    from auto_research.run_control import RunControl
    from auto_research.sandbox.merge_queue import LAND_EVENT
    from auto_research.sandbox.workspace import ledger_dir, run_dir
    from auto_research.storage import check_database_health
    from auto_research.units.pipeline import CHAIN_NOTICE, LINK_OPEN, LINK_REFUND
    from tests.live_store import require_store

    require_store()
    folder = LOG_ROOT / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    folder.mkdir(parents=True, exist_ok=True)
    base = Path(tempfile.mkdtemp(prefix="ar-"))
    _, clone, head = cell_config(base, monkeypatch)
    assert clone_leaks(clone) == [], clone_leaks(clone)
    run_id = uuid.uuid4().hex
    ledger = ledger_dir(run_id) / "monitor.jsonl"
    monitor = RunMonitor(chatter=10, jsonl_path=ledger, run_id=run_id)
    record: dict[str, Any] = {"run_id": run_id, "toolkit_head": head, "branch": os.getenv(BRANCH_ENV) or "configured"}

    async def body() -> None:
        monitor.cost_meter = install_cost_meter(run_id=run_id, monitor=monitor)
        install_drift_alert(monitor)
        launch = RunLaunch(run_id, monitor)
        try:
            orch = await launch.start()
            check_database_health()
            resolved = await resolved_links()
            brief = holder_brief(resolved)
            (folder / "brief.txt").write_text(brief, encoding="utf-8")
            settings, env_error = await prepare_run_environments(run_id, orch, monitor)
            if env_error is not None:
                raise env_error
            control = RunControl(ledger=monitor)
            launch.hold(control)
            control.register_run_task(asyncio.current_task())
            seats = RunSeats()
            async with contextlib.AsyncExitStack() as setup:
                await wire_seats(seats, run_id=run_id, orch=orch, keys=launch.keys, monitor=monitor,
                                 run_control=control, sandbox_settings=settings, closing=setup,
                                 human_handler=_scripted_human, seat_edits=seat_edits())
                setup.pop_all()
            holder, peer = seats.workers[0], seats.workers[1]
            try:
                try:
                    record["holder_report"] = _jsonable(await holder.run_brief(brief, sender="human"))
                finally:
                    _dump(holder, folder)
                try:
                    record["peer_report"] = _jsonable(await peer.run_brief(PEER_BRIEF, sender="human"))
                finally:
                    _dump(peer, folder)
                    record["peer_first_message"] = _first_message(peer)
                record["holder_source"] = holder.source
            finally:
                control.register_run_task(None)
                await end_run(control, sandboxes=seats.sandboxes, mcp_client=seats.mcp_client, launch=launch,
                              human_handler=_scripted_human, monitor=monitor, spawner=seats.spawner)
        finally:
            install_drift_alert(None)
            await launch.end()

    raised = None
    try:
        asyncio.run(asyncio.wait_for(body(), timeout=CELL_TIMEOUT_S))
    except Exception as exc:  # noqa: BLE001 — recorded, the artifacts kept, then judged below
        raised = exc
        record["raised"] = f"{type(exc).__name__}: {exc}"

    # Preserve before asserting: the ledger, the landed branch, the receipts' commits.
    if ledger.exists():
        shutil.copyfile(ledger, folder / "ledger.jsonl")
    with contextlib.suppress(Exception):
        subprocess.run(["git", "-C", str(clone), "bundle", "create", str(folder / "toolkit.bundle"), "--all"],
                       check=True, capture_output=True)
    rows = _rows(ledger) if ledger.exists() else []
    opens = [r for r in rows if r.get("event") == LINK_OPEN]
    lands = [r for r in rows if r.get("event") == LAND_EVENT]
    refunds = [r for r in rows if r.get("event") == LINK_REFUND]
    rebased = [r for r in rows if r.get("event") == "pipeline.land.rebased"]
    notices = [r for r in rows if r.get("event") == CHAIN_NOTICE]
    commits = ReceiptStore.for_run(run_dir(run_id)).receipts(kind="commit") if rows else []
    record.update({
        "opens": [r.get("data") for r in opens], "lands": [r.get("data") for r in lands],
        "refunds": len(refunds), "rebased": [r.get("data") for r in rebased],
        "notices": [r.get("data") for r in notices],
        "commits": [{"handle": c.handle, "source": c.source} for c in commits],
        "cost_usd": next((e.cost_usd_total for e in reversed(monitor.events) if e.cost_usd_total is not None), None),
    })
    (folder / "record.json").write_text(json.dumps(record, indent=1, default=str), encoding="utf-8")
    print(f"[lv6] artifacts: {folder}; cost ${record['cost_usd']}")

    assert raised is None, record["raised"]
    seq = lambda r: r.get("sequence", 0)  # noqa: E731 — the ledger's own order
    # Two groups, one credit each, none given back.
    assert len(opens) == 2 and not refunds, record["opens"]
    left = [r["data"]["credits_left"] for r in opens]
    assert left[0] - left[1] == 1, left
    assert {r["data"]["toolkit"] for r in opens} == {"research_toolkit"}
    assert len({r["data"]["group"] for r in opens}) == 2
    # They overlapped: both open before either landed.
    assert len(lands) == 2, record["lands"]
    assert max(map(seq, opens)) < min(map(seq, lands))
    # Landed through the queue, one on top of the other, the second's change carried onto the first's
    # commit (by the queue's rebase, or by its coder's worktree refresh at its next turn, row K7).
    first, second = sorted(lands, key=seq)
    assert second["data"]["base"] == first["data"]["sha"], (first["data"], second["data"])
    assert carried_onto_first(rows), "the second landing's change was not carried onto the first's commit"
    # Two commit receipts under the holder's source.
    assert len(commits) == 2 and {c.source for c in commits} == {record["holder_source"]}, record["commits"]
    # The ruled notice, both tools landed, read by the peer's next fresh turn.
    names = {links()[n]["proposed_tool_name"] for n in LINKS}
    assert len(notices) == 1 and set(notices[0]["data"]["succeeded"]) == names, record["notices"]
    assert notices[0]["data"]["text"] in record["peer_first_message"]


def _jsonable(value: Any) -> Any:
    dump = getattr(value, "model_dump", None)
    return dump(mode="json") if callable(dump) else (value if value is None else str(value))

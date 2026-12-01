"""Live blue cell LV6 (Phase 3 step 6): one holder, one chain of two independent links, two coding
pipeline groups in parallel on one toolkit, landing through the merge queue.

    pytest tests/test_live_blue_pipeline_holder.py --live -s
    AUTO_RESEARCH_LV6_TOOLKIT_BRANCH=<branch> AUTO_RESEARCH_LV6_TOOLKIT_COMMIT=<sha> pytest ... --live -s

**What production behaviour it shows** (CLAUDE.md §9.7 "Kind B" and "Grants"; user ruling: "one
holder opens one chain of two independent links, so two kind B groups run in parallel on one toolkit
and land through the merge queue"). The team runs on production's run path (``tests/live_team.py``:
the launch, ``RunLaunch``, with the contract and the store bound, started and reconciled; the
environments prepared; the run's control; every seat wired by ``graph.runtime.wire_seats`` on the cell's
topology; the run's own teardown): the configured reviewer and coordinating analyst (its coding grant
lifted) and two working analysts under the coordinator, ``analyst_worker_0`` granted
``author_tools: [research_toolkit]`` and its peer ``analyst_worker_1`` (step 6a row LV2). The holder's
turn is its parent's brief (``live_team.child_turn``: the coordinator's ``rebrief``, the coordinator held
in its turn, never called). Its brief asks for one chain carrying the two links of :data:`LINKS` as
written: both taken from the Faraday run (ledger 32814459…, ``tests/fixtures/lv6/provenance.md``),
adapted to today's toolkit and brief schema. The configured coder and co-lead author, CI and review
them; both land through the merge queue. Then one brief turn of the peer reads the ruled notice.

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
fresh turn carries in its first message, its start line marking it told. The holder's ``turn_end`` accepted.

**The reviewer variant** (user ruling 2026-11-30: the reviewer and an analyst worker as holding units in the
live coverage): the same launch with the reviewer seat (the root) granted ``author_tools: [research_toolkit]``
(the coordinator's ``[]``), the peer under the coordinator, and one root turn through the run's router
(``live_team.Team.router``, no human attending, so its filed report ends the route) opening ONE chain of the one link
:data:`REVIEWER_LINK` (the parallel landing is the worker cell's); it asserts one ``pipeline.link.open`` by
the reviewer taking one credit from the toolkit's pool, one landing, one ``commit`` receipt under the
reviewer's source, and the notice read by the peer worker's next fresh turn. Run it alone with
``-k reviewer``; estimated ≈ $7 (the worker cell's ledger, 2026-11-30: its holder's tokens at the
reviewer member's prices for one link, plus one link's coder and co-lead).

Artifacts under ``logs/dev/lv6/<stamp>-<label>/`` (``worker`` or ``reviewer``): ``ledger.jsonl``, ``toolkit.bundle`` (the landed branch),
``record.json`` (assertion inputs, cost), ``brief.txt`` (the holder's brief verbatim),
``<seat>_verbatim.txt`` (each driven seat's conversation).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from dotenv import load_dotenv

from tests.live_team import BRANCH_ENV, COMMIT_ENV, fresh_clone

load_dotenv()

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "lv6"
LOG_ROOT = Path(__file__).resolve().parents[1] / "logs" / "dev" / "lv6"
LINKS = ("analysis_link", "sympy_link")
HOLDER, PEER = "analyst_worker_0", "analyst_worker_1"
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


# ── the team ────────────────────────────────────────────────────────────────────────────────


def _granted(grant: Any) -> dict[str, Any]:
    """``grant`` (a definition's) with the coding pipeline on the toolkit."""
    return {**grant.model_dump(mode="json"), "author_tools": ["research_toolkit"]}


def worker_topology(run: Any) -> Any:
    """The configured reviewer and coordinator (its coding grant lifted), and two working analysts under
    the coordinator: the holder (:data:`HOLDER`, granted the toolkit's coding pipeline) and its peer
    (:data:`PEER`) on the same toolkit."""
    from auto_research.units.definitions import definition_of
    from tests import live_team

    return live_team.coordinator_team(
        run, name="holder_cell",
        coordinator=live_team.no_authoring(live_team.configured_seat(run, live_team.COORDINATOR)),
        workers=(live_team.analyst_seat(HOLDER, live_team.COORDINATOR, grant=_granted(definition_of("analyst").grant)),
                 live_team.analyst_seat(PEER, live_team.COORDINATOR)))


REVIEWER_LINK = "sympy_link"  # the smaller link: no event list read, one tool


def reviewer_topology(run: Any) -> Any:
    """The configured reviewer granted the toolkit's coding pipeline, the coordinator (its grant lifted),
    and the peer working analyst (:data:`PEER`) under it."""
    from auto_research.schemas.topology import Topology
    from auto_research.units.definitions import definition_of
    from tests import live_team

    reviewer = live_team.configured_seat(run, "reviewer")
    reviewer = reviewer.model_copy(update={"edits": {**reviewer.edits,
                                                     "grant": _granted(definition_of("reviewer").grant)}})
    return Topology(name="reviewer_holder_cell", seats=(
        reviewer, live_team.no_authoring(live_team.configured_seat(run, live_team.COORDINATOR)),
        live_team.analyst_seat(PEER, live_team.COORDINATOR)))


def reviewer_brief(resolved: dict[str, dict[str, Any]]) -> str:
    """The reviewer holder's brief: one chain of the one link :data:`REVIEWER_LINK`, as written."""
    link = json.dumps(resolved[REVIEWER_LINK], indent=1, ensure_ascii=False)
    return (
        "The toolkit lacks one capability the analysis needs. Open ONE chain with author_chain carrying "
        "exactly the link below, as written, as the one entry of links. Steer the coding session with "
        "message to its coder, finish it with submit_for_review naming that coder, and once it has ended, "
        "write your report stating whether the tool landed, citing its commit receipt, then call "
        "turn_end.\n\nThe link:\n" + link
    )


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
    brief = reviewer_brief({n: {**l, "validation_data": []} for n, l in links().items()})
    assert not FORBIDDEN.findall(brief) and links()[REVIEWER_LINK]["proposed_tool_name"] in brief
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
    assert carried_onto_first([_RECORDED[0], {**refreshed, "data": {**refreshed["data"], "conflicts": ["a.py"]}},
                               _RECORDED[2]])  # a conflicted refresh its coder resolved (main, 2026-11-30)
    assert not carried_onto_first([_RECORDED[0], {**rebased, "data": {**refreshed["data"], "to": "7dac8d35"}},
                                   _RECORDED[2]])  # rebased onto another commit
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
    a ``pipeline.land.rebased`` of its group onto that commit (the queue rebased it at landing), or a
    ``coder.refreshed`` of its group whose ``to`` is the first landing's ``sha`` (its coder's worktree
    refreshed onto the new tip at its next turn, row K7, user ruling 2026-11-29), either before the
    second landing. Conflicts are allowed on both (main's ruling 2026-11-30: a conflicted refresh the
    coder resolves is the ruled path; the second landing's ``base`` being the first's ``sha`` carries
    the proof)."""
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
        if (row.get("event") in ("pipeline.land.rebased", "coder.refreshed")
                and data.get("to") == first["data"]["sha"]):
            return True
    return False


async def holder_child_turn(team: Any, brief: str) -> Any:
    """The worker holder's turn: its parent's (the coordinator's) brief, through ``rebrief``."""
    from tests import live_team

    return await live_team.child_turn(team, live_team.COORDINATOR, HOLDER, brief, timeout=CELL_TIMEOUT_S)


async def reviewer_root_turn(team: Any, brief: str) -> Any:
    """The reviewer holder's turn: the root's turn through the run's router, on a request whose question
    is the brief; no human attends, so its filed report is published and ends the route."""
    from auto_research.schemas import ResearchRequest

    return (await team.router(ResearchRequest(question=brief)).run()).verdict


def run_cell(monkeypatch, *, label: str, topology_of: Any, holder: str, drive_holder: Any,
             brief_of: Any) -> tuple[dict[str, Any], list[dict[str, Any]], list[Any], BaseException | None]:
    """One run on production's run path (``tests/live_team.py``: the launch, the environments, the run's
    control, the seats of ``topology_of(run)`` wired by ``wire_seats``, the run's own teardown), on a fresh
    clone of the configured toolkit and the real store (``live_team.toolkit_run``); then one turn of the
    holder seat ``holder`` (``drive_holder(team, brief)``) on ``brief_of(resolved links)``, then one brief
    turn of the peer worker (:data:`PEER`) on :data:`PEER_BRIEF` from its parent. The artifacts are kept
    under ``logs/dev/lv6/<stamp>-<label>/`` before anything is judged. Returns (record, ledger rows,
    commit receipts, what the run raised)."""
    from auto_research.monitor import RunMonitor
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.merge_queue import LAND_EVENT
    from auto_research.sandbox.workspace import run_dir
    from auto_research.units.pipeline import CHAIN_NOTICE, LINK_OPEN, LINK_REFUND
    from tests import live_team

    folder = LOG_ROOT / f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{label}"
    folder.mkdir(parents=True, exist_ok=True)
    run, toolkit = live_team.toolkit_run(monkeypatch, "pipeline_holder", folder=folder)
    clone, head = toolkit.root, toolkit.base
    assert clone_leaks(clone) == [], clone_leaks(clone)
    run_id, ledger = run.run_id, run.ledger
    monitor = RunMonitor(chatter=10, jsonl_path=ledger, run_id=run_id)
    record: dict[str, Any] = {"run_id": run_id, "toolkit_head": head, "branch": os.getenv(BRANCH_ENV) or "configured"}

    async def step(team: Any) -> None:
        brief = brief_of(await resolved_links())
        (folder / "brief.txt").write_text(brief, encoding="utf-8")
        # The brief as sent, its store records resolved, names no source or condition (no-leak rule).
        assert not FORBIDDEN.findall(brief), FORBIDDEN.findall(brief)
        unit, peer = team.unit(holder), team.unit(PEER)
        record["holder"], record["holder_source"] = unit.agent_key, unit.source
        try:
            record["holder_report"] = _jsonable(await drive_holder(team, brief))
        finally:
            _dump(unit, folder)
        try:
            record["peer_report"] = _jsonable(await live_team.child_turn(team, live_team.COORDINATOR, PEER,
                                                                         PEER_BRIEF))
        finally:
            _dump(peer, folder)
            record["peer_first_message"] = _first_message(peer)

    raised = None
    try:
        live_team.drive(run, monitor, topology_of(run), step, timeout=CELL_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 — recorded, the artifacts kept, then judged below
        raised = exc
        record["raised"] = f"{type(exc).__name__}: {exc}"

    # Preserve before asserting: the ledger, the landed branch, the receipts' commits.
    with contextlib.suppress(Exception):
        subprocess.run(["git", "-C", str(clone), "bundle", "create", str(folder / "toolkit.bundle"), "--all"],
                       check=True, capture_output=True)
    rows = _rows(ledger) if ledger.exists() else []
    commits = ReceiptStore.for_run(run_dir(run_id)).receipts(kind="commit") if rows else []
    of = lambda event: [r.get("data") for r in rows if r.get("event") == event]  # noqa: E731
    record.update({
        "opens": of(LINK_OPEN), "lands": of(LAND_EVENT), "refunds": len(of(LINK_REFUND)),
        "rebased": of("pipeline.land.rebased"), "refreshed": of("coder.refreshed"), "notices": of(CHAIN_NOTICE),
        "commits": [{"handle": c.handle, "source": c.source} for c in commits],
        "cost_usd": next((e.cost_usd_total for e in reversed(monitor.events) if e.cost_usd_total is not None), None),
    })
    (folder / "record.json").write_text(json.dumps(record, indent=1, default=str), encoding="utf-8")
    print(f"[lv6] artifacts: {folder}; cost ${record['cost_usd']}")
    return record, rows, commits, raised


def notice_read_by_the_peer(rows: list[dict[str, Any]], record: dict[str, Any], names: set[str]) -> None:
    """The holder's one chain notice names ``names`` as landed; the peer's next fresh turn carries its text
    in its first message and its start line marks it told (the ledger's mark and the delivered text
    agree, LV6 2026-11-30)."""
    from auto_research.units.pipeline import CHAIN_NOTICE

    notices = [r for r in rows if r.get("event") == CHAIN_NOTICE]
    assert len(notices) == 1 and set(notices[0]["data"]["succeeded"]) == names, record["notices"]
    assert notices[0]["data"]["holder"] == record["holder"]
    assert notices[0]["data"]["text"] in record["peer_first_message"]
    (start,) = [r["data"] for r in rows if r.get("event") == "unit.turn.start" and r.get("actor") == PEER
                and r["data"].get("action") == "brief"]
    assert start.get("notices_through") == notices[0]["sequence"], start


@pytest.mark.live
def test_one_holder_lands_two_parallel_links_through_the_merge_queue(monkeypatch):
    from auto_research.sandbox.merge_queue import LAND_EVENT
    from auto_research.units.pipeline import LINK_OPEN

    record, rows, commits, raised = run_cell(monkeypatch, label="worker", topology_of=worker_topology,
                                             holder=HOLDER, drive_holder=holder_child_turn, brief_of=holder_brief)
    assert raised is None, record["raised"]
    seq = lambda r: r.get("sequence", 0)  # noqa: E731 — the ledger's own order
    opens = [r for r in rows if r.get("event") == LINK_OPEN]
    lands = [r for r in rows if r.get("event") == LAND_EVENT]
    # Two groups, one credit each, none given back.
    assert len(opens) == 2 and not record["refunds"], record["opens"]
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
    notice_read_by_the_peer(rows, record, {links()[n]["proposed_tool_name"] for n in LINKS})


@pytest.mark.live
def test_the_reviewer_holding_the_grant_lands_one_link_and_a_worker_reads_the_notice(monkeypatch):
    """User ruling 2026-11-30: the reviewer as a holding unit. Its seat is granted ``author_tools:
    [research_toolkit]`` at launch (the lead's ``[]``); one fresh reviewer turn through ``Unit.run_brief``
    opens one chain of one link (:data:`REVIEWER_LINK`); the configured coder and co-lead author, CI and
    review it; it lands through the merge queue with its commit receipt under the reviewer's source; the
    peer worker's next fresh turn reads the ruled notice."""
    from auto_research.config_paths import load_orchestration_config
    from auto_research.units.pipeline import LINK_OPEN

    record, rows, commits, raised = run_cell(monkeypatch, label="reviewer", topology_of=reviewer_topology,
                                             holder="reviewer", drive_holder=reviewer_root_turn,
                                             brief_of=reviewer_brief)
    assert raised is None, record["raised"]
    opens = [r for r in rows if r.get("event") == LINK_OPEN]
    # One group, opened by the reviewer, one credit taken from the toolkit's pool, none given back.
    assert len(opens) == 1 and not record["refunds"], record["opens"]
    assert opens[0]["actor"] == record["holder"] == "reviewer"
    assert opens[0]["data"]["toolkit"] == "research_toolkit"
    assert opens[0]["data"]["credits_left"] == int(load_orchestration_config()["tool_author_cap"]) - 1
    # Landed through the queue: one landing, one commit receipt under the reviewer's source.
    assert len(record["lands"]) == 1, record["lands"]
    assert len(commits) == 1 and commits[0].source == record["holder_source"], record["commits"]
    notice_read_by_the_peer(rows, record, {links()[REVIEWER_LINK]["proposed_tool_name"]})


def _jsonable(value: Any) -> Any:
    dump = getattr(value, "model_dump", None)
    return dump(mode="json") if callable(dump) else (value if value is None else str(value))

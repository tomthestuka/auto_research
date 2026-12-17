"""Child units, kind A (Phase 3 step 5, row S1; CLAUDE.md §9.7; user rulings 2026-11-22/23).

Quick: the spawn registry's own pieces through its entry points (``units.spawn``: a call id as a path
segment, an instance's receipt source, the children table; the inbox kind a child's report arrives as).

Slow: production's ``run_research`` on the fixture toolkit, the provider network scripted (the
oracle's ``ScriptedProvider`` beneath real model handles; a child's model is resolved from the run's
``models.yaml`` as production resolves it), the literature, web and download networks faked, the
preflight's paid checks left out: the reviewer spawns an analyst worker on a brief, the child runs a
toolkit tool in its jailed REPL and files a report citing its result, the report reaches the
reviewer's inbox, and the reviewer cites the child's receipt in the report it files; a spawn beyond
the run's scope is refused; ``/stop`` through the production command reaches a working child.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
import yaml

from tests.fixtures.store_records import RECORD as STORE_RECORD
from tests.doubles import CommandsConnector as _Connector
from tests.doubles import NeverBriefedUnit as _NeverRouted


# ── quick: the registry's pieces ──────────────────────────────────────────────────────────────


def test_a_call_id_is_one_path_segment_and_the_same_call_names_the_same_child():
    from auto_research.units.spawn import call_segment

    assert call_segment("toolu_01AbC") == "toolu_01AbC"
    odd = call_segment("call:1/2|x")
    assert "/" not in odd and ":" not in odd and odd == call_segment("call:1/2|x")
    assert call_segment("call:1/2|x") != call_segment("call:1/2|y")  # the id's hash keeps them apart
    assert len(call_segment("x" * 300)) <= 128


def test_a_childs_report_wakes_its_parent_and_names_what_it_cites():
    from auto_research.run_control import WAKING_KINDS, RunControl

    control = RunControl()
    control.add_steer("reviewer", "filed", sender="band_worker", kind="report", handles=("band_worker:r1",),
                      msg_id="report/band_worker/brief/1")
    entry = control.peek_inbox("reviewer")[0]
    assert "report" in WAKING_KINDS and entry.msg_id == "report/band_worker/brief/1"
    text = entry.render()
    assert text.startswith("[Report from band_worker]") and "citable scope" in text and "band_worker:r1" in text


def test_a_childs_name_is_made_an_identifier_by_the_stated_rule():
    """Row 6a N: lowercased, each run of other characters one underscore, trimmed; a name that does not
    start with a letter, or runs past the limit, is refused with the rule."""
    from auto_research.units import SpawnRefused
    from auto_research.units.spawn import NAME_MAX, spawn_name

    assert spawn_name("  Band Ratio-Worker 2 ") == "band_ratio_worker_2"
    assert spawn_name("fit__XSPEC::nH") == "fit_xspec_nh"
    for bad in ("", "  ", "2nd_worker", "___", "a" * (NAME_MAX + 1)):
        with pytest.raises(SpawnRefused, match="name: give the child a name of letters, digits and underscores"):
            spawn_name(bad)


def test_a_name_the_run_holds_is_refused_naming_its_holder():
    """Row 6a N: a name is one in the run: an instance (a starting unit, another parent's child) or an
    address the run reserves; the rules refuse a name another instance holds, naming it."""
    from auto_research.units import Run, RunScope, SpawnRefused
    from auto_research.units.definitions import definition_of
    from auto_research.units.spawn import Spawner

    spawner = Spawner(Run(max_agents=20, max_depth=5, scope=RunScope(
        read=frozenset({"run", "runs", "papers", "toolkits", "software"}), write=frozenset({"own"}), network=True,
        environments=frozenset())), context=None)
    reviewer = definition_of("reviewer")
    spawner.run.start(reviewer, instance="reviewer")
    spawner.run.spawn("reviewer", reviewer, call="c1", name="second_opinion")
    assert spawner.name_holder("second_opinion") == "it is reviewer's child second_opinion (reviewer)"
    assert spawner.name_holder("reviewer") == "it is the starting unit reviewer (reviewer)"
    assert spawner.name_holder("human") == "the run reserves it" and spawner.name_holder("fresh") is None
    with pytest.raises(SpawnRefused, match="name: second_opinion is taken: it is reviewer's child"):
        spawner.run.spawn("reviewer", reviewer, call="c2", name="second_opinion")
    # The same call repeating its own spawn is that spawn, not a second child.
    assert spawner.run.spawn("reviewer", reviewer, call="c1", name="second_opinion").instance == "second_opinion"


def test_an_interrupted_spawn_is_answered_with_what_was_done():
    """Ruling Q8 (2026-11-23): the spawn's own answer, read from the ledger: the child its call
    opened, or none."""
    import auto_research.guard.channel  # noqa: F401 — registers spawn's answer at import
    from auto_research.guard.server import OpenCall, interrupted_outcome

    call = OpenCall(instance="reviewer", turn="reviewer#1", action="review", tool="spawn", call_id="c1_0",
                    arguments={"definition": "analyst", "name": "band_worker", "brief": "b"}, started=True,
                    sequence=9, iteration=1, stopped_at="2026-11-23 10:00:00 UTC")
    opened = [{"event": "unit.spawn", "actor": "band_worker", "sequence": 10,
               "data": {"instance": "band_worker", "definition": "analyst", "parent": "reviewer",
                        "call": "c1_0"}}]
    assert interrupted_outcome(call, opened).text == (
        "spawn was interrupted when the run stopped at 2026-11-23 10:00:00 UTC; child band_worker is "
        "up and working on your brief.")
    none = ("spawn was interrupted when the run stopped at 2026-11-23 10:00:00 UTC; no child was created. "
            "Call spawn again if you still need it.")
    other = [{**opened[0], "data": {**opened[0]["data"], "parent": "analyst_lead"}}]
    earlier = [{**opened[0], "sequence": 3}]  # the same call id of an earlier turn opened another child
    assert interrupted_outcome(call, other).text == none and interrupted_outcome(call, earlier).text == none


# ── slow: production's run_research ───────────────────────────────────────────────────────────



def _research_run(tmp_path: Path, monkeypatch, *, config: dict | None = None):
    """The fixture toolkit and a configuration as the oracle's runs read them, a ``models.yaml`` whose
    roles a child is built on (``analyst_worker``, ``librarian_io``, ``analyst_lead``, ``reviewer``) are
    members of a vendor of their own, the children's network, and the networks outside the code under
    test faked (the literature sources, the web, the PDF download). Returns ``(the starting reviewer's
    provider network, the children's, the run's product path, run_id)``."""
    from auto_research.agents import roles
    from auto_research.config_paths import CONFIG_DIR_ENV
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.models import keys, registry
    from auto_research.sandbox.workspace import run_dir
    from auto_research.sources import WebSource, downloads
    from tests.fixtures import toolkit as fixture
    from tests.invariants import drivers

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    for name, value in drivers._STAND_IN_KEYS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(keys, "_POOLS", {})
    prefix = Path(sys.prefix)
    toolkit_root = fixture.build_toolkit(tmp_path / "toolkit", env_base=prefix.name)
    # The worker's data tool is handed the stored object its product came from, and every unit's view
    # of the store's records is the stand-in (the run binds no store; tests.fixtures.store_records), so
    # a child's value is evidence whose chain reaches the store (the lineage job, value boxes row 6).
    drivers._read_a_record(toolkit_root)
    from tests.fixtures.store_records import stand_in_every_unit
    from tests.doubles import StoreRecordsStandIn

    stand_in_every_unit(monkeypatch.setattr, StoreRecordsStandIn(held=(drivers.STORE_RECORD, drivers.VALIDATION_RECORD)))
    config_dir = fixture.write_config(tmp_path / "config", toolkit_root, analysis_prefix=prefix,
                                      **{**drivers._DEFAULT_CONFIG, **(config or {})})
    roles_yaml = {role: {"members": [{"name": "anthropic_stand_in", "provider": "anthropic", "model": "fake"}]}
                  for role in sorted(registry.REQUIRED_ROLES)}
    for role in ("analyst", "librarian_io", "reviewer"):
        roles_yaml[role] = {"members": [{"name": "openai_stand_in", "provider": "openai", "model": "fake"}]}
    # The coordinating seat holds the coding pipeline, checked by vendor at launch (row K6: coder
    # anthropic, co-lead a third vendor, never called here).
    roles_yaml["analyst_colead"] = {"members": [{"name": "google_stand_in", "provider": "google", "model": "fake"}]}
    # The overseer's role, a member of its own on the co-lead's vendor (every run holds it, row ON): each
    # review approved (:func:`_overseer_network`) unless a test scripts the vendor (tests/test_overseer.py);
    # a co-lead call reaches no script there.
    roles_yaml["overseer"] = {"members": [{"name": OVERSEER_MEMBER, "provider": "google", "model": "fake"}]}
    (config_dir / "models.yaml").write_text(yaml.safe_dump({"roles": roles_yaml}, sort_keys=False),
                                            encoding="utf-8")
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config_dir))
    drivers._clear_config_caches()
    monkeypatch.setattr(downloads, "download_pdf", drivers._download)
    monkeypatch.setattr(WebSource, "search", drivers._web_search)
    monkeypatch.setattr(WebSource, "fetch", drivers._web_fetch)
    monkeypatch.setattr(roles, "_default_sources", drivers._sources)  # a librarian child's search network
    reviewer_net, child_net = drivers.ScriptedProvider(), drivers.ScriptedProvider()
    vendors = {"openai": child_net, "google": _overseer_network()}
    monkeypatch.setattr(registry, "provider_for", lambda vendor: vendors.get(vendor) or drivers._Unscripted(vendor))

    async def database_only(*, human_handler=None, monitor=None):
        from auto_research.storage import check_database_health

        check_database_health()  # the one preflight step a seat sees; the rest is the launch checklist

    monkeypatch.setattr("auto_research.graph.runtime.run_preflight", database_only)
    run_id = "spawn-run"
    product = run_dir(run_id) / "inputs" / "product.csv"
    product.parent.mkdir(parents=True, exist_ok=True)
    product.write_text(drivers._PRODUCT_CSV, encoding="utf-8")
    return reviewer_net, child_net, product, run_id


async def _launch(reviewer_net, run_id, tmp_path, *, human=None, workers: int = 0, **options):
    """``run_research`` on the default topology's three seats (step 6a row S): the reviewer, the root,
    on ``reviewer_net``; the librarian never briefed; the coordinator on a model never called; and
    ``workers`` working analyst seats under the coordinator (``tests.seats.worker_topology``), briefed by
    nobody. Each seat names its template's model, so a unit stood in keeps its own
    (``tests.seats.stand_in``). ``monitor_jsonl`` and ``report_formats`` may be given (the UI server's tests:
    the ledger where production keeps it, the report published as HTML)."""
    from auto_research import run_research
    from auto_research.agents.roles import ReviewerAgent
    from auto_research.models.types import ModelHandle, RoleModelConfig
    from auto_research.schemas import ResearchRequest
    from tests.invariants.drivers import QUESTION
    from tests.seats import no_call_lead, stand_in, worker_topology

    reviewer = ReviewerAgent(model=ModelHandle(
        role="reviewer", provider=reviewer_net,
        config=RoleModelConfig(name="fake", provider="anthropic", model="fake")))
    with pytest.MonkeyPatch.context() as patch:
        stand_in(patch, reviewer=reviewer, librarian_io=_NeverRouted(), analyst_lead=no_call_lead())
        result = await run_research(
            None if options.get("resume") else ResearchRequest(question=QUESTION),
            topology=None if options.get("resume") else (options.pop("topology", None)
                                                         or worker_topology(workers, keep_models=True)),
            retrieval=None,
            chatter=10, run_id=run_id, monitor_jsonl=options.pop("monitor_jsonl", tmp_path / "monitor.jsonl"),
            report_formats=options.pop("report_formats", []), human_handler=human, **options,
        )
    # The overseer's script failing turns a spawn into its honest failure answer, which a test could read
    # as the behaviour it pins: every overseer script error fails the run's test (review ON, finding 1).
    assert not (errors := overseer_errors()), f"the overseer's script failed: {errors[0]}"
    return result


#: The overseer's stand-in member in the spawn tests' ``models.yaml`` (row ON).
OVERSEER_MEMBER = "overseer_stand_in"


def _overseer_network(net=None):
    """The overseer's vendor in the spawn tests' runs: its member answered by ``net`` (default: each review
    approved, ``drivers.approving_overseer``), any other member of the vendor by no script."""
    from tests.invariants import drivers

    return drivers._Network({OVERSEER_MEMBER: net or drivers.approving_overseer()})


def overseer_errors() -> list:
    """The script errors of the overseer's network the run's vendor map serves (its ``google`` vendor)."""
    from auto_research.models import registry

    served = registry.provider_for("google")
    nets = list(served.by_member.values()) if hasattr(served, "by_member") else [served]
    return [error for net in nets for error in getattr(net, "errors", ())]


def _ledger(tmp_path) -> list[dict]:
    return [json.loads(line) for line in (tmp_path / "monitor.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]


def _human_report(claim: str) -> str:
    from tests.invariants.drivers import report_content

    return report_content("reviewer", claim=claim)


@pytest.mark.slow
def test_a_parent_spawns_a_child_and_cites_the_receipts_its_report_cites(tmp_path, monkeypatch):
    from auto_research.guard.server import interrupted_outcome, open_calls
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir
    from tests.fixtures.toolkit import TOOLKIT_NAME
    from tests.invariants.drivers import handles_in, handles_shown, report_content, tool_named

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    # A receipt of an earlier life of this run under a source: a resumed run never mints under it again,
    # so no child takes that name (row 6a N), nor the reviewer's own source.
    ReceiptStore.for_run(run_dir(run_id)).mint(source="old_worker", kind="result", produced_by="read_file",
                                               data="earlier", env_default=False)
    child = source = "band_worker"
    # A ⟦ ⟧ the parent wrote reaches the child as a bracket (value boxes row 5, review F2).
    brief = f"Run the band position-angle summary on {product} and report the band ratio it returns."
    shown: list[str] = []
    refusals: list[str] = []
    reviewer_net.load([
        # A brief is judged at the call (class ``brief``): a written ⟦ ⟧ and a handle of no receipt are refused.
        ("spawn", {"definition": "analyst", "name": "band_worker", "brief": brief + " ⟦x⟧"}),
        ("spawn", {"definition": "analyst", "name": "band_worker", "brief": brief + " See {{nobody:r9}}."}),
        ("spawn", {"definition": "analyst", "name": "Old Worker", "brief": brief}),
        ("spawn", {"definition": "analyst", "name": "rev", "brief": brief}),
        lambda sent: refusals.append(sent.results_text()) or (
            "spawn", {"definition": "analyst", "name": "band_worker", "brief": brief}),
        ("wait_for_reply", {"timeout_s": 120}),
        lambda sent: ("write_report", {"content": report_content(
            "reviewer", claim=f"The band ratio is {{{{{handles_in(sent.user_text(), source, 'r')[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([
        lambda sent: shown.append(sent.user_text()) or (tool_named(sent, "band_pa_summary"), {"csv_path": str(product), "src": dict(STORE_RECORD)}),
        lambda sent: ("write_report", {"content": report_content(
            "worker", claim=f"The band ratio is {{{{{handles_shown(sent, source, 'r')[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])

    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))

    assert not reviewer_net.errors and not child_net.errors
    assert not reviewer_net.script and not child_net.script, "every scripted call was made"
    # A taken name is refused naming its holder (row 6a N): a source of the run's receipts, a unit's source.
    assert "spawn was refused: name: old_worker is taken: it is a receipt source of this run" in refusals[0]
    assert "spawn was refused: name: rev is taken: it is reviewer's receipt source" in refusals[0]
    marks, handle = refusals[0].split("spawn was not run: fix the brief and call spawn again.")[1:3]
    assert "brief · parse:" in marks and "⟦ is drawn by the runtime" in marks
    assert "brief · resolve:" in handle and "nobody:r9" in handle.split("spawn was refused", 1)[0]
    assert "⟦" not in shown[0], "the child took only the brief that passed"
    rows = _ledger(tmp_path)
    spawned = [r for r in rows if r["event"] == "unit.spawn" and r["actor"] == child]
    assert spawned and spawned[0]["data"] == {"instance": child, "definition": "analyst",
                                              "parent": "reviewer", "call": "c5_0",
                                              "model": "analyst/openai_stand_in", "runtime": "auto_research"}
    assert [r["data"]["rule"] for r in rows if r["event"] == "spawn.refused"] == ["brief", "brief", "name", "name"]
    task = next(r for r in rows if r["event"] == "spawn.task")
    receipt = task["data"]["task_receipt"]
    assert (task["data"]["key"], task["data"]["n"]) == ("brief/1", 1) and receipt.startswith("input:")
    report = next(r for r in rows if r["event"] == "spawn.report")
    cited = report["data"]["handles"]
    assert report["data"]["filed"] and report["data"]["msg_id"] == f"report/{child}/brief/1"
    assert cited and all(h.startswith(f"{source}:r") for h in cited)
    # The report is stamped with the brief it answers (user ruling 10): its receipt and version, on the
    # child's filed record, on the delivery and in what the parent reads.
    store = ReceiptStore.for_run(run_dir(run_id))
    answers = {"receipt": receipt, "sha256": store.get(receipt).sha256}
    assert report["data"]["answers"] == answers
    (filed,) = [r["data"] for r in rows if r["event"] == "unit.turn.result" and r["actor"] == child]
    assert filed["key"] == "brief/1" and filed["answers"] == answers
    put = next(r["data"] for r in rows if r["event"] == "inbox.put" and r["data"]["msg_id"] == report["data"]["msg_id"])
    assert f"on your brief (brief/1; receipt {receipt}, version {answers['sha256'][:12]})" in put["text"]
    # The child minted under its own source, from the declared toolkit's tool: evidence its parent may
    # cite (read after the run released its contract: the receipt names the toolkit).
    assert all(store.get(h).toolkit == TOOLKIT_NAME and store.get(h).source == source for h in cited)
    # The reviewer's filed report cites the child's receipt, and the run published it.
    verdict = result.verdict
    assert verdict.title and cited[0] in " ".join(verdict.key_findings)
    seat = next(r for r in rows if r["event"] == "unit.seat" and r["actor"] == child)
    assert seat["data"]["how"] == "spawned" and seat["data"]["path"].endswith(f"seats/{child}.yaml")
    # The child holds the grant its parent set: none was given: it spawns and authors nothing (CLAUDE.md §9.7 Grants).
    assert yaml.safe_load(Path(seat["data"]["path"]).read_text())["grant"] == {
        "spawn": [], "author_tools": [], "max_agents": None, "max_depth": None}
    ends = [r for r in rows if r["event"] == "unit.end" and r["actor"] == child]
    assert len(ends) == 1 and ends[0]["data"]["reason"] == "the run ended"
    # Ruling Q8: the ledger cut while the spawn ran, before and after the child opened.
    call_line = [i for i, r in enumerate(rows) if r["event"].endswith(".tool_call")
                 and r["data"].get("tool") == "spawn"][-1]
    opened = next(i for i, r in enumerate(rows) if r["event"] == "unit.spawn" and r["actor"] == child)
    for cut, says in ((call_line, "no child was created"), (opened, f"child {child} is up")):
        ((_, (call,)),) = [(k, v) for k, v in open_calls(rows[: cut + 1]).items() if k[0] == "reviewer"]
        assert call.tool == "spawn" and says in interrupted_outcome(call, rows[: cut + 1]).text


@pytest.mark.slow
def test_a_librarian_a_lead_and_a_reviewer_child_each_file_to_the_parents_inbox(tmp_path, monkeypatch):
    from tests.invariants.drivers import CLAIM, QUESTION, handles_shown, report_content

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    shown: list[str] = []

    def write(sent):
        shown.append(sent.user_text())
        return ("write_report", {"content": _human_report(CLAIM)})

    reviewer_net.load([
        ("spawn", {"definition": "librarian_io", "name": "papers", "brief": "Find the paper on band ratios."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("spawn", {"definition": "analyst", "name": "judge", "brief": f"Judge whether {product} holds two rows."}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("spawn", {"definition": "reviewer", "name": "second_review", "brief": "Review the band ratio study."}),
        ("wait_for_reply", {"timeout_s": 120}),
        write,
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([
        ("search_literature", {"source": "arxiv", "query": QUESTION}), ("read_paper", {"hit": 1}),
        lambda sent: ("write_report", {"content": report_content(
            "librarian", claim=CLAIM, support=handles_shown(sent, "papers", "p")[-1:])}),
        ("turn_end", {"summary": "filed"}),
        ("write_report", {"content": report_content("lead", claim=CLAIM)}),
        ("turn_end", {"summary": "filed"}),
        ("write_report", {"content": _human_report(CLAIM)}),
        ("turn_end", {"summary": "filed"}),
    ])

    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))

    assert not reviewer_net.errors and not child_net.errors and not child_net.script
    rows = _ledger(tmp_path)
    reports = {r["actor"]: r["data"] for r in rows if r["event"] == "spawn.report"}
    assert set(reports) == {"papers", "judge", "second_review"}
    assert all(d["filed"] and d["parent"] == "reviewer" for d in reports.values())
    assert reports["papers"]["handles"] and all(
        h.startswith("papers:p") for h in reports["papers"]["handles"]), "the librarian's paper, citable"
    sources = {r["actor"]: r["data"]["definition"] for r in rows if r["event"] == "unit.spawn"
               and r["data"]["parent"] == "reviewer" and r["data"].get("call")}  # its spawns, not the starting seats
    assert sources == {"papers": "librarian_io", "judge": "analyst", "second_review": "reviewer"}
    # Each report reached the parent's conversation as a report from its child.
    for child in reports:
        assert f"[Report from {child}]" in shown[0]


@pytest.mark.slow
def test_a_spawned_workers_tool_request_brief_reaches_its_parents_inbox(tmp_path, monkeypatch):
    """CLAUDE.md §9.8 (row BR): a spawned unit's every brief goes to its parent (the spawn edge's
    receiver). The child worker files its report and a tool_request brief; the brief reaches the
    reviewer's inbox (kind ``brief``, its own id, its document and version), shown beside the report
    in one batch; it names no receipt, so nothing of it enters the parent's citable scope."""
    from tests.invariants.drivers import CLAIM, NEW_TOOL, brief_content, report_content

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    child = "band_counter"
    shown: list[str] = []

    def write(sent):
        shown.append(sent.user_text())
        return ("write_report", {"content": _human_report(CLAIM)})

    reviewer_net.load([
        ("spawn", {"definition": "analyst", "name": child, "brief": f"Total the band counts of {product}."}),
        ("wait_for_reply", {"timeout_s": 120}),
        write,
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([
        ("write_report", {"content": report_content("worker", tool_request=NEW_TOOL)}),
        ("write_report", {"report": "tool_request", "content": brief_content("tool_request", NEW_TOOL)}),
        ("turn_end", {"summary": "filed"}),
    ])

    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))

    assert not reviewer_net.errors and not child_net.errors and not child_net.script
    rows = _ledger(tmp_path)
    puts = [r["data"] for r in rows if r["event"] == "inbox.put" and r["data"]["to"] == "reviewer"]
    assert [(p["kind"], p["msg_id"]) for p in puts] == [
        ("brief", f"brief/{child}/brief/1/tool_request"), ("report", f"report/{child}/brief/1")]
    brief = puts[0]
    assert brief["from"] == child and brief["handles"] == [] and f"# proposed_tool_name\n{NEW_TOOL}" in brief["text"]
    (report,) = [r["data"] for r in rows if r["event"] == "spawn.report"]
    (version,) = report["briefs"].values()
    assert list(report["briefs"]) == ["tool_request"] and version[:12] in brief["text"]
    # Shown to the parent once, with the report, as a brief from its child.
    assert shown[0].count(f"[Brief from {child}]") == 1 and f"[Report from {child}]" in shown[0]
    assert NEW_TOOL in shown[0]
    # The child's report carries no tool request: the brief is a report of its own.
    assert "tool_request" not in shown[0].split(f"[Report from {child}]", 1)[1]


@pytest.mark.slow
@pytest.mark.parametrize("how", ["crash", "exhausted"])
def test_a_childs_failure_reaches_its_parent_and_the_run_goes_on(how, tmp_path, monkeypatch):
    """A spawned unit's own failure (its model call failing for it alone; its budget and grace spent)
    is its recorded failure delivered to its parent (user ruling 2026-11-23, two failure scopes); the
    parent files and the run publishes."""
    from tests.invariants.drivers import CLAIM
    from tests.invariants.test_drivers import _bad_request

    caps = {"react_loop_cap": 2, "react_loop_absolute_cap": 40, "react_grace_rounds": 1}
    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch, config=caps)
    seen: list[str] = []

    def write(sent):
        seen.append(sent.user_text())
        return ("write_report", {"content": _human_report(CLAIM)})

    reviewer_net.load([
        ("spawn", {"definition": "reviewer", "name": "second_review", "brief": "Review the band ratio study."}),
        ("wait_for_reply", {"timeout_s": 120}),
        write,
        ("turn_end", {"summary": "filed"}),
    ])
    look = ("read_file", {"path": str(product)})
    child_net.load([_bad_request()] if how == "crash" else [look] * 3)

    result = asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path), timeout=300))

    assert result.verdict.title and not reviewer_net.script and not child_net.script
    rows = _ledger(tmp_path)
    (report,) = [r["data"] for r in rows if r["event"] == "spawn.report"]
    assert not report["filed"] and report["parent"] == "reviewer" and report["handles"] == []
    expected = "ModelCallFailed" if how == "crash" else "ReactBudgetExhausted"
    assert expected in report["error"]
    assert "[Report from second_review]" in seen[0] and "ended without a report" in seen[0]
    assert report["answers"]["receipt"].startswith("input:"), "a failure answers its brief too"
    assert seen[0].count("second_review") >= 1 and "[Notice]" not in seen[0], "told once"


@pytest.mark.slow
def test_a_spawn_beyond_the_runs_scope_is_refused_and_named(tmp_path, monkeypatch):
    """A child whose definition names an environment the run does not hold lies beyond the run's
    scope: refused at spawn (``SpawnRefused`` ``reach``), answered to the parent as an error, recorded,
    and nothing is wired."""
    from auto_research.config_paths import config_dir

    from tests.seats import worker_topology

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    path = config_dir() / "units" / "analyst.yaml"
    template = yaml.safe_load(path.read_text(encoding="utf-8"))
    # The starting coordinator runs the analyst template too (row E1: a plain analyst): its seat keeps
    # the template's reach, so only the child's lies beyond the run.
    within = dict(template["reach"])
    template["reach"]["environments"] = ["ar-elsewhere"]
    path.write_text(yaml.safe_dump(template, sort_keys=False), encoding="utf-8")
    topology = worker_topology(0, keep_models=True)
    topology = topology.model_copy(update={"seats": tuple(
        s.model_copy(update={"edits": {**s.edits, "reach": within}}) if s.name == "analyst_lead" else s
        for s in topology.seats)})
    seen: list[str] = []

    def refused(sent):
        seen.append(sent.results_text())
        return ("write_report", {"content": _human_report("The child was refused.")})

    reviewer_net.load([
        ("spawn", {"definition": "analyst", "name": "tabulator", "brief": "Tabulate the band ratios."}),
        refused,
        ("turn_end", {"summary": "filed"}),
    ])
    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, topology=topology), timeout=300))
    assert not reviewer_net.errors and not child_net.sent, "the child never ran"
    assert "spawn was refused: reach:" in seen[0] and "ar-elsewhere" in seen[0]
    rows = _ledger(tmp_path)
    refusal = [r for r in rows if r["event"] == "spawn.refused"]
    assert refusal and refusal[0]["data"]["rule"] == "reach"
    assert not [r for r in rows if r["event"] in ("unit.spawn", "unit.seat") and r["actor"] == "tabulator"]


@pytest.mark.slow
def test_stop_tears_the_tree_down_leaf_to_root(tmp_path, monkeypatch):
    """A parent -> child -> grandchild tree, stopped through the production ``/stop`` command while
    every turn is in a model call: the grandchild's turn ends first, then the child's, then the
    starting reviewer's; each unit's opener closes in that order; ``unit.end`` lines follow it."""
    from auto_research.hitl.commands import dispatch_command
    from auto_research.run_control import UserInterruptionError
    from auto_research.sandbox.opener import Opener

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    human = _Connector()
    order: list[str] = []
    real_close = Opener.close

    def close(self):
        order.append(f"close {self.label.removeprefix('opener-')}")
        return real_close(self)

    monkeypatch.setattr(Opener, "close", close)

    async def hold(who: str):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            order.append(f"turn {who}")
            raise

    calls = {"child": 0}

    async def child_or_grandchild(sent):
        if "brief-beta" in sent.user_text():
            asyncio.get_running_loop().create_task(dispatch_command("/stop", human.context))
            await hold("grandchild")
        calls["child"] += 1
        if calls["child"] == 1:
            return ("spawn", {"definition": "reviewer", "name": "grandchild", "brief": "brief-beta: review one row."})
        await hold("child")

    async def parent_holds(sent):
        await hold("reviewer")

    # The child may spawn a reviewer in turn: its parent grants it (CLAUDE.md §9.7 Grants: omitted, nothing).
    reviewer_net.load([("spawn", {"definition": "reviewer", "name": "child", "brief": "brief-alpha: review the study.",
                                  "grant": {"spawn": ["reviewer"]}}),
                       parent_holds])
    child_net.load([child_or_grandchild] * 3)

    with pytest.raises(UserInterruptionError):
        asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human=human), timeout=300))

    tree = ["grandchild", "child", "reviewer"]
    turns = [e.removeprefix("turn ") for e in order if e.startswith("turn ")]
    closes = [e.removeprefix("close ") for e in order if e.startswith("close ") and e[6:] in tree]
    assert turns == tree and closes == tree, order
    # Each child's opener closed before its parent's turn ended: the whole subtree first.
    assert order.index("close grandchild") < order.index("turn child")
    assert order.index("close child") < order.index("turn reviewer")
    rows = _ledger(tmp_path)
    ends = [r["actor"] for r in rows if r["event"] == "unit.end" and r["actor"] in tree]
    assert ends == tree
    assert all(r["data"]["reason"] == "the run was stopped" for r in rows
               if r["event"] == "unit.end" and r["actor"] in tree)
    assert not [r for r in rows if r["event"] == "spawn.report"], "a stopped child reports nothing"
